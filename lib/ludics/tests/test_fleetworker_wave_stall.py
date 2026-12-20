"""Driver responses to measurement windows and stalled workers."""

import contextlib
import json
import os
import tempfile
import time
import unittest
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import mock

from ludics.fleetworker import assign, execution, registry, slot, stalltree, wave, wavedrive
from ludics.fleetworker.config import Config, load_config
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.tests.test_fleetworker_registry import registry_call
from ludics.tests.wave_harness import A, DriveCase, SCRIPT, captured, row, wave_data
from ludics.tests.wave_harness import setUpModule as setUpModule


class DriveWindows(DriveCase):
    """wave drive's A LONG WINDOW (ludics#1715), off the real registry: the window that stopped four workers
    with no line said. The wave is ``wv``; its worker ``w1-42`` has nothing to answer."""

    def setUp(self) -> None:
        super().setUp()
        self.returned, self.state = self.state, wavedrive.WORKING
        self.root = tempfile.mkdtemp(dir=self.dir)
        self.reads: list[Done] = []  # answers given in place of the registry's, in order

    def anchor(self, action: str, payload: object) -> str:
        rc, out, err = registry_call(self.root, action, payload, boxes="far mx")
        self.assertEqual(rc, 0, err)
        return out

    def listing(self, _cfg: Any, waiter: Any, options: Any, *, timeout: float | None = None) -> Done:
        self.assertEqual((waiter, options, timeout), (None, {"active": True, "compact": True, "pending": True}, wavedrive.REGISTRY_WAIT))
        return self.reads.pop(0) if self.reads else Done(0, self.anchor("list", options))

    def worker(self, name: str, wave: str = "wv", box: str = "far", transport: str = "cli") -> None:
        self.anchor("run", {"request_id": f"{wave}-{name}-iterate", "wave": wave, "worker": name, "transport": transport,
                            "agent_host": box, "repository": "o/r", "execution_host": box, "kind": "correctness",
                            "requested_revision": A, "purpose": "iteration", "standing": True, "checkout": f"/w/{wave}/{name}"})

    def window(self, name: str, deadline: int | None, wave: str = "wv", worker: str = "w1-9") -> None:
        asked = {} if deadline is None else {"deadline": deadline}
        self.anchor("window", {"box": "far", "request": {
            "request_id": name, "wave": wave, "worker": worker, "transport": "cli", "agent_host": "far", "repository": "o/r",
            "execution_host": "far", "kind": "measurement", "requested_revision": A, "purpose": "the table"}, **asked})

    def poll(self) -> str:
        with self.world():
            return self.once()[1]  # each a new driver

    def leg_end(self, attempt: str = "a") -> datetime:
        payload = {"request_id": "m1", "execution_host": "far", "evidence": "leg"}
        leg = {**payload, "leg_attempt": attempt * 16}
        self.anchor("release", leg)
        self.anchor("hold-open", payload)
        return datetime.fromisoformat(json.loads(self.anchor("leg-end", leg))["leg_ended_at"])

    def after_exit(self, at: datetime, seconds: int = 600) -> str:
        with mock.patch.object(registry, "datetime", wraps=datetime) as clock:
            clock.now.return_value = at + timedelta(seconds=seconds)
            return self.poll()

    def test_a_finished_leg_stranding_only_a_reserved_loop_wakes_the_owner_once(self) -> None:
        """#1637: a coordinator loop is outside displaced_workers, even when suspended."""
        self.worker("loop", transport="coordinator")
        self.window("m1", 1800)
        self.assertEqual(self.poll(), "")
        ended = self.leg_end()
        self.assertEqual(self.after_exit(ended, 599), "")
        self.reads = [Done(UNREACHABLE, "")]
        self.assertEqual(self.after_exit(ended), "")
        [line] = self.after_exit(ended).splitlines()
        self.assertIn("DRIVE ATTENTION far window: measurement window m1 of wave wv, task w1-9", line)
        self.assertIn("leg ended 10 min ago", line)
        self.assertIn("suspending loop of wv (wv-loop-iterate)", line)
        self.assertIn("EXECUTION_RESULT", line)
        self.assertEqual(self.after_exit(ended, 4140), "", "a restarted driver reads the journal")
        w = wave.load_wave(self.path, "heartbeat")
        self.assertTrue(wave.has_unread_attention(w))
        _, [alert] = wave.driver_lines(w)
        self.assertIn("leg ended 10 min ago", alert)
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))
        records = json.loads(self.anchor("list", {"active": True}))
        self.assertEqual({r["request_id"]: r["state"] for r in records}, {"m1": "running", "wv-loop-iterate": "suspended"})
        self.anchor("conclude", {"request_id": "m1", "verdict": "not-launched", "evidence": "done", "log": "l"})
        [loop] = json.loads(self.anchor("list", {"active": True}))
        self.assertEqual(loop["state"], "launching")

    def test_another_waves_ended_leg_is_its_own(self) -> None:
        self.worker("t665")
        self.window("m1", 1800, wave="another")
        self.assertEqual(self.after_exit(self.leg_end()), "")

    def test_each_leg_end_is_independent_of_long_window_attention(self) -> None:
        self.window("m1", 18000)
        first = self.leg_end()
        self.assertIn("leg ended", self.after_exit(first), "no displaced workers")
        self.worker("t665")
        self.assertIn("suspends t665", self.after_exit(first))
        second = self.leg_end("b")
        self.assertEqual(self.after_exit(second, 599), "")
        [line] = self.after_exit(second).splitlines()
        self.assertIn("leg ended", line)
        self.assertIn("suspending t665", line)
        self.assertEqual(self.after_exit(second), "")

    def test_a_long_window_opened_by_hand_is_told_once_naming_its_workers(self) -> None:
        for name in ("t665", "t675", "t697", "t698", "w1-9"):
            self.worker(name)
        self.assertEqual(self.poll(), "")
        self.window("m1", 18000)
        out = self.poll()
        [said] = self.attention()
        self.assertIn("DRIVE ATTENTION far window: measurement window m1 of wave wv, task w1-9, due by ", out)
        self.assertIn("suspends " + ", ".join(f"{w} of wv (wv-{w}-iterate)" for w in ("t665", "t675", "t697", "t698")) + ": their", said)
        self.assertNotIn("wv-w1-9-iterate", said, "the measuring worker is not stranded by its own window")
        self.assertEqual(self.poll(), "", "said once, a restarted driver included")
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "no turn is made final")
        self.worker("late")  # launched into the open window: queued suspended
        self.assertIn("suspends late of wv (wv-late-iterate): their", self.poll())
        self.assertEqual((self.poll(), len(self.attention())), ("", 2))

    def test_it_wakes_the_heartbeat(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        self.poll()
        w = wave.load_wave(self.path, "heartbeat")
        self.assertTrue(wave.has_unread_attention(w))
        _, [line] = wave.driver_lines(w)
        self.assertRegex(line, r"\AHEARTBEAT attention far window: measurement window m1 of wave wv, .* suspends t665 of wv ")
        self.assertFalse(wave.has_unread_attention(w))

    def test_a_short_window_is_silent_until_its_deadline_is_raised_past_the_bound(self) -> None:
        self.worker("t665")
        self.window("m1", 1800)  # pending: its listed time left counts the start allowance, and is no measure of it
        self.assertEqual(self.poll(), "")
        self.anchor("hold-open", {"request_id": "m1", "execution_host": "far", "evidence": "opened", "deadline": 18000})
        self.assertIn("DRIVE ATTENTION far window: measurement window m1", self.poll())

    def test_the_waves_bound_is_its_own(self) -> None:
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, window_attention_seconds=18000), f)
        self.worker("t665")
        self.window("m1", 18000)
        self.assertEqual(self.poll(), "")

    def test_a_window_with_no_deadline_is_a_long_one(self) -> None:
        self.worker("t665")
        self.window("m1", None)
        self.assertIn("with no deadline recorded, suspends t665 of wv", self.poll())

    def test_a_wave_is_told_of_its_own_workers_and_the_owner_of_everyones(self) -> None:
        self.worker("a1", wave="wa")
        self.worker("loop", transport="coordinator")
        self.window("theirs", 18000, wave="wc")
        self.assertEqual(self.poll(), "", "another wave's window over another wave's workers")
        self.worker("t665")
        self.worker("a2", wave="wa")
        [said] = self.poll().splitlines()
        self.assertIn("of wave wc, task w1-9", said)
        self.assertIn("suspends t665 of wv (wv-t665-iterate): their", said)
        self.worker("a3", wave="wa")
        self.assertEqual(self.poll(), "", "another wave's launch into a window this wave does not own")
        self.anchor("conclude", {"request_id": "theirs", "verdict": "not-launched", "evidence": "done", "log": "l"})
        self.window("ours", 18000)
        self.assertIn("suspends a1 of wa (wa-a1-iterate), a2 of wa (wa-a2-iterate), a3 of wa (wa-a3-iterate), t665 of wv", self.poll())

    def test_a_window_over_nobody_else_is_silent(self) -> None:
        self.worker("w1-9")
        self.worker("t665", box="mx")
        self.window("m1", 18000)
        self.assertEqual(self.poll(), "")

    def test_an_unread_registry_tells_nothing_and_the_next_round_does(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        self.reads = [Done(UNREACHABLE, ""), Done(0, "not json")]
        self.assertEqual((self.poll(), self.poll()), ("", ""))
        self.assertIn("suspends t665", self.poll())

    def test_a_window_the_driver_concluded_this_round_is_not_told(self) -> None:
        """Local review: a listing read for a stall before another worker's result was concluded still held the window."""
        self.worker("t665")
        self.window("m1", 18000)
        self.rows = [row("t41", worker="w1-41"), row("t42")]
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        for directory in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, directory), exist_ok=True)

        def tick(worker: wavedrive.Worker) -> None:
            if worker.task == "t41":
                self.assertEqual(len(driver.outstanding() or []), 2)  # A STALL's read
            else:
                self.anchor("conclude", {"request_id": "m1", "verdict": "not-launched", "evidence": "done", "log": "l"})
                driver.call("execution", "conclude", "m1")

        with self.world(), mock.patch.object(driver, "tick", side_effect=tick):
            self.assertEqual(captured(lambda: driver.round())[1], "")
        self.assertEqual(self.attention(), [])

    def test_a_name_no_utf_8_file_can_hold_is_told_escaped_and_the_next_round_runs(self) -> None:
        """Round 1: the registry keeps a worker's and a wave's name as the free text it was given, a lone
        surrogate included; the driver stopped on it, encoding its record."""
        self.anchor("run", {"request_id": "odd", "wave": "wv", "worker": "w\udcff", "transport": "cli", "agent_host": "far",
                            "repository": "o/r", "execution_host": "far", "kind": "correctness", "requested_revision": A,
                            "purpose": "iteration", "standing": True, "checkout": "/w/odd"})
        self.window("m1", 18000, wave="w\ud800c", worker="m\udfff")
        out = self.poll()
        self.assertIn(r"measurement window m1 of wave w\ud800c, task m\udfff, due by ", out)
        self.assertIn(r"suspends w\udcff of wv (odd): their", out)
        out.encode("utf-8")
        _, [line] = wave.driver_lines(wave.load_wave(self.path, "heartbeat"))
        self.assertIn(r"suspends w\udcff of wv (odd): their", line)
        self.assertEqual((self.poll(), len(self.attention())), ("", 1))

    def test_a_record_torn_inside_a_character_is_skipped(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        with open(os.path.join(self.wavedir, "logs", "attention.jsonl"), "wb") as f:
            f.write('{"task": "t1", "why": "\u00e9'.encode()[:-1] + b"\n")
        self.assertIn("suspends t665", self.poll())

    def test_the_workers_turn_is_still_answered_and_wave_turn_does_not_look(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        self.state, self.message = self.returned, "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with self.world():
            _, out, _ = captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
        self.assertIn("request answered", out)
        self.assertNotIn("window", out)
        self.assertEqual(self.ledger(), [(0, "request", "answered")])
        self.assertIn("DRIVE ATTENTION far window", self.poll())
        self.assertEqual(self.ledger(), [(0, "request", "answered")])


class DriveStall(DriveCase):
    """wave drive's A STALL (ludics#1668): a RUNNING worker whose stream and worktree stood still past
    cli_stall_seconds is one attention line, said once per stall, unless a wait explains it."""

    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, cli_stall_seconds=2700), f)  # every case's bound: 45 min
        self.rows = [row("t42", kind="gemini")]
        self.state = wavedrive.WORKING
        self.events, self.head, self.age = 40, "abc1234", "8 hours ago"
        self.dirty: int | str = 2
        self.last_event = 0.0  # the far side's quiet is the fake clock since this
        self.claude = False
        self.listings = 0
        self.real_listing: Callable[[], Done] | None = None  # a case's own registry, in place of the scripted records
        self.records()
        # ludics#1745: the worker's tree (``status --tree``) and its box's slots (``status --slots``).
        self.procs: list[dict[str, Any]] = []  # each {"pid", "ppid", "rate" (CPU/s), "start", "args"}
        self.tree_read = True  # False: no TREE line (an unread tree)
        self.ps = "linux"  # the ps time format: "linux" (procps) or "macos" (BSD)
        self.holds: list[dict[str, Any]] = []  # confirmed holds: {"pid", "own", "taken", "deadline", "left", "verdict"}
        self.slots_read = True  # False: `SLOT?` (the listing did not run)
        self.slot_reads = 0
        self.moved_on_slots = 0  # events the worker made between the poll's read and its slot read
        self.between: Callable[[], None] | None = None  # anything else that happens between those reads
        self.rows = [row("t42", kind="gemini", worktree="/w/t42")]
        self.counter = "3"  # a Claude worker's results= word
        self.with_tree = False  # whether the status call being answered asked for --tree

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        args = list(argv[1:])
        self.with_tree = args[:1] == ["status"] and "--tree" in args  # the fake prints the tree only when asked
        if args[:1] == ["status"] and "--slots" in args:
            self.slot_reads += 1
            self.events += self.moved_on_slots
            if self.between is not None:
                self.between()
            return self.rc.get("status --slots", 0), self.slots_text() + self.status_line(), ""
        return super().execute(argv, timeout)

    @staticmethod
    def iso(at: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at))

    def slots_text(self) -> str:
        if not self.slots_read:
            return "SLOT? exit=127 scripts/py: no Python >= 3.12 on far\n"
        lines = ["SLOTS"]
        for i, h in enumerate(self.holds, 1):
            confirmed = h.get("verdict", "confirmed") == "confirmed"
            record = {"verdict": h.get("verdict", "confirmed"), "by": "lsof", "pid": h["pid"], "pids": [h["pid"]], "why": "x",
                      "command": "make" if confirmed else None, "taken": self.iso(h["taken"]) if confirmed else None,
                      "deadline": h.get("deadline") if confirmed else None, "left": h.get("left") if confirmed else None,
                      "own_checkout": h.get("own") if confirmed else None}
            lines.append("SLOT " + json.dumps({"box": "far", "event": "held", "at": self.iso(self.clock), "slot": i, "slots": 4,
                                               "kind": "cpu", "pid": h["pid"], "record": record}))
        return "\n".join(lines) + "\n"

    def cputime(self, seconds: float) -> str:
        if self.ps == "macos":
            return f"{int(seconds // 60)}:{int(seconds % 60):02d}.{int(seconds * 100) % 100:02d}"
        whole = int(seconds)
        days, rest = divmod(whole, 86400)
        clock = f"{rest // 3600:02d}:{rest % 3600 // 60:02d}:{rest % 60:02d}"
        return f"{days}-{clock}" if days else clock

    def tree_text(self) -> str:
        if not self.tree_read:
            return "TREE? no CLI process of far/w1-42\n"
        lines = ["TREE roots=900"]
        for p in self.procs:
            cpu = p["rate"] * min(self.clock, p.get("until", self.clock))  # "until": it idles from then on
            lines.append(f"PROC {p['pid']} {p['ppid']} {self.cputime(cpu)} {p.get('start', 'Sun Dec  3 16:06:24 2026')}"
                         f" {p.get('args', 'invargent -x')}")
        return "\n".join(lines) + "\n"

    def status_line(self, state: str = "", results: int | str | None = None) -> str:
        if (state or self.state) != wavedrive.WORKING:
            return super().status_line(state, results)
        return (self.tree_text() if self.with_tree else "") + self.running_line()

    def running_line(self) -> str:
        quiet = int(self.clock - self.last_event)
        tree = f"head={self.head} {self.age} dirty={self.dirty} branch=gemini/w1-42"
        if self.claude:
            return (f"RUNNING far/w1-42 kind=claude session={self.session} stream: {self.events} events, {quiet}s quiet,"
                    f" last=assistant:tool_use | turn=working background_tasks=0 unread=0 | {tree} | resumes=0 results={self.counter}"
                    f" stderr=0B\n")
        return (f"RUNNING far/w1-42 kind=gemini session={self.session} stream: {self.events} events, {quiet}s quiet,"
                f" last=step_update:tool:ACTIVE | {tree} | resumes={self.resumes} stderr=0B\n")

    def listing(self, _cfg: Any, waiter: Any, options: Any, *, timeout: float | None = None) -> Done:
        """execution.listing, as the driver's A STALL calls it: bounded, active and compact."""
        self.assertIsNone(waiter)
        self.assertEqual((options, timeout), ({"active": True, "compact": True, "pending": True}, wavedrive.REGISTRY_WAIT))
        self.listings += 1
        if self.real_listing is not None:
            return self.real_listing()
        return Done(self.rc.get("execution list", 0), self.out.get("execution list", ""))

    def poll(self, at: float) -> str:
        self.clock = at
        self.listings = 0
        with self.world():
            return self.once()[1]

    def stalls(self) -> list[str]:
        return [why for why in self.attention() if why.startswith("RUNNING and stalled")]

    def registry_reads(self) -> int:
        return self.listings

    def records(self, *records: dict[str, Any]) -> None:
        self.out["execution list"] = json.dumps({"records": records, "pending": []})

    def test_told_once_at_the_bound_and_never_again_while_it_stands(self) -> None:
        self.poll(30000.0)  # the first read starts the clock, however old the stream's quiet already is
        self.poll(30000.0 + 2699)
        self.assertEqual(self.stalls(), [])
        self.assertEqual(self.registry_reads(), 1, "A LONG WINDOW's read, the round's one")
        out = self.poll(30000.0 + 2700)
        [said] = self.stalls()
        self.assertIn("DRIVE ATTENTION t42 turn 0 session=0199-a: RUNNING and stalled on far", out)
        self.assertIn("stream quiet 545m (last=step_update:tool:ACTIVE), head abc1234 with 2 dirty path(s)", said)
        self.assertIn("for 45m; no confirmed slot hold of its checkout; no open execution request of its with a deadline left"
                      " and no other worker's window suspending it:", said)
        self.assertIn("`fleet-worker.sh status far w1-42 --tree --slots`", said)
        self.assertEqual(self.registry_reads(), 1)
        self.assertEqual(self.status_reads, 3, "one status read a poll, and nothing more")
        for at in (30000.0 + 2730, 30000.0 + 9000, 30000.0 + 90000):
            self.poll(at)  # each poll a new driver: the told stall is kept in logs/drive.stall
        self.assertEqual(len(self.stalls()), 1)
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")),
                         "the stall is no ledger line: the turn is not made final")

    def test_a_stream_that_spoke_within_the_bound_is_not_told(self) -> None:
        self.last_event = 29000.0
        self.poll(30000.0)
        self.last_event = 34000.0  # a stream that moved with no new event counted (a rewritten line): its quiet alone
        self.poll(35000.0)
        self.poll(34000.0 + 2699)
        self.assertEqual(self.stalls(), [], "the mark stood past the bound, the stream's quiet did not")
        self.poll(34000.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_each_kind_of_movement_rearms_it_for_a_whole_new_bound(self) -> None:
        def stall_again(move: Callable[[], None], start: float) -> float:
            before = len(self.stalls())
            move()
            self.poll(start)
            self.poll(start + 2699)
            self.assertEqual(len(self.stalls()), before, "a move earns a whole new bound")
            self.poll(start + 2700)
            self.assertEqual(len(self.stalls()), before + 1)
            return start + 3000

        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        at = 10000.0 + 3000

        def event() -> None:
            self.events += 1
            self.last_event = at - 1

        def commit() -> None:
            self.head = "def5678"

        def edit() -> None:
            self.dirty = 3

        def turn() -> None:
            self.resumes = 1

        for move in (event, commit, edit, turn):
            with self.subTest(move=move.__name__):
                at = stall_again(move, at)

    def test_a_head_age_moving_alone_keeps_the_deadline(self) -> None:
        self.poll(10000.0)
        self.age = "9 hours ago"
        self.poll(10000.0 + 2000)
        self.poll(10000.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_claude_line_with_its_channel_fields_is_judged(self) -> None:
        self.rows = [row("t42", kind="claude")]
        self.claude = True
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        [said] = self.stalls()
        self.assertIn("last=assistant:tool_use", said)
        self.assertIn("turn 3", self.attention_turns()[0])

    def attention_turns(self) -> list[str]:
        with open(os.path.join(self.wavedir, "logs", "attention.jsonl")) as f:
            return [f"turn {json.loads(line)['turn']}" for line in f]

    def fresh(self) -> None:
        """A new world in this wave directory: no clock, no attention line, no scripted answer."""
        for name in ("drive.stall", "drive.busy", "attention.jsonl", "drive.jsonl"):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(self.wavedir, "logs", name))
        self.out.clear()
        self.rc.clear()
        self.records()
        self.last_event = 0.0

    def test_unreadable_readings_are_not_judged(self) -> None:
        self.clock = 20000.0
        good = self.status_line()  # 20000s quiet, a mark that will stand
        for broken in ("? events", "?s quiet", "head=?", "dirty=?", ""):
            with self.subTest(broken=broken or "the readable twin"):
                self.fresh()
                self.out["status"] = good.replace({"? events": "40 events", "?s quiet": "20000s quiet", "head=?": "head=abc1234",
                                                   "dirty=?": "dirty=2", "": ""}[broken], broken)
                self.poll(10000.0)
                self.poll(10000.0 + 9999)
                self.assertEqual(len(self.stalls()), 0 if broken else 1)

    def test_an_unreadable_deciding_mark_is_not_judged(self) -> None:
        def unread_dirty() -> None:
            self.dirty = "?"

        def unread_counter() -> None:
            self.counter = "?"

        for what, between in (("dirty=?", unread_dirty), ("results=?", unread_counter)):
            with self.subTest(what):
                self.fresh()
                self.dirty, self.counter, self.last_event, self.between, self.slot_reads = 2, "3", 0.0, None, 0
                self.claude = what == "results=?"
                self.rows = [row("t42", kind="claude" if self.claude else "gemini", worktree="/w/t42")]
                self.poll(10000.0)
                self.between = between
                self.poll(12700.0)
                self.assertEqual((self.stalls(), self.slot_reads > 0), ([], True), "the deciding read's MARK did not read")
                self.between = None
                self.dirty, self.counter = 2, "3"
                self.poll(12730.0)
                self.assertEqual(len(self.stalls()), 1, "the readable twin is told, its clock kept")
        self.claude = False

    def test_a_long_slot_wait_or_batch_in_one_call_is_told(self) -> None:
        # THE BOUNDARY: a `slot=` word an earlier far side printed is not read, and with no confirmed
        # hold of its checkout a worker quiet past the bound in one call is told.
        self.clock = 12700.0
        self.out["status"] = self.running_line().replace(" stderr=0B", " stderr=0B slot=held")
        self.poll(10000.0)
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1)

    def suspended(self) -> None:
        self.records({"request": {"wave": "wv", "worker": "w1-42"}, "state": "suspended", "suspended_by": "m1"})

    def test_a_driver_restarted_across_a_registry_wait_starts_afresh(self) -> None:
        self.suspended()
        self.poll(10000.0)
        self.poll(12700.0)  # due, the window explains it: saved with the wait in flight
        self.records()
        self.poll(12700.0 + 20000)  # the next driver's first read, the window long concluded
        self.assertEqual(self.stalls(), [], "a gap across an explained wait is no stall")
        self.poll(12700.0 + 20000 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_told_stall_is_not_rearmed_by_an_exemption_coming_and_going(self) -> None:
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        self.suspended()
        self.poll(10000.0 + 9000)
        self.records()
        self.poll(10000.0 + 9030)
        self.poll(10000.0 + 20000)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_wall_clock_that_ran_back_does_not_rearm_a_told_stall(self) -> None:
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        self.poll(9000.0)  # the coordinator's clock stepped back: the clock restarts, still told
        self.poll(9000.0 + 9000)
        self.assertEqual(len(self.stalls()), 1)

    def test_the_registry_exempts_its_own_window_or_live_deadline_only(self) -> None:
        mine = {"wave": "wv", "worker": "w1-42"}
        cases = {
            "suspended by a window": ({"request": mine, "state": "suspended", "suspended_by": "m1"}, False),
            "a deadline left": ({"request": mine, "state": "running", "deadline_left": 600}, False),
            "the deadline passed": ({"request": mine, "state": "running", "deadline_left": 0}, True),
            "a standing reservation": ({"request": {**mine, "standing": True}, "state": "running"}, True),
            "another wave's worker of that name": ({"request": {"wave": "wv2", "worker": "w1-42"}, "state": "suspended"}, True),
            "a concluded record": ({"request": mine, "state": "concluded", "deadline_left": 600}, True),
        }
        for name, (record, told) in cases.items():
            with self.subTest(case=name):
                self.fresh()
                self.records(record)
                self.poll(10000.0)
                self.poll(10000.0 + 2700)
                self.assertEqual(len(self.stalls()), 1 if told else 0)
                if not told:
                    self.records()  # the wait ended: a whole bound from the first clear read
                    self.poll(10000.0 + 2730)
                    self.poll(10000.0 + 2730 + 2699)
                    self.assertEqual(self.stalls(), [])
                    self.poll(10000.0 + 2730 + 2700)
                    self.assertEqual(len(self.stalls()), 1)

    def measured(self, hold_deadline: int | None, opens_at: float, box: str, standing: bool) -> float:
        """The worker's own measurement on ``box`` (its own box is ``far``; ludics#1755), with or without a
        standing reservation of the worker's there for the window to suspend, through the real steps:
        ``execution assign`` of its block at 10000, then ``execution hold`` on ``box``, its command never
        ending, both against the real registry on the driver's fake clock, whose listing the driver
        then reads. Returns the clock time its recorded deadline passes."""
        root = tempfile.mkdtemp(dir=self.dir)

        def anchor(action: str, payload: object) -> Done:
            rc, out, err = registry_call(root, action, payload, boxes="far mx")
            self.assertEqual(rc, 0, err)
            return Done(rc, out)

        def listed(*_: object, **__: object) -> Done:
            return anchor("list", {"active": True, "compact": True})

        def sent(_source: str, payload: str) -> str:
            return payload  # the one line of the shipped script this fake anchor reads

        def opening(_cfg: Config, _box: str, script: str, _args: Sequence[str], *, capture: bool) -> Done:
            self.assertTrue(capture)
            return anchor("hold-open", json.loads(script.splitlines()[-1]))

        def resumed(_cfg: Config, _box: str, _name: str, _file: str) -> Done:
            return Done(0, "")

        def up(_cfg: Config, _box: str) -> tuple[str, str]:
            return "up", ""

        def read_clock(zone: timezone) -> datetime:
            return datetime.fromtimestamp(self.clock, zone)

        def step(_cfg: Config, verb: Sequence[str], payload: dict[str, Any]) -> assign.StepResult:
            words, deadline = execution.window_deadline(list(verb[1:]))
            self.assertEqual(words, ["window", box])
            asked = {} if deadline is None else {"deadline": deadline}
            return assign.StepResult(0, anchor("window", {"box": box, "request": payload, **asked}).out)

        def ran(*args: Any, **fields: Any) -> None:
            if fields["opened"] is not None:
                fields["opened"]()  # slot.hold's drain is the slot suite's; what it publishes once drained is this case's

        def open_hold(_cfg: Config, request: str, box: str, deadline: int | None = None) -> Done:
            with mock.patch.object(execution, "registry_command", side_effect=sent), \
                    mock.patch.object(execution, "run_on", side_effect=opening):
                return execution.open_hold(_cfg, request, box, deadline)

        base, asked = os.path.join(root, "base.json"), os.path.join(root, "asked.txt")
        with open(base, "w") as f:
            json.dump({"wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far", "repository": "o/r"}, f)
        with open(asked, "w") as f:
            f.write("EXECUTION_REQUEST\n" + json.dumps({
                "request_id": "wv-t42-m-1", "execution_host": box, "kind": "measurement", "requested_revision": A,
                "purpose": "the results table, then the ablation", "command": "bench/evaluate.py"}) + "\nEND_EXECUTION_REQUEST\n")
        clock = mock.patch.object(registry, "datetime", wraps=datetime)
        clock.start().now.side_effect = read_clock
        self.addCleanup(clock.stop)
        self.clock = 10000.0
        if standing:  # as wave prep takes one at launch, on the agent host or a GPU home box
            anchor("run", {"request_id": "wv-t42-iterate", "wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far",
                           "repository": "o/r", "execution_host": box, "kind": "correctness", "requested_revision": A,
                           "purpose": "iteration", "standing": True, "checkout": "/w/t42"})
        with mock.patch.object(execution, "listing", side_effect=listed):
            rc, _, err = captured(lambda: assign.cmd_assign(
                self.cfg, [base, asked, "--message", os.path.join(root, "m.txt"), "--unstick", "far", "w1-42"], call=step,
                resend=resumed, reach=up))
        self.assertEqual(rc, 0, err)
        self.clock = opens_at
        there = load_config(SCRIPT, {"HOME": root, "FLEET_LOCAL_BOX": box, "FLEET_ANCHOR": "far", "FLEET_BOXES": "far mx"}, host=box)
        with (mock.patch.object(slot, "listing", side_effect=listed),
              mock.patch.object(slot, "open_hold", side_effect=open_hold), mock.patch.object(slot, "hold", side_effect=ran)):
            captured(slot.cmd_hold, there, ["--request", "wv-t42-m-1",
                                            *(["--deadline", str(hold_deadline)] if hold_deadline else []), "--", "bench/evaluate.py"])
        self.real_listing = lambda: anchor("list", {"active": True, "compact": True, "pending": True})
        return opens_at + (hold_deadline or 3600)

    def test_a_worker_blocked_on_its_own_measurement_is_told_only_after_its_deadline(self) -> None:
        # The sightings' five hours, and the assignment's default hour; then a standing reservation of the
        # worker's that its own window suspends, on the other box and on its own.
        for hold_deadline, box, standing in ((18000, "mx", False), (None, "mx", False), (None, "mx", True), (None, "far", True)):
            with self.subTest(hold_deadline=hold_deadline, box=box, standing=standing):
                self.fresh()
                ends = self.measured(hold_deadline, 10060.0, box, standing)
                at = 10060.0
                while at < ends:
                    self.poll(at)
                    self.assertEqual(self.stalls(), [], f"told at {at}, {ends - at:.0f}s before its deadline")
                    at += 600.0
                self.poll(ends - 1)
                self.poll(ends)  # the first read past the deadline starts the interval afresh
                self.poll(ends + 2699)
                self.assertEqual(self.stalls(), [])
                self.poll(ends + 2700)
                self.assertEqual(len(self.stalls()), 1, "the deadline passed: the wait explains nothing more")
                listed = self.real_listing
                assert listed is not None
                records = {r["request_id"]: r for r in json.loads(listed().out)["records"]}
                measured = records.pop("wv-t42-m-1")
                self.assertEqual((measured["state"], measured["deadline"]), ("running", hold_deadline or 3600))
                self.assertEqual([(r["state"], r["suspended_by"]) for r in records.values()],
                                 [("suspended", "wv-t42-m-1")] if standing else [])

    def test_a_registry_wait_is_read_each_poll_and_its_end_starts_the_interval(self) -> None:
        self.records({"request": {"wave": "wv", "worker": "w1-42"}, "state": "suspended", "suspended_by": "m1"})
        self.poll(10000.0)
        self.poll(12700.0)  # due: the window explains it
        at = 12730.0
        while at < 15380.0:
            self.poll(at)
            self.assertEqual(self.registry_reads(), 1, "a registry wait is read again each poll while it lasts")
            at += 30.0
        self.records()  # the window concluded at 15380, a minute before the old clock would fire
        self.poll(15380.0)
        self.poll(15400.0)
        self.poll(15380.0 + 2699)
        self.assertEqual(self.stalls(), [], "a minute of unexplained quiet is no 45-minute stall")
        self.poll(15380.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_an_unread_registry_is_said_never_a_silence(self) -> None:
        for rc in (4, 124):  # unreachable, or answering ssh and hanging past REGISTRY_WAIT
            with self.subTest(rc=rc):
                self.fresh()
                self.rc["execution list"] = rc
                self.poll(10000.0)
                self.poll(10000.0 + 2700)
                [said] = self.stalls()
                self.assertIn("the registry did not answer, so a window or a request's deadline is unchecked", said)

    def test_a_status_that_did_not_read_keeps_the_clock(self) -> None:
        self.poll(10000.0)
        self.rc["status"], self.out["status"] = 127, ""  # the subprocess did not start: no state at all
        self.poll(11000.0)
        del self.rc["status"], self.out["status"]
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1, "the observation did not start over")
        self.rc["status"], self.out["status"] = 127, ""
        self.poll(12730.0)
        del self.rc["status"], self.out["status"]
        self.poll(20000.0)
        self.assertEqual(len(self.stalls()), 1, "a told stall stays told across an unread poll")

    def test_a_driver_stopped_between_the_line_and_the_saved_clock_does_not_tell_again(self) -> None:
        self.poll(10000.0)
        clock = os.path.join(self.wavedir, "logs", "drive.stall")
        with open(clock, encoding="utf-8") as f:
            before = f.read()
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1)
        with open(clock, "w", encoding="utf-8") as f:
            f.write(before)  # the line written, the clock as it stood before the stop
        self.poll(12730.0)
        self.poll(20000.0)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_mark_that_moved_and_came_back_is_a_new_stall(self) -> None:
        self.poll(10000.0)
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1)
        self.dirty = 3  # a scratch file made...
        self.poll(12730.0)
        self.dirty = 2  # ...and removed: the first stall's mark again, a new interval
        self.poll(12760.0)
        self.poll(12760.0 + 2699)
        self.assertEqual(len(self.stalls()), 1)
        self.poll(12760.0 + 2700)
        self.assertEqual(len(self.stalls()), 2, "an earlier stall's line on the same mark does not silence this one")

    def test_the_told_turn_is_still_answered_when_it_returns(self) -> None:
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)
        self.state = "EXITED(0)"
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        self.assertIn("request answered", self.poll(10000.0 + 2730))
        with open(os.path.join(self.wavedir, "logs", "drive.stall")) as f:
            self.assertEqual(json.load(f)["rows"], {}, "a turn that is not running drops its clock")

    # --- THE OWN HOLD (ludics#1745) ---------------------------------------------------------------

    def hold(self, **fields: Any) -> None:
        self.holds = [{"pid": 4242, "own": "/w/t42", "taken": 10000.0 + 31 * 60, **fields}]

    def test_a_confirmed_hold_of_its_checkout_holds_the_line_off_to_its_own_bound(self) -> None:
        # The queue-to-run transition (#1713's fourth checkpoint): queued until minute 31, then held.
        self.poll(10000.0)
        self.poll(10000.0 + 29 * 60)
        self.hold()
        self.poll(10000.0 + 2700)  # due at 45m, 14m into its own batch
        self.assertEqual(self.stalls(), [])
        self.assertEqual(self.slot_reads, 1)
        self.poll(10000.0 + 31 * 60 + 2699)
        self.assertEqual(self.stalls(), [], "read again each poll while it explains")
        self.poll(10000.0 + 31 * 60 + 2700)  # its hold reaches the bound: a runaway in its own slot
        [said] = self.stalls()
        self.assertIn("its checkout's batch in slot 1 is past 45m of its hold", said)

    def test_any_other_hold_or_an_unread_listing_is_told_at_the_bound(self) -> None:
        cases: dict[str, Callable[[], None]] = {
            "another checkout's": lambda: self.hold(own="/w/t43"),
            "an unconfirmed record": lambda: self.hold(verdict="unconfirmed"),
            "a record with no own_checkout": lambda: self.hold(own=None),
            "a trailing separator is the same checkout": lambda: self.hold(own="/w/t42/"),
            "an unread listing": lambda: setattr(self, "slots_read", False),
        }
        for what, arrange in cases.items():
            with self.subTest(what):
                self.fresh()
                self.holds, self.slots_read = [], True
                arrange()
                self.poll(10000.0)
                self.poll(10000.0 + 2700)
                told = self.stalls()
                if what.startswith("a trailing"):
                    self.assertEqual(told, [])
                    continue
                self.assertEqual(len(told), 1)
                if what == "an unread listing":
                    self.assertIn("the box's slots did not read, so a slot batch of its checkout is unchecked", told[0])
                else:
                    self.assertIn("no confirmed slot hold of its checkout", told[0])

    def test_a_worker_that_moved_before_its_slot_read_is_not_told_on_the_earlier_read(self) -> None:
        self.poll(10000.0)
        self.moved_on_slots = 1  # its batch ended and the stream moved between the two reads
        self.poll(10000.0 + 2700)
        self.assertEqual((self.stalls(), self.slot_reads), ([], 1))
        self.moved_on_slots = 0
        self.poll(10000.0 + 2730)
        self.assertEqual(self.stalls(), [], "the move starts a new interval")

    def test_a_deadline_bearing_hold_explains_the_quiet_while_its_deadline_has_time_left(self) -> None:
        self.hold(taken=10000.0, deadline=7200, left=600)
        self.poll(10000.0)
        self.poll(10000.0 + 5000)
        self.assertEqual(self.stalls(), [], "past the bound, inside its approved --deadline")
        self.hold(taken=10000.0, deadline=7200, left=0)
        self.poll(10000.0 + 7230)
        [said] = self.stalls()
        self.assertIn("its checkout's batch in slot 1 is past its --deadline", said)

    # --- THE CPU-BOUND CHILD (ludics#1745) ----------------------------------------------------------

    def polls(self, start: float, end: float, step: float = 30.0) -> None:
        at = start
        while at <= end:
            self.poll(at)
            at += step

    def test_a_cpu_bound_child_outside_any_slot_is_told_at_the_shorter_bound(self) -> None:
        for ps in ("linux", "macos"):
            with self.subTest(ps=ps):
                self.fresh()
                self.ps = ps
                self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
                self.polls(30000.0, 30000.0 + 870)
                self.poll(30000.0 + 899)  # a short final interval that shows the share extends the streak
                self.assertEqual(self.stalls(), [])
                self.poll(30000.0 + 900)
                [said] = self.stalls()
                self.assertIn("for 15m; pid 1001 ('invargent -x') has used 100% of a CPU for 15m outside any slot"
                              " (no confirmed slot holder is its ancestor)", said)
                self.polls(30000.0 + 930, 30000.0 + 2730, 300.0)
                self.assertEqual(len(self.stalls()), 1, "the hour adds no second line")

    def test_a_child_that_idled_after_its_last_judged_sample_is_not_carried_to_the_bound(self) -> None:
        # --once reads at 0, 885 and 900: the 15 s interval is not judged, and credits nothing.
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 0.8, "until": 30885.0}]
        for at in (30000.0, 30885.0, 30900.0, 30915.0):
            self.poll(at)
        self.assertEqual(self.stalls(), [])

    def test_a_child_that_ended_with_its_slot_before_the_deciding_read_is_not_told(self) -> None:
        self.procs = [{"pid": 4242, "ppid": 900, "rate": 0.0}, {"pid": 4243, "ppid": 4242, "rate": 1.0}]
        self.hold(taken=30000.0)
        self.polls(30000.0, 30000.0 + 870)

        def batch_ends() -> None:  # the command and its wrapper end; the MARK does not move
            self.procs, self.holds = [], []

        self.between = batch_ends
        self.poll(30000.0 + 900)
        self.assertEqual((self.stalls(), self.slot_reads), ([], 1))

    def test_the_deciding_read_s_movement_restarts_the_clock(self) -> None:
        def dirty_for_a_moment() -> None:
            self.dirty = 3

        def stream_rewritten() -> None:  # a write that leaves the event count as it was
            self.last_event = self.clock

        for what, between, after in (("a scratch file made between the reads", dirty_for_a_moment, lambda: setattr(self, "dirty", 2)),
                                     ("a stream write with no new event", stream_rewritten, lambda: None)):
            with self.subTest(what):
                self.fresh()
                self.dirty, self.last_event, self.between = 2, 0.0, None
                self.poll(10000.0)
                self.between = between
                self.poll(12700.0)
                self.between = None
                after()
                self.poll(12730.0)
                self.assertEqual(self.stalls(), [], "neither read is told on the earlier quiet")
                self.poll(12730.0 + 2700)
                self.assertEqual(len(self.stalls()), 1)

    def test_an_idle_child_or_a_busy_one_in_a_slot_waits_for_the_hour(self) -> None:
        cases: dict[str, list[dict[str, Any]]] = {
            "an idle child": [{"pid": 1001, "ppid": 900, "rate": 0.01}],
            "a child at half a CPU": [{"pid": 1001, "ppid": 900, "rate": 0.5}],
            "a busy grandchild of a confirmed holder": [{"pid": 4242, "ppid": 900, "rate": 0.0},
                                                        {"pid": 4243, "ppid": 4242, "rate": 1.0},
                                                        {"pid": 4244, "ppid": 4243, "rate": 1.0}],
        }
        for what, procs in cases.items():
            with self.subTest(what):
                self.fresh()
                self.procs, self.holds = procs, []
                if what.startswith("a busy grandchild"):
                    self.hold(own="/w/t43", taken=30000.0)  # any checkout's holder rules its subtree out
                self.polls(30000.0, 30000.0 + 2670)
                self.assertEqual(self.stalls(), [])
                self.poll(30000.0 + 2700)
                self.assertEqual(len(self.stalls()), 1)

    def test_a_busy_sibling_outside_the_slot_is_told(self) -> None:
        self.procs = [{"pid": 4242, "ppid": 900, "rate": 0.0}, {"pid": 4243, "ppid": 4242, "rate": 1.0},
                      {"pid": 1003, "ppid": 900, "rate": 1.0, "args": "cargo build"}]
        self.hold(taken=30000.0)
        self.polls(30000.0, 30000.0 + 900)
        [said] = self.stalls()
        self.assertIn("pid 1003 ('cargo build') has used 100% of a CPU", said)

    def test_unread_slots_rule_no_busy_child_out(self) -> None:
        self.procs = [{"pid": 4242, "ppid": 900, "rate": 0.0}, {"pid": 4243, "ppid": 4242, "rate": 1.0}]
        self.slots_read = False
        self.polls(30000.0, 30000.0 + 900)
        [said] = self.stalls()
        self.assertIn("pid 4243", said)
        self.assertIn("the box's slots did not read, so none was ruled out", said)

    def test_a_reused_pid_or_a_time_that_went_down_starts_the_streak_afresh(self) -> None:
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        self.polls(30000.0, 30000.0 + 600)
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0, "start": "Sun Dec 13 16:06:24 2026"}]  # another process
        self.polls(30000.0 + 630, 30000.0 + 630 + 870)
        self.assertEqual(self.stalls(), [])
        self.polls(30000.0 + 630 + 900, 30000.0 + 630 + 900)
        self.assertEqual(len(self.stalls()), 1)
        sample = {"at": 10.0, "procs": {"1 x": {"cpu": 50.0, "at": 10.0, "since": 0.0, "from": 0.0}}}
        tree = stalltree.Tree((stalltree.Proc(1, 900, 40.0, "x", "a"),))
        stepped = stalltree.busy_step(sample, tree, 40.0)
        assert stepped is not None
        self.assertIsNone(stepped["procs"]["1 x"]["since"], "a CPU time that went down is a new streak")

    def test_a_registry_wait_holds_the_shorter_bound_off_too(self) -> None:
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        self.suspended()
        self.polls(30000.0, 30000.0 + 1200)
        self.assertEqual(self.stalls(), [])
        self.assertEqual(self.slot_reads, 0, "the registry explains it: no slot read")

    def test_an_unread_tree_never_postpones_the_hour(self) -> None:
        self.tree_read = False
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        self.polls(30000.0, 30000.0 + 2670, 300.0)
        self.assertEqual(self.stalls(), [])
        self.poll(30000.0 + 2700)
        [said] = self.stalls()
        self.assertIn("no confirmed slot hold of its checkout", said)

    def test_a_busy_child_needs_the_stall_s_quiet(self) -> None:
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        for at in range(30000, 30000 + 1800, 30):
            self.events += 1  # the stream moves every poll: no stall interval stands
            self.poll(float(at))
        self.assertEqual(self.stalls(), [])

    def test_cli_stall_seconds_sets_the_bound_and_is_validated(self) -> None:
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, cli_stall_seconds=900), f)
        self.poll(10000.0)
        self.last_event = 10000.0
        self.poll(10000.0 + 899)
        self.assertEqual(self.stalls(), [])
        self.poll(10000.0 + 900)
        self.assertEqual(len(self.stalls()), 1)
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir)).cli_stall, 3600, "the default: an hour")
        for bad in (0, -5, True, 899.5, "900", 600, 899):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "cli_stall_seconds must be a whole number of seconds, at least 900"):
                wave.parse_wave(self.path, wave_data(self.dir, cli_stall_seconds=bad))
            with self.subTest(bad=bad, key="cli_cpu_stall_seconds"), self.assertRaisesRegex(
                    ValueError, "cli_cpu_stall_seconds must be a whole number of seconds, at least 900"):
                wave.parse_wave(self.path, wave_data(self.dir, cli_cpu_stall_seconds=bad))
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir)).cli_cpu_stall, 900, "the shorter default: 15 minutes")
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir, cli_cpu_stall_seconds=1800)).cli_cpu_stall, 1800)

    def test_the_window_attention_key(self) -> None:
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir)).window_attention, 1800, "the default: 30 minutes")
        for good in (1, 7200, registry.WINDOW_DEADLINE_MAX):
            self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir, window_attention_seconds=good)).window_attention, good)
        for bad in (0, -1, True, 1800.0, "1800", None, registry.WINDOW_DEADLINE_MAX + 1):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "window_attention_seconds must be a whole number"):
                wave.parse_wave(self.path, wave_data(self.dir, window_attention_seconds=bad))


if __name__ == "__main__":
    unittest.main()

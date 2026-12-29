"""Wave heartbeat and driver startup."""

import fcntl
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

from ludics.fleetworker import wave, wavedrive, waveloop
from ludics.fleetworker.supervision import cap_line, confirms_line, converge_line, converge_note, listed_line
from ludics.fleetworker.config import Config, load_config
from ludics.fleetworker.transport import Done
from ludics.tests.wave_harness import SCRIPT, captured, wave_data
from ludics.tests.wave_harness import setUpModule as setUpModule


class Heartbeat(unittest.TestCase):
    def test_both_drivers_start_under_a_shared_probe(self) -> None:
        flock = fcntl.flock
        for name, verb, args, stop, started in (
            ("drive", wavedrive.cmd_drive, ["--once"], "drive.stop", "DRIVE STOPPED"),
            ("loop-cc", waveloop.cmd_loop, ["cc"], "loops.stop", "LOOP cc STOPPED"),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "wave.json")
                with open(path, "w") as f:
                    json.dump(wave_data(d), f)
                cfg = load_config(SCRIPT, {"HOME": d})
                logs = os.path.join(d, "logs")
                os.makedirs(logs)
                lock_path = os.path.join(logs, f"{name}.lock")
                open(lock_path, "a").close()
                open(os.path.join(d, stop), "a").close()
                with (mock.patch.object(wave, "time", wraps=time) as retry_time,
                      mock.patch.object(waveloop, "listing", return_value=Done(0, "[]"))):
                    retry_time.monotonic.return_value = 0

                    def start_under_probe(fd: int, mode: int) -> None:
                        flock(fd, mode)
                        if mode == fcntl.LOCK_SH | fcntl.LOCK_NB:
                            def release_probe(_: float) -> None:
                                flock(fd, fcntl.LOCK_UN)

                            retry_time.sleep.side_effect = release_probe
                            rc, out, err = captured(verb, cfg, [path, *args])
                            self.assertEqual(rc, 0, out + err)
                            self.assertIn(started, out)

                    with mock.patch.object(fcntl, "flock", side_effect=start_under_probe):
                        self.assertIs(wave.lock_held(lock_path), False)
                    retry_time.sleep.assert_called_once()

    def test_plain_tick_skips_loop_probes_and_preserves_the_previous_sample(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            loaded = wave.load_wave(path, "heartbeat")
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            open(wave.loop_lock(loaded, "cc"), "a").close()
            state_path = os.path.join(logs, "heartbeat.last")
            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", return_value=[]),
                  mock.patch.object(wave, "lock_held", wraps=wave.lock_held) as probe):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertEqual(rc, 0, out)
                probe.assert_called_once_with(os.path.join(logs, "drive.lock"))
                with open(state_path) as f:
                    state = json.load(f)
                self.assertNotIn("loop_running", state)
                state["loop_running"] = {"cc": True}
                with open(state_path, "w") as f:
                    json.dump(state, f)
                with open(wave.loop_log(loaded, "cc"), "w") as f:
                    f.write("LOOP cc STOPPED (stop file)\n")
                probe.reset_mock()
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertEqual(rc, 0, out)
                self.assertIn("LOOP cc STOPPED", out)
                probe.assert_called_once_with(os.path.join(logs, "drive.lock"))
                self.assertEqual(wave.saved_loop_running(wave.saved_read(state_path)), {"cc": True})

    def test_until_attention_catches_a_stop_after_a_saved_unlocked_sample(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            logs = os.path.join(d, "logs")
            stamp = "2026-11-23T12:00:00Z"
            wave.save_heartbeat_state(
                os.path.join(logs, "heartbeat.last"), at=stamp, checked_at=stamp, read=[],
                parts={"board rows": [], "prs": ["exit=0"], "halted": ["exit=0"],
                       "loops": ["HEARTBEAT loop cc: no log yet"], "driver": []},
                loop_running={"cc": False},
            )
            with open(os.path.join(logs, "loop-cc.lock"), "a") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX)

                def drop_loop(_: wave.Wave, _seconds: float) -> None:
                    fcntl.flock(held.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[]),
                      mock.patch.object(wave, "clock", side_effect=[0.0, 0.0, 1.0]),
                      mock.patch.object(wave, "nap", side_effect=drop_loop)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "1", "--until-attention", "--max-quiet", "1"])
            self.assertEqual(rc, 0, out)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc stopped\n"), out)

    def test_the_drivers_state_and_each_new_attention_line_are_printed_once(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            with mock.patch.object(wave, "run", return_value=Done(0, "")), mock.patch.object(wave, "board_rows", return_value=[]):
                _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertNotIn("HEARTBEAT drive", out, "a wave no driver served prints no driver line")
                os.makedirs(os.path.join(d, "logs"), exist_ok=True)
                attention = os.path.join(d, "logs", "attention.jsonl")
                with open(os.path.join(d, "logs", "drive.log"), "w") as f:
                    f.write("2026-11-13T12:00:00Z DRIVE t42 turn 0: request answered: assigned\n")
                with open(attention, "w") as f:
                    f.write(json.dumps({"task": "t42", "turn": 1, "why": "no marker", "file": "/m/t42-1.md"}) + "\n")
                with open(os.path.join(d, "logs", "drive.lock"), "a") as held:
                    fcntl.flock(held.fileno(), fcntl.LOCK_EX)
                    _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertIn("HEARTBEAT drive: running; 2026-11-13T12:00:00Z DRIVE t42 turn 0: request answered: assigned\n", out)
                self.assertIn("HEARTBEAT attention t42 turn 1: no marker (/m/t42-1.md)\n", out)
                _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertIn("HEARTBEAT drive: NOT RUNNING; ", out)
                self.assertNotIn("HEARTBEAT attention", out, "a line is printed by one heartbeat")
                with open(attention, "a") as f:
                    f.write(json.dumps({"task": "t43", "turn": 0, "why": "ORPHANED"}) + "\n")
                started = time.monotonic()
                _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600"])
                self.assertLess(time.monotonic() - started, 5, "a new attention line ends the sleep")
                self.assertIn("HEARTBEAT attention t43 turn 0: ORPHANED\n", out)
                self.assertRegex(out.rstrip("\n").split("\n")[-1], r"^HEARTBEAT wv ")

    def test_an_attention_line_names_the_session_its_record_carries(self) -> None:
        """ludics#1452: a record's string session prints as ``session=<sid>`` beside the turn; an absent,
        empty or non-string one prints none."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            os.makedirs(os.path.join(d, "logs"))
            open(os.path.join(d, "logs", "drive.lock"), "a").close()
            with open(os.path.join(d, "logs", "attention.jsonl"), "w") as f:
                for record in ({"task": "t42", "turn": 1, "session": "0199-b", "why": "no marker", "file": "/m/t42-1.md"},
                               {"task": "t42", "turn": -2, "session": "0199-b", "why": "superseded"},
                               {"task": "t43", "turn": 0, "why": "ORPHANED"},
                               {"task": "t44", "turn": 0, "session": "", "why": "empty"},
                               {"task": "t45", "turn": 0, "session": 7, "why": "not a string"}):
                    f.write(json.dumps(record) + "\n")
            _, lines = wave.driver_lines(wave.load_wave(path, "heartbeat"))
            self.assertEqual(lines, ["HEARTBEAT attention t42 turn 1 session=0199-b: no marker (/m/t42-1.md)",
                                     "HEARTBEAT attention t42 deliver session=0199-b: superseded",
                                     "HEARTBEAT attention t43 turn 0: ORPHANED",
                                     "HEARTBEAT attention t44 turn 0: empty",
                                     "HEARTBEAT attention t45 turn 0: not a string"])

    def test_the_default_sleep_is_twenty_minutes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            with mock.patch.object(wave, "run", return_value=Done(0, "")), mock.patch.object(wave, "board_rows", return_value=[]), \
                    mock.patch.object(wave, "nap") as nap:
                captured(wave.cmd_heartbeat, cfg, [path])
                captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600"])
            self.assertEqual([c.args[1] for c in nap.call_args_list], [1200, 600], "no --sleep is 1200 s; --sleep still sets it")

    def test_every_judgment_is_printed_once_though_the_next_start_hides_it(self) -> None:
        """#1966: a pass followed at once by a start is not the log's last line, and is still told."""
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            os.makedirs(os.path.join(d, "logs"))
            log = os.path.join(d, "logs", "loop-cc.log")
            cfg = load_config(SCRIPT, {"HOME": d})

            def write(*lines: str, end: str = "\n") -> None:
                with open(log, "a") as f:
                    f.write("\n".join(f"2026-12-24T10:00:00Z LOOP {line}" for line in lines) + end)

            def tick() -> list[str]:
                with mock.patch.object(wave, "run", return_value=Done(0, "")), mock.patch.object(wave, "board_rows", return_value=[]):
                    out = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])[1]
                return [line.split(" LOOP ", 1)[1] for line in out.split("\n") if line.startswith("HEARTBEAT judged ")]

            self.assertEqual(tick(), [], "no log yet")
            write("cc STARTED wv-cc-1", f"cc PASS wv-cc-1 at {sha}", f"cc SPAN wv-cc-1: {sha} 'Merge #7'", "cc STARTED wv-cc-2")
            with mock.patch.object(wave, "run", return_value=Done(0, "")), mock.patch.object(wave, "board_rows", return_value=[]):
                wave.take_tick(cfg, wave.load_wave(path, "heartbeat"), consume_attention=False)
            self.assertEqual(tick(), [f"cc PASS wv-cc-1 at {sha}", f"cc SPAN wv-cc-1: {sha} 'Merge #7'"], "a silent read consumes nothing")
            with open(os.path.join(d, "logs", "heartbeat.last")) as f:
                self.assertIn(f"HEARTBEAT judged 2026-12-24T10:00:00Z LOOP cc PASS wv-cc-1 at {sha}", json.load(f)["read"],
                              "the saved read an unchanged tick points at carries it")
            self.assertEqual(tick(), [])
            write("cc RED wv-cc-2", "cc CREDITED wv-cc-3 on rog", "cc PASSING", "other PASS x at y", "cc UNREAD tip")
            self.assertEqual(tick(), ["cc RED wv-cc-2", "cc CREDITED wv-cc-3 on rog"], "judgments of this loop alone")
            write("cc PASS wv-cc-4 at", end="")
            self.assertEqual(tick(), [], "a line still being written waits")
            with open(log, "a") as f:
                f.write(f" {sha}\n")
            self.assertEqual(tick(), [f"cc PASS wv-cc-4 at {sha}"])

    def test_a_tick_that_reads_as_the_last_full_read_prints_one_line(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            os.makedirs(os.path.join(d, "logs"))
            loop = os.path.join(d, "logs", "loop-cc.log")
            with open(loop, "w") as f:
                f.write("LOOP PASS cc at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            world: dict[str, Any] = {
                "prs": "o/staging#7 rounds=2 ci=green branch=current head=12m merge-build=40s/1800s claude/w1-7: T\n"
                       "PRS o/staging: 1 open PR listed above: #7\n",
                "halted": (1, "HALTED red at abc\n"), "rows": [["t7", [["state", "reviewing"]]]]}

            def fake(argv: list[str], **_: Any) -> Done:
                return Done(0, world["prs"]) if argv[1] == "prs" else Done(*world["halted"])

            def tick() -> str:
                with (mock.patch.object(wave, "run", side_effect=fake),
                      mock.patch.object(wave, "board_rows", side_effect=lambda *_: world["rows"], create=True)):  # pyright: ignore[reportUnknownLambdaType]
                    return captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])[1]

            unchanged = (r"\AHEARTBEAT wv \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ unchanged since \d{4}-\S+Z \(prs exit=0, halted exit=[01],"
                         r" (no driver|drive running|drive NOT RUNNING)\): the last full read is " + re.escape(os.path.join(d, "logs", "heartbeat.last")) + r"\n\Z")
            out = tick()
            self.assertIn("o/staging#7 rounds=2", out, "the first tick is a full read")
            self.assertNotIn("changed since", out, "with no saved read there is nothing to differ from")
            world["prs"] = world["prs"].replace("head=12m", "head=22m").replace("40s/", "640s/")
            out = tick()
            self.assertRegex(out, unchanged, "the head's age and a build's elapsed time move with the clock alone")
            with open(os.path.join(d, "logs", "heartbeat.last")) as f:
                self.assertIn("o/staging#7 rounds=2 ci=green branch=current head=12m merge-build=40s/1800s claude/w1-7: T", json.load(f)["read"])
            lock = os.path.join(d, "logs", "drive.lock")

            def write(file: str, text: str) -> None:
                with open(file, "a") as f:
                    f.write(text)

            for part, change in (
                    ("prs", lambda: world.update(prs=world["prs"].replace("rounds=2", "rounds=3"))),
                    ("halted", lambda: world.update(halted=(0, "launches were not halted\n"))),
                    (r'board rows \(t7 reviewing→merged\)', lambda: world.update(rows=[["t7", [["state", "merged #7"]]]])),
                    ("loops", lambda: write(loop, "LOOP RED cc at def\n")),
                    ("driver", lambda: write(lock, "")),
                    ("driver", lambda: write(os.path.join(d, "logs", "drive.log"), "2026-11-15T12:00:00Z DRIVE t7 launch: launch cued: x\n"))):
                change()
                out = tick()
                self.assertRegex(out, rf"\AHEARTBEAT changed since \S+: {part}\n", part)
                self.assertRegex(out.rstrip("\n").split("\n")[-1], r"^HEARTBEAT wv \S+Z$", "a full read ends with the time")
                self.assertRegex(tick(), unchanged, f"and once {part} is read, the next quiet tick is one line again")
            for _ in range(2):  # a new record, even with an earlier one's text, is a full read
                write(os.path.join(d, "logs", "attention.jsonl"), json.dumps({"task": "t8", "turn": -1, "why": "t8 is due: launch it"}) + "\n")
                out = tick()
                self.assertIn("changed since", out)
                self.assertIn("HEARTBEAT attention t8 launch: t8 is due: launch it\n", out)
                self.assertRegex(tick(), unchanged)
            world["rows"] = None
            out = tick()
            self.assertIn("HEARTBEAT board: did not read, so this tick is not called unchanged\n", out)
            self.assertIn("o/staging#7 rounds=3", out)
            world["rows"] = [["t7", [["state", "merged #7"]]]]
            self.assertRegex(tick(), unchanged, "an unread board saved nothing: the saved read still stands")
            for torn in ("{", json.dumps({"v": 0, "at": "x", "parts": {}})):
                with open(os.path.join(d, "logs", "heartbeat.last"), "w") as f:
                    f.write(torn)
                out = tick()
                self.assertIn("o/staging#7 rounds=3", out, "a torn or other-version state file is no saved read")
                self.assertNotIn("changed since", out)

    def test_changed_rows_are_named_with_a_bounded_line(self) -> None:
        old = [[f"t{n}", [["state", "launched"]]] for n in range(8)]
        new = [[f"t{n}", [["state", "merged #7"]]] for n in range(8)]
        self.assertEqual(wave.changed_board_rows(old, new),
                         'board rows (t0 launched→merged; t1 launched→merged; t2 launched→merged; '
                         't3 launched→merged; t4 launched→merged; +3 more)')
        self.assertEqual(wave.changed_board_rows([["gone", []], ["same", [["pr", "1"]]]],
                                               [["new", []], ["same", [["pr", "2"]]]]),
                         'board rows (gone removed; new added; same fields changed)')
        self.assertEqual(wave.changed_board_rows([["t7", [["state", "pending"]]], ["t7", [["state", "merged"]]]],
                                               [["t7", [["state", "launched"]]], ["t7", [["state", "merged"]]]]),
                         "board rows", "duplicate-task changes must not print empty parentheses")
        line = wave.changed_board_rows([], [["x\n" + "y" * 1000, []]])
        self.assertNotIn("\n", line)
        self.assertLess(len(line), 100)
        self.assertEqual(wave.changed_board_rows(None, []), "board rows (previous rows unavailable)")

    def test_reads_print_whole_with_their_exits_and_the_time_last(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            os.makedirs(os.path.join(d, "logs"))
            with open(os.path.join(d, "logs", "loop-cc.log"), "w") as f:
                f.write("one\nlast line\n\n")
            cfg = load_config(SCRIPT, {"HOME": d})

            def fake(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    return Done(0, "\n".join(f"#{n} PR line" for n in range(30)) + "\n")
                return Done(3, "")

            with mock.patch.object(wave, "run", side_effect=fake), mock.patch.object(wave, "board_rows", return_value=[]):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
        self.assertEqual(rc, 0)
        lines = out.rstrip("\n").split("\n")
        self.assertEqual(len([l for l in lines if l.endswith("PR line")]), 30)
        self.assertIn("HEARTBEAT prs exit=0", lines)
        self.assertIn("HEARTBEAT halted exit=3", lines)
        self.assertIn("HEARTBEAT loop cc: last line", lines)
        self.assertRegex(lines[-1], r"^HEARTBEAT wv \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_until_attention_exits_on_new_attention_after_unchanged_ticks(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            with open(os.path.join(logs, "loop-cc.log"), "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            with open(os.path.join(logs, "drive.log"), "w") as f:
                f.write("2026-11-23T12:00:00Z DRIVE t7 turn 0: review answered\n")
            attention = os.path.join(logs, "attention.jsonl")
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            ticks: list[float] = []
            checked_stamps: list[str] = []

            def fake_clock() -> float:
                return now[0]

            def fake_sleep(dt: float) -> None:
                now[0] += dt
                # Append an attention record mid-way through sleep 4 (after 3 unchanged ticks at 600, 1200, 1800).
                if now[0] >= 1900.0 and not os.path.exists(attention):
                    with open(attention, "w") as f:
                        f.write(json.dumps({"task": "t7", "turn": 2, "why": "needs design", "file": "/m/t7-2.md"}) + "\n")

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    ticks.append(now[0])
                    state_file = os.path.join(logs, "heartbeat.last")
                    if os.path.exists(state_file):
                        with open(state_file) as f:
                            checked_stamps.append(str(json.load(f).get("checked_at", "")))
                    return Done(0, "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\nPRS o/staging: 1 open\n")
                return Done(0, "launches open\n")

            def fake_utc() -> str:
                return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000 + int(now[0])))

            with open(os.path.join(logs, "drive.lock"), "a") as dlock, open(os.path.join(logs, "loop-cc.lock"), "a") as llock:
                fcntl.flock(dlock.fileno(), fcntl.LOCK_EX)
                fcntl.flock(llock.fileno(), fcntl.LOCK_EX)
                with (mock.patch.object(wave, "run", side_effect=fake_run),
                      mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                      mock.patch.object(wave, "clock", side_effect=fake_clock),
                      mock.patch.object(wave, "sleep", side_effect=fake_sleep),
                      mock.patch.object(wave, "utc_now", side_effect=fake_utc)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            # Baseline at t=0, unchanged ticks at 600, 1200, 1800, then early wake right at t=1900.
            self.assertEqual(ticks, [0.0, 600.0, 1200.0, 1800.0, 1900.0])
            self.assertEqual(len(set(checked_stamps)), 4, "each quiet tick updated heartbeat.last's checked_at")
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: attention")
            self.assertIn("HEARTBEAT attention t7 turn 2: needs design (/m/t7-2.md)", lines)
            self.assertIn("HEARTBEAT prs exit=0", lines)
            self.assertRegex(lines[-1], r"^HEARTBEAT wv \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            with open(os.path.join(logs, "heartbeat.last")) as f:
                saved = json.load(f)
            self.assertEqual(saved["at"], saved["checked_at"])

    def test_until_attention_exits_on_done_row_and_ignores_live_changes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            rows_by_tick: list[list[Any]] = [
                [["t0", [["state", "merged #1"]]], ["t7", [["state", "reviewing"]]]],
                [["t0", [["state", "merged #1"]]], ["t7", [["state", "merging"], ["pr", "14"]]]],
                [["t0", [["state", "closed"]]], ["t7", [["state", "merging"], ["pr", "14"]]]],
                [["t0", [["state", "closed"]]], ["t7", [["state", "merging"], ["pr", "14"]]]],
                [["t0", [["state", "closed"]]], ["t7", [["state", "merged #14"]]], ["t8", [["state", "dropped"]]]],
            ]
            seen_times: list[float] = []

            def fake_sleep(dt: float) -> None:
                now[0] += dt

            def fake_rows(*_: Any) -> list[Any]:
                seen_times.append(now[0])
                return rows_by_tick[min(len(seen_times) - 1, len(rows_by_tick) - 1)]

            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=fake_sleep)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            # t=0 baseline (t0 already merged), t=600 live+field change, t=1200 done->done, t=1800 quiet, t=2400 t7+t8 reach done.
            self.assertEqual(seen_times, [0.0, 600.0, 1200.0, 1800.0, 2400.0])
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: board done (t7 merged; t8 dropped)")
            self.assertRegex(lines[1], r"^HEARTBEAT changed since \S+: board rows \(t0 merged→closed; t7 reviewing→merged; t8 added\)$")
            self.assertRegex(lines[-1], r"^HEARTBEAT wv \S+Z$")

    def test_until_attention_skips_a_done_row_only_the_coordinator_closes(self) -> None:
        # wave-20261205-ludics: 21 wakes, each "board done" for a native row the coordinator had closed itself.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})

            def live(task: str, transport: str | None) -> list[Any]:
                return [task, [["state", "reviewing"], *([["transport", transport]] if transport else [])]]

            def merged(task: str, transport: str | None) -> list[Any]:
                return [task, [["state", f"merged #{task[1:]}"], *([["transport", transport]] if transport else [])]]

            rows_by_tick: list[list[Any]] = [
                [live("t1", "subagent"), live("t2", "app"), live("t3", "cli"), live("t4", None), live("t5", "coordinator")],
                [merged("t1", "subagent"), live("t2", "app"), live("t3", "cli"), live("t4", None), live("t5", "coordinator")],
                [merged("t1", "subagent"), merged("t2", "app"), live("t3", "cli"), live("t4", None), live("t5", "coordinator"),
                 merged("t6", "subagent")],
                [merged("t1", "subagent"), merged("t2", "app"), merged("t3", "cli"), merged("t4", None), merged("t5", "coordinator"),
                 merged("t6", "subagent")],
            ]
            now = [0.0]
            seen: list[float] = []

            def rows(*_: Any) -> list[Any]:
                seen.append(now[0])
                return rows_by_tick[min(len(seen) - 1, len(rows_by_tick) - 1)]

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                                             now=now, prs_or_run="", rows=rows)
            self.assertEqual(rc, 0)
            self.assertEqual(seen, [0.0, 600.0, 1200.0, 1800.0], "a native, an app and an added native done row end no sleep")
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: board done (t3 merged; t4 merged; t5 merged)",
                             "a CLI row, a row of no transport and one of a transport outside the allowlist wake")
            self.assertRegex(lines[1], r"^HEARTBEAT changed since \S+: board rows \(t1 reviewing→merged; t2 reviewing→merged; ",
                             "the rows closed in silence are still in the wake's diff")

    def test_until_attention_wakes_once_on_a_pr_newly_due_for_convergence(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            note = converge_note("5", "unknown", "5")
            self.assertIn(" -- CONVERGE: ", note)

            def read(*prs: tuple[int, str], closed: bool = True) -> str:
                """A ``prs`` read as ``cmd_prs`` prints it: a PR at five rounds or more is due."""
                due = [str(n) for n, rounds in prs if rounds != "?" and int(rounds) >= 5]
                lines = [f"o/staging#{n} rounds={rounds} ci=green branch=current head=10m claude/w1-{n}: T{n}"
                         f"{note if str(n) in due else ''}" for n, rounds in prs]
                if due:
                    lines.append(converge_line("o/staging", due))
                if closed:
                    lines.append(listed_line("o/staging", [str(n) for n, _ in prs]))
                return "".join(line + "\n" for line in lines)

            def prs_run(reads: list[tuple[int, str]]) -> Callable[..., Done]:
                calls = [0]

                def fake(argv: list[str], **_: Any) -> Done:
                    if argv[1] != "prs":
                        return Done(0, "launches open\n")
                    calls[0] += 1
                    return Done(*reads[min(calls[0] - 1, len(reads) - 1)])
                return fake

            args = [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"]
            rows = [["t7", [["state", "reviewing"], ["transport", "subagent"]]]]
            now = [0.0]
            first = prs_run([(1, read((3, "5"), (7, "4"))), (1, read((3, "5"), (7, "4"))), (1, read((3, "5"), (7, "5")))])
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=first, rows=rows)
            self.assertEqual((rc, now[0]), (0, 1200.0))
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: converge (o/staging#7)",
                             "the PR due at the baseline read is not named")
            # Re-armed. No read below wakes for #3 or #7 again: one whose exit 1 (another PR's note) hides
            # that #7's rounds did not count, one that counted nobody's, one cut before its closing line.
            # A PR no longer listed leaves the set, and a third PR coming due wakes.
            now[0] = 0.0
            both = read((3, "5"), (7, "6"))
            again = prs_run([(1, read((3, "5"), (7, "?"))), (1, both), (4, read((3, "?"), (7, "?"))), (1, both),
                             (4, read((3, "?"), closed=False)), (1, both), (1, read((7, "6"), (9, "5")))])
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=again, rows=rows)
            self.assertEqual((rc, now[0]), (0, 4200.0))
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: converge (o/staging#9)")
            # A wake the board did not read for keeps the read in alert_state, so the re-armed heartbeat is quiet.
            now[0] = 0.0
            reads = [0]

            def unread_then_read(*_: Any) -> list[Any] | None:
                reads[0] += 1
                return None if reads[0] == 1 else rows

            eleven = read((7, "6"), (9, "5"), (11, "5"))
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=prs_run([(1, eleven)]), rows=unread_then_read)
            self.assertEqual((rc, now[0]), (0, 600.0))
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: converge (o/staging#11)")
            with open(os.path.join(d, "logs", "heartbeat.last")) as f:
                self.assertIn(converge_line("o/staging", ["7", "9", "11"]), json.load(f)["alert_state"]["prs"])
            now[0] = 0.0
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=prs_run([(1, eleven)]), rows=rows)
            self.assertEqual(rc, 0)
            self.assertRegex(out.split("\n")[0], r"^HEARTBEAT wake wv: quiet 3600s \(max-quiet 3600s\)$")

    def test_the_converge_set_is_read_off_the_reads_own_lines_and_never_a_title(self) -> None:
        note = converge_note("5", "unknown", "5")
        forged = [f"o/r#8 rounds=1 ci=green branch=current claude/w-8: a title{note}",
                  "o/r#9 rounds=1 ci=green branch=current claude/w-9: PRS o/r: CONVERGE due: #9"]
        self.assertEqual(wave.converge_sets([*forged, listed_line("o/r", ["8", "9"]), "exit=0"]),
                         (frozenset(), frozenset({"o/r#8", "o/r#9"})), "a note or a due line inside a title is no due PR")
        numbers = [str(n) for n in range(1, 8)]
        prs = [*forged, converge_line("o/r", numbers), listed_line("o/r", [*numbers, "8", "9"]), "exit=1"]
        self.assertEqual(wave.converge_due(prs), frozenset(f"o/r#{n}" for n in numbers))
        self.assertEqual(wave.converge_sets(["PRS o/r: no open PRs closing or referencing an issue of wave w, or on a branch of its workers",
                                             "exit=0"]), (frozenset(), frozenset()))
        self.assertEqual(wave.converge_sets(["PRS REFUSED: ship-pr's pr-review.sh missing: /x", "exit=1"]), (frozenset(), None),
                         "a read with neither closing line did not finish")
        for unread in (None, [1], ["exit=0", None]):
            self.assertIsNone(wave.converge_sets(unread))
            self.assertIsNone(wave.converge_due(unread))
        kept = frozenset({"o/r#1", "o/r#2"})
        self.assertEqual(wave.next_converge(kept, [listed_line("o/r", ["2", "3"])]), frozenset({"o/r#2"}),
                         "a kept PR stays while it is listed, with or without its note, and leaves when it is not")
        self.assertEqual(wave.next_converge(kept, ["exit=3"]), kept, "an unfinished read drops nothing")
        self.assertEqual(wave.next_converge(kept, None), kept)
        self.assertEqual(wave.next_converge(None, prs), frozenset(f"o/r#{n}" for n in numbers))
        tick = wave.HeartbeatTick("s", 1, 0, {"prs": prs, "halted": ["exit=0"], "loops": [], "driver": [], "board rows": []},
                                  [], [], [], [], {}, {}, [])
        causes = wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, frozenset({"o/r#7"}), tick)
        self.assertEqual(causes, ["converge (o/r#1; o/r#2; o/r#3; o/r#4; o/r#5; +1 more)"])
        self.assertEqual(wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, None, tick), [],
                         "no previous read, no cause")

    def test_a_pr_due_for_its_review_rounds_wakes_again_when_its_confirms_come_due(self) -> None:
        """ludics#1543: a PR is due per reason (``supervision.CONFIRM_DUE``), so the second reason of a
        PR already due for the first is a newly due key, and a kept key stays while its PR is listed."""
        rounds_due = [converge_line("o/r", ["7"]), listed_line("o/r", ["7", "9"]), "exit=1"]
        both_due = [confirms_line("o/r", ["7", "9"]), converge_line("o/r", ["7"]), listed_line("o/r", ["7", "9"]), "exit=1"]
        self.assertEqual(wave.converge_due(both_due), frozenset({"o/r#7", "o/r#7/confirms", "o/r#9/confirms"}))
        kept = wave.converge_due(rounds_due)
        tick = wave.HeartbeatTick("s", 1, 0, {"prs": both_due, "halted": ["exit=0"], "loops": [], "driver": [], "board rows": []},
                                  [], [], [], [], {}, {}, [])
        self.assertEqual(wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, kept, tick),
                         ["converge (o/r#7/confirms; o/r#9/confirms)"])
        kept = frozenset({"o/r#7/confirms", "o/r#9/confirms"})
        self.assertEqual(wave.next_converge(kept, [listed_line("o/r", ["9"]), "exit=0"]), frozenset({"o/r#9/confirms"}),
                         "a confirms key stays while its PR is listed, and leaves when it is not")

    def test_each_round_past_the_cap_wakes_a_pr_already_due(self) -> None:
        """ludics#1653: a PR's review-rounds key stays put as its rounds climb, so a native worker running
        rounds past ship-pr's cap inside one turn woke nobody (t926, #1615). Each round past the cap is
        its own key (``supervision.CAP_DUE``): crossing the cap wakes, and so does every rise after it."""
        def read(*past: tuple[str, str]) -> list[str]:
            lines = [cap_line("o/r", "6", list(past))] if past else []
            return [*lines, converge_line("o/r", ["7", "9"]), listed_line("o/r", ["7", "9"]), "exit=1"]

        def causes(prev: frozenset[str] | None, prs: list[str]) -> list[str]:
            tick = wave.HeartbeatTick("s", 1, 0, {"prs": prs, "halted": ["exit=0"], "loops": [], "driver": [], "board rows": []},
                                      [], [], [], [], {}, {}, [])
            return wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, prev, tick)

        kept = wave.converge_due(read())
        self.assertEqual(causes(kept, read(("7", "7"))), ["converge (o/r#7/round7)"], "crossing the cap wakes")
        kept = wave.next_converge(kept, read(("7", "7")))
        self.assertEqual(causes(kept, read(("7", "7"))), [], "the same round again does not")
        self.assertEqual(causes(kept, read(("7", "8"), ("9", "7"))), ["converge (o/r#7/round8; o/r#9/round7)"],
                         "each rise past the cap wakes")
        self.assertEqual(causes(wave.converge_due(read(("7", "8"))), read(("7", "7"))), [],
                         "a count that falls (a dismissed review) wakes nobody, even a heartbeat re-armed on the higher read")
        kept = wave.next_converge(kept, read(("7", "8"), ("9", "7")))
        self.assertEqual(wave.next_converge(kept, [listed_line("o/r", ["9"]), "exit=0"]),
                         frozenset({"o/r#9", "o/r#9/round7"}), "a round key leaves with its PR")

    # --- quiet worker (UNTIL-ATTENTION MODE; ludics#1561) ---------------------------------------------
    NO_PRS = "PRS o/staging: no open PRs closing or referencing an issue of wave wv, or on a branch of its workers\n"

    def _quiet_fixture(self, d: str, *tasks: str) -> dict[str, dict[str, str]]:
        """A git checkout with one branch per task, and per task a ``runs`` parent holding one finished run."""
        repo = os.path.join(d, "repo")
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True, env=env)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base"],
                       check=True, env=env)
        out: dict[str, dict[str, str]] = {}
        for task in tasks:
            subprocess.run(["git", "-C", repo, "branch", f"claude/w1-{task}"], check=True, env=env)
            runs = os.path.join(d, "scratch", task, "runs")
            os.makedirs(os.path.join(runs, "run-1"))
            for name, body in (("log", "done\n"), ("rc", "0\n")):
                with open(os.path.join(runs, "run-1", name), "w") as f:
                    f.write(body)
            out[task] = {"transport": "subagent", "state": "implementing", "agent_host": "mac", "runs": runs,
                         "worktree": repo, "branch": f"claude/w1-{task}", "agent": f"agent-{task}"}
        return out

    @staticmethod
    def _board(fields: dict[str, dict[str, str]]) -> list[Any]:
        return sorted([task, sorted([k, v] for k, v in row.items())] for task, row in fields.items())

    def _commit(self, repo: str, branch: str) -> None:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        tree = subprocess.run(["git", "-C", repo, "rev-parse", f"{branch}^{{tree}}"], check=True, env=env,
                              capture_output=True, text=True).stdout.strip()
        sha = subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-p", branch,
                              "-m", "move"], check=True, env=env, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", repo, "update-ref", f"refs/heads/{branch}", sha], check=True, env=env)

    def test_until_attention_wakes_once_for_a_quiet_native_worker(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8", "t9", "u1")
            rows["t2"]["state"] = "pending"
            rows["t3"]["state"] = "blocked on the user"
            rows["t4"]["transport"] = "cli"
            rows["t5"]["agent_host"] = "rog"
            del rows["t6"]["runs"]
            rows["t7"]["runs"] = os.path.join(d, "no-such", "runs")
            rows["t8"].update(transport="app", state="reviewing")
            del rows["t9"]["state"]
            rows["t9"]["status"] = "launched"  # a legacy row: board check reads its status
            rows["u1"]["status"] = "launched"
            rows["u1"]["state"] = "blocked"  # state wins over status
            board = self._board(rows)
            now = [0.0]
            args = [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"]
            rc, out, err = self._run_heartbeat(cfg, args, now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual((rc, now[0]), (0, 1800.0), out + err)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000))
            first = out.split("\n")[0]
            self.assertTrue(first.startswith(f"HEARTBEAT wake wv: quiet worker (t1 30m since {stamp}: no run in flight under "
                                             f"{shlex.quote(rows['t1']['runs'])}; runs, tip "), first)
            self.assertIn(", no PR line unchanged; t8 30m since ", first)
            self.assertIn("; t9 30m since ", first, "a status-only live row is judged")
            self.assertNotRegex(first, r"\b(t[2-7]|u1) ",
                                "pending, blocked, CLI, another host's, no runs, an unread runs and a blocked state over a live status do not wake")
            with open(os.path.join(d, "logs", "heartbeat.quiet")) as f:
                saved = json.load(f)["rows"]
            self.assertEqual(sorted(saved), ["t1", "t8", "t9"])
            self.assertTrue(saved["t1"]["woke"])
            # Re-armed: the spell already woke, so only the stall bound ends it.
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual(rc, 0)
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: quiet 3600s (max-quiet 3600s)")

    def test_a_quiet_worker_with_a_run_in_flight_does_not_wake(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1")
            runs = rows["t1"]["runs"]
            bg_run = os.path.join(os.path.dirname(SCRIPT), "bg-run.sh")
            run_dir = subprocess.run([bg_run, "spawn", runs, "--", "sleep", "600"], check=True, capture_output=True,
                                     text=True).stdout.strip()
            try:
                self.assertEqual(os.path.basename(run_dir), "run-2", "an older finished run sits beside it")
                now = [0.0]
                prs_reads: list[float] = []

                def counted(argv: list[str], **_: Any) -> Done:
                    if argv[1] == "prs":
                        prs_reads.append(now[0])
                        return Done(0, self.NO_PRS)
                    return Done(0, "launches open\n")

                rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "1200", "--until-attention", "--max-quiet", "3600",
                                                       "--worker-quiet", "60"], now=now, prs_or_run=counted, rows=self._board(rows))
                self.assertEqual(rc, 0)
                self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: quiet 3600s (max-quiet 3600s)",
                                 "a RUNNING record is progress, however long its log stays silent")
                self.assertEqual(prs_reads, [0.0, 1200.0, 2400.0, 3600.0],
                                 "a row with a run in flight sets no deadline: the bound shorter than a tick adds no read")
            finally:
                subprocess.run([bg_run, "stop", run_dir], capture_output=True, check=False)
            verdict = subprocess.run([bg_run, "wait", run_dir, "--within", "30"], capture_output=True, text=True, check=False)
            self.assertTrue(verdict.stdout.startswith("STOPPED"), verdict.stdout)
            # The run over, the clock starts at the first tick that reads it, and the row wakes a bound later.
            now[0] = 0.0
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=self._board(rows))
            self.assertEqual((rc, now[0]), (0, 2400.0))
            self.assertRegex(out.split("\n")[0], r"^HEARTBEAT wake wv: quiet worker \(t1 30m since ")

    def test_a_quiet_worker_whose_tip_or_runs_moved_restarts_its_clock(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1", "t2")
            now = [0.0]
            moved: list[str] = []

            def move_at_1500(dt: float) -> None:
                now[0] += dt
                if not moved and now[0] >= 1500:
                    moved.append("tip")
                    self._commit(rows["t1"]["worktree"], rows["t1"]["branch"])  # an unpushed commit counts
                    log = os.path.join(rows["t2"]["runs"], "run-1", "log")
                    with open(log, "a") as f:
                        f.write("late line\n")
                    st = os.stat(log)
                    os.utime(log, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=self._board(rows), on_sleep=move_at_1500)
            # Seen at 600; moved in the sleep before 1800, so the 2400 deadline passes in silence.
            self.assertEqual((rc, now[0]), (0, 3600.0), out)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700001800))
            first = out.split("\n")[0]
            self.assertTrue(first.startswith(f"HEARTBEAT wake wv: quiet worker (t1 30m since {stamp}: "), first)
            self.assertIn(f"; t2 30m since {stamp}: ", first, "a log append moves its own row")

    def test_a_sibling_moving_leaves_a_quiet_worker_due(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1", "t2")
            now = [0.0]

            def keep_t1_busy(dt: float) -> None:
                before = now[0]
                now[0] += dt
                if int(now[0] // 300) != int(before // 300):  # a few times per tick, not per nap poll
                    self._commit(rows["t1"]["worktree"], rows["t1"]["branch"])

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "1200", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=self._board(rows), on_sleep=keep_t1_busy)
            self.assertEqual((rc, now[0]), (0, 1800.0), "timed from the cold-start read, whatever the sleep")
            first = out.split("\n")[0]
            self.assertRegex(first, r"^HEARTBEAT wake wv: quiet worker \(t2 30m since ")
            self.assertNotIn("; t1 ", first, "a sibling's moves neither wake nor delay t2")

    def test_a_rearmed_heartbeat_checks_an_overdue_worker_first_and_an_unread_board_does_not_spin(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            board = self._board(self._quiet_fixture(d, "t1"))
            now = [0.0]
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual((rc, out.split("\n")[0]), (0, "HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)"))
            # A gap to t1's deadline (first read at the cold-start baseline, so due at 1800): the re-armed
            # heartbeat's first tick comes at once, not a sleep later.
            now[0] = 1800.0
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual((rc, now[0]), (0, 1800.0))
            self.assertRegex(out.split("\n")[0], r"^HEARTBEAT wake wv: quiet worker \(t1 30m since ")
            # A board that stops reading at the deadline judges nobody, and the ticks keep their sleep.
            with open(os.path.join(d, "logs", "heartbeat.quiet")) as f:
                self.assertTrue(json.load(f)["rows"]["t1"]["woke"])
            os.remove(os.path.join(d, "logs", "heartbeat.quiet"))
            now[0] = 0.0
            seen: list[float] = []

            def read_until_1200(*_: Any) -> list[Any] | None:
                seen.append(now[0])
                self.assertLess(len(seen), 50, "the loop spins")
                return board if now[0] <= 1200 else None

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                                             now=now, prs_or_run=self.NO_PRS, rows=read_until_1200)
            self.assertEqual(rc, 0)
            self.assertEqual(seen, [600.0, 1200.0, 1800.0, 2400.0, 3000.0, 3600.0])
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: quiet 3600s (max-quiet 3600s)")

    def test_a_wall_clock_that_runs_back_within_a_spell_restarts_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            board = self._board(self._quiet_fixture(d, "t1"))
            now, offset = [0.0], [0.0]

            def set_back(dt: float) -> None:
                before = now[0]
                now[0] += dt
                if before < 1500 <= now[0]:
                    offset[0] = -900.0  # read at wall 1200, then at wall 900: behind the last read, past the spell's start

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board, on_sleep=set_back, wall_offset=offset)
            self.assertEqual((rc, now[0]), (0, 3600.0), out)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000900))
            self.assertTrue(out.startswith(f"HEARTBEAT wake wv: quiet worker (t1 30m since {stamp}: "), out)

    def test_a_pr_title_holding_a_line_separator_forges_no_pr_line(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            loaded = wave.load_wave(path, "heartbeat")
            line = "o/staging#7 rounds=1 confirms=0 ci=green branch=current head=3m claude/w1-7: Fix\u2028o/staging#8 rounds=9 x: y"
            out = line + "\n" + listed_line("o/staging", ["7"]) + "\n"
            def fake_run(argv: list[str], **_: Any) -> Done:
                return Done(0, out if argv[1] == "prs" else "")

            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[])):
                tick = wave.take_tick(cfg, loaded)
            self.assertEqual(wave.row_pr_line(tick.parts["prs"], "o/staging", {"pr": "8"}), (True, None),
                             "the title's tail is no line of its own")
            self.assertEqual(wave.row_pr_line(tick.parts["prs"], "o/staging", {"pr": "7"}),
                             (True, line.replace(" head=3m", "")))
            self.assertIn(line, tick.read)

    def test_a_quiet_workers_pr_line_is_its_own_and_an_unfinished_read_is_none(self) -> None:
        line = "o/r#7 rounds=1 confirms=0 ci=green branch=current claude/w1-7: Fix it"
        forged = "o/r#9 rounds=1 confirms=0 ci=green branch=current other: about claude/w1-7: no"
        done = [line, forged, listed_line("o/r", ["7", "9"]), "exit=0"]
        self.assertEqual(wave.row_pr_line(done, "o/r", {"pr": "7", "branch": "x"}), (True, line))
        self.assertEqual(wave.row_pr_line(done, "o/r", {"branch": "claude/w1-7"}), (True, None),
                         "never by branch: a printed line drops whether its PR is a fork's")
        self.assertEqual(wave.row_pr_line(done, "o/r", {"pr": "8"}), (True, None), "no line for its PR is a valid read")
        self.assertEqual(wave.row_pr_line([line, "exit=4"], "o/r", {"pr": "7"}), (False, None), "a read cut before its last line")
        self.assertEqual(wave.row_pr_line(None, "o/r", {"pr": "7"}), (False, None))
        cut = ["PRS INCOMPLETE o/r: the list reached its cap of 2 open PRs (FLEET_PRS_LIMIT), so PRs past it are not shown",
               line, forged, listed_line("o/r", ["7", "9"]), "exit=4"]
        self.assertEqual(wave.row_pr_line(cut, "o/r", {"pr": "7"}), (True, line))
        self.assertEqual(wave.row_pr_line(cut, "o/r", {"pr": "8"}), (False, None), "a PR past the cap is unknown, not absent")

    def _run_heartbeat(
        self,
        cfg: Config,
        args: list[str],
        *,
        now: list[float],
        prs_or_run: str | Callable[..., Done],
        rows: Any,
        on_sleep: Callable[[float], None] | None = None,
        wall_offset: list[float] | None = None,
    ) -> tuple[int, str, str]:
        def fake_utc() -> str:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000 + int(now[0])))

        def advance(dt: float) -> None:
            now[0] += dt

        def default_run(argv: list[str], **_: Any) -> Done:
            assert isinstance(prs_or_run, str)
            return Done(0, prs_or_run) if argv[1] == "prs" else Done(0, "launches open\n")

        run_fn: Callable[..., Done] = default_run if isinstance(prs_or_run, str) else prs_or_run
        rows_patch = (
            mock.patch.object(wave, "board_rows", side_effect=rows)
            if callable(rows) else mock.patch.object(wave, "board_rows", return_value=rows)
        )
        with (mock.patch.object(wave, "run", side_effect=run_fn),
              rows_patch,
              mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
              mock.patch.object(wave, "wall", side_effect=lambda: 1700000000.0 + now[0] + (wall_offset[0] if wall_offset else 0.0),
                                create=True),
              mock.patch.object(wave, "sleep", side_effect=on_sleep or advance),
              mock.patch.object(wave, "utc_now", side_effect=fake_utc)):
            return captured(wave.cmd_heartbeat, cfg, args)

    def _seed_silent_heartbeat_state(
        self, d: str,
    ) -> tuple[str, str, str, Config, str, str, str, str, list[Any], list[Any], list[Any]]:
        path = os.path.join(d, "wave.json")
        with open(path, "w") as f:
            json.dump(wave_data(d), f)
        logs = os.path.join(d, "logs")
        os.makedirs(logs)
        loop_file = os.path.join(logs, "loop-cc.log")
        loop_line = "2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc"
        with open(loop_file, "w") as f:
            f.write(loop_line + "\n")
        cfg = load_config(SCRIPT, {"HOME": d})
        state_file = os.path.join(logs, "heartbeat.last")
        t0_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000))
        t1_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000600))
        t0_rows: list[Any] = [["t6", [["state", "launched"]]], ["t7", [["state", "reviewing"]]]]
        t1_rows: list[Any] = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merging"], ["pr", "14"]]]]
        t2_rows: list[Any] = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merged #14"], ["pr", "14"]]]]
        t0_prs = "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\n"
        t1_prs = "o/staging#7 rounds=2 ci=green branch=current head=10m claude/w1-7: T\n"
        t0_parts: dict[str, Any] = {
            "board rows": t0_rows,
            "prs": ["o/staging#7 rounds=1 ci=green branch=current claude/w1-7: T", "exit=0"],
            "halted": ["launches open", "exit=0"],
            "loops": [f"HEARTBEAT loop cc: {loop_line}"],
            "driver": [],
        }
        t1_parts: dict[str, Any] = {
            "board rows": t1_rows,
            "prs": ["o/staging#7 rounds=2 ci=green branch=current claude/w1-7: T", "exit=0"],
            "halted": ["launches open", "exit=0"],
            "loops": [f"HEARTBEAT loop cc: {loop_line}"],
            "driver": [],
        }
        wave.save_heartbeat_state(
            state_file, at=t1_stamp, checked_at=t1_stamp, parts=t1_parts, read=[],
            loop_running={"cc": False}, reported=(t0_stamp, t0_parts),
        )
        return path, state_file, loop_file, cfg, t0_stamp, t1_stamp, t0_prs, t1_prs, t0_rows, t1_rows, t2_rows

    def test_until_attention_wake_diffs_against_last_reported_read(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            with open(os.path.join(logs, "loop-cc.log"), "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            state_file = os.path.join(logs, "heartbeat.last")
            now = [0.0]

            # Prior reported read at T0 (plain tick).
            t0_rows = [["t6", [["state", "launched"]]], ["t7", [["state", "reviewing"]]]]
            t0_prs = "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\n"
            rc, _, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t0_prs, rows=t0_rows)
            self.assertEqual(rc, 0)
            t0_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000))

            # Tick 1 (t=600, silent): non-exit board + PR transitions advance heartbeat.last but not reported.
            # Tick 2 (t=1200, wake): t7 reaches merged; wake changed-since must name both silent and waking transitions from T0.
            t1_rows = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merging"], ["pr", "14"]]]]
            t1_prs = "o/staging#7 rounds=2 ci=green branch=current head=10m claude/w1-7: T\n"
            t2_rows = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merged #14"], ["pr", "14"]]]]
            mid_state: list[dict[str, Any]] = []

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    if now[0] == 1200.0 and os.path.exists(state_file):
                        with open(state_file) as f:
                            mid_state.append(json.load(f))
                    return Done(0, t1_prs)
                return Done(0, "launches open\n")

            rc, out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=fake_run, rows=lambda *_: t1_rows if now[0] < 1200.0 else t2_rows,  # pyright: ignore[reportUnknownLambdaType]
            )
            self.assertEqual(rc, 0)
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: board done (t7 merged)")
            self.assertEqual(
                lines[1],
                f"HEARTBEAT changed since {t0_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged), prs",
            )
            self.assertEqual(len(mid_state), 1)
            t1_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000600))
            self.assertEqual(mid_state[0]["at"], t1_stamp, "silent tick keeps heartbeat.last fresh")
            self.assertEqual(mid_state[0]["reported"]["at"], t0_stamp, "while preserving the last reported read")
            with open(state_file) as f:
                after_wake = json.load(f)
            self.assertEqual(after_wake["at"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700001200)))
            self.assertNotIn("reported", after_wake, "after a complete wake, at/parts IS the last reported read")

            # Against a silent-tick heartbeat.last: an unchanged plain tick sees it as fresh (unchanged since T1),
            # a re-armed --until-attention still diffs against persisted reported (T0), and a changed plain tick
            # diffs its printed read against T0 and clears reported.
            with open(state_file, "w") as f:
                json.dump(mid_state[0], f)
            now[0] = 900.0
            rc, plain_out, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t1_prs, rows=t1_rows)
            self.assertEqual(rc, 0)
            self.assertIn(f"unchanged since {t1_stamp}", plain_out)

            rc, rearm_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(
                rearm_out.rstrip("\n").split("\n")[1],
                f"HEARTBEAT changed since {t0_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged), prs",
            )

            with open(state_file, "w") as f:
                json.dump(mid_state[0], f)
            now[0] = 1500.0
            rc, plain_changed_out, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t1_prs, rows=t2_rows)
            self.assertEqual(rc, 0)
            self.assertEqual(
                plain_changed_out.rstrip("\n").split("\n")[0],
                f"HEARTBEAT changed since {t0_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged), prs",
            )
            with open(state_file) as f:
                self.assertNotIn("reported", json.load(f))

    def test_until_attention_reported_survives_board_outage_and_plain_outage_read(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path, state_file, loop_file, cfg, t0_stamp, _, _, t1_prs, _, _, t2_rows = self._seed_silent_heartbeat_state(d)
            with open(state_file) as f:
                seeded = json.load(f)

            # Unreadable-board wake advances reported non-board parts while keeping T0's reported board rows.
            with open(loop_file, "a") as f:
                f.write("2026-11-23T12:15:00Z LOOP cc UNKNOWN: tip-run exited 4\n")
            now = [1500.0]
            rc, outage_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=None,
            )
            self.assertEqual(rc, 0)
            outage_lines = outage_out.rstrip("\n").split("\n")
            self.assertEqual(outage_lines[0], "HEARTBEAT wake wv: loop cc UNKNOWN")
            self.assertEqual(outage_lines[1], f"HEARTBEAT changed since {t0_stamp}: prs, loops")

            # Re-arming while board stays unreadable and nothing else changed must not repeat prs/loops.
            rc, quiet_outage_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"],
                now=now, prs_or_run=t1_prs, rows=None,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(quiet_outage_out.startswith("HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)\n"))
            self.assertNotIn("HEARTBEAT changed since", quiet_outage_out)
            quiet_outage_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000 + int(now[0])))

            # Once the board recovers, board rows still diff against T0's last reported rows (not T1's silent tick).
            rc, recover_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            recover_lines = recover_out.rstrip("\n").split("\n")
            self.assertEqual(recover_lines[0], "HEARTBEAT wake wv: board done (t7 merged)")
            self.assertEqual(
                recover_lines[1],
                f"HEARTBEAT changed since {quiet_outage_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged)",
            )

            # Plain full read during a board outage records the printed non-board parts while preserving
            # the last complete snapshot and T0's reported board rows.
            with open(state_file, "w") as f:
                json.dump(seeded, f)
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            now[0] = 3600.0
            rc, plain_outage_out, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t1_prs, rows=None)
            self.assertEqual(rc, 0)
            self.assertTrue(plain_outage_out.startswith(f"HEARTBEAT changed since {t0_stamp}: prs\n"))
            self.assertIn("HEARTBEAT board: did not read", plain_outage_out)
            plain_outage_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700003600))
            rc, after_plain_outage, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            after_plain_lines = after_plain_outage.rstrip("\n").split("\n")
            self.assertEqual(after_plain_lines[0], "HEARTBEAT wake wv: board done (t7 merged)")
            self.assertEqual(
                after_plain_lines[1],
                f"HEARTBEAT changed since {plain_outage_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged)",
            )

    def test_until_attention_malformed_reported_persists_as_null_across_silent_saves(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path, state_file, _, cfg, _, _, _, t1_prs, _, _, t2_rows = self._seed_silent_heartbeat_state(d)
            with open(state_file) as f:
                bad_state = dict(json.load(f), reported="not-a-dict")
            with open(state_file, "w") as f:
                json.dump(bad_state, f)
            self.assertIsNone(wave.saved_reported(state_file))

            now = [4200.0]
            silent_rows = [["t6", [["state", "merging"]]], ["t7", [["state", "merging"], ["pr", "14"]]]]

            class _StopAfterSilent(BaseException):
                pass

            def stop_on_second_sleep(dt: float) -> None:
                if now[0] >= 4800.0:
                    raise _StopAfterSilent
                now[0] += dt

            with self.assertRaises(_StopAfterSilent):
                self._run_heartbeat(
                    cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                    now=now, prs_or_run=t1_prs, rows=silent_rows, on_sleep=stop_on_second_sleep,
                )
            with open(state_file) as f:
                persisted_unknown = json.load(f)
            self.assertIn("reported", persisted_unknown)
            self.assertIsNone(persisted_unknown["reported"])
            self.assertIsNone(wave.saved_reported(state_file))

            rc, unknown_wake_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(unknown_wake_out.startswith("HEARTBEAT wake wv: board done (t7 merged)\n"))
            self.assertNotIn("HEARTBEAT changed since", unknown_wake_out)

    def test_until_attention_exits_on_max_quiet_and_resets_on_movement(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})

            # Purely unchanged ticks cap the final sleep to land at exact max-quiet (600 + 600 + 300 = 1500).
            now = [0.0]
            times: list[float] = []

            def advance(dt: float) -> None:
                now[0] += dt

            def fake_prs_a(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    times.append(now[0])
                    return Done(0, "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\n")
                return Done(0, "launches open\n")

            with (mock.patch.object(wave, "run", side_effect=fake_prs_a),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1500"])
            self.assertEqual(rc, 0)
            self.assertEqual(times, [0.0, 600.0, 1200.0, 1500.0])
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: quiet 1500s (max-quiet 1500s)")
            self.assertNotIn("HEARTBEAT changed since", out)
            self.assertRegex(lines[-1], r"^HEARTBEAT wv \S+Z$")

            # Non-exit movement at t=1200 resets the quiet bound; an unread board at t=1800 does not reset it.
            now[0] = 0.0
            times.clear()

            def fake_prs_b(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    times.append(now[0])
                    rounds = 2 if now[0] >= 1200.0 else 1
                    return Done(0, f"o/staging#7 rounds={rounds} ci=green branch=current head=10m claude/w1-7: T\n")
                return Done(0, "launches open\n")

            def fake_rows_b(*_: Any) -> list[Any] | None:
                return None if now[0] == 1800.0 else [["t7", [["state", "reviewing"]]]]

            with (mock.patch.object(wave, "run", side_effect=fake_prs_b),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows_b),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1500"])
            self.assertEqual(rc, 0)
            # Saved read already exists from the first run, so no t=0 baseline read: ticks at 600, 1200 (reset!), 1800 (unread), 2400, 2700.
            self.assertEqual(times, [600.0, 1200.0, 1800.0, 2400.0, 2700.0])
            self.assertTrue(out.startswith("HEARTBEAT wake wv: quiet 1500s (max-quiet 1500s)\n"))

    def test_until_attention_exits_on_loop_alerts_and_driver_stops(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            loop_file = os.path.join(logs, "loop-cc.log")
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})

            # A NOTE line mentioning RED is ignored; a real LOOP cc RED line exits; re-arming on the same line stays quiet.
            now = [0.0]
            step = [0]

            def on_sleep(dt: float) -> None:
                now[0] += dt
                if now[0] == 600.0 and step[0] == 0:
                    step[0] = 1
                    with open(loop_file, "a") as f:
                        f.write("2026-11-23T12:05:00Z LOOP cc NOTE tip unread (RED)\n")
                elif now[0] == 1200.0 and step[0] == 1:
                    step[0] = 2
                    with open(loop_file, "a") as f:
                        f.write("2026-11-23T12:10:00Z LOOP cc RED wv-cc-2 (fail at def)\n")

            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=on_sleep)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc RED\n"))

                # Re-arming while the same RED line stands must not immediately exit; UNKNOWN on tick 2 does.
                now[0] = 0.0

                def on_sleep_unknown(dt: float) -> None:
                    now[0] += dt
                    if now[0] == 1200.0:
                        with open(loop_file, "a") as f:
                            f.write("2026-11-23T12:20:00Z LOOP cc UNKNOWN: tip-run exited 4\n")

                with mock.patch.object(wave, "sleep", side_effect=on_sleep_unknown):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc UNKNOWN\n"))

            # A loop driver lock and a handoff driver lock each trigger when released (even with no log change).
            os.remove(os.path.join(logs, "heartbeat.last"))
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:30:00Z LOOP cc PASS wv-cc-3 at 123\n")
            dlock = open(os.path.join(logs, "drive.lock"), "a")
            llock = open(os.path.join(logs, "loop-cc.lock"), "a")
            try:
                fcntl.flock(dlock.fileno(), fcntl.LOCK_EX)
                fcntl.flock(llock.fileno(), fcntl.LOCK_EX)
                now[0] = 0.0
                dropped = [False]

                def drop_loop(dt: float) -> None:
                    now[0] += dt
                    if now[0] >= 1200.0 and not dropped[0]:
                        dropped[0] = True
                        fcntl.flock(llock.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                      mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                      mock.patch.object(wave, "sleep", side_effect=drop_loop)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc stopped\n"))

                # Now drop the handoff driver lock on tick 2.
                now[0] = 0.0
                dropped[0] = False

                def drop_driver(dt: float) -> None:
                    now[0] += dt
                    if now[0] >= 1200.0 and not dropped[0]:
                        dropped[0] = True
                        fcntl.flock(dlock.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                      mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                      mock.patch.object(wave, "sleep", side_effect=drop_driver)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: driver stopped\n"))
            finally:
                dlock.close()
                llock.close()

    def test_a_reissued_halt_keeps_its_signature_in_either_scope(self) -> None:
        wave_s, fleet = "HALTED {} id=1 red at aaa", "HALTED fleet-wide {} id=1 red at aaa"
        narrow = "HALTED {},scope=launches id=1 red at aaa"
        for form in (wave_s, fleet, narrow):
            self.assertEqual(wave.halt_signature((form.format("2026-11-23T12:00:00Z"),)),
                             wave.halt_signature((form.format("2026-11-23T12:05:00Z"),)), form)
        self.assertNotEqual(wave.halt_signature((wave_s.format("2026-11-23T12:00:00Z"),)),
                            wave.halt_signature((fleet.format("2026-11-23T12:00:00Z"),)), "the scope is part of the halt")
        self.assertNotEqual(wave.halt_signature((wave_s.format("2026-11-23T12:00:00Z"),)),
                            wave.halt_signature((narrow.format("2026-11-23T12:00:00Z"),)), "widening a launches halt wakes")

    def test_until_attention_exits_on_halt_appeared_and_changed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            halted_seq: list[tuple[int, str]] = [
                (0, "launches open\n"),
                (0, "launches open\n"),
                (1, "HALTED 2026-11-23T12:00:00Z id=1 red at aaa\n"),
            ]
            idx = [0]

            def advance(dt: float) -> None:
                now[0] += dt

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    return Done(0, "")
                val = halted_seq[min(idx[0], len(halted_seq) - 1)]
                idx[0] += 1
                return Done(*val)

            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 1200.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: halt appeared\n"))

            # Same halt, reissued same reason with new timestamp, transient unreachable (exit 4), same halt again -> all quiet; reason change exits.
            now[0] = 0.0
            idx[0] = 0
            halted_seq = [
                (1, "HALTED 2026-11-23T12:00:00Z id=1 red at aaa\n"),
                (1, "HALTED 2026-11-23T12:05:00Z id=1 red at aaa\n"),
                (4, "HALTED? UNREACHABLE anchor\n"),
                (1, "HALTED 2026-11-23T12:05:00Z id=1 red at aaa\n"),
                (1, "HALTED 2026-11-23T12:15:00Z id=1 red at aaa test=foo\n"),
            ]
            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 3000.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: halt changed\n"))
            self.assertIn("HALTED 2026-11-23T12:15:00Z id=1 red at aaa test=foo\n", out)

            # Clearing a halt does not wake (runs until max-quiet).
            now[0] = 0.0
            idx[0] = 0
            halted_seq = [(0, "launches open\n")]
            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"])
            self.assertEqual(rc, 0)
            # Tick 1 (t=600) clears halt (resets quiet_since to 600), then quiet for 1200s -> exits at t=1800.
            self.assertEqual(now[0], 1800.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)\n"))

    def test_until_attention_immediate_unread_and_usage_refusals(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            with open(os.path.join(logs, "drive.lock"), "a"):
                pass
            with open(os.path.join(logs, "attention.jsonl"), "w") as f:
                f.write(json.dumps({"task": "t9", "turn": -1, "why": "t9 is due: launch it"}) + "\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            run_calls = [0]

            def advance(dt: float) -> None:
                now[0] += dt

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    run_calls[0] += 1
                return Done(0, "")

            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 0.0, "pending attention wakes without sleeping")
            self.assertEqual(run_calls[0], 1, "skips redundant baseline read when attention is already pending")
            self.assertTrue(out.startswith("HEARTBEAT wake wv: attention\n"))
            self.assertIn("HEARTBEAT attention t9 launch: t9 is due: launch it\n", out)

            # A legacy heartbeat.last (without loop_running) seeds loop locks live at startup and catches a stop.
            with open(os.path.join(logs, "heartbeat.last"), "w") as f:
                json.dump({"v": wave.HEARTBEAT_STATE, "at": "2026-11-23T12:00:00Z", "parts": {
                    "board rows": [], "prs": ["exit=0"], "halted": ["exit=0"],
                    "loops": ["HEARTBEAT loop cc: no log yet"], "driver": ["HEARTBEAT drive: NOT RUNNING; no log yet"],
                }, "read": []}, f)
            llock = open(os.path.join(logs, "loop-cc.lock"), "a")
            try:
                fcntl.flock(llock.fileno(), fcntl.LOCK_EX)
                now[0] = 0.0
                dropped = [False]

                def drop_once(dt: float) -> None:
                    now[0] += dt
                    if now[0] >= 600.0 and not dropped[0]:
                        dropped[0] = True
                        fcntl.flock(llock.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[]),
                      mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                      mock.patch.object(wave, "sleep", side_effect=drop_once)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            finally:
                llock.close()
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 600.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc stopped\n"))

            for bad, why in (
                ([path, "--max-quiet", "60"], "--max-quiet requires --until-attention"),
                ([path, "--until-attention", "--sleep", "0"], "--until-attention requires a positive --sleep"),
                ([path, "--until-attention", "--max-quiet", "0"], "--max-quiet takes one"),
                ([path, "--until-attention", "--max-quiet", "abc"], "--max-quiet takes one"),
                ([path, "--worker-quiet", "60"], "--worker-quiet requires --until-attention"),
                ([path, "--until-attention", "--worker-quiet", "0"], "--worker-quiet takes one"),
                ([path, "--until-attention", "--worker-quiet", "60", "--worker-quiet", "60"], "--worker-quiet takes one"),
                ([path, "--until-attention", "--until-attention"], "--until-attention given twice"),
                ([path, "--unknown"], "takes --sleep"),
            ):
                rc, _, err_out = captured(wave.cmd_heartbeat, cfg, bad)
                self.assertEqual(rc, 2, f"{bad}: {err_out}")
                self.assertIn(why, err_out)

    def test_until_attention_board_outage_silence_persistence_and_read_sync(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            loop_file = os.path.join(logs, "loop-cc.log")
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]

            def advance(dt: float) -> None:
                now[0] += dt
                if now[0] == 1200.0:
                    with open(loop_file, "a") as f:
                        f.write("2026-11-23T12:10:00Z LOOP cc UNKNOWN: tip-run exited 4\n")

            def fake_rows(*_: Any) -> list[Any] | None:
                if now[0] == 0.0:
                    return [["t7", [["state", "reviewing"]]]]
                # Simulate board_status printing BOARD UNREACHABLE on anchor outage during quiet and waking ticks.
                print("BOARD UNREACHABLE anchor")
                return None

            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: loop cc UNKNOWN", "BOARD UNREACHABLE must not precede HEARTBEAT wake")
            self.assertEqual(lines.count("BOARD UNREACHABLE anchor"), 1, "quiet tick's BOARD UNREACHABLE must not leak")
            self.assertIn("HEARTBEAT board: did not read, so this tick is not called unchanged", lines)

            # Re-arming while the board stays unreadable must not replay the already-reported LOOP UNKNOWN.
            def advance_only(dt: float) -> None:
                now[0] += dt

            def unreachable_rows(*_: Any) -> list[Any] | None:
                print("BOARD UNREACHABLE anchor")
                return None

            now[0] = 0.0
            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", side_effect=unreachable_rows),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance_only)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 1200.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)\n"))

            # PR change during an unreadable board tick must refresh heartbeat.last's read when the board recovers.
            now[0] = 0.0
            state_file = os.path.join(logs, "heartbeat.last")
            os.remove(state_file)
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:20:00Z LOOP cc PASS wv-cc-2 at def\n")

            def fake_prs_sync(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    rounds = 1 if now[0] == 0.0 else 2
                    return Done(0, f"o/staging#7 rounds={rounds} ci=green branch=current head=10m claude/w1-7: T\n")
                return Done(0, "launches open\n")

            def fake_rows_sync(*_: Any) -> list[Any] | None:
                if now[0] == 600.0:
                    return None
                return [["t7", [["state", "reviewing"]]]]

            with (mock.patch.object(wave, "run", side_effect=fake_prs_sync),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows_sync),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance_only)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"])
            self.assertEqual(rc, 0)
            # t=0 baseline (rounds=1), t=600 unread (rounds=2), t=1200 recovery refreshes snapshot & resets quiet -> exits at t=2400.
            self.assertEqual(now[0], 2400.0)
            with open(state_file) as f:
                saved = json.load(f)
            self.assertIn("o/staging#7 rounds=2 ci=green branch=current head=10m claude/w1-7: T", saved["read"])


if __name__ == "__main__":
    unittest.main()

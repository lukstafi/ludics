"""Integration loops and their standing reservations."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from collections.abc import Callable, Generator
from datetime import datetime, timezone
from typing import Any
from unittest import mock

from ludics.fleetworker import revision, slot, tiprun, wave, waveloop
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.tests.wave_harness import A, B, C, SCRIPT, captured, rec, wave_data
from ludics.tests.wave_harness import setUpModule as setUpModule

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class Loop(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.path = os.path.join(self.dir, "wave.json")
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir), f)
        self.cfg = load_config(SCRIPT, {"HOME": self.dir})
        self.calls: list[list[str]] = []
        self.answers: list[Done] = []
        self.tips: list[Any] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fake_run(self, argv: list[str], **_: Any) -> Done:
        self.calls.append(argv[1:])
        return self.answers.pop(0)

    def stop(self, _: float) -> None:
        open(os.path.join(self.dir, "loops.stop"), "w").close()

    def drive(self, records: list[dict[str, Any]], *extra: str, name: str = "cc") -> tuple[int, str]:
        tips = iter(self.tips)

        def head(*_args: object) -> Any:
            return next(tips)

        with (mock.patch.object(waveloop, "listing", return_value=Done(0, json.dumps(records))),
              mock.patch.object(waveloop, "run", side_effect=self.fake_run),
              mock.patch.object(revision, "branch_head", side_effect=head),
              mock.patch.object(waveloop, "sleep", side_effect=self.stop)):
            rc, out, err = captured(waveloop.cmd_loop, self.cfg, [self.path, name, *extra])
        return rc, out + err

    def starts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["execution", "tip-run"] and c[2] != "--wait"]

    def test_a_restart_waits_on_its_running_run_and_starts_nothing(self) -> None:
        running = rec(3, "running", handle="bg-run:rog:/runs/x")
        self.answers = [Done(3, "TIP-RUN RUNNING wv-cc-3 rog /runs/x: RUNNING"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /runs/x\n")]
        self.tips = [A]
        rc, out = self.drive([rec(1, "concluded", "pass", B), rec(2, "concluded", "not-launched", A), running])
        self.assertEqual(rc, 0, out)
        self.assertIn("RESUME wv-cc-3", out)
        self.assertEqual(self.starts(), [], "a restart must never start a second run")
        self.assertEqual([c[:4] for c in self.calls], [["execution", "tip-run", "--wait", "wv-cc-3"]] * 2)
        self.assertIn("STOPPED", out)

    def test_an_outstanding_record_of_any_other_shape_is_unknown(self) -> None:
        for records in ([rec(1, "launching")], [rec(1, "uncertain")], [rec(1, "running")],
                        [rec(1, "running", handle="bg-run:rog:/a"), rec(2, "reserved")]):
            with self.subTest(records):
                rc, out = self.drive(records)
                self.assertEqual(rc, 4, out)
                self.assertIn("UNKNOWN: outstanding", out)
                self.assertEqual(self.calls, [])

    def test_a_recorded_red_blocks_a_restart_until_resume_after_names_it(self) -> None:
        records = [rec(1, "concluded", "pass", B), rec(2, "concluded", "fail", A), rec(3, "concluded", "not-launched", C)]
        rc, out = self.drive(records)
        self.assertEqual(rc, 1)
        self.assertIn("RED wv-cc-2 (recorded, fail at", out)
        self.assertEqual(self.calls, [])
        self.tips = [A, A]  # explicit recovery judges even the red commit again
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-4 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-4 pass rog {A} /r\n")]
        rc, out = self.drive(records, "--resume-after", "wv-cc-2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.starts()), 1)
        os.unlink(os.path.join(self.dir, "loops.stop"))
        rc, out = self.drive([rec(1, "concluded", "cancelled", A)])
        self.assertEqual(rc, 1)
        self.assertIn("CANCELLED wv-cc-1", out)

    def test_resume_after_a_targeted_pass_still_judges_the_red_sha(self) -> None:
        rerun = rec(1, "concluded", "pass", A)
        rerun["request_id"] = "wv-cc-rerun-1"
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-3 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /r\n")]
        self.tips = [A, A]
        rc, out = self.drive([rec(2, "concluded", "fail", A), rerun], "--resume-after", "wv-cc-2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.starts()), 1)
        self.assertIn("--tip", self.starts()[0])

    def test_rerun_derives_a_non_integration_payload_and_separate_prefix(self) -> None:
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-rerun-1 rog {A} /r\n")]
        rc, out = self.drive([rec(2, "concluded", "fail", A)], "--rerun", "wv-cc-2", "--", "tools/repeat", "failed")
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual(start[3:], ["--id-prefix", "wv-cc-rerun", "--checkout", "/home/u/integ", "--cpu",
                                     "--", "tools/repeat", "failed"])
        with open(start[2]) as f:
            payload = json.load(f)
        self.assertNotIn("integration", payload, "a targeted pass must never replace the integration fail")
        self.assertEqual(payload["requested_revision"], A)
        self.assertEqual(payload["execution_host"], "rog")
        self.assertIn("TIP-RUN STARTED", out)

    def gpu_loop(self) -> None:
        data = wave_data(self.dir)
        data["loops"]["cc"].update(purpose="GPU integration loop, hip: tests", integration=False, cpu=False,
                                   command=["env", "OCANNL_BACKEND=hip", "tools/run", "all"])
        with open(self.path, "w") as f:
            json.dump(data, f)

    def test_a_targeted_gpu_rerun_is_served_and_never_claims_the_full_loop(self) -> None:
        # ludics#1158: the rerun keeps tip-run's backend pin, and without --full-loop its record
        # says it was no full-loop pass, so it is never the backend's last green.
        self.gpu_loop()
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-rerun-1 rog {A} /r\n")]
        rc, out = self.drive([rec(2, "concluded", "fail", A)], "--rerun", "wv-cc-2", "--",
                             "env", "OCANNL_BACKEND=hip", "tools/repeat")
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual(start[3:], ["--id-prefix", "wv-cc-rerun", "--checkout", "/home/u/integ",
                                     "--", "env", "OCANNL_BACKEND=hip", "tools/repeat"])
        with open(start[2]) as f:
            payload = json.load(f)
        self.assertEqual((payload["purpose"], payload["requested_revision"], "integration" in payload),
                         ("GPU integration loop, hip: tests", A, False))

    def test_a_gpu_loops_own_run_says_it_is_the_full_loop(self) -> None:
        self.gpu_loop()
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-3 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /r\n")]
        self.tips = [A, A]
        rc, out = self.drive([rec(2, "concluded", "pass", B)])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.starts()[0][3:], ["--tip", "master", "--id-prefix", "wv-cc", "--checkout", "/home/u/integ",
                                                "--full-loop", "--poll", "5", "--", "env", "OCANNL_BACKEND=hip", "tools/run", "all"])

    def test_the_kits_example_drives_a_loop_for_each_backend(self) -> None:
        # The kit's own text, so what a coordinator copies is what the driver takes.
        with open(os.path.join(ROOT, "issue-wave/references/coordinator-kit.md"), encoding="utf-8") as f:
            text = f.read()
        example = json.loads(next(b for b in (part.split("\n```")[0] for part in text.split("```json\n")[1:]) if '"loops"' in b))
        with open(self.path, "w") as f:
            json.dump(example, f)
        wid = example["wave"]
        seen: dict[str, tuple[bool, bool, int]] = {}
        for name, loop in wave.load_wave(self.path, "loop").loops.items():
            self.answers = [Done(0, f"TIP-RUN STARTED {wid}-{name}-1 {loop.box} {A} /r\n"),
                            Done(0, f"TIP-RUN CONCLUDED {wid}-{name}-1 pass {loop.box} {A} /r\n")]
            self.tips, self.calls = [A, A], []
            rc, out = self.drive([], name=name)
            self.assertEqual(rc, 0, out)
            os.unlink(os.path.join(self.dir, "loops.stop"))
            start = self.starts()[0]
            with open(start[2]) as f:
                self.assertNotIn("integration", json.load(f), "informative, never a gate")
            self.assertEqual(start[3:], ["--tip", "master", "--id-prefix", f"{wid}-{name}", "--checkout", loop.checkout,
                                         *(["--cpu"] if loop.cpu else []), "--full-loop",
                                         *(["--overdue-after", "6"] if loop.overdue_after == 6 else []), "--", *loop.command])
            backend = tiprun.loop_backend({"purpose": loop.purpose})
            self.assertIn(f"OCANNL_BACKEND={backend}", loop.command)
            seen[backend] = (loop.cpu, loop.reserve_slot, loop.overdue_after)
        self.assertEqual(seen, {"cuda": (False, False, 2), "metal": (False, False, 2), "multidev_cc": (True, False, 6)})

    def test_rerun_refuses_a_missing_non_red_or_unreadable_revision(self) -> None:
        for records in ([], [rec(2, "concluded", "pass", A)], [rec(2, "running", "fail", A)],
                        [rec(2, "concluded", "fail", "bad")]):
            with self.subTest(records=records):
                rc, out = self.drive(records, "--rerun", "wv-cc-2", "--", "tools/repeat")
                self.assertEqual(rc, 2, out)
                self.assertEqual(self.calls, [])

    def test_a_not_launched_tip_is_run_again_and_a_pass_goes_on(self) -> None:
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-3 rog {A} /runs/a b\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /runs/a b\n")]
        self.tips = [A, A]
        rc, out = self.drive([rec(1, "concluded", "pass", B), rec(2, "concluded", "not-launched", A)])
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual(start[3:], ["--tip", "master", "--id-prefix", "wv-cc", "--checkout", "/home/u/integ", "--cpu",
                                     "--poll", "5", "--", "tools/run", "all"])
        with open(start[2]) as f:
            self.assertEqual(json.load(f)["integration"], True)
        self.assertIn(f"PASS wv-cc-3 at {A}", out)

    def test_a_stop_file_that_is_a_dangling_or_looping_link_stops_the_loop(self) -> None:
        # #1076: os.path.exists() follows the link and reads either as no stop file.
        for name, target in (("loops.stop", "nowhere"), ("loop-cc.stop", "loop-cc.stop")):
            with self.subTest(name):
                link = os.path.join(self.dir, name)
                os.symlink(target, link)
                self.answers, self.tips, self.calls = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n")], [A], []
                rc, out = self.drive([])
                os.unlink(link)
                self.assertEqual(rc, 0, out)
                self.assertIn("STOPPED (stop file)", out)
                self.assertEqual(self.starts(), [], "a stopped loop starts nothing")

    def test_a_red_carries_tip_run_s_halt_note_and_ends_as_any_red(self) -> None:
        note = f"matches the standing halt: its commit {A} is {A[:8]}, which the reason names; the halt's reason: red at {A[:8]}"
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-1 fail rog {A} /r\nTIP-RUN HALT wv-cc-9 other run\n"
                                f"TIP-RUN HALT wv-cc-1 {note}\n")]
        self.tips = [A]
        rc, out = self.drive([])
        self.assertEqual(rc, 1)
        self.assertIn(f"RED wv-cc-1 (fail at {A}, log /r): the coordinator's *On a red at the tip* (references/integration-loop.md), then restart"
                      f" with --resume-after wv-cc-1 -- {note}\n", out)
        self.assertNotIn("other run", out, "only the line naming this run is carried")

    def test_a_red_names_the_failing_tests_the_entrys_pattern_finds(self) -> None:
        """THE RED LINES (ludics#1967)."""
        data = wave_data(self.dir)
        data["loops"]["cc"]["red_lines"] = "^FAIL: "
        with open(self.path, "w") as f:
            json.dump(data, f)
        many = [f"FAIL: t{n}" for n in range(5)]
        for lines, said in ((["FAIL: test_a"], "; failing: FAIL: test_a"), (many, "; failing: FAIL: t0; FAIL: t1; FAIL: t2 (and 2 more)"),
                            (["FAIL: " + "x" * 500], "; failing: FAIL: " + "x" * (waveloop.NAMED_WIDTH - 6)),
                            ([], "; no line of it matches red_lines"), ("rog did not answer", "; failing tests unread: rog did not answer")):
            with self.subTest(said=said), mock.patch.object(tiprun, "red_lines", return_value=lines) as read:
                self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n"), Done(0, f"TIP-RUN CONCLUDED wv-cc-1 fail rog {A} /r\n")]
                self.tips = [A]
                rc, out = self.drive([])
                self.assertEqual(rc, 1)
                self.assertIn(f"RED wv-cc-1 (fail at {A}, log /r{said}): the coordinator's", out)
                self.assertEqual(read.call_args.args[1:], ("rog", "/r", "^FAIL: "))

    def test_red_unknown_and_unread_tip_end_distinctly(self) -> None:
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n"), Done(0, f"TIP-RUN CONCLUDED wv-cc-1 fail rog {A} /r\n")]
        self.tips = [A]
        rc, out = self.drive([])
        self.assertEqual(rc, 1)
        self.assertIn("RED wv-cc-1 (fail at", out)
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n"), Done(4, "TIP-RUN UNKNOWN wv-cc-1: x\n")]
        self.tips = [A]
        rc, out = self.drive([])
        self.assertEqual(rc, 4)
        self.assertIn("UNKNOWN: tip-run --wait wv-cc-1 exited 4", out)
        self.calls = []
        self.tips = [("gh: down", 1)]
        rc, out = self.drive([])
        self.assertEqual(rc, 0)
        self.assertIn("NOTE the tip of master is unread", out)
        self.assertEqual(self.calls, [], "an unread tip is never taken as moved")

    def test_a_second_driver_is_refused(self) -> None:
        import fcntl

        logs = os.path.join(self.dir, "logs")
        os.makedirs(logs)
        with open(os.path.join(logs, "loop-cc.lock"), "a") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            rc, out = self.drive([])
        self.assertEqual(rc, 1)
        self.assertIn("another driver holds", out)


class OneBox:
    """Loops of one wave on one box, under a simulated clock: real drivers (waveloop.py) and real tip-runs
    (tiprun.py) over a registry kept here. Each driver is a thread and exactly one runs at a time, until it
    sleeps or waits on its run, so nothing races and the patches and the output are the running one's."""

    class Over(BaseException):
        pass

    def __init__(self, directory: str, horizon: int, lasts: dict[str, int]) -> None:
        self.cfg = load_config(SCRIPT, {"HOME": directory}, host="mac")
        self.path = os.path.join(directory, "wave.json")
        self.horizon, self.lasts = horizon, lasts
        self.now = 0.0
        self.records: list[dict[str, Any]] = []
        self.old: set[str] = set()  # loops whose driver predates tip-run's --poll and --overdue-after
        self.baton = threading.Condition()
        self.wakes: dict[str, float] = {}
        self.turn = ""
        self.failures: list[BaseException] = []

    def stamp(self) -> str:
        return datetime.fromtimestamp(1_700_000_000 + self.now, timezone.utc).isoformat()

    def sleep(self, seconds: float) -> None:
        name = threading.current_thread().name
        with self.baton:
            self.wakes[name] = self.now + seconds
            self.pass_on()
            self.baton.wait_for(lambda: self.turn == name)
            if self.now >= self.horizon:
                raise OneBox.Over

    def pass_on(self) -> None:
        self.turn = min(self.wakes, key=lambda name: (self.wakes[name], name), default="")
        if self.turn:
            self.now = max(self.now, self.wakes[self.turn])
        self.baton.notify_all()

    def driver(self) -> None:
        name = threading.current_thread().name
        try:
            with self.baton:
                self.baton.wait_for(lambda: self.turn == name)
            waveloop.cmd_loop(self.cfg, [self.path, name])
            raise AssertionError(f"driver {name} ended before the horizon")
        except OneBox.Over:
            pass
        except BaseException as exc:
            self.failures.append(exc)
        with self.baton:
            del self.wakes[name]
            self.pass_on()

    def tip(self, *_: object) -> str:
        return f"{int(self.now // 60) + 1:040x}"  # a merge a minute

    def listing(self, *_: object, **__: object) -> Done:
        return Done(0, json.dumps(self.records))

    def registry(self, _cfg: object, args: list[str], body: dict[str, Any] | None = None, **_: Any) -> int:
        assert body is not None
        if args[1] == "run":
            request = {k: v for k, v in body.items() if k != "tip_run"}
            self.records.append({"request_id": body["request_id"], "tip_run": True, "state": "launching", "request": request,
                                 "created_at": self.stamp(), "history": []})
        else:
            record = next(r for r in self.records if r["request_id"] == body["request_id"])
            record |= body
            record["history"].append({"at": self.stamp(), "data": body})
        return 0

    def shim(self, argv: list[str], **_: Any) -> Done:
        args = argv[1:]
        if args[2] == "--wait":
            self.sleep(self.lasts[threading.current_thread().name])
            record = next(r for r in self.records if r["request_id"] == args[3])
            record |= {"state": "concluded", "verdict": "pass"}
            return Done(0, f"TIP-RUN CONCLUDED {args[3]} pass rog {record['observed_sha']} /r\n")
        if threading.current_thread().name in self.old:
            for flag in ("--poll", "--overdue-after"):
                if flag in args:
                    del args[args.index(flag):args.index(flag) + 2]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = tiprun.cmd_tip_run(self.cfg, args[2:])
        return Done(rc, out.getvalue())

    def started(self, *_: object, **__: object) -> Done:
        return Done(0, "dir=/r\nslot=held\n")

    def run(self) -> str:
        """The loops' started runs, in order, by their names' first letters."""
        threads = [threading.Thread(target=self.driver, name=name, daemon=True) for name in self.lasts]
        with contextlib.ExitStack() as patched:
            stand_ins: list[tuple[Any, str, Callable[..., Any]]] = [
                (waveloop, "listing", self.listing), (tiprun, "listing", self.listing), (waveloop, "run", self.shim),
                (waveloop, "sleep", self.sleep), (revision, "branch_head", self.tip), (tiprun, "fleet_worker", self.registry),
                (tiprun, "wall", lambda: self.now), (tiprun, "run_on", self.started)]
            for module, name, stand_in in stand_ins:
                patched.enter_context(mock.patch.object(module, name, side_effect=stand_in))
            patched.enter_context(mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")))
            patched.enter_context(mock.patch.object(tiprun, "refresh_box", return_value=0))
            patched.enter_context(contextlib.redirect_stdout(io.StringIO()))
            patched.enter_context(contextlib.redirect_stderr(io.StringIO()))
            for thread in threads:
                thread.start()
            with self.baton:
                self.wakes = dict.fromkeys(self.lasts, 0.0)
                self.pass_on()
            for thread in threads:
                thread.join(60)
        if self.failures or any(thread.is_alive() for thread in threads):
            raise AssertionError(f"the drivers did not reach the horizon: {self.failures}")
        return "".join(str(r["request_id"]).split("-")[1][0] for r in self.records if "handle" in r)


class TwoLoopsOneBox(unittest.TestCase):
    """ludics#2121: two backends' loops on one box, a merge a minute, so each has always a tip to run. HIP's
    run takes 15 minutes and multidev_cc's 42, as OCANNL's do on the box they share."""

    def box(self, multidev: dict[str, Any], hours: int = 12) -> OneBox:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        entry = {"box": "rog", "tip": "master", "command": ["true"]}
        loops = {"hip": {**entry, "purpose": "GPU integration loop, hip: tests", "checkout": "/srv/hip"},
                 "multidev": {**entry, "purpose": "GPU integration loop, multidev_cc: tests", "checkout": "/srv/multidev",
                              "cpu": True, **multidev}}
        box = OneBox(tmp.name, hours * 3600, {"hip": 900, "multidev": 2520})
        with open(box.path, "w", encoding="utf-8") as f:
            json.dump(wave_data(tmp.name, loops=loops), f)
        return box

    def test_both_run_and_the_overdue_one_is_next(self) -> None:
        for name, multidev, old, longest in (
                ("the defaults", {}, set[str](), 2),
                ("its own overdue_after", {"overdue_after": 6}, set[str](), 6),
                ("its own poll", {"poll": 1000}, set[str](), 2),
                ("drivers older than the flags", {"overdue_after": 6}, {"hip", "multidev"}, 2),
                ("an old driver beside a new one", {"overdue_after": 6}, {"hip"}, 6),
                ("a new driver beside an old one", {"overdue_after": 6}, {"multidev"}, 2)):
            with self.subTest(name):
                box = self.box(multidev)
                box.old = old
                ran = box.run()
                self.assertEqual({len(turn) for turn in ran.split("m")[1:-1] if turn}, {longest}, ran)
                self.assertEqual({len(turn) for turn in ran.split("h")[1:-1] if turn}, {2}, ran)
                self.assertGreater(ran.count("m"), 4, ran)


def slot_rec(box: str = "rog", n: int = 1, state: str = "launching") -> dict[str, Any]:
    return {"request_id": f"wv-cc-slot-{box}-{n}", "state": state, "slot_reservation": True,
            "request": {"execution_host": box, "repository": "o/staging", "standing": True, "wave": "wv"}}


class ReservedLoop(unittest.TestCase):
    """THE RESERVED SLOT (ludics#1187): the reservation the driver keeps, the ``--reserved`` it passes,
    and failover to the standby and return (the decision's last conformance case)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.path = os.path.join(self.dir, "wave.json")
        data = wave_data(self.dir)
        data["loops"]["cc"].update(reserve_slot=True, standby={"box": "tuf", "checkout": "/home/u/standby"},
                                   failover_after=600)
        with open(self.path, "w") as f:
            json.dump(data, f)
        self.cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": "rog tuf mx",
                                        "FLEET_BOX_CORRECTNESS_SLOTS": "rog=4 tuf=3 mx=2"})
        self.calls: list[list[str]] = []
        self.answers: list[Done] = []
        self.records: list[dict[str, Any]] = []
        self.payloads: list[dict[str, Any]] = []
        self.keep_concluded = False  # conclude as the registry does, the record kept, concluded

    def edit(self, **entry: Any) -> None:
        """Edit the cc loop's entry in the wave file, as a coordinator moving its home does."""
        with open(self.path) as f:
            data = json.load(f)
        data["loops"]["cc"].update(entry)
        data["loops"]["cc"] = {k: v for k, v in data["loops"]["cc"].items() if v is not None}
        with open(self.path, "w") as f:
            json.dump(data, f)

    def concluded(self) -> list[str]:
        return [p["request_id"] for p in self.payloads if p.get("verdict") == "not-launched"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fake_run(self, argv: list[str], **_: Any) -> Done:
        args = argv[1:]
        self.calls.append(args)
        if args[:2] == ["execution", "run"]:
            with open(args[2]) as f:
                payload = json.load(f)
            self.payloads.append(payload)
            self.records.append(slot_rec(payload["execution_host"], int(payload["request_id"].rsplit("-", 1)[1])))
            return Done(0, "{}")
        if args[:2] == ["execution", "conclude"]:
            with open(args[2]) as f:
                done = json.load(f)
            self.payloads.append(done)
            if self.keep_concluded:
                self.records = [{**r, "state": "concluded", "verdict": done["verdict"]}
                                if r["request_id"] == done["request_id"] else r for r in self.records]
            else:
                self.records = [r for r in self.records if r["request_id"] != done["request_id"]]
            return Done(0, "{}")
        return self.answers.pop(0)

    def drive(self, tips: list[str], clocks: list[float], sleeps: int, *extra: str) -> tuple[int, str]:
        tip_iter, clock_iter = iter(tips), iter(clocks)
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            if len(slept) >= sleeps:
                open(os.path.join(self.dir, "loops.stop"), "w").close()

        def listed(_cfg: object, *_: object, **__: object) -> Done:
            return Done(0, json.dumps(self.records))

        def head(*_args: object) -> str:
            return next(tip_iter)

        with (mock.patch.object(waveloop, "listing", side_effect=listed),
              mock.patch.object(waveloop, "run", side_effect=self.fake_run),
              mock.patch.object(revision, "branch_head", side_effect=head),
              mock.patch.object(waveloop, "clock", side_effect=lambda: next(clock_iter)),
              mock.patch.object(waveloop, "sleep", side_effect=sleep)):
            rc, out, err = captured(waveloop.cmd_loop, self.cfg, [self.path, "cc", *extra])
        return rc, out + err

    def starts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["execution", "tip-run"] and c[2] != "--wait"]

    def test_the_reservation_is_taken_once_and_every_start_names_it(self) -> None:
        self.records = [rec(1, "concluded", "pass", B)]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.payloads[0]["request_id"], "wv-cc-slot-rog-1")
        self.assertEqual({k: self.payloads[0][k] for k in ("execution_host", "standing", "slot_reservation", "checkout",
                                                           "requested_revision", "kind", "transport")},
                         {"execution_host": "rog", "standing": True, "slot_reservation": True, "checkout": "/home/u/integ",
                          "requested_revision": "head-of:master", "kind": "correctness", "transport": "coordinator"})
        self.assertNotIn("integration", self.payloads[0], "a reservation is no integration record")
        self.assertIn("RESERVED wv-cc-slot-rog-1 on rog: workers' batches there take 2 of 4 slots; slot 3 is the short-batch lane (--short)", out)
        start = self.starts()[0]
        self.assertEqual(start[start.index("--reserved") + 1], "wv-cc-slot-rog-1")
        self.assertEqual(start[start.index("--checkout") + 1], "/home/u/integ")
        # A restart keeps it, takes none.
        os.unlink(os.path.join(self.dir, "loops.stop"))
        self.calls.clear()
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual([c[:2] for c in self.calls if c[:2] == ["execution", "run"]], [])
        self.assertIn("RESERVED wv-cc-slot-rog-1 on rog (outstanding, kept): workers' batches there take 2 of 4 slots;", out)

    def test_the_reserved_line_counts_the_slots_the_slots_own_order_gives(self) -> None:
        for slots, tokens, want, cpu, gpu, short in (
                ("1", "1", "1 of 1 slots; no short-batch lane", [1], [1], None),
                ("2", "2", "1 of 2 slots; no short-batch lane", [1], [1], None),
                ("6", "6", "4 of 6 slots; slot 5 is the short-batch lane (--short)", [1, 2, 3, 4], [1, 2, 3, 4], (True, 5)),
                ("6", "2", "2 of 6 slots with --cpu, 2 with a GPU; slot 5 is the short-batch lane (--cpu --short)", [4, 3], [1, 2], (True, 5)),
                ("4", "2", "1 of 4 slots with --cpu, 2 with a GPU; no short-batch lane", [3], [1, 2], None),
                ("4", "3", "0 of 4 slots with --cpu, 2 with a GPU; slot 3 is the short-batch lane (GPU --short)", [], [1, 2], (False, 3)),
                ("x", "1", "one fewer of its slots", None, None, None), ("4", "x", "one fewer of its slots", None, None, None)):
            with self.subTest(slots=slots, tokens=tokens):
                cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": "rog", "FLEET_BOX_CORRECTNESS_SLOTS": f"rog={slots}",
                                           "FLEET_BOX_GPU_TOKENS": f"rog={tokens}"})
                self.assertEqual(waveloop.workers_slots(cfg, "rog"), want)
                if cpu is None:
                    continue
                # The same box through a batch's own steps, the reservation read off a registry record.
                cap, bound = int(slots), int(tokens) if int(tokens) < int(slots) else 0
                kept = slot.Reservation(cap, "wv-cc-slot-rog-1", False) if cap > 1 else None
                lane = slot.lane_slot(cap, bound, kept)
                self.assertEqual([slot.slot_order(cap, bound, c, kept, lane, False) for c in (True, False)], [cpu, gpu])
                self.assertEqual(lane, short and short[1])
                if short:
                    self.assertEqual(slot.slot_order(cap, bound, short[0], kept, lane, True)[0], lane)

    def test_the_reserved_line_where_cpu_batches_take_the_tokens(self) -> None:
        # slot.py's THE SHARED TOKENS: the lane never yields, and the two classes' slots are the same ones.
        for slots, want in (
                (5, "3 of 5 slots with --cpu, 3 of them with a GPU; slot 4 is the short-batch lane (--cpu --short)"),
                # The lane a token: either class's --short batch takes it.
                (4, "2 of 4 slots with --cpu, 2 of them with a GPU; slot 3 is the short-batch lane (--short)")):
            with self.subTest(slots=slots):
                cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": "tuf", "FLEET_BOX_CORRECTNESS_SLOTS": f"tuf={slots}",
                                           "FLEET_BOX_GPU_TOKENS": "tuf=3", "FLEET_BOX_CPU_ON_TOKENS": "tuf"})
                self.assertEqual(waveloop.workers_slots(cfg, "tuf"), want)

    def test_the_loops_refusal_line_carries_the_windows_facts(self) -> None:
        # THE HOLDER'S FACTS (registry.py, ludics#1698): tip-run's own yield, whole on the loop's line.
        window = {"request_id": "m-1", "state": "running", "window": True, "hold_opened_at": "2026-12-10T16:00:00+00:00",
                  "request": {"execution_host": "rog", "kind": "measurement", "wave": "other-wave", "worker": "t9"},
                  "deadline_at": "2026-12-10T17:00:00+00:00", "deadline_left": 2520}
        why = tiprun.reserved_refusal([{**slot_rec(), "state": "suspended", "suspended_by": "m-1"}, window], "rog",
                                      "wv-cc-2", "/home/u/integ", "wv-cc-slot-rog-1")
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, f"TIP-RUN NOT STARTED wv-cc-2: {why}; nothing reserved\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"NOT STARTED at {A} on rog: TIP-RUN NOT STARTED wv-cc-2: its slot reservation wv-cc-slot-rog-1"
                      " is suspended by m-1, a measurement window holding rog; measurement window m-1 of wave other-wave,"
                      " task t9, due by 2026-12-10T17:00:00+00:00 (in 42 min); nothing reserved", out)

    def test_a_line_breaking_wave_name_keeps_the_loops_line_whole(self) -> None:
        # The review checkpoint: the registry's one_line escape, read back through the loop's reader.
        from ludics.fleetworker import registry
        window = {"request_id": "m-1", "window": True, "deadline_at": "2026-12-10T17:00:00+00:00", "deadline_left": 2520,
                  "request": {"execution_host": "rog", "kind": "measurement", "wave": "release\ncandidate", "worker": "t9"}}
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, f"TIP-RUN NOT STARTED wv-cc-2: the reservation was refused (above): box owned by x;"
                                f" {registry.holder_facts(window)}\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn("of wave release\\u000acandidate, task t9, due by 2026-12-10T17:00:00+00:00 (in 42 min)\n", out)

    def test_a_real_pending_mark_with_a_line_break_reaches_the_loops_line_whole(self) -> None:
        # The confirm checkpoint: a mark as the registry lists it, through tip-run's pending_on and
        # the loop's reader, the complete line asserted.
        mark = {"box": "rog", "id": "m-2", "worker": "t\n9", "wave": "release\ncandidate", "deadline": 600,
                "seen": "2026-12-10T16:00:00+00:00", "expires": "2026-12-10T16:30:00+00:00", "expires_left": 1700}
        with mock.patch.object(tiprun, "pending_windows", return_value=Done(0, json.dumps([mark]))):
            why = tiprun.pending_on(self.cfg, "rog")
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, f"TIP-RUN NOT STARTED wv-cc-2: {why}; nothing reserved\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"NOT STARTED at {A} on rog: TIP-RUN NOT STARTED wv-cc-2: pending window m-2 (t\\u000a9, 1700s left)"
                      " waits for rog; a loop run starts no new run before it opens (registry.py, THE PENDING WINDOW);"
                      " pending window m-2 of wave release\\u000acandidate, task t\\u000a9, not open yet, so no deadline"
                      " runs; once its hold opens it is due within 10 min; its mark lapses in 29 min unless it is asked"
                      " again; nothing reserved\n", out)

    def test_failover_after_the_threshold_and_return_on_the_first_home_start(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: measurement window m-1 holds rog\n"),
                        Done(1, "TIP-RUN NOT STARTED wv-cc-3: measurement window m-1 holds rog\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-4 tuf {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-4 pass tuf {A} /r\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-5 rog {C} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-5 pass rog {C} /r\n")]
        rc, out = self.drive([A, A, C, C], [0, 700], 2)
        self.assertEqual(rc, 0, out)
        boxes = [(s[s.index("--checkout") + 1], s[s.index("--reserved") + 1]) for s in self.starts()]
        self.assertEqual(boxes, [("/home/u/integ", "wv-cc-slot-rog-1"), ("/home/u/integ", "wv-cc-slot-rog-1"),
                                 ("/home/u/standby", "wv-cc-slot-tuf-1"), ("/home/u/integ", "wv-cc-slot-rog-1")],
                         "home first every step; the standby only past the threshold")
        self.assertIn("FAILOVER to tuf: rog has refused every start for 700s (failover_after 600s)", out)
        self.assertIn("RETURNED to rog: wv-cc-5 runs at home", out)
        self.assertIn("RELEASED wv-cc-slot-tuf-1 on tuf", out)
        self.assertEqual([r["request_id"] for r in self.records if r.get("slot_reservation")], ["wv-cc-slot-rog-1"])
        with open(os.path.join(self.dir, "logs", "loop-cc-standby.json")) as f:
            self.assertEqual(json.load(f)["execution_host"], "tuf")

    def test_no_failover_before_the_threshold_nor_across_an_idle_tip(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n"), Done(1, "TIP-RUN NOT STARTED wv-cc-3: x\n")]
        # Refused at 0, the tip judged (idle: the streak ends), refused again at 700: a streak of 0 s.
        rc, out = self.drive([A, B, A], [0, 700], 3)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.starts()), 2)
        self.assertNotIn("FAILOVER", out)
        self.assertNotIn("/home/u/standby", json.dumps(self.calls))

    def test_an_unknown_start_never_fails_over(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(4, "TIP-RUN UNKNOWN wv-cc-2: rog did not answer\n")]
        rc, out = self.drive([A], [0, 10_000], 5)
        self.assertEqual(rc, 4, out)
        self.assertEqual(len(self.starts()), 1)

    def test_a_restart_failed_over_goes_straight_to_the_standby_while_home_refuses(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec(), slot_rec("tuf")]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n"), Done(0, f"TIP-RUN STARTED wv-cc-3 tuf {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass tuf {A} /r\n")]
        rc, out = self.drive([A, A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn("RESUME failed over to tuf (wv-cc-slot-tuf-1 outstanding)", out)
        self.assertEqual([s[s.index("--checkout") + 1] for s in self.starts()], ["/home/u/integ", "/home/u/standby"])
        self.assertEqual(self.concluded(), [], "a restart that keeps the home and standby releases nothing")

    def test_two_reservations_on_a_box_are_unknown(self) -> None:
        self.records = [slot_rec(), slot_rec(n=2)]
        rc, out = self.drive([], [], 1)
        self.assertEqual(rc, 4)
        self.assertIn("are all outstanding on rog", out)
        self.assertEqual(self.calls, [])

    def test_release_concludes_every_reservation_of_the_loop(self) -> None:
        # Not this loop's: another loop's reservation, a reservation of a loop named cc-slot-rog (its
        # id has this loop's shape on box "rog-slot-tuf", but it stands on tuf), and that loop's run.
        # And one of this loop's shape whose record names another wave (a colliding prefix).
        others = [{**slot_rec("rog"), "request_id": "other-slot-rog-1"},
                  {**slot_rec("tuf"), "request_id": "wv-cc-slot-rog-slot-tuf-1"},
                  {**rec(3, "running"), "request_id": "wv-cc-slot-rog-3"},
                  {**slot_rec("tuf", 2), "request": {**slot_rec("tuf")["request"], "wave": "wv-x"}}]
        self.records = [slot_rec(), slot_rec("tuf"), *others]
        rc, out = self.drive([], [], 1, "--release")
        self.assertEqual(rc, 0, out)
        self.assertEqual([p["request_id"] for p in self.payloads], ["wv-cc-slot-rog-1", "wv-cc-slot-tuf-1"])
        self.assertEqual({p["verdict"] for p in self.payloads}, {"not-launched"})
        self.assertEqual(self.records, others, "another loop's is not this one's")

    def test_release_after_moving_the_home_concludes_the_old_box_too(self) -> None:
        # ludics#1394: the entry edited first (rog -> mx), then --release: rog's must not stay outstanding.
        self.records = [slot_rec(), slot_rec("tuf")]
        self.edit(box="mx", checkout="/home/u/mx")
        rc, out = self.drive([], [], 1, "--release")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-rog-1", "wv-cc-slot-tuf-1"])
        self.assertEqual(self.records, [])
        self.assertIn("RELEASED wv-cc-slot-rog-1 on rog", out)
        self.assertIn("RELEASED: the loop holds no reserved slot", out)

    def test_a_restart_after_moving_the_home_releases_the_old_box_and_keeps_the_standby(self) -> None:
        # ludics#1394: failed over to tuf, the home edited rog -> mx, restarted with no --release.
        self.records = [rec(1, "concluded", "pass", B), slot_rec(), slot_rec("tuf")]
        self.edit(box="mx", checkout="/home/u/mx")
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n"), Done(1, "TIP-RUN NOT STARTED wv-cc-2: y\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-rog-1"], "only the old home's, never the standby's")
        self.assertIn("RELEASED wv-cc-slot-rog-1 on rog: no longer the loop's home or standby", out)
        self.assertIn("RESERVED wv-cc-slot-mx-1 on mx: workers' batches there take 1 of 2 slots; no short-batch lane", out)
        self.assertIn("RESUME failed over to tuf (wv-cc-slot-tuf-1 outstanding)", out)
        self.assertLess(out.index("RELEASED wv-cc-slot-rog-1"), out.index("RESERVED wv-cc-slot-mx-1"))
        self.assertEqual(sorted(r["request_id"] for r in self.records if r.get("slot_reservation")),
                         ["wv-cc-slot-mx-1", "wv-cc-slot-tuf-1"])
        self.assertEqual([(s[s.index("--checkout") + 1], s[s.index("--reserved") + 1]) for s in self.starts()],
                         [("/home/u/mx", "wv-cc-slot-mx-1"), ("/home/u/standby", "wv-cc-slot-tuf-1")])

    def test_a_restart_after_a_case_only_rename_reserves_the_roster_spelling(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), {**slot_rec(), "request_id": "wv-cc-slot-ROG-1",
                                                         "request": {**slot_rec()["request"], "execution_host": "ROG"}}]
        self.keep_concluded = True  # the concluded ROG-1 stays in the full listing ensure() numbers from
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-ROG-1"], "tip-run and the registry compare the host exactly")
        # next_id folds case, as the registry refuses an id differing from one it holds only by case.
        self.assertIn("RESERVED wv-cc-slot-rog-2 on rog: workers' batches there take 2 of 4 slots; slot 3 is the short-batch lane (--short)", out)
        start = self.starts()[0]
        self.assertEqual(start[start.index("--reserved") + 1], "wv-cc-slot-rog-2")

    def test_a_restart_with_reserve_slot_dropped_releases_every_reservation(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.edit(reserve_slot=None, standby=None, failover_after=None)
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n")]
        rc, out = self.drive([A], [], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-rog-1"])
        self.assertIn("RELEASED wv-cc-slot-rog-1 on rog: the loop no longer reserves a slot", out)
        self.assertNotIn("--reserved", self.starts()[0])

    def test_a_rerun_runs_where_the_red_ran_under_that_boxs_reservation(self) -> None:
        red = rec(4, "concluded", "fail", A)
        red["request"]["execution_host"] = "tuf"
        self.records = [red, slot_rec(), slot_rec("tuf")]
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-rerun-1 tuf {A} /r\n")]
        rc, out = self.drive([], [], 1, "--rerun", "wv-cc-4", "--", "tools/run", "one")
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual((start[start.index("--checkout") + 1], start[start.index("--reserved") + 1]),
                         ("/home/u/standby", "wv-cc-slot-tuf-1"))
        with open(os.path.join(self.dir, "logs", "loop-cc-rerun.json")) as f:
            self.assertEqual(json.load(f)["execution_host"], "tuf")

    def test_a_leg_is_named_on_every_start_and_only_there(self) -> None:
        """THE LEG (ludics#964): not on the slot reservation, nor on a targeted rerun."""
        self.edit(leg="macos")
        # The tip judged by a run that carried no leg is not judged for this one.
        self.records = [rec(1, "concluded", "pass", A)]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n"), Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")]
        rc, out = self.drive([A], [0, 700], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual([c[c.index("--leg") + 1] for c in self.starts()], ["macos"])
        self.assertNotIn("integration_leg", self.payloads[0])
        self.records = [{**rec(1, "concluded", "pass", A), "integration_leg": "macos"}, *self.records[1:]]
        self.calls.clear()
        os.unlink(os.path.join(self.dir, "loops.stop"))
        rc, out = self.drive([A], [0], 1)
        self.assertEqual((rc, self.starts()), (0, []), out)
        self.records = [{**rec(1, "concluded", "fail", A), "integration_leg": "macos"}, *self.records[1:]]
        self.answers = [Done(0, "TIP-RUN STARTED x rog " + A + " /r\n")]
        self.assertEqual(self.drive([], [], 1, "--rerun", "wv-cc-1", "--", "one")[0], 0)
        self.assertNotIn("--leg", self.starts()[0])

    def test_a_run_of_no_leg_found_running_is_waited_out_and_judges_no_tip(self) -> None:
        """A restart whose entry gained ``leg`` meanwhile (ludics#964)."""
        self.edit(leg="macos")
        for mark, starts in (({}, 1), ({"integration_leg": "linux"}, 1), ({"integration_leg": "macos"}, 0)):
            with self.subTest(mark=mark):
                self.calls.clear()
                self.records = [{**rec(1, "running", handle="bg-run:rog:/runs/x"), **mark}]
                self.answers = [Done(0, f"TIP-RUN CONCLUDED wv-cc-1 pass rog {A} /runs/x\n"),
                                Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")]
                rc, out = self.drive([A], [0, 0, 0], 1)
                self.assertEqual((rc, len(self.starts())), (0, starts), out)
                self.assertIn("RESUME wv-cc-1", out)
                os.unlink(os.path.join(self.dir, "loops.stop"))

    @contextlib.contextmanager
    def lease(self, held: int, rows: str | None = "rog\ntuf\n") -> Generator[mock.Mock]:
        with mock.patch.object(waveloop.assign, "lease_held", return_value=held) as asked, \
                mock.patch.object(waveloop.assign, "roster_split", return_value="" if rows else "no map"), \
                mock.patch.object(waveloop, "endpoint_map", return_value=rows):
            yield asked

    def test_a_start_wakes_the_box_it_goes_to_and_an_idle_step_wakes_none(self) -> None:
        """THE WAKE (ludics#964)."""
        self.edit(wake=True)
        self.records = [rec(1, "concluded", "pass", A)]
        busy = Done(1, "TIP-RUN NOT STARTED wv-cc-2: asleep\n")
        with mock.patch.object(waveloop.assign, "wake", return_value=(3, "")) as wake, self.lease(0):
            rc, out = self.drive([A], [], 1)
            self.assertEqual((rc, wake.call_count), (0, 0), out)
            os.unlink(os.path.join(self.dir, "loops.stop"))
            # At 0 home is woken; at 100 it was just asked; at 1000 it is asked again, and refusing for
            # longer than failover_after, the start goes to the standby, woken in its turn.
            self.answers = [busy, busy, busy, busy]
            rc, out = self.drive([B, B, B], [0, 0, 0, 100, 100, 1000, 1000, 1000, 1000, 1000], 3)
        self.assertEqual(rc, 0, out)
        self.assertEqual([c.args[1] for c in wake.call_args_list], ["rog", "rog", "tuf"], out)
        self.assertEqual(len(self.starts()), 4, "a wake that failed stops no start")
        self.assertIn("NOTE: tuf was not woken (the wake exited 3); starting there as it is", out)

    def test_a_driver_whose_lease_was_adopted_while_it_idled_wakes_nothing(self) -> None:
        """The checkpoint's finding on ludics#2025: ``assign.wake`` leaves the lease to its caller."""
        self.edit(wake=True)
        self.records = [rec(1, "concluded", "pass", A)]
        with mock.patch.object(waveloop.assign, "wake", return_value=(0, "")) as wake:
            with self.lease(waveloop.LEASE_LOST_STATUS) as asked:
                rc, out = self.drive([A, B], [0, 0, 0], 9)
            self.assertEqual((rc, wake.call_count, self.starts()), (1, 0, []), out)
            asked.assert_called_once()  # at the new tip, not on the idle step before it
            self.assertIn("LEASE LOST: this session holds no lease, so rog is not woken and nothing is started", out)
            for held, rows, why in ((1, "rog\n", "the lease check exited 1"), (4, "rog\n", "the lease check exited 4"),
                                    (0, None, "no map")):
                with self.subTest(held=held, rows=rows), self.lease(held, rows):
                    self.calls.clear()
                    self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: asleep\n")]
                    rc, out = self.drive([B], [0, 0, 0], 1)
                    self.assertEqual((rc, wake.call_count, len(self.starts())), (0, 0, 1), out)
                    self.assertIn(f"NOTE: rog is not woken ({why}", out)
                    os.unlink(os.path.join(self.dir, "loops.stop"))

    def test_a_start_on_the_drivers_own_box_wakes_nothing(self) -> None:
        self.edit(wake=True)
        self.records = [rec(1, "concluded", "pass", A)]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")]
        with mock.patch.object(waveloop.assign, "wake") as wake, mock.patch.object(waveloop, "is_local", return_value=True):
            self.assertEqual(self.drive([B], [0, 0, 0], 1)[0], 0)
        wake.assert_not_called()

    def test_the_wave_files_reservation_keys(self) -> None:
        good = wave_data("/tmp/x")
        cc = good["loops"]["cc"]
        loop = wave.parse_wave("/tmp/x/wave.json", {**good, "loops": {"cc": {**cc, "reserve_slot": True}}}).loops["cc"]
        self.assertEqual((loop.reserve_slot, loop.standby, loop.failover_after), (True, None, 1800))
        for entry, why in (({**cc, "reserve_slot": True, "cpu": False}, "reserve_slot needs cpu"),
                           ({**cc, "standby": {"box": "tuf", "checkout": "/s"}}, "standby needs reserve_slot"),
                           ({**cc, "reserve_slot": True, "standby": {"box": "rog", "checkout": "/s"}}, "another box"),
                           ({**cc, "reserve_slot": True, "standby": {"box": "tuf"}}, "lacks"),
                           ({**cc, "reserve_slot": True, "failover_after": 60}, "failover_after needs a standby"),
                           ({**cc, "reserve_slot": True, "standby": {"box": "tuf", "checkout": "/s"}, "failover_after": 0},
                            "positive whole number"),
                           ({**cc, "red_lines": " "}, "one non-blank line"), ({**cc, "red_lines": "a\nb"}, "one non-blank line"),
                           ({**cc, "reserve_slot": "yes"}, "true or false"),
                           ({**cc, "wake": "yes"}, "true or false"),
                           ({**cc, "overdue_after": 6}, "needs a purpose naming a backend"),
                           *(({**cc, "purpose": "GPU integration loop, b: x", "overdue_after": n}, "positive whole number of runs")
                             for n in (0, True, "6")),
                           ({**cc, "leg": "Mac OS"}, "must be an integration leg's name"),
                           ({**cc, "leg": "macos", "integration": False}, "needs integration: true"),
                           ({**cc, "leg": "macos", "backend": "cc"}, "no backend")):
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError) as caught:
                    wave.parse_wave("/tmp/x/wave.json", {**good, "loops": {"cc": entry}})
                self.assertIn(why, str(caught.exception))


if __name__ == "__main__":
    unittest.main()

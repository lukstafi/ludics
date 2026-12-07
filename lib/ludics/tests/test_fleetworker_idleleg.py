"""ludics.fleetworker.idleleg: THE IDLE LEG (ludics#1544). A batch that starts to wait for a slot names
its worker's standing leg on another box when no run of the worker's holds it -- and names none when
there is no such leg, when a run holds it, or when anything it reads is outside its allowlist."""

import contextlib
import fcntl
import io
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from typing import Any
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import idleleg, slot
from ludics.fleetworker.config import load_config

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
BG_RUN = os.path.join(ROOT, "issue-wave", "scripts", "bg-run.sh")
LEG = "w-t1-far-iterate"


def record(request_id: str, host: str, checkout: str, *, state: str = "running", worker: str = "w-1",
           wave: str = "w", kind: str = "correctness", standing: bool = True, agent: str = "home") -> dict[str, Any]:
    request: dict[str, Any] = {"wave": wave, "worker": worker, "agent_host": agent, "execution_host": host,
                               "kind": kind}
    if standing:
        request["standing"] = True
    return {"request_id": request_id, "state": state, "checkout": checkout, "request": request}


class IdleLeg(unittest.TestCase):
    def setUp(self) -> None:
        self.top = os.path.realpath(tempfile.mkdtemp(prefix="ludics-idleleg."))
        self.addCleanup(shutil.rmtree, self.top)
        self.worktree = os.path.join(self.top, "wt")
        self.runs = os.path.join(self.top, "runs")
        os.makedirs(os.path.join(self.worktree, "sub"))
        os.makedirs(os.path.join(self.runs, "run-9"))
        self.env = {"BG_RUN_DIR": os.path.join(self.runs, "run-9")}

    def records(self, **leg: Any) -> list[dict[str, Any]]:
        return [record("w-t1-home-iterate", "home", self.worktree), record(LEG, "far", "/far/wt", **leg)]

    def run_dir(self, request: str = LEG) -> str:
        """A run directory bg-run.sh allocates beside the batch's own, naming ``request``."""
        made = subprocess.run([BG_RUN, "new", self.runs], capture_output=True, text=True, check=False)
        self.assertEqual(made.returncode, 0, made.stderr)
        path = made.stdout.strip()
        with open(os.path.join(path, "request"), "w", encoding="utf-8") as f:
            f.write(request + "\n")
        return path

    def lines(self, records: list[dict[str, Any]], env: dict[str, str] | None = None, cwd: str = "",
              bg_run: str = BG_RUN, budget: float = idleleg.BUDGET) -> list[str]:
        return idleleg.lines("home", records, self.env if env is None else env, bg_run, budget,
                             cwd=cwd or self.worktree)

    def finished(self, status: int = 0, at: float | None = None) -> str:
        """A run of the leg that ended with ``status``, started at ``at`` (its pid file's time)."""
        path = self.run_dir()
        done = subprocess.run([BG_RUN, "start", path, "--", "sh", "-c", f"exit {status}"], capture_output=True,
                              check=False)
        self.assertEqual(done.returncode, status, done.stderr)  # start returns its command's status
        if at is not None:
            os.utime(os.path.join(path, "pid"), (at, at))
        return path

    def unreachable(self, at: float) -> str:
        return self.finished(4, at=at)

    def killed(self, at: float) -> str:
        return self.finished(137, at=at)

    def termed(self, at: float) -> str:
        return self.finished(143, at=at)

    def died(self, at: float) -> str:
        """A run of the leg whose task was killed before its command returned: bg-run.sh reads DIED."""
        path = self.run_dir()
        gone = subprocess.Popen(["true"])
        gone.wait()
        with open(os.path.join(path, "pid"), "w", encoding="utf-8") as f:
            f.write(f"{gone.pid}\n\n")
        os.utime(os.path.join(path, "pid"), (at, at))
        return path

    def test_an_idle_leg_is_named_as_the_place_to_run(self) -> None:
        self.finished()  # a leg that ran and finished leaves it idle
        self.run_dir("another-request")
        lines = self.lines(self.records())
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(f"EXECUTION SLOT home: your standing leg {LEG} on far is idle", lines[0])
        self.assertIn(f"no run of it under {self.runs} may still hold it", lines[0])
        self.assertIn("a batch whose source is already pushed can run there instead, as an `execution leg` at that SHA",
                      lines[0])
        self.assertIn("far's own slots are not read from here", lines[0])
        self.assertEqual(self.lines(self.records(), cwd=os.path.join(self.worktree, "sub")), lines,
                         "a batch in a subdirectory of the worktree is the worker's too")

    def test_no_standing_leg_names_nothing(self) -> None:
        mine = record("w-t1-home-iterate", "home", self.worktree)
        for records, why in (
                ([mine], "no leg at all"),
                ([mine, record(LEG, "far", "/far/wt", standing=False)], "a non-standing record is no leg"),
                ([mine, record(LEG, "far", "/far/wt", kind="measurement")], "a measurement is no leg"),
                ([mine, record(LEG, "far", "/far/wt", worker="w-2")], "another worker's leg"),
                ([mine, record(LEG, "far", "/far/wt", wave="v")], "another wave's leg"),
                ([mine, record(LEG, "far", "/far/wt", state="concluded")], "a concluded leg"),
                ([mine, record(LEG, "far", "/far/wt", state="reserved")], "a leg never dispatched"),
                ([mine, record(LEG, "far", "/far/wt", agent="far")], "another agent host's record"),
                ([record("w-t1-home-iterate", "home", "/elsewhere"), record(LEG, "far", "/far/wt")],
                 "the batch runs outside its record's checkout"),
                ([record("w-t1-home-iterate", "home", self.worktree + "-other"), record(LEG, "far", "/far/wt")],
                 "a sibling path sharing the prefix is not the checkout"),
                ([record("w-t1-home-iterate", "home", "wt"), record(LEG, "far", "/far/wt")], "a relative checkout"),
                ([record("w-t1-home-iterate", "home", "/a\0b"), record(LEG, "far", "/far/wt")], "a NUL in the checkout"),
                ([record("w-t1-home-iterate", "home", self.worktree, agent="away"), record(LEG, "far", "/far/wt")],
                 "this box is not the worker's agent host (a leg's own slot on its box)"),
                ([mine, record("w-t2-home-iterate", "home", self.worktree, worker="w-2"), record(LEG, "far", "/far/wt")],
                 "two workers claim the checkout"),
        ):
            with self.subTest(why=why):
                self.assertEqual(self.lines(records), [])

    def test_a_busy_leg_names_nothing(self) -> None:
        spawned = subprocess.run([BG_RUN, "spawn", self.runs, "--", "sleep", "30"], capture_output=True, text=True,
                                 check=False)
        self.assertEqual(spawned.returncode, 0, spawned.stderr)
        busy = spawned.stdout.strip()
        self.addCleanup(subprocess.run, [BG_RUN, "stop", busy], capture_output=True, check=False)
        with open(os.path.join(busy, "request"), "w", encoding="utf-8") as f:
            f.write(LEG + "\n")  # as `execution leg` writes it, the run's own command
        self.assertEqual(self.lines(self.records()), [], "a running leg is busy")
        stopped = subprocess.run([BG_RUN, "stop", busy], capture_output=True, text=True, check=False)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(self.lines(self.records()), [], "a stopped leg may have left its runner on the box")
        self.finished(0, at=os.stat(os.path.join(busy, "pid")).st_mtime + 10)
        self.assertEqual(len(self.lines(self.records())), 1, "a later run that ended rc=0 settles it")

    def test_a_run_that_may_have_left_its_runner_holds_the_leg_until_a_later_clean_run(self) -> None:
        for name, make in (("rc=4, the leg's UNREACHABLE", self.unreachable), ("DIED", self.died),
                           ("rc=137, a killed leg", self.killed), ("rc=143, a TERMed leg", self.termed)):
            with self.subTest(name=name):
                shutil.rmtree(self.runs)
                os.makedirs(os.path.join(self.runs, "run-9"))
                make(1000.0)
                self.assertEqual(self.lines(self.records()), [])
                self.finished(0, at=900.0)
                self.assertEqual(self.lines(self.records()), [], "an EARLIER clean run settles nothing")
                self.finished(1, at=1100.0)
                self.assertEqual(self.lines(self.records()), [], "a later run that did not end rc=0 neither")
                self.finished(0, at=1100.0)
                self.assertEqual(len(self.lines(self.records())), 1, "a later rc=0 run does")
        shutil.rmtree(self.runs)
        os.makedirs(os.path.join(self.runs, "run-9"))
        self.finished(1)
        self.assertEqual(len(self.lines(self.records())), 1, "a run that ended rc=1 is over")

    def test_a_starting_or_unreadable_run_counts_as_busy(self) -> None:
        self.run_dir()  # no pid published: STARTING
        self.assertEqual(self.lines(self.records()), [])
        broken = os.path.join(self.top, "bg-run.sh")
        with open(broken, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho 'something else'\nexit 0\n")
        os.chmod(broken, 0o755)
        self.assertEqual(self.lines(self.records(), bg_run=broken), [], "an answer that is no verdict")
        self.assertEqual(self.lines(self.records(), bg_run=os.path.join(self.top, "missing")), [], "no bg-run.sh")

    def test_the_budget_bounds_the_lookup(self) -> None:
        self.finished()
        missing = os.path.join(self.top, "missing")
        self.assertEqual(len(self.lines(self.records(), bg_run=missing, budget=1)), 1,
                         "a published rc is read with no probe")
        self.assertEqual(self.lines(self.records(), bg_run=missing, budget=0), [], "a spent budget names nothing")
        self.assertEqual(self.lines(self.records(), bg_run=missing, budget=-0.5), [])
        with mock.patch.object(idleleg.time, "monotonic", side_effect=[0.0] + [2.0] * 20):
            self.assertEqual(self.lines(self.records(), bg_run=missing, budget=1), [],
                             "a clock past the budget before a directory is judged: busy (a fake clock)")
        for name in ("hand-a", "hand-b", "hand-c", "hand-d"):
            os.makedirs(os.path.join(self.runs, name))
        names = mock.Mock(wraps=idleleg.names)
        with mock.patch.object(idleleg.time, "monotonic", side_effect=[0.0, 2.0] + [2.0] * 20), \
                mock.patch.object(idleleg, "names", names):
            self.assertIs(idleleg.busy(self.runs, self.env["BG_RUN_DIR"], frozenset({LEG}), missing, 1.0), True,
                          "a budget spent mid-scan: busy (a fake clock)")
        self.assertLessEqual(names.call_count, 1, "and the scan stopped there, its other directories unread")
        for name in ("hand-a", "hand-b", "hand-c", "hand-d"):
            os.rmdir(os.path.join(self.runs, name))
        self.run_dir()
        slow = os.path.join(self.top, "slow-bg-run.sh")
        with open(slow, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexec sleep 30\n")
        os.chmod(slow, 0o755)
        started = time.monotonic()
        self.assertEqual(self.lines(self.records(), bg_run=slow, budget=0.5), [], "a run not judged in time is busy")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.lines(self.records(), bg_run=slow, budget=0), [], "and none is asked with no time left")
        started = time.monotonic()
        self.assertEqual(self.lines(self.records(), bg_run=slow, budget=100), [])
        self.assertLess(time.monotonic() - started, idleleg.BUDGET + 3, "never past BUDGET")

    def test_a_request_file_off_the_allowlist_is_not_the_legs(self) -> None:
        for name, content in (("hand-6", LEG), ("hand-7", LEG + "\nmore\n"), ("hand-8", " " + LEG + "\n")):
            path = os.path.join(self.runs, name)
            os.makedirs(path)
            with open(os.path.join(path, "request"), "w", encoding="utf-8") as f:
                f.write(content)
        linked = os.path.join(self.runs, "hand-link")
        os.makedirs(linked)
        target = os.path.join(self.top, "request-target")
        with open(target, "w", encoding="utf-8") as f:
            f.write(LEG + "\n")
        os.symlink(target, os.path.join(linked, "request"))
        # None of them is read as the leg's run (each would read STARTING, busy), so the leg is idle.
        self.assertEqual(len(self.lines(self.records())), 1)

    def test_a_run_of_another_record_sharing_the_worktree_holds_the_leg(self) -> None:
        twin = record("w-t1-twin-iterate", "far", "/far/wt", worker="w-other")
        spawned = subprocess.run([BG_RUN, "spawn", self.runs, "--", "sleep", "30"], capture_output=True, text=True,
                                 check=False)
        self.assertEqual(spawned.returncode, 0, spawned.stderr)
        live = spawned.stdout.strip()
        self.addCleanup(subprocess.run, [BG_RUN, "stop", live], capture_output=True, check=False)
        with open(os.path.join(live, "request"), "w", encoding="utf-8") as f:
            f.write("w-t1-twin-iterate\n")
        self.assertEqual(self.lines([*self.records(), twin]), [], "the twin's live run takes the same worktree lock")
        slashed = record("w-t1-twin-iterate", "far", "/far/wt//", worker="w-other")
        self.assertEqual(self.lines([*self.records(), slashed]), [], "a trailing separator names the same worktree")
        elsewhere = record("w-t1-twin-iterate", "far", "/far/other-wt", worker="w-other")
        self.assertEqual(len(self.lines([*self.records(), elsewhere])), 1, "a run in another worktree does not")

    def test_a_leg_with_no_bound_worktree_is_not_named(self) -> None:
        for checkout in (None, "", "far/wt"):
            with self.subTest(checkout=checkout):
                records = self.records()
                if checkout is None:
                    del records[1]["checkout"]
                else:
                    records[1]["checkout"] = checkout
                self.assertEqual(self.lines(records), [])

    def test_a_window_or_measurement_on_the_leg_box_names_nothing(self) -> None:
        self.assertEqual(self.lines(self.records(state="suspended")), [])
        measured = [*self.records(), record("m-1", "far", "/far/m", kind="measurement", standing=False, state="launching")]
        self.assertEqual(self.lines(measured), [])
        concluded = [*self.records(), record("m-1", "far", "/far/m", kind="measurement", standing=False, state="concluded")]
        self.assertEqual(len(self.lines(concluded)), 1)

    def test_without_its_run_directory_the_batch_cannot_tell(self) -> None:
        for env in ({}, {"BG_RUN_DIR": ""}, {"BG_RUN_DIR": "runs/run-9"},
                    {"BG_RUN_DIR": os.path.join(self.top, "missing", "run-1")}):
            with self.subTest(env=env):
                self.assertEqual(self.lines(self.records(), env=env), [])


class SlotWait(unittest.TestCase):
    """The line comes once, right after the wait's own, and only when the batch waits."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="ludics-idleleg-slot.")
        self.addCleanup(shutil.rmtree, self.dir)

    def take(self, wait: int, elsewhere: mock.Mock) -> str:
        err = io.StringIO()
        with mock.patch.object(slot, "run_command", mock.Mock(side_effect=cli.Exit(0))), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err), self.assertRaises(cli.Exit):
            slot.take_slot("testbox", self.dir, 1, 0, True, wait, None, ["make"], None, elsewhere=elsewhere)
        return err.getvalue()

    def test_said_after_the_wait_line_once(self) -> None:
        descriptor = os.open(os.path.join(self.dir, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elsewhere = mock.Mock(return_value=["IDLE LEG LINE"])
        err = self.take(2, elsewhere)
        self.assertEqual(elsewhere.call_count, 1)
        left = elsewhere.call_args.args[0]
        self.assertTrue(0 < left <= 2, f"given the wait's time left, {left}")
        self.assertEqual(err.count("IDLE LEG LINE"), 1)
        self.assertLess(err.index("waiting up to 2s for an execution slot"), err.index("IDLE LEG LINE"))

    def scheduled(self, released_at: float, lookup: float) -> tuple[list[float], bool]:
        """``take_slot --wait 3`` on a fake clock: slot 1 frees at ``released_at`` and THE IDLE LEG's
        lookup takes ``lookup`` seconds; the times slot 1 was tried, and whether the command ran."""
        clock = [100.0]
        path = os.path.join(self.dir, "slot.1")
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o644))
        slot1 = os.stat(path).st_ino
        tries: list[float] = []

        def flock(descriptor: int, operation: int) -> None:
            if os.fstat(descriptor).st_ino != slot1:
                return  # the waiting record's own file
            if operation & fcntl.LOCK_UN:
                return
            tries.append(round(clock[0] - 100.0, 3))
            if clock[0] - 100.0 < released_at:
                raise BlockingIOError("held")

        def sleep(seconds: float) -> None:
            clock[0] += seconds

        def elsewhere(left: float) -> list[str]:
            clock[0] += lookup
            return []

        fake_time = mock.Mock(wraps=time)
        fake_time.monotonic = lambda: clock[0]
        fake_time.sleep = sleep
        fake_fcntl = mock.Mock(wraps=fcntl)
        fake_fcntl.flock = flock
        fake_fcntl.LOCK_EX, fake_fcntl.LOCK_NB, fake_fcntl.LOCK_UN, fake_fcntl.LOCK_SH = (
            fcntl.LOCK_EX, fcntl.LOCK_NB, fcntl.LOCK_UN, fcntl.LOCK_SH)
        ran = mock.Mock(side_effect=cli.Exit(0))
        with mock.patch.object(slot, "time", fake_time), mock.patch.object(slot, "fcntl", fake_fcntl), \
                mock.patch.object(slot, "run_command", ran), mock.patch.object(slot, "waiting_holders", return_value=""), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(cli.Exit):
            slot.take_slot("testbox", self.dir, 1, 0, True, 3, None, ["make"], None, elsewhere=elsewhere)
        return tries, ran.called

    def test_the_lookup_moves_no_try_of_the_wait(self) -> None:
        """THE SCHEDULE (the checkpoint's --wait 3 case): with a 0.5 s lookup the tries still fall at
        0, 1, 2 and 3 s, so a slot freed at 3.25 s is refused as without it, and one freed at 2.9 s runs.
        A lookup that spans whole seconds skips those tries and moves none after it."""
        for lookup, want in ((0.0, [0.0, 1.0, 2.0, 3.0]), (0.5, [0.0, 1.0, 2.0, 3.0]), (2.4, [0.0, 3.0])):
            with self.subTest(lookup=lookup):
                tries, ran = self.scheduled(3.25, lookup)
                self.assertEqual(tries, want)
                self.assertFalse(ran, "the last try is at the deadline, before the release")
                tries, ran = self.scheduled(2.9, lookup)
                self.assertEqual(tries, want)
                self.assertTrue(ran)
        tries, ran = self.scheduled(3.25, 7.0)
        self.assertEqual((tries, ran), ([0.0], False), "a lookup that overran the wait gets no try past it")

    def test_not_judged_when_a_slot_is_free(self) -> None:
        elsewhere = mock.Mock(return_value=["IDLE LEG LINE"])
        self.assertNotIn("IDLE LEG LINE", self.take(2, elsewhere))
        elsewhere.assert_not_called()

    def test_cmd_slot_judges_its_own_registry_read(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": self.dir},
                          host="testbox")
        read = [record("r", "testbox", "/wt")]
        take = mock.Mock(side_effect=cli.Exit(0))
        lines = mock.Mock(return_value=[])
        with mock.patch.object(slot, "read_registry", return_value=read), mock.patch.object(slot, "registry_source"), \
                mock.patch.object(slot, "take_slot", take), mock.patch.object(idleleg, "lines", lines), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(cli.Exit):
                slot.cmd_slot(cfg, ["--cpu", "--", "make"])
            lines.assert_not_called()  # judged only once the batch waits
            take.call_args.kwargs["elsewhere"](3.0)
        self.assertEqual(lines.call_args.args[:2], ("testbox", read))
        self.assertEqual(lines.call_args.args[3:], ("/x/issue-wave/scripts/bg-run.sh", 3.0))


if __name__ == "__main__":
    unittest.main()

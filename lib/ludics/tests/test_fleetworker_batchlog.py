"""``fleetworker/batchlog.py``: THE BATCH LOG of a box's ``execution slot`` batches (ludics#181), and
THE BATCH EVIDENCE that ``execution.py`` reads from it."""

import contextlib
import fcntl
import io
import json
import os
import signal
import subprocess
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import batchlog, execution, slot
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.tests import test_fleetworker_treestate as treestate_cases


class Slots(treestate_cases.Fixture):
    """Whole batches, each through ``slot.cmd_slot`` in a child process."""

    def setUp(self) -> None:
        super().setUp()
        self.slots = os.path.join(self.dir, "state", "testbox")
        self.log = os.path.join(self.slots, batchlog.NAME)

    def lines(self) -> list[dict[str, Any]]:
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def test_a_batch_leaves_one_line_with_what_ran_and_how_it_ended(self) -> None:
        before = datetime.now(timezone.utc) - timedelta(seconds=1)
        rc, _ = self.batch("sh", "-c", "exit 3", own=self.wt, flags=("--cpu",))
        self.assertEqual(rc, 3)
        [line] = self.lines()
        times = [datetime.fromisoformat(line.pop(key)) for key in ("started", "ended")]
        self.assertEqual([before, *times], sorted([before, *times]))
        self.assertGreater(line.pop("pid"), 0)
        self.assertIn(line.pop("waited"), (0, 1))
        self.assertEqual(line, {"box": "testbox", "slot": 1, "kind": "cpu", "command": "sh -c 'exit 3'", "exit": 3,
                                "outcome": "exited", "request": None, "checkout": self.wt, "cwd": self.wt})

    def test_the_checkout_is_logged_as_it_was_named(self) -> None:
        link = os.path.join(self.dir, "link")
        os.symlink(self.wt, link)
        self.assertEqual(self.batch("true", own=link)[0], 0)
        self.assertEqual((self.lines()[-1]["checkout"], self.lines()[-1]["cwd"]), (link, self.wt))

    def test_the_status_is_the_callers_and_the_outcome_says_how_it_ended(self) -> None:
        for command, flags, status, exit_, outcome in (
                (("sh", "-c", "exit 124"), (), 124, 124, "exited"),
                (("sleep", "30"), ("--deadline", "1"), 124, 124, "deadline"),
                (("sh", "-c", "kill -TERM $$"), (), -signal.SIGTERM, 143, "signal TERM"),
                (("sh", "-c", "kill -KILL $$"), (), -signal.SIGKILL, 137, "signal KILL"),
                (("sh", "-c", 'kill -TERM "$PPID"; sleep 30'), (), -signal.SIGTERM, 143, "interrupted TERM")):
            with self.subTest(outcome=outcome, command=command):
                rc, log = self.batch(*command, flags=flags)
                self.assertEqual(rc, status, log)
                self.assertNotIn("Traceback", log)
                self.assertEqual((self.lines()[-1]["exit"], self.lines()[-1]["outcome"]), (exit_, outcome))

    def test_the_wait_for_a_slot_is_counted_apart_from_the_run(self) -> None:
        os.makedirs(self.slots)
        held = os.open(os.path.join(self.slots, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)

        def release_once_it_waits() -> None:
            until = time.monotonic() + 60
            while time.monotonic() < until and not any(n.startswith("waiting.") for n in os.listdir(self.slots)):
                time.sleep(0.05)
            time.sleep(2)
            fcntl.flock(held, fcntl.LOCK_UN)

        thread = threading.Thread(target=release_once_it_waits)
        thread.start()
        rc, log = self.batch("true", flags=("--wait", "60"))
        thread.join()
        self.assertEqual(rc, 0, log)
        [line] = self.lines()
        self.assertGreaterEqual(line["waited"], 2)
        ran = datetime.fromisoformat(line["ended"]) - datetime.fromisoformat(line["started"])
        self.assertLess(ran.total_seconds(), line["waited"])

    def test_a_batch_that_never_ran_leaves_no_line(self) -> None:
        self.assertEqual(self.batch("no-such-command-181")[0], 127)
        held = os.open(os.path.join(self.slots, "slot.1"), os.O_RDWR)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        rc, log = self.batch("true", flags=("--wait", "0"))
        self.assertEqual(rc, 1, log)
        self.assertEqual(self.lines(), [])

    def taken(self) -> None:
        os.makedirs(self.slots, exist_ok=True)
        held = os.open(os.path.join(self.slots, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)

    def test_a_batch_refused_after_a_wait_leaves_a_line_with_no_end(self) -> None:
        self.taken()
        rc, log = self.batch("make", "a b", own=self.wt, flags=("--cpu", "--wait", "2"))
        self.assertEqual(rc, 1, log)
        [line] = self.lines()
        self.assertIsNone(batchlog.batch_of(line), "to a reader of the batches that ran it is none")
        read = batchlog.refused_of(line)
        assert read is not None
        self.assertEqual((read.waited, read.batch.command), (line["waited"], "make 'a b'"))
        self.assertGreater(line.pop("pid"), 0)
        self.assertIn(line.pop("waited"), range(2, 30))
        self.assertLess(abs(datetime.now(timezone.utc) - datetime.fromisoformat(line.pop("refused"))), timedelta(seconds=60))
        self.assertEqual(line, {"box": "testbox", "kind": "cpu", "command": "make 'a b'", "exit": 1, "request": None,
                                "checkout": self.wt, "cwd": self.wt})

    def test_a_leg_refused_a_slot_is_named_as_the_leg_its_slot_plans_too(self) -> None:
        self.taken()
        for marks in (self.marks(""), batchlog.NO_MARKS):
            with self.subTest(marks=marks):
                rc, log = self.batch("gate", "tools/check.sh", flags=("--wait", "1"),
                                     env={batchlog.LEG_ENV: f"w-t1-leg\n1\n{marks}\n/far/wt"})
                self.assertEqual(rc, 1, log)
                line = self.lines()[-1]
                self.assertEqual((line["request"], line["checkout"], line["command"]), ("w-t1-leg", "/far/wt", "tools/check.sh"))
        self.assertEqual(len(self.lines()), 2)

    def test_a_refused_wait_for_a_measurement_is_logged_with_its_status(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {
            "FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.1",
            "FLEET_SLOT_STATE": os.path.join(self.dir, "state")}, host="testbox")
        held = Done(0, json.dumps([{"request_id": "win", "state": "launching",
                                    "request": {"execution_host": "testbox", "kind": "measurement"}}]))
        for later, status in ((held, 1), (Done(1, ""), 4), (Done(0, "torn {"), 4), (Done(255, ""), 4)):
            with self.subTest(later=later), mock.patch.object(slot, "listing", side_effect=[held, *[later] * 100]), \
                    mock.patch.object(slot, "registry_source"), mock.patch.object(slot, "release_waiter"), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(slot.cmd_slot(cfg, ["--wait-window=1", "--", "make"]), status)
                self.assertEqual(self.lines()[-1]["exit"], status)
                self.assertIn(self.lines()[-1]["waited"], range(1, 30))
        self.assertEqual(len(self.lines()), 4)

    def test_what_a_refusal_reads_after_the_wait_is_no_wait(self) -> None:
        self.taken()
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {
            "FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_BOX_CORRECTNESS_SLOTS": "testbox=1",
            "FLEET_SLOT_STATE": os.path.join(self.dir, "state")}, host="testbox")
        asked: list[bool] = []

        def read(*_: object, timeout: float | None = None, **__: object) -> list[dict[str, Any]]:
            if timeout is not None:  # the refusal's own read, of a slow anchor
                asked.append(True)
                time.sleep(1.2)
            return []

        with mock.patch.object(slot, "read_registry", side_effect=read), mock.patch.object(slot, "registry_source"), \
                mock.patch.object(slot, "inhibitor_path", return_value=None), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(cli.Exit) as refused:
                slot.cmd_slot(cfg, ["--wait", "0", "--", "make"])
        self.assertEqual((refused.exception.rc, asked, self.lines()), (1, [True], []))

    def test_a_destination_that_is_no_regular_file_is_left_alone(self) -> None:
        os.makedirs(self.slots)
        target = os.path.join(self.dir, "target")

        def link() -> None:
            open(target, "w", encoding="utf-8").close()
            os.symlink(target, self.log)

        for kind, make, remove in (("symlink", link, os.unlink), ("fifo", lambda: os.mkfifo(self.log), os.unlink),
                                   ("directory", lambda: os.mkdir(self.log), os.rmdir)):
            with self.subTest(kind=kind):
                make()
                rc, log = self.batch("sh", "-c", "exit 5")
                self.assertEqual((rc, log.splitlines()[1:]), (5, []))
                remove(self.log)
        self.assertEqual(os.path.getsize(target), 0)

    def test_a_leg_names_its_request_worktree_and_runner(self) -> None:
        worktree = os.path.join(self.dir, "far wt")
        marks = self.marks("other\nmain-started\n")
        gate = ("sh", "-c", 'printf "%s" "${FLEET_SLOT_LEG-unset}"', "gate")
        rc, log = self.batch(*gate, "tools/check.sh", "a b", env={batchlog.LEG_ENV: f"w-t1-leg\n2\n{marks}\n{worktree}"})
        self.assertEqual(rc, 0, log)
        self.assertTrue(log.endswith("unset"), "the command does not inherit the leg's word")
        line = self.lines()[-1]
        self.assertEqual((line["request"], line["checkout"], line["cwd"], line["command"]),
                         ("w-t1-leg", worktree, worktree, "tools/check.sh 'a b'"))
        for said in ("w-t1-leg", f"w-t1-leg\nx\n{marks}\n/w", f"w-t1-leg\n0\n{marks}\n/w", f"w-t1-leg\n99\n{marks}\n/w"):
            with self.subTest(said=said):
                self.batch("echo", "ran", env={batchlog.LEG_ENV: said})
                line = self.lines()[-1]
                self.assertEqual((line["request"], line["checkout"], line["command"]), (None, None, "echo ran"))

    def test_holders_says_which_batch_runs_and_which_waits(self) -> None:
        """THE IDENTITY (ludics#2055): what the batch's line will say, a leg's its request and runner, and a waiter's slots."""
        os.makedirs(self.slots)
        go = os.path.join(self.dir, "go")
        marks = self.marks("main-started\n")
        leg = {batchlog.LEG_ENV: f"w-t1-leg\n2\n{marks}\n/srv/r-placed/w-1"}
        gate = ("sh", "-c", 'until [ -e "$0" ]; do sleep 0.1; done', go, "make", "-n")
        ended: list[int] = []
        threads = [threading.Thread(target=lambda: ended.append(self.batch(*gate, env=leg)[0])),
                   threading.Thread(target=lambda: ended.append(self.batch(
                       "true", own=self.wt, flags=("--cpu", "--wait", "60"))[0]))]
        lines: list[dict[str, Any]] = []
        try:
            for thread, event in zip(threads, ("held", "waiting"), strict=True):
                thread.start()
                until = time.monotonic() + 60
                while time.monotonic() < until and not any(line["event"] == event for line in lines):
                    done = subprocess.run([os.path.join(treestate_cases.CHECKOUT, "scripts", "py"), "-c", treestate_cases.BATCH,
                                           os.path.join(self.dir, "state"), "--holders"], stdin=subprocess.DEVNULL,
                                          capture_output=True, text=True, timeout=60, check=True)
                    lines = [json.loads(line) for line in done.stdout.splitlines()]
        finally:
            open(go, "w", encoding="utf-8").close()
            for thread in threads:
                if thread.ident is not None:
                    thread.join()
        self.assertEqual(ended, [0, 0])
        [held], [waiting] = ([line for line in lines if line["event"] == event] for event in ("held", "waiting"))
        self.assertEqual(held["record"]["batch"], {"request": "w-t1-leg", "command": "make -n", "checkout": "/srv/r-placed/w-1",
                                                   "cwd": "/srv/r-placed/w-1", "kind": "gpu"})
        self.assertEqual((waiting["batch"], waiting["place"], waiting["order"]), (
            {"request": None, "command": "true", "checkout": self.wt, "cwd": self.wt, "kind": "cpu"}, 1, [1]))
        self.assertEqual([(line["request"], line["command"]) for line in self.lines()], [("w-t1-leg", "make -n"), (None, "true")])

    def marks(self, text: str) -> str:
        path = os.path.join(self.dir, "marks")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_a_leg_whose_runner_never_started_leaves_no_line(self) -> None:
        for marks in (self.marks("main-unexecutable\n"), "/dev/null", os.path.join(self.dir, "none")):
            with self.subTest(marks=marks):
                rc, log = self.batch("sh", "-c", "exit 1", "tools/check.sh", env={batchlog.LEG_ENV: f"w-t1-leg\n1\n{marks}\n/w"})
                self.assertEqual(rc, 1, log)
                self.assertEqual(self.lines(), [])

    def test_a_nested_batch_is_its_enclosing_slots_line(self) -> None:
        inner = ('exec "$0" -c "$1" "$2" -- sh -c "exit 6"', os.path.join(treestate_cases.CHECKOUT, "scripts", "py"),
                 treestate_cases.BATCH, os.path.join(self.dir, "state"))
        rc, log = self.batch("sh", "-c", *inner)
        self.assertEqual(rc, 6, log)
        self.assertEqual([line["exit"] for line in self.lines()], [6])

    def test_the_far_side_reads_a_files_last_mebibyte(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {"FLEET_SLOT_STATE": "/the/callers"}, host="testbox")
        root = os.path.dirname(self.slots)
        far = {"PATH": os.environ["PATH"], "HOME": self.dir, "FLEET_SLOT_STATE": root}

        def here(_cfg: object, _box: str, script: str, args: list[str], capture: bool = False) -> execution.Done:
            done = subprocess.run(["bash", "-s", "--", *args], input=script, capture_output=True, text=True, check=False, env=far)
            return execution.Done(done.returncode, done.stdout)

        def answer() -> execution.SlotRecord | str:
            with mock.patch.object(execution, "run_on", here), mock.patch.object(execution, "prelude", return_value=""):
                return execution.slot_record(cfg, "testbox", batchlog.NAME, "the log")

        os.makedirs(self.slots)
        self.assertEqual(answer(), execution.SlotRecord(self.log, None))
        far["FLEET_SLOT_STATE"] = "$HOME/state"
        self.assertEqual(answer(), execution.SlotRecord(self.log, None), "expanded there, as config.local_path does")
        far["FLEET_SLOT_STATE"] = ""
        unset = os.path.join(self.dir, ".local/state/fleet-execution-slots/testbox", batchlog.NAME)
        self.assertEqual(answer(), execution.SlotRecord(unset, None))
        far["FLEET_SLOT_STATE"] = root
        with open(self.log, "w", encoding="utf-8") as f:
            f.write("a\nb\n")
        self.assertEqual(answer(), execution.SlotRecord(self.log, "a\nb\n"))
        with open(self.log, "w", encoding="utf-8") as f:
            f.write("x" * 100 + "\n" + ("y" * 99 + "\n") * 10486)
        read = answer()
        assert isinstance(read, execution.SlotRecord) and read.text is not None
        self.assertEqual((read.cut, set(read.text.split("\n"))), (True, {"y" * 99, ""}))
        whole = "\u00e9" * (execution.SLOT_RECORD_READ // 2 - 1) + "z\n"  # its last byte is the limit's
        with open(self.log, "w", encoding="utf-8") as f:
            f.write(whole)
        self.assertEqual(answer(), execution.SlotRecord(self.log, whole))
        with open(self.log, "w", encoding="utf-8") as f:
            f.write("z" + whole)
        self.assertEqual(answer(), execution.SlotRecord(self.log, "", cut=True))

    def test_a_host_that_left_the_roster_is_unread(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {"FLEET_BOXES": "testbox"}, host="testbox")
        said = execution.batch_evidence(cfg, "gone-box", "w-t1", "/w/t1")
        self.assertRegex(said, "^execution slot batch log unread on gone-box: .")
        self.assertNotIn("\n", said)


class Lines(unittest.TestCase):
    LINE: dict[str, Any] = {"started": "2026-12-25T10:00:00+00:00", "ended": "2026-12-25T10:05:12+00:00", "exit": 0,
                            "command": "make check", "outcome": "exited", "waited": 40, "box": "b", "slot": 2, "pid": 7,
                            "kind": "cpu", "request": "w-t1", "checkout": "/w/t1", "cwd": "/w/t1/sub"}

    def batch(self, **over: Any) -> batchlog.Batch:
        read = batchlog.batch_of({**self.LINE, **over})
        assert read is not None
        return read

    def test_a_later_writers_line_is_read(self) -> None:
        self.assertEqual(self.batch(energy={"j": 1}), self.batch())
        self.assertEqual((self.batch().waited, self.batch().cwd), (40, "/w/t1/sub"))

    def test_a_field_missing_or_of_another_type_is_absent(self) -> None:
        self.assertIsNone(self.batch(waited="long").waited)
        self.assertIsNone(self.batch(waited=True).waited)
        self.assertIsNone(self.batch(request=["x"]).request)
        bare = batchlog.batch_of({key: self.LINE[key] for key in ("started", "ended", "exit", "command")})
        assert bare is not None
        self.assertEqual((bare.waited, bare.checkout, bare.outcome), (None, None, None))

    def test_a_line_that_is_no_batch_that_ran_is_skipped(self) -> None:
        for key, value in (("ended", None), ("started", "10:00"), ("started", "2026-12-25T10:00:00"), ("exit", "0"),
                           ("exit", None), ("command", ["make"]), ("command", None)):
            self.assertIsNone(batchlog.batch_of({**self.LINE, key: value}), (key, value))

    def test_only_a_refused_batchs_line_reads_as_one(self) -> None:
        refused = {key: value for key, value in self.LINE.items() if key not in ("started", "ended", "slot", "outcome")}
        refused["refused"] = self.LINE["ended"]
        self.assertIsNotNone(batchlog.refused_of(refused))
        self.assertIsNotNone(batchlog.refused_of({**refused, "later": 1}))
        for line in (self.LINE, {**refused, "ended": self.LINE["ended"]}, {**refused, "refused": "10:00"}, {**refused, "waited": "long"}):
            self.assertIsNone(batchlog.refused_of(line), line)

    def test_a_worker_is_known_by_its_request_its_checkout_or_where_it_ran(self) -> None:
        other: dict[str, Any] = {"request": None, "checkout": None, "cwd": None}
        for over, theirs in (({"request": "w-t1"}, True), ({"checkout": "/w/t1/"}, True), ({"cwd": "/w/t1/lib"}, True),
                             ({"checkout": "/w/t10", "cwd": "/w"}, False), ({}, False)):
            with self.subTest(over=over):
                self.assertEqual(batchlog.is_workers(self.batch(**{**other, **over}), "w-t1", "/w/t1"), theirs)
        self.assertFalse(batchlog.is_workers(self.batch(**{**other, "cwd": "/w/t1"}), "w-t1", ""), "a record with no checkout")

    def test_a_batch_is_described_on_one_line(self) -> None:
        self.assertEqual(batchlog.described(self.batch()), "2026-12-25T10:00:00+00:00 exit 0, 312s, waited 40s: make check")
        said = batchlog.described(self.batch(exit=124, outcome="deadline", waited=None, command="sh -c 'a\nb'" + "c" * 200))
        self.assertTrue(said.startswith("2026-12-25T10:00:00+00:00 exit 124 (deadline), 312s: sh -c 'a\\u000ab'c"), said)
        self.assertTrue(said.endswith("c..."), said)

    def test_a_long_list_counts_the_batches_it_leaves_out(self) -> None:
        first = datetime.fromisoformat(self.LINE["ended"])
        logged = [self.batch(command=f"batch-{i}", exit=i % 2, ended=(first + timedelta(seconds=i)).isoformat()) for i in range(200)]
        said = batchlog.listed([logged[-1], *logged[:-1]])  # whatever order the file has
        self.assertLess(len(said), batchlog.SHOWN_WIDTH + 400)
        shown = said.count("make") + said.count("batch-")
        self.assertTrue(said.startswith(f"200 ended, 100 of them not exit 0: the {200 - shown} earliest not listed; "), said)
        self.assertTrue(said.endswith("batch-199"), said)


class Evidence(unittest.TestCase):
    """THE BATCH EVIDENCE at ``execution conclude``."""

    def setUp(self) -> None:
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")

    def read(self, answer: execution.SlotRecord | str) -> str:
        with mock.patch.object(execution, "slot_record", return_value=answer):
            return execution.batch_evidence(self.cfg, "rog", "w-t1", "/w/t1", "2026-12-25T09:00:00+00:00")

    def test_the_workers_batches_since_the_reservation_are_listed(self) -> None:
        lines = [{**Lines.LINE, "ended": "2026-12-24T10:00:00+00:00", "command": "an earlier wave"}, Lines.LINE,
                 {**Lines.LINE, "request": None, "checkout": "/w/t2", "cwd": "/w/t2", "command": "another worker"},
                 {**Lines.LINE, "exit": 1, "command": "red"}]
        text = "torn {\n" + "".join(json.dumps(line) + "\n" for line in lines)
        self.assertEqual(self.read(execution.SlotRecord("/s/rog/batches.jsonl", text)),
                         "execution slot batches on rog (rog:/s/rog/batches.jsonl): 2 ended, 1 of them not exit 0:"
                         " 2026-12-25T10:00:00+00:00 exit 0, 312s, waited 40s: make check;"
                         " 2026-12-25T10:00:00+00:00 exit 1, 312s, waited 40s: red")

    def test_nothing_logged_and_nothing_read_are_said_apart(self) -> None:
        none = "no execution slot batch of this worker logged on rog (/s/b)"
        self.assertEqual(self.read(execution.SlotRecord("/s/b", None)), none)
        self.assertEqual(self.read(execution.SlotRecord("/s/b", "")), none)
        unread = "execution slot batch log unread: rog did not answer"
        self.assertEqual(self.read(unread), unread)

    def test_a_cut_log_is_always_said(self) -> None:
        text = json.dumps(Lines.LINE) + "\n"
        # Slots append in either order: an older line in the part read does not show that none was cut.
        older = json.dumps({**Lines.LINE, "ended": "2026-12-20T10:00:00+00:00"}) + "\n"
        said = f"; only the log's last {execution.SLOT_RECORD_READ} bytes were read, so earlier ones may be missing"
        for kept in (text, older + text, older):
            with self.subTest(kept=kept):
                self.assertTrue(self.read(execution.SlotRecord("/s/b", kept, cut=True)).endswith(said))
                self.assertNotIn(said, self.read(execution.SlotRecord("/s/b", kept)))

    def test_every_clause_marks_a_retry(self) -> None:
        for answer in (execution.SlotRecord("/s/b", json.dumps(Lines.LINE)), execution.SlotRecord("/s/b", None),
                       "execution slot batch log unread: rog did not answer"):
            self.assertTrue(execution.box_clause("done", f"done; {self.read(answer)}", "rog"), answer)


if __name__ == "__main__":
    unittest.main()

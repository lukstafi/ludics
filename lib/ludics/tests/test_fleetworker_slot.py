"""ludics.fleetworker.slot: the markers of an enclosing slot or measurement hold are judged against
the locks held NOW, never trusted (THE NESTED SLOT, THE MEASUREMENT'S OWN RUN)."""

import contextlib
import fcntl
import io
import itertools
import os
import json
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
import unittest

from collections.abc import Callable
from typing import Any
from unittest import mock

from ludics import cli
from ludics.fleetworker import batchlog, holders, leg, runfacts, slot, slotrecord
from ludics.fleetworker.config import box_correctness_slots, box_cpu_on_tokens, box_gpu_tokens, load_config
from ludics.fleetworker.slot import (
    Covered,
    Holder,
    Inside,
    Refused,
    Take,
    Uncovered,
    Unread,
    await_measurements,
    drain_slot,
    holder_line,
    judge_measurement,
    judge_nested,
    parse_slot,
    read_holder,
    read_registry,
    record_holder,
    unreachable_lines,
)
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.prreview import mergebuild
from ludics.tests import fake
from ludics.tests.test_fleetworker_leg import running_pid, stopped_caller_ends_its_reader


def setUpModule() -> None:
    """No case sees the caller's bg-run.sh run (ludics#2429). Inside one, ``cmd_slot`` would ask ``ps`` about it with
    a timeout, for which Python may call the ``time.sleep`` a case replaces, and the slots that cases start in child
    processes would add their batches to its record. A case about a run names its own."""
    unittest.enterModuleContext(mock.patch.dict(os.environ))
    os.environ.pop("BG_RUN_DIR", None)


class PipelineWarning(unittest.TestCase):
    def test_plain_pipelines(self) -> None:
        for shell in ("sh", "bash"):
            for script in ("false | cat", "false|cat; exit 7", "true && false | cat",
                           "printf '%s' 'a|b' | cat", r'false | cat; printf "%s\n" pipeline-ran',
                           r'printf "a\"|b" | cat', "python -m pytest . | tee run.log",
                           "printf set | cat", "echo if | cat", "printf '%s' '${HOME}' | cat",
                           "printf '%s' '$(false | cat)' | cat", "printf '%s' '`false | cat`' | cat", "true || false | cat", "false |& cat"):
                with self.subTest(shell=shell, script=script):
                    self.assertEqual(slot.unguarded_pipeline([shell, "-c", script]), "|&" not in script)

    def test_closed_boundary(self) -> None:
        for script in ("true", "true || false", "printf 'a|b'", 'printf "a|b"', r"echo a\|b",
                       "set -o pipefail; false | cat", "\nset -euo pipefail\nfalse | cat",
                       "echo 'set -o pipefail'", "echo $(false | cat)", "echo `false | cat`",
                       "cat <<EOF\nfalse | cat\nEOF", "f() { false | cat; }; f",
                       "if true; then false | cat; fi", "echo ${x} | cat", "false | cat >out",
                       "# false | cat", "echo 'unterminated | cat", "false & cat",
                       "set +o pipefail; false | cat", "eval 'set -o pipefail'; false | cat",
                       "source options.sh; false | cat", "time set -o pipefail; false | cat",
                       "command set -o pipefail; false | cat", "builtin set -o pipefail; false | cat", "$cmd -o pipefail; false | cat",
                       'X=x "set" -o pipefail; false | cat', '"set" -o pipefail; false | cat', "false |", "| cat", "false | | cat"):
            with self.subTest(script=script):
                self.assertFalse(slot.unguarded_pipeline(["bash", "-c", script]))
        for command in (["env", "bash", "-c", "false | cat"], ["zsh", "-c", "false | cat"],
                        ["/bin/bash", "-c", "false | cat"], ["bash", "script.sh"],
                        ["bash", "-ec", "false | cat"], ["sh", "-c"]):
            self.assertFalse(slot.unguarded_pipeline(command))


class Locks(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-slot-test."))
        self.held: list[int] = []

    def tearDown(self) -> None:
        for descriptor in self.held:
            os.close(descriptor)
        shutil.rmtree(self.dir)

    def hold(self, name: str, mode: int = fcntl.LOCK_EX) -> None:
        descriptor = os.open(os.path.join(self.dir, name), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
        self.held.append(descriptor)

    def touch(self, name: str) -> None:
        with open(os.path.join(self.dir, name), "w"):
            pass

    def nested(self, marker: str, cap: int = 1, tokens: int = 0, cpu: bool = False) -> object:
        with contextlib.redirect_stderr(io.StringIO()):
            return judge_nested("testbox", self.dir, cap, tokens, cpu, marker, ["echo", "x"])


class NestedSlot(Locks):
    def test_a_held_slot_on_this_box_covers_the_batch(self) -> None:
        self.hold("slot.1")
        self.assertEqual(self.nested("testbox 1 1 gpu"), Inside())

    def test_a_marker_that_names_nothing_held_is_said_and_ignored(self) -> None:
        self.touch("slot.1")
        for marker in ("testbox 1 1 gpu", "other 1 1 gpu", "garbage", "testbox 2 1 gpu", "testbox x 1 gpu"):
            self.assertEqual(self.nested(marker), Take(), marker)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            judge_nested("testbox", self.dir, 1, 0, False, "testbox 1 1 gpu", ["echo"])
        self.assertIn("FLEET_SLOT_HELD='testbox 1 1 gpu' does not cover this batch (slot 1 is not held); taking a slot", err.getvalue())

    def test_a_live_measurement_hold_makes_a_held_slot_prove_nothing(self) -> None:
        self.hold("slot.1")
        self.hold("measurement.lock", fcntl.LOCK_SH)
        self.assertEqual(self.nested("testbox 1 1 gpu"), Take())

    def test_a_gpu_batch_inside_a_cpu_slot_is_refused(self) -> None:
        self.hold("slot.3")
        verdict = self.nested("testbox 3 3 cpu", cap=3, tokens=1)
        self.assertIsInstance(verdict, Refused)
        self.assertEqual(self.nested("testbox 3 3 cpu", cap=3, tokens=1, cpu=True), Inside())


class MeasurementHold(Locks):
    def test_unlistable_drain_refuses_before_command(self) -> None:
        with (
            mock.patch.object(slot.os, "listdir", side_effect=PermissionError(13, "denied")),
            mock.patch.object(slot, "run_command", side_effect=RuntimeError("command started")) as run,
            self.assertRaises(cli.Exit) as refused,
        ):
            slot.hold("testbox", None, "test", os.path.join(self.dir, "measurement.lock"),
                      "testbox m1", 0, ["true"], None)
        self.assertEqual(refused.exception.rc, 1)
        run.assert_not_called()

    def test_the_one_outstanding_measurement_under_a_live_hold_covers_the_batch(self) -> None:
        self.hold("measurement.lock", fcntl.LOCK_SH)
        self.assertEqual(judge_measurement("testbox", self.dir, "testbox m1", "m1"), Covered("m1", ""))
        # The probe reads no registry: the lock alone.
        self.assertEqual(judge_measurement("testbox", self.dir, "testbox m1", None), Covered("m1", ""))
        # Nothing outstanding: the hold still holds the box's slots, so the batch runs under it.
        covered = judge_measurement("testbox", self.dir, "testbox m1", "")
        self.assertEqual(covered, Covered("m1", "the registry has no outstanding measurement m1 on testbox"))

    def test_every_unconfirmed_marker_is_uncovered_with_its_reason(self) -> None:
        self.assertEqual(judge_measurement("testbox", self.dir, "testbox m1", "m1"),
                         Uncovered("no `execution hold --request` has run on testbox"))
        self.touch("measurement.lock")
        self.assertEqual(judge_measurement("testbox", self.dir, "testbox m1", "m1"),
                         Uncovered("no `execution hold --request` is live on testbox"))
        self.hold("measurement.lock", fcntl.LOCK_SH)
        for marker, measuring, reason in (
            ("testbox", "m1", "malformed"),
            ("other m1", "m1", "another box's"),
            ("testbox m1", "m2", "the registry has no outstanding measurement m1 on testbox"),
            ("testbox m1", "m1, m2", "other measurements are outstanding on testbox too: m1, m2"),
        ):
            self.assertEqual(judge_measurement("testbox", self.dir, marker, measuring), Uncovered(reason), marker)


def ended_pid() -> int:
    done = subprocess.run(["sh", "-c", "echo $$"], capture_output=True, text=True, check=True)
    return int(done.stdout)


class HolderRecord(Locks):
    """THE HOLDER RECORD (ludics-lite#668): what a slot's taker writes, and the drain's naming of it."""

    def path(self) -> str:
        return os.path.join(self.dir, "slot.1")

    def locked(self) -> bool:
        descriptor = os.open(self.path(), os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(descriptor)
        return False

    def write(self, text: str) -> None:
        with open(self.path(), "w") as stream:
            stream.write(text)

    def test_a_take_records_its_pid_command_and_deadline_over_an_earlier_record(self) -> None:
        self.write(json.dumps({"pid": 1, "command": ["an", "earlier", "taker's", "much longer", "record"] * 50,
                               "started": 0, "deadline": None}))
        descriptor = os.open(self.path(), os.O_RDWR)
        self.held.append(descriptor)
        before = time.time()
        record_holder(descriptor, ["sleep", "30"], 6000)
        holder = read_holder(self.path())
        assert holder is not None
        self.assertEqual((holder.pid, holder.command, holder.deadline), (os.getpid(), ("sleep", "30"), 6000))
        self.assertGreaterEqual(holder.started, before)
        record_holder(descriptor, ["true"], None)  # shorter than the record it replaces: nothing of that is left
        again = read_holder(self.path())
        self.assertEqual((again.command, again.deadline) if again else None, (("true",), None))

    def test_the_batch_is_recorded_only_where_the_reader_has_room_for_it(self) -> None:
        """ludics#2055: at HOLDER_READ bytes the record has it; one longer, the record is the one from before the field."""
        self.touch("slot.1")
        descriptor = os.open(self.path(), os.O_RDWR)
        self.held.append(descriptor)
        batch = {"request": "r", "command": "x" * 1000}

        def recorded(length: int) -> Holder:
            record_holder(descriptor, ["x" * length], 60, started=1.5, own_checkout="/w", batch=batch)
            holder = read_holder(self.path())
            assert holder is not None
            self.assertEqual((holder.command, holder.deadline, holder.own_checkout), (("x" * length,), 60, "/w"))
            return holder

        self.assertEqual(recorded(1).batch, batch)
        room = slot.HOLDER_READ - os.path.getsize(self.path())
        self.assertEqual((recorded(1 + room).batch, os.path.getsize(self.path())), (batch, slot.HOLDER_READ))
        self.assertIsNone(recorded(2 + room).batch)

    def test_the_reader_takes_the_allowlisted_shape_or_nothing(self) -> None:
        good: dict[str, object] = {"pid": 7, "command": ["x"], "started": 1.5, "deadline": 60, "other": [1]}
        self.write(json.dumps(good))
        self.assertEqual(read_holder(self.path()), Holder(7, ("x",), 1.5, 60))
        self.write(json.dumps(good | {"expires": 12.5}))
        self.assertEqual(read_holder(self.path()), Holder(7, ("x",), 1.5, 60, 12.5))
        bads: list[dict[str, object]] = [
            {"pid": True}, {"pid": 0}, {"pid": "7"}, {"command": []}, {"command": "x"}, {"command": ["x", 1]},
            {"started": "1"}, {"started": False}, {"deadline": 0}, {"deadline": 1.5}, {"deadline": True},
            {"pid": 2**31}, {"expires": "1"}, {"expires": True}, {"started": 10**400}, {"expires": 10**400},
        ]
        for bad in bads:
            self.write(json.dumps(good | bad))
            self.assertIsNone(read_holder(self.path()), bad)
        for text in ("", "not json", "[]", "[" * 60000, '{"pid": 7, "command": ["x"], "started": NaN, "deadline": null}',
                     json.dumps(good | {"pad": "x" * slot.HOLDER_READ})):
            self.write(text)
            self.assertIsNone(read_holder(self.path()), text[:40])
        self.assertIsNone(read_holder(os.path.join(self.dir, "slot.9")))

    def test_the_record_carries_an_own_checkout_or_none(self) -> None:
        """ludics#1745: ``own_checkout`` is absent, null or an absolute path; anything else is no record."""
        good: dict[str, object] = {"pid": 7, "command": ["x"], "started": 1.5, "deadline": None}
        self.write(json.dumps(good))
        self.assertEqual(read_holder(self.path()), Holder(7, ("x",), 1.5, None))
        for value in (None, "/w/t42"):
            self.write(json.dumps(good | {"own_checkout": value}))
            self.assertEqual(read_holder(self.path()), Holder(7, ("x",), 1.5, None, None, value))
        for bad in ("", "w/t42", 7, ["/w"], True):
            self.write(json.dumps(good | {"own_checkout": bad}))
            self.assertIsNone(read_holder(self.path()), bad)
        descriptor = os.open(self.path(), os.O_RDWR)
        self.held.append(descriptor)
        record_holder(descriptor, ["make"], None, own_checkout="/w/t42")
        self.assertEqual(getattr(read_holder(self.path()), "own_checkout", "?"), "/w/t42")
        record_holder(descriptor, ["make"], None)
        self.assertEqual(getattr(read_holder(self.path()), "own_checkout", "?"), None)

    def test_a_batch_records_its_own_checkout_at_the_take_and_at_its_command_start(self) -> None:
        for bound in (1200, None):
            for own in ("/w/t42", ""):
                with self.subTest(bound=bound, own=own):
                    directory = tempfile.mkdtemp(dir=self.dir)  # its own slot: a take's lock outlives the stub
                    path = os.path.join(directory, "slot.1")
                    at_take: list[Holder | None] = []

                    def starting(*args: object, **kwargs: object) -> None:
                        at_take.append(read_holder(path))
                        started(*args, **kwargs)

                    with mock.patch.object(slot, "run_command", side_effect=starting), \
                            contextlib.redirect_stderr(io.StringIO()), self.assertRaises(Started):
                        slot.take_slot("testbox", directory, 1, 0, True, 0, None, ["suite"], bound, own_checkout=own)
                    want = own or None
                    self.assertEqual(getattr(at_take[0], "own_checkout", "?"), want, "written at the take")
                    self.assertEqual(getattr(read_holder(path), "own_checkout", "?"), want, "kept by the command-start rewrite")

    def line(self, holder: Holder | None, now: float = 10_000.0, clock: float = 0.0,
             waited: float | None = None) -> str:
        return holder_line("testbox", "m1", 2, holder, now, clock, waited)

    def test_the_line_names_a_holder_that_may_hold_the_slot_long_as_recorded(self) -> None:
        now = 10_000.0
        unbounded = self.line(Holder(4242, ("sleep", "a b"), now - 125, None), now)
        self.assertEqual(unbounded, "EXECUTION HOLD testbox: measurement m1 waits on slot 2: recorded holder pid 4242,"
                         " slot taken 2m ago, no --deadline recorded; for: sleep 'a b'")
        # The cap left is read on the clock the deadline is enforced on: ``expires`` against
        # time.monotonic(), whatever the wall clock says.
        capped = self.line(Holder(4242, ("tune",), now - 600, 6000, 5400.0), now, 0.0, 310)
        self.assertEqual(capped, "EXECUTION HOLD testbox: measurement m1 still waits for slot 2 after 5m: recorded holder"
                         " pid 4242, slot taken 10m ago, recorded --deadline 6000s, about 1h30m left; for: tune")
        # Before its command starts, all of its deadline is ahead.
        self.assertIn("about 1h40m left;", str(self.line(Holder(4242, ("tune",), now - 600, 6000), now)))
        # A short or spent cap is reported too: the record may be an earlier taker's, so no
        # record of it may silence the line.
        self.assertIn("recorded --deadline 60s, about 30s left;", self.line(Holder(4242, ("x",), now, 60, 30.0), now))
        self.assertIn("recorded --deadline 60s, about 0s left;", self.line(Holder(4242, ("x",), now, 60, -5.0), now))

    def test_the_line_judges_nothing_about_the_pid_and_advises_nothing(self) -> None:
        # An ended pid is said as recorded too: the record is what the line reports.
        line = str(self.line(Holder(ended_pid(), ("x",), 0.0, None), 0.0))
        self.assertIn("recorded holder pid", line)
        self.assertNotIn("stop", line)

    def test_no_record_is_said(self) -> None:
        self.assertIn("measurement m1 waits on slot 2: its holder left no record of its command or --deadline",
                      str(self.line(None)))

    def test_a_recorded_command_is_quoted_on_one_line(self) -> None:
        line = str(self.line(Holder(4242, ("sh", "-c", "a\nb\x1b"), 0.0, None), 0.0))
        self.assertTrue(line.endswith("for: sh -c 'a\\nb\\x1b'"), line)
        self.assertNotIn("\n", line)

    def drain(self, repeat: float, release_after: float | None) -> tuple[str, float]:
        descriptor = os.open(self.path(), os.O_CREAT | os.O_RDWR, 0o644)
        self.held.append(descriptor)
        err = io.StringIO()
        start = time.monotonic()
        if release_after is not None:
            holder = self.held.pop(0)
            threading.Timer(release_after, os.close, [holder]).start()
        with contextlib.redirect_stderr(err):
            drain_slot("testbox", "m1", self.path(), descriptor, 1, repeat)
        return err.getvalue(), time.monotonic() - start

    def test_a_free_slot_is_taken_saying_nothing(self) -> None:
        out, _ = self.drain(0.1, None)
        self.assertEqual(out, "")
        self.assertTrue(self.locked())

    def test_the_drain_keeps_its_line_then_names_the_holder_at_once_and_again(self) -> None:
        self.hold("slot.1")
        record_holder(self.held[0], ["tune", "--cold"], None)
        out, took = self.drain(0.3, 1.2)
        lines = out.splitlines()
        self.assertEqual(lines[0], "EXECUTION HOLD testbox: measurement m1 waits for the batch in slot 1 to end")
        self.assertRegex(lines[1], r"^EXECUTION HOLD testbox: measurement m1 waits on slot 1: recorded holder pid [0-9]+,"
                         r" slot taken 0s ago, no --deadline recorded; for: tune --cold$")
        # Its confirmation, on lines of their own (#712), in a thread of their own, so they may
        # come after a later record line. The record is this test process's own, the drain's pid,
        # which is never an opener: unconfirmed.
        confirmations = [line for line in lines[2:] if ": recorded holder, " in line]
        self.assertTrue(confirmations, out)
        for line in confirmations:
            self.assertRegex(line, r"^EXECUTION HOLD testbox: measurement m1 slot 1: recorded holder, unconfirmed \(pid [0-9]+"
                             r" does not have the slot file open \((proc-fd|lsof)\); no other process seen here has it open\)$")
        records = [line for line in lines[2:] if line not in confirmations]
        self.assertGreaterEqual(len(records), 1, out)
        self.assertTrue(all("still waits for slot 1 after" in line for line in records), out)
        self.assertLess(took, 5)
        self.assertTrue(self.locked())

    def test_the_drain_confirms_a_record_its_holder_wrote_and_not_a_stale_one(self) -> None:
        """Against this box's kernel (#712): the lock table on Linux, lsof on macOS."""
        for recorded, verdict in ((0, "confirmed"), (os.getppid(), "unconfirmed")):
            holder = fake.SlotHolder(self.path(), recorded)
            self.addCleanup(holder.close)
            descriptor = os.open(self.path(), os.O_RDWR)
            self.held.append(descriptor)
            threading.Timer(1.0, holder.close).start()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                drain_slot("testbox", "m1", self.path(), descriptor, 1, 30)
            lines = err.getvalue().splitlines()
            self.assertIn(f"recorded holder pid {recorded or holder.pid},", lines[1])
            [said] = [line for line in lines if ": recorded holder, " in line]
            self.assertRegex(said, f"^EXECUTION HOLD testbox: measurement m1 slot 1: recorded holder, {verdict} \\(")
            self.assertIn(f"pid {holder.pid}", said)
            os.close(self.held.pop())

    def test_a_slow_confirmation_neither_holds_the_take_nor_speaks_after_it(self) -> None:
        self.hold("slot.1")
        record_holder(self.held[0], ["batch"], None)
        release = threading.Event()

        def slow(*args: object) -> str:
            release.wait(10)
            return "EXECUTION HOLD testbox: measurement m1 slot 1: recorded holder, unknown (late)"

        with mock.patch.object(slot, "confirmed_line", side_effect=slow):
            out, took = self.drain(0.2, 0.5)
            release.set()
            time.sleep(0.2)
        self.assertLess(took, 3)
        self.assertIn("waits on slot 1: recorded holder pid", out)
        self.assertNotIn("(late)", out)

    def test_a_holder_its_deadline_ends_soon_is_named_too(self) -> None:
        self.hold("slot.1")
        record_holder(self.held[0], ["quick"], 60)
        out, _ = self.drain(0.2, 0.8)
        self.assertIn("recorded --deadline 60s, about 1m left; for: quick", out)

    def test_nothing_the_naming_raises_stops_the_drain(self) -> None:
        self.hold("slot.1")
        with mock.patch.object(slot, "read_holder", side_effect=OverflowError("int too large")):
            out, took = self.drain(0.2, 0.8)
        self.assertIn("measurement m1 waits on slot 1: its record is unread (OverflowError('int too large'))", out)
        self.assertLess(took, 5)
        self.assertTrue(self.locked())

    def test_a_draining_hold_records_its_slots_unbounded_until_its_command_starts(self) -> None:
        self.hold("slot.2")
        record_holder(self.held[0], ["batch"], None)
        during: list[Holder | None] = []

        def release() -> None:
            during.append(read_holder(self.path()))
            os.close(self.held.pop(0))

        threading.Timer(0.6, release).start()
        lock = os.path.join(self.dir, "measurement.lock")
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(slot, "run_command", side_effect=started), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(Started):
            os.environ.pop("FLEET_MEASUREMENT_HELD", None)
            slot.hold("testbox", None, "why", lock, "testbox m1", 2, ["measure"], 900, 0.2)
        self.assertEqual([(h.command, h.deadline, h.expires) if h else None for h in during], [(("measure",), None, None)])
        after = read_holder(self.path())
        assert after is not None and during[0] is not None
        self.assertEqual((after.command, after.deadline, after.started), (("measure",), 900, during[0].started))
        # Its deadline's end, on the clock the deadline is enforced on, from the command's start.
        self.assertAlmostEqual(after.expires or 0.0, time.monotonic() + 900, delta=5)

    def test_a_batch_records_its_deadline_end_when_its_command_starts(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(slot, "run_command", side_effect=started), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(Started):
            slot.take_slot("testbox", self.dir, 1, 0, True, 0, None, ["suite"], 1200)
        after = read_holder(self.path())
        self.assertEqual((after.command, after.deadline, after.pid) if after else None, (("suite",), 1200, os.getpid()))
        self.assertAlmostEqual(after.expires if after and after.expires else 0.0, time.monotonic() + 1200, delta=5)


class Started(Exception):
    pass


def started(*args: object, **kwargs: object) -> None:
    """``run_command`` stubbed: the command starts (its ``on_start``), and nothing runs."""
    on_start = kwargs.get("on_start")
    if callable(on_start):
        on_start()
    raise Started

class HoldRequestKind(unittest.TestCase):
    def test_correctness_refuses_before_taking_locks_or_starting_a_command(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        records = [{"request_id": "cpu-test", "request": {"kind": "correctness"}}]
        out = io.StringIO()
        with mock.patch.object(slot, "listing", return_value=Done(0, json.dumps(records))), \
                mock.patch.object(slot.os, "makedirs") as mkdir, mock.patch.object(slot, "hold") as hold, \
                contextlib.redirect_stdout(out):
            rc = slot.cmd_hold(cfg, ["--request", "cpu-test", "--", "true"])
        self.assertEqual(rc, 1)
        self.assertIn("cpu-test is a correctness request", out.getvalue())
        self.assertIn("execution slot --cpu --wait 1800 --wait-window -- <command>", out.getvalue())
        mkdir.assert_not_called()
        hold.assert_not_called()

    def test_measurement_unknown_and_bare_holds_keep_their_paths(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        for request, records in (("m", [{"request_id": "m", "request": {"kind": "measurement"}}]), ("unknown", []), ("", [])):
            with self.subTest(request=request), \
                    mock.patch.object(slot, "listing", return_value=Done(0, json.dumps(records))) as listing, \
                    mock.patch.object(slot.os, "makedirs"), mock.patch.object(slot, "box_correctness_slots", return_value=6), \
                    mock.patch.object(slot, "hold") as hold:
                slot.cmd_hold(cfg, [*(["--request", request] if request else []), "--", "true"])
                hold.assert_called_once()
                self.assertEqual(hold.call_args.args[5], 6 if request else 0)
                self.assertEqual(listing.call_count, 1 if request else 0)

    def test_unreadable_registry_warns_and_preserves_measurement_admission(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        for answer, reason in (
            (Done(0, "invalid"), "registry data did not parse"),
            (Done(1, "registry error"), "registry read failed (exit 1)"),
            (Done(UNREACHABLE, ""), "anchor mac-studio unreachable"),
        ):
            out, warning = io.StringIO(), io.StringIO()
            with self.subTest(answer=answer), mock.patch.object(slot, "listing", return_value=answer), \
                    mock.patch.object(slot, "hold") as hold, mock.patch.object(slot.os, "makedirs"), \
                    mock.patch.object(slot, "box_correctness_slots", return_value=6), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(warning):
                slot.cmd_hold(cfg, ["--request", "m", "--", "true"])
                hold.assert_called_once()
                self.assertEqual(hold.call_args.args[5:7], (6, ["true"]))
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(warning.getvalue(), f"EXECUTION HOLD WARNING testbox: registry unread ({reason}); kind of m"
                                 " not checked; proceeding with hold without a release mark; check this box before concluding not-launched\n")


class DirectRelease(unittest.TestCase):
    def test_direct_release_precedes_launch_and_failure_only_warns(self) -> None:
        for kind, verb in (("measurement", slot.cmd_hold), ("correctness", slot.cmd_slot)):
            record = {"request_id": "local", "state": "launching", "request": {"kind": kind, "execution_host": "testbox"}}
            for status in (0, 1, UNREACHABLE, OSError("transport could not start")):
                with self.subTest(kind=kind, status=status), tempfile.TemporaryDirectory() as state:
                    cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {
                        "FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": state,
                        "FLEET_BOX_CORRECTNESS_SLOTS": "testbox=1"}, host="testbox")
                    events = mock.Mock()
                    err = io.StringIO()
                    options = ["--wait-window"] if kind == "correctness" else []
                    with (mock.patch.dict(os.environ), mock.patch.object(slot, "bind_run", return_value=None),
                          mock.patch.object(slot, "read_registry", return_value=[record]), mock.patch.object(slot, "release_waiter"),
                          mock.patch.object(slot, "inhibitor_path"), mock.patch.object(slot, "open_hold") as opened,
                          mock.patch.object(slot, "release_run", create=True, side_effect=[status]) as release,
                          mock.patch.object(slot, "run_command", side_effect=cli.Exit(17)) as run,
                          contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught):
                        os.environ.pop("FLEET_SLOT_HELD", None)
                        os.environ.pop("FLEET_MEASUREMENT_HELD", None)
                        events.attach_mock(release, "release")
                        events.attach_mock(run, "run")
                        verb(cfg, ["--request", "local", *options, "--", "true"])
                    self.assertEqual(caught.exception.rc, 17)
                    self.assertEqual([call[0] for call in events.mock_calls], ["release", "run"])
                    release.assert_called_once_with(cfg, "local", "testbox", slot.WINDOW_OPEN_CHECK)
                    opened.assert_not_called()
                    self.assertEqual("check this box before concluding not-launched" in err.getvalue(), bool(status))

    def test_only_a_matching_dispatch_eligible_for_unreached_recovery_needs_a_mark(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        request = {"kind": "correctness", "execution_host": "testbox"}
        record = {"request_id": "r", "state": "launching", "request": request}
        for over in ({"request_id": "other"}, {"state": "running"}, {"released_at": "then"}, {"window": True},
                     {"request": dict(request, standing=True)}, {"request": dict(request, execution_host="elsewhere")},
                     {"request": dict(request, kind="measurement")}):
            with self.subTest(over=over):
                self.assertIsNone(slot.direct_release(cfg, "testbox", "r", [dict(record, **over)], slot.SLOT_PREFIX))


class ExclusiveHold(unittest.TestCase):
    """THE EXCLUSIVE HOLD (ludics#2337): where a hold would warn and go on, ``--exclusive`` starts nothing."""

    WINDOW = {"request_id": "m", "state": "launching", "window": True,
              "request": {"kind": "measurement", "execution_host": "testbox"}}

    def held(self, answer: Done, *options: str, slots: str = "testbox=2", shut: str = "",
             outer: bool = False, opening: Done = Done(0, ""), command: str = "") -> tuple[int, str, str, bool]:
        """The hold's status, its refusal, its stderr, and whether its command would have started. Each call has a
        slot directory of its own, since this process keeps the locks of a hold that got as far as its command.
        ``shut`` is a lock file it cannot open, ``outer`` a live hold of the request around it, ``opening`` the
        anchor's answer to the hold's opening, ``command`` one for the real ``run_command`` to refuse."""
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        self.box = os.path.join(self.state, "testbox")
        if shut:
            os.makedirs(os.path.join(self.box, shut))  # a directory opens for no writer
        if outer:
            os.makedirs(self.box)
            lock = open(os.path.join(self.box, "measurement.lock"), "w")
            self.addCleanup(lock.close)
            fcntl.flock(lock, fcntl.LOCK_SH)
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": self.state,
                           "FLEET_BOX_CORRECTNESS_SLOTS": slots}, host="testbox")
        out, err = io.StringIO(), io.StringIO()
        running = slot.run_command if command else cli.Exit(0)
        with mock.patch.object(slot, "listing", return_value=answer), mock.patch.object(slot, "inhibitor_path"), \
                mock.patch.object(slot, "open_hold", return_value=opening), \
                mock.patch.object(slot, "run_command", side_effect=running) as run, mock.patch.dict(os.environ), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("FLEET_MEASUREMENT_HELD", None)
            if outer:
                os.environ["FLEET_MEASUREMENT_HELD"] = "testbox m"
            try:
                rc = slot.cmd_hold(cfg, [*options, "--request", "m", "--", command or "true"])
            except cli.Exit as exc:
                rc = exc.rc
                out.write(exc.message)
        return rc, out.getvalue(), err.getvalue(), run.called and not command

    def records(self, *records: dict[str, Any]) -> Done:
        return Done(0, json.dumps(records))

    def test_an_open_window_and_every_lock_start_the_command(self) -> None:
        self.assertEqual(self.held(self.records(self.WINDOW), "--exclusive")[::3], (0, True))

    def test_what_the_registry_does_not_confirm_is_refused_before_anything_is_taken(self) -> None:
        plain = {**self.WINDOW, "window": False}
        elsewhere = {**self.WINDOW, "request": {"kind": "measurement", "execution_host": "other"}}
        for answer, rc, why in (
            (self.records(), 1, "m is no request the registry knows"),
            (self.records({**self.WINDOW, "request_id": "m2"}), 1, "m is no request the registry knows"),
            (self.records(plain), 1, "m has no measurement window open on testbox"),
            (self.records(elsewhere), 1, "m has no measurement window open on testbox"),
            (self.records({**self.WINDOW, "state": "concluded"}), 1, "m has no measurement window open on testbox"),
            (Done(0, "invalid"), 4, "the registry is unread (registry data did not parse)"),
            (Done(1, "registry error"), 4, "the registry is unread (registry read failed (exit 1))"),
            (Done(UNREACHABLE, ""), 4, "the registry is unread (anchor mac-studio unreachable)"),
        ):
            with self.subTest(why=why, answer=answer):
                got, said, _, started = self.held(answer, "--exclusive")
                self.assertEqual((got, started), (rc, False))
                self.assertTrue(said.startswith("EXECUTION HOLD REFUSED testbox: --exclusive, and "), said)
                self.assertIn(why, said)
                self.assertFalse(os.path.exists(self.box), "a refused hold reached the slot directory")
        # Without the option an unknown id is still held for.
        self.assertEqual(self.held(self.records())[::3], (0, True))

    def test_a_lock_it_cannot_take_is_refused(self) -> None:
        for name, what in (("slot.2", "slot 2"), ("measurement.lock", "the measurement's own lock")):
            with self.subTest(name=name):
                rc, _, warned, started = self.held(self.records(self.WINDOW), shut=name)
                self.assertEqual((rc, started), (0, True), "a plain hold still warns and goes on")
                self.assertIn("WARNING", warned)
                rc, said, _, started = self.held(self.records(self.WINDOW), "--exclusive", shut=name)
                self.assertEqual((rc, started), (1, False))
                self.assertIn(f"EXECUTION HOLD REFUSED testbox: --exclusive, and {what} cannot be locked: ", said)
                self.assertIn("`execution conclude m --never-started`", said)

    def test_an_uncounted_box_and_an_enclosing_hold_are_refused(self) -> None:
        rc, said, _, started = self.held(self.records(self.WINDOW), "--exclusive", slots="testbox=x")
        self.assertEqual((rc, started), (1, False))
        self.assertIn("the box's slots cannot be counted: ", said)
        self.assertEqual(self.held(self.records(self.WINDOW), outer=True)[::3], (0, True))
        rc, said, _, started = self.held(self.records(self.WINDOW), "--exclusive", outer=True)
        self.assertEqual((rc, started), (1, False))
        self.assertIn("--exclusive inside a live hold of m", said)

    def test_it_waits_out_a_live_hold_that_went_on_without_a_slot_and_lets_none_in_after(self) -> None:
        box = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, box, True)
        path = os.path.join(box, "measurement.lock")
        degraded = open(path, "w")
        self.addCleanup(degraded.close)
        fcntl.flock(degraded, fcntl.LOCK_SH)  # and no slot: it warned of each, and its command runs
        flock, nested = fcntl.flock, False

        def locking(descriptor: Any, mode: int) -> None:
            if mode == fcntl.LOCK_EX:  # the wait itself: the other hold ends while it blocks
                degraded.close()
            flock(descriptor, mode)

        def running(*_args: object, **_kwargs: object) -> None:
            nonlocal nested
            if nested:
                raise cli.Exit(7)
            self.assertTrue(degraded.closed, "the command started beside the other hold")
            with open(path) as late, self.assertRaises(BlockingIOError):
                flock(late, fcntl.LOCK_SH | fcntl.LOCK_NB)
            nested = True  # a hold nested in this one, with its marker, is let in
            slot.hold("testbox", None, "w", path, "testbox m", 1, ["true"], None)

        with mock.patch.object(slot, "errline"), mock.patch.dict(os.environ), mock.patch.object(fcntl, "flock", locking), \
                mock.patch.object(slot, "run_command", side_effect=running), self.assertRaises(cli.Exit) as raised:
            os.environ.pop("FLEET_MEASUREMENT_HELD", None)
            slot.hold("testbox", None, "w", path, "testbox m", 1, ["true"], None, exclusive=True)
        self.assertEqual(raised.exception.rc, 7)

    def test_a_refusal_leaves_the_record_directory_free_for_the_next_hold(self) -> None:
        record = os.path.join(tempfile.mkdtemp(), "r")
        self.addCleanup(shutil.rmtree, os.path.dirname(record), True)
        window, options = self.records(self.WINDOW), ("--exclusive", "--record", record)

        def refused(want: int, **kwargs: Any) -> None:
            rc, said, _, started = self.held(window, *options, **kwargs)
            self.assertEqual((rc, started, os.listdir(record)), (want, False, []), said)

        for shut, outer in (("slot.2", False), ("measurement.lock", False), ("", True)):
            with self.subTest(shut=shut, outer=outer):
                refused(1, shut=shut, outer=outer)
        with self.subTest("the drain directory is unread"), mock.patch.object(slot.os, "listdir", side_effect=[[], OSError(13, "denied")]):
            rc, said, _, started = self.held(window, *options)
            self.assertEqual((rc, started), (1, False))
            self.assertIn("cannot list drain directory", said)
        self.assertEqual(os.listdir(record), [])
        with self.subTest("the window ended, or the anchor went, during the drain"):
            refused(1, opening=Done(1, "refused"))
        with self.subTest("the command cannot be run"):
            refused(127, command="/no/such/updater")
        self.assertEqual(self.held(window, *options)[::3], (0, True))

    def test_it_goes_with_a_request_and_no_worktree(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        for args in (["--exclusive"], ["--exclusive", "--request", "m", "--worktree", "/w", "--rev", "main"]):
            with self.subTest(args=args), self.assertRaises(cli.Exit) as raised:
                slot.cmd_hold(cfg, [*args, "--", "true"])
            self.assertEqual(raised.exception.rc, 2)
            self.assertIn("--exclusive goes with --request, and not with --worktree", raised.exception.message)



class SlotArguments(unittest.TestCase):
    def refused(self, args: list[str]) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught:
            parse_slot(args)
        self.assertEqual(caught.exception.rc, 2)
        return caught.exception.message

    def test_usage(self) -> None:
        parsed = parse_slot(["--wait", "0", "--cpu", "--cpu", "--", "echo", "--wait"])
        self.assertEqual((parsed.wait, parsed.kind, parsed.command), (0, "--cpu", ["echo", "--wait"]))
        self.assertEqual(parse_slot(["--probe"]).probe, True)
        self.assertIn("--cpu and --gpu are exclusive", self.refused(["--gpu", "--cpu", "--", "true"]))
        self.assertIn("whole number of seconds", self.refused(["--wait", "soon", "--", "true"]))
        self.assertIn("--probe takes no --bg", self.refused(["--probe", "--bg", "/x"]))
        self.assertIn("a command to hold the slot around is required", self.refused(["--"]))
        self.assertIn("execution slot [--bg <parent>]", self.refused(["--box", "other", "--", "true"]))

    def test_deadline(self) -> None:
        self.assertEqual(parse_slot(["--deadline", "5", "--", "true"]).deadline, 5)
        self.assertIsNone(parse_slot(["--", "true"]).deadline)
        for value in ("0", "00", "-1", "5s", ""):
            self.assertIn("--deadline takes a positive whole number of seconds",
                          self.refused(["--deadline", value, "--", "true"]), value)
        self.assertIn("--deadline takes a positive whole number of seconds", self.refused(["--deadline"]))
        self.assertIn("--probe takes no --deadline", self.refused(["--probe", "--deadline", "5"]))

    def test_wait_window(self) -> None:
        self.assertIsNone(parse_slot(["--", "true"]).window_wait)
        # Bare: the window's own deadline (ludics-lite#737); explicit: exactly that, the last one winning.
        self.assertEqual(parse_slot(["--wait-window", "--", "true"]).window_wait, slot.BY_DEADLINE)
        self.assertEqual(parse_slot(["--wait-window", "--wait-window=3600", "--", "true"]).window_wait, 3600)
        self.assertEqual(parse_slot(["--wait-window=0", "--wait-window", "--", "true"]).window_wait, slot.BY_DEADLINE)
        parsed = parse_slot(["--wait-window=90", "--wait", "5", "--", "true"])
        self.assertEqual((parsed.window_wait, parsed.wait), (90, 5))
        # The bound only after `=`: a bare flag never takes the next word for one.
        self.assertIn("execution slot [--bg <parent>]", self.refused(["--wait-window", "90", "--", "true"]))
        for bad in ("--wait-window=", "--wait-window=soon", "--wait-window=-1"):
            self.assertIn("--wait-window takes a whole number of seconds", self.refused([bad, "--", "true"]), bad)


def measurement(identity: str, box: str = "testbox", state: str = "launching", window: bool = True,
                due_in: float | None = None) -> dict[str, Any]:
    """A measurement record; ``due_in``: its window's deadline, that many seconds from now (#737)."""
    record: dict[str, Any] = {
        "request_id": identity, "coordinator": "coord", "state": state, "created_at": "2026-10-12T00:00:00+00:00",
        "request": {"execution_host": box, "kind": "measurement", "wave": "wv", "worker": "w", "issue": "o/r#1"},
    }
    if window:
        record["window"] = True
    if due_in is not None:
        # As a listing gives it: the time left by the anchor's clock beside the recorded deadline.
        record["deadline"] = 1
        record["deadline_at"] = (datetime.now(timezone.utc) + timedelta(seconds=due_in)).isoformat()
        record["deadline_left"] = max(0, int(due_in))
    return record


class Waiting(unittest.TestCase):
    """THE WAITING RECORD (ludics-lite#719): a ``waiting.<pid>`` file, flocked while the batch waits,
    removed and released before it runs or is refused."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="ludics-waiting-test.")
        self.addCleanup(shutil.rmtree, self.dir)

    def held(self, name: str) -> bool:
        descriptor = os.open(os.path.join(self.dir, name), os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        finally:
            os.close(descriptor)
        return False

    def test_the_record_is_locked_while_it_waits_says_its_phase_and_is_gone_when_done(self) -> None:
        waiting = slot.WaitingRecord(self.dir, ["make", "test"], "window", "cpu")
        name = f"waiting.{os.getpid()}"
        self.assertEqual(os.listdir(self.dir), [name], "no temporary file is left beside it")
        self.assertTrue(self.held(name))
        with open(os.path.join(self.dir, name)) as f:
            data = json.load(f)
        self.assertEqual((data["pid"], data["command"], data["phase"], data["kind"]), (os.getpid(), "make test", "window", "cpu"))
        waiting.phase("slot")
        with open(os.path.join(self.dir, name)) as f:
            self.assertEqual(json.load(f)["phase"], "slot")
        waiting.done()
        waiting.done()
        self.assertEqual(os.listdir(self.dir), [])

    def test_argv_keeps_the_words_the_command_text_joins_and_cuts(self) -> None:
        """#982: a merge build's PR is its last word, past the text's cut on any long command."""
        words = ["sh", "-c", "a b", "merge-build", "x" * 400, "owner/repo#7"]
        waiting = slot.WaitingRecord(self.dir, words, "slot", "cpu")
        self.addCleanup(waiting.done)
        (found,) = holders.waiting_records(self.dir)
        self.assertEqual((found.phase, found.command), ("slot", tuple(words)))
        with open(os.path.join(self.dir, f"waiting.{os.getpid()}")) as f:
            self.assertNotIn("owner/repo#7", json.load(f)["command"])
        waiting.phase("window")
        self.assertEqual([w.phase for w in holders.waiting_records(self.dir)], ["window"])

    def test_a_record_its_owner_left_unlocked_is_removed_by_the_next_waiter_and_a_locked_one_is_kept(self) -> None:
        for name in ("waiting.1", "waiting.2"):
            with open(os.path.join(self.dir, name), "w") as f:
                f.write("{}")
        keeper = os.open(os.path.join(self.dir, "waiting.2"), os.O_RDONLY)
        self.addCleanup(os.close, keeper)
        fcntl.flock(keeper, fcntl.LOCK_EX)
        young = os.path.join(self.dir, ".waiting-young")
        open(young, "w").close()
        old = os.path.join(self.dir, ".waiting-old")
        open(old, "w").close()
        os.utime(old, (time.time() - 120, time.time() - 120))
        waiting = slot.WaitingRecord(self.dir, ["x"], "slot", "gpu")
        self.addCleanup(waiting.done)
        self.assertEqual(sorted(os.listdir(self.dir)), sorted([".waiting-young", "waiting.2", f"waiting.{os.getpid()}"]))

    def test_a_directory_it_cannot_write_says_so_and_waits_without_a_record(self) -> None:
        open(os.path.join(self.dir, "file"), "w").close()   # a file where its directory would go
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            waiting = slot.WaitingRecord(os.path.join(self.dir, "file", "sub"), ["x"], "slot", "gpu")
        self.assertIn("no waiting record in", err.getvalue())
        self.assertIsNone(waiting.descriptor)
        waiting.phase("slot")
        waiting.done()

    def test_an_argument_that_is_not_utf8_is_recorded_escaped(self) -> None:
        # Round 2 of #736: undecodable bytes reach Python as lone surrogates.
        argument = b"caf\xe9".decode("utf-8", "surrogateescape")
        waiting = slot.WaitingRecord(self.dir, ["echo", argument], "slot", "gpu")
        self.addCleanup(waiting.done)
        with open(os.path.join(self.dir, f"waiting.{os.getpid()}"), encoding="ascii") as f:
            self.assertEqual(json.load(f)["command"], f"echo {argument}")

    def test_the_batch_never_costs_a_waiter_its_place(self) -> None:
        """ludics#2055: a record THE QUEUE's reader took without the field is still taken with it, whichever write is too long."""
        path = os.path.join(self.dir, f"waiting.{os.getpid()}")

        sizes: list[int] = []

        def waits(length: int) -> tuple[bool, bool]:
            logged = batchlog.BatchLine(self.dir, "b", ["y" * 1000], "cpu", "", "")
            waiting = slot.WaitingRecord(self.dir, ["x" * length], "slot", "cpu", logged=logged)
            try:
                said: list[bool] = []
                for _ in range(2):
                    record = slotrecord.read_object(path)
                    assert record is not None
                    said.append("batch" in record)
                    waiting.queue([2, 1])
                record = slotrecord.read_object(path)
                assert record is not None
                self.assertEqual((record["order"], record["argv"]), ([2, 1], ["x" * length]))
                sizes.append(os.path.getsize(path))
                return said[0], said[1]
            finally:
                waiting.done()

        self.assertEqual(waits(1000), (True, True))
        room = slot.HOLDER_READ - sizes[0]
        self.assertEqual(waits(1000 + room - 40), (True, True))
        self.assertEqual(waits(1000 + room + 40), (True, False), "its first write still had room")
        self.assertEqual(waits(1000 + room + 600), (False, False))

    def test_the_heartbeat_is_released_once_the_slot_is_held_or_the_wait_refused(self) -> None:
        released: list[str] = []
        with mock.patch.object(slot, "run_command", mock.Mock(side_effect=cli.Exit(0))), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit):
            slot.take_slot("testbox", self.dir, 1, 0, False, 0, None, ["make"], None, release=lambda: released.append("held"))
        # The slot just taken stays locked on a descriptor this test cannot reach: a box of its own.
        busy = os.path.join(self.dir, "busy")
        os.mkdir(busy)
        blocker = os.open(os.path.join(busy, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, blocker)
        fcntl.flock(blocker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(cli.Exit):
            slot.take_slot("testbox", busy, 1, 0, False, 0, None, ["make"], None, release=lambda: released.append("refused"))
        self.assertEqual(released, ["held", "refused"])

    def test_the_release_after_a_slot_is_taken_does_not_wait_and_holds_nothing_inherited(self) -> None:
        # Rounds 3 and 4 of #736: an anchor that stopped answering keeps nothing waiting, a held slot
        # nor a refusal past its bound.
        marker = os.path.join(self.dir, "released")

        def slow_listing(_cfg: object, waiter: Any = None) -> None:
            time.sleep(2)
            with open(marker + ".tmp", "w") as f:
                json.dump(waiter, f)
            os.replace(marker + ".tmp", marker)   # whole, so the poll below never reads it half-written

        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        read, write = os.pipe()
        os.set_inheritable(write, True)
        started = time.monotonic()
        with mock.patch.object(slot, "listing", slow_listing):
            slot.release_waiter(cfg, {"id": "testbox-1", "box": "testbox", "command": "x", "ttl": 30})
        self.assertLess(time.monotonic() - started, 1.5, "it does not wait for the anchor")
        os.close(write)
        reader = threading.Thread(target=os.read, args=(read, 1))
        reader.start()
        reader.join(1.5)
        self.assertFalse(reader.is_alive(), "the release holds no inherited descriptor (EOF at once)")
        os.close(read)
        deadline = time.monotonic() + 10
        while not os.path.exists(marker) and time.monotonic() < deadline:
            time.sleep(0.1)
        with open(marker) as f:
            self.assertEqual(json.load(f), {"id": "testbox-1", "done": True})
        slot.release_waiter(cfg, None)

    def test_a_batch_queued_for_a_slot_is_recorded_and_runs_without_its_record(self) -> None:
        # A held slot 1 makes the batch wait; freed, the batch takes it, and its command sees no record.
        blocker = os.open(os.path.join(self.dir, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(blocker, fcntl.LOCK_EX)
        record_holder(blocker, ["busy job"], None)
        seen: list[list[str]] = []

        def release() -> None:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not any(n.startswith("waiting.") for n in os.listdir(self.dir)):
                time.sleep(0.05)
            seen.append(sorted(os.listdir(self.dir)))
            os.close(blocker)

        def run(*_: object, **__: object) -> None:
            seen.append(sorted(os.listdir(self.dir)))
            raise cli.Exit(0)

        thread = threading.Thread(target=release)
        thread.start()
        with mock.patch.object(slot, "run_command", run), contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(cli.Exit):
                slot.take_slot("testbox", self.dir, 1, 0, False, 30, None, ["make"], None)
        thread.join()
        lines = err.getvalue()
        self.assertEqual(lines.count("waiting up to 30s for an execution slot"), 1)
        self.assertIn(f"recorded holder pid {os.getpid()}, command 'busy job'", lines)
        self.assertLess(lines.index("waiting up to"), lines.index("slot 1 of 1 held for: make"))
        self.assertIn(f"waiting.{os.getpid()}", seen[0], "recorded while it waited")
        self.assertEqual(seen[1], ["slot.1"], "and gone once it held the slot")

    def test_wait_summary_never_names_a_free_or_dead_record(self) -> None:
        path = os.path.join(self.dir, "slot.1")
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        record_holder(descriptor, ["old holder"], None)
        with mock.patch.object(slot.os, "kill", side_effect=ProcessLookupError):
            self.assertNotIn("old holder", slot.waiting_holders(self.dir, range(1, 2)))
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        self.assertNotIn("old holder", slot.waiting_holders(self.dir, range(1, 2)))

    def test_stderr_is_line_buffered(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", line_buffering=False)
        with mock.patch.object(cli.sys, "stderr", stream):
            cli.setup_streams()
        self.assertTrue(stream.line_buffering)


def plant_waiter(test: unittest.TestCase, directory: str, pid: int, order: list[Any], queued: float,
                 polled: float | None = None, phase: str = "slot") -> None:
    """Another batch's waiting record (THE QUEUE), flocked here as its own process would hold it."""
    descriptor = os.open(os.path.join(directory, f"waiting.{pid}"), os.O_CREAT | os.O_RDWR, 0o644)
    test.addCleanup(os.close, descriptor)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    os.write(descriptor, json.dumps({"pid": pid, "phase": phase, "argv": ["other"], "queued": queued,
                                     "order": order, "polled": time.monotonic() if polled is None else polled}).encode())


class Queue(unittest.TestCase):
    """THE QUEUE and THE REFUSAL'S HOLDERS (ludics#1620), on real flocks."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="ludics-queue-test.")
        self.addCleanup(shutil.rmtree, self.dir)

    def waiter(self, pid: int, order: list[Any], queued: float, polled: float | None = None, phase: str = "slot") -> None:
        plant_waiter(self, self.dir, pid, order, queued, polled, phase)

    def hold(self, index: int, command: list[str], deadline: int | None) -> None:
        descriptor = os.open(os.path.join(self.dir, f"slot.{index}"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        record_holder(descriptor, command, deadline, None, time.time() - 6000)

    def take(self, cap: int, wait: int = 0) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(slot, "run_command", mock.Mock(side_effect=cli.Exit(0))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught:
            slot.take_slot("testbox", self.dir, cap, 0, True, wait, None, ["make"], None)
        return caught.exception.rc, out.getvalue(), err.getvalue()

    def test_a_timeout_names_the_measurements_outstanding_at_the_read_after_it_and_nothing_else(self) -> None:
        # THE HOLDER'S FACTS at a slot wait's timeout (ludics#1698; the review checkpoint's
        # boundary): what the registry read made after the wait found, worded as exactly that.
        self.hold(1, ["make", "other-batch"], None)
        window = owed("m-1", worker="t9", wave="ow", due_in=300)
        for read, said in (([window], "; outstanding on testbox at the registry read after the wait: measurement window"
                                      " m-1 of wave ow,"
                                      " task t9, due by "),
                           ([measurement("elsewhere", box="otherbox")], "")):
            with self.subTest(said=said):
                out, asked = io.StringIO(), list[int]()

                def measuring(read: list[dict[str, Any]] = read) -> str:
                    asked.append(1)
                    return slot.outstanding_at_timeout(read, "testbox")

                with mock.patch.object(slot, "run_command", mock.Mock(side_effect=cli.Exit(0))), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                        self.assertRaises(cli.Exit) as caught:
                    slot.take_slot("testbox", self.dir, 1, 0, True, 0, None, ["make"], None, measuring=measuring)
                self.assertEqual((caught.exception.rc, len(asked)), (1, 1))
                line = out.getvalue()
                self.assertRegex(line, r"\AEXECUTION SLOT REFUSED testbox: all 1 run-time correctness slots busy after 0s;"
                                       r" holders: slot 1: recorded holder pid \d+ [^\n]*, for: make other-batch")
                if said:
                    self.assertIn("for: make other-batch" + said, line)
                    self.assertRegex(line, r"\(in 5 min\)\n\Z")
                else:
                    self.assertTrue(line.endswith("for: make other-batch\n"), line)
                    self.assertNotIn("measurement", line)

    def test_a_free_slot_goes_to_the_waiter_ahead_not_to_a_newcomer(self) -> None:
        self.waiter(999999, [1], time.monotonic() - 60)
        rc, out, _ = self.take(1)
        self.assertEqual(rc, 1)
        self.assertIn("all 1 run-time correctness slots busy after 0s", out)
        self.assertIn("1 waiting batch(es) ahead of this one in the slot queue", out)

    def test_only_the_slots_the_waiter_ahead_takes_are_held_back(self) -> None:
        self.waiter(999999, [1], time.monotonic() - 60)
        rc, _, err = self.take(2)
        self.assertEqual(rc, 0)
        self.assertIn("slot 2 of 2 held for: make", err)

    def test_a_stale_window_phase_or_malformed_waiter_holds_no_place(self) -> None:
        for name in ("stale", "window"):
            with self.subTest(name):
                self.setUp()
                if name == "stale":
                    self.waiter(999999, [1], time.monotonic() - 60, polled=time.monotonic() - 600)
                else:
                    self.waiter(999999, [1], time.monotonic() - 60, phase="window")
                rc, _, err = self.take(1)
                self.assertEqual(rc, 0)
                self.assertIn("slot 1 of 1 held for: make", err)
        self.setUp()
        self.waiter(999999, ["1"], time.monotonic() - 60)
        self.assertEqual(slot.queued_ahead(self.dir, None), [])

    def test_a_waiter_that_joined_later_is_behind(self) -> None:
        now = time.monotonic()
        self.waiter(999998, [1, 2], now + 5)
        self.waiter(999999, [3], now - 5)
        self.assertEqual([w[1:] for w in slot.queued_ahead(self.dir, (now, os.getpid()))], [(999999, [3])])
        self.assertEqual([w[1:] for w in slot.queued_ahead(self.dir, None)], [(999999, [3]), (999998, [1, 2])])

    def test_one_free_slot_is_held_back_per_waiter_ahead_not_every_slot_it_could_take(self) -> None:
        # Two slots free, one waiter ahead that could take either: the newcomer takes the other.
        self.waiter(999999, [1, 2], time.monotonic() - 60)
        rc, _, err = self.take(2)
        self.assertEqual(rc, 0)
        self.assertIn("slot 2 of 2 held for: make", err)

    def test_the_record_keeps_its_place_across_passes(self) -> None:
        waiting = slot.WaitingRecord(self.dir, ["make"], "window", "cpu")
        self.addCleanup(waiting.done)
        waiting.phase("slot")
        first = waiting.queue([4, 3])
        assert first is not None
        time.sleep(0.01)
        self.assertEqual(waiting.queue([4, 3]), first)
        with open(os.path.join(self.dir, f"waiting.{os.getpid()}")) as f:
            record = json.loads(f.read())
        self.assertEqual((record["phase"], record["order"], record["queued"]), ("slot", [4, 3], first[0]))
        self.assertGreater(record["polled"], record["queued"])
        waiting.phase("window")  # a shorter text over a longer one still parses
        with open(os.path.join(self.dir, f"waiting.{os.getpid()}")) as f:
            self.assertEqual(json.loads(f.read())["phase"], "window")

    def test_a_refusal_names_each_holders_age_and_whether_it_runs(self) -> None:
        self.hold(1, ["leg", "run"], 86400)
        with mock.patch.object(slot.os, "kill", side_effect=ProcessLookupError):
            _, out, _ = self.take(1)
        self.assertIn(f"busy after 0s; holders: slot 1: recorded holder pid {os.getpid()} (gone: a stale record, or a tree that kept"
                      " the lock), taken 1h40m ago, recorded --deadline 86400s, about 24h00m left, for: leg run", out)
        _, out, _ = self.take(1)
        self.assertIn(f"slot 1: recorded holder pid {os.getpid()} (alive), taken 1h40m ago", out)


class WindowWait(unittest.TestCase):
    """``--wait-window`` (ludics-lite#557), the registry re-reads stubbed in order."""

    def wait(self, first: list[dict[str, Any]], reads: list[Any], bound: slot.WindowBound = 30) -> tuple[object, str, str]:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.01"}, host="testbox")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(slot, "read_registry", side_effect=reads), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = await_measurements(cfg, "testbox", first, bound, ["echo", "x"])
        return result, out.getvalue(), err.getvalue()

    def test_a_window_that_opens_then_closes_lets_the_batch_take_a_slot(self) -> None:
        concluded = [measurement("win", state="concluded")]
        result, out, err = self.wait([measurement("win")], [[measurement("win")], concluded])
        self.assertEqual((result, out), (concluded, ""))
        self.assertEqual(err.count("measurement window win holds testbox (coordinator coord; w for o/r#1;"), 1)
        self.assertIn("waiting up to 30s (--wait-window) for it to conclude, then for a slot, for: echo x", err)
        self.assertIn("no measurement holds testbox after", err)

    def test_a_progress_line_names_the_deadline_a_hold_opening_moved(self) -> None:
        # THE HOLDER'S FACTS (ludics#1698; the review checkpoint): the wait's lines keep main's wording,
        # and the facts follow each on a line of their own; after the hold opened, the new deadline.
        provisional = {**measurement("win", due_in=7200), "hold_opened_at": None}
        opened = {**measurement("win", due_in=600), "hold_opened_at": "2026-12-10T16:00:00+00:00"}
        concluded = [measurement("win", state="concluded")]
        with mock.patch.object(slot, "WINDOW_PROGRESS", 0.02):
            result, _, err = self.wait([provisional], [[provisional], [opened], [opened], [opened], [opened]] + [concluded],
                                       bound=600)
        self.assertEqual(result, concluded)
        self.assertRegex(err, r"reserved 2026-10-12T00:00:00\+00:00; due to conclude by \S+\)\n"
                              r"EXECUTION SLOT testbox: window facts: measurement window win of wave wv, task w, due by \S+"
                              r" \(in 120 min\); its hold has not opened yet, and its budget starts when it does\n"
                              r"EXECUTION SLOT testbox: waiting up to 600s \(--wait-window\) for it to conclude, then for a"
                              r" slot, for: echo x\n")
        self.assertRegex(err, r"still waiting for measurement win \(\d+s of 600s, --wait-window\)\n"
                              r"EXECUTION SLOT testbox: window facts: measurement window win of wave wv, task w, due by \S+"
                              r" \(in 10 min\)\n")

    def ended(self, first: list[dict[str, Any]], reads: list[Any], bound: slot.WindowBound = 30
              ) -> tuple[object, str, str]:
        """A caller's ``holders`` (ludics#710) that ends the wait on any read naming ``gone``."""
        def holders(read: list[dict[str, Any]]) -> list[dict[str, Any]] | slot.Ended:
            if any(r.get("request_id") == "gone" for r in read):
                return slot.Ended(read)
            return slot.measurement_records(read, "testbox")

        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.01"}, host="testbox")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(slot, "read_registry", side_effect=reads), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = await_measurements(cfg, "testbox", first, bound, ["echo", "x"], holders=holders)
        return result, out.getvalue(), err.getvalue()

    def test_a_read_its_holders_end_the_wait_on_is_handed_back_without_the_proceed_line(self) -> None:
        # ludics#710: the window still holds the box, so nothing may say the box is free.
        ended = [measurement("win"), measurement("gone", box="other")]
        result, out, err = self.ended([measurement("win")], [[measurement("win")], ended])
        self.assertEqual((result, out), (ended, ""))
        self.assertIn("measurement window win holds testbox", err)
        self.assertNotIn("no measurement holds", err)

    def test_a_first_read_that_ends_the_wait_says_nothing(self) -> None:
        for bound in (30, slot.BY_DEADLINE):
            with self.subTest(bound=bound):
                first = [measurement("win"), measurement("gone", box="other")]
                self.assertEqual(self.ended(first, [], bound), (first, "", ""))

    def test_a_measurement_without_an_issue_is_named_by_its_purpose(self) -> None:
        # ludics-lite#664: `issue` is optional; a post-wave task's record names none.
        record = measurement("win")
        del record["request"]["issue"]
        record["request"]["purpose"] = "post-1-task-2 timing"
        _, _, err = self.wait([record], [[record], [measurement("win", state="concluded")]])
        self.assertIn("(coordinator coord; w for post-1-task-2 timing;", err)

    def test_a_window_on_another_box_does_not_block(self) -> None:
        records = [measurement("elsewhere", box="other")]
        result, out, err = self.wait(records, [])
        self.assertEqual((result, out, err), (records, "", ""))

    def test_the_next_window_of_a_batch_is_named_too(self) -> None:
        result, _, err = self.wait([measurement("a")], [[measurement("b")], []])
        self.assertEqual(result, [])
        self.assertIn("measurement window a holds", err)
        self.assertIn("measurement window b holds", err)

    def test_a_window_still_open_at_the_bound_is_refused(self) -> None:
        with mock.patch.object(slot, "WINDOW_PROGRESS", 0):
            result, out, err = self.wait([measurement("win", window=False)], [], bound=0)
        self.assertEqual(result, 1)
        self.assertEqual(out, "EXECUTION SLOT REFUSED testbox: measurement win still holds testbox after 0s"
                         " (--wait-window); no slot taken; measurement win of wave wv, task w, with no deadline recorded\n")
        self.assertIn("measurement win holds testbox", err)

    def test_no_read_is_made_past_the_bound(self) -> None:
        # A read past the bound could admit the batch after it: the one stubbed read must stay unused.
        result, out, _ = self.wait([measurement("win")], [[]], bound=0)
        self.assertEqual((result, out), (1, "EXECUTION SLOT REFUSED testbox: measurement win still holds testbox"
                                            " after 0s (--wait-window); no slot taken; measurement window win of wave wv,"
                                            " task w, with no deadline recorded\n"))
        reads = mock.Mock(return_value=[measurement("win")])
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.3"}, host="testbox")
        with mock.patch.object(slot, "read_registry", reads), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(await_measurements(cfg, "testbox", [measurement("win")], 1, ["echo"]), 1)
        self.assertLessEqual(reads.call_count, 4)  # reads at 0 (the first heartbeat), 0.3, 0.6 and 0.9 s, none at 1.0

    def test_a_read_that_returns_past_the_bound_does_not_admit_the_batch(self) -> None:
        # A slow transport: the read starts inside the bound and answers "closed" after it.
        def slow(*_: object, **__: object) -> list[dict[str, Any]]:
            time.sleep(1.2)
            return []

        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.1"}, host="testbox")
        out = io.StringIO()
        with mock.patch.object(slot, "read_registry", side_effect=slow), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(await_measurements(cfg, "testbox", [measurement("win")], 1, ["echo"]), 1)
        self.assertEqual(out.getvalue(), "EXECUTION SLOT REFUSED testbox: wait cutoff elapsed after 1s"
                                        " (--wait-window); no slot taken\n")

    def test_every_read_in_the_wait_is_a_heartbeat_and_the_first_is_at_once(self) -> None:
        # THE WAITERS (ludics-lite#719): the anchor hears of this waiter from the wait's start.
        reads = mock.Mock(side_effect=[[measurement("win")], []])
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "20"}, host="testbox")
        started = time.monotonic()
        with mock.patch.object(slot, "read_registry", reads), mock.patch.object(slot.time, "sleep"), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(await_measurements(cfg, "testbox", [measurement("win")], 600, ["make", "test"]), [])
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(reads.call_count, 2)
        for call in reads.call_args_list:
            waiter = call.args[3]
            self.assertEqual((waiter["box"], waiter["command"], waiter["ttl"]), ("testbox", "make test", 60))
            self.assertRegex(waiter["id"], rf"\Atestbox-{os.getpid()}\Z")
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.01"}, host="testbox")
        reads = mock.Mock(return_value=[])
        with mock.patch.object(slot, "read_registry", reads), contextlib.redirect_stderr(io.StringIO()):
            await_measurements(cfg, "testbox", [measurement("win")], 600, ["x"])
        self.assertEqual(reads.call_args.args[3]["ttl"], 30, "a short poll still gets 30 s")

    def test_a_wait_whose_caller_registered_it_reads_first_after_a_poll(self) -> None:
        # Round 1 of #736: the caller's read that found the box held already carried the heartbeat.
        reads = mock.Mock(return_value=[])
        sleeps = mock.Mock()
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "20"}, host="testbox")
        with mock.patch.object(slot, "read_registry", reads), mock.patch.object(slot.time, "sleep", sleeps), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(await_measurements(cfg, "testbox", [measurement("win")], 600, ["x"], registered=True), [])
        self.assertEqual((sleeps.call_count, reads.call_count), (1, 1))

    def test_the_read_that_may_find_a_window_registers_the_waiter(self) -> None:
        # cmd_slot with --wait-window: its first read is the heartbeat; without it, a plain list.
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox",
                           "FLEET_SLOT_STATE": tempfile.mkdtemp(prefix="ludics-slot-state.")}, host="testbox")
        self.addCleanup(shutil.rmtree, cfg.env["FLEET_SLOT_STATE"])
        for flags, carried in ((["--wait-window=60"], True), ([], False)):
            reads = mock.Mock(return_value=slot.Unread(1, ("refused",), "registry read failed (exit 1)"))
            with mock.patch.object(slot, "read_registry", reads), mock.patch.object(slot, "registry_source"), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(slot.cmd_slot(cfg, [*flags, "--", "make"]), 1)
            waiter = reads.call_args.kwargs.get("waiter")
            self.assertEqual(waiter is not None, carried, flags)
            if waiter is not None:
                self.assertEqual((waiter["box"], waiter["command"]), ("testbox", "make"))
        # A wait refused at its bound releases the heartbeat it registered.
        listings: list[Any] = []

        def release(_cfg: object, waiter: Any = None) -> None:
            listings.append(waiter)

        held = [{"request_id": "win", "state": "launching", "window": True,
                 "request": {"execution_host": "testbox", "kind": "measurement"}}]
        with mock.patch.object(slot, "read_registry", mock.Mock(return_value=held)), \
                mock.patch.object(slot, "registry_source"), \
                mock.patch.object(slot, "release_waiter", side_effect=release), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(slot.cmd_slot(cfg, ["--wait-window=0", "--", "make"]), 1)
        self.assertEqual(len(listings), 1)
        self.assertEqual((listings[0]["box"], listings[0]["command"]), ("testbox", "make"))
        self.assertRegex(listings[0]["id"], rf"\Atestbox-{os.getpid()}\Z")

    def test_a_late_read_that_answers_clears_an_earlier_failed_one(self) -> None:
        unread = Unread(4, ("EXECUTION SLOT UNREACHABLE anchor: registry unread, no slot taken",),
                        "anchor unreachable")
        answers: list[Any] = [unread]

        def reads(*_: object, **__: object) -> Any:
            if answers:
                return answers.pop()
            time.sleep(1.2)  # answers, but past the bound
            return []

        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.1"}, host="testbox")
        out = io.StringIO()
        with mock.patch.object(slot, "read_registry", side_effect=reads), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(await_measurements(cfg, "testbox", [measurement("win")], 1, ["echo"]), 1)
        self.assertEqual(out.getvalue(), "EXECUTION SLOT REFUSED testbox: wait cutoff elapsed after 1s"
                                         " (--wait-window); no slot taken\n")

    def test_a_late_read_that_fails_is_the_refusal(self) -> None:
        unread = Unread(4, ("EXECUTION SLOT UNREACHABLE anchor: registry unread, no slot taken",),
                        "anchor unreachable")

        def reads(*_: object, **__: object) -> Any:
            time.sleep(1.2)  # fails, past the bound
            return unread

        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.1"}, host="testbox")
        out = io.StringIO()
        with mock.patch.object(slot, "read_registry", side_effect=reads), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(await_measurements(cfg, "testbox", [measurement("win")], 1, ["echo"]), 4)
        self.assertEqual(out.getvalue(), "EXECUTION SLOT UNREACHABLE anchor: registry unread, no slot taken\n")

    def test_a_failed_read_mid_wait_is_asked_again_and_refused_as_itself_at_the_bound(self) -> None:
        unread = Unread(4, ("EXECUTION SLOT UNREACHABLE anchor: registry unread, no slot taken",),
                        "anchor unreachable")
        result, _, err = self.wait([measurement("win")], [unread, []])
        self.assertEqual(result, [])
        self.assertIn("the registry could not be read while waiting", err)
        result, out, _ = self.wait([measurement("win")], [unread] * 10000, bound=1)
        self.assertEqual((result, out), (4, "EXECUTION SLOT UNREACHABLE anchor: registry unread, no slot taken\n"))

    def test_a_stopped_caller_ends_its_reader_on_the_first_read_and_in_the_wait(self) -> None:
        verb = """
cfg = load_config('/x/issue-wave/scripts/fleet-worker.sh',
                  {'FLEET_LOCAL_BOX': 'testbox', 'FLEET_BOXES': 'testbox', 'FLEET_SLOT_STATE': state,
                   'FLEET_SLOT_WINDOW_POLL': '0.05'}, host='testbox')
sys.exit(slot.cmd_slot(cfg, ['--wait-window=50', '--', 'true']))
"""
        stopped_caller_ends_its_reader(self, verb, (("first read", []), ("the wait's poll", [[measurement("win")]])))

    def test_a_stopped_slot_ends_its_reader_while_it_queues_and_at_its_timeout(self) -> None:
        queued = """
import fcntl, os
cfg = load_config('/x/issue-wave/scripts/fleet-worker.sh',
                  {'FLEET_LOCAL_BOX': 'testbox', 'FLEET_BOXES': 'testbox', 'FLEET_SLOT_STATE': state},
                  host='testbox')
slot.OWN_POLL = .5
# No read after the first may come before the slot has its place in the queue.
places, queue, stalled = [], slot.WaitingRecord.queue, execution.far_argv
def queueing(record, order):
    places.append(queue(record, order))
    return places[-1]
def far_once_queued(*args):
    if count and not any(places):
        sys.exit('a registry read before the slot queued')
    return stalled(*args)
slot.WaitingRecord.queue, execution.far_argv = queueing, far_once_queued
os.mkdir(os.path.join(state, 'testbox'))
held = os.open(os.path.join(state, 'testbox', 'slot.1'), os.O_CREAT | os.O_RDWR, 0o644)
fcntl.flock(held, fcntl.LOCK_EX)
sys.exit(slot.cmd_slot(cfg, [%s, '--', 'true']))
"""
        for stage, flags in (("the own-measurement read", "'--wait', '50', '--own-checkout', '/wt/a'"),
                             ("the read at the slot wait's timeout", "'--wait', '1'")):
            stopped_caller_ends_its_reader(self, queued % flags, ((stage, [[]]),))


class WindowDeadline(unittest.TestCase):
    """THE WINDOW'S DEADLINE (ludics-lite#737): a bare --wait-window gives up at the window's own
    deadline, frozen when the wait starts, and at WINDOW_WAIT only where none is recorded."""

    def cutoff(self, holding: list[dict[str, Any]]) -> tuple[int, str]:
        return slot.window_cutoff(holding)

    def test_a_deadline_past_the_hour_is_waited_to(self) -> None:
        left, said = self.cutoff([measurement("win", due_in=7200)])
        self.assertEqual(left, 7200)
        self.assertRegex(said, r"\A--wait-window, to measurement win's deadline 20[0-9-]+T")

    def test_a_deadline_inside_the_hour_is_the_bound_too(self) -> None:
        # The fallback is only a fallback: no floor of an hour under a recorded deadline.
        self.assertEqual(self.cutoff([measurement("win", due_in=600)])[0], 600)

    def test_no_deadline_or_an_unreadable_one_is_the_hour(self) -> None:
        bad = measurement("win")
        bad["deadline_at"] = "soon"
        naive = measurement("win")
        naive["deadline_at"] = "2099-01-01T00:00:00"
        unlisted = measurement("win", due_in=7200)
        del unlisted["deadline_left"]   # a deadline the listing gives no time left for
        for holding in ([measurement("win")], [measurement("m", window=False)], [bad], [naive], [unlisted], []):
            self.assertEqual(self.cutoff(holding), (slot.WINDOW_WAIT, "--wait-window"), holding)

    def test_a_deadline_already_past_gives_up_at_once(self) -> None:
        self.assertEqual(self.cutoff([measurement("win", due_in=-30)])[0], 0)

    def test_the_time_left_is_the_anchors_and_no_clock_here_is_compared(self) -> None:
        # Round 1 of #771: this host's clock 10 minutes off the anchor's moves nothing.
        skewed = measurement("win", due_in=600)
        skewed["deadline_at"] = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
        self.assertEqual(self.cutoff([skewed])[0], 600)

    def test_the_latest_blocker_wins_one_without_a_deadline_counting_an_hour(self) -> None:
        self.assertEqual(self.cutoff([measurement("a", due_in=7200), measurement("b", due_in=9000)])[0], 9000)
        self.assertEqual(self.cutoff([measurement("a", due_in=60), measurement("b")]),
                         (slot.WINDOW_WAIT, "--wait-window"))

    def wait(self, first: list[dict[str, Any]], reads: list[Any]) -> tuple[object, str, str]:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.01"}, host="testbox")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(slot, "read_registry", side_effect=reads), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = await_measurements(cfg, "testbox", first, slot.BY_DEADLINE, ["echo", "x"])
        return result, out.getvalue(), err.getvalue()

    def test_a_bare_wait_behind_a_long_window_announces_its_deadline_and_proceeds_once_it_concludes(self) -> None:
        window = measurement("win", due_in=7200)
        result, out, err = self.wait([window], [[window], [measurement("win", state="concluded")]])
        self.assertEqual((result, out), ([measurement("win", state="concluded")], ""))
        self.assertRegex(err, r"waiting up to 7200s \(--wait-window, to measurement win's deadline \S+\)"
                              r" for it to conclude, then for a slot, for: echo x")
        # THE HOLDER'S FACTS (registry.py, ludics#1698): its wave, task and deadline, minutes by the listing.
        self.assertRegex(err, r"reserved 2026-10-12T00:00:00\+00:00; due to conclude by \S+\)\nEXECUTION SLOT testbox:"
                              r" window facts: measurement window win of wave wv, task w, due by \S+ \(in 120 min\)\n")

    def test_a_bare_wait_is_refused_at_the_deadline_naming_it(self) -> None:
        window = measurement("win", due_in=1)
        started = time.monotonic()
        result, out, _ = self.wait([window], [[window]] * 10000)
        self.assertEqual(result, 1)
        self.assertGreaterEqual(time.monotonic() - started, 0.95)
        self.assertRegex(out, r"\AEXECUTION SLOT REFUSED testbox: measurement win still holds testbox after 1s"
                              r" \(--wait-window, to measurement win's deadline \S+\); no slot taken;"
                              r" measurement window win of wave wv, task w, due by \S+ \(in 1 min\)\n\Z")

    def test_a_pending_windows_first_opening_shortens_the_crash_bound(self) -> None:
        pending = {**measurement("win", due_in=3660), "hold_opened_at": None}
        opened = {**measurement("win", due_in=60), "hold_opened_at": "2026-11-17T00:00:00+00:00"}
        clock = [0.0]

        def nap(seconds: float) -> None:
            clock[0] += seconds

        with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(slot.time, "sleep", side_effect=nap):
            result, out, _ = self.wait([pending], [[opened]] * 1000)
        self.assertEqual(result, 1)
        self.assertEqual(clock[0], 60, "a crashed opened hold does not get the pending allowance")
        self.assertIn("after 60s", out)

    def test_a_pending_window_follows_its_own_opening_even_near_the_provisional_bound(self) -> None:
        pending = {**measurement("win", due_in=1), "hold_opened_at": None}
        opened = {**measurement("win", due_in=60), "hold_opened_at": "2026-11-17T00:00:00+00:00"}
        clock = [0.0]

        def nap(seconds: float) -> None:
            clock[0] += seconds

        with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(slot.time, "sleep", side_effect=nap):
            result, out, _ = self.wait([pending], [[opened]] * 1000)
        self.assertEqual(result, 1)
        self.assertEqual(clock[0], 60, "the original hold opening gets its full budget, once")
        self.assertIn("after 60s", out)

    def test_an_opening_updates_only_its_original_blockers_cutoff(self) -> None:
        pending = {**measurement("a", due_in=3660), "hold_opened_at": None}
        opened = {**measurement("a", due_in=60), "hold_opened_at": "2026-11-17T00:00:00+00:00"}
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        # An original blocker without a deadline keeps its original hour. A later window
        # contributes no cutoff at all, even when it shares the read that observes A opening.
        for original_other, expected in ((True, 3600), (False, 3060)):
            with self.subTest(original_other=original_other):
                clock = [0.0]
                other = measurement("m") if original_other else measurement("b", due_in=9000)
                first = [pending, other] if original_other else [pending]

                def read(*_args: object, **_kwargs: object) -> list[dict[str, Any]]:
                    clock[0] = max(clock[0], 3000.0)
                    return [opened, other]

                def nap(seconds: float) -> None:
                    clock[0] += seconds

                with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(slot.time, "sleep", side_effect=nap), \
                        mock.patch.object(slot, "window_poll", return_value=300), \
                        mock.patch.object(slot, "read_registry", side_effect=read), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(await_measurements(cfg, "testbox", first, slot.BY_DEADLINE, ["true"]), 1)
                self.assertEqual(clock[0], expected, "only A's first opening may change A's cutoff")

    def test_an_opening_in_the_last_poll_interval_is_observed_before_refusal(self) -> None:
        pending = {**measurement("win", due_in=10), "hold_opened_at": None}
        opened = {**measurement("win", due_in=60), "hold_opened_at": "2026-11-17T00:00:00+00:00"}
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        for slow_read in (False, True):
            with self.subTest(slow_read=slow_read):
                clock = [0.0]
                reads = [0]

                def read(*_args: object, **_kwargs: object) -> list[dict[str, Any]]:
                    reads[0] += 1
                    if reads[0] == 1:
                        if slow_read:
                            clock[0] = 10.0
                            return [opened]
                        return [pending]
                    return [opened] if reads[0] == 2 and not slow_read else []

                def nap(seconds: float) -> None:
                    clock[0] += seconds

                with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(slot.time, "sleep", side_effect=nap), \
                        mock.patch.object(slot, "read_registry", side_effect=read) as reader, \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(await_measurements(cfg, "testbox", [pending], slot.BY_DEADLINE, ["true"]), [])
                self.assertGreater(reads[0], 1)
                if not slow_read:
                    self.assertEqual(reader.call_args_list[1].kwargs, {"timeout": slot.WINDOW_OPEN_CHECK, "owned": True})

    def test_the_final_pending_check_never_admits_a_late_free_box_and_is_not_retried(self) -> None:
        pending = {**measurement("win", due_in=10), "hold_opened_at": None}
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        for response in ([], [pending], Unread(1, ("timed out",), "timeout")):
            with self.subTest(response=response):
                clock = [0.0]

                def nap(seconds: float) -> None:
                    clock[0] += seconds

                with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(slot.time, "sleep", side_effect=nap), \
                        mock.patch.object(slot, "read_registry", side_effect=[[pending], response]) as reader, \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(await_measurements(cfg, "testbox", [pending], slot.BY_DEADLINE, ["true"]), 1)
                self.assertEqual(reader.call_count, 2)
                self.assertEqual(reader.call_args.kwargs, {"timeout": slot.WINDOW_OPEN_CHECK, "owned": True})

    def test_the_waiters_id_and_the_readers_owner_are_told_on_every_read(self) -> None:
        # The poll and the final pending check both, through read_registry to the listing itself.
        pending = {**measurement("win", due_in=10), "hold_opened_at": None}
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        for named in (None, "leg-7"):
            with self.subTest(named=named):
                clock = [0.0]

                def nap(seconds: float) -> None:
                    clock[0] += seconds

                with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(slot.time, "sleep", side_effect=nap), \
                        mock.patch.object(slot, "listing", return_value=Done(0, json.dumps([pending]))) as reader, \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(await_measurements(cfg, "testbox", [pending], slot.BY_DEADLINE, ["true"],
                                                        waiter_id_override=named), 1)
                self.assertEqual([c.kwargs for c in reader.call_args_list],
                                 [{"timeout": None, "owned": True}, {"timeout": slot.WINDOW_OPEN_CHECK, "owned": True}])
                self.assertEqual({c.args[1]["id"] for c in reader.call_args_list}, {named or slot.waiter_id(cfg)})

    def test_a_successful_final_pending_check_clears_an_earlier_failed_poll(self) -> None:
        pending = {**measurement("win", due_in=10), "hold_opened_at": None}
        unread = Unread(4, ("EXECUTION SLOT UNREACHABLE anchor: registry unread, no slot taken",),
                        "anchor unreachable")
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "15"}, host="testbox")
        for description, final, reason in (
            ("still pending", [pending], "measurement win still holds testbox"),
            ("free box", [], "wait cutoff elapsed"),
            ("leg ended", [pending], "wait cutoff elapsed"),
        ):
            with self.subTest(final=description):
                clock = [0.0]
                out = io.StringIO()
                leg_ended = description == "leg ended"
                voice = leg.LEG_VOICE if leg_ended else slot.SLOT_VOICE
                def leg_holders(read: list[dict[str, Any]]) -> list[dict[str, Any]] | slot.Ended:
                    return slot.Ended(read) if read is final else read

                def nap(seconds: float) -> None:
                    clock[0] += seconds

                with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(slot.time, "sleep", side_effect=nap), \
                        mock.patch.object(slot, "read_registry", side_effect=[unread, final]) as reader, \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    result = await_measurements(cfg, "testbox", [pending], slot.BY_DEADLINE, ["true"],
                                                voice, leg_holders if leg_ended else None)

                self.assertEqual(reader.call_count, 2)
                self.assertEqual(reader.call_args.kwargs, {"timeout": slot.WINDOW_OPEN_CHECK, "owned": True})
                self.assertEqual(result, 1, out.getvalue())
                # THE HOLDER'S FACTS (registry.py, ludics#1698): only a measurement still holding the box has them.
                facts = ("; measurement window win of wave wv, task w, due by \\S+ \\(in 1 min\\); its hold has not"
                         " opened yet, and its budget starts when it does" if final and not leg_ended else "")
                self.assertRegex(out.getvalue(),
                                 rf"\A{voice.prefix} REFUSED testbox: {reason} after 10s"
                                 rf" \(--wait-window, to measurement win's deadline \S+\); {voice.refused}{facts}\n\Z")

    def test_a_later_window_does_not_move_the_cutoff(self) -> None:
        # Frozen at the start: the next window's later deadline is the gap's to let the waiter out of.
        first, later = measurement("a", due_in=1), measurement("b", due_in=7200)
        result, out, err = self.wait([first], [[later]] * 10000)
        self.assertEqual(result, 1)
        self.assertIn("measurement window b holds", err)
        self.assertIn("still holds testbox after 1s (--wait-window, to measurement a's deadline", out)

    def paced(self, first: list[dict[str, Any]], read: Callable[[float], Any], patience: int | None = None,
              bound: slot.WindowBound = slot.BY_DEADLINE, registered: bool = False) -> tuple[object, float, str, str]:
        """``await_measurements`` on a fake clock, its reads ``read(<now>)``: the result, the clock at its end, its lines."""
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        self.clock = clock = [0.0]
        out, err = io.StringIO(), io.StringIO()

        def nap(seconds: float) -> None:
            clock[0] += seconds

        def answer(*_args: object, **_kwargs: object) -> Any:
            return read(clock[0])

        with mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(slot.time, "sleep", side_effect=nap), \
                mock.patch.object(slot, "window_poll", return_value=15.0), \
                mock.patch.object(slot, "read_registry", side_effect=answer), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            # Named only where a case sets it, so a tree from before THE LONG WAIT fails on what it does.
            extra: dict[str, Any] = {} if patience is None else {"patience": patience}
            result = await_measurements(cfg, "testbox", first, bound, ["true"], registered=registered, **extra)
        return result, clock[0], out.getvalue(), err.getvalue()

    @staticmethod
    def pending(left: float, budget: int, identity: str = "win") -> dict[str, Any]:
        """A window whose hold has not opened: ``budget`` recorded, ``left`` the listing's, allowance included."""
        return {**measurement(identity, due_in=left), "deadline": budget, "hold_opened_at": None}

    @staticmethod
    def opened(left: float, budget: int, identity: str = "win") -> dict[str, Any]:
        return {**measurement(identity, due_in=left), "deadline": budget, "hold_opened_at": "2026-12-15T00:00:00+00:00"}

    def test_a_raise_of_a_pending_window_is_followed_and_its_opening_still_moves_the_cutoff_once(self) -> None:
        """ludics#1715, from #1805's review: assigned at 60 s, a leg released with 18000 s, a drain past the
        first cutoff (3660 s). The batch waited to 3660 s and was refused."""
        def read(now: float) -> list[dict[str, Any]]:
            if now < 600:
                return [self.pending(3660 - now, 60)]
            if now < 5000:
                return [self.pending(21600 - now, 18000)]
            # Opened at 5000; a later budget is no raise of an opened window, and moves nothing.
            return [self.opened(max(0, 23000 - now), 18000 if now < 9000 else 99999)]

        for patience in (None, 18000):
            with self.subTest(patience=patience):
                result, at, out, err = self.paced([self.pending(3660, 60)], read, patience=patience)
                self.assertEqual((result, at), (1, 23000), "5000 s of drain, then the raised budget counted from the opening")
                self.assertIn("after 23000s", out)
                self.assertRegex(err, r"still waiting for measurement win \(6[0-9][0-9]s of 21600s")

    def test_each_raise_is_followed_once_and_an_unmoved_budget_never_renews(self) -> None:
        budgets = [(0, 60), (300, 600), (900, 1200)]

        def read(now: float) -> list[dict[str, Any]]:
            budget = max(b for at, b in budgets if at <= now)
            return [self.pending(max(0, 3600 + budget - now), budget)]

        self.assertEqual(self.paced([self.pending(3660, 60)], read)[:2], (1, 4800), "the last raise's provisional bound")

    def test_a_raise_first_seen_by_a_late_read_or_the_final_check_renews_the_wait(self) -> None:
        for slow in (False, True):
            with self.subTest(slow=slow):
                def read(now: float) -> list[dict[str, Any]]:
                    if slow and now == 3645:  # the last poll's answer comes past the cutoff
                        self.clock[0] = now = 3661.0
                    return [self.pending(3660 - now, 60)] if now < 3660 else [] if now >= 4000 else [self.pending(5400 - now, 1800)]

                result, at, _, _ = self.paced([self.pending(3660, 60)], read)
                self.assertEqual(result, [], "renewed, then admitted by an ordinary read")
                self.assertTrue(4000 <= at < 4030, at)

    def test_a_hand_opened_windows_first_deadline_is_adopted(self) -> None:
        # Opened with none: an hour. The hold that opens at 600 s names 7200 s.
        def read(now: float) -> list[dict[str, Any]]:
            return [measurement("win")] if now < 600 else [self.opened(max(0, 7800 - now), 7200)]

        self.assertEqual(self.paced([measurement("win")], read)[:2], (1, 7800))
        # One that never names any keeps its one hour, the final check included.
        self.assertEqual(self.paced([measurement("win")], lambda _now: [measurement("win")])[:2], (1, 3600))

    def test_a_late_raise_already_spent_renews_nothing(self) -> None:
        """Local review: the read held from before such a late raise read as another one, and the wait began again."""
        def read(now: float) -> list[dict[str, Any]]:
            if now == 3645:  # the last poll's answer: raised, and the raise itself past due by then
                self.clock[0] = 3700.0
                return [self.pending(0, 90)]
            return [self.pending(3660 - now, 60)] if now < 3660 else []  # free afterwards: never admitted

        self.assertEqual(self.paced([self.pending(3660, 60)], read)[:2], (1, 3700))

    def test_a_raise_moves_its_own_window_alone(self) -> None:
        def read(now: float) -> list[dict[str, Any]]:
            # "b" is an original with no pending update; "c" was not there at the start.
            return [self.pending(max(0, (3660 if now < 600 else 4200) - now), 60 if now < 600 else 600, "a"),
                    {**measurement("b", due_in=max(0, 1000 - now)), "deadline": 1000}, self.pending(99999, 1, "c")]

        first = [self.pending(3660, 60, "a"), {**measurement("b", due_in=1000), "deadline": 1000}]
        self.assertEqual(self.paced(first, read)[:2], (1, 4200))

    def test_a_raise_whose_time_left_does_not_read_moves_nothing(self) -> None:
        raised = self.pending(21600, 18000)
        del raised["deadline_left"]
        self.assertEqual(self.paced([self.pending(3660, 60)], lambda _now: [raised])[:2], (1, 3660))

    def test_a_window_that_needs_longer_than_the_batchs_wait_is_refused_at_once(self) -> None:
        """THE LONG WAIT (ludics#1715): no sleep, no read, and no wait announced."""
        never = mock.Mock(side_effect=AssertionError("it waited"))
        result, at, out, err = self.paced([self.opened(17000, 18000)], never, patience=1800)
        self.assertEqual((result, at, err), (1, 0, ""))
        self.assertRegex(out, r"\AEXECUTION SLOT REFUSED testbox: LONG WINDOW: measurement win needs longer than this batch's"
                              r" --wait 1800, so it is not waited for; no slot taken: run the batch on another box .*"
                              r" --wait-window=17045; measurement window win of wave wv, task w, due by \S+ \(in 284 min\)\n\Z")

    def test_the_bound_the_refusal_names_covers_a_hold_that_has_not_opened(self) -> None:
        # Local review: 5000 s into its drain, 5800 s are listed, and the hold's whole 7200 s still lie ahead,
        # after up to the launch allowance; three polls on top.
        out = self.paced([self.pending(5800, 7200)], lambda _now: [], patience=1800)[2]
        self.assertIn("--wait-window=10845;", out)

    def test_what_is_waited_out_all_the_same(self) -> None:
        legacy = {**measurement("win", due_in=1800), "deadline": 18000}  # no hold_opened_at: its time left is all it says
        unread = self.opened(17000, 18000)
        del unread["deadline_left"]
        for what, record, patience in (
                ("at the wait", self.opened(1800, 18000), 1800), ("below it", self.opened(1799, 18000), 1800),
                ("pending: its budget, not the launch allowance", self.pending(5400, 1800), 1800), ("a legacy record", legacy, 1800),
                ("no deadline", measurement("win"), 0), ("an unreadable time left", unread, 1800)):
            with self.subTest(what):
                # Held at first, free at the next poll: admitted there.
                result, at, out, err = self.paced([record], lambda now, record=record: [] if now else [record], patience=patience)
                self.assertEqual((result, at, out), ([], 15.0, ""))
                self.assertIn("waiting up to", err)
        for what, record in (("one second past", self.opened(1801, 18000)), ("pending", self.pending(5401, 1801))):
            with self.subTest(what):
                self.assertIn("LONG WINDOW", self.paced([record], lambda _now: [], patience=1800)[2])

    def test_a_window_past_due_is_refused_by_the_cutoff_never_as_a_long_one(self) -> None:
        result, at, out, _ = self.paced([self.pending(0, 18000)], lambda _now: [], patience=0)
        self.assertEqual((result, at), (1, 0))
        self.assertIn("REFUSED testbox: wait cutoff elapsed after 0s", out)

    def test_a_long_window_first_seen_past_the_cutoff_is_named_as_one(self) -> None:
        """Round 1: the first window concluded and a long one followed it (``--no-gap``). Its first read came past
        the first one's cutoff, where it can renew nothing, and the refusal was the generic timeout."""
        following = self.opened(18000, 18000, "next")

        def late(now: float) -> list[dict[str, Any]]:
            if now == 45:  # an ordinary poll before the cutoff, answered past it
                self.clock[0] = 61.0
                return [following]
            return [self.opened(60 - now, 60)]

        def final(now: float) -> list[dict[str, Any]]:
            return [following if now >= 10 else self.pending(10 - now, 60)]

        for what, first, read, at in (("a late poll", self.opened(60, 60), late, 61.0),
                                      ("the final check", self.pending(10, 60), final, 10.0)):
            with self.subTest(what):
                result, ended, out, err = self.paced([first], read, patience=1800)
                self.assertEqual((result, ended), (1, at))
                self.assertIn("LONG WINDOW: measurement next needs longer", out)
                self.assertNotIn("measurement window next holds", err)

    def test_the_bound_the_refusal_names_is_enough_to_read_the_windows_conclusion(self) -> None:
        """Round 1: the line's own advice, followed as ``cmd_slot`` would. An exact bound reads nothing once spent, so
        10 s left named 10 s, and the batch was refused unread behind a window concluded by then."""
        for left in (1, 10, 15, 16, 2000, 17000):
            with self.subTest(left=left):
                window = self.opened(left, 18000)
                out = self.paced([window], lambda _now: [], patience=0)[2]
                named = re.search(r"--wait-window=(\d+);", out)
                assert named is not None
                result, at, _, _ = self.paced([window], lambda now, left=left: [] if now >= left else [self.opened(left - now, 18000)],
                                              bound=int(named.group(1)), registered=True)
                self.assertEqual(result, [])
                self.assertLess(at, left + 15)

    def test_the_named_bound_holds_while_each_read_returns_within_a_poll(self) -> None:
        """Round 2's scope decision (ludics#1715), the bound's one model: the read before the conclusion and the
        one that sees it both take time, each answering for the moment it was asked. With two polls named, 20 s
        left and reads of 12 s were refused at 50 s, the free answer due at 54."""
        for left in (1, 10, 20, 2000):
            for takes in (1, 12, 15):
                with self.subTest(left=left, takes=takes):
                    window = self.opened(left, 18000)
                    named = re.search(r"--wait-window=(\d+);", self.paced([window], lambda _now: [], patience=0)[2])
                    assert named is not None

                    def read(now: float, left: int = left, takes: int = takes) -> list[dict[str, Any]]:
                        self.clock[0] = now + takes
                        return [] if now >= left else [self.opened(left - now, 18000)]

                    result, at, _, _ = self.paced([window], read, bound=int(named.group(1)), registered=True)
                    self.assertEqual(result, [])
                    self.assertLess(at, left + 45)

    def test_an_explicit_bound_and_a_caller_with_no_patience_are_never_refused_early(self) -> None:
        long = self.opened(17000, 18000)
        self.assertEqual(self.paced([long], lambda _now: [], patience=0, bound=60)[0], [])
        self.assertEqual(self.paced([long], lambda _now: [])[0], [], "execution leg's")

    def test_a_raise_or_a_following_window_past_the_wait_ends_it(self) -> None:
        raised, following = self.pending(21000, 18000), self.opened(18000, 18000, "next")
        for what, later in (("raised", raised), ("following", following)):
            with self.subTest(what):
                def read(now: float, later: dict[str, Any] = later) -> list[dict[str, Any]]:
                    return [later if now else self.pending(3660, 60)]

                result, at, out, err = self.paced([self.pending(3660, 60)], read, patience=1800)
                self.assertEqual((result, at), (1, 15.0), "the next read")
                self.assertIn("LONG WINDOW: measurement " + later["request_id"], out)
                self.assertNotIn("measurement window next holds", err)
        # Seen first past the old cutoff, by the final check.
        result, at, out, _ = self.paced([self.pending(10, 60)], lambda now: [raised if now >= 10 else self.pending(10 - now, 60)], patience=1800)
        self.assertEqual((result, at), (1, 10.0))
        self.assertIn("LONG WINDOW", out)

    def test_cmd_slot_passes_its_wait_and_leaves_no_waiter(self) -> None:
        state = tempfile.mkdtemp(prefix="ludics-long-wait-test.")
        self.addCleanup(shutil.rmtree, state)
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox",
                                                                     "FLEET_SLOT_STATE": state, "HOME": state}, host="testbox")
        for wait in ("1800", None):
            with self.subTest(wait=wait):
                out = io.StringIO()
                with mock.patch.object(slot, "read_registry", return_value=[self.opened(17000, 18000)]) as read, \
                        mock.patch.object(slot, "registry_source"), mock.patch.object(slot, "release_waiter") as released, \
                        mock.patch.object(slot, "take_slot", side_effect=AssertionError("a slot was taken")), \
                        mock.patch.object(slot.time, "sleep", side_effect=AssertionError("it waited")), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    rc = slot.cmd_slot(cfg, ["--cpu", "--short", *(["--wait", wait] if wait else []), "--wait-window", "--", "true"])
                self.assertEqual(rc, 1)
                self.assertIn(f"longer than this batch's --wait {wait or 600}", out.getvalue())
                # The release names the heartbeat the read registered; the anchor's side is the shell suite's.
                released.assert_called_once()
                self.assertEqual(released.call_args.args[1]["id"], read.call_args.kwargs["waiter"]["id"])
                self.assertEqual(os.listdir(os.path.join(state, "testbox")), [])

    def test_the_callers_bg_run_changes_no_case(self) -> None:
        # The case above, where BG_RUN_DIR names a run and ps outlives its output, so that Python sleeps for its end.
        with tempfile.TemporaryDirectory(prefix="ludics-callers-run.") as tmp:
            with open(os.path.join(tmp, "ps"), "w", encoding="utf-8") as stub:
                stub.write("#!/bin/sh\nexec >&-\nsleep 1\n")
            os.chmod(stub.name, 0o755)
            done = subprocess.run([os.path.join(CHECKOUT, "scripts", "py"), "-m", "unittest", "ludics.tests.test_fleetworker_slot."
                                   "WindowDeadline.test_cmd_slot_passes_its_wait_and_leaves_no_waiter"],
                                  env={**os.environ, "BG_RUN_DIR": tmp, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"},
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_bg_passes_a_bare_wait_window_on_bare(self) -> None:
        # The detached run works out its window's deadline itself, from its own first read.
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox"}, host="testbox")
        for flags, carried in ((["--wait-window"], "--wait-window"), (["--wait-window=90"], "--wait-window=90")):
            execv = mock.Mock(side_effect=OSError(2, "stopped here"))
            with mock.patch.object(slot.os, "execv", execv), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(slot.cmd_slot(cfg, ["--bg", "/p", *flags, "--", "make"]), 126)
            argv: list[str] = execv.call_args.args[1]
            self.assertEqual([word for word in argv if word.startswith("--wait-window")], [carried], flags)

    def test_a_refusal_at_the_bound_ages_the_countdown_from_its_read(self) -> None:
        # THE HOLDER'S FACTS (ludics#1698; the local review): a refusal said after the read counts from it.
        win = measurement("win", due_in=120)
        self.assertEqual(slot.aged([win], 61.9)[0]["deadline_left"], 59)
        self.assertNotIn("deadline_left", slot.aged([measurement("b")], 61.9)[0])
        self.assertEqual(slot.aged([win], 500)[0]["deadline_left"], 0)
        self.assertEqual(win["deadline_left"], 120, "the read itself is not changed")

    def test_free_text_in_the_wait_line_never_splits_it(self) -> None:
        # The confirm checkpoints: the describe line's own clauses are one line, and the facts are a
        # line of their own built from the record's escaped fields; an id-only holder infers nothing.
        record = measurement("win")
        record["request"] |= {"worker": "t\n9", "issue": None, "purpose": "phase\n2", "wave": "release\ncandidate"}
        line = slot.describe_measurement("testbox", record)
        self.assertNotIn("\n", line)
        self.assertTrue(line.endswith("(coordinator coord; t\\u000a9 for phase\\u000a2; reserved 2026-10-12T00:00:00+00:00;"
                                      " no expected end is recorded)"), line)
        self.assertEqual(slot.facts_line("testbox", record), "EXECUTION SLOT testbox: window facts: measurement window win"
                         " of wave release\\u000acandidate, task t\\u000a9, with no deadline recorded")
        self.assertEqual(slot.facts_line("testbox", {"request_id": "w\n2", "window": True}, "EXECUTION LEG"),
                         "EXECUTION LEG testbox: window facts: w\\u000a2: no recorded window facts")
        mine = standing("s1", "/wt/a\nb", wave="release\ncandidate")
        own = slot.own_measurement([mine, owed("m-1", wave="release\ncandidate")], "testbox", "/wt/a\nb") or ""
        self.assertNotIn("\n", own)
        self.assertIn("is owed by w1 of release\\u000acandidate, the worker whose standing reservation is checkout"
                      " '/wt/a\\u000ab';", own)

    def test_a_record_without_a_deadline_is_described_as_before(self) -> None:
        self.assertTrue(slot.describe_measurement("testbox", measurement("win")).endswith("no expected end is recorded)"))


def reservation_record(request_id: str = "w-cc-slot-testbox-1", state: str = "launching",
                       host: str = "testbox", **extra: object) -> dict[str, Any]:
    return {"request_id": request_id, "state": state, "slot_reservation": True,
            "request": {"execution_host": host, "kind": "correctness", "standing": True}, **extra}


class ReservedSlot(unittest.TestCase):
    """THE RESERVED SLOT (ludics#1187): with a slot reservation outstanding on the box its highest slot
    is the reservation's batch's alone, on real flocks."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="ludics-reserved.")
        self.addCleanup(shutil.rmtree, self.dir)

    def hold(self, *indices: int) -> None:
        for index in indices:
            descriptor = os.open(os.path.join(self.dir, f"slot.{index}"), os.O_CREAT | os.O_RDWR, 0o644)
            self.addCleanup(os.close, descriptor)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def take(self, reservation: slot.Reservation | None, cpu: bool = True, tokens: int = 0) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(slot, "run_command", mock.Mock(side_effect=cli.Exit(0))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught:
            slot.take_slot("testbox", self.dir, 4, tokens, cpu, 0, None, ["make"], None, reservation=reservation)
        return caught.exception.rc, out.getvalue(), err.getvalue()

    def test_the_reading_off_the_registry(self) -> None:
        records = [reservation_record(), reservation_record("other", host="elsewhere"),
                   reservation_record("old", state="concluded")]
        self.assertIsNone(slot.reserved_slot("testbox", 4, 0, True, [], ""))
        self.assertEqual(slot.reserved_slot("testbox", 4, 0, True, records, ""), slot.Reservation(4, "w-cc-slot-testbox-1", False))
        self.assertEqual(slot.reserved_slot("testbox", 4, 0, True, records, "W-CC-SLOT-TESTBOX-1"),
                         slot.Reservation(4, "W-CC-SLOT-TESTBOX-1", True), "ids compare ignoring case, as the registry's")
        for named, held, cpu, tokens, why in (
                ("other", records, True, 0, "is no outstanding slot reservation on testbox"),
                ("old", records, True, 0, "is no outstanding slot reservation on testbox"),
                ("w-cc-slot-testbox-1", [reservation_record(state="suspended", suspended_by="m-1")], True, 0, "suspended by m-1"),
                ("w-cc-slot-testbox-1", records, False, 2, "a reserved batch declares --cpu")):
            with self.subTest(named=named, why=why):
                refused = slot.reserved_slot("testbox", 4, tokens, cpu, held, named)
                assert isinstance(refused, slot.Refused)
                self.assertIn(why, refused.line)
        # The reserved slot the only one past the tokens: no --cpu batch has a slot to wait for (#1750).
        refused = slot.reserved_slot("testbox", 4, 3, True, records, "")
        assert isinstance(refused, slot.Refused)
        self.assertIn("slot 4 of 4, the only one that is no GPU token, is reserved for the integration loop by"
                      " w-cc-slot-testbox-1, and no --cpu batch takes a token; nothing ran", refused.line)
        self.assertEqual(slot.reserved_slot("testbox", 4, 3, False, records, ""), slot.Reservation(4, "w-cc-slot-testbox-1", False))
        # A suspended reservation still reserves the slot for every other batch.
        self.assertEqual(slot.reserved_slot("testbox", 4, 0, True, [reservation_record(state="suspended")], ""),
                         slot.Reservation(4, "w-cc-slot-testbox-1", False))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(slot.reserved_slot("testbox", 1, 0, True, records, ""))
        self.assertIn("NOTE testbox", err.getvalue())

    def test_slots_full_but_the_reserved_one_an_ordinary_batch_is_refused_and_the_loops_takes_it(self) -> None:
        self.hold(1, 2, 3)
        rc, out, _ = self.take(slot.Reservation(4, "w-cc-slot-testbox-1", False))
        self.assertEqual(rc, 1)
        self.assertIn("all 3 run-time correctness slots busy after 0s (slot 4 of 4 is reserved for the integration loop"
                      " by w-cc-slot-testbox-1)", out)
        for cpu in (True, False):
            with self.subTest(cpu=cpu):
                rc, _, err = self.take(slot.Reservation(4, "w-cc-slot-testbox-1", False), cpu=cpu)
                self.assertEqual(rc, 1, "never the reserved slot, a GPU batch's order neither")
        rc, _, err = self.take(slot.Reservation(4, "w-cc-slot-testbox-1", True))
        self.assertEqual(rc, 0)
        self.assertIn("EXECUTION SLOT testbox: slot 4 of 4 held for: make", err)

    def test_without_a_reservation_the_highest_slot_is_anyones(self) -> None:
        # The base's rule, and a box with no reservation's: a CPU batch takes the highest free slot.
        self.hold(1, 2, 3)
        rc, _, err = self.take(None)
        self.assertEqual(rc, 0)
        self.assertIn("slot 4 of 4 held for: make", err)

    def test_the_reservations_batch_takes_its_slot_alone(self) -> None:
        self.hold(4)
        rc, out, _ = self.take(slot.Reservation(4, "w-cc-slot-testbox-1", True))
        self.assertEqual(rc, 1, "slots 1-3 free, but not its")
        self.assertIn("slot 4 of 4, reserved by w-cc-slot-testbox-1, busy after 0s", out)
        rc, _, err = self.take(slot.Reservation(4, "w-cc-slot-testbox-1", False))
        self.assertEqual(rc, 0)
        self.assertIn("slot 1 of 4 held for: make", err, "no tokens bind here: the first free slot but the reserved one")

    def test_reserved_is_parsed_and_carried_through_bg(self) -> None:
        self.assertEqual(slot.parse_slot(["--reserved", "w-1", "--cpu", "--", "make"]).reserved, "w-1")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit):
            slot.parse_slot(["--reserved", "-x", "--", "make"])
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox"}, host="testbox")
        execv = mock.Mock(side_effect=OSError(2, "stopped here"))
        with mock.patch.object(slot.os, "execv", execv), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(slot.cmd_slot(cfg, ["--bg", "/p", "--wait", "0", "--reserved", "w-1", "--cpu", "--", "make"]), 126)
        argv: list[str] = execv.call_args.args[1]
        self.assertEqual(argv[argv.index("--reserved"):], ["--reserved", "w-1", "--", "make"])

    def test_request_is_parsed_and_carried_through_bg(self) -> None:
        # THE RUN'S BINDING (ludics#1933). The detached run writes it: the caller's own run is not this batch's.
        self.assertEqual(slot.parse_slot(["--request", "w-t1", "--cpu", "--", "make"]).request, "w-t1")
        for args in (["--request", "-x", "--", "make"], ["--request", "a\nb", "--", "make"], ["--request"],
                     ["--probe", "--request", "w-t1"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                slot.parse_slot(args)
            self.assertEqual(caught.exception.rc, 2)
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox"}, host="testbox")
        execv = mock.Mock(side_effect=OSError(2, "stopped here"))
        with mock.patch.object(slot.os, "execv", execv), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(slot, "bind_run", side_effect=AssertionError("the caller bound a run")):
            self.assertEqual(slot.cmd_slot(cfg, ["--bg", "/p", "--request", "w-t1", "--", "make"]), 126)
        argv: list[str] = execv.call_args.args[1]
        self.assertEqual(argv[argv.index("--request"):], ["--request", "w-t1", "--", "make"])

    def test_request_binds_the_batchs_own_run_once_and_is_refused_otherwise(self) -> None:
        run = os.path.join(self.dir, "run")
        os.mkdir(run)
        bound = os.path.join(run, "request")

        def ask(request: str, *, unread: bool = False) -> tuple[int, str]:
            cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                              {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": self.dir,
                               "BG_RUN_DIR": run}, host="testbox")
            read = mock.Mock(return_value=slot.Unread(4, ("unread",), "down")) if unread else \
                mock.Mock(side_effect=AssertionError("a refused binding went on to the registry"))
            out = io.StringIO()
            with mock.patch.object(slot, "read_registry", read), mock.patch.object(slot, "registry_source"), \
                    contextlib.redirect_stdout(out):
                return slot.cmd_slot(cfg, ["--request", request, "--", "make"]), out.getvalue()

        def command_is(pid: int) -> None:
            with open(os.path.join(run, "cpid"), "w") as f:
                f.write(f"{pid}\nsometime\n")

        command_is(os.getpid() + 1)
        rc, out = ask("w-t1")
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"\AEXECUTION SLOT REFUSED testbox: --request w-t1 .* not the direct command of one:"
                              r" give it --bg <parent>, or run it as `bg-run.sh spawn <parent> -- <this command>`; no slot taken\."
                              r" In the foreground .*: `/x/issue-wave/scripts/bg-run.sh new <parent>` prints <dir>, then"
                              r" `/x/issue-wave/scripts/bg-run.sh start <dir> -- <this command>`\n\Z")
        self.assertFalse(os.path.lexists(bound), "a nested batch bound its enclosing run")
        command_is(os.getpid())
        # Bound before the registry is read, and silently: the log's first line is the slot's own.
        self.assertEqual(ask("w-t1", unread=True), (4, "unread\n"))
        with open(bound) as f:
            self.assertEqual(f.read(), "w-t1\n")
        for again in ("w-t2", "w-t1"):
            rc, out = ask(again)
            self.assertEqual(rc, 1, again)
            self.assertIn(f"EXECUTION SLOT REFUSED testbox: --request {again}: the run {shlex.quote(run)} is already bound", out)
        with open(bound) as f:
            self.assertEqual(f.read(), "w-t1\n", "the first binding stands")
        self.assertEqual(sorted(os.listdir(run)), ["cpid", "request"], "no temporary left")
        os.unlink(bound)
        os.symlink("nowhere", bound)
        self.assertEqual(ask("w-t1")[0], 1, "a dangling link is something there")
        os.unlink(bound)
        with mock.patch.object(runfacts, "place_run_file", side_effect=OSError(28, "No space left on device")):
            rc, out = ask("w-t1")
        self.assertEqual(rc, 1)
        self.assertIn(f"--request w-t1 cannot be recorded in {shlex.quote(run)}: ", out)

    def test_cmd_slot_refuses_a_reserved_batch_the_registry_does_not_name(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_BOX_CORRECTNESS_SLOTS": "testbox=4",
                           "FLEET_SLOT_STATE": self.dir}, host="testbox")
        take = mock.Mock(side_effect=AssertionError("a slot was taken"))
        with mock.patch.object(slot, "read_registry", return_value=[]), mock.patch.object(slot, "registry_source"), \
                mock.patch.object(slot, "take_slot", take), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(slot.cmd_slot(cfg, ["--reserved", "w-1", "--cpu", "--", "make"]), 1)
        self.assertIn("--reserved names w-1, which is no outstanding slot reservation on testbox", out.getvalue())
        take = mock.Mock(side_effect=cli.Exit(0))
        with mock.patch.object(slot, "read_registry", return_value=[reservation_record()]), \
                mock.patch.object(slot, "registry_source"), mock.patch.object(slot, "take_slot", take), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit):
            slot.cmd_slot(cfg, ["--cpu", "--", "make"])
        self.assertEqual(take.call_args.args[-1], slot.Reservation(4, "w-cc-slot-testbox-1", False))


def standing(identity: str, checkout: str, worker: str = "w1", wave: str = "wv", state: str = "launching",
             box: str = "testbox") -> dict[str, Any]:
    """A worker's standing record: the registry's binding of its wave and worker to its checkout."""
    return {"request_id": identity, "state": state, "checkout": checkout,
            "request": {"execution_host": box, "kind": "correctness", "standing": True, "wave": wave,
                        "worker": worker}}


def owed(identity: str, worker: str = "w1", wave: str = "wv", **fields: Any) -> dict[str, Any]:
    """A measurement window on testbox, its request naming ``wave`` and ``worker``."""
    record = measurement(identity, **fields)
    record["request"] |= {"wave": wave, "worker": worker}
    return record


class OwnMeasurementCase(unittest.TestCase):
    """testbox and a run of ``cmd_slot`` on it, for the two classes below (no cases)."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="ludics-own-measurement.")
        self.addCleanup(shutil.rmtree, self.dir)
        self.cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                               {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": self.dir,
                                "FLEET_SLOT_WINDOW_POLL": "0.01"}, host="testbox")

    def run_slot(self, args: list[str], read: Any, **patches: Any) -> tuple[int, str]:
        out = io.StringIO()
        take = patches.pop("take_slot", mock.Mock(side_effect=AssertionError("a slot was taken")))
        with mock.patch.object(slot, "read_registry", read), mock.patch.object(slot, "registry_source"), \
                mock.patch.object(slot, "take_slot", take), mock.patch.object(slot, "release_waiter"), \
                contextlib.ExitStack() as stack, contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(slot, name, value))
            rc = slot.cmd_slot(self.cfg, args)
        return rc, out.getvalue()


class OwnMeasurement(OwnMeasurementCase):
    """THE OWN MEASUREMENT (#875): ``--own-checkout <dir>`` refuses, exit 5, a batch whose worker -- the
    one the registry binds to ``<dir>`` by its standing record -- owes a measurement on the box."""

    def test_ownership_is_the_registrys_wave_and_worker_binding(self) -> None:
        mine = standing("s1", "/wt/a")
        self.assertIn("OWN MEASUREMENT m-1 is owed by w1 of wv, the worker whose standing reservation is checkout /wt/a",
                      slot.own_measurement([mine, owed("m-1")], "testbox", "/wt/a") or "")
        # THE HOLDER'S FACTS (registry.py, ludics#1698): its own window's deadline too (the local review).
        self.assertRegex(slot.own_measurement([mine, owed("m-1", due_in=600)], "testbox", "/wt/a") or "",
                         r"; no slot taken; measurement window m-1 of wave wv, task w1, due by \S+ \(in 10 min\)\Z")
        self.assertIsNotNone(slot.own_measurement([mine, owed("m-1")], "testbox", "/wt/a/"), "a trailing separator")
        self.assertIsNotNone(slot.own_measurement([mine, standing("s1b", "/wt/a/"), owed("m-1")], "testbox", "/wt/a"),
                             "two standing records of one worker at one checkout are one owner")
        self.assertIsNotNone(slot.own_measurement([standing("s1", "/wt/a", state="suspended"), owed("m-1")], "testbox", "/wt/a"),
                             "a window suspends its worker's standing record: still the binding")
        for records, checkout, why in (
                ([mine, owed("m-1", worker="w2")], "/wt/a", "another worker's, whatever it measures"),
                ([mine, owed("m-1", wave="other")], "/wt/a", "the same worker name in another wave"),
                ([mine, owed("m-1")], "/wt/b", "no standing record at this checkout"),
                ([standing("s1", "/wt/a", box="other"), owed("m-1")], "/wt/a",
                 "the same path on another host is another checkout (round 2's Codex finding)"),
                ([mine, standing("s2", "/wt/a", worker="w2"), owed("m-1")], "/wt/a",
                 "two workers' standing records at one checkout prove no owner (round 3)"),
                ([standing("s1", "/wt/a", state="concluded"), owed("m-1")], "/wt/a", "a concluded standing record"),
                ([standing("s1", "/wt/a", worker=""), owed("m-1", worker="")], "/wt/a", "no worker recorded"),
                ([mine, owed("m-1", box="other")], "/wt/a", "a measurement on another box"),
                ([mine, owed("m-1", state="concluded")], "/wt/a", "a concluded measurement"),
                ([mine], "/wt/a", "no measurement at all")):
            with self.subTest(why=why):
                self.assertIsNone(slot.own_measurement(records, "testbox", checkout))

    def test_the_flag_takes_an_absolute_checkout_and_passes_to_a_detached_run(self) -> None:
        self.assertEqual(slot.parse_slot(["--own-checkout", "/wt/a", "--", "make"]).own_checkout, "/wt/a")
        for args in (["--own-checkout", "wt", "--", "make"], ["--own-checkout"], ["--probe", "--own-checkout", "/wt/a"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                slot.parse_slot(args)
            self.assertEqual(caught.exception.rc, 2)
        execv = mock.Mock(side_effect=OSError(2, "stopped here"))
        with mock.patch.object(slot.os, "execv", execv), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(slot.cmd_slot(self.cfg, ["--bg", "/p", "--own-checkout", "/wt/a", "--", "make"]), 126)
        argv: list[str] = execv.call_args.args[1]
        self.assertEqual(argv[argv.index("--own-checkout") + 1], "/wt/a")

    def test_refused_at_admission_with_or_without_a_window_wait(self) -> None:
        records = [standing("s1", "/wt/a"), owed("m-1")]
        for flags in (["--wait-window=60"], []):
            with self.subTest(flags=flags):
                rc, out = self.run_slot([*flags, "--own-checkout", "/wt/a", "--", "make"], mock.Mock(return_value=records))
                self.assertEqual(rc, slot.OWN_STATUS)
                self.assertIn("EXECUTION SLOT REFUSED testbox: OWN MEASUREMENT m-1", out)
                self.assertIn("conclude your EXECUTION_RESULT first", out)
        rc, out = self.run_slot(["--own-checkout", "/wt/a", "--", "make"],
                                mock.Mock(return_value=[standing("s1", "/wt/a"), owed("m-1", worker="w2")]))
        self.assertEqual(rc, 1, "another worker's window: refused as today, no --wait-window")
        self.assertIn("measurement window m-1 is open on testbox", out)

    def test_a_window_of_its_own_that_opens_during_the_wait_ends_it(self) -> None:
        # The wait began behind another worker's window; the worker's own replaces it.
        first = [standing("s1", "/wt/a"), owed("m-0", worker="w2")]
        later = [standing("s1", "/wt/a"), owed("m-0", worker="w2", state="concluded"), owed("m-1")]
        rc, out = self.run_slot(["--wait-window=60", "--own-checkout", "/wt/a", "--", "make"],
                                mock.Mock(side_effect=[first, later]))
        self.assertEqual(rc, slot.OWN_STATUS)
        self.assertIn("OWN MEASUREMENT m-1", out)
        rc, _ = self.run_slot(["--wait-window=60", "--", "make"], mock.Mock(side_effect=[first, later, later]),
                              await_measurements=mock.Mock(return_value=1))
        self.assertEqual(rc, 1, "without the flag the wait is today's")

    def deadline_case(self, answer: str) -> tuple[cli.Exit, list[float], mock.Mock]:
        """take_slot with --wait 16 on a fake clock, the slot held: the ask at 15 s gets the 1 s left.
        ``answer``: ``missing`` (no answer in it), ``late`` (one 9 s past it, the slot freed meanwhile) or
        ``near`` (one within it, the slot freed, and the wait's one-second pause crossing the deadline)."""
        late_and_freed = answer != "missing"
        clock = [1000.0]
        descriptor = os.open(os.path.join(self.dir, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        budgets: list[float] = []

        def sleep(seconds: float) -> None:
            clock[0] += seconds

        def ask(budget: float) -> str | None:
            budgets.append(budget)
            clock[0] += {"missing": budget, "late": budget + 9, "near": budget / 2}[answer]
            if late_and_freed:
                os.close(descriptor)  # the holder releases the slot meanwhile
            return None

        ran = mock.Mock(side_effect=AssertionError("the command started past the wait's deadline"))
        try:
            with mock.patch.object(slot.time, "monotonic", lambda: clock[0]), mock.patch.object(slot.time, "sleep", sleep), \
                    mock.patch.object(slot, "run_command", ran), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                slot.take_slot("testbox", self.dir, 1, 0, True, 16, None, ["make"], None, owed=ask)
        finally:
            if not late_and_freed:
                os.close(descriptor)
        return caught.exception, budgets, ran

    def test_the_free_slot_asks_budget_is_what_is_left_and_the_deadline_comes_first(self) -> None:
        for answer in ("missing", "late", "near"):
            with self.subTest(answer=answer):
                refused, budgets, ran = self.deadline_case(answer)
                self.assertEqual(refused.rc, 1, "refused at the deadline, as a busy box is")
                self.assertEqual(budgets, [1.0], "one ask, given the 1 s left of the 16 s wait")
                ran.assert_not_called()

    def test_a_wait_without_the_flag_keeps_its_last_flock_attempt(self) -> None:
        # Round 4: the pre-acquisition cutoff is the ownership-aware wait's alone. A slot freed during
        # the pause that crosses an ordinary --wait's deadline is still taken by the attempt after it.
        clock = [1000.0]
        descriptor = os.open(os.path.join(self.dir, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        freed: list[int] = []

        def sleep(seconds: float) -> None:
            clock[0] += seconds
            if not freed:
                os.close(descriptor)  # the holder ends during the pause
                freed.append(1)

        ran = mock.Mock(side_effect=cli.Exit(0))
        try:
            with mock.patch.object(slot.time, "monotonic", lambda: clock[0]), mock.patch.object(slot.time, "sleep", sleep), \
                    mock.patch.object(slot, "run_command", ran), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                slot.take_slot("testbox", self.dir, 1, 0, True, 1, None, ["make"], None)
        finally:
            if not freed:
                os.close(descriptor)
        self.assertEqual(caught.exception.rc, 0, "the command ran in the freed slot")
        ran.assert_called_once()

    def test_a_window_of_its_own_that_opens_while_it_waits_for_a_free_slot_refuses_it(self) -> None:
        # The admission read found the box free; every slot is held (a drain); the next ask finds it.
        descriptor = os.open(os.path.join(self.dir, "slot.1"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asked: list[int] = []

        def owed_now(_budget: float) -> str | None:
            asked.append(1)
            return None if len(asked) < 2 else "EXECUTION SLOT REFUSED testbox: OWN MEASUREMENT m-1 (fixture)"

        out = io.StringIO()
        with mock.patch.object(slot, "OWN_POLL", 0), mock.patch.object(slot, "run_command", side_effect=AssertionError("ran")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
            slot.take_slot("testbox", self.dir, 1, 0, True, 30, None, ["make"], None, owed=owed_now)
        self.assertEqual(caught.exception.rc, slot.OWN_STATUS)
        self.assertEqual(len(asked), 2)
        self.assertIn("OWN MEASUREMENT m-1", out.getvalue())
        # cmd_slot hands take_slot the ask only with the flag, and the ask reads with the budget it is given.
        read = mock.Mock(return_value=[standing("s1", "/wt/a")])
        take = mock.Mock(side_effect=cli.Exit(0))
        with self.assertRaises(cli.Exit):
            self.run_slot(["--own-checkout", "/wt/a", "--", "make"], read, take_slot=take)
        with mock.patch.object(slot, "read_registry", read):
            self.assertIsNone(take.call_args.kwargs["owed"](7.5))
        self.assertEqual(read.call_args.kwargs.get("timeout"), 7.5)
        take = mock.Mock(side_effect=cli.Exit(0))
        for flags, given in ((["--own-checkout", "/wt/a"], True), ([], False)):
            with self.subTest(flags=flags), self.assertRaises(cli.Exit):
                self.run_slot([*flags, "--", "make"], mock.Mock(return_value=[standing("s1", "/wt/a")]), take_slot=take)
            self.assertEqual(take.call_args.kwargs.get("owed") is not None, given)


class CheckBeforeOwnHold(OwnMeasurementCase):
    """THE CHECK BEFORE THE HOLD (#875): ``merge-build --recheck-only``'s command, and no other, is let past
    the worker's own window while the window's hold has not opened."""

    CHECK = ["sh", "-c", mergebuild._WRAPPER, "merge-recheck", "make check", "log", "status"]  # pyright: ignore[reportPrivateUsage]
    BUILD = [*CHECK[:3], "merge-build", *CHECK[4:]]
    MINE = standing("s1", "/wt/a", state="suspended")
    OPENED = "2026-10-12T00:01:00+00:00"

    def window(self, opened: str | None, identity: str = "m-1", **fields: Any) -> dict[str, Any]:
        return owed(identity, due_in=600, **fields) | {"hold_opened_at": opened}

    def admitted(self, *reads: Any, command: list[str] = CHECK) -> mock.Mock:
        """The take_slot call of a batch the admission let through; ``reads``: the registry's answers up to it."""
        take = mock.Mock(side_effect=cli.Exit(0))
        with self.assertRaises(cli.Exit) as caught:
            self.run_slot(["--wait-window=60", "--own-checkout", "/wt/a", "--", *command], mock.Mock(side_effect=reads), take_slot=take)
        self.assertEqual(caught.exception.rc, 0)
        return take

    def test_only_the_check_and_only_before_the_hold(self) -> None:
        pending = self.window(None)
        self.admitted([self.MINE, pending])
        for command, record, why in (
                (["make"], pending, "an ordinary batch"),
                (self.BUILD, pending, "a full dry run's build"),
                ([*self.BUILD, "o/r#7"], pending, "a merge's build"),
                (self.CHECK, self.window(self.OPENED), "the check, once the hold is open"),
                (self.CHECK, owed("m-1", due_in=600), "a window that does not record its hold's opening"),
                (self.CHECK, owed("m-1", window=False), "a measurement that is no window")):
            with self.subTest(why=why):
                rc, out = self.run_slot(["--wait-window=60", "--own-checkout", "/wt/a", "--", *command],
                                        mock.Mock(return_value=[self.MINE, record]))
                self.assertEqual(rc, slot.OWN_STATUS)
                self.assertIn("EXECUTION SLOT REFUSED testbox: OWN MEASUREMENT m-1", out)

    def test_another_workers_measurement_holds_the_check_as_before(self) -> None:
        other = self.window(None, "m-0", worker="w2")
        rc, out = self.run_slot(["--own-checkout", "/wt/a", "--", *self.CHECK], mock.Mock(return_value=[self.MINE, other]))
        self.assertEqual(rc, 1)
        self.assertIn("measurement window m-0 is open on testbox", out)
        # It waits for the other's alone: past it, its own window, assigned meanwhile, does not hold it.
        done = self.window(self.OPENED, "m-0", worker="w2", state="concluded")
        self.admitted([self.MINE, other], [self.MINE, other, self.window(None)], [self.MINE, done, self.window(None)])
        # ...unless that window's hold opened during the wait.
        rc, out = self.run_slot(["--wait-window=60", "--own-checkout", "/wt/a", "--", *self.CHECK],
                                mock.Mock(side_effect=[[self.MINE, other], [self.MINE, done, self.window(self.OPENED)]]))
        self.assertEqual(rc, slot.OWN_STATUS)
        self.assertIn("OWN MEASUREMENT m-1", out)

    def asked(self, first: list[dict[str, Any]], later: Any) -> tuple[str | None, tuple[int, Any] | None]:
        """What a check admitted on ``first`` is told of the read ``later``: by an ask in the wait for a free
        slot, and by the read with the slot in hand."""
        told: list[Any] = []
        for ask, args in (("owed", (5.0,)), ("confirm", ())):  # each from its own admission: no ask teaches the other
            asks = self.admitted(first).call_args.kwargs
            with mock.patch.object(slot, "read_registry", return_value=later):
                told.append(asks[ask](*args))
        return told[0], told[1]

    def test_a_hold_that_opened_while_the_check_waited_for_a_slot_refuses_it(self) -> None:
        """Every order in which the worker's own hold can open and end between two reads."""
        pending, opened = self.window(None), self.window(self.OPENED)
        gone = self.window(None, state="concluded")
        for first, later, why in (
                ([self.MINE, pending], [self.MINE, opened], "the window it was let past"),
                ([self.MINE], [self.MINE, opened], "one assigned after it queued"),
                ([self.MINE, pending], [self.MINE, gone, self.window(self.OPENED, "m-2")], "one that replaced it"),
                ([self.MINE, pending], [self.MINE | {"state": "concluded"}, opened], "its own, the standing record concluded"),
                ([self.MINE], [self.MINE, owed("m-1", window=False)], "one whose record does not say")):
            with self.subTest(why=why):
                line, stop = self.asked(first, later)
                assert line is not None and stop is not None
                self.assertIn("OWN MEASUREMENT m-", line)
                self.assertEqual(stop, (slot.OWN_STATUS, (line,)))
        for first, later, why in (
                ([self.MINE, pending], [self.MINE, pending], "still unopened"),
                ([self.MINE], [self.MINE, pending], "assigned after it queued, unopened"),
                ([self.MINE], [self.MINE], "no measurement"),
                ([self.MINE], [self.MINE, self.window(self.OPENED, "m-0", worker="w2")], "another's: its drain waits, as for any batch")):
            with self.subTest(why=why):
                self.assertEqual(self.asked(first, later), (None, None))

    def test_a_check_whose_last_read_fails_does_not_start_and_no_other_batch_makes_it(self) -> None:
        self.assertEqual(self.asked([self.MINE], Unread(4, ("unread",), "fixture")), (None, (4, ("unread",))))
        self.assertIsNone(self.admitted([self.MINE], command=["make"]).call_args.kwargs["confirm"])

    def test_the_last_read_is_made_with_the_slot_in_hand_and_gives_it_back(self) -> None:
        path = os.path.join(self.dir, "slot.1")

        def held() -> bool | None:
            return slot._is_held(path)  # pyright: ignore[reportPrivateUsage]

        for answer, status in (((slot.OWN_STATUS, ("the hold is open",)), slot.OWN_STATUS), (None, 0)):
            with self.subTest(answer=answer):
                seen: list[bool | None] = []

                def confirm() -> tuple[int, tuple[str, ...]] | None:
                    seen.append(held())
                    return answer

                ran, out = mock.Mock(side_effect=cli.Exit(0)), io.StringIO()
                with mock.patch.object(slot, "run_command", ran), contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                    slot.take_slot("testbox", self.dir, 1, 0, True, 5, None, ["make"], None, confirm=confirm)
                self.assertEqual(caught.exception.rc, status)
                self.assertEqual(seen, [True], "no hold can have every slot while it is read")
                if answer is not None:
                    ran.assert_not_called()
                    self.assertIn("the hold is open", out.getvalue())
                    self.assertFalse(held(), "the slot is given back")


class RegistryUnread(unittest.TestCase):
    """An anchor that does not answer refuses at once, and says why a fresh wake may need a retry
    (ludics-lite#617): the box's sshd answers before its own ssh to the anchor does."""

    def test_an_unreachable_anchor_refuses_at_once_naming_the_wake_leg(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_ANCHOR": "far-anchor"}, host="testbox")
        reads = mock.Mock(return_value=Done(UNREACHABLE, ""))
        with mock.patch.object(slot, "listing", reads):
            unread = read_registry(cfg, "testbox")
        self.assertEqual(reads.call_count, 1)  # no retry inside the slot: the caller decides
        assert isinstance(unread, Unread)
        self.assertEqual(unread.rc, 4)
        self.assertEqual(unread.lines[0], "EXECUTION SLOT UNREACHABLE far-anchor: registry unread, no slot taken")
        self.assertEqual(len(unread.lines), 2)
        self.assertTrue(unread.lines[1].startswith("EXECUTION SLOT UNREACHABLE far-anchor: a box woken in the"
                                                   " last few minutes may only need its ssh to far-anchor"))
        self.assertIn("retry", unread.lines[1])
        self.assertIn("wake-lab.sh --wait", unread.lines[1])
        # ...qualified: wake-lab asks a native-Linux or macOS box's leg and never a WSL guest's.
        self.assertIn("(on a native-Linux or macOS box, ", unread.lines[1])
        # ...and naming this anchor, since wake-lab's own default would ask a different one.
        self.assertIn("WAKE_LAB_ANCHOR=far-anchor wake-lab.sh --wait testbox waits", unread.lines[1])

    def test_the_wake_command_is_offered_only_for_an_anchor_wake_lab_accepts(self) -> None:
        for anchor in ("mac-studio", "me@hub.lan", "192.0.2.1"):
            self.assertIn(f"WAKE_LAB_ANCHOR={anchor} wake-lab.sh --wait testbox waits",
                          unreachable_lines(anchor, "testbox")[1])
        for anchor in ("2001:db8::1", "fe80::1%eth0", "-oProxyCommand=x", "a b"):
            retry = unreachable_lines(anchor, "testbox")[1]
            self.assertNotIn("wake-lab", retry)
            self.assertIn("retry in a minute, once its route to the anchor is up", retry)
            self.assertEqual(unreachable_lines(anchor, "testbox")[0],
                             f"EXECUTION SLOT UNREACHABLE {anchor}: registry unread, no slot taken")

    def test_an_anchor_whose_name_ssh_refused_is_named_with_the_reason_and_the_retry(self) -> None:
        refused = Done(255, "", unresolved="Could not resolve hostname hub: Name or service not known")
        first, retry = unreachable_lines("hub", "testbox", unread=refused)
        self.assertTrue(first.startswith("EXECUTION SLOT UNRESOLVED hub: registry unread, no slot taken (ssh: Could not"), first)
        self.assertTrue(retry.startswith("EXECUTION SLOT UNRESOLVED hub: a box woken in the last few minutes may only"), retry)

    def test_the_wake_command_quotes_the_box_and_keeps_the_placeholder_without_a_fleet_name(self) -> None:
        self.assertIn("wake-lab.sh --wait 'a b' waits", unreachable_lines("hub", "a b")[1])
        self.assertIn("wake-lab.sh --wait <box> waits", unreachable_lines("hub", "")[1])

    TEMPORARY = Done(UNREACHABLE, "", lookup_failed=True)  # "Temporary failure in name resolution"
    DOWN = "EXECUTION SLOT UNREACHABLE hub: registry unread, no slot taken"

    def admitted(self, answers: Callable[[int], Done], *flags: str, late: float = 0, **env: str) -> tuple[int, list[str], str, list[float]]:
        """A batch whose admission read number n gets ``answers(n)``, each read taking a second of a clock
        that its sleeps move, each ``late`` (a stalled read, 124, takes all it may): its status (0: it went on to a slot), its stdout's lines, its stderr, its sleeps."""
        now, reads, slept = [1000.0], [0], list[float]()
        with tempfile.TemporaryDirectory() as state:
            cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {
                "FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_ANCHOR": "hub", "FLEET_SLOT_STATE": state},
                host="testbox")

            def listing(*_: Any, timeout: float | None = None, owned: bool = False) -> Done:
                reads[0] += 1
                answer = answers(reads[0])
                took = 1.0 if answer.rc != 124 else timeout or self.fail("a stalled read has no bound")
                self.assertEqual(timeout, None if reads[0] == 1 else 1060 - now[0], "what is left of the minute")
                self.assertTrue(owned or timeout is None, "a read under a bound is this process's to end")
                now[0] += took
                return answer

            def sleep(seconds: float) -> None:
                self.assertEqual(os.listdir(state), [], "nothing is held or queued for meanwhile")
                slept.append(seconds)
                now[0] += seconds + late

            out, err = io.StringIO(), io.StringIO()
            # The graces are settled by a child process, whose timed wait may call the same ``time.sleep``.
            outside = {k: v for k, v in os.environ.items() if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD")} | env
            with mock.patch.dict(os.environ, outside, clear=True), mock.patch.object(slot, "listing", listing), mock.patch.object(slot, "registry_source"), \
                    mock.patch.object(slot, "release_waiter"), \
                    mock.patch.object(slot, "settle_graces"), \
                    mock.patch.object(slot, "take_slot", side_effect=cli.Exit(0)), \
                    mock.patch.object(slot.time, "sleep", sleep), mock.patch.object(slot.time, "monotonic", lambda: now[0]), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    status = slot.cmd_slot(cfg, [*flags, "--", "true"])
                except cli.Exit as exc:
                    status = exc.rc
        if not late:
            self.assertEqual(len(slept), reads[0] - 1)
        return status, out.getvalue().splitlines(), err.getvalue(), slept

    def test_a_failed_lookup_is_asked_again_and_the_batch_goes_on(self) -> None:
        refused = Done(UNREACHABLE, "", unresolved="Could not resolve hostname hub: why", lookup_failed=True)
        for failed in (self.TEMPORARY, refused):
            for flags in ((), ("--wait-window",)):
                with self.subTest(failed=failed, flags=flags):
                    status, out, err, slept = self.admitted(lambda n: failed if n < 3 else Done(0, "[]"), *flags)
                    self.assertEqual((status, out, slept), (0, [], [slot.LOOKUP_POLL] * 2))
                    self.assertEqual(err, "EXECUTION SLOT testbox: no address was found for the name of the anchor hub;"
                                          " asking again for up to 60s\n")

    def test_a_lookup_that_goes_on_failing_is_refused_as_before_and_says_how_long_it_tried(self) -> None:
        status, out, _, slept = self.admitted(lambda _: self.TEMPORARY)
        self.assertEqual((status, out[0], len(out)), (4, self.DOWN, 3))
        self.assertEqual(out[2], "EXECUTION SLOT testbox: tried for 56s (6 reads), since no address was found for the name"
                                 " of the anchor hub")
        self.assertEqual(slept, [slot.LOOKUP_POLL] * 5)

    def test_a_read_that_stalls_after_a_failed_lookup_ends_with_the_minute(self) -> None:
        status, out, _, slept = self.admitted(lambda n: self.TEMPORARY if n == 1 else Done(124, "timed out"))
        self.assertEqual((status, slept), (4, [slot.LOOKUP_POLL]))
        self.assertIn("tried for 60s (2 reads)", out[-1])

    def test_a_pause_that_ends_late_leaves_the_next_read_what_is_left_and_none_past_the_bound(self) -> None:
        # The first read and the pause take 11 s. Woken at the bound or past it: no read. A sixteenth before it: that.
        for late, reads, tried in ((49, 1, "tried for 60s (1 read)"), (60, 1, "tried for 71s (1 read)"),
                                   (48.9375, 2, "tried for 60s (2 reads)")):
            with self.subTest(late=late):
                asked: list[int] = []

                def answer(n: int) -> Done:
                    asked.append(n)
                    return self.TEMPORARY if n == 1 else Done(124, "timed out")

                status, out, _, slept = self.admitted(answer, late=late)
                self.assertEqual((status, len(asked), slept), (4, reads, [slot.LOOKUP_POLL]))
                self.assertIn(tried, out[-1])

    def test_inside_a_measurements_hold_it_is_asked_once(self) -> None:
        status, out, err, slept = self.admitted(lambda _: self.TEMPORARY, FLEET_MEASUREMENT_HELD="testbox m1")
        self.assertEqual((status, out[0], len(out), err, slept), (4, self.DOWN, 2, "", []))

    def test_an_answer_about_anything_else_ends_the_retry_at_once(self) -> None:
        down, failed = Done(UNREACHABLE, "", past_name=True), Done(1, "registry error")
        refusal = "EXECUTION SLOT REFUSED testbox: the anchor's registry could not be read"
        for answer, last in ((down, None), (failed, refusal)):
            with self.subTest(answer=answer):
                status, out, err, slept = self.admitted(lambda _: answer)
                self.assertEqual((status, err, slept), (4, "", []))
                self.assertNotIn("tried for", "".join(out))
                status, again, _, slept = self.admitted(lambda n: self.TEMPORARY if n == 1 else answer)
                self.assertEqual((status, slept), (4, [slot.LOOKUP_POLL]))
                self.assertEqual(again[:-1], out)
                self.assertIn("tried for 12s (2 reads)", again[-1])
                self.assertEqual(out[0], last or self.DOWN)

    def test_a_far_side_failure_is_not_given_the_wake_hint(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_ANCHOR": "far-anchor"}, host="testbox")
        with mock.patch.object(slot, "listing", mock.Mock(return_value=Done(1, ""))):
            unread = read_registry(cfg, "testbox")
        assert isinstance(unread, Unread)
        self.assertEqual(unread.lines, ("EXECUTION SLOT REFUSED testbox: the anchor's registry could not be read",))

    def test_a_registry_the_anchor_could_not_read_is_exit_4_and_never_a_busy_slots(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {
            "FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": "/nonexistent"}, host="testbox")
        for answer, why in ((Done(1, "registry error"), "could not be read"), (Done(0, "torn {"), "did not parse")):
            out = io.StringIO()
            with self.subTest(why=why), mock.patch.object(slot, "listing", return_value=answer), \
                    mock.patch.object(slot, "registry_source"), contextlib.redirect_stdout(out):
                self.assertEqual(slot.cmd_slot(cfg, ["--", "true"]), 4)
                self.assertEqual(out.getvalue().splitlines(), [f"EXECUTION SLOT REFUSED testbox: the anchor's registry {why}",
                                                               *(["registry error"] if answer.rc else [])])


CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


# As polkit's agent does, the inhibitor opens the terminal itself, whatever its standard streams are, and
# changes its mode before it asks. Without a terminal it is refused, or with STUB_GRANT runs its command.
TTY_INHIBITOR = """#!/bin/sh
echo $$ > "$STUB_PID"
if (: </dev/tty) 2>/dev/null; then
  stty -echo </dev/tty
  echo "asked on the caller's terminal"; exit 1
fi
[ -n "${STUB_GRANT:-}" ] || { echo "Access denied (stub)"; exit 1; }
while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""

# Takes its stdin as the controlling terminal and runs a command in the terminal's foreground group
# ("fg") or in a background one ("bg"), as an agent tool's pty does. A command the kernel stopped is
# reported and ended rather than waited for.
ON_TERMINAL = """
import fcntl, os, signal, subprocess, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
signal.signal(signal.SIGTTOU, signal.SIG_DFL)
child = subprocess.Popen(sys.argv[2:], process_group=0 if sys.argv[1] == "bg" else None)
print("pid", child.pid, flush=True)
_, status = os.waitpid(child.pid, os.WUNTRACED)
if os.WIFSTOPPED(status):
    print("STOPPED by", signal.Signals(os.WSTOPSIG(status)).name, file=sys.stderr, flush=True)
    child.kill()
    sys.exit(99)
sys.exit(os.waitstatus_to_exitcode(status) & 255)
"""


class GuardUnderATerminal(unittest.TestCase):
    """THE GUARD's helper under a caller with a controlling terminal (ludics#2140)."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-guard-tty."))
        self.addCleanup(shutil.rmtree, self.dir)
        self.helper = os.path.join(self.dir, "helper.pid")
        self.inhibitor = os.path.join(self.dir, "inhibitor")
        with open(self.inhibitor, "w", encoding="utf-8") as stub:
            stub.write(TTY_INHIBITOR)
        os.chmod(self.inhibitor, 0o755)

    def start(self, group: str, *command: str, grant: bool = False) -> subprocess.Popen[str]:
        """`execution slot -- <command>` on a pseudo-terminal, against a registry and slots of its own."""
        master, terminal = os.openpty()
        self.addCleanup(os.close, master)
        env = {k: v for k, v in os.environ.items() if not k.startswith("FLEET_")}
        env |= {"FLEET_ANCHOR": "local", "FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox",
                "ISSUE_WAVE_STATE": os.path.join(self.dir, "state"), "FLEET_SLOT_STATE": os.path.join(self.dir, "slots"),
                "FLEET_SYSTEMD_INHIBIT": self.inhibitor, "STUB_PID": self.helper, "STUB_GRANT": "1" if grant else ""}
        shim = os.path.join(CHECKOUT, "issue-wave", "scripts", "fleet-worker.sh")
        try:
            run = subprocess.Popen(
                [os.path.join(CHECKOUT, "scripts", "py"), "-c", ON_TERMINAL, group, shim, "execution", "slot", "--deadline", "60",
                 "--", *command],
                stdin=terminal, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, start_new_session=True)
        finally:
            os.close(terminal)
        self.addCleanup(run.communicate)
        self.addCleanup(run.kill)
        return run

    def helper_pid(self) -> int:
        with open(self.helper, encoding="utf-8") as recorded:
            return int(recorded.read())

    def assert_released(self) -> None:
        pid, until = self.helper_pid(), time.monotonic() + 10
        while running_pid(pid):
            if time.monotonic() > until:
                os.kill(pid, signal.SIGKILL)
                self.fail("the guard's helper outlived its slot, which keeps a box awake")
            time.sleep(0.05)

    def test_a_refused_inhibitor_never_reaches_the_terminal_and_the_command_runs(self) -> None:
        for group in ("fg", "bg"):
            with self.subTest(group=group):
                out, err = self.start(group, "echo", "ran").communicate(timeout=60)
                self.assertIn("WARNING: running WITHOUT a sleep inhibitor", err)
                self.assertIn("refused: Access denied (stub)", err)
                self.assertEqual(out.splitlines()[1:], ["ran"])

    def test_the_guard_is_released_when_the_command_ends(self) -> None:
        run = self.start("bg", "sh", "-c", 'kill -0 "$(cat "$STUB_PID")" && echo guarded; exit 3', grant=True)
        out, err = run.communicate(timeout=60)
        self.assertIn("sleep:idle block inhibitor held for:", err)
        self.assertEqual((out.splitlines()[1:], run.returncode), (["guarded"], 3))
        self.assert_released()

    def test_the_guard_is_released_when_the_slot_or_its_whole_group_is_killed(self) -> None:
        # The helper is in neither the killed process nor the killed group: the lifetime pipe ends it.
        for kill in (os.kill, os.killpg):
            with self.subTest(kill=kill.__name__):
                run = self.start("bg", "sleep", "30", grant=True)
                assert run.stdout is not None
                slot_pid = int(run.stdout.readline().removeprefix("pid "))
                # Only once the guardian knows the command's group does it end that group: the slot
                # writes the deadline's end into its holder record after telling it.
                record, until = os.path.join(self.dir, "slots", "testbox", "slot.1"), time.monotonic() + 30
                while (holder := read_holder(record)) is None or holder.pid != slot_pid or holder.expires is None:
                    self.assertLess(time.monotonic(), until, "the command never started")
                    time.sleep(0.05)
                self.assertTrue(running_pid(self.helper_pid()))
                kill(slot_pid, signal.SIGKILL)
                self.assert_released()


class ShortLane(unittest.TestCase):
    """THE SHORT LANE (ludics#1749): one slot only a batch declaring --short takes, on real flocks."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-lane."))
        self.addCleanup(shutil.rmtree, self.dir)

    def hold(self, *indices: int) -> None:
        for index in indices:
            descriptor = os.open(os.path.join(self.dir, f"slot.{index}"), os.O_CREAT | os.O_RDWR, 0o644)
            self.addCleanup(os.close, descriptor)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            record_holder(descriptor, ["leg", str(index)], 86400)

    def waiter(self, pid: int, order: list[int], queued: float) -> None:
        plant_waiter(self, self.dir, pid, order, queued)

    def take(self, cap: int, short: bool, cpu: bool = True, tokens: int = 0,
             reservation: slot.Reservation | None = None, keep: bool = False,
             shared: bool = False) -> tuple[int, str, str]:
        """One take; the slot it took stays held only with ``keep`` (its descriptor, which the command
        would have inherited, is otherwise closed)."""
        out, err = io.StringIO(), io.StringIO()
        lane = slot.lane_slot(cap, tokens, reservation, shared)
        taken: list[int] = []  # the descriptor a take leaves open for its command: the one made inheritable

        def inheritable(descriptor: int, _: bool) -> None:
            taken.append(descriptor)

        with mock.patch.object(slot, "run_command", mock.Mock(side_effect=cli.Exit(0))), \
                mock.patch.object(os, "set_inheritable", inheritable), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught:
            slot.take_slot("testbox", self.dir, cap, tokens, cpu, 0, None, ["make"], 1800 if short else None,
                           reservation=reservation, lane=lane, short=short, cpu_on_tokens=shared)
        for descriptor in taken:
            if keep:
                self.addCleanup(os.close, descriptor)
            else:
                with contextlib.suppress(OSError):
                    os.close(descriptor)
        return caught.exception.rc, out.getvalue(), err.getvalue()

    def test_where_the_lane_is(self) -> None:
        loop = slot.Reservation(4, "w-cc-slot-testbox-1", False)
        self.assertEqual([slot.lane_slot(cap, 0, None) for cap in (1, 2, 3, 4, 6)], [None, 2, 2, 3, 5])
        self.assertEqual(slot.lane_slot(4, 0, loop), 3, "the lane stays put beside the loop's slot")
        self.assertIsNone(slot.lane_slot(2, 0, slot.Reservation(2, "w-cc-slot-testbox-1", False)),
                          "a box of two under a reservation keeps its one other slot for every batch")
        # Where tokens bind, a lane past them yields to an ordinary --cpu batch's only slot (#1750).
        self.assertEqual([slot.lane_slot(4, tokens, None) for tokens in (1, 2, 3, 4)], [3, 3, 3, 3])
        self.assertEqual([slot.lane_slot(4, tokens, loop) for tokens in (1, 2, 3, 4)], [3, None, 3, 3])
        self.assertIsNone(slot.lane_slot(2, 1, None))

    def test_orders(self) -> None:
        order = slot.slot_order
        self.assertEqual(order(3, 0, True, None, 2, False), [1, 3])
        self.assertEqual(order(3, 0, True, None, 2, True), [2, 1, 3])
        # Tokens bind (2 of 4): the lane is slot 3, past them; no GPU batch reaches it.
        # No --cpu batch reaches a token (#1750).
        self.assertEqual(order(4, 2, True, None, 3, False), [4])
        self.assertEqual(order(4, 2, True, None, 3, True), [3, 4])
        self.assertEqual(order(4, 2, False, None, 3, True), [1, 2])
        # A lane that is a token (2 of 3) leaves token 1 to ordinary GPU batches.
        self.assertEqual(order(3, 2, False, None, 2, False), [1])
        self.assertEqual(order(3, 2, False, None, 2, True), [2, 1])
        self.assertEqual(order(3, 2, True, None, 2, True), [3])
        loop = slot.Reservation(4, "w-cc-slot-testbox-1", False)
        self.assertEqual(order(4, 0, True, loop, 3, False), [1, 2])
        self.assertEqual(order(4, 0, True, loop, 3, True), [3, 1, 2])
        self.assertEqual(order(4, 2, True, loop, slot.lane_slot(4, 2, loop), False), [3])
        self.assertEqual(order(4, 0, True, slot.Reservation(4, "w-cc-slot-testbox-1", True), 3, False), [4])

    def test_long_holders_keep_the_lane_for_a_short_batch_and_an_ordinary_one_is_refused_naming_it(self) -> None:
        self.hold(1, 3)
        for cpu in (True, False):
            with self.subTest(cpu=cpu):
                rc, out, _ = self.take(3, short=False, cpu=cpu)
                self.assertEqual(rc, 1, "slot 2 is unheld, and no ordinary batch's")
                self.assertIn("REFUSED testbox: all 2 run-time correctness slots an ordinary batch may take (1, 3 of 3)"
                              " busy after 0s; slot 2 of 3 is the short-batch lane, which only a batch declaring --short"
                              f" (bounded {slot.SHORT_BOUND}s) takes; holders: slot 1:", out)
        rc, _, err = self.take(3, short=True)
        self.assertEqual(rc, 0)
        self.assertIn("EXECUTION SLOT testbox: slot 2 of 3, the short-batch lane, held for: make", err)

    def test_a_short_batch_prefers_the_lane_and_takes_an_ordinary_slot_when_the_lane_is_busy(self) -> None:
        rc, _, err = self.take(3, short=True, keep=True)
        self.assertEqual(rc, 0)
        self.assertIn("slot 2 of 3, the short-batch lane, held for", err)
        rc, _, err = self.take(3, short=True)
        self.assertEqual(rc, 0)
        self.assertIn("slot 1 of 3 held for", err)

    def test_a_short_batch_with_every_slot_busy_says_the_lane_was_busy_too(self) -> None:
        self.hold(1, 2, 3)
        rc, out, _ = self.take(3, short=True)
        self.assertEqual(rc, 1)
        self.assertIn("all 3 run-time correctness slots busy after 0s, the short-batch lane (slot 2) included; holders:", out)

    def test_a_lane_allotted_to_a_short_waiter_ahead_is_not_promised_to_a_newcomer(self) -> None:
        self.hold(1, 3)
        self.waiter(999999, [2, 1, 3], time.monotonic() - 60)
        rc, out, _ = self.take(3, short=True)
        self.assertEqual(rc, 1, "the lane is the waiter's ahead")
        self.assertIn("the short-batch lane (slot 2) included", out)
        self.assertIn("1 waiting batch(es) ahead of this one in the slot queue", out)
        self.assertNotIn("would have run", out)

    def test_a_waiting_ordinary_batch_publishes_an_order_without_the_lane(self) -> None:
        # A real wait's own record (WaitingRecord.queue), read while take_slot waits in a thread.
        self.hold(1, 3)
        published: list[Any] = []

        def waiting() -> None:
            with mock.patch.object(slot, "run_command", mock.Mock(side_effect=cli.Exit(0))), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.suppress(cli.Exit):
                slot.take_slot("testbox", self.dir, 3, 0, True, 4, None, ["make"], None, lane=2, short=False)

        thread = threading.Thread(target=waiting)
        thread.start()
        self.addCleanup(thread.join)
        record = os.path.join(self.dir, f"waiting.{os.getpid()}")
        for _ in range(60):
            data = slotrecord.read_object(record) if os.path.exists(record) else None
            if data is not None and "order" in data:
                published.append(data["order"])
                break
            time.sleep(0.05)
        thread.join()
        self.assertEqual(published, [[1, 3]], "the lane is never in an ordinary waiter's order")

    def test_an_ordinary_waiter_ahead_never_holds_back_the_lane(self) -> None:
        # Its published order names no lane (as above), so THE QUEUE allots it slot 1, not slot 2.
        self.hold(3)
        self.waiter(999999, [1, 3], time.monotonic() - 60)
        rc, _, err = self.take(3, short=True, keep=True)
        self.assertEqual(rc, 0)
        self.assertIn("slot 2 of 3, the short-batch lane, held for", err)
        rc, _, _ = self.take(3, short=False)
        self.assertEqual(rc, 1, "the freed ordinary slot 1 is the waiter's ahead")

    def test_a_box_of_one_has_no_lane(self) -> None:
        for short in (False, True):
            with self.subTest(short=short):
                rc, _, err = self.take(1, short=short)
                self.assertEqual(rc, 0)
                self.assertIn("slot 1 of 1 held for", err)
                self.assertNotIn("lane", err)
        self.hold(1)
        rc, out, _ = self.take(1, short=True)
        self.assertIn("all 1 run-time correctness slots busy after 0s; testbox has no short-batch lane (1 slot)", out)
        rc, out, _ = self.take(1, short=False)
        self.assertNotIn("lane", out)

    def test_a_box_of_two_under_a_reservation_has_no_lane(self) -> None:
        loop = slot.Reservation(2, "w-cc-slot-testbox-1", False)
        rc, _, err = self.take(2, short=False, reservation=loop)
        self.assertIn("slot 1 of 2 held for", err)
        self.hold(1)
        rc, out, _ = self.take(2, short=True, reservation=loop)
        self.assertEqual(rc, 1)
        self.assertIn("all 1 run-time correctness slots busy after 0s (slot 2 of 2 is reserved for the integration loop by"
                      " w-cc-slot-testbox-1); testbox has no short-batch lane (2 slots, one reserved for the integration"
                      " loop)", out)

    def test_beside_the_loops_reservation_the_lane_is_the_slot_below_it(self) -> None:
        loop = slot.Reservation(4, "w-cc-slot-testbox-1", False)
        self.hold(1, 2)
        rc, out, _ = self.take(4, short=False, reservation=loop)
        self.assertEqual(rc, 1)
        self.assertIn("all 2 run-time correctness slots an ordinary batch may take (1, 2 of 4) busy after 0s (slot 4 of 4"
                      " is reserved for the integration loop by w-cc-slot-testbox-1); slot 3 of 4 is the short-batch lane",
                      out)
        rc, _, err = self.take(4, short=True, reservation=loop)
        self.assertIn("slot 3 of 4, the short-batch lane, held for", err)

    def test_tokens(self) -> None:
        # rog-nv-linux's shape: 4 slots, 2 GPU tokens; the lane, slot 3, is no token.
        self.hold(1, 2)
        rc, out, _ = self.take(4, short=True, cpu=False, tokens=2)
        self.assertEqual(rc, 1, "a GPU batch never takes the CPU lane")
        self.assertIn("all 2 GPU tokens (slots 1-2 of 4) busy after 0s; a batch that holds no GPU declares --cpu;"
                      " the short-batch lane, slot 3 of 4, is no GPU token: a short batch that holds no GPU declares"
                      " --cpu", out)
        rc, out, _ = self.take(4, short=False, cpu=False, tokens=2)
        self.assertNotIn("lane", out, "the lane was never an ordinary GPU batch's slot")
        rc, _, err = self.take(4, short=True, tokens=2)
        self.assertIn("slot 3 of 4, the short-batch lane, held for", err)

    def test_a_cpu_batch_waits_beside_free_tokens(self) -> None:
        # ludics#1750: on rog-nv-linux's shape a --cpu batch fell back into a free token.
        tokens = "; slots 1-2 are GPU tokens, which no --cpu batch takes; holders"
        self.hold(4)
        rc, out, _ = self.take(4, short=False, tokens=2)
        self.assertEqual(rc, 1, "slots 1-3 are free, and none is an ordinary --cpu batch's")
        self.assertIn("all 1 run-time correctness slots an ordinary --cpu batch may take (4 of 4) busy after 0s; slot 3"
                      f" of 4 is the short-batch lane, which only a batch declaring --short (bounded {slot.SHORT_BOUND}s)"
                      f" takes{tokens}", out)
        self.hold(3)
        rc, out, _ = self.take(4, short=True, tokens=2)
        self.assertEqual(rc, 1)
        self.assertIn("all 2 run-time correctness slots a --cpu batch may take (3, 4 of 4) busy after 0s, the short-batch"
                      f" lane (slot 3) included{tokens}", out)
        rc, _, err = self.take(4, short=False, cpu=False, tokens=2)
        self.assertIn("slot 1 of 4, GPU token 1 of 2 held for", err)

    # THE SHARED TOKENS (ludics#1981): tuf-amd-linux's shape, 5 slots and 3 tokens.
    def shared_take(self, root: str, cpu: bool, short: bool = False, cap: int = 5, tokens: int = 3,
                    shared: bool = True) -> tuple[int, str]:
        """One take on that shape, or another, under ``root``, kept: the slot it got (0 when refused) and what it said."""
        with mock.patch.object(self, "dir", root):
            rc, out, err = self.take(cap, short=short, cpu=cpu, tokens=tokens, keep=True, shared=shared)
        got = re.search(rf": slot (\d) of {cap}", err)
        self.assertEqual(rc, 0 if got else 1)
        return (int(got[1]) if got else 0), out + err

    def test_shared_tokens_carry_four_long_batches_of_any_mix_and_three_on_the_gpu(self) -> None:
        self.any_mix("tuf-amd-linux", 5, 3)

    def test_shared_tokens_carry_three_long_batches_of_any_mix_and_two_on_the_gpu(self) -> None:
        self.any_mix("rog-nv-linux", 4, 2)  # ludics#2018

    def any_mix(self, box: str, cap: int, tokens: int) -> None:
        """Every mix of ``cap - 1`` long batches on ``box`` under the site's defaults, and a short one beside them."""
        site = load_config("/x/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        self.assertEqual((box_correctness_slots(site, box), box_gpu_tokens(site, box)), (cap, tokens))
        shared = box_cpu_on_tokens(site, box)

        def got(root: str, cpu: bool, short: bool = False) -> int:
            return self.shared_take(root, cpu, short, cap, tokens, shared)[0]

        for mix in itertools.product((True, False), repeat=cap - 1):
            with self.subTest(cpu=mix):
                root = tempfile.mkdtemp(dir=self.dir)
                took = [got(root, cpu) for cpu in mix]
                on_gpu = [index for index, cpu in zip(took, mix) if not cpu and index]
                self.assertEqual(len(on_gpu), min(tokens, mix.count(False)), "a GPU batch past the tokens is refused, no other batch is")
                self.assertTrue(set(on_gpu) <= set(range(1, tokens + 1)))
                self.assertEqual(len([index for index in took if index]), cap - 1 if any(mix) else tokens)
                self.assertNotIn(cap - 1, took, "the lane is no long batch's")
                self.assertEqual(got(root, True, short=True), cap - 1, "a --short batch runs beside them")
                if any(mix):
                    self.assertEqual(got(root, False), 0)

    def test_shared_tokens_come_after_the_slots_past_them_and_the_refusal_counts_them(self) -> None:
        self.assertEqual([self.shared_take(self.dir, True)[0] for _ in range(4)], [5, 3, 2, 1])
        _, said = self.shared_take(self.dir, True)
        self.assertIn("all 4 run-time correctness slots an ordinary --cpu batch may take (1, 2, 3, 5 of 5) busy after 0s;"
                      f" slot 4 of 5 is the short-batch lane, which only a batch declaring --short (bounded {slot.SHORT_BOUND}s)"
                      " takes; holders", said)
        _, said = self.shared_take(self.dir, False)
        self.assertIn("all 3 GPU tokens (slots 1-3 of 5) busy after 0s", said)

    def test_shared_tokens_beside_the_loops_reservation_keep_the_lane(self) -> None:
        loop = slot.Reservation(5, "w-cc-slot-testbox-1", False)
        lane = slot.lane_slot(5, 3, loop, True)
        self.assertEqual(lane, 4)
        self.assertEqual(slot.slot_order(5, 3, True, loop, lane, False, True), [3, 2, 1])
        self.assertEqual(slot.slot_order(5, 3, True, loop, lane, True, True), [4, 3, 2, 1])
        self.assertEqual(slot.slot_order(5, 3, False, loop, lane, False, True), [1, 2, 3])
        # The reserved slot the only one past the tokens: a --cpu batch still has the tokens.
        self.assertEqual(slot.reserved_slot("testbox", 4, 3, True, [reservation_record()], "", True),
                         slot.Reservation(4, "w-cc-slot-testbox-1", False))

    def test_a_gpu_batch_nested_in_a_cpu_one_is_judged_by_the_slot_that_one_got(self) -> None:
        # By the slot's index alone, on purpose: in slots 1-3 the enclosing batch already counts against
        # the three, so the nested one adds none; past them it would, and is refused.
        for before, index, kind in ((0, 5, "cpu"), (1, 3, "gpu"), (3, 1, "gpu")):
            root = tempfile.mkdtemp(dir=self.dir)
            with self.subTest(slot=index), mock.patch.dict(os.environ):
                for _ in range(before):
                    self.shared_take(root, True)
                self.assertEqual(self.shared_take(root, True)[0], index)
                marker = os.environ["FLEET_SLOT_HELD"]
                self.assertEqual(marker, f"testbox {index} 5 {kind}")
                with contextlib.redirect_stderr(io.StringIO()):
                    judged = slot.judge_nested("testbox", root, 5, 3, False, marker, ["hip"])
                self.assertIsInstance(judged, slot.Refused if kind == "cpu" else slot.Inside)
        root = tempfile.mkdtemp(dir=self.dir)
        with mock.patch.dict(os.environ):
            self.assertEqual(self.shared_take(root, True, short=True)[0], 4)
            with contextlib.redirect_stderr(io.StringIO()):
                judged = slot.judge_nested("testbox", root, 5, 3, False, os.environ["FLEET_SLOT_HELD"], ["hip"])
            self.assertIsInstance(judged, slot.Refused)

    def test_beside_the_loops_reservation_the_lane_yields_to_cpu_batches_where_tokens_bind(self) -> None:
        loop = slot.Reservation(4, "w-cc-slot-testbox-1", False)
        rc, _, err = self.take(4, short=False, tokens=2, reservation=loop)
        self.assertIn("slot 3 of 4 held for", err)
        self.hold(3)
        rc, out, _ = self.take(4, short=True, tokens=2, reservation=loop)
        self.assertEqual(rc, 1)
        self.assertIn("all 1 run-time correctness slots a --cpu batch may take (3 of 4) busy after 0s (slot 4 of 4 is"
                      " reserved for the integration loop by w-cc-slot-testbox-1); testbox has no short-batch lane (4"
                      " slots, 2 of them GPU tokens, one reserved for the integration loop); slots 1-2 are GPU tokens",
                      out)

    def test_a_short_cpu_batch_is_told_a_lane_that_is_a_token_is_not_its(self) -> None:
        self.hold(3)
        rc, out, _ = self.take(3, short=True, tokens=2)
        self.assertEqual(rc, 1)
        self.assertIn("a --cpu batch may take (3 of 3) busy after 0s; the short-batch lane, slot 2 of 3, is a GPU token;"
                      " slots 1-2 are GPU tokens, which no --cpu batch takes", out)

    def test_a_lane_that_is_a_token_leaves_token_one_to_ordinary_gpu_batches(self) -> None:
        self.hold(1)
        rc, out, _ = self.take(3, short=False, cpu=False, tokens=2)
        self.assertEqual(rc, 1)
        self.assertIn("all 1 GPU tokens an ordinary batch may take (slots 1 of 3) busy after 0s; a batch that holds no GPU"
                      " declares --cpu; slot 2 of 3 is the short-batch lane", out)
        rc, _, err = self.take(3, short=True, cpu=False, tokens=2)
        self.assertIn("slot 2 of 3, GPU token 2 of 2, the short-batch lane, held for", err)

    def test_the_holder_record_carries_the_class_at_the_take_and_at_its_command_start(self) -> None:
        # Each acquisition in a directory of its own (a take's lock outlives the stub); the record read
        # when run_command is called (the take's write) and after on_start (counting's rewrite).
        for short, busy, index, want in ((True, (), 2, (True, True)), (True, (2,), 1, (True, False)),
                                         (False, (), 1, (False, False))):
            with self.subTest(short=short, busy=busy):
                directory = tempfile.mkdtemp(dir=self.dir)
                for held in busy:
                    descriptor = os.open(os.path.join(directory, f"slot.{held}"), os.O_CREAT | os.O_RDWR, 0o644)
                    self.addCleanup(os.close, descriptor)
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                path = os.path.join(directory, f"slot.{index}")
                at_take: list[Holder | None] = []

                def starting(*args: object, **kwargs: object) -> None:
                    at_take.append(read_holder(path))
                    started(*args, **kwargs)

                with mock.patch.object(slot, "run_command", side_effect=starting), \
                        contextlib.redirect_stderr(io.StringIO()), self.assertRaises(Started):
                    slot.take_slot("testbox", directory, 3, 0, True, 0, None, ["suite"], 1200, lane=2, short=short)
                first, rewritten = at_take[0], read_holder(path)
                self.assertEqual((getattr(first, "short", "?"), getattr(first, "lane", "?")), want, "written at the take")
                self.assertEqual((getattr(rewritten, "short", "?"), getattr(rewritten, "lane", "?")), want,
                                 "kept by the command-start rewrite")
                self.assertIsNotNone(getattr(rewritten, "expires", None), "the rewrite ran")

    def test_the_waiting_record_carries_the_declaration(self) -> None:
        waiting = slot.WaitingRecord(self.dir, ["make"], "window", "cpu", True)
        self.addCleanup(waiting.done)
        listed = [line for line in holders.waiters("testbox", self.dir) if line["pid"] == os.getpid()]
        self.assertEqual([(line["short"], line["phase"]) for line in listed], [(True, "window")])
        waiting.phase("slot")
        listed = [line for line in holders.waiters("testbox", self.dir) if line["pid"] == os.getpid()]
        self.assertEqual([(line["short"], line["phase"]) for line in listed], [(True, "slot")])

    def test_arguments(self) -> None:
        def refused(args: list[str]) -> str:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                parse_slot(args)
            self.assertEqual(caught.exception.rc, 2)
            return caught.exception.message

        self.assertEqual(parse_slot(["--short", "--", "true"]).deadline, slot.SHORT_BOUND)
        self.assertFalse(parse_slot(["--", "true"]).short)
        for args in (["--short", "--deadline", "60"], ["--deadline", "60", "--short"]):
            parsed = parse_slot([*args, "--", "true"])
            self.assertEqual((parsed.short, parsed.deadline), (True, 60), args)
        self.assertIn(f"--short bounds a batch at {slot.SHORT_BOUND}s, and --deadline {slot.SHORT_BOUND + 1} exceeds it",
                      refused(["--deadline", str(slot.SHORT_BOUND + 1), "--short", "--", "true"]))
        self.assertIn("--probe takes no --short", refused(["--probe", "--short"]))
        self.assertIn("--short and --reserved are exclusive", refused(["--short", "--reserved", "w-1", "--", "true"]))
        self.assertIn("--holders takes no other word", refused(["--short", "--holders"]))

    def test_bg_carries_the_declaration(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_BOX_CORRECTNESS_SLOTS": "testbox=3",
                           "FLEET_SLOT_STATE": self.dir}, host="testbox")
        with mock.patch.object(os, "execv", side_effect=OSError(2, "stop")) as execv, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(slot.cmd_slot(cfg, ["--bg", "/p", "--short", "--cpu", "--", "make"]), 126)
        argv = execv.call_args.args[1]
        self.assertEqual(argv[argv.index("--deadline") + 1], str(slot.SHORT_BOUND))
        self.assertIn("--short", argv[: argv.index("make")])

    def test_cmd_slot_passes_the_lane_and_the_class(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_BOX_CORRECTNESS_SLOTS": "testbox=3",
                           "FLEET_SLOT_STATE": self.dir}, host="testbox")
        for records, lane in (([], 2), ([reservation_record()], 2)):
            take = mock.Mock(side_effect=cli.Exit(0))
            with mock.patch.object(slot, "read_registry", return_value=records), mock.patch.object(slot, "registry_source"), \
                    mock.patch.object(slot, "take_slot", take), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(cli.Exit):
                slot.cmd_slot(cfg, ["--short", "--cpu", "--", "make"])
            self.assertEqual((take.call_args.kwargs["lane"], take.call_args.kwargs["short"]), (lane, True))
            self.assertEqual(take.call_args.args[8], slot.SHORT_BOUND, "the deadline the declaration set")

    def test_an_overrun_of_the_short_bound_is_ended_and_says_so(self) -> None:
        # The bound patched to 1 s in a child, the command a 30 s sleep: THE GROUP ends it, exit 124.
        code = (
            "import sys\nfrom unittest import mock\nfrom ludics import cli\nfrom ludics.fleetworker import slot\n"
            "from ludics.fleetworker.config import load_config\nslot.SHORT_BOUND = 1\n"
            "cfg = load_config('/x/issue-wave/scripts/fleet-worker.sh', {'FLEET_LOCAL_BOX': 'testbox',"
            " 'FLEET_BOXES': 'testbox', 'FLEET_BOX_CORRECTNESS_SLOTS': 'testbox=3', 'FLEET_SLOT_STATE': sys.argv[1]},"
            " host='testbox')\n"
            "with mock.patch.object(slot, 'read_registry', return_value=[]), mock.patch.object(slot, 'registry_source'),"
            " mock.patch.object(slot, 'inhibitor_path', return_value=None):\n"
            "    try:\n        rc = slot.cmd_slot(cfg, ['--short', '--', 'sleep', '30'])\n"
            "    except cli.Exit as exc:\n        rc = exc.rc\nsys.exit(rc)\n")
        started = time.monotonic()
        env = {k: v for k, v in os.environ.items() if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD")}
        done = subprocess.run([os.path.join(CHECKOUT, "scripts", "py"), "-c", code, self.dir], capture_output=True,
                              text=True, timeout=60, env=env)
        self.assertEqual(done.returncode, 124, done.stderr)
        self.assertLess(time.monotonic() - started, 25)
        self.assertIn("slot 2 of 3, the short-batch lane, held for: sleep 30", done.stderr)
        self.assertIn("--deadline 1s reached", done.stderr)
        self.assertIn("the batch declared --short, which bounds a batch at 1s (its --deadline 1s); a batch that needs"
                      " longer runs without --short", done.stderr)
        descriptor = os.open(os.path.join(self.dir, "testbox", "slot.2"), os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the lane is free again


if __name__ == "__main__":
    unittest.main()

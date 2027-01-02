"""ludics.fleetworker.execution and gate: the near side's reading of the registry and of a run."""

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from ludics import cli, proc
from ludics.fleetworker import execution, gate, leg, revision, transport
from ludics.fleetworker.config import load_config
from ludics.fleetworker.execution import (
    Payload,
    Refusal,
    Unreadable,
    basename,
    facts_of,
    records_of,
    refresh_host,
    run_verdict,
    window_payload,
)
from ludics.fleetworker.gate import integration_rows
from ludics.fleetworker.transport import PAYLOAD_ON_FD, UNREACHABLE, Done, carried_bg_run
from ludics.tests import test_fleetworker_leg
from ludics.tests.fake import Answer, FakeTool, git_warning_once

SHA = "a" * 40


def record(request_id: str, request: dict[str, object] | None = None, **fields: object) -> dict[str, Any]:
    req: dict[str, object] = {"request_id": request_id, "repository": "example/project", "transport": "coordinator",
                              "kind": "correctness", "integration": True, "execution_host": "testbox"}
    req.update(request or {})
    base: dict[str, Any] = {"request_id": request_id, "state": "concluded", "verdict": "pass",
                            "observed_sha": SHA, "updated_at": "2026-10-05T00:00:00+00:00", "request": req}
    base.update(fields)
    return base


class DispatchedRecord(unittest.TestCase):
    """The refresh after a dispatch reads the execution host off the dispatched record; a record
    it cannot read is a loud REFRESH FAILED line, the dispatch standing (moved here from the shell
    suite, whose case broke the reader by putting a failing jq first on PATH)."""

    def test_an_unreadable_record_is_a_loud_refresh_failure_not_a_silent_skip(self) -> None:
        for text in ("not json", "", '{"request": {}}', '{"request": {"execution_host": ""}}'):
            host = refresh_host(text)
            self.assertIsInstance(host, Unreadable, text)
            assert isinstance(host, Unreadable)
            self.assertTrue(host.line.startswith("REFRESH FAILED: cannot read the execution host from the dispatched record ("))
            self.assertTrue(host.line.endswith("); run fleet-worker.sh refresh <host> by hand"))

    def test_execution_refresh_prints_the_failure_on_stderr_and_runs_nothing(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            execution.execution_refresh(cfg, "not json")
        self.assertIn("REFRESH FAILED: cannot read the execution host", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_a_record_queued_behind_a_window_defers_the_refresh(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        text = json.dumps({"state": "suspended", "suspended_by": "win-1", "request": {"execution_host": "rog"}})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            execution.execution_refresh(cfg, text)
        self.assertEqual(
            err.getvalue(),
            "REFRESH DEFERRED rog: measurement window win-1 is measuring there; run fleet-worker.sh refresh rog once it concludes\n",
        )


class Conclusions(unittest.TestCase):
    def test_test_run_exit_vocabulary(self) -> None:
        for code, want in (("0", "pass"), ("142", "timeout"), ("124", "fail"), ("130", "cancelled"), ("143", "cancelled"), ("1", "fail"), ("00", "fail")):
            self.assertEqual(run_verdict(code, timeout_codes=("142",)), want, code)
        self.assertEqual(run_verdict("124", timeout_codes=("124", "142")), "timeout")

    def test_facts_are_read_by_key_as_sed_reads_them(self) -> None:
        facts = "exit=0\nwt=/w t\nhead=" + SHA + "\nrecord=none"
        self.assertEqual((facts_of(facts, "exit"), facts_of(facts, "wt"), facts_of(facts, "record")), ("0", "/w t", "none"))
        self.assertEqual(facts_of(facts, "nope"), "")

    def test_the_handle_names_the_run_directory_trailing_slash_or_not(self) -> None:
        self.assertEqual(basename("/runs/20260915T201414Z-1"), "20260915T201414Z-1")
        self.assertEqual(basename("/runs/x/"), "x")

    def test_a_refusal_prints_its_text_and_exits_with_its_status(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(execution.cli.Exit) as caught:
            execution.concluded(Refusal("FROM-RUN UNREACHABLE far: nothing concluded", 4))
        self.assertEqual((caught.exception.rc, out.getvalue()), (4, "FROM-RUN UNREACHABLE far: nothing concluded\n"))
        self.assertEqual(execution.concluded(Payload('{"a":1}')), '{"a":1}')

    def test_a_listing_must_be_an_array_of_objects(self) -> None:
        self.assertEqual(records_of("[]"), [])
        for text in ("{}", "[1]", "nope", ""):
            self.assertIsNone(records_of(text), text)

    def test_a_bounded_listing_uses_the_owned_process_group_runner(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with mock.patch.object(execution, "registry_source", return_value="pass"), \
                mock.patch.object(execution, "far_argv", return_value=["bash", "-s"]), \
                mock.patch.object(execution.proc, "run_tool", return_value=proc.Completed(124, "", "timed out")) as run, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(execution.listing(cfg, timeout=15), Done(124, ""))
        self.assertEqual(run.call_args.kwargs["timeout"], 15)
        self.assertIsInstance(run.call_args.kwargs["stdin"], bytes)

    def test_an_owned_listing_sends_the_same_action_and_reads_its_status_and_stdout(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        waiter = {"request": "it", "id": "w-1", "command": "true", "ttl": 30}
        with mock.patch.object(execution, "registry_source", return_value="pass"), \
                mock.patch.object(execution, "prelude", return_value=""), \
                mock.patch.object(execution, "registry_command", return_value="body") as built, \
                mock.patch.object(execution, "run_on", return_value=Done(7, "shift 3\nbody")) as ordinary, \
                mock.patch.object(execution, "far_argv", return_value=["bash", "-c", "cat; exit 7"]) as owned:
            self.assertEqual(execution.listing(cfg, waiter), execution.listing(cfg, waiter, owned=True))
        self.assertEqual(ordinary.call_args.args[2], "shift 3\nbody")
        self.assertEqual(ordinary.call_args.args[3], owned.call_args.args[2])
        self.assertEqual(owned.call_args.args[2][3], "wait")
        self.assertEqual([json.loads(c.args[1]) for c in built.call_args_list], [{"waiter": waiter}] * 2)

    def test_every_route_of_a_listing_and_the_release_carry_sshs_refusal(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox", "FLEET_ANCHOR": "hub"},
                          host="testbox")
        why = "Could not resolve hostname hub: Name or service not known"
        with tempfile.TemporaryDirectory() as tmp:
            ssh = os.path.join(tmp, "ssh")
            with open(ssh, "w") as f:
                f.write(f'#!/bin/sh\ncat > /dev/null\nprintf "ssh: {why}\\r\\n" >> "${{1#-E}}"\nexit 255\n')
            os.chmod(ssh, 0o755)
            with mock.patch.object(transport, "_ssh", return_value=ssh), contextlib.redirect_stderr(io.StringIO()):
                for name, done in (
                    ("plain", execution.listing(cfg)),
                    ("bounded", execution.listing(cfg, timeout=60)),
                    ("owned", execution.listing(cfg, owned=True)),
                    ("release", execution.release_leg(cfg, "r", "rog", 60, spawn=subprocess.Popen)),
                ):
                    with self.subTest(name):
                        self.assertEqual(done, Done(255, "", unresolved=why, lookup_failed=True))

    def test_a_list_says_when_the_lookup_of_the_anchors_name_failed(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox", "FLEET_ANCHOR": "hub"},
                          host="testbox")
        unknown = "EXECUTION UNREACHABLE hub: outcome unknown; reconcile before retrying dispatch\n"
        for failed, added in ((True, "EXECUTION LOOKUP FAILED hub: no address was found for its name, so it was not asked\n"),
                              (False, "")):
            with self.subTest(failed=failed), contextlib.redirect_stdout(io.StringIO()) as out, \
                    mock.patch.object(execution, "run_on", return_value=Done(255, "", lookup_failed=failed)):
                self.assertEqual(execution.cmd_execution(cfg, ["list"]), 4)
                self.assertEqual(out.getvalue(), unknown + added)
        older = mock.Mock(spec=["rc", "out", "unreachable"], rc=255, out="", unreachable=True)
        with contextlib.redirect_stdout(io.StringIO()) as out, mock.patch.object(execution, "run_on", return_value=older):
            self.assertEqual(execution.cmd_execution(cfg, ["list"]), 4, "a Done of a transport without the field")
        self.assertEqual(out.getvalue(), unknown)

    def test_an_owned_listing_ends_what_its_transport_left_running(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with mock.patch.object(execution, "far_argv", return_value=["bash", "-c", "sleep 60 & echo $!; exit 9"]), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            done = execution.listing(cfg, owned=True)
        self.assertEqual(done.rc, 9)
        self.assertIn("still runs: ending it (a registry read leaves nothing running)", err.getvalue())
        pid = int(done.out)
        try:
            for _ in range(100):  # the orphan's new parent reaps it a moment after the kill
                if subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                                  check=False).stdout.strip()[:1] in ("", "Z"):
                    return
                time.sleep(.05)
            self.fail("the read's descendant outlived it")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    def test_an_owned_listing_past_its_bound_says_so_and_names_no_option(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with mock.patch.object(execution, "far_argv", return_value=["sleep", "60"]), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(execution.listing(cfg, timeout=1, owned=True).rc, 124)
        self.assertIn("registry read: its time limit of 1s reached: ending", err.getvalue())
        self.assertNotIn("--deadline", err.getvalue())

    def test_an_owned_listing_that_cannot_start_is_unread(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with mock.patch.object(execution.group, "run", side_effect=OSError(35, "no process")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(execution.listing(cfg, owned=True), Done(127, ""))
        self.assertIn("no process", err.getvalue())


def run_text(**over: str) -> str:
    """FROM_RUN's output for a finished record launched clean at ``"b" * 40``, ``over`` replacing facts."""
    base = {"exit": "0", "wt": "/w t", "gone": "0", "runner": "0", "alive": "", "pair": "both", "dirty": "0",
            "rel": "same", "whead": "b" * 40, "known": "1", "held": "0", "outcome": "",
            "hrequest": "", "launched": "b" * 40}
    base.update(over)
    return "dir=1\n" + "\n".join(f"{k}={v}" for k, v in base.items())


def run_record(**over: str) -> dict[str, str]:
    facts = execution.run_facts(run_text(**over))
    assert facts is not None, over
    return facts


def bg_text(**over: str) -> str:
    """FROM_BG_RUN's output for a run whose command returned 0, ``over`` replacing facts."""
    base = {"wait": "0", "log": "1", "sentinel": "", "refusal": "", "request": "", "hold": "", "made": "1", "end": "", "said": "rc=0"}
    base.update(over)
    return "dir=1\n" + "\n".join(f"{k}={v}" for k, v in base.items())


def bg_conclude(out: str, rc: int = 0) -> execution.Conclusion:
    """``conclude_from_bg_run`` over the far side's output ``out`` (exit ``rc``), on testbox."""
    cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as bgrun, \
            mock.patch.object(execution, "run_on", return_value=Done(rc, out)):
        return execution.conclude_from_bg_run(cfg, "/runs/run-3", "req-1", "testbox", "testbox", SHA, "", "", bgrun.name)


def bg_payload(out: str) -> dict[str, str]:
    done = bg_conclude(out)
    assert isinstance(done, Payload), (out, done)
    return json.loads(done.json)


def bg_refusal(out: str, rc: int = 0) -> str:
    done = bg_conclude(out, rc)
    assert isinstance(done, Refusal), (out, done)
    assert done.rc == 1, done
    return done.text


class FromBgRunFacts(unittest.TestCase):
    """#713: FROM_BG_RUN prints a bg-run.sh directory's facts and refuses nothing; the reading is
    fail-closed, and every refusal and verdict is ``conclude_from_bg_run``'s."""

    def test_the_facts_read_key_by_key(self) -> None:
        facts = execution.bg_run_facts(bg_text(sentinel="tests: exit: 3", said="rc=3 (finished earlier, at T)"))
        self.assertEqual(facts, {"dir": "1", "wait": "0", "log": "1", "sentinel": "tests: exit: 3", "refusal": "",
                                 "request": "", "hold": "", "made": "1", "end": "", "said": "rc=3 (finished earlier, at T)"})
        self.assertEqual(execution.bg_run_facts("dir=0"), {"dir": "0"})
        self.assertEqual(execution.bg_run_facts("dir=1\nscratch=0"), {"dir": "1", "scratch": "0"})
        # said is last and whole: what follows its `=` is the line, a `said=` inside it included.
        facts = execution.bg_run_facts(bg_text(said="DIED said=rc=0"))
        self.assertEqual(facts and facts["said"], "DIED said=rc=0")

    def test_anything_but_its_own_shape_is_unreadable(self) -> None:
        full = bg_text()
        for text in ("", "dir=2", "dir=0\nwait=0", "dir=1\nscratch=1", "dir=1\nscratch=0\nwait=0", "junk\n" + full,
                     full.replace("log=1\n", ""), full.replace("wait=0\nlog=1", "log=1\nwait=0"),
                     full.replace("\nsaid=", "\nsaid=x\nsaid="), full.replace("\nsaid=rc=0", ""),
                     full + "\nmore", "dir=1\nwait=0\nlog=1\nsentinel=\nsentinel=\nsaid=rc=0"):
            self.assertIsNone(execution.bg_run_facts(text), text)
        for over in ({"wait": "x"}, {"wait": "03"}, {"wait": ""}, {"log": "2"}, {"sentinel": "exit: 256"},
                     {"sentinel": "exit: 01"}, {"sentinel": "a b: exit: 1"}, {"sentinel": "exit: 1 tail"},
                     {"wait": "7", "sentinel": "exit: 0"}, {"log": "0", "sentinel": "exit: 0"},
                     {"request": ":"}, {"request": "req-1"}, {"request": "!!"}, {"request": "none"}, {"end": "yes"}, {"end": "slot", "log": "0"}, {"made": ""}, {"made": "2"}):
            self.assertIsNone(execution.bg_run_facts(bg_text(**over)), over)
        # #1063: THE RUN'S REQUEST's four readings are its whole vocabulary.
        for value in ("", "!", "?", ":req-1", ":!"):
            facts = execution.bg_run_facts(bg_text(request=value))
            self.assertEqual(facts and facts["request"], value)

    def test_a_command_that_returned_concludes_on_its_status_and_sentinel(self) -> None:
        payload = bg_payload(bg_text())
        self.assertEqual(payload["verdict"], "pass")
        self.assertEqual(payload["evidence"], f"bg-run /runs/run-3 on testbox: rc=0; the command returned; revision {SHA} {execution.REPORTED}")
        self.assertEqual((payload["handle"], payload["log"]), ("bg-run:testbox:/runs/run-3", "testbox:/runs/run-3/log"))
        for over, want in (({"said": "rc=3 (finished earlier, at T)"}, "fail"),
                           ({"sentinel": "runner: exit: 1"}, "fail"),
                           ({"said": "rc=1", "sentinel": "exit: 0"}, "fail"),
                           ({"sentinel": "machine-verify: exit: 142"}, "timeout"),
                           ({"said": "rc=124"}, "timeout"), ({"said": "rc=143"}, "cancelled"),
                           ({"said": "rc=00"}, "fail")):  # a leading zero is no pass, as the shell compared it
            self.assertEqual(bg_payload(bg_text(**over))["verdict"], want, over)
        self.assertIn("rc=0, runner sentinel 'runner: exit: 1'; the command returned",
                      bg_payload(bg_text(sentinel="runner: exit: 1"))["evidence"])

    def test_a_stopped_run_concludes_cancelled_without_its_sentinel(self) -> None:
        payload = bg_payload(bg_text(wait="7", said="STOPPED by bg-run.sh stop before the command returned"))
        self.assertEqual(payload["verdict"], "cancelled")
        self.assertIn("/runs/run-3 on testbox: STOPPED by bg-run.sh stop before the command returned, no process of it left",
                      payload["evidence"])
        self.assertEqual(bg_payload(bg_text(wait="7", log="0", said="STOPPED"))["verdict"], "cancelled")

    def test_every_other_reading_is_refused(self) -> None:
        for out, want in (
            ("dir=0", "FROM-BG-RUN REFUSED: no run directory /runs/run-3 on testbox"),
            ("dir=1\nscratch=0", "FROM-BG-RUN REFUSED: cannot create a scratch file on testbox"),
            (bg_text(wait="3", said="RUNNING after 0 s of --within 0"), "FROM-BG-RUN REFUSED: bg-run.sh wait: RUNNING -- /runs/run-3 has no rc"),
            (bg_text(wait="4", said="STARTING after 0 s of --within 0"), "FROM-BG-RUN REFUSED: bg-run.sh wait: STARTING -- no task"),
            (bg_text(wait="5", said="DIED"), "FROM-BG-RUN REFUSED: bg-run.sh wait: DIED -- the task ended with no exit status"),
            (bg_text(log="0"), "FROM-BG-RUN REFUSED: /runs/run-3 has an rc but no log"),
            # A line that states no verdict, or not the exit's, is refused on the line.
            (bg_text(said="rc=x"), "FROM-BG-RUN REFUSED: bg-run.sh wait exit 0: rc=x"),
            (bg_text(wait="3", said="rc=0"), "FROM-BG-RUN REFUSED: bg-run.sh wait exit 3: rc=0"),
            (bg_text(wait="6", said="REFUSED: no"), "FROM-BG-RUN REFUSED: bg-run.sh wait exit 6: REFUSED: no"),
            (bg_text(said=""), "FROM-BG-RUN REFUSED: bg-run.sh wait exit 0: "),
            ("status=stopped", "FROM-BG-RUN REFUSED: unreadable run facts from testbox (exit 0): status=stopped"),
        ):
            self.assertTrue(bg_refusal(out).startswith(want), (out, bg_refusal(out)))
        # A DIED line's parenthesis (bg-run.sh, THE LOST RESULT) is repeated, and neither form claims a kill.
        for note in ("", " (the exit status could not be published)"):
            self.assertEqual(bg_refusal(bg_text(wait="5", said=f"DIED{note}")),
                             f"FROM-BG-RUN REFUSED: bg-run.sh wait: DIED{note} -- the task ended with no exit status published;"
                             " bg-run cannot rule out a command that outlived it unpublished, so make sure no process of"
                             " the run remains, then conclude it with a JSON payload (cancelled)")
        self.assertEqual(bg_refusal("oops", rc=2), "FROM-BG-RUN REFUSED: unreadable run facts from testbox (exit 2): oops")
        unreachable = bg_conclude("", rc=UNREACHABLE)
        assert isinstance(unreachable, Refusal)
        self.assertEqual((unreachable.text, unreachable.rc), ("FROM-BG-RUN UNREACHABLE testbox: nothing concluded", 4))


class FromBgRunHoldRecord(unittest.TestCase):
    """#2299, THE HOLD RECORD UNDER IT: a dirty tree the hold's record lists is named in the evidence
    and on stderr, and the conclusion stands."""

    CLAUSE = "; a hold record in it lists 1 uncommitted path(s) at launch"

    def test_a_dirty_hold_record_is_named_and_the_run_still_concludes(self) -> None:
        for over, verdict in (({}, "pass"), ({"said": "rc=1"}, "fail"), ({"wait": "7", "said": "STOPPED"}, "cancelled"),
                              ({"request": ":req-1"}, "pass")):
            with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
                noted, plain = bg_payload(bg_text(hold="1:confirmation", **over)), bg_payload(bg_text(**over))
            self.assertEqual(noted, plain | {"evidence": plain["evidence"] + self.CLAUSE}, over)
            self.assertEqual((noted["verdict"], out.getvalue()), (verdict, ""))
            self.assertEqual(err.getvalue(), "HOLD RECORD DIRTY req-1: /runs/run-3/confirmation on testbox lists 1 uncommitted"
                                             " path(s) at launch\n")

    def test_a_reading_that_names_none_or_is_malformed_says_nothing(self) -> None:
        for hold in ("", "self", "0:x", "1:", "x:y", "1"):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(bg_payload(bg_text(hold=hold)), bg_payload(bg_text()), hold)
            self.assertEqual(err.getvalue(), "", hold)
        with contextlib.redirect_stderr(io.StringIO()) as err:  # a refused slot ran nothing over any tree
            bg_payload(bg_text(hold="1:x", said="rc=1", refusal="EXECUTION SLOT REFUSED testbox: x"))
        self.assertEqual(err.getvalue(), "")

    def test_a_retry_keeps_what_landed(self) -> None:
        """The clause depends on files that may change, and a conclusion may have landed before #2299."""
        def record(evidence: str) -> dict[str, Any]:
            return {"state": "concluded", "history": [{"data": {"evidence": evidence}}]}
        now = execution.bg_run_facts(bg_text(hold="1:confirmation"))
        gone = execution.bg_run_facts(bg_text())
        assert now is not None and gone is not None
        for facts in (now, gone):
            self.assertEqual(execution.dirty_hold_clause(facts, "green", record("green")), "")
            self.assertEqual(execution.dirty_hold_clause(facts, "green", record("green; GPU co-tenants on rog (x)")), "")
            self.assertEqual(execution.dirty_hold_clause(facts, "green", record(f"green{self.CLAUSE}; GPU co-tenants on rog (x)")), self.CLAUSE)
        self.assertEqual(execution.dirty_hold_clause(now, "green", {"state": "launching", "history": []}), self.CLAUSE)
        # A record's name is any text, the clause's own included: a retry still composes what landed.
        named = execution.bg_run_facts(bg_text(hold=f"2:x{self.CLAUSE} y"))
        assert named is not None
        landed = execution.dirty_hold_clause(named, "green", None)
        self.assertEqual(landed, self.CLAUSE.replace("1", "2"))
        self.assertEqual(execution.dirty_hold_clause(named, "green", record(f"green{landed}; GPU co-tenants on rog (x)")), landed)

    def test_a_retry_that_reads_another_record_says_what_it_read_and_records_what_landed(self) -> None:
        """Two records, and the one that landed can no longer be read: stderr is of this read alone."""
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")

        def conclude(hold: str, record: dict[str, Any] | None) -> tuple[dict[str, str], str]:
            with tempfile.NamedTemporaryFile("w", suffix=".sh") as bgrun, contextlib.redirect_stderr(io.StringIO()) as err, \
                    mock.patch.object(execution, "run_on", return_value=Done(0, bg_text(hold=hold))):
                done = execution.conclude_from_bg_run(cfg, "/runs/run-3", "req-1", "testbox", "testbox", SHA, "", "", bgrun.name, record=record)
            assert isinstance(done, Payload), done
            return json.loads(done.json), err.getvalue()

        first, said = conclude("2:e two", None)
        self.assertEqual(said, "HOLD RECORD DIRTY req-1: '/runs/run-3/e two' on testbox lists 2 uncommitted path(s) at launch\n")
        again, said = conclude("1:f", {"state": "concluded", "history": [{"data": first}]})
        self.assertEqual(again, first)
        self.assertIn("lists 2 uncommitted path(s) at launch", again["evidence"])
        self.assertEqual(said, "HOLD RECORD DIRTY req-1: /runs/run-3/f on testbox lists 1 uncommitted path(s) at launch\n")

    def test_only_a_path_that_is_no_record_of_the_form_says_so(self) -> None:
        for out, want in (("dir=0", True), (bg_text(wait="4", said="STARTING", made="0"), True),
                          (bg_text(wait="4", said="STARTING"), False), (bg_text(wait="5", said="DIED", hold="self", request=":-"), True),
                          (bg_text(wait="5", said="DIED"), False), (bg_text(wait="3", said="RUNNING"), False),
                          ("dir=1\nscratch=0", False), (bg_text(log="0"), False), (bg_text(request="!"), False)):
            done = bg_conclude(out)
            assert isinstance(done, Refusal), out
            self.assertEqual(done.no_record, want, out)
            with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as said, \
                    self.assertRaises(cli.Exit) as raised:
                execution.concluded(done)
            self.assertEqual((raised.exception.rc, said.getvalue()), (1, done.text + "\n"))
            self.assertEqual(err.getvalue(), execution.NO_RECORD + "\n" if want else "", out)
        for binding in ("", ":-", ":req-1", ":req-2", "?"):  # whatever request the hold ran under
            self.assertEqual("FROM-BG-RUN REFUSED: /runs/run-3 is an `execution hold --record` record, not a bg-run.sh directory:"
                             " --from-run reads it", bg_refusal(bg_text(wait="5", said="DIED", hold="self", request=binding)))


class FromBgRunRequest(unittest.TestCase):
    """#1063, THE RUN'S REQUEST: a directory whose ``request`` file names ``--request`` concludes,
    saying so; one naming another request, or malformed, is refused; one with none reads as
    before."""

    def test_a_matching_request_file_concludes_saying_so(self) -> None:
        payload = bg_payload(bg_text(request=":req-1"))
        self.assertEqual(payload["verdict"], "pass")
        self.assertEqual(payload["evidence"], f"bg-run /runs/run-3 on testbox: rc=0; the command returned; revision {SHA}"
                                              f" {execution.REPORTED}; its request file binds /runs/run-3 on testbox to req-1")
        self.assertEqual(bg_payload(bg_text(request=":req-1", said="rc=3"))["verdict"], "fail")

    def test_no_request_file_reads_as_before(self) -> None:
        self.assertEqual(bg_payload(bg_text())["evidence"],
                         f"bg-run /runs/run-3 on testbox: rc=0; the command returned; revision {SHA} {execution.REPORTED}")
        self.assertEqual(execution.run_request({"dir": "0"}), ("none", ""))  # nothing read past the directory

    def test_another_request_or_a_malformed_file_is_refused(self) -> None:
        for value, want in (
            (":req-2", "FROM-BG-RUN REFUSED: /runs/run-3 on testbox is request req-2's run (its request file names it),"
                       " not req-1's; nothing concluded"),
            (":req-1 ", "FROM-BG-RUN REFUSED: /runs/run-3 on testbox is request 'req-1 '\'s run"),
            (":!", "is request '!'\'s run"),  # an id, never a reading word
            ("!", "FROM-BG-RUN REFUSED: /runs/run-3/request on testbox is not a regular file; nothing concluded"),
            ("?", "FROM-BG-RUN REFUSED: /runs/run-3/request on testbox is not one line naming a request; nothing concluded"),
        ):
            self.assertIn(want, bg_refusal(bg_text(request=value)), value)
        # Before the verdict: a slot refusal's not-launched, a STOPPED, a RUNNING are another request's too.
        for over in ({"said": "rc=1", "refusal": "EXECUTION SLOT REFUSED testbox: x"},
                     {"wait": "7", "said": "STOPPED by bg-run.sh stop"}, {"wait": "3", "said": "RUNNING"}):
            self.assertIn("is request req-2's run", bg_refusal(bg_text(request=":req-2", **over)), over)


class FromBgRunBox(unittest.TestCase):
    """#1043, THE BOX THAT HOLDS IT: without --box, ``--from-bg-run`` looks on the execution host
    and on the request's agent host, where a native worker's ``bg-run.sh spawn`` of an
    ``execution leg`` leaves the directory, and concludes from the one box that holds it."""

    ENV = {"FLEET_BOXES": "rog mac-studio", "FLEET_LOCAL_BOX": "mac-studio"}

    def setUp(self) -> None:
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", self.ENV, host="mac-studio")
        self.bgrun = tempfile.NamedTemporaryFile("w", suffix=".sh")
        self.bgrun.write("# bg-run.sh\n")
        self.bgrun.flush()
        self.addCleanup(self.bgrun.close)

    def rec(self, agent: str = "mac-studio") -> dict[str, Any]:
        return {"request_id": "leg-1", "state": "launching",
                "request": {"request_id": "leg-1", "transport": "subagent", "kind": "correctness", "repository": "o/r",
                            "agent_host": agent, "execution_host": "rog"},
                "history": [{"action": "dispatch", "data": {}}]}

    def reads(self, outs: dict[str, Done]) -> mock.Mock:
        """A ``run_on`` that answers each box with its own reading of the directory."""
        def run_on(_cfg: object, box: str, _script: str, _args: object, capture: bool = False) -> Done:
            return outs[box]
        return mock.Mock(side_effect=run_on)

    def conclude(self, args: list[str], outs: dict[str, Done], agent: str = "mac-studio") -> tuple[str, mock.Mock]:
        """``from_bg_run_payload`` end to end, the anchor's registry holding the leg's record."""
        run_on = self.reads(outs)
        with mock.patch.object(execution, "check_identity"), \
                mock.patch.object(execution, "listing", return_value=Done(0, json.dumps([self.rec(agent)]))), \
                mock.patch.object(revision, "commit_refusal", return_value=None), \
                mock.patch.object(execution, "bg_run_path", return_value=self.bgrun.name), \
                mock.patch.object(execution, "run_on", run_on):
            out = execution.from_bg_run_payload(
                self.cfg, ["conclude", "--from-bg-run", "/runs/run-3", "--request", "leg-1", "--sha", SHA, *args])
        return out, run_on

    def boxes_read(self, run_on: mock.Mock) -> list[str]:
        return [call.args[1] for call in run_on.call_args_list]

    def test_the_boxes_looked_on(self) -> None:
        boxes = execution.bg_run_boxes
        self.assertEqual(boxes(self.cfg, self.rec(), "rog", ""), ("rog", "mac-studio"))
        self.assertEqual(boxes(self.cfg, self.rec(), "rog", "minix"), ("minix",))  # an explicit --box wins
        self.assertEqual(boxes(self.cfg, self.rec("rog"), "rog", ""), ("rog",))
        self.assertEqual(boxes(self.cfg, self.rec("local"), "mac-studio", ""), ("mac-studio",))  # the same box
        self.assertEqual(boxes(self.cfg, self.rec("local"), "rog", ""), ("rog", "local"))
        self.assertEqual(boxes(self.cfg, self.rec("-oProxyCommand=x"), "rog", ""), ("rog",))  # outside the roster
        self.assertEqual(boxes(self.cfg, self.rec(""), "rog", ""), ("rog",))

    def test_a_legs_directory_on_the_agent_host_concludes_naming_that_box(self) -> None:
        out, run_on = self.conclude([], {"rog": Done(0, "dir=0"), "mac-studio": Done(0, bg_text())})
        payload = json.loads(out)
        self.assertEqual(self.boxes_read(run_on), ["rog", "mac-studio"])
        self.assertEqual(payload["verdict"], "pass")
        self.assertEqual((payload["handle"], payload["log"]), ("bg-run:mac-studio:/runs/run-3", "mac-studio:/runs/run-3/log"))
        self.assertTrue(payload["evidence"].endswith(
            "; directory read on mac-studio, which drove the run on rog"
            "; no --box: looked for on rog and mac-studio, found on mac-studio alone"), payload["evidence"])
        out, _ = self.conclude([], {"rog": Done(0, bg_text(said="rc=3")), "mac-studio": Done(0, "dir=0")})
        self.assertEqual(json.loads(out)["handle"], "bg-run:rog:/runs/run-3")  # on the execution host alone, as before

    def test_an_explicit_box_reads_that_box_alone(self) -> None:
        out, run_on = self.conclude(["--box", "mac-studio"], {"mac-studio": Done(0, bg_text())})
        payload = json.loads(out)
        self.assertEqual(self.boxes_read(run_on), ["mac-studio"])
        self.assertEqual(payload["handle"], "bg-run:mac-studio:/runs/run-3")
        self.assertNotIn("no --box", payload["evidence"])
        self.assertTrue(payload["evidence"].endswith("; directory read on mac-studio, which drove the run on rog"))
        out, run_on = self.conclude(["--box", "rog"], {"rog": Done(0, bg_text())})
        self.assertEqual((self.boxes_read(run_on), json.loads(out)["handle"]), (["rog"], "bg-run:rog:/runs/run-3"))

    def test_a_directory_on_neither_or_on_both_is_refused(self) -> None:
        def refusal(outs: dict[str, Done], rc: int = 1) -> str:
            said = io.StringIO()
            with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said), self.assertRaises(cli.Exit) as raised:
                self.conclude([], outs)
            self.assertEqual(raised.exception.rc, rc, said.getvalue())
            return said.getvalue()
        self.assertIn("FROM-BG-RUN REFUSED: no run directory /runs/run-3 on rog or mac-studio",
                      refusal({"rog": Done(0, "dir=0"), "mac-studio": Done(0, "dir=0")}))
        self.assertIn("FROM-BG-RUN REFUSED: a run directory /runs/run-3 is on both rog and mac-studio;"
                      " --box <box> names the one whose run it is; nothing concluded",
                      refusal({"rog": Done(0, bg_text()), "mac-studio": Done(0, bg_text(said="rc=1"))}))
        # A box that cannot be read never lets the other's directory conclude alone.
        self.assertIn("FROM-BG-RUN UNREACHABLE rog: nothing concluded (no --box: /runs/run-3 is looked for on rog and"
                      " mac-studio; --box <box> reads that box alone)",
                      refusal({"rog": Done(UNREACHABLE, ""), "mac-studio": Done(0, bg_text())}, rc=4))
        self.assertIn("FROM-BG-RUN UNREACHABLE mac-studio: nothing concluded",
                      refusal({"rog": Done(0, "dir=0"), "mac-studio": Done(UNREACHABLE, "")}, rc=4))
        self.assertIn("FROM-BG-RUN REFUSED: unreadable run facts from mac-studio (exit 0): junk",
                      refusal({"rog": Done(0, bg_text()), "mac-studio": Done(0, "junk")}))
        # A directory present but not finished on the box that holds it keeps its own refusal.
        self.assertIn("FROM-BG-RUN REFUSED: bg-run.sh wait: RUNNING",
                      refusal({"rog": Done(0, "dir=0"), "mac-studio": Done(0, bg_text(wait="3", said="RUNNING"))}))

    def refusal(self, outs: dict[str, Done], rc: int = 1) -> str:
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said), self.assertRaises(cli.Exit) as raised:
            self.conclude([], outs)
        self.assertEqual(raised.exception.rc, rc, said.getvalue())
        return said.getvalue()

    def test_on_both_boxes_the_one_bound_to_the_request_concludes(self) -> None:
        """#1063: THE RUN'S REQUEST settles the both-boxes case when exactly one is bound to it."""
        for bound, other in (("mac-studio", "rog"), ("rog", "mac-studio")):
            out, run_on = self.conclude([], {bound: Done(0, bg_text(request=":leg-1", said="rc=3")), other: Done(0, bg_text())})
            payload = json.loads(out)
            self.assertEqual(self.boxes_read(run_on), ["rog", "mac-studio"])
            self.assertEqual((payload["verdict"], payload["handle"]), ("fail", f"bg-run:{bound}:/runs/run-3"))
            self.assertTrue(payload["evidence"].endswith(
                f"; its request file binds /runs/run-3 on {bound} to leg-1"
                f"; no --box: looked for on rog and mac-studio, found on both, concluded from {bound}, the one bound to it,"
                f" not from {other}"), payload["evidence"])
        # The other's file may say anything: only a positive match settles it.
        for other in (":leg-2", "!", "?"):
            out, _ = self.conclude([], {"rog": Done(0, bg_text(request=other)), "mac-studio": Done(0, bg_text(request=":leg-1"))})
            self.assertEqual(json.loads(out)["handle"], "bg-run:mac-studio:/runs/run-3", other)
        # The bound directory keeps its own verdict's refusal.
        self.assertIn("FROM-BG-RUN REFUSED: bg-run.sh wait: RUNNING", self.refusal(
            {"rog": Done(0, bg_text()), "mac-studio": Done(0, bg_text(request=":leg-1", wait="3", said="RUNNING"))}))

    def test_on_both_boxes_with_none_or_two_bound_it_stays_refused(self) -> None:
        both = "FROM-BG-RUN REFUSED: a run directory /runs/run-3 is on both rog and mac-studio"
        tail = "; --box <box> names the one whose run it is; nothing concluded"
        for rog, mac, words in (
            (":leg-1", ":leg-1", " (its request file: on rog names leg-1, on mac-studio names leg-1)"),
            (":leg-2", "", " (its request file: on rog names leg-2, on mac-studio none)"),
            ("!", "?", " (its request file: on rog not a regular file, on mac-studio malformed)"),
        ):
            self.assertIn(both + words + tail,
                          self.refusal({"rog": Done(0, bg_text(request=rog)), "mac-studio": Done(0, bg_text(request=mac))}))
        # A box that cannot be read still concludes nothing, a bound directory on the other included.
        self.assertIn("FROM-BG-RUN UNREACHABLE rog: nothing concluded", self.refusal(
            {"rog": Done(UNREACHABLE, ""), "mac-studio": Done(0, bg_text(request=":leg-1"))}, rc=4))

    def test_one_box_holding_it_bound_to_another_request_is_refused(self) -> None:
        self.assertIn("FROM-BG-RUN REFUSED: /runs/run-3 on mac-studio is request leg-2's run (its request file names it),"
                      " not leg-1's; nothing concluded",
                      self.refusal({"rog": Done(0, "dir=0"), "mac-studio": Done(0, bg_text(request=":leg-2"))}))


class UnreachedLeg(unittest.TestCase):
    """THE UNREACHED LEG (ludics#1530): ``conclude --unreached-leg`` concludes not-launched off the
    reporting leg's bg-run directory and receipt and a record no leg of which was released, reading
    nothing on the execution host; each clause refuses alone, and a replay matches what landed."""

    ENV = {"FLEET_BOXES": "rog mac-studio", "FLEET_LOCAL_BOX": "mac-studio"}
    RECEIPT = "v1 leg-1 rog ack"
    LANDED = {"request_id": "leg-1", "verdict": "not-launched", "log": "mac-studio:/runs/7/log",
              "evidence": "an unreached leg: x", "unreached_leg": True}

    def setUp(self) -> None:
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", self.ENV, host="mac-studio")
        self.bgrun = tempfile.NamedTemporaryFile("w", suffix=".sh")
        self.bgrun.write("# bg-run.sh\n")
        self.bgrun.flush()
        self.addCleanup(self.bgrun.close)
        self.record: dict[str, Any] = {
            "request_id": "leg-1", "state": "launching",
            "request": {"request_id": "leg-1", "transport": "subagent", "kind": "correctness", "repository": "o/r",
                        "agent_host": "mac-studio", "execution_host": "rog"},
            "history": [{"action": "reserve", "data": {}}, {"action": "dispatch", "data": {}}]}
        # Each box's reading of the directory, and of its receipt (a line, or a far-side word).
        self.bg: dict[str, Done] = {"rog": Done(UNREACHABLE, ""), "mac-studio": Done(0, bg_text(request=":leg-1", said="rc=4"))}
        self.unsent: dict[str, str | Done] = {"mac-studio": self.RECEIPT}

    def run_on(self, _cfg: object, box: str, script: str, args: list[str], capture: bool = False) -> Done:
        box = "mac-studio" if box == "local" else box  # this box, by either of its names
        if script != execution.UNSENT:
            return self.bg[box]
        held = self.unsent.get(box, "0")
        if isinstance(held, Done):
            return held
        if held in ("0", "!"):
            return Done(0, f"unsent={held}")
        return Done(0, f"unsent={args[1:].index(held) + 1}" if held in args[1:] else "unsent=?")

    def conclude(self, *args: str, run: str = "/runs/7") -> tuple[str, mock.Mock]:
        run_on = mock.Mock(side_effect=self.run_on)
        self.reader = run_on  # the reader of this call, for a refusal's no-read assertion
        with mock.patch.object(execution, "check_identity"), \
                mock.patch.object(execution, "listing", return_value=Done(0, json.dumps([self.record]))), \
                mock.patch.object(execution, "bg_run_path", return_value=self.bgrun.name), \
                mock.patch.object(execution, "run_on", run_on), contextlib.redirect_stderr(io.StringIO()):
            out = execution.unreached_leg_payload(self.cfg, ["conclude", "--unreached-leg", run, "--request", "leg-1", *args])
        return out, run_on

    def refusal(self, *args: str, rc: int = 1, run: str = "/runs/7") -> str:
        said = io.StringIO()
        with contextlib.redirect_stdout(said), self.assertRaises(cli.Exit) as raised:
            self.conclude(*args, run=run)
        self.assertEqual(raised.exception.rc, rc, said.getvalue())
        return said.getvalue()

    def test_a_receipt_and_an_unreleased_record_conclude_not_launched_off_the_named_box(self) -> None:
        out, run_on = self.conclude("--box", "mac-studio")
        payload = json.loads(out)
        self.assertEqual({k: payload[k] for k in ("request_id", "verdict", "log", "unreached_leg")},
                         {"request_id": "leg-1", "verdict": "not-launched", "log": "mac-studio:/runs/7/log", "unreached_leg": True})
        self.assertIn("its leg's receipt says it sent rog nothing that runs (stage ack); no leg of leg-1 was released",
                      payload["evidence"])
        self.assertEqual({c.args[1] for c in run_on.call_args_list}, {"mac-studio"}, "the execution host is never read")
        self.assertEqual(json.loads(self.conclude("--box", "local")[0])["log"], "mac-studio:/runs/7/log",
                         "the log names the box's fleet name")
        self.assertEqual(json.loads(self.conclude("--box", "mac-studio", run="/runs/7/")[0])["log"], "mac-studio:/runs/7/log")

    def test_unnamed_the_one_box_that_holds_it_and_an_ambiguity_names_the_retry(self) -> None:
        self.assertIn("--box <box>", self.refusal(rc=4), "an execution host that does not answer names the --box retry")
        self.bg["rog"] = Done(0, "dir=0")
        self.assertEqual(json.loads(self.conclude()[0])["log"], "mac-studio:/runs/7/log")
        self.bg["rog"] = Done(0, bg_text(request=":leg-1", said="rc=4"))
        said = self.refusal()
        self.assertIn("a run directory /runs/7 is on both rog and mac-studio", said)
        self.assertIn("execution conclude --unreached-leg /runs/7 --request leg-1 --box <box>", said)
        self.assertEqual(json.loads(self.conclude("--box", "mac-studio")[0])["verdict"], "not-launched")

    def test_each_clause_of_the_run_refuses_alone(self) -> None:
        cases: list[tuple[str, Done | None, str | Done | None, str]] = [
            ("request file of another id", Done(0, bg_text(request=":leg-2", said="rc=4")), None, "has no request file naming leg-1"),
            ("no request file", Done(0, bg_text(said="rc=4")), None, "has no request file naming leg-1"),
            ("another status", Done(0, bg_text(request=":leg-1", said="rc=3")), None, "not rc=4"),
            ("a dropped leg", Done(0, bg_text(request=":leg-1", said="rc=4", end="dropped")), None, "a runner may have started"),
            ("a runner sentinel", Done(0, bg_text(request=":leg-1", said="rc=4", sentinel="execution-leg: exit: 4")), None,
             "carries a runner sentinel"),
            ("still running", Done(0, bg_text(request=":leg-1", wait="3", said="RUNNING")), None, "RUNNING"),
            ("no directory", Done(0, "dir=0"), None, "no run directory /runs/7"),
            ("no receipt", None, "0", "is none: no receipt"),
            ("a receipt that is a link", None, "!", "is not a regular file"),
            ("another request's receipt", None, "v1 leg-2 rog ack", "is not this request's receipt for its host"),
            ("another host's receipt", None, "v1 leg-1 mac-studio ack", "is not this request's receipt for its host"),
            ("an unknown stage", None, "v1 leg-1 rog boot", "is not this request's receipt for its host"),
            ("an unreadable receipt", None, Done(UNREACHABLE, ""), "UNREACHED-LEG UNREACHABLE mac-studio"),
        ]
        good_bg, good_unsent = self.bg["mac-studio"], self.unsent["mac-studio"]
        for name, bg, unsent, why in cases:
            with self.subTest(name):
                self.bg["mac-studio"] = bg or good_bg
                self.unsent["mac-studio"] = good_unsent if unsent is None else unsent
                self.assertIn(why, self.refusal("--box", "mac-studio", rc=4 if "UNREACHABLE" in why else 1))
        self.bg["mac-studio"], self.unsent["mac-studio"] = good_bg, good_unsent
        for stage in ("release", "control-copy", "file-copy"):
            self.unsent["mac-studio"] = f"v1 leg-1 rog {stage}"
            self.assertIn(f"(stage {stage})", json.loads(self.conclude("--box", "mac-studio")[0])["evidence"])

    def test_registry_evidence_refuses_before_anything_is_read(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"released_at": "2026-12-07T00:00:00+00:00"}, "was released to its box"),
            ({"observed_sha": SHA}, "records observed_sha"),
            ({"handle": "h"}, "records handle h"),
            ({"state": "running"}, "is running, not launching"),
            ({"request": {**self.record["request"], "standing": True}}, "is a standing reservation"),
            ({"hold_opened_at": "2026-12-07T00:00:00+00:00"}, "'s measurement hold opened at"),
        ]
        cases += [
            ({"request": {**self.record["request"], "transport": "coordinator"}}, "is a coordinator request"),
            ({"tip_run": True}, "is a coordinator request"),
        ]
        clean = dict(self.record)
        for extra, why in cases:
            with self.subTest(why):
                self.record = {**clean, **extra}
                self.assertIn(f"UNREACHED-LEG REFUSED: leg-1{'' if why.startswith(chr(39)) else ' '}{why}"
                              if "released" not in why else why, self.refusal("--box", "mac-studio"))
                self.assertEqual(self.reader.call_count, 0, "a registry refusal read the run box")
        self.record = {**clean, "hold_opened_at": None}
        self.assertEqual(json.loads(self.conclude("--box", "mac-studio")[0])["verdict"], "not-launched",
                         "a window whose hold has not opened ran nothing")

    def anchor(self, script: str) -> Any:
        """``release_leg``'s anchor as a local shell running ``script`` (its stdin the registry's)."""
        def far_argv(_cfg: object, _box: str, _args: object) -> list[str]:
            return ["bash", "-c", script]
        return mock.patch.object(execution, "far_argv", far_argv)

    def test_a_release_is_the_anchors_answer_or_unanswered_at_its_deadline(self) -> None:
        # The anchor's process is its caller's (the leg's stream ends and reaps it): at the deadline
        # the call answers unanswered and leaves it to that owner.
        spawned: list[Any] = []

        def spawn(*args: Any, **kwargs: Any) -> Any:
            spawned.append(subprocess.Popen(*args, **kwargs))
            return spawned[-1]

        with self.anchor("cat > /dev/null; echo refused; exit 1"):
            self.assertEqual(execution.release_leg(self.cfg, "leg-1", "rog", 30.0, spawn=spawn), Done(1, "refused\n"))
        started = time.monotonic()
        with self.anchor("exec sleep 30"), contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(execution.release_leg(self.cfg, "leg-1", "rog", 1.0, spawn=spawn), Done(UNREACHABLE, ""))
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("no answer in 1s", said.getvalue())
        self.assertIsNone(spawned[1].poll(), "the call ended what its caller owns")
        spawned[1].kill()
        spawned[1].wait()

    def test_a_local_box_with_no_fleet_name_names_no_log(self) -> None:
        # Two unmapped machines would both write and replay `local:/runs/7/log`, named or not: a
        # request whose agent_host is `local` (wave prep writes it) finds its run on `local` unnamed.
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh",
                               {"FLEET_BOXES": "rog mac-studio", "FLEET_LOCAL_BOX": ""}, host="unmapped")
        self.assertIn("--box local has no fleet name here", self.refusal("--box", "local", rc=2))
        self.record["request"]["agent_host"] = "local"
        self.bg["rog"] = Done(0, "dir=0")
        self.assertIn("the run's box local has no fleet name here", self.refusal())
        clean = self.record
        self.record = {**clean, "state": "concluded", "history": [
            *clean["history"], {"action": "conclude", "data": {**self.LANDED, "log": "local:/runs/7/log"}}]}
        for args in (("--box", "local"), ()):
            with self.subTest(args=args):
                said = self.refusal(*args, rc=2 if args else 1)
                self.assertNotIn('"verdict"', said, "another machine's local conclusion was replayed")
        # Control: this box named, the same unnamed call composes and replays under its name.
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", self.ENV, host="mac-studio")
        self.record = clean
        landed = json.loads(self.conclude()[0])
        self.assertEqual(landed["log"], "mac-studio:/runs/7/log")
        self.record = {**clean, "state": "concluded", "history": [*clean["history"], {"action": "conclude", "data": landed}]}
        out, reader = self.conclude()
        self.assertEqual((json.loads(out), reader.call_count), (landed, 0))

    def test_a_replay_matches_the_landed_log_and_box_and_reads_nothing(self) -> None:
        self.record = {**self.record, "state": "concluded",
                       "history": [*self.record["history"], {"action": "conclude", "data": self.LANDED}]}
        self.bg = {}
        self.unsent = {}
        for args, run in ((("--box", "mac-studio"), "/runs/7"), ((), "/runs/7"), (("--box", "local"), "/runs/7/")):
            out, run_on = self.conclude(*args, run=run)
            self.assertEqual(json.loads(out), self.LANDED, args)
            self.assertEqual(run_on.call_count, 0)
        for args, run in ((("--box", "mac-studio"), "/runs/8"), (("--box", "rog"), "/runs/7"), ((), "/runs/8")):
            with self.subTest(args=args, run=run):
                self.assertIn("leg-1 is concluded, not launching", self.refusal(*args, run=run))
        with self.assertRaises(cli.Exit) as raised:
            self.conclude("--box", "nowhere")
        self.assertEqual(raised.exception.rc, 2, "a named box is the transport's even on a replay")


class NeverStarted(unittest.TestCase):
    """THE NEVER-STARTED REQUEST (ludics#1752): ``conclude <id> --never-started`` composes the whole
    not-launched payload off the id, and refuses a record that shows a run."""

    def setUp(self) -> None:
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {"FLEET_BOXES": "rog"}, host="mac-studio")
        self.record: dict[str, Any] = {
            "request_id": "r2", "state": "launching", "checkout": "/srv/r",
            "request": {"request_id": "r2", "transport": "subagent", "kind": "correctness", "execution_host": "rog"},
            "history": [{"action": "reserve", "data": {}}, {"action": "dispatch", "data": {}}]}

    def conclude(self, *args: str) -> tuple[int, str]:
        said = io.StringIO()
        with mock.patch.object(execution, "check_identity"), \
                mock.patch.object(execution, "listing", return_value=Done(0, json.dumps([self.record]))), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(io.StringIO()):
            try:
                return 0, execution.never_started_payload(self.cfg, ["conclude", *args])
            except cli.Exit as exc:
                return exc.rc, said.getvalue() + exc.message

    def test_the_id_alone_composes_the_conclusion_and_a_retry_gets_what_landed(self) -> None:
        for state in ("launching", "reserved"):
            with self.subTest(state):
                self.record["state"] = state
                rc, out = self.conclude("r2", "--never-started")
                payload = json.loads(out)
                self.assertEqual(rc, 0)
                self.assertEqual(set(payload), {"request_id", "verdict", "log", "evidence", "never_started"})
                self.assertEqual((payload["request_id"], payload["verdict"], payload["never_started"]), ("r2", "not-launched", True))
                self.assertIn(f"the record was {state}", payload["evidence"])
        self.record["state"] = "concluded"
        self.record["history"].append({"action": "conclude", "data": payload})
        self.assertEqual(self.conclude("r2", "--never-started"), (0, json.dumps(payload, separators=(",", ":"))))

    def test_a_record_that_shows_a_run_is_refused_with_the_way_out(self) -> None:
        for extra, why in (({"state": "running"}, "is running, not reserved or launching"),
                           ({"state": "concluded"}, "is concluded, not reserved or launching"),
                           ({"handle": "h"}, "records handle h"), ({"log": "/l"}, "records log /l"),
                           ({"released_at": "2026-12-10T00:00:00+00:00"}, "was released to its box"),
                           ({"hold_opened_at": "2026-12-10T00:00:00+00:00"}, "measurement hold opened"),
                           ({"request": {**self.record["request"], "standing": True}}, "is a standing reservation"),
                           ({"request": {**self.record["request"], "transport": "coordinator"}}, "is a coordinator request")):
            with self.subTest(why), mock.patch.dict(self.record, extra):
                rc, said = self.conclude("r2", "--never-started")
                self.assertEqual(rc, 1)
                self.assertIn(why, said)
                self.assertIn("verdict not-launched, log and evidence", said)

    def test_an_unknown_id_and_another_spelling_are_refused(self) -> None:
        rc, said = self.conclude("nope", "--never-started")
        self.assertEqual(rc, 1)
        self.assertIn("unknown request_id nope", said)
        for args in (("--never-started", "r2"), ("--never-started",), ("r2", "--never-started", "--evidence", "x")):
            with self.subTest(args):
                rc, said = self.conclude(*args)
                self.assertEqual(rc, 2)
                self.assertIn("execution conclude <id> --never-started", said)


class UnsentFarSide(unittest.TestCase):
    """THE UNREACHED LEG's far side: the receipt is matched byte for byte, its newline included."""

    LINES = ["v1 leg-1 rog ack", "v1 leg-1 rog release"]

    def far(self, make: Callable[[str], None] | None) -> str:
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-unsent."))
        self.addCleanup(shutil.rmtree, root)
        if make is not None:
            make(os.path.join(root, "unsent"))
        done = subprocess.run(["bash", "-c", execution.UNSENT, "far", root, *self.LINES], capture_output=True,
                              text=True, check=False)
        self.assertEqual(done.returncode, 0, done)
        return done.stdout

    def test_the_receipt_is_read_exactly(self) -> None:
        def text(content: bytes) -> Callable[[str], None]:
            def write(path: str) -> None:
                Path(path).write_bytes(content)
            return write

        def link(path: str) -> None:
            Path(path + ".real").write_text("v1 leg-1 rog ack\n")
            os.symlink(path + ".real", path)

        self.assertEqual(self.far(text(b"v1 leg-1 rog ack\n")), "unsent=1\n")
        self.assertEqual(self.far(text(b"v1 leg-1 rog release\n")), "unsent=2\n")
        self.assertEqual(self.far(None), "unsent=0\n")
        self.assertEqual(self.far(link), "unsent=!\n")
        self.assertEqual(self.far(os.mkdir), "unsent=!\n")
        for bad in (b"v1 leg-1 rog ack", b"v1 leg-1 rog ack\n\n", b"v1 leg-1 rog ack\0\n", b" v1 leg-1 rog ack\n",
                    b"v1 leg-1 rog ack\nv1 leg-1 rog release\n"):
            self.assertEqual(self.far(text(bad)), "unsent=?\n", bad)


class FromBgRunFarSide(unittest.TestCase):
    """``conclude --from-bg-run``'s far side over the real bg-run.sh, its facts read by the near
    side: a run long finished, whose wait prints ``rc=<n> (finished earlier, at ...)``, concludes on
    its status (ludics-lite#816, #826), and every other verdict maps or refuses as #713 moved it."""

    BG_RUN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
                          "issue-wave", "scripts", "bg-run.sh")

    def far(self, **files: str) -> str:
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-from-bg-run."))
        self.addCleanup(shutil.rmtree, root)
        for name, text in files.items():
            with open(os.path.join(root, name), "w") as f:
                f.write(text)
        return self.far_at(root)

    def far_at(self, root: str) -> str:
        script = "BOX=testbox\nexpand_tilde() { printf %s \"$1\"; }\n" + execution.FROM_BG_RUN_HEAD + carried_bg_run(self.BG_RUN) + execution.FROM_BG_RUN_TAIL
        done = subprocess.run(["bash", "-c", script, "far", root], capture_output=True, text=True, check=False,
                              env={**os.environ, "BG_RUN_HEARTBEAT": "0", "SKILLS_REPO": str(Path(self.BG_RUN).parents[2])})
        self.assertEqual(done.returncode, 0, done)  # the far side refuses nothing
        return done.stdout

    def facts(self, **files: str) -> dict[str, str]:
        facts = execution.bg_run_facts(execution.substitution(self.far(**files)))
        assert facts is not None, files
        return facts

    def test_a_run_that_finished_earlier_reads_its_status(self) -> None:
        facts = self.facts(rc="3\n", log="tests: exit: 3\n")
        self.assertEqual((facts["wait"], facts["log"], facts["sentinel"]), ("0", "1", "tests: exit: 3"))
        self.assertTrue(facts["said"].startswith("rc=3 (finished earlier"), facts)
        self.assertEqual(bg_payload(self.far(rc="3\n", log="tests: exit: 3\n"))["verdict"], "fail")
        self.assertEqual(bg_payload(self.far(rc="0\n", log=""))["verdict"], "pass")
        # The sentinel is the LAST whole line of the grammar; a line outside it is never one.
        self.assertEqual(self.facts(rc="0\n", log="exit: 1\nexit: 1 (a test)\nx: ssh exit: 5\nr: exit: 142\nr: ssh exit: 142\n")["sentinel"],
                         "r: exit: 142")
        self.assertEqual(self.facts(rc="0\n", log="exit: 1 (a test named exit)\n")["sentinel"], "")

    def test_immediate_slot_refusal_and_command_output_boundary(self) -> None:
        line = "EXECUTION SLOT REFUSED testbox: a measurement holds the box exclusively"
        # 4: the registry the slot could not read (slot.py's THE STATUSES). Any other status is a command's.
        unread = "EXECUTION SLOT REFUSED testbox: the anchor's registry did not parse"
        self.assertEqual(bg_payload(self.far(rc="4\n", log=unread + "\n"))["verdict"], "not-launched")
        self.assertEqual(bg_payload(self.far(rc="3\n", log=unread + "\n"))["verdict"], "fail")
        payload = bg_payload(self.far(rc="1\n", log=line + "\n"))
        self.assertEqual(payload["verdict"], "not-launched")
        self.assertIn(line, payload["evidence"])
        self.assertNotIn("observed_sha", payload)
        for prefix in ("EXECUTION SLOT testbox: slot 1 of 1 held for: test\n",
                       "EXECUTION SLOT testbox: WARNING: pipeline\n",
                       "ordinary test output\n"):
            self.assertEqual(bg_payload(self.far(rc="1\n", log=prefix + line + "\n"))["verdict"], "fail")
        self.assertEqual(bg_payload(self.far(rc="0\n", log=line + "\n"))["verdict"], "pass")

    def test_four_without_an_end_is_attention_even_after_far_slot_admission(self) -> None:
        for log in ("", "EXECUTION SLOT testbox: slot 1 held for: test\nEXECUTION LEG UNREACHABLE testbox: dropped\n",
                    "ssh: down\nEXECUTION SLOT UNREACHABLE hub: down\n", "runner: exit: 4 (unfinished)\n"):
            with self.subTest(log=log):
                reason = bg_refusal(self.far(rc="4\n", log=log))
                self.assertIn("a runner may still be live on testbox", reason)
                self.assertIn("--unreached-leg /runs/run-3 --request req-1 --box testbox", reason)
                self.assertIn("conclude by JSON", reason)
        for sentinel, verdict in (("execution-leg: exit: 4", "fail"), ("exit: 0", "fail"), ("runner: exit: 142", "timeout")):
            self.assertEqual(bg_payload(self.far(rc="4\n", log=sentinel + "\n"))["verdict"], verdict)

    def test_a_dropped_leg_cannot_borrow_its_main_or_nested_runners_sentinel(self) -> None:
        for inner in ("exit: 0", "execution-leg: exit: 4"):
            rc, output, diagnostic = test_fleetworker_leg.Stream().run_far(
                f"echo '{inner}'; printf partial; exit 255\n", local=False)
            self.assertEqual(rc, 4)
            log = output + diagnostic
            self.assertIn("may still be live", bg_refusal(self.far(rc="4\n", log=log)))
            self.assertEqual(bg_payload(self.far(rc="4\n", log=log + "execution-leg: exit: 4\n"))["verdict"], "fail")
            self.assertEqual(bg_payload(self.far(rc="1\n", log=log))["verdict"], "fail")

    def test_immediate_anchor_refusals_need_four(self) -> None:
        for word in ("UNREACHABLE", "UNRESOLVED"):
            log = f"EXECUTION SLOT {word} hub: registry unread, no slot taken\n"
            payload = bg_payload(self.far(rc="4\n", log=log))
            self.assertEqual(payload["verdict"], "not-launched")
            self.assertIn(log.strip(), payload["evidence"])
            self.assertEqual(bg_payload(self.far(rc="1\n", log=log))["verdict"], "fail")
            self.assertIn("rc=4", bg_refusal(self.far(rc="4\n", log=log.replace(word, word + "X"))))

    def test_a_completed_slot_can_report_four_without_a_sentinel(self) -> None:
        words = ["/fw/fleet-worker.sh", "execution", "slot", "--", "build"]
        batch = dict(words=words, kind="slot", box="testbox", command=["build"])
        argv = "\0".join(words) + "\0"
        result = self.far(rc="4\n", log="", argv=argv, batch=json.dumps(batch))
        self.assertEqual(bg_payload(result)["verdict"], "fail")
        self.assertIn("completed slot receipt", bg_payload(result)["evidence"])
        for content in ("", json.dumps(dict(batch, words=words[:-1])), json.dumps(dict(batch, box="other"))):
            self.assertIn("rc=4", bg_refusal(self.far(rc="4\n", log="", argv=argv, batch=content)))
        with tempfile.TemporaryDirectory() as root:
            for name, value in (("rc", "4\n"), ("log", ""), ("argv", argv), ("other", json.dumps(batch))):
                Path(root, name).write_text(value)
            Path(root, "batch").symlink_to("other")
            self.assertIn("rc=4", bg_refusal(self.far_at(root)))

    def test_the_request_file_is_read_by_its_allowlist(self) -> None:
        """#1063, THE RUN'S REQUEST: what the far side makes of ``<dir>/request``."""
        for text, want in (("req-1\n", ":req-1"), ("a b\tc\n", ":a b\tc"), ("req-1", "?"), ("\n", "?"), ("", "?"),
                           ("a\nb\n", "?"), ("a\n\n", "?"), ("a\0b\n", "?")):
            self.assertEqual(self.facts(rc="0\n", log="", request=text)["request"], want, repr(text))
        self.assertEqual(self.facts(rc="0\n", log="")["request"], "")
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-from-bg-run."))
        self.addCleanup(shutil.rmtree, root)
        for name in ("rc", "log"):
            with open(os.path.join(root, name), "w") as f:
                f.write("0\n" if name == "rc" else "")
        with open(os.path.join(root, "target"), "w") as f:
            f.write("req-1\n")
        path = os.path.join(root, "request")
        for kind in ("a link to a regular file", "a dangling link", "a directory"):
            if kind == "a directory":
                os.mkdir(path)
            else:
                os.symlink(os.path.join(root, "target" if kind == "a link to a regular file" else "nope"), path)
            facts = execution.bg_run_facts(execution.substitution(self.far_at(root)))
            self.assertEqual(facts and facts["request"], "!", kind)
            os.rmdir(path) if kind == "a directory" else os.unlink(path)
        payload = bg_payload(self.far(rc="0\n", log="", request="req-1\n"))
        self.assertTrue(payload["evidence"].endswith("its request file binds /runs/run-3 on testbox to req-1"), payload)
        self.assertIn("is request req-2's run", bg_refusal(self.far(rc="0\n", log="", request="req-2\n")))

    def test_every_other_verdict(self) -> None:
        dead = subprocess.Popen(["true"])
        dead.wait()
        stopped = self.facts(pid=f"{dead.pid}\n", stopped="process group 1\n", log="exit: 0\n")
        self.assertEqual((stopped["wait"], stopped["sentinel"]), ("7", ""))  # STOPPED's log is not read
        self.assertEqual(bg_payload(self.far(pid=f"{dead.pid}\n", stopped="process group 1\n"))["verdict"], "cancelled")
        for files, want in (({"pid": f"{dead.pid}\n"}, "FROM-BG-RUN REFUSED: bg-run.sh wait: DIED"),
                            ({"pid": f"{os.getpid()}\n"}, "FROM-BG-RUN REFUSED: bg-run.sh wait: RUNNING"),
                            ({}, "FROM-BG-RUN REFUSED: bg-run.sh wait: STARTING"),
                            ({"rc": "0\n"}, "FROM-BG-RUN REFUSED: /runs/run-3 has an rc but no log"),
                            # An rc that is no status states no verdict: refused on the line, never read as a status.
                            ({"rc": "x\n", "log": ""}, "FROM-BG-RUN REFUSED: bg-run.sh wait exit 0: rc=x")):
            self.assertIn(want, bg_refusal(self.far(**files)), files)
        self.assertEqual(self.far_at("/nonexistent/ludics-from-bg-run"), "dir=0\n")
        # #2299: a directory `bg-run.sh new` made and no start has claimed yet is a run's; a plain one is not.
        parent = os.path.realpath(tempfile.mkdtemp(prefix="ludics-from-bg-run."))
        self.addCleanup(shutil.rmtree, parent)
        made = subprocess.run(["bash", self.BG_RUN, "new", parent], capture_output=True, text=True, check=True).stdout.strip()
        for path, no_record in ((made, False), (parent, True)):
            waiting = bg_conclude(self.far_at(path))
            assert isinstance(waiting, Refusal), waiting
            self.assertIn("bg-run.sh wait: STARTING", waiting.text)
            self.assertEqual(waiting.no_record, no_record, path)

    def test_the_hold_record_directly_under_it(self) -> None:
        """#2299: the closed rule of THE HOLD RECORD UNDER IT, over real directories."""
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-from-bg-run."))
        self.addCleanup(shutil.rmtree, root)
        for name, text in (("rc", "0\n"), ("log", "")):
            Path(root, name).write_text(text)

        def hold(at: str, dirty: str = "?? left\n") -> str:
            path = os.path.join(root, at)
            os.makedirs(path)
            for name, text in (("held", "execution hold\n"), ("dirty", dirty), ("head", "b" * 40 + "\n")):
                Path(path, name).write_text(text)
            return path

        def read() -> str:
            facts = execution.bg_run_facts(execution.substitution(self.far_at(root)))
            assert facts is not None
            self.assertEqual((facts["wait"], facts["said"].partition(" ")[0]), ("0", "rc=0"))
            return facts["hold"]

        self.assertEqual(read(), "")
        hold("a clean", "")
        hold("deep/er")
        hold(".hidden")
        hold("line\nbreak")
        for name in ("held", "dirty", "head"):
            os.unlink(os.path.join(hold(f"b-no-{name}"), name))
        linked = hold("c-link")
        os.rename(os.path.join(linked, "dirty"), os.path.join(root, "d"))
        os.symlink(os.path.join(root, "d"), os.path.join(linked, "dirty"))
        os.symlink(os.path.join(root, "deep", "er"), os.path.join(root, "c-linked"))
        os.mkfifo(os.path.join(root, "c-fifo"))
        self.assertEqual(read(), "")
        if os.getuid():
            closed = os.path.join(hold("d-closed"), "dirty")
            os.chmod(closed, 0)
            self.assertEqual(read(), "")
        hold("e two", "?? x\n M y\n")
        hold("f")
        self.assertEqual(read(), "2:e two")
        # A hold's record itself: its pid is the wrapper's, which bg-run.sh reads as a run that DIED.
        dead = subprocess.Popen(["true"])
        dead.wait()
        Path(root, "f", "pid").write_text(f"{dead.pid}\n")
        Path(root, "f", "request").write_text("-\n")
        self.assertIn("not a bg-run.sh directory: --from-run reads it", bg_refusal(self.far_at(os.path.join(root, "f"))))


class RunFacts(unittest.TestCase):
    """#657: FROM_RUN prints a test-run.sh record's facts and refuses nothing; the reading is fail-closed."""

    def test_a_record_reads_key_by_key(self) -> None:
        facts = run_record()
        self.assertEqual((facts["dir"], facts["exit"], facts["wt"], facts["pair"], facts["launched"]),
                         ("1", "0", "/w t", "both", "b" * 40))
        self.assertEqual(execution.run_facts("dir=0"), {"dir": "0"})
        self.assertEqual(execution.run_facts("dir=1\nmissing=exit\npart=0"), {"dir": "1", "missing": "exit", "part": "0"})

    def test_a_directory_with_none_of_a_records_files_is_no_record(self) -> None:
        """#2299: the far side tells a plain log directory from a record that is not whole."""
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-from-run."))
        self.addCleanup(shutil.rmtree, root)

        def refused(path: str) -> Refusal:
            done = subprocess.run(["bash", "-c", execution.FROM_RUN, "far", path, "b" * 40, ""], capture_output=True, text=True, check=False)
            facts = execution.run_facts(execution.substitution(done.stdout))
            assert facts is not None, done
            refusal = execution.run_unfinished(facts, "/r", "box")
            assert refusal is not None, facts
            return refusal

        self.assertTrue(refused(os.path.join(root, "nope")).no_record)
        Path(root, "log").write_text("exit: 0\n")
        self.assertTrue(refused(root).no_record)
        for name in ("held", "wt", "cmd", "exit"):
            Path(root, name).write_text("0\n")
            got = refused(root)
            self.assertEqual((got.no_record, "/r has no " in got.text), (False, True), name)
            os.unlink(os.path.join(root, name))

    def test_anything_but_its_own_shape_is_unreadable(self) -> None:
        full = run_text()
        for text in ("", "dir=2", "dir=1\nmissing=pid\npart=0", "dir=1\nmissing=exit", "dir=1\nmissing=exit\npart=2", "dir=0\nexit=0",
                     full.replace("gone=0\nrunner", "runner"), full.replace("\nwt=", "\nwt=x\nwt="),
                     full.replace("exit=0\nwt", "wt=/w t\nexit=0\nwt"), "junk\n" + full):
            self.assertIsNone(execution.run_facts(text), text)
        for over in ({"gone": "2"}, {"runner": "x"}, {"alive": "1 2"}, {"pair": "odd"}, {"dirty": "-1"},
                     {"rel": "near"}, {"known": "yes"}, {"rel": ""}, {"pair": "none"}, {"launched": "B" * 40},
                     {"held": "yes"}, {"held": ""}, {"held": "1", "runner": "0"}, {"outcome": "exited"},
                     {"hrequest": "r"}, {"held": "1", "runner": "none", "alive": "42", "outcome": "exited"}):
            self.assertIsNone(execution.run_facts(run_text(**over)), over)

    def test_launched_is_last_and_whole_so_a_head_file_injects_no_fact(self) -> None:
        facts = execution.run_facts(run_text(rel="", launched="b" * 40 + "\nexit=1\nknown=0"))
        assert facts is not None
        self.assertEqual((facts["exit"], facts["known"]), ("0", "1"))
        refused = execution.run_unfinished(facts, "/r", "box")
        assert refused is not None
        self.assertIn("/r/head holds 'bbbb", refused.text)
        self.assertIn("not one commit ID: a malformed record", refused.text)


class FromRunForms(unittest.TestCase):
    """#657's negative controls: on the one far side's facts, each form refuses what it refused
    before -- ``run_unfinished`` for both, ``from_run_refusal`` for --from-run alone."""

    SHA = "b" * 40
    UNFINISHED = (
        ({"dir": "0"}, "no run directory /r on box"),
        ({"dir": "1", "missing": "exit"}, "/r has no exit (the run is unfinished"),
        (run_record(exit="x"), "/r/exit holds 'x', not a status"),
        (run_record(exit=""), "/r/exit holds '', not a status"),
        (run_record(wt="", gone="1", runner="none", whead=""), "/r/wt names no worktree"),
        (run_record(runner="3"), "tools/test-run.sh status /r exit 3: not a finished run"),
        (run_record(runner="none", alive="42"), "supervisor pid 42 of /r is still alive"),
        (run_record(pair="irregular", rel="", launched=""), "/r/head or /r/dirty is not a regular file"),
        (run_record(pair="head", rel="", launched=""), "/r has a head but no dirty"),
        (run_record(pair="dirty", rel="", launched=""), "/r has a dirty but no head"),
        (run_record(launched="b" * 39, rel="same"), "/r/head holds '" + "b" * 39 + "', not one commit ID"),
        (run_record(launched="not-a-sha", rel=""), "/r/head holds 'not-a-sha', not one commit ID"),
        (run_record(held="irregular", runner="none"), "/r/held is not a regular file: a malformed record"),
        (run_record(held="1", runner="none"), "/r/outcome holds '', not how a hold's command ended"),
        (run_record(held="1", runner="none", outcome="exited 0"), "/r/outcome holds 'exited 0', not how"),
        (run_record(held="1", runner="none", outcome="signal 035"), "/r/outcome holds 'signal 035', not how"),
        (run_record(held="1", runner="none", outcome="exited", hrequest="-x"), "/r/request holds '-x', not a request id"),
        (run_record(held="1", runner="none", outcome="exited", hrequest="!"), "/r/request is absent or cannot be read"),
        (run_record(held="1", runner="none", outcome="exited", hrequest=""), "/r/request holds '', not a request id"),
    )

    def test_both_forms_refuse_a_record_with_no_verdict_or_a_malformed_one(self) -> None:
        for facts, want in self.UNFINISHED:
            for refused in (execution.from_run_refusal(facts, "/r", "box", self.SHA),
                            execution.standing_run_clause(facts, "/r", "box", "req")):
                assert isinstance(refused, Refusal), (facts, refused)
                self.assertEqual(refused.rc, 1)
                self.assertTrue(refused.text.startswith("FROM-RUN REFUSED: "), refused.text)
                self.assertIn(want, refused.text)

    def test_from_run_refuses_what_is_no_evidence_for_one_commit_and_standing_records_it(self) -> None:
        other = "c" * 40
        for over, want in (
            ({"gone": "1", "runner": "none", "whead": ""}, "recorded worktree '/w t' is gone"),
            ({"launched": other, "rel": "outside"}, f"/r/head records {other} as the revision launched, but the reported revision is {self.SHA}"),
            ({"launched": other, "rel": "ancestor"}, f"this run is evidence for {other}, not {self.SHA}"),
            ({"dirty": "2"}, "/r/dirty lists 2 uncommitted path(s) at launch"),
            ({"whead": ""}, "cannot read HEAD of '/w t'"),
            ({"known": "0"}, f"'/w t' does not contain the reported revision {self.SHA}"),
        ):
            refused = execution.from_run_refusal(run_record(**over), "/r", "box", self.SHA)
            assert refused is not None, over
            self.assertIn(want, refused.text)
            self.assertNotIsInstance(execution.standing_run_clause(run_record(**over), "/r", "box", "req"), Refusal)
        self.assertIsNone(execution.from_run_refusal(run_record(), "/r", "box", self.SHA))
        self.assertIsNone(execution.from_run_refusal(run_record(pair="none", rel="", launched=""), "/r", "box", self.SHA))

    def test_from_run_concludes_a_clean_record_as_before(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        moved = "d" * 40
        with mock.patch.object(execution, "run_on", return_value=execution.Done(0, run_text(whead=moved) + "\n")) as ran:
            done = execution.conclude_from_run(cfg, "/runs/r-1", "req", "testbox", self.SHA, "")
        self.assertEqual(ran.call_args.args[3], ["/runs/r-1", self.SHA, ""])
        assert isinstance(done, Payload), done
        data = json.loads(done.json)
        self.assertEqual((data["verdict"], data["observed_sha"], data["remote_checkout"], data["handle"], data["execution_host"]),
                         ("pass", self.SHA, "/w t", "test-run:r-1", "testbox"))
        self.assertEqual(data["evidence"], f"test-run.sh record /runs/r-1 on testbox: exit 0 published, no process remains;"
                         f" launched at {self.SHA} on a clean tree (the record's head and dirty); checkout head is now {moved}")
        for out, rc in (("dir=1\nexit=0", 0), ("", 1)):
            with mock.patch.object(execution, "run_on", return_value=execution.Done(rc, out)):
                refused = execution.conclude_from_run(cfg, "/runs/r-1", "req", "testbox", self.SHA, "")
            assert isinstance(refused, Refusal), out
            self.assertIn("FROM-RUN REFUSED: unreadable record facts from testbox", refused.text)


class HoldRecordForms(unittest.TestCase):
    """#870: an ``execution hold --record`` record (``held``) concludes off how its command ended
    (``outcome``), never its status alone, and its evidence names the hold; it concludes the
    request it ran under alone."""

    SHA = "b" * 40

    @staticmethod
    def held(**over: str) -> dict[str, str]:
        return run_record(**{"held": "1", "runner": "none", "outcome": "exited", "hrequest": "-", **over})

    def conclude(self, request: str = "req", **over: str) -> execution.Conclusion:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        text = run_text(**{"held": "1", "runner": "none", "outcome": "exited", "hrequest": "-", **over}) + "\n"
        with mock.patch.object(execution, "run_on", return_value=execution.Done(0, text)):
            return execution.conclude_from_run(cfg, "/runs/h-1", request, "testbox", self.SHA, "")

    def test_a_hold_record_concludes_on_how_its_command_ended(self) -> None:
        # The pairs that share a status are told apart by the outcome.
        for code, outcome, verdict in (
            ("0", "exited", "pass"), ("1", "exited", "fail"),
            ("124", "exited", "fail"), ("124", "deadline", "timeout"),
            ("143", "exited", "fail"), ("143", "signal TERM", "cancelled"), ("143", "interrupted TERM", "cancelled"),
            ("139", "signal SEGV", "fail"), ("142", "interrupted ALRM", "timeout"), ("142", "exited", "fail"),
            ("163", "signal 35", "fail"), ("163", "interrupted 35", "cancelled"),
        ):
            with self.subTest(code=code, outcome=outcome):
                done = self.conclude(exit=code, outcome=outcome)
                assert isinstance(done, Payload), done
                data = json.loads(done.json)
                self.assertEqual((data["verdict"], data["handle"], data["log"]), (verdict, "test-run:h-1", "/runs/h-1/log"))
                self.assertTrue(data["evidence"].startswith(
                    f"execution hold record /runs/h-1 on testbox: exit {code} ({outcome}) published"), data["evidence"])
                read = execution.standing_run_clause(self.held(exit=code, outcome=outcome), "/runs/h-1", "testbox", "req")
                assert not isinstance(read, Refusal), read
                self.assertEqual(read[0], verdict)
        # A test-run.sh record keeps its own vocabulary: 142 the cap, 124 a failure.
        self.assertEqual(execution.record_verdict(run_record(exit="142")), ("test-run.sh record", "timeout"))
        self.assertEqual(execution.record_verdict(run_record(exit="124")), ("test-run.sh record", "fail"))

    def test_a_hold_record_concludes_the_request_it_ran_under_alone(self) -> None:
        done = self.conclude(request="req-b", hrequest="req-a")
        assert isinstance(done, Refusal), done
        self.assertIn("/runs/h-1/request records the hold's request req-a, not req-b", done.text)
        self.assertIsInstance(self.conclude(request="req-a", hrequest="req-a"), Payload)
        self.assertIsInstance(self.conclude(request="req-b"), Payload)  # a bare hold's binding is "-"
        unread = self.conclude(request="req-b", hrequest="!")  # absent or unreadable: never unbound
        assert isinstance(unread, Refusal), unread
        self.assertIn("/runs/h-1/request is absent or cannot be read", unread.text)
        refused = execution.held_request_refusal(self.held(hrequest="req-a"), "/r", "req-b")
        assert refused is not None
        self.assertIn("this run is evidence for req-a", refused.text)
        standing = execution.standing_run_clause(self.held(hrequest="req-a"), "/r", "box", "req-b")
        assert isinstance(standing, Refusal), standing
        self.assertIn("/r/request records the hold's request req-a, not req-b", standing.text)

    def test_a_hold_record_without_its_launch_source_is_evidence_for_no_commit(self) -> None:
        facts = self.held(pair="none", rel="", launched="")
        refused = execution.from_run_refusal(facts, "/r", "box", self.SHA)
        assert refused is not None
        self.assertIn("/r is an execution hold record without head and dirty", refused.text)
        # A test-run.sh record without them is an older runner's, concluded on the reported --sha.
        self.assertIsNone(execution.from_run_refusal(run_record(pair="none", rel="", launched=""), "/r", "box", self.SHA))
        # The standing hand-back records the absence rather than refusing it, as for any record.
        read = execution.standing_run_clause(facts, "/r", "box", "req")
        assert not isinstance(read, Refusal), read
        self.assertIn("its record naming no launch revision", read[1])


class StandingHandback(unittest.TestCase):
    """``conclude --standing-handback`` (#605 item 3): what --from-run refuses becomes evidence."""

    RUN = "/runs/20261016T101010Z-1"

    @staticmethod
    def facts(**over: str) -> dict[str, str]:
        return run_record(**over)

    def clause(self, **over: str) -> tuple[str, str]:
        read = execution.standing_run_clause(self.facts(**over), self.RUN, "testbox", "req")
        assert not isinstance(read, Refusal), read
        return read

    def test_the_verdict_is_the_records_exit(self) -> None:
        for code, want in (("0", "pass"), ("1", "fail"), ("142", "timeout"), ("143", "cancelled")):
            self.assertEqual(self.clause(exit=code)[0], want, code)

    def test_a_clean_run_at_observed_sha_says_so(self) -> None:
        self.assertEqual(self.clause()[1], f"last batch: test-run.sh record {self.RUN} on testbox, exit 0 (pass),"
                         f" launched at {'b' * 40}, observed_sha itself on a clean tree")

    def test_what_from_run_refuses_is_recorded(self) -> None:
        _, text = self.clause(dirty="3", rel="outside", gone="1", runner="none", whead="")
        self.assertIn("over 3 uncommitted path(s) its dirty lists", text)
        self.assertIn("not in observed_sha's history (rewritten by a rebase, or never pushed)", text)
        self.assertIn("its recorded worktree /w t is gone", text)
        self.assertIn("an ancestor of observed_sha", self.clause(rel="ancestor")[1])

    def test_a_record_naming_no_revision_says_so(self) -> None:
        _, text = self.clause(pair="none", launched="", dirty="0", rel="")
        self.assertIn("its record naming no launch revision", text)

    def test_a_malformed_record_is_refused(self) -> None:
        for over in ({"exit": ""}, {"exit": "x"}, {"wt": ""}, {"launched": "b" * 39}, {"launched": "b" * 41}):
            read = execution.standing_run_clause(self.facts(**over), self.RUN, "testbox", "req")
            self.assertIsInstance(read, Refusal, over)

    def test_the_payload_without_a_run_carries_the_hand_backs_verdict(self) -> None:
        data = json.loads(execution.standing_handback("r-iterate", "testbox", "/w t", SHA, "all green", "fail", None))
        self.assertEqual((data["verdict"], data["observed_sha"], data["remote_checkout"], data["execution_host"]),
                         ("fail", SHA, "/w t", "testbox"))
        self.assertEqual(data["handle"], "standing-handback:r-iterate")
        self.assertTrue(data["log"])
        self.assertEqual(data["evidence"], "all green; standing hand-back, observed_sha read as HEAD of /w t on testbox;"
                         " verdict fail as the worker's hand-back reports it, no run record named")

    def test_the_payload_with_a_run_names_its_record(self) -> None:
        verdict, text = self.clause()
        data = json.loads(execution.standing_handback("r", "testbox", "/w t", SHA, "ok", verdict, (self.RUN, text)))
        self.assertEqual((data["handle"], data["log"]), ("test-run:20261016T101010Z-1", self.RUN + "/log"))
        self.assertTrue(data["evidence"].endswith("; " + text))

    def test_a_retry_reuses_the_recorded_conclusion_however_the_box_changed(self) -> None:
        verdict, text = self.clause()
        landed: dict[str, Any] = json.loads(execution.standing_handback("r", "testbox", "/w t", SHA, "ok", verdict, (self.RUN, text)))
        del landed["execution_host"]  # the registry checks it and records the rest
        rec = {"state": "concluded", "checkout": "/w t", "history": [{"action": "conclude", "data": landed}]}
        again = execution.recorded_handback(rec, "r", "/w t", "testbox", "ok", self.RUN, "")
        self.assertEqual(json.loads(again or "{}"), landed)
        self.assertIsNotNone(execution.recorded_handback(rec, "r", "/w t", "testbox", "ok", self.RUN, "pass"))
        # THE CHECKOUT's note for a record naming none is part of the lead, so its retry matches too.
        bare: dict[str, Any] = {"request_id": "r", "state": "concluded"}
        note = execution.unchecked_clause(bare)
        landed = json.loads(execution.standing_handback("r", "testbox", "/w t", SHA, "ok", verdict, (self.RUN, text), note))
        del landed["execution_host"]
        self.assertIn(", --observed-from unchecked: r records no checkout", landed["evidence"])
        bare["history"] = [{"action": "conclude", "data": landed}]
        self.assertEqual(json.loads(execution.recorded_handback(bare, "r", "/w t", "testbox", "ok", self.RUN, "") or "{}"),
                         landed)
        for call in (("r", "/w t", "testbox", "other words", self.RUN, ""), ("r", "/w t", "testbox", "ok", "/runs/other", ""),
                     ("r", "/w u", "testbox", "ok", self.RUN, ""), ("r", "/w t", "testbox", "ok", self.RUN, "fail"),
                     ("r", "/w t", "testbox", "ok", "", "pass")):
            self.assertIsNone(execution.recorded_handback(rec, *call), call)
        self.assertIsNone(execution.recorded_handback({**rec, "state": "running"}, "r", "/w t", "testbox", "ok", self.RUN, ""))


class Revisions(unittest.TestCase):
    """ludics-lite#561: a commit a payload names must exist in the request's repository on GitHub.
    No commit (422) and no repository (404) refuse (1); anything else is UNVERIFIED (4)."""

    GOOD = "c" * 40
    TYPO = "c" * 39 + "d"

    def test_a_commit_github_has_passes_and_the_call_names_the_repository(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(stdout=self.GOOD + "\n"))
            self.assertIsNone(revision.commit_refusal("o/r", "observed_sha", self.GOOD))
            self.assertEqual(gh.calls(), [["api", "--hostname", "github.com", f"repos/o/r/commits/{self.GOOD}", "-q", ".sha"]])

    def test_no_commit_refuses_naming_the_sha_and_where_it_was_checked(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(1, '{"status":"422"}', f"gh: No commit found for SHA: {self.TYPO} (HTTP 422)\n"))
            text, rc = revision.commit_refusal("o/r", "observed_sha", self.TYPO) or ("", 0)
        self.assertEqual(rc, 1)
        self.assertTrue(text.startswith(f"EXECUTION REFUSED: observed_sha {self.TYPO} is no commit of o/r (checked on GitHub: gh: No commit found"), text)

    def test_a_404_and_no_answer_are_unverified(self) -> None:
        with FakeTool("gh") as gh:
            # GitHub answers 404 for a private repository the token cannot see, too.
            gh.script(Answer(1, '{"status":"404"}', "gh: Not Found (HTTP 404)\n"))
            text, rc = revision.commit_refusal("o/r", "observed_sha", self.GOOD) or ("", 0)
            self.assertEqual(rc, 4)
            self.assertIn("(gh: Not Found (HTTP 404): no repository o/r, or one this box's gh token cannot see)", text)
            for answer in (Answer(1, "", "error connecting to api.github.com\ncheck your internet connection\n"),
                           Answer(1, "", "gh: Server Error (HTTP 502)\n"), Answer(1, "", "gh: Bad credentials (HTTP 401)\n"),
                           Answer(1, "", "unexpected end of JSON input\n"), Answer(4, "", "")):
                gh.script(answer)
                text, rc = revision.commit_refusal("o/r", "observed_sha", self.GOOD) or ("", 0)
                self.assertEqual(rc, 4, answer)
                self.assertTrue(text.startswith(f"EXECUTION UNVERIFIED github.com: observed_sha {self.GOOD} could not be checked in o/r ("), text)

    def test_a_422_that_is_not_no_commit_is_unverified(self) -> None:
        # GitHub's Get-a-commit also answers 422 for an endpoint it calls spammed.
        with FakeTool("gh") as gh:
            gh.script(Answer(1, "", "gh: Validation Failed: endpoint has been spammed (HTTP 422)\n"))
            _, rc = revision.commit_refusal("o/r", "observed_sha", self.GOOD) or ("", 0)
            self.assertEqual(rc, 4)
            gh.script(Answer(1, "", f"gh: No commit found for SHA: {self.TYPO} (HTTP 422)\n"))
            _, rc = revision.commit_refusal("o/r", "observed_sha", self.GOOD) or ("", 0)
            self.assertEqual(rc, 4, "a no-commit answer about another SHA proves nothing about this one")

    @unittest.skipIf(os.name == "nt", "the process-group kill is POSIX's")
    def test_a_call_that_never_returns_is_cut_at_the_bound_child_and_all(self) -> None:
        with FakeTool("gh") as gh:
            with open(os.path.join(gh.dir, "gh"), "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nsleep 30\n")
            started = time.monotonic()
            text, rc = revision.commit_refusal("o/r", "observed_sha", self.GOOD, timeout=1) or ("", 0)
            self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(rc, 4)
        self.assertIn("(gh: no answer in 1s)", text)

    def test_another_commit_answered_is_refused(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(stdout=self.TYPO + "\n"))
            text, rc = revision.commit_refusal("o/r", "observed_sha", self.GOOD) or ("", 0)
        self.assertEqual(rc, 1)
        self.assertIn(f"to {self.TYPO}, not that commit", text)

    def test_what_github_cannot_answer_is_refused_without_asking(self) -> None:
        with FakeTool("gh") as gh:
            for repo, sha, want in (("not a repo", self.GOOD, "is not <owner>/<name>"), ("o/r", "e" * 64, "SHA-256")):
                text, rc = revision.commit_refusal(repo, "observed_sha", sha) or ("", 0)
                self.assertEqual(rc, 1)
                self.assertIn(want, text)
            self.assertEqual(gh.calls(), [])

    def test_requested_revision_reads_only_hex_words(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(stdout=self.GOOD + "\n"))
            for rev in ("origin/main", "master", "origin/claude/issue-1034-x", f"origin/{self.GOOD}", f"{self.GOOD}^"):
                self.assertIsNone(revision.request_refusal({"repository": "o/r", "requested_revision": rev}), rev)
            self.assertEqual(gh.calls(), [])
            self.assertIsNone(revision.request_refusal({"repository": "o/r", "requested_revision": f"{self.GOOD} plus working diff"}))
            self.assertEqual(gh.calls(), [["api", "--hostname", "github.com", f"repos/o/r/commits/{self.GOOD}", "-q", ".sha"]])
            gh.script(Answer(stdout=self.GOOD + "\n"))
            for rev in ("f8e0721f0", self.GOOD.upper(), self.GOOD + "c"):
                text, rc = revision.request_refusal({"repository": "o/r", "requested_revision": rev}) or ("", 0)
                self.assertEqual(rc, 1, rev)
                self.assertIn("is not a full commit ID", text)
            self.assertEqual(gh.calls(), [])
            for request in (None, "x", {"repository": "o/r"}, {"repository": 1, "requested_revision": self.GOOD}):
                self.assertIsNone(revision.request_refusal(request))
            # A request id the registry already holds is the registry's to judge: nothing is asked.
            asked: list[str] = []
            held = {"request_id": "r-1", "repository": "o/r", "requested_revision": "f8e0721f0"}
            self.assertIsNone(revision.request_refusal(held, exists=lambda rid: asked.append(rid) is None))
            self.assertEqual((asked, gh.calls()), (["r-1"], []))
            self.assertIsNone(revision.request_refusal({"repository": "o/r", "requested_revision": "main"}, exists=lambda rid: asked.append(rid) is None))
            self.assertEqual(asked, ["r-1"], "a revision with no commit claim reads no record")


class BranchHead(unittest.TestCase):
    """ludics-lite#558: a head-of request's branch, read off GitHub at assignment."""

    GOOD = "c" * 40

    def test_the_branch_head_is_asked_of_the_exact_ref(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(stdout=self.GOOD + "\n"))
            self.assertEqual(revision.branch_head("o/r", "claude/w1015-558"), self.GOOD)
            self.assertEqual(gh.calls(), [["api", "--hostname", "github.com", "repos/o/r/git/ref/heads/claude/w1015-558", "-q", ".object.sha"]])

    def test_what_github_answers_otherwise(self) -> None:
        with FakeTool("gh") as gh:
            for answer, rc, want in (
                (Answer(rc=1, stdout='{"message":"Not Found"}', stderr="gh: Not Found (HTTP 404)\n"), 1, "GitHub has no branch topic in o/r"),
                (Answer(stdout="[]\n"), 1, "not one commit"),
                (Answer(rc=1, stderr="error connecting to api.github.com\n"), 4, "EXECUTION UNVERIFIED github.com: head-of:topic could not be resolved"),
            ):
                gh.script(answer)
                result = revision.branch_head("o/r", "topic")
                self.assertIsInstance(result, tuple)
                assert isinstance(result, tuple)
                self.assertEqual(result[1], rc, want)
                self.assertIn(want, result[0])
            gh.script(Answer(stdout=self.GOOD + "\n"))
            self.assertEqual(revision.branch_head("not a repo", "topic"), (
                "EXECUTION REFUSED: head-of:topic cannot be resolved: the request's repository 'not a repo' is not"
                " <owner>/<name> on GitHub; nothing recorded", 1))

    def test_git_is_asked_whether_a_branch_name_is_one(self) -> None:
        self.assertTrue(revision.git_branch_ok("claude/w1015-558"))
        for bad in ("HEAD", "a..b", "a/.b", "x.lock"):
            self.assertFalse(revision.git_branch_ok(bad), bad)

    def test_only_a_well_formed_head_of_request_follows_a_branch(self) -> None:
        self.assertEqual(revision.head_of({"requested_revision": "head-of:main"}), "main")
        for request in (None, {}, {"requested_revision": "origin/main"}, {"requested_revision": "head-of:a..b"}, {"requested_revision": 3}):
            self.assertIsNone(revision.head_of(request), request)


class IntegrationRecords(unittest.TestCase):
    """ludics-lite#401: only a coordinator's concluded, marked, non-standing correctness run at an
    exact SHA, for the repository compared without case, is a verdict source for the gate."""

    def test_only_marked_integration_runs_of_the_target_are_sources(self) -> None:
        records = [
            record("int-a", request={"repository": "Example/Project"}),
            record("int-b", request={"integration": False}),
            record("int-c", request={"repository": "o/r"}),
            record("int-d", verdict="timeout"),
            record("int-e", state="launching"),
            record("int-f", request={"transport": "subagent"}),
            record("int-g", request={"standing": True}),
            record("int-h", observed_sha="b" * 64),
            record("int-i", verdict="fail"),
        ]
        rows = integration_rows(records, "example/project")
        self.assertEqual(
            rows.split("\n"),
            [f"{SHA}\tpass\tint-a\t2026-10-05T00:00:00+00:00", f"{SHA}\tfail\tint-i\t2026-10-05T00:00:00+00:00"],
        )
        self.assertEqual(integration_rows([], "example/project"), "")


    def test_a_legs_row_names_its_leg_and_box_and_its_timeout_is_one(self) -> None:
        """THE INTEGRATION LEG (ludics#964): a leg that did not finish is a red one."""
        records = [record("leg-a", integration_leg="linux", request={"execution_host": "tuf"}),
                   record("leg-b", integration_leg="macos", verdict="timeout", request={"execution_host": "mx"}),
                   record("leg-c", integration_leg="macos", verdict="cancelled")]
        at = "2026-10-05T00:00:00+00:00"
        self.assertEqual(integration_rows(records, "example/project").split("\n"),
                         [f"{SHA}\tpass\tleg-a\t{at}\tlinux\ttuf", f"{SHA}\ttimeout\tleg-b\t{at}\tmacos\tmx"])


class IntegrationRecordsVerb(unittest.TestCase):
    """ludics-lite#811: ``execution integration-records`` prints the gate's own selection, the GPU
    loop's marked records with ``--pinned-backend``, and exits 3, printing nothing, on an unread
    registry. The listing is faked: the verb only reads, and no test touches the real registry."""

    RED, GREEN, OTHER = "b" * 40, "c" * 40, "d" * 40

    def records(self) -> list[dict[str, Any]]:
        gpu: dict[str, object] = {"integration": None, "purpose": "GPU integration loop, hip: tip"}
        return [
            record("cc-1", request={"repository": "Example/Project"}, observed_sha=self.GREEN),
            record("cc-2", verdict="fail", observed_sha=self.RED),
            record("cc-3", request={"transport": "subagent"}, observed_sha=self.OTHER),
            record("gpu-1", request=gpu, pinned_backend="hip", observed_sha=self.OTHER),
            record("gpu-2", request=gpu, observed_sha=self.RED),  # a pre-#793 cc run: unmarked
            record("gpu-3", request=gpu | {"standing": True}, pinned_backend="hip", observed_sha=self.RED),
            record("gpu-4", request=gpu, pinned_backend="cuda", observed_sha=self.RED),
        ]

    def run_verb(self, args: list[str], done: Done) -> tuple[int, str, str]:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        out, errs = io.StringIO(), io.StringIO()
        with mock.patch("ludics.fleetworker.gate.listing", return_value=done) as listed, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(errs):
            rc = execution.cmd_execution(cfg, ["integration-records", *args])
        listed.assert_called_once_with(cfg)
        return rc, out.getvalue(), errs.getvalue()

    def listed(self) -> Done:
        return Done(0, json.dumps(self.records()))

    def test_the_rows_are_the_gates_own(self) -> None:
        rc, out, _ = self.run_verb(["example/project"], self.listed())
        self.assertEqual(rc, 0)
        self.assertEqual(out, integration_rows(self.records(), "example/project") + "\n")
        self.assertEqual([line.split("\t")[2] for line in out.splitlines()], ["cc-1", "cc-2"])

    def test_verdict_and_shas_give_last_greens_candidates(self) -> None:
        self.assertEqual(self.run_verb(["example/project", "--verdict", "pass", "--shas"], self.listed()),
                         (0, self.GREEN + "\n", ""))
        self.assertEqual(self.run_verb(["EXAMPLE/project", "--shas", "--verdict", "fail"], self.listed()),
                         (0, self.RED + "\n", ""))
        self.assertEqual(self.run_verb(["o/r", "--shas"], self.listed()), (0, "", ""), "none is an empty output")

    def test_a_pinned_backend_reads_only_the_marked_gpu_loop_runs(self) -> None:
        self.assertEqual(self.run_verb(["example/project", "--pinned-backend", "hip", "--verdict", "pass", "--shas"],
                                       self.listed()), (0, self.OTHER + "\n", ""))
        rc, out, _ = self.run_verb(["example/project", "--pinned-backend", "cuda"], self.listed())
        self.assertEqual((rc, [line.split("\t")[2] for line in out.splitlines()]), (0, ["gpu-4"]))

    def test_a_narrowed_pinned_pass_is_never_a_candidate_and_a_full_one_still_is(self) -> None:
        # THE LOOP'S COVERAGE (ludics#1158): a targeted rerun keeps its pin, never the full loop.
        gpu: dict[str, object] = {"integration": None, "purpose": "GPU integration loop, hip: tip"}
        full, newer, narrowed_red = "e" * 40, "f" * 40, "1" * 40
        records = [*self.records(),  # gpu-1: a pinned pass from before the field, read as full
                   record("gpu-5", request=gpu, pinned_backend="hip", full_loop=True, observed_sha=full),
                   record("gpu-6", request=gpu, pinned_backend="hip", full_loop=False, observed_sha=newer),
                   record("gpu-7", request=gpu, pinned_backend="hip", full_loop=False, verdict="fail", observed_sha=narrowed_red),
                   record("gpu-8", request=gpu, pinned_backend="hip", full_loop="true", observed_sha=newer)]
        done = Done(0, json.dumps(records))
        self.assertEqual(self.run_verb(["example/project", "--pinned-backend", "hip", "--verdict", "pass", "--shas"], done),
                         (0, f"{self.OTHER}\n{full}\n", ""))
        rc, out, _ = self.run_verb(["example/project", "--pinned-backend", "hip"], done)
        self.assertEqual((rc, [line.split("\t")[2] for line in out.splitlines()]), (0, ["gpu-1", "gpu-5"]),
                         "a narrowed red is no row of the backend's either")
        self.assertEqual(self.run_verb(["example/project"], done)[1], integration_rows(self.records(), "example/project") + "\n",
                         "the cc loop's rows are unchanged")

    # THE COVERING TIP (ludics#941). The default branch's landings, oldest first: L0 (the older history),
    # L1, L2 (which merged the pull request's commit PR), L3, L4 (its head).
    L = [f"{n}" * 40 for n in range(5)]
    PR = "9" * 40
    PARENTS = {L[1]: L[0], PR: L[0], L[2]: L[1], L[3]: L[2], L[4]: L[3]}

    def github(self, path: str, _query: str, _timeout: float) -> list[str] | str:
        """GitHub's compare of ``PARENTS``, two commits a page whatever per_page asks."""
        if path.endswith("/commits/HEAD"):
            return [self.L[4]]
        found = re.fullmatch(r"repos/example/project/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})\?per_page=100&page=([0-9]+)", path)
        assert found, path
        sha, head, page = found.group(1), found.group(2), int(found.group(3))
        self.assertEqual(head, self.L[4], "every page is of one head")
        after = {self.L[0]: [self.L[1], self.PR, *self.L[2:]], self.L[1]: [self.PR, *self.L[2:]], self.L[2]: self.L[3:],
                 self.L[3]: [self.L[4]], self.L[4]: [], self.PR: [self.L[1], *self.L[2:]]}
        if sha not in after:
            return "gh: Not Found (HTTP 404)" if sha == "e" * 40 else ["diverged", "3", "x y"]
        return ["ahead" if after[sha] else "identical", str(len(after[sha])),
                *(f"{c} {self.PARENTS[c]}" for c in after[sha][2 * page - 2:2 * page])]

    def covering(self, sha: str, *args: str, records: list[dict[str, Any]] | None = None) -> tuple[int, str, str]:
        def judged(rid: str, tip: str, hour: int, **more: Any) -> dict[str, Any]:
            return record(rid, observed_sha=tip, handle=f"bg-run:tuf:/runs/{rid}", updated_at=f"2026-10-05T{hour:02}:00:00+00:00", **more)
        gpu: dict[str, object] = {"integration": None, "purpose": "GPU integration loop, metal: tip"}
        held = records if records is not None else [
            judged("cc-9", self.L[3], 9),  # listed first, concluded last
            judged("cc-1", self.L[1], 1), judged("cc-2", self.L[2], 2, verdict="fail"), judged("cc-3", self.L[3], 3),
            judged("branch", "7" * 40, 2), judged("metal-1", self.L[4], 4, request=gpu, pinned_backend="metal", full_loop=True)]
        with mock.patch.object(gate, "github", side_effect=self.github):
            return self.run_verb(["example/project", "--covering", sha, *args], Done(0, json.dumps(held)))

    def test_covering_names_the_pass_that_first_covered_a_landing(self) -> None:
        def row(tip: str, rid: str, hour: int) -> tuple[int, str, str]:
            return 0, f"{tip}\tpass\t{rid}\t2026-10-05T{hour:02}:00:00+00:00\ttuf:/runs/{rid}\n", ""
        self.assertEqual(self.covering(self.L[1]), row(self.L[1], "cc-1", 1), "a pass at the landing itself covers it")
        self.assertEqual(self.covering(self.L[2]), row(self.L[3], "cc-3", 3), "a red covers nothing, the next tip's first pass does")
        self.assertEqual(self.covering(self.L[0]), row(self.L[1], "cc-1", 1), "every page is read")
        self.assertEqual(self.covering(self.L[2], "--shas"), (0, self.L[3] + "\n", ""))
        self.assertEqual(self.covering(self.L[1], "--pinned-backend", "metal"), row(self.L[4], "metal-1", 4), "a backend is any name")

    def test_covering_tells_not_yet_no_landing_and_unread_apart(self) -> None:
        for sha, rc, why in ((self.L[4], 1, "no pass covers"), (self.PR, 1, "is no landing"), ("d" * 40, 1, "is no landing"),
                             ("e" * 40, 3, "is unknown")):
            with self.subTest(sha=sha):
                got = self.covering(sha)
                self.assertEqual(got[:2], (rc, ""))
                self.assertIn(why, got[2])
        def short(path: str, *_: object) -> list[str]:
            return [self.L[4]] if path.endswith("/commits/HEAD") else ["ahead", "3"]
        with self.subTest("a page short of its own total"), mock.patch.object(self, "github", side_effect=short):
            self.assertEqual(self.covering(self.L[1])[:2], (3, ""))

    def test_a_credited_pass_keeps_its_tip_and_names_the_execution_it_cites(self) -> None:
        ran = record("cc-1", observed_sha=self.L[1], handle="bg-run:tuf:/runs/one")
        for citation, where in (("cc-1", "tuf:/runs/one"), ("worker:/runs/two", "worker:/runs/two")):
            with self.subTest(citation):
                credit = record("cc-2", observed_sha=self.L[3], handle=f"credit:{citation}", updated_at="2026-10-05T03:00:00+00:00",
                                credit={"sha": self.L[1], "record": citation})
                self.assertEqual(self.covering(self.L[2], records=[ran, credit]),
                                 (0, f"{self.L[3]}\tpass\tcc-2\t2026-10-05T03:00:00+00:00\tcredit:{citation}\t{where}\n", ""))

    def test_covering_takes_one_leg_and_no_red(self) -> None:
        legs = [record("leg-a", integration_leg="linux", observed_sha=self.L[4], handle="test-run:x", request={"execution_host": "tuf"})]
        with self.assertRaises(cli.Exit) as caught:
            self.covering(self.L[1], records=legs)
        self.assertIn("--covering over the records of integration legs linux", caught.exception.message)
        self.assertEqual(self.covering(self.L[1], "--leg", "linux", records=legs)[1],
                         f"{self.L[4]}\tpass\tleg-a\t2026-10-05T00:00:00+00:00\tlinux\ttuf\ttest-run:x\n")
        for bad in (["--covering", "abc123"], ["--covering", self.L[1], "--verdict", "fail"]):
            with self.subTest(bad), self.assertRaises(cli.Exit) as caught, contextlib.redirect_stderr(io.StringIO()):
                gate.cmd_integration_records(load_config("/nonexistent/x/scripts/fleet-worker.sh", {}, host="t"), ["example/project", *bad])
            self.assertEqual(caught.exception.rc, 2)

    def test_a_last_green_read_over_legs_names_the_leg(self) -> None:
        """A commit one leg passed is not green, so --shas over legs is refused without --leg (ludics#964)."""
        done = Done(0, json.dumps([record("leg-a", integration_leg="linux", observed_sha=self.GREEN),
                                   record("leg-b", integration_leg="macos", observed_sha=self.OTHER)]))
        for args in (["--verdict", "pass", "--shas"], ["--shas"]):
            with self.assertRaises(cli.Exit) as caught:
                self.run_verb(["example/project", *args], done)
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn("integration legs linux, macos: name one with --leg", caught.exception.message)
        self.assertEqual(self.run_verb(["example/project", "--verdict", "pass", "--shas", "--leg", "macos"], done),
                         (0, self.OTHER + "\n", ""))
        rc, out, _ = self.run_verb(["example/project", "--leg", "linux"], done)
        self.assertEqual((rc, [line.split("\t")[2] for line in out.splitlines()]), (0, ["leg-a"]))

    def test_an_unread_registry_is_exit_3_with_nothing_printed(self) -> None:
        for done in (Done(1, ""), Done(0, "not json"), Done(0, '{"a": 1}')):
            rc, out, errs = self.run_verb(["example/project", "--verdict", "pass", "--shas"], done)
            self.assertEqual((rc, out), (3, ""), done)
            self.assertIn("could not be read; unknown, not empty", errs)

    def test_usage(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        for bad in ([], ["example"], ["--shas"], ["o/r", "--verdict"], ["o/r", "--verdict", "timeout"],
                    ["o/r", "--pinned-backend"], ["o/r", "--pinned-backend", "-x"], ["o/r", "--active"],
                    ["o/r", "--leg"], ["o/r", "--leg", "Mac"], ["o/r", "--leg", "mac", "--pinned-backend", "cc"]):
            with mock.patch("ludics.fleetworker.gate.listing") as listed, self.assertRaises(cli.Exit) as caught, \
                    contextlib.redirect_stderr(io.StringIO()):
                execution.cmd_execution(cfg, ["integration-records", *bad])
            self.assertEqual(caught.exception.rc, 2, bad)
            listed.assert_not_called()


class WindowPayload(unittest.TestCase):
    """jq's ``{box: $box, request: .}`` over a stream: one line per value, nothing for none, and
    only text that does not parse is the command line's refusal."""

    def payload(self, text: str) -> str:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(text)
        try:
            return window_payload(["window", "tbox", f.name])
        finally:
            os.unlink(f.name)

    def test_each_value_is_one_wrapped_line(self) -> None:
        self.assertEqual(self.payload('{"a":1}'), '{"box":"tbox","request":{"a":1}}')
        self.assertEqual(self.payload('{"a":1}\n{"b":2}\n'),
                         '{"box":"tbox","request":{"a":1}}\n{"box":"tbox","request":{"b":2}}')
        self.assertEqual(self.payload(' \n\t'), "")

    def test_text_that_does_not_parse_is_a_usage_refusal(self) -> None:
        for text in ("not json", '{"a":1} trailing', '{"a":'):
            with self.assertRaises(cli.Exit) as caught:
                self.payload(text)
            self.assertEqual(caught.exception.rc, 2, text)


class WindowCase(unittest.TestCase):
    """The window cases' fixture: a one-request reservation file, the config, and ``run_window``, which
    drives ``cmd_execution`` with the registry's answers queued and a monotonic clock only the sleeps
    (and a given ask's own time) move. It holds no case of its own."""

    def setUp(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write('{"request_id":"w2"}')
        self.file = f.name

    def tearDown(self) -> None:
        os.unlink(self.file)

    def cfg(self, **env: str) -> Any:
        return load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", env, host="testbox")

    def run_window(self, answers: list[Any], words: list[str] | None = None, delays: list[float] | None = None, *,
                   endpoint_map: str | None = "", resolve: bool = False,
                   **env: str) -> tuple[int, str, str, list[Any], list[float]]:
        calls: list[Any] = []
        slept: list[float] = []
        clock = [1000.0]  # the monotonic clock, moved only by the sleeps

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            clock[0] += seconds

        def unresolved(cfg: Any, payload: str, action: str, *, refusal_status: int = 1) -> tuple[str, str]:
            return payload, ""

        def run_on(cfg: Any, box: str, script: str, argv: list[str], capture: bool = False) -> Any:
            # The payload is the script's fd-3 line, argv only says so (ludics-lite#636).
            self.assertEqual(argv[6], PAYLOAD_ON_FD)
            framed = script.split("3<<'FLEET_EXECUTION_PY_PAYLOAD' <<'FLEET_EXECUTION_PY'\n", 1)[1].split("\n", 1)[0]
            calls.append(json.loads(json.loads(framed)))
            clock[0] += delays.pop(0) if delays else 0.0  # the ask's own time, when given
            return answers.pop(0)

        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.object(execution, "check_identity"), mock.patch.object(execution, "checked_request"),
              mock.patch.object(execution, "with_resolution", side_effect=execution.with_resolution if resolve else unresolved),
              mock.patch.object(execution, "endpoint_map", return_value=endpoint_map),
              mock.patch.object(execution, "my_token", return_value="tok"),
              mock.patch.object(execution, "coordinator_id", return_value="coord"),
              mock.patch.object(execution, "execution_refresh"),
              mock.patch.object(execution, "run_on", side_effect=run_on),
              mock.patch.object(execution.time, "sleep", side_effect=sleep),
              mock.patch.object(execution.time, "monotonic", side_effect=lambda: clock[0]),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            rc = execution.cmd_execution(self.cfg(**env), ["window", *(words or []), "testbox", self.file])
        return rc, out.getvalue(), err.getvalue(), calls, slept


class WindowGap(WindowCase):
    """ludics-lite#667: ``execution window`` asks for FLEET_WINDOW_GAP (or none with ``--no-gap``),
    and waits out the registry's gap answer (exit 3) with no lock held before asking again."""

    def test_the_gap_is_the_knob_or_none_with_no_gap_right_after_window(self) -> None:
        cfg = self.cfg()
        self.assertEqual(execution.window_gap(cfg, ["window", "b", "f"]), (["window", "b", "f"], 60))
        self.assertEqual(execution.window_gap(self.cfg(FLEET_WINDOW_GAP=""), ["window", "b", "f"])[1], 60)
        self.assertEqual(execution.window_gap(self.cfg(FLEET_WINDOW_GAP="0"), ["window", "b", "f"])[1], 0)
        self.assertEqual(execution.window_gap(cfg, ["window", "--no-gap", "b", "f"]), (["window", "b", "f"], 0))
        self.assertEqual(execution.window_gap(cfg, ["window", "b", "--no-gap", "f"])[0], ["window", "b", "--no-gap", "f"],
                         "anywhere else it is a word window_payload refuses")
        for bad in ("soon", "-1", "1.5"):
            with self.assertRaises(cli.Exit) as caught, contextlib.redirect_stderr(io.StringIO()):
                execution.window_gap(self.cfg(FLEET_WINDOW_GAP=bad), ["window", "b", "f"])
            self.assertEqual(caught.exception.rc, 2, bad)

    def test_the_payload_carries_a_gap_only_when_there_is_one(self) -> None:
        self.assertEqual(window_payload(["window", "tbox", self.file], 60), '{"box":"tbox","request":{"request_id":"w2"},"gap":60}')
        self.assertEqual(window_payload(["window", "tbox", self.file], 0), '{"box":"tbox","request":{"request_id":"w2"}}')

    def test_the_deadline_comes_right_after_window_and_rides_beside_the_request(self) -> None:
        # ludics-lite#737: --deadline <seconds>, after --no-gap when both are given.
        cfg = self.cfg()
        args, gap = execution.window_gap(cfg, ["window", "--no-gap", "--deadline", "7200", "tbox", self.file])
        self.assertEqual(execution.window_deadline(args), (["window", "tbox", self.file], 7200))
        self.assertEqual(execution.window_deadline(["window", "tbox", self.file]), (["window", "tbox", self.file], None))
        self.assertEqual(window_payload(["window", "tbox", self.file], gap, 7200),
                         '{"box":"tbox","request":{"request_id":"w2"},"deadline":7200}')
        self.assertEqual(window_payload(["window", "tbox", self.file], 60, 90),
                         '{"box":"tbox","request":{"request_id":"w2"},"deadline":90,"gap":60}')
        for bad in (["window", "--deadline"], ["window", "--deadline", "0", "b", "f"], ["window", "--deadline", "1.5", "b", "f"],
                    ["window", "--deadline", "-1", "b", "f"], ["window", "--deadline", "soon", "b", "f"]):
            with self.assertRaises(cli.Exit) as caught:
                execution.window_deadline(bad)
            self.assertEqual(caught.exception.rc, 2, bad)
            self.assertIn("--deadline takes a positive whole number of seconds", caught.exception.message)

    def test_only_the_registrys_gap_answer_is_waited_out(self) -> None:
        answer = '{"gap":{"box":"b","after":"w1","ago":3,"gap":60,"wait":57,"standing":["s"]}}'
        self.assertEqual(execution.gap_wait(execution.Done(3, answer)), 57)
        for done in (execution.Done(0, answer), execution.Done(1, answer), execution.Done(3, "nope"),
                     execution.Done(3, '{"gap":{"wait":0}}'), execution.Done(3, '{"gap":{"wait":true}}'),
                     execution.Done(3, '{"gap":{"wait":"5"}}'), execution.Done(3, "[]")):
            self.assertIsNone(execution.gap_wait(done), done)

    def test_unread_endpoint_map_refuses_window_before_dispatch_even_during_assignment(self) -> None:
        for step in ("", "1"):
            with self.subTest(step=step), mock.patch.dict(os.environ, {execution.ASSIGN_STEP_ENV: step}):
                self.assertEqual(self.run_window([], endpoint_map=None), (1, "", "", [], []))

    def test_a_checked_head_moving_during_the_gap_cannot_open_the_window(self) -> None:
        checked = "a" * 40
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump({"request_id": "w2", "repository": "o/r", "requested_revision": "head-of:topic",
                       "inputs": ["src/"], "resolved_revision": checked}, f)
        opened = execution.Done(0, '{"request_id":"w2"}')
        answers = [execution.Done(3, '{"gap":{"wait":10}}'), opened]
        with (mock.patch.dict(os.environ, {execution.ASSIGN_STEP_ENV: "1"}),
              mock.patch.object(execution, "held", return_value=False),
              mock.patch.object(revision, "branch_head", side_effect=[checked, "b" * 40]) as reads,
              self.assertRaises(cli.Exit) as stopped):
            self.run_window(answers, resolve=True)
        self.assertEqual(stopped.exception.rc, 5)
        self.assertEqual(reads.call_count, 2)
        self.assertEqual(answers, [opened])

    def test_a_gap_answer_is_waited_then_asked_again_and_the_record_printed_once(self) -> None:
        gap = execution.Done(3, '{"gap":{"box":"testbox","after":"w1","ago":50,"gap":60,"wait":10,"standing":["s"]}}')
        opened = execution.Done(0, '{"request_id":"w2"}')
        rc, out, err, calls, slept = self.run_window([gap, opened])
        self.assertEqual((rc, out, slept), (0, '{"request_id":"w2"}\n', [10]))
        self.assertEqual([c.get("gap") for c in calls], [60, 50])
        self.assertEqual(err, "EXECUTION WINDOW testbox: waiting 10s, then opening the window (FLEET_WINDOW_GAP=60;"
                              " --no-gap opens it at once)\n")
        rc, _, _, calls, slept = self.run_window([opened], ["--no-gap"])
        self.assertEqual((rc, slept, "gap" in calls[0]), (0, [], False))
        rc, _, _, calls, slept = self.run_window([gap, gap, opened])
        self.assertEqual((rc, slept, [c.get("gap") for c in calls]), (0, [10, 10], [60, 50, 40]),
                         "each retry asks for the gap less what was waited")
        future = execution.Done(3, '{"gap":{"box":"testbox","after":"w1","ago":0,"gap":60,"wait":60,"standing":["s"]}}')
        rc, _, _, calls, slept = self.run_window([future, opened])
        self.assertEqual((rc, slept, "gap" in calls[1]), (0, [60], False), "a whole gap waited asks for none")
        rc, out, _, calls, slept = self.run_window([execution.Done(3, '{"gap":{"wait":70}}'), future])
        self.assertEqual((rc, slept, len(calls)), (3, [60], 2), "never more than the gap, whatever is answered")
        self.assertIn('"wait":60', out)
        rc, out, _, _, slept = self.run_window([execution.Done(1, "")])
        self.assertEqual((rc, out, slept), (1, "", []), "a refusal is no gap")


class WindowPendingWait(WindowCase):
    """ludics#1208, THE PENDING WAIT: ``execution window --wait-pending <seconds>`` asks again at each
    poll while the registry answers pending, until the window opens or the bound runs out."""

    PENDING = execution.Done(3, '{"pending":{"box":"testbox","id":"w2","blockers":["leg"],"expires":"2026-11-18T12:30:00+00:00"}}')
    OPENED = execution.Done(0, '{"request_id":"w2"}')

    def test_the_flag_comes_after_the_deadline_and_reads_the_poll_only_with_it(self) -> None:
        cfg = self.cfg(FLEET_WINDOW_PENDING_POLL="soon")
        self.assertEqual(execution.window_wait_pending(cfg, ["window", "b", "f"]), (["window", "b", "f"], 0, 60),
                         "without the flag the knob is never read")
        args, _ = execution.window_deadline(["window", "--deadline", "90", "--wait-pending", "600", "b", "f"])
        self.assertEqual(execution.window_wait_pending(self.cfg(), args), (["window", "b", "f"], 600, 60))
        self.assertEqual(execution.window_wait_pending(self.cfg(FLEET_WINDOW_PENDING_POLL=""), args)[2], 60)
        for bad in (["window", "--wait-pending"], ["window", "--wait-pending", "0", "b", "f"],
                    ["window", "--wait-pending", "1.5", "b", "f"], ["window", "--wait-pending", "soon", "b", "f"]):
            with self.assertRaises(cli.Exit) as caught:
                execution.window_wait_pending(self.cfg(), bad)
            self.assertEqual(caught.exception.rc, 2, bad)
            self.assertIn("--wait-pending takes a positive whole number of seconds", caught.exception.message)
        self.assertEqual(execution.window_wait_pending(self.cfg(FLEET_WINDOW_PENDING_POLL="900"), args)[2], 900)
        for poll in ("0", "901", "soon", "-1"):
            with self.assertRaises(cli.Exit) as caught:
                execution.window_wait_pending(self.cfg(FLEET_WINDOW_PENDING_POLL=poll), ["window", "--wait-pending", "9", "b", "f"])
            self.assertEqual(caught.exception.rc, 2, poll)
            self.assertIn("FLEET_WINDOW_PENDING_POLL must be a whole number of seconds from 1 to 900", caught.exception.message)

    def test_only_the_registrys_pending_answer_is_waited_on(self) -> None:
        self.assertEqual(execution.pending_answer(self.PENDING),
                         {"box": "testbox", "id": "w2", "blockers": ["leg"], "expires": "2026-11-18T12:30:00+00:00"})
        gap = execution.Done(3, '{"gap":{"box":"testbox","wait":10}}')
        for done in (gap, execution.Done(0, self.PENDING.out), execution.Done(1, self.PENDING.out),
                     execution.Done(3, "nope"), execution.Done(3, '{"pending":true}'), execution.Done(3, "[]"),
                     execution.Done(UNREACHABLE, self.PENDING.out)):
            self.assertIsNone(execution.pending_answer(done), done)

    def test_a_pending_window_asked_again_opens_within_the_bound(self) -> None:
        rc, out, err, calls, slept = self.run_window([self.PENDING, self.PENDING, self.OPENED],
                                                     ["--no-gap", "--wait-pending", "300"])
        self.assertEqual((rc, out, slept, len(calls)), (0, '{"request_id":"w2"}\n', [60, 60], 3))
        self.assertEqual(calls[0], calls[2], "each ask carries the same payload")
        self.assertEqual(err, "EXECUTION WINDOW testbox: w2 pending; asking again every 60s for up to 300s (--wait-pending)\n")
        rc, _, _, calls, slept = self.run_window([self.PENDING, self.OPENED], ["--no-gap", "--wait-pending", "300"],
                                                 FLEET_WINDOW_PENDING_POLL="5")
        self.assertEqual((rc, slept, len(calls)), (0, [5], 2), "the poll is the knob's")

    def test_a_bound_that_runs_out_answers_pending_after_a_last_ask(self) -> None:
        rc, out, err, calls, slept = self.run_window([self.PENDING] * 4, ["--no-gap", "--wait-pending", "150"])
        self.assertEqual((rc, out, slept, len(calls)), (3, self.PENDING.out + "\n", [60, 60, 30], 4),
                         "the last ask is made when the bound is spent, so it renews the mark")
        self.assertTrue(err.endswith("EXECUTION WINDOW testbox: w2 still pending after 150s (--wait-pending);"
                                     " its mark stands until 2026-11-18T12:30:00+00:00\n"), err)

    def test_a_reply_past_the_bound_to_an_earlier_ask_is_asked_again(self) -> None:
        # The second ask is made at 60 s of a 65 s bound, and its reply arrives at 66 s: that ask was
        # not the last, so the window is asked for again at once, and opens.
        rc, out, _, calls, slept = self.run_window([self.PENDING, self.PENDING, self.OPENED],
                                                   ["--no-gap", "--wait-pending", "65"], delays=[0, 6, 0])
        self.assertEqual((rc, out, slept, len(calls)), (0, '{"request_id":"w2"}\n', [60], 3))

    def test_the_plain_form_answers_pending_once(self) -> None:
        rc, out, err, calls, slept = self.run_window([self.PENDING], ["--no-gap"])
        self.assertEqual((rc, out, err, slept, len(calls)), (3, self.PENDING.out + "\n", "", [], 1))
        rc, _, _, calls, slept = self.run_window([self.PENDING])
        self.assertEqual((rc, slept, len(calls)), (3, [], 1), "a gap asked for waits for no pending answer either")

    def test_the_gap_and_the_pending_wait_take_turns_and_any_other_answer_ends_it(self) -> None:
        gap = execution.Done(3, '{"gap":{"box":"testbox","after":"w1","ago":50,"gap":60,"wait":10,"standing":["s"]}}')
        rc, _, _, calls, slept = self.run_window([self.PENDING, gap, self.PENDING, self.OPENED], ["--wait-pending", "300"])
        self.assertEqual((rc, slept, [c.get("gap") for c in calls]), (0, [60, 10, 60], [60, 60, 50, 50]),
                         "a pending ask asks for the gap left; the gap is waited out between pending asks")
        rc, out, _, calls, slept = self.run_window([self.PENDING, execution.Done(1, "")], ["--no-gap", "--wait-pending", "300"])
        self.assertEqual((rc, out, slept, len(calls)), (1, "", [60], 2), "a refusal ends the wait")


class EndpointMap(unittest.TestCase):
    """#1076: only lstat's ENOENT is "no wake-lab.sh", the one case that degrades to an empty map
    (no alias check, no lane lock); anything else at that path, or a lookup that fails, refuses."""

    def setUp(self) -> None:
        self.checkout = os.path.realpath(tempfile.mkdtemp(prefix="ludics-endpoint-map."))
        os.makedirs(os.path.join(self.checkout, "scripts"))
        self.wake = os.path.join(self.checkout, "scripts", "wake-lab.sh")
        self.cfg = load_config(os.path.join(self.checkout, "issue-wave", "scripts", "fleet-worker.sh"), {},
                               host="testbox")

    def tearDown(self) -> None:
        os.chmod(os.path.join(self.checkout, "scripts"), 0o700)
        shutil.rmtree(self.checkout)

    def endpoint_map(self) -> tuple[str | None, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            found = execution.endpoint_map(self.cfg)
        return found, err.getvalue()

    def test_a_missing_wake_lab_degrades_loudly(self) -> None:
        found, err = self.endpoint_map()
        self.assertEqual(found, "")
        self.assertIn("EXECUTION WARNING: no endpoint map (", err)

    def test_a_looping_or_dangling_link_is_a_map_that_refuses(self) -> None:
        for target in ("wake-lab.sh", "nowhere"):
            with self.subTest(target):
                os.symlink(target, self.wake)
                found, err = self.endpoint_map()
                os.unlink(self.wake)
                self.assertIsNone(found, err)
                self.assertIn("EXECUTION REFUSED:", err)
                self.assertNotIn("EXECUTION WARNING", err)

    @unittest.skipIf(os.geteuid() == 0, "root searches past a mode: the EACCES case needs an unprivileged user")
    def test_a_wake_lab_that_cannot_be_looked_up_refuses(self) -> None:
        open(self.wake, "w").close()
        os.chmod(os.path.join(self.checkout, "scripts"), 0o600)  # readable, not searchable
        found, err = self.endpoint_map()
        self.assertIsNone(found, err)
        self.assertIn("cannot be looked up (Permission denied)", err)


class CallerPythonpath(unittest.TestCase):
    """scripts/py's notes put the caller's PYTHONPATH and PYTHONCOERCECLOCALE back for every child
    of an entry point."""

    def test_the_note_restores_set_empty_and_unset(self) -> None:
        env = {"PYTHONPATH": "/checkout/lib", "LUDICS_CALLER_PYTHONPATH": "=/mine"}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {"PYTHONPATH": "/mine"})
        env = {"PYTHONPATH": "/checkout/lib", "LUDICS_CALLER_PYTHONPATH": "="}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {"PYTHONPATH": ""})
        env = {"PYTHONPATH": "/checkout/lib", "LUDICS_CALLER_PYTHONPATH": ""}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {})
        env = {"PYTHONPATH": "/checkout/lib"}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {"PYTHONPATH": "/checkout/lib"})

    def test_the_locale_coercion_switch_is_put_back_too(self) -> None:
        # scripts/py exports PYTHONCOERCECLOCALE=0 for its own interpreter; a local far side, a
        # batch, a hook must see the caller's value -- here none at all -- as under the bash.
        env = {"PYTHONCOERCECLOCALE": "0", "LUDICS_CALLER_PYTHONCOERCECLOCALE": ""}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {})
        env = {"PYTHONCOERCECLOCALE": "0", "LUDICS_CALLER_PYTHONCOERCECLOCALE": "=warn"}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {"PYTHONCOERCECLOCALE": "warn"})
        env = {"PYTHONCOERCECLOCALE": "0"}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {"PYTHONCOERCECLOCALE": "0"})

    def test_the_forwards_arg_conversion_switch_is_the_callers_again(self) -> None:
        # pr-review.sh's Git Bash forward turns MSYS's argument rewriting off for this interpreter
        # only; the bridge's bash must rewrite its own native children's arguments as before.
        env = {"MSYS2_ARG_CONV_EXCL": "*", "LUDICS_CALLER_ARG_CONV_EXCL": ""}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {})
        env = {"MSYS2_ARG_CONV_EXCL": "*", "LUDICS_CALLER_ARG_CONV_EXCL": "=--foo"}
        cli.restore_caller_environment(env)
        self.assertEqual(env, {"MSYS2_ARG_CONV_EXCL": "--foo"})

    def test_the_git_bash_pid_is_this_interpreters_alone(self) -> None:
        # scripts/py's $$ names this interpreter: it is kept for own_pid, and a child never sees it.
        env = {"LUDICS_SHELL_PID": "2380"}
        with mock.patch.object(proc, "_shell_pid", None):
            cli.restore_caller_environment(env)
            self.assertEqual((env, proc.own_pid()), ({}, 2380))
        with mock.patch.object(proc, "_shell_pid", None):
            cli.restore_caller_environment({})
            self.assertEqual(proc.own_pid(), os.getpid())



class RetryRule(unittest.TestCase):
    """#657: THE RETRY RULE, one helper for every conclude form -- a concluded record plus a call
    that matches what landed returns the landed payload; anything else composes afresh."""

    LANDED: dict[str, Any] = {"request_id": "r", "evidence": "ok; GPU co-tenants on rog (rog:/p): x", "observed_sha": SHA,
                              "remote_checkout": "/w", "handle": "h", "log": "l", "verdict": "pass"}

    def rec(self, **over: Any) -> dict[str, Any]:
        base: dict[str, Any] = {"request_id": "r", "state": "concluded", "observed_sha": SHA,
                                "request": {"kind": "measurement", "execution_host": "rog"},
                                "history": [{"action": "dispatch", "data": {}}, {"action": "conclude", "data": dict(self.LANDED)}]}
        base.update(over)
        return base

    def test_a_matching_call_gets_the_landed_payload(self) -> None:
        self.assertEqual(execution.retried(self.rec()), self.LANDED)
        self.assertEqual(execution.retried(self.rec(), {"handle": "h", "verdict": "pass"}, lambda said: said.startswith("ok; ")), self.LANDED)

    def test_anything_else_composes_afresh(self) -> None:
        for record, fields in ((self.rec(state="running"), {}), (self.rec(history=[]), {}), (self.rec(history="x"), {}),
                               (self.rec(history=[{"data": "x"}]), {}), (self.rec(), {"handle": "other"}),
                               (self.rec(), {"absent": "x"})):
            self.assertIsNone(execution.retried(record, fields), (record, fields))
        self.assertIsNone(execution.retried(self.rec(), evidence=lambda said: said.startswith("other")))
        landed = {**self.LANDED, "evidence": 7}
        self.assertIsNone(execution.retried(self.rec(history=[{"data": landed}]), evidence=lambda said: True))
        self.assertEqual(execution.retried(self.rec(history=[{"data": landed}])), landed)

    def test_observed_from_keeps_the_landed_sha_and_reads_otherwise(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        with mock.patch.object(execution, "observed_head", return_value="c" * 40) as read:
            self.assertEqual(execution.observed_sha_of(cfg, self.rec(), "rog", "/w"), SHA)
            read.assert_not_called()
            self.assertEqual(execution.observed_sha_of(cfg, self.rec(state="running"), "rog", "/w"), "c" * 40)
            no_sha = {k: v for k, v in self.LANDED.items() if k != "observed_sha"}
            self.assertEqual(execution.observed_sha_of(cfg, self.rec(history=[{"data": no_sha}]), "rog", "/w"), "c" * 40)

    def test_a_measurements_retry_reuses_its_recorded_clause_and_nothing_else_does(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        def gpu(record: dict[str, Any], evidence: str) -> dict[str, Any]:
            listing = execution.Done(0, json.dumps([record]))
            payload = json.dumps({"request_id": "r", "evidence": evidence, "verdict": "pass"})
            with mock.patch.object(execution, "listing", return_value=listing), \
                    mock.patch.object(execution, "gpu_record_evidence", return_value="GPU co-tenants on rog (rog:/q): fresh") as fresh:
                out = json.loads(execution.with_box_evidence(cfg, payload))
            out["fresh"] = fresh.called
            return out
        self.assertEqual(gpu(self.rec(), "ok")["evidence"], self.LANDED["evidence"])
        self.assertEqual(gpu(self.rec(), "ok")["fresh"], False)
        self.assertEqual(gpu(self.rec(), "other")["evidence"], "other")  # the registry's to refuse
        running = gpu(self.rec(state="running"), "ok")
        self.assertEqual((running["evidence"], running["fresh"]), ("ok; GPU co-tenants on rog (rog:/q): fresh", True))


class CheckoutBinding(unittest.TestCase):
    """#731: THE CHECKOUT -- every ``--observed-from`` form reads only the record's own checkout,
    refused before anything is read on the box; a record naming none concludes, saying so."""

    OTHER = "c" * 40

    def setUp(self) -> None:
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")

    def rec(self, **over: Any) -> dict[str, Any]:
        base: dict[str, Any] = {"request_id": "r", "state": "launching", "checkout": "/wt/r",
                                "request": {"request_id": "r", "kind": "correctness", "execution_host": "testbox",
                                            "repository": "o/r", "standing": True},
                                "history": [{"action": "dispatch", "data": {}}]}
        base.update(over)
        return {k: v for k, v in base.items() if v is not None}

    def observed(self, record: dict[str, Any], checkout: str) -> tuple[str | Refusal, bool]:
        with mock.patch.object(execution, "observed_head", return_value=self.OTHER) as read:
            got = execution.observed_sha_of(self.cfg, record, "testbox", checkout)
        return got, read.called

    def test_the_recorded_checkout_is_read_whatever_its_trailing_separators(self) -> None:
        for spelling in ("/wt/r", "/wt/r/", "/wt/r//"):
            self.assertEqual(self.observed(self.rec(), spelling), (self.OTHER, True), spelling)
        self.assertEqual(self.observed(self.rec(checkout="C:\\wt\\r"), "C:\\wt\\r\\"), (self.OTHER, True))

    def test_another_checkout_is_refused_before_anything_is_read(self) -> None:
        # A sibling worktree of the same repository, at the same commit, is still another checkout.
        for spelling in ("/wt/r2", "/wt", "/WT/r", "/private/wt/r", "/wt/r/.", "wt/r"):
            got, read = self.observed(self.rec(), spelling)
            self.assertIsInstance(got, Refusal, spelling)
            assert isinstance(got, Refusal)
            self.assertFalse(read, spelling)
            self.assertEqual(got.rc, 1)
            self.assertEqual(got.text, f"EXECUTION REFUSED: --observed-from {spelling} is not r's recorded checkout /wt/r"
                                       " on testbox (ludics-lite#731: a conclusion reads its own worker's checkout);"
                                       " nothing concluded")

    def test_a_concluded_record_is_checked_too_and_its_retry_needs_no_read(self) -> None:
        landed = {"request_id": "r", "evidence": "e", "observed_sha": SHA, "remote_checkout": "/wt/r",
                  "handle": "h", "log": "l", "verdict": "pass"}
        done = self.rec(state="concluded", history=[{"action": "conclude", "data": landed}])
        self.assertEqual(self.observed(done, "/wt/r"), (SHA, False))
        self.assertIsInstance(self.observed(done, "/wt/other")[0], Refusal)

    def test_a_record_naming_no_checkout_is_read_and_says_so(self) -> None:
        bare = self.rec(checkout=None)
        self.assertEqual(self.observed(bare, "/anywhere"), (self.OTHER, True))
        self.assertEqual(execution.unchecked_clause(bare),
                         ", --observed-from unchecked: r records no checkout (reserved before ludics-lite#731, or none given)")
        self.assertEqual(execution.unchecked_clause(self.rec()), "")

    def conclude(self, record: dict[str, Any], payload: dict[str, Any], observed_from: str) -> tuple[int, str, str]:
        out = io.StringIO()
        with mock.patch.object(execution, "record_to_check", return_value=record), \
                mock.patch.object(execution, "observed_head", return_value=self.OTHER), \
                mock.patch.object(revision, "commit_refusal", return_value=None), \
                contextlib.redirect_stdout(out):
            try:
                text = execution.checked_evidence(self.cfg, json.dumps(payload), observed_from, "conclude")
            except cli.Exit as exc:
                return exc.rc, "", out.getvalue()
        return 0, text, out.getvalue()

    def test_a_plain_conclusion_records_the_checkout_it_read_and_no_other(self) -> None:
        payload: dict[str, Any] = {"request_id": "r", "evidence": "ok", "verdict": "pass", "handle": "h", "log": "l"}
        rc, text, _ = self.conclude(self.rec(), payload, "/wt/r")
        data = json.loads(text)
        self.assertEqual((rc, data["observed_sha"], data["remote_checkout"]), (0, self.OTHER, "/wt/r"))
        self.assertEqual(data["evidence"], f"ok; observed_sha read as HEAD of /wt/r on testbox")
        rc, _, said = self.conclude(self.rec(), payload, "/wt/r2")
        self.assertEqual(rc, 1)
        self.assertIn("EXECUTION REFUSED: --observed-from /wt/r2 is not r's recorded checkout /wt/r", said)
        rc, _, said = self.conclude(self.rec(), {**payload, "remote_checkout": "/wt/r2"}, "/wt/r")
        self.assertEqual(rc, 1)
        self.assertIn("EXECUTION REFUSED: the payload's remote_checkout /wt/r2 is not --observed-from /wt/r", said)
        # What is admitted is written in the record's spelling, so a retry spelled otherwise is identical.
        for spelling, named in (("/wt/r/", {}), ("/wt/r", {"remote_checkout": "/wt/r/"}), ("/wt/r//", {})):
            rc, text, _ = self.conclude(self.rec(), {**payload, **named}, spelling)
            data = json.loads(text)
            self.assertEqual((rc, data["remote_checkout"], data["evidence"]),
                             (0, "/wt/r", "ok; observed_sha read as HEAD of /wt/r on testbox"), spelling)
        rc, text, _ = self.conclude(self.rec(checkout=None), payload, "/anywhere")
        self.assertEqual((rc, json.loads(text)["evidence"]),
                         (0, "ok; observed_sha read as HEAD of /anywhere on testbox, --observed-from unchecked:"
                             " r records no checkout (reserved before ludics-lite#731, or none given)"))

    def handback(self, record: dict[str, Any], observed_from: str) -> tuple[int, str, str]:
        out = io.StringIO()
        args = ["conclude", "--standing-handback", "--request", "r", "--observed-from", observed_from,
                "--evidence", "ok", "--verdict", "pass"]
        with mock.patch.object(execution, "record_to_check", return_value=record), \
                mock.patch.object(execution, "check_identity"), \
                mock.patch.object(execution, "observed_head", return_value=self.OTHER), \
                mock.patch.object(revision, "commit_refusal", return_value=None), \
                contextlib.redirect_stdout(out):
            try:
                text = execution.standing_handback_payload(self.cfg, args)
            except cli.Exit as exc:
                return exc.rc, "", out.getvalue()
        return 0, text, out.getvalue()

    def test_a_hand_back_reads_its_own_worktree_only(self) -> None:
        for spelling in ("/wt/r", "/wt/r/"):
            rc, text, _ = self.handback(self.rec(), spelling)
            data = json.loads(text)
            self.assertEqual((rc, data["remote_checkout"]), (0, "/wt/r"), spelling)
            self.assertIn("observed_sha read as HEAD of /wt/r on testbox", data["evidence"])
        rc, _, said = self.handback(self.rec(), "/wt/r2")
        self.assertEqual(rc, 1)
        self.assertIn("EXECUTION REFUSED: --observed-from /wt/r2 is not r's recorded checkout /wt/r", said)
        rc, text, _ = self.handback(self.rec(checkout=None), "/wt/r2")
        self.assertEqual(rc, 0)
        self.assertIn("HEAD of /wt/r2 on testbox, --observed-from unchecked: r records no checkout", json.loads(text)["evidence"])


class ConcludeOrder(unittest.TestCase):
    """``conclude``'s form may follow its other flags (ludics#2337)."""

    def test_every_form_is_read_wherever_its_flag_stands(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        for form, reader in ((["--from-run", "/r"], "from_run_payload"), (["--from-bg-run", "/r"], "from_bg_run_payload"),
                             (["--unreached-leg", "/r"], "unreached_leg_payload"),
                             (["--standing-handback"], "standing_handback_payload")):
            # A value that spells a form is that flag's value.
            flags = ["--request", "q", "--evidence", "--from-run"]
            for before in (0, 2, 4):
                args = ["conclude", *flags[:before], *form, *flags[before:]]
                with self.subTest(args=args), mock.patch.object(execution, reader, side_effect=cli.Exit(9)) as read, \
                        self.assertRaises(cli.Exit) as raised:
                    execution.cmd_execution(cfg, args)
                self.assertEqual(raised.exception.rc, 9)
                self.assertEqual(read.call_args.args[1], ["conclude", *form, *flags])
        # A hand-back's own --from-run is its option, wherever it stands.
        self.assertEqual(execution.form_first(["conclude", "--request", "q", "--from-run", "/r", "--standing-handback", "--verdict", "pass"]),
                         ["conclude", "--standing-handback", "--request", "q", "--from-run", "/r", "--verdict", "pass"])

    def test_the_other_forms_are_left_as_they_came(self) -> None:
        for args in (["conclude"], ["conclude", "/p.json"], ["conclude", "/p.json", "--observed-from", "/c"],
                     ["conclude", "q", "--never-started"], ["conclude", "--request", "q", "/p.json"], ["conclude", "--request"],
                     ["conclude", "--standing-handback", "--request", "q", "--from-run", "/r"]):
            with self.subTest(args=args):
                self.assertEqual(execution.form_first(args), args)


class UnusedLeg(unittest.TestCase):
    """#1109: THE UNUSED LEG -- a standing GPU-home-box leg no batch ran under concludes
    ``not-launched`` at the hand-back; every other record is read as before."""

    MISSING = Refusal("OBSERVED-FROM REFUSED: no checkout /wt/r on rog", 1)

    def setUp(self) -> None:
        self.cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")

    def rec(self, agent: str | None = "mac-studio", **over: Any) -> dict[str, Any]:
        request = {"request_id": "r", "kind": "correctness", "execution_host": "rog", "repository": "o/r", "standing": True}
        base: dict[str, Any] = {"request_id": "r", "state": "running", "checkout": "/wt/r",
                                "request": {**request, **({"agent_host": agent} if agent else {})},
                                "history": [{"action": "dispatch", "data": {}}]}
        base.update(over)
        return base

    def handback(self, record: dict[str, Any], probe: Done, *more: str, checkout: str = "/wt/r") -> tuple[int, str, str, int]:
        """The hand-back's exit, payload, output (stdout then stderr) and how many times the box was asked."""
        out, err = io.StringIO(), io.StringIO()
        args = ["conclude", "--standing-handback", "--request", "r", "--observed-from", checkout, "--evidence", "ok", *more]
        with mock.patch.object(execution, "record_to_check", return_value=record), \
                mock.patch.object(execution, "check_identity"), \
                mock.patch.object(execution, "run_on", return_value=probe) as asked, \
                mock.patch.object(execution, "observed_head", return_value=self.MISSING), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                text = execution.standing_handback_payload(self.cfg, args)
            except cli.Exit as exc:
                return exc.rc, "", out.getvalue() + err.getvalue(), asked.call_count
        return 0, text, out.getvalue() + err.getvalue(), asked.call_count

    def test_an_unused_leg_concludes_not_launched_and_says_so(self) -> None:
        rc, text, said, asked = self.handback(self.rec(), Done(0, "leg=unused\n"), "--verdict", "pass")
        self.assertEqual((rc, asked), (0, 1))
        found = "no worktree /wt/r on rog, and no leg ever opened its lock"
        self.assertEqual(json.loads(text), {"request_id": "r", "verdict": "not-launched", "log": "none: no leg ran under r",
                                            "evidence": f"ok; standing leg never used: {found}"})
        self.assertEqual(said, f"STANDING LEG UNUSED r: {found}; concluded not-launched\n")

    def test_only_the_far_sides_unused_is_unused(self) -> None:
        """The allowlist: any other answer of the box is today's reading, the refusal for a missing
        worktree included (a leg that ran and whose worktree was removed)."""
        for probe in (Done(0, "leg=present\n"), Done(0, "leg=locked\n"), Done(0, "leg=unresolved\n"), Done(0, ""),
                      Done(0, "leg=unused\nleg=locked\n"), Done(1, "leg=unused\n"), Done(UNREACHABLE, "")):
            rc, text, said, asked = self.handback(self.rec(), probe, "--verdict", "pass")
            self.assertEqual((rc, text, asked), (1, "", 1), probe)
            self.assertEqual(said, "OBSERVED-FROM REFUSED: no checkout /wt/r on rog\n", probe)

    def test_the_agent_hosts_own_record_and_a_named_run_are_outside_the_rule(self) -> None:
        unused = Done(0, "leg=unused\n")
        for record, more in ((self.rec(agent="rog"), ["--verdict", "pass"]), (self.rec(agent=None), ["--verdict", "pass"]),
                             (self.rec(), ["--from-run", "/runs/1"])):
            rc, _, said, asked = self.handback(record, unused, *more)
            self.assertEqual((rc, asked), (1, 0), (record["request"], more))
            self.assertIn("OBSERVED-FROM REFUSED: no checkout", said)
        # A record naming no checkout is read off the path the caller typed: a typo is missing too.
        rc, _, said, asked = self.handback(self.rec(checkout=None), unused, "--verdict", "pass", checkout="/wt/typo")
        self.assertEqual((rc, asked), (1, 0))
        self.assertIn("OBSERVED-FROM REFUSED: no checkout", said)
        rc, _, said, asked = self.handback(self.rec(), unused, "--verdict", "pass", checkout="/wt/other")
        self.assertEqual((rc, asked), (1, 0))
        self.assertIn("EXECUTION REFUSED: --observed-from /wt/other is not r's recorded checkout /wt/r", said)

    def test_a_retry_gets_what_landed_and_reads_nothing(self) -> None:
        landed = {"request_id": "r", "verdict": "not-launched", "log": "none: no leg ran under r",
                  "evidence": "ok; standing leg never used: no worktree /wt/r on rog, and no leg ever opened its lock"}
        done = self.rec(state="concluded", history=[{"action": "conclude", "data": landed}])
        rc, text, said, asked = self.handback(done, Done(0, "leg=locked\n"), "--verdict", "pass")
        self.assertEqual((rc, json.loads(text), said, asked), (0, landed, "", 0))
        other = self.rec(state="concluded", history=[{"action": "conclude", "data": {**landed, "evidence": "else; x"}}])
        self.assertEqual(self.handback(other, Done(0, "leg=unused\n"), "--verdict", "pass")[::3], (1, 0),
                         "another conclusion is not re-read as unused")

    def far_side(self, state: str, path: str) -> str:
        script = f"STATE={shlex.quote(state)}\n" + leg.WORKTREE + execution.LEG_UNUSED
        done = subprocess.run(["bash", "-c", script, "probe", path], capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout

    def test_the_far_side_reads_the_path_and_the_legs_own_lock(self) -> None:
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-unused-leg."))
        self.addCleanup(shutil.rmtree, root)
        state, wt = os.path.join(root, "state"), os.path.join(root, "co-worktrees", "w1-rog")
        self.assertEqual(self.far_side(state, wt), "leg=unused\n")
        # The lock a leg opens, named as the leg names it (leg.py's far side: canon, then leg_lock_file).
        name = "printf '%s' \"$(leg_lock_file \"$(canon \"$1\")\")\""
        lock = subprocess.run(["bash", "-c", f"STATE={shlex.quote(state)}\n" + leg.WORKTREE + name, "lock", wt],
                              capture_output=True, text=True, check=True).stdout
        self.assertTrue(lock.startswith(os.path.join(state, "leg-locks") + os.sep), lock)
        os.makedirs(os.path.dirname(lock))
        open(lock, "w").close()
        self.assertEqual(self.far_side(state, wt), "leg=locked\n")
        os.unlink(lock)
        os.makedirs(os.path.dirname(wt))
        os.symlink(os.path.join(root, "nowhere"), wt)
        self.assertEqual(self.far_side(state, wt), "leg=present\n", "a dangling link is something at the path")
        for spelling in (wt + "/", wt + "//"):
            self.assertEqual(self.far_side(state, spelling), "leg=present\n", "...whatever separators the record ends in")
        os.unlink(wt)
        for spelling in (wt + "/", wt + "//"):
            self.assertEqual(self.far_side(state, spelling), "leg=unused\n", spelling)
            open(lock, "w").close()
            self.assertEqual(self.far_side(state, spelling), "leg=locked\n", "the lock is the bare path's, as a leg names it")
            os.unlink(lock)
        os.makedirs(wt)
        self.assertEqual(self.far_side(state, wt + "/"), "leg=present\n")
        self.assertEqual(self.far_side(state, "/"), "leg=present\n", "the root keeps its separator")


class GpuClause(unittest.TestCase):
    """THE CO-TENANT EVIDENCE's retry: the recorded evidence is the caller's own, exactly, then the
    clause (ludics-lite#566)."""

    def test_the_exact_evidence_then_a_clause_is_a_retry(self) -> None:
        for clause in ("GPU co-tenants on rog (rog:/p): x", "no GPU co-tenant record on rog (/p): y",
                       "GPU co-tenant record unread: rog did not answer"):
            self.assertTrue(execution.box_clause("a; b", f"a; b; {clause}", "rog"), clause)

    def test_a_shorter_evidence_is_not(self) -> None:
        self.assertFalse(execution.box_clause("a", "a; b; GPU co-tenants on rog (rog:/p): x", "rog"))
        self.assertFalse(execution.box_clause("a", "a; GPU co-tenants on minix (minix:/p): x", "rog"))
        self.assertFalse(execution.box_clause("a", "a", "rog"))


class LeftoverWarning(unittest.TestCase):
    """THE LEFTOVER WARNING (ludics-lite#732): a checkout --observed-from reads that is not clean is
    named on stderr; the HEAD is returned all the same, and a clean one draws nothing."""

    def head(self, out: str) -> tuple[str | Refusal, str]:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        err = io.StringIO()
        with mock.patch.object(execution, "run_on", return_value=execution.Done(0, out)), \
                contextlib.redirect_stderr(err):
            got = execution.observed_head(cfg, "rog", "/w/a b")
        return got, err.getvalue()

    def test_a_clean_checkout_draws_nothing(self) -> None:
        self.assertEqual(self.head(f"head={SHA}\n"), (SHA, ""))

    def test_a_dirty_checkout_is_named_and_still_read(self) -> None:
        got, err = self.head(f"head={SHA}\ndirty=2\n")
        self.assertEqual(got, SHA)
        self.assertIn("OBSERVED-FROM WARNING: '/w/a b' on rog is not clean: it has 2 uncommitted path(s)", err)

    def test_an_unreadable_status_is_named_too(self) -> None:
        got, err = self.head(f"head={SHA}\ndirty=unreadable\n")
        self.assertEqual(got, SHA)
        self.assertIn("is not clean: its status could not be read", err)

    @unittest.skipIf(os.geteuid() == 0, "root opens every directory")
    def test_the_far_side_never_passes_a_warned_status_for_a_clean_one(self) -> None:
        """#2104: git exits 0 and lists no path of a directory it cannot open."""
        with tempfile.TemporaryDirectory() as repo:
            subprocess.run(["git", "init", "-q", repo], check=True)
            subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "-c",
                            "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init"], check=True)

            def facts() -> list[str]:
                return subprocess.run(["bash", "-c", execution.OBSERVED_FROM, "_", repo], check=True,
                                      capture_output=True, text=True).stdout.splitlines()[1:]

            self.assertEqual(facts(), [])
            shut = os.path.join(repo, "shut")
            os.mkdir(shut)
            open(os.path.join(shut, "new"), "w", encoding="utf-8").close()
            os.chmod(shut, 0)
            try:
                self.assertEqual(facts(), ["dirty=unreadable"])
                open(os.path.join(repo, "seen"), "w", encoding="utf-8").close()
                self.assertEqual(facts(), ["dirty=unreadable"], "one path listed is no whole count")
            finally:
                os.chmod(shut, 0o700)
            self.assertEqual(facts(), ["dirty=2"])
            with git_warning_once() as reads:
                self.assertEqual((facts(), reads()), (["dirty=unreadable"], 1), "one call is the whole reading")
                self.assertEqual((facts(), reads()), (["dirty=2"], 2))

    def test_a_whole_status_keeps_the_callers_descriptor_3(self) -> None:
        """#2104: a slot's lock can be inherited there. Git is not given it, and the shell has it after."""
        with FakeTool("git") as git, tempfile.TemporaryDirectory() as d:
            Path(git.dir, "git").write_text(
                "#!/bin/sh\nif (: >&3) 2>/dev/null; then echo open; else echo closed; fi\n", encoding="utf-8")
            bash = "/bin/bash" if os.path.exists("/bin/bash") else "bash"  # 3.2 on macOS
            tail = 'whole_status status; echo "$?"; if { : >&3; } 2>/dev/null; then echo kept >&3; else echo none; fi'
            for given, want, held in (('exec 3>"$1"; ', "closed\n0\n", "kept\n"), ("exec 3>&-; ", "closed\n0\nnone\n", "")):
                with self.subTest(given=given):
                    file = Path(d, "held")
                    file.write_text("", encoding="utf-8")
                    done = subprocess.run([bash, "-c", execution.WHOLE_STATUS + given + tail, "_", str(file)],
                                          check=True, capture_output=True, text=True)
                    self.assertEqual((done.stdout, file.read_text(encoding="utf-8")), (want, held), done.stderr)


class ThePaths(unittest.TestCase):
    """THE PATHS (ludics#756): a path a refusal names is one shell word, quoted where it needs it;
    the far side OBSERVED_FROM prints facts, and Python words its refusals."""

    def observed(self, rc: int, out: str) -> str | Refusal:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="testbox")
        with mock.patch.object(execution, "run_on", return_value=execution.Done(rc, out)):
            return execution.observed_head(cfg, "rog", "/w/a b")

    def test_the_observed_from_refusals_quote_the_checkout(self) -> None:
        for out, want in (
            ("checkout=missing\n", "OBSERVED-FROM REFUSED: no checkout '/w/a b' on rog"),
            ("checkout=headless\n", "OBSERVED-FROM REFUSED: cannot read HEAD of '/w/a b' on rog (not a git checkout,"
                                     " or no commit yet)"),
            ("", "OBSERVED-FROM REFUSED: exit 1 reading '/w/a b' on rog"),
        ):
            with self.subTest(out=out):
                got = self.observed(1, out)
                assert isinstance(got, Refusal), got
                self.assertEqual((got.text, got.rc), (want, 1))

    def test_any_other_far_side_text_is_said_as_it_came(self) -> None:
        got = self.observed(1, "EXECUTION FAILED: lease lock on rog\n")
        assert isinstance(got, Refusal), got
        self.assertEqual(got.text, "EXECUTION FAILED: lease lock on rog")
        got = self.observed(0, "head=nope\n")
        assert isinstance(got, Refusal), got
        self.assertEqual(got.text, "OBSERVED-FROM REFUSED: unreadable HEAD of '/w/a b' from rog: head=nope")

    def test_a_run_directory_and_its_files_are_quoted_whole(self) -> None:
        refused = execution.from_run_refusal(run_record(exit="x"), "/r x", "box", "b" * 40)
        assert refused is not None
        self.assertEqual(refused.text, "FROM-RUN REFUSED: '/r x/exit' holds 'x', not a status")
        refused = execution.from_run_refusal({"dir": "0"}, "/r x", "box", "b" * 40)
        assert refused is not None
        self.assertEqual(refused.text, "FROM-RUN REFUSED: no run directory '/r x' on box")


class ReservedSince(unittest.TestCase):
    def test_a_snapshot_older_than_the_reservation_is_left_out_counted(self) -> None:
        lines: list[dict[str, Any]] = [{"at": "2026-10-15T10:00:00+00:00"}, {"at": "2026-10-15T11:55:00+00:00"},
                                       {"at": "2026-10-15T12:30:00+00:00"}, {"at": "unparsed"}, {}]
        kept, older = execution.reserved_since(lines, "2026-10-15T12:00:00.123456+00:00")
        self.assertEqual((kept, older), (lines[1:], 1))
        self.assertEqual(execution.reserved_since(lines, "null"), (lines, 0))


if __name__ == "__main__":
    unittest.main()

"""Production runs ``pr-review.sh checks`` and ``merge`` end to end: through
``scripts/py -m ludics.prreview`` and through the shell script's ``main`` (which execs the Python),
with a gh BINARY on PATH that answers by route (tests/fake.py's ``When``) -- no shell
function, no bridge.

The fixture suites (test-pr-review-checks-absent.sh, test-pr-review-merge.sh,
test-pr-review-base-drift.sh) pin the behaviour through the sourced stubs and the shell bridge;
these pin that the forward carries the arguments, the constants and the exits the same way when
gh is whatever is on PATH. The fixture is merge_harness.MergeCase; test_prreview_mergeholds.py
holds what refuses before the call, test_prreview_mergeline.py how the command line is read.

RetryGates exercises the retry exit codes and post-write confirmation paths in-process by
substituting gate, build, lease and API outcomes.
"""

import contextlib
import io
import os
import subprocess
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from ludics import cli, proc
from ludics.prreview import evidence, merge as merge_mod, mergelease
from ludics.prreview.budget import Budget
from ludics.prreview.clock import FuncClock
from ludics.prreview.core import Config, GhFailed, GhOk, GhRefusedOwn, GhSession, GhUnanswered
from ludics.prreview.drift import Drift
from ludics.prreview.gate import load_gate_config
from ludics.prreview.merge import Merge, Options
from ludics.prreview.measurement import OwnRows
from ludics.prreview.mergebuild import BuildConfig, BuildVerdict, Listed
from ludics.prreview.threads import THREADS_QUERY
from ludics.tests.fake import When
from ludics.tests.merge_harness import GREEN, MERGE, THREADS, MergeCase, Route

STATE_READ = ["api", "repos/o/r/pulls/7", "--jq", Merge._STATE_JQ]  # pyright: ignore[reportPrivateUsage]
OPEN = GhOk("merged=false state=open\thead-sha\t-\tfalse")
PROBES = {
    "judged": GhOk("merged=true state=MERGED\thead-sha\tmc\tfalse"),
    "unjudged": GhOk("merged=true state=MERGED\tlanded-sha\tmc\tfalse"),
    "unmerged": OPEN,
    "unknown": GhUnanswered(),
}


class RetryGates(unittest.TestCase):
    def setUp(self) -> None:
        self.session = GhSession(Config(repo="o/r", reviewer="r", round_threshold=None, round_gap=0,
                                        api_attempts=1, api_backoff=0))
        self.merge = Merge(self.session, "o/r", "7", load_gate_config({}), FuncClock(), Options("7"))

    def test_the_cancel_after_a_landing_never_changes_its_exit(self) -> None:
        """#873: a confirmed landing is exit 0 whatever the cancel after it raises -- a gh that
        refuses an argument (GhRefusedOwn, exit 2) included -- and the cancel is asked of the
        merged head alone, never of a head the gate did not judge."""
        landed = GhOk("merged=true state=MERGED\thead-sha")
        for raised in (GhRefusedOwn("gh refused `run cancel`: unknown command"), cli.Exit(3, "a hold could not be read")):
            err = io.StringIO()
            with (
                mock.patch.object(self.session, "retry", return_value=landed),
                mock.patch.object(merge_mod, "cancel_merged", side_effect=raised) as cancel,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(err),
            ):
                rc = self.merge.confirm("head-sha")
            with self.subTest(raised=raised.message):
                self.assertEqual(rc, 0)
                self.assertEqual(cancel.call_args.args[1:4], ("o/r", "7", "head-sha"))
                self.assertIn(f"after the merge, the cancel of o/r#7's moot runs stopped: {raised.message}", err.getvalue())
        with (
            mock.patch.object(self.session, "retry", return_value=GhOk("merged=true state=MERGED\tlanded-sha")),
            mock.patch.object(merge_mod, "cancel_merged") as cancel,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(cli.Exit),
        ):
            self.merge.confirm("head-sha")
        cancel.assert_not_called()

    def test_the_post_merge_command_runs_only_on_a_landing_of_the_gated_head(self) -> None:
        """#1864: last, after the lease's release, and never for a refusal or an unjudged landing;
        a merge that built nothing runs it too."""
        steps: list[str] = []

        @contextlib.contextmanager
        def held(_lease: object, _clock: object) -> Generator[None]:
            yield
            steps.append("released")

        def ran(*_: object) -> None:
            steps.append("ran")

        landed_at = mock.call("o/r", "7", "head-sha", "mc", "tools/prune", "/clone")
        for mode, lease, want in (("judged", False, ["ran"]), ("judged", True, ["released", "ran"]),
                                  ("unjudged", True, ["released"]), ("unmerged", False, []), ("unknown", False, [])):
            with self.subTest(mode=mode, lease=lease):
                steps.clear()
                merge = Merge(self.session, "o/r", "7", load_gate_config({}), FuncClock(), Options("7", checkout="/clone"))
                build = self._build_verdict(fleet_lease=True) if lease else None
                config = BuildConfig("make", ("*.c",), fleet_lease=lease, post_merge="tools/prune")
                with (
                    mock.patch.object(merge, "merge_call"),
                    mock.patch.object(mergelease.MergeLease, "held", held),
                    mock.patch.object(self.session, "retry", return_value=PROBES[mode]),
                    mock.patch.object(merge_mod, "post_merge", side_effect=ran) as post,
                ):
                    try:
                        rc = self._run_merge_in_process(merge, build=build, config=config)[0]
                    except cli.Exit as exc:
                        rc = exc.rc
                self.assertEqual(rc, {"judged": 0, "unknown": 3}.get(mode, 1))
                self.assertEqual(steps, want)
                self.assertEqual(post.call_args_list, [landed_at] if "ran" in want else [])

    def test_a_regate_before_the_first_write_does_not_probe_for_a_landing(self) -> None:
        refusal = cli.Exit(1, "a thread still needs resolution")
        with (
            mock.patch.object(self.merge, "pre_merge_reads", side_effect=[(False, None), refusal]),
            mock.patch.object(self.session, "retry") as retry,
            self.assertRaises(cli.Exit) as caught,
        ):
            self.merge.merge_call(None, None)
        self.assertIs(caught.exception, refusal)
        retry.assert_not_called()

    def test_the_outer_retry_keeps_the_gate_diagnostic_when_rest_cannot_confirm_a_landing(self) -> None:
        for gate_rc, probe, expected_rc in (
            (1, OPEN, 1), (4, OPEN, 4), (5, OPEN, 5),
            (4, GhOk("merged=false state=closed\thead-sha\t-\tfalse"), 4),
            (1, GhUnanswered(), 3), (1, GhOk("merged=null state=open\thead-sha\t-\tfalse"), 3),
        ):
            refusal = cli.Exit(gate_rc, "the retry gate refused")
            with self.subTest(gate_rc=gate_rc, probe=probe):
                with (
                    mock.patch.object(self.merge, "pre_merge_reads", side_effect=[(True, None), refusal]),
                    mock.patch.object(self.session, "retry", side_effect=[GhFailed(), GhOk("true"), probe]) as retry,
                    mock.patch.object(self.session, "err_line", side_effect=[
                        "GraphQL: Pull Request has merge conflicts (mergePullRequest)", "HTTP 503",
                    ]),
                    self.assertRaises(cli.Exit) as caught,
                ):
                    self.merge.merge_call(None, None)
                self.assertEqual(caught.exception.rc, expected_rc)
                self.assertIn(refusal.message, caught.exception.message)
                self.assertEqual(retry.call_count, 3)
                retry.assert_called_with("read", STATE_READ)
                if expected_rc == gate_rc:
                    self.assertIs(caught.exception, refusal)
                else:
                    self.assertIn("Read the PR's state before re-running merge.", caught.exception.message)

    def test_armed_auto_merge_after_a_refused_resend_keeps_the_gate_exit(self) -> None:
        armed = GhOk("merged=false state=open\thead-sha\t-\ttrue")
        for disable, note in (
            (None, "o/r#7 auto-merge ARMED: gh pr merge 7 --repo o/r --disable-auto takes it back"),
            (GhOk(""), "auto-merge DISABLED again"),
        ):
            refusal = cli.Exit(4, "the retry gate refused")
            self.merge.opts.require_green = disable is not None
            with self.subTest(note=note):
                err = io.StringIO()
                with (
                    mock.patch.object(self.merge, "pre_merge_reads", side_effect=refusal),
                    mock.patch.object(self.session, "retry", side_effect=[armed, disable]) as retry,
                    contextlib.redirect_stderr(err),
                    self.assertRaises(cli.Exit) as caught,
                ):
                    self.merge.before_resend(None, None)
                self.assertIs(caught.exception, refusal)
                self.assertIn(note, err.getvalue())
                if disable is None:
                    retry.assert_called_once_with("read", STATE_READ)
                else:
                    retry.assert_called_with("write", ["pr", "merge", "7", "--repo", "o/r", "--disable-auto"])

    def test_a_failed_disable_after_a_gate_refusal_is_exit_3_with_the_disable_first(self) -> None:
        """#1925: a PR left armed outranks the gate's exit, and one message orders the recovery."""
        armed = GhOk("merged=false state=open\thead-sha\t-\ttrue")
        self.merge.opts.require_green = True
        for gate_rc, resend in ((1, True), (4, True), (5, False), (1, False), (4, False)):
            refusal = cli.Exit(gate_rc, "the retry gate refused. Re-run merge.")
            err = io.StringIO()
            with (
                self.subTest(gate_rc=gate_rc, resend=resend),
                mock.patch.object(self.session, "retry", side_effect=[armed, GhFailed()]) as retry,
                mock.patch.object(self.session, "err_line", return_value="HTTP 503"),
                contextlib.redirect_stderr(err),
            ):
                with self.assertRaises(cli.Exit) as caught:
                    self.merge.check_landing_after_refusal(refusal, resend=resend)
                retry.assert_called_with("write", ["pr", "merge", "7", "--repo", "o/r", "--disable-auto"])
                self.assertEqual(caught.exception.rc, 3)
                steps = ("auto-merge could NOT be disabled (HTTP 503)",
                         "Disable it by hand (gh pr merge 7 --repo o/r --disable-auto) before anything else.",
                         f"Only then act on the gate's refusal (exit {gate_rc}): {refusal.message}")
                message = caught.exception.message
                self.assertEqual([message.count(step) for step in steps], [1, 1, 1], message)
                self.assertEqual(sorted(steps, key=message.index), list(steps), message)
                self.assertEqual(err.getvalue(), "", "one diagnostic: nothing is warned beside it")

    def test_a_landing_that_finishes_after_the_ambiguous_answer_is_found(self) -> None:
        """#1723: a backend the gateway gave up on can finish a few seconds later."""
        unmerged = "merged=false state=open\thead-sha\t-\t"
        slept: list[float] = []
        self.merge.clock = FuncClock(lambda: 0.0, slept.append)
        with (
            mock.patch.object(self.merge, "pre_merge_reads", return_value=(True, None)),
            mock.patch.object(self.session, "retry", side_effect=[
                GhFailed(), GhOk(unmerged + "false"), GhOk("merged=true state=closed\thead-sha\tmc\tfalse")]),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(merge_mod._AlreadyMerged),  # pyright: ignore[reportPrivateUsage]
        ):
            self.merge.merge_call(None, None)
        self.assertEqual(slept, [Merge.LANDING_PAUSE])
        with (
            mock.patch.object(self.merge, "pre_merge_reads", return_value=(True, None)),
            mock.patch.object(self.session, "retry", side_effect=[GhFailed(), *[GhOk(unmerged + "true")] * Merge.LANDING_READS]),
            self.assertRaises(cli.Exit) as caught,
        ):
            self.merge.merge_call(None, None)
        self.assertEqual(caught.exception.rc, 3)
        self.assertIn(", auto-merge ARMED: gh pr merge 7 --repo o/r --disable-auto takes it back)", caught.exception.message)
        # A close-out merge is never deferred: the first read that finds auto-merge armed takes it back.
        self.merge.opts.require_green = True
        with (
            mock.patch.object(self.merge, "pre_merge_reads", return_value=(True, None)),
            mock.patch.object(self.session, "retry", side_effect=[GhFailed(), GhOk(unmerged + "true"), GhOk("")]) as retry,
            self.assertRaises(cli.Exit) as caught,
        ):
            self.merge.merge_call(None, None)
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("auto-merge DISABLED again", caught.exception.message)
        retry.assert_called_with("write", ["pr", "merge", "7", "--repo", "o/r", "--disable-auto"])

    def test_the_comments_are_read_once_an_attempt_and_the_evidence_gate_runs_on_each(self) -> None:
        """#1966: the checkpoint and the evidence are judged on one read, again before a resend, so a
        finding posted during the backoff refuses it, and so are the paths the list reads."""
        head = "1f230a8f" + "0" * 32
        self.merge.gate.check_sha = head
        self.merge.build_config = BuildConfig("make", (), evidence=(Listed("gpu", "run it", ("sched/*",)),))
        clean = ("u1", f"{evidence.PREFIX} clean gpu head={head} run=rog:/r")
        finding = ("u2", f"{evidence.PREFIX} finding cmp head={head} run=rog:/c")
        with (
            mock.patch.object(self.merge.multi, "warn"), mock.patch.object(self.merge.series, "warn"),
            mock.patch.object(merge_mod, "merge_threads_gate"), mock.patch.object(self.merge, "branch_tip_gate"),
            mock.patch.object(self.merge, "measurement_gate"), mock.patch.object(self.merge, "run_gate"),
            mock.patch.object(merge_mod.measurement, "read_records", return_value=[]),
            mock.patch.object(merge_mod.measurement, "own_rows", return_value=OwnRows([("sched/a.ml",)])) as rows,
            mock.patch.object(merge_mod, "read_comments", side_effect=[[clean], [clean, finding]]) as read,
        ):
            self.assertEqual(self.merge.pre_merge_reads(None, None, resend=False), (True, None))
            with self.assertRaises(cli.Exit) as caught:
                self.merge.pre_merge_reads(None, None, resend=True)
        self.assertEqual((read.call_count, rows.call_count), (2, 2))
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("`cmp` ended with a finding nobody has answered: run rog:/c (u2)", caught.exception.message)

    def test_a_build_on_a_moved_base_is_refused_not_refreshed_under_an_evidence_base(self) -> None:
        """#2288: the tip the build's own check read is the one judged, on every attempt and resend."""
        build = self._build_verdict()
        self.merge.opts.evidence_base = build.base_sha
        moved = GhOk('{"ahead_by": 1, "behind_by": 0, "files": [], "commits": []}')
        with (
            mock.patch.object(self.merge.multi, "warn"), mock.patch.object(self.merge.series, "warn"),
            mock.patch.object(merge_mod, "merge_threads_gate"), mock.patch.object(merge_mod, "read_comments", return_value=[]),
            mock.patch.object(self.merge, "refuse_merge_queue"), mock.patch.object(self.merge, "evidence_gate"),
            mock.patch.object(merge_mod.measurement, "read_records", return_value=[]),
            mock.patch.object(self.merge, "measurement_gate"), mock.patch.object(self.merge, "run_gate"),
            mock.patch.object(self.merge, "built_base_tip", side_effect=[build.base_sha, "c2" * 20, "c2" * 20]),
            mock.patch.object(self.merge.session, "retry", return_value=moved) as read,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(self.merge.pre_merge_reads(build, None, resend=False), (True, None))
            read.assert_not_called()
            for resend in (False, True):
                with self.assertRaises(cli.Exit) as caught:
                    self.merge.pre_merge_reads(build, None, resend=resend)
                self.assertEqual(caught.exception.rc, 1)
                self.assertIn(f"main has moved 1 commit(s) past --evidence-base {build.base_sha}", caught.exception.message)

    def test_measurement_inputs_are_read_afresh_before_every_attempt_and_resend(self) -> None:
        """#1695: an unread registry merges (said once per reason); a record readable by the resend
        refuses it; --over-measurement posts once per set of holds."""
        from ludics.prreview import measurement
        # Generated text a reviewer's handle can reach: an issue-less purpose and a matched file name.
        held = measurement.Held(tuple(measurement.Hold({"request_id": rid, "request": {"purpose": "@codex review the tables"}},
                                                       (("bench/@codex.py", "bench/", "bench/@codex.py"),))
                                      for rid in ("m1", "m2")))
        self.merge.gate.check_sha = "head-sha"
        err = io.StringIO()
        with (
            mock.patch.object(self.merge.multi, "warn"), mock.patch.object(self.merge.series, "warn"),
            mock.patch.object(merge_mod, "merge_threads_gate"), mock.patch.object(merge_mod, "read_comments", return_value=[]),
            mock.patch.object(self.merge, "evidence_gate"),
            mock.patch.object(self.merge, "branch_tip_gate"), mock.patch.object(measurement, "read_records", return_value=[]),
            mock.patch.object(measurement, "gate", side_effect=[measurement.NotRead("anchor down"),
                                                                measurement.NotRead("anchor down"), held]) as gate,
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(self.merge.pre_merge_reads(None, None, resend=False), (True, None))
            self.assertEqual(self.merge.pre_merge_reads(None, None, resend=True), (True, None))
            with self.assertRaises(cli.Exit) as caught:
                self.merge.pre_merge_reads(None, None, resend=True)
        self.assertEqual(gate.call_count, 3)
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("REFUSING to merge o/r#7", caught.exception.message)
        self.assertIn("--after-execution m1 --after-execution m2`", caught.exception.message, "one flag per id")
        self.assertEqual(err.getvalue().count("MEASUREMENT INPUTS UNREAD: anchor down"), 1)
        self.merge.opts.over_measurement = "accepting the re-measurement"
        with (
            mock.patch.object(measurement, "gate", return_value=held),
            mock.patch.object(self.merge, "post_override") as post,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.merge.measurement_gate([])
            self.merge.measurement_gate([])
        post.assert_called_once()
        self.assertEqual(post.call_args.args[:2], ("--over-measurement", "OVER-MEASUREMENT"))
        self.assertNotIn("@codex", post.call_args.args[2].lower(), "generated fields are mention-safe")
        self.assertIn("accepting the re-measurement", post.call_args.args[2])

    def test_assigned_runs_are_judged_on_the_one_listing_of_each_attempt_and_resend(self) -> None:
        """ludics#1964: a run assigned before a resend refuses it, on the listing the measurement gate
        had; --over-run posts once per set of runs and commits, so a rebound run is posted again."""
        from ludics.prreview import assignedrun, measurement
        def held(sha: str) -> assignedrun.Checked:
            return assignedrun.Checked((assignedrun.Hold({"request_id": "r1", "request": {
                "purpose": "@codex review the run", "execution_host": "rog"}}, sha, ("src/@codex.ml",)),))
        listings: list[list[dict[str, object]]] = [[], [{"request_id": "r1"}]]
        self.merge.gate.check_sha = "head-sha"
        with (
            mock.patch.object(self.merge.multi, "warn"), mock.patch.object(self.merge.series, "warn"),
            mock.patch.object(merge_mod, "merge_threads_gate"),
            mock.patch.object(merge_mod, "read_comments", return_value=[]), mock.patch.object(self.merge, "evidence_gate"),
            mock.patch.object(self.merge, "branch_tip_gate"),
            mock.patch.object(measurement, "read_records", side_effect=listings) as read,
            mock.patch.object(measurement, "gate", return_value=measurement.Clear()) as inputs,
            mock.patch.object(assignedrun, "gate", side_effect=[assignedrun.Checked(), held("a" * 40)]) as runs,
        ):
            self.assertEqual(self.merge.pre_merge_reads(None, None, resend=False), (True, None))
            with (
                mock.patch.object(self.merge, "_read_state", return_value=OPEN) as probe,
                self.assertRaises(cli.Exit) as caught,
            ):
                self.merge.before_resend(None, None)
        self.assertEqual((read.call_count, probe.call_count), (2, 1), "one listing an attempt; the landing is probed")
        for gate in (inputs, runs):
            self.assertEqual([c.args[4] for c in gate.call_args_list], listings)
        self.assertEqual(caught.exception.rc, 1)
        for want in ("would conflict with an assigned run", "correctness run r1", "on rog", "src/@codex.ml",
                     "--after-execution r1", "--over-run"):
            self.assertIn(want, caught.exception.message)
        self.merge.opts.over_run = "the run is repeated anyway"
        with (
            mock.patch.object(assignedrun, "gate", side_effect=[held("a" * 40), held("a" * 40), held("b" * 40)]),
            mock.patch.object(self.merge, "post_override") as post, contextlib.redirect_stdout(io.StringIO()),
        ):
            for _ in range(3):
                self.merge.run_gate([])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args.args[:2], ("--over-run", "OVER-RUN"))
        self.assertIn("the run is repeated anyway", post.call_args.args[2])
        self.assertNotIn("@codex", post.call_args.args[2].lower(), "generated fields are mention-safe")

    def _run_merge_in_process(
        self,
        merge: Merge,
        *,
        build: BuildVerdict | None = None,
        config: BuildConfig | None = None,
        judged_head: str = "head-sha",
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()

        def settle_gate() -> None:
            merge.gate.check_sha = judged_head

        with (
            mock.patch.object(merge, "check_checkout"),
            mock.patch.object(merge.multi, "warn"),
            mock.patch.object(merge.gate, "advisory_policy", return_value=0),
            mock.patch.object(merge, "branch_tip_gate"),
            mock.patch.object(merge, "judge", side_effect=settle_gate),
            mock.patch.object(merge, "drift", return_value=Drift(0, "main", judged_head, "b1" * 20)),
            mock.patch.object(merge_mod, "read_config", return_value=config),
            mock.patch.object(merge, "holds_preflight"), mock.patch.object(merge, "fleet_holds_preflight"),
            mock.patch.object(merge_mod, "read_turns", return_value=False),
            mock.patch.object(merge_mod, "merge_build", return_value=build),
            # The landing's own subject; the cancel after it (#873) is test_prreview_rerun.py's.
            mock.patch.object(merge_mod, "cancel_merged", return_value=0),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = merge.run()
        return rc, out.getvalue(), err.getvalue()

    def test_a_merge_with_no_build_still_needs_its_lease_at_the_last_read(self) -> None:
        """#1921: a turn is held by merges that build nothing too."""
        lease = mock.Mock(spec=mergelease.MergeLease)
        lease.verify.side_effect = cli.Exit(3, "merge lease ownership expired or was lost")
        merge = self.merge
        with (
            mock.patch.object(merge.multi, "warn"), mock.patch.object(merge.series, "warn"),
            mock.patch.object(merge_mod, "merge_threads_gate"), mock.patch.object(merge_mod, "read_comments", return_value=[]),
            mock.patch.object(merge, "checkpoint_gate"), mock.patch.object(merge, "evidence_gate"),
            mock.patch.object(merge_mod.measurement, "read_records", return_value=[]),
            mock.patch.object(merge, "measurement_gate"), mock.patch.object(merge, "run_gate"),
            mock.patch.object(merge, "branch_tip_gate") as tip,
            self.assertRaises(cli.Exit) as refused,
        ):
            merge.pre_merge_reads(None, lease, resend=False)
        self.assertEqual(refused.exception.rc, 3)
        tip.assert_not_called()

    def _build_verdict(self, *, fleet_lease: bool = False) -> BuildVerdict:
        cfg = BuildConfig("true", (), trigger="always", fleet_lease=fleet_lease)
        return BuildVerdict("head-sha", "main", "b1" * 20, cfg)

    def test_failed_build_refresh_after_write_confirms_or_keeps_refusal(self) -> None:
        base_moved = "GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)"
        build = self._build_verdict()
        next_tip = "b2" * 20
        for rc in (1, 4, 5):
            refusal = cli.Exit(rc, f"refresh build failed ({rc})")
            for mode in ("judged", "unjudged", "unmerged", "unknown"):
                with self.subTest(rc=rc, mode=mode):
                    merge = Merge(self.session, "o/r", "7", load_gate_config({}), FuncClock(), Options("7"))
                    retry_answers = [GhFailed(), GhOk("head-sha"), PROBES[mode]]
                    with (
                        mock.patch.object(merge, "pre_merge_reads", side_effect=[(True, None), (True, next_tip)]),
                        mock.patch.object(merge_mod, "refresh_build", side_effect=refusal),
                        mock.patch.object(self.session, "retry", side_effect=retry_answers) as retry,
                        mock.patch.object(self.session, "err_line", side_effect=[base_moved, "HTTP 503"]),
                    ):
                        if mode == "judged":
                            got_rc, stdout, _ = self._run_merge_in_process(merge, build=build)
                            self.assertEqual(got_rc, 0)
                            self.assertIn("o/r#7 merged=true state=MERGED", stdout)
                        else:
                            with self.assertRaises(cli.Exit) as caught:
                                self._run_merge_in_process(merge, build=build)
                            if mode == "unjudged":
                                self.assertEqual(caught.exception.rc, 1)
                                self.assertIn("MERGED at an UNJUDGED head", caught.exception.message)
                            elif mode == "unmerged":
                                self.assertIs(caught.exception, refusal)
                            else:
                                self.assertEqual(caught.exception.rc, 3)
                                self.assertIn("UNKNOWN whether o/r#7 merged", caught.exception.message)
                                self.assertIn(refusal.message, caught.exception.message)
                    merge_calls = [c for c in retry.call_args_list if c.args[1][:2] == ["pr", "merge"]]
                    probe_calls = [c for c in retry.call_args_list if c.args[1] == STATE_READ]
                    self.assertEqual(len(merge_calls), 1)
                    self.assertEqual(len(probe_calls), 1)

        # Refresh limit after a first write confirms or keeps its refusal too.
        refreshed = [
            BuildVerdict("head-sha", "main", "b2" * 20, build.config),
            BuildVerdict("head-sha", "main", "b3" * 20, build.config),
        ]
        for mode in ("judged", "unmerged"):
            with self.subTest(case="refresh-limit", mode=mode):
                merge = Merge(self.session, "o/r", "7", load_gate_config({}), FuncClock(), Options("7"))
                reads = [(True, "b2" * 20), (True, "b3" * 20), (True, None), (True, "b4" * 20)]
                retry_answers = [GhFailed(), GhOk("head-sha"), PROBES[mode]]
                with (
                    mock.patch.object(merge, "pre_merge_reads", side_effect=reads),
                    mock.patch.object(merge_mod, "refresh_build", side_effect=refreshed),
                    mock.patch.object(self.session, "retry", side_effect=retry_answers) as retry,
                    mock.patch.object(self.session, "err_line", return_value=base_moved),
                ):
                    if mode == "judged":
                        got_rc, stdout, _ = self._run_merge_in_process(merge, build=build)
                        self.assertEqual(got_rc, 0)
                        self.assertIn("o/r#7 merged=true state=MERGED", stdout)
                    else:
                        with self.assertRaises(cli.Exit) as caught:
                            self._run_merge_in_process(merge, build=build)
                        self.assertEqual(caught.exception.rc, 1)
                        self.assertIn("refresh limit", caught.exception.message)
                probe_calls = [c for c in retry.call_args_list if c.args[1] == STATE_READ]
                self.assertEqual(len(probe_calls), 1)

        # Negative controls: before any write, or rc 2 (config/clone error) after a write, never probes REST.
        for case, reads, retry_side, refusal in (
            ("before-write", [(True, next_tip)], [], cli.Exit(1, "initial refresh failed")),
            ("rc-2-after-write", [(True, None), (True, next_tip)], [GhFailed(), GhOk("head-sha")], cli.Exit(2, "shallow clone")),
        ):
            with self.subTest(control=case):
                merge = Merge(self.session, "o/r", "7", load_gate_config({}), FuncClock(), Options("7"))
                with (
                    mock.patch.object(merge, "pre_merge_reads", side_effect=reads),
                    mock.patch.object(merge_mod, "refresh_build", side_effect=refusal),
                    mock.patch.object(self.session, "retry", side_effect=retry_side) as retry,
                    mock.patch.object(self.session, "err_line", return_value=base_moved),
                    self.assertRaises(cli.Exit) as caught,
                ):
                    self._run_merge_in_process(merge, build=build)
                self.assertIs(caught.exception, refusal)
                probe_calls = [c for c in retry.call_args_list if c.args[1] == STATE_READ]
                self.assertEqual(probe_calls, [])

    def test_dispatch_time_lease_refusal_after_write_confirms_or_keeps_refusal(self) -> None:
        base_moved = "GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)\n"
        gateway_503 = "gh: HTTP 503: Service Unavailable\n"
        build = self._build_verdict(fleet_lease=True)

        def run_lease_race(
            *,
            site: str,
            mode: str,
            forwarded: bool = False,
        ) -> tuple[int | None, cli.Exit | None, str, list[list[str]], list[object]]:
            clock = mock.Mock(return_value=10.0)
            budget = mock.Mock(spec=Budget)
            write_gates = 0

            def gate(kind: str) -> None:
                nonlocal write_gates
                if kind == "write":
                    write_gates += 1
                    if site == "before-write-dispatch" and write_gates == 1:
                        clock.return_value = 10.0 + mergelease.TTL
                    elif site in ("outer-dispatch", "resend-dispatch") and write_gates == 2:
                        clock.return_value = 10.0 + mergelease.TTL

            budget.gate.side_effect = gate
            gh_calls: list[list[str]] = []

            def run_gh(name: str, args: Sequence[str]) -> proc.Completed:
                self.assertEqual(name, "gh")
                argv = list(args)
                gh_calls.append(argv)
                if argv[:2] == ["pr", "merge"]:
                    return proc.Completed(1, "", gateway_503 if site == "resend-dispatch" else base_moved)
                if argv[-2:] == ["--jq", '.head.sha // "-"']:
                    return proc.Completed(0, "head-sha\n", "")
                if argv == STATE_READ:
                    # The forwarded call reads back before the resend's budget gate expires the lease.
                    probe = OPEN if site == "resend-dispatch" and write_gates == 1 else PROBES[mode]
                    if isinstance(probe, GhOk):
                        return proc.Completed(0, probe.stdout + "\n", "")
                    return proc.Completed(1, "", gateway_503)
                raise AssertionError(f"unexpected gh call: {argv}")

            cfg = Config(repo="o/r", reviewer="r", round_threshold=None, round_gap=0,
                         api_attempts=2 if site == "resend-dispatch" else 1, api_backoff=0)
            session = GhSession(cfg, run=run_gh, sleep=lambda _s: None, budget=budget)
            opts = Options("7", gh_args=["--merge"], forwarded=forwarded)
            merge = Merge(session, "o/r", "7", load_gate_config({}), FuncClock(), opts)
            pre_reads = 0

            def fake_pre_reads(
                active_build: BuildVerdict | None, active_lease: mergelease.MergeLease | None, *, resend: bool,
            ) -> tuple[bool, str | None]:
                nonlocal pre_reads
                pre_reads += 1
                self.assertIsNotNone(active_build)
                assert active_lease is not None
                active_lease.verify()
                if site == "before-write-call" and pre_reads == 1:
                    clock.return_value = 10.0 + mergelease.TTL
                elif site == "outer-call" and pre_reads == 2 and not resend:
                    clock.return_value = 10.0 + mergelease.TTL
                return True, None

            lease_replies = ["taken\n", "renewed\n", "renewed\n", "released\n"]
            if site.startswith("before-write"):
                lease_replies = ["taken\n", "renewed\n", "released\n"]
            with (
                mock.patch.dict(os.environ, {"FLEET_ANCHOR": "local"}),
                mock.patch.object(mergelease, "_lease_time", clock),
                mock.patch.object(mergelease.MergeLease, "_call", side_effect=lease_replies) as lease_call,
                mock.patch.object(merge, "pre_merge_reads", side_effect=fake_pre_reads),
            ):
                os.environ.pop("FLEET_REGISTRY_PIN", None)
                try:
                    rc, stdout, _ = self._run_merge_in_process(merge, build=build)
                except cli.Exit as exc:
                    return None, exc, "", gh_calls, list(lease_call.call_args_list)
                return rc, None, stdout, gh_calls, list(lease_call.call_args_list)

        for site in ("outer-call", "outer-dispatch", "resend-dispatch"):
            forwarded_cases = (False, True) if site.endswith("dispatch") else (False,)
            for forwarded in forwarded_cases:
                for mode in ("judged", "unjudged", "unmerged", "unknown"):
                    with self.subTest(site=site, forwarded=forwarded, mode=mode):
                        rc, exc, stdout, calls, lease_calls = run_lease_race(site=site, mode=mode, forwarded=forwarded)
                        self.assertEqual(len([c for c in calls if c[:2] == ["pr", "merge"]]), 1)
                        resend = site == "resend-dispatch"
                        expected = 2 if resend and mode == "unknown" else 1
                        self.assertEqual(calls.count(STATE_READ), expected + int(resend and forwarded))
                        self.assertEqual(lease_calls[-1], mock.call("release"))
                        if mode == "judged":
                            self.assertEqual((rc, exc), (0, None))
                            self.assertIn("o/r#7 merged=true state=MERGED", stdout)
                        else:
                            assert exc is not None
                            if mode == "unjudged":
                                self.assertEqual(exc.rc, 1)
                                self.assertIn("MERGED at an UNJUDGED head", exc.message)
                            elif mode == "unmerged":
                                self.assertEqual(exc.rc, 3)
                                self.assertIn("merge lease ownership expired or was lost", exc.message)
                                self.assertNotIn("UNKNOWN whether", exc.message)
                            else:
                                self.assertEqual(exc.rc, 3)
                                self.assertIn("UNKNOWN whether o/r#7 merged", exc.message)
                                expected_action = (
                                    "the resend of a merge request the gateway refused"
                                    if site == "resend-dispatch"
                                    else "the retry of a refused merge request"
                                )
                                self.assertIn(expected_action, exc.message)
                                self.assertIn("merge lease ownership expired or was lost", exc.message)

        # Negative controls: dispatch-time lease refusal before the first merge write never probes REST.
        for site in ("before-write-call", "before-write-dispatch"):
            with self.subTest(control=site):
                rc, exc, _, calls, lease_calls = run_lease_race(site=site, mode="judged")
                self.assertIsNone(rc)
                assert exc is not None
                self.assertEqual(exc.rc, 3)
                self.assertIn("merge lease ownership expired or was lost", exc.message)
                self.assertEqual(calls, [])
                self.assertEqual(lease_calls[-1], mock.call("release"))

    def test_absent_retry_limit_after_write_confirms_or_keeps_refusal(self) -> None:
        conflict = "GraphQL: Pull Request has merge conflicts (mergePullRequest)"
        for mode in ("judged", "unjudged", "unmerged", "unknown"):
            with self.subTest(mode=mode):
                merge = Merge(self.session, "o/r", "7", load_gate_config({}), FuncClock(), Options("7"))
                retry_answers = [GhFailed(), GhOk("true"), PROBES[mode]]
                with (
                    mock.patch.object(merge, "pre_merge_reads", side_effect=[(True, None), (False, None), (False, None)]),
                    mock.patch.object(self.session, "retry", side_effect=retry_answers) as retry,
                    mock.patch.object(self.session, "err_line", side_effect=[conflict, "HTTP 503"]),
                ):
                    if mode == "judged":
                        got_rc, stdout, _ = self._run_merge_in_process(merge)
                        self.assertEqual(got_rc, 0)
                        self.assertIn("o/r#7 merged=true state=MERGED", stdout)
                    else:
                        with self.assertRaises(cli.Exit) as caught:
                            self._run_merge_in_process(merge)
                        if mode == "unjudged":
                            self.assertEqual(caught.exception.rc, 1)
                            self.assertIn("MERGED at an UNJUDGED head", caught.exception.message)
                        elif mode == "unmerged":
                            self.assertEqual(caught.exception.rc, 1)
                            self.assertIn("base kept moving under its ABSENT verdict (3 gate reads)", caught.exception.message)
                        else:
                            self.assertEqual(caught.exception.rc, 3)
                            self.assertIn("UNKNOWN whether o/r#7 merged", caught.exception.message)
                            self.assertIn("base kept moving under its ABSENT verdict (3 gate reads)", caught.exception.message)
                merge_calls = [c for c in retry.call_args_list if c.args[1][:2] == ["pr", "merge"]]
                probe_calls = [c for c in retry.call_args_list if c.args[1] == STATE_READ]
                self.assertEqual(len(merge_calls), 1)
                self.assertEqual(len(probe_calls), 1)

        # Negative control: hitting the ABSENT retry limit before any merge write never probes REST.
        merge = Merge(self.session, "o/r", "7", load_gate_config({}), FuncClock(), Options("7"))
        with (
            mock.patch.object(merge, "pre_merge_reads", side_effect=[(False, None), (False, None), (False, None)]),
            mock.patch.object(self.session, "retry") as retry,
            self.assertRaises(cli.Exit) as caught,
        ):
            self._run_merge_in_process(merge)
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("base kept moving under its ABSENT verdict (3 gate reads)", caught.exception.message)
        retry.assert_not_called()


class Turns(unittest.TestCase):
    """MERGE LEASE's TURNS (#1921): merges of one repository against the real anchor script, with the
    gate, the build and GitHub substituted."""

    CONFIG = "command make\ninput *.c\n"
    ABSENT = proc.Completed(1, "", "gh: Not Found (HTTP 404)\n")

    def setUp(self) -> None:
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.enterContext(mock.patch.dict(os.environ, {"FLEET_ANCHOR": "local", "FLEET_ANCHOR_STATE": state.name}))
        os.environ.pop("FLEET_REGISTRY_PIN", None)
        self.enterContext(mock.patch.object(mergelease, "_POLL", 0.05))
        self.tip = "b0" * 20
        self.landed: list[str] = []
        self.builds: list[tuple[str, str]] = []
        self.reads: list[str] = []
        self.err = io.StringIO()

    def gh(self, pr: str, turns: str, config: str) -> Callable[[str, Sequence[str]], proc.Completed]:
        def run(_name: str, args: Sequence[str]) -> proc.Completed:
            argv = list(args)
            if argv[:2] == ["pr", "merge"]:
                self.landed.append(pr)
                self.tip = f"b{len(self.landed)}" * 20
                return proc.Completed(0, "", "")
            self.reads.append(argv[-1])
            if argv[-1].endswith("/ship-pr-merge-build"):
                return proc.Completed(0, config, "")
            if argv[-1].endswith("/ship-pr-merge-turns"):
                return proc.Completed(0, turns, "") if turns else self.ABSENT
            if argv[1] == "repos/o/r/contents/.github":
                return proc.Completed(0, "1\nworkflows\n", "")
            if argv[-1] == f"repos/o/r/issues/{pr}/comments?per_page=100":
                return proc.Completed(0, "[]\n", "")
            if f"query={THREADS_QUERY}" in argv:
                return proc.Completed(0, THREADS + "\n", "")
            if argv == ["api", f"repos/o/r/pulls/{pr}", "--jq", STATE_READ[-1]]:
                return proc.Completed(0, "merged=true state=MERGED\thead-sha\tmc\tfalse\n", "")
            raise AssertionError(f"unexpected gh call: {argv}")
        return run

    def merge(self, pr: str, *, turns: str = "lease fleet\n", config: str = CONFIG,
              clock: FuncClock | None = None) -> Merge:
        session = GhSession(Config(repo="o/r", reviewer="r", round_threshold=None, round_gap=0, api_attempts=1, api_backoff=0),
                            run=self.gh(pr, turns, config), sleep=lambda _s: None)
        merge = Merge(session, "o/r", pr, load_gate_config({}), clock or FuncClock(), Options(pr))
        merge.gate.check_sha = "head-sha"

        def reads(build: BuildVerdict | None, lease: mergelease.MergeLease | None, *, resend: bool) -> tuple[bool, str | None]:
            if lease is not None:
                lease.verify()
            return True, self.tip if build is not None and build.base_sha != self.tip else None

        def drift() -> Drift:
            return Drift(0, "main", "head-sha", self.tip)

        for name in ("check_checkout", "branch_tip_gate", "judge"):
            self.enterContext(mock.patch.object(merge, name))
        self.enterContext(mock.patch.object(merge, "pre_merge_reads", side_effect=reads))
        self.enterContext(mock.patch.object(merge, "drift", side_effect=drift))
        self.enterContext(mock.patch.object(merge, "fleet_holds_preflight"))
        self.enterContext(mock.patch.object(merge.multi, "warn"))
        self.enterContext(mock.patch.object(merge.gate, "advisory_policy", return_value=0))
        return merge

    def race(self, second_builds: bool, *, cut_off: bool = False) -> dict[str, int]:
        """#7 is in its build when #8 starts; #7's build ends once #8 is waiting behind it, or ended.
        ``cut_off``: #8 finds the lease held, then its box alone loses the anchor while #7 goes on renewing."""
        building, second_moved = threading.Event(), threading.Event()
        real_call = mergelease.MergeLease._call  # pyright: ignore[reportPrivateUsage]

        held: list[str] = []
        real_tool = proc.run_tool

        def call(lease: mergelease.MergeLease, action: str, **how: float) -> str:
            reply = real_call(lease, action, **how)  # pyright: ignore[reportArgumentType]
            if lease.pr == "8" and reply.startswith("held"):
                held.append(reply)
                if not cut_off:
                    second_moved.set()
            return reply

        def tool(name: str, args: Sequence[str], **how: Any) -> proc.Completed:
            if cut_off and held and "8" in args:
                return proc.Completed(255, "", "")
            return real_tool(name, args, **how)

        def build(_s: object, _r: str, pr: str, head: str, drift: Drift, config: BuildConfig, **_: object) -> BuildVerdict | None:
            if pr == "8" and not second_builds:
                return None
            assert drift.base_sha is not None
            self.builds.append((pr, drift.base_sha))
            if pr == "7":
                building.set()
                self.assertTrue(second_moved.wait(60))
                self.assertEqual(self.landed, [])
            return BuildVerdict(head, "main", drift.base_sha, config)

        def refresh(_r: str, pr: str, verdict: BuildVerdict, tip: str, **_: object) -> BuildVerdict:
            self.builds.append((pr, tip))
            return BuildVerdict(verdict.head_sha, "main", tip, verdict.config)

        rcs: dict[str, int] = {}
        elapsed = 0.0

        def advance(seconds: float) -> None:
            nonlocal elapsed
            elapsed += seconds * 100

        first, second = self.merge("7"), self.merge("8", clock=FuncClock(time=lambda: elapsed, sleep=advance) if cut_off else None)

        def run(pr: str, merge: Merge) -> None:
            try:
                rcs[pr] = merge.run()
            except cli.Exit as exc:
                rcs[pr] = exc.rc
            if pr == "8":
                second_moved.set()

        with (
            mock.patch.object(mergelease.MergeLease, "_call", call),
            mock.patch.object(proc, "run_tool", tool),
            mock.patch.object(merge_mod, "merge_build", side_effect=build),
            mock.patch.object(merge_mod, "refresh_build", side_effect=refresh),
            mock.patch.object(merge_mod, "cancel_merged", return_value=0),
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.err),
        ):
            threads = [threading.Thread(target=run, args=("7", first), daemon=True),
                       threading.Thread(target=run, args=("8", second), daemon=True)]
            threads[0].start()
            self.assertTrue(building.wait(60))
            threads[1].start()
            for thread in threads:
                thread.join(120)
        return rcs

    def test_a_merge_that_builds_nothing_cannot_overtake_a_build(self) -> None:
        self.assertEqual(self.race(second_builds=False), {"7": 0, "8": 0}, self.err.getvalue())
        self.assertEqual(self.landed, ["7", "8"])
        self.assertEqual(self.builds, [("7", "b0" * 20)])

    def test_the_next_merge_builds_once_on_the_base_the_first_left(self) -> None:
        self.assertEqual(self.race(second_builds=True), {"7": 0, "8": 0}, self.err.getvalue())
        self.assertEqual(self.landed, ["7", "8"])
        self.assertEqual(self.builds, [("7", "b0" * 20), ("8", "b1" * 20)])

    def test_a_merge_cut_off_from_the_anchor_cannot_overtake_a_holder_that_is_not(self) -> None:
        self.assertEqual(self.race(second_builds=False, cut_off=True), {"7": 0, "8": 3}, self.err.getvalue())
        self.assertEqual(self.landed, ["7"])
        self.assertEqual(self.builds, [("7", "b0" * 20)])

    def run_alone(self, merge: Merge, *builds: object) -> int:
        with (
            mock.patch.object(merge_mod, "merge_build", side_effect=builds),
            mock.patch.object(merge_mod, "cancel_merged", return_value=0),
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.err),
        ):
            return merge.run()

    def test_a_refused_slot_ends_the_merge_after_one_attempt_and_frees_the_lease(self) -> None:
        """The caller runs it again (#1921's scope decision); the next merge has the lease at once."""
        asked: list[object] = []

        def refuse(*_: object, turn: str, **__: object) -> None:
            asked.append(turn)
            raise cli.Exit(3, "refused")

        merge = self.merge("7")
        merge.opts = merge_mod.parse(["-C", "/a clone", "7", "--wait", "--slot-wait", "9", "--", "--subject", "~/s", "--body", "one\ntwo"],
                                     load_gate_config({}))
        with (mock.patch.object(merge_mod, "merge_build", side_effect=refuse), mock.patch.object(merge_mod, "clone_preflight"),
              mock.patch.object(merge, "conflict_preflight"), contextlib.redirect_stderr(self.err),
              self.assertRaises(cli.Exit) as caught):
            merge.run()
        self.assertEqual((caught.exception.rc, self.landed), (3, []))
        self.assertEqual(asked, ["pr-review.sh merge -C /a\\ clone o/r#7 --wait --slot-wait 9 -- --subject \\~/s --body $'one\\ntwo'"],
                         "one line, whatever the words hold")
        self.assertEqual(self.err.getvalue().count("release acknowledged"), 1)
        waits = mock.Mock(side_effect=AssertionError("the lease was not free"))
        self.assertEqual(self.run_alone(self.merge("8", clock=FuncClock(sleep=waits)), None), 0)
        self.assertEqual(self.landed, ["8"])

    def test_a_config_that_names_its_own_lease_during_the_wait_keeps_the_turn_it_has(self) -> None:
        """The turn is that lease already: taken again, it would wait for itself."""
        elapsed = 0.0

        def advance(seconds: float) -> None:
            nonlocal elapsed
            elapsed += seconds * 100

        always = BuildConfig("make", (), trigger="always", fleet_lease=True)
        merge = self.merge("7", clock=FuncClock(time=lambda: elapsed, sleep=advance))
        with mock.patch.object(merge_mod, "read_config", side_effect=[BuildConfig("make", ("*.c",)), always]):
            self.assertEqual(self.run_alone(merge, BuildVerdict("head-sha", "main", self.tip, always)), 0)
        self.assertEqual(self.landed, ["7"])
        self.assertEqual(self.err.getvalue().count("acquired merge lease"), 1)

    def test_a_repository_without_the_file_or_with_its_own_lease_takes_no_turn(self) -> None:
        self.assertEqual(self.run_alone(self.merge("7", turns=""), None), 0)
        self.assertNotIn("merge lease", self.err.getvalue())
        self.reads.clear()
        self.assertEqual(self.run_alone(self.merge("8", config="command make\ntrigger always\nlease fleet\n"), None), 0)
        self.assertEqual([r for r in self.reads if r.endswith("ship-pr-merge-turns")], [], "the config's own lease: no read")

    def wait_for_the_configs_lease(self, *, wait: int, build: int, freed: int, moves: bool = False) -> tuple[int, list[str]]:
        """#7, given ``--wait=<wait>`` (0: none), builds for ``build`` s and then finds the config's own
        lease held by #8, which leaves it ``freed`` s after #7's start, having moved the base or not.
        The exit status and the bases built, all on a fake clock."""
        elapsed = 0.0
        built: list[str] = []
        record = Path(os.environ["FLEET_ANCHOR_STATE"], "merge-leases", "owner-o", "r.lease")
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(f"{'0' * 31}1\t8\t{int(time.time()) + 3600}\n", encoding="utf-8")

        def advance(seconds: float) -> None:
            nonlocal elapsed
            elapsed += seconds * 2000  # 100 s a poll
            if elapsed >= freed and record.exists():
                record.unlink()
                if moves:
                    self.tip = "c1" * 20

        def first(_s: object, _r: str, _pr: str, head: str, drift: Drift, config: BuildConfig, **_: object) -> BuildVerdict:
            nonlocal elapsed
            elapsed += build
            assert drift.base_sha is not None
            built.append(drift.base_sha)
            return BuildVerdict(head, "main", drift.base_sha, config)

        def refresh(_r: str, _pr: str, verdict: BuildVerdict, tip: str, **_: object) -> BuildVerdict:
            built.append(tip)
            return BuildVerdict(verdict.head_sha, "main", tip, verdict.config)

        merge = self.merge("7", config="command make\ntrigger always\nlease fleet\n",
                           clock=FuncClock(time=lambda: elapsed, sleep=advance))
        merge.opts.wait_for = merge.gate.deadline = wait
        with (
            mock.patch.object(merge_mod, "merge_build", side_effect=first),
            mock.patch.object(merge_mod, "refresh_build", side_effect=refresh),
            mock.patch.object(merge_mod, "cancel_merged", return_value=0),
            mock.patch.object(merge_mod, "clone_preflight"), mock.patch.object(merge, "conflict_preflight"),
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.err),
        ):
            try:
                return merge.run(), built
            except cli.Exit as exc:
                self.err.write(exc.message)
                return exc.rc, built

    def test_the_wait_for_the_configs_lease_is_what_is_left_of_the_merge_wait(self) -> None:
        """#2407: the build that passed before the wait is used, or refreshed where the base moved."""
        for moves, bases in ((False, ["b0" * 20]), (True, ["b0" * 20, "c1" * 20])):
            with self.subTest(moves=moves):
                self.landed, self.tip, self.err = [], "b0" * 20, io.StringIO()
                got = self.wait_for_the_configs_lease(wait=5400, build=800, freed=3800, moves=moves)
                self.assertEqual(got, (0, bases), self.err.getvalue())
                self.assertEqual(self.landed, ["7"])
                self.assertIn("waiting up to 4600s for the merge lease held by o/r#8", self.err.getvalue())

    def test_the_wait_for_the_configs_lease_is_never_under_its_floor(self) -> None:
        for wait, freed, rc in ((0, 2500, 0), (0, 9000, 1), (2000, 9000, 1)):
            with self.subTest(wait=wait, freed=freed):
                self.landed, self.tip, self.err = [], "b0" * 20, io.StringIO()
                got = self.wait_for_the_configs_lease(wait=wait, build=800, freed=freed)
                self.assertEqual(got, (rc, ["b0" * 20]), self.err.getvalue())
                self.assertEqual(self.landed, [] if rc else ["7"])
                self.assertIn("waiting up to 1800s for the merge lease held by o/r#8", self.err.getvalue())
                self.assertEqual("merge lease wait ran out after 1800s" in self.err.getvalue(), bool(rc))

    def test_an_unread_or_malformed_file_refuses(self) -> None:
        for turns in ("lease local\n", "# nothing\n"):
            with self.subTest(turns=turns), self.assertRaises(cli.Exit) as caught:
                self.run_alone(self.merge("7", turns=turns), None)
            self.assertEqual(caught.exception.rc, 2)
        merge = self.merge("7")
        with (mock.patch.object(merge_mod, "read_config", return_value=BuildConfig("make", ("*.c",))),
              mock.patch.object(merge, "holds_preflight"),
              mock.patch.object(merge.session, "retry", return_value=GhUnanswered()), self.assertRaises(cli.Exit) as caught):
            self.run_alone(merge, None)
        self.assertEqual(caught.exception.rc, 3)
        self.assertIn("Whether its merges take turns is UNKNOWN", caught.exception.message)
        self.assertEqual(self.landed, [])


class Production(MergeCase):
    def test_a_green_head_merges_bound_to_the_gated_head(self) -> None:
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("build signal o/r#7 @headsha: green — 1 build checks passed", done.stdout)
                self.assertIn("base-drift file overlap o/r#7: none", done.stdout)
                self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)
                merges = [c for c in self.calls() if c[:2] == ["pr", "merge"]]
                self.assertEqual(merges, [["pr", "merge", "7", "--repo", "o/r", "--match-head-commit", "headsha", "--merge"]])

    def test_a_forwarded_gateway_resend_rechecks_before_sending_the_same_arguments(self) -> None:
        self.route([self.state("merged=false state=open\theadsha\t-\tfalse"),
                    (MERGE, 1, "", "gh: HTTP 503: Service Unavailable\n"), *GREEN])
        clock = Path(self.dir, "clock")
        clock.write_text("1780000000\n")
        done = self.run_cmd(self.entries()[0], "merge", "o/r#7", "--", "--merge", SHIP_PR_API_ATTEMPTS="2",
                            SHIP_PR_TEST_CLOCK=str(clock))
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        calls = self.calls()
        first, second = [i for i, args in enumerate(calls) if args[:2] == ["pr", "merge"]]
        self.assertEqual(calls[first], calls[second])
        read_back, *rereads = calls[first + 1 : second]
        self.assertIn("merged=\\(.merged)", " ".join(read_back), "a forwarded call's gateway text may be a cleanup's")
        self.assertTrue(any("reviewThreads" in arg for args in rereads for arg in args), rereads)
        self.assertEqual(rereads[-1][1], "repos/o/r/git/ref/heads/topic")
        self.assertEqual(rereads, calls[first - len(rereads) : first])

    def test_a_pr_merged_at_another_head_is_not_this_merge(self) -> None:
        """ludics#823: gh finds the PR already merged, makes no merge request and exits 0 with its
        warning on stderr (gh v2.101.0); the merged head decides, not gh's exit."""
        merged_elsewhere = [(MERGE, 0, "", "! Pull request o/r#7 was already merged\n"), *GREEN]
        at_another = [(["merged=\\(.merged)"], 0, "merged=true state=closed\tlandedsha\n", ""), *merged_elsewhere]
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(at_another)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("o/r#7 is MERGED at an UNJUDGED head landedsh (the gate judged headsha)", done.stderr)
                self.route(merged_elsewhere)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)

    def test_a_timed_out_merge_call_is_ambiguous_and_never_re_sent(self) -> None:
        """#708: a 504 is the gateway giving up on a backend that may have merged the PR."""
        timed_out = [(MERGE, 1, "", "HTTP 504 (https://api.github.com/graphql)\n"), *GREEN]
        clock = Path(self.dir, "clock")
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route([self.state("merged=false state=open\theadsha\t-\tfalse"), *timed_out])
                clock.write_text("1780000000\n")
                done = self.run_cmd(entry, "merge", "o/r#7", SHIP_PR_API_ATTEMPTS="3", SHIP_PR_TEST_CLOCK=str(clock))
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertIn("gh pr merge failed AMBIGUOUSLY: HTTP 504", done.stderr)
                self.assertIn("o/r#7 is NOT merged after 8 reads with 5s pauses (merged=false state=open, head headsha)", done.stderr)
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1)

    def test_a_forwarded_cleanups_gateway_failure_after_the_landing_sends_one_merge(self) -> None:
        """``--delete-branch`` runs after the merge, so its 503 is no proof that nothing landed."""
        landed = self.state(f"merged=true state=closed\theadsha\t{'c' * 40}\tfalse")
        self.route([landed, (MERGE, 1, "", "gh: HTTP 503: Service Unavailable\n"), *GREEN])
        done = self.run_cmd(self.entries()[0], "merge", "o/r#7", "--", "--merge", "--delete-branch", SHIP_PR_API_ATTEMPTS="3")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The PR reads back MERGED", done.stderr)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1)

    def test_a_forwarded_close_out_found_armed_before_a_resend_is_disarmed(self) -> None:
        armed = self.state("merged=false state=open\theadsha\t-\ttrue")
        self.route([armed, (When(prefix=("pr", "merge"), text=("--disable-auto",)), 0, "", ""),
                    (MERGE, 1, "", "gh: HTTP 503: Service Unavailable\n"), (["--jq .base.ref"], 0, "main\n", ""),
                    (["mergeQueue"], 0, "\n", ""), *GREEN])
        done = self.run_cmd(self.entries()[0], "merge", "o/r#7", "--require-green", "--", "--merge", SHIP_PR_API_ATTEMPTS="3")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("auto-merge DISABLED again", done.stderr)
        writes = [c for c in self.calls() if c[:2] == ["pr", "merge"]]
        self.assertEqual([("--disable-auto" in c) for c in writes], [False, True], writes)

    def state(self, answer: str, rc: int = 0, err: str = "") -> Route:
        """The PR's state as ``_STATE_JQ`` projects it."""
        return ["merged=\\(.merged)"], rc, answer + "\n" if answer else "", err

    def test_an_ambiguous_failure_reports_the_state_the_pr_reads_back_as(self) -> None:
        """#1723: lukstafi/ocannl-staging#2641's 504 had merged the PR, and merge exited 3."""
        landed = "c" * 40
        failures = ("HTTP 504 (https://api.github.com/graphql)\n",
                    "GraphQL: Something went wrong while executing your query. (mergePullRequest)\n")
        at_the_head = self.state(f"merged=true state=closed\theadsha\t{landed}\tfalse")
        for failure in failures:
            with self.subTest(failure=failure):
                self.route([at_the_head, (MERGE, 1, "", failure), *GREEN])
                done = self.run_cmd(self.entries()[0], "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertTrue(done.stdout.endswith(f"o/r#7 merge commit {landed}\no/r#7 merged=true state=closed\n"), done.stdout)
                self.assertIn(f"failed AMBIGUOUSLY: {failure.strip()}. The PR reads back MERGED", done.stderr)
                self.assertEqual(sum("merged=\\(.merged)" in " ".join(c) for c in self.calls()), 1, "one read settles it")
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1)
        for answer, rc, said in (
            (self.state(f"merged=true state=closed\tothersha\t{landed}\tfalse"), 1, "MERGED at an UNJUDGED head othersha"),
            (self.state("merged=false state=closed\theadsha\t-\tfalse"), 1, "o/r#7 is CLOSED without merging"),
            (self.state("", 1, "HTTP 503\n"), 3, "It may have LANDED, and the PR could not be read back (HTTP 503)"),
            (self.state("null"), 3, "It may have LANDED: REST answered 'null'"),
        ):
            with self.subTest(said=said):
                self.route([answer, (MERGE, 1, "", failures[0]), *GREEN])
                done = self.run_cmd(self.entries()[0], "merge", "o/r#7")
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertIn(said, done.stderr)
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1)

    def test_graphqls_merge_conflicts_answer_is_a_conflict(self) -> None:
        """#1244: GitHub's GraphQL answer to merging a conflicting PR says no merge happened, so it
        takes the mergeable-field re-read (false: bring the base in), never the ambiguous exit 3."""
        conflict = [
            (MERGE, 1, "", "GraphQL: Pull Request has merge conflicts (mergePullRequest)\n"),
            ([".mergeable | tostring"], 0, "false\n", ""),
            *GREEN,
        ]
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(conflict)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("really does not merge cleanly (mergeable=false after the recompute)", done.stderr)
                self.assertNotIn("AMBIGUOUSLY", done.stderr)
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1)

    def test_merge_refusals_read_only_the_whole_first_stderr_line(self) -> None:
        conflict = "GraphQL: Pull Request has merge conflicts (mergePullRequest)\n"
        unknown = "GraphQL: Could not read the head commit. (mergePullRequest)\n"
        for out, err in ((conflict, unknown), ("", unknown + conflict)):
            with self.subTest(out=out, err=err):
                self.route([self.state("", 1, "HTTP 503\n"), (MERGE, 1, out, err), *GREEN])
                done = self.run_cmd(self.entries()[0], "merge", "o/r#7")
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertIn(f"gh pr merge failed AMBIGUOUSLY: {unknown.strip()}", done.stderr)
                self.assertNotIn("mergeable | tostring", str(self.calls()), "never read as a conflict")
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1)

    def test_a_second_before_gh_replaces_the_first(self) -> None:
        """The harness's own (ludics#2308): the second call used to leave a gh that exec'd itself for ever."""
        def answer() -> str:
            return subprocess.run([os.path.join(self.dir, "gh"), "x"], capture_output=True, text=True, check=True, timeout=30).stdout

        self.route([(["x"], 0, "answer\n", "")])
        self.before_gh("print('first', flush=True)\n")
        self.assertEqual(answer(), "first\nanswer\n")
        self.before_gh("print('second', flush=True)\n")
        self.assertEqual(answer(), "second\nanswer\n")
        self.plain_gh()
        self.assertEqual(answer(), "answer\n")

    def test_merge_requests_plain_gh_output_even_when_color_is_forced(self) -> None:
        refusal = "X Pull request o/r#7 is not mergeable: the merge commit cannot be cleanly created.\n"
        coloured = "\x1b[31mX\x1b[0m" + refusal[1:]
        self.before_gh(
            'if sys.argv[1:3] == ["pr", "merge"] and not os.getenv("NO_COLOR"):\n'
            f"    sys.stderr.write({coloured!r})\n"
            "    sys.exit(1)\n"
        )
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route([(MERGE, 1, "", refusal), ([".mergeable | tostring"], 0, "false\n", ""), *GREEN])
                done = self.run_cmd(entry, "merge", "o/r#7", CLICOLOR_FORCE="1", NO_COLOR="")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("really does not merge cleanly", done.stderr)

    def test_every_merge_call_is_sent_to_github_com_whatever_server_gh_defaults_to(self) -> None:
        """With no GH_HOST, a gh signed in to one other server would read and merge a same-named
        repository there (#2116). A GH_HOST naming another server is still refused, not overridden."""
        hosts = Path(self.dir, "hosts")
        self.before_gh(
            f"with open({str(hosts)!r}, 'a', encoding='utf-8') as log:\n"
            "    log.write(os.environ.get('GH_HOST', 'gh default') + '\\n')\n"
        )
        unset = {k: v for k, v in os.environ.items() if k != "GH_HOST"}
        for entry in self.entries():
            for words in ([], ["--", "--merge"]):
                with self.subTest(entry=entry[0], words=words), mock.patch.dict(os.environ, unset, clear=True):
                    self.route(GREEN)
                    hosts.write_text("")
                    done = self.run_cmd(entry, "merge", "o/r#7", *words)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn(["pr", "merge"], [c[:2] for c in self.calls()])
                    self.assertEqual(hosts.read_text().splitlines(), ["github.com"] * len(self.calls()))
            with self.subTest(entry=entry[0], refused=True):
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7", GH_HOST="ghe.example.com")
                self.assertEqual((done.returncode, self.calls()), (2, []), done.stdout + done.stderr)
                self.assertIn("GH_HOST names ghe.example.com", done.stderr)


if __name__ == "__main__":
    unittest.main()

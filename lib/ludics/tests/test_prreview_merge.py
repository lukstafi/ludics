"""Production runs ``pr-review.sh checks`` and ``merge`` end to end: through
``scripts/py -m ludics.prreview`` and through the shell script's ``main`` (which execs the Python),
with a gh BINARY on PATH that answers by route (tests/fake.py's ``When``) -- no shell
function, no bridge.

The fixture suites (test-pr-review-checks-absent.sh, test-pr-review-merge.sh,
test-pr-review-base-drift.sh) pin the behaviour through the sourced stubs and the shell bridge;
these pin that the forward carries the arguments, the constants and the exits the same way when
gh is whatever is on PATH.

RetryGates exercises the retry exit codes and post-write confirmation paths in-process by
substituting gate, build, lease and API outcomes.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from ludics import cli, proc
from ludics.prreview import evidence, merge as merge_mod, mergelease
from ludics.prreview.budget import Budget
from ludics.prreview.checkpoint import Post, comment_id, headed, heading, hold_of, parse_verdict, post_of
from ludics.prreview.clock import FuncClock
from ludics.prreview.core import Config, GhFailed, GhOk, GhRefusedOwn, GhSession, GhUnanswered
from ludics.prreview.drift import Drift
from ludics.prreview.gate import load_gate_config
from ludics.prreview.merge import Merge, Options
from ludics.prreview.mergebuild import BuildConfig, BuildVerdict, Listed
from ludics.tests.fake import Answer, FakeTool, When

LIB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ROOT = os.path.dirname(LIB)
PY = os.path.join(ROOT, "scripts", "py")
PR_REVIEW = os.path.join(ROOT, "ship-pr", "scripts", "pr-review.sh")

COMPARE = json.dumps({"behind_by": 0, "ahead_by": 1, "merge_base_commit": {"sha": "mb"}, "files": []})
THREADS = json.dumps({"totalCount": 0, "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []})

# A route's matcher: a ``When``, or text needles (``When(text=...)``) that all appear in the call.
Route = tuple[When | list[str], int, str, str]
# The merge call itself, by argv prefix: a read whose arguments merely hold the substrings "pr"
# and "merge" (the merge-build config's path, .github/ship-pr-merge-build) never matches it.
MERGE = When(prefix=("pr", "merge"))
STATE_READ = ["api", "repos/o/r/pulls/7", "--jq", Merge._STATE_JQ]  # pyright: ignore[reportPrivateUsage]
OPEN = GhOk("merged=false state=open\thead-sha\t-\tfalse")
PROBES = {
    "judged": GhOk("merged=true state=MERGED\thead-sha\tmc\tfalse"),
    "unjudged": GhOk("merged=true state=MERGED\tlanded-sha\tmc\tfalse"),
    "unmerged": OPEN,
    "unknown": GhUnanswered(),
}

# The reads of one green, clean merge, most specific first (the first route that holds for the
# call answers it): the output each would have printed after its --jq.
GREEN: list[Route] = [
    (MERGE, 0, "", ""),
    # The branch-tip read (branchtip.py, #960): the PR, then the refs API on its head repository.
    ([".state // ", ".head.repo.full_name"], 0, "open\theadsha\ttopic\to/r\n", ""),
    (["repos/o/r/git/ref/heads/topic"], 0, "headsha\n", ""),
    # A --wait's conflict preflight (ludics-lite#729), before the drift read its projection shares
    # a field with.
    (["\\(.mergeable)"], 0, "true\tclean\tmain\n", ""),
    (["mergeable_state"], 0, "main\theadsha\tclean\n", ""),
    (["merged=\\(.merged)"], 0, "merged=true state=closed\theadsha\n", ""),
    ([".updated_at"], 0, "headsha\t2026-09-01T00:00:00Z\tbasesha\ttopic\to/r\t-\n", ""),
    (['.base.ref // ""'], 0, "main\n", ""),
    ([".default_branch"], 0, "main\n", ""),
    ([".body"], 0, "Nothing to close.\n", ""),
    ([".commits|tostring"], 0, "1\theadsha\n", ""),
    (["pulls/7/commits"], 0, "headsha\tA commit.\n", ""),
    # No merge-build config: a --wait from a directory that is no clone of o/r reads it (#944).
    (["ship-pr-merge-build"], 1, "", "gh: Not Found (HTTP 404)\n"),
    (["ship-pr-merge-turns"], 1, "", "gh: Not Found (HTTP 404)\n"),
    (["ship-pr-advisory-checks"], 1, "", "gh: Not Found (HTTP 404)\n"),
    (["contents/.github"], 0, "1\nworkflows\n", ""),
    (["check-runs"], 0, "ci\tsuccess\thttps://u\t1\n", ""),
    (["actions/runs?head_sha=headsha"], 0, "2026-09-01T00:00:00Z\t100\t1\tpull_request\tci\tcompleted\tsuccess\t1\n", ""),
    (["(.head.sha", "(.base.sha", "(.head.ref"], 0, "headsha\tbasesha\ttopic\n", ""),
    (["commits/main"], 0, "tipsha\n", ""),
    (["compare/"], 0, COMPARE + "\n", ""),
    (["reviewThreads"], 0, THREADS + "\n", ""),
    # The review checkpoint's posts (checkpoint.py, #1242): none.
    (["issues/7/comments?per_page=100"], 0, "[]\n", ""),
]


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
            mock.patch.object(merge_mod.measurement, "own_rows", return_value=[("sched/a.ml",)]) as rows,
            mock.patch.object(merge_mod, "read_comments", side_effect=[[clean], [clean, finding]]) as read,
        ):
            self.assertEqual(self.merge.pre_merge_reads(None, None, resend=False), (True, None))
            with self.assertRaises(cli.Exit) as caught:
                self.merge.pre_merge_reads(None, None, resend=True)
        self.assertEqual((read.call_count, rows.call_count), (2, 2))
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("`cmp` ended with a finding nobody has answered: run rog:/c (u2)", caught.exception.message)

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

    def test_an_unread_or_malformed_file_refuses(self) -> None:
        for turns in ("lease local\n", "# nothing\n"):
            with self.subTest(turns=turns), self.assertRaises(cli.Exit) as caught:
                self.run_alone(self.merge("7", turns=turns), None)
            self.assertEqual(caught.exception.rc, 2)
        merge = self.merge("7")
        with (mock.patch.object(merge_mod, "read_config", return_value=BuildConfig("make", ("*.c",))),
              mock.patch.object(merge.session, "retry", return_value=GhUnanswered()), self.assertRaises(cli.Exit) as caught):
            self.run_alone(merge, None)
        self.assertEqual(caught.exception.rc, 3)
        self.assertIn("Whether its merges take turns is UNKNOWN", caught.exception.message)
        self.assertEqual(self.landed, [])


class Production(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeTool("gh")
        self.gh.route()  # until a test routes, every call is refused
        self.dir = self.gh.dir

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def route(self, routes: Sequence[Route]) -> None:
        self.gh.route(*((w if isinstance(w, When) else When(text=tuple(w)), Answer(rc, out, err))
                        for w, rc, out, err in routes))

    def calls(self) -> list[list[str]]:
        return self.gh.calls()

    def run_cmd(self, entry: list[str], *args: str, cwd: str | None = None, **env: str) -> subprocess.CompletedProcess[str]:
        # No fleet unless a case names one: merge's MEASUREMENT INPUTS read no developer's registry.
        environ = {k: v for k, v in os.environ.items() if not k.startswith(("SHIP_PR_", "LUDICS_", "FLEET_"))}
        environ.update({"PATH": self.dir + os.pathsep + os.environ.get("PATH", ""), "REPO": "",
                        "FLEET_LOCAL_BOX": "not-a-fleet-box",
                        "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0",
                        "SHIP_PR_STATE_DIR": os.path.join(self.dir, "state"), **env})
        return subprocess.run([*entry, *args], capture_output=True, text=True, env=environ, cwd=cwd or self.dir, check=False)

    def entries(self) -> list[list[str]]:
        return [[PY, "-m", "ludics.prreview"], [PR_REVIEW]]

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

    def test_a_blocking_checkpoint_holds_the_merge_and_an_override_posts_first(self) -> None:
        hexed: list[Route] = [(w if isinstance(w, When) else [n.replace("headsha", H) for n in w], rc, out.replace("headsha", H), err)
                              for w, rc, out, err in GREEN]
        comments = (["issues/7/comments?per_page=100"], 0, json.dumps([posted("at-open", "aaaaaaaa", BLOCKING)]) + "\n", "")
        post = (When(prefix=("api", "-X", "POST")), 0, "https://github.com/o/r/pull/7#issuecomment-9\n", "")
        for entry in self.entries():
            with self.subTest(entry=entry[0], case="held"):
                self.route([comments, *hexed])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"REFUSING to merge o/r#7 at {H[:8]}: the review checkpoint holds it", done.stderr)
                self.assertIn(f"CONFIRM_REQUEST 7 {H}", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], case="over"):
                self.route([post, comments, *hexed])
                done = self.run_cmd(entry, "merge", "o/r#7", "--over-checkpoint", "the maintainer cleared it")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                writes = [i for i, c in enumerate(self.calls()) if c[:3] == ["api", "-X", "POST"] or c[:2] == ["pr", "merge"]]
                self.assertEqual([self.calls()[i][:2] for i in writes], [["api", "-X"], ["pr", "merge"]], "the post, then the merge")
                body = [a for a in self.calls()[writes[0]] if a.startswith("body=")][0]
                self.assertIn("the maintainer cleared it", body)
            with self.subTest(entry=entry[0], case="cleared"):
                cleared = json.dumps([posted("at-open", "aaaaaaaa", BLOCKING), posted("confirm", H, "VERDICT: clean")])
                self.route([(["issues/7/comments?per_page=100"], 0, cleared + "\n", ""), *hexed])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_measurement_checkpoint_holds_moved_head_and_override_clears(self) -> None:
        hexed: list[Route] = [(w if isinstance(w, When) else [n.replace("headsha", H) for n in w], rc, out.replace("headsha", H), err)
                              for w, rc, out, err in GREEN]
        older = "aaaaaaaa" + "0" * 32
        same_prefix = H[:8] + "9" * 32
        post = (When(prefix=("api", "-X", "POST")), 0, "https://github.com/o/r/pull/7#issuecomment-10\n", "")
        for entry in self.entries():
            with self.subTest(entry=entry[0], case="moved-after-clean-at-open"):
                stale = json.dumps([posted("at-open", older, "VERDICT: clean", acceptance="measurement")])
                self.route([(["issues/7/comments?per_page=100"], 0, stale + "\n", ""), *hexed])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("measurement acceptance is head-bound", done.stderr)
                self.assertIn(f"CONFIRM_REQUEST 7 {H}", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], case="same-sha8-prefix-holds"):
                collision = json.dumps([posted("at-open", same_prefix, "VERDICT: clean", acceptance="measurement")])
                self.route([(["issues/7/comments?per_page=100"], 0, collision + "\n", ""), *hexed])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], case="over-checkpoint-on-moved-head"):
                stale = json.dumps([posted("at-open", older, "VERDICT: clean", acceptance="measurement")])
                self.route([post, (["issues/7/comments?per_page=100"], 0, stale + "\n", ""), *hexed])
                done = self.run_cmd(entry, "merge", "o/r#7", "--over-checkpoint", "coordinator accepted prior head")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                writes = [i for i, c in enumerate(self.calls()) if c[:3] == ["api", "-X", "POST"] or c[:2] == ["pr", "merge"]]
                self.assertEqual([self.calls()[i][:2] for i in writes], [["api", "-X"], ["pr", "merge"]])
            with self.subTest(entry=entry[0], case="cleared-confirm-exact-head"):
                cleared = json.dumps([posted("at-open", older, "VERDICT: clean", acceptance="measurement"),
                                      posted("confirm", H, "VERDICT: clean", acceptance="measurement")])
                self.route([(["issues/7/comments?per_page=100"], 0, cleared + "\n", ""), *hexed])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def _measuring(self, state: str = "running", **beside: object) -> dict[str, str]:
        """A local anchor holding one stored measurement record of o/r declaring ``bench/`` (written
        as a record, not admitted: the base's registry reads it too, the negative control's ground)."""
        anchor = os.path.join(self.dir, "anchor")
        os.makedirs(os.path.join(anchor, "executions"), exist_ok=True)
        at = "2026-12-10T10:00:00+00:00"
        rid = "wv-t1-box-m1"
        doc: dict[str, object] = {"request_id": rid, "request": {
            "request_id": rid, "wave": "wv", "worker": "w1-1", "transport": "subagent", "purpose": "tables",
            "agent_host": "box", "execution_host": "box", "repository": "o/r", "kind": "measurement",
            "requested_revision": "a" * 40, "issue": "o/r#1"},
            "coordinator": "c1", "lease_token": "tok", "state": state, "created_at": at, "updated_at": at,
            "window": True, "history": [{"at": at, "coordinator": "c1", "action": "reserve", "data": {}}],
            "inputs": ["bench/"], "owner_branch": "claude/w1-1", **beside}
        if state == "concluded":  # a pass's whole evidence: an invalid record would refuse the read (fail open)
            doc.update({"verdict": "pass", "log": "/l", "observed_sha": "a" * 40, "remote_checkout": "/wt", "handle": "h"})
        with open(os.path.join(anchor, "executions", f"{rid}.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return {"FLEET_ANCHOR": "local", "FLEET_ANCHOR_STATE": anchor, "FLEET_BOXES": "box"}

    def _pr_routes(self, path: str, ref: str = "topic") -> list[Route]:
        pull = {"head": {"sha": "headsha", "ref": ref, "repo": {"full_name": "o/r"}},
                "base": {"ref": "main", "sha": "basesha", "repo": {"full_name": "o/r"}}, "changed_files": 1}
        return [(When(prefix=("api", "repos/o/r/pulls/7"), has=()), 0, json.dumps(pull) + "\n", ""),
                (["pulls/7/files"], 0, json.dumps([{"filename": path, "status": "modified"}]) + "\n", "")]

    # The base's renames since the merge base (measurement.py), ahead of GREEN's drift compare.
    BASE_RENAMES: Route = (["compare/headsha...basesha", '.status == "renamed"'], 0, json.dumps({"n": 0, "r": []}) + "\n", "")

    def test_a_measurements_declared_inputs_hold_the_merge_until_its_owner_lands(self) -> None:
        """The same head waits through the window and the owner's PR, then merges."""
        entry = self.entries()[0]
        self.route([self.BASE_RENAMES, *GREEN, *self._pr_routes("bench/a/run.py")])
        done = self.run_cmd(entry, "merge", "o/r#7", **self._measuring())
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("REFUSING to merge o/r#7 at headsha: this PR changes protected measurement inputs", done.stderr)
        for want in ("measurement window wv-t1-box-m1", "wave wv", "worker w1-1 for o/r#1", "bench/a/run.py (bench/)",
                     "--after-execution wv-t1-box-m1", "--after-task", "--over-measurement"):
            self.assertIn(want, done.stderr)
        self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
        owner = {"number": 8, "state": "open", "head": {"ref": "claude/w1-1", "repo": {"full_name": "o/r"}},
                 "base": {"repo": {"full_name": "o/r"}}}
        listing = ["pulls?state=open&per_page=100"]
        self.route([(listing, 0, json.dumps([owner]), ""), self.BASE_RENAMES, *GREEN, *self._pr_routes("bench/a/run.py")])
        anchor = self._measuring("concluded")
        done = self.run_cmd(entry, "merge", "o/r#7", **anchor)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("owner PR #8", done.stderr)
        self.assertNotIn("--after-execution", done.stderr)
        self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
        self.route([(listing, 0, "[]", ""), self.BASE_RENAMES, *GREEN, *self._pr_routes("bench/a/run.py")])
        done = self.run_cmd(entry, "merge", "o/r#7", **anchor)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("MEASUREMENT INPUTS UNREAD", done.stderr, "released by owner closure, not by an unread registry")
        self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]],
                         [["pr", "merge", "7", "--repo", "o/r", "--match-head-commit", "headsha", "--merge"]])
        self.assertFalse(any("pulls/7/files" in " ".join(c) for c in self.calls()), "no candidate, no files read")

    def test_a_path_on_the_projects_list_owes_a_result_at_the_head(self) -> None:
        """THE EVIDENCE LIST (mergebuild.py, #1966) through the real entries: refused without the result,
        merged with it or when the PR changes no listed path, and never merged on unread files."""
        config = "requires-grammar 6\ncommand true\ninput none.c\nevidence gpu run the schedule tests\nevidence-input gpu sched/*\n"
        # A head that is a full hex SHA, for the result line; the build itself is nothing owed.
        def hexed(routes: Sequence[Route]) -> list[Route]:
            return [(w if isinstance(w, When) else [n.replace("headsha", H) for n in w],
                     rc, out.replace("headsha", H), err) for w, rc, out, err in routes]
        clean = [{"html_url": "u", "body": f"{evidence.PREFIX} clean gpu head={H} run=rog:/r"}]
        listed: Route = (["contents/.github/ship-pr-merge-build"], 0, config, "")
        for path, comments, rc, said in (("sched/a.ml", [], 1, "`gpu` (the project's list: 'run the schedule tests') has no result"),
                                         ("sched/a.ml", clean, 0, ""), ("doc/a.md", [], 0, "")):
            with self.subTest(path=path, comments=len(comments)):
                self.route([listed, (["issues/7/comments?per_page=100"], 0, json.dumps(comments) + "\n", ""),
                            *hexed([*GREEN, *self._pr_routes(path)])])
                done = self.run_cmd(self.entries()[0], "merge", "o/r#7", "--override", "the build is elsewhere")
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertIn(said, done.stderr)
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 0 if rc else 1)
        self.route([listed, (["pulls/7/files"], 1, "", "gh: HTTP 503\n"), *hexed([*GREEN, *self._pr_routes("doc/a.md")])])
        done = self.run_cmd(self.entries()[0], "merge", "o/r#7", "--override", "the build is elsewhere")
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])

    def test_a_settings_only_measurement_releases_its_inputs_at_conclusion(self) -> None:
        """ludics#1923: the owner's PR stays open throughout, and only the conclusion releases."""
        entry = self.entries()[0]
        owner = {"number": 8, "state": "open", "head": {"ref": "claude/w1-1", "repo": {"full_name": "o/r"}},
                 "base": {"repo": {"full_name": "o/r"}}}
        for state, rc in (("running", 1), ("concluded", 0)):
            with self.subTest(state=state):
                self.route([(["pulls?state=open&per_page=100"], 0, json.dumps([owner]), ""), self.BASE_RENAMES, *GREEN,
                            *self._pr_routes("bench/a/run.py")])
                done = self.run_cmd(entry, "merge", "o/r#7", **self._measuring(state, settings_only=True))
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertNotIn("MEASUREMENT INPUTS UNREAD", done.stderr)
                self.assertEqual("--after-execution wv-t1-box-m1" in done.stderr, state == "running")
                self.assertNotIn("--after-task", done.stderr)

    def test_a_pr_beside_an_open_measurement_merges_when_it_is_disjoint_or_its_own(self) -> None:
        entry = self.entries()[0]
        post = (When(prefix=("api", "-X", "POST")), 0, "https://github.com/o/r/pull/7#issuecomment-11\n", "")
        for case, path, ref, args in (("disjoint", "benchmark/x", "topic", ()), ("own", "bench/x", "claude/w1-1", ()),
                                      ("over", "bench/x", "topic", ("--over-measurement", "the maintainer accepts a re-measurement"))):
            with self.subTest(case):
                self.route([post, self.BASE_RENAMES, *GREEN, *self._pr_routes(path, ref)])
                done = self.run_cmd(entry, "merge", "o/r#7", *args, **self._measuring())
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                writes = [c[:3] for c in self.calls() if c[:3] == ["api", "-X", "POST"] or c[:2] == ["pr", "merge"]]
                self.assertEqual(writes, [["api", "-X", "POST"], ["pr", "merge", "7"]] if case == "over" else [["pr", "merge", "7"]])
                if case == "over":
                    body = [a for c in self.calls() if c[:3] == ["api", "-X", "POST"] for a in c if a.startswith("body=")][0]
                    self.assertIn("the maintainer accepts a re-measurement", body)
                    self.assertIn("wv-t1-box-m1", body)

    def test_an_assigned_run_holds_a_conflicting_merge_until_its_record_concludes(self) -> None:
        """ludics#1964, end to end: a real clone, and the record in a local anchor's registry."""
        from ludics.tests.test_prreview_assignedrun import Repo
        repo = Repo(os.path.join(self.dir, "git"))
        head, run = repo.branch("topic", {"a": "pr\n"}), repo.branch("claude/w2-1", {"a": "run\n"})
        def real(text: str) -> str:
            return text.replace("headsha", head)
        routes: list[Route] = [(["repos/o/r/git/ref/heads/main"], 0, repo.base + "\n", ""),
                               *((When(text=tuple(map(real, w))) if isinstance(w, list) else w, rc, real(out), err)
                                 for w, rc, out, err in [*GREEN, *self._pr_routes("a")])]
        post = (When(prefix=("api", "-X", "POST")), 0, "https://github.com/o/r/pull/7#issuecomment-12\n", "")
        entry = self.entries()[0]
        for state, args, rc in (("launching", (), 1), ("running", (), 1), ("running", ("--over-run", "the run is repeated anyway"), 0),
                                ("concluded", (), 0)):
            with self.subTest(state=state, args=args):
                self.route([post, *routes])
                env = self._measuring(state)
                path = os.path.join(env["FLEET_ANCHOR_STATE"], "executions", "wv-t1-box-m1.json")
                with open(path, encoding="utf-8") as f:
                    doc = json.load(f)
                for key in ("window", "inputs", "owner_branch"):
                    del doc[key]
                doc["request"].update(kind="correctness", requested_revision=run)
                if state == "concluded":
                    doc["observed_sha"] = run
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(doc, f)
                done = self.run_cmd(entry, "merge", "-C", repo.clone, "o/r#7", *args, **env)
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertNotIn("UNREAD", done.stderr)
                self.assertNotIn("ASSIGNED RUNS:", done.stderr)
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1 - rc)
                if rc:
                    for want in ("would conflict with an assigned run", "correctness run wv-t1-box-m1", "on box", f"runs {run[:8]}",
                                 "conflict in a.", "--after-execution wv-t1-box-m1", "--over-run"):
                        self.assertIn(want, done.stderr)
                bodies = [a for c in self.calls() if c[:3] == ["api", "-X", "POST"] for a in c if a.startswith("body=")]
                self.assertEqual(len(bodies), 1 if args else 0)
                if args:
                    self.assertIn("the run is repeated anyway", bodies[0])

    def test_an_unreachable_registry_is_said_and_merges(self) -> None:
        self.route(GREEN)
        done = self.run_cmd(self.entries()[0], "merge", "o/r#7", FLEET_ANCHOR="no-such-anchor.invalid", FLEET_BOXES="box")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("MEASUREMENT INPUTS UNREAD: the registry on no-such-anchor.invalid", done.stderr)

    def _tip_answers(self, rc: int, out: str, err: str = "") -> list[Route]:
        """GREEN with the refs read answering otherwise."""
        return [(["repos/o/r/git/ref/heads/topic"], rc, out, err), *GREEN]

    def test_a_head_that_is_not_the_branchs_is_never_merged(self) -> None:
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(self._tip_answers(0, "pushedsha\n"))
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("headsha is NOT its branch's tip", done.stderr)
                self.assertIn("topic on o/r stands at pushedsha", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])

    def test_an_unread_tip_never_merges_and_a_deleted_branch_is_a_fact(self) -> None:
        for rc, err, want in ((1, "gh: 503 No server is currently available to service your request\n", 3),
                              (1, "gh: Not Found (HTTP 404)\n", 1)):
            with self.subTest(want=want):
                self.route(self._tip_answers(rc, "", err))
                done = self.run_cmd([PY, "-m", "ludics.prreview"], "merge", "o/r#7")
                self.assertEqual(done.returncode, want, done.stdout + done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])

    def test_a_tip_read_of_an_unknown_shape_is_not_agreement(self) -> None:
        self.route([([".head.repo.full_name"], 0, "open\theadsha\ttopic\tno-such-shape\n", ""), *GREEN])
        done = self.run_cmd([PY, "-m", "ludics.prreview"], "merge", "o/r#7")
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertIn("UNREAD", done.stderr)

    def test_a_branch_that_prefixes_another_is_read_exactly(self) -> None:
        self.route(GREEN)
        done = self.run_cmd([PY, "-m", "ludics.prreview"], "merge", "o/r#7")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        reads = [c for c in self.calls() if any("git/ref" in a for a in c)]
        self.assertTrue(reads)
        self.assertTrue(all("repos/o/r/git/ref/heads/topic" in c for c in reads), reads)
        self.assertFalse(any("matching-refs" in a for c in self.calls() for a in c))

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

    def test_merge_requests_plain_gh_output_even_when_color_is_forced(self) -> None:
        gh = Path(self.dir, "gh")
        plain = gh.rename(gh.with_name("gh-plain"))
        refusal = "X Pull request o/r#7 is not mergeable: the merge commit cannot be cleanly created.\n"
        coloured = "\x1b[31mX\x1b[0m" + refusal[1:]
        gh.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            'if sys.argv[1:3] == ["pr", "merge"] and not os.getenv("NO_COLOR"):\n'
            f"    sys.stderr.write({coloured!r})\n"
            "    sys.exit(1)\n"
            f"os.execv(sys.executable, [sys.executable, {str(plain)!r}, *sys.argv[1:]])\n",
            encoding="utf-8",
        )
        gh.chmod(0o755)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route([(MERGE, 1, "", refusal), ([".mergeable | tostring"], 0, "false\n", ""), *GREEN])
                done = self.run_cmd(entry, "merge", "o/r#7", CLICOLOR_FORCE="1", NO_COLOR="")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("really does not merge cleanly", done.stderr)

    def test_every_merge_call_is_sent_to_github_com_whatever_server_gh_defaults_to(self) -> None:
        """With no GH_HOST, a gh signed in to one other server would read and merge a same-named
        repository there (#2116). A GH_HOST naming another server is still refused, not overridden."""
        gh, hosts = Path(self.dir, "gh"), Path(self.dir, "hosts")
        plain = gh.rename(gh.with_name("gh-plain"))
        gh.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            f"with open({str(hosts)!r}, 'a', encoding='utf-8') as log:\n"
            "    log.write(os.environ.get('GH_HOST', 'gh default') + '\\n')\n"
            f"os.execv(sys.executable, [sys.executable, {str(plain)!r}, *sys.argv[1:]])\n",
            encoding="utf-8",
        )
        gh.chmod(0o755)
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

    def test_checks_ends_with_its_trailer_and_a_red_is_one(self) -> None:
        red = [(["check-runs"], 0, "ci\tfailure\thttps://u\t1\n", ""), *GREEN]
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(GREEN)
                done = self.run_cmd(entry, "checks", "o/r#7")
                self.assertEqual((done.returncode, done.stdout.splitlines()[-1]), (0, "checks: verdict=green branch=current"))
                self.route(red)
                done = self.run_cmd(entry, "checks", "o/r#7")
                self.assertEqual((done.returncode, done.stdout.splitlines()[-1]), (1, "checks: verdict=red branch=current"))
                self.assertIn("  RED      ci (failure)  https://u", done.stdout)

    def test_the_variable_list_is_the_callers_and_skips_the_file(self) -> None:
        red_claude = [(["check-runs"], 0, "claude\tfailure\tu\t1\nci\tsuccess\tu\t1\n", ""), *GREEN]
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(red_claude)
                done = self.run_cmd(entry, "checks", "o/r#7", SHIP_PR_ADVISORY_CHECKS="^macos$")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertFalse(any("ship-pr-advisory-checks" in " ".join(c) for c in self.calls()))

    def test_usage_errors(self) -> None:
        self.route(GREEN)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, "merge", "o/r#7", "--override", "yes")
                self.assertEqual(done.returncode, 2)
                self.assertIn("--override takes a REASON in words, not 'yes'", done.stderr)
                done = self.run_cmd(entry, "checks", "o/r#7", "--wait=soon")
                self.assertEqual(done.returncode, 2)
                done = self.run_cmd(entry, "merge", "7")
                self.assertEqual(done.returncode, 2, "a bare number with no repo is refused")
                self.assertEqual(self.calls(), [], "and nothing is read")
                # --rerun-failed-once (#1065): waited for, and never beside an override or an unread merge.
                for extra, says in (
                    ([], "needs a --wait of more than 0 seconds"),
                    (["--wait=0"], "needs a --wait of more than 0 seconds"),
                    (["--wait", "--override", "the red is the base's own"], "cannot be combined with --override"),
                    (["--wait", "--allow-no-verdict"], "cannot be combined with --allow-no-verdict"),
                ):
                    done = self.run_cmd(entry, "merge", "o/r#7", "--rerun-failed-once", *extra)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(self.calls(), [], "and nothing is read")

    def clones(self) -> tuple[str, str]:
        """A clone of o/r, and a stranger: a clone whose only remote names another repository."""
        remote = os.path.join(self.dir, "remotes", "o", "r.git")
        other = os.path.join(self.dir, "remotes", "o", "other.git")
        for bare in (remote, other):
            subprocess.run(["git", "init", "-q", "-b", "main", "--bare", bare], check=True)
        clone = os.path.join(self.dir, "clone")
        stranger = os.path.join(self.dir, "stranger")
        subprocess.run(["git", "clone", "-q", remote, clone], check=True, capture_output=True)
        subprocess.run(["git", "clone", "-q", other, stranger], check=True, capture_output=True)
        return clone, stranger

    def test_a_checkout_is_checked_before_anything_is_read(self) -> None:
        """``merge -C <dir>`` (ludics-lite#730): the merge build's clone, read first -- a directory
        inside a git checkout with a remote naming the PR's repository, or exit 2 with nothing read."""
        clone, stranger = self.clones()
        plain = os.path.join(self.dir, "plain")
        os.mkdir(plain)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                for where, says in (
                    (os.path.join(self.dir, "missing"), "is not a directory inside a git checkout"),
                    (plain, "is not a directory inside a git checkout"),
                    (stranger, "has no remote naming o/r"),
                ):
                    self.route(GREEN)
                    done = self.run_cmd(entry, "merge", "o/r#7", "-C", where, "--wait=60")
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(self.calls(), [], "nothing was read")
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7", "-C")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("-C needs a directory", done.stderr)
                done = self.run_cmd(entry, "merge", "o/r#7", "-C", os.path.join(clone, "."))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)
                # -C before the PR, as `git -C` takes it (wave-20261031 post-1-task-16): the same
                # reading, the stranger refused before anything is read and the clone merged.
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "-C", stranger, "o/r#7", "--wait=60")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("has no remote naming o/r", done.stderr)
                self.assertEqual(self.calls(), [], "nothing was read, -C first")
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "-C", os.path.join(clone, "."), "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)
                done = self.run_cmd(entry, "merge", "-C", clone)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("usage: merge <pr>", done.stdout + done.stderr)

    def test_every_pr_command_refuses_conflicting_repositories_before_gh(self) -> None:
        body = Path(self.dir, "body.md")
        body.write_text("Updated description.\n")
        for entry in self.entries():
            for args in (
                ("merge", "o/r#7"), ("watch", "o/r#7"), ("checks", "o/r#7"),
                ("rerun", "o/r#7"), ("rerun", "o/r#7", "jobs", "123"),
                ("poll", "o/r#7"), ("status", "o/r#7"), ("rounds", "o/r#7"),
                ("reply", "o/r#7", "123", "Done"), ("resolve", "o/r#7", "123"),
                ("comment", "o/r#7", "Done"), ("body", "o/r#7", str(body)),
                ("status-state", "o/r#7"),
            ):
                if args[0] == "status-state" and entry == [PR_REVIEW]:
                    continue  # Internal to the Python dispatcher.
                with self.subTest(entry=entry[0], args=args):
                    self.route([])
                    done = self.run_cmd(entry, "--repo", "x/y", *args, WATCH_TIMEOUT="1", WATCH_INTERVAL="1")
                    self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                    self.assertIn("PR o/r#7 and --repo x/y are two explicit targets that disagree", done.stderr)
                    self.assertEqual(self.calls(), [])

    def test_every_command_naming_a_repository_alone_refuses_a_conflicting_one_before_gh(self) -> None:
        """#1924: the entries that name a repository and no PR, so ``pr_arg`` never checks them
        (``base``'s is test_prreview_base.py's)."""
        for entry in self.entries():
            for args in (
                ("--repo", "x/y", "rerun", "tip", "o/r", "main"),
                ("--repo=x/y", "rerun", "tip", "o/r", "main", "101"),
                ("--repo", "x/y", "advisory-reds", "o/r", "main"),
                ("--repo=x/y", "advisory-reds", "o/r", "main", "--post"),
                ("--repo", "x/y", "advisory-reds", "o/r", "main", "--sightings-json"),
                ("--repo", "x/y", "retry", "run", "watch", "o/r#101"),
                ("--repo", "x/y", "retry", "--read", "run", "watch", "101", "-R", "o/r"),
                ("--repo", "x/y", "retry", "run", "watch", "o/r#101", "-R", "O/R"),
                ("--repo", "o/r", "retry", "run", "watch", "o/r#101", "-R", "x/y"),
                ("retry", "run", "watch", "o/r#101", "--repo", "x/y"),
                # A later flag never hides an earlier one.
                ("--repo", "o/r", "retry", "run", "watch", "101", "-R", "x/y", "--repo=o/r"),
                ("retry", "run", "watch", "o/r#101", "-R", "x/y", "-R", "o/r"),
                ("retry", "run", "watch", "101", "-R=x/y", "--repo", "o/r"),
            ):
                with self.subTest(entry=entry[0], args=args):
                    self.route([])
                    done = self.run_cmd(entry, *args)
                    self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                    self.assertIn("two explicit targets that disagree; name the repo once", done.stderr)
                    self.assertIn("o/r", done.stderr)
                    self.assertIn("x/y", done.stderr)
                    self.assertEqual(self.calls(), [])
            for flag in ("-R", "--repo"):
                with self.subTest(entry=entry[0], empty=flag):
                    self.route([])
                    done = self.run_cmd(entry, "--repo", "o/r", "retry", "run", "watch", "101", f"{flag}=")
                    self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                    self.assertIn(f"run watch: {flag} needs owner/name", done.stderr)
                    self.assertEqual(self.calls(), [])

    def test_rerun_tip_and_run_watch_accept_a_case_difference_and_override_the_default(self) -> None:
        sha = "0123456789abcdef0123456789abcdef01234567"
        routes: list[Route] = [
            (["repos/o/r/git/ref/heads/main"], 0, f"{sha}\n", ""),
            ([f"repos/o/r/actions/runs?head_sha={sha}"], 0,
             "2026-09-01T00:00:00Z\t101\tci\tpush\tcompleted\tcancelled\t1\n", ""),
            (["run", "rerun", "101", "--repo", "o/r"], 0, "", ""),
            (["run", "view", "101", "--repo", "o/r"], 0, "completed\tsuccess\n", ""),
        ]
        for entry in self.entries():
            for leading, default in (
                (("--repo", "O/R"), ""), (("--repo", "o/r"), "x/y"), ((), "x/y"), ((), ""),
            ):
                for args, says in (
                    (("rerun", "tip", "o/r", "main", "101"), f"rerun: head={sha} sent=1"),
                    (("retry", "run", "watch", "o/r#101"), "run 101 in o/r: success"),
                    (("retry", "run", "watch", "101", "-R", "o/r"), "run 101 in o/r: success"),
                    (("retry", "run", "watch", "o/r#101", "-R", "O/R"), "run 101 in o/r: success"),
                    (("retry", "run", "watch", "101", "-R", "O/R", "--repo=o/r"), "run 101 in o/r: success"),
                ):
                    with self.subTest(entry=entry[0], leading=leading, default=default, args=args):
                        self.route(routes)
                        done = self.run_cmd(entry, *leading, *args, REPO=default)
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        self.assertEqual(done.stdout.splitlines()[-1], says)
            for leading, default in ((("--repo", "o/r"), "x/y"), ((), "o/r")):
                with self.subTest(entry=entry[0], leading=leading, default=default, args="a bare run id"):
                    self.route(routes)
                    done = self.run_cmd(entry, *leading, "retry", "run", "watch", "101", REPO=default)
                    self.assertEqual((done.returncode, done.stdout), (0, "run 101 in o/r: success\n"), done.stderr)

    def test_merge_uses_the_qualified_repo_over_a_default_and_accepts_matching_flags(self) -> None:
        for entry in self.entries():
            for args in (("merge", "o/r#7"), ("--repo=O/R", "merge", "o/r#7"), ("--repo", "o/r", "merge", "7")):
                with self.subTest(entry=entry[0], args=args):
                    self.route(GREEN)
                    done = self.run_cmd(entry, *args, REPO="x/y")
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)

    def test_a_checkout_is_taken_in_every_position_on_the_line(self) -> None:
        """ludics#1759: six workers of one wave spelled the merge line four ways, and
        ``-C <dir> merge <pr> --wait`` (git's position, before the subcommand) printed the usage and
        exited 2. Every spelling reads the same clone: the stranger refused before anything is read,
        the clone merged. A second -C anywhere (merge's parser, which knows its option values), and
        -C before a subcommand that takes none, refuse (2)."""
        clone, stranger = self.clones()
        spellings = (
            ("-C", "{dir}", "merge", "o/r#7", "--wait=60"),  # before the subcommand
            ("--repo", "o/r", "-C", "{dir}", "merge", "o/r#7", "--wait=60"),  # after --repo
            ("-C", "{dir}", "--repo=o/r", "merge", "o/r#7", "--wait=60"),  # before --repo
            ("merge", "-C", "{dir}", "o/r#7", "--wait=60"),  # before the PR
            ("merge", "o/r#7", "-C", "{dir}", "--wait=60"),  # after the PR
            ("merge", "o/r#7", "--wait=60", "-C", "{dir}"),  # last
        )
        for entry in self.entries():
            for spelling in spellings:
                with self.subTest(entry=entry[0], line=" ".join(spelling)):
                    self.route(GREEN)
                    done = self.run_cmd(entry, *(stranger if w == "{dir}" else w for w in spelling))
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn("has no remote naming o/r", done.stderr)
                    self.assertEqual(self.calls(), [], "nothing was read")
                    self.route(GREEN)
                    done = self.run_cmd(entry, *(os.path.join(clone, ".") if w == "{dir}" else w for w in spelling))
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)
            for line, says in (
                (["-C", stranger, "merge", "o/r#7", "-C", clone], "merge: -C is given twice"),
                (["merge", "-C", stranger, "o/r#7", "--wait=60", "-C", clone], "merge: -C is given twice"),
                (["merge", "o/r#7", "-C", clone, "-C", clone], "merge: -C is given twice"),
                (["-C", clone, "-C", clone, "merge", "o/r#7"], "-C is given twice before the subcommand"),
                (["--repo", "o/r", "--repo", "o/r", "merge", "o/r#7"], "--repo is given twice before the subcommand"),
                (["-C", clone, "--repo=x/y", "merge", "o/r#7"], "two explicit targets that disagree"),
                (["-C", clone, "status", "o/r#7"], "status takes none"),
                (["-C"], "-C needs a directory"),
            ):
                with self.subTest(entry=entry[0], line=" ".join(line)):
                    self.route(GREEN)
                    done = self.run_cmd(entry, *line)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(self.calls(), [], "nothing was read")

    def test_an_empty_wait_is_no_wait(self) -> None:
        # The shell's `--wait=` set wait_for to '' and its arithmetic read that as 0.
        self.route(GREEN)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, "checks", "o/r#7", "--wait=")
                self.assertEqual((done.returncode, done.stdout.splitlines()[-1]), (0, "checks: verdict=green branch=current"))

    def test_an_override_is_announced_only_before_the_merge_call(self) -> None:
        # ludics-lite#684's negative control: "OVERRIDE: merging" printed at the verdict stood above
        # the refusals that followed it. Each refusal after the gate says nothing of merging over it.
        why = "base red, not this PR: ci, test t, red at basesha; owned by o/r#1"
        red_run = (["actions/runs?head_sha=headsha"], 0,
                   "2026-09-01T00:00:00Z\t100\t1\tpull_request\tci\tcompleted\tfailure\t1\n", "")
        # A close-out's reads of the merge queue: the base, and no queue on it.
        no_queue = [(["mergeQueue"], 0, "\n", ""), (["--jq .base.ref"], 0, "main\n", "")]
        beside_green = [(["check-runs"], 0, "ci\tfailure\tu\t1\nlint\tsuccess\tu\t1\n", ""), red_run, *no_queue, *GREEN]
        red_alone = [(["check-runs"], 0, "ci\tfailure\tu\t1\n", ""), red_run, *no_queue, *GREEN]
        threads_unread = [(["reviewThreads"], 1, "", "gh: Bad Gateway (HTTP 502)\n"), *beside_green]
        for entry in self.entries():
            with self.subTest(entry=entry[0], refusal="require-green"):
                self.route(red_alone)
                done = self.run_cmd(entry, "merge", "o/r#7", "--require-green", "--override", why)
                self.assertEqual(done.returncode, 4, done.stdout + done.stderr)
                self.assertIn("beside the red --override waived", done.stderr)
                self.assertNotIn("OVERRIDE: merging", done.stdout + done.stderr)
            with self.subTest(entry=entry[0], refusal="threads"):
                self.route(threads_unread)
                done = self.run_cmd(entry, "merge", "o/r#7", "--override", why)
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertIn("whether review threads are still open is UNKNOWN", done.stderr)
                self.assertNotIn("OVERRIDE: merging", done.stdout + done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], refusal="none"):
                self.route(beside_green)
                done = self.run_cmd(entry, "merge", "o/r#7", "--require-green", "--override", why)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                lines = done.stdout.splitlines()
                said = lines.index(f"OVERRIDE: merging o/r#7 over a RED build signal — {why}")
                self.assertLess(lines.index("base-drift file overlap o/r#7: none"), said, done.stdout)
                self.assertEqual(lines[said + 1:], ["o/r#7 merged=true state=closed"], "said once, then merged")
                self.assertEqual(done.stderr.count("OVERRIDE: merging o/r#7 over "), 1, done.stderr)

    def test_a_wait_refuses_a_conflict_before_reading_the_build(self) -> None:
        # ludics-lite#729: a conflicting PR is refused at the start of `merge --wait`, exit 1, with
        # the rebase hint; a clean one is read once and merges; a merge with no wait reads nothing.
        conflict = [(["\\(.mergeable)"], 0, "false\tdirty\tmain\n", ""), *GREEN]
        for entry in self.entries():
            with self.subTest(entry=entry[0], pr="conflicting"):
                self.route(conflict)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("REFUSING to merge o/r#7 before the wait: it CONFLICTS with its base", done.stderr)
                self.assertIn("Merge or rebase origin/main in", done.stderr)
                self.assertFalse(any("check-runs" in " ".join(c) for c in self.calls()), "the gate read nothing")
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], pr="no wait"):
                self.route(conflict)
                self.run_cmd(entry, "merge", "o/r#7")
                self.assertFalse(any("\\(.mergeable)" in " ".join(c) for c in self.calls()))
            with self.subTest(entry=entry[0], pr="clean"):
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(sum("\\(.mergeable)" in " ".join(c) for c in self.calls()), 1)

    def test_a_wait_from_no_clone_refuses_before_the_wait_when_the_repository_builds(self) -> None:
        """#944: ``merge --wait`` without ``-C``, run where no checkout has a remote naming o/r, while
        o/r's default branch has a merge-build config: exit 2 before the gate reads anything, naming
        ``-C``. No config (a 404) waits and merges as before; a clone of o/r as the working directory
        reads no config before the gate; no --wait reads nothing early. After the gate the build
        step reads the config on every merge (its trigger may be ``always``), so an unread one is
        then exit 3, and a config whose trigger does not hold builds nothing and needs no clone."""
        # The preflight does not read the body's grammar: this one has a line the build step refuses.
        config = [(["ship-pr-merge-build"], 0, "command sh ./build.sh\ninputs *.ml\n", ""), *GREEN]
        valid = [(["ship-pr-merge-build"], 0, "command sh ./build.sh\ninput *.ml\n", ""), *GREEN]
        unread = [(["ship-pr-merge-build"], 1, "", "gh: Service Unavailable (HTTP 503)\n"), *GREEN]
        remote = os.path.join(self.dir, "remotes", "o", "r.git")
        subprocess.run(["git", "init", "-q", "-b", "main", "--bare", remote], check=True)
        clone = os.path.join(self.dir, "clone")
        subprocess.run(["git", "clone", "-q", remote, clone], check=True, capture_output=True)

        def gated(calls: list[list[str]]) -> bool:
            return any("check-runs" in " ".join(c) for c in calls)

        def config_reads(calls: list[list[str]]) -> list[int]:
            return [i for i, c in enumerate(calls) if "ship-pr-merge-build" in " ".join(c)]

        def gate_read(calls: list[list[str]]) -> int:
            return next(i for i, c in enumerate(calls) if "check-runs" in " ".join(c))

        for entry in self.entries():
            with self.subTest(entry=entry[0], config="present"):
                self.route(config)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("REFUSING to merge o/r#7 before the wait: o/r's .github/ship-pr-merge-build", done.stderr)
                self.assertIn("does not run inside a git checkout", done.stderr)
                self.assertIn("name one with -C <clone>", done.stderr)
                self.assertFalse(gated(self.calls()), "the gate read nothing")
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], config="present, from a clone"):
                self.route(valid)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30", cwd=clone)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                reads = config_reads(self.calls())
                self.assertEqual(len(reads), 1, "the build step's read alone")
                self.assertGreater(reads[0], gate_read(self.calls()), "after the gate, never before the wait")
                self.assertIn("changed no path since their merge base, so no build is possible", done.stdout)
            if entry != self.entries()[0]:
                continue  # The rest is the Python's alone; the forward is pinned by the two above.
            with self.subTest(entry=entry[0], config="absent"):
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(len(config_reads(self.calls())), 2, "before the wait, and at the build step")
            with self.subTest(entry=entry[0], config="unread"):
                self.route(unread)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertIn("could not be read before the wait", done.stderr)
                self.assertIn("Whether the merge needs a build is UNKNOWN", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], config="present, no wait"):
                self.route(valid)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                reads = config_reads(self.calls())
                self.assertEqual(len(reads), 1, "the build step's read alone")
                self.assertGreater(reads[0], gate_read(self.calls()), "nothing is read early")
            with self.subTest(entry=entry[0], config="unparseable, no wait"):
                self.route(config)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("is not a merge-build config", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])


H = "1f230a8f" + "5" * 32  # a hex head: a checkpoint heading names its sha8


def posted(kind: str, head: str, verdict: str, label: str = "Claude Opus 5.5 review checkpoint", acceptance: str = "") -> dict[str, str]:
    """A checkpoint post as ``wave review`` writes it (checkpoint.py's THE POSTED FORM)."""
    return {"html_url": f"https://github.com/o/r/pull/7#{kind}-{head[:8]}",
            "body": f"{heading(kind, head, acceptance)}\n\nA finding.\n\n{verdict}\n\n(Posted by the wave coordinator, {label})"}


BLOCKING = "VERDICT: blocking (1 blocking, 0 suggestions)"


class Checkpoint(unittest.TestCase):
    """checkpoint.py's boundary and hold, on posts alone (ludics#1242)."""

    def posts(self, *comments: dict[str, str]) -> list[Post]:
        return [p for c in comments if (p := post_of(c["html_url"], c["body"])) is not None]

    def test_the_posted_form_reads_and_nothing_else_is_a_post(self) -> None:
        post = post_of("u", posted("at-open", H, BLOCKING)["body"])
        assert post is not None
        self.assertEqual((post.kind, post.head, post.verdict.blocking), ("at-open", H[:8], 1))
        self.assertIsNone(post_of("u", "### Review checkpoint (at-open): head 1f230a8f\n\n" + BLOCKING
                                  + "\n\n(Posted by the wave coordinator, Claude Opus 5.5)"), "another coordinator post")
        self.assertIsNone(post_of("u", heading("at-open", H) + "\n\n" + BLOCKING), "no footer")
        self.assertIsNone(post_of("u", ""), "an empty body")
        odd = post_of("u", posted("at open", H, "VERDICT: clean")["body"])
        assert odd is not None
        self.assertEqual((odd.kind, odd.at_open, odd.blocks), ("", True, True), "an unreadable heading is a blocking at-open")
        self.assertTrue(self.posts(posted("at-open", H, "VERDICT: fine"))[0].verdict.blocks, "an unreadable verdict blocks")
        self.assertEqual(parse_verdict("x\nVERDICT: clean\n").word, "clean", "wavereview's grammar, shared")
        singular = parse_verdict("x\nVERDICT: blocking (7 blocking, 1 suggestion)\n")
        self.assertEqual((singular.word, singular.blocking, singular.suggestions, singular.blocks), ("blocking", 7, 1, True),
                         "#1448: PR #1425's at-open line, singular '1 suggestion', reads and blocks")

    def test_wave_review_writes_the_heading_and_counts_are_bounded(self) -> None:
        mine = heading("confirm", H)
        self.assertEqual(headed("confirm", H, f"\n{mine}\n\nOK.\n\nVERDICT: clean\n"), f"{mine}\n\nOK.\n\nVERDICT: clean\n")
        wrong = headed("confirm", H, "### Review checkpoint (at-open): head aaaaaaaa\n\nVERDICT: clean\n")
        post = post_of("u", wrong + "\n(Posted by the wave coordinator, Claude Opus 5.5 review checkpoint)")
        assert post is not None
        self.assertEqual((post.kind, post.head), ("confirm", H[:8]), "the reviewed kind and head, not the reviewer's typing")
        self.assertEqual(parse_verdict("VERDICT: blocking (999999999 blocking, 0 suggestions)").blocking, 999999999)
        for count in ("1" * 10, "1" * 5000):
            with self.subTest(digits=len(count)):
                self.assertEqual(parse_verdict(f"VERDICT: blocking ({count} blocking, 0 suggestions)").word, "unreadable")

    def test_the_hold(self) -> None:
        at_open, older = posted("at-open", "aaaaaaaa", BLOCKING), "0123abcd" + "0" * 32
        cases: list[tuple[str, list[dict[str, str]], bool]] = [
            ("no post", [], False),
            ("a non-blocking at-open", [posted("at-open", "aaaaaaaa", "VERDICT: suggestions (0 blocking, 1 suggestions)")], False),
            ("blocking, no confirm", [at_open], True),
            ("a clearing confirm for this head", [at_open, posted("confirm", H, "VERDICT: clean")], False),
            ("a clearing confirm for an older head", [at_open, posted("confirm", older, "VERDICT: clean")], True),
            ("a blocking confirm for this head", [at_open, posted("confirm", H, BLOCKING)], True),
            ("a clearing confirm, then a blocking one", [at_open, posted("confirm", H, "VERDICT: clean"),
                                                         posted("confirm", H, BLOCKING)], True),
            ("a blocking confirm, then a clearing one", [at_open, posted("confirm", H, BLOCKING),
                                                         posted("confirm", H, "VERDICT: clean")], False),
            ("an ordinary clearing confirm survives a later confirm for another head",
             [at_open, posted("confirm", H, "VERDICT: clean"), posted("confirm", older, BLOCKING)], False),
            ("a clean at-open, then a blocking confirm at an older head (#1966)",
             [posted("at-open", older, "VERDICT: clean"), posted("confirm", older, BLOCKING)], True),
            ("a clean at-open, a blocking confirm, then a clearing one for this head",
             [posted("at-open", older, "VERDICT: clean"), posted("confirm", older, BLOCKING), posted("confirm", H, "VERDICT: clean")], False),
            ("a confirm before the newest at-open", [posted("confirm", H, "VERDICT: clean"), at_open], True),
            ("a newer non-blocking at-open", [at_open, posted("at-open", H, "VERDICT: clean")], False),
        ]
        for name, comments, holds in cases:
            with self.subTest(name):
                self.assertEqual(hold_of(self.posts(*comments), H) is not None, holds)

    def test_measurement_posted_form_grammar_and_mismatches(self) -> None:
        mpost = post_of("u", posted("at-open", H, "VERDICT: clean", acceptance="measurement")["body"])
        assert mpost is not None
        self.assertEqual((mpost.kind, mpost.head, mpost.acceptance, mpost.measurement, mpost.blocks),
                         ("at-open", H, "measurement", True, False))
        # Ordinary label ending in "measurement" (e.g. "GPU measurement") must NOT collide with measurement checkpoints.
        gpu_label = post_of("u", posted("at-open", H, "VERDICT: clean", label="GPU measurement review checkpoint")["body"])
        assert gpu_label is not None
        self.assertEqual((gpu_label.kind, gpu_label.head, gpu_label.acceptance, gpu_label.measurement, gpu_label.blocks),
                         ("at-open", H[:8], "", False, False))
        self.assertIsNone(hold_of([gpu_label], "deadbeef" + "0" * 32), "ordinary label ending in measurement stays ordinary")
        # Measurement requires full 40-hex SHA; an 8-hex head or malformed measurement heading fails closed
        # as unreadable blocking measurement at-open.
        footer = "(Posted by the wave coordinator, Claude Opus 5.5 review checkpoint)"
        short = post_of("u", f"### Review checkpoint (at-open, measurement): head {H[:8]}\n\nVERDICT: clean\n\n{footer}")
        bad_kind = post_of("u", f"### Review checkpoint (bad, measurement): head {H}\n\nVERDICT: clean\n\n{footer}")
        for post in (short, bad_kind):
            assert post is not None
            self.assertEqual((post.kind, post.at_open, post.blocks, post.measurement), ("", True, True, True))
        # Measurement posts keep the existing #1242 footer so un-upgraded merge readers fail closed on them.
        self.assertTrue(posted("at-open", H, "VERDICT: clean", acceptance="measurement")["body"].endswith(" review checkpoint)"))
        # headed() enforces the canonical 40-hex measurement heading.
        fixed = headed("confirm", H, f"### Review checkpoint (at-open): head {H[:8]}\n\nVERDICT: clean\n", "measurement")
        parsed = post_of("u", fixed + f"\n{footer}")
        assert parsed is not None
        self.assertEqual((parsed.kind, parsed.head, parsed.measurement), ("confirm", H, True))

    def test_measurement_head_bound_hold(self) -> None:
        older = "0123abcd" + "0" * 32
        same_prefix = H[:8] + "9" * 32
        other = "deadbeef" + "1" * 32
        m_clean_h = posted("at-open", H, "VERDICT: clean", acceptance="measurement")
        m_clean_old = posted("at-open", older, "VERDICT: suggestions (0 blocking, 1 suggestions)", acceptance="measurement")
        m_clean_prefix = posted("at-open", same_prefix, "VERDICT: clean", acceptance="measurement")
        m_block_h = posted("at-open", H, BLOCKING, acceptance="measurement")
        m_conf_h = posted("confirm", H, "VERDICT: clean", acceptance="measurement")
        m_conf_old = posted("confirm", older, "VERDICT: clean", acceptance="measurement")
        m_conf_prefix = posted("confirm", same_prefix, "VERDICT: clean", acceptance="measurement")
        m_conf_block = posted("confirm", H, BLOCKING, acceptance="measurement")
        plain_conf_h = posted("confirm", H, "VERDICT: clean")
        plain_open_h = posted("at-open", H, "VERDICT: clean")
        cases: list[tuple[str, list[dict[str, str]], bool, bool]] = [
            ("clean measurement at-open on exact head clears", [m_clean_h], False, False),
            ("clean measurement at-open on older head holds", [m_clean_old], False, True),
            ("clean measurement at-open sharing sha8 prefix holds", [m_clean_prefix], False, True),
            ("blocking measurement at-open holds", [m_block_h], False, True),
            ("measurement confirm clears after clean at-open on older head", [m_clean_old, m_conf_h], False, False),
            ("head moved past clearing measurement confirm holds", [m_clean_old, m_conf_old], False, True),
            ("measurement confirm sharing sha8 prefix holds", [m_block_h, m_conf_prefix], False, True),
            ("ordinary confirm cannot clear measurement PR", [m_clean_old, plain_conf_h], False, True),
            ("later blocking confirm withdraws clean at-open clearance", [m_clean_h, m_conf_block], False, True),
            ("later blocking confirm withdraws confirm clearance", [m_block_h, m_conf_h, m_conf_block], False, True),
            ("subsequent clean measurement confirm re-clears", [m_block_h, m_conf_block, m_conf_h], False, False),
            ("confirm before newest measurement at-open does not count", [m_conf_h, m_clean_old], False, True),
            ("head moved past earlier confirm to another head", [m_block_h, posted("confirm", other, "VERDICT: clean", acceptance="measurement")], False, True),
            ("require_measurement holds with zero posts", [], True, True),
            ("require_measurement holds with ordinary clean at-open", [plain_open_h], True, True),
            ("require_measurement clears with exact measurement at-open", [m_clean_h], True, False),
            ("require_measurement holds with stale measurement at-open", [m_clean_old], True, True),
        ]
        for name, comments, req_m, holds in cases:
            with self.subTest(name):
                self.assertEqual(hold_of(self.posts(*comments), H, require_measurement=req_m) is not None, holds)
        self.assertEqual(comment_id("https://github.com/o/r/pull/7#issuecomment-100"), 100)
        self.assertEqual(comment_id("https://api.github.com/repos/o/r/issues/comments/101"), 101)
        self.assertIsNone(comment_id("https://github.com/o/r/pull/7"))
        self.assertIsNone(comment_id("https://api.github.com/repos/o/r/issues/comments/0"))
        self.assertIsNone(comment_id(""))


if __name__ == "__main__":
    unittest.main()

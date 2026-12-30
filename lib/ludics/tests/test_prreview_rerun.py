"""Units of ``pr-review.sh rerun`` (ludics#1111, prreview/rerun.py): the listing, the boundary of
what it re-runs, and how each failure of its three calls exits, through an in-process gh.

test-pr-review-budget.sh runs it under the polling budget's hold; these pin the rules a regression
would bend first.
"""

import contextlib
import io
import os
import shlex
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import dataclass, field
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, proc
from ludics.prreview import base, rerun, runners
from ludics.prreview.budget import Budget, endpoint
from ludics.prreview.clock import FuncClock
from ludics.prreview.core import Config, GhSession
from ludics.prreview.gate import Gate, load_gate_config
from ludics.tests.test_prreview_runners import QUEUED, job_row

HEAD = "0123456789abcdef0123456789abcdef01234567"


def row(rid: str, status: str = "completed", conclusion: str = "failure", attempt: str = "1",
        created: str = "2026-11-11T20:00:00Z", name: str = "ci", event: str = "pull_request") -> str:
    return f"{created}\t{rid}\t{name}\t{event}\t{status}\t{conclusion}\t{attempt}"


@dataclass
class Gh:
    """An in-process gh: the head read, the run list, and the re-run write, each answered as set."""

    log: str = "first\nlast\n"
    old_gh: bool = False
    jobs: str = '{"id":201,"name":"build","status":"completed","conclusion":"failure"}\n{"id":202,"name":"docs","status":"completed","conclusion":"success"}'
    runs: str = ""
    head: proc.Completed = field(default_factory=lambda: proc.Completed(0, HEAD + "\n", ""))
    tip: proc.Completed = field(default_factory=lambda: proc.Completed(0, HEAD + "\n", ""))
    listed: proc.Completed | None = None
    # For cancel_merged: the PR read (head, head branch, its base repository's default branch),
    # each run's re-read by id, and a run's jobs by id.
    owner: proc.Completed = field(default_factory=lambda: proc.Completed(0, f"{HEAD}\tclaude/topic\tmain\n", ""))
    now: dict[str, proc.Completed] = field(default_factory=lambda: dict[str, proc.Completed]())
    jobs_by_run: dict[str, proc.Completed] = field(default_factory=lambda: dict[str, proc.Completed]())
    writes: dict[str, proc.Completed] = field(default_factory=lambda: dict[str, proc.Completed]())
    calls: list[list[str]] = field(default_factory=lambda: list[list[str]]())

    def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
        self.calls.append(list(args))
        if args[:2] in (["run", "rerun"], ["run", "cancel"]):
            return self.writes.get(args[3] if args[2] == "--job" else args[2], proc.Completed(0, "", ""))
        joined = " ".join(args)
        if "actions/jobs/201/logs" in joined or "actions/jobs/98765432100/logs" in joined:
            # A gh before 2.101 knows no flag; gh 2.101 withholds escapes unless it is passed.
            if self.old_gh and "--allow-escape-sequences" in args:
                return proc.Completed(1, "", "unknown flag: --allow-escape-sequences\n")
            if self.old_gh:
                return proc.Completed(0, self.log, "")
            if "\x1b" in self.log and "--allow-escape-sequences" not in args:
                return proc.Completed(1, "", "the response contains terminal escape sequences;"
                                      " pass --allow-escape-sequences to output it anyway\n")
            return proc.Completed(0, self.log, "")
        if "actions/runs/101/jobs?filter=latest" in joined:
            return proc.Completed(0, self.jobs, "")
        if args[-1] == runners.JOBS_JQ:
            rid = args[2].split("/")[-2]
            return self.jobs_by_run.get(rid, proc.Completed(0, QUEUED, ""))
        if f"actions/runs?head_sha={HEAD}" in joined:
            return self.listed or proc.Completed(0, self.runs + "\n" if self.runs else "", "")
        if "actions/runs?head_sha=" in joined:
            return proc.Completed(0, "", "")  # another commit's runs: none of the ones set
        if "/git/ref/heads/" in joined:
            return self.tip
        if "pulls/7" in joined and "default_branch" in joined:
            return self.owner
        if len(args) > 1 and args[1].startswith("repos/o/r/actions/runs/") and args[1].rsplit("/", 1)[1].isdigit():
            rid = args[1].rsplit("/", 1)[1]
            return self.now.get(rid, proc.Completed(0, f"in_progress\t1\tpull_request\t{HEAD}\tclaude/topic\n", ""))
        for rid, answer in self.jobs_by_run.items():
            if f"actions/runs/{rid}/jobs?" in joined:
                return answer
        if "pulls/7" in joined and ".head.sha" in joined:
            return self.head
        raise AssertionError(f"no answer for gh {joined}")

    def sent(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] in (["run", "rerun"], ["run", "cancel"])]


class BranchRun(Gh):
    """One run's reads by its id, in order, the last one repeated; no other call has an answer."""

    def __init__(self, answers: Sequence[proc.Completed]) -> None:
        super().__init__()
        self.answers = list(answers)

    def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
        self.calls.append(list(args))
        if args[:2] != ["api", "repos/o/r/actions/runs/101"]:
            raise AssertionError(f"no answer for gh {' '.join(args)}")
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def branch_run(status: str, conclusion: str = "pending", *, attempt: str = "1", event: str = "workflow_dispatch",
               sha: str = HEAD, own: str = "o/r", source: str = "o/r", ref: str = "main") -> proc.Completed:
    """One answer to ``BRANCH_RUN_JQ``'s read of run 101 of o/r."""
    return proc.Completed(0, "\t".join(("101", status, conclusion, attempt, event, sha, own, source, ref, "9",
                                        "macos suites")) + "\n", "")


def waited_45_s(answers: Sequence[proc.Completed]) -> tuple[int, str, str, list[float]]:
    """``rerun tip o/r main wait 101 45`` over ``answers`` on a clock of its own, and its sleeps."""
    sleeps: list[float] = []
    clock = FuncClock(time=lambda: 1_800_000_000 + sum(sleeps), sleep=sleeps.append)
    with (mock.patch.object(rerun, "clock_from_env", return_value=clock),
          mock.patch.dict(os.environ, {"SHIP_PR_CHECKS_INTERVAL": "10"})):
        return *rerun_with(BranchRun(answers), "tip", "o/r", "main", "wait", "101", "45",
                           budget=Budget("", clock)), sleeps


def rerun_with(gh: Gh, *args: str, budget: Budget | None = None) -> tuple[int, str, str]:
    """One call under a state directory of its own (``job-log`` saves its log there)."""
    with tempfile.TemporaryDirectory() as state:
        return rerun_in(state, gh, *args, budget=budget)


def rerun_in(state: str, gh: Gh, *args: str, budget: Budget | None = None) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if k != "LUDICS_PR_BUDGET_DIR"}
    env["SHIP_PR_STATE_DIR"] = state
    with mock.patch.dict(os.environ, env, clear=True):
        return _rerun(gh, *args, budget=budget)


def _rerun(gh: Gh, *args: str, budget: Budget | None = None, attempts: int = 1) -> tuple[int, str, str]:
    config = Config(repo="o/r", reviewer="r", round_threshold=None, round_gap=0, api_attempts=attempts, api_backoff=0)
    session = GhSession(config, run=gh, sleep=lambda _s: None, budget=budget)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = rerun.run(session, list(args))
        except cli.Exit as exc:
            rc = exc.rc
            err.write(exc.message + "\n")
    return rc, out.getvalue(), err.getvalue()


def cancel_merged_with(gh: Gh, released: Sequence[tuple[str, str]], held: dict[str, str] | None = None, *,
                       attempts: int = 1, gate: bool = False) -> tuple[int, str, str, list[str]]:
    """``cancel_merged`` for o/r#7 merged at ``HEAD`` with the gate's ``released`` (run id, attempt)
    pairs, the gate now holding the runs ``held`` names (with why) and releasing every other -- or,
    with ``gate``, the real ``Gate.run_inflight_hold`` reading the jobs; the cancels sent, its stdout
    and stderr, and the runs asked."""
    config = Config(repo="o/r", reviewer="r", round_threshold=None, round_gap=0, api_attempts=attempts, api_backoff=0)
    session = GhSession(config, run=gh, sleep=lambda _s: None)
    asked: list[str] = []
    real = Gate(session, "o/r", load_gate_config({}))

    def hold(rid: str) -> str | None:
        asked.append(rid)
        return real.run_inflight_hold(rid) if gate else (held or {}).get(rid)

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        sent = rerun.cancel_merged(session, "o/r", "7", HEAD, released, hold)
    return sent, out.getvalue(), err.getvalue(), asked

class Rerun(unittest.TestCase):
    def test_recovery_readers(self) -> None:
        for verb, extra, wanted in (("jobs", [], "job 202 docs"),
                                    ("failed-jobs", [], "job 201 build"),
                                    ("job-log", ["201", "1"], "last\n")):
            gh = Gh(runs=row("101"))
            rc, out, err = rerun_with(gh, "7", verb, "101", *extra)
            self.assertEqual(rc, 0, err)
            self.assertIn(wanted, out)
            if verb == "failed-jobs":
                self.assertNotIn("202", out)
            self.assertEqual(gh.sent(), [])

    def test_job_ids_are_not_limited_to_signed_32_bit(self) -> None:
        gh = Gh(runs=row("101"), jobs='{"id":98765432100,"name":"build","status":"completed","conclusion":"failure"}')
        rc, out, err = rerun_with(gh, "7", "job-log", "101", "98765432100", "1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "last\n")

    # ludics#1386: a coloured Actions log. Every shape the JOB-LOG SANITIZER BOUNDARY names, one
    # line each, then a line of what it keeps (TAB, a bidi override, non-ASCII text).
    ESCAPED = ("2026-11-27T10:00:00Z \x1b[1;31mFAIL\x1b[0m test_x\r\n"
               "\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\ \x1b]0;title\x07done\x1b]0;t\x9c \x9d0;t\x9c.\n"
               "bare\x1bé \x1bc reset \x1b(B charset \x1b7saved end\x1b\n"
               "c1 \x9b31m\x9b1;2H and \udc9b31m undecodable \x00nul \x7fdel\n"
               "open \x1b]0;never terminated\n"
               "kept\t\u202eé\n")
    SANITIZED = ["2026-11-27T10:00:00Z FAIL test_x",
                 "link done .",
                 "bareé  reset  charset saved end",
                 "c1  and \ufffd31m undecodable nul del",
                 "open ",
                 "kept\t\u202eé"]

    def test_job_log_reads_an_escaped_log_and_prints_a_sanitized_tail(self) -> None:
        gh = Gh(runs=row("101"), log=self.ESCAPED)
        with tempfile.TemporaryDirectory() as state:
            rc, out, err = rerun_in(state, gh, "7", "job-log", "101", "201", "6")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.splitlines(), self.SANITIZED)
            self.assertEqual([c for c in out if c not in "\t\n" and (c < " " or "\x7f" <= c <= "\x9f")], [],
                             "no control character reaches stdout")
            self.assertNotIn("\udc9b", out)
            [read] = [c for c in gh.calls if "actions/jobs/201/logs" in " ".join(c)]
            self.assertEqual(read, ["api", "repos/o/r/actions/jobs/201/logs", "--allow-escape-sequences"])
            saved = os.path.join(state, "job-logs", "o--r--201.log")
            self.assertIn(f"rerun job-log: the log as read (terminal escapes kept) is saved at {shlex.quote(saved)};", err)
            with open(saved, "rb") as raw:
                self.assertEqual(raw.read(), self.ESCAPED.replace("\x00", "").encode("utf-8", "surrogateescape"),
                                 "the read's text, escapes kept ($(gh ...) drops NUL)")
            self.assertEqual(os.listdir(os.path.dirname(saved)), ["o--r--201.log"], "no temp file left")

    def test_job_log_tail_counts_sanitized_lines(self) -> None:
        rc, out, err = rerun_with(Gh(runs=row("101"), log=self.ESCAPED), "7", "job-log", "101", "201", "2")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), self.SANITIZED[-2:])

    def test_an_empty_log_saves_an_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            rc, out, err = rerun_in(state, Gh(runs=row("101"), log=""), "7", "job-log", "101", "201")
            self.assertEqual((rc, out), (0, "\n"), err)
            self.assertEqual(os.path.getsize(os.path.join(state, "job-logs", "o--r--201.log")), 0)

    def test_a_gh_without_the_flag_gets_the_plain_read(self) -> None:
        gh = Gh(runs=row("101"), log=self.ESCAPED, old_gh=True)
        rc, out, err = rerun_with(gh, "7", "job-log", "101", "201", "6")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), self.SANITIZED)
        self.assertEqual([c for c in gh.calls if "actions/jobs/201/logs" in " ".join(c)],
                         [["api", "repos/o/r/actions/jobs/201/logs", "--allow-escape-sequences"],
                          ["api", "repos/o/r/actions/jobs/201/logs"]])

    def test_an_unsaved_raw_log_still_prints_the_tail(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            state = os.path.join(root, "state")
            with open(state, "w"):
                pass
            rc, out, err = rerun_in(state, Gh(runs=row("101"), log=self.ESCAPED), "7", "job-log", "101", "201", "1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "kept\t\u202eé\n")
        self.assertIn("rerun job-log: the log as read was not saved to ", err)

    def test_recovery_refuses_wrong_run_or_nonfailed_job(self) -> None:
        for args in (("jobs", "999"), ("job-log", "101", "202")):
            gh = Gh(runs=row("101"))
            rc, _, _ = rerun_with(gh, "7", *args)
            self.assertEqual(rc, 1)
            self.assertFalse(any("/logs" in " ".join(c) for c in gh.calls))

    def test_recovery_zero_run_ids_are_usage_errors(self) -> None:
        for rid in ("0", "00", "000"):
            gh = Gh(runs=row("101"))
            rc, _, _ = rerun_with(gh, "7", "jobs", rid)
            self.assertEqual(rc, 2)
            self.assertEqual(gh.calls, [])

    def test_wait_completion_is_not_a_green_verdict(self) -> None:
        for conclusion in ("failure", "success", "cancelled"):
            rc, out, err = rerun_with(Gh(runs=row("101", conclusion=conclusion)), "7", "wait", "101", "1")
            self.assertEqual(rc, 0, err)
            self.assertIn("completed/" + conclusion, out)

    def test_wait_reports_its_backoff_without_changing_the_status_output(self) -> None:
        elapsed = 0.0
        sleeps: list[float] = []

        def sleep(seconds: float) -> None:
            nonlocal elapsed
            sleeps.append(seconds)
            elapsed += seconds

        clock = FuncClock(time=lambda: 1_800_000_000 + elapsed, sleep=sleep)
        gh = Gh(runs=row("101", "in_progress", "pending"))
        with (mock.patch.object(rerun, "clock_from_env", return_value=clock),
              mock.patch.dict(os.environ, {"SHIP_PR_CHECKS_INTERVAL": "10"})):
            rc, out, err = rerun_with(gh, "7", "wait", "101", "25", budget=Budget("", clock))
        self.assertEqual((rc, sleeps), (4, [10, 15]))
        self.assertEqual(out.splitlines(), ["rerun wait: run 101 in_progress"] * 3)
        self.assertIn("rerun wait for run 101 on 'o/r#7': next poll at 08:00:25Z "
                      "(polling backoff while the run is unfinished)", err)

    def test_no_run_id_lists_the_heads_runs_and_writes_nothing(self) -> None:
        gh = Gh(runs="\n".join([
            row("101"),
            row("102", "in_progress", "pending", created="2026-11-11T20:05:00Z", name="docs"),
            row("103", conclusion="success", attempt="2", created="2026-11-11T20:10:00Z"),
        ]))
        rc, out, _ = rerun_with(gh, "7")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines(), [
            "rerun o/r#7 @01234567: 3 workflow run(s) on the head; none re-run (name run ids to re-run)",
            "  run 103  ci  (pull_request)  completed/success  attempt 2  not re-run",
            "  run 102  docs  (pull_request)  in_progress  attempt 1  not re-run",
            "  run 101  ci  (pull_request)  completed/failure  attempt 1  re-runnable",
            "A pull_request rerun keeps the original merge commit. If the base caused the failure, once"
            " it is fixed, close and reopen the PR and wait for a new run of that workflow on this head,"
            " or push a new head.",
            f"rerun: head={HEAD} sent=0",
        ], "newest first, the trailer last")
        self.assertEqual(gh.sent(), [])

    def test_a_named_failed_run_of_the_head_is_rerun_with_merges_own_call(self) -> None:
        for conclusion in ("failure", "timed_out", "startup_failure", "cancelled"):
            gh = Gh(runs=row("101", conclusion=conclusion))
            rc, out, err = rerun_with(gh, "o/r#7", "101")
            with self.subTest(conclusion=conclusion):
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(gh.sent(), [["run", "rerun", "101", "--failed", "--repo", "o/r"]])
                self.assertIn(f"run 101 (ci, {conclusion}, attempt 1): its failed jobs re-run —"
                              " gh run rerun 101 --failed --repo o/r", out)
                self.assertEqual(out.splitlines()[-1], f"rerun: head={HEAD} sent=1")

    # #1527: the list can serve the old attempt after a re-run, so the follow-up names the new one,
    # as the tip form does (its own line is pinned unchanged in test_tip_reruns_a_run_of_the_branch_tip).
    def test_the_follow_up_names_the_new_attempt_to_wait_for(self) -> None:
        for runs, ids, attempts in (
            (row("101"), ["101"], "run 101 at attempt 2"),
            (row("101", attempt="3"), ["101", "--all"], "run 101 at attempt 4"),
            (row("101", attempt="-"), ["101"], "run 101 at a new attempt"),
            (row("102", conclusion="cancelled", attempt="2") + "\n" + row("101"), ["101", "102"],
             "run 101 at attempt 2, run 102 at attempt 3"),
        ):
            gh = Gh(runs=runs)
            rc, out, err = rerun_with(gh, "o/r#7", *ids)
            with self.subTest(runs=runs, ids=ids):
                self.assertEqual(rc, 0, out + err)
                self.assertIn("rerun keeps the original merge commit", out)
                self.assertIn("close and reopen the PR", out)
                self.assertEqual(out.splitlines()[-2],
                                 f"rerun o/r#7: once `pr-review.sh rerun o/r#7` lists {attempts}"
                                 " (or the head has moved), await the verdict with: pr-review.sh checks o/r#7 --wait")
                self.assertNotIn("rerun o/r#7: await the verdict with:", out, "no bare wait right after the re-run")

    def test_what_is_not_rerun_refuses_and_sends_nothing(self) -> None:
        # The boundary: a run that is not the head's, one in flight, a green one, and the stopped
        # states an approval answers. One refused id among good ones sends none of them.
        cases = (
            (row("101"), ["999"], "run 999 is not a workflow run of o/r#7's head 01234567"),
            (row("101", "in_progress", "pending"), ["101"], "it is in_progress, and GitHub re-runs the failed jobs of a finished run only"),
            (row("101", "queued", "pending"), ["101"], "it is queued, and GitHub re-runs"),
            (row("101", conclusion="success"), ["101"], "it concluded success, so no job of it failed"),
            (row("101", conclusion="skipped"), ["101"], "it concluded skipped, so no job of it failed"),
            (row("101", conclusion="action_required"), ["101"], "it concluded action_required, which a re-run of failed jobs does not answer"),
            (row("101", conclusion="stale"), ["101"], "it concluded stale, which a re-run"),
            (row("101") + "\n" + row("102", conclusion="success", event="push"), ["101", "102"], "run 102 (ci): it concluded success"),
        )
        for runs, ids, why in cases:
            gh = Gh(runs=runs)
            rc, out, err = rerun_with(gh, "7", *ids)
            with self.subTest(runs=runs, ids=ids):
                self.assertEqual(rc, 1, out + err)
                self.assertIn("REFUSING, nothing was re-run", err)
                self.assertIn(why, err)
                self.assertEqual(gh.sent(), [], "no write")

    # #1934: ``repeat`` takes a successful run of a PR's head and no other, so only that refusal names it.
    def test_only_a_successful_pr_runs_refusal_names_repeat(self) -> None:
        def hint(rid: str) -> str:
            return (f" To repeat one successful job of run {rid}: `pr-review.sh rerun o/r#7 repeat {rid} <job-id>`"
                    f" (`pr-review.sh rerun o/r#7 jobs {rid}` lists the ids; a red repeat of a required job"
                    " makes the head red).")

        pr, tip = ("7",), ("tip", "o/r", "main")
        for form, conclusions, hinted in (
            (pr, ("success",), ("101",)),
            (pr, ("success", "failure", "success"), ("101", "103")),
            (pr, ("skipped",), ()),
            (pr, ("neutral",), ()),
            (tip, ("success",), ()),
        ):
            runs = [(str(rid), conclusion) for rid, conclusion in enumerate(conclusions, 101)]
            whose, lister = ("head", "rerun o/r#7") if form == pr else ("tip", "rerun tip o/r main")
            refused = "; ".join(f"run {rid} (ci): it concluded {conclusion}, so no job of it failed"
                                for rid, conclusion in runs if conclusion != "failure")
            for flags in ((), ("--all",)):
                gh = Gh(runs="\n".join(row(rid, conclusion=conclusion) for rid, conclusion in runs))
                rc, out, err = rerun_with(gh, *form, *(rid for rid, _ in runs), *flags)
                with self.subTest(form=form, conclusions=conclusions, flags=flags):
                    self.assertEqual(rc, 1, out + err)
                    self.assertEqual(err, f"rerun: REFUSING, nothing was re-run: {refused}."
                                          f" `pr-review.sh {lister}` lists the {whose}'s runs."
                                          + "".join(hint(rid) for rid in hinted) + "\n")
                    self.assertEqual(gh.sent(), [], "no write")
        gh = Gh(runs=row("101", conclusion="success"))
        self.assertNotIn("repeat", rerun_with(gh, "7", "cancel", "101")[2], "a cancel wants no repeat")

    # #1484: the whole-run rerun and the cancel, the two calls merge's exit 6 and 7 used to advise
    # as raw gh. The same head boundary, every id checked before any write.
    def test_all_reruns_every_job_of_a_red_or_cancelled_head_run(self) -> None:
        for conclusion in ("failure", "cancelled"):
            for args in (("7", "101", "--all"), ("7", "--all", "101")):
                gh = Gh(runs=row("101", conclusion=conclusion))
                rc, out, err = rerun_with(gh, *args)
                with self.subTest(conclusion=conclusion, args=args):
                    self.assertEqual(rc, 0, out + err)
                    self.assertEqual(gh.sent(), [["run", "rerun", "101", "--repo", "o/r"]], "no --failed")
                    self.assertIn(f"run 101 (ci, {conclusion}, attempt 1): every job re-run —"
                                  " gh run rerun 101 --repo o/r", out)
                    self.assertEqual(out.splitlines()[-1], f"rerun: head={HEAD} sent=1")

    def test_all_keeps_the_rerun_boundary(self) -> None:
        for runs, ids, why in (
            (row("101"), ["999"], "run 999 is not a workflow run of o/r#7's head"),
            (row("101", "in_progress", "pending"), ["101"], "it is in_progress"),
            (row("101", conclusion="success"), ["101"], "it concluded success"),
            (row("101") + "\n" + row("102", conclusion="success", event="push"), ["101", "102"], "run 102 (ci): it concluded success"),
        ):
            gh = Gh(runs=runs)
            rc, out, err = rerun_with(gh, "7", *ids, "--all")
            with self.subTest(runs=runs, ids=ids):
                self.assertEqual(rc, 1, out + err)
                self.assertIn("REFUSING, nothing was re-run", err)
                self.assertIn(why, err)
                self.assertEqual(gh.sent(), [], "no write")

    def test_repeat_targets_one_successful_job_per_attempt(self) -> None:
        gh = Gh()
        for attempt in range(1, 4):
            jid = 98765432100 + attempt
            gh.runs = row("101", conclusion="success", attempt=str(attempt))
            jobs = [job_row(501, "sibling", concl="success"),
                    job_row(jid, "shard", concl="success", attempt=str(attempt))]
            gh.jobs_by_run["101"] = proc.Completed(0, "\n".join(jobs), "")
            rc, out, err = rerun_with(gh, "7", "repeat", "101", str(jid))
            self.assertEqual(rc, 0, err)
            self.assertIn(f"run 101 at attempt {attempt + 1}", out)
            self.assertIn("a required job makes the head red", out)
            self.assertIn("pr-review.sh rerun o/r#7 jobs 101", out)
            self.assertEqual(out.splitlines()[-1], f"rerun: head={HEAD} sent=1")
        self.assertEqual(gh.sent(), [
            ["run", "rerun", "--job", str(jid), "--repo", "o/r"] for jid in range(98765432101, 98765432104)
        ])

    def test_repeat_needs_one_run_and_job_and_warns_in_usage(self) -> None:
        for ids in ([], ["101"], ["0", "501"], ["101", "00"], ["101", "--all"],
                    ["101", "501", "--force"], ["101", "501", "502"]):
            with self.subTest(ids=ids):
                gh = Gh()
                rc, _, err = rerun_with(gh, "7", "repeat", *ids)
                self.assertEqual(rc, 2, err)
                self.assertIn("repeat <run-id> <job-id>", err)
                self.assertIn("a red repeat of a required job makes the head red", err)
                self.assertEqual(gh.calls, [])
        gh = Gh()
        self.assertEqual(rerun_with(gh, "tip", "o/r", "main", "repeat", "101", "501")[0], 2)
        self.assertEqual(gh.calls, [])

    def test_repeat_requires_a_successful_run_of_this_head(self) -> None:
        for runs in (row("102", conclusion="success"), row("101", "in_progress", "success"),
                     row("101"), row("101", conclusion="cancelled"), row("101", conclusion="skipped"),
                     row("101", conclusion="neutral")):
            with self.subTest(runs=runs):
                gh = Gh(runs=runs)
                rc, _, err = rerun_with(gh, "7", "repeat", "101", "501")
                self.assertEqual(rc, 1, err)
                self.assertEqual(len(gh.calls), 2, "only the head and run list")
                self.assertEqual(gh.sent(), [])

    def test_repeat_requires_a_unique_success_in_the_runs_latest_jobs(self) -> None:
        good = job_row(concl="success")
        for jobs, want in ((job_row(502, concl="success"), 1), (job_row(concl="failure"), 1),
                           (job_row(concl="skipped"), 1), (job_row(status="queued", concl="success"), 1),
                           (good + "\n" + good, 1), ("", 3), (good + "\nmalformed", 3)):
            with self.subTest(jobs=jobs):
                gh = Gh(runs=row("101", conclusion="success"), jobs_by_run={"101": proc.Completed(0, jobs, "")})
                rc, _, err = rerun_with(gh, "7", "repeat", "101", "501")
                self.assertEqual(rc, want, err)
                self.assertIn("run 101", err)
                self.assertEqual(gh.sent(), [])

    def test_repeat_does_not_resend_after_a_gateway_error(self) -> None:
        gh = Gh(runs=row("101", conclusion="success"),
                jobs_by_run={"101": proc.Completed(0, job_row(concl="success"), "")},
                writes={"501": proc.Completed(1, "", "gh: HTTP 502: Bad Gateway")})
        rc, _, err = _rerun(gh, "7", "repeat", "101", "501", attempts=2)
        self.assertEqual(rc, 3, err)
        self.assertIn("may have landed", err)
        self.assertEqual(len(gh.sent()), 1)

    # #1489: the tip form, what ``base`` names for a branch tip left with only a cancelled run.
    def test_tip_reruns_a_run_of_the_branch_tip(self) -> None:
        for branch, encoded in (("main", "main"), ("claude/w 1", "claude/w%201")):
            for flags, sent in (([], ["--failed"]), (["--all"], [])):
                gh = Gh(runs=row("101", conclusion="cancelled", event="push"))
                rc, out, err = rerun_with(gh, "tip", "o/r", branch, "101", *flags)
                with self.subTest(branch=branch, flags=flags):
                    self.assertEqual(rc, 0, out + err)
                    self.assertIn(["api", f"repos/o/r/git/ref/heads/{encoded}", "--jq", '.object.sha // "-"'],
                                  gh.calls, "the exact branch ref, never a same-named tag")
                    self.assertIn(["api", "--paginate",
                                   f"repos/o/r/actions/runs?head_sha={HEAD}&branch={encoded}&event=push&per_page=100",
                                   "--jq", rerun.RUNS_JQ], gh.calls, "the tip's push runs on that branch only")
                    self.assertEqual(gh.sent(), [["run", "rerun", "101", *sent, "--repo", "o/r"]])
                    self.assertNotIn("merge commit", out)
                    self.assertIn(f"rerun o/r {branch} @{HEAD[:8]}: run 101 (ci, cancelled, attempt 1):", out)
                    self.assertIn(f"once `pr-review.sh rerun tip o/r {shlex.quote(branch)}` lists run 101 at attempt 2"
                                  f" (or the tip has moved), await the verdict with:"
                                  f" pr-review.sh --repo o/r base {shlex.quote(branch)} --wait", out)
                    # The follow-up names o/r whatever REPO says: base reads its words after --repo.
                    words = shlex.split(out.split("await the verdict with: ", 1)[1].splitlines()[0])
                    self.assertEqual(words[:3], ["pr-review.sh", "--repo", "o/r"])
                    parsed = base.parse_args(words[4:], words[2], base.load_knobs({}))
                    self.assertEqual((parsed.repo, parsed.branch, parsed.wait_for > 0), ("o/r", branch, True))
                    self.assertEqual(out.splitlines()[-1], f"rerun: head={HEAD} sent=1")
        gh = Gh(runs=row("101", conclusion="cancelled", event="push"))
        rc, out, err = rerun_with(gh, "tip", "o/r", "main")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("1 workflow run(s) on the tip; none re-run", out)
        self.assertIn("  run 101  ci  (push)  completed/cancelled  attempt 1  re-runnable", out)
        self.assertEqual(gh.sent(), [])

    def test_tip_refuses_a_run_that_is_not_the_tips_before_any_write(self) -> None:
        moved = "fedcba9876543210fedcba9876543210fedcba98"
        for name, tip, ids, why in (
            ("an older commit's run", HEAD, ["999"], "run 999 is not a workflow run of o/r main's tip 01234567"),
            ("the tip moved off the run", moved, ["101"], "run 101 is not a workflow run of o/r main's tip fedcba98"),
            ("one of two ids", HEAD, ["101", "999"], "run 999 is not a workflow run"),
            ("a green run of the tip", HEAD, ["102"], "run 102 (ci): it concluded success"),
        ):
            gh = Gh(runs=row("101", conclusion="cancelled", event="push") + "\n" + row("102", conclusion="success", event="push"),
                    tip=proc.Completed(0, tip + "\n", ""))
            rc, out, err = rerun_with(gh, "tip", "o/r", "main", *ids, "--all")
            with self.subTest(name):
                self.assertEqual(rc, 1, out + err)
                self.assertIn("REFUSING, nothing was re-run", err)
                self.assertIn(why, err)
                self.assertIn("`pr-review.sh rerun tip o/r main` lists the tip's runs.", err)
                self.assertEqual(gh.sent(), [], "no write")

    def test_tip_usage_and_cancel_are_refused_before_any_read(self) -> None:
        for args in (("tip",), ("tip", "o/r"), ("tip", "o/r", ""), ("tip", "o", "main"), ("tip", "o/r#7", "main"),
                     ("tip", "o/r", "--all", "101"), ("tip", "o/r", "main", "cancel", "101"),
                     ("tip", "o/r", "main", "jobs", "101"), ("tip", "o/r", "main", "--all")):
            gh = Gh(runs=row("101", "in_progress", "pending"))
            rc, out, err = rerun_with(gh, *args)
            with self.subTest(args=args):
                self.assertEqual(rc, 2, out + err)
                self.assertEqual(gh.calls, [], "nothing read")
        rc, _, err = rerun_with(Gh(), "tip", "o/r", "main", "cancel", "101")
        self.assertIn("never cancels one", err)

    def test_tip_wait_gives_each_verdict_its_own_exit_and_text(self) -> None:
        for conclusion, rc_wanted, text in (
            ("success", 0, f"GREEN: run 101 ('macos suites', workflow_dispatch) of o/r main, attempt 1,"
                           f" concluded success. It holds at commit {HEAD}."),
            ("skipped", 0, "concluded skipped"),
            ("failure", 1, "RED: run 101"),
            ("timed_out", 1, "concluded timed_out"),
            ("cancelled", 5, "It was cancelled, by hand or replaced by a newer run"),
            ("action_required", 5, "concluded action_required"),
        ):
            gh = BranchRun([branch_run("completed", conclusion)])
            rc, out, err = rerun_with(gh, "tip", "o/r", "main", "wait", "101")
            with self.subTest(conclusion):
                self.assertEqual(rc, rc_wanted, out + err)
                self.assertIn(text, out + err)
                self.assertIn(HEAD, out + err, "the commit the verdict is about")
                self.assertEqual(gh.calls, [["api", "repos/o/r/actions/runs/101", "--jq", rerun.BRANCH_RUN_JQ]],
                                 "one read, no write")

    def test_tip_wait_refuses_another_branchs_run_before_it_waits(self) -> None:
        for name, answer, found in (
            ("another branch", branch_run("in_progress", ref="claude/topic"), "branch claude/topic, not of o/r main"),
            ("another case", branch_run("in_progress", ref="Main"), "branch Main, not of o/r main"),
            ("a fork's same branch", branch_run("in_progress", source="fork/r"), "branch main of fork/r, not of o/r main"),
            ("a fork that is gone", branch_run("in_progress", source="-"), "a repository that is gone"),
            ("a PR's run", branch_run("in_progress", event="pull_request"), "it is a pull_request run"),
            ("another repository's id", proc.Completed(1, "", "gh: Not Found (HTTP 404)\n"), "o/r has no such run"),
        ):
            rc, out, err, sleeps = waited_45_s([answer])
            with self.subTest(name):
                self.assertEqual(rc, 2, out + err)
                self.assertIn("REFUSING run 101", err)
                self.assertIn(found, err)
                self.assertEqual((out, sleeps), ("", []), "refused at the first read")

    def test_tip_wait_judges_the_latest_attempt_and_stops_at_its_ceiling(self) -> None:
        rc, out, err, sleeps = waited_45_s([branch_run("in_progress"), branch_run("queued", attempt="2"),
                                       branch_run("completed", "pending", attempt="2"),
                                       branch_run("completed", "success", attempt="2")])
        self.assertEqual((rc, sleeps), (0, [10, 10, 10]), out + err)
        self.assertEqual(out.splitlines()[:3], ["rerun wait: run 101 in_progress, attempt 1",
                                                "rerun wait: run 101 queued, attempt 2",
                                                "rerun wait: run 101 completed/pending, attempt 2"])
        self.assertIn("attempt 2, concluded success", out)
        rc, out, err, sleeps = waited_45_s([branch_run("queued", attempt="2"), branch_run("completed", "success"),
                                       branch_run("completed", "failure", attempt="2")])
        self.assertEqual((rc, sleeps), (1, [10, 20]), "a late answer about attempt 1 is no verdict: " + out + err)
        rc, out, err, sleeps = waited_45_s([branch_run("queued", attempt="2"), branch_run("completed", "success"),
                                            branch_run("queued", attempt="2"), branch_run("completed", "success")])
        self.assertEqual((rc, sleeps), (4, [10, 20, 15]), "a late answer is no change either: " + out + err)
        self.assertIn("still unfinished (queued, attempt 2) after 45 s", err)
        self.assertIn("completed/success, attempt 1 (a late answer: attempt 2 was read before)", out)
        rc, out, err, sleeps = waited_45_s([branch_run("in_progress")])
        self.assertEqual((rc, sleeps), (4, [10, 20, 15]), out + err)
        self.assertIn("run 101 of o/r main still unfinished (in_progress, attempt 1) after 45 s", err)

    def test_tip_wait_unread_is_three_and_no_verdict(self) -> None:
        for name, answer in (("a 502", proc.Completed(1, "", "gh: Bad Gateway (HTTP 502)\n")),
                             ("no commit", branch_run("completed", "success", sha="-")),
                             ("no event", branch_run("completed", "success", event="-")),
                             ("no attempt", branch_run("completed", "success", attempt="-")),
                             ("no repository", branch_run("completed", "success", own="-", source="-")),
                             ("an empty answer", proc.Completed(0, "", ""))):
            rc, out, err = rerun_with(BranchRun([answer]), "tip", "o/r", "main", "wait", "101")
            with self.subTest(name):
                self.assertEqual((rc, out), (3, ""), err)
                self.assertIn("the run's state is unknown", err)

    def test_tip_wait_usage_is_refused_before_any_read(self) -> None:
        for args in ((), ("0",), ("x",), ("101", "0"), ("101", "x"), ("101", "9" * 5000), ("101", "102", "103"), ("101", "--all")):
            gh = BranchRun([branch_run("completed", "success")])
            rc, out, err = rerun_with(gh, "tip", "o/r", "main", "wait", *args)
            with self.subTest(args=args):
                self.assertEqual((rc, gh.calls), (2, []), out + err)

    def test_tip_unread_is_three_and_sends_nothing(self) -> None:
        for name, tip in (("a 502", proc.Completed(1, "", "gh: Bad Gateway (HTTP 502)\n")),
                          ("no such branch", proc.Completed(1, "", "gh: Not Found (HTTP 404)\n")),
                          ("no full SHA", proc.Completed(0, "-\n", ""))):
            gh = Gh(runs=row("101", conclusion="cancelled", event="push"), tip=tip)
            rc, out, err = rerun_with(gh, "tip", "o/r", "main", "101")
            with self.subTest(name):
                self.assertEqual(rc, 3, out + err)
                self.assertIn("could not read o/r main's tip", err)
                self.assertEqual(gh.sent(), [])

    def test_cancel_cancels_an_unfinished_head_run(self) -> None:
        for status in ("queued", "in_progress", "waiting", "requested", "pending"):
            gh = Gh(runs=row("101", status, "pending"))
            rc, out, err = rerun_with(gh, "o/r#7", "cancel", "101")
            with self.subTest(status=status):
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(gh.sent(), [["run", "cancel", "101", "--repo", "o/r"]])
                self.assertIn(f"run 101 (ci, {status}, attempt 1): cancelled — gh run cancel 101 --repo o/r", out)
                self.assertIn("await the cancel with: pr-review.sh rerun 'o/r#7' wait 101;"
                              " then re-run with: pr-review.sh rerun 'o/r#7' 101", out)
                self.assertEqual(out.splitlines()[-1], f"rerun: head={HEAD} sent=1")

    def test_cancel_names_running_jobs_before_any_write(self) -> None:
        runs = "\n".join([row("101", "queued"), row("102", "in_progress"), row("103", "in_progress")])
        name = "build 'linux' && exit"
        jobs = "\n".join([QUEUED, job_row(502, name, "in_progress", "-"),
                          job_row(503, "docs", "in_progress", "-"), job_row(504, "done")])
        gh = Gh(runs=runs, jobs_by_run={"102": proc.Completed(0, jobs, ""),
                                       "103": proc.Completed(0, job_row(505, "lint", "in_progress", "-"), "")})
        rc, _, err = rerun_with(gh, "7", "cancel", "101", "102", "103")
        self.assertEqual(rc, 1, err)
        self.assertEqual(gh.sent(), [])
        self.assertIn("nothing was cancelled: run 102", err)
        self.assertIn(shlex.quote(name), err)
        self.assertIn("docs", err)
        self.assertIn("run 103", err)
        self.assertIn("lint", err)
        self.assertNotIn("job 501", err)
        self.assertNotIn("done", err)
        self.assertIn("--force", err)

    def test_force_overrides_only_the_running_jobs_check(self) -> None:
        for status in ("in_progress", "-", "new_status"):
            gh = Gh(runs=row("101", "in_progress"), jobs_by_run={
                "101": proc.Completed(0, job_row(status=status, concl="-"), "")})
            with self.subTest(status=status):
                rc, _, err = rerun_with(gh, "7", "cancel", "101")
                self.assertEqual(rc, 1, err)
                self.assertIn("build", err)
                self.assertEqual(gh.sent(), [])
                rc, _, err = rerun_with(gh, "7", "cancel", "--force", "101")
                self.assertEqual(rc, 0, err)
                self.assertEqual(gh.sent(), [["run", "cancel", "101", "--repo", "o/r"]])
        for rid in ("101", "999"):
            gh = Gh(runs=row("101"))
            rc, _, err = rerun_with(gh, "7", "cancel", rid, "--force")
            self.assertEqual(rc, 1, err)
            self.assertEqual(gh.sent(), [])

    def test_cancel_requires_a_complete_nonempty_jobs_read_even_with_force(self) -> None:
        for answer in (proc.Completed(0, "", ""), proc.Completed(0, QUEUED + "\nbroken", ""),
                       proc.Completed(1, "", "gh: HTTP 503")):
            for flags in ([], ["--force"]):
                gh = Gh(runs=row("101", "queued"), jobs_by_run={"101": answer})
                with self.subTest(answer=answer, flags=flags):
                    rc, _, err = rerun_with(gh, "7", "cancel", "101", *flags)
                    self.assertEqual(rc, 3, err)
                    self.assertIn("jobs list for run 101", err)
                    self.assertEqual(gh.sent(), [])

    def test_cancel_rechecks_all_outstanding_runs_before_a_gateway_retry(self) -> None:
        class Started(Gh):
            def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
                if args[:3] == ["run", "cancel", "102"]:
                    self.jobs_by_run[busy] = proc.Completed(0, job_row(status="in_progress", concl="-"), "")
                return super().__call__(name, args)

        ids = ["101", "102", "103"]
        for busy in ("102", "103"):
            gh = Started(runs="\n".join(row(rid, "in_progress") for rid in ids),
                         writes={"102": proc.Completed(1, "", "gh: HTTP 502: Bad Gateway")})
            rc, _, err = _rerun(gh, "7", "cancel", *ids, attempts=2)
            with self.subTest(busy=busy):
                self.assertEqual(rc, 3, err)
                self.assertIn(f"run {busy} has jobs that may be running: build", err)
                self.assertIn("`gh run cancel 102 --repo o/r` failed at the gateway and may have landed", err)
                self.assertIn("1 cancel(s) were sent before it", err)
                self.assertIn("(its status) before repeating it", err)
                self.assertEqual([call[2] for call in gh.sent()], ["101", "102"])

    def test_an_unread_retry_check_preserves_the_attempted_cancel(self) -> None:
        class Unread(Gh):
            def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
                if args[:3] == ["run", "cancel", "101"]:
                    self.jobs_by_run["102"] = proc.Completed(0, QUEUED + "\nbroken", "")
                return super().__call__(name, args)

        gh = Unread(runs=row("101", "queued") + "\n" + row("102", "queued"),
                    writes={"101": proc.Completed(1, "", "gh: HTTP 503: Service Unavailable")})
        rc, _, err = _rerun(gh, "7", "cancel", "101", "102", attempts=2)
        self.assertEqual(rc, 3, err)
        self.assertIn("jobs list for run 102", err)
        self.assertIn("`gh run cancel 101 --repo o/r` failed at the gateway and may have landed", err)
        self.assertNotIn("nothing was cancelled", err)
        self.assertEqual([call[2] for call in gh.sent()], ["101"])

    def test_a_cancel_of_several_runs_names_a_wait_for_each(self) -> None:
        gh = Gh(runs=row("101", "in_progress", "pending") + "\n" + row("102", "queued", "pending"))
        rc, out, err = rerun_with(gh, "7", "cancel", "101", "102")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(len(gh.sent()), 2)
        self.assertIn("await the cancel with: pr-review.sh rerun 'o/r#7' wait 101; pr-review.sh rerun 'o/r#7' wait 102;"
                      " then re-run with: pr-review.sh rerun 'o/r#7' 101 102", out)
        self.assertNotIn("<run-id>", out, "every command it prints is pasteable")

    def test_what_is_not_cancelled_refuses_and_sends_nothing(self) -> None:
        for runs, ids, why in (
            (row("101", "in_progress", "pending"), ["999"], "run 999 is not a workflow run of o/r#7's head 01234567"),
            (row("101"), ["101"], "run 101 (ci): it is completed/failure, so there is nothing to cancel"),
            (row("101", conclusion="cancelled", event="push"), ["101"], "it is completed/cancelled, so there is nothing to cancel"),
            (row("101", "in_progress", "pending") + "\n" + row("102", "unknown", "pending"), ["101", "102"],
             "run 102 (ci): its status reads unknown, which is not a status of a run in flight"),
            (row("101", "in_progress", "pending") + "\n" + row("102"), ["101", "102"], "run 102 (ci): it is completed"),
        ):
            gh = Gh(runs=runs)
            rc, out, err = rerun_with(gh, "7", "cancel", *ids)
            with self.subTest(runs=runs, ids=ids):
                self.assertEqual(rc, 1, out + err)
                self.assertIn("REFUSING, nothing was cancelled", err)
                self.assertIn(why, err)
                self.assertEqual(gh.sent(), [], "one refused id sends nothing")

    def test_a_cancel_that_fails_is_told_apart(self) -> None:
        runs = row("101", "in_progress", "pending") + "\n" + row("102", "queued", "pending")
        gh = Gh(runs=runs, writes={"101": proc.Completed(1, "", "gh: Cannot cancel a workflow run that is completed. (HTTP 409)")})
        rc, _, err = rerun_with(gh, "7", "cancel", "101", "102")
        self.assertEqual(rc, 1, err)
        self.assertIn("`gh run cancel 101 --repo o/r` was rejected", err)
        self.assertEqual(len(gh.sent()), 1, "the first failure ends it")
        gh = Gh(runs=runs, writes={"102": proc.Completed(1, "", "gh: Internal Server Error (HTTP 500)")})
        rc, _, err = rerun_with(gh, "7", "cancel", "101", "102")
        self.assertEqual(rc, 3, err)
        self.assertIn("may have landed. 1 cancel(s) were sent before it.", err)
        self.assertIn("(its status) before repeating it", err)

    def test_usage_errors_read_nothing(self) -> None:
        for args in ((), ("7", "abc"), ("7", "101", "101"), ("7", "--failed"), ("7", "--all"),
                     ("7", "cancel"), ("7", "cancel", "abc"), ("7", "cancel", "101", "--all"),
                     ("7", "cancel", "--force"), ("7", "cancel", "101", "--force", "--force"),
                     ("7", "101", "--force"), ("tip", "o/r", "main", "101", "--force"),
                     ("7", "cancel", "101", "101"), ("7", "101", "--all", "--all")):
            gh = Gh(runs=row("101"))
            rc, _, err = rerun_with(gh, *args)
            with self.subTest(args=args):
                self.assertEqual(rc, 2, err)
                self.assertEqual(gh.calls, [])

    def test_an_unread_head_or_run_list_is_three_and_sends_nothing(self) -> None:
        unanswered = proc.Completed(1, "", "gh: HTTP 503")
        for gh, what in (
            (Gh(runs=row("101"), head=unanswered), "could not read o/r#7's head"),
            (Gh(runs=row("101"), head=proc.Completed(0, "-\n", "")), "could not read o/r#7's head"),
            (Gh(runs=row("101"), listed=unanswered), "could not read the workflow runs of o/r#7 @01234567"),
            (Gh(runs=row("101"), listed=proc.Completed(1, "", "gh: Not Found (HTTP 404)")), "could not read the workflow runs"),
        ):
            rc, out, err = rerun_with(gh, "7", "101")
            with self.subTest(what=what):
                self.assertEqual(rc, 3, out + err)
                self.assertIn(what, err)
                self.assertIn("nothing was re-run", err)
                self.assertEqual(gh.sent(), [])

    def test_a_write_that_fails_is_told_apart(self) -> None:
        runs = row("101") + "\n" + row("102")
        rejected = proc.Completed(1, "", "gh: This workflow run cannot be retried (HTTP 403)")
        unclear = proc.Completed(1, "", "gh: Internal Server Error (HTTP 500)")
        gh = Gh(runs=runs, writes={"101": rejected})
        rc, _, err = rerun_with(gh, "7", "101", "102")
        self.assertEqual(rc, 1, err)
        self.assertIn("`gh run rerun 101 --failed --repo o/r` was rejected", err)
        self.assertEqual(len(gh.sent()), 1, "the first failure ends it")
        gh = Gh(runs=runs, writes={"102": unclear})
        rc, out, err = rerun_with(gh, "7", "101", "102")
        self.assertEqual(rc, 3, err)
        self.assertIn("`gh run rerun 102 --failed --repo o/r` failed", err)
        self.assertIn("may have landed. 1 re-run(s) were sent before it.", err)
        self.assertIn("run 101 (ci, failure, attempt 1): its failed jobs re-run", out)
        self.assertNotIn("rerun: head=", out, "no trailer claims a count it does not know")


    def test_after_a_merge_the_gates_released_runs_alone_are_cancelled(self) -> None:
        """#873: the runs the gate's last round released are each judged again and cancelled with the
        verb's own call; one the gate now holds is left running, saying why; no run is listed."""
        gh = Gh(now={"101": proc.Completed(0, f"in_progress\t2\tpull_request\t{HEAD}\tclaude/topic\n", "")})
        sent, out, err, asked = cancel_merged_with(
            gh, [("102", "1"), ("101", "2"), ("108", "1")],
            held={"108": "job build is still running (or queued) and is not advisory"})
        self.assertEqual(sent, 2, out + err)
        self.assertEqual(gh.sent(), [["run", "cancel", "102", "--repo", "o/r"], ["run", "cancel", "101", "--repo", "o/r"]])
        self.assertEqual(asked, ["102", "101", "108"], "each released run's jobs are read again, in the gate's order")
        self.assertIn("after the merge, o/r#7: run 102 of the merged head 01234567, attempt 1, in flight only in"
                      " advisory jobs, cancelled — gh run cancel 102 --repo o/r", out)
        self.assertIn("run 101 of the merged head 01234567, attempt 2, in flight only in advisory jobs, cancelled", out)
        self.assertIn("run 108 of the merged head 01234567, released by the gate at attempt 1, is left running: job"
                      " build is still running (or queued) and is not advisory", out)
        self.assertEqual(err, "")
        self.assertIn("api repos/o/r/pulls/7 --jq", " ".join(gh.calls[0]), "the PR's head branch is read first")
        self.assertFalse([c for c in gh.calls if "actions/runs?" in " ".join(c)], "no run is listed: none but these is read")
        # The polling budget probes each cancel on its run's own REST endpoint (#1111).
        for argv in gh.sent():
            self.assertEqual(endpoint(argv), f"repos/o/r/actions/runs/{argv[2]}")

    def test_after_a_merge_with_nothing_released_no_call_is_made(self) -> None:
        gh = Gh()
        self.assertEqual(cancel_merged_with(gh, []), (0, "", "", []))
        self.assertEqual(gh.calls, [])

    def test_after_a_merge_a_pr_from_the_default_branch_cancels_nothing(self) -> None:
        gh = Gh(owner=proc.Completed(0, f"{HEAD}\tmain\tmain\n", ""))
        sent, out, _, asked = cancel_merged_with(gh, [("101", "1")])
        self.assertEqual((sent, gh.sent(), asked), (0, [], []))
        self.assertIn("no run of the merged head 01234567 is cancelled: its head is the default branch main", out)

    def test_after_a_merge_a_run_that_changed_since_the_gate_is_left_running(self) -> None:
        """(d): re-run since the gate (the jobs then read were the new attempt's), finished, or
        another event or head at the re-read: not cancelled; an unread re-read ends the cleanup."""
        for now, said in ((f"in_progress\t2\tpull_request\t{HEAD}\tclaude/topic", "now in_progress, attempt 2"),
                          (f"completed\t1\tpull_request\t{HEAD}\tclaude/topic", "now completed, attempt 1"),
                          (f"in_progress\t1\tpull_request\t{'f' * 40}\tclaude/topic", "now in_progress, attempt 1")):
            gh = Gh(now={"101": proc.Completed(0, now + "\n", "")})
            sent, out, _, _ = cancel_merged_with(gh, [("101", "1")])
            with self.subTest(now=now):
                self.assertEqual((sent, gh.sent()), (0, []))
                self.assertIn("run 101 of the merged head 01234567, released by the gate at attempt 1, is left running:"
                              f" it is no longer the attempt 1 in flight the gate released ({said})", out)
        gh = Gh(now={"101": proc.Completed(1, "", "gh: HTTP 503")})
        sent, _, err, asked = cancel_merged_with(gh, [("101", "1"), ("102", "1")])
        self.assertEqual((sent, gh.sent(), asked), (0, [], ["101"]), "an unread re-read cancels nothing more")
        self.assertIn("run 101 could not be read", err)

    def test_after_a_merge_a_failure_is_a_warning_and_never_repeated(self) -> None:
        unanswered = proc.Completed(1, "", "gh: HTTP 503")
        for owner in (unanswered, proc.Completed(0, f"{'f' * 40}\tclaude/topic\tmain\n", ""),
                      proc.Completed(0, f"{HEAD}\tclaude/topic\t-\n", "")):
            gh = Gh(owner=owner)
            sent, out, err, asked = cancel_merged_with(gh, [("101", "1")])
            with self.subTest(owner=owner.stdout):
                self.assertEqual((sent, out, gh.sent(), asked), (0, "", [], []))
                self.assertIn("after the merge, o/r#7's head branch at the merged head 01234567 could not be read", err)
        gh = Gh(writes={"102": proc.Completed(1, "", "gh: Cannot cancel a workflow run that is completed. (HTTP 409)")})
        sent, out, err, _ = cancel_merged_with(gh, [("102", "1"), ("101", "1")])
        self.assertEqual(sent, 1, out + err)
        self.assertEqual(len(gh.sent()), 2, "a rejection ends nothing but its own cancel")
        self.assertIn("`gh run cancel 102 --repo o/r` was rejected", err)
        gh = Gh(writes={"101": proc.Completed(1, "", "gh: Internal Server Error (HTTP 500)")})
        sent, _, err, _ = cancel_merged_with(gh, [("102", "1"), ("101", "1")])
        self.assertEqual((sent, len(gh.sent())), (1, 2))
        self.assertIn("`gh run cancel 101 --repo o/r` failed (gh: Internal Server Error (HTTP 500)) and may have"
                      " landed: `pr-review.sh rerun 'o/r#7'` reads its status before pr-review.sh rerun 'o/r#7' cancel 101.", err)

    def test_after_a_merge_a_gateway_refusal_is_never_resent(self) -> None:
        """A resend after the backoff could reach an attempt no read judged: one send per run."""
        gh = Gh(writes={"101": proc.Completed(1, "", "gh: HTTP 502: Bad Gateway")})
        sent, _, err, _ = cancel_merged_with(gh, [("101", "1")], attempts=3)
        self.assertEqual((sent, len(gh.sent())), (0, 1))
        self.assertIn("`gh run cancel 101 --repo o/r` was refused at the gateway (gh: HTTP 502: Bad Gateway) and is"
                      " not resent", err)

    def test_after_a_merge_the_quota_on_a_jobs_read_ends_the_cleanup(self) -> None:
        """(e) through GhSession and the real gate: GitHub's 429 on the first run's jobs read ends it,
        and the later released run has its jobs never read and is never cancelled."""
        refused = proc.Completed(1, "", "gh: API rate limit exceeded for user ID 1. (HTTP 429)")
        gh = Gh(jobs_by_run={"102": refused})
        sent, out, err, asked = cancel_merged_with(gh, [("102", "1"), ("101", "1")], gate=True)
        self.assertEqual((sent, gh.sent(), asked), (0, [], ["102"]))
        self.assertFalse([c for c in gh.calls if "actions/runs/101" in " ".join(c)], "run 101 is not even read")
        self.assertIn("run 102's jobs could not be read (gh: API rate limit exceeded for user ID 1. (HTTP 429)) on the"
                      " API quota (the polling budget's hold, or GitHub refusing the call): no later run is read or cancelled", err)
        self.assertEqual(out, "")

    def test_after_a_merge_the_quota_on_a_cancel_ends_the_cleanup(self) -> None:
        """(e) on the write: GitHub's 429 on the first cancel ends the cleanup, the later run unsent."""
        gh = Gh(writes={"102": proc.Completed(1, "", "gh: API rate limit exceeded for user ID 1. (HTTP 429)")})
        sent, _, err, asked = cancel_merged_with(gh, [("102", "1"), ("101", "1")])
        self.assertEqual((sent, len(gh.sent()), asked), (0, 1, ["102"]), "the first cancel the quota stopped is the last tried")
        self.assertIn("`gh run cancel 102 --repo o/r` was not done on the API quota (the polling budget's hold, or"
                      " GitHub refusing the call): no later run is read or cancelled. Once the quota allows:"
                      " pr-review.sh rerun 'o/r#7' cancel 102", err)

if __name__ == "__main__":
    unittest.main()

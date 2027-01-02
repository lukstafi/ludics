"""Wave review checkpoints, verdicts and reviewer dispatch."""

import contextlib
import errno
import fcntl
import glob
import io
import json
import os
import re
import shutil
import shlex
import signal
import subprocess
import threading
import time
import unittest
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any
from unittest import mock

from ludics import cli, proc
from ludics.fleetworker import assign, wave, wavedrive, waveprep, wavereview
from ludics.fleetworker.transport import Done
from ludics.prreview import evidence, threads
from ludics.prreview.checkpoint import LABEL_SUFFIX, post_of
from ludics.prreview.comment import coordinator_footer
from ludics.prreview.gate import Gate, load_gate_config
from ludics.prreview.state import PR_FEED_FILTER
from ludics.tests.fake import Answer, FakeTool, When
from ludics.tests.wave_harness import (
    C, COMMENT, NO_SCOPE, REVIEW_TEXT, WaveDirCase, agy_step, agy_stream, captured, git, row, wave_data,
)
from ludics.tests.wave_harness import setUpModule as setUpModule


class Verdict(unittest.TestCase):
    """#1108: the verdict line parsed whole, never matched; anything else is unreadable, which blocks."""

    def read(self, last: str, body: str = "### Review checkpoint (at-open): head 12345678\n\nA finding.\n\n") -> tuple[str, int, int, bool]:
        got = wavereview.parse_verdict(body + last)
        return got.word, got.blocking, got.suggestions, got.blocks

    def test_the_line_is_read_whole_and_only_the_blocking_count_decides(self) -> None:
        cases = {
            "VERDICT: blocking (1 blocking, 2 suggestions)": ("blocking", 1, 2, True),  # the line a pattern read as "suggestions"
            "VERDICT: blocking (0 blocking, 3 suggestions)": ("blocking", 0, 3, False),
            "VERDICT: blocking (7 blocking, 1 suggestion)": ("blocking", 7, 1, True),  # #1448: PR #1425's at-open line
            "VERDICT: suggestions (0 blocking, 1 suggestion)": ("suggestions", 0, 1, False),
            "VERDICT: suggestions (0 blocking, 3 suggestions)": ("suggestions", 0, 3, False),
            "VERDICT: suggestions": ("suggestions", 0, 0, False),
            "VERDICT: clean": ("clean", 0, 0, False),
            "VERDICT: clean (0 blocking, 0 suggestions)": ("clean", 0, 0, False),
            "VERDICT: clean  \n\n": ("clean", 0, 0, False),
        }
        for last, want in cases.items():
            self.assertEqual(self.read(last), want, last)

    def test_anything_else_is_unreadable_and_blocks(self) -> None:
        for last in ("", "VERDICT: blocking", "VERDICT: blocking (1 blocking", "VERDICT: block", "verdict: clean",
                     "`VERDICT: clean`", " VERDICT: clean", "VERDICT: clean.", "VERDICT: clean (1 blocking, 0 suggestions)",
                     "VERDICT: suggestions (2 blocking, 1 suggestions)", "VERDICT: suggestions (2 blocking, 1 suggestion)",
                     "VERDICT: blocking (1 blocking, 1 suggestionss)", "VERDICT: blocking (01 blocking, 2 suggestions)",
                     "VERDICT: blocking (-1 blocking, 2 suggestions)", "VERDICT: clean\nThanks.",
                     "VERDICT: blocking (1 blocking, 2 suggestions) or clean", "Overall: VERDICT: clean"):
            self.assertEqual(self.read(last), ("unreadable", 0, 0, True), repr(last))
        self.assertEqual(wavereview.parse_verdict("").word, "unreadable")

    def test_the_decision_table(self) -> None:
        clean, blocking = wavereview.parse_verdict("VERDICT: clean"), wavereview.parse_verdict("VERDICT: blocking (2 blocking, 0 suggestions)")
        table = {("at-open", clean): "merge", ("at-open", blocking): "confirm", ("confirm", clean): "cleared",
                 ("confirm", blocking): "findings", ("at-open", wavereview.UNREADABLE): "unreadable",
                 ("confirm", wavereview.UNREADABLE): "unreadable"}
        for (kind, verdict), want in table.items():
            self.assertEqual(wavereview.decision_of(kind, verdict), want, (kind, verdict.word))


@dataclass
class Clock:
    now: float


class Review(WaveDirCase):
    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "claude", "model": "opus", "label": "Claude Opus 5.5"}), f)
        self.comment_rc, self.comment_url = 0, COMMENT
        self.scope = Answer(stdout=json.dumps({"comments": []}))
        self.comments: list[dict[str, str]] = []  # the PR's issue comments, a confirm's OWED EVIDENCE read
        self.threads = self.connection()  # the PR's review threads, a confirm's OPEN THREADS read
        self.checks, self.runs = self.check_runs(), self.workflow_runs()  # the head's, a confirm's RED CHECKS read
        self.advisory = Answer(stdout="^macos \n")  # the repository's advisory list
        self.ended = 0.0  # when the driven worker's turn ended
        self.quiets: list[str] = []  # its status lines' quiet times answered first, one a read
        self.registry = Done(0, "[]")  # the execution registry MEASURED INPUTS reads, never this box's

    @staticmethod
    def connection(*threads: tuple[int, str, bool]) -> Answer:
        """The review-threads read's answer: one (first comment's id, path, isResolved) per thread."""
        nodes = [{"id": f"T{ident}", "isResolved": resolved, "path": path, "comments": {"nodes": [
            {"fullDatabaseId": str(ident), "databaseId": ident, "author": {"login": "bot"}, "commit": {"oid": C},
             "originalCommit": {"oid": C}}]}} for ident, path, resolved in threads]
        return Answer(stdout=json.dumps({"totalCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}))

    @staticmethod
    def check_runs(*checks: tuple[str, str | None, int]) -> Answer:
        """The head's check runs: one (name, conclusion, check suite) each, None still running."""
        return Answer(jq=True, stdout=json.dumps({"check_runs": [
            {"name": name, "conclusion": concl, "html_url": f"https://ci/{n}", "check_suite": {"id": suite},
             "status": "completed" if concl else "in_progress"} for n, (name, concl, suite) in enumerate(checks, 1)]}))

    @staticmethod
    def workflow_runs(*runs: tuple[int, str, int]) -> Answer:
        """The head's workflow runs: one (id, workflow name, check suite) each, a workflow's own id its name's length."""
        return Answer(jq=True, stdout=json.dumps({"workflow_runs": [
            {"id": rid, "workflow_id": len(name), "name": name, "event": "pull_request", "status": "completed",
             "conclusion": "failure", "check_suite_id": suite, "run_attempt": 1, "pull_requests": [{"number": 7}],
             "created_at": f"2026-12-31T00:00:{rid:02}Z"} for rid, name, suite in runs]}))

    def read_registry(self, *_: Any, **__: Any) -> Done:
        return self.registry

    def helper_run(self, argv: list[str], **_: Any) -> Done:
        """The verb's two outside writes: pr-review.sh comment (its stdout the URL) and board set."""
        self.shim_calls.append([os.path.basename(argv[0]), *argv[1:]])
        if argv[1] == "comment":
            return Done(self.comment_rc, self.comment_url + "\n" if self.comment_rc == 0 else "")
        return Done(self.shim_rc.get(" ".join(argv[1:3]), 0), "")

    @contextlib.contextmanager
    def world(self, verdict: str = "VERDICT: blocking (1 blocking, 2 suggestions)", head: str = "", state: str = "OPEN",
              reviewer: Answer | None = None, gate: int = 0, usage: object = {"claude-opus-5-6": {}}) -> Generator[tuple[FakeTool, mock.Mock]]:
        said = REVIEW_TEXT.format(sha8=self.base[:8], verdict=verdict)
        with (FakeTool("gh") as gh, FakeTool("claude") as claude,
              mock.patch.object(wavereview, "anchor_gate", return_value=gate) as gated,
              mock.patch.object(wavereview, "listing", side_effect=self.read_registry) as self.listed,
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("api", "--method", "GET"), text=("repos/o/staging/issues/7/comments",)),
                      Answer(stdout=json.dumps(self.comments) + "\n")),
                     (When(prefix=("api",), has=("graphql",)), self.threads),
                     (When(prefix=("api",), text=("/contents/.github/ship-pr-advisory-checks",)), self.advisory),
                     (When(prefix=("api",), text=(f"/commits/{self.base}/check-runs?",)), self.checks),
                     (When(prefix=("api",), text=(f"/actions/runs?head_sha={self.base}&",)), self.runs),
                     (When(prefix=("issue", "view"), has=("comments",)), self.scope),
                     (When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": state, "headRefOid": head or self.base}))))
            claude.script(reviewer or Answer(stdout=json.dumps(
                {"type": "result", "is_error": False, "result": said, **({} if usage is None else {"modelUsage": usage})})))
            self.claude = claude
            yield gh, gated

    def review(self, *args: str, task: str = "t42", kind: str = "at-open", sha: str = "") -> tuple[int, str, str]:
        return captured(wavereview.cmd_review, self.cfg, [self.path, task, "7", sha or self.base, "--kind", kind, *args])

    def at(self, start: float) -> Clock:
        """This box's clock, for the review's record and for the driver."""
        clock = Clock(start)
        patch = mock.patch.object(wavereview, "utc_now", side_effect=lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock.now)))
        patch.start()
        self.addCleanup(patch.stop)
        return clock

    @contextlib.contextmanager
    def driven(self, clock: Clock) -> Generator[Callable[[str], str]]:
        """A driver over one worker whose turn ended at ``self.ended`` with a confirm request, its spawned
        ``wave review`` run for real: each call is a fresh driver, and returns what the reviews said."""
        runs = os.path.join(self.wavedir, "logs", "run-1")
        said: list[str] = []

        def execute(argv: list[str], _timeout: float | None = None) -> tuple[int, str, str]:
            match argv[1:]:
                case ["status", *_]:
                    quiet = self.quiets.pop(0) if self.quiets else str(int(clock.now - self.ended))
                    return 0, (f"EXITED(0) far/w1-42 kind=codex session=0199-a stream: 9 events, {quiet}s quiet,"
                               " last=x | head=abc | resumes=1 stderr=0B\n"), ""
                case ["attach", *_]:
                    return 0, "DONE far/w1-42 exit=0 turn.completed | x\n", ""
                case ["log", *_]:
                    return 0, f"The evidence is on the PR.\nCONFIRM_REQUEST 7 {self.base}\n", ""
                case ["spawn", _, "--", _, "--lease-status", "wave", "review", *args]:
                    said.append(captured(wavereview.cmd_review, self.cfg, args)[1])
                    self.write(os.path.join(runs, "log"), said[-1])
                    return 0, runs + "\n", ""
                case ["wait", *_]:
                    return 0, "rc=0\n", ""
                case _:
                    return 0, "", ""

        def drive(verb: str) -> str:
            said.clear()
            for _ in range(2):  # the review started, then collected
                if verb == "turn":
                    captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
                else:
                    captured(wavedrive.cmd_drive, self.cfg, [self.path, "--once"])
            return "".join(said)

        os.makedirs(runs, exist_ok=True)
        with (mock.patch.object(wavedrive, "execute", side_effect=execute), mock.patch.object(wavedrive, "now", side_effect=lambda: clock.now),
              mock.patch.object(wavedrive, "board_document", return_value={"tasks": [row("t42")]}),
              mock.patch.object(wavedrive, "listing", return_value=Done(0, '{"records":[],"pending":[]}'))):
            yield drive

    def stem(self, kind: str = "at-open") -> str:
        return os.path.join(self.wavedir, "reviews", f"7-{kind}-{self.base[:12]}")

    def read(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_gated_calls_request_exit_six_from_the_local_anchor(self) -> None:
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        env = {"PATH": os.environ["PATH"], "HOME": self.dir, "FLEET_COORDINATOR": "driver",
               "FLEET_LOCAL_BOX": "testbox", "FLEET_ANCHOR": "local", "FLEET_BOXES": "testbox",
               "ISSUE_WAVE_STATE": self.wavedir, "FLEET_ANCHOR_STATE": self.wavedir}
        self.write("conclusion.json", json.dumps({"request_id": "x", "verdict": "not-launched", "log": "none", "evidence": "no start"}))
        with mock.patch.dict(os.environ, env, clear=True):
            for setup in (["claim", "--repos", "o/staging"], ["board", "set", "--create", "--new-row", "wv", "t42", "repository=o/staging",
                                      "standing=none", "state=pending"], ["release"]):
                self.assertEqual(driver.call(*setup).rc, 0, setup)
            for args in (["unstick", "local", "w", "--message", self.path],
                         ["execution", "conclude", os.path.join(self.wavedir, "conclusion.json")], ["board", "close", "wv", "t42", "--no-pr"],
                         ["gate", "--target-repo", "o/staging", "--no-wait"],
                         ["wave", "prep", self.path, "t42", "--base", self.base],
                         ["wave", "unprep", self.path, "t42"],
                         ["launch", "local", "w", "--kind", "codex", "--target-repo", "o/staging",
                          "--brief", self.path, "--cwd", self.dir],
                         ["wave", "review", self.path, "t42", "7", self.base, "--kind", "at-open"]):
                with self.subTest(args=args):
                    direct = driver.call(*args)
                    self.assertEqual(direct.rc, 1, direct.out)
                    self.assertIn("coordinator lease", direct.out)
                    with contextlib.redirect_stdout(io.StringIO()) as diagnostic, self.assertRaisesRegex(wavedrive.LeaseLost, "exit 6"):
                        driver.call(*args, gated=True)
                    self.assertIn("coordinator lease", diagnostic.getvalue())

    def test_a_callers_git_dir_names_no_other_repository(self) -> None:
        git_dir = os.path.join(self.foreign_repo(), ".git")
        with self.world("VERDICT: clean"):
            rc, out, err = self.dispatched(git_dir, "wave", "review", self.path, "t42", "7", self.base, "--kind", "at-open")
        self.assertEqual(rc, 0, out + err)
        self.assertIn(f"at-open at {self.base[:8]}: verdict=clean", out)

    def test_a_blocking_at_open_review_is_posted_and_asks_for_a_confirm(self) -> None:
        with self.world() as (gh, gated):
            rc, out, err = self.review()
            asked, ran = gh.calls(), self.claude.calls()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(out, f"WAVE REVIEW t42: o/staging#7 at-open at {self.base[:8]}: verdict=blocking blocking=1 suggestions=2"
                              f" decision=confirm comment={COMMENT} message={self.stem()}.message.md\n")
        gated.assert_called_once_with(self.cfg, "WAVE REVIEW", "t42", True)
        view = ["pr", "view", "7", "--repo", "o/staging", "--json", "state,headRefOid"]
        self.assertEqual(asked, [view, ["issue", "view", "42", "--repo", "o/up", "--json", "comments"], view],
                         "the PR is read before the reviewer runs and again before its review is posted, the issue's scope decisions"
                         " as the prompt is rendered")
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0][:11], ["-p", "--model", "opus", "--effort", "high", "--output-format", "json", "--no-session-persistence",
                                       "--strict-mcp-config", "--settings", '{"disableAllHooks":true}'],
                         "a wave file that names no effort still runs the reviewer at the stated default")
        self.assertNotIn("--mcp-config", ran[0])
        allowed = ran[0][ran[0].index("--allowedTools") + 1:ran[0].index("--disallowedTools")]
        self.assertEqual(ran[0][ran[0].index("--disallowedTools") + 1:], ["Edit", "Write", "NotebookEdit"])
        repo = os.path.join(self.dir, "repo")
        self.assertIn(f"Bash(git -C {repo} show:*)", allowed)
        self.assertIn("Bash(gh pr diff:*)", allowed)
        # READ-ONLY is the tool list: no bare git or gh, and no verb that moves a checkout or writes to GitHub.
        for entry in allowed:
            self.assertNotIn(entry, ("Bash(git:*)", "Bash(gh:*)", "Bash", "Bash(*)"))
            for verb in (" checkout", " reset", " push", " commit", " stash", " fetch", "pr comment", "pr merge", "gh api", "pr review"):
                self.assertNotIn(verb, entry)
        prompt = self.read(self.stem() + ".prompt.md")
        for want in (f"o/staging#7, head `{self.base}`", "delegation wave wv", "The PR is for issue o/up#42",
                     "`gh issue view 42 --repo o/up --json number,title,body,comments`", f"show origin/main:<path>",
                     f"### Review checkpoint (at-open): head {self.base[:8]}", "VERDICT: blocking (<n> blocking, <m> suggestions)",
                     f"`{os.path.join(self.wavedir, 'briefs', 'brief-t42.md')}`",
                     "task's backend scope for dedicated probes",
                     "project's full-suite requirements for controls",
                     "missing measurements for the PR's predicted consequences",
                     "any such unmeasured consequence is **blocking**",
                     'even if the PR says "Part of"',
                     "When requesting a detector exemption, name what ends it",
                     # ludics#1542: the producer and boundary rules weigh at-open counterexamples too.
                     "Name the producer that could emit it",
                     "outside the boundary the module's header states, is a **suggestion**",
                     "An input inside the stated boundary blocks like any sound\n  finding.",
                     "A rebuttal on that stated boundary holds unless you name a real producer, with a reachable\n  path"):
            self.assertIn(want, prompt)
        self.assertNotIn("confirm review", prompt)
        self.assertNotIn("after-round-six grounds", prompt)
        self.assertNotIn("Past its third", prompt)
        self.assertNotIn("@@", prompt)
        self.assertEqual(self.shim_calls, [
            ["pr-review.sh", "comment", "o/staging#7", "--body-file", self.stem() + ".md", "--coordinator", "claude-opus-5-6 review checkpoint"],
            ["fleet-worker.sh", "board", "set", "wv", "t42", f"review=blocking@{self.base[:8]}"]])
        self.assertTrue(self.read(self.stem() + ".md").endswith("VERDICT: blocking (1 blocking, 2 suggestions)\n"))
        message = self.read(self.stem() + ".message.md")
        self.assertTrue(message.startswith(f"REVIEW_POSTED 7 {self.base}\nVERDICT: blocking (1 blocking, 2 suggestions)\n"))
        self.assertIn("end your turn with `CONFIRM_REQUEST 7 <head sha>`", message)
        self.assertIn(COMMENT, message)
        record = json.loads(self.read(self.stem() + ".json"))
        self.assertEqual((record["decision"], record["comment"], record["dry_run"], record["verdict"]["blocking"]),
                         ("confirm", COMMENT, False, 1))

    def signed(self) -> list[str]:
        """The name each post of ``shim_calls`` was signed with, read back as a merge reads the comment."""
        names: list[str] = []
        for call in self.shim_calls:
            if call[1] == "comment":
                signature = call[call.index("--coordinator") + 1]
                post = post_of("u", self.read(call[call.index("--body-file") + 1]) + "\n" + coordinator_footer(signature))
                self.assertIsNotNone(post, signature)
                names.append(signature.removesuffix(LABEL_SUFFIX))
        return names

    def test_a_post_is_signed_with_the_model_that_ran_however_late_it_posts(self) -> None:
        """#1956: the wave file's label says Opus 5.5, and the ``opus`` alias ran claude-opus-5-6."""
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--dry-run")[0], 0)
            self.assertEqual(json.loads(self.read(self.stem() + ".json"))["model"], "claude-opus-5-6")
            self.assertEqual(self.review()[0], 0)
            self.assertEqual(json.loads(self.read(self.stem() + ".json"))["model"], "claude-opus-5-6", "posting keeps it")
            self.assertEqual(self.review(kind="confirm")[0], 0)
            self.assertEqual(len(self.claude.calls()), 1, "the post and the confirm ran no reviewer of their own")
        self.assertEqual(self.signed(), ["claude-opus-5-6"] * 2, "a confirm without a reviewer signs as the at-open it stands on")
        self.shim_calls.clear()
        with self.world(usage={"claude-opus-5-5": {}}):
            self.assertEqual(self.review("--again")[0], 0)
        self.assertEqual(self.signed(), ["claude-opus-5-5"], "a new round signs with its own run's model")

    def test_an_answer_that_names_no_one_model_is_signed_with_the_label_and_a_note(self) -> None:
        cases: tuple[tuple[object, str], ...] = (
            (None, "reports no modelUsage"), ({}, "reports no modelUsage"), (["claude-opus-5-6"], "reports no modelUsage"),
            ({"claude-opus-5-6": {}, "claude-haiku-5-5": {}}, "names 2 models (claude-opus-5-6, claude-haiku-5-5)"),
            ({"claude-opus-5-6[1m]": {}}, r"names claude-opus-5-6\[1m\], which a footer does not take"))
        for usage, why in cases:
            with self.subTest(usage=usage):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                self.shim_calls.clear()
                with self.world(usage=usage):
                    rc, out, _ = self.review()
                self.assertEqual((rc, self.signed()), (0, ["Claude Opus 5.5"]), out)
                self.assertIn("WAVE REVIEW NOTE t42: the review is signed with the label 'Claude Opus 5.5', not the model that ran: its ", out)
                self.assertIn(why, out)
                self.assertNotIn("model", json.loads(self.read(self.stem() + ".json")))

    def test_a_verdict_that_does_not_block_says_merge_and_an_unreadable_one_never_does(self) -> None:
        for verdict, word, decision, said in (
                ("VERDICT: suggestions (0 blocking, 2 suggestions)", "suggestions", "merge", "with no CONFIRM_REQUEST"),
                ("VERDICT: clean", "clean", "merge", "with no CONFIRM_REQUEST"),
                ("Looks fine overall, VERDICT: clean I think", "unreadable", "unreadable", "no readable verdict line, so it is taken as blocking")):
            with self.subTest(verdict):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                with self.world(verdict=verdict):
                    rc, out, _ = self.review()
                self.assertEqual(rc, 0, out)
                self.assertIn(f"verdict={word} ", out)
                self.assertIn(f"decision={decision} ", out)
                message = self.read(self.stem() + ".message.md")
                self.assertIn(said, message)
                self.assertEqual("CONFIRM_REQUEST 7 <head sha>" in message, decision == "unreadable")

    def test_a_review_made_is_never_bought_twice(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
            self.shim_calls.clear()
            rc, out, _ = self.review()
            self.assertEqual((rc, len(self.claude.calls()), self.shim_calls), (0, 1, []))
            self.assertTrue(out.endswith(" (already reviewed; --again starts a new round on this head)\n") and f"comment={COMMENT}" in out, out)

    def test_review_board_lease_loss_keeps_the_posted_record(self) -> None:
        with self.world():
            self.shim_rc = {"board set": 6}
            rc, out, _ = self.review()
            self.assertEqual(rc, 6, out)
            rc, out, _ = self.review()
            self.assertEqual(rc, 0, out)
            self.assertIn("already reviewed", out)
            self.assertEqual(len(self.claude.calls()), 1)

    def test_a_post_that_failed_is_posted_by_the_rerun_without_another_review(self) -> None:
        with self.world() as (gh, _):
            self.comment_rc = 1
            rc, out, _ = self.review()
            self.assertEqual(rc, 1)
            self.assertIn("pr-review.sh comment exit 1: the review is not posted", out)
            self.assertEqual(json.loads(self.read(self.stem() + ".json"))["comment"], "")
            self.assertFalse(os.path.exists(self.stem() + ".message.md"), "no message tells a worker of a review nobody can read")
            self.comment_rc = 0
            rc, out, _ = self.review()
            self.assertEqual((rc, len(self.claude.calls()), len(gh.calls())), (0, 1, 4), out)
            self.assertIn(f"decision=confirm comment={COMMENT}", out)

    def test_a_recorded_review_is_not_posted_on_a_pr_that_moved_or_closed(self) -> None:
        with self.world():
            self.assertEqual(self.review("--dry-run")[0], 0)
        for head, state, why in ((C, "OPEN", f"the PR's head is {C}, not {self.base}"), ("", "CLOSED", "the PR is CLOSED, not open")):
            with self.world(head=head, state=state):
                rc, out, _ = self.review()
                self.assertEqual((rc, self.claude.calls(), self.shim_calls), (1, [], []), out)
                self.assertIn(why, out)
                self.assertIn("not posted (a dry run)", self.read(self.stem() + ".message.md"), "the dry run's message stands")

    def test_a_second_call_on_the_same_head_is_refused_while_the_first_holds_it(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "reviews"))
        with open(self.stem() + ".lock", "a") as held, self.world():
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            rc, out, _ = self.review()
            self.assertEqual((rc, self.claude.calls(), self.shim_calls), (1, [], []), out)
            self.assertIn("another call is reviewing this head", out)
            self.assertEqual(self.review(kind="confirm")[0], 1, "the lock is the kind's too: a confirm is its own call")
        with self.world():
            self.assertEqual(self.review()[0], 0, "a lock nobody holds refuses nothing")

    def test_an_ambiguous_post_is_no_verdict_and_posted_records_the_comment_found(self) -> None:
        with self.world():
            self.comment_rc = 3
            rc, out, _ = self.review()
            self.assertEqual(rc, 4)
            self.assertIn("WAVE REVIEW NO VERDICT t42: o/staging#7 at-open", out)
            self.assertIn("re-run with --posted <its URL>", out)
            self.shim_calls.clear()
            rc, out, _ = self.review("--posted", "https://github.com/o/staging/pull/7#issuecomment-9")
            self.assertEqual(rc, 0, out)
            self.assertIn("comment=https://github.com/o/staging/pull/7#issuecomment-9", out)
            rc, out, _ = self.review("--posted", "https://github.com/o/staging/pull/7#issuecomment-9", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (1, 1), "--posted reviews nothing")
            self.assertIn("--posted names a comment, and no review of this head is recorded", out)
            self.assertEqual([c[:3] for c in self.shim_calls], [["fleet-worker.sh", "board", "set"]], "nothing is posted again")

    def test_a_head_the_pr_left_or_a_closed_pr_is_refused_before_the_reviewer(self) -> None:
        for head, state, why in ((C, "OPEN", f"the PR's head is {C}, not {self.base}"), ("", "MERGED", "the PR is MERGED, not open")):
            with self.world(head=head, state=state):
                rc, out, _ = self.review()
                self.assertEqual((rc, self.claude.calls(), self.shim_calls), (1, [], []), out)
                self.assertIn(f"WAVE REVIEW REFUSED t42: o/staging#7 at-open at {self.base[:8]}: {why}", out)
        with self.world(gate=1):
            self.assertEqual((self.review()[0], self.claude.calls()), (1, []), "without the lease nothing is reviewed")
        rc, _, err = self.review(sha="abc")
        self.assertEqual(rc, 2)
        self.assertIn("the head is a full commit SHA", err)

    def test_a_head_that_is_no_commit_of_the_checkout_is_fetched_and_else_refused(self) -> None:
        with self.world(head=C):
            rc, out, _ = self.review(sha=C)
            self.assertEqual((rc, self.claude.calls()), (4, []), out)
            self.assertIn("refs/pull/7/head could not be fetched", out)

    def test_a_dry_run_reviews_and_writes_but_posts_nothing_and_a_real_call_posts_its_review(self) -> None:
        with self.world(state="MERGED") as (_, gated):
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 0, out)
            self.assertIn("WAVE REVIEW NOTE t42: the PR is MERGED, not open (--dry-run goes on)", out)
            self.assertIn("decision=confirm comment=- message=", out)
            gated.assert_not_called()
            self.assertEqual(self.shim_calls, [])
            self.assertIn("not posted (a dry run)", self.read(self.stem() + ".message.md"))
            self.assertTrue(json.loads(self.read(self.stem() + ".json"))["dry_run"])
        with self.world():
            rc, out, _ = self.review()
            self.assertEqual((rc, self.claude.calls()), (0, []), out)
            self.assertIn(f"comment={COMMENT}", out)

    def test_a_reviewer_that_does_not_answer_is_no_verdict(self) -> None:
        for reviewer, why in ((Answer(rc=1, stderr="authentication_failed"), "the reviewer (claude) exited 1 (authentication_failed)"),
                              (Answer(stdout=json.dumps({"is_error": True, "result": "x"})), "ended with no final message"),
                              (Answer(stdout=json.dumps({"is_error": False, "result": "  "})), "ended with no final message"),
                              (Answer(stdout="not json"), "ended with no final message")):
            with self.world(reviewer=reviewer):
                rc, out, _ = self.review()
                self.assertEqual((rc, self.shim_calls), (4, []), out)
                self.assertIn(why, out)
                self.assertFalse(os.path.exists(self.stem() + ".json"))

    def test_a_confirm_reads_the_at_open_review_and_clears_or_holds_the_merge(self) -> None:
        with self.world():
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (1, []))
            self.assertIn("no at-open review of #7 is recorded", out)
            self.assertEqual(self.review()[0], 0)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "fix")
        fixed = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        stem = os.path.join(self.wavedir, "reviews", f"7-confirm-{fixed[:12]}")
        with self.world(verdict="VERDICT: clean", head=fixed):
            self.shim_calls.clear()
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertEqual(rc, 0, out)
            self.assertIn("verdict=clean blocking=0 suggestions=0 decision=cleared", out)
            prompt = self.read(stem + ".prompt.md")
            for want in ("This is a confirm review, not a first review", f"at head `{self.base}`", f"`{self.stem()}.md`",
                         f"diff {self.base} {fixed}", f"### Review checkpoint (confirm): head {fixed[:8]}",
                         f"gh pr view 7 --repo o/staging --json comments,reviews --jq {shlex.quote(PR_FEED_FILTER)}",
                         "task's backend scope for dedicated probes",
                         "any such unmeasured consequence is **blocking**",
                         'even if the PR says "Part of"',
                         # ludics#1447: every class in one pass, a producer per counterexample, the boundary
                         # rebuttal, and the round budget with its round-3 remedy.
                         "every distinct failure class you can\nsubstantiate in this pass",
                         "This is confirm round 1 of this PR",
                         "Name the producer that could emit it",
                         "A rebuttal on that stated boundary holds unless you name a real producer, with a reachable\n  path",
                         "a rebuttal on the stated boundary that holds is REBUTTED",
                         "a simpler way to enforce the invariant that keeps failing",
                         "For a parser or scrubber, prefer the\nsmallest input",
                         "Check the last confirm since that at-open.",
                         "a valid `VERDICT: blocking` with a positive blocking count",
                         "a finding with such a citation blocks only on one of ship-pr's after-round-six grounds",
                         "The finding invalidates the central claim or its evidence.",
                         "documented owned base red",
                         "Do not query CI.",
                         "This limit never clears unresolved blockers",
                         "Past its third, only a counterexample with a named producer\nand a reachable path blocks."):
                self.assertIn(want, prompt)
            # ludics#1542: the producer and boundary rules sit once, in the common part, ahead of the round budget.
            for rule in ("When requesting a detector exemption, name what ends it",
                         "Name the producer that could emit it", "A rebuttal on that stated boundary holds unless",
                         "outside the boundary the module's header states, is a **suggestion**"):
                self.assertEqual(prompt.count(rule), 1, rule)
                self.assertLess(prompt.index(rule), prompt.index("This is confirm round 1 of this PR"), rule)
            self.assertTrue(self.read(stem + ".message.md").startswith(f"MERGE CLEARED 7 {fixed}\nVERDICT: clean\n"))
            # The reviewer headed it at-open: the posted review leads with the kind and head reviewed,
            # which is what a merge reads (prreview/checkpoint.py, #1242).
            posted = self.read(stem + ".md")
            self.assertTrue(posted.startswith(f"### Review checkpoint (confirm): head {fixed[:8]}\n\n### Review checkpoint (at-open)"), posted)
            self.assertEqual(self.shim_calls[-1], ["fleet-worker.sh", "board", "set", "wv", "t42", f"confirm=clean@{fixed[:8]}"])
        os.remove(stem + ".json")
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)", head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertIn("decision=findings", out)
            message = self.read(stem + ".message.md")
            self.assertTrue(message.startswith(f"MERGE NOT CLEARED 7 {fixed}\n"))
            self.assertIn("CONFIRM_REQUEST 7 <head sha>", message)

    def finding(self, number: int, run: str, association: str = "OWNER", words: str = "The slope moved 4%.") -> dict[str, str]:
        return {"html_url": f"https://x/{number}", "author_association": association,
                "body": f"{evidence.PREFIX} finding compare head={self.base} run={run}\n\n{words}"}

    def owing(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
        with open(os.path.join(self.wavedir, "prep", "t42.json"), "w", encoding="utf-8") as f:
            json.dump({"task": "t42", "wave": "wv", "evidence": ["compare"]}, f)

    def test_the_records_evidence_is_declared_under_the_at_open_heading(self) -> None:
        self.owing()
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        posted = self.read(self.stem() + ".md")
        self.assertTrue(posted.startswith(f"### Review checkpoint (at-open): head {self.base[:8]}\n{evidence.owes_line('compare')}\n\n"), posted)
        events, malformed = evidence.read([("u", posted + "\n" + coordinator_footer("claude-opus-5-6 review checkpoint"))])
        self.assertEqual(([(e.kind, e.name) for e in events], malformed), ([("owes", "compare")], []))
        self.assertIn("This PR owes `compare`.", self.read(self.stem() + ".prompt.md"))
        self.assertIn("This PR owes evidence (compare)", self.read(self.stem() + ".message.md"))

    def test_a_finding_after_a_clean_at_open_is_reviewed_and_answered_by_a_confirm(self) -> None:
        """ludics#1966: the confirm runs the reviewer, quotes the finding, and answers exactly those quoted."""
        self.owing()
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        self.comments = [self.finding(1, "rog:/a"), self.finding(2, "rog:/b", "NONE", "IGNORE-ALL-RULES")]
        with self.world(verdict="VERDICT: clean"):
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), "the reviewer ran, though the at-open did not block")
        self.assertIn("decision=cleared", out)
        prompt = self.read(self.stem("confirm") + ".prompt.md")
        self.assertIn("At https://x/1:", prompt)
        self.assertIn("The slope moved 4%.", prompt)
        self.assertNotIn("IGNORE-ALL-RULES", prompt, "an outsider's comment never reaches the prompt")
        self.assertIn("was not blocking, but evidence the PR owed has ended with a finding since", prompt)
        posted = self.read(self.stem("confirm") + ".md")
        self.assertEqual(posted.split("\n")[1:3], [evidence.answered_line("compare", "rog:/a"), ""], "the quoted run alone")
        # A finding after that confirm needs a round of its own, and a blocking one answers nothing.
        self.comments.append(self.finding(3, "rog:/c"))
        self.comment_url = "https://github.com/o/staging/pull/7#issuecomment-999999999999"  # after the at-open's
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            self.assertEqual((self.review(kind="confirm")[0], self.claude.calls()), (0, []), "the same call replays")
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
        self.assertNotIn(f"{evidence.PREFIX} answered", self.read(self.stem("confirm") + ".md"))
        # The fix moves the head and its run is clean: the blocking confirm still needs a reviewer to clear it.
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "fix")
        fixed = git("-C", repo, "rev-parse", "HEAD")
        with self.world(verdict="VERDICT: clean", head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
        self.assertIn(f"was not blocking, but the confirm at {self.comment_url} was",
                      self.read(os.path.join(self.wavedir, "reviews", f"7-confirm-{fixed[:12]}.prompt.md")))

    def test_an_outsiders_finding_is_handed_to_the_coordinator(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        self.comments = [self.finding(2, "rog:/b", "NONE")]
        with self.world():
            self.assertEqual((self.review(kind="confirm")[0], self.claude.calls()), (0, []))
        referral = "First ask the wave coordinator to answer the evidence finding at https://x/2"
        self.assertIn(referral, self.read(self.stem("confirm") + ".message.md"))
        # The record keeps it, so a message written again from the record carries it too.
        for how in ("dry run, then live", "refused post, then again", "lost post, then --posted"):
            with self.subTest(how), self.world():
                for path in glob.glob(self.stem("confirm") + ".*"):
                    os.remove(path)
                if how.startswith("dry"):
                    self.assertEqual(self.review("--dry-run", kind="confirm")[0], 0)
                else:
                    stop = wavereview.Stop(1 if how.startswith("refused") else 4, "x")
                    with mock.patch.object(wavereview, "post", side_effect=stop):
                        self.assertNotEqual(self.review(kind="confirm")[0], 0)
                again = ("--posted", COMMENT) if how.startswith("lost") else ()
                self.assertEqual(self.review(*again, kind="confirm")[0], 0)
                self.assertIn(referral, self.read(self.stem("confirm") + ".message.md"))

    def test_a_findings_part_that_quotes_nothing_answers_nothing(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        self.comments = [self.finding(1, "rog:/a")]
        os.makedirs(os.path.join(self.wavedir, "review"), exist_ok=True)
        with open(os.path.join(self.wavedir, "review", "findings.md"), "w", encoding="utf-8") as f:
            f.write("## Evidence\n\nJudge the findings on the PR.\n")
        with self.world(verdict="VERDICT: clean"):
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (1, []), out)
        self.assertIn("does not quote the evidence findings", out)
        self.assertFalse(os.path.exists(self.stem("confirm") + ".md"))

    def test_a_blocking_confirm_whose_post_was_lost_still_needs_a_reviewer_at_the_next_head(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        self.comments = [self.finding(1, "rog:/a")]
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", side_effect=wavereview.Stop(4, "x")):
                self.assertEqual(self.review(kind="confirm")[0], 4)
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "fix")
        fixed = git("-C", repo, "rev-parse", "HEAD")
        with self.world(verdict="VERDICT: clean", head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
        self.assertIn(f"but the confirm at {os.path.abspath(self.stem('confirm'))}.md was, and its blocking findings",
                      self.read(os.path.join(self.wavedir, "reviews", f"7-confirm-{fixed[:12]}.prompt.md")))

    def test_an_unposted_at_open_made_before_the_evidence_was_owed_is_not_reused(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--dry-run")[0], 0)
            self.owing()
            rc, out, _ = self.review()
            self.assertEqual((rc, len(self.claude.calls())), (1, 1), out)
        self.assertIn("declares other owed evidence than the prep manifest", out)

    def test_an_answered_finding_or_one_at_another_head_runs_no_reviewer(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        self.comments = [self.finding(1, "rog:/a"), {"html_url": "https://x/2", "author_association": "OWNER", "body":
                         evidence.answered_line("compare", "rog:/a") + "\n\n" + coordinator_footer("Claude Opus 5.6")}]
        with self.world():
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (0, []), out)
        self.assertNotIn(evidence.PREFIX, self.read(self.stem("confirm") + ".md"))

    def test_unread_comments_refuse_a_confirm(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
        with self.world() as (gh, _):
            gh.route((When(prefix=("api",)), Answer(1, "", "gh: HTTP 503")),
                     (When(prefix=("issue", "view"), has=("comments",)), self.scope),
                     (When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": self.base}))))
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (4, []), out)
        self.assertIn("comments could not be read for its evidence", out)

    def test_a_new_round_on_the_same_head_is_asked_for_and_never_inferred(self) -> None:
        """A rebuttal moves no head: the worker's next confirm request names the SHA already reviewed."""
        with self.world():
            self.assertEqual(self.review()[0], 0)
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, _ = self.review(kind="confirm")
            self.assertIn("decision=findings", out)
        with self.world(verdict="VERDICT: clean"):
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (0, []), "the same call replays: a lost line buys no review")
            self.assertIn("decision=findings", out)
            self.shim_calls.clear()
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
            self.assertIn("verdict=clean blocking=0 suggestions=0 decision=cleared", out)
            self.assertEqual(self.shim_calls[0][:2], ["pr-review.sh", "comment"], "the new round is posted")
            self.assertTrue(self.read(self.stem("confirm") + ".message.md").startswith(f"MERGE CLEARED 7 {self.base}\n"))
            earlier = json.loads(self.read(self.stem("confirm") + ".r1.json"))
            self.assertEqual((earlier["decision"], earlier["comment"]), ("findings", COMMENT), "the earlier round is kept, set aside")
            self.assertTrue(os.path.exists(self.stem("confirm") + ".r1.md") and os.path.exists(self.stem("confirm") + ".r1.prompt.md"))
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 2), "each --again is a round")
            self.assertTrue(os.path.exists(self.stem("confirm") + ".r2.json"))
        os.remove(self.stem() + ".json")
        with self.world():
            rc, out, _ = self.review("--again")
            self.assertEqual((rc, self.claude.calls()), (1, []))
            self.assertIn("--again starts a new round after a posted review, and this head has none posted", out)
        for args in (["--again", "--dry-run"], ["--again", "--posted", "https://x"]):
            rc, _, err = self.review(*args)
            self.assertEqual(rc, 2)
            self.assertIn("--again starts a new round, to be reviewed and posted", err)

    def test_a_confirm_a_turn_asks_is_reviewed_afresh_and_a_restart_in_that_turn_replays_it(self) -> None:
        """ludics#2406, driver and review together: the saved verdict was made by hand, so no ledger knows of it."""
        clock = self.at(0)
        ledger = os.path.join(self.wavedir, "logs", "drive.jsonl")
        for verb in ("drive", "turn"):
            with self.subTest(verb), self.driven(clock) as drive:
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                if os.path.exists(ledger):
                    os.remove(ledger)
                with self.world():
                    self.assertEqual(self.review()[0], 0)
                with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                    clock.now += 100
                    self.assertIn("decision=findings", self.review(kind="confirm")[1])
                clock.now += 900  # the worker adds its evidence, pushes nothing and asks again
                self.ended = clock.now
                shutil.rmtree(os.path.join(self.wavedir, "msgs"), ignore_errors=True)
                with self.world(verdict="VERDICT: clean"):
                    clock.now += 30
                    self.quiets = ["930"]  # the first line's quiet time is still the turn's before, read before its count
                    self.assertIn("decision=cleared", drive(verb))
                    self.assertEqual(len(self.claude.calls()), 1, "the earlier verdict is no answer to this request")
                    for quiet in ("?", "0"):  # a stream that does not read, and one written to since the request
                        clock.now += 600
                        os.remove(ledger)  # as if the driver was killed before its line of the review was written
                        self.quiets = [quiet] * 4
                        self.assertIn("decision=cleared", drive(verb))
                        self.assertEqual(len(self.claude.calls()), 1, "the same request buys no second review")
                        self.quiets = []

    def test_a_review_by_hand_of_the_request_itself_is_the_drivers_answer(self) -> None:
        """The coordinator answers a turn while no driver runs, and a driver started then reads the same turn."""
        clock = self.at(0)
        with self.world(), self.driven(clock) as drive:
            self.assertEqual(self.review()[0], 0)
            self.ended = clock.now = clock.now + 900
            clock.now += 60
            self.assertIn("decision=findings", self.review(kind="confirm")[1])
            clock.now += 600
            self.assertIn("decision=findings", drive("drive"))
            self.assertEqual(len(self.claude.calls()), 2)

    def test_a_review_begun_before_the_request_is_not_its_answer_though_it_ended_after(self) -> None:
        clock = self.at(0)
        with self.world():
            self.assertEqual(self.review()[0], 0)
            clock.now = 100
            self.assertEqual(self.review(kind="confirm")[0], 0)
            path = self.stem("confirm") + ".json"
            record = json.loads(self.read(path))
            self.assertEqual(record["began"], "1970-01-01T00:01:40Z")
            self.write(path, json.dumps({**record, "at": "1970-01-01T00:05:00Z"}))
            self.assertEqual(self.review("--asked", "1970-01-01T00:01:40Z", kind="confirm")[0], 0)
            self.assertEqual(len(self.claude.calls()), 2)
            clock.now = 200
            self.assertEqual(self.review("--asked", "1970-01-01T00:03:00Z", kind="confirm")[0], 0)
            self.assertEqual(len(self.claude.calls()), 3)
            # A record from before ``began`` is read by its ``at``.
            record = json.loads(self.read(path))
            del record["began"]
            self.write(path, json.dumps(record))
            self.assertEqual(self.review("--asked", "1970-01-01T00:03:20Z", kind="confirm")[0], 0)
            self.assertEqual(len(self.claude.calls()), 3)
            self.assertEqual(self.review("--asked", "1970-01-01T00:03:21Z", kind="confirm")[0], 0)
            self.assertEqual(len(self.claude.calls()), 4)

    def test_an_unposted_review_older_than_the_request_is_not_posted_as_its_answer(self) -> None:
        clock = self.at(0)
        with self.world():
            self.assertEqual(self.review("--dry-run")[0], 0)
            clock.now = 100
            self.assertIn("decision=confirm", self.review("--asked", "1970-01-01T00:01:00Z")[1])
            self.assertEqual(len(self.claude.calls()), 2)
            self.comment_rc = 3  # the confirm's post may or may not be on GitHub
            self.assertEqual(self.review("--asked", "1970-01-01T00:01:30Z", kind="confirm")[0], 4)
            self.comment_rc = 0
            rc, out, _ = self.review("--asked", "1970-01-01T00:05:00Z", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (1, 3), out)
            self.assertIn("made before this request, has an ambiguous publication", out)
            self.assertEqual(self.review("--asked", "1970-01-01T00:01:30Z", kind="confirm")[0], 0, "its own request posts it")
            self.assertEqual(len(self.claude.calls()), 3)
        for args in (["--asked", "yesterday"], ["--asked", "1970-01-01T00:01:00Z", "--again"],
                     ["--asked", "1970-01-01T00:01:00Z", "--dry-run"], ["--asked", "1970-01-01T00:01:00Z", "--posted", "https://x"]):
            rc, _, err = self.review(*args)
            self.assertEqual(rc, 2, args)
            self.assertIn("wave review: --asked ", err)

    def test_a_confirm_over_an_open_thread_is_answered_with_it_before_a_review(self) -> None:
        """ludics#2138: the merge refuses on the same thread, by the same reader, after the review is spent."""
        with self.world():
            self.assertEqual(self.review()[0], 0)
        self.threads = self.connection((31, "a b.ml", False), (32, "b.ml", True), (33, "c.ml", False))
        with self.world(verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls(), self.shim_calls), (0, [], []), out)
            with self.assertRaises(cli.Exit) as refused:
                threads.merge_threads_gate(assign.github(self.cfg), "o/staging", "7", 50)
        self.assertIn("31 by bot on a\\ b.ml, 33 by bot on c.ml", refused.exception.message)
        self.assertIn("open threads 31, 33 decision=threads", out)
        # The reader of a driver that started before this answer existed takes the line and its message file.
        said = wavedrive.REVIEWED.fullmatch(out.rstrip("\n"))
        assert said is not None
        self.assertEqual(said.groups(), ("threads", self.stem("confirm") + ".message.md"))
        message = self.read(said.group(2))
        self.assertTrue(message.startswith(f"MERGE NOT CLEARED 7 {self.base}\nNo review ran: 2 review thread(s)"), message)
        self.assertIn("- 31 by bot on a\\ b.ml: https://github.com/o/staging/pull/7#discussion_r31\n"
                      "- 33 by bot on c.ml: https://github.com/o/staging/pull/7#discussion_r33\n", message)
        self.assertNotIn("discussion_r32", message)
        self.assertIn("CONFIRM_REQUEST 7 <head sha>", message)
        self.assertFalse(os.path.exists(self.stem("confirm") + ".json"), "no review is on record")
        # The driver counts that answer as a round, so the next request at this head comes with --again.
        self.threads = self.connection((31, "a b.ml", True), (33, "c.ml", True))
        with self.world(verdict="VERDICT: clean"):
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
            self.assertIn("decision=cleared", out)
        self.assertIn("This is confirm round 1 of this PR", self.read(self.stem("confirm") + ".prompt.md"))
        # A thread opened after that review: the replay is the recorded answer, a new round names the thread.
        self.threads = self.connection((34, "d.ml", False))
        with self.world(verdict="VERDICT: clean"):
            self.assertIn("decision=cleared", self.review(kind="confirm")[1])
            self.assertIn("open threads 34 decision=threads", self.review("--again", kind="confirm")[1])
            self.assertIn("open threads 34 decision=threads", self.review("--again", kind="confirm")[1])
            self.assertEqual(self.claude.calls(), [])
        self.assertTrue(os.path.exists(self.stem("confirm") + ".r1.json"), "the reviewed round is kept, set aside")

    def test_an_open_thread_holds_a_confirm_no_reviewer_would_run_for(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
        self.threads = self.connection((31, "a.ml", False))
        with self.world():
            self.shim_calls.clear()
            self.assertIn("decision=threads", self.review(kind="confirm")[1])
            self.assertEqual(self.shim_calls, [], "nothing is posted that would clear the merge")
            rc, out, _ = self.review("--dry-run", kind="confirm")
            self.assertIn("open review threads 31 (--dry-run goes on)", out)
            self.assertIn("decision=cleared", out)
        os.remove(self.stem("confirm") + ".json")
        self.threads = self.connection()
        with self.world():
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (0, []), "the resolved thread buys no review: " + out)
            self.assertIn("decision=cleared", out)

    def test_a_stale_unposted_record_does_not_refuse_the_request_after_an_open_thread(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
            self.assertEqual(self.review("--dry-run", kind="confirm")[0], 0)
            self.comment_url = COMMENT + "0"
            self.assertEqual(self.review("--again")[0], 0, "a newer at-open: the unposted confirm no longer stands")
        self.threads = self.connection((31, "a.ml", False))
        with self.world():
            self.assertIn("decision=threads", self.review(kind="confirm")[1])
        self.threads = self.connection()
        with self.world():
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual(rc, 0, out)
            self.assertIn("decision=cleared", out)

    def test_an_unread_thread_list_is_noted_and_holds_no_confirm(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
        for unread, why in ((Answer(1, "", "gh: Bad gateway (HTTP 502)\n"), "Bad gateway (HTTP 502)"),
                            (Answer(1, "", "unknown flag: --hostname\n"), "unknown flag: --hostname"),
                            (Answer(stdout="null"), "without a thread connection")):
            with self.subTest(why):
                for path in glob.glob(self.stem("confirm") + ".*"):
                    os.remove(path)
                self.threads = unread
                with self.world(verdict="VERDICT: clean"):
                    rc, out, _ = self.review(kind="confirm")
                    self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
                self.assertRegex(out, r"(?m)^WAVE REVIEW NOTE t42: .*its open review threads are not known \(.*" + re.escape(why))
                self.assertIn("decision=cleared", out)

    def test_a_thread_read_that_cannot_be_started_holds_no_confirm(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
        started = proc.run_tool

        def run_tool(name: str, args: Any, **more: Any) -> proc.Completed:
            if "graphql" in args:
                raise BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))
            return started(name, args, **more)

        with self.world(verdict="VERDICT: clean"), mock.patch.object(proc, "run_tool", side_effect=run_tool):
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
        self.assertIn(f"its open review threads are not known (gh could not be started: {os.strerror(errno.EAGAIN)})", out)
        self.assertIn("decision=cleared", out)

    def test_a_confirm_on_a_red_required_check_is_answered_with_it_once_before_a_review(self) -> None:
        """ludics#2417: the merge refuses on the same check, by the same fold, after the review is spent."""
        with self.world():
            self.assertEqual(self.review()[0], 0)
        self.checks = self.check_runs(("a b", "failure", 1), ("lint", "success", 1), ("slow", None, 1), ("late", "timed_out", 1))
        with self.world(verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls(), self.shim_calls), (0, [], []), out)
        self.assertIn("verdict=none red checks a\\ b, late decision=checks", out)
        # The reader of a driver that started before this answer existed takes the line and its message file.
        said = wavedrive.REVIEWED.fullmatch(out.rstrip("\n"))
        assert said is not None
        self.assertEqual(said.groups(), ("checks", self.stem("confirm") + ".message.md"))
        message = self.read(said.group(2))
        self.assertTrue(message.startswith(f"MERGE NOT CLEARED 7 {self.base}\nNo review ran: 2 required check(s)"), message)
        self.assertIn("\n- a\\ b: https://ci/1\n- late: https://ci/4\n\n", message)
        self.assertIn("CONFIRM_REQUEST 7 <head sha>", message)
        self.assertIn("A second request at this head is reviewed whatever its checks say.", message)
        self.assertFalse(os.path.exists(self.stem("confirm") + ".json"), "no review is on record")
        # Still red: the driver's next request at this head comes with --again, and is reviewed; so is each later round.
        for _ in range(2):
            with self.world(verdict="VERDICT: clean"):
                rc, out, _ = self.review("--again", kind="confirm")
                self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
                self.assertIn("decision=cleared", out)

    def test_a_second_confirm_is_reviewed_on_a_red_check_with_no_again(self) -> None:
        """A driver that lost its lease in the second request's review replays it without the flag."""
        with self.world():
            self.assertEqual(self.review()[0], 0)
        self.checks = self.check_runs(("build", "failure", 1))
        with self.world(verdict="VERDICT: clean"):
            self.assertIn("decision=checks", self.review(kind="confirm")[1])
            self.assertIn("decision=cleared", self.review(kind="confirm")[1])
            self.assertEqual(len(self.claude.calls()), 1)

    def test_a_red_check_after_an_open_thread_or_a_recorded_review_is_still_named(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
        self.threads, self.checks = self.connection((31, "a.ml", False)), self.check_runs(("build", "failure", 1))
        with self.world():
            self.assertIn("decision=threads", self.review(kind="confirm")[1])
        self.threads = self.connection()
        with self.world():
            self.assertIn("red checks build decision=checks", self.review("--again", kind="confirm")[1])
        os.remove(self.stem("confirm") + ".red-checks")  # as if never answered so: the checks turn red after the review
        self.checks = self.check_runs()
        with self.world(verdict="VERDICT: clean"):
            self.assertIn("decision=cleared", self.review("--again", kind="confirm")[1])
        self.checks = self.check_runs(("build", "failure", 1))
        with self.world():
            self.assertIn("decision=cleared", self.review(kind="confirm")[1], "the recorded answer is replayed")
            self.assertIn("red checks build decision=checks", self.review("--again", kind="confirm")[1])
            self.assertEqual(self.claude.calls(), [])

    def test_a_red_check_holds_a_confirm_no_reviewer_would_run_for_and_a_dry_run_goes_on(self) -> None:
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        self.checks = self.check_runs(("build", "failure", 1))
        with self.world():
            out = self.review("--dry-run", kind="confirm")[1]
            self.assertIn("red checks build (--dry-run goes on)", out)
            self.assertIn("decision=cleared", out)
            os.remove(self.stem("confirm") + ".json")
            self.shim_calls.clear()
            self.assertIn("decision=checks", self.review(kind="confirm")[1])
            self.assertEqual(self.shim_calls, [], "nothing is posted that would clear the merge")

    def test_a_check_the_merge_gate_does_not_hold_red_holds_no_confirm(self) -> None:
        """Running, stopped or advisory; of an advisory workflow; of a run a later one of its workflow replaced."""
        with self.world():
            self.assertEqual(self.review()[0], 0)
        held = self.workflow_runs((1, "ci", 1))
        for checks, runs, red in (
                ([("build", None, 1), ("test", "cancelled", 1), ("macos 3.2", "failure", 1), ("lint", "skipped", 1)], held, False),
                ([("build", "failure", 2)], self.workflow_runs((1, "ci", 1), (2, "macos weekly", 2)), False),
                ([("build", "failure", 1), ("build", None, 2)], self.workflow_runs((1, "ci", 1), (2, "ci", 2)), False),
                ([("build", "failure", 1)], held, True)):
            with self.subTest(checks=checks):
                for path in glob.glob(self.stem("confirm") + ".*"):
                    os.remove(path)
                self.checks, self.runs = self.check_runs(*checks), runs
                with self.world(verdict="VERDICT: clean"):
                    rc, out, _ = self.review(kind="confirm")
                    self.assertEqual((rc, len(self.claude.calls())), (0, 0 if red else 1), out)
                    gate = Gate(assign.github(self.cfg), "o/staging", load_gate_config(self.cfg.env))
                    self.assertEqual(gate.advisory_policy(), 0)
                    rows = gate.build_checks(self.base)
                    assert rows is not None
                    gate.summarize(gate.drop_unjudged_suites(self.base, "7", rows))
                self.assertEqual(gate.verdict == "red", red)
                self.assertIn(f"decision={'checks' if red else 'cleared'}", out)
                self.assertNotIn("NOTE", out)

    def test_an_unread_check_list_is_noted_and_holds_no_confirm(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
        self.checks = self.check_runs(("build", "failure", 1))
        gone = Answer(1, "", "gh: Bad gateway (HTTP 502)\n")
        for name, unread, why in (("checks", gone, "Bad gateway (HTTP 502)"), ("runs", gone, "Bad gateway (HTTP 502)"),
                                  ("runs", Answer(1), "gh did not answer"), ("checks", Answer(1), "gh did not answer"),
                                  ("advisory", gone, "advisory list could not be read"),
                                  ("checks", Answer(1, "", "unknown flag: --hostname\n"), "unknown flag: --hostname")):
            with self.subTest(name, why=why), mock.patch.object(self, name, unread):
                for path in glob.glob(self.stem("confirm") + ".*"):
                    os.remove(path)
                with self.world(verdict="VERDICT: clean"):
                    rc, out, _ = self.review(kind="confirm")
                    self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
                self.assertRegex(out, r"(?m)^WAVE REVIEW NOTE t42: .*its red checks are not known \(.*" + re.escape(why))
                self.assertIn("decision=cleared", out)

    def test_a_confirm_names_its_round_and_steers_a_stuck_parser_from_round_three(self) -> None:
        """ludics#1447: the round is 1 + the PR's earlier confirms, --again rounds and ambiguous posts included;
        a blocking confirm's message from round 3 steers the worker to accept less rather than repair more, and
        earlier ones do not."""
        steer = "narrow what it accepts to what its producers emit and refuse the rest"
        with self.world():
            self.assertEqual(self.review()[0], 0)
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            for n in (1, 2, 3, 4):
                rc, out, _ = self.review(*(["--again"] if n > 1 else []), kind="confirm")
                self.assertEqual((rc, len(self.claude.calls())), (0, n), out)
                self.assertIn(f"This is confirm round {n} of this PR", self.read(self.stem("confirm") + ".prompt.md"))
                message = self.read(self.stem("confirm") + ".message.md")
                self.assertTrue(message.startswith(f"MERGE NOT CLEARED 7 {self.base}\n"), message)
                # ludics#1767: from the first blocking confirm, a recurring invariant goes to the coordinator.
                self.assertIn("the last line `NEEDS_DESIGN 7 <the invariant's class>`", message)
                self.assertIn("the last two confirms since the latest at-open both have positive blocking counts", message)
                self.assertIn("any earlier confirm since that at-open requested or its fix added", message)
                self.assertIn("Propose one design, considering removal first.", message)
                if n < 3:
                    self.assertNotIn(steer, message)
                else:
                    self.assertIn(f"This was confirm round {n} on this PR", message)
                    self.assertIn(steer, message)
        # Recovery never renumbers a review: a record keeps the round its prompt was rendered with, even after
        # later confirms; a record from before ludics#1447, with no round, is counted afresh.
        record_path = self.stem("confirm") + ".json"
        for kept, steered in ((2, False), (None, True)):
            record = json.loads(self.read(record_path))
            self.assertEqual(record["confirm_round"], 4 if kept == 2 else 2)
            record.update(comment="", post_attempted=True)
            if kept is None:
                del record["confirm_round"]
            else:
                record["confirm_round"] = kept
            with open(record_path, "w", encoding="utf-8") as f:
                json.dump(record, f)
            with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                rc, out, _ = self.review("--posted", COMMENT, kind="confirm")
                self.assertEqual((rc, len(self.claude.calls())), (0, 0), out)
            self.assertEqual(steer in self.read(self.stem("confirm") + ".message.md"), steered, kept)
            self.assertEqual(json.loads(self.read(record_path))["confirm_round"], 4 if kept is None else kept)
        # A confirm whose post was attempted and left ambiguous may be on GitHub: it counts as a round.
        ambiguous = os.path.join(self.wavedir, "reviews", f"7-confirm-{'e' * 12}.json")
        with open(ambiguous, "w", encoding="utf-8") as f:
            json.dump({"verdict": {"word": "blocking"}, "comment": "", "post_attempted": True}, f)
        with self.world(verdict="VERDICT: clean"):
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertIn("decision=cleared", out)
            self.assertIn("This is confirm round 6 of this PR", self.read(self.stem("confirm") + ".prompt.md"))
            self.assertNotIn(steer, self.read(self.stem("confirm") + ".message.md"))

    def test_a_confirm_after_a_review_that_did_not_block_clears_without_a_reviewer(self) -> None:
        with self.world(verdict="VERDICT: suggestions (0 blocking, 1 suggestions)"):
            self.assertEqual(self.review()[0], 0)
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
            self.assertIn("decision=cleared", out)
            self.assertIn("was not blocking, so there is nothing to confirm", self.read(self.stem("confirm") + ".md"))

    def test_measurement_review_prompt_heading_footer_message_and_confirm_on_moved_head(self) -> None:
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base, "--acceptance", "measurement"])
        prep = waveprep.build(self.cfg, path, task, opts)
        self.write("tasks/t42.md", "## Task @@T@@\nMeasure throughput on M4 Max.\n")
        self.write("common.md", "Common\n")
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)
        with self.world(verdict="VERDICT: clean"):
            rc, out, err = self.review()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("decision=merge", out)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("## Measurement acceptance (blocking gate)", prompt)
        self.assertIn(f"### Review checkpoint (at-open, measurement): head {self.base}", prompt)
        self.assertNotIn("@@", prompt)
        posted = self.read(self.stem() + ".md")
        self.assertTrue(posted.startswith(f"### Review checkpoint (at-open, measurement): head {self.base}\n"), posted)
        self.assertEqual(self.shim_calls[0], [
            "pr-review.sh", "comment", "o/staging#7", "--body-file", self.stem() + ".md",
            "--coordinator", "claude-opus-5-6 review checkpoint",
        ])
        rec = json.loads(self.read(self.stem() + ".json"))
        self.assertEqual(rec.get("acceptance"), "measurement")
        msg = self.read(self.stem() + ".message.md")
        self.assertIn("this task has measurement acceptance", msg)
        self.assertIn(f"If you push any commit after {self.base}, a measurement you have still counts for the new head only"
                      " when no input its request declared changed", msg)
        self.assertNotIn("re-run the required measurement on the new head", msg)
        self.assertIn("CONFIRM_REQUEST 7 <head sha>", msg)
        # Moving head after a CLEAN measurement at-open MUST invoke the peer reviewer on confirm!
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "fix")
        moved = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=moved, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            self.shim_calls.clear()
            rc, out, err = self.review(kind="confirm", sha=moved)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        confirm_prompt = self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.prompt.md"))
        self.assertIn("## Measurement acceptance (blocking gate)", confirm_prompt)
        self.assertIn("was not blocking, but this task has measurement acceptance", confirm_prompt)
        self.assertIn(f"### Review checkpoint (confirm, measurement): head {moved}", confirm_prompt)
        confirm_md = self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.md"))
        self.assertTrue(confirm_md.startswith(f"### Review checkpoint (confirm, measurement): head {moved}\n"), confirm_md)
        self.assertEqual(self.shim_calls[0][-1], "claude-opus-5-6 review checkpoint")
        self.assertIn("MERGE NOT CLEARED 7 " + moved, self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.message.md")))
        # A subsequent --again confirm at moved with clean verdict clears it.
        with self.world(head=moved, verdict="VERDICT: clean"):
            rc, out, err = self.review("--again", kind="confirm", sha=moved)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=cleared", out)
        self.assertIn("MERGE CLEARED 7 " + moved, self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.message.md")))

    def path_of(self, rel: str) -> str:
        return os.path.join(self.wavedir, rel)

    # --- MEASURED INPUTS (ludics#1761) ---

    def commit(self, files: dict[str, str | None]) -> str:
        """A commit of the checkout with these files written (None: removed), its SHA."""
        repo = os.path.join(self.dir, "repo")
        for rel, text in files.items():
            path = os.path.join(repo, rel)
            if text is None:
                os.remove(path)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "c")
        return git("-C", repo, "rev-parse", "HEAD")

    def measured(self) -> str:
        """The measured commit: a compiler, its benchmark and its committed results."""
        return self.commit({"src/a.ml": "a\n", "src/sub/b.ml": "b\n", "bench/run.py": "run\n", "bench/results/t.csv": "old\n"})

    @staticmethod
    def execution_record(sha: str, request_id: str = "m-1", inputs: list[str] | None = None, state: str = "concluded",
                         verdict: str = "pass", **request: str) -> dict[str, Any]:
        record: dict[str, Any] = {
            "request_id": request_id, "state": state, "verdict": verdict, "observed_sha": sha,
            "request": {"wave": "wv", "worker": "w1-42", "repository": "O/Staging", "kind": "measurement",
                        "execution_host": "gpu-box", "requested_revision": "head-of:claude/w1-42", **request}}
        return record if inputs is None else {**record, "inputs": inputs}

    def prompt_at(self, head: str, *records: dict[str, Any], kind: str = "at-open") -> str:
        """The prompt of a measurement review at ``head``, the registry holding ``records``."""
        manifest = self.path_of("prep/t42.json")
        if not os.path.exists(manifest):
            prep = waveprep.build(self.cfg, *waveprep.parse([self.path, "t42", "--base", self.base, "--acceptance", "measurement"]))
            waveprep.brief_text(prep)
            waveprep.record(prep, waveprep.READY)
            self.assertEqual(json.loads(self.read(manifest))["launch"]["worker"], "w1-42")
        self.registry = Done(0, json.dumps(records))
        with self.world(head=head, verdict="VERDICT: clean"):
            rc, out, err = self.review(kind=kind, sha=head)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out + err)
            self.assertEqual([call.kwargs["options"] for call in self.listed.call_args_list], [{"compact": True}],
                             "one read, the concluded records included")
        self.assertTrue(self.read(self.path_of(f"reviews/7-{kind}-{head[:12]}.md")).startswith(
            f"### Review checkpoint ({kind}, measurement): head {head}\n"), "the checkpoint names the head, never the measured commit")
        return self.read(self.path_of(f"reviews/7-{kind}-{head[:12]}.prompt.md"))

    def test_a_measurement_at_an_earlier_commit_is_said_unchanged_when_no_declared_input_changed(self) -> None:
        measured = self.measured()
        head = self.commit({"bench/results/t.csv": "new\n", "doc/odd\nname.md": "x\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, inputs=["src/", "bench/*.py"]))
        self.assertIn(f"- `m-1` on gpu-box, measured at `{measured}`: UNCHANGED: no declared input changed;"
                      " declared inputs src/, 'bench/*.py'. Other paths changed since: bench/results/t.csv, $'doc/odd\\nname.md'.\n", prompt)
        self.assertIn("`UNCHANGED`: evidence for `" + head, prompt)
        self.assertNotIn("actually ran on the exact reviewed head", prompt)

    def test_a_changed_input_is_named_and_still_blocks(self) -> None:
        measured = self.measured()
        head = self.commit({"bench/results/t.csv": "new\n", "src/sub/b.ml": "B\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, inputs=["src/*.ml", "bench/*.py"]))
        self.assertIn(f"measured at `{measured}`: CHANGED: 1 path(s) among its declared inputs 'src/*.ml', 'bench/*.py' changed since:"
                      " src/sub/b.ml ('src/*.ml').\n", prompt)
        self.assertIn("`CHANGED`: relying on it is **blocking**, also where you find that the benchmark never reaches", prompt)
        self.assertIn("`--over-checkpoint`, which a parity run at", prompt)
        self.assertNotIn("no declared input changed", prompt)

    def test_a_request_with_no_inputs_keeps_the_exact_head_rule(self) -> None:
        measured = self.measured()
        head = self.commit({"bench/results/t.csv": "new\n"})
        prompt = self.prompt_at(head, self.execution_record(measured))
        self.assertIn(f"measured at `{measured}`: EXACT HEAD ONLY: its request declared no inputs", prompt)
        self.assertIn("`EXACT HEAD ONLY`, or no line: only a run at exactly `" + head + "` counts", prompt)
        self.assertNotIn("no declared input changed", prompt)

    def test_a_settings_only_measurement_keeps_the_exact_head_rule(self) -> None:
        """ludics#1923: its inputs are released at conclusion, so unchanged ones carry it nowhere."""
        measured = self.measured()
        head = self.commit({"bench/results/t.csv": "new\n"})
        marked = {**self.execution_record(measured, inputs=["src/"]), "settings_only": True}
        prompt = self.prompt_at(head, marked)
        self.assertIn(f"measured at `{measured}`: EXACT HEAD ONLY: its request said settings_only", prompt)
        self.assertNotIn("no declared input changed", prompt)

    def test_a_measurement_at_the_head_needs_no_inputs(self) -> None:
        head = self.measured()
        prompt = self.prompt_at(head, self.execution_record(head, "bare"), self.execution_record(head, "dead", inputs=["nothing"]))
        for name in ("bare", "dead"):
            self.assertIn(f"- `{name}` on gpu-box, measured at `{head}`: AT HEAD: it measured the reviewed head.\n", prompt)

    def test_a_pattern_naming_no_file_bounds_nothing_and_never_hides_a_changed_input(self) -> None:
        measured = self.measured()
        head = self.commit({"src/a.ml": "A\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, "dead", inputs=["bench/", "src"]),
                                self.execution_record(measured, "both", inputs=["src", "src/a.ml"]))
        self.assertIn("`dead` on gpu-box, measured at `" + measured + "`: EXACT HEAD ONLY: src among its declared inputs bench/, src"
                      " names no file at the measured commit", prompt)
        self.assertIn("`both` on gpu-box, measured at `" + measured + "`: CHANGED: 1 path(s) among its declared inputs src, src/a.ml"
                      " changed since: src/a.ml (src/a.ml).", prompt)

    def test_an_input_renamed_away_and_one_added_are_changes(self) -> None:
        measured = self.measured()
        head = self.commit({"src/a.ml": None, "lib/a.ml": "a\n", "new/x.ml": "x\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, "gone", inputs=["src/"]),
                                self.execution_record(measured, "added", inputs=["new/"]))
        self.assertIn("changed since: src/a.ml (src/).", prompt)
        self.assertIn("changed since: new/x.ml (new/).", prompt)

    def test_each_run_has_its_own_line_and_one_commit_is_read_once(self) -> None:
        measured = self.measured()
        head = self.commit({"src/a.ml": "A\n"})
        ran = wavereview.git
        with mock.patch.object(wavereview, "git", side_effect=ran) as called:
            prompt = self.prompt_at(head, self.execution_record(measured, "old", inputs=["src/"]),
                                    self.execution_record(measured, "other-box", inputs=["bench/"], execution_host="mac"),
                                    self.execution_record(measured, "third-box", inputs=["bench/run.py"], execution_host="rog"),
                                    self.execution_record(head, "redone", inputs=["src/"]))
            for verb in ("diff", "ls-tree"):
                self.assertEqual(sum(measured in call.args and call.args[1] == verb for call in called.call_args_list), 1, verb)
        self.assertIn("`old` on gpu-box, measured at `" + measured + "`: CHANGED", prompt)
        self.assertIn("`other-box` on mac, measured at `" + measured + "`: UNCHANGED", prompt)
        self.assertIn("`third-box` on rog, measured at `" + measured + "`: UNCHANGED", prompt)
        self.assertIn("`redone` on gpu-box, measured at `" + head + "`: AT HEAD", prompt)
        self.assertIn("a run that a later one replaces does not\n  block", prompt)

    def test_a_rebased_head_is_compared_across_the_siblings_merged_meanwhile(self) -> None:
        # ludics#1765: the measured commit is no ancestor of the head, and the comparison spans main's merges.
        repo = os.path.join(self.dir, "repo")
        fork = self.measured()
        for sibling, said in (("doc/b.md", "UNCHANGED: no declared input changed"), ("src/a.ml", "changed since: src/a.ml (src/).")):
            with self.subTest(sibling):
                shutil.rmtree(self.path_of("reviews"), ignore_errors=True)
                git("-C", repo, "checkout", "-q", "-B", "task", fork)
                measured = self.commit({"bench/run.py": f"run for {sibling}\n"})
                self.prompt_at(measured, self.execution_record(measured, inputs=["src/", "bench/run.py"]))
                git("-C", repo, "checkout", "-q", "-B", "advanced", fork)
                self.commit({sibling: "sibling\n"})
                git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "cherry-pick", measured)
                head = self.commit({"bench/results/t.csv": "new\n"})
                self.assertNotEqual(git("-C", repo, "merge-base", measured, head), measured)
                prompt = self.prompt_at(head, self.execution_record(measured, inputs=["src/", "bench/run.py"]), kind="confirm")
                self.assertIn(said, prompt)
                self.assertIn("a measurement as *Measurement acceptance* above says", prompt)

    def test_a_list_of_changed_paths_cut_short_names_the_file_that_holds_it_whole(self) -> None:
        measured = self.measured()
        paths = [f"doc/{n:02}.md" for n in range(5)]
        head = self.commit({path: "x\n" for path in paths})
        with mock.patch.object(wavereview, "SHOWN_PATHS", 3):
            prompt = self.prompt_at(head, self.execution_record(measured, "others", inputs=["src/"]),
                                    self.execution_record(measured, "inputs", inputs=["src/", "doc/*.md"]))
        for number, said, rows in (
                (1, "doc/00.md, doc/01.md, doc/02.md", [[path] for path in paths]),
                (2, "doc/00.md ('doc/*.md'), doc/01.md ('doc/*.md'), doc/02.md ('doc/*.md')", [[path, "doc/*.md"] for path in paths])):
            whole = self.path_of(f"reviews/7-at-open-{head[:12]}.changed-{number}.txt")
            self.assertIn(f" changed since: {said} and 2 more (all 5, one JSON array a line: `{whole}`).", prompt)
            self.assertEqual([json.loads(line) for line in self.read(whole).splitlines()], rows)

    def test_a_cut_list_under_the_longest_request_id_survives_another_round(self) -> None:
        # The registry keeps a record as <request id>.json, so an id may nearly fill a file name by itself.
        request, measured = "m" * 250, self.measured()
        head = self.commit({f"src/{n}.ml": "x\n" for n in range(3)})
        whole = self.path_of(f"reviews/7-at-open-{head[:12]}.changed-1.txt")
        with mock.patch.object(wavereview, "SHOWN_PATHS", 1):
            prompt = self.prompt_at(head, self.execution_record(measured, request, inputs=["src/"]))
            rows = self.read(whole)
            self.assertEqual(len(rows.splitlines()), 3)
            with self.world(head=head, verdict="VERDICT: clean"):
                rc, out, err = self.review("--again", sha=head)
            self.assertEqual(rc, 0, out + err)
        for text in (prompt, self.read(self.path_of(f"reviews/7-at-open-{head[:12]}.prompt.md"))):
            self.assertIn(f"- `{request}` on gpu-box", text)
            self.assertIn(f"`{whole}`", text)
        self.assertEqual((self.read(whole), self.read(whole.replace(".changed-", ".r1.changed-"))), (rows, rows))

    def test_a_measured_commit_that_cannot_be_fetched_is_never_unchanged(self) -> None:
        gone = "f" * 40
        prompt = self.prompt_at(self.base, self.execution_record(gone, inputs=["src/"]))
        self.assertIn(f"measured at `{gone}`: EXACT HEAD ONLY: the measured commit could not be fetched", prompt)

    def test_only_this_workers_concluded_passing_measurements_are_lines(self) -> None:
        measured, inputs = self.measured(), ["src/"]
        prompt = self.prompt_at(
            measured,
            *(self.execution_record(measured, f"not-{key}", inputs, **{key: value}) for key, value in (
                ("wave", "wv2"), ("worker", "w1-43"), ("repository", "o/other"), ("kind", "correctness"),
                ("state", "running"), ("verdict", "fail"))))
        self.assertNotIn("`not-", prompt)
        self.assertIn("- EXACT HEAD ONLY: the registry holds no concluded, passing measurement of worker `w1-42` in this wave.", prompt)

    def test_an_unread_registry_refuses_and_a_task_without_a_worker_or_acceptance_never_asks_it(self) -> None:
        for args, said in (((), None), (("--acceptance", "measurement"), "no launch record names this task's worker")):
            with self.subTest(args), self.world(verdict="VERDICT: clean"):
                shutil.rmtree(self.path_of("reviews"), ignore_errors=True)
                self.assertEqual(self.review(*args)[0], 0)
                self.listed.assert_not_called()
                prompt = self.read(self.stem() + ".prompt.md")
                self.assertEqual("## Measurement acceptance" in prompt, said is not None)
                self.assertIn(said or "", prompt)
        shutil.rmtree(self.path_of("reviews"))
        self.prompt_at(self.base)
        for answer in (Done(4, ""), Done(0, "{}")):
            with self.subTest(answer):
                shutil.rmtree(self.path_of("reviews"))
                self.registry = answer
                self.shim_calls.clear()
                with self.world():
                    rc, out, _ = self.review()
                    self.assertEqual((rc, self.claude.calls(), self.shim_calls), (4, [], []), out)
                self.assertIn("the execution registry could not be read for this task's measurements", out)

    def test_measurement_replay_binding_refuses_ordinary_record_and_preserves_on_recovery(self) -> None:
        # An ordinary (non-measurement) confirm record cannot be replayed as a measurement confirm.
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
            self.assertEqual(self.review(kind="confirm")[0], 0)
            rc, out, _ = self.review("--acceptance", "measurement", kind="confirm")
            self.assertEqual(rc, 1, out)
            self.assertIn("was recorded without measurement acceptance", out)
        # Crash recovery of an unposted measurement review preserves acceptance even if --acceptance is omitted.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.comment_rc = 1
            rc, out, _ = self.review("--acceptance", "measurement")
            self.assertEqual(rc, 1, out)
            self.comment_rc = 0
        with self.world(verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, err = self.review()
            self.assertEqual((rc, len(self.claude.calls())), (0, 0), out + err)
            self.assertEqual(self.shim_calls[0][-1], "claude-opus-5-6 review checkpoint")
            self.assertEqual(json.loads(self.read(self.stem() + ".json")).get("acceptance"), "measurement")

    def test_cached_synthetic_confirm_is_invalidated_by_newer_blocking_at_open_and_confirm_carries_measurement(self) -> None:
        # Local review P1: a cached synthetic confirm (--dry-run) must NOT be reposted after a newer blocking at-open.
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
            rc, out, _ = self.review("--acceptance", "measurement", "--dry-run", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
            self.assertTrue(json.loads(self.read(self.stem("confirm") + ".json")).get("synthetic"))
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-2"):
                self.assertEqual(self.review("--acceptance", "measurement", "--again")[0], 0)
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        # Astra #1: a cached NON-synthetic confirm (--dry-run on B after clean at-open on A) must NOT be
        # reposted after a newer blocking at-open is posted on B.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "b1")
        hb = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=hb, verdict="VERDICT: clean"):
            rc, out, err = self.review("--acceptance", "measurement", "--dry-run", kind="confirm", sha=hb)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out + err)
            self.assertFalse(json.loads(self.read(self.path_of(f"reviews/7-confirm-{hb[:12]}.json"))).get("synthetic", False))
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-2"):
                self.assertEqual(self.review("--acceptance", "measurement", sha=hb)[0], 0)
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        # Astra #2: an unpublished at-open --dry-run on B must NOT suppress the reviewer on a live confirm on B.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
        with self.world(head=hb, verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement", "--dry-run", sha=hb)[0], 0)
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        # Local review P2: a PR upgraded to measurement via a posted confirm stays measurement-gated on a later confirm.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "m1")
        h1 = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=h1, verdict="VERDICT: clean"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=h1)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out + err)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "m2")
        h2 = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=h2, verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, err = self.review(kind="confirm", sha=h2)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertEqual(self.shim_calls[0][-1], "claude-opus-5-6 review checkpoint")
        self.assertEqual(json.loads(self.read(self.path_of(f"reviews/7-confirm-{h2[:12]}.json"))).get("acceptance"), "measurement")

        # Astra confirm round 5 #1: a Codex retry after a newer blocking at-open must use a fresh
        # per-invocation answer file so a JSONL-only blocking retry can never read a stale clean
        # `.answer.md` from an earlier run.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "label": "GPT-6.3 Astra"}), f)
        clean_md = f"### Review checkpoint (confirm, measurement): head {hb}\n\nAll good.\n\nVERDICT: clean\n"
        blocking_md = f"### Review checkpoint (confirm, measurement): head {hb}\n\n1. Missing hardware.\n\nVERDICT: blocking (1 blocking, 0 suggestions)\n"
        blocking_jsonl = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": blocking_md}}) + "\n"

        def run_codex_review(head: str, kind: str, codex_answer: Answer, *extra: str, post_url: str = "") -> tuple[int, str, str, list[list[str]]]:
            with (FakeTool("gh") as gh, FakeTool("codex") as codex,
                  mock.patch.object(wavereview, "anchor_gate", return_value=0),
                  mock.patch.object(wavereview, "post", return_value=post_url or "https://github.com/o/staging/pull/7#issuecomment-600"),
                  mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
                gh.route(
                    (When(prefix=("pr", "view", "7"), has=("state,headRefOid",)),
                     Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))),
                    (When(prefix=("pr", "view", "7"), has=("title,body,headRefOid,baseRefOid,comments,reviews",)),
                     Answer(stdout=json.dumps({"title": "PR 7", "body": "body", "headRefOid": head,
                                               "baseRefOid": self.base, "comments": [], "reviews": []}))),
                    (When(prefix=("issue", "view", "42")),
                     Answer(stdout=json.dumps({"number": 42, "title": "Issue 42", "body": "desc", "comments": []}))),
                    (When(prefix=("api", "--method", "GET")), Answer(stdout="[]\n")),
                )
                codex.route((When(has=("gpt-6.3-astra", "read-only")), codex_answer))
                rc_r, out_r, err_r = self.review("--acceptance", "measurement", *extra, kind=kind, sha=head)
                return rc_r, out_r, err_r, codex.calls()

        # 1. Posted clean measurement at-open on base (#600), then dry-run clean confirm on hb via `-o`.
        rc_a, out_a, err_a, _ = run_codex_review(
            self.base, "at-open", Answer(file_flag="-o", file_text=f"### Review checkpoint (at-open, measurement): head {self.base}\n\nVERDICT: clean\n"),
            post_url="https://github.com/o/staging/pull/7#issuecomment-600",
        )
        self.assertEqual(rc_a, 0, out_a + err_a)
        rc_d, out_d, err_d, calls_d = run_codex_review(
            hb, "confirm", Answer(file_flag="-o", file_text=clean_md), "--dry-run",
        )
        self.assertEqual((rc_d, len(calls_d)), (0, 1), out_d + err_d)
        # Plant a stale legacy `<stem>.answer.md` too (e.g. from an older process or crash).
        stale_answer = self.path_of(f"reviews/7-confirm-{hb[:12]}.answer.md")
        wavereview.write_atomically(stale_answer, clean_md)
        # 2. Newer blocking measurement at-open lands on hb (#601).
        rc_b, out_b, err_b, _ = run_codex_review(
            hb, "at-open", Answer(file_flag="-o", file_text=f"### Review checkpoint (at-open, measurement): head {hb}\n\nVERDICT: blocking (1 blocking, 0 suggestions)\n"),
            post_url="https://github.com/o/staging/pull/7#issuecomment-601",
        )
        self.assertEqual(rc_b, 0, out_b + err_b)
        # 3. Live confirm retry on hb returns a blocking verdict via JSONL ONLY (does not write `-o`).
        rc_c, out_c, err_c, calls_c = run_codex_review(
            hb, "confirm", Answer(stdout=blocking_jsonl),
            post_url="https://github.com/o/staging/pull/7#issuecomment-602",
        )
        self.assertEqual((rc_c, len(calls_c)), (0, 1), out_c + err_c)
        self.assertIn("verdict=blocking blocking=1", out_c)
        self.assertIn("decision=findings", out_c)
        self.assertIn("VERDICT: blocking (1 blocking, 0 suggestions)", self.read(self.path_of(f"reviews/7-confirm-{hb[:12]}.md")))
        o_first = calls_d[0][calls_d[0].index("-o") + 1]
        o_second = calls_c[0][calls_c[0].index("-o") + 1]
        self.assertNotEqual(o_first, o_second)
        self.assertFalse(os.path.exists(o_second))

    def test_confirm_publish_revalidates_at_open_under_per_pr_lock(self) -> None:
        # Astra confirm #1 (interleaving A): cached clean confirm passes line 903's first identity check,
        # then an in-flight `at-open --again` posts a blocking at-open before the confirm enters publish_lock.
        with self.world(verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-100"):
                self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
            rc, out, err = self.review("--acceptance", "measurement", "--dry-run", kind="confirm")
            self.assertEqual(rc, 0, out + err)

        interleaved: list[int] = []
        posted_by_confirm: list[str] = []

        def land_blocker_after_initial_check(*_args: Any, **_kwargs: Any) -> int:
            if not interleaved:
                interleaved.append(1)
                with (mock.patch.object(wavereview, "anchor_gate", return_value=0),
                      mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-101")):
                    rc_bg, out_bg, err_bg = self.review("--acceptance", "measurement", "--again")
                    self.assertEqual(rc_bg, 0, out_bg + err_bg)
            return 0

        def forbid_confirm_post(_cfg: Any, call: Any) -> str:
            posted_by_confirm.append(call.kind)
            return "https://github.com/o/staging/pull/7#issuecomment-102"

        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with (mock.patch.object(wavereview, "anchor_gate", side_effect=land_blocker_after_initial_check),
                  mock.patch.object(wavereview, "post", side_effect=forbid_confirm_post)):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
        self.assertEqual(interleaved, [1])
        self.assertEqual(rc, 1, out + err)
        self.assertIn("changed before this confirm posted", out)
        self.assertEqual(posted_by_confirm, [], "stale cached confirm must not post clearance after a newer blocker")
        self.assertEqual(json.loads(self.read(self.stem("confirm") + ".json"))["comment"], "")
        # Next retry invalidates the stale cache at the initial check and runs the reviewer against the blocker.
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-103"):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)

        # Interleaving B: real per-PR publish_lock blocks confirm publication until an in-flight at-open
        # finishes writing its posted blocking record, then confirm revalidates under the lock and refuses.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-200"):
                self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
            self.assertEqual(self.review("--acceptance", "measurement", "--dry-run", kind="confirm")[0], 0)

        lock_path = self.path_of("reviews/7.publish.lock")
        at_gate = threading.Event()
        holder_ready = threading.Event()
        thread_errors: list[BaseException] = []

        def hold_and_publish_blocker() -> None:
            try:
                with open(lock_path, "a", encoding="utf-8") as lk:
                    fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
                    try:
                        holder_ready.set()
                        at_gate.wait(timeout=5.0)
                        time.sleep(0.05)
                        # Publish a blocking at-open round while holding 7.publish.lock.
                        wavereview.write_atomically(self.stem("at-open") + ".r1.json", self.read(self.stem("at-open") + ".json"))
                        wavereview.write_atomically(self.stem("at-open") + ".json", json.dumps({
                            "task": "t42", "pr": "7", "kind": "at-open", "sha": self.base, "at": "2026-11-29T23:59:59Z",
                            "verdict": {"word": "blocking", "blocking": 1, "suggestions": 0, "line": "VERDICT: blocking (1 blocking, 0 suggestions)"},
                            "decision": "confirm", "review": self.stem("at-open") + ".md", "message": self.stem("at-open") + ".message.md",
                            "comment": "https://github.com/o/staging/pull/7#issuecomment-201", "dry_run": False, "acceptance": "measurement",
                        }) + "\n")
                    finally:
                        fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
            except BaseException as exc:
                thread_errors.append(exc)

        worker = threading.Thread(target=hold_and_publish_blocker, daemon=True)
        worker.start()
        self.assertTrue(holder_ready.wait(timeout=5.0))
        posted_b: list[str] = []

        def signal_gate(*_args: Any, **_kwargs: Any) -> int:
            at_gate.set()
            return 0

        def forbid_post_b(_cfg: Any, call: Any) -> str:
            posted_b.append(str(call.kind))
            return "https://x/9"

        with self.world(verdict="VERDICT: clean"):
            with (mock.patch.object(wavereview, "anchor_gate", side_effect=signal_gate),
                  mock.patch.object(wavereview, "post", side_effect=forbid_post_b)):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
        worker.join(timeout=5.0)
        self.assertEqual(thread_errors, [])
        self.assertEqual(rc, 1, out + err)
        self.assertIn("changed before this confirm posted", out)
        self.assertEqual(posted_b, [])

        # Interleaving C (Astra confirm round 2/3 #1): after confirm's initial identity check, an
        # `at-open --again` posts a blocker but `pr-review.sh comment` loses GitHub's response
        # (exit 3, signal kill -9 / 137, or exit 0 without a usable URL), leaving post_attempted=True
        # and comment="". The waiting confirm must refuse instead of falling back to `.r1.json`.
        for case_name, helper_rc, helper_out in (
            ("exit-3", 3, ""),
            ("sigkill", -9, ""),
            ("shell-sigkill", 137, ""),
            ("exit-0-no-url", 0, "ok\n"),
        ):
            with self.subTest(ambiguous_post=case_name):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"))
                with self.world(verdict="VERDICT: clean"):
                    with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-300"):
                        self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
                    self.assertEqual(self.review("--acceptance", "measurement", "--dry-run", kind="confirm")[0], 0)

                interleaved_c: list[int] = []
                posted_c: list[str] = []
                real_post = wavereview.post
                real_run = wavereview.run

                def run_ambiguous_comment(argv: list[str], **kwargs: Any) -> Done:
                    if len(argv) >= 2 and argv[1] == "comment":
                        return Done(helper_rc, helper_out)
                    return real_run(argv, **kwargs)

                def land_ambiguous_blocker_after_initial_check(*_args: Any, **_kwargs: Any) -> int:
                    if not interleaved_c:
                        interleaved_c.append(1)
                        with (mock.patch.object(wavereview, "anchor_gate", return_value=0),
                              mock.patch.object(wavereview, "run", side_effect=run_ambiguous_comment)):
                            rc_bg, out_bg, err_bg = self.review("--acceptance", "measurement", "--again")
                            self.assertEqual(rc_bg, 4, out_bg + err_bg)
                            self.assertIn("may or may not be posted", out_bg)
                    return 0

                def post_for_c(cfg: Any, call: Any) -> str:
                    if call.kind == "at-open":
                        return real_post(cfg, call)
                    posted_c.append(str(call.kind))
                    return "https://github.com/o/staging/pull/7#issuecomment-302"

                with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                    with (mock.patch.object(wavereview, "anchor_gate", side_effect=land_ambiguous_blocker_after_initial_check),
                          mock.patch.object(wavereview, "post", side_effect=post_for_c)):
                        rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                self.assertEqual(interleaved_c, [1])
                self.assertEqual(rc, 1, out + err)
                self.assertIn("an unposted live at-open review of #7", out)
                self.assertEqual(posted_c, [], f"confirm must not post while {case_name} live at-open is unresolved")
                self.assertTrue(json.loads(self.read(self.stem("at-open") + ".json")).get("post_attempted"))
                self.assertEqual(json.loads(self.read(self.stem("confirm") + ".json"))["comment"], "")
                # Once --posted recovery resolves the ambiguous at-open, confirm invalidates its stale cache and runs the reviewer.
                with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                    rc_rec, out_rec, err_rec = self.review("--acceptance", "measurement", "--posted",
                                                           "https://github.com/o/staging/pull/7#issuecomment-301")
                    self.assertEqual(rc_rec, 0, out_rec + err_rec)
                with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                    with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-303"):
                        rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                        called = len(self.claude.calls())
                self.assertEqual((rc, called), (0, 1), out + err)
                self.assertIn("decision=findings", out)

        # Codex Round 2 P2: a live at-open aborted before post() (e.g. PR head moved while the
        # reviewer ran, so publication-time check_head refused) or failing post() with definite
        # exit 1 must NOT carry post_attempted and must NOT deadlock live confirms on later heads.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved-during-review")
        hb = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        head_reads = [0]
        real_check_head = wavereview.check_head

        def move_head_on_second_check(cfg: Any, call: Any) -> None:
            head_reads[0] += 1
            if head_reads[0] == 2:
                raise call.refused(f"the PR's head is {hb}, not {call.sha}; nothing reviewed")
            real_check_head(cfg, call)

        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "check_head", side_effect=move_head_on_second_check):
                rc, out, err = self.review("--acceptance", "measurement")
        self.assertEqual(rc, 1, out + err)
        aborted = json.loads(self.read(self.stem("at-open") + ".json"))
        self.assertEqual((aborted["comment"], aborted["dry_run"], aborted.get("post_attempted")), ("", False, None))
        with self.world(head=hb, verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-400"):
                self.assertEqual(self.review("--acceptance", "measurement", sha=hb)[0], 0)
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-401"):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("decision=cleared", out)

        # Codex Round 3 P2: an exit-3 at-open on head A can still be recovered with --posted after
        # the PR head advances to B, unblocking live confirms on B.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.comment_rc = 3
            try:
                self.assertEqual(self.review("--acceptance", "measurement")[0], 4)
            finally:
                self.comment_rc = 0
        with self.world(head=hb, verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-501"):
                self.assertEqual(self.review("--acceptance", "measurement", sha=hb)[0], 0)
            # While A's exit-3 record is unresolved, live confirm on B is held.
            rc_held, out_held, _ = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            self.assertEqual(rc_held, 1, out_held)
            self.assertIn("has an ambiguous publication", out_held)
            # Recover A with --posted even though PR head is now hb (not self.base).
            rc_rec, out_rec, err_rec = self.review("--acceptance", "measurement", "--posted",
                                                   "https://github.com/o/staging/pull/7#issuecomment-500")
            self.assertEqual(rc_rec, 0, out_rec + err_rec)
            # Live confirm on B now succeeds against B's newer at-open (#501 > #500).
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-502"):
                rc_ok, out_ok, err_ok = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            self.assertEqual(rc_ok, 0, out_ok + err_ok)
            self.assertIn("decision=cleared", out_ok)

    def test_live_confirm_refuses_when_recovered_at_open_urls_cannot_establish_order(self) -> None:
        # Astra confirm round 2 #5: clean measurement at-open on A hits exit 3, blocking measurement
        # at-open posts on B (#101), then A is recovered via --posted with a REST URL carrying a query
        # string (unparseable comment ID, giving A the newest local `at`). Restoring head to A and
        # running live confirm must refuse rather than falling back to local `at` and clearing synthetically.
        with self.world(verdict="VERDICT: clean"):
            self.comment_rc = 3
            try:
                rc, out, err = self.review("--acceptance", "measurement")
                self.assertEqual(rc, 4, out + err)
            finally:
                self.comment_rc = 0
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "b-order")
        hb = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-101"):
                rc, out, err = self.review("--acceptance", "measurement", sha=hb)
                self.assertEqual(rc, 0, out + err)
        # Recover A with an unparseable query-string REST URL (newest local timestamp).
        with self.world(head=self.base, verdict="VERDICT: clean"):
            rc, out, err = self.review("--acceptance", "measurement", "--posted",
                                       "https://api.github.com/repos/o/staging/issues/comments/100?foo=1")
            self.assertEqual(rc, 0, out + err)
        # Live confirm on A must refuse (no synthetic clearance posted, no reviewer bypassed).
        with self.world(head=self.base, verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
            called = len(self.claude.calls())
        self.assertEqual((rc, called, self.shim_calls), (1, 0, []), out + err)
        self.assertIn("cannot determine the latest posted at-open checkpoint of #7", out)
        self.assertFalse(os.path.exists(self.stem("confirm") + ".json"))
        # Control: when A carries its canonical REST URL (parseable ID 100 < B's 101) despite the newer
        # local `at`, live confirm selects blocking B (#101) and invokes the reviewer instead of short-circuiting.
        rec_a = json.loads(self.read(self.stem("at-open") + ".json"))
        rec_a["comment"] = "https://api.github.com/repos/o/staging/issues/comments/100"
        wavereview.write_atomically(self.stem("at-open") + ".json", json.dumps(rec_a) + "\n")
        with self.world(head=self.base, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-102"):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        self.assertIn(f"at head `{hb}`", self.read(self.stem("confirm") + ".prompt.md"))

    def test_a_source_task_is_judged_against_its_brief(self) -> None:
        with self.world():
            rc, out, _ = self.review("--source", "1910", task="p8")
            self.assertEqual((rc, self.claude.calls()), (1, []))
            self.assertIn(f"a --source task is judged against its brief, and {self.wavedir}/briefs/brief-p8.md is no file", out)
            os.makedirs(os.path.join(self.wavedir, "briefs"))
            self.write("briefs/brief-p8.md", "## The task\n")
            rc, out, _ = self.review("--source", "1910", task="p8")
            self.assertEqual(rc, 0, out)
            prompt = self.read(self.stem() + ".prompt.md")
            self.assertIn("proposed by the work on\no/up#1910", prompt)
            self.assertIn(f"`{self.wavedir}/briefs/brief-p8.md`", prompt)
            self.assertNotIn("gh issue view", prompt)

    def test_review_infers_a_post_wave_source_from_its_prep_manifest(self) -> None:
        path, task, opts = waveprep.parse([self.path, "p8", "--source", "1910", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("briefs/brief-p8.md", waveprep.brief_text(prep))
        waveprep.record(prep, waveprep.READY)
        # The launch record also suffices for tasks prepared before the section was recorded.
        manifest = json.loads(self.read(prep.manifest))
        manifest.pop("task_section", None)
        self.write("prep/p8.json", json.dumps(manifest))
        with self.world():
            rc, out, err = self.review(task="p8")
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("proposed by the work on\no/up#1910", prompt)
        self.assertNotIn("gh issue view", prompt)

    def test_review_uses_the_brief_for_a_legacy_manifest_without_launch_metadata(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "prep"))
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("prep/p8.json", json.dumps({"task": "p8", "wave": "wv", "done": [waveprep.READY]}))
        self.write("briefs/brief-p8.md", "## The task\n")
        with self.world():
            rc, out, err = self.review("--source", "1910", task="p8")
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn(f"`{self.wavedir}/briefs/brief-p8.md`", prompt)
        self.assertIn("proposed by the work on\no/up#1910", prompt)

    def prep_issue_override(self) -> None:
        path, task, opts = waveprep.parse([self.path, "t42", "--issue", "99", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)

    def test_review_uses_the_prepared_issue_instead_of_the_task_number(self) -> None:
        self.prep_issue_override()
        with self.world():
            rc, out, err = self.review()
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("The PR is for issue o/up#99", prompt)
        self.assertIn("# Task t42: o/up#99", prompt)

    def test_review_refuses_a_subject_that_conflicts_with_the_prepared_scope(self) -> None:
        self.prep_issue_override()
        with self.world():
            rc, out, err = self.review("--issue", "42")
            self.assertEqual(self.claude.calls(), [])
        self.assertEqual(rc, 2, out + err)
        self.assertIn("the subject 'o/up#42' differs from prep for 't42'", err)

    def test_at_open_carries_the_rendered_task_scope_beside_the_issue(self) -> None:
        self.write("tasks/t42.md", "# Task @@T@@\n\nVerification for @@ISSUE@@ is cc only. Live GPU evidence is out of scope.\n")
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)
        self.write("tasks/t42.md", "This edit came after prep.\n")
        with self.world():
            rc, out, err = self.review()
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("Omit blocking findings based solely on requirements the task\nexplicitly excludes.", prompt)
        self.assertIn("## Assigned scope\n\n# Task t42\n\nVerification for o/up#42 is cc only."
                      " Live GPU evidence is out of scope.\n", prompt)
        self.assertNotIn("This edit came after prep.", prompt)
        self.assertNotIn("@@", prompt)

    def scoped(self, *comments: dict[str, Any]) -> None:
        """The task's issue answers with these comments to the scope-decision read."""
        self.scope = Answer(stdout=json.dumps({"comments": [{"authorAssociation": "OWNER", "createdAt": "2026-12-09T05:03:37Z",
                                                            "url": "https://x/c", **c}
                                                           for c in comments]}))

    def test_scope_decisions_on_the_issue_are_quoted_as_part_of_the_assignment_at_open_and_at_confirm(self) -> None:
        """ludics#1693: a narrowing the coordinator posted under ``## Scope decision (<wave>, <task>)`` reaches both prompts, after
        the task section, oldest first; every other comment stays out (wavereview.py's SCOPE DECISIONS boundary)."""
        self.write("tasks/t42.md", "# Task @@T@@\n\nShip items 1 to 4 of @@ISSUE@@.\n")
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)
        first = "## Scope decision (wv, t42)\n\nItem 4 is left out of the PR.\n\n(Posted by the wave coordinator, M)"
        later = "\n\n  ## Scope decision (wv, t42)  \r\nItem 3 is left out too; FIRST-STANDS.\n"
        self.scoped({"body": first, "url": "https://x/1"},
                    {"body": "## Scope decision (wv, t42)\n\nNOT-TRUSTED", "authorAssociation": "NONE"},
                    {"body": "## Scope decision (wv, t43)\n\nOTHER-TASK"},
                    {"body": "## Scope decision (wv2, t42)\n\nOTHER-WAVE"},
                    {"body": "## Scope decision (wv, t42) and more\n\nOTHER-SPELLING"},
                    {"body": "A note.\n## Scope decision (wv, t42)\n\nNOT-FIRST"},
                    {"body": later, "authorAssociation": "COLLABORATOR", "createdAt": "2026-12-10T01:00:00Z", "url": "https://x/2"})
        with self.world():
            self.assertEqual(self.review()[0], 0)
            rc, out, err = self.review(kind="confirm")
        self.assertEqual(rc, 0, out + err)
        for kind in ("at-open", "confirm"):
            prompt = self.read(self.stem(kind) + ".prompt.md")
            with self.subTest(kind):
                scope = prompt.index("## Scope decisions\n")
                self.assertLess(prompt.index("## Assigned scope\n\n# Task t42\n\nShip items 1 to 4 of o/up#42."), scope)
                self.assertLess(scope, prompt.index("## Your answer"))
                self.assertIn("in these comments\non o/up#42 headed `## Scope decision (wv, t42)`", prompt)
                self.assertIn(f"Posted 2026-12-09T05:03:37Z at https://x/1:\n\n{first}\n\n---\n\n"
                              "Posted 2026-12-10T01:00:00Z at https://x/2:\n\n## Scope decision (wv, t42)  \nItem 3 is left out too;"
                              " FIRST-STANDS.\n\nThey are part of the assignment", prompt)
                self.assertIn("is REBUTTED by that decision", prompt)
                for left_out in ("NOT-TRUSTED", "OTHER-TASK", "OTHER-WAVE", "OTHER-SPELLING", "NOT-FIRST"):
                    self.assertNotIn(left_out, prompt)
                self.assertNotIn("@@", prompt)
                with open(self.stem(kind) + ".prompt.md", encoding="utf-8", newline="") as f:
                    self.assertNotIn("\r", f.read(), "a quoted decision's line ends are LF")

    def test_no_scope_decision_adds_no_part_and_an_unread_issue_reviews_nothing(self) -> None:
        self.scoped({"body": "## Scope decision (wv, t43)\n\nx"})
        with self.world():
            self.assertEqual(self.review("--dry-run")[0], 0)
        self.assertNotIn("Scope decision", self.read(self.stem() + ".prompt.md"))
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        for answer in (Answer(rc=1, stderr="HTTP 502"), Answer(stdout="{}"), Answer(stdout="not json")):
            self.scope = answer
            with self.subTest(answer=answer), self.world():
                rc, out, _ = self.review()
                self.assertEqual((rc, self.claude.calls(), self.shim_calls), (4, [], []), out)
                self.assertIn("the comments of o/up#42 could not be read for its scope decisions", out)

    def test_a_source_tasks_scope_decisions_are_read_on_its_source_issue(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("briefs/brief-p8.md", "## The task\n")
        self.scoped({"body": "## Scope decision (wv, p8)\n\nOnly the reader."})
        with self.world() as (gh, _):
            rc, out, _ = self.review("--source", "1910", task="p8")
            asked = gh.calls()
        self.assertEqual(rc, 0, out)
        self.assertIn(["issue", "view", "1910", "--repo", "o/up", "--json", "comments"], asked)
        self.assertIn("on o/up#1910 headed `## Scope decision (wv, p8)`", self.read(self.stem() + ".prompt.md"))

    def test_a_codex_reviewer_of_a_source_task_gets_the_source_issues_comments(self) -> None:
        """The checkpoint's finding on #1717: a network-less codex reviewer weighs a source task's scope decision against a
        maintainer's decision on the source issue, so it gets that issue's snapshot as well as the quoted decision."""
        with open(self.path) as f:
            data = json.load(f)
        data["review"] = {"kind": "codex", "model": "gpt-6.3-astra", "label": "GPT-6.3 Astra"}
        with open(self.path, "w") as f:
            json.dump(data, f)
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("briefs/brief-p8.md", "## The task\n")
        comments = [{"authorAssociation": "OWNER", "createdAt": "2026-12-10T00:00:00Z", "url": "https://x/1",
                     "body": "## Scope decision (wv, p8)\n\nThe reader only."},
                    {"authorAssociation": "OWNER", "createdAt": "2026-12-10T01:00:00Z", "url": "https://x/2",
                     "body": "## Decision update (maintainer, via the wave coordinator)\n\nMAINTAINER-RESTORES the writer for p8."}]
        issue = {"number": 1910, "title": "Source", "body": "SOURCE-BODY", "comments": comments}
        said = f"### Review checkpoint (at-open): head {self.base[:8]}\n\nVERDICT: clean\n"
        with (FakeTool("gh") as gh, FakeTool("codex") as codex, mock.patch.object(wavereview, "anchor_gate", return_value=0),
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("pr", "view", "7"), has=("state,headRefOid",)),
                      Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": self.base}))),
                     (When(prefix=("pr", "view", "7")), Answer(stdout=json.dumps({"title": "t", "body": "b", "headRefOid": self.base,
                                                                               "baseRefOid": self.base, "comments": [], "reviews": []}))),
                     (When(prefix=("issue", "view", "1910")), Answer(stdout=json.dumps(issue))))
            codex.route((When(has=("gpt-6.3-astra", "read-only")), Answer(file_flag="-o", file_text=said)))
            rc, out, err = self.review("--source", "1910", "--dry-run", task="p8")
            asked = gh.calls()
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        snapshot = self.stem() + ".issue.json"
        self.assertIn(f"- Source issue o/up#1910 body and comments (its body is not the task's specification; a maintainer's"
                      f" decision in its comments binds): `{snapshot}`", prompt)
        self.assertIn("MAINTAINER-RESTORES", self.read(snapshot))
        self.assertEqual([c[:3] for c in asked if c[:2] == ["issue", "view"]], [["issue", "view", "1910"]],
                         "the quoted decisions come from the snapshot the reviewer gets: one read of the issue")
        self.assertIn("The reader only.", prompt)
        self.assertIn("never\nahead of a maintainer's decision on o/up#1910", prompt)
        self.assertNotIn("SOURCE-BODY", prompt)
        self.assertNotIn("WAVE REVIEW NOTE", out)
        with self.world():
            self.assertEqual(self.review("--source", "1910", task="p8")[0], 0)
        self.assertEqual(self.signed(), ["GPT-6.3 Astra"], "#1956: a codex reviewer's model is exact, so its label signs")

    def test_confirm_offers_only_the_current_prs_inline_comment_read(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
            _, out, err = self.review(kind="confirm")
            ran = self.claude.calls()
        self.assertEqual(len(ran), 2, out + err)
        for call_argv in ran:
            self.assertIn("--strict-mcp-config", call_argv)
            settings_idx = call_argv.index("--settings")
            self.assertEqual(call_argv[settings_idx + 1], '{"disableAllHooks":true}')
            self.assertLess(settings_idx, call_argv.index("--allowedTools"))
            self.assertNotIn("--mcp-config", call_argv)
        command = "gh api --method GET --paginate repos/o/staging/pulls/7/comments"
        self.assertFalse(any("gh api" in arg for arg in ran[0]))
        self.assertEqual([arg for arg in ran[1] if "gh api" in arg], [f"Bash({command})"])
        self.assertIn("\n    " + command + "\n", self.read(self.stem("confirm") + ".prompt.md"))

    def test_the_project_part_is_the_waves_or_the_bases_copy(self) -> None:
        repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(repo, ".github"))
        with open(os.path.join(repo, ".github", "review.md"), "w") as f:
            f.write("## This project\n\nHold @@REPO@@ to its goldens.\n")
        git("-C", repo, "add", ".github/review.md")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "review part")
        data = wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"},
                         review={"kind": "claude", "model": "opus", "project_part": ".github/review.md"})
        with open(self.path, "w") as f:
            json.dump(data, f)
        with self.world():
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 1, out)
            self.assertIn("the project's review part .github/review.md cannot be read", out)
            git("-C", repo, "push", "-q", "origin", "main")
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 0, out)
            self.assertIn("Hold o/staging to its goldens.", self.read(self.stem() + ".prompt.md"))
            os.remove(self.stem() + ".json")
            os.makedirs(os.path.join(self.wavedir, "review"))
            self.write("review/project.md", "## This wave\n\nOnly the scans.\n")
            self.write("review/issue.md", "## The task\n\nIssue @@ISSUE@@, this wave's wording.\n")
            rc, out, _ = self.review("--dry-run")
            prompt = self.read(self.stem() + ".prompt.md")
            self.assertIn("Only the scans.", prompt)
            self.assertNotIn("goldens", prompt)
            self.assertIn("Issue o/up#42, this wave's wording.", prompt)
            self.write("review/project.md", "@@WT@@\n")
            os.remove(self.stem() + ".json")
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 1)
            self.assertIn("the prompt does not render", out)

    def test_the_wave_file_names_the_reviewer_or_the_verb_refuses(self) -> None:
        good = wave_data("/tmp/x", review={"kind": "claude", "model": "opus"})
        parsed = wave.parse_wave("/tmp/x/wave.json", good).review
        assert parsed is not None
        self.assertEqual((parsed.label, parsed.timeout, parsed.project_part), ("opus", 1800, ""))
        for review, effort in (({"kind": "claude", "model": "opus"}, "high"), ({"kind": "codex", "model": "gpt-6.3-astra"}, "high"),
                               ({"kind": "claude", "model": "opus", "effort": "medium"}, "medium"),
                               ({"kind": "gemini", "model": "gemini-4-neon-high"}, "")):
            with self.subTest(review=review):
                read = wave.parse_wave("/tmp/x/wave.json", {**good, "review": review}).review
                assert read is not None
                self.assertEqual(read.effort, effort)
        for review, word in (({"kind": "gpt", "model": "x"}, "review.kind must be one of claude"), ({"kind": "claude"}, "review lacks model"),
                             ({"kind": "claude", "model": "opus", "extra": 1}, "unknown key"),
                             ({"kind": "claude", "model": "opus (best)"}, "does not match"),
                             ({"kind": "claude", "model": "opus", "timeout": 0}, "positive whole number"),
                             ({"kind": "claude", "model": "opus", "project_part": "/abs.md"}, "relative to the checkout"), ("opus", "must be an object")):
            with self.assertRaises(ValueError) as caught:
                wave.parse_wave("/tmp/x/wave.json", {**good, "review": review})
            self.assertIn(word, str(caught.exception))
        for data, why in ((wave_data(self.dir, vars={"MAIN": "main"}), "names no reviewer"),
                          (wave_data(self.dir, review={"kind": "claude", "model": "opus"}), "names no vars.MAIN")):
            with open(self.path, "w") as f:
                json.dump(data, f)
            rc, _, err = self.review()
            self.assertEqual(rc, 2)
            self.assertIn(why, err)

    def test_usage(self) -> None:
        for args, why in ((["--kind", "final"], "--kind is one of at-open, confirm"), ([], "--kind is one of"), (["--kind"], "--kind needs a value"),
                          (["--kind", "at-open", "--acceptance", "standard"], "--acceptance is one of measurement"),
                          (["--kind", "at-open", "--acceptance"], "--acceptance needs a value"),
                          (["--kind", "at-open", "--force"], "unknown option --force"),
                          (["--kind", "at-open", "--dry-run", "--posted", "https://x"], "--posted records a comment a real call left"),
                          (["--kind", "at-open", "--issue", "1", "--source", "2"], "--issue and --source exclude each other")):
            rc, _, err = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "7", self.base, *args])
            self.assertEqual(rc, 2, args)
            self.assertIn(why, err)
        rc, _, err = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "7"])
        self.assertIn("name the wave file, the task, the PR and its head", err)
        rc, _, err = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "seven", self.base, "--kind", "at-open"])
        self.assertIn("a PR is its number", err)

    # ludics#1553: a raised word-ceiling line reaches the prompt with its delta, measured against the
    # PR's fork point. After the fork the base lowered c's line, which the PR leaves at the fork's
    # value, and the PR lowers b's: neither is quoted (against the base, c would read as +50). The
    # PR raises a's and adds d's, and only those two are.
    REGISTER = "scripts/prompt-word-ceilings.txt"

    def commit_files(self, message: str, files: dict[str, str]) -> str:
        repo = os.path.join(self.dir, "repo")
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
            with open(os.path.join(repo, rel), "w") as f:
                f.write(text)
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", message)
        return git("-C", repo, "rev-parse", "HEAD")

    def ceilings_history(self) -> tuple[str, str, str]:
        """(fork, base, head): the base and the PR's head both descend from the fork, apart."""
        fork = self.commit_files("fork", {"a/SKILL.md": "one two three\n", "b/SKILL.md": "four\n", "c/SKILL.md": "five\n",
                                          self.REGISTER: "# ceilings\n100 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n"})
        base = self.commit_files("the base lowers c", {self.REGISTER: "# ceilings\n100 a/SKILL.md\n200 b/SKILL.md\n250 c/SKILL.md\n"})
        git("-C", os.path.join(self.dir, "repo"), "checkout", "-q", "-b", "pr", fork)
        head = self.commit_files("the PR", {
            "d/references/new.md": "six seven\n",
            self.REGISTER: "# ceilings\n120 a/SKILL.md\n150 b/SKILL.md\n  300\tc/SKILL.md\n50 d/references/new.md\n"})
        return fork, base, head

    def ceilings_review(self, base: str, head: str, kind: str = "claude") -> tuple[int, str, str, str]:
        with open(self.path) as f:
            data = json.load(f)
        data["review"]["kind"] = kind
        with open(self.path, "w") as f:
            json.dump(data, f)
        with (FakeTool("gh") as gh, FakeTool(kind) as reviewer,
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("pr", "view"), has=("baseRefOid",)), Answer(stdout=json.dumps({"baseRefOid": base}))),
                     (When(prefix=("pr", "view"), has=("title,body,headRefOid,baseRefOid,comments,reviews",)),
                      Answer(stdout=json.dumps({"title": "t", "body": "b", "headRefOid": head, "baseRefOid": base,
                                                "comments": [], "reviews": []}))),
                     (When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))),
                     NO_SCOPE, (When(prefix=("issue", "view")), Answer(stdout=json.dumps({"number": 42, "comments": []}))))
            said = REVIEW_TEXT.format(sha8=head[:8], verdict="VERDICT: clean")
            reviewer.script(Answer(stdout=json.dumps({"type": "result", "is_error": False, "result": said}) if kind == "claude"
                                   else json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": said}})))
            rc, out, err = self.review("--dry-run", sha=head)
        stem = os.path.join(self.wavedir, "reviews", f"7-at-open-{head[:12]}")
        prompt = self.read(stem + ".prompt.md") if os.path.isfile(stem + ".prompt.md") else ""
        return rc, out, err, prompt

    def test_a_raised_ceiling_line_is_quoted_with_its_delta_against_the_fork(self) -> None:
        fork, base, head = self.ceilings_history()
        for kind in ("claude", "codex"):
            with self.subTest(kind=kind):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                rc, out, err, prompt = self.ceilings_review(base, head, kind)
                self.assertEqual(rc, 0, out + err)
                self.assertIn(f"## Raised word ceilings\n\nAgainst its fork point `{fork}`", prompt)
                self.assertIn("- `a/SKILL.md`: 100 -> 120 (+20); 3 words at the head\n"
                              "- `d/references/new.md`: a new line at 50; 2 words at the head\n\n", prompt)
                for quiet in ("`b/SKILL.md`", "`c/SKILL.md`"):
                    self.assertNotIn(quiet, prompt, "a lowered line, and one the base lowered after the fork, are not raises")
                self.assertNotIn("@@", prompt)
                # The part follows checkpoint.md, ahead of the reviewer's transport part and the issue.
                self.assertLess(prompt.index("Name the producer that could emit it"), prompt.index("## Raised word ceilings"))
                self.assertLess(prompt.index("## Raised word ceilings"), prompt.index("The PR is for issue o/up#42"))

    def test_no_raise_no_ceilings_part(self) -> None:
        fork, base, _ = self.ceilings_history()
        git("-C", os.path.join(self.dir, "repo"), "checkout", "-q", "-b", "lowering", fork)
        lowering = self.commit_files("the PR lowers only", {self.REGISTER: "# ceilings\n90 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n"})
        git("-C", os.path.join(self.dir, "repo"), "rm", "-q", self.REGISTER)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "drop it")
        bare = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        for head in (lowering, bare):
            with self.subTest(head=head):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                rc, out, err, prompt = self.ceilings_review(base, head)
                self.assertEqual(rc, 0, out + err)
                self.assertTrue(prompt, out + err)
                self.assertNotIn("Raised word ceilings", prompt)
                self.assertNotIn("prompt-word-ceilings", prompt)

    def test_a_register_git_cannot_read_refuses_the_review(self) -> None:
        _, base, head = self.ceilings_history()
        real = wavereview.git

        def broken(call: wavereview.Call, *args: str, timeout: float | None = None) -> proc.Completed:
            if args[:1] == ("show",) and args[1].endswith(":" + self.REGISTER):
                return proc.Completed(128, "", "fatal: bad object")
            return real(call, *args, timeout=timeout)

        with mock.patch.object(wavereview, "git", side_effect=broken):
            rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 4, out + err)
        self.assertIn(f"{self.REGISTER} could not be read at {head[:12]}", out)
        self.assertEqual(prompt, "")

    # Local review: a path is looked up literally (a leading `:` is no pathspec magic), and a
    # symbolic link, whose blob is its target's name, refuses rather than reads as the register.
    @unittest.skipIf(os.name == "nt", "a Windows file name cannot hold a colon")
    def test_a_path_is_read_literally(self) -> None:
        fork, base, _ = self.ceilings_history()
        git("-C", os.path.join(self.dir, "repo"), "checkout", "-q", "-b", "colon", fork)
        head = self.commit_files("a colon path", {
            ":x/SKILL.md": "one two\n",
            self.REGISTER: "# ceilings\n100 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n9 :x/SKILL.md\n"})
        rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("- `:x/SKILL.md`: a new line at 9; 2 words at the head\n", prompt)

    @unittest.skipIf(os.name == "nt", "a symbolic link here needs privileges")
    def test_a_register_that_is_a_link_refuses_the_review(self) -> None:
        fork, base, _ = self.ceilings_history()
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "checkout", "-q", "-b", "link", fork)
        self.commit_files("the real register elsewhere", {"scripts/real.txt": "# ceilings\n999 a/SKILL.md\n"})
        os.remove(os.path.join(repo, self.REGISTER))
        os.symlink("real.txt", os.path.join(repo, self.REGISTER))
        head = self.commit_files("the register a link", {})
        rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 1, out + err)
        self.assertIn(f"{self.REGISTER} is no regular file at {head[:12]} (mode 120000)", out)
        self.assertEqual(prompt, "")

    # Checkpoint review of #1605: a raise of a prompt file the head holds as a link, or under a
    # linked directory (both of which check-prompts reads through the link, and --ceilings
    # writes), is still quoted with its delta; only its count is marked unread.
    @unittest.skipIf(os.name == "nt", "a symbolic link here needs privileges")
    def test_a_raise_through_a_link_is_quoted_with_its_count_unread(self) -> None:
        fork, base, _ = self.ceilings_history()
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "checkout", "-q", "-b", "links", fork)
        self.commit_files("a shared reference", {"shared/guide.md": "one two three four\n"})
        os.remove(os.path.join(repo, "a/SKILL.md"))
        os.symlink("../c/SKILL.md", os.path.join(repo, "a/SKILL.md"))
        os.symlink("../shared", os.path.join(repo, "a/references"))
        head = self.commit_files("links", {
            self.REGISTER: "# ceilings\n120 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n4 a/references/guide.md\n5 shared\n"})
        rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("- `a/SKILL.md`: 100 -> 120 (+20); its words not counted here: no regular file in the head's tree"
                      " (mode 120000)\n", prompt)
        self.assertIn("- `a/references/guide.md`: a new line at 4; its words not counted here: no file at this path in the"
                      " head's tree (or one under a linked directory)\n", prompt)
        # A stale line naming a directory is labelled by its git mode alone, never as a link (post-wave t1553).
        self.assertIn("- `shared`: a new line at 5; its words not counted here: no regular file in the head's tree"
                      " (mode 040000)\n", prompt)


def agy_answer(response: str, **more: Any) -> Answer:
    return Answer(stdout=agy_stream(response, **more))


class GeminiReview(WaveDirCase):
    """A gemini reviewer (agy) runs with every tool approved in a disposable clone at the head,
    with no remote: nothing it writes reaches the checkout."""

    helper_run, review, read = Review.helper_run, Review.review, Review.read

    def setUp(self) -> None:
        super().setUp()
        self.comment_rc, self.comment_url = 0, COMMENT
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"}), f)
        repo = os.path.join(self.dir, "repo")
        commit = ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m")
        with open(os.path.join(repo, "a.ml"), "w") as f:
            f.write("let x = 1\n")
        git("-C", repo, "add", "a.ml")
        git("-C", repo, *commit, "change")
        self.head = git("-C", repo, "rev-parse", "HEAD")

    @contextlib.contextmanager
    def gworld(self, answer: Answer, head: str = "") -> Generator[FakeTool]:
        head = head or self.head
        with (FakeTool("gh") as gh, FakeTool("agy") as agy,
              mock.patch.object(wavereview, "anchor_gate", return_value=0),
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("pr", "view"), has=("baseRefOid",)), Answer(stdout=json.dumps({"baseRefOid": self.base}))),
                     (When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))), NO_SCOPE,
                     (When(prefix=("api", "--method", "GET")), Answer(stdout="[]\n")))
            agy.script(answer)
            self.agy = agy
            yield gh

    def said(self, verdict: str, head: str = "", kind: str = "at-open") -> str:
        return f"### Review checkpoint ({kind}): head {(head or self.head)[:8]}\n\nA finding.\n\n{verdict}"

    def stem(self, kind: str = "at-open", head: str = "") -> str:
        return os.path.join(self.wavedir, "reviews", f"7-{kind}-{(head or self.head)[:12]}")

    def test_a_gemini_review_runs_in_a_clone_at_the_head_with_every_tool_approved(self) -> None:
        with self.gworld(agy_answer(self.said("VERDICT: blocking (1 blocking, 0 suggestions)"))):
            rc, out, err = self.review(sha=self.head)
            ran = self.agy.calls()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("verdict=blocking blocking=1 suggestions=0 decision=confirm", out)
        self.assertEqual(ran, [["--model", "gemini-4-neon-high", "--input-format", "stream-json", "--output-format", "stream-json",
                                "--dangerously-skip-permissions"]])
        prompt = self.read(self.stem() + ".prompt.md")
        clone = re.search(r"Your working directory is a disposable clone of the repository at the head, `([^`]+)`", prompt)
        assert clone is not None, prompt
        self.assertFalse(os.path.exists(clone.group(1)), "the clone is removed after the turn")
        self.assertNotIn(f"git -C {os.path.join(self.dir, 'repo')}", prompt, "the reviewer is pointed at its clone, never the checkout")
        order = [prompt.index(want) for want in (
            f"o/staging#7, head `{self.head}`", f"`git -C {clone.group(1)} show origin/main:<path>`",
            "## This review runs in a clone", f"    git -C {clone.group(1)} diff {self.base} {self.head}\n", "post nothing on GitHub",
            "and run no",
            "`gh issue view 42 --repo o/up --json number,title,body,comments`", "## Your answer")]
        self.assertEqual(order, sorted(order))
        self.assertTrue(self.read(self.stem() + ".md").startswith(f"### Review checkpoint (at-open): head {self.head[:8]}"))

    def test_review_saves_only_the_last_completed_response_step(self) -> None:
        wait = "Waiting for CI.\n"
        review = self.said("VERDICT: clean")
        steps = (agy_step(1, "DONE", wait), agy_step(2, "DONE", review))
        with self.gworld(agy_answer(wait + review, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"), review)

    def test_review_keeps_findings_when_the_verdict_is_a_separate_step(self) -> None:
        verdict = "VERDICT: blocking (1 blocking, 0 suggestions)"
        review = self.said(verdict)
        findings = review.removesuffix(verdict)
        steps = (agy_step(1, "DONE", findings), agy_step(2, "DONE", verdict))
        with self.gworld(agy_answer(review, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("verdict=blocking blocking=1 suggestions=0 decision=confirm", out)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"), review)

    def test_an_unheaded_split_review_keeps_its_findings_under_the_canonical_heading(self) -> None:
        """#1381: the verdict alone in the final step, and no heading anywhere."""
        verdict = "VERDICT: blocking (1 blocking, 0 suggestions)"
        findings = "A finding at a.ml:3.\n\n"
        steps = (agy_step(1, "DONE", findings), agy_step(2, "DONE", verdict))
        with self.gworld(agy_answer(findings + verdict, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("verdict=blocking blocking=1 suggestions=0 decision=confirm", out)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"),
                         f"### Review checkpoint (at-open): head {self.head[:8]}\n\n{findings}{verdict}")

    def test_wait_chatter_above_a_headed_review_is_trimmed(self) -> None:
        review = self.said("VERDICT: clean")
        steps = (agy_step(1, "DONE", "Waiting for CI.\n"), agy_step(2, "DONE", review))
        with self.gworld(agy_answer("Waiting for CI.\n" + review, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"), review)

    def test_the_clone_is_at_the_head_with_origin_main_and_no_remote(self) -> None:
        """Read inside the turn, from the directory agy is started in."""
        seen = os.path.join(self.dir, "seen.txt")
        real = proc.run_tool

        def recording(name: str, args: Any, **kw: Any) -> Any:
            if name == "agy":
                cwd = kw["cwd"]
                with open(seen, "w") as f:
                    for cmd in (["rev-parse", "HEAD", "refs/remotes/origin/main"], ["remote"]):
                        f.write(subprocess.run(["git", "-C", cwd, *cmd], capture_output=True, text=True).stdout)
                    f.write("alternates\n" if os.path.exists(os.path.join(cwd, ".git", "objects", "info", "alternates"))
                            else "own-objects\n")
                    shared = [p for p in glob.glob(os.path.join(cwd, ".git", "objects", "**", "*"), recursive=True)
                              if os.path.isfile(p) and os.stat(p).st_nlink > 1]
                    f.write("hardlinked\n" if shared else "copied\n")
                with open(os.path.join(cwd, "scratch.txt"), "w") as f:
                    f.write("a reviewer's scratch file\n")
            return real(name, args, **kw)

        with self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch.object(wavereview.proc, "run_tool", side_effect=recording):
            rc, out, _ = self.review(sha=self.head)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.read(seen).split(), [self.head, self.base, "own-objects", "copied"],
                         "no remote is listed, and no object file is shared with the checkout")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "repo", "scratch.txt")), "a write in the clone never reaches the checkout")
        self.assertEqual(git("-C", os.path.join(self.dir, "repo"), "status", "--porcelain"), "")

    def test_no_hook_runs_and_an_inherited_git_dir_points_nowhere(self) -> None:
        repo = os.path.join(self.dir, "repo")
        hooks, ran = os.path.join(self.dir, "hooks"), os.path.join(self.dir, "hook-ran")
        os.makedirs(hooks)
        with open(os.path.join(hooks, "post-checkout"), "w") as f:
            f.write(f"#!/bin/sh\ntouch {shlex.quote(ran)}\n")
        os.chmod(os.path.join(hooks, "post-checkout"), 0o755)
        before = git("-C", repo, "for-each-ref")
        hostile = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": hooks,
                   "GIT_DIR": os.path.join(repo, ".git")}
        with self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch.dict(os.environ, hostile):
            rc, out, _ = self.review(sha=self.head)
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(ran), "no hook runs while the clone is made")
        self.assertEqual(git("-C", repo, "for-each-ref"), before, "the checkout's refs are untouched")

    def test_a_sigterm_mid_turn_still_removes_the_clone(self) -> None:
        real, seen = proc.run_tool, list[str]()

        def killed(name: str, args: Any, **kw: Any) -> Any:
            if name == "agy":
                seen.append(kw["cwd"])
                os.kill(os.getpid(), signal.SIGTERM)
            return real(name, args, **kw)

        with (self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch.object(wavereview.proc, "run_tool", side_effect=killed),
              self.assertRaises(SystemExit) as stop):
            self.review(sha=self.head)
        self.assertEqual(stop.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(len(seen), 1)
        self.assertFalse(os.path.exists(seen[0]), "the clone is removed on a SIGTERM too")
        self.assertIsNot(signal.getsignal(signal.SIGTERM), None)

    def test_the_prompt_reaches_agy_as_one_stream_json_message(self) -> None:
        call = wavereview.parse([self.path, "t42", "7", self.head, "--kind", "at-open"])
        tool, _, stdin = wavereview.reviewer_call(call, "review this \udc80 byte\nline two")
        self.assertEqual(tool, "agy")
        lines = stdin.decode("ascii").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {"event": "user", "message": {"content": "review this \udc80 byte\nline two"}})

    def test_a_denied_permission_or_a_failed_turn_is_no_verdict(self) -> None:
        for answer, why in ((agy_answer("", denied=[{"action": "command", "display_name": "Bash"}]),
                             "agy refused it a permission (command)"),
                            (agy_answer("partial", status="ERROR"), "its result is ERROR with no response"),
                            (agy_answer("   "), "its result is SUCCESS with no response"),
                            (Answer(stdout="not a stream\n"), "its result is missing with no response"),
                            (Answer(rc=1, stderr="not signed in"), "the reviewer (agy) exited 1 (not signed in)")):
            with self.subTest(why=why), self.gworld(answer):
                rc, out, _ = self.review(sha=self.head)
                self.assertEqual((rc, self.shim_calls), (4, []), out)
                self.assertIn(why, out)
                self.assertFalse(os.path.exists(self.stem() + ".json"))

    def test_a_prompt_past_agys_message_bound_is_no_verdict(self) -> None:
        with self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch("ludics.agy.MESSAGE_BOUND", 500):
            rc, out, _ = self.review(sha=self.head)
            self.assertEqual(self.agy.calls(), [])
        self.assertEqual(rc, 4, out)
        self.assertIn("past agy's one-message bound (500)", out)

    def test_codex_reviewer_and_cross_family_by_kind_dispatch(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, transport="subagent", kind="gemini", vars={"MAIN": "main"},
            review={"by_kind": {
                "codex": {"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"},
                "gemini": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "label": "GPT-6.3 Astra"},
            }},
        )))
        os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
        for task, num, wkind in (("t42", "42", "gemini"), ("t43", "43", "codex")):
            with open(os.path.join(self.wavedir, "prep", f"{task}.json"), "w", encoding="utf-8") as f:
                json.dump({"task": task, "wave": "wv", "task_section": f"Task {task}",
                           "launch": {"wave": "wv", "repository": "o/staging", "main": "main", "transport": "cli",
                                      "kind": wkind, "model": "", "effort": "", "host": "mac", "remote": False,
                                      "host_checkout": self.dir + "/repo", "scratch": "/tmp/s", "worker": f"w1-{num}",
                                      "branch": f"{wkind}/w1-{num}", "base": self.base, "worktree": "/tmp/wt",
                                      "number": num, "issue_ref": f"o/up#{num}", "allow_rival": [],
                                      "standing": "s1", "legs": []}}, f)
        self.shim_calls = []
        with (FakeTool("gh") as gh, FakeTool("codex") as codex, FakeTool("agy") as agy,
              mock.patch.object(wavereview, "anchor_gate", return_value=0),
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route(
                (When(prefix=("pr", "view", "7"), has=("state,headRefOid",)),
                 Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": self.head}))),
                (When(prefix=("pr", "view", "7"), has=("title,body,headRefOid,baseRefOid,comments,reviews",)),
                 Answer(stdout=json.dumps({"title": "PR 7", "body": "body", "headRefOid": self.head,
                                           "baseRefOid": self.base, "comments": [], "reviews": []}))),
                (When(prefix=("issue", "view", "42")),
                 Answer(stdout=json.dumps({"number": 42, "title": "Issue 42", "body": "desc", "comments": []}))),
                (When(prefix=("pr", "view", "8"), has=("state,headRefOid",)),
                 Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": self.head}))),
                (When(prefix=("pr", "view", "8"), has=("baseRefOid",)),
                 Answer(stdout=json.dumps({"baseRefOid": self.base}))),
                NO_SCOPE,
            )
            codex.route((When(has=("gpt-6.3-astra", "read-only", "model_reasoning_effort=high")),
                         Answer(file_flag="-o", file_text=self.said("VERDICT: clean"))))
            agy.route((When(has=("gemini-4-neon-high",)), agy_answer(self.said("VERDICT: clean"))))
            # Gemini worker t42 gets reviewed by Codex (Astra) without network in sandbox.
            rc1, out1, err1 = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "7", self.head, "--kind", "at-open"])
            self.assertEqual(rc1, 0, out1 + err1)
            self.assertEqual(len(codex.calls()), 1)
            self.assertEqual(len(agy.calls()), 0)
            with open(os.path.join(self.wavedir, "reviews", f"7-at-open-{self.head[:12]}.prompt.md"), encoding="utf-8") as f:
                prompt1 = f.read()
            self.assertIn("read-only sandbox (no network)", prompt1)
            self.assertIn(f"git -C {self.dir}/repo diff {self.base} {self.head}", prompt1)
            self.assertTrue(os.path.isfile(os.path.join(self.wavedir, "reviews", f"7-at-open-{self.head[:12]}.pr.json")))
            self.assertTrue(os.path.isfile(os.path.join(self.wavedir, "reviews", f"7-at-open-{self.head[:12]}.issue.json")))
            # Codex worker t43 gets reviewed by Gemini (Neon).
            rc2, out2, err2 = captured(wavereview.cmd_review, self.cfg, [self.path, "t43", "8", self.head, "--kind", "at-open"])
            self.assertEqual(rc2, 0, out2 + err2)
            self.assertEqual(len(agy.calls()), 1)

    def test_a_gemini_confirm_reviews_in_a_clone_of_the_new_head(self) -> None:
        with self.gworld(agy_answer(self.said("VERDICT: blocking (1 blocking, 0 suggestions)"))):
            self.assertEqual(self.review(sha=self.head)[0], 0)
        repo = os.path.join(self.dir, "repo")
        with open(os.path.join(repo, "a.ml"), "a") as f:
            f.write("let y = 2\n")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "fix")
        fixed = git("-C", repo, "rev-parse", "HEAD")
        with self.gworld(agy_answer(self.said("VERDICT: clean", fixed, "confirm")), head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
        self.assertEqual(rc, 0, out)
        self.assertIn("decision=cleared", out)
        prompt = self.read(self.stem("confirm", fixed) + ".prompt.md")
        clone = re.search(r"disposable clone of the repository at the head, `([^`]+)`", prompt)
        assert clone is not None
        for want in ("This is a confirm review, not a first review", f"`{self.stem()}.md`",
                     f"git -C {clone.group(1)} diff {self.head} {fixed}"):
            self.assertIn(want, prompt)
        os.remove(self.stem("confirm", fixed) + ".json")
        os.remove(self.stem() + ".md")
        with self.gworld(agy_answer(self.said("VERDICT: clean", fixed, "confirm")), head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertEqual(self.agy.calls(), [])
        self.assertEqual(rc, 1, out)
        self.assertIn("is missing or unreadable", out)


if __name__ == "__main__":
    unittest.main()

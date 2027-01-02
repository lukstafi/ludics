"""What holds a merge before its call, end to end: the review checkpoint, a measurement's inputs, the
project's evidence list, an assigned run, the branch's tip, --evidence-base, and where ``--override`` is announced; and
checkpoint.py's reading of the posts on their own.

The fixture is merge_harness.MergeCase. test_prreview_merge.py holds the merge call itself. The module
sorts after test_prreview_mergedry.py, whose shard has room for it (#2160).
"""

import contextlib
import io
import json
import os
import subprocess
import unittest
from collections.abc import Generator, Sequence
from typing import Any
from unittest import mock

from ludics import cli, proc
from ludics.prreview import assignedrun, evidence, measurement, merge as merge_mod
from ludics.prreview.checkpoint import Post, comment_id, headed, heading, hold_of, parse_verdict, post_of
from ludics.prreview.clock import FuncClock
from ludics.prreview.core import Config, GhSession
from ludics.prreview.drift import Drift
from ludics.prreview.gate import load_gate_config
from ludics.prreview.merge import Merge, Options
from ludics.prreview.mergebuild import BuildConfig
from ludics.tests.fake import When
from ludics.tests.merge_harness import GREEN, MergeCase, PY, Route

H = "1f230a8f" + "5" * 32  # a hex head: a checkpoint heading names its sha8


def posted(kind: str, head: str, verdict: str, label: str = "Claude Opus 5.5 review checkpoint", acceptance: str = "") -> dict[str, str]:
    """A checkpoint post as ``wave review`` writes it (checkpoint.py's THE POSTED FORM)."""
    return {"html_url": f"https://github.com/o/r/pull/7#{kind}-{head[:8]}",
            "body": f"{heading(kind, head, acceptance)}\n\nA finding.\n\n{verdict}\n\n(Posted by the wave coordinator, {label})"}


BLOCKING = "VERDICT: blocking (1 blocking, 0 suggestions)"


def hexed(routes: Sequence[Route]) -> list[Route]:
    """``routes`` at the head ``H``: the checkpoint's and the evidence's lines name a full hex SHA."""
    return [(w if isinstance(w, When) else [n.replace("headsha", H) for n in w], rc, out.replace("headsha", H), err)
            for w, rc, out, err in routes]


MEASURED, MOVED = "e1" * 20, "f2" * 20  # the base commit the evidence names, and one past it
MERGE_LINE = ("merge", "o/r#7", "--evidence-base", MEASURED)


class EvidenceBase(MergeCase):
    """merge.py's EVIDENCE BASE (#2288)."""

    GREEN = hexed(GREEN)

    def base(self, tip: str = MEASURED, *, state: str = "OPEN", ahead: int = 2, behind: int = 0,
             doc: dict[str, object] | None = None, branch: str = H) -> list[Route]:
        """The base branch at ``tip``, which is ``ahead`` of and ``behind`` the measured commit, and the PR's
        branch at ``branch``."""
        full = {"ahead_by": ahead, "behind_by": behind, "files": [{"filename": "src/Num Sort.ml"}, {"filename": "b", "previous_filename": "a"}],
               "commits": [{"sha": "0a" * 20, "commit": {"message": "Add a test"}},
                           {"sha": MOVED, "commit": {"message": "Sort numbers\n\nA body line."}}], **(doc or {})}
        return [(["MergeBuildRefs"], 0, f"{state}\tmain\tmain\t{tip}\t{H}\t{branch}\ttopic\to/r\n", ""),
                (When(has=(".base.ref",)), 0, "main\n", ""), (["mergeQueue"], 0, "", ""),
                ([f"compare/{MEASURED}..."], 0, json.dumps(full) + "\n", "")]

    @contextlib.contextmanager
    def moves_when(self, call: str, then: str = "") -> Generator[None]:
        """The base stands at MEASURED until the first gh call holding ``call``, and at MOVED after it;
        ``then`` is what that call does besides (whole lines)."""
        moved = os.path.join(self.dir, "moved")
        self.before_gh(f"line, moved = ' '.join(sys.argv[1:]), {moved!r}\n"
                       f"if 'MergeBuildRefs' in line and not os.path.exists(moved):\n"
                       f"    print('OPEN\\tmain\\tmain\\t{MEASURED}\\t{H}\\t{H}\\ttopic\\to/r')\n    sys.exit(0)\n"
                       f"if {call!r} in line and not os.path.exists(moved):\n    open(moved, 'w').close()\n{then}")
        try:
            yield
        finally:
            self.plain_gh()
            if os.path.exists(moved):
                os.remove(moved)

    def merges(self) -> int:
        return sum(c[:2] == ["pr", "merge"] for c in self.calls())

    def index(self, needle: str) -> int:
        """The last call holding ``needle``."""
        return max(i for i, c in enumerate(self.calls()) if needle in " ".join(c))

    def assert_moved(self, done: subprocess.CompletedProcess[str], *words: str) -> None:
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"main has moved 2 commit(s) past --evidence-base {MEASURED}, to {MOVED}", done.stderr)
        again = " ".join(["merge", "o/r#7", "--evidence-base", MOVED, *words])
        self.assertTrue(done.stderr.rstrip().endswith(f"Repeat the comparison at {MOVED}, then run: pr-review.sh {again}"), done.stderr)
        self.assertIn(f'!!!   0a0a0a0a0a0a "Add a test"\n!!!   {MOVED[:12]} "Sort numbers"\n'
                      '!!! They change 3 path(s): ["a","b","src/Num Sort.ml"]\n', done.stdout)

    def test_without_the_option_nothing_is_read_or_said_and_an_unmoved_base_merges(self) -> None:
        for entry in self.entries():
            for wait in ((), ("--wait=30",)):
                with self.subTest(entry=entry[0], wait=wait):
                    self.route([*self.base(MOVED), *self.GREEN])
                    plain, plain_calls = self.run_cmd(entry, "merge", "o/r#7", *wait), self.calls()
                    self.assertEqual(plain.returncode, 0, plain.stdout + plain.stderr)
                    self.assertFalse([c for c in plain_calls if "MergeBuildRefs" in " ".join(c) or MEASURED in " ".join(c)
                                      or "mergeQueue" in " ".join(c)], "a moved base is not asked about")
                    self.route([*self.base(), *self.GREEN])
                    named = self.run_cmd(entry, *MERGE_LINE, *wait)
                    self.assertEqual((named.returncode, named.stdout, named.stderr), (0, plain.stdout, plain.stderr))
                    own = [c for c in self.calls() if "MergeBuildRefs" not in " ".join(c) and "mergeQueue" not in " ".join(c)
                           and ".base.ref" not in c]
                    self.assertEqual(own, plain_calls, "its own reads are the only difference")
                    self.assertEqual(self.index("MergeBuildRefs") + 1, self.index("pr merge"), "the last read before the call")

    def test_a_base_that_moved_before_the_merge_refuses_before_the_wait(self) -> None:
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route([*self.base(MOVED), *self.GREEN])
                self.assert_moved(self.run_cmd(entry, *MERGE_LINE, "--wait=30"), "--wait=30")
                self.assertEqual(self.merges(), 0)
                self.assertFalse(any("check-runs" in " ".join(c) for c in self.calls()), "the gate read nothing")
        self.route([*self.base(MOVED), *self.GREEN])
        done = self.run_cmd(self.entries()[0], "merge", f"--evidence-base={MEASURED}", "o/r#7")
        self.assertTrue(done.stderr.rstrip().endswith(f"merge --evidence-base={MOVED} o/r#7"), done.stderr)

    def test_a_base_that_moves_after_the_first_look_refuses_at_the_last(self) -> None:
        """The case both workers met: a sibling lands between the start and the call."""
        self.route([*self.base(MOVED), *self.GREEN])
        with self.moves_when("issues/7/comments"):
            done = self.run_cmd(self.entries()[0], *MERGE_LINE)
        self.assert_moved(done)
        self.assertEqual(self.merges(), 0)
        self.assertGreater(self.index("MergeBuildRefs"), self.index("check-runs"), "after the gate")

    def test_a_base_that_moves_during_the_call_is_not_retried_over(self) -> None:
        """GitHub refuses the call because a sibling landed; without the option the retry merges."""
        for args, rc, state in ((MERGE_LINE, 1, f"merged=false state=open\t{H}\t-\tfalse\n"),
                                (MERGE_LINE[:2], 0, f"merged=true state=closed\t{H}\tmc\tfalse\n")):
            with self.subTest(args=args):
                self.route([(When(has=('.head.sha // "-"',)), 0, f"{H}\n", ""), (["merged=\\(.merged)"], 0, state, ""),
                            *self.base(MOVED), *self.GREEN])
                with self.moves_when("pr merge", "    sys.stderr.write('GraphQL: Base branch was modified. Review and try the"
                                                 " merge again. (mergePullRequest)\\n')\n    sys.exit(1)\n"):
                    done = self.run_cmd(self.entries()[0], *args)
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertIn("o/r#7's BASE moved during the merge call", done.stderr)
                if rc:
                    self.assert_moved(done)

    def test_a_base_that_moves_during_the_wait_refuses_before_the_build(self) -> None:
        config: Route = (["contents/.github/ship-pr-merge-build"], 0, "command touch built\ntrigger always\n", "")
        self.route([config, *self.base(MOVED), *self.GREEN])
        with self.moves_when("check-runs"):
            done = self.run_cmd(self.entries()[0], *MERGE_LINE)
        self.assert_moved(done)
        self.assertFalse(any("compare/tipsha" in " ".join(c) for c in self.calls()), "the drift a build is decided on is not read")

    def test_a_commit_that_is_not_on_the_base_is_said_to_be_that(self) -> None:
        missing: Route = ([f"compare/{MEASURED}..."], 1, "", "gh: Not Found (HTTP 404)\n")
        for case, routes, why in (
            ("diverged", self.base(MOVED, behind=3), "it has 3 commit(s) that are not on the branch"),
            ("an up-to-date PR head", self.base(MOVED, ahead=0, behind=3), "it has 3 commit(s) that are not on the branch"),
            ("unknown", [missing, *self.base(MOVED)], "o/r has no such commit"),
        ):
            with self.subTest(case=case):
                self.route([*routes, *self.GREEN])
                done = self.run_cmd(self.entries()[0], *MERGE_LINE)
                self.assertEqual((done.returncode, self.merges()), (1, 0), done.stdout + done.stderr)
                self.assertIn(f"--evidence-base {MEASURED} is not a commit of main (tip {MOVED}): {why}", done.stderr)
                self.assertNotIn("moved", done.stdout + done.stderr)

    def test_a_read_that_fails_is_unread_and_only_the_last_one_refuses(self) -> None:
        down = "gh: Service Unavailable (HTTP 503)\n"
        for case, routes in (
            ("refs", [(["MergeBuildRefs"], 1, "", down), *self.base(MOVED)]),
            ("no base ref", [(["MergeBuildRefs"], 0, f"OPEN\tmain\t-\t-\t{H}\t{H}\ttopic\to/r\n", ""), *self.base(MOVED)]),
            ("compare", [([f"compare/{MEASURED}..."], 1, "", down), *self.base(MOVED)]),
            ("counts", self.base(MOVED, doc={"ahead_by": None})),
            ("no difference", self.base(MOVED, ahead=0)),
        ):
            with self.subTest(case=case):
                self.route([*routes, *self.GREEN])
                done = self.run_cmd(self.entries()[0], *MERGE_LINE)
                self.assertEqual((done.returncode, self.merges()), (3, 0), done.stdout + done.stderr)
                self.assertIn("Going on; the last read before the merge call decides.", done.stderr)
                self.assertRegex(done.stderr.splitlines()[-1], f"NOT merging o/r#7: whether .* past --evidence-base {MEASURED} is UNREAD")
                self.assertNotIn("has moved", done.stdout + done.stderr)
        self.route([*self.base(), *self.GREEN])
        failed = os.path.join(self.dir, "failed")
        self.before_gh(f"if 'MergeBuildRefs' in ' '.join(sys.argv) and not os.path.exists({failed!r}):\n"
                       f"    open({failed!r}, 'w').close()\n    sys.stderr.write({down!r})\n    sys.exit(1)\n")
        done = self.run_cmd(self.entries()[0], *MERGE_LINE)
        self.assertEqual((done.returncode, self.merges()), (0, 1), done.stdout + done.stderr)
        self.assertEqual(done.stderr.count("is UNREAD"), 1)

    def test_a_list_that_could_not_be_read_still_refuses(self) -> None:
        cases: tuple[tuple[dict[str, object], str], ...] = (
            ({"files": None}, "Their changed paths are UNREAD, which is not 'none'."),
            ({"files": [{"filename": f"f{n}"} for n in range(300)]}, "They change 300 path(s) (GitHub's 300-file cap: there may be more)"),
            ({"commits": None}, "and 2 more, UNREAD"),
        )
        for over, said in cases:
            with self.subTest(said=said):
                self.route([*self.base(MOVED, doc=over), *self.GREEN])
                done = self.run_cmd(self.entries()[0], *MERGE_LINE)
                self.assertEqual((done.returncode, self.merges()), (1, 0), done.stdout + done.stderr)
                self.assertIn(said, done.stdout)

    def test_every_page_of_commits_is_listed_and_one_that_fails_is_said(self) -> None:
        old = [{"sha": f"{n:040x}", "commit": {"message": f"Commit {n}"}} for n in range(100)]
        first = self.base(MOVED, ahead=102, doc={"commits": old})
        new = {"ahead_by": 102, "behind_by": 0, "files": None,
               "commits": [{"sha": MOVED, "commit": {"message": m}} for m in ("Last but one", "The newest")]}
        for rc, out, said in ((0, json.dumps(new) + "\n", '"Last but one"\n!!!   f2f2f2f2f2f2 "The newest"\n!!! They change 3 path(s)'),
                              (1, "", '"Commit 99"\n!!!   and 2 more, UNREAD\n!!! They change 3 path(s)')):
            with self.subTest(rc=rc):
                self.route([([f"compare/{MEASURED}...", "&page=2"], rc, out, "gh: HTTP 503\n" if rc else ""), *first, *self.GREEN])
                done = self.run_cmd(self.entries()[0], *MERGE_LINE)
                self.assertEqual((done.returncode, self.merges()), (1, 0), done.stdout + done.stderr)
                self.assertIn(f"main has moved 102 commit(s) past --evidence-base {MEASURED}", done.stderr)
                self.assertIn(said, done.stdout)
                self.assertFalse(any("&page=3" in " ".join(c) for c in self.calls()))

    def test_what_the_option_cannot_judge_is_refused(self) -> None:
        self.route([*self.base(), *self.GREEN])
        for args, said in (
            (["--evidence-base", MEASURED[:12]], f"the evidence was measured against, not {MEASURED[:12]}."),
            (["--evidence-base", "origin/main"], "not origin/main."),
            (["--evidence-base"], "not ''."),
            (["--evidence-base="], "not ''."),
            (["--evidence-base", MEASURED, f"--evidence-base={MOVED}"], "given twice"),
            (["--evidence-base", MEASURED, "--", "--auto"], "cannot be combined with --auto"),
        ):
            with self.subTest(args=args):
                done = self.run_cmd(self.entries()[0], "merge", "o/r#7", *args)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn(said, done.stderr)
                self.assertEqual(self.calls(), [], "and nothing is read")
        self.route([(["mergeQueue"], 0, "MQ_1\n", ""), *self.base(), *self.GREEN])
        done = self.run_cmd(self.entries()[0], *MERGE_LINE)
        self.assertEqual((done.returncode, self.merges()), (1, 0), done.stdout + done.stderr)
        self.assertIn("main has a merge queue, so `gh pr merge` would ENQUEUE", done.stderr)
        self.assertIn("a merge with --evidence-base lands the gated head now", done.stderr)

    def test_a_push_the_last_look_shows_the_pr_lagging_is_refused(self) -> None:
        """Its answer is newer than the branch tip's own last read, which agreed."""
        self.route([*self.base(branch="d3" * 20), *self.GREEN])
        done = self.run_cmd(self.entries()[0], *MERGE_LINE)
        self.assertEqual((done.returncode, self.merges()), (1, 0), done.stdout + done.stderr)
        self.assertIn(f"{H} is NOT its branch's tip", done.stderr)

    def test_a_merge_github_deferred_is_taken_back(self) -> None:
        self.route([(["merged=\\(.merged)"], 0, f"merged=false state=open\t{H}\t-\ttrue\n", ""), *self.base(), *self.GREEN])
        done = self.run_cmd(self.entries()[0], *MERGE_LINE)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("a merge with --evidence-base is never deferred", done.stderr)
        self.assertEqual([("--disable-auto" in call) for call in self.calls() if call[:2] == ["pr", "merge"]], [False, True])

    def test_a_pr_already_merged_is_confirmed_not_read_as_a_moved_base(self) -> None:
        self.route([*self.base(MOVED, state="MERGED"), *self.GREEN])
        done = self.run_cmd(self.entries()[0], *MERGE_LINE)
        self.assertEqual((done.returncode, self.merges()), (0, 0), done.stdout + done.stderr)
        self.assertIn("merged=true", done.stdout)


class Holds(MergeCase):
    def test_a_blocking_checkpoint_holds_the_merge_and_an_override_posts_first(self) -> None:
        comments = (["issues/7/comments?per_page=100"], 0, json.dumps([posted("at-open", "aaaaaaaa", BLOCKING)]) + "\n", "")
        post = (When(prefix=("api", "-X", "POST")), 0, "https://github.com/o/r/pull/7#issuecomment-9\n", "")
        for entry in self.entries():
            with self.subTest(entry=entry[0], case="held"):
                self.route([comments, *hexed(GREEN)])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"REFUSING to merge o/r#7 at {H[:8]}: the review checkpoint holds it", done.stderr)
                self.assertIn(f"CONFIRM_REQUEST 7 {H}", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], case="over"):
                self.route([post, comments, *hexed(GREEN)])
                done = self.run_cmd(entry, "merge", "o/r#7", "--over-checkpoint", "the maintainer cleared it")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                writes = [i for i, c in enumerate(self.calls()) if c[:3] == ["api", "-X", "POST"] or c[:2] == ["pr", "merge"]]
                self.assertEqual([self.calls()[i][:2] for i in writes], [["api", "-X"], ["pr", "merge"]], "the post, then the merge")
                body = [a for a in self.calls()[writes[0]] if a.startswith("body=")][0]
                self.assertIn("the maintainer cleared it", body)
            with self.subTest(entry=entry[0], case="cleared"):
                cleared = json.dumps([posted("at-open", "aaaaaaaa", BLOCKING), posted("confirm", H, "VERDICT: clean")])
                self.route([(["issues/7/comments?per_page=100"], 0, cleared + "\n", ""), *hexed(GREEN)])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_stale_confirm_refuses_before_the_base_and_the_build(self) -> None:
        """ludics#2246: with a merge-build config, a held head ends on the read before the build, in the
        words of the read before the call. An override is not refused there and posts nothing yet."""
        stale = json.dumps([posted("at-open", "aaaaaaaa", BLOCKING), posted("confirm", "0123abcd", "VERDICT: clean")])
        comments: Route = (["issues/7/comments?per_page=100"], 0, stale + "\n", "")
        config: Route = (["contents/.github/ship-pr-merge-build"], 0, "command touch built\ntrigger always\n", "")
        entry = self.entries()[0]
        self.route([comments, *hexed(GREEN)])
        plain = self.run_cmd(entry, "merge", "o/r#7")
        self.route([config, comments, *hexed(GREEN)])
        held = self.run_cmd(entry, "merge", "o/r#7")
        self.assertEqual((held.returncode, held.stderr.splitlines()[-1]), (1, plain.stderr.splitlines()[-1]))
        self.assertIn("the newest names another head, 0123abcd", held.stderr)
        self.assertFalse(any("compare/" in " ".join(c) for c in self.calls()), "the base's drift, which a build needs, is not read")
        self.route([config, comments, *hexed(GREEN)])
        over = self.run_cmd(entry, "merge", "o/r#7", "--over-checkpoint", "the maintainer cleared it")
        self.assertNotIn("the review checkpoint holds it", over.stderr)
        self.assertNotEqual(over.returncode, 0, "no clone here to build in: " + over.stdout + over.stderr)
        self.assertEqual([c for c in self.calls() if c[:3] == ["api", "-X", "POST"]], [])

    def test_an_open_thread_or_owed_evidence_refuses_before_the_base_and_the_build(self) -> None:
        """ludics#2271: with a merge-build config, both end on the read before the build, in the words of the
        read before the call, and no --over-checkpoint skips them."""
        node = {"id": "T1", "isResolved": False, "path": "a.ml", "comments": {"nodes": [{"databaseId": 41, "author": {"login": "codex"}}]}}
        thread: Route = (["reviewThreads"], 0, json.dumps({"totalCount": 1, "pageInfo": {"hasNextPage": False, "endCursor": None},
                                                           "nodes": [node]}) + "\n", "")
        finding: Route = (["issues/7/comments?per_page=100"], 0,
                          json.dumps([{"html_url": "u", "body": f"{evidence.PREFIX} finding cmp head={H} run=rog:/c"}]) + "\n", "")
        config: Route = (["contents/.github/ship-pr-merge-build"], 0, "command touch built\ntrigger always\n", "")
        entry = self.entries()[0]
        for hold, said in ((thread, "1 review thread(s) still UNRESOLVED"), (finding, "`cmp` ended with a finding nobody has answered")):
            self.route([hold, *hexed(GREEN)])
            plain = self.run_cmd(entry, "merge", "o/r#7")
            for args in ((), ("--over-checkpoint", "the maintainer cleared it")):
                with self.subTest(said=said, args=args):
                    self.route([config, hold, *hexed(GREEN)])
                    held = self.run_cmd(entry, "merge", "o/r#7", *args)
                    self.assertEqual((held.returncode, held.stderr.splitlines()[-1]), (1, plain.stderr.splitlines()[-1]))
                    self.assertIn(said, held.stderr)
                    self.assertFalse(any("compare/" in " ".join(c) for c in self.calls()), "the base's drift is not read")
                    self.assertEqual([c for c in self.calls() if c[:3] == ["api", "-X", "POST"]], [])

    def test_a_coordinators_hold_stops_the_merge_until_its_comment_is_deleted(self) -> None:
        """The comment issue-wave's references/shared-library.md has a coordinator post on every
        other PR (#2300), spelled as the page spells it: it names no head, so a push does not lift it, and no
        option goes over it."""
        comment = {"html_url": "u", "body": "ship-pr-evidence: owes coordinator-hold-post-no-result\n\nThe coordinator"
                                            " holds this merge while a shared library is updated.\n"}
        for comments, args, rc in (([comment], (), 1), ([comment], ("--over-checkpoint", "it was cleared"), 1), ([], (), 0)):
            with self.subTest(comments=len(comments), args=args):
                self.route([(["issues/7/comments?per_page=100"], 0, json.dumps(comments) + "\n", ""), *hexed(GREEN)])
                done = self.run_cmd(self.entries()[0], "merge", "o/r#7", *args)
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertEqual("`coordinator-hold-post-no-result` has no result" in done.stderr, rc == 1, done.stderr)
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 0 if rc else 1)

    def test_a_hold_read_that_fails_early_decides_nothing(self) -> None:
        """ludics#2271: each early read's one failure is noted and the later read merges; with no config the
        same failure is the read before the call, and refuses."""
        for needle in ("reviewThreads", "issues/7/comments", "pulls/7/files"):
            config = "requires-grammar 6\ncommand true\ninput none.c\nevidence gpu run it\nevidence-input gpu sched/*\n"
            for listed, rc in ((True, 0), (False, 3)):
                if needle == "pulls/7/files" and not listed:
                    continue  # read for the config's list alone
                with self.subTest(needle=needle, listed=listed):
                    routes: list[Route] = [(["contents/.github/ship-pr-merge-build"], 0, config, "")] if listed else []
                    self.route([*routes, *GREEN, *self._pr_routes("doc/a.md")])
                    failed = os.path.join(self.dir, f"failed-{needle.replace('/', '-')}-{listed}")
                    self.before_gh(f"if {needle!r} in ' '.join(sys.argv) and not os.path.exists({failed!r}):\n"
                                   f"    open({failed!r}, 'w').close()\n"
                                   "    sys.stderr.write('gh: HTTP 503\\n')\n    sys.exit(1)\n")
                    done = self.run_cmd(self.entries()[0], "merge", "o/r#7")
                    self.plain_gh()
                    self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                    self.assertTrue(os.path.exists(failed), "the read was made")
                    self.assertEqual(done.stderr.count("EARLY READ of o/r#7's holds failed"), 1 if listed else 0, done.stderr)
                    self.assertEqual("NOT merging" in done.stderr, not listed)

    def test_measurement_checkpoint_holds_moved_head_and_override_clears(self) -> None:
        older = "aaaaaaaa" + "0" * 32
        same_prefix = H[:8] + "9" * 32
        post = (When(prefix=("api", "-X", "POST")), 0, "https://github.com/o/r/pull/7#issuecomment-10\n", "")
        for entry in self.entries():
            with self.subTest(entry=entry[0], case="moved-after-clean-at-open"):
                stale = json.dumps([posted("at-open", older, "VERDICT: clean", acceptance="measurement")])
                self.route([(["issues/7/comments?per_page=100"], 0, stale + "\n", ""), *hexed(GREEN)])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("measurement acceptance is head-bound", done.stderr)
                self.assertIn(f"CONFIRM_REQUEST 7 {H}", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], case="same-sha8-prefix-holds"):
                collision = json.dumps([posted("at-open", same_prefix, "VERDICT: clean", acceptance="measurement")])
                self.route([(["issues/7/comments?per_page=100"], 0, collision + "\n", ""), *hexed(GREEN)])
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], case="over-checkpoint-on-moved-head"):
                stale = json.dumps([posted("at-open", older, "VERDICT: clean", acceptance="measurement")])
                self.route([post, (["issues/7/comments?per_page=100"], 0, stale + "\n", ""), *hexed(GREEN)])
                done = self.run_cmd(entry, "merge", "o/r#7", "--over-checkpoint", "coordinator accepted prior head")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                writes = [i for i, c in enumerate(self.calls()) if c[:3] == ["api", "-X", "POST"] or c[:2] == ["pr", "merge"]]
                self.assertEqual([self.calls()[i][:2] for i in writes], [["api", "-X"], ["pr", "merge"]])
            with self.subTest(entry=entry[0], case="cleared-confirm-exact-head"):
                cleared = json.dumps([posted("at-open", older, "VERDICT: clean", acceptance="measurement"),
                                      posted("confirm", H, "VERDICT: clean", acceptance="measurement")])
                self.route([(["issues/7/comments?per_page=100"], 0, cleared + "\n", ""), *hexed(GREEN)])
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

    @staticmethod
    def _onto_tip(path: str) -> list[Route]:
        """What the gate compares (measurement.py), ahead of GREEN's drift compare: the base's live tip, its
        renames up to there, and the PR's own one file."""
        tip = "b1" * 20
        return [(["repos/o/r/git/ref/heads/main"], 0, tip + "\n", ""),
                ([f"compare/headsha...{tip}", '.status == "renamed"'], 0, json.dumps({"n": 0, "r": [], "m": tip}) + "\n", ""),
                ([f"compare/{tip}...headsha"], 0, json.dumps({"merge_base_commit": {"sha": tip}, "files": [{"filename": path}]}) + "\n", "")]

    def test_a_measurements_declared_inputs_hold_the_merge_until_its_owner_lands(self) -> None:
        """The same head waits through the window and the owner's PR, then merges."""
        entry = self.entries()[0]
        self.route([*self._onto_tip("bench/a/run.py"), *GREEN, *self._pr_routes("bench/a/run.py")])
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
        self.route([(listing, 0, json.dumps([owner]), ""), *self._onto_tip("bench/a/run.py"), *GREEN, *self._pr_routes("bench/a/run.py")])
        anchor = self._measuring("concluded")
        done = self.run_cmd(entry, "merge", "o/r#7", **anchor)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("owner PR #8", done.stderr)
        self.assertNotIn("--after-execution", done.stderr)
        self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
        self.route([(listing, 0, "[]", ""), *self._onto_tip("bench/a/run.py"), *GREEN, *self._pr_routes("bench/a/run.py")])
        done = self.run_cmd(entry, "merge", "o/r#7", **anchor)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("MEASUREMENT INPUTS UNREAD", done.stderr, "released by owner closure, not by an unread registry")
        self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]],
                         [["pr", "merge", "7", "--repo", "o/r", "--match-head-commit", "headsha", "--merge"]])
        self.assertFalse(any("git/ref/heads/main" in " ".join(c) for c in self.calls()), "no candidate, no files read")

    def test_a_concluded_measurements_hold_refuses_before_the_build_and_a_live_one_is_named(self) -> None:
        """ludics#2293, through the real entry and a local anchor: the refusal is the late read's, word for
        word; a live hold is named, and the merge goes on to its build, which has no clone here."""
        owner = {"number": 8, "state": "open", "head": {"ref": "claude/w1-1", "repo": {"full_name": "o/r"}},
                 "base": {"repo": {"full_name": "o/r"}}}
        config: Route = (["contents/.github/ship-pr-merge-build"], 0, "command touch built\ntrigger always\n", "")
        routes = [(["pulls?state=open&per_page=100"], 0, json.dumps([owner]), ""), *self._onto_tip("bench/a/run.py"),
                  (["commits/main"], 0, "b1" * 20 + "\n", ""), *GREEN, *self._pr_routes("bench/a/run.py")]
        entry, anchor = self.entries()[0], self._measuring("concluded")
        self.route(routes)
        late = self.run_cmd(entry, "merge", "o/r#7", **anchor)
        self.assertIn("this PR changes protected measurement inputs", late.stderr.splitlines()[-1])
        self.route([config, *routes])
        early = self.run_cmd(entry, "merge", "o/r#7", **anchor)
        self.assertEqual((early.returncode, early.stderr.splitlines()[-1]), (1, late.stderr.splitlines()[-1]))
        live = self.run_cmd(entry, "merge", "o/r#7", **self._measuring())
        self.assertIn("HELD: o/r#7 at headsha, before its merge build: this PR changes protected measurement inputs"
                      " — measurement window wv-t1-box-m1", live.stderr)
        self.assertNotIn("REFUSING", live.stderr)
        self.assertIn("asks for a build of the merge commit, and this merge does not run inside a git checkout",
                      live.stderr.splitlines()[-1], "the build began")

    def test_a_path_on_the_projects_list_owes_a_result_at_the_head(self) -> None:
        """THE EVIDENCE LIST (mergebuild.py, #1966) through the real entries: refused without the result,
        merged with it or when the PR changes no listed path, and never merged on unread files."""
        config = "requires-grammar 6\ncommand true\ninput none.c\nevidence gpu run the schedule tests\nevidence-input gpu sched/*\n"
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

    def test_a_pr_that_merged_its_base_in_owes_only_its_own_evidence(self) -> None:
        """#2412: GitHub's stored list gives the PR a listed path of the base's. The comparison with the base's
        tip decides; where it is cut the stored list stands, and the refusal names the change of base."""
        config = "requires-grammar 6\ncommand true\ninput none.c\nevidence gpu run it\nevidence-input gpu sched/*\n"
        tip = "c3" * 20
        for case, own, rc in (("its own", ["tools/x.sh"], 0), ("listed", ["sched/b.ml"], 1),
                              ("cut", [f"doc/{i}" for i in range(300)], 1)):
            with self.subTest(case):
                self.route([(["contents/.github/ship-pr-merge-build"], 0, config, ""),
                            (["repos/o/r/git/ref/heads/main"], 0, tip + "\n", ""),
                            ([f"compare/{tip}...{H}"], 0, json.dumps({"files": [{"filename": path} for path in own]}) + "\n", ""),
                            *hexed([*GREEN, *self._pr_routes("sched/a.ml")])])
                done = self.run_cmd(self.entries()[0], "merge", "o/r#7", "--override", "the build is elsewhere")
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertEqual("`gpu` (the project's list: 'run it') has no result" in done.stderr, rc == 1)
                self.assertEqual("`gh pr edit 7 --repo o/r --base <another branch at the base's tip>`" in done.stderr, case == "cut")
                self.assertEqual(len([c for c in self.calls() if c[:2] == ["pr", "merge"]]), 1 - rc)

    def test_a_settings_only_measurement_releases_its_inputs_at_conclusion(self) -> None:
        """ludics#1923: the owner's PR stays open throughout, and only the conclusion releases."""
        entry = self.entries()[0]
        owner = {"number": 8, "state": "open", "head": {"ref": "claude/w1-1", "repo": {"full_name": "o/r"}},
                 "base": {"repo": {"full_name": "o/r"}}}
        for state, rc in (("running", 1), ("concluded", 0)):
            with self.subTest(state=state):
                self.route([(["pulls?state=open&per_page=100"], 0, json.dumps([owner]), ""), *self._onto_tip("bench/a/run.py"), *GREEN,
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
                self.route([post, *self._onto_tip(path), *GREEN, *self._pr_routes(path, ref)])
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


class BeforeTheBuild(unittest.TestCase):
    """ludics#2293 in-process, from the drift to the merge call: the real gates over a listing the test
    holds and a fake gh, with a build that may change the listing while it runs. The clone's trial merge
    is test_prreview_assignedrun.py's, so a run listed here is one that conflicts."""

    MEASURING, RUN = "wv-m1", "wv-r1"

    def setUp(self) -> None:
        self.gh: list[str] = []
        self.events: list[str] = []
        self.err = io.StringIO()
        self.listings: list[list[dict[str, Any]] | measurement.NotRead] = []
        self.unread_files = False

    def record(self, rid: str, kind: str, state: str) -> dict[str, Any]:
        """One listed record: a measurement of ``bench/`` whose owner's PR is open, or a correctness run."""
        request = {"repository": "o/r", "kind": kind, "wave": "wv", "worker": "w1", "execution_host": "box", "purpose": "p"}
        measured = {"inputs": ["bench/"], "owner_branch": "claude/w1-1", "verdict": "pass"} if kind == "measurement" else {}
        return {"request_id": rid, "state": state, "request": request, "created_at": "2026-12-10T10:00:00+00:00", **measured}

    def answer(self, _name: str, args: Sequence[str]) -> proc.Completed:
        call = " ".join(args)
        self.gh.append(call)
        side = {"repo": {"full_name": "o/r"}}
        pull = {"head": {"sha": "headsha", "ref": "topic", **side}, "base": {"ref": "main", "sha": "basesha", **side},
                "changed_files": 1}
        if args[:3] == ["api", "-X", "POST"]:
            self.events.append("post")
            return proc.Completed(0, "https://github.com/o/r/pull/7#issuecomment-1\n", "")
        if "pulls/7/files" in call or f"compare/{'b1' * 20}...headsha" in call:
            if self.unread_files and "built" not in self.events:
                return proc.Completed(1, "", "gh: HTTP 503\n")
            rows = [{"filename": "bench/run.py"}]
            return proc.Completed(0, json.dumps(rows if "pulls/7/files" in call else
                                   {"merge_base_commit": {"sha": "b1" * 20}, "files": rows}), "")
        if "git/ref/heads/main" in call:
            return proc.Completed(0, "b1" * 20 + "\n", "")
        if f"compare/headsha...{'b1' * 20}" in call:
            return proc.Completed(0, json.dumps({"n": 0, "r": [], "m": "b1" * 20}), "")
        if "pulls?state=open" in call:
            return proc.Completed(0, json.dumps([{**pull, "number": 8, "state": "open",
                                                  "head": {"ref": "claude/w1-1", **side}}]), "")
        if call == "api repos/o/r/pulls/7":
            return proc.Completed(0, json.dumps(pull), "")
        raise AssertionError(f"unexpected gh call: {call}")

    def merge(self, before: list[dict[str, Any]] | measurement.NotRead, after: list[dict[str, Any]] | measurement.NotRead,
              *, builds: bool = True, over_measurement: str = "", over_run: str = "") -> cli.Exit | None:
        """One merge that reads ``before`` ahead of its build and ``after`` from then on; its refusal, if any."""
        self.gh, self.events, self.err, self.listings = [], [], io.StringIO(), []
        session = GhSession(Config(repo="o/r", reviewer="r", round_threshold=None, round_gap=0, api_attempts=1, api_backoff=0),
                            run=self.answer, sleep=lambda _s: None)
        merge = Merge(session, "o/r", "7", load_gate_config({}), FuncClock(),
                      Options("7", over_measurement=over_measurement, over_run=over_run))
        merge.gate.check_sha = "headsha"
        merge.build_config = BuildConfig("make", ("*.c",))
        shared = ["a.c"] if builds else []

        def listing(_env: object) -> list[dict[str, Any]] | measurement.NotRead:
            self.listings.append(after if "built" in self.events else before)
            return self.listings[-1]

        def build(*_: object, **__: object) -> None:
            self.events.append("built")

        def runs(_s: object, _r: str, _n: str, _h: str, records: list[dict[str, Any]], *_: object) -> assignedrun.Checked:
            return assignedrun.Checked(tuple(assignedrun.Hold(r, "a" * 40, ("a.c",))
                                             for r in assignedrun.candidates(records, "o/r")))

        def call(*_: object) -> None:
            merge.pre_merge_reads(None, None, resend=False)
            merge.pre_merge_reads(None, None, resend=True)
            self.events.append("merged")

        with (
            mock.patch.object(merge, "drift", return_value=Drift(0, "main", "headsha", "b1" * 20, overlap=shared,
                                                                 pr_paths=["a.c"], base_paths=["a.c"])),
            mock.patch.object(merge.multi, "warn"), mock.patch.object(merge.series, "warn"),
            mock.patch.object(merge_mod, "merge_threads_gate"), mock.patch.object(merge_mod, "read_comments", return_value=[]),
            mock.patch.object(merge, "evidence_gate"), mock.patch.object(merge, "refuse_merge_queue"),
            mock.patch.object(merge, "branch_tip_gate"), mock.patch.object(merge_mod, "merge_build", side_effect=build),
            mock.patch.object(merge, "merge_call", side_effect=call),
            mock.patch.object(measurement, "read_records", side_effect=listing), mock.patch.object(assignedrun, "gate", side_effect=runs),
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.err),
        ):
            try:
                merge.build_and_call("headsha", None)
            except cli.Exit as refusal:
                return refusal
        return None

    def test_a_concluded_measurements_hold_refuses_with_nothing_built(self) -> None:
        concluded = self.record(self.MEASURING, "measurement", "concluded")
        live = self.record("wv-m2", "measurement", "running")
        for records in ([concluded], [live, concluded]):
            with self.subTest(records=len(records)):
                early = self.merge(records, records)
                self.assertEqual(self.events, [])
                late = self.merge([], records)
                self.assertEqual(self.events, ["built"])
                assert early is not None and late is not None
                self.assertEqual((early.rc, early.message), (1, late.message))
                self.assertIn("owner PR #8", early.message)

    def test_a_live_hold_is_named_and_only_the_late_read_refuses_it(self) -> None:
        for rid, kind, said in ((self.MEASURING, "measurement", "this PR changes protected measurement inputs"),
                                (self.RUN, "correctness", "this merge would conflict with an assigned run")):
            live = [self.record(rid, kind, "running")]
            for after, ended in (([], True), (live, False)):
                with self.subTest(kind=kind, ended=ended):
                    refusal = self.merge(live, after)
                    self.assertEqual(self.events, ["built", "merged"] if ended else ["built"])
                    self.assertEqual(self.err.getvalue().count(f"HELD: o/r#7 at headsha, before its merge build: {said}"), 1)
                    self.assertIn(rid, self.err.getvalue())
                    if not ended:
                        assert refusal is not None
                        self.assertEqual(refusal.rc, 1)
                        self.assertIn(f"REFUSING to merge o/r#7 at headsha: {said}", refusal.message)

    def test_an_override_is_named_early_and_posted_once_by_the_late_read(self) -> None:
        why = "it is run again"
        for flag, record in (("--over-measurement", self.record(self.MEASURING, "measurement", "concluded")),
                             ("--over-measurement", self.record(self.MEASURING, "measurement", "running")),
                             ("--over-run", self.record(self.RUN, "correctness", "running"))):
            measured, run = (why, "") if flag == "--over-measurement" else ("", why)
            with self.subTest(flag=flag, state=record["state"]):
                self.assertIsNone(self.merge([record], [record], over_measurement=measured, over_run=run))
                self.assertEqual(self.events, ["built", "post", "merged"])
                self.assertEqual(self.err.getvalue().count(f"{flag} goes over it"), 1)
                self.assertIsNone(self.merge([record], [], over_measurement=measured, over_run=run))
                self.assertEqual(self.events, ["built", "merged"], "the hold ended during the build: nothing is posted")
                self.assertEqual(self.err.getvalue().count("nothing is posted"), 1)

    def test_an_early_read_that_fails_is_said_and_decides_nothing(self) -> None:
        down, live = measurement.NotRead("anchor down"), [self.record(self.MEASURING, "measurement", "running")]
        self.assertIsNone(self.merge(down, []))
        self.assertEqual(self.events, ["built", "merged"])
        self.assertEqual(self.err.getvalue().count("EARLY READ of o/r#7's holds failed"), 1)
        self.assertNotIn("MEASUREMENT INPUTS UNREAD", self.err.getvalue(), "the late read answered")
        self.assertIsNone(self.merge(down, down))
        self.assertEqual(self.err.getvalue().count("MEASUREMENT INPUTS UNREAD: anchor down"), 1, "said by the late read, as before")
        refusal = self.merge(down, live)
        assert refusal is not None
        self.assertEqual((refusal.rc, self.events), (1, ["built"]))
        self.unread_files = True
        refusal = self.merge(live, live)
        assert refusal is not None
        self.assertEqual((refusal.rc, self.events), (1, ["built"]))
        self.assertIn("It said: a measurement of o/r declares protected inputs", self.err.getvalue())
        self.assertNotIn("NOT merging", self.err.getvalue())

    def test_what_the_look_costs_and_that_a_merge_under_no_hold_says_nothing_new(self) -> None:
        """The late reads are two here: an attempt and a resend."""
        self.assertIsNone(self.merge([], []))
        self.assertEqual((self.gh, len(self.listings), self.err.getvalue()), ([], 3, ""))
        self.assertIsNone(self.merge([self.record(self.MEASURING, "measurement", "running")], []))
        self.assertEqual(len(self.gh), 6, "the PR and its base's tip twice, its files, the base's renames")
        self.assertIsNone(self.merge(measurement.NotRead(""), measurement.NotRead("")))
        self.assertEqual((self.gh, self.err.getvalue()), ([], ""), "no fleet box")
        refusal = self.merge([], [self.record(self.MEASURING, "measurement", "concluded")], builds=False)
        assert refusal is not None
        self.assertEqual(len(self.listings), 1, "no build is due: only the late read, which refuses the attempt")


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

"""What holds a merge before its call, end to end: the review checkpoint, a measurement's inputs, the
project's evidence list, an assigned run, the branch's tip, and where ``--override`` is announced; and
checkpoint.py's reading of the posts on their own.

The fixture is merge_harness.MergeCase. test_prreview_merge.py holds the merge call itself. The module
sorts after test_prreview_mergedry.py, whose shard has room for it (#2160).
"""

import json
import os
import unittest
from collections.abc import Sequence

from ludics.prreview import evidence
from ludics.prreview.checkpoint import Post, comment_id, headed, heading, hold_of, parse_verdict, post_of
from ludics.tests.fake import When
from ludics.tests.merge_harness import GREEN, MergeCase, PY, Route

H = "1f230a8f" + "5" * 32  # a hex head: a checkpoint heading names its sha8


def posted(kind: str, head: str, verdict: str, label: str = "Claude Opus 5.5 review checkpoint", acceptance: str = "") -> dict[str, str]:
    """A checkpoint post as ``wave review`` writes it (checkpoint.py's THE POSTED FORM)."""
    return {"html_url": f"https://github.com/o/r/pull/7#{kind}-{head[:8]}",
            "body": f"{heading(kind, head, acceptance)}\n\nA finding.\n\n{verdict}\n\n(Posted by the wave coordinator, {label})"}


BLOCKING = "VERDICT: blocking (1 blocking, 0 suggestions)"


class Holds(MergeCase):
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

    def test_a_stale_confirm_refuses_before_the_base_and_the_build(self) -> None:
        """ludics#2246: with a merge-build config, a held head ends on the read before the build, in the
        words of the read before the call. An override is not refused there and posts nothing yet."""
        hexed: list[Route] = [(w if isinstance(w, When) else [n.replace("headsha", H) for n in w], rc, out.replace("headsha", H), err)
                              for w, rc, out, err in GREEN]
        stale = json.dumps([posted("at-open", "aaaaaaaa", BLOCKING), posted("confirm", "0123abcd", "VERDICT: clean")])
        comments: Route = (["issues/7/comments?per_page=100"], 0, stale + "\n", "")
        config: Route = (["contents/.github/ship-pr-merge-build"], 0, "command touch built\ntrigger always\n", "")
        entry = self.entries()[0]
        self.route([comments, *hexed])
        plain = self.run_cmd(entry, "merge", "o/r#7")
        self.route([config, comments, *hexed])
        held = self.run_cmd(entry, "merge", "o/r#7")
        self.assertEqual((held.returncode, held.stderr.splitlines()[-1]), (1, plain.stderr.splitlines()[-1]))
        self.assertIn("the newest names another head, 0123abcd", held.stderr)
        self.assertFalse(any("compare/" in " ".join(c) for c in self.calls()), "the base's drift, which a build needs, is not read")
        self.route([config, comments, *hexed])
        over = self.run_cmd(entry, "merge", "o/r#7", "--over-checkpoint", "the maintainer cleared it")
        self.assertNotIn("the review checkpoint holds it", over.stderr)
        self.assertNotEqual(over.returncode, 0, "no clone here to build in: " + over.stdout + over.stderr)
        self.assertEqual([c for c in self.calls() if c[:3] == ["api", "-X", "POST"]], [])

    def test_an_open_thread_or_owed_evidence_refuses_before_the_base_and_the_build(self) -> None:
        """ludics#2271: with a merge-build config, both end on the read before the build, in the words of the
        read before the call, and no --over-checkpoint skips them."""
        hexed: list[Route] = [(w if isinstance(w, When) else [n.replace("headsha", H) for n in w], rc, out.replace("headsha", H), err)
                              for w, rc, out, err in GREEN]
        node = {"id": "T1", "isResolved": False, "path": "a.ml", "comments": {"nodes": [{"databaseId": 41, "author": {"login": "codex"}}]}}
        thread: Route = (["reviewThreads"], 0, json.dumps({"totalCount": 1, "pageInfo": {"hasNextPage": False, "endCursor": None},
                                                           "nodes": [node]}) + "\n", "")
        finding: Route = (["issues/7/comments?per_page=100"], 0,
                          json.dumps([{"html_url": "u", "body": f"{evidence.PREFIX} finding cmp head={H} run=rog:/c"}]) + "\n", "")
        config: Route = (["contents/.github/ship-pr-merge-build"], 0, "command touch built\ntrigger always\n", "")
        entry = self.entries()[0]
        for hold, said in ((thread, "1 review thread(s) still UNRESOLVED"), (finding, "`cmp` ended with a finding nobody has answered")):
            self.route([hold, *hexed])
            plain = self.run_cmd(entry, "merge", "o/r#7")
            for args in ((), ("--over-checkpoint", "the maintainer cleared it")):
                with self.subTest(said=said, args=args):
                    self.route([config, hold, *hexed])
                    held = self.run_cmd(entry, "merge", "o/r#7", *args)
                    self.assertEqual((held.returncode, held.stderr.splitlines()[-1]), (1, plain.stderr.splitlines()[-1]))
                    self.assertIn(said, held.stderr)
                    self.assertFalse(any("compare/" in " ".join(c) for c in self.calls()), "the base's drift is not read")
                    self.assertEqual([c for c in self.calls() if c[:3] == ["api", "-X", "POST"]], [])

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
                    os.replace(os.path.join(self.dir, "gh-plain"), os.path.join(self.dir, "gh"))
                    self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                    self.assertTrue(os.path.exists(failed), "the read was made")
                    self.assertEqual(done.stderr.count("EARLY READ of o/r#7's holds failed"), 1 if listed else 0, done.stderr)
                    self.assertEqual("NOT merging" in done.stderr, not listed)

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

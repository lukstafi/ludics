"""assignedrun.py, merge's ASSIGNED RUNS (ludics#1964): which records are candidates, whose PR it is,
and the outcome over real git histories -- a bare remote, a clone and a stubbed GitHub. The refusal
through ``pr-review.sh merge`` and a real local registry is test_prreview_mergeholds.py's ``Holds``."""

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Sequence
from typing import Any

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.prreview import assignedrun as a
from ludics.prreview.core import GhOk, GhResult, GhUnanswered
from ludics.tests.fake import failing_git

TEXT = "".join(f"line {n}\n" for n in range(1, 30))


class Repo:
    """A bare remote ``o/r.git`` whose ``main`` holds files ``a`` and ``b``, and a clone of it."""

    def __init__(self, top: str) -> None:
        self.remote, self.clone = os.path.join(top, "o", "r.git"), os.path.join(top, "clone")
        self.work = os.path.join(top, "work")
        os.makedirs(self.remote)
        self.git(self.remote, "init", "--quiet", "--bare", "--initial-branch=main")
        # As GitHub does: a commit no ref names any longer is still served by its SHA.
        self.git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.git(top, "clone", "--quiet", self.remote, self.work)
        self.git(self.work, "checkout", "--quiet", "-B", "main")
        self.base = self.commit("main", {"a": TEXT, "b": TEXT})
        self.git(top, "clone", "--quiet", self.remote, self.clone)

    def git(self, cwd: str, *args: str) -> str:
        words = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(words, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, branch: str, files: dict[str, str]) -> str:
        for name, text in files.items():
            with open(os.path.join(self.work, name), "w", encoding="utf-8") as f:
                f.write(text)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "--quiet", "-m", "change")
        self.git(self.work, "push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}")
        return self.git(self.work, "rev-parse", "HEAD")

    def branch(self, name: str, files: dict[str, str], at: str = "") -> str:
        self.git(self.work, "checkout", "--quiet", "--detach", at or self.base)
        return self.commit(name, files)


class Session:
    def __init__(self, answers: dict[str, GhResult]) -> None:
        self.answers, self.asked = answers, list[str]()

    def retry(self, mode: str, args: Sequence[str], **_: Any) -> GhResult:
        path = next(w for w in args if w.startswith("repos/"))
        self.asked.append(path)
        return self.answers[path]

    def err_line(self) -> str:
        return "gh: boom"


def record(rid: str = "r1", sha: str | None = "c" * 40, *, state: str = "running", worker: str = "w2-1",
           request: dict[str, Any] | None = None, **beside: Any) -> dict[str, Any]:
    return {"request_id": rid, "state": state, "created_at": "2026-12-24T10:00:00+00:00",
            "request": {"wave": "wv", "worker": worker, "kind": "correctness", "repository": "O/r", "issue": "o/r#2",
                        "execution_host": "rog", "requested_revision": sha, **(request or {})},
            **({"bound_revision": sha} if sha else {}), **beside}


def edited(line: int, text: str) -> str:
    return TEXT.replace(f"line {line}\n", text + "\n")


class Candidates(unittest.TestCase):
    def test_only_assigned_worker_runs_of_this_repository(self) -> None:
        for state, held in (("launching", True), ("running", True), ("uncertain", True), ("reserved", False),
                            ("concluded", False), ("suspended", False)):
            self.assertEqual(bool(a.candidates([record(state=state)], "o/R")), held, state)
        for other in (record(request={"standing": True}), record(tip_run=True), record(request={"kind": "measurement"}),
                      record(request={"repository": "o/other"})):
            self.assertEqual(a.candidates([other], "o/r"), [])


class Gate(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.repo = Repo(self.dir)
        self.pr = self.repo.branch("topic", {"a": edited(5, "the PR's")})
        self.run_at = self.repo.branch("claude/w2-1", {"a": edited(5, "the run's")})
        self.tip = self.repo.base

    def check(self, *records: dict[str, Any], where: str = "", source: str = "o/r", tip: GhResult | None = None) -> a.Checked:
        pull = f'{{"head": {{"sha": "{self.pr}", "ref": "topic", "repo": {{"full_name": "{source}"}}}}, "base": {{"ref": "main"}}}}'
        self.session = Session({"repos/o/r/pulls/7": GhOk(pull), "repos/o/r/git/ref/heads/main": tip or GhOk(self.tip)})
        env = {"FLEET_LOCAL_BOX": "box", "FLEET_BOXES": "box rog", "HOME": self.dir}
        return a.gate(self.session, "o/r", "7", self.pr, list(records), where or self.repo.clone, env)  # type: ignore[arg-type]

    def held(self, *records: dict[str, Any], **how: Any) -> list[str]:
        """The holding runs, no note beside them: a run that could not be judged is never read as clear."""
        out = self.check(*records, **how)
        self.assertEqual(out.notes, ())
        return [hold.record["request_id"] for hold in out.holds]

    def test_a_clone_git_does_not_name_is_a_note_that_says_so(self) -> None:
        self.repo.clone = shutil.move(self.repo.clone, os.path.join(self.dir, "a clone"))  # messages quote it
        for words, says in ((r"^remote\..*\.url$", "list the remotes of {}"), ("--show-toplevel", "say which checkout {} is in")):
            with self.subTest(says=says):
                with failing_git(words):
                    out = self.check(record(sha=self.run_at))
                self.assertEqual((out.holds, out.notes), ((), (
                    f"git could not {says.format(shlex.quote(self.repo.clone))} (timed out); not checked against r1",)))

    def test_no_run_reads_nothing(self) -> None:
        self.assertEqual(self.check(record(state="concluded")), a.Checked())
        self.assertEqual(self.session.asked, [])

    def test_a_conflict_holds_naming_the_run_and_a_clean_trial_does_not(self) -> None:
        clean = self.repo.branch("x", {"a": edited(20, "far away"), "b": "rewritten\n"})
        out = self.check(record(sha=self.run_at), record("r2", clean), record("r3", self.run_at))
        self.assertEqual([(h.record["request_id"], h.paths) for h in out.holds], [("r1", ("a",)), ("r3", ("a",))])
        said = a.said(out.holds[0])
        for want in ("correctness run r1", "worker w2-1 for o/r#2", "on rog", "running", "assigned 2026-12-24", self.run_at[:8], "in a"):
            self.assertIn(want, said)

    def test_the_trial_moves_nothing_in_the_clone(self) -> None:
        def state() -> list[str]:
            return [self.repo.git(where, *args) for where in (self.repo.clone, os.path.join(self.repo.clone, "sub"))
                    for args in (("for-each-ref",), ("status", "--porcelain"), ("rev-parse", "HEAD"))]
        other = Repo(os.path.join(self.dir, "other"))
        self.repo.git(self.repo.clone, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", other.remote, "sub")
        self.repo.git(self.repo.clone, "config", "fetch.recurseSubmodules", "true")
        other.branch("main", {"a": "advanced\n"})
        before = state()
        self.assertEqual(self.held(record(sha=self.run_at)), ["r1"])
        self.assertEqual(state(), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo.clone, ".git", "FETCH_HEAD")))

    def test_the_pr_is_tried_as_it_would_land_on_the_base_now(self) -> None:
        """The run edited line 5 of ``a``; the base renamed ``a``, and the PR edits line 5 of the old name.
        And a run already in conflict with the base alone is no reason to hold."""
        self.repo.git(self.repo.work, "checkout", "--quiet", "--detach", self.repo.base)
        self.repo.git(self.repo.work, "mv", "a", "renamed")
        self.tip = self.repo.commit("main", {})
        moved = self.repo.branch("y", {"renamed": edited(5, "the run's")}, at=self.tip)
        self.assertEqual(self.held(record(sha=moved)), ["r1"])
        self.tip = self.repo.branch("main", {"a": edited(5, "the base's"), "b": TEXT})
        self.pr = self.repo.branch("topic", {"a": edited(5, "the PR's")}, at=self.tip)
        out = self.check(record(sha=self.run_at))
        self.assertEqual(out.holds, ())
        self.assertIn("already conflicts with the base", " ".join(out.notes))

    def test_an_edit_the_base_made_too_is_no_conflict_of_the_prs(self) -> None:
        """The bare PR head conflicts with this run, which revises the base's copy of the PR's edit; the
        merge commit has that base behind it and does not."""
        self.pr = self.repo.branch("topic", {"a": edited(5, "the same"), "b": "the PR's\n"})
        self.tip = self.repo.branch("main", {"a": edited(5, "the same"), "b": TEXT})
        run = self.repo.branch("claude/w2-1", {"a": edited(5, "revised")}, at=self.tip)
        self.assertEqual(self.held(record(sha=run)), [])

    def test_a_replacement_ref_in_the_clone_answers_for_no_commit(self) -> None:
        clean = self.repo.branch("x", {"a": edited(20, "far away")})
        self.repo.git(self.repo.clone, "fetch", "--quiet", "origin")
        for sha, other, held in ((self.run_at, clean, ["r1"]), (clean, self.run_at, [])):
            self.repo.git(self.repo.clone, "replace", sha, other)
            self.assertEqual(self.held(record(sha=sha)), held)
            self.repo.git(self.repo.clone, "replace", "-d", sha)

    def test_a_run_never_holds_its_owners_pr(self) -> None:
        self.repo.git(self.repo.clone, "checkout", "--quiet", "-b", "topic")
        run = record(sha=self.run_at)
        mine = record("s1", None, request={"standing": True, "execution_host": "box"}, checkout=self.repo.clone)
        self.assertEqual(self.held(run, mine), [])
        self.assertEqual(self.held({**run, "request": {**run["request"], "worker": "w3-1"}}, mine), ["r1"], "another worker's run")
        self.repo.git(self.repo.clone, "tag", "topic")
        self.assertEqual(self.held(run, mine), [], "a tag of the branch's name")
        elsewhere = {**mine, "request": {**mine["request"], "execution_host": "rog"}}
        self.assertEqual(self.held(run, elsewhere), ["r1"], "a checkout is a path on its own box")
        second = record("s2", None, worker="w4-1", request={"standing": True, "execution_host": "box"}, checkout=self.repo.clone)
        self.assertEqual(self.held(run, mine, second), ["r1"], "two workers at one checkout prove none")
        self.assertEqual(self.held(run, mine, source="fork/r"), ["r1"], "a fork's branch of the same name")
        self.repo.git(self.repo.clone, "checkout", "--quiet", "--detach")
        self.assertEqual(self.held(run, mine), ["r1"], "the PR's branch is not the one checked out")
        follows = record(sha=self.run_at, request={"requested_revision": "head-of:topic"})
        self.assertEqual(self.held(follows), [])
        self.assertEqual(self.held(follows, source="fork/r"), ["r1"])

    def test_nothing_holds_the_repair_of_a_halt_that_stands(self) -> None:
        self.repo.git(self.repo.clone, "checkout", "--quiet", "-b", "topic")
        run = record(sha=self.run_at)
        for stands in (True, False):
            triage = record("s1", None, worker="w9-1", request={"standing": True, "execution_host": "box"},
                            checkout=self.repo.clone, halt_identity="h1", halt_stands=stands)
            out = self.check(run, triage)
            self.assertEqual(len(out.holds), 0 if stands else 1)
            self.assertEqual("repair of the halt" in " ".join(out.notes), stands)
        other = {**triage, "halt_stands": True, "checkout": self.dir}
        self.assertEqual(self.held(run, other), ["r1"], "a halt alone releases no other PR")

    def test_what_cannot_be_established_is_said_and_does_not_hold(self) -> None:
        run = record(sha=self.run_at)
        shallow = os.path.join(self.dir, "shallow")
        self.repo.git(self.dir, "clone", "--quiet", "--depth=1", "file://" + self.repo.remote, shallow)
        cases: tuple[tuple[dict[str, Any], dict[str, Any], str], ...] = (
            (record(sha="d" * 40), {}, "could not be fetched"),
            (record(sha=None), {}, "names no commit"),
            (run, {"where": self.dir}, "is in no clone of o/r"),
            (run, {"where": shallow}, "is shallow"),
            (run, {"tip": GhUnanswered()}, "the tip of main or the gated head could not be read"),
        )
        for rec, how, want in cases:
            with self.subTest(want):
                out = self.check(rec, **how)
                self.assertEqual(out.holds, ())
                self.assertIn(want, " ".join(out.notes))
                self.assertIn("r1", " ".join(out.notes))


if __name__ == "__main__":
    unittest.main()

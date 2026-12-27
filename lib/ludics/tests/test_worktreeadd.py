"""``git worktree add`` over another add's half-made worktree (ludics#2187): both forms of the helper, each case
of THE BOUNDARY (worktreeadd.py), against real git. Its callers' own cases are in their modules' tests."""

import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import proc, worktreeadd
from ludics.tests.fake import half_made_worktree

BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS
LINE = "fatal: failed to read .git/worktrees/half/commondir: "


class Case(unittest.TestCase):
    """The cases, for each form; ``add`` runs it with no pause between tries, ``path`` read from the
    checkout when it starts with ``..``, else in this test's directory."""

    def add(self, path: str, new_branch: str = "", rev: str = "HEAD") -> proc.Completed:
        raise NotImplementedError

    def setUp(self) -> None:
        self.top = os.path.realpath(tempfile.mkdtemp(prefix="worktreeadd test."))
        self.addCleanup(shutil.rmtree, self.top, True)
        self.repo = os.path.join(self.top, "repo")
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args: str, where: str = "") -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", where or self.repo, *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def path(self, name: str) -> str:
        return name if name.startswith("..") else os.path.join(self.top, name)

    def hook(self, text: str) -> None:
        path = os.path.join(self.repo, ".git", "hooks", "post-checkout")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\n{text}\n")
        os.chmod(path, 0o755)

    def test_an_add_that_met_an_empty_commondir_is_made_again(self) -> None:
        # `gone`: the other worktree was removed by the time git's message is read.
        for name, after in (("empty", ":"), ("gone", 'rm -rf "$half"')):
            with self.subTest(name), half_made_worktree(self.repo, after=after) as adds:
                done = self.add(name)
                self.assertEqual((done.rc, len(adds())), (0, 2), done)
                self.assertEqual(self.git("rev-parse", "HEAD", where=self.path(name)), self.head)
                self.assertEqual(self.git("branch", "--show-current", where=self.path(name)), "")

    def test_a_new_branch_the_failed_add_made_is_the_next_ones(self) -> None:
        with half_made_worktree(self.repo, 2) as adds:
            done = self.add("wt", "claude/new")
            self.assertEqual((done.rc, len(adds())), (0, 3), done)
        self.assertEqual(self.git("branch", "--show-current", where=self.path("wt")), "claude/new")
        self.assertEqual(self.git("rev-parse", "claude/new"), self.head)

    def test_a_branch_that_moved_since_the_failed_add_is_not_taken(self) -> None:
        later = self.git("commit-tree", "-m", "another's", "HEAD^{tree}")
        moved = f"git -C '{self.repo}' update-ref refs/heads/new {later}"
        with half_made_worktree(self.repo, after=moved) as adds:
            done = self.add("wt", "new")
            self.assertEqual((done.rc, len(adds())), (128, 1), done)
        self.assertIn(LINE, done.stderr)
        self.assertRegex(done.stderr, r"\n[^\n]*refs/heads/new[^\n]*\n\Z")  # update-ref's own words, last
        self.assertEqual(self.git("rev-parse", "new"), later)
        self.assertFalse(os.path.exists(self.path("wt")))

    def test_a_branch_made_symbolic_since_the_failed_add_stays_as_does_the_one_it_names(self) -> None:
        with half_made_worktree(self.repo, after=f"git -C '{self.repo}' symbolic-ref refs/heads/new refs/heads/main") as adds:
            done = self.add("wt", "new")
            self.assertEqual((done.rc, len(adds())), (128, 1), done)
        self.assertEqual(self.git("rev-parse", "refs/heads/main"), self.head)
        self.assertEqual(self.git("symbolic-ref", "refs/heads/new"), "refs/heads/main")
        self.assertIn(LINE, done.stderr)
        self.assertIn("\nrefs/heads/new is a symbolic ref by now", done.stderr)

    def test_a_branch_made_symbolic_as_it_is_deleted_does_not_take_the_one_it_names(self) -> None:
        with half_made_worktree(self.repo, before_delete=f"git -C '{self.repo}' symbolic-ref refs/heads/new refs/heads/main"):
            self.add("wt", "new")
        self.assertEqual(self.git("rev-parse", "refs/heads/main"), self.head)

    def test_a_branch_that_was_there_is_refused_in_gits_words(self) -> None:
        self.git("branch", "old")
        with half_made_worktree(self.repo, 9) as adds:
            done = self.add("wt", "old")
            self.assertEqual(len(adds()), 1)
        self.assertNotEqual(done.rc, 0)
        self.assertIn("already exists", done.stderr)

    def test_a_commondir_that_stays_empty_is_refused_after_the_last_try(self) -> None:
        with half_made_worktree(self.repo, 99) as adds:
            done = self.add("wt")
            self.assertEqual((done.rc, len(adds())), (128, worktreeadd.TRIES), done)
        self.assertTrue(done.stderr.startswith(LINE), done.stderr)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads a file of any mode")
    def test_a_commondir_that_cannot_be_read_is_refused_at_once(self) -> None:
        with half_made_worktree(self.repo, 99, also='chmod 000 "$half/commondir"') as adds:
            done = self.add("wt")
            self.assertEqual((done.rc, len(adds())), (128, 1), done)
        self.assertIn(LINE + "Permission denied", done.stderr)

    def test_an_add_that_made_its_worktree_is_not_made_again(self) -> None:
        self.hook(f"echo '{LINE}Success' >&2; exit 1")
        for path, branch in (("wt", ""), ("../relative", "new")):
            with self.subTest(path), half_made_worktree(self.repo, 0) as adds:
                done = self.add(path, branch)
                self.assertEqual((done.rc, len(adds())), (1, 1), done)
                self.assertIn(LINE, done.stderr)
        self.assertEqual(self.git("rev-parse", "new"), self.head)
        self.assertEqual(self.git("branch", "--show-current", where=os.path.join(self.top, "relative")), "new")

    def test_any_other_failure_is_refused_at_once_in_gits_words(self) -> None:
        with half_made_worktree(self.repo, 0) as adds:
            done = self.add("wt", rev="no-such-commit")
            self.assertEqual((done.rc, len(adds())), (128, 1), done)
        self.assertIn("no-such-commit", done.stderr)

    def test_a_message_of_more_than_that_line_is_not_it(self) -> None:
        with half_made_worktree(self.repo, 99, also="echo 'warning: something else' >&2") as adds:
            self.assertEqual((self.add("wt").rc, len(adds())), (128, 1))

    def test_a_hooks_words_are_kept_when_the_add_succeeds(self) -> None:
        self.hook("echo from the hook >&2")
        done = self.add("wt")
        self.assertEqual((done.rc, done.stderr), (0, "from the hook\n"))


class InPython(Case):
    def add(self, path: str, new_branch: str = "", rev: str = "HEAD") -> proc.Completed:
        with mock.patch.object(worktreeadd, "PAUSE", 0):
            return worktreeadd.worktree_add(self.repo, self.path(path), rev, new_branch=new_branch)

    def test_a_relative_path_is_read_from_the_checkout_and_a_branch_can_be_checked_out(self) -> None:
        self.git("branch", "there")
        done = worktreeadd.worktree_add(self.repo, "../wt", "there", detach=False)
        self.assertEqual((done.rc, self.git("branch", "--show-current", where=self.path("wt"))), (0, "there"), done)


class InShell(Case):
    def add(self, path: str, new_branch: str = "", rev: str = "HEAD") -> proc.Completed:
        script = "set -uo pipefail\nsleep() { :; }\n" + worktreeadd.WORKTREE_ADD + 'worktree_add "$@"\n'
        done = subprocess.run([BASH, "-c", script, "x", self.repo, self.path(path), rev, *([new_branch] if new_branch else [])],
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.stdout, "")
        return proc.Completed(done.returncode, done.stdout, done.stderr)


del Case  # its forms run the cases


if __name__ == "__main__":
    unittest.main()

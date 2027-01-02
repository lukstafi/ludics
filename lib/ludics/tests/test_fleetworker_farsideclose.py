"""ludics.fleetworker.farsideclose: the sweep's gates, far side first, against real git repositories
(the shell suite's `execution leg` section drives the whole verb through a real registry and board)."""

import contextlib
import fcntl
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import farsideclose, leg
from ludics.fleetworker.config import load_config
from ludics.fleetworker.farside import HELPERS
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.tests.madeonce import copied

BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS
ROOT = Path(leg.__file__).resolve().parents[3]
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], check=True, env=ENV, capture_output=True, text=True).stdout


def made(directory: str) -> None:
    tmp = Path(directory)
    remote, co = tmp / "r.git", tmp / "co"
    git(tmp, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp, "init", "-q", "-b", "main", str(co))
    git(co, "remote", "add", "origin", str(remote))
    (co / ".gitignore").write_text("_build/\n*.log\n")
    git(co, "add", "-A")
    git(co, "commit", "-q", "-m", "a")
    git(co, "push", "-q", "origin", "main")


class Fixture(unittest.TestCase):
    """A bare remote, a checkout of it (main: `.gitignore` for `_build/` and `*.log`), worktrees of it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.state = self.tmp / "state"
        self.remote, self.co = self.tmp / "r.git", self.tmp / "co"
        copied(made, str(self.tmp))

    def git(self, where: Path, *args: str) -> str:
        return git(where, *args)

    def worktree(self, name: str, *, build: bool = True) -> Path:
        path = self.tmp / name
        self.git(self.co, "worktree", "add", "-q", "--detach", str(path), "main")
        if build:
            (path / "_build" / "default").mkdir(parents=True)
            (path / "_build" / "default" / "o").write_text("x\n")
        return path

    def commit_in(self, path: Path) -> None:
        (path / "mine").write_text("mine\n")
        self.git(path, "add", "mine")
        self.git(path, "commit", "-q", "-m", "mine")

    def close(self, path: Path | str, *regenerable: str, dry: bool = False, remote: str = "origin",
              env: dict[str, str] | None = None, observed: str = "", aside: bool = False) -> tuple[str, str]:
        head = f"STATE={shlex.quote(str(self.state))}\nSKILLS_REPO={shlex.quote(str(ROOT))}\nBOX=box\n"
        done = subprocess.run([BASH, "-s", "--", str(path), remote, "30", "1" if dry else "0", "t0k", observed,
                               "1" if aside else "0", *regenerable],
                              input=head + HELPERS + farsideclose.CLOSE, text=True, capture_output=True, cwd="/",
                              env={**ENV, **(env or {})})
        self.assertEqual(done.returncode, 0, done.stderr)
        verdict, _, why = done.stdout.rstrip("\n").partition("\t")
        return verdict, why


class Far(Fixture):
    """Every gate that fails keeps the worktree whole: the sweep's silent defect is deleting too much."""

    def test_a_clean_worktree_with_head_on_the_remote_goes_build_and_all(self) -> None:
        wt = self.worktree("w")
        self.assertEqual(self.close(wt, "_build")[0], "REMOVED")
        self.assertFalse(wt.exists())
        self.assertNotIn(str(wt), self.git(self.co, "worktree", "list"))

    def test_recorded_old_tip_after_rebase_is_removed_but_new_commit_is_kept(self) -> None:
        wt = self.worktree("old", build=False)
        self.commit_in(wt)
        sha = self.git(wt, "rev-parse", "HEAD").strip()
        self.git(wt, "push", "-q", "origin", "HEAD:refs/heads/worker")
        self.git(self.co, "push", "-q", "origin", ":worker")
        self.assertEqual(self.close(wt, observed=sha, dry=True)[0], "WOULD-REMOVE")
        (wt / "private.log").write_text("data")
        self.assertEqual(self.close(wt, observed=sha)[0], "KEPT")
        (wt / "private.log").unlink()
        (wt / "mine").write_text("dirty")
        self.assertEqual(self.close(wt, observed=sha)[0], "KEPT")
        self.git(wt, "checkout", "--", "mine")
        self.assertEqual(self.close(wt, observed=sha)[0], "REMOVED")
        wt = self.worktree("new", build=False)
        self.commit_in(wt)
        self.assertEqual(self.close(wt, observed=self.git(self.co, "rev-parse", "HEAD").strip())[0], "KEPT")

    def test_a_dry_run_runs_the_gates_and_removes_nothing(self) -> None:
        wt, mine = self.worktree("w"), self.worktree("m")
        self.commit_in(mine)
        self.assertEqual(self.close(wt, "_build", dry=True)[0], "WOULD-REMOVE")
        self.assertEqual(self.close(mine, "_build", dry=True)[0], "WOULD-TRIM")
        self.assertTrue((wt / "_build" / "default" / "o").exists())
        self.assertTrue((mine / "_build").exists())

    def test_a_head_the_remote_lacks_keeps_the_worktree_and_gives_up_only_the_regenerable(self) -> None:
        wt = self.worktree("w")
        self.commit_in(wt)
        verdict, why = self.close(wt, "_build")
        self.assertEqual(verdict, "TRIMMED")
        self.assertIn("on no branch of origin", why)
        self.assertFalse((wt / "_build").exists())
        self.assertTrue((wt / "mine").exists())
        self.assertIn(str(wt), self.git(self.co, "worktree", "list"))

    def test_with_no_regenerable_named_that_head_keeps_everything(self) -> None:
        wt = self.worktree("w", build=False)
        self.commit_in(wt)
        self.assertEqual(self.close(wt, "_build")[0], "KEPT")
        self.assertTrue((wt / "mine").exists())

    def test_a_stale_tracking_ref_is_not_the_remote(self) -> None:
        # HEAD on origin/gone here, and on no branch of the remote any more: only a fresh look says so.
        wt = self.worktree("w", build=False)
        self.commit_in(wt)
        self.git(wt, "push", "-q", "origin", "HEAD:refs/heads/gone")
        self.git(self.co, "fetch", "-q", "origin")
        self.assertIn("origin/gone", self.git(self.co, "branch", "-r"))
        self.git(self.tmp, "--git-dir", str(self.remote), "update-ref", "-d", "refs/heads/gone")
        self.assertEqual(self.close(wt)[0], "KEPT")
        self.assertTrue(wt.exists())

    def test_a_remote_that_cannot_be_asked_reads_as_not_holding_head(self) -> None:
        wt = self.worktree("w")
        verdict, why = self.close(wt, remote="nosuchremote")
        self.assertEqual(verdict, "KEPT")
        self.assertIn("ignored data", why)  # no --regenerable: the build tree alone keeps it, first
        verdict, why = self.close(wt, "_build", remote="nosuchremote")
        self.assertEqual(verdict, "TRIMMED")
        self.assertIn("cannot ask nosuchremote", why)
        self.assertTrue(wt.exists())

    def test_the_close_leaves_no_private_ref_and_moves_no_ref_of_the_checkout(self) -> None:
        self.git(self.tmp, "--git-dir", str(self.remote), "branch", "other", "main")
        wt = self.worktree("w")
        before = self.git(self.co, "for-each-ref")
        self.assertEqual(self.close(wt, "_build")[0], "REMOVED")
        self.assertEqual(self.git(self.co, "for-each-ref"), before)

    def test_changed_or_untracked_paths_keep_it(self) -> None:
        for name, touch in (("changed", ".gitignore"), ("untracked", "new")):
            with self.subTest(name):
                wt = self.worktree(name)
                (wt / touch).write_text("data\n")
                verdict, why = self.close(wt, "_build")
                self.assertEqual(verdict, "KEPT")
                self.assertIn("uncommitted", why)
                self.assertTrue((wt / "_build").exists())

    def left(self, name: str = "w", k: int = 1, *, build: bool = True) -> tuple[Path, Path]:
        """A worktree as a leg sets one aside (leg.py's THE DIRTY WORKTREE), at a commit no branch has, and its mark."""
        wt = self.worktree(f".fleet-leg-aside.{name}.{k}", build=build)
        self.commit_in(wt)
        mark = Path(self.git(wt, "rev-parse", "--git-dir").strip()) / "fleet-leg"
        mark.write_text(self.git(wt, "rev-parse", "HEAD"))
        (mark.parent / "fleet-leg-aside").write_text(f"{self.tmp / name}\n")
        (wt / "mine").write_text("promoted\n")
        (wt / "stray").write_text("x\n")
        return wt, mark

    def test_a_worktree_set_aside_goes_dirty_as_it_is_and_the_line_names_its_paths(self) -> None:
        wt, mark = self.left()
        head = mark.read_text().strip()
        want = f"set aside by a leg, with 2 uncommitted path(s):  M mine;?? stray;, and HEAD {head} is the commit the last leg checked out there"
        self.assertEqual(self.close(wt, "_build", dry=True, aside=True), ("WOULD-REMOVE", want))
        self.assertTrue((wt / "stray").exists())
        self.assertEqual(self.close(wt, "_build"), ("KEPT", "2 uncommitted path(s):  M mine;?? stray;"), "only as one set aside")
        other, _ = self.left(k=2)
        self.assertEqual(self.close(wt, "_build", aside=True), ("REMOVED", want))
        self.assertEqual((wt.exists(), other.exists()), (False, True))
        self.assertEqual(self.close(other, "_build", aside=True)[0], "REMOVED")
        self.assertEqual(list(self.tmp.glob(".fleet-leg-aside*")), [])

    def test_a_worktree_set_aside_keeps_every_other_gate(self) -> None:
        def commit(wt: Path, mark: Path) -> None:
            self.git(wt, "commit", "-q", "-am", "later")

        def shut(wt: Path, mark: Path) -> None:
            (wt / "shut").mkdir(mode=0)
            self.addCleanup((wt / "shut").chmod, 0o700)

        cases: list[tuple[Callable[[Path, Path], object], str]] = [
            (lambda wt, mark: mark.unlink(), "no leg's mark is on it"),
            # A worktree a leg made at that very path, and one set aside from another.
            (lambda wt, mark: (mark.parent / "fleet-leg-aside").unlink(), "no leg's mark is on it"),
            (lambda wt, mark: (mark.parent / "fleet-leg-aside").write_text("/other\n"), "no leg set it aside from "),
            (lambda wt, mark: self.git(wt, "checkout", "-q", "-b", "mine"), "a branch is checked out there"),
            (lambda wt, mark: (mark.parent / "modules").mkdir(), "it holds a submodule's repository"),
            (lambda wt, mark: (wt / "a.log").write_text("x"), "ignored data that --regenerable does not name: a.log"),
            (lambda wt, mark: self.git(wt, "worktree", "lock", str(wt)), "git worktree remove failed: "),
            (lambda wt, mark: (mark.parent / "index.lock").touch(), "a Git operation is under way"),
            (commit, "is on no branch of origin")]
        if os.geteuid() != 0:  # root opens every directory
            cases.append((shut, "cannot read its status (git exit 0: warning: could not open directory 'shut/'"))
        for n, (change, why) in enumerate(cases):
            with self.subTest(why=why):
                wt, mark = self.left(f"w{n}", build=False)
                change(wt, mark)
                verdict, said = self.close(wt, aside=True)
                self.assertEqual(verdict, "KEPT")
                self.assertIn(why, said)
                self.assertTrue((wt / "stray").exists())

    def init(self, at: Path, *how: str) -> Path:
        self.git(self.tmp, "init", "-q", *how, str(at))
        return at

    def tracked(self, wt: Path, name: str) -> Path:
        (wt / name).mkdir(parents=True)
        (wt / name / "f").write_text("x\n")
        self.git(wt, "add", "-f", name)
        return wt / name

    def only(self, at: Path) -> tuple[str, str]:
        """A commit that the repository at ``at`` alone holds, and the ref that names it: a linked worktree's
        own HEAD, since it shares every branch with the outer repository."""
        ref = "HEAD" if self.git(at, "rev-parse", "--git-dir") != self.git(at, "rev-parse", "--git-common-dir") else "refs/heads/only"
        tree = self.git(at, "hash-object", "-t", "tree", "-w", "/dev/null").strip()
        only = self.git(at, "commit-tree", tree, "-m", "only here").strip()
        self.git(at, "update-ref", "--no-deref", ref, only)
        return only, ref

    def shapes(self) -> list[Callable[[Path], Path]]:
        """The ways a repository stands inside a worktree, each given the worktree and returning the repository."""
        def clone(wt: Path) -> Path:
            return self.init(wt / "a clone")

        def staged(wt: Path) -> Path:
            self.git(clone(wt), "commit", "-q", "--allow-empty", "-m", "so that it can be added")
            self.git(wt, "add", "-f", "a clone")
            return wt / "a clone"

        def over_tracked_files(wt: Path) -> Path:
            return self.init(self.tracked(wt, "dir"))

        def bare(wt: Path) -> Path:
            return self.init(wt / "backup.git", "--bare")

        def ignored(wt: Path) -> Path:
            return self.init(wt / "_build" / "deps" / "x")

        def ignored_bare(wt: Path) -> Path:
            return self.init(wt / "_build" / "cache", "--bare")

        def separate(wt: Path) -> Path:
            return self.init(wt / "s", f"--separate-git-dir={wt / 'elsewhere'}")

        def linked(wt: Path) -> Path:  # its git directory is the outer repository's, outside the tree
            self.git(wt, "worktree", "add", "-q", "--detach", str(wt / "linked"))
            return wt / "linked"

        return [clone, staged, over_tracked_files, bare, ignored, ignored_bare, separate, linked]

    def kept_for_its_repository(self, wt: Path, at: Path, *regenerable: str, observed: str = "", aside: bool = False) -> None:
        only, ref = self.only(at)
        self.assertEqual(self.git(self.co, "for-each-ref", "--format=%(objectname)").split().count(only), 0)
        verdict, why = self.close(wt, *regenerable, observed=observed, aside=aside)
        self.assertEqual(verdict, "KEPT", why)
        self.assertIn("a git repository of its own is in it: ", why)
        self.assertEqual(self.git(at, "rev-parse", ref).strip(), only)

    def test_a_repository_inside_a_worktree_set_aside_keeps_it_with_its_only_commits(self) -> None:
        for n, shape in enumerate(self.shapes()):
            with self.subTest(shape=shape.__name__):
                wt, _ = self.left(f"n{n}")
                self.kept_for_its_repository(wt, shape(wt), aside=True)

    def test_a_repository_inside_an_ordinary_worktree_keeps_it_with_its_only_commits(self) -> None:
        # What git would show is committed or ignored, so that no earlier gate keeps the tree.
        (self.co / ".git" / "info" / "exclude").write_text("*\n")
        for n, shape in enumerate(self.shapes()):
            with self.subTest(shape=shape.__name__):
                wt = self.worktree(f"n{n}", build=False)
                at = shape(wt)
                self.git(wt, "commit", "-q", "--allow-empty", "-m", "outer")
                self.assertEqual(self.git(wt, "status", "--porcelain"), "")
                self.kept_for_its_repository(wt, at, observed=self.git(wt, "rev-parse", "HEAD").strip())

    def test_a_repository_over_tracked_files_is_found_wherever_its_git_directory_is(self) -> None:
        def separate(wt: Path, at: Path) -> None:
            self.init(at, f"--separate-git-dir={wt / '_build' / 'elsewhere'}")

        def linked(wt: Path, at: Path) -> None:
            self.git(wt, "worktree", "add", "-q", "--detach", str(wt / "linked"))
            (wt / "linked" / ".git").rename(at / ".git")
            shutil.rmtree(wt / "linked")

        cases: list[Callable[[Path, Path], object]] = [lambda wt, at: self.init(at), separate, linked]
        for n, make in enumerate(cases):
            for unproven in (False, True):  # with HEAD unproven it would be trimmed, which is no KEPT either
                with self.subTest(case=n, unproven=unproven):
                    wt = self.worktree(f"o{n}{unproven}")
                    at = self.tracked(wt, "deep/dir")
                    self.git(wt, "commit", "-q", "-m", "outer")
                    make(wt, at)
                    head = "" if unproven else self.git(wt, "rev-parse", "HEAD").strip()
                    self.kept_for_its_repository(wt, at, "_build", observed=head)
                    self.assertTrue((wt / "_build" / "default" / "o").exists())

    def test_a_repository_inside_a_regenerable_directory_goes_with_it(self) -> None:
        for aside in (False, True):
            with self.subTest(aside=aside):
                wt = self.left("w")[0] if aside else self.worktree("w")
                self.init(wt / "_build" / "deps" / "x")
                self.init(wt / "_build" / "cache", "--bare")
                (wt / "_build" / ".git").touch()  # as dune writes one into its sandbox directory
                self.assertEqual(self.close(wt, "_build", aside=aside)[0], "REMOVED")
                self.assertFalse(wt.exists())

    def test_a_regenerable_directory_hides_no_repository_beside_it_whatever_its_path_holds(self) -> None:
        # The walk leaves a directory out by a glob: these paths, read as one, would match the other's too.
        for n, (named, beside) in enumerate((("x*", "xyz"), ("x?z", "xyz"), ("x[y]z", "xyz"), ("x\\yz", "xyz"))):
            with self.subTest(named=named):
                wt = self.worktree(f"g[{n}]*")
                self.tracked(wt, named)
                at = self.tracked(wt, f"{beside}/_build")
                self.git(wt, "commit", "-q", "-m", "outer")
                head = self.git(wt, "rev-parse", "HEAD").strip()
                self.init(wt / named / "_build" / "clone")
                verdict, why = self.close(wt, "**/_build", dry=True, observed=head)
                self.assertEqual(verdict, "WOULD-REMOVE", why)
                self.init(at)
                self.kept_for_its_repository(wt, at, "**/_build", observed=head)

    @unittest.skipIf(os.geteuid() == 0, "root opens every directory")
    def test_a_directory_git_cannot_open_keeps_the_worktree_whole(self) -> None:
        """ludics#2191: the second is in a directory the walk leaves out, where nothing else stops the removal,
        which deletes what it can open and then fails."""
        for n, (at, why) in enumerate((("shut", "cannot read its status"), ("_build/shut", "cannot list its ignored paths"))):
            with self.subTest(at=at):
                wt = self.worktree(f"w{n}")
                shut = wt / at
                shut.mkdir()
                (shut / "only-copy").write_text("x\n")
                shut.chmod(0)
                try:
                    said = self.close(wt, "_build")
                finally:
                    shut.chmod(0o700)
                self.assertEqual(said, ("KEPT", f"{why} (git exit 0: warning: could not open directory '{at}/': Permission denied)"))
                self.assertTrue((wt / ".gitignore").exists() and (wt / "_build" / "default" / "o").exists())
                (shut / "only-copy").unlink()
                shut.rmdir()
                self.assertEqual(self.close(wt, "_build")[0], "REMOVED")

    def find_as(self, script: str) -> dict[str, str]:
        """The environment in which ``find`` is this sh script."""
        shim = self.tmp / "bin"
        shim.mkdir(exist_ok=True)
        (shim / "find").write_text(f"#!/bin/sh\n{script}\n")
        (shim / "find").chmod(0o755)
        return {"PATH": f"{shim}:{os.environ['PATH']}"}

    def walk_stopped_at(self, wt: Path, *change: str, beside: str = "") -> str:
        """What the box's own ``find`` is shown to have said when ``change`` is done to the empty directory
        ``<wt>/stop`` between its visit and its opening, after git has read the tree whole. ``beside``: the
        reason said before it."""
        (wt / "stop").mkdir()
        env = self.find_as(f'top=$1; shift\nexec {shutil.which("find")} "$top" -name stop -exec {shlex.join(change)} {{}} \\; -o "$@"')
        verdict, why = self.close(wt, env=env)
        self.assertEqual(verdict, "KEPT", why)
        self.assertTrue((wt / ".gitignore").exists())
        self.assertRegex(why, "^" + re.escape(beside) + r"cannot look through all of it for a git repository of its own \(find exit [1-9][0-9]*: '.*'\)$")
        return why

    def test_a_path_that_vanishes_during_the_walk_keeps_the_worktree_and_is_named(self) -> None:
        wt = self.worktree("w", build=False)
        self.assertIn(str(wt / "stop"), self.walk_stopped_at(wt, "rm", "-rf"))
        self.assertFalse((wt / "stop").exists())
        self.assertEqual(self.close(wt)[0], "REMOVED")

    def test_a_repository_found_by_a_walk_that_did_not_finish_hides_nothing_find_said(self) -> None:
        wt = self.worktree("w", build=False)
        at = self.init(self.tracked(wt, "sub"))
        self.git(wt, "commit", "-q", "-m", "outer")
        why = self.walk_stopped_at(wt, "rm", "-rf", beside=f"a git repository of its own is in it: {at}; ")
        self.assertIn(str(wt / "stop"), why)
        self.assertTrue((at / ".git").exists())

    @unittest.skipIf(os.geteuid() == 0, "root reads every directory")
    def test_a_directory_the_walk_may_not_read_keeps_the_worktree_and_is_named(self) -> None:
        wt = self.worktree("w", build=False)
        try:
            self.assertIn(str(wt / "stop"), self.walk_stopped_at(wt, "chmod", "0"))
        finally:
            (wt / "stop").chmod(0o700)

    def test_a_walk_that_fails_keeps_the_worktree_and_says_what_find_said_quoted_and_bounded(self) -> None:
        whole = "cannot look through all of it for a git repository of its own (find exit "
        long = "find: /" + "d" * 300 + ": the reason"
        cases = [("exit 1", "1)"),
                 ("echo one >&2; exit 1", "1: 'one')"),
                 ("printf 'one\\ntwo\\n' >&2; exit 2", "2: 'one', 'two')"),
                 ("printf 'one\\ntwo\\n3\\n4\\n5\\n' >&2; exit 1", "1: 'one', 'two' and 3 more line(s))"),
                 # A tab would end the verdict's text, and a byte that is no UTF-8 its reading.
                 ("printf 'a\\tb\\033[1m\\377\\n' >&2; exit 1", "1: 'a?b?[1m?')"),
                 (f"echo '{long}' >&2; exit 1", f"1: '{long[:98]}...{long[-99:]}')"),
                 # What it says is never the walk's own end.
                 ("echo find=0 >&2; exit 1", "1: 'find=0')")]
        wt = self.worktree("w")
        for script, said in cases:
            with self.subTest(script=script):
                self.assertEqual(self.close(wt, "_build", env=self.find_as(script)), ("KEPT", whole + said))
                self.assertTrue((wt / "_build" / "default" / "o").exists())

    def test_what_find_said_is_one_shell_word_that_expands_to_nothing_else(self) -> None:
        name = """$(id) `id` $HOME "a" 'b' \\ !! *"""
        said = self.tmp / "said"
        said.write_text(name + "\n")
        why = self.close(self.worktree("w"), "_build", env=self.find_as(f"cat {shlex.quote(str(said))} >&2; exit 1"))[1]
        word = why.partition("(find exit 1: ")[2].removesuffix(")")
        self.assertEqual(subprocess.run([BASH, "-c", f"printf '<%s>' {word}"], capture_output=True, text=True).stdout, f"<{name}>")

    def test_what_find_says_as_it_lists_is_no_part_of_a_path(self) -> None:
        wt = self.worktree("w", build=False)
        env = self.find_as("printf '%s\\n/HE' \"$1\"; echo said >&2; printf 'AD\\0'")
        self.assertEqual(self.close(wt, env=env, dry=True)[0], "WOULD-REMOVE")
        self.init(self.tmp / "w\n", "--bare")
        self.assertEqual(self.close(wt, env=env), ("KEPT", f"a git repository of its own is in it: $'{wt}\\n'"))

    def test_a_worktree_whose_name_is_anothers_and_a_number_is_not_taken_with_it(self) -> None:
        # `w` closes while a run still holds `w.1`, whose name and set-aside trees are not `w`'s.
        one, two = self.worktree("w", build=False), self.worktree("w.1", build=False)
        (mine, _), (its, _) = self.left("w", 2, build=False), self.left("w.1", 3, build=False)
        self.assertEqual(self.close(one)[1].partition("\t")[2], "2")
        self.assertEqual(self.close(mine, aside=True)[0], "REMOVED")
        self.assertTrue(two.exists() and (its / "stray").exists())
        self.assertEqual(self.close(two)[1].partition("\t")[2], "3")

    def test_the_verdict_lists_what_was_set_aside_whatever_it_is(self) -> None:
        wt = self.worktree("w", build=False)
        for name in ("w.1", "w.10", "w.x", "w.", "w.2.bak", "ww.3", "w.4.5"):
            (self.tmp / f".fleet-leg-aside.{name}").mkdir()
        (self.tmp / ".fleet-leg-aside.w.6").symlink_to("nowhere")
        for verdict in ("REMOVED", "GONE"):
            said, why = self.close(wt)
            self.assertEqual((said, sorted(why.partition("\t")[2].split())), (verdict, ["1", "10", "6"]))
        self.assertNotIn("\t", self.close(self.tmp / ".fleet-leg-aside.w.1", aside=True)[1])

    def test_a_hidden_worktrees_only_tree_set_aside_is_listed_and_goes(self) -> None:
        wt, (left, _) = self.worktree(".worker", build=False), self.left(".worker", build=False)
        for verdict in ("REMOVED", "GONE"):
            said, why = self.close(wt)
            self.assertEqual((said, why.partition("\t")[2]), (verdict, "1"))
        self.assertEqual(self.close(left, aside=True)[0], "REMOVED")
        self.assertFalse(left.exists())

    @unittest.skipIf(os.geteuid() == 0, "root lists every directory")
    def test_a_parent_that_cannot_be_listed_keeps_the_worktree_never_reads_as_none_set_aside(self) -> None:
        said = "cannot list the directory it is in, where a leg sets worktrees aside: "
        (self.tmp / "up" / "p").mkdir(parents=True)
        (self.tmp / "h").mkdir()
        (self.tmp / "h" / "legs").symlink_to(self.tmp / "up" / "p")  # a directory of another volume, as a board spells it
        wt, (left, _) = self.worktree("up/p/w", build=False), self.left("w", build=False)
        aside = wt.parent / left.name
        self.git(self.co, "worktree", "move", str(left), str(aside))
        linked = self.tmp / "h" / "legs"
        for shut, mode in ((wt.parent, 0o300), (wt.parent, 0o600), (wt.parent.parent, 0)):
            with self.subTest(shut=shut.name, mode=oct(mode)):
                shut.chmod(mode)
                try:
                    for parent in (wt.parent, linked):
                        for name in ("w", "gone"):
                            self.assertEqual(self.close(parent / name), ("KEPT", said + "Permission denied"))
                    if mode != 0o300:  # out of sight, not gone, though listed a moment before
                        self.assertEqual(self.close(linked / aside.name, aside=True), ("KEPT", said + "Permission denied"))
                finally:
                    shut.chmod(0o700)
                self.assertTrue(wt.exists() and aside.exists())
        for missing in ("no/such/w", "h/none/w", "h/legs/none/w"):
            self.assertEqual(self.close(self.tmp / missing)[0], "GONE", "a parent that is not there holds none")
        (self.tmp / "h" / "away").symlink_to(self.tmp / "unmounted" / "legs")
        for path in ("h/away/w", "h/away/deeper/w"):
            self.assertEqual(self.close(self.tmp / path), ("KEPT", said + "a link on its path leads nowhere"))
        verdict, why = self.close(linked / "w")
        self.assertEqual((verdict, why.partition("\t")[2]), ("REMOVED", "1"))

    def test_ignored_data_the_flag_does_not_name_keeps_it_build_included(self) -> None:
        wt = self.worktree("w")
        (wt / "run.log").write_text("the only copy\n")
        verdict, why = self.close(wt, "_build")
        self.assertEqual(verdict, "KEPT")
        self.assertIn("run.log", why)
        self.assertTrue((wt / "_build").exists())

    def test_a_build_tree_nobody_named_is_ignored_data_like_any_other(self) -> None:
        wt = self.worktree("w")
        self.assertEqual(self.close(wt), ("KEPT", "ignored data that --regenerable does not name: _build/"))
        self.assertTrue((wt / "_build").exists())

    def test_a_regenerable_name_that_is_a_symlink_or_holds_a_tracked_file_is_not_regenerable(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "precious").write_text("x\n")
        wt = self.worktree("w", build=False)
        (wt / "_build").symlink_to(outside)
        verdict, _ = self.close(wt, "_build")
        self.assertEqual(verdict, "KEPT")
        self.assertTrue((outside / "precious").exists())
        (self.co / "keep").mkdir()
        (self.co / "keep" / "tracked").write_text("t\n")
        (self.co / ".gitignore").write_text("_build/\n*.log\nkeep/o\n")
        self.git(self.co, "add", "-A")
        self.git(self.co, "commit", "-q", "-m", "keep")
        self.git(self.co, "push", "-q", "origin", "main")
        mixed = self.worktree("mixed", build=False)
        (mixed / "keep" / "o").write_text("built\n")
        self.assertEqual(self.close(mixed, "keep")[0], "KEPT")
        self.assertTrue((mixed / "keep" / "tracked").exists())

    def nested(self, name: str) -> Path:
        """A worktree of a main whose tests write ``log_files/`` at three depths (ludics#1049)."""
        if not (self.co / "deep").exists():
            for tracked in ("deep/test/t.ml", "conf/c", "keep/log_files/tracked"):
                (self.co / tracked).parent.mkdir(parents=True, exist_ok=True)
                (self.co / tracked).write_text("t\n")
            (self.co / ".gitignore").write_text("_build/\n*.log\nlog_files/\n")
            self.git(self.co, "add", "-A")
            self.git(self.co, "add", "-f", "keep/log_files/tracked")
            self.git(self.co, "commit", "-q", "-m", "nested")
            self.git(self.co, "push", "-q", "origin", "main")
        wt = self.worktree(name)
        for logs in ("log_files", "deep/test/log_files", "conf/log_files"):
            (wt / logs).mkdir()
            (wt / logs / "run").write_text("regenerable\n")
        return wt

    def test_nested_ignored_directories_named_at_any_depth_go_with_the_tree(self) -> None:
        wt = self.nested("w")
        verdict, why = self.close(wt, "_build")
        self.assertEqual(verdict, "KEPT")
        for logs in ("conf/log_files/", "deep/test/log_files/", "log_files/"):
            self.assertIn(logs, why)
        self.assertEqual(self.close(wt, "_build", "**/log_files", dry=True)[0], "WOULD-REMOVE")
        self.assertEqual(self.close(wt, "_build", "**/log_files")[0], "REMOVED")
        self.assertFalse(wt.exists())

    def test_an_exact_nested_path_names_that_directory_alone(self) -> None:
        wt = self.nested("w")
        verdict, why = self.close(wt, "_build", "conf/log_files", "log_files")
        self.assertEqual(verdict, "KEPT")
        self.assertEqual(why, "ignored data that --regenerable does not name: deep/test/log_files/")
        self.assertEqual(self.close(wt, "_build", "**/test/log_files", "conf/log_files", "log_files")[0], "REMOVED")

    def test_an_ignored_path_a_nested_value_does_not_match_keeps_it_and_is_named(self) -> None:
        wt = self.nested("w")
        (wt / "deep" / "test" / "run.log").write_text("the only copy\n")
        (wt / "deep" / "test" / "log_files_old").mkdir()
        (wt / "deep" / "test" / "log_files_old" / "x.log").write_text("the only copy\n")
        verdict, why = self.close(wt, "_build", "**/log_files")
        self.assertEqual(verdict, "KEPT")
        self.assertIn("deep/test/run.log", why)
        self.assertIn("deep/test/log_files_old/", why)
        self.assertTrue((wt / "deep" / "test" / "log_files" / "run").exists())

    def test_a_matched_name_holding_tracked_or_untracked_files_is_not_regenerable(self) -> None:
        wt = self.nested("w")
        (wt / "keep" / "log_files" / "built").write_text("ignored, beside a tracked file\n")
        verdict, why = self.close(wt, "_build", "**/log_files")
        self.assertEqual(verdict, "KEPT")
        self.assertEqual(why, "ignored data that --regenerable does not name: keep/log_files/built")
        self.assertTrue((wt / "keep" / "log_files" / "tracked").exists())
        # A name whose directory holds a file the ignore rules let through is untracked data, not
        # regenerable: the clean-tree gate keeps it first.
        (self.co / ".gitignore").write_text("_build/\n*.log\nlog_files/\ncache/*\n!cache/notes\n")
        self.git(self.co, "commit", "-q", "-am", "cache")
        self.git(self.co, "push", "-q", "origin", "main")
        loose = self.nested("loose")
        (loose / "cache").mkdir()
        (loose / "cache" / "built").write_text("ignored\n")
        (loose / "cache" / "notes").write_text("untracked, not ignored\n")
        verdict, why = self.close(loose, "_build", "**/log_files", "**/cache")
        self.assertEqual(verdict, "KEPT")
        self.assertIn("uncommitted", why)
        self.assertTrue((loose / "cache" / "notes").exists())

    def test_a_trimmed_worktree_loses_its_nested_regenerable_directories_only(self) -> None:
        wt = self.nested("w")
        self.commit_in(wt)
        verdict, why = self.close(wt, "_build", "**/log_files")
        self.assertEqual(verdict, "TRIMMED")
        self.assertIn("removed _build conf/log_files deep/test/log_files log_files, kept the worktree", why)
        self.assertFalse((wt / "deep" / "test" / "log_files").exists())
        self.assertTrue((wt / "deep" / "test" / "t.ml").exists())
        self.assertTrue((wt / "mine").exists())

    def test_a_status_that_fails_on_the_ignored_listing_does_not_read_as_none(self) -> None:
        shim = self.tmp / "bin"
        shim.mkdir()
        real = shutil.which("git")
        (shim / "git").write_text(f'#!/bin/sh\ncase " $* " in *--ignored=*) exit 128 ;; esac\nexec {real} "$@"\n')
        (shim / "git").chmod(0o755)
        wt = self.worktree("w")
        (wt / "run.log").write_text("the only copy\n")
        verdict, why = self.close(wt, "_build", env={"PATH": f"{shim}:{os.environ['PATH']}"})
        self.assertEqual((verdict, why), ("KEPT", "cannot list its ignored paths (git exit 128: )"))
        self.assertTrue((wt / "run.log").exists())

    def test_a_git_operation_under_way_keeps_it_autostash_and_all(self) -> None:
        wt = self.worktree("w", build=False)
        (wt / ".gitignore").write_text("changed\n")
        script = wt.parent / "editor"
        script.write_text("#!/bin/sh\nprintf 'break\\n' > \"$1\"\n")
        script.chmod(0o755)
        self.git(wt, "-c", f"sequence.editor={script}", "rebase", "-i", "--autostash", "HEAD")
        self.assertEqual(self.git(wt, "status", "--porcelain"), "")
        verdict, why = self.close(wt)
        self.assertEqual((verdict, why), ("KEPT", "a Git operation is under way or left behind in it: rebase-merge"))
        self.git(wt, "rebase", "--abort")
        self.assertEqual((wt / ".gitignore").read_text(), "changed\n")

    def test_an_edit_hidden_behind_an_index_flag_keeps_it(self) -> None:
        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag):
                wt = self.worktree(flag.strip("-"), build=False)
                self.git(wt, "update-index", flag, ".gitignore")
                (wt / ".gitignore").write_text("the only copy\n")
                self.assertEqual(self.git(wt, "status", "--porcelain"), "")
                verdict, why = self.close(wt)
                self.assertEqual(verdict, "KEPT")
                self.assertIn("hidden from status by an index flag", why)
                self.assertEqual((wt / ".gitignore").read_text(), "the only copy\n")

    def test_a_private_ref_keeps_it(self) -> None:
        wt = self.worktree("w", build=False)
        self.git(wt, "update-ref", "refs/worktree/mine", "HEAD")
        self.assertEqual(self.close(wt), ("KEPT", "it holds a private ref: refs/worktree/mine"))

    def test_an_index_lock_keeps_it(self) -> None:
        wt = self.worktree("w", build=False)
        admin = Path(self.git(wt, "rev-parse", "--absolute-git-dir").strip())
        (admin / "index.lock").write_text("")
        self.assertEqual(self.close(wt)[0], "KEPT")
        self.assertTrue(wt.exists())
        (admin / "index.lock").unlink()

    def test_an_interrupted_runs_refs_do_not_answer_for_this_one(self) -> None:
        wt = self.worktree("w", build=False)
        self.commit_in(wt)
        self.git(self.co, "update-ref", "refs/fleet-close/old/gone", self.git(wt, "rev-parse", "HEAD").strip())
        self.assertEqual(self.close(wt)[0], "KEPT")
        self.assertTrue(wt.exists())

    def test_a_trailing_slash_does_not_hide_a_symlink(self) -> None:
        wt = self.worktree("w", build=False)
        link = self.tmp / "alias"
        link.symlink_to(wt)
        for spelled in (f"{link}/", f"{link}//"):
            with self.subTest(spelled=spelled):
                self.assertEqual(self.close(spelled), ("KEPT", "not a directory"))
        self.assertTrue(wt.exists())

    def test_what_is_no_linked_worktree_top_is_kept(self) -> None:
        wt = self.worktree("w", build=False)
        (wt / "sub").mkdir()
        (wt / "sub" / "f").write_text("f\n")
        self.git(wt, "add", "sub")
        self.git(wt, "commit", "-q", "-m", "sub")
        plain = self.tmp / "plain"
        plain.mkdir()
        link = self.tmp / "link"
        link.symlink_to(wt)
        afile = self.tmp / "afile"
        afile.write_text("x\n")
        for path, words in ((self.co, "main checkout"), (wt / "sub", "not the top of a worktree"), (plain, "not the top of a worktree"),
                            (link, "not a directory"), (afile, "not a directory")):
            with self.subTest(path=path.name):
                verdict, why = self.close(path)
                self.assertEqual(verdict, "KEPT")
                self.assertIn(words, why)
        self.assertTrue((self.co / ".git").exists() and (plain).exists() and link.is_symlink() and afile.exists())

    def test_a_git_locked_worktree_is_gits_to_refuse_and_force_is_never_passed(self) -> None:
        wt = self.worktree("w")
        self.git(self.co, "worktree", "lock", str(wt))
        verdict, why = self.close(wt, "_build")
        self.assertEqual(verdict, "KEPT")
        self.assertIn("git worktree remove failed", why)
        self.assertTrue((wt / "_build").exists())

    def test_a_path_already_gone_is_gone_so_a_re_run_is_safe(self) -> None:
        wt = self.worktree("w")
        self.assertEqual(self.close(wt, "_build")[0], "REMOVED")
        self.assertEqual(self.close(wt, "_build")[0], "GONE")

    def test_a_held_leg_lock_keeps_it(self) -> None:
        # The lock a leg takes, by the leg's own text: its file named by the shared function.
        wt = self.worktree("w")
        script = (f"STATE={shlex.quote(str(self.state))}\n" + leg.WORKTREE
                  + f'wkey=$(canon {shlex.quote(str(wt))}); leg_lock_file "$wkey"\n')
        lock = subprocess.run([BASH, "-c", script], capture_output=True, text=True, check=True).stdout
        (self.state / "leg-locks").mkdir(parents=True)
        with open(lock, "a", encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            verdict, why = self.close(wt, "_build")
        self.assertEqual(verdict, "KEPT")
        self.assertIn("another leg is using it", why)
        self.assertTrue((wt / "_build").exists())
        self.assertEqual(self.close(wt, "_build")[0], "REMOVED")

    def set_origin_head(self, branch: str = "main") -> None:
        self.git(self.co, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}")

    def write_project_regen(self, text: str) -> None:
        p = self.co / ".github" / "fleet-regenerable"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
        self.git(self.co, "add", ".github/fleet-regenerable")
        self.git(self.co, "commit", "-q", "-m", "regen")
        self.git(self.co, "push", "-q", "origin", "main")
        self.set_origin_head("main")

    def test_project_fleet_regenerable_from_origin_head_allows_removal_and_combines_with_cli(self) -> None:
        self.write_project_regen("# comment\n\n  _build  \n\t**/log_files\t\n")
        (self.co / "sub").mkdir(exist_ok=True)
        (self.co / "sub" / "t").write_text("t\n")
        (self.co / ".gitignore").write_text("_build/\nlog_files/\nextra/\n*.log\n")
        self.git(self.co, "add", "-A")
        self.git(self.co, "commit", "-q", "-m", "ignore")
        self.git(self.co, "push", "-q", "origin", "main")
        wt = self.worktree("w")
        (wt / "sub" / "log_files").mkdir(parents=True)
        (wt / "sub" / "log_files" / "a").write_text("x\n")
        before = self.git(self.co, "for-each-ref")
        verdict, why = self.close(wt)
        self.assertEqual(verdict, "REMOVED", why)
        self.assertFalse(wt.exists())
        self.assertEqual(self.git(self.co, "for-each-ref"), before)
        # CLI --regenerable adds to .github/fleet-regenerable; unlisted ignored file still keeps it.
        wt2 = self.worktree("w2")
        (wt2 / "extra").mkdir()
        (wt2 / "extra" / "b").write_text("x\n")
        verdict, why = self.close(wt2)
        self.assertEqual((verdict, why), ("KEPT", "ignored data that --regenerable does not name: extra/"))
        self.assertTrue((wt2 / "_build").exists())
        verdict, why = self.close(wt2, "extra")
        self.assertEqual(verdict, "REMOVED", why)
        self.assertFalse(wt2.exists())

    def test_project_fleet_regenerable_never_reads_worktree_head_or_non_remote_symref(self) -> None:
        # Worktree's own unmerged branch adds .github/fleet-regenerable: origin/main lacks it, so KEPT.
        self.set_origin_head("main")
        wt = self.worktree("w")
        (wt / ".github").mkdir(exist_ok=True)
        (wt / ".github" / "fleet-regenerable").write_text("_build\n")
        self.git(wt, "add", ".github/fleet-regenerable")
        self.git(wt, "commit", "-q", "-m", "self-vouch")
        self.git(wt, "push", "-q", "origin", "HEAD:refs/heads/topic")
        verdict, why = self.close(wt)
        self.assertEqual((verdict, why), ("KEPT", "ignored data that --regenerable does not name: _build/"))
        # A symbolic refs/remotes/origin/HEAD pointing outside refs/remotes/origin/ is never read.
        self.git(self.co, "branch", "local-topic", self.git(wt, "rev-parse", "HEAD").strip())
        self.git(self.co, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/local-topic")
        verdict, why = self.close(wt)
        self.assertEqual((verdict, why), ("KEPT", "ignored data that --regenerable does not name: _build/"))
        self.assertTrue(wt.exists())

    def test_project_fleet_regenerable_reads_fresh_remote_policy_and_ignores_replacements(self) -> None:
        # Local origin/main still lists _build, while remote main has revoked _build: must KEEP.
        self.write_project_regen("_build\n")
        wt = self.worktree("revoked")
        # Push a revocation from a second clone so self.co's local refs/remotes/origin/main stays stale.
        other = self.tmp / "other"
        self.git(self.tmp, "clone", "-q", str(self.remote), str(other))
        (other / ".github" / "fleet-regenerable").write_text("# revoked\n")
        self.git(other, "commit", "-q", "-am", "revoke")
        self.git(other, "push", "-q", "origin", "main")
        before = self.git(self.co, "for-each-ref")
        verdict, why = self.close(wt)
        self.assertEqual((verdict, why), ("KEPT", "ignored data that --regenerable does not name: _build/"))
        self.assertTrue((wt / "_build").exists())
        self.assertEqual(self.git(self.co, "for-each-ref"), before)
        # Local refs/replace/* spoofing .github/fleet-regenerable blob is ignored.
        remote_head = self.git(other, "rev-parse", "HEAD").strip()
        real_blob = self.git(other, "rev-parse", f"{remote_head}:.github/fleet-regenerable").strip()
        self.git(self.co, "fetch", "-q", "origin", "main")
        fake_file = self.tmp / "fake-regen"
        fake_file.write_text("_build\n")
        fake_blob = self.git(self.co, "hash-object", "-w", str(fake_file)).strip()
        self.git(self.co, "replace", real_blob, fake_blob)
        verdict, why = self.close(wt)
        self.assertEqual((verdict, why), ("KEPT", "ignored data that --regenerable does not name: _build/"))
        self.assertTrue((wt / "_build").exists())
        # Unreachable remote does not fall back to stale local tracking ref.
        self.git(self.co, "replace", "-d", real_blob)
        self.git(self.co, "update-ref", "refs/remotes/origin/main", "HEAD")
        wt2 = self.worktree("offline")
        self.git(self.co, "remote", "set-url", "origin", str(self.tmp / "missing.git"))
        verdict, why = self.close(wt2)
        self.assertEqual((verdict, why), ("KEPT", "ignored data that --regenerable does not name: _build/"))
        self.assertTrue((wt2 / "_build").exists())

    def test_project_fleet_regenerable_malformed_cr_nul_or_non_regular_fails_closed(self) -> None:
        bad_contents = [
            ("escape", "../escape\n"),
            ("glob", "*\n"),
            ("inline-comment", "_build # comment\n"),
            ("dotgit", ".GIT\n"),
            ("non-ascii", "café\n"),
            ("cr", "_build\r\n"),
            ("nul", "_build\x00\n"),
        ]
        for name, content in bad_contents:
            with self.subTest(name=name):
                self.write_project_regen(content)
                wt = self.worktree(f"bad-{name}", build=False)
                verdict, why = self.close(wt)
                self.assertEqual(verdict, "KEPT", why)
                self.assertIn(".github/fleet-regenerable", why)
                self.assertTrue(wt.exists())
        # Symlink at .github/fleet-regenerable (mode 120000) is refused.
        p = self.co / ".github" / "fleet-regenerable"
        p.unlink()
        (self.co / "target").write_text("_build\n")
        p.symlink_to("../target")
        self.git(self.co, "add", "-A")
        self.git(self.co, "commit", "-q", "-m", "symlink")
        self.git(self.co, "push", "-q", "origin", "main")
        wt = self.worktree("bad-symlink")
        verdict, why = self.close(wt)
        self.assertEqual(verdict, "KEPT")
        self.assertIn("not a regular file (mode 120000)", why)
        self.assertTrue((wt / "_build").exists())

    def test_repo_own_fleet_regenerable_parses_cleanly(self) -> None:
        own = ROOT / ".github" / "fleet-regenerable"
        self.assertTrue(own.is_file(), f"missing {own}")
        raw = own.read_bytes()
        self.assertNotIn(b"\x00", raw)
        self.assertNotIn(b"\r", raw)
        entries = [line.strip(" \t") for line in raw.decode("utf-8").splitlines()
                   if line.strip(" \t") and not line.strip(" \t").startswith("#")]
        self.assertIn("**/__pycache__", entries)
        for entry in entries:
            self.assertTrue(farsideclose.regenerable_value(entry), entry)

    def test_python_and_shell_regenerable_validators_agree_on_every_shape(self) -> None:
        samples = [
            "_build", ".cache", ".cache/x", "arrayjit/test/log_files", "**/log_files", "**/__pycache__",
            "**/a/b", ".a", "_a", "._a", ".gitignore",
            "", "/abs", "/", "../x", "a/../b", "a/./b", "a//b", "a/", "./a", "**", "**/", "*",
            "*/log_files", "**/**/x", "a/**/b", "a/**", "log_*", "lo?", "[l]og", ".git", ".GIT",
            "**/.git", "x/.git", "x/.GIT", "a/-x", "-x", "..x", ".-x", "a\\b", "a b", "**/..", "**/.","café",
        ]
        script = farsideclose.VALID_REGEN + 'for v in "$@"; do if valid_regen "$v"; then echo 1; else echo 0; fi; done\n'
        done = subprocess.run([BASH, "-c", script, "--", *samples], capture_output=True, text=True, check=True)
        shell_verdicts = [line == "1" for line in done.stdout.splitlines()]
        py_verdicts = [farsideclose.regenerable_value(s) for s in samples]
        self.assertEqual(shell_verdicts, py_verdicts, list(zip(samples, shell_verdicts, py_verdicts)))


def record(rid: str, *, state: str = "running", host: str = "rog", wave: str = "w", worker: str = "wk", checkout: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"request_id": rid, "state": state, "request": {"execution_host": host, "wave": wave, "worker": worker}}
    if checkout:
        out["checkout"] = checkout
    return out


class Near(unittest.TestCase):
    """What the near side keeps without asking a box, and the verb's statuses."""

    def setUp(self) -> None:
        self.cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                               {"HOME": "/h", "FLEET_BOXES": "rog mac", "FLEET_LOCAL_BOX": "mac", "FLEET_ANCHOR": "mac",
                                "FLEET_COORDINATOR": "c"}, host="mac")

    def row(self, task: str = "t1", placed: list[tuple[str, str]] | None = None, **fields: str) -> dict[str, Any]:
        """A row as the store serves it (boardstore's THE PLACEMENTS): its fields, its placements."""
        pairs = [("rog", "/h/wts/w1")] if placed is None else placed
        return {"task": task, "fields": {"state": "merged", **fields},
                "placements": [{"box": box, "path": path} for box, path in pairs]}

    def plan(self, rows: list[dict[str, Any]], records: list[dict[str, Any]] | None = None,
             chosen: list[str] | None = None) -> list[farsideclose.Word]:
        return farsideclose.plan(self.cfg, "w", farsideclose.rows_of({"tasks": rows}), chosen or [], records or [])

    def held(self, rows: list[dict[str, Any]], records: list[dict[str, Any]] | None = None) -> list[str]:
        return [w.held for w in self.plan(rows, records)]

    def test_observations_require_exact_identity_checkout_and_observed_object_id(self) -> None:
        sha = "a" * 40
        rec = record("leg", state="concluded", checkout="/h/wts/w1/")
        rec["observed_sha"] = sha
        row = self.row(worker="wk")
        def read(r: dict[str, Any]) -> tuple[str, ...]:
            return self.plan([row], [r])[0].observed
        self.assertEqual(read(rec), (sha,))
        for key, value in (("state", "running"), ("checkout", "/h/wts/w1/sub"),
                           ("checkout", "/h/wts/./w1"), ("observed_sha", "a" * 39),
                           ("observed_sha", None)):
            with self.subTest(key=key, value=value):
                self.assertEqual(read({**rec, key: value}), ())
        for key in ("worker", "wave", "execution_host"):
            self.assertEqual(read({**rec, "request": {**rec["request"], key: "other"}}), ())
        self.assertEqual(read({**rec, "observed_sha": None, "resolved_revision": sha}), ())
        self.assertEqual(self.plan([self.row()], [rec])[0].observed, ())

    def test_only_a_placement_of_the_grammar_reaches_a_box(self) -> None:
        # WHAT IT READS: each pair whole. A blank, a ``:`` or a ``none`` in a path is a name like any
        # other; a Windows path, a control or line-separator character (the far side's ``$(...)`` drops
        # a trailing newline) and an unknown box are KEPT before the box is asked.
        for box, path, why in (("elsewhere", "/h/w", "no box of this fleet"), ("none", "/h/w", "no box of this fleet"),
                               ("rog", "relative/w", "not an absolute path"), ("rog", "/", "not an absolute path"),
                               ("rog", "/h/../etc", "not an absolute path"), ("rog", "/h/./w", "not an absolute path"),
                               ("rog", "~/w", "not an absolute path"), ("rog", "/h//w", "not an absolute path"),
                               ("win", "C:/src/repo", "no box of this fleet"), ("rog", "C:/src/repo", "not an absolute path"),
                               ("rog", "/h/w\n", "control or line-separator"), ("rog", "/h/tab\there", "control or line-separator"),
                               ("rog", "/h/sep\u2028tail", "control or line-separator")):
            with self.subTest(box=box, path=path):
                self.assertIn(why, farsideclose.judge(self.cfg, box, path)[1])
        for box, path, named in (("rog", "/h/w:1", "rog"), ("local", "/h/w/", "mac"), ("rog", "/h/team repo-worktrees/w1", "rog"),
                                 ("rog", "/h/none", "rog")):
            with self.subTest(box=box, path=path):
                self.assertEqual(farsideclose.judge(self.cfg, box, path), (named, ""))

    def test_a_word_the_transport_or_the_cleanup_roster_refuses_is_kept_and_the_next_word_still_planned(self) -> None:
        # ludics#1528: the transport's validator (a roster entry ssh would read as an option), then the
        # cleanup's own roster/local rule: an anchor or lab host the transport admits by an alias is
        # no cleanup target. Each is held here, so close_on_box never sees it.
        self.cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                               {"HOME": "/h", "FLEET_BOXES": "rog mac -bad", "FLEET_LOCAL_BOX": "mac",
                                "FLEET_ANCHOR": "anchor-alias", "FLEET_LAB_HOST": "lab-alias", "FLEET_COORDINATOR": "c"},
                               host="mac")
        held = self.held([self.row(placed=[("-bad", "/wt/a"), ("anchor-alias", "/wt/b"), ("lab-alias", "/wt/c"), ("rog", "/wt/d")])])
        self.assertIn("-bad is no box of this fleet (FLEET_BOXES:", held[0])
        for why in held[1:3]:
            self.assertIn("is no box of this fleet (a cleanup reaches FLEET_BOXES or this box only)", why)
        self.assertEqual(held[3:], [""])

    def test_a_live_row_or_a_state_that_is_no_done_word_keeps_its_words(self) -> None:
        for state in ("reviewing", "launched", "whatever", ""):
            with self.subTest(state=state):
                self.assertIn("not a done word", self.held([self.row(state=state)])[0])
        self.assertEqual(self.held([self.row(state="merged; PR #1")]), [""])

    def test_a_word_a_not_done_row_also_names_is_kept(self) -> None:
        got = self.held([self.row("t1"), self.row("t2", [("rog", "/h/wts/w1"), ("rog", "/h/wts/w2")], state="reviewing")])
        self.assertEqual(got[0], "a row that is not done names it too")
        got = self.held([self.row("t1"), self.row("t2", [("rog", "/h/wts/w1/")], state="reviewing")])
        self.assertEqual(got[0], "a row that is not done names it too")
        got = self.held([self.row("t1", [("local", "/h/wts/w1")]), self.row("t2", [("mac", "/h/wts/w1")], state="reviewing")])
        self.assertEqual(got[0], "a row that is not done names it too")
        # A path with a blank is one placement: a live row naming only its first part protects nothing of it.
        spaced = [("rog", "/h/team repo-worktrees/w1")]
        self.assertEqual(self.held([self.row("t1", spaced), self.row("t2", [("rog", "/h/team")], state="reviewing")])[0], "")
        self.assertEqual(self.held([self.row("t1", spaced), self.row("t2", spaced, state="reviewing")])[0],
                         "a row that is not done names it too")

    def test_a_live_row_protects_every_spelling_of_its_worktrees_and_its_own_worktree(self) -> None:
        """The live-row gate reads what prep reads (board.row_placements: a row's agent_host with worktree,
        and its placements) under prep's one key (board.place_key), so another spelling of one directory
        a live row names -- a ``.``, a ``//``, a lexical ``..``, a leading ``//``, a case-only difference,
        NFD -- keeps the merged row's worktree, under --task too, and the box is never asked."""
        merged = self.row("t1", [("rog", "/srv/team wt")])
        cafe = self.row("t1", [("rog", "/srv/caf\u00e9")])
        for other, done in (
                ({"task": "t2", "fields": {"state": "reviewing", "agent_host": "rog", "worktree": "/srv/team wt"}}, merged),
                ({"task": "t2", "fields": {"state": "reviewing", "agent_host": "rog", "worktree": "/srv/./team wt"}}, merged),
                (self.row("t2", [("rog", "/srv/./team wt")], state="reviewing"), merged),
                (self.row("t2", [("rog", "/srv//team wt")], state="reviewing"), merged),
                (self.row("t2", [("rog", "//srv/team wt")], state="reviewing"), merged),
                (self.row("t2", [("rog", "/srv/Team WT/")], state="reviewing"), merged),
                (self.row("t2", [("rog", "/srv/cafe\u0301")], state="reviewing"), cafe),
                (self.row("t2", [("local", "/srv/sub/../../srv/team wt")], state="reviewing"),
                 self.row("t1", [("mac", "/srv/team wt")]))):
            with self.subTest(other=other):
                self.assertIn(self.held([done, other])[0], ("a row that is not done names it too",
                                                          "a row that is not done names a path with .. on mac, which cannot"
                                                          " be compared lexically"))
                rc, said, _, boxes = self.run_verb(["w", "--task", "t1"], self.board(done, other))
                self.assertEqual((rc, boxes.call_count), (3, 0), said)
        # A live path with a ``..`` that does not even resolve lexically to it keeps every worktree on its box,
        # and only there.
        dots = self.row("t2", [("rog", "/link/../elsewhere")], state="reviewing")
        self.assertIn("names a path with .. on rog", self.held([merged, dots])[0])
        self.assertEqual(self.held([self.row("t1", [("mac", "/srv/team wt")]), dots])[0], "")
        # A backslash is a filename character in a POSIX path: no ``..`` component there, so nothing is held for
        # it; in a drive-letter path it is a separator.
        backslash = self.row("t2", [("rog", "/srv/build\\..\\cache")], state="reviewing")
        self.assertEqual(self.held([merged, backslash])[0], "")
        windows = self.row("t2", [("rog", "C:\\src\\..\\other")], state="reviewing")
        self.assertIn("names a path with .. on rog", self.held([merged, windows])[0])
        # A done row's own worktree protects nothing, and a merely similar path is no other spelling.
        for other in (self.row("t2", [("rog", "/srv/team wt")]), self.row("t2", [("rog", "/srv/team wt2")], state="reviewing"),
                      self.row("t2", [("mac", "/srv/team wt")], state="reviewing")):
            with self.subTest(other=other):
                self.assertEqual(self.held([merged, other])[0], "")

    def test_an_outstanding_record_keeps_it_by_each_way_it_can_refer_to_it(self) -> None:
        row = self.row(standing="s1", requests="r1", worker="wk")
        for rec in (record("s1", worker="z", wave="z"), record("r1", worker="z", wave="z", host="mac"),
                    record("x", host="mac"), record("x", worker="z", checkout="/h/wts/w1/"),
                    record("x", worker="z", checkout="/h/wts/w1/sub"), record("x", worker="z", checkout="/h/wts//w1"),
                    record("x", worker="z", checkout="/h/wts/./w1"), record("x", worker="z", checkout="//h/wts/w1"),
                    record("x", worker="z", checkout="/h/other/../wts/w1")):
            with self.subTest(rec=rec):
                self.assertIn("outstanding reservation", self.held([row], [rec])[0])
        here = self.row(placed=[("local", "/h/wts/w1")], worker="wk")
        for rec in (record("x", worker="z", host="mac", checkout="/h/wts/w1"), record("x", worker="z", host="local", checkout="/h/wts/w1")):
            with self.subTest(rec=rec):
                self.assertIn("outstanding reservation", self.held([here], [rec])[0])

    def test_a_concluded_record_or_anothers_on_another_box_keeps_nothing(self) -> None:
        row = self.row(standing="s1", worker="wk")
        for rec in (record("s1", state="concluded"), record("x", worker="z", host="mac", checkout="/h/wts/w1"),
                    record("x", worker="z", checkout="/h/wts/w10"), record("x", worker="wk", wave="other")):
            with self.subTest(rec=rec):
                self.assertEqual(self.held([row], [rec]), [""])

    def test_a_row_from_before_the_placements_is_never_split_and_keeps_what_it_may_name(self) -> None:
        """ludics#1558: an unconverted row (an old ``farside`` text, not blank or ``none``) is one KEPT entry
        naming the repair; its own placements are kept with it; a live one keeps every placement on the board,
        even another task's under --task; a done one that is not selected stops nothing."""
        old = "rog:/h/team repo-worktrees/w9 rog:/h/wts/w8"
        words = self.plan([self.row("t9", [], farside=old)])
        self.assertEqual([(w.text, w.box, w.path) for w in words], [(f"farside={old}", "", "")])
        self.assertIn("from before ludics#1558", words[0].held)
        self.assertIn("replace_placements=", words[0].held)
        mixed = self.plan([self.row("t9", [("rog", "/h/wts/w7")], farside=old)])
        self.assertEqual([w.text for w in mixed], [f"farside={old}", "rog:/h/wts/w7"])
        self.assertIn("also holds a farside field", mixed[1].held)
        live = self.plan([self.row("t1"), self.row("t9", [], farside=old, state="reviewing")], chosen=["t1"])
        self.assertEqual(len(live), 1)
        self.assertIn("rows not done hold a farside field from before ludics#1558, which cannot be read for this gate: t9: ",
                      live[0].held)
        done = self.plan([self.row("t1"), self.row("t9", [], farside=old)], chosen=["t1"])
        self.assertEqual([w.held for w in done], [""])
        for blank in ("none", "  none ", "", " "):
            with self.subTest(blank=blank):
                self.assertEqual(self.held([self.row("t1"), self.row("t9", [], farside=blank, state="reviewing")]), [""])

    def run_verb(self, args: list[str], doc: Any, *, reg: Done | None = None, far: list[Done] | None = None,
                 gate: int = 0) -> tuple[int, str, mock.Mock, mock.Mock]:
        out = io.StringIO()
        records = '[]'
        with mock.patch.object(farsideclose, "anchor_gate", return_value=gate) as lease, \
                mock.patch.object(farsideclose, "board_document", return_value=doc), \
                mock.patch.object(farsideclose, "listing", return_value=reg or Done(0, records)), \
                mock.patch.object(farsideclose, "run_on", side_effect=far or []) as boxes, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = farsideclose.cmd_farside_close(self.cfg, args)
        return rc, out.getvalue(), lease, boxes

    def board(self, *rows: dict[str, Any]) -> dict[str, Any]:
        return {"tasks": list(rows)}

    def test_the_status_says_whether_anything_stayed(self) -> None:
        doc = self.board(self.row(placed=[("rog", "/h/a"), ("rog", "/h/b")]))
        ok, gone, kept, trimmed = Done(0, "REMOVED\twhy\n"), Done(0, "GONE\twhy\n"), Done(0, "KEPT\twhy\n"), Done(0, "TRIMMED\twhy\n")
        self.assertEqual(self.run_verb(["w"], doc, far=[ok, gone])[0], 0)
        self.assertEqual(self.run_verb(["w"], doc, far=[ok, kept])[0], 3)
        self.assertEqual(self.run_verb(["w"], doc, far=[ok, trimmed])[0], 3)
        rc, said, _, _ = self.run_verb(["w"], doc, far=[Done(UNREACHABLE, ""), kept])
        self.assertEqual(rc, 4)
        self.assertIn("FARSIDE UNREACHABLE rog:/h/a (t1): rog did not answer", said)
        self.assertIn("FARSIDE CLOSE w: 1 kept, 1 unreachable", said)
        # A name ssh refused: the same exit, and nothing to wake.
        refused = Done(UNREACHABLE, "", unresolved="Could not resolve hostname rog: Name or service not known")
        rc, said, _, _ = self.run_verb(["w"], doc, far=[refused, kept])
        self.assertEqual(rc, 4)
        self.assertIn("FARSIDE UNRESOLVED rog:/h/a (t1): rog was not reached, its name does not resolve (ssh: Could not", said)
        self.assertIn("FARSIDE CLOSE w: 1 kept, 1 unresolved", said)
        self.assertNotIn("wake", said)

    def test_what_was_set_aside_is_a_word_of_its_own_after_its_placement(self) -> None:
        doc = self.board(self.row(placed=[("rog", "/h/a/"), ("rog", "/h/b")]))
        rc, said, _, boxes = self.run_verb(["w"], doc, far=[Done(0, "GONE\twhy\t10 2\n"), Done(0, "REMOVED\ttwo\n"),
                                                            Done(0, "KEPT\tten\n"), Done(0, "GONE\twhy\n")])
        self.assertEqual(rc, 3)
        self.assertEqual(said.splitlines()[:-1], [
            "FARSIDE GONE rog:/h/a/ (t1): why", "FARSIDE REMOVED rog:/h/.fleet-leg-aside.a.2 (t1): two",
            "FARSIDE KEPT rog:/h/.fleet-leg-aside.a.10 (t1): ten", "FARSIDE GONE rog:/h/b (t1): why"])
        # (cfg, box, script, [path, remote, bound, dry, token, observed, aside, ...])
        self.assertEqual([(call.args[3][0], call.args[3][6]) for call in boxes.call_args_list],
                         [("/h/a/", "0"), ("/h/.fleet-leg-aside.a.2", "1"), ("/h/.fleet-leg-aside.a.10", "1"), ("/h/b", "0")])

    def test_what_was_set_aside_is_kept_while_a_record_or_a_live_row_is_on_it(self) -> None:
        far = [Done(0, "REMOVED\twhy\t1 2\n")]
        record = {"request_id": "r9", "state": "running", "checkout": "/h/.fleet-leg-aside.a.1", "request": {"execution_host": "rog"}}
        doc = self.board(self.row("t1", [("rog", "/h/a")]), self.row("t2", [("rog", "/h/.fleet-leg-aside.a.2")], state="reviewing"))
        rc, said, _, boxes = self.run_verb(["w", "--task", "t1"], doc, reg=Done(0, json.dumps([record])), far=far)
        self.assertEqual((rc, boxes.call_count), (3, 1), said)
        self.assertIn("FARSIDE KEPT rog:/h/.fleet-leg-aside.a.1 (t1): outstanding reservation: r9", said)
        self.assertIn("FARSIDE KEPT rog:/h/.fleet-leg-aside.a.2 (t1): a row that is not done names it too", said)
        # A record open on the placement itself keeps what was set aside from it: the box is not asked.
        rc, said, _, boxes = self.run_verb(["w", "--task", "t1"], doc, reg=Done(0, json.dumps([{**record, "checkout": "/h/a"}])))
        self.assertEqual((rc, boxes.call_count), (3, 0), said)

    def test_an_open_record_keeps_its_worktree_however_its_checkout_is_spelled(self) -> None:
        nfc, nfd = "/h/caf\u00e9", "/h/cafe\u0301"
        for placed, bound in (("/h/a", "/H/A"), (nfc, nfd), (nfd, nfc), ("/h/a", "//h/./A/sub")):
            with self.subTest(placed=placed, bound=bound):
                record = {"request_id": "r9", "state": "running", "checkout": bound, "request": {"execution_host": "rog"}}
                rc, said, _, boxes = self.run_verb(["w"], self.board(self.row(placed=[("rog", placed)])), reg=Done(0, json.dumps([record])))
                self.assertEqual((rc, boxes.call_count), (3, 0), said)
                self.assertIn("outstanding reservation: r9", said)
        for name, bound in (("a", "/H/.Fleet-Leg-Aside.A.1"), ("caf\u00e9", "/h/.fleet-leg-aside.cafe\u0301.1")):
            with self.subTest(aside=bound):
                record = {"request_id": "r9", "state": "running", "checkout": bound, "request": {"execution_host": "rog"}}
                rc, said, _, boxes = self.run_verb(["w"], self.board(self.row(placed=[("rog", f"/h/{name}")])),
                                                   reg=Done(0, json.dumps([record])), far=[Done(0, "REMOVED\twhy\t1\n")])
                self.assertEqual((rc, boxes.call_count), (3, 1), said)
                self.assertIn("(t1): outstanding reservation: r9", said)

    def test_a_far_side_that_gave_no_verdict_is_kept_never_counted_removed(self) -> None:
        doc = self.board(self.row())
        for far in (Done(1, ""), Done(0, "REMOVED but no tab\n"), Done(0, "ERASED\twhy\n"), Done(1, "REMOVED\twhy\n")):
            with self.subTest(far=far):
                rc, said, _, _ = self.run_verb(["w"], doc, far=[far])
                self.assertEqual(rc, 3)
                self.assertIn("gave no verdict", said)

    def test_a_row_with_unconfirmed_legs_is_kept_whole_and_no_box_is_asked(self) -> None:
        """boardstore's UNCONFIRMED: launch could not confirm a leg's reservation, so the selected row's every
        placement is KEPT before any box is asked, naming the reconciliation; another row goes on."""
        row = self.row("t1", [("rog", "/h/a"), ("mac", "/h/b")])
        row["unconfirmed"] = [{"box": "rog", "path": "/h/a"}]
        rc, said, _, boxes = self.run_verb(["w", "--task", "t1"], self.board(row, self.row("t2", [("rog", "/h/c")])))
        self.assertEqual((rc, boxes.call_count), (3, 0), said)
        self.assertIn("FARSIDE KEPT unconfirmed=rog:/h/a (t1): no launch confirmed", said)
        self.assertIn("FARSIDE KEPT rog:/h/a (t1): its row has unconfirmed legs", said)
        self.assertIn("FARSIDE KEPT mac:/h/b (t1): its row has unconfirmed legs", said)
        rc, said, _, boxes = self.run_verb(["w", "--task", "t2"], self.board(row, self.row("t2", [("rog", "/h/c")])),
                                           far=[Done(0, "REMOVED\twhy\n")])
        self.assertEqual((rc, boxes.call_count), (0, 1), said)

    def test_one_recovery_hint_leaves_a_pending_cli_row_intact_wherever_it_is_reported(self) -> None:
        """THE ONE RECOVERY HINT: every hold or unconverted row farside-close reports names the same recovery,
        whichever task owns it. A pending CLI row (its proposed legs settled only by its launch or cancel) is
        left intact; a settled row, and a pending native one (its prep reserved its legs), are reconciled now."""
        intact = "leave a pending CLI row intact until its launch or cancel"
        now = "replace_placements=[{"
        for fields, want, absent in (({"state": "merged #7"}, now, intact),
                                     ({"state": "pending", "transport": "cli"}, intact, now),
                                     ({"state": "pending"}, intact, now),  # transport absent: a CLI row (boardstore.cli_row)
                                     ({"state": "pending", "transport": "subagent"}, now, intact)):
            with self.subTest(fields=fields):
                words = self.plan([self.row("t9", [("rog", "/h/w9")], farside="rog:/h/w9-gpu", **fields)])
                self.assertEqual(len(words), 2)
                for word in words:
                    self.assertIn(want, word.held)
                    self.assertNotIn(absent, word.held)

    def test_one_recovery_hint_before_launch_leaves_a_current_cli_preps_row_intact(self) -> None:
        """Before launch, a current CLI prep's row: pending, its proposed leg held UNCONFIRMED."""
        intact = "leave a pending CLI row intact until its launch or cancel"
        now = "replace_placements=[{"
        prepped = self.row("t9", [("rog", "/h/w9-gpu")], state="pending", transport="cli")
        prepped["unconfirmed"] = [{"box": "rog", "path": "/h/w9-gpu"}]
        words = self.plan([prepped])
        self.assertEqual([w.text for w in words], ["unconfirmed=rog:/h/w9-gpu", "rog:/h/w9-gpu"])
        for word in words:
            self.assertIn(intact, word.held)
            self.assertNotIn(now, word.held)

    def test_one_recovery_hint_on_a_siblings_selection_names_an_old_pending_cli_rows_recovery(self) -> None:
        """A finished sibling selected while an old pending CLI row stands: the hold names that row's recovery."""
        intact = "leave a pending CLI row intact until its launch or cancel"
        now = "replace_placements=[{"
        words = self.plan([self.row("t1", [("rog", "/h/w1")]), self.row("t9", [], farside="rog:/h/w9-gpu", state="pending", transport="cli")],
                          chosen=["t1"])
        self.assertEqual(len(words), 1)
        self.assertIn(f"t9: {intact}", words[0].held)
        self.assertNotIn(now, words[0].held)

    def test_a_board_with_no_words_is_done(self) -> None:
        for row in (self.row(placed=[]), {"task": "t1", "fields": {"state": "merged", "farside": "none"}},
                    {"task": "t1", "fields": {"state": "merged", "farside": " none  "}}, {"task": "t1", "fields": {"state": "merged"}}):
            with self.subTest(row=row):
                rc, said, _, boxes = self.run_verb(["w"], self.board(row))
                self.assertEqual((rc, boxes.call_count), (0, 0))
                self.assertIn("no far-side worktrees", said)

    def test_a_path_with_a_blank_reaches_its_box_whole_and_an_unreadable_one_never_does(self) -> None:
        """ludics#1558: a placement travels as one argument, whatever blank it holds; one the far side
        could not be handed faithfully, or an unconverted row, never reaches a box."""
        spaced = "/h/team repo-worktrees/w1"
        rc, said, _, boxes = self.run_verb(["w"], self.board(self.row(placed=[("rog", spaced)])), far=[Done(0, "REMOVED\twhy\n")])
        self.assertEqual((rc, boxes.call_count), (0, 1))
        self.assertEqual((boxes.call_args.args[1], boxes.call_args.args[3][0]), ("rog", spaced))
        self.assertIn(f"FARSIDE REMOVED 'rog:{spaced}' (t1)", said)
        for path in ("/h/new\nline", "/h/w\n", "/h/sep\u2028tail"):
            with self.subTest(path=path):
                rc, said, _, boxes = self.run_verb(["w"], self.board(self.row(placed=[("rog", path)])))
                self.assertEqual((rc, boxes.call_count), (3, 0))
                self.assertIn(f"FARSIDE KEPT {json.dumps('rog:' + path)} (t1): a path holding a control", said)
                self.assertEqual(said.count("\n"), 2, said)  # the verdict line and the count: no path breaks a line
        rc, said, _, boxes = self.run_verb(["w"], self.board({"task": "t1", "fields": {"state": "merged", "farside": "rog:/h/a b"}}))
        self.assertEqual((rc, boxes.call_count), (3, 0))
        self.assertIn("FARSIDE KEPT 'farside=rog:/h/a b' (t1): a farside field from before ludics#1558", said)

    def test_a_registry_that_cannot_be_read_touches_no_box(self) -> None:
        doc = self.board(self.row())
        for reg, want in ((Done(UNREACHABLE, ""), 4), (Done(1, ""), 1), (Done(0, "not json"), 1)):
            with self.subTest(reg=reg):
                rc, said, _, boxes = self.run_verb(["w"], doc, reg=reg)
                self.assertEqual((rc, boxes.call_count), (want, 0))
                self.assertIn("nothing removed", said)

    def test_the_lease_is_asked_of_a_removal_not_of_a_dry_run(self) -> None:
        doc = self.board(self.row())
        rc, _, lease, boxes = self.run_verb(["w"], doc, gate=1)
        self.assertEqual((rc, lease.call_count, boxes.call_count), (1, 1, 0))
        rc, _, lease, boxes = self.run_verb(["w", "--dry-run"], doc, gate=1, far=[Done(0, "WOULD-REMOVE\twhy\n")])
        self.assertEqual((rc, lease.call_count, boxes.call_count), (0, 0, 1))
        self.assertEqual(boxes.call_args.args[3][3], "1")

    def test_task_narrows_the_rows_and_an_unknown_one_touches_no_box(self) -> None:
        doc = self.board(self.row("t1", [("rog", "/h/a")]), self.row("t2", [("rog", "/h/b")]))
        rc, said, _, boxes = self.run_verb(["w", "--task", "t2"], doc, far=[Done(0, "REMOVED\twhy\n")])
        self.assertEqual((rc, boxes.call_count), (0, 1))
        self.assertIn("rog:/h/b", said)
        rc, said, _, boxes = self.run_verb(["w", "--task", "t9"], doc)
        self.assertEqual((rc, boxes.call_count), (1, 0))

    def test_usage(self) -> None:
        for args in ([], ["--dry-run"], ["w", "x"], ["w", "--bogus"], ["w", "--task"], ["w", "--remote", "a b"], ["w", "--remote", "--upload-pack=x"],
                     ["w", "--regenerable", ".."], ["w", "--regenerable", "."],
                     ["w", "--regenerable", "-x"], ["w", "--regenerable", ".git"], ["w", "--regenerable", ""]):
            with self.subTest(args=args), self.assertRaises(cli.Exit) as raised:
                farsideclose.parse(args)
            self.assertEqual(raised.exception.rc, 2)
        self.assertEqual(farsideclose.parse(["w", "--regenerable", "_build", "--regenerable", ".cache", "--remote", "up", "--dry-run"]),
                         ("w", [], ["_build", ".cache"], "up", True))

    def test_a_regenerable_value_is_a_path_inside_the_worktree_or_that_path_at_any_depth(self) -> None:
        # ludics#1049: nested names and `**/` are new; nothing escapes the tree or matches everything.
        for value in ("/abs", "/", "../x", "a/../b", "a/./b", "a//b", "a/", "./a", "**", "**/", "*", "*/log_files",
                      "**/**/x", "a/**/b", "a/**", "log_*", "lo?", "[l]og", "**/.git", "x/.git", "x/.GIT", "a/-x",
                      "a\\b", "a b", "**/..", "**/."):
            with self.subTest(value=value), self.assertRaises(cli.Exit) as raised:
                farsideclose.parse(["w", "--regenerable", value])
            self.assertEqual(raised.exception.rc, 2)
        values = ["arrayjit/test/log_files", "**/log_files", "**/a/b", ".cache/x"]
        self.assertEqual(farsideclose.parse(["w", *[w for v in values for w in ("--regenerable", v)]])[2], values)


class RowDone(unittest.TestCase):
    def test_row_done_is_the_phase_board_check_reads(self) -> None:
        """#1210's item: row_done reads the state as ``takeover.phase_of`` does, with the same verdicts the old
        ``state``-else-``status`` read gave on every shape of row."""
        from ludics.fleetworker.takeover import DONE_STATES, state_word
        rows: list[dict[str, str]] = [{"state": "merged #1"}, {"status": "done"}, {"state": "Closed.", "status": "launched"},
                                      {"state": "reviewing", "status": "merged"}, {"state": "done-merged"}, {"pr": "4"},
                                      {"state": ""}, {"status": "dropped (scope)"}, {"state": "pending"}]
        for fields in rows:
            old = state_word(fields.get("state", fields.get("status", ""))) in DONE_STATES
            self.assertEqual(farsideclose.row_done(fields), old, fields)
        self.assertEqual([farsideclose.row_done(f) for f in rows], [True, True, True, False, False, False, False, True, False])


if __name__ == "__main__":
    unittest.main()

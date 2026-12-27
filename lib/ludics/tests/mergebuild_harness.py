"""The scratch repository shared by the merge build's suites, test_prreview_mergebuild.py and
test_prreview_mergedry.py: a clone of a remote whose path ends in owner/repo. It holds no tests of its
own. It is a module of its own so that the two suites fall in different shards of CI's python-unit job
(#2160).
"""

import contextlib
import io
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest

from ludics import cli
from ludics.prreview import mergebuild
from ludics.prreview.mergebuild import BuildConfig
from ludics.tests.peerplan_harness import running


def git(cwd: str, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", cwd, *args],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


API = ["hook() { :; }", "# one", "# two", "# three", "keep() { :; }", "# four", "# five", "# six"]
ML = ["(* The library. *)", "let a = 1", "", "", "", "", "", "", "let b = 2 (* two *)", ""]
REMOTE_URLS = r"^remote\..*\.url$"  # words of the call that lists a checkout's remotes


class Repo(unittest.TestCase):
    """A clone of a scratch remote whose path ends in owner/repo, and its helpers (no cases). A class makes
    the three repositories once, and each case has a copy, whose clone names the copy's remote."""

    made: str
    REMOTE = os.path.join("remotes", "owner", "repo.git")

    @classmethod
    def setUpClass(cls) -> None:
        cls.made = os.path.realpath(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="ludics-mergebuild-made.")))
        remote, work = os.path.join(cls.made, cls.REMOTE), os.path.join(cls.made, "work")
        os.makedirs(remote)
        git(remote, "init", "-q", "--bare")
        git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
        os.makedirs(work)
        git(work, "init", "-q")
        with open(os.path.join(work, "api.sh"), "w", encoding="utf-8") as f:
            f.write("\n".join(API) + "\n")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "base")
        git(work, "push", "-q", remote, "HEAD:refs/heads/main")
        git(cls.made, "clone", "-q", remote, os.path.join(cls.made, "clone"))

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-mergebuild-test."))
        shutil.copytree(self.made, self.dir, symlinks=True, dirs_exist_ok=True)
        self.remote = os.path.join(self.dir, self.REMOTE)
        self.work = os.path.join(self.dir, "work")
        self.clone = os.path.join(self.dir, "clone")
        git(self.clone, "config", "remote.origin.url", self.remote)
        for repo in (self.work, self.clone):  # an index names its files by inode: without this each reads as changed
            git(repo, "update-index", "-q", "--refresh")
        self.cwd = os.getcwd()
        os.environ["FLEET_LOCAL_BOX"] = "not-a-fleet-box"
        # The build history (buildhistory.py) goes here, never in the box's own state.
        self.state_dir = os.environ.get("SHIP_PR_STATE_DIR")
        os.environ["SHIP_PR_STATE_DIR"] = os.path.join(self.dir, "state")

    def tearDown(self) -> None:
        os.chdir(self.cwd)
        os.environ.pop("FLEET_LOCAL_BOX", None)
        if self.state_dir is None:
            os.environ.pop("SHIP_PR_STATE_DIR", None)
        else:
            os.environ["SHIP_PR_STATE_DIR"] = self.state_dir
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, lines: list[str]) -> None:
        with open(os.path.join(self.work, "api.sh"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def sides(self, pr_line: str, base_first: str) -> tuple[str, str]:
        """The PR appends ``pr_line``; the base rewrites the first line. Returns (head, tip)."""
        self.write([*API, pr_line])
        git(self.work, "commit", "-q", "-a", "-m", "pr")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/pull/7/head")
        head = git(self.work, "rev-parse", "HEAD")
        git(self.work, "checkout", "-q", "--detach", "HEAD~1")
        self.write([base_first, *API[1:]])
        git(self.work, "commit", "-q", "-a", "-m", "base")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        return head, self.tip

    def commit_ml(self) -> None:
        """Adds lib.ml (``ML``) on main, for COMMENTS ONLY's cases."""
        with open(os.path.join(self.work, "lib.ml"), "w", encoding="utf-8") as f:
            f.write("\n".join(ML))
        git(self.work, "add", "lib.ml")
        git(self.work, "commit", "-q", "-m", "lib.ml")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")

    def ml(self, path: str, first: str, last: str) -> None:
        with open(os.path.join(self.work, path), "w", encoding="utf-8") as f:
            f.write("\n".join([first, *ML[1:-2], last, ""]))

    def ml_sides(self, pr_last: str, base_first: str, *, rename: bool = False) -> str:
        """The PR rewrites lib.ml's last line, the base its first (renaming it to lib2.ml when
        ``rename``): disjoint hunks. Returns the PR's head; sets ``self.tip``."""
        self.ml("lib.ml", ML[0], pr_last)
        git(self.work, "commit", "-q", "-a", "-m", "pr")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/pull/7/head")
        head = git(self.work, "rev-parse", "HEAD")
        git(self.work, "checkout", "-q", "--detach", "HEAD~1")
        self.ml("lib.ml", base_first, ML[-2])
        if rename:
            git(self.work, "mv", "lib.ml", "lib2.ml")
        git(self.work, "commit", "-q", "-a", "-m", "base")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        return head

    def staying(self, name: str) -> tuple[str, str]:
        """A command that says its pid in a file and stays 30 s, and the file. ``assert_ended`` then asks
        for that process, where a mark it would write later costs the case the wait for it (#2276)."""
        said = os.path.join(self.dir, name)
        return f"sh -c {shlex.quote(f'echo $$ >{shlex.quote(said)}; exec sleep 30')}", said

    def assert_ended(self, said: str, message: str) -> None:
        with open(said, encoding="utf-8") as f:
            pid = int(f.read())
        until = time.monotonic() + 5  # a killed process is there until it is reaped
        while running(pid):
            self.assertLess(time.monotonic(), until, message)
            time.sleep(0.05)

    def refs(self) -> str:
        return git(self.clone, "for-each-ref", "--format=%(refname) %(objectname)")

    def assert_untouched(self, refs: str) -> None:
        """The clone as it was: its working tree, its one worktree, and every ref -- its
        remote-tracking ones included, which a fetch's configured refmap would move."""
        self.assertEqual(git(self.clone, "status", "--porcelain"), "")
        self.assertEqual(git(self.clone, "worktree", "list", "--porcelain").count("worktree "), 1)
        self.assertEqual(self.refs(), refs)

    def build(self, gated: str, command: str = "sh ./api.sh", override: str = "") -> tuple[int, str]:
        rc, out, _ = self.build_over(gated, command, override)
        return rc, out

    def build_over(self, gated: str, command: str, override: str) -> tuple[int, str, str | None]:
        """``build``, with what an override went over (THE BASE ALONE) as its third member."""
        refs = self.refs()
        os.chdir(self.clone)
        out = io.StringIO()
        rc = 0
        shared: str | None = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                verdict = mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                    "owner/repo", "7", gated, "main", self.tip, BuildConfig(command, ("*.sh",), 60), "test",
                    override=override,
                )
                shared = verdict.shared_failure if verdict is not None else None
            except cli.Exit as exc:
                rc = exc.rc
                out.write(exc.message + "\n")
        self.assert_untouched(refs)
        return rc, out.getvalue(), shared

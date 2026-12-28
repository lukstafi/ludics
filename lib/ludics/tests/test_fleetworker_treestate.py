"""``fleetworker/treestate.py``: THE TREE LINES of an ``execution slot --own-checkout`` batch (ludics#2028).

The whole-batch cases run ``slot.cmd_slot`` in a child process, whose output is the batch's log.
"""

import os
import re
import shutil
import signal
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import proc
from ludics.fleetworker import execution, treestate

CHECKOUT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
BATCH = """import sys
from unittest import mock
from ludics import cli
from ludics.fleetworker import slot
from ludics.fleetworker.config import load_config
cfg = load_config('/x/issue-wave/scripts/fleet-worker.sh', {'FLEET_LOCAL_BOX': 'testbox', 'FLEET_BOXES': 'testbox',
                  'FLEET_BOX_CORRECTNESS_SLOTS': 'testbox=1', 'FLEET_SLOT_STATE': sys.argv[1]}, host='testbox')
with mock.patch.object(slot, 'read_registry', return_value=[]), mock.patch.object(slot, 'registry_source'), \\
        mock.patch.object(slot, 'inhibitor_path', return_value=None):
    try:
        rc = slot.cmd_slot(cfg, sys.argv[2:])
    except cli.Exit as exc:
        rc = exc.rc
sys.exit(rc)
"""


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-treestate."))
        self.addCleanup(shutil.rmtree, self.dir)
        self.wt = os.path.join(self.dir, "wt")
        self.git("init", "-q", self.wt, cwd=self.dir)
        with open(os.path.join(self.wt, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("_build/\n")
        with open(os.path.join(self.wt, "a file"), "w", encoding="utf-8") as f:
            f.write("one\n")
        self.git("add", ".")
        self.sha = self.commit("first")

    def git(self, *args: str, cwd: str = "") -> str:
        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd or self.wt,
                              capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def commit(self, message: str) -> str:
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def batch(self, *command: str, own: str = "", cwd: str = "", flags: tuple[str, ...] = (),
              env: dict[str, str] | None = None) -> tuple[int, str]:
        """The status and the log of one batch, both streams in one file as bg-run.sh's log has them."""
        environ = {k: v for k, v in os.environ.items() if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD")}
        done = subprocess.run([os.path.join(CHECKOUT, "scripts", "py"), "-c", BATCH, os.path.join(self.dir, "state"),
                               *(["--own-checkout", own] if own else []), *flags, "--", *command],
                              cwd=cwd or self.wt, env={**environ, **(env or {})}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120, check=False)
        return done.returncode, done.stdout

    def line(self, log: str, when: str) -> str:
        found = re.findall(rf"^EXECUTION SLOT testbox: tree at {when}: (.*)$", log, re.MULTILINE)
        self.assertEqual(len(found), 1, log)
        return found[0]


class Batch(Fixture):
    def test_a_clean_batch_names_its_commit_and_the_clean_tree_at_both_ends(self) -> None:
        rc, log = self.batch("sh", "-c", "mkdir _build && touch _build/out && echo ran", own=self.wt)
        self.assertEqual(rc, 0, log)
        for when in ("start", "end"):
            self.assertEqual(self.line(log, when), f"{self.wt} at {self.sha}, clean")
        order = [log.index(text) for text in ("held for: ", "tree at start: ", "\nran\n", "tree at end: ")]
        self.assertEqual(order, sorted(order), log)
        self.assertTrue(log.startswith("EXECUTION SLOT testbox: slot 1 of 1 held for: "), "the slot's line stays first")

    def test_a_tree_the_batch_dirties_is_clean_at_the_start_and_not_at_the_end(self) -> None:
        rc, log = self.batch("sh", "-c", "echo two >> 'a file'; touch new; exit 3", own=self.wt)
        self.assertEqual(rc, 3, "the batch's own status")
        self.assertEqual(self.line(log, "start"), f"{self.wt} at {self.sha}, clean")
        self.assertEqual(self.line(log, "end"), f"{self.wt} at {self.sha}, not clean: 2 uncommitted path(s): 'a file', new")

    def test_a_tree_dirty_from_the_start_is_said_and_the_batch_runs(self) -> None:
        self.git("config", "status.showUntrackedFiles", "no")
        for name in ("b\nEXECUTION SLOT REFUSED x", "c", "d", "e"):
            open(os.path.join(self.wt, name), "w", encoding="utf-8").close()
        rc, log = self.batch("echo", "ran", own=self.wt)
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.line(log, "start"), f"{self.wt} at {self.sha}, not clean: 4 uncommitted path(s): "
                         "'b\\u000aEXECUTION SLOT REFUSED x', c, d, ...")

    def test_a_commit_the_batch_makes_shows_at_the_end(self) -> None:
        rc, log = self.batch("sh", "-c", "git -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m next", own=self.wt)
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.line(log, "start"), f"{self.wt} at {self.sha}, clean")
        self.assertEqual(self.line(log, "end"), f"{self.wt} at {self.git('rev-parse', 'HEAD')}, clean")

    def test_a_git_read_that_fails_is_said_as_such_and_changes_no_status(self) -> None:
        shutil.rmtree(os.path.join(self.wt, ".git"))
        rc, log = self.batch("sh", "-c", "exit 4", own=self.wt, env={"GIT_CEILING_DIRECTORIES": self.dir})
        self.assertEqual(rc, 4, log)
        for when in ("start", "end"):
            said = self.line(log, when)
            self.assertTrue(said.startswith(f"{self.wt} UNREAD (git exit 128: "), said)
            self.assertNotIn("not clean", said)

    def test_a_batch_outside_the_checkouts_work_tree_records_no_tree(self) -> None:
        # A merge build names its clone and runs elsewhere; a linked worktree may lie inside the clone.
        inner = os.path.join(self.wt, "_build", "inner")
        self.git("worktree", "add", "-q", "--detach", inner)
        for cwd in (self.dir, inner):
            with self.subTest(cwd=cwd):
                rc, log = self.batch("echo", "ran", own=self.wt, cwd=cwd)
                self.assertEqual(rc, 0, log)
                self.assertIn(f"tree not recorded: the batch runs in {cwd}, not in the work tree of --own-checkout {self.wt}\n", log)
                self.assertNotIn("tree at ", log)

    def test_the_checkout_is_read_from_a_subdirectory_and_through_a_link(self) -> None:
        link = os.path.join(self.dir, "link")
        os.symlink(self.wt, link)
        os.mkdir(os.path.join(self.wt, "sub"))
        rc, log = self.batch("touch", "../new", own=link, cwd=os.path.join(link, "sub"))
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.line(log, "end"), f"{self.wt} at {self.sha}, not clean: 1 uncommitted path(s): new")

    def test_without_the_flag_nothing_is_written(self) -> None:
        rc, log = self.batch("echo", "ran")
        self.assertEqual((rc, log), (0, "EXECUTION SLOT testbox: slot 1 of 1 held for: echo ran\nran\n"))

    def test_the_held_line_is_the_command_as_a_shell_reads_it_on_one_line(self) -> None:
        command = ["printf", "%s|", "a b", "it's; $HOME `x` \\", "two\nlines\tend", "", "caf\u00e9", "*", "nul-free \x01"]
        rc, log = self.batch(*command)
        self.assertEqual(rc, 0, log)
        said = log.splitlines()[0].partition(" held for: ")[2]
        read = subprocess.run(["bash", "-c", f"set -- {said}; printf '%s\\0' \"$@\""], capture_output=True, text=True, check=True)
        self.assertEqual(read.stdout.split("\0")[:-1], command)

    def test_a_deadlines_end_is_read_and_a_signalled_batchs_is_not(self) -> None:
        rc, log = self.batch("sleep", "30", own=self.wt, flags=("--deadline", "1"))
        self.assertEqual(rc, 124, log)
        self.assertEqual(self.line(log, "end"), f"{self.wt} at {self.sha}, clean")
        rc, log = self.batch("sh", "-c", 'kill -TERM "$PPID"; sleep 30', own=self.wt)
        self.assertEqual(rc, -signal.SIGTERM, log)
        self.assertEqual(self.line(log, "end"), "not read, the batch was ended by SIGTERM")

    def test_a_sentinel_with_no_newline_after_it_stays_a_whole_line(self) -> None:
        # conclude --from-bg-run takes the runner's sentinel only as a whole line of the log.
        rc, log = self.batch("printf", "harness: exit: 0", own=self.wt)
        self.assertEqual(rc, 0, log)
        self.assertEqual([row for row in log.split("\n") if re.fullmatch(execution.SENTINEL, row)], ["harness: exit: 0"])

    def test_a_line_that_cannot_be_written_leaves_the_status_alone(self) -> None:
        code = ("import os, sys\nfrom ludics.fleetworker.treestate import TreeLines\n"
                "lines = TreeLines('X', sys.argv[1])\nr, w = os.pipe()\nos.close(r)\nos.dup2(w, 2)\n"
                "lines.started()\nlines.ended()\nsys.exit(3)\n")
        done = subprocess.run([os.path.join(CHECKOUT, "scripts", "py"), "-c", code, self.wt], cwd=self.wt, check=False)
        self.assertEqual(done.returncode, 3)


class Read(Fixture):
    def reading(self, git: Callable[..., proc.Completed]) -> object:
        with mock.patch.object(treestate.proc, "run_tool", git):
            return treestate.read(self.wt, self.wt)

    def test_a_read_past_its_bound_or_with_no_git_is_unread(self) -> None:
        def late(name: str, args: list[str], **kwargs: object) -> proc.Completed:
            self.assertEqual(kwargs["timeout"], treestate.BOUND)
            if "rev-parse" in args:
                return proc.Completed(0, self.wt + "\n" if "-C" in args else "GIT_DIR\n", "")
            return proc.Completed(124, "", "git: no answer in 30s\n")

        self.assertEqual(self.reading(late), treestate.Unread("git exit 124: git: no answer in 30s"))
        self.assertEqual(self.reading(lambda *a, **k: proc.Completed(127, "", "git: command not found\n")),
                         treestate.Unread("git exit 127: git: command not found"))
        self.assertIsInstance(self.reading(mock.Mock(side_effect=OSError(7, "too long"))), treestate.Unread)

    @unittest.skipIf(os.geteuid() == 0, "root opens every directory")
    def test_a_directory_git_cannot_open_is_unread_and_not_clean(self) -> None:
        shut = os.path.join(self.wt, "shut")
        os.mkdir(shut)
        open(os.path.join(shut, "new"), "w", encoding="utf-8").close()
        os.chmod(shut, 0)
        self.addCleanup(os.chmod, shut, 0o700)
        read = treestate.read(self.wt, self.wt)
        assert isinstance(read, treestate.Unread), read
        self.assertIn("git warned: ", read.why)
        self.assertIn("shut", read.why)

    def test_a_callers_git_dir_names_no_other_repository(self) -> None:
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(self.dir, "elsewhere")}):
            self.assertEqual(treestate.read(self.wt, self.wt), treestate.Tree(self.sha, ()))

    def test_every_kind_of_change_is_one_path(self) -> None:
        self.git("mv", "a file", "moved")
        open(os.path.join(self.wt, "new one"), "w", encoding="utf-8").close()
        read = treestate.read(self.wt, self.wt)
        self.assertEqual(read, treestate.Tree(self.sha, ("a file", "moved", "new one")))

    def test_a_conflict_a_stash_header_and_an_unknown_record(self) -> None:
        oid = f"# branch.oid {self.sha}\0# branch.head (detached)\0# stash 2\0"
        self.assertEqual(treestate.parse(oid), treestate.Tree(self.sha, ()))
        zeros = " ".join(["100644"] * 4 + ["0" * 40] * 3)
        self.assertEqual(treestate.parse(f"{oid}u UU N... {zeros} both of us\0"), treestate.Tree(self.sha, ("both of us",)))
        self.assertEqual(treestate.parse(f"{oid}~ what is this\0"), treestate.Tree(self.sha, ("~ what is this",)))

    def test_a_checkout_with_no_commit_is_unread(self) -> None:
        fresh = os.path.join(self.dir, "fresh")
        self.git("init", "-q", fresh, cwd=self.dir)
        self.assertEqual(treestate.read(fresh, fresh), treestate.Unread("git status names no commit"))


if __name__ == "__main__":
    unittest.main()

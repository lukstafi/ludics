"""Unit tests for ``ludics.trackedfiles`` (ludics#1626): the command line and the file selection
that check-bidi-controls.sh, check-mac-addresses.sh, check-mkdir-claims.sh and check-ps-pipes.sh share.
``Guards`` runs all four over the same arguments; what each finds in a file is its own module's tests."""

import io
import os
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from contextlib import AbstractContextManager, redirect_stderr, redirect_stdout
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import checkmac as mac, cli
from ludics.checkbidi import __main__ as bidi
from ludics.checkmkdir import __main__ as mkdir
from ludics.checkpspipe import __main__ as pspipe
from ludics.trackedfiles import Files, Help, Sweep, explicit, git_env, parse, resolve_git_root, tracked_regular

USAGE = "Usage: guard.sh"


def git(cwd: str, *args: str) -> None:
    subprocess.run(["git", "-C", cwd, *args], check=True, env=git_env(),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def write(root: str, rel: str, text: str = "x\n") -> str:
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="trackedfiles-")
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.root = os.path.join(self.tmp, "repo")
        os.mkdir(self.root)
        # Every git here answers from the fixture alone: no enclosing checkout (TMPDIR may be inside
        # one), no configuration of the box's (a CI runner's trusts every directory), git's own English.
        env = mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": os.path.dirname(self.tmp), "LC_ALL": "C",
                                           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        env.start()
        self.addCleanup(env.stop)

    def refused(self, message: str) -> AbstractContextManager[object]:
        return self.assertRaisesRegex(cli.Exit, message)

    def swept(self) -> list[str]:
        targets = tracked_regular(self.root)
        self.assertEqual([full for full, _ in targets],
                         [os.path.join(self.root, *rel.split("/")) for _, rel in targets])
        return [rel for _, rel in targets]


class Parse(unittest.TestCase):
    def test_modes(self) -> None:
        for argv, want in (
            ([], Sweep("")), (["--"], Sweep("")), (["--root", "d"], Sweep("d")), (["--root", "d", "--"], Sweep("d")),
            (["--root", "--"], Sweep("--")),  # --root takes the next word whatever it is
            (["-h"], Help()), (["--help"], Help()),
            (["a", "b"], Files(("a", "b"))), (["a", "--", "-b"], Files(("a", "-b"))),
            (["--", "--root", "-h", "--"], Files(("--root", "-h", "--"))),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(parse(argv, USAGE), want)

    def test_refusals(self) -> None:
        for argv, want in (
            (["--bogus"], "unknown option: --bogus"), (["-x y"], "unknown option: '-x y'"),
            (["a", "-"], "unknown option: -"), (["--root=d"], "unknown option: --root=d"),
            (["--root"], "--root needs a directory"), (["--root", ""], "--root needs a directory"),
            (["--root", "a", "--root", "b"], "--root may be given only once"),
            (["--root", "d", "a"], "--root cannot be combined with explicit file paths"),
            (["a", "--root", "d"], "--root cannot be combined with explicit file paths"),
            (["--root", "d", "--", "a"], "--root cannot be combined with explicit file paths"),
            (["--help", "a"], USAGE), (["a", "-h"], USAGE),
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(cli.Exit) as caught:
                    parse(argv, USAGE)
                self.assertEqual((caught.exception.rc, caught.exception.message, caught.exception.raw),
                                 (2, want, want == USAGE))


class Sweeps(Scratch):
    def test_only_the_root_of_a_work_tree(self) -> None:
        with self.refused("no such directory"):
            resolve_git_root(os.path.join(self.root, "absent"))
        with self.refused("not the root of a git work tree"):
            resolve_git_root(self.root)
        git(self.root, "init", "-q")
        os.mkdir(os.path.join(self.root, "sub"))
        with self.refused("not the root of a git work tree"):
            resolve_git_root(os.path.join(self.root, "sub"))
        link = os.path.join(self.tmp, "link")
        os.symlink(self.root, link)
        self.assertEqual(resolve_git_root(link), self.root)

    def test_a_root_whose_name_ends_in_a_line_ending(self) -> None:
        for name in ("lf\n", "cr\r", "crlf\r\n", "in\nside"):
            root = os.path.join(self.tmp, name)
            os.mkdir(root)
            git(root, "init", "-q")
            write(root, "f")
            git(root, "add", "f")
            with self.subTest(name=name):
                self.assertEqual(resolve_git_root(root), root)
                self.assertEqual(tracked_regular(root), [(os.path.join(root, "f"), "f")])

    def test_regular_tracked_files_reached_through_no_symlink(self) -> None:
        git(self.root, "init", "-q")
        with self.refused("no tracked files under"):
            tracked_regular(self.root)
        for rel in ("keep", "d/e/deep", "gone", "to_link", "dir_link/a", "dir_file/b", "dir_loop/c", "to_fifo"):
            write(self.root, rel)
        write(self.root, "untracked")
        os.symlink("untracked", os.path.join(self.root, "link"))
        git(self.root, "add", "--", "keep", "d", "gone", "to_link", "dir_link", "dir_file", "dir_loop", "to_fifo", "link")
        everything = ["d/e/deep", "dir_file/b", "dir_link/a", "dir_loop/c", "gone", "keep", "to_fifo", "to_link"]
        self.assertEqual(self.swept(), everything)

        # Each tracked path the work tree then replaces is left out, the replacement never read.
        for rel in ("gone", "to_link", "to_fifo", "dir_link/a", "dir_file/b", "dir_loop/c"):
            os.unlink(os.path.join(self.root, *rel.split("/")))
        for rel in ("dir_link", "dir_file", "dir_loop"):
            os.rmdir(os.path.join(self.root, rel))
        os.symlink("keep", os.path.join(self.root, "to_link"))
        os.mkfifo(os.path.join(self.root, "to_fifo"))
        write(self.tmp, "outside/a")
        os.symlink(os.path.join(self.tmp, "outside"), os.path.join(self.root, "dir_link"))
        write(self.root, "dir_file")
        os.symlink("dir_loop", os.path.join(self.root, "dir_loop"))
        self.assertEqual(self.swept(), ["d/e/deep", "keep"])

        os.unlink(os.path.join(self.root, "keep"))
        os.unlink(os.path.join(self.root, "d", "e", "deep"))
        with self.refused("no regular tracked files under"):
            tracked_regular(self.root)

    def test_a_directory_replaced_by_a_windows_junction_is_left_out(self) -> None:
        git(self.root, "init", "-q")
        for rel in ("d/a", "keep"):
            write(self.root, rel)
        git(self.root, "add", "d", "keep")

        def isjunction(path: str) -> bool:
            return path == os.path.join(self.root, "d")

        # lstat reads a junction as a plain directory, so the stub stands in for all that tells it apart.
        with mock.patch.object(os.path, "isjunction", isjunction):
            self.assertEqual(self.swept(), ["keep"])

    def test_an_unmerged_path_is_judged_once(self) -> None:
        git(self.root, "init", "-q")
        write(self.root, "f")
        git(self.root, "add", "f")
        blob = subprocess.run(["git", "-C", self.root, "rev-parse", ":f"], check=True, env=git_env(),
                              capture_output=True, text=True).stdout.strip()
        stages = "".join(f"100644 {blob} {stage}\tf\n" for stage in (1, 2, 3))
        subprocess.run(["git", "-C", self.root, "update-index", "--index-info"], check=True, env=git_env(),
                       input=f"0 {'0' * len(blob)}\tf\n{stages}", text=True)
        listed = subprocess.run(["git", "-C", self.root, "ls-files"], check=True, env=git_env(),
                                capture_output=True, text=True).stdout
        self.assertEqual(listed, "f\nf\nf\n")
        self.assertEqual(self.swept(), ["f"])

    def test_the_callers_git_variables_name_no_other_repository(self) -> None:
        other = os.path.join(self.tmp, "other")
        os.mkdir(other)
        for root, rel in ((self.root, "mine"), (other, "theirs")):
            git(root, "init", "-q")
            write(root, rel)
            git(root, "add", rel)
        caller = {"GIT_DIR": os.path.join(other, ".git"), "GIT_WORK_TREE": other,
                  "GIT_INDEX_FILE": os.path.join(other, ".git", "index")}
        # What `git -c core.worktree=...` hands its children, and the launcher's form of the same.
        parameters = {"GIT_CONFIG_PARAMETERS": "'core.worktree'='../../other'"}  # relative to .git
        counted = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.worktree", "GIT_CONFIG_VALUE_0": other}
        for env in ({"GIT_DIR": caller["GIT_DIR"]}, {"GIT_INDEX_FILE": caller["GIT_INDEX_FILE"]}, caller,
                    parameters, counted):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                self.assertEqual(resolve_git_root(self.root), self.root)
                self.assertEqual(self.swept(), ["mine"])

    def test_the_callers_safe_directory_still_counts(self) -> None:
        git(self.root, "init", "-q")
        write(self.root, "f")
        git(self.root, "add", "f")
        # git's own test knob: every repository then reads as another user's.
        with mock.patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}):
            with self.refused("not the root of a git work tree: .*dubious ownership"):
                resolve_git_root(self.root)
            with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory",
                                              "GIT_CONFIG_VALUE_0": self.root}):
                self.assertEqual(resolve_git_root(self.root), self.root)
                self.assertEqual(self.swept(), ["f"])


class Named(Scratch):
    def test_as_given_and_shown_relative_to_the_checkout(self) -> None:
        inside, outside = write(self.root, "pkg/mod"), write(self.tmp, "repo-2/mod")
        link = os.path.join(self.tmp, "link")
        os.symlink(inside, link)
        self.assertEqual(explicit((inside, outside, link), self.root),
                         [(inside, "pkg/mod"), (outside, outside), (link, "pkg/mod")])

    def test_refusals(self) -> None:
        dangling = os.path.join(self.tmp, "dangling")
        os.symlink("absent", dangling)
        fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(fifo)
        for path, message in ((os.path.join(self.tmp, "absent"), "no such file"), (dangling, "no such file"),
                              (self.root, "not a regular file"), (fifo, "not a regular file")):
            with self.subTest(path=path), self.refused(message):
                explicit((path,), self.root)

    def test_a_diagnostic_spells_out_what_would_reorder_or_break_its_line(self) -> None:
        hostile, shown = chr(0x202E) + "a\nb c", r"'\\u202ea\\u000ab c'"
        with self.refused(f"no such file: {shown}$"):
            explicit((hostile,), self.root)
        with self.refused(f"no such directory: {shown}$"):
            resolve_git_root(hostile)
        with self.refused(r"unknown option: '-\\u202ea\\u000ab c'$"):
            parse(["-" + hostile], USAGE)
        root = os.path.join(self.tmp, hostile)
        os.mkdir(root)
        shown = r"\\u202ea\\u000ab c'"
        with self.refused(f"not the root of a git work tree: .*{shown} "):
            resolve_git_root(root)
        with self.refused(f"git ls-files failed under .*{shown}: "):
            tracked_regular(root)
        git(root, "init", "-q")
        with self.refused(f"no tracked files under .*{shown}$"):
            tracked_regular(root)
        os.symlink("absent", os.path.join(root, "link"))
        git(root, "add", "link")
        with self.refused(f"no regular tracked files under .*{shown}$"):
            tracked_regular(root)
        os.mkdir(os.path.join(root, "sub"))
        with self.refused(f"not the root of a git work tree: .*{shown[:-1]}/sub'$"):
            resolve_git_root(os.path.join(root, "sub"))


class Guards(Scratch):
    GUARDS = ((bidi.PROG, bidi.USAGE, bidi.HERE_ENV, bidi.run), (mkdir.PROG, mkdir.USAGE, mkdir.HERE_ENV, mkdir.run),
              (pspipe.PROG, pspipe.USAGE, pspipe.HERE_ENV, pspipe.run), (mac.PROG, mac.USAGE, mac.HERE_ENV, mac.run))

    def test_every_guard_takes_one_command_line_and_one_file_selection(self) -> None:
        git(self.root, "init", "-q")
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        git(empty, "init", "-q")
        # The one file of every sweep is clean, and what each guard refuses is in the files beside it, so
        # a named file read as a sweep, or a sweep that reaches past the rule, changes the verdict.
        refused = f"# {chr(0x202E)}\nmkdir d\nps -A | head -1\n{':'.join(['02'] * 6)}\n"
        write(self.root, "-ok.sh", "true\n")
        write(self.root, "-bad.sh", refused)
        write(self.root, "untracked.sh", refused)
        os.symlink("untracked.sh", os.path.join(self.root, "link.sh"))
        git(self.root, "add", "--", "-ok.sh", "link.sh")
        one = "clean (1 "
        for argv, rc, want in (
            ([], 0, one), (["--root", self.root], 0, one), (["--", "-ok.sh"], 0, one),
            (["--", "-bad.sh"], 1, "-bad.sh:"), (["link.sh"], 1, "untracked.sh:"),
            (["-ok.sh"], 2, "unknown option: -ok.sh"), (["--root"], 2, "--root needs a directory"),
            (["--root", self.root, "link.sh"], 2, "--root cannot be combined"),
            (["--root", self.tmp], 2, "not the root of a git work tree"),
            (["--root", empty], 2, "no tracked files under "),
            (["absent\n.sh"], 2, r"no such file: 'absent\u000a.sh'"), (["."], 2, "not a regular file: ."),
        ):
            for prog, _usage, here_env, run in self.GUARDS:
                with self.subTest(argv=argv, guard=prog):
                    got, out, err = self.run_guard(prog, here_env, run, argv)
                    self.assertEqual(got, rc, out + err)
                    self.assertIn(f"{prog}: {want}", err if rc == 2 else out)

    def test_each_guard_keeps_its_own_usage(self) -> None:
        for prog, usage, here_env, run in self.GUARDS:
            with self.subTest(guard=prog):
                self.assertTrue(usage.startswith(f"Usage: {prog} "))
                self.assertEqual(self.run_guard(prog, here_env, run, ["--help"]), (0, usage + "\n", ""))
                self.assertEqual(self.run_guard(prog, here_env, run, ["-h", "x"]), (2, "", usage + "\n"))

    def run_guard(self, prog: str, here_env: str, run: Callable[[list[str]], int],
                  argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch.dict(os.environ, {here_env: os.path.join(self.root, "scripts")}), \
                    redirect_stdout(out), redirect_stderr(err):
                os.environ.pop("GITHUB_ACTIONS", None)
                return cli.main_guard(prog, run, argv), out.getvalue(), err.getvalue()
        finally:
            os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()

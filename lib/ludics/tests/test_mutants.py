"""ludics.mutants: the TOML spec, a mutant in a run's tree, and the batch's report (ludics#1622).

The helper around it, and the form of one sed expression a line, are scripts/test-run-against-base.sh's.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import AbstractContextManager
from pathlib import Path

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import mutants
from ludics.mutants import Edit, Mutant, Refused

RED = "^(FAIL|ERROR)[: ]"


def spec(source: str, top: str = "/") -> list[Mutant]:
    return mutants.read_spec(source.encode(), top)


class Case(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(os.path.realpath(temp.name))

    def refused(self, what: str) -> AbstractContextManager[object]:
        return self.assertRaisesRegex(Refused, what)


class Spec(Case):
    def test_the_docstring_s_example_is_read_as_it_says(self) -> None:
        doc = mutants.__doc__ or ""
        example = doc.split("escaped::\n", 1)[1].split("\nFiles and paths are", 1)[0]
        example = "\n".join(line[4:] for line in example.split("\n")).replace("f7f9440c", "HEAD")
        repo = Repo.make(self.dir / "repo")
        one, two, old = spec(example, str(repo))
        self.assertEqual(one.red, ["test_a_hold_holds_the_line_off"])
        self.assertEqual(one.edits[0].old, "            if hold is not None:\n                return")
        self.assertEqual(one.edits[0].new, "            pass")
        self.assertEqual([edit.file for edit in two.edits], ["a.py", "a.py", "b.py"])
        self.assertEqual(two.red, ["test_one", "test_two"])
        self.assertEqual(old.paths, ["lib/ludics/fleetworker", "lib/ludics/proc.py"])
        self.assertRegex(old.rev, "^[0-9a-f]{40}$")
        self.assertEqual([one.args, two.args, old.args], [None, None, ["-k", "test_the_finding"]])
        mutants.write_plan([one, two, old], self.dir)
        self.assertEqual(mutants.read_plan(self.dir), [one, two, old])

    def test_every_bad_mutant_is_named_at_once(self) -> None:
        good = 'name = "a"\nred = "t"\nfile = "f"\nold = "x"\nnew = "y"\n'
        for bad, what in {
            good.replace('red = "t"\n', ""): "red must be a non-blank string",
            good.replace('"t"', "[]"): "red is an empty list",
            good.replace('"t"', '["t", " "]'): "red must be a non-blank string",
            good.replace('"t"', '"""t\nu"""'): "red must be one line",
            good.replace('"a"', '"a\\n"'): "name must be one line",
            good.replace('"x"', '""'): "old must be a non-blank string",
            good.replace('"x"', '"y"'): "old and new are the same",
            good + 'test = "t"\n': "unknown or misplaced key test",
            good + 'from = "HEAD"\n': "misplaced key file, new, old",
            good + "edits = []\n": "misplaced key file, new, old",
            'name = "a"\nred = "t"\nedits = []\n': "edits must be a list",
            'name = "a"\nred = "t"\nedits = ["x"]\n': "edits must be a list",
            'name = "a"\nred = "t"\nfrom = "HEAD"\npaths = ["f", ":(glob,exclude)f"]\n': "starts with a colon",
            'name = "a"\nred = "t"\nfrom = "no-such"\npaths = ["f"]\n': "no such commit: no-such",
            'name = "a"\nred = "t"\nfrom = "HEAD\\u0000"\npaths = ["f"]\n': "from holds a NUL",
            'name = "a"\nred = "t"\nfrom = "HEAD"\npaths = ["f\\u0000"]\n': "paths holds a NUL",
            good + 'args = "one two"\n': "args must be a list of strings",
            good + "args = [1]\n": "a word of args must be a string",
            good + 'args = ["a\\nb"]\n': "a word of args must be one line",
            good + 'args = ["a\\u0000"]\n': "a word of args holds a NUL",
        }.items():
            with self.subTest(what), self.assertRaises(Refused) as caught:
                spec(f"[[mutant]]\n{bad}[[mutant]]\n{good.replace('"a"', '"b"')}[[mutant]]\nname = 3\n")
            first, *rest = str(caught.exception).split("\n")
            self.assertRegex(first, r"^\[1\] .*" + what)
            self.assertEqual(rest, ["[3]: name must be a non-blank string"])
        with self.assertRaises(Refused) as caught:
            spec(f'red = "t"\n[[mutant]]\n{good}[[mutant]]\nname = 3\n')
        self.assertRegex(str(caught.exception), r"^unknown or misplaced key red .*\n\[2\]: name must be")
        with self.refused(r"^\[2\] 'a': its name is an earlier mutant's$"):
            spec(f"[[mutant]]\n{good}[[mutant]]\n{good}")
        with self.assertRaises(Refused) as caught:  # the first, bad for another reason, has the name too
            spec(f"[[mutant]]\n{good.replace('"t"', '""')}[[mutant]]\n{good}")
        self.assertRegex(str(caught.exception), r"^\[1\] 'a': red .*\n\[2\] 'a': its name is an earlier mutant's$")

    def test_each_shape_takes_args_whatever_the_words(self) -> None:
        repo = Repo.make(self.dir / "repo")
        for shape in (
            'file = "f"\nold = "x"\nnew = "y"',
            'edits = [{ file = "f", old = "x", new = "y" }]',
            'from = "HEAD"\npaths = ["f"]',
        ):
            source = f'[[mutant]]\nname = "a"\nred = "t"\n{shape}\nargs = '
            with self.subTest(shape):
                self.assertEqual(spec(source + '["", "a b", "--base"]', str(repo))[0].args, ["", "a b", "--base"])
                self.assertEqual(spec(source + "[]", str(repo))[0].args, [])
                self.assertEqual(spec(source + '["--base", "--"]', str(repo))[0].args, ["--base", "--"])

    def test_the_plan_gives_each_mutant_its_list_and_the_first_one_that_has_it(self) -> None:
        table = '[[mutant]]\nname = "{}"\nred = "t"\nfile = "f"\nold = "x"\nnew = "y"\n{}\n'
        file = self.dir / "m.toml"
        none: dict[str, bytes] = {}
        some = {"args.1": b"b\0", "args.2": b"a b\0\0", "args.4": b""}
        for own, ids, files in (
            (["", ""], "1\n1\n", none),
            (['args = ["b"]', "", 'args = ["a b", ""]', "args = []", 'args = ["b"]'], "1\n2\n2\n4\n1\n", some),
        ):
            file.write_text("".join(table.format(k, args) for k, args in enumerate(own)))
            for verb in ("spec", str(file), "/", "a b", ""), ("lists",):
                ran = subprocess.run(
                    [sys.executable, "-I", "-X", "utf8", mutants.__file__, verb[0], str(self.dir), *verb[1:]],
                    capture_output=True,
                    text=True,
                    check=True,
                )
            self.assertEqual(ran.stdout, ids)
            self.assertEqual({path.name: path.read_bytes() for path in self.dir.glob("args.*")}, files)

    def test_a_file_that_is_no_spec(self) -> None:
        for source, what in (("a file s/x/y/", "not TOML"), ("", r"no \[\[mutant\]\]"), ("x = 1", "key x")):
            with self.subTest(source), self.refused(what):
                spec(source)


class Repo(Case):
    """A run's tree: here a repository whose second commit changed two files."""

    @staticmethod
    def git(repo: Path, *args: str) -> str:
        name = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        ran = subprocess.run(["git", "-C", str(repo), *name, *args], capture_output=True, text=True, check=True)
        return ran.stdout.strip()

    @staticmethod
    def make(repo: Path) -> Path:
        (repo / "lib/tests").mkdir(parents=True)
        Repo.git(repo, "init", "-q")
        for text in ("old", "new"):
            (repo / "lib/code").write_text(f"{text} code\nkept\n")
            (repo / "lib/tests/case").write_text(f"{text} case\n")
            if text == "new":
                (repo / "lib/added").write_text("added\n")
            Repo.git(repo, "add", "-A")
            Repo.git(repo, "commit", "-qm", text)
        return repo

    def setUp(self) -> None:
        super().setUp()
        self.repo = Repo.make(self.dir / "repo")
        self.code = self.repo / "lib/code"


class Tree(Repo):
    """A mutant in a run's tree."""

    def test_edits_apply_and_keep_the_mode(self) -> None:
        self.code.chmod(0o755)
        edits = [Edit("lib/code", "code\nk", "k"), Edit("lib/added", "added\n", "")]
        mutants.apply(Mutant("m", ["t"], edits), str(self.repo))
        self.assertEqual(self.code.read_text(), "new kept\n")
        self.assertEqual((self.repo / "lib/added").read_text(), "")
        self.assertEqual(self.code.stat().st_mode & 0o777, 0o755)

    def test_edits_of_one_file_are_made_together(self) -> None:
        # Each `old` is the file's as it was: "new" is not looked for in what the first edit wrote.
        edits = [Edit("lib/code", "kept", "new new"), Edit("lib/code", "new", "kept, longer")]
        for order in (edits, edits[::-1]):
            self.code.write_text("new code\nkept\n")
            mutants.apply(Mutant("m", ["t"], order), str(self.repo))
            self.assertEqual(self.code.read_text(), "kept, longer code\nnew new\n")

    def test_edits_of_one_file_by_two_names(self) -> None:
        os.link(self.code, self.repo / "lib/hard")
        second = ["lib/code", "lib/hard"]
        if (self.repo / "lib/Code").exists():  # a case-insensitive volume
            second.append("lib/Code")
        for name in second:
            with self.subTest(name):
                self.code.write_text("new code\nkept\n")
                edits = [Edit("lib/code", "new", "old"), Edit(name, "kept", "gone")]
                mutants.apply(Mutant("m", ["t"], edits), str(self.repo))
                self.assertEqual(self.code.read_text(), "old code\ngone\n")

    def test_edits_that_undo_each_other_are_refused_before_any_run(self) -> None:
        edits = [Edit("lib/code", "new", "new code"), Edit("lib/code", " code", "")]
        with self.refused(r"^\[1\] m: it leaves the run's tree as it was"):
            mutants.check_all([Mutant("m", ["t"], edits)], str(self.repo))
        mutants.check_all([Mutant("m", ["t"], [*edits, Edit("lib/added", "added", "x")])], str(self.repo))

    def test_edits_that_share_text_are_refused(self) -> None:
        for second in ("new code", "code\nk", "w", "new"):
            with self.subTest(second), self.refused("^old text overlaps another edit's in lib/code: '"):
                edits = [Edit("lib/code", "new", "old"), Edit("lib/code", second, "x")]
                if second == "code\nk":
                    edits[0] = Edit("lib/code", "new c", "old c")
                mutants.apply(Mutant("m", ["t"], edits), str(self.repo))
        self.assertEqual(self.code.read_text(), "new code\nkept\n")
        mutants.apply(Mutant("m", ["t"], [Edit("lib/code", "new", "1"), Edit("lib/code", " code", "2")]), str(self.repo))
        self.assertEqual(self.code.read_text(), "12\nkept\n")

    def test_an_anchor_stands_exactly_once_and_every_bad_mutant_is_named(self) -> None:
        self.code.write_text("new code\naaa\n")
        bad = [Mutant("twice, overlapping", ["t"], [Edit("lib/code", "aa", "x")])]
        bad.append(Mutant("good", ["t"], [Edit("lib/added", "added", "x")]))
        bad.append(Mutant("gone", ["t"], [Edit("lib/code", "\n  old\nx", "x"), Edit("lib/added", "no", "x")]))
        with self.assertRaises(Refused) as caught:
            mutants.check_all(bad, str(self.repo))
        self.assertEqual(
            str(caught.exception),
            "[1] twice, overlapping: old text found 2 times in lib/code, not once: 'aa'\n"
            "[3] gone: old text found 0 times in lib/code, not once: 'old'",
        )

    def test_only_a_regular_file_of_the_tree_is_edited(self) -> None:
        (self.dir / "outside").write_text("new")
        os.symlink(self.code, self.repo / "link")
        os.symlink(self.repo / "lib", self.repo / "libs")
        os.mkfifo(self.repo / "fifo")
        for name in ("link", "libs/code", "lib", "fifo", "../outside", str(self.dir / "outside"), ".git"):
            with self.subTest(name), self.refused("is not the path, from the checkout's root, of a regular file"):
                mutants.check(Mutant("m", ["t"], [Edit(name, "new", "x")]), str(self.repo))
        with self.refused("nope is not in the run's tree .*--also"):
            mutants.check(Mutant("m", ["t"], [Edit("nope", "new", "x")]), str(self.repo))

    def test_old_code_under_this_head_s_tests(self) -> None:
        rev = self.git(self.repo, "rev-parse", "HEAD^")
        mutants.apply(Mutant("m", ["t"], rev=rev, paths=["lib/code", "lib/added"]), str(self.repo))
        self.assertEqual(self.code.read_text(), "old code\nkept\n")
        self.assertFalse((self.repo / "lib/added").exists())
        self.assertEqual((self.repo / "lib/tests/case").read_text(), "new case\n")
        mutants.apply(Mutant("m", ["t"], rev=rev, paths=["lib"]), str(self.repo))
        self.assertEqual((self.repo / "lib/tests/case").read_text(), "old case\n")

    def test_old_code_that_is_no_other_code(self) -> None:
        head = self.git(self.repo, "rev-parse", "HEAD")
        with self.refused(f"lib holds nothing that differs from {head[:12]}"):
            mutants.check(Mutant("m", ["t"], rev=head, paths=["lib"]), str(self.repo))
        for path in ("typo", "lib/*"):
            with self.subTest(path), self.refused(re.escape(path) + " holds nothing that differs"):
                mutants.check(Mutant("m", ["t"], rev=head + "^", paths=["lib/code", path]), str(self.repo))

    def test_two_paths_never_reach_one_file(self) -> None:
        rev = self.git(self.repo, "rev-parse", "HEAD^")
        (self.repo / "lib/code").unlink()
        self.git(self.repo, "commit", "-qam", "gone")  # known by its name alone
        for name in ("lib/added", "lib/code"):
            for paths in ([name, name], ["lib", name]):
                with self.subTest(paths), self.refused(f"{name} is reached twice"):
                    mutants.check(Mutant("m", ["t"], rev=rev, paths=paths), str(self.repo))

    def test_a_name_git_prints_is_read_byte_for_byte(self) -> None:
        odd = self.repo / "odd/a\rb\n\u00e9"
        odd.parent.mkdir()
        for text in ("old", "new"):
            odd.write_text(text)
            self.git(self.repo, "add", "-A")
            self.git(self.repo, "commit", "-qm", text)
        rev = self.git(self.repo, "rev-parse", "HEAD^")
        mutants.apply(Mutant("m", ["t"], rev=rev, paths=["odd"]), str(self.repo))
        self.assertEqual(odd.read_text(), "old")

    def test_a_restore_that_leaves_the_files_as_they_were(self) -> None:
        # Git compares tracked files: one this head deleted, carried in again untracked, differs to it.
        head = self.git(self.repo, "rev-parse", "HEAD")
        self.git(self.repo, "rm", "-q", "--cached", "lib/code")
        with self.refused("it leaves the run's tree as it was"):
            mutants.apply(Mutant("m", ["t"], rev=head, paths=["lib/code"]), str(self.repo))


class Attempt(Repo):
    """``--check-mutants``: every mutant of a spec applied, each to a copy of one tree (ludics#2238)."""

    def files(self) -> dict[str, tuple[int, bytes] | None]:
        paths = [path for path in self.repo.rglob("*") if ".git" not in path.parts]
        return {str(path): mutants.state(path) for path in paths if mutants.state(path)}

    def attempt(self, *tables: str) -> list[str]:
        """The names of the refused, each with its reason; the tree is as it was."""
        before = self.files()
        try:
            mutants.read_spec("".join(f"[[mutant]]\n{table}\n" for table in tables).encode(), str(self.repo), str(self.repo))
            refused: list[str] = []
        except Refused as refusal:
            refused = str(refusal).split("\n")
        self.assertEqual(self.files(), before)
        return refused

    def test_every_mutant_that_does_not_apply_is_named_whichever_step_refuses_it(self) -> None:
        def edit(name: str, old: str, more: str = "") -> str:
            return f'name = "{name}"\nred = "t"\nfile = "lib/code"\nold = "{old}"\nnew = "x"\n{more}'

        self.git(self.repo, "rm", "-q", "--cached", "lib/added")
        self.assertEqual(
            self.attempt(
                edit("good", "new"),
                edit("absent", "gone"),
                edit("misspelled", "kept", 'test = "t"'),
                edit("good again", "new"),
                edit("twice", "e"),
                'name = "same"\nred = "t"\nfrom = "HEAD"\npaths = ["lib/code"]',
                'name = "only git sees it"\nred = "t"\nfrom = "HEAD"\npaths = ["lib/added"]',
                'name = "old"\nred = "t"\nfrom = "HEAD^"\npaths = ["lib"]',
            ),
            [
                "[2] 'absent': old text found 0 times in lib/code, not once: 'gone'",
                "[3] 'misspelled': unknown or misplaced key test (see lib/ludics/mutants.py)",
                "[5] 'twice': old text found 3 times in lib/code, not once: 'e'",
                f"[6] 'same': lib/code holds nothing that differs from {self.git(self.repo, 'rev-parse', 'HEAD')[:12]}",
                f"[7] 'only git sees it': {mutants.UNCHANGED}",
            ],
        )

    def test_a_file_that_cannot_be_written_does_not_end_the_check(self) -> None:
        self.code.chmod(0o444)
        if os.access(self.code, os.W_OK):
            self.skipTest("this user writes every file")
        table = 'name = "{}"\nred = "t"\nfile = "{}"\nold = "{}"\nnew = "x"'
        one, two = self.attempt(table.format("a", "lib/code", "new"), table.format("b", "lib/added", "gone"))
        self.assertRegex(one, r"^\[1\] 'a': it cannot be read or written: .*lib/code")
        self.assertRegex(two, r"^\[2\] 'b': old text found 0 times")

    def test_a_worktree_that_names_its_repository_by_a_relative_path(self) -> None:
        tree = self.dir / "scratch/tree"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(tree))
        link = tree / ".git"
        # As worktree.useRelativePaths has it, written here since git before 2.48 does not know it.
        link.write_text(f"gitdir: {os.path.relpath(link.read_text().split(': ')[1].strip(), tree)}\n")
        table = '[[mutant]]\nname = "old"\nred = "t"\nfrom = "HEAD^"\npaths = ["lib"]\n'
        self.assertEqual(len(mutants.read_spec(table.encode(), str(self.repo), str(tree))), 1)
        self.assertEqual(self.git(tree, "status", "--porcelain"), "")

    def test_no_mutant_reaches_the_next_one_or_out_of_the_tree(self) -> None:
        # Old code that has a directory where the tree has a link out of it, and a file where it has a
        # directory with an untracked file.
        outside = self.dir / "outside"
        outside.mkdir()
        (outside / "file").write_text("theirs")
        (self.repo / "link").mkdir()
        (self.repo / "link/file").write_text("old")
        (self.repo / "package").write_text("old")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "old")
        self.git(self.repo, "rm", "-qr", "link", "package")
        (self.repo / "link").symlink_to(outside)
        (self.repo / "package").mkdir()
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "new")
        (self.repo / "package/carried").write_text("carried")
        old = 'red = "t"\nfrom = "HEAD^"\npaths = ["link", "package"]\n'
        edit = 'red = "t"\nfile = "package/carried"\nold = "carried"\nnew = "x"\n'
        tables = [f'name = "{k}"\n{table}' for k, table in enumerate((old, edit, old, edit))]
        self.assertEqual(self.attempt(*tables), [])
        self.assertEqual((outside / "file").read_text(), "theirs")


class Report(Case):
    def report(
        self, plan: list[Mutant], *runs: tuple[int, str], unmutated: str = "ok\n", build: str = ""
    ) -> tuple[list[str], int]:
        mutants.write_plan(plan, self.dir)
        for k, log in enumerate([unmutated, *(log for _, log in runs)]):
            (self.dir / f"mutant.{k}").write_text(log)
            (self.dir / f"mutant.{k}.command").write_text(log)
        return mutants.report(self.dir, RED, {123, 124}, "At X", [status for status, _ in runs], build=build)

    def test_a_kill_names_its_test(self) -> None:
        plan = [Mutant(name, ["test_a"], [Edit("f", "x", "y")]) for name in "abcdefg"]
        lines, status = self.report(
            plan,
            (1, "FAIL: test_a (m.C.test_a)\nFAIL: test_z\n"),
            (1, "test_a ... ok\nFAIL: test_a_b (m.C.test_a_b)\n"),
            (5, "test_a: NO TESTS RAN\n"),
            (0, "test_a ... ok\n"),
            (124, "FAIL: test_a (m.C.test_a)\ntest_z ... \n"),
            (125, "run-against-base: note: n\nrun-against-base: cannot\n"),
            (1, "FAIL: test_a printed\n"),
            unmutated="FAIL: test_a printed\nok\n",
        )
        self.assertEqual(status, 125)
        prefix = "run-against-base: batch: "
        self.assertEqual(
            [line.removeprefix(prefix) for line in lines if line.startswith(prefix)],
            [
                "[1] a: killed, exit 1, 2 red",
                "[1]   FAIL: test_a (m.C.test_a)",
                "[1]   FAIL: test_z",
                "[2] b: MISSED, exit 1, 1 red, no red line names test_a: what went red is another test, or its red line spells it otherwise",
                "[2]   FAIL: test_a_b (m.C.test_a_b)",
                "[3] c: MISSED, exit 5, nothing red, no red line names test_a",
                "[4] d: SURVIVED, exit 0",
                "[5] e: MISSED, exit 124 (timed out), 1 red: a hang is no kill",
                "[5]   FAIL: test_a (m.C.test_a)",
                "[6] f: refused, exit 125: cannot",
                "[7] g: MISSED, exit 1, nothing red, no red line names test_a",
                "1 killed, 1 survived, 4 missed, 1 refused, of 7; survived: [4]; missed: [2] [3] [5] [7]; refused: [6]",
            ],
        )

    def test_a_run_stopped_at_its_memory_limit_is_named_and_kills_no_spec_s_mutant(self) -> None:
        named, line = Mutant("a", ["t"], [Edit("f", "x", "y")]), Mutant("f: s/x/y/")
        (first, *_), status = self.report([named], (123, "FAIL: t\n"))
        self.assertEqual(
            (first, status),
            (
                "run-against-base: batch: [1] a: MISSED, exit 123 (over the memory limit), 1 red: "
                "running out of memory is no kill",
                1,
            ),
        )
        (first, *_), status = self.report([line], (123, ""))
        self.assertEqual(
            (first, status),
            ("run-against-base: batch: [1] f: s/x/y/: killed, exit 123 (over the memory limit), nothing red", 0),
        )
        # With no limit armed it is the suite's own status.
        self.assertEqual(mutants.judge(named, 123, ["FAIL: t"], [], {124}).text, "killed, exit 123, 1 red")

    def test_a_failed_build_is_named_and_changes_no_kind(self) -> None:
        plan = [Mutant(name, ["t"], [Edit("f", "x", "y")]) for name in "abcdefgh"]
        runs = [
            (1, "Error: unused value\n"),
            (1, "FAIL: other\n"),
            (1, "Error: of a test that passes\n"),
            (1, "FAIL: t\nError: unused value\n"),
            (124, "Error: unused value\n"),
            (0, "Error: unused value\n"),
            (125, "Error: unused value\nrun-against-base: cannot\n"),
            (1, "run-against-base: Error: the helper's own\n"),
        ]
        passing = "Error: of a test that passes\n"
        lines, status = self.report(plan, *runs, unmutated=passing, build="^NOT BUILT\nError: ")
        self.assertEqual(
            [line.split(": ", 3)[3] for line in lines if re.match(r"run-against-base: batch: \[\d\] \w", line)],
            [
                "MISSED, exit 1 (the build failed), nothing red, no red line names t",
                "MISSED, exit 1, 1 red, no red line names t: what went red is another test, or its red line spells it otherwise",
                "MISSED, exit 1, nothing red, no red line names t",
                "killed, exit 1 (the build failed), 1 red",
                "MISSED, exit 124 (timed out, the build failed), nothing red: a hang is no kill",
                "SURVIVED, exit 0",
                "refused, exit 125: cannot",
                "MISSED, exit 1, nothing red, no red line names t",
            ],
        )
        unnamed, same = self.report(plan, *runs, unmutated=passing)
        self.assertEqual([line.replace(" (the build failed)", "").replace(", the build failed", "") for line in lines], unnamed)
        self.assertEqual((status, "the build failed" in "".join(unnamed)), (same, False))
        (first, *_), status = self.report([Mutant("f: s/x/y/")], (1, "Error: x\n"), unmutated="Error: x\n", build="^Error: ")
        self.assertEqual(
            (first, status),
            ("run-against-base: batch: [1] f: s/x/y/: killed, exit 1 (the build failed), nothing red", 0),
        )

    def test_a_note_of_import_errors_is_repeated_beside_the_verdict(self) -> None:
        note = "run-against-base: note: 1 of 1 red tests stopped at an import -- nothing was tested"
        log = f"ERROR: t (m.C.t)\nrun-against-base: exit 1 on b: FAILED\nrun-against-base: note: other\n{note}\n"
        lines, status = self.report([Mutant("a", ["t"], [Edit("f", "x", "y")])], (1, log))
        prefix = "run-against-base: batch: "
        self.assertEqual(
            (lines[:4], status),
            (
                [
                    f"{prefix}[1] a: killed, exit 1, 1 red",
                    f"{prefix}[1]   ERROR: t (m.C.t)",
                    f"{prefix}[1]   {note.removeprefix('run-against-base: ')}",
                    f"{prefix}1 killed, 0 survived, 0 missed, 0 refused, of 1",
                ],
                0,
            ),
        )

    def test_the_exit_status(self) -> None:
        one = [Mutant("a", ["t"], [Edit("f", "x", "y")])]
        self.assertEqual(self.report(one, (1, "FAIL: t\n"))[1], 0)
        self.assertEqual(self.report(one, (1, "boom\n"))[1], 1)
        self.assertEqual(self.report(one, (0, ""))[1], 1)
        self.assertEqual(self.report([Mutant("f: s/x/y/")], (1, "boom\n"))[1], 0)

    def test_the_log_s_lines_are_read_and_printed_byte_for_byte(self) -> None:
        self.assertEqual(mutants.red_lines(b"a\n\n\nb\n", "^$"), [])
        self.assertEqual(mutants.red_lines(b"\n\nFAIL: \xff\r \0x", "^$|FAIL"), ["", "", "FAIL: \udcff\r x"])
        mutants.write_plan([Mutant("f: s/x/y/")], self.dir)
        (self.dir / "mutant.1").write_bytes(b"")
        (self.dir / "mutant.1.command").write_bytes(b"FAIL: \xff\r\n")
        ran = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", mutants.__file__, "report", str(self.dir), RED, "", "0", "0", "", "At X", "1"],
            capture_output=True,
            check=False,
        )
        self.assertIn(b"run-against-base: batch: [1]   FAIL: \xff\r\n", ran.stdout)

    def test_red_is_what_the_command_printed_and_not_the_log(self) -> None:
        """#2438: in the log the helper's words may continue the command's last line."""
        mutants.write_plan([Mutant("a", ["t"], [Edit("f", "x", "y")])], self.dir)
        for k, printed in enumerate(("", "FAIL: u")):
            (self.dir / f"mutant.{k}.command").write_text(printed)
            (self.dir / f"mutant.{k}").write_text(f"{printed}run-against-base: exit 1 on b: t\n")
        lines, status = mutants.report(self.dir, RED, set(), "At X", [1])
        self.assertEqual(lines[1], "run-against-base: batch: [1]   FAIL: u")
        self.assertEqual(status, 1)
        (self.dir / "mutant.1.command").unlink()  # a run that was killed
        self.assertIn("MISSED, exit 137, nothing red", mutants.report(self.dir, RED, set(), "At X", [137])[0][0])

    def test_every_named_test_must_go_red(self) -> None:
        plan = [Mutant("a", ["t1", "t2"], [Edit("f", "x", "y")])]
        self.assertEqual(self.report(plan, (1, "FAIL: t1\nERROR: t2\n"))[1], 0)
        lines, status = self.report(plan, (1, "FAIL: t1\n"))
        self.assertEqual(status, 1)
        self.assertEqual(
            lines[0],
            "run-against-base: batch: [1] a: MISSED, exit 1, 1 red, no red line names t2: "
            "what went red is another test, or its red line spells it otherwise",
        )

    def test_a_row_names_what_it_ran_against_when_the_batch_asks(self) -> None:
        plan = [Mutant("a", ["t"], [Edit("f", "x", "y")]), Mutant("b", ["t"], [Edit("f", "x", "z")])]
        plain, _ = self.report(plan, (1, "FAIL: t\n"), (0, ""))
        lines, status = mutants.report(self.dir, RED, set(), "At X", [1, 0], "c0ffee and uncommitted edits")
        added = {"|": " c0ffee and uncommitted edits |", "| #": " against |", "|--": "---|"}
        want = [line + added.get(line[:3], added["|"]) if line.startswith("|") else line for line in plain]
        self.assertEqual((lines, status), (want, 1))

    def test_a_mutant_is_compared_with_the_run_that_had_its_own_arguments(self) -> None:
        edit = Edit("f", "x", "y")
        plan = [Mutant(name, ["t"], [edit], args=args) for name, args in (("a", ["one"]), ("b", []), ("c", ["one"]))]
        (self.dir / "mutant.0.2.command").write_text("FAIL: t of all\n")
        runs = (1, "FAIL: t of all\n"), (1, "FAIL: t of all\n"), (1, "FAIL: t of one\n")
        lines, status = self.report(plan, *runs, unmutated="FAIL: t of one\n")
        self.assertEqual(status, 1)
        self.assertIn("run-against-base: batch: 1 killed, 0 survived, 2 missed, 0 refused, of 3; missed: [2] [3]", lines)

    def test_the_arguments_are_a_column_once_a_mutant_has_its_own(self) -> None:
        edit = Edit("f", "x", "y")
        plan = [Mutant("a", ["t"], [edit], args=["-k", "a b|c", "d\ne"]), Mutant("b", ["t"], [edit], args=[])]
        plan.append(Mutant("c", ["t"], [edit], args=["-k", "a b|c", "d e"]))
        for k in 2, 3:
            (self.dir / f"mutant.0.{k}").write_text("")
        self.report(plan, (1, "FAIL: t\n"), (0, ""), (0, ""))
        lines, _ = mutants.report(self.dir, RED, set(), "At X", [1, 0, 0], "c0ffee")
        self.assertEqual(
            [line for line in lines if line.startswith("|")],
            [
                "| # | mutant | in | must fail | verdict | red line | arguments | against |",
                "|---|---|---|---|---|---|---|---|",
                r"| 1 | a | `f` | `t` | killed, exit 1, 1 red | `FAIL: t` | `-k 'a b\|c' $'d\ne'` | c0ffee |",
                "| 2 | b | `f` | `t` | SURVIVED, exit 0 |  | none | c0ffee |",
                r"| 3 | c | `f` | `t` | SURVIVED, exit 0 |  | `-k 'a b\|c' 'd e'` | c0ffee |",
            ],
        )

    def test_bash_reads_each_word_of_the_column_back_as_it_was(self) -> None:
        args = ["", "a b", "a\nb", r"a\nb", "it's\n\\ \"$x\" `y`", "\t\r\x0b\x1b[0m1", "\x85\u2028\u2029x", "\udcff1", "$'a'"]
        shown = [mutants.word(arg) for arg in args]
        self.assertEqual([line for line in shown if not line.isprintable()], [])
        ran = subprocess.run(
            ["bash", "-c", f"printf '%s\\0' {' '.join(shown)}"],
            capture_output=True,
            check=True,
            env={**os.environ, "LC_ALL": "C"},
        )
        self.assertEqual(ran.stdout, b"".join(os.fsencode(arg) + b"\0" for arg in args))

    def test_as_many_runs_as_fit_the_memory_and_none_where_one_does_not(self) -> None:
        for jobs, memory, fit in (4, 32768, 4), (5, 32768, 4), (4, 32767, 3), (4, 8192, 1), (4, 8191, 0), (1, 8191, 0):
            self.assertEqual(mutants.fitting(jobs, 8192, memory), fit, (jobs, memory))

    def test_the_table(self) -> None:
        far = "y" * 200
        plan = [Mutant("a|b *c*", ["t|1", far], [Edit("f", "x", "y"), Edit("g", "x", "y")])]
        plan.append(Mutant("old", ["t"], rev="0123456789abcdef", paths=["lib"]))
        lines, _ = self.report(plan, (1, f"FAIL: t|1 `q` {far}\n"), (0, ""))
        start = lines.index("At X: 1 killed, 1 survived, 0 missed, 0 refused, of 2; survived: [2].")
        self.assertEqual(
            lines[start - 1 :],
            [
                "",
                lines[start],
                "",
                "| # | mutant | in | must fail | verdict | red line |",
                "|---|---|---|---|---|---|",
                rf"| 1 | a\|b \*c\* | `f`, `g` | `t\|1`<br>`{far}` | killed, exit 1, 1 red | ``FAIL: t\|1 `q` {'y' * 146}...`` |",
                "| 2 | old | `lib` at `0123456789ab` | `t` | SURVIVED, exit 0 |  |",
                "",
            ],
        )


if __name__ == "__main__":
    unittest.main()

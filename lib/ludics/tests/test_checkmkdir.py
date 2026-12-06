"""Unit tests for ``ludics.checkmkdir`` (ludics#973): each admission of the allowlist beside the
negative control that the same text without it is refused."""

import io
import os
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.checkmkdir import __main__ as entry
from ludics.checkmkdir.scanner import FileResult, has_parents_option, is_fixture, scan_python, scan_shell


def shell(text: str) -> FileResult:
    return scan_shell("x.sh", textwrap.dedent(text))


def python(text: str) -> FileResult:
    return scan_python("x.py", textwrap.dedent(text))


def where(result: FileResult) -> list[tuple[int, int]]:
    return [(f.line, f.col) for f in result.findings]


class Options(unittest.TestCase):
    def test_parents_spellings_admit_and_their_controls_do_not(self) -> None:
        for rest, want in (
            (' -p "$d"', True), (" -pv d", True), (" -vp d", True), (" --parents d", True),
            (" -m 700 -p d", True), (" -m700 -p d", True), (" --mode 700 -p d", True),
            (" --mode=700 -p d", True), (" -Z -p d", True),
            (' "$d"', False), (" -v d", False), (" -m p d", False), (" -mp d", False),
            (" -- -p", False), (' "$d" -p', False), (" -v d; mkdir -p e", False), ("", False),
            (" \\", False), (" $flags d", False), (' -v${parents:+p} "$lock"', False), (' "-p" d', False),
            (' -v${parents:+p} -p "$lock"', False),
        ):
            with self.subTest(rest=rest):
                self.assertEqual(has_parents_option(rest), want)


class ShellSites(unittest.TestCase):
    def test_plain_mkdir_is_refused_with_its_location(self) -> None:
        res = shell('x=1\nif mkdir "$d" 2>/dev/null; then echo won; fi\n')
        self.assertEqual(where(res), [(2, 4)])
        self.assertIn("refused mkdir without -p", res.findings[0].message)

    def test_dash_p_is_admitted_and_counted_as_no_site(self) -> None:
        res = shell('mkdir -p "$d" && mkdir -p -- "$e"\n')
        self.assertEqual((where(res), res.admitted), ([], 0))
        self.assertEqual(where(shell('mkdir -p "$d" && mkdir -- "$e"\n')), [(1, 18)])

    def test_mkdir_words(self) -> None:
        for line in ("command mkdir d", "/bin/mkdir d", "\\mkdir d", "x=$(mkdir d)", "${mkdir} d",
                     "ssh h mkdir d", "find . -exec mkdir {} \\;"):
            with self.subTest(line=line):
                self.assertEqual(len(shell(line + "\n").findings), 1)
        for line in ("mkdir() { command mkdir -p \"$@\"; }", "mkdir_lock d", "$mkdir d", "os.mkdir(d)",
                     "mkdir=1", "REAL_MKDIR=x", "foo-mkdir d", "mkdir-ish d", "mkdir.sh"):
            with self.subTest(line=line):
                self.assertEqual(shell(line + "\n").findings, ())

    def test_whole_line_comments_are_skipped_but_trailing_ones_are_read(self) -> None:
        self.assertEqual(shell('  # the mkdir "$d" claim\n').findings, ())
        self.assertEqual(where(shell(': # the mkdir "$d" claim\n')), [(1, 9)])

    def test_noclobber_create_after_the_mkdir_admits_it(self) -> None:
        # #968's bg-run.sh `new`, verbatim in shape.
        admitted = shell('''\
            if mkdir -- "$d" 2>/dev/null; then
              if ( set -C; : > "$d/.made" ) 2>/dev/null; then
                printf '%s\\n' "$d"
            ''')
        self.assertEqual((where(admitted), admitted.admitted), ([], 1))
        # Its control: the same lines before #968, the mkdir alone.
        self.assertEqual(where(shell('''\
            if mkdir -- "$base/run-$n" 2>/dev/null; then
              : > "$base/run-$n/.new" || exit 2
              printf '%s\\n' "$base/run-$n"
            ''')), [(1, 4)])

    def test_noclobber_spellings_and_their_controls(self) -> None:
        ok = (
            'mkdir "$d" && ( set -C; : > "$d/claim" )\n',
            'mkdir "$d" && ( set -o noclobber; : >"$d/claim" )\n',
            'mkdir "$d"\n:\n( set -C; : > "$d/claim" )\n',
        )
        for text in ok:
            with self.subTest(text=text):
                self.assertEqual(shell(text).findings, ())
        refused = (
            'mkdir "$d"\n:\n:\n( set -C; : > "$d/claim" )\n',  # three lines after
            'mkdir "$d"\n# ( set -C; : > "$d/claim" )\n',  # a comment
            'mkdir "$d" && ( set -C; : >> "$d/claim" )\n',  # appends: no O_EXCL
            'mkdir "$d" && ( set -C; : >| "$d/claim" )\n',  # >| overrides noclobber
            'mkdir "$d" && ( set -C; foo 2>/dev/null )\n',  # an fd redirect
            'mkdir "$d" && ( set -C; foo >&2 )\n',
            'mkdir "$d" && : > "$d/claim"\n',  # no set -C
            'mkdir "$d" && ( set -C; : <> "$d/claim" )\n',  # read-write, no O_EXCL
            'mkdir "$lock" # TODO: add ( set -C; : > "$lock/.made" )\n',  # a comment's create
            'mkdir "$lock"\n: # then ( set -C; : > "$lock/.made" )\n',
            '( set -C; : > "$d/claim" )\nmkdir "$d"\n',  # before the mkdir
            '( set -C; : > "$d/claim" ) && mkdir "$d"\n',  # before it on its own line
        )
        for text in refused:
            with self.subTest(text=text):
                self.assertEqual(len(shell(text).findings), 1)

    def test_annotation_on_the_line_or_in_the_comments_above_admits(self) -> None:
        for text in (
            'mkdir "$d" # mkdir-not-a-claim: our own scratch\n',
            '# mkdir-not-a-claim: our own scratch\nmkdir "$d"\n',
            '  # mkdir-not-a-claim: our own scratch,\n  # explained further here\n  mkdir "$d"\n',
        ):
            with self.subTest(text=text):
                res = shell(text)
                self.assertEqual((res.findings, res.admitted), ((), 1))

    def test_annotation_controls(self) -> None:
        # Separated from the site by a blank line: the site is refused and the annotation unused.
        res = shell('# mkdir-not-a-claim: our own scratch\n\nmkdir "$d"\n')
        self.assertEqual(where(res), [(1, 1), (3, 1)])
        self.assertIn("admits no mkdir site", res.findings[0].message)
        # No reason: refused, and it admits nothing.
        res = shell('mkdir "$d" # mkdir-not-a-claim:   \n')
        self.assertEqual(len(res.findings), 2)
        self.assertTrue(any("without a reason" in f.message for f in res.findings))
        # Above a site that needs none (-p): unused.
        res = shell('# mkdir-not-a-claim: our own scratch\nmkdir -p "$d"\n')
        self.assertEqual(where(res), [(1, 1)])
        # An annotation's own text names no site: on a line whose mkdir needs none, it is unused.
        res = shell('mkdir -p "$d" # mkdir-not-a-claim: this mkdir only stages files\n')
        self.assertEqual(where(res), [(1, 15)])
        self.assertIn("admits no mkdir site", res.findings[0].message)
        # One line of code between: the block above is not "directly above".
        res = shell('# mkdir-not-a-claim: our own scratch\n:\nmkdir "$d"\n')
        self.assertEqual(where(res), [(1, 1), (3, 1)])


class PythonStrings(unittest.TestCase):
    def test_shell_string_is_judged_and_dash_p_admitted(self) -> None:
        self.assertEqual(where(python("CMD = 'mkdir \"$d\" || exit 1'\n")), [(1, 8)])
        self.assertEqual(python("CMD = 'mkdir -p \"$d\" || exit 1'\n").findings, ())

    def test_code_comments_and_docstrings_are_not_read(self) -> None:
        text = '''\
            """Module: a mkdir lock."""
            import os
            # mkdir d
            def f(d: str) -> None:
                """The mkdir that failed."""
                os.mkdir(d)
            '''
        self.assertEqual(python(text).findings, ())
        # Control: the same prose in a string that is not a docstring is read.
        self.assertEqual(where(python('X = 1\nMSG = "a mkdir lock"\n')), [(2, 10)])

    def test_multiline_string_lines_and_shell_comments(self) -> None:
        text = '''\
            SCRIPT = r"""set -u
            # mkdir "$d" in a shell comment
            mkdir "$d" || exit 1
            """
            '''
        self.assertEqual(where(python(text)), [(3, 1)])

    def test_fstring_and_argv_forms_are_read(self) -> None:
        self.assertEqual(len(python("d = 'x'\nCMD = f'mkdir {d}'\n").findings), 1)
        # The argv form's -p is another element, which is not seen: refused (boundary).
        self.assertEqual(len(python("ARGV = ['mkdir', '-p', 'd']\n").findings), 1)

    def test_python_comment_annotation_admits_a_string_line(self) -> None:
        text = "LINES = [\n    # mkdir-not-a-claim: staged once\n    'mkdir \"$dir\"',\n]\n"
        self.assertEqual(python(text).findings, ())
        self.assertEqual(where(python(text.replace("# mkdir-not-a-claim: staged once", "# staged once"))),
                         [(3, 6)])

    def test_noclobber_in_a_python_string_admits(self) -> None:
        text = 'S = """if mkdir "$d"; then\n  ( set -C; : > "$d/c" ) || exit\nfi"""\n'
        self.assertEqual(python(text).findings, ())

    def test_noclobber_lookahead_reads_string_text_only(self) -> None:
        text = 'CMD = \'mkdir "$lock"\'\nif mode == "set -C" and retries > 0:\n    pass\n'
        self.assertEqual(where(python(text)), [(1, 8)])

    def test_every_token_of_a_concatenated_docstring_is_skipped(self) -> None:
        doc = '("Create the directory with "\n     "mkdir when needed.")'
        self.assertEqual(python(f"def f() -> None:\n    {doc}\n").findings, ())
        self.assertEqual(where(python(f"def f() -> None:\n    x = 1\n    MSG = {doc}\n")), [(4, 7)])

    def test_unreadable_python_is_refused(self) -> None:
        res = python("def broken(:\n")
        self.assertEqual(len(res.findings), 1)
        self.assertIn("cannot read as Python", res.findings[0].message)


class Files(unittest.TestCase):
    def test_fixtures(self) -> None:
        for path in ("scripts/test-x.sh", "test_x.py", "lib/ludics/tests/harness.py",
                     "lib/ludics/checkmkdir/scanner.py"):
            with self.subTest(path=path):
                self.assertTrue(is_fixture(path))
        for path in ("scripts/contest-x.sh", "lib/ludics/x.py", "tests/x.sh", "scripts/run-test.sh"):
            with self.subTest(path=path):
                self.assertFalse(is_fixture(path))

    def test_kind_of(self) -> None:
        for path, data, want in (
            ("a.sh", b"", "shell"), ("a.py", b"", "python"), ("py", b"#!/usr/bin/env bash\n", "shell"),
            ("tool", b"#!/bin/sh -eu\n", "shell"), ("tool", b"#!/usr/bin/env python3\n", "python"),
            ("a.md", b"mkdir d\n", ""), ("tool", b"#!/usr/bin/env perl\n", ""), ("tool", b"x #!/bin/sh\n", ""),
            ("tool", b"#!/opt/tools-sh/bin/python3\n", "python"), ("tool", b"#!/opt/python3/bin/sh\n", "shell"),
            ("tool", b"#!/usr/bin/env -S bash -e\n", "shell"), ("tool", b"#!/usr/bin/env A=1 python3.12\n", "python"),
            ("tool", b"#!/usr/bin/perl -w sh\n", ""),
        ):
            with self.subTest(path=path, data=data):
                self.assertEqual(entry.kind_of(path, data), want)


class Cli(unittest.TestCase):
    def run_cli(self, argv: list[str], *, actions: bool = False) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {"GITHUB_ACTIONS": "true"} if actions else {}
        with mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err):
            if not actions:
                os.environ.pop("GITHUB_ACTIONS", None)
            rc = cli.main_guard(entry.PROG, entry.run, argv)
        return rc, out.getvalue(), err.getvalue()

    def test_usage(self) -> None:
        rc, out, _err = self.run_cli(["--help"])
        self.assertEqual((rc, out.startswith("Usage: check-mkdir-claims.sh")), (0, True))
        for argv, snippet in ((["--bogus"], "unknown option"), (["--root"], "--root needs a directory"),
                              (["--root", "/tmp", "a.sh"], "--root cannot be combined"),
                              (["/nonexistent/a.sh"], "no such file")):
            with self.subTest(argv=argv):
                rc, _out, err = self.run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertIn(snippet, err)

    def test_sweep_reads_tracked_regular_files_and_skips_fixtures(self) -> None:
        with tempfile.TemporaryDirectory(prefix="checkmkdir-") as tmp:
            root = os.path.realpath(tmp)
            env = entry.git_env()

            def git(*args: str) -> None:
                subprocess.run(["git", "-C", root, *args], check=True, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            git("init", "-q")
            files = {
                "ok.sh": 'mkdir -p "$d"\n',
                "test-fixture.sh": 'mkdir "$d"\n',
                "notes.md": 'mkdir "$d"\n',
                "untracked.sh": 'mkdir "$d"\n',
            }
            for name, body in files.items():
                with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                    handle.write(body)
            os.symlink("test-fixture.sh", os.path.join(root, "link.sh"))
            git("add", "ok.sh", "test-fixture.sh", "notes.md", "link.sh")
            rc, out, _err = self.run_cli(["--root", root])
            self.assertEqual(rc, 0, out)
            self.assertIn("clean (1 shell and 0 Python file(s) read, 1 fixture(s) skipped", out)

            # Control: the same text in a tracked non-fixture shell file is refused, in both forms.
            with open(os.path.join(root, "claim.sh"), "w", encoding="utf-8") as handle:
                handle.write('mkdir "$d"\n')
            os.makedirs(os.path.join(root, "sub", "dir"))
            with open(os.path.join(root, "sub", "dir", "deep.sh"), "w", encoding="utf-8") as handle:
                handle.write('mkdir -p "$d"\n')
            git("add", "claim.sh", "sub/dir/deep.sh")
            rc, out, err = self.run_cli(["--root", root])
            self.assertEqual(rc, 1)
            self.assertIn("check-mkdir-claims.sh: claim.sh:1:1: refused mkdir without -p", out)
            self.assertIn("refused (1 finding(s); 3 shell and 0 Python file(s) read", err)
            rc, out, _err = self.run_cli(["--root", root], actions=True)
            self.assertEqual(rc, 1)
            self.assertIn("::error file=claim.sh,line=1,col=1::claim.sh:1:1: refused mkdir without -p", out)


if __name__ == "__main__":
    unittest.main()

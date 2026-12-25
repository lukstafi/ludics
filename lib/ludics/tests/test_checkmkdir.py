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
from ludics.checkmkdir.scanner import FileResult, Finding, has_parents_option, is_fixture, scan_python, scan_shell
from ludics.trackedfiles import git_env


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
            (" -m $mode -p lock", False), (" --mode=$mode -p lock", False), (" -m700$x -p d", False),
            (" -m u+rwx,go= -p d", True), (" --verbose -p d", True), (" --context=x -p d", False),
            (" \u00a0-p lock", False), ("\t-p d", True),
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
            'mkdir "$d" &&\n  ( set -o noclobber; : >"$d/claim" )\n',
            'if mkdir "$d"; then\n  (set -C;:>"$d/claim") || exit\nfi\n',
            'mkdir "$d"\n:\n( set -C; : > "$d/claim" )\n',
            'mkdir "$d" || exit 1\n  ( set -C; : > "$d/claim" ) # a comment after it\n',
            'mkdir "$d" \\\n  && ( set -C; : > "$d/claim" )\n',
            'mkdir "$d"\nif ! ( set -C; : > "$d/#claim" ) 2>/dev/null; then exit 1; fi\n',
        )
        for text in ok:
            with self.subTest(text=text):
                self.assertEqual(shell(text).findings, ())
        refused = (
            'mkdir "$d"\n:\n:\n( set -C; : > "$d/claim" )\n',  # three lines after
            'mkdir "$d"\n# ( set -C; : > "$d/claim" )\n',  # a comment
            # On the following line, as `:`, so only the redirect decides (confirm checkpoint).
            'mkdir "$d"\n( set -C; : >> "$d/claim" )\n',  # appends: no O_EXCL
            'mkdir "$d"\n( set -C; : >| "$d/claim" )\n',  # >| overrides noclobber
            'mkdir "$d"\n( set -C; : 2>"$d/claim" )\n',  # an fd redirect
            'mkdir "$d"\n( set -C; : >&2 )\n',
            'mkdir "$d"\n: > "$d/claim"\n',  # no set -C
            'mkdir "$d"\n( set -C; : <> "$d/claim" )\n',  # read-write, no O_EXCL
            # bg-run.sh's own line with the subshell's contents changed: the form is matched whole.
            'if mkdir -- "$d" 2>/dev/null; then\n  if ( set -C; : > "$d/.made" || : ) 2>/dev/null; then\n',
            'if mkdir -- "$d" 2>/dev/null; then\n  if ( set -C; : >(cat) ) 2>/dev/null; then\n',
            'if mkdir -- "$d" 2>/dev/null; then\n  if ( set -C; : > "$d/.made"; : ) 2>/dev/null; then\n',
            'mkdir "$lock" # TODO: add ( set -C; : > "$lock/.made" )\n',  # a comment's create
            'mkdir "$lock"\n: # then ( set -C; : > "$lock/.made" )\n',
            # The checkpoint review's six (#1574): no exclusive create happens in any of them.
            'mkdir "$lock"\necho set -C >log\n',
            'mkdir "$lock"\nset -C >claim\n',
            'mkdir "$lock"\n(set -C); : >claim\n',
            'mkdir "$lock"\nset -C; set +C; : >claim\n',
            'mkdir "$lock"\nset -C; (( retries > 0 ))\n',
            'mkdir "$lock"\n:;# ( set -C; : >claim )\n',
            # A safe spelling outside the closed form is the annotation's to admit (boundary).
            'mkdir "$lock"\n{ set -C; : > "$lock/c"; }\n',
            # A function's body runs nothing where it is defined (#1574 review, round 3).
            'mkdir lock\nclaim() ( set -C; : > lock/claim )\n',
            'mkdir lock\nfunction claim ( set -C; : > lock/claim )\n',
            # Printed or stored text runs nothing (round 5).
            "mkdir lock\nprintf '%s\\n' 'next: ( set -C; : > lock/claim )'\n",
            'mkdir lock\nmsg="( set -C; : > lock/claim )"\n',
            '"mkdir" lock; echo "next: ( set -C; : > lock/claim )"\n',  # the line's own quotes (round 7)
            # Round 8: an escaped quote, and a create inside a function's brace body.
            "mkdir lock\nprintf '%s\\n' \\' 'next: ( set -C; : > lock/claim )'\n",
            'mkdir lock\nclaim() { ( set -C; : > lock/claim ); }\n',
            # Form 2 opens its own line (round 8): on the mkdir's line, or after another command, it
            # is another spelling, the annotation's to admit.
            'mkdir "$d" && ( set -C; : > "$d/claim" )\n',
            'if mkdir "$d"; then (set -C;:>"$d/claim") || exit; fi\n',
            'mkdir lock\necho " # note"; ( set -C; : > lock/claim )\n',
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
        # A `#` inside a word starts no comment: no annotation, and the mkdir after it is a site.
        self.assertEqual(where(shell(': x# mkdir-not-a-claim: example; mkdir lock\n')), [(1, 34)])
        # One annotation, two sites: neither is admitted; with one site, it is.
        res = shell('mkdir scratch; mkdir lock # mkdir-not-a-claim: private scratch\n')
        self.assertEqual(where(res), [(1, 1), (1, 16)])
        self.assertIn("one annotation admits one site", res.findings[0].message)
        self.assertEqual(shell('mkdir scratch # mkdir-not-a-claim: private scratch\n').findings, ())
        # Annotation text in a quoted word is output, not an escape, and hides nothing after it (round 6).
        res = shell('mkdir lock; echo "example # mkdir-not-a-claim: scratch"; mkdir other\n')
        self.assertEqual((where(res), res.admitted), ([(1, 1), (1, 58)], 0))
        self.assertEqual(shell('mkdir "a b" # mkdir-not-a-claim: our scratch\n').admitted, 1)
        # Round 9: an even backslash run before the quote; no quote parsing is needed to refuse it.
        res = shell("mkdir lock; printf '%s\\n' \\\\\"example # mkdir-not-a-claim: scratch\"; mkdir other\n")
        self.assertEqual((len(res.findings), res.admitted), (2, 0))
        # A quote character after the annotation's start makes it no annotation at all.
        res = shell("mkdir lock # mkdir-not-a-claim: this run's scratch\n")
        self.assertEqual((len(res.findings), res.admitted), (1, 0))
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
        # Spelled with an escaped newline, the same shell text is admitted too (#1574 review) ...
        self.assertEqual(python('cmd = "mkdir lock\\n( set -C; : > lock/claim )"\n').findings, ())
        # ... and so is a create in the next string of a list of lines.
        self.assertEqual(python("L = [\n  'mkdir \"$d\"',\n  '( set -C; : > \"$d/c\" )',\n]\n").findings, ())
        # Controls: three logical lines on, or no create, it is refused.
        self.assertEqual(len(python('cmd = "mkdir lock\\n:\\n:\\n( set -C; : > lock/claim )"\n').findings), 1)
        self.assertEqual(len(python('cmd = "mkdir lock\\n: > lock/claim"\n').findings), 1)

    def test_noclobber_lookahead_reads_string_text_only(self) -> None:
        text = 'CMD = \'mkdir "$lock"\'\nif mode == "set -C" and retries > 0:\n    pass\n'
        self.assertEqual(where(python(text)), [(1, 8)])

    def test_every_token_of_a_concatenated_docstring_is_skipped(self) -> None:
        doc = '("Create the directory with "\n     "mkdir when needed.")'
        self.assertEqual(python(f"def f() -> None:\n    {doc}\n").findings, ())
        # Read as the joined constant: reported at its first line.
        self.assertEqual(where(python(f"def f() -> None:\n    x = 1\n    MSG = {doc}\n")), [(3, 39)])

    def test_docstrings_are_found_by_node_not_by_offset(self) -> None:
        self.assertEqual(python('def café() -> None:\n    "mkdir lock"\n').findings, ())
        self.assertEqual(python('def café(): "mkdir lock"\n').findings, ())  # one line: bytes != chars
        self.assertEqual(len(python('"""' + "\U0001f512" * 8 + '"""; cmd = "mkdir lock"\n').findings), 1)

    def test_strings_are_read_as_python_evaluates_them(self) -> None:
        # The checkpoint review's spellings (#1574), each beside its -p control.
        for text in ('cmd = "true\\nmkdir lock"\n', 'cmd = "# setup\\nmkdir lock"\n', 'cmd = "mk" "dir lock"\n',
                     'x = 1\ncmd = f"echo pre{x}#tag; mkdir lock"\n', "cmd = b'mkdir lock'\n",
                     "x = 1\ncmd = f\"{f'mkdir {x}'}\"\n"):
            with self.subTest(text=text):
                self.assertEqual(len(python(text).findings), 1)
                self.assertEqual(python(text.replace("dir lock", "dir -p lock").replace("dir {x}", "dir -p {x}"))
                                 .findings, ())

    def test_interpolation_hides_no_option(self) -> None:
        self.assertEqual(len(python("f = '-p'\ncmd = f'mkdir {f} lock'\n").findings), 1)

    def test_annotations_in_python(self) -> None:
        # The closing quote is no reason.
        res = python("cmd = 'mkdir lock # mkdir-not-a-claim:'\n")
        self.assertTrue(any("refused mkdir without -p" in f.message for f in res.findings))
        self.assertTrue(any("without a reason" in f.message for f in res.findings))
        # An annotation shown inside a docstring is documentation, not an escape; outside one it is.
        doc = 'def f() -> None:\n    """Mark it # mkdir-not-a-claim: like this."""\n'
        self.assertEqual(python(doc).findings, ())
        self.assertEqual(len(python("x = 1  # mkdir-not-a-claim: like this\n").findings), 1)
        # A docstring's annotation does not admit a string beside it on its line (#1574 review).
        res = python('"""Example: # mkdir-not-a-claim: scratch setup"""; cmd = "mkdir lock"\n')
        self.assertEqual((len(res.findings), res.admitted), (1, 0))
        self.assertEqual(python('"""Example: # mkdir-not-a-claim: scratch setup"""\nx = 1\n').findings, ())
        self.assertEqual(python('"""' + "\u00e9" * 40 + '"""; cmd = "mkdir lock"\n').findings[0].line, 1)
        # A string's annotation takes its reason from the string, not from code beside it (round 3).
        res = python("cmd = 'mkdir lock # mkdir-not-a-claim:'; retries = 3\n")
        self.assertEqual((res.admitted, len(res.findings)), (0, 2))
        res = python("reason = ''\ncmd = f'mkdir lock # mkdir-not-a-claim: {reason}'\n")
        self.assertEqual((res.admitted, len(res.findings)), (0, 2))
        # An annotation an escaped newline folds onto the mkdir's source row admits nothing (round 4);
        # the same text as a raw multi-line string refuses too, and an annotation above still admits.
        for text in ('cmd = "mkdir lock\\n# mkdir-not-a-claim: private scratch"\n',
                     'cmd = """mkdir lock\n# mkdir-not-a-claim: private scratch"""\n'):
            with self.subTest(text=text):
                self.assertEqual(python(text).admitted, 0)
        self.assertEqual(python('cmd = """\n# mkdir-not-a-claim: private scratch\nmkdir lock"""\n').admitted, 1)
        # Two strings on one row, a claim and an annotation: a join may emit the comment after the
        # claim, so the row is refused; the cure is the annotation on its own line (confirm checkpoint).
        res = python("lines = [\n    'mkdir lock', '# mkdir-not-a-claim: private scratch',\n]\n")
        self.assertEqual(res.admitted, 0)
        self.assertTrue(any("in another string" in f.message for f in res.findings))
        self.assertEqual(python("lines = [\n    # mkdir-not-a-claim: private scratch\n    'mkdir lock',\n]\n")
                         .admitted, 1)
        # Controls: a worded reason in the string, or a Python comment, admits.
        self.assertEqual(python("cmd = 'mkdir lock # mkdir-not-a-claim: private scratch'; retries = 3\n").admitted, 1)
        self.assertEqual(python("cmd = 'mkdir lock'  # mkdir-not-a-claim: private scratch\n").admitted, 1)

    def test_a_bom_is_no_syntax_error(self) -> None:
        self.assertEqual(python("\ufeffvalue = 1\n").findings, ())
        self.assertEqual(entry.source_encoding(b"\xef\xbb\xbfvalue = 1\n"), "utf-8-sig")
        self.assertEqual(entry.source_encoding(b"# -*- coding: latin-1 -*-\nx = 1\n"), "iso-8859-1")
        self.assertEqual(entry.source_encoding(b"# -*- coding: nosuch -*-\nx = 1\n"), "utf-8")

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
            ("tool", b"#!/usr/bin/env -S -u BASH_ENV bash\n", "shell"), ("tool", b"#!/usr/bin/env -S 'bash' -eu\n", "shell"),
            ("tool", b"#!/usr/bin/env -S python3 -u\n", "python"), ("tool", b"#!/usr/bin/env -u X -- sh\n", "shell"),
            ("tool", b"#!/usr/bin/env -Sbash -e\n", "shell"), ("tool", b"#!/usr/bin/env -u bash perl\n", ""),
            ("tool", b"#!/usr/bin/env -S bash\\_-e\n", "shell"),  # env's own \_ separator (round 8)
            ("tool", b"#!/usr/bin/env -S -- CHECK_MKDIR=1 bash\n", "shell"),  # assignments after -- (round 9)
            ("tool", b"#!/usr/bin/env -- A=1 B=2 python3\n", "python"),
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

    def test_help(self) -> None:
        rc, out, _err = self.run_cli(["--help"])
        self.assertEqual((rc, out.startswith("Usage: check-mkdir-claims.sh")), (0, True))

    def test_sweep_reads_tracked_regular_files_and_skips_fixtures(self) -> None:
        with tempfile.TemporaryDirectory(prefix="checkmkdir-") as tmp:
            root = os.path.realpath(tmp)
            env = git_env()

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
            for name, bang in (("envs", "#!/usr/bin/env -S -u BASH_ENV bash"), ("envq", "#!/usr/bin/env -S 'bash' -eu")):
                with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                    handle.write(bang + '\nmkdir "$d"\n')
                git("add", name)
            rc, out, err = self.run_cli(["--root", root])
            self.assertEqual(rc, 1)
            self.assertIn("check-mkdir-claims.sh: claim.sh:1:1: refused mkdir without -p", out)
            self.assertIn("check-mkdir-claims.sh: envs:2:1: refused mkdir without -p", out)
            self.assertIn("check-mkdir-claims.sh: envq:2:1: refused mkdir without -p", out)
            self.assertIn("refused (3 finding(s); 5 shell and 0 Python file(s) read", err)
            rc, out, _err = self.run_cli(["--root", root], actions=True)
            self.assertEqual(rc, 1)
            self.assertIn("::error file=claim.sh,line=1,col=1::claim.sh:1:1: refused mkdir without -p", out)

    def test_a_path_with_control_characters_stays_on_one_line(self) -> None:
        finding = Finding("a\nb\u202ec.sh", 1, 2, "refused")
        detail = "'a\\u000ab\\u202ec.sh':1:2: refused\n"
        for actions, line in ((False, f"{entry.PROG}: {detail}"),
                              (True, f"::error file=a%0Ab\u202ec.sh,line=1,col=2::{detail}")):
            with self.subTest(actions=actions), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertEqual(entry.report([finding], entry.Tally(), actions=actions), 1)
                self.assertEqual(out.getvalue(), line)


if __name__ == "__main__":
    unittest.main()

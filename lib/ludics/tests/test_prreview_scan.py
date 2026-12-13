"""``pr-review.sh scan <file>|- [--plain]`` (ludics#390), end to end: through ``scripts/py -m
ludics.prreview`` and through the shell script's own ``main``. Nothing is read from GitHub, so the
fake gh on PATH must see no call. The reading itself is closekw's, pinned by the merge suites; these
pin what ``scan`` adds: the file or stdin, ``--plain``, the exits and the report.
"""

import errno
import os
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from ludics import cli
from ludics.prreview import scan
from ludics.tests.fake import FakeTool

LIB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ROOT = os.path.dirname(LIB)
PY = os.path.join(ROOT, "scripts", "py")
PR_REVIEW = os.path.join(ROOT, "ship-pr", "scripts", "pr-review.sh")

# A commit message quoting an incident as an illustration, indented: plain text to GitHub, so the
# indented line closes; as Markdown it would be a code block, and is skipped.
MESSAGE = "Explain the binding rule\n\nThe incident, quoted:\n\n    Resolves #194 and #205.\n"


class Scan(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-scan-test."))

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, text: str) -> str:
        path = os.path.join(self.dir, "text.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def run_cmd(self, entry: list[str], *args: str, stdin: str = "", repo: str = "") -> subprocess.CompletedProcess[str]:
        with FakeTool("gh") as gh:
            # Inside the fake's context, whose PATH leads with it: a gh call would be logged.
            env = dict(os.environ)
            env.update({"REPO": repo, "SHIP_PR_STATE_DIR": os.path.join(self.dir, "state")})
            done = subprocess.run([*entry, "scan", *args], input=stdin, capture_output=True, text=True,
                                  env=env, cwd=self.dir, check=False)
            self.assertEqual(gh.calls(), [], "scan reads nothing from GitHub")
        return done

    def entries(self) -> list[list[str]]:
        return [[PY, "-m", "ludics.prreview"], [PR_REVIEW]]

    def test_a_clean_body_is_silent(self) -> None:
        path = self.write("## Summary\n\nRenames the flag. Refs #12, #13.\n\nCloses #390\n")
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, path)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_a_finding_is_named_with_its_sentence(self) -> None:
        path = self.write("Part of #439.\n\nSo this PR does not close #439.\n\nFixes #1 and #2.\n")
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, path)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("this PR body closes issues", done.stdout)
                self.assertIn("a NEGATED mention, which GitHub closes all the same, 1 issue(s): #439", done.stdout)
                self.assertIn("      So this PR does not close #439.", done.stdout)
                self.assertIn("ONE sentence, 2 issues: #1 #2", done.stdout)
                self.assertIn("Refs #N", done.stdout)

    def test_plain_reads_a_commit_message_whose_indented_line_closes(self) -> None:
        path = self.write(MESSAGE)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, path, "--plain")
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("this commit message closes issues", done.stdout)
                self.assertIn("a QUOTED, FENCED or INDENTED line, which closes all the same, 2 issue(s): #194 #205",
                              done.stdout)
                self.assertIn("leave the closing line to the PR body", done.stdout)
                self.assertNotIn("Keep one `Closes #N`", done.stdout, "no closing advice for a commit")
                # The control: as a PR body the same line is an indented code block, unread.
                done = self.run_cmd(entry, path)
                self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)

    def test_stdin_and_the_repo_fold(self) -> None:
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                # This repository's qualified spelling is the bare one: one issue, no finding.
                done = self.run_cmd(entry, "-", stdin="Fixes #5 and o/r#5.\n", repo="o/r")
                self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
                done = self.run_cmd(entry, "--plain", "-", stdin="Fixes #5 and a/b#5.\n", repo="o/r")
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("2 issues: #5 a/b#5", done.stdout)

    def test_a_checkout_argument_is_refused(self) -> None:
        # `-C <dir>` names merge's clone; scan reads the file it is given, never one under <dir>,
        # so the git-style spelling is refused rather than read against the caller's cwd.
        path = self.write("Closes #1\n")
        for entry in self.entries():
            for args in (("-C", self.dir, "scan", path), ("--repo", "o/r", "-C", self.dir, "scan", path)):
                with self.subTest(entry=entry[0], args=args), FakeTool("gh") as gh:
                    done = subprocess.run([*entry, *args], capture_output=True, text=True, cwd=self.dir, check=False)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn("scan takes none", done.stderr)
                    self.assertEqual((done.stdout, gh.calls()), ("", []))

    def test_usage_and_an_unreadable_file_exit_2(self) -> None:
        path = self.write("Closes #1\n")
        # An unreadable stdin is a usage error, never a finding's exit 1. In process: the
        # interpreter itself refuses a directory on stdin before any code runs.
        failing = SimpleNamespace(buffer=SimpleNamespace(read=mock.Mock(side_effect=OSError(errno.EIO, "I/O error"))))
        with mock.patch.object(scan.sys, "stdin", failing), self.assertRaises(cli.Exit) as end:
            scan.run(cast(Any, SimpleNamespace(config=SimpleNamespace(repo=""))), ["-"])
        self.assertEqual((end.exception.rc, end.exception.message), (2, "scan: '-' is not a readable file (I/O error)"))
        for entry in self.entries():
            for args, says in (((), "got no arguments"), ((path, path), "usage: scan"),
                               ((path, "--allow-close"), "usage: scan"),
                               ((os.path.join(self.dir, "missing"),), "is not a readable file")):
                with self.subTest(entry=entry[0], args=args):
                    done = self.run_cmd(entry, *args)
                    self.assertEqual(done.returncode, 2, done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(done.stdout, "")


if __name__ == "__main__":
    unittest.main()

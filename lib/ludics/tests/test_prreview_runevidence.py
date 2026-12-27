"""``pr-review.sh run-evidence`` (prreview/runevidence.py, ludics#2275).

A merged-tree check's log comes from the real ``merge-build`` in test_prreview_mergedry.py; here its last line
is written by hand.
"""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.prreview import runevidence
from ludics.prreview.core import GhSession, load_config

SHA, BASE = "a" * 40, "b" * 40
BATCH = (f"EXECUTION SLOT box: slot 1 of 1 held for: x\nEXECUTION SLOT box: tree at start: /x at {SHA}, clean\nout\n"
         f"EXECUTION LEG box: runner exit 0 at {SHA}\nexecution-leg: exit: 0\n")
MISSING = "MISSING command, commit, tree at start and box: "


def record(directory: str, log: str, rc: str = "0") -> tuple[str, bool]:
    """The evidence of a bg-run.sh run directory with this log; no rc file for an empty ``rc``."""
    os.makedirs(directory, exist_ok=True)
    for name, text in (("log", log), ("cpid", "1\n"), ("rc", rc)):
        if text or name == "log":
            Path(directory, name).write_text(text, encoding="utf-8")
    return runevidence.evidence(directory)


class Directory(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-runevidence."))
        self.addCleanup(shutil.rmtree, self.dir)

    def of(self, log: str, rc: str = "0") -> tuple[str, bool]:
        return record(self.dir, log, rc)


class MergedTree(Directory):
    LINE = f"merge-build --recheck-only: head {SHA}, base {BASE} (refs/remotes/origin/main), exit 1, "

    def test_the_closing_line_is_the_evidence_of_the_directory_it_names(self) -> None:
        link = self.dir + ".link"
        os.symlink(self.dir, link)
        self.addCleanup(os.remove, link)
        for where in (self.dir, link):
            line = f"{self.LINE}run directory {where}"
            want = f"{line}; {runevidence.ALONE}"
            self.assertEqual(self.of(f"fetched\npr-review.sh: refused\n{line}\n\n", "1"), (want, True))
            self.assertEqual(self.of(f"{line}\n", "0"), (f"{want}; the run's own exit 0", True))
        for where in ("run directory /elsewhere", runevidence.NO_DIRECTORY):  # an earlier log printed here, say
            with self.subTest(where=where):
                line, whole = self.of(f"{self.LINE}{where}\n", "1")
                self.assertTrue(line.startswith(f"{self.LINE}{where}; {runevidence.ALONE}; MISSING that this was the check of {self.dir}: "), line)
                self.assertFalse(whole)

    def test_the_end_of_a_long_log_is_where_it_is_read(self) -> None:
        line = f"{self.LINE}run directory {self.dir}"
        self.assertEqual(self.of("x" * 3 * runevidence.TAIL + f"\n{line}\n", "1"), (f"{line}; {runevidence.ALONE}", True))


class Closed(Directory):
    def command(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = runevidence.run(GhSession(load_config({})), list(args))
        return rc, out.getvalue()

    def test_every_other_run_lacks_all_but_its_status(self) -> None:
        check = f"{MergedTree.LINE}run directory {self.dir}\n"
        for what, log in (("a slot batch or a leg", BATCH), ("a check, then a batch", check + BATCH), ("no output", ""),
                          ("a check whose line is not the last", check + "more\n")):
            with self.subTest(what=what):
                line, whole = self.of(log, "4")
                self.assertTrue(line.startswith(MISSING), line)
                self.assertTrue(line.endswith(f"; exit 4; run directory `{self.dir}`"), line)
                self.assertNotIn(SHA, line)
                self.assertFalse(whole)
        os.remove(os.path.join(self.dir, "rc"))
        self.assertIn("; MISSING exit status: no readable rc: ", runevidence.evidence(self.dir)[0])

    def test_a_path_that_is_no_run_directory_is_not_read(self) -> None:
        self.of("x\n")
        for path in (os.path.join(self.dir, "log"), os.path.join(self.dir, "absent")):
            line, whole = runevidence.evidence(path)
            self.assertTrue(line.startswith(f"NOT READ {path}: no bg-run.sh run directory"), line)
            self.assertFalse(whole)

    def test_a_holds_record_is_not_read_whatever_its_command_printed(self) -> None:
        self.assertTrue(self.of(f"{MergedTree.LINE}run directory {self.dir}\n", "1")[1])
        Path(self.dir, "held").write_text("execution hold\n")
        line, whole = runevidence.evidence(self.dir)
        self.assertTrue(line.startswith(f"NOT READ {self.dir}: "), line)
        self.assertFalse(whole)

    def test_a_parent_after_a_symlink_is_the_links_own(self) -> None:
        real, scratch = os.path.join(self.dir, "other", "task"), os.path.join(self.dir, "scratch")
        os.makedirs(real)
        for parent, rc in ((os.path.join(self.dir, "other"), "3"), (scratch, "4")):
            record(os.path.join(parent, "runs"), "", rc)
        os.symlink(real, os.path.join(scratch, "link"))
        given = os.path.join(scratch, "link", "..", "runs")
        line, _ = runevidence.evidence(given)
        self.assertTrue(line.endswith(f"; exit 3; run directory `{given}`"), line)

    def test_it_loads_where_python_has_no_fcntl(self) -> None:
        """Git Bash's native Python: ``merge-build`` imports this module there (#2275's first review)."""
        code = "import sys; sys.modules['fcntl'] = None; import ludics.prreview.mergedry, ludics.prreview.runevidence"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                              env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])})
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_status_says_whether_every_line_is_whole(self) -> None:
        self.of(f"{MergedTree.LINE}run directory {self.dir}\n", "1")
        rc, said = self.command(self.dir)
        self.assertEqual((rc, said[:14]), (0, "- merge-build "))
        rc, said = self.command(os.path.join(self.dir, "absent"), self.dir)
        self.assertEqual((rc, said.count("\n- "), said[:11]), (1, 1, "- NOT READ "))

    def test_it_takes_directories_and_no_option(self) -> None:
        for args in ((), ("--all", self.dir), ("",)):
            with self.subTest(args=args), self.assertRaises(cli.Exit) as caught:
                self.command(*args)
            self.assertEqual(caught.exception.rc, 2)


if __name__ == "__main__":
    unittest.main()

"""buildhistory.py (#982): the merge build's record and what an overrun says from it. The refusal
around it is in test_prreview_mergebuild.py."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock
from dataclasses import replace
from datetime import datetime, timedelta, timezone

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.prreview import budget, buildhistory
from ludics.prreview.buildhistory import Candidate, Row, overrun_advice, passed, read, record, settle

FILE = ".github/ship-pr-merge-build"


class TheRecord(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="ludics-buildhistory-test.")
        self.was = os.environ.get("SHIP_PR_STATE_DIR")
        os.environ["SHIP_PR_STATE_DIR"] = self.dir
        self.path = os.path.join(self.dir, "merge-builds", "o--r.jsonl")

    def tearDown(self) -> None:
        if self.was is None:
            os.environ.pop("SHIP_PR_STATE_DIR", None)
        else:
            os.environ["SHIP_PR_STATE_DIR"] = self.was
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_rows_read_back_oldest_first_and_for_their_command_alone(self) -> None:
        record("o/r", "make", "passed", 7, 100)
        record("o/r", "make all", "passed", 8, 100)
        record("o/r", "make", "overran", 101, 100)
        self.assertEqual(read("o/r", "make"), [Row("passed", 7, 100), Row("overran", 101, 100)])
        self.assertEqual(read("o/other", "make"), [])

    def test_a_line_outside_the_allowlist_is_skipped(self) -> None:
        record("o/r", "make", "passed", 7, 100)
        with open(self.path, encoding="utf-8") as handle:
            row = json.loads(handle.read())
        bad = [
            "not json", "[]", "{}", "1",
            json.dumps({**row, "outcome": "failed"}),
            json.dumps({**row, "seconds": "7"}),
            json.dumps({**row, "seconds": True}),
            json.dumps({**row, "seconds": -1}),
            json.dumps({**row, "bound": 0}),
            json.dumps({**row, "at": 1}),
            "[" * 5000,
        ]
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(bad) + "\n")
        self.assertEqual(read("o/r", "make"), [Row("passed", 7, 100)])

    def test_only_the_tail_is_read_and_a_cut_line_is_dropped(self) -> None:
        for seconds in range(buildhistory.READ_BYTES // 100):
            record("o/r", "make", "passed", seconds, 100000)
        rows = read("o/r", "make")
        self.assertLess(len(rows), buildhistory.READ_BYTES // 100)
        self.assertEqual(rows[-1].seconds, buildhistory.READ_BYTES // 100 - 1)
        self.assertEqual([r.seconds for r in rows], list(range(rows[0].seconds, rows[-1].seconds + 1)))

    def test_a_directory_in_the_way_is_no_history_and_no_failure(self) -> None:
        os.makedirs(self.path)
        record("o/r", "make", "passed", 7, 100)
        self.assertEqual(read("o/r", "make"), [])

    def test_no_state_directory_and_no_repository_are_no_history(self) -> None:
        """Never a relative path: the suites' forward names no directory (budget.py), and a file
        would land in the clone the merge runs in."""
        cwd = os.getcwd()
        os.chdir(self.dir)
        try:
            os.environ[budget.ENV_BUDGET_DIR] = ""
            record("o/r", "make", "passed", 7, 100)
            self.assertEqual(read("o/r", "make"), [])
            del os.environ[budget.ENV_BUDGET_DIR]
            record("", "make", "passed", 7, 100)
            self.assertEqual(read("", "make"), [])
            self.assertEqual(os.listdir(self.dir), [])
        finally:
            os.environ.pop(budget.ENV_BUDGET_DIR, None)
            os.chdir(cwd)

    def test_the_last_fresh_row_of_a_candidate_decides_whether_it_passed(self) -> None:
        key = Candidate("h", "b", "m", "t", "main")
        log_dir = os.path.join(self.dir, "build", "attempt")
        os.makedirs(log_dir)
        status = os.path.join(log_dir, "build.status")

        def kept(text: str) -> None:
            with open(status, "w", encoding="utf-8") as handle:
                handle.write(text)

        kept("0\n")
        record("o/r", "make", "passed", 7, 100, log_dir=log_dir)
        self.assertIsNone(passed("o/r", "make", key), "a row with no candidate is no candidate's")
        record("o/r", "make", "passed", 7, 100, log_dir=log_dir, candidate=key)
        self.assertIsNone(passed("o/r", "make", key), "its retention has not completed")
        settle("o/r", "make", 7, log_dir, key)
        self.assertEqual(len(read("o/r", "make")), 2, "the timing reader skips the settling row")
        found = passed("o/r", "make", key)
        assert found is not None
        self.assertEqual((found.seconds, found.log_dir), (7, log_dir))
        self.assertIsNone(passed("o/r", "make all", key))
        self.assertIsNone(passed("o/other", "make", key))
        for field in ("head", "base_tree", "merge_bases", "tree", "base_ref"):
            self.assertIsNone(passed("o/r", "make", replace(key, **{field: "x"})), field)
        kept("1\n")
        self.assertIsNone(passed("o/r", "make", key), "its retained status does not say so")
        os.unlink(status)
        self.assertIsNone(passed("o/r", "make", key), "its evidence is gone")
        kept("0\n")
        with open(self.path, encoding="utf-8") as handle:
            good = json.loads(handle.read().splitlines()[-1])
        with open(self.path, encoding="utf-8") as handle:
            attempt = next(row for row in map(json.loads, handle) if "candidate" in row)
        now = datetime.now(timezone.utc)
        for at, stands in (
            (now - timedelta(seconds=buildhistory.REUSE_SECONDS - 60), True),
            (now - timedelta(seconds=buildhistory.REUSE_SECONDS + 60), False), (now + timedelta(hours=1), False),
            (now.replace(tzinfo=None), False),
        ):
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.writelines(json.dumps({**row, "at": at.isoformat()}) + "\n" for row in (attempt, good))
            self.assertEqual(passed("o/r", "make", key) is not None, stands, at)
        for outcome in ("failed", "overran"):
            record("o/r", "make", "passed", 7, 100, log_dir=log_dir, candidate=key)
            settle("o/r", "make", 7, log_dir, key)
            self.assertIsNotNone(passed("o/r", "make", key))
            record("o/r", "make", outcome, 7, 100, log_dir=log_dir, candidate=key)
            self.assertIsNone(passed("o/r", "make", key), "a later failure outranks the pass")
            self.assertIn(f"recorded as {outcome}", buildhistory.unresolved("o/r", "make", key) or "")
            record("o/r", "make", "unstarted", 1, 100, candidate=key)
            self.assertIn(f"recorded as {outcome}", buildhistory.unresolved("O/R", "make", key) or "", "one that never ran settles nothing")
            self.assertIsNone(buildhistory.unresolved("o/r", "make all", key), "no attempt is no failure")
            record("o/r", "make all", "unstarted", 1, 100, candidate=key)
            self.assertIsNone(buildhistory.unresolved("o/r", "make all", key), "nor is one that never ran")
            record("o/r", "make", "passed", 7, 100, log_dir=log_dir, candidate=key)
            self.assertIsNone(buildhistory.unresolved("o/r", "make", key))

    def test_refresh_pass_never_stands_for_first_build_or_clears_a_failure(self) -> None:
        key = Candidate("h", "b", "m", "t", "main")
        log_dir = os.path.join(self.dir, "build", "refresh")
        os.makedirs(log_dir)
        with open(os.path.join(log_dir, "build.status"), "w", encoding="utf-8") as handle:
            handle.write("0\n")
        # A refresh pass never stands for a first build, even if a settling row exists.
        record("o/r", "make", "passed", 7, 100, log_dir=log_dir, candidate=key, refresh=True)
        settle("o/r", "make", 7, log_dir, key)
        self.assertIsNone(passed("o/r", "make", key))
        self.assertIsNone(buildhistory.unresolved("o/r", "make", key))
        # A refresh failure still blocks merge-ref reuse, and a later refresh pass does not clear it.
        record("o/r", "make", "failed", 7, 100, log_dir=log_dir, candidate=key, refresh=True)
        self.assertIn("recorded as failed", buildhistory.unresolved("o/r", "make", key) or "")
        record("o/r", "make", "passed", 7, 100, log_dir=log_dir, candidate=key, refresh=True)
        self.assertIn("recorded as failed", buildhistory.unresolved("o/r", "make", key) or "")
        # A first-build pass resolves it and stands for reuse.
        record("o/r", "make", "passed", 7, 100, log_dir=log_dir, candidate=key)
        settle("o/r", "make", 7, log_dir, key)
        self.assertIsNone(buildhistory.unresolved("o/r", "make", key))
        self.assertIsNotNone(passed("o/r", "make", key))

    def test_no_unresolved_attempt_needs_the_whole_history(self) -> None:
        """NO UNRESOLVED ATTEMPT (#1726): an absent file, or one read to its start, and nothing less."""
        key = Candidate("h", "b", "m", "t")

        kept = os.path.join(self.dir, "kept")
        os.mkdir(kept)
        with open(os.path.join(kept, "build.status"), "w", encoding="utf-8") as handle:
            handle.write("0\n")

        def doubt() -> str:
            """Both readers that can spare a build refuse a history that is not known."""
            why = buildhistory.unresolved("o/r", "make", key) or ""
            if why:
                self.assertIsNone(passed("o/r", "make", key), why)
            return why

        self.assertEqual(doubt(), "", "no directory")
        os.makedirs(os.path.dirname(self.path))
        self.assertEqual(doubt(), "", "no file")
        record("o/r", "make all", "failed", 7, 100, candidate=key)
        self.assertEqual(doubt(), "", "another command's, read to the start")
        for line in (b"{cut", b"[]", b"{}", b'{"command": 1}', b'{"command": "\xff"}', b"\0\0"):
            with self.subTest(line):
                with open(self.path, "ab") as handle:
                    handle.write(line + b"\n")
                self.assertIn("a line of this box's build history could not be read", doubt(), "it could be an attempt's")
                record("o/r", "make", "passed", 7, 100, log_dir=kept, candidate=key)
                settle("o/r", "make", 7, kept, key)
                self.assertEqual(doubt(), "", "a later pass is found on the way")
                self.assertIsNotNone(passed("o/r", "make", key), "the control: what each doubt below withholds")
        leaf = os.path.basename(self.path)
        for names in (["O--r.jsonl", leaf], ["O--R.jsonl", "o--R.jsonl"]):
            with self.subTest(names), mock.patch.object(os, "listdir", return_value=names):
                self.assertIn("is in more than one file", doubt())
        with mock.patch.object(os, "listdir", side_effect=PermissionError(13, "Permission denied")):
            self.assertIn("Permission denied", doubt())
        self.assertIsNotNone(passed("o/r", "make", key))
        os.unlink(self.path)
        with mock.patch.object(os, "listdir", return_value=["O--R.jsonl"]):
            self.assertIn("O--R.jsonl in ", doubt(), "only another spelling, on a file system that tells them apart")
        os.mkdir(self.path)
        self.assertIn("a regular file", doubt())
        with mock.patch.dict(os.environ, {budget.ENV_BUDGET_DIR: ""}):
            self.assertEqual(doubt(), "this box keeps no build history")

    def test_a_settlement_confirms_its_own_attempt_only(self) -> None:
        """Two merges of one candidate interleave: each ``settle`` comes after its retention lock."""
        key = Candidate("h", "b", "m", "t")
        first, second = (os.path.join(self.dir, name) for name in ("first", "second"))
        for log_dir in (first, second):
            os.mkdir(log_dir)
            with open(os.path.join(log_dir, "build.status"), "w", encoding="utf-8") as handle:
                handle.write("0\n")
        with self.subTest("the first passes, the second fails, the first settles last"):
            record("o/r", "make", "passed", 7, 100, log_dir=first, candidate=key)
            record("o/r", "make", "failed", 7, 100, log_dir=second, candidate=key)
            settle("o/r", "make", 7, first, key)
            self.assertIsNone(passed("o/r", "make", key), "the later failure wins")
        with self.subTest("both pass, and only the first has settled"):
            record("o/r", "make", "passed", 7, 100, log_dir=first, candidate=key)
            record("o/r", "make", "passed", 8, 100, log_dir=second, candidate=key)
            settle("o/r", "make", 7, first, key)
            self.assertIsNone(passed("o/r", "make", key), "another attempt's settlement is not the latest's")
            settle("o/r", "make", 8, second, key)
            found = passed("o/r", "make", key)
            self.assertEqual(found.log_dir if found else None, second)
        with self.subTest("both pass, the second retires the first, the first settles last"):
            record("o/r", "make", "passed", 7, 100, log_dir=first, candidate=key)
            record("o/r", "make", "passed", 8, 100, log_dir=second, candidate=key)
            shutil.rmtree(first)
            settle("o/r", "make", 8, second, key)
            settle("o/r", "make", 7, first, key)
            found = passed("o/r", "make", key)
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual((found.seconds, found.log_dir), (8, second))
        with self.subTest("a line that does not decode could be a later attempt's"):
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write('{"at": "2026-12-\n')
            self.assertIsNone(passed("o/r", "make", key))

    def test_no_file_is_no_history(self) -> None:
        self.assertEqual(read("o/r", "make"), [])


class TheAdvice(unittest.TestCase):
    def said(self, earlier: list[Row], bound: int = 1000) -> str:
        return " ".join(overrun_advice(earlier, bound, FILE))

    def test_nothing_on_record_says_so(self) -> None:
        said = self.said([])
        self.assertIn("is unknown", " ".join(said.split()))
        self.assertNotIn("likely repeat", said)

    def test_a_pass_at_the_tight_share_likely_repeats_and_just_under_does_not(self) -> None:
        self.assertIn("will likely repeat this overrun (the slowest pass took 80% of the bound)", self.said([Row("passed", 800, 1000)]))
        said = self.said([Row("passed", 799, 1000)])
        self.assertNotIn("likely repeat", said)
        self.assertIn("out of line", said)

    def test_the_issues_case(self) -> None:
        """ahrefs/ocannl#1994's 1145 s pass, then #1735's overrun of 1200."""
        said = self.said([Row("passed", 400, 1200), Row("passed", 1145, 1200)], 1200)
        self.assertIn("2 passed, slowest 1145s, last 1145s", said)
        self.assertIn("will likely repeat this overrun (the slowest pass took 95% of the bound)", said)
        self.assertIn("do not re-run it as it stands", said)
        self.assertIn(f"raise `timeout` in {FILE}", said)

    def test_an_earlier_overrun_counts_at_this_bound_or_a_higher_one(self) -> None:
        self.assertIn("(1 earlier overrun(s))", self.said([Row("overran", 1000, 1000)]))
        self.assertIn("(1 earlier overrun(s))", self.said([Row("overran", 2000, 2000)]))

    def test_an_overrun_of_a_lower_bound_says_nothing_of_this_one(self) -> None:
        said = self.said([Row("overran", 500, 500), Row("passed", 100, 1000)])
        self.assertNotIn("likely repeat", said)
        self.assertIn("0 overran a bound of 1000s or more", said)

    def test_both_reasons_are_named(self) -> None:
        said = self.said([Row("passed", 900, 1000), Row("overran", 1000, 1000)])
        self.assertIn("(1 earlier overrun(s) and the slowest pass took 90% of the bound)", said)

    def test_only_a_lower_bounds_overruns_leave_it_unknown(self) -> None:
        said = self.said([Row("overran", 500, 500)])
        self.assertIn("No pass is on record", said)
        self.assertNotIn("likely repeat", said)


if __name__ == "__main__":
    unittest.main()

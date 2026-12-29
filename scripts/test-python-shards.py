#!/usr/bin/env python3
"""Pin module coverage, shared cuts file, shard headroom, and refusals without running package tests.

Boundary: reads python-unit's literal part list and LUDICS_TEST_WATCHDOG scalar,
pins its single-axis strategy, job name template and --shard invocation at their
checked-in indentation, and compares the expanded names with the merge-build
parser's jobs in .github/ship-pr-merge-build. Other step and job semantics
(conditions, checkout, environment) are outside the name check. The suite
also reads every non-comment line of skill-scripts.yml (refusing workflow-only
PYTHON_TEST_CUTS), scripts/python-test-cuts.txt, test_*.py paths under lib/,
and MODULE_TIMINGS in scripts/run-python-tests.py. This checks that workflow
shape, cuts-file syntax, and recorded-timing headroom, not general YAML, live
CI logs, or application test source. Synthetic lists and temp files exercise
additions, cuts-file parsing and refusals, env override vs file default,
--all orchestration, bad cuts, and headroom refusals (including the pre-#1336
4-shard plan and the pre-#1823 6-shard one); a fake clock exercises timing, load order and failure semantics.
Synthetic gh replies exercise python-timings.py without network access.
A synthetic --all log goes through the merge build's shared-red reader.
A temporary copy of the checker, report and runner probes bytecode-free importing.
"""

from collections import Counter
from collections.abc import Sequence
import contextlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

# Preflight also runs on the served checkout, whose freshness check includes ignored
# files: importing the runner must not create scripts/__pycache__ there.
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("timings", ROOT / "scripts/python-timings.py")
assert spec and spec.loader
timings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timings)
shards = timings.shards
_workflow_python_unit = timings.workflow_python_unit


def _main_over(
    known: list[str], argv: Sequence[str], *, cuts: list[str] | None = None,
) -> tuple[int, str, mock.Mock]:
    """The runner's command line over the modules ``known``, with a passing run in place of
    unittest's: its exit status, its stderr and the mock of run_modules."""
    stderr = io.StringIO()
    passed = mock.Mock(wasSuccessful=lambda: True)
    with mock.patch.object(shards, "modules", return_value=known), \
            mock.patch.object(shards, "resolve_cuts", return_value=cuts or []), \
            mock.patch.object(shards, "run_modules", return_value=passed) as ran, \
            mock.patch.object(shards, "kept_bytecode", lambda _lib: contextlib.nullcontext()), \
            mock.patch.object(sys, "path", list(sys.path)), mock.patch.dict(os.environ), \
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
        try:
            rc = shards.main(list(argv))
        except SystemExit as exited:
            assert isinstance(exited.code, int)
            rc = exited.code
    return rc, stderr.getvalue(), ran


class Timings(unittest.TestCase):
    stamp = "2026-12-20T16:12:12.1776007Z "
    names = ["t.test_a", "t.test_b", "t.test_c"]

    def setUp(self):
        self.run_info = {
            "workflowName": "skill scripts", "headBranch": "main", "event": "push", "conclusion": "success",
            "jobs": [
                {"name": "unrelated", "conclusion": "skipped"},
                {"name": "python unit tests, shard 1 of 2 (ubuntu)", "databaseId": 12, "conclusion": "success"},
                {"name": "python unit tests, shard 0 of 2 (ubuntu)", "databaseId": 11, "conclusion": "success"},
            ],
        }
        self.logs = {
            11: ("\x1b[31mnoise\x1b[0m\n--- 500.000s: t.test_a\n"
                 f"{self.stamp}Python shard 0/2: 2 modules\n"
                 f"{self.stamp}--- 70.045s: t.test_a\n"
                 f"{self.stamp}--- 50.000s: t.test_b\n"),
            12: (f"{self.stamp}Python shard 1/2: 1 modules\n"
                 f"{self.stamp}--- 3.000s: t.test_c\n"),
        }

        patch = mock.patch.object(timings, "gh", self.fake_gh)
        patch.start()
        self.addCleanup(patch.stop)

    def fake_gh(self, *args):
        if args[:2] == ("run", "list"):
            self.assertEqual(args[2:], (
                "--repo", "lukstafi/ludics", "--workflow", "skill-scripts.yml", "--branch", "main",
                "--event", "push", "--status", "success", "--limit", "3", "--json", "databaseId",
            ))
            return json.dumps([{"databaseId": i} for i in (31, 32, 33)])
        if args[:2] == ("run", "view"):
            self.seconds = {"31": "69.000", "32": "70.045", "33": "180.000"}[args[2]]
            return json.dumps(self.run_info)
        self.assertEqual(args[:2], ("api", "--allow-escape-sequences"))
        job = int(args[2].split("/")[-2])
        self.assertEqual(args[2], f"repos/lukstafi/ludics/actions/jobs/{job}/logs")
        return self.logs[job].replace("70.045", self.seconds)

    def cli(self, *args, records={"t.test_a": 5.0, "t.test_b": 50.0}):
        out = io.StringIO()
        with mock.patch.object(timings, "workflow_python_unit", return_value=([0, 1], [self.names[2]], 200)), \
                mock.patch.object(shards, "modules", return_value=self.names), \
                mock.patch.object(shards, "MODULE_TIMINGS", records), \
                contextlib.redirect_stdout(out):
            rc = timings.main(list(args))
        return rc, out.getvalue()

    def test_recent_medians_drive_both_cuts(self):
        rc, report = self.cli("--recent", "3")
        self.assertEqual(rc, 1)
        self.assertIn("Green main runs: 31 32 33", report)
        self.assertIn('    "t.test_a": 70.0,', report)
        self.assertIn("t.test_a: 5.0 -> 70.0", report)
        self.assertIn("t.test_c: new -> 3.0", report)
        self.assertNotIn("t.test_b: 50.0 ->", report)
        self.assertNotIn("\x1b", report)
        self.assertIn("Current cut FAIL", report)
        self.assertIn("planned 120.0s", report)
        self.assertIn("Suggested python-test-cuts.txt:\nt.test_b\nSuggested cut PASS", report)
        self.assertIn("shard 1/2: 53.0s", report)

    def test_explicit_runs_even_median_and_pass(self):
        self.logs[11] = self.logs[11].replace("50.000", "10.000")
        rc, report = self.cli("31", "32")
        self.assertEqual(rc, 0)
        self.assertIn("t.test_a: 5.0 -> 69.5", report)
        self.assertIn("Current cut PASS", report)

    def test_only_unknown_escape_flag_retries(self):
        old = subprocess.CalledProcessError(1, "gh", stderr="unknown flag: --allow-escape-sequences\n\nUsage:")
        with mock.patch.object(timings, "gh", side_effect=[old, self.logs[11]]) as fetch:
            self.assertEqual(timings.job_log(11), self.logs[11])
            fetch.assert_called_with("api", "repos/lukstafi/ludics/actions/jobs/11/logs")
        failed = subprocess.CalledProcessError(1, "gh", stderr="HTTP 403")
        with mock.patch.object(timings, "gh", side_effect=failed) as fetch:
            with self.assertRaises(subprocess.CalledProcessError):
                timings.job_log(11)
            fetch.assert_called_once()

    def test_run_selection_refuses_before_fetch(self):
        for args in ([], ["--recent", "0"], ["31", "--recent", "3"], ["31", "31"]):
            with self.subTest(args=args), mock.patch.object(timings, "gh", return_value="") as fetch:
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                    timings.main(args)
                self.assertEqual(error.exception.code, 2)
                fetch.assert_not_called()

    def test_reject_unusable_samples(self):
        for field, value in (("event", "pull_request"), ("headBranch", "topic"),
                             ("workflowName", "other"), ("conclusion", "failure")):
            with self.subTest(field=field), mock.patch.dict(self.run_info, {field: value}), \
                    self.assertRaisesRegex(ValueError, "push to main"):
                timings.read_run(32)
        for jobs in (self.run_info["jobs"][:-1], self.run_info["jobs"] * 2):
            with mock.patch.dict(self.run_info, jobs=jobs), self.assertRaisesRegex(ValueError, "shards"):
                timings.read_run(32)
        for before, after, error in (
            ("1 modules", "2 modules", "header"), ("3.000", "3x000", "timings"),
            ("t.test_c", "t.test_b", "duplicate timing"),
        ):
            with self.subTest(after=after), mock.patch.dict(self.logs, {12: self.logs[12].replace(before, after)}), \
                    self.assertRaisesRegex(ValueError, error):
                timings.read_run(32)

    def test_runs_with_other_modules_are_read_and_named(self):
        """--recent across an added module (t.test_c, first in run 33) and a removed one (#2192)."""
        shard, fake = self.logs[12], self.fake_gh

        def fetch(*args):
            if args[:2] == ("run", "view"):
                self.logs[12] = shard if args[2] == "33" else shard.replace("t.test_c", "t.test_old")
            return fake(*args)

        with mock.patch.object(timings, "gh", fetch):
            rc, report = self.cli("--recent", "3")
        self.assertEqual(rc, 1)
        self.assertIn("Green main runs: 31 32 33\n  31 did not run t.test_c\n  31 also ran t.test_old\n  32 did", report)
        self.assertNotIn("  33 ", report)
        self.assertIn('    "t.test_a": 70.0,\n    "t.test_b": 50.0,\n    "t.test_c": 3.0,\n}', report)

    def test_a_module_no_run_ran_keeps_its_record_or_its_charge(self):
        self.logs[11] = self.logs[11].replace("50.000", "10.000")
        self.logs[12] = self.logs[12].replace("t.test_c", "t.test_old")
        for records, printed, planned in (({"t.test_c": 9.0}, True, 9.0), ({}, False, 5.0)):
            with self.subTest(records=records):
                rc, report = self.cli("31", records=records)
                self.assertEqual((rc, '    "t.test_c": 9.0,' in report), (0, printed), report)
                self.assertIn(f"shard 1/2: {planned}s", report)

    def test_stale_names_a_record_half_the_measured_time(self):
        def lines(records, *runs):
            rc, report = self.cli(*(runs or ("32",)), "--stale", records=records)
            self.assertNotIn("MODULE_TIMINGS", report)
            return rc, [line for line in report.splitlines() if line.startswith("t.test_")]

        self.logs[11] = self.logs[11].replace("50.000", "20.000")
        right = {"t.test_a": 70.0, "t.test_b": 20.0, "t.test_c": 3.0}
        self.assertEqual(lines(right), (0, []))
        half = "t.test_a: recorded 35.0 s, takes 70.0 s in CI (median of 1)"
        self.assertEqual(lines(right | {"t.test_a": 35.0}), (3, [half]))
        self.assertEqual(lines(right | {"t.test_b": 60.0}),
                         (3, ["t.test_b: recorded 60.0 s, takes 20.0 s in CI (median of 1)"]))
        # The ratio itself counts, though 1.5 x 2.2 is a little over 3.3 in binary.
        self.assertTrue(timings.far_off(2.2, 3.3))
        # Twice a small record is, though less than that is not.
        self.logs[12] = self.logs[12].replace("3.000", "1.000")
        self.assertEqual(lines(right | {"t.test_c": 0.5}),
                         (3, ["t.test_c: recorded 0.5 s, takes 1.0 s in CI (median of 1)"]))
        self.assertEqual(lines(right | {"t.test_c": 0.6}), (0, []))
        self.logs[12] = self.logs[12].replace("1.000", "3.000")
        # A slow runner's 1.3, and a module of rounding size, are not news.
        self.assertEqual(lines(right | {"t.test_a": 53.9, "t.test_c": 2.1}), (0, []))
        # Without a record, only a module over its 5 s charge is: t.test_c takes 3 s.
        self.assertEqual(lines({"t.test_a": 70.0}),
                         (3, ["t.test_b: no record, charged 5.0 s, takes 20.0 s in CI (median of 1)"]))
        self.assertEqual(lines(right | {"t.test_a": 35.0}, "--recent", "3")[1],
                         ["t.test_a: recorded 35.0 s, takes 70.0 s in CI (median of 3)"])

    def test_runs_of_no_module_here_are_no_comparison(self):
        for job in self.logs:
            self.logs[job] = self.logs[job].replace("t.test_", "old.test_")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as error:
            self.cli("31", "--stale", records=dict.fromkeys(self.names, 1.0))
        self.assertEqual(error.exception.code, 2)
        self.assertIn("no run ran a module of this checkout", err.getvalue())

    def test_stale_names_a_cut_that_fails_at_ci_s_times(self):
        """Records each under the ratio, whose sum still takes a shard past its headroom."""
        rc, report = self.cli("32", "--stale", records={"t.test_a": 50.0, "t.test_b": 35.0, "t.test_c": 3.0})
        self.assertEqual(rc, 3)
        self.assertNotIn("recorded", report)
        self.assertIn("The current cut fails at CI's medians: insufficient shard headroom", report)

    def test_stale_puts_its_findings_before_a_bounded_list_of_other_modules(self):
        added = "".join(f"{self.stamp}--- 1.000s: old.test_{i}\n" for i in range(60))
        self.logs[12] = self.logs[12].replace("1 modules", "61 modules") + added
        rc, report = self.cli("32", "--stale", records={"t.test_a": 35.0, "t.test_b": 50.0, "t.test_c": 3.0})
        self.assertEqual(rc, 3)
        self.assertTrue(report.startswith("t.test_a: recorded 35.0 s"), report)
        self.assertTrue(report.endswith("  32 also ran old.test_0 old.test_1 old.test_10 and 57 more\n"), report)

    def test_suggestion_breaks_ties_by_next_heaviest(self):
        names = list("abcd")
        self.assertEqual(timings.suggest(names, dict(zip(names, [10, 1, 1, 3])), 3), ["b", "d"])
        self.assertEqual(timings.suggest(names, dict.fromkeys(names, 0), 4), ["b", "c", "d"])


class Shards(unittest.TestCase):
    def test_workflow_covers_every_module_once(self):
        rows, cuts, _watchdog = _workflow_python_unit()
        self.assertEqual(rows, list(range(len(rows))))
        all_modules = shards.modules(ROOT / "lib")
        selected = [module for i in rows for module in shards.select(
            all_modules, cuts, f"{i}/{len(rows)}")]
        expected = [".".join(p.relative_to(ROOT / "lib").with_suffix("").parts)
                    for p in (ROOT / "lib").rglob("test_*.py")]
        self.assertEqual(Counter(selected), Counter(expected))
        self.assertTrue(all(count == 1 for count in Counter(selected).values()))

    def test_merge_ref_jobs_match_the_workflow_shards(self):
        workflow = (ROOT / ".github/workflows/skill-scripts.yml").read_text(encoding="utf-8")
        rows, _, _ = _workflow_python_unit(workflow)
        job = timings.python_unit_job(workflow)
        index, total = "${{ strategy.job-index }}", "${{ strategy.job-total }}"
        template = f"python unit tests, shard {index} of {total} (ubuntu)"
        self.assertIn(f"    name: {template}", job.splitlines())
        self.assertIn(f'        run: scripts/py scripts/run-python-tests.py --foreign-env --shard "{index}/{total}"', job.splitlines())
        # Another axis, include or exclude would change strategy.job-total.
        self.assertIn(f"      matrix:\n        part: {rows}\n    steps:\n", job)
        expected = [["skill-scripts.yml", template.replace(index, str(i)).replace(total, str(len(rows)))]
                    for i in range(len(rows))]
        parsed = subprocess.run(
            [str(ROOT / "scripts/py"), "-c", """
import json, sys
from ludics.prreview import mergebuild
config = mergebuild.parse_config(sys.stdin.read(), mergebuild.CONFIG_FILE)
if not isinstance(config, mergebuild.BuildConfig):
    sys.exit(1)
print(json.dumps([[job.workflow, job.name] for job in config.merge_ref_jobs]))
"""], input=(ROOT / ".github/ship-pr-merge-build").read_text(encoding="utf-8"),
            stdout=subprocess.PIPE, text=True, check=True,
        )
        self.assertCountEqual(json.loads(parsed.stdout), expected, "update .github/ship-pr-merge-build with python-unit")

    def test_workflow_shards_have_headroom(self):
        rows, cuts, watchdog = _workflow_python_unit()
        all_modules = shards.modules(ROOT / "lib")
        plans = shards.check_headroom(all_modules, cuts, watchdog)
        self.assertEqual(len(plans), len(rows))
        for plan in plans:
            self.assertGreaterEqual(plan.headroom + 1e-9, shards.MIN_HEADROOM_SECONDS)
            self.assertGreaterEqual(plan.headroom + 1e-9, plan.floor)

    def test_headroom_boundary_and_refusal(self):
        # The 30 s floor itself, with no default charge to keep room for (the cases below do).
        # Exact boundary passes (100.0 * 1.7 = 170.0 -> 30.0s headroom).
        plans = shards.check_headroom(
            ["a", "b"],
            ["b"],
            200.0,
            {"a": 100.0, "b": 100.0},
            slow_scale=1.7,
            min_headroom=30.0,
            unrecorded_seconds=0.0,
        )
        self.assertEqual(len(plans), 2)
        self.assertAlmostEqual(plans[0].headroom, 30.0)

        # Exceeding by 0.1s scaled refuses and names the shard and heaviest module.
        with self.assertRaises(ValueError) as error:
            shards.check_headroom(
                ["a", "b", "c"],
                ["c"],
                200.0,
                {"a": 10.0, "b": 112.0, "c": 50.0},
                slow_scale=1.4,
                min_headroom=30.0,
                unrecorded_seconds=0.0,
            )
        message = str(error.exception)
        self.assertIn("shard 0/2", message)
        self.assertIn("b=112.0s", message)
        self.assertIn("headroom 29.2s < 30.0s", message)

    def test_old_four_shard_plan_fails_headroom(self):
        # Frozen pre-#1336 snapshot so this historical regression stays independent of live
        # module renames or future speedups while still pinning the exact failure mode.
        # Each of the three cut modules stands for its whole old shard; their values are the
        # historical range totals (not single-module timings).
        snapshot_timings = {
            "ludics.tests.test_bash_fragments": 0.8,
            "ludics.tests.test_bgrun": 1.3,
            "ludics.tests.test_checkprompts_cli": 164.1,
            "ludics.tests.test_fleetworker_board": 0.8,
            "ludics.tests.test_fleetworker_execution": 82.7,
            "ludics.tests.test_fleetworker_wave": 116.7,
            "ludics.tests.test_prreview_gate": 112.1,
        }
        snapshot_modules = sorted(snapshot_timings)
        old_cuts = [
            "ludics.tests.test_fleetworker_execution",
            "ludics.tests.test_fleetworker_wave",
            "ludics.tests.test_prreview_gate",
        ]
        with self.assertRaises(ValueError) as error:
            shards.check_headroom(snapshot_modules, old_cuts, 200.0, snapshot_timings)
        message = str(error.exception)
        self.assertIn("shard 0/4", message)
        self.assertIn("ludics.tests.test_checkprompts_cli", message)

        # Even isolated alone, a single 164.1s module breaks the 200s watchdog on a 1.4x runner.
        with self.assertRaises(ValueError) as single_error:
            shards.check_headroom(
                ["ludics.tests.test_checkprompts_cli", "ludics.tests.test_other"],
                ["ludics.tests.test_other"],
                200.0,
                {"ludics.tests.test_checkprompts_cli": 164.1, "ludics.tests.test_other": 10.0},
            )
        self.assertIn("shard 0/2", str(single_error.exception))

    def test_stale_five_shard_plan_fails_headroom(self):
        # Frozen 2026-11-29 snapshot from seven green main runs (45988470105..46306531154)
        # pinning that the pre-rebalance 5-shard plan broke headroom on shards 0, 1, and 3 (#1336).
        # The three dominant entries (test_checkprompts_cli, test_checkprompts_cli_checks,
        # test_peerplan) are single-module medians; every other key stands for the summed median
        # of its whole or partial shard range (not a single-module timing):
        # - test_bash_fragments (2.1s): shard 0 remainder (bash_fragments + bgrun + checkprompts)
        # - test_fleetworker_execution (6.3s): shard 1 remainder (claude..fleetworker_execution)
        # - test_fleetworker_farsideclose (106.4s): whole shard 2 (farsideclose..wave)
        # - test_fleetworker_waveab (9.7s): shard 3 range before test_peerplan (waveab..workers)
        # - test_prreview_body (18.4s): shard 3 range after test_peerplan (postmergecleanup..localreview)
        # - test_prreview_merge (115.7s): whole shard 4 (merge..writers)
        snapshot_timings = {
            "ludics.tests.test_bash_fragments": 2.1,
            "ludics.tests.test_checkprompts_cli": 162.9,
            "ludics.tests.test_checkprompts_cli_checks": 143.4,
            "ludics.tests.test_fleetworker_execution": 6.3,
            "ludics.tests.test_fleetworker_farsideclose": 106.4,
            "ludics.tests.test_fleetworker_waveab": 9.7,
            "ludics.tests.test_peerplan": 158.8,
            "ludics.tests.test_prreview_body": 18.4,
            "ludics.tests.test_prreview_merge": 115.7,
        }
        snapshot_modules = sorted(snapshot_timings)
        stale_cuts = [
            "ludics.tests.test_checkprompts_cli_checks",
            "ludics.tests.test_fleetworker_farsideclose",
            "ludics.tests.test_fleetworker_waveab",
            "ludics.tests.test_prreview_merge",
        ]
        with self.assertRaises(ValueError) as error:
            shards.check_headroom(snapshot_modules, stale_cuts, 200.0, snapshot_timings)
        message = str(error.exception)
        self.assertIn("shard 0/5", message)
        self.assertIn("shard 1/5", message)
        self.assertIn("shard 3/5", message)
        self.assertIn("ludics.tests.test_peerplan", message)

    def test_stale_six_shard_plan_fails_headroom(self):
        # The six shards that hit the watchdog on 2026-12-15 (#1823), frozen: each key stands for
        # its whole shard, at the sum of the medians MODULE_TIMINGS took in #1823 from twelve green
        # main runs (49618139511..49698195489). Those cuts passed on the times recorded before it.
        snapshot_timings = {
            "ludics.tests.test_bash_fragments": 136.2,
            "ludics.tests.test_claude": 146.3,
            "ludics.tests.test_fleetworker_wave": 167.4,
            "ludics.tests.test_peerplan_runs": 124.3,
            "ludics.tests.test_prreview_merge": 92.3,
            "ludics.tests.test_prreview_mergebuild": 89.4,
        }
        snapshot_modules = sorted(snapshot_timings)
        with self.assertRaises(ValueError) as error:
            shards.check_headroom(snapshot_modules, snapshot_modules[1:], 200.0, snapshot_timings)
        message = str(error.exception)
        for index in range(6):
            (self.assertIn if index < 4 else self.assertNotIn)(f"shard {index}/6", message)

    def test_headroom_charges_unrecorded_module_default(self):
        plans = shards.check_headroom(
            ["a", "new_mod"],
            [],
            200.0,
            {"a": 100.0},
            slow_scale=1.4,
            min_headroom=30.0,
            unrecorded_seconds=5.0,
        )
        self.assertAlmostEqual(plans[0].planned, 105.0)
        self.assertEqual(plans[0].unrecorded, ("new_mod",))

        with self.assertRaises(ValueError) as error:
            shards.check_headroom(
                ["a", "new_1", "new_2", "new_3"],
                [],
                200.0,
                {"a": 110.0},
                slow_scale=1.4,
                min_headroom=30.0,
                unrecorded_seconds=5.0,
            )
        self.assertIn("shard 0/1", str(error.exception))

    def test_the_first_new_module_passes_and_the_ceiling_holds(self):
        """#1632: a fully recorded shard keeps room for one default charge, so the first module added
        to it passes; every charge counts against the 170 s ceiling, so more of them refuse."""
        def check(recorded: float, new: int) -> float:
            (plan,) = shards.check_headroom(
                ["a", *(f"new_{i}" for i in range(new))], [], 200.0, {"a": recorded})
            return plan.scaled

        ceiling = 200.0 - shards.MIN_HEADROOM_SECONDS
        fullest = ceiling / shards.SLOW_RUNNER_SCALE - shards.UNRECORDED_MODULE_SECONDS
        self.assertAlmostEqual(check(fullest, 0), ceiling - 7.0)
        self.assertAlmostEqual(check(fullest, 1), ceiling)
        with self.assertRaises(ValueError) as second:
            check(fullest, 2)
        self.assertIn("headroom 23.0s < 30.0s under", str(second.exception))

        # Under the ceiling, but with no room for a new module: refused while it is fully recorded.
        with self.assertRaises(ValueError) as tight:
            check(fullest + 1.0, 0)
        self.assertIn("headroom 35.6s < 37.0s (7.0s of it for a new module) under", str(tight.exception))

        # The longest shard of the #1823 cut takes five new modules, and the sixth is past 170 s.
        self.assertLessEqual(check(92.3, 5), ceiling)
        with self.assertRaises(ValueError) as sixth:
            check(92.3, 6)
        self.assertIn("scaled x1.4 = 171.2s", str(sixth.exception))

    def test_headroom_refuses_stale_or_invalid_inputs(self):
        with self.assertRaises(ValueError) as stale:
            shards.check_headroom(["a"], [], 200.0, {"a": 1.0, "gone'x": 2.0})
        self.assertIn(shlex.quote("gone'x"), str(stale.exception))

        for bad_value in (-1.0, math.nan, math.inf, True):
            with self.subTest(bad_value=bad_value), self.assertRaises(ValueError):
                shards.check_headroom(["a"], [], 200.0, {"a": bad_value})

        for kwargs in (
            {"watchdog": 0.0},
            {"watchdog": math.inf},
            {"watchdog": True},
            {"watchdog": 200.0, "slow_scale": 0.0},
            {"watchdog": 200.0, "slow_scale": True},
            {"watchdog": 200.0, "min_headroom": -1.0},
            {"watchdog": 200.0, "min_headroom": 200.0},
            {"watchdog": 200.0, "min_headroom": False},
            {"watchdog": 200.0, "unrecorded_seconds": -0.5},
            {"watchdog": 200.0, "unrecorded_seconds": False},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                shards.check_headroom(["a"], [], timings={"a": 1.0}, **kwargs)

    def test_cli_check_headroom_exit_codes(self):
        rows, cuts, watchdog = _workflow_python_unit()
        env = {"PYTHON_TEST_CUTS": "|".join(cuts), "LUDICS_TEST_WATCHDOG": str(int(watchdog))}
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = shards.main(["--check-headroom"])
        self.assertEqual(rc, 0, stderr.getvalue())
        self.assertIn(f"shard 0/{len(rows)}:", stdout.getvalue())

        # Watchdog barely above MIN_HEADROOM_SECONDS is insufficient by construction for any
        # non-trivial shard plan, without hardcoding historical cut names.
        tight_watchdog = shards.MIN_HEADROOM_SECONDS + 1.0
        bad_env = {
            "PYTHON_TEST_CUTS": "|".join(cuts),
            "LUDICS_TEST_WATCHDOG": f"{tight_watchdog:g}",
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, bad_env, clear=False), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = shards.main(["--check-headroom"])
        self.assertEqual(rc, 1)
        self.assertIn("insufficient shard headroom", stderr.getvalue())

    def test_runner_import_leaves_no_bytecode(self):
        with tempfile.TemporaryDirectory(prefix="python-shards-") as temporary:
            scripts = Path(temporary) / "scripts"
            scripts.mkdir()
            for name in ("run-python-tests.py", "python-timings.py", "test-python-shards.py"):
                shutil.copyfile(ROOT / "scripts" / name, scripts / name)
            environment = os.environ.copy()
            environment.pop("PYTHONDONTWRITEBYTECODE", None)
            child = subprocess.run(
                [sys.executable, str(scripts / "test-python-shards.py"),
                 "Shards.test_single_shard"],
                env=environment, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(list(scripts.rglob("*.pyc")), [])

    def test_refusal_shell_quotes_module_path(self):
        with tempfile.TemporaryDirectory(prefix="python-shards-quote-") as temporary:
            path = Path(temporary) / "test_$(echo bad)'x.py"
            path.touch()
            with self.assertRaises(ValueError) as error:
                shards.modules(Path(temporary))
            self.assertIn(shlex.quote(str(path)), str(error.exception))

    def test_new_module_lands_automatically(self):
        modules = ["a", "b", "c", "d", "new"]
        self.assertEqual(shards.select(modules, ["c"], "0/2"), ["a", "b"])
        self.assertEqual(shards.select(modules, ["c"], "1/2"), ["c", "d", "new"])

    def test_lost_matrix_row_refuses(self):
        with self.assertRaises(ValueError):
            shards.select(["a", "b", "c"], ["b", "c"], "0/2")

    def test_a_shard_out_of_range_is_told_the_numbering(self):
        for shard in ("3/3", "0/2"):
            with self.subTest(shard=shard), self.assertRaises(ValueError) as caught:
                shards.select(["a", "b", "c"], ["b", "c"], shard)
            self.assertEqual(str(caught.exception), f"shard '{shard}' does not match 2 cuts:"
                                                    " shards are numbered from 0 (0/3 to 2/3)")

    def test_bad_cuts_refuse(self):
        for cuts in (["absent"], ["a"], ["c", "b"], ["b", "b"]):
            with self.subTest(cuts=cuts), self.assertRaises(ValueError):
                shards.select(["a", "b", "c"], cuts, f"0/{len(cuts) + 1}")

    def test_bad_shards_refuse(self):
        for shard in ("-1/2", "1/1", "0/0", "x/2", "0/2/3"):
            with self.subTest(shard=shard), self.assertRaises(ValueError):
                shards.select(["a", "b"], [], shard)

    def test_elapsed_preserves_loading_order_and_failure_semantics(self):
        events = []

        class Case(unittest.TestCase):
            def test_run(self):
                events.append("run")

        class FixtureCase(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                events.append("class setup")

            @classmethod
            def tearDownClass(cls):
                events.append("class teardown")

            def test_one(self):
                events.append("one")

            def test_two(self):
                events.append("two")

        class Loader(unittest.TestLoader):
            def loadTestsFromName(self, name, module=None):
                events.append("load " + name)
                if name == "fixtures":
                    return self.loadTestsFromTestCase(FixtureCase)
                if name == "missing":
                    return super().loadTestsFromName("absent_shard_fixture_module")
                if name == "passing":
                    return unittest.TestSuite([Case("test_passes")])
                return self.loadTestsFromTestCase(Case)

        output = io.StringIO()
        # Module 1 succeeds, module 2 is an import error, module 3 still runs.
        with mock.patch.object(shards.unittest, "TestLoader", Loader), \
                mock.patch.object(shards.time, "monotonic",
                                  side_effect=[10, 11.25, 20, 22.5, 30, 30.125]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            result = shards.run_modules(["fixtures", "missing", "last"])
        self.assertEqual(events, ["load fixtures", "load missing", "load last",
                                  "class setup", "one", "two", "class teardown", "run"])
        self.assertEqual(result.testsRun, 4)
        self.assertEqual(len(result.errors), 1)
        self.assertFalse(result.wasSuccessful())
        self.assertEqual(output.getvalue().splitlines(), [
            "--- 1.250s: fixtures", "--- 2.500s: missing", "--- 0.125s: last"])

        # A successful shard still reports success through the same shared result.
        with mock.patch.object(shards.unittest, "TestLoader", Loader), \
                mock.patch.object(shards.time, "monotonic", side_effect=[1, 1.5]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(shards.run_modules(["last"]).wasSuccessful())

    def test_run_modules_prints_its_failing_test_summary(self):
        """#1536: a run is delimited on unittest's stream, under a fresh token, and ends with its
        failing tests, sorted, each with its exception's class and its id as unittest reported it,
        on one line; a passing run ends with none."""

        class Err(Exception):
            pass

        class Case(unittest.TestCase):
            def test_fails(self):
                self.fail("no")

            def test_errs(self):
                raise Err("no")

            def test_sub(self):
                for case in ("a", "b\nc"):
                    with self.subTest(case=case):
                        self.assertEqual(case, "a")

            def test_reused(self):
                # One list for two subtests: the failing one is named as it was when it failed.
                case = ["first"]
                with self.subTest(case=case):
                    self.fail("first")
                case[0] = "second"
                with self.subTest(case=case):
                    pass

            @unittest.expectedFailure
            def test_unexpected(self):
                pass

            def test_passes(self):
                pass

        class Loader(unittest.TestLoader):
            def loadTestsFromName(self, name, module=None):
                if name == "missing":
                    return super().loadTestsFromName("absent_shard_fixture_module")
                if name == "passing":
                    return unittest.TestSuite([Case("test_passes")])
                return self.loadTestsFromTestCase(Case)

        def run(names):
            stderr = io.StringIO()
            with mock.patch.object(shards.unittest, "TestLoader", Loader), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                result = shards.run_modules(names)
            lines = stderr.getvalue().splitlines()
            self.assertEqual(lines[0], "", "the begin line starts after a newline")
            begins = re.fullmatch(r"(run-python-tests\.py: unittest run [0-9a-f]{16} )begins", lines[1])
            self.assertIsNotNone(begins, lines[1])
            return result, lines, begins[1]

        result, lines, mark = run(["case", "missing"])
        self.assertFalse(result.wasSuccessful())
        case = f"{__name__}.Shards.test_run_modules_prints_its_failing_test_summary.<locals>.Case"
        err = f"{__name__}.Shards.test_run_modules_prints_its_failing_test_summary.<locals>.Err"
        self.assertEqual(lines[-8:], [
            "",
            f"{mark}failing test: ERROR ImportError unittest.loader._FailedTest.absent_shard_fixture_module",
            f"{mark}failing test: ERROR {err} {case}.test_errs",
            f"{mark}failing test: FAIL AssertionError {case}.test_fails",
            f"{mark}failing test: FAIL AssertionError {case}.test_reused (case=['first'])",
            f"{mark}failing test: FAIL AssertionError {case}.test_sub (case='b\\\\nc')",
            f"{mark}failing test: UNEXPECTED-SUCCESS - {case}.test_unexpected",
            f"{mark}ends: 6 failing",
        ])

        result, lines, again = run(["passing"])
        self.assertTrue(result.wasSuccessful())
        self.assertNotEqual(again, mark, "each run has its own token")
        self.assertEqual(lines[-2:], ["", f"{again}ends: 0 failing"])
        self.assertFalse(any("failing test:" in line for line in lines))
        self.assertEqual(shards._one_line("a\\b c\x1c"), "a\\\\b\\u2028c\\x1c")
        for argv in (["--token", "0123456789abcdef", "--all"], ["--token", "0123456789ABCDEF", "--modules", "m"],
                     ["--token", "0123", "--modules", "m"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as exited:
                shards.main(argv)
            self.assertEqual(exited.exception.code, 2)
        with mock.patch.object(shards.unittest, "TestLoader", Loader), \
                mock.patch.object(shards, "modules", side_effect=ValueError("--all's child read lib/ again")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as given:
            self.assertEqual(shards.main(["--token", "0123456789abcdef", "--modules", "passing"]), 0)
        self.assertIn("run-python-tests.py: unittest run 0123456789abcdef ends: 0 failing", given.getvalue())

    def test_a_shard_run_alone_prints_one_header_spelling_and_no_token(self):
        """#1536: --shard 0/02 is shard 0/2; its header names no run (no exit record follows it)."""
        stdout = io.StringIO()
        with mock.patch.object(shards, "modules", return_value=["a", "b"]), \
                mock.patch.object(shards, "resolve_cuts", return_value=["b"]), \
                mock.patch.object(shards, "run_modules", return_value=mock.Mock(wasSuccessful=lambda: True)) as run, \
                contextlib.redirect_stdout(stdout):
            self.assertEqual(shards.main(["--shard", "0/02"]), 0)
        self.assertEqual(stdout.getvalue(), "\nPython shard 0/2: 1 modules\n")
        run.assert_called_once_with(["a"])

    def test_a_repeated_shard_refuses_and_a_single_one_runs(self):
        """post-1-task-7 (from PR #1816): argparse kept the last --shard alone, so the earlier
        ones were dropped and the run exited 0."""
        def run(*argv: str) -> tuple[int, str, mock.Mock]:
            return _main_over(["a", "b"], argv, cuts=["b"])

        for argv in (
            ["--shard", "0/2", "--shard", "1/2"],
            ["--shard", "1/2", "--shard", "1/2"],
            ["--shard", "0/2", "--shard", "1/2", "--list"],
        ):
            with self.subTest(argv=argv):
                rc, stderr, ran = run(*argv)
                self.assertEqual(rc, 2, stderr)
                self.assertIn("--shard given 2 times: a run is one shard under one watchdog; --all runs every shard", stderr)
                ran.assert_not_called()
        rc, stderr, ran = run("--shard", "1/2")
        self.assertEqual(rc, 0, stderr)
        ran.assert_called_once_with(["b"])

    def test_records_start_on_a_line_of_their_own(self):
        """#1536: a child that writes with no final newline as it starts and exits leaves its text on
        lines of its own, and every --all record, the begin line and the summary are whole lines."""
        with tempfile.TemporaryDirectory(prefix="python-shards-records-") as temporary:
            root = Path(temporary)
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/run-python-tests.py", root / "scripts")
            (root / "lib" / "fx").mkdir(parents=True)
            (root / "lib" / "fx" / "__init__.py").write_text("", encoding="utf-8")
            for name in ("a", "b"):
                (root / "lib" / "fx" / f"test_{name}.py").write_text(
                    f"import unittest\nclass T(unittest.TestCase):\n    def test_{name}(self):\n"
                    f"        {'self.fail()' if name == 'a' else 'pass'}\n", encoding="utf-8")
            (root / "site").mkdir()
            (root / "site" / "sitecustomize.py").write_text(
                "import atexit, sys\nsys.stdout.write('banner')\nsys.stdout.flush()\n"
                "atexit.register(lambda: (sys.stdout.write('cleanup'), sys.stdout.flush()))\n", encoding="utf-8")
            log = root / "log"
            with log.open("wb") as handle:
                rc = subprocess.run(
                    [sys.executable, "-B", str(root / "scripts/run-python-tests.py"), "--all"],
                    stdout=handle, stderr=subprocess.STDOUT, check=False,
                    env={**os.environ, "PYTHONPATH": str(root / "site"), "PYTHON_TEST_CUTS": "fx.test_b"},
                ).returncode
            lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(rc, 1, lines)
        token = r"[0-9a-f]{16}"
        for pattern in (
            rf"Python shard 0/2: 1 modules, run {token}", rf"run-python-tests\.py: unittest run {token} ends: 1 failing",
            rf"run-python-tests\.py: shard 0/2 failed \(exit 1\), run {token}", rf"Python shard 1/2: 1 modules, run {token}",
            rf"run-python-tests\.py: unittest run {token} ends: 0 failing",
            r"run-python-tests\.py: 1 of 2 shards failed \([0-9]+\.[0-9]s\): 0/2 \(exit 1\)",
        ):
            self.assertEqual(sum(1 for line in lines if re.fullmatch(pattern, line)), 1, (pattern, lines))
        self.assertEqual(sum(1 for line in lines if re.fullmatch(rf"run-python-tests\.py: unittest run {token} begins", line)), 2)
        self.assertEqual(lines.count("banner"), 3, lines)  # the parent and two children, each a line
        self.assertEqual(lines.count("cleanup"), 3, lines)  # the children's before the parent's records, and the parent's

        # Use the package's interpreter even when the guard itself runs under an older python3.
        parsed = subprocess.run(
            [str(ROOT / "scripts/py"), "-c", """
import json, sys
from ludics.prreview import mergebuild
runs = mergebuild._runner_scopes(sys.stdin.read().splitlines())
print(json.dumps([runs.closed, runs.stray, list(runs.failing.elements()),
                  [line for scope, line in runs.literal().elements() if scope == 'shard']]))
"""], input="\n".join(lines), capture_output=True, text=True, check=True,
        )
        failure = "FAIL AssertionError fx.test_a.T.test_a"
        self.assertEqual(json.loads(parsed.stdout), [
            2, [], [["unittest", failure]], [f"run-python-tests.py: shard 0/2 failed (exit 1): {failure}"],
        ])

    def test_what_the_last_fixture_prints_lands_inside_the_run(self):
        """#1536: stdout to a file is block-buffered, and the last module's teardown runs after
        the last module's timing line: it is flushed before the summary, on a line of its own
        even when it ends with no newline."""
        with tempfile.TemporaryDirectory(prefix="python-shards-flush-") as temporary:
            root = Path(temporary)
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/run-python-tests.py", root / "scripts")
            (root / "lib").mkdir()
            (root / "lib" / "test_flushfx.py").write_text(
                "import sys, unittest\n"
                "def tearDownModule():\n    sys.stdout.write('teardown words')\n"
                "class T(unittest.TestCase):\n    def test_a(self):\n        self.fail('x')\n",
                encoding="utf-8",
            )
            log = root / "log"
            with log.open("wb") as handle:
                rc = subprocess.run(
                    [sys.executable, "-B", str(root / "scripts/run-python-tests.py"), "--modules", "test_flushfx"],
                    stdout=handle, stderr=subprocess.STDOUT, check=False,
                ).returncode
            lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(rc, 1, lines)
        self.assertEqual(lines[-3][:len("teardown words")], "teardown words", lines)
        self.assertRegex(lines[-2], r"^run-python-tests\.py: unittest run [0-9a-f]{16} failing test: FAIL AssertionError test_flushfx\.T\.test_a$")
        self.assertRegex(lines[-1], r"^run-python-tests\.py: unittest run [0-9a-f]{16} ends: 1 failing$")

    def test_foreign_env_plants_every_forwarded_name_and_a_linked_tmpdir(self):
        """#2035: the names are transport.FORWARDED's, one added later included, --all hands the
        flag to its children, and a run without it leaves the environment as it was. #2338: so are
        the names it unsets identity.IDENTITY's."""
        with tempfile.TemporaryDirectory(prefix="python-shards-foreign-") as temporary:
            root = Path(temporary).resolve()
            (root / "tmp").mkdir()
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/run-python-tests.py", root / "scripts")
            package = root / "lib" / "ludics" / "fleetworker"
            package.mkdir(parents=True)
            (package.parent / "__init__.py").write_text("", encoding="utf-8")
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "config.py").write_text(
                "REGISTRY_PIN = 'FX_PIN'\ndef registry_pin(*where):\n    return ' '.join(where)\n", encoding="utf-8")
            (package / "transport.py").write_text(
                "FORWARDED = ('FLEET_BOX_GPU_TOKENS', 'FLEET_ADDED_LATER')\n", encoding="utf-8")
            (package / "identity.py").write_text("IDENTITY = (('FX_SESSION', 'fx-'), ('FX_UNSET', ''))\n", encoding="utf-8")
            (root / "lib" / "test_seen.py").write_text(
                "import json, os, tempfile, unittest\nclass T(unittest.TestCase):\n    def test_seen(self):\n"
                "        t = tempfile.gettempdir()\n"
                "        print('SEEN ' + json.dumps([os.environ.get(n) for n in ('FLEET_BOX_GPU_TOKENS',\n"
                "            'FLEET_ADDED_LATER', 'FX_PIN', 'FX_SESSION')] + [os.environ['TMPDIR'], t, os.path.realpath(t),\n"
                "            [n for n in os.listdir(t) if not n.startswith('ludics-tests-bytecode.')]]))\n",
                encoding="utf-8")

            def seen(*argv: str):
                done = subprocess.run(
                    [sys.executable, "-B", str(root / "scripts/run-python-tests.py"), *argv],
                    capture_output=True, text=True, check=False,
                    env={**{k: v for k, v in os.environ.items() if not k.startswith("FLEET_")},
                         "PYTHON_TEST_CUTS": "", "TMPDIR": str(root / "tmp"), "FX_SESSION": "borrowed"})
                self.assertEqual(done.returncode, 0, done.stderr)
                rows = re.findall(r"^SEEN (.*)$", done.stdout + done.stderr, re.M)
                self.assertEqual(len(rows), 1, done.stderr)
                return json.loads(rows[0])

            for argv in (["--shard", "0/1"], ["--all"], ["--modules", "test_seen"]):
                with self.subTest(argv=argv):
                    *settings, tmpdir, used, real, inside = seen(*argv, "--foreign-env")
                    box = shards.FOREIGN_BOX
                    self.assertEqual(settings, [f"{box}=1", box, f"{box} /{box}", None])
                    self.assertEqual((used, inside), (tmpdir, []))
                    self.assertNotEqual(used, real)
                    self.assertEqual(Path(real).parents[1], root / "tmp")
                    self.assertEqual(os.listdir(root / "tmp"), [])  # removed with the run
                    plain = str(root / "tmp")
                    self.assertEqual(seen(*argv), [None, None, None, "borrowed", plain, plain, plain, []])

        for argv in (["--shard", "0/1", "--list"], ["--print-jobs"], ["--check-headroom", "--watchdog", "200"]):
            with self.subTest(argv=argv):
                rc, stderr, ran = _main_over(["a"], [*argv, "--foreign-env"])
                self.assertEqual(rc, 2, stderr)
                self.assertIn("--foreign-env requires a run", stderr)
                ran.assert_not_called()

    def test_a_test_that_borrows_the_callers_identity_is_red_under_foreign_env(self):
        """#2338: such a test passed from a coordinator's session and was red first in CI, which has
        none. The package is the real one, and each variable it reads an identity from is set."""
        with tempfile.TemporaryDirectory(prefix="python-shards-borrow-") as temporary:
            root = Path(temporary).resolve()
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/run-python-tests.py", root / "scripts")
            shutil.copytree(ROOT / "lib/ludics", root / "lib/ludics", ignore=shutil.ignore_patterns("tests", "__pycache__"))
            (root / "lib" / "test_borrows.py").write_text(
                "import os, unittest\nfrom ludics.fleetworker import config, identity\n"
                "class T(unittest.TestCase):\n    def test_borrows(self):\n"
                "        identity.check_identity(config.load_config('fleet-worker.sh', os.environ))\n",
                encoding="utf-8")
            names = subprocess.run(
                [str(ROOT / "scripts/py"), "-c",
                 "from ludics.fleetworker.identity import IDENTITY; print(*(name for name, _ in IDENTITY))"],
                capture_output=True, text=True, check=True).stdout.split()
            self.assertIn("FLEET_COORDINATOR", names)
            for argv in (["--modules", "test_borrows"], ["--all"]):
                for flag, rc in (([], 0), (["--foreign-env"], 1)):
                    with self.subTest(argv=argv, flag=flag):
                        done = subprocess.run(
                            [str(ROOT / "scripts/py"), str(root / "scripts/run-python-tests.py"), *argv, *flag],
                            capture_output=True, text=True, check=False,
                            env={**os.environ, **dict.fromkeys(names, "borrowed"), "PYTHON_TEST_CUTS": ""})
                        self.assertEqual(done.returncode, rc, done.stderr)
                        self.assertEqual("no coordinator identity: " in done.stderr, bool(flag), done.stderr)

    def test_a_run_gives_what_its_tests_start_compiled_modules_that_an_edit_outdates(self):
        """#2276: a -B start under each kind of run reads the package's module and the standard library's
        from the run's directory, runs an edit that keeps the source's size and time, and finds the
        directory gone afterwards. The module's import fails in the fill, which holds it to its source all the same.
        The temp directory's own path holds both modules' names, which is no hit of either."""
        with tempfile.TemporaryDirectory(prefix="python-shards-kept-") as temporary:
            root = Path(temporary).resolve()
            package = root / "lib" / "ludics"
            package.mkdir(parents=True)
            tmp = root / "probe" / "json"
            tmp.mkdir(parents=True)
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/run-python-tests.py", root / "scripts")
            (package / "__init__.py").write_text("", encoding="utf-8")
            probe = package / "probe.py"  # its import fails in the fill, where no test of it runs
            (root / "lib" / "test_seen.py").write_text(
                "import json, os, subprocess, sys, unittest\nfrom pathlib import Path\n"
                f"PROBE = Path({str(probe)!r})\n"
                "def start():\n"
                "    say = 'import ludics.probe, json; print(json.dumps([[m.__spec__.cached, m.__spec__.origin] for m in (ludics.probe, json)]))'\n"
                "    done = subprocess.run([sys.executable, '-B', '-v', '-c', say], capture_output=True,\n"
                f"        text=True, check=True, env={{**os.environ, 'PROBED': '1', 'PYTHONPATH': {str(root / 'lib')!r}}})\n"
                "    said, modules = done.stdout.splitlines()\n"
                "    return [said, *(cached.startswith(os.environ['PYTHONPYCACHEPREFIX'] + os.sep)\n"
                "                    and f'# {cached} matches {origin}\\n' in done.stderr for cached, origin in json.loads(modules))]\n"
                "class T(unittest.TestCase):\n    def test_seen(self):\n"
                "        first, was = start(), PROBE.stat()\n"
                "        PROBE.write_text(PROBE.read_text().replace('one', 'two'))\n"
                "        os.utime(PROBE, ns=(was.st_atime_ns, was.st_mtime_ns))\n"
                "        print('SEEN ' + json.dumps([first, start(), os.environ['PYTHONPYCACHEPREFIX']]))\n",
                encoding="utf-8")
            for argv in (["--shard", "0/1"], ["--all"], ["--modules", "test_seen"]):
                with self.subTest(argv=argv):
                    probe.write_text("import json, os\nif 'PROBED' not in os.environ: raise KeyError\nprint('one')\n", encoding="utf-8")
                    done = subprocess.run(
                        [sys.executable, "-B", str(root / "scripts/run-python-tests.py"), *argv],
                        capture_output=True, text=True, check=False,
                        env={**os.environ, "PYTHON_TEST_CUTS": "", "TMPDIR": str(tmp)})
                    self.assertEqual(done.returncode, 0, done.stderr)
                    rows = re.findall(r"^SEEN (.*)$", done.stdout + done.stderr, re.M)
                    self.assertEqual(len(rows), 1, done.stderr)
                    before, after, kept = json.loads(rows[0])
                    self.assertEqual((before, after), (["one", True, True], ["two", False, True]))
                    self.assertEqual(Path(kept).parent, tmp)
                    self.assertEqual(os.listdir(tmp), [])
                    self.assertEqual(list(package.rglob("__pycache__")), [])

    def test_a_fill_that_fails_or_stalls_leaves_a_run_without_compiled_modules(self):
        with tempfile.TemporaryDirectory(prefix="python-shards-fill-") as temporary:
            lib = Path(temporary)
            (lib / "ludics").mkdir()
            (lib / "ludics" / "__init__.py").write_text("", encoding="utf-8")
            # No room for a .pyc by hash, where an import would still have found some for its own.
            full = "import py_compile\ndef full(*_, **__): raise OSError(28, 'full')\npy_compile.compile = full\n"
            real = shards.FILL_BYTECODE
            for code, bound, used in ((real, 60, True), (full + real, 60, False), ("raise SystemExit(1)", 60, False),
                                      ("import time; time.sleep(60)", 0.5, False)):
                with self.subTest(code), mock.patch.object(shards, "FILL_BYTECODE", code), \
                        mock.patch.object(shards, "FILL_SECONDS", bound), mock.patch.dict(os.environ):
                    os.environ.pop("PYTHONPYCACHEPREFIX", None)
                    with shards.kept_bytecode(lib):
                        self.assertEqual("PYTHONPYCACHEPREFIX" in os.environ, used)

    def test_a_bad_cut_refuses_all_before_the_fill(self):
        with mock.patch.object(shards, "kept_bytecode", side_effect=AssertionError("filled")), \
                mock.patch.object(shards, "resolve_cuts", return_value=["ludics.tests.test_no_such_module"]), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(shards.main(["--all"]), 1)

    def test_a_temp_directory_inside_a_checkout_is_refused(self):
        """#2117: one line naming both directories, exit 2, nothing loaded; a linked worktree's .git
        file and a link into the checkout count, and what runs no test is not asked."""
        def named(path: Path) -> str:
            return shards._one_line(shlex.quote(str(path)))

        # What the runner escapes, here in every path as a caller's TMPDIR may have it.
        with tempfile.TemporaryDirectory(prefix="python-shards-checkout-\\ \n") as temporary:
            root = Path(temporary).resolve()
            for name in ("clone/.git", "clone/a/b", "linked/tmp", "outside"):
                (root / name).mkdir(parents=True)
            (root / "linked" / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
            (root / "link").symlink_to(root / "clone" / "a")
            for used, checkout, kind in (("clone", "clone", "a directory"), ("clone/a/b", "clone", "a directory"),
                                         ("linked/tmp", "linked", "a file"), ("link", "clone", "a directory")):
                for argv in (["--shard", "0/1"], ["--all"], ["--modules", "test_a"], ["--foreign-env", "--shard", "0/1"]):
                    with self.subTest(used=used, argv=argv), mock.patch.object(tempfile, "tempdir", str(root / used)):
                        rc, stderr, ran = _main_over(["test_a"], argv)
                        self.assertEqual(rc, 2, stderr)
                        head, tail = (
                            f"run-python-tests.py: the temp directory {named(root / used)} is inside the checkout "
                            f"{named(root / checkout)} (its .git: {kind}, owner ",
                            "): set TMPDIR to a directory outside every checkout. No test ran\n")
                        self.assertEqual((stderr[:len(head)], stderr[-len(tail):]), (head, tail))
                        self.assertRegex(stderr[len(head):-len(tail)], r"\A[^,]+, last changed 0:\d\d:\d\d ago\Z")
                        # Counted apart from the escape the expected message shares with the runner.
                        self.assertEqual((stderr.count("\n"), stderr[-1]), (1, "\n"), stderr)
                        ran.assert_not_called()
            for used, argv in (("outside", ["--modules", "test_a"]), ("clone", ["--shard", "0/1", "--list"]),
                               ("clone", ["--print-jobs"])):
                with self.subTest(used=used, argv=argv), mock.patch.object(tempfile, "tempdir", str(root / used)):
                    rc, stderr, _ = _main_over(["test_a"], argv)
                    self.assertEqual((rc, stderr), (0, ""))

    def test_the_refusal_says_what_the_git_entry_was_even_once_it_is_gone(self):
        """#2338: kind, owner and age come from the look that found the entry, no link followed."""
        with tempfile.TemporaryDirectory(prefix="python-shards-entry-") as temporary:
            root = Path(temporary).resolve()
            entry = root / ".git"
            made = {
                "a directory": entry.mkdir,
                "a file": entry.touch,
                "a link": lambda: entry.symlink_to("nowhere"),
                "neither a directory, a file nor a link": lambda: os.mkfifo(entry),
            }
            for kind, make in made.items():
                with self.subTest(kind=kind):
                    make()
                    os.utime(entry, (0, 0), follow_symlinks=False)  # as a copy may keep it: not the age
                    found = shards.checkout_around(str(root))
                    assert found is not None
                    checkout, seen = found
                    self.assertEqual(checkout, root)
                    with mock.patch.object(shards.time, "time", return_value=seen.st_ctime + 90061), \
                            mock.patch("pwd.getpwuid", return_value=mock.Mock(pw_name="ann")) as named:
                        said = f"{kind}, owner ann, last changed 1 day, 1:01:01 ago"
                        self.assertEqual(shards.entry_words(entry, seen), said)
                        named.assert_called_with(os.getuid())
                        with mock.patch("pwd.getpwuid", side_effect=KeyError):
                            self.assertIn(f", owner uid {os.getuid()}, ", shards.entry_words(entry, seen))
                        if kind == "a directory":
                            entry.rmdir()
                        else:
                            entry.unlink()
                        self.assertEqual(shards.entry_words(entry, seen), said + ", gone since")

            # Gone between the look and the line: refused all the same.
            def passing(directory: str):
                entry.mkdir()
                try:
                    return real(directory)
                finally:
                    entry.rmdir()

            real = shards.checkout_around
            with mock.patch.object(tempfile, "tempdir", str(root)), mock.patch.object(shards, "checkout_around", passing):
                rc, stderr, ran = _main_over(["test_a"], ["--modules", "test_a"])
            self.assertEqual(rc, 2, stderr)
            self.assertRegex(stderr, r"\(its \.git: a directory, owner [^,]+, last changed 0:00:\d\d ago, gone since\): set TMPDIR ")
            ran.assert_not_called()

    def test_modules_names_resolve_or_refuse_before_loading(self):
        """#1733: a bare name runs as its one module; an unknown one exits 2 with nothing loaded,
        where each was unittest's _FailedTest ImportError, exit 1."""
        known = ["ludics.other.test_twice", "ludics.tests.test_a", "ludics.tests.test_top", "ludics.tests.test_twice",
                 "test_only", "test_top"]

        def run(*names: str) -> tuple[int, str, mock.Mock]:
            return run_argv("--modules", *names)

        def run_argv(*argv: str) -> tuple[int, str, mock.Mock]:
            return _main_over(known, argv)

        for name, full in (
            ("ludics.tests.test_a", "ludics.tests.test_a"),
            ("test_a", "ludics.tests.test_a"),
            ("test_a.Case.test_one", "ludics.tests.test_a.Case.test_one"),
            ("ludics.tests.test_twice.Case", "ludics.tests.test_twice.Case"),
            ("ludics.tests.test_top", "ludics.tests.test_top"),
            ("test_only.Case", "test_only.Case"),
        ):
            with self.subTest(name=name):
                rc, stderr, ran = run("ludics.other.test_twice", name)
                self.assertEqual(rc, 0, stderr)
                ran.assert_called_once_with(["ludics.other.test_twice", full], None)
        for name, words in (
            ("test_absent", "no such test module beneath lib/: test_absent "),
            ("ludics.tests.test_absent", "no such test module beneath lib/: ludics.tests.test_absent "),
            ("ludics.tests", "no such test module beneath lib/: ludics.tests "),
            ("tests.test_a", "no such test module beneath lib/: tests.test_a "),
            ("test_a.Case.test_one.extra", "more than .Class.test_method after the module: test_a.Case.test_one.extra"),
            ("ludics.tests.test_a.Case.test_one.extra", "more than .Class.test_method after the module: ludics.tests.test_a."),
            ("test_twice", "ambiguous module name: test_twice (one of ludics.other.test_twice, ludics.tests.test_twice)"),
            ("test_top", "ambiguous module name: test_top (one of ludics.tests.test_top, test_top)"),
            ("test_top.Case", "ambiguous module name: test_top.Case (one of ludics.tests.test_top, test_top)"),
            ("lib/ludics/tests/test_a.py", "invalid module name: lib/ludics/tests/test_a.py"),
            ("", "invalid module name: ''"),
        ):
            with self.subTest(name=name):
                rc, stderr, ran = run("ludics.tests.test_a", name)
                self.assertEqual(rc, 2, stderr)
                self.assertIn(words, stderr)
                ran.assert_not_called()
        # A repeated --modules adds to the earlier names: none is dropped unchecked or unrun.
        rc, stderr, ran = run_argv("--modules", "test_a", "--modules", "test_only", "ludics.tests.test_top")
        self.assertEqual(rc, 0, stderr)
        ran.assert_called_once_with(["ludics.tests.test_a", "test_only", "ludics.tests.test_top"], None)
        rc, stderr, ran = run_argv("--modules", "test_absent", "--modules", "test_a")
        self.assertEqual(rc, 2, stderr)
        self.assertIn("no such test module beneath lib/: test_absent ", stderr)
        ran.assert_not_called()

    def test_single_shard(self):
        self.assertEqual(shards.select(["a", "b"], [], "0/1"), ["a", "b"])

    def test_cuts_file_parsing_and_refusals(self):
        with tempfile.TemporaryDirectory(prefix="python-cuts-") as temporary:
            cuts_path = Path(temporary) / "cuts.txt"
            cuts_path.write_bytes(
                b"# leading comment\r\n"
                b"   # indented comment\r\n"
                b"\r\n"
                b"  ludics.tests.test_a  \r\n"
                b"ludics.tests.test_b\n"
            )
            self.assertEqual(
                shards.load_cuts(cuts_path),
                ["ludics.tests.test_a", "ludics.tests.test_b"],
            )

            missing = Path(temporary) / "missing'cuts.txt"
            with self.assertRaises(ValueError) as missing_err:
                shards.load_cuts(missing)
            self.assertIn(shlex.quote(str(missing)), str(missing_err.exception))

            for bad_line in (
                "ludics.tests.test_a # inline comment",
                "ludics.tests.test_a|ludics.tests.test_b",
                "ludics.tests.test_a ludics.tests.test_b",
                "ludics..test_a",
                "123.bad",
            ):
                with self.subTest(bad_line=bad_line):
                    cuts_path.write_text(f"# header\n{bad_line}\n", encoding="utf-8")
                    with self.assertRaises(ValueError) as bad_err:
                        shards.load_cuts(cuts_path)
                    message = str(bad_err.exception)
                    self.assertIn(":2:", message)
                    self.assertIn(shlex.quote(bad_line), message)

            bad_bytes = Path(temporary) / "bad-utf8.txt"
            bad_bytes.write_bytes(b"\xff\xfe\n")
            with self.assertRaises(ValueError) as utf8_err:
                shards.load_cuts(bad_bytes)
            self.assertIn(shlex.quote(str(bad_bytes)), str(utf8_err.exception))

    def test_resolve_cuts_defaults_to_file_and_honors_env_override(self):
        with tempfile.TemporaryDirectory(prefix="python-resolve-") as temporary:
            cuts_path = Path(temporary) / "cuts.txt"
            cuts_path.write_text("mod.b\nmod.d\n", encoding="utf-8")
            self.assertEqual(shards.resolve_cuts(cuts_path, env={}), ["mod.b", "mod.d"])
            self.assertEqual(
                shards.resolve_cuts(cuts_path, env={"PYTHON_TEST_CUTS": "mod.c"}),
                ["mod.c"],
            )
            self.assertEqual(
                shards.resolve_cuts(cuts_path, env={"PYTHON_TEST_CUTS": ""}),
                [],
            )

    def test_cli_works_without_python_test_cuts_env(self):
        rows, cuts, watchdog = _workflow_python_unit()
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHON_TEST_CUTS"}
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, clean_env, clear=True), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = shards.main(["--shard", f"0/{len(rows)}", "--list"])
        self.assertEqual(rc, 0, stderr.getvalue())
        listed = stdout.getvalue().splitlines()
        self.assertEqual(listed, shards.select(shards.modules(ROOT / "lib"), cuts, f"0/{len(rows)}"))

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, clean_env, clear=True), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = shards.main(["--check-headroom", "--watchdog", f"{watchdog:g}"])
        self.assertEqual(rc, 0, stderr.getvalue())
        self.assertIn(f"shard 0/{len(rows)}:", stdout.getvalue())

    def test_workflow_forbids_env_python_test_cuts(self):
        base = (ROOT / ".github/workflows/skill-scripts.yml").read_text(encoding="utf-8")
        with_top_env = base.replace(
            "\njobs:\n",
            "\nenv:\n  PYTHON_TEST_CUTS: ludics.tests.test_a\n\njobs:\n",
            1,
        )
        self.assertNotEqual(base, with_top_env)
        with self.assertRaises(ValueError) as top_err:
            _workflow_python_unit(with_top_env)
        self.assertIn("scripts/python-test-cuts.txt", str(top_err.exception))

        with_env = base.replace(
            "\n  python-unit:\n",
            "\n  python-unit:\n    env:\n      PYTHON_TEST_CUTS: ludics.tests.test_a\n",
            1,
        )
        self.assertNotEqual(base, with_env)
        with self.assertRaises(ValueError) as env_err:
            _workflow_python_unit(with_env)
        self.assertIn("scripts/python-test-cuts.txt", str(env_err.exception))

        with_inline = base.replace(
            '        run: scripts/py scripts/run-python-tests.py --foreign-env --shard "${{ strategy.job-index }}/${{ strategy.job-total }}"',
            '        run: PYTHON_TEST_CUTS=a scripts/py scripts/run-python-tests.py --foreign-env --shard "${{ strategy.job-index }}/${{ strategy.job-total }}"',
            1,
        )
        self.assertNotEqual(base, with_inline)
        with self.assertRaises(ValueError) as inline_err:
            _workflow_python_unit(with_inline)
        self.assertIn("scripts/python-test-cuts.txt", str(inline_err.exception))

        with_github_env = base.replace(
            '        run: scripts/py scripts/run-python-tests.py --foreign-env --shard "${{ strategy.job-index }}/${{ strategy.job-total }}"',
            "        run: |\n"
            "          echo 'PYTHON_TEST_CUTS=ludics.tests.test_a' >> \"$GITHUB_ENV\"\n"
            '          scripts/py scripts/run-python-tests.py --foreign-env --shard "${{ strategy.job-index }}/${{ strategy.job-total }}"',
            1,
        )
        self.assertNotEqual(base, with_github_env)
        with self.assertRaises(ValueError) as gh_env_err:
            _workflow_python_unit(with_github_env)
        self.assertIn("scripts/python-test-cuts.txt", str(gh_env_err.exception))

    def test_print_jobs(self):
        jobs = io.StringIO()
        with contextlib.redirect_stdout(jobs):
            self.assertEqual(shards.main(["--print-jobs"]), 0)
        self.assertEqual(jobs.getvalue(), f"{shards.JOBS}\n")

    def test_parallel_jobs(self):
        # The first pair must overlap, then the free worker must take c
        # while a is still running. No elapsed-time assertion on a busy host.
        pair = threading.Barrier(2, timeout=10)
        third = threading.Event()
        workers = set()

        def run(cmd, **kwargs):
            workers.add(threading.get_ident())
            if cmd[-1] == "c":
                third.set()
            else:
                pair.wait()
                if cmd[-1] == "a":
                    self.assertTrue(third.wait(10))
            return subprocess.CompletedProcess(cmd, 0)

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(shards.run_all_shards(["a", "b", "c"], ["b", "c"], runner=run), 0)
        self.assertEqual(len(workers), 2)

    def test_spawn_failure_names_its_run_and_does_not_drop_the_next_shard(self):
        def run(cmd, **kwargs):
            if cmd[-1] == "a":
                raise OSError(11, "no process")
            kwargs["stdout"].write(b"ran b\xff")
            return subprocess.CompletedProcess(cmd, 0)

        stdout = io.StringIO()
        with io.TextIOWrapper(io.BytesIO(), encoding="utf-8") as errors, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(errors):
            self.assertEqual(shards.run_all_shards(["a", "b"], ["b"], runner=run), 1)
            log = errors.buffer.getvalue()
        token = stdout.getvalue().splitlines()[1].split()[-1]
        self.assertIn(b"cannot start child: no process", log)
        self.assertIn(f"shard 0/2 failed (exit 1), run {token}\n".encode(), log)
        self.assertIn(b"ran b\xff\n", log)

    def modules_tree(self, **modules: str) -> Path:
        """A checkout of the runner alone, over these test modules."""
        temporary = tempfile.TemporaryDirectory(prefix="python-shards-shares-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        for name in ("scripts", "lib", "tmp"):
            (root / name).mkdir()
        shutil.copy(ROOT / "scripts/run-python-tests.py", root / "scripts")
        for name, text in modules.items():
            (root / "lib" / f"{name}.py").write_text(text, encoding="utf-8")
        return root

    def run_tree(self, root: Path, *argv: str) -> tuple[int, str]:
        done = subprocess.run([sys.executable, "-B", str(root / "scripts/run-python-tests.py"), *argv], check=False,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                              env={**os.environ, "TMPDIR": str(root / "tmp"), "PYTHON_COLORS": "0"})
        self.assertEqual(os.listdir(root / "tmp"), [])
        return done.returncode, done.stdout

    def test_modules_side_by_side_report_as_one_process(self):
        """#2279: the same count, totals, tracebacks, failing-test summary and exit status."""
        case = "import unittest\nclass T(unittest.TestCase):\n"
        root = self.modules_tree(
            test_bad=case + "    def test_fails(self):\n        'What it is for.'\n        self.fail('bad \\ud800 \u2028')\n"
                            "    def test_sub(self):\n        with self.subTest(case='b'):\n            raise KeyError('k')\n"
                            "    @unittest.expectedFailure\n    def test_unexpected(self):\n        pass\n"
                            "    @unittest.expectedFailure\n    def test_expected(self):\n        self.fail()\n",
            test_fixture=case + "    @classmethod\n    def setUpClass(cls):\n        raise OSError\n    def test_a(self):\n        pass\n",
            test_import="import no_such_module\n",
            test_module="import unittest\ndef setUpModule():\n    raise OSError\n"
                        + "".join(f"class {name}(unittest.TestCase):\n    def test_a(self):\n        pass\n" for name in "TU"),
            test_ok=case + "    def test_a(self):\n        pass\n    @unittest.skip('why')\n    def test_b(self):\n        pass\n")

        def report(*argv: str) -> tuple[int, int, str, Counter[str]]:
            """The exit status, the count that ends the run's report, the report from unittest's
            total on, and its tracebacks. They come after what each share's own run printed."""
            rc, log = self.run_tree(root, "--modules", *argv)
            mark = re.escape("run-python-tests.py: unittest run " + log.split("unittest run ", 1)[1][:16])
            own = re.split(r"(?m)^run-python-tests\.py: unittest run \w+ ends: \d+ failing$", log)[-2]
            ends = re.fullmatch(rf"(?s)\n{mark} begins\n.*\n{mark} ends: (\d+) failing\n", log)
            assert ends, log
            errors, _, end = own.rpartition("\n" + "-" * 70 + "\n")
            return (rc, int(ends[1]), re.sub(rf"in \d+\.\d+s|{mark}", "", end),
                    Counter(error.strip() for error in re.split(r"(?m)^={70}$", errors)[1:]))

        names = ("test_ok", "test_bad", "test_import", "test_fixture")
        alone = report(*names)
        self.assertEqual((*alone[:2], len(alone[3])), (1, 5, 5))
        self.assertRegex(alone[2], r"\ARan 7 tests \n\nFAILED \(failures=1, errors=3, skipped=1, expected failures=1, unexpected successes=1\)\n"
                                   r"(\n failing test: .+){5}\n\Z")
        self.assertEqual(report(*names, "--jobs", "2"), alone)
        self.assertEqual(report("test_ok", "--jobs", "1"), report("test_ok"))
        # Names that share a fixture: it runs, and here fails, once for those that follow each other.
        names = ("test_fixture.T", "test_fixture.T.test_a", "test_module.T", "test_module.U", "test_ok", "test_fixture.T")
        alone = report(*names)
        self.assertEqual(alone[:2], (1, 3))
        self.assertEqual(report(*names, "--jobs", "2"), alone)

    def test_a_share_that_dies_or_reports_nothing_is_a_failure(self):
        case = "import atexit, os, signal, unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        "
        root = self.modules_tree(test_ok=case + "pass\n", test_silent=case + "os._exit(0)\n", test_red=case + "os._exit(1)\n",
                                 test_late=case + "atexit.register(os._exit, 5)\n",
                                 test_mute=case + "atexit.register(os.ftruncate, 2, 0)\n")
        for name, why in (("silent", "status 0 before it reported"), ("red", "status 1 before it reported"),
                          ("late", "status 5 after its report"), ("mute", "status 0 after its report, with an empty log")):
            with self.subTest(name):
                rc, log = self.run_tree(root, "--modules", f"test_{name}", "test_ok", "--jobs", "2")
                self.assertEqual(rc, 1, log)
                self.assertRegex(log, rf"(?s)\nRan {2 if 'after' in why else 1} tests? in \S+\n\nFAILED \(errors=1\)\n\n"
                                      rf"run-python-tests.py: unittest run \w+ failing test: ERROR - test_{name} \(its process ended "
                                      rf"with exit {why}\)\nrun-python-tests.py: unittest run \w+ ends: 1 failing\n\Z")

    def test_shares_start_longest_first_as_many_at_once_as_asked(self):
        """The count of running children reaches the number asked and never passes it."""
        together, lock = threading.Barrier(2, timeout=10), threading.Lock()
        running, most, started = 0, 0, []

        def run(cmd, **kwargs):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
                started.append(cmd[-1])
            together.wait()  # four names, so two pairs
            with lock:
                running -= 1
            self.assertIn("--foreign-env", cmd)
            kwargs["stdout"].write(b"ran\n")
            Path(cmd[cmd.index("--outcomes") + 1]).write_text(json.dumps(
                {**dict.fromkeys(shards.PAIRS, []), "testsRun": 3, "failing": [], "unexpectedSuccesses": []}), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        names = ["ludics.tests.test_new", "ludics.tests.test_b.Case", "ludics.tests.test_ba", "ludics.tests.test_c"]
        with mock.patch.object(shards, "MODULE_TIMINGS", {"ludics.tests.test_b": 9.0, "ludics.tests.test_ba": 1.0, "ludics.tests.test_c": 60.0}), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.TextIOWrapper(io.BytesIO())):
            result = shards.run_modules(names, shares=shards.Shares([[name] for name in names], 2, foreign=True, runner=run))
        order = ["ludics.tests.test_c", "ludics.tests.test_b.Case", "ludics.tests.test_new", "ludics.tests.test_ba"]
        self.assertEqual([Counter(started[:2]), Counter(started[2:])], [Counter(order[:2]), Counter(order[2:])])
        self.assertEqual(re.findall(r"(?m)^Python share (\d/4: \S+), run [0-9a-f]{16}$", stdout.getvalue()),
                         [f"{i}/4: {name}" for i, name in enumerate(order, 1)])
        self.assertEqual((most, result.testsRun, result.wasSuccessful()), (2, 12, True))

    def test_log_stops_at_child_exit(self):
        # A descendant keeps writing after the shard's watchdog fired.
        payload = b"x" * 70000
        record = shards.record

        def run(cmd, *, stdout, **kwargs):
            stdout.write(payload)
            if os.name == "posix":
                self.assertEqual(os.fstat(stdout.fileno()).st_nlink, 0)
            writer = os.dup(stdout.fileno())
            self.addCleanup(os.close, writer)
            writers.append(writer)
            return subprocess.CompletedProcess(cmd, 1)

        def announce(line, *args):
            if line.startswith("Python shard "):
                os.write(writers[0], b"too late")
            record(line, *args)

        writers = []
        with mock.patch.object(shards, "record", announce), contextlib.redirect_stdout(io.StringIO()), \
                io.TextIOWrapper(io.BytesIO(), encoding="utf-8") as errors, contextlib.redirect_stderr(errors):
            self.assertEqual(shards.run_all_shards(["a"], [], runner=run), 1)
            self.assertTrue(errors.buffer.getvalue().startswith(payload + b"\nrun-python-tests.py: shard 0/1 failed"))

    def test_run_all_shards_and_cli_all(self):
        calls: list[list[str]] = []

        def ok_runner(cmd: list[str], *, check: bool = False, **kwargs):
            self.assertFalse(check)
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        stdout = io.StringIO()
        with mock.patch.object(shards.time, "monotonic", side_effect=[10.0, 14.5]), \
                contextlib.redirect_stdout(stdout):
            rc = shards.run_all_shards(
                ["a", "b", "c", "d"],
                ["b", "d"],
                script_path=Path("/repo/scripts/run-python-tests.py"),
                runner=ok_runner,
            )
        self.assertEqual(rc, 0)
        calls.sort(key=lambda cmd: cmd[cmd.index("--modules") + 1])
        self.assertEqual([cmd[cmd.index("--modules"):] for cmd in calls], [
            ["--modules", "a"],
            ["--modules", "b", "c"],
            ["--modules", "d"],
        ])
        for cmd in calls:
            self.assertEqual(cmd[0], sys.executable)
            self.assertIn("-B", cmd)
            self.assertIn("-X", cmd)
            self.assertIn("utf8", cmd)
        # #1536: each shard's header names the report token its child runs under, a fresh one each.
        tokens = [cmd[cmd.index("--token") + 1] for cmd in calls]
        self.assertEqual(len(set(tokens)), 3)
        for token in tokens:
            self.assertRegex(token, r"^[0-9a-f]{16}$")
        self.assertEqual(
            [line for line in stdout.getvalue().splitlines() if line.startswith("Python shard ")],
            [f"Python shard 0/3: 1 modules, run {tokens[0]}", f"Python shard 1/3: 2 modules, run {tokens[1]}",
             f"Python shard 2/3: 1 modules, run {tokens[2]}"],
        )
        self.assertIn("All 3 Python shards passed (4 modules, 4.5s)", stdout.getvalue())

        # Bad cuts refuse before spawning any child process.
        calls.clear()
        with self.assertRaises(ValueError):
            shards.run_all_shards(["a", "b"], ["absent"], runner=ok_runner)
        self.assertEqual(calls, [])

        # Runs every shard even after an early failure and reports all failed shards.
        for fail_rc, expected_rc in ((1, 1), (-9, 137)):
            calls.clear()
            codes = {"a": 0, "b": fail_rc, "c": 2}

            def fail_runner(cmd: list[str], **kwargs):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, codes[cmd[-1]])

            stderr = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
            with mock.patch.object(shards.time, "monotonic", side_effect=[1.0, 3.0]), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = shards.run_all_shards(["a", "b", "c"], ["b", "c"], runner=fail_runner)
            errors = stderr.buffer.getvalue().decode()
            self.assertEqual(rc, expected_rc)
            calls.sort(key=lambda cmd: cmd[-1])
            self.assertEqual([cmd[cmd.index("--modules"):] for cmd in calls], [
                ["--modules", "a"],
                ["--modules", "b"],
                ["--modules", "c"],
            ])
            tokens = [cmd[cmd.index("--token") + 1] for cmd in calls]
            self.assertRegex(errors, rf"(?m)^run-python-tests\.py: shard 1/3 failed \(exit -?[0-9]+\), run {tokens[1]}$")
            self.assertIn(f"run-python-tests.py: shard 2/3 failed (exit 2), run {tokens[2]}\n", errors)
            self.assertIn(f"2 of 3 shards failed (2.0s): 1/3 (exit {expected_rc}), 2/3 (exit 2)", errors)

        # --all and --modules reject incompatible flags and invalid module names.
        for bad_argv in (
            ["--all", "--list"],
            ["--all", "--watchdog", "200"],
            ["--modules", "bad-mod"],
            ["--modules", "a", "--list"],
            ["--modules", "test_owed", "--jobs", "0"],
            ["--all", "--jobs", "2"],
            ["--modules", "a", "--token", "0123456789abcdef", "--jobs", "2"],
            ["--modules", "test_owed", "--outcomes", "x"],
        ):
            with self.subTest(bad_argv=bad_argv), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as exited:
                shards.main(bad_argv)
            self.assertEqual(exited.exception.code, 2)

        # Missing cuts file fails closed before spawning.
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHON_TEST_CUTS"}
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, clean_env, clear=True), \
                mock.patch.object(shards, "DEFAULT_CUTS_FILE", Path("/nonexistent/cuts.txt")), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = shards.main(["--all"])
        self.assertEqual(rc, 1)
        self.assertIn("cannot read cuts file", stderr.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)

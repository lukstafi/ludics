"""Units of scripts/fleet-cut-report.py (#1649): which jobs time a launcher row, what a section that a
capped job did not finish is charged, the rule and its exit status, and the checkout's own workflows.
``gh`` is a stand-in whose runs and logs are built here; the logs' form is CI's."""

import contextlib
import importlib.util
import io
import itertools
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from ludics import owed

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("fleetcutreport", ROOT / "scripts/fleet-cut-report.py")
assert spec and spec.loader
cut: Any = importlib.util.module_from_spec(spec)
sys.modules["fleetcutreport"] = cut  # its dataclasses look their module up
spec.loader.exec_module(cut)

WORKFLOW = """\
jobs:
  fleet-worker:
    name: fleet launcher, shard ${{ strategy.job-index }} of ${{ strategy.job-total }} (ubuntu)
    strategy:
      matrix:
        part: [0, 1]
    timeout-minutes: 10
    env:
      FLEET_WORKER_TEST_CUTS: slot (one)
"""
SECTIONS = ["load", "wave", "slot (one)", "slot"]
RECORDS = {"load": 100, "wave": 200, "slot (one)": 100, "slot": 100}
type Times = list[tuple[str, int]]


def suite(records: dict[str, int], sections: list[str] = SECTIONS) -> str:
    return "\n".join(["SECTIONS=(", *(f'  "{name}"' for name in sections), ")",
                      *(f'      "{name}") seconds={seconds} ;;' for name, seconds in records.items()),
                      "      *) seconds=60 ;;", ""])


def clock(seconds: int, fraction: str = "") -> str:
    return f"2026-12-27T{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}{fraction}Z"


class Report(unittest.TestCase):
    def setUp(self) -> None:
        self.runs: dict[int, list[dict[str, Any]]] = {}
        self.logs: dict[int, str] = {}
        self.caps: dict[str, int] = {}
        self.cuts: dict[str, str] = {}
        self.calls: list[tuple[str, ...]] = []
        self.cut_at: int | None = None  # where a jobs answer stops short
        self.suites: list[str] = []  # the checkout's, each with a step of its own in the workflow
        self.mac: dict[str, tuple[int, ...]] = {}
        patched = mock.patch.object(owed, "MAC_SECONDS", self.mac)
        patched.start()
        self.addCleanup(patched.stop)

    def job(self, run: int, row: int, times: Times, *, beside: int = 10, conclusion: str = "success",
            begun: tuple[str, float] | None = None, total: int = 2, sha: str = "head", macos: bool = False) -> None:
        """One job of the run, with the sections it finished, then the one it had begun when it ended."""
        at, lines = 0, ["\x1b[31mnoise\x1b[0m", "--- 999s: load"]
        for name, seconds in times:
            lines.append(f"{clock(at, '.1234567')} --- {name}")
            at += seconds
            lines += [f"{clock(at, '.1234567')} PASS: --- 5s: no section line", f"{clock(at, '.1234567')} --- {seconds}s: {name}"]
        if begun:
            lines.append(f"{clock(at, '.1234567')} --- {begun[0]}")
            taken = round(begun[1] * 10**7) + 1234567
            lines.append(f"{clock(at + taken // 10**7, f'.{taken % 10**7:07}')} ##[error]The operation was canceled.")
            at += int(begun[1])
        number = len(self.logs) + 1
        self.logs[number] = "\n".join(lines) + "\n"
        name = f"bash 3.2 suites, fleet launcher shard {row} of {total} (macos)" if macos else f"fleet launcher, shard {row} of {total} (ubuntu)"
        self.runs.setdefault(run, []).append({
            "id": number, "name": name, "conclusion": conclusion, "status": "completed", "head_sha": sha,
            "started_at": clock(0), "completed_at": clock(at + beside)})

    def green(self, run: int, times: dict[str, int] | None = None, **more: Any) -> None:
        took = {"load": 100, "wave": 200, "slot (one)": 100, "slot": 100} | (times or {})
        self.job(run, 0, [(name, took[name]) for name in SECTIONS[:2]], **more)
        self.job(run, 1, [(name, took[name]) for name in SECTIONS[2:]], **more)

    def gh(self, *args: str) -> str:
        self.calls.append(args)
        if args[:2] == ("run", "list"):
            return json.dumps([{"databaseId": run} for run in self.runs])
        endpoint = args[-1]
        if endpoint.endswith("/logs"):
            self.assertIn("--allow-escape-sequences", args)
            return self.logs[int(endpoint.split("/")[-2])]
        if "/contents/" in endpoint:
            path, sha = endpoint.split("/contents/")[1].split("?ref=")
            if path == owed.FLEET:
                return suite(RECORDS)
            return self.workflow(path).replace("timeout-minutes: 10", f"timeout-minutes: {self.caps.get(sha, 10)}").replace(
                "CUTS: slot (one)", f"CUTS: {self.cuts.get(sha, 'slot (one)')}")
        # Exactly this call: gh 2.46.0 has no --slurp, and it prints one document per page.
        self.assertEqual(args, ("api", "--paginate", endpoint))
        self.assertIn("filter=all", endpoint)
        jobs = self.runs[int(endpoint.split("/")[-2])]
        pages = [{"jobs": jobs[:1]}, {"jobs": [*jobs[1:], {"name": "lint", "conclusion": "success"}]}]
        return "".join(json.dumps(page) for page in pages)[:self.cut_at]

    @staticmethod
    def workflow(path: str, text: str = WORKFLOW) -> str:
        return text if "skill" in path else text.replace(
            "fleet launcher, shard", "bash 3.2 suites, fleet launcher shard").replace("ubuntu", "macos")

    def cli(self, *args: str, workflow: str = WORKFLOW, launcher: str = suite(RECORDS)) -> tuple[int, str]:
        status: Any
        with tempfile.TemporaryDirectory() as tmp:
            for path in cut.WORKFLOWS.values():
                (Path(tmp) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / path).write_text(self.workflow(path, workflow) + "  suites:\n    steps:\n" + "".join(
                    f"      - name: step of {name}\n        run: scripts/{name}.sh || exit 1\n" for name in self.suites))
            (Path(tmp) / owed.FLEET).parent.mkdir(parents=True)
            (Path(tmp) / owed.FLEET).write_text(launcher)
            (Path(tmp) / "scripts").mkdir()
            for name in self.suites:
                (Path(tmp) / f"scripts/{name}.sh").touch()
            out = io.StringIO()
            with mock.patch.object(cut, "ROOT", Path(tmp)), mock.patch.object(cut.timings, "gh", self.gh), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    status = cut.main(list(args))
                except SystemExit as error:
                    status = error.code
        return status, out.getvalue()

    def rows(self, *args: str, **more: Any) -> tuple[int, list[str]]:
        """The exit status, and each row's p90, maximum and count, up to the suggested list."""
        status, out = self.cli(*args, **more)
        said = out.split("Most even list")[0].splitlines()
        return status, [line.split(": ", 1)[1].split(", needs")[0] for line in said if line.startswith("row ")]

    def test_an_unchanged_cut_is_read_from_its_own_jobs(self) -> None:
        for run in range(1, 11):
            self.green(run, {"wave": 200 + run}, beside=10 + run)
        self.assertEqual(self.rows("skill-scripts.yml", "--recent", "10"),
                         (0, ["p90 328 s, max 330 s (10 runs)", "p90 219 s, max 220 s (10 runs)"]))

    def test_the_rule_is_the_ceiling_of_half_as_much_again(self) -> None:
        for seconds, need in ((1, 5), (200, 5), (201, 6), (400, 10), (400.1, 11), (1200, 30)):
            self.assertEqual(cut.minutes(seconds), need)
        for wave, status, said in ((290, 0, "needs 10 min, cap 10 ("), (291, 3, "needs 11 min, cap 10: OVER ITS CAP (load to wave)")):
            with self.subTest(wave=wave):
                self.runs.clear()
                self.green(1, {"wave": wave})
                got, out = self.cli("skill-scripts.yml", "1")
                self.assertEqual(got, status)
                self.assertIn(said, out)

    def test_a_tried_cut_is_read_from_the_same_run(self) -> None:
        self.green(1)
        self.green(2, {"wave": 260}, beside=20)
        status, rows = self.rows("skill-scripts.yml", "1", "2", "--cuts", "wave|slot")
        self.assertEqual((status, rows), (0, ["p90 120 s, max 120 s (2 runs)", "p90 380 s, max 380 s (2 runs)",
                                              "p90 120 s, max 120 s (2 runs)"]))
        _, out = self.cli("skill-scripts.yml", "1", "2", "--rows", "3")
        self.assertIn("Most even list for 3 rows:\n  FLEET_WORKER_TEST_CUTS: wave|slot (one)\n", out)

    def test_a_job_cancelled_at_its_cap_counts_and_charges_what_it_did_not_finish(self) -> None:
        self.green(1, {"slot": 150})
        # `wave` never ended: the row takes at least what it had, though its slowest finish was 200 s.
        self.job(2, 0, [("load", 100)], begun=("wave", 495), beside=10, conclusion="cancelled")
        self.job(2, 1, [("slot (one)", 100), ("slot", 100)])
        status, out = self.cli("skill-scripts.yml", "1", "2")
        self.assertEqual(status, 3)
        self.assertIn("row 0 of 2: p90 605 s, max 605 s (2 runs), needs 16 min, cap 10: OVER", out)
        self.assertIn("  2 reached its cap: fleet launcher, shard 0 of 2 (ubuntu)", out)
        # One that had not begun is charged its slowest time in the other run, not 0 s.
        self.runs[2].pop()
        self.job(2, 1, [], begun=("slot (one)", 600), beside=0, conclusion="cancelled")
        self.assertEqual(self.rows("skill-scripts.yml", "1", "2")[1][1], "p90 760 s, max 760 s (2 runs)")

    def test_another_jobs_failure_does_not_hide_a_row_that_reached_its_cap(self) -> None:
        self.green(1)
        # `wave` never began, and the failed job is not the one that had it.
        self.job(2, 0, [("load", 100)], beside=500, conclusion="cancelled")
        self.job(2, 1, [("slot (one)", 5)], conclusion="failure")
        self.assertEqual(self.rows("skill-scripts.yml", "1", "2"),
                         (3, ["p90 600 s, max 600 s (2 runs)", "p90 210 s, max 210 s (1 runs)"]))

    def test_a_row_that_failed_in_every_run_has_no_sample(self) -> None:
        for run in (1, 2):
            self.job(run, 0, [("load", 100), ("wave", 200)])
            self.job(run, 1, [("slot (one)", 100)], conclusion="failure")
        for more in ((), ("--stale",)):
            status, out = self.cli("skill-scripts.yml", "1", "2", *more)
            self.assertEqual(status, 2)
            self.assertIn("row 1 of 2: no sample in these runs ('slot (one)' to slot)\n", out)
            self.assertIn("  2 not timed: fleet launcher, shard 1 of 2 (ubuntu) (failure)\n", out)
        # A tried row that needs one of its sections has none either, and a broken row is still a finding.
        self.assertIn("row 1 of 2: no sample", self.cli("skill-scripts.yml", "1", "--cuts", "slot")[1])
        self.job(3, 0, [("load", 100), ("wave", 400)])
        self.job(3, 1, [], conclusion="failure")
        self.assertEqual(self.cli("skill-scripts.yml", "1", "3", "--stale")[0], 3)
        # Another attempt that finished them is a sample.
        self.job(1, 1, [("slot (one)", 100), ("slot", 100)])
        self.assertEqual(self.rows("skill-scripts.yml", "1", "2"),
                         (0, ["p90 310 s, max 310 s (2 runs)", "p90 210 s, max 210 s (1 runs)"]))

    def test_a_rerun_that_finished_a_section_times_it(self) -> None:
        macos = WORKFLOW.replace(": 10", ": 40")
        self.job(1, 0, [("load", 100)], begun=("wave", 48), beside=452, conclusion="cancelled", macos=True)
        self.green(1, {"wave": 130}, macos=True)
        status, out = self.cli("macos-weekly.yml", "1", "--stale", launcher=suite(RECORDS | {"wave": 48}), workflow=macos)
        self.assertEqual(status, 3)
        self.assertIn("wave: recorded 48 s, takes 130 s in CI\n", out)
        # So does a run that did not finish it: 130 s, not the record's 48. The capped attempt still counts.
        self.job(2, 0, [("load", 700)], beside=0, conclusion="cancelled", macos=True)
        self.job(2, 1, [("slot (one)", 100), ("slot", 100)], macos=True)
        _, rows = self.rows("macos-weekly.yml", "1", "2", launcher=suite(RECORDS | {"wave": 48}), workflow=macos)
        self.assertEqual(rows[0], "p90 840 s, max 840 s (2 runs)")
        _, rows = self.rows("macos-weekly.yml", "1", launcher=suite(RECORDS | {"wave": 48}), workflow=macos)
        self.assertEqual(rows[0], "p90 600 s, max 600 s (1 runs)")

    def test_the_suggested_list_is_the_most_even_by_the_rows_own_p90s(self) -> None:
        # The sections' own p90s, 300 and 120 s, are from different runs, and would cut after `load`.
        self.green(1, {"load": 300, "wave": 90, "slot (one)": 140, "slot": 140})
        self.green(2, {"load": 270, "wave": 120, "slot (one)": 140, "slot": 140})
        status, out = self.cli("skill-scripts.yml", "1", "2")
        self.assertEqual(status, 0)
        self.assertIn("FLEET_WORKER_TEST_CUTS: slot (one)\n", out)
        self.assertEqual(out.count("row 0 of 2: p90 400 s"), 2)
        self.assertNotIn("OVER", out)

    def test_a_list_is_chosen_by_the_p90s_that_are_held_against_the_cap(self) -> None:
        # Cut after `load`, the rows take 310 and 400.02 s, and 400.02 s needs 11 minutes. After `wave` it
        # is 400 and 310.02 s, and both fit 10. To a tenth of a second the two lists are the same.
        self.cuts["old"] = "slot"
        self.job(1, 0, [("load", 300), ("wave", 90)], begun=("slot (one)", 200.02), conclusion="cancelled", sha="old")
        self.job(1, 1, [("slot", 100)], sha="old")
        status, out = self.cli("skill-scripts.yml", "1")
        self.assertEqual(status, 0)
        self.assertIn("FLEET_WORKER_TEST_CUTS: slot (one)\n", out)
        self.assertNotIn("OVER", out)
        self.assertIn("row 1 of 2: p90 400 s, max 400 s (1 runs), needs 11 min, cap 10: OVER",
                      self.cli("skill-scripts.yml", "1", "--cuts", "wave")[1])

    def test_no_list_is_more_even_than_the_suggested_one(self) -> None:
        chance = random.Random(1649)
        for case in range(300):
            names = [f"s{i}" for i in range(chance.randint(3, 7))]
            usual = {name: chance.randrange(50, 300, 10) for name in names}
            runs: list[Any] = []
            for number in range(chance.randint(1, 4)):
                run = cut.Run()
                at = chance.randint(1, len(names) - 1)
                for row in (names[:at], names[at:]):
                    how = chance.choice(("green", "failed", "capped", "green")) if number else "green"
                    if how == "failed":
                        run.lost.update(row)
                        continue
                    run.done.update({name: usual[name] + chance.choice((0, 0, 10)) for name in row})
                    if how == "green":
                        run.beside.append(10.0)
                        run.jobs.append((row, sum(run.done[name] for name in row) + 10.0))
                    else:
                        del run.done[row[-1]]
                        run.partial[row[-1]] = usual[row[-1]] + chance.choice((0.02, 0.04, -0.03))
                        run.at_cap.append((set(row), sum(usual[name] for name in row) + 10.0))
                runs.append(run)
            charged = cut.charges(names, runs, {})
            count = chance.randint(2, len(names))

            def p90s(cuts: list[str]) -> list[float]:
                return sorted((cut.row_p90(row, runs, charged)[0] for row in cut.rows_of(names, cuts)), reverse=True)

            with self.subTest(case=case):
                self.assertEqual(p90s(cut.most_even(names, count, runs, charged)),
                                 min(p90s(list(cuts)) for cuts in itertools.combinations(names[1:], count - 1)))

    def test_a_job_that_is_no_row_of_its_commits_cuts_is_refused(self) -> None:
        self.green(1)
        self.job(2, 0, [("load", 100)], total=3, conclusion="failure")
        self.assertIn("is no row of the 2 at head", self.cli("skill-scripts.yml", "1", "2")[1])
        self.runs.pop(2)
        self.job(2, 0, [("slot", 600)], conclusion="cancelled")
        status, out = self.cli("skill-scripts.yml", "1", "2")
        self.assertEqual(status, 2)
        self.assertIn("its log has sections that are not in its row at head", out)

    def test_a_rerun_does_not_hide_the_attempt_that_reached_its_cap(self) -> None:
        self.job(1, 0, [("load", 100)], begun=("wave", 495), conclusion="cancelled")
        self.green(1)
        self.assertEqual(self.rows("skill-scripts.yml", "1"),
                         (3, ["p90 605 s, max 605 s (1 runs)", "p90 210 s, max 210 s (1 runs)"]))

    def test_a_job_that_reached_its_cap_after_its_last_section_takes_its_whole_time(self) -> None:
        self.job(1, 0, [("load", 100), ("wave", 200)], beside=310, conclusion="cancelled")
        self.job(1, 1, [("slot (one)", 100), ("slot", 100)])
        want = (3, ["p90 610 s, max 610 s (1 runs)", "p90 210 s, max 210 s (1 runs)"])
        self.assertEqual(self.rows("skill-scripts.yml", "1"), want)
        self.green(1)
        self.assertEqual(self.rows("skill-scripts.yml", "1"), want)
        # Before a first section, the job's own row took that time.
        self.green(3)
        self.job(2, 0, [], beside=600, conclusion="cancelled")
        self.job(2, 1, [("slot (one)", 100), ("slot", 100)])
        self.assertEqual(self.rows("skill-scripts.yml", "2", "3")[1][0], "p90 600 s, max 600 s (2 runs)")

    def test_the_suggested_list_weighs_an_unfinished_section_by_its_charge(self) -> None:
        self.job(1, 0, [("load", 100)], begun=("wave", 10), beside=490, conclusion="cancelled")
        self.job(1, 1, [("slot (one)", 100), ("slot", 100)])
        _, out = self.cli("skill-scripts.yml", "1", "--rows", "3")
        self.assertIn("  200 s, 200 s: wave\n", out)
        self.assertIn("FLEET_WORKER_TEST_CUTS: wave|slot (one)\n", out)

    def test_a_job_stopped_before_its_own_commits_cap_times_nothing(self) -> None:
        self.green(1)
        self.caps["old"] = 20
        for conclusion in ("cancelled", "failure"):
            with self.subTest(conclusion=conclusion):
                self.runs.pop(2, None)
                self.job(2, 0, [("load", 400)], begun=("wave", 300), conclusion=conclusion, sha="old")
                self.job(2, 1, [("slot (one)", 250), ("slot", 100)])
                status, out = self.cli("skill-scripts.yml", "1", "2")
                self.assertEqual(status, 0)
                self.assertIn("row 0 of 2: p90 310 s, max 310 s (1 runs)", out)
                self.assertIn("row 1 of 2: p90 360 s, max 360 s (2 runs)", out)
                self.assertIn(f"  2 not timed: fleet launcher, shard 0 of 2 (ubuntu) ({conclusion})", out)

    def test_a_section_no_run_has_is_charged_and_named(self) -> None:
        self.green(1)
        launcher = suite(RECORDS | {"new": 70}, ["load", "wave", "new", "newer", "slot (one)", "slot"])
        _, out = self.cli("skill-scripts.yml", "1", launcher=launcher)
        self.assertIn("row 0 of 2: p90 440 s", out)
        self.assertIn("Finished in no run, so charged: new 70 s, newer 60 s\n", out)
        # A job that times nothing takes no sample from a row of sections that its commit did not have.
        self.job(1, 1, [("slot (one)", 5)], conclusion="failure")
        self.assertIn("row 1 of 3: p90 140 s", self.cli("skill-scripts.yml", "1", "--cuts", "new|slot (one)", launcher=launcher)[1])

    def test_stale_prints_the_broken_rows_alone(self) -> None:
        self.green(1)
        self.assertEqual(self.cli("skill-scripts.yml", "1", "--stale"), (0, "Runs: 1\n"))
        self.green(2, {"wave": 400})
        status, out = self.cli("skill-scripts.yml", "2", "--stale")
        self.assertEqual(status, 3)
        self.assertEqual([line.split(":")[0] for line in out.splitlines()], [
            "row 0 of 2", "Cut again, by `scripts/py scripts/fleet-cut-report.py skill-scripts.yml --recent 1`.", "Runs"])

    def test_stale_holds_the_recorded_seconds_against_the_newest_mac_run(self) -> None:
        self.green(1, {"slot": 900}, macos=True)
        self.green(2, {"load": 200, "wave": 80, "slot (one)": 29, "slot": 60}, macos=True)
        launcher = suite(RECORDS | {"gone": 5})
        status, out = self.cli("macos-weekly.yml", "2", "1", "--stale", launcher=launcher, workflow=WORKFLOW.replace(": 10", ": 40"))
        self.assertEqual((status, out.splitlines()), (3, [
            "gone: recorded, and no section of the suite",
            "wave: recorded 200 s, takes 80 s in CI",
            "'slot (one)': recorded 100 s, takes 29 s in CI",
            "Runs: 2 1"]))
        # A newer run that never started a job is not the one compared.
        self.runs[3] = [{"id": 9, "name": "bash 3.2 suites, fleet launcher shard 0 of 2 (macos)", "conclusion": None,
                         "status": "queued", "head_sha": "head", "completed_at": None}]
        self.assertEqual(self.cli("macos-weekly.yml", "--recent", "3", "--stale", launcher=launcher,
                                  workflow=WORKFLOW.replace(": 10", ": 40"))[0], 3)
        fresh = {"load": 120, "wave": 100, "slot (one)": 10, "slot": 24}  # slot (one) is past the ratio, and only 19 s off
        self.assertEqual(self.cli("macos-weekly.yml", "2", "--stale", launcher=suite(fresh | {"slot": 40})), (0, "Runs: 2\n"))
        self.assertIn("slot: recorded 24 s, takes 60 s in CI\n",
                      self.cli("macos-weekly.yml", "2", "--stale", launcher=suite(fresh))[1])
        status, out = self.cli("macos-weekly.yml", "2", "--stale", launcher=suite({"load": 120, "wave": 50, "slot": 40}))
        self.assertEqual((status, out.splitlines()), (3, [
            "'slot (one)': no record, takes 29 s in CI",
            "The 3 sections with both: recorded 210 s, take 340 s in CI",
            "Runs: 2"]))

    def test_stale_holds_the_other_suites_seconds_against_their_steps(self) -> None:
        def steps(run: int, **times: int | None) -> None:
            """A job beside the launcher's, whose steps took so long; None is one that failed."""
            self.runs[run].append({"id": 90, "name": "bash 3.2 suites, ship-pr (macos)", "conclusion": "success", "steps": [
                {"name": f"step of test-{name}", "conclusion": "failure" if took is None else "success",
                 "started_at": clock(0), "completed_at": clock(took or 5)} for name, took in times.items()]})

        self.suites = ["test-parts", "test-moved", "test-new", "test-red", "test-near", "test-idle"]
        self.mac |= {"scripts/test-parts.sh": (100, 200), "scripts/test-moved.sh": (40,), "scripts/test-red.sh": (300,),
                     "scripts/test-near.sh": (200,), "scripts/test-gone.sh": (5,)}
        self.green(1, macos=True)
        steps(1, parts=310, moved=40, near=200)
        self.green(2, macos=True)
        steps(2, parts=310, moved=90, new=7, red=None, near=220)
        steps(2, parts=290, moved=130)  # of two attempts the slowest counts
        for args in (("1", "2"), ("2",)):
            status, out = self.cli("macos-weekly.yml", *args, "--stale", workflow=WORKFLOW.replace(": 10", ": 40"))
            self.assertEqual((status, out.splitlines()), (3, [
                "scripts/test-gone.sh: recorded, and no suite that a Mac runs",
                "scripts/test-idle.sh: no record",
                "scripts/test-new.sh: no record, takes 7 s in CI",
                "scripts/test-moved.sh: recorded 40 s, takes 130 s in CI",
                f"Runs: {' '.join(args)}"]))
        self.suites = ["test-parts", "test-moved", "test-near"]
        self.mac.clear()
        self.mac |= {"scripts/test-parts.sh": (100, 100), "scripts/test-moved.sh": (60,), "scripts/test-near.sh": (150,)}
        status, out = self.cli("macos-weekly.yml", "2", "--stale", workflow=WORKFLOW.replace(": 10", ": 40"))
        self.assertEqual((status, out.splitlines()), (3, [
            "The 3 suites with both: recorded 410 s, take 660 s in CI", "Runs: 2"]))
        # The Ubuntu workflow times no Mac's suite.
        self.green(3)
        self.assertEqual(self.cli("skill-scripts.yml", "3", "--stale"), (0, "Runs: 3\n"))

    def test_no_comparison_is_exit_2(self) -> None:
        self.green(1)
        empty = "want one timeout-minutes line in skill-scripts.yml's fleet-worker job, found 0"
        for args, more, said in (
            (["skill-scripts.yml"], {}, "give run IDs or --recent N"),
            (["skill-scripts.yml", "1", "1"], {}, "run IDs are distinct"),
            (["skill-scripts.yml", "--recent", "0"], {}, "every number is positive"),
            (["skill-scripts.yml", "1", "--rows", "0"], {}, "every number is positive"),
            (["skill-scripts.yml", "1", "--rows", "5"], {}, "5 rows are more than the suite's 4 sections"),
            (["skill-scripts.yml", "1"], {"workflow": WORKFLOW.replace("    timeout-minutes: 10\n", "")}, empty),
            (["skill-scripts.yml", "1"], {"workflow": WORKFLOW.replace("[0, 1]", "[0, 1, 2]")}, "has 3 rows for a list of 2"),
            (["skill-scripts.yml", "1", "--cuts", "slot|wave"], {}, "in the suite's order: 'slot|wave'"),
            (["skill-scripts.yml", "1", "--cuts", "load"], {}, "in the suite's order: load"),
            (["skill-scripts.yml", "1", "--cuts", "none"], {}, "in the suite's order: none"),
            (["macos-weekly.yml", "1"], {}, "run 1 timed no launcher job of macos-weekly.yml"),
        ):
            with self.subTest(args=args, said=said):
                status, out = self.cli(*args, **more)
                self.assertEqual(status, 2, out)
                self.assertIn(said, out)
        # A coloured log read without the flag comes back empty, and a green job always has times.
        self.logs[1] = ""
        self.assertIn("no section times in its log", self.cli("skill-scripts.yml", "1")[1])
        failed = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 403")
        with mock.patch.object(self, "gh", side_effect=failed):
            status, out = self.cli("skill-scripts.yml", "1")
        self.assertEqual(status, 2)
        self.assertIn("HTTP 403", out)

    def test_the_jobs_of_every_page_are_read(self) -> None:
        # Row 0 is on the first page, row 1 on the second. Neither takes its recorded time, which is what
        # a row whose page was dropped would be charged.
        self.green(1, {"wave": 220, "slot": 130})
        self.assertEqual(self.rows("skill-scripts.yml", "1"),
                         (0, ["p90 330 s, max 330 s (1 runs)", "p90 240 s, max 240 s (1 runs)"]))
        self.cut_at = -1
        status, out = self.cli("skill-scripts.yml", "1")
        self.assertEqual(status, 2, out)
        self.assertNotIn("row 0", out)

    def test_recent_passes_over_a_run_that_started_no_job(self) -> None:
        self.green(1)
        self.runs[2] = [{"id": 9, "name": "fleet launcher, shard 0 of 2 (ubuntu)", "conclusion": "cancelled",
                         "head_sha": "head", "started_at": clock(0), "completed_at": clock(0)}]
        self.assertEqual(self.cli("skill-scripts.yml", "--recent", "2", "--stale"),
                         (0, "Runs: 1\n  2 timed no launcher job\n"))
        [listed] = [call for call in self.calls if call[:2] == ("run", "list")]
        self.assertEqual(listed[listed.index("--branch") + 1], "main")


class Checkout(unittest.TestCase):
    def test_the_live_workflows_are_read(self) -> None:
        sections = cut.suitemap.section_names((ROOT / owed.FLEET).read_text())
        for name, path in cut.WORKFLOWS.items():
            with self.subTest(workflow=name):
                job = cut.launcher((ROOT / path).read_text(), name)
                self.assertEqual(len(cut.rows_of(sections, job.cuts)), job.parts)
                self.assertLessEqual(job.cap, 30)
                self.assertIsNone(job.job.fullmatch("fleet helpers (ubuntu)"))

    def test_each_suite_a_mac_runs_has_a_step(self) -> None:
        suites = owed.mac_suites(cut.Tree(str(ROOT)))
        steps = cut.suite_steps((ROOT / cut.MACOS_WEEKLY).read_text(), suites)
        self.assertCountEqual(steps, suites)
        self.assertEqual(len(set(steps.values())), len(suites))

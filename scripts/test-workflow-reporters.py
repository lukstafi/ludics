#!/usr/bin/env python3
"""Pin the unattended reporters without merging their distinct vocabulary, the inputs of
windows-git-bash.yml's `repeat` job, and the linked TMPDIR of skill-scripts.yml's execution suite.

This deliberately accepts only their current, simple YAML layout. A layout change
must update this probe; it is not a general YAML or GitHub expression evaluator.
The shell and Python are executed from the actual run blocks, with gh replaced by a recorder.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

for _name in subprocess.run(["git", "rev-parse", "--local-env-vars"], check=True, capture_output=True, text=True).stdout.split():
    os.environ.pop(_name, None)

ROOT = Path(__file__).resolve().parents[1]
GUARDS = {
    "api-contract": "${{ !cancelled() && github.event_name == 'schedule' && needs.contract.outputs.rc != '0' && needs.contract.outputs.rc != '3' }}",
    "base-watch-reusable": "${{ !cancelled() && needs.read.result != 'skipped' && (github.event_name == 'schedule' || github.event_name == 'workflow_run') && ((needs.read.outputs.rc != '0' && needs.read.outputs.rc != '3') || (github.event_name == 'schedule' && needs.read.outputs.sightings != 'none')) }}",
}
VOCABULARY = {
    "api-contract": {"1": "found a belief", "4": "got a 4xx", "7": "was refused a read"},
    "base-watch-reusable": {"1": "found main RED", "4": "reached no verdict for main"},
}
SCHEDULED_GUARDS = {
    "windows-git-bash": "${{ !cancelled() && github.event_name == 'schedule' && needs.git-bash.result != 'success' }}",
    "macos-weekly": "${{ !cancelled() && github.event_name == 'schedule' && (contains(needs.*.result, 'failure') || contains(needs.*.result, 'cancelled')) }}",
}
SUITE_MAP_GUARD = {"suite-map-weekly": "${{ !cancelled() && github.event_name == 'schedule' && (needs.judge.result != 'success' || needs.judge.outputs.gaps != '0') }}"}
RECORDED_TIMES_GUARD = {"recorded-times-weekly": "${{ !cancelled() && github.event_name != 'pull_request' && (needs.compare.result != 'success' || needs.compare.outputs.stale == 'true') }}"}


def reporter(text, name):
    """Fail closed if the report job, guards or literal run blocks move."""
    jobs = re.findall(r"^  report:\n(.*?)(?=^  [A-Za-z_-]+:|\Z)", text, re.M | re.S)
    assert len(jobs) == 1, "expected exactly one report job"
    job = jobs[0]
    guards = re.findall(r"^    if: (.*)$", job, re.M)
    expected = {**GUARDS, **SCHEDULED_GUARDS, **SUITE_MAP_GUARD, **RECORDED_TIMES_GUARD}[name]
    assert guards == [expected], f"{name}: reporter guard drifted: {guards}"
    runs = re.findall(r"^        run: \|\n((?:          .*\n|\n)+)", job, re.M)
    if name == "base-watch-reusable":
        assert len(runs) == 2 and "uses:" not in job
        assert re.findall(r"^        if: (.*)$", job, re.M) == [
            "${{ matrix.target == 'base' }}",
            "${{ matrix.target == 'advisory' && github.event_name == 'schedule' }}",
        ]
    else:
        assert len(runs) == 1, "expected exactly one literal reporter run block"
    return "\n".join(line[10:] for line in runs[0].splitlines()) + "\n"


def run_reporter(shell, rc, existing, pages=None, report="fixture report: workflow X failed", result="failure"):
    with tempfile.TemporaryDirectory(prefix="reporter-probe-") as tmp:
        root = Path(tmp)
        gh = root / "gh"
        gh.write_text(f"#!{sys.executable}\n" + '''import json, os, sys
with open(os.environ["CALL_LOG"], "a") as out:
    out.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["issue", "list"]:
    print(os.environ["EXISTING"])
elif sys.argv[1] == "api":
    assert sys.argv[2] == "--paginate"
    assert os.environ["DETAIL_LIMIT"] == "-k 2 10"
    for page in json.loads(os.environ["PAGES"])[sys.argv[3]]:
        print(json.dumps(page))
''')
        gh.chmod(0o755)
        # Record the Ubuntu timeout arguments without needing timeout on the host.
        if pages is not None:
            timeout = root / "timeout"
            timeout.write_text('#!/bin/sh\nexport DETAIL_LIMIT="$1 $2 $3"\nshift 3\nexec "$@"\n')
            timeout.chmod(0o755)
        env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                   CALL_LOG=str(root / "calls"), EXISTING=existing, RC=rc,
                   REPORT=report, GH_TOKEN="fixture-only",
                   GITHUB_SERVER_URL="https://example.invalid",
                   GITHUB_REPOSITORY="fixture/repository", GITHUB_RUN_ID="42",
                   GITHUB_RUN_ATTEMPT="2", GITHUB_SHA="0123abcd", RESULT=result,
                   PAGES=json.dumps(pages),
                   BRANCH="main")
        subprocess.run(["bash", "-eu", "-o", "pipefail", "-c", shell], env=env,
                       cwd=tmp, capture_output=True, text=True, check=True, timeout=10)
        return [json.loads(line) for line in (root / "calls").read_text().splitlines()]


def assert_report(test, name, shell, rc, existing):
    calls = run_reporter(shell, rc, existing)
    test.assertEqual(len(calls), 2)
    test.assertEqual(calls[0][:2], ["issue", "list"])
    test.assertEqual(calls[1][:2], ["issue", "comment" if existing else "create"])
    if existing:
        test.assertEqual(calls[1][2], existing)
    body = calls[1][calls[1].index("--body") + 1]
    test.assertIn("https://example.invalid/fixture/repository/actions/runs/42", body)
    if existing or rc not in VOCABULARY[name]:
        test.assertIn(f"exit {rc or 'none'}", body)
    if not existing:
        test.assertIn(VOCABULARY[name].get(rc, "did not run to a verdict"), body)
    if name == "base-watch-reusable":
        test.assertIn("fixture report: workflow X failed", body)


class Reporters(unittest.TestCase):
    def test_guards_and_rendered_reports(self):
        for name in GUARDS:
            text = (ROOT / f".github/workflows/{name}.yml").read_text()
            shell = reporter(text, name)
            # 0 and 3 never reach the base issue step: the exact guard pin above owns that.
            for rc in ("1", "2", "4", "5", "7", "99", ""):
                for existing in ("", "123"):
                    with self.subTest(name=name, rc=rc, existing=existing):
                        assert_report(self, name, shell, rc, existing)

    def test_guard_negative_controls(self):
        for name in GUARDS:
            text = (ROOT / f".github/workflows/{name}.yml").read_text()
            for old, new in (("!cancelled()", "failure()"),
                             (" != '0'", " != '9'"),
                             (" != '3'", " != '9'"),
                             ("== 'schedule'", "== 'workflow_dispatch'")):
                with self.subTest(name=name, mutation=old):
                    changed = text.replace(old, new)
                    self.assertNotEqual(changed, text)
                    with self.assertRaises(AssertionError):
                        reporter(changed, name)

    def test_fallback_negative_controls(self):
        for name in GUARDS:
            shell = reporter((ROOT / f".github/workflows/{name}.yml").read_text(), name)
            # Change each occurrence separately: both creation and recurrence must
            # name an absent output, including when the other route remains right.
            matches = list(re.finditer(re.escape("${RC:-none}"), shell))
            self.assertEqual(len(matches), 2)
            for match in matches:
                changed = shell[:match.start()] + "$RC" + shell[match.end():]
                rejected = False
                for existing in ("", "123"):
                    try:
                        assert_report(self, name, changed, "", existing)
                    except AssertionError:
                        rejected = True
                self.assertTrue(rejected, f"{name}: empty-exit mutation escaped")


class ScheduledReports(unittest.TestCase):
    api = "repos/fixture/repository"
    jobs = f"{api}/actions/runs/42/attempts/2/jobs?per_page=100"
    annotations = f"{api}/check-runs/71/annotations?per_page=100"

    def render(self, name, existing, pages):
        text = (ROOT / f".github/workflows/{name}.yml").read_text()
        calls = run_reporter(reporter(text, name), "", existing, pages)
        lookup, post = [call for call in calls if call[0] == "issue"]
        self.assertEqual(lookup[:2], ["issue", "list"])
        self.assertEqual(lookup[lookup.index("--state") + 1], "open")
        if existing:
            self.assertEqual(post[:3], ["issue", "comment", existing])
        else:
            self.assertEqual(post[:2], ["issue", "create"])
            self.assertIn(post[post.index("--title") + 1], lookup[lookup.index("--search") + 1])
        body = post[post.index("--body") + 1]
        self.assertIn("https://example.invalid/fixture/repository/actions/runs/42", body)
        return body

    def test_shared_job_details_stay_in_step(self):
        # No checkout in a write-capable job, so the two inline copies must
        # agree even on cases outside the sample responses (e.g. the witness).
        def details(name):
            text = (ROOT / f".github/workflows/{name}.yml").read_text()
            shell = reporter(text, name)
            shared = shell[:shell.index("\ntitle=")]
            return re.sub(r'^suite_title="[^"\n]+"$', "", shared, flags=re.M)

        self.assertEqual(details("windows-git-bash"), details("macos-weekly"))

    def test_red_rows_and_their_suites(self):
        for name, prefix, title in (
            ("windows-git-bash", "Git Bash suites, ship-pr, row", "Git Bash suite failed"),
            ("macos-weekly", "bash 3.2 suites, fleet launcher shard", "macOS suite failed"),
        ):
            failed, cancelled = f"{prefix} 8 of 11", f"{prefix} 0 of 11"
            pages = {
                self.jobs: [
                    {"jobs": [{"name": failed, "conclusion": "failure", "id": 1,
                               "check_run_url": f"https://api.github.com/{self.api}/check-runs/71"},
                              {"name": "green", "conclusion": "success"}]},
                    {"jobs": [{"name": cancelled, "conclusion": "cancelled",
                               "check_run_url": f"https://api.github.com/{self.api}/check-runs/72"},
                              {"name": "report", "conclusion": None}]},
                ],
                self.annotations: [
                    [{"annotation_level": "failure", "title": "Git Bash known red",
                      "message": "test_checkprompts_cli.py"},
                     {"annotation_level": "failure", "title": title, "message": "unrelated log text"}],
                    [{"annotation_level": "failure", "title": title, "message": "test-pr-review-merge.sh, part 1 of 2"},
                     {"annotation_level": "failure", "title": title, "message": "test-cache-misses.py"}],
                ],
                f"{self.api}/check-runs/72/annotations?per_page=100": [[]],
            }
            for existing in ("", "123"):
                with self.subTest(name=name, existing=existing):
                    body = self.render(name, existing, pages)
                    self.assertEqual(body.splitlines()[2:], [
                        f"- {failed} (failure)",
                        "  - test-pr-review-merge.sh, part 1 of 2",
                        "  - test-cache-misses.py",
                        f"- {cancelled} (cancelled)",
                    ])

    def test_unavailable_details_do_not_suppress_the_alert(self):
        # An endpoint absent from the fake fails the gh call.
        for name in SCHEDULED_GUARDS:
            with self.subTest(name=name):
                self.assertIn("Job details unavailable.", self.render(name, "123", {}))
                jobs = [{"name": "capped", "conclusion": "timed_out",
                         "check_run_url": f"https://api.github.com/{self.api}/check-runs/71"}]
                body = self.render(name, "", {self.jobs: [{"jobs": jobs}]})
                self.assertIn("- capped (timed_out)\n  - Annotations unavailable.", body)

    def test_report_permissions_and_known_red_titles(self):
        for name in SCHEDULED_GUARDS:
            text = (ROOT / f".github/workflows/{name}.yml").read_text()
            suites, report = text.split("\n  report:\n")
            for scope in ("actions: read", "checks: read", "issues: write"):
                self.assertIn(f"\n      {scope}\n", report)
            for step in suites.split("\n      - name: ")[1:]:
                if "continue-on-error: true" in step:
                    self.assertNotIn("suite failed::", step)


class SuiteMapReport(unittest.TestCase):
    def test_the_judges_lines_or_their_absence_reach_the_issue(self):
        text = (ROOT / ".github/workflows/suite-map-weekly.yml").read_text()
        shell = reporter(text, "suite-map-weekly")
        for existing in ("", "123"):
            for result, title, report, want in (
                ("failure", "suite map: the weekly trace is red", "a.py: its line misses two", "a.py: its line misses two"),
                ("cancelled", "suite map: the weekly trace is red", "", "The judge printed nothing, so no line was judged."),
                ("success", "suite map: the weekly trace names gaps", "LEFT OUT a.py: two", "LEFT OUT a.py: two"),
            ):
                with self.subTest(existing=existing, result=result):
                    lookup, post = run_reporter(shell, "", existing, report=report, result=result)
                    self.assertEqual(lookup[:2], ["issue", "list"])
                    self.assertEqual(lookup[lookup.index("--search") + 1], f'"{title}" in:title')
                    self.assertEqual(post[:2], ["issue", "comment" if existing else "create"])
                    body = post[post.index("--body") + 1]
                    if not existing:
                        self.assertEqual(post[post.index("--title") + 1], title)
                    self.assertEqual("is red" in body or "Still red" in body, result != "success")
                    self.assertIn(f"\n~~~text\n{want}\n~~~", body)
                    self.assertIn("https://example.invalid/fixture/repository/actions/runs/42", body)
        # The gaps that send a green run's report: the two kinds of line that no exit status counts.
        count = re.search(r"^ +printf 'gaps=%s\\n' \"\$\((.*)\)\"$", text, re.M)[1]
        for lines, want in (("LEFT OUT a.py: x\nNOT AN INPUT b: y\n", "2"), ("0 runs left out by 0 lines\nNOT JUDGED c: LEFT OUT \n", "0")):
            with tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "report").write_text(lines)
                done = subprocess.run(["bash", "-c", count], env=dict(os.environ, RUNNER_TEMP=tmp), capture_output=True, text=True)
                self.assertEqual(done.stdout.strip(), want)
        # Between the two jobs: the count is the judge's output, and its result the reporter's.
        self.assertIn("\n      gaps: ${{ steps.judge.outputs.gaps }}\n", text.split("\n  report:\n")[0])
        self.assertIn("\n          RESULT: ${{ needs.judge.result }}\n", text.split("\n  report:\n")[1])
        self.assertIn("\n          REPORT: ${{ needs.judge.outputs.report }}\n", text.split("\n  report:\n")[1])
        # The report job runs after a judge that failed, and the judge after a row that did.
        self.assertIn("\n    needs: judge\n", text)
        self.assertIn("\n    needs: trace\n", text)
        self.assertEqual(text.count("\n    if: ${{ !cancelled() }}\n"), 1)


class RecordedTimesReport(unittest.TestCase):
    """recorded-times-weekly.yml (ludics#2192): the compare step's text and status, then the issue."""

    TEXT = (ROOT / ".github/workflows/recorded-times-weekly.yml").read_text()

    def compare(self, rc, extra="", lines=1):
        """The compare step over a stand-in scripts/py that prints ``lines`` findings: its exit status,
        its stale output, the text it hands on, and what it ran."""
        [block] = re.findall(r"^        run: \|\n((?:          .*\n)+)", self.TEXT.split("\n  report:\n")[0], re.M)
        shell = "".join(line[10:] + "\n" for line in block.splitlines())
        if extra:
            changed = shell.replace('} >"$RUNNER_TEMP/report"', extra + '\n} >"$RUNNER_TEMP/report"')
            self.assertNotEqual(changed, shell)
            shell = changed
        with tempfile.TemporaryDirectory(prefix="recorded-times-") as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            stub = root / "scripts/py"
            stub.write_text(f"#!/bin/sh\necho \"$@\" >>calls\nyes 't.test_owed: recorded 2.2 s' | head -n {lines}\nexit {rc}\n")
            stub.chmod(0o755)
            env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=str(root / "out"))
            done = subprocess.run(["bash", "-e", "-c", shell], env=env, cwd=tmp, capture_output=True, text=True, timeout=10)
            stale, first, *report = (root / "out").read_text().splitlines()
            self.assertEqual(first, f"report<<{report[-1]}")
            return done.returncode, stale, "\n".join(report[:-1]).rstrip("\n"), (root / "calls").read_text().splitlines()

    def test_a_stale_record_or_no_comparison_reaches_the_issue(self):
        shell = reporter(self.TEXT, "recorded-times-weekly")
        # A stale record leaves the job green, for the pull requests it runs on: its output opens the
        # issue. A comparison that was not made, a crash's exit 1 included, is a red job.
        for rc, want, last in ((3, (0, "stale=true"), "t.test_owed: recorded 2.2 s"),
                               (2, (1, "stale=false"), "No comparison was made (exit 2)."),
                               (1, (1, "stale=false"), "No comparison was made (exit 1).")):
            status, stale, report, calls = self.compare(rc)
            self.assertEqual((status, stale), want)
            self.assertEqual(calls, ["scripts/python-timings.py --recent 10 --stale",
                                     "scripts/fleet-cut-report.py skill-scripts.yml --recent 10 --stale",
                                     "scripts/fleet-cut-report.py macos-weekly.yml --recent 3 --stale"])
            self.assertIn("MODULE_TIMINGS", report.splitlines()[0])
            self.assertEqual(report.splitlines()[-1:], [last], report)
            for existing in ("", "123"):
                with self.subTest(rc=rc, existing=existing):
                    lookup, post = run_reporter(shell, "", existing, report=report)
                    self.assertEqual(lookup[:2], ["issue", "list"])
                    self.assertEqual(lookup[lookup.index("--state") + 1], "open")
                    self.assertEqual(post[:3], ["issue", "comment", existing] if existing else ["issue", "create", "--repo"])
                    if not existing:
                        self.assertIn(post[post.index("--title") + 1], lookup[lookup.index("--search") + 1])
                    body = post[post.index("--body") + 1]
                    self.assertIn(f"\n~~~text\n{report}\n~~~", body)
                    self.assertIn("https://example.invalid/fixture/repository/actions/runs/42", body)
        self.assertIn("printed nothing", run_reporter(shell, "", "", report="")[1][-1])

    def test_another_report_joins_and_none_hides_another(self):
        for rc, second, want in ((0, "true", (0, "stale=false")), (0, "sh -c 'exit 3'", (0, "stale=true")),
                                 (3, "true", (0, "stale=true")), (3, "false", (1, "stale=true"))):
            with self.subTest(rc=rc, second=second):
                *got, report, _ = self.compare(rc, f'compare "Launch times" {second}')
                self.assertEqual(tuple(got), want)
                self.assertEqual([line[:9] for line in report.splitlines() if line.startswith("## ")], ["## Unit t", "## Fleet ", "## Fleet ", "## Launch"])
                self.assertEqual(report.count("Nothing is far off."), 3 * (rc == 0) + (second == "true"))

    def test_a_report_past_its_limit_leaves_the_next_one_whole(self):
        *_, report, _ = self.compare(3, "compare Launcher echo 'row 3: over its cap'", lines=2000)
        self.assertIn("\nCut here. ", report)
        self.assertLess(len(report), 62000)  # three reports, in an issue that holds 65536
        self.assertIn("\n## Launcher\nrow 3: over its cap\n", report)

    def test_it_runs_weekly_and_hands_on_what_it_found(self):
        [events] = re.findall(r"^on:\n(.*?)^permissions:", self.TEXT, re.M | re.S)
        self.assertRegex(events, r"(?m)^  schedule:\n(?:    #.*\n)*    - cron: '\d+ \d+ \* \* \d'\n")
        self.assertIn("\n    needs: compare\n", self.TEXT)
        for output in ("report", "stale"):
            self.assertIn(f"\n      {output}: ${{{{ steps.compare.outputs.{output} }}}}\n", self.TEXT)

    def test_only_the_job_without_a_checkout_can_write(self):
        compare, report = self.TEXT.split("\n  report:\n")
        self.assertNotIn(": write", compare)
        self.assertIn("\n      actions: read\n", compare)
        self.assertIn("\n      issues: write\n", report)
        self.assertIn("\n    concurrency: recorded-times-report\n", report)
        self.assertNotIn("uses:", report)


class RepeatInputs(unittest.TestCase):
    """windows-git-bash.yml's `repeat` job (ludics#2124): its own run block over a stub runner."""

    TEXT = (ROOT / ".github/workflows/windows-git-bash.yml").read_text()

    def job(self, name):
        [text] = re.findall(rf"^  {name}:\n(.*?)(?=^  [a-z-]+:\n)", self.TEXT, re.M | re.S)
        return text

    def run_block(self, suite, case="", repeat="", kernel="MINGW64_NT-10.0", build="2.56.1.windows.2"):
        [block] = re.findall(r"^        run: \|\n((?:          .*\n)+)", self.job("repeat"), re.M)
        with tempfile.TemporaryDirectory(prefix="repeat-inputs-") as tmp:
            root = Path(tmp)
            stubs = {
                "bin/uname": f"echo {kernel}",
                "bin/git": f"echo git version {build}",
                "scripts/run-suites.sh": "printf '%s\\n' \"$@\"",
                "ship-pr/scripts/test-one.sh": "true",
            }
            for name, line in stubs.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"#!/usr/bin/env bash\n{line}\n")
                path.chmod(0o755)
            env = dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}", LOGS="kept",
                       SUITE=suite, CASES=case, REPEAT=repeat or "1")
            done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", "".join(
                line[10:] + "\n" for line in block.splitlines())], cwd=root, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            return done.returncode, done.stdout.splitlines()

    def test_each_repetition_is_one_command(self):
        line = "env GITHUB_ACTIONS= ship-pr/scripts/test-one.sh "
        for case, repeat, count in (("test_a test_b", "", 1), ("test_a", "12", 12), ("", "3", 3)):
            with self.subTest(case=case, repeat=repeat):
                self.assertEqual(self.run_block("test-one.sh", case, repeat),
                                 (0, ["--jobs", "4", "--logs", "kept"] + [line + case] * count))

    def test_refusals_run_nothing(self):
        for want, inputs in {
            "need suite": ("", "test_a"),
            "need suite, a": ("test-cache-misses.py", "test_a"),
            "does not exist": ("test-two.sh", "test_a"),
            "suite is no file name": ("test-one.sh;x.sh", "", "2"),
            "case takes exact": ("test-one.sh", "test_a; true"),
            "repeat takes": ("test-one.sh", "", "0"),
            "from 1 to 999": ("test-one.sh", "", "1000"),
            "whole number": ("test-one.sh", "", "2x"),
            "case holds no case name": ("test-one.sh", "  ", "2"),
            "this shell and its git": ("test-one.sh", "test_a", "2", "Linux"),
            "are not Git for Windows": ("test-one.sh", "test_a", "2", "MINGW64_NT-10.0", "2.56.1"),
        }.items():
            with self.subTest(want=want):
                rc, out = self.run_block(*inputs)
                self.assertEqual((rc, len(out)), (1, 1), out)
                self.assertIn(want, out[0])

    def test_the_inputs_choose_one_of_the_two_jobs(self):
        for job, guard in (("git-bash", "!inputs.case && !inputs.repeat"), ("repeat", "inputs.case || inputs.repeat")):
            self.assertEqual(re.findall(r"^    if: (.*)$", self.job(job), re.M), [f"${{{{ {guard} }}}}"])


class LinkedTmpdir(unittest.TestCase):
    """skill-scripts.yml runs test-fleet-execution.py under a TMPDIR that is a link (ludics#2117).
    Python falls back to /tmp in silence where TMPDIR names no directory, so the step that makes the
    link is executed, and Python asked where the suite's temp directories would then go."""

    def test_the_execution_suite_s_temp_directory_is_a_link(self):
        text = (ROOT / ".github/workflows/skill-scripts.yml").read_text()
        [job] = re.findall(r"^  fleet-helpers:\n(.*?)(?=^  [a-z-]+:\n)", text, re.M | re.S)
        before, suite = job.split("\n        run: python3 issue-wave/scripts/test-fleet-execution.py\n")[0].rsplit("\n      - name: ", 1)
        [make] = re.findall(r"^        run: (mkdir .*)$", before, re.M)
        [parent] = re.findall(r"^          PARENT: (.*)$", before, re.M)
        [tmpdir] = re.findall(r"^          TMPDIR: (.*)$", suite, re.M)
        # Characters a shell would read: localci.py's runner.temp is below its caller's TMPDIR.
        with tempfile.TemporaryDirectory(prefix='linked-tmpdir $HOME"') as tmp:
            parent, tmpdir = (text.replace("${{ runner.temp }}", tmp) for text in (parent, tmpdir))
            self.assertNotIn("${{", make)
            subprocess.run(["bash", "-e", "-c", make], env=dict(os.environ, PARENT=parent), check=True, timeout=10)
            used = subprocess.run([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"],
                                  env=dict(os.environ, TMPDIR=tmpdir), check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual((used, os.path.islink(used)), (tmpdir, True))


def read_step(text):
    """base-watch-reusable's read step (id: base): its one literal run block, fail closed."""
    steps = re.findall(r"^        id: base\n(?:        (?!run:).*\n)*        run: \|\n((?:          .*\n|\n)+)", text, re.M)
    assert len(steps) == 1, "expected exactly one literal run block for the read step"
    return "\n".join(line[10:] for line in steps[0].splitlines()) + "\n"


RED_REPORT = """!!! fixture/repository main is RED — 2 workflow(s) failed on the tip you are about to branch from
  skill scripts  red at 0123abcd
!!! Branching off a red base makes every later 'is this my change?' question expensive.
!!! spend the session bisecting someone else's break.
"""


def run_read(shell, rc, event):
    """The read step's shell over a stand-in pr-review.sh printing RED_REPORT and exiting rc."""
    with tempfile.TemporaryDirectory(prefix="read-probe-") as tmp:
        root = Path(tmp)
        script = root / "ship-pr" / "scripts" / "pr-review.sh"
        script.parent.mkdir(parents=True)
        script.write_text(f"#!/bin/sh\ncat <<'EOF'\n{RED_REPORT}EOF\nexit {rc}\n")
        script.chmod(0o755)
        env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=str(root / "out"), GITHUB_EVENT_NAME=event,
                   GITHUB_REPOSITORY="fixture/repository", BRANCH="main", GH_TOKEN="fixture-only")
        done = subprocess.run(["bash", "-e", "-c", shell], env=env, cwd=tmp, capture_output=True,
                              text=True, timeout=10)
        return done.returncode, [line for line in done.stdout.splitlines() if line.startswith("::error::")]


class AdvisorySightings(unittest.TestCase):
    def setUp(self):
        text = (ROOT / ".github/workflows/base-watch-reusable.yml").read_text()
        reporter(text, "base-watch-reusable")
        read, report = text.split("\n  read:\n")[1].split("\n  report:\n")
        self.assertNotIn(": write", read)
        self.assertIn("issues: read", read)
        self.assertIn("sightings: ${{ steps.advisory.outputs.sightings }}", read)
        self.assertIn("id: advisory\n        if: ${{ !cancelled() && (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') }}", read)
        self.assertIn("SIGHTINGS: ${{ needs.read.outputs.sightings }}", report)
        self.assertIn("issues: write", report)
        self.assertIn("fail-fast: false", report)
        self.assertIn("group: base-watch-report-${{ matrix.target }}", report)
        self.assertIn("""target: >-
          ${{ fromJSON(
            (needs.read.outputs.rc == '0' || needs.read.outputs.rc == '3') && '["advisory"]' ||
            (github.event_name == 'schedule' && needs.read.outputs.sightings != 'none') && '["base","advisory"]' ||
            '["base"]') }}""", report)
        self.read, self.post = [
            "\n".join(line[10:] for line in run.splitlines())
            for run in re.findall(r"^        shell: python\n        run: \|\n((?:          .*\n|\n)+)", text, re.M)
        ]
        tmp = tempfile.TemporaryDirectory(prefix="advisory-probe-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, PATH=tmp.name + os.pathsep + os.environ["PATH"],
                        GITHUB_REPOSITORY="fixture/repository", BRANCH="main", GH_TOKEN="fixture-only",
                        GITHUB_OUTPUT=str(self.root / "out"), GITHUB_STEP_SUMMARY=str(self.root / "summary"),
                        COMMENTS="[]")
        script = self.root / "ship-pr/scripts/pr-review.sh"
        script.parent.mkdir(parents=True)
        script.write_text(f"#!{sys.executable}\n" + '''import os, sys
assert sys.argv[1:] == ["advisory-reds", "fixture/repository", "main", "--sightings-json"]
print("FAIL: <quoted>", file=sys.stderr)
print(os.environ["ROWS"])
sys.exit(int(os.environ["RC"]))
''')
        script.chmod(0o755)
        gh = self.root / "gh"
        gh.write_text(f"#!{sys.executable}\n" + '''import json, os, subprocess, sys
args = sys.argv[1:]
assert args[0] == "api"
if args[1].startswith("repos/"):
    print("closed" if args[1].endswith("/122") else "open")
elif "--paginate" in args:
    assert args[2].endswith("/comments?per_page=100")
    if os.environ.get("UNREAD") and "/issues/123/" in args[2]:
        sys.exit(1)
    subprocess.run(["jq", "-r", args[args.index("--jq") + 1]],
                   input=os.environ["COMMENTS"], text=True, check=True)
else:
    assert args[1:3] == ["-X", "POST"] and args[4:6] == ["--input", "-"]
    if "/issues/124/" in args[3]:
        sys.exit(1)
    with open("posts", "a") as out:
        print(json.dumps([args[3], json.load(sys.stdin)["body"]]), file=out)
''')
        gh.chmod(0o755)

    def invoke(self, step, **env):
        return subprocess.run([sys.executable, "-c", step], cwd=self.root, env={**self.env, **env},
                              capture_output=True, text=True, timeout=10)

    def handoff(self, rows, rc=1):
        done = self.invoke(self.read, ROWS=json.dumps(rows), RC=str(rc))
        self.assertEqual(done.returncode, 1 if rc == 3 else 0, done.stderr)
        self.assertNotIn("FAIL:", done.stdout + done.stderr)
        self.assertIn("FAIL: &lt;quoted&gt;", (self.root / "summary").read_text())
        line = (self.root / "out").read_text().splitlines()[-1]
        self.assertTrue(line.startswith("sightings="))
        return line.split("=", 1)[1]

    def test_schedule_posts_new_matches_only_even_after_a_partial_read(self):
        marker = "<!-- flake-sighting run=101 attempt=1 job=1001 -->"
        body = marker + "\nA log with \"quotes\", $HOME and a newline\n"
        row = dict(issue=479, marker=marker, body=body)
        prior = marker.replace("1001", "1002")
        bot = marker.replace("1001", "1003")
        payload = self.handoff([row, row, dict(row, marker=prior, body=prior + "\nfirst"),
                                dict(row, marker=bot, body=bot + "\nsecond")], rc=3)
        comments = [{"author_association": "OWNER", "body": prior + "\nquoting\n" + marker},
                    {"author_association": "NONE", "body": marker},
                    {"user": {"login": "github-actions[bot]"}, "body": bot + "\nsighting"}]
        done = self.invoke(self.post, SIGHTINGS=payload, COMMENTS=json.dumps(comments))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads((self.root / "posts").read_text()),
                         ["repos/fixture/repository/issues/479/comments", body])

    def test_missing_handoff_names_the_read_job(self):
        done = self.invoke(self.post, SIGHTINGS="")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Missing advisory sightings output. Check the read job", done.stderr)
        self.assertFalse((self.root / "posts").exists())

    def test_no_post_for_empty_unread_or_invalid_sightings(self):
        self.assertEqual(self.handoff([], rc=0), "none")
        marker = "<!-- flake-sighting run=1 attempt=1 job=2 -->"
        row = dict(issue=123, marker=marker, body=marker + "\ntext")
        for value, unread in [(row, "yes"), (dict(row, issue="../123"), ""), (dict(row, body="no marker"), "")]:
            done = self.invoke(self.post, SIGHTINGS=self.handoff([value]), UNREAD=unread)
            self.assertNotEqual(done.returncode, 0)
            self.assertFalse((self.root / "posts").exists())

    def test_one_failed_delivery_does_not_hide_the_next_issue(self):
        marker = "<!-- flake-sighting run=1 attempt=1 job=2 -->"
        body = marker + "\ntext"
        rows = [dict(issue=number, marker=marker, body=body) for number in (122, 123, 124, 125)]
        done = self.invoke(self.post, SIGHTINGS=self.handoff(rows), UNREAD="yes")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Skipping closed issue #122", done.stdout)
        self.assertIn("Could not check earlier sightings on #123", done.stdout)
        self.assertIn("Could not post on #124", done.stdout)
        self.assertEqual(json.loads((self.root / "posts").read_text()),
                         ["repos/fixture/repository/issues/125/comments", body])


class ReadAnnotation(unittest.TestCase):
    """#920: an unattended red read names its RED line as an error annotation, the report's own."""

    def test_a_red_read_is_annotated_with_the_report_s_red_line(self):
        shell = read_step((ROOT / ".github/workflows/base-watch-reusable.yml").read_text())
        for event in ("schedule", "workflow_run", "workflow_dispatch"):
            with self.subTest(event=event):
                rc, errors = run_read(shell, 1, event)
                self.assertEqual(rc, 1)
                self.assertEqual(errors, ["::error::fixture/repository main is RED — 2 workflow(s) failed"
                                          " on the tip you are about to branch from"])
        # A green read, and a pull request's red (which exits 0), carry no annotation.
        self.assertEqual(run_read(shell, 0, "schedule"), (0, []))
        self.assertEqual(run_read(shell, 1, "pull_request"), (0, []))

    def test_the_annotation_is_the_report_s_line_not_a_rederived_one(self):
        shell = read_step((ROOT / ".github/workflows/base-watch-reusable.yml").read_text())
        changed = shell.replace("grep -m1 '^!!! .* is RED — ' \"$out\"", "echo 'some red'")
        self.assertNotEqual(changed, shell)
        self.assertNotEqual(run_read(changed, 1, "schedule")[1], run_read(shell, 1, "schedule")[1])


if __name__ == "__main__":
    unittest.main()

"""The integration loop's legs (ludics#964): what the runner takes from the live workflows, what it
refuses to read, and how it runs a plan."""

import contextlib
import io
import os
import re
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, localci
from ludics.checkprompts.registers import MACOS_WEEKLY, SKILL_SCRIPTS
from ludics.tests.peerplan_harness import running

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = """\
name: w
on: push
jobs:
  one:
    name: the one
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - name: first
        run: echo first
      # a comment
      - name: second
        if: ${{ !cancelled() }}
        env:
          WORD: 'two words'
        run: |
          echo "$WORD"

          # kept
          echo done
"""


def live(workflow: str) -> str:
    return (ROOT / workflow).read_text(encoding="utf-8")


def plan(text: str, platform: str = "ubuntu", workflow: str = "w.yml") -> localci.Plan:
    return localci.read_plan(platform, workflow, text, "/tmp/r")


def refusal(text: str, platform: str = "ubuntu", workflow: str = "w.yml") -> str:
    try:
        plan(text, platform, workflow)
    except cli.Exit as end:
        return f"{end.rc} {end.message}"
    return ""


Raw = dict[str, str | dict[str, str]]
Reader = Callable[[localci.Plan, localci.Lines, str, str, Raw], localci.Step | None]


def scanned(text: str) -> dict[str, tuple[int, int]]:
    """Each job's matrix rows (0: no matrix) and how many lines open a step, by a scan that shares
    nothing with the runner and reads no value: list items at six blanks, under ``jobs:``."""
    found: dict[str, tuple[int, int]] = {}
    job = ""
    for line in text.split("\njobs:\n", 1)[1].split("\n"):
        if re.match(r"  [^ #]", line):
            job = line.strip().rstrip(":")
            found[job] = (0, 0)
        elif part := re.fullmatch(r" +part: \[(.*)\]", line):
            found[job] = (len(part[1].split(",")), 0)
        elif line.startswith("      - "):
            found[job] = (found[job][0], found[job][1] + 1)
    return found


class Extraction(unittest.TestCase):
    """The issue's fixture (ludics#964): no step of a live workflow is lost. The runner reads as many
    steps in each job as ``scanned`` counts; each adds a planned step, a check of the box or a printed
    hosted-only notice, seen by reading it into an empty plan; every matrix row has all the planned
    steps of its job, in order; and the plan's notices and checks are those the steps added, each
    notice as often as it was added and each check once.

    BOUNDARY: it proves that no step is lost, never that one is read right, and it reads no step's
    value a second time. What a command, a block or an environment value reads as is pinned by the
    literal results in ``Boundary``."""

    CHECKOUT = "actions/checkout@v4"
    # Adds nothing: the notice of the step that requires that Bash 5 stands for its install.
    BASH5_INSTALL = (MACOS_WEEKLY, "repo", "Provision Bash 5 for the Bash 3.2 coverage helper's negative control")

    def lost(self, platform: str, text: str, reader: Reader = localci.read_step,
             after: Callable[[localci.Plan], localci.Plan] = lambda read: read) -> list[str]:
        """What the plan of ``text`` lost, with ``reader`` as the runner's and the plan altered by ``after``."""
        workflow = localci.WORKFLOWS[platform]
        seen: dict[str, list[tuple[Raw, localci.Step | None, localci.Plan]]] = {}

        def spy(into: localci.Plan, lines: localci.Lines, path: str, job: str, raw: Raw) -> localci.Step | None:
            alone = localci.Plan()
            seen.setdefault(job, []).append((raw, reader(alone, lines, path, job, raw), alone))
            return reader(into, lines, path, job, raw)

        with mock.patch.object(localci, "read_step", spy):
            read = after(plan(text, platform, workflow))
        left: list[str] = []
        planned = {job.key: [(step.name, step.always) for step in job.steps] for job in read.jobs}
        notices: list[str] = []
        checks = [localci.PYTHON.format(3, 12)]  # the runner's own floor
        for key, (rows, count) in scanned(text).items():
            if (workflow, key) in localci.HOSTED_JOBS:
                notices.append(f"{key} ({localci.HOSTED_JOBS[workflow, key]})")
                continue
            steps = seen.get(key, [])
            if len(steps) != count:
                left.append(f"{key}: {count} steps, {len(steps)} read")
            for raw, step, alone in steps:
                notices += alone.hosted
                checks += [check for check in alone.checks if check not in checks]
                excepted = raw.get("uses") == self.CHECKOUT or (workflow, key, raw.get("name")) == self.BASH5_INSTALL
                if not (step or alone.hosted or alone.checks or excepted):
                    left.append(f"{key}: nothing for {raw}")
                if localci.BASH5 in raw.get("env", {}) and not alone.hosted:
                    left.append(f"{key}: no notice of Bash 5 for {raw}")
            want = [(step.name, step.always) for _, step, _ in steps if step]
            for name in [f"{key}/{row}" for row in range(rows)] or [key]:
                if planned.pop(name, None) != want:
                    left.append(f"{name}: not its job's {len(want)} planned steps")
        left += [f"{name}: planned and not in the workflow" for name in planned]
        left += [f"hosted only: {read.hosted}, not {notices}"] if read.hosted != notices else []
        return left + ([f"checks: {read.checks}, not {checks}"] if read.checks != checks else [])

    def crowded(self, workflow: str) -> str:
        """The live workflow with more of what a membership test would miss: a command again under
        another environment, a second upload, and a second setup of a tool."""
        text = live(workflow)
        step = re.search(r"\n      - name: [^\n]*\n(?:        [^\n]*\n)*?        run: ship-pr/scripts/test-pr-review-base-red\.sh[^\n]*\n", text)
        assert step
        return text[:step.end()] + (
            "      - name: again\n        env:\n          SHIP_PR_TEST_JQ_EOL: crlf\n        run: ship-pr/scripts/test-pr-review-base-red.sh\n"
            "      - uses: actions/upload-artifact@v4\n        with:\n          name: more\n          path: more\n"
            "      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.14'\n") + text[step.end():]

    def test_every_step_of_the_live_workflows_is_accounted_for(self) -> None:
        for platform, workflow in localci.WORKFLOWS.items():
            text = live(workflow)
            self.assertGreater(sum(count for _, count in scanned(text).values()), 30)
            self.assertEqual(self.lost(platform, text), [])
            self.assertEqual(self.lost(platform, self.crowded(workflow)), [])
            with contextlib.chdir(ROOT), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(localci.run(["--platform", platform, "--list"]), 0)
            self.assertEqual(re.findall(r"^local-ci: hosted only: (.*)$", out.getvalue(), re.M), plan(text, platform, workflow).hosted)

    def test_whatever_is_dropped_from_the_plan_is_noticed(self) -> None:
        """The fixture's own control: each planned step of each row, each row, each notice and each check."""
        for platform, workflow in localci.WORKFLOWS.items():
            text = self.crowded(workflow)
            read = plan(text, platform, workflow)
            self.assertGreater(min(len(read.jobs), len(read.hosted), len(read.checks)), 2)
            fewer: list[tuple[str, localci.Plan]] = []
            for at, job in enumerate(read.jobs):
                fewer.append((job.key, replace(read, jobs=read.jobs[:at] + read.jobs[at + 1:])))
                fewer += [(f"{job.key}: {step.name}", replace(read, jobs=[
                    *read.jobs[:at], replace(job, steps=job.steps[:n] + job.steps[n + 1:]), *read.jobs[at + 1:]]))
                    for n, step in enumerate(job.steps)]
            fewer += [(line, replace(read, hosted=read.hosted[:n] + read.hosted[n + 1:])) for n, line in enumerate(read.hosted)]
            fewer += [(line, replace(read, checks=read.checks[:n] + read.checks[n + 1:])) for n, line in enumerate(read.checks)]
            for name, less in fewer:
                self.assertNotEqual(self.lost(platform, text, after=lambda _, less=less: less), [], f"{platform}: {name}")

    def test_a_reader_that_adds_nothing_for_a_step_is_noticed(self) -> None:
        """Its other control: a runner that forgets one kind of step, wherever the workflows have it."""
        def forgets(kind: Callable[[Raw, str], bool]) -> Reader:
            def reader(into: localci.Plan, lines: localci.Lines, path: str, job: str, raw: Raw) -> localci.Step | None:
                hosted, checks = list(into.hosted), list(into.checks)
                step = read_step(into, lines, path, job, raw)
                if kind(raw, path):
                    into.hosted[:], into.checks[:] = hosted, checks
                return step
            return reader

        read_step = localci.read_step
        kinds: tuple[tuple[str, tuple[str, ...], Callable[[Raw, str], bool]], ...] = (
            ("an upload's notice", ("ubuntu", "macos"), lambda raw, _: raw.get("uses") == localci.UPLOAD),
            ("a hosted-only step's notice", ("ubuntu",),
             lambda raw, path: any(raw.get("run") == run for of, _, run in localci.HOSTED_STEPS if of == path)),
            ("the Bash 5 notice", ("macos",), lambda raw, _: localci.BASH5 in raw.get("env", {})),
            ("a setup's check", ("ubuntu", "macos"), lambda raw, _: raw.get("uses") == "actions/setup-python@v5"),
        )
        for name, platforms, kind in kinds:
            for platform in platforms:
                with self.subTest(name, platform=platform):
                    self.assertNotEqual(self.lost(platform, live(localci.WORKFLOWS[platform]), forgets(kind)), [])
        raw_step = localci.raw_step
        for platform, workflow in localci.WORKFLOWS.items():
            skipped: list[Raw] = []

            def skips(lines: localci.Lines, skipped: list[Raw] = skipped) -> Raw | None:
                raw = raw_step(lines)
                if raw is not None and "run" in raw and not skipped:
                    skipped.append(raw)
                    return raw_step(lines)
                return raw

            with self.subTest("a step never read", platform=platform), mock.patch.object(localci, "raw_step", skips):
                self.assertRegex("\n".join(self.lost(platform, live(workflow))), r"\d+ steps, \d+ read")
                self.assertEqual(len(skipped), 1)

    def test_an_equivalent_spelling_loses_nothing(self) -> None:
        for platform, workflow in localci.WORKFLOWS.items():
            text = live(workflow)
            read = plan(text, platform, workflow)
            for name, more in (
                ("double quotes", re.sub(r"python-version: '([0-9.]+)'", r'python-version: "\1"', text)),
                ("a trailing comment", text.replace(f"uses: {self.CHECKOUT}\n", f"uses: {self.CHECKOUT} # pinned\n")),
            ):
                with self.subTest(name, platform=platform):
                    self.assertNotEqual(more, text)
                    self.assertEqual(self.lost(platform, more), [])
                    self.assertEqual(plan(more, platform, workflow), read)
            with self.subTest("the environment first", platform=platform):
                more = text.replace("\n    steps:\n", "\n    steps:\n      - env:\n          WORD: 'a' # why\n        run: echo first\n")
                self.assertNotEqual(more, text)
                self.assertEqual(self.lost(platform, more), [])

    def test_a_step_or_a_job_added_to_a_workflow_is_in_the_plan(self) -> None:
        for platform, workflow, anchor in (
            ("ubuntu", SKILL_SCRIPTS, "      - name: Exercise the idle-sleep job\n"),
            ("macos", MACOS_WEEKLY, "      - name: wake-lab idle\n"),
        ):
            text = live(workflow)
            self.assertEqual(text.count(anchor), 1)
            more = text.replace(anchor, "      - name: new\n        run: scripts/test-new.sh\n" + anchor)
            before, after = plan(text, platform, workflow), plan(more, platform, workflow)
            new = [step.run for job in after.jobs for step in job.steps]
            self.assertIn("scripts/test-new.sh", new)
            self.assertEqual(len(new), 1 + sum(len(job.steps) for job in before.jobs))
            job = (f"\n  added:\n    runs-on: {platform}-latest\n    timeout-minutes: 5\n    steps:\n"
                   "      - uses: actions/checkout@v4\n      - run: scripts/test-new.sh\n")
            self.assertEqual([j.key for j in plan(text.rstrip("\n") + job, platform, workflow).jobs][-1], "added")

    def test_the_hosted_only_list_cannot_outlive_what_it_excuses(self) -> None:
        text = live(SKILL_SCRIPTS)
        for gone, instead in (("  windows-driver:\n", "  windows-again:\n"),
                              ("--require-tools powershell", "--require-tools pwsh")):
            self.assertIn(gone, text)
            self.assertIn("no longer has" if "driver" in gone else "HOSTED_STEPS names a step", refusal(
                text.replace(gone, instead), "ubuntu", SKILL_SCRIPTS))

    def test_a_job_whose_header_is_not_read_is_refused_wherever_it_stands(self) -> None:
        """Else it is lines of the job above it, and above a hosted-only one's nothing reads them."""
        for platform, workflow, hosted in (("ubuntu", SKILL_SCRIPTS, "windows-driver"), ("ubuntu", SKILL_SCRIPTS, "changes"),
                                           ("macos", MACOS_WEEKLY, "report")):
            text = live(workflow)
            lines = text.split("\n")
            at = lines.index(f"  {hosted}:") + 1
            for header in ("  added: # new suite", '  "added":', "   added:"):
                with self.subTest(hosted, header=header):
                    more = "\n".join([*lines[:at], "    runs-on: x", header, *lines[at:]])
                    with self.assertRaises(cli.Exit) as caught:
                        plan(more, platform, workflow)
                    self.assertIn("a job's header outside the grammar", caught.exception.message)

    def test_the_matrix_rows_carry_their_own_shard(self) -> None:
        shards = [step.run for job in plan(live(MACOS_WEEKLY), "macos", MACOS_WEEKLY).jobs
                  for step in job.steps if job.key.startswith("fleet-worker/")]
        self.assertEqual([re.findall(r'"(\d+/\d+)"', run) for run in shards], [[f"{n}/6"] for n in range(6)])


class Boundary(unittest.TestCase):
    def test_the_fixture_itself_reads(self) -> None:
        job, = plan(WORKFLOW).jobs
        self.assertEqual(job.steps, [
            localci.Step("first", False, {}, "echo first"),
            localci.Step("second", True, {"WORD": "two words"}, 'echo "$WORD"\n\n# kept\necho done\n')])

    def test_each_form_of_a_value_reads_as_yaml_does(self) -> None:
        """The literal results ``Extraction`` leaves to this case."""
        for written, value in (
            ("plain", "plain"), ("two words", "two words"), ("two words # why", "two words"), ("a#b", "a#b"),
            ("it's", "it's"), ("1", "1"), ("./a/b", "./a/b"), ("${{ runner.temp }}/x", "/tmp/r/x"),
            ("'two words'", "two words"), ("'1' # why", "1"), ("'a # b'", "a # b"), ("'say \"x\"'", 'say "x"'), ("''", ""),
            ('"two words"', "two words"), ('"1" # why', "1"), ('"a # b"', "a # b"), ('"it\'s"', "it's"), ('""', ""),
            ("'${{ strategy.job-index }} of ${{ strategy.job-total }}'", "0 of 1"),
        ):
            with self.subTest(written):
                job, = plan(WORKFLOW.replace("'two words'", written)).jobs
                self.assertEqual(job.steps[1].env, {"WORD": value})
                first = "      - env:\n          WORD: " + written + "\n          MORE: b\n        run: echo first\n"
                job, = plan(WORKFLOW.replace("      - name: first\n        run: echo first\n", first)).jobs
                self.assertEqual(job.steps[0], localci.Step("echo first", False, {"WORD": value, "MORE": "b"}, "echo first"))
                if value:
                    job, = plan(WORKFLOW.replace("run: echo first", f"run: {written}")).jobs
                    self.assertEqual(job.steps[0], localci.Step("first", False, {}, value))

    def test_a_block_reads_line_for_line(self) -> None:
        body = "set -e\nif x; then\n  echo 'a' \"b\" # kept\nfi\n\ncat <<E\n  - name: no step\nE\necho ${{ runner.temp }}\n"
        written = "        run: |\n" + "".join(f"          {line}\n" if line else "\n" for line in body.splitlines()) + "\n"
        job, = plan(WORKFLOW.replace("        run: echo first\n", written)).jobs
        self.assertEqual(job.steps[0], localci.Step("first", False, {}, body.replace("${{ runner.temp }}", "/tmp/r")))
        self.assertEqual(len(job.steps), 2)

    def test_what_the_grammar_does_not_hold_is_refused(self) -> None:
        for old, new in (
            ("jobs:\n", "env:\n  A: b\njobs:\n"),
            ("jobs:\n", "defaults:\n  run:\n    shell: sh\njobs:\n"),
            ("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    continue-on-error: true\n"),
            ("    timeout-minutes: 5\n", ""),
            ("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    timeout-minutes: 6\n"),
            ("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    if: github.ref == 'x'\n"),
            ("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    needs: other\n"),
            ("ubuntu-latest", "ubuntu-24.04"),
            ("ubuntu-latest", "macos-latest"),
            ("actions/checkout@v4", "actions/checkout@v5"),
            ("actions/checkout@v4", "someone/else@v1"),
            ("actions/checkout@v4\n", "actions/checkout@v4\n        with:\n          ref: other\n"),
            ("        run: echo first\n", "        run: echo first\n        shell: sh\n"),
            ("        run: echo first\n", "        run: echo first\n        working-directory: x\n"),
            ("        run: echo first\n", "        run: echo first\n          and more\n"),
            ("        run: echo first\n", "        run: >\n          echo first\n"),
            ("        run: echo first\n", "        run: |-\n          echo first\n"),
            ("        run: echo first\n", '        run: "echo \\"first\\""\n'),
            ("        run: echo first\n", "        run: *first\n"),
            ("        run: echo first\n", ""),
            ("run: echo first", "run: echo ${{ github.sha }}"),
            ("run: echo first", "run: echo $GITHUB_SHA"),
            ("run: echo first", "run: brew install tmux"),
            ("run: echo first", "run: sudo apt-get install -y tmux"),
            ("if: ${{ !cancelled() }}", "if: ${{ always() }}"),
            ("if: ${{ !cancelled() }}", "if: failure() || cancelled()"),
            ("  one:\n", '  "one":\n'),
            ("  one:\n", "  one: # the first\n"),
            ("    name: the one\n", "\tname: the one\n"),
        ):
            with self.subTest(new=new):
                self.assertIn(old, WORKFLOW)
                self.assertRegex(refusal(WORKFLOW.replace(old, new, 1)), r"\A2 .*nothing was run")

    def test_setup_is_checked_on_the_box_and_never_run(self) -> None:
        tmux = next(text for text, check in localci.PROVISIONED.items() if check == localci.TMUX)
        block = "        run: |\n" + "".join(f"          {line}\n" for line in tmux.splitlines())
        read = plan(WORKFLOW.replace("        run: echo first\n", block).replace(
            "      - name: first\n", "      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.13'\n"
            "      - name: first\n"))
        self.assertEqual([step.name for step in read.jobs[0].steps], ["second"])
        self.assertEqual(read.checks, [localci.PYTHON.format(3, 12), localci.PYTHON.format(3, 13), localci.TMUX])
        self.assertIn("a command that provisions", refusal(WORKFLOW.replace(
            "        run: echo first\n", block + "          brew install jq\n")))


class Run(unittest.TestCase):
    def drive(self, text: str, *args: str, system: str = "Linux", checks: str = "true") -> tuple[int, str]:
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="utf-8")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".yml") as workflow, contextlib.chdir(ROOT), \
                mock.patch.dict(localci.WORKFLOWS, ubuntu=workflow.name), mock.patch.object(localci, "PYTHON", checks), \
                mock.patch.object(localci.host, "system", return_value=system), contextlib.redirect_stdout(out):
            workflow.write(text)
            workflow.flush()
            rc = cli.main_guard("local-ci", localci.run, ["--platform", "ubuntu", *args])
            out.flush()
        return rc, raw.getvalue().decode()

    def test_a_pass_ends_with_the_runner_sentinel_and_leaves_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(tempfile, "tempdir", temp):
            rc, out = self.drive(WORKFLOW)
            self.assertEqual(os.listdir(temp), [])
        self.assertEqual((rc, out.splitlines()[-1]), (0, "local-ci: exit: 0"), out)
        self.assertIn("two words\ndone\n", out)

    def test_a_job_has_none_of_the_callers_selectors(self) -> None:
        """An exported shard would pass half a suite, and the leg with it."""
        step = "run: echo first; echo \"shard=[${SHIP_PR_TEST_SHARD-}] home=[${HOME:+set}]\""
        with mock.patch.dict(os.environ, SHIP_PR_TEST_SHARD="0/2"):
            rc, out = self.drive(WORKFLOW.replace("run: echo first", step, 1))
        self.assertEqual(rc, 0, out)
        self.assertIn("\nshard=[] home=[set]\n", out)

    def test_a_command_outside_ascii_runs_as_written(self) -> None:
        rc, out = self.drive(WORKFLOW.replace("run: echo first", "run: echo caf\u00e9 | wc -c", 1))
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"\n *6\n")

    def test_a_failed_step_skips_the_next_plain_one_and_is_named(self) -> None:
        text = WORKFLOW.replace("run: echo first", "run: echo first; false").replace(
            "      # a comment\n", "      - name: skipped one\n        run: echo never-printed\n")
        rc, out = self.drive(text)
        self.assertEqual(rc, 1, out)
        self.assertEqual(out.splitlines()[-2:], ["local-ci: FAILED one: first (exit 1)", "local-ci: exit: 1"])
        self.assertNotIn("\nnever-printed", out)
        self.assertIn("two words", out, "an !cancelled() step runs whatever failed")

    def test_a_steps_first_failing_line_ends_it(self) -> None:
        rc, out = self.drive(WORKFLOW.replace('          echo "$WORD"\n', "          false\n"))
        self.assertEqual(rc, 1, out)
        self.assertNotIn("\ndone\n", out)

    def test_each_job_is_printed_whole_in_the_plans_order(self) -> None:
        job = WORKFLOW[WORKFLOW.index("    name: the one"):]
        text = WORKFLOW.replace("run: echo first", "run: sleep 1; echo slow") + "  two:\n" + job
        rc, out = self.drive(text, "--jobs", "2")
        self.assertEqual(rc, 0, out)
        self.assertLess(out.index("local-ci: two passed"), out.index("local-ci: one passed"))
        self.assertLess(out.index("\nslow\n"), out.index("==== two"))

    def test_a_job_past_its_cap_is_ended_with_its_tree_and_failed(self) -> None:
        with tempfile.TemporaryDirectory() as temp, contextlib.chdir(ROOT), \
                mock.patch.object(localci, "CAP", 1 / 60), contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO())):
            pid = os.path.join(temp, "pid")
            step = localci.Step("stuck", False, {}, f"sleep 300 & echo $! > {pid}; wait")
            failed = localci.run_jobs([localci.Job("one", 1, {}, [step])], 1, temp)
            with open(pid, encoding="utf-8") as f:
                child = int(f.read())
        self.assertEqual(len(failed), 1)
        self.assertRegex(failed[0], r"\Aone: ")
        self.assertFalse(running(child))  # a zombie a container's PID 1 never reaps has ended too

    def test_a_box_that_fails_a_check_runs_no_job(self) -> None:
        rc, out = self.drive(WORKFLOW, checks="echo python3 is too old; false")
        self.assertEqual((rc, out.splitlines()[-1]), (1, "local-ci: exit: 1"), out)
        self.assertIn("local-ci: FAILED box check: echo python3 is too old", out)
        self.assertNotIn("==== one", out)

    def test_another_boxs_platform_is_refused(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            rc, out = self.drive(WORKFLOW, system="Darwin")
        self.assertEqual(rc, 2, out)
        self.assertIn("runs on Linux, and this box is Darwin", err.getvalue())
        self.assertNotIn("exit: ", out)


if __name__ == "__main__":
    unittest.main()

"""The integration loop's legs (ludics#964): what the runner takes from the live workflows, what it
refuses to read, and how it runs a plan."""

import contextlib
import io
import os
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, localci
from ludics.checkprompts.registers import MACOS_WEEKLY, SKILL_SCRIPTS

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


Items = list[str]


def scanned(text: str) -> dict[str, tuple[int, Items]]:
    """Each job's matrix rows and step items, by a scan that shares nothing with the reader: a line
    that opens a list item at six blanks under ``jobs:``, given as its whole item's text."""
    found: dict[str, tuple[int, Items]] = {}
    job = ""
    for line in text.split("\njobs:\n", 1)[1].split("\n"):
        if re.match(r"  [^ #]", line):
            job = line.strip().rstrip(":")
            found[job] = (0, [])
        elif part := re.fullmatch(r" +part: \[(.*)\]", line):
            found[job] = (len(part[1].split(",")), found[job][1])
        elif line.startswith("      - "):
            found[job][1].append(line)
        elif job and found[job][1] and not re.match(r" {0,9}#", line):
            found[job][1][-1] += "\n" + line
    return found


def wanted(item: str) -> tuple[str, str, dict[str, str]]:
    """The item's kind (``uses`` or ``run``), its action or whole command, and its env."""
    head = re.search(r"(?:^      - |\n        )(uses|run): (.*)", item)
    assert head, item
    text = head[2]
    if text == "|":
        lines = item[head.end() + 1:].split("\n")
        ends = next((n for n, line in enumerate(lines) if line and not line.startswith(" " * 10)), len(lines))
        text = "\n".join(line[10:] for line in lines[:ends]).rstrip("\n") + "\n"
    env = re.search(r"\n        env:\n((?: {10}.*\n?)+)", item)
    pairs = [line.strip().split(": ", 1) for line in env[1].splitlines()] if env else []
    return head[1], text, {name: value.strip("'\"") for name, value in pairs if name != localci.BASH5}


class Extraction(unittest.TestCase):
    """The issue's fixture: every step of the live workflows, in every matrix row, is in the plan, one
    planned step each and in order; or stood in for by a check of the box, or printed as hosted-only."""

    # What stands in for each action, said here again: the reader's own table would excuse its own gap.
    CHECKS = {"actions/checkout@v4": "", "actions/upload-artifact@v4": "", "actions/setup-python@v5": localci.PYTHON,
              "./.github/actions/setup-jq": localci.JQ, "./.github/actions/setup-tmux": localci.TMUX}

    def unaccounted(self, read: localci.Plan, workflow: str, text: str) -> list[str]:
        planned = {job.key: [(step.run, step.env) for step in job.steps] for job in read.jobs}
        left: list[str] = []
        for key, (rows, items) in scanned(text).items():
            if (workflow, key) in localci.HOSTED_JOBS:
                left += [] if any(line.startswith(f"{key} (") for line in read.hosted) else [key]
                continue
            for row in range(rows or 1):
                steps = planned.pop(f"{key}/{row}" if rows else key, [])
                for item in items:
                    kind, command, env = wanted(item)
                    for name, value in (("strategy.job-index", str(row)), ("strategy.job-total", str(rows or 1)), ("runner.temp", "/tmp/r")):
                        command = command.replace("${{ " + name + " }}", value)
                        env = {k: v.replace("${{ " + name + " }}", value) for k, v in env.items()}
                    if kind == "uses":
                        version = re.search(r"python-version: '?([0-9]+)\.([0-9]+)", item)
                        check = self.CHECKS[command].format(*version.groups()) if version else self.CHECKS[command]
                        known = not check or check in read.checks
                    elif command in localci.PROVISIONED:
                        check = localci.PROVISIONED[command]
                        known = not check or check in read.checks
                    elif (workflow, key, command) in localci.HOSTED_STEPS:
                        known = (workflow, key, command) in read.excused
                    else:
                        known = bool(steps) and steps.pop(0) == (command, env)
                    if not known:
                        left.append(f"{key}/{row}: {item}")
                left += [f"{key}/{row}: planned and not in the workflow: {run}" for run, _ in steps]
        return left + list(planned)

    def test_every_step_of_the_live_workflows_is_accounted_for(self) -> None:
        for platform, workflow in localci.WORKFLOWS.items():
            text = live(workflow)
            self.assertGreater(sum(len(items) for _, items in scanned(text).values()), 30)
            self.assertEqual(self.unaccounted(plan(text, platform, workflow), workflow, text), [])

    def test_a_step_a_row_or_a_check_dropped_from_the_plan_is_noticed(self) -> None:
        """The fixture's own control: each planned step of each row, and each box check, dropped in turn,
        with a repeated command under another env and a new setup action among them."""
        repeated = "      - name: again\n        env:\n          SHIP_PR_TEST_JQ_EOL: crlf\n        run: ship-pr/scripts/test-pr-review-base-red.sh\n"
        setup = "      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.14'\n"
        for platform, workflow in localci.WORKFLOWS.items():
            text = live(workflow)
            step = re.search(r"\n      - name: [^\n]*\n(?:        [^\n]*\n)*?        run: ship-pr/scripts/test-pr-review-base-red\.sh[^\n]*\n", text)
            assert step
            text = text[:step.end()] + repeated + setup + text[step.end():]
            read = plan(text, platform, workflow)
            self.assertEqual(self.unaccounted(read, workflow, text), [])
            self.assertIn(localci.PYTHON.format(3, 14), read.checks)
            for at, job in enumerate(read.jobs):
                for n in range(len(job.steps)):
                    fewer = replace(job, steps=job.steps[:n] + job.steps[n + 1:])
                    less = replace(read, jobs=[*read.jobs[:at], fewer, *read.jobs[at + 1:]])
                    self.assertNotEqual(self.unaccounted(less, workflow, text), [], f"{job.key}: {job.steps[n].run}")
            for check in read.checks[1:]:  # the first is the runner's own floor, which no step asks for
                less = replace(read, checks=[c for c in read.checks if c != check])
                self.assertNotEqual(self.unaccounted(less, workflow, text), [], check)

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
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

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

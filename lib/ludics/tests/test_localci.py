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
    nothing with the runner and reads no value: under ``jobs:``, list items at six blanks and the
    ``part`` list at eight, whatever the order of the job's keys."""
    rows: dict[str, int] = {}
    steps: dict[str, int] = {}
    job = ""
    for line in text.split("\njobs:\n", 1)[1].split("\n"):
        if re.match(r"  [^ #]", line):
            job = line.strip().rstrip(":")
            rows[job] = steps[job] = 0
        elif line.startswith("        part: ["):
            rows[job] = line.count(",") + 1
        elif line.startswith("      - "):
            steps[job] += 1
    return {key: (rows[key], steps[key]) for key in rows}


def unchanged(read: localci.Plan) -> localci.Plan:
    return read


def lost(platform: str, workflow: str, text: str, reader: Reader = localci.read_step,
         after: Callable[[localci.Plan], localci.Plan] = unchanged) -> list[str]:
    """The issue's fixture (ludics#964): the steps of a workflow that its plan lost. The runner reads as
    many steps in each job as ``scanned`` counts. Each, read into an empty plan, adds exactly one of
    a planned step, a check of the box and a hosted-only notice; one that requires a real Bash 5 adds
    its planned step and its notice, and the checkout and that Bash's install add nothing. Every matrix
    row has all the planned steps of its job, in order. The plan's notices and checks are those the
    steps added, each notice as often as it was added and each check once.

    BOUNDARY: it proves that no step is lost, never that one is read right, and it reads no step's
    value a second time. What a command, a block or an environment value reads as is pinned by the
    literal results in ``Boundary``. The live workflows are only read, by ``Extraction``; every
    control has its own input, in ``Controls``.

    ``reader`` stands in for the runner's own, and ``after`` alters the plan: the controls' two ways in."""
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
            added = (step is not None, bool(alone.checks), bool(alone.hosted))
            if localci.BASH5 in raw.get("env", {}):
                known = added == (True, False, True)
            elif str(raw.get("uses")).startswith("actions/checkout@") or "brew install bash\n" in str(raw.get("run")):
                known = not any(added)
            else:
                known = sum(added) == 1
            if not known:
                left.append(f"{key}: (planned, checked, noticed) is {added} for {raw}")
        want = [(step.name, step.always) for _, step, _ in steps if step]
        for name in [f"{key}/{row}" for row in range(rows)] or [key]:
            if planned.pop(name, None) != want:
                left.append(f"{name}: not its job's {len(want)} planned steps")
    left += [f"{name}: planned and not in the workflow" for name in planned]
    left += [f"hosted only: {read.hosted}, not {notices}"] if read.hosted != notices else []
    return left + ([f"checks: {read.checks}, not {checks}"] if read.checks != checks else [])


class Extraction(unittest.TestCase):
    def test_every_step_of_the_live_workflows_is_accounted_for(self) -> None:
        for platform, workflow in localci.WORKFLOWS.items():
            text = (ROOT / workflow).read_text(encoding="utf-8")
            self.assertTrue(all(count for _, count in scanned(text).values()))
            self.assertEqual(lost(platform, workflow, text), [])
            with contextlib.chdir(ROOT), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(localci.run(["--platform", platform, "--list"]), 0)
            self.assertEqual(re.findall(r"^local-ci: hosted only: (.*)$", out.getvalue(), re.M), plan(text, platform, workflow).hosted)


def provisioned(check: str) -> str:
    """The ``run`` block of the command that ``check`` stands in for."""
    text = next(text for text, stands in localci.PROVISIONED.items() if stands == check)
    return "        run: |\n" + "".join(f"          {line}\n" for line in text.splitlines())


STRATEGY = "    strategy:\n      fail-fast: false\n      matrix:\n        part: [0, 1, 2]\n"
AGAIN = "      - name: again\n        env:\n          WORD: 'b'\n"
# Every kind of step the runner reads, with what a membership test would miss: a command again under
# another environment, an upload again, and a second setup of a tool.
EVERY_KIND = f"""\
name: w
on: push
jobs:
  one:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.13'
      - uses: actions/setup-python@v5
        with:
          python-version: '3.14'
      - name: tmux
{provisioned(localci.TMUX)}      - name: Bash 5
{provisioned("")}      - name: again
        run: scripts/a.sh
{AGAIN}        run: scripts/a.sh
      - name: of a pull request
        if: {localci.PULL_REQUEST}
        run: scripts/changed.sh HEAD^1
      - run: scripts/only-hosted.sh
      - name: over a real Bash 5
        env:
          {localci.BASH5}: '1'
        run: scripts/b.sh
      - uses: actions/upload-artifact@v4
        with:
          name: logs
          path: logs
      - uses: actions/upload-artifact@v4
        with:
          name: logs
          path: logs
  hosted:
    runs-on: windows-latest
    timeout-minutes: 5
    steps:
      - run: echo elsewhere
  rows:
    runs-on: ubuntu-latest
    timeout-minutes: 5
{STRATEGY}    steps:
      - uses: actions/checkout@v4
      - name: a shard
        run: scripts/c.sh "${{{{ strategy.job-index }}}}/${{{{ strategy.job-total }}}}"
      - name: last
        if: ${{{{ !cancelled() }}}}
        run: |
          echo done
"""


class Controls(unittest.TestCase):
    """The fixture's controls, all over EVERY_KIND, and what the runner says of the lists it excuses."""

    def setUp(self) -> None:
        patch = mock.patch.multiple(localci, HOSTED_JOBS={("w.yml", "hosted"): "why"},
                                    HOSTED_STEPS={("w.yml", "one", "scripts/only-hosted.sh"): "why"})
        patch.start()
        self.addCleanup(patch.stop)

    def lost(self, text: str = EVERY_KIND, reader: Reader = localci.read_step,
             after: Callable[[localci.Plan], localci.Plan] = unchanged) -> list[str]:
        return lost("ubuntu", "w.yml", text, reader, after)

    def test_a_workflow_with_every_kind_of_step_loses_nothing(self) -> None:
        self.assertEqual(scanned(EVERY_KIND), {"one": (0, 12), "hosted": (0, 1), "rows": (3, 3)})
        self.assertEqual(self.lost(), [])

    def test_whatever_is_dropped_from_the_plan_is_noticed(self) -> None:
        """Each row, each planned step of each row, each notice and each check."""
        read = plan(EVERY_KIND)
        self.assertEqual([len(job.steps) for job in read.jobs], [3, 2, 2, 2])
        self.assertEqual((len(read.hosted), len(read.checks)), (6, 4))
        fewer = [(line, replace(read, hosted=read.hosted[:n] + read.hosted[n + 1:])) for n, line in enumerate(read.hosted)]
        fewer += [(line, replace(read, checks=read.checks[:n] + read.checks[n + 1:])) for n, line in enumerate(read.checks)]
        for at, job in enumerate(read.jobs):
            before, below = read.jobs[:at], read.jobs[at + 1:]
            fewer.append((job.key, replace(read, jobs=before + below)))
            fewer += [(f"{job.key}: {step.name}", replace(read, jobs=[
                *before, replace(job, steps=job.steps[:n] + job.steps[n + 1:]), *below])) for n, step in enumerate(job.steps)]
        for name, less in fewer:
            with self.subTest(name):
                self.assertNotEqual(self.lost(after=lambda _, less=less: less), [])

    def test_whatever_the_reader_forgets_of_a_step_is_noticed(self) -> None:
        """Each outcome of each step alone, so the notice of a real Bash 5 is kept while its command
        is dropped, and the other way round."""
        read_step = localci.read_step
        noticed: list[str] = []
        for at in range(15):
            for what in ("planned", "checks", "hosted"):
                calls: list[Raw] = []
                had: list[bool] = []

                def forgets(into: localci.Plan, lines: localci.Lines, path: str, job: str, raw: Raw, at: int = at, what: str = what,
                            calls: list[Raw] = calls, had: list[bool] = had) -> localci.Step | None:
                    calls.append(raw)
                    mine = (len(calls) - 1) // 2 == at  # the fixture reads each step twice
                    checks, hosted = list(into.checks), list(into.hosted)
                    step = read_step(into, lines, path, job, raw)
                    if mine and what == "planned":
                        had.append(step is not None)
                        return None
                    if mine:
                        now, was = (into.checks, checks) if what == "checks" else (into.hosted, hosted)
                        had.append(now != was)
                        now[:] = was
                    return step

                left = self.lost(reader=forgets)
                self.assertEqual(len(calls), 30)
                if any(had):
                    with self.subTest(what, step=calls[2 * at]):
                        self.assertNotEqual(left, [])
                        noticed.append(what)
        self.assertEqual({what: noticed.count(what) for what in noticed}, {"planned": 5, "checks": 3, "hosted": 5})

    def test_a_step_never_read_is_noticed(self) -> None:
        raw_step = localci.raw_step
        skipped: list[Raw] = []

        def skips(lines: localci.Lines) -> Raw | None:
            raw = raw_step(lines)
            if raw is not None and raw.get("name") == "again" and not skipped:
                skipped.append(raw)
                return raw_step(lines)
            return raw

        with mock.patch.object(localci, "raw_step", skips):
            self.assertIn("one: 12 steps, 11 read", self.lost())

    def test_an_equivalent_spelling_loses_nothing(self) -> None:
        last = EVERY_KIND.replace(STRATEGY, "") + STRATEGY
        for name, text in (
            ("double quotes", EVERY_KIND.replace("'3.13'", '"3.13"')),
            ("a trailing comment", EVERY_KIND.replace("checkout@v4\n", "checkout@v4 # pinned\n")),
            ("the environment first", EVERY_KIND.replace(AGAIN, "      - env:\n          WORD: 'b'\n        name: again\n")),
            ("the strategy last", last),
        ):
            with self.subTest(name):
                self.assertNotEqual(text, EVERY_KIND)
                self.assertEqual(self.lost(text), [])
                self.assertEqual(plan(text), plan(EVERY_KIND))
        heredoc = "          cat <<E\n          part: [0, 1]\n          - uses: x\n            part: [0, 1]\n          E\n"
        self.assertEqual(self.lost(EVERY_KIND.replace("          echo done\n", heredoc)), [])

    def test_a_step_or_a_job_added_to_a_workflow_is_in_the_plan(self) -> None:
        def commands(text: str) -> list[str]:
            return [step.run for job in plan(text).jobs for step in job.steps]

        new = "      - name: new\n        run: scripts/test-new.sh\n"
        more = EVERY_KIND.replace(AGAIN, new + AGAIN)
        self.assertEqual(self.lost(more), [])
        self.assertEqual(sorted(commands(more)), sorted([*commands(EVERY_KIND), "scripts/test-new.sh"]))
        more = EVERY_KIND + "  added:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n" + new
        self.assertEqual(self.lost(more), [])
        self.assertEqual([job.key for job in plan(more).jobs][-1], "added")
        self.assertEqual(commands(more), [*commands(EVERY_KIND), "scripts/test-new.sh"])

    def test_the_hosted_only_list_cannot_outlive_what_it_excuses(self) -> None:
        for gone, why in (("  hosted:\n", "no longer has"), ("scripts/only-hosted.sh", "HOSTED_STEPS names a step")):
            self.assertIn(gone, EVERY_KIND)
            self.assertIn(why, refusal(EVERY_KIND.replace(gone, gone.replace("hosted", "other"))))

    def test_a_job_whose_header_is_not_read_is_refused_wherever_it_stands(self) -> None:
        """Else it is lines of the job above it, and above a hosted-only one's nothing reads them."""
        for above in ("  one:\n", "  hosted:\n", "  rows:\n"):
            for header in ("  added: # new suite", '  "added":', "   added:"):
                with self.subTest(above, header=header):
                    self.assertIn(above, EVERY_KIND)
                    self.assertIn("a job's header outside the grammar", refusal(
                        EVERY_KIND.replace(above, f"{above}    runs-on: x\n{header}\n")))

    def test_the_matrix_rows_carry_their_own_shard(self) -> None:
        self.assertEqual([job.steps[0].run for job in plan(EVERY_KIND).jobs if job.key.startswith("rows/")],
                         [f'scripts/c.sh "{row}/3"' for row in range(3)])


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
            ("if: ${{ !cancelled() }}", "if: ${{ github.event_name == 'pull_request' }}"),
            ("actions/checkout@v4\n", f"actions/checkout@v4\n        if: {localci.PULL_REQUEST}\n"),
            ("  one:\n", '  "one":\n'),
            ("  one:\n", "  one: # the first\n"),
            ("    name: the one\n", "\tname: the one\n"),
        ):
            with self.subTest(new=new):
                self.assertIn(old, WORKFLOW)
                self.assertRegex(refusal(WORKFLOW.replace(old, new, 1)), r"\A2 .*nothing was run")

    def test_setup_is_checked_on_the_box_and_never_run(self) -> None:
        block = provisioned(localci.TMUX)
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
                mock.patch.object(localci, "CAP", 1 / 60), \
                contextlib.redirect_stdout(io.TextIOWrapper(raw := io.BytesIO())) as out:
            pid = os.path.join(temp, "pid")
            step = localci.Step("stuck", False, {}, f"sleep 300 & echo $! > {pid}; wait")
            failed = localci.run_jobs([localci.Job("one", 1, {}, [step])], 1, temp)
            with open(pid, encoding="utf-8") as f:
                child = int(f.read())
        self.assertEqual(len(failed), 1)
        self.assertRegex(failed[0], r"\Aone: ")
        out.flush()
        self.assertRegex(raw.getvalue().decode(), r"local-ci: the job's cap of [0-9.]+s reached: ")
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

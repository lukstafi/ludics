"""One platform's CI jobs, read from this checkout's own workflow and run on this box (ludics#964).

    scripts/py -m ludics.localci --platform ubuntu|macos [--jobs N] [--list]

The integration loop's two legs (``.github/integration-legs``) run this at each merged tip. ``ubuntu``
is every job a push runs in skill-scripts.yml, ``macos`` every job of macos-weekly.yml, less HOSTED
below, which every run prints. ``--list`` prints the plan and runs nothing. So a step added to a
workflow is in the leg from its own merge on: no list of suites is kept here.

THE BOUNDARY (closed). This is not a YAML parser. It reads the shapes those two files use, and
anything else is refused (exit 2) before anything runs, with its line:
- top-level keys TOP; job keys at two blanks, a job's keys at four, a step's at six and eight;
- a value on its key's line: plain (cut at `` #``), or quoted with no escape inside; a ``run: |``
  block; ``matrix: part: [...]``; one level of ``env``/``with`` entries. No other flow, anchor, folded
  or continued value, and no key twice;
- the ``if`` texts of ALWAYS, of PULL_REQUEST (that step is a pull request's, so the leg notes it and
  does not run it), and none; cijobs.CONDITION beside ``needs: changes`` on a job (the
  classification is a pull request's, so a leg runs every job, as a push does);
- the expressions strategy.job-index, strategy.job-total and runner.temp, and no ``GITHUB_`` or
  ``RUNNER_`` name in a command: the runner sets none;
- the actions of ACTIONS, and a command that provisions the image (INSTALLS) only as a text of
  PROVISIONED, with the box check that stands in for it, if any.

THE BOX. Setup is checked, never installed: the checks of the steps planned run once, first, and one
that fails is a red leg naming it. A platform that is not the box's own is refused.

THE RUN. A matrix row is a job of its own, and ``--jobs`` of them run at once, by default WIDTH's
share of the box's CPUs: the declared command names no width, since that is a fact of the box. Every
job reads this one checkout, and of the caller's environment only the names of ENVIRONMENT, so no
exported shard, case list or cut narrows a suite here. A step is a ``bash -e`` of its own with stdin empty; one with no ``if``
is skipped after a failure in its job. A job past CAP times its ``timeout-minutes`` is ended with its
process group (fleetworker/group.py, which also ends it when this process is killed) and failed; the
cap is a backstop for a wedged job, wider than CI's since jobs share the box. Each job's output is
printed whole, in the plan's order, then one line per failed step, and last the runner sentinel
``local-ci: exit: <n>`` (fleetworker/execution.py): 0, or 1 when a check or a job failed. What it
writes is a fresh temporary directory, removed at the end: the jobs' scripts and logs, and what
stands in for ``runner.temp``.
"""

import os
import platform as host
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from ludics import cijobs, cli
from ludics.checkprompts.registers import MACOS_WEEKLY, SKILL_SCRIPTS
from ludics.fleetworker import group

USAGE = "usage: scripts/py -m ludics.localci --platform ubuntu|macos [--jobs N] [--list]"
WIDTH = 4  # CPUs per job run at once: a suite is processes of its own, and a slot shares the box
CAP = 3
ENVIRONMENT = ("HOME", "LANG", "LC_ALL", "LC_CTYPE", "LOGNAME", "PATH", "SHELL", "SSH_AUTH_SOCK", "TERM", "TMPDIR", "TZ",
               "USER", "XDG_RUNTIME_DIR")
WORKFLOWS = {"ubuntu": SKILL_SCRIPTS, "macos": MACOS_WEEKLY}
SYSTEMS = {"ubuntu": "Linux", "macos": "Darwin"}
# What only GitHub's runners judge: (workflow, job) and (workflow, job, command). One the workflow no
# longer has is refused, so the list cannot outlive what it excuses.
HOSTED_JOBS: Mapping[tuple[str, str], str] = {
    (SKILL_SCRIPTS, "changes"): "pull requests only",
    (SKILL_SCRIPTS, "windows-driver"): "needs Windows",
    (MACOS_WEEKLY, "report"): "reports the scheduled run",
}
HOSTED_STEPS: Mapping[tuple[str, str, str], str] = {
    (SKILL_SCRIPTS, "lint", "scripts/preflight.sh --require-tools powershell"): "needs pwsh, which the fleet's Linux boxes lack",
}
UPLOAD = "actions/upload-artifact@v4"

PYTHON = """python3 -c 'import sys; sys.exit("python3 is %d.%d, older than {0}.{1}" % sys.version_info[:2] if sys.version_info < ({0}, {1}) else 0)'"""
TMUX = "command -v tmux"
JQ = "scripts/preflight.sh --require-tools jq-version"
# Each action, with the ``with`` keys it may carry and the box check that stands in for it.
ACTIONS: Mapping[str, tuple[frozenset[str], str]] = {
    "actions/checkout@v4": (frozenset(("fetch-depth",)), ""),
    "actions/setup-python@v5": (frozenset(("python-version",)), PYTHON),
    "./.github/actions/setup-jq": (frozenset(), JQ),
    "./.github/actions/setup-tmux": (frozenset(), TMUX),
    UPLOAD: (frozenset(("name", "path", "if-no-files-found")), ""),
}
# mac-studio, the macOS leg's standby, has no Homebrew Bash, and installing one there would change what
# every ``env bash`` script on that box runs. The suite uses a real Bash 5 where it finds one.
BASH5 = "RUN_BASH32_TEST_REQUIRE_BASH5"
HOSTED_BASH5 = "a real Bash 5 is required on GitHub's runner alone"
INSTALLS = re.compile(r"\b(?:brew|apt|apt-get|sudo|pip|pip3)\b")
PROVISIONED: Mapping[str, str] = {
    """set -e
brew list tmux >/dev/null 2>&1 || brew install tmux
command -v tmux && command -v jq
""": TMUX,
    """set -e
brew list bash >/dev/null 2>&1 || brew install bash
bash5="$(brew --prefix bash)/bin/bash"
"$bash5" --version | head -n 1
""": "",
}

TOP = frozenset(("name", "on", "permissions", "concurrency", "jobs"))
JOB_KEYS = frozenset(("name", "needs", "if", "runs-on", "timeout-minutes", "strategy", "env", "steps"))
STEP_KEYS = frozenset(("name", "if", "uses", "with", "env", "run", "timeout-minutes"))
ALWAYS = "${{ !cancelled() }}"
PULL_REQUEST = "${{ !cancelled() && github.event_name == 'pull_request' }}"
AFTER_FAILURE = "failure() || cancelled()"
KEY = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*):(?: +(.*))?")
PLAIN = re.compile(r"[^\s\[\]{}&*!|>%@`'\"#,?:-].*")
PARTS = re.compile(r"\[[0-9]+(?:, [0-9]+)*\]")
RUNNER_NAME = re.compile(r"\b(?:GITHUB|RUNNER)_")


@dataclass(frozen=True)
class Step:
    name: str
    always: bool
    env: dict[str, str]
    run: str


@dataclass(frozen=True)
class Job:
    key: str  # the workflow's, with /<index> for a matrix row
    minutes: int
    env: dict[str, str]
    steps: list[Step]


@dataclass(frozen=True)
class Plan:
    jobs: list[Job] = field(default_factory=list[Job])
    checks: list[str] = field(default_factory=list[str])
    hosted: list[str] = field(default_factory=list[str])
    excused: set[tuple[str, str, str]] = field(default_factory=set[tuple[str, str, str]])  # the HOSTED_STEPS met


class Lines:
    """A job's lines. Comments and blank lines are passed over, except inside a block."""

    def __init__(self, where: str, lines: list[str]) -> None:
        self.where, self.lines, self.at = where, lines, 0

    def refuse(self, why: str) -> cli.Exit:
        line = self.lines[self.at] if self.at < len(self.lines) else ""
        return cli.Exit(2, f"{self.where}: {why}: {line.strip()!r}; nothing was run (localci.py, THE BOUNDARY)")

    def peek(self) -> tuple[int, str] | None:
        while self.at < len(self.lines):
            line = self.lines[self.at]
            text = line.lstrip(" ")
            if text and not text.startswith("#"):
                return len(line) - len(text), text.rstrip()
            self.at += 1
        return None

    def block(self, indent: int) -> str:
        """The ``|`` block under the key just read, its lines indented ``indent``."""
        out: list[str] = []
        while self.at < len(self.lines):
            line = self.lines[self.at]
            if line.strip() and not line.startswith(" " * indent):
                break
            out.append(line[indent:])
            self.at += 1
        while out and not out[-1].strip():
            out.pop()
        if not out:
            raise self.refuse("an empty block")
        return "\n".join(out) + "\n"

    def scalar(self, text: str) -> str:
        if text[:1] in ("'", '"'):
            quoted = re.fullmatch(r"(['\"])((?:(?!\1)[^\\])*)\1(?: +#.*)?", text)
            if not quoted:
                raise self.refuse("a quoted value outside the grammar")
            return quoted[2]
        plain = re.split(r"\s#", text, maxsplit=1)[0].rstrip()
        if plain == ALWAYS or plain.startswith("${{ "):
            return plain
        if not (PLAIN.fullmatch(plain) or plain.startswith("./")) or re.search(r":(?:\s|$)", plain):
            raise self.refuse("a value outside the grammar")
        return plain

    def entry(self, indent: int, keys: frozenset[str] | None, seen: Mapping[str, object]) -> tuple[str, str] | None:
        """The next ``key: value`` at ``indent`` (the value as written), or None at a lesser one."""
        head = self.peek()
        if head is None or head[0] < indent:
            return None
        found = KEY.fullmatch(head[1]) if head[0] == indent else None
        if not found:
            raise self.refuse("a line outside the grammar")
        if (keys is not None and found[1] not in keys) or found[1] in seen:
            raise self.refuse(f"an unknown or repeated key {found[1]}")
        self.at += 1
        return found[1], found[2] or ""

    def mapping(self, indent: int) -> dict[str, str]:
        out: dict[str, str] = {}
        while (pair := self.entry(indent, None, out)) is not None:
            out[pair[0]] = self.scalar(pair[1])
        if not out:
            raise self.refuse("an empty mapping")
        return out


def matrix(lines: Lines) -> int:
    """``strategy``: fail-fast off and one ``part`` list; the number of its rows."""
    seen: dict[str, str] = {}
    while (pair := lines.entry(6, frozenset(("fail-fast", "matrix")), seen)) is not None:
        seen[pair[0]] = pair[1]
        if pair[0] == "matrix":
            part = lines.entry(8, frozenset(("part",)), {})
            if pair[1] or part is None or not PARTS.fullmatch(part[1]) or lines.entry(8, frozenset(), {}):
                raise lines.refuse("a matrix other than one part list")
            seen["rows"] = part[1]
    if seen.get("fail-fast") != "false" or "rows" not in seen:
        raise lines.refuse("a strategy other than fail-fast: false over one part list")
    return seen["rows"].count(",") + 1


def raw_step(lines: Lines) -> dict[str, str | dict[str, str]] | None:
    head = lines.peek()
    if head is None or head[0] < 6:
        return None
    if head[0] != 6 or not head[1].startswith("- "):
        raise lines.refuse("a line outside the grammar")
    # The item's first key, read as its others are.
    lines.lines[lines.at] = "        " + head[1][2:]
    out: dict[str, str | dict[str, str]] = {}
    while (pair := lines.entry(8, STEP_KEYS, out)) is not None:
        key, value = pair
        if key in ("env", "with"):
            if value:
                raise lines.refuse(f"{key} with a value on its line")
            out[key] = lines.mapping(10)
        elif key == "run" and value == "|":
            out[key] = lines.block(10)
        else:
            out[key] = lines.scalar(value)
    return out


def texts(value: str | dict[str, str] | None) -> dict[str, str]:
    return value if isinstance(value, dict) else {}


def resolve(where: str, text: str, row: int, rows: int, temp: str) -> str:
    for name, value in (("strategy.job-index", str(row)), ("strategy.job-total", str(rows)), ("runner.temp", temp)):
        text = text.replace("${{ " + name + " }}", value)
    if "${{" in text:
        raise cli.Exit(2, f"{where}: an expression outside the grammar: {text.strip()!r}; nothing was run")
    return text


def read_job(plan: Plan, workflow: str, key: str, body: list[str], platform: str, temp: str) -> None:
    lines = Lines(f"{workflow}: job {key}", list(body))
    seen: dict[str, str] = {}
    env: dict[str, str] = {}
    steps: list[dict[str, str | dict[str, str]]] = []
    rows = 0
    while (pair := lines.entry(4, JOB_KEYS, seen)) is not None:
        name, value = pair
        seen[name] = value
        if name in ("strategy", "env", "steps") and value:
            raise lines.refuse(f"{name} with a value on its line")
        if name == "strategy":
            rows = matrix(lines)
        elif name == "env":
            env = lines.mapping(6)
        elif name == "steps":
            while (step := raw_step(lines)) is not None:
                steps.append(step)
        elif name not in ("name", "if"):
            seen[name] = lines.scalar(value)
    if lines.peek() is not None:
        raise lines.refuse("a line outside the grammar")
    if seen.get("runs-on") != f"{platform}-latest":
        raise lines.refuse(f"runs-on {seen.get('runs-on')} is neither {platform}-latest nor listed in HOSTED_JOBS")
    if ("needs" in seen or "if" in seen) and (
            seen.get("needs") != "changes" or "if: " + seen.get("if", "") != cijobs.CONDITION.format(job=key)):
        raise lines.refuse("a condition or a dependency other than the classification's")
    if not re.fullmatch(r"[1-9][0-9]*", seen.get("timeout-minutes", "")) or not steps:
        raise lines.refuse("a job with no timeout-minutes or no steps")
    planned = [step for raw in steps if (step := read_step(plan, lines, workflow, key, raw)) is not None]
    if not planned:
        raise lines.refuse("a job with nothing to run")
    where = lines.where
    for row in range(rows or 1):
        def there(values: Mapping[str, str], row: int = row) -> dict[str, str]:
            return {name: resolve(where, value, row, rows or 1, temp) for name, value in values.items()}

        plan.jobs.append(Job(f"{key}/{row}" if rows else key, int(seen["timeout-minutes"]), there(env), [
            Step(s.name, s.always, there(s.env), resolve(where, s.run, row, rows or 1, temp)) for s in planned]))


def read_step(plan: Plan, lines: Lines, workflow: str, job: str, raw: dict[str, str | dict[str, str]]) -> Step | None:
    """The step to run, or None for one that is a check of the box or judged by GitHub alone."""
    run, uses, condition = raw.get("run"), raw.get("uses"), raw.get("if")
    name = str(raw.get("name") or run or uses).strip().split("\n")[0]
    said = lines.where + f", step {name!r}"

    def refuse(why: str) -> cli.Exit:
        return cli.Exit(2, f"{said}: {why}; nothing was run (localci.py, THE BOUNDARY)")

    if (run is None) == (uses is None) or not isinstance(run or uses, str):
        raise refuse("exactly one of run and uses")
    if condition == PULL_REQUEST and uses is None:
        plan.hosted.append(f"{job}: {name} (pull requests only)")
        return None
    if condition not in (None, ALWAYS) and not (condition == AFTER_FAILURE and uses == UPLOAD):
        raise refuse(f"an if outside the grammar: {condition}")
    if isinstance(uses, str):
        extra = texts(raw.get("with"))
        if uses not in ACTIONS or not extra.keys() <= ACTIONS[uses][0] or "env" in raw:
            raise refuse(f"an action outside the grammar: {uses} {' '.join(extra)}")
        check = ACTIONS[uses][1]
        if check == PYTHON:
            version = re.fullmatch(r"([0-9]+)\.([0-9]+)", extra.get("python-version", ""))
            if not version:
                raise refuse("a python-version other than <major>.<minor>")
            check = PYTHON.format(*version.groups())
        if uses == UPLOAD:
            plan.hosted.append(f"{job}: {name} (uploads to the run)")
        if check and check not in plan.checks:
            plan.checks.append(check)
        return None
    assert isinstance(run, str)
    if "with" in raw or "timeout-minutes" in raw:
        raise refuse("a key a command cannot carry here")
    if (check := PROVISIONED.get(run)) is not None:
        if check and check not in plan.checks:
            plan.checks.append(check)
        return None
    if (why := HOSTED_STEPS.get((workflow, job, run))) is not None:
        plan.hosted.append(f"{job}: {name} ({why})")
        plan.excused.add((workflow, job, run))
        return None
    if INSTALLS.search(run) or RUNNER_NAME.search(run):
        raise refuse("a command that provisions the image or reads the runner's own names")
    env = texts(raw.get("env"))
    if BASH5 in env:
        plan.hosted.append(f"{job}: {BASH5} ({HOSTED_BASH5})")
    return Step(name, condition == ALWAYS, {key: value for key, value in env.items() if key != BASH5}, run)


def read_plan(platform: str, workflow: str, text: str, temp: str) -> Plan:
    """The platform's jobs in the workflow's order, or ``Exit`` 2."""
    if "\t" in text or "\r" in text:
        raise cli.Exit(2, f"{workflow}: a tab or a carriage return; nothing was run (localci.py, THE BOUNDARY)")
    tops = [line.split(":")[0] for line in text.split("\n") if line and line[0] not in " #"]
    if not set(tops) <= TOP or len(set(tops)) != len(tops):
        raise cli.Exit(2, f"{workflow}: top-level keys other than {' '.join(sorted(TOP))}, once each; nothing was run")
    plan = Plan(checks=[PYTHON.format(3, 12)])
    blocks = cijobs.job_blocks(text)
    hosted = {job: why for (path, job), why in HOSTED_JOBS.items() if path == workflow}
    if missing := sorted(hosted.keys() - blocks.keys()):
        raise cli.Exit(2, f"{workflow}: HOSTED_JOBS names {' '.join(missing)}, which it no longer has; nothing was run")
    for key, body in blocks.items():
        # A header JOB does not read is in the block above it, a hosted-only job's too.
        if key and (header := next((line for line in body if re.match(r" {1,3}[^ #]", line)), "")):
            raise Lines(f"{workflow}: jobs", [header]).refuse("a job's header outside the grammar")
        if not key:
            if (stray := Lines(f"{workflow}: jobs", body)).peek() is not None:
                raise stray.refuse("a line outside the grammar")
        elif key in hosted:
            plan.hosted.append(f"{key} ({hosted[key]})")
        else:
            read_job(plan, workflow, key, body, platform, temp)
    if not plan.jobs or plan.excused != {entry for entry in HOSTED_STEPS if entry[0] == workflow}:
        raise cli.Exit(2, f"{workflow}: no job to run, or HOSTED_STEPS names a step it no longer has; nothing was run")
    return plan


def script(job: Job, failures: str) -> str:
    """The job as one bash script: its steps in order, each failed one named in ``failures``."""
    out = [f"export {name}={shlex.quote(value)}" for name, value in job.env.items()] + ["failed="]
    for step in job.steps:
        name = shlex.quote(step.name)
        env = "".join(f"{key}={shlex.quote(value)} " for key, value in step.env.items())
        out += [
            f"printf '\\n== %s: %s\\n' {job.key} {name}",
            "if [ -n \"$failed\" ]; then echo 'skipped: a step before it failed'; else" if not step.always else "if :; then",
            f"  {env}bash -e -c {shlex.quote(step.run)} </dev/null",
            "  rc=$?",
            f"  if [ $rc -ne 0 ]; then failed=1; printf '%s: %s (exit %s)\\n' {job.key} {name} $rc >>{shlex.quote(failures)}; fi",
            "fi",
        ]
    return "\n".join([*out, '[ -z "$failed" ]', ""])


def environment() -> dict[str, str]:
    return {name: os.environ[name] for name in ENVIRONMENT if name in os.environ}


def run_jobs(jobs: list[Job], width: int, temp: str) -> list[str]:
    """Run them, ``width`` at once; the failed steps and jobs, a line each."""
    # A signal to this process group reaches every job's wrapper, which ends the job's own.
    wrapper = [os.path.join("scripts", "py"), "-m", "ludics.localci", "--group"]
    waiting, printed = list(enumerate(jobs)), 0
    running: dict[int, tuple[subprocess.Popen[bytes], float]] = {}
    ended: dict[int, int] = {}
    failed: list[str] = []

    def file(index: int, kind: str) -> str:
        return os.path.join(temp, f"job-{index}.{kind}")

    while printed < len(jobs):
        while waiting and len(running) < width:
            index, job = waiting.pop(0)
            with open(file(index, "sh"), "w", encoding="utf-8") as f:
                f.write(script(job, file(index, "failed")))
            with open(file(index, "log"), "wb") as log:
                running[index] = (subprocess.Popen([*wrapper, str(CAP * 60 * job.minutes), file(index, "sh")],
                                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                                   env=environment()), time.monotonic())
            cli.say(f"local-ci: {job.key} started")
        for index, (child, since) in list(running.items()):
            if (rc := child.poll()) is not None:
                del running[index]
                ended[index] = rc
                cli.say(f"local-ci: {jobs[index].key} {'passed' if rc == 0 else f'FAILED (exit {rc})'} after {time.monotonic() - since:.0f}s")
        while printed in ended:
            cli.say(f"\n==== {jobs[printed].key}")
            sys.stdout.flush()
            with open(file(printed, "log"), "rb") as log:
                shutil.copyfileobj(log, sys.stdout.buffer)
            sys.stdout.buffer.flush()
            if ended[printed]:
                named: list[str] = []
                if os.path.exists(file(printed, "failed")):
                    with open(file(printed, "failed"), encoding="utf-8") as f:
                        named = f.read().splitlines()
                if ended[printed] == 124:
                    named.append(f"{jobs[printed].key}: ended at {CAP} times its {jobs[printed].minutes} minutes")
                failed += named or [f"{jobs[printed].key}: exit {ended[printed]}"]
            printed += 1
        sys.stdout.flush()
        time.sleep(0.2)
    return failed


def run_group(seconds: str, path: str) -> int:
    """A job's wrapper: its script in a process group of its own, under the deadline."""
    outcome = group.run(["bash", path], float(seconds), "local-ci", cli.say,
                        reap="nothing a job starts outlives it", bound="the job's cap of")
    match outcome:
        case group.Exited(code=code):
            return code
        case group.Expired():
            return 124
        case group.Killed(signum=signum) | group.Interrupted(signum=signum):
            return 128 + signum


def run(args: list[str]) -> int:
    if len(args) == 3 and args[0] == "--group":
        return run_group(args[1], args[2])
    platform, width, listing = "", max(1, (os.cpu_count() or 1) // WIDTH), False
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--list":
            listing = True
        elif arg == "--platform" and rest and rest[0] in WORKFLOWS:
            platform = rest.pop(0)
        elif arg == "--jobs" and rest and re.fullmatch(r"[1-9][0-9]*", rest[0]):
            width = int(rest.pop(0))
        else:
            cli.exit_with(2, USAGE)
    if not platform:
        cli.exit_with(2, USAGE)
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    os.chdir(root)
    workflow = WORKFLOWS[platform]
    try:
        with open(workflow, encoding="utf-8", newline="") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        cli.exit_with(2, f"cannot read {workflow}: {exc}")
    temp = "RUNNER_TEMP" if listing else os.path.realpath(tempfile.mkdtemp(prefix="local-ci."))
    try:
        plan = read_plan(platform, workflow, text, temp)
        cli.say(f"local-ci: {len(plan.jobs)} {platform} jobs of {workflow}, {width} at once on {os.cpu_count()} CPUs")
        for line in plan.hosted:
            cli.say(f"local-ci: hosted only: {line}")
        for check in plan.checks:
            cli.say(f"local-ci: box check: {check}")
        if listing:
            for job in plan.jobs:
                cli.say(f"{job.key} ({job.minutes} minutes)")
                for step in job.steps:
                    cli.say(f"  {step.name}{'' if step.always else ' (skipped after a failure)'}: {step.run.strip()}")
            return 0
        if host.system() != SYSTEMS[platform]:
            cli.exit_with(2, f"--platform {platform} runs on {SYSTEMS[platform]}, and this box is {host.system()}; nothing was run")
        sys.stdout.flush()
        failed = [f"box check: {check}" for check in plan.checks
                  if subprocess.run(["bash", "-e", "-o", "pipefail", "-c", check], stdin=subprocess.DEVNULL, env=environment(),
                                    check=False).returncode]
        failed = failed or run_jobs(plan.jobs, width, temp)
        for line in failed:
            cli.say(f"local-ci: FAILED {line}")
        cli.say(f"local-ci: exit: {1 if failed else 0}")
        return 1 if failed else 0
    finally:
        if not listing:
            shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(cli.main("local-ci", run))

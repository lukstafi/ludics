"""Which jobs of skill-scripts.yml a pull request may skip (#938).

    scripts/py -m ludics.cijobs (--base REF [--head REF] | --paths PATH ...) [--output FILE]

The workflow's ``changes`` job runs this and appends ``skip= <job> <job> `` to $GITHUB_OUTPUT: job
keys, each with a blank on both sides. A skippable job carries CONDITION with its own key. So a
missing output (the step failed, ``changes`` did not run) RUNS the job, and only a finished
classification that names the job skips it. ``--output`` is only ever appended to, as the runner's
own file needs, so it does not take fleetworker/outputs.py's OUTPUT RULE: nothing is replaced.
Nothing here applies to a push or a dispatch, where ``changes`` does not run and every job does.

THE BOUNDARY (closed). A path is decided by the first line that fits, and a path that none fits is
UNDECIDED, which skips nothing at all, whatever else the diff holds:
- a unit module or a harness, ``lib/ludics/tests/*.py``: the package jobs;
- any other suite of the suite map's set: the jobs that run it, and each job running a suite that
  names the file outside its comments (a library that suites source, a suite another one reads);
- a module of the suite map, or a path below its ``issue-wave/templates/``: the jobs that run a suite
  of the lines ``ludics.owed`` selects for the change, parts included, and the package jobs;
- a path of READ_BY below: the jobs that run the suites named there, and the package jobs;
- any other Markdown file: none (the ``prompts`` job, never skipped, reads those).
An empty diff is undecided too. A deleted or renamed-away module or suite is on no list, so it is
undecided. The map is its author's reading of the call paths, and a job skipped on a line that is
too short goes red only on main, where every job runs. test_cijobs.py holds one floor under it: a
module whose line reaches no suite job is imported by no module, dispatch aside, whose line does.

What a job runs is read from the workflow's own text, not from a table here: the suite paths on the
job's lines that are not comments, and for HOSTILE_RUNNER every suite it repeats. PACKAGE_JOBS
run for every decided path that is not such a Markdown file. Refused (exit 2): a job that reads the
classification in any other form, a skippable job that names no suite and is no package job, and an
unreadable map, workflow or suite. The step then fails and writes no output, so every job runs, and the
red ``changes`` check says why.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase

from ludics import cli, owed
from ludics.checkprompts import suitemap as sm
from ludics.checkprompts.bytes_view import u
from ludics.checkprompts.registers import SKILL_SCRIPTS
from ludics.checkprompts.tree import Report, Tree
from ludics.prreview.core import shell_quote

USAGE = "usage: scripts/py -m ludics.cijobs (--base REF [--head REF] | --paths PATH ...) [--output FILE]"
PACKAGE_JOBS = frozenset(("python", "python-unit"))
PR_REVIEW = "ship-pr/scripts/test-pr-review-*.sh"
HOSTILE_RUNNER = "ship-pr/scripts/run-pr-review-hostile.sh"
# Files no suite-map line can name, each with the suites that run or read the live file. The unit
# modules may read any of them. A file is listed only once its readers have been looked up.
READ_BY: Mapping[str, tuple[str, ...]] = {
    # The launcher's suite extracts and executes its install loops.
    "README.md": (owed.FLEET,),
    # test_cijobs.py and test_owed.py judge the map in it.
    "lib/ludics/README.md": (),
    # test_fleetworker_wave.py renders briefs with it as their project part.
    ".github/wave-brief.md": (),
    # The merge suite's builds ask its real `execution slot --probe`. The other suites that name
    # these two shims plant a stand-in under the same name.
    "issue-wave/scripts/fleet-worker.sh": (
        owed.FLEET, "issue-wave/scripts/test-fleet-execution.py", "issue-wave/scripts/test-cache-misses.py",
        "ship-pr/scripts/test-pr-review-merge.sh"),
    "ship-pr/scripts/pr-review.sh": (PR_REVIEW,),
    "scripts/wake-lab-idle.sh": ("scripts/test-wake-lab-idle.sh",),
    # Read by check-prompts and by the unit shards' runner.
    "scripts/prompt-word-ceilings.txt": (),
    "scripts/python-test-cuts.txt": (),
    "scripts/python-timings.py": (),
    "scripts/run-python-tests.py": (),
}

JOB = re.compile(r"  ([A-Za-z0-9_-]+):")
NEEDS = re.compile(r"    needs:.*\bchanges\b")
CONDITION = "if: ${{{{ !cancelled() && !contains(needs.changes.outputs.skip, ' {job} ') }}}}"


@dataclass(frozen=True)
class Jobs:
    """The skippable jobs, each with the suites it runs, and every such suite's ``code``."""

    suites: Mapping[str, frozenset[str]]
    texts: Mapping[str, str]

    def running(self, suites: set[str]) -> frozenset[str]:
        return frozenset(job for job, own in self.suites.items() if own & suites)


def code(text: str) -> str:
    """The lines that are not comments, by the ``#`` of shell, Python and PowerShell."""
    return "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))


def job_blocks(text: str) -> dict[str, list[str]]:
    """Each job's lines, by its key, in the workflow's order; those under ``jobs:`` before the first
    key are under ``""``. A column-0 comment ends nothing (localci.py reads the text with its comments)."""
    blocks: dict[str, list[str]] = {}
    block: list[str] = []
    in_jobs = False
    for line in text.split("\n"):
        if line and line[0] not in " #":
            in_jobs = line == "jobs:"
            block = blocks.setdefault("", []) if in_jobs else []
        elif in_jobs and (key := JOB.fullmatch(line)):
            block = blocks.setdefault(key[1], [])
        else:
            block.append(line)
    return blocks


def read_jobs(tree: Tree) -> Jobs:
    text = tree.read(SKILL_SCRIPTS)
    if text is None:
        cli.exit_with(2, "cannot read", SKILL_SCRIPTS)
    blocks = job_blocks(code(text))
    known = sm.suites(tree)
    suites: dict[str, frozenset[str]] = {}
    for job, lines in blocks.items():
        reads = [line.strip() for line in lines if "needs.changes" in line or NEEDS.match(line)]
        if not reads:
            continue
        # Any other form could skip the job on a missing output, or on a push, where the job it
        # needs is itself skipped.
        if sorted(reads) != [CONDITION.format(job=job), "needs: changes"]:
            cli.exit_with(2, f"job {job} must read the classification as exactly 'needs: changes' and",
                          CONDITION.format(job=job))
        words = {word.removeprefix("./") for line in lines for word in line.split()}
        own = {suite for suite in known if suite in words}
        if HOSTILE_RUNNER in words:
            own |= {suite for suite in known if fnmatchcase(suite, PR_REVIEW)}
        if not own and job not in PACKAGE_JOBS:
            cli.exit_with(2, f"job {job} can be skipped but names no suite, so nothing says when it must run")
        suites[job] = frozenset(own)
    if not suites or not PACKAGE_JOBS <= suites.keys():
        cli.exit_with(2, f"no skippable jobs, or no {' and '.join(sorted(PACKAGE_JOBS))}, in", SKILL_SCRIPTS)
    texts: dict[str, str] = {}
    for suite in sorted({suite for own in suites.values() for suite in own}):
        # Read as empty, it would seem to source nothing, and its job could be skipped.
        if (source := tree.read(suite)) is None:
            cli.exit_with(2, "cannot read", suite)
        texts[suite] = code(source)
    return Jobs(suites, texts)


def reached(change: owed.Change, diff: list[owed.Change], tree: Tree, mapping: sm.SuiteMap,
            jobs: Jobs) -> frozenset[str] | None:
    """The skippable jobs this path reaches, or None when that is undecided."""
    path = change.path
    known = sm.suites(tree)
    module = path.removeprefix(sm.PACKAGE + "/")
    if path.startswith(owed.UNITS) and path.endswith(".py"):
        return PACKAGE_JOBS
    if path in known:
        name = path.rsplit("/", 1)[-1]
        return PACKAGE_JOBS | jobs.running({path} | {s for s, text in jobs.texts.items() if name in text})
    keys: list[str] = []
    if path.startswith(sm.TEMPLATES) and sm.TEMPLATES in mapping:
        keys = [sm.TEMPLATES]
    elif module != path and module in mapping:
        keys = owed.module_keys(change, module, mapping, diff)
    if keys:
        return PACKAGE_JOBS | jobs.running({run[0] for key in keys for run in mapping[key]})
    if path in READ_BY:
        return PACKAGE_JOBS | jobs.running({s for s in known if any(fnmatchcase(s, g) for g in READ_BY[path])})
    return frozenset() if path.endswith(".md") else None


def skippable(diff: list[owed.Change], tree: Tree, mapping: sm.SuiteMap, jobs: Jobs) -> list[str]:
    """The jobs the whole diff leaves out, in the workflow's order; each path's reading is printed."""
    run: set[str] = set()
    if not diff:
        cli.say("no changed path: every job runs")
        run |= jobs.suites.keys()
    for change in diff:
        found = reached(change, diff, tree, mapping, jobs)
        run |= jobs.suites.keys() if found is None else found
        reading = "undecided, every job runs" if found is None else " ".join(sorted(found)) or "no skippable job"
        cli.say(f"{shell_quote(u(change.path))}: {reading}")
    return [job for job in jobs.suites if job not in run]


def run(args: list[str]) -> int:
    output = None
    if len(args) >= 2 and args[-2] == "--output":
        args, output = args[:-2], args[-1]
    if not args or args[0] not in ("--base", "--paths"):
        cli.exit_with(2, USAGE)
    tree = Tree(".")
    mapping = sm.read_suite_map(Report(actions=False), tree)
    if mapping is None:
        cli.exit_with(2, "invalid suite map, nothing classified")
    skip = skippable(owed.changes(args), tree, mapping, read_jobs(tree))
    line = "skip=" + "".join(f" {job}" for job in skip) + " "
    cli.say(line)
    if output is not None:
        with open(output, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli.main("cijobs", run))

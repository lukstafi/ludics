"""Which jobs of skill-scripts.yml a pull request may skip (#938).

    scripts/py -m ludics.cijobs (--base REF [--head REF] | --paths PATH ...) [--output FILE]

The workflow's ``changes`` job runs this and appends two lines to $GITHUB_OUTPUT. ``units=none`` says that
the diff adds or changes no unit module and ``units=some`` that it does: TRACE_STEP and TRACE_DEPTH, which the
``python`` job alone may carry, read it, so only a finished classification keeps the trace (suitetrace.py, THE
CHANGED MODULES) from running. ``skip= <job> <job> `` has job keys, each with a blank on both sides. A skippable job carries CONDITION with its own key. So a
missing output (the step failed, ``changes`` did not run) RUNS the job, and only a finished
classification that names the job skips it. ``--output`` is only ever appended to, as the runner's
own file needs, so it does not take fleetworker/outputs.py's OUTPUT RULE: nothing is replaced.
Nothing here applies to a push or a dispatch, where ``changes`` does not run and every job does.

THE BOUNDARY (closed). A path is decided by the first line that fits, and a path that none fits is
UNDECIDED, which skips nothing at all, whatever else the diff holds:
- a path of ``EVERY``: every job, whatever its line in the suite map says, which is for a worker's own
  runs (#2182). The workflow can change how any job runs, and preflight.sh's tables say which files the
  lint job judges and which guards ``owed`` prints, so a full run judges a change to either;
- a unit module or a harness, ``lib/ludics/tests/*.py``: the package jobs;
- any other suite of the suite map's set: the jobs that run it, and each job running a suite that
  names the file outside its comments (a library that suites source, a suite another one reads);
- a module of the suite map, or a path below its ``issue-wave/templates/``: the jobs that run a suite
  of the lines ``ludics.owed`` selects for the change, parts included, and the package jobs;
- a file the suite map names outside its modules (``FILES`` in checkprompts/suitemap.py): the jobs
  that run a suite of its line, and the package jobs, whose unit modules may read any of them. A
  Markdown file that a unit module reads is one (#2110);
- any other Markdown file: none (the ``prompts`` job, never skipped, reads those).
Of the package jobs, ``python`` runs pyright, and that trace, of files that pyright reads too. So a path in one of these lines runs it only
when ``owed.INPUTS`` says that pyright reads the path: a file below lib/ that is no Markdown, say, and no script.
An empty diff is undecided too. A deleted or renamed-away module or suite is on no list, so it is
undecided. The map is its author's reading of the call paths, and a job skipped on a line that is
too short goes red only on main, where every job runs. test_cijobs.py holds one floor under it: a
module whose line reaches no suite job is imported by no module, dispatch aside, whose line does.
Another holds the Markdown the unit modules open: a tracked file that a ``join`` or ``joinpath`` call
there spells in literal arguments from the checkout's root runs the package jobs. A path built any
other way is not seen.

What a job runs is read from the workflow's own text, not from a table here: the suite paths on the
job's lines that are not comments, and for owed.HOSTILE_RUNNER every suite it repeats. Refused (exit 2): a job that reads the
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
PYRIGHT_JOB = "python"
EVERY = (SKILL_SCRIPTS, owed.PREFLIGHT)
JOB = re.compile(r"  ([A-Za-z0-9_-]+):")
NEEDS = re.compile(r"    needs:.*\bchanges\b")
CONDITION = "if: ${{{{ !cancelled() && !contains(needs.changes.outputs.skip, ' {job} ') }}}}"


# Not `== 'some'`: a missing output runs the trace, as it runs a job.
TRACED = "github.event_name == 'pull_request' && needs.changes.outputs.units != 'none'"
TRACE_STEP = f"if: ${{{{ !cancelled() && {TRACED} }}}}"
TRACE_DEPTH = f"fetch-depth: ${{{{ {TRACED} && 2 || 1 }}}}"  # 2 has the merge ref's first parent, the base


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


def words(lines: list[str]) -> set[str]:
    """What a job's lines can name a suite or a runner by."""
    return {word.removeprefix("./") for line in lines for word in line.split()}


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
        own_reads = {TRACE_STEP, TRACE_DEPTH} if job == PYRIGHT_JOB else set[str]()
        if sorted(line for line in reads if line not in own_reads) != [CONDITION.format(job=job), "needs: changes"]:
            cli.exit_with(2, f"job {job} must read the classification as exactly 'needs: changes' and",
                          CONDITION.format(job=job))
        named = words(lines)
        own = {suite for suite in known if suite in named}
        if owed.HOSTILE_RUNNER in named:
            own |= {suite for suite in known if fnmatchcase(suite, owed.PR_REVIEW)}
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


def package_jobs(path: str, tree: Tree) -> frozenset[str]:
    return PACKAGE_JOBS if owed.reads(owed.PYRIGHT, "", path, tree) else PACKAGE_JOBS - {PYRIGHT_JOB}


def unit_modules(diff: list[owed.Change], tree: Tree) -> list[str]:
    """The unit modules here that the diff adds or changes."""
    return sorted({change.path for change in diff if change.path.startswith(owed.UNITS)} & {*sm.suites(tree)})


def reached(change: owed.Change, diff: list[owed.Change], tree: Tree, mapping: sm.SuiteMap,
            jobs: Jobs) -> frozenset[str] | None:
    """The skippable jobs this path reaches, or None when that is undecided."""
    path = change.path
    known = sm.suites(tree)
    module = path.removeprefix(sm.PACKAGE + "/")
    if path in EVERY:
        return None
    if path.startswith(owed.UNITS) and path.endswith(".py"):
        return package_jobs(path, tree)
    if path in known:
        name = path.rsplit("/", 1)[-1]
        return package_jobs(path, tree) | jobs.running({path} | {s for s, text in jobs.texts.items() if name in text})
    keys: list[str] = []
    if path.startswith(sm.TEMPLATES) and sm.TEMPLATES in mapping:
        keys = [sm.TEMPLATES]
    elif path in sm.FILES and path in mapping:
        keys = [path]
    elif module != path and module in mapping:
        keys = owed.module_keys(change, module, mapping, diff)
    if keys:
        return package_jobs(path, tree) | jobs.running({run[0] for key in keys for run in mapping[key]})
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
    diff = owed.changes(args)
    skip = skippable(diff, tree, mapping, read_jobs(tree))
    lines = "units=" + ("some" if unit_modules(diff, tree) else "none"), "skip=" + "".join(f" {job}" for job in skip) + " "
    for line in lines:
        cli.say(line)
    if output is not None:
        with open(output, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli.main("cijobs", run))

"""The Bash 5 table of a pull request: each suite it owes, the CI job that ran it, and the link (#2123).

    scripts/py -m ludics.bash5 <pr>      (owner/name#N, or N in the checkout of the PR's own branch)

Joins three readings: the runs ``ludics.owed`` selects for the diff from the merge base with
the tip GitHub gives for the PR's base branch, the jobs of skill-scripts.yml that name each run, and
the check runs at the PR's head. Run it from the root of a clean checkout of that head which has
fetched that tip. The table goes to stdout, as Markdown for the PR body.

THE TABLE IS WHOLE OR NOT PRINTED. A run is recorded only by a job that concluded ``success`` at the
head. When any owed run has no such job, stdout stays empty and stderr names each one, with its job:
missing (no check run), skipped, still running, red, or stopped. Every job that names a suite is
asked, and of several check runs of one job (the pull request's and a dispatch's) a red one or an
unfinished one counts before a green one, and a green one before a skipped or stopped one.

Boundary (closed):
- A job runs a suite when a line of it that is no comment holds the suite's path as a word, which
  registers.py's fixture register holds each suite to. Pyright, the unit modules and the hostile
  runner are found by their own word in the same way.
- A matrix job is placed by its cut list: the launcher by section and the unit modules by name, as
  their runners cut them; ``owed`` places the hostile runner's shard itself. A diff under lib/ owes
  every unit module too, so every shard, in a row beside those of the modules ``owed`` names.
- A pull request's jobs run on its merge with the base branch, at a base this does not know. Where the
  base moved an owed run to another job after the merge base, or removed or renamed its suite or one of
  its owed sections, whether it ran is not known, so the run is named as unrecorded.
- Where the base only moved it to another shard of the same matrix (#2175), every shard is its record: all
  green in one workflow run, which has one tree and so one cut list, they ran the whole suite. The row
  names them all. A red or unfinished shard at the head counts first here too, whichever run it is of,
  and shards that are green in different runs are no record. A cut that moves and leaves the run in its
  shard is no such move. A run owed whole (the launcher's suite, every unit module) is moved when any of
  its parts is, though its jobs keep their names: of two runs on different cuts, each may lack a part.
- Every run ``owed`` selects is compared so and has its own row. Of a run owed whole (the launcher's
  suite, pyright, every unit module) the record is that the whole ran, whatever parts the merge holds.
- The suites are the commit's. One that stands in the checkout alone, untracked or ignored, is refused.
- What ``owed`` does not select is not here, and the changed paths it maps to no suite are listed
  under the table. The Git Bash and macOS runs are no jobs of skill-scripts.yml, and not here either.

Exit: 0 with the table, 1 when it would not be whole, 2 for a usage error, a checkout that is not
the PR's head, holds a suite the head does not, or lacks the base's tip, or a head the base already holds, 3 when GitHub did not answer.
"""

import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace

from ludics import cijobs, cli, owed, proc
from ludics.checkprompts import suitemap as sm
from ludics.checkprompts.bytes_view import lat, u
from ludics.checkprompts.registers import SKILL_SCRIPTS
from ludics.checkprompts.tree import Report, Tree
from ludics.prreview import budget
from ludics.prreview.branchtip import REF_JQ, encode_ref
from ludics.prreview.checkruns import conclusion_class
from ludics.prreview.clock import clock_from_env, plain_sleep
from ludics.prreview.core import GhOk, GhSession, load_config, pr_arg, shell_quote
from ludics.prreview.shtext import tab_fields

USAGE = "usage: scripts/py -m ludics.bash5 <pr>"
UNIT_RUNNER = "scripts/run-python-tests.py"
UNIT_CUTS = "scripts/python-test-cuts.txt"
ALL_UNITS = "every unit module"
INDEX, TOTAL = "${{ strategy.job-index }}", "${{ strategy.job-total }}"
PR_JQ = '[(.head.sha // "-"), (.base.ref // "-")] | @tsv'
CHECKS_JQ = ('.check_runs[] | select(.app.slug == "github-actions")'
             ' | [.name, (.conclusion // "pending"), (.html_url // "-"), (.id | tostring),'
             ' (.check_suite.id | tostring)] | @tsv')
# What a job's check runs come to, the class that counts first at the top.
STANDINGS = {"red": "is red", "pending": "is still running", "success": "", "skipped": "was skipped",
             "neutral": "concluded neutral", "nogo": "was stopped"}


@dataclass(frozen=True)
class Job:
    name: str
    template: str  # the workflow's own text, which names a matrix that was skipped whole
    bounds: tuple[str, ...] = ()  # the cuts around the shard, where the owed run is that range itself


@dataclass(frozen=True)
class Plan:
    """Which job runs what, as one version of the workflow and the cut lists say."""

    names: Mapping[str, str]
    words: Mapping[str, set[str]]
    cuts: Mapping[str, list[str]]
    sections: Mapping[str, int]  # the launcher's, in its order, each with its shard
    paths: Collection[str]  # every file of the commit

    def jobs(self, word: str, shard: int | None = None) -> list[Job]:
        """The jobs that name the word; of a matrix, that shard or every one. A matrix is a job that
        names a runner with a cut list, and its other suites run in each shard."""
        found: list[Job] = []
        for key, own in self.words.items():
            if word not in own:
                continue
            name = self.names[key]
            at = next((cuts for runner, cuts in self.cuts.items() if runner in own), None)
            if at is None:
                found.append(Job(name, name))
                continue
            for i in range(len(at) + 1) if shard is None else [shard]:
                own_name = name.replace(INDEX, str(i)).replace(TOTAL, str(len(at) + 1))
                found.append(Job(own_name, name))
        return found


type Row = tuple[str, list[Job]]


@dataclass(frozen=True)
class Check:
    conclusion: str
    url: str
    rid: int
    run: int  # its check suite: one per workflow run, whose later attempts test the same tree


def plan_of(workflow: str, units: str, launcher: str, paths: Collection[str]) -> Plan:
    names = sm.section_names(launcher)
    if not isinstance(names, list):
        cli.exit_with(2, f"cannot read the sections of {owed.FLEET}: {names or 'it declares none'}")
    at = owed.cut_list(workflow, SKILL_SCRIPTS, "FLEET_WORKER_TEST_CUTS")
    blocks = cijobs.job_blocks(cijobs.code(workflow))
    return Plan(
        {key: u(next((line.removeprefix("    name: ") for line in lines if line.startswith("    name: ")), key))
         for key, lines in blocks.items()},
        {key: cijobs.words(lines) for key, lines in blocks.items()},
        {owed.FLEET: at,
         owed.HOSTILE_RUNNER: owed.cut_list(workflow, SKILL_SCRIPTS, "PR_REVIEW_HOSTILE_CUTS"),
         UNIT_RUNNER: cijobs.code(units).split()},
        {name: sum(cut in at for cut in names[:i + 1]) for i, name in enumerate(names)},
        paths)


def plan_at(rev: str) -> Plan:
    workflow, units, launcher = (lat(owed.git("show", f"{rev}:{path}")) for path in (SKILL_SCRIPTS, UNIT_CUTS, owed.FLEET))
    listed = owed.git("ls-tree", "-r", "-z", "--name-only", rev).split("\0")
    return plan_of(workflow, units, launcher, frozenset(map(lat, listed)))


def span(text: str) -> str:
    return "`" + text.replace("|", "\\|") + "`"


def unit_module(suite: str) -> str:
    return suite.removeprefix("lib/").removesuffix(".py").replace("/", ".")


def unit_shard(module: str, plan: Plan) -> int:
    return sum(at <= module for at in plan.cuts[UNIT_RUNNER])


def place(suite: str, args: set[str], plan: Plan, sections: Collection[str], cut: bool = True) -> list[Row]:
    """The run as the table's rows, each with the jobs that are its record. The sections are the
    head's, whichever plan places them: one that only the base branch has is not the PR's to owe.
    Without ``cut``, one row, with every shard of its matrix."""
    if suite == ALL_UNITS:
        return [(suite, plan.jobs(UNIT_RUNNER))]
    if suite.startswith(owed.UNITS):
        module = unit_module(suite)
        return [(span(module), plan.jobs(UNIT_RUNNER, unit_shard(module, plan) if cut else None))]
    if suite == owed.PYRIGHT:
        return [(span(u(suite)), plan.jobs(suite.split()[-1]))]
    if suite == owed.HOSTILE_RUNNER and cut:
        rows: list[Row] = []
        for arg in sorted(args):
            i = int(arg.split("/")[0])
            bounds = tuple(plan.cuts[suite][max(i - 1, 0):i + 1])
            rows.append((span(f"{suite} --shard {arg}"), [replace(job, bounds=bounds) for job in plan.jobs(suite, i)]))
        return rows
    if suite != owed.FLEET or not args:
        return [(span(u(suite)), plan.jobs(suite))]
    parts: dict[int | None, list[str]] = {}
    for section in owed.owed_sections(args, sections):
        parts.setdefault(plan.sections.get(section) if cut else None, []).append(section)
    return [(f"{span(u(suite))}: {', '.join(span(u(one)) for one in some)}", plan.jobs(suite, i)) for i, some in parts.items()]


def standing(found: Collection[Check]) -> tuple[str, str]:
    """The link of the green check run, or "" and what there is instead."""
    by_class: dict[str, Check] = {}
    for check in sorted(found, key=lambda check: check.rid):
        # `merge` reads a skipped job as green, since nothing failed. As a record it ran nothing.
        kind = conclusion_class(check.conclusion)
        by_class[check.conclusion if kind == "green" else kind] = check
    for kind, why in STANDINGS.items():
        if (check := by_class.get(kind)) is not None:
            return (check.url, "") if not why else ("", f"{why}: {check.url}")
    return "", "has no check run at this head"


def judge(job: Job, checks: Mapping[str, list[Check]]) -> tuple[str, str]:
    return standing([check for name in {job.name, job.template} for check in checks.get(name, [])])


def parted(suite: str, args: set[str], plan: Plan, head: Plan) -> list[int | None]:
    """The shard of each of the head's parts of a run owed whole, which the names of its jobs do not say."""
    if suite == ALL_UNITS:
        return [unit_shard(unit_module(path), plan) for path in sorted(head.paths) if path.startswith(owed.UNITS + "test_")]
    if suite == owed.FLEET and not args:
        return [plan.sections.get(section) for section in head.sections]
    return []


def held(suite: str, args: set[str], plan: Plan, sections: Collection[str]) -> tuple[bool, list[str], set[str]]:
    """What of the run the plan has, and in which jobs, whatever its shards."""
    return (suite in plan.paths, [section for section in owed.owed_sections(args, sections) if section in plan.sections],
            {job.template for _, jobs in place(suite, args, plan, sections, cut=False) for job in jobs})


def whole(template: str, checks: Mapping[str, list[Check]]) -> list[tuple[str, str, str]]:
    """Every shard of the matrix as one workflow run had it: its name, and its link or "" and what it
    has instead. The count of shards is the run's own, which either side may have changed."""
    if TOTAL not in template:
        return [(template, *judge(Job(template, template), checks))]
    form = re.compile(re.escape(template).replace(re.escape(INDEX), "[0-9]+").replace(re.escape(TOTAL), "([0-9]+)"))
    totals = {name: match[1] for name in checks if (match := form.fullmatch(name))}
    if bad := [(name, "", f"{STANDINGS[kind]}: {check.url}") for name in [template, *sorted(totals)]
               for check in checks.get(name, []) if (kind := conclusion_class(check.conclusion)) in ("red", "pending")]:
        return bad
    found = [(template, *judge(Job(template, template), checks))]
    for run in sorted({check.run for name in totals for check in checks[name]}):
        own = {name: some for name in totals if (some := [check for check in checks[name] if check.run == run])}
        total = totals[next(iter(own))]
        names = [template.replace(INDEX, str(i)).replace(TOTAL, total) for i in range(int(total))]
        found = [(name, *(standing(own[name]) if name in own else ("", "has no check run beside the other shards of its run")))
                 for name in names]
        if not any(why for _, _, why in found):
            break
    return found


def record(runs: owed.Runs, plans: tuple[Plan, Plan, Plan], checks: Mapping[str, list[Check]],
           units: bool) -> tuple[list[str], list[str]]:
    """The table's rows, and what keeps it from being whole. The plans are the head's, the merge
    base's and the base branch's; ``units`` says that every unit module is owed."""
    head, start, base = plans
    sections = head.sections
    if units:
        # Beside the modules owed by name, never for them: each run must stand in both trees itself.
        runs = {**runs, ALL_UNITS: set()}
    rows: list[str] = []
    gaps: list[str] = []
    for suite, args in sorted(runs.items()):
        then, now = ((suite in plan.paths, place(suite, args, plan, sections), parted(suite, args, plan, head))
                     for plan in (start, base))
        recut = then != now
        if recut and held(suite, args, start, sections) != held(suite, args, base, sections):
            gaps.append(f"{u(suite)}: since the merge base the base branch has moved it to another job, or renamed or"
                        " removed it or a section of it, and the jobs of a pull request run on the merge."
                        " Merge the base branch, push and wait for CI")
            continue
        for what, jobs in place(suite, args, head, sections, cut=not recut):
            if not jobs:
                gaps.append(f"{what}: no job of {SKILL_SCRIPTS} runs it")
            links: list[str] = []
            if recut:
                found = [one for template in dict.fromkeys(job.template for job in jobs) for one in whole(template, checks)]
            else:
                found = [(job.name, *judge(job, checks)) for job in jobs]
            for name, url, why in found:
                links.append(f"[{name.replace('|', chr(92) + '|')}]({url})")
                if why:
                    gaps.append(f"{what}: {name} {why}")
            note = " (covered by these shards, all green in one run)" if recut else ""
            rows.append(f"| {what}{note} | {'<br>'.join(links)} |")
    return rows, gaps


def read(session: GhSession, what: str, *args: str) -> str:
    result = session.retry("read", ["api", *args])
    if not isinstance(result, GhOk):
        cli.exit_with(3, f"{what} could not be read ({session.err_line() or 'no answer'}), so nothing was judged")
    return result.stdout


def read_checks(session: GhSession, repo: str, sha: str) -> dict[str, list[Check]]:
    text = read(session, f"the check runs of {sha}", "--paginate",
                f"repos/{repo}/commits/{sha}/check-runs?filter=latest&per_page=100", "--jq", CHECKS_JQ)
    checks: dict[str, list[Check]] = {}
    for line in filter(None, text.split("\n")):
        name, conclusion, url, rid, run = tab_fields(line, 5)
        checks.setdefault(name, []).append(Check(conclusion, url, int(rid), int(run)))
    return checks


def run(args: list[str]) -> int:
    if len(args) != 1:
        cli.exit_with(2, USAGE)
    env = os.environ
    session = GhSession(load_config(env), sleep=plain_sleep(env), budget=budget.from_env(env, clock_from_env(env)))
    target = pr_arg(args[0], session.config.repo, session)
    pr = f"{target.repo}#{target.num}"
    sha, branch = tab_fields(read(session, pr, f"repos/{target.repo}/pulls/{target.num}", "--jq", PR_JQ), 2)
    # The map, the workflow and the diff are this checkout's, and must be the head's.
    here = owed.commit("HEAD")
    if here != sha:
        cli.exit_with(2, f"this checkout is at {here} and the head of {pr} is {sha}: run it in a checkout of that head")
    status = proc.run_tool("git", ["status", "--porcelain", "--untracked-files=no"])
    if status.rc or status.stderr.strip():
        # Of a directory it cannot open git lists no change, and exits 0 (ludics#2235).
        why = next(iter(status.stderr.strip().splitlines()), f"exit {status.rc}")
        cli.exit_with(2, f"git did not read the whole of this checkout ({why}), so it may have uncommitted changes")
    if status.stdout:
        cli.exit_with(2, "this checkout has uncommitted changes, so what it owes is not the head's: commit them first")
    tree = Tree(os.getcwd())
    head = plan_at(sha)
    if stray := [suite for suite in sm.suites(tree) if suite not in head.paths]:
        cli.exit_with(2, f"{shell_quote(u(stray[0]))} is in this checkout and not in {sha}: move it away first")
    mapping = sm.read_suite_map(Report(actions=False), tree)
    if mapping is None:
        cli.exit_with(2, "invalid suite map, no table made")
    # GitHub's answer, not a remote's ref here, which may be a fork's or an old one.
    base = read(session, f"the tip of {shell_quote(branch)}", f"repos/{target.repo}/git/ref/heads/{encode_ref(branch)}",
                "--jq", REF_JQ).strip()
    if proc.run_tool("git", ["cat-file", "-e", base + "^{commit}"]).rc:
        cli.exit_with(2, f"this checkout does not have {base}, the tip of {shell_quote(branch)}: fetch it from {target.repo} first")
    start = owed.git("merge-base", base, sha).strip()
    if start == sha:
        cli.exit_with(2, f"{shell_quote(branch)} already holds {sha}, the head of {pr}, so there is no diff to read")
    diff = owed.changes(["--base", base])
    runs, _, bare = owed.owe(diff, tree, mapping)
    rows, gaps = record(runs, (head, plan_at(start), plan_at(base)), read_checks(session, target.repo, sha), owed.packaged(diff))
    if gaps:
        cli.exit_with(1, f"no table for {pr} at {sha}, since these are no record yet:\n" + "\n".join(f"- {gap}" for gap in gaps))
    if rows:
        cli.say(f"CI's record at `{sha}`, as `scripts/py -m ludics.bash5` prints it. Each job concluded `success`.\n")
        cli.say("\n".join(["| Owed run | Job of `skill-scripts.yml` |", "|---|---|", *rows]))
    else:
        cli.say(f"No suite is owed at `{sha}` by the suite map.")
    if bare:
        cli.say("\nChanged paths the suite map gives no suite: " + ", ".join(span(shell_quote(u(path))) for path in bare))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli.main("bash5", run))

#!/usr/bin/env python3
"""Print each fleet launcher row's p90 against its job's cap, from CI's logs, and exit 3 when one breaks THE CAPS (#1649).

    scripts/py scripts/fleet-cut-report.py WORKFLOW (RUN... | --recent N) [--cuts 'A|B' | --rows N] [--stale]

WORKFLOW is skill-scripts.yml or macos-weekly.yml. THE CAPS (skill-scripts.yml's header): a cap is at
least max(5, ceil(1.5 x p90)) minutes, by the nearest rank. The rows are the checkout's cut list, or
--cuts, a list to try. The report ends with the list for that many rows, or for --rows, whose p90s are
the most even: the very p90s that are held against the cap. A list with a row that no run times is
given only when every list has one.

HOW A ROW IS TIMED. One sample per run: its sections' times in that run, plus what the run's jobs took
beside their sections; where one job ran exactly these sections, that job's whole time. So an unchanged
cut is read from its own jobs, and a tried one from the same runs as the current one: runners differ by
1.3 times, so times of different runs are no comparison, and a sum of the sections' own p90s would add
up the slowest runner of each. Of a section's attempts in one run, the slowest counts.

WHICH JOBS COUNT. A green one, and one cancelled at the cap its own commit gave it: leaving that out
would leave out the slowest runs. A section that no attempt of a run finished is not 0 s. It is charged
the slowest time in which any run finished it, or what it had taken when that is more, and a row that
has all the sections such a job began takes at least the job's whole time. A section that a run's
commit did not have is charged too. One that no run finished costs its record in the launcher's table,
or that table's 60 s, and is named. Any other job (failed, or stopped before its cap) times nothing:
its run is no sample for a row with a section of it that no other attempt timed. Which sections a job
had that did not end green is read from the workflow and the suite at its own commit. A row without a
sample is named, and is no comparison: exit 2, unless another row breaks the rule.

--stale prints only what is wrong, for .github/workflows/recorded-times-weekly.yml: the rows that
break the rule, then, on macos-weekly.yml, what is wrong with the two tables of a Mac's seconds: the launcher's,
and MAC_SECONDS in owed.py for the other suites (#2239), of which several parts are added up. Those
suites are timed by their steps in the newest run that timed a launcher section, a green step alone,
and of its attempts the slowest. What the runs were comes last. Exit 0 means nothing, 3 something, and
anything else (2, or 1 from a crash) that no comparison was made.

Boundary. Of a workflow it reads the fleet-worker job's name, matrix part list, timeout-minutes and
FLEET_WORKER_TEST_CUTS at their checked-in indentation (no general YAML); of the launcher suite its
SECTIONS and the `"name") seconds=N ;;` arms; of the checkout's macos-weekly.yml each step's `- name:`
and the suite it holds as a word, so a step that the run named otherwise times nothing; of a log the
timestamped `--- NAME` and `--- Ns: NAME` lines. A green job without such a line, or with a name twice, is refused: gh leaves out a coloured log
that is read without --allow-escape-sequences. So is a job that did not end green and is no row of its
commit's cuts, as when a pull request's merge commit has others. --recent takes completed runs on main,
and passes over one that started no launcher job. It writes nothing.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
import importlib.util
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

from ludics import bash5, cijobs, owed
from ludics.checkprompts import suitemap
from ludics.checkprompts.registers import MACOS_WEEKLY, SKILL_SCRIPTS
from ludics.checkprompts.tree import Tree
from ludics.prreview.core import json_docs

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("timings", ROOT / "scripts/python-timings.py")
assert spec and spec.loader
timings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timings)

WORKFLOWS = {Path(path).name: path for path in (SKILL_SCRIPTS, MACOS_WEEKLY)}
JOB = "fleet-worker"
CUTS = "FLEET_WORKER_TEST_CUTS"
UNMEASURED = 60.0  # the launcher table's own `*)` arm
# The tables' seconds are mac-studio's, two parts side by side, and CI's Mac runs one: of fresh records
# single sections were off by up to 2.1 times, and all of them together hardly.
RECORD_RATIO = 2.5
RECORD_SECONDS = 30
BEGUN = re.compile(timings.STAMP + r"--- (?![0-9]+s: )(.+)$", re.M)
ENDED = re.compile(timings.STAMP + r"--- ([0-9]+)s: (.+)$", re.M)


def minutes(p90: float) -> int:
    """THE CAPS: the least cap, in minutes, for a job with this p90 in seconds."""
    return max(5, int(-(-1.5 * p90 // 60)))


def nearest_p90(values: list[float]) -> float:
    return sorted(values)[(9 * len(values) + 9) // 10 - 1]


@dataclass(frozen=True)
class Launcher:
    """The fleet-worker job of one version of a workflow."""
    job: "re.Pattern[str]"
    parts: int
    cap: int
    cuts: list[str]


def launcher(text: str, workflow: str) -> Launcher:
    block = "\n".join(cijobs.job_blocks(cijobs.code(text)).get(JOB, []))

    def one(what: str, pattern: str) -> str:
        found = re.findall(pattern, block, re.M)
        if len(found) != 1:
            raise ValueError(f"want one {what} line in {workflow}'s {JOB} job, found {len(found)}")
        return found[0]

    name = re.escape(one("name", r"^    name: (.+)$"))
    for group, expression in (("part", bash5.INDEX), ("parts", bash5.TOTAL)):
        if name.count(re.escape(expression)) != 1:
            raise ValueError(f"want one {expression} in the name of {workflow}'s {JOB} job")
        name = name.replace(re.escape(expression), f"(?P<{group}>[0-9]+)")
    parts = [int(part) for part in one("part", r"^        part: \[([0-9, ]+)\]$").split(",")]
    cuts = owed.cut_list(block, workflow, CUTS)
    if parts != list(range(len(parts))):
        raise ValueError(f"{workflow}'s launcher matrix is not 0, 1, 2...")
    return Launcher(re.compile(name), len(parts), int(one("timeout-minutes", r"^    timeout-minutes: ([0-9]+)$")), cuts)


def rows_of(sections: list[str], cuts: list[str]) -> list[list[str]]:
    at = [sections.index(cut) if cut in sections else -1 for cut in cuts]
    if any(low >= high for low, high in zip([0, *at], at)):
        raise ValueError(f"the cuts are not section names in the suite's order: {shlex.quote('|'.join(cuts))}")
    return [sections[low:high] for low, high in zip([0, *at], [*at, len(sections)])]


@dataclass
class Run:
    """What one run timed."""
    done: dict[str, float] = field(default_factory=dict)  # by section, of the attempts that finished it
    partial: dict[str, float] = field(default_factory=dict)  # what one had taken as its job reached the cap
    lost: set[str] = field(default_factory=set)  # the sections of untimed jobs that no other job timed
    jobs: list[tuple[list[str], float]] = field(default_factory=list)  # a green job's sections and whole time
    beside: list[float] = field(default_factory=list)  # what a green job took beside its sections
    at_cap: list[tuple[set[str], float]] = field(default_factory=list)  # the sections a capped job began, and its whole time
    capped: list[str] = field(default_factory=list)
    untimed: list[str] = field(default_factory=list)
    steps: dict[str, float] = field(default_factory=dict)  # by name, the green steps of every job

    @property
    def timed(self) -> bool:
        return bool(self.jobs or self.at_cap)


def stamp(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def suite_sections(text: str) -> list[str]:
    sections = suitemap.section_names(text)
    if not isinstance(sections, list):
        raise ValueError(f"cannot read the sections of {owed.FLEET}")
    return sections


def at_commit(sha: str, workflow: str) -> tuple[int, list[list[str]]]:
    """The cap and the rows of the launcher job at a commit."""
    def read(path: str) -> str:
        return timings.gh("api", "-H", "Accept: application/vnd.github.raw", f"repos/{timings.REPO}/contents/{path}?ref={sha}")

    then = launcher(read(WORKFLOWS[workflow]), workflow)
    return then.cap, rows_of(suite_sections(read(owed.FLEET)), then.cuts)


def read_run(run_id: int, workflow: str, job_name: "re.Pattern[str]") -> Run:
    # Every attempt: a re-run hides the job it replaces, and that one may have ended at the cap.
    # gh prints the pages one after another; its --slurp, which joins them, is not in gh 2.46.0.
    pages = json_docs(timings.gh(
        "api", "--paginate", f"repos/{timings.REPO}/actions/runs/{run_id}/jobs?filter=all&per_page=100"))
    run = Run()
    timed = []
    read_commit = cache(at_commit)
    for job in (job for page in pages for job in page["jobs"]):
        for step in job.get("steps", ()):
            if step["conclusion"] == "success":
                took = stamp(step["completed_at"]) - stamp(step["started_at"])
                run.steps[step["name"]] = max(took, run.steps.get(step["name"], 0))
        if not (named := job_name.fullmatch(job["name"])):
            continue
        seconds = stamp(job["completed_at"]) - stamp(job["started_at"]) if job["completed_at"] else 0
        if job["conclusion"] == "success":
            timed.append((job, seconds, []))
            continue
        cap, rows = read_commit(job["head_sha"], workflow)
        part = int(named["part"])
        if int(named["parts"]) != len(rows) or part >= len(rows):
            raise ValueError(f"run {run_id} job {job['id']}: {job['name']!r} is no row of the {len(rows)} at {job['head_sha']}")
        if job["conclusion"] in ("cancelled", "timed_out") and seconds >= 60 * cap:
            timed.append((job, seconds, rows[part]))
        else:
            run.untimed.append(f"{job['name']} ({job['conclusion'] or job['status']})")
            run.lost.update(rows[part])
    with ThreadPoolExecutor(max_workers=4) as pool:
        logs = list(pool.map(timings.job_log, [job["id"] for job, _, _ in timed]))
    for (job, seconds, row), log in zip(timed, logs):
        ended = [(name, float(took)) for took, name in ENDED.findall(log)]
        names = [name for name, _ in ended]
        green = job["conclusion"] == "success"
        if len(set(names)) != len(names) or (green and not names):
            raise ValueError(f"run {run_id} job {job['id']}: no section times in its log, or one section's twice")
        for name, took in ended:
            run.done[name] = max(took, run.done.get(name, 0))
        if green:
            run.jobs.append((names, seconds))
            run.beside.append(max(0, seconds - sum(took for _, took in ended)))
            continue
        # The one that had begun and not ended. Its suite prints nothing else of this form.
        begun = [(match[1], match.start()) for match in BEGUN.finditer(log) if match[1] not in names]
        ran = {*names, *(name for name, _ in begun)}
        if not ran <= set(row):
            raise ValueError(f"run {run_id} job {job['id']}: its log has sections that are not in its row at {job['head_sha']}")
        run.capped.append(job["name"])
        run.at_cap.append((ran or set(row), seconds))
        run.lost.difference_update(row)
        if begun:
            last = re.findall(timings.STAMP, log, re.M)[-1]
            name, at = begun[-1]
            took = stamp(last.strip()) - stamp(log[at:].split(" ", 1)[0])
            run.partial[name] = max(took, run.partial.get(name, 0))
    run.lost.difference_update(run.done)
    return run


def charges(sections: list[str], runs: list[Run], records: dict[str, int]) -> dict[str, float]:
    """What a section costs a run that did not finish it."""
    return {name: max((run.done[name] for run in runs if name in run.done),
                      default=float(records.get(name, UNMEASURED))) for name in sections}


def cost(name: str, run: Run, charged: dict[str, float]) -> float:
    """The section's time in the run, with the charge where the run did not finish it."""
    return max(run.done.get(name, charged[name]), run.partial.get(name, 0))


def samples(row: list[str], runs: list[Run], charged: dict[str, float]) -> list[float]:
    """The row's time in each run that is a sample for it."""
    most = max(beside for run in runs for beside in run.beside)
    found: list[float] = []
    for run in runs:
        if not run.lost.isdisjoint(row):
            continue
        whole = [seconds for names, seconds in run.jobs if names == row]
        took = max(whole) if whole and run.partial.keys().isdisjoint(row) else (
            sum(cost(name, run, charged) for name in row) + max(run.beside, default=most))
        found.append(max([took, *(seconds for names, seconds in run.at_cap if names <= set(row))]))
    return found


def row_p90(row: list[str], runs: list[Run], charged: dict[str, float]) -> tuple[float, list[float]]:
    """The p90 that a row is judged by and a list is chosen by, infinite without a sample; and the samples."""
    times = samples(row, runs, charged)
    return nearest_p90(times) if times else float("inf"), times


def most_even(sections: list[str], count: int, runs: list[Run], charged: dict[str, float]) -> list[str]:
    """The cuts for that many rows whose heaviest p90 is least, then the next heaviest, and so on."""
    @cache
    def load(start: int, end: int) -> float:
        return row_p90(sections[start:end], runs, charged)[0]

    return [sections[at] for at in timings.partition(len(sections), count, load)]


def print_rows(rows: list[list[str]], runs: list[Run], charged: dict[str, float], cap: int, over_only: bool = False) -> int:
    """A line per row. The exit status: 3 when one breaks the rule, or 2 when one has no sample."""
    broken = unknown = False
    for i, row in enumerate(rows):
        p90, times = row_p90(row, runs, charged)
        if not times:
            print(f"row {i} of {len(rows)}: no sample in these runs ({shlex.quote(row[0])} to {shlex.quote(row[-1])})")
            unknown = True
            continue
        over = minutes(p90) > cap
        broken |= over
        if over or not over_only:
            print(f"row {i} of {len(rows)}: p90 {p90:.0f} s, max {max(times):.0f} s ({len(times)} runs), needs {minutes(p90)} min,"
                  f" cap {cap}{': OVER ITS CAP' if over else ''} ({shlex.quote(row[0])} to {shlex.quote(row[-1])})")
    return 3 if broken else 2 if unknown else 0


def suite_steps(text: str, suites: list[str]) -> dict[str, str]:
    """The name of the workflow's step that runs each suite."""
    found: dict[str, str] = {}
    for step in re.split(r"^      - ", cijobs.code(text), flags=re.M):
        if named := re.match(r"name: (.+)\n", step):
            found |= {suite: named[1] for suite in cijobs.words([step]) & set(suites)}
    return found


def print_stale_records(records: dict[str, int], names: list[str], times: dict[str, float], kind: str) -> bool:
    """What is wrong with a table of the seconds of these sections or suites, by one run's times; whether anything is."""
    found = False
    for name in records:
        if name not in names:
            print(f"{shlex.quote(name)}: recorded, and no {kind}")
            found = True
    took = {name: times[name] for name in names if name in times}
    for name in (name for name in names if name not in records):
        print(f"{shlex.quote(name)}: no record" + (f", takes {took[name]:.0f} s in CI" if name in took else ""))
        found = True
    shared = [name for name in records if name in took]
    for name in shared:
        low, high = sorted((float(records[name]), took[name]))
        if high >= RECORD_RATIO * low and high - low >= RECORD_SECONDS:
            print(f"{shlex.quote(name)}: recorded {records[name]} s, takes {took[name]:.0f} s in CI")
            found = True
    recorded, measured = sum(records[name] for name in shared), sum(took[name] for name in shared)
    if timings.far_off(recorded, measured):
        print(f"The {len(shared)} {kind.split()[0]}s with both: recorded {recorded} s, take {measured:.0f} s in CI")
        found = True
    return found


def recent_runs(workflow: str, count: int) -> list[int]:
    listed = json.loads(timings.gh(
        "run", "list", "--repo", timings.REPO, "--workflow", workflow, "--branch", "main",
        "--status", "completed", "--limit", str(count), "--json", "databaseId"))
    return [run["databaseId"] for run in listed]


def report(args: argparse.Namespace) -> int:
    tree = Tree(str(ROOT))
    path = WORKFLOWS[args.workflow]
    now = launcher(tree.read(path) or "", args.workflow)
    suite = tree.read(owed.FLEET) or ""
    sections = suite_sections(suite)
    records = {name: int(seconds) for name, seconds in owed.RECORDED.findall(suite)}
    if not records:
        raise ValueError(f"cannot read the recorded seconds of {owed.FLEET}")
    cuts = now.cuts if args.cuts is None else args.cuts.split("|")
    rows = rows_of(sections, cuts)
    if args.cuts is None and len(rows) != now.parts:
        raise ValueError(f"{args.workflow} has {now.parts} rows for a list of {len(rows)}")

    ids = args.runs or recent_runs(args.workflow, args.recent)
    with ThreadPoolExecutor(max_workers=4) as pool:
        read = dict(zip(ids, pool.map(lambda run_id: read_run(run_id, args.workflow, now.job), ids)))
    for run_id, run in read.items():
        if args.runs and not run.timed:
            raise ValueError(f"run {run_id} timed no launcher job of {args.workflow}")
    runs = [run for run in read.values() if run.timed]
    if not any(run.jobs for run in runs):
        raise ValueError("no run has a green launcher job")
    charged = charges(sections, runs, records)

    def print_runs() -> None:
        print("Runs:", *(run_id for run_id, run in read.items() if run.timed))
        for run_id, run in read.items():
            if not run.timed:
                print(f"  {run_id} timed no launcher job")
                continue
            for label, names in (("reached its cap", run.capped), ("not timed", run.untimed)):
                for name in names:
                    print(f"  {run_id} {label}: {name}")
        if unmeasured := [name for name in sections if not any(name in run.done for run in runs)]:
            print("Finished in no run, so charged:", ", ".join(f"{shlex.quote(name)} {charged[name]:.0f} s" for name in unmeasured))

    status = print_rows(rows, runs, charged, now.cap, over_only=args.stale)
    if args.stale:
        if status == 3:
            print(f"Cut again, by `scripts/py scripts/fleet-cut-report.py {args.workflow} --recent {len(ids)}`.")
        # The newest run with times alone, as the older weekly ones are of other code.
        newest = read[max(run_id for run_id, run in read.items() if run.done)]
        stale = False
        if path == MACOS_WEEKLY:
            stale = print_stale_records(records, sections, newest.done, "section of the suite")
            suites = owed.mac_suites(tree)
            took = {name: newest.steps[step] for name, step in suite_steps(tree.read(path) or "", suites).items() if step in newest.steps}
            stale |= print_stale_records({name: sum(parts) for name, parts in owed.MAC_SECONDS.items()}, suites, took, "suite that a Mac runs")
        print_runs()
        return 3 if stale else status
    print_runs()
    print("Sections (p90 and longest):")
    for name in sections:
        times = [cost(name, run, charged) for run in runs if name in run.done or name in run.partial] or [charged[name]]
        print(f"  {nearest_p90(times):.0f} s, {max(times):.0f} s: {name}")
    count = args.rows or len(rows)
    if count > len(sections):
        raise ValueError(f"{count} rows are more than the suite's {len(sections)} sections")
    suggested = most_even(sections, count, runs, charged)
    print(f"Most even list for {count} rows:\n  {CUTS}: {'|'.join(suggested)}")
    print_rows(rows_of(sections, suggested), runs, charged, now.cap)
    return status


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("workflow", choices=WORKFLOWS)
    parser.add_argument("runs", type=int, nargs="*", help="run IDs, from any branch")
    parser.add_argument("--recent", type=int, help="the N most recent completed runs on main")
    parser.add_argument("--cuts", help="a cut list to try in place of the workflow's")
    parser.add_argument("--rows", type=int, help="how many rows the suggested list is for")
    parser.add_argument("--stale", action="store_true", help="print only what is wrong")
    args = parser.parse_args(argv)
    if bool(args.runs) == (args.recent is not None):
        parser.error("give run IDs or --recent N")
    if len(set(args.runs)) != len(args.runs) or any(
            number is not None and number < 1 for number in (args.recent, args.rows, *args.runs)):
        parser.error("run IDs are distinct, and every number is positive")
    try:
        return report(args)
    except subprocess.CalledProcessError as error:
        parser.error(f"{error}: {error.stderr!r}")
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Report refreshed Ubuntu module medians, headroom and contiguous cuts (#1845), or stale records (#2192).

Boundary: green skill scripts pushes to lukstafi/ludics main only. Read the
numbered Ubuntu python-unit jobs and their raw gh api logs, accepting only
timestamped runner headers and whole three-decimal timing rows. Require one
complete shard set per run. Cuts may move and modules may come and go: a
module's median is over the runs that ran it, a module the checkout lacks is
left out, and one that no run ran keeps its record. A split can reuse a module
name for much less work, and the times alone do not show it, so each run whose
modules differ from the checkout's is printed with the difference. That, and
changes within a module, are up to the caller's choice of runs. Ignore other
log lines and jobs. Retry without --allow-escape-sequences only on gh's exact
unknown-flag diagnostic. Never replay log text or write the table or cuts.

--stale prints only what is wrong with the records, for
.github/workflows/recorded-times-weekly.yml: each module far_off() names, and
the current cut where it fails at CI's medians. What the runs were comes after
that, with at most three names per difference. Exit 0 means neither, 3 means
either, and anything else (2, or 1 from a crash) that no comparison was made.

Read python-unit's literal part list and watchdog in skill-scripts.yml (no
general YAML or PYTHON_TEST_CUTS overrides), the runner's default cuts,
MODULE_TIMINGS and module paths. No test imports or individual case timings.
"""

import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import re
import shlex
from statistics import median
import subprocess
import sys

# Preflight also runs on the served checkout, whose freshness check includes ignored
# files: importing the runner must not create scripts/__pycache__ there.
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("shards", ROOT / "scripts/run-python-tests.py")
assert spec and spec.loader
shards = importlib.util.module_from_spec(spec)
sys.modules["shards"] = shards
spec.loader.exec_module(shards)


def python_unit_job(workflow: str) -> str:
    if "\n  python-unit:\n" not in workflow:
        raise ValueError("missing python-unit job")
    return workflow.split("\n  python-unit:\n", 1)[1].split("\n  # ----", 1)[0]


def workflow_python_unit(workflow_text: str | None = None) -> tuple[list[int], list[str], float]:
    workflow = (
        (ROOT / ".github/workflows/skill-scripts.yml").read_text(encoding="utf-8")
        if workflow_text is None
        else workflow_text
    )
    code_lines = "\n".join(line for line in workflow.splitlines() if not line.lstrip().startswith("#"))
    if re.search(r"\bPYTHON_TEST_CUTS\b", code_lines):
        raise ValueError(
            "skill-scripts.yml must read cuts from scripts/python-test-cuts.txt, not set PYTHON_TEST_CUTS"
        )
    job = python_unit_job(workflow)
    parts = re.search(r"^        part: \[([0-9, ]+)\]$", job, re.M)
    watchdog = re.search(r"^          LUDICS_TEST_WATCHDOG:\s*'?([0-9]+(?:\.[0-9]+)?)'?$", job, re.M)
    if parts is None or watchdog is None:
        raise ValueError("could not parse part and LUDICS_TEST_WATCHDOG from python-unit")
    rows = [int(x) for x in parts[1].split(",")]
    cuts = shards.load_cuts(shards.DEFAULT_CUTS_FILE)
    return rows, cuts, float(watchdog[1])


REPO = "lukstafi/ludics"
JOB = re.compile(r"python unit tests, shard ([0-9]+) of ([0-9]+) \(ubuntu\)")
STAMP = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]+Z "
HEADER = re.compile(STAMP + r"Python shard ([0-9]+)/([0-9]+): ([0-9]+) modules$", re.M)
ROW = re.compile(STAMP + r"--- ([0-9]+\.[0-9]{3})s: (\w+(?:\.\w+)*)$", re.M)


# A record this far from CI's median is stale. The ratio is above the 1.3 between a slow runner and a
# median one. The seconds leave out the modules whose time is mostly rounding, but not one that takes
# twice its record; what many small ones add up to shows in the headroom verdict.
FAR_OFF_RATIO = 1.5
FAR_OFF_SECONDS = 1.0


def gh(*args: str) -> str:
    return subprocess.run(
        ["gh", *args], check=True, capture_output=True, encoding="utf-8", errors="replace",
    ).stdout


def job_log(job_id: int) -> str:
    endpoint = f"repos/{REPO}/actions/jobs/{job_id}/logs"
    # As in prreview.rerun.read_job_log, older gh already returns raw logs.
    # The shard guard also imports this file under plain python3 without lib/.
    try:
        return gh("api", "--allow-escape-sequences", endpoint)
    except subprocess.CalledProcessError as error:
        if (error.stderr or "").partition("\n")[0] != "unknown flag: --allow-escape-sequences":
            raise
        return gh("api", endpoint)


def recent_runs(count: int) -> list[int]:
    runs = json.loads(gh(
        "run", "list", "--repo", REPO, "--workflow", "skill-scripts.yml", "--branch", "main",
        "--event", "push", "--status", "success", "--limit", str(count), "--json", "databaseId",
    ))
    if len(runs) != count:
        raise ValueError(f"requested {count} green runs, found {len(runs)}")
    return [run["databaseId"] for run in runs]


def read_run(run_id: int) -> dict[str, Decimal]:
    run = json.loads(gh(
        "run", "view", str(run_id), "--repo", REPO,
        "--json", "workflowName,headBranch,event,conclusion,jobs",
    ))
    if (run["workflowName"], run["headBranch"], run["event"], run["conclusion"]) != (
        "skill scripts", "main", "push", "success",
    ):
        raise ValueError(f"run {run_id}: expected a successful skill scripts push to main")
    jobs = []
    for job in run["jobs"]:
        if match := JOB.fullmatch(job["name"]):
            if job["conclusion"] != "success":
                raise ValueError(f"run {run_id}: {match[0]} did not succeed")
            jobs.append((int(match[1]), int(match[2]), job["databaseId"]))
    total = len(jobs)
    if not jobs or sorted((i, n) for i, n, _ in jobs) != [(i, total) for i in range(total)]:
        raise ValueError(f"run {run_id}: missing or duplicate python-unit shards")

    samples = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        logs = list(pool.map(job_log, [job_id for _, _, job_id in jobs]))
    for (index, _, job_id), log in zip(jobs, logs):
        rows = ROW.findall(log)
        if not rows or HEADER.findall(log) != [(str(index), str(total), str(len(rows)))]:
            raise ValueError(f"run {run_id} job {job_id}: missing or inconsistent shard header or timings")
        for seconds, name in rows:
            if name in samples:
                raise ValueError(f"run {run_id}: duplicate timing for {shlex.quote(name)}")
            samples[name] = Decimal(seconds)
    return samples


def partition(size: int, count: int, load: Callable[[int, int], float]) -> list[int]:
    """Where to cut `size` items into `count` contiguous parts, load(start, end) each: minimize the
    heaviest load, then the next heaviest, and so on."""
    # For a fixed last shard, inserting its load into both sorted lists
    # preserves their order. Keep only the best partition of each prefix.
    best: dict[int, tuple[list[float], list[int]]] = {0: ([], [])}
    for parts in range(1, count + 1):
        best = {
            end: min(
                (sorted([*loads, load(start, end)], reverse=True), [*starts, start])
                for start, (loads, starts) in best.items() if start < end
            )
            for end in range(parts, size + 1)
        }
    _, starts = best[size]
    return starts[1:]


def suggest(modules: list[str], table: dict[str, float], count: int) -> list[str]:
    """The cuts whose shards' sums are most even."""
    prefix = [0]
    for name in modules:
        prefix.append(prefix[-1] + round(table[name] * 10))
    return [modules[i] for i in partition(len(modules), count, lambda start, end: prefix[end] - prefix[start])]


def far_off(recorded: float, measured: float) -> bool:
    """Whether the longer time is FAR_OFF_RATIO times the shorter one and FAR_OFF_SECONDS above it,
    or the measured one is at least twice a record above 0."""
    if 0 < 2 * recorded <= measured:
        return True
    low, high = sorted((recorded, measured))
    return round(high - FAR_OFF_RATIO * low, 6) >= 0 and round(high - low, 6) >= FAR_OFF_SECONDS


def stale(table: dict[str, float], runs: list[dict[str, Decimal]]) -> bool:
    """Print each module whose record, or whose charge for having none, is far off CI's median."""
    found = False
    for name, seconds in table.items():
        count = sum(name in run for run in runs)
        recorded = shards.MODULE_TIMINGS.get(name)
        if not count:
            continue
        if recorded is None:
            # A quick new module is what the charge allows for.
            if seconds < shards.UNRECORDED_MODULE_SECONDS or not far_off(shards.UNRECORDED_MODULE_SECONDS, seconds):
                continue
            was = f"no record, charged {shards.UNRECORDED_MODULE_SECONDS:.1f} s"
        elif far_off(recorded, seconds):
            was = f"recorded {recorded:.1f} s"
        else:
            continue
        found = True
        print(f"{shlex.quote(name)}: {was}, takes {seconds:.1f} s in CI (median of {count})")
    return found


def report(ids: list[int], stale_only: bool = False) -> int:
    parts, cuts, watchdog = workflow_python_unit()
    modules = shards.modules(ROOT / "lib")
    if parts != list(range(len(cuts) + 1)):
        raise ValueError("workflow matrix does not match the checked-in cuts")
    shards.select(modules, cuts, f"0/{len(parts)}")
    runs = [read_run(i) for i in ids]
    if not any(name in run for run in runs for name in modules):
        raise ValueError("no run ran a module of this checkout")
    old = shards.MODULE_TIMINGS
    table: dict[str, float] = {}
    for name in modules:
        if samples := [run[name] for run in runs if name in run]:
            table[name] = float(round(median(samples), 1))
        elif name in old:
            table[name] = old[name]

    def print_runs(limit: int | None = None) -> None:
        print("Green main runs:", *ids)
        for run_id, run in zip(ids, runs):
            for label, names in (("did not run", set(modules) - set(run)), ("also ran", set(run) - set(modules))):
                if names:
                    shown = sorted(names)[:limit]
                    more = f" and {len(names) - len(shown)} more" if len(shown) < len(names) else ""
                    print(f"  {run_id} {label} {shlex.join(shown)}{more}")

    if stale_only:
        found = stale(table, runs)
        try:
            shards.check_headroom(modules, cuts, watchdog, table)
        except ValueError as error:
            print(f"The current cut fails at CI's medians: {error}")
            found = True
        print_runs(limit=3)
        return 3 if found else 0

    print_runs()
    print("MODULE_TIMINGS: dict[str, float] = {")
    for name, seconds in table.items():
        print(f'    "{name}": {seconds:.1f},')
    print("}")
    print("Changes (recorded -> median seconds):")
    for name in sorted(old.keys() | table.keys()):
        if old.get(name) != table.get(name):
            print(f"  {shlex.quote(name)}: {old.get(name, 'new')} -> {table.get(name, 'removed')}")
    if old == table:
        print("  none")

    def verdict(label: str, boundaries: list[str]) -> bool:
        try:
            plans = shards.check_headroom(modules, boundaries, watchdog, table)
        except ValueError as error:
            print(f"{label} FAIL: {error}")
            return False
        print(f"{label} PASS under {watchdog:g}s watchdog (planned / headroom after scaling)")
        for plan in plans:
            print(f"  shard {plan.index}/{plan.total}: {plan.planned:.1f}s / {plan.headroom:.1f}s")
        return True

    passed = verdict("Current cut", cuts)
    suggested = suggest(modules, dict.fromkeys(modules, shards.UNRECORDED_MODULE_SECONDS) | table, len(parts))
    print("Suggested python-test-cuts.txt:")
    for cut in suggested:
        print(cut)
    verdict("Suggested cut", suggested)
    return 0 if passed else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", type=int, nargs="*", help="distinct green main push run IDs")
    parser.add_argument("--recent", type=int, help="use the N most recent green main pushes")
    parser.add_argument("--stale", action="store_true",
                        help="print only the records far off CI's times, exit 3 on any")
    args = parser.parse_args(argv)
    if bool(args.runs) == (args.recent is not None):
        parser.error("give run IDs or --recent N")
    try:
        if args.recent is not None and args.recent < 1:
            parser.error("--recent must be positive")
        ids = args.runs or recent_runs(args.recent)
        if len(ids) != len(set(ids)) or min(ids) < 1:
            parser.error("run IDs must be distinct and positive")
        return report(ids, args.stale)
    except subprocess.CalledProcessError as error:
        parser.error(f"{error}: {error.stderr!r}")
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

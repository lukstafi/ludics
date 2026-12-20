#!/usr/bin/env python3
"""Report refreshed Ubuntu module medians, headroom and contiguous cuts (#1845).

Boundary: green skill scripts pushes to lukstafi/ludics main only. Read the
numbered Ubuntu python-unit jobs and their raw gh api logs, accepting only
timestamped runner headers and whole three-decimal timing rows. Require one
complete shard set and exactly the checkout's module population per run.
Cuts may move. A split can reuse a module name for much less work, so refuse
mixed populations instead of blending the old and new timings. Changes within
a module are up to the caller's choice of runs. Ignore other log lines and
jobs. Retry without --allow-escape-sequences only on gh's exact unknown-flag
diagnostic. Never replay log text or write the table or cuts.

Read python-unit's literal part list and watchdog in skill-scripts.yml (no
general YAML or PYTHON_TEST_CUTS overrides), the runner's default cuts,
MODULE_TIMINGS and module paths. No test imports or individual case timings.
"""

import argparse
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


def read_run(run_id: int, modules: list[str]) -> dict[str, Decimal]:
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
    for index, _, job_id in jobs:
        log = job_log(job_id)
        rows = ROW.findall(log)
        if not rows or HEADER.findall(log) != [(str(index), str(total), str(len(rows)))]:
            raise ValueError(f"run {run_id} job {job_id}: missing or inconsistent shard header or timings")
        for seconds, name in rows:
            if name in samples:
                raise ValueError(f"run {run_id}: duplicate timing for {shlex.quote(name)}")
            samples[name] = Decimal(seconds)
    if set(samples) != set(modules):
        changed = sorted(set(samples) ^ set(modules))
        raise ValueError(f"run {run_id}: different module set ({shlex.join(changed)}), choose compatible runs")
    return samples


def suggest(modules: list[str], table: dict[str, float], count: int) -> list[str]:
    """Minimize the heaviest load, then the next heaviest, and so on."""
    prefix = [0]
    for name in modules:
        prefix.append(prefix[-1] + round(table[name] * 10))

    # For a fixed last shard, inserting its load into both sorted lists
    # preserves their order. Keep only the best partition of each prefix.
    best: dict[int, tuple[list[int], list[int]]] = {0: ([], [])}
    for parts in range(1, count + 1):
        best = {
            end: min(
                (sorted([*loads, prefix[end] - prefix[start]], reverse=True), [*starts, start])
                for start, (loads, starts) in best.items() if start < end
            )
            for end in range(parts, len(modules) + 1)
        }
    _, starts = best[len(modules)]
    return [modules[i] for i in starts[1:]]


def report(ids: list[int]) -> int:
    parts, cuts, watchdog = workflow_python_unit()
    modules = shards.modules(ROOT / "lib")
    if parts != list(range(len(cuts) + 1)):
        raise ValueError("workflow matrix does not match the checked-in cuts")
    shards.select(modules, cuts, f"0/{len(parts)}")
    runs = [read_run(i, modules) for i in ids]
    table = {name: float(round(median(run[name] for run in runs), 1)) for name in modules}
    print("Green main runs:", *ids)
    print("MODULE_TIMINGS: dict[str, float] = {")
    for name, seconds in table.items():
        print(f'    "{name}": {seconds:.1f},')
    print("}")
    print("Changes (recorded -> median seconds):")
    old = shards.MODULE_TIMINGS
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
    suggested = suggest(modules, table, len(parts))
    print("Suggested python-test-cuts.txt:")
    for cut in suggested:
        print(cut)
    verdict("Suggested cut", suggested)
    return 0 if passed else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", type=int, nargs="*", help="distinct green main push run IDs")
    parser.add_argument("--recent", type=int, help="use the N most recent green main pushes")
    args = parser.parse_args(argv)
    if bool(args.runs) == (args.recent is not None):
        parser.error("give run IDs or --recent N")
    try:
        if args.recent is not None and args.recent < 1:
            parser.error("--recent must be positive")
        ids = args.runs or recent_runs(args.recent)
        if len(ids) != len(set(ids)) or min(ids) < 1:
            parser.error("run IDs must be distinct and positive")
        return report(ids)
    except subprocess.CalledProcessError as error:
        parser.error(f"{error}: {error.stderr!r}")
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

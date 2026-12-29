#!/usr/bin/env python3
"""Run contiguous shards of the package unit modules (--shard I/N, --all, --modules, or --check-headroom).

Boundary: reads only test_*.py paths beneath lib/, the checked-in cuts file
scripts/python-test-cuts.txt (or the PYTHON_TEST_CUTS environment override when
present in the environment, pipe-separated), and the recorded Ubuntu baseline
timings in MODULE_TIMINGS. In scripts/python-test-cuts.txt, blank lines and
lines whose first non-space character is '#' are ignored; every other line must
be one dotted Python identifier (no whitespace, inline comments, or pipes).
It does not parse test source, balance individual cases, or read live CI logs.
Package paths must be importable; missing or malformed cuts files,
invalid/missing/unordered cuts, empty parts, and a shard count unequal to
cuts + 1 refuse before loading or spawning tests. New modules automatically
belong to one range.

--all validates every shard slice up front and runs shards in parallel within
one batch (--print-jobs reports the limit). Both streams go to a fresh
TemporaryFile per shard (anonymous on POSIX), with no caller-supplied path.
The parent replays each log through the size observed at child exit on
stderr in shard order. Each shard runs in
its own child Python process (-B -X utf8 -P) via --modules with that validated
module list, so each shard receives a fresh LUDICS_TEST_WATCHDOG timer and a
mid-run edit to cuts or lib/ cannot drop a module. All shards run to completion
even when an early shard fails, returning nonzero if any shard failed.

--modules names are resolved by resolve_modules before anything is loaded (#1733): a name is the
dotted path of a module under lib/ as --shard --list prints it (ludics.tests.test_x), or the bare
last component of exactly one module (test_x, which runs as that module), either one optionally
followed by a .Class or .Class.test_method. Any other name, and a bare one two modules share (one
of them may be lib/test_x.py itself, which then only --shard and --all run), exits 2 with no
unittest run. A repeated --modules adds its names to the earlier ones. Whether the class or
method exists is not checked: that takes the import, so a wrong one is an error inside the run.
A repeated --shard is refused instead (exit 2, nothing loaded): one process is one shard under one
watchdog.
With --token (the children of --all and of --jobs) the names are the list the parent validated and
froze, and are run as given, without reading lib/ again.

--modules with --jobs N (#2279) runs each module in a child process of its own, N at once, the longest
first by MODULE_TIMINGS. So each has its own watchdog. Names of one module that follow each other stay
together, as they share its fixtures in one process. A slot has room for --print-jobs children. The parent's report is that of one process: one run
under one token, with one count of tests, every failure's traceback, the failing-test summary and exit
status 0 or 1. Each child's whole output comes before it on stderr, under a header:
  Python share <i>/<n>: <name>..., run <token>
A child hands its outcomes over in a file in a fresh directory of the parent's (--outcomes, of a regular
file the child creates; anything already there is an error). A child that leaves none, whose exit
status is not the one they call for, or whose log is empty is one more failure, an ERROR that names it.
So a child that dies or exits 0 before its tests end is red.

Every run (--shard without --list, --all, --modules) refuses a temp directory inside a checkout (a
.git entry in it or above it, links resolved), exit 2 with one line and nothing loaded (#2117):
`pr-review.sh base --advisory-red` looks for .git above its file by itself, so its fixtures fail
there whatever GIT_CEILING_DIRECTORIES says. The line gives the entry's kind, owner and the time since
its last change (#2338), for whoever has to find what made it; it is never opened, nor a link followed.
The tests' scratch polling state is ludics.tests' own.

--foreign-env, with --shard, --all or --modules (--all and --jobs pass it to each child), runs the
tests in the two environments a plain Linux run lacks (#2035), and without the coordinator identity
of the session it is run from (#2338); CI's shards take it. Without it nothing here touches these
settings of the caller's. Closed list of what it changes, for this process and its children:
  every name in transport.FORWARDED, the settings an execution leg gives its runner, and the leg's
    registry pin: each names FOREIGN_BOX, which no fixture's roster holds, so a fixture that
    inherits one is refused here as it is on a leg. Read from there, so a later name is covered;
    one that takes no bare box name needs its form in FOREIGN_FORMS to be well-formed too.
  every name in identity.IDENTITY, FLEET_COORDINATOR and the harnesses' session ids: unset, as in CI,
    so a test that needs an identity and gives itself none is refused here too, and not only there.
  TMPDIR: a link to a fresh directory beside it, both in a new directory under the caller's temp
    directory and removed with it, so an unresolved temp path differs from its resolved one as on
    macOS. A run the watchdog ends leaves them behind.
A tree whose lib/ lacks one of these lists fails at the import, before any test.

Every such run also gives the programs its tests start compiled modules (#2276). scripts/py runs
Python with -B, and a checkout other than ~/ludics keeps none (lib/ludics/bytecode.py), so each start
compiled every module it imports, the larger part of a short command's time. kept_bytecode fills a new
directory under the temp directory, removed with the run, and names it in PYTHONPYCACHEPREFIX; --all
fills one for all its children. A module of the package is read from it only while its source hashes
as it did (a checked-hash .pyc), so an edit runs, and a copy of the package elsewhere, whose path
differs, is compiled at each start as before. The standard library's modules are in it too, since the
variable turns Python away from their own __pycache__. A tree without the package gets none, and
after a fill that fails, or takes more than FILL_SECONDS, the run compiles at each start.

Headroom check (check_headroom / --check-headroom): sums each shard's recorded
Ubuntu baseline seconds, scales by SLOW_RUNNER_SCALE (1.4, from the slow Ubuntu
runner ratio measured in #1336), and refuses when any shard leaves less than
MIN_HEADROOM_SECONDS (30.0 s) below the watchdog. Stale or invalid keys in
MODULE_TIMINGS refuse fail-closed. A newly added module not yet recorded in
MODULE_TIMINGS is charged UNRECORDED_MODULE_SECONDS (5.0 s) like recorded time,
and a shard with no such module must keep room for one such charge beside the
30 s (#1632). So the first new module in a shard never turns the check red,
wherever it lands, and no plan that passes is expected past the limit. Updating
MODULE_TIMINGS when an existing module grows remains an explicit edit from the
elapsed rows below.

Elapsed lines measure each loaded module suite with a monotonic clock, including
fixture transitions performed there by unittest. A module's final class/module
teardown is counted in the next module's line, and the last module's in none.
Imports/load_tests are not timed.

Failing-test summary (#1536): every unittest run (--shard, or each --all child via --modules)
is delimited on unittest's stream, stderr, for ship-pr's merge build, which compares a red
the base shares by it (lib/ludics/prreview/mergebuild.py, THE BASE ALONE). <token> is 16
lowercase hex digits, new for each run, so a run's lines are told from a nested run's (a test
that runs this script) and from a quoted marker:
  run-python-tests.py: unittest run <token> begins                 (before loading)
  run-python-tests.py: unittest run <token> failing test: <KIND> <class> <id>
  run-python-tests.py: unittest run <token> ends: <N> failing
--all names each shard's run in the shard's own records: it draws a token per shard, prints it
in the shard's header and failure line, and passes it to the child as --token (a shard run
alone with --shard prints its header without one, and no failure line):
  Python shard <i>/<n>: <M> modules, run <token>
  run-python-tests.py: shard <i>/<n> failed (exit <status>), run <token>
Every protocol line here, the --all summary lines included, is written after a newline (and
both streams flushed), so output with no final newline before it ends on a line of its own;
<i>/<n> is always in plain decimal, however --shard spelled it.
The failing-test lines are sorted, one per failure, and noted when unittest reports it (a
subtest's parameters as they were then); N is unittest's count of failures, errors and
unexpected successes. KIND is FAIL, ERROR or UNEXPECTED-SUCCESS; <class> is the exception's
class (module-qualified outside builtins; "-" for an unexpected success); <id> is test.id().
Both are one line: backslashes doubled, other unprintable characters escaped. Stdout is
flushed before each marker and a newline precedes the summary and the begin line, so what the
tests print, with or without a final newline, lands inside, on lines of its own. A run that
dies (the tests' watchdog) prints no end line.
A line added or respelled here needs its form there: test_prreview_mergebuild.py's
test_every_record_the_real_runner_writes_is_read_by_one_form reads this script's real output (#1647).
"""

import argparse
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import timedelta
from itertools import groupby
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, BinaryIO
import unittest

DEFAULT_CUTS_FILE = Path(__file__).resolve().parent / "python-test-cuts.txt"
SLOW_RUNNER_SCALE = 1.4
MIN_HEADROOM_SECONDS = 30.0
UNRECORDED_MODULE_SECONDS = 5.0

# Median Ubuntu python-unit seconds per module over the ten green main runs of 2026-12-27 from
# 52061567286 to 52087817549, which scripts/python-timings.py --recent 10 read. test_bytecode, newer
# than those, is its one time in run 52095929434.
MODULE_TIMINGS: dict[str, float] = {
    "ludics.tests.test_agecheck": 19.4,
    "ludics.tests.test_bash5": 48.7,
    "ludics.tests.test_bash_fragments": 1.8,
    "ludics.tests.test_bgrun": 1.2,
    "ludics.tests.test_bytecode": 3.5,
    "ludics.tests.test_cachemisses": 0.0,
    "ludics.tests.test_checkbidi": 0.0,
    "ludics.tests.test_checkmac": 0.0,
    "ludics.tests.test_checkmkdir": 0.1,
    "ludics.tests.test_checkprompts": 0.2,
    "ludics.tests.test_checkprompts_cli": 53.5,
    "ludics.tests.test_checkprompts_cli_checks": 52.4,
    "ludics.tests.test_checkpspipe": 0.2,
    "ludics.tests.test_cijobs": 20.9,
    "ludics.tests.test_claude": 0.0,
    "ludics.tests.test_fake": 1.4,
    "ludics.tests.test_fleetcutreport": 0.2,
    "ludics.tests.test_fleetworker_assign": 3.4,
    "ludics.tests.test_fleetworker_batchlog": 20.1,
    "ludics.tests.test_fleetworker_board": 1.3,
    "ludics.tests.test_fleetworker_closeout": 0.1,
    "ludics.tests.test_fleetworker_config": 0.0,
    "ludics.tests.test_fleetworker_cotenants": 0.2,
    "ludics.tests.test_fleetworker_deliver": 1.2,
    "ludics.tests.test_fleetworker_execution": 5.9,
    "ludics.tests.test_fleetworker_farsideclose": 34.1,
    "ludics.tests.test_fleetworker_gate": 0.4,
    "ludics.tests.test_fleetworker_graces": 0.7,
    "ludics.tests.test_fleetworker_group": 14.2,
    "ludics.tests.test_fleetworker_holders": 0.8,
    "ludics.tests.test_fleetworker_holdrecord": 0.5,
    "ludics.tests.test_fleetworker_idleleg": 8.0,
    "ludics.tests.test_fleetworker_lastpushed": 0.1,
    "ludics.tests.test_fleetworker_leg": 74.6,
    "ludics.tests.test_fleetworker_loopstatement": 6.1,
    "ludics.tests.test_fleetworker_outputs": 0.0,
    "ludics.tests.test_fleetworker_registry": 7.0,
    "ludics.tests.test_fleetworker_runtimes": 0.0,
    "ludics.tests.test_fleetworker_schedule": 0.1,
    "ludics.tests.test_fleetworker_siblingscan": 0.4,
    "ludics.tests.test_fleetworker_slot": 35.7,
    "ludics.tests.test_fleetworker_stalltree": 0.4,
    "ludics.tests.test_fleetworker_status": 7.8,
    "ludics.tests.test_fleetworker_stream": 12.3,
    "ludics.tests.test_fleetworker_suitecalls": 0.0,
    "ludics.tests.test_fleetworker_supervision": 4.8,
    "ludics.tests.test_fleetworker_takeover": 5.8,
    "ludics.tests.test_fleetworker_tiprun": 10.1,
    "ludics.tests.test_fleetworker_tokenfile": 0.1,
    "ludics.tests.test_fleetworker_transport": 3.6,
    "ludics.tests.test_fleetworker_treestate": 6.1,
    "ludics.tests.test_fleetworker_wave": 6.4,
    "ludics.tests.test_fleetworker_wave_decide": 1.5,
    "ludics.tests.test_fleetworker_wave_drive": 10.1,
    "ludics.tests.test_fleetworker_wave_heartbeat": 1.4,
    "ludics.tests.test_fleetworker_wave_launch": 12.5,
    "ludics.tests.test_fleetworker_wave_loop": 1.9,
    "ludics.tests.test_fleetworker_wave_prep": 11.4,
    "ludics.tests.test_fleetworker_wave_queue": 6.0,
    "ludics.tests.test_fleetworker_wave_review": 37.7,
    "ludics.tests.test_fleetworker_wave_stall": 3.6,
    "ludics.tests.test_fleetworker_wave_unprep": 13.6,
    "ludics.tests.test_fleetworker_waveab": 4.4,
    "ludics.tests.test_fleetworker_waveabjudge": 1.1,
    "ludics.tests.test_fleetworker_waveabpairs": 6.8,
    "ludics.tests.test_fleetworker_wavecritiques": 2.1,
    "ludics.tests.test_fleetworker_wavetimes": 4.9,
    "ludics.tests.test_fleetworker_winwitness": 0.1,
    "ludics.tests.test_fleetworker_winwitness_staging": 0.4,
    "ludics.tests.test_fleetworker_workers": 13.8,
    "ludics.tests.test_integrationlegs": 0.0,
    "ludics.tests.test_localci": 4.9,
    "ludics.tests.test_mutants": 0.4,
    "ludics.tests.test_owed": 87.5,
    "ludics.tests.test_peerplan": 67.7,
    "ludics.tests.test_peerplan_runs": 101.8,
    "ludics.tests.test_planclaim": 21.0,
    "ludics.tests.test_postmergecleanup": 5.3,
    "ludics.tests.test_proc": 0.1,
    "ludics.tests.test_prreview_advisoryreds": 0.4,
    "ludics.tests.test_prreview_assignedrun": 1.9,
    "ludics.tests.test_prreview_base": 13.7,
    "ludics.tests.test_prreview_body": 16.5,
    "ludics.tests.test_prreview_budget": 0.1,
    "ludics.tests.test_prreview_buildhistory": 0.0,
    "ludics.tests.test_prreview_commentonly": 0.0,
    "ludics.tests.test_prreview_core": 1.3,
    "ludics.tests.test_prreview_evidence": 0.0,
    "ludics.tests.test_prreview_gate": 0.7,
    "ludics.tests.test_prreview_images": 0.0,
    "ludics.tests.test_prreview_jobsteps": 0.0,
    "ludics.tests.test_prreview_localreview": 2.4,
    "ludics.tests.test_prreview_measurement": 0.5,
    "ludics.tests.test_prreview_merge": 24.0,
    "ludics.tests.test_prreview_mergebuild": 88.9,
    "ludics.tests.test_prreview_mergedry": 54.9,
    "ludics.tests.test_prreview_mergeholds": 37.3,
    "ludics.tests.test_prreview_mergelease": 1.7,
    "ludics.tests.test_prreview_mergeline": 61.2,
    "ludics.tests.test_prreview_parity": 3.5,
    "ludics.tests.test_prreview_pathargs": 1.7,
    "ludics.tests.test_prreview_pushlog": 0.0,
    "ludics.tests.test_prreview_readers": 0.2,
    "ludics.tests.test_prreview_rerun": 0.2,
    "ludics.tests.test_prreview_runevidence": 1.4,
    "ludics.tests.test_prreview_runners": 0.4,
    "ludics.tests.test_prreview_scan": 2.6,
    "ludics.tests.test_prreview_scratchspace": 0.1,
    "ludics.tests.test_prreview_stategrid": 0.0,
    "ludics.tests.test_prreview_watch": 11.5,
    "ludics.tests.test_prreview_writers": 1.1,
    "ludics.tests.test_suitetrace": 8.0,
    "ludics.tests.test_tests_package": 2.8,
    "ludics.tests.test_trackedfiles": 0.2,
    "ludics.tests.test_unstick_turnlock": 10.1,
    "ludics.tests.test_worktreeadd": 0.9,
}


@dataclass(frozen=True)
class ShardPlan:
    index: int
    total: int
    modules: tuple[str, ...]
    planned: float
    scaled: float
    headroom: float
    unrecorded: tuple[str, ...]
    floor: float  # the least headroom: min_headroom, and one default charge while unrecorded is empty


def modules(root: Path) -> list[str]:
    result = []
    for path in sorted(root.rglob("test_*.py")):
        relative = path.relative_to(root).with_suffix("")
        if not all(p.isidentifier() for p in relative.parts) or not all(
            (parent / "__init__.py").is_file()
            for parent in path.parents if parent != root and root in parent.parents
        ):
            raise ValueError(f"non-importable test module: {shlex.quote(str(path))}")
        result.append(".".join(relative.parts))
    if not result:
        raise ValueError("no test modules beneath lib/")
    return result


def select(all_modules: list[str], cuts: list[str], shard: str) -> list[str]:
    if not re.fullmatch(r"[0-9]+/[0-9]+", shard):
        raise ValueError(f"want 0-based I/N, got {shard!r}")
    index, total = map(int, shard.split("/"))
    if total != len(cuts) + 1 or not 0 <= index < total:
        raise ValueError(f"shard {shard!r} does not match {len(cuts)} cuts: shards are numbered from 0"
                         f" (0/{len(cuts) + 1} to {len(cuts)}/{len(cuts) + 1})")
    positions = [0]
    for cut in cuts:
        if cut not in all_modules:
            raise ValueError(f"cut names no module: {shlex.quote(cut)}")
        position = all_modules.index(cut)
        if position <= positions[-1]:
            raise ValueError(f"cut leaves an empty/unordered part: {shlex.quote(cut)}")
        positions.append(position)
    positions.append(len(all_modules))
    return all_modules[positions[index]:positions[index + 1]]


def check_headroom(
    all_modules: list[str],
    cuts: list[str],
    watchdog: float,
    timings: Mapping[str, float] | None = None,
    *,
    slow_scale: float = SLOW_RUNNER_SCALE,
    min_headroom: float = MIN_HEADROOM_SECONDS,
    unrecorded_seconds: float = UNRECORDED_MODULE_SECONDS,
) -> list[ShardPlan]:
    if isinstance(watchdog, bool) or not math.isfinite(watchdog) or watchdog <= 0:
        raise ValueError(f"watchdog must be a positive finite number, got {watchdog!r}")
    if isinstance(slow_scale, bool) or not math.isfinite(slow_scale) or slow_scale <= 0:
        raise ValueError(f"slow_scale must be a positive finite number, got {slow_scale!r}")
    if isinstance(min_headroom, bool) or not math.isfinite(min_headroom) or min_headroom < 0 or min_headroom >= watchdog:
        raise ValueError(
            f"min_headroom must be finite and in [0, watchdog), got {min_headroom!r} for watchdog {watchdog!r}"
        )
    if isinstance(unrecorded_seconds, bool) or not math.isfinite(unrecorded_seconds) or unrecorded_seconds < 0:
        raise ValueError(f"unrecorded_seconds must be finite and >= 0, got {unrecorded_seconds!r}")

    table = MODULE_TIMINGS if timings is None else timings
    known = set(all_modules)
    for name, seconds in sorted(table.items()):
        if name not in known:
            raise ValueError(f"timing entry names no module: {shlex.quote(name)}")
        if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"invalid timing for {shlex.quote(name)}: {seconds!r}")

    total = len(cuts) + 1
    plans: list[ShardPlan] = []
    violations: list[str] = []
    for index in range(total):
        selected = select(all_modules, cuts, f"{index}/{total}")
        weights: list[tuple[float, str]] = []
        unrecorded: list[str] = []
        for module in selected:
            if module in table:
                weight = float(table[module])
            else:
                weight = float(unrecorded_seconds)
                unrecorded.append(module)
            weights.append((weight, module))
        planned = sum(weight for weight, _ in weights)
        scaled = planned * slow_scale
        headroom = watchdog - scaled
        # A module added to a shard without one spends the room kept here, so it cannot refuse.
        new_module_room = 0.0 if unrecorded else unrecorded_seconds * slow_scale
        floor = min_headroom + new_module_room
        plans.append(
            ShardPlan(
                index=index,
                total=total,
                modules=tuple(selected),
                planned=planned,
                scaled=scaled,
                headroom=headroom,
                unrecorded=tuple(unrecorded),
                floor=floor,
            )
        )
        # Allow a tiny floating-point tolerance so exact boundary equality passes.
        if headroom + 1e-9 < floor:
            heaviest = ", ".join(
                f"{shlex.quote(mod)}={weight:.1f}s"
                for weight, mod in sorted(weights, key=lambda item: (-item[0], item[1]))[:3]
            )
            kept = f" ({new_module_room:.1f}s of it for a new module)" if new_module_room else ""
            violations.append(
                f"shard {index}/{total}: planned {planned:.1f}s, scaled x{slow_scale:g} = {scaled:.1f}s, "
                f"headroom {headroom:.1f}s < {floor:.1f}s{kept} under {watchdog:g}s watchdog "
                f"(heaviest: {heaviest})"
            )
    if violations:
        raise ValueError("insufficient shard headroom:\n  " + "\n  ".join(violations))
    return plans


class TimedModule(unittest.TestSuite):
    """Time one loaded module suite without changing unittest's shared result."""

    def __init__(self, name: str, suite: unittest.TestSuite):
        super().__init__([suite])
        self.name = name

    def run(self, result, debug=False):
        started = time.monotonic()
        try:
            return super().run(result, debug)
        finally:
            print(f"--- {time.monotonic() - started:.3f}s: {self.name}", flush=True)


RUN_MARK = "run-python-tests.py: unittest run {} "  # the run's token: 16 lowercase hex digits


def _one_line(text: str) -> str:
    """``text`` on one physical line: a backslash doubled, any other unprintable character escaped."""
    return "".join(
        "\\\\" if char == "\\" else char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def _class_name(cls: type) -> str:
    return cls.__qualname__ if cls.__module__ == "builtins" else f"{cls.__module__}.{cls.__qualname__}"


class _Outcomes(unittest.TextTestResult):
    """unittest's verbose result, noting each failure as it is reported: its kind, its exception's
    class and the test's id, read then (a subtest's parameters can change after it)."""

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.failing: list[str] = []

    def _note(self, kind: str, cls: str, test: Any) -> None:
        self.failing.append(f"{kind} {_one_line(cls)} {_one_line(test.id())}")

    def addFailure(self, test, err):
        self._note("FAIL", _class_name(err[0]), test)
        super().addFailure(test, err)

    def addError(self, test, err):
        self._note("ERROR", _class_name(err[0]), test)
        super().addError(test, err)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self._note("FAIL" if issubclass(err[0], test.failureException) else "ERROR", _class_name(err[0]), subtest)
        super().addSubTest(test, subtest, err)

    def addUnexpectedSuccess(self, test):
        self._note("UNEXPECTED-SUCCESS", "-", test)
        super().addUnexpectedSuccess(test)


def record(line: str, stream: Any = None) -> None:
    """A protocol line (the module docstring's summary) on a physical line of its own: whatever the
    tests or their interpreter wrote with no final newline ends before it, on a line kept as is."""
    sys.stdout.flush()
    sys.stderr.flush()
    print(f"\n{line}", file=stream or sys.stdout, flush=True)


def run_modules(selected: list[str], token: str | None = None, shares: unittest.TestSuite | None = None):
    """Run the modules in this process, or the ``shares`` that run them, and report the run."""
    # The run's report is delimited for a reader of the log (the module docstring's summary):
    # the begin line precedes loading, so a failed import is inside, as an ERROR.
    mark = RUN_MARK.format(token or secrets.token_hex(8))
    record(f"{mark}begins", sys.stderr)
    if shares is None:
        loader = unittest.TestLoader()
        # Load every module before running any, just as loadTestsFromNames did before
        # timing. Keep one outer suite/result so module/class fixtures and errors retain
        # unittest's ordering and failure semantics (including failed imports).
        loaded = loader.loadTestsFromNames(selected)
        suite = unittest.TestSuite(
            TimedModule(name, tests) for name, tests in zip(selected, loaded, strict=True)
        )
    else:
        suite = shares
    result = unittest.TextTestRunner(verbosity=2, resultclass=_Outcomes).run(suite)
    # What the last fixtures printed lands inside the run, and a fresh line (after output with no
    # newline) starts the summary. The count is unittest's own: a failure noted otherwise than
    # through _Outcomes leaves the count off its lines, and the run does not close.
    sys.stdout.flush()
    print(file=sys.stderr)
    for line in sorted(result.failing):
        print(f"{mark}failing test: {line}", file=sys.stderr)
    count = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
    print(f"{mark}ends: {count} failing", file=sys.stderr, flush=True)
    return result


def load_cuts(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"cannot read cuts file {shlex.quote(str(path))}: {error}") from error
    cuts: list[str] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        entry = raw_line.strip()
        if not entry or entry.startswith("#"):
            continue
        if not all(part.isidentifier() for part in entry.split(".")):
            raise ValueError(
                f"invalid cut in {shlex.quote(str(path))}:{lineno}: {shlex.quote(entry)}"
            )
        cuts.append(entry)
    return cuts


def resolve_cuts(
    cuts_file: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    environ = os.environ if env is None else env
    if "PYTHON_TEST_CUTS" in environ:
        raw = environ["PYTHON_TEST_CUTS"]
        return raw.split("|") if raw else []
    return load_cuts(DEFAULT_CUTS_FILE if cuts_file is None else cuts_file)


def resolve_modules(names: list[str], all_modules: list[str]) -> list[str]:
    """Each name as the importable one unittest loads, or ValueError (the module docstring's grammar)."""
    if not names:
        raise ValueError("--modules requires at least one module name")
    resolved: list[str] = []
    for name in names:
        parts = name.split(".")
        if not all(part.isidentifier() for part in parts):
            raise ValueError(f"invalid module name: {shlex.quote(name)}")
        # A module directly beneath lib/ has no dotted path: its name is a bare one like any other.
        matches = [module for module in all_modules if "." in module and f"{name}.".startswith(f"{module}.")]
        if matches:
            selector = parts[len(matches[0].split(".")):]
        else:
            matches = [module for module in all_modules if module.rpartition(".")[2] == parts[0]]
            selector = parts[1:]
        if len(matches) > 1:
            raise ValueError(f"ambiguous module name: {shlex.quote(name)} (one of {', '.join(matches)})")
        if not matches:
            raise ValueError(
                f"no such test module beneath lib/: {shlex.quote(name)} (want a full name such as "
                f"{all_modules[0]}, or its last component)"
            )
        if len(selector) > 2:
            raise ValueError(f"more than .Class.test_method after the module: {shlex.quote(name)}")
        resolved.append(".".join([matches[0], *selector]))
    return resolved


# One slot still holds one batch. Even six pairs fit on the measured MacBook
# (#1836). Keep this fixed across runs and share it with shell callers.
JOBS = 2


FOREIGN_BOX = "foreign-box"
# The forwarded names whose value is not a bare box name. Well-formed, so that what a fixture
# inherits is refused for the box it names, as on a leg, and not for its spelling.
FOREIGN_FORMS = {
    "FLEET_HOSTNAME_MAP": f"{FOREIGN_BOX}={FOREIGN_BOX}",
    "FLEET_ANCHOR_STATE": f"/{FOREIGN_BOX}",
    "FLEET_BOX_CORRECTNESS_SLOTS": f"{FOREIGN_BOX}=1",
    "FLEET_BOX_GPU_TOKENS": f"{FOREIGN_BOX}=1",
    "FLEET_SKILLS_REPO": f"/{FOREIGN_BOX}",
    "FLEET_RUNNER_GRACE": "7",
}


# Run by a second interpreter, so that this one imports nothing of the package. The package's modules are
# compiled first, by hash, so that no import writes a .pyc of one that is checked by time alone; a compile
# that fails fails the fill. The imports are for the standard library's .pyc, which no test edits.
FILL_BYTECODE = """\
import importlib, py_compile, sys
from pathlib import Path
lib = Path(sys.argv[1])
sys.path.insert(0, str(lib))
paths = [path for path in sorted((lib / "ludics").rglob("*.py")) if "tests" not in path.relative_to(lib).parts]
for path in paths:
    py_compile.compile(str(path), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
for path in paths:
    parts = path.relative_to(lib).with_suffix("").parts
    if parts[-1] == "__main__":
        continue
    try:
        importlib.import_module(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    except Exception:
        pass  # for the module's own tests to report
"""


FILL_SECONDS = 60  # a fill takes about 1.5; it runs before the tests' watchdog is armed


@contextmanager
def kept_bytecode(lib: Path) -> Iterator[None]:
    """Compiled modules for the programs the tests start (the module docstring)."""
    if not (lib / "ludics" / "__init__.py").is_file():
        yield
        return
    with tempfile.TemporaryDirectory(prefix="ludics-tests-bytecode.", ignore_cleanup_errors=True) as directory:
        env = {name: value for name, value in os.environ.items() if name != "PYTHONDONTWRITEBYTECODE"}
        env["PYTHONPYCACHEPREFIX"] = os.path.realpath(directory)
        no_path = ["-P"] if sys.version_info >= (3, 11) else []
        try:
            subprocess.run([sys.executable, "-X", "utf8", *no_path, "-c", FILL_BYTECODE, str(lib)], env=env, check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=FILL_SECONDS)
        except (OSError, subprocess.SubprocessError):
            yield
            return
        before = os.environ.get("PYTHONPYCACHEPREFIX")
        os.environ["PYTHONPYCACHEPREFIX"] = env["PYTHONPYCACHEPREFIX"]
        try:
            yield
        finally:
            if before is None:
                del os.environ["PYTHONPYCACHEPREFIX"]
            else:
                os.environ["PYTHONPYCACHEPREFIX"] = before


@contextmanager
def foreign_env() -> Iterator[None]:
    """--foreign-env (the module docstring). Restores nothing: the run is the process's last act."""
    # Imported here: this script also runs over trees with no ludics package, and under a python3
    # too old for it (test-python-shards.py).
    from ludics.fleetworker.config import REGISTRY_PIN, registry_pin
    from ludics.fleetworker.identity import IDENTITY
    from ludics.fleetworker.transport import FORWARDED

    os.environ.update({name: FOREIGN_FORMS.get(name, FOREIGN_BOX) for name in FORWARDED})
    os.environ[REGISTRY_PIN] = registry_pin(FOREIGN_BOX, FOREIGN_FORMS["FLEET_ANCHOR_STATE"])
    for name, _ in IDENTITY:
        os.environ.pop(name, None)
    # What a test leaves behind (a directory without write permission, say) is no failure of the run.
    with tempfile.TemporaryDirectory(prefix="lt-", ignore_cleanup_errors=True) as directory:
        link = os.path.join(directory, "l")
        os.mkdir(os.path.join(directory, "d"))
        os.symlink("d", link)
        os.environ["TMPDIR"] = link
        tempfile.tempdir = None  # gettempdir() keeps its first answer, the directory above
        yield


def checkout_around(directory: str) -> tuple[Path, os.stat_result] | None:
    """The nearest directory at or above ``directory``, links resolved, with a .git entry of any kind,
    and that entry's own status, from the one look that found it: it may be gone at the next."""
    real = Path(directory).resolve()
    for parent in (real, *real.parents):
        try:
            return parent, os.lstat(parent / ".git")
        except (OSError, ValueError):  # as os.path.lexists reads them
            continue
    return None


def entry_words(entry: Path, seen: os.stat_result) -> str:
    """What the status ``seen`` says of ``entry``, and whether the entry has gone since."""
    kinds = {stat.S_IFDIR: "a directory", stat.S_IFREG: "a file", stat.S_IFLNK: "a link"}
    kind = kinds.get(stat.S_IFMT(seen.st_mode), "neither a directory, a file nor a link")
    try:
        import pwd

        owner = pwd.getpwuid(seen.st_uid).pw_name
    except (ImportError, KeyError):  # Windows; a user this box has no name for
        owner = f"uid {seen.st_uid}"
    # st_ctime: a copy or an unpacked archive can carry an older st_mtime along.
    age = timedelta(seconds=max(0, int(time.time() - seen.st_ctime)))
    gone = "" if os.path.lexists(entry) else ", gone since"
    return f"{kind}, owner {owner}, last changed {age} ago{gone}"


def _replay(log: BinaryIO, size: int, child: str) -> None:
    # A descendant can still hold the descriptor after the watchdog kills
    # the child. Don't wait for EOF or, on POSIX, change a surviving writer's offset.
    offset = 0
    while offset < size:
        count = min(size - offset, 65536)
        if hasattr(os, "pread"):
            data = os.pread(log.fileno(), count, offset)
        else:  # Windows
            log.seek(offset)
            data = log.read(count)
        if not data:
            raise OSError(f"short read of Python {child} log")
        sys.stderr.buffer.write(data)
        offset += len(data)


def run_children(
    argvs: list[list[str]],
    jobs: int,
    *,
    script_path: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
    foreign: bool = False,
) -> Iterator[tuple[str, int, BinaryIO, int]]:
    """Run this script once with each argument list, ``jobs`` at once: each child's token, exit status,
    log and the log's size at its exit, in the order given. The log is closed at the next one."""
    script = Path(__file__).resolve() if script_path is None else script_path
    base_cmd = [sys.executable, "-B", "-X", "utf8"]
    if sys.version_info >= (3, 11):
        base_cmd.append("-P")
    base_cmd.append(str(script))
    if foreign:
        base_cmd.append("--foreign-env")

    def run(index: int) -> tuple[str, int, int]:
        token = secrets.token_hex(8)
        log = logs[index]
        try:
            rc = runner([*base_cmd, "--token", token, *argvs[index]],
                        stdout=log, stderr=subprocess.STDOUT, check=False).returncode
        except OSError as error:
            # Leave the run unclosed, as for a watchdog exit. Other children still run.
            log.write(f"run-python-tests.py: cannot start child: {error.strerror}\n".encode())
            rc = 1
        return token, rc, os.fstat(log.fileno()).st_size

    # map yields in the order given, so the first failure is independent of timing.
    with ExitStack() as stack:
        logs = [stack.enter_context(tempfile.TemporaryFile(buffering=0)) for _ in argvs]
        pool = stack.enter_context(ThreadPoolExecutor(jobs))
        for index, (token, rc, size) in enumerate(pool.map(run, range(len(argvs)))):
            yield token, rc, logs[index], size
            logs[index].close()


def run_all_shards(
    all_modules: list[str],
    cuts: list[str],
    *,
    script_path: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
    foreign: bool = False,
) -> int:
    total = len(cuts) + 1
    # Validate and freeze every shard slice before spawning any child process.
    slices = [select(all_modules, cuts, f"{index}/{total}") for index in range(total)]
    started = time.monotonic()
    failures: list[tuple[str, int]] = []
    children = run_children([["--modules", *part] for part in slices], JOBS,
                            script_path=script_path, runner=runner, foreign=foreign)
    for index, (token, rc, log, size) in enumerate(children):
        shard = f"{index}/{total}"
        record(f"Python shard {shard}: {len(slices[index])} modules, run {token}")
        _replay(log, size, f"shard {shard}")
        if rc != 0:
            mapped = 128 - rc if rc < 0 else rc
            failures.append((shard, mapped))
            record(f"run-python-tests.py: shard {shard} failed (exit {rc}), run {token}", sys.stderr)
    elapsed = time.monotonic() - started
    if failures:
        summary = ", ".join(f"{shard} (exit {rc})" for shard, rc in failures)
        record(f"run-python-tests.py: {len(failures)} of {total} shards failed ({elapsed:.1f}s): {summary}", sys.stderr)
        return failures[0][1]
    record(f"All {total} Python shards passed ({len(all_modules)} modules, {elapsed:.1f}s)")
    return 0


# What a unittest result holds as pairs of a test and a text, and the outcomes a child hands over.
PAIRS = ("failures", "errors", "skipped", "expectedFailures")


def write_outcomes(result: _Outcomes, path: str) -> None:
    said: dict[str, Any] = {name: [[result.getDescription(test), text] for test, text in getattr(result, name)]
                            for name in PAIRS}
    said |= {"testsRun": result.testsRun, "failing": result.failing,
             "unexpectedSuccesses": [result.getDescription(test) for test in result.unexpectedSuccesses]}
    with open(path, "x", encoding="utf-8") as file:
        json.dump(said, file)


class Described(str):
    """A test of a child's, as its result described it."""

    def shortDescription(self) -> None:
        return None


class Shares(unittest.TestSuite):
    """The names, those of each part run by a child of this script, their outcomes added to the one result."""

    def __init__(self, parts: list[list[str]], jobs: int, *, foreign: bool = False,
                 runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run):
        super().__init__()
        self.parts = sorted(parts, key=lambda names: recorded_seconds(names[0]), reverse=True)
        self.jobs = jobs
        self.foreign = foreign
        self.runner = runner

    def run(self, result, debug=False):
        with tempfile.TemporaryDirectory(prefix="ludics-tests-shares.") as directory:
            paths = [os.path.join(directory, str(index)) for index in range(len(self.parts))]
            argvs = [["--outcomes", path, "--modules", *names] for path, names in zip(paths, self.parts, strict=True)]
            children = run_children(argvs, self.jobs, runner=self.runner, foreign=self.foreign)
            for index, (token, rc, log, size) in enumerate(children):
                names, share = " ".join(self.parts[index]), f"share {index + 1}/{len(self.parts)}"
                record(f"Python {share}: {names}, run {token}")
                _replay(log, size, share)
                self._add(result, names, rc, size, paths[index])
        return result

    def _add(self, result: _Outcomes, names: str, rc: int, size: int, path: str) -> None:
        try:
            said = json.loads(Path(path).read_bytes())
        except (OSError, ValueError):
            said = None
        if said is not None:
            result.testsRun += said["testsRun"]
            result.failing += said["failing"]
            for kind in PAIRS:
                getattr(result, kind).extend((Described(test), text) for test, text in said[kind])
            result.unexpectedSuccesses.extend(map(Described, said["unexpectedSuccesses"]))
            if size and rc == (1 if said["failing"] else 0):
                return
        why = f"its process ended with exit status {rc} " + ("before it reported" if said is None else "after its report")
        why += "" if size else ", with an empty log"
        result.failing.append(f"ERROR - {names} ({why})")
        result.errors.append((Described(names), why + "\n"))


def by_module(names: list[str], all_modules: list[str]) -> list[list[str]]:
    """The resolved names, with those of one module that follow each other together."""
    def module(name: str) -> str:
        return next(module for module in all_modules if f"{name}.".startswith(f"{module}."))

    return [list(part) for _, part in groupby(names, module)]


def recorded_seconds(name: str) -> float:
    """The seconds MODULE_TIMINGS gives the module of a resolved name."""
    return next((seconds for module, seconds in MODULE_TIMINGS.items() if f"{name}.".startswith(f"{module}.")),
                UNRECORDED_MODULE_SECONDS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--shard", action="append", help="0-based I/N shard to list or run (one; --all runs every shard)")
    mode.add_argument(
        "--all",
        action="store_true",
        help=f"run every shard, up to {JOBS} at once (fresh watchdog per shard)",
    )
    mode.add_argument("--print-jobs", action="store_true", help="print the parallel jobs per batch and exit")
    mode.add_argument(
        "--modules",
        action="extend",
        nargs="+",
        metavar="MODULE",
        help="run these test modules, in this process without --jobs: ludics.tests.test_x or test_x, optionally with .Class.test_method",
    )
    mode.add_argument(
        "--check-headroom",
        action="store_true",
        help="validate shard cuts headroom against MODULE_TIMINGS and exit",
    )
    parser.add_argument(
        "--foreign-env",
        action="store_true",
        help="with --shard, --all or --modules: run under an execution leg's forwarded settings, naming a box of no "
        "fixture's, a TMPDIR that is a link and no coordinator identity, as CI's shards do",
    )
    parser.add_argument("--list", action="store_true", help="list modules without importing them")
    parser.add_argument(
        "--watchdog",
        type=float,
        help="watchdog seconds for --check-headroom (defaults to LUDICS_TEST_WATCHDOG)",
    )
    parser.add_argument(
        "--token",
        help="with --modules, whose names are then run as given: the run's report token, 16 lowercase hex digits "
        "(--all and --jobs name each child's)",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        metavar="N",
        help="with --modules: run each module in a process of its own, N at once, and report them as one run",
    )
    parser.add_argument("--outcomes", metavar="FILE", help="with --token: where a child of --jobs writes its outcomes")
    args = parser.parse_args(argv)
    if args.token is not None and (args.modules is None or not re.fullmatch(r"[0-9a-f]{16}", args.token)):
        parser.error("--token takes 16 lowercase hex digits and requires --modules")
    if args.jobs is not None and (args.modules is None or args.token is not None or args.jobs < 1):
        parser.error("--jobs takes a number of 1 or more and requires --modules without --token")
    if args.outcomes is not None and args.token is None:
        parser.error("--outcomes requires --token")
    if args.shard is not None and len(args.shard) > 1:
        parser.error(
            f"--shard given {len(args.shard)} times: a run is one shard under one watchdog; --all runs every shard"
        )
    if args.list and not args.shard:
        parser.error("--list requires --shard")
    if args.foreign_env and (args.list or args.print_jobs or args.check_headroom):
        parser.error("--foreign-env requires a run: --shard without --list, --all or --modules")
    if args.watchdog is not None and not args.check_headroom:
        parser.error("--watchdog requires --check-headroom")

    if args.print_jobs:
        print(JOBS)
        return 0

    if not (args.list or args.check_headroom):
        found = checkout_around(tempfile.gettempdir())
        if found is not None:
            checkout, seen = found
            print(
                f"run-python-tests.py: the temp directory {_one_line(shlex.quote(tempfile.gettempdir()))} is inside the "
                f"checkout {_one_line(shlex.quote(str(checkout)))} (its .git: {entry_words(checkout / '.git', seen)}): "
                "set TMPDIR to a directory outside every checkout. No test ran",
                file=sys.stderr,
            )
            return 2

    root = Path(__file__).resolve().parent.parent / "lib"
    if args.modules is not None:
        try:
            known = [] if args.token is not None else modules(root)
            selected = args.modules if args.token is not None else resolve_modules(args.modules, known)
        except ValueError as error:
            parser.error(str(error))
        sys.path.insert(0, str(root))
        if args.jobs is not None:
            shares = Shares(by_module(selected, known), args.jobs, foreign=args.foreign_env)
            with kept_bytecode(root):
                return 0 if run_modules(selected, shares=shares).wasSuccessful() else 1
        # The parent has filled the one its children, which carry a token, inherit.
        with kept_bytecode(root) if args.token is None else nullcontext(), \
                foreign_env() if args.foreign_env else nullcontext():
            result = run_modules(selected, args.token)
            if args.outcomes is not None:
                write_outcomes(result, args.outcomes)
            return 0 if result.wasSuccessful() else 1

    try:
        cuts = resolve_cuts()
    except ValueError as error:
        print(f"run-python-tests.py: {error}", file=sys.stderr)
        return 1
    if args.all:
        try:
            all_modules = modules(root)
            select(all_modules, cuts, f"0/{len(cuts) + 1}")  # a bad cut refuses before anything is spawned
            with kept_bytecode(root):
                return run_all_shards(all_modules, cuts, foreign=args.foreign_env)
        except ValueError as error:
            print(f"run-python-tests.py: {error}", file=sys.stderr)
            return 1
    if args.check_headroom:
        watchdog = args.watchdog
        if watchdog is None:
            env_watchdog = os.environ.get("LUDICS_TEST_WATCHDOG", "").strip()
            if not env_watchdog:
                parser.error("--check-headroom requires --watchdog or LUDICS_TEST_WATCHDOG")
            try:
                watchdog = float(env_watchdog)
            except ValueError:
                parser.error(f"invalid LUDICS_TEST_WATCHDOG: {env_watchdog!r}")
        try:
            plans = check_headroom(modules(root), cuts, watchdog)
        except ValueError as error:
            print(f"run-python-tests.py: {error}", file=sys.stderr)
            return 1
        for plan in plans:
            extra = f" ({len(plan.unrecorded)} unrecorded)" if plan.unrecorded else ""
            print(
                f"shard {plan.index}/{plan.total}: {len(plan.modules)} modules{extra}, "
                f"planned {plan.planned:.1f}s, scaled x{SLOW_RUNNER_SCALE:g} = {plan.scaled:.1f}s, "
                f"headroom {plan.headroom:.1f}s (min {plan.floor:.1f}s)"
            )
        return 0

    try:
        selected = select(modules(root), cuts, args.shard[0])
    except ValueError as error:
        parser.error(str(error))
    if args.list:
        print("\n".join(selected))
        return 0
    # A shard run alone prints its header in one spelling and without a token: no exit record
    # follows it, so ship-pr's merge build reads none of its run (only --all's).
    index, total = map(int, args.shard[0].split("/"))
    record(f"Python shard {index}/{total}: {len(selected)} modules")
    sys.path.insert(0, str(root))
    with kept_bytecode(root), foreign_env() if args.foreign_env else nullcontext():
        return 0 if run_modules(selected).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())

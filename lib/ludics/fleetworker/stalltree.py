"""A STALL's process and slot reads (ludics#1745): what ``wave drive`` (wavedrive.py, A STALL) reads of
a RUNNING worker beyond its status line, and the judgements it makes of them.

THE TREE, ``status <box> <name> --tree`` (farside.py's STATUS_TREE): one ``TREE roots=<pids>`` line,
then one ``PROC <pid> <ppid> <time> <start> <args>`` line per strict descendant of the worker's CLI
processes. A fail-closed allowlist: a reading with no ``TREE roots=`` line is unread (``parse_tree``
None), and a PROC line that does not read is no process. A process is its pid AND its start (on
Linux ``T<tick>``, the kernel's start tick, which a clock step does not move; elsewhere the five
words of ps's ``lstart``, whitespace collapsed), so a reused pid is a new process. Its CPU time
is ps's cumulative ``time`` in one of two shapes and no other: procps ``[DD-]HH:MM:SS`` (Linux) and
BSD ``M:SS.cc``, minutes uncapped (macOS); any other leaves that process's CPU unread (it still
counts as an ancestor). ``%cpu`` is never read: it is a decaying recent average on macOS and a
lifetime average on Linux.

THE BUSY STEP (``busy_step``): two samples a poll apart. A process present in both, with a CPU time
that did not go down over a positive interval of this driver's clock, is busy over that interval when
it gained at least ``BUSY_SHARE`` CPU-seconds per wall second; its streak starts at the earlier
sample and lasts while every interval after it is busy. Each process keeps its own last JUDGED read:
an interval shorter than ``BUSY_SPAN`` that shows the share is judged busy and extends the streak (a
continuously busy child polled at 870, 899 and 900 s is told at 900), while one that does not is
inconclusive and leaves the judged read standing, so procps's whole CPU-seconds cannot read a
CPU-bound process as idle on a short poll. A streak is credited only through its last judged read
(``busy_for``): the inconclusive time since earns it nothing. Its boundary: a short interval's whole
CPU-seconds can overstate a gain by under a second, so a process that went idle within a short
interval can be credited at most that interval (under ``BUSY_SPAN``). Anything else -- a new
process, an interval not busy, a CPU time that went down, a clock that ran back -- has no streak. An unread tree keeps the
previous sample, so the next delta is an average across the gap. A process that lives within one
poll is never measured: a run of short children earns no streak, which is this read's boundary.
The samples live in ``logs/drive.busy`` (``load_busy``/``save_busy``), their own versioned file: a
missing, torn or other-version file starts every streak afresh, which delays a line, never adds one.

THE SLOTS, ``status <box> <name> --slots`` (farside.py's STATUS_SLOTS): one ``SLOTS`` line, then the
box's ``execution slot --holders`` lines as ``SLOT <json>`` (holders.py's header is their format), or
one ``SLOT? ...`` line for a listing that did not run (``parse_slots`` None). Only a ``held`` line
whose ``record`` THE CONFIRMATION gives ``confirmed`` is read; its ``pid``, ``own_checkout``,
``deadline``, ``left`` and ``taken``, and the line's ``at``.

THE OWN HOLD (``own_hold``): a confirmed hold whose ``own_checkout`` is the worker's checkout (the
board row's ``worktree``, which a launch records resolved, ``pwd -P``, as the slot resolves the
record's; compared as execution.py's ``same_checkout``) explains the worker's quiet
while its ``--deadline`` has time left (``left`` above 0), or, with no deadline, while it has held the
slot less than the stall bound (``at`` minus ``taken``, both the box's clock). Nothing else does: a
hold of another checkout, an unconfirmed or unknown record, a record with no ``own_checkout``, a
batch waiting for a slot, a leg on another box.

THE SLOT SUBTREES (``in_slot``): a process whose ancestor chain in the tree (itself included) holds
the pid of any confirmed hold, whatever its checkout, runs in a slot, and its CPU is not A STALL's.
"""

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from ludics.fleetworker.execution import same_checkout
from ludics.fleetworker.wavebrief import write_atomically

BUSY_SHARE = 0.8  # CPU-seconds per wall second: a process this busy over an interval is CPU-bound
BUSY_STATE = 2  # logs/drive.busy's version (2: each process's own judged read, ludics#1745's confirm)
BUSY_SPAN = 20.0  # seconds: the shortest interval judged NOT busy; a shorter one without the share keeps the judged read
PROC_LINE = re.compile(r"PROC +([0-9]+) +([0-9]+) +(\S+) +(T[0-9]+|\S+ +\S+ +\S+ +\S+ +\S+)(?: +(.*))?")
PROCPS_TIME = re.compile(r"(?:([0-9]+)-)?([0-9]{2,}):([0-9]{2}):([0-9]{2})")
BSD_TIME = re.compile(r"([0-9]+):([0-9]{2})\.([0-9]{2})")


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    cpu: float | None  # seconds; None: its time did not read
    start: str
    args: str

    @property
    def key(self) -> str:
        return f"{self.pid} {self.start}"


@dataclass(frozen=True)
class Tree:
    procs: tuple[Proc, ...]

    def parents(self) -> dict[int, int]:
        return {p.pid: p.ppid for p in self.procs}


@dataclass(frozen=True)
class Busy:
    """A process busy through a streak: since when, through which judged sample, and its CPU share
    over that span."""
    proc: Proc
    since: float
    through: float
    share: float


@dataclass(frozen=True)
class Hold:
    """A confirmed held slot (THE SLOTS)."""
    slot: object
    pid: int
    own_checkout: str | None
    deadline: int | None
    left: int | None
    age: float | None  # seconds it has been held, on the box's clock; None unread


def cputime(text: str) -> float | None:
    """ps's ``time``, in seconds, from the two shapes THE TREE reads, or None."""
    if m := PROCPS_TIME.fullmatch(text):
        return int(m.group(1) or 0) * 86400 + int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4))
    if m := BSD_TIME.fullmatch(text):
        return int(m.group(1)) * 60 + int(m.group(2)) + int(m.group(3)) / 100
    return None


def parse_tree(out: str) -> Tree | None:
    """THE TREE from ``status --tree``'s output, or None when it did not read."""
    lines = out.splitlines()
    if not any(line.startswith("TREE roots=") for line in lines):
        return None
    procs: list[Proc] = []
    for line in lines:
        if m := PROC_LINE.fullmatch(line.rstrip("\r")):
            procs.append(Proc(int(m.group(1)), int(m.group(2)), cputime(m.group(3)), " ".join(m.group(4).split()),
                              m.group(5) or ""))
    return Tree(tuple(procs))


def busy_step(prev: dict[str, Any] | None, tree: Tree | None, at: float) -> dict[str, Any] | None:
    """THE BUSY STEP: the worker's next sample (``{"at", "procs": {key: {"cpu", "at", "since",
    "from"}}}``: each process's CPU time at its last JUDGED read and that read's time, ``since`` its
    streak's start and ``from`` the CPU time then, both None with no streak)."""
    if tree is None:
        return prev
    before: dict[str, Any] = prev["procs"] if prev is not None else {}
    procs: dict[str, dict[str, Any]] = {}
    for p in tree.procs:
        if p.cpu is None:
            continue
        old = before.get(p.key)
        if old is None:
            procs[p.key] = {"cpu": p.cpu, "at": at, "since": None, "from": None}
            continue
        span = at - float(old["at"])
        busy = span > 0 and p.cpu >= old["cpu"] and (p.cpu - old["cpu"]) / span >= BUSY_SHARE
        if 0 <= span < BUSY_SPAN and not busy:
            procs[p.key] = old  # too short to say it was not busy: the judged read stands
            continue
        if busy:
            since, start_cpu = (old["since"], old["from"]) if old["since"] is not None else (old["at"], old["cpu"])
        else:
            since = start_cpu = None
        procs[p.key] = {"cpu": p.cpu, "at": at, "since": since, "from": start_cpu}
    return {"at": at, "procs": procs}


def busy_for(sample: dict[str, Any] | None, tree: Tree | None, bound: float) -> list[Busy]:
    """The tree's processes whose streak in ``sample`` has lasted ``bound`` seconds through its last
    JUDGED read (its own ``at``): time a short interval left unjudged credits nothing, so a process
    that went idle after its last judged read is not carried to the bound by it."""
    if sample is None or tree is None:
        return []
    out: list[Busy] = []
    for p in tree.procs:
        entry = sample["procs"].get(p.key)
        if entry is None or entry["since"] is None:
            continue
        through = float(entry["at"])
        if through - entry["since"] < bound:
            continue
        out.append(Busy(p, entry["since"], through, (entry["cpu"] - entry["from"]) / (through - entry["since"])))
    return out


def load_busy(path: str) -> dict[str, dict[str, Any]]:
    """The saved samples, keyed as A STALL's clocks; a missing, torn or other-version file, or an entry
    of another shape, is none."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or cast(dict[str, Any], data).get("v") != BUSY_STATE:
        return {}
    rows: Any = cast(dict[str, Any], data).get("rows")
    out: dict[str, dict[str, Any]] = {}
    for key, raw in cast(dict[Any, Any], rows if isinstance(rows, dict) else {}).items():
        if isinstance(key, str) and _sample(raw):
            out[key] = cast(dict[str, Any], raw)
    return out


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _sample(raw: Any) -> bool:
    if not isinstance(raw, dict) or not _number(cast(dict[str, Any], raw).get("at")):
        return False
    procs: Any = cast(dict[str, Any], raw).get("procs")
    if not isinstance(procs, dict):
        return False
    for entry in cast(dict[Any, Any], procs).values():
        if not isinstance(entry, dict) or not _number(cast(dict[str, Any], entry).get("cpu")) \
                or not _number(cast(dict[str, Any], entry).get("at")):
            return False
        since, start = cast(dict[str, Any], entry).get("since"), cast(dict[str, Any], entry).get("from")
        if not ((since is None and start is None) or (_number(since) and _number(start))):
            return False
    return True


def save_busy(path: str, rows: dict[str, dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_atomically(path, json.dumps({"v": BUSY_STATE, "rows": rows}, sort_keys=True) + "\n")


def _epoch(text: Any) -> float | None:
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_slots(out: str) -> list[Hold] | None:
    """THE SLOTS from ``status --slots``'s output: the confirmed holds, or None when it did not read."""
    lines = out.splitlines()
    if "SLOTS" not in lines or any(line.startswith("SLOT? ") for line in lines):
        return None
    holds: list[Hold] = []
    for line in lines:
        if not line.startswith("SLOT {"):
            continue
        try:
            doc: Any = json.loads(line[5:])
        except ValueError:
            continue
        if not isinstance(doc, dict) or cast(dict[str, Any], doc).get("event") != "held":
            continue
        record: Any = cast(dict[str, Any], doc).get("record")
        if not isinstance(record, dict) or cast(dict[str, Any], record).get("verdict") != "confirmed":
            continue
        rec = cast(dict[str, Any], record)
        pid = _whole(rec.get("pid"))
        if pid is None:
            continue
        own = rec.get("own_checkout")
        at, taken = _epoch(cast(dict[str, Any], doc).get("at")), _epoch(rec.get("taken"))
        holds.append(Hold(cast(dict[str, Any], doc).get("slot"), pid, own if isinstance(own, str) and own else None,
                          _whole(rec.get("deadline")), _whole(rec.get("left")),
                          None if at is None or taken is None else at - taken))
    return holds


def own_hold(holds: Sequence[Hold], worktree: str, bound: int) -> tuple[Hold | None, str]:
    """THE OWN HOLD: the hold that explains the worker's quiet now (or None), and what the slots said."""
    mine = [h for h in holds if worktree and h.own_checkout is not None and same_checkout(h.own_checkout, worktree)]
    for h in mine:
        if (h.deadline is not None and h.left is not None and h.left > 0) or (
                h.deadline is None and h.age is not None and h.age < bound):
            return h, f"its checkout's batch holds slot {h.slot}"
    if mine:
        return None, (f"its checkout's batch in slot {mine[0].slot} is past "
                      + ("its --deadline" if mine[0].deadline is not None else f"{bound // 60}m of its hold"))
    return None, "no confirmed slot hold of its checkout"


def in_slot(proc: Proc, tree: Tree, holds: Sequence[Hold]) -> bool:
    """THE SLOT SUBTREES: whether a confirmed holder's pid is in ``proc``'s ancestor chain, itself included."""
    holders = {h.pid for h in holds}
    parents, pid, seen = tree.parents(), proc.pid, set[int]()
    while pid not in seen:
        if pid in holders:
            return True
        seen.add(pid)
        if pid not in parents:
            return False
        pid = parents[pid]
    return False

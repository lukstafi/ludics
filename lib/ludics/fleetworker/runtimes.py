"""THE EXPECTED FINISH (ludics#2055): when a run would end on a box, from the box's batch log
(batchlog.py) and its slots now, so that ``execution assign`` can ask first the box where that is
soonest (assign.py, THE RANKING). Everything here is a function of text already read; assign does the
reading and decides nothing else by it: a time makes no box eligible and reserves nothing.

A KIND OF RUN is a project and a command. Two batches are of one kind when their checkouts belong to
one clone on the box (the clone itself, or a directory in its ``-worktrees`` or ``-placed`` sibling,
``clone_of``) and their commands are the same words. The need's name is no part of it: requests of one
need differ in their targets, and a targeted batch must not set the time of a full suite. A command
has a kind only where the log is sure to spell it as the request does (``command_of``), a closed list:

- the runner is an array, or a string that is exactly its own words shell-quoted, blanks between
  unquoted words aside, so that no shell expands or strips anything in it;
- the leg takes no ``--file`` (the log names the shipped copy, and not what is in it) and no
  ``--control`` (its slot runs the command twice);
- the command is shorter than the log's cut, ``COMMAND_WIDTH``.

THE TIME of a kind on a box (``Log.typical``) is the median of its passes, from the slot taken to the
command's end. A pass is a batch that exited 0, took a second at least, and ended in the last
``FRESH`` seconds by the box's own clock, which also says it has not ended in the future. A RERUN IN A
BUILT TREE is left out: a pass whose checkout earlier logged a batch at least ``REUSED`` times as long
probably had only the rest to do. (OCANNL's take 2 minutes after a failed run of 30.) The bound is a
ratio, since ordinary runs of one kind in one checkout differ by some percent either way.

THE WAIT (``wait``) is until the first of the slots this run may take (slot.py's ``slot_order``) is
free, after what is there already:

- a held slot is free when its batch ends: the batch's own kind's median less its age. Past its
  median it is expected to run on for as long as it is over; with no median, for as long again as it
  has run; for ``FLOOR`` seconds at least, so a held slot never reads as a free one;
- each live waiter, in its ``place`` in the box's queue, takes the earliest of the slots its record names,
  for its kind's median or else the log's average batch;
- each run assigned to the box that has not started takes one likewise, for as long as this run.

A held slot whose holder is not confirmed, or does not say since when, is not known to end: with no
other slot, the box has no expected finish.

NOT MODELLED: how much the runs on one box slow each other; whether this run will find a built tree;
a logged leg that also ran a control, which is one long sample of its command.
"""

import math
import re
import shlex
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import fmean, median
from typing import Any, cast

from ludics.fleetworker import batchlog
from ludics.fleetworker.placement import worktree_clone
from ludics.fleetworker.registry import checkout_key

FRESH = 14 * 86400  # seconds a pass counts for: past a weekly pause, short enough to follow a changing suite
REUSED = 2  # A RERUN IN A BUILT TREE
NO_TIME = "no recorded time of this command there"  # why a box has no estimate
NO_SLOT = "no slot there is known to come free"
FLOOR = 60  # seconds a held slot is expected to stay held, at least


def literal_argv(block: Mapping[str, Any]) -> list[str] | None:
    """The runner's words where no shell can change them (the header's first condition), else None."""
    runner: object = block.get("runner")
    if isinstance(runner, list):
        return cast(list[str], runner)
    if not isinstance(runner, str):
        return None
    # Blanks are the words' separators only where nothing is quoted: inside a quoted word they are its own.
    spelled = runner.strip(" \t") if "'" in runner else " ".join(re.split(r"[ \t]+", runner.strip(" \t")))
    try:
        words = shlex.split(spelled)
    except ValueError:
        return None
    return words if shlex.join(words) == spelled else None


def command_of(block: Mapping[str, Any]) -> str:
    """The request's command as the batch log spells it, '' when it has no kind (the header)."""
    words = literal_argv(block)
    if words is None:
        return ""
    command = shlex.join(words)
    options = cast(list[str], block.get("leg_options", []))
    if "--file" in options or "--control" in options or len(command) >= batchlog.COMMAND_WIDTH:
        return ""
    return command


def clone_of(checkout: str | None, cwd: str | None) -> str:
    """The ``checkout_key`` of the clone a batch ran under, '' for a batch that names no directory."""
    path = checkout or cwd
    return (worktree_clone(path) or checkout_key(path)) if path else ""


def seconds(batch: batchlog.Batch) -> float:
    return (batch.ended - batch.started).total_seconds()


@dataclass(frozen=True)
class Log:
    """A box's batch log as read at ``now``, the box's own clock."""

    batches: Sequence[batchlog.Batch]
    now: float

    def passes(self, clone: str, command: str) -> list[batchlog.Batch]:
        """The passes that count for a kind (THE TIME)."""
        if not clone or not command:
            return []
        return [b for b in self.batches
                if b.command == command and clone_of(b.checkout, b.cwd) == clone and b.exit == 0 and seconds(b) > 0
                and 0 <= self.now - b.ended.timestamp() <= FRESH and not self.reused(b)]

    def reused(self, batch: batchlog.Batch) -> bool:
        where = checkout_key(batch.checkout or batch.cwd or "")
        return any(b.ended <= batch.started and seconds(b) >= REUSED * seconds(batch)
                   and checkout_key(b.checkout or b.cwd or "") == where for b in self.batches)

    def typical(self, clone: str, command: str) -> float | None:
        counted = self.passes(clone, command)
        return median(map(seconds, counted)) if counted else None

    def expected(self, batch: batchlog.Identity | None) -> float | None:
        """The median of a running or waiting batch's own kind."""
        if batch is None or batch.command is None or len(batch.command) >= batchlog.COMMAND_WIDTH:
            return None
        return self.typical(clone_of(batch.checkout, batch.cwd), batch.command)


@dataclass(frozen=True)
class Box:
    """What was read on one box: its log, and the lines of ``execution slot --holders`` (holders.py)."""

    log: Log
    slots: Sequence[Mapping[str, Any]]

    def events(self, event: str) -> list[Mapping[str, Any]]:
        return [line for line in self.slots if line.get("event") == event]

    def confirmed(self) -> list[Mapping[str, Any]]:
        """The holder records that are their slots' own."""
        records = [cast(dict[str, Any], r) for line in self.events("held") if isinstance(r := line.get("record"), dict)]
        return [record for record in records if record.get("verdict") == "confirmed"]

    def live(self) -> list[batchlog.Identity] | None:
        """The batches running or waiting here, or None unless every one of them says which it is."""
        said = [batchlog.identity_of(record.get("batch")) for record in [*self.confirmed(), *self.events("waiting")]]
        known = [batch for batch in said if batch is not None]
        whole = len(known) == len(said) and len(self.confirmed()) == sum(line.get("event") != "waiting" for line in self.slots)
        return known if whole else None


def left(box: Box, line: Mapping[str, Any]) -> float:
    """Seconds until a held slot is free (THE WAIT); infinite when that is not known."""
    record: object = line.get("record")
    fields: Mapping[str, Any] = cast(dict[str, Any], record) if isinstance(record, dict) else {}
    taken: object = fields.get("taken")
    if fields.get("verdict") != "confirmed" or not isinstance(taken, str):
        return math.inf
    try:
        age = max(box.log.now - datetime.fromisoformat(taken).timestamp(), 0)
    except ValueError:
        return math.inf
    typical = box.log.expected(batchlog.identity_of(fields.get("batch")))
    return max(age if typical is None else abs(typical - age), FLOOR)


def wait(box: Box, cap: int, mine: Sequence[int], pending: Iterable[Sequence[int]], run: float) -> float:
    """THE WAIT on a box of ``cap`` slots for a run of ``run`` seconds that may take the slots ``mine``;
    ``pending`` are the slots of each run assigned here that has not started."""
    free = {index: 0.0 for index in range(1, cap + 1)}
    for line in box.slots:
        index: object = line.get("slot")
        # Several processes may hold one slot, a line each, all with its one record.
        if line.get("event") != "waiting" and isinstance(index, int) and index in free:
            free[index] = left(box, line)

    def take(slots: Sequence[int], lasting: float) -> None:
        if usable := [index for index in slots if index in free]:
            free[min(usable, key=free.__getitem__)] += lasting

    lengths = [length for length in map(seconds, box.log.batches) if length > 0]
    average = fmean(lengths) if lengths else run

    def place(line: Mapping[str, Any]) -> float:
        value: object = line.get("place")
        return value if isinstance(value, int) else math.inf

    for line in sorted(box.events("waiting"), key=place):
        # A fleet-worker older than ``order`` does not say which slots: then those this run wants.
        order: object = line.get("order", mine if line.get("phase") == "slot" else None)
        if isinstance(order, (list, tuple)):
            lasting = box.log.expected(batchlog.identity_of(line.get("batch")))
            take(cast(Sequence[int], order), average if lasting is None else lasting)
    for slots in pending:
        take(slots, run)
    return min((free[index] for index in mine if index in free), default=math.inf)


@dataclass(frozen=True)
class Estimate:
    """When a run would end on a box: ``runs`` passes with median ``run``, after ``wait`` (seconds)."""

    runs: int
    run: float
    wait: float

    @property
    def finish(self) -> float:
        return self.run + self.wait

    def said(self) -> str:
        return (f"in about {minutes(self.finish)} (median of {self.runs} run{'s' if self.runs != 1 else ''} {minutes(self.run)},"
                f" wait {minutes(self.wait)})")


def minutes(value: float) -> str:
    return f"{value / 60:.0f} min" if value >= 600 or value == 0 else f"{value / 60:.1f} min"


def planned_cpu(passes: Sequence[batchlog.Batch]) -> bool:
    """Whether a run whose request does not say is a cpu one, by a kind's passes on a box. A leg's ``kind`` there is
    ``cpu`` only when the project's slot plan answered so (leg.py, THE SLOT PLAN). With no pass, or one that was not
    cpu, it is a gpu run, as a leg whose plan names no kind is."""
    return bool(passes) and all(batch.kind == "cpu" for batch in passes)


def estimate(box: Box, clone: str, command: str, cap: int, slots_of: Callable[[bool], Sequence[int]], cpu: bool | None,
             pending: Iterable[bool | None]) -> Estimate | str:
    """This run's estimate, or why there is none: ``NO_TIME``, no counted pass, or ``NO_SLOT``. ``slots_of`` gives the
    slots a cpu or gpu batch may take there; ``cpu`` is what the request says it is, None when it says
    neither: then what its counted passes declared, gpu unless they all said cpu. ``pending``: the same of
    each run assigned here that has not started, None for one like this run."""
    counted = box.log.passes(checkout_key(clone), command)
    if not counted:
        return NO_TIME
    run = median(map(seconds, counted))
    if cpu is None:
        cpu = planned_cpu(counted)
    mine = slots_of(cpu)
    waits = wait(box, cap, mine, [mine if one is None else slots_of(one) for one in pending], run)
    return Estimate(len(counted), run, waits) if math.isfinite(waits) else NO_SLOT


def ranked(boxes: Sequence[str], finishes: Mapping[str, float]) -> list[str]:
    """``boxes`` with those that have a finish sorted by it, among the places they hold; every other box
    keeps its own. So a box without a time is asked no later than today, and gets one."""
    timed = iter(sorted((box for box in boxes if box in finishes), key=finishes.__getitem__))
    return [next(timed) if box in finishes else box for box in boxes]

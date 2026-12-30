"""THE BATCH LOG (ludics#181): one line per batch that ran in an ``execution slot`` of this box, or was
refused one after a wait, in ``<slot dir>/<box>/batches.jsonl`` (``FLEET_SLOT_STATE``, beside the slots'
lock files).

A convenience record, not an audit: nothing is refused for want of a line, and no batch run outside
a slot is looked for. ``execution conclude`` of a standing reservation lists its worker's batches
from it (execution.py, THE BATCH EVIDENCE).

WHO WRITES THE END. The slot's own process, which has been the command's parent since ludics-lite#566
(group.py): it appends the line once the command has ended, before it takes the command's status as
its own. So the batch's pid, output and verdict are what they are without the log.

THE GRAMMAR. One JSON object a line, appended as each batch ends. Slots that end together may append in
either order, so a reader takes no order from the file:

- ``started``, ``ended``: UTC, ISO 8601, whole seconds: when the slot was taken, and when the command
  had ended;
- ``exit``: the shell status the slot's caller read (124 at ``--deadline``, 128+N for signal N), and
  ``outcome``: how it ended, in holdrecord.py's words (``exited``, ``deadline``, ``signal TERM``,
  ``interrupted TERM``), since a status alone cannot tell ``exit 124`` from a deadline;
- ``waited``: whole seconds from the slot's first look at the box to the slot taken: the wait for a
  measurement to conclude and the queue for a free slot;
- ``command``: shell-quoted, cut to ``COMMAND_WIDTH`` characters (a cut one ends in ``...``);
- ``box``, ``slot`` (its index), ``pid`` (the slot's process);
- ``kind``: ``cpu`` or ``gpu``, as the batch declared (a GPU batch is the default);
- ``request``: the reservation the batch named (``--request``, a leg's or a loop run's), else null;
- ``checkout``: the checkout it named (``--own-checkout``, a leg's ``--worktree`` or a loop run's), as it was
  spelled, which is how a reservation's is compared, else null;
- ``cwd``: the directory it ran in, links resolved (a leg's: its worktree, as spelled).

A REFUSED BATCH (ludics#2105) took no slot after a wait of a second or more. Its line has no ``ended``, nor
``started``, ``slot`` or ``outcome``. It has ``refused``, when that was (as ``ended`` is), its ``waited``,
``exit``, the slot's own status (slot.py's THE STATUSES), and the other fields above. A batch refused sooner
leaves none: it waited for nothing, and a loop that asks again and again with ``--wait 0`` would push the
batches that ran out of the part of the file its readers take. A leg that yields its place in the queue to a
measurement (exit 3) is one such line, and its next try waits, and is logged, on its own; one refused in
its slot plan's slot is one too, since that refuses the leg.

HOW IT GROWS. A later version may add a field, and never drops, renames or re-means one; what is not
a batch that ran gets no ``ended``. A reader (``batch_of``) needs ``started``, ``ended``, ``exit`` and
``command``, takes any other field it knows when it has its type and else as absent, ignores the rest,
and skips a line that is anything else. So a line of a later writer is read by an older reader.

LINES ARE MISSING, normally, and a reader says so rather than concluding from it. The closed list:

- a batch of a fleet-worker older than this log, or one still running;
- a batch whose slot process was killed outright, or whose box went down;
- a batch refused before its wait began (its first read of the registry, a usage error) or in its first
  second, one stopped while it waited, and one of a fleet-worker older than ludics#2105 refused at all;
- a batch whose command could not be started: it did not run. Nor did a leg whose
  slot ended before its runner started (its gate refused it, or the runner is no executable), as the
  leg's own ``main-started`` mark says; a leg's slot plan that took its slot has no line either;
- a command nested in a slot or a hold: it runs in its enclosing wrapper's place (slot.py,
  ``run_command``), and the enclosing slot's line is the batch's;
- an ``execution hold``: a measurement, which the registry records;
- a line that could not be appended. The destination may be absent (made here) or a regular file
  (appended to, in one write); a symlink, a FIFO, a device or any other kind is left alone, and a
  failed write is dropped, since a batch's verdict is never the log's to change.

A leg's line is its whole slot: its gate, the runner, its reports and its control run. Its command is
the runner's, which the leg names through ``LEG_ENV``. ``ended`` is the command's own end: a process
it left running holds the slot on (group.py).

The file is never trimmed: a line is about 400 bytes.

THE IDENTITY (ludics#2055): the fields that say which batch it is (``IDENTITY``) are also in the
holder and waiting records of a batch still running or queued (slotrecord.py, slot.py), as the line
will have them, so that a reader can match it to the lines of earlier ones (runtimes.py). A leg's
slot would otherwise show only its gate script. A leg's slot plan (leg.py's THE SLOT PLAN, which names
``NO_MARKS``) runs before the leg's own slot and is not its run: its identity is the slot's own words,
with no request, checkout or directory, so it is taken neither for the run nor for a batch of its kind.
"""

import contextlib
import json
import os
import shlex
import stat
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, cast

from ludics.fleetworker.registry import one_line

NAME = "batches.jsonl"
COMMAND_WIDTH = 1000  # characters of a command kept: a `sh -c` script can be any length
# What a leg says of the slot it starts (leg.py), four lines: its request id; n, the runner being the
# last n words of the slot's command; the file its runs are marked in; its worktree. A loop run says the
# same of its slot (tiprun.py), with no file: the command is its runner. An environment
# variable and not a flag, which the slot of a box whose checkout is older would refuse; that one
# ignores this.
LEG_ENV = "FLEET_SLOT_LEG"
LEG_STARTED = "main-started"  # the mark a leg's shell writes right before it execs its main runner
NO_MARKS = "/dev/null"  # the marks of a leg's slot in which no runner starts: its slot plan's
IDENTITY = ("request", "command", "checkout", "cwd", "kind")  # THE IDENTITY
SHOWN_COMMAND = 120  # characters of a command a listing keeps
SHOWN_WIDTH = 4000  # characters of a listing: every read of the registry carries its records' evidence


def cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def stamp(when: float) -> str:
    return datetime.fromtimestamp(when, timezone.utc).isoformat(timespec="seconds")


def append(path: str, line: Mapping[str, Any], directory: int | None = None) -> None:
    """One write on an O_APPEND descriptor, so two batches never interleave a line; a no-op for a
    destination that is no regular file. Raises OSError for what the filesystem refuses. A relative
    ``path`` is taken in ``directory``, an open one, where it is given."""
    data = (json.dumps(line, separators=(",", ":")) + "\n").encode("ascii")
    # O_NONBLOCK: a FIFO with no reader must not hold the slot's process here.
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    descriptor = os.open(path, flags, 0o644, dir_fd=directory)
    try:
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.write(descriptor, data)
    finally:
        os.close(descriptor)


class BatchLine:
    """One batch's line, from the slot's first look at the box to the command's end."""

    def __init__(self, directory: str, box: str, command: Sequence[str], kind: str, request: str, checkout: str) -> None:
        self.path = os.path.join(directory, NAME)
        self.asked = time.monotonic()
        self.waited: float | None = None  # seconds, once the wait is given up
        try:
            cwd: str | None = os.getcwd()
        except OSError:
            cwd = None
        words = list(command)
        self.plan = ""  # a slot plan's own words
        # Taken out of the environment: what the command starts is not this leg's slot.
        named = os.environ.pop(LEG_ENV, "").split("\n", 3)
        self.marks = ""  # a leg's: the file that says whether its runner started
        if len(named) == 4 and named[1].isascii() and named[1].isdecimal() and 0 < int(named[1]) <= len(words):
            request, self.marks, checkout = named[0], named[2], named[3]
            self.plan = shlex.join(words) if self.marks == NO_MARKS else ""
            cwd, words = checkout, words[-int(named[1]) :]
        self.fields: dict[str, Any] = {
            "box": box, "pid": os.getpid(), "request": request or None, "command": cut(shlex.join(words), COMMAND_WIDTH),
            "cwd": cwd, "checkout": checkout or None, "kind": kind}

    def identity(self) -> dict[str, Any]:
        """THE IDENTITY, for the batch's holder and waiting records."""
        if self.plan:
            return {**dict.fromkeys(IDENTITY), "command": cut(self.plan, COMMAND_WIDTH), "kind": self.fields["kind"]}
        return {key: self.fields[key] for key in IDENTITY}

    def took(self, index: int, when: float) -> None:
        """The slot is held, since ``when`` (its holder record's ``started``)."""
        self.fields |= {"slot": index, "waited": round(time.monotonic() - self.asked), "started": stamp(when)}

    def gave_up(self) -> None:
        """The wait is over with no slot: what the refusal still reads to word itself is no wait."""
        if self.waited is None:
            self.waited = time.monotonic() - self.asked

    def refused(self, code: int) -> None:
        """The slot ends with ``code``: A REFUSED BATCH's line, unless it took a slot or waited for nothing."""
        self.gave_up()
        if "slot" not in self.fields and self.waited is not None and self.waited >= 1:
            with contextlib.suppress(OSError):
                append(self.path, {**self.fields, "waited": round(self.waited), "refused": stamp(time.time()), "exit": code})

    def ran(self) -> bool:
        if not self.marks:
            return True
        with open(self.marks, encoding="utf-8", errors="replace") as marks:
            return LEG_STARTED in marks.read().splitlines()

    def ended(self, code: int, outcome: str) -> None:
        with contextlib.suppress(OSError):
            if self.ran():
                append(self.path, {**self.fields, "ended": stamp(time.time()), "exit": code, "outcome": outcome})


@dataclass(frozen=True)
class Identity:
    """THE IDENTITY as read: ``None`` for a field it lacks, or gives another type than the grammar's."""

    request: str | None
    command: str | None
    checkout: str | None
    cwd: str | None
    kind: str | None


@dataclass(frozen=True)
class Batch:
    """A line as read: ``None`` for a field it lacks, or gives another type than the grammar's."""

    started: datetime
    ended: datetime
    exit: int
    command: str
    outcome: str | None
    waited: int | None
    box: str | None
    slot: int | None
    pid: int | None
    kind: str | None
    request: str | None
    checkout: str | None
    cwd: str | None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _time(value: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return when if when is not None and when.tzinfo is not None else None


def identity_of(value: object) -> Identity | None:
    """A record's ``batch`` field, or None when it has none."""
    if not isinstance(value, dict):
        return None
    fields = cast(dict[str, Any], value)
    return Identity(*(_text(fields.get(key)) for key in IDENTITY))


def batch_of(line: Mapping[str, Any]) -> Batch | None:
    """One decoded line, or None when it is no batch that ran (THE GRAMMAR)."""
    started, ended, code = _time(line.get("started")), _time(line.get("ended")), _count(line.get("exit"))
    command = _text(line.get("command"))
    if started is None or ended is None or code is None or command is None:
        return None
    return Batch(started, ended, code, command, _text(line.get("outcome")), _count(line.get("waited")),
                 _text(line.get("box")), _count(line.get("slot")), _count(line.get("pid")), _text(line.get("kind")),
                 _text(line.get("request")), _text(line.get("checkout")), _text(line.get("cwd")))


@dataclass(frozen=True)
class Refused:
    """A REFUSED BATCH's line as read."""

    refused: datetime
    waited: int
    batch: Identity


def refused_of(line: Mapping[str, Any]) -> Refused | None:
    """One decoded line, or None when it is no refused batch's."""
    refused, waited, batch = _time(line.get("refused")), _count(line.get("waited")), identity_of(line)
    if refused is None or waited is None or batch is None or "ended" in line:
        return None
    return Refused(refused, waited, batch)


def is_workers(batch: Batch | Identity, request: str, checkout: str) -> bool:
    """Whether a batch is the worker's whose standing reservation is ``request`` at ``checkout``: it
    named either, or ran in that checkout. Paths are compared as text (execution.py's THE CHECKOUT)."""
    if batch.request == request:
        return True
    root = checkout.rstrip("/")
    return bool(root) and any(path is not None and (path.rstrip("/") + "/").startswith(root + "/")
                              for path in (batch.checkout, batch.cwd))


def described(batch: Batch) -> str:
    how = f" ({batch.outcome})" if batch.outcome not in (None, "exited") else ""
    waited = "" if batch.waited is None else f", waited {batch.waited}s"
    ran = max(round((batch.ended - batch.started).total_seconds()), 0)
    return one_line(f"{batch.started.isoformat(timespec='seconds')} exit {batch.exit}{how}, {ran}s{waited}:"
                    f" {cut(batch.command, SHOWN_COMMAND)}")


def listed(batches: Sequence[Batch]) -> str:
    """The batches on one line, the first to end first; past ``SHOWN_WIDTH`` those are counted instead."""
    batches = sorted(batches, key=lambda batch: batch.ended)
    shown: list[str] = []
    left = SHOWN_WIDTH
    for batch in reversed(batches):
        text = described(batch)
        left -= len(text)
        if left < 0:
            break
        shown.insert(0, text)
    failed = sum(batch.exit != 0 for batch in batches)
    earlier = f"the {len(batches) - len(shown)} earliest not listed; " if len(shown) < len(batches) else ""
    return f"{len(batches)} ended, {failed} of them not exit 0: {earlier}" + "; ".join(shown)

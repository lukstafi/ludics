"""THE HOLDER RECORD (ludics-lite#668): the one-line JSON record whoever takes a slot writes into
the slot's own lock file (``record_holder``), and its reader (``read_holder``), which slot.py's
drain names a holder from and holders.py's listing confirms (THE CONFIRMATION there). slot.py's
THE HOLDER RECORD comment says why the record exists and what the drain says of it; this module is
the record's shape and nothing else, so holders.py imports it without importing slot.py (which
imports holders.py)."""

import json
import math
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

# The boundary of the reader (``read_holder``), as a fail-closed allowlist: it reads at most
# HOLDER_READ bytes of a slot file, as one JSON object, and takes from it exactly five fields --
# ``pid`` (an integer from 1 to PID_MAX, the range of every pid_t this package runs on),
# ``command`` (a non-empty list of strings), ``started`` (a finite number, the epoch second the
# slot was taken), ``deadline`` (null, or the positive whole ``--deadline`` seconds) and
# ``expires`` (absent or null until the command starts, then a finite ``time.monotonic()`` reading
# at which that deadline ends it), and a sixth, ``own_checkout`` (ludics#1745: absent or null, or the
# checkout the batch's ``--own-checkout`` named, resolved on the box when the slot was taken (its
# realpath: the spelling a launch records as the worker's worktree, ``pwd -P``) -- a non-empty
# string starting with ``/``; a record written before #1745 has none), and THE SHORT LANE's two
# (slot.py, ludics#1749): ``short`` (whether the batch declared ``--short``) and ``lane`` (whether the
# slot it took is the box's short-batch lane), each absent or a JSON boolean; a record without them
# (one written before #1749) is read as neither; and ``batch`` (batchlog.py's THE IDENTITY, ludics#2055),
# an object, else read as absent, as in a record written before it and in one it would make too long. Any other key is not read. A file that is
# empty, longer, not that shape, or not readable is no record ("left no record"), never a partial one.

HOLDER_READ = 65536
PID_MAX = 2**31 - 1  # the range of every pid_t this package runs on


@dataclass(frozen=True)
class Holder:
    pid: int
    command: tuple[str, ...]
    started: float
    deadline: int | None
    expires: float | None = None
    own_checkout: str | None = None  # --own-checkout's checkout (ludics#1745), None for none
    short: bool = False  # THE SHORT LANE (ludics#1749): the batch declared --short
    lane: bool = False  # ...and the slot it took is the box's short-batch lane
    batch: Mapping[str, Any] | None = None  # which batch it is, as its line of the batch log will say


def record_text(record: Mapping[str, Any], separators: tuple[str, str] | None = None) -> bytes:
    """A holder or waiting record's line, without its ``batch`` where that alone would take it past
    ``HOLDER_READ``: a reader then finds what it found before the field, not no record."""
    data = (json.dumps(record, separators=separators) + "\n").encode("ascii")
    if len(data) <= HOLDER_READ or "batch" not in record:
        return data
    return record_text({key: value for key, value in record.items() if key != "batch"}, separators)


def record_holder(descriptor: int, command: Sequence[str], deadline: int | None,
                  expires: float | None = None, started: float | None = None,
                  own_checkout: str | None = None, short: bool = False, lane: bool = False,
                  batch: Mapping[str, Any] | None = None) -> float:
    """Write this process's holder record into the slot file it has locked; the ``started`` it
    wrote, which a rewrite at the command's start passes back (with the same ``own_checkout``,
    ``short``, ``lane`` and ``batch``).
    Fail-open: a record that cannot be written leaves the drain saying the holder left none."""
    when = time.time() if started is None else started
    record: dict[str, Any] = {"pid": os.getpid(), "command": list(command), "started": when, "deadline": deadline,
                              "expires": expires, "own_checkout": own_checkout or None, "short": short, "lane": lane}
    if batch is not None:
        record["batch"] = dict(batch)
    data = record_text(record)
    try:
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, data, 0)
    except OSError:
        pass
    return when


def _whole(value: object, top: int | None = None) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool) and value > 0
            and (top is None or value <= top))


def _finite(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # a JSON integer past a float's range
        return False


def read_object(path: str) -> dict[str, Any] | None:
    """The one JSON object ``path`` holds, read as the boundary above says, or None."""
    try:
        with open(path, "rb") as stream:
            data = stream.read(HOLDER_READ + 1)
    except OSError:
        return None
    if len(data) > HOLDER_READ:
        return None
    try:
        decoded: Any = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):  # RecursionError: nesting deeper than the parser's stack
        return None
    return cast(dict[str, Any], decoded) if isinstance(decoded, dict) else None


def words_of(value: object) -> tuple[str, ...] | None:
    """A non-empty JSON list of strings, or None for anything else."""
    if not isinstance(value, list) or not value:
        return None
    words = cast(list[Any], value)
    return tuple(str(word) for word in words) if all(isinstance(word, str) for word in words) else None


def read_holder(path: str) -> Holder | None:
    """The holder record in ``path`` (the boundary above), or None."""
    record = read_object(path)
    if record is None:
        return None
    pid: Any = record.get("pid")
    command = words_of(record.get("command"))
    started: Any = record.get("started")
    deadline: Any = record.get("deadline")
    expires: Any = record.get("expires")
    own: Any = record.get("own_checkout")
    short: Any = record.get("short", False)
    lane: Any = record.get("lane", False)
    batch: Any = record.get("batch")
    if not _whole(pid, PID_MAX) or command is None:
        return None
    if not _finite(started) or (deadline is not None and not _whole(deadline)):
        return None
    if expires is not None and not _finite(expires):
        return None
    if own is not None and not (isinstance(own, str) and own.startswith("/")):
        return None
    if not isinstance(short, bool) or not isinstance(lane, bool):
        return None
    return Holder(int(pid), command, float(started),
                  None if deadline is None else int(deadline), None if expires is None else float(expires),
                  own, short, lane, cast(dict[str, Any], batch) if isinstance(batch, dict) else None)

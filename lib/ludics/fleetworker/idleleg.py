"""THE IDLE LEG (ludics#1544): the line ``execution slot`` says when it starts to wait on a full box,
naming the batch's worker's own standing leg on another box when no run of the worker's holds it.

In wave-20261205-ludics a one-minute batch waited over 12 minutes for one of mac-studio's six slots,
while its worker's standing reservation on macbook-pro sat idle; run there as a leg, it took about
two. The slot is what knows the home box is full, so it names the idle leg in the wait's own
announcement, where the worker reads it. It changes nothing else: the batch waits as before.

WHAT IT READS, a fail-closed allowlist; anything outside it names no leg:

- The registry read the slot made anyway (no second read). The batch's OWN records are the
  outstanding ones (state not ``concluded``) that are standing (``request.standing`` exactly
  ``true``), of kind correctness, with this box as both execution host and agent host, whose
  top-level ``checkout`` is an absolute path that, resolved, is the batch's working directory or
  an ancestor of it. They must agree on one wave and one worker. A LEG is an outstanding record of
  that wave and worker, standing, of kind correctness, with this box as agent host and another box
  as execution host, in a dispatched state (``launching``, ``running``, ``uncertain``). A
  ``suspended`` leg is held by a measurement window, and a leg on a box where this read shows a
  measurement outstanding is held by it: neither is named.
- Whether a leg is busy, read from the run directories beside the batch's own: the parent of
  ``BG_RUN_DIR`` (bg-run.sh's, set for the slot's ``--bg`` form, under the one parent the brief
  gives every run), absolute. A RUN OF THE LEG is a directory there, not the batch's own, whose
  ``request`` file (bg-run.sh's, written by ``execution leg``) is a regular file holding exactly
  the leg's id and a newline. Its ``rc`` file (bg-run.sh's layout: published whole, by rename), a
  regular file of one decimal line, says it is over; with none, or a malformed one, it is asked
  ``bg-run.sh wait <dir> --within 0`` (``bgrun.parse``). RUNNING, STARTING, an answer that is no
  verdict, and no answer within the budget make the leg busy. A run that ended ``rc=4`` (the
  leg's UNREACHABLE: the connection dropped and the runner may have started), DIED or STOPPED
  may have left its runner going on the box (leg.py: only a stop that reaches the far side ends
  it), so it keeps the leg busy until a later run of the leg -- its ``pid`` file newer -- ended
  ``rc=0``, which a far worktree still held could not have done. Any other ``rc`` ends a run. A
  batch with no ``BG_RUN_DIR``, or a parent that cannot be listed, names no leg: it cannot tell.
- Its BUDGET: the slot gives it the wait's time left, at most ``BUDGET`` seconds; the reads run
  inside it, and a run not judged by then is busy. So the batch's own slot wait is never stretched
  past its ``--wait`` by more than one bounded probe's grace.

WHAT IT DOES NOT READ: the leg box's own slots (that would be a far read at every wait; the leg
waits there under its own ``--wait``, and the line says so), a leg run under another parent or
outside bg-run.sh (read as idle: the line is advice, and the leg's own slot is what refuses), a
run's log, and any non-standing record.
"""

import os
import re
import shlex
import stat
import subprocess
import time
from collections.abc import Mapping, Sequence
from typing import Any

from ludics import bgrun
from ludics.fleetworker.execution import field

DISPATCHED = ("launching", "running", "uncertain")  # leg.py's: a record a leg can run under
UNREACHABLE = 4  # `execution leg`'s exit when its box stopped answering mid-run
BUDGET = 5.0  # seconds, at most, of the wait spent on the lookup
SMALL_READ = 4096
RC = re.compile(r"[0-9]+\n?")


def standing(record: dict[str, Any], box: str) -> bool:
    """An outstanding standing correctness record whose agent host is ``box``."""
    return (record.get("state") != "concluded" and field(record, "request", "standing") is True
            and field(record, "request", "kind") == "correctness"
            and field(record, "request", "agent_host") == box)


def within(checkout: Any, cwd: str) -> bool:
    """``cwd`` (physical) is the record's checkout, resolved, or under it."""
    if not isinstance(checkout, str) or not os.path.isabs(checkout):
        return False
    try:
        root = os.path.realpath(checkout)
    except (OSError, ValueError):  # a NUL in the registry's text
        return False
    return cwd == root or cwd.startswith(root.rstrip(os.sep) + os.sep)


def legs(box: str, records: Sequence[dict[str, Any]], cwd: str) -> list[dict[str, Any]]:
    """The batch's worker's standing legs on other boxes, by the header's allowlist; no measurement
    or window holds them in this read."""
    own = [r for r in records if standing(r, box) and field(r, "request", "execution_host") == box
           and within(r.get("checkout"), cwd)]
    owners = {(field(r, "request", "wave"), field(r, "request", "worker")) for r in own}
    if len(owners) != 1:
        return []
    wave, worker = owners.pop()
    if not isinstance(wave, str) or not isinstance(worker, str):
        return []
    measured = {field(r, "request", "execution_host") for r in records
                if r.get("state") != "concluded" and field(r, "request", "kind") == "measurement"}
    return [r for r in records
            if standing(r, box) and field(r, "request", "wave") == wave and field(r, "request", "worker") == worker
            and isinstance(host := field(r, "request", "execution_host"), str) and host and host != box
            and host not in measured and r.get("state") in DISPATCHED and isinstance(r.get("request_id"), str)]


def small_file(path: str) -> bytes | None:
    """A regular file's first bytes (not a link's), or None."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as f:
            return f.read(SMALL_READ)
    except OSError:
        return None


def names(run_dir: str, request: str) -> bool:
    """The directory's ``request`` file is a regular file holding exactly ``request`` and a newline."""
    return small_file(os.path.join(run_dir, "request")) == (request + "\n").encode()


def published_rc(run_dir: str) -> int | None:
    """The run's ``rc``, when it is one decimal line; else None."""
    data = small_file(os.path.join(run_dir, "rc"))
    text = data.decode("ascii", "replace") if data is not None else ""
    return int(text) if RC.fullmatch(text) else None


def started(run_dir: str) -> float:
    """When the run started: its ``pid`` file's time, else the directory's."""
    for path in (os.path.join(run_dir, "pid"), run_dir):
        try:
            return os.stat(path).st_mtime
        except OSError:
            continue
    return 0.0


def asked(bg_run: str, run_dir: str, timeout: float) -> bgrun.Verdict | None:
    """``bg-run.sh wait <dir> --within 0``'s verdict, or None for any other answer, or none in time."""
    try:
        done = subprocess.run([bg_run, "wait", run_dir, "--within", "0"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    said = done.stdout.splitlines()
    return bgrun.parse(said[0], done.returncode) if len(said) == 1 else None


def busy(parent: str, own: str, request: str, bg_run: str, until: float) -> bool | None:
    """Whether a run of the leg ``request`` under ``parent`` may hold it (the header's rule), judged
    by ``until`` (``time.monotonic()``); None when the parent cannot be listed."""
    try:
        runs = sorted(e.path for e in os.scandir(parent)
                      if e.is_dir(follow_symlinks=False) and e.path != own and names(e.path, request))
    except OSError:
        return None
    clean: list[float] = []      # the starts of runs that ended rc=0
    unsettled: list[float] = []  # the starts of runs whose runner may still be going
    for path in runs:
        status = published_rc(path)
        if status is None:
            left = until - time.monotonic()
            verdict = asked(bg_run, path, left) if left > 0 else None
            if verdict is None or verdict.word in (bgrun.Word.RUNNING, bgrun.Word.STARTING):
                return True
            if verdict.word is not bgrun.Word.RC:
                unsettled.append(started(path))  # DIED or STOPPED
                continue
            status = verdict.status
        if status == 0:
            clean.append(started(path))
        elif status == UNREACHABLE:
            unsettled.append(started(path))
    return any(not any(later > when for later in clean) for when in unsettled)


def lines(box: str, records: Sequence[dict[str, Any]], env: Mapping[str, str], bg_run: str,
          budget: float = BUDGET, cwd: str | None = None) -> list[str]:
    """THE IDLE LEG's lines for a batch starting to wait on ``box``: one per idle leg, or none, judged
    within ``budget`` seconds (at most ``BUDGET``)."""
    until = time.monotonic() + max(0.0, min(budget, BUDGET))
    run_dir = env.get("BG_RUN_DIR", "")
    if not run_dir or not os.path.isabs(run_dir):
        return []
    try:
        here = os.path.realpath(os.getcwd() if cwd is None else cwd)
    except OSError:
        return []
    own = os.path.normpath(run_dir)
    parent = os.path.dirname(own)
    out: list[str] = []
    for leg in legs(box, records, here):
        request, host = str(leg["request_id"]), str(field(leg, "request", "execution_host"))
        if busy(parent, own, request, bg_run, until) is not False:
            continue
        out.append(f"EXECUTION SLOT {box}: your standing leg {request} on {host} is idle (no run of it under"
                   f" {shlex.quote(parent)} may still hold it): a batch whose source is already pushed can run"
                   f" there instead, as an `execution leg` at that SHA; {host}'s own slots are not read from here,"
                   " and the leg waits for one there under its own --wait")
    return out

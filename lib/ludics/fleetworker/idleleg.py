"""THE IDLE LEG (ludics#1544): ``execution slot --idle-leg <runs parent>``, a query that names the
caller's worker's standing leg on another box when no run of the worker's appears to hold it.

In wave-20261205-ludics a one-minute batch waited over 12 minutes for one of mac-studio's six slots,
while its worker's standing reservation on macbook-pro sat idle; run there as a leg, it took about
two. A batch waiting for a slot says, in one fixed sentence of the wait's line (slot.py's
``IDLE_LEG_POINTER``), that this query exists; the worker runs it from its worktree. The query runs
apart from any slot wait, so no lookup moves a try or changes which batch gets a slot (the
wave-20261206-ludics decision on ludics#1544). It takes nothing.

THE ANSWER IS ADVICE, and that is its boundary: "appears idle from its recorded runs", never a
claim that the far worktree is free. The worker decides whether to move a batch (the
brief's *Running tests* says which batches may move at all), and a wrong "idle" costs one leg that
waits for a slot on the leg box, or for the far worktree's lock (leg.py's THE WORKTREE WAIT: one leg
at a time holds a worktree, a second waits for it as for a slot). So it is fail-closed where it reads, and
does not chase every way a leg could hold its box unseen; those are listed below.

WHAT IT READS, a fail-closed allowlist; anything outside it names no leg:

- One registry read. The caller's OWN records are the
  outstanding ones (state not ``concluded``) that are standing (``request.standing`` exactly
  ``true``), of kind correctness, with this box as both execution host and agent host, whose
  top-level ``checkout`` is an absolute path that, resolved, is the caller's working directory or
  an ancestor of it. They must agree on one wave and one worker. A LEG is an outstanding record of
  that wave and worker, standing, of kind correctness, with this box as agent host, another box as
  execution host, and an absolute top-level ``checkout`` (the far worktree leg.py binds its runs to),
  in a dispatched state (``execution.DISPATCHED``, run_leg's). A ``suspended`` leg is held by a
  measurement window, and a leg on a box where this read shows a measurement outstanding is held by
  it: neither is named. The leg's IDS are its own and those of every other outstanding standing
  record on the same execution host with the same checkout (trailing separators dropped, as the
  worktree lock reads it), whose runs take the same worktree lock.
- Whether a leg is busy, read from the run directories under the RUNS PARENT the query is given
  (absolute: the one parent the brief gives every run of the worker's). A RUN OF THE LEG is a
  directory there whose
  ``request`` file (bg-run.sh's, written by ``execution leg``) is a regular file holding exactly one
  of the leg's ids and a newline. Its ``rc`` file (bg-run.sh's layout: published whole, by rename),
  a regular file of one decimal line, says it is over; with none, or a malformed one, it is asked
  ``bg-run.sh wait <dir> --within 0`` (``bgrun.parse``). RUNNING, STARTING, an answer that is no
  verdict, and no answer within the budget make the leg busy. A run that ended ``rc=4`` (the
  leg's UNREACHABLE: the connection dropped and the runner may have started), by a signal (an
  ``rc`` of 128 or more: a leg killed or stopped before its far stop answered), DIED or STOPPED may
  have left its runner going on the box (leg.py: only a stop that reaches the far side ends it), so
  it keeps the leg busy until a run of the leg STARTED LATER -- its ``pid`` file newer -- ended
  ``rc=0`` (a heuristic on local file times, not a proof the far run ended). Any other ``rc``
  ends a run. A parent that cannot be listed names no leg: it cannot tell.
- Its BUDGET: at most ``BUDGET`` seconds for the grouping, the scan and the probes, the clock read
  between them and right before each probe; a run not judged by then makes its leg busy.

WHAT IT DOES NOT SEE, by the boundary above: the leg box's own slots (that is a far read; the
leg waits there under its own ``--wait``, and the answer says so); a leg run that has published its
pid but not yet its ``request`` (the moment before ``execution leg`` reads the registry), or that
never writes one (a leg wrapped in a shell, whose pid is not bg-run.sh's ``cpid``, or one whose
write failed), or that runs under another parent or outside bg-run.sh -- each reads as no run;
two legs of one worktree racing (a run started before a later clean one that took the lock only
after it ended), which the one-leg-at-a-time brief does not make, or a wall-clock step between two
runs; checkout spellings only the far side's ``canon`` unites (``/far/./wt``, a symlinked ancestor);
a run's log; and any non-standing record.
"""

import os
import re
import shlex
import stat
import subprocess
import time
from collections.abc import Sequence
from typing import Any

from ludics import bgrun
from ludics.fleetworker.execution import DISPATCHED, field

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


def legs(box: str, records: Sequence[dict[str, Any]], cwd: str) -> list[tuple[dict[str, Any], frozenset[str]]]:
    """The batch's worker's standing legs on other boxes, by the header's allowlist (no measurement or
    window holds them in this read), each with its ids: its own and those sharing its worktree."""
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

    def place(r: dict[str, Any]) -> tuple[str | None, str | None]:
        # The far worktree's lock and run_leg both read a checkout without its trailing separators.
        host, far = field(r, "request", "execution_host"), r.get("checkout")
        return (host if isinstance(host, str) else None,
                (far.rstrip("/") or "/") if isinstance(far, str) else None)

    found = [r for r in records
             if standing(r, box) and field(r, "request", "wave") == wave and field(r, "request", "worker") == worker
             and isinstance(host := field(r, "request", "execution_host"), str) and host and host != box
             and isinstance(far := r.get("checkout"), str) and os.path.isabs(far)
             and host not in measured and r.get("state") in DISPATCHED and isinstance(r.get("request_id"), str)]
    sharing: dict[tuple[str | None, str | None], set[str]] = {}
    for r in records:
        if r.get("state") != "concluded" and field(r, "request", "standing") is True and isinstance(r.get("request_id"), str):
            sharing.setdefault(place(r), set()).add(str(r["request_id"]))
    return [(r, frozenset(sharing.get(place(r), set())) | {str(r["request_id"])}) for r in found]


def small_file(path: str) -> bytes | None:
    """A regular file's first bytes (not a link's), or None."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as f:
            return f.read(SMALL_READ)
    except OSError:
        return None


def names(run_dir: str, ids: frozenset[str]) -> bool:
    """The directory's ``request`` file is a regular file holding exactly one of ``ids`` and a newline."""
    data = small_file(os.path.join(run_dir, "request"))
    return data is not None and any(data == (i + "\n").encode() for i in ids)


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


def busy(parent: str, ids: frozenset[str], bg_run: str, until: float) -> bool | None:
    """Whether a run of the leg (``ids``) under ``parent`` may hold it (the header's rule), judged by
    ``until`` (``time.monotonic()``); None when the parent cannot be listed."""
    runs: list[str] = []
    try:
        with os.scandir(parent) as entries:
            for entry in entries:
                if time.monotonic() >= until:
                    return True  # the scan itself spent the budget
                if entry.is_dir(follow_symlinks=False) and names(entry.path, ids):
                    runs.append(entry.path)
    except OSError:
        return None
    runs.sort()
    clean: list[float] = []      # the starts of runs that ended rc=0
    unsettled: list[float] = []  # the starts of runs whose runner may still be going
    for path in runs:
        left = until - time.monotonic()
        if left <= 0:
            return True  # not judged within the budget
        status = published_rc(path)
        if status is None:
            left = until - time.monotonic()  # the rc read spent some of it
            if left <= 0:
                return True
            verdict = asked(bg_run, path, left)
            if verdict is None or verdict.word in (bgrun.Word.RUNNING, bgrun.Word.STARTING):
                return True
            if verdict.word is not bgrun.Word.RC:
                unsettled.append(started(path))  # DIED or STOPPED
                continue
            status = verdict.status
        if status == 0:
            clean.append(started(path))
        elif status == UNREACHABLE or (status is not None and status >= 128):
            unsettled.append(started(path))
    if until - time.monotonic() <= 0:
        return True
    return any(not any(later > when for later in clean) for when in unsettled)


def lines(box: str, records: Sequence[dict[str, Any]], parent: str, bg_run: str,
          budget: float = BUDGET, cwd: str | None = None) -> list[str]:
    """THE IDLE LEG's answer for a caller on ``box`` whose runs are under ``parent``: one line per leg
    that appears idle, or none, judged within ``budget`` seconds (at most ``BUDGET``)."""
    if budget <= 0 or not os.path.isabs(parent):
        return []
    until = time.monotonic() + min(budget, BUDGET)
    try:
        here = os.path.realpath(os.getcwd() if cwd is None else cwd)
    except OSError:
        return []
    parent = os.path.normpath(parent)
    found = legs(box, records, here)
    if time.monotonic() >= until:
        return []  # the grouping spent the budget
    out: list[str] = []
    for leg, ids in found:
        if time.monotonic() >= until:
            break  # no leg is named unjudged
        request, host = str(leg["request_id"]), str(field(leg, "request", "execution_host"))
        if busy(parent, ids, bg_run, until) is not False:
            continue
        out.append(f"EXECUTION SLOT {box}: your standing leg {request} on {host} appears idle from its recorded"
                   f" runs (no run of yours under {shlex.quote(parent)} appears to hold it; advice, not a check of"
                   f" {host}): a batch whose source is already pushed may run there as an `execution leg` at that"
                   f" SHA, where it waits for {host}'s own slot under its own --wait")
    return out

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
  gives every run), absolute. A directory there whose ``request`` file (bg-run.sh's, written by
  ``execution leg``) is a regular file holding exactly the leg's id and a newline is asked
  ``bg-run.sh wait <dir> --within 0``. Only a finished, died or stopped verdict (``bgrun.parse``)
  leaves the leg idle; RUNNING, STARTING and any answer that is no verdict make it busy. A batch with
  no ``BG_RUN_DIR``, or a parent that cannot be listed, names no leg: it cannot tell.

WHAT IT DOES NOT READ: the leg box's own slots (that would be a far read at every wait; the leg
waits there under its own ``--wait``, and the line says so), a leg run under another parent or
outside bg-run.sh (read as idle: the line is advice, and the leg's own slot is what refuses), and
any non-standing record.
"""

import os
import shlex
import stat
import subprocess
from collections.abc import Mapping, Sequence
from typing import Any

from ludics import bgrun
from ludics.fleetworker.execution import field

DISPATCHED = ("launching", "running", "uncertain")  # leg.py's: a record a leg can run under
ENDED = (bgrun.Word.RC, bgrun.Word.DIED, bgrun.Word.STOPPED)
REQUEST_READ = 4096
WAIT_TIMEOUT = 15  # seconds for one `bg-run.sh wait --within 0`, which answers at once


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


def names(run_dir: str, request: str) -> bool:
    """The directory's ``request`` file is a regular file holding exactly ``request`` and a newline."""
    path = os.path.join(run_dir, "request")
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        with open(path, "rb") as f:
            data = f.read(REQUEST_READ)
    except OSError:
        return False
    return data == (request + "\n").encode()


def ended(bg_run: str, run_dir: str) -> bool:
    """bg-run.sh says the run is over: a finished, died or stopped verdict, and nothing else."""
    try:
        done = subprocess.run([bg_run, "wait", run_dir, "--within", "0"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=WAIT_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    lines = done.stdout.splitlines()
    verdict = bgrun.parse(lines[0], done.returncode) if len(lines) == 1 else None
    return verdict is not None and verdict.word in ENDED


def busy(parent: str, own: str, request: str, bg_run: str) -> bool | None:
    """Whether a run under ``parent`` other than ``own`` holds the leg ``request``; None when the
    parent cannot be listed."""
    try:
        entries = sorted(e.path for e in os.scandir(parent) if e.is_dir(follow_symlinks=False))
    except OSError:
        return None
    return any(path != own and names(path, request) and not ended(bg_run, path) for path in entries)


def lines(box: str, records: Sequence[dict[str, Any]], env: Mapping[str, str], bg_run: str,
          cwd: str | None = None) -> list[str]:
    """THE IDLE LEG's lines for a batch starting to wait on ``box``: one per idle leg, or none."""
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
        if busy(parent, own, request, bg_run) is not False:
            continue
        out.append(f"EXECUTION SLOT {box}: your standing leg {request} on {host} runs nothing now (no live run"
                   f" under {shlex.quote(parent)} names it): a batch that need not run on {box} can run there"
                   f" instead, as an `execution leg` at a pushed SHA; {host}'s own slots are not read from here,"
                   " and the leg waits for one there under its own --wait")
    return out

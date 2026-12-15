"""Whether a scratch directory can be written, and what to say when its volume or the user's quota
there is full (ludics#1751; mergebuild.py's THE SCRATCH).

On 2026-12-10 one 25 GB tree used up the per-user quota of minix-amd-linux's /tmp, a tmpfs. Every
merge build there then failed as "unable to write file CHANGES.md", git's whole message, while
``df`` showed free space. So a full scratch is found by writing to it (``probe``), never by reading
free space, and the refusal (``refusal``) names the quota and what uses it.

BOUNDARY. EDQUOT and ENOSPC are read as full; any other error is reported by its own text, with no
listing. The listing is the top-level directories and files of the scratch's parent that this user
owns, by the blocks they hold on that volume (a hard link counted at each name), read for at most
``SIZING_SECONDS``; past that the sizes are given as lower bounds. It reads nothing but names and
sizes, and removes nothing: whose a directory is, and whether it is still in use, is the reader's
to settle. The quota's own limit is not read (no portable call answers it on a tmpfs).
"""

import contextlib
import errno
import os
import shlex
import stat
import time
from collections import deque
from dataclasses import dataclass, field

PROBE_BYTES = 8 * 1024 * 1024  # more than git needs for a file it just failed to write
SIZING_SECONDS = 10.0
LISTED = 5
FULL = {
    errno.EDQUOT: "this user's disk quota there is used up, whatever free space `df` shows",
    errno.ENOSPC: "the volume, or a quota on it, is full",
}


def probe(scratch: str) -> OSError | None:
    """Write and remove ``PROBE_BYTES`` in ``scratch``: the error that stopped it, or None."""
    path = os.path.join(scratch, "space-probe")
    try:
        with open(path, "wb") as handle:
            handle.write(bytes(PROBE_BYTES))
    except OSError as exc:
        return exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)
    return None


@dataclass
class _Entry:
    path: str
    device: int
    size: int
    unread: list[str] = field(default_factory=list[str])


def _read_one(entry: _Entry) -> None:
    """Add one directory of ``entry`` to its size, and queue the directories in it."""
    with contextlib.suppress(OSError), os.scandir(entry.unread.pop()) as children:
        for child in children:
            with contextlib.suppress(OSError):
                info = child.stat(follow_symlinks=False)
                if info.st_dev != entry.device:
                    continue
                entry.size += info.st_blocks * 512
                if stat.S_ISDIR(info.st_mode):
                    entry.unread.append(child.path)


def largest(where: str, leave_out: str = "", seconds: float = SIZING_SECONDS) -> tuple[list[tuple[str, int]], bool]:
    """This user's largest entries directly in ``where`` (BOUNDARY), largest first, and whether
    every one was read whole. ``leave_out``: an entry not to list, the caller's own scratch."""
    entries: list[_Entry] = []
    with contextlib.suppress(OSError), os.scandir(where) as children:
        for child in children:
            with contextlib.suppress(OSError):
                info = child.stat(follow_symlinks=False)
                if info.st_uid != os.geteuid() or child.path == leave_out:
                    continue
                if stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode):
                    whole = [child.path] if stat.S_ISDIR(info.st_mode) else []
                    entries.append(_Entry(child.path, info.st_dev, info.st_blocks * 512, whole))
    # One directory of each entry in turn, so the small ones finish and the time goes to the large.
    deadline = time.monotonic() + seconds
    turns = deque(entry for entry in entries if entry.unread)
    while turns and time.monotonic() < deadline:
        entry = turns.popleft()
        _read_one(entry)
        if entry.unread:
            turns.append(entry)
    entries.sort(key=lambda entry: (-entry.size, entry.path))
    return [(entry.path, entry.size) for entry in entries[:LISTED] if entry.size], not turns


def _human(size: int) -> str:
    for unit, scale in (("GiB", 1 << 30), ("MiB", 1 << 20)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{(size + 1023) // 1024} KiB"


def is_full(exc: OSError) -> bool:
    return exc.errno in FULL


def refusal(exc: OSError, where: str, leave_out: str = "") -> str:
    """Why a write under ``where`` failed with ``exc`` and, when that is a full quota or volume,
    what of this user's holds the space and what to do about it. No closing period."""
    name = errno.errorcode.get(exc.errno or 0, "")
    text = f"{name or type(exc).__name__}: {exc.strerror or exc}"
    if not is_full(exc):
        return f"{shlex.quote(where)} cannot be written ({text})"
    sizes, whole = largest(where, leave_out)
    held = ", ".join(f"{_human(size)} {shlex.quote(path)}" for path, size in sizes) or "none"
    bound = "" if whole else f" (at least: they were read for {SIZING_SECONDS:.0f}s only)"
    return (
        f"{shlex.quote(where)} is full ({text}): {FULL[exc.errno or 0]}. This user's largest directories and files"
        f" there{bound}: {held}. Free that space (a directory may be another run's, still in use: check first),"
        " or retry with TMPDIR naming an existing directory on a disk-backed volume"
    )

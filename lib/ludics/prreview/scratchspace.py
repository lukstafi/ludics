"""Whether a scratch directory can be written, and what to say when its volume or the user's quota
there is full (ludics#1751; mergebuild.py's THE SCRATCH).

On 2026-12-10 one 25 GB tree used up the per-user quota of minix-amd-linux's /tmp, a tmpfs. Every
merge build there then failed as "unable to write file CHANGES.md", git's whole message, while
``df`` showed free space. So a full scratch is found by writing to it (``probe``), never by reading
free space, and the refusal (``refusal``) names the quota and what uses it.

BOUNDARY. EDQUOT and ENOSPC are read as full; any other error is reported by its own text, with no
listing. The listing is the top-level directories and files of the scratch's parent that this user
owns on that volume, by the blocks they hold there (a hard link counted at each name), read for about
``SIZING_SECONDS`` at most. It is a best-effort diagnostic: one mark, "incomplete", with its reason,
covers both a listing the time cut short and a directory that could not be read (one mode 000, say),
and the sizes are then lower bounds, the order included; which were missed is not said. It reads nothing but names and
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
from collections.abc import Generator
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
            handle.flush()
            os.fsync(handle.fileno())  # some filesystems charge a write only when it reaches the disk
    except OSError as exc:
        return exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)
    return None


@dataclass
class _Entry:
    path: str
    size: int
    unread: list[str] = field(default_factory=list[str])


def _children(path: str, device: int, deadline: float, missed: list[str]) -> Generator[tuple[str, os.stat_result]]:
    """What is directly in ``path`` on ``device``. One that cannot be read goes to ``missed`` (one
    that is gone by now does not); TimeoutError past ``deadline``, read before the directory too."""
    if time.monotonic() >= deadline:
        raise TimeoutError
    try:
        with os.scandir(path) as children:
            for child in children:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                with contextlib.suppress(FileNotFoundError):
                    info = child.stat(follow_symlinks=False)
                    if info.st_dev == device:
                        yield child.path, info
    except FileNotFoundError:
        return
    except TimeoutError:
        raise
    except OSError:
        missed.append(path)


def largest(where: str, leave_out: str = "", seconds: float = SIZING_SECONDS) -> tuple[list[tuple[str, int]], str]:
    """This user's largest entries directly in ``where`` (BOUNDARY), largest first, and why the
    listing is incomplete, or "". ``leave_out``: an entry not to list, the caller's own scratch."""
    deadline = time.monotonic() + seconds
    entries: list[_Entry] = []
    missed: list[str] = []
    late = ""
    try:
        device = os.stat(where).st_dev
        for path, info in _children(where, device, deadline, missed):
            below = stat.S_ISDIR(info.st_mode)
            if info.st_uid == os.geteuid() and path != leave_out and (below or stat.S_ISREG(info.st_mode)):
                entries.append(_Entry(path, info.st_blocks * 512, [path] if below else []))
        # One directory of each entry in turn, so the small ones finish and the time goes to the large.
        turns = deque(entry for entry in entries if entry.unread)
        while turns:
            entry = turns.popleft()
            for path, info in _children(entry.unread.pop(), device, deadline, missed):
                entry.size += info.st_blocks * 512
                if stat.S_ISDIR(info.st_mode):
                    entry.unread.append(path)
            if entry.unread:
                turns.append(entry)
    except TimeoutError:
        late = f"read for {seconds:.0f}s only"
    except OSError:
        missed.append(where)
    entries.sort(key=lambda entry: (-entry.size, entry.path))
    why = late or ("part of it could not be read" if missed else "")
    return [(entry.path, entry.size) for entry in entries[:LISTED] if entry.size], why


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
    sizes, why = largest(where, leave_out)
    held = ", ".join(f"{_human(size)} {shlex.quote(path)}" for path, size in sizes) or "none"
    bound = f" (incomplete: {why})" if why else ""
    return (
        f"{shlex.quote(where)} is full ({text}): {FULL[exc.errno or 0]}. This user's largest directories and files"
        f" there{bound}: {held}. Free that space (a directory may be another run's, still in use: check first),"
        " or retry with TMPDIR naming an existing directory on a disk-backed volume"
    )

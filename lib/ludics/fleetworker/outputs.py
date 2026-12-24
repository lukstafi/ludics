"""THE OUTPUT RULE (ludics#1686): one closed rule for a file the caller names and a verb writes.

A verb that replaces or truncates such a file resolves it here, before it asks anything of a box,
the anchor or GitHub, and hands the resolved destination to the writer, so the check and the write
name one place. A path outside the rule is a usage error (exit 2) and nothing is written.

RECOGNISED FORMS (closed), a fail-closed allowlist:
  - No ``..`` component in the path as supplied: a writer that collapses it lexically and a
    filesystem that traverses it through a link would name two places.
  - The directory, as supplied, stats as an existing directory (a dangling link or a link loop
    refuses). It is compared by that identity (dev, inode), and only then resolved (``realpath``).
  - The basename, as supplied, is ``[A-Za-z0-9._-]+`` (not ``.``), compared ASCII-lowercased: a
    fresh ``W.json`` and ``w.json`` are one file on a case-insensitive volume, and refusing them on
    a case-sensitive one is merely conservative. No Unicode spelling is ever compared.
  - The destination is ABSENT or a REGULAR FILE. Every other kind refuses: a symbolic link (an
    atomic writer replaces the link itself, a truncating one follows it), a directory, a FIFO, a
    socket, a device, and whatever cannot be examined. A descriptor path refuses by its directory
    (``DESCRIPTOR_DIRS``), since macOS shows ``/dev/fd/<n>`` as the kind of file the descriptor holds.
  - Within one call, no output is another output or a file the verb reads or keeps: an existing file
    compares by identity (dev, inode), which catches a hard link; one not there yet by its
    directory's identity and its lowercased name.

BOUNDARY: the rule is read once, at the call's start. It takes no lock, so it does not cover a path
another process replaces afterwards; a write that then fails is each verb's own to report. It reads
nothing of an existing regular file, which the verb replaces whatever it holds. It covers files, not
the directories a caller names for a verb to fill.

A verb that names no output here says in its own header why it does not need the rule.
"""

import os
import re
import shlex
import stat
from collections.abc import Iterable, Sequence

from ludics.fleetworker.identity import die

OUTPUT_NAME = re.compile(r"[A-Za-z0-9._-]+")
DESCRIPTOR_DIRS = ("/dev/fd", "/proc")

Key = tuple[str, int, int, str]


def file_key(st: os.stat_result) -> Key:
    return ("file", st.st_dev, st.st_ino, "")


def name_key(directory: os.stat_result, base: str) -> Key:
    return ("name", directory.st_dev, directory.st_ino, base.lower())


def input_keys(path: str) -> set[Key]:
    """What a file the verb reads or keeps is compared by: its identity, or, when nothing is there
    yet (a lock, a report), the place it would be made at."""
    try:
        return {file_key(os.stat(path))}
    except OSError:
        parent, base = os.path.split(os.path.realpath(path))
    try:
        return {name_key(os.stat(parent), base)}
    except OSError:
        return set()  # no such directory, where an output's always exists


def resolve_output(verb: str, option: str, path: str) -> tuple[str, set[Key]]:
    """One output under the rule (the header): its destination and what it is compared by."""
    if ".." in path.split(os.sep):
        die(f"{verb}: {option} takes no '..' in its path: {shlex.quote(path)}")
    parent, base = os.path.split(path)
    if not OUTPUT_NAME.fullmatch(base) or base == ".":
        die(f"{verb}: {option} takes a file name of [A-Za-z0-9._-] only, not {shlex.quote(base)}")
    # The supplied spelling is traversed as the kernel traverses it; realpath would skip a missing component.
    try:
        where = os.stat(parent or ".")
    except OSError:
        where = None
    if where is None or not stat.S_ISDIR(where.st_mode):
        die(f"{verb}: {option} is written only into an existing directory, not {shlex.quote(parent or '.')}")
    directory = os.path.realpath(parent or ".")
    destination = os.path.join(directory, base)
    try:
        st = os.lstat(destination)
    except FileNotFoundError:
        st = None
    except OSError as exc:
        die(f"{verb}: {option} {shlex.quote(path)} cannot be examined ({exc.strerror})")
    if any(directory == d or directory.startswith(d + "/") for d in DESCRIPTOR_DIRS) or (
            st is not None and not stat.S_ISREG(st.st_mode)):
        die(f"{verb}: {option} names a new file or a regular one, never a symbolic link, a directory, a device or a"
            f" descriptor: {shlex.quote(path)}")
    keys = {name_key(where, base)}
    if st is not None:
        keys.add(file_key(st))
    return destination, keys


def resolve_outputs(verb: str, outputs: Sequence[tuple[str, str]], inputs: Iterable[str]) -> list[str]:
    """Each ``(option, path)`` resolved under the rule, in order, "" for an option not given; or a
    usage refusal. ``inputs`` are the files the call reads or keeps ("" skipped), each as the verb
    opens it: a path it makes absolute first can name another file than its supplied spelling."""
    taken = {key for path in inputs if path for key in input_keys(path)}
    destinations: list[str] = []
    for option, path in outputs:
        if not path:
            destinations.append("")
            continue
        destination, keys = resolve_output(verb, option, path)
        if keys & taken:
            die(f"{verb}: {option} names a file of its own, never another output or a file this call reads or keeps:"
                f" {shlex.quote(path)}")
        taken |= keys
        destinations.append(destination)
    return destinations

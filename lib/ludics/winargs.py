"""A Windows command line, every argument double-quoted by the rules of the program that reads it
(ludics#1550): the C runtime's, or Git Bash's runtime's for an MSYS program (ludics#1661).

``proc.windows_command_line`` is this function, and so is the quoting of
``issue-wave/scripts/cache-misses.py``, a shim that runs under any ``python3`` and loads this
file from its checkout. So this module keeps to the syntax and library of Python 3.9 (the oldest a
Mac's /usr/bin/python3 is) and imports nothing of the package.
"""

import ntpath
import os
from collections.abc import Sequence

MSYS_RUNTIMES = ("msys-2.0.dll", "cygwin1.dll")


def is_msys_program(program: str) -> bool:
    """Does Git Bash's runtime read this program's command line? ``bash`` and ``sh`` by their name,
    since Git for Windows' ``bin`` holds wrappers that hand the line on; any other program when the
    runtime's library is in its own directory, which tells Git Bash's grep.exe from a native one.
    Boundary: ``program`` is the path ``windows_lookup`` found; a bare name other than those two is
    read as native."""
    name = ntpath.basename(program).lower()
    if name in ("bash", "bash.exe", "sh", "sh.exe"):
        return True
    beside = os.path.dirname(program)
    return bool(beside) and any(os.path.isfile(os.path.join(beside, dll)) for dll in MSYS_RUNTIMES)


def windows_command_line(argv: Sequence[str]) -> str:
    """Every argument double-quoted, by the rules ``argv[0]`` reads its command line with. A
    Cygwin/MSYS program started by a native one parses its own command line and expands each
    UNQUOTED word as a glob, braces included -- `<oid>^{object}` arrived at a fake git as
    `<oid>^object`, and a GraphQL query with no space in it arrived at a bridged gh as two words --
    so a program that Git Bash's runtime starts (its bash, a #! script through it) gets nothing
    unquoted. subprocess's own rendering quotes only a word with a space or a tab in it.

    Backslashes are where the two rules differ. The C runtime takes one as itself unless its run
    ends at a quote; an MSYS program takes a doubled one as one, anywhere in a quoted word. So for
    such a program (``is_msys_program``) each is doubled: the jq filter ``test("\\\\.ya?ml$")``
    reached a bridged gh with a single one, which jq refuses (ludics#1661). ``argv[0]`` is read by
    Windows itself."""
    msys = bool(argv) and is_msys_program(argv[0])
    words: list[str] = []
    for position, arg in enumerate(argv):
        inner = 2 if msys and position else 1
        out: list[str] = []
        slashes = 0
        for char in arg:
            if char == "\\":
                slashes += 1
                continue
            if char == '"':
                out.append("\\" * (2 * slashes + 1) + '"')
            else:
                out.append("\\" * (inner * slashes) + char)
            slashes = 0
        out.append("\\" * (2 * slashes))
        words.append('"' + "".join(out) + '"')
    return " ".join(words)

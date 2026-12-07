"""A Windows command line, every argument double-quoted by the C runtime's rules (ludics#1550).

``proc.windows_command_line`` is this function, and so is the quoting of
``issue-wave/scripts/cache-misses.py``, a shim that runs under any ``python3`` and loads this
file from its checkout. So this module keeps to the syntax and library of Python 3.9 (the oldest a
Mac's /usr/bin/python3 is) and imports nothing of the package.
"""

from collections.abc import Sequence


def windows_command_line(argv: Sequence[str]) -> str:
    """Every argument double-quoted, by the C runtime's rules. A Cygwin/MSYS program started by a
    native one parses its own command line and expands each UNQUOTED word as a glob, braces
    included -- `<oid>^{object}` arrived at a fake git as `<oid>^object`, and a GraphQL query with
    no space in it arrived at a bridged gh as two words -- so a program that Git Bash's runtime
    starts (its bash, a #! script through it) gets nothing unquoted. subprocess's own rendering
    quotes only a word with a space or a tab in it."""
    words: list[str] = []
    for arg in argv:
        out: list[str] = []
        slashes = 0
        for char in arg:
            if char == "\\":
                slashes += 1
                continue
            if char == '"':
                out.append("\\" * (2 * slashes + 1) + '"')
            else:
                out.append("\\" * slashes + char)
            slashes = 0
        out.append("\\" * (2 * slashes))
        words.append('"' + "".join(out) + '"')
    return " ".join(words)

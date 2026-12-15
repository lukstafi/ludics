"""A Windows command line, every argument double-quoted by the rules of the program that reads it
(ludics#1550): the C runtime's, or Git Bash's runtime's for an MSYS program (ludics#1661).

``proc.windows_command_line`` is this function, and so is the quoting of
``issue-wave/scripts/cache-misses.py``, a shim that runs under any ``python3`` and loads this
file from its checkout. So this module keeps to the syntax and library of Python 3.9 (the oldest a
Mac's /usr/bin/python3 is) and imports nothing of the package.

WHICH RULES A PROGRAM READS BY is one question, ``is_msys_program``: is it named ``bash`` or ``sh``
(Git for Windows' ``bin`` holds native wrappers that hand their line on to the MSYS shell), or does
its own PE import table name the MSYS or Cygwin runtime? Where the file lies, and what lies beside
it, is not read. BOUNDARY, not covered: a native launcher of an MSYS program under any other name (a
package manager's shim), and a runtime reached only through another library or loaded at run time.
WHEN IT CANNOT TELL -- no such file, not a PE file, a table it cannot follow -- the program is
native, the reading every program had before ludics#1661: an MSYS program so misread still gets
every word whole but one holding a doubled backslash, which arrives with a single one.
"""

import ntpath
import struct
from collections.abc import Sequence

MSYS_SHELLS = ("bash", "bash.exe", "sh", "sh.exe")
MSYS_RUNTIMES = (b"msys-2.0.dll", b"cygwin1.dll")


def imported_libraries(path: str) -> list[bytes]:
    """The DLL names in a PE file's import table, lower-cased; a file that is not one, or whose
    table does not parse, raises OSError, ValueError or struct.error. It reads the headers and the
    table alone, since gh.exe is tens of megabytes."""
    with open(path, "rb") as handle:

        def at(offset: int, layout: str) -> tuple[int, ...]:
            handle.seek(offset)
            return struct.unpack(layout, handle.read(struct.calcsize(layout)))

        handle.seek(0)
        if handle.read(2) != b"MZ":
            raise ValueError("no MZ header")
        (pe,) = at(0x3C, "<I")
        handle.seek(pe)
        if handle.read(4) != b"PE\0\0":
            raise ValueError("no PE header")
        (sections,) = at(pe + 6, "<H")
        (optional_size,) = at(pe + 20, "<H")
        optional = pe + 24
        (magic,) = at(optional, "<H")
        if magic not in (0x10B, 0x20B):
            raise ValueError("neither PE32 nor PE32+")
        directories = optional + (96 if magic == 0x10B else 112)
        (count,) = at(directories - 4, "<I")
        (table,) = at(directories + 8, "<I") if count > 1 else (0,)
        if not table:
            return []
        spans = [at(optional + optional_size + 40 * i + 8, "<IIII") for i in range(sections)]

        def offset_of(rva: int) -> int:
            for _, start, size, raw in spans:
                if start <= rva < start + size:
                    return raw + rva - start
            raise ValueError("an address in no section")

        names: list[bytes] = []
        descriptor = offset_of(table)
        while True:
            (name,) = at(descriptor + 12, "<I")
            if not name:
                return names
            handle.seek(offset_of(name))
            names.append(handle.read(256).split(b"\0", 1)[0].lower())
            descriptor += 20


def is_msys_program(program: str) -> bool:
    """Does Git Bash's runtime read this program's command line? The rule and its boundary are the
    module's docstring."""
    if ntpath.basename(program).lower() in MSYS_SHELLS:
        return True
    try:
        return any(name in MSYS_RUNTIMES for name in imported_libraries(program))
    except (OSError, ValueError, struct.error):
        return False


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

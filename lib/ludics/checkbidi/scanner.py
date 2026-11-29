"""Scan UTF-8 text files for literal Trojan Source bidirectional controls and U+FFFD (ludics#1404).

RECOGNISED FORMS (CLOSED)

Refused code points (exit 1) -- literal UTF-8 encodings of the nine Unicode bidirectional
formatting, override, and isolate control characters (CVE-2021-42574). Extend this closed table
only by adding a code point together with its reason:
  - U+202A  LEFT-TO-RIGHT EMBEDDING       (UTF-8 E2 80 AA)
  - U+202B  RIGHT-TO-LEFT EMBEDDING       (UTF-8 E2 80 AB)
  - U+202C  POP DIRECTIONAL FORMATTING    (UTF-8 E2 80 AC)
  - U+202D  LEFT-TO-RIGHT OVERRIDE        (UTF-8 E2 80 AD)
  - U+202E  RIGHT-TO-LEFT OVERRIDE        (UTF-8 E2 80 AE)
  - U+2066  LEFT-TO-RIGHT ISOLATE         (UTF-8 E2 81 A6)
  - U+2067  RIGHT-TO-LEFT ISOLATE         (UTF-8 E2 81 A7)
  - U+2068  FIRST STRONG ISOLATE          (UTF-8 E2 81 A8)
  - U+2069  POP DIRECTIONAL ISOLATE       (UTF-8 E2 81 A9)

Warned code points (warning printed; exit 0 unless a refused code point or error occurs):
  - U+FFFD  REPLACEMENT CHARACTER         (UTF-8 EF BF BD) -- decoding casualty rather than a
    Trojan Source reordering control; warned to surface accidental encoding damage without
    false-positive refusals.

Deliberately NOT recognised (out of scope):
  - Source-level escapes written in ASCII (e.g. ``\\u202e``, ``\\u{202E}``, ``\\U0000202E``,
    ``&#x202e;``, ``\\xe2\\x80\\xae``, ``U+202E``): decoded as ordinary ASCII characters and pass.
  - Unicode code points outside the closed tables above (including U+200E/U+200F/U+061C marks,
    zero-width spaces/joiners U+200B-U+200D, U+FEFF BOM, and ordinary RTL scripts).
  - Binary files: skipped when a NUL byte (0x00) appears within the first 8000 bytes
    (``BINARY_PROBE_BYTES``, matching git's ``buffer_is_binary`` heuristic).
  - Non-UTF-8 encodings such as UTF-16/UTF-32. Invalid UTF-8 byte sequences in text files are
    decoded with ``surrogateescape`` so they neither fabricate synthetic U+FFFD warnings nor hide
    literal UTF-8 bidi controls elsewhere in the same file.
  - Non-regular tracked entries in default repository sweeps: tracked symlinks, submodules
    (directories), and index entries absent on disk are skipped without following symlinks.
  - Untracked files in default repository sweeps: scope is ``git ls-files -z`` (tracked paths in
    the index, reading working-tree bytes on disk, matching ``scripts/preflight.sh``).
  - Filenames and git commit metadata: only file contents are scanned.
"""

from dataclasses import dataclass
from typing import Literal

BINARY_PROBE_BYTES = 8000

# Closed, fail-closed list of refused Trojan Source bidi control code points.
# Extend only by adding an entry with its reason in the module header.
REFUSED: dict[int, str] = {
    0x202A: "LEFT-TO-RIGHT EMBEDDING",
    0x202B: "RIGHT-TO-LEFT EMBEDDING",
    0x202C: "POP DIRECTIONAL FORMATTING",
    0x202D: "LEFT-TO-RIGHT OVERRIDE",
    0x202E: "RIGHT-TO-LEFT OVERRIDE",
    0x2066: "LEFT-TO-RIGHT ISOLATE",
    0x2067: "RIGHT-TO-LEFT ISOLATE",
    0x2068: "FIRST STRONG ISOLATE",
    0x2069: "POP DIRECTIONAL ISOLATE",
}

# Closed list of warned code points (non-refusing).
WARNED: dict[int, str] = {
    0xFFFD: "REPLACEMENT CHARACTER",
}

_TRACKED_UTF8: tuple[bytes, ...] = tuple(chr(cp).encode("utf-8") for cp in (*REFUSED, *WARNED))

Severity = Literal["refused", "warning"]


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    col: int
    codepoint: int
    name: str
    severity: Severity


@dataclass(frozen=True)
class FileResult:
    path: str
    binary: bool
    hits: tuple[Hit, ...]


@dataclass(frozen=True)
class SweepResult:
    scanned: int
    skipped_binary: int
    skipped_nonregular: int
    refused: tuple[Hit, ...]
    warnings: tuple[Hit, ...]


def is_binary(data: bytes) -> bool:
    """Git's ``buffer_is_binary`` heuristic: NUL byte in the first ``BINARY_PROBE_BYTES`` bytes."""
    return b"\x00" in data[:BINARY_PROBE_BYTES]


def scan_bytes(path: str, data: bytes) -> FileResult:
    """Scan raw file bytes for literal ``REFUSED`` and ``WARNED`` code points."""
    if is_binary(data):
        return FileResult(path=path, binary=True, hits=())
    if not any(seq in data for seq in _TRACKED_UTF8):
        return FileResult(path=path, binary=False, hits=())
    # Decode with surrogateescape so invalid UTF-8 bytes become lone surrogates rather than
    # synthetic U+FFFD, while every valid UTF-8 bidi control or literal U+FFFD still decodes.
    text = data.decode("utf-8", errors="surrogateescape")
    hits: list[Hit] = []
    # Split strictly on LF rather than str.splitlines(), which also breaks on \v, \f, U+2028, etc.
    for lineno, line in enumerate(text.split("\n"), 1):
        for col, ch in enumerate(line, 1):
            cp = ord(ch)
            if cp in REFUSED:
                hits.append(Hit(path, lineno, col, cp, REFUSED[cp], "refused"))
            elif cp in WARNED:
                hits.append(Hit(path, lineno, col, cp, WARNED[cp], "warning"))
    return FileResult(path=path, binary=False, hits=tuple(hits))

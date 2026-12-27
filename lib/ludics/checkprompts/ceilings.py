"""A word ceiling on each skill file, read from a register in the repository (#1479).

Nothing held a skill file to its size, and the two large ones grew by 3,000 to 4,000 words a month.
``CEILINGS`` records one ceiling per file, and a file over its ceiling is refused with both numbers.
A PR may lower a line; raising one is an edited line in the same diff, which is the review's to
weigh. The ceiling is per file, not per section: section headings are still being renamed by the
trims, and a per-section register would break with each rename.

The boundary is a fail-closed allowlist. What this reads, and nothing else:

- the prompt files: every regular file (links followed) that one of ``PATTERNS`` matches under the
  root -- the link check's ``PROMPT_FILE_GLOBS``, so every SKILL.md and every ``references/*.md``
  of a skill or a routine, dotted reference files included. Each must have a line
  in the register; a file without one is refused, so a new skill or reference file starts with a
  ceiling.
- what a word is: a maximal run of bytes none of which is one of the six C-locale blanks (space,
  tab, LF, VT, FF, CR), which is what ``LC_ALL=C wc -w`` counts. Every other byte is part of a
  word: Markdown punctuation, a code fence, a table rule and a UTF-8 sequence all count.
- the register, ``CEILINGS``: each line is blank or a comment (its first non-blank character is
  ``#``), or opens with optional blanks, a decimal ceiling and one or more blanks, and the rest of
  the line, verbatim, is the root-relative path -- the shape of a ``wc -w`` line, so a path with a
  blank in it is written as it is. Any other line is refused by its number. So is a second line
  for one path, and a line whose path is not a prompt file the first item reads (a file that
  moved, a ``wc`` total, a ``./`` spelling, a trailing blank, a file outside the patterns).
  Each entry stands between two lines of its own, as ``--ceilings`` prints it: the comment
  ``# <path>`` right above it and a blank line right below it, the last entry's included. An entry
  without either is refused (#1732, #2190). Git merges two changes only with an unchanged line
  between them. The comment is that line for an entry added or dropped above, since no two of them
  are alike, and the blank line is it for one added or dropped below; so a branch that changes a
  ceiling merges with one that changes, adds or drops its neighbour. Two branches that change one
  entry, or add different ones at one place, still conflict.
  A prompt file whose path opens with a blank or holds a line break has no line that could spell
  it, so it is refused by name, to be renamed.

THE REGISTER AT SIZE (``check-prompts.sh --ceilings [root]``, #1553): ``register_at_size`` prints
the register the first item's files need at their sizes today, so lowering lines after a trim is
one command and its globs are this check's. It prints the register's opening lines up to its first
entry (its comment and blank lines, less the comment that names that entry) verbatim, then one
``<words> <path>`` line per prompt file between its two lines, in ``PATTERNS`` order, each pattern's
matches byte-sorted: the order this register was made in. A
line over its file's ceiling today prints the file's size, a raise for the diff to show (and the
review checkpoint to quote, ``ceiling_raises`` below). A path no register line could spell, or a
file that cannot be read, is refused by name (as ``printf %q`` writes it) with exit 1, and so is a register that exists and is
no regular file that can be read (its header would be lost). Every entry and comment line after the
first entry is dropped: the printed lines replace them.

THE RAISES (``ceiling_raises``, read by the review checkpoint, ``fleetworker/wavereview.py``):
given the register's text at two revisions, the entries the newer one holds higher than the older,
and the entries the older lacks, each with both ceilings. A lowered or unchanged line is not one.
It reads entry lines only, by ``ENTRY``, the first line of a path winning: a line this check
refuses (malformed, a second for one path) is check-prompts's to refuse, not a raise.

What it deliberately does not read: any other Markdown (the READMEs, ``issue-wave/templates/``,
notes and docs); a section's size inside a file; whether a ceiling sits far above its file, which a
trim leaves for the next PR that touches the line to lower. The default whole-checkout run
(preflight and CI) requires the register, so deleting it cannot lift every ceiling (#1479).
An explicit root without one carries no obligation. In either case an unreadable or non-regular
register is refused.
"""

import os
import re
from dataclasses import dataclass

from ludics.checkprompts.bytes_view import WS, WS_CLASS, records, u
from ludics.checkprompts.links import PROMPT_FILE_GLOBS
from ludics.checkprompts.tree import Report, Tree
from ludics.shellquote import shell_quote

CEILINGS = "scripts/prompt-word-ceilings.txt"
PATTERNS = PROMPT_FILE_GLOBS

WORD = re.compile("[^ \\t\\n\\v\\f\\r]+")
SKIPPED = re.compile(WS_CLASS + "*(#.*)?")
ENTRY = re.compile(WS_CLASS + "*([0-9]+)" + WS_CLASS + "+([^ \t\n\v\f\r].*)")


def words(text: str) -> int:
    """``LC_ALL=C wc -w``: the runs of bytes that are not C-locale blanks."""
    return sum(1 for _ in WORD.finditer(text))


def name_line(rel: str) -> str:
    """The comment that stands right above ``rel``'s entry."""
    return f"# {rel}"


def ceilings_of(text: str) -> dict[str, int]:
    """The register's entries, path to ceiling: the first ``ENTRY`` line of each path, nothing else."""
    found: dict[str, int] = {}
    for line in records(text):
        m = ENTRY.fullmatch(line)
        if m is not None:
            found.setdefault(m.group(2), int(m.group(1)))
    return found


@dataclass(frozen=True)
class Raise:
    path: str
    old: int | None  # None: the older register has no line for the path
    new: int


def ceiling_raises(older: str, newer: str) -> list[Raise]:
    """The header's THE RAISES: each entry of ``newer`` above ``older``'s, or new in it, in ``newer``'s order."""
    before = ceilings_of(older)
    return [Raise(rel, before.get(rel), n) for rel, n in ceilings_of(newer).items()
            if rel not in before or n > before[rel]]


def prompt_files(tree: Tree) -> list[str]:
    """``PATTERNS``' regular files in pattern order, each pattern's matches byte-sorted, in the
    repository's ``/`` spelling (a native Windows Python globs with backslashes)."""
    return list(dict.fromkeys(rel.replace(os.sep, "/") for rel in tree.files(*PATTERNS)))


def register_at_size(tree: Tree) -> tuple[list[str], list[str]]:
    """The header's THE REGISTER AT SIZE: the lines to print (byte strings) and the refusals
    (ordinary strings, each path as bash's ``printf %q`` writes it, so one refusal is one line)."""
    text = tree.read(CEILINGS) if tree.is_file(CEILINGS) else None
    if text is None and os.path.lexists(tree.path(CEILINGS)):
        return [], [f"{CEILINGS}: is not a regular file that can be read, so its header cannot be kept"]
    lines: list[str] = []
    for line in records(text or ""):
        if not SKIPPED.fullmatch(line):
            first = ENTRY.fullmatch(line)
            if first is not None and lines[-1:] == [name_line(first.group(2))]:
                lines.pop()
            break
        lines.append(line)
    refused: list[str] = []
    entries: list[str] = []
    for rel in prompt_files(tree):
        body = tree.read(rel)
        if rel[:1] in WS or "\n" in rel:
            refused.append(f"{shell_quote(u(rel))}: a prompt file whose path opens with a blank or holds a line break"
                           " has no register line; rename it")
        elif body is None:
            refused.append(f"{shell_quote(u(rel))}: cannot be read to count its words")
        else:
            entries += [name_line(rel), f"{words(body)} {rel}", ""]
    return lines + entries, refused


def check_ceilings(report: Report, tree: Tree, *, required: bool) -> None:
    if not os.path.lexists(tree.path(CEILINGS)):
        if required:
            report.ko(CEILINGS, "missing word-ceiling register for this checkout")
        return
    text = tree.read(CEILINGS) if tree.is_file(CEILINGS) else None
    if text is None:
        report.ko(CEILINGS, "is not a regular file that can be read: it holds the skill files' word ceilings")
        return
    files = sorted(prompt_files(tree))
    known = set(files)
    ceiling: dict[str, int] = {}
    bad = False
    lines = records(text)
    for n, line in enumerate(lines, 1):
        if SKIPPED.fullmatch(line):
            continue
        m = ENTRY.fullmatch(line)
        if m is None:
            report.ko(CEILINGS, f"line {n}: not '<ceiling> <path>' (a decimal word count, blanks, the path)")
            bad = True
            continue
        rel = m.group(2)
        if rel in ceiling:
            report.ko(CEILINGS, f"line {n}: a second ceiling for {rel}")
            bad = True
        elif rel not in known:
            report.ko(CEILINGS, f"line {n}: '{rel}' is no prompt file this check reads ({' '.join(PATTERNS)})")
            bad = True
        else:
            ceiling[rel] = int(m.group(1))
            # `lines` is 0-based: the line above entry n is lines[n - 2], the one below it lines[n].
            if n < 2 or lines[n - 2] != name_line(rel):
                report.ko(CEILINGS, f"line {n}: the line right above this entry is not '{name_line(rel)}', so a branch"
                                    " that adds or drops the entry above would conflict with one that changes this one: add it")
                bad = True
            if n >= len(lines) or lines[n].strip(WS):
                report.ko(CEILINGS, f"line {n}: no blank line right below this entry, so a branch that adds or drops"
                                    " the entry below would conflict with one that changes this one: add it")
                bad = True
    for rel in files:
        if rel[:1] in WS or "\n" in rel:
            # A register line could not spell it: the blank run after the count would take it.
            report.ko(rel, f"'{rel}': a prompt file whose path opens with a blank or holds a line break has no register line; rename it")
            bad = True
            continue
        body = tree.read(rel)
        if body is None:
            report.ko(rel, "cannot be read to count its words")
            bad = True
            continue
        have = words(body)
        if rel not in ceiling:
            report.ko(rel, f"has no word ceiling in {CEILINGS}: add the line '{have} {rel}', between the line"
                           f" '{name_line(rel)}' and a blank line")
            bad = True
        elif have > ceiling[rel]:
            report.ko(
                rel,
                f"{have} words, over its ceiling of {ceiling[rel]} in {CEILINGS}:"
                " cut or move words, or raise its line in the same diff",
            )
            bad = True
    if not files and not bad:
        # Nothing to measure is not a verdict on the register: say that, rather than passing.
        report.ok(f"{CEILINGS}: no prompt file to hold to a ceiling")
    elif not bad:
        report.ok(f"every one of the {len(files)} prompt files is within its word ceiling in {CEILINGS}")

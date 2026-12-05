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
  A prompt file whose path opens with a blank or holds a line break has no line that could spell
  it, so it is refused by name, to be renamed.

What it deliberately does not read: any other Markdown (the READMEs, ``issue-wave/templates/``,
notes and docs); a section's size inside a file; whether a ceiling sits far above its file, which a
trim leaves for the next PR that touches the line to lower. A root with no register at all carries
no obligation (the other checks' fixture trees have none); this checkout's register is pinned by
the CLI suite's this-checkout case. An entry at ``CEILINGS`` that is not a regular file, or that
cannot be read, is refused.
"""

import os
import re

from ludics.checkprompts.bytes_view import WS, WS_CLASS, records
from ludics.checkprompts.links import PROMPT_FILE_GLOBS
from ludics.checkprompts.tree import Report, Tree

CEILINGS = "scripts/prompt-word-ceilings.txt"
PATTERNS = PROMPT_FILE_GLOBS

WORD = re.compile("[^ \\t\\n\\v\\f\\r]+")
SKIPPED = re.compile(WS_CLASS + "*(#.*)?")
ENTRY = re.compile(WS_CLASS + "*([0-9]+)" + WS_CLASS + "+([^ \t\n\v\f\r].*)")


def words(text: str) -> int:
    """``LC_ALL=C wc -w``: the runs of bytes that are not C-locale blanks."""
    return sum(1 for _ in WORD.finditer(text))


def check_ceilings(report: Report, tree: Tree) -> None:
    if not os.path.lexists(tree.path(CEILINGS)):
        return
    text = tree.read(CEILINGS) if tree.is_file(CEILINGS) else None
    if text is None:
        report.ko(CEILINGS, "is not a regular file that can be read: it holds the skill files' word ceilings")
        return
    # Repository spelling: a native Windows Python globs with backslashes, the register uses `/`.
    files = sorted({rel.replace(os.sep, "/") for rel in tree.files(*PATTERNS)})
    known = set(files)
    ceiling: dict[str, int] = {}
    bad = False
    for n, line in enumerate(records(text), 1):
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
            report.ko(rel, f"has no word ceiling in {CEILINGS}: add the line '{have} {rel}'")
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

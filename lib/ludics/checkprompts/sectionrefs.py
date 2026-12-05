"""Named-section references to issue-wave's prompts, held to the sections they name (ludics#1488).

Issue-wave's references and the fleet-worker code send a reader to a section by name:
``SKILL.md's *Base gate*``, ``(SKILL.md, Supervise: *A returned turn means the turn ended*)``,
``*On a red at the tip* (references/integration-loop.md)`` -- the last one printed by
``wave loop`` on a red. Renaming a section broke these in silence: the link check reads only
Markdown links, and the reading-list check only ship-pr's list. This holds each such name to a
heading or a bold lead of the file it names, and refuses every reference still using an old name,
each by its file and line.

The boundary is a fail-closed allowlist. What this reads, and nothing else:

- the files: ``READ_GLOBS`` -- ``issue-wave/references/*.md`` (dotted ones included),
  ``issue-wave/scripts/*.py``, ``lib/ludics/fleetworker/*.py`` and ``lib/ludics/peerplan/*.py`` --
  each read whole, as text (in a Python file its docstrings, comments and string literals alike,
  quotes included: a reference split across two literals is not read as one, and its
  ``" "`` lands in the name).
- the file names, each naming one target in ``TARGETS``: ``SKILL.md`` (or ``issue-wave/SKILL.md``)
  names ``issue-wave/SKILL.md``, and ``integration-loop.md`` (or ``references/integration-loop.md``,
  ``issue-wave/references/integration-loop.md``) names ``issue-wave/references/integration-loop.md``.
  A name counts only where no word character, ``/``, ``.`` or ``-`` precedes it, so another
  skill's ``ship-pr/SKILL.md`` and a link's ``(../SKILL.md)`` target are not one.
- the forward shape: a file name, then optionally one or two closing backticks, a Markdown link's
  ``](<destination>)``, ``'s``, one ``,`` or ``:``, an opening ``(``, and a section name and colon
  (``Supervise:``: a capital letter, then letters, blanks, ``'`` and ``-``), and then directly an
  italic span. After that span, each further italic span joined to it by ``,``, ``and``, ``or`` or
  an opening ``(`` belongs to the same reference (``*Supervise* (*Roll-forward ...*)``,
  ``*On a red at the tip* and *The GPU integration loop*``). Where a link's destination spells a
  path, that path, resolved from the reading file's directory with any ``#anchor`` dropped, names
  the target instead of the label: a label ``SKILL.md`` linking to ``../../ship-pr/SKILL.md`` names
  no target, and that reference is not read.
- the standalone colon shape: an opening ``(``, a section of ``COLON_SECTIONS`` (``Supervise``,
  the one issue-wave/SKILL.md section cited without the file name) and a colon, then the forward
  shape's spans; the target is issue-wave/SKILL.md (``(Supervise: *Verify externally*)``). The list
  is closed: ``(OCANNL: *...*)``, ``(Launch: *...*)`` and an unparenthesized ``Supervise: *...*``
  are no reference. Inside a file name's forward shape (one a link destination excluded too) the
  colon belongs to that shape, never this one.
- which file a span names, where two shapes reach it: the file name written right before it (the
  forward shape's first span) wins; otherwise a reverse shape's file right after it wins over the
  file a joined span inherits.
- the reverse shape: an italic span, then an opening ``(``, an optional ``issue-wave's``, and a
  file name closed by ``)`` or ``,`` (``*On a red at the tip* (references/integration-loop.md)``).
- between the parts of a shape, blank runs within one paragraph: a line break, but no blank line;
  in a Python file a line break may carry the next comment line's ``#``.
- an italic span: a single ``*`` not part of a run of two or more, its text, and the next ``*``,
  within one paragraph (no blank line inside). In a span the forward shape reaches, a closing ``*``
  that is part of a ``**`` run, or none before the paragraph ends, is refused: that span cannot be
  read, and is not read loosely. A file in the read set or a target that exists but cannot be read
  is refused by name, never read as empty.

What a name is held to: every blank run in it (a Python comment's line-break-and-``#`` included)
reads as one space, and one trailing ``.`` is dropped. The name must then be, or be a prefix
ending at a non-alphanumeric character of, one of the target's sections: an ATX heading outside a
backtick fence (``readwhen.headings``), or a bold lead -- the text from a ``**`` opening a bullet
(after ``-``, ``*``, ``+`` or ``1.``) or a paragraph (after a blank line, a heading or the file's
start) to the next ``**`` ON THE SAME LINE, outside a backtick fence, blank runs read as one space
and one trailing ``.`` dropped. That first ``**`` after the opening one must close it: it follows
a non-blank character that is not a backslash, and no backtick stands between the two. So a blank
before it, an escaped ``\\**``, a ``**`` opening a later bold run or one inside a code span closes
nothing, and a lead holding a code span (SKILL.md's uncited ``**`tuf-amd-linux` ...**``) is none.
A line whose first pair does not close its lead opens no lead, and no other pair is sought. A lead
whose ``**`` does not close on its own line is no section either (the one such lead in
issue-wave/SKILL.md today, *Mixed Sol + Neon ...*, is cited nowhere), so no later line's ``**``
can close a stale lead; a reference to a lead that is no section is refused. The section
named before a colon (``Supervise:``) is held the same way. So *Wave mode* names ``## Wave mode:
regular or sprint`` and *Intervene* names ``**Intervene through the transport's own controls ...**``.

What it deliberately does not read: any other file (issue-wave's own SKILL.md, whose bare
``(*Supervise*)`` names no file; the READMEs; ship-pr; this package); a section named without a
file name beside it in one of the two shapes, or in quotes, or in ``_underscores_``; a reference
split across two Python string literals; a name in a file other than the two targets; whether the
section named is the right one, which stays the review question. A reference to a target the root
does not hold carries no obligation, an unreadable span included: the link check owns a missing
file.
"""

import os
import posixpath
import re
from dataclasses import dataclass

from ludics.checkprompts.bytes_view import WS, is_alnum
from ludics.checkprompts.readwhen import headings
from ludics.checkprompts.tree import Report, Tree

READ_GLOBS = (
    "issue-wave/references/*.md",
    "issue-wave/references/.*.md",
    "issue-wave/scripts/*.py",
    "lib/ludics/fleetworker/*.py",
    "lib/ludics/peerplan/*.py",
)
SKILL = "issue-wave/SKILL.md"
LOOP = "issue-wave/references/integration-loop.md"
TARGETS = {"SKILL.md": SKILL, "integration-loop.md": LOOP}
COLON_SECTIONS = ("Supervise",)

_NAME = r"(?<![\w/.\-])(?:(?:issue-wave/)?(?P<skill>SKILL\.md)|(?:(?:issue-wave/)?references/)?(?P<loop>integration-loop\.md))"
_MD_GAP = r"(?:[ \t\v\f\r]|\n(?![ \t\v\f\r]*\n))"
_PY_GAP = r"(?:[ \t\v\f\r]|\n(?![ \t\v\f\r]*\n)[ \t]*(?:#[ \t]?)?)"
_ITALIC_AHEAD = r"(?=\*(?!\*))"


@dataclass(frozen=True)
class Grammar:
    trigger: re.Pattern[str]
    colon: re.Pattern[str]
    joint: re.Pattern[str]
    reverse: re.Pattern[str]
    continuation: re.Pattern[str]


def grammar(gap: str) -> Grammar:
    g = gap + "*"
    tail = (
        r"`{0,2}(?:\]\((?P<dest>[^)\s]*)\))?(?:'s)?[,:]?" + g + r"(?:\(" + g + r")?"
        r"(?:(?P<section>[A-Z][A-Za-z' \-]*?):" + gap + "+)?" + _ITALIC_AHEAD
    )
    joint = r"(?:,?" + gap + r"+(?:and|or)" + gap + "+|," + gap + "+|" + g + r"\(" + g + ")" + _ITALIC_AHEAD
    reverse = (
        r"(?<![*\w])\*(?![*\s])(?P<name>(?:[^*\n]|\n(?![ \t\v\f\r]*\n))+?)\*(?!\*)" + g + r"\(" + g + r"(?:issue-wave's" + gap + "+)?"
        + _NAME + r"[),]"
    )
    colon = r"\((?P<section>" + "|".join(map(re.escape, COLON_SECTIONS)) + "):" + gap + "+" + _ITALIC_AHEAD
    continuation = r"\n[ \t]*#[ \t]*" if gap == _PY_GAP else r"(?!)"
    return Grammar(
        re.compile(_NAME + tail), re.compile(colon), re.compile(joint), re.compile(reverse), re.compile(continuation)
    )


MARKDOWN = grammar(_MD_GAP)
PYTHON = grammar(_PY_GAP)
BLANK_RUN = re.compile("[" + re.escape(WS) + "]+")
PARAGRAPH_END = re.compile(r"\n[ \t\v\f\r]*\n")
LEAD = re.compile(r"[ \t]*(?:(?:[-*+]|[0-9]+\.)[ \t]+)?\*\*(?!\*)")
LIST_LEAD = re.compile(r"[ \t]*(?:[-*+]|[0-9]+\.)[ \t]+\*\*(?!\*)")
FENCE = re.compile(r" {0,3}`{3,}")
HEADING = re.compile(r"#{1,6}[ \t]")


@dataclass(frozen=True)
class Ref:
    at: int  # offset of the span's opening `*`
    name: str
    target: str


def normal(text: str) -> str:
    """Blank runs as one space, the ends trimmed, one trailing period dropped."""
    s = BLANK_RUN.sub(" ", text).strip(" ")
    return s[:-1] if s.endswith(".") else s


def closes(line: str, start: int, end: int) -> bool:
    """Whether the first ``**`` after a lead's opening one, at ``end``, closes it: it follows a
    non-blank character that is not a backslash, and no backtick stands between the two."""
    return end > start and line[end - 1] not in WS + "\\" and "`" not in line[start:end]


def bold_leads(text: str) -> set[str]:
    """The text of each bold lead: a ``**`` opening a bullet, or a paragraph (after a blank line, a
    heading or the start), up to the next ``**`` on the same line, outside a backtick fence, when
    that first pair ``closes`` it. Otherwise the line opens no lead: no other pair is sought."""
    found: set[str] = set()
    fenced = False
    prev_breaks = True
    for line in text.split("\n"):
        if FENCE.match(line):
            fenced = not fenced
            prev_breaks = False
        elif not fenced:
            m = LIST_LEAD.match(line) or (LEAD.match(line) if prev_breaks else None)
            if m is not None:
                end = line.find("**", m.end())
                if closes(line, m.end(), end):
                    found.add(normal(line[m.end() : end]))
            prev_breaks = line.strip(WS) == "" or HEADING.match(line) is not None
    return found


def sections(text: str) -> set[str]:
    return {normal(h) for h in headings(text)} | bold_leads(text)


def names_a_section(name: str, known: set[str]) -> bool:
    return any(s == name or (s.startswith(name) and not is_alnum(s[len(name)])) for s in known)


def span_at(text: str, at: int, gram: Grammar) -> tuple[str, int] | str:
    """The italic span opening at ``at`` (a single ``*``): its name and the offset past its close,
    or why it cannot be read."""
    close = text.find("*", at + 1)
    para = PARAGRAPH_END.search(text, at + 1)
    if close < 0 or (para is not None and para.start() < close):
        return "an italic span that never closes in its paragraph"
    if close + 1 < len(text) and text[close + 1] == "*":
        return "an italic span closed by a ** run"
    return normal(gram.continuation.sub(" ", text[at + 1 : close])), close + 1


def linked(rel: str, dest: str) -> str:
    """The root-relative file a link destination written in ``rel`` names, anchor dropped."""
    path = dest.split("#", 1)[0]
    return posixpath.normpath(posixpath.join(posixpath.dirname(rel), path)) if path else rel


def references(text: str, gram: Grammar, rel: str = "") -> tuple[list[Ref], list[Ref]]:
    """Every reference of the shapes in ``text`` (read from ``rel``), and every forward span it
    cannot read, its ``name`` the reason."""
    refs: dict[int, Ref] = {}
    bad: dict[int, Ref] = {}
    direct: set[int] = set()  # spans with their file name written right before them
    starts: list[tuple[re.Match[str], str]] = []
    covered: list[tuple[int, int]] = []
    for m in gram.trigger.finditer(text):
        covered.append((m.start(), m.end()))
        target = SKILL if m.group("skill") else LOOP
        if m.group("dest") is not None:
            target = linked(rel, m.group("dest"))
            if target not in TARGETS.values():
                continue
        starts.append((m, target))
        direct.add(m.end())
    starts.extend(
        (m, SKILL) for m in gram.colon.finditer(text) if not any(a <= m.start() < b for a, b in covered)
    )
    for m, target in sorted(starts, key=lambda st: st[0].start()):
        if m.group("section"):
            refs[m.start("section")] = Ref(m.start("section"), normal(m.group("section")), target)
        at = m.end()
        while True:
            got = span_at(text, at, gram)
            if isinstance(got, str):
                bad[at] = Ref(at, got, target)
                break
            name, past = got
            refs[at] = Ref(at, name, target)
            j = gram.joint.match(text, past)
            if j is None:
                break
            at = j.end()
    for m in gram.reverse.finditer(text):
        target = SKILL if m.group("skill") else LOOP
        if m.start() not in direct:
            refs[m.start()] = Ref(m.start(), normal(gram.continuation.sub(" ", m.group("name"))), target)
    return sorted(refs.values(), key=lambda r: r.at), sorted(bad.values(), key=lambda r: r.at)


def line_of(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def check_section_refs(report: Report, tree: Tree) -> None:
    known: dict[str, set[str]] = {}
    bad = False
    for target in TARGETS.values():
        if tree.is_file(target):
            text = tree.read(target)
            if text is None:
                report.ko(target, "cannot be read, so the sections named in it cannot be held to it")
                bad = True
                continue
            known[target] = sections(text)
    if not known and not bad:
        return
    held = 0
    # Repository spelling: a native Windows Python globs with backslashes.
    for rel in sorted({f.replace(os.sep, "/") for f in tree.files(*READ_GLOBS)}):
        text = tree.read(rel)
        if text is None:
            report.ko(rel, "cannot be read, so its named-section references cannot be checked")
            bad = True
            continue
        gram = PYTHON if rel.endswith(".py") else MARKDOWN
        refs, unread = references(text, gram, rel)
        for ref in unread:
            if ref.target in known:
                report.ko(rel, f"line {line_of(text, ref.at)}: a named-section reference cannot be read: {ref.name}")
                bad = True
        for ref in refs:
            if ref.target not in known:
                continue
            held += 1
            if not names_a_section(ref.name, known[ref.target]):
                report.ko(
                    rel,
                    f"line {line_of(text, ref.at)}: names *{ref.name}* of {ref.target},"
                    " which opens no heading or bold lead there",
                )
                bad = True
    if not bad:
        report.ok(f"the {held} named-section references to {SKILL} and {LOOP} name their headings or bold leads")

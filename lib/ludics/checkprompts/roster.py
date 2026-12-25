"""The fleet roster the prompts state in prose, and its restatements in code, held to ``DEFAULT_BOXES``
(#853, #937).

73f57dcb added ``macbook-pro`` to the worker's default roster, and the two prompts that list the
roster by name stayed as they were: the daily planner had no box name to place an issue on the
MacBook, and nothing failed. The prompts need the names in prose, so the lists are pinned rather
than derived: every box of the default roster appears in each list, and nothing else does.

The boundary is a fail-closed allowlist. What this reads, and nothing else:

- the roster: the ONE line of ``ROSTER_SOURCE`` that is exactly ``DEFAULT_BOXES = "<words>"`` at
  column zero, a plain double-quoted literal (no quote or backslash inside), its blank-separated
  words the boxes. No such line, two of them, or an empty value is a refusal, not a pass.
- the anchors in ``ROSTER_LISTS``, each of which must occur exactly once in its file: the
  planners' ``box name is exactly one of`` (its words may wrap across lines), and
  issue-wave's bullet opening ``- **The fleet**:`` at column zero. A file that is missing, or an
  anchor that is absent or repeated, is a refusal.
- after each anchor, the rest of its SENTENCE: up to the first ``.`` outside parentheses and code
  spans that is followed by a blank or ends the file, or up to a blank line, whichever is first.
- in that sentence, the single-backtick code spans at parenthesis depth zero: each one's whole text
  is a box name. A span inside parentheses (issue-wave's `gfx1151`) is a description, not a box.

- the code restatements in ``CODE_COPIES`` (#937: elite's join had to edit five copies by hand, and
  ``fleet-peers.py``'s went stale): each is ONE line of its file, matched whole by its pattern (a
  trailing blank run allowed), and held to one ``<NAME> = "<words>"`` line of ``ROSTER_SOURCE`` read
  as the roster is (``DEFAULT_BOXES``, ``DEFAULT_SLOTS``, ``GPU_TOKENS_DEFAULT``). A file that is
  absent carries no obligation: a copy that is gone cannot disagree. Every line that DECLARES the
  name -- the copy's ``decl`` pattern, a looser one: any assignment to it, whatever follows -- is
  counted first, and anything but exactly one declaration, matched whole by the shape, is a
  refusal, so a later reassignment the shape does not read never stands behind an agreeing first
  one. ``DEFAULT_PEERS`` names each peer once, as ``fleet-peers.py`` requires; a repeat is refused.

What it deliberately does not read: any other mention of a box, in these files or elsewhere;
the hostname maps; ``preflight.py``'s ``WIDENED`` (its own fixture holds it to ``DEFAULT_SLOTS``);
a site's ``FLEET_BOXES``; ``-wsl`` aliases; Markdown block structure (a fence or a comment inside the
sentence is read as text). A sentence this reader cannot walk -- an unclosed code span or
parenthesis, a stray ``)`` -- is refused rather than read loosely. Names compare as sets: order and
repetition are each copy's own.
"""

import re
from dataclasses import dataclass

from ludics.checkprompts.bytes_view import WS, WS_CLASS, records, ws_split
from ludics.checkprompts.tree import Report, Tree

ROSTER_SOURCE = "lib/ludics/fleetworker/config.py"
ROSTER_LINE = re.compile(r'DEFAULT_BOXES = "([^"\\]*)"' + WS_CLASS + "*")
_W = WS_CLASS + "+"


@dataclass(frozen=True)
class RosterList:
    file: str
    label: str
    anchor: re.Pattern[str]
    shown: str  # the anchor as a refusal names it


_BOX_NAME = re.compile(_W.join(("box", "name", "is", "exactly", "one", "of")))

ROSTER_LISTS = (
    RosterList(
        "issue-planning/SKILL.md",
        "the box-name sentence",
        _BOX_NAME,
        "box name is exactly one of",
    ),
    RosterList(
        "routines/daily-issue-planning/SKILL.md",
        "the box-name sentence",
        _BOX_NAME,
        "box name is exactly one of",
    ),
    RosterList(
        "issue-wave/SKILL.md",
        "the fleet bullet",
        re.compile(r"^- \*\*The fleet\*\*:", re.M),
        "- **The fleet**:",
    ),
)


def one_line(text: str, pattern: re.Pattern[str]) -> str | None:
    """The group of the one line ``pattern`` matches whole, or None when not exactly one does."""
    found = [m.group(1) for line in records(text) if (m := pattern.fullmatch(line)) is not None]
    return found[0] if len(found) == 1 else None


def words_of(value: str | None) -> list[str] | None:
    """A value's blank-separated words, or None when there is no value or it has no word."""
    if value is None:
        return None
    words = [w for w in ws_split(value) if w]
    return words or None


def config_value(text: str, name: str) -> list[str] | None:
    """The words of the one ``<name> = "..."`` line at column zero (a plain double-quoted literal),
    or None when there is not exactly one such line or its value is empty."""
    return words_of(one_line(text, re.compile(re.escape(name) + r' = "([^"\\]*)"' + WS_CLASS + "*")))


def roster_of(text: str) -> list[str] | None:
    """The boxes of the one ``DEFAULT_BOXES = "..."`` line, or None when there is not exactly one
    such line or its value names no box."""
    return words_of(one_line(text, ROSTER_LINE))


@dataclass(frozen=True)
class CodeCopy:
    file: str
    label: str
    source: str  # the ROSTER_SOURCE constant it restates
    line: re.Pattern[str]  # one group: the value
    decl: re.Pattern[str]  # any line that assigns the name, matched at its start
    peers: bool = False  # the value is a Python list of single-quoted names, not blank-separated words


_SPEC = r"([A-Za-z0-9.=-]+(?: [A-Za-z0-9.=-]+)*)"
_DEFAULTED = r'="\$\{{{var}-\$\(\[ "\$DEFAULT_ROSTER" = 0 \] \|\| echo ' + _SPEC + r'\)\}}"'
_TAIL = WS_CLASS + "*"


def _shell_decl(name: str) -> re.Pattern[str]:
    return re.compile(r"[ \t]*(?:(?:local|export|readonly|declare(?:[ \t]+-[A-Za-z]+)*)[ \t]+)?" + name + r"(?:\+)?=")

CODE_COPIES = (
    CodeCopy(
        "issue-wave/scripts/fleet-worker.sh",
        "fleet-worker.sh's DEFAULT_BOXES",
        "DEFAULT_BOXES",
        re.compile(r'DEFAULT_BOXES="([^"\\$`]*)"' + _TAIL),
        _shell_decl("DEFAULT_BOXES"),
    ),
    CodeCopy(
        "issue-wave/scripts/fleet-worker.sh",
        "fleet-worker.sh's SLOTS default",
        "DEFAULT_SLOTS",
        re.compile("SLOTS" + _DEFAULTED.format(var="FLEET_BOX_CORRECTNESS_SLOTS") + _TAIL),
        _shell_decl("SLOTS"),
    ),
    CodeCopy(
        "issue-wave/scripts/fleet-worker.sh",
        "fleet-worker.sh's GPU_TOKENS default",
        "GPU_TOKENS_DEFAULT",
        re.compile("GPU_TOKENS" + _DEFAULTED.format(var="FLEET_BOX_GPU_TOKENS") + _TAIL),
        _shell_decl("GPU_TOKENS"),
    ),
    CodeCopy(
        "scripts/install-linux.sh",
        "install-linux.sh's site_boxes",
        "DEFAULT_BOXES",
        re.compile(r"[ \t]*local site_boxes='([^'\\]*)'" + _TAIL),
        _shell_decl("site_boxes"),
    ),
    CodeCopy(
        "scripts/fleet-peers.py",
        "fleet-peers.py's DEFAULT_PEERS",
        "DEFAULT_BOXES",
        re.compile(r"DEFAULT_PEERS = \[('[A-Za-z0-9.-]+'(?:, '[A-Za-z0-9.-]+')*)\]" + _TAIL),
        re.compile(r"[ \t]*(?:global[ \t]+)?DEFAULT_PEERS\b(?:[ \t]*:[^=\n]*)?[ \t]*(?:[-+*|&]|\|\|)?=(?!=)"),
        peers=True,
    ),
)


def copy_value(text: str, copy: CodeCopy) -> list[str] | str:
    """The copy's words, or why it cannot be read: not exactly one declaration, a declaration this
    shape does not read, or (DEFAULT_PEERS) a peer named twice."""
    declared = sum(1 for line in records(text) if copy.decl.match(line))
    if declared != 1:
        return f"declares it {declared} times; this check reads exactly one declaration"
    value = one_line(text, copy.line)
    if value is not None and copy.peers:
        names = [name.strip("'") for name in value.split(", ")]
        repeated = sorted({n for n in names if names.count(n) > 1})
        if repeated:
            return f"names {', '.join(repeated)} twice, which fleet-peers.py refuses"
        value = " ".join(names)
    words = words_of(value)
    return "its one declaration is not in the shape this check reads" if words is None else words


def _blank_line_at(text: str, i: int) -> bool:
    """Whether the LF at ``i`` ends a paragraph: only blanks stand between it and the next LF (or
    the end of the text)."""
    j = i + 1
    while j < len(text) and text[j] != "\n":
        if text[j] not in WS:
            return False
        j += 1
    return True


def stated_boxes(text: str, start: int) -> list[str] | str:
    """The code spans at parenthesis depth zero in the sentence that runs from ``start``, or the
    reason the sentence cannot be read."""
    names: list[str] = []
    depth = 0
    code = -1  # where the open code span's text starts, or -1 outside one
    i = start
    while i < len(text):
        c = text[i]
        if c == "\n" and _blank_line_at(text, i):
            break
        if code >= 0:
            if c == "`":
                if depth == 0:
                    names.append(text[code:i])
                code = -1
        elif c == "`":
            code = i + 1
        elif c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                return "a ')' with no '(' before it"
            depth -= 1
        elif c == "." and depth == 0 and (i + 1 == len(text) or text[i + 1] in WS):
            break
        i += 1
    if code >= 0:
        return "a code span that never closes"
    if depth:
        return "a '(' that never closes"
    return names


def check_roster(report: Report, tree: Tree) -> None:
    # A root without the worker's configuration has no default roster, so it carries no obligation.
    if not tree.is_file(ROSTER_SOURCE):
        return
    roster = roster_of(tree.read(ROSTER_SOURCE) or "")
    if roster is None:
        report.ko(ROSTER_SOURCE, 'has no one line DEFAULT_BOXES = "<boxes>" to read the roster from')
        return
    want = set(roster)
    shown = " ".join(roster)
    bad = False
    for lst in ROSTER_LISTS:
        text = tree.read(lst.file) if tree.is_file(lst.file) else None
        if text is None:
            report.ko(lst.file, f"is missing; it states the fleet roster in {lst.label}")
            bad = True
            continue
        hits = list(lst.anchor.finditer(text))
        if len(hits) != 1:
            how = "has no" if not hits else f"has {len(hits)} of"
            report.ko(lst.file, f"{how} '{lst.shown}' to read {lst.label} from (#853)")
            bad = True
            continue
        stated = stated_boxes(text, hits[0].end())
        if isinstance(stated, str):
            report.ko(lst.file, f"{lst.label} cannot be read: {stated}")
            bad = True
            continue
        got = set(stated)
        for box in sorted(got - want):
            report.ko(
                lst.file, f"{lst.label} names `{box}`, which {ROSTER_SOURCE}'s DEFAULT_BOXES ({shown}) does not"
            )
            bad = True
        for box in sorted(want - got):
            report.ko(lst.file, f"{lst.label} leaves out `{box}`, which {ROSTER_SOURCE}'s DEFAULT_BOXES lists")
            bad = True
    if not bad:
        report.ok(f"the planners' box-name lists and issue-wave's fleet list name DEFAULT_BOXES: {shown}")
    check_code_copies(report, tree)


def check_code_copies(report: Report, tree: Tree) -> None:
    source = tree.read(ROSTER_SOURCE) or ""
    held: list[str] = []
    bad = False
    for copy in CODE_COPIES:
        text = tree.read(copy.file) if tree.is_file(copy.file) else None
        if text is None:
            continue
        want = config_value(source, copy.source)
        if want is None:
            report.ko(ROSTER_SOURCE, f'has no one line {copy.source} = "<words>" for {copy.label} to restate (#937)')
            bad = True
            continue
        got = copy_value(text, copy)
        if isinstance(got, str):
            report.ko(copy.file, f"has no one line of {copy.label} in the shape this check reads: {got} (#937)")
            bad = True
            continue
        for word in sorted(set(got) - set(want)):
            report.ko(copy.file, f"{copy.label} has `{word}`, which {ROSTER_SOURCE}'s {copy.source} does not")
            bad = True
        for word in sorted(set(want) - set(got)):
            report.ko(copy.file, f"{copy.label} leaves out `{word}`, which {ROSTER_SOURCE}'s {copy.source} has")
            bad = True
        held.append(copy.label)
    if held and not bad:
        report.ok(f"the roster's code copies agree with {ROSTER_SOURCE}: " + ", ".join(held))

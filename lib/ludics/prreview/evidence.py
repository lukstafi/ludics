"""The EVIDENCE a PR owes at its merge (ludics#1966): the posted lines, and what holds the merge.

A comparison that ends after the clearing confirm had no gate: its finding stood on the PR and the PR
merged (lukstafi/ocannl-staging#3038). A run only some box can make (a GPU backend's tests of the code
a PR changes) was owed by nobody's list. Both are evidence with a name, owed until the PR carries a
result at the head being merged and an answer to every finding there. This module holds the grammar and
the rule and reads nothing itself: merge.py and fleetworker/wavereview.py bring the comments.

WHAT IS OWED, by name:
  - what an ``owes`` line on the PR declares. ``wave review`` writes the task record's names
    (``wave prep --evidence <name>``) under the at-open checkpoint's heading; anyone may post another;
  - what the project's ``.github/ship-pr-merge-build`` names for a path the PR changes (mergebuild.py's
    THE EVIDENCE LIST). The project's names live there, none here;
  - any name a ``finding`` line gives, declared or not, at whatever head.

THE LINES, a closed grammar, one fact a line:

    ship-pr-evidence: owes <name>
    ship-pr-evidence: clean <name> head=<sha40> run=<run>
    ship-pr-evidence: finding <name> head=<sha40> run=<run>
    ship-pr-evidence: answered <name> run=<run>

``<name>`` is NAME; ``<sha40>`` the head the result counts for, 40 lowercase hex digits; ``<run>`` one
word of RUN's alphabet naming the run (a box and directory, a record id). A run that cannot be made is
a ``finding`` whose ``run=`` names what says so.

THE HOLD at the gated head, for each owed name, released only when both hold:
  - a ``clean`` or ``finding`` line names that head. A push makes a new head: the result is run again
    or, under the brief's *Which green counts*, restated for it;
  - every ``finding`` at that head is answered: an ``answered`` line of the same name and run comes
    after the FIRST ``finding`` of that name and run. So an answer never covers a run its author had
    not seen, a finding restated for a new head stays answered, and a later ``clean`` at the same head
    hides nothing.
No ``--over-...`` option of ``merge`` releases it: the recorded answer is the way through.

THE BOUNDARY, a fail-closed allowlist. Read: the PR's issue comments, in the order GitHub lists them
(creation). Of each, only THE BLOCK: the unbroken run of evidence lines that starts at its first
non-blank line or, in a checkpoint post with a readable heading (checkpoint.py), right below it. An
evidence line is one that starts ``ship-pr-evidence:`` once leading blanks and the Markdown marks
``` ` * - ``` are dropped; one that is not whole one of the four forms (trailing blanks aside) is
MALFORMED and holds the merge, naming its comment, until that comment is edited. ``answered`` counts
only in a comment whose last non-blank line is the wave coordinator's footer (``pr-review.sh comment
--coordinator``, ``wave review``); elsewhere it is passed over, and the finding still holds.
Not read: a line below the block or in a quote, PR bodies, reviews and inline comments; who posted
(checkpoint.py's boundary: a guard against forgetting, not against forging); whether the run exists,
what it covered, or whether a restated result was entitled to carry. Not covered: evidence nobody
declared, listed or posted, web merges and direct pushes.
"""

import re
import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from ludics.prreview.checkpoint import post_of
from ludics.prreview.comment import FOOTER_OPENING

PREFIX = "ship-pr-evidence:"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
RUN = re.compile(r"[A-Za-z0-9_.:/+~-]{1,300}")
_LINE = re.compile(
    rf"{PREFIX} (?:(owes) ({NAME.pattern})"
    rf"|(clean|finding) ({NAME.pattern}) head=([0-9a-f]{{40}}) run=({RUN.pattern})"
    rf"|(answered) ({NAME.pattern}) run=({RUN.pattern}))"
)
_MARKS = " \t`*-"


@dataclass(frozen=True)
class Event:
    kind: str  # owes, clean, finding or answered
    name: str
    url: str  # the comment that carries it
    head: str = ""  # clean and finding
    run: str = ""  # all but owes


@dataclass(frozen=True)
class Malformed:
    url: str
    line: str


@dataclass(frozen=True)
class Hold:
    """One owed name that holds the gated head: its unanswered findings there, or none for a name with
    no result there, with the head its newest result names ("" without one)."""

    name: str
    findings: tuple[Event, ...] = ()
    elsewhere: str = ""


def names_problem(value: object) -> str | None:
    """Why ``value`` is no list of evidence names a task record may declare, or None."""
    names = cast(list[object], value) if isinstance(value, list) else []
    if not names or not all(isinstance(name, str) and NAME.fullmatch(name) for name in names) or len(set(names)) != len(names):
        return f"evidence is a nonempty list of distinct names, each {NAME.pattern}"
    return None


def owes_line(name: str) -> str:
    return f"{PREFIX} owes {name}"


def answered_line(name: str, run: str) -> str:
    return f"{PREFIX} answered {name} run={run}"


def result_line(name: str, head: str) -> str:
    """The line a refusal asks for, the run and the word left to the poster."""
    return f"{PREFIX} clean|finding {name} head={head} run=<box>:<run dir>"


def _block(url: str, body: str) -> list[str]:
    lines = [line.rstrip() for line in body.split("\n")]
    start = next((i for i, line in enumerate(lines) if line), len(lines))
    post = post_of(url, body)
    if post is not None and post.kind:  # a heading that does not read holds the merge itself (checkpoint.py)
        start += 1
    end = start
    while end < len(lines) and lines[end].lstrip(_MARKS).startswith(PREFIX):
        end += 1
    return lines[start:end]


def _coordinators(body: str) -> bool:
    last = next((line.strip() for line in reversed(body.split("\n")) if line.strip()), "")
    return last.startswith(f"{FOOTER_OPENING}, ") and last.endswith(")")


def read(comments: Iterable[tuple[str, str]]) -> tuple[list[Event], list[Malformed]]:
    """The evidence lines of the PR's ``(url, body)`` comments, in order (THE BOUNDARY)."""
    events: list[Event] = []
    malformed: list[Malformed] = []
    for url, body in comments:
        for line in _block(url, body):
            found = _LINE.fullmatch(line)
            if found is None:
                malformed.append(Malformed(url, line))
            elif found.group(1):
                events.append(Event("owes", found.group(2), url))
            elif found.group(3):
                events.append(Event(found.group(3), found.group(4), url, found.group(5), found.group(6)))
            elif _coordinators(body):
                events.append(Event("answered", found.group(8), url, run=found.group(9)))
    return events, malformed


def unanswered(events: Sequence[Event], head: str) -> list[Event]:
    """The findings at ``head`` nobody answered, one a name and run, oldest first."""
    seen: set[tuple[str, str]] = set()
    answered: set[tuple[str, str]] = set()
    for event in events:
        key = (event.name, event.run)
        if event.kind == "finding":
            seen.add(key)
        elif event.kind == "answered" and key in seen:
            answered.add(key)
    open_ones: dict[tuple[str, str], Event] = {}
    for event in events:
        key = (event.name, event.run)
        if event.kind == "finding" and event.head == head and key not in answered:
            open_ones.setdefault(key, event)
    return list(open_ones.values())


def holds_of(events: Sequence[Event], selected: Iterable[str], head: str) -> list[Hold]:
    """THE HOLD: every owed name that holds ``head``; ``selected`` is what the project's list owes."""
    owed = dict.fromkeys([*(e.name for e in events if e.kind in ("owes", "finding")), *selected])
    findings = unanswered(events, head)
    held: list[Hold] = []
    for name in owed:
        results = [e for e in events if e.name == name and e.kind in ("clean", "finding")]
        mine = tuple(e for e in findings if e.name == name)
        if mine or not any(e.head == head for e in results):
            held.append(Hold(name, mine, "" if mine or not results else results[-1].head))
    return held


def said(hold: Hold, whats: Mapping[str, str], head: str) -> str:
    """One hold as the refusal names it."""
    if hold.findings:
        where = "; ".join(f"run {e.run} ({e.url})" for e in hold.findings)
        return f"`{hold.name}` ended with a finding nobody has answered: {where}"
    what = f" (the project's list: {shlex.quote(whats[hold.name])})" if hold.name in whats else ""
    stale = f", its newest is for {hold.elsewhere[:8]}" if hold.elsewhere else ""
    return f"`{hold.name}`{what} has no result for {head[:8]}{stale}"

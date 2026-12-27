"""What a change to ``prreview/state.py`` changes, and that it changes nothing else (ludics#2193).

A verdict here lets a head merge, so a change to one arm of ``status_state`` has to show the readings
it moves and that no other moved. This reads every combination of the axes below (a Code Review row
and its state record, a 👍, a 👀, a review, a word, the push, a request pending in the watch) through
the ``status_state`` of the tree it runs from, one line each; two such files, the base's and the
head's, are then compared::

    scripts/run-against-base.sh --command --also lib/ludics/tests/stategrid.py -- \\
      scripts/py -m ludics.tests.stategrid read /abs/base.grid
    scripts/py -m ludics.tests.stategrid read /abs/head.grid
    scripts/py -m ludics.tests.stategrid compare /abs/base.grid /abs/head.grid

``compare`` prints, for each row and pair of states, how many combinations moved and, for every axis
on which only some values did, which. It exits 0 when no reading moved, 1 when some did, and 2 when
the two files are not the same grid.

BOUNDARY: a reading is the whole of ``State`` (token, age, mergeability, detail, head), its times
written as seconds before the grid's own clock. What no axis has is not read: two summaries, a
comment naming no commit, an initialization failure, a read that fails (but the push's), an earlier poll's push. ``nudge_read`` and ``watch`` are not run. A change to an arm that reads
one of those adds its axis, or shows it in a case of its own. The fixtures are ``test_prreview_readers``'s of the
same tree, so a base that lacks one fails loudly."""

import calendar
import collections
import contextlib
import io
import itertools
import json
import re
import sys
import time
from collections.abc import Iterator, Sequence

from ludics.prreview import state
from ludics.prreview.core import Json
from ludics.tests import test_prreview_readers as t

type Combination = tuple[str, ...]
type Readings = dict[Combination, str]

AXES = ("row", "👍", "👀", "review", "word", "push", "pending above")
OTHER = "b" * 40
PUSHED = 500
_DONE, _FAILED, _RUNNING = "✅ **Completed**", "⚠️ **Failed**", "🔄 **Running**"
_CLEAN: dict[str, Json] = {"has_any_findings": False, "has_unresolved_findings": False}
_FOUND: dict[str, Json] = {"has_any_findings": True, "has_unresolved_findings": True}
_NULL: dict[str, Json] = {"has_any_findings": None, "has_unresolved_findings": None}

# The row's status cell, the commit it names, and its state record's findings (None: no record).
ROWS: dict[str, tuple[str, str, dict[str, Json] | None] | None] = {
    "none": None,
    "completed, no record": (_DONE, t.HEAD, None),
    "completed, clean": (_DONE, t.HEAD, _CLEAN),
    "completed, unresolved": (_DONE, t.HEAD, _FOUND),
    "completed, null": (_DONE, t.HEAD, _NULL),
    "completed, unresolved null": (_DONE, t.HEAD, {**_NULL, "has_any_findings": False}),
    "completed, no commit": (_DONE, "", _NULL),
    "completed, no commit, no record": (_DONE, "", None),
    "completed, another head": (_DONE, OTHER, _FOUND),
    "failed, no record": (_FAILED, t.HEAD, None),
    "failed": (_FAILED, t.HEAD, _NULL),
    "failed, another head": (_FAILED, OTHER, None),
    "running": (_RUNNING, t.HEAD, _NULL),
}
_STATUS = {_DONE: "completed", _FAILED: "failed", _RUNNING: "running"}
# Seconds ago, around the row's 100, the push's 500 and the stall's 2400.
THUMBS = ("none", "900", "700", "600", "500", "400", "50")
EYES = ("none", "5000", "1000", "800", "650", "450", "120", "50")
REVIEWS = {
    "none": (), "head 150": ((t.HEAD, 150),), "other 950": ((OTHER, 950),), "other 620": ((OTHER, 620),),
    "other 500": ((OTHER, 500),), "other 60": ((OTHER, 60),),
    "head 150, other 120": ((t.HEAD, 150), (OTHER, 120)),
}
# A verdict is the head's, and so is a comment of findings; an "other verdict" is stamped with another
# commit. Two words are two comments, in the feed's order; "findings 300 edited 60" is one, made and edited.
WORDS = (
    "none", "request 550", "request 300", "request 40", "verdict 200", "verdict 150", "verdict 120", "verdict 60",
    "other verdict 550", "other verdict 300", "findings 150", "verdict 200, findings 150",
    "findings 150, verdict 150", "verdict 150, findings 150", "findings 150, verdict 120",
    "verdict 200, findings 300 edited 60",
)
_SAID = {
    "verdict": ("Didn't find any major issues.", t.HEAD), "other verdict": ("Didn't find any major issues.", OTHER),
    "findings": ("two issues.", t.HEAD),
}
PUSHES = ("read", "unread")
PENDING = ("-", "8")


def _summary(row: tuple[str, str, dict[str, Json] | None]) -> Json:
    status, sha, findings = row
    record = "" if findings is None else "<!-- codex-review-state:v1 " + json.dumps(
        {"code_review": {"commit_sha": sha or None, "status": _STATUS[status], **findings}}) + " -->\n"
    return t.comment(5, t.iso(100), (
        f"<!-- codex-pull-request-review-summary -->\n{record}| Review | Status | Commit | Trigger |\n"
        f'| 📝 **Code Review** | {status} <relative-time datetime="{t.iso(100)}">x</relative-time>'
        f" | {f'`{sha[:7]}`' if sha else '—'} | New commits |"))


def _reading(row: str, thumb: str, eyes: str, review: str, word: str, push: str, pending: str) -> str:
    comments: list[Json] = []
    for at, one in enumerate(word.split(", "), 9):
        made, _, edited = one.partition(" edited ")
        kind, _, ago = made.rpartition(" ")
        if kind == "request":
            comments.append(t.comment(at, t.iso(int(ago)), "@codex review", login="me"))
        elif kind:
            said, sha = _SAID[kind]
            comments.append({**t.comment(at, t.iso(int(ago)), (
                f"Codex Review: {said}\n\n**Reviewed commit:** `{sha[:10]}`")),
                **({"updated_at": t.iso(int(edited))} if edited else {})})
    summary = ROWS[row]
    if summary is not None:
        comments.append(_summary(summary))
    gh = t.feeds(
        reactions=[t.reaction(content, t.iso(int(at)))
                   for content, at in (("+1", thumb), ("eyes", eyes)) if at != "none"],
        comments=comments, reviews=[t.review(5 + i, sha, t.iso(ago)) for i, (sha, ago) in enumerate(REVIEWS[review])],
        head_at=t.iso(PUSHED), pushed_at=t.iso(PUSHED) if push == "read" else "yesterday", created=t.iso(9000))
    with contextlib.redirect_stderr(io.StringIO()):
        got = state.status_state(t.ctx(gh, None if pending == "-" else int(pending)), "7")
    return _ISO.sub(_ago, f"{got.tok}|{got.age}|{got.merge}|{got.head}|{got.detail}")


_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def _ago(stamp: re.Match[str]) -> str:
    return f"<{t.NOW - calendar.timegm(time.strptime(stamp[0], '%Y-%m-%dT%H:%M:%SZ'))}s ago>"


def readings(rows: Sequence[str] = tuple(ROWS)) -> Iterator[tuple[Combination, str]]:
    for combination in itertools.product(rows, THUMBS, EYES, REVIEWS, WORDS, PUSHES, PENDING):
        yield combination, _reading(*combination)


def compare(base: Readings, head: Readings) -> list[str]:
    """The lines ``compare`` prints. The two must be of one grid."""
    if not base or base.keys() != head.keys():
        raise ValueError(f"not the same grid: {len(base)} combinations and {len(head)}")
    moved: dict[tuple[str, str], list[Combination]] = collections.defaultdict(list)
    for combination, was in base.items():
        now = head[combination]
        if was != now:
            old, new = was.partition("|")[0], now.partition("|")[0]
            moved[(combination[0], f"{old}->{new}" if old != new else f"{old}, in its detail")].append(combination)
    lines = [f"{len(base)} combinations; {sum(map(len, moved.values()))} moved"]
    for (row, how), where in sorted(moved.items()):
        lines.append(f"{len(where)}  {row}: {how}")
        for axis, name in list(enumerate(AXES))[1:]:
            every = list(dict.fromkeys(c[axis] for c in base))
            here = {c[axis] for c in where}
            if len(here) < len(every):
                lines.append(f"      {name}: {', '.join(v for v in every if v in here)}")
        lines.append(f"      e.g. {' / '.join(where[0][1:])}: {head[where[0]]}")
    return lines


def _load(path: str) -> Readings:
    with open(path, encoding="utf-8") as fh:
        return {tuple(key): value for key, value in map(json.loads, fh)}


def main(args: Sequence[str]) -> int:
    match args:
        case ["read", path]:
            with open(path, "w", encoding="utf-8") as fh:
                for reading in readings():
                    fh.write(json.dumps(reading, ensure_ascii=False) + "\n")
            return 0
        case ["compare", base, head]:
            try:
                lines = compare(_load(base), _load(head))
            except ValueError as e:
                print(f"stategrid: {e}", file=sys.stderr)
                return 2
            print("\n".join(lines))
            return int(len(lines) > 1)
        case _:
            print("usage: stategrid read FILE | stategrid compare BASE HEAD", file=sys.stderr)
            return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

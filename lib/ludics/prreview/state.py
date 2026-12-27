"""The reviewer's state as `status` and every `watch` exit report it.

Ported from pr-review.sh's ``status_state`` (the state machine over the reactions, the reviews,
the comments and the head), ``status_line`` and ``conflict_note`` (its rendering), the open-thread
check an approval passes through (``threads_walk``, ``unresolved_threads``, ``threads_named``,
``approval_gate``, ``gated_state``) and ``review_rounds``/``count_token``. The shell's comments on
each carry the incidents behind every comparison; the order of the reads and of the arms below is
theirs, and it is load-bearing (the head is read AFTER the feeds; the comments BEFORE the reviews).

A state line was ``token|age|mergeability|detail``. Here it is ``State``; ``detail`` keeps the
shell's string, with the leading ``|`` fields the ``failed``, ``nudged`` and ``unresolved`` tokens
carry.

HOW THE STATE IS READ (moved here from ship-pr's *Converge and merge*, ludics#1480, which keeps
each state's meaning in brief and what to do on it):

- The approval is the Codex app's 👍 on the PR, not a review state. A round WITH findings posts
  ``COMMENTED`` reviews (one per inline comment, plus a summary) and no reaction; a clean round
  posts no review, only the reaction. A 👍 carries no commit, and the app takes it down only when
  it raises the 👀 for the next head, so it is matched to the head through the summary comment,
  whose newest Code Review row names the commit the app last took up: a 👍 under a row naming
  another commit is a previous head's, whatever that row's status, and the head reads ``expected``
  (ludics-lite#418). A row naming the head gives it the 👍 only when it says the round completed
  (``_row_gives_thumb``, ludics#2101): a run that failed or is still going on this head can leave
  an earlier head's 👍 up. Under any other row, and where no row is read, a clock stands in, and
  only as a clock can prove: the 👍 approves when it is later than the head's push (``_push``, ludics#2034). One from before the push, or from its
  own second, is no approval, and neither is any 👍 while the push does not read: the state goes on
  without it, and the ``expected`` line names the unread push. Whatever its time, it approves no head
  whose own state record has ``has_unresolved_findings: true`` (ludics#2193): the record names the
  commit, and a clean round rewrites it before the app puts up the 👍. Residual, stated: an earlier
  head's 👍 that lands after the push, with no such record, reads as this head's.
- A no-findings verdict comment from the reviewer ("Didn't find any major issues") stamped with
  the head (its ``Reviewed commit:`` footer) approves the head without a 👍 or a Completed row, and
  not over a record of unresolved findings on it either, nor over findings on it since: a review of
  it (ludics#2232) or a comment stamped with it (ludics#2272). It can be an earlier round's on that head.
- Findings on the head are a review of it or a comment of findings stamped with it, alike, and
  ``_head_findings_at`` dates the newest (ludics#2272). What the reviewer says later of another commit
  does not hide them: with nothing newer about the head and no newer 👀, it reads ``idle``. They
  outrank an older 👍, and a rerun's 👀 newer than both is in flight over that 👍 too
  (``_rerun_in_flight``).
- The app does not always put the 👍 up (ludics-lite#439), so a clean round is also read off the
  summary's newest Code Review row in exactly the ``✅ **Completed**`` shape, naming the head,
  newer than the 👀, with the reviewer silent since that 👀 (a findings round submits its review
  seconds before the row flips, hence "nothing since the 👀"); any other row shape, or no 👀 to
  bound the round, reads as it did without the row. A row whose state record has
  ``has_any_findings`` and ``has_unresolved_findings`` both null, with nothing from the reviewer
  about the head (ludics#1387), gives no approval: that run ended without a verdict, and it goes
  to the failed-run checks the Failed row does (the arms after them decide what it reads). Nor does
  one whose record has ``has_unresolved_findings`` true (ludics#2174: its review may not have
  reached the feed) or null whatever else it has (ludics#2193): ``_row_gives_thumb`` is the one test. A
  clean round can leave neither 👍 nor 👀
  (ludics-lite#702): then the summary's hidden ``<!-- codex-review-state:v1 {...} -->`` record
  decides, read whole and fail-closed on any other shape. It approves when its ``code_review``
  names the head's full SHA, is ``completed`` with ``has_unresolved_findings: false``, and agrees
  with the Completed row, which dates it (the comment's edit time moves with any edit). Reviewer
  activity after that time outranks it (a 👀, or the reviewer's last word), and so does any
  finding about this head, whenever posted. Other people's ordinary comments do not; a review
  request a ``watch`` holds pending (above its comment watermark, ``_after_nudge``) does.
- A 👀 is a LEVEL the app does not reliably take back (#364: three 15-minute windows read
  "reviewing" over a PR nothing was reading), so it counts as in flight only while newer than the
  reviewer's last word, never judged against the head commit (#358: a 👀 raised just before a
  push is a genuinely running round). Whether the reviewer has SEEN the head is a SHA equality on
  each review's ``commit_id``, never a time comparison. A Running Code Review row on the head,
  newer than the reviewer's last word and any 👀, is ``reviewing`` aged from the row
  (ludics-lite#586); only the newest summary's newest row is read, so a Running row the reviewer
  has written past holds no 👍 back (ludics-lite#752). A 👀 old enough to read stalled but older
  than the head's arrival reads as the head's pickup (``reviewing``, aged from the arrival) while
  the head is younger than the pickup margin (knobs.py), and ``stalled`` after it; a 👀 younger
  than the stall threshold is ``reviewing`` either way.
- ``unresolved`` (ludics-lite#289): any approval above (a 👍, a verdict, a Completed row or
  record) over open review threads, whatever head they cite. On PR #277's round 6 the 👍 landed on
  a base-merge commit above two findings the merge had not touched. ``status``, and ``watch`` when an approval ends its wait, read every thread (GraphQL,
  paged to the end) before reporting the 👍; ``merge`` refuses while any is open, with no flag
  past it. Whether the head changed a finding's lines is not checked: an outdated thread or a
  human's counts. A thread read that fails is ``unknown``. The ``review threads:`` line
  (ludics-lite#587) counts open threads by the head they were written on; one whose origin does
  not read counts as an earlier head's, and ``UNREAD`` is never "none open". It costs one walk per
  ``status`` and per ``watch`` exit, shared with the approval check.
- ``failed``: the reviewer's own clone is behind (lukstafi/ocannl-staging#677: "Provided git ref
  <sha> does not exist" for a ref the PR and ``git ls-remote`` both served, on two heads; the
  third reviewed after one nudge). It ranks below the 👍 and below a 👀 raised after it, above
  ``idle`` and ``expected``. A failure naming a replaced head, or a "Something went wrong" naming
  no ref, is ``expected``. The connector's "To use Codex here, create an environment for this
  repo" (ludics-lite#421) names no ref and is attributed by the clock: newer than both the head's
  push (``_pushed_at``) and the PR's creation, both read, else ``expected``. The status line gives the nudge and then the new head in order, since no feed records a
  reaction-only success reliably enough to say which is due. A failed attempt is not a round.
- A run the app started and could not finish (ludics-lite#453): the newest row "⚠️ **Failed**" on
  the head, with no review and no 👍 for it, read fail-closed (only that row shape, only on the
  head, no 👍 on the PR but one from before the head arrived, nothing from the reviewer inside the
  run, no request since the row; a review or a comment naming another commit, from before the head
  arrived, is not inside it, ludics#2232). Once a
  request stands on the head, a second Failed row reads ``reviewer's run FAILED AGAIN``. A
  ``✅ **Completed**`` row whose Commit cell is "—" (state record ``commit_sha`` null,
  ocannl-staging#1347, ludics-lite#787) is the same run: it counts only when newer than the head's
  arrival with nothing from the reviewer about the head and no 👍 but such an earlier one, unless the round closed WITH a verdict: a
  "Didn't find any major issues" receipt naming no commit (ludics#815), the reviewer's newest
  word, approves the head current at the request it answers -- the row's trigger, "Manual
  request" or "PR opened" -- and no later head. ``_receipt_binding`` states the exact contract:
  which request binds, every case that leaves the receipt unbound (``expected``), and its stated
  residual (a delayed receipt for an earlier round).
- An empty ``COMMENTED`` review is no completed review unless its own inline-comments endpoint
  holds findings (``feeds.substantive_reviews``), and so no round; another review's comments
  cannot make it substantive, and an unread endpoint is ``unknown``. Plain unstamped setup
  messages are not classified by their prose, with one verbatim exception: the connector's
  environment reply posted INTO a review thread (ludics-lite#472) is not a finding.
- ``CONFLICTS with the base (mergeable_state=dirty)`` rides on every state, and on ``idle``
  replaces "the next move is yours" (ludics-lite#39: rounds 6-12 drew findings and no CI over
  eight pushes after a sibling landed). While GitHub recomputes mergeability after a push
  (``unknown``) the line says "not yet computed" beside the usual advice.
"""

from datetime import datetime, timezone
import json
import os
import re
import shlex
from dataclasses import dataclass, replace
from typing import Literal, assert_never, cast

from ludics.prreview import knobs
from ludics.prreview.checkpoint import post_of
from ludics.prreview.core import Json
from ludics.prreview.clock import (
    ISO_STAMP as _ISO_STAMP,
    age_of,
    age_text,
    fmt_age,
    freshest_age,
    is_stamp,
    newest,
    to_second,
)
from ludics.prreview.pushlog import Push, read_push
from ludics.prreview.threads import (
    OpenThreads,
    Unresolved,
    WalkRejected,
    WalkUnread,
    threads_advice,
    threads_named,
    unresolved_threads,
)
from ludics.prreview.feeds import (
    Ctx,
    Head,
    NotSubstantive,
    ReadFailed,
    feed,
    review_comments,
    state_comments,
    state_head_read,
    state_reviews,
    substantive_reviews,
)
from ludics.prreview.jqsem import (
    JqError,
    alt,
    as_list,
    body_of,
    capture_all,
    capture_first,
    cmp,
    fromdateiso8601,
    ge,
    gt,
    idx,
    jmax,
    jstr,
    login_is,
    lt,
    max_by,
    onig,
    sort_by,
    startswith,
    string,
    sub_once,
    unique,
)
from ludics.prreview.poll import CODEX_ABOUT_OPEN, REVIEWED_COMMIT_RE

type Token = Literal[
    "approved", "unresolved", "reviewing", "stalled", "failed", "expected", "idle", "nudged",
    "unknown",
]


@dataclass(frozen=True)
class State:
    tok: Token
    age: int | None
    merge: str
    detail: str
    # The full SHA of the head a `failed` state is about, "" on any other: the detail has only its
    # seven digits, which name it to a reader and do not identify it.
    head: str = ""

    def line(self) -> str:
        return f"{self.tok}|{age_text(self.age)}|{self.merge}|{self.detail}"


def unknown(merge: str, detail: str) -> State:
    return State("unknown", None, merge, detail)


# --- the patterns (pr-review.sh's "reviewer state" constants) ----------------------------------------

INIT_FAILURE_GIT_RE = (
    r"\A[ \t]*Codex Review:[ \t]*Something went wrong\.[ \t]*Try again later by commenting"
    r"[^\n]{0,4}@codex review"
)
INIT_FAILURE_ENV_RE = (
    r"\A[ \t]*To use Codex here,[ \t]*\[?create an environment for this repo"
    r"(?:\]\([^)[:space:]]*\))?\.?[[:space:]]*\z"
)
_INIT_FAILURE = onig(f"(?:{INIT_FAILURE_GIT_RE})|(?:{INIT_FAILURE_ENV_RE})")
_INIT_FAILURE_ENV = onig(INIT_FAILURE_ENV_RE)
_INIT_FAILURE_REF = onig(r"Provided git ref[^0-9a-f]*(?<s>[0-9a-f]{7,40})")
# The summary comment's Code Review row, in jq's regex dialect: compiled here (onig), and asked for
# verbatim by pr-review-api-contract.sh, which pins the live rows against the gate's own patterns.
# The emoji are literal characters, which both dialects read the same.
SUMMARY_COMPLETED_ROW_RE = (
    '^\\|[^|]*Code Review[^|]*\\| *\u2705 \\*\\*Completed\\*\\* <relative-time datetime="(?<at>[^"]+)">'
    "[^<|]*</relative-time> *\\| *`(?<sha>[0-9a-f]{7,40})` *\\|"
)
# A Failed row's Status cell may close with the app's note after a line break (ludics#931:
# #886's, 2026-11-03, read back from the summary's edit history: `<br/>We couldn\u2019t complete this
# review. Comment `@codex review` to try again.`). Boundary, fail-closed: one `<br/>` and then
# plain text to the cell's end -- no further tag and no pipe; the note's words are not read, so
# a rewording keeps the reading and a note carrying markup does not.
SUMMARY_FAILED_ROW_RE = (
    '^\\|[^|]*Code Review[^|]*\\| *\u26a0\ufe0f \\*\\*Failed\\*\\* <relative-time datetime="(?<at>[^"]+)">'
    "[^<|]*</relative-time>(?:<br/>[^<|]*)? *\\| *`(?<sha>[0-9a-f]{7,40})` *\\|"
)
SUMMARY_ROW_STAMP_RE = 'datetime="(?<at>[^"]+)"[^|]*\\| *`(?<sha>[0-9a-f]{7,40})` *\\|'
# A Completed row whose Commit cell is an em dash (ludics-lite#787): a round the app closed with no
# commit, no review and no 👍 (staging#1347's first round, its state record's commit_sha null).
SUMMARY_COMMITLESS_ROW_RE = (
    '^\\|[^|]*Code Review[^|]*\\| *\u2705 \\*\\*Completed\\*\\* <relative-time datetime="(?<at>[^"]+)">'
    "[^<|]*</relative-time> *\\| *\u2014 *\\|"
)
_SUMMARY_COMPLETED_ROW = onig(SUMMARY_COMPLETED_ROW_RE)
_SUMMARY_COMMITLESS_ROW = onig(SUMMARY_COMMITLESS_ROW_RE)
_SUMMARY_FAILED_ROW = onig(SUMMARY_FAILED_ROW_RE)
_SUMMARY_ROW_STAMP = onig(SUMMARY_ROW_STAMP_RE)
# A Code Review row's last cell, its Review trigger, and the words the gate knows there: "Manual
# request" and "PR opened" each name the request a commit-less receipt answers (_receipt_binding),
# "New commits" a push whose head the row does not record, and "Draft marked ready" a draft made
# ready for review (#847's row, ludics#854), whose moment is the PR's `ready_for_review` timeline
# event, which the gate does not read, so it binds no receipt either (#838).
# pr-review-api-contract.sh asks for every word verbatim and pins every live row's cell against
# the tuple (ludics#825).
SUMMARY_TRIGGER_CELL_RE = r"\|[ \t]*(?<t>[^|]*?)[ \t]*\|[ \t]*$"
REVIEW_TRIGGER_MANUAL = "Manual request"
REVIEW_TRIGGER_OPENED = "PR opened"
REVIEW_TRIGGERS = (REVIEW_TRIGGER_MANUAL, REVIEW_TRIGGER_OPENED, "New commits", "Draft marked ready")
_TRIGGER_CELL = onig(SUMMARY_TRIGGER_CELL_RE)
# A no-findings receipt that names no commit (ludics#815): the reviewer's WHOLE comment body, as a
# fail-closed allowlist of the two shapes seen (ocannl-staging#1424's, 2026-10-26, under the
# receipt marker; and five from 2026-04..06 without it): the optional marker and a blank line, the
# verdict line -- "Codex Review: Didn't find any major issues." and an optional flourish
# (":+1:", "Swish!", "Chef's kiss.") -- a blank line, the connector's "About Codex in GitHub"
# block opened by its exact tag, and nothing after that block's one closing tag but whitespace.
# Nowhere a "Reviewed commit" (a stamped receipt is a verdict for its commit, read elsewhere).
# Not read: the block's prose (the connector's boilerplate, which poll folds the same way).
COMMITLESS_RECEIPT_RE = (
    r"\A(?![\s\S]*[Rr]eviewed commit)(?:<!-- codex-review-receipt:v1 -->\n\n)?"
    r"Codex Review: Didn['’]t find any major issues\.(?: [^\n]{1,80})?\n\n"
    + re.escape(CODEX_ABOUT_OPEN)
    + r"\n(?:(?!</details>|<details)[\s\S])*</details>[ \t\n]*\z"
)
_COMMITLESS_RECEIPT = onig(COMMITLESS_RECEIPT_RE)
_CODE_REVIEW_ROW = onig(r"^\|[^|]*Code Review[^|]*\|")
_RUNNING_ROW = onig(r"^\|[^|]*Code Review[^|]*\|[^|]*Running")
_NO_FINDINGS = onig("[Dd]idn.t find any major issues")
_NUDGE = onig(
    "^@codex review[ \t\r\n]*(_\U0001f916 Addressed by an automated coding agent_)?[ \t\r\n]*$"
)
_REQUEST = onig("@codex[[:space:]]+review", 2)  # re.IGNORECASE
_FRACTION_Z = onig(r"\.[0-9]+Z$")
_TRAILING_Z = onig("Z$")
_SUMMARY_TAG = "codex-pull-request-review-summary"


def instant(at: Json) -> str:
    """``SUMMARY_ROW_INSTANT_DEF``: a row's datetime padded to nine fractional digits, so the
    string order is the time order."""
    s = sub_once(at, _TRAILING_Z, "")
    s = s if "." in s else s + "."
    return (s + "000000000")[:29]


def _push(ctx: Ctx, head: Head, *, again: bool = False) -> Push:
    """When the head was pushed (``pushlog.read_push``, which states what counts), for telling which
    requests and answers are the head's.

    A read that answered is kept for the watch and dropped when a head arrives (``Ctx.pushed``), so a
    head pushed away and back between two polls keeps its first time: that counts more requests as
    the head's, and proves nothing about which head stood since. ``again`` is for the readers that
    need that proof (``_receipt_binding``, a 👍's approval): it asks GitHub whatever is kept, and
    replaces nothing kept. One that did not read stands until the next round."""
    sha = head.sha
    if not again:
        if sha in ctx.pushed:
            return Push(at=ctx.pushed[sha])
        if sha in ctx.snap.pushes:
            return ctx.snap.pushes[sha]
    push = ctx.snap.pushes[sha] = read_push(ctx.session, head.repo, head.branch, sha)
    if push.at and not again:
        ctx.pushed[sha] = push.at
    return push


def _due_push(ctx: Ctx, head: Head) -> Push:
    """The push the head has been due since: the newest, read once every round and never the kept
    one, since a head pushed away and back between two polls is due from its return."""
    return ctx.snap.pushes.get(head.sha) or _push(ctx, head, again=head.sha in ctx.pushed)


def _pushed_at(ctx: Ctx, head: Head, *, again: bool = False) -> str:
    """``_push``'s time, or "" when it does not read. The commit's date never stands in for it."""
    return _push(ctx, head, again=again).at


def _push_unread(head: Head, push: Push) -> str:
    return f"when head {_short(head.sha)} was pushed does not read ({push.why})"


def push_unread(ctx: Ctx, pr: str) -> str:
    """Why the newest push of the PR's head does not read, as the round's own read of it says, or ""
    when it reads."""
    head = state_head_read(ctx, pr)
    push = _due_push(ctx, head)
    return "" if push.at else _push_unread(head, push)


def _not_an_approval(ctx: Ctx, head: Head, plus_at: str) -> str:
    """Why the clock does not make the 👍 at ``plus_at`` the head's approval, or "" when it does: the
    👍 is in a later second than the head's push. A push kept from an earlier round is read again
    before it approves: were the head pushed away and back since, the 👍 may be the other head's."""
    if not is_stamp(plus_at):
        return "the time of the 👍 does not read, so it is no approval"
    kept = head.sha in ctx.pushed
    push = _push(ctx, head)
    if kept and push.at and to_second(plus_at) > push.at:
        push = _push(ctx, head, again=True)
    if not push.at:
        return f"the 👍 at {plus_at} is no approval, since {_push_unread(head, push)}"
    if to_second(plus_at) > push.at:
        return ""
    return f"the 👍 at {plus_at} is not from after head {_short(head.sha)}'s push at {push.at}"


def _before_arrival(at: str, floor: str) -> bool:
    """Is the reviewer's word at ``at`` (a 👍, or one about another commit) an earlier head's: from
    a second before ``floor``, the head's arrival as ``_request_floor`` reads it? A time that does not
    read, or an empty floor, is no proof of it."""
    return is_stamp(at) and to_second(at) < floor


def _no_thumb(plus_at: str, floor: str) -> str:
    """How a failed run's detail says the head has no 👍: ``plus_at`` is "" or ``_before_arrival`` of it."""
    if not plus_at:
        return "no 👍"
    return f"no 👍 for it (the one at {plus_at} is from before the head arrived at {floor})"


def _after_nudge(event: str, nudge: str) -> bool:
    """``review_after_nudge``: no request pending, or the event is newer than it."""
    return not nudge or event > nudge


def _is_summary(item: Json) -> bool:
    return _SUMMARY_TAG in body_of(item)


def _stamp_rows(body: str) -> list[dict[str, str | None] | None]:
    return [
        capture_first(row, _SUMMARY_ROW_STAMP)
        for row in body.split("\n")
        if _CODE_REVIEW_ROW.search(row)
    ]


def _newest_summary(comments: list[Json], reviewer: str) -> Json:
    summaries = [c for c in comments if login_is(c, reviewer) and _is_summary(c)]
    return max_by(summaries, lambda c: alt(idx(c, "updated_at"), idx(c, "created_at")))


def _newest_row(body: str) -> tuple[str, str, str] | None:
    """A summary body's newest Code Review row by its stamp's instant: (the row's line, the commit
    it names, its stamp with the fraction cut). None when the body has no Code Review row, or has
    one whose stamp does not read: then no row can be called the newest."""
    rows: list[tuple[str, dict[str, str | None]]] = []
    for line in body.split("\n"):
        if not _CODE_REVIEW_ROW.search(line):
            continue
        stamp = capture_first(line, _SUMMARY_ROW_STAMP)
        if stamp is None:
            return None
        rows.append((line, stamp))
    best = max_by(rows, lambda r: instant(r[1]["at"]))
    if best is None:
        return None
    return best[0], jstr(best[1]["sha"]), sub_once(best[1]["at"], _FRACTION_Z, "Z")


def _head_running_row(comments: list[Json], rev: str, head_sha: str) -> tuple[bool, str]:
    """The one read of a round in flight off the summary (ludics-lite#586, #752): (a Running row
    could not be read, the stamp of a Running row for this head). Every arm takes its Running
    evidence from here: ``status_state``'s own arm, and the 👍 path and ``nudge_read`` through
    ``_evidence``.

    Boundary, fail-closed: read only the reviewer's NEWEST summary comment (``_newest_summary``'s
    choice, the one ``_done_row`` and ``summary_state`` read), and in it only its newest Code
    Review row (``_newest_row``'s choice). That row counts only when it passes the ``_RUNNING_ROW``
    test, names a prefix of the head's SHA, and its stamp is a GitHub timestamp; it is then this
    head's round, running since that stamp. A row of the newest summary passing the Running test
    whose stamp does not read (or a newest one whose stamp does not read as a GitHub timestamp) is
    the first field: it may be this head's round. Any other row, a newest row that is not Running,
    a row for another head, or no summary is (False, ""): the reactions decide, as before the row
    was read. Not read: older summaries (a Running row there is a round the reviewer has since
    written past, ludics-lite#752), the state record, the row's trigger cell, the comment's own
    timestamps."""
    newest = _newest_summary(comments, rev)
    if newest is None:
        return False, ""
    body = body_of(newest)
    for line in body.split("\n"):
        if _RUNNING_ROW.search(line) and capture_first(line, _SUMMARY_ROW_STAMP) is None:
            return True, ""
    row = _newest_row(body)
    if row is None or not _RUNNING_ROW.search(row[0]):
        return False, ""
    _line, sha, at = row
    if not _ISO_STAMP.fullmatch(at):
        return True, ""
    if not head_sha or not head_sha.startswith(sha):
        return False, ""
    return False, at


@dataclass(frozen=True)
class SummaryState:
    """The ``code_review`` half of the ``codex-review-state:v1`` record on the reviewer's newest
    summary comment: the commit it is about (40 hex), its ``status`` as written ("running",
    "completed", ...), ``has_unresolved_findings`` (None while it runs), and when that state began
    -- the stamp of the same summary's newest Code Review row, which names the same commit
    (Completed at, Running since), with its fraction cut. Never the comment's ``updated_at``:
    any edit of the shared summary (its security-review row) moves that without a new verdict."""

    sha: str
    status: str
    unresolved: bool | None
    at: str


_STATE_MARK = "<!-- codex-review-state:v1 "
_STATE_RECORD = re.compile(r"<!-- codex-review-state:v1 ([^\n]*?) -->")
_FULL_SHA = re.compile(r"[0-9a-f]{40}")


class _Duplicate(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in pairs:
        if k in out:
            raise _Duplicate(k)
        out[k] = v
    return out


def summary_state(comments: list[Json], rev: str) -> SummaryState | None:
    """The newest summary's ``codex-review-state:v1`` record (ludics-lite#702), or None.

    Boundary, as a fail-closed allowlist. Read: only the reviewer's NEWEST summary comment (the
    one ``_done_row`` and ``_head_running_row`` read), and in it only the one hidden record, which must
    occur exactly once, on one line, as ``<!-- codex-review-state:v1 <JSON> -->``. The JSON is
    parsed whole -- never fished for fields -- and must be an object with no duplicate key whose
    ``code_review`` is an object holding ``commit_sha`` (40 lowercase hex), ``status`` (a
    non-empty string) and ``has_unresolved_findings`` (a boolean, or null). The record is dated by
    the summary's newest Code Review row (``_newest_row``'s choice): every Code Review row's stamp
    must read, and the newest must name a prefix of ``commit_sha`` and carry a GitHub timestamp.
    Any other shape, a second record, a record that does not parse, a row that disagrees or does
    not read, or no summary at all is None: no reading, which is what every caller had before the
    record was read. Not read: ``security_review``, ``has_any_findings`` (true on a clean head
    whose earlier heads drew findings, lukstafi/ludics-lite#690), the row's status cell
    (``_done_row`` reads it), the comment's own timestamps, and any key beyond the three -- an
    added key changes nothing here."""
    newest_summary = _newest_summary(comments, rev)
    if newest_summary is None:
        return None
    body = body_of(newest_summary)
    fields = _code_review_record(body)
    if fields is None or "has_unresolved_findings" not in fields:
        return None
    sha = fields.get("commit_sha")
    status = fields.get("status")
    unresolved = fields["has_unresolved_findings"]
    if not (isinstance(sha, str) and _FULL_SHA.fullmatch(sha)):
        return None
    if not (isinstance(status, str) and status):
        return None
    if not (unresolved is None or isinstance(unresolved, bool)):
        return None
    row = _newest_row(body)
    if row is None or not sha.startswith(row[1]):
        return None
    at = row[2]
    if not _ISO_STAMP.fullmatch(at):
        return None
    return SummaryState(sha, status, unresolved, at)


def _code_review_record(body: str) -> dict[str, object] | None:
    """The ``code_review`` object of a summary body's one ``codex-review-state:v1`` record (the
    record ``summary_state`` and ``_commitless_done`` read), or None: no record, a second one, one
    that does not parse whole, a duplicate key, or no ``code_review`` object."""
    if body.count(_STATE_MARK) != 1:
        return None
    m = _STATE_RECORD.search(body)
    if m is None:
        return None
    try:
        record = json.loads(m.group(1), object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError):  # JSONDecodeError and _Duplicate are ValueErrors
        return None
    if not isinstance(record, dict):
        return None
    code = cast(dict[str, object], record).get("code_review")
    if not isinstance(code, dict):
        return None
    return cast(dict[str, object], code)


def _findings_unrecorded(comments: list[Json], rev: str) -> bool:
    """Does the reviewer's newest summary's one state record (``_code_review_record``) carry both
    ``has_any_findings`` and ``has_unresolved_findings``, each null (ludics#1387)? A key that is
    absent, or any other value, is False. Which commit and status the record names, and whether
    its row agrees, is ``summary_state``'s to read; ``status_state`` reads both."""
    newest_summary = _newest_summary(comments, rev)
    if newest_summary is None:
        return False
    fields = _code_review_record(body_of(newest_summary))
    return fields is not None and all(
        k in fields and fields[k] is None for k in ("has_any_findings", "has_unresolved_findings")
    )


def _commitless_done(comments: list[Json], rev: str) -> tuple[str, str]:
    """When the reviewer's newest summary marks its newest Code Review row Completed naming no
    commit (ludics-lite#787): that row's stamp with its fraction cut, and its Review trigger cell
    as written ("" when the row has none); else ("", "").

    Boundary, as a fail-closed allowlist. Read: only the reviewer's NEWEST summary comment, and in
    it every Code Review row, each of which must read either as ``SUMMARY_ROW_STAMP_RE`` (a row
    naming a commit) or as ``SUMMARY_COMMITLESS_ROW_RE``; the newest of them by its stamp's instant
    must be the commit-less one, stamped as a GitHub timestamp, and the summary's one state record
    (``_code_review_record``) must say the same: ``commit_sha`` present and null, ``status``
    "completed". A row that reads neither way, a tie between rows, a record that disagrees or does
    not read, or no summary is ("", ""). The trigger is read only for the commit-less receipt
    (ludics#815), which names the request kind by it. Not read: the record's other keys, the
    comment's own timestamps. Which head the row is about is not in it: ``status_state`` bounds it
    by the head's arrival."""
    newest_summary = _newest_summary(comments, rev)
    if newest_summary is None:
        return "", ""
    body = body_of(newest_summary)
    rows: list[tuple[str, bool, str]] = []
    for line in body.split("\n"):
        if not _CODE_REVIEW_ROW.search(line):
            continue
        stamp = capture_first(line, _SUMMARY_ROW_STAMP)
        bare = capture_first(line, _SUMMARY_COMMITLESS_ROW)
        if stamp is not None:
            rows.append((jstr(stamp["at"]), False, ""))
        elif bare is not None:
            trigger = capture_first(line, _TRIGGER_CELL)
            rows.append((jstr(bare["at"]), True, jstr(alt(trigger["t"] if trigger else None, ""))))
        else:
            return "", ""
    best = max_by(rows, lambda r: instant(r[0]))
    if best is None or not best[1] or sum(instant(r[0]) == instant(best[0]) for r in rows) != 1:
        return "", ""
    at = sub_once(best[0], _FRACTION_Z, "Z")
    if not _ISO_STAMP.fullmatch(at):
        return "", ""
    fields = _code_review_record(body)
    if fields is None or "commit_sha" not in fields or fields["commit_sha"] is not None:
        return "", ""
    if fields.get("status") != "completed":
        return "", ""
    return at, best[2]


def _commitless_receipt(comments: list[Json], rev: str) -> str:
    """When the reviewer's newest word -- its newest comment that is not the summary, by
    ``created_at`` -- is a no-findings receipt naming no commit (``COMMITLESS_RECEIPT_RE``, the whole
    body), that comment's ``created_at``, a GitHub timestamp; else "". An older receipt under a
    newer word of the reviewer's is history, and is not read."""
    words = sort_by(
        [c for c in comments if login_is(c, rev) and not _is_summary(c)],
        lambda c: idx(c, "created_at"),
    )
    if not words or not _COMMITLESS_RECEIPT.search(body_of(words[-1])):
        return ""
    at = idx(words[-1], "created_at")
    return at if isinstance(at, str) and _ISO_STAMP.fullmatch(at) else ""


type ReceiptBinding = Literal["approves", "unbound", ""]


def _receipt_binding(
    ctx: Ctx, comments: list[Json], rev: str, head: Head, receipt_at: str, bare_at: str,
    trigger: str,
) -> tuple[ReceiptBinding, str]:
    """Which head a no-findings receipt naming no commit (ludics#815) is a verdict for: the head
    that was current when the review it answers was REQUESTED, and only that head.

    Boundary, fail-closed. The request is what the summary's newest Code Review row -- Completed
    naming no commit (``_commitless_done``), stamped at or after the receipt -- names in its
    trigger cell: "Manual request" is the newest '@codex review' comment before the receipt
    (``_requests``), "PR opened" is the PR's creation when no such comment precedes the receipt.
    The head at that request is the current head when its push, read again as this approves
    (``_pushed_at``'s ``again``: a head pushed away and back between two polls has a newer one), is
    in an earlier second than the request's: then no other head stood from the request to now. That
    reading APPROVES the head. "approves" is never given for a head pushed after the request, or in
    its second (a comment's time has no fraction, so the two have no order), nor without that row. A request since the receipt, or a receipt older than the
    head's arrival (an earlier head's verdict), is "": no reading here. Any other case -- the
    push unread, a request time that does not read, the head arriving between the request
    and the receipt (which head the round reviewed is not in the feeds), no summary row, another
    trigger ("New commits": which push is not recorded; "Draft marked ready": the ready event is
    not read), a row older than the receipt -- is
    "unbound": a verdict for an unknown head, neither approval nor a failed run. Not read: the 👀
    (a level an earlier round can leave up, so it dates no request), the receipt's prose beyond
    its allowlisted shape. Residual, stated: a round asked for on an earlier head that answers only
    after a later '@codex review' on this head reads as the later request's."""
    short = _short(head.sha)
    now = ctx.clock.time()
    asked = _requests(comments, rev)
    if any(not isinstance(a, str) or not _ISO_STAMP.fullmatch(a) for a in asked):
        return "unbound", "a '@codex review' request on the PR has no readable time"
    if any(ge(a, receipt_at) for a in asked):
        return "", ""
    pushed = _pushed_at(ctx, head)
    if not pushed:
        return "unbound", f"head {short}'s push time does not read ({_push(ctx, head).why})"
    floor = _arrival_floor(ctx, head)
    if lt(receipt_at, floor):
        return "", ""
    before = [a for a in asked if lt(a, receipt_at)]
    if before:
        req, kind = jstr(jmax(before)), REVIEW_TRIGGER_MANUAL
    elif head.created and age_of(head.created, now) is not None and lt(head.created, receipt_at):
        req, kind = head.created, REVIEW_TRIGGER_OPENED
    else:
        return "unbound", "no request before it reads"
    what = "the '@codex review' request" if kind == REVIEW_TRIGGER_MANUAL else "the PR's opening"

    def not_before(pushed: str) -> tuple[ReceiptBinding, str] | None:
        if lt(pushed, req):
            return None
        return "unbound", (
            f"head {short} arrived at {newest(pushed, floor)}, not before {what} at {req} it may"
            " answer, so which head it reviewed is not recorded"
        )

    late = not_before(pushed)
    if late is not None:
        return late
    if not bare_at or trigger != kind or lt(bare_at, receipt_at):
        return "unbound", (
            f"{rev}'s summary does not mark the round Completed naming no commit at or after it,"
            f" triggered by '{kind}' ({what} at {req})"
        )
    pushed = _pushed_at(ctx, head, again=True)
    if not pushed:
        return "unbound", f"head {short}'s push time does not read again"
    late = not_before(pushed)
    if late is not None:
        return late
    return "approves", f"answering {what} at {req}, after head {short} arrived at {floor}"


def head_summary_state(comments: list[Json], rev: str, head_sha: str) -> SummaryState | None:
    """``summary_state`` when its record is about exactly this head (the full SHA), else None."""
    st = summary_state(comments, rev)
    if st is None or not head_sha or st.sha != head_sha:
        return None
    return st


def _unresolved_recorded(comments: list[Json], rev: str, head_sha: str) -> str:
    """What the state record says when it is about exactly this head and has unresolved findings,
    else "". No 👍 and no verdict approves the head over it: only a round that rewrites the record."""
    st = head_summary_state(comments, rev, head_sha)
    if st is None or st.unresolved is not True:
        return ""
    return f"{rev}'s summary records unresolved findings for head {_short(head_sha)}"


def _head_findings_at(comments: list[Json], reviews: list[Json], rev: str, head_sha: str) -> str:
    """When the reviewer last posted findings about this exact head: a (substantive) review of it, or
    a comment stamped with it that is not a no-findings verdict, dated by its last edit as a verdict
    is. "" when it has not."""
    return newest(_review_of_head_at(reviews, rev, head_sha), *(
        jstr(alt(alt(idx(c, "updated_at"), idx(c, "created_at")), "")) for c in comments
        if _stamped_with_head(c, rev, head_sha) and not _NO_FINDINGS.search(body_of(c))
    ))


def _rerun_in_flight(comments: list[Json], reviews: list[Json], rev: str, head_sha: str, eyes_at: str) -> bool:
    """Is the 👀 a round still going: newer than every review and comment of the reviewer's and
    every edit of one, and not older than a Completed or Failed row on this head, which ended it? Fail-closed for the 👍 path,
    its one caller: a rerun that ended leaves the head ``idle`` there, whatever it ended as."""
    said = [idx(r, "submitted_at") for r in reviews if login_is(r, rev)]
    said += [alt(idx(c, "updated_at"), idx(c, "created_at"))
             for c in comments if login_is(c, rev) and not _is_summary(c)]
    _kind, done_at, done_sha = _done_row(comments, rev)
    ended_at = done_at if done_sha and head_sha.startswith(done_sha) else ""
    return bool(eyes_at) and eyes_at > newest(jstr(alt(jmax(said), "")), ended_at)


def _said_about_head(comments: list[Json], reviews: list[Json], rev: str, head_sha: str) -> bool:
    """Has the reviewer said anything about this exact head: a (substantive) review of it, or a
    comment that is not the summary stamped with it, findings or a no-findings verdict alike
    (ludics#1387)? Unlike ``_head_findings_at``, a clean verdict counts: an older one for this head
    under a newer verdict for another is still this head's."""
    if _review_of_head_at(reviews, rev, head_sha):
        return True
    return any(_stamped_with_head(c, rev, head_sha) for c in comments)


def _stamped_with_head(c: Json, rev: str, head_sha: str) -> bool:
    """Is this the reviewer's comment, not the summary, whose last ``REVIEWED_COMMIT_RE`` stamp
    names this head (a prefix of it)? The one test ``_head_findings_at`` and ``_said_about_head`` tie
    a comment to a head by."""
    if not login_is(c, rev) or _is_summary(c):
        return False
    stamps = capture_all(body_of(c), REVIEWED_COMMIT_RE)
    sha = jstr(alt(stamps[-1]["s"] if stamps else None, ""))
    return bool(sha) and startswith(head_sha, sha)


def _short(sha: str) -> str:
    return sha[:7]


def _review_of_head_at(reviews: list[Json], reviewer: str, sha: str) -> str:
    """The newest submitted review of exactly this head, or ""."""
    ats = [
        idx(r, "submitted_at")
        for r in reviews
        if login_is(r, reviewer)
        and idx(r, "submitted_at") is not None
        and alt(idx(r, "commit_id"), "") == sha
    ]
    return jstr(alt(jmax(ats), ""))


def status_state(ctx: Ctx, pr: str) -> State:
    """``status_state <pr>``: one ``State``, never an exception for anything the API did -- an
    unanswered read is the ``unknown`` token, which is NOT a state of the PR."""
    session = ctx.session
    rev = ctx.reviewer
    grace_stall = ctx.stall
    try:
        reactions = feed(ctx, f"issues/{pr}/reactions?per_page=100")
    except ReadFailed:
        return unknown("-", f"the reactions API did not answer ({session.err_line()})")
    try:
        mine = [r for r in reactions if login_is(r, rev)]
        plus = any(idx(r, "content") == "+1" for r in mine)
        # `"|" + (max // "")`: a newest stamp that is not a string fails the program.
        eyes_at = string(alt(jmax([idx(r, "created_at") for r in mine if idx(r, "content") == "eyes"]), ""))
        plus_at = string(alt(jmax([idx(r, "created_at") for r in mine if idx(r, "content") == "+1"]), ""))
    except JqError:
        return unknown("-", "the reactions feed did not parse")

    mstate = "-"
    comments: list[Json] = []
    comments_loaded = False
    reviews: list[Json] = []
    reviews_loaded = False
    head: Head | None = None
    nudge_at = ""
    nudge_id = ""
    stale_plus_at = ""
    stale_note = ""

    if ctx.nudge_after is not None:
        try:
            comments = state_comments(ctx, pr)
        except ReadFailed:
            return unknown("-", f"the comments API did not answer ({session.err_line()})")
        comments_loaded = True
        try:
            requests: list[tuple[Json, Json]] = []
            for c in comments:
                if gt(idx(c, "id"), ctx.nudge_after) and _NUDGE.search(body_of(c)):
                    requests.append((idx(c, "id"), idx(c, "created_at")))
            latest = max_by(requests, lambda r: r[1])
        except JqError:
            return unknown("-", "the pending-request comments feed did not parse")
        if latest is not None:
            nudge_id, nudge_at = jstr(latest[0]), jstr(latest[1])
        if age_of(nudge_at, ctx.clock.time()) is None:
            nudge_at = ""

    if plus and _after_nudge(plus_at, nudge_at):
        if not comments_loaded:
            try:
                comments = state_comments(ctx, pr)
                comments_loaded = True
            except ReadFailed:
                comments = []
        try:
            reviews = state_reviews(ctx, pr)
            reviews_loaded = True
        except ReadFailed:
            reviews = []
        try:
            reviews = substantive_reviews(ctx, pr, reviews)
        except NotSubstantive:
            return unknown(mstate, "the review comments API did not establish substantive reviews")
        head = state_head_read(ctx, pr)
        mstate = head.mstate
        try:
            kind, ev_at, running_unread, row_sha = _evidence(comments, reviews, rev, head.sha)
            given = _row_gives_thumb(comments, rev, head.sha)
            recorded = _unresolved_recorded(comments, rev, head.sha)
            # A verdict in the second of findings on the head may be read as the newer of the two, and
            # is not known to be (ludics#2232): it does not hand the head to a 👍 from before both.
            found = kind == "findings" or (
                kind == "verdict" and to_second(_head_findings_at(comments, reviews, rev, head.sha)) == ev_at)
            rerun = comments_loaded and _rerun_in_flight(comments, reviews, rev, head.sha, eyes_at)
        except JqError:
            return unknown(mstate, "the current-head review evidence did not parse")
        if running_unread != 0:
            return unknown(
                mstate,
                f"a {rev} Code Review row matched the Running test but not the"
                " SUMMARY_ROW_STAMP_RE, so the running round could not be read",
            )
        if ev_at and ev_at > plus_at:
            if kind == "running":
                age = age_of(ev_at, ctx.clock.time())
                detail = f"{rev} Code Review Running for head {_short(head.sha)} at {ev_at}"
                if age is not None and age >= grace_stall:
                    return State("stalled", age, mstate, detail)
                return State("reviewing", age, mstate, detail)
            if kind == "findings" and not rerun:
                return State(
                    "idle", age_of(ev_at, ctx.clock.time()), mstate,
                    f"{rev} posted findings for head {_short(head.sha)} at {ev_at}",
                )
        if head.sha:
            if row_sha and not head.sha.startswith(row_sha):
                stale_note = f"the 👍 at {plus_at} is for {_short(row_sha)}, per {rev}'s summary"
            elif recorded:
                # The record names the head and its findings, the 👍 no commit (ludics#2193). A clean
                # rerun on the head rewrites the record seconds before its 👍, so this 👍 is not one's.
                stale_note = f"the 👍 at {plus_at} is no approval, since {recorded}"
            elif found and ev_at > plus_at:
                stale_note = f"the 👍 at {plus_at} is no approval, since {rev} reviewed head {_short(head.sha)} at {ev_at}"
            elif not given:
                stale_note = _not_an_approval(ctx, head, plus_at)
        else:
            stale_note = f"the 👍 at {plus_at} is no approval of a head that does not read"
        if not stale_note:
            return State("approved", None, mstate, f"👍 from {rev}")
        stale_plus_at = plus_at

    if not comments_loaded:
        try:
            comments = state_comments(ctx, pr)
        except ReadFailed:
            return unknown(mstate, f"the comments API did not answer ({session.err_line()})")
        comments_loaded = True
        reviews_loaded = False

    if not reviews_loaded:
        try:
            reviews = state_reviews(ctx, pr)
        except ReadFailed:
            return unknown(mstate, f"the reviews API did not answer ({session.err_line()})")
        try:
            reviews = substantive_reviews(ctx, pr, reviews)
        except NotSubstantive:
            return unknown(mstate, "the review comments API did not establish substantive reviews")

    try:
        submitted = sort_by(
            [r for r in reviews if login_is(r, rev) and idx(r, "submitted_at") is not None],
            lambda r: idx(r, "submitted_at"),
        )
        last_review = submitted[-1] if submitted else None
        rev_at = jstr(idx(last_review, "submitted_at")) if last_review is not None else ""
        rev_sha = jstr(alt(idx(last_review, "commit_id"), "")) if last_review is not None else ""
        reviewed = [(jstr(idx(r, "submitted_at")), jstr(alt(idx(r, "commit_id"), ""))) for r in submitted]
    except JqError:
        return unknown(mstate, "the reviews feed did not parse")

    try:
        said = [c for c in comments if login_is(c, rev) and not _is_summary(c)]
        com_at = jstr(alt(jmax([idx(c, "created_at") for c in said]), ""))
        commented = [(jstr(alt(idx(c, "updated_at"), idx(c, "created_at"))), _stamps(c)) for c in said]
    except JqError:
        return unknown(mstate, "the comments feed did not parse")

    try:
        verdicts = [
            (alt(idx(c, "updated_at"), idx(c, "created_at")), _first_stamp(c))
            for c in comments
            if login_is(c, rev) and _NO_FINDINGS.search(body_of(c))
        ]
        verdict = sort_by(verdicts, lambda v: v[0])
        verd_at = jstr(verdict[-1][0]) if verdict else ""
        verd_sha = jstr(verdict[-1][1]) if verdict else ""
    except JqError:
        return unknown(mstate, "the verdict comments feed did not parse")

    try:
        done_kind, done_at, done_sha = _done_row(comments, rev)
    except JqError:
        return unknown(mstate, "the summary comments feed did not parse")

    try:
        fail_at, fail_ref, fail_kind = _init_failure(comments, rev)
    except JqError:
        return unknown(mstate, "the initialization-failure comments feed did not parse")

    if not _after_nudge(eyes_at, nudge_at):
        eyes_at = ""
    if not _after_nudge(rev_at, nudge_at):
        rev_at, rev_sha = "", ""
    if not _after_nudge(com_at, nudge_at):
        com_at = ""
    if not _after_nudge(verd_at, nudge_at):
        verd_at, verd_sha = "", ""
    if not _after_nudge(fail_at, nudge_at):
        fail_at, fail_ref, fail_kind = "", "", ""
    last_spoke = newest(rev_at, com_at, stale_plus_at)

    if head is None:
        head = state_head_read(ctx, pr)
        mstate = head.mstate
    head_sha = head.sha

    # ludics-lite#586: a 👀 is a level, and one left up by an older head's stuck round is no measure
    # of this head's round. The summary's newest Code Review row, Running on this head, newer than
    # the reviewer's last word and than any 👀, is the round in flight -- whether that 👀 is live
    # or spent (review of #747, round 1: a same-head rerun after findings) -- aged from the row,
    # and it stalls by the row's age. A Running row that does not read may be that round. It is
    # read before any verdict, as the 👍 path's newer current-head Running row outranks the 👍:
    # a no-findings verdict on the head is a word of the reviewer's, so a row newer than it is a
    # rerun that may yet post findings (review of #747, round 2). The summary's Completed, Failed
    # and record arms below need the newest row to be theirs, so a Running newest row is none of
    # them.
    try:
        running_unread, running_at = _head_running_row(comments, rev, head_sha)
    except JqError:
        return unknown(mstate, "the summary's Code Review rows did not parse")
    if running_unread:
        return unknown(
            mstate,
            f"a {rev} Code Review row matched the Running test but not the"
            " SUMMARY_ROW_STAMP_RE, so the running round could not be read",
        )
    if (
        running_at and running_at > last_spoke and (not eyes_at or running_at > eyes_at)
        and _after_nudge(running_at, nudge_at)
    ):
        age = age_of(running_at, ctx.clock.time())
        eyes = f" and its 👀 ({eyes_at})" if eyes_at else ""
        spoke = f" ({last_spoke})" if last_spoke else ""
        detail = (
            f"{rev} Code Review Running for head {_short(head_sha)} since {running_at}, newer than its"
            f" last word{spoke}{eyes}"
        )
        if age is not None and age >= grace_stall:
            return State("stalled", age, mstate, detail)
        return State("reviewing", age, mstate, detail)

    # A verdict names the commit and not the round: one from before a rerun that found something
    # stays in the feed, so the record outranks it as it does the 👍 (ludics#2193), here and in the
    # verdict arm below. So do the rerun's own findings, a review whose body alone may hold them
    # (ludics#2232) or a comment (ludics#2272); in the verdict's own second the two have no order, and
    # the verdict proves nothing.
    try:
        against = _unresolved_recorded(comments, rev, head_sha)
    except JqError:
        return unknown(mstate, "the summary's review-state record did not parse")
    if verd_sha and head_sha.startswith(verd_sha):
        try:
            found_at = _head_findings_at(comments, reviews, rev, head_sha)
        except JqError:
            return unknown(mstate, "the reviews feed did not parse for the verdict's head")
        if not against and found_at and to_second(found_at) >= to_second(verd_at):
            against = f"{rev} reviewed head {_short(head_sha)} at {found_at}"
        if against:
            note = f"the no-findings verdict at {verd_at} is no approval, since {against}"
            stale_note = f"{stale_note}; {note}" if stale_note else note
            verd_at, verd_sha = "", ""

    if verd_sha and head_sha and (not eyes_at or verd_at > eyes_at) and head_sha.startswith(verd_sha):
        return State(
            "approved", None, mstate,
            f"{rev} posted a no-findings verdict for head {_short(head_sha)} at {verd_at}",
        )

    # A round the app closed Completed on exactly this head with no findings recorded either way
    # (ludics#1387; lukstafi/ludics#1378's 9c0c1d9, 2026-11-25, read back from the summary's edit
    # history): the record's has_any_findings and has_unresolved_findings both null, as they are
    # while a round runs, and nothing posted, no 👍 -- a run that ended without a verdict, read as
    # the Failed row is (the failed-run arm below), as ludics-lite#787 reads the Completed row
    # naming no commit, and never as the approval the Completed-row arm gives over a 👀. The
    # record and the row must agree (the row's allowlisted Completed shape, dating the record), and
    # the reviewer must have said nothing about the head (``_said_about_head``), nor posted as its
    # newest word a receipt naming no commit since the head arrived (``_arrival_floor``; one whose
    # arrival does not read counts): which head that receipt approves is its own arm's to read.
    try:
        head_state = head_summary_state(comments, rev, head_sha)
        unjudged = (
            head_state is not None and head_state.status == "completed" and head_state.unresolved is None
            and done_kind == "completed" and done_at == head_state.at
            and _findings_unrecorded(comments, rev)
            and not _said_about_head(comments, reviews, rev, head_sha)
        )
        receipt = _commitless_receipt(comments, rev) if unjudged else ""
        clean_row = _row_gives_thumb(comments, rev, head_sha)
    except JqError:
        return unknown(mstate, "the summary's review-state record or the reviewer's words did not parse")
    if receipt:
        unjudged = lt(receipt, _arrival_floor(ctx, head))

    # A findings round whose review has not reached the feed looks as silent as a clean one here, so
    # the row counts only where it would give the head a 👍: the record, where one reads, says that no
    # finding is unresolved (ludics#2174), and one that does not say is refused (ludics#2193).
    if clean_row and eyes_at and done_at > eyes_at and (not last_spoke or last_spoke < eyes_at):
        return State(
            "approved", None, mstate,
            f"{rev}'s summary marks head {_short(head_sha)}'s Code Review Completed at {done_at},"
            f" with nothing posted since its 👀 at {eyes_at} (no 👍 was given)",
        )

    # The hidden state record (ludics-lite#702): a round the app records as completed on exactly
    # this head with no unresolved findings, when it put up no 👍 and left no 👀 to bound the
    # round (the Completed-row arm above needs one). The record and the row must agree (the row's
    # allowlisted Completed shape, dated by the row). A findings round submits its review seconds
    # BEFORE the record is written (#683: 16:20:15 then 16:20:18), so "nothing since the record"
    # cannot exclude it alone: the record's own has_unresolved_findings does, and so does any
    # finding the reviewer posted about this head, at any time.
    if (
        head_state is not None and head_state.status == "completed" and head_state.unresolved is False
        and done_kind == "completed" and done_at == head_state.at
        and (not eyes_at or eyes_at < head_state.at)
        and (not last_spoke or last_spoke < head_state.at)
        and _after_nudge(head_state.at, nudge_at)
    ):
        try:
            head_findings = _head_findings_at(comments, reviews, rev, head_sha)
        except JqError:
            return unknown(mstate, "the reviewer's findings for the head did not parse")
        if not head_findings:
            return State(
                "approved", None, mstate,
                f"{rev}'s summary records head {_short(head_sha)}'s Code Review completed with no"
                f" unresolved findings, Completed at {head_state.at}, with nothing posted since (no 👍 was"
                " given)",
            )

    ended = "Failed" if done_kind == "failed" else (
        "Completed with no findings recorded (its state record's has_any_findings and"
        " has_unresolved_findings are null)"
    ) if unjudged else ""
    if (
        ended and done_sha and head_sha
        and age_of(done_at, ctx.clock.time()) is not None
        and _after_nudge(done_at, nudge_at) and (not eyes_at or eyes_at < done_at)
    ):
        if head_sha.startswith(done_sha):
            if eyes_at:
                # An earlier head's 👍 is no word inside this head's run (ludics#2174); one that may
                # be this head's ends the reading below, whatever the 👀. Nor is a review of another
                # commit from before this head arrived (ludics#2193), or a comment whose every stamp
                # names one (ludics#2232); a comment with no stamp may be about this head. An edit since
                # then keeps a comment counted, and ``com_at`` still dates the comments: leaving one out
                # can let the run read failed, and nothing here can end a reading ``com_at`` would not.
                floor = _request_floor(ctx, head)
                kept = newest(*(
                    at for at, shas in commented
                    if not shas or any(map(head_sha.startswith, shas)) or not _before_arrival(at, floor)
                ))
                spoke = newest(min(com_at, kept), *(
                    at for at, sha in reviewed if sha == head_sha or not _before_arrival(at, floor)
                ))
                if not (not spoke or spoke < eyes_at):
                    ended = ""
            else:
                if not (not last_spoke or last_spoke < done_at):
                    ended = ""
                try:
                    found_at = _head_findings_at(comments, reviews, rev, head_sha)
                except JqError:
                    return unknown(mstate, "the reviews feed did not parse for the failed run's head")
                if found_at:
                    ended = ""
        else:
            ended = ""
    else:
        ended = ""
    # A re-request clears a 👍, so one that may be this head's keeps the run from reading failed. One
    # from before the head arrived is an earlier head's (ludics#2101), as ``nudge_read`` has it.
    floor = _request_floor(ctx, head) if ended else ""
    if ended and plus and not _before_arrival(plus_at, floor):
        ended = ""
    if ended:
        no_thumb = _no_thumb(plus_at, floor)
        try:
            asked = _requests(comments, rev)
            req_after = any(ge(a, done_at) for a in asked)
            req_before = jstr(alt(jmax([a for a in asked if ge(a, floor) and lt(a, done_at)]), ""))
        except JqError:
            return unknown(mstate, "the review-request comments feed did not parse")
        if not req_after:
            age = age_of(done_at, ctx.clock.time())
            if req_before:
                return State(
                    "failed", age, mstate,
                    f"{_short(head_sha)}|run-again|{rev}'s summary marks head {_short(head_sha)}'s"
                    f" Code Review {ended} at {done_at}, after the '@codex review' request at"
                    f" {req_before} on this head, with no review of it and {no_thumb}",
                    head_sha,
                )
            return State(
                "failed", age, mstate,
                f"{_short(head_sha)}|run|{rev}'s summary marks head {_short(head_sha)}'s Code Review"
                f" {ended} at {done_at}, with no review of it, {no_thumb}, and no '@codex review' on it"
                " since it arrived",
                head_sha,
            )

    # A no-findings receipt naming no commit (ludics#815; ocannl-staging#1424, where the arm below
    # read it as a failed run and advised a new head): the reviewer's newest word, with no 👀 and
    # no request since, is a verdict for the head current at the request it answers
    # (``_receipt_binding`` states the boundary), and for no other head. Where that head does not
    # read, it is a verdict for an unknown head: neither approval nor the failed run below, and a
    # round for this head is due.
    try:
        receipt_at = _commitless_receipt(comments, rev)
        bare_at, bare_trigger = _commitless_done(comments, rev)
    except JqError:
        return unknown(mstate, "the reviewer's comments or the summary's Code Review rows did not parse")
    if (
        receipt_at and head_sha and _after_nudge(receipt_at, nudge_at)
        and (not eyes_at or eyes_at < receipt_at) and (not last_spoke or last_spoke <= receipt_at)
    ):
        try:
            binding, why = _receipt_binding(ctx, comments, rev, head, receipt_at, bare_at, bare_trigger)
        except JqError:
            return unknown(mstate, "the review-request comments feed did not parse")
        receipt = f"{rev} posted a no-findings receipt naming no commit at {receipt_at}"
        if binding == "approves":
            return State("approved", None, mstate, f"{receipt}, {why}")
        if binding == "unbound":
            return State(
                "expected", _due_age(ctx, head, receipt_at), mstate,
                f"no 👀 in flight and no review naming head {_short(head_sha)}: {receipt}, and {why} —"
                " a verdict for an unknown head, neither an approval of this one nor a failed run",
            )

    # A round the summary closed with no commit named (ludics-lite#787): the app's Completed row
    # carries an em dash for the commit and its record a null commit_sha, with nothing posted and
    # no 👍 but an earlier head's, dated as the failed run's is (ludics#2174) -- a run that ended
    # without a verdict, re-requested as a Failed one is (`watch` posts its one '@codex review' per
    # head). The row names no head, so it counts only when it is newer than this head's arrival --
    # its push, which must read (the PR's creation alone would hand an earlier head's row to every
    # later push), or the creation where that is newer -- and the reviewer has posted nothing about
    # the head.
    if (
        bare_at and head_sha and _after_nudge(bare_at, nudge_at)
        and (not eyes_at or eyes_at < bare_at) and (not last_spoke or last_spoke < bare_at)
    ):
        floor = _arrival_floor(ctx, head) if _pushed_at(ctx, head) else ""
        try:
            head_findings = _head_findings_at(comments, reviews, rev, head_sha)
            asked = _requests(comments, rev)
        except JqError:
            return unknown(mstate, "the reviewer's findings or the requests for the head did not parse")
        on_head = _request_floor(ctx, head) if floor else ""
        if (
            floor and floor < bare_at and not head_findings and not any(ge(a, bare_at) for a in asked)
            and (not plus or _before_arrival(plus_at, on_head))
        ):
            req_before = jstr(alt(jmax([a for a in asked if ge(a, on_head) and lt(a, bare_at)]), ""))
            age = age_of(bare_at, ctx.clock.time())
            marks = (
                f"{rev}'s summary marks a Code Review Completed at {bare_at} naming no commit (its"
                f" state record's commit_sha is null), after head {_short(head_sha)} arrived at {floor},"
                f" with no review of it and {_no_thumb(plus_at, on_head)}"
            )
            if req_before:
                return State(
                    "failed", age, mstate,
                    f"{_short(head_sha)}|run-again|{marks}, after the '@codex review' request at"
                    f" {req_before} on this head",
                    head_sha,
                )
            return State(
                "failed", age, mstate,
                f"{_short(head_sha)}|run|{marks}, and no '@codex review' on it since it arrived",
                head_sha,
            )

    if eyes_at and eyes_at > last_spoke:
        age = age_of(eyes_at, ctx.clock.time())
        if age is not None and age >= grace_stall:
            # A 👀 is a level: one an earlier head's hung round left up stands over a fresh push,
            # and the reviewer cannot put up another for the new head's round (#770's head 1af99c3
            # read STALLED for 81m seconds after its push). So a 👀 older than the head's arrival
            # is read as that head's pickup while the head is younger than the pickup margin
            # (knobs.PICKUP, the clock watch holds its nudges on), and as the stall it is, aged
            # from its own date, after that. An arrival that does not read leaves the stall.
            arrival = _arrival_floor(ctx, head) if head_sha else ""
            arrived = age_of(arrival, ctx.clock.time()) if arrival else None
            if arrived is not None and eyes_at < arrival and arrived < ctx.pickup:
                return State(
                    "reviewing", arrived, mstate,
                    f"👀 from {rev} at {eyes_at} predates head {_short(head_sha)}'s arrival at"
                    f" {arrival}, so it is no measure of this head's round until the head's pickup"
                    f" ({fmt_age(ctx.pickup)}) is over",
                )
            return State("stalled", age, mstate, f"👀 from {rev} at {eyes_at} with nothing posted since")
        since = f" ({last_spoke})" if last_spoke else ""
        return State("reviewing", age, mstate, f"👀 from {rev} at {eyes_at}, newer than its last word{since}")

    if not head_sha:
        return unknown("unread", f"the pulls API did not answer for the head SHA ({head.err})")

    fail_head = ""
    if fail_at and fail_ref:
        if head_sha.startswith(fail_ref):
            fail_head = f"for ref {_short(fail_ref)}"
    elif fail_at and fail_kind == "env":
        # The head's arrival, as ``comment_about_other_head`` reads the same comment: were the two on
        # different clocks, an earlier head's failure could be this head's here and not there.
        pushed = _pushed_at(ctx, head)
        if (
            pushed and fail_at > pushed
            and (not head.created or (age_of(head.created, ctx.clock.time()) is not None and fail_at > head.created))
        ):
            fail_head = f"after head {_short(head_sha)}'s push at {pushed}"
    if fail_head:
        try:
            rev_head_at = _review_of_head_at(reviews, rev, head_sha)
        except JqError:
            return unknown(mstate, "the reviews feed did not parse for the failed head")
        if not rev_head_at or fail_at > rev_head_at:
            # ludics-lite#792: split as the Failed row is. A request at or after the failure
            # answers it (the round it asks for is due, as `run` reads it); one on this head before
            # it makes this a failure AGAIN (`env-again`, `git-again`), which `watch` hands back
            # rather than re-requesting; neither is a first failure (`env`, `git`), which it posts
            # its one request over.
            floor = _request_floor(ctx, head)
            try:
                asked = _requests(comments, rev)
                req_after = any(ge(a, fail_at) for a in asked)
                req_before = jstr(alt(jmax([a for a in asked if ge(a, floor) and lt(a, fail_at)]), ""))
            except JqError:
                return unknown(mstate, "the review-request comments feed did not parse")
            if not req_after:
                again = (
                    f"-again|{rev} reported an initialization failure at {fail_at} {fail_head}, after"
                    f" the '@codex review' request at {req_before} on this head"
                ) if req_before else (
                    f"|{rev} reported an initialization failure at {fail_at} {fail_head}, with no"
                    " '@codex review' on this head before it"
                )
                return State(
                    "failed", age_of(fail_at, ctx.clock.time()), mstate,
                    f"{_short(head_sha)}|{fail_kind}{again}",
                    head_sha,
                )

    if verd_sha and not verd_at < last_spoke and head_sha.startswith(verd_sha):
        return State(
            "approved", None, mstate,
            f"{rev} posted a no-findings verdict for head {_short(head_sha)} at {verd_at}",
        )

    # Not the newest review's commit: a late review of an older commit says nothing of this one
    # (ludics#2272). Findings from before a pending request are what it asks to have looked at again.
    try:
        found_at = _head_findings_at(comments, reviews, rev, head_sha)
    except JqError:
        return unknown(mstate, "the reviewer's findings for the head did not parse")
    if found_at and _after_nudge(found_at, nudge_at):
        return State(
            "idle", age_of(last_spoke, ctx.clock.time()), mstate, f"{rev} reviewed head {_short(head_sha)} at {found_at}"
        )

    # ludics#1443: a watch started with no watermark at all (``ctx.no_watermark``) reads every
    # request in the PR's history, so there the head's arrival (``_request_floor``) is the only floor: a request older than it was an earlier head's, as
    # ``nudge_read`` reads it, and no request is pending on this head (reading it as ``nudged``
    # barred the head's own automatic nudge). It still bounds the reviewer's older words above. A
    # supplied watermark, a zero issue-comment cursor included, names the requests new to its
    # caller, so one above it stays pending even from before a push, on the fresher head clock
    # (test_a_pre_push_nudge_keeps_the_fresher_head_clock). An arrival that does not read keeps
    # the request pending.
    if nudge_at and ctx.no_watermark:
        floor = _request_floor(ctx, head)
        if floor and instant(nudge_at) < instant(floor):
            nudge_at = ""
    if nudge_at:
        return State(
            "nudged",
            freshest_age(_due_push(ctx, head).at, nudge_at, head.created, now=ctx.clock.time()),
            mstate,
            f"{nudge_id}|fresh review nudge; waiting for pickup",
        )
    last = f"; {rev} last reviewed {_short(rev_sha)} at {rev_at}" if rev_sha else ""
    stale = f"; {stale_note}" if stale_note else ""
    push = _due_push(ctx, head)
    unread = "" if push.at else _push_unread(head, push)
    if unread and unread not in stale:
        stale += f"; {unread}"
    return State(
        "expected", _due_age(ctx, head, last_spoke, eyes_at, nudge_at), mstate,
        f"no 👀 in flight and no review of head {_short(head_sha)}{last}{stale}",
    )


def _due_age(ctx: Ctx, head: Head, *others: str) -> int | None:
    """How long a round for the head has been due: the smallest age of its push, the PR's creation
    and the ``others`` that read. None while the push does not read: the rest can be days older than
    it, and ``watch`` requests a review on this age."""
    pushed = _due_push(ctx, head).at
    return freshest_age(pushed, head.created, *others, now=ctx.clock.time()) if pushed else None


def _arrival_floor(ctx: Ctx, head: Head) -> str:
    """The earliest a request can be about the head: the newest of its push (``_pushed_at``) and
    the PR's creation that read, or "" when neither does, which counts every request -- an arrival
    that does not read can only suppress a request, never license one. The push is compared with
    GitHub's own times and not with this box's clock, which may be behind them."""
    floor = _pushed_at(ctx, head)
    if head.created and age_of(head.created, ctx.clock.time()) is not None:
        floor = newest(floor, head.created)
    return floor


def _seen_floor(ctx: Ctx, sha: str, floor: str, first_seen: int | None = None) -> str:
    """An arrival floor capped at when this process first saw the head (``first_seen``, else
    ``ctx.earliest_seen``; ludics#1403), so a head pushed away and back, whose push is the later
    one, cannot disown what was said about it after the watch first saw it. An empty floor stays
    empty: the cap only lowers a floor that reads, it never makes one up."""
    seen = first_seen if first_seen is not None else ctx.earliest_seen.get(sha)
    if floor and seen is not None:
        seen_at = datetime.fromtimestamp(seen, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if instant(seen_at) < instant(floor):
            return seen_at
    return floor


def _request_floor(ctx: Ctx, head: Head) -> str:
    """The one floor under every question of whose head a request was: the arrival, capped at the
    head's first sight, so that the state's `failed` kinds and the request record agree on a head
    pushed away and back."""
    return _seen_floor(ctx, head.sha, _arrival_floor(ctx, head))


def _requests(comments: list[Json], rev: str) -> list[Json]:
    """When each '@codex review' request on the PR was made: anyone's comment but the reviewer's
    that carries one, quoted or not, since the connector reads it either way."""
    return [
        alt(idx(c, "created_at"), "")
        for c in comments
        if not login_is(c, rev) and _REQUEST.search(body_of(c))
    ]


@dataclass(frozen=True)
class NudgeClear:
    """Nothing stands for the head: the watch may post its one automatic request."""

    head: str


@dataclass(frozen=True)
class NudgeBarred:
    """Something stands for the head, or could not be read. ``asked`` is the time of the newest
    request already made on it when that is what stands ("" otherwise): the move after one is to
    wait out its grace, and then a new head, never a second request."""

    why: str
    asked: str = ""


type NudgeRead = NudgeClear | NudgeBarred


def nudge_read(ctx: Ctx, pr: str) -> NudgeRead:
    """May ``watch`` post its automatic '@codex review' for the head (ludics-lite#570)? Asked only
    after a fresh state read said ``expected`` -- no 👀 in flight, no review of the head, no
    no-findings verdict for it, no 👍 that approves it, no request pending in the watch -- or
    ``nudged`` past its grace, where only this read tells a request on the head from an earlier
    head's (ludics#1539), and read from the same round's snapshot as that state.

    Boundary, fail-closed: CLEAR only when every read below answered and none of these is there --
    the reviewer's evidence for the head that ``_evidence`` reads (the newest summary's newest
    row Running on the head, a review, a comment stamped with the head, verdict or findings); any
    Code Review row of the newest summary
    that names the head, whatever its status, or whose stamp does not read; a 👍 made since the
    head's arrival that no summary row gives to another head (every one since the PR's creation, while
    the push does not read); and a '@codex review'
    request by anyone (a request whose time does not read included), at or after the head's
    arrival (``_arrival_floor``), whatever the watch's watermark. That last one is the record that
    makes the nudge once per head across processes (a re-armed watch, another host) and that
    counts a hand nudge too, as the failed run's re-request counts its own (#453). Of the
    reviewer's words the newest counts, and a request made after it is what stands
    (``_word_or_request``). Not read: a 👍 or a request older than the head's arrival (an
    earlier head's), the request's wording beyond the summon itself, and older summaries (a Running
    row there is a round since written past, ludics-lite#752)."""
    rev = ctx.reviewer
    try:
        reactions = feed(ctx, f"issues/{pr}/reactions?per_page=100")
    except ReadFailed:
        return NudgeBarred(f"the reactions API did not answer ({ctx.session.err_line()})")
    try:
        comments = state_comments(ctx, pr)
    except ReadFailed:
        return NudgeBarred(f"the comments API did not answer ({ctx.session.err_line()})")
    try:
        reviews = substantive_reviews(ctx, pr, state_reviews(ctx, pr))
    except ReadFailed:
        return NudgeBarred(f"the reviews API did not answer ({ctx.session.err_line()})")
    except NotSubstantive:
        return NudgeBarred("the review comments API did not establish substantive reviews")
    head = state_head_read(ctx, pr)
    if not head.sha:
        return NudgeBarred(f"the pulls API did not answer for the head SHA ({head.err})")
    short = _short(head.sha)
    try:
        kind, ev_at, unread, row_sha = _evidence(comments, reviews, rev, head.sha)
        done_kind, done_at, done_sha = _done_row(comments, rev)
        asked = _requests(comments, rev)
        plus_at = jstr(alt(jmax([
            idx(r, "created_at") for r in reactions if login_is(r, rev) and idx(r, "content") == "+1"
        ]), ""))
    except JqError:
        return NudgeBarred("the reviewer's evidence for the head did not parse")
    if unread:
        return NudgeBarred(f"a {rev} Code Review Running row could not be read")
    words: list[tuple[str, str]] = []
    if kind:
        words.append((ev_at, f"{rev} left {kind} evidence for head {short} at {ev_at}"))
    if done_sha and head.sha.startswith(done_sha):
        words.append((done_at, f"{rev}'s summary marks head {short}'s Code Review {done_kind} at {done_at}"))
    if plus_at and not row_sha and ge(plus_at, _request_floor(ctx, head)):
        words.append((plus_at, (
            f"a 👍 from {rev} at {plus_at} may be head {short}'s, made since it arrived, and a request"
            " would clear it"
            + ("" if _pushed_at(ctx, head) else f" ({_push_unread(head, _push(ctx, head))})")
        )))
    try:
        rows = _stamp_rows(body_of(_newest_summary(comments, rev)))
    except JqError:
        return NudgeBarred("the reviewer's summary did not parse")
    if any(r is None for r in rows):
        # Review of #583, round 5: a row whose stamp does not read may be this head's, terminal.
        return NudgeBarred(f"a {rev} Code Review row could not be read")
    words += [
        (sub_once(jstr(r["at"]), _FRACTION_Z, "Z"), f"{rev}'s summary has a Code Review row naming head {short}")
        for r in rows if r is not None and head.sha.startswith(jstr(r["sha"]))
    ]
    if words:
        return _word_or_request(ctx, asked, head, words)
    return _request_record(ctx, asked, head)


def stall_nudge_read(ctx: Ctx, pr: str) -> NudgeRead:
    """May ``watch`` post its one '@codex review' over a STALLED round on the head
    (ludics-lite#760)? Asked only after a fresh state read said ``stalled``: a 👀 or a Running row
    up longer than a round takes, newer than the reviewer's last word. ``nudge_read`` cannot answer
    it, since the stalled round's own Running row is evidence for the head there. Asked too after a
    fresh read said ``failed`` with a first initialization failure (``env``, ``git``; ludics-lite#792),
    whose request it gates the same way.

    Boundary, fail-closed: CLEAR only when every read below answered and none of these is there --
    a 👍 from the reviewer on the PR, whatever head it is for (a request clears it); a no-findings
    verdict comment from the reviewer stamped with the head, or carrying no stamp to say which
    head it is for; the newest summary's NEWEST Code Review row naming the head as Completed (an
    older Completed row under a newer Running one is a finished round, not the one that stalled),
    or any of its rows whose stamp does not read; and a '@codex review' request by anyone at or after the head's
    arrival (``_arrival_floor``), a request whose time does not read included -- the once-per-head
    record across processes, as ``nudge_read`` and the failed run's (#453) keep it. Not read: the
    👀 and the Running row (they are the stall), findings reviews (no approval for a request to
    clear), the summary's state record (written with the Completed row read here), and a request
    older than the head's arrival (an earlier head's)."""
    rev = ctx.reviewer
    try:
        reactions = feed(ctx, f"issues/{pr}/reactions?per_page=100")
    except ReadFailed:
        return NudgeBarred(f"the reactions API did not answer ({ctx.session.err_line()})")
    try:
        comments = state_comments(ctx, pr)
    except ReadFailed:
        return NudgeBarred(f"the comments API did not answer ({ctx.session.err_line()})")
    head = state_head_read(ctx, pr)
    if not head.sha:
        return NudgeBarred(f"the pulls API did not answer for the head SHA ({head.err})")
    short = _short(head.sha)
    try:
        if any(login_is(r, rev) and idx(r, "content") == "+1" for r in reactions):
            return NudgeBarred(f"a 👍 from {rev} is on the PR, and a request would clear it")
        for c in comments:
            if not login_is(c, rev) or not _NO_FINDINGS.search(body_of(c)):
                continue
            stamps = capture_all(body_of(c), REVIEWED_COMMIT_RE)
            sha = jstr(alt(stamps[-1]["s"] if stamps else None, ""))
            if not sha or startswith(head.sha, sha):
                return NudgeBarred(f"{rev} posted a no-findings verdict for head {short} (or for no named head)")
        if any(r is None for r in _stamp_rows(body_of(_newest_summary(comments, rev)))):
            return NudgeBarred(f"a {rev} Code Review row could not be read")
        done_kind, _done_at, done_sha = _done_row(comments, rev)
        if done_kind == "completed" and done_sha and head.sha.startswith(done_sha):
            return NudgeBarred(f"{rev}'s summary marks head {short}'s Code Review Completed")
        asked = _requests(comments, rev)
    except JqError:
        return NudgeBarred("the reviewer's verdicts for the head did not parse")
    return _request_record(ctx, asked, head)


def _word_or_request(ctx: Ctx, asked: list[Json], head: Head, words: list[tuple[str, str]]) -> NudgeBarred:
    """What bars a head the reviewer left ``words`` on, each (when, what it is): the newest of them,
    or the request made on the head since, when there is one -- it answered the word (the Failed
    row a watch re-requested over), and is what the head now waits on. A word whose time does not
    read is taken as the newest, and no request as made since."""
    for at, why in words:
        if not _ISO_STAMP.fullmatch(at):
            return NudgeBarred(why)
    at, why = max(words, key=lambda word: word[0])
    record = _request_record(ctx, asked, head)
    return record if isinstance(record, NudgeBarred) and record.asked > at else NudgeBarred(why)


def _request_record(ctx: Ctx, asked: list[Json], head: Head) -> NudgeRead:
    """The once-per-head record both automatic requests keep in the feed: barred by a
    '@codex review' request at or after the head's arrival, CLEAR otherwise. The arrival is capped
    at the head's first sight (``_request_floor``, ``status_state``'s own): ``watch`` posts over
    a ``nudged`` state when this reads CLEAR (ludics#1539), so a head pushed away and back must not
    disown a request made on it after the watch saw it."""
    short = _short(head.sha)
    if any(not isinstance(a, str) or not _ISO_STAMP.fullmatch(a) for a in asked):
        # A request whose time does not read is a request: it may be this head's (review of #583,
        # rounds 4 and 6), and the string order would put it below any floor.
        return NudgeBarred(f"a '@codex review' request on the PR has no readable time (head {short})", "-")
    floor = _request_floor(ctx, head)
    try:
        since = [a for a in asked if ge(a, floor)]
        standing = jstr(alt(jmax(since), ""))
    except JqError:
        return NudgeBarred("the review-request comments feed did not parse")
    if since:
        return NudgeBarred(
            f"a '@codex review' request at {standing or 'an unread time'} already stands on head {short}"
            + ("" if _pushed_at(ctx, head) else
               " (when the head was pushed does not read, so every request on the PR counts)"),
            standing or "-",
        )
    return NudgeClear(head.sha)


def _stamps(c: Json) -> list[str]:
    """Every commit a comment is stamped with, in its order."""
    return [jstr(stamp["s"]) for stamp in capture_all(body_of(c), REVIEWED_COMMIT_RE)]


def _first_stamp(c: Json) -> str:
    """``[(.body // "") | capture($rc).s] | first // ""``."""
    m = capture_first(body_of(c), REVIEWED_COMMIT_RE)
    return jstr(alt(m["s"] if m is not None else None, ""))


def _evidence(
    comments: list[Json], reviews: list[Json], rev: str, head_sha: str
) -> tuple[str, str, int, str]:
    """The 👍 path's read of the current head's newest evidence: (kind, at, 1 when the newest
    summary has a Running row the stamp pattern could not read else 0, the commit of the newest
    summary's newest Code Review row).

    Its Running evidence is ``_head_running_row``'s and its row is ``_newest_row``'s, the readers
    every arm shares (ludics-lite#752): at most one Running candidate, the newest summary's newest
    row. A Running row in an older summary, or below a newer row of the newest one, is a round that
    already moved on, never evidence against a 👍."""
    mine = [c for c in comments if login_is(c, rev)]
    running_unread, running_at = _head_running_row(comments, rev, head_sha)
    newest_summary = _newest_summary(comments, rev)
    row = None if newest_summary is None else _newest_row(body_of(newest_summary))
    row_sha = "" if row is None else row[1]
    candidates: list[tuple[Json, Json, str]] = []
    if running_at:
        candidates.append((head_sha, running_at, "running"))
    for r in reviews:
        if login_is(r, rev) and idx(r, "submitted_at") is not None:
            candidates.append((alt(idx(r, "commit_id"), ""), idx(r, "submitted_at"), "findings"))
    for c in mine:
        stamps = capture_all(body_of(c), REVIEWED_COMMIT_RE)
        sha: Json = alt(stamps[-1]["s"] if stamps else None, "")
        kind = "verdict" if _NO_FINDINGS.search(body_of(c)) else "findings"
        candidates.append((sha, alt(idx(c, "updated_at"), idx(c, "created_at")), kind))
    current: list[tuple[str, str]] = []
    for sha, at, kind in candidates:
        if sha != "" and head_sha != "" and startswith(head_sha, sha):
            current.append((sub_once(at, _FRACTION_Z, "Z"), kind))
    best_ev = max_by(current, lambda e: e[0])
    unread = int(running_unread)
    if best_ev is None:
        return "", "", unread, row_sha
    return best_ev[1], best_ev[0], unread, row_sha


def _row_gives_thumb(comments: list[Json], rev: str, head_sha: str) -> bool:
    """Does the newest summary's newest Code Review row give this head the 👍 on the PR, with no push
    time read (ludics#2101)? The 👍 carries no commit, so only a round that ended clean on the head
    may. The Completed-row arm, where no 👍 was given, asks the same of the row (ludics#2193).

    Boundary, as a fail-closed allowlist: the row is ``_done_row``'s Completed shape naming the head,
    and the state record, where ``head_summary_state`` reads one for the head, says no unresolved
    findings. A Completed row whose record has null there is a round with no verdict (ludics#1387),
    and one with true is no clean round. Any other row (Failed, Running, Skipped, a word not known
    here, a Completed one in another shape or naming no commit) gives nothing: the 👍 is dated by
    the head's push, as with no row. A summary with no record that reads is decided by its row."""
    kind, _at, sha = _done_row(comments, rev)
    if kind != "completed" or not sha or not head_sha.startswith(sha):
        return False
    record = head_summary_state(comments, rev, head_sha)
    return record is None or record.unresolved is False


def _done_row(comments: list[Json], rev: str) -> tuple[str, str, str]:
    """The newest summary's newest Code Review row (``_newest_row``'s choice), when it is the
    allowlisted Completed or Failed shape: (kind, at with its fraction cut, sha), or empty fields."""
    newest_summary = _newest_summary(comments, rev)
    if newest_summary is None:
        return "", "", ""
    row = _newest_row(body_of(newest_summary))
    if row is None:
        return "", "", ""
    done = capture_first(row[0], _SUMMARY_COMPLETED_ROW)
    if done is not None:
        return "completed", sub_once(done["at"], _FRACTION_Z, "Z"), jstr(done["sha"])
    failed = capture_first(row[0], _SUMMARY_FAILED_ROW)
    if failed is not None:
        return "failed", sub_once(failed["at"], _FRACTION_Z, "Z"), jstr(failed["sha"])
    return "", "", ""


def is_init_failure(comment: Json) -> bool:
    """Is this comment, not a summary, one ``_init_failure`` reads as the initialization failure
    (either shape, opening its body)? ``watch`` reads its new items with it (ludics#824): such an
    item is the failure the state names, not a round."""
    return not _is_summary(comment) and bool(_INIT_FAILURE.search(body_of(comment)))


def failure_answered(comments: list[Json], failure: Json, rev: str) -> bool:
    """Has a '@codex review' request been made at or after this failure comment? It answers the
    failure whoever made it, as the state's own read has it (no ``failed`` over such a request), so
    ``watch`` waits for the request's round. A failure whose time does not read is not answered."""
    at = idx(failure, "created_at")
    return isinstance(at, str) and bool(_ISO_STAMP.fullmatch(at)) and any(
        ge(asked, at) for asked in _requests(comments, rev)
    )


def comment_about_other_head(
    ctx: Ctx,
    comment: Json,
    head: Head,
    *,
    first_seen: int | None = None,
) -> bool:
    """Is an unstamped reviewer issue comment (``commit=-`` in ``poll``) provably about an earlier
    head, so ``watch`` scrolls past it as ``NOT about head`` rather than ending the wait
    (ludics#1403)?

    Boundary, as a fail-closed allowlist: only non-summary reviewer comments matching a commit-less
    shape whose head binding this module already defines, and only when ``head.sha`` is read:
    - ``INIT_FAILURE_GIT_RE`` naming ``Provided git ref <sha>`` (``_INIT_FAILURE_REF``): True when
      that ref and ``head.sha`` do not share a prefix either way (no push read needed).
    - ``INIT_FAILURE_ENV_RE``, a ref-less ``INIT_FAILURE_GIT_RE``, or ``COMMITLESS_RECEIPT_RE``
      (ludics#815): True when ``created_at`` is a valid GitHub ISO timestamp (``_ISO_STAMP``),
      ``head``'s push reads (``_pushed_at``), and ``instant(created_at) < instant(floor)`` where
      ``floor`` is ``_arrival_floor(ctx, head)`` capped at ``first_seen`` (the epoch second this
      watch first observed ``head.sha``, formatted in UTC). Strict ``<`` leaves same-second ties
      actionable, and capping at ``first_seen`` ensures a head pushed away and back cannot discard a
      receipt or failure that arrived after this watch already saw it.

    An unread push is shared for the lifetime of the poll snapshot (``ctx.snap.pushes``), so
    ``watch.round()`` and ``gated_state()`` never repeat retry delays or disagree within one poll,
    while the next poll retries.

    Not read / returns False (fail-closed): any other reviewer comment (arbitrary findings prose or
    unrecognized connector messages), an unread head (``not head.sha``), an unread push, an unreadable ``created_at``, a ``Provided git ref`` matching ``head.sha``, or a
    time-attributed comment at or after ``floor``."""
    if not head.sha or not login_is(comment, ctx.reviewer) or _is_summary(comment):
        return False
    body = body_of(comment)
    init = bool(_INIT_FAILURE.search(body))
    receipt = False if init else bool(_COMMITLESS_RECEIPT.search(body))
    if not init and not receipt:
        return False
    if init:
        ref = capture_first(body, _INIT_FAILURE_REF)
        ref_sha = jstr(alt(ref["s"] if ref is not None else None, ""))
        if ref_sha:
            return not (head.sha.startswith(ref_sha) or ref_sha.startswith(head.sha))
    at = idx(comment, "created_at")
    if not isinstance(at, str) or not _ISO_STAMP.fullmatch(at):
        return False
    if not _pushed_at(ctx, head):
        return False
    floor = _seen_floor(ctx, head.sha, _arrival_floor(ctx, head), first_seen)
    return instant(at) < instant(floor)


def _init_failure(comments: list[Json], rev: str) -> tuple[str, str, str]:
    """The reviewer's newest non-placeholder comment, when it is the initialization failure:
    (created_at, the ref it names or "", "env" | "git")."""
    words = sort_by(
        [c for c in comments if login_is(c, rev) and not _is_summary(c)],
        lambda c: idx(c, "created_at"),
    )
    if not words:
        return "", "", ""
    last = words[-1]
    body = body_of(last)
    if not is_init_failure(last):
        return "", "", ""
    ref = capture_first(body, _INIT_FAILURE_REF)
    kind = "env" if _INIT_FAILURE_ENV.search(body) else "git"
    return jstr(idx(last, "created_at")), jstr(alt(ref["s"] if ref is not None else None, "")), kind


# --- the rendering ----------------------------------------------------------------------------------


def conflict_note(merge: str, repo: str, pr: str) -> str:
    match merge:
        case "dirty":
            return (
                "CONFLICTS with the base (mergeable_state=dirty): GitHub cannot build this head"
                " merged with the current base, so no pull_request run tests that merge and the"
                " rounds' fixes go untested against it — merge the base in, resolve, and push"
                " before the next round"
            )
        case "unread":
            return (
                "mergeability UNREAD (the PR read did not answer): whether this PR conflicts with"
                " its base is unknown, which is not 'no' — retry status before acting on this line"
            )
        case "unknown":
            return (
                "mergeability NOT YET COMPUTED (mergeable_state=unknown, GitHub recomputes it"
                " after every push): a conflict this push caused would not show yet — re-read"
                " status in a minute"
            )
        case "draft":
            return (
                "DRAFT (mergeable_state=draft): a draft cannot be merged and no reviewer action"
                f" lands it — mark it ready (gh pr ready {pr or '<pr>'} --repo {repo}) when it is;"
                " the review rounds still count"
            )
        case _:
            return ""


PR_FEED_FILTER = (
    r'[.comments[], .reviews[]] | sort_by(.submittedAt // .createdAt)[]'
    r' | ([.submittedAt // .createdAt, .state // "COMMENT", .author.login, .commit.oid]'
    r' | map(select(. != null)) | join(" ")) + "\n\(.body)\n"'
)


def pr_feed_command(repo: str, pr: str) -> str:
    """Manual read of top-level comments and review summaries. Check PR reactions separately."""
    target = shlex.quote(pr) if pr else "<pr>"
    repository = shlex.quote(repo) if repo else "<owner/repo>"
    return (
        f"~/.claude/skills/ship-pr/scripts/pr-review.sh retry --read pr view {target}"
        f" --repo {repository} --json comments,reviews --jq {shlex.quote(PR_FEED_FILTER)}"
    )


def pr_reactions_command(repo: str, pr: str) -> str:
    endpoint = shlex.quote(f"repos/{repo or '<owner/repo>'}/issues/{pr or '<pr>'}/reactions")
    return (
        f"~/.claude/skills/ship-pr/scripts/pr-review.sh retry --read api --paginate {endpoint}"
        " --jq '.[] | [.content, .user.login, .created_at] | @tsv'"
    )


def status_line(state: State, repo: str, pr: str, gated: bool = False) -> str:
    """The state, and the move it calls for. ``gated`` is ``watch``'s: its own exit names the move
    over a stall or a first failure once the reads that may bar a request have answered, so there
    the line only describes the state and cannot advise the post the exit refuses (ludics#1623)."""
    detail = state.detail
    if state.tok == "nudged":
        detail = detail.split("|", 1)[1] if "|" in detail else detail
    conflict = conflict_note(state.merge, repo, pr)
    c = f"; {conflict}" if conflict else ""
    p = pr or "<pr>"
    age = fmt_age(state.age)
    match state.tok:
        case "approved":
            return f"approved ({detail}){c}"
        case "unresolved":
            count, _, frest = detail.partition("|")
            approval, _, names = frest.partition("|") if "|" in frest else (frest, "", frest)
            return (
                f"approved ({approval}) BUT {count} review thread(s) still UNRESOLVED — NOT a"
                f" clean approval, and `merge` refuses it: {names}. {threads_advice(repo, pr)}{c}"
            )
        case "reviewing":
            return f"reviewing — {detail}, running {age} — wait it out{c}"
        case "stalled" if gated:
            return f"STALLED — {detail} for {age}, longer than a round takes{c}"
        case "stalled":
            return (
                f"STALLED — {detail} for {age}, longer than a round takes. `watch` nudges it"
                " itself, once per head, when no 👍, verdict or request stands for the head, and"
                f" keeps watching. Outside a watch, FIRST read the PR feed ({pr_feed_command(repo, pr)})"
                f" and the PR reactions ({pr_reactions_command(repo, pr)}). If both reads succeed"
                " and show no 👍 and no verdict or standing request for this head, nudge once"
                f" (pr-review.sh comment {repo}#{p} '@codex review'); never while a 👍 may stand,"
                f" since a re-request CLEARS it{c}"
            )
        case "failed":
            fsha, _, frest = detail.partition("|") if "|" in detail else (detail, "", detail)
            fkind, _, frest = frest.partition("|") if "|" in frest else (frest, "", frest)
            match fkind:
                case "run" if gated:
                    return (
                        f"reviewer's run FAILED on head {fsha} — no review and no 👍 for it. This is not"
                        f" a round — {frest}, standing for {age}{c}"
                    )
                case "run":
                    return (
                        f"reviewer's run FAILED on head {fsha} — no review and no 👍 for it, so a"
                        " '@codex review' re-request clears nothing of this head's: `watch` posts it"
                        " itself, once per head, and keeps watching; outside a watch, post it (pr-review.sh"
                        f" comment {repo}#{p} '@codex review'). This is not a round — {frest},"
                        f" standing for {age}{c}"
                    )
                case "run-again":
                    return (
                        f"reviewer's run FAILED AGAIN on head {fsha} after a '@codex review'"
                        " request on it — not re-requested a second time: read the PR feed"
                        f" ({pr_feed_command(repo, pr)}) for anything the reviewer said, then"
                        " push a new head (an amend suffices: git commit --amend --no-edit && git"
                        " push --force-with-lease) or hand it to the maintainer. This is not a"
                        f" round — {frest}, standing for {age}{c}"
                    )
                case "env" | "env-again":
                    env = (
                        'the connector answered "To use Codex here, create an environment for this'
                        ' repo"'
                    )
                    maintainer = (
                        "the environment is the maintainer's to set up"
                        " (https://chatgpt.com/codex/cloud/settings/environments) — no push of yours"
                        " fixes it"
                    )
                    if fkind == "env-again":
                        return (
                            f"reviewer FAILED at initialization AGAIN on head {fsha} after a"
                            f" '@codex review' request on it — not re-requested a second time: {env},"
                            f" and {maintainer}; hand it over. This is not a round — {frest},"
                            f" standing for {age}{c}"
                        )
                    if gated:
                        return (
                            f"reviewer FAILED at initialization on head {fsha} — {env}. This is not a"
                            f" round — {frest}, standing for {age}{c}"
                        )
                    return (
                        f"reviewer FAILED at initialization on head {fsha} — nudge it once with a"
                        f" '@codex review' comment (`watch` posts it itself, once per head, when no"
                        " 👍 stands, and keeps watching; outside a watch, pr-review.sh comment"
                        f" {repo}#{p} '@codex review'); {env}, which has cleared on one nudge before."
                        f" If the nudge draws the same answer, {maintainer}. This is not a round —"
                        f" {frest}, standing for {age}{c}"
                    )
                case _:
                    behind = (
                        " (an amend suffices: git commit --amend --no-edit && git push"
                        " --force-with-lease), since the reviewer's clone is behind, not your push —"
                        " the ref it could not fetch is one the PR and git ls-remote both serve"
                    )
                    if fkind == "git-again":
                        return (
                            f"reviewer FAILED at initialization AGAIN on head {fsha} after a"
                            f" '@codex review' request on it — not re-requested a second time:"
                            f" push a new head{behind}. This is not a round — {frest}, standing for"
                            f" {age}{c}"
                        )
                    if gated:
                        return (
                            f"reviewer FAILED at initialization on head {fsha} — it could not fetch"
                            f" the head's ref. This is not a round — {frest}, standing for {age}{c}"
                        )
                    return (
                        f"reviewer FAILED at initialization on head {fsha} — nudge it once with a"
                        f" '@codex review' comment (`watch` posts it itself, once per head, when no"
                        " 👍 stands, and keeps watching; outside a watch, pr-review.sh comment"
                        f" {repo}#{p} '@codex review'); if the SAME head fails again, push a new head"
                        f" instead{behind}. This is not a round — {frest}, standing for {age}{c}"
                    )
        case "expected" | "nudged":
            return f"review EXPECTED but not started — {detail}; due for {age}{c}"
        case "idle":
            if state.merge in ("dirty", "draft"):
                return f"nothing in flight — {detail}, and no 👍; {conflict}"
            return f"nothing in flight — {detail}, and no 👍; the next move is yours{c}"
        case "unknown":
            return f"UNKNOWN — {detail}; this is NOT 'not approved', retry{c}"
        case _:
            assert_never(state.tok)


# --- open review threads under an approval (ludics-lite#289) -----------------------------------------

def threads_page_cap() -> int:
    """THREADS_PAGE_CAP (knobs.threads_page_cap)."""
    return knobs.threads_page_cap(os.environ)


def state_threads(ctx: Ctx, pr: str) -> Unresolved:
    """The PR's open review threads, walked once per watch round: a walk that answered whole is
    kept on the armed round snapshot, so the approval gate and the exit's thread count
    (``threads_line``) share one walk. Outside a watch (never armed) every call walks; ``status``
    walks once and hands the read to the gate."""
    snap = ctx.snap
    if snap.armed and snap.threads is not None and snap.threads_pr == pr:
        return snap.threads
    read = unresolved_threads(ctx.session, ctx.repo, pr, threads_page_cap())
    if snap.armed and isinstance(read, OpenThreads):
        snap.threads, snap.threads_pr = read, pr
    return read


def approval_gate(ctx: Ctx, pr: str, state: State, threads: Unresolved | None = None) -> State:
    """``approval_gate``: an ``approved`` state checked for open review threads (threads.py), on
    ``threads`` when the caller already walked them."""
    if state.tok != "approved":
        return state
    read = threads if threads is not None else state_threads(ctx, pr)
    match read:
        case WalkRejected(line=reason) | WalkUnread(line=reason):
            return unknown(
                state.merge,
                f"{reason}, so whether open review threads stand under this approval"
                f" ({state.detail}) is unknown",
            )
        case OpenThreads(rows=rows):
            if not rows:
                return state
            n, shown = threads_named(rows)
            return State("unresolved", None, state.merge, f"{n}|{state.detail}|{shown}")
        case _:
            assert_never(read)


def gated_state(ctx: Ctx, pr: str) -> State:
    return approval_gate(ctx, pr, status_state(ctx, pr))


# --- review rounds ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rounds:
    """``review_rounds``'s "count|detail": ``count`` is None for unknown. ``first`` is round 1's
    inline findings when the caller asked for them (``first_round_findings``), None for unknown or
    not asked. ``confirms`` is the PR's peer-confirm round, read off the same comments feed
    (``confirm_posts``), None for unknown or not asked; it is known whenever that feed was read,
    whatever became of the count."""

    count: int | None
    detail: str
    first: int | None = None
    confirms: int | None = None

    def token(self) -> str:
        """``count_token``."""
        return "unknown" if self.count is None else str(self.count)

    def first_token(self) -> str:
        return "unknown" if self.count is None or self.first is None else str(self.first)

    def confirms_token(self) -> str:
        return "unknown" if self.confirms is None else str(self.confirms)


def confirm_posts(comments: Json) -> int | None:
    """How many of the PR's comments are review-checkpoint posts whose heading reads ``confirm``
    (``checkpoint.post_of``, the posted form ``merge`` reads; ludics#1543): the PR's peer-confirm
    round, which ``fleet-worker.sh prs`` shows. At-open posts and posts whose heading does not read
    are not confirms. None (unknown) when the feed is not a list or a comment is not an object with
    a text body."""
    count = 0
    for item in comments if isinstance(comments, list) else [None]:
        body = item.get("body") if isinstance(item, dict) else None
        if not isinstance(body, str):
            return None
        post = post_of("", body)
        count += post is not None and post.kind == "confirm"
    return count


def first_round_findings(ctx: Ctx, pr: str, review_ids: list[Json]) -> int | None:
    """Round 1's size for the convergence note's early trigger (ludics-lite#650): the top-level
    inline comments (no ``in_reply_to_id``) of the reviewer's reviews in round 1, one read of each
    review's own comments endpoint. Boundary, as a fail-closed allowlist: only those comments are
    counted, so a finding stated in a review's body or in a comment-only round is not, and the
    count is a lower bound -- it can miss the early trigger (the round-5 one still stands), never
    raise it. None (unknown) when a review id is not a number or a read did not answer or parse."""
    n = 0
    for rid in review_ids:
        if not isinstance(rid, int) or isinstance(rid, bool) or rid < 0:
            return None
        try:
            comments = review_comments(ctx, pr, str(rid))
        except ReadFailed:
            return None
        try:
            n += len([c for c in as_list(comments) if idx(c, "in_reply_to_id") is None])
        except JqError:
            return None
    return n


def review_rounds(
    ctx: Ctx, pr: str, round_gap: int, icap: int | None = None, rcap: int | None = None,
    first: bool = False,
) -> Rounds:
    """The automated reviewer's rounds; with ``first``, round 1's size and the PR's confirm round
    too. The confirm round is the comments feed's alone (ludics#1543): a count that failed before
    reading that feed (the reviews read, the substantive-review check) or after it (a parse) still
    reports it, the feed read once either way and never re-read after a failed read."""
    seen: list[tuple[bool, Json]] = []  # (read, the feed) once the count tried the comments feed
    rounds = _count_rounds(ctx, pr, round_gap, icap, rcap, first, seen)
    if not first:
        return rounds
    if not seen:
        try:
            seen.append((True, state_comments(ctx, pr)))
        except ReadFailed:
            seen.append((False, None))
    read, comments = seen[0]
    return replace(rounds, confirms=confirm_posts(comments)) if read else rounds


def _count_rounds(
    ctx: Ctx, pr: str, round_gap: int, icap: int | None, rcap: int | None, first: bool,
    seen: list[tuple[bool, Json]],
) -> Rounds:
    rev = ctx.reviewer
    try:
        raw = state_reviews(ctx, pr)
    except ReadFailed:
        return Rounds(None, f"the reviews API did not answer ({ctx.session.err_line()})")
    try:
        raw = substantive_reviews(ctx, pr, raw)
    except NotSubstantive:
        return Rounds(None, "the review comments API did not establish substantive reviews")
    try:
        comments = state_comments(ctx, pr)
    except ReadFailed:
        seen.append((False, None))
        return Rounds(None, f"the comments API did not answer ({ctx.session.err_line()})")
    seen.append((True, comments))
    try:
        # (head, when, ("review", its id) or None for a comment): round 1's reviews, for `first`
        events: list[tuple[Json, int, tuple[str, Json] | None]] = []
        for r in raw:
            if not login_is(r, rev):
                continue
            if rcap is not None and not ge(rcap, alt(idx(r, "id"), 0)):
                continue
            if idx(r, "submitted_at") is None:
                continue
            if idx(r, "state") not in ("COMMENTED", "CHANGES_REQUESTED"):
                continue
            events.append((alt(idx(r, "commit_id"), ""), fromdateiso8601(idx(r, "submitted_at")), ("review", idx(r, "id"))))
        for c in as_list(comments):
            if not login_is(c, rev):
                continue
            if icap is not None and not ge(icap, alt(idx(c, "id"), 0)):
                continue
            body = body_of(c)
            if _SUMMARY_TAG in body or _NO_FINDINGS.search(body) or _INIT_FAILURE.search(body):
                continue
            stamp = capture_first(body, REVIEWED_COMMIT_RE)
            sha: Json = alt(stamp["s"] if stamp is not None else None, "comment")
            events.append((sha, fromdateiso8601(idx(c, "created_at")), None))
        n = 0
        cur: Json = None
        t = 0
        round1: list[Json] = []
        for sha, when, rid in sort_by(events, lambda e: e[1]):
            if not _same_head(sha, cur) or when - t > round_gap:
                n += 1
                cur = sha
            t = when
            if n == 1 and rid is not None:
                round1.append(rid[1])
    except JqError:
        return Rounds(None, "the reviews feed did not parse")
    try:
        heads: list[Json] = [
            alt(idx(r, "commit_id"), "")
            for r in raw
            if login_is(r, rev)
            and idx(r, "submitted_at") is not None
            and idx(r, "state") in ("COMMENTED", "CHANGES_REQUESTED")
        ]
        head_count = str(len([h for h in unique(heads) if h != ""]))
    except JqError:
        head_count = "?"
    size = first_round_findings(ctx, pr, round1) if first else None
    return Rounds(n, f"{n} round(s) of {rev} findings over {head_count} head(s)", size)


def _same_head(a: Json, b: Json) -> bool:
    if cmp(a, b) == 0:
        return True
    if a is None or b is None or a == "" or b == "":
        return False
    return startswith(a, b) or startswith(b, a)


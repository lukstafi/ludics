"""The review checkpoint's hold on ``merge`` (ludics#1242, ludics#1412), and the posted form it reads.

A wave's review checkpoint (issue-wave's ``wave review``, fleetworker/wavereview.py) posts a second
reviewer's review on the PR when it opens (``at-open``) and, after a blocking one — or after any
head advance on a measurement-accepted task (``acceptance: measurement``, ludics#1412) — again
before the merge (``confirm``). ``merge`` reads the PR's checkpoint posts before every merge
attempt and REFUSES (exit 1) when the checkpoint holds the head being merged; ``wavedrive`` applies
the same ``hold_of`` policy over local posted review records at hand-back. ``--over-checkpoint
<reason>`` merges over a hold, posting the reason on the PR just before the merge call; nothing
goes over it silently, and nothing goes over a read that did not answer (exit 3, retried).

THE POSTED FORM, which wavereview.py writes and this module owns (``headed``, ``heading``,
``LABEL_SUFFIX``, ``parse_verdict``): a PR comment whose last non-blank line is the existing #1242
footer ``(Posted by the wave coordinator, <label> review checkpoint)`` written by
``pr-review.sh comment --coordinator '<label> review checkpoint'``, whose last non-blank line above
the footer is the verdict line (THE VERDICT below), and whose first non-blank line is:
  - Standard (ordinary) checkpoint:
      ``### Review checkpoint (<kind>): head <sha8>``
  - Measurement-accepted checkpoint (ludics#1412):
      ``### Review checkpoint (<kind>, measurement): head <sha40>``
  In both forms ``<kind>`` is ``at-open`` or ``confirm``. Keeping the existing #1242 footer suffix
  unchanged ensures (a) no ordinary reviewer label (such as ``GPU measurement``) can collide with a
  measurement checkpoint, and (b) un-upgraded ``pr-review.sh merge`` readers still recognise the
  comment as a checkpoint post and fail closed on the measurement heading rather than failing open.

THE BOUNDARY, a fail-closed allowlist. Read: the PR's issue comments (REST
``issues/<pr>/comments``, every page; a page that is not a list of comments, or a read that does
not answer, is UNREAD, exit 3, never "no checkpoint"), in the order GitHub lists them (creation).
A CHECKPOINT POST is a comment whose last non-blank line, stripped, starts with ``(Posted by the
wave coordinator, `` and ends with `` review checkpoint)``; every other comment is not read further,
the coordinator's other posts (footer without the suffix) included. Of a checkpoint post:
  - recognised headings (first non-blank line, trailing whitespace stripped) are ONLY the two exact
    forms above (``<sha8>`` = 8 lowercase hex digits for standard; ``<sha40>`` = 40 lowercase hex
    digits for measurement);
  - any other heading (unknown kind or modifier, wrong SHA length, uppercase hex, extra text) makes
    the post an at-open BLOCKING one (preserving ``measurement=True`` when the malformed heading
    line carries ``, measurement``): what it was is unknown, and the doubt holds the merge
    (``--over-checkpoint`` or a later matching confirm releases it);
  - a verdict that does not read is blocking (THE VERDICT's own rule).

THE HOLD (``hold_of(posts, head, *, require_measurement=False)``):
  - Standard PR (``require_measurement`` is False and no post on the PR carries measurement):
    none when the PR has no at-open post, or when neither the newest at-open post nor a confirm after
    it blocks (a confirm over a finding of owed evidence, evidence.py, can block after a clean
    at-open, #1966); otherwise cleared iff the newest confirm post AFTER that at-open post whose heading
    names ``head`` (``head.startswith(post.head)``) does not block. A confirm for another head, or
    one posted before the newest at-open, never counts.
  - Measurement-gated PR (``require_measurement`` is True or any post on the PR carries
    measurement): head-bound on the exact 40-hex ``head``:
    - When confirms exist after the newest at-open post (or with no at-open post), the newest
      confirm controls: cleared iff it is non-blocking, carries measurement acceptance, and its
      40-hex head equals ``head`` exactly.
    - When no confirm exists after the newest at-open post, cleared iff that at-open post is
      non-blocking, carries measurement acceptance, and its 40-hex head equals ``head`` exactly.
    - Any blocking/unreadable post, any head advance past the last clearing checkpoint, any
      ordinary (non-measurement) confirm, or (when ``require_measurement=True``, as in
      ``wavedrive``'s hand-back audit) zero posted checkpoints holds.
  - Recovery/override boundary: ``pr-review.sh merge`` reads GitHub issue comments only (never
    local wave manifests or boards, which live on the coordinator's box), so a PR with zero
    checkpoint posts is not held by ``merge``; ``wavedrive`` flags zero-checkpoint merges on
    hand-back using the board row and prep manifest. ``--over-checkpoint <reason>`` is the sole
    explicit override on ``merge``, posting the reason and hold before the merge call, and never
    bypasses an unread comments read (exit 3).
Not read: who posted (a wave posts from the maintainer's account, so the author tells nothing, and
the form is trusted as the wave's: it is a guard against forgetting, not against forging), PR
bodies, edits, reactions, and the review's prose.

THE VERDICT, a fail-closed grammar. The review's last non-blank line, trailing blanks dropped, is
the verdict line when it is, whole, one of
    VERDICT: clean                                      (or with counts, 0 blocking)
    VERDICT: suggestions                                (or with counts, 0 blocking)
    VERDICT: blocking (<n> blocking, <m> suggestions)   (the counts required)
with decimal counts of at most nine digits, and ``suggestion`` read as ``suggestions`` at any count (#1448:
``(7 blocking, 1 suggestion)``). Only the blocking count decides: more than zero blocks. Anything else is
``unreadable``, which blocks.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from ludics.prreview.comment import FOOTER_OPENING
from ludics.prreview.core import GhOk, GhSession, fail, json_stream

LABEL_SUFFIX = " review checkpoint"
KINDS = ("at-open", "confirm")
ACCEPTANCES = ("measurement",)
COMMENT_ID = re.compile(r"(?:#issuecomment-|/issues/comments/)([1-9][0-9]*)\Z")
HEADING = re.compile(
    r"### Review checkpoint \((at-open|confirm)\): head ([0-9a-f]{8})"
    r"|### Review checkpoint \((at-open|confirm), (measurement)\): head ([0-9a-f]{40})"
)
VERDICT = re.compile(r"VERDICT: (clean|suggestions|blocking)(?: \((0|[1-9][0-9]{0,8}) blocking, (0|[1-9][0-9]{0,8}) suggestions?\))?")


def comment_id(url: str) -> int | None:
    """Numeric GitHub issue-comment ID from an HTML (``#issuecomment-<id>``) or REST (``/issues/comments/<id>``) URL."""
    match = COMMENT_ID.search(url)
    return int(match.group(1)) if match else None


def heading(kind: str, sha: str, acceptance: str = "") -> str:
    """A checkpoint post's first line, as the reviewer is told to write it and HEADING reads it."""
    if acceptance == "":
        return f"### Review checkpoint ({kind}): head {sha[:8]}"
    if acceptance == "measurement":
        return f"### Review checkpoint ({kind}, measurement): head {sha}"
    raise ValueError(f"unknown acceptance {acceptance!r}")


def headed(kind: str, sha: str, review: str, acceptance: str = "", evidence: Sequence[str] = ()) -> str:
    """The review as posted: its first non-blank line is ``heading(kind, sha, acceptance)``, the
    reviewer's own first line kept below it when it is not that line, so what a merge reads is the
    head, kind and acceptance mode reviewed, never the reviewer's typing of them. The lines of
    ``evidence`` (evidence.py) stand right below the heading and a blank line always parts them from the
    reviewer's text, so none the reviewer typed joins them."""
    first = heading(kind, sha, acceptance)
    body = review.lstrip("\n")
    top, _, rest = body.partition("\n")
    if top.rstrip() != first:
        rest = body
    return "\n".join([first, *evidence, "", rest.lstrip("\n")])


@dataclass(frozen=True)
class Verdict:
    word: str  # clean, suggestions, blocking or unreadable
    blocking: int
    suggestions: int
    line: str  # the verdict line as written; "" when none was read

    @property
    def blocks(self) -> bool:
        return self.word == "unreadable" or self.blocking > 0


UNREADABLE = Verdict("unreadable", 0, 0, "")


def parse_verdict(review: str) -> Verdict:
    """THE VERDICT (the header)."""
    lines = [line.rstrip() for line in review.split("\n") if line.strip()]
    found = VERDICT.fullmatch(lines[-1]) if lines else None
    if found is None:
        return UNREADABLE
    word, counted = found.group(1), found.group(2) is not None
    blocking, suggestions = (int(found.group(2)), int(found.group(3))) if counted else (0, 0)
    if (word == "blocking" and not counted) or (word != "blocking" and blocking > 0):
        return UNREADABLE
    return Verdict(word, blocking, suggestions, lines[-1])


@dataclass(frozen=True)
class Post:
    """One checkpoint post: its URL, its kind and head as its heading reads ("" for both when it
    does not), its verdict, and its acceptance mode ("measurement" or "")."""

    url: str
    kind: str
    head: str
    verdict: Verdict
    acceptance: str = ""

    @property
    def measurement(self) -> bool:
        return self.acceptance == "measurement"

    @property
    def at_open(self) -> bool:
        return self.kind != "confirm"  # an unread heading is taken as at-open (the boundary)

    @property
    def blocks(self) -> bool:
        return not self.kind or self.verdict.blocks  # an unread heading is taken as blocking too

    def matches_head(self, head: str) -> bool:
        if not self.head:
            return False
        if self.measurement:
            return len(self.head) == 40 and head == self.head
        return head.startswith(self.head)

    def said(self) -> str:
        if self.kind:
            what = (f"{self.kind}, measurement at {self.head}" if self.measurement
                    else f"{self.kind} at {self.head[:8]}")
        else:
            kind = "measurement at-open review" if self.measurement else "at-open review"
            what = f"with an unreadable heading, taken as a blocking {kind}"
        line = self.verdict.line or "no readable verdict line, taken as blocking"
        return f"{what} ({self.url}: {line})"


def is_footer(line: str) -> bool:
    line = line.strip()
    return line.startswith(f"{FOOTER_OPENING}, ") and line.endswith(f"{LABEL_SUFFIX})")


def post_of(url: str, body: str) -> Post | None:
    """The comment as a checkpoint post (the boundary), or None when it is none."""
    lines = [line for line in body.split("\n") if line.strip()]
    if not lines or not is_footer(lines[-1]):
        return None
    first = lines[0].rstrip()
    found = HEADING.fullmatch(first)
    if found is None:
        kind, head = "", ""
        acceptance = "measurement" if ", measurement" in first else ""
    elif found.group(4) is not None:
        kind, head, acceptance = found.group(3), found.group(5), found.group(4)
    else:
        kind, head, acceptance = found.group(1), found.group(2), ""
    return Post(url, kind, head, parse_verdict("\n".join(lines[:-1])), acceptance)


def read_comments(session: GhSession, repo: str, pr: str) -> list[tuple[str, str]]:
    """Every issue comment on the PR as ``(url, body)``, oldest first, for this hold and evidence.py's;
    exit 3 when they do not read whole."""
    result = session.retry("read", ["api", "--paginate", f"repos/{repo}/issues/{pr}/comments?per_page=100"])
    unread = f"NOT merging {repo}#{pr}: its comments could not be read"
    if not isinstance(result, GhOk):
        fail(3, f"{unread} ({session.err_line()}), so whether its review checkpoint or evidence it owes"
             " holds the merge is unknown — not 'no checkpoint'. Retry.")
    pages = json_stream(result.stdout)
    comments: list[tuple[str, str]] = []
    for page in pages or [None]:
        if not isinstance(page, list):
            fail(3, f"{unread}: a page of issues/{pr}/comments is not a list of comments. Retry.")
        for item in cast(list[Any], page):
            body: Any = cast(dict[str, Any], item).get("body") if isinstance(item, dict) else None
            url: Any = cast(dict[str, Any], item).get("html_url") if isinstance(item, dict) else None
            if not isinstance(body, str) or not isinstance(url, str):
                fail(3, f"{unread}: a comment on it carries no body or URL. Retry.")
            comments.append((url, body))
    return comments


def posts_of(comments: list[tuple[str, str]]) -> list[Post]:
    """The checkpoint posts among ``read_comments``' answer, in its order."""
    return [post for url, body in comments if (post := post_of(url, body)) is not None]


def hold_of(posts: list[Post], head: str, *, require_measurement: bool = False) -> str | None:
    """THE HOLD (the header): why the checkpoint holds a merge of ``head``, or None."""
    measurement = require_measurement or any(post.measurement for post in posts)
    opened = [i for i, post in enumerate(posts) if post.at_open]
    if not measurement:
        blocking = next((post for post in posts[opened[-1]:] if post.blocks), None) if opened else None
        if blocking is None:
            return None
        what = "the newest at-open review" if blocking.at_open else "a confirm after the at-open review"
        confirms = [post for post in posts[opened[-1] + 1:] if post.kind == "confirm" and post.matches_head(head)]
        if confirms and not confirms[-1].blocks:
            return None
        if confirms:
            after_msg = f"the confirm for this head is not cleared: {confirms[-1].said()}"
        else:
            others = [post for post in posts[opened[-1] + 1:] if post.kind == "confirm"]
            after_msg = (f"no confirm after it names this head (the newest names another head, {others[-1].head[:8]})"
                         if others else "no confirm has been posted after it")
        return f"{what} is blocking, {blocking.said()}, and {after_msg}"
    if not opened:
        confirms = [post for post in posts if post.kind == "confirm"]
        if confirms and not confirms[-1].blocks and confirms[-1].measurement and confirms[-1].matches_head(head):
            return None
        if confirms:
            latest = confirms[-1]
            if latest.blocks:
                return f"measurement acceptance holds: no at-open review is posted, and the newest confirm is not cleared: {latest.said()}"
            if not latest.measurement:
                return (f"measurement acceptance holds: no at-open review is posted, and the newest confirm does not carry"
                        f" measurement acceptance: {latest.said()}")
            return (f"measurement acceptance is head-bound: no at-open review is posted, and the newest confirm names another head"
                    f" ({latest.said()}, does not match {head})")
        return f"measurement acceptance holds: no measurement review checkpoint has been posted for head {head}"
    at_open = posts[opened[-1]]
    after = [post for post in posts[opened[-1] + 1:] if post.kind == "confirm"]
    if after:
        latest = after[-1]
        if not latest.blocks and latest.measurement and latest.matches_head(head):
            return None
        if latest.blocks:
            why = (f"the confirm for this head is not cleared: {latest.said()}" if latest.matches_head(head)
                   else f"the newest confirm is not cleared: {latest.said()}")
        elif not latest.measurement:
            why = f"the newest confirm does not carry measurement acceptance: {latest.said()}"
        else:
            why = f"head moved past the last clearing checkpoint ({latest.said()}, does not match {head})"
        if at_open.blocks:
            return f"the newest at-open review is blocking, {at_open.said()}, and {why}"
        return f"measurement acceptance is head-bound: {why}"
    if not at_open.blocks and at_open.measurement and at_open.matches_head(head):
        return None
    if at_open.blocks:
        return f"the newest at-open review is blocking, {at_open.said()}, and no confirm has been posted after it"
    if not at_open.measurement:
        return (f"measurement acceptance holds: the newest at-open review does not carry measurement acceptance"
                f" ({at_open.said()}), and no measurement confirm has been posted after it")
    return (f"measurement acceptance is head-bound: the PR head {head} moved past the clearing at-open review"
            f" ({at_open.said()}), and no confirm has been posted after it")

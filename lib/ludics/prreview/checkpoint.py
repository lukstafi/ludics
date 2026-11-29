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
``label_suffix``, ``parse_verdict``):
  - Standard (ordinary) checkpoint:
      first non-blank line: ``### Review checkpoint (<kind>): head <sha8>``
      last non-blank line:  ``(Posted by the wave coordinator, <label> review checkpoint)``
  - Measurement-accepted checkpoint (ludics#1412):
      first non-blank line: ``### Review checkpoint (<kind>, measurement): head <sha40>``
      last non-blank line:  ``(Posted by the wave coordinator, <label> measurement review checkpoint)``
  In both forms ``<kind>`` is ``at-open`` or ``confirm``, and the last non-blank line above the
  footer is the verdict line (THE VERDICT below). Placing ``, measurement`` and ``<sha40>`` in the
  heading ensures un-upgraded ``pr-review.sh`` readers fail closed as an unreadable heading until
  refreshed; carrying ``measurement review checkpoint)`` in the footer preserves the measurement
  opt-in even when a tagged post's heading is malformed.

THE BOUNDARY, a fail-closed allowlist. Read: the PR's issue comments (REST
``issues/<pr>/comments``, every page; a page that is not a list of comments, or a read that does
not answer, is UNREAD, exit 3, never "no checkpoint"), in the order GitHub lists them (creation).
A CHECKPOINT POST is a comment whose last non-blank line, stripped, starts with ``(Posted by the
wave coordinator, `` and ends with `` review checkpoint)`` (which includes `` measurement review
checkpoint)``); every other comment is not read further, the coordinator's other posts (footer
without the suffix) included. Of a checkpoint post:
  - recognised headings (first non-blank line, trailing whitespace stripped) are ONLY the two exact
    forms above (``<sha8>`` = 8 lowercase hex digits for standard; ``<sha40>`` = 40 lowercase hex
    digits for measurement), and heading and footer must agree on measurement vs standard;
  - any other heading (unknown kind or modifier, wrong SHA length, uppercase hex, extra text, or a
    heading/footer mismatch on measurement) makes the post an at-open BLOCKING one (carrying
    measurement if either heading or footer carried it): what it was is unknown, and the doubt
    holds the merge (``--over-checkpoint`` or a later matching confirm releases it);
  - a verdict that does not read is blocking (THE VERDICT's own rule).

THE HOLD (``hold_of(posts, head, *, require_measurement=False)``):
  - Standard PR (``require_measurement`` is False and no post on the PR carries measurement):
    identical to #1242 — none when the PR has no at-open post, or when the newest at-open post does
    not block; otherwise cleared iff the newest confirm post AFTER that at-open post is non-blocking
    and names ``head`` (``head.startswith(post.head)``). A later blocking confirm withdraws
    clearance; a confirm posted before the newest at-open never counts.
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
with decimal counts of at most nine digits. Only the blocking count decides: more than zero blocks. Anything else is
``unreadable``, which blocks.
"""

import re
from dataclasses import dataclass
from typing import Any, cast

from ludics.prreview.comment import FOOTER_OPENING
from ludics.prreview.core import GhOk, GhSession, fail, json_stream

LABEL_SUFFIX = " review checkpoint"
MEASUREMENT_LABEL_SUFFIX = " measurement review checkpoint"
KINDS = ("at-open", "confirm")
ACCEPTANCES = ("measurement",)
HEADING = re.compile(
    r"### Review checkpoint \((at-open|confirm)\): head ([0-9a-f]{8})"
    r"|### Review checkpoint \((at-open|confirm), (measurement)\): head ([0-9a-f]{40})"
)
VERDICT = re.compile(r"VERDICT: (clean|suggestions|blocking)(?: \((0|[1-9][0-9]{0,8}) blocking, (0|[1-9][0-9]{0,8}) suggestions\))?")


def label_suffix(acceptance: str = "") -> str:
    """The coordinator-footer suffix for ``acceptance`` ("" or "measurement")."""
    if acceptance == "":
        return LABEL_SUFFIX
    if acceptance == "measurement":
        return MEASUREMENT_LABEL_SUFFIX
    raise ValueError(f"unknown acceptance {acceptance!r}")


def heading(kind: str, sha: str, acceptance: str = "") -> str:
    """A checkpoint post's first line, as the reviewer is told to write it and HEADING reads it."""
    if acceptance == "":
        return f"### Review checkpoint ({kind}): head {sha[:8]}"
    if acceptance == "measurement":
        return f"### Review checkpoint ({kind}, measurement): head {sha}"
    raise ValueError(f"unknown acceptance {acceptance!r}")


def headed(kind: str, sha: str, review: str, acceptance: str = "") -> str:
    """The review as posted: its first non-blank line is ``heading(kind, sha, acceptance)``, the
    reviewer's own first line kept below it when it is not that line, so what a merge reads is the
    head, kind and acceptance mode reviewed, never the reviewer's typing of them."""
    first = heading(kind, sha, acceptance)
    body = review.lstrip("\n")
    return body if body.split("\n", 1)[0].rstrip() == first else f"{first}\n\n{body}"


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


def is_measurement_footer(line: str) -> bool:
    line = line.strip()
    return line.startswith(f"{FOOTER_OPENING}, ") and line.endswith(f"{MEASUREMENT_LABEL_SUFFIX})")


def post_of(url: str, body: str) -> Post | None:
    """The comment as a checkpoint post (the boundary), or None when it is none."""
    lines = [line for line in body.split("\n") if line.strip()]
    if not lines or not is_footer(lines[-1]):
        return None
    footer_measurement = is_measurement_footer(lines[-1])
    found = HEADING.fullmatch(lines[0].rstrip())
    if found is None:
        kind, head, acceptance = "", "", ("measurement" if footer_measurement else "")
    elif found.group(4) is not None:
        if footer_measurement:
            kind, head, acceptance = found.group(3), found.group(5), found.group(4)
        else:
            kind, head, acceptance = "", "", "measurement"
    elif footer_measurement:
        kind, head, acceptance = "", "", "measurement"
    else:
        kind, head, acceptance = found.group(1), found.group(2), ""
    return Post(url, kind, head, parse_verdict("\n".join(lines[:-1])), acceptance)


def read_posts(session: GhSession, repo: str, pr: str) -> list[Post]:
    """Every checkpoint post on the PR, oldest first; exit 3 when the comments do not read whole."""
    result = session.retry("read", ["api", "--paginate", f"repos/{repo}/issues/{pr}/comments?per_page=100"])
    unread = f"NOT merging {repo}#{pr}: its comments could not be read"
    if not isinstance(result, GhOk):
        fail(3, f"{unread} ({session.err_line()}), so whether its review checkpoint holds the merge is unknown"
             " — not 'no checkpoint'. Retry.")
    pages = json_stream(result.stdout)
    posts: list[Post] = []
    for page in pages or [None]:
        if not isinstance(page, list):
            fail(3, f"{unread}: a page of issues/{pr}/comments is not a list of comments. Retry.")
        for item in cast(list[Any], page):
            body: Any = cast(dict[str, Any], item).get("body") if isinstance(item, dict) else None
            url: Any = cast(dict[str, Any], item).get("html_url") if isinstance(item, dict) else None
            if not isinstance(body, str) or not isinstance(url, str):
                fail(3, f"{unread}: a comment on it carries no body or URL. Retry.")
            post = post_of(url, body)
            if post is not None:
                posts.append(post)
    return posts


def hold_of(posts: list[Post], head: str, *, require_measurement: bool = False) -> str | None:
    """THE HOLD (the header): why the checkpoint holds a merge of ``head``, or None."""
    measurement = require_measurement or any(post.measurement for post in posts)
    opened = [i for i, post in enumerate(posts) if post.at_open]
    if not measurement:
        if not opened or not posts[opened[-1]].blocks:
            return None
        at_open = posts[opened[-1]]
        after = [post for post in posts[opened[-1] + 1:] if post.kind == "confirm"]
        if after and not after[-1].blocks and after[-1].matches_head(head):
            return None
        if after and after[-1].matches_head(head):
            after_msg = f"the confirm for this head is not cleared: {after[-1].said()}"
        elif after:
            same = [post for post in after if post.matches_head(head)]
            if same and not same[-1].blocks:
                after_msg = f"a later confirm withheld clearance: {after[-1].said()}"
            else:
                after_msg = f"no confirm after it names this head (the newest names another head, {after[-1].head[:8]})"
        else:
            after_msg = "no confirm has been posted after it"
        return f"the newest at-open review is blocking, {at_open.said()}, and {after_msg}"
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

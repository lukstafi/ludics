"""When was a PR's head pushed, on GitHub's clock (ludics#1623, #2034)?

A commit's date is the committer's: ahead of GitHub's clock, or long before the push. The PR's
timeline dates a force push only: a plain push is a ``committed`` event there, with the commit's own
dates and no other. The head repository's activity log dates every update of a branch.

BOUNDARY, a fail-closed allowlist. A time only when the NEWEST update of the head's branch, a branch
creation included, left it at exactly this head, and its timestamp is a GitHub one. Everything else
has no time and says why: a failed read, a head whose repository or branch the PR does not name (a
deleted fork), a log with no update, a newer update than this head (a branch deleted after its merge
is one), a timestamp that does not read. No other clock stands in for it here; a caller that has
another bound states it. Not read: older updates, one of which may have left the branch at this head
and dates an earlier stay there.
"""

from dataclasses import dataclass

from ludics.prreview.clock import is_stamp, to_second
from ludics.prreview.core import GhFailed, GhOk, GhSession, GhUnanswered
from ludics.prreview.shtext import encode_ref, tab_fields

# The newest update of a branch: the commit it left the branch at, and GitHub's own time of it.
PUSH_JQ = '.[0] | [(.after // "-"), (.timestamp // "-")] | @tsv'


@dataclass(frozen=True)
class Push:
    """When a head was pushed, to the second, or "" and ``why`` it does not read. ``failed`` is the
    read's own failure, None when it answered or was not made."""

    at: str = ""
    why: str = ""
    failed: GhFailed | GhUnanswered | None = None


def read_push(session: GhSession, repo: str, branch: str, sha: str) -> Push:
    """The push of ``sha`` to ``branch`` of ``repo``, the PR's HEAD repository: one read."""
    if not sha or not branch or not repo:
        return Push(why="the PR names no head repository and branch to read it from")
    result = session.retry("read", [
        "api", f"repos/{repo}/activity?ref=refs/heads/{encode_ref(branch)}&per_page=1", "--jq", PUSH_JQ,
    ])
    if not isinstance(result, GhOk):
        return Push(why=session.err_line() or "the activity log did not answer", failed=result)
    after, at = tab_fields(result.stdout, 2)
    if after in ("", "-"):
        return Push(why=f"{repo}'s activity log has no update of the branch")
    if after != sha:
        return Push(why=f"the branch's newest update in {repo}'s activity log left it at {after[:7]}, not this head")
    if not is_stamp(at):
        return Push(why=f"{repo}'s activity log gives it no readable time")
    return Push(at=to_second(at))

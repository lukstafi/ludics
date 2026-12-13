"""``pr-review.sh body <pr> <file>``: replace the PR's description with the file's content, over REST.

Ported from the shell's ``cmd_body`` (ludics-lite#403's first forwarded subcommand).

Why REST: ``gh pr edit --body-file`` rides GraphQL, and on lukstafi/ocannl-staging it fails
outright with the classic Projects deprecation error whatever is being edited (2026-09: a worker's
PR bodies went through a hand-typed ``gh api -X PATCH`` instead). The REST endpoint touches nothing
but the fields sent. A FILE and not an argument, because a body is multi-paragraph Markdown full of
backticks; and not stdin, because gh reads ``@-`` once, so a gateway retry would send the spent
remainder as the new body. No agent marker: the body is the PR's own text, not a reply.

A PATCH SETS the body rather than adding to anything, so repeating it cannot post anything twice,
and it is sent under the READ policy, as ``resolve``'s idempotent mutation is: an ambiguous failure
is retried on the backoff, where the write policy stops at it because a repeated POST posts twice. The case that called for it
(wave 2026-10-14): GitHub answered the PATCH with an empty body, gh printed only its JSON decoder's
``unexpected end of JSON input`` -- no ``gh:``, no HTTP status -- and two runs eight seconds
apart both stopped at exit 3, landing nothing, while the same PATCH by hand went through nine
seconds after the second. The payload
was never the cause: gh reads the file itself (``-F body=@file``), byte for byte. Since
ludics-lite#612 the PATCH carries ``--include``, so such an answer is classified by the status line
gh still prints (``core.gh_unreadable_answer``): a gateway's 502/503 changed nothing, another
4xx is the API's rejection, a 403 or 429 the quota's, and a 2xx, a 500 or a 504 stays ambiguous.

The read-back (ludics#1722): a PATCH that "succeeded" is not taken on trust. Twenty-odd wave
workers lost a body edit to ``gh pr edit`` without noticing, and the checkpoint then asked for a
change they believed made. So the PATCH asks for the stored body with the URL
(``--jq '{html_url, body}'``), and ``body`` compares it with the file before it says done. The
PATCH's own answer is the read: it is the pull request as GitHub stored it after the edit, in the
same round trip, where a separate GET could be served by a replica that has not seen the write yet
and report a difference that is not there. The comparison forgives exactly two things, which a
store may change without changing the text: CRLF against LF line endings, and trailing newlines.
Anything else -- a byte dropped, a line cut, a different body altogether -- is a mismatch.

Stdout: the PR's URL, and nothing else, printed only once the stored body is the file's. Exit: 0
done; 1 the API rejected it (a 4xx), or GitHub stored a body that is not the file's (the message
names the first line and column that differ); 2 usage; 3 not done (a gateway or quota refusal on
every attempt) or ambiguous (an attempt failed in a way that does not say whether it landed, and
none confirmed it; or the PATCH answered without a stored body to compare).
"""

import json
import os
import shlex
from typing import assert_never, cast

from ludics import cli
from ludics.prreview.core import (
    GhFailed,
    GhOk,
    GhUnanswered,
    GhSession,
    api_rejection,
    die,
    gh_unreadable_answer,
    fail,
    pr_arg,
)

_SPACE_BYTES = frozenset(b" \t\n\r\f\v")

def _why(session: GhSession) -> str:
    """The last failure, and what it means when gh could not read GitHub's answer's body: its
    status, read off the header block ``--include`` prints (ludics-lite#612), or unknown when
    there was none to read."""
    err_line = session.err_line()
    if session.recovered_status() is not None:
        return (
            f"{err_line} -- gh's JSON decoder: GitHub's answer had no readable body, and the"
            " status is its status line's"
        )
    if gh_unreadable_answer(err_line):
        return (
            f"{err_line} -- gh's JSON decoder: GitHub sent no readable answer, so its HTTP status"
            " is unknown"
        )
    return err_line


def _has_content(path: str) -> bool:
    """``grep -q '[^[:space:]]' <file>``: a byte that is not whitespace. Unreadable reads as
    empty, as grep's failure did."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return False
    return any(byte not in _SPACE_BYTES for byte in data)


def _normalised(text: str) -> str:
    """What the read-back compares: CRLF line endings as LF, and no trailing newline."""
    return text.replace("\r\n", "\n").rstrip("\n")


_CLIP = 60


def _clip(line: str, col: int) -> str:
    """The part of ``line`` around column ``col`` (0-based), as Python spells a string, so a tab,
    a lone CR or a stray control byte shows as what it is."""
    start = max(0, col - _CLIP // 3)
    part = line[start:start + _CLIP]
    return ("..." if start else "") + repr(part) + ("..." if start + _CLIP < len(line) else "")


def _difference(sent: str, stored: str) -> str | None:
    """Where the stored body first differs from the file's text, both normalised; None when they
    are the same."""
    sent, stored = _normalised(sent), _normalised(stored)
    if sent == stored:
        return None
    if not stored:
        return "in having none: GitHub stored an EMPTY body"
    ours, theirs = sent.split("\n"), stored.split("\n")
    for number, (mine, kept) in enumerate(zip(ours, theirs), 1):
        if mine != kept:
            col = next((i for i, (a, b) in enumerate(zip(mine, kept)) if a != b), min(len(mine), len(kept)))
            return (
                f"at line {number}, column {col + 1}: the file has {_clip(mine, col)},"
                f" GitHub stored {_clip(kept, col)}"
            )
    if len(ours) > len(theirs):
        return (
            f"in length: GitHub stored {len(theirs)} line(s) of the file's {len(ours)}, without"
            f" {_clip(chr(10).join(ours[len(theirs):]), 0)}"
        )
    return (
        f"in length: GitHub stored {len(theirs)} line(s), the file has {len(ours)}: the stored body runs on"
        f" with {_clip(chr(10).join(theirs[len(ours):]), 0)}"
    )


def _read_file(path: str) -> str:
    """The file as gh sends it: its bytes as a JSON string, which spells bytes that are not UTF-8
    as U+FFFD (Go's json.Marshal does)."""
    with open(path, "rb") as handle:
        return handle.read().decode("utf-8", errors="replace")


def _stored(answer: str) -> tuple[str, str] | None:
    """The PATCH's answer, ``{html_url, body}``, as (url, body); None when it is not that. A
    null body is an empty one, as GitHub serves a PR with no description."""
    try:
        doc: object = json.loads(answer)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    fields = cast(dict[str, object], doc)
    url, body = fields.get("html_url"), fields.get("body")
    if body is None:
        body = ""
    if not (isinstance(url, str) and url and isinstance(body, str)):
        return None
    return url, body


def run(session: GhSession, args: list[str]) -> int:
    if len(args) != 2:
        die(
            f"usage: body <pr> <file> — got {len(args)} argument(s). The new body is read from",
            "the file, whole; write it there first.",
        )
    pr, path = args
    if path == "-":
        die(
            "body: '-' (stdin) is refused — a retry after a gateway refusal would",
            "read stdin again and find it spent. Write the body to a file.",
        )
    if not (os.path.isfile(path) and os.access(path, os.R_OK)):
        die(f"body: '{path}' is not a readable file")
    if not _has_content(path):
        die(f"body: '{path}' is empty; a PR body is not cleared through this command")
    target = pr_arg(pr, session.config.repo, session)
    repo, num = target.repo, target.num
    result = session.retry(
        "read",
        ["api", "-X", "PATCH", f"repos/{repo}/pulls/{num}", "-F", f"body=@{path}", "--jq", "{html_url, body}"],
        include=True,
    )
    match result:
        case GhOk(stdout=answer):
            stored = _stored(answer)
            if stored is None:
                fail(
                    3,
                    f"body of PR {repo}#{num}: the PATCH was answered, but not with the stored body, so",
                    "whether GitHub kept the file's text is unknown. It sets the body whole, so repeating",
                    "the same command is safe.",
                )
            url, kept = stored
            try:
                sent = _read_file(path)
            except OSError as e:
                fail(3, f"body of PR {repo}#{num} was set, but {shlex.quote(path)} could not be read again to"
                        f" compare: {e}. Read the stored body with `gh api repos/{repo}/pulls/{num} --jq .body`.")
            difference = _difference(sent, kept)
            if difference is not None:
                fail(
                    1,
                    f"body of PR {repo}#{num} is NOT the file's: the PATCH was accepted, and the body GitHub",
                    f"stored differs from {shlex.quote(path)} {difference}. (CRLF line endings and trailing",
                    f"newlines are not differences.) Read it with `gh api repos/{repo}/pulls/{num} --jq .body`.",
                )
            cli.emit(url)
            return 0
        case GhUnanswered():
            if session.unclear_attempts() > 0:
                fail(
                    3,
                    f"body of PR {repo}#{num} failed AMBIGUOUSLY on all {session.config.api_attempts}"
                    f" attempts (last: {_why(session)}). The edit may or may not have landed;",
                    "it sets the body whole, so repeating the same command is safe.",
                )
            fail(
                3,
                f"body of PR {repo}#{num} was not updated — the API refused it at the gateway on all",
                f"{session.config.api_attempts} attempts ({session.err_line()}). Nothing was changed, so retry.",
            )
        case GhFailed():
            # A rejection answers only the attempt it ended: an earlier one that failed unclearly
            # may have set the body, so the outcome is still open, and still safe to repeat.
            if session.unclear_attempts() > 0:
                fail(
                    3,
                    f"body of PR {repo}#{num} failed AMBIGUOUSLY: an earlier attempt's outcome is unknown",
                    f"and the last was refused ({session.err_line()}). The edit may or may not have landed;",
                    "it sets the body whole, so repeating the same command is safe.",
                )
            if api_rejection(session.err_line()):
                fail(
                    1,
                    f"body of PR {repo}#{num} was REJECTED, not dropped: {session.err_line()}.",
                    "Retrying prints the same thing — check the PR number, the repo and the token's access.",
                )
            fail(
                3,
                f"body of PR {repo}#{num} failed AMBIGUOUSLY: {_why(session)}. The edit may or may not",
                "have landed; it sets the body whole, so repeating the same command is safe.",
            )
        case _:
            assert_never(result)

"""``pr-review.sh body <pr> <file> [--allow-close]``: replace the PR's description with the file's content, over REST.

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
change they believed made. So ``body`` reads the PATCH's answer whole -- through ``--jq .``,
the identity: gh still decodes the answer, so an empty or cut-off 200 stays its decoder's failure
and is repeated as above, while a field the answer lacks stays absent (a projection such as
``{html_url, body}`` would turn a missing ``body`` into a null, an empty description) -- and
compares its ``body`` with the file before it says done. The PATCH's own answer is the read: it is the pull request as GitHub stored it after the edit, in the
same round trip, where a separate GET could be served by a replica that has not seen the write yet
and report a difference that is not there. The comparison forgives exactly two things, which a
store may change without changing the text: CRLF against LF line endings, and trailing newlines.
Anything else -- a byte dropped, a line cut, a different body altogether -- is a mismatch. The
file is read once, before the PATCH, by the reader ``reply --body-file`` uses
(``reply.read_body_file``, which states what it refuses, exit 2 with nothing sent): gh would send
bytes that are not UTF-8 as U+FFFD, and GitHub accepts a NUL and stores the text without it, so
either would replace the description with altered text before the comparison could say so (#1781).
What gh sends, on every attempt, is a private snapshot of the bytes read and checked then, removed
when the command ends: gh opens its ``@file`` afresh on each attempt, and a caller rewriting its
scratch file during a backoff (truncating it first) would otherwise have the retry send other text,
or none.

An outcome the PATCH leaves open (#1781) -- an attempt failed ambiguously and none confirmed it, or
the answer held no stored body -- is settled by ONE read of the pull request, under the read policy:
a body that is the file's, by the comparison above, is done, exit 0. Any other answer, or none,
settles nothing and stays exit 3: a replica that has not seen the write shows the old text, so its
lag costs a false 3. The read says what the PR holds, not which edit put it there. A 4xx with no
unclear attempt before it, and a gateway or quota refusal on every attempt, changed nothing and are
not read back.

The closing-keyword gate (ludics#390): before anything is sent, the file is read with
``closekw.scan``, the reading ``merge`` warns with (``scan.py``'s header states its boundary), and
any finding -- a keyword binding two references in one sentence, a negated mention, a keyword with
a reference in a quoted or fenced line -- refuses with exit 1, naming each, with nothing written.
``merge``'s warning comes too late to act on: a negated mention written through ``body`` closed
lukstafi/invargent#439 while the warning sat in a backgrounded merge log. It refuses whatever the
PR's base: a stacked PR is retargeted to the default branch when the one below it merges, and its
body binds then. ``--allow-close`` sends the file as it is, for a body whose every listed issue is
meant to close; a lone ``Closes #N`` is no finding and needs no flag.

Stdout: the PR's URL, and nothing else, printed only once the stored body is the file's. Exit: 0
done, by the PATCH's own answer or by the read that settled it; 1 the API rejected it (a 4xx), or
the PATCH's answer holds a body that is not the file's (the message names the first line and column
that differ), or the closing-keyword gate refused the file (nothing was sent); 2 usage, or a file
the reader refuses; 3 not done (a gateway or quota refusal on every attempt) or ambiguous (the PATCH
left the outcome open, and the read after it did not show the file's text).
"""

import json
import os
import shlex
import tempfile
from typing import assert_never, cast

from ludics import cli
from ludics.prreview import closekw, scan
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
    warn,
)
from ludics.prreview.reply import read_body_file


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


def _stored(answer: str) -> tuple[str, str] | None:
    """A PATCH's or a GET's answer, the pull request as stored, as (url, body); None when it is not
    an object with a url and a ``body`` field. A null body is an empty one, as GitHub serves a PR
    with no description; an absent one says nothing, and is None."""
    try:
        doc: object = json.loads(answer)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    fields = cast(dict[str, object], doc)
    if "body" not in fields:
        return None
    url, body = fields.get("html_url"), fields["body"]
    if body is None:
        body = ""
    if not (isinstance(url, str) and url and isinstance(body, str)):
        return None
    return url, body


def _remove(snapshot: str) -> None:
    try:
        os.unlink(snapshot)
    except OSError:
        pass


def _snapshot(data: bytes) -> str:
    """A private copy of the checked bytes, for gh to read on every attempt (see the header). A
    write that fails once the file exists (a full disk, on the write or the flush at close)
    removes it before refusing: the copy never outlives the command, whichever way it ends."""
    try:
        fd, snapshot = tempfile.mkstemp(prefix="pr-review-body.", suffix=".md")
    except OSError as error:
        die(f"body: no snapshot of the file could be made ({error.strerror}); nothing was sent")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except OSError as error:
        _remove(snapshot)
        die(f"body: no snapshot of the file could be written ({error.strerror}); nothing was sent")
    return snapshot


def _refuse_closing_keywords(repo: str, num: str, path: str, sent: str) -> None:
    """The closing-keyword gate (see the header): exit 1 on any finding, before anything is sent."""
    findings = closekw.scan(sent, repo, plain=False)
    if not findings:
        return
    fail(
        1,
        f"body of PR {repo}#{num} was NOT sent: {shlex.quote(path)} closes issues it does not look like it",
        "closes (the closing-keyword reading `merge` warns with, here a refusal):\n"
        + "\n".join(scan.finding_lines(findings, plain=False))
        + f"\n  {scan.ADVICE} Reword the file and run `body` again, or add --allow-close when every issue"
        " listed is meant to close when the PR merges.",
    )


def run(session: GhSession, args: list[str]) -> int:
    allow_close = "--allow-close" in args
    args = [arg for arg in args if arg != "--allow-close"]
    if len(args) != 2:
        die(
            f"usage: body <pr> <file> [--allow-close] — got {len(args)} argument(s). The new body is read from",
            "the file, whole; write it there first.",
        )
    pr, path = args
    sent = read_body_file("body", path, option="")
    target = pr_arg(pr, session.config.repo, session)
    if not allow_close:
        _refuse_closing_keywords(target.repo, target.num, path, sent)
    snapshot = _snapshot(sent.encode("utf-8"))
    try:
        return _patch(session, target.repo, target.num, path, snapshot, sent)
    finally:
        _remove(snapshot)


def _settle(session: GhSession, repo: str, num: str, path: str, sent: str, unsettled: str) -> int:
    """The one read that settles an outcome the PATCH left open (see the header): 0 when it shows
    the file's text, and otherwise ``unsettled`` with what it showed, exit 3. ``unsettled`` is
    written before the read, which starts the session's last-failure record again."""
    result = session.retry("read", ["api", f"repos/{repo}/pulls/{num}", "--jq", "."], include=True)
    stored = _stored(result.stdout) if isinstance(result, GhOk) else None
    if stored is None:
        why = "its answer held none" if isinstance(result, GhOk) else session.err_line()
        seen = f"A read of the PR after it did not show the stored body ({why})."
    else:
        url, kept = stored
        difference = _difference(sent, kept)
        if difference is None:
            warn(f"body of PR {repo}#{num}: the PATCH's outcome was unclear, and a read of the PR shows the file's text")
            cli.emit(url)
            return 0
        seen = (
            f"A read of the PR after it shows a body that differs from {shlex.quote(path)} {difference}"
            " (a read can lag an edit)."
        )
    fail(
        3,
        f"{unsettled} {seen} The edit may or may not have landed;",
        "it sets the body whole, so repeating the same command is safe.",
    )


def _patch(session: GhSession, repo: str, num: str, path: str, snapshot: str, sent: str) -> int:
    result = session.retry(
        "read",
        ["api", "-X", "PATCH", f"repos/{repo}/pulls/{num}", "-F", f"body=@{snapshot}", "--jq", "."],
        include=True,
    )
    match result:
        case GhOk(stdout=answer):
            stored = _stored(answer)
            if stored is None:
                return _settle(
                    session, repo, num, path, sent,
                    f"body of PR {repo}#{num}: the PATCH was answered, but not with the stored body.",
                )
            url, kept = stored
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
                return _settle(
                    session, repo, num, path, sent,
                    f"body of PR {repo}#{num} failed AMBIGUOUSLY on all {session.config.api_attempts}"
                    f" attempts (last: {_why(session)}).",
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
                return _settle(
                    session, repo, num, path, sent,
                    f"body of PR {repo}#{num} failed AMBIGUOUSLY: an earlier attempt's outcome is unknown"
                    f" and the last was refused ({session.err_line()}).",
                )
            if api_rejection(session.err_line()):
                fail(
                    1,
                    f"body of PR {repo}#{num} was REJECTED, not dropped: {session.err_line()}.",
                    "Retrying prints the same thing — check the PR number, the repo and the token's access.",
                )
            return _settle(
                session, repo, num, path, sent,
                f"body of PR {repo}#{num} failed AMBIGUOUSLY: {_why(session)}.",
            )
        case _:
            assert_never(result)

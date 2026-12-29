"""``pr-review.sh retry [--read [--budgeted]|--write] [gh] <gh args...>``: any other gh call, under this script's
retry policy, instead of a hand-rolled loop.

Ported from the shell's ``cmd_retry`` (ludics-lite#403). The 2026-08-17 outage had a session
hand-rolling ``for i in 1 2 3`` around ``gh pr comment`` and ``gh pr merge`` five separate times.
The default is the WRITE policy (gateway refusals only, so a merge or a comment cannot be sent twice
from an ambiguous error); ``--read`` opts into the broader one for a plain GET. A leading ``gh``,
as a caller pastes it, is tolerated. ``run watch`` is never forwarded to gh: it is the quiet await
in ``runwatch``.

``--read --budgeted`` puts the read inside the polling budget (budget.py), for a caller that polls:
``fleet-worker.sh prs`` reads on every heartbeat (#1628). A standing quota hold then stops the call,
and a quota refusal sets the hold. Without it a caller's call is outside the budget, ``run watch``
excepted, which has its own way in and takes no ``--budgeted``. The hold is github.com's, and any process on
the host may probe the endpoint it names, from any directory: so only the forms ``budgeted_form`` lists are
taken, and any other, or a GH_HOST naming another server, is refused with exit 2; the call itself is sent to
github.com whatever server gh would default to. When the budget stopped the read, exit 3
comes with ``held_line`` and the reason as stdout's one line, so the caller can say which 3 it got.

The caller's arguments are classified as a CALLER's (``GhSession.retry_caller``): gh refusing them
on a command path that runs nothing but gh's own parse and API calls (``gh_api_only_command``,
ludics-lite#452) sent nothing, so it is a usage error on the first attempt; on any other path (an
alias, an extension, a subcommand that runs git) the same line is not read as gh's. The list holds
for gh 2.46.0 and newer, so each call but ``run watch``, which reads no list, asks the installed gh's
version once: an older gh is refused with exit 2 before anything is sent, and one whose version
cannot be read has its command sent and read as unlisted (``gh_meets_minimum``, #505).

A listed path's answer gh WITHHOLDS for the terminal escape sequences in it (a job's log read
without ``--allow-escape-sequences``) is the caller's call to fix too, though the request did reach
GitHub: it was read as transport, retried four times and reported UNKNOWN (post-wave-3 task 8).

Stdout: gh's own, on success; else nothing but ``held_line``'s, where the budget stopped a
``--budgeted`` read. Exit: 0 done; 1 the API rejected it (a 4xx, or a GraphQL error no retry can change,
ludics-lite#422, or under --read a NOT_FOUND, ludics-lite#663, or a page limit,
#707); 2 usage, or a gh older than 2.46.0, or gh refused the arguments and sent nothing, or gh
withheld the answer for want of ``--allow-escape-sequences``; 3 the API never answered, or a write
failed ambiguously, a NOT_FOUND or a page limit included (another field of it may have landed) -- the outcome is UNKNOWN, never a
failure of the command's job.
"""

import re
from collections.abc import Sequence
from typing import assert_never

from ludics import cli
from ludics.prreview import runwatch
from ludics.prreview.budget import held_line
from ludics.prreview.core import (
    GhArgsRefused,
    GhFailed,
    GhOk,
    GhOutputWithheld,
    GhSession,
    GhUnanswered,
    Mode,
    api_rejection,
    die,
    fail,
    gh_api_only_command,
    gh_meets_minimum,
    graphql_fixed_answer,
    graphql_ran_fixed,
)

_ENDPOINT = re.compile(r"graphql|repos/[^{}\s]+")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# A later word that could name another repository or server: gh takes the last one given.
_RETARGET = re.compile(r"--(hostname|repo)(=|$)|-[A-Za-z]*R")


def budgeted_form(args: Sequence[str]) -> bool:
    """The closed list of calls ``--budgeted`` takes: ``api graphql ...``, ``api repos/<path> ...``
    (no ``{owner}``-style placeholder, which gh fills from the cwd or GH_REPO) and
    ``pr list --repo <owner/name> ...``, with no later word naming a repository or a server."""
    match args:
        case ["api", path, *rest]:
            placed = _ENDPOINT.fullmatch(path)
        case ["pr", "list", "--repo", repo, *rest]:
            placed = _REPO.fullmatch(repo)
        case _:
            return False
    return placed is not None and not any(_RETARGET.match(word) for word in rest)


def run(session: GhSession, args: list[str]) -> int:
    mode: Mode = "write"
    budgeted = False
    rest = list(args)
    if rest[:1] == ["--read"]:
        mode = "read"
        rest = rest[1:]
        if rest[:1] == ["--budgeted"]:
            budgeted = True
            rest = rest[1:]
    elif rest[:1] == ["--write"]:
        rest = rest[1:]
    if rest[:1] == ["--budgeted"]:
        die("retry: --budgeted goes once, right after --read: only a read can join the polling budget")
    if rest[:1] == ["gh"]:
        rest = rest[1:]
    if not rest:
        die("usage: retry [--read [--budgeted]] <gh args...>")
    if budgeted and not budgeted_form(rest):
        die("retry: --budgeted takes `api graphql ...`, `api repos/<path> ...` with no {placeholder}, or",
            "`pr list --repo <owner/name> ...`, and no other word naming a repository or a host: the quota",
            "hold it joins is github.com's. Nothing was sent; without --budgeted any gh call goes through.")
    if rest[:2] == ["run", "watch"]:
        return runwatch.run(session, rest[2:])
    listed = gh_meets_minimum(session) and gh_api_only_command(rest)
    result = session.retry_caller(mode, rest, listed=listed, budgeted=budgeted)
    command = rest[0]
    err = session.err_line()
    match result:
        case GhOk(stdout=out):
            cli.emit(out)
            return 0
        case GhArgsRefused():
            die(
                f"gh {command} refused its own arguments and sent nothing: {err}. That is a usage",
                "error in the command, not an API answer and not transport — re-sending it prints the same",
                "refusal, and nothing reached GitHub, so fix the arguments and run it again.",
            )
        case GhOutputWithheld():
            die(
                f"gh {command} withheld GitHub's answer: {err}. Not transport and not GitHub's answer",
                "about the request: re-sending it prints the same refusal. The request was sent and",
                "answered, so a write it carried is not to be repeated; for a read (a job's log), re-run",
                "it with --allow-escape-sequences and keep the raw output in a file rather than on a",
                "terminal.",
            )
        case GhUnanswered():
            if budgeted and session.quota_stopped():
                cli.say(held_line("retry", err))
                fail(3, f"gh {command}: the polling budget stopped this read: {err}. Its answer is UNKNOWN;",
                     "the same hold stops the next budgeted read, so sending it again sooner changes nothing.")
            fail(
                3,
                f"gh {command} did not go through after {session.config.api_attempts} attempts ({err});",
                "the API never answered, so the outcome is UNKNOWN — confirm the state before retrying a",
                "write, and never report the command as having failed to do its job.",
            )
        case GhFailed():
            # A NOT_FOUND or a page limit is the fact only for a read: its document ran, so a
            # write's other fields may have landed.
            ran_fixed = mode == "read" and graphql_ran_fixed(err)
            if api_rejection(err) or graphql_fixed_answer(err) or ran_fixed:
                fail(1, f"gh {command} was rejected: {err}")
            fail(
                3,
                f"gh {command} failed AMBIGUOUSLY: {err}. Not a gateway refusal, so a write may have",
                "landed and this did not repeat it — confirm the state (over REST) before retrying.",
            )
        case _:
            assert_never(result)

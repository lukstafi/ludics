"""``scripts/py -m ludics.prreview [--repo owner/name] <subcommand> <args...>``

What pr-review.sh's forward runs for every subcommand, with the same arguments and the shell's
resolved constants in the environment (``PY_FORWARD_VARS``). The shell has already taken its own
``--repo`` off and moved a ``-C <dir>`` given before the subcommand to just after it; both are
accepted here too (``leading_options``) so the module can be run directly.

Adding a subcommand: a module ``ludics/prreview/<name>.py`` with ``run(session, args) -> int``,
a ``case "<name>":`` below and its name in ``PORTED``, and in pr-review.sh its name in ``main``'s
case with a ``cmd_<name>`` stub (lib/ludics/README.md); tests/test_prreview_parity.py fails until the
lists agree.
"""

import os
import sys
from collections.abc import Sequence

from ludics import cli, proc
from ludics.prreview import budget
from ludics.prreview.clock import clock_from_env, plain_sleep
from ludics.prreview.core import PROG, GhSession, die, github_tool, load_config

PORTED = (
    "body", "reply", "resolve", "comment", "retry", "poll", "status", "rounds", "checks", "merge",
    "base", "watch", "merge-build", "lease-preflight", "local-review", "rerun", "advisory-reds", "scan",
    "run-evidence",
)
# Entry points for the suites, which pr-review.sh's command line does not route to (see status.py).
INTERNAL = ("status-state", "status-line")


def _merge_tool(name: str, args: Sequence[str]) -> proc.Completed:
    if tuple(args[:2]) == ("pr", "merge"):
        # Merge reads the exact CLI preflight line, even when the caller forces gh colour.
        return github_tool(name, args, {"NO_COLOR": "1", "CLICOLOR_FORCE": "0"})
    return github_tool(name, args)


# The subcommands that take ``-C <dir>``, the clone they read; pr-review.sh's CHECKOUT_VERBS.
CHECKOUT_VERBS = ("merge", "merge-build", "local-review")


def leading_options(argv: Sequence[str]) -> tuple[str | None, list[str]]:
    """The ``--repo`` and ``-C <dir>`` before the subcommand, in either order and once each: the
    repo given (None when none), and the words with a ``-C`` moved to just after the subcommand,
    where its parser reads it (ludics#1759: ``pr-review.sh -C <wt> merge <pr> --wait`` exited 2 for
    six workers of one wave). pr-review.sh's ``main`` does the same, with the same refusals."""
    args = list(argv)
    repo: str | None = None
    clone: str | None = None
    while args:
        if args[0] == "--repo" or args[0].startswith("--repo="):
            if repo is not None:
                die("--repo is given twice before the subcommand; give it once")
            if args[0] == "--repo":
                if len(args) < 2 or not args[1]:
                    die("--repo owner/name")
                repo, args = args[1], args[2:]
            else:
                repo, args = args[0][len("--repo=") :], args[1:]
        elif args[0] == "-C":
            if clone is not None:
                die("-C is given twice before the subcommand; give it once")
            if len(args) < 2 or not args[1]:
                die("-C needs a directory, the clone of the PR's repository:"
                    " pr-review.sh merge -C <worktree> <owner/name#N> --wait")
            clone, args = args[1], args[2:]
        else:
            break
    if clone is None:
        return repo, args
    sub = args[0] if args else ""
    if sub in CHECKOUT_VERBS:
        # A second -C after the subcommand is its parser's to refuse: only it knows which words
        # are option values (``local-review --out -C`` names a directory called -C).
        return repo, [sub, "-C", clone, *args[1:]]
    die(f"-C <dir> names the clone for merge, merge-build and local-review only; {sub or 'no subcommand'}"
        " takes none (run it from that directory)")


def dispatch(argv: list[str]) -> int:
    env = dict(os.environ)
    repo, args = leading_options(argv)
    if repo is not None:
        env["REPO"] = repo
        env["LUDICS_PR_REPO_FLAG"] = "1"
        env["LUDICS_PR_REPO_WORD"] = "--repo" if "--repo" in argv[: len(argv) - len(args)] else "--repo="
    config = load_config(env)
    # The polling budget every subcommand's own calls share (its knobs validated here, for every
    # subcommand, as the shell validated them when it was sourced). The observer lock a command
    # takes is released however it ends.
    shared = budget.from_env(env, clock_from_env(env))
    session = GhSession(
        config, run=_merge_tool if args[:1] == ["merge"] else None,
        sleep=plain_sleep(env), budget=shared,
    )
    try:
        return _run(session, args, env)
    finally:
        shared.release()


def _run(session: GhSession, args: list[str], env: dict[str, str]) -> int:
    sub = args[0] if args else ""
    rest = args[1:]
    match sub:
        case "body":
            from ludics.prreview import body

            return body.run(session, rest)
        case "scan":
            from ludics.prreview import scan

            return scan.run(session, rest)
        case "reply":
            from ludics.prreview import reply

            return reply.run(session, rest)
        case "resolve":
            from ludics.prreview import resolve

            return resolve.run(session, rest)
        case "comment":
            from ludics.prreview import comment

            return comment.run(session, rest)
        case "retry":
            from ludics.prreview import retry

            return retry.run(session, rest)
        case "poll":
            from ludics.prreview import poll

            return poll.run(session, rest)
        case "status":
            from ludics.prreview import status

            return status.run(session, rest)
        case "rounds":
            from ludics.prreview import rounds

            return rounds.run(session, rest)
        case "status-state":
            from ludics.prreview import status

            return status.run_state(session, rest)
        case "status-line":
            from ludics.prreview import status

            return status.run_line(session, rest)
        case "checks":
            from ludics.prreview import checks

            return checks.run(session, rest)
        case "merge":
            from ludics.prreview import merge

            return merge.run(session, rest)
        case "merge-build":
            from ludics.prreview import mergedry

            return mergedry.run(session, rest)
        case "lease-preflight":
            from ludics.prreview import leasepreflight

            return leasepreflight.run(rest)
        case "run-evidence":
            from ludics.prreview import runevidence

            return runevidence.run(session, rest)
        case "local-review":
            from ludics.prreview import localreview

            return localreview.run(rest)
        case "rerun":
            from ludics.prreview import rerun

            return rerun.run(session, rest)
        case "advisory-reds":
            from ludics.prreview import advisoryreds

            return advisoryreds.run(session, rest)
        case "base":
            from ludics.prreview import base

            return base.run(session, rest)
        case "watch":
            from ludics.prreview import watch

            return watch.run(session, rest, env)
        case _:
            die(
                f"'{sub}' is not a subcommand ported to Python (ported: {' '.join(PORTED)});",
                "run it through pr-review.sh, which serves every subcommand.",
            )


def main() -> int:
    return cli.main(PROG, dispatch)


if __name__ == "__main__":
    sys.exit(main())

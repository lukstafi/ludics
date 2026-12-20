"""The pinned lease for an exclusively owned wave branch (ludics#1642).

Read only the newest exact "update by push" in this clone's refs/remotes/origin/<branch>
reflog. Git shares it across worktrees, so a fetch can move the tip and a push from another
worktree is indistinguishable from ours. This assumes the usual origin mapping, one writer
and an intact reflog. No inference from HEAD, the current tip or a remote query.
"""

from ludics import cli, proc
from ludics.fleetworker.identity import die
from ludics.fleetworker.registry import OBJECT_ID, ref_name_ok


def cmd_last_pushed(args: list[str]) -> int:
    if len(args) != 1 or not ref_name_ok(args[0]):
        die("usage: fleet-worker.sh last-pushed <branch>")
    ref = f"refs/remotes/origin/{args[0]}"
    # A revision walk alone can resolve a local branch named refs/remotes/origin/<branch>
    # when the actual tracking ref is missing. Require the literal log first.
    if proc.run_tool("git", ["reflog", "exists", ref], timeout=30).rc:
        cli.exit_with(1, f"last-pushed: no readable reflog for {ref}")
    done = proc.run_tool(
        "git",
        ["rev-list", "--walk-reflogs", "--max-count=1", "--basic-regexp",
         "--grep-reflog=^update by push$", ref, "--"],
        timeout=30,
    )
    sha = done.stdout.removesuffix("\n")
    if done.rc or not OBJECT_ID.fullmatch(sha):
        cli.exit_with(1, f"last-pushed: cannot find a recorded push to {ref}")
    cli.say(sha)
    return 0

"""``issue-planning/scripts/plan.sh``: the git side of a planning run (ludics#2112).

A plan is ``plans/<core>.md`` on ``main`` of the repository checked out at ``~/self-improve``, whose
remote is ``origin``. A run HOLDS a plan by the ref ``refs/planning/<core>`` on origin: only a push
that finds the ref as it expects it can create, move or delete it, so one run at a time has it,
whatever box each is on. The ref's commit is the claim, its subject names the box, and its age is
that commit's. A claim of ``DEAD`` seconds or more is a dead run's and may be taken over.

- ``claim <core>``: take the plan and print the claim and ``tree: <path>``, a worktree of
  ``origin/main`` made after the claim, so that it holds whatever an earlier run landed. The core
  and the claim are recorded with the tree, in its git directory; the next two take the tree alone
  and refuse a directory without that record, the served checkout included.
- ``release <tree>``: end without publishing. It deletes the ref where it is still this claim.
- ``publish <tree> <message file>``: commit the plan, push it to ``main`` and delete the ref, all in
  one atomic push. Where ``main`` moved and the plan did not, it rebases and pushes again. Where the
  plan moved too (a hand edit), it prints that edit, leaves both changes merged and uncommitted in
  the tree, and publishes nothing: a person or an agent reads them, and calls again. A call again is
  safe after every exit that leaves the tree.
- ``serve <core>``: fast-forward ``~/self-improve`` where it is on ``main``, then compare the file
  there, byte for byte, with the plan on ``origin/main``, fetched again after the merge. The bytes and not ``git
  diff``, which passes over a file it was told to ignore or never checked out. Whatever keeps the
  comparison from being made is a failure, and nothing is repaired.

A push that fails is never read by its message: the refs are read again, and they decide. So an
answer that was lost, or a push killed at ``NET_TIMEOUT``, is found out as the success it was.

THE BOUNDARY. ``serve`` speaks of this box at that moment: not of another box's copy, nor of a plan
published after the fetch. A ``release`` whose push went through unanswered finds no ref, as after a
takeover that has ended, and says LOST. A run killed outright leaves its claim (for ``DEAD``) and its
tree. What the plan says, and whether the core is a project's, is the caller's.

WHAT IT WRITES, and nothing else: the refs above; a new directory in the temp directory; inside that
tree, its git directory's ``RECORD`` and the plan file (where it merges a hand edit); and
``~/self-improve`` through ``git fetch``, ``worktree`` and ``merge --ff-only``, which refuses where
another session's commits or edits are in the way. A plan file that is not a regular file is refused.

Exit: 0 done; 1 not done, or not known to be; 2 usage, or a tree or file it does not take, with
nothing pushed; 3 HELD, another run has the plan; 4 LOST, another run took this one for dead, and the tree
is removed; 5 EDITED, the hand edit above.
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, replace
from typing import NoReturn

from ludics import cli, proc
from ludics.fs import require_regular
from ludics.shellquote import shell_quote
from ludics.trackedfiles import git_env, resolve_git_root

PROG = "plan.sh"
USAGE = "usage: plan.sh claim <core> | release <tree> | publish <tree> <message file> | serve <core>"
# A run takes well under an hour.
DEAD = 7200
# A git that never answers would leave the run with no verdict at all.
NET_TIMEOUT = 120.0
RECORD = "ludics-plan-claim"
CORE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MARKER = re.compile(rb"^(<{7}|>{7}) ", re.MULTILINE)


class GitFailed(Exception):
    """A git command that did not answer as it had to, with its own words."""


@dataclass(frozen=True)
class Run:
    """One run's claim and tree. ``base`` is the commit of ``main`` the tree's work stands on, so a
    HEAD that differs from it is this run's own commit."""

    core: str
    claim: str
    base: str
    tree: str

    @property
    def ref(self) -> str:
        return claim_ref(self.core)

    @property
    def path(self) -> str:
        return plan_path(self.core)


def claim_ref(core: str) -> str:
    return f"refs/planning/{core}"


def plan_path(core: str) -> str:
    return f"plans/{core}.md"


# --- git ------------------------------------------------------------------------------------------


def _git(where: str, *args: str, timeout: float | None = None) -> proc.Completed:
    # A caller's GIT_DIR and the like would outrank -C and send a push elsewhere.
    return proc.run_tool("git", ["-C", where, *args], env=git_env(), stdin=subprocess.DEVNULL, timeout=timeout)


def _failure(args: tuple[str, ...], done: proc.Completed) -> GitFailed:
    return GitFailed(f"git {args[0]} failed ({done.rc}): {(done.stderr or done.stdout).strip()}")


def _out(where: str, *args: str, timeout: float | None = None) -> str:
    done = _git(where, *args, timeout=timeout)
    if done.rc != 0:
        raise _failure(args, done)
    return done.stdout


def _line(where: str, *args: str) -> str:
    return _out(where, *args).rstrip("\n")


def _yes(where: str, *args: str) -> bool:
    """A command that answers by 0 or 1. Any other status is no answer."""
    done = _git(where, *args)
    if done.rc not in (0, 1):
        raise _failure(args, done)
    return done.rc == 0


def _names(where: str, *args: str) -> set[str]:
    return {name for name in _out(where, *args, "-z").split("\0") if name}


def fetch_main(where: str) -> str:
    """``origin/main`` as it is now. The commit is returned, since another session's fetch moves the
    tracking ref under a later read."""
    _out(where, "fetch", "--quiet", "origin", "+refs/heads/main:refs/remotes/origin/main", timeout=NET_TIMEOUT)
    return _line(where, "rev-parse", "--verify", "refs/remotes/origin/main^{commit}")


def push(where: str, *args: str) -> GitFailed | None:
    done = _git(where, "push", "--quiet", *args, timeout=NET_TIMEOUT)
    return None if done.rc == 0 else _failure(("push",), done)


def lease(core: str, expected: str) -> str:
    """The ref is written only while it is ``expected``; empty for a ref that must not exist."""
    return f"--force-with-lease={claim_ref(core)}:{expected}"


def read_claim(where: str, core: str) -> str:
    """The commit that holds the plan now, or nothing."""
    # ls-remote matches a name's tail, so the whole name is compared here.
    for line in _out(where, "ls-remote", "origin", claim_ref(core), timeout=NET_TIMEOUT).splitlines():
        commit, _, name = line.partition("\t")
        if name == claim_ref(core):
            return commit
    return ""


def claim_age(where: str, held: str) -> tuple[int, str]:
    """The claim's age in seconds, and its subject. By commit, never through FETCH_HEAD, which every
    run on this box shares."""
    _out(where, "fetch", "--quiet", "origin", held, timeout=NET_TIMEOUT)
    stamp, _, subject = _line(where, "log", "-1", "--format=%ct %s", held).partition(" ")
    return int(time.time()) - int(stamp), subject


# --- the run and its tree -------------------------------------------------------------------------


def checkout() -> str:
    return resolve_git_root(os.path.expanduser("~/self-improve"))


def _record(tree: str) -> str:
    return os.path.join(_line(tree, "rev-parse", "--absolute-git-dir"), RECORD)


def save(run: Run) -> None:
    with open(_record(run.tree), "w", encoding="utf-8") as f:
        json.dump(asdict(run), f)


def load(tree: str) -> Run:
    try:
        with open(_record(tree), encoding="utf-8") as f:
            run = Run(**json.load(f))
    except (GitFailed, OSError, ValueError, TypeError):
        cli.exit_with(2, f"{shell_quote(tree)} is no tree that `plan.sh claim` made; nothing was done")
    return run


def remove_tree(tree: str) -> None:
    done = _git(checkout(), "worktree", "remove", "--force", tree)
    if done.rc != 0:
        cli.note(PROG, f"the tree {shell_quote(tree)} is still there: {done.stderr.strip()}")


def lost(run: Run, holder: str) -> NoReturn:
    who = "it has ended"
    if holder:
        try:
            age, subject = claim_age(run.tree, holder)
            who = f"its claim is {subject!r}, {age} s old"
        except GitFailed:
            who = f"its claim is {holder}"
    remove_tree(run.tree)
    cli.exit_with(4, f"LOST: another run took this one for dead and holds the plan of {run.core} ({who}). Nothing of",
                  "yours was published, and the tree is removed. Stop here: report that run, and that its plan may not",
                  "be published yet")


# --- the commands ---------------------------------------------------------------------------------


def claim(core: str) -> int:
    repo = checkout()
    main = fetch_main(repo)
    # The random word keeps two runs of one second from making the same commit, which both would hold.
    mine = _line(repo, "commit-tree", "-p", main, "-m",
                 f"planning {core}: {socket.gethostname()}, {uuid.uuid4()}", f"{main}^{{tree}}")
    expected, dead = "", ""
    failed: GitFailed | None = None
    for _ in range(4):
        failed = push(repo, lease(core, expected), "origin", f"{mine}:{claim_ref(core)}")
        if failed is None:
            break
        try:
            holder = read_claim(repo, core)
            if holder == mine:
                failed = None
                break
            if not holder:  # that run has just ended
                expected, dead = "", ""
                continue
            age, dead = claim_age(repo, holder)
        except GitFailed as unread:
            cli.exit_with(1, f"the claim is not known to be yours: {failed}; then {unread}. Plan nothing, and report",
                          "this error and that a claim may stand for two hours")
        if age < DEAD:
            cli.exit_with(3, f"HELD: another run is at work on the plan of {core}: {dead!r}, {age} s old. Stop here,",
                          "edit nothing, and report that claim")
        expected = holder
    if failed is not None:
        cli.exit_with(1, f"the plan of {core} could not be claimed: {failed}. Plan nothing, and report this error")
    cli.say(f"CLAIMED {core} {mine}" + (f" (taken over from a dead run: {dead!r})" if expected else ""))

    tree = ""
    try:
        base = fetch_main(repo)
        tree = os.path.realpath(tempfile.mkdtemp(prefix=f"plan-{core}."))
        _out(repo, "worktree", "add", "--quiet", "--detach", tree, base)
        save(Run(core, mine, base, tree))
    except (GitFailed, OSError) as e:
        kept = push(repo, lease(core, mine), "origin", f":{claim_ref(core)}")
        if tree:
            _git(repo, "worktree", "remove", "--force", tree)
            shutil.rmtree(tree, ignore_errors=True)
        cli.exit_with(1, f"no tree could be made: {e}. Plan nothing, and report this error; the claim",
                      "is given up" if kept is None else f"may stand for two hours ({kept})")
    cli.say(f"tree: {tree}")
    return 0


def release(tree: str) -> int:
    run = load(tree)
    failed: GitFailed | None = None
    for _ in range(2):
        failed = push(run.tree, lease(run.core, run.claim), "origin", f":{run.ref}")
        if failed is None:
            break
        try:
            holder = read_claim(run.tree, run.core)
        except GitFailed:
            continue
        if holder != run.claim:
            lost(run, holder)
    remove_tree(run.tree)
    if failed is not None:
        cli.exit_with(1, f"the claim on the plan of {run.core} was not given up: {failed}. Stop here, and report this",
                      "error and that the claim may stand for two hours")
    cli.say(f"RELEASED {run.core}")
    return 0


def _commit(run: Run, message: str) -> bool:
    """Make the tree's plan one commit on ``run.base``; False where an earlier call's commit turns
    out to have been published. That commit is kept when nothing changed since: a second one with
    the same content could not be recognised on ``main`` if the first one landed."""
    head = _line(run.tree, "rev-parse", "HEAD")
    unsaved = _out(run.tree, "status", "--porcelain", "--untracked-files=all")
    if head != run.base and _yes(run.tree, "merge-base", "--is-ancestor", head, fetch_main(run.tree)):
        if unsaved:
            cli.exit_with(1, f"an earlier call published the plan of {run.core} as {head} and gave the claim up, and what",
                          f"you changed since is only in {shell_quote(run.tree)}. Claim the plan again and carry it over")
        return False
    changed = (_names(run.tree, "diff", "--name-only", "--no-renames", "--no-ext-diff", run.base)
               | _names(run.tree, "ls-files", "--others", "--exclude-standard"))
    if others := changed - {run.path}:
        cli.exit_with(2, f"a run changes {run.path} alone, and this tree changes",
                      ", ".join(shell_quote(name) for name in sorted(others)) + "; nothing was pushed")
    if run.path not in changed:
        cli.exit_with(2, f"{run.path} is as on main, so there is nothing to publish; `plan.sh release` ends the run")
    full = os.path.join(run.tree, run.path)
    if os.path.islink(full) or not os.path.isfile(full):
        cli.exit_with(2, f"{run.path} is not a regular file; nothing was pushed")
    with open(full, "rb") as f:
        if MARKER.search(f.read()):
            cli.exit_with(2, f"{run.path} still holds conflict markers; nothing was pushed")
    if unsaved:
        if head != run.base:
            _out(run.tree, "reset", "--quiet", "--soft", run.base)
        _out(run.tree, "add", "--", run.path)
        _out(run.tree, "commit", "--quiet", "-F", message)
    return True


def _merge_edit(run: Run, main: str) -> NoReturn:
    edit = _out(run.tree, "diff", "--no-color", "--no-ext-diff", "--no-textconv", run.base, main, "--", run.path)
    ours = _line(run.tree, "rev-parse", "HEAD")
    # The record first: stopped between the two, the next call refuses the tree, where the other
    # order would let it take main's own commit for this run's published one.
    save(replace(run, base=main))
    try:
        _out(run.tree, "reset", "--quiet", "--hard", main)
    except GitFailed:
        save(run)
        raise
    args = ("cherry-pick", "--no-commit", ours)
    picked = _git(run.tree, *args)
    if picked.rc != 0 and not _out(run.tree, "ls-files", "--unmerged"):
        raise GitFailed(f"{_failure(args, picked)}; your plan is the commit {ours}")
    cli.say(edit.rstrip("\n"))
    cli.exit_with(5, f"EDITED: somebody changed {run.path} on main while you worked, as printed. Nothing is published.",
                  f"{shell_quote(os.path.join(run.tree, run.path))} now holds both changes,",
                  "with conflict markers where they meet:" if picked.rc else "merged without a conflict:",
                  "read it against that edit, which wins where the two disagree, and call publish again")


def publish(tree: str, message: str) -> int:
    run = load(tree)
    message = os.path.abspath(message)
    if not os.path.isfile(message):
        cli.exit_with(2, f"no message file at {shell_quote(message)}; nothing was pushed")
    try:
        if _commit(run, message):
            _push_plan(run)
        commit = _line(run.tree, "rev-parse", "HEAD")
    except (GitFailed, OSError) as e:
        cli.exit_with(1, f"NOT KNOWN TO BE PUBLISHED: the plan of {run.core} in {shell_quote(run.tree)}: {e}.",
                      "The same call may be made again. If it goes on failing, leave the tree, and end the report by",
                      "saying this and that the claim keeps other runs off the plan for two hours")
    remove_tree(run.tree)
    cli.say(f"PUBLISHED {run.core} {commit}")
    return 0


def _push_plan(run: Run) -> None:
    """Returns once HEAD is on ``main`` and the claim given up."""
    failed, still = GitFailed("main moved at every push"), 0
    for _ in range(10):
        push_failed = push(run.tree, "--atomic", lease(run.core, run.claim), "origin", "HEAD:refs/heads/main",
                           f":{run.ref}")
        if push_failed is None:
            return
        failed = push_failed
        try:
            # The claim first: read after main, a claim that this very push gave up in between
            # would look lost.
            holder, main = read_claim(run.tree, run.core), fetch_main(run.tree)
        except GitFailed as unread:
            failed, holder, main = GitFailed(f"{failed}; then {unread}"), run.claim, run.base
        if _yes(run.tree, "merge-base", "--is-ancestor", "HEAD", main):
            return
        if holder != run.claim:
            lost(run, holder)
        if main == run.base:
            still += 1
            if still == 2:
                break
        elif _yes(run.tree, "diff-tree", "-r", "--quiet", run.base, main, "--", run.path):
            args = ("rebase", "--quiet", "--onto", main, run.base)
            done = _git(run.tree, *args)
            if done.rc != 0:
                _git(run.tree, "rebase", "--abort")
                raise _failure(args, done)
            run = replace(run, base=main)
            save(run)
        else:
            _merge_edit(run, main)
    raise failed


def serve(core: str) -> int:
    repo, path = checkout(), plan_path(core)
    in_the_way: list[str] = []
    try:
        main = fetch_main(repo)
        branch = _line(repo, "branch", "--show-current")
        if branch != "main":
            in_the_way.append(f"the checkout is on {shell_quote(branch) if branch else 'no branch'}")
        else:
            args = ("merge", "--quiet", "--ff-only", "--no-autostash", main)
            merged = _git(repo, *args)
            if merged.rc != 0:
                in_the_way.append(str(_failure(args, merged)))
            main = fetch_main(repo)
        published = _out(repo, "cat-file", "blob", f"{main}:{path}")
        served = os.path.join(repo, path)
        require_regular(served)
        with open(served, "rb") as f:
            if proc.decode(f.read()) == published:
                cli.say(f"SERVED {core}: this box's {path} is the one on origin/main, {main}")
                return 0
        in_the_way.append(f"{path} differs from the one on origin/main")
    except (GitFailed, OSError) as e:
        in_the_way.append(str(e))
    cli.exit_with(1, f"NOT KNOWN TO BE SERVED: the plan of {core} on this box: {'; '.join(in_the_way)}.",
                  "Repair nothing, and report this")


def run(argv: list[str]) -> int:
    try:
        match argv:
            case ["-h" | "--help"]:
                cli.say(USAGE)
                return 0
            case ["claim", core] if CORE.fullmatch(core):
                return claim(core)
            case ["release", tree]:
                return release(tree)
            case ["publish", tree, message]:
                return publish(tree, message)
            case ["serve", core] if CORE.fullmatch(core):
                return serve(core)
            case _:
                cli.exit_with(2, USAGE)
    except GitFailed as e:
        cli.exit_with(1, f"{e}. Plan nothing, and report this error")


if __name__ == "__main__":
    sys.exit(cli.main(PROG, run))

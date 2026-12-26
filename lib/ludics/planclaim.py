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
- ``publish <tree> <message file>``: put the plan file on ``main`` as one commit and delete the ref, in
  one atomic push. Where the plan on ``main`` changed since the run read it (a hand edit), it prints
  that edit, merges it into the plan file, and publishes nothing: a person or an agent reads the two,
  and calls again. A call again is safe after every exit that leaves the tree.
- ``serve <core>``: fast-forward ``~/self-improve`` where it is on ``main``, then compare the file
  there, byte for byte, with the plan on ``origin/main``, fetched again after the merge. The bytes
  and not ``git diff``, which passes over a file it was told to ignore or never checked out. Whatever
  keeps the comparison from being made is a failure, and nothing is repaired.

THE PLAN FILE IS THE ONLY WORK IN THE TREE. ``publish`` makes its commit from ``main`` as it is then and
the bytes of that file, in an index of its own, and never moves the tree's HEAD or index: so it can
commit no other file, needs no rebase, and has no half-done git operation to come back to. A hand
edit is shown first, then merged into the file, then recorded as seen; stopped between any two, the
next call shows and merges it again. No filter or attribute of the repository is applied.

A push that fails is never read by its message: the refs are read again, and they decide. So an
answer that was lost, or a push killed at ``NET_TIMEOUT``, is found out as the success it was.

THE BOUNDARY. ``serve`` speaks of this box at that moment: not of another box's copy, nor of a plan
published after the fetch. A ``release`` whose push went through unanswered finds no ref, as after a
takeover that has ended, and says LOST. A tree that git will not remove (a locked one) is left, and
the last message says so; the status stays that of the publication or the release. A run killed
outright leaves its claim (for ``DEAD``) and its tree. What the plan says, and whether the core is a
project's, is the caller's.

WHAT IT WRITES, and nothing else: the refs above, and git objects; new directories in the temp
directory; inside the tree, its git directory's ``RECORD`` and the plan file (where it merges a hand
edit), each written beside itself and then moved into place; and ``~/self-improve`` through ``git
fetch``, ``worktree`` and ``merge --ff-only``, which refuses where another session's commits, edits
or ignored files are in the way. A plan file that is not a regular file is refused.

Exit: 0 done; 1 not done, or not known to be; 2 usage, or a tree or file it does not take, with
nothing pushed; 3 HELD, another run has the plan; 4 LOST, another run took this one for dead;
5 EDITED, the hand edit above.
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
from collections.abc import Mapping
from contextlib import suppress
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
MARKER_SIZE = 7
# A git that never answers would leave the run with no verdict at all.
NET_TIMEOUT = 120.0
RECORD = "ludics-plan-claim"
CORE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MARKER = re.compile(rf"^(<{{{MARKER_SIZE}}}|>{{{MARKER_SIZE}}}) ", re.MULTILINE)


class GitFailed(Exception):
    """A git command that did not answer as it had to, with its own words."""


@dataclass(frozen=True)
class Run:
    """One run's claim and tree. ``base`` is the commit of ``main`` whose plan the run has read, and
    ``sent`` every commit it tried to push: one of them on ``main`` is the plan published, whatever
    the push said."""

    core: str
    claim: str
    base: str
    tree: str
    sent: tuple[str, ...] = ()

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


def _git(where: str, *args: str, stdin: bytes | None = None, extra: Mapping[str, str] | None = None,
         timeout: float | None = None) -> proc.Completed:
    # A caller's GIT_DIR and the like would outrank -C and send a push elsewhere.
    return proc.run_tool("git", ["-C", where, *args], env={**git_env(), **(extra or {})},
                         stdin=subprocess.DEVNULL if stdin is None else stdin, timeout=timeout)


def _failure(args: tuple[str, ...], done: proc.Completed) -> GitFailed:
    return GitFailed(f"git {args[0]} failed ({done.rc}): {(done.stderr or done.stdout).strip()}")


def _out(where: str, *args: str, stdin: bytes | None = None, extra: Mapping[str, str] | None = None) -> str:
    done = _git(where, *args, stdin=stdin, extra=extra)
    if done.rc != 0:
        raise _failure(args, done)
    return done.stdout


def _line(where: str, *args: str, stdin: bytes | None = None, extra: Mapping[str, str] | None = None) -> str:
    return _out(where, *args, stdin=stdin, extra=extra).rstrip("\n")


def _ask(where: str, *args: str) -> str:
    """A read of origin, which a passing failure is allowed once."""
    done = _git(where, *args, timeout=NET_TIMEOUT)
    if done.rc != 0:
        done = _git(where, *args, timeout=NET_TIMEOUT)
    if done.rc != 0:
        raise _failure(args, done)
    return done.stdout


def _yes(where: str, *args: str) -> bool:
    """A command that answers by 0 or 1. Any other status is no answer."""
    done = _git(where, *args)
    if done.rc not in (0, 1):
        raise _failure(args, done)
    return done.rc == 0


def fetch_main(where: str) -> str:
    """``origin/main`` as it is now. The commit is returned, since another session's fetch moves the
    tracking ref under a later read."""
    _ask(where, "fetch", "--quiet", "origin", "+refs/heads/main:refs/remotes/origin/main")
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
    for line in _ask(where, "ls-remote", "origin", claim_ref(core)).splitlines():
        commit, _, name = line.partition("\t")
        if name == claim_ref(core):
            return commit
    return ""


def claim_age(where: str, held: str) -> tuple[int, str]:
    """The claim's age in seconds, and its subject. By commit, never through FETCH_HEAD, which every
    run on this box shares."""
    _ask(where, "fetch", "--quiet", "origin", held)
    stamp, _, subject = _line(where, "log", "-1", "--format=%ct %s", held).partition(" ")
    return int(time.time()) - int(stamp), subject


def plan_at(where: str, commit: str, core: str) -> str | None:
    """The plan's text in ``commit``, byte for byte (``proc.decode``), or None where it has none."""
    entry = _out(where, "ls-tree", "-z", "--full-tree", commit, "--", plan_path(core))
    if not entry:
        return None
    return _out(where, "cat-file", "blob", entry.partition("\t")[0].split()[2])


# --- the run and its tree -------------------------------------------------------------------------


def checkout() -> str:
    return resolve_git_root(os.path.expanduser("~/self-improve"))


def _record(tree: str) -> str:
    return os.path.join(_line(tree, "rev-parse", "--absolute-git-dir"), RECORD)


def _replace(path: str, text: str) -> None:
    """Whole or not at all: a full disk must not cost the plan it was writing over."""
    beside = f"{path}.new"
    try:
        with open(beside, "wb") as f:
            f.write(encode(text))
        os.replace(beside, path)
    except OSError:
        with suppress(OSError):
            os.remove(beside)
        raise


def encode(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def save(run: Run) -> None:
    _replace(_record(run.tree), json.dumps(asdict(run)))


def load(tree: str) -> Run:
    try:
        with open(_record(tree), encoding="utf-8") as f:
            fields = json.load(f)
        sent = tuple(fields.pop("sent"))
        return Run(**fields, sent=sent)
    except (GitFailed, OSError, ValueError, TypeError, KeyError):
        cli.exit_with(2, f"{shell_quote(tree)} is no tree that `plan.sh claim` made; nothing was done")


def remove_tree(tree: str) -> str:
    """What became of the tree, for the last message."""
    done = _git(checkout(), "worktree", "remove", "--force", tree)
    if done.rc == 0:
        return "the tree is removed"
    return f"THE TREE {shell_quote(tree)} IS STILL THERE, report it: {done.stderr.strip()}"


def lost(run: Run, holder: str) -> NoReturn:
    who = "it has ended"
    if holder:
        try:
            age, subject = claim_age(run.tree, holder)
            who = f"its claim is {subject!r}, {age} s old"
        except GitFailed:
            who = f"its claim is {holder}"
    tree = remove_tree(run.tree)
    cli.exit_with(4, f"LOST: another run took this one for dead and holds the plan of {run.core} ({who}). Nothing of",
                  "yours was published. Stop here: report that run, and that its plan may not be published yet;", tree)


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
    tree = remove_tree(run.tree)
    if failed is not None:
        cli.exit_with(1, f"the claim on the plan of {run.core} was not given up: {failed}. Stop here, and report this",
                      "error and that the claim may stand for two hours;", tree)
    cli.say(f"RELEASED {run.core}; {tree}")
    return 0


def _read_plan(run: Run) -> str:
    """The plan file, once it is fit to publish."""
    # Two letters and a blank before each name; no rename makes an entry of two names.
    entries = _out(run.tree, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").split("\0")
    if others := sorted({entry[3:] for entry in entries if entry} - {run.path}):
        cli.exit_with(2, f"a run changes {run.path} alone, and this tree changes",
                      ", ".join(shell_quote(name) for name in others) + "; nothing was pushed")
    full = os.path.join(run.tree, run.path)
    if os.path.islink(full) or not os.path.isfile(full):
        cli.exit_with(2, f"{run.path} is not a regular file; nothing was pushed")
    with open(full, "rb") as f:
        text = proc.decode(f.read())
    if MARKER.search(text):
        cli.exit_with(2, f"{run.path} still holds conflict markers; nothing was pushed")
    return text


def _commit(run: Run, main: str, text: str, message: str) -> str:
    """``main`` with the plan file and nothing else changed."""
    blob = _line(run.tree, "hash-object", "-w", "--stdin", stdin=encode(text))
    with tempfile.TemporaryDirectory(prefix="plan-index.") as scratch:
        index = {"GIT_INDEX_FILE": os.path.join(scratch, "index")}
        _out(run.tree, "read-tree", main, extra=index)
        _out(run.tree, "update-index", "--add", "--cacheinfo", f"100644,{blob},{run.path}", extra=index)
        tree = _line(run.tree, "write-tree", extra=index)
    return _line(run.tree, "commit-tree", tree, "-p", main, "-F", "-", stdin=encode(message))


def _merge_edit(run: Run, main: str, text: str, theirs: str | None) -> NoReturn:
    edit = _out(run.tree, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--text", run.base, main, "--", run.path)
    with tempfile.TemporaryDirectory(prefix="plan-merge.") as scratch:
        names = [os.path.join(scratch, name) for name in ("yours", "before", "main")]
        for name, side in zip(names, (text, plan_at(run.tree, run.base, run.core), theirs), strict=True):
            with open(name, "wb") as f:
                f.write(encode(side or ""))
        args = ("merge-file", "-p", f"--marker-size={MARKER_SIZE}", "-L", "yours", "-L", "before", "-L", "main", *names)
        merged = _git(run.tree, *args)
    # The status counts the conflicts, so a failure can look like one: it leaves no marker.
    conflicts = MARKER.search(merged.stdout) is not None
    if (merged.rc != 0) != conflicts:
        raise _failure(args, merged)
    cli.say(edit.rstrip("\n"))
    full = os.path.join(run.tree, run.path)
    _replace(full, merged.stdout)
    save(replace(run, base=main))
    cli.exit_with(5, f"EDITED: somebody changed {run.path} on main while you worked, as printed. Nothing is published.",
                  f"{shell_quote(full)} now holds both changes,",
                  "with conflict markers where they meet:" if conflicts else "merged without a conflict:",
                  "read it against that edit, which wins where the two disagree, and call publish again")


def publish(tree: str, message_file: str) -> int:
    run = load(tree)
    try:
        require_regular(message_file)
        with open(message_file, "rb") as f:
            message = _out(run.tree, "stripspace", stdin=f.read())
    except OSError as e:
        cli.exit_with(2, f"no message file: {e}; nothing was pushed")
    if not message:
        cli.exit_with(2, f"the message file {shell_quote(message_file)} is empty; nothing was pushed")
    try:
        commit = _push_plan(run, _read_plan(run), message)
    except (GitFailed, OSError) as e:
        cli.exit_with(1, f"NOT KNOWN TO BE PUBLISHED: the plan of {run.core} in {shell_quote(run.tree)}: {e}.",
                      "The same call may be made again. If it goes on failing, leave the tree, and end the report by",
                      "saying this and that the claim keeps other runs off the plan for two hours")
    cli.say(f"PUBLISHED {run.core} {commit}; {remove_tree(run.tree)}")
    return 0


def _push_plan(run: Run, text: str, message: str) -> str:
    """The commit that is on ``main`` with the claim given up."""
    before, holder, tried, still = plan_at(run.tree, run.base, run.core), run.claim, "", 0
    failed = GitFailed("main moved at every push")
    for _ in range(10):
        main = fetch_main(run.tree)
        for commit in run.sent:
            if _yes(run.tree, "merge-base", "--is-ancestor", commit, main):
                if plan_at(run.tree, commit, run.core) == text:
                    return commit
                cli.exit_with(1, f"an earlier call published the plan of {run.core} as {commit} and gave the claim up,",
                              f"and what you changed since is only in {shell_quote(run.tree)}. Claim the plan again and",
                              "carry it over")
        if holder != run.claim:
            lost(run, holder)
        theirs = plan_at(run.tree, main, run.core)
        if theirs != before:
            _merge_edit(run, main, text, theirs)
        if text == theirs:
            cli.exit_with(2, f"{run.path} is as on main, so there is nothing to publish; `plan.sh release` ends the run")
        if main == tried:
            still += 1
            if still == 2:
                break
        else:
            run = replace(run, sent=(*run.sent, _commit(run, main, text, message)))
            save(run)  # before the push, whose answer may be lost
        tried = main
        push_failed = push(run.tree, "--atomic", lease(run.core, run.claim), "origin",
                           f"{run.sent[-1]}:refs/heads/main", f":{run.ref}")
        if push_failed is None:
            return run.sent[-1]
        failed = push_failed
        # Read before main is, at the top: after it, a claim that this very push gave up in between
        # would look lost.
        holder = read_claim(run.tree, run.core)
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
            args = ("merge", "--quiet", "--ff-only", "--no-autostash", "--no-overwrite-ignore", main)
            merged = _git(repo, *args)
            if merged.rc != 0:
                in_the_way.append(str(_failure(args, merged)))
            main = fetch_main(repo)
        published = plan_at(repo, main, core)
        if published is None:
            raise GitFailed(f"origin/main has no {path}")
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

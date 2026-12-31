"""THE TREE LINES (ludics#2028): the commit and the state of the tree an ``execution slot
--own-checkout <dir>`` batch ran on, written to its log as its command starts and once it has ended.

A green counts for a later head only when it ran on a clean tree at a named commit (the brief's
*Which green counts*), and a slot batch's log named neither, so a review could not tell. Two lines,
on stderr beside the slot's own::

    EXECUTION SLOT <box>: tree at start: <checkout> at <sha>, clean
    EXECUTION SLOT <box>: tree at end: <checkout> at <sha>, not clean: 2 uncommitted path(s): a, 'b c'

What each is, one ``git status`` of the whole checkout, HEAD read by the same call. ``clean`` is what
``execution leg`` means by it (leg.py's ``dirt``): no changed, staged or untracked path and no
submodule off its commit, whatever the configuration says to show; an ignored file is not a change.
The first ``NAMED`` paths are named.

THE LINES REPORT AND NEVER REFUSE: the batch's status, output and verdict are what they are without
them. A read that fails, that git warns in (a directory it could not open), or in which a git call
takes over ``BOUND`` seconds says ``UNREAD`` and why, never ``clean`` or ``not clean``; a line that
cannot be written is dropped.

The boundary, a closed list of what is not read, each said in the log except the last two:

- a batch whose working directory is not in ``<dir>``'s own work tree (a merge build, which names its
  clone and runs in a scratch tree; a linked worktree below ``<dir>``): one ``tree not recorded`` line;
- the end of a batch its wrapper was signalled to end: a stop waits for no read;
- a batch nested in a slot or a hold: it runs in its enclosing wrapper's place (slot.py,
  ``run_command``), so no one is left to read the end, and an enclosing ``--own-checkout`` batch has
  both lines of its own;
- a change made and undone between the two reads, a command that itself moves to another directory,
  and what a process the command left running writes after the second read.

The lines go after the slot's ``held for:`` line, never first, since a log's first line is where
``conclude --from-bg-run`` reads a refusal; and the end line starts on a line of its own, since that
reader takes a runner's ``exit: <n>`` sentinel only as a whole line, and a runner may end without a
newline.
"""

import contextlib
import os
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ludics import proc
from ludics.fleetworker.registry import one_line

BOUND = 30.0  # seconds a git call may take: the slot is held, and the batch waits, meanwhile
NAMED = 3  # uncommitted paths a line names
_PATH_FIELD = {"1": 8, "u": 10, "?": 1}  # porcelain v2: the spaces before a record's path


@dataclass(frozen=True)
class Tree:
    head: str
    paths: tuple[str, ...]  # the uncommitted ones


@dataclass(frozen=True)
class Unread:
    why: str


@dataclass(frozen=True)
class Elsewhere:
    """The batch does not run in the checkout's own work tree."""

    where: str


def _git(args: Sequence[str], env: Mapping[str, str]) -> str | Unread:
    try:
        done = proc.run_tool("git", args, stdin=subprocess.DEVNULL, env=env, timeout=BOUND)
    except OSError as exc:
        return Unread(f"git could not run: {exc}")
    said = done.stderr.strip().splitlines()
    if done.rc != 0:
        return Unread(f"git exit {done.rc}" + (f": {said[-1]}" if said else ""))
    if said:
        # Exit 0 with a warning: a directory git could not open, say, whose paths it then does not list.
        return Unread(f"git warned: {said[-1]}")
    return done.stdout


def _env() -> dict[str, str] | Unread:
    """The environment less git's own: a caller's GIT_DIR and the like would name another repository."""
    selecting = _git(["rev-parse", "--local-env-vars"], os.environ)
    if isinstance(selecting, Unread):
        return selecting
    return {name: value for name, value in os.environ.items() if name not in selecting.split()}


def tracked(path: str) -> bool:
    """Whether git tracks the file ``path`` leads to, in the checkout it lies in; False too where git does not say."""
    where, name = os.path.split(os.path.realpath(path))
    env = _env()
    return not isinstance(env, Unread) and not isinstance(
        _git(["--literal-pathspecs", "-C", where, "ls-files", "--error-unmatch", "--", name], env), Unread)


def parse(status: str) -> Tree | Unread:
    """``git status --porcelain=v2 --branch -z --no-renames``: its records are one path each. A record
    of an unknown kind still counts, as its whole text: it is no clean tree."""
    head, paths = "", list[str]()
    for record in status.split("\0"):
        if record.startswith("# "):
            if record.startswith("# branch.oid "):
                head = record.removeprefix("# branch.oid ")
        elif record:
            before = _PATH_FIELD.get(record[0], 0)
            paths.append(record.split(" ", before)[-1])
    if not head or head == "(initial)":
        return Unread("git status names no commit")
    return Tree(head, tuple(paths))


def read(checkout: str, cwd: str) -> Tree | Unread | Elsewhere:
    """``checkout`` (resolved) as it stands, for a batch that runs in ``cwd``; empty for the work tree ``cwd`` is in."""
    here = os.path.realpath(cwd)
    if checkout and here != checkout and not here.startswith(checkout.rstrip(os.sep) + os.sep):
        return Elsewhere(here)
    env = _env()
    if isinstance(env, Unread):
        return env
    top = _git(["-C", here, "rev-parse", "--show-toplevel"], env)
    if isinstance(top, Unread):
        return top
    top = os.path.realpath(top.removesuffix("\n"))
    if checkout and top != checkout:
        return Elsewhere(top)
    status = _git(["--no-optional-locks", "-C", top, "status", "--porcelain=v2", "--branch", "--no-ahead-behind", "-z",
                   "--no-renames", "--untracked-files=all", "--ignore-submodules=none"], env)
    return status if isinstance(status, Unread) else parse(status)


def quoted(path: str) -> str:
    return shlex.quote(one_line(path))


def words(state: Tree | Unread) -> str:
    if isinstance(state, Unread):
        return f"UNREAD ({one_line(state.why)}), which says nothing about whether it is clean"
    return f"at {state.head}, {kept(state)}"


def kept(state: Tree) -> str:
    if not state.paths:
        return "clean"
    named = ", ".join(quoted(path) for path in state.paths[:NAMED])
    more = ", ..." if len(state.paths) > NAMED else ""
    return f"not clean: {len(state.paths)} uncommitted path(s): {named}{more}"


class TreeLines:
    """One batch's two lines. ``label`` is its wrapper's (``EXECUTION SLOT <box>``)."""

    def __init__(self, label: str, checkout: str) -> None:
        self.label, self.checkout = label, checkout
        self.cwd = ""  # empty: no end line is owed
        self.facts: dict[str, str] = {}  # what the start line says, for runfacts.py

    def say(self, text: str, before: str = "") -> None:
        # Straight to the descriptor: a write that fails (a log's full volume) must leave nothing in
        # stderr's buffer for the interpreter's exit to fail on, which would change the batch's status.
        with contextlib.suppress(OSError):
            os.write(2, f"{before}{self.label}: {text}\n".encode("utf-8", "backslashreplace"))

    def started(self) -> None:
        """Before the command starts, with nothing of this process's left unwritten."""
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            cwd = os.getcwd()
        except OSError as exc:
            self.facts = {"untold": f"the batch's working directory cannot be read ({exc.strerror})"}
            self.say(f"tree not recorded: {self.facts['untold']}")
            return
        state = read(self.checkout, cwd)
        if isinstance(state, Elsewhere):
            self.facts = {"untold": f"the batch runs in {quoted(state.where)}, not in the work tree of"
                                    f" --own-checkout {quoted(self.checkout)}"}
            self.say(f"tree not recorded: {self.facts['untold']}")
            return
        self.cwd = cwd
        self.facts = {"untold": words(state)} if isinstance(state, Unread) else {"commit": state.head, "tree": kept(state)}
        self.say(f"tree at start: {quoted(self.checkout)} {words(state)}")

    def ended(self, stopped: str = "") -> None:
        """Once the command has ended; ``stopped`` names the signal its wrapper ended it for."""
        if not self.cwd:
            return
        if stopped:
            self.say(f"tree at end: not read, the batch was ended by {stopped}", "\n")
            return
        state = read(self.checkout, self.cwd)
        if isinstance(state, Elsewhere):
            state = Unread(f"the batch's directory is now in {state.where}")
        self.say(f"tree at end: {quoted(self.checkout)} {words(state)}", "\n")


class UnloggedTree(TreeLines):
    """The start of a batch that named no checkout, read in the work tree it runs in: its facts, and no line."""

    def __init__(self) -> None:
        super().__init__("", "")

    def say(self, text: str, before: str = "") -> None:
        pass

    def ended(self, stopped: str = "") -> None:
        pass

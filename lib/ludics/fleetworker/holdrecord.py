"""THE RUN RECORD (ludics#870): ``execution hold --record <dir>`` leaves, in a directory it claims,
the record ``execution conclude --from-run <dir>`` reads (execution.py's FROM_RUN), so a run under a
hold -- a benchmark, a harness -- concludes off its own command's exit status: no hand-written
payload, and no reading of the transcript's sentinels, so a harness that prints a nested failure
sentinel on purpose and exits 0 concludes pass, while an outer failure concludes fail.

The record, file by file, in the order it is written:

- ``held``: written by the claim (``claim``), exclusively: ``execution hold``, the record's kind.
  FROM_RUN asks no checkout runner (``tools/test-run.sh status``) of a held record -- that runner
  knows its own runs only -- and reads its ``exit`` 124 (the hold's ``--deadline``) as a timeout,
  where test-run.sh's is 142.
- ``pid``: the wrapper's pid, alive while the hold waits and runs.
- ``dirty`` then ``head``: the launch-time source, as test-run.sh records it (dirty first, so both
  or neither): ``git status --porcelain=v1 --untracked-files=normal`` and HEAD of the directory the
  hold runs in, written last before the command starts, when that directory is in a work tree and
  its HEAD reads the same after the status (three attempts, as test-run.sh's). Otherwise neither,
  and ``--from-run`` refuses a held record without them: it is no evidence for any commit.
- ``cmd``: the command, shell-quoted; ``wt``: the top of that work tree, else the directory itself.
- ``log``: the command's stdout and stderr, and nothing else: the hold's own lines stay on its
  stderr, so the transcript is the command's alone.
- ``pgid``: once the command has started, its process group, which FROM_RUN reads as still
  running while any member lives: without ``--deadline`` the hold leaves a command's background
  children running past its leader, and a record whose group still runs is not finished.
- ``exit``: LAST, once the command has ended: its status, 124 when its ``--deadline`` ended it,
  128+N when signal N did or when the wrapper was signalled. Written under a temporary name and
  renamed, so a reader sees a whole status or none.

Its boundary, fail-closed: the claim takes only an absolute path whose directory is absent (made
here) or empty, and refuses one inside the hold's work tree that git does not ignore (its files
would read as uncommitted paths at launch). A command that cannot be started, or a wrapper killed
outright, leaves no ``exit``: the record reads as one that never finished, and ``--from-run``
refuses it. A record write that fails before the command starts refuses the hold, nothing started;
one that fails after it is a WARNING, never a changed verdict. The worktree form (``hold
--worktree``) runs as a leg, whose record is the leg's: it takes no ``--record``."""

import os
import shlex
import subprocess
import sys
from collections.abc import Sequence

from ludics import cli

KIND = "execution hold"


def _git(args: Sequence[str], cwd: str, env: dict[str, str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False)
    except OSError:
        return None


def _git_env() -> dict[str, str]:
    """This environment without git's repository-local variables (GIT_DIR and the like), so the
    launch facts read the work tree the hold runs in, as test-run.sh's ``record_checkout`` does."""
    env = dict(os.environ)
    done = _git(["rev-parse", "--local-env-vars"], os.getcwd(), env)
    for name in (done.stdout.split() if done is not None and done.returncode == 0 else []):
        env.pop(name, None)
    return env


def _top(cwd: str, env: dict[str, str]) -> str:
    """The top of the work tree ``cwd`` is in, or empty when it is in none."""
    done = _git(["rev-parse", "--is-inside-work-tree", "--show-toplevel"], cwd, env)
    if done is None or done.returncode != 0:
        return ""
    lines = done.stdout.splitlines()
    return lines[1] if len(lines) == 2 and lines[0] == "true" and lines[1] else ""


def _inside(path: str, top: str) -> bool:
    real, root = os.path.realpath(path), os.path.realpath(top)
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class RunRecord:
    """One claimed record directory (see the module's docstring)."""

    def __init__(self, directory: str, label: str) -> None:
        self.directory, self.label = directory, label

    def path(self, name: str) -> str:
        return os.path.join(self.directory, name)

    @classmethod
    def claim(cls, directory: str, label: str) -> "RunRecord":
        """Take ``directory`` for this hold's record, or refuse (exit 2, nothing started)."""
        quoted = shlex.quote(directory)

        def refuse(why: str) -> cli.Exit:
            return cli.Exit(2, f"execution hold: --record {quoted}: {why}; nothing started")

        if not os.path.isabs(directory):
            raise refuse("the record directory must be absolute (conclude --from-run reads it by that path)")
        made = False
        try:
            os.mkdir(directory)
            made = True
        except FileExistsError:
            if not os.path.isdir(directory) or os.path.islink(directory):
                raise refuse("it exists and is not a directory")
            try:
                if os.listdir(directory):
                    raise refuse("the directory is not empty (a record is claimed once, by one hold)")
            except OSError as exc:
                raise refuse(f"cannot list it: {exc}")
        except OSError as exc:
            raise refuse(f"cannot make it: {exc}")
        env = _git_env()
        top = _top(os.getcwd(), env)
        if top and _inside(directory, top):
            ignored = _git(["check-ignore", "-q", "--", directory], top, env)
            if ignored is None or ignored.returncode != 0:
                if made:
                    os.rmdir(directory)
                raise refuse(f"it is inside the work tree {shlex.quote(top)}, which does not ignore it: its files"
                             " would read as uncommitted paths at launch; put the record outside the checkout")
        record = cls(directory, label)
        try:
            descriptor = os.open(record.path("held"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(KIND + "\n")
            _write(record.path("pid"), f"{os.getpid()}\n")
        except OSError as exc:
            raise refuse(f"cannot write its record: {exc}")
        return record

    def launch(self, command: Sequence[str]) -> int:
        """Write the launch-time facts and open the command's transcript: its descriptor, to be the
        command's stdout and stderr. A failure refuses the hold before its command starts."""
        cwd = os.getcwd()
        env = _git_env()
        top = _top(cwd, env)
        try:
            if top:
                self.source(top, env)
            _write(self.path("cmd"), shlex.join(command) + "\n")
            _write(self.path("wt"), (top or cwd) + "\n")
            log = os.open(self.path("log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        except OSError as exc:
            raise cli.Exit(1, f"{self.label}: REFUSED: cannot write the run record {shlex.quote(self.directory)}:"
                              f" {exc}; nothing started")
        self.say(f"{self.label}: the command's output goes to {shlex.quote(self.path('log'))}, its status to"
                 f" {shlex.quote(self.path('exit'))} (conclude --from-run {shlex.quote(self.directory)})")
        return log

    def say(self, line: str) -> None:
        sys.stdout.flush()
        sys.stderr.write(line + "\n")
        sys.stderr.flush()

    def source(self, top: str, env: dict[str, str]) -> None:
        """``dirty`` then ``head``, when HEAD reads the same before and after the status, in up to
        three attempts; else neither (a checkout committing under the launch is one no launch fact
        describes), said here, and refused by ``--from-run``."""
        for _ in range(3):
            before = _git(["rev-parse", "--verify", "--quiet", "HEAD"], top, env)
            status = _git(["status", "--porcelain=v1", "--untracked-files=normal"], top,
                          {**env, "GIT_OPTIONAL_LOCKS": "0"})
            after = _git(["rev-parse", "--verify", "--quiet", "HEAD"], top, env)
            if not (before and status and after and before.returncode == status.returncode == after.returncode == 0):
                break
            head = before.stdout.strip()
            if head and head == after.stdout.strip() and all(c in "0123456789abcdef" for c in head):
                _write(self.path("dirty"), status.stdout)
                _write(self.path("head"), head + "\n")
                return
        self.say(f"{self.label}: WARNING: no launch source recorded (git could not read {shlex.quote(top)}'s HEAD"
                 " and status alike), so conclude --from-run refuses this record")

    def started(self, pgid: int) -> None:
        """The command's process group, once it runs; a failure is a WARNING (the group's members
        then go unread, the wrapper's pid still is)."""
        try:
            _write(self.path("pgid"), f"{pgid}\n")
        except OSError as exc:
            self.say(f"{self.label}: WARNING: the run record {shlex.quote(self.directory)} has no pgid, so a"
                     f" background child of the command outlives no check of it: {exc}")

    def ended(self, code: int) -> None:
        """Publish the command's status, LAST; a failure here is a WARNING, never a changed verdict."""
        partial = self.path("exit.tmp")
        try:
            _write(partial, f"{code}\n")
            os.replace(partial, self.path("exit"))
        except OSError as exc:
            self.say(f"{self.label}: WARNING: the run record {shlex.quote(self.directory)} has no exit,"
                     f" so conclude --from-run refuses it: {exc}")

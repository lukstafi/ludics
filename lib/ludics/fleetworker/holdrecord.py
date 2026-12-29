"""THE RUN RECORD (ludics#870): ``execution hold --record <dir>`` leaves, in a directory it claims,
the record ``execution conclude --from-run <dir>`` reads (execution.py's FROM_RUN), so a run under a
hold -- a benchmark, a harness -- concludes off its own command's exit status: no hand-written
payload, and no reading of the transcript's sentinels, so a harness that prints a nested failure
sentinel on purpose and exits 0 concludes pass, while an outer failure concludes fail.

The record, file by file, in the order it is written:

- ``held``: written by the claim (``claim``), exclusively: ``execution hold``, the record's kind.
  FROM_RUN asks no checkout runner (``tools/test-run.sh status``) of a held record -- that runner
  knows its own runs only -- and probes no process: a held record is finished exactly when it has
  its ``exit`` (below), and its verdict is read off its ``outcome``, never its status alone.
- ``pid``: the wrapper's pid, for the reader of the record; nothing judges by it.
- ``request``: every hold's binding, written by the claim: with ``--request <id>``, that id, and
  ``--from-run`` refuses to conclude another request off this record; a bare hold's is ``-``
  (``BARE``, which no request id spells), and concludes any. A reader accepts only a successful
  read of it: absent or unreadable refuses, so no failed lookup reads as unbound.
- ``dirty`` then ``head``: the launch-time source, as test-run.sh records it (dirty first, so both
  or neither): ``git status --porcelain=v1 --untracked-files=normal`` and HEAD of the directory the
  hold runs in, written last before the command starts, when that directory is in a work tree and
  its HEAD reads the same after the status (three attempts, as test-run.sh's). A status git warned in
  (a directory it could not open, whose paths it then does not list) is no reading (ludics#2104).
  Otherwise neither,
  and ``--from-run`` refuses a held record without them: it is no evidence for any commit.
- ``box``: the box's fleet name, else its host's (ludics#2291), for ``pr-review.sh run-evidence``. Nothing judges
  by it, and one that cannot be written is left out without a word.
- ``cmd``: the command, shell-quoted; ``wt``: the top of that work tree, else the directory itself.
- ``log``: the command's stdout and stderr, and nothing else: the hold's own lines stay on its
  stderr, so the transcript is the command's alone.
- ``outcome``, once the command has ended: one line, how it ended -- ``exited`` (its own status),
  ``deadline`` (its ``--deadline`` ended it), ``signal <NAME>`` (a signal it did not get from the
  wrapper killed it) or ``interrupted <NAME>`` (the wrapper was signalled, and ended it). A status
  alone cannot tell ``exit 124`` from a deadline, nor ``exit 143`` from a SIGTERM.
- ``exit``: LAST: the shell status (124 at the deadline, 128+N for signal N), written under a
  temporary name and renamed, so a reader sees a whole status or none. It is published only once
  no process of the command's group runs: the hold ends what is left of the group when its leader
  exits (as ``--deadline`` does), and where a member it could not end still runs (zombies aside)
  after a bounded settle (``SETTLE``, for a member SIGKILLed a moment ago still tearing down),
  it publishes no exit and says so -- the record then reads unfinished, never a pass beside a live
  child. THE PROCESS-VISIBILITY BOUNDARY: "no process runs" is as far as ``kill(pgid, 0)`` and
  ``ps`` can see as the hold's own user. A ``/proc`` mounted with ``hidepid`` (a listing that omits
  other users' processes) beside a zombie that keeps the group probe succeeding is outside it; the
  fleet's Linux boxes mount ``/proc`` without ``hidepid`` (minix-amd-linux and tuf-amd-linux:
  ``rw,nosuid,nodev,noexec,relatime``, 2026-12-09).

Its boundary, fail-closed: the claim takes only an absolute path whose directory is absent (made
here) or empty, and refuses one inside the hold's work tree that git does not ignore (its files
would read as uncommitted paths at launch). A command that cannot be started, or a wrapper killed
outright, leaves no ``exit``: the record reads as one that never finished, and ``--from-run``
refuses it. A record write that fails before the command starts refuses the hold, nothing started;
one that fails after it is a WARNING, never a changed verdict. The worktree form (``hold
--worktree``) runs as a leg, whose record is the leg's: it takes no ``--record``."""

import contextlib
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence

from ludics import cli

KIND = "execution hold"
BARE = "-"  # a bare hold's request binding: no request id spells it
SETTLE = 5.0  # seconds a just-killed group gets to finish exiting before the exit is withheld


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


def group_running(pgid: int) -> bool:
    """Whether a process of group ``pgid`` may still run, fail-closed: no when the kill probe finds
    no such group; yes when it may not signal a member (EPERM: a listing may hide that member, as
    Linux's hidepid does, so nothing proves the group gone); else ``ps``, where a zombie -- exited,
    unreaped under a non-reaping init -- does not count. Where ps cannot list, the probe stands."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        listed = subprocess.run(["ps", "-A", "-o", "pgid=", "-o", "stat="], capture_output=True, text=True, check=False)
    except OSError:
        return True
    rows = [row.split() for row in listed.stdout.splitlines()]
    if listed.returncode != 0 or not rows:
        return True
    return any(len(row) >= 2 and row[0] == str(pgid) and not row[1].startswith(("Z", "X")) for row in rows)


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class RunRecord:
    """One claimed record directory (see the module's docstring)."""

    def __init__(self, directory: str, label: str, box: str = "") -> None:
        self.directory, self.label, self.box = directory, label, box
        self.launching = False

    def path(self, name: str) -> str:
        return os.path.join(self.directory, name)

    @classmethod
    def claim(cls, directory: str, label: str, request: str = "", box: str = "") -> "RunRecord":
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
        record = cls(directory, label, box)
        try:
            descriptor = os.open(record.path("held"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(KIND + "\n")
            _write(record.path("pid"), f"{os.getpid()}\n")
            _write(record.path("request"), (request or BARE) + "\n")
        except OSError as exc:
            raise refuse(f"cannot write its record: {exc}")
        return record

    def withdraw(self) -> None:
        """Take the claim back, for a hold refused before ``launch``: the directory is empty again. Nothing
        once ``launch`` has begun: what it wrote stays."""
        if self.launching:
            return
        for name in ("request", "pid", "held"):
            with contextlib.suppress(OSError):
                os.unlink(self.path(name))

    def launch(self, command: Sequence[str]) -> int:
        """Write the launch-time facts and open the command's transcript: its descriptor, to be the
        command's stdout and stderr. A failure refuses the hold before its command starts."""
        self.launching = True
        cwd = os.getcwd()
        env = _git_env()
        top = _top(cwd, env)
        if self.box:
            with contextlib.suppress(OSError):
                _write(self.path("box"), self.box + "\n")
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
        """``dirty`` then ``head``, when all three reads succeed, the status with no warning, and HEAD reads the same before and
        after the status, in up to three attempts; else neither (a checkout committing under the launch is one no launch fact
        describes), said here, and refused by ``--from-run``."""
        said = ""
        for _ in range(3):
            before = _git(["rev-parse", "--verify", "--quiet", "HEAD"], top, env)
            status = _git(["status", "--porcelain=v1", "--untracked-files=normal"], top,
                          {**env, "GIT_OPTIONAL_LOCKS": "0"})
            after = _git(["rev-parse", "--verify", "--quiet", "HEAD"], top, env)
            if not (before and status and after and before.returncode == status.returncode == after.returncode == 0):
                continue
            said = status.stderr.strip()
            if said:
                continue
            head = before.stdout.strip()
            if head and head == after.stdout.strip() and all(c in "0123456789abcdef" for c in head):
                _write(self.path("dirty"), status.stdout)
                _write(self.path("head"), head + "\n")
                return
        self.say(f"{self.label}: WARNING: no launch source recorded (git could not read {shlex.quote(top)}'s HEAD"
                 f" and status alike{': ' + said.splitlines()[0] if said else ''}), so conclude --from-run refuses this record")

    def ended(self, pgid: int, code: int, outcome: str) -> None:
        """Publish how the command ended, then its status, LAST -- once no process of its group
        runs; a failure here is a WARNING, never a changed verdict."""
        # A member SIGKILLed a moment ago may still be tearing down: a bounded settle, then a
        # member still there is one the hold could not end.
        settle = time.monotonic() + SETTLE
        while group_running(pgid) and time.monotonic() < settle:
            time.sleep(0.05)
        if group_running(pgid):
            self.say(f"{self.label}: WARNING: the command's process group {pgid} still runs after it was ended, so the"
                     f" run record {shlex.quote(self.directory)} gets no exit, and conclude --from-run refuses it")
            return
        partial = self.path("exit.tmp")
        try:
            _write(self.path("outcome"), outcome + "\n")
            _write(partial, f"{code}\n")
            os.replace(partial, self.path("exit"))
        except OSError as exc:
            self.say(f"{self.label}: WARNING: the run record {shlex.quote(self.directory)} has no exit,"
                     f" so conclude --from-run refuses it: {exc}")

"""THE MERGE CHECK (ludics#2257): before ``execution assign`` reserves a run that a project owes at its
merge, the project says whether that run could count. A run in a form the project's publisher does not
know used to take a slot for its whole length, pass, and be no evidence.

THE DECLARATION is the project's: ``merge-check <need> <shell command>`` in its ``.github/fleet-leg``
(leg.py's PIN has the grammar; grammar 7), read where placement reads that file's other lines, at
``origin/<MAIN>`` of the wave's checkout (placement.py). So a branch declares no command of its own, and
a pull request that adds the line is first checked after its merge. The fleet knows no project's forms.

THE COMMAND runs as ``bash -c <command> merge-check <runner words...>``: the block's whole runner argv,
``env`` prefix included, with nothing expanded (``{file}`` is that literal word). Its directory is a
temporary export of the files of the REQUESTED commit, with no repository around it, its stdin is closed,
and its environment holds ``KEPT`` alone. Its exit says:
  - 0: the run could count;
  - 1: it could not, and the output (stdout and stderr together) says why;
  - anything else, a signal and the time bound included: the check could not say.
Whatever else stops it (a commit that cannot be fetched, an export that fails) is the third outcome too:
the run is then assigned with a note, since a broken check must not stop a project's runs. A check that
crashes with status 1 (Python's, ``set -e``'s) reads as a refusal: its output is what the worker sees.

THE BOUND: ``BUDGET`` seconds for all the checks of one admission, every step counted, since wave drive
waits for assign inside its tick. It is what one probe of a sleeping box may take. No execution box is
asked. A command that outlives it is killed with its process group.

WHAT IS WRITTEN: a fresh directory under ``$TMPDIR``, removed at the end (a SIGKILL leaves it), holding
the files and the private index they are written from; and, for a commit the checkout lacks, its objects
(``inputs.have``). The checkout's index, working tree, refs and worktree list are not touched.

What it does not judge: whether the run will pass, or its record be published. The command is the
project's own code at a commit under review, run on the coordinator's box under its account, as workers
run it on theirs: this is no sandbox.
"""

import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ludics import proc
from ludics.fleetworker import inputs
from ludics.fleetworker.registry import one_line

BUDGET = 20.0
KEPT = ("PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")
SHOWN_BYTES, SHOWN_LINES = 16384, 100
# The output is read to its end, so a long one ends in its command's own status, and only its start is kept.
BOUNDED = f'bash -c "$0" merge-check "$@" 2>&1 | {{ head -c {SHOWN_BYTES}; cat >/dev/null; }}; exit "${{PIPESTATUS[0]}}"'


@dataclass(frozen=True)
class Refused:
    said: list[str]  # the check's output, each line safe to print


@dataclass(frozen=True)
class Unsaid:
    why: str


class Budget:
    """The seconds left of one admission's ``BUDGET``; TimeoutError once they are spent."""

    def __init__(self) -> None:
        self.end = time.monotonic() + BUDGET

    def left(self) -> float:
        if (left := self.end - time.monotonic()) <= 0:
            raise TimeoutError(f"the {BUDGET:g} s for this call's checks ran out")
        return left


def export(checkout: str, sha: str, scratch: str, left: Callable[[], float]) -> str:
    """The files of ``sha`` under ``scratch``/tree; why not, or ''."""
    if not inputs.have(checkout, sha, left):
        return f"commit {sha} is not in the wave checkout, nor could it be fetched from origin"
    index = os.path.join(scratch, "index")
    for args in (("read-tree", sha), ("checkout-index", "-a", f"--prefix={scratch}/tree/")):
        done = inputs.git(checkout, *args, timeout=left(), index=index)
        if done.rc != 0:
            return f"git {args[0]} of {sha} failed (exit {done.rc}): {one_line(done.stderr.strip()[-200:])}"
    return ""


def ask(checkout: str, sha: str, command: str, argv: Sequence[str], left: Callable[[], float]) -> Refused | Unsaid | None:
    """THE COMMAND's answer on ``argv`` at ``sha``: None when the run could count."""
    try:
        with tempfile.TemporaryDirectory(prefix="fw-merge-check.", ignore_cleanup_errors=True) as scratch:
            if why := export(checkout, sha, scratch, left):
                return Unsaid(why)
            done = proc.run_tool("bash", ["-c", BOUNDED, command, *argv], stdin=subprocess.DEVNULL, timeout=left(),
                                 cwd=os.path.join(scratch, "tree"), env={k: os.environ[k] for k in KEPT if k in os.environ})
    except (OSError, ValueError) as exc:  # the budget's end, a directory that cannot be made, a word no argv can hold
        return Unsaid(one_line(str(exc)))
    if done.rc == 0:
        return None
    lines = [one_line(line) for line in done.stdout.splitlines()[:SHOWN_LINES] if line.strip()]
    if done.rc == 1:
        return Refused(lines or ["(it printed nothing)"])
    last = f": {lines[-1][:200]}" if lines else ""
    return Unsaid(f"it ended with exit {done.rc}{' (its time ran out)' if done.rc == 124 else ''}{last}")

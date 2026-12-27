"""THE RUN'S FACTS (ludics#2275): what a slot batch or a leg ran, and on which tree, in files of its bg-run.sh
run directory, for ``pr-review.sh run-evidence`` (prreview/runevidence.py).

Why files. The log has these facts too, but it also carries the command's text and output, which may quote
any line of the wrapper's, and nothing in it marks which is which.

THE FILES, each one JSON object, complete before it is visible and never written over:

- ``batch`` (``NAME``): the run's first batch. Of one that is the run's own command, ``kind`` (``slot`` or
  ``leg``) and ``command`` (its words); a slot's also ``box`` and, with ``--own-checkout``, ``commit`` and
  ``tree`` (``clean``, or ``not clean: ...``) as its command started, or ``untold``, why not; a leg's also
  ``file``, its ``--file``. Of one that a script in the run started, ``{"kind": "part"}`` alone;
- ``batch.end`` (``END``): a leg's, once its box has reported the runner's end: ``box``, ``exit`` (the
  runner's), ``commit``, ``tree`` (``clean`` or ``UNREAD``, before the runner). A leg without it did not hear;
- ``batch.more`` (``MORE``): a script in the run asked for a slot or a leg when ``batch`` was there.

WHO WRITES THEM. The run's own command is the process ``cpid`` names (``own_run_dir``): a slot batch writes
``batch`` as its command starts, so not when it got no slot; a leg once its arguments are accepted. Any other
batch of the run says that it is there, as it asks for its slot, before any wait. None nested in a slot or a
hold writes: it takes no slot. The pid is not enough by itself, since a shell may end by becoming its last
command, so that ``bash -c '<batch>; <batch>'`` runs the second one as that process: hence ``batch`` goes to
the first, and a later one never replaces it. What the run's own batch starts is part of its command, whatever
slots it takes (a suite's fixtures do), and so is what ``merge-build --recheck-only`` starts in the run whose
log it writes: ``BG_RUN_BATCH`` (``COVERED``) says so to it.

NOTHING DEPENDS ON THEM. A file that cannot be written is left out without a word, and the batch's output,
status and order of steps are what they are without it.

The boundary, what is not told: work a script did under no slot, an ``execution hold`` included, before it ended
by becoming a batch; a batch it ran on another box by a command of its own (``ssh``); one it left behind that
asks for its slot after the directory was read; and one whose own file could not be written. A command that
writes in its run directory itself is trusted.

prreview/runevidence.py reads this module on Git Bash, so it imports nothing POSIX-only.
"""

import contextlib
import json
import os
from collections.abc import Mapping, Sequence

NAME, END, MORE = "batch", "batch.end", "batch.more"
COVERED = "BG_RUN_BATCH"  # the run directory whose own batch started this process


def own_run_dir(env: Mapping[str, str]) -> str:
    """The bg-run.sh directory this process is the command of (its ``cpid``), or empty."""
    run_dir = env.get("BG_RUN_DIR", "")
    if not run_dir or not os.path.isabs(run_dir):
        return ""
    try:
        with open(os.path.join(run_dir, "cpid"), encoding="utf-8", errors="replace") as f:
            cpid = f.readline().rstrip("\n")
    except OSError:
        return ""
    return run_dir if cpid == str(os.getpid()) else ""


def place_run_file(run_dir: str, name: str, text: str) -> bool:
    """Write ``text`` as ``run_dir``'s ``name``, complete before it is visible; False, changing
    nothing, when something is already at that path. The filesystem's refusal is raised."""
    temporary = os.path.join(run_dir, f".{name}.{os.getpid()}")
    try:
        with open(temporary, "x", encoding="utf-8") as f:
            f.write(text)
        try:
            os.link(temporary, os.path.join(run_dir, name))
        except FileExistsError:
            return False
        return True
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def covers(run_dir: str) -> None:
    """What this process starts from here on is part of the run directory's own command."""
    os.environ[COVERED] = run_dir


def other_batch(env: Mapping[str, str]) -> None:
    """A batch is there; nothing for the run's own command, or for what that starts."""
    run_dir = env.get("BG_RUN_DIR", "")
    if not os.path.isabs(run_dir) or env.get(COVERED) == run_dir or own_run_dir(env):
        return
    with contextlib.suppress(OSError):
        if not place_run_file(run_dir, NAME, json.dumps({"kind": "part"}) + "\n"):
            place_run_file(run_dir, MORE, "{}\n")


def _own_batch(env: Mapping[str, str], facts: Mapping[str, object]) -> None:
    run_dir = own_run_dir(env)
    if run_dir and env.get(COVERED) != run_dir:
        with contextlib.suppress(OSError):
            if place_run_file(run_dir, NAME, json.dumps(facts) + "\n"):
                covers(run_dir)


def slot_started(env: Mapping[str, str], box: str, command: Sequence[str], tree: Mapping[str, str]) -> None:
    """A batch that took a slot, just before its command starts; ``tree`` is treestate.py's ``TreeLines.facts``."""
    _own_batch(env, {"kind": "slot", "box": box, "command": list(command), **tree})


def leg_started(env: Mapping[str, str], runner: Sequence[str], shipped: str) -> None:
    other_batch(env)
    _own_batch(env, {"kind": "leg", "command": list(runner), "file": shipped})


def leg_ended(env: Mapping[str, str], box: str, code: int, commit: str, tree: str) -> None:
    """What the leg's box reported of the runner; for the leg whose ``batch`` this is alone."""
    run_dir = own_run_dir(env)
    if run_dir and os.environ.get(COVERED) == run_dir:
        with contextlib.suppress(OSError):
            place_run_file(run_dir, END, json.dumps({"box": box, "exit": code, "commit": commit, "tree": tree}) + "\n")

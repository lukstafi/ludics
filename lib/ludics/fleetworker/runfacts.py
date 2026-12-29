"""THE RUN'S FACTS (ludics#2291): what a slot batch or a leg ran, and on which tree, in two files of its
bg-run.sh run directory, for ``pr-review.sh run-evidence`` (prreview/runevidence.py).

Why files. The log has these facts too, beside the command's own text and output, which may quote any line of
the wrapper's, and nothing in it marks which is which.

THE FILES, each complete before it is visible, and written before the run's ``rc``:

- ``argv`` (``ARGV``), by ``bg-run.sh start`` before the command starts: the words it starts, each ended by a
  NUL, when they are ``<path>/fleet-worker.sh execution slot|leg ...``;
- ``batch`` (``BATCH``), by the slot or the leg that is the run's own command (``own_run_dir``), once what it ran
  has ended: a JSON object with ``words`` (the words it was called with), ``kind``, ``command`` and ``box``; of
  a slot ``commit`` and ``tree`` (``clean``, or ``not clean: ...``) as its command started, or ``untold``, why
  not; of a leg, as its box reported them, ``exit`` (the runner's), ``commit`` and ``tree`` (``clean`` or
  ``UNREAD``), with ``control`` and ``file`` where it had them, and ``script``, the file's text up to
  ``SCRIPT_MAX`` bytes.

WHY BOTH. ``batch`` alone does not show that it was the whole run: a shell may end by becoming its last command,
which then has the pid ``cpid`` names, whatever the shell ran before. ``argv`` shows it: bg-run.sh execs those
words, so where they are the slot's or the leg's, nothing ran before. ``whole_run`` compares every word, not the
command alone: a slot nested in an enclosing one becomes its command on the same pid, and a script there may do
work and then become a slot whose command ends the outer one's words. Nor do the words tell a nested slot from
one its command becomes that was called with the same: it takes ``argv`` away before it becomes that command.

NOTHING DEPENDS ON THEM. A file that cannot be written is left out without a word.

The boundary, runs whose facts are not told: one whose words are other than those above (``env`` or ``bash``
before ``fleet-worker.sh``, a bare ``fleet-worker.sh`` found on PATH, ``execution hold``, its ``--worktree`` form
included); a batch nested in a slot or a hold; one refused, never started or killed outright; a leg whose box
reported no end of the runner; and a run by an older launcher or wrapper. A command that writes in its own run
directory is trusted.

prreview/runevidence.py reads this module on Git Bash, so it imports nothing POSIX-only.
"""

import contextlib
import json
import os
from collections.abc import Mapping, Sequence
from typing import Any, cast

ARGV, BATCH = "argv", "batch"
SCRIPT_MAX = 4096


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


def batch_ended(env: Mapping[str, str], words: Sequence[str], kind: str, facts: Mapping[str, object]) -> None:
    run_dir = own_run_dir(env)
    if run_dir:
        with contextlib.suppress(OSError):
            place_run_file(run_dir, BATCH, json.dumps({"words": list(words), "kind": kind, **facts}) + "\n")


def handed_on(env: Mapping[str, str]) -> None:
    """This process is about to become its command, whose own work no ``batch`` would then show (WHY BOTH)."""
    run_dir = own_run_dir(env)
    if run_dir:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(run_dir, ARGV))


def script_text(data: bytes) -> str | None:
    """A leg's ``--file``, when it is UTF-8 text of at most ``SCRIPT_MAX`` bytes."""
    try:
        return data.decode("utf-8") if len(data) <= SCRIPT_MAX else None
    except ValueError:
        return None


def strings(value: object) -> list[str] | None:
    items = cast(list[Any], value) if isinstance(value, list) else None
    return items if items is not None and all(isinstance(item, str) for item in items) else None


def whole_run(directory: str) -> dict[str, Any] | None:
    """``batch``, where ``argv`` shows that it was the whole run."""
    argv, batch = os.path.join(directory, ARGV), os.path.join(directory, BATCH)
    if not (os.path.isfile(argv) and os.path.isfile(batch)):
        return None
    try:
        with open(argv, "rb") as f:
            *started, rest = f.read().decode("utf-8", "surrogateescape").split("\0")
        with open(batch, encoding="utf-8") as f:
            read: object = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    if rest or not isinstance(read, dict):
        return None
    facts = cast(dict[str, Any], read)
    kind = facts.get("kind")
    if kind not in ("slot", "leg") or started[1:3] != ["execution", kind] or facts.get("words") != started:
        return None
    return facts if strings(facts.get("command")) else None

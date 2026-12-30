"""THE RUN'S FACTS (ludics#2291): what a slot batch or a leg ran, and on which tree, in files of its
bg-run.sh run directory, for ``pr-review.sh run-evidence`` (prreview/runevidence.py).

Why files. The log has these facts too, beside the command's own text and output, which may quote any line of
the wrapper's, and nothing in it marks which is which.

THE FILES of a run that is one slot or one leg, each complete before it is visible, and written before the run's ``rc``:

- ``argv`` (``ARGV``), by ``bg-run.sh start`` before the command starts: the words it starts, each ended by a
  NUL, when they are ``<path>/fleet-worker.sh execution slot|leg ...``, but for a slot that starts with a
  ``FLEET_SLOT_HELD`` or ``FLEET_MEASUREMENT_HELD``;
- ``batch`` (``BATCH``), by the slot or the leg that is the run's own command (``own_run_dir``), once what it ran
  has ended: a JSON object with ``words`` (the words it was called with), ``kind``, ``command`` and ``box``; of
  a slot ``commit`` and ``tree`` (``clean``, or ``not clean: ...``) as its command started, or ``untold``, why
  not; of a leg, as its box reported them, ``exit`` (the runner's), ``commit`` and ``tree`` (``clean`` or
  ``UNREAD``), with ``control`` and ``file`` where it had them, and ``script``, the file's text up to
  ``SCRIPT_MAX`` bytes; of any other file ``file_bytes`` and ``file_sha256`` instead;
- ``script`` (``SCRIPT``), by such a leg: that other file's bytes, up to ``KEPT_MAX``. ``kept_script`` takes it for
  the file that ran by its SHA-256 alone.

WHY BOTH. ``batch`` alone does not show that it was the whole run: a shell may end by becoming its last command,
which then has the pid ``cpid`` names, whatever the shell ran before. ``argv`` shows it: bg-run.sh execs those
words, so where they are the slot's or the leg's, nothing ran before, and ``whole_run`` compares every one. Nothing
else runs on that pid after either: a leg never becomes another command, and a slot does only inside an enclosing
slot or hold, whose marker it then starts with. That is why ``argv`` leaves such a slot out: its command may do
work and then become a slot of the same words. The launcher leaves it out, so this holds whatever the wrapper.

AN INNER BATCH (ludics#2373): one of a run whose own command is neither, a script that takes a slot itself, say.
Its slot appends to the run directory's ``inner`` (``INNER``) a line as its command starts and one once that has
ended, each a JSON object: ``batch``, an id of its own; ``command``, ``box``, and ``commit`` and ``tree`` or
``untold`` as in ``batch``, the tree being the work tree the batch runs in where it named no ``--own-checkout``;
and, on the second, ``exit``, its command's status. A line is only ever added, so no batch replaces another, and
one with no second line has no known end. It is a file and a mark of its own, never ``batch``: nothing here says
what else the run did, so ``inner_batches`` is never the whole run, also where a script ended by becoming that slot.

Whose directory (``run_around``). ``BG_RUN_DIR`` is inherited, so it may name a run that is over. A slot writes
there only when ``bg-run.sh wait`` says, before the slot is queued for, that the run is live, which judges its pids
with their start times. bg-run.sh exports the variable to its command alone, so a slot that has it while that run
is live was started from inside it; one copied by hand from a live run is not told from that. A run with an
``argv`` is a slot or a leg, which leaves its own facts, so nothing inside it writes a line.

NOTHING DEPENDS ON THEM. A file that cannot be written is left out without a word.

The boundary, runs whose facts are not told as the whole run's: one whose words are other than those above (``env``
or ``bash`` before ``fleet-worker.sh``, a bare ``fleet-worker.sh`` found on PATH, ``execution hold``, its
``--worktree`` form included), but for its inner batches; a slot nested in a slot or a hold, or started with a stale
marker of one; a batch refused, never started or killed outright; a leg whose box
reported no end of the runner; and a run by an older launcher or wrapper. Not told as an inner batch: a batch that
runs inside a slot or a hold already held (it becomes its command, so nothing of it is left to see the end), one
refused or never started, a leg, and the slot a leg or a loop run takes (its command is their gate script). A command that writes in its own run
directory is trusted.

prreview/runevidence.py reads this module on Git Bash, so it imports nothing POSIX-only.
"""

import contextlib
import hashlib
import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from typing import Any, cast

ARGV, BATCH, INNER, SCRIPT = "argv", "batch", "inner", "script"
SCRIPT_MAX = 4096
KEPT_MAX = 1 << 20  # a run directory's volume holds the run's log and status too
ASK = 5  # seconds bg-run.sh may take to say whether a run is live
_LIVE = 3  # `bg-run.sh wait`'s status for RUNNING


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


def run_around(env: Mapping[str, str], bg_run: str) -> str:
    """The live bg-run.sh directory an inner batch of this process belongs to, or empty (AN INNER BATCH).
    ``bg_run`` is the bg-run.sh that is asked."""
    run_dir = env.get("BG_RUN_DIR", "")
    if not os.path.isabs(run_dir) or os.path.lexists(os.path.join(run_dir, ARGV)):
        return ""
    try:
        said = subprocess.run([bg_run, "wait", run_dir, "--within", "0"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=ASK, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return run_dir if said.returncode == _LIVE else ""


def place_run_file(run_dir: str, name: str, text: str | bytes) -> bool:
    """Write ``text`` as ``run_dir``'s ``name``, complete before it is visible; False, changing
    nothing, when something is already at that path. The filesystem's refusal is raised."""
    temporary = os.path.join(run_dir, f".{name}.{os.getpid()}")
    try:
        with open(temporary, "xb") as f:
            f.write(text.encode("utf-8") if isinstance(text, str) else text)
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


def batch_ended(env: Mapping[str, str], words: Sequence[str], kind: str, facts: Mapping[str, object],
                script: bytes | None = None) -> None:
    """``script`` is what ``SCRIPT`` keeps."""
    run_dir = own_run_dir(env)
    if run_dir:
        if script is not None:
            with contextlib.suppress(OSError):
                place_run_file(run_dir, SCRIPT, script)
        with contextlib.suppress(OSError):
            place_run_file(run_dir, BATCH, json.dumps({"words": list(words), "kind": kind, **facts}) + "\n")


def script_facts(data: bytes) -> tuple[dict[str, object], bytes | None]:
    """What ``batch`` says of a leg's ``--file``, and the bytes ``SCRIPT`` keeps of it."""
    if len(data) <= SCRIPT_MAX:
        with contextlib.suppress(ValueError):
            return {"script": data.decode("utf-8")}, None
    return {"file_bytes": len(data), "file_sha256": hashlib.sha256(data).hexdigest()}, data if len(data) <= KEPT_MAX else None


def kept_script(directory: str, sha256: str) -> bool:
    """Whether ``SCRIPT`` is the file with that SHA-256, whole."""
    path = os.path.join(directory, SCRIPT)
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as f:
            data = f.read(KEPT_MAX + 1)
        return len(data) <= KEPT_MAX and hashlib.sha256(data).hexdigest() == sha256
    except OSError:
        return False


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


def inner_batches(directory: str) -> tuple[list[dict[str, Any]], int]:
    """The batches ``INNER`` states, in the order they started, and how many of its lines state none."""
    path = os.path.join(directory, INNER)
    try:
        if not os.path.isfile(path):
            return [], 0
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [line for line in f.read().split("\n") if line]
    except OSError:
        return [], 0
    found: dict[str, dict[str, Any]] = {}
    unread = 0
    for line in lines:
        try:
            read: object = json.loads(line)
        except (ValueError, RecursionError):
            read = None
        facts = cast(dict[str, Any], read) if isinstance(read, dict) else {}
        name = facts.get("batch")
        if isinstance(name, str) and strings(facts.get("command")):
            found[name] = facts
        else:
            unread += 1
    return list(found.values()), unread

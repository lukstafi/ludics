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
  not, and A SLOT'S SCRIPT; of a leg, as its box reported them, ``exit`` (the runner's), ``commit`` and ``tree`` (``clean`` or
  ``UNREAD``), with ``control`` and ``file`` where it had them, and ``script``, the file's text up to
  ``SCRIPT_MAX`` bytes; of any other file ``file_bytes`` and ``file_sha256`` instead;
- ``script`` (``SCRIPT``), by such a leg as it ships that other file, or by such a slot before its command starts:
  its bytes. ``kept_script`` takes it for the file that ran by its SHA-256 alone.

A SLOT'S SCRIPT (ludics#2402). A command such as ``bash /scratch/batch.sh`` says nothing of what ran, so ``file`` is
that word as given, with ``script`` or ``file_bytes`` and ``file_sha256`` as a leg's ``--file`` has them, read right
before the command starts. Its text may end up on a public PR, and a command may name any file (a key, a
configuration), so only a word that the command runs as a script counts, a closed list. ``env`` with its ``NAME=value``
words, and ``run-bash32.sh`` with its ``--``, are passed over, and then the command is

- a shell (``SHELLS``): the first word after options that are ``-`` and letters of ``efnuvx``, the last of which may be an
  ``o`` that takes the next word along;
- or Python (``python``, ``python3``, ``python3.N``, ``scripts/py``): the first word after options that are ``-`` and
  letters of ``bBdEiIOPqRsSuvx``, the last of which may be a ``W`` or ``X`` whose value is the rest of that word or, where it
  has none, the next one. In either, ``--`` ends the options. With any other word there that begins with ``-``, or ``+``
  for a shell (``-c``, ``-m``, ``-``, ``--version``), no script is told: a guess could take an argument for it;
- or a program spelled with a ``/``, itself a file that begins with ``#!``.

It is a regular file of at most ``SCRIPT_READ`` bytes that git does not track, in whichever checkout it lies: a tracked one
is named by the commit, and an installed one by its own repository, whose commit is not told. Not told: any other
form of command, a script that ``-c`` text or another script starts, and an edit made while it runs.

``own_tree`` is true, of a slot's script and a leg's ``--file``, where its text names ``run-against-base.sh``, which runs a
suite in a tree of its own (``OWN_TREE``; prreview/runevidence.py, ANOTHER TREE).

AN INNER BATCH (ludics#2373): one of a run whose own command is neither, a script that takes a slot itself, say.
Its slot appends to the run directory's ``inner`` (``INNER``) a line as its command starts and one once that has
ended, each a JSON object: ``batch``, an id of its own; ``command``, ``box``, and ``commit`` and ``tree`` or
``untold`` as in ``batch``, the tree being the work tree the batch runs in where it named no ``--own-checkout``;
and A SLOT'S SCRIPT, of which no copy is kept, since several batches share the directory; and, on the second, ``exit``,
its command's status. A line is only ever added, so no batch replaces another, and
one with no second line has no known end. It is a file and a mark of its own, never ``batch``: nothing here says
what else the run did, so ``inner_batches`` is never the whole run, also where a script ended by becoming that slot.

Whose directory (``run_around``). ``BG_RUN_DIR`` is inherited, so it may name a run that is over, one that has its
path since, or a live one that only started the server this slot's session is in. So a slot writes there only when,
before it is queued for, it descends from that run's own command (``cpid``, by parent pids) and ``bg-run.sh wait``
says that the run is live, which judges its pids with their start times. It opens the directory first, reads ``cpid``
in it and writes both lines in it, never by its path again: a path given out again, at any moment, is another
directory, which no line reaches. So the lines reach only the directory that was checked. That its run is the
right one rests on ``cpid`` and the parent pids: a pid the system gives out again between those reads is outside
this. A system with no opens relative to a directory (Windows) writes no line. A process that outlived its parent
descends from no run, so a batch it starts is not told. A run with an ``argv`` is a slot or a leg, which leaves its
own facts, so nothing inside it writes a line; nor does the slot of a ``merge-build --recheck-only``, which takes
the variable away from it, since its closing line states that batch (prreview/mergebuild.py).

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
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from ludics.fleetworker.cotenants import process_table

ARGV, BATCH, INNER, SCRIPT = "argv", "batch", "inner", "script"
SCRIPT_MAX = 4096
SCRIPT_READ = 1 << 20  # bytes of a slot's script, which is read while the slot is held
SHELLS = ("sh", "bash", "dash", "zsh", "ksh")
_SHELL_OPTION = re.compile(r"-[efnuvx]*(?:[efnuvx]|(?P<next>o))")
_PYTHON_OPTION = re.compile(r"-[bBdEiIOPqRsSuvx]*(?:[bBdEiIOPqRsSuvx]|(?P<next>[WX])|[WX].+)", re.DOTALL)
_PYTHON = re.compile(r"python(?:3(?:\.[0-9]+)?)?|py")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
OWN_TREE = re.compile(r"(?<![\w.-])run-against-base\.sh(?![\w.-])")
ASK = 5  # seconds ps, and bg-run.sh, may take to say whether a slot is inside a live run
_LIVE = 3  # `bg-run.sh wait`'s status for RUNNING


def command_pid(run_dir: str, directory: int | None = None) -> str:
    """The pid of the own command of ``run_dir``, or of the open ``directory`` where ``run_dir`` is empty; or empty."""
    try:
        with open(os.path.join(run_dir, "cpid"), encoding="utf-8", errors="replace",
                  opener=lambda path, flags: os.open(path, flags, dir_fd=directory)) as f:
            return f.readline().rstrip("\n")
    except OSError:
        return ""


def own_run_dir(env: Mapping[str, str]) -> str:
    """The bg-run.sh directory this process is the command of (its ``cpid``), or empty."""
    run_dir = env.get("BG_RUN_DIR", "")
    return run_dir if os.path.isabs(run_dir) and command_pid(run_dir) == str(os.getpid()) else ""


def asked(argv: Sequence[str]) -> tuple[int, str]:
    """A command's status and stdout, within ``ASK`` seconds; 127 and nothing where there is no answer."""
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=ASK,
                              encoding="utf-8", errors="replace", check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 127, ""
    return done.returncode, done.stdout


def descends_from(pid: str) -> bool:
    """Whether this process is ``pid`` or a descendant of it."""
    table, at, seen = process_table(asked), os.getpid(), set[int]()
    while str(at) != pid:
        if at in seen or at not in table:
            return False
        seen.add(at)
        at = table[at][0]
    return True


def run_around(env: Mapping[str, str], bg_run: str) -> int | None:
    """The live bg-run.sh directory an inner batch of this process belongs to, open, or None (AN INNER BATCH).
    ``bg_run`` is the bg-run.sh that is asked. The descriptor is not inherited, and stays open to the process's end."""
    run_dir = env.get("BG_RUN_DIR", "")
    if not os.path.isabs(run_dir) or os.open not in os.supports_dir_fd:
        return None
    try:
        directory = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        if (ARGV not in os.listdir(directory) and descends_from(command_pid("", directory))
                and asked([bg_run, "wait", run_dir, "--within", "0"])[0] == _LIVE):
            return directory
    except OSError:
        pass
    os.close(directory)
    return None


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


def batch_ended(env: Mapping[str, str], words: Sequence[str], kind: str, facts: Mapping[str, object]) -> None:
    run_dir = own_run_dir(env)
    if run_dir:
        with contextlib.suppress(OSError):
            place_run_file(run_dir, BATCH, json.dumps({"words": list(words), "kind": kind, **facts}) + "\n")


def script_word(command: Sequence[str]) -> tuple[str, bool]:
    """The word of ``command`` that it runs as a script file, or empty, and whether it is the program itself (A SLOT'S SCRIPT)."""
    words = list(command)
    while words and (name := os.path.basename(words[0])) in ("env", "run-bash32.sh"):
        words.pop(0)
        while name == "env" and words and _ASSIGNMENT.match(words[0]):
            words.pop(0)
        if name != "env" and words[:1] == ["--"]:
            words.pop(0)
    if not words:
        return "", False
    program, *rest = words
    python = _PYTHON.fullmatch(os.path.basename(program)) is not None
    if not python and os.path.basename(program) not in SHELLS:
        return (program, True) if "/" in program else ("", False)
    while rest and rest[0].startswith("-" if python else ("-", "+")):
        if (option := rest.pop(0)) == "--":
            break
        read = (_PYTHON_OPTION if python else _SHELL_OPTION).fullmatch(option)
        if read is None:
            return "", False
        if read["next"]:
            rest[:1] = []
    return (rest[0], False) if rest else ("", False)


def named_script(command: Sequence[str], tracked: Callable[[str], bool]) -> tuple[str, bytes] | None:
    """``command``'s script and its bytes (A SLOT'S SCRIPT)."""
    word, program = script_word(command)
    if not word or not os.path.isfile(word):
        return None
    try:
        with open(word, "rb") as f:
            data = f.read(SCRIPT_READ + 1)
    except OSError:
        return None
    return None if len(data) > SCRIPT_READ or (program and not data.startswith(b"#!")) or tracked(word) else (word, data)


def script_shipped(env: Mapping[str, str], data: bytes) -> dict[str, object]:
    """What ``batch`` says of a leg's ``--file`` or a slot's script, a copy kept as ``SCRIPT`` where that is not its text."""
    own: dict[str, object] = {"own_tree": True} if OWN_TREE.search(data.decode("utf-8", "replace")) else {}
    if len(data) <= SCRIPT_MAX:
        with contextlib.suppress(ValueError):
            return {"script": data.decode("utf-8"), **own}
    if run_dir := own_run_dir(env):
        with contextlib.suppress(OSError):
            place_run_file(run_dir, SCRIPT, data)
    return {"file_bytes": len(data), "file_sha256": hashlib.sha256(data).hexdigest(), **own}


def kept_script(directory: str, sha256: str) -> bool:
    """Whether ``SCRIPT`` is the file with that SHA-256."""
    path = os.path.join(directory, SCRIPT)
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest() == sha256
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

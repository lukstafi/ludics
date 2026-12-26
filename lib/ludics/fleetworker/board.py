"""``board``: the wave board on the anchor as structured data (ludics-lite#619).

The board is one JSON document per wave under FLEET_ANCHOR_STATE, kept by
``ludics.fleetworker.boardstore``, whose SOURCE travels to the anchor and runs there from stdin under a
Python >= 3.12 the far side finds, as the execution registry's does (``execution.registry_command``).
Its header is the contract: the document, what it accepts, and the markdown view's boundary.

  board set [--create] [--new-row] <wave> <task> <key=value>...   a task's row (lease); a task with
                                                      no row yet refuses without ``--new-row``;
                                                      ``placements=<JSON array>`` adds to the row's
                                                      far-side worktrees, ``replace_placements=``
                                                      states them whole (THE PLACEMENTS, below)
  board spawned <wave> <task> --agent <id> --transport <t> [--model <m>] [--launch-id <id>]
                                                      records a spawn on an existing row (lease);
                                                      replaying a recorded launch-attempt ID with
                                                      the same facts is a no-op answering as the
                                                      first did
  board note [--create] <wave> <key=value>...         the wave's own facts (lease)
  board log <wave> <text>...                          one appended log line, the words joined (lease)
  board show <wave> [--json]                          the markdown view, or the document (no lease);
                                                      exit 5 for a wave with no board (the store's
                                                      NO_BOARD_EXIT), 1 for any other refusal
  board check <wave>                                  the close-out check: every row done (no lease)
  board times <wave>                                  the close-out's times: slot waiting, idle slot
                                                      time, launch to merge (no lease;
                                                      ``ludics.fleetworker.wavetimes``, ludics#2055)
  board takeover <wave> <task>                        a worker's stored brief and its state now (no
                                                      lease; ``ludics.fleetworker.takeover``)
  board close <wave> <task> [--pr <n>] ...            a merged task's close-out, in one line (lease;
                                                      ``ludics.fleetworker.closeout``)
  board tally <wave> <task> --message <file> [--turn-id <id>]
                                                      one more of the row's coordinator turns, the
                                                      message sent to a native worker classified as
                                                      routine or an intervention (lease;
                                                      ``ludics.fleetworker.tally``, ludics#1214,
                                                      ludics#1342); replaying a recorded turn ID
                                                      with the same message is a no-op answering as
                                                      the first did

THE PLACEMENTS (ludics#1558; boardstore.py's header is the contract). A row's far-side worktrees
are a structured ``placements`` array of ``{"box", "path"}`` objects beside its fields, never a
string to split. ``set`` takes the reserved pair ``placements=<JSON array>``, which unions its pairs
into the array (so no write erases one another writer recorded), or ``replace_placements=<JSON
array>``, which states the whole array (``[]``: none) and retires a row's pre-#1558 ``farside``
text; it refuses the old key ``farside``. ``placements_field`` is the one near-side emitter of the
union, for ``wave prep`` and ``wave launch`` alike (and of a CLI prep's ``unconfirmed_placements``
hold and launch's ``confirmed_placements`` release, boardstore's UNCONFIRMED); a coordinator adding a worktree by hand writes
the same pair, for example ``'placements=[{"box": "rog", "path": "/home/u/repo-worktrees/w-1-gpu"}]'``,
and repairs or corrects a row with ``replace_placements``. ``place_key`` is the one comparison of
two placements (prep's collision check and farside-close's live-row gate), and ``row_placements``
the one reading of a row's worktrees for it: its ``agent_host`` with ``worktree``, and its array.

THE KEY'S BOUNDARY, a closed list. Two placements name one directory for ``place_key`` exactly when
their boxes have one fleet name (``transport.fleet_name``: ``local`` is this box) and their paths
are equal after these steps, and no others: Unicode NFC; leading slashes collapsed to one;
``os.path.normpath`` (a trailing ``/``, a doubled ``/``, a ``.``, a lexical ``..``); ``str.casefold``
(a case-insensitive volume). Past it, deliberately: a symlink or a hard link (nothing is
``realpath``-ed, most paths being another box's), a ``..`` through a symlink (farside-close keeps a
live row's whole box for it instead), Windows separators and short names, firmlinks and any other
alias a filesystem keeps. A spelling outside the list compares unequal.
``record_placement`` is assign's internal writer: the store unions a requested host/checkout
into the unique worker row's array under the lease lock (boardstore.py's placement contract).
``forget_row`` is ``wave unprep``'s: the store removes a task's row only while it is the given
worker's ``pending`` row (boardstore.py's forget contract). Neither is a board verb.

A row's state is its ``state`` key, a STATE WORD first (``takeover``'s header states the vocabulary,
ludics#810). ``set`` writes any value as given, and warns on stderr (``BOARD WARNING: ...``, the exit
unchanged) for a ``state`` whose first word is no state word and for a ``status`` key, the name
boards before #810 used beside ``state``. ``check`` reads each row's ``state``, or on a row with no
``state`` its ``status``, by the state words and nothing else of the row, the notes or the log -- a
row is done when its phase is a done word (``takeover.phase_of``, THE PHASE: the one rule ``status
--json`` prints too). It prints ``BOARD CHECK <wave>: <n> rows, <d> done, <o> not done``, then a line
per row not done, and exits 0 when every row's state is a done word, 3 when a row's is not (a live word, no state word or
no state: an allowlist), 1 with no board, 4 when the anchor did not answer.

The writers run inside the lease lock after the lease check (``lease.LEASE_MUTATION``), the lock and
check every halt and registry write takes; ``show`` takes neither, so anyone may read a board. Every
argument travels inside one JSON payload, ASCII-escaped, so no cell text is a shell word, a ``sed``
pattern or a delimiter on the near side, over ssh, or on the anchor; the payload rides the far-side
script to the store's fd 3, never one argv word, so no length of it fails execve (ludics-lite#636,
``transport.shipped_python``). A ``key=value`` splits at its
FIRST ``=``: the value is everything after it, ``=`` included. ``--create`` (the board) and ``--new-row``
(``set`` only: the task's row) are read only right after the action, in either order, so no value can
be mistaken for one; ``log`` takes neither and never starts a board, since an append is not idempotent
and a retried first write must be.
"""

import json
import os
import re
import unicodedata

from typing import Any, cast

from ludics import cli
from ludics.fleetworker import boardstore
from ludics.fleetworker.config import Config
from ludics.fleetworker.farside import FLEET_PYTHON
from ludics.fleetworker.identity import check_identity, coordinator_id, die, my_token
from ludics.fleetworker.lease import LEASE_LOST_STATUS, lease_mutation
from ludics.fleetworker.takeover import DONE_STATES, LIVE_STATES, board_document, cmd_takeover, phase_of, row_state, state_word
from ludics.fleetworker.sshlog import not_reached
from ludics.fleetworker.transport import Done, PAYLOAD_ON_FD, err, fleet_name, prelude, run_on, shipped_python

SPAWNED_USAGE = "board spawned <wave> <task> --agent <id> --transport <t> [--model <m>] [--launch-id <id>]"
SPAWNED_FLAGS = {
    "--agent": "agent",
    "--transport": "transport",
    "--model": "model",
    "--launch-id": "launch_id",
}
USAGE = (
    f"board set [--create] [--new-row] <wave> <task> <key=value>... | {SPAWNED_USAGE} | "
    "board note [--create] <wave> <key=value>... | "
    "board log <wave> <text>... | board show <wave> [--json] | board check <wave> | board times <wave> | board takeover <wave> <task> | "
    "board close <wave> <task> [--pr <n>] [--agent <id>] [--evidence <text>] | "
    "board tally <wave> <task> --message <file> [--turn-id <id>]"
)
STATE_WORDS = f"live {', '.join(LIVE_STATES)}; done {', '.join(DONE_STATES)}"

FIND_PYTHON = (
    FLEET_PYTHON
    + 'py=$(fleet_python) || { echo "BOARD REFUSED: no Python >= 3.12 on $BOX to keep the board'
    + " (scripts/py's probe; install one, or name it in LUDICS_PY_CANDIDATES)\" >&2; exit 1; }\n"
)


def store_command(raw: str, find_python: str = FIND_PYTHON) -> str:
    """The far side's last lines: the store's source as the program, its argv after it, and the
    payload on its fd 3 (``transport.shipped_python``; the argv's payload word is PAYLOAD_ON_FD).
    ``schedule.py`` runs the same store, its own refusal in ``find_python``."""
    with open(boardstore.__file__, encoding="utf-8") as f:
        source = f.read()
    return shipped_python(find_python, source, "FLEET_BOARD_PY", raw)


def path_key(path: str) -> str:
    """``place_key``'s path half."""
    return os.path.normpath(re.sub(r"\A/+", "/", unicodedata.normalize("NFC", path))).casefold()


def place_key(cfg: Config, box: str, path: str) -> tuple[str, str]:
    """THE PLACEMENTS' one comparison key (the header), for recorded and proposed paths alike: the
    box's fleet name, and the path NFC-normalized, its leading slashes collapsed to one,
    ``os.path.normpath``-ed and case-folded, so a trailing ``/``, a ``//`` root, a ``.``, a lexical
    ``..``, an NFD spelling and a case-only difference (a case-insensitive volume) compare equal. A
    ``..`` through a symlink is past it: farside-close treats a live path holding one as naming
    every path on its box."""
    return fleet_name(cfg, box), path_key(path)


def row_placements(row: Any) -> list[tuple[str, str]]:
    """A row's worktrees for THE PLACEMENTS' comparison: ``agent_host=`` with ``worktree=`` (its
    worker's own, a native worker's included), then each of its structured placements."""
    fields: Any = cast(dict[str, Any], row).get("fields") if isinstance(row, dict) else None
    got = cast(dict[str, Any], fields) if isinstance(fields, dict) else {}
    host, worktree = str(got.get("agent_host", "")), str(got.get("worktree", ""))
    return ([(host, worktree)] if host and worktree else []) + boardstore.placements_of(row)


def placements_field(pairs: list[tuple[str, str]], key: str = "placements") -> str:
    """THE PLACEMENTS' one emitter (the header): the ``<key>=<JSON array>`` pair a ``board set`` word
    carries (``placements``, a CLI prep's ``unconfirmed_placements`` or launch's
    ``confirmed_placements``), each pair through the store's
    own constructor first (ValueError on a pair outside its shape)."""
    if key not in boardstore.PLACEMENT_PAIRS:
        raise ValueError(f"{key} is no reserved placements pair")
    placed = boardstore.placements_ok([{"box": box, "path": path} for box, path in pairs])
    return f"{key}=" + json.dumps(placed, ensure_ascii=False, separators=(",", ":"))


def fields_of(words: list[str], action: str, verb: str = "board", usage: str = USAGE) -> list[list[str]]:
    """``key=value`` words as [key, value] pairs, split at the first ``=``. The key's grammar is the
    store's to judge; a word with no ``=`` is a usage error here."""
    if not words:
        die(f"{verb} {action}: give at least one <key>=<value> ({usage})")
    pairs: list[list[str]] = []
    for word in words:
        key, sep, value = word.partition("=")
        if not sep:
            die(f"{verb} {action}: expected <key>=<value>, got {json.dumps(word, ensure_ascii=False)} ({usage})")
        pairs.append([key, value])
    return pairs


def spawned_payload(args: list[str]) -> dict[str, object]:
    if len(args) < 2 or not args[0] or not args[1]:
        die(f"board spawned: expected <wave> <task> ({SPAWNED_USAGE})")
    wave, task = args[:2]
    options = args[2:]
    if len(options) % 2:
        die(f"board spawned: expected {SPAWNED_USAGE}")
    payload: dict[str, object] = {"wave": wave, "task": task}
    for flag, value in zip(options[::2], options[1::2], strict=True):
        key = SPAWNED_FLAGS.get(flag)
        if key is None or key in payload or not value.strip() or value.startswith("--"):
            die(f"board spawned: expected {SPAWNED_USAGE}")
        if key == "launch_id" and not boardstore.LAUNCH_ID.fullmatch(value):
            die(f"board spawned: --launch-id must be {boardstore.LAUNCH_ID.pattern} ({SPAWNED_USAGE})")
        payload[key] = value
    if "agent" not in payload or "transport" not in payload:
        die(f"board spawned: expected {SPAWNED_USAGE}")
    return payload


def payload_of(args: list[str]) -> tuple[str, dict[str, object]]:
    """The action and the store's payload for a ``board`` command line, or a usage refusal (exit 2)."""
    action = args[0] if args else ""
    rest = args[1:]
    if action == "show":
        if rest[1:] not in ([], ["--json"]) or not rest:
            die(f"board show: expected <wave> [--json] ({USAGE})")
        return action, {"wave": rest[0], "json": rest[1:] == ["--json"]}
    if action == "spawned":
        return action, spawned_payload(rest)
    if action not in ("set", "note", "log"):
        die(f"board: expected set, spawned, note, log, show, check, times, takeover, close or tally ({USAGE})")
    flags: set[str] = set()
    while rest and rest[0] in ("--create", "--new-row") and rest[0] not in flags:
        flags.add(rest[0])
        rest = rest[1:]
    create = "--create" in flags
    if create and action == "log":
        die(f"board log: takes no --create; start the board with set or note --create ({USAGE})")
    if "--new-row" in flags and action != "set":
        die(f"board {action}: takes no --new-row; a row is a task's, written with set ({USAGE})")
    if not rest:
        die(f"board {action}: expected <wave> ({USAGE})")
    payload: dict[str, object] = {"wave": rest[0]}
    if action != "log":
        payload["create"] = create
    if action == "set":
        payload["new_row"] = "--new-row" in flags
    rest = rest[1:]
    match action:
        case "set":
            if not rest:
                die(f"board set: expected <task> ({USAGE})")
            payload["task"] = rest[0]
            payload["fields"] = fields_of(rest[1:], action)
        case "note":
            payload["fields"] = fields_of(rest, action)
        case _:
            if not rest:
                die(f"board log: expected the line's text ({USAGE})")
            payload["text"] = " ".join(rest)
    return action, payload


def warnings_of(task: str, pairs: list[list[str]]) -> list[str]:
    """``set``'s warnings on a row's state (the header): a ``status`` key, a ``state`` with no state word."""
    shown = json.dumps(task, ensure_ascii=False)
    out: list[str] = []
    for key, value in pairs:
        if key == "status":
            out.append(f"BOARD WARNING: task {shown}: a row's state is its state key, not status; written as given")
        elif key == "state" and state_word(value) is None:
            out.append(f"BOARD WARNING: task {shown}: state={json.dumps(value, ensure_ascii=False)} starts with no"
                       f" state word ({STATE_WORDS}); written as given")
    return out


def cmd_check(cfg: Config, args: list[str]) -> int:
    if len(args) != 1 or not args[0]:
        die(f"board check: expected <wave> ({USAGE})")
    wave = args[0]
    doc = board_document(cfg, wave)
    if isinstance(doc, int):
        return doc
    tasks: Any = doc.get("tasks")
    rows = [cast(dict[str, Any], r) for r in cast(list[Any], tasks) if isinstance(r, dict)] if isinstance(tasks, list) else []
    left: list[str] = []
    for row in rows:
        raw: Any = row.get("fields")
        fields = {str(k): str(v) for k, v in cast(dict[Any, Any], raw).items()} if isinstance(raw, dict) else {}
        task = json.dumps(str(row.get("task")), ensure_ascii=False)
        state = row_state(fields)
        if state is None:
            left.append(f"- {task}: no state")
            continue
        key, value = state
        phase = phase_of(fields)
        if phase in DONE_STATES:
            continue
        why = "live" if phase == "active" else f"no state word: {STATE_WORDS}"
        left.append(f"- {task}: {key}={json.dumps(value, ensure_ascii=False)} ({why})")
    cli.say(f"BOARD CHECK {wave}: {len(rows)} rows, {len(rows) - len(left)} done, {len(left)} not done")
    for line in left:
        cli.say(line)
    return 3 if left else 0


def mutate(cfg: Config, action: str, raw: str, *, stdout_to_stderr: bool = False, lost: int = 1) -> Done:
    """One board mutation, checked and performed under the shared coordinator lease protocol; a lease
    that is not this coordinator's exits ``lost`` (lease.py, THE LOST LEASE STATUS)."""
    check_identity(cfg)
    script = prelude(cfg, cfg.anchor) + lease_mutation(lost) + store_command(raw)
    return run_on(cfg, cfg.anchor, script,
                  ["BOARD", my_token(cfg), cfg.lock_wait, action, coordinator_id(cfg), PAYLOAD_ON_FD],
                  stdout_to_stderr=stdout_to_stderr)


def cmd_board(cfg: Config, args: list[str]) -> int:
    if args[:1] == ["takeover"]:
        return cmd_takeover(cfg, args[1:])
    if args[:1] == ["check"]:
        return cmd_check(cfg, args[1:])
    if args[:1] == ["times"]:
        from ludics.fleetworker.wavetimes import cmd_times

        if len(args) != 2 or not args[1]:
            die(f"board times: expected <wave> ({USAGE})")
        return cmd_times(cfg, args[1])
    if args[:1] == ["close"]:
        from ludics.fleetworker.closeout import cmd_close

        return cmd_close(cfg, args[1:])
    if args[:1] == ["tally"]:
        from ludics.fleetworker.tally import cmd_tally

        return cmd_tally(cfg, args[1:])
    action, payload = payload_of(args)
    if action == "set":
        for line in warnings_of(cast(str, payload["task"]), cast(list[list[str]], payload["fields"])):
            err(line)
    raw = json.dumps(payload, separators=(",", ":"))
    if action == "show":
        script = prelude(cfg, cfg.anchor) + "shift 3\n" + store_command(raw)
        argv = ["BOARD", "x", "x", action, "x", PAYLOAD_ON_FD]
        done = run_on(cfg, cfg.anchor, script, argv)
    else:
        done = mutate(cfg, action, raw, lost=cfg.lease_loss_status)
    if done.unreachable:
        cli.say(not_reached(done, "BOARD", cfg.anchor))
        return 4
    return done.rc


def record_placement(cfg: Config, wave: str, worker: str, host: str, checkout: str) -> int:
    """Assign's idempotent placement union, performed inside the board writer's lease lock: 0, 1
    refused, ``LEASE_LOST_STATUS`` the lease is not this coordinator's, 4 the anchor did not answer."""
    raw = json.dumps({"wave": wave, "worker": worker, "host": host, "checkout": checkout})
    done = mutate(cfg, "placement", raw, stdout_to_stderr=True, lost=LEASE_LOST_STATUS)
    return 4 if done.unreachable else done.rc


def forget_row(cfg: Config, wave: str, task: str, worker: str, state: str = "pending",
               *, expected: dict[str, str] | None = None) -> int:
    """``wave unprep``'s internal row removal: a compare-and-delete inside the board writer's lease
    lock (boardstore.py's forget contract). 0 removed or no row, 1 refused, 4 the anchor did not answer."""
    raw = json.dumps({"wave": wave, "task": task, "worker": worker, "state": state,
                      **({"expected_fields": list(expected.items())} if expected is not None else {})})
    done = mutate(cfg, "forget", raw, stdout_to_stderr=True, lost=cfg.lease_loss_status)
    return 4 if done.unreachable else done.rc

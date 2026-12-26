"""``status --json [--since <hours>]`` (ludics#1165): one read-only document for observers.

An observer of the anchor (Flotilla's issue-wave panel, lukstafi/flotilla#8) read four layouts of its
own -- the board files, the lease file (dropping its token), the ``HALT`` file and ``execution
list`` -- and guessed from a row's free-text state when a task was finished. This verb is that read,
owned here: a closed document, and a row's phase as Ludics derives it (``takeover``'s THE PHASE).

``status`` with any other first argument is a CLI worker's stall read, ``status <box> <name>``
(``workers.cmd_status``), unchanged: a box name never starts with ``-``, so ``--json`` names this form.

THE BOX'S WINDOW (ludics#1698). ``status <box>``, the box alone, says what keeps correctness work off
it: one line per outstanding measurement on the box, ``STATUS <box>: held by <facts>``, and one per
live pending-window mark naming it, ``STATUS <box>: <facts>`` (registry.py, THE HOLDER'S FACTS: the
window's wave, task and deadline, the same clause every refusal behind it adds), or ``STATUS <box>:
no measurement holds <box>, and no window is pending there``. Then one line for the box's short-batch
lane (slot.py's THE SHORT LANE, ludics#1749), ``STATUS <box>: short-batch lane slot <n> of <N> ...``
or ``STATUS <box>: no short-batch lane (...)``, worked out as the slot works it out, from the box's
slot and GPU-token counts and the slot reservations the ``list`` read holds: the box's policy, never whether that
slot is held now (``execution slot --holders`` on the box, or ``status <box> <name> --slots``, reads
that). Exit 0 said; 1 a registry or
pending-window read that failed or did not parse (said, with what was read); 2 usage (a box not in
FLEET_BOXES); 4 the anchor did not answer (``STATUS UNREACHABLE <anchor>``). It reads the registry's
``pending-windows`` and then its ``list`` (active, compact), lease-free, and nothing else; a mark it
cannot read counts on every box, as tip-run counts it. Two reads, not one snapshot, in that order: a
window's opening publishes its record before it removes its mark, so a window pending or open
across the call is seen by one read or the other, and a readable mark on the box whose window the
later read lists as a measurement window on the box is said only as the open window (an
unreadable mark, and a mark beside an ordinary measurement of the same id, are always said: the
registry holds both). A record matches the box by its exact name
(``slot.measurement_records``, the selector ``execution slot`` and tip-run refuse on; ``execution
list --host`` is the read that folds aliases).

THE DOCUMENT, version 2 (this header is the one statement of it; version 1 had one ``coordinator``,
before a lease was a set of repositories, ludics#1429). One JSON object on stdout:

  version       2
  anchor        the anchor box read (FLEET_ANCHOR)
  generated_at  this box's clock, boardstore's STAMP (``%Y-%m-%dT%H:%M:%SZ``)
  since_hours   the window given, a number, or null for every board
  leases        one per coordinator lease: {"host", "since", "repositories", "halt"}, host and since
                each a string or null, repositories in current lease order, halt that wave's halt
                as ``halt`` below. A named release can remove the core project. The token is omitted.
                Null when the leases could not be read, which ``errors`` then names
  halt          the fleet-wide HALT marker's text (``""`` for an empty one), or null with no halt --
                and null when HALT could not be read, which ``errors`` then names
  waves         one per board, in name order (only those the window keeps):
                {"wave", "created_at", "created_by", "updated_at", "notes": {key: text}, "tasks": [...]},
                each task, in board order:
                {"task", "updated_at", "state", "state_word", "phase", "issue", "repository", "pr",
                 "merge", "branch", "worker", "agent", "agent_host", "exec_hosts", "worktree", "kind",
                 "model", "transport"}
                ``state`` is the row's ``state`` (else its ``status``) as written, or null;
                ``state_word`` its STATE WORD or null; ``phase`` one of active, merged, done, closed,
                dropped, unknown (THE PHASE); ``exec_hosts`` a list, takeover's THE EXECUTION
                HOSTS, from the row's placements and ``executions`` below (the placements alone when
                that is null), never the row's stored text; every other key above is the row's value as
                written, or null when the row has none. The comparison fields are included only
                when present on the row, as stored strings (including a recorded "0"):
                ``tier``, ``source``, ``reassignment_reason``, ``planner``, ``planner_effort``, ``launched_at``,
                ``interventions``, ``routine_answers``, ``relaunches``,
                ``counted_from``, ``interventions_from``, ``routine_answers_from``, ``relaunches_from``.
                The latter four are the board's partial-count markers. The board's tally writes
                counts as decimal strings.
  executions    the registry's open records, as ``execution list --active --compact`` gives them (the
                compact form drops ``history`` and ``lease_token``, the coordinator's token, and this
                verb drops those two keys again should a record carry them), or null when unread
  errors        [{"source": "board"|"boards"|"lease"|"halt"|"executions", "wave"?, "why"}]: each read
                that failed; ``board`` names one board the scan refused, the rest went on

Adding a key keeps the version; removing or renaming one, or changing what one means, bumps it.

Exit: 0 printed, every source read; 3 printed, with ``errors`` (a reader takes the document as partial
then: no source in ``errors`` reads as empty or absent); 4 the anchor did not answer, nothing on
stdout and ``STATUS UNREACHABLE <anchor>`` (or ``UNRESOLVED``: sshlog.py) on stderr; 2 usage.

What it reads, and nothing else (the boundary, an allowlist): on the anchor only, ``boards/<wave>.json``
(the board store's ``scan``: no lock, as ``board show``; each write is one ``os.replace``, so each board
is whole), each lease's ``host=``, ``since=`` and ``repo=`` lines and the halts (lease.py's ``ANCHOR_FACTS``: no lock,
no lease, no identity), and the registry's ``list`` with ``active`` and ``compact`` (``execution list``'s
own read, under the registry's ``executions.lock`` as every ``execution list`` takes it). Three anchor
calls, whatever the number of boards. Not read: board logs (left out of the document), worker
processes, GitHub, the dashboard, any other box. ``phase`` reads a row's state's first word and nothing
else of the row. It writes nothing of its own (the registry's read may create its lock file, as any
``execution list`` does), takes no lease and needs no coordinator identity.

What it is not: an atomic snapshot of the fleet. Each board is one atomic document and the
executions one locked registry read, but the lease, the halt, the boards and the registry may each
move between the three reads. Orchestration (wavedrive's dependency and hold reads) keeps its own
``state_word`` reads; nothing here changes them.
"""

import json
import math
import re
from datetime import datetime, timezone
from typing import Any, cast

from ludics import cli
from ludics.fleetworker import lease
from ludics.fleetworker.board import store_command
from ludics.fleetworker.boardstore import COUNTERS, PLANNER_KEYS, STAMP
from ludics.fleetworker.config import SHORT_BOUND, Config, SpecError, box_correctness_slots, box_cpu_on_tokens, box_gpu_tokens, in_roster
from ludics.fleetworker.execution import listing, pending_windows, records_of
from ludics.fleetworker.registry import holder_facts, pending_facts
from ludics.fleetworker.slot import Reservation, lane_slot, measurement_records, slot_reservations, slots_text
from ludics.fleetworker.identity import die
from ludics.fleetworker.takeover import exec_hosts, phase_of, row_state, state_word
from ludics.fleetworker.sshlog import not_reached
from ludics.fleetworker.transport import PAYLOAD_ON_FD, Done, err, prelude, run_on

USAGE = "status --json [--since <hours>] | status <box> <name> [--tree] [--slots]"
VERSION = 2
HOURS = re.compile(r"[0-9]+(\.[0-9]+)?")
# The task keys printed as the row holds them (THE DOCUMENT), in their printed order around the
# derived ones.
ROW_KEYS = ("issue", "repository", "pr", "merge", "branch", "worker", "agent", "agent_host")
TAIL_KEYS = ("worktree", "kind", "model", "transport")
COMPARISON_KEYS = ("tier", "source", "reassignment_reason", *PLANNER_KEYS, "launched_at", *COUNTERS,
                   "counted_from", *(f"{key}_from" for key in COUNTERS))
# Keep these exclusions aligned with the shipped registry.lease_free compact listing.
SECRET_KEYS = frozenset({"history", "lease_token"})


class Unreachable(Exception):
    """The anchor did not answer one of the three reads (``done``, the one that failed)."""

    def __init__(self, done: Done) -> None:
        super().__init__()
        self.done = done


def since_of(args: list[str]) -> float | None:
    """``--json [--since <hours>]``'s window, or the usage refusal (exit 2)."""
    if args[:1] != ["--json"]:
        die(f"status: expected --json ({USAGE})")
    rest = args[1:]
    if not rest:
        return None
    if rest[0] != "--since" or len(rest) != 2:
        die(f"status --json: expected [--since <hours>] ({USAGE})")
    hours = float(rest[1]) if HOURS.fullmatch(rest[1]) else math.nan
    if not math.isfinite(hours) or hours <= 0:
        die(f"status --json: --since takes a positive number of hours, not {json.dumps(rest[1], ensure_ascii=False)}")
    return hours


def text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def task_of(row: dict[str, Any], wave: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    """One row as THE DOCUMENT's task, its execution hosts from the registry's ``records`` too."""
    raw: Any = row.get("fields")
    fields = {str(k): v for k, v in cast(dict[Any, Any], raw).items() if isinstance(v, str)} if isinstance(raw, dict) else {}
    state = row_state(fields)
    out: dict[str, Any] = {
        "task": text_or_none(row.get("task")),
        "updated_at": text_or_none(row.get("updated_at")),
        "state": state[1] if state is not None else None,
        "state_word": state_word(state[1]) if state is not None else None,
        "phase": phase_of(fields),
    }
    for key in ROW_KEYS:
        out[key] = fields.get(key)
    out["exec_hosts"] = exec_hosts(row, wave, fields.get("worker"), records)
    for key in TAIL_KEYS:
        out[key] = fields.get(key)
    out.update({key: fields[key] for key in COMPARISON_KEYS if key in fields})
    return out


def wave_of(doc: dict[str, Any], records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """One board as THE DOCUMENT's wave. Without the registry's ``records`` each task's ``exec_hosts`` is its
    placements' alone."""
    notes: Any = doc.get("notes")
    tasks: Any = doc.get("tasks")
    return {
        "wave": text_or_none(doc.get("wave")),
        "created_at": text_or_none(doc.get("created_at")),
        "created_by": text_or_none(doc.get("created_by")),
        "updated_at": text_or_none(doc.get("updated_at")),
        "notes": {str(k): v for k, v in cast(dict[Any, Any], notes).items() if isinstance(v, str)} if isinstance(notes, dict) else {},
        "tasks": [task_of(cast(dict[str, Any], r), str(doc.get("wave")), records or [])
                  for r in cast(list[Any], tasks) if isinstance(r, dict)] if isinstance(tasks, list) else [],
    }


def read_boards(cfg: Config, since: float | None, errors: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The store's ``scan`` on the anchor: the boards the window keeps, each refusal into ``errors``."""
    raw = json.dumps({"since_hours": since}, separators=(",", ":"))
    script = prelude(cfg, cfg.anchor) + "shift 3\n" + store_command(raw)
    done = run_on(cfg, cfg.anchor, script, ["BOARD", "x", "x", "scan", "x", PAYLOAD_ON_FD], capture=True)
    if done.unreachable:
        raise Unreachable(done)
    try:
        decoded: Any = json.loads(done.out) if done.rc == 0 else None
    except ValueError:
        decoded = None
    if not isinstance(decoded, dict):
        why = f"the board scan exited {done.rc}" if done.rc != 0 else "the board scan's answer is not its JSON object"
        errors.append({"source": "boards", "why": why})
        return []
    scanned = cast(dict[str, Any], decoded)
    boards: Any = scanned.get("boards")
    refused: Any = scanned.get("refused")
    for entry in cast(list[Any], refused) if isinstance(refused, list) else []:
        if isinstance(entry, dict):
            item = cast(dict[str, Any], entry)
            errors.append({"source": "board", "wave": str(item.get("wave")), "why": str(item.get("why"))})
    # In the scan's name order (boardstore's header): a board's wave is its file's name.
    return [cast(dict[str, Any], b) for b in cast(list[Any], boards) if isinstance(b, dict)] if isinstance(boards, list) else []


def read_facts(cfg: Config, errors: list[dict[str, str]]) -> tuple[list[dict[str, Any]] | None, str | None]:
    """The leases (never a token) and the fleet-wide halt's text, from ``ANCHOR_FACTS``."""
    facts = lease.anchor_facts(cfg)
    if isinstance(facts, Done):
        raise Unreachable(facts)

    def text(halt: lease.Halt, of: str) -> str | None:
        if halt.state == "unread":
            errors.append({"source": "halt", "why": facts.why or f"{of} on the anchor could not be read"})
        return halt.text if halt.state == "present" else None

    if facts.leases is None:
        errors.append({"source": "lease", "why": facts.why or "the leases on the anchor could not be read"})
    fleet = text(facts.halt, "HALT")
    leases = None if facts.leases is None else [
        {"host": held.host, "since": held.since, "repositories": held.repos,
         "halt": text(held.halt, f"the HALT of the lease on {' '.join(held.repos)}")}
        for held in facts.leases
    ]
    return leases, fleet


def read_executions(cfg: Config, errors: list[dict[str, str]]) -> list[dict[str, Any]] | None:
    """The registry's open records, compact (``execution list --active --compact``'s read)."""
    done = listing(cfg, options={"active": True, "compact": True})
    if done.unreachable:
        raise Unreachable(done)
    records = records_of(done.out) if done.rc == 0 else None
    if records is None:
        why = f"the registry listing exited {done.rc}" if done.rc != 0 else "the registry listing is not a JSON array of records"
        errors.append({"source": "executions", "why": why})
        return None
    return [{k: v for k, v in record.items() if k not in SECRET_KEYS} for record in records]


def cmd_status_json(cfg: Config, args: list[str]) -> int:
    since = since_of(args)
    errors: list[dict[str, str]] = []
    try:
        leases, halt = read_facts(cfg, errors)
        boards = read_boards(cfg, since, errors)
        executions = read_executions(cfg, errors)
    except Unreachable as unread:
        err(not_reached(unread.done, "STATUS", cfg.anchor))
        return 4
    document = {
        "version": VERSION,
        "anchor": cfg.anchor,
        "generated_at": datetime.now(timezone.utc).strftime(STAMP),
        "since_hours": since,
        "leases": leases,
        "halt": halt,
        "waves": [wave_of(board, executions) for board in boards],
        "executions": executions,
        "errors": errors,
    }
    cli.say(json.dumps(document, ensure_ascii=False))
    return 3 if errors else 0


def cmd_status_box(cfg: Config, args: list[str]) -> int:
    """THE BOX'S WINDOW (see the header): ``status <box>``."""
    box = args[0]
    if not in_roster(cfg, box):
        die(f"status: {box} is not a FLEET_BOXES entry ({cfg.boxes}); status <box> [<name>]")
    # The marks first (see the header): an opening publishes its record before it removes its mark.
    marked = pending_windows(cfg)
    if marked.unreachable:
        err(not_reached(marked, "STATUS", cfg.anchor))
        return 4
    done = listing(cfg, options={"active": True, "compact": True})
    if done.unreachable:
        err(not_reached(done, "STATUS", cfg.anchor))
        return 4
    records = records_of(done.out) if done.rc == 0 else None
    try:
        decoded: Any = json.loads(marked.out) if marked.rc == 0 else None
    except ValueError:
        decoded = None
    marks = (cast(list[dict[str, Any]], decoded) if isinstance(decoded, list)
             and all(isinstance(m, dict) for m in cast(list[Any], decoded)) else None)
    lines: list[str] = []
    held = measurement_records(records or [], box)
    lines += [f"STATUS {box}: held by {holder_facts(r)}" for r in held]
    # A window that opened between the two reads is said once, as open (see the header): only a
    # readable mark whose own id the later read lists as a measurement on this box.
    opened = {str(r.get("request_id")).lower() for r in held if r.get("window") is True}
    if marks is not None:
        for mark in marks:
            if not mark.get("unreadable") and mark.get("box") == box and str(mark.get("id")).lower() in opened:
                continue
            if mark.get("unreadable"):
                lines.append(f"STATUS {box}: pending-window mark {mark.get('id')} is unreadable, so a window may wait"
                             f" for {box}")
            elif mark.get("box") == box:
                lines.append(f"STATUS {box}: {pending_facts(mark)}")
    if records is None:
        lines.append(f"STATUS {box}: the anchor's registry could not be read (exit {done.rc}), so what holds {box} is unknown")
    if marks is None:
        lines.append(f"STATUS {box}: the anchor's pending windows could not be read (exit {marked.rc}), so whether a"
                     f" window waits for {box} is unknown")
    for line in lines or [f"STATUS {box}: no measurement holds {box}, and no window is pending there"]:
        cli.say(line)
    cli.say(lane_line(cfg, box, records))
    return 1 if records is None or marks is None else 0


def lane_line(cfg: Config, box: str, records: list[dict[str, Any]] | None) -> str:
    """THE SHORT LANE's policy on ``box`` (see the header): its slot, or why it has none."""
    try:
        cap = box_correctness_slots(cfg, box)
        tokens = box_gpu_tokens(cfg, box)
        shared = box_cpu_on_tokens(cfg, box)
    except SpecError as exc:
        return f"STATUS {box}: the short-batch lane is unknown: {exc}"
    held = slot_reservations(records or [], box) if cap >= 2 else []  # one slot reserves nothing (THE RESERVED SLOT)
    if records is None and (lane_slot(cap, tokens, None, shared)
                            != lane_slot(cap, tokens, Reservation(cap, "", False), shared)):
        return f"STATUS {box}: the short-batch lane is unknown: a slot reservation would take it, and the registry was not read"
    lane = lane_slot(cap, tokens, Reservation(cap, str(held[0].get("request_id")), False) if held else None, shared)
    if lane is not None:
        return (f"STATUS {box}: short-batch lane slot {lane} of {cap} (only a batch declaring --short, bounded"
                f" {SHORT_BOUND}s, takes it)")
    why = slots_text(cap, tokens) + (f", one reserved for the integration loop by {held[0].get('request_id')}"
                                     if held else "")
    return f"STATUS {box}: no short-batch lane ({why})"

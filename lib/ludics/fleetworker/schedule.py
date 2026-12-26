"""``schedule``: the cross-coordinator's schedule on the anchor (ludics#2055).

  schedule show [--json]                                   the markdown view, or the document; exit 5
                                                           when there is none
  schedule take                                            become its keeper, starting it when absent
  schedule set [--new-project] <project> <key=value>...    one project's fields
  schedule set <key=value>...                              the schedule's own dates

The document, its fields, who may write it and what it refuses are THE SCHEDULE in
``ludics.fleetworker.boardstore``'s header; that store runs on the anchor as it does for ``board``.
Here is what the near side alone knows: the caller's name (``<host>/<coordinator id>``, as a lease
records it) and the fleet's configuration, by which ``shares`` may name roster boxes only, none
above its correctness slots. Both are checked when a share is set, never of a stored one.

The writers take the lease lock without a lease (``LOCKED``), so they run nothing but the store's
``schedule-`` actions, which write ``schedule.json`` alone. ``show`` takes no lock and needs no identity.
"""

import json
from typing import cast

from ludics import cli
from ludics.fleetworker import boardstore
from ludics.fleetworker.board import fields_of, store_command
from ludics.fleetworker.config import Config, SpecError, box_correctness_slots, in_roster, short_hostname
from ludics.fleetworker.farside import FLEET_PYTHON
from ludics.fleetworker.identity import check_identity, die
from ludics.fleetworker.sshlog import not_reached
from ludics.fleetworker.transport import PAYLOAD_ON_FD, err, prelude, run_on

USAGE = (
    "schedule show [--json] | schedule take | schedule set [--new-project] <project> <key=value>... | "
    "schedule set <key=value>..."
)

FIND_PYTHON = (
    FLEET_PYTHON
    + 'py=$(fleet_python) || { echo "SCHEDULE REFUSED: no Python >= 3.12 on $BOX to keep the schedule'
    + " (scripts/py's probe; install one, or name it in LUDICS_PY_CANDIDATES)\" >&2; exit 1; }\n"
)

# The writers' prelude: the lock every anchor write takes (lease.py's), and no lease check. Args:
# lockwait, then the store's.
LOCKED = r"""lockwait="$1"; shift
mkdir -p "$ANCHOR_STATE" 2>/dev/null; lock="$ANCHOR_STATE/COORDINATOR.lock"
msg=$(take_lock "$lock" "$lockwait" "SCHEDULE FAILED: lease lock on $BOX") || { echo "$msg"; exit 1; }
trap 'release_lock "$lock"' EXIT
"""


def shares_refusal(cfg: Config, text: str) -> str:
    """Why this fleet cannot give these shares, or "" (a text off the grammar is the store's to refuse)."""
    try:
        shares = boardstore.shares_of(text)
    except ValueError:
        return ""
    for box, slots in shares.items():
        if not in_roster(cfg, box):
            return f"shares name {box}, which is not in FLEET_BOXES ({cfg.boxes})"
        try:
            cap = box_correctness_slots(cfg, box)
        except SpecError as exc:
            return str(exc)
        if slots > cap:
            return f"shares give {box} {slots} slots, above its {cap} (FLEET_BOX_CORRECTNESS_SLOTS)"
    return ""


def set_payload(args: list[str]) -> dict[str, object]:
    """``set``'s payload: the first word is the project unless it holds a ``=``, which no name does."""
    new = args[:1] == ["--new-project"]
    rest = args[1:] if new else args
    project = rest[0] if rest and "=" not in rest[0] else None
    if (new and project is None) or (project is not None and (not project or project.startswith("-"))):
        die(f"schedule set: expected [--new-project] <project> <key=value>... ({USAGE})")
    pairs = fields_of(rest if project is None else rest[1:], "set", "schedule", USAGE)
    return {"project": project, "new_project": new, "fields": pairs}


def cmd_schedule(cfg: Config, args: list[str]) -> int:
    action, rest = args[0] if args else "", args[1:]
    payload: dict[str, object] = {}
    if action == "show" and rest in ([], ["--json"]):
        payload = {"json": rest == ["--json"]}
    elif action == "set":
        payload = set_payload(rest)
        for key, value in cast(list[list[str]], payload["fields"]):
            why = shares_refusal(cfg, value) if key == "shares" else ""
            if why:
                err(f"SCHEDULE REFUSED: {why}; nothing written")
                return 1
    elif action != "take" or rest:
        die(f"schedule: expected show [--json], take or set ({USAGE})")
    script, argv = prelude(cfg, cfg.anchor), ["schedule-show", "x", PAYLOAD_ON_FD]
    if action != "show":
        script += LOCKED
        argv = [cfg.lock_wait, f"schedule-{action}", f"{short_hostname()}/{check_identity(cfg)}", PAYLOAD_ON_FD]
    done = run_on(cfg, cfg.anchor, script + store_command(json.dumps(payload), FIND_PYTHON), argv)
    if done.unreachable:
        cli.say(not_reached(done, "SCHEDULE", cfg.anchor))
        return 4
    return done.rc

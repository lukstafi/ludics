"""``wave defaults``: the default workers for one project's waves.

``issue-wave/worker-defaults.json`` says which workers, reviewer, planner and critic a wave runs
when the user leaves them open (issue-wave SKILL.md, *Launch*). The choice follows the project and
not the coordinator: whichever runtime coordinates, a project's waves run the same models. This verb
is the file's one reader:

    fleet-worker.sh wave defaults --project <core>

THE FILE, a fail-closed allowlist: a key not listed here, a required one missing, a value of the
wrong shape, or a key given twice in one object (JSON keeps the last, so a second entry for a
project would drop the first in silence) is a usage refusal (exit 2) that names it, before anything
is printed.

  <core>     a lineup: the part of a ``wave.json`` that a wave of that project takes. ``<core>`` is
             the wave's core project, the name in its wave id and of its plan (``wave-<date>-<core>``).
             A lineup's keys are ``LINEUP_KEYS``, the wave file's own (wave.py, THE WAVE FILE):
             ``kind``, ``profiles``, ``split``, ``review``, ``planning``. ``kind`` is required.
  default    required: the lineup of every project the file does not name.

THE VARIANTS. The file is a copy of one of ``issue-wave/worker-defaults/*.json``, each a whole
defaults file, so switching the site's models is copying another over it. The verb reads the copy
alone; test_fleetworker_wave.py holds it to be one of them, and each of them to THE FILE.

A LINEUP IS WHOLE. Nothing is inherited or merged: a project's lineup is read as it is written, so
an edit to ``default``, or to another project, never moves it.

NO TRANSPORT. The file says which models a project's workers are, never how they run: ``transport``
is no key of it, of a lineup or of a profile. The verb fills in ``cli`` for each, which any
coordinator can launch. Running a task on a native worker instead is the coordinator's call, made in
its wave file (issue-wave SKILL.md, *Launch*).

WHAT IT PRINTS. Stdout is the lineup with its transports filled in, as indented JSON and nothing
else, to put in the wave file beside the wave's own keys. Stderr is one line: ``WAVE DEFAULTS <core>: its own lineup``, or ``...
no lineup of its own: the default one``.

WHAT IT CHECKS, for every lineup in the file and not only the one asked for: as printed, and read
beside placeholder values for the wave's own required keys, it must be a wave file
(``wave.parse_wave``).

The boundary: it reads the shipped file beside the templates and nothing else (no wave directory,
board, lease or halt), and writes nothing. It does not know which projects the site has: an unknown
name gets the default lineup, and stderr says so. The user's own choices for a wave are not in this
file; they replace what it prints (issue-wave SKILL.md, *Launch*).
"""

import json
import os
from typing import Any, cast

from ludics import cli
from ludics.fleetworker.config import Config
from ludics.fleetworker.identity import die
from ludics.fleetworker.wave import USAGE, WORD, parse_wave
from ludics.fleetworker.waveprep import TEMPLATES

DEFAULTS = os.path.join(os.path.dirname(TEMPLATES), "worker-defaults.json")
DEFAULT = "default"
LINEUP_KEYS = ("kind", "profiles", "split", "review", "planning")
TRANSPORT = {"transport": "cli"}
# The wave's own required keys, as placeholders: what a lineup is read beside (WHAT IT CHECKS).
OWN_KEYS: dict[str, Any] = {"wave": "w", "repository": "o/r", "checkout": "/c", "worker_prefix": "w",
                            "agent_host": "h", "standing_purpose": "p"}


def an_object(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    return cast(dict[str, Any], value)


def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """``json.load``'s object hook: an object as a dict, or ValueError on a key given twice (THE FILE)."""
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"the key {json.dumps(key)} is given twice in one object")
        out[key] = value
    return out


def printed(lineup: dict[str, Any]) -> dict[str, Any]:
    """The lineup as the wave file takes it: each worker's transport filled in (NO TRANSPORT), keys in ``LINEUP_KEYS`` order."""
    out: dict[str, Any] = {**TRANSPORT, **{key: lineup[key] for key in LINEUP_KEYS if key in lineup}}
    if "profiles" in out:
        out["profiles"] = {name: {**TRANSPORT, **entry} for name, entry in out["profiles"].items()}
    return out


def check_lineup(value: Any, what: str) -> None:
    """ValueError naming the first thing wrong with one lineup (THE FILE, WHAT IT CHECKS)."""
    lineup = an_object(value, what)
    unknown = sorted(set(lineup) - set(LINEUP_KEYS))
    if unknown:
        raise ValueError(f"{what} has unknown key(s) {', '.join(unknown)} (it takes {', '.join(LINEUP_KEYS)})")
    if "kind" not in lineup:
        raise ValueError(f"{what} lacks kind")
    for name, entry in an_object(lineup.get("profiles", {}), f"{what}.profiles").items():
        if "transport" in an_object(entry, f"{what}.profiles.{name}"):
            raise ValueError(f"{what}.profiles.{name} names a transport, which is the coordinator's call and not a default's")
    try:
        parse_wave("/wave.json", {**OWN_KEYS, **printed(lineup)})
    except ValueError as exc:
        raise ValueError(f"{what} is no part of a wave file: {exc}") from exc


def parse_defaults(value: Any) -> dict[str, Any]:
    """The file's content (THE FILE), or ValueError naming the first thing wrong with it."""
    data = an_object(value, "the defaults file")
    if DEFAULT not in data:
        raise ValueError(f"the defaults file lacks {DEFAULT}")
    for project, lineup in data.items():
        if not WORD.fullmatch(project):
            raise ValueError(f"the defaults file names {json.dumps(project)}, which does not match {WORD.pattern}")
        check_lineup(lineup, project)
    return data


def lineup_of(data: dict[str, Any], project: str) -> tuple[dict[str, Any], bool]:
    """The project's lineup as printed, and whether it is its own (not the default one)."""
    own = project != DEFAULT and project in data
    return printed(cast(dict[str, Any], data[project if own else DEFAULT])), own


def load_defaults(path: str = DEFAULTS) -> dict[str, Any]:
    """The defaults file at ``path``, or a usage refusal naming what is wrong with it."""
    try:
        with open(path, encoding="utf-8") as f:
            value: Any = json.load(f, object_pairs_hook=unique_keys)
    except (OSError, ValueError) as exc:
        die(f"wave defaults: {path} is not a readable JSON defaults file ({exc})")
    try:
        return parse_defaults(value)
    except ValueError as exc:
        die(f"wave defaults: {path}: {exc}")


def cmd_defaults(cfg: Config, args: list[str], path: str = DEFAULTS) -> int:
    del cfg  # the verb reads the shipped file alone: no state directory, anchor or lease
    match args:
        case ["--project", project]:
            if not WORD.fullmatch(project):
                die(f"wave defaults: --project {json.dumps(project)} does not match {WORD.pattern}")
        case _:
            die("wave defaults: it takes --project <core>, the wave's core project, and nothing else (the defaults follow the"
                f" project, not the coordinator's kind); usage: {USAGE}")
    lineup, own = lineup_of(load_defaults(path), project)
    cli.say(json.dumps(lineup, indent=2))
    cli.note(f"WAVE DEFAULTS {project}", "its own lineup" if own else "no lineup of its own: the default one")
    return 0

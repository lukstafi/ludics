"""``wave defaults``: the site's default workers for one coordinator, a project's override applied.

``issue-wave/worker-defaults.json`` says which workers, reviewer, planner and critic a wave runs
when the user leaves them open (issue-wave SKILL.md, *Launch*). A project can differ from the site:
this repository's waves run native Claude workers with no A/B split, where the site's Claude
coordinator splits every wave between two CLI profiles. Applying such a difference by hand to a
copied fragment is a merge a coordinator can get wrong in silence, so this verb is the file's one
reader:

    fleet-worker.sh wave defaults <claude|codex|gemini> [--project <core>]

THE FILE, a fail-closed allowlist: a key not listed here, a required one missing, a value of the
wrong shape, or a key given twice in one object (JSON keeps the last, so a second ``projects``
entry for a project would drop the first in silence) is a usage refusal (exit 2) that names it,
before anything is printed.

  <kind>     each of ``KINDS``, required: the fragment a coordinator of that kind puts in its
             ``wave.json``. Its keys are ``FRAGMENT_KEYS``, the wave file's own (wave.py, THE WAVE
             FILE): ``transport``, ``kind``, ``profiles``, ``split``, ``review``, ``planning``.
             ``transport`` and ``kind`` are required, and no value is ``null``.
  projects   optional: ``{<core>: {<kind>: {<fragment key>: <value> | null}}}``, a project's
             override of a kind's fragment. ``<core>`` is the wave's core project, the name in its
             wave id and of its plan (``wave-<date>-<core>``). An override names at least one key.

THE OVERRIDE is applied key by key, and whole: a key it names replaces the fragment's value (there
is no merge inside ``profiles``, ``review`` or ``planning``: an override that changes one profile
restates them all), and ``null`` removes the key. A project with no override for the kind, and no
``--project``, get the kind's fragment as it stands.

WHAT IT PRINTS. Stdout is the resolved fragment, as indented JSON and nothing else, to put in the
wave file beside the wave's own keys. Stderr is one line: ``WAVE DEFAULTS <kind>: project <core>
overrides <keys>`` (in ``FRAGMENT_KEYS`` order), ``... no override for project <core>``, or ``...
the site's fragment`` when no project was named.

WHAT IT CHECKS, for every fragment the file can resolve to and not only the one asked for: read
beside placeholder values for the wave's own required keys, it must be a wave file
(``wave.parse_wave``). So an override that removes ``profiles`` under a ``split`` that still names
them refuses here, with the kind and project it is in, and not at a wave's first ``prep``. Two
things a wave file allows and a default does not are refused too: a transport of the wave's own
worker that is none of ``PROFILE_TRANSPORTS`` (an app worker is the user's explicit choice, never a
default), and a native worker, the wave's own or a profile's, of another kind than the
coordinator's, since a runtime spawns its own provider's subagents only and another provider's
worker is a CLI one.

The boundary: it reads the shipped file beside the templates and nothing else (no wave directory,
board, lease or halt), and writes nothing. It does not know whether ``<core>`` is a project the
site has: an unknown name is a project with no override. The user's own choices for a wave are not
in this file; they replace what it prints (issue-wave SKILL.md, *Launch*).
"""

import json
import os
from typing import Any, cast

from ludics import cli
from ludics.fleetworker.config import Config
from ludics.fleetworker.identity import die
from ludics.fleetworker.wave import KINDS, PROFILE_TRANSPORTS, USAGE, WORD, parse_wave
from ludics.fleetworker.waveprep import TEMPLATES

DEFAULTS = os.path.join(os.path.dirname(TEMPLATES), "worker-defaults.json")
FRAGMENT_KEYS = ("transport", "kind", "profiles", "split", "review", "planning")
FRAGMENT_REQUIRED = ("transport", "kind")
PROJECTS = "projects"
# The wave's own required keys, as placeholders: what a fragment is read beside (WHAT IT CHECKS).
OWN_KEYS: dict[str, Any] = {"wave": "w", "repository": "o/r", "checkout": "/c", "worker_prefix": "w",
                            "agent_host": "h", "standing_purpose": "p"}


def an_object(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    return cast(dict[str, Any], value)


def keys_of(entry: dict[str, Any], what: str, required: tuple[str, ...] = ()) -> None:
    unknown = sorted(set(entry) - set(FRAGMENT_KEYS))
    if unknown:
        raise ValueError(f"{what} has unknown key(s) {', '.join(unknown)} (it takes {', '.join(FRAGMENT_KEYS)})")
    missing = [key for key in required if key not in entry]
    if missing:
        raise ValueError(f"{what} lacks {', '.join(missing)}")


def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """``json.load``'s object hook: an object as a dict, or ValueError on a key given twice (THE FILE)."""
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"the key {json.dumps(key)} is given twice in one object")
        out[key] = value
    return out


def workers_problem(fragment: dict[str, Any], kind: str) -> str | None:
    """What a default may not say of its workers though a wave file may (WHAT IT CHECKS), or None."""
    workers = [("its own worker", fragment), *((f"profiles.{name}", entry) for name, entry in fragment.get("profiles", {}).items())]
    for what, worker in workers:
        if worker["transport"] not in PROFILE_TRANSPORTS:
            return f"{what} has transport {json.dumps(worker['transport'])}, none of {', '.join(PROFILE_TRANSPORTS)}"
        if worker["transport"] == "subagent" and worker["kind"] != kind:
            return f"{what} is a native {worker['kind']} worker, which a {kind} coordinator cannot spawn (another provider's worker is a cli one)"
    return None


def resolve(data: dict[str, Any], kind: str, project: str = "") -> tuple[dict[str, Any], list[str]]:
    """The kind's fragment with the project's override applied (THE OVERRIDE), and the keys it overrode."""
    fragment = dict(cast(dict[str, Any], data[kind]))
    override = cast(dict[str, Any], data.get(PROJECTS, {}).get(project, {}).get(kind, {}))
    for key, value in override.items():
        fragment.pop(key, None)
        if value is not None:
            fragment[key] = value
    return ({key: fragment[key] for key in FRAGMENT_KEYS if key in fragment},
            [key for key in FRAGMENT_KEYS if key in override])


def parse_defaults(value: Any) -> dict[str, Any]:
    """The file's content (THE FILE), or ValueError naming the first thing wrong with it."""
    data = an_object(value, "the defaults file")
    unknown = sorted(set(data) - set(KINDS) - {PROJECTS})
    if unknown:
        raise ValueError(f"the defaults file has unknown key(s) {', '.join(unknown)} (it takes {', '.join(KINDS)}, {PROJECTS})")
    for kind in KINDS:
        if kind not in data:
            raise ValueError(f"the defaults file lacks {kind}")
        fragment = an_object(data[kind], kind)
        keys_of(fragment, kind, FRAGMENT_REQUIRED)
        if any(given is None for given in fragment.values()):
            raise ValueError(f"{kind} has a null value: only a project's override removes a key")
    pairs: list[tuple[str, str]] = [(kind, "") for kind in KINDS]
    for project, kinds in an_object(data.get(PROJECTS, {}), PROJECTS).items():
        what = f"{PROJECTS}.{project}"
        if not WORD.fullmatch(project):
            raise ValueError(f"{PROJECTS} names {json.dumps(project)}, which does not match {WORD.pattern}")
        for kind, override in an_object(kinds, what).items():
            if kind not in KINDS:
                raise ValueError(f"{what} names {json.dumps(kind)}, which is none of {', '.join(KINDS)}")
            keys_of(an_object(override, f"{what}.{kind}"), f"{what}.{kind}")
            if not override:
                raise ValueError(f"{what}.{kind} overrides nothing")
            pairs.append((kind, project))
    for kind, project in pairs:
        where = f"{kind} under {PROJECTS}.{project}" if project else kind
        fragment = resolve(data, kind, project)[0]
        try:
            parse_wave("/wave.json", {**OWN_KEYS, **fragment})
        except ValueError as exc:
            raise ValueError(f"{where} is no part of a wave file: {exc}") from exc
        problem = workers_problem(fragment, kind)
        if problem:
            raise ValueError(f"{where}: {problem}")
    return data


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
        case [kind]:
            project = ""
        case [kind, "--project", project] | ["--project", project, kind]:
            if not WORD.fullmatch(project):
                die(f"wave defaults: --project {json.dumps(project)} does not match {WORD.pattern}")
        case _:
            die(f"wave defaults: name the coordinator's kind, and at most one --project; usage: {USAGE}")
    if kind not in KINDS:
        die(f"wave defaults: the coordinator's kind is one of {', '.join(KINDS)}, not {json.dumps(kind)}")
    fragment, overridden = resolve(load_defaults(path), kind, project)
    cli.say(json.dumps(fragment, indent=2))
    cli.note(f"WAVE DEFAULTS {kind}", f"project {project} overrides {', '.join(overridden)}" if overridden
             else f"no override for project {project}" if project else "the site's fragment")
    return 0

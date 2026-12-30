"""THE PLACEMENT's facts (ludics#1694): which boxes may run an owed correctness run, in what order, and
where its far-side worktree goes there. ``execution assign --wave`` (assign.py, THE PLACEMENT) reads
them; this module decides no assignment and asks no registry.

ELIGIBILITY is the wave file's (``places``, wave.py): a box runs a need only where the wave says so,
and its clone is the one the wave already names for it. ORDER is the project's:
``.github/fleet-placement``, read from the wave's checkout at ``refs/remotes/origin/<vars.MAIN>``
(the local remote-tracking tip, as wave prep reads its project part: nothing is fetched, the working
tree, the index, ``HEAD`` and every worker branch are never read), a regular blob (git mode 100644
or 100755) read with ``GIT_NO_REPLACE_OBJECTS=1``. Its grammar, a fail-closed allowlist: after
stripping blanks and tabs, each line is blank, starts with ``#``, or is ``need <name> <box>...``
(plain words, ``NEED``; a box at most once on a line; at most one line per need). A NUL or CR byte,
any other line, or a file that cannot be read is a problem said whole (``Order.problem``), never
taken for an absent file. An absent file, or one that names no line for a need, orders that need's
boxes by the roster (FLEET_BOXES, as written). A project file ranks eligible boxes; it authorizes
none: a box it names that the wave does not place for the need, or that is off the roster, is no
candidate. The order is where assign starts: recorded run times rearrange it (assign.py, THE RANKING).

The same regular-blob rules at the same commit apply to ``.github/fleet-leg`` (ludics#1856).
Its disk settings and its merge-checks (mergecheck.py) are used, read with leg.PIN's grammar. Absence means no placement
disk check. The grammar is checked even when no order file exists.

THE BOX RULES (ludics#2377) are the coordinator's, in ``box-rules.json`` beside the wave file: how many runs of
a need a box takes at once, and which boxes are closed, for a need or altogether. They are no keys of the wave
file, whose reader refuses a key it does not know: a driver started before such a key would prepare no queued
task until it was restarted. ``read_rules`` reads the file afresh for each call. Its grammar, a closed list:

  {"limits": {"<box>": {"<need>": <n>}},      n, a whole number >= 1: the unconcluded runs of the need
                                              that the box takes at once (registry.py, THE NEED)
   "closed": {"<box>": {"<need>": "<why>"}}}  why, a nonempty printable line: the box takes no run of it;
                                              the need ``*``: no request that names the box

Both keys may be left out. A box is on the roster, a need is a plain word (``NEED``), and no object gives a key
twice. Anything else is a problem that names the key (``Rules.problem``), never a rule passed over. The file
kinds: an absent path is no rules; a regular file, or a link to one, is read; a dangling link, a directory, a
FIFO, a device and a file that cannot be read are problems. A box the wave does not place, or a need it places
nowhere, is no problem, since a request can name both.
"""

import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

from ludics import fs, proc
from ludics.fleetworker import leg
from ludics.fleetworker.registry import checkout_key
from ludics.fleetworker.wavedefaults import unique_keys

PLACEMENT_FILE = ".github/fleet-placement"
RULES_FILE = "box-rules.json"
EVERY_REQUEST = "*"  # THE BOX RULES: under ``closed`` alone
NEED = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SHA40 = re.compile(r"[0-9a-f]{40}")
BLOB_MODES = ("100644", "100755")
PLACED_MARK = ".on-"  # a placed run's id: <original id>.on-<box> (registry.py, THE PLACED REQUEST)


@dataclass(frozen=True)
class Order:
    """The project's order: ``needs`` maps a need to its boxes in order; ``problem`` is why the file
    could not be read (then ``needs`` is empty); ``source`` names what was read."""
    needs: dict[str, list[str]] = field(default_factory=lambda: {})
    problem: str = ""
    source: str = ""
    disk: leg.DiskPolicy = leg.DiskPolicy()
    checks: dict[str, str] = field(default_factory=lambda: {})  # need -> its merge-check command


@dataclass(frozen=True)
class Rules:
    """THE BOX RULES as read; ``problem`` is why the file could not be (then it holds no rule)."""
    limits: dict[str, dict[str, int]] = field(default_factory=lambda: {})
    closed: dict[str, dict[str, str]] = field(default_factory=lambda: {})
    problem: str = ""

    def limit(self, box: str, need: str) -> int | None:
        return self.limits.get(box, {}).get(need)

    def shut(self, box: str, need: str = "") -> str:
        """Why ``box`` is closed to a request of ``need`` ('' for one that names none), or ''."""
        reasons = self.closed.get(box, {})
        return reasons.get(need) or reasons.get(EVERY_REQUEST, "")


def rules_path(directory: str) -> str:
    return os.path.join(directory, RULES_FILE)


def read_rules(directory: str, roster: Sequence[str]) -> Rules:
    """``box-rules.json`` of the wave ``directory`` (THE BOX RULES)."""
    path = rules_path(directory)
    try:
        if fs.absent(path):
            return Rules()
        fs.require_regular(path)
        with open(path, encoding="utf-8") as f:
            return parse_rules(json.load(f, object_pairs_hook=unique_keys), roster)
    except OSError as exc:
        return Rules(problem=f"{RULES_FILE} cannot be read as a regular file ({exc.strerror})")
    except (ValueError, RecursionError) as exc:  # malformed JSON, bytes that are no UTF-8, a repeated key
        return Rules(problem=f"{RULES_FILE}: {exc}")


def parse_rules(data: Any, roster: Sequence[str]) -> Rules:
    """The grammar of THE BOX RULES over the file's JSON; a ValueError names the key outside it."""
    top = rule_keys(data, "its top level")
    if unknown := sorted(top.keys() - {"limits", "closed"}):
        raise ValueError(f"unknown key {json.dumps(unknown[0])}: its keys are limits and closed")
    limits: dict[str, dict[str, int]] = {}
    closed: dict[str, dict[str, str]] = {}
    for part, boxes in top.items():
        for box, needs in rule_keys(boxes, part).items():
            if box not in roster:
                raise ValueError(f"{part}.{json.dumps(box)} is no box of the roster (FLEET_BOXES)")
            for need, value in rule_keys(needs, f"{part}.{box}").items():
                what = f"{part}.{box}.{json.dumps(need)}"
                if not NEED.fullmatch(need) and (part, need) != ("closed", EVERY_REQUEST):
                    raise ValueError(f"{what} is no need: a plain word" + (f", or {EVERY_REQUEST}" if part == "closed" else ""))
                if part == "limits":
                    if type(value) is not int or value < 1:
                        raise ValueError(f"{what} must be a whole number >= 1 (close the box under closed)")
                    limits.setdefault(box, {})[need] = value
                else:
                    if not (isinstance(value, str) and value.strip() and value.isprintable()):
                        raise ValueError(f"{what} must be the reason, a nonempty printable line")
                    closed.setdefault(box, {})[need] = value
    return Rules(limits, closed)


def rule_keys(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    return cast(dict[str, Any], value)


def parse_order(text: str, source: str) -> Order:
    """The grammar of the header, over the file's text."""
    if "\0" in text or "\r" in text:
        return Order(problem=f"{source} holds a NUL or CR byte", source=source)
    needs: dict[str, list[str]] = {}
    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.strip(" \t")
        if not line or line.startswith("#"):
            continue
        words = [word for word in re.split(r"[ \t]+", line) if word]  # the separators the header names, no other
        if words[0] != "need" or len(words) < 3 or not all(NEED.fullmatch(word) for word in words[1:]):
            return Order(problem=f"{source} line {n} is not `need <name> <box>...` of plain words", source=source)
        if words[1] in needs:
            return Order(problem=f"{source} line {n} names need {words[1]} a second time", source=source)
        boxes = words[2:]
        if len(set(boxes)) != len(boxes):
            return Order(problem=f"{source} line {n} names a box twice", source=source)
        needs[words[1]] = boxes
    return Order(needs, source=source)


def git(checkout: str, *args: str) -> proc.Completed:
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"}
    return proc.run_tool("git", ["-C", checkout, *args], env=env, timeout=30)


def project_order(checkout: str, main: str) -> Order:
    """``.github/fleet-placement`` at ``refs/remotes/origin/<main>`` of ``checkout`` (the header)."""
    if not main:
        return Order(problem="the wave file's vars name no MAIN, so origin/<MAIN> cannot be read for "
                             f"{PLACEMENT_FILE}")
    tip = git(checkout, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{main}^{{commit}}")
    sha = tip.stdout.strip()
    if tip.rc != 0 or not SHA40.fullmatch(sha):
        return Order(problem=f"refs/remotes/origin/{main} names no commit in {checkout}")
    text, source, problem = project_file(checkout, main, sha, PLACEMENT_FILE)
    order = Order(problem=problem, source=source) if problem else parse_order(text, source)
    config, _, problem = project_file(checkout, main, sha, ".github/fleet-leg")
    return replace(order, disk=leg.DiskPolicy(problem=problem) if problem else leg.disk_policy(config) if config else leg.DiskPolicy(),
                   checks={} if problem else leg.merge_checks(config))


def project_file(checkout: str, main: str, sha: str, name: str) -> tuple[str, str, str]:
    """Text, source and problem. Both files must describe one snapshot even during a fetch."""
    source = f"{name} at origin/{main} {sha[:12]}"
    listed = git(checkout, "ls-tree", "-z", sha, "--", name)
    if listed.rc != 0:
        return "", source, f"{source} cannot be listed ({listed.stderr.strip()[-200:]})"
    entry = listed.stdout.rstrip("\0")
    if not entry:
        return "", f"no {source}", ""
    meta, _, path = entry.partition("\t")
    mode, kind, obj = (meta.split() + ["", "", ""])[:3]
    if path != name or kind != "blob" or mode not in BLOB_MODES or not SHA40.fullmatch(obj):
        return "", source, f"{source} is no regular file (mode {mode or '?'}, {kind or '?'})"
    shown = git(checkout, "cat-file", "blob", obj)
    if shown.rc != 0:
        return "", source, f"{source} cannot be read ({shown.stderr.strip()[-200:]})"
    return shown.stdout, source, ""


def candidates(need: str, places: Mapping[str, Sequence[str]], order: Order, roster: Sequence[str],
               skip: Iterable[str] = (), within: Sequence[str] | None = None) -> list[str]:
    """The boxes a need may be placed on, in order: those of ``places`` (box -> its needs) that declare
    the need and are on the roster (and in ``within``, a triage's boxes, when given), ranked first as
    the project's order lists them, then in roster order; ``skip`` (the box already tried) left out."""
    left = set(skip)
    eligible = [box for box in dict.fromkeys(roster) if need in places.get(box, ()) and box not in left
                and (within is None or box in within)]
    ranked = [box for box in order.needs.get(need, []) if box in eligible]
    return ranked + [box for box in eligible if box not in ranked]


def placed_id(original: str, box: str) -> str:
    return f"{original}{PLACED_MARK}{box}"


def worker_word(worker: str) -> str:
    """The worker's name as one path component: a native worker's ``/root/issue123`` is ``root-issue123``
    (every character outside ``[A-Za-z0-9._-]`` a ``-``, leading ones and dots dropped). Two workers whose
    words meet share the index sequence, and the registry refuses a worktree an outstanding record holds."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", worker).lstrip("-.") or "worker"


def placed_worktree(clone: str, worker: str, index: int) -> str:
    """A placed run's far-side worktree: beside the clone's ``-worktrees`` directory, never in it, so it is
    no worktree wave prep makes (a worker's, a leg's, a staged worker's)."""
    return f"{clone.rstrip('/')}-placed/{worker_word(worker)}-{index}"


def worktree_clone(path: str) -> str:
    """THE SHARED CLONE (assign.py): the ``checkout_key`` of the clone a worktree at ``path`` is beside, '' for any other path."""
    parent = os.path.dirname(checkout_key(path))
    return next((parent.removesuffix(mark) for mark in ("-worktrees", "-placed") if parent.endswith(mark)), "")


def worktree_index(records: Iterable[Mapping[str, Any]], box: str, clone: str, worker: str, taken: Iterable[str]) -> int:
    """The lowest index whose worktree on ``box`` no unconcluded record and no other placement of this
    call (``taken``) holds: a concluded run's worktree is reused, two live ones never share one.
    One a run left dirty is handed out again too: the leg sets it aside there (leg.py, THE DIRTY WORKTREE)."""
    busy = {checkout_key(path) for path in taken}
    for record in records:
        request: Any = record.get("request")
        host: Any = cast(dict[str, Any], request).get("execution_host") if isinstance(request, dict) else None
        if record.get("state") != "concluded" and host == box and isinstance(record.get("checkout"), str):
            busy.add(checkout_key(record["checkout"]))
    index = 1
    while checkout_key(placed_worktree(clone, worker, index)) in busy:
        index += 1
    return index

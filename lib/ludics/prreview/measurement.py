"""Merge's MEASUREMENT INPUTS gate (ludics#1695): a PR is not merged while it changes the declared
inputs of a measurement whose record is not concluded.

An exclusive measurement window protects its box, not what it measures: a PR merged mid-measurement
that changes the measured code leaves the measurement describing a tree that is no longer the base
(the InvarGenT wave re-measured for 3 1/2 hours). A measuring request declares its ``inputs``,
path patterns kept on its execution-registry record (registry.py's THE MEASUREMENT'S INPUTS), and
``merge`` reads them before every attempt and every resend (merge.py's ``measurement_gate``).

WHAT IS READ -- the boundary, a fail-closed allowlist:
  - the anchor's registry, by its lease-free ``list`` action (active records, compact), shipped
    from this checkout's ``registry.py`` as TEXT -- never imported, its ``fcntl`` would end a merge
    on Git Bash before this gate could fail open. Only when the caller is a fleet box (its
    FLEET_LOCAL_BOX, or the hostname map's box, is in FLEET_BOXES) or names FLEET_ANCHOR itself:
    any other caller reads nothing, and merges as before (the default anchor would send every
    merge on every machine to ssh). Bounded by ``TIMEOUT`` seconds, read afresh on every call.
  - of its records, the CANDIDATES: ``request.kind`` ``measurement``, ``state`` not ``concluded``
    (a window or not, reserved, running, uncertain, suspended: only a conclusion, of any verdict,
    releases the inputs; a deadline past is said, and releases nothing), a nonempty top-level
    ``inputs`` list, and ``request.repository`` equal to the PR's repository, letter case aside.
    Nothing else is a candidate: no pending-window mark, no correctness record, no other repository.
  - with a candidate only: the PR (``pulls/<n>``) before and after its files
    (``pulls/<n>/files``, every page). The head SHA, which must be the gated head, the base ref,
    SHA and repository must be the same in both reads, and the files' row count must be the PR's
    ``changed_files`` (counted before a rename's old name is added), which must be under GitHub's
    3000-file listing cap. A PR's OWN candidate is dropped: its ``owner_branch`` (the branch the
    measuring task's PR ships, the coordinator's word, from ``wave prep``'s assign base) is the PR's
    head ref, and the PR's head and base repositories are the request's. No other identity counts:
    not a commit the PR contains (a PR stacked on the measuring branch contains it), not an issue.
  - a path matches a pattern when ``fnmatch.fnmatchcase`` matches the WHOLE repository-relative
    path (``*`` crossing ``/``, mergebuild.py's BUILD INPUTS grammar), a pattern ending in ``/``
    being that directory's every path (``bench/`` is ``bench/*``, never ``benchmark/x``). Every row
    counts, a deletion and both names of a rename included, and every name the merge's base-drift
    read says a rename on either side gave it (drift.py's ``renamed``: the base renaming a file
    the PR edits carries the edit to the new name). That read is empty where drift.py could not
    pair the renames (its overlap UNKNOWN): there a base-side rename is not seen.

THE OUTCOMES. ``NotRead``: no fleet here (silent), or the registry could not be read -- a config
refusal, a pin refusal, a nonzero exit (ssh's 255, the bound's 124), an answer that is not a JSON
array of objects; the merge goes on, saying so (FAIL OPEN: this protects a measurement, not the
default branch). ``Clear``: no candidate, or none this PR touches. ``Held``: a candidate whose
inputs the PR changes; merge refuses (exit 1) unless ``--over-measurement``. ``Unknown``: a
candidate stands and the PR's files could not be established (unread, unparsed, cut, moved during
the read); merge refuses with exit 3 -- unknown is never disjoint (FAIL CLOSED).

NOT COVERED: web merges and direct pushes; a window opening between the last read and GitHub's
write; a PR merged after the record concludes but before the measuring PR merges; a record with no
``owner_branch`` (a coordinator's hand payload), whose own PR goes over it with ``--over-measurement``.
"""

import fnmatch
import json
import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from ludics import cli, proc
from ludics.fleetworker.config import Config, in_roster, load_config, pin_refusal
from ludics.fleetworker.transport import PAYLOAD_ON_FD, REGISTRY_PY, far_argv, prelude, registry_command
from ludics.prreview.core import GhFailed, GhOk, GhSession, GhUnanswered, ListOk, ListUnparsed, api_list
from ludics.prreview.mergebuild import fleet_worker_path

TIMEOUT = 20
FILES_CAP = 3000  # GitHub lists at most this many of a PR's files
_SHOWN = 5


@dataclass(frozen=True)
class NotRead:
    """No registry was read: ``why`` is empty when this caller is no fleet box (nothing to say)."""

    why: str


@dataclass(frozen=True)
class Clear:
    """No candidate stands against the PR; ``owned`` the request ids it was let through as its own."""

    owned: tuple[str, ...] = ()


@dataclass(frozen=True)
class Hold:
    """One candidate the PR changes: its record, and the PR's paths each with the pattern it matched."""

    record: dict[str, Any]
    hits: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Held:
    holds: tuple[Hold, ...]


@dataclass(frozen=True)
class Unknown:
    why: str


type Outcome = NotRead | Clear | Held | Unknown


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def fleet_config(env: Mapping[str, str]) -> Config | NotRead:
    """The fleet configuration when this caller is to read the registry (WHAT IS READ), else why not."""
    try:
        cfg = load_config(str(fleet_worker_path()), env)
    except cli.Exit as exc:
        if not env.get("FLEET_ANCHOR"):
            return NotRead("")
        return NotRead(f"the fleet configuration was refused ({exc.message})")
    if not env.get("FLEET_ANCHOR") and not (cfg.local_box and in_roster(cfg, cfg.local_box)):
        return NotRead("")
    if why := pin_refusal(cfg):
        return NotRead(why)
    return cfg


def read_records(env: Mapping[str, str]) -> list[dict[str, Any]] | NotRead:
    """The anchor's active records (compact), or why they were not read."""
    cfg = fleet_config(env)
    if isinstance(cfg, NotRead):
        return cfg
    anchor = shlex.quote(cfg.anchor)
    try:
        with open(REGISTRY_PY, encoding="utf-8") as f:
            source = f.read()
    except OSError as exc:
        return NotRead(f"this checkout's registry program could not be read ({exc.strerror})")
    payload = json.dumps({"active": True, "compact": True}, separators=(",", ":"))
    try:
        script = prelude(cfg, cfg.anchor) + "shift 3\n" + registry_command(source, payload)
        argv = far_argv(cfg, cfg.anchor, ["EXECUTION", "x", "x", "list", "x", "x", PAYLOAD_ON_FD, cfg.boxes, cfg.slots])
    except cli.Exit as exc:  # the transport's BoxRefused: an anchor word it will not hand ssh
        return NotRead(f"the anchor {anchor} was refused by the transport ({exc.message})")
    try:
        done = proc.run_tool(argv[0], argv[1:], stdin=script.encode("utf-8", "surrogateescape"), timeout=TIMEOUT)
    except OSError as exc:
        return NotRead(f"the registry on {anchor} could not be asked ({exc.strerror})")
    if done.rc != 0:
        last = next((line for line in reversed(done.stderr.splitlines()) if line.strip()), "")
        how = (f"did not answer in {TIMEOUT}s" if done.rc == 124 else
               "was not reached (ssh exit 255)" if done.rc == 255 else f"answered exit {done.rc}")
        return NotRead(f"the registry on {anchor} {how}{f': {last.strip()}' if last else ''}")
    try:
        decoded: Any = json.loads(done.stdout)
    except ValueError:
        decoded = None
    if not isinstance(decoded, list) or not all(isinstance(r, dict) for r in cast(list[Any], decoded)):
        return NotRead(f"the registry on {anchor} answered something that is not a JSON array of records")
    return cast(list[dict[str, Any]], decoded)


def candidates(records: list[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """The records whose inputs a PR to ``repo`` must not change (WHAT IS READ)."""
    out: list[dict[str, Any]] = []
    for record in records:
        request = record.get("request")
        if not isinstance(request, dict):
            continue
        fields = cast(dict[str, Any], request)
        inputs = record.get("inputs")
        if (fields.get("kind") == "measurement" and record.get("state") != "concluded"
                and isinstance(inputs, list) and inputs
                and isinstance(fields.get("repository"), str) and fields["repository"].lower() == repo.lower()):
            out.append(record)
    return out


def matches(name: str, pattern: str) -> bool:
    """One path against one declared pattern (WHAT IS READ: the whole path, a trailing ``/`` a directory)."""
    return fnmatch.fnmatchcase(name, pattern + "*" if pattern.endswith("/") else pattern)


def hits(rows: list[tuple[str, ...]], inputs: list[Any]) -> tuple[tuple[str, str], ...]:
    """Each PR file (by any of its names) with the first declared pattern it matches."""
    found: list[tuple[str, str]] = []
    patterns = [p for p in inputs if isinstance(p, str) and p]
    for names in rows:
        pattern = next((p for p in patterns for n in names if matches(n, p)), None)
        if pattern is not None:
            found.append((names[0], pattern))
    return tuple(found)


def owns(record: dict[str, Any], pr: dict[str, Any]) -> bool:
    """Is the PR the measuring task's own (WHAT IS READ): its head ref the record's ``owner_branch``,
    its head and base repositories the request's."""
    branch = record.get("owner_branch")
    request = cast(dict[str, Any], record.get("request") or {})
    repo = request.get("repository")
    if not (isinstance(branch, str) and branch and isinstance(repo, str)):
        return False
    head = cast(dict[str, Any], pr.get("head") or {})
    base = cast(dict[str, Any], pr.get("base") or {})
    head_repo = cast(dict[str, Any], head.get("repo") or {}).get("full_name")
    base_repo = cast(dict[str, Any], base.get("repo") or {}).get("full_name")
    return (head.get("ref") == branch and isinstance(head_repo, str) and head_repo.lower() == repo.lower()
            and isinstance(base_repo, str) and base_repo.lower() == repo.lower())


def _identity(pr: dict[str, Any]) -> tuple[Any, ...]:
    head = cast(dict[str, Any], pr.get("head") or {})
    base = cast(dict[str, Any], pr.get("base") or {})
    return (head.get("sha"), base.get("ref"), base.get("sha"), cast(dict[str, Any], base.get("repo") or {}).get("full_name"),
            pr.get("changed_files"))


def _read_pr(session: GhSession, repo: str, num: str) -> dict[str, Any] | str:
    result = session.retry("read", ["api", f"repos/{repo}/pulls/{num}"])
    match result:
        case GhOk(stdout=out):
            try:
                decoded: Any = json.loads(out)
            except ValueError:
                return "the PR's read did not parse"
            return cast(dict[str, Any], decoded) if isinstance(decoded, dict) else "the PR's read is not an object"
        case GhUnanswered() | GhFailed():
            return f"the PR could not be read ({session.err_line() or 'no answer'})"
        case _:
            return "the PR could not be read"


def _read_rows(session: GhSession, repo: str, num: str) -> list[tuple[str, ...]] | str:
    result = api_list(session, f"pulls/{num}/files?per_page=100", repo)
    match result:
        case ListOk(items=items):
            rows: list[tuple[str, ...]] = []
            for item in items:
                name = item.get("filename") if isinstance(item, dict) else None
                if not isinstance(name, str) or not name:
                    return "a row of the PR's files names no file"
                previous = cast(dict[str, Any], item).get("previous_filename")
                rows.append((name, previous) if isinstance(previous, str) and previous else (name,))
            return rows
        case ListUnparsed():
            return "the PR's files did not parse"
        case GhUnanswered() | GhFailed():
            return f"the PR's files could not be read ({session.err_line() or 'no answer'})"


def gate(session: GhSession, repo: str, num: str, head: str, env: Mapping[str, str] | None = None,
         renamed: Mapping[str, list[str]] | None = None) -> Outcome:
    """THE OUTCOMES (see the module docstring) for ``repo#num`` at the gated ``head``. ``renamed``
    is the base drift's rename map (drift.py's ``Drift.renamed``): a PR path a base-side rename
    moved counts by its new name too, since the merge carries the PR's edit there."""
    records = read_records(os.environ if env is None else env)
    if isinstance(records, NotRead):
        return records
    standing = candidates(records, repo)
    if not standing:
        return Clear()
    before = _read_pr(session, repo, num)
    if isinstance(before, str):
        return Unknown(before)
    owned = tuple(_text(r.get("request_id")) for r in standing if owns(r, before))
    standing = [r for r in standing if not owns(r, before)]
    if not standing:
        return Clear(owned)
    pr_head = cast(dict[str, Any], before.get("head") or {}).get("sha")
    if pr_head != head:
        return Unknown(f"the PR's head is {_text(pr_head)}, not the gated {head}")
    count = before.get("changed_files")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        return Unknown("the PR's read gives no changed_files count")
    if count >= FILES_CAP:
        return Unknown(f"the PR changes {count} files, and GitHub lists at most {FILES_CAP}")
    rows = _read_rows(session, repo, num)
    if isinstance(rows, str):
        return Unknown(rows)
    after = _read_pr(session, repo, num)
    if isinstance(after, str):
        return Unknown(after)
    if _identity(after) != _identity(before):
        return Unknown("the PR's head, base or file count moved while its files were read")
    if len(rows) != count:
        return Unknown(f"GitHub listed {len(rows)} of the PR's {count} changed files")
    moved = renamed or {}
    rows = [(*names, *(other for n in names for other in moved.get(n, []) if other not in names)) for names in rows]
    held = tuple(Hold(r, found) for r in standing if (found := hits(rows, cast(list[Any], r["inputs"]))))
    return Held(held) if held else Clear(owned)


def describe(record: dict[str, Any]) -> str:
    """One record as a refusal names it: what, whose, where, and when it is due."""
    request = cast(dict[str, Any], record.get("request") or {})
    what = "measurement window" if record.get("window") is True else "measurement"
    for_what = _text(request.get("issue") or request.get("purpose") or "?")
    due = record.get("deadline_at")
    left = record.get("deadline_left")
    end = ("no deadline recorded" if not isinstance(due, str) else
           f"due to conclude by {due}" + (" (overdue)" if isinstance(left, (int, float)) and not isinstance(left, bool) and left <= 0 else ""))
    return (f"{what} {_text(record.get('request_id'))} (wave {_text(request.get('wave'))}, worker"
            f" {_text(request.get('worker'))} for {for_what}; on {_text(request.get('execution_host'))};"
            f" {_text(record.get('state'))}; {end})")


def said(hold: Hold) -> str:
    """A hold as one clause: the record, then the PR's paths and the patterns they matched."""
    shown = ", ".join(f"{shlex.quote(path)} ({shlex.quote(pattern)})" for path, pattern in hold.hits[:_SHOWN])
    more = f" and {len(hold.hits) - _SHOWN} more" if len(hold.hits) > _SHOWN else ""
    return f"{describe(hold.record)} declares inputs this PR changes: {shown}{more}"


def describe_id(record: dict[str, Any]) -> str:
    return _text(record.get("request_id"))

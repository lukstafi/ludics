"""``wave deliver``: driver-owned deferred delivery for parked CLI workers (ludics#1410).

In ``wave-20261127-ocannl``, an ad-hoc coordinator helper (``deliver-when.sh``) resumed a worker
past an unseen ``EXECUTION_REBIND`` the driver had recorded, causing a leg to run on a stale
revision. Because ``wave drive`` owns CLI worker resumes and sees every turn and ledger record,
deferred delivery belongs in the driver:

    wave deliver <wave.json> <task> --turn <n> [--session <sid>] --message <file>
        (--after-execution <id> | --after-task <task> | --when-no-measurement <box> | --when-ready)...
        [--for-request <id>[=<sha>]]...
    wave deliver <wave.json> --list [--task <task>] [--all]
    wave deliver <wave.json> --ready <id>
    wave deliver <wave.json> --cancel <id>

SUPPORTED DEFERRAL CONDITIONS (closed allowlist; at least one required, repeatable, logical AND):
  --after-execution <id>      every named request exists in the execution registry at queue time
                              and holds ``state == "concluded"`` at delivery time
  --after-task <task>         every named task matches ``TASK``, differs from ``<task>``, exists on
                              the wave board or in ``queue.json`` (and is not ``closed``/``dropped``)
                              at queue time, and reaches ``LANDED`` (``merged`` or ``done``) at
                              delivery time
  --when-no-measurement <box> ``<box>`` is an exact box of ``FLEET_BOXES`` at queue time, and the
                              registry holds zero non-concluded ``kind == "measurement"`` records on
                              ``<box>`` at delivery time
  --when-ready                one-shot readiness signal file ``<wave dir>/deliveries/<id>.ready``
                              exists at delivery time (created via ``wave deliver --ready <id>`` or
                              by an observer touching the printed path; only the driver resumes)

STATE-CHANGE AND SUPERSESSION RULES (closed allowlist; fail closed):
  Enqueue requires the coordinator lease and:
  - ``<task>`` is a live CLI worker of this wave (``transport=cli``, ``kind`` in ``SERVED``, state
    past ``pending`` and not in ``DONE_STATES``);
  - live ``status`` shows the worker parked in a returned state (``EXITED(...)`` or Claude ``IDLE``,
    with ``turn=ended background_tasks=0 unread=0`` for stream Claude workers whether idle or
    exited), with non-empty ``session``, numeric ``resumes``, and ``turn == --turn``;
  - ``logs/drive.jsonl`` holds ``status == "attention"`` as the last entry for
    ``(task, worker, session, turn, count)``, no newer worker turn ``> --turn``, and no earlier
    open Claude review or peer plan relay (``wavedrive.OPEN_RUNS``); if multiple sessions of
    ``<task>`` appear at ``--turn`` in ``logs/drive.jsonl`` (e.g. a same-name replacement before
    enqueue), ``--session <sid>`` is required to disambiguate;
  - no other ``pending`` or ``delivering`` delivery exists for ``<task>``;
  - each ``--for-request <id>[=<sha>]`` exists in the registry, belongs to this ``wave`` and
    ``worker``, is not ``concluded``, binds a commit (``registry.bound_commit`` non-None, 40- or
    64-hex Git object ID matching ``<sha>`` when given), and is disjoint from ``--after-execution``.

  On every tick of ``wave drive`` / ``wave turn``, strictly AFTER ``Driver.tick(worker)`` has
  processed any newly returned turns (including ``EXECUTION_REBIND``), each ``pending`` delivery is
  re-checked and immediately transitioned to ``superseded`` with ``DRIVE ATTENTION`` (never calling
  ``unstick``) if ANY of the following holds:
  1. Board row is missing, done, or ``(worker, box, kind, count)`` changed.
  2. ``logs/drive.jsonl`` gained any entry for ``task`` (``turn != LAUNCH``) past
     ``basis.ledger_count``, or ``last(worker, basis.turn)`` is no longer ``"attention"``.
  3. Live ``status`` is ``RUNNING``, ``GONE`` (``ORPHANED``/``VANISHED``/``UNKNOWN``), moved to a
     different ``session``, ``turn`` or ``resumes``, or (stream Claude, idle or exited) no longer
     satisfies ``turn=ended background_tasks=0 unread=0``.
  4. Any ``--for-request`` record is missing from a readable registry, became ``concluded``, changed
     ownership, changed ``bound_commit`` (e.g. ``execution rebind``), or recorded an
     ``observed_sha`` absent at queue time.
  5. Any ``--after-task`` reached ``DONE_STATES - LANDED`` (``closed``/``dropped``), or any
     ``--after-execution`` disappeared from a readable registry.
  6. Far-side ``unstick --expect-session ... --expect-resumes ... [--expect-results ...]`` refuses
     inside its per-worker lock before message placement because worker state moved between the
     driver's status read and the resume.

  Transient errors (unreachable anchor or worker box exit 4, unparseable ``status``, unreadable
  registry) neither deliver nor supersede; they are retried on the next tick.

RECOVERY BOUNDARY:
  - Records live in ``<wave dir>/deliveries/<id>.json`` (schema ``version=1``, closed key allowlist: a
    key a newer ``wave deliver`` added may be a condition, so a driver that does not know it refuses the
    delivery and names it, ludics#2114) alongside an immutable atomic copy ``<wave dir>/deliveries/<id>.message.md`` pinned by SHA-256.
    Missing or tampered snapshots fail closed (``failed`` + ``DRIVE ATTENTION``).
  - ``<wave dir>/logs/deliver.lock`` serializes local metadata reads and atomic writes across
    ``wave deliver`` (enqueue / ``--ready`` / ``--cancel``) and ``wave drive``; it is NEVER held
    across SSH, GitHub, ``unstick`` or ``sleep``. ``wave drive`` stays the sole writer of
    ``logs/drive.jsonl`` and ``logs/attention.jsonl``.
  - At-most-once delivery: right before claiming ``delivering``, the driver refreshes the wave
    board (re-checking the target row and ``--after-task`` deps), invalidates any cached registry
    read across sends, re-verifies the snapshot SHA-256 and stages those exact bytes into a private
    temporary file for ``unstick``, re-verifies ``pending`` under ``deliver.lock``, persists
    ``status="delivering"``, and appends a ``delivering`` record at ``turn=DELIVER`` (``-2``) in
    ``logs/drive.jsonl``. On ``unstick`` exit 0, ``answered`` is appended to ``logs/drive.jsonl``
    before flipping ``<id>.json`` to ``delivered``, so a crash between the two recovers cleanly to
    ``delivered`` on restart without re-sending or losing ``Driver.delivered_at()`` visibility. Any
    earlier crash or ``LeaseLost`` while ``delivering`` (with no terminal ledger entry) marks
    ``uncertain`` + ``DRIVE ATTENTION``. Any other non-zero ``unstick`` exit marks ``failed`` +
    ``DRIVE ATTENTION``. Delivery IDs are allocated case-insensitively across ``deliveries/``.
  - Corrupt or unreadable ``deliveries/*.json`` files never deliver and emit one ``DRIVE ATTENTION``
    per ``(path, mtime_ns, size, reason)`` signature.
  - Coordinator-initiated rebind sequence: cancel the pending delivery (``wave deliver --cancel``),
    run ``execution rebind``, then queue a fresh delivery with the updated message and revision.
    Even without prior cancellation, the driver's registry check catches any rebind completed before
    the tick's registry read; only a rebind racing an already-in-progress registry read is outside
    this boundary.

WHAT IT DELIBERATELY DOES NOT DO:
  It does not parse free-text message bodies to infer request IDs or SHAs (pass ``--for-request``),
  does not execute shell predicates, does not rewrite stale messages, does not serve native
  (``subagent``) workers, and does not queue against ``RUNNING`` or driver-owned unsettled turns.
"""

import contextlib
import fcntl
import glob
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Generator
from typing import Any, NoReturn, cast

from ludics import cli
from ludics.fleetworker import execution, registry, wavedrive
from ludics.fleetworker.config import Config
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import anchor_gate, lost_status
from ludics.fleetworker.takeover import DONE_STATES, state_word
from ludics.fleetworker.tally import said
from ludics.fleetworker.transport import substitution
from ludics.fleetworker.wave import USAGE, WORD, Wave, load_wave, read_jsonl, shim, unknown_keys, utc_now
from ludics.fleetworker.waveprep import TASK

VERSION = 1
DELIVERY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
DIGITS = re.compile(r"[0-9]+")
SHA64 = re.compile(r"[0-9a-f]{64}")
BASIS_REFUSED = "worker state moved past expected basis"

ACTIVE_STATUSES = ("pending", "delivering")
TERMINAL_STATUSES = ("delivered", "superseded", "failed", "uncertain")
ALL_STATUSES = ("pending", "delivering", "delivered", "superseded", "cancelled", "failed", "uncertain")
RECORD_REQUIRED = frozenset({"version", "id", "wave", "task", "status", "created_at", "message", "message_sha256", "basis", "conditions"})
RECORD_OPTIONAL = frozenset({"delivering_at", "delivered_at", "cancelled_at", "superseded_at", "failed_at", "uncertain_at", "reason"})
BASIS_KEYS = frozenset({"worker", "box", "kind", "count", "session", "turn", "resumes", "ledger_count", "requests"})
REQUEST_SNAP_KEYS = frozenset({"state", "bound_commit", "observed_sha"})
CONDITION_KEYS = frozenset({"after_execution", "after_task", "when_no_measurement", "when_ready"})


def deliveries_dir(wave: Wave) -> str:
    return os.path.join(wave.directory, "deliveries")


def delivery_path(wave: Wave, did: str) -> str:
    return os.path.join(deliveries_dir(wave), f"{did}.json")


def message_path(wave: Wave, did: str) -> str:
    return os.path.join(deliveries_dir(wave), f"{did}.message.md")


def ready_path(wave: Wave, did: str) -> str:
    return os.path.join(deliveries_dir(wave), f"{did}.ready")


def write_bytes_atomically(path: str, payload: bytes) -> None:
    """Replace ``path`` whole with ``payload``, fsynced before rename."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".deliver-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def write_json_atomically(path: str, record: dict[str, Any]) -> None:
    data = (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    write_bytes_atomically(path, data)


@contextlib.contextmanager
def deliver_lock(wave: Wave) -> Generator[None]:
    """Short-lived exclusive flock for local delivery metadata reads/writes only."""
    logs = os.path.join(wave.directory, "logs")
    os.makedirs(logs, exist_ok=True)
    lock_file = os.path.join(logs, "deliver.lock")
    with open(lock_file, "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _is_nonneg_int(val: Any) -> bool:
    return type(val) is int and val >= 0


def _is_str_list(val: Any) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) and x for x in cast(list[Any], val))


def validate_record(data: Any, expected_wave: str, expected_id: str) -> tuple[dict[str, Any] | None, str]:
    """Fail-closed v1 schema validation for ``deliveries/<id>.json``."""
    if not isinstance(data, dict):
        return None, "not a JSON object"
    rec = cast(dict[str, Any], data)
    keys = set(rec)
    if unknown := unknown_keys(keys, RECORD_REQUIRED | RECORD_OPTIONAL):
        return None, f"unknown key(s) {unknown}"
    if not RECORD_REQUIRED.issubset(keys):
        return None, "missing required keys"
    if rec["version"] != VERSION:
        return None, f"unsupported version {rec['version']!r}"
    if rec["id"] != expected_id or not isinstance(rec["id"], str) or not DELIVERY_ID.fullmatch(rec["id"]):
        return None, f"id {rec['id']!r} does not match filename {expected_id!r}"
    if rec["wave"] != expected_wave:
        return None, f"wave {rec['wave']!r} is not {expected_wave!r}"
    if not isinstance(rec["task"], str) or not TASK.fullmatch(rec["task"]):
        return None, f"invalid task {rec['task']!r}"
    if rec["status"] not in ALL_STATUSES:
        return None, f"unknown status {rec['status']!r}"
    if not isinstance(rec["created_at"], str) or not rec["created_at"]:
        return None, "missing created_at"
    if not isinstance(rec["message"], str) or not os.path.isabs(rec["message"]):
        return None, "message must be an absolute path"
    if not isinstance(rec["message_sha256"], str) or not SHA64.fullmatch(rec["message_sha256"]):
        return None, "message_sha256 must be a 64-hex SHA-256 digest"
    for opt in RECORD_OPTIONAL:
        if opt in rec and not isinstance(rec[opt], str):
            return None, f"{opt} must be a string"
    raw_basis: Any = rec["basis"]
    if isinstance(raw_basis, dict) and (unknown := unknown_keys(cast(dict[str, Any], raw_basis), BASIS_KEYS)):
        return None, f"basis has unknown key(s) {unknown}"
    if not isinstance(raw_basis, dict) or frozenset(cast(dict[str, Any], raw_basis)) != BASIS_KEYS:
        return None, "basis must be an object with exact schema keys"
    basis = cast(dict[str, Any], raw_basis)
    if (not isinstance(basis["worker"], str) or not basis["worker"]
            or not isinstance(basis["box"], str) or not basis["box"]
            or basis["kind"] not in wavedrive.SERVED
            or basis["count"] not in ("resumes", "results")
            or not isinstance(basis["session"], str) or not basis["session"]
            or not _is_nonneg_int(basis["turn"])
            or not _is_nonneg_int(basis["resumes"])
            or not _is_nonneg_int(basis["ledger_count"])):
        return None, "invalid basis fields"
    raw_reqs: Any = basis["requests"]
    if not isinstance(raw_reqs, dict):
        return None, "basis.requests must be an object"
    for req_id, snap in cast(dict[Any, Any], raw_reqs).items():
        if not isinstance(req_id, str) or not req_id or not isinstance(snap, dict):
            return None, "invalid basis.requests entry"
        sdict = cast(dict[str, Any], snap)
        if unknown := unknown_keys(sdict, REQUEST_SNAP_KEYS):
            return None, f"basis.requests snapshot for {req_id!r} has unknown key(s) {unknown}"
        if (frozenset(sdict) != REQUEST_SNAP_KEYS
                or not isinstance(sdict["state"], str) or not sdict["state"]
                or not isinstance(sdict["bound_commit"], str) or not registry.OBJECT_ID.fullmatch(sdict["bound_commit"])
                or not isinstance(sdict["observed_sha"], str)):
            return None, f"invalid basis.requests snapshot for {req_id!r}"
    raw_conds: Any = rec["conditions"]
    if isinstance(raw_conds, dict) and (unknown := unknown_keys(cast(dict[str, Any], raw_conds), CONDITION_KEYS)):
        return None, f"conditions has unknown key(s) {unknown}"
    if not isinstance(raw_conds, dict) or frozenset(cast(dict[str, Any], raw_conds)) != CONDITION_KEYS:
        return None, "conditions must be an object with exact schema keys"
    conds = cast(dict[str, Any], raw_conds)
    if (not _is_str_list(conds["after_execution"])
            or not _is_str_list(conds["after_task"])
            or not _is_str_list(conds["when_no_measurement"])
            or type(conds["when_ready"]) is not bool):
        return None, "invalid condition field types"
    if not (conds["after_execution"] or conds["after_task"] or conds["when_no_measurement"] or conds["when_ready"]):
        return None, "conditions cannot be empty"
    return rec, ""


def _read_ledger(wave: Wave) -> list[dict[str, Any]]:
    return read_jsonl(os.path.join(wave.directory, "logs", "drive.jsonl"))


def _read_attention(wave: Wave) -> list[dict[str, Any]]:
    return read_jsonl(os.path.join(wave.directory, "logs", "attention.jsonl"))


def _task_ledger(ledger: list[dict[str, Any]], task: str) -> list[dict[str, Any]]:
    return [e for e in ledger if e.get("task") == task and e.get("turn") != wavedrive.LAUNCH]


def _turn_last(ledger: list[dict[str, Any]], worker: wavedrive.Worker, turn: int) -> dict[str, Any] | None:
    mine = [e for e in ledger if e.get("task") == worker.task and e.get("worker") == worker.name
            and e.get("session") == worker.session and e.get("turn") == turn
            and e.get("count", "resumes") == worker.count]
    return mine[-1] if mine else None


def _has_newer_worker_turn(ledger: list[dict[str, Any]], worker: wavedrive.Worker, turn: int) -> bool:
    for e in ledger:
        if (e.get("task") == worker.task and e.get("worker") == worker.name
                and e.get("session") == worker.session and e.get("count", "resumes") == worker.count):
            eturn = e.get("turn")
            if type(eturn) is int and eturn > turn:
                return True
    return False


def _parse_status(out: str, count: str) -> tuple[str, str, int | None, int | None, re.Match[str] | None]:
    """Parse ``fleet-worker.sh status`` stdout into (state, session, turn, resumes, match)."""
    line = substitution(out).splitlines()[-1] if out.strip() else ""
    read = wavedrive.STATUS.match(line)
    state = read.group(1) if read else (out.split() or [""])[0]
    if read is None:
        return state, "", None, None, None
    res_text = read.group(3) or "0"
    resumes = int(res_text) if res_text.isdigit() else None
    counter = read.group(4) if count == "results" else res_text
    turn = int(counter) if counter is not None and counter.isdigit() else None
    return state, read.group(2), turn, resumes, read


def _format_conditions(conds: dict[str, Any]) -> str:
    parts: list[str] = []
    for req in cast(list[str], conds["after_execution"]):
        parts.append(f"after-execution={req}")
    for dep in cast(list[str], conds["after_task"]):
        parts.append(f"after-task={dep}")
    for box in cast(list[str], conds["when_no_measurement"]):
        parts.append(f"when-no-measurement={box}")
    if conds["when_ready"]:
        parts.append("when-ready")
    return ", ".join(parts)


def _read_verified_snapshot(path: str, expected_sha256: str) -> tuple[bytes | None, str]:
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as exc:
        return None, f"snapshot {path} cannot be read ({exc.strerror or exc})"
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        return None, f"snapshot {path} SHA-256 mismatch (expected {expected_sha256[:12]}, got {actual[:12]})"
    return raw, ""


def _next_id(ddir: str, task: str) -> str:
    """Allocate a 1-based ``<task>-<n>`` ID unique even on case-insensitive filesystems."""
    prefix_cf = f"{task.lower()}-"
    existing_cf: set[str] = set()
    highest = 0
    if os.path.isdir(ddir):
        for name in os.listdir(ddir):
            low = name.lower()
            existing_cf.add(low)
            for suffix in (".json", ".message.md", ".ready"):
                if low.startswith(prefix_cf) and low.endswith(suffix):
                    tail = low[len(prefix_cf):-len(suffix)]
                    if DIGITS.fullmatch(tail):
                        highest = max(highest, int(tail))
    seq = highest + 1
    while any(f"{prefix_cf}{seq}{ext}" in existing_cf for ext in (".json", ".message.md", ".ready")):
        seq += 1
    return f"{task}-{seq}"


def has_active_delivery(wave: Wave, task: str) -> bool:
    """True when ``task`` has any ``pending`` or ``delivering`` record (used by ``wave turn`` for dropped rows)."""
    ddir = deliveries_dir(wave)
    if not os.path.isdir(ddir):
        return False
    with deliver_lock(wave):
        valid, _ = _list_records(wave)
    return any(rec["task"] == task and rec["status"] in ACTIVE_STATUSES for _, rec in valid)


def _read_registry_via_driver(call: Any) -> tuple[int, list[dict[str, Any]] | None]:
    done = call("execution", "list")
    if done.rc == 4:
        return 4, None
    if done.rc != 0:
        return done.rc, None
    records = execution.records_of(done.out)
    return (0, records) if records is not None else (1, None)


def _list_records(wave: Wave) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, str]]]:
    """Read all ``deliveries/*.json`` records under the caller's lock."""
    ddir = deliveries_dir(wave)
    if not os.path.isdir(ddir):
        return [], []
    valid: list[tuple[str, dict[str, Any]]] = []
    bad: list[tuple[str, str]] = []
    for path in sorted(glob.glob(os.path.join(glob.escape(ddir), "*.json"))):
        base = os.path.basename(path)
        did = base[:-len(".json")]
        if not DELIVERY_ID.fullmatch(did):
            bad.append((path, f"invalid delivery filename {base!r}"))
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data: Any = json.load(f)
        except (OSError, ValueError) as exc:
            bad.append((path, f"unreadable JSON ({exc})"))
            continue
        rec, err_msg = validate_record(data, wave.wave, did)
        if rec is None:
            bad.append((path, err_msg))
        else:
            valid.append((path, rec))
    return valid, bad


def _refuse(task_or_wave: str, reason: str) -> int:
    cli.say(f"WAVE DELIVER REFUSED {task_or_wave}: {reason}")
    return 1


def _usage_die(why: str) -> NoReturn:
    die(f"wave deliver: {why}; usage: {USAGE}")


def _cmd_list(wave: Wave, task_filter: str, show_all: bool) -> int:
    with deliver_lock(wave):
        valid, bad = _list_records(wave)
    for path, err_msg in bad:
        cli.say(f"WAVE DELIVER CORRUPT {os.path.basename(path)}: {err_msg}")
    for _, rec in valid:
        if task_filter and rec["task"] != task_filter:
            continue
        if not show_all and rec["status"] not in ACTIVE_STATUSES:
            continue
        basis = cast(dict[str, Any], rec["basis"])
        conds = cast(dict[str, Any], rec["conditions"])
        extra = f" reason={rec['reason']}" if rec.get("reason") else ""
        rnote = f" ready={ready_path(wave, rec['id'])}" if conds["when_ready"] else ""
        cli.say(
            f"WAVE DELIVER {rec['id']} task={rec['task']} status={rec['status']}"
            f" worker={basis['box']}/{basis['worker']} session={basis['session']} turn={basis['turn']}"
            f" ({_format_conditions(conds)}){rnote}{extra}"
        )
    return 1 if bad else 0


def _cmd_cancel(cfg: Config, wave: Wave, did: str) -> int:
    rc = anchor_gate(cfg, "WAVE DELIVER", did, True, lost_status(cfg.lease_loss_status))
    if rc != 0:
        return rc
    path = delivery_path(wave, did)
    with deliver_lock(wave):
        if not os.path.isfile(path):
            return _refuse(did, f"no delivery record {path}")
        try:
            with open(path, encoding="utf-8") as f:
                data: Any = json.load(f)
        except (OSError, ValueError) as exc:
            return _refuse(did, f"delivery record {path} is unreadable ({exc})")
        rec, err_msg = validate_record(data, wave.wave, did)
        if rec is None:
            return _refuse(did, f"delivery record {path} is invalid ({err_msg})")
        status = rec["status"]
        if status == "cancelled":
            cli.say(f"WAVE DELIVER {rec['task']}: cancelled {did} (already cancelled)")
            return 0
        if status != "pending":
            return _refuse(
                did,
                f"delivery {did} is already {status} and cannot be cancelled"
                + (" (delivery may be in flight)" if status == "delivering" else ""),
            )
        rec["status"] = "cancelled"
        rec["cancelled_at"] = utc_now()
        rec["reason"] = "cancelled by coordinator"
        write_json_atomically(path, rec)
        cli.say(f"WAVE DELIVER {rec['task']}: cancelled {did}")
        return 0


def _cmd_ready(cfg: Config, wave: Wave, did: str) -> int:
    rc = anchor_gate(cfg, "WAVE DELIVER", did, True, lost_status(cfg.lease_loss_status))
    if rc != 0:
        return rc
    path = delivery_path(wave, did)
    rpath = ready_path(wave, did)
    with deliver_lock(wave):
        if not os.path.isfile(path):
            return _refuse(did, f"no delivery record {path}")
        try:
            with open(path, encoding="utf-8") as f:
                data: Any = json.load(f)
        except (OSError, ValueError) as exc:
            return _refuse(did, f"delivery record {path} is unreadable ({exc})")
        rec, err_msg = validate_record(data, wave.wave, did)
        if rec is None:
            return _refuse(did, f"delivery record {path} is invalid ({err_msg})")
        if rec["status"] != "pending":
            return _refuse(did, f"delivery {did} is {rec['status']}, not pending")
        if not cast(dict[str, Any], rec["conditions"])["when_ready"]:
            return _refuse(did, f"delivery {did} was not queued with --when-ready")
        write_bytes_atomically(rpath, f"ready {utc_now()}\n".encode("utf-8"))
        cli.say(f"WAVE DELIVER {rec['task']}: marked ready {did} ({rpath})")
        return 0


def cmd_deliver(cfg: Config, args: list[str]) -> int:
    """CLI entry point for ``fleet-worker.sh wave deliver``."""
    if not args or args[0].startswith("--"):
        _usage_die("name the wave file")
    wave = load_wave(args[0], "deliver")
    rest = args[1:]
    if not rest:
        _usage_die("name a task or --list / --ready / --cancel")

    # Management modes: --list, --cancel, --ready
    if rest[0] == "--list":
        task_filter = ""
        show_all = False
        i = 1
        while i < len(rest):
            if rest[i] == "--all":
                show_all = True
                i += 1
            elif rest[i] == "--task" and i + 1 < len(rest) and TASK.fullmatch(rest[i + 1]):
                task_filter = rest[i + 1]
                i += 2
            else:
                _usage_die(f"unknown --list option {rest[i]!r}")
        return _cmd_list(wave, task_filter, show_all)

    if rest[0] == "--cancel":
        if len(rest) != 2 or not DELIVERY_ID.fullmatch(rest[1]):
            _usage_die("--cancel takes one delivery id")
        return _cmd_cancel(cfg, wave, rest[1])

    if rest[0] == "--ready":
        if len(rest) != 2 or not DELIVERY_ID.fullmatch(rest[1]):
            _usage_die("--ready takes one delivery id")
        return _cmd_ready(cfg, wave, rest[1])

    # Queue mode: <task> --turn <n> [--session <sid>] --message <file> <condition>... [--for-request <id>[=<sha>]]...
    task = rest[0]
    if not TASK.fullmatch(task):
        _usage_die(f"invalid task id {task!r}")
    turn_str = ""
    want_session = ""
    msg_file = ""
    after_exec: list[str] = []
    after_task: list[str] = []
    no_meas: list[str] = []
    when_ready = False
    for_reqs: dict[str, str] = {}

    i = 1
    while i < len(rest):
        flag = rest[i]
        match flag:
            case "--turn":
                if i + 1 >= len(rest) or not DIGITS.fullmatch(rest[i + 1]):
                    _usage_die("--turn requires a non-negative whole number")
                turn_str = rest[i + 1]
                i += 2
            case "--session":
                if i + 1 >= len(rest) or not rest[i + 1] or any(c.isspace() for c in rest[i + 1]):
                    _usage_die("--session requires a non-whitespace session id")
                want_session = rest[i + 1]
                i += 2
            case "--message":
                if i + 1 >= len(rest) or not rest[i + 1]:
                    _usage_die("--message requires a readable file path")
                msg_file = rest[i + 1]
                i += 2
            case "--after-execution":
                if i + 1 >= len(rest) or not rest[i + 1] or any(c.isspace() for c in rest[i + 1]):
                    _usage_die("--after-execution requires a request id")
                after_exec.append(rest[i + 1])
                i += 2
            case "--after-task":
                if i + 1 >= len(rest) or not TASK.fullmatch(rest[i + 1]):
                    _usage_die("--after-task requires a valid task id")
                if rest[i + 1] == task:
                    _usage_die("--after-task cannot name the target task itself")
                after_task.append(rest[i + 1])
                i += 2
            case "--when-no-measurement":
                if i + 1 >= len(rest) or not WORD.fullmatch(rest[i + 1]):
                    _usage_die("--when-no-measurement requires a box name")
                no_meas.append(rest[i + 1])
                i += 2
            case "--when-ready":
                when_ready = True
                i += 1
            case "--for-request":
                if i + 1 >= len(rest) or not rest[i + 1]:
                    _usage_die("--for-request requires <request_id> or <request_id>=<40-or-64-hex-sha>")
                spec = rest[i + 1]
                if "=" in spec:
                    req_id, sha = spec.split("=", 1)
                    if not req_id or any(c.isspace() for c in req_id) or not registry.OBJECT_ID.fullmatch(sha):
                        _usage_die(f"--for-request {spec!r} must be <request_id> or <request_id>=<40-or-64-hex-sha>")
                else:
                    req_id, sha = spec, ""
                    if any(c.isspace() for c in req_id):
                        _usage_die(f"--for-request {spec!r} contains whitespace")
                if req_id in for_reqs:
                    _usage_die(f"--for-request {req_id!r} named twice")
                for_reqs[req_id] = sha
                i += 2
            case _:
                _usage_die(f"unknown option {flag!r}")

    if not turn_str:
        _usage_die("--turn <n> is required (the attention turn number you are answering)")
    want_turn = int(turn_str)
    if not msg_file or not os.path.isfile(msg_file) or not os.access(msg_file, os.R_OK):
        _usage_die("--message <readable file> is required")
    try:
        with open(msg_file, "rb") as f:
            msg_bytes = f.read()
    except OSError as exc:
        _usage_die(f"cannot read --message {msg_file} ({exc.strerror or exc})")
    if not msg_bytes.strip():
        _usage_die(f"--message {msg_file} is empty")

    after_exec = list(dict.fromkeys(after_exec))
    after_task = list(dict.fromkeys(after_task))
    no_meas = list(dict.fromkeys(no_meas))
    if not (after_exec or after_task or no_meas or when_ready):
        _usage_die("at least one condition is required (--after-execution, --after-task, --when-no-measurement, or --when-ready)")
    overlap = set(after_exec) & set(for_reqs)
    if overlap:
        _usage_die(f"request(s) {', '.join(sorted(overlap))} cannot be in both --after-execution and --for-request")

    rc = anchor_gate(cfg, "WAVE DELIVER", task, True, lost_status(cfg.lease_loss_status))
    if rc != 0:
        return rc

    roster = set(cfg.boxes.split())
    for box in no_meas:
        if box not in roster:
            return _refuse(task, f"--when-no-measurement box {box!r} is not in FLEET_BOXES ({cfg.boxes})")

    doc = wavedrive.board_document(cfg, wave.wave)
    if doc == 4:
        cli.say(f"WAVE DELIVER UNREACHABLE {task}: anchor did not answer for board {wave.wave}")
        return 4
    if isinstance(doc, int):
        return _refuse(task, f"board {wave.wave} cannot be read")

    workers = {w.task: w for w in wavedrive.workers_of(doc)}
    worker = workers.get(task)
    if worker is None:
        return _refuse(task, f"{task} is not a live CLI worker on board {wave.wave}")

    if after_task:
        rows = dict(wavedrive.rows_of(doc))
        queue = wavedrive.read_queue(wave)
        queued_names: set[str] = {q.task for q in queue[1]} if isinstance(queue, tuple) else set()
        for dep in after_task:
            if dep in rows:
                word = state_word(rows[dep].get("state", ""))
                if word in DONE_STATES and word not in wavedrive.LANDED:
                    return _refuse(task, f"--after-task {dep} already ended without a merge ({word})")
            elif dep not in queued_names:
                return _refuse(task, f"--after-task {dep} is neither on board {wave.wave} nor in queue.json")

    script = shim(cfg)
    rc_st, out_st, _ = wavedrive.execute([script, "status", worker.box, worker.name])
    if rc_st == 4:
        cli.say(f"WAVE DELIVER UNREACHABLE {task}: {worker.box}/{worker.name} did not answer status")
        return 4
    state, session, cur_turn, resumes, read = _parse_status(out_st, worker.count)
    if state == wavedrive.WORKING:
        return _refuse(task, f"{worker.box}/{worker.name} is currently RUNNING; wait until its turn returns before queueing")
    if state in wavedrive.GONE:
        return _refuse(task, f"{worker.box}/{worker.name} is {state}, not a parked returned turn")
    if read is None or cur_turn is None or resumes is None or not session or not wavedrive.RETURNED.fullmatch(state):
        return _refuse(task, f"cannot read parked status of {worker.box}/{worker.name} ({substitution(out_st).strip()[:200]})")
    if worker.count == "results" and (state == "IDLE" or wavedrive.CHANNEL.search(read.string) is not None):
        if not wavedrive.Driver.replied(read):
            return _refuse(task, f"Claude worker {worker.box}/{worker.name} is not settled with turn=ended background_tasks=0 unread=0")
    if cur_turn != want_turn:
        return _refuse(task, f"worker is at turn {cur_turn}, not --turn {want_turn}")
    if want_session and session != want_session:
        return _refuse(task, f"worker is in session {session}, not --session {want_session}")

    worker_sess = wavedrive.Worker(worker.task, worker.name, worker.box, worker.fields, session=session, count=worker.count)
    ledger = _read_ledger(wave)
    attentions = _read_attention(wave)
    if not want_session:
        # Check BOTH drive.jsonl and published attention.jsonl: a crash after tell() and before note()
        # leaves the old session's attention only in attention.jsonl, which must still disambiguate --turn.
        sessions_at_turn = sorted({
            str(e["session"]) for e in (*ledger, *attentions)
            if e.get("task") == task and e.get("turn") == want_turn and isinstance(e.get("session"), str) and e["session"]
        })
        untagged_att = [
            e for e in attentions
            if e.get("task") == task and e.get("turn") == want_turn and not (isinstance(e.get("session"), str) and e["session"])
        ]
        if len(sessions_at_turn) > 1 or (sessions_at_turn and sessions_at_turn != [session]):
            shown = ", ".join(sessions_at_turn)
            return _refuse(
                task,
                f"turn {want_turn} of {task} appears in multiple sessions ({shown});"
                f" pass --session {session} to confirm the exact session you are answering",
            )
        if untagged_att:
            # A legacy untagged attention record lacks a session field: never infer its session from
            # the filename (e.g. a substring match against another session name); require --session.
            return _refuse(
                task,
                f"turn {want_turn} of {task} has an untagged attention record without a session field;"
                f" pass --session {session} to confirm the exact session you are answering",
            )
    last_turn = _turn_last(ledger, worker_sess, want_turn)
    if last_turn is None or last_turn.get("status") != "attention":
        actual = last_turn.get("status") if last_turn is not None else "unread"
        return _refuse(
            task,
            f"turn {want_turn} of {worker.box}/{worker.name} is not an attention turn handed off by the driver (status={actual})",
        )
    if _has_newer_worker_turn(ledger, worker_sess, want_turn):
        return _refuse(task, f"a newer turn past turn {want_turn} is already recorded in logs/drive.jsonl")
    open_rev = wavedrive.open_review_in(ledger, worker_sess, want_turn)
    if open_rev is not None:
        return _refuse(
            task,
            f"an earlier review or peer plan relay on turn {open_rev.get('turn')} of {worker.box}/{worker.name} is still running"
            " and owns the next reply; wait for it to finish",
        )
    ledger_count = len(_task_ledger(ledger, task))

    basis_requests: dict[str, dict[str, str]] = {}
    if after_exec or for_reqs:
        rc_ex, out_ex, _ = wavedrive.execute([script, "execution", "list"])
        if rc_ex == 4:
            cli.say(f"WAVE DELIVER UNREACHABLE {task}: anchor did not answer execution list")
            return 4
        records = execution.records_of(out_ex) if rc_ex == 0 else None
        if records is None:
            return _refuse(task, f"execution registry could not be read (exit {rc_ex})")
        for req_id in after_exec:
            if execution.record_of(records, req_id) is None:
                return _refuse(task, f"--after-execution request {req_id!r} is not in the execution registry")
        for req_id, expected_sha in for_reqs.items():
            rec = execution.record_of(records, req_id)
            if rec is None:
                return _refuse(task, f"--for-request {req_id!r} is not in the execution registry")
            rstate = str(rec.get("state", ""))
            if rstate == "concluded":
                return _refuse(task, f"--for-request {req_id!r} is already concluded")
            raw_req: Any = rec.get("request")
            req_dict: dict[str, Any] = cast(dict[str, Any], raw_req) if isinstance(raw_req, dict) else {}
            if req_dict.get("wave") != wave.wave or req_dict.get("worker") != worker.name:
                return _refuse(
                    task,
                    f"--for-request {req_id!r} belongs to wave={req_dict.get('wave')!r} worker={req_dict.get('worker')!r},"
                    f" not {wave.wave!r}/{worker.name!r}",
                )
            bound = registry.bound_commit(rec)
            if bound is None:
                return _refuse(task, f"--for-request {req_id!r} binds no commit (standing or free-text revision)")
            if expected_sha and bound != expected_sha:
                return _refuse(task, f"--for-request {req_id!r} is bound to {bound}, not {expected_sha}")
            basis_requests[req_id] = {
                "state": rstate,
                "bound_commit": bound,
                "observed_sha": str(rec.get("observed_sha") or ""),
            }

    digest = hashlib.sha256(msg_bytes).hexdigest()
    conditions: dict[str, Any] = {
        "after_execution": after_exec,
        "after_task": after_task,
        "when_no_measurement": no_meas,
        "when_ready": when_ready,
    }
    ddir = deliveries_dir(wave)
    with deliver_lock(wave):
        os.makedirs(ddir, exist_ok=True)
        existing, _ = _list_records(wave)
        for _, other in existing:
            if other["task"] == task and other["status"] in ACTIVE_STATUSES:
                return _refuse(
                    task,
                    f"task {task} already has active deferred delivery {other['id']} ({other['status']}); cancel it first",
                )
        did = _next_id(ddir, task)
        snap = message_path(wave, did)
        write_bytes_atomically(snap, msg_bytes)
        record: dict[str, Any] = {
            "version": VERSION,
            "id": did,
            "wave": wave.wave,
            "task": task,
            "status": "pending",
            "created_at": utc_now(),
            "message": snap,
            "message_sha256": digest,
            "basis": {
                "worker": worker.name,
                "box": worker.box,
                "kind": worker.fields.get("kind", ""),
                "count": worker.count,
                "session": session,
                "turn": want_turn,
                "resumes": resumes,
                "ledger_count": ledger_count,
                "requests": basis_requests,
            },
            "conditions": conditions,
        }
        write_json_atomically(delivery_path(wave, did), record)

    rnote = f"; ready={ready_path(wave, did)}" if when_ready else ""
    cli.say(
        f"WAVE DELIVER {task}: queued {did} ({_format_conditions(conditions)};"
        f" basis worker={worker.box}/{worker.name} session={session} turn={want_turn} resumes={resumes} ledger={ledger_count};"
        f" snapshot={snap}{rnote})"
    )
    return 0


def _ledger_summary(entry: dict[str, Any]) -> str:
    turn = entry.get("turn")
    tlabel = wavedrive.label(turn) if type(turn) is int else str(turn)
    kind = str(entry.get("kind", ""))
    status = str(entry.get("status", ""))
    note = str(entry.get("note", ""))[:160]
    return f"{tlabel} {kind} {status}: {note}".strip()


def process_deliveries(driver: wavedrive.Driver, doc: dict[str, Any], only: str = "") -> None:
    """Evaluate active deferred deliveries for ``driver``, strictly after ``Driver.tick``."""
    ddir = deliveries_dir(driver.wave)
    if not os.path.isdir(ddir):
        return

    with deliver_lock(driver.wave):
        valid, bad = _list_records(driver.wave)

    # Report corrupt delivery files once per (mtime_ns, size, reason) signature.
    bad_paths = {path for path, _ in bad}
    for stale_path in list(driver.deliver_refusals):
        if stale_path not in bad_paths:
            driver.deliver_refusals.pop(stale_path, None)
    for path, err_msg in bad:
        try:
            st = os.stat(path)
            sig = (st.st_mtime_ns, st.st_size, err_msg)
        except OSError:
            sig = (0, 0, err_msg)
        if driver.deliver_refusals.get(path) != sig:
            driver.deliver_refusals[path] = sig
            driver.tell(
                wavedrive.Worker("deliveries", "", "", {}),
                wavedrive.DELIVER,
                f"unreadable or invalid delivery record {os.path.basename(path)}: {err_msg}; not delivered",
                path,
            )

    active = [
        (path, rec) for path, rec in valid
        if rec["status"] in ACTIVE_STATUSES and (not only or rec["task"] == only)
    ]
    if not active:
        return

    rows = dict(wavedrive.rows_of(doc))
    workers_map = {w.task: w for w in wavedrive.workers_of(doc)}

    def ledger_terminal_for(did: str) -> dict[str, Any] | None:
        """Latest terminal ledger outcome already recorded for ``did`` (crash recovery)."""
        found: dict[str, Any] | None = None
        for e in driver.ledger:
            if e.get("turn") == wavedrive.DELIVER and e.get("delivery_id") == did and e.get("status") in ("answered", "attention"):
                found = e
        return found

    def finalize_pending(
        path: str,
        did: str,
        slot: wavedrive.Worker,
        basis_turn: int,
        msg_path: str,
        new_status: str,
        why: str,
    ) -> None:
        """Transition a still-pending delivery under ``deliver.lock`` and tell the coordinator."""
        with deliver_lock(driver.wave):
            try:
                with open(path, encoding="utf-8") as f:
                    fresh: Any = json.load(f)
            except (OSError, ValueError):
                return
            checked, _ = validate_record(fresh, driver.wave.wave, did)
            if checked is None or checked["status"] != "pending":
                return  # concurrently cancelled or already finalized
            driver.tell(slot, wavedrive.DELIVER, why, msg_path)
            driver.note(
                slot,
                wavedrive.DELIVER,
                "deliver",
                "attention",
                why,
                file=msg_path,
                delivery_id=did,
                delivery_status=new_status,
                basis_turn=basis_turn,
            )
            checked["status"] = new_status
            checked[f"{new_status}_at"] = utc_now()
            checked["reason"] = why
            write_json_atomically(path, checked)

    for path, rec in active:
        did = str(rec["id"])
        task = str(rec["task"])
        msg_path = str(rec["message"])
        basis = cast(dict[str, Any], rec["basis"])
        conds = cast(dict[str, Any], rec["conditions"])
        b_worker = str(basis["worker"])
        b_box = str(basis["box"])
        b_kind = str(basis["kind"])
        b_count = str(basis["count"])
        b_session = str(basis["session"])
        b_turn = int(basis["turn"])
        b_resumes = int(basis["resumes"])
        b_ledger_count = int(basis["ledger_count"])
        b_requests = cast(dict[str, dict[str, str]], basis["requests"])
        slot = wavedrive.Worker(task, b_worker, b_box, {}, session=b_session, count=b_count)

        # Case A: recovered mid-delivery crash / lease loss — reconcile from structured ledger field, never auto-retry.
        if rec["status"] == "delivering":
            recorded = ledger_terminal_for(did)
            with deliver_lock(driver.wave):
                try:
                    with open(path, encoding="utf-8") as f:
                        fresh_d: Any = json.load(f)
                except (OSError, ValueError):
                    continue
                checked_d, _ = validate_record(fresh_d, driver.wave.wave, did)
                if checked_d is None or checked_d["status"] != "delivering":
                    continue
                if recorded is not None:
                    raw_ds = recorded.get("delivery_status")
                    if isinstance(raw_ds, str) and raw_ds in TERMINAL_STATUSES:
                        rec_st = raw_ds
                    elif recorded.get("status") == "answered":
                        rec_st = "delivered"
                    else:
                        rec_st = "uncertain"  # fail closed on legacy attention records lacking delivery_status
                    checked_d["status"] = rec_st
                    checked_d[f"{rec_st}_at"] = str(recorded.get("at") or utc_now())
                    if rec_st != "delivered" and recorded.get("note"):
                        checked_d["reason"] = str(recorded["note"])
                    write_json_atomically(path, checked_d)
                else:
                    why = (
                        f"deferred delivery {did} may have been sent before the driver stopped;"
                        f" check {b_box}/{b_worker} before resuming it with {msg_path}"
                    )
                    driver.tell(slot, wavedrive.DELIVER, why, msg_path)
                    driver.note(
                        slot,
                        wavedrive.DELIVER,
                        "deliver",
                        "attention",
                        why,
                        file=msg_path,
                        delivery_id=did,
                        delivery_status="uncertain",
                        basis_turn=b_turn,
                    )
                    checked_d["status"] = "uncertain"
                    checked_d["uncertain_at"] = utc_now()
                    checked_d["reason"] = why
                    write_json_atomically(path, checked_d)
            continue

        # Case B: pending delivery.
        # 1. Snapshot integrity check (bytes re-read and verified again into a private temp file at send time).
        snap_bytes, snap_err = _read_verified_snapshot(msg_path, str(rec["message_sha256"]))
        if snap_bytes is None:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "failed",
                f"deferred delivery {did} failed snapshot check ({snap_err}); message NOT sent",
            )
            continue

        # 2. Board row check.
        worker = workers_map.get(task)
        if worker is None:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: {task} is no longer a live CLI worker on the board; message NOT sent",
            )
            continue
        if (worker.name != b_worker or worker.box != b_box
                or worker.fields.get("kind", "") != b_kind or worker.count != b_count):
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: board worker changed from {b_box}/{b_worker} ({b_kind})"
                f" to {worker.box}/{worker.name} ({worker.fields.get('kind', '')}); message NOT sent",
            )
            continue

        # 3. Driver ledger check (includes any turn handled by Driver.tick earlier in this round).
        task_entries = _task_ledger(driver.ledger, task)
        if len(task_entries) != b_ledger_count:
            detail = _ledger_summary(task_entries[-1]) if task_entries else "ledger shrunk"
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: newer driver record landed since queueing ({detail}); message NOT sent",
            )
            continue
        last_turn = driver.last(slot, b_turn)
        if last_turn is None or last_turn.get("status") != "attention":
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: basis turn {b_turn} is no longer an attention turn; message NOT sent",
            )
            continue
        if driver.open_review(slot, b_turn) is not None:
            # An earlier Claude review still runs and owns the next reply; hold until its terminal
            # ledger entry lands and supersedes this delivery.
            continue

        # 4. Live worker status check.
        got = driver.reading(worker)
        if got is None:
            continue  # unreachable box (exit 4): transient, retry next tick
        state, session, cur_turn, read = got
        if state == wavedrive.WORKING:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: worker {b_box}/{b_worker} is now RUNNING; message NOT sent",
            )
            continue
        if state in wavedrive.GONE:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: worker {b_box}/{b_worker} is {state}; message NOT sent",
            )
            continue
        if read is None or cur_turn is None or not wavedrive.RETURNED.fullmatch(state):
            continue  # unreadable transient status line: retry next tick
        res_text = read.group(3) or "0"
        if not res_text.isdigit():
            continue
        cur_resumes = int(res_text)
        if session != b_session or cur_turn != b_turn or cur_resumes != b_resumes:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: worker moved from session={b_session} turn={b_turn} resumes={b_resumes}"
                f" to session={session or 'none'} turn={cur_turn} resumes={cur_resumes}; message NOT sent",
            )
            continue
        if b_count == "results":
            has_chan = wavedrive.CHANNEL.search(read.string) is not None
            if state == "IDLE" and not has_chan:
                continue  # unreadable transient channel fields: retry next tick
            if (state == "IDLE" or has_chan) and not driver.replied(read):
                finalize_pending(
                    path, did, slot, b_turn, msg_path, "superseded",
                    f"deferred delivery {did} superseded: Claude worker {b_box}/{b_worker} is no longer settled"
                    " with turn=ended background_tasks=0 unread=0; message NOT sent",
                )
                continue

        # 5. Prerequisite task terminal-failure check (before registry read).
        dead_dep = ""
        for dep in cast(list[str], conds["after_task"]):
            word = state_word(rows.get(dep, {}).get("state", ""))
            if word in DONE_STATES and word not in wavedrive.LANDED:
                dead_dep = f"{dep} ({word})"
                break
        if dead_dep:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: prerequisite task {dead_dep} ended without a merge; message NOT sent",
            )
            continue

        # 6. Registry checks (fresh read per candidate so earlier candidates never leave stale snapshots).
        need_reg = bool(b_requests or conds["after_execution"] or conds["when_no_measurement"])
        records: list[dict[str, Any]] | None = None
        if need_reg:
            _, records = _read_registry_via_driver(driver.call)
            if records is None:
                continue  # unreachable or unreadable registry: transient, retry next tick

        if b_requests and records is not None:
            req_why = ""
            for req_id, snap in b_requests.items():
                rrec = execution.record_of(records, req_id)
                if rrec is None:
                    req_why = f"request {req_id} is no longer in the registry"
                    break
                if rrec.get("state") == "concluded":
                    req_why = f"request {req_id} is already concluded"
                    break
                raw_req2: Any = rrec.get("request")
                req_dict: dict[str, Any] = cast(dict[str, Any], raw_req2) if isinstance(raw_req2, dict) else {}
                if req_dict.get("wave") != driver.wave.wave or req_dict.get("worker") != b_worker:
                    req_why = f"request {req_id} ownership changed"
                    break
                cur_bound = registry.bound_commit(rrec) or ""
                if cur_bound != snap["bound_commit"]:
                    req_why = (
                        f"request {req_id} bound commit changed from {snap['bound_commit'][:12]}"
                        f" to {cur_bound[:12] or 'none'} (rebound)"
                    )
                    break
                cur_obs = str(rrec.get("observed_sha") or "")
                if not snap["observed_sha"] and cur_obs:
                    req_why = f"request {req_id} recorded observed_sha {cur_obs[:12]}"
                    break
            if req_why:
                finalize_pending(
                    path, did, slot, b_turn, msg_path, "superseded",
                    f"deferred delivery {did} superseded: {req_why}; message NOT sent",
                )
                continue

        # 7. Evaluate conditions (logical AND).
        if records is not None:
            missing_exec = ""
            waiting_exec = False
            for req_id in cast(list[str], conds["after_execution"]):
                rrec = execution.record_of(records, req_id)
                if rrec is None:
                    missing_exec = req_id
                    break
                if rrec.get("state") != "concluded":
                    waiting_exec = True
            if missing_exec:
                finalize_pending(
                    path, did, slot, b_turn, msg_path, "superseded",
                    f"deferred delivery {did} superseded: --after-execution request {missing_exec}"
                    " is no longer in the registry; message NOT sent",
                )
                continue
            if waiting_exec:
                continue

            meas_busy = False
            for box in cast(list[str], conds["when_no_measurement"]):
                for rrec in records:
                    if rrec.get("state") == "concluded":
                        continue
                    raw_req3: Any = rrec.get("request")
                    req_dict2: dict[str, Any] = cast(dict[str, Any], raw_req3) if isinstance(raw_req3, dict) else {}
                    if req_dict2.get("kind") == "measurement" and req_dict2.get("execution_host") == box:
                        meas_busy = True
                        break
                if meas_busy:
                    break
            if meas_busy:
                continue

        if any(state_word(rows.get(dep, {}).get("state", "")) not in wavedrive.LANDED for dep in cast(list[str], conds["after_task"])):
            continue

        if conds["when_ready"] and not os.path.isfile(ready_path(driver.wave, did)):
            continue

        # 8. Refresh board right before claim so drops/reassignments during Driver.tick cannot slip through.
        fresh_doc = wavedrive.board_document(driver.cfg, driver.wave.wave)
        if isinstance(fresh_doc, int):
            continue  # unreachable or unreadable board on pre-send recheck: leave pending for next tick
        fresh_workers = {w.task: w for w in wavedrive.workers_of(fresh_doc)}
        fresh_rows = dict(wavedrive.rows_of(fresh_doc))
        fresh_worker = fresh_workers.get(task)
        if fresh_worker is None:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: {task} is no longer a live CLI worker on the board; message NOT sent",
            )
            continue
        if (fresh_worker.name != b_worker or fresh_worker.box != b_box
                or fresh_worker.fields.get("kind", "") != b_kind or fresh_worker.count != b_count):
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: board worker changed from {b_box}/{b_worker} ({b_kind})"
                f" to {fresh_worker.box}/{fresh_worker.name} ({fresh_worker.fields.get('kind', '')}); message NOT sent",
            )
            continue
        dead_dep_fresh = ""
        for dep in cast(list[str], conds["after_task"]):
            word = state_word(fresh_rows.get(dep, {}).get("state", ""))
            if word in DONE_STATES and word not in wavedrive.LANDED:
                dead_dep_fresh = f"{dep} ({word})"
                break
        if dead_dep_fresh:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "superseded",
                f"deferred delivery {did} superseded: prerequisite task {dead_dep_fresh} ended without a merge; message NOT sent",
            )
            continue
        if any(state_word(fresh_rows.get(dep, {}).get("state", "")) not in wavedrive.LANDED for dep in cast(list[str], conds["after_task"])):
            continue

        # Re-read and verify exact message bytes right before claim; stage into a private temp file for unstick.
        send_bytes, snap_err2 = _read_verified_snapshot(msg_path, str(rec["message_sha256"]))
        if send_bytes is None:
            finalize_pending(
                path, did, slot, b_turn, msg_path, "failed",
                f"deferred delivery {did} failed snapshot check ({snap_err2}); message NOT sent",
            )
            continue

        # 9. Two-phase claim, then guarded unstick with the verified bytes.
        claimed = False
        with deliver_lock(driver.wave):
            try:
                with open(path, encoding="utf-8") as f:
                    fresh_c: Any = json.load(f)
            except (OSError, ValueError):
                continue
            checked_c, _ = validate_record(fresh_c, driver.wave.wave, did)
            if checked_c is None or checked_c["status"] != "pending":
                continue  # cancelled concurrently before claim
            checked_c["status"] = "delivering"
            checked_c["delivering_at"] = utc_now()
            write_json_atomically(path, checked_c)
            claimed = True
        if not claimed:
            continue

        driver.note(
            slot,
            wavedrive.DELIVER,
            "deliver",
            "delivering",
            f"delivering {did} ({msg_path})",
            delivery_id=did,
            basis_turn=b_turn,
            file=msg_path,
        )
        with tempfile.TemporaryDirectory(prefix="ludics-deliver-send-") as send_dir:
            staged_msg = os.path.join(send_dir, f"{did}.message.md")
            write_bytes_atomically(staged_msg, send_bytes)
            unstick_args = [
                "unstick",
                b_box,
                b_worker,
                "--message",
                staged_msg,
                "--expect-session",
                b_session,
                "--expect-resumes",
                str(b_resumes),
                *(["--expect-results", str(b_turn)] if b_count == "results" else []),
            ]
            done = driver.call(*unstick_args, gated=True)
        if done.rc == 0:
            # Record answered in drive.jsonl BEFORE flipping <did>.json to delivered so a crash in between
            # recovers cleanly to delivered on restart without losing Driver.delivered_at() visibility.
            driver.note(
                slot,
                wavedrive.DELIVER,
                "deliver",
                "answered",
                f"delivered {did} ({msg_path})" + said(driver.err),
                delivery_id=did,
                delivery_status="delivered",
                basis_turn=b_turn,
                file=msg_path,
            )
            with deliver_lock(driver.wave):
                try:
                    with open(path, encoding="utf-8") as f:
                        fresh_done: Any = json.load(f)
                except (OSError, ValueError):
                    fresh_done = None
                checked_done, _ = validate_record(fresh_done, driver.wave.wave, did)
                if checked_done is not None:
                    checked_done["status"] = "delivered"
                    checked_done["delivered_at"] = utc_now()
                    write_json_atomically(path, checked_done)
            continue

        out_text = substitution(done.out)
        last_out = out_text.splitlines()[-1] if out_text.strip() else f"unstick exit {done.rc}"
        if done.rc == 1 and BASIS_REFUSED in out_text:
            why = f"deferred delivery {did} superseded at worker: {last_out[:240]}; message NOT sent"
            new_st = "superseded"
        else:
            why = (
                f"deferred delivery {did} failed (unstick exit {done.rc}: {last_out[:200]});"
                f" check {b_box}/{b_worker} before resuming it with {msg_path}"
            )
            new_st = "failed"
        driver.tell(slot, wavedrive.DELIVER, why, msg_path)
        driver.note(
            slot,
            wavedrive.DELIVER,
            "deliver",
            "attention",
            why,
            file=msg_path,
            delivery_id=did,
            delivery_status=new_st,
            basis_turn=b_turn,
        )
        with deliver_lock(driver.wave):
            try:
                with open(path, encoding="utf-8") as f:
                    fresh_f: Any = json.load(f)
            except (OSError, ValueError):
                fresh_f = None
            checked_f, _ = validate_record(fresh_f, driver.wave.wave, did)
            if checked_f is not None:
                checked_f["status"] = new_st
                checked_f[f"{new_st}_at"] = utc_now()
                checked_f["reason"] = why
                write_json_atomically(path, checked_f)

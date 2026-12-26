"""``wave unprep``: take a prepared, never-launched CLI task back to unprepared (ludics#1130).

    wave unprep <wave.json> <task>

``wave prep`` is not resumable and refuses a task that has a manifest, a row or any of its files,
and ``wave launch`` refuses a prepared task whose base is no longer the branch's tip. So a CLI task
prepared and not launched before the branch moved could only be prepared again under a new id,
its old files and ``pending`` row cleared by hand. This verb clears them, so ``wave prep`` under
the task's own id passes its freshness reads again. Its rule: it goes ahead only where such a
re-prep can succeed, and its refusals mirror prep's reads.

THE MANIFEST IS THE AUTHORITY. Every target is named by ``<wave dir>/prep/<task>.json`` (its task,
its ``standing`` ids and its ``launch`` record: worker, branch, host, worktree, scratch, legs), never
by the wave file, which may have been edited since. The wave file is read for where the wave
directory is and that it names the manifest's wave. Its ``done`` steps are matched by the prefixes
prep writes, a fail-closed allowlist: nothing is parsed out of a step's text.

WHAT IT REFUSES, with nothing removed and nothing written (exit 1):
  - a native task (a manifest whose record is no ``cli`` transport's). A native prep takes the
    worktree, the branch and standing reservations, whose ids the registry never forgets or runs
    twice, and a native worker is spawned outside ``wave launch``, so nothing proves none started:
    reconcile it by hand from prep's ``WAVE PREP MADE`` lines and prepare again under a new task id;
  - a manifest that records a launch (a ``launched`` step), a ``done`` step that is not one of a
    CLI prep's (``manifest``, ``scratch``, ``standing payload``, ``brief``, ``board row``, ``ready``,
    and this verb's own ``unprepare``), a manifest that does not read as prep's, or another wave's;
  - the driver's ledger (``logs/drive.jsonl``) whose last launch line for the task holds a slot
    (wavedrive.py's A SLOT HELD: a launch that may have started a worker);
  - any registry record of the task's standing ids, in any state (a launch that reserved);
  - a board row that is not this prep's: its ``state`` not ``pending``, or its ``worker`` or
    ``branch`` not the manifest's;
  - the branch on origin (a worker pushed);
  - anything at the worktree path on the task's host (prep makes none for a CLI task: a launch
    began);
  - a path prep would write (a payload, a leg's payload, the assign base, the brief) that holds
    something other than a regular file, or a payload or assign base that does not name the
    manifest's standing id or worker (another task's file of the same name).
A read that does not answer (the anchor, the registry, the board, origin, the host) is exit 4,
nothing removed. The host is read after all the others, so its silence says nothing against
another task: with the driver's internal ``--host-status``, right after the task, it is exit 7
(HOST_UNREAD) instead. It is asked for, as ``--lease-status`` is, because a running driver calls the
served copy of this verb: one that predates the 7 would record it as a refusal, final. An exit 4 can
also follow the host's answer (a row removal whose acknowledgement was lost), so under the same flag
the verb prints ``WAVE UNPREP HOST READ <task>`` once the host has answered (ludics#2032): a line of its
own and never the last, which is the one an older driver reads. No manifest
at all is ``nothing recorded to undo``, exit 0: a finished run's re-run.

A MOVE (ludics#1862). The driver's internal --host-away <box> binds the move to this
ready CLI prep's host, without a reassignment approval. Only an unreachable remote host may
leave its worktree unchecked. A CLI launch under this task lock must reserve before starting
the worker (workers.py), and the complete registry above retains even concluded ids. It can
make a worktree before reserving. Nothing there is removed: keep the path in the archived
manifest and name it for inspection. An answering host still has to report absence. The
fence records the move so a driver recovering after row removal can finish it. Before
the fence, a clean worktree at the prepared base refuses a move with KEEP_PREP. As in
wavelaunch.ready_place, a launch can retry there without discarding anything.

WHAT IT REMOVES, in this order, each skipped when it is absent already:
  1. the fence: ``unprepare`` appended to the manifest's ``done``, so ``wave launch`` refuses the
     task from here on (its last step is no longer prep's ``ready``);
  2. the row, by the board store's internal ``forget`` (boardstore.py): a compare-and-delete under
     the lease lock, while the row is the manifest's worker's ``pending`` row;
  3. the scratch ``runs/`` directory and the scratch directory, local tasks only, by ``rmdir``: a
     non-empty one is left, said in a ``WAVE UNPREP NOTE`` line (prep accepts it as it is);
  4. prep's files: the payloads, the legs' payloads, the assign base and the brief, each at a name
     built from the task id. Prep refused every one of them existing before it wrote its manifest,
     so a file there is this prep's, its write recorded or not (a crash between the two), but for
     a later task's: a reserve name is not one task's alone (``t42-gpu.json`` is task t42's leg
     payload and task t42-gpu's own), so a payload is read first and must name the manifest's
     standing id, and the assign base its worker, or the verb refuses (WHAT IT REFUSES);
  5. one ``board log`` line, the board's record of the removal (a failure is a NOTE);
  6. last, the manifest is renamed ``prep/<task>.unprepared-<UTC stamp>.json``, the record of
     what was prepared; prep no longer sees a manifest.
Then ``WAVE UNPREP <task>: unprepared: ...``, exit 0.

THE RECOVERY BOUNDARY. A refusal or an unknown in the reads writes nothing, not even the fence. A
failure past the fence prints ``WAVE UNPREP FAILED <task> at <step>: <why>`` (``UNKNOWN``, exit 4,
when the anchor did not answer the row's removal), one ``WAVE UNPREP REMOVED <task>: <what>`` line
per removal made, and exits 1 (4). A re-run reads again, finds the fence (accepted as its own) and
the removed pieces absent, and goes on; a row removal whose acknowledgement was lost is no row on
the re-run. A run stopped between the log line and the rename logs again on its re-run: a log line
is never edited or removed (boardstore.py). What a re-run refuses rather than guesses is the list
above: the fence never makes a refused read pass.

THE TASK LOCK (waveprep.py): this verb holds ``prep/<task>.lock`` throughout, as ``wave prep`` and
``wave launch`` do, so none of them runs on the task meanwhile; a held lock refuses, nothing done.
The driver (wavedrive.py) calls this verb for a stale prepared task it finds, and takes no task
lock itself. Its internal ``--reassignment-approval`` checks the saved manifest and compares the
approved board fields under the deletion lock. A conflict preserves the row, with the fence
left in place if it was already written.

Exit: 0 unprepared or nothing recorded; 1 refused or failed; 2 usage; 4 unknown; 5 keep the preparation (move only);
7 unknown, the task's host alone (under ``--host-status``; else 4).
"""

import json
import os
import shlex
from datetime import datetime, timezone
from typing import Any, cast

from ludics import cli, proc
from ludics.fleetworker.board import forget_row
from ludics.fleetworker.boardstore import NO_BOARD_EXIT
from ludics.fleetworker.config import Config
from ludics.fleetworker.execution import listing, records_of
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import LEASE_LOST_STATUS, anchor_gate, mutation_failure_status
from ludics.fleetworker.takeover import board_status, row_of
from ludics.fleetworker.sshlog import refusal_note
from ludics.fleetworker.transport import prelude, run, run_on, substitution
from ludics.fleetworker.wave import USAGE, Profile, Wave, load_wave
from ludics.fleetworker.wavebrief import write_atomically
from ludics.fleetworker.wavelaunch import STATE, WORKTREE_STATE, Record, record_of
from ludics.fleetworker.waveprep import READY, TASK, Stop, parse_reassignment, reassignment_of, reassignment_row, task_lock

KEEP_PREP = 5  # a clean checkout the launch can reuse but a move must not abandon
HOST_UNREAD = 7  # every shared read answered and the task's host did not (6 is lease.LEASE_LOST_STATUS)
HOST_READ_LINE = "WAVE UNPREP HOST READ "  # then the task: under HOST_STATUS_ARG, whatever the exit after it
HOST_STATUS_ARG = "--host-status"  # the caller reads HOST_UNREAD; without it that is exit 4
FENCE = "unprepare"  # this verb's own step: a manifest that ends with it is no prep's ready one
EXACT = ("manifest", READY, FENCE)  # the CLI prep steps (waveprep.write) a step may be, whole
PREFIXES = ("scratch ", "standing payload ", "brief ", "board row ")  # ...or by its first words
LAUNCH_TURN = -1  # wavedrive.LAUNCH (which imports this module), the ledger's turn for a queued task's launch


def legacy_reassignment(wave: Wave, record: Record, approved_reason: str) -> dict[str, str]:
    """An explicit queue approval can be checked against a prep predating the manifest field."""
    profile = Profile(record.transport, record.kind, record.model, record.effort)
    source = "" if record.issue_ref else f"{wave.issue_repository}#{record.number}"
    return reassignment_of(record.wave, approved_reason, record.issue_ref, source, profile, record.host)


def read(path: str, wave: Wave, task: str) -> tuple[dict[str, Any], Record, list[str]] | None:
    """The manifest, its record and its steps (WHAT IT REFUSES), or None when there is none."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: the prep manifest {shlex.quote(path)} cannot be read ({exc}); nothing removed") from None
    manifest = cast(dict[str, Any], data) if isinstance(data, dict) else {}
    record = record_of(manifest.get("launch"))
    steps: Any = manifest.get("done")
    standing: Any = manifest.get("standing")
    if (record is None or manifest.get("task") != task or not isinstance(steps, list)
            or not all(isinstance(step, str) for step in cast(list[Any], steps)) or not isinstance(standing, list)):
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(path)} is no manifest wave prep wrote for {task}; nothing removed")
    done = cast(list[str], steps)
    if record.transport != "cli":
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: a {record.transport} task: its prep took a worktree, a branch and standing"
                      " reservations the registry never forgets, and its worker is spawned outside wave launch, so nothing"
                      " proves none started; reconcile it by hand from its WAVE PREP MADE lines and prepare it again under a"
                      " new task id; nothing removed")
    if record.wave != wave.wave or manifest.get("wave") != wave.wave:
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(path)} was prepared for wave {record.wave}, and the wave file"
                      f" names {wave.wave}; nothing removed")
    if any(step.startswith("launched ") for step in done):
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(path)} records a launch; its worker is the coordinator's to"
                      " close; nothing removed")
    unknown = [step for step in done if step not in EXACT and not step.startswith(PREFIXES)]
    if unknown:
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(path)} records a step no CLI prep writes ({unknown[0][:200]!r});"
                      " nothing removed")
    if [str(s) for s in cast(list[Any], standing)] != [record.standing, *(leg.standing for leg in record.legs)]:
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(path)}'s standing ids are not its launch record's; nothing removed")
    return manifest, record, done


def files_of(wave: Wave, task: str, record: Record) -> list[tuple[str, str, str]]:
    """Prep's files for the task (waveprep.artifacts), named from the manifest's legs, each with the
    key and value that make a payload or the assign base this prep's (the brief's name is the task's
    alone; a reserve name is not: ``t42-gpu.json`` is task t42's leg payload and task t42-gpu's own)."""
    reserve = os.path.join(wave.directory, "reserve")
    return [(os.path.join(reserve, f"{task}.json"), "request_id", record.standing),
            *((os.path.join(reserve, f"{task}-{leg.suffix}.json"), "request_id", leg.standing) for leg in record.legs),
            (os.path.join(reserve, f"{task}-base.json"), "worker", record.worker),
            (os.path.join(wave.directory, "briefs", f"brief-{task}.md"), "", "")]


def check_ledger(wave: Wave, task: str) -> None:
    last: dict[str, Any] | None = None
    try:
        with open(os.path.join(wave.directory, "logs", "drive.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    entry: Any = json.loads(line)
                except ValueError:
                    continue  # a torn last line, as the driver reads it
                if isinstance(entry, dict) and cast(dict[str, Any], entry).get("task") == task \
                        and cast(dict[str, Any], entry).get("turn") == LAUNCH_TURN:
                    last = cast(dict[str, Any], entry)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: the driver's ledger cannot be read ({exc.strerror}); nothing removed") from None
    if last is not None and last.get("holds"):
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: the driver's last launch line for the task ({last.get('status')}) holds a"
                      f" slot on {last.get('holds')}: a launch that may have started a worker; read its status there; nothing removed")


def check_registry(cfg: Config, task: str, standing: list[str]) -> None:
    listed = listing(cfg)
    records = records_of(listed.out) if listed.rc == 0 else None
    if records is None:
        raise Stop(4, f"WAVE UNPREP UNKNOWN {task}: the anchor's registry could not be read; nothing removed")
    wanted = {s.lower() for s in standing}
    for r in records:
        if str(r.get("request_id")).lower() in wanted:
            raise Stop(1, f"WAVE UNPREP REFUSED {task}: the registry holds {r.get('request_id')} ({r.get('state')}): a launch"
                          " reserved it, and the registry never runs an id twice; prepare the task again under a new task id;"
                          " nothing removed")


def check_row(cfg: Config, wave: Wave, task: str, record: Record) -> None:
    doc = board_status(cfg, wave.wave)
    if doc == 4:
        raise Stop(4, f"WAVE UNPREP UNKNOWN {task}: the board of {wave.wave} could not be read; nothing removed")
    if isinstance(doc, int):
        if doc == NO_BOARD_EXIT:
            return
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: the board of {wave.wave} could not be read (above); nothing removed")
    row = row_of(doc, task)
    fields: Any = row.get("fields") if row is not None else None
    if row is None:
        return
    got = cast(dict[str, Any], fields) if isinstance(fields, dict) else {}
    if (got.get("state"), got.get("worker"), got.get("branch")) != ("pending", record.worker, record.branch):
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: the board's row for {task} is state={got.get('state')!r}"
                      f" worker={got.get('worker')!r} branch={got.get('branch')!r}, not this prep's pending row of"
                      f" {record.worker} on {record.branch}; nothing removed")


def check_origin(wave: Wave, task: str, record: Record) -> None:
    remote = proc.run_tool("git", ["-C", wave.checkout, "ls-remote", "--heads", "origin", f"refs/heads/{record.branch}"], timeout=60)
    if remote.rc != 0:
        raise Stop(4, f"WAVE UNPREP UNKNOWN {task}: origin's branches could not be read ({remote.stderr.strip()[-200:]}); nothing removed")
    if remote.stdout.strip():
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: branch {record.branch} exists on origin (a worker pushed); nothing removed")


def check_worktree(cfg: Config, task: str, record: Record, *, moving: bool, ready: bool) -> str:
    seen = run_on(cfg, record.host, prelude(cfg, record.host) + WORKTREE_STATE, [record.worktree], capture=True)
    said = substitution(seen.out).splitlines()[-1] if seen.out.strip() else ""
    if moving and record.remote and seen.unreachable and not seen.unresolved:
        return f"{record.host} did not answer; inspect {shlex.quote(record.worktree)} there for a worktree left before reservation"
    state = STATE.fullmatch(said)
    if seen.unreachable or seen.rc != 0 or not (said == "worktree=absent" or state):
        raise Stop(HOST_UNREAD, f"WAVE UNPREP UNKNOWN {task}: the worktree path {shlex.quote(record.worktree)} on {record.host} could not be"
                      f" read (exit {seen.rc}); nothing removed{refusal_note(seen)}")
    if said != "worktree=absent":
        if moving and ready and state and state.groups() == (record.base, "0"):
            raise Stop(KEEP_PREP, f"WAVE UNPREP REFUSED {task}: {shlex.quote(record.worktree)} exists on {record.host}"
                       " clean at the prepared base; nothing removed")
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(record.worktree)} exists on {record.host} ({said}): prep makes no"
                      " worktree for a CLI task, so a launch began; read status there; nothing removed")
    return ""


def check_files(task: str, files: list[tuple[str, str, str]]) -> None:
    for path, key, value in files:
        if not os.path.lexists(path):
            continue
        if os.path.islink(path) or not os.path.isfile(path):
            raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(path)} is no regular file, and prep writes one there; nothing removed")
        if not key:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data: Any = json.load(f)
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or cast(dict[str, Any], data).get(key) != value:
            raise Stop(1, f"WAVE UNPREP REFUSED {task}: {shlex.quote(path)} does not name {key} {value}, as this prep's does: another"
                          " task's file of the same name (a task id that ends in a leg's suffix or in -base); nothing removed")


def unprepared(cfg: Config, wave: Wave, task: str, approval: dict[str, str] | None = None, *,
               away: str | None = None, host_status: bool = False) -> int:
    gated = anchor_gate(cfg, "WAVE UNPREP", task, False, repo=wave.repository)
    if gated != 0:
        return gated
    path = os.path.join(wave.directory, "prep", f"{task}.json")
    read_back = read(path, wave, task)
    if read_back is None:
        cli.say(f"WAVE UNPREP {task}: nothing recorded to undo (no prep manifest {shlex.quote(path)})")
        return 0
    manifest, record, done = read_back
    if away is not None and (away != record.host or "reassignment" in manifest or
                             (done[-1:] != [READY] and not (done[-1:] == [FENCE] and manifest.get("moving_from") == away))):
        raise Stop(1, f"WAVE UNPREP REFUSED {task}: no movable prep on {shlex.quote(away)}; nothing removed")
    if approval is not None:
        legacy = "reassignment" not in manifest
        saved = legacy_reassignment(wave, record, approval["reason"]) if legacy else manifest["reassignment"]
        if saved != approval:
            raise Stop(1, f"WAVE UNPREP REFUSED {shlex.quote(task)}: the stored reassignment approval changed. Nothing removed.")
    files = files_of(wave, task, record)
    check_ledger(wave, task)
    check_registry(cfg, task, [record.standing, *(leg.standing for leg in record.legs)])
    check_row(cfg, wave, task, record)
    check_origin(wave, task, record)
    unchecked = check_worktree(cfg, task, record, moving=away is not None, ready=done[-1:] == [READY])
    if host_status and not unchecked:
        cli.say(HOST_READ_LINE + task)
    check_files(task, files)
    removed: list[str] = []
    notes: list[str] = []

    def failed(step: str, why: str, rc: int = 1) -> int:
        cli.say(f"WAVE UNPREP {'UNKNOWN' if rc == 4 else 'FAILED'} {task} at {step}: {why}")
        for what in removed:
            cli.say(f"WAVE UNPREP REMOVED {task}: {what}")
        cli.say(f"WAVE UNPREP {task}: a re-run goes on from here (the manifest {shlex.quote(path)} ends with {FENCE!r})"
                if done[-1:] == [FENCE] else f"WAVE UNPREP {task}: nothing removed")
        return rc

    if done[-1:] != [FENCE] or (approval is not None and "reassignment" not in manifest):
        fenced_steps = done if done[-1:] == [FENCE] else [*done, FENCE]
        if away is not None:
            manifest["moving_from"] = away
        if approval is not None:
            manifest["reassignment"] = approval
        try:
            write_atomically(path, json.dumps({**manifest, "done": fenced_steps}, indent=1) + "\n")
        except OSError as exc:
            return failed("fence", f"cannot write {shlex.quote(path)} ({exc.strerror})")
        done = fenced_steps
    expected = {"branch": record.branch, **reassignment_row(approval)} if approval is not None else None
    if away is not None:
        expected = {"branch": record.branch, "agent_host": away, "transport": "cli", "reassignment_reason": ""}
    rc = forget_row(cfg, wave.wave, task, record.worker, expected=expected)
    if rc != 0:
        return failed("row", f"the row's removal exited {rc} (above)", mutation_failure_status(rc))
    removed.append(f"the board row {wave.wave} {task}, if it was there")
    if not record.remote:
        for directory in (os.path.join(record.scratch, "runs"), record.scratch):
            try:
                os.rmdir(directory)
                removed.append(f"the empty directory {shlex.quote(directory)}")
            except FileNotFoundError:
                pass
            except OSError as exc:
                notes.append(f"{shlex.quote(directory)} is left ({exc.strerror}); prep takes it as it is")
                break
    for item, _, _ in files:
        try:
            os.remove(item)
            removed.append(shlex.quote(item))
        except FileNotFoundError:
            pass
        except OSError as exc:
            return failed("files", f"cannot remove {shlex.quote(item)} ({exc.strerror})")
    logged = run(cfg.shim_command("board", "log", wave.wave, f"{task} unprepared: its prep at {record.base[:12]} taken back"
                  " (wave unprep), to be prepared again under its own id"), stdout_to_stderr=True).rc
    if logged == LEASE_LOST_STATUS:
        return failed("log", f"board log exited {logged} (above)", logged)
    if logged != 0:
        notes.append(f"the board log line is not confirmed written (board log exit {logged})")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tomb = os.path.join(wave.directory, "prep", f"{task}.unprepared-{stamp}.json")
    try:
        os.replace(path, tomb)
    except OSError as exc:
        return failed("manifest", f"cannot rename {shlex.quote(path)} to {shlex.quote(tomb)} ({exc.strerror})")
    for note in notes:
        cli.say(f"WAVE UNPREP NOTE {task}: {note}")
    cli.say(f"WAVE UNPREP {task}: unprepared: {len(removed)} piece(s) removed, the manifest kept as {shlex.quote(tomb)};"
            + (f" {unchecked}" if unchecked else " wave prep it again under its own id"))
    return 0


def cmd_unprep(cfg: Config, args: list[str]) -> int:
    host_status = args[2:3] == [HOST_STATUS_ARG]
    if host_status:
        args = [*args[:2], *args[3:]]
    bound = len(args) == 4 and args[2] == "--reassignment-approval"
    moving = len(args) == 4 and args[2] == "--host-away"
    if (len(args) != 2 and not (bound or moving)) or args[0].startswith("--") or args[1].startswith("--"):
        die(f"wave unprep: name the wave file and the task; usage: {USAGE}")
    if not TASK.fullmatch(args[1]):
        die(f"wave unprep: task {args[1]!r} does not match {TASK.pattern}")
    wave = load_wave(args[0], "unprep")
    approval = parse_reassignment(args[3]) if bound else None
    try:
        with task_lock(wave.directory, args[1], "WAVE UNPREP"):
            return unprepared(cfg, wave, args[1], approval, away=args[3] if moving else None,
                              host_status=host_status)
    except Stop as stop:
        cli.say(stop.line)
        return 4 if stop.rc == HOST_UNREAD and not host_status else stop.rc

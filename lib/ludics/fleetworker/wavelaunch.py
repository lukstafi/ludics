"""``wave launch``: start prepared CLI workers (the second half of what each wave's ``next.sh`` did).

    wave launch <wave.json> <task> [--plan-only] [--status <file>] [--launch-id <id>]
    wave launch <wave.json> <task> <task>... [--plan-only]

``wave prep`` prepares a CLI task and makes nothing on its box (waveprep.py's A CLI TASK): the
worktree and the standing reservation are ``fleet-worker.sh launch --standing``'s to make, in one
fenced step. This verb is that step and what the coordinator typed around it: the scratch directory
on the box, the launch, the standing reservations on the task's GPU home boxes, and the row.

THE MANIFEST IS THE TASK. Everything this verb does comes from the ``launch`` record prep wrote in
``<wave dir>/prep/<task>.json``: the wave's name and repository, the base branch, the worker's
kind, model, effort, host and the host's clone, its name, branch, base, worktree and scratch, its
issue and allowed rivals, its standing id, and each leg's box, far-side worktree and standing id.
The wave file is read for two things only: where the wave directory is, and that it still names
the wave the manifest was prepared for. Nothing else of it is read again, so a profile, a host or
a leg edited after the prep cannot make this verb launch one thing and reserve or record another:
it launches what the brief, the payloads and the row were written for. A wave file changed on
purpose for a prepared task, or a base the branch has moved past, means un-preparing it (``wave
unprep``, waveunprep.py) and preparing it again under its own id.

THE TASK LOCK (waveprep.py): the verb holds the task's ``prep/<task>.lock`` throughout, so no
``wave prep`` or ``wave unprep`` of the task runs meanwhile; a held lock refuses, nothing launched.

WHAT IT DOES, in this order:

1. The manifest. None, one with no ``launch`` record (a prep older than this verb), one whose
   record is no CLI worker's (a native worker is spawned by its coordinator's runtime), one whose
   last step is not prep's ``ready`` (a prep that failed part-way left a brief with no assign base
   or no row), one that records a launch already, one prepared for another wave than the wave file
   names, one with no base branch (prep found no ``vars.MAIN``), or, with ``--plan-only``, one
   prepared without ``--plan-gate`` (PLAN ONLY) refuses.
2. The rival PRs, read again as prep read them (a queued task can wait hours for its launch).
3. The worktree path on the worker's host (``WORKTREE_STATE``): nothing there, or a clean worktree
   whose HEAD is prep's base (an earlier launch that made it and started nothing: the retry). Any
   other thing at the path refuses: ``launch`` reuses a worktree on the right branch whatever its
   HEAD or edits, and the brief and the reservation speak of prep's base. Then the scratch
   ``runs/`` directory there.
4. ``fleet-worker.sh launch <host> <worker> --target-repo <repository> --kind <kind> --brief <brief>
   --repo <the host's clone> --branch <branch> --base <prep's base SHA> --base-branch <MAIN>
   --standing <reserve/<task>.json> -- <the model and effort>``. Its own gates are the launch's:
   the lease and the halt, the box's preflight, the base gate. A triage owner's record (waveprep.py's
   THE TRIAGE OWNER) adds ``--force --allow-red-base <its reason> --triage-halt <its halt>``: a halt
   is admitted only when it is the one the owner was appointed under, and a red base only while
   that halt stands. Its output is printed whole; a
   nonzero exit stops here and is passed through except for exit 2 (THE STATUS below).
5. Each leg's standing reservation (``execution run`` of the payload prep wrote), on the far-side
   worktree a leg will make.
6. The row: ``worktree`` (the path launch made, read from its structured result), ``state=launched``,
   ``standing`` naming what was reserved, and its ``placements`` (boardstore's THE PLACEMENTS): the
   worker's own host/worktree plus each reserved leg UNIONED into what the row holds, every path
   exactly as recorded (a blank, a tab, a newline included: ludics#1558). A union, and no
   ``exec_hosts`` write, so a checkout ``execution assign`` recorded between prep and launch, and
   its host, stay; a pre-#1558 ``farside`` text stays too, for its explicit repair. Prep held each
   proposed leg UNCONFIRMED (boardstore's header); this write releases exactly the reserved legs
   (``confirmed_placements``). A leg not reserved, a row write that failed and a lost lease that
   skipped it all leave the hold: farside-close keeps the row until the coordinator reconciles it
   against the registry with ``replace_placements``. The worker path
   is read from the JSON result; its host is the prepared host passed to launch.
7. The manifest records the launch.

THE RECOVERY BOUNDARY. JSON strings preserve paths including whitespace and Unicode separators.
Only the caller-named JSON result file is read for the worker path;
stdout (including legacy LAUNCHED lines) is never a fallback. The result must name the prepared
host and worker and an absolute worktree. Missing or malformed results return UNKNOWN before
publishing cleanup targets. The result proves startup, not worker readiness.
A launch refused before it started anything (exit 1 from step 4: a gate, a
red base, a preflight) left nothing, and a re-run is the retry. ``LAUNCH UNKNOWN`` (exit 4) may have
started the worker: read ``status`` and ``execution list`` before anything else, as launch's line
says. Past step 4 the worker runs, so nothing after it stops the verb: a leg that could not be
reserved and a row that could not be set are each a ``WAVE LAUNCH NOTE`` line, and the exit is 3,
launched with something to reconcile. A driver's lost lease (exit 6) ends further anchor writes,
but a worker already started still gets its local manifest record. The manifest's record is what refuses a second launch; a
launch that ran and whose record was not written (a crash between steps 4 and 7) is refused by
step 3, on the worktree it left, or by ``launch`` itself, on the worker's record on its box.

THE STATUS (ludics#1290). ``--status <file>`` writes one JSON object atomically on every non-usage
exit (never on usage exit 2): ``{"exit", "wave", "task", "host", "launch_id", "outcome"}``, where
``launch_id`` is the caller-supplied ``--launch-id <id>`` (validated against ``boardstore.LAUNCH_ID``,
shared with ``board spawned``; ``""`` when omitted) and ``outcome`` is one of ``workers.LAUNCH_OUTCOMES``.
Step 4 passes its own fresh ``--status`` file to ``launch`` and propagates ``launch``'s outcome only
when that file passes ``workers.read_launch_status`` (matching exit, host and worker); any missing,
malformed or mismatched child status fails closed to ``uncertain``, never inferred from stdout/stderr
prose. A far-side preparation can exit 2. Validate against that child exit before translating it
to 1 for ``pre-start`` or ``not-started``, otherwise 4 (a contradictory ``started`` is ``uncertain``).
Only this verb's own usage errors return 2 on the single-task path.
Steps 1-3 write ``pre-start``; steps 5-7 (after worker startup) always write ``started``,
including on a post-start lease loss (exit 6). A write failure prints a ``WAVE LAUNCH STATUS NOTE``
on stderr and leaves the exit status unchanged. A running driver can be older than this file (ludics#2032):
it ignores a field it does not know, so a new fact gets a new field and none of these changes its meaning.
``codex_login`` is such a field: ``launch``'s own, copied from a status that read (ludics#2446).
The file is under THE OUTPUT RULE (outputs.py), read
against what this verb reads or keeps: the wave file, the task's manifest, lock and brief, and any place in
``reserve/``, since only the manifest, read under the lock, names the legs' payloads there.

THE BATCH (ludics#1690). Several tasks launch through ONE ``launch --batch`` (workers.py's THE
BATCH): one base-gate read, one initial lease-and-halt read, and one preflight per distinct box and
probe configuration (``workers.preflight_key``: a Claude and a Codex worker on one box, or two Codex
workers with different model or effort, are two) for all of them, where one call per task paid
each per worker. Each launch still fences the lease and halt again before it writes. In this order:
  a. Every task's lock, in the order named; any held lock refuses the call.
  b. Every manifest (step 1), then the batch's own refusals from the records alone: a triage
     owner launches alone (``launch --batch`` admits no ``--force``), and the tasks share the
     repository, the base branch and prep's base SHA (one verdict judges one tip).
  c. Every task's steps 2 and 3.
  d. One ``launch --batch <file>`` whose entries are step 4's arguments, each with its own fresh
     ``--status`` and ``--result-file``. Every task's evidence is read before any task's steps
     5-7. Its own status, read fail-closed at the exit it records (``child_status``), decides it:
     ``started`` at exit 0 runs its steps 5-7 off its result file; any other status is that
     task's exit and outcome, its manifest left at ``ready``; a status pairing ``started`` with a
     nonzero exit, or exit 0 with another outcome, is ``WAVE LAUNCH UNKNOWN``, exit 4. With no
     readable status, a valid result file proves the start (launch writes it only then); with
     neither, after a batch that did not exit 0, the task is ``WAVE LAUNCH UNKNOWN``, exit 4. The
     batch's own exit is never read as its usage refusal: a launch's exit 2 (a far-side
     preparation's) is the batch's exit too, and a status write can fail. A lease any launch
     reports lost (exit 6), or the batch's exit 6, fences every task's anchor writes.
A refusal in a-c, or a batch the gate refused (every launch ``pre-start``), started nothing and
leaves every manifest at ``ready``: a re-run is the retry. A lease lost in the batch or in one
task's steps 5-7 ends the anchor writes of every task after it (each still records its launch in
its manifest). The
last line is ``WAVE LAUNCH BATCH <tasks>: <n> of <N> launched through one launch --batch; <task>
exit <rc> (<outcome>)...``, or ``WAVE LAUNCH BATCH REFUSED <tasks>: nothing launched (exit <n>)``
for a refusal in a-c. ``--status`` and ``--launch-id`` are one task's (the driver's) and a usage
error with several. Exit: 4 when any task's outcome is ``uncertain``; else 6 when any lost the
lease; else the first task's nonzero exit; else 0.
The driver (wavedrive.py) still launches one task a call, several a tick (its THE FILL): it writes
each launch's ``launching`` hold and ``--launch-id`` before the call, and retries or unprepares each
task on its own refusal, which a batch's one refusal for all would merge.

PLAN ONLY (ludics#2040). ``--plan-only`` passes ``launch --plan-only`` (workers.py's PLAN ONLY) for every
task named, so a prepared plan-first task starts while the base gate is closed. It refuses a task whose
manifest does not say ``"plan_gate": true`` (waveprep.py's THE PLAN GATE, ludics#2109): that brief has no
part telling the worker to wait for GO, so it would implement on a base whose gate nobody read. For a task
prepared with that part, started with this option or without it, step 6's write
also sets ``plan_gate=waiting`` on the row: the coordinator sets ``plan_gate=go`` once it has sent
``GO_IMPLEMENT``, and wavedrive.py's A PLAN GATE says what the driver does until then. Everything else
is an ordinary launch's, a halt's refusal included. A triage owner is refused with it (it acts
now), and a batch may span prep bases, since no verdict judges one tip for it. BOUNDARY: the manifest
is read and the brief is not, so a brief edited after its prep is the coordinator's to see to; the
driver never passes this option.

Exit: 0 launched; 1 refused; 2 usage; 3 launched, with a NOTE to reconcile; 4 unknown; 6 lease lost (under ``--lease-status``).
"""

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from ludics import cli
from ludics.fleetworker.board import placements_field
from ludics.fleetworker.boardstore import LAUNCH_ID
from ludics.fleetworker.config import Config
from ludics.fleetworker.farside import WHOLE_STATUS
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import LEASE_LOST_STATUS
from ludics.fleetworker.outputs import resolve_outputs
from ludics.fleetworker.sshlog import refusal_note
from ludics.fleetworker.transport import prelude, run, run_on, substitution
from ludics.fleetworker.wave import TASK, USAGE, Wave, load_wave
from ludics.fleetworker.wavebrief import write_atomically
from ludics.fleetworker.waveprep import READY, Rivalry, Stop, check_rivals, task_lock
from ludics.fleetworker.workers import LAUNCH_OUTCOMES, read_launch_status, read_status_file, write_status_file

# Far side of step 3's read, after the prelude. Arg: the worktree path. Prints `worktree=absent`, or
# `worktree=<HEAD or unreadable> dirty=<count of git status --porcelain entries, or unreadable>`: a count git
# did not read whole is unreadable (WHOLE_STATUS), so a launch never reuses such a tree as a clean one.
WORKTREE_STATE = WHOLE_STATUS + r"""wt="$1"
if [ ! -e "$wt" ] && [ ! -L "$wt" ]; then printf 'worktree=absent\n'; exit 0; fi
head=$(git -C "$wt" rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null) || head=unreadable
if left=$(whole_status --no-optional-locks -C "$wt" status --porcelain 2>/dev/null); then dirty=$(printf '%s' "$left" | grep -c '')
else dirty=unreadable; fi
printf 'worktree=%s dirty=%s\n' "$head" "$dirty"
"""
STATE = re.compile(r"worktree=(\S+) dirty=(\S+)")
MKDIR = 'mkdir -p -- "$1"\n'
TEXTS = ("wave", "repository", "main", "transport", "kind", "model", "effort", "host", "host_checkout", "scratch", "worker",
         "branch", "base", "worktree", "number", "issue_ref", "standing")
LEG_TEXTS = ("box", "suffix", "worktree", "standing")
PLAN_GATE_WAITING = "waiting"  # the row's ``plan_gate`` until the coordinator's GO (PLAN ONLY, the header)
TRIAGE = ("triage", "triage_halt")  # a triage owner's pair (waveprep.py's THE TRIAGE OWNER), both or neither


@dataclass(frozen=True)
class Leg:
    box: str
    suffix: str
    worktree: str
    standing: str


@dataclass(frozen=True)
class Record:
    """THE MANIFEST IS THE TASK (the header): prep's ``launch`` record, read fail-closed."""
    wave: str
    repository: str
    main: str
    transport: str
    kind: str
    model: str
    effort: str
    host: str
    host_checkout: str
    scratch: str
    worker: str
    branch: str
    base: str
    worktree: str
    number: str
    issue_ref: str
    standing: str
    remote: bool
    allow_rival: frozenset[str]
    legs: tuple[Leg, ...]
    triage: str = ""  # waveprep.py's THE TRIAGE OWNER: the reason, "" for every other task
    triage_halt: str = ""  # and the halt's generation it was appointed under


def record_of(raw: Any) -> Record | None:
    """The record, or None when it is not the shape prep writes: every text a string, ``remote`` a
    boolean, ``allow_rival`` a list of strings, each leg its four texts, and a triage owner's ``triage``
    and ``triage_halt`` (both nonempty strings, or neither). A key it does not know, there or in a leg, is
    ignored (ludics#2032): prep can be newer than a running driver, which reads the record for its host and base."""
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, Any], raw)
    legs: Any = data.get("legs")
    rivals: Any = data.get("allow_rival")
    triage = {key: data[key] for key in TRIAGE if key in data}
    if triage and (set(triage) != set(TRIAGE) or not all(isinstance(v, str) and v.strip() for v in triage.values())):
        return None
    if not data.keys() >= {*TEXTS, "remote", "allow_rival", "legs"} or not all(isinstance(data[key], str) for key in TEXTS):
        return None
    if not isinstance(data["remote"], bool) or not isinstance(legs, list) or not isinstance(rivals, list):
        return None
    if not all(isinstance(pr, str) for pr in cast(list[Any], rivals)):
        return None
    made: list[Leg] = []
    for entry in cast(list[Any], legs):
        if not isinstance(entry, dict) or not cast(dict[str, Any], entry).keys() >= set(LEG_TEXTS):
            return None
        leg = cast(dict[str, Any], entry)
        if not all(isinstance(leg[key], str) and leg[key] for key in LEG_TEXTS):
            return None
        made.append(Leg(*(leg[key] for key in LEG_TEXTS)))
    texts = {key: cast(str, data[key]) for key in TEXTS}
    return Record(**texts, remote=data["remote"], allow_rival=frozenset(cast(list[str], rivals)), legs=tuple(made),
                  **cast(dict[str, str], triage))


def triage_args(record: Record) -> list[str]:
    """waveprep.py's THE TRIAGE OWNER at the launch: the halt gates pinned to the generation the owner
    was appointed under, and the red base admitted for prep's reason while that halt stands
    (workers.py's --triage-halt)."""
    if not record.triage:
        return []
    return ["--force", "--allow-red-base", record.triage, "--triage-halt", record.triage_halt]


def cli_args(record: Record) -> list[str]:
    """The model and effort as the worker's CLI takes them (``launch`` keeps them for every resume)."""
    if record.kind == "codex":
        return [*(["-m", record.model] if record.model else []),
                *(["-c", f"model_reasoning_effort={record.effort}"] if record.effort else [])]
    return [*(["--model", record.model] if record.model else []), *(["--effort", record.effort] if record.effort else [])]


def read_manifest(path: str, task: str) -> tuple[dict[str, Any], Record, list[str]]:
    """Step 1's read: the manifest, its launch record and its steps, or Stop."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except FileNotFoundError:
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: no prep manifest {path}: wave prep the task first") from None
    except (OSError, ValueError) as exc:
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: the prep manifest {path} cannot be read ({exc})") from None
    manifest = cast(dict[str, Any], data) if isinstance(data, dict) else {}
    steps: Any = manifest.get("done")
    record = record_of(manifest.get("launch"))
    if record is None or not isinstance(steps, list):
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: {path} holds no launch record wave prep wrote; prepare the task again")
    return manifest, record, [str(step) for step in cast(list[Any], steps)]


def write_wave_launch_status(path: str, rc: int, wave_name: str, task: str, host: str, launch_id: str, outcome: str,
                             codex_login: str = "") -> None:
    """THE STATUS (the header): replaced whole; a write failure is a NOTE and never changes the exit."""
    write_status_file(
        path,
        {"exit": rc, "wave": wave_name, "task": task, "host": host, "launch_id": launch_id, "outcome": outcome,
         **({"codex_login": codex_login} if codex_login else {})},
        f"WAVE LAUNCH STATUS NOTE {task}",
    )


def read_wave_launch_status(path: str, rc: int, wave_name: str, task: str, host: str, launch_id: str) -> dict[str, Any] | None:
    """Read ``wave launch --status`` (``read_status_file``): matching exit/wave/task/host/launch_id, known outcome."""
    return read_status_file(
        path,
        {"exit": rc, "wave": wave_name, "task": task, "host": host, "launch_id": launch_id},
        LAUNCH_OUTCOMES,
    )


def launched(cfg: Config, path: str, task: str, *, status_file: str = "", launch_id: str = "", plan_only: bool = False) -> int:
    wave = load_wave(path, "launch")
    manifest_path = os.path.join(wave.directory, "prep", f"{task}.json")
    lock_path = os.path.join(wave.directory, "prep", f"{task}.lock")
    [status_file] = resolve_outputs("wave launch", [("--status", status_file)],
                                    (wave.path, manifest_path, lock_path, brief_path(wave, task)),
                                    trees=(os.path.join(wave.directory, "reserve"),))
    status_host = [""]
    codex_login = [""]

    def finish(rc: int, outcome: str, host: str = "") -> int:
        if status_file:
            write_wave_launch_status(status_file, rc, wave.wave, task, host or status_host[0], launch_id, outcome, codex_login[0])
        return rc

    try:
        with task_lock(wave.directory, task, "WAVE LAUNCH"):
            return launched_locked(cfg, wave, path, task, finish, status_host, codex_login, plan_only)
    except Stop as stop:
        cli.say(stop.line)
        return finish(stop.rc, "pre-start")


@dataclass(frozen=True)
class Task:
    """A prepared task as step 1 read it: its manifest, the launch record and the steps done."""
    name: str
    manifest_path: str
    manifest: dict[str, Any]
    record: Record
    done: list[str]
    plan_gate: bool  # its brief has the plan gate's part (waveprep.py's THE PLAN GATE)


def read_task(wave: Wave, path: str, task: str, status_host: list[str], plan_only: bool) -> Task:
    """Step 1: the manifest and its launch record, or Stop (``status_host`` learns the host first)."""
    manifest_path = os.path.join(wave.directory, "prep", f"{task}.json")
    manifest, record, done = read_manifest(manifest_path, task)
    status_host[0] = record.host
    if record.transport != "cli":
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: a {record.transport} worker is spawned by its coordinator's runtime;"
                      " wave launch starts CLI workers")
    if any(step.startswith("launched ") for step in done):
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: {manifest_path} records a launch already")
    if not done or done[-1] != READY:
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: its prep did not finish ({manifest_path} ends at"
                      f" {done[-1] if done else 'nothing'!r}, not {READY!r}): reconcile what that prep made, and prepare the task again")
    if record.wave != wave.wave:
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: {manifest_path} was prepared for wave {record.wave}, and {path} names"
                      f" {wave.wave}; its reservations and row are {record.wave}'s")
    if not record.main:
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: its prep recorded no base branch (the wave file had no vars.MAIN then),"
                      " which launch reads CI for; add it and prepare the task again")
    if plan_only and record.triage:
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: a triage owner acts now, on a red base its record admits: launch it"
                      " without --plan-only; nothing launched")
    plan_gate = manifest.get("plan_gate") is True
    if plan_only and not plan_gate:
        raise Stop(1, f"WAVE LAUNCH REFUSED {task}: --plan-only, and {manifest_path} records no plan gate: nothing in its brief tells"
                      " the worker to wait for GO. Un-prepare the task (wave unprep) and prepare it again with wave prep"
                      " --plan-gate; nothing launched")
    return Task(task, manifest_path, manifest, record, done, plan_gate)


def ready_place(cfg: Config, task: Task) -> None:
    """Steps 2 and 3: the rivals read again, the worktree path on the host, the scratch ``runs/``; or Stop."""
    name, record = task.name, task.record
    check_rivals(cfg, Rivalry(name, "WAVE LAUNCH", record.repository, record.branch, record.number, record.issue_ref, record.allow_rival))
    seen = run_on(cfg, record.host, prelude(cfg, record.host) + WORKTREE_STATE, [record.worktree], capture=True)
    said_state = substitution(seen.out).splitlines()[-1] if seen.out.strip() else ""
    state = STATE.fullmatch(said_state)
    if seen.unreachable or seen.rc != 0 or not (said_state == "worktree=absent" or state):
        raise Stop(4, f"WAVE LAUNCH UNKNOWN {name}: the worktree path {record.worktree} on {record.host} could not be read"
                      f" (exit {seen.rc}); nothing launched{refusal_note(seen)}")
    if state and (state.group(1) != record.base or state.group(2) != "0"):
        raise Stop(1, f"WAVE LAUNCH REFUSED {name}: {record.worktree} exists on {record.host} at {state.group(1)} with"
                      f" {state.group(2)} uncommitted path(s), not a clean worktree at prep's base {record.base}; launch would"
                      " reuse it as it is. Remove it there, or prepare the task again; nothing launched")
    runs = os.path.join(record.scratch, "runs")
    if record.remote:
        made = run_on(cfg, record.host, prelude(cfg, record.host) + MKDIR, [runs], capture=True)
        if made.unreachable or made.rc != 0:
            raise Stop(4 if made.unreachable else 1, f"WAVE LAUNCH {'UNKNOWN' if made.unreachable else 'REFUSED'} {name}:"
                       f" cannot {'confirm' if made.unreachable else 'make'} {runs} on {record.host} (exit {made.rc}); nothing launched{refusal_note(made)}")


def brief_path(wave: Wave, task: str) -> str:
    return os.path.join(wave.directory, "briefs", f"brief-{task}.md")


def launch_words(wave: Wave, task: Task, result_path: str, status_path: str, plan_only: bool) -> list[str]:
    """Step 4's ``launch`` arguments, ``<box> <name> <option>... -- <CLI args>`` (one batch entry as is)."""
    record = task.record
    return [record.host, record.worker, "--target-repo", record.repository, "--kind", record.kind,
            "--brief", brief_path(wave, task.name), "--repo", record.host_checkout,
            "--branch", record.branch, "--base", record.base, "--base-branch", record.main,
            "--standing", os.path.join(wave.directory, "reserve", f"{task.name}.json"), "--result-file", result_path,
            "--status", status_path, *(["--plan-only"] if plan_only else []), *triage_args(record), "--", *cli_args(record)]


def started_worktree(result_path: str, record: Record) -> str | None:
    """THE RECOVERY BOUNDARY: the worker's worktree from launch's structured result, or None."""
    try:
        with open(result_path, encoding="utf-8") as source:
            result = json.load(source)
        if not isinstance(result, dict):
            raise ValueError("result is not an object")
        result = cast(dict[str, Any], result)
        if (result.get("host") != record.host
                or result.get("worker") != record.worker or not isinstance(result.get("session"), str)):
            raise ValueError("result identity differs from prepared launch")
        worktree = result.get("worktree")
        if not isinstance(worktree, str) or not worktree.startswith("/") or "\0" in worktree:
            raise ValueError("result worktree is not an absolute path")
    except (OSError, ValueError):
        return None
    return worktree


def unknown_result(task: Task) -> None:
    cli.say(f"WAVE LAUNCH UNKNOWN {task.name}: missing or invalid structured launch result; read status"
            f" {task.record.host} {task.record.worker} and reconcile before retrying")


def launched_locked(
    cfg: Config,
    wave: Wave,
    path: str,
    task: str,
    finish: Callable[[int, str, str], int],
    status_host: list[str],
    codex_login: list[str],
    plan_only: bool,
) -> int:
    prepared = read_task(wave, path, task, status_host, plan_only)
    record = prepared.record
    ready_place(cfg, prepared)
    with tempfile.TemporaryDirectory(prefix="ludics-launch-") as result_dir:
        result_path = os.path.join(result_dir, "result.json")
        launch_status_path = os.path.join(result_dir, "status.json")
        started = run([*cfg.shim_command(), "launch", *launch_words(wave, prepared, result_path, launch_status_path, plan_only)], capture=True)
        cli.emit(substitution(started.out))
        child = read_launch_status(launch_status_path, started.rc, record.host, record.worker)
        codex_login[0] = str(child.get("codex_login", "")) if child is not None else ""
        if started.rc != 0:
            outcome = str(child["outcome"]) if child is not None else "uncertain"
            if started.rc == 2:
                # The driver can retry exit 1, so require proof that no worker or reservation remains.
                if outcome in ("pre-start", "not-started"):
                    return finish(1, outcome, record.host)
                # The driver quotes the last line, which the child may have called a refusal.
                detail = f"reported {outcome}" if child is not None else "left no readable status"
                cli.say(f"WAVE LAUNCH UNKNOWN {task}: launch exit 2 {detail}; read status"
                        f" {record.host} {record.worker} and execution list before retrying")
                return finish(4, "uncertain" if outcome == "started" else outcome, record.host)
            return finish(started.rc, outcome, record.host)
        worktree = started_worktree(result_path, record)
        if worktree is None:
            unknown_result(prepared)
            return finish(4, "uncertain", record.host)
    rc, _ = after_start(cfg, wave, prepared, worktree, False)
    return finish(rc, "started", record.host)


def after_start(cfg: Config, wave: Wave, prepared: Task, worktree: str, lease_lost: bool) -> tuple[int, bool]:
    """Steps 5-7 for a worker launch started on ``worktree``: its exit (0, 3 or the lost lease's) and
    whether the lease is lost now. A lease lost before (``lease_lost``: an earlier task of the same
    call lost it) makes no anchor write here, and the manifest still records the launch."""
    task, record, manifest, done = prepared.name, prepared.record, prepared.manifest, prepared.done
    command = cfg.shim_command()
    notes: list[str] = []
    reserved: list[Leg] = []
    lost_lease = lease_lost
    for leg in record.legs if not lost_lease else ():
        rc = run([*command, "execution", "run", os.path.join(wave.directory, "reserve", f"{task}-{leg.suffix}.json")],
                 stdout_to_stderr=True).rc
        if rc == 0:
            reserved.append(leg)
        else:
            notes.append(f"the standing leg on {leg.box} is not confirmed reserved (execution run exit {rc})")
            if rc == LEASE_LOST_STATUS:
                lost_lease = True
                break
    # THE PLACEMENTS (boardstore's header): the worker's actual worktree and each reserved leg's,
    # unioned into the row's list (an assignment since prep stays), exactly as recorded. Every pair has the shape already (the result's
    # check above, prep's legs); past step 4 nothing stops the verb, so a refusal is a NOTE all the same.
    # Prep holds each proposed leg UNCONFIRMED (boardstore's header); only this write, recording the
    # leg's successful reservation, releases it. A leg not reserved, or a write that never lands,
    # leaves the hold, and farside-close keeps the row until the coordinator reconciles it.
    confirmed = [(leg.box, leg.worktree) for leg in reserved]
    try:
        placed = [placements_field([(record.host, worktree)]),
                  *([placements_field(confirmed, "confirmed_placements")] if confirmed else [])]
    except ValueError as exc:
        placed = []
        notes.append(f"the row's placements are not recorded ({exc}); reconcile by hand")
    standing = " ".join([record.standing, *(leg.standing for leg in reserved)])
    gate = [f"plan_gate={PLAN_GATE_WAITING}"] if prepared.plan_gate else []
    if lost_lease:
        notes.append(" ".join(["the lease was lost after startup; reconcile the remaining legs and the board row", *gate]))
    else:
        rc = run([*command, "board", "set", record.wave, task, f"worktree={worktree}", "state=launched", f"standing={standing}",
                  *gate, *placed],
                 stdout_to_stderr=True).rc
        if rc != 0:
            notes.append(f"the row is not confirmed set (board set exit {rc}): {' '.join([f'worktree={worktree} state=launched standing={standing}', *gate])}")
        lost_lease = rc == LEASE_LOST_STATUS
    try:
        write_atomically(prepared.manifest_path, json.dumps({**manifest, "worktree": worktree, "done": [*done, f"launched {record.host}/{record.worker}"]},
                                                            indent=1) + "\n")
    except OSError as exc:
        notes.append(f"the manifest does not record the launch ({exc.strerror})")
    for note in notes:
        cli.say(f"WAVE LAUNCH NOTE {task}: {note}")
    cli.say(f"WAVE LAUNCH {task}: launched {record.host}/{record.worker} worktree {worktree} standing {standing}")
    return (LEASE_LOST_STATUS if lost_lease else (3 if notes else 0)), lost_lease


def batch_problem(tasks: list[Task], plan_only: bool) -> Stop | None:
    """THE BATCH's own refusals, from the records alone, before any rival, host or box is asked:
    a triage owner launches alone, and one base-gate verdict judges one repository, base branch
    and prepared base (with no verdict, PLAN ONLY, the bases may differ)."""
    for task in tasks:
        if task.record.triage:
            return Stop(1, f"WAVE LAUNCH REFUSED {task.name}: a triage owner launches alone (launch --batch admits no"
                           " --force): wave launch it by itself; nothing launched")
    one = "takes one repository and base branch" if plan_only else "reads one base gate"
    for what, field in (("repository", "repository"), ("base branch", "main"), *(() if plan_only else (("base", "base"),))):
        values = [str(getattr(task.record, field)) for task in tasks]
        if len(set(values)) > 1:
            return Stop(1, f"WAVE LAUNCH REFUSED {' '.join(task.name for task in tasks)}: one launch --batch {one},"
                           f" and these tasks were prepared on {len(set(values))} {what}s"
                           f" ({', '.join(f'{task.name}={value}' for task, value in zip(tasks, values))}): launch the tasks of each"
                           f" {what} apart; nothing launched")
    return None


def child_status(path: str, record: Record) -> dict[str, Any] | None:
    """A batch launch's own ``--status``, read fail-closed at the exit it records (the batch's exit
    is the batch's, not each launch's)."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except (OSError, ValueError):
        return None
    said = cast(dict[str, Any], data).get("exit") if isinstance(data, dict) else None
    if not isinstance(said, int) or isinstance(said, bool):
        return None
    return read_launch_status(path, said, record.host, record.worker)


def batch_exit(rcs: list[int], outcomes: list[str]) -> int:
    """THE BATCH's exit: 4 when any task's outcome is unknown (its reconciliation comes first); else
    the lost lease's when any task lost it (the caller stops writing); else the first task's
    nonzero exit; else 0."""
    if "uncertain" in outcomes:
        return 4
    if LEASE_LOST_STATUS in rcs:
        return LEASE_LOST_STATUS
    return next((rc for rc in rcs if rc != 0), 0)


def launched_batch(cfg: Config, path: str, names: list[str], plan_only: bool = False) -> int:
    """THE BATCH (the header): every lock, every manifest, every place, then one ``launch --batch``."""
    wave = load_wave(path, "launch")
    label = " ".join(names)
    try:
        with contextlib.ExitStack() as locks:
            for name in names:
                locks.enter_context(task_lock(wave.directory, name, "WAVE LAUNCH"))
            tasks = [read_task(wave, path, name, [""], plan_only) for name in names]
            problem = batch_problem(tasks, plan_only)
            if problem is not None:
                raise problem
            for task in tasks:
                ready_place(cfg, task)
            return launched_batch_locked(cfg, wave, tasks, label, plan_only)
    except Stop as stop:
        cli.say(stop.line)
        cli.say(f"WAVE LAUNCH BATCH REFUSED {label}: nothing launched (exit {stop.rc})")
        return stop.rc


def launched_batch_locked(cfg: Config, wave: Wave, tasks: list[Task], label: str, plan_only: bool) -> int:
    ends: list[tuple[int, str] | None] = []  # each task's (exit, outcome), or None: started, steps 5-7 to run
    worktrees: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ludics-launch-") as result_dir:
        paths = [(os.path.join(result_dir, f"result-{i}.json"), os.path.join(result_dir, f"status-{i}.json"))
                 for i in range(len(tasks))]
        batch = os.path.join(result_dir, "batch.json")
        with open(batch, "w", encoding="utf-8") as f:
            json.dump([launch_words(wave, task, *where, plan_only) for task, where in zip(tasks, paths)], f)
        started = run([*cfg.shim_command(), "launch", "--batch", batch], capture=True)
        cli.emit(substitution(started.out))
        # Every task's evidence is read before any task's steps 5-7, so a lease the batch reports
        # lost (any launch's exit 6, or the batch's) fences the first anchor write as well as the
        # last. The batch's own exit is never read as a usage refusal: a launch's exit 2 (a far-side
        # preparation's) is the batch's too, and a status write can fail; each task is decided by
        # its own evidence, and one with none after a batch that did not exit 0 is unknown.
        lease_lost = started.rc == LEASE_LOST_STATUS
        for task, (result_path, status_path) in zip(tasks, paths):
            record = task.record
            child = child_status(status_path, record)
            worktree = started_worktree(result_path, record)
            if child is not None and child["exit"] == LEASE_LOST_STATUS:
                lease_lost = True
            if child is not None and (child["exit"] == 0) != (child["outcome"] == "started"):
                # launch records ``started`` at exit 0 and only there: any other pairing proves nothing.
                cli.say(f"WAVE LAUNCH UNKNOWN {task.name}: its launch status pairs exit {child['exit']} with"
                        f" {child['outcome']}; read status {record.host} {record.worker} and execution list before retrying")
                end: tuple[int, str] | None = (4, "uncertain")
            elif child is not None and child["outcome"] != "started":
                end = (int(child["exit"]), str(child["outcome"]))
            elif worktree is not None:
                end = None  # its status says started, or its result alone proves the start (written only then)
            elif child is not None or started.rc == 0:
                unknown_result(task)
                end = (4, "uncertain")
            else:
                cli.say(f"WAVE LAUNCH UNKNOWN {task.name}: launch --batch exit {started.rc} left no readable status or"
                        f" result of {record.host}/{record.worker}; read status {record.host} {record.worker} and"
                        " execution list before retrying")
                end = (4, "uncertain")
            ends.append(end)
            worktrees.append(worktree or "")
    rcs: list[int] = []
    outcomes: list[str] = []
    said: list[str] = []
    for task, end, worktree in zip(tasks, ends, worktrees):
        if end is None:
            rc, lease_lost = after_start(cfg, wave, task, worktree, lease_lost)
            end = (rc, "started")
        rcs.append(end[0])
        outcomes.append(end[1])
        said.append(f"{task.name} exit {end[0]} ({end[1]})")
    count = outcomes.count("started")
    cli.say(f"WAVE LAUNCH BATCH {label}: {count} of {len(tasks)} launched through one launch --batch; {'; '.join(said)}")
    return batch_exit(rcs, outcomes)


def cmd_launch(cfg: Config, args: list[str]) -> int:
    positional: list[str] = []
    status_file = launch_id = ""
    plan_only = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--status", "--launch-id"):
            if i + 1 >= len(args) or not args[i + 1] or args[i + 1].startswith("-"):
                die(f"wave launch: expected a value for {arg}; usage: {USAGE}")
            value = args[i + 1]
            if arg == "--status":
                if status_file:
                    die(f"wave launch: --status may be given at most once; usage: {USAGE}")
                status_file = value
            else:
                if launch_id:
                    die(f"wave launch: --launch-id may be given at most once; usage: {USAGE}")
                if not LAUNCH_ID.fullmatch(value):
                    die(f"wave launch: --launch-id must be {LAUNCH_ID.pattern}; usage: {USAGE}")
                launch_id = value
            i += 2
        elif arg == "--plan-only":
            plan_only = True
            i += 1
        elif arg.startswith("--"):
            die(f"wave launch: unknown option {arg}; usage: {USAGE}")
        else:
            positional.append(arg)
            i += 1
    if len(positional) < 2:
        die(f"wave launch: name the wave file and the task; usage: {USAGE}")
    tasks = positional[1:]
    for task in tasks:
        if not TASK.fullmatch(task):
            die(f"wave launch: a task is {TASK.pattern}, as wave prep takes it, not {task!r}; usage: {USAGE}")
    if len(tasks) == 1:
        return launched(cfg, positional[0], tasks[0], status_file=status_file, launch_id=launch_id, plan_only=plan_only)
    if len({task.lower() for task in tasks}) != len(tasks):
        die(f"wave launch: names one task twice; usage: {USAGE}")
    if status_file or launch_id:
        die(f"wave launch: --status and --launch-id are one task's (the driver's launch); several tasks print their"
            f" outcomes instead; usage: {USAGE}")
    return launched_batch(cfg, positional[0], tasks, plan_only)

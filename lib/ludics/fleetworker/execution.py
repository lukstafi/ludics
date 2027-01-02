"""``execution``: the anchor's execution registry, and the conclusions read off a run on its box
(fleet-worker.sh's ``cmd_execution``, ``execution_listing``, ``execution_host_of``,
``conclude_from_run``, ``conclude_from_bg_run``, ``endpoint_map``, ``execution_refresh``), and
``conclude --standing-handback``, a standing reservation's conclusion at its worker's hand-back.

The registry itself is ``ludics.fleetworker.registry``: its SOURCE travels to the anchor and runs
there from stdin under a Python >= 3.12 the far side finds (``transport.FIND_PYTHON``), inside the lease
lock for every action but ``list``; its argv is ``root action coordinator token - boxes
[slots map anchor lab]``, the ``-`` saying the JSON payload is on its fd 3, inside the far-side
script, never one argv word (ludics-lite#636; ``transport.shipped_python``). The rules it enforces
are its own header's.

``execution slot`` and ``execution hold`` take no registry lock and run on THIS box: they are
``ludics.fleetworker.slot``.

The far sides of ``conclude --from-run``, ``--from-bg-run`` and ``--standing-handback`` run on the
box that holds the run, and read its record with the tools that wrote it. A test-run.sh record (or
an ``execution hold --record`` one, holdrecord.py's THE RUN RECORD: the same files and a ``held``) has
one far side for both forms that read it, ``FROM_RUN``, which prints its facts and refuses nothing:
each form's refusals are Python's (ludics-lite#657). A bg-run.sh directory's far side,
``FROM_BG_RUN_HEAD``/``_TAIL``, is the same: it prints bg-run.sh wait's exit and line and the log's
sentinel, and ``bg_run_verdict`` refuses or maps them (ludics-lite#713). Immediate slot refusals
are read only from the first log line's exact SLOT_REFUSALS prefixes: REFUSED beside rc 1 or 4,
UNREACHABLE or UNRESOLVED beside 4. No refusal scan crosses admission, progress or warning
output into the batch's own text. This boundary
covers slot-generated logs, not arbitrary unwrapped commands impersonating the slot protocol.

EXIT 4 (ludics#1636). Otherwise a finished bg-run with rc 4 needs a runner sentinel or the
completed slot's receipt: runfacts.whole_run on the execution host, matching regular, non-link
argv and batch for that box's slot. The slot writes batch only after its command ended. As with
run-evidence we trust the run directory and its command. An inner batch, a leg's admission text
or a reported revision cannot vouch that a leg ended. A later EXECUTION LEG UNREACHABLE
connection-loss report (leg.stream, even after unterminated output) disqualifies any preceding
sentinel: a main runner may have ended before a control lost contact. This check can only
withhold a verdict, never supply one. It covers a leg run directly under bg-run. In a script
of several legs, a later unsent leg can leave an earlier leg's sentinel as the last one.
Without proof of completion -- including a late
slot refusal after ssh or wait diagnostics -- refuse to attention. Only THE UNREACHED LEG below
can use an unsent receipt, with the registry check. A test-run or hold record keeps its own verdict.

Every commit a payload names is checked before the anchor is asked (ludics-lite#561): what is read,
where, and the outcomes are ``ludics.fleetworker.revision``'s header.

THE CHECKOUT (ludics-lite#731): every form that takes ``--observed-from`` (plain ``conclude``,
``--from-bg-run``, ``--standing-handback``) reads it only when it is the record's own ``checkout``
(``registry.py``'s THE CHECKOUT), checked in ``observed_sha_of`` before anything is read on the box,
for a concluded record too. The boundary, fail-closed within it: the comparison is lexical, byte-equal
once trailing ``/`` or ``\\`` are dropped -- no symlink is resolved, no case folded, no filesystem
read, so another spelling of the same directory is refused, naming the recorded one. The checkout's
echoes in the same call must agree with it: a plain payload's ``remote_checkout``, and
``--from-bg-run``'s ``--checkout``. What is admitted is written as the record spells it, so a retry
spelled otherwise composes the same payload. ``execution leg --worktree`` is held to the same rule
before a leg moves anything (leg.py's THE RECORD'S CHECKOUT, ludics-lite#749). Nothing else is
checked: ``--from-run``'s recorded ``wt``, ``--from-bg-run --checkout`` without ``--observed-from``. A record that
names no checkout (reserved before #731, or a non-standing request that gave none) is concluded, its
evidence saying ``--observed-from unchecked``; so a conclusion that landed before #731 without that
note, retried after it, composes another payload and meets the registry's "already concluded".
A caller on an older checkout ships its older near side, which checks nothing.

THE UNUSED LEG (ludics#1109). A worker's standing reservation on a GPU home box is taken at launch,
and a task that merges without running one leg there left ``--standing-handback`` nothing to read:
``execution leg`` makes the far-side worktree, so ``--observed-from`` refused it as missing, and the
coordinator hand-wrote a ``not-launched`` conclusion. Now the hand-back concludes that record
``not-launched`` by itself, saying so on stderr (``STANDING LEG UNUSED ...``). Its boundary, a
fail-closed allowlist, every clause read here or by ``LEG_UNUSED`` on the execution host:
  - the record is standing and its request names an ``agent_host`` that is not its execution host
    (the worker's own worktree is made at launch, never by a leg, so the agent host's record is
    outside the rule);
  - the call names no ``--from-run`` (a run record is evidence of a run);
  - the record names its ``checkout``, and ``--observed-from`` is it (THE CHECKOUT): a record that
    names none is read off whatever path the caller typed, and a path typed wrong is missing too;
  - nothing is at that path, a dangling link included, however many separators the record's
    spelling ends in;
  - no leg ever opened that worktree's lock (leg.py's WORKTREE: a leg opens the lock file before it
    makes the worktree, and nothing removes the file).
Anything else is today's reading, its refusals unchanged: a leg that ran and whose worktree was
removed since keeps ``OBSERVED-FROM REFUSED``, and so does a leg refused after it took the lock and
before it made the worktree, and a worktree ``farside-close`` was pointed at first (it opens the
same lock); a box that does not answer, or answers anything but ``leg=unused``, is read as before.
The caller's ``--verdict`` is not recorded: nothing ran. A retry of a hand-back that landed this way
gets the landed payload back (THE RETRY RULE), with nothing read on the box.

THE UNREACHED LEG (ludics#1530). A leg whose box did not answer exits 4 with no observed_sha, and
its record stays ``launching``. ``conclude --unreached-leg <run-dir> --request <id> [--box <box>]``
concludes it ``not-launched`` with nothing read on its execution host. Its boundary, a fail-closed
allowlist, every clause required:
  - the record passes ``registry.unreached_refusal``: ``launching``, not standing, no coordinator
    request (tip-run's and windows-witness's run with no leg), holding no
    ``observed_sha``, ``handle``, ``remote_checkout``, ``log`` or opened measurement hold, and never
    released (registry.py's THE RELEASE) -- checked here and again by the registry under its lock
    when the payload, which carries ``unreached_leg: true``, commits;
  - the bg-run directory (trailing ``/`` dropped) is on ``--box``, else on exactly one box of
    ``bg_run_boxes`` -- on two, or a box that does not answer, the refusal names this command with
    ``--box`` -- and its ``request`` file names ``<id>``;
  - bg-run reads it finished ``rc=4``, with a log and no runner sentinel;
  - its ``unsent`` file (leg.py's THE RECEIPT) is a regular file holding exactly
    ``v1 <id> <the record's execution host> <stage>`` and its newline, for a stage leg.py names.
The receipt is the client's own word that this leg sent nothing that runs; the release check makes
that the whole request's, whichever leg, box or retry sent a body. A leg of code before #1530 writes
no receipt and marks no release, so its own report is never concluded this way; another such leg
of the same request (a box still serving that code) is the boundary's residue, ended by refreshing
the fleet, as are direct runs without a confirmed mark
(slot.py's THE DIRECT RELEASE). Nothing is matched against a process list or a worktree path. The log is
``<box>:<run-dir>/log`` under the box's fleet name; a call that matches what landed (that log, from
``--box`` or the box that was read) gets the landed payload back (THE RETRY RULE) with nothing read
but the registry, and any other run, box or form meets a concluded record and is refused.
``UNREACHED-LEG UNREACHABLE <box>`` (exit 4; ``UNRESOLVED`` when ssh refused its name: sshlog.py) is a
run box that did not answer; any other failed clause is ``UNREACHED-LEG REFUSED`` (exit 1), naming it.

THE NEVER-STARTED REQUEST (ludics#1752). ``conclude <id> --never-started`` concludes a request that never
ran ``not-launched``, asking for none of a run's fields: one refused at its leg's start (its worktree
wrong, say) and reassigned under another id, or one reserved and never dispatched. The evidence is the
coordinator's word and what the record does not hold: ``registry.unreached_refusal`` under the
``never_started`` mark, checked here and again by the registry under its lock, refuses a record past
``launching``, one holding a run's field, an opened measurement hold or a released leg, a standing
record (its batches are never written on it) and a coordinator request. A direct run without a confirmed release
(slot.py's THE DIRECT RELEASE) may still leave no trace on the record. A leg released to its
box and refused there ran nothing either, but only its log says so: that conclusion is the payload's,
by hand. A retry gets the landed payload back (THE RETRY RULE).

THE CO-TENANT EVIDENCE (ludics-lite#566): a conclusion of a MEASUREMENT, in any of its forms,
gets a summary of the GPU co-tenant record its ``execution hold --request`` left on the execution
host (``cotenants.py``) appended to its evidence, read there by ``GPU_RECORD``. Nothing else is read,
and a ``not-launched`` conclusion, which describes no run, reads nothing.

THE BATCH EVIDENCE (ludics#181): a conclusion of a STANDING reservation, in any of its forms, gets
its worker's batches since the reservation appended to its evidence the same way, read from the
execution host's batch log (``batchlog.py``, whose header says which lines are normally missing); a
``not-launched`` one (THE UNUSED LEG's, say) reads nothing here either. It is a convenience: a log
that cannot be read, a host that has left the roster included, or an empty list is said, and
refuses nothing.

THE RUN'S REQUEST (ludics#1063). A bg-run.sh directory may name the request it was made for, in its
``request`` file, which ``execution leg`` writes when it is the directory's own command (leg.py's
THE RUN'S REQUEST). ``--from-bg-run`` reads it on every box it reads the directory on, and its
boundary is a fail-closed allowlist over exactly these readings of ``<dir>/request``:
  - nothing at the path (no file, no dangling link): today's reading, unbound -- every directory
    made before #1063, and every one whose command was no leg, keeps the verdict it had;
  - one regular file, not a link, holding exactly one non-empty line and its newline, byte-equal
    to ``--request``: bound to it, and the evidence says so;
  - the same, naming another id: refused, naming both ids;
  - anything else at the path (a link, a directory, an unreadable or empty file, no final newline,
    a second line): refused as malformed.
Which box is read is THE BOX THAT HOLDS IT (``bg_run_boxes``, ``locate_bg_run``); the file
changes it in one case only: a path found on both boxes, where exactly one of the two directories
is bound to ``--request``, concludes from that one, its evidence naming the other box. Two bound,
none bound (unbound, another id or malformed on each), and every refusal of a box that cannot be
read stay refused as before #1063. The file is never trusted for more than this: it names no box,
no revision and no verdict, and its id is compared, never looked up.

THE HOLD RECORD UNDER IT (ludics#2299). A bg-run.sh directory says nothing of the tree its command ran
over, but an ``execution hold --record`` inside it does. ``--from-bg-run`` reads that record's
``dirty`` and still concludes. The last clause of the evidence it composes gives the count of
uncommitted paths the hold found at launch, and nothing more: that the command started, and that the
record's ``head`` is the reported revision, are not checked and not claimed. One stderr line (``HOLD
RECORD DIRTY ...``) names the record and count this call read, which on a retry need not be the
count that landed. Read, a closed rule: each directory directly in the bg-run directory, no link, not hidden, its name without
control characters, in the shell's glob order, whose ``held``, ``dirty`` and ``head`` are regular
files and no links; the first whose ``dirty`` lists a path is the one named. A record deeper, beside the
directory or named only in the log is not looked for. Where none is found or one cannot be read, nothing is said and nothing refused. A retry
keeps the clause that landed, or its absence (THE RETRY RULE).

NO RUN RECORD (ludics#2299). ``conclude`` refuses with ``NO_RECORD`` as a stderr line of its own when the
path is no record of the form asked for: no directory there; for ``--from-run`` none of ``exit``,
``wt``, ``cmd`` and ``held`` in it; for ``--from-bg-run`` wait's STARTING (no pid) in a directory
``bg-run.sh new`` did not make (it leaves ``.made``; one it made is a run not started yet), or a hold's
record itself (refused as one before its ``pid`` reads as a run that DIED, or its ``request``, ``-``
for a bare hold, as another request's). A record of that form which is
unfinished, malformed or no evidence for the revision never gets the line. The handoff driver reads
it to tell a wrong directory from a refused record (wavedrive.py's ``result``), and does not pass it on.

THE PATHS (ludics#756): a path this module's refusals, warnings and usage deaths name -- a checkout,
a run directory or a file in it, a worktree, a script or payload file -- is printed through
``shown`` (``shlex.quote``: bare when it needs no quoting, else one single-quoted shell word), so it
reads as one word and pastes into a shell, as THE LEFTOVER WARNING's did first (ludics-lite#739).
The far side ``OBSERVED_FROM`` prints facts and Python words its refusals, so the rule has one
writer. Its boundary: text a payload carries (evidence, ``remote_checkout``) is written as it was,
since a retry must compose the same payload; ``--from-bg-run``'s refusals (``bg_run_verdict``,
ludics#713, moved to Python beside this rule) are not brought under it yet;
and the other verbs keep their own lines (``execution leg``'s far side, ``tip-run``'s, the
registry's, ``execution slot``'s), but for leg.py's recorded-checkout refusal, THE CHECKOUT's twin.

THE PENDING WAIT (ludics#1208). A window its box's non-standing correctness records keep from
opening is answered pending (exit 3, and a mark a reserved loop's next start yields to:
registry.py's THE PENDING WINDOW), and it opens only when someone asks again. ``execution window
--wait-pending <seconds>`` asks again itself: at each pending answer it waits, no lock held, the
lesser of ``FLEET_WINDOW_PENDING_POLL`` seconds (60; at most half the mark's PENDING_TTL, so no mark
lapses between two asks) and what is left of the bound, then asks with the same payload (a head-of
request resolved afresh, the gap it asks for unchanged), and each ask renews the mark. It ends at
the first answer that is not pending: the window's record (exit 0), a refusal, an unreachable
anchor, or a gap answer, which THE GAP waits out as before (and a pending answer after it waits
again). The bound is wall-clock seconds from the first pending answer, and the last ask is the first
one made once it is spent (a reply that arrives past the bound to an ask made before it is asked
again): an answer still pending then is printed with exit 3, as the plain form's, its mark renewed
by that ask and lapsing on its own. It says on stderr once that it waits, and once that the bound
ran out. The bound and the gap are separate budgets, so the call waits at most the two together plus
each ask's own time. ``--deadline`` counts from the drained hold's opening, which no pending answer
reaches, so time spent pending never spends it. Without the flag nothing changes: one answer,
printed. The boundary: it reads only the registry's ``{"pending": ...}`` answer; the mark, its
renewal and its lapse are the registry's, unchanged, and nothing here stops the loop's running run.
"""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, assert_never, cast

from ludics import bgrun, cli, proc
from ludics.fleetworker import batchlog, cotenants, group, revision
from ludics.fleetworker.config import Config, in_roster
from ludics.fleetworker.farside import WHOLE_STATUS
from ludics.fleetworker.identity import check_identity, coordinator_id, die, my_token
from ludics.fleetworker.lease import ASSIGN_STEP_ENV, LEASE_LOST_STATUS, lease_mutation
from ludics.fleetworker.preflight import knob, refresh_box
from ludics.fleetworker.registry import ASSIGN_ACTION_REQUIRED, ASSIGN_STATUS_ARG, PENDING_TTL, WINDOW_DEADLINE_MAX, unreached_refusal, valid_attempt
from ludics.fleetworker.sshlog import SshLog, no_answer, not_reached
from ludics.fleetworker.transport import (
    BG_RUN_TAG,
    PAYLOAD_ON_FD,
    UNREACHABLE,
    BoxRefused,
    Done,
    aside,
    bg_run_path,
    carried_bg_run,
    check_box,
    err,
    fleet_name,
    far_argv,
    is_local,
    prelude,
    registry_command,
    run,
    run_on,
    substitution,
)

REGISTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "registry.py")
# THE BATCH WAIT (ludics#1766): a worker's correctness batch's slot ``--wait``, in seconds. The brief's
# batch form renders it (``@@SLOT_WAIT@@`` in issue-wave/templates, waveprep's values) and so does the
# form ``execution assign`` hands an assigned command (assign.py's assignment_text, slot.py's hold
# refusal), from this one value: #1620 raised the leg's wait and missed the assignment's, whose 600 s
# default refused a full suite that ran in its turn at 1800. A leg waits longer (leg.py's LEG_SLOT_WAIT).
BATCH_SLOT_WAIT = "1800"

def registry_source() -> str:
    """The registry's source, or a usage refusal when the checkout has none."""
    try:
        if os.path.getsize(REGISTRY) > 0:
            with open(REGISTRY, encoding="utf-8") as f:
                return f.read()
    except OSError:
        pass
    die(f"execution: missing helper {shown(REGISTRY)}")


# The line ``execution list`` adds on stdout, beside its exit 4, where ssh's lookup of the anchor's name
# failed: a leg's slot, which reads the registry through that verb, asks again on it (slot.py's THE LOOKUP RETRY).
LOOKUP_FAILED = "EXECUTION LOOKUP FAILED"


def listing(cfg: Config, waiter: dict[str, Any] | None = None, options: dict[str, bool] | None = None,
            *, timeout: float | None = None, owned: bool = False) -> Done:
    """The anchor's whole registry as JSON (captured). ``list`` takes no lease and mutates nothing,
    so a worker with no coordinator identity may read it. With ``waiter`` ({box, id, command, ttl})
    it is ``wait`` instead, as lease-free: the same listing, after the registry records that this
    batch is waiting for the box (THE WAITERS in registry.py's header, ludics-lite#719). With
    ``options`` (``list``'s ``active``/``compact`` flags) it is ``execution list``'s own read of them,
    as ``status --json`` reads the registry (ludics#1165). The driver adds ``pending`` to get both
    arrays in one snapshot (registry.py, THE PENDING WINDOW). ``timeout`` bounds the final pending-window
    check with the owned process-group runner; ordinary listings retain their transport path.
    ``owned`` is the caller's to say: a caller stopped mid-read ends the reader and what it started
    (``owned_read``), where an ordinary listing leaves them to end by themselves."""
    if waiter is not None:
        payload = json.dumps({"waiter": waiter}, separators=(",", ":"))
    else:
        payload = json.dumps(options or {}, separators=(",", ":"))
    # A waiter's box is a roster entry (the slot's own box, a leg's record's execution host), so
    # the registry checks it against the roster with no endpoint map.
    script, args = window_action(cfg, "wait" if waiter is not None else "list", "x", payload)
    if owned:
        return owned_read(far_argv(cfg, cfg.anchor, args), script, timeout)
    if timeout is not None:
        # The final pending-window check has a hard bound, including an unresponsive local anchor.
        # run_tool already owns timeout cleanup for the whole process group and its output pipes.
        with SshLog(far_argv(cfg, cfg.anchor, args)) as log:
            done = proc.run_tool(log.argv[0], log.argv[1:], stdin=script.encode("utf-8", "surrogateescape"), timeout=timeout)
            sys.stderr.write(done.stderr)
            return Done(done.rc, done.stdout, **log.ended(done.rc))
    return run_on(cfg, cfg.anchor, script, args, capture=True)


# Give the transport its own stdin and stdout: group.run leaves both the caller's.
OWNED_SH = 'input=$1 output=$2; shift 2; exec "$@" <&"$input" >&"$output"'


def owned_read(argv: Sequence[str], script: str, timeout: float | None) -> Done:
    """``argv`` reading ``script`` on stdin, its stdout captured, as a process group this process
    owns (``group.run``): a signal ends the group and then this process, whose guardian ends the
    group if it is killed outright. What outlives ``argv`` in the group is ended too: a registry
    process left by a dead transport could still write its caller's heartbeat after the release.
    Its stderr stays live."""
    try:
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as result, SshLog(argv) as log:
            source.write(script.encode("utf-8", "surrogateescape"))
            source.seek(0)
            for stream in (source, result):
                os.set_inheritable(stream.fileno(), True)
            command = ["bash", "-c", OWNED_SH, "_", str(source.fileno()), str(result.fileno()), *log.argv]
            outcome = group.run(command, timeout, "registry read", err, grace=1,
                                reap="a registry read leaves nothing running", bound="its time limit of")
            if isinstance(outcome, group.Interrupted):
                group.die_of(outcome.signum)
            if not isinstance(outcome, group.Exited):
                return Done(124, "the registry read timed out or was killed")
            result.seek(0)
            return Done(outcome.code, result.read().decode("utf-8", "surrogateescape"), **log.ended(outcome.code))
    except OSError as exc:  # no guardian, process or scratch file: unread, as ``transport.run`` says it
        err(f"registry read: {exc}")
        return Done(127, "")


def window_action(cfg: Config, action: str, who: str, payload: str) -> tuple[str, list[str]]:
    """A registry action as (far-side script, its arguments), sent directly to the anchor without a
    coordinator lease: ``listing``'s reads, and the internal holder and leg reports."""
    script = prelude(cfg, cfg.anchor) + "shift 3\n" + registry_command(registry_source(), payload)
    return script, ["EXECUTION", "x", "x", action, who, "x", PAYLOAD_ON_FD, cfg.boxes, cfg.slots]


def open_hold(cfg: Config, request: str, box: str, deadline: int | None = None) -> Done:
    """Publish a drained window's opening on the anchor, without borrowing a coordinator lease: its
    record moves to ``running``, its deadline raised to the hold's (registry.py's THE HOLD'S DEADLINE)."""
    owner, _, attempt = cfg.env.get("FLEET_WINDOW_LEG", "").partition(" ")
    leg = {"leg_attempt": attempt} if owner == request and valid_attempt(attempt) else {}
    payload = json.dumps({"request_id": request, "execution_host": box,
                          "evidence": "measurement hold drained; opening its budget", **budget_field(deadline), **leg})
    script, args = window_action(cfg, "hold-open", "holder", payload)
    return run_on(cfg, cfg.anchor, script, args, capture=True)


def leg_budget(deadline: int, control: bool) -> int:
    """What a measurement leg's release raises its window's record to (THE HOLD'S DEADLINE): its
    ``--deadline`` bounds each run on its own, so both runs' with ``--control``, at most the registry's
    week. ``assign`` judges the same number before the window opens (its THE LONG WINDOW)."""
    return min(deadline * (2 if control else 1), WINDOW_DEADLINE_MAX)


def budget_field(deadline: int | None) -> dict[str, int]:
    """THE HOLD'S DEADLINE (registry.py) as a payload carries it: at most the registry's week, since a
    hold or leg may be bounded longer than a window; nothing for none."""
    return {} if deadline is None else {"deadline": min(deadline, WINDOW_DEADLINE_MAX)}


type Spawn = Callable[..., "subprocess.Popen[bytes]"]  # a Popen, or a leg's stop-deferring one


def end_leg(cfg: Config, request: str, box: str, attempt: str) -> int:
    """THE LEG'S END (registry.py). Bound the advisory write independently of the runner."""
    payload = json.dumps({"request_id": request, "execution_host": box, "leg_attempt": attempt,
                          "evidence": "the released leg reported its status"})
    script, args = window_action(cfg, "leg-end", "leg", payload)
    argv = far_argv(cfg, cfg.anchor, args)
    return proc.run_tool(argv[0], argv[1:], stdin=script.encode("utf-8", "surrogateescape"), timeout=30).rc


def release_run(cfg: Config, request: str, box: str, timeout: float) -> int:
    """THE DIRECT RELEASE (slot.py). Like leg-end, a bounded advisory write without a lease."""
    payload = json.dumps({"request_id": request, "execution_host": box, "evidence": "releasing a direct run on its box"})
    script, args = window_action(cfg, "release", "run", payload)
    argv = far_argv(cfg, cfg.anchor, args)
    return proc.run_tool(argv[0], argv[1:], stdin=script.encode("utf-8", "surrogateescape"), timeout=timeout).rc


def release_leg(cfg: Config, request: str, box: str, timeout: float, *, spawn: Spawn,
                deadline: int | None = None, attempt: str = "") -> Done:
    """THE RELEASE (registry.py, ludics#1530): ask the anchor, under its lock and without borrowing a
    coordinator lease, to release a leg's body to its acknowledged far shell. Refused once the
    request is concluded; stamps ``released_at`` once. ``deadline`` is a measurement leg's, for its
    window (registry.py's THE HOLD'S DEADLINE). An answer not in ``timeout`` seconds is the
    anchor's that did not answer (the leg sends nothing: a stamp that did land refuses the conclusion).
    The anchor's process is started by ``spawn`` and is its caller's: the leg's stream owns it from its
    spawn to its reap and ends it, whatever ends this call (leg.py's THE ACKNOWLEDGEMENT)."""
    payload = json.dumps({"request_id": request, "execution_host": box,
                          "evidence": "a leg's far shell acknowledged its start; releasing its body",
                          **budget_field(deadline), **({"leg_attempt": attempt} if attempt else {})})
    script, args = window_action(cfg, "release", "leg", payload)
    argv = far_argv(cfg, cfg.anchor, args)
    sys.stdout.flush()
    sys.stderr.flush()
    with SshLog(argv) as log:
        try:
            child = spawn(log.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        except OSError as exc:
            sys.stderr.write(f"{argv[0]}: {exc.strerror}\n")
            return Done(127, "")
        try:
            out, _ = child.communicate(script.encode("utf-8", "surrogateescape"), timeout=timeout)
        except subprocess.TimeoutExpired:
            sys.stderr.write(f"{argv[0]}: no answer in {timeout:g}s\n")
            return Done(UNREACHABLE, "")
        return Done(child.returncode, out.decode("utf-8", "surrogateescape"), **log.ended(child.returncode))

def pending_windows(cfg: Config) -> Done:
    """The anchor's live pending-window marks as JSON (registry.py, THE PENDING WINDOW): a read, lease-free
    as ``list`` is, writing nothing."""
    script = prelude(cfg, cfg.anchor) + "shift 3\n" + registry_command(registry_source(), "{}")
    args = ["EXECUTION", "x", "x", "pending-windows", "x", "x", PAYLOAD_ON_FD, cfg.boxes, cfg.slots]
    return run_on(cfg, cfg.anchor, script, args, capture=True)


def halted_requests(cfg: Config, requests: Sequence[dict[str, Any]]) -> Done:
    """Which of these ``run`` and ``window`` reservations the halt standing for this coordinator refuses, as JSON
    (registry.py's WHAT A HALT ADMITS, its ``halted``), nothing written. Asked under the caller's lease as the
    reservations are, since that names the wave whose halt counts: ``LEASE_LOST_STATUS`` when it holds none."""
    token = my_token(cfg)
    script = (prelude(cfg, cfg.anchor) + lease_mutation(LEASE_LOST_STATUS)
              + registry_command(registry_source(), json.dumps({"requests": requests}, separators=(",", ":"))))
    return run_on(cfg, cfg.anchor, script, ["EXECUTION", token, cfg.lock_wait, "halted", coordinator_id(cfg), token,
                                            PAYLOAD_ON_FD, cfg.boxes, cfg.slots], capture=True)


def records_of(text: str) -> list[dict[str, Any]] | None:
    """A listing's records, or None when it is not a JSON array of objects."""
    try:
        return record_list(json.loads(text))
    except ValueError:
        return None


def record_list(decoded: Any) -> list[dict[str, Any]] | None:
    """One decoded array of registry objects, or None when malformed."""
    if not isinstance(decoded, list):
        return None
    items = cast(list[Any], decoded)
    if not all(isinstance(item, dict) for item in items):
        return None
    return cast(list[dict[str, Any]], items)


def field(record: dict[str, Any], *path: str) -> Any:
    """``.a.b`` with jq's leniency: a missing step is None."""
    value: Any = record
    for key in path:
        if not isinstance(value, dict):
            return None
        value = cast(dict[str, Any], value).get(key)
    return value


def jq_text(value: Any) -> str:
    """How ``jq -r`` prints a value: strings raw, null as ``null``, anything else as JSON."""
    if isinstance(value, str):
        return value
    return json.dumps(value)


def record_of(records: list[dict[str, Any]], request: str) -> dict[str, Any] | None:
    for record in records:
        if record.get("request_id") == request:
            return record
    return None


# --- the conclusions read off a run --------------------------------------------------------------

# Far side of `conclude --from-run` and `conclude --standing-handback --from-run` (ludics-lite#657),
# on the execution box: the FACTS of a test-run.sh record (OCANNL's `tools/test-run.sh`: `exit`,
# `log`, `wt` and `cmd` under the run directory), and it refuses nothing -- each form's refusals are
# its own, in Python (`run_unfinished`, `from_run_refusal`, `standing_run_clause`). Since
# ocannl-staging#808 the record also names the source it ran, as launch-time facts: `head` and
# `dirty`, `dirty` written first, so the writer leaves both or neither (ludics-lite#438).
# Args: run-dir, a commit, the checkout to place that commit in ('' for the record's worktree).
# Prints, one `key=value` line each and in this order:
#   dir      1, or 0 (no such directory: nothing else is read);
#   missing  the first of exit/log/wt/cmd that is no regular file (nothing else is read but
#            `part`, 1 when any of exit/wt/cmd/held is there: a record, if not a whole one);
#   exit     the first line of `exit`; wt the first line of `wt`; gone 1 when that is no directory;
#   runner   the exit status of `tools/test-run.sh status <dir>`, the project's authority on
#            "published and no process remains" (0; 3 still running, 1 died), or `none` when the
#            worktree is gone or has no runner, or the record is an `execution hold`'s (`held`);
#            alive the supervisor pid when, with no runner, it is still alive (never for a held
#            record: the hold publishes its exit only once no process of its command runs);
#   pair     none, both, head (no dirty), dirty (no head), or irregular (either not a regular file);
#   dirty    the count of lines `dirty` lists; rel same|ancestor|outside, the launch head against
#            the commit, read in the checkout (only for a head of hex digits alone);
#   whead    the worktree's HEAD now; known 1 when the checkout contains the commit;
#   held     1 when `held` is a regular file (THE RUN RECORD of `execution hold --record`,
#            holdrecord.py), 0 when nothing is there, irregular for anything else;
#   outcome  for a held record, the first line of `outcome` (how its command ended), else empty;
#   hrequest for a held record, the first line of `request` (the hold's --request, `-` for a bare
#            hold), read successfully as one non-empty line of a regular file; else `!` -- absent
#            and unreadable alike, so no failed lookup reads as unbound (refused); empty unheld;
#   launched LAST, `head`'s whole content as `$(cat)` reads it, newlines and all.
# Every value but `launched` is one line by construction (`head -n1`, a count, a word, an ID).
FROM_RUN = r"""dir="$1" sha="$2" co="$3"
[ -d "$dir" ] || { printf 'dir=0\n'; exit 0; }
printf 'dir=1\n'
for f in exit log wt cmd; do
  [ -f "$dir/$f" ] && continue
  part=0
  for g in exit wt cmd held; do [ -e "$dir/$g" ] && part=1; done
  printf 'missing=%s\npart=%s\n' "$f" "$part"; exit 0
done
code=$(head -n1 "$dir/exit"); wt=$(head -n1 "$dir/wt"); gone=1; [ -d "$wt" ] && gone=0
held=0
if [ -L "$dir/held" ] || { [ -e "$dir/held" ] && [ ! -f "$dir/held" ]; }; then held=irregular
elif [ -e "$dir/held" ]; then held=1; fi
runner=none alive=
if [ "$held" = 0 ] && [ "$gone" = 0 ] && [ -x "$wt/tools/test-run.sh" ]; then
  (cd "$wt" && tools/test-run.sh status "$dir" >/dev/null 2>&1); runner=$?
elif [ "$held" = 0 ] && [ -s "$dir/pid" ] && kill -0 "$(head -n1 "$dir/pid")" 2>/dev/null; then
  alive=$(head -n1 "$dir/pid")
fi
outcome= hrequest=
if [ "$held" = 1 ]; then
  [ -f "$dir/outcome" ] && outcome=$(head -n1 "$dir/outcome")
  hrequest='!'
  if [ -f "$dir/request" ] && [ ! -L "$dir/request" ] && line=$(head -n1 "$dir/request") && [ -n "$line" ]; then
    hrequest=$line
  fi
fi
[ -n "$co" ] || co=$wt
rhead= n=0 rel=
if [ -e "$dir/head" ] && [ -e "$dir/dirty" ]; then
  pair=both
  if [ -f "$dir/head" ] && [ -f "$dir/dirty" ]; then
    rhead=$(cat "$dir/head")
    [ -s "$dir/dirty" ] && n=$(grep -c '' "$dir/dirty")
    # git reads the head only when it is hex digits alone: never an option, never a revision range.
    case "$rhead" in
      ''|*[!0-9a-f]*) ;;
      "$sha") rel=same ;;
      *) if git -C "$co" merge-base --is-ancestor "$rhead" "$sha" 2>/dev/null; then rel=ancestor; else rel=outside; fi ;;
    esac
  else
    pair=irregular
  fi
elif [ -e "$dir/head" ]; then pair=head
elif [ -e "$dir/dirty" ]; then pair=dirty
else pair=none; fi
whead=; [ "$gone" = 0 ] && whead=$(git -C "$wt" rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null)
known=0; git -C "$co" cat-file -e "$sha^{commit}" 2>/dev/null && known=1
printf 'exit=%s\nwt=%s\ngone=%s\nrunner=%s\nalive=%s\npair=%s\ndirty=%s\nrel=%s\nwhead=%s\nknown=%s\nheld=%s\n' \
  "$code" "$wt" "$gone" "$runner" "$alive" "$pair" "$n" "$rel" "$whead" "$known" "$held"
printf 'outcome=%s\nhrequest=%s\n' "$outcome" "$hrequest"
printf 'launched=%s\n' "$rhead"
"""

# The runner's own exit sentinel in a bg-run `log`, a fail-closed allowlist: a whole line `exit:
# <status>` or `<name>: exit: <status>`, the name [A-Za-z0-9._-]+ and the status 0-255 without
# leading zeros. One spelling, an ERE that Python's `re` reads alike, for the far side's grep and
# for `bg_run_facts`, which takes no other line.
SENTINEL = "([A-Za-z0-9._-]+: )?exit: (0|[1-9][0-9]?|1[0-9][0-9]|2[0-4][0-9]|25[0-5])"

SLOT_REFUSALS = {"EXECUTION SLOT REFUSED ": (1, 4), "EXECUTION SLOT UNREACHABLE ": (4,), "EXECUTION SLOT UNRESOLVED ": (4,)}
SLOT_PATTERNS = "|".join(shlex.quote(prefix) + "*" for prefix in SLOT_REFUSALS)

# Far side of `conclude --from-bg-run`, on the box that holds the directory. It prints facts and
# refuses nothing, as FROM_RUN does for a test-run.sh record (ludics-lite#713, after #657): every
# refusal and the verdict are `conclude_from_bg_run`'s. bg-run.sh's own `wait <dir> --within 0`
# reads the directory, so its contract keeps one reader -- the rc file is never read past it, its
# status is wait's line's -- and the coordinator's copy of bg-run.sh travels in this script
# (transport's THE CARRIED BG-RUN.SH), so the far box's skills checkout cannot read the directory
# with another version. Arg: the directory. Prints, one fact per line, in this order:
#   dir       1, or 0 (no such directory: nothing else is read);
#   scratch   0, alone after dir=1, when no scratch file for wait's output can be made;
#   wait      wait's exit status;
#   log       1 when `log` is a regular file, else 0;
#   sentinel  the LAST line of `log` that is a whole SENTINEL, or empty -- read only when wait
#             exits 0, the one verdict whose conclusion reads it (STOPPED's does not);
#   refusal   the first log line only, when it begins with one of SLOT_REFUSALS.
#             Boundary: immediate slot refusals only; never scan past progress, admission or
#             warning lines into command output. A slot-wrapped test's own text is after its
#             admission line. Arbitrary unwrapped programs impersonating this protocol are not
#             authenticated here. Delayed refusals are not evidence of non-launch.
#   request   THE RUN'S REQUEST (header): empty when nothing is at `request`; `!` when something
#             is there but is a link or no regular file; `:<line>` when it is a readable regular
#             file of exactly one non-empty line and its newline; else `?`. Read on every verdict.
#   hold      THE HOLD RECORD UNDER IT (header): `self` when the directory is itself a hold's record;
#             `<count>:<name>` for the first one directly in it whose `dirty` lists a path; else empty.
#   made      1 when `.made` is there, `bg-run.sh new`'s claim, left for the directory's life; else 0.
#   end       EXIT 4's slot receipt, a dropped leg after any sentinel, or empty.
#   said      LAST, the first line of wait's output (stdout and stderr together), as `head -n1`
#             reads it: one line, its grammar ludics.bgrun's, read on the near side.
FROM_BG_RUN_HEAD = r"""dir="$1"
[ -d "$dir" ] || { printf 'dir=0\n'; exit 0; }
printf 'dir=1\n'
tmp=$(mktemp "${TMPDIR:-/tmp}/fw-bg-run.XXXXXX") || { printf 'scratch=0\n'; exit 0; }
bash -s -- wait "$dir" --within 0 > "$tmp" 2>&1 <<'""" + BG_RUN_TAG + """'
"""
FROM_BG_RUN_TAIL = r"""wrc=$?
said=$(head -n1 "$tmp"); rm -f "$tmp"
log=0; [ -f "$dir/log" ] && log=1
sentinel=
refusal=
end=
four=
if [ "$wrc" = 0 ] && [ "$log" = 1 ]; then
  pattern='^""" + SENTINEL + r"""$'
  # Only collect the extra evidence for this prefix. bgrun.parse judges the verdict.
  case "$said " in 'rc=4 '*) four=1 ;; esac
  if [ -n "$four" ]; then
    pattern="$pattern|EXECUTION LEG UNREACHABLE .*: ssh failed or the connection dropped before the leg reported;"
  fi
  sentinel=$(LC_ALL=C grep -a -E "$pattern" "$dir/log" | tail -n 1)
  case "$sentinel" in *'EXECUTION LEG UNREACHABLE '*) end=dropped; sentinel= ;; esac
  first=$(head -n1 "$dir/log")
  case "$first" in """ + SLOT_PATTERNS + r""") refusal=$first ;; esac
fi
printf 'wait=%s\nlog=%s\nsentinel=%s\nrefusal=%s\n' "$wrc" "$log" "$sentinel" "$refusal"
f="$dir/request"
request=
if [ -L "$f" ] || { [ -e "$f" ] && [ ! -f "$f" ]; }; then
  request='!'
elif [ -e "$f" ]; then
  request='?'
  if { IFS= read -r line < "$f"; } 2>/dev/null && [ -n "$line" ]; then
    size=$(LC_ALL=C wc -c < "$f" 2>/dev/null | tr -d ' ')
    [ "$size" = "$(printf '%s\n' "$line" | LC_ALL=C wc -c | tr -d ' ')" ] && request=":$line"
  fi
fi
printf 'request=%s\n' "$request"
hold=
if [ -f "$dir/held" ] && [ ! -L "$dir/held" ]; then
  hold=self
else
  for h in "$dir"/*/; do
    h=${h%/}; name=${h##*/}
    case "$name" in *[[:cntrl:]]*) continue ;; esac
    [ -L "$h" ] && continue
    for f in held dirty head; do
      { [ -f "$h/$f" ] && [ ! -L "$h/$f" ]; } || continue 2
    done
    n=$(LC_ALL=C grep -c '' "$h/dirty" 2>/dev/null) || continue  # no line, or unreadable
    hold=$n:$name
    break
  done
fi
made=0; [ -e "$dir/.made" ] && made=1
printf 'hold=%s\nmade=%s\n' "$hold" "$made"
if [ -n "$four" ] && [ -z "$sentinel$refusal$end" ] &&
   [ -f "$dir/batch" ] && [ ! -L "$dir/batch" ] && [ -f "$dir/argv" ] && [ ! -L "$dir/argv" ] &&
   "$(expand_tilde "$SKILLS_REPO")/scripts/py" -c '
import sys
from ludics.fleetworker.runfacts import whole_run
batch = whole_run(sys.argv[1])
sys.exit(0 if batch and batch["kind"] == "slot" and batch.get("box") == sys.argv[2] else 1)
' "$dir" "$BOX" </dev/null; then
  end=slot
fi
printf 'end=%s\nsaid=%s\n' "$end" "$said"
"""


# Far side of `--observed-from <checkout>`, on the execution host: the checkout's HEAD, the commit a
# conclusion records instead of a SHA copied by hand (ludics-lite#561). Arg: the checkout. Prints one
# `head=` line, or, exiting 1, one `checkout=` line (`missing`: no such directory; `headless`: no
# HEAD to read), which ``observed_head`` words as its refusal (THE PATHS); then, for a checkout that
# is not clean, one `dirty=` line (``observed_head``'s warning, ludics-lite#732): the count of
# `git status --porcelain` entries, or `unreadable`: git failed or warned (a directory it could
# not open, whose paths it then does not list, so no count of the others is whole; ludics#2104).
OBSERVED_FROM = WHOLE_STATUS + r"""co="$1"
[ -d "$co" ] || { printf 'checkout=missing\n'; exit 1; }
head=$(git -C "$co" rev-parse --verify -q 'HEAD^{commit}') || { printf 'checkout=headless\n'; exit 1; }
printf 'head=%s\n' "$head"
if left=$(whole_status --no-optional-locks -C "$co" status --porcelain 2>/dev/null); then
  [ -z "$left" ] || printf 'dirty=%s\n' "$(printf '%s\n' "$left" | grep -c '')"
else
  printf 'dirty=unreadable\n'
fi
"""


# Far side of THE CO-TENANT EVIDENCE and THE BATCH EVIDENCE, on the execution host: a file of JSON
# lines in the box's slot directory. That directory is the box's own (transport.FORWARDED), so it is
# resolved there, from the environment the slot reads it from, as config.py's slot_state is.
# Args: box, file name. Prints `none=<path>`, or `path=<path>` and the file's last bytes, one more
# than SLOT_RECORD_READ: the one read says both what is there and whether anything was left out.
SLOT_RECORD = r"""s=${FLEET_SLOT_STATE:-$HOME/.local/state/fleet-execution-slots}
case "$s" in \$HOME/*) s=$HOME/${s#\$HOME/} ;; esac
f="$s/$1/$2"
[ -f "$f" ] || { printf 'none=%s\n' "$f"; exit 0; }
printf 'path=%s\n' "$f"
tail -c 1048577 "$f"
"""
SLOT_RECORD_READ = 1048576  # the newest MiB of the file: a longer one says what it left out


# How a conclusion's evidence names a revision the worker's result line gave.
REPORTED = "as reported by the worker"


@dataclass(frozen=True)
class Payload:
    """A conclusion payload, compact JSON, ready for the registry."""

    json: str


@dataclass(frozen=True)
class Refusal:
    """No payload: the line(s) to print, the exit status (1 refused, 4 unreachable), and whether the
    path is no record of the form asked for (NO RUN RECORD, the header)."""

    text: str
    rc: int
    no_record: bool = False


# NO RUN RECORD's stderr line, read whole by the handoff driver.
NO_RECORD = "NO RUN RECORD: the path is no record this form of conclude reads"


class AmbiguousBgRun(Refusal):
    """Both boxes hold this path and the lookup has no unique source."""


type Conclusion = Payload | Refusal

SHA40 = revision.SHA40


def shown(path: str) -> str:
    """THE PATHS (the header): ``path`` as a refusal or warning prints it."""
    return shlex.quote(path)


def facts_of(text: str, key: str) -> str:
    """``sed -n 's/^key=//p'``: every line's value for ``key``, newline-joined."""
    prefix = key + "="
    return "\n".join(line[len(prefix) :] for line in text.split("\n") if line.startswith(prefix))


def basename(path: str) -> str:
    """``basename``: the last component, trailing slashes ignored."""
    stripped = path.rstrip("/")
    return os.path.basename(stripped) if stripped else "/"


def run_verdict(code: str, *, timeout_codes: Sequence[str]) -> str:
    """The verdict an exit status reads as: 0 pass, a cap timeout, a signal cancelled, else fail."""
    if code == "0":
        return "pass"
    if code in timeout_codes:
        return "timeout"
    if code in ("129", "130", "137", "143"):
        return "cancelled"
    return "fail"


def compact(obj: dict[str, str]) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


# How a launch head stands against the commit it is placed against (FROM_RUN's `rel`).
REL = {
    "same": ", observed_sha itself",
    "ancestor": ", an ancestor of observed_sha",
    "outside": ", which is not in observed_sha's history (rewritten by a rebase, or never pushed)",
}
RUN_KEYS = ("exit", "wt", "gone", "runner", "alive", "pair", "dirty", "rel", "whead", "known", "held", "outcome", "hrequest")
# How a hold's command ended (holdrecord.py's ``outcome``), a fail-closed allowlist.
HOLD_OUTCOME = re.compile(r"exited|deadline|(signal|interrupted) ([A-Z][A-Z0-9]*|[1-9][0-9]*)")
RUN_FILES = ("exit", "log", "wt", "cmd")


def run_facts(text: str) -> dict[str, str] | None:
    """FROM_RUN's facts by key, or None for anything but its own shape, a fail-closed reading: the
    keys it prints, each once and in its order, every value but ``launched`` (the last) one line of
    its own vocabulary."""
    if text == "dir=0":
        return {"dir": "0"}
    lines, cut, launched = text.partition("\nlaunched=")
    rows = lines.split("\n")
    if rows[0] != "dir=1":
        return None
    if not cut:
        missing = rows[1].removeprefix("missing=") if len(rows) == 3 else ""
        if missing not in RUN_FILES or rows[2] not in ("part=0", "part=1"):
            return None
        return {"dir": "1", "missing": missing, "part": rows[2].removeprefix("part=")}
    if len(rows) != 1 + len(RUN_KEYS) or not all(row.startswith(key + "=") for key, row in zip(RUN_KEYS, rows[1:])):
        return None
    facts = {key: row[len(key) + 1 :] for key, row in zip(RUN_KEYS, rows[1:])}
    facts.update(dir="1", launched=launched)
    # rel places a launch head of hex digits alone, and nothing else.
    placed = facts["pair"] == "both" and re.fullmatch(r"[0-9a-f]+", launched) is not None
    if not (facts["gone"] in ("0", "1") and re.fullmatch(r"none|[0-9]+", facts["runner"])
            and re.fullmatch(r"[0-9]*", facts["alive"]) and re.fullmatch(r"[0-9]+", facts["dirty"])
            and facts["pair"] in ("none", "both", "head", "dirty", "irregular") and facts["known"] in ("0", "1")
            and facts["held"] in ("0", "1", "irregular")
            and (facts["held"] == "1" or facts["outcome"] == facts["hrequest"] == "")
            and (facts["held"] == "0" or (facts["runner"] == "none" and facts["alive"] == ""))
            and (facts["rel"] in REL if placed else facts["rel"] == "")):  # fmt: skip
        return None
    return facts


def read_run(cfg: Config, box: str, run_dir: str, sha: str, checkout: str = "") -> dict[str, str] | Refusal:
    """FROM_RUN's facts of the record ``run_dir`` on ``box``, ``sha`` placed in ``checkout`` (the
    record's worktree when empty); a refusal only when they cannot be read."""
    done = run_on(cfg, box, prelude(cfg, box) + FROM_RUN, [run_dir, sha, checkout], capture=True)
    if done.unreachable:
        return Refusal(not_reached(done, "FROM-RUN", box, ": nothing concluded"), 4)
    text = substitution(done.out)
    facts = run_facts(text) if done.rc == 0 else None
    if facts is None:
        return Refusal(f"FROM-RUN REFUSED: unreadable record facts from {box} (exit {done.rc}): {text}", 1)
    return facts


# A signal that kills a command on purpose: whoever sent it cancelled the run.
CANCELLING = ("HUP", "INT", "KILL", "TERM")


def record_verdict(facts: dict[str, str]) -> tuple[str, str]:
    """What wrote a finished --from-run record, as its evidence names it, and its verdict. A
    test-run.sh record's is its exit status in that runner's vocabulary (142 its cap); a hold's is
    its ``outcome`` (THE RUN RECORD, holdrecord.py), since a status alone cannot tell a command's
    own ``exit 124`` from its deadline: exited is pass at 0 and fail otherwise, deadline a timeout,
    a signal the wrapper did not send cancelled when it is one that cancels and fail otherwise, and
    a signalled wrapper cancelled -- a timeout when the signal was an alarm."""
    code = facts["exit"]
    if facts["held"] != "1":
        return "test-run.sh record", run_verdict(code, timeout_codes=("142",))
    how, _, name = facts["outcome"].partition(" ")
    if how == "exited":
        verdict = "pass" if code == "0" else "fail"
    elif how == "deadline":
        verdict = "timeout"
    elif how == "signal":
        verdict = "cancelled" if name in CANCELLING else "fail"
    else:
        verdict = "timeout" if name == "ALRM" else "cancelled"
    return "execution hold record", verdict


def held_request_refusal(facts: dict[str, str], run_dir: str, request: str) -> Refusal | None:
    """A hold's record names the request it ran under (``hrequest``): it concludes that request
    alone. A bare hold's binding is ``-``, and concludes any; ``run_unfinished`` refuses one that
    could not be read."""
    named = facts.get("hrequest", "")
    if named and named != "-" and named != request:
        return Refusal(f"FROM-RUN REFUSED: {shown(run_dir + '/request')} records the hold's request {named}, not {request}:"
                       f" this run is evidence for {named}", 1)
    return None


def run_unfinished(facts: dict[str, str], run_dir: str, box: str) -> Refusal | None:
    """What every form refuses of a test-run.sh record: no verdict to read yet (no directory, a
    record file missing, an exit that is no status, a run still going) or a malformed record."""
    pair, launched = facts.get("pair"), facts.get("launched", "")
    no_record = facts["dir"] == "0" or facts.get("part") == "0"
    if facts["dir"] == "0":
        why = f"no run directory {shown(run_dir)} on {box}"
    elif "missing" in facts:
        why = (f"{shown(run_dir)} has no {facts['missing']} (the run is unfinished, died without a verdict, or is"
               " neither a test-run.sh record nor an `execution hold --record` one)")
    elif not re.fullmatch(r"[0-9]+", facts["exit"]):
        why = f"{shown(run_dir + '/exit')} holds '{facts['exit']}', not a status"
    elif not facts["wt"]:
        why = f"{shown(run_dir + '/wt')} names no worktree: a malformed record"
    elif facts["held"] == "irregular":
        why = f"{shown(run_dir + '/held')} is not a regular file: a malformed record"
    elif facts["held"] == "1" and not HOLD_OUTCOME.fullmatch(facts["outcome"]):
        why = f"{shown(run_dir + '/outcome')} holds '{facts['outcome']}', not how a hold's command ended: a malformed record"
    elif facts["held"] == "1" and facts["hrequest"] == "!":
        why = (f"{shown(run_dir + '/request')} is absent or cannot be read: the request the hold ran under is"
               " unknown (every hold writes its binding)")
    elif facts["held"] == "1" and not re.fullmatch(r"-|[A-Za-z0-9][A-Za-z0-9._-]*", facts["hrequest"]):
        why = f"{shown(run_dir + '/request')} holds '{facts['hrequest']}', not a request id: a malformed record"
    elif facts["runner"] not in ("none", "0"):
        why = f"tools/test-run.sh status {shown(run_dir)} exit {facts['runner']}: not a finished run"
    elif facts["alive"]:
        why = f"supervisor pid {facts['alive']} of {shown(run_dir)} is still alive"
    elif pair == "irregular":
        why = f"{shown(run_dir + '/head')} or {shown(run_dir + '/dirty')} is not a regular file: a malformed record"
    elif pair == "head":
        why = f"{shown(run_dir)} has a head but no dirty: a malformed record (test-run.sh writes dirty first, so both or neither)"
    elif pair == "dirty":
        why = f"{shown(run_dir)} has a dirty but no head: a malformed record (test-run.sh writes head after dirty, so both or neither)"
    elif pair == "both" and not revision.OBJECT_ID.fullmatch(launched):
        # One exact object ID, 40 or 64 hex digits: a truncated one would read as a rewritten commit.
        why = f"{shown(run_dir + '/head')} holds '{launched}', not one commit ID: a malformed record"
    else:
        return None
    return Refusal(f"FROM-RUN REFUSED: {why}", 1, no_record)


def from_run_refusal(facts: dict[str, str], run_dir: str, box: str, sha: str) -> Refusal | None:
    """``--from-run``'s refusals: a finished record that is no evidence for the one commit ``sha``
    (its worktree gone, launched at another commit or over uncommitted edits, a worktree whose
    HEAD cannot be read or that does not contain ``sha``), after ``run_unfinished``'s."""
    unfinished = run_unfinished(facts, run_dir, box)
    if unfinished is not None:
        return unfinished
    wt, launched, n = facts["wt"], facts["launched"], facts["dirty"]
    if facts["gone"] == "1":
        why = f"recorded worktree {shown(wt)} is gone"
    elif facts["held"] == "1" and facts["pair"] == "none":
        # A hold writes both whenever it can read them: their absence is a failed read, not an
        # older runner, so the record is no evidence for the reported commit (holdrecord.py).
        why = (f"{shown(run_dir)} is an execution hold record without head and dirty: the hold could not read"
               " its launch source, so it is evidence for no commit; conclude it with a JSON payload whose evidence says so")
    elif facts["pair"] == "both" and launched != sha:
        why = (f"{shown(run_dir + '/head')} records {launched} as the revision launched, but the reported revision is {sha}:"
               f" this run is evidence for {launched}, not {sha}")
    elif facts["pair"] == "both" and n != "0":
        why = (f"{shown(run_dir + '/dirty')} lists {n} uncommitted path(s) at launch: the run tested {sha} plus those edits,"
               f" so it is not evidence for {sha}; conclude it with a JSON payload whose evidence says so")
    elif not facts["whead"]:
        why = f"cannot read HEAD of {shown(wt)}"
    elif facts["known"] != "1":
        why = f"{shown(wt)} does not contain the reported revision {sha}"
    else:
        return None
    return Refusal(f"FROM-RUN REFUSED: {why}", 1)


def conclude_from_run(cfg: Config, run_dir: str, request: str, box: str, sha: str, evidence: str) -> Conclusion:
    """The conclude payload read off a finished test-run.sh record on the box. The box is the
    reservation's execution host: the payload names it and the registry checks it, so a record
    read on the wrong machine cannot conclude another box's assignment."""
    facts = read_run(cfg, box, run_dir, sha)
    if isinstance(facts, Refusal):
        return facts
    refused = from_run_refusal(facts, run_dir, box, sha) or held_request_refusal(facts, run_dir, request)
    if refused is not None:
        return refused
    code, wt, head, record = facts["exit"], facts["wt"], facts["whead"], facts["pair"]
    if not SHA40.fullmatch(head):
        return Refusal(f"FROM-RUN REFUSED: unreadable HEAD {head!r} of {shown(wt)} from {box}", 1)
    # test-run.sh's exit vocabulary: 142 the cap, 129/130/137/143 a signal; every other nonzero
    # (dune's own 1, a refused invocation, 126/127 toolchain) is a failed run. A hold's is its
    # outcome (``record_verdict``).
    kind, verdict = record_verdict(facts)
    if not evidence:
        ended = f" ({facts['outcome']})" if facts["held"] == "1" else ""
        evidence = f"{kind} {run_dir} on {box}: exit {code}{ended} published, no process remains"
    if record == "both":
        evidence += f"; launched at {sha} on a clean tree (the record's head and dirty)"
    else:
        evidence += (
            "; the record has no head or dirty (a run before test-run.sh recorded them, or outside"
            f" a checkout), so the revision is {sha} as reported by the worker"
        )
    if head != sha:
        evidence += f"; checkout head is now {head}"
    return Payload(
        compact(
            {
                "request_id": request,
                "evidence": evidence,
                "observed_sha": sha,
                "remote_checkout": wt,
                # The --from-run form's handle, a hold's record too: closeout's replay keys on it.
                "handle": "test-run:" + basename(run_dir),
                "log": run_dir + "/log",
                "verdict": verdict,
                "execution_host": box,
            }
        )
    )


BG_RUN_KEYS = ("wait", "log", "sentinel", "refusal", "request", "hold", "made", "end")


def bg_run_facts(text: str) -> dict[str, str] | None:
    """FROM_BG_RUN's facts by key, or None for anything but its own shape, a fail-closed reading:
    the keys it prints, each once and in its order, ``said`` last and whole, every other value one
    line of its own vocabulary (a sentinel is a whole SENTINEL, and read only beside wait's 0)."""
    if text == "dir=0":
        return {"dir": "0"}
    if text == "dir=1\nscratch=0":
        return {"dir": "1", "scratch": "0"}
    lines, cut, said = text.partition("\nsaid=")
    rows = lines.split("\n")
    if not cut or rows[0] != "dir=1" or len(rows) != 1 + len(BG_RUN_KEYS) or "\n" in said:
        return None
    if not all(row.startswith(key + "=") for key, row in zip(BG_RUN_KEYS, rows[1:])):
        return None
    facts = {key: row[len(key) + 1 :] for key, row in zip(BG_RUN_KEYS, rows[1:])}
    sentinel = facts["sentinel"]
    if not (re.fullmatch(r"0|[1-9][0-9]*", facts["wait"]) and facts["log"] in ("0", "1") and facts["made"] in ("0", "1")
            and facts["end"] in ("", "slot", "dropped")
            and (sentinel == "" or (facts["wait"] == "0" and facts["log"] == "1"
                                    and re.fullmatch(SENTINEL, sentinel) is not None))):  # fmt: skip
        return None
    if facts["end"] and (facts["wait"] != "0" or facts["log"] != "1" or sentinel):
        return None
    if facts["refusal"] and not (facts["wait"] == "0" and facts["log"] == "1"
                                 and facts["refusal"].startswith(tuple(SLOT_REFUSALS))):
        return None
    if facts["request"] not in ("", "!", "?") and not re.fullmatch(r":.+", facts["request"]):
        return None
    if not re.fullmatch(r"(self|[1-9][0-9]*:.+)?", facts["hold"]):
        facts["hold"] = ""  # a note on the evidence, never a refusal (THE HOLD RECORD UNDER IT)
    facts.update(dir="1", said=said)
    return facts


def run_request(facts: dict[str, str]) -> tuple[str, str]:
    """THE RUN'S REQUEST's reading of FROM_BG_RUN's ``request`` fact: ``("id", <the id>)``, or
    ``("none", "")`` when nothing is at the path (also for a reading that has no such fact: no
    directory, no scratch file), ``("irregular", "")`` or ``("malformed", "")``."""
    value = facts.get("request", "")
    if value.startswith(":"):
        return "id", value[1:]
    return {"": "none", "!": "irregular"}.get(value, "malformed"), ""


def request_words(facts: dict[str, str]) -> str:
    """How a refusal words a directory's ``request`` reading."""
    kind, named = run_request(facts)
    return {"id": f"names {shown(named)}", "none": "none", "irregular": "not a regular file"}.get(kind, "malformed")


def request_refusal(facts: dict[str, str], run_dir: str, box: str, request: str) -> Refusal | None:
    """THE RUN'S REQUEST's refusals for the directory ``--from-bg-run`` concludes from: a ``request``
    file that is no regular file, a malformed one, and one naming another id than ``request``."""
    kind, named = run_request(facts)
    if kind == "none" or (kind == "id" and named == request):
        return None
    if kind == "id":
        why = f"{shown(run_dir)} on {box} is request {shown(named)}'s run (its request file names it), not {shown(request)}'s"
    elif kind == "irregular":
        why = f"{shown(run_dir + '/request')} on {box} is not a regular file"
    else:
        why = f"{shown(run_dir + '/request')} on {box} is not one line naming a request"
    return Refusal(f"FROM-BG-RUN REFUSED: {why}; nothing concluded", 1)


def dirty_hold(facts: dict[str, str]) -> tuple[str, str] | None:
    """THE HOLD RECORD UNDER IT's reading: the record's name and the count its ``dirty`` lists."""
    count, found, name = facts.get("hold", "").partition(":")
    return (name, count) if found else None


# The clause, as a retry finds it in the evidence that landed: no text of the record's is in it.
DIRTY_HOLD = re.compile(r"; a hold record in it lists [0-9]+ uncommitted path\(s\) at launch")


def dirty_hold_clause(facts: dict[str, str], evidence: str, record: dict[str, Any] | None) -> str:
    """The clause THE HOLD RECORD UNDER IT adds after ``evidence``, or nothing. Of a concluded
    ``record`` whose evidence opens with ``evidence``, what landed there stands (THE RETRY RULE)."""
    landed = None if record is None else retried(record, evidence=lambda said: said.startswith(evidence))
    if landed is not None:
        kept = DIRTY_HOLD.match(cast(str, landed["evidence"]), len(evidence))
        return kept.group() if kept else ""
    found = dirty_hold(facts)
    return f"; a hold record in it lists {found[1]} uncommitted path(s) at launch" if found else ""


def hold_record_refusal(facts: dict[str, str], run_dir: str) -> Refusal | None:
    """The refusal of a directory that is a hold's own record, asked before anything a bg-run.sh
    directory's files would mean in it. One wait reads as ended (0, 7) concludes as it always did."""
    if facts.get("hold") != "self" or facts["wait"] in ("0", "7"):
        return None
    return Refusal(f"FROM-BG-RUN REFUSED: {shown(run_dir)} is an `execution hold --record` record, not a bg-run.sh directory:"
                   " --from-run reads it", 1, True)


def bg_run_verdict(facts: dict[str, str], run_dir: str, box: str) -> bgrun.Verdict | Refusal:
    """What ``--from-bg-run`` makes of FROM_BG_RUN's facts: wait's verdict when it concludes (an rc
    with a log, or STOPPED), else the refusal -- no directory, no scratch file, a line that states
    no verdict or not the exit's, RUNNING, STARTING, DIED, an rc with no log."""
    if facts["dir"] == "0":
        return Refusal(f"FROM-BG-RUN REFUSED: no run directory {run_dir} on {box}", 1, True)
    if "scratch" in facts:
        return Refusal(f"FROM-BG-RUN REFUSED: cannot create a scratch file on {box}", 1)
    wrc, said = facts["wait"], facts["said"]
    # The line is read by the one grammar (ludics.bgrun): its first word, which must be the exit's,
    # so a run long finished reads `rc=<n> (finished earlier, at ...)` as rc=<n>.
    verdict = bgrun.parse(said, int(wrc))
    no_record = False
    if verdict is None:
        why = f"bg-run.sh wait exit {wrc}: {said}"
    elif verdict.word is bgrun.Word.RUNNING:
        why = f"bg-run.sh wait: RUNNING -- {run_dir} has no rc and its task or command is alive; conclude once it finishes"
    elif verdict.word is bgrun.Word.STARTING:
        why = f"bg-run.sh wait: STARTING -- no task has published a pid in {run_dir} (never started, or not yet)"
        no_record = facts["made"] == "0"
    elif verdict.word is bgrun.Word.DIED:
        # DIED is never a conclusion: bg-run.sh's header names a window where it is wrong (a wrapper
        # killed alone before its command published `cpid`), and no pause bounds how late the
        # command may still publish and run. The coordinator checks for the run's processes itself.
        # Nor does it say how the task ended: a full volume loses a finished command's rc as a kill
        # does (THE LOST RESULT there), so wait's line is given whole, with what it adds about that.
        why = (f"bg-run.sh wait: {said} -- the task ended with no exit status published; bg-run cannot rule out"
               " a command that outlived it unpublished, so make sure no process of the run remains, then conclude"
               " it with a JSON payload (cancelled)")
    elif verdict.word is bgrun.Word.RC and facts["log"] != "1":
        why = f"{run_dir} has an rc but no log"
    else:
        # STOPPED is a conclusion: the stop signalled the run's whole group, a command that had not
        # yet published cpid included, and wait reads it only once no member of that group is left.
        # What it cannot see is a process that left the group itself (bg-run.sh's header, on stop).
        return verdict
    return Refusal(f"FROM-BG-RUN REFUSED: {why}", 1, no_record)


def bg_run_boxes(cfg: Config, record: dict[str, Any], host: str, named: str) -> tuple[str, ...]:
    """THE BOX THAT HOLDS IT (#1043): the boxes ``--from-bg-run`` looks for its directory on. A
    named ``--box`` alone; without one, the execution host and, when it is another box of the
    roster (or this one), the request's ``agent_host``, where a native worker's ``bg-run.sh spawn``
    of an ``execution leg`` leaves the directory. An agent host outside the roster is not read."""
    if named:
        return (named,)
    agent = jq_text(field(record, "request", "agent_host"))
    if agent and fleet_name(cfg, agent) != fleet_name(cfg, host) and (in_roster(cfg, agent) or is_local(cfg, agent)):
        return (host, agent)
    return (host,)


def read_bg_run(cfg: Config, run_dir: str, box: str, bgrun_path: str) -> dict[str, str] | Refusal:
    """FROM_BG_RUN's facts for the directory on the box, or the refusal of an unreadable reading."""
    script = prelude(cfg, box) + FROM_BG_RUN_HEAD + carried_bg_run(bgrun_path) + FROM_BG_RUN_TAIL
    done = run_on(cfg, box, script, [run_dir], capture=True)
    if done.unreachable:
        return Refusal(not_reached(done, "FROM-BG-RUN", box, ": nothing concluded"), 4)
    text = substitution(done.out)
    facts = bg_run_facts(text) if done.rc == 0 else None
    if facts is None:
        return Refusal(f"FROM-BG-RUN REFUSED: unreadable run facts from {box} (exit {done.rc}): {text}", 1)
    return facts


def locate_bg_run(
    cfg: Config, run_dir: str, boxes: Sequence[str], bgrun_path: str, request: str = "", *, require_unique: bool = False,
    retry: str = "",
) -> tuple[str, dict[str, str], str] | Refusal:
    """The one box of ``boxes`` (``bg_run_boxes``') that holds the directory, its facts, and the
    other box that holds the same path, when THE RUN'S REQUEST settled it (else empty). Every box
    is read, so a path present on two is refused, never concluded from either -- unless exactly one
    of the two is bound to ``request`` by its ``request`` file and ``require_unique`` is false. A
    box that does not answer or reads unreadable refuses, so the other's directory is never taken
    alone."""
    found: list[tuple[str, dict[str, str]]] = []
    for box in boxes:
        facts = read_bg_run(cfg, run_dir, box, bgrun_path)
        if isinstance(facts, Refusal):
            if len(boxes) > 1 and require_unique:
                facts = Refusal(f"{facts.text} (looked for {shown(run_dir)} on {' and '.join(boxes)})", facts.rc)
            elif len(boxes) > 1:
                facts = Refusal(f"{facts.text} (no --box: {run_dir} is looked for on {' and '.join(boxes)};"
                                " --box <box> reads that box alone)", facts.rc)
            return facts
        if len(boxes) == 1:
            return box, facts, ""
        if facts["dir"] != "0":
            found.append((box, facts))
    if len(found) > 1:
        bound = [(box, facts) for box, facts in found if request and run_request(facts) == ("id", request)]
        if len(bound) == 1 and not require_unique:
            box, facts = bound[0]
            return box, facts, next(other for other, _ in found if other != box)
        named = ""
        if any(run_request(facts)[0] != "none" for _, facts in found):
            named = " (its request file: " + ", ".join(f"on {box} {request_words(facts)}" for box, facts in found) + ")"
        diagnostic = f"FROM-BG-RUN REFUSED: a run directory {shown(run_dir)} is on both {' and '.join(boxes)}{named}"
        if require_unique:
            if not bound:
                return Refusal(f"{diagnostic}; neither copy binds request {shown(request)}", 1)
            return AmbiguousBgRun(f"{diagnostic}; " + (retry or "choose the run's box with execution conclude --from-bg-run"
                                  f" {shown(run_dir)} --request {shown(request)} --box <box> --observed-from <checkout>,"
                                  " then retry board close"), 1)
        return Refusal(f"{diagnostic}; --box <box> names the one whose run it is; nothing concluded", 1)
    if not found:
        return Refusal(f"FROM-BG-RUN REFUSED: no run directory {run_dir} on {' or '.join(boxes)}", 1, True)
    return found[0][0], found[0][1], ""


def conclude_from_bg_run(
    cfg: Config,
    run_dir: str,
    request: str,
    box: str,
    host: str,
    sha: str,
    checkout: str,
    evidence: str,
    bgrun_path: str,
    source: str = REPORTED,
    *,
    also: str = "",
    require_bound: bool = False,
    record: dict[str, Any] | None = None,
) -> Conclusion:
    """The conclude payload read off a bg-run.sh directory. The verdict mapping:
      - immediate slot refusals prove non-launch; other sentinel-less fours need EXIT 4's slot receipt;
      - the code is the runner's own sentinel when the log carries one and it is nonzero, else rc --
        so a pass needs BOTH rc 0 and no nonzero sentinel;
      - 0 pass; 124 (timeout(1)) and 142 (test-run.sh's cap) timeout; 129/130/137/143 (a signal)
        cancelled; anything else fail;
      - bg-run's STOPPED (``bg-run.sh stop`` ended the run, and no process of it is left) is
        cancelled: the run was ended on purpose, and the log's sentinel is not read;
      - bg-run's DIED is refused, not mapped, as are RUNNING and STARTING (``bg_run_verdict``).
    The read box need not be the execution host (a trip driven over ssh leaves its directory on
    the box that drove it), so the payload carries no ``execution_host`` binding, and the log and
    handle name the box read, ``<box>:<path>``. ``also``, a second box, is looked on too
    (``locate_bg_run``): the conclusion reads the one of the two that holds the directory, or, where
    both do, the one THE RUN'S REQUEST binds to ``request``. A directory whose ``request`` file is
    malformed or names another request is refused (``request_refusal``) before its verdict is read.
    Board close sets ``require_bound`` to require both a unique location and a request file naming
    its standing record. The binding and verdict come from the same reading. ``record`` is the
    request's, for a caller that may be retrying a conclusion that landed."""
    boxes = (box, also) if also and also != box else (box,)
    located = locate_bg_run(cfg, run_dir, boxes, bgrun_path, request, require_unique=require_bound)
    if isinstance(located, Refusal):
        return located
    box, facts, beside = located
    unbound = hold_record_refusal(facts, run_dir) or request_refusal(facts, run_dir, box, request)
    if unbound is not None:
        return unbound
    # Absent directories and scratch failures keep bg_run_verdict's own diagnostics.
    if require_bound and "request" in facts and run_request(facts)[0] == "none":
        return Refusal(f"FROM-BG-RUN REFUSED: {shown(run_dir)} on {box} has no request file binding it to {shown(request)}", 1)
    read = bg_run_verdict(facts, run_dir, box)
    if isinstance(read, Refusal):
        return read
    if read.word is bgrun.Word.RC and any(
            read.status in statuses and facts["refusal"].startswith(prefix) for prefix, statuses in SLOT_REFUSALS.items()):
        # No revision ran. Keep user evidence, but never let it erase why nothing launched.
        note = f"bg-run {run_dir} on {box}: {facts['refusal']}; batch not launched"
        return Payload(compact({"request_id": request, "verdict": "not-launched",
                                "log": f"{box}:{run_dir}/log",
                                "evidence": f"{evidence}; {note}" if evidence else note}))
    if read.word is bgrun.Word.RC and read.status == 4 and not facts["sentinel"] and (box != host or facts["end"] != "slot"):
        return Refusal(f"FROM-BG-RUN REFUSED: {shown(run_dir)} on {box}: rc=4 without a final runner sentinel or completed slot"
                       f" receipt; a runner may still be live on {host}. For an unsent leg try execution conclude"
                       f" --unreached-leg {shown(run_dir)} --request {shown(request)} --box {box}. Otherwise check {host}"
                       " for the run before retrying; once it ends, conclude by JSON from the log and actual revision"
                       " (not-launched only if nothing ran)", 1)
    if read.word is bgrun.Word.STOPPED:
        verdict = "cancelled"
        note = f"bg-run {run_dir} on {box}: STOPPED by bg-run.sh stop before the command returned, no process of it left"
    else:
        # rc's status as the line spells it (a leading zero is no pass), and the sentinel beside it.
        code, sentinel = facts["said"].partition(" ")[0].removeprefix("rc="), facts["sentinel"]
        note = f"bg-run {run_dir} on {box}: rc={code}"
        if facts["end"] == "slot":
            note += ", completed slot receipt"
        if sentinel:
            scode = sentinel.rsplit("exit: ", 1)[-1]
            note += f", runner sentinel '{sentinel}'"
            if scode != "0":
                code = scode
        verdict = run_verdict(code, timeout_codes=("124", "142"))
        note += "; the command returned"
    if not evidence:
        evidence = f"{note}; revision {sha} {source}"
    elif source != REPORTED:
        evidence += f"; revision {sha} {source}"
    if box != host:
        evidence += f"; directory read on {box}, which drove the run on {host}"
    if run_request(facts) == ("id", request):
        evidence += f"; its request file binds {run_dir} on {box} to {request}"
    if beside:
        evidence += f"; no --box: looked for on {' and '.join(boxes)}, found on both, concluded from {box}, the one bound to it, not from {beside}"
    elif len(boxes) > 1:
        evidence += f"; no --box: looked for on {' and '.join(boxes)}, found on {box} alone"
    clause = dirty_hold_clause(facts, evidence, record)
    evidence += clause
    if clause and (found := dirty_hold(facts)):
        aside(f"HOLD RECORD DIRTY {request}: {shown(f'{run_dir}/{found[0]}')} on {box} lists {found[1]} uncommitted path(s)"
              " at launch")
    return Payload(
        compact(
            {
                "request_id": request,
                "evidence": evidence,
                "observed_sha": sha,
                "remote_checkout": checkout,
                "handle": f"bg-run:{box}:{run_dir}",
                "log": f"{box}:{run_dir}/log",
                "verdict": verdict,
            }
        )
    )


# The states a record a leg can run under is in (leg.py's ``run_leg``; idleleg.py names only such legs).
DISPATCHED = ("launching", "running", "uncertain")

HANDBACK_VERDICTS = ("pass", "fail", "timeout", "cancelled")  # not-launched names no run, so no observed_sha

# Far side of THE UNUSED LEG, on the execution host, after the prelude and leg.WORKTREE. Arg: the
# record's checkout. Prints one `leg=` line and exits 0: `unused` when nothing is at the path and no
# leg ever opened its lock, else what it found (`present`, `unresolved`, `locked`). The path is read
# without its trailing separators (the registry keeps a checkout as spelled, `wt/` too): with one, a
# dangling link is neither `-e` nor `-L`, and would read as nothing there.
LEG_UNUSED = r"""co="$1"
while [ "$co" != / ] && [ "${co%/}" != "$co" ]; do co=${co%/}; done
if [ -e "$co" ] || [ -L "$co" ]; then printf 'leg=present\n'; exit 0; fi
key=$(canon "$co") || { printf 'leg=unresolved\n'; exit 0; }
lock=$(leg_lock_file "$key")
if [ -e "$lock" ] || [ -L "$lock" ]; then printf 'leg=locked\n'; exit 0; fi
printf 'leg=unused\n'
"""


def unused_leg(cfg: Config, record: dict[str, Any], request: str, host: str, checkout: str, evidence: str) -> str | None:
    """THE UNUSED LEG (the header): the ``not-launched`` payload of a standing leg no batch ran
    under, or None for every other record, which is read as before."""
    agent = field(record, "request", "agent_host")
    if not (isinstance(agent, str) and agent and agent != host):
        return None
    lead = f"{evidence}; standing leg never used: "
    log = f"none: no leg ran under {request}"
    landed = retried(record, {"request_id": request, "verdict": "not-launched", "log": log}, lambda said: said.startswith(lead))
    if landed is not None:
        return json.dumps(landed, separators=(",", ":"), ensure_ascii=False)
    if record.get("state") == "concluded":
        return None
    from ludics.fleetworker.leg import WORKTREE  # leg.py imports this module

    done = run_on(cfg, host, prelude(cfg, host) + WORKTREE + LEG_UNUSED, [checkout], capture=True)
    if done.unreachable or done.rc != 0 or facts_of(substitution(done.out), "leg") != "unused":
        return None
    found = f"no worktree {checkout} on {host}, and no leg ever opened its lock"
    err(f"STANDING LEG UNUSED {request}: {found}; concluded not-launched")
    return compact({"request_id": request, "verdict": "not-launched", "log": log, "evidence": f"{lead}{found}"})


# Far side of THE UNREACHED LEG on the box that holds the run directory. Args: the directory, then the
# receipt lines it may hold, one per stage. Prints one `unsent=` line: the 1-based index of the line
# `<dir>/unsent` is byte for byte (its newline included), 0 when nothing is at the path, `!` for a
# link or anything but a regular file, `?` for a file that is none of them.
UNSENT = r"""f="$1/unsent"; shift
if [ -L "$f" ] || { [ -e "$f" ] && [ ! -f "$f" ]; }; then printf 'unsent=!\n'; exit 0; fi
[ -e "$f" ] || { printf 'unsent=0\n'; exit 0; }
i=0
for line in "$@"; do
  i=$((i + 1))
  if printf '%s\n' "$line" | cmp -s - "$f"; then printf 'unsent=%s\n' "$i"; exit 0; fi
done
printf 'unsent=?\n'
"""
UNREACHED_LEAD = "an unreached leg: "


def log_box(cfg: Config, box: str) -> str:
    """THE UNREACHED LEG's one test of a box the log may name: its fleet name, or '' when it has none
    here (``local`` on a box with no FLEET_LOCAL_BOX names whichever box reads it)."""
    name = fleet_name(cfg, box)
    return "" if name == "local" else name
UNREACHED_USAGE = "execution conclude --unreached-leg <run-dir> --request <id> [--box <box>]"


def conclude_unreached_leg(
    cfg: Config, run_dir: str, request: str, record: dict[str, Any], host: str, named: str, bgrun_path: str
) -> Conclusion:
    """THE UNREACHED LEG (the header): the ``not-launched`` payload of a request no leg of which was
    released, read off the bg-run directory of the leg that reported it, or the refusal naming the
    clause that does not hold."""
    from ludics.fleetworker.leg import RECEIPT_STAGES, RECEIPT_VERSION  # leg.py imports this module

    def refused(why: str) -> Refusal:
        return Refusal(f"UNREACHED-LEG REFUSED: {why}; nothing concluded", 1)

    retry = (f"name the box that holds it: execution conclude --unreached-leg {shown(run_dir)}"
             f" --request {shown(request)} --box <box>")
    if named and not is_local(cfg, named):
        check_box(cfg, named)  # a named box is the transport's even when nothing is read (a replay)
    if named and not log_box(cfg, named):
        return Refusal(f"UNREACHED-LEG REFUSED: --box {shown(named)} has no fleet name here (FLEET_LOCAL_BOX), and the"
                       " log names its box by one; name the box itself; nothing concluded", 2)
    # THE RETRY RULE: a landed log on a box this call would read (the one named, else any it looks on).
    boxes = [named] if named else list(bg_run_boxes(cfg, record, host, ""))
    landed = retried(record, {"request_id": request, "verdict": "not-launched", "unreached_leg": True})
    log = landed.get("log") if landed is not None else None
    if landed is not None and any(b and log == f"{b}:{run_dir}/log" for b in (log_box(cfg, b) for b in boxes)):
        return Payload(json.dumps(landed, separators=(",", ":"), ensure_ascii=False))
    why = unreached_refusal(record)
    if why:
        return refused(why)
    located = locate_bg_run(cfg, run_dir, bg_run_boxes(cfg, record, host, named), bgrun_path, request,
                            require_unique=True, retry=retry)
    if isinstance(located, Refusal):
        if named or isinstance(located, AmbiguousBgRun):
            return located
        return Refusal(f"{located.text}; {retry}", located.rc)
    where, facts, _ = located
    box = log_box(cfg, where)
    if not box:
        return refused(f"the run's box {shown(where)} has no fleet name here (FLEET_LOCAL_BOX), and the log names its"
                       " box by one; name the box itself with --box")
    if facts["dir"] == "0":
        return refused(f"no run directory {shown(run_dir)} on {box}")
    if run_request(facts) != ("id", request):
        return refused(f"{shown(run_dir)} on {box} has no request file naming {shown(request)} ({request_words(facts)})")
    read = bg_run_verdict(facts, run_dir, box)
    if isinstance(read, Refusal):
        return read
    if read.word is not bgrun.Word.RC or read.status != 4:
        return refused(f"{shown(run_dir)} on {box} reads {facts['said']}, not rc=4")
    if facts["end"]:
        return refused(f"{shown(run_dir)} on {box} records a completed slot or a dropped leg: a runner may have started")
    if facts["sentinel"]:
        return refused(f"{shown(run_dir)} on {box} carries a runner sentinel ({facts['sentinel']}): a runner ran")
    lines = [f"{RECEIPT_VERSION} {request} {host} {stage}" for stage in RECEIPT_STAGES]
    said = run_on(cfg, where, UNSENT, [run_dir, *lines], capture=True)
    if said.unreachable:
        return Refusal(not_reached(said, "UNREACHED-LEG", box, ": its run directory cannot be read; nothing concluded"), 4)
    found = facts_of(substitution(said.out), "unsent")
    if said.rc != 0 or not re.fullmatch(r"[1-9][0-9]*", found) or int(found) > len(lines):
        what = {"0": "none", "!": "not a regular file", "?": "not this request's receipt for its host"}.get(found, "unreadable")
        return refused(f"{shown(run_dir + '/unsent')} on {box} is {what}: no receipt that the leg sent {host} nothing that runs")
    stage = RECEIPT_STAGES[int(found) - 1]
    evidence = (f"{UNREACHED_LEAD}bg-run {run_dir} on {box}: rc=4, no runner sentinel, its leg's receipt says it sent"
                f" {host} nothing that runs (stage {stage}); no leg of {request} was released (THE RELEASE)")
    return Payload(json.dumps({"request_id": request, "verdict": "not-launched", "log": f"{box}:{run_dir}/log",
                               "evidence": evidence, "unreached_leg": True}, separators=(",", ":"), ensure_ascii=False))


def unreached_leg_payload(cfg: Config, args: list[str]) -> str:
    run_dir = run_dir_arg(args, "--unreached-leg", "the box that holds it")
    run_dir = run_dir.rstrip("/") or "/"
    values = flag_values(args[3:], ("--request", "--box"), UNREACHED_USAGE)
    request = values.get("--request", "")
    if not request:
        die("execution conclude --unreached-leg: --request <id> required")
    bgrun = bg_run_path(cfg)
    if not (_nonempty(bgrun) and os.access(bgrun, os.R_OK)):
        die(f"execution conclude --unreached-leg: missing {bgrun}")
    check_identity(cfg)
    done = listing(cfg)
    if done.unreachable:
        cli.say(not_reached(done, "EXECUTION", cfg.anchor, f": cannot read request {request}'s record"))
        raise cli.Exit(4)
    if done.rc != 0:
        cli.say(substitution(done.out))
        cli.say("EXECUTION REFUSED: the anchor's registry could not be read")
        raise cli.Exit(1)
    record = record_of(records_of(done.out) or [], request)
    host = "" if record is None else jq_text(field(record, "request", "execution_host"))
    if not host or record is None:
        cli.say(f"EXECUTION REFUSED: unknown request_id {request} (no execution host to name the leg's)")
        raise cli.Exit(1)
    return concluded(conclude_unreached_leg(cfg, run_dir, request, record, host, values.get("--box", ""), bgrun))


NEVER_STARTED_USAGE = "execution conclude <id> --never-started"


def never_started_payload(cfg: Config, args: list[str]) -> str:
    """``conclude <id> --never-started``: THE NEVER-STARTED REQUEST (the header)."""
    if len(args) != 3 or args[2] != "--never-started" or not args[1] or args[1].startswith("-"):
        die(NEVER_STARTED_USAGE)
    request = args[1]
    check_identity(cfg)
    record = record_to_check(cfg, request)
    if record is None:
        cli.say(f"EXECUTION REFUSED: unknown request_id {shown(request)}; nothing concluded")
        raise cli.Exit(1)
    fields = {"request_id": request, "verdict": "not-launched", "log": "none: never started", "never_started": True}
    landed = retried(record, fields)
    if landed is not None:
        return json.dumps(landed, separators=(",", ":"), ensure_ascii=False)
    why = unreached_refusal(record, "never_started")
    if why:
        cli.say(f"NEVER-STARTED REFUSED: {why}; nothing concluded. A run is concluded from its record (--from-run,"
                " --from-bg-run, --standing-handback); where a log shows that nothing ran, conclude a JSON payload of"
                " request_id, verdict not-launched, log and evidence")
        raise cli.Exit(1)
    evidence = (f"never started, by the coordinator's word; the record was {jq_text(record.get('state'))}, with no run's"
                " field, opened hold or released leg on it")
    return json.dumps({**fields, "evidence": evidence}, separators=(",", ":"), ensure_ascii=False)


def standing_run_clause(facts: dict[str, str], run_dir: str, host: str, request: str) -> tuple[str, str] | Refusal:
    """A standing hand-back's run record: its verdict, and the evidence clause that records what
    ``from_run_refusal`` would have refused it for. ``run_unfinished``'s refusals stand, and so does
    a held record's binding to another request (``held_request_refusal``): every reader of a run
    record for ``request`` -- this hand-back and closeout's no-PR close -- goes through here."""
    unfinished = run_unfinished(facts, run_dir, host) or held_request_refusal(facts, run_dir, request)
    if unfinished is not None:
        return unfinished
    code, dirty = facts["exit"], facts["dirty"]
    kind, verdict = record_verdict(facts)
    clause = f"last batch: {kind} {run_dir} on {host}, exit {code} ({verdict})"
    if facts["pair"] == "both":
        clause += f", launched at {facts['launched']}{REL[facts['rel']]}"
        clause += f" over {dirty} uncommitted path(s) its dirty lists" if dirty != "0" else " on a clean tree"
    else:
        clause += ", its record naming no launch revision (no head or dirty)"
    if facts["gone"] == "1":
        clause += f"; its recorded worktree {facts['wt']} is gone"
    return verdict, clause


def handback_lead(evidence: str, checkout: str, host: str, unchecked: str = "") -> str:
    """A hand-back's evidence lead; ``unchecked`` is THE CHECKOUT's note for a record naming none."""
    return f"{evidence}; standing hand-back, observed_sha read as HEAD of {checkout} on {host}{unchecked}"


def handback_handle(request: str, run_dir: str) -> tuple[str, str]:
    """A standing hand-back's handle and log: the run record's, or the hand-back's own."""
    if not run_dir:
        return f"standing-handback:{request}", "none: no run record named (the evidence is the hand-back's)"
    return "test-run:" + basename(run_dir), run_dir + "/log"


def recorded_handback(
    record: dict[str, Any], request: str, checkout: str, host: str, evidence: str, run_dir: str, verdict: str
) -> str | None:
    """THE RETRY RULE for a hand-back: the recorded conclusion, when this call names its request,
    checkout, record (or none), evidence and any --verdict. Re-read, the run record could describe a
    worktree removed or a history rewritten since. None for anything else, which composes afresh."""
    handle, log = handback_handle(request, run_dir)
    fields = {"request_id": request, "handle": handle, "log": log, "remote_checkout": checkout}
    if verdict:
        fields["verdict"] = verdict
    lead = handback_lead(evidence, checkout, host, unchecked_clause(record)) + "; "
    landed = retried(record, fields, lambda said: said.startswith(lead))
    return None if landed is None else json.dumps(landed, separators=(",", ":"), ensure_ascii=False)


HANDBACK_SOURCE = "the worker's hand-back"
NO_RUN_LOG = "none: no run record named"  # the log of a verdict no hand-back stated (board close --cancelled)


def standing_handback(
    request: str, host: str, checkout: str, head: str, evidence: str, verdict: str, run: tuple[str, str] | None,
    unchecked: str = "", stated_by: str = HANDBACK_SOURCE,
) -> str:
    """The payload of ``conclude --standing-handback``: ``run`` is the record's directory and
    evidence clause, or None when the verdict stands alone, as ``stated_by`` reports it (board
    close's ``--cancelled`` names itself, ludics#1697, and its log then names no hand-back);
    ``unchecked`` is THE CHECKOUT's note for a record naming none."""
    evidence = handback_lead(evidence, checkout, host, unchecked)
    handle, log = handback_handle(request, run[0] if run else "")
    if run is None:
        evidence += f"; verdict {verdict} as {stated_by} reports it, no run record named"
        if stated_by != HANDBACK_SOURCE:
            log = NO_RUN_LOG
    else:
        evidence += "; " + run[1]
    data = {"request_id": request, "evidence": evidence, "observed_sha": head, "remote_checkout": checkout,
            "handle": handle, "log": log, "verdict": verdict, "execution_host": host}  # fmt: skip
    return compact(data)


def observed_head(cfg: Config, box: str, checkout: str) -> str | Refusal:
    """``--observed-from``: the checkout's HEAD, read on the box (the request's execution host)."""
    done = run_on(cfg, box, prelude(cfg, box) + OBSERVED_FROM, [checkout], capture=True)
    if done.unreachable:
        return Refusal(not_reached(done, "OBSERVED-FROM", box, ": nothing concluded"), 4)
    facts = substitution(done.out)
    if done.rc != 0:
        why = {"missing": f"no checkout {shown(checkout)} on {box}",
               "headless": f"cannot read HEAD of {shown(checkout)} on {box} (not a git checkout, or no commit yet)"}
        said = facts_of(facts, "checkout")
        if done.rc == 1 and said in why:
            return Refusal(f"OBSERVED-FROM REFUSED: {why[said]}", 1)
        return Refusal(facts or f"OBSERVED-FROM REFUSED: exit {done.rc} reading {shown(checkout)} on {box}", 1)
    head = facts_of(facts, "head")
    if not revision.OBJECT_ID.fullmatch(head):
        return Refusal(f"OBSERVED-FROM REFUSED: unreadable HEAD of {shown(checkout)} from {box}: {facts}", 1)
    dirty_warning(box, checkout, facts_of(facts, "dirty"))
    return head


def dirty_warning(box: str, checkout: str, dirty: str) -> None:
    """THE LEFTOVER WARNING (ludics-lite#732): a checkout a conclusion reads that is not clean -- a
    golden promoted on the GPU box after its last run, an edit made over ssh -- is named on stderr,
    so the conclusion's caller learns it before close-out removes the worktree and its edits with it,
    and before the next ``execution leg`` there sets it aside. It warns and never refuses: what is left
    after a run does not change that run's verdict, and a run launched over edits is the run record's
    to judge (``from_run_refusal``), not this read's. Its boundary: what ``git status --porcelain``
    lists (tracked changes and untracked files git does not ignore), read once, at this call; ignored
    files (a build tree) are not read, and a conclusion's retry that reuses its landed SHA reads no
    checkout and so warns about nothing. It stays out of the payload, which a retry must compose
    identically."""
    if not dirty:
        return
    count = "its status could not be read" if dirty == "unreadable" else f"it has {dirty} uncommitted path(s)"
    where = shown(checkout)
    sys.stdout.flush()
    sys.stderr.write(
        f"OBSERVED-FROM WARNING: {where} on {box} is not clean: {count} (`git -C {where} status` there)."
        " Revert or commit them (a promotion made on the box belongs in the branch, not left there):"
        " an `execution leg` sets aside or refuses a worktree that is not clean, and removing the worktree discards them\n"
    )
    sys.stderr.flush()


def retried(
    record: dict[str, Any], fields: Mapping[str, Any] | None = None, evidence: Callable[[str], bool] | None = None
) -> dict[str, Any] | None:
    """THE RETRY RULE, one implementation for every conclude form (ludics-lite#657): a record already
    concluded is a conclusion's earlier call having landed with its answer lost, so a call that
    MATCHES what landed gets the landed payload back, to compose the registry's identical retry
    however the box, the checkout or the run record have changed since. The call matches when every
    one of ``fields`` equals the landed payload's and, given ``evidence``, the landed evidence is a
    string it accepts; a further check is one more field (or one more predicate here). None when the
    record is not concluded or the call does not match: the caller composes afresh, and the
    registry refuses anything but an identical payload for a concluded record."""
    if record.get("state") != "concluded":
        return None
    history: Any = record.get("history")
    last: Any = cast(list[Any], history)[-1] if isinstance(history, list) and history else None
    data: Any = cast(dict[str, Any], last).get("data") if isinstance(last, dict) else None
    if not isinstance(data, dict):
        return None
    landed = cast(dict[str, Any], data)
    if any(landed.get(key) != value for key, value in (fields or {}).items()):
        return None
    said = landed.get("evidence")
    if evidence is not None and not (isinstance(said, str) and evidence(said)):
        return None
    return landed


def same_checkout(a: str, b: str) -> bool:
    """THE CHECKOUT's comparison: byte-equal once trailing separators are dropped, nothing else."""
    return a.rstrip("/\\") == b.rstrip("/\\")


def recorded_checkout(record: dict[str, Any]) -> str:
    """The record's checkout (registry.py's THE CHECKOUT), or '' when it names none."""
    bound = record.get("checkout")
    return bound if isinstance(bound, str) else ""


def checkout_refusal(record: dict[str, Any], host: str, checkout: str) -> Refusal | None:
    """THE CHECKOUT (the header): ``--observed-from`` must be the record's own checkout, when it names one."""
    bound = recorded_checkout(record)
    if not bound or same_checkout(bound, checkout):
        return None
    return Refusal(
        f"EXECUTION REFUSED: --observed-from {shown(checkout)} is not {jq_text(record.get('request_id'))}'s recorded"
        f" checkout {shown(bound)} on {host} (ludics-lite#731: a conclusion reads its own worker's checkout); nothing concluded",
        1,
    )


def spelled(record: dict[str, Any], checkout: str) -> str:
    """THE CHECKOUT's one spelling: an admitted ``checkout`` is written as the record spells it, so
    a retry spelled with another trailing separator composes the same payload."""
    return recorded_checkout(record) or checkout


def unchecked_clause(record: dict[str, Any]) -> str:
    """THE CHECKOUT's note for a record that names none: '' when it names one."""
    if recorded_checkout(record):
        return ""
    return (f", --observed-from unchecked: {jq_text(record.get('request_id'))} records no checkout"
            " (reserved before ludics-lite#731, or none given)")


def observed_sha_of(cfg: Config, record: dict[str, Any], host: str, checkout: str) -> str | Refusal:
    """``--observed-from``'s SHA, once THE CHECKOUT admits ``checkout`` (before anything is read, and
    for a concluded record too: the landed conclusion passed the same check). Then THE RETRY RULE with
    no further check: the observed_sha the landed conclusion names stands, so a retry composes the
    same payload even once the checkout has moved on or been removed, and any other payload meets
    the registry's "already concluded" refusal."""
    refused = checkout_refusal(record, host, checkout)
    if refused is not None:
        return refused
    landed = retried(record)
    recorded = None if landed is None else landed.get("observed_sha")
    if isinstance(recorded, str) and recorded:
        return recorded
    return observed_head(cfg, host, checkout)


SKEW = timedelta(minutes=10)  # the clock difference allowed between the anchor and an execution host


def reserved_since(lines: list[dict[str, Any]], created: str, key: str = "at") -> tuple[list[dict[str, Any]], int]:
    """The snapshots taken since the reservation was made, and how many older ones were left out:
    a hold run under the id before it was reserved (a typo, an id reused later) is not this
    measurement's. ``key`` is the field that holds a line's time. ``SKEW`` is the boundary: an older snapshot within it is kept. A line or a
    record whose time does not parse is kept."""
    try:
        since = datetime.fromisoformat(created) - SKEW
    except ValueError:
        return lines, 0
    kept: list[dict[str, Any]] = []
    for line in lines:
        at = line.get(key)
        try:
            older = isinstance(at, str) and datetime.fromisoformat(at) < since
        except (ValueError, TypeError):
            older = False
        if not older:
            kept.append(line)
    return kept, len(lines) - len(kept)


@dataclass(frozen=True)
class SlotRecord:
    """SLOT_RECORD's answer: ``text`` None for no such file; ``cut`` when it is not known to be all of it."""

    path: str
    text: str | None
    cut: bool = False


def slot_record(cfg: Config, host: str, name: str, what: str) -> SlotRecord | str:
    """The file ``name`` of ``host``'s slot directory, or the clause saying that ``what`` is unread."""
    try:
        done = run_on(cfg, host, prelude(cfg, host) + SLOT_RECORD, [host, name], capture=True)
    except BoxRefused as refused:  # a host that left the roster: its record must still conclude
        return f"{what} unread on {host}: {' '.join(refused.message.split())}"
    if done.unreachable:
        return f"{what} unread: {no_answer(done, host)}"
    record = slot_record_of(done.out) if done.rc == 0 else None
    return f"{what} unread on {host}: exit {done.rc}, {done.out.partition('\n')[0][:200]!r}" if record is None else record


def slot_record_of(said: str) -> SlotRecord | None:
    """What SLOT_RECORD printed, or None for anything else."""
    first, _, rest = said.partition("\n")
    if not first.startswith(("path=", "none=")):
        return None
    path = first.split("=", 1)[1]
    if first.startswith("none="):
        return SlotRecord(path, None)
    if len(rest.encode("utf-8", "surrogateescape")) <= SLOT_RECORD_READ:
        return SlotRecord(path, rest)
    # The read may start mid-line: its first line is dropped whole.
    return SlotRecord(path, rest.partition("\n")[2], cut=True)


def gpu_record_evidence(cfg: Config, host: str, request: str, created: str = "") -> str:
    """THE CO-TENANT EVIDENCE: one clause for the conclusion's evidence, read on ``host``; only the
    snapshots taken since the reservation (``created``, its ``created_at``) count."""
    read = slot_record(cfg, host, os.path.basename(cotenants.record_path("", request)), "GPU co-tenant record")
    if isinstance(read, str):
        return read
    path = read.path
    if read.text is None:
        return (f"no GPU co-tenant record on {host} ({path}): the measurement ran under no"
                f" `execution hold --request {request}` there, or under one older than ludics-lite#566")
    cut = ""
    if read.cut:
        cut = f"only the record's last {SLOT_RECORD_READ} bytes were read, so the earliest snapshots are left out; "
    lines, older = reserved_since(cotenants.read_lines(read.text), created)
    if older:
        cut += f"{older} snapshot(s) older than the reservation left out; "
    return f"GPU co-tenants on {host} ({host}:{path}): {cut}{cotenants.summary(lines)}"


def batch_evidence(cfg: Config, host: str, request: str, checkout: str, created: str = "") -> str:
    """THE BATCH EVIDENCE: one clause for a standing conclusion's evidence, read on ``host``: the batches
    of the worker at ``checkout`` that ended since the reservation (``created``, its ``created_at``)."""
    read = slot_record(cfg, host, batchlog.NAME, "execution slot batch log")
    if isinstance(read, str):
        return read
    lines, _ = reserved_since(cotenants.read_lines(read.text or ""), created, "ended")
    batches = [batch for line in lines if (batch := batchlog.batch_of(line)) is not None
               and batchlog.is_workers(batch, request, checkout)]
    cut = f"; only the log's last {SLOT_RECORD_READ} bytes were read, so earlier ones may be missing" if read.cut else ""
    if not batches:
        return f"no execution slot batch of this worker logged on {host} ({read.path}){cut}"
    return f"execution slot batches on {host} ({host}:{read.path}): {batchlog.listed(batches)}{cut}"


def box_clause(evidence: str, recorded: str, host: str) -> bool:
    """Whether ``recorded`` is exactly ``evidence`` with THE CO-TENANT EVIDENCE's or THE BATCH
    EVIDENCE's clause after it: the remainder must open with one of a clause's own three openings. The
    boundary: an ``evidence`` whose own text ends in such an opening is not told apart from a shorter one."""
    remainder = recorded.removeprefix(f"{evidence}; ")
    return remainder != recorded and remainder.startswith(
        (f"GPU co-tenants on {host} (", f"no GPU co-tenant record on {host} (", "GPU co-tenant record unread",
         f"execution slot batches on {host} (", f"no execution slot batch of this worker logged on {host} (",
         "execution slot batch log unread"))


def with_box_evidence(cfg: Config, payload: str) -> str:
    """A conclusion payload with THE CO-TENANT EVIDENCE appended, when it concludes a measurement
    that ran, or THE BATCH EVIDENCE, when it concludes a standing reservation; any other payload unchanged, as is one the registry will refuse on shape anyway (no
    object, no request id, no evidence) and one whose record cannot be read here (the conclusion
    then meets the same anchor). A registry that cannot be read here refuses the conclusion, rather
    than letting it land without its clause. A conclusion's retry reuses the clause it recorded."""
    try:
        decoded: Any = json.loads(payload)
    except ValueError:
        return payload
    if not isinstance(decoded, dict):
        return payload
    data = cast(dict[str, Any], decoded)
    request, evidence = data.get("request_id"), data.get("evidence")
    if not (isinstance(request, str) and request and isinstance(evidence, str) and evidence.strip()):
        return payload
    if data.get("verdict") == "not-launched":
        return payload
    done = listing(cfg)
    if done.unreachable:
        cli.say(not_reached(done, "EXECUTION", cfg.anchor, f": cannot read request {request}'s record to tell whether"
                " it is a measurement, whose conclusion carries its GPU co-tenant record, or a standing"
                " reservation, whose carries its worker's batches; nothing concluded"))
        raise cli.Exit(4)
    records = records_of(done.out) if done.rc == 0 else None
    if records is None:
        cli.emit(substitution(done.out))
        cli.say("EXECUTION REFUSED: the anchor's registry could not be read; nothing concluded")
        raise cli.Exit(1)
    record = record_of(records, request)
    measurement = record is not None and field(record, "request", "kind") == "measurement"
    if record is None or not (measurement or field(record, "request", "standing") is True):
        return payload
    host = jq_text(field(record, "request", "execution_host"))
    # THE RETRY RULE: the clause the landed conclusion recorded stands, so the payload is the
    # registry's identical retry however the box or its record has changed since.
    landed = retried(record, evidence=lambda said: box_clause(evidence, said, host))
    if landed is not None:
        data["evidence"] = landed["evidence"]
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    if record.get("state") == "concluded":
        return payload  # any other payload for a concluded record is the registry's to refuse
    created = jq_text(record.get("created_at"))
    clause = (gpu_record_evidence(cfg, host, request, created) if measurement
              else batch_evidence(cfg, host, request, recorded_checkout(record), created))
    data["evidence"] = f"{evidence}; {clause}"
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


# --- the endpoint map and the refresh after a dispatch -------------------------------------------


def endpoint_map(cfg: Config, *, assignment_step: bool = False) -> str | None:
    """Read this checkout's ``wake-lab.sh endpoint-map``. Only ``lstat``'s ENOENT degrades loudly to an
    empty map (#1076). Other lookup or read failures, including a dangling or looping link or a
    directory, return None. Exit 3 means the script rejected the configured map. An assignment
    step needs action at once in that case. Other callers still get None on either failure."""
    wake = os.path.join(cfg.checkout, "scripts", "wake-lab.sh")
    try:
        os.lstat(wake)
    except FileNotFoundError:
        err(
            "EXECUTION WARNING: no endpoint map ("
            + shown(wake)
            + " is missing): FLEET_BOXES is not checked for two aliases of one box, and a measurement"
            " is not checked against its box's lab lane lock"
        )
        return ""
    except OSError as exc:
        err(
            f"EXECUTION REFUSED: {shown(wake)} cannot be looked up ({exc.strerror}), so FLEET_BOXES cannot"
            " be checked for two aliases of one box, nor a measurement against its box's lab lane lock"
        )
        return None
    done = run(["bash", wake, "endpoint-map"], capture=True)
    if done.rc == 3 and assignment_step:
        err(f"EXECUTION REFUSED: {shown(wake)} rejected its endpoint map. Fix ENDPOINT_MAP before assigning again.")
        raise cli.Exit(ASSIGN_ACTION_REQUIRED)
    if done.rc != 0:
        err(
            f"EXECUTION REFUSED: {shown(wake)} endpoint-map failed (above), so FLEET_BOXES cannot be checked"
            " for two aliases of one box"
        )
        return None
    return substitution(done.out)


@dataclass(frozen=True)
class Unreadable:
    line: str


def refresh_host(record_text: str) -> str | Unreadable:
    """The dispatched record's execution host, or why it cannot be read."""
    try:
        decoded: Any = json.loads(record_text)
    except ValueError as exc:
        return Unreadable(
            f"REFRESH FAILED: cannot read the execution host from the dispatched record ({exc});"
            " run fleet-worker.sh refresh <host> by hand"
        )
    host = field(decoded, "request", "execution_host")
    if host is None or host is False or host == "":
        return Unreadable(
            "REFRESH FAILED: cannot read the execution host from the dispatched record (empty);"
            " run fleet-worker.sh refresh <host> by hand"
        )
    return jq_text(host)


def execution_refresh(cfg: Config, record_text: str) -> None:
    """After a dispatch, refresh the execution host's skills checkout (ludics-lite#362), on stderr,
    so stdout stays the record; the dispatch's status stands whatever the refresh reports, and a
    record that cannot be read is said so rather than skipped. AFTER the dispatch: the registry
    lock is released by then, so a fetch that hangs cannot hold it. A standing reservation queued
    behind a measurement window is not refreshed (ludics-lite#481): the box is measuring."""
    host = refresh_host(record_text)
    match host:
        case Unreadable():
            aside(host.line)
        case str():
            record: Any = json.loads(record_text)
            if field(record, "state") == "suspended":
                window = jq_text(field(record, "suspended_by"))
                aside(
                    f"REFRESH DEFERRED {host}: measurement window {window} is measuring there;"
                    f" run fleet-worker.sh refresh {host} once it concludes"
                )
                return
            refresh_box(cfg, host, to_stderr=True)
        case _:
            assert_never(host)


# --- the command ---------------------------------------------------------------------------------

LIST_USAGE = "execution list: expected --active, --compact or --host <box>"
USAGE = (
    "execution: list, slot -- <command>, hold -- <command>,"
    " integration-records <owner/repo> [--verdict pass|fail] [--pinned-backend <backend>] [--shas] [--covering <sha>],"
    " loop-statement <owner/repo> <backend> <branch>, leg --request <id> ... -- <runner>,"
    " run|reserve|dispatch|record|reconcile|rebind|conclude <json-file>, window [--no-gap] [--deadline <s>]"
    " [--wait-pending <s>] <box> <json-file>,"
    " conclude --from-run|--from-bg-run <run-dir> --request <id>, conclude --standing-handback --request <id> ...,"
    " conclude --unreached-leg <run-dir> --request <id> [--box <box>], conclude <id> --never-started,"
    " tip-run <json-file> [--tip <branch>] [--base <branch>] --checkout <dir> -- <command>, tip-run --wait <id>, tip-run --coverage <wave.json>,"
    " assign <base.json> <requests file|-> [--request <id>]... [--wake] [--message <file>] [--unstick <box> <name>] [--status <file>],"
    " or windows-witness <base.json> <message file|-> --site <site.json> --transcript <path> --script <file>"
)
CONCLUDE_USAGE = "execution conclude <json-file> [--observed-from <checkout>]"


def read_payload(action: str, args: list[str]) -> str:
    """``[ "$#" -eq 2 ] && [ -r "$2" ]``, then the file's text, trailing newlines dropped."""
    if len(args) != 2 or not os.access(args[1], os.R_OK):
        die(f"execution {action}: readable JSON file required")
    try:
        with open(args[1], encoding="utf-8", errors="surrogateescape") as f:
            return f.read().rstrip("\n")
    except OSError:
        die("execution: cannot read payload")


def flag_values(args: list[str], names: Sequence[str], usage: str) -> dict[str, str]:
    """``--name <value>`` pairs, each value nonempty; anything else is the usage refusal."""
    values: dict[str, str] = {}
    i = 0
    while i < len(args):
        name = args[i]
        if name in names:
            if i + 1 >= len(args) or not args[i + 1]:
                die(f"execution conclude: expected value for {name}")
            values[name] = args[i + 1]
            i += 2
            continue
        die(usage)
    return values


RUN_FORMS = ("--from-run", "--from-bg-run", "--unreached-leg")  # each with a <run-dir>


def form_first(args: list[str]) -> list[str]:
    """``conclude``'s arguments with its form's flag and <run-dir> first, whatever ``--name <value>`` pairs come
    before them; unchanged where no form is in a flag's place."""
    i, at = 1, 0
    while i < len(args) and args[i].startswith("--"):
        if args[i] == "--standing-handback":  # whose own option --from-run is no form then
            return [args[0], args[i], *args[1:i], *args[i + 1 :]]
        if not at and args[i] in RUN_FORMS:
            at = i
        i += 2
    return [args[0], *args[at : at + 2], *args[1:at], *args[at + 2 :]] if at else args


def run_dir_arg(args: list[str], mode: str, where: str) -> str:
    run_dir = args[2] if len(args) > 2 else ""
    if not run_dir:
        die(f"execution conclude {mode}: <run-dir> required")
    if not run_dir.startswith("/"):
        die(f"execution conclude {mode}: the run directory must be absolute (it is read on {where})")
    return run_dir


def checkout_arg(checkout: str, mode: str) -> str:
    """``--observed-from``'s checkout: absolute on the execution host, POSIX or a drive letter."""
    if not (checkout.startswith("/") or re.match(r"[A-Za-z]:[/\\]", checkout)):
        die(f"execution conclude{mode}: --observed-from <checkout> must be absolute (it is read on the execution host)")
    return checkout


def fail(refusal: tuple[str, int] | Refusal | None, *, refusal_status: int = 1) -> None:
    """Print a refusal and exit with its status; nothing for None."""
    match refusal:
        case None:
            return
        case Refusal():
            concluded(refusal)
        case (text, rc):
            cli.say(text)
            raise cli.Exit(refusal_status if rc == 1 else rc)
        case _:
            assert_never(refusal)


def record_to_check(cfg: Config, request: str) -> dict[str, Any] | None:
    """The request's record, read to check a revision against its repository; None when the
    registry has no such request (it refuses the payload itself)."""
    done = listing(cfg)
    if done.unreachable:
        cli.say(not_reached(done, "EXECUTION", cfg.anchor, f": cannot read request {request}'s record to check its revision"))
        raise cli.Exit(4)
    records = records_of(done.out) if done.rc == 0 else None
    if records is None:
        cli.emit(substitution(done.out))
        cli.say("EXECUTION REFUSED: the anchor's registry could not be read")
        raise cli.Exit(1)
    return record_of(records, request)


def checked_evidence(cfg: Config, text: str, observed_from: str, action: str) -> str:
    """A dispatch, record, reconcile or conclude payload whose ``observed_sha`` -- named, read off
    ``observed_from`` (conclude only), or inherited from the record by a conclusion naming none --
    is a commit of the request's repository on GitHub. A payload the registry will refuse on shape
    anyway (not an object, no request_id, a SHA of the wrong shape) passes unread, and so does one
    for a concluded record, whose retry is the registry's to judge."""
    try:
        decoded: Any = json.loads(text)
    except ValueError:
        decoded = None
    if not isinstance(decoded, dict):
        if observed_from:
            cli.say("EXECUTION REFUSED: --observed-from needs a JSON object payload")
            raise cli.Exit(1)
        return text
    data = cast(dict[str, Any], decoded)
    sha, request = data.get("observed_sha"), data.get("request_id")
    shaped = isinstance(sha, str) and revision.OBJECT_ID.fullmatch(sha) is not None
    # A conclusion naming no observed_sha inherits the record's (registry.py), which a record
    # written before this check existed may hold mistyped: it becomes immutable here.
    inherits = action == "conclude" and "observed_sha" not in data and data.get("verdict") != "not-launched"
    if not (isinstance(request, str) and request and (shaped or observed_from or inherits)):
        return text
    record = record_to_check(cfg, request)
    if record is None:
        return text
    checking = record.get("state") != "concluded"
    repo = jq_text(field(record, "request", "repository"))
    if observed_from:
        host = jq_text(field(record, "request", "execution_host"))
        head = observed_sha_of(cfg, record, host, observed_from)
        if isinstance(head, Refusal):
            concluded(head)
            return text
        observed_from = spelled(record, observed_from)
        if "observed_sha" in data and sha != head:
            cli.say(
                f"EXECUTION REFUSED: the payload's observed_sha {jq_text(sha)} is not HEAD {head} of"
                f" {shown(observed_from)} on {host}; drop it and let --observed-from record the checkout's"
            )
            raise cli.Exit(1)
        named = data.get("remote_checkout")
        if "remote_checkout" in data and not (isinstance(named, str) and same_checkout(named, observed_from)):
            # THE CHECKOUT: the evidence names the checkout it was read off, not another.
            cli.say(
                f"EXECUTION REFUSED: the payload's remote_checkout {shown(jq_text(named))} is not --observed-from"
                f" {shown(observed_from)}; drop it and let --observed-from record the checkout; nothing concluded"
            )
            raise cli.Exit(1)
        # Read off a checkout, the SHA has no typo, but the checkout may be another repository's.
        if checking:
            fail(revision.commit_refusal(repo, "observed_sha", head, gh_timeout(cfg)))
        data["observed_sha"] = head
        data["remote_checkout"] = observed_from  # what the check above admitted, in its one spelling
        if isinstance(data.get("evidence"), str) and data["evidence"].strip():
            data["evidence"] += f"; observed_sha read as HEAD of {observed_from} on {host}{unchecked_clause(record)}"
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    if checking and shaped:
        fail(revision.commit_refusal(repo, "observed_sha", cast(str, sha), gh_timeout(cfg)))
    inherited = record.get("observed_sha")
    if checking and inherits and isinstance(inherited, str) and inherited:
        fail(revision.commit_refusal(repo, "inherited observed_sha", inherited, gh_timeout(cfg)))
    return text


def checked_rebind(cfg: Config, text: str) -> None:
    """THE REBIND (registry.py's header, ludics#829): the commit a ``rebind`` payload names is one
    GitHub has in the request's repository, as every revision a payload names is (revision.py). A
    payload the registry refuses on shape anyway, or for an unknown or concluded record, passes
    unread: its refusal is the registry's."""
    try:
        decoded: Any = json.loads(text)
    except ValueError:
        return
    if not isinstance(decoded, dict):
        return
    data = cast(dict[str, Any], decoded)
    sha, request = data.get("rebound_revision"), data.get("request_id")
    if not (isinstance(request, str) and request and isinstance(sha, str) and revision.OBJECT_ID.fullmatch(sha)):
        return
    record = record_to_check(cfg, request)
    if record is None or record.get("state") == "concluded":
        return
    repo = jq_text(field(record, "request", "repository"))
    fail(revision.commit_refusal(repo, "rebound_revision", sha, gh_timeout(cfg)))


def conclude_payload(cfg: Config, args: list[str]) -> str:
    """``conclude <json-file> [--observed-from <checkout>]``."""
    values = flag_values(args[2:], ("--observed-from",), CONCLUDE_USAGE)
    payload = read_payload("conclude", args[:2])
    observed_from = values.get("--observed-from", "")
    if observed_from:
        checkout_arg(observed_from, "")
    check_identity(cfg)
    return checked_evidence(cfg, payload, observed_from, "conclude")


def gh_timeout(cfg: Config) -> float:
    """FLEET_GH_TIMEOUT, the bound on each GitHub call (the preflight's knob, 30 s)."""
    value = knob(cfg, "FLEET_GH_TIMEOUT", "30")
    if not (value.isdigit() and int(value) > 0):
        die(f"FLEET_GH_TIMEOUT must be a positive whole number of seconds, not {value!r}")
    return int(value)


def checked_request(cfg: Config, payload: str, action: str, *, refusal_status: int = 1) -> None:
    """A reserve, run or window request whose requested_revision names only commits that resolve.
    A payload that does not parse is left to the registry, which refuses it."""
    try:
        decoded: Any = json.loads(payload)
    except ValueError:
        return
    if action == "window":
        decoded = cast(dict[str, Any], decoded).get("request") if isinstance(decoded, dict) else None
    fail(revision.request_refusal(decoded, gh_timeout(cfg), lambda request: held(cfg, request, action)),
         refusal_status=refusal_status)


def with_resolution(cfg: Config, payload: str, action: str, *, refusal_status: int = 1) -> tuple[str, str]:
    """A dispatch step (``run``, ``window``, ``dispatch``) of a request that follows a branch
    (``head-of:<branch>``, ludics-lite#558): the payload with the commit the branch names on GitHub
    NOW as ``resolved_revision``, and the line saying so once the registry has accepted it. Any other
    payload is returned as it is, with no line; so is a retry the registry's own rule answers (an id
    it holds that this action cannot newly dispatch), which is never resolved again. A payload that
    does not parse is the registry's to refuse."""
    try:
        decoded: Any = json.loads(payload)
    except ValueError:
        return payload, ""
    if not isinstance(decoded, dict):
        return payload, ""
    data = cast(dict[str, Any], decoded)
    if action == "dispatch":
        request_id = data.get("request_id")
        if not (isinstance(request_id, str) and request_id):
            return payload, ""
        record = record_to_check(cfg, request_id)
        if record is None or record.get("state") != "reserved":
            return payload, ""
        request: Any = record.get("request")
        target = data
    else:
        request = data.get("request") if action == "window" else data
        if not isinstance(request, dict):
            return payload, ""
        target = cast(dict[str, Any], request)
        request_id = target.get("request_id")
    branch = revision.head_of(request)
    if branch is None:
        return payload, ""
    if action != "dispatch" and isinstance(request_id, str) and request_id and held(cfg, request_id, action):
        return payload, ""
    repo = jq_text(cast(dict[str, Any], request).get("repository"))
    sha = revision.branch_head(repo, branch, gh_timeout(cfg))
    if not isinstance(sha, str):
        fail(sha, refusal_status=refusal_status)
        return payload, ""
    # Assign compared this branch before any wake or reservation. Each gap retry resolves
    # afresh from the original payload, so it too must still name the checked commit.
    if action == "window" and refusal_status == ASSIGN_ACTION_REQUIRED and "resolved_revision" in target:
        expected = target["resolved_revision"]
        if sha != expected:
            fail((f"EXECUTION REFUSED: head-of:{branch} moved from the checked {expected} to {sha};"
                  " assign again to compare its declared inputs", 1), refusal_status=refusal_status)
    target["resolved_revision"] = sha
    line = f"EXECUTION RESOLVED {jq_text(request_id)}: head-of:{branch} is {sha} in {repo}, read at assignment"
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False), line


def held(cfg: Config, request: str, action: str) -> bool:
    """Whether the registry's own retry rule answers this request id: it holds the id, and the
    action cannot newly dispatch it -- `run` dispatches a record still reserved (one taken before
    this check existed, say), so that one is checked."""
    record = record_to_check(cfg, request)
    return record is not None and not (action == "run" and record.get("state") == "reserved")


def from_run_payload(cfg: Config, args: list[str]) -> str:
    run_dir = run_dir_arg(args, "--from-run", "the execution box")
    values = flag_values(
        args[3:],
        ("--request", "--box", "--sha", "--evidence"),
        "execution conclude --from-run <run-dir> --request <id> [--box <box>] [--sha <sha>] [--evidence <text>]",
    )
    request, box, sha = values.get("--request", ""), values.get("--box", ""), values.get("--sha", "")
    if not request:
        die("execution conclude --from-run: --request <id> required")
    if not SHA40.fullmatch(sha):
        die(
            "execution conclude --from-run: --sha <full commit SHA> required (the worker's result line"
            " names it; a record's own head is cross-checked against it)"
        )
    check_identity(cfg)
    if not box:
        done = listing(cfg)
        records = records_of(done.out) if done.rc == 0 else None
        if records is None:
            cli.say(not_reached(done, "EXECUTION", cfg.anchor, ": cannot resolve the request's execution host"))
            raise cli.Exit(4)
        record = record_of(records, request)
        box = "" if record is None else jq_text(field(record, "request", "execution_host"))
        if not box:
            cli.say(f"EXECUTION REFUSED: unknown request_id {request} (no execution host to read the run on)")
            raise cli.Exit(1)
    else:
        record = record_to_check(cfg, request)
    # The run's checkout must contain --sha (the far side's cat-file), but a box can hold several
    # repositories' runs: the SHA must also be a commit of the request's repository.
    if record is not None and record.get("state") != "concluded":
        fail(revision.commit_refusal(jq_text(field(record, "request", "repository")), "--sha", sha, gh_timeout(cfg)))
    return concluded(conclude_from_run(cfg, run_dir, request, box, sha, values.get("--evidence", "")))


def from_bg_run_payload(cfg: Config, args: list[str]) -> str:
    usage = (
        "execution conclude --from-bg-run <run-dir> --request <id> --sha <sha>|--observed-from <checkout>"
        " [--box <box>] [--checkout <text>] [--evidence <text>]"
    )
    run_dir = run_dir_arg(args, "--from-bg-run", "the box that holds it")
    values = flag_values(
        args[3:], ("--request", "--box", "--sha", "--evidence", "--checkout", "--observed-from"), usage
    )
    request, sha = values.get("--request", ""), values.get("--sha", "")
    observed_from = values.get("--observed-from", "")
    if not request:
        die("execution conclude --from-bg-run: --request <id> required")
    if observed_from:
        checkout_arg(observed_from, " --from-bg-run")
    if not (SHA40.fullmatch(sha) or (observed_from and not sha)):
        die(
            "execution conclude --from-bg-run: --sha <full commit SHA> required, or --observed-from <checkout>"
            " (a bg-run directory records none; the worker's result line names it)"
        )
    bgrun = bg_run_path(cfg)
    if not (_nonempty(bgrun) and os.access(bgrun, os.R_OK)):
        die(f"execution conclude --from-bg-run: missing {bgrun}")
    check_identity(cfg)
    done = listing(cfg)
    if done.unreachable:
        cli.say(not_reached(done, "EXECUTION", cfg.anchor, ": cannot resolve the request's execution host"))
        raise cli.Exit(4)
    if done.rc != 0:
        cli.say(substitution(done.out))
        cli.say("EXECUTION REFUSED: the anchor's registry could not be read")
        raise cli.Exit(1)
    record = record_of(records_of(done.out) or [], request)
    host = "" if record is None else jq_text(field(record, "request", "execution_host"))
    if not host or record is None:
        cli.say(f"EXECUTION REFUSED: unknown request_id {request} (no execution host to read the run for)")
        raise cli.Exit(1)
    # The revision: read off the checkout on the execution host, where the run ran, or the one
    # named; either must be a commit of the request's repository (ludics-lite#561).
    source, what = REPORTED, "--sha"
    if observed_from:
        head = observed_sha_of(cfg, record, host, observed_from)
        if isinstance(head, Refusal):
            return concluded(head)
        observed_from = spelled(record, observed_from)
        if sha and sha != head:
            cli.say(f"EXECUTION REFUSED: --sha {sha} is not HEAD {head} of {shown(observed_from)} on {host}; give one of them")
            raise cli.Exit(1)
        named = values.get("--checkout", "")
        if named and not same_checkout(named, observed_from):
            # THE CHECKOUT: the evidence names the checkout it was read off, not another.
            cli.say(f"EXECUTION REFUSED: --checkout {shown(named)} is not --observed-from {shown(observed_from)}; give one of them;"
                    " nothing concluded")
            raise cli.Exit(1)
        sha, what = head, "observed_sha"
        source = f"read as HEAD of {observed_from} on {host}{unchecked_clause(record)}"
    if record.get("state") != "concluded":
        fail(revision.commit_refusal(jq_text(field(record, "request", "repository")), what, sha, gh_timeout(cfg)))
    # Without --checkout the record's own checkout is restated, or the placeholder when it has none
    # -- always spelled out in the payload, so a retry of a conclusion whose answer was lost
    # composes the same payload and meets the registry's identical-retry rule.
    checkout = observed_from or values.get("--checkout", "")  # an admitted --checkout is --observed-from
    if not checkout:
        recorded = record.get("remote_checkout")
        checkout = "" if recorded is None or recorded is False else jq_text(recorded)
    if not checkout:
        checkout = "not recorded (bg-run keeps no checkout; the log names what ran)"
    boxes = bg_run_boxes(cfg, record, host, values.get("--box", ""))
    return concluded(
        conclude_from_bg_run(
            cfg, run_dir, request, boxes[0], host, sha, checkout, values.get("--evidence", ""), bgrun, source,
            also=boxes[1] if len(boxes) > 1 else "", record=record,
        )
    )


HANDBACK_USAGE = (
    "execution conclude --standing-handback --request <id> --observed-from <checkout> --evidence <text>"
    " [--from-run <run-dir>] [--verdict pass|fail|timeout|cancelled]"
)
PLAIN_FORMS = (
    "conclude --from-run <run-dir> --request <id> --sha <sha>, conclude --from-bg-run <run-dir> --request <id>"
    " --sha <sha>|--observed-from <checkout>, or conclude <json-file> [--observed-from <checkout>]"
)


def standing_handback_payload(cfg: Config, args: list[str]) -> str:
    """``conclude --standing-handback`` (ludics-lite#605 item 3): a standing reservation concluded at
    its worker's hand-back. A standing record is the ownership record of a worker's whole life, not
    a verdict source, so its last batch's record is evidence, with whatever makes it no evidence for
    one commit (``from_run_refusal``'s: a dirty tree, a launch head that is not observed_sha, the
    worktree gone) recorded rather than refused. observed_sha is read off --observed-from and checked
    on GitHub as any conclusion's is; it is not bound to requested_revision, nor to a standing head-of
    request's resolved_revision (#634 and #703 keep standing records exempt). The verdict is the run record's with --from-run, else --verdict, never a default;
    both given must agree."""
    values = flag_values(
        args[2:], ("--request", "--observed-from", "--evidence", "--from-run", "--verdict"), HANDBACK_USAGE
    )
    request, observed_from = values.get("--request", ""), values.get("--observed-from", "")
    evidence, run_dir, verdict = values.get("--evidence", ""), values.get("--from-run", ""), values.get("--verdict", "")
    for name, value in (("--request <id>", request), ("--observed-from <checkout>", observed_from),
                        ("--evidence <text>", evidence)):  # fmt: skip
        if not value.strip():
            die(f"execution conclude --standing-handback: {name} required ({HANDBACK_USAGE})")
    checkout_arg(observed_from, " --standing-handback")
    if run_dir and not run_dir.startswith("/"):
        die("execution conclude --standing-handback: --from-run <run-dir> must be absolute (it is read on the execution host)")
    if verdict and verdict not in HANDBACK_VERDICTS:
        die(f"execution conclude --standing-handback: --verdict must be one of {'|'.join(HANDBACK_VERDICTS)}, not {verdict!r}")
    if not (run_dir or verdict):
        die(
            "execution conclude --standing-handback: --verdict pass|fail|timeout|cancelled required without"
            " --from-run (the worker's hand-back says which; there is no default)"
        )
    check_identity(cfg)
    record = record_to_check(cfg, request)
    if record is None:
        cli.say(f"EXECUTION REFUSED: unknown request_id {request}; nothing concluded")
        raise cli.Exit(1)
    if field(record, "request", "standing") is not True:
        cli.say(
            f"EXECUTION REFUSED: {request} is not a standing reservation (its request has no \"standing\": true),"
            f" so a hand-back does not conclude it; use {PLAIN_FORMS}; nothing concluded"
        )
        raise cli.Exit(1)
    host = jq_text(field(record, "request", "execution_host"))
    if not run_dir and recorded_checkout(record) and checkout_refusal(record, host, observed_from) is None:
        unused = unused_leg(cfg, record, request, host, recorded_checkout(record), evidence)
        if unused is not None:
            return unused
    head = observed_sha_of(cfg, record, host, observed_from)
    if isinstance(head, Refusal):
        return concluded(head)
    observed_from = spelled(record, observed_from)
    if record.get("state") != "concluded":
        fail(revision.commit_refusal(jq_text(field(record, "request", "repository")), "observed_sha", head, gh_timeout(cfg)))
    again = recorded_handback(record, request, observed_from, host, evidence, run_dir, verdict)
    if again is not None:
        return again
    run: tuple[str, str] | None = None
    if run_dir:
        facts = read_run(cfg, host, run_dir, head, observed_from)
        if isinstance(facts, Refusal):
            return concluded(facts)
        read = standing_run_clause(facts, run_dir, host, request)
        if isinstance(read, Refusal):
            return concluded(read)
        if verdict and verdict != read[0]:
            cli.say(
                f"EXECUTION REFUSED: --verdict {verdict}, but {shown(run_dir)} reads {read[0]} ({read[1]});"
                " give one of them; nothing concluded"
            )
            raise cli.Exit(1)
        verdict, run = read[0], (run_dir, read[1])
    return standing_handback(request, host, observed_from, head, evidence, verdict, run, unchecked_clause(record))


def concluded(conclusion: Conclusion) -> str:
    match conclusion:
        case Payload():
            return conclusion.json
        case Refusal():
            cli.say(conclusion.text)
            if conclusion.no_record:
                aside(NO_RECORD)
            raise cli.Exit(conclusion.rc)
        case _:
            assert_never(conclusion)


def _nonempty(path: str) -> bool:
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False


WINDOW_USAGE = ("execution window [--no-gap] [--deadline <seconds>] [--wait-pending <seconds>] <box>"
                " <measurement reserve.json>")
WINDOW_GAP = 60  # FLEET_WINDOW_GAP's default, in seconds (ludics-lite#667)
PENDING_POLL = 60  # FLEET_WINDOW_PENDING_POLL's default: seconds between a pending wait's asks (ludics#1208)


def window_gap(cfg: Config, args: list[str]) -> tuple[list[str], int]:
    """THE GAP (ludics-lite#667, the registry's header): the window's words without ``--no-gap``,
    which may only come right after ``window``, and the gap the payload asks for -- 0 with
    ``--no-gap``, else FLEET_WINDOW_GAP (a whole number of seconds; 60 when unset or empty)."""
    if len(args) > 1 and args[1] == "--no-gap":
        return [args[0], *args[2:]], 0
    text = knob(cfg, "FLEET_WINDOW_GAP", str(WINDOW_GAP))
    if not re.fullmatch(r"[0-9]+", text):
        die(f"execution window: FLEET_WINDOW_GAP must be a whole number of seconds, not {text!r}")
    return args, int(text)


def window_deadline(args: list[str]) -> tuple[list[str], int | None]:
    """THE WINDOW'S DEADLINE (ludics-lite#737, the registry's header): the window's words without
    ``--deadline <seconds>``, which may only come right after ``window`` (and its ``--no-gap``), and
    the seconds from the drained hold's opening by which its coordinator will have concluded it, or None."""
    if len(args) > 1 and args[1] == "--deadline":
        if len(args) < 3 or not re.fullmatch(r"[0-9]+", args[2]) or int(args[2]) < 1:
            die("execution window: --deadline takes a positive whole number of seconds")
        return [args[0], *args[3:]], int(args[2])
    return args, None


def window_wait_pending(cfg: Config, args: list[str]) -> tuple[list[str], int, int]:
    """THE PENDING WAIT (ludics#1208, the header): the window's words without ``--wait-pending
    <seconds>``, which may only come right after ``window`` (and its ``--no-gap`` and ``--deadline``),
    its bound (0 without the flag), and the seconds between its asks: FLEET_WINDOW_PENDING_POLL (a
    whole number of seconds, at most half the mark's PENDING_TTL, so no mark lapses between two asks
    however slow an ask is; 60 when unset or empty), read only with the flag."""
    if len(args) > 1 and args[1] == "--wait-pending":
        if len(args) < 3 or not re.fullmatch(r"[0-9]+", args[2]) or int(args[2]) < 1:
            die("execution window: --wait-pending takes a positive whole number of seconds")
        text = knob(cfg, "FLEET_WINDOW_PENDING_POLL", str(PENDING_POLL))
        if not re.fullmatch(r"[0-9]+", text) or not 1 <= int(text) <= PENDING_TTL // 2:
            die(f"execution window: FLEET_WINDOW_PENDING_POLL must be a whole number of seconds from 1 to"
                f" {PENDING_TTL // 2}, not {text!r}")
        return [args[0], *args[3:]], int(args[2]), int(text)
    return args, 0, PENDING_POLL


def registry_answer(done: Done) -> dict[str, Any] | None:
    """The registry's exit-3 answer, decoded (a gap's or THE PENDING WINDOW's: registry.py's
    ``outcome``), or None for any other outcome: another exit, an unreachable anchor, or stdout that
    is not one JSON object."""
    if done.rc != 3 or done.unreachable:
        return None
    try:
        decoded: Any = json.loads(done.out)
    except ValueError:
        return None
    return cast(dict[str, Any], decoded) if isinstance(decoded, dict) else None


def pending_answer(done: Done) -> dict[str, Any] | None:
    """The registry's pending answer (exit 3, ``{"pending": {"box", "id", "blockers", "expires"}}``,
    registry.py's THE PENDING WINDOW), or None for any other outcome, a gap answer included."""
    pending = (registry_answer(done) or {}).get("pending")
    return cast(dict[str, Any], pending) if isinstance(pending, dict) else None


def gap_wait(done: Done) -> int | None:
    """The seconds the registry's gap answer (exit 3, ``{"gap": {..., "wait": <n>}}``) says to wait,
    or None for any other outcome, which is said and returned as it stands."""
    answer = registry_answer(done)
    wait = field(answer, "gap", "wait") if answer is not None else None
    return wait if type(wait) is int and wait > 0 else None


def window_payload(args: list[str], gap: int = 0, deadline: int | None = None) -> str:
    return with_gap(window_lines(args, deadline), gap)


def with_gap(lines: list[dict[str, Any]], gap: int) -> str:
    """The registry's payload: one JSON line per wrapped value, each carrying ``gap`` when it is not 0."""
    return "\n".join(json.dumps({**line, "gap": gap} if gap else line, separators=(",", ":"), ensure_ascii=False)
                     for line in lines)


def window_lines(args: list[str], deadline: int | None = None) -> list[dict[str, Any]]:
    if len(args) != 3 or not args[1] or not os.access(args[2], os.R_OK):
        die(f"{WINDOW_USAGE}: a box and a readable JSON file required")
    try:
        with open(args[2], encoding="utf-8", errors="surrogateescape") as f:
            text = f.read()
    except OSError:
        die(f"execution window: {shown(args[2])} is not a JSON reservation")
    # jq's reading: a stream of JSON values, one wrapped line each. No value prints nothing, and
    # several print several lines; the registry refuses either payload (exit 1). Only text that
    # does not parse is the usage refusal (exit 2).
    decoder = json.JSONDecoder()
    lines: list[dict[str, Any]] = []
    position = 0
    while True:
        while position < len(text) and text[position] in " \t\n\r":  # JSON's whitespace
            position += 1
        if position == len(text):
            break
        try:
            request, position = decoder.raw_decode(text, position)
        except ValueError:
            die(f"execution window: {shown(args[2])} is not a JSON reservation")
        lines.append({"box": args[1], "request": request} | ({} if deadline is None else {"deadline": deadline}))
    return lines


def cmd_execution(cfg: Config, args: list[str]) -> int:
    action = args[0] if args else ""
    assignment_step = action in ("run", "window") and os.environ.get(ASSIGN_STEP_ENV) == "1"
    refusal_status = ASSIGN_ACTION_REQUIRED if assignment_step else 1
    payload = "{}"
    resolution = ""
    gap = 0  # a window's gap, and its wrapped requests (THE GAP below)
    pending_bound, pending_poll = 0, PENDING_POLL  # a window's --wait-pending (THE PENDING WAIT below)
    requests: list[dict[str, Any]] = []
    match action:
        case "list":
            options: dict[str, bool | str] = {"active": False, "compact": False}
            rest = args[1:]
            while rest:
                arg, rest = rest[0], rest[1:]
                if arg == "--active":
                    options["active"] = True
                elif arg == "--compact":
                    options["compact"] = True
                elif arg == "--host":
                    # One box's records (ludics-lite#557), an alias selecting its roster entry's:
                    # the registry reads what is one box off the endpoint map passed below.
                    if not rest or not rest[0]:
                        die("execution list: expected a box for --host")
                    options["host"], rest = rest[0], rest[1:]
                else:
                    die(LIST_USAGE)
            payload = json.dumps(options, separators=(",", ":"))
        case "slot":
            from ludics.fleetworker import slot

            return slot.cmd_slot(cfg, args[1:])
        case "hold":
            from ludics.fleetworker import slot

            return slot.cmd_hold(cfg, args[1:])
        case "integration-records":
            # The rows the base gate reads, printed for a last-green read (ludics-lite#811): a read
            # of the listing, no lease, as ``list`` is.
            from ludics.fleetworker import gate

            return gate.cmd_integration_records(cfg, args[1:])
        case "loop-statement":
            # Read a repository's published integration-loop statement with git alone (ludics#1851):
            # no lease, anchor, registry or gh.
            from ludics.fleetworker import loopstatement

            return loopstatement.cmd_loop_statement(cfg, args[1:])
        case "tip-run":
            # A loop run reserved, prepared and started in one call (ludics-lite#615): the
            # registry steps are this verb's own, invoked as fleet-worker.sh invokes them.
            from ludics.fleetworker import tiprun

            return tiprun.cmd_tip_run(cfg, args[1:])
        case "leg":
            from ludics.fleetworker import leg

            return leg.cmd_leg(cfg, args[1:])
        case "assign":
            # A worker's request blocks reserved and assigned in one call (ludics#869): `run` and
            # `window` invoked as fleet-worker.sh invokes them, the message printed only on exit 0.
            from ludics.fleetworker import assign

            return assign.cmd_assign(cfg, args[1:])
        case "windows-witness":
            # A worker's WINDOWS_WITNESS_REQUEST run on its dual-boot box (ludics#1206): `run`, the
            # boots, the staging and the driver, then `conclude`, the box returned on every exit.
            from ludics.fleetworker import winwitness

            return winwitness.cmd_windows_witness(cfg, args[1:])
        case "conclude":
            args = form_first(args)
            mode = args[1] if len(args) > 1 else ""
            if mode == "--from-run":
                payload = from_run_payload(cfg, args)
            elif mode == "--from-bg-run":
                payload = from_bg_run_payload(cfg, args)
            elif mode == "--standing-handback":
                payload = standing_handback_payload(cfg, args)
            elif mode == "--unreached-leg":
                payload = unreached_leg_payload(cfg, args)
            elif "--never-started" in args[1:]:
                payload = never_started_payload(cfg, args)
            else:
                payload = conclude_payload(cfg, args)
            payload = with_box_evidence(cfg, payload)
        case "reserve" | "run" | "dispatch" | "record" | "reconcile" | "rebind":
            payload = read_payload(action, args)
            check_identity(cfg)
            if action == "rebind":
                checked_rebind(cfg, payload)
            elif action in ("dispatch", "record", "reconcile"):
                payload = checked_evidence(cfg, payload, "", action)
            else:
                checked_request(cfg, payload, action, refusal_status=refusal_status)
            if action in ("run", "dispatch"):
                payload, resolution = with_resolution(cfg, payload, action, refusal_status=refusal_status)
        case "window":
            # THE MEASUREMENT WINDOW (ludics-lite#481): the box is named apart from the payload so
            # the call says which box's standing reservations it suspends, and the registry refuses
            # a payload measuring on any other. THE GAP (ludics-lite#667): see the loop below.
            args, gap = window_gap(cfg, args)
            args, deadline = window_deadline(args)
            args, pending_bound, pending_poll = window_wait_pending(cfg, args)
            requests = window_lines(args, deadline)
            payload = with_gap(requests, gap)
            check_identity(cfg)
            checked_request(cfg, payload, action, refusal_status=refusal_status)
            payload, resolution = with_resolution(cfg, payload, action, refusal_status=refusal_status)
        case _:
            die(USAGE)
    source = registry_source()
    map_spec = ""
    if action in ("reserve", "run", "dispatch", "window") or (action == "list" and "--host" in args):
        found = endpoint_map(cfg, assignment_step=assignment_step)
        if found is None:
            return 1  # A later assignment attempt can read the map. No registry call was made.
        map_spec = found
    token = my_token(cfg)
    mutation = lease_mutation(LEASE_LOST_STATUS if assignment_step else cfg.lease_loss_status)
    head = prelude(cfg, cfg.anchor) + (mutation if action != "list" else "shift 3\n")
    script = head + registry_command(source, payload)
    argv = [
        "EXECUTION", token, cfg.lock_wait, action, coordinator_id(cfg), token, PAYLOAD_ON_FD,
        cfg.boxes, cfg.slots, map_spec, fleet_name(cfg, cfg.anchor), fleet_name(cfg, cfg.lab_host),
        *([ASSIGN_STATUS_ARG] if assignment_step else []),
    ]  # fmt: skip
    asked = time.monotonic()  # when the answer in hand was asked for (THE PENDING WAIT's last ask)
    done = run_on(cfg, cfg.anchor, script, argv, capture=True)
    left = gap
    until: float | None = None  # THE PENDING WAIT's end, set at its first pending answer
    while action == "window":
        if left > 0 and (wait := gap_wait(done)) is not None:
            # THE GAP (ludics-lite#667): the registry wrote nothing and said why on stderr. Waited
            # here, no lock held, then asked again with the gap less what was waited, so the whole
            # wait is the gap at most and a gap of 0 is never answered with another -- a head-of
            # request resolved afresh, as at any dispatch.
            wait = min(wait, left)
            err(f"EXECUTION WINDOW {args[1]}: waiting {wait}s, then opening the window (FLEET_WINDOW_GAP={gap};"
                " --no-gap opens it at once)")
            time.sleep(wait)
            left -= wait
        elif pending_bound and (pending := pending_answer(done)) is not None:
            # THE PENDING WAIT (the header): the registry renewed the mark and said so on stderr.
            # Waited here, no lock held, then asked again as the gap asks, until the bound is spent.
            moment = time.monotonic()
            if until is None:
                until = moment + pending_bound
                err(f"EXECUTION WINDOW {args[1]}: {pending.get('id')} pending; asking again every {pending_poll}s"
                    f" for up to {pending_bound}s (--wait-pending)")
            if asked >= until:
                # Only an ask made once the bound was spent is the last one: a reply that arrives
                # after the bound to an ask made before it is asked again at once.
                err(f"EXECUTION WINDOW {args[1]}: {pending.get('id')} still pending after {pending_bound}s"
                    f" (--wait-pending); its mark stands until {pending.get('expires')}")
                break
            if (pause := min(pending_poll, until - moment)) > 0:
                time.sleep(pause)
        else:
            break
        payload, resolution = with_resolution(cfg, with_gap(requests, left), action, refusal_status=refusal_status)
        # The payload rides the script, never argv (ludics-lite#636): a new payload is a new script.
        script = head + registry_command(source, payload)
        asked = time.monotonic()
        done = run_on(cfg, cfg.anchor, script, argv, capture=True)
    out = substitution(done.out)
    cli.emit(out)
    if done.unreachable:
        cli.say(not_reached(done, "EXECUTION", cfg.anchor, ": outcome unknown; reconcile before retrying dispatch"))
        if action == "list" and getattr(done, "lookup_failed", False):  # an older transport's has none
            cli.say(f"{LOOKUP_FAILED} {cfg.anchor}: no address was found for its name, so it was not asked")
        return 4
    if done.rc == 0 and resolution:
        aside(resolution)
    if done.rc == 0 and action in ("run", "dispatch", "window"):
        execution_refresh(cfg, out)
    return done.rc


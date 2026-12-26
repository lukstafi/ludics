"""``wave loop``: a restartable integration-loop driver around ``execution tip-run`` (ludics#1047).

``wave loop <wave.json> <name> [--resume-after <request id>]`` keeps one loop of the wave file's
``loops`` running: each run at the tip of the loop's branch, the next once the tip moves, until a
red, a stop file or an outcome it cannot read. Each wave's ``loop.sh`` did this by hand, and a
restart orphaned the run in flight: the new start allocated the next id, yielded to its own
predecessor's record on the box, and slept forever while nothing waited on the old run. This one
reads its own records first.

THE LOOP'S REQUESTS are tip-run's (tiprun.py's header): the payload, ``<wave dir>/logs/loop-<name>.json``,
is ``{wave, worker: coordinator, transport: coordinator, purpose, agent_host, execution_host: box,
repository, kind: correctness}``, with ``"integration": true`` only when the loop says so (a GPU
loop's records are informative and must not carry it); the ids are ``<wave>-<name>-<n>``
(``--id-prefix <wave>-<name>``); the command, checkout, branch and ``--cpu`` are the loop's. A GPU
loop's start (a purpose beginning ``GPU integration loop``) adds ``--full-loop``: it runs the loop's
own command, so its pass covers the loop (registry.py, THE LOOP'S COVERAGE).

ONE DRIVER per loop: an exclusive ``flock`` on ``logs/loop-<name>.lock``, taken without waiting; a
second driver refuses (exit 1). The OS drops it with its holder, so a killed driver leaves none.

THE RECOVERY, before anything starts. Read: the registry records whose id is
``<wave>-<name>-<n>`` (ignoring case, as the registry compares ids), and nothing else of it.
  - Exactly one outstanding (not ``concluded``), ``running`` with a ``bg-run:<box>:<dir>`` handle
    and a full ``observed_sha`` (what a started tip-run records): the driver waits on that run and
    starts nothing -- a restart never makes a second run.
  - Any other outstanding shape -- a record ``reserved``, ``launching``, ``uncertain`` or
    ``suspended``, a running one with another handle, or two outstanding -- is ``LOOP UNKNOWN``,
    exit 4: a start that died half-way is the coordinator's to reconcile.
  - Nothing outstanding: the newest concluded record that is not ``not-launched``, when its verdict
    is not ``pass``, refuses (``LOOP RED <id> (recorded) ...`` or ``LOOP CANCELLED``, exit 1) unless
    ``--resume-after <id>`` names that record: a restart alone is no permission to pass a red or a
    run someone stopped. Past that record, the next run judges the current tip at once, even at the red SHA.
    A targeted rerun pass is no integration verdict and does not clear this explicit restart gate.
THE TARGETED RERUN: ``wave loop <wave.json> <name> --rerun <red id> -- <command>`` reads only
this loop's numbered records, requiring the named record to be concluded fail/timeout with a full
observed SHA. It starts one plain tip-run at that SHA, with the configured loop's box, checkout,
purpose and CPU setting, a separate ``<wave>-<name>-rerun`` id prefix and payload file, and NEVER
an integration field or ``--full-loop``. It accepts no payload overrides. A GPU loop's rerun is
served too (ludics#1158): tip-run still checks its command's backend pin, so the narrowed command
must pin the loop's backend, and its record carries ``pinned_backend`` with ``"full_loop": false``
(registry.py, THE LOOP'S COVERAGE), so it is never that backend's last green, even when the caller
gives the full command. The caller supplies the narrowed command;
its coverage and repeat semantics are the coordinator's judgment, not inspected here. Wait with
``execution tip-run --wait <id>``. No automatic retry or resume-launches: triage must finish first.

THE LANDINGS (ludics#1966): a merge can rest on the loop's next run, so a pass or a credit of a loop
that names a ``backend`` is preceded, after its statement is written, by ``SPAN <id>:`` lines listing
the first-parent landings it covers since the last judged commit, as a red's list those since the last
green. With no judged commit before it, or a chain that does not read, the line says the landings are
unknown. ``wave heartbeat`` prints every judgment and ``SPAN`` line once (wave.py's THE JUDGMENTS).
A start whose last judged record is a pass or credit this loop's log does not say reports it the same
way first: the driver before ended between the conclusion and the line, and that tip is not run again.

THE CREDIT (ludics#1663): a pinned integration start may instead answer TIP-RUN CREDITED
<id> <box> <tip> <executed sha> <citation> (tiprun.py). A credit is a successful placement
and a judgment without a start. Recovery and publication require the same command, branch
and pin on its conclusion. It is never offered as an executed pass.

THE LAST JUDGED commit is the ``observed_sha`` of the newest record whose verdict is ``pass``,
``fail`` or ``timeout``, a fail-closed allowlist: a ``not-launched`` record (a yield, which carries
the tip's SHA all the same) and a ``cancelled`` one judged nothing, so their commit is run again.

EACH STEP, while no stop file (``<wave dir>/loops.stop`` for every loop, ``loop-<name>.stop`` for
this one) exists -- read before each step and between waits, so a stop lands within one wait's
bound; a stopped driver leaves its run running, and the next driver resumes it:
  1. The tip, read here (``revision.branch_head``, tip-run's own read). Unread is a note and a
     ``poll``: never taken as current or moved.
  2. At the last judged commit: wait ``poll`` seconds. Past it: ``execution tip-run <payload> --tip
     <branch> --id-prefix <wave>-<name> --checkout <dir> [--cpu] [--full-loop] -- <command>``.
     ``TIP-RUN STARTED`` (exit 0): wait. ``NOT STARTED`` (exit 1, the box busy or the tip unread
     there): a note and a ``poll``; the note is tip-run's line whole, so a yield to a measurement or
     a pending window names its wave, task and deadline (registry.py, THE HOLDER'S FACTS, ludics#1698).
     A loop without ``reserve_slot`` whose ``poll`` or ``overdue_after`` is not the default says it (``--poll``,
     ``--overdue-after``): tip-run turns a start away while another loop is overdue there (tiprun.py, THE TURN).
     Anything else: ``LOOP UNKNOWN``, exit 4 (2 on its usage).
  3. The wait: ``execution tip-run --wait <id>``, re-issued while it exits 3 (RUNNING). Exit 0's
     ``TIP-RUN CONCLUDED <id> <verdict> <box> <sha> <dir>``: ``pass`` makes the sha the last judged
     and goes to step 1 at once; ``fail`` or ``timeout`` is ``LOOP RED``, exit 1; ``cancelled`` is
     ``LOOP CANCELLED``, exit 1; ``not-launched`` (the slot refused at once) a note and a ``poll``.
     Any other exit, or a line not of that shape, is ``LOOP UNKNOWN``, exit 4.
What it reads of tip-run: its exit status and those lines (``TIP-RUN STARTED`` and ``TIP-RUN
CONCLUDED``, by their leading words and field count), and on a red the ``TIP-RUN HALT <id>`` line
naming the run (tiprun.py, THE HALT NOTE), whose words after the id end the ``LOOP RED`` line after
`` -- ``, a note that changes nothing else; nothing else of its output, which passes through on
stderr. The yield to workers' records, the halt's admission of a loop run and the
backend pin are tip-run's own.

THE RED LINES (ludics#1967). A fresh red's ``LOOP RED`` line names the failing tests beside the log when
the loop's entry gives ``red_lines``, the project's word for what its runner prints: a ``grep -E``
pattern, matched on the run's box against the run's ``log`` alone. ``failing:`` then lists the first
``NAMED`` distinct matching lines, each cut at ``NAMED_WIDTH`` characters, and counts the rest (of the
first 200 matches). A log no line of which matches, or one that could not be read, says that
instead. It is a note: it changes no verdict and no exit. An entry without the key names nothing, and
neither does a red recorded before this driver started: its own line is in the loop's log.

THE RESERVED SLOT (ludics#1187). A loop whose entry says ``reserve_slot`` (the cc loop: it needs
``cpu``) owns one run-time slot of its box for the wave, and yields only to measurement:
  - THE RESERVATION is a standing record ``<wave>-<name>-slot-<box>-<n>`` of the coordinator on the
    box, its ``run`` payload (``logs/loop-<name>-slot-<box>.json``) carrying ``"slot_reservation":
    true`` (registry.py, THE SLOT RESERVATION), the loop's checkout and ``head-of:<tip>``. The driver
    takes it before its first step, reuses the one outstanding there on a restart (two are ``LOOP
    UNKNOWN``, exit 4), and says ``RESERVED <id> on <box>: workers' batches there take <k> of <n>
    slots; <the short-batch lane, or none>`` (``workers_slots``): ``<k>`` is the slots an ordinary
    batch can take beside the reservation, by the slot's own ``lane_slot`` and ``slot_order``, given
    for a ``--cpu`` and a GPU batch where the box's GPU tokens bind, and the lane's clause says which
    ``--short`` batch takes it. A specification that does not read is ``one fewer of its slots``.
    Stopping, a red or a restart never releases it: ``wave loop <wave.json> <name>
    --release`` concludes every outstanding reservation of the loop, on whatever box it stands, the
    wave file's or not (``not-launched``: it names no run), the close-out step. Its id never matches
    the runs' ``<wave>-<name>-<n>``. The loop's reservations, read on every box, are the outstanding
    records of the wave marked ``slot_reservation`` whose id is ``<wave>-<name>-slot-<its
    execution_host>-<n>`` (the id's case folded, the host's exact), and nothing else: a run, another
    loop's reservation and another wave's whose prefix collides never match.
  - THE MOVE (ludics#1394): the driver, before anything else, concludes each reservation of the loop
    on a box that is neither its home nor its standby now (every one, once the entry drops
    ``reserve_slot``), saying ``RELEASED <id> on <box>: no longer the loop's home or standby``. So
    moving the home needs no procedure: stop the loop, edit its entry, restart it (a ``--release``
    before or after the edit concludes the old box's too). The standby's reservation, outstanding
    while failed over, stays across a restart that keeps the standby.
  - EACH START passes ``--reserved <id>`` to tip-run (tiprun.py, THE RESERVED RUN), which yields to a
    measurement, a pending window and another loop run in its checkout, and to nothing else.
  - FAILOVER, only with ``standby: {box, checkout}``: every step starts at home first. A home
    ``NOT STARTED`` (tip-run's exit 1, a definite refusal; an unknown outcome ends the driver as
    before, so it never fails over) opens a streak, and once the streak is ``failover_after``
    seconds old (default 1800: longer than about one cc tip run, and its poll) the step reserves a slot
    on the standby as above and starts there (``FAILOVER to <box> ...``). Failed over, a home refusal
    goes straight to the standby. The first home start returns the loop (``RETURNED to <box>``) and
    concludes the standby's reservation. A step that starts nothing because the tip is judged ends a
    streak that has not failed over: only consecutive refusals of a start count. The streak is the
    driver's memory alone, lost on a restart; a standby reservation outstanding at recovery says the
    loop is failed over. A run on either box is the loop's one series of ids, so THE RECOVERY and the
    last judged commit read the same way wherever it ran, and a run outstanding anywhere is waited
    on before anything starts: never two at once.
  - ``--rerun`` runs on the red record's own box (its standby checkout there) under that box's
    outstanding reservation, when one stands.
The boundary: the driver reads only its loop's runs and reservations, decides a failover on tip-run's
exit statuses alone (never their words), and warms nothing: the standby checkout is warm as long as
failovers run there; the first one after a cold clone builds it.

THE LEG (ludics#964). A loop whose entry names ``leg`` (wave.py: it needs ``integration``) is one of the
integration legs its repository declares (ludics/integrationlegs.py): each start passes ``--leg <leg>``
to tip-run, which starts only the command the tip declares for it (tiprun.py, THE LEG). So the slot
reservation and ``--rerun`` name none, and only a run marked with the leg makes a tip judged.

THE WAKE (ludics#964). With ``wake``, a start first wakes the box it goes to, home or standby, by
assign.py's THE WAKE ROUTINE in the foreground, unless the box is this one or was asked within
``WAKE_AGAIN``: a driver between tips wakes nothing. Before each wake it asks whether this session
still holds a lease (assign.py's ``lease_held``) and whether the roster is whole (``roster_split``),
as that routine's other callers do: a lease another coordinator holds now ends the driver, nothing
sent, and one that could not be read, or a split roster, sends no wake. A wake that fails (tuf's always does: it has no
waking NIC) is a ``NOTE`` and the start goes on, so a box still asleep refuses it as ever and FAILOVER
applies.

THE STATEMENT (ludics#1705). A loop whose entry names ``backend`` (wave.py: it needs ``integration``)
publishes in its repository the ref ``refs/integration-loop/<backend>/<tip>``, which says, to a
reader with only the repository, that the loop is live, which tip its last full-loop run judged and
when, and when it last started a run. loopstatement.py's header is the one place for its format,
its writer's points and THE BOUND a reader holds it to. The driver is its one writer: each start
passes ``--pin-backend <backend>`` to tip-run (tiprun.py, THE PINNED CC LOOP); every write reads the
loop's records off the registry for its facts; a write that fails is a ``NOTE`` and changes nothing
else; ``stopped`` is written before each terminal line and at ``--release``; ``--rerun`` never
writes. On a red, fresh or recorded at THE RECOVERY, ``SPAN <id>:`` lines before the terminal
line list the merges since the last green (loopstatement.py, THE RED SPAN).

A RED is the coordinator's: the driver never halts launches. Issue-wave's
references/integration-loop.md, *On a red at the tip*, checks for a later merge that fixed the red
BEFORE the halt, and that attribution is the
coordinator's judgment; the ``LOOP RED`` line names the section, and its exit is the cue.

Every line is timestamped, printed on stdout and appended to ``logs/loop-<name>.log`` (the line
``wave heartbeat`` reports). Run it where its exit wakes the coordinator: a Claude coordinator's
Bash ``run_in_background``, a native Codex coordinator's managed foreground session
(native-codex.md, *Local managed command sessions*).

Exit: 0 stopped by a stop file (``--release``: released); 1 red, cancelled, refused at recovery, a slot
reservation refused, the lease found lost before a wake, or another driver holds the loop; 2 usage; 4 unknown.
"""

import dataclasses
import json
import math
import os
import re
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TextIO

from ludics import cli
from ludics.fleetworker import assign, gate, loopstatement, revision, tiprun
from ludics.fleetworker.config import Config, SpecError, box_correctness_slots, box_cpu_on_tokens, box_gpu_tokens
from ludics.fleetworker.execution import endpoint_map, field, gh_timeout, listing, records_of
from ludics.fleetworker.loopstatement import HEARTBEAT, VALID_FACTOR, Event, Publisher, Statement
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import LEASE_LOST_STATUS
from ludics.fleetworker.registry import one_line
from ludics.fleetworker.slot import Reservation, lane_slot, slot_order
from ludics.fleetworker.tiprun import LOOP as GPU_LOOP, WITHIN, next_id, running_at, started_run
from ludics.fleetworker.transport import Done, is_local, run
from ludics.fleetworker.wave import OVERDUE_AFTER, POLL, USAGE, Loop, Wave, acquire_startup_lock, load_wave, loop_lock, loop_log, shim
from ludics.fleetworker.wavebrief import write_atomically

JUDGED = ("pass", "fail", "timeout")
NAMED, NAMED_WIDTH = 3, 160  # THE RED LINES: how many, and how much of each, the RED line holds
SHA40 = re.compile(r"[0-9a-f]{40}")
STARTED = re.compile(r"TIP-RUN STARTED (\S+) (\S+) ([0-9a-f]{40}) (\S.*)")
CREDITED = re.compile(r"TIP-RUN CREDITED (\S+) (\S+) ([0-9a-f]{40}) ([0-9a-f]{40}) (\S+)")
CONCLUDED = re.compile(r"TIP-RUN CONCLUDED (\S+) (\S+) (\S+) (\S+) (\S.*)")  # a run directory may hold spaces

sleep: Callable[[float], None] = time.sleep  # the tests' seam
clock: Callable[[], float] = time.monotonic  # the failover streak's clock, the tests' seam too
wall: Callable[[], float] = time.time  # THE STATEMENT's clock (written, valid-until, the heartbeat)
WAKE_AGAIN = 900  # seconds before a box is woken again: under the idle policy's 30 minutes
STATEMENT_READ = 60  # seconds a statement write's registry read may take (a stalled anchor: the facts it has)


def workers_slots(cfg: Config, box: str) -> str:
    """The slots of ``box`` that workers' batches can take beside the loop's reservation (THE RESERVED
    SLOT), by the slot's own rules."""
    try:
        cap, tokens = box_correctness_slots(cfg, box), box_gpu_tokens(cfg, box)
        shared = box_cpu_on_tokens(cfg, box)
    except SpecError:
        return "one fewer of its slots"
    tokens = tokens if tokens < cap else 0  # as many tokens as slots never bind (slot.py)
    reservation = Reservation(cap, "", False) if cap >= 2 else None  # one slot reserves nothing (slot.py)
    lane = lane_slot(cap, tokens, reservation, shared)

    def order(cpu: bool, short: bool) -> list[int]:
        return slot_order(cap, tokens, cpu, reservation, lane, short, shared)

    count = f"{len(order(True, False))} of {cap} slots"
    if tokens:
        count += f" with --cpu, {len(order(False, False))} {'of them ' if shared else ''}with a GPU"
    if lane is None:
        return f"{count}; no short-batch lane"
    takers = [name for name, cpu in (("--cpu ", True), ("GPU ", False)) if lane in order(cpu, True)]
    kind = takers[0] if len(takers) == 1 else ""
    return f"{count}; slot {lane} is the short-batch lane ({kind}--short)"


class End(Exception):
    def __init__(self, rc: int) -> None:
        super().__init__(rc)
        self.rc = rc


@dataclass
class Driver:
    cfg: Config
    wave: Wave
    loop: Loop
    log: TextIO
    last: str = ""  # the last judged commit
    home_slot: str = ""  # THE RESERVED SLOT: the home box's reservation id
    standby_slot: str = ""  # the standby's, while failed over
    down_since: float | None = None  # the failover streak's start (clock)
    woken: dict[str, float] = dataclasses.field(default_factory=dict[str, float])  # THE WAKE: each box's last (clock)
    # THE STATEMENT (loopstatement.py): the last live write (wall), whether one is owed, the red span's
    # green, and the registry snapshot THE RECOVERY read.
    written_at: float | None = None
    owed: bool = True
    green: tuple[str, str, str] | None = None  # (red sha, green sha, green's record id)
    publisher: Publisher | None = None
    published: tuple[Event | None, Event | None] | None = None  # the facts of the last write that landed
    snapshot: list[dict[str, Any]] | None = None  # the registry as mine() last read it
    retry_at: float = 0.0  # a failed write is retried no sooner than one poll later (wall)
    covering: bool = True  # the run waited on is one the statement may credit (a recovered one may not be)
    publishes: bool = True  # False for --rerun, which never writes the statement, whatever ends it

    @property
    def prefix(self) -> str:
        return f"{self.wave.wave}-{self.loop.name}"

    @property
    def payload(self) -> str:
        return os.path.join(self.wave.directory, "logs", f"loop-{self.loop.name}.json")

    def say(self, text: str) -> None:
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} LOOP {self.loop.name} {text}"
        cli.say(line)
        self.log.write(line + "\n")
        self.log.flush()

    def end(self, rc: int, text: str) -> End:
        word = text.split(" ", 1)[0].rstrip(":")
        why = {"STOPPED": "stop-file", "RED": "red", "CANCELLED": "cancelled", "REFUSED": "refused"}.get(word, "unknown")
        self.write("stopped", why)  # THE STATEMENT: withdrawn before the terminal line, which stays last
        self.say(text)
        return End(rc)

    def stopped(self) -> bool:
        # lexists (#1076): a stop file that is a dangling or looping link is there; exists() said
        # it was not. The wave directory is searchable, since this loop's log is open under it.
        return any(os.path.lexists(os.path.join(self.wave.directory, f))
                   for f in ("loops.stop", f"loop-{self.loop.name}.stop"))

    def fleet(self, *args: str) -> Done:
        return run([shim(self.cfg), *args], capture=True)

    # --- recovery -----------------------------------------------------------------------------

    def mine(self) -> list[dict[str, Any]]:
        listed = listing(self.cfg)
        records = records_of(listed.out) if listed.rc == 0 else None
        if records is None:
            raise self.end(4, f"UNKNOWN: the anchor's registry could not be read (exit {listed.rc}); nothing started")
        self.snapshot = records
        return self.numbered(records)

    def numbered(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return tiprun.numbered(self.prefix, records)

    # --- THE STATEMENT (loopstatement.py) ----------------------------------------------------------

    def facts(self, records: list[dict[str, Any]]) -> tuple[Event | None, Event | None]:
        """(judged, started) off the registry: the newest of the loop's own runs concluded pass, fail
        or timeout that carries the cc loop's coverage mark, ``"integration": true``, and the newest
        that moved to ``running``, each with the registry's time."""
        judged: Event | None = None
        started: Event | None = None
        for r in self.numbered(records):
            if not self.eligible(r):
                continue  # not this loop's run as its entry stands (WHO WRITES)
            sha, rid, box = str(r.get("observed_sha")), str(r.get("request_id")), str(field(r, "request", "execution_host"))
            at = loopstatement.utc_of(running_at(r)[0])
            if at is not None:
                started = Event(sha, at, rid, box)
            concluded_at = loopstatement.utc_of(r.get("updated_at"))
            if r.get("state") == "concluded" and r.get("verdict") in JUDGED and concluded_at is not None:
                credit = (r["credit"]["sha"], r["credit"]["record"]) if "credit" in r else None
                judged = Event(sha, concluded_at, rid, box, str(r.get("verdict")), credit)
        return judged, started

    def eligible(self, r: dict[str, Any]) -> bool:
        return tiprun.eligible(r, self.wave.wave, self.wave.repository, self.loop.command, self.loop.tip, self.loop.backend)

    def write(self, state: str, why: str = "") -> None:
        """Publish the statement; a failure is a NOTE and owes the write again, one poll later (never
        fatal, and never a busy retry: a persistent refusal costs one attempt per poll)."""
        if self.publish_statement(state, why):
            self.retry_at = 0.0
        else:
            self.retry_at = wall() + self.loop.poll

    def publish_statement(self, state: str, why: str) -> bool:
        """``write``'s body: True when nothing failed (nothing to write counts)."""
        if not (self.loop.backend and self.publishes):
            return True
        if self.publisher is None:
            self.publisher = Publisher(self.wave.repository, loopstatement.ref_name(self.loop.backend, self.loop.tip),
                                       gh_timeout(self.cfg), {})
        listed = listing(self.cfg, timeout=STATEMENT_READ)  # bounded: a stalled anchor never holds a terminal line
        records = records_of(listed.out) if listed.rc == 0 else None
        unread = f"the anchor's registry could not be read (exit {listed.rc})"
        now = wall()
        if records is None and state == "live":
            # A live write states fresh facts or none: cached ones would renew a stale judgment.
            return self.unpublished(state, unread)
        if records is None and self.published is None:
            # A stop a driver makes before publishing anything withdraws the ref's own statement as it
            # stands -- its producer, command and events -- relabelling nothing.
            before = self.previous()
            if not isinstance(before, Statement):
                return self.unpublished(state, f"{unread}, and the ref's own statement "
                                       + ("is not there" if before is None else f"was unread: {before}") + "; the ref is left as it is")
            st = dataclasses.replace(before, state="stopped", written=loopstatement.utc(now), valid_until="", why=why)
            return self.landed(st, before.parent, now, (before.judged, before.started))
        judged, started = self.facts(records) if records is not None else (self.published or (None, None))
        green = self.green[1:] if self.green and judged and judged.verdict != "pass" and judged.sha == self.green[0] else None
        if green is None and judged and judged.verdict != "pass":
            # The span a driver before this one reported, kept while its red is still the judgment; a
            # failed read leaves the ref as it is rather than drop a green it may hold.
            before = self.previous()
            if isinstance(before, str):
                return self.unpublished(state, f"the ref's own statement was unread ({before}), so a green it holds for"
                                               f" {judged.record} is unknown; the ref is left as it is")
            if before and before.green and before.judged and (before.judged.sha, before.judged.record) == (judged.sha, judged.record):
                green = before.green
        st = Statement(self.wave.repository, self.loop.tip, self.loop.backend, self.wave.wave, self.loop.name,
                       loopstatement.command_line(self.loop.command), state, loopstatement.utc(now),
                       loopstatement.utc(now + VALID_FACTOR * HEARTBEAT + self.loop.poll) if state == "live" else "",
                       why if state == "stopped" else "", judged, started, green)
        return self.landed(st, st.parent, now, (judged, started))

    def unpublished(self, state: str, why: str) -> bool:
        self.owed = True
        self.say(f"NOTE statement not published ({state}): {why}")
        return False

    def landed(self, st: Statement, parent: str, now: float, facts: tuple[Event | None, Event | None]) -> bool:
        """Publish ``st`` on ``parent`` (the tip read now when it has none); True once the ref names it."""
        if not parent:
            tip = revision.branch_head(self.wave.repository, self.loop.tip, gh_timeout(self.cfg))
            if not isinstance(tip, str):
                return self.unpublished(st.state, f"nothing judged or started, and the tip is unread ({tip[0]})")
            parent = tip
        assert self.publisher is not None
        failed = self.publisher.publish(parent, loopstatement.render(st))
        if failed:
            return self.unpublished(st.state, failed)
        self.owed = False
        self.published = facts
        self.written_at = now if st.state == "live" else None
        return True

    def previous(self) -> Statement | str | None:
        """The statement the ref holds now (None: no ref, or no statement of this repository, branch
        and backend there), or why it could not be read."""
        if self.publisher is None:
            return None
        found = self.publisher.read()
        if isinstance(found, Statement) and (found.repository.lower(), found.branch, found.backend) != (
                self.wave.repository.lower(), self.loop.tip, self.loop.backend):
            return None
        return found

    def due(self) -> float | None:
        """When the next ``live`` write is due (wall), or None when none is: HEARTBEAT after the last
        write, at once when one is owed, and never sooner than a failed write's retry."""
        if not self.loop.backend:
            return None
        due = wall() if self.owed or self.written_at is None else self.written_at + HEARTBEAT
        return max(due, self.retry_at)

    def refresh(self) -> None:
        """THE BOUND: write ``live`` when one is due. Called only where the loop covers the tip: idle
        at a judged tip it just read, or waiting on a run it started."""
        due = self.due()
        if due is not None and wall() >= due:
            self.write("live")

    def until_heartbeat(self, bound: float) -> float:
        """``bound`` cut to the next due write (THE BOUND's cadence), never under a second."""
        due = self.due()
        return bound if due is None else max(1.0, min(bound, due - wall()))

    def report_span(self, rid: str, red: str, records: list[dict[str, Any]]) -> None:
        """THE RED SPAN, said before the red's terminal line."""
        greens = {str(r.get("observed_sha")) for r in gate.loop_records(records, self.wave.repository)
                  if r.get("verdict") == "pass"}
        span = loopstatement.red_span(self.wave.repository, red, greens, gh_timeout(self.cfg))
        head = f"SPAN {rid}:"  # never RED first: wave heartbeat's alert reads LOOP <name> RED as the verdict
        if span.red_was_green:
            self.say(f"{head} NOTE {red} was also judged green by a pass: the red may be a flake, no merge lies between")
        if span.green:
            record = next((str(r.get("request_id")) for r in reversed(gate.loop_records(records, self.wave.repository))
                           if r.get("verdict") == "pass" and r.get("observed_sha") == span.green), "-")
            self.green = (red, span.green, record)
            self.say(f"{head} last green {span.green} ({record}); {len(span.landings)} merge(s) since, oldest first:")
        else:
            self.say(f"{head} the span is incomplete: {span.why}; the {len(span.landings)} commit(s) read, oldest first:")
        self.say_landings(head, span)

    def report_unlogged(self, passed: dict[str, Any], before: str) -> None:
        """THE RECOVERY's report of a pass or credit the registry holds and this loop's log does not: the
        driver before ended after the conclusion and before its line, and the tip is not run again."""
        rid = str(passed.get("request_id"))
        said = re.compile(rf"\S+ LOOP {re.escape(self.loop.name)} (?:PASS|CREDITED) {re.escape(rid)}(?: .*)?")
        with open(self.log.name, encoding="utf-8", errors="replace") as f:
            if any(said.fullmatch(line.rstrip("\n")) for line in f):
                return
        self.report_landings(rid, before)
        self.say(f"{'CREDITED' if 'credit' in passed else 'PASS'} {rid} at {self.last} (recorded; the driver before did not say it)")

    def say_landings(self, head: str, span: loopstatement.Span) -> None:
        for sha, subject in span.landings:
            self.say(f"{head} {sha} {shlex.quote(subject)}")  # the subject is the repository's text

    def report_landings(self, rid: str, before: str) -> None:
        """THE LANDINGS, said before the line of the pass or credit that made ``self.last`` the judged
        commit, so a driver that dies between them leaves the judgment for ``report_unlogged``."""
        if not self.loop.backend or before == self.last:
            return
        head = f"SPAN {rid}:"
        if not before:
            self.say(f"{head} the landings it covers are unknown: this driver knows no commit judged before it")
            return
        span = loopstatement.red_span(self.wave.repository, self.last, {before}, gh_timeout(self.cfg))
        self.say(f"{head} covers {len(span.landings)} landing(s) since {before}, oldest first:" if span.green else
                 f"{head} the landings it covers are incomplete: {span.why}; the {len(span.landings)} commit(s) read, oldest first:")
        self.say_landings(head, span)

    # --- the reserved slot ------------------------------------------------------------------------

    def reservations(self) -> list[dict[str, Any]]:
        """This loop's outstanding slot reservations on every box (THE RESERVED SLOT): a record of this
        wave marked ``slot_reservation`` whose id is ``<prefix>-slot-<its own execution_host>-<n>``."""
        listed = listing(self.cfg, None, {"active": True, "compact": True})
        records = records_of(listed.out) if listed.rc == 0 else None
        if records is None:
            raise self.end(4, f"UNKNOWN: the anchor's registry could not be read (exit {listed.rc}); nothing started")
        found: list[dict[str, Any]] = []
        for r in records:
            rid, host = r.get("request_id"), field(r, "request", "execution_host")
            if (r.get("state") != "concluded" and r.get("slot_reservation") is True and isinstance(rid, str)
                    and field(r, "request", "wave") == self.wave.wave and isinstance(host, str) and host
                    and re.fullmatch(re.escape(f"{self.prefix}-slot-{host}") + r"-[0-9]+", rid, re.IGNORECASE)):
                found.append(r)
        return found

    def held(self, box: str) -> list[dict[str, Any]]:
        """This loop's outstanding slot reservations on ``box`` (THE RESERVED SLOT)."""
        # The host exactly, as tip-run's reserved refusal and the registry compare it (only ids fold case).
        return [r for r in self.reservations() if field(r, "request", "execution_host") == box]

    def ensure(self, box: str, checkout: str) -> str:
        """The loop's reservation on ``box``: the outstanding one, else a new one."""
        held = self.held(box)
        if len(held) > 1:
            raise self.end(4, f"UNKNOWN: {', '.join(str(r.get('request_id')) for r in held)} are all outstanding"
                              f" on {box}; reconcile them to one, nothing started")
        slots = workers_slots(self.cfg, box)
        if held:
            self.say(f"RESERVED {held[0]['request_id']} on {box} (outstanding, kept): workers' batches there take {slots}")
            return str(held[0]["request_id"])
        listed = listing(self.cfg)
        records = records_of(listed.out) if listed.rc == 0 else []
        rid = next_id(records or [], f"{self.prefix}-slot-{box}")
        payload = {**payload_of(self.wave, self.loop), "request_id": rid, "execution_host": box,
                   "purpose": f"{self.loop.purpose} (the loop's reserved slot)",
                   "requested_revision": f"head-of:{self.loop.tip}", "standing": True,
                   "checkout": checkout, "slot_reservation": True}
        payload.pop("integration", None)
        path = os.path.join(self.wave.directory, "logs", f"loop-{self.loop.name}-slot-{box}.json")
        write_atomically(path, json.dumps(payload, separators=(",", ":")) + "\n")
        done = self.fleet("execution", "run", path)
        if done.rc != 0:
            word = "UNKNOWN" if done.rc == 4 else "REFUSED"
            raise self.end(4 if done.rc == 4 else 1, f"{word}: the slot reservation {rid} on {box} was not taken"
                                                    f" (execution run exited {done.rc}): {done.out.strip()[-300:]!r}")
        self.say(f"RESERVED {rid} on {box}: workers' batches there take {slots}")
        return rid

    def release(self, held: list[dict[str, Any]], why: str = "") -> None:
        """Conclude these reservations of the loop (a reservation names no run: not-launched)."""
        for r in held:
            rid, box = str(r["request_id"]), str(field(r, "request", "execution_host"))
            done_payload = {"request_id": rid, "verdict": "not-launched", "log": "-",
                            "evidence": f"wave loop {self.loop.name}: the loop's reserved slot on {box} released"}
            path = os.path.join(self.wave.directory, "logs", f"loop-{self.loop.name}-release.json")
            write_atomically(path, json.dumps(done_payload, separators=(",", ":")) + "\n")
            done = self.fleet("execution", "conclude", path)
            if done.rc != 0:
                raise self.end(4, f"UNKNOWN: the slot reservation {rid} on {box} was not released"
                                  f" (execution conclude exited {done.rc}): {done.out.strip()[-300:]!r}")
            self.say(f"RELEASED {rid} on {box}" + (f": {why}" if why else ""))

    def release_stale(self) -> None:
        """THE MOVE: conclude the loop's reservations on a box that is neither its home nor its standby
        now (every one, when the entry no longer says ``reserve_slot``)."""
        current: set[str] = {b for b, _ in self.boxes()} if self.loop.reserve_slot else set()
        stale = [r for r in self.reservations() if field(r, "request", "execution_host") not in current]
        why = "no longer the loop's home or standby" if self.loop.reserve_slot else "the loop no longer reserves a slot"
        self.release(stale, why)

    def boxes(self) -> list[tuple[str, str]]:
        """The loop's (box, checkout) pairs: home, then the standby."""
        return self.loop.places()

    def of_leg(self, record: dict[str, Any]) -> bool:
        """Whether the run judges a tip for this loop's leg (THE LEG); any run does where it has none."""
        return not self.loop.leg or record.get("integration_leg") == self.loop.leg

    def recover(self, resume_after: str) -> str | None:
        """The id of the run to wait on, or None to go to the tip; sets the last judged commit."""
        mine = self.mine()
        outstanding = [r for r in mine if r.get("state") != "concluded"]
        # A statement loop takes as judged only a run its statement may credit (WHO WRITES): a tip an
        # older command, branch or pin judged is run again, so only a matching run satisfies it.
        judged = [r for r in mine if r.get("state") == "concluded" and r.get("verdict") in JUDGED
                  and isinstance(r.get("observed_sha"), str) and (not self.loop.backend or self.eligible(r))
                  and self.of_leg(r)]
        self.last = str(judged[-1]["observed_sha"]) if judged else ""
        if judged and judged[-1].get("verdict") == "pass":
            self.report_unlogged(judged[-1], str(judged[-2]["observed_sha"]) if len(judged) > 1 else "")
        if outstanding:
            shapes = ", ".join(f"{r.get('request_id')} ({r.get('state')})" for r in outstanding)
            only = outstanding[0]
            if len(outstanding) > 1 or only.get("state") != "running" or isinstance(started_run(only), str):
                raise self.end(4, f"UNKNOWN: outstanding {shapes} is not one run tip-run started; reconcile it, nothing started")
            self.say(f"RESUME {only.get('request_id')}: running on {field(only, 'request', 'execution_host')}, waiting on it")
            self.covering = (not self.loop.backend or self.eligible(only)) and self.of_leg(only)
            return str(only.get("request_id"))
        latest = [r for r in mine if r.get("verdict") != "not-launched"]
        if latest and latest[-1].get("verdict") != "pass":
            rid, verdict = str(latest[-1].get("request_id")), str(latest[-1].get("verdict"))
            if rid.lower() != resume_after.lower():
                word = "CANCELLED" if verdict == "cancelled" else "RED"
                red = latest[-1].get("observed_sha")
                if word == "RED" and self.loop.backend and isinstance(red, str) and SHA40.fullmatch(red):
                    self.report_span(rid, red, self.snapshot or [])  # the read that found the red
                raise self.end(1, f"{word} {rid} (recorded, {verdict} at {latest[-1].get('observed_sha')}): triage it"
                                  f" (references/integration-loop.md, *On a red at the tip*), then restart with --resume-after {rid}")
            self.say(f"RESUME past {rid} ({verdict}), as --resume-after names it")
            self.last = ""  # explicit recovery judges the current tip again
        if self.last:
            self.say(f"RESUME last judged {self.last}")
        return None

    def rerun(self, red_id: str, command: list[str]) -> int:
        # Never --full-loop: a targeted pass keeps its backend pin and is no last green (the header).
        red = next((r for r in self.mine() if str(r.get("request_id")).lower() == red_id.lower()), None)
        if (red is None or red.get("state") != "concluded" or red.get("verdict") not in ("fail", "timeout")
                or not isinstance(red.get("observed_sha"), str) or not SHA40.fullmatch(red["observed_sha"])):
            die("wave loop --rerun: name this loop's concluded fail/timeout record with a full observed SHA")
        # THE RESERVED SLOT: where the red ran (home or the standby), under that box's reservation.
        box, checkout = next(((b, c) for b, c in self.boxes() if b == field(red, "request", "execution_host")), self.boxes()[0])
        held = self.held(box) if self.loop.reserve_slot else []
        payload = payload_of(self.wave, self.loop)
        payload.pop("integration", None)
        payload["requested_revision"] = red["observed_sha"]
        payload["execution_host"] = box
        path = os.path.join(self.wave.directory, "logs", f"loop-{self.loop.name}-rerun.json")
        write_atomically(path, json.dumps(payload, separators=(",", ":")) + "\n")
        done = self.fleet("execution", "tip-run", path, "--id-prefix", self.prefix + "-rerun",
                          "--checkout", checkout, *(["--cpu"] if self.loop.cpu else []),
                          *(["--reserved", str(held[0]["request_id"])] if len(held) == 1 else []), "--", *command)
        cli.say(done.out.rstrip("\n"))
        return done.rc

    # --- the steps ----------------------------------------------------------------------------

    def start(self, tip: str) -> str | None:
        """The started run's id, or None after a yield; with a standby, THE RESERVED SLOT's failover."""
        started = self.start_on(tip, self.loop.box, self.loop.checkout, self.payload, self.home_slot)
        standby = self.loop.standby
        if started is not None:
            self.down_since = None
            if self.standby_slot and standby is not None:
                self.say(f"RETURNED to {self.loop.box}: {started} runs at home; releasing the standby's slot")
                self.release(self.held(standby.box))
                self.standby_slot = ""
            return started
        if standby is None:
            return None
        now = clock()
        if self.down_since is None:
            self.down_since = now
        if not self.standby_slot:
            if now - self.down_since < self.loop.failover_after:
                return None
            self.standby_slot = self.ensure(standby.box, standby.checkout)
            self.say(f"FAILOVER to {standby.box}: {self.loop.box} has refused every start for {int(now - self.down_since)}s"
                     f" (failover_after {self.loop.failover_after}s); the loop runs on {standby.box} until a start at"
                     f" home succeeds")
        path = os.path.join(self.wave.directory, "logs", f"loop-{self.loop.name}-standby.json")
        write_atomically(path, json.dumps({**payload_of(self.wave, self.loop), "execution_host": standby.box},
                                          separators=(",", ":")) + "\n")
        return self.start_on(tip, standby.box, standby.checkout, path, self.standby_slot)

    def rouse(self, box: str) -> None:
        """THE WAKE (the header)."""
        if is_local(self.cfg, box) or clock() - self.woken.get(box, -math.inf) < WAKE_AGAIN:
            return
        if split := assign.roster_split(self.cfg, endpoint_map(self.cfg)):
            return self.say(f"NOTE: {box} is not woken ({split}); starting there as it is")
        held = assign.lease_held(self.cfg)
        if held == LEASE_LOST_STATUS:
            # No statement: the loop is the lease holder's to speak for now.
            self.say(f"LEASE LOST: this session holds no lease, so {box} is not woken and nothing is started")
            raise End(1)
        if held != 0:
            return self.say(f"NOTE: {box} is not woken (the lease check exited {held}, so whether this session holds one"
                            " is unknown); starting there as it is")
        self.woken[box] = clock()
        rc, why = assign.wake(self.cfg, box)
        if rc != 0:
            self.say(f"NOTE: {box} was not woken ({why or f'the wake exited {rc}'}); starting there as it is")

    def start_on(self, tip: str, box: str, checkout: str, payload: str, reserved: str) -> str | None:
        """One tip-run on ``box``: the started run's id, or None after a yield."""
        if self.loop.wake:
            self.rouse(box)
        args = ["execution", "tip-run", payload, "--tip", self.loop.tip, "--id-prefix", self.prefix,
                "--checkout", checkout, *(["--cpu"] if self.loop.cpu else []),
                *(["--reserved", reserved] if reserved else []), *(["--leg", self.loop.leg] if self.loop.leg else []),
                *(["--full-loop"] if self.loop.purpose.startswith(GPU_LOOP) else []),
                *(["--pin-backend", self.loop.backend, "--credit"] if self.loop.backend and not self.loop.purpose.startswith(GPU_LOOP)
                  else ["--pin-backend", self.loop.backend] if self.loop.backend else []),
                *(["--poll", str(self.loop.poll)] if self.loop.poll != POLL and not reserved else []),
                *(["--overdue-after", str(self.loop.overdue_after)] if self.loop.overdue_after != OVERDUE_AFTER and not reserved
                  else []), "--", *self.loop.command]
        done = self.fleet(*args)
        lines = done.out.split("\n")
        if done.rc == 0:
            for line in lines:
                credited = CREDITED.fullmatch(line)
                if credited:
                    before = self.last
                    rid, host, self.last, source, citation = credited.groups()
                    self.write("live")
                    self.report_landings(rid, before)
                    self.say(f"CREDITED {rid} on {host} at {self.last} from {citation} at {source}")
                    return ""  # successful placement, no run to wait on
                found = STARTED.fullmatch(line)
                if found:
                    self.say(f"STARTED {found.group(1)} on {found.group(2)} at {found.group(3)}")
                    self.covering = True
                    self.write("live")
                    return found.group(1)
            raise self.end(4, f"UNKNOWN: tip-run exited 0 with no TIP-RUN STARTED line: {done.out.strip()[-300:]!r}")
        if done.rc == 1:
            said = next((l for l in lines if l.startswith("TIP-RUN NOT STARTED ")), done.out.strip()[-300:])
            self.say(f"NOT STARTED at {tip} on {box}: {said}")  # THE BOUND: a refused start renews nothing
            return None
        raise self.end(2 if done.rc == 2 else 4, f"UNKNOWN: tip-run exited {done.rc}: {done.out.strip()[-300:]!r}")

    def failing(self, box: str, run_dir: str) -> str:
        """THE RED LINES (the header): what the RED line says beside the log, or ''."""
        if not self.loop.red_lines:
            return ""
        lines = "the record names no run directory" if "-" in (box, run_dir) else tiprun.red_lines(self.cfg, box, run_dir, self.loop.red_lines)
        if isinstance(lines, str):
            return f"; failing tests unread: {one_line(lines)}"
        if not lines:
            return "; no line of it matches red_lines"
        rest = f" (and {len(lines) - NAMED} more)" if len(lines) > NAMED else ""
        return f"; failing: {'; '.join(one_line(line[:NAMED_WIDTH]) for line in lines[:NAMED])}{rest}"

    def wait(self, request_id: str) -> bool:
        """True when the run passed; False after a not-launched end; End otherwise."""
        while True:
            if self.stopped():
                raise self.end(0, f"STOPPED (stop file), {request_id} left running: a restart resumes it")
            if self.covering:
                self.refresh()
            within = math.ceil(self.until_heartbeat(WITHIN)) if self.covering else WITHIN
            done = self.fleet("execution", "tip-run", "--wait", request_id,
                              *(["--within", str(max(1, within))] if within < WITHIN else []))
            if done.rc == 3:
                continue
            found = next((m for l in done.out.split("\n") if (m := CONCLUDED.fullmatch(l)) and m.group(1) == request_id), None)
            if done.rc != 0 or found is None:
                raise self.end(4, f"UNKNOWN: tip-run --wait {request_id} exited {done.rc}: {done.out.strip()[-300:]!r}")
            verdict, sha = found.group(2), found.group(4)
            if verdict == "pass" and SHA40.fullmatch(sha):
                if self.covering:
                    before, self.last = self.last, sha
                    self.write("live")
                    self.report_landings(request_id, before)
                    self.say(f"PASS {request_id} at {sha}")
                else:  # a recovered run of an older command, branch or pin: the tip is run again
                    self.say(f"PASS {request_id} at {sha}, a run of the entry as it was: the tip is run again as it stands")
                return True
            if verdict in ("fail", "timeout"):
                if self.loop.backend and SHA40.fullmatch(sha):
                    listed = listing(self.cfg, timeout=loopstatement.SPAN_DEADLINE)
                    records = records_of(listed.out) if listed.rc == 0 else None
                    if records is None:
                        self.say(f"SPAN {request_id}: the span is unknown: the anchor's registry could not be read"
                                 f" (exit {listed.rc})")
                    else:
                        self.report_span(request_id, sha, records)
                # tip-run's THE HALT NOTE, carried onto the RED line the coordinator reads.
                halt = f"TIP-RUN HALT {request_id} "
                note = next((l[len(halt):] for l in done.out.split("\n") if l.startswith(halt)), "")
                raise self.end(1, f"RED {request_id} ({verdict} at {sha}, log {found.group(5)}"
                                  f"{self.failing(found.group(3), found.group(5))}): the coordinator's"
                                  " *On a red at the tip* (references/integration-loop.md), then restart with --resume-after " + request_id
                                  + (f" -- {note}" if note else ""))
            if verdict == "cancelled":
                raise self.end(1, f"CANCELLED {request_id} at {sha}: restart with --resume-after {request_id} to go on")
            if verdict == "not-launched":
                self.say(f"NOT STARTED {request_id}: concluded not-launched")
                return False
            raise self.end(4, f"UNKNOWN: {request_id} concluded {verdict!r}")

    def drive(self, resume_after: str) -> int:
        try:
            self.release_stale()
            if self.loop.reserve_slot:
                self.home_slot = self.ensure(self.loop.box, self.loop.checkout)
                spare = self.held(self.loop.standby.box) if self.loop.standby is not None else []
                if spare and self.loop.standby is not None:
                    self.standby_slot = str(spare[0]["request_id"])
                    self.say(f"RESUME failed over to {self.loop.standby.box} ({self.standby_slot} outstanding)")
            pending = self.recover(resume_after)
            while True:
                if self.stopped():
                    raise self.end(0, "STOPPED (stop file)")
                if pending is not None:
                    if not self.wait(pending):
                        sleep(self.loop.poll)
                    pending = None
                    continue
                tip = revision.branch_head(self.wave.repository, self.loop.tip, gh_timeout(self.cfg))
                if not isinstance(tip, str):
                    self.say(f"NOTE the tip of {self.loop.tip} is unread ({tip[0]}); polling")  # renews nothing
                    sleep(self.loop.poll)
                    continue
                if tip == self.last:
                    if not self.standby_slot:
                        self.down_since = None  # only consecutive refusals of a start make a streak
                    self.refresh()  # THE BOUND: idle at the tip it judged, the loop covers it
                    sleep(self.until_heartbeat(self.loop.poll))
                    continue
                pending = self.start(tip)
                if pending is None:
                    sleep(self.loop.poll)
                elif pending == "":
                    pending = None  # a credit: read the tip again, as after a run
        except End as end:
            return end.rc


def payload_of(wave: Wave, loop: Loop) -> dict[str, Any]:
    payload: dict[str, Any] = {"wave": wave.wave, "worker": "coordinator", "transport": "coordinator",
                               "purpose": loop.purpose, "agent_host": wave.agent_host, "execution_host": loop.box,
                               "repository": wave.repository, "kind": "correctness"}
    if loop.integration:
        payload["integration"] = True
    return payload


def cmd_loop(cfg: Config, args: list[str]) -> int:
    if len(args) < 2 or args[0].startswith("--") or args[1].startswith("--"):
        die(f"wave loop: name the wave file and the loop; usage: {USAGE}")
    resume_after = ""
    rerun_id = ""
    release = False
    command: list[str] = []
    if len(args) >= 6 and args[2] == "--rerun" and args[3] and args[4] == "--":
        rerun_id, command = args[3], args[5:]
    elif args[2:] == ["--release"]:
        release = True
    elif args[2:]:
        if len(args) != 4 or args[2] != "--resume-after" or not args[3]:
            die(f"wave loop: takes --resume-after <request id>, --rerun <red id> -- <command> or --release; usage: {USAGE}")
        resume_after = args[3]
    wave = load_wave(args[0], "loop")
    loop = wave.loops.get(args[1])
    if loop is None:
        die(f"wave loop: the wave file has no loop {args[1]!r} (it has: {', '.join(wave.loops) or 'none'})")
    logs = os.path.join(wave.directory, "logs")
    try:
        os.makedirs(logs, exist_ok=True)
        lock = open(loop_lock(wave, loop.name), "a", encoding="utf-8")
    except OSError as exc:
        die(f"wave loop: cannot open the loop's lock in {logs} ({exc.strerror})")
    with lock:
        try:
            acquire_startup_lock(lock.fileno())
        except OSError:
            cli.say(f"LOOP {loop.name} REFUSED: another driver holds {lock.name}")
            return 1
        with open(loop_log(wave, loop.name), "a", encoding="utf-8") as log:
            driver = Driver(cfg, wave, loop, log)
            if release:
                try:
                    driver.release(driver.reservations())
                except End as end:
                    return end.rc
                driver.write("stopped", "release")  # THE STATEMENT: withdrawn at close-out
                driver.say("RELEASED: the loop holds no reserved slot")
                return 0
            if rerun_id:
                driver.publishes = False  # a targeted pass is no full-loop verdict (THE STATEMENT)
                try:
                    return driver.rerun(rerun_id, command)
                except End as end:
                    return end.rc
            write_atomically(driver.payload, json.dumps(payload_of(wave, loop), separators=(",", ":")) + "\n")
            return driver.drive(resume_after)

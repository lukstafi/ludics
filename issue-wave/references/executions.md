# Coordinator-owned execution reservations

Use `fleet-worker.sh execution` for every worker correctness or measurement run on a fleet box
and every coordinator integration run, with either provider and any transport: a CLI worker
running tests on its own agent host exactly as much as a native worker driving that host over
ssh. Agent residence never grants execution ownership. Python 3.12 or newer is required on the
anchor, where the registry runs, and on every box that runs batches, where `execution slot` runs
through `scripts/py` (ludics-lite#403); the per-box preflight asks for one in `scripts/py`'s own
order (`LUDICS_PY_CANDIDATES` honoured) and refuses a box with none, or with one that cannot
import fcntl. State lives in `FLEET_ANCHOR_STATE/executions`, under the existing coordinator lease
lock. Use the same fleet environment as `claim`.

The vocabulary is SKILL.md's: a worker *requests*, the coordinator *reserves* (one record in
this registry), and the *assignment* is the message that resumes the worker with the reserved
command.

## Exclusivity and the run-time slots

A `measurement` reservation is for timing-grade claims, and for a run that needs the box to
itself (a [dual-boot reboot](#bounded-native-windows-verification) ends everything there). A
behaviour check that happens to print timings is `correctness`, and its timings are reported as
shared-box (2026-09-25: a warm-cache A/B whose claim was which arms replay asked for an exclusive
mac-studio measurement, impossible while a wave shares the box, and was reclassified). A
measurement is exclusive: it is refused while anything is outstanding on its host, and
everything is refused while it is outstanding (standing reservations are suspended for it by a
[measurement window](#exclusivity-and-the-run-time-slots), not refused). A `correctness` reservation shares its
host with other correctness reservations up to the box's slots - `FLEET_BOX_CORRECTNESS_SLOTS`,
`<box>=<n>` pairs, `mac-studio=6 rog-nv-linux=4 minix-amd-linux=4 tuf-amd-linux=3 macbook-pro=4` with the
default roster and one slot for any box it does not name (`elite-nv-wsl`, a WSL guest). The default roster is the default set of boxes, whether
`FLEET_BOXES` is unset or exports those same boxes (ludics-lite#329), and `fleet-worker.sh
preflight` prints the count for every roster box (ludics-lite#157: the exclusivity was written for
measurement noise and for XProtect serializing fresh test binaries, and three workers' targeted
`-j 4` batches ran side by side on the Mac without a stall once the Developer Tools exemption was
in place). Keep one slot for WSL boxes because of the measured dxg bridge limit. The native GPU
boxes' counts were measured with 1-4 concurrent compile-inclusive targeted batches, each box under
an exclusive reservation (ludics-lite#316, #344), at the width each batch runs at: four `-j 4`
batches on minix-amd-linux (16 hip-width at once was green three ways; only dune's default 32 has
drained its device-wide SDMA queue pool), three `-j 8` on tuf-amd-linux, and two `-j 8` cuda
batches on rog-nv-linux, where three or more hit `CUDA_ERROR_OUT_OF_MEMORY` in 2 of 6 rungs while
two ran clean beside two cc batches. OCANNL's `tools/test-run.sh` injects those widths into a
native batch that names none (ahrefs/ocannl#1033; `tools/box-jobs.sh` restates the counts, so the
two change together), so a worker passes no `-j` for them. The kind does not silently change the
configured slot count.

Where the bound is the GPU and not the box, some of the slots are GPU tokens (ludics-lite#391):
`FLEET_BOX_GPU_TOKENS`, the same `<box>=<n>` grammar, `rog-nv-linux=2` with the default roster,
and one per slot on any box it does not name. So rog-nv-linux runs four slots, and at most two
batches hold its 12 GiB GPU. It is fail-closed: every batch is a GPU batch unless it declares
`execution slot --cpu` (a CPU backend such as OCANNL's cc, or a repository with no GPU work;
`--gpu` states the default), so a GPU batch whose caller forgot to say so is still counted, and
a CPU batch that forgot only waits longer. The tokens are the first N slot files, not a second
pool: a batch the script before #391 started holds one of rog's first two slots, so it counts as
a token while a box's checkout moves between the versions. `preflight` shows the tokens beside
the slots wherever they are fewer, as `rog-nv-linux=4(gpu=2)`.

The slot count is a RUN-TIME count, and `execution slot` is the single run-time mechanism
(ludics-lite#160): every correctness run on a box, assigned or standing, is wrapped in
`fleet-worker.sh execution slot [--wait <seconds>] [--wait-window[=<seconds>]] [--cpu|--gpu] [--deadline <seconds>] -- <command>` on that box, so the box never
carries more than its slots however the runs were authorized. A reservation carrying
`"standing": true` - a correctness record held for a worker's whole life, review waits and idle
included - consumes no slot; it stays outstanding for everything else, so a measurement still
needs the box to itself. The registry's cap stays a bound on how many non-standing reservations
may be outstanding on a box and is deliberately NOT subtracted from the run-time slots: a run
refused because of a record that is not running, its own included, is the defect ludics-lite#160
removed (2026-09-16: a fourth worker was refused a reservation while the three holding
mac-studio's slots were reading their briefs; six slots, not three, for the same reason - the
cap bounds concurrent load, never how many agents may be in flight).

`execution slot` runs on the worker's own box around one suite or batch: it refuses while a
measurement is outstanding on that box (except the measurement's own run, below), holds one of the box's N slots (a GPU token one, unless
`--cpu`) as a real flock for exactly as long as the command runs (the kernel drops it even when the batch is killed), and
returns the command's own status. It needs no coordinator lease, takes no `--box` (the slot is
the local box's), and refuses with a line beginning `EXECUTION SLOT REFUSED` - exit 1 for no
free slot or token, a measurement, a malformed spec or a local box name outside `FLEET_BOXES` (an alias
would lock and read measurements under a spelling of its own), 4 when the anchor's registry
cannot be read. Its lock files live under `FLEET_SLOT_STATE`
(`~/.local/state/fleet-execution-slots/<box>`), which is box-wide on purpose: `ISSUE_WAVE_STATE`
is each coordinator's own directory, and slots kept there would let two workers under different
coordinators each take slot 1 on one machine. The command after `--` is exec'd, not
interpreted, so a shell builtin or an `&&` chain goes as `sh -c '...'`, and a pipeline does not:
its status is its last stage's, so a failed suite piped through `tail` reads `rc=0`: **Never pipe a
suite** (ludics#989; plain `set -e` does not cover a pipe either). Steps that belong together go
joined with `&&`, as a script under `set -eo pipefail` that pipes nothing, or as one batch each, and
the log is read with `tail` or `grep` in a later call. `--bg <parent>`
(ludics-lite#181) is the same slot-held batch, detached under `bg-run.sh spawn`, whose one
foreground call prints the run directory at once; `bg-run.sh wait` blocks on it and `execution
conclude --from-bg-run` reads it.

**Which form a caller uses** (ludics#980) is the transport's, and the brief names it:

- **A native Claude worker: `--bg`, for every batch.** Its foreground call is moved to the
  background at the subagent cap, ~180 s, and a moved call holds nothing, so the worker yields on
  a run it believes it is blocking on ([Blocking on a run](native-claude.md#blocking-on-a-run)).
  That fits almost no batch, so there is no "can it outlast the cap?" judgment to make:

  ```
  fleet-worker.sh execution slot --bg <parent> --wait 1800 --wait-window [--cpu] -- <batch>  # prints <dir>
  bg-run.sh wait <dir>                                                                       # re-issued until rc=
  ```

  `rc=<n>` is the batch's status and `<dir>/log` its output. The slot's own refusal arrives the
  same way, as an `EXECUTION SLOT REFUSED` line in the log with its 1 or 4 in `rc=`, and nothing
  ran. A detached batch can afford a slot's long wait, hence `--wait 1800` where the default's
  600 s would fail a batch behind busy siblings. A [leg](#a-leg-on-another-box) or an `execution
  hold` is the same pair with `bg-run.sh spawn <parent> -- <the command>`: a leg's slot is the
  far box's and a hold takes none, and either's own run can outlast the cap.
- **A main session and a CLI or app Claude worker: the foreground `execution slot -- <batch>`.**
  It has no subagent cap, only the tool's 600 s maximum, and takes `--bg <parent>` for a batch
  that can outlast that, a window's wait included.
- **A Codex worker, native or CLI: no `--bg` rule.** It has no subagent cap and keeps the
  foreground command in its turn ([what a returned turn
  means](native-codex.md#what-a-returned-turn-means)); a local native one with managed exec
  sessions runs `bg-run.sh start` in that session when it needs a record, not `spawn` ([local
  managed command sessions](native-codex.md#local-managed-command-sessions)).

**Nested slots.** A held slot exports `FLEET_SLOT_HELD` (`<box> <slot> <slots> <gpu|cpu>`) to
its command, and an `execution slot` that finds it runs its command under the enclosing slot
instead of taking a second one (ahrefs/ocannl#1004). That lets a project runner take the slot
itself: OCANNL's `tools/test-run.sh` does, declaring `--cpu` when the backend it resolves is a
CPU one. It first asks `execution slot --probe`, which prints `EXECUTION SLOT PROBE <box> <slots>
<gpu tokens>` and takes no lock and reads no registry. It needs no Python 3.12, so a box
without one still answers, and the slot that follows refuses loudly. Any answer other than that line (a host
with no fleet name, or a fleet-worker.sh too old to have the probe) makes the runner run
without a slot, as it did before. A worker's wrapper around such a runner is harmless, because the runner runs inside
it. Without this, two slots per batch would fill a box at half its count, and a full box would
deadlock until the deadline. The marker is checked, not trusted: it has to name this box and a
slot that is held now, or it is reported and ignored. The GPU check reads the current token
spec rather than the marker, so a GPU batch inside a slot that an enclosing batch took as
`--cpu` is refused. A wrapper around a runner that may hold the GPU must therefore not declare
`--cpu`, and the runner's own declaration is the better one to rely on.
The probe's sibling read, `execution slot --holders` (ludics-lite#639), says who holds the box's
slots now: one JSON line per held slot (`box`, `event`, `at`, `slot`, `slots`, `kind` gpu|cpu,
`pid`, `user`, `command`, `cwd`, `source`, `unknown`), taking nothing, the holder read from
`/proc/locks`; where there is none (macOS) the slot is still listed, each field it cannot know
`null` and named in `unknown`. Each line's `record` (ludics-lite#712) is the holder record in the
slot file and whether the box confirms it is the holder's: `verdict` `confirmed` (the lock table
names the recorded pid, or, with no holder there, the recorded pid has the slot file open:
`/proc/<pid>/fd` on Linux, `lsof` elsewhere), `unconfirmed` (it does not; `pids` lists the
processes that do, without saying which one holds the lock) or `unknown` (`lsof` missing, timed
out or failed, or the pid is another user's process; never read as confirmed), with `by` naming the
reader and `why` the reason. Only a confirmed record shows its `command`, `taken`, `deadline` and
the cap `left` (seconds); a slot with no record has `record` `null`. After them come the batches waiting here (ludics-lite#719), one
`"event":"waiting"` line each, with `phase` (`window` while it waits out a measurement, `slot`
while it waits for a free slot), `kind`, `pid`, `command` and `since`, read from the
`waiting.<pid>` record each keeps flocked in the slot directory while it waits, so a waiter that
died is not listed. A leg waiting on its agent host for this box has no record here.

**The measurement's own run** (ludics-lite#480). A runner that takes the slot itself also does so
inside a measurement, where every slot is refused - so OCANNL's `tools/test-run.sh` was refused by
its own measurement (exit 75, `SLOT REFUSED`) five times in the 2026-09-30 wave, until briefs
carried `OCANNL_TOOL_FLEET_WORKER=none`. So a measurement runs under `fleet-worker.sh execution
hold --request <request_id> -- <runner command>`, which exports `FLEET_MEASUREMENT_HELD` (`<box>
<request_id>`) and holds a shared lock for as long as the runner's process tree runs; an
`execution slot` inside it runs its command under the hold, taking no slot and no second sleep
guard, and logs `inside measurement <id>`. `execution slot --probe` there appends `measurement
<id>` to its line. The marker is checked, not trusted: the registry's outstanding measurements
on this box must be exactly that request, and some `hold --request` on the box must hold its lock
now. A marker naming another box, an unknown or concluded request, or no live hold is reported
and ignored, so the batch is refused as any other is while a measurement is outstanding - and so
is every batch with no marker, an independent correctness batch on the measured box included.

**The measurement window** (ludics-lite#481). Every native worker holds a standing reservation on
its agent host for its whole life, so a measurement there was never admitted: the 2026-09-30 wave's
first Metal measurement on mac-studio waited about five hours, and the coordinator then opened each
"Metal window" by hand - concluding every standing reservation `cancelled` (a conclusion describing
no run), messaging the workers, measuring, and taking fresh reservations under invented ids. Now a
measurement on a box where standing reservations are outstanding is reserved with
`fleet-worker.sh execution window --deadline <seconds> <box> <reserve.json>` in place of
`execution run` (the deadline below). Under one
registry lock it refuses unless everything outstanding on the box is standing (an assigned
correctness run or another measurement still refuses it, naming the owners; an open window by
name), reserves and dispatches the measurement as `run` does (its record carries `"window": true`),
and moves each standing reservation there to state `suspended`, naming the measurement in
`suspended_by` and the state it left in `suspended_from`. It prints the measurement's record, and
on stderr `EXECUTION WINDOW <box>: <id> open; suspended <ids>`. Concluding the measurement, whatever
the verdict, restores every reservation it suspended to its former state, with the same request ids
(`EXECUTION WINDOW <box>: <id> concluded; restored <id> (<state>), ...` on stderr). An opening and a
conclusion each write several records, and a listing never sees one half done: every registry
action takes the anchor's `executions.lock`, a listing shared and a write exclusive (ludics-lite#711;
the snapshot contract and its boundary, a caller whose checkout predates it, are in `registry.py`'s
header). `execution window --deadline <seconds>` (at most a week) starts its budget when
`hold --request` opens after draining running batches, including the hold's setup and the
coordinator's conclusion latency (ludics#1193). Until that opening is published on the anchor,
waiters allow one hour for launch/drain plus the budget; once opened, they use its recorded end,
so a crashed holder remains bounded. Only the first opening counts; retries and nested holds
cannot renew it. At the provisional cutoff a bare waiter makes a final opening check bounded to
15 seconds plus at most 5 seconds of output drainage; a response saying only that the box is free
cannot admit a batch after its old cutoff. The stored legacy deadline remains assignment-based
so older fleet callers can still read and conclude records; their waits retain the older bound.
Current listings project the separate hold deadline. A failure to publish a known window's opening refuses the hold before its
command starts; an unreadable initial registry retains the hold's existing warning and fail-open
behaviour, so its waiters retain the pending bound. It bounds the waiters and nothing else.
A window that non-standing correctness records on the box (a worker's leg, a loop run) keep from
opening is answered *pending*, exit 3, leaving a mark a loop run's next start yields to (the loop run,
[below](#reserve-launch-observe-conclude); ludics#1187, #1356). `execution window --wait-pending <seconds>`
(after `--deadline`) asks again by itself every `FLEET_WINDOW_PENDING_POLL` seconds (60) until the
window opens or the bound, counted from the first pending answer, runs out; then it answers pending
as the plain form does, its last ask having renewed the mark (ludics#1208). The bound spends none
of `--deadline`'s budget, which starts at the hold's opening, and a gap answer met on the way is
waited out on its own budget as before. While the window is open:

- `execution slot` on the box refuses a batch with `EXECUTION SLOT REFUSED <box>: measurement window
  <id> is open on <box> ...`, so a caller knows to retry after it closes rather than to debug or to
  request; the measurement's own run is admitted inside its `hold --request`, as
  [above](#exclusivity-and-the-run-time-slots). `execution slot --wait-window[=<seconds>]`
  (ludics-lite#557) waits for the measurement instead, a window
  or not: it names the measurement, its box and its coordinator once (`EXECUTION SLOT <box>:
  measurement window <id> holds <box> (coordinator ...)`), says it is still waiting every 60
  seconds, re-reads the registry every `FLEET_SLOT_WINDOW_POLL` seconds (15), and refuses at
  its bound with `... still holds <box> after <n>s (--wait-window)`. A bare `--wait-window` waits
  to the deadline of the window it finds (`(--wait-window, to measurement <id>'s deadline <time>)`),
  short of an hour or past it, and an hour behind a measurement that records none; the latest of
  those it finds when it starts (ludics-lite#737); a pending window's first hold opening
  updates that initial bound once, and later windows cannot extend it. `--wait-window=<seconds>` waits
  exactly that. Once nothing is outstanding
  it waits for a slot as `--wait` says, each wait with its own bound. A measurement on another
  box never makes it wait, and it does not wait inside a measurement's hold (it would wait for
  its own measurement). It is a flag of its own rather than a wider `--wait`, so a runner's
  nested slot that relies on the immediate refusal is never parked for a whole window.
- a standing reservation taken on the box is queued into the window - admitted straight into
  `suspended` and restored with the others - so a worker's launch never waits for a window;
- a suspended reservation takes no dispatch, record or reconcile (the window owns its state), but
  may be concluded: a worker handing back mid-window ends its reservation as usual;
- a second `execution window` on the box is refused naming the open one. One measurement per window
  keeps the registry at one outstanding measurement per box, which the in-hold admission above
  relies on, and gives each request its own record, assignment and conclusion.

`execution list --active --compact` shows a suspended reservation by its state and its
`suspended_by`, and `--host <box>` narrows any listing to one box's records - an alias, such as
`rog` for `rog-nv-linux`, selecting its roster entry's by the endpoint map, and a name that is no
roster box refused - which is the read for "is a window open on this box". A retried `window` with the same payload never dispatches twice: it suspends any
standing reservation still outstanding there and prints the record. A standing reservation queued
into a window is not followed by the usual [refresh](#reserve-launch-observe-conclude) of the box,
which is measuring: `REFRESH DEFERRED <box>` names the refresh to run once the window concludes.

The refusal above is a registry read at the batch's start, so it cannot stop a batch that was
already running, or already waiting for a slot, when the window opened. **The drain** closes that:
`execution hold --request <id>` takes every slot of the box (`slot.1` up to the box's count, and
any other slot file there) before its runner starts, waiting for a running batch to end with
`EXECUTION HOLD <box>: measurement <id> waits for the batch in slot <n> to end`, and holds them
for as long as the runner's tree runs. Each take of a slot records its holder (pid, command,
`--deadline`) in the slot's lock file, and the drain reports that record on the next line, as
recorded: `EXECUTION HOLD <box>: measurement <id> waits on slot <n>: recorded holder pid <p>,
slot taken <t> ago, <cap>; for: <command>`, and again every five minutes
(`FLEET_HOLD_DRAIN_REPEAT`) as `still waits for slot <n> after <t>`. The line judges nothing about
the pid and advises nothing: look at it before stopping the batch, or stop the hold to give the box
back (ludics-lite#668). The line after it says whether the box confirms the record, as
`--holders`' `record` does: `EXECUTION HOLD <box>: measurement <id> slot <n>: recorded holder,
confirmed|unconfirmed|unknown (<why>)` (ludics-lite#712). Unconfirmed means the recorded pid does
not hold the slot (a stale record; or, read from open descriptors, a batch that outlived its
wrapper, which the lock table still names as its taker): the reason names the processes that have
the slot file open. So no batch runs beside the measurement however it was
admitted: a batch waiting for a slot either ends before the measurement starts or starts after it
ends. While such a hold is live a `FLEET_SLOT_HELD` marker is not trusted, since the slot it names
is held by the hold, not by an enclosing batch; the measurement's own runs carry its marker
instead. A hold nested in a live hold of the same measurement takes no slots (they are its
enclosing hold's), and a second, concurrent hold of it waits for the first to end. A batch under a
hold whose measurement is no longer outstanding runs under that hold, which holds the box's
slots, rather than waiting for one of them. The drain applies to every measurement, though only a
window's ever had batches to wait for. A slot file the hold cannot lock is a loud `WARNING`, never
a refused measurement, as with the marker.

**The GPU co-tenants** (ludics-lite#566). The drain keeps the fleet's batches off the box, but not
what the fleet does not run: in the 2026-10-05 wave a minix A/B was refused for its timing
windows, and the likeliest cause, a VS Code server sharing the integrated GPU, appeared nowhere in
the window's record. So `execution hold --request <id>` records the box's GPU-using processes
outside its own tree (the hold, its descendants and its command's process group) twice: just before
the runner starts, after the drain (written once it has started, so a runner that cannot be started
records nothing; `--deadline` counts from the runner's start, as ever), and once the runner has
ended, however it ended. It says each on
stderr (`EXECUTION HOLD <box>: measurement <id>: GPU co-tenants at open: ...`, then `at close:
...`) and appends each as a JSON line to
`<slot dir>/<box>/measurement.<id>.gpu.jsonl` on the box. The fields: `request_id` and `box` (the
registry's names), `hold_pid`, `event` (`opened` or `closed`), `at` (UTC), `probes` (one `{probe,
status, detail}` per source, `status` `ran`, `absent` or `failed`), `gpu_processes` (one `{pid,
user, command, probe}` per process and probe, plus `gpu_memory_mib` from nvidia-smi, or
`gpu_time_ns`, the client's cumulative GPU busy time as read, and from DRM `driver`), and
`own_tree_gpu_processes` (how many were left out as the hold's own). The sources, each read
exactly as `lib/ludics/fleetworker/cotenants.py`'s header states:

- **nvidia-smi** (CUDA boxes): `--query-compute-apps`, every user's CUDA contexts with their
  memory; a graphics-only client (Xorg, the compositor) is not a compute app and is not listed.
- **DRM fdinfo** (Linux, the AMD boxes' path): a process holding a `/dev/dri/*` descriptor, its
  driver and its `drm-engine-*` busy time from `/proc/<pid>/fdinfo`; only this user's processes
  are readable, so another user's (gdm's compositor, root's) are counted as unreadable in the
  probe's `detail`, not listed.
- **ioreg** (macOS): the `IOGPUDeviceUserClient`s (Apple Silicon's AGX clients) with their
  creator's pid and accumulated GPU time. Every app that ever drew holds one, so a snapshot
  lists dozens of mostly idle clients there.

It records PRESENCE, not usage: who was on the GPU at the two instants, with each probe's fields
as read. It does no before/after arithmetic; a reader comparing the two snapshots' cumulative
times does that themselves. The boundary in full is the module header's.

A conclusion of a measurement (`conclude <json>`, `--from-run` and `--from-bg-run` alike) reads that
file on the execution host and appends one clause to its evidence: `GPU co-tenants on <box>
(<box>:<path>): hold <pid> opened <at>: <n> [pid <pid> <user> <command> (<probe>, <measure>); ...];
closed <at>: ...`, one clause per hold, or `no GPU co-tenant
record on <box>` when no hold recorded one, or `GPU co-tenant record unread: <box> did not answer`.
A `not-launched` conclusion reads nothing. A hold still live when the conclusion reads the record
shows `its close is not recorded`, and the conclusion is final and does not wait, so conclude a
measurement once no process of it remains, as every conclusion requires. So "who held a fleet token" (`execution list --active`,
by `request_id` and `box`) and "who was on the GPU" (this record, by `box` and `at`) line up in a
conclusion's own evidence. Nothing is stopped: the record is evidence, a probe that fails says so in
`probes`, and a record that cannot be written is a `WARNING` with the snapshot still said on
stderr, never a refused measurement. A hold nested in a hold of the same measurement records its
own pair too, and is recorded only while it lives within its enclosing command. A conclusion reads the record's
newest MiB, and says so when the record is longer. `FLEET_NVIDIA_SMI`, `FLEET_DRM_PROC` and `FLEET_IOREG` name the
sources; the suites point them at stubs.

**Batching measurements into windows.** When a measurement request arrives for a box where workers
hold standing reservations, gather every pending measurement request for that box first (the
requests already queued, and any a worker has said is about to follow) and run them back to back
in arrival order: open a window with the first, and when its result line comes in, conclude it and
open the next one's window in the same turn. The conclusion restores the standing reservations and
the next window suspends them again, two registry calls with no message to the workers, whose
batches and legs under `--wait-window` wait through both (without it, each is refused naming
whichever window is open). A request arriving while a window is open
joins the queue. The last conclusion leaves the standing reservations restored, and the workers'
batches are admitted again. In a regular wave a requester whose window will not open within the
hour is offered another box that runs the same backend, which only the worker can accept with a
request rebuilt for that box, or keeps its place in the queue (SKILL.md, *Wave mode*).

**The gap between windows, and a window's bound** (ludics-lite#667). Back to back is not gapless.
In wave-20261016-ocannl the windows on rog ran with no moment between them and starved the box's
correctness work: a worker's merge build (`pr-review.sh merge --wait` builds the merged head under
`execution slot --wait-window=1800`) was refused four times, 30 minutes each; three batches waited
an hour each and were refused; a window blocked its own worker's merge build until it was
concluded. A batch waiting out a window re-reads the registry every `FLEET_SLOT_WINDOW_POLL`
seconds (15), so a conclusion followed seconds later by the next window is a moment it never reads.
So:

- `execution window` leaves the gap itself. When a measurement on the box concluded less than
  `FLEET_WINDOW_GAP` seconds ago (60, read where the window is opened) and a batch is waiting for
  the box, it says so (`EXECUTION WINDOW <box>: measurement <id> concluded on <box> <n>s ago, and
  batches are waiting for <box> (<waiter ids>) ...; <m>s to go`, then
  `EXECUTION WINDOW <box>: waiting <m>s, then opening the window ...`), waits with no lock held,
  and opens the window. Every batch waiting out the last window, a merge build included, reads the
  box free in that gap and takes its slot; the next measurement starts once they end (its hold's
  drain waits for them, naming each), so the measurement pays for the gap, never the batches.
  `--no-gap`, right after `window`, opens at once whoever waits.
- Who counts as waiting (ludics-lite#719): a batch waiting out a measurement reads the registry
  with a heartbeat (`wait`, not `list`), which the anchor keeps for three of its polls (at least
  30 s) under `waiters/`, so the read that finds the box free stays counted while the batch takes
  its slot. That covers `execution slot --wait-window` on the box and `execution leg
  --wait-window` on its agent host, a coordinator's own batch included, standing record or not.
  The read that may find a window is itself the first heartbeat, and a batch releases its
  heartbeat once it holds its slot, is refused, or finds nothing to wait for (a leg that waited
  lets it expire, covering its setup before the slot on the box). With nobody waiting the window
  opens at once, so the gap is paid only when someone waits. A waiter file that does not parse
  counts as waiting on every box. The boundary: a batch queued for
  a free slot reads no registry and is not counted (a window's drain takes the slots as they
  free); a box whose fleet-worker predates #719 waits unseen, so refresh a box's checkout before
  a wave of windows on it. A leg's setup (the copy, the ssh, the fetch) comes before its slot, so
  it may meet the next window in the slot's own wait on the box.
- The handover stays two registry calls with no message to the workers, conclude and then
  `execution window`, the second taking up to the gap. A leg re-reading the registry every 5 s
  read the second window and never the gap (#666's fixture, which now opens its windows
  `--no-gap` to model exactly that); with the gap it reads the box free and goes for its slot.
- A window's bound is 30 minutes from open to conclusion: 1800 s is the shortest wait a batch gives
  a window (a merge build's without `--wait`; under `--wait` it waits for what is left of that
  ceiling, never less, ludics-lite#764), and a waiter's bound runs on across back-to-back windows,
  so the gap is where it gets out. Plan each window's measurement to fit (its runner under
  `--deadline`), and give a longer one a window of its own, opened with `--deadline`, which a
  brief's bare `--wait-window` waits to; one opened without waits only the hour. A measurement
  sequence that cannot fit (tuned before/after cells at about 10 min a cell ran 50+ min per window
  in wave-20261021) belongs in an off-hours window, not split across daytime ones. When a window
  passes the bound with no result line, look at its run: a live one runs on (concluding its window
  frees nothing while its hold holds the slots), a hung one is stopped and concluded `timeout`,
  and its request queues again behind a gap.

## The OS-level sleep guard

On native Linux the lab locks are advisory: they bind sessions that go through `wake-lab.sh`,
and nothing at the OS level stopped another session's `wake-lab.sh sleep`, or an idle suspend,
from taking a box out from under a running worker (under WSL the Windows-side holder did that).
So every run on a box carries a logind **block** inhibitor on `sleep:idle` for exactly as long
as it runs (ludics-lite#317): `execution slot` runs its command inside
`fleet-worker.sh execution hold [--why <text>] -- <command>`, and an exclusive measurement,
which takes no slot of its own, is invoked as `fleet-worker.sh execution hold --request
<request_id> -- <runner command>` (a slot its runner takes inside runs under that one guard:
[the measurement's own run](#exclusivity-and-the-run-time-slots)).
A bare `hold` takes no slot, registry read or lease. With `--request <id>` it reads the registry
only to refuse a correctness record, naming `execution slot`; an unreadable registry warns and
proceeds so an anchor outage does not refuse a measurement. The hold then drains the box's slots
as described in [the measurement's own run](#exclusivity-and-the-run-time-slots).
`hold --request <id> --worktree <dir> --rev <sha>` is an [`execution leg`](#a-leg-on-another-box)
on the box itself, the worktree made or moved to the commit (ludics-lite#816).
Where there is no `systemd-inhibit` it takes `caffeinate -i -s` instead (macOS, ludics#538: `wake-lab.sh sleep`
reads those assertions and refuses while one is held, and they keep a box that a network wake left
in DarkWake awake under the run), and with neither (a Linux host without systemd) it runs the
command bare and silently.
The inhibitor is held by a helper BESIDE the command, not by systemd-inhibit wrapped around it:
the command inherits the slot flock and the helper's lifetime pipe with its exit status
unchanged, and the inhibitor lives exactly as long as the flock does - until the last process
of the command's tree exits, however it ends.
`FLEET_SYSTEMD_INHIBIT` and `FLEET_CAFFEINATE` name the binaries; the suites point them at stubs.

**The command's process group, and `--deadline`** (ludics-lite#566). `hold` and `slot` run the
command as the leader of a process group (a session) of its own and stay its parent, so the
whole tree can be ended, not just its top: in the 2026-10-05 wave a hand-rolled `perl -e 'alarm
N; exec ...'` killed a driver script and left its benchmark child on the GPU for half an hour past
the window. `--deadline <seconds>` bounds the tree: when it passes, the group gets SIGTERM, then
SIGKILL once the leader and the rest are gone or the wrapper's grace has passed (THE GRACES,
`lib/ludics/fleetworker/graces.py`, ludics#827: `FLEET_RUNNER_GRACE`, the seconds the runner
itself needs to end on a TERM, default 10, plus 10 s, or plus 5 s for a slot nested in another
with `--deadline`; every layer outside it, up to `bg-run.sh stop`, waits longer than the one
inside it), and the wrapper exits **124**
with `EXECUTION HOLD|SLOT <box>: --deadline <n>s reached`; a command that ends first takes
anything it left running in its group with it. Without `--deadline` a command's leftovers run on,
holding the slot and the guard, as before. A SIGTERM, SIGINT, SIGHUP or SIGALRM to the wrapper
ends the group the same way and the wrapper then dies of that signal, so a harness's stop or a
Ctrl-C reaches the whole tree; a wrapper killed outright (`kill -9`) is answered by a guardian in a
session of its own, which kills the group at once. A nested `slot` (inside a held slot or a
measurement's own hold) takes no group of its own unless it has its own `--deadline`, so the
enclosing wrapper's group kill reaches everything it started. What leaves the group (a process
that calls `setsid` itself, a `bg-run.sh spawn` run) is not the wrapper's to end, and the command
has no controlling terminal, so a program that opens `/dev/tty` (a password prompt) finds none.

The mode is `block`, not `block-weak`: systemd 259's `systemctl --check-inhibitors=yes suspend`,
which is what `wake-lab.sh sleep` runs, refuses on any `block` inhibitor covering sleep, the
caller's own user included, while `block-weak` exempts the same user and so would not stop the
fleet's own `wake-lab.sh sleep` at all. logind itself also refuses a suspend request from anyone
without `suspend-ignore-inhibit` (auth_admin_keep on stock Ubuntu), which covers the GDM
greeter's power plugin on a box woken by WoL with nobody logged in.
`wake-lab.sh status` lists a native box's live sleep blocks (`sleep-blocks=<n>`, then one
`block:` line per holder), and a `sleep` refused by one names the holder and says `REFUSED`.

**Setup per native box.** An ssh session is a REMOTE subject to polkit, so
`org.freedesktop.login1.inhibit-block-sleep` falls under the action's `allow_any`, which stock
Ubuntu sets to `auth_admin_keep` (`allow_active` = yes covers only a local console session):
without a grant the request is denied ("Failed to inhibit: Access denied"), as it was on all
three boxes on 2026-09-23. The grant is `/etc/polkit-1/rules.d/50-fleet-inhibit.rules`, installed
by the Linux bootstrap, [`scripts/install-linux.md`](../../scripts/install-linux.md). Check it from an ssh session:
`pkcheck --action-id org.freedesktop.login1.inhibit-block-sleep --process $$; echo $?` prints 0.
On a box without it `hold` does not refuse the run - that would stop every batch there over a
setup step - but prints `EXECUTION HOLD <box>: WARNING: running WITHOUT a sleep inhibitor` with
the denial, and the run is unguarded.

Verified live on rog-nv-linux on 2026-09-23 (PR #323): with a `hold` running, `wake-lab.sh
status rog` showed `sleep-blocks=1` naming it, `wake-lab.sh sleep rog` printed `Operation
inhibited by "fleet-worker" ...` and `sleep REFUSED on rog by a block inhibitor` with exit 1,
the box stayed up, and `sleep-blocks` returned to 0 when the hold ended.

Idle suspend is off on the fleet's Ubuntu desktops without any site setting: Ubuntu's
`10_ubuntu-settings.gschema.override` sets `sleep-inactive-ac-timeout = 0` in a section with no
desktop qualifier, so it governs the GDM greeter as well as the logged-in session (upstream's
default is 900 seconds); `/etc/gdm3/greeter.dconf-defaults` leaves the power keys commented,
the greeter's dconf database carries none, and logind's `IdleAction` is `ignore`. Checked on
rog-nv-linux and minix-amd-linux on 2026-09-23 (both mini PCs without a battery; tuf, the one
laptop, adds battery and lid residue, in [linux-boxes.md](linux-boxes.md)). Recheck after a
release upgrade with `DCONF_PROFILE=/dev/null gsettings get
org.gnome.settings-daemon.plugins.power sleep-inactive-ac-timeout` (0 is never); the inhibitor
is the guard either way, since logind refuses the greeter's suspend while it is held.

Use one canonical box name from the site's roster consistently (for example `rog-nv-linux`, not
an alternating ssh alias and app host ID). New reservations and dispatch require exact
`FLEET_BOXES` entries; aliases and case variants are refused. Configure one canonical entry per
physical box: ownership is keyed by the entry, so two aliases of one box would let a measurement
on one sit beside a run on the other. Reserve, run and dispatch refuse such a roster, naming both
entries and the box they share (ludics-lite#395). Which aliases are one box comes from
`wake-lab.sh endpoint-map`, the lab's `ENDPOINT_MAP` read as data, plus entries differing only by
case; ssh config aliases outside that map are not discovered. A checkout with no `wake-lab.sh`
prints an `EXECUTION WARNING` and checks exact entries only; one whose map is inconsistent refuses.
Outstanding records outside a changed roster block dispatch until reconciled; reads and
evidence/conclusion remain available under either refusal. Choose
placement using required hardware, current load, outstanding reservations and available warm
checkouts. Record the checkout actually used; this does not introduce persistent verifier
worktrees, sync, scheduling or remote agent launch.

`load` observes activity; reservations provide cooperative ownership. They do not stop
unrelated users or applications. The one scheduled sweep that reads them is OCANNL's daily
`tools/sweep.sh`, which skips a unit whose box an outstanding `measurement` names (on any of the
box's endpoints in `wake-lab.sh endpoint-map`) and defers to nothing else; it holds no reservation
and takes no slot itself (ahrefs/ocannl#1097). The other direction is the registry's (#445): a
`measurement` reserve, run or dispatch refuses a lab box whose lane lock a sweep lane holds, naming
the holder (`ocannl sweep <stamp> ...`), and holds that lock shared while it writes, so a lane that
starts after it reads the new record before its first unit. The lock is read in the anchor's own
lock directory, which is the lab's only on the machine that runs `wake-lab.sh` and the sweep, so
before reading it the check verifies that the anchor is that machine (#454): `FLEET_LAB_HOST`
(default `mac-studio`) must name the anchor, and the anchor must hold a readable wake-lab site
file. Otherwise the measurement is refused, naming both machines or the missing file, since a
lane elsewhere could not be seen. Move the anchor and the sweep together, and declare the new
machine. The destroyers (`wake-lab.sh restart-wsl`,
`--restart-wsl`, `sleep`, `hibernate`, `down`) likewise refuse a box an outstanding `measurement`
names, unless `--as=<request_id>` names it as the caller's own; an unreadable registry refuses them,
and `--force` skips the check. Correctness reservations take part in neither. Before timing
experiments inspect external activity and wait when it compromises the measurement. Existing
project runners continue to own process locks, time limits, cancellation and logs. This interface
never starts or stops a process.

## Reserve, launch, observe, conclude

The coordinator performs mutations; workers request with issue/purpose, requested revision,
execution host and workload kind. Persist JSON payloads on the board as evidence. A reservation
must exist before launch. For example `reserve.json`:

```json
{
  "request_id": "wave-issue123-cuda-1",
  "wave": "wave-20260912",
  "worker": "/root/issue123",
  "transport": "subagent",
  "issue": "owner/repo#123",
  "purpose": "bounded CUDA correctness verification",
  "agent_host": "mac-studio",
  "execution_host": "rog-nv-linux",
  "repository": "owner/repo",
  "requested_revision": "<full 40-hex pushed SHA (git rev-parse), or a ref>",
  "kind": "correctness"
}
```

`issue` is optional: the one issue the work is for, spelled exactly `owner/repo#N`, or no field at
all for work without an issue of its own (a post-wave task, an integration run), whose label goes in
`purpose`. A new request whose `issue` names no issue (`owner/repo#post-1`, `<repo> integration`) is
refused, since `fleet-worker.sh prs --wave` reads the field as one; it finds a wave's PRs by the
issues its records name and by its workers' branches (a head branch that is the `worker` of a record
naming that `repository`, or ends in `/` and it).

`requested_revision` is free text: a pushed ref (`origin/main`), an exact SHA, or a SHA with a note
(`<sha> plus working diff`). Each whitespace-separated word of it made only of hex digits, seven or
more, is read as a commit and must be the full 40-hex SHA of a commit GitHub has in `repository`
(ludics-lite#561): an abbreviation is refused before GitHub is asked, and a SHA GitHub answers `No
commit found` for is refused naming it and the repository. A ref or prose is not read. Every commit
a payload names is checked this way, near side, before the anchor is asked, with this box's `gh`
(`gh api repos/<repository>/commits/<sha>`, bounded by `FLEET_GH_TIMEOUT`); a GitHub that does not
answer (network, 5xx, rate limit, credentials, a 404 that may be a private repository the token
cannot see) is `EXECUTION UNVERIFIED github.com: ...`, exit 4, and nothing is recorded. A retry
whose first call landed with its answer lost (a reservation under an existing request id, a
conclusion of a concluded record) is not checked again: the registry's own retry rule answers it.
The boundary is `lib/ludics/fleetworker/revision.py`'s header.

**A request that follows a branch** (ludics-lite#558). `"requested_revision": "head-of:<branch>"`
names no commit when the worker asks, so a request queued behind a halt or a busy box cannot go
stale (three SHA-keyed requests of the 2026-10-05 wave did, one twice, each re-pinned by hand). It
is resolved at ASSIGNMENT: `run`, `window` and `dispatch` ask GitHub for the branch's head in the
request's `repository` (`gh api repos/<repository>/git/ref/heads/<branch>`), hand the registry that
commit as `resolved_revision`, and print `EXECUTION RESOLVED <id>: head-of:<branch> is <sha> in
<repository>, read at assignment` on stderr. The record keeps `resolved_revision` beside the
request, which stays as it was asked, and in the dispatch's history entry, through to the
conclusion; a reconcile to `reserved` and a new dispatch resolve again, and a reconcile never makes
an undispatched head-of record `running` or `uncertain`. `reserve` records no commit.
The grammar is one branch name (`[A-Za-z0-9._/-]`, git's ref rules within that, and what `git
check-ref-format --branch` accepts on the reserving box), refused at reserve otherwise; a branch GitHub has no head for is refused (exit 1), a GitHub that does not answer is
`EXECUTION UNVERIFIED` (exit 4), and nothing is recorded either way. The assignment names the
resolved SHA, never the branch, and an [`execution leg`](#a-leg-on-another-box) of the request
refuses any other commit.

Run `fleet-worker.sh execution reserve <absolute-reserve.json>`, or - the usual shape -
`fleet-worker.sh execution run <absolute-reserve.json>`, which reserves and dispatches under one
lock and leaves the record `launching` (the payload may add `evidence` for the dispatch step).
`run` is not idempotent by design: a second `run` of a dispatched request is refused, because
the connection that dropped after the first may have started the runner; reconcile instead. A
conflicting request reports its current owner and changes nothing. Retrying identical request
identity and fields returns the existing reservation, including terminal state; a changed
request with that ID is refused. IDs that differ only by case collide and are refused,
including on case-sensitive hosts. Use a new ID for a genuinely new execution. `execution list`
prints all records, including history; it requires no coordinator identity. For routine
supervision use `execution list --active --compact`: `--active` excludes concluded records,
and `--compact` omits history and the lease token while retaining current ownership, request
and execution evidence fields. Both options are read-only and validate the entire ledger before
filtering; use the default full listing for history and reconciliation. The creating
coordinator and wave remain recorded after adoption. Transport is `subagent`, `app`, `cli` or
`coordinator`. Transport and `agent_host` are provenance; exclusivity depends on
`execution_host`, whether the agent is local or remote. Provider is not an ownership key. The
same issue may hold separate reservations on different boxes. Planned placement is a default
for iteration; agent capacity and issue dependency readiness remain coordinator decisions
outside this API.

For a reservation created with `reserve`, immediately before invoking the existing bounded
project runner use `execution dispatch` with
`{"request_id":"wave-issue123-cuda-1","evidence":"about to invoke project verifier"}`.
This rechecks the lease and halt under lock and changes `reserved` to `launching`. Nonzero means
no dispatch. This is a point-in-time gate, not atomic with the subsequent ssh or tool call.
Record the pending launch before making the call, and never repeat a launch because the
connection dropped. If adoption or halt occurs in that gap, reconciliation must account for the
possible execution.

`execution run` already performs dispatch; do not dispatch that reservation again. The assignment
must name its workload kind and command: **correctness** wraps the bounded project runner in
`execution slot`; an exclusively reserved **measurement** invokes the runner without that
wrapper (ludics-lite#309), under `fleet-worker.sh execution hold --request <request_id> --
<runner command>` alone, the OS-level sleep guard `slot` also runs inside (ludics-lite#317,
[below](#the-os-level-sleep-guard)). The slot refuses every batch beside an outstanding
measurement, which protects the measurement from concurrent correctness batches; the one it
admits is a batch inside that measurement's own `hold --request` (ludics-lite#480), so a runner
that takes the slot itself needs no opt-out there. The assignment names the request id in that
command. Direct invocation still uses the project's time limits, logs and
process ownership; it does not skip the reservation, dispatch or external-activity check.

**The execution host's skills checkout** (ludics-lite#362). Only `launch` and `preflight` ever
fast-forwarded a box's `~/ludics`, so a box the fleet only executes on kept a stale one:
tuf-amd-linux sat at `0f7de3d`, without `execution hold`, where a lane wrapped in it would have
exited 2. So every successful `run` or `dispatch` ends with `fleet-worker.sh refresh <execution
host>`, the preflight's own freshness check alone. Refresh prints a verdict on stderr:
`REFRESH OK <box> skills=<sha> (already current)` or `(fast-forwarded from <sha>)`,
`REFRESH FAILED` with the reason, or `REFRESH UNREACHABLE` for a box that did not answer
(wake it, then run `fleet-worker.sh refresh <box>`). The check prints
`REMOVED <path> (ignored bytecode cache)` for each ignored `__pycache__` it removes. Eligible
directories contain only regular `*.pyc` files and have no paths tracked in HEAD or the index.
Refresh reports divergence and never resets the checkout. The fetch and the wait for the
checkout's lock each use `FLEET_REFRESH_TIMEOUT` (30 s).

Refresh runs after the dispatch, outside the registry lock, so a hanging fetch holds no lock and
a refused reservation never touches a box that is measuring for someone else. The record on stdout
and the exit status are the dispatch's, whatever the refresh reports; read its line before sending
the assignment, since a FAILED or UNREACHABLE host runs whatever skill text it already has.

Use `execution record` with the request ID, `state` (`running` or `uncertain`), and nonempty
`evidence`. This requires a dispatched reservation (`launching`, `running` or `uncertain`); use
explicit reconciliation for recovered prelaunch observations. Add `observed_sha` (exact Git
SHA), `remote_checkout`, `handle`, and `log` as known. ssh failure means uncertain execution,
not a terminal failure. Elapsed time, a returned turn and a worker hand-back do not free a box.
Record the requested revision separately from the observed SHA; the project's verifier
determines whether the source/configuration is acceptable.

Once runner evidence establishes completion and no process remains, `execution conclude` accepts
the fields `request_id`, `evidence`, `verdict`, `log`, `observed_sha`, `remote_checkout` and `handle`.
For a known, unconcluded request it names all missing or empty required fields in one refusal.
The last three may be inherited from the record; `not-launched` does not require them (see below):

```json
{
  "request_id": "wave-issue123-cuda-1",
  "evidence": "runner terminal record retrieved; process stopped",
  "observed_sha": "0123456789012345678901234567890123456789",
  "remote_checkout": "/home/user/project-worktrees/verify",
  "handle": "project-runner-session-123",
  "log": "/home/user/logs/verify-123.log",
  "verdict": "pass"
}
```

An `observed_sha` in a `dispatch`, `record`, `reconcile` or `conclude` payload must be a commit GitHub has in
the request's `repository` (ludics-lite#561: two standing conclusions in one wave recorded the right
prefix with a wrong tail, and a concluded record is immutable). A SHA GitHub does not have, or a
SHA-256 ID (GitHub hosts no SHA-256 repository), is refused before the anchor is asked. Rather than copy a SHA by hand, `execution
conclude <payload.json> --observed-from <checkout>` reads `git rev-parse HEAD` of that absolute
checkout on the reservation's execution host and records it as `observed_sha` (and as
`remote_checkout` when the payload names none), appending where it was read to the evidence; a
payload `observed_sha` that is not that HEAD is refused naming both. The SHA it reads is checked on
GitHub like any other, since the checkout named may be another repository's. Use it only while the
checkout's HEAD is still the revision that ran. A conclusion that names no `observed_sha` inherits
the record's, which is checked too (a record written before this check may hold a mistyped one). A retry of a conclusion that landed
with its answer lost reuses the SHA the record holds rather than the checkout's HEAD now, so it is
still the registry's harmless identical retry after the worktree has moved on or gone.

A non-standing request whose `requested_revision` is exactly one commit is concluded only at that
commit (ludics-lite#634), as a non-standing `head-of:` request is at its `resolved_revision`: an `observed_sha`
naming another commit, in any `dispatch`, `record`, `reconcile` or `conclude` (named, read off
`--observed-from`, `--sha`, or inherited from the record), is refused naming the reserved one. A
revision with prose or a ref beside it (`<sha> plus working diff`) is free text and binds nothing,
and a standing record is exempt, its `resolved_revision` too (ludics#703): it is concluded at its
worker's final head. A deliberate re-pin is
a new request id; conclude the old one at its reserved commit (`cancelled`, evidence naming the new
id), or `not-launched` when nothing ran. The rule is `bound_commit` in
`lib/ludics/fleetworker/registry.py`.

A worker that rebased after its request was bound holds a head that binding refuses (wave-20261102:
reserved b36a8d66, run at fbfcc24f, and `conclude` refused either SHA). Before it runs there, the
coordinator confirms the new head and rebinds the record (ludics#829): `fleet-worker.sh execution
rebind <payload.json>`, payload `{"request_id": "<id>", "evidence": "<why: the worker's rebase onto
main>", "rebound_revision": "<full pushed SHA>"}`. The record keeps its state and dispatch; its
binding becomes that commit, so the leg runs `--rev <it>` and the conclusion names it (a `head-of:`
record's `resolved_revision` is rewritten, any other gets `rebound_revision`). The SHA is checked on
GitHub as every payload's is. Refused: a record that binds nothing (standing, free text, a `head-of:`
never dispatched), a concluded or suspended one, another coordinator's lease, and one already holding
an `observed_sha` at another commit (a run is recorded there: conclude it, and reserve the new head
under a new id). The same commit again writes nothing. Nothing checks that the new commit is the old
one rebased: the coordinator's confirmation is the check, so read the worker's branch head on GitHub
(`gh api repos/<repo>/commits/<branch> --jq .sha`), not a SHA copied from prose. A `head-of:` request
resolves at assignment, never at the leg's start: a binding resolved when the worker runs would bind
whatever it pushed last, which is a standing record's freedom, not a request's.

When the run went through OCANNL's `tools/test-run.sh` (or any runner leaving `exit`, `log`,
`wt` and `cmd` under a run directory), `fleet-worker.sh execution conclude --from-run <run-dir>
--request <id> --sha <sha> [--box <execution host>] [--evidence <text>]` composes that payload
itself: the verdict from `exit` (0 pass, 142 timeout, a signal code cancelled, anything else
fail), `log` and the checkout from the record, the handle `test-run:<run>`, and `--sha` as the
observed SHA, which the checkout must contain. A record from `test-run.sh` since
ocannl-staging#808 names its own source at launch, `head` and `dirty` (`git status --porcelain`,
empty when clean), both or neither: a `head` other than `--sha` is refused with both SHAs named,
and a nonempty `dirty` is refused with its path count, since a run over uncommitted edits is
evidence for no commit (conclude one deliberately with a JSON payload whose evidence says so).
A record with neither (an older run, or no checkout) concludes on `--sha` from the worker's
result line and says so in the evidence; one file without the other is malformed and refused.
A checkout whose head has moved on since is noted in the evidence. `--sha` is also checked on
GitHub in the request's repository, as every revision is (a box holds several repositories' runs,
and the checkout containing a SHA says nothing about which repository it is). It
refuses a record without a verdict and a run the checkout's own `tools/test-run.sh status` does
not call finished. The run directory is read on the reservation's execution host, resolved from
the registry when `--box` is omitted; the conclusion names the box it read, and the registry
refuses evidence read on any box but the reserved one.

When the run blocked under `bg-run.sh` instead (a `tools/machine-verify.sh` leg, a measurement
script: eleven hand-written conclusions in the 2026-09-25 wave, ludics-lite#405),
`fleet-worker.sh execution conclude --from-bg-run <run-dir> --request <id> --sha <sha> [--box
<box>] [--checkout <text>] [--evidence <text>]` composes the payload from the directory. Its `--sha`
must be a commit GitHub has in the request's repository; `--observed-from <checkout>` in its place
reads the checkout's HEAD on the execution host instead (and names that checkout unless `--checkout`
does). The
verdict comes from bg-run.sh's own `wait <dir> --within 0`, so the directory has one reader,
plus the runner's `exit:` sentinel when the log has one (a whole line `exit:
N` or `<name>: exit: N`, the last one winning; OCANNL's `test-run.sh` and `machine-verify.sh`
print one): the code is the sentinel when that is nonzero, else `rc`, so a pass needs both. Then
0 is pass, 124 or 142 timeout, a signal code (129, 130, 137, 143) cancelled, anything else fail.
An immediate slot refusal is the exception: rc 1 with the first log line beginning exactly
`EXECUTION SLOT REFUSED ` concludes `not-launched`, with that line in the evidence and no
observed revision. The reader does not scan past admission, progress or warning lines: a test
printing a refusal after slot admission still fails. Delayed refusals require a manual
`not-launched` conclusion; arbitrary unwrapped commands impersonating slot diagnostics are outside
this log protocol. `bg-run.sh wait` keeps its generic `rc=` line unchanged: it reports the wrapper's
status, which alone does not establish that a test ran.
`STOPPED` (a run `bg-run.sh stop` ended, no process of its tree left) is `cancelled`, the log's
sentinel unread (ludics-lite#638). `RUNNING`, `STARTING` and `DIED` are refused. A `DIED` task was killed before its
command returned, and bg-run.sh's header names a window in which the command can outlive it
unpublished, so check that no process of the run remains and conclude it by JSON (`cancelled`). The directory is read on `--box` alone when it is given.
Without it, it is looked for on the reservation's execution host and on the request's
`agent_host`, when that is another box of the roster (#1043): a leg run under `bg-run.sh spawn`,
which is every leg of a native worker, and a machine-verify trip started on the agent host leave
their directory on the agent host. Both boxes are read and the one holding the directory
concludes; a path on both is refused, as is one on neither, and a box that does not answer
concludes nothing (exit 4) even when the other holds the directory: give `--box` to read one box.
A leg that is its bg-run directory's own command writes its request id there, as `request`
(#1063), and the conclusion reads it: a match is said in the evidence, another request's id or a
malformed file is refused, and a path on both boxes of which exactly one is bound to `--request`
concludes from that one. A directory with no `request` file (every one made before #1063, and any
command that is no leg) reads as above. Because the box
read is legitimately not always the reserved one, this form carries no execution-host binding;
the conclusion's `log` and `handle` name the box read (`<box>:<path>`), and its evidence says
which box drove the run and, without `--box`, which boxes were looked on. bg-run keeps no
checkout: `--checkout` names one and replaces any the record carries; without it, one already on
the record is kept, and otherwise the field says it was not recorded.

A run that died before it fetched any source (a self-ssh refusal, a trip whose far side never
started) ran no revision. It is not a verdict about one, so there is no `fail` without
`observed_sha`: conclude it `not-launched` with evidence naming the failure and its log. To retry
under the same request instead, `reconcile` it to `reserved` (the evidence establishing that
nothing ran and nothing runs) and dispatch again.

The actual verdict must be `pass`, `fail`, `timeout` or `cancelled`. A timeout/cancellation needs
runner evidence that its processes stopped. Evidence and log are required in the conclusion, and
any verdict but `not-launched` also needs `observed_sha`, `remote_checkout` and `handle`, each
nonempty, from the record or the conclusion. A run with no runner record (a foreground ssh that
left only a log) still names a handle for what ran it, such as `ssh:<box>:<log>`: without one the
conclusion is refused (`handle must be a nonempty string`, wave-20261028's rog check). If reconciliation proves nothing launched, use
`not-launched` with evidence and a reconciliation log. Terminal records are immutable; an identical
conclusion retry is harmless. There is no expiry or automatic release. Never remove a checkout
while an outstanding record refers to it, or while a pending reservation could still be using it.

A coordinator's integration run (SKILL.md's integration loop) adds `"integration": true` to an
ordinary non-standing `correctness` request of transport `coordinator`; the registry refuses the
field on any other shape. Concluded `pass` or `fail` at an exact `observed_sha`, it is the verdict
`fleet-worker.sh gate` hands `pr-review.sh base` for a default-branch workflow that no longer runs
on push (ludics-lite#401), beside any that still do; a correctness run without the field is a
targeted batch and is never offered. Its `repository` is the one the PRs merge in, which the gate
must name as `--target-repo` to be handed it (SKILL.md's *Base gate*).

A loop run - the GPU integration loop's, or the cc loop's local run - is one call (ludics-lite#615):
`fleet-worker.sh execution tip-run <reserve.json> [--tip <branch>] [--base <branch>] --checkout <dir>
[--id-prefix <prefix>] [--runs <dir>] [--cpu] [--full-loop] [--reserved <id>] -- <command...>`.
Its request is the coordinator's non-standing `correctness` request whose `requested_revision` is
exactly one full SHA, or names none under `--tip`, which writes the branch's head on GitHub into
it; under `--id-prefix` it names no `request_id` either, and the run takes `<prefix>-<n>`, one past
the highest `<n>` the registry holds under the prefix (ludics-lite#714). A request whose `purpose`
begins `GPU integration loop, <backend>:` runs only a command pinning exactly that backend, by the
project's `.github/fleet-leg` at the commit (the leg's backend pin, below; ludics-lite#793): an
unpinned command, one pinning another backend, and a commit without the file are refused. Such a
run's record carries two marks (ludics#1158): `pinned_backend`, that the pin was checked, and
`full_loop`, `true` only under `--full-loop`, its caller's statement that the command is the loop's
full one (`wave loop` passes it for the loop's own command, never for `--rerun`'s narrowed one; the
flag on a purpose naming no backend is refused). `integration-records --pinned-backend` reads only
full-loop passes (and a pinned record from before the field, which was a full run), so a targeted
rerun never advances the backend's last green. A checkout whose filesystem has under
`FLEET_LEG_MIN_FREE_GIB` free is refused before the fetch, the checkout and the slot (the leg's
free-space floor, below; ludics#991), naming the box, the free space and the floor, and a read that
fails is a `TIP-RUN NOTE <box>:` on stderr and the run goes on. Without `--reserved` (a GPU loop's
run) it yields, reserving nothing, to anything outstanding on the box but standing reservations
(read again once its own is published) and to a live **pending window** on the box (read before
reserving, as for `--reserved` below; ludics#1356). With `--reserved <id>` (the cc loop's, ludics#1187) it is a
correctness batch like a worker's, in the slot its loop owns: `<id>` is the loop's standing slot
reservation on the box (`"slot_reservation": true` beside its `run` payload, one per box, which
`wave loop` takes for a loop whose entry says `reserve_slot`), and while it stands workers' batches
there take one slot fewer (3 of a four-slot box's 4) and the registry queues one fewer non-standing
assignment there, admitting the loop's own run past that count (its payload names the reservation,
`reserved_by`; a GPU loop's run counts and is counted as before). Such a run yields only to
measurement: a measurement outstanding on the box (an open window suspends the reservation), a
**pending window** there, and another loop run in its checkout or still starting; a worker's leg or
an assigned suite does not turn it away. A window a non-standing correctness record keeps from
opening is answered pending (`execution window` exit 3, `{"pending": ...}`) and leaves a mark on
the anchor for 1800 s, renewed by each retry (`--wait-pending` retries by itself, above) and
removed when the window opens; a loop run reads the marks before it reserves, so the window
opens at the first retry after the loop's current run, which is never stopped. Then it runs
`execution run`, starts nothing on a remote box whose skills checkout the refresh did not bring
current, checks the SHA out detached in the clean checkout on the box (fetching only when it lacks
it; before that it fetches the base, as the leg does below, into `origin/<branch>`: the branch
`--base` names, else `--tip`'s, else `origin/HEAD`'s, and a failed fetch refuses the run,
ludics#1067; both fetches are bounded by `FLEET_FETCH_TIMEOUT`, 300 s by default, read where the
verb runs as the leg reads it), and starts the command
there under `execution slot --bg <runs> --wait 0` (with `--reserved <id>`, which takes only the
reserved slot, the box's highest; default `<runs>`: `tip-runs` in the state
directory, `~/.local/state/issue-wave` on the box unless `ISSUE_WAVE_STATE` names another), so it
takes a GPU token, unless `--cpu`, only if one is free at once.
It prints `TIP-RUN STARTED <id> <box> <sha> <dir>` with the record moved to `running`, or `TIP-RUN
NOT STARTED <id>: <why>` (exit 1) with anything it reserved concluded `not-launched`; exit 4 is an
outcome to reconcile. `execution tip-run --wait <id> [--within <s>] [--tip <branch>]` concludes a started run: it
reads the box, directory and SHA off the record, waits there up to `--within` (480 s), and runs
`conclude --from-bg-run` with them, printing `TIP-RUN CONCLUDED <id> <verdict> <box> <sha> <dir>`,
or `TIP-RUN RUNNING ...` (exit 3, re-issue it); with `--tip` a conclusion adds `TIP-RUN TIP <branch>
<sha> moved|current`, whether the branch's head has moved past the run. The rules it enforces are
`lib/ludics/fleetworker/tiprun.py`'s header.

## A leg on another box

A correctness or measurement run on a box other than the worker's own was a script each worker
wrote again: refresh a worktree there at the exact commit, run the project's runner, maybe apply a
patch that must make it fail. `fleet-worker.sh execution leg` is that script, inside the
reservation (ludics-lite#558):

```
fleet-worker.sh execution leg --request <id> [--box <box>] --rev <sha|branch> \
  --checkout <checkout on the box> --worktree <worktree on the box> [--remote <name>] \
  [--base <branch>] [--control <patch>] [--file <local file>] [--reads-no-config] [--cpu|--gpu] [--wait <s>] \
  [--wait-window[=<s>]] [--deadline <s>] -- <runner command...>
```

- **The reservation.** `--request` must name a dispatched record (`launching`, `running` or
  `uncertain`; a standing one counts), read from the registry with no coordinator identity; its
  execution host is the box (`--box`, if given, must be it). A record that names a `checkout`
  refuses a `--worktree` that is not it before anything reaches the box (ludics-lite#749: a leg
  under a standing id must not move another worker's worktree), by the rule `conclude
  --observed-from` applies to a POSIX path: lexical, trailing `/` dropped (a trailing `\` is part of the name), no symlink resolved and no `~` expanded,
  so spell the worktree as the record does. So a leg's request names its far-side worktree as
  `checkout`, not the box's clone. A correctness record's runs go under
  `execution slot` on that box, with the slot flags given here; a measurement's under `execution
  hold --request <id>`, which takes `--deadline` alone. A non-standing record holding a `resolved_revision`
  (a [`head-of:` request](#reserve-launch-observe-conclude)), or a non-standing one whose
  `requested_revision` is exactly one commit, refuses any `--rev` that comes to
  another commit, and the registry refuses any `observed_sha` but that commit for it; after a
  rebase, the coordinator's [`execution rebind`](#reserve-launch-observe-conclude) moves that
  commit to the new head first (ludics#829). A standing
  record a [measurement window](#exclusivity-and-the-run-time-slots) has `suspended` is refused at
  once naming the window, unless the leg has `--wait-window[=<s>]` (ludics-lite#666): then it waits
  on the caller's box, in the slot's own wait (`EXECUTION LEG <box>: measurement window <id> holds
  <box> ...`), until nothing is measuring on the record's box, for at most that bound, and is
  refused past it as the slot is (`EXECUTION LEG REFUSED <box>: measurement <id> still holds <box>
  after <n>s (--wait-window); nothing ran`). The slot on the box then takes the leg's
  `--wait-window` as any batch's, so a window opened in between is waited for there: two waits,
  each under the bound.
- **The runner request form.** Give `runner` (an argv array or one line of shell words), `clone`
  (the box's Git checkout) and `checkout` (the far-side worktree) with a full pushed SHA or
  `head-of:<branch>`. Assignment puts the optional `leg_options` array before the leg's `--` and
  defaults to `--wait-window` for correctness. The array takes `--remote <name>`, `--base <branch>`,
  `--control <patch>`, `--file <local file>`, `--deadline <positive seconds>` and
  `--reads-no-config`. Correctness also takes `--cpu` or `--gpu`, `--wait <seconds>` and
  `--wait-window[=<seconds>]`. Give each option and its value as separate entries, except for the
  optional `=seconds` on `--wait-window`. Assignment reserves the literal words `--cpu`, `--gpu`
  and `--reads-no-config` for `leg_options`. A runner that owns one of these words uses a full
  `command`, with its argument after the leg's `--`. A runner's own `--file` stays in `runner`.
- **The configuration.** The slot or hold on the box runs under the caller's fleet configuration,
  not the box's `~/.config/fleet/env.sh`: its roster, anchor and anchor state, lab host, slot and
  token specs and skills checkout travel with it (ludics-lite#632; `execution tip-run` does the
  same). The box keeps its own name and slot locks. A `fleet-worker.sh` anywhere under it that
  resolves another registry (an anchor or anchor state re-set in between) refuses to run. A
  hand-written `ssh <box> ... fleet-worker.sh execution slot` gets none of this: use the leg.
- **The worktree.** `--checkout` is the project's checkout on the box and `--worktree` a linked
  worktree of it (paths absolute, or a quoted `~/`, expanded on the box; the caller's shell
  expands an unquoted one to the caller's home): made with `git worktree add --detach` when the path does
  not exist, checked out `--detach` at the commit when it does, and refused when it is another
  repository's, the main checkout itself, or dirty, which a leg never overwrites; and refused when
  it is not clean once at the commit, submodules included (a submodule is never updated). A full SHA the
  checkout has is used as it is; a branch is fetched from `--remote` (`origin`) as
  `refs/heads/<branch>`, never a tag of that name, into a private
  ref of the checkout and resolved there, never through `FETCH_HEAD`, which a linked worktree
  cannot see (the trap ahrefs/ocannl#1153 hit) and which two legs in one checkout would overwrite.
  `EXECUTION LEG <box>: created|refreshed <worktree> at <sha> ...; observed_sha=<sha>` on stderr is
  the worktree's `git rev-parse HEAD` before the runner starts. Before the worktree moves, the leg
  fetches the base into its remote-tracking ref of the checkout, which the worktree shares
  (ludics#1042: a reused checkout's stale `origin/master` made a project's `affected` count 65 changed
  paths where the diff had 4): the branch `--base <branch>` names, or the one the checkout's
  `<remote>/HEAD` names. `EXECUTION LEG <box>: base <remote>/<branch> at <sha> (<how>), fetched from
  <remote> before the run; was <old>` says which. A base fetch that fails or times out refuses the
  leg, nothing run; a checkout with no `<remote>/HEAD` and no `--base` is a `WARNING: no base
  fetched`, and the leg runs. It writes that one remote-tracking ref, never a checkout, reset or
  branch of the checkout, so a served clone stays on its branch; which ref a project's reach diffs
  against is the project's (`leg.py`, THE BASE). After the run the leg warns when the
  runner moved HEAD, and when it left changed or untracked paths (`WARNING: <worktree> has N
  uncommitted path(s) after the run`, ludics-lite#749), which the next leg there refuses: clean
  them, and ask whether the runner wrote what it should only have read (an auto-promoted golden). The fetch is bounded by
  `FLEET_FETCH_TIMEOUT` (300 s). One leg at a time holds a worktree, from its status check through
  the control's revert: a second leg there is refused, not queued, since a worktree moved under a
  running leg would make it test another commit than the one it reports. A worktree the leg
  creates has none of the checkout's ignored setup (a virtualenv, a build directory, a local
  config), so its command reaches the box's shared copy as the project's notes say, never a path
  inside the checkout (OCANNL: `python3 benchmarks/<driver>.py`, not `benchmarks/.venv/bin/python`;
  ludics-lite#794).
- **The runner.** The command after `--` runs in the worktree with its words passed through
  untouched, stdin closed, each run a nested `execution slot --deadline` (the leg's, or a day, per run: the enclosing
  slot or hold takes none), so
  whatever it leaves running in the background is ended with it rather than overlapping the next
  run ([the command's process group](#the-os-level-sleep-guard)). Its status is the leg's, unchanged (a 125, a 128 or more included), and
  the last line on stdout is `execution-leg: exit: <status>`, the sentinel `conclude --from-bg-run`
  reads. Without that line nothing ran to an end: `EXECUTION LEG REFUSED ...` says why (exit 1, 2
  for usage, or the slot's own refusal status when it never started the runner), and `EXECUTION
  LEG UNREACHABLE <box>` (4) is a box that never answered or a connection that dropped, the runner
  perhaps started: look on the box before running it again.
- **The backend pin.** A repository whose runner selects a GPU backend states how a command pins
  one, in `.github/fleet-leg` (ludics-lite#766: four CUDA and HIP legs ran on the CPU backend, which
  nothing selected, and reported green). The leg reads that file on the box at the commit under
  test, before the worktree moves. Its lines are `# comments`, blanks, `pin-flag <option>` (the
  runner's words hold `<option> <backend>` or `<option>=<backend>` before any `--` of its own) and
  `pin-env <NAME>` (the runner is `env NAME=<backend> ... <command>`, a command after the assignments), and at most
  one each of `slot-plan <path>` (*The slot plan* below), `run-report <path>` (*The run report*),
  `owed-record <path>` (*The owed record*), `fail-lines <shell command>` (*The failing lines*) and
  `min-free-gib <GiB>` (*The free-space floor*); any other line refuses the leg. A leg that may hold
  the GPU -- one that does not declare `--cpu`, a measurement's included --
  whose command satisfies none of the pins is refused before anything runs, saying which it asks
  for. OCANNL's are `pin-flag --expect-backend` and `pin-env OCANNL_BACKEND`, so `-- env
  OCANNL_BACKEND=cuda tools/test-run.sh run --expect-backend cuda <alias>` runs. Only argv words
  count: a pin inside a `sh -c` string does not, nor does the caller's environment, which does not
  travel. **The accepted runner forms** (ludics#864), every other one refused naming them:
  - the runner itself, its pin flag among its own words: `-- <runner> ... --expect-backend cuda`;
  - a leading `env` pin before any command, a shell composite included: `-- env
    OCANNL_BACKEND=cuda bash -c '...'` passes, where `-- bash -c 'OCANNL_BACKEND=cuda ...'` is
    refused;
  - a long alias list as a file the runner reads, never a `$(cat ...)` inside `sh -c`: `--file
    <local file>` and the runner word `{file}` (*The file* below);
  - a runner that reads none of the project's configuration (a standalone driver probe):
    `--reads-no-config`, which skips the pin (below). In a runner request give
    `"leg_options":["--reads-no-config"]`;
  - a leg that holds no GPU: `--cpu`, which skips it too.

  The backend-pin refusal occurs after dispatch, before the runner starts. Send the refusal log
  to the coordinator before resubmitting an assignment. To reuse the same correctness request
  ID, the coordinator verifies that nothing ran and no process remains, then reconciles the
  request to `reserved` before assigning again.

  The pin shows that a backend was named, never that the run held it: that evidence is the
  runner's own check (`--expect-backend`), and a leg the pin admitted is no GPU evidence. A `--cpu`
  or `--reads-no-config` leg, and a repository without the file, are not checked (the file is still parsed,
  so a line this version cannot read refuses them too), but a brief pins the backend on every
  leg, a CPU one included: a project default that names the CPU backend hides the missing pin on a
  CPU leg and silently takes over a GPU one, and a measurement, which cannot declare `--cpu`, is
  refused unpinned (OCANNL's test config pins cc, so a cc measurement on rog runs `env
  OCANNL_BACKEND=cc ...`; ludics-lite#794).
- **A runner that reads no project configuration.** `--reads-no-config` declares that the runner
  reads none of the project's configuration, so no backend can be selected for it and none is
  asked (ludics#864: a standalone C transfer probe's measurements were refused, then re-run under
  a meaningless `env OCANNL_BACKEND=hip`). It is the caller's declaration, as `--cpu` is, which the
  leg cannot check, and it says so on its output (`EXECUTION LEG <box>: --reads-no-config: ... no
  backend pin was asked of it ...; its result is no backend's evidence`). A runner that reads the
  project's configuration (OCANNL's `tools/test-run.sh`, a benchmark driver over the library)
  never declares it. On the worker's own box, `execution hold --request <id> --worktree <dir>
  --rev <sha> --reads-no-config -- <command>` is the same. (Not `--probe`: `execution slot
  --probe` asks whether a slot is free.)
- **The file.** `--file <local file>` copies a file of the caller's box to the box's state
  directory, beside a control patch, and each runner word that is exactly `{file}` becomes the
  copy's absolute path there (`EXECUTION LEG <box>: --file shipped as <path>, the runner's
  {file}`); it is removed when the leg ends, and never lands in the worktree, which stays clean. It
  is how a pre-push alias list reaches a GPU box without a `sh -c` hiding the pin (OCANNL: `--file
  <list> -- env OCANNL_BACKEND=cuda tools/test-run.sh run --expect-backend cuda --targets-file
  '{file}' build`; a list made by `tools/test-run.sh affected ... > <list>` on the caller's box). A
  `--file` with no `{file}` word, and a `{file}` word with no `--file`, are usage errors; a word
  that only contains `{file}` (`--targets-file={file}`) is passed as given, so spell the value as
  its own word. A diagnostic script shipped this way uses the box's standard tools (`grep`, not
  `rg`), or checks first that each tool it calls is there: a Metal leg lost its diagnostic output
  at an `rg` call after its test had completed.
- **The slot plan.** A correctness leg that declares neither `--cpu` nor `--gpu` takes a slot that
  may hold the GPU, though its runs may hold none. A project that can tell names `slot-plan <path>`
  (relative, in the worktree) in its `.github/fleet-leg`: once the worktree is clean at the commit,
  the leg runs `<path> <the runner's argv...>` there under an `execution slot --cpu` of its own
  (the leg's slot flags, each run's bound), and an exit 0 whose last nonblank stdout line is `cpu`
  makes both runs `--cpu` (`EXECUTION LEG <box>: slot plan <path> (...): cpu, so the runs take
  their slot --cpu`). `gpu`, any other line, a nonzero exit or no executable plan leaves the slot as
  given (a `WARNING` for all but `gpu`), and a plan that moves HEAD or leaves the worktree not clean
  refuses the leg. The pin is judged before the plan, on the leg's own flags. A wrong `cpu` cannot
  put a GPU batch past the tokens where the runner takes its own slot (the [nested
  slot](#exclusivity-and-the-run-time-slots) refuses a GPU batch in a `--cpu` slot that is no GPU
  token). An explicit `--cpu` or `--gpu`, and a measurement, run no plan. What the plan reads is
  the project's (OCANNL's runner names the slot its `run` would take with `plan`).
- **The run report.** The runner's own stderr comes back as it is written, but a runner that keeps
  its detail in a log on the box (OCANNL's `tools/test-run.sh` prints a digest, and a test's
  "(not part of the golden)" tables stay in the run's log there) left workers reading that log over
  ssh (ludics#829). A project names `run-report <path>` (relative, in the worktree) in its
  `.github/fleet-leg`: after each run that started, the main run and the control (before its
  revert), the leg runs `<path> <the runner's argv...>` in the worktree under a nested `execution
  slot --deadline 300` with the run's `--cpu`/`--gpu`, and prints its stdout and stderr, the last
  200 lines, on stderr between `EXECUTION LEG <box>: run report <path> after the <main|control> run
  (exit <n>), report exit <m>, <count>:` and `EXECUTION LEG <box>: end of the run report (<run>
  run)`, before the status line. What it prints is the project's; its status never changes the
  leg's. What it leaves in the worktree counts as the run's (the main run's `NO CONTROL`, the
  after-run warning). A leg run by a checkout from before this reads a `run-report` line as one it
  cannot read and refuses, so a project adds it once its callers' skills checkout has it.
- **The owed record** (ludics#1219). A project names `owed-record <path>` using the run report's
  path grammar. Before the run report or control patch, the leg runs
  `<path> <leg run record> <request ID> <observed SHA>` in the execution box's worktree. It
  does so once if the main runner started, its nested slot exited 0, HEAD still matches the
  observed commit, and Git reports a clean worktree including submodules. The file is the
  leg's temporary record on that box, separate from the verdict markers, with internal contents.
  The leg clears any inherited `FLEET_LEG_RUN_RECORD` and sets it to the record's path for its
  main runner when the hook is configured, so the runner can tie its receipt to that invocation.
  The hook runs under a nested `execution slot --deadline 300` with the run's CPU/GPU flags and
  closed stdin. Its output goes to stderr and any failure is warned about with its exit status.
  The main and control verdicts retain their usual rules. The hook decides which runs to publish
  and is responsible for leaving the worktree unchanged.
  Add the `owed-record` directive once the caller's skills checkout supports it. An older
  caller refuses the directive before running the leg, just as it does for `run-report`.

  To hand the hook an exact receipt directory (ludics#1313), the main runner can create
  `ln -s "$absolute_run_dir" "$FLEET_LEG_RECEIPT_LINK"` when the leg supplies that vacant path.
  The hook then gets the symlink's target as `FLEET_LEG_RECEIPT_DIR`, including for receipts
  outside the default state directory. A missing link leaves the variable unset. When
  nesting a leg from a caller that predates receipt pointers, unset both receipt variables
  before invoking it so it cannot inherit the outer leg's pointer or receipt directory.
  A pointer other than a symlink to an existing absolute directory — or any lookup failure such as
  a missing or unsearchable pointer directory or an `lstat` I/O error — skips publication with a
  distinct warning instead of calling the hook with `FLEET_LEG_RECEIPT_DIR` unset, naming whether
  the pointer directory is missing/unsearchable, lookup failed, the pointer is not a symlink,
  unreadable (`readlink` failed), has a malformed non-absolute target, points to a missing or
  inaccessible target (dangling symlink), or points to a non-directory target (including `ENOTDIR`
  through symlinks) (ludics#1411). The hook still verifies that the receipt belongs to this leg's
  run record and observed
  SHA and meets the project's publication rules. The leg reads only the pointer. Its cleanup takes
  the record and pointer away even after failure or a handled stop. Unexpected contents that
  prevent removal of the temporary directory are left in place with a warning. The runner keeps
  its receipt directory.
- **The failing lines.** A failed leg's log said the verdict and the goldens that differ, not the
  claims that failed, so each failed leg cost an ssh session to the far side (ludics#1040). Which
  lines count as failing, and where the runner keeps them, are the project's: it names
  `fail-lines <shell command>` (the rest of the line) in its `.github/fleet-leg`. After each run that
  started and exited nonzero (the main run, or the control before its revert), and after its run
  report, the leg runs that command with `bash -c` in the worktree, the runner's argv as `$1...`,
  under a nested `execution slot --deadline 300`, and copies its stdout and stderr onto the leg's
  stderr, bounded to the first 16384 bytes and of those the first 100 lines, between `EXECUTION LEG
  <box>: failing lines (fail-lines in .github/fleet-leg) after the <main|control> run (exit <n>),
  their command exit <m>, <count>:` and `EXECUTION LEG <box>: end of the failing lines (<run>
  run)`. A cut copy says so in both lines (`TRUNCATED to the first <k> of its <N> line(s), <s> of
  its <B> bytes`; `TRUNCATED: <n> byte(s) not copied`). Its status never changes the leg's. A
  project that declares none, a passing run and a run that never started copy nothing. A
  leg run by a checkout from before this refuses a `fail-lines` line, as it does a `run-report` one.
- **The free-space floor.** A leg is refused before checkout and slot writes when the filesystem
  of `--checkout` or `--worktree` has under the selected floor free. A nonempty site knob
  `FLEET_LEG_MIN_FREE_GIB` overrides `min-free-gib <GiB>` in `.github/fleet-leg` at the tested commit,
  which overrides the default 20 GiB; 0 disables the check. Values are decimal whole numbers; a
  malformed or duplicate project directive refuses even with a site override. The knob is read
  where the verb runs. An explicit site floor is checked before the worktree lock and fetch;
  without it the project/default check follows revision resolution and config parsing, since the
  tested commit may need fetching first. The refusal is `EXECUTION LEG REFUSED <box>: only <n> GiB
  free on the filesystem of <path>, under the floor of <m> GiB`, status 1. Free the box's space
  ([`farside-close`](#the-gpu-home-box)), or lower the knob for a run that fits. A read that fails is
  a `NOTE`, and the leg runs. The same precedence and checks cover `execution tip-run`, on its
  `--checkout` filesystem. Projects should state their cold-tree requirement in their own file;
  the default is no guarantee that an arbitrary project's build fits.
- **Stopping a leg.** A leg's far side runs in an ssh session of its own, which nothing on the
  caller's box reaches, so a SIGTERM, SIGINT or SIGHUP the leg gets while it runs (`bg-run.sh stop`
  on its run, a Ctrl-C) ends the far side as well (ludics-lite#767): `EXECUTION LEG STOPPING <box>:
  SIGTERM; ending the far side (pid <n>)`, then the box's own `EXECUTION LEG STOP <box>: ...` lines,
  `the leg (pid <n>) has ended` last. The far stop ends the leg's wrapper there, which ends the
  runner's process group; the far shell then reverts a control patch and removes its files, so the
  worktree and its lock are free. The leg waits up to `FLEET_RUNNER_GRACE` plus 20 s (30 s by
  default; the far stop's own bound on the far shell is 5 s less, the far wrappers' less again,
  and the leg's own value is forwarded to them: THE GRACES) for that report and then dies of the
  signal; the stop goes on, and its last line follows in the same log. What it does not reach: a
  leg killed with SIGKILL, a dropped connection (both leave the runner running: look on the box), a
  box ssh cannot reach at stop time (`EXECUTION LEG STOP UNREACHABLE <box>`, which prints the
  command that ends it there), and a process the runner moved out of its group.
- **What a leg that never started leaves.** A control patch or `--file` copied to the box before
  its ssh or bash could start, or a far side stopped in its setup, stays in the box's state
  directory (and the setup's `refs/fleet-leg/<pid>` in the checkout). The next leg on that box
  sweeps them (ludics#715, `swept what earlier legs left`): a staged file over an hour old that no
  running leg holds, and a ref of that checkout whose far shell is gone. Nothing needs cleaning by
  hand; a running leg's files are never swept, however long it runs.
- **The control.** `--control <patch>` (a file on the caller's box) must apply before anything runs.
  After a main run that passed it is applied, the runner runs again in the same slot and must fail,
  and the patch is reverted: the leg exits 0 when the control failed (1-127, but 124), 1 with
  `CONTROL PASSED` when it did not, and the control's own status when it was cut (124, 128+),
  the patch reverted either way; a patch that cannot be reverted is `CONTROL NOT REVERTED`, exit 1,
  whatever the control did. A control that was not exercised is `NO CONTROL`, exit 1, never a
  pass: the runner never started, was no executable command with the patch applied, or the
  main run left the worktree at another commit than the one the leg reports, or not clean, or the
  control left it not clean after the revert. A runner
  that is no executable command in the worktree is refused before it runs. A failed main run is the leg's status, and the control does not
  run.

The verb names no project's runner or layout. OCANNL's is `tools/test-run.sh`, which builds as it
runs and takes the slot itself inside the leg's (the [nested slot](#exclusivity-and-the-run-time-slots)):
`-- tools/test-run.sh run <alias>`, or `-- tools/test-run.sh bisect <good> <bad> <targets...>`
(ahrefs/ocannl#1225), which bisects where it is invoked, so the leg is how it reaches a GPU box,
and its 125 and its abort statuses come back as they left. Any other repository passes its own
command, building first if its runner does not (`-- sh -c 'make && make check'`, `--
scripts/test.sh unit`), with `--checkout` its clone on the box. A leg longer than a tool call, which
for a native Claude worker is every leg ([which form](#exclusivity-and-the-run-time-slots)), runs
under `bg-run.sh spawn` on the caller's box and concludes with `conclude --from-bg-run <dir> --sha
<the observed_sha the leg printed>` (the caller's box is the request's agent host, where the
directory is looked for without `--box`; name `--box <that box>` when it is not): not `--observed-from <worktree>`, whose HEAD a
runner may have moved (a bisect) or a later leg may since have. Do not wrap the leg itself in an `execution slot` on the
caller's box: the slot it needs is the execution host's, which it takes there.

## Standing iteration reservation

A worker's own targeted correctness batches on its agent host, and on its GPU home box
([below](#the-gpu-home-box)), do not each need a request. The
coordinator takes one `kind: correctness` reservation per worker at launch (`execution run`,
request id `<wave>-<issue>-<host>-iterate`, `"standing": true`, purpose naming the bounded
aliases and `-j` width, and beside the request the payload's `"checkout"`: the worker's worktree,
absolute on the execution host) and names it in the brief; the worker then runs those batches through
the project runner without asking, blocks on each inside its turn, and reports every run
directory. Measurement, one-off cross-box legs and full suites still go through a request.

The reservation is concluded once, at hand-back: for a task whose PR merged, by `fleet-worker.sh board
close` ([native-workers.md](native-workers.md#close-out-and-bounded-smoke)), and otherwise in the
standing form:

```
fleet-worker.sh execution conclude --standing-handback --request <id> --observed-from <the worker's worktree> \
  --evidence <the hand-back's words> [--from-run <the last batch's run dir>] [--verdict pass|fail|timeout|cancelled]
```

`--observed-from` must be the checkout the reservation names (#731: on 2026-10-18 a standing
record was concluded off another worker's worktree). A new standing reservation without a
`checkout` is refused; any other request may name one too, and every `--observed-from` form (plain
`conclude`, `--from-bg-run`, `--standing-handback`) refuses a path that is not it, lexically, before
reading anything, naming the recorded one. A record that names none (reserved before #731) is
concluded with `--observed-from unchecked` in its evidence. The mechanism and its boundary are
`lib/ludics/fleetworker/registry.py`'s and `execution.py`'s THE CHECKOUT.
`observed_sha` is that checkout's HEAD, read on the execution host and checked on GitHub like any
conclusion's (so conclude after the push), never a SHA copied from the report, and it is not bound
to `requested_revision` (standing records are exempt, #634), nor to the `resolved_revision` of a
standing `head-of:` request, which records only the base its launch resolved (#703). With `--from-run` the verdict is the
record's exit, and what plain `conclude --from-run` refuses the record for goes into the evidence
instead: a nonempty `dirty`, a launch `head` that is not `observed_sha` (an ancestor of it, or
outside its history: rewritten or never pushed), a recorded worktree that is gone. An unfinished
run or a malformed record is still refused. Without a run the verdict is `--verdict`, the
hand-back's own, with no default; beside `--from-run` it must agree. A standing record is the
worker's ownership record, not a verdict source, so only a `"standing": true` request takes this
form, and any other is refused, naming the plain ones (#605).

`"standing": true` is what exempts the record from the box's slot count, and it is explicit
rather than read off the `-iterate` id convention: a mistyped id must not silently escape the
cap, and `execution list` shows the exemption as a field. Only a correctness reservation may
carry it, and only as `true`. In exchange the worker wraps each batch in the run-time lock, in
its transport's [form](#exclusivity-and-the-run-time-slots); the foreground one, which a native
Claude worker takes with `--bg <parent>`:

```
fleet-worker.sh execution slot --wait-window -- tools/test-run.sh run <alias> -j 4
```

which waits out a measurement window on the box (`--wait-window`, below), blocks until one of
the box's slots is free (`--wait`, default 600 seconds, then a refusal), runs the batch under it, and returns the batch's own status. The `-j 4` is mac-studio's
width. On a native GPU box, omit it for a GPU batch: an explicit `-j` wins over the per-slot
width `tools/test-run.sh` injects there (ahrefs/ocannl#1033), so `-j 4` would halve rog's `-j 8`.
A batch that holds no GPU adds `--cpu` before the `--`, which on rog-nv-linux lets it run beside
the two GPU batches instead of waiting for their tokens. The bare suites of a
repository whose runner is a plain script go through it the same way, one batch per call
(2026-09-15: the coordinator ended up granting this by message after sixteen
request/assign/report round-trips parked three workers idle between review rounds).

A measurement on a box where the worker holds one suspends that reservation for as long as it runs: the
coordinator opens it as a [measurement window](#exclusivity-and-the-run-time-slots), the record's
state is `suspended` meanwhile, and a batch on the box waits for the window under the brief's
`execution slot --wait-window`, a [leg](#a-leg-on-another-box) under its own `--wait-window` (or
either is refused naming it without that flag). A standing
reservation taken while a window is open is admitted suspended, and restored with the others.

### The GPU home box

By default the coordinator takes a second standing reservation at launch, beside the agent-host
one, its `checkout` the far-side worktree, on the task's GPU box whenever the plan homes the task there or names a GPU iteration leg
for it: one per such box, request id `<wave>-<issue>-<box>-iterate`, the agent host still the
worker's (ludics-lite#621). A change to code that every GPU backend emits or runs (codegen, which
reaches every staged or hand-built kernel, not only the tests that pin emitted text:
lukstafi/ocannl-staging#1491 ran only the text pins and a staged kernel failed on CUDA, #1497; OCANNL's
`.github/wave-brief.md` and its *Codegen text inventory* notes name those tests) takes one on every GPU box the
roster has up, whatever the plan's legs say, so the coordinator reads the issue for that as well
as the plan: ahrefs/ocannl#1661, a rog-homed CLI worker with no standing record on a HIP box, spent
five request round trips on HIP legs (wave-20261102). A GPU box that IS the agent host (a CLI worker resident there) takes
no second one: its agent-host reservation already has that id and covers the batches, run
locally. A request per GPU run cost ahrefs/ocannl#1240 three HIP round trips in wave-20261014
before the coordinator granted a standing one mid-task, while #1313 on tuf-amd-linux, holding one
from launch, iterated without the coordinator and still yielded to measurement windows. Read the
`REFRESH` line its `execution run` prints before the brief goes out, as for any assignment.

The brief names the reservation id, the box's clone, a far-side worktree that is the worker's
(a linked worktree of that clone, with the worker its one writer), and the batch's form, an
[`execution leg`](#a-leg-on-another-box) run from the agent host, which makes or moves that
worktree to the pushed SHA under test and takes the slot on that box, not the agent's:

```
fleet-worker.sh execution leg --request <wave>-<issue>-<box>-iterate --rev <sha> \
  --checkout <the box's clone> --worktree <far-side worktree> --wait-window -- <runner>
```

A standing record carries no per-batch revision, so the `<sha>` in the command is what binds a
batch to the code it judged; the leg prints it as `observed_sha`, and the worker reports it with
the run. A GPU batch passes no `-j` (above), so the box's GPU tokens (rog-nv-linux: 2) still
bound it however many standing records the box holds. A native Claude worker runs every leg
under `bg-run.sh spawn` on the agent host and blocks there with `bg-run.sh wait <dir>`; another
caller does so for a leg that can outlast the tool's 600 s
([which form](#exclusivity-and-the-run-time-slots)).

Each standing reservation is concluded at hand-back from its own box's last batch, with
`--observed-from <the far-side checkout>`: its runner record in the [standing
form](#standing-iteration-reservation) (`--from-run`, read on the reservation's execution host, or
no run and the hand-back's `--verdict`), or the leg's `bg-run.sh` directory with `--from-bg-run`
(looked for on the agent host too; `--box <box>` when that or the execution host does not answer).
A leg no batch ran under has no far-side worktree to read, and its hand-back concludes it
`not-launched` by itself (`execution.py`'s THE UNUSED LEG). `wave launch` records the CLI worker's
own checkout and reserved legs on the board. `execution assign` adds each requested explicit
checkout as a `farside` word and its box to `exec_hosts`, including an ALREADY retry after dispatch;
it preserves earlier words. These writes serve the coordinator: once the conclusions have landed,
`farside-close` is the one removal call for those checkouts. For work launched outside these verbs,
the coordinator still records its checkouts on the row before close-out. A conclusion that
reads a checkout which is not clean (a golden promoted there on hardware) says so in an
`OBSERVED-FROM WARNING` line and still concludes: resume the worker to commit or revert it before
the removal discards it. A measurement
there, and a one-off leg on a box the plan names no iteration for, still go through a request.

The removal is `fleet-worker.sh farside-close <wave> [--task <task>]... [--regenerable <dir>]...
[--remote <name>] [--dry-run]`, with the lease (a dry run needs none). For a task whose PR `board
close` verifies merged, `board close` runs `farside-close <wave> --task <task>` right after closing
the row (any refusal becomes a `NOTE`, never failing the close); close-out's `farside-close <wave>`
sweeps whatever stayed. It reads the board's `farside`
words and nothing else, and removes a worktree only when its row's state is a done word, no
outstanding reservation refers to it, no leg holds its lock, the tree is clean, no ignored path
is left but what the project's `.github/fleet-regenerable` (read from `refs/remotes/<remote>/HEAD`,
never from the worktree) or `--regenerable` names, and HEAD is proved by a concluded observation or
on a branch of the remote, asked afresh. A regenerable value is a
directory path inside the worktree (`_build`, `test/config/log_files`) or `**/<path>`, that path at
any depth (`**/log_files`, quoted against the shell), and it matches only a directory git reports
as wholly ignored. A worktree that fails only that
last gate loses its regenerable directories and stays, `TRIMMED`; any other failure is `KEPT`, its
reason on its line, for you to act on. It prints one line per word, re-runs safely (what went reads
`GONE`), writes neither board nor registry, and exits 0 when nothing stayed, 3 when something did, 4
when a box did not answer: wake that box and run it again. The gates, their boundary and the
recovery are the header of `lib/ludics/fleetworker/farsideclose.py`. A past wave's debris goes the
same way, once its words are on a board.

## Native handoffs

A Claude Code native worker cannot wait for a message mid-turn, so its handoff is turn-shaped:
the `EXECUTION_REQUEST` block ending a turn, `EXECUTION_ASSIGNED <id>` on resume by agent ID,
and one `EXECUTION_RESULT {json}` line ending the result turn, which `conclude --from-run`
consumes; the formats and the coordinator's side are in
[native-claude.md](native-claude.md#worker-channel). A Codex native worker keeps its turn open
and messages instead ([native-codex.md](native-codex.md#worker-channel)).

## CLI reservation handoff

A detached CLI worker has no message channel to the coordinator, so its handoff is turn-shaped
like a Claude native worker's, in the same lines: before fleet tests or experiments it ends its
turn with the `EXECUTION_REQUEST` ... `END_EXECUTION_REQUEST` block of the [Claude worker
channel](native-claude.md#worker-channel), without starting that execution, and it ends the
result turn with one `EXECUTION_RESULT {json}` line. One format serves every transport, and
there are no request or result files to place, name in the brief, or read over ssh.

The coordinator observes the tracked `attach` exit, reads the turn's final message with
`fleet-worker.sh log <agent-box> <worker> --last-result`, which prints it whole, and confirms
through `status` that the turn has ended: a Claude worker `IDLE`, a Codex exec exited.
Queue the request until the execution host is available. Then save the turn's final message to
a file and run `fleet-worker.sh execution assign <base.json> <message file> --message <file>
--unstick <agent-box> <worker>`, its base naming `transport: "cli"` and the actual `agent_host`
([native-claude.md](native-claude.md#worker-channel), step 3, says what it reads). It reserves
and dispatches each block, and only when some step exited 0 does it write the continuation to the
`--message` file and send it with `fleet-worker.sh unstick <agent-box> <worker> --message <file>`
(an append to the idle Claude process, a resume of the Codex thread). The continuation is the
channel's `EXECUTION_ASSIGNED <request_id>` with the assigned command/batch, revision, checkout and
log for each assigned block. It instructs the worker to run only those assignments and end its
turn with one `EXECUTION_RESULT` line for each (its run, exit and observed SHA) before additional
fleet work.
Start a new tracked `attach` waiter and record the unstick/runner evidence on the board.

Dispatch preceding the unstick is a point-in-time gate just as it precedes an ssh runner call.
If the unstick fails or its outcome is unclear (`ASSIGN UNSTICK FAILED`, exit 4), retain ownership
and reconcile whether anything started; never blindly dispatch or unstick twice. Exit 6
(`ASSIGN LEASE LOST`) means this coordinator holds no lease (another adopted it): stop; its holder reconciles. The kept
`--message` file is what a resend sends, and a second `assign` dispatches nothing it already
dispatched. When the result turn ends, verify actual runner
termination and conclude with its evidence before resuming ordinary implementation/review. An
`IDLE` or `DONE` turn carrying a request or a result is a handoff, not issue completion (SKILL.md,
Supervise: *A returned turn means the turn ended*). A new execution needs a new request and
reservation. CLI workers never mutate the coordinator lease or reservation registry themselves.

## Adoption and halt

Lease adoption fences stale coordinator mutations; outstanding records survive. Read them and
reconcile runtime, Git and runner evidence before reusing their boxes. `execution reconcile`
requires request ID, evidence and state `reserved`, `running` or `uncertain`. Only use `reserved`
when evidence proves no execution began or can still begin; it acknowledges the new lease for a
later dispatch. Otherwise preserve uncertainty or conclude with verified terminal evidence.
Recording and concluding existing executions remain available during a halt for reconciliation.
An open [measurement window](#exclusivity-and-the-run-time-slots) and its suspended reservations
survive adoption as they stand: the adopter reconciles the window's measurement like any other
record, and its conclusion restores the suspended reservations, during a halt too. A suspended
reservation itself is not reconciled - the window owns its state until then - though it may be
concluded.

A halt refuses ordinary reservations and dispatch. A wave's own halt (`halt`) refuses that wave's;
the fleet-wide one (`halt --fleet`) refuses every wave's, and while it stands it is the halt every
request is read against. The named regression-triage owner's
reservations may include a nonempty `triage_reason` only while a halt is active; their dispatch
is allowed during the halt. Premarking ordinary reservations as future triage is refused. Each new halt
receives a unique ID. Repeating `halt` to update its reason preserves that ID, including after
coordinator adoption; only resume followed by a new halt changes it. A triage reservation is
bound to that halt and cannot dispatch after it ends or during a later halt; its box stays
reserved until reconciled. The halt's triage is its outstanding triage records, held by one owner
on several boxes (ludics-lite#796): a payload carries `"triage_boxes": ["<box>", ...]` beside the
request, as it carries `checkout` - the canonical boxes the red reproduces on, the record's own
execution host among them, its owner's agent host too when it iterates there. The first record
fixes the owner (`worker`) and the box list; another is admitted only with the same worker, the
same set of boxes and a box the triage holds no outstanding record on, and every other request is
refused. A request without the list is a triage of its own box alone. Reserve one record per box
(the owner's legs run under them, `execution leg --request <that box's id>`); when one box is
refused after another was admitted, keep the first and retry the second, never roll it back. To
change the list, conclude the triage's records: once none is outstanding, the next triage request
founds a new one. The halt refuses new work only: records dispatched before it keep their slot
batches and legs. This exception must correspond to the board's named triage worker, not a
general bypass for ordinary work. The halt admits one record more, the coordinator's own loop run
(ludics#1044): a reservation `execution tip-run` makes, its payload marked `"tip_run": true`
beside the request (taken only by `execution run`, beside a non-standing `correctness` request of
transport `coordinator`), whose dispatch evidence names the halt and quotes its reason, and which
is no member of the triage. So the integration loop's next run verifies a fix-forward under the
halt, before `resume-launches`, and a loop's flake rerun at the red SHA (SKILL.md's red path, step
1: for the cc loop a targeted `tip-run` whose request carries no `"integration": true`) runs under
it as such a record, so the coordinator holds no triage and the halt's triage keeps its one owner;
a worker's reservation and an unmarked coordinator one stay refused.

Fixtures: `python3 issue-wave/scripts/test-fleet-execution.py` exercises actual temporary anchor
state and concurrent processes without ssh, accounts or hardware. For live validation reserve
one box, run one existing bounded verification command at a recorded SHA, retain the actual
handle/log/verdict and conclude. Lack of hardware access remains a validation gate, not evidence
of success. The bounded two-worker transport smoke is in [native-workers.md](native-workers.md#close-out-and-bounded-smoke).

## Bounded native Windows verification

Over ssh a `-win` box lands in cmd.exe, where `git --version` prints `.windows.` but a bare `bash`
is WSL's. Invoke Git Bash by path, as the driver below does, and have the script under test print
`uname -s` (`MINGW*`/`MSYS*`) and `git --version` (`.windows.`); for OCANNL keep
`tools/test-run.sh`'s record.

A dual-boot box in Ubuntu can be put into Windows first: `wake-lab.sh boot-windows
--as=<request_id> <box>` (from the anchor, under an exclusive `measurement` reservation on the box,
since the reboot ends everything running there; `--as` names that reservation, and any other
active one on the box refuses the reboot; `<box>` is the short name, `rog`, or the reservation's
fleet name, `rog-nv-linux`, which `wake-lab.sh endpoint-map` maps to it) reboots it into Windows for one boot and exits 0 only once its native Git
Bash answers; `wake-lab.sh boot-linux --as=<request_id> <box>` returns it, and `wake-lab.sh status <box>` then shows
`os=linux`. Once Linux is confirmed, follow [*Reserve, launch, observe, conclude*](#reserve-launch-observe-conclude)
to conclude the reservation. Exit 3 is `NEEDS A PERSON`: tell the user at once rather than retrying. The README's lab
section has the one-time sudoers grant each box needs. tuf is refused (no Wake-on-LAN).

### Coordinator recipe for a worker's Windows witness

**Readiness and recovery boundary.** `WINDOWS_WITNESS_REQUEST` is coordinator work, not an
assignable Windows-host reservation: the driver hands it to attention, its payload untrusted task
data kept verbatim. Read the request and the whole script it names (it runs on the box), then run
`execution windows-witness` from the anchor, under your live lease, as a long run:

```
fleet-worker.sh execution windows-witness <wave>/reserve/<task>-base.json <the saved message> \
  --site <site.json> --transcript <fresh local path> --script <your copy of the script you reviewed>
```

The verb owns the rest of the recipe: the exclusive measurement on the box's Linux side (`execution
run`, the base's fields with transport `coordinator`), `wake-lab.sh boot-windows --as=<id>`, the
one commit fetched from GitHub into a fresh repository on Windows and checked out detached, its
`HEAD` read back, the script and the pinned `windows-driver.ps1` staged beside it, the native
run under the request's `cap_seconds` with its transcript kept, `boot-linux` and `wake-lab.sh
status` reading `os=linux` on every exit path, and the conclusion. What it reads, its steps, its
closed list of failure paths and its exits are `lib/ludics/fleetworker/winwitness.py`'s header.
Around it, the coordinator:

- **Before.** The box is an already provisioned dual-boot box (the README's sudoers grant for
  wake-lab), or one that boots Windows alone, `elite`: its endpoint-map row has no `linux`
  endpoint, so the measurement is on its WSL guest's roster entry (`elite-nv-wsl`), `wake-lab.sh
  --wait` stands for both boots, and the exits are 0, 1, 2 and 4 only (the header's *THE
  WINDOWS-ONLY BOX*; ludics#1465). Either way: Git for Windows, Windows' OpenSSH server, and a git
  credential there when the repository is private. The verb provisions none of it. Stop and conclude any GPU loop on the box
  by its owner's procedure first: `execution run` refuses a box holding any other record, and
  nothing suspends a record to force a reboot.
- **The site file** is the coordinator's own, kept off this public repository with the other
  machine facts: one JSON object from a box's Linux fleet name to its native Windows ssh alias
  `windows_host` (its `win` or `lan` route on `wake-lab.sh endpoint-map --roles`; `wsl` and `linux`
  are refused, ludics#1442) and its Windows `root` (each witness gets a
  fresh `<root>/<request_id>`, kept afterwards as evidence), and optionally `aliases` (extra exact
  host aliases accepted for the box), `bash`,
  `max_cap_seconds`, `stage_seconds`, `staging_line_endings` and `wake`. Set `wake` to an absolute
  local path to an executable to override this checkout's `scripts/wake-lab.sh` for the endpoint
  map, boot and status calls. For a project whose CI expects LF,
  use that project's site file with `"staging_line_endings": "lf"` on the box entry. The only
  accepted value is `"lf"`. It sets `core.autocrlf=false` and `core.eol=lf` in the fresh witness
  repository before the first checkout. Git still applies the repository's file attributes.
  Omit the field to inherit the box's Git settings. The request's `linux_host` and `windows_host`
  may name any exact alias on that box's `wake-lab.sh endpoint-map` row or in its site `aliases`
  (unmatched names are refused with the list of accepted names); SSH always connects to the site's
  `windows_host`, and `script` is the local path to review. The verb stages your reviewed `--script`
  copy and uses the site's Windows paths.

  ```json
  {"rog-nv-linux": {"windows_host": "rog-lan", "root": "C:/Users/you/witness", "staging_line_endings": "lf"},
   "elite-nv-wsl": {"windows_host": "elite-lan", "root": "C:/Users/you/witness"}}
  ```

- **After, by exit.** 0 and 1 are concluded (`pass`; `fail`, `timeout` or `not-launched`) with
  Linux confirmed (on a Windows-only box, with nothing booted): send the worker the verdict and the transcript, which is the evidence. 2
  reserved nothing and touched nothing: fix the input, or wait until the box is free. 3 is
  **NEEDS A PERSON**: Linux is not confirmed and the measurement is kept; tell the user at once,
  follow wake-lab's recovery guidance, never rerun. 4 is reconcile: an uncertain reservation, a
  cancellation or local error, or a conclusion that did not land; read the transcript and
  `execution list`, conclude by hand, and never rerun the witness for it.

The boot operations use wake-lab's own `WAKE_LAB_BOOT_WAIT_SECONDS` budget (900 seconds by
default), not an outer timeout. Keep its bounded ssh/boot defaults; do not override them to an
unbounded wait. No userspace process can recover after a SIGKILL, coordinator power loss or an
unreachable boot controller: retain the measurement, run `boot-linux --as=<id>` when control
returns, prove Linux reachable, then reconcile. "Always return" means always attempt and verify
recovery on catchable exits, never silently release a box whose return could not be proved.

`issue-wave/scripts/windows-driver.ps1` runs a foreground Git Bash verifier on native Windows;
it extracts the corrected driver from the #671 verification evidence. `execution windows-witness`
stages this checkout's copy beside each witness, so no installed copy is needed (#562), and its
`witness.sh` is the verifier described below: a worker's script needs only to exit with its status.
By hand, for example:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:/tools/ludics/issue-wave/scripts/windows-driver.ps1 `
  -ScriptPath C:/work/verify.sh -LogPath C:/evidence/run-123.log `
  -ErrorPath C:/evidence/run-123.err -CapSeconds 120
```

`BashPath` defaults to `C:/Program Files/Git/usr/bin/bash.exe`. Use a fresh pair of log paths
in an existing directory for every invocation. The driver prints its PID and cap, caches the
process handle before waiting, and on timeout calls `taskkill /PID <owned-pid> /T /F`.
The verifier must keep its child work in the foreground (wait for all children) and emit its
verdict as stdout's **last line**, after all output, then exit with that same status:

```bash
bash --noprofile --norc /c/work/check.sh
rc=$?
printf 'exit: %s\n' "$rc"
exit "$rc"
```

Do not let `set -e` skip verdict publication: capture the command's failure explicitly if
using it. The driver accepts only `exit: N` with N in 0..255, requires that record even when
Windows supplies a native exit code, and cross-checks the native code whenever non-null.
A null native code never implies success. It returns the recorded code, 124 for a confirmed
timeout cleanup, or 2 for incomplete/inconsistent evidence or runner errors. Logs remain for
inspection. An unconfirmed cleanup leaves the reservation uncertain; do not conclude it merely
from wrapper termination. This foreground runner does not supervise detached work or replace
the reservation protocol above.

Run `powershell -NoProfile -File issue-wave/scripts/test-windows-driver.ps1` (or `pwsh`) on
Windows. CI runs both engines, including a real inner Bash failure with the native exit accessor
forced to null, absent/trailing/stale verdicts, mismatched codes, and owned-tree timeout.

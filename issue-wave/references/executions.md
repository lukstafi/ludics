# Coordinator-owned execution reservations

Use `fleet-worker.sh execution` for every worker correctness or measurement run on a fleet box
and every coordinator integration run, with either provider and any transport: a CLI worker
running tests on its own agent host exactly as much as a native worker driving that host over
ssh. Agent residence never grants execution ownership. Python 3.12 or newer is required on the
anchor, where the registry runs, and on every box that runs batches, where `execution slot` runs
through `scripts/py`; the per-box preflight refuses a box without one. State lives in
`FLEET_ANCHOR_STATE/executions`, under the existing coordinator lease lock. Use the same fleet
environment as `claim`.

The vocabulary is SKILL.md's: a worker *requests*, the coordinator *reserves* (one record in
this registry), and the *assignment* is the message that resumes the worker with the reserved
command.

## Exclusivity and the run-time slots

A `measurement` reservation is for timing-grade claims, and for a run that needs the box to
itself (a [dual-boot reboot](#bounded-native-windows-verification) ends everything there). A
behaviour check that happens to print timings is `correctness`, and its timings are reported as
shared-box. A measurement is exclusive: it is refused while anything is outstanding on its host,
and everything is refused while it is outstanding. Standing reservations are the one exception: a
[measurement window](#exclusivity-and-the-run-time-slots) suspends them instead.

A `correctness` reservation shares its host with other correctness reservations up to the box's
slots, and where the bound is the GPU and not the box, some of those slots are GPU tokens.
`fleet-worker.sh preflight` prints both for every roster box, and the slot kept for `--short`
batches: `mac-studio=6(lane=5) rog-nv-linux=4(gpu=2,cpu-on-tokens,lane=3) minix-amd-linux=4(lane=3)
tuf-amd-linux=5(gpu=3,cpu-on-tokens,lane=4) macbook-pro=4(lane=3) elite-nv-wsl=3(gpu=1,lane=2)`
with the default roster, and one slot for a box it does not name.

The slot count is a RUN-TIME count, and `execution slot` is the single run-time mechanism: every
correctness run on a box, assigned or standing, is wrapped on that box in

```
fleet-worker.sh execution slot [--wait <seconds>] [--wait-window[=<seconds>]] [--cpu|--gpu] [--deadline <seconds>] [--short] -- <command>
```

It holds one of the box's slots for exactly as long as the command runs, and returns the
command's own status. A waiting batch keeps its place (`slot.py`'s THE QUEUE). A refusal is a
line beginning `EXECUTION SLOT REFUSED` that says why: exit 1, or 4 when the anchor's registry
cannot be read. A busy one names each recorded holder, its liveness, age and `--deadline` left.
What the caller decides:

- **`--cpu` or not.** Every batch is a GPU batch unless it declares `--cpu` (a CPU backend such as
  OCANNL's cc, or no GPU work), which takes a slot that is no GPU token and, where
  `preflight` prints `cpu-on-tokens`, may take a free token too. Forgetting it only waits longer.
- **`--short` or not.** A batch of minutes (a type check, one alias, a formatter, a merge build)
  declares `--short`: it may take the box's short-batch lane, which no full-suite leg takes, and
  is ended at 1800 s (`slot.py`'s THE SHORT LANE).
- **One command, never a pipe.** The command after `--` is exec'd, not interpreted, so a shell
  builtin or an `&&` chain goes as `sh -c '...'`. **Never pipe a suite**: a pipeline's status is
  its last stage's, so a failed suite piped through `tail` reads `rc=0`. Join steps that belong
  together with `&&`, put them in a script under `set -eo pipefail` that pipes nothing, or run one
  batch each; read the log with `tail` or `grep` in a later call.
- **Foreground or `--bg <parent>`.** `--bg` is the same slot-held batch, detached under `bg-run.sh
  spawn`: its one foreground call prints the run directory at once, `bg-run.sh wait` blocks on it
  and `execution conclude --from-bg-run` reads it.

A reservation carrying `"standing": true`, a correctness record held for a worker's whole life,
consumes no slot. It stays outstanding for everything else, so a measurement still needs the box
to itself. The registry's cap on non-standing reservations is not subtracted from the slots: it
bounds how many may be outstanding on a box, never how many runs the box carries.

**Which form a caller uses** is the transport's, and the brief names it:

- **A native Claude worker: `--bg`, for every batch.** Its foreground call is moved to the
  background at the subagent cap, ~180 s, and a moved call holds nothing, so the worker yields on
  a run it believes it is blocking on ([Blocking on a run](native-claude.md#blocking-on-a-run)).
  That fits almost no batch, so there is no "can it outlast the cap?" judgment to make:

  ```
  fleet-worker.sh execution slot --bg <parent> --wait <batch-wait> --wait-window [--cpu] -- <batch>  # prints <dir>
  bg-run.sh wait <dir>                                                                               # re-issued until rc=
  ```

  `rc=<n>` is the batch's status and `<dir>/log` its output. The slot's own refusal arrives the
  same way, as an `EXECUTION SLOT REFUSED` line in the log with its 1 or 4 in `rc=`, and nothing
  ran. A detached batch can afford a slot's long wait, hence `<batch-wait>`, the brief's
  (`execution.py`'s `BATCH_SLOT_WAIT`), where the default's 600 s would fail a batch behind busy
  siblings. A [leg](#a-leg-on-another-box) or an `execution
  hold` is the same pair with `bg-run.sh spawn <parent> -- <the command>`: a leg's slot is the
  far box's and a hold takes none, and either's own run can outlast the cap.
- **A main session and an app Claude worker: the foreground `execution slot -- <batch>`.**
  It has no subagent cap, only the tool's 600 s maximum, and takes `--bg <parent>` for a batch
  that can outlast that, a window's wait included. A CLI Claude worker's shipped brief takes
  `--bg` for every batch, since one queued behind other workers' slots can outlast 600 s.
- **A Codex worker, native or CLI: no `--bg` rule.** It has no subagent cap and keeps the
  foreground command in its turn
  ([what a returned turn means](native-codex.md#what-a-returned-turn-means)); a local native one with managed exec
  sessions runs `bg-run.sh start` in that session when it needs a record, not `spawn`
  ([local managed command sessions](native-codex.md#local-managed-command-sessions)).

**Nested slots.** A project runner may take the slot itself: OCANNL's `tools/test-run.sh` does,
declaring `--cpu` when the backend it resolves is a CPU one. An `execution slot` inside a held
slot runs its command under the enclosing one and takes no second, so a worker's wrapper around
such a runner is harmless. A GPU batch is refused inside a slot that is no GPU token, as a
`--cpu` batch's may be, so a wrapper around a runner that may hold the GPU must not
declare `--cpu`. Two reads take nothing:
`execution slot --probe`, the box's slots and tokens, which a runner asks first; and `execution
slot --holders`, who holds the box's slots now and which batches wait for them, one JSON line
each (the fields are in `holders.py`'s header).

**The measurement's own run.** A measurement runs under `fleet-worker.sh execution hold --request
<request_id> -- <runner command>`. A runner's own `execution slot` inside it runs under the hold
and takes no slot. Every other batch on the box is refused while the measurement is outstanding.

**The measurement window.** Native workers' standing reservations block plain measurements.
Use `fleet-worker.sh execution window --deadline <seconds> <box> <reserve.json>` instead of
`execution run`. It names and refuses non-standing blockers. Otherwise it reserves and dispatches,
suspending standing reservations until conclusion restores their IDs regardless of verdict.
The deadline (up to a week) starts at `hold --request`, which can raise it. It bounds only
batch waits and stall exemptions. If a window stays open ten minutes after a leg reports exit,
the owning `wave drive` flags it once per leg. Check the run and recover `EXECUTION_RESULT`.

`execution assign` exits 5 before reservation or wake for either condition below.

- Beyond 30 minutes (`window_attention_seconds`), move named workers or approve suspension with
  `--allow-suspend <request_id>`. However opened, longer windows trigger `wave drive` attention
  naming suspended workers.
- Worker and prep inputs (64 distinct patterns combined) need `--wave <wave.json>`. For conflicts
  or changes on `vars.MAIN` since the merge base, rebase or approve history with `--allow-drift
  <request_id>`. Repair failed comparisons. Missing inputs or unmatched patterns warn.

While the window is opening or open:

- **Pending.** A window that non-standing correctness records on the box (a worker's leg, a loop
  run) keep from opening is answered *pending*, exit 3, leaving a mark a loop run's next start
  yields to ([below](#reserve-launch-observe-conclude)). `--wait-pending <seconds>`, after
  `--deadline`, asks again by itself until the window opens or that bound runs out. A gap it
  meets on the way (below) is waited out on its own budget, past that bound.
- **A batch on the box** is refused with `EXECUTION SLOT REFUSED <box>: measurement window <id>
  is open on <box> ...`: retry after it closes. `execution slot --wait-window[=<seconds>]` waits
  for the measurement instead, a window or not, and then for a slot as `--wait` says. Bare, it
  waits to the window's deadline, or an hour where the record holds none, and is refused at once
  (`LONG WINDOW`) when the window needs longer than `--wait`: use another box.
- **A standing reservation taken on the box** is queued into the window and restored with the
  others, so a worker's launch never waits for a window. Its
  [refresh](#reserve-launch-observe-conclude) of the box is deferred: `REFRESH DEFERRED <box>`
  names the one to run once the window concludes.
- **A suspended reservation** takes no dispatch, record or reconcile, but may be concluded: a
  worker handing back mid-window ends its reservation as usual.
- **A second window** on the box is refused, naming the open one: one measurement per window. A
  retried `window` with the same payload never dispatches twice.

`fleet-worker.sh status <box>` lists measurements and pending windows with wave, task and deadline.
`execution list --active --compact --host <box>` shows `suspended_by`.

**The drain.** `execution hold --request <id>` takes every slot of the box before its runner
starts, so no batch runs beside the measurement however it was admitted: a batch already running
ends first, and one waiting for a slot either ends before the measurement starts or starts after
it ends. While the hold waits it names the slot's
recorded holder (`EXECUTION HOLD <box>: measurement <id> waits on slot <n>: recorded holder pid
<p> ...`) and whether the box confirms that record. The lines advise nothing: look at the holder
before stopping its batch, or stop the hold to give the box back. A slot file the hold cannot
lock is a loud `WARNING` and the measurement runs anyway: a batch may have run beside it, so do
not take that run as an isolated timing sample.

**The GPU co-tenants.** The hold also records the box's GPU-using processes outside its own tree,
when its runner starts and when it ends, and the measurement's conclusion cites that record in
its evidence (`GPU co-tenants on <box> ...`). It is presence at two instants, not usage, and it
stops nothing. The conclusion is final and does not wait for a live hold, so conclude a
measurement once no process of it remains. The fields and the sources are in `cotenants.py`'s
header.

**Batching measurements into windows.** When a measurement request arrives for a box where workers
hold standing reservations, gather every pending measurement request for that box first (the
requests already queued, and any a worker has said is about to follow) and run them back to back
in arrival order: open a window with the first, and when its result line comes in, conclude it and
open the next one's window in the same turn. The workers get no message: what waits under
`--wait-window` goes on waiting. A request arriving while a window is open joins the queue. In a
regular wave a requester whose window will not open within the hour is offered another box that
runs the same backend, which only the worker can accept with a request rebuilt for that box, or
keeps its place in the queue (SKILL.md, *Wave mode*).

**The gap between windows, and a window's bound.** Windows with no moment between them starve the
box's correctness work, merge builds included.

- `execution window` leaves the gap itself. When a measurement on the box concluded less than
  `FLEET_WINDOW_GAP` seconds ago (60) and a batch is waiting for the box, it says so, waits, and
  then opens the window. The waiting batches take their slots in the gap and the next measurement
  starts once they end, so the measurement pays for the gap, never the batches. With nobody
  waiting the window opens at once, and `--no-gap`, right after `window`, opens it at once whoever
  waits.
- A window's bound is 30 minutes from open to conclusion: 1800 s is the shortest wait a batch
  gives a window (a merge build's), and a waiter's bound runs on across back-to-back windows, so
  the gap is where it gets out. Plan each window's measurement to fit, its runner under
  `--deadline`, and give a longer one a window of its own, opened with `--deadline`. A sequence
  that cannot fit belongs in an off-hours window, not split across daytime ones.
- When a window passes the bound with no result line, look at its run. A live one runs on:
  concluding its window frees nothing while its hold holds the slots. A hung one is stopped and
  concluded `timeout`, and its request queues again behind a gap.

**Your own window and your merge.** A merge build's slot names its clone (`--own-checkout`). A
measurement owed by the worker whose standing reservation is that checkout refuses the build, and
`merge` exits 4: conclude your `EXECUTION_RESULT` first. Any other measurement is waited for as
before (#875).

How the slots, the tokens, the markers, the window's registry transitions and the waiters work,
and the `FLEET_*` knobs, are in `fleet-worker.sh`'s header and the module headers under
`lib/ludics/fleetworker/`: `slot.py`, `holders.py`, `slotrecord.py`, `cotenants.py`, `registry.py`
and `execution.py`.

## The OS-level sleep guard

The lab locks are advisory: they bind sessions that go through `wake-lab.sh`, and nothing at the
OS level stops another session's `wake-lab.sh sleep`, or an idle suspend, from taking a box out
from under a running worker. So every run holds a sleep guard on its box for exactly as long as
it runs: a logind `block` inhibitor on `sleep:idle`, or on macOS `caffeinate -i -s`, whose
assertions `wake-lab.sh sleep` reads and refuses on. A host with neither tool (a Linux without
systemd) runs the command bare, and silently. `execution slot` takes the guard inside the slot,
so a correctness batch needs nothing more. An exclusive measurement, which takes no slot of its
own, runs as `fleet-worker.sh execution hold --request <request_id> -- <runner command>`
([the measurement's own run](#exclusivity-and-the-run-time-slots)): a registry it cannot read is a
warning, and the hold proceeds. A bare `hold [--why <text>] -- <command>` takes the guard alone,
with no slot, registry read or lease.

`wake-lab.sh status` lists a native Linux box's live guards (`sleep-blocks=<n>`, then one
`block:` line per holder), and a `sleep` refused by one names the holder and says `REFUSED`.

**The command's process group, and `--deadline`.** `hold` and `slot` run the command as the
leader of a process group of its own, so the whole tree can be ended, not just its top. Bound a
run with `--deadline <seconds>`, never with a hand-rolled alarm, which kills one process and
leaves its children running. When the deadline passes, the group gets SIGTERM, then SIGKILL
after a grace, and the wrapper exits **124** with `EXECUTION HOLD|SLOT <box>: --deadline <n>s
reached`. With a deadline, a command that ends first takes anything it left running in its group
with it; without one those leftovers run on, holding the slot and the guard. A SIGTERM, SIGINT,
SIGHUP or SIGALRM to the wrapper ends the group the same way, and the wrapper then dies of that
signal, so a harness's stop or a Ctrl-C reaches the whole tree; a wrapper killed outright
(`kill -9`) has its group killed at once. A nested `slot` (inside a held slot or a measurement's
own hold) is the exception: it takes no group of its own unless it has its own `--deadline`, so
stopping it alone can leave its children running. Stop the enclosing wrapper, whose group kill
reaches everything the nested one started. What leaves the group (a process that calls `setsid`
itself, a `bg-run.sh spawn` run) is not the wrapper's to end, and the command has no controlling
terminal, so a program that opens `/dev/tty` (a password prompt) finds none. A project whose runner
needs over 10 s to end on a TERM says so in `.github/fleet-leg` (`stop-grace <s>`, grammar 8);
`FLEET_RUNNER_GRACE` wins (`graces.py`). Start legs from the tested commit's checkout.

**Setup per native box.** From an ssh session the inhibitor needs a polkit grant that stock
Ubuntu does not give: `/etc/polkit-1/rules.d/50-fleet-inhibit.rules`, installed by the Linux
bootstrap, [`scripts/install-linux.md`](../../scripts/install-linux.md). Check it from an ssh
session: `pkcheck --action-id org.freedesktop.login1.inhibit-block-sleep --process $$; echo $?`
prints 0. On a box without it `hold` does not refuse the run: it prints `EXECUTION HOLD <box>:
WARNING: running WITHOUT a sleep inhibitor` with the denial, and the run is unguarded.

Idle suspend is off on the fleet's Ubuntu desktops without any site setting: Ubuntu's own
gschema override sets `sleep-inactive-ac-timeout = 0` for the GDM greeter as well as the
logged-in session. Recheck after a release upgrade: `DCONF_PROFILE=/dev/null gsettings get
org.gnome.settings-daemon.plugins.power sleep-inactive-ac-timeout` prints 0, which is never. The
inhibitor is the guard either way. tuf, the one laptop, adds battery and lid residue
([linux-boxes.md](linux-boxes.md)).

Name a box by its exact `FLEET_BOXES` entry (`rog-nv-linux`, not an ssh alias or an app host
ID): a new reservation or dispatch refuses anything else. Configure one entry per physical box,
since ownership is keyed by the entry: reserve, run and dispatch refuse a roster with two. One
box is one row of `wake-lab.sh endpoint-map`, so ssh config aliases outside that map are not
discovered, and a checkout with no `wake-lab.sh` prints an `EXECUTION WARNING` and checks exact
entries only. Outstanding records outside a changed
roster block dispatch until reconciled; reads, evidence and conclusion stay available. Choose
placement by required hardware, current load, outstanding reservations and available warm
checkouts, and record the checkout actually used.

`load` observes activity and reservations are cooperative ownership: neither stops unrelated
users or applications, so before a timing experiment inspect external activity and wait when it
would compromise the measurement. Three interlocks read a `measurement` reservation, and none a
correctness one:

- OCANNL's `tools/sweep.sh` skips a unit whose box an outstanding `measurement` names, on
  any of the box's endpoints, and defers to nothing else. It holds no reservation and takes no
  slot.
- A `measurement` reserve, run or dispatch refuses a lab box whose lane lock a sweep lane holds,
  naming the holder. That lock is the lab's only on the machine that runs `wake-lab.sh` and the
  sweep, so the anchor must be that machine, with its wake-lab site file, and `FLEET_LAB_HOST`
  (default `mac-studio`) must name it: any other anchor refuses every measurement on a lab box.
  Move the anchor and the sweep together, and declare the new machine.
- `wake-lab.sh`'s destroyers (`restart-wsl`, `--restart-wsl`, `sleep`, `hibernate`, `down`)
  refuse a box an outstanding `measurement` names, unless `--as=<request_id>` names it as the
  caller's own. An unreadable registry refuses them, and `--force` skips the check.

The project's runners still own process locks, time limits, cancellation and logs: the registry
never starts or stops a process. The rest is in the module headers under
`lib/ludics/fleetworker/`: why the guard is a helper beside the command and its mode is `block`
(`slot.py`, THE GUARD), how a group is ended and what answers a wrapper killed outright
(`group.py`), each layer's grace (`graces.py`), and the roster and lane-lock rules
(`registry.py`).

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

A refused payload names what is wrong with it. A refusal for any other reason (a write error) may
follow a record that is already there: read the request in `execution list` before trying again.
What the fields take:

- `issue` is optional: the one issue the work is for, spelled exactly `owner/repo#N`, or no field
  at all for work without an issue of its own (a post-wave task, an integration run), whose label
  goes in `purpose`. `fleet-worker.sh prs --wave` finds a wave's PRs by this field and by its
  workers' branches.
- `requested_revision` is a pushed ref (`origin/main`), a full 40-hex SHA, or a SHA with a note
  (`<sha> plus working diff`). Each word of seven or more hex digits is read as a commit and
  must be the full SHA of one GitHub has in `repository`. Anything else (a ref, prose, a shorter
  abbreviation) is free text and pins nothing. A GitHub that does not answer is `EXECUTION
  UNVERIFIED github.com: ...`, exit 4: nothing was recorded, so ask again.
- `transport` is `subagent`, `app`, `cli` or `coordinator`. It and `agent_host` are provenance;
  exclusivity depends on `execution_host`. Provider is not an ownership key, and the same issue
  may hold separate reservations on different boxes.

**A request that follows a branch.** `"requested_revision": "head-of:<branch>"` names no commit
when the worker asks, so a request queued behind a halt or a busy box cannot go stale. It is
resolved at ASSIGNMENT: `run`, `window` and `dispatch` read the branch's head on GitHub, record it
as `resolved_revision`, and print `EXECUTION RESOLVED <id>: head-of:<branch> is <sha> ...`. The
assignment names the resolved SHA, never the branch, and an
[`execution leg`](#a-leg-on-another-box) of the request refuses any other commit. A reconcile to `reserved`
and a new dispatch resolve again.

**Reserve and dispatch.** Run `fleet-worker.sh execution reserve <absolute-reserve.json>`, or -
the usual shape - `fleet-worker.sh execution run <absolute-reserve.json>`, which reserves and
dispatches under one lock and leaves the record `launching`.

- `run` is not idempotent by design: a second `run` of a dispatched request is refused, because
  the connection that dropped after the first may have started the runner. Reconcile instead.
- A conflicting request reports its current owner and changes nothing. A retry with the same id
  and fields returns the existing reservation, a terminal one included; a changed request under
  that id is refused, as is an id that differs only by case. Use a new id for a genuinely new
  execution.
- For a reservation made with `reserve`, run `execution dispatch` immediately before invoking the
  runner, with `{"request_id":"wave-issue123-cuda-1","evidence":"about to invoke project
  verifier"}`. It rechecks the lease and halt and moves `reserved` to `launching`; nonzero means
  no dispatch. It is a point-in-time gate, not atomic with the ssh or tool call that follows:
  record the pending launch before making the call, and never repeat a launch because the
  connection dropped. If adoption or a halt lands in that gap, reconciliation must account for
  the possible execution. `execution run` already dispatches; do not dispatch that reservation
  again.

`execution list --active --compact` is the read for routine supervision: no concluded records, no
history. Use the full `execution list` for history and reconciliation. Neither needs a coordinator
identity. Planned placement is a default for iteration; agent capacity and issue dependency
readiness remain coordinator decisions outside this API.

**The assignment** names its workload kind and command. **Correctness** wraps the bounded project
runner in `execution slot`. An exclusively reserved **measurement** invokes the runner without
that wrapper, under `fleet-worker.sh execution hold --request <request_id> -- <runner command>`,
which is also the OS-level sleep guard ([below](#the-os-level-sleep-guard)) and what admits the
runner's own slot ([the measurement's own run](#exclusivity-and-the-run-time-slots)). Direct
invocation still uses the project's time limits, logs and process ownership; it does not skip the
reservation, dispatch or external-activity check.

**The execution host's skills checkout.** Every successful `run` or `dispatch` ends with
`fleet-worker.sh refresh <execution host>`, which fast-forwards the box's `~/ludics` and prints
`REFRESH OK <box> skills=<sha> ...`, or `REFRESH` with `FAILED`, `UNREACHABLE` or `UNRESOLVED`.
The stdout record and exit status are the dispatch's, whatever the refresh reports, so read its
line before sending the assignment: without `OK` the host runs whatever skill text it has.
Wake an unreachable box, or mend the name, then run `fleet-worker.sh refresh <box>`.
Refresh reports divergence and never resets the checkout.

**Observe.** Use `execution record` with the request id, `state` (`running` or `uncertain`) and
nonempty `evidence`, on a dispatched reservation; add `observed_sha` (exact Git SHA),
`remote_checkout`, `handle` and `log` as known. An ssh failure means uncertain execution, not a
terminal failure. Elapsed time, a returned turn and a worker hand-back do not free a box. Record
the requested revision separately from the observed SHA; the project's verifier determines
whether the source and configuration are acceptable. A recovered prelaunch observation goes
through explicit reconciliation, not `record`.

**Conclude.** Once runner evidence establishes completion and no process remains, `execution
conclude` takes `request_id`, `evidence`, `verdict`, `log`, `observed_sha`, `remote_checkout` and
`handle`; the last three may be inherited from the record, and a refusal names every missing
field at once:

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

- The verdict is `pass`, `fail`, `timeout` or `cancelled`. A timeout or cancellation needs runner
  evidence that its processes stopped. A run with no runner record (a foreground ssh that left
  only a log) still names a handle, such as `ssh:<box>:<log>`.
- Conclude a request that never started with `execution conclude <id> --never-started`, refused
  when its record shows a run.
- Conclude a run that died before fetching source `not-launched`, without `observed_sha`,
  `remote_checkout` or `handle`, its evidence naming the failure and log. To retry the same
  request, `reconcile` it to `reserved` (evidence that nothing ran or runs) and dispatch again.
- An `observed_sha` must be a commit GitHub has in the request's `repository`. Rather than copy
  one by hand, `execution conclude <payload.json> --observed-from <checkout>` reads the HEAD of
  that absolute checkout on the execution host. Use it only while that HEAD is still
  the revision that ran.
- A non-standing request whose `requested_revision` is exactly one commit, or a `head-of:` one
  once resolved, is concluded only at that commit; a standing record is concluded at its worker's
  final head. A deliberate re-pin is a new request id: conclude the old one at its reserved commit
  (`cancelled`, evidence naming the new id), or `not-launched` when nothing ran.
- Terminal records are immutable; an identical conclusion retry is harmless. There is no expiry
  or automatic release. Never remove a checkout while an outstanding record refers to it, or
  while a pending reservation could still be using it.

**A worker that rebased** after its request was bound holds a head that binding refuses. Before
it runs there, the coordinator confirms the new head and rebinds the record: `fleet-worker.sh
execution rebind <payload.json>`, payload `{"request_id": "<id>", "evidence": "<why: the worker's
rebase onto main>", "rebound_revision": "<full pushed SHA>"}`. The record keeps its state and
dispatch, the leg then runs `--rev <it>` and the conclusion names it. Only that confirmation
checks that the new commit is the old one rebased, so read the worker's
branch head on GitHub (`gh api repos/<repo>/commits/<branch> --jq .sha`), not a SHA copied from
prose. A record that already holds an `observed_sha` at another commit is refused: conclude it,
and reserve the new head under a new id.

**Concluding from a run directory.** Two forms compose the payload themselves, and refuse an
unfinished run:

- `fleet-worker.sh execution conclude --from-run <run-dir> --request <id> --sha <sha> [--box
  <execution host>] [--evidence <text>]`, for a record of OCANNL's `tools/test-run.sh` or
  `execution hold --record <dir>` (any runner leaving `exit`, `log`, `wt` and `cmd`), read on
  the reservation's execution host. A run whose record names another head than `--sha`, or
  uncommitted edits at launch, is refused: a run over uncommitted edits is evidence for no
  commit, so conclude one deliberately with a JSON payload whose evidence says so. A record that
  names neither (an older runner; a hold's is refused) concludes on `--sha` as given and says so in the evidence: it
  is no proof the commit ran clean.
- `fleet-worker.sh execution conclude --from-bg-run <run-dir> --request <id> --sha <sha> [--box
  <box>] [--checkout <text>] [--evidence <text>]`, for a run blocked under `bg-run.sh` (a leg, a
  `tools/machine-verify.sh` trip, a measurement script); `--observed-from <checkout>` may stand
  in place of `--sha`. A pass needs the wrapper's `rc` to be 0 and no nonzero `exit:` sentinel
  from the runner. Without `--box` the directory is looked for on the execution host and on the
  request's `agent_host`, where a native worker's legs leave theirs. A path on both concludes
  from the one whose `request` file names this request, and is refused when that does not
  decide it; a box that does not answer concludes nothing. Give `--box` to read one box. `RUNNING`, `STARTING` and `DIED` are
  refused: for a `DIED` run, check that no process of it remains and conclude it by JSON
  (`cancelled`). `STOPPED` is `cancelled`. An immediate slot refusal (`rc` 1 or 4, and the log's first line
  `EXECUTION SLOT REFUSED ...`) concludes `not-launched`; one that comes later, or under
  another status, needs a `not-launched` conclusion by hand.

**An integration run** (the integration loop's: [integration-loop.md](integration-loop.md)) adds
`"integration": true` to an ordinary
non-standing `correctness` request of transport `coordinator`. Concluded `pass` or `fail` at an
exact `observed_sha`, it is the verdict `fleet-worker.sh gate` hands `pr-review.sh base` for a
default-branch workflow that no longer runs on push; a correctness run without the field is a
targeted batch and is never offered. Its `repository` is the one the PRs merge in, which the gate
must name as `--target-repo` to be handed it (SKILL.md's *Base gate*).

**A loop run** - the GPU integration loop's, or the cc loop's local run - is one call, which `wave
loop` makes for a wave's loops:

```
fleet-worker.sh execution tip-run <reserve.json> [--tip <branch>] [--base <branch>] --checkout <dir> \
  [--id-prefix <prefix>] [--runs <dir>] [--cpu] [--full-loop] [--reserved <id>] [--pin-backend <backend>] [--credit] -- <command...>
fleet-worker.sh execution tip-run --wait <id> [--within <s>] [--tip <branch>]
```

- `--credit` lets the pinned cc loop accept a cited pass before taking a slot (see `loopcredit.py`).
- **The request** is the coordinator's non-standing `correctness` request at exactly one full
  SHA, or at none under `--tip`, which writes the branch's head on GitHub into it. Under
  `--id-prefix` it names no `request_id` either, and the run takes `<prefix>-<n>`, one past the
  highest `<n>` the registry holds under the prefix.
- **The backend.** A request whose `purpose` begins `GPU integration loop, <backend>:` runs only
  a command pinning exactly that backend (the leg's backend pin, below). `--full-loop` is the
  caller's statement that the command is the loop's full one: only a full-loop pass advances the
  backend's last green, so a narrowed rerun never passes it.
- **The yield.** A GPU loop's run reserves nothing while anything but standing reservations is
  outstanding on the box, or a **pending window** is marked there. The cc loop's, with
  `--reserved <id>`, runs in the slot its loop's standing slot reservation owns (workers' batches
  there take one slot fewer while it stands), and yields only to measurement: a measurement
  outstanding on the box, a pending window, and another loop run in its checkout or still
  starting. A window that
  finds a loop run in its way is answered pending and opens at the first retry after that run,
  which is never stopped.
- **The start.** It starts nothing on a remote box whose skills checkout the refresh did not
  bring current, or whose filesystem is under the leg's free-space floor (below). It fetches the
  base, checks the SHA out detached in the clean checkout on the box, and starts the command
  detached under a slot it takes only if one is free at once: a GPU token, unless `--cpu`. It
  prints `TIP-RUN STARTED <id> <box> <sha> <dir>` with the record `running`, or `TIP-RUN NOT
  STARTED <id>: <why>` (exit 1) with anything it reserved concluded `not-launched`. Exit 4 is an
  outcome to reconcile.
- **The wait.** `tip-run --wait <id>` reads the box, directory and SHA off the record, waits up
  to `--within` (480 s) and concludes the run, printing `TIP-RUN CONCLUDED <id> <verdict> <box>
  <sha> <dir>`, or `TIP-RUN RUNNING ...` (exit 3: re-issue it). With `--tip`, a conclusion adds
  `TIP-RUN TIP <branch> <sha> moved|current`: whether the branch's head has moved past the run.

How the registry checks a payload, binds and rebinds a commit, composes a conclusion and admits a
loop run is in the headers of `lib/ludics/fleetworker/`: `registry.py`, `execution.py`,
`revision.py`, `tiprun.py` and `preflight.py`.

## A leg on another box

`fleet-worker.sh execution leg` is a correctness or measurement run on a box other than the
worker's own, inside the reservation: it refreshes a worktree there at the exact commit, runs the
project's runner, and can apply a patch that must make it fail.

```
fleet-worker.sh execution leg --request <id> [--box <box>] --rev <sha|branch> \
  --checkout <checkout on the box> --worktree <worktree on the box> [--remote <name>] \
  [--base <branch>] [--control <patch>] [--file <local file>] [--reads-no-config] [--cpu|--gpu] [--wait <s>] \
  [--wait-window[=<s>]] [--deadline <s>] -- <runner command...>
```

A correctness leg's slot `--wait` defaults to 3600 s, not the slot's 600.

A refusal is `EXECUTION LEG REFUSED <box>: ...`, saying why. Most come before anything runs, but
not all (a control patch that no longer applies after the main run), so read the reason before
running the leg again or calling it never started. What the caller decides and reads:

- **The reservation.** `--request` names a dispatched record (a standing one counts) whose
  execution host is the box. A leg's request names its far-side worktree as `checkout`, not the
  box's clone, and `--worktree` is spelled as the record spells it: a leg under one id never moves
  another worker's worktree. A non-standing record bound to one commit refuses a `--rev` that
  comes to another; after a rebase, the coordinator's
  [`execution rebind`](#reserve-launch-observe-conclude) moves that commit to the new head first. A
  correctness leg runs under `execution slot`, a measurement under `execution hold --request <id>`
  (`--deadline` alone). A correctness leg releases its worktree for a [window](#exclusivity-and-the-run-time-slots).
  Without `--wait-window` it refuses. With it the caller waits and retries once at the same commit.
  `--wait-window=<s>` bounds both waits together. Bare waits follow the window deadline (default
  one hour), refusing windows longer than `--wait` (`LONG WINDOW`). Changed reservations refuse.
- **The runner request form.** Give `runner` (an argv array or one line of shell words), `clone`
  (the box's Git checkout) and `checkout` (the far-side worktree), with a full pushed SHA or
  `head-of:<branch>`. Leg options go in the `leg_options` array, each option and its value as
  separate entries; assignment puts them before the leg's `--` and defaults to `--wait-window`
  for correctness. A runner that itself takes `--cpu`, `--gpu` or `--reads-no-config` uses a full
  `command`, with that argument after the leg's `--`.
- **The configuration.** The slot or hold on the box runs under the caller's fleet configuration,
  not the box's own. A hand-written `ssh <box> ... fleet-worker.sh execution slot` gets none of
  it: use the leg.
- **The worktree.** `--checkout` is the project's checkout on the box and `--worktree` a linked
  worktree of it, each path absolute or a quoted `~/` (the caller's shell expands an unquoted one
  to the caller's home). The leg creates the worktree or moves it to the commit, and refuses one
  that is another repository's, or the main checkout. A leg-made dirty one is set aside. It
  fetches the base first (`--base <branch>`, or the checkout's `<remote>/HEAD`; with neither it
  is `WARNING: no base fetched` and the leg runs, so pass `--base` where the runner diffs against
  a base), and prints
  `EXECUTION LEG <box>: created|refreshed <worktree> at <sha> ..., worktree clean; observed_sha=<sha>` before
  the runner starts. One leg at a time holds a worktree: a second waits, up to `--wait`.
  After the run it warns when the runner moved HEAD or left changed or untracked paths
  (`WARNING: <worktree> has N uncommitted path(s) after the run`), which the next leg
  sets aside: ask whether the runner wrote what it should only have read (an
  auto-promoted golden). A worktree the leg creates has none of the checkout's ignored setup (a
  virtualenv, a build directory, a local config), so its command reaches the box's shared copy
  as the project's notes say, never a path inside the checkout.
- **The runner.** The worktree command after `--` keeps its argv, gets closed stdin and leaves
  no background group behind. `--deadline` bounds main and control separately. The leg returns
  the runner's status unless judging a control or reporting `DISK FULL` (exit 1). Every five
  seconds and at runner exit, zero available blocks on checkout, worktree or scratch ends the
  run without hooks. Final stdout line `execution-leg: exit: <status>` confirms completion.
  Before retrying, check the box for `EXECUTION LEG UNREACHABLE <box>` (4), its name for
  `UNRESOLVED`. Use a new id only after `EXECUTION_CONCLUDED <id>
  not-launched`. Otherwise reconcile the request.
- **The backend pin.** A repository whose runner selects a GPU backend states how a command pins
  one, in `.github/fleet-leg`: OCANNL's are `pin-flag --expect-backend` and `pin-env
  OCANNL_BACKEND`. A leg that may hold the GPU (one that does not declare `--cpu`, a
  measurement's included) whose command satisfies none of the pins is refused before anything
  runs, saying which it asks for. Only argv words count: a pin inside a `sh -c` string does not,
  nor does the caller's environment, which does not travel. **The accepted runner forms**, every
  other one refused naming them:
  - the runner itself, its pin flag among its own words: `-- <runner> ... --expect-backend cuda`;
  - a leading `env` pin before any command, a shell composite included: `-- env
    OCANNL_BACKEND=cuda bash -c '...'` passes, where `-- bash -c 'OCANNL_BACKEND=cuda ...'` is
    refused;
  - a long alias list as a file the runner reads, never a `$(cat ...)` inside `sh -c`: `--file
    <local file>` and the runner word `{file}` (*The file* below);
  - a runner that reads none of the project's configuration: `--reads-no-config` (below);
  - a leg that holds no GPU: `--cpu`.

  The refusal comes after dispatch, so send its log to the coordinator before asking again. To
  reuse the request id, the coordinator verifies that nothing ran and no process remains, then
  reconciles the request to `reserved` and assigns again.

  The pin shows that a backend was named, never that the run held it: that evidence is the
  runner's own check (`--expect-backend`). A brief pins the backend on every leg, a CPU one
  included: a project default that names the CPU backend hides a missing pin on a CPU leg and
  silently takes over a GPU one, and a measurement, which cannot declare `--cpu`, is refused
  unpinned (a cc measurement on rog runs `env OCANNL_BACKEND=cc ...`).
- **A runner that reads no project configuration.** `--reads-no-config` declares exactly that
  (a standalone driver probe), so no backend is asked of it and its result is no backend's
  evidence, which the leg says on its output. It is the caller's declaration, as `--cpu` is. A
  runner that reads the project's configuration (OCANNL's `tools/test-run.sh`, a benchmark
  driver over the library) never declares it. On the worker's own box, `execution hold --request
  <id> --worktree <dir> --rev <sha> --reads-no-config -- <command>` is the same. (Not `--probe`:
  `execution slot --probe` asks about the box's slots.)
- **The file.** `--file <local file>` copies a file of the caller's box to the far box, outside
  the worktree, and each runner word that is exactly `{file}` becomes the copy's path there. It
  is how an alias list reaches a GPU box without a `sh -c` hiding the pin (OCANNL: `--file <list>
  -- env OCANNL_BACKEND=cuda tools/test-run.sh run --expect-backend cuda --targets-file '{file}'
  build`). Spell `{file}` as its own word: `--targets-file={file}` is passed as given. A
  diagnostic script shipped this way uses the box's standard tools (`grep`, not `rg`).
- **What a project adds in `.github/fleet-leg`.** Beside the pins, at most one each of the lines
  below; any other line refuses the leg. Each hook's contract is in `leg.py`'s header, under the
  name given here.
  - **The grammar floor** (`lib/ludics/grammar.py`, #936; also `.github/ship-pr-merge-build`): a
    directive newer than grammar 1 needs the file to open with `requires-grammar <N>`. An older
    caller refuses the file, so add it once every caller's `refresh` shows that `grammar=<n>`.
  - `slot-plan <path>` (THE SLOT PLAN): lets a correctness leg that declares neither `--cpu` nor
    `--gpu` take its slot `--cpu` when the project can tell its runs hold no GPU.
  - `run-report <path>` (THE RUN REPORT): after each run that started, the leg prints the
    project's report, the last 200 lines, between `EXECUTION LEG <box>: run report ...`
    and `end of the run report`.
  - `fail-lines <shell command>` (THE FAILING LINES): after nonzero exit, the leg copies the
    project's failing lines between `EXECUTION LEG <box>: failing lines ...` and `end of the
    failing lines`, marking truncation. Both reporting hooks get the runner's
    `FLEET_LEG_RUN_RECORD` path on the main run only.
  - `owed-record <path>` (THE OWED RECORD, THE RECEIPT POINTER): after a clean main run that
    exited 0, the project's hook may publish that run's receipt.
  - `merge-check <need> <shell command>` (`mergecheck.py`, grammar 7): `execution assign` asks it
    before reserving a run with that `needs`; its exit 1 is the worker's `EXECUTION_REFUSED`.
  - `min-free-gib <GiB>` and `run-writes-gib <GiB>` (*The free-space floor* below).

  The exit status of a report, a failing-lines command or an owed-record hook never changes the
  leg's. A slot plan that moves HEAD or leaves the worktree not clean refuses the leg. A runner
  that invokes a leg of a skills checkout from before receipt pointers unsets
  `FLEET_LEG_RECEIPT_LINK` and `FLEET_LEG_RECEIPT_DIR` first.
- **The free-space floor.** Leg and tip-run check checkout and worktree before writing.
  `FLEET_LEG_MIN_FREE_GIB` (0 disables) overrides `min-free-gib`, default 20 GiB. With
  `run-writes-gib W` (grammar 3, whole GiB), placement and both checks require max(floor, W)
  plus W per other run on that box. Free space with [`farside-close`](#the-gpu-home-box).
- **Stopping a leg.** A SIGTERM, SIGINT or SIGHUP the leg gets while it runs (`bg-run.sh stop` on
  its run, a Ctrl-C) ends the far side as well, reverts a control patch and frees the worktree.
  The stop can outlast the leg that asked for it, so read its last line, `the leg (pid <n>) has
  ended`, in the same log before reusing the worktree. What it does not reach: a leg killed with
  SIGKILL and a dropped connection, which leave the runner running (look on the box); a box
  ssh cannot reach at stop time (`EXECUTION LEG STOP UNREACHABLE` or `UNRESOLVED`, with the command
  that ends it there); and a process the runner moved out of its group.
- **What a leg that never started leaves.** Nothing to clean by hand: a later leg on that box
  sweeps a staged file once it is over an hour old and no running leg holds it.
- **The control.** `--control <patch>` (a file on the caller's box) must apply before anything
  runs. After a main run that passed it is applied, the runner runs again in the same slot and
  must fail, and the patch is reverted. The leg exits 0 when the control failed, 1 with `CONTROL
  PASSED` when it did not, and the control's own status when it was cut (124, 128+). A control
  gets `NO CONTROL`, exit 1, if the runner never started, returned 75 (reserved for slot
  refusal inside the runner), or the worktree was dirty or at another commit after the main
  run or the revert. A failed revert gives `CONTROL NOT REVERTED`, exit 1. A failed main run
  sets the leg's status and skips the control.

The verb names no project's runner or layout. OCANNL's is `tools/test-run.sh`, which builds as it
runs and takes the slot itself inside the leg's (the [nested slot](#exclusivity-and-the-run-time-slots)):
`-- tools/test-run.sh run <alias>`, or `-- tools/test-run.sh bisect <good> <bad> <targets...>`,
which bisects where it is invoked, so the leg is how it reaches a GPU box, and its 125 and its
abort statuses come back as they left. Any other repository passes its own
command, building first if its runner does not (`-- sh -c 'make && make check'`, `--
scripts/test.sh unit`), with `--checkout` its clone on the box. A leg longer than a tool call, which
for a native Claude worker is every leg ([which form](#exclusivity-and-the-run-time-slots)), runs
under `bg-run.sh spawn` on the caller's box and concludes with `conclude --from-bg-run <dir> --sha
<the observed_sha the leg printed>` (the caller's box is the request's agent host, where the
directory is looked for without `--box`; name `--box <that box>` when it is not): not `--observed-from <worktree>`, whose HEAD a
runner may have moved (a bisect) or a later leg may since have. Do not wrap the leg itself in an `execution slot` on the
caller's box: the slot it needs is the execution host's, which it takes there.

How the leg resolves and fetches the commit, judges the pin, runs each hook, stops and sweeps is
in `lib/ludics/fleetworker/leg.py`'s header, a named block for each part above.

## Standing iteration reservation

A worker's own targeted correctness batches on its agent host, and on its GPU home box
([below](#the-gpu-home-box)), do not each need a request. The
coordinator takes one `kind: correctness` reservation per worker at launch (`execution run`,
request id `<wave>-<issue>-<host>-iterate`, `"standing": true`, purpose naming the bounded
aliases and `-j` width, and beside the request the payload's `"checkout"`: the worker's worktree,
absolute on the execution host) and names it in the brief; the worker then runs those batches through
the project runner without asking, blocks on each inside its turn, and reports every run
directory. Measurement and one-off cross-box legs still go through a request, and so does a full
suite unless the brief's project part puts it under the standing reservation.

`"standing": true` is what exempts the record from the box's slot count: the field, not the
`-iterate` id, so a mistyped id cannot silently escape the cap. Only a correctness reservation
may carry it, and a new one must name its `checkout`. In exchange the worker wraps each batch in
the run-time lock, in its transport's [form](#exclusivity-and-the-run-time-slots); the
foreground one, which a native Claude worker takes with `--bg <parent>`:

```
fleet-worker.sh execution slot --wait <batch-wait> --wait-window -- tools/test-run.sh run <alias> -j 4
```

The `-j 4` is mac-studio's width. On a native GPU box, omit it for a GPU batch: an explicit `-j`
wins over the per-slot width `tools/test-run.sh` injects there. A batch that holds no GPU adds
`--cpu` before the `--`, so it does not wait for a GPU token. The bare suites of a repository
whose runner is a plain script go through the slot the same way, one batch per call.
A [measurement window](#exclusivity-and-the-run-time-slots) on the box suspends the reservation
until its measurement concludes, and `--wait-window` carries a
[leg](#a-leg-on-another-box) through it, and a batch on the box through a short one.

The reservation is concluded once, at hand-back: for a task whose PR merged, by `fleet-worker.sh board
close` ([native-workers.md](native-workers.md#close-out-and-bounded-smoke)), and otherwise in the
standing form, which only a `"standing": true` request takes:

```
fleet-worker.sh execution conclude --standing-handback --request <id> --observed-from <the worker's worktree> \
  --evidence <the hand-back's words> [--from-run <the last batch's run dir>] [--verdict pass|fail|timeout|cancelled]
```

- `--observed-from` must be the checkout the reservation names. Any request may name a
  `checkout`, and every `--observed-from` form then refuses a path that is not it, lexically,
  naming the recorded one. A record that names none is concluded with `--observed-from
  unchecked` in its evidence.
- `observed_sha` is that checkout's HEAD, read on the execution host and checked on GitHub like
  any conclusion's, so conclude after the push. It is never a SHA copied from the report, and it
  is bound neither to `requested_revision` nor to the `resolved_revision` of a standing
  `head-of:` request, which records only the base its launch resolved.
- With `--from-run` the verdict is the record's exit, and what plain `conclude --from-run`
  refuses the record for goes into the evidence instead: a nonempty `dirty`, a launch `head`
  that is not `observed_sha`, a recorded worktree that is gone. An unfinished run or a malformed
  record is still refused.
- Without a run the verdict is `--verdict`, the hand-back's own, with no default; beside
  `--from-run` it must agree.

The checkout rule and its boundary are `lib/ludics/fleetworker/registry.py`'s and
`execution.py`'s THE CHECKOUT.

### The GPU home box

By default the coordinator takes a second standing reservation at launch, beside the agent-host
one, its `checkout` the far-side worktree, on the task's GPU box whenever the plan homes the task
there or names a GPU iteration leg for it: one per such box, request id
`<wave>-<issue>-<box>-iterate`, the agent host still the worker's. Read the `REFRESH` line its
`execution run` prints before the brief goes out, as for any assignment. What the plan does not
settle:

- A change to code that every GPU backend emits or runs takes one on every GPU box the roster
  has up, whatever the plan's legs say, so read the issue for that as well as the plan. Codegen
  is such code: it reaches every staged or hand-built kernel, not only the tests that pin
  emitted text (OCANNL's `.github/wave-brief.md` and its *Codegen text inventory* notes name
  those tests).
- A GPU box that IS the agent host (a CLI worker resident there) takes no second one: its
  agent-host reservation already has that id and covers the batches, run locally.
- A measurement there, and a one-off leg on a box the plan names no iteration for, still go
  through a request.

The brief names the reservation id, the box's clone, a far-side worktree that is the worker's
(a linked worktree of that clone, with the worker its one writer), and the batch's form, an
[`execution leg`](#a-leg-on-another-box) run from the agent host at the pushed SHA under test:

```
fleet-worker.sh execution leg --request <wave>-<issue>-<box>-iterate --rev <sha> \
  --checkout <the box's clone> --worktree <far-side worktree> --wait 3600 --wait-window -- <runner>
```

A standing record carries no per-batch revision, so the `<sha>` in the command is what binds a
batch to the code it judged; the leg prints it as `observed_sha`, and the worker reports it with
the run. A GPU batch passes no `-j` (above), so the box's GPU tokens (rog-nv-linux: 2, tuf-amd-linux: 3) still
bound it however many standing records the box holds. Whether the leg is detached under
`bg-run.sh spawn` on the agent host is the caller's
[form](#exclusivity-and-the-run-time-slots): a native Claude worker's every leg is.

Each standing reservation is concluded at hand-back from its own box's last batch, with
`--observed-from <the far-side checkout>`: its runner record in the
[standing form](#standing-iteration-reservation), or the leg's `bg-run.sh` directory with `--from-bg-run`
(looked for on the agent host too; `--box <box>` when that or the execution host does not answer).
A leg no batch ran under has no far-side worktree to read, and its hand-back concludes it
`not-launched` by itself (`execution.py`'s THE UNUSED LEG). A conclusion that reads a checkout
which is not clean (a golden promoted there on hardware) says so in an `OBSERVED-FROM WARNING`
line and still concludes: resume the worker to commit or revert it before the removal discards
it.

The removal is `fleet-worker.sh farside-close <wave> [--task <task>]... [--regenerable <dir>]...
[--remote <name>] [--dry-run]`, with the lease (a dry run needs none), once the conclusions have
landed. It reads the rows' `placements` and nothing else: `wave launch` and `execution
assign` write them, and for work launched outside these verbs the coordinator records its
checkouts as the row's `placements` before close-out. For a task whose PR `board close` verifies merged, `board
close` runs `farside-close <wave> --task <task>` right after closing the row (any refusal
becomes a `NOTE`, never failing the close); close-out's `farside-close <wave>` sweeps whatever
stayed, and a past wave's debris goes the same way, once its words are on a board.

It prints one verdict line per word and re-runs safely. A `KEPT` line carries its reason, for
you to act on; `TRIMMED` is a worktree whose HEAD no concluded observation and no branch of the
remote proves, which loses its regenerable directories and stays. Ignored directories go only
when the project's `.github/fleet-regenerable` or `--regenerable` names them (`_build`, or
`**/log_files` at any depth, quoted against the shell). The gates, that grammar, the exits and
the recovery are the header of `lib/ludics/fleetworker/farsideclose.py`.

## Native handoffs

A Claude Code native worker cannot wait for a message mid-turn, so its handoff is turn-shaped:
the `EXECUTION_REQUEST` block ending a turn, `EXECUTION_ASSIGNED <id>` on resume by agent ID,
and one `EXECUTION_RESULT {json}` line ending the result turn, which `conclude --from-run`
consumes; the formats and the coordinator's side are in
[native-claude.md](native-claude.md#worker-channel). A Codex native worker keeps its turn open
and messages instead ([native-codex.md](native-codex.md#worker-channel)).

## CLI reservation handoff

A detached CLI worker has no message channel to the coordinator, so its handoff is a Claude
native worker's: before fleet tests or experiments it ends its
turn with the `EXECUTION_REQUEST` ... `END_EXECUTION_REQUEST` block of the
[Claude worker channel](native-claude.md#worker-channel), without starting that execution, and it ends the
result turn with one `EXECUTION_RESULT {json}` line. There are no request or result files.

The coordinator observes the tracked `attach` exit, reads the turn's final message with
`fleet-worker.sh log <agent-box> <worker> --last-result`, which prints it whole, and confirms
through `status` that the turn has ended: a Claude worker `IDLE`, a Codex exec exited.
Queue the request until the execution host is available. Then save the turn's final message to
a file and run `fleet-worker.sh execution assign <base.json> <message file> --wake --wave <wave.json> --message <file>
--unstick <agent-box> <worker>`, its base naming `transport: "cli"` and the actual `agent_host`
([native-claude.md](native-claude.md#worker-channel), step 3, says what it reads). It reserves
and dispatches each block; when some step exited 0, it writes `EXECUTION_ASSIGNED <request_id>` for
each assigned block to the `--message` file and sends it with `unstick`. A turn `merge-check`
refuses gets `EXECUTION_REFUSED` so (exit 0): no retry.
On `ASSIGN ASLEEP` (exit 1, nothing reserved), follow the box's diagnostic and repeat the call.
A `checkout` naming the shared clone is refused (exit 5), naming the worktree to use.
Start a new tracked `attach` waiter and record the unstick/runner evidence on the board.

Dispatch before the unstick is a point-in-time gate, as before an ssh runner call.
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
reservation is not reconciled (the window owns its state until then), though it may be concluded.

A halt of scope `launches` refuses no run. Any other refuses ordinary reservations and dispatch, and
new work only: records dispatched before it keep their slot batches and legs. A wave's own halt (`halt`) refuses that wave's; the
fleet-wide one (`halt --fleet`) refuses every wave's, and is the one read unless
only the wave's refuses runs. Repeating `halt` keeps it the same halt, after adoption too; only a
resume and a new halt make another. Under `launches`, requests from `wave prep --triage`'s
files are the triage's only when standing, and loop and owed runs name no halt. Under `all`, a halt admits
three kinds of record:

- **The triage owner's.** The named regression-triage owner's reservations may carry a nonempty
  `triage_reason` only while a halt is active, and their dispatch is allowed during it. A triage reservation is bound to that halt and cannot dispatch after it ends or
  during a later halt; its box stays reserved until reconciled. One owner holds the halt's
  triage, on several boxes: a payload carries `"triage_boxes": ["<box>", ...]` beside the
  request, as it carries `checkout` - the canonical boxes the red reproduces on, the record's
  own execution host among them, its owner's agent host too when it iterates there. A request
  without the list is a triage of its own box alone. The first record fixes the owner (`worker`)
  and the box list, and a request that names another worker, another set of boxes or a box the
  triage already holds a record on is refused (not the owner's window, which suspends its
  standing record there). Reserve one record per box (the owner's legs run
  under them, `execution leg --request <that box's id>`); when one box is refused after another
  was admitted, keep the first and retry the second, never roll it back. To change the list,
  conclude the triage's records: once none is outstanding, the next triage request founds a new
  one. The registry does not check that the owner is the board's named triage worker: hold it
  to that. `wave prep --triage
  "<reason>" [--triage-boxes <box,...>]` appoints the owner: it writes the triple, with the halt's
  id as `triage_halt`, into the task's payloads and assign base (the witness's too), and the
  reason and id into its launch record. Each reservation from them is that halt's triage while it
  stands, an ordinary one once no halt stands, refused under another halt unless owed (registry.py's
  THE APPOINTED TRIAGE). `--triage-boxes` names every further box its legs or witness will use.
- **The coordinator's own loop run.** A reservation `execution tip-run` makes is admitted, its
  dispatch evidence naming the halt and quoting its reason, and it is no member of the triage.
  So a loop's run at the tip, or its flake rerun at the red SHA (for the cc loop a targeted
  `tip-run` whose request carries no `"integration": true`), runs under the halt
  ([integration-loop.md](integration-loop.md#on-a-red-at-the-tip), *On a red at the tip*, steps 1
  and 4).
- **An open PR's owed run.** `execution assign --owed <request_id>` admits the correctness run a
  PR in review owes, a triage owner's too (`owed_halt` names the halt). Others are refused before
  any wake.

`lease.py` and `registry.py` hold the rules.

For live validation reserve one box, run one existing bounded verification command at a recorded
SHA, retain the actual handle/log/verdict and conclude. Lack of hardware access remains a
validation gate, not evidence of success. The bounded two-worker transport smoke is in
[native-workers.md](native-workers.md#close-out-and-bounded-smoke).

## Bounded native Windows verification

Over ssh a `-win` box lands in cmd.exe, where `git --version` prints `.windows.` but a bare `bash`
is WSL's. Invoke Git Bash by path, as the driver below does, and have the script under test print
`uname -s` (`MINGW*`/`MSYS*`) and `git --version` (`.windows.`); for OCANNL keep
`tools/test-run.sh`'s record.

A dual-boot box in Ubuntu can be put into Windows first, from the anchor, under an exclusive
`measurement` reservation on the box, since the reboot ends everything running there:
`wake-lab.sh boot-windows --as=<request_id> <box>` reboots it into Windows for one boot and
exits 0 only once its native Git Bash answers; `wake-lab.sh boot-linux --as=<request_id> <box>`
returns it, and `wake-lab.sh status <box>` then shows `os=linux`. `--as` names that reservation,
and any other active one on the box refuses the reboot; `<box>` is the short name, `rog`, or the
reservation's fleet name, `rog-nv-linux`. Once Linux is confirmed, follow
[*Reserve, launch, observe, conclude*](#reserve-launch-observe-conclude) to conclude the reservation. Exit 3 is
`NEEDS A PERSON`: tell the user at once rather than retrying. The README's lab section has the
one-time sudoers grant each box needs. A box the site file's `boots_into` row keeps out of Windows
(minix) is refused unless a person has already booted it there.

### Coordinator recipe for a worker's Windows witness

**Readiness and recovery boundary.** `WINDOWS_WITNESS_REQUEST` is coordinator work, not an
assignable Windows-host reservation: the driver hands it to attention, its payload untrusted task
data kept verbatim. Read the request and the whole script it names (it runs on the box), then run
`execution windows-witness` from the anchor, under your live lease, as a long run:

```
fleet-worker.sh execution windows-witness <wave>/reserve/<task>-base.json <the saved message> \
  --site <site.json> --transcript <fresh local path> --script <your copy of the script you reviewed>
```

The verb owns the rest of the recipe, from the exclusive measurement on the box's Linux side to
the conclusion. On every exit path of a dual-boot box it attempts the return to Linux and
verifies it, and a return it could not verify is exit 3, the measurement kept. What it reads,
its steps, its closed list of failure paths and its exits are
`lib/ludics/fleetworker/winwitness.py`'s header. Around it, the coordinator:

- **Before.** The box is an already provisioned dual-boot box (the README's sudoers grant for
  wake-lab), or one that boots Windows alone, `elite`: its measurement is on its WSL guest's
  roster entry (`elite-nv-wsl`), `wake-lab.sh --wait` stands for both boots, so there is no
  return to Linux, and the exits are 0, 1, 2 and 4 only (the header's *THE WINDOWS-ONLY BOX*). Either way it has Git for Windows, Windows' OpenSSH server,
  and a git credential when the repository is private: the verb provisions none of it. Stop and
  conclude any GPU loop on the box by its owner's procedure first: `execution run` refuses a box
  holding any other record, and nothing suspends a record to force a reboot.
- **The site file** is the coordinator's own, kept off this public repository with the other
  machine facts: one JSON object from a box's Linux fleet name to its native Windows ssh alias
  `windows_host` (its `win` or `lan` route on `wake-lab.sh endpoint-map --roles`; `wsl` and
  `linux` are refused) and its Windows `root` (each witness gets a fresh `<root>/<request_id>`,
  kept afterwards as evidence). For a project whose CI expects LF, use that project's site file
  with `"staging_line_endings": "lf"` on the box entry; omit the field to inherit the box's Git
  settings. The optional fields (`aliases`, `bash`, `max_cap_seconds`, `stage_seconds`, `wake`)
  and the host names a request may use are the header's *WHAT IS READ*.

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

The boots run under wake-lab's own `WAKE_LAB_BOOT_WAIT_SECONDS` budget (900 seconds by
default), not an outer timeout: keep its bounded ssh/boot defaults, and do not override them to
an unbounded wait. No userspace process can recover after a SIGKILL, coordinator power loss or
an unreachable boot controller: retain the measurement, run `boot-linux --as=<id>` when control
returns, prove Linux reachable, then reconcile. Never release a box whose return could not be
proved.

**The driver by hand.** `issue-wave/scripts/windows-driver.ps1` runs a foreground Git Bash
verifier on native Windows. `execution windows-witness` stages this checkout's copy with a
verifier of its own around the worker's script, which needs only to exit with its status. By
hand, with a fresh pair of log paths in an existing directory for every invocation:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:/tools/ludics/issue-wave/scripts/windows-driver.ps1 `
  -ScriptPath C:/work/verify.sh -LogPath C:/evidence/run-123.log `
  -ErrorPath C:/evidence/run-123.err -CapSeconds 120
```

The verifier must keep its child work in the foreground (wait for all children) and emit its
verdict as stdout's **last line**, `exit: <its status>`, after all output, then exit with that
same status; under `set -e`, capture the command's failure so the verdict is still published.
The driver returns the recorded code, 124 for a confirmed timeout cleanup, or 2 with a
`REFUSED:` line for incomplete or inconsistent evidence and for runner errors: a native exit
code never stands in for the `exit: N` record, and a null one never implies success. An
unconfirmed cleanup leaves the reservation uncertain; do not conclude it merely from wrapper
termination. The driver does not supervise detached work or replace the reservation protocol
above.

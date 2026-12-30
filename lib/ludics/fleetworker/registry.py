"""Anchor-side execution records. Invoked by fleet-worker under its coordinator lock.

This records cooperative ownership; it neither launches nor supervises processes.

How it runs (ludics-lite#403). This module is SHIPPED: fleet-worker.sh's `execution` sends its
source to the anchor, where a Python >= 3.12 runs it from stdin (`python - <argv>`), under the
anchor's lease lock. So it is self-contained -- the standard library only, nothing imported from
the `ludics` package, which the anchor's own checkout may hold at another version -- and its argv
is the contract below. It is also what the registry suite loads in process with `runpy` (patching
`os.replace` between records, so every published record is exactly one `os.replace`), and what the
package's unit tests import; `main` runs when the module is run as a program, as stdin, or by
`runpy.run_path`, and not on import.

Argv: <state root> <action> <coordinator> <lease token> <json payload> <FLEET_BOXES>
      [<FLEET_BOX_CORRECTNESS_SLOTS> [<endpoint map> [<anchor> <lab host> [--assignment-status]]]]

`--assignment-status` (ASSIGN_STATUS_ARG, the eleventh word) comes only from assign's internal
`run` and `window` calls: an AssignmentInput refusal then exits ASSIGN_ACTION_REQUIRED (5), not 1,
and THE CAPACITY REFUSAL exits ASSIGN_CAPACITY (7), not 1 (`outcome`). test-fleet-worker.sh's `execution assign` section drives it end to end (its
`as-unreservable` fixture).

The payload (ludics-lite#636): the word `-` says it is on file descriptor 3, where fleet-worker puts
it -- one line, the payload as a JSON string, read to its end and closed (`payload_word`); any other
word is the payload itself (a direct `python registry.py` call, the in-process suites). So argv
carries only the small words above, and no length of payload, which is the caller's to choose (a
hand-written `evidence`), can fail execve: one argv word is capped at 128 KiB on Linux, for the
local `bash -s` and ssh's remote command alike. The far-side framing is fleet-worker's
`transport.shipped_python`; this module reads only what its contract says, nothing else on fd 3.

Ownership per execution host (ludics-lite#157): a `measurement` assignment is exclusive -- it
refuses while anything else is outstanding on the box, and everything refuses while it is. A
`correctness` assignment shares the box with other correctness assignments up to that box's
slot count (`<box>=<n>` pairs in the slots spec; one slot for any box the spec does not name).

A correctness request may carry `"standing": true` (ludics-lite#160): a standing iteration
record is the ownership/evidence record of a worker's whole life, taken at launch and concluded
at hand-back, so it consumes no slot -- the slots are taken at run time by
`fleet-worker.sh execution slot`, around each batch. It is still outstanding for every other
purpose, so a measurement keeps the box to itself. A full box's slot-count refusal therefore says
what it counted (ludics#1706): the count first, then the records that fill the slots, then the
standing ones as a count, never as holders.

One roster entry per physical box (ludics-lite#395). Ownership is keyed by the exact
FLEET_BOXES entry, so a roster naming two aliases of one box (`rog-nv-linux` and `rog-nv-wsl`)
would admit a measurement on one beside a run on the other, and the exclusivity above -- which
`wake-lab.sh boot-windows --as=<request_id>` relies on -- would split silently. So reserve, run and
dispatch refuse such a roster, naming both entries and the box they share; reads and
evidence/conclusion stay available, as for a noncanonical outstanding host. What is one box is read
from the endpoint map argument, `wake-lab.sh endpoint-map` as fleet-worker passes it: one line per
box, the box name and then its ssh aliases. The boundary, fail-closed within it: two roster
entries are one box when the map puts both on one row (the box name counts as one of its row's
aliases), or when they differ only by case, as ssh lowercases a host name before matching its
config; a map naming one alias on two rows is refused whole. It deliberately does not read
~/.ssh/config: two `Host` stanzas pointing at one HostName outside the map are not detected. An
empty or absent map argument keeps today's behaviour (each entry is its own box, up to case);
fleet-worker passes one only when its checkout has no wake-lab.sh, and says so on stderr.
`list --host <box>` (ludics-lite#557) selects one box's records by this same rule, so an alias
(`rog`) selects its roster entry's (`rog-nv-linux`), and a name that is no roster entry's box is
refused.

ANOTHER WAVE'S RECORD (ludics#1429). Several coordinators hold leases at once, each on its own
repositories (lease.py), and all book through this one ledger. A record is its repository's wave's:
a reservation, and every later action on a record, is refused when the request's `repository` is
in the set of a live lease other than the caller's, naming that lease, so one wave cannot
reconcile, conclude or dispatch another's record by naming its id. This module opens no lease file
(ludics#1462): the leases are THE LEASE FACTS that LEASE_MUTATION read under the lock every claim
takes and handed this program on file descriptor 4 (`lease_facts`), every lease but the caller's
own (`my_lease`: FLEET_LEASE, the directory it exports) by its repositories; one that is there and
cannot be read refuses, and only nothing at all at its path is no lease, a rule applied in the
prelude alone. The
boundary: it fences the record the action names. A window still suspends every standing record on
its box, whichever wave took it, as exclusivity needs; and a direct call of this module, with no
FLEET_LEASE, is not checked.

THE LEASE TOKEN (ludics#1204). A record's `lease_token` is the token of the coordinator that took
it (or last reconciled it to reserved): `run`, `dispatch` and `rebind` compare the caller's token
with it, reading the record's own file here, after fleet-worker's LEASE_MUTATION has found that
token's lease on the anchor. No reader takes it from anything this module prints: a caller's
token is its own (`identity.my_token`). So nothing this module prints carries it (`lease_free`):
every listing form (`list`, with or without `active`, `compact` and `host`, and `wait`, which
answers with that listing) drops it, `compact` drops `history` besides, and every action's answer
drops it too (ludics#1232), a retry's included, those taken under the lease as well as
`hold-open`'s: their output lands in coordinator, bg-run and windows-witness logs other sessions read.

A coordinator's correctness request may carry `"integration": true` (ludics-lite#401): the run is
the repository's full integration suite at a merged tip, and once concluded pass or fail at an
exact `observed_sha` it is the verdict source `fleet-worker.sh gate` offers `pr-review.sh base`
for a default branch without push CI. The field is what tells it from a targeted batch, which is
a correctness run too; the gate reads no record without it. Where the repository declares integration
legs, the run is one of them, and only all of them together are that source (THE INTEGRATION LEG). It is the repository's verdict, so a
new one is admitted only for a repository in the caller's lease (ludics#1429: its repositories in
THE LEASE FACTS, the caller's lease being FLEET_LEASE; a direct call of this module, with none, is
not checked).

A measurement refuses a box a sweep lane holds (ludics-lite#445). OCANNL's sweep owns no
record here; what says a lane is running on a lab box is that box's LANE lock, the flock
`<lock dir>/<box>.lock` it takes for the length of the lane (`wake-lab.sh`'s lab lock lore). So a
`measurement` reserve, run or dispatch takes that lock SHARED and non-blocking, refuses naming the
holder's first line (e.g. `ocannl sweep <stamp> (pid ..., since ...)`) when it is held, and keeps
it until this process exits, after the record is written. The lane takes it EXCLUSIVE and reads
this registry before each unit only once it holds it, and every destroyer in wake-lab.sh takes it
EXCLUSIVE before it reads this registry too, so neither can slip between this check and the record
it guards. What it reads, and nothing else: the box is the endpoint map row naming the execution
host (the map argument above; a host on no row, or no map at all, is not a lab box and has no lane
lock), and the lock directory is THIS process's -- WAKE_LAB_LOCK_DIR, else
~/.local/state/wake-lab, the default wake-lab.sh and the sweep share. That directory is the lab's
only on the machine that runs wake-lab.sh and the sweep; anywhere else it holds no lane's lock and
every measurement would pass. So before reading it, a measurement on a lab box verifies that this
anchor is that machine, and refuses naming both when it is not (ludics-lite#454). Two facts, and
nothing else: the anchor's fleet name and the lab host's (the last two arguments, FLEET_ANCHOR and
FLEET_LAB_HOST as fleet-worker resolves them) are one name up to case, which catches an anchor
moved without the lab or a lab moved and declared; and the wake-lab site file -- WAKE_LAB_HOSTS,
else ~/.config/wake-lab/hosts.sh, what wake-lab.sh refuses to drive the lab without -- is a
readable file here, which catches a declaration naming a machine that cannot drive the lab. It
resolves no alias, reads none of the file's contents, and cannot see a sweep moved to another
box that has a site file of its own but was never declared: the declaration is that fact's only
source. Absent identity arguments refuse. WAKE_LAB_LOCK_DIR and WAKE_LAB_HOSTS are read from THIS
process's environment -- the anchor's, as its own wake-lab.sh and sweep would see them -- and never
forwarded from the coordinator's: a coordinator's path names a file on the coordinator's machine. A
custom path is set where the anchor's non-interactive ssh shell reads it. The box's HOLD
lock is not read: a hold keeps a VM alive and says nothing about who works there. A lock file that
cannot be created or opened is free, as wake-lab.sh treats it (no lane can hold what it cannot open:
the sweep fails such a lane rather than running it); one that opens but cannot be probed refuses.
Correctness reservations never read the lock.

The measurement window (ludics-lite#481). Every native worker holds a standing correctness record on
its agent host for its whole life, and a measurement is refused while anything is outstanding on its
box, so a measurement on a wave's agent host was never admitted until the coordinator concluded every
standing record there `cancelled` (a conclusion describing no run), measured, and took fresh ones
under invented ids. `window` (payload `{"box": <box>, "request": <measurement reserve.json>}`) does
it under this one lock: it refuses unless everything outstanding on the box is standing, writes the
measurement as `run` does (reserved and dispatched, `"window": true` on the record), then moves each
standing record there to state `suspended`, naming the measurement in `suspended_by` and its former
state in `suspended_from`. Concluding that measurement, whatever the verdict, first restores every
record it suspended to its former state and then writes the conclusion, so no record is ever left
suspended by a concluded measurement. A standing reservation taken while a window is open is admitted
straight into `suspended` by it (queued, not refused: the worker's launch does not wait for the
window). A suspended record takes no dispatch, record or reconcile -- the window owns its state --
but may be concluded, which is how a worker handing back mid-window ends it. A retried `window` with
the same request never dispatches twice: it suspends any standing record not yet suspended and prints
the record. There is one measurement per window, so the registry still never holds two outstanding
measurements on a box (`execution slot`'s in-hold admission, ludics-lite#480, relies on that).

The gap between windows (ludics-lite#667). A coordinator running a box's measurements back to back
concluded one window and opened the next seconds later, so a batch waiting out the first (`execution
slot --wait-window`, which re-reads this registry every 15 s) read the second and never the gap
between them, and was refused at its bound: a merge build four times, 30 minutes each. So a NEW
window's payload may carry `"gap": <seconds>` (a whole number; absent or 0 is none), and when a
measurement on its box concluded less than that long ago (its record's `updated_at`, this anchor's
clock) while a batch is waiting for the box (THE WAITERS, below), the window is not written: `run`
exits 3 with `{"gap": {"box", "after", "ago", "gap", "wait", "waiting"}}` on stdout and an
`EXECUTION WINDOW` line on stderr naming the measurement it follows and the seconds still to go (`wait`, at most
`gap`). The gap is the last of a new window's admission checks, so a window anything else refuses
(a halt, a lane lock, an open window) is refused at once. The near side (`execution window`) waits
those seconds with no lock held and asks again with the gap less what it has waited, so its whole
wait is the gap at most, a conclusion stamped ahead of this clock included, and a handover stays
two calls, the second taking up to the gap. A conclusion is stamped when it is published, after the
records it restores, so the gap is measured from the moment a reader sees the box free. The answer's
`waiting` names the waiters it is kept for. A retried window (its record exists) never waits.

THE WAITERS (ludics-lite#719). The gap first read standing records as "workers there may be
waiting", so it was paid whether or not anyone waited. A batch waiting out a measurement (`execution
slot --wait-window` on the box, `execution leg --wait-window` on its agent host) reads this registry
with `wait` instead of `list`, from the read that first finds the box held on (so no window can
come and go unseen between that read and the first heartbeat): payload `{"waiter": {"box", "id",
"command", "ttl"}}` plus `list`'s own options, lease-free like `list`, answered with the listing
`list` gives. A leg, which learns its box from that same read, names its record instead of a box
(`"request": <id>` in place of `"box"`): the waiter waits for that record's execution host, and an
unknown request records nothing. Before answering it writes
`waiters/<id>.json` under the state root -- `{box, id, command, seen, expires}`, `expires` being
`ttl` seconds (1 to 3600) from this anchor's clock -- and removes every other waiter file already
expired, then reads the executions it answers with. All of that is under the flock `waiters/.lock`,
which a window with a gap also takes before it reads the waiters and holds until it is published: so
a removal never deletes a renewal, and a heartbeat and a window cannot pass each other -- either the
window sees the heartbeat, or the listing sees the window. It writes nothing under `executions/`: a waiter owns nothing, and no lease is needed to say
one is waiting. A waiter's ttl outlasts its poll (the near side sends three polls' worth), so its
last heartbeat, the one that read the box free, stays fresh while it takes its slot. A new window's
gap is kept when a waiter on its box (the one-box rule above) has not expired. Fail-closed toward
the gap: a waiter file that does not parse counts as a waiter on every box. A waiter that no longer
needs the gap -- it holds its slot, it was refused, or it found nothing to wait for -- sends `wait`
with `{"waiter": {"id", "done": true}}`, which removes its file (best effort: one that is not sent
expires). The boundary: a waiter
the gap sees is a batch that read this registry while waiting; a batch queued for a free SLOT reads
no registry (the box-local `waiting.<pid>` record is its trace, which `slot --holders` lists, and a
window's drain takes slots as they free), and a box whose fleet-worker predates #719 waits with
`list`, unseen, so its batches get no gap.

THE WINDOW'S DEADLINE (ludics#1193). A window's positive whole `deadline` (at most a week)
is its budget from the hold opening after the drain, including setup and conclusion. Stored
`deadline_at` remains created_at + deadline, preserving the parent's ledger invariant; older
callers keep their original assignment-based bound and can still read and conclude every record.
New records also keep `hold_opened_at` (null while pending) and `hold_deadline_at` (initially
created_at + WINDOW_START_WAIT + deadline). The internal lease-free `hold-open` action reads only
{request_id, execution_host, evidence}, requires an outstanding dispatched window on that host,
and stamps hold_opened_at once on the anchor's clock, setting hold_deadline_at to that time + deadline.
Retries, nested holds and historical records without these fields never move their bound.
THE HOLD'S DEADLINE (ludics#1755). `hold-open` may also carry `deadline`, the hold's own `--deadline`,
and `release` a measurement leg's (its runs' bounds together): before the window's first opening it
RAISES the recorded `deadline` (or gives one to a window opened without), never lowers it, since the
budget also covers setup and conclusion. The three times above are recomputed from it, so every
invariant holds, and `asked_deadline` keeps what the window was opened with (null for none), which is
what a retried `window` must name. `hold-open` is published just before the runner starts, so it also
moves the record from `launching` to `running`, with or without a deadline, on any box. The boundary:
only a window's record carries any of this; a measurement dispatched by `run` keeps its state and has
no deadline. A hold whose registry read failed at its start publishes nothing (slot.py, THE REQUEST KIND).
A window opened by hand with no deadline gets its first one from the first hold or leg that names one,
a later one included, since no bound moves. `execution assign` opens no such window. A batch already
waiting behind a window follows its raises until it opens, and a first deadline given to one that had
none (slot.py's THE WINDOW WAIT; ludics#1715).
This version's listing (`list`, `wait`) projects the effective hold deadline as deadline_at and
adds deadline_left, rounded up by the anchor's clock; these listing fields are never persisted.
A bare waiter follows only its original pending records' raises and first openings. At their
provisional cutoff it makes a bounded final check, renewed only by one of those, for at most 15s plus
5s of pipe drainage; a late free-box response alone cannot admit a batch. Explicit wait bounds
remain exact. Publication failure refuses a known window's hold before its command runs; no
deadline is inferred from local clocks, slot files, process output or arbitrary evidence text.
The deadline bounds waiters only: it does not conclude a record or release any lock.

THE RELEASE (ludics#1530). A leg sends its far shell the body that can take the worktree lock or run
the runner only after that shell has acknowledged its start (leg.py's THE ACKNOWLEDGEMENT) and this
registry has released it: the internal lease-free `release` action, as `hold-open` is, reads only
{request_id, execution_host, evidence}, an optional `deadline` (THE HOLD'S DEADLINE) and a window's
optional `leg_attempt` (THE LEG'S END), refuses a record that
is concluded, reserved or another host's, and stamps `released_at` once on the anchor's clock (no history event: a standing record's
many legs add nothing). Its other half is a conclusion payload's `unreached_leg: true` (only beside
`not-launched`, never copied to the record; `execution conclude --unreached-leg`): it is refused,
under the same lock, unless `unreached_refusal` passes -- the record `launching`, not standing,
not a coordinator request (`transport: coordinator`, or a tip-run's mark: tip-run and
windows-witness run their command with no leg), holding no `observed_sha`, `handle`,
`remote_checkout` or `log`, no opened measurement hold (`hold_opened_at`), and never released; the
payload itself carries nothing but request_id, verdict, log and evidence beside its mark. So a release and that conclusion exclude each other for the
whole request, whichever leg, box or retry asks. The boundary: only a leg releases. A leg whose code
predates this sends its body unreleased and marks nothing; the receipt that conclusion requires
(execution.py's THE UNREACHED LEG) keeps such a leg's own report out, and a box still serving that
code is refreshed at close-out. A run started on the execution host itself, with no leg (an
`execution slot`, or an `execution hold` that opens no window), marks nothing either. A plain
`not-launched` is not checked. A second mark, `never_started: true` (`execution conclude <id>
--never-started`, ludics#1752), is held to the same clauses under the same lock, but for one: the record
may also be `reserved`, never dispatched. It rests on no leg's receipt, so it is the coordinator's word
that nothing ran, refused wherever the record shows otherwise.

THE LEG'S END (ludics#1637). A window leg's release carries a fresh leg_attempt, independent of
its private status token. A hold-open from the leg names that attempt too (FLEET_WINDOW_LEG),
since the worktree wait can reverse release order. Only a lease-free leg-end matching the latest
release or opening on that host can stamp leg_ended_at. The stamp is advisory, never a verdict
or history event. A later release or opening supersedes it. Older shipped writers may leave it
stale. Listings alone project leg_ended_ago in whole seconds on the anchor clock for wave drive.
Like release, this uses publish under the snapshot lock in the trusted registry directory.
Only existing regular JSON records are supported. Missing records are refused. Symlinks, FIFOs,
devices, descriptor paths and other special files are outside the registry contract. No new
destination is accepted from the leg.

THE SNAPSHOT (ludics-lite#711). A window's opening publishes the measurement and then suspends the
box's standing records, and its conclusion restores them and then concludes it: several files, one
`os.replace` each (the order above covers a crash). A reader between two of them, or one whose own
read of the files a write overtook, saw the window open beside records not suspended, or concluded
beside records still suspended. So every action takes the flock `executions.lock` under the state
root -- `list` and `wait` SHARED, every other action EXCLUSIVE -- from before it reads the records
until `run` returns; a listing is then the ledger between two whole actions. What it covers, and
nothing else: writers and readers that ship this module with the lock. A copy that predates it (a
caller whose checkout lags) writes unlocked, so a torn read stays possible until every caller's
checkout carries it, and `execution leg`'s re-read tolerance stays. The lock order, fail-closed: the
lease lock (fleet-worker's mkdir lock, taken by the shell before this program starts), then
`executions.lock`, then `waiters/.lock`, then a lane lock (never waited for); `wait` takes the
snapshot before its heartbeat's `waiters/.lock`, as a window with a gap does, so the two never
cross. Nothing an action says is written while it holds either (`run` buffers it, and releases both
first), so a caller that stops reading stalls only its own action; a lane lock is still held to
the process's exit, as above. The wait for it is bounded (`LOCK_WAIT`, polled): past it the action is refused, the
registry busy, rather than a reader hanging behind a wedged writer. The anchor is POSIX: this
module already flocks, and no anchor runs under Git Bash.

A request that follows a branch (ludics-lite#558): `"requested_revision": "head-of:<branch>"` names
no commit at request time, so a request queued behind a halt or a busy box cannot go stale (three
SHA-keyed requests of the 2026-10-05 wave did, one twice). The branch is resolved when the work is
ASSIGNED: the dispatch step (`run`, `window`, `dispatch`) must carry `resolved_revision`, the exact
commit the near side read off GitHub a moment before, and the record keeps it as a top-level field
(and in that dispatch's history entry) through to its conclusion. The grammar, fail-closed: the
whole revision is `head-of:` and one branch name of `[A-Za-z0-9._/-]`, not starting with `-`, with
no `..`, and every `/`-separated component nonempty, not starting with `.` and not ending in `.` or
`.lock` (git-check-ref-format's rules within that alphabet); anything else starting `head-of:` is
refused at reserve. Any other revision is the free text it always was, and a dispatch
carrying `resolved_revision` for one is refused, as is a head-of dispatch without it. A reconcile to
`reserved` and a later dispatch resolve again: each dispatch records the commit it assigned. A
head-of record never dispatched names no commit, so reconcile refuses to make it `running` or
`uncertain`; and once resolved, an `observed_sha` that any later payload names must be that commit
(a non-standing record's: THE BINDING, below).

THE BINDING (ludics-lite#634): the one commit a record's evidence may name, `bound_commit`. Fail-closed
on what binds, and nothing else: a record's `resolved_revision` (above), else -- for a request
WITHOUT `"standing": true` -- a `requested_revision` that is, whole, one exact object ID (40 or 64
lowercase hex, as `observed_sha` is spelled). Every other revision is free text (`<sha> plus working
diff`, a ref, prose, a SHA with surrounding blanks) and binds nothing. A standing record binds
nothing at all, a resolution included: it covers a worker's whole life, each batch at the commit it
then has, and is concluded at the worker's final head (ludics#703: a standing `head-of:main` record
refused its own hand-back, bound to the commit main was at launch); its `resolved_revision` still
records the commit its dispatch assigned, the base the worker started from, binding nothing.
For a bound record, a `dispatch`, `record`, `reconcile` or `conclude` whose `observed_sha` is
another commit is refused naming the bound one; so is a conclusion naming none (other than
`not-launched`) when the observed_sha it would inherit is another commit (one recorded before this
check). The escape for a deliberate re-pin is a new request id, which the refusal states. A
concluded record answers its identical retry before this check, so a record concluded before it
existed keeps its retries. `execution leg` reads the same function, so it refuses to run what the
registry would refuse to record.

THE REBIND (ludics#829): a worker that rebased after its request was bound holds a head the binding
refuses (wave-20261102: reserved b36a8d66, ran at fbfcc24f, and conclude refused either SHA). The
coordinator that holds the record's lease confirms the new head with `rebind`, payload
`{"request_id", "evidence", "rebound_revision": <exact object ID>}`, the evidence saying why; the
record keeps its state, and its binding becomes that commit: for a head-of record its
`resolved_revision` (as an assignment's; a later dispatch resolves again), for any other its
`rebound_revision`, a top-level field, so a registry copy from before this ignores it -- and,
binding the old commit still, refuses what the new one names: fail-closed. Refused: a record that
binds nothing (standing, free text: it runs at any commit), a concluded or suspended one, another
coordinator's lease, and a record holding an `observed_sha` at another commit than the new one (its
evidence is about the commit it ran: conclude it there, and reserve the new head under a new
request id). The same commit again is answered with the record as it stands, nothing written, so a
retry is harmless. What it does not check: that the new commit is the old one rebased (no rule
tells a rebase from another commit; the coordinator's confirmation is the check) -- the near side
checks only that GitHub has it in the request's repository, as every revision a payload names.

THE CHECKOUT (ludics-lite#731): the one checkout a record's `--observed-from` conclusion may read,
`checkout`, an absolute path on the execution host (POSIX, or a drive letter). A reserve, run or
window payload may carry it BESIDE the request -- removed from the request, as `run` removes
`evidence` -- and the record keeps it as a top-level field, fixed for the record's life (in its
reserve history event too). It is never a request field: every caller ships its own copy of this
module and validates the whole ledger with it, and a copy from before THE STORED REQUEST refuses a
request field it does not know, which would refuse every record to every box whose checkout lags,
while it ignores a top-level field. A NEW standing request must carry it (a standing record is concluded at its
worker's hand-back with `--observed-from`, and on 2026-10-18 one was concluded off another worker's
worktree); any other request may. A NEW record's checkout has no `..` component (`dotted`): behind a
symlink one names two places, and `execution leg` refuses it, so the mistake is refused before the
record is made. A record that already has one is still read, retried and concluded.
A retried reserve or run names the same checkout, or none if the record has none, or is refused. `remote_checkout` is not it: that is the evidence's own field, which
any record, reconcile or conclude payload rewrites. What reads it is fleet-worker's near side
(`execution.observed_sha_of`, and `execution leg`, whose `--worktree` must be it: ludics-lite#749);
this module only records it.

THE MEASUREMENT'S INPUTS (ludics#1695). A measurement's reserve, run or window payload may carry,
beside the request as THE CHECKOUT is, `inputs`: the repository paths whose change on the base would
make the measurement describe a tree that is no longer the base (`inputs_ok`'s grammar: a JSON list
of 1 to 64 distinct patterns, each matched whole against a repository-relative path by
`fnmatch.fnmatchcase`, `*` crossing `/`, a trailing `/` naming every path below that directory; no
leading `/`, no `..` component, no control character). With it may ride `owner_branch`, the branch
of the PR the measuring task itself ships (`execution assign` copies it from the base's `branch`):
that one PR is the measurement's own. Both are refused on a correctness request, `owner_branch`
without `inputs`, and both are fixed for the record's life, a retry naming others refused. What
reads them is `pr-review.sh merge` (prreview/measurement.py): the owner's PR alone
may change them while active, and after a pass until the owner merges or closes (ludics#1741).
`measured_branch` (ludics#2379), beside `owner_branch` or refused, is the task's other branch when the
measured commit is on that one (assign.py's THE MEASURED BRANCH): a PR from it is the measurement's own
too, and is the one a pass waits for. It is fixed when the record is taken, and a retry's is not read
rather than refused: it is a fact about a checkout, which may have moved between the two calls. A record
without it is read as before it existed, and a copy or a gate from before it ignores it on a stored record.
`settings_only`, `true` beside `inputs` or absent, is the request's word that the measurement only
chooses a setting, so the gate stops protecting its inputs when it concludes, whatever the verdict
(ludics#1923); like them it is refused without `inputs` and fixed for the record's life. A gate from
before it ignores it, and holds longer.
The merge gate's internal list option `inputs: true` includes concluded declarations in an active
listing. The gate decides which still hold. THE MERGE LISTING (ludics#1964): under that option a
non-concluded record also shows two facts derived here and never stored, which merge cannot derive on
Git Bash or without this root: `bound_revision`, its `bound_commit`, when it has one; and, on a
record with a `halt_identity`, `halt_stands`, whether a halt of that generation (the fleet-wide one
or any wave's) stands at the listing. A marker that cannot be read stands for no halt. A copy from before this field refuses a payload carrying it (it
copies an unknown payload key into the request and validates it as new) and ignores it on a
stored record, as every copy ignores a top-level field.

THE STORED REQUEST (ludics#806). The request-field allowlist (REQUEST_FIELDS, OPTIONAL_FIELDS) is
strict on a NEW request only: a reserve, run or window payload, retries included, and so `execution
tip-run`, which reserves through `run`. A field it does not name is refused there. A STORED record's
request is read open: a field this copy does not know is kept as written and ignored, so a ledger
that a newer copy wrote still lists, dispatches, records and concludes under an older one. The
fields this copy does know are validated as before, stored or new. The boundary: this tolerates a
field's presence, never its meaning. A copy acts on a stored record as if the field it does not
know were absent, so a request field whose absence would make an older copy act wrongly (admit past
a cap, bind another commit) needs its own rollout, not this tolerance. A retry is compared whole,
so a copy that cannot send the field answers a record holding it as a different assignment. Every
copy shipped before this one still refuses the whole ledger over an unknown request field, so the
fields beside the request (THE CHECKOUT, THE HALT'S TRIAGE's list) stay there, and a new request
field is safe to write only once every box's checkout carries this tolerance.

A request's `issue` is optional (ludics-lite#664): the one issue the work is for, spelled exactly
`owner/name#N` -- `fleet-worker.sh prs --wave` reads it as one -- or absent, for work with no issue of
its own (a post-wave task, an integration run), whose label goes in `purpose`. A placeholder that
names no issue (`owner/name#post-1`, `<repo> integration`) is refused when a request is NEW (reserve,
run, window). The ledger keeps the free-text spellings recorded before, and a retry of such a request
still answers with its record: what a record holds is validated only as a nonempty string.

WHAT A HALT ADMITS. A halt has a scope (lease.py, THE HALT'S SCOPE), and the one that stops the caller
is the wider of the fleet-wide HALT marker under the state root and the HALT of the caller's own lease,
the fleet-wide one on a tie. Under a `launches` halt every reservation and dispatch is admitted as with
no halt, marks and evidence included; only THE HALT'S TRIAGE, THE APPOINTED TRIAGE and THE CREDIT read
that it stands, and no refusal below but theirs applies. While an `all` halt stops the caller, a new
reservation (reserve, run, window) and a dispatch are admitted for these four alone, each defined in its section below: THE HALT'S TRIAGE, THE
LOOP RUN UNDER A HALT, THE SLOT RESERVATION and THE OWED RUN. Every other request is ordinary,
whoever makes it, and refused as AssignmentInput, since no retry admits it while the halt stands;
a new one before its box is looked at. The refusal names THE OWED RUN's route where it has one. Every
other check (lease, cap, measurement exclusivity, a window's suspension) applies to the four as to any.
`halted` asks this rule alone, ahead of the reservations (ludics#2038: `execution assign`, before it
probes or wakes a box), under the caller's lease as they are: `{"requests": [<a run or window
reservation>, ...]}` answers `{"<request id>": "<the refusal>", ...}` for those the standing halt
refuses and writes nothing. It is what `run` and `window` apply, by the same functions and in their
order: a request id they would not take, and a retry of a `reserved` record they would not dispatch
(another assignment, an adopted one), are refused as that, halt or none, since no `--owed` admits
them; then such a retry is judged as its dispatch. The boundary: it says nothing
of a check that is not this one, THE HALT'S TRIAGE's owner, boxes and one record per box included (they
end with its records, not with the halt), and a request the ledger holds past `reserved` is not judged.

THE HALT'S TRIAGE (ludics-lite#796). A new reservation under a halt, of either scope, whose request
carries `triage_reason` is a triage one, and
the record keeps the halt's generation as `halt_identity`; a dispatch of a triage record from
another or an ended halt is refused. The halt's TRIAGE is every record not concluded whose
`halt_identity` is the current generation. One owner holds it, on several boxes: a payload may
carry `"triage_boxes": [<box>, ...]` BESIDE the request (as THE CHECKOUT is, and for its reason:
a copy of this module from before THE STORED REQUEST refuses a request field it does not know, and
would refuse the whole ledger), only with `triage_reason` -- a nonempty list of distinct canonical FLEET_BOXES entries
naming the request's own execution host -- and the record keeps it as a top-level field, fixed for
the record's life (a retry names the same list or is refused). A record without one is a triage of
its own host alone (every triage record before #796). With the triage empty, a triage request
founds it. Otherwise it is admitted only when it names the triage's one `worker`, the same SET of
boxes as every record in the triage (the list is fixed by the triage's first record for as long as
any of its records is outstanding), and a host no record of the triage is outstanding on: one
triage record per box, save that the owner's measurement window (`window`) is admitted beside its
standing records on its box, which the window suspends (ludics#1551); a non-standing record there
still refuses it, and the window, a member itself, holds the box until it concludes and restores
them. Every other request is refused, naming the owner, the boxes and the records.
The boundary, and nothing else: it holds one owner (the exact `worker` string) per halt generation,
one record per box (and the window above), and boxes drawn from the coordinator's own list. It does not verify that the red
reproduces on those boxes (the coordinator's statement), that `worker` is the board's triage worker,
or anything about records dispatched before the halt: the halt refuses new reservations and
dispatch, never running work, so their slot batches and legs go on (`execution leg` reads no
halt). Once every record of the triage is concluded, the next triage request founds a new one; a
later halt's triage ignores this one's records (another generation), which stay outstanding until
concluded like any record.

THE APPOINTED TRIAGE (ludics#1476). A triage owner is appointed once, by `wave prep --triage`
(waveprep.py), under the halt standing then, and its reservations come from prep's files: every
standing payload, the assign base (assign.py, winwitness.py) and `wave launch`'s. Each carries
`triage_reason` in the request and, BESIDE it (as THE CHECKOUT is, and for its reason),
`triage_boxes` and `"triage_halt": "<generation>"`, the halt the owner was appointed under. The
mark's shape, checked on every new reservation: a nonempty string, only beside a request carrying
`triage_reason`. It is resolved here, at the reservation, against the halt that stops the caller
now: a halt of that generation keeps the request a triage request, held to THE HALT'S TRIAGE
unchanged, but under a `launches` halt only a standing one, whose record marks the owner (merge reads
it: prreview/assignedrun.py) -- the owner's other requests are ordinary there, or it alone would be held
to one record per box; no halt drops `triage_reason` and `triage_boxes`, so the request is an ordinary one (the
owner's work goes on after `resume-launches`, which a bare `triage_reason` refuses), and so does another
halt of scope `launches`; any other `all` halt,
a fleet-wide one over the wave's included, refuses it, naming both generations. A retry follows its
record: the request keeps its triage only when the record's does, and a record of another
generation refuses it. THE OWED RUN's mark on a new reservation drops the triage as no halt does, whichever
halt stands. Nothing of the mark is stored: the record holds THE HALT'S TRIAGE's shapes or
an ordinary record's. The boundary: the mark binds an appointment to its halt; it does not verify
that the reason names the red or that the worker is the board's (the board row is the record, not
this check's input), and a `triage_reason` without the mark keeps THE HALT'S TRIAGE's own rules.

THE LOOP RUN UNDER A HALT (ludics#1044). A coordinator's integration-loop run is the verdict a halt
waits for (issue-wave's references/integration-loop.md: the halt is lifted once the loop's run at
a tip holding the fix-forward is green), so a halt that refused it could never be lifted on
evidence. `execution
tip-run` marks the `execution run` payload it sends with `"tip_run": true` BESIDE the request (as
THE CHECKOUT is, and for its reason), and the record keeps it as a top-level `tip_run`, fixed for
the record's life (a retry carries the same mark or is refused). The mark's shape, checked on every
new reservation whether or not a halt stands: exactly `true`, only on `run` (tip-run's own verb;
`reserve` and `window` refuse it), and only beside a non-standing `correctness` request of
transport `coordinator`. Under a halt the mark admits the new reservation, and the marked record's
dispatch (the one inside `run`, and the `dispatch` action), whose evidence names the halt's
generation and quotes its reason (`halt_reason`), so the record says it ran under the halt. A marked record takes no `halt_identity`, so it is never a member of the halt's triage, whose
one-owner rule it neither joins nor blocks; a marked request that also carries `triage_reason` is a
triage request, held to THE HALT'S TRIAGE. The mark is the lease holder's statement, as
`integration` is: it does not verify that the command is a loop's suite, and `execution tip-run`'s
own yield (a loop run yields to every non-standing record on its box) stays tip-run's.

THE INTEGRATION LEG (ludics#964). `execution tip-run --leg <name>` adds `"integration_leg": "<name>"`
BESIDE the request, for THE CHECKOUT's reason, and the record keeps it for its life. Its shape: a leg's
name (LEG_NAME), on `run`, beside the `tip_run` mark and `"integration": true`. That the
run's command is the one the tested commit declares for that leg is tip-run's statement (tiprun.py,
THE LEG), not checked here. The gate hands the leg and the box to `pr-review.sh base`, which takes the
legs together (prreview/base.py, THE INTEGRATION LEGS).

THE OWED RUN (ludics#1965). A halt keeps new work off a red base; the correctness run that an open
PR in review already owes is no new work and changes nothing on the base branch, so the coordinator
may let it run. `execution assign --owed <id>` sends `"owed_run": true` BESIDE the request of its
`run`: exactly `true`, only on `run`, only beside a non-standing `correctness` request. The mark is
the call's word, never stored: under a halt it admits that one reservation and dispatch (a
still-`reserved` record's too), and the record's `owed_halt` is the generation it was dispatched
under, its dispatch evidence also quoting the halt's reason. With no halt it changes nothing, and a
later dispatch outside a halt drops `owed_halt`. An owed record is no member of the halt's triage.
A triage owner's owed run is one too (ludics#2038): its fix-forward PR owes it, and the halt waits for
that PR, so THE APPOINTED TRIAGE's fields are dropped from it and it runs beside the owner's own
records, where THE HALT'S TRIAGE would refuse a second one on the box. A marked request with a
`triage_reason` and no `triage_halt`, which assign never sends, stays a triage request.
The boundary: the mark is the coordinator's statement; nothing here reads the PR. It is no
route for a measurement, whose window would suspend the triage owner's standing records on the box,
nor for a standing record, which starts new work.

THE SLOT RESERVATION (ludics#1187). The cc integration loop owns one run-time slot of its home box
for the wave: a coordinator's STANDING correctness record whose `run` payload carries
`"slot_reservation": true` BESIDE the request (as THE CHECKOUT is, and for its reason); the record
keeps it as a top-level `slot_reservation`, fixed for the record's life (a retry carries the same
mark or is refused). `wave loop` takes it (waveloop.py, THE RESERVED SLOT). The mark's shape, checked
on every new reservation: exactly `true`, only on `run`, only beside a standing `correctness` request
of transport `coordinator` (which names its checkout, as every standing request does), on a box of
at least two correctness slots, and at most one outstanding per box (a second is refused, naming
the first). Under a halt it is admitted as a tip-run mark is (THE LOOP RUN UNDER A HALT): it is the
loop the halt waits for. What it changes here is the cap. A tip-run that takes the reserved slot
(`execution tip-run --reserved <id>`) says so: its `run` payload carries `"reserved_by": "<id>"`
beside the request, only with the tip-run mark, naming the reservation outstanding on its host (any
other is refused), kept as a top-level `reserved_by` fixed for the record's life. On a box holding
an outstanding reservation, every other non-standing request counts the box's non-standing records
but those `reserved_by` it against `cap - 1` (a GPU loop's tip-run, which takes an ordinary slot,
counts and is counted as before), and the one `reserved_by` it is admitted past the count, its run
bounded by the one reserved slot at run time (slot.py, THE RESERVED SLOT). A window
suspends a reservation as it does any standing record. The boundary: the registry checks the mark's
shape, its box and its one-per-box rule; that the holder is a loop, and which batch may take the
slot, are `wave loop`'s and `execution slot`'s.

THE CAPACITY REFUSAL (ludics#1694). Three of `check_capacity`'s refusals, and THE NEED's, say only that the box cannot
take one more non-standing correctness run now: its correctness slots are taken (`correctness slots
N/M on <box> taken`, the reserved-slot form included) or a measurement holds it (`a measurement
holds <box> exclusively`). They raise `CapacityRefusal`, their text unchanged; every other caller
still reads exit 1 and the same `EXECUTION REFUSED:` line, and under `--assignment-status` alone
the exit is ASSIGN_CAPACITY (7), which is how `execution assign` tells a request it may place on
another box (assign.py, THE PLACEMENT) from every other refusal, without reading the text. A
measurement's own refusal (`measurement needs <box> to itself`) and a window's are not among them:
a measurement's box is part of its result.

THE HELD BOX (ludics#1962). Every `check_capacity` refusal caused by an outstanding measurement, a
correctness run's or a new window's, raises `HeldRefusal`, its text and its exit unchanged, and under
`--assignment-status` alone also answers on stdout `{"held": [{"id", "left", "facts"}]}`, one entry per
measurement: `left` the whole seconds to its effective deadline by this anchor's clock, negative once
past (null with none recorded), and `facts` THE HOLDER'S FACTS. So `execution assign` tells a box a
measurement holds from a full one, and until when, without reading the text.

THE PLACED REQUEST (ludics#1694). A correctness run `execution assign` placed on another box than the
worker named is a new request id (`<original>.on-<box>`) whose `reserve` or `run` payload carries
`"placed_for": "<original id>"` BESIDE the request (as THE CHECKOUT is, and for its reason); the
record keeps it as a top-level `placed_for`, fixed for the record's life (a retry carries the same
value or is refused). Its shape: a request id other than the record's own, beside a non-standing
correctness request. A record's logical identity is its `placed_for`, or else its own id
(casefolded), and the one rule, checked under the snapshot lock for every NEW reservation: no other
record, in any state, concluded included, has the same logical identity or is named by it (a placed
record's own id is no request id another may answer), else refused as AssignmentInput naming the
record; its own id is likewise no id another record has or answers. A placed run's checkout, besides,
is no other outstanding record's on its box, whichever arrived second, compared by `checkout_key`
(normalized, NFC, casefolded): a race for one worktree is refused, not left to the leg's lock. A
placed record back at `reserved` (its dispatch reconciled) is never dispatched again by `run`:
refused as AssignmentInput, under the lock, since the request it answered is not stored. So one worker request is dispatched once, on one
box: a placed run is refused while the original id has a record, the original id is refused while
a placed run answers it, and two placements of one request on two boxes refuse each other, however
the callers raced. The boundary: the registry checks the shape and the uniqueness; which box was
chosen, and why, are assign's.

THE MOVABLE REQUEST (ludics#2247). `"movable": true` beside a non-standing correctness request, on
`reserve` or `run`, says that another box could have taken the run: `execution assign` writes it for a
request with a need that several boxes serve, on whichever of them it is reserved. The record keeps it as
a top-level `movable`. Assign alone reads it (THE LEG WITH ONE BOX): a record without it is a run that can
go nowhere else. It is no part of what a retry must repeat, since the wave's boxes may have changed: the
record keeps what its first reservation said.

THE NEED (ludics#2377). `"need": "<run class>"` beside a non-standing correctness request, on `reserve`
or `run`, is the need the worker's request named; `execution assign` writes it for every request that
names one, whether or not a limit stands, so that a limit set later counts the runs before it. The record
keeps it as a top-level `need`, which a retry must repeat; a `reserved` record from before this field
takes the need its dispatch names.
`"need_limit": <n>` beside it is this call's word alone, never the record's: the box takes at most n runs
of that need at once (placement.py, THE BOX RULES). A new record over it is a CapacityRefusal of its own
(`LimitRefusal`), judged after a measurement's hold and before the slots, so that a box that is full too
still names the limit, and said in place of a checkout another run holds (THE PLACED REQUEST), whose
refusal is otherwise the one of a call with no limit; under `--assignment-status` it also answers `{"limit": {"need", "limit", "runs"}}`
on stdout, `runs` the request ids counted. The count and the record's publication are under one hold of
THE SNAPSHOT's lock, so two calls never both take the last place.
  What counts: the records of the request's repository (case ignored) on its box, of any wave and any
state but `concluded`, whose `need` is that need. A record without a `need` counts when it is `movable`
or `placed_for`: an assign from before this field wrote it, for some need, and a run counted too many
waits where one counted too few would not. Any other record without one does not count: a request that
named no need, a hand-made `run`, a standing reservation, a loop's run.
  The boundary: a limit binds only the calls that carry it, so another wave's runs are counted here and
not limited; a `reserved` record that counts holds its place and is not judged again at its dispatch,
and one that does not is judged there, since the need its dispatch names makes it count.

THE PENDING WINDOW (ludics#1187). A new window whose box holds outstanding non-standing correctness
records (a loop run, a worker's leg) cannot open, and once a loop runs back to back it would never
find the gap between its runs. (A window behind another measurement is refused as before: one
measurement per box, and a loop starts no run beside a measurement anyway.) So that one refusal is
an answer instead, given once every other admission check has passed (the lane lock, the halt and
THE HALT'S TRIAGE: a window they refuse is refused as before, and leaves no mark): the registry
writes the mark `pending-windows/<request id, lowercased>.json` under the state root -- `{box, id,
worker, seen, expires}`, `expires` PENDING_TTL seconds from this anchor's clock, replaced whole on
each retry -- removes every mark already expired, and exits 3 with `{"pending": {"box", "id",
"blockers", "expires"}}` on stdout and an `EXECUTION WINDOW <box>: ... pending` line on stderr.
Nothing else is written: no record, no suspension. The window's opening removes its own mark (after
its record is published; a crash between them leaves a mark that expires). `pending-windows` is a
lease-free reader, SHARED like `list`: a JSON array of the live marks, each with `expires_left` in
whole seconds by this anchor's clock, and a mark it cannot read (or a directory it cannot list) as
`{"id", "unreadable": true}`. A reserved loop run's start (tiprun.py, THE RESERVED RUN) counts an
unreadable mark on every box and yields to a live mark on its box. A running run is never touched.
The driver's private `list` with active, compact and pending all true returns `{records, pending}`
under the same snapshot lock. Placement passes over boxes named by live marks and ignores unreadable
marks, as it does an unread registry. The boundary: a mark says a window was asked for and could not open, not that
anyone will ask again; the retry is its coordinator's (`execution window --wait-pending`, which asks
again each poll until the window opens or its bound runs out: execution.py's THE PENDING WAIT;
`wave drive`'s RETRY; or by hand), and a mark nobody renews holds a loop back for PENDING_TTL
seconds at most. Only that capacity refusal writes one: a halt, a lane lock, a gap answer and any
other refusal write none. A mark also carries its request's `wave` and the window's `deadline` (null
without one), for THE HOLDER'S FACTS; a mark written before them reads as naming neither.

THE HOLDER'S FACTS (ludics#1698). A coordinator refused behind another wave's measurement could not
choose between waiting and moving the work: nothing said whose it was or when it would end. So every
refusal or wait line caused by an outstanding measurement, a window or not, adds one clause of its
own after the words it already had (`holder_facts`): `<measurement|measurement window> <id> of wave
<wave>, task <worker>, due by <time> (in <n> min | past due)`, and, while the record's
`hold_opened_at` is null, `; its hold has not opened yet, and its budget starts when it does`. The
time is the effective deadline the listing projects (`hold_deadline_at`, else `deadline_at`), and the
minutes are counted on the anchor's clock: here from the action's own `now`, on the near side from a
listing's `deadline_left`, so no near-side clock is compared with the anchor's; a listing with no
`deadline_left` gives the time without the minutes, and a record with no deadline says
`with no deadline recorded`. A pending window (THE PENDING WINDOW) has no deadline yet, so its
clause (`pending_facts`) says so and gives the budget the mark carries and the minutes until its
mark lapses. "Due by" is the budget's end, not a promise: a window may conclude early, and nothing
here concludes a late one. A request's wave and worker are free text, so the clause writes each
control or line-separating character as its `\\uXXXX` escape (`one_line`): a refusal stays one line
for a reader that keeps one (the loop's). The readers are this module's capacity, window and
suspension refusals, a `run` of a suspended record among them (so `execution assign`'s refused
block, which relays them), `execution slot`'s wait, progress, refusal and slot-timeout lines,
tip-run's yields and its relay of this module's refusal (so the integration loop's `NOT STARTED`
line), and `fleet-worker.sh status <box>`.

THE CREDIT (ludics#1663). Only a launching integration tip-run may conclude pass by credit,
outside a halt of either scope: what lifts a halt is a run that was executed. Its handle is credit:<citation>, never a bg-run. Its observed SHA is the clean
tip that was checked out. The credit names a different SHA and either a request id (a real
pass of the same loop, verified here under the lock) or host:/run/directory (the project's
attestation of one executed owed run). On the execution host, loopcredit.ask checks the merged
head. tiprun.candidates selects the loop's own executed pass by command, branch and backend.
No running event or slot is fabricated. The top-level field is extra to older ledger readers.

THE BACKEND MARK (after ludics-lite#793). `pinned_backend` is a top-level record field saying that
the run's starter checked its command pins that backend: `execution tip-run` writes it on the
running record of a GPU-loop run, which starts only once the command's pin is checked (tiprun.py,
THE BACKEND PIN). The GPU integration loop's last-green read selects on it (issue-wave's
references/integration-loop.md):
every GPU-loop record before #793 carries the same purpose and was a cc run, and lacks it. A
`record` payload alone may carry it, a backend name (`[A-Za-z0-9][A-Za-z0-9_.-]*`) that is exactly
the one the request's purpose names as `GPU integration loop, <backend>: ...`; the purpose is fixed,
so the mark can only be written again as it was. It is never a request field, for THE CHECKOUT's
reason. The boundary, and nothing else: this module checks the mark's shape, the one action that
writes it, and its agreement with the purpose. That
a pin was in fact checked is the writer's statement, as all evidence is, and that the run held the
backend it named is the project runner's own check; a record without the mark is no candidate for
the read, whatever its purpose says, and a marked one is a candidate only as THE LOOP'S COVERAGE says.

THE LOOP'S COVERAGE (ludics#1158). The pin is not the coverage: a `wave loop --rerun` pass pins its
backend but runs a narrowed command, and a narrowed pass taken for the backend's last green sends
attribution down the wrong span. So `full_loop` (exactly `true` or `false`) is a second top-level
field, beside the mark and never without it, saying whether the run was the loop's full command:
tip-run writes `true` only under `--full-loop`, which the loop driver passes for the loop's own
command and never for a targeted rerun (tiprun.py, THE BACKEND PIN). It is decided where the record
is written, by the caller that knows what it ran, never re-derived from the command later. A
`record` payload alone may carry it, and only together with `pinned_backend`; either one without the
other is refused, and once written it is never changed (the same value again is a retry). How a
record written BEFORE this field reads: `pinned_backend` and no `full_loop` is a full-loop pass. That
is sound because only `execution tip-run` wrote the mark, and the one targeted form the tooling had,
`wave loop --rerun`, refused GPU-loop purposes, so no narrowed marked pass came from it; and from
this field on the refusal above makes a missing `full_loop` mean an old record, never a new writer
that forgot it. The boundary, and nothing else: as the mark is, the coverage is its writer's
statement; a pre-#1158 tip-run started by hand with a narrowed command (against the GPU loop's
documented "same `tip-run` and pinned command") reads as full, as it read before. The cc loop's
coverage is not this field: its records carry `"integration": true`, which its start sets and `wave
loop --rerun` drops, so that mark alone says a cc-loop run was the loop's full command -- what the
base gate selects on, and what the loop's statement (loopstatement.py, ludics#1705) takes its
judged tip from.
"""
import contextlib
import fcntl
import io
import json
import math
import os
import re
import sys
import tempfile
import time
import unicodedata
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple, NoReturn, cast

type Record = dict[str, Any]
"""One execution record, or a request inside one, as JSON decodes it: validated by
`validate_record`/`validate_request` before anything reads a field."""


def refuse(message: str) -> NoReturn:
    raise ValueError(message)


class CapacityRefusal(ValueError):
    """THE CAPACITY REFUSAL: a correctness request refused only because its box has no free correctness
    slot now, or a measurement holds the box; the same request may fit another box."""


class LimitRefusal(CapacityRefusal):
    """THE NEED (see the header): refused because the box has its ``limit`` of the need's ``runs``."""

    def __init__(self, message: str, need: str, limit: int, runs: list[Record]) -> None:
        super().__init__(message)
        self.limit = {"need": need, "limit": limit, "runs": [r["request_id"] for r in runs]}


class HeldRefusal(ValueError):
    """THE HELD BOX (see the header): refused because the ``measuring`` records are outstanding there."""

    def __init__(self, message: str, measuring: list[Record], now: datetime) -> None:
        super().__init__(message)
        self.held = [{"id": r["request_id"], "left": seconds_left(r, now), "facts": holder_facts(r, now)} for r in measuring]


class HeldCapacityRefusal(CapacityRefusal, HeldRefusal):
    """THE CAPACITY REFUSAL of a correctness request whose box a measurement holds."""


ASSIGN_ACTION_REQUIRED = 5
ASSIGN_CAPACITY = 7
ASSIGN_STATUS_ARG = "--assignment-status"


class AssignmentInput(ValueError):
    """Admission needs a request or fleet configuration change, or registry reconciliation.

    Keep the closed refusal list in wavedrive.py's request handler description in sync.
    """


def as_object(value: Any) -> Record | None:
    """The decoded JSON value as an object, or None when it is anything else."""
    return cast(Record, value) if isinstance(value, dict) else None


def nonempty(obj: Record, keys: list[str]) -> None:
    missing = [key for key in keys if not isinstance(value := obj.get(key), str) or not value.strip()]
    if missing:
        suffix = " must be a nonempty string" if len(missing) == 1 else " must be nonempty strings"
        refuse(", ".join(missing) + suffix)


REQUEST_FIELDS = {"request_id", "wave", "worker", "transport", "purpose",
                  "agent_host", "execution_host", "repository", "requested_revision", "kind"}
OPTIONAL_FIELDS = {"issue", "triage_reason", "standing", "integration"}
WORKER_TRANSPORTS = ("subagent", "app", "cli")  # a worker's; the wave file's top-level transport is one (wave.py)
TRANSPORTS = (*WORKER_TRANSPORTS, "coordinator")
ISSUE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*")
STATES = {"reserved", "launching", "running", "uncertain", "suspended", "concluded"}
SUSPENDABLE = STATES - {"suspended", "concluded"}   # what `suspended_from` may name
HEAD_OF = "head-of:"
LEG_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")  # integrationlegs.NAME, which this self-contained module cannot import
OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def head_of_branch(revision: str) -> str | None:
    """The branch a `head-of:<branch>` revision follows, or None when it is not one well-formed
    branch name (the grammar is the header's)."""
    branch = revision[len(HEAD_OF):] if revision.startswith(HEAD_OF) else ""
    return branch if ref_name_ok(branch) else None


def ref_name_ok(name: str) -> bool:
    """One branch name within `[A-Za-z0-9._/-]`, by git-check-ref-format's rules there: not `HEAD`,
    no leading `-`, no `..`, and each `/` component nonempty, not starting with `.` and not ending in `.` or
    `.lock`."""
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", name) or name.startswith("-") or ".." in name or name == "HEAD":
        return False
    return all(part and not part.startswith(".") and not part.endswith((".", ".lock")) for part in name.split("/"))


def bound_commit(record: Record) -> str | None:
    """THE BINDING (see the header): the commit a record's evidence must name, or None when it is
    bound to none. Read defensively, as `execution leg` hands it a record off a listing."""
    request = as_object(record.get("request"))
    if request is not None and request.get("standing") is True:
        return None  # a standing record binds nothing, its resolution included (ludics#703)
    resolved = record.get("resolved_revision")
    if isinstance(resolved, str) and OBJECT_ID.fullmatch(resolved):
        return resolved
    if request is None:
        return None
    rebound = record.get("rebound_revision")
    if isinstance(rebound, str) and OBJECT_ID.fullmatch(rebound):
        return rebound  # THE REBIND (see the header)
    requested = request.get("requested_revision")
    return requested if isinstance(requested, str) and OBJECT_ID.fullmatch(requested) else None


def check_binding(record: Record, data: Record, action: str) -> None:
    """THE BINDING's refusal (see the header) of a payload's observed_sha, named or inherited."""
    bound = bound_commit(record)
    if bound is None:
        return
    named = "observed_sha" in data
    inherits = action == "conclude" and data.get("verdict") != "not-launched"
    sha = data.get("observed_sha") if named else record.get("observed_sha") if inherits else None
    if sha is None or sha == bound:
        return
    what = f"observed_sha {sha}" if named else f"the recorded observed_sha {sha}, which this conclusion inherits,"
    rebind = (f"; a rebase since? its coordinator can rebind {record['request_id']} to the new head "
              f"(execution rebind, ludics#829)")
    if "resolved_revision" in record:
        # The commit a head-of request was assigned is the one its evidence is about.
        refuse(f"{what} is not {bound}, the commit {record['request']['requested_revision']} was resolved to at "
               f"assignment or rebind{rebind}")
    if "rebound_revision" in record:
        refuse(f"{what} is not {bound}, the commit non-standing request {record['request_id']} was rebound to "
               f"(reserved at {record['request']['requested_revision']}){rebind}")
    refuse(f"{what} is not {bound}, the exact commit non-standing request {record['request_id']} reserved "
           f"(ludics-lite#634): evidence at another commit is another request's -- reserve that run under a new "
           f"request id (a deliberate re-pin), and conclude this one at {bound} (cancelled, evidence naming the "
           f"new id) or not-launched if nothing ran{rebind}")


def resolve_dispatch(record: Record, resolved: Any, event: Record) -> None:
    """The dispatch step's `resolved_revision` (see the header): required, as an exact object ID,
    for a head-of request, and refused for any other."""
    if record["request"]["requested_revision"].startswith(HEAD_OF):
        if not isinstance(resolved, str) or not OBJECT_ID.fullmatch(resolved):
            refuse(f"{record['request']['requested_revision']} is resolved at assignment: the dispatch must carry "
                   f"resolved_revision, the exact commit the branch names now (fleet-worker.sh reads it off GitHub)")
        record["resolved_revision"] = resolved
        event["resolved_revision"] = resolved
    elif resolved is not None:
        refuse("resolved_revision is only for a head-of:<branch> request")


def validate_request(data: Any, *, new: bool) -> None:
    """A request's known fields, on a NEW request (reserve, run, window) and a stored one alike; a
    field outside REQUEST_FIELDS and OPTIONAL_FIELDS refuses only a new one (THE STORED REQUEST)."""
    request = as_object(data)
    if request is None or (new and set(request) - REQUEST_FIELDS - OPTIONAL_FIELDS):
        refuse("unknown reservation fields or invalid request")
    nonempty(request, list(REQUEST_FIELDS))
    for key in ("issue", "triage_reason"):
        if key in request:
            nonempty(request, [key])
    if request["kind"] not in {"correctness", "measurement"}:
        refuse("kind must be correctness or measurement")
    if request["requested_revision"].startswith(HEAD_OF) and head_of_branch(request["requested_revision"]) is None:
        refuse(f"requested_revision {request['requested_revision']!r} is not head-of:<one branch name>")
    if "standing" in request:
        # Loud and explicit rather than read off the `-iterate` id convention: a mistyped id
        # must not silently escape the cap, and `execution list` shows the exemption as a field.
        if request["standing"] is not True:
            refuse("standing must be true when present")
        if request["kind"] != "correctness":
            refuse("only a correctness reservation can be standing")
    if request["transport"] not in TRANSPORTS:
        # Named, never aliased (ludics#869): every copy of this module validates the whole ledger,
        # so a new spelling stored by this one would refuse every box whose checkout lags.
        refuse(f"invalid transport {json.dumps(request['transport'])}: one of {', '.join(TRANSPORTS)}"
               f" (a native worker, the runtime's own subagent, is subagent; a desktop-app worker app)")
    if "integration" in request:
        # A claim the base gate acts on, so only the shape an integration run has may make it.
        if request["integration"] is not True:
            refuse("integration must be true when present")
        if request["kind"] != "correctness" or request["transport"] != "coordinator" or request.get("standing"):
            refuse("only a coordinator's non-standing correctness reservation can be an integration run")


ABSOLUTE = re.compile(r"/|[A-Za-z]:[/\\]")


def checkout_ok(value: Any) -> str:
    """THE CHECKOUT's shape (see the header): a nonempty string, absolute as POSIX or as a drive letter."""
    if not isinstance(value, str) or not value.strip() or not ABSOLUTE.match(value):
        refuse(f"checkout {json.dumps(value)} must be an absolute path on the execution host (POSIX, or a drive letter)")
    return value


DRIVE = re.compile(r"[A-Za-z]:[/\\]")


def dotted(path: str) -> bool:
    """A path with a ``..`` component, which no lexical key can place (a symlink may stand before it):
    split at ``/`` alone for a POSIX path (a backslash is a filename character there), at ``/`` and
    ``\\`` for a drive-letter one."""
    return ".." in (re.split(r"[/\\]", path) if DRIVE.match(path) else path.split("/"))


INPUTS_MAX = 64
INPUT_MAX_CHARS = 200


def inputs_problem(value: Any) -> str | None:
    """THE MEASUREMENT'S INPUTS' grammar (see the header): None when ``value`` is one, else why not.
    Shared with ``execution assign``, which refuses a worker's block before the registry is asked."""
    if not isinstance(value, list) or not value:
        return "inputs must be a nonempty JSON list of path patterns"
    patterns = cast(list[Any], value)
    if len(patterns) > INPUTS_MAX:
        return f"inputs names {len(patterns)} patterns; at most {INPUTS_MAX}"
    seen: set[str] = set()
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern or len(pattern) > INPUT_MAX_CHARS:
            return f"input {json.dumps(pattern)} must be a pattern of 1 to {INPUT_MAX_CHARS} characters"
        if any(ord(c) < 32 or ord(c) == 127 for c in pattern):
            return f"input {json.dumps(pattern)} holds a control character"
        if pattern.startswith("/") or ".." in pattern.split("/"):
            return f"input {json.dumps(pattern)} must be relative to the repository root, with no .. component"
        if pattern in seen:
            return f"input {json.dumps(pattern)} is named twice"
        seen.add(pattern)
    return None


def inputs_ok(value: Any, request: Record) -> list[str]:
    """THE MEASUREMENT'S INPUTS (see the header), on a measurement only."""
    if request["kind"] != "measurement":
        refuse("inputs are a measurement's: a correctness request declares none")
    if (problem := inputs_problem(value)) is not None:
        refuse(problem)
    return cast(list[str], value)


def owner_branch_ok(value: Any, inputs: list[str] | None) -> str:
    """THE MEASUREMENT'S INPUTS' owner: one branch name, beside declared inputs only."""
    if inputs is None:
        refuse("owner_branch names the PR that may change a measurement's inputs: it needs inputs")
    if not isinstance(value, str) or not ref_name_ok(value):
        refuse(f"owner_branch {json.dumps(value)} must be one branch name")
    return value


def settings_only_ok(value: Any, inputs: list[str] | None) -> bool:
    """THE MEASUREMENT'S INPUTS' release at conclusion: ``true``, beside declared inputs only."""
    if inputs is None:
        refuse("settings_only releases a measurement's inputs when it concludes: it needs inputs")
    if value is not True:
        refuse(f"settings_only {json.dumps(value)} must be true, or absent")
    return True


BACKEND = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
LOOP_PURPOSE = re.compile(r"GPU integration loop, ([A-Za-z0-9][A-Za-z0-9_.-]*):")   # tiprun.py's


def pinned_backend_ok(value: Any, request: Record) -> str:
    """THE BACKEND MARK's shape (see the header): a backend name, the one the purpose names."""
    if not isinstance(value, str) or not BACKEND.fullmatch(value):
        refuse(f"pinned_backend {json.dumps(value)} must be a backend name ([A-Za-z0-9][A-Za-z0-9_.-]*)")
    found = LOOP_PURPOSE.match(request["purpose"])
    if found is None or found.group(1) != value:
        refuse(f"pinned_backend {value} is not the backend this request's purpose names"
               " ('GPU integration loop, <backend>: ...')")
    return value


def triage_boxes_ok(value: Any, request: Record) -> list[str]:
    """THE HALT'S TRIAGE's box list (see the header), by its shape: only beside a `triage_reason`
    request, a nonempty list of distinct nonempty strings naming the request's execution host."""
    if "triage_reason" not in request:
        refuse("triage_boxes is only for a triage_reason reservation (under a halt)")
    if (not isinstance(value, list) or not value
            or not all(isinstance(box, str) and box.strip() for box in cast(list[Any], value))):
        refuse(f"triage_boxes {json.dumps(value)} must be a nonempty list of box names")
    boxes = cast(list[str], value)
    if len(set(boxes)) != len(boxes):
        refuse(f"triage_boxes {json.dumps(boxes)} names a box twice")
    if request["execution_host"] not in boxes:
        refuse(f"execution_host {request['execution_host']} is not one of its triage_boxes {', '.join(boxes)}")
    return boxes


def triage_halt_ok(value: Any, request: Record) -> str:
    """THE APPOINTED TRIAGE's mark (see the header), by its shape: a nonempty string, only beside a
    `triage_reason` request."""
    if "triage_reason" not in request:
        refuse("triage_halt is only for a triage_reason reservation (THE APPOINTED TRIAGE)")
    if not isinstance(value, str) or not value.strip():
        refuse(f"triage_halt {json.dumps(value)} must be a halt generation (its id)")
    return value


def triage_boxes_of(record: Record) -> list[str]:
    """The boxes a triage record's triage spans: its list, else its own host (THE HALT'S TRIAGE)."""
    return cast(list[str], record.get("triage_boxes") or [record["request"]["execution_host"]])


def check_triage(request: Record, boxes: list[str] | None, records: dict[str, Record], halt_identity: str, *,
                 window: bool = False) -> None:
    """Admit a new triage request into the current halt's triage, or refuse (THE HALT'S TRIAGE). A
    window's per-box count leaves out the standing members it suspends; the owner and box-set rules
    read every member."""
    members = sorted((r for r in records.values()
                      if r["state"] != "concluded" and halt_generation(r.get("halt_identity")) == halt_identity),
                     key=lambda r: r["request_id"])
    if not members:
        return
    owners = sorted({r["request"]["worker"] for r in members})
    spans = {frozenset(triage_boxes_of(r)) for r in members}
    held = ", ".join(f"{r['request_id']} on {r['request']['execution_host']}" for r in members)
    span = ", ".join(sorted({box for boxes_ in spans for box in boxes_}))
    exists = f"an outstanding triage assignment already exists (owner {', '.join(owners)}; boxes {span}; {held})"
    if owners != [request["worker"]]:
        refuse(f"{exists}: the halt's triage has one owner, so worker {request['worker']} is refused "
               f"until those records conclude")
    wanted = frozenset(boxes or [request["execution_host"]])
    if spans != {wanted}:
        refuse(f"{exists}: a record of the triage names the same triage_boxes, fixed by its first record "
               f"while any of its records is outstanding, not {', '.join(sorted(wanted))}")
    here = [r["request_id"] for r in members if r["request"]["execution_host"] == request["execution_host"]
            and not (window and r["request"].get("standing"))]
    if here:
        refuse(f"{exists}: the triage already holds {here[0]} on {request['execution_host']} (one triage record per box)")


def tip_run_ok(value: Any, action: str, request: Record) -> bool:
    """THE LOOP RUN UNDER A HALT's mark (see the header), by its shape: exactly true, only on `run`,
    beside a coordinator's non-standing correctness request."""
    if value is not True:
        refuse("tip_run must be true when present")
    if action != "run":
        refuse("tip_run marks an execution tip-run reservation, made by execution run only")
    if request["kind"] != "correctness" or request["transport"] != "coordinator" or request.get("standing"):
        refuse("only a coordinator's non-standing correctness reservation can be an execution tip-run loop run")
    return True


def owed_run_ok(value: Any, action: str, request: Record) -> None:
    """THE OWED RUN's mark (see the header), by its shape: exactly true, only on `run`, beside a
    non-standing correctness request."""
    if value is not True:
        refuse("owed_run must be true when present")
    if action != "run":
        refuse("owed_run marks a run execution assign --owed asks for, made by execution run only")
    if request["kind"] != "correctness" or request.get("standing"):
        refuse("only a non-standing correctness reservation can be an open PR's owed run")


def slot_reservation_ok(value: Any, action: str, request: Record) -> bool:
    """THE SLOT RESERVATION's mark (see the header), by its shape: exactly true, only on `run`,
    beside a coordinator's standing correctness request."""
    if value is not True:
        refuse("slot_reservation must be true when present")
    if action != "run":
        refuse("slot_reservation marks the integration loop's standing reservation, made by execution run only")
    if request["kind"] != "correctness" or request["transport"] != "coordinator" or request.get("standing") is not True:
        refuse("only a coordinator's standing correctness reservation can reserve a slot for the integration loop")
    return True


def reserved_by_ok(value: Any, tip_run: bool | None) -> str:
    """THE SLOT RESERVATION's ``reserved_by`` (see the header), by its shape: a request id, beside the tip-run mark."""
    if not (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value)):
        refuse("reserved_by must be the slot reservation's request id")
    if not tip_run:
        refuse("reserved_by names the slot an execution tip-run loop run takes, so it goes with the tip_run mark only")
    return value


def integration_leg_ok(value: Any, tip_run: bool | None, request: Record) -> str:
    """THE INTEGRATION LEG's mark (see the header), by its shape."""
    if not (isinstance(value, str) and LEG_NAME.fullmatch(value)):
        refuse("integration_leg must be a leg's name ([a-z0-9][a-z0-9-]*)")
    if not tip_run or request.get("integration") is not True:
        refuse("integration_leg names the leg an execution tip-run integration run is, so it goes with the tip_run"
               " mark and integration: true only")
    return value


def placed_for_ok(value: Any, action: str, request: Record) -> str:
    """THE PLACED REQUEST's ``placed_for`` (see the header), by its shape: another request id, beside a
    non-standing correctness request, on ``reserve`` or ``run``."""
    if not (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value)):
        refuse("placed_for must be the request id the worker wrote")
    if value.casefold() == request["request_id"].casefold():
        refuse("placed_for names the request a placed run was moved from, so it is another request id")
    if action not in ("reserve", "run"):
        refuse("placed_for marks a placed correctness run, made by execution reserve or run only")
    if request["kind"] != "correctness" or request.get("standing"):
        refuse("only a non-standing correctness reservation can be a placed run (a measurement's box is its result)")
    return value


def movable_ok(value: Any, action: str, request: Record) -> bool:
    """THE MOVABLE REQUEST's mark (see the header), by its shape."""
    if value is not True or action not in ("reserve", "run") or request["kind"] != "correctness" or request.get("standing"):
        refuse("movable, true or absent, marks a non-standing correctness run, made by execution reserve or run only")
    return True


def need_ok(value: Any, action: str, request: Record) -> str:
    """THE NEED's ``need`` (see the header), by its shape."""
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value) or action not in ("reserve", "run")
            or request["kind"] != "correctness" or request.get("standing")):
        refuse("need, one plain word, names a non-standing correctness run's class, made by execution reserve or run only")
    return value


def need_limit_ok(value: Any, need: str | None) -> int:
    """THE NEED's ``need_limit`` (see the header), by its shape."""
    if type(value) is not int or value < 1 or need is None:
        refuse("need_limit, a whole number >= 1, bounds the runs of the need beside it")
    return value


def of_need(record: Record, request: Record, need: str) -> bool:
    """THE NEED's count (see the header): whether an outstanding ``record`` on the box of ``request`` is one of ``need``."""
    if record["request"]["repository"].lower() != request["repository"].lower():
        return False
    return record["need"] == need if "need" in record else "movable" in record or "placed_for" in record


def logical_identity(record: Record) -> str:
    """THE PLACED REQUEST: the request a record answers, its ``placed_for`` or else its own id, casefolded."""
    return str(record.get("placed_for") or record["request_id"]).casefold()


def checkout_key(path: str) -> str:
    """THE PLACED REQUEST's one spelling of a checkout for comparing two, board.py's ``place_key`` rule (this
    module ships alone, so it is restated, not imported): NFC, leading slashes collapsed to one (POSIX keeps
    a ``//`` root apart, the filesystem does not), normalized (no ., .., repeated or trailing /) and
    casefolded (a case-insensitive filesystem holds one tree under both spellings)."""
    return os.path.normpath(re.sub(r"\A/+", "/", unicodedata.normalize("NFC", path))).casefold()


def check_placed_unique(identity: str, placed_for: str | None, records: dict[str, Record]) -> None:
    """THE PLACED REQUEST's rule for a NEW record's two ids (its own, the one it answers): neither is
    either id of another record."""
    mine = {identity.casefold(), (placed_for or identity).casefold()}
    for other in records.values():
        if other["request_id"] == identity:
            continue
        if mine & {logical_identity(other), other["request_id"].casefold()}:
            raise AssignmentInput(f"{other['request_id']} already answers or names request {placed_for or identity}"
                                  f" (state {other['state']}); one request is dispatched once, on one box")


def check_placed_checkout(identity: str, placed_for: str | None, records: dict[str, Record], host: str,
                          checkout: str | None) -> None:
    """THE PLACED REQUEST's rule for a NEW record's checkout: a placed run's is no other outstanding record's
    on its box, whichever of the two came second."""
    if checkout is None:
        return
    key = checkout_key(checkout)
    for other in records.values():
        held = other.get("checkout")
        if (other["request_id"] != identity and isinstance(held, str) and (placed_for is not None or other.get("placed_for"))
                and other["state"] != "concluded" and other["request"]["execution_host"] == host
                and checkout_key(held) == key):
            raise AssignmentInput(f"{other['request_id']} holds the checkout {held} on {host}; a placed run's worktree"
                                  " is no other outstanding record's")


def check_slot_reservation(request: Record, records: dict[str, Record], slots_spec: str,
                           canonical_hosts: set[str]) -> None:
    """A NEW slot reservation's box (see the header): at least two slots, and none reserved there yet."""
    host = request["execution_host"]
    cap = correctness_slots(slots_spec, canonical_hosts).get(host, 1)
    if cap < 2:
        refuse(f"{host} has {cap} correctness slot: a slot reserved for the integration loop would leave its workers none")
    held = reservation_on(records, host)
    if held is not None:
        refuse(f"{host} already holds the slot reservation {held['request_id']} (one per box); conclude it first")


def check_reserved_by(reserved_by: str, records: dict[str, Record], host: str) -> None:
    """THE SLOT RESERVATION's ``reserved_by`` names the reservation outstanding on its host, whatever
    else the box holds (an empty box's too, which the capacity check returns early for)."""
    reserved = reservation_on(records, host)
    if reserved is None or reserved_by.lower() != reserved["request_id"].lower():
        refuse(f"reserved_by names {reserved_by}, which is no outstanding slot reservation on {host}"
               f" (the box holds {reserved['request_id'] if reserved else 'none'})")


def reservation_on(records: dict[str, Record], host: str) -> Record | None:
    """The outstanding slot reservation on ``host``, if any (THE SLOT RESERVATION)."""
    return next((r for r in records.values() if r["state"] != "concluded" and r.get("slot_reservation") is True
                 and r["request"]["execution_host"] == host), None)


LEASE_FACTS_FD = 4
LEASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # the lease ids claim makes, and nothing else
_FACTS: list[dict[str, list[str] | None]] = []  # this run's THE LEASE FACTS, read once (``lease_facts``)


def my_lease() -> str | None:
    """The caller's lease id: the last component of FLEET_LEASE, the directory LEASE_MUTATION exports
    (a trailing slash ignored), or None for a direct call, which sets none: nothing is checked or
    recorded. A FLEET_LEASE naming no lease id there refuses."""
    own = os.environ.get("FLEET_LEASE")
    if not own:
        return None
    mine = os.path.basename(os.path.normpath(own))
    if not LEASE_ID.fullmatch(mine):
        refuse(f"FLEET_LEASE {json.dumps(own)} names no lease id, so no lease's ownership can be read")
    return mine


def lease_facts() -> dict[str, list[str] | None] | None:
    """THE LEASE FACTS (ludics#1462) that the mutation prelude read under the lock (lease.py's
    ``lease_scan``) and handed this program on file descriptor 4 (``transport.shipped_python``), read
    once per run, by lease id: a live lease's ``[host, since, repo...]``, None for one that is there
    and cannot be read (the id ``""`` standing for every entry whose name is no lease id); an id with
    no line has nothing at its lease path (released). None for a direct call (``my_lease``). With a
    lease, facts that cannot be read or do not decode -- a line that is no ``live``/``unread``
    record, an id twice, the caller's own lease not one live line -- refuse: no lease's ownership
    could be read from them."""
    mine = my_lease()
    if mine is None:
        return None
    if not _FACTS:
        try:
            with open(LEASE_FACTS_FD, "rb") as stream:
                raw = stream.read().decode("ascii")
        except (OSError, UnicodeDecodeError) as exc:
            refuse(f"the lease facts on file descriptor {LEASE_FACTS_FD} cannot be read ({exc})")
        facts: dict[str, list[str] | None] = {}
        for line in (line for line in raw.split("\n") if line):
            fields = line.split("\t")
            key = fields[1] if len(fields) > 1 else ""
            if fields[0] == "live" and len(fields) >= 4 and LEASE_ID.fullmatch(key) and key not in facts:
                facts[key] = [fields[2], fields[3], *(field for field in fields[4:] if field)]
            elif fields[0] == "unread" and len(fields) == 2 and (key == "" or (LEASE_ID.fullmatch(key) and key not in facts)):
                facts[key] = None
            else:
                refuse(f"the lease facts the mutation prelude read do not decode at {json.dumps(line)}")
        if facts.get(mine) is None:
            refuse(f"the lease facts the mutation prelude read do not hold your lease as one that reads")
        _FACTS.append(facts)
    return _FACTS[0]


def other_wave(repository: str) -> str | None:
    """ANOTHER WAVE'S RECORD (the header): the live lease, other than the caller's, that holds the
    repository, as `<host> since <since> [<repo>...]`, or None. Read from THE LEASE FACTS alone."""
    facts = lease_facts()
    if facts is None:
        return None
    mine = my_lease()
    others = {lease: said for lease, said in facts.items() if lease != mine}
    for said in others.values():
        if said is not None and repository.lower() in said[2:]:
            return f"{said[0]} since {said[1]} [{' '.join(said[2:])}]"
    if unread := sorted(lease for lease, said in others.items() if said is None):
        where = f"the lease at leases/{unread[-1]}/lease" if unread[-1] else "an entry under leases/ whose name is no lease id"
        refuse(f"{where} is there and cannot be read, so {repository} cannot be shown not to be another wave's")
    return None


LAUNCHES_ONLY = re.compile(r"[^ ,\n]+,scope=launches id=[^ \n]+ ")
"""A marker whose scope is `launches` (lease.py's THE HALT'S SCOPE, its `launches_only`); every other is `all`."""


class Halt(NamedTuple):
    """The halt that stops this caller, or none (every field its default)."""

    generation: str | None = None
    text: str = ""
    stops_runs: bool = False  # its scope is `all`


def measured_branch_ok(value: Any, owner_branch: str | None) -> str:
    """THE MEASUREMENT'S INPUTS' measured branch: one branch name, beside an ``owner_branch`` only."""
    if owner_branch is None:
        refuse("measured_branch names the measuring task's other branch: it needs owner_branch")
    if not isinstance(value, str) or not ref_name_ok(value):
        refuse(f"measured_branch {json.dumps(value)} must be one branch name")
    return value


def halt_reason(marker: str) -> str:
    """The reason a HALT marker states now, whole: all the text after the stamp and id, which each
    `halt` rewrites (lease.py). A legacy marker, with no id, has its updates appended: its last line's
    text after the stamp, or the line itself when it has no such shape."""
    if found := re.match(r"^\S+ id=\S+ ", marker):
        return marker[found.end():].rstrip("\n")
    lines = [line for line in marker.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    found = re.match(r"^update \S+ (.*)$", last)
    return found.group(1) if found else last


BESIDE = frozenset({"checkout", "triage_boxes", "triage_halt", "tip_run", "slot_reservation", "reserved_by", "integration_leg",
                    "inputs", "owner_branch", "measured_branch", "settings_only", "placed_for", "movable", "owed_run", "need", "need_limit"})
"""What a reservation's payload carries beside its request (THE CHECKOUT's reason, in the header)."""
HALT_MARKS = ("tip_run", "slot_reservation", "owed_run")   # the three of WHAT A HALT ADMITS that are marks


def halt_refusal(what: str, request: Record, placed_for: str | None) -> AssignmentInput:
    """The refusal of an ordinary request under a halt, naming THE OWED RUN's route where it has one."""
    said = (f"launches halted; ordinary {what} refused (only the named triage_reason reservation, an execution tip-run"
            " loop run and a correctness run that an open PR in review already owes are admitted)")
    if request["kind"] == "correctness" and not request.get("standing"):
        return AssignmentInput(f"{said}: for such an owed run, the coordinator assigns it again with"
                               f" execution assign --owed {placed_for or request['request_id']}; any other waits for resume-launches")
    return AssignmentInput(f"{said}: it waits for resume-launches")


def resolve_appointment(data: Record, request: Record, record: Record | None, halt: Halt) -> bool:
    """THE APPOINTED TRIAGE (see the header), resolved before any check reads the ``request`` of ``data``: true
    when its triage does not apply, ``triage_reason`` then dropped from the request; refused under another halt."""
    if "triage_halt" not in data:
        return False
    appointed = triage_halt_ok(data["triage_halt"], request)
    if record is not None:
        kept = "triage_reason" in record["request"]
        if kept and halt_generation(record.get("halt_identity")) != appointed:
            raise AssignmentInput(f"request_id already names a triage of halt {record.get('halt_identity')},"
                                  f" not of halt {appointed}")
    else:
        kept = "owed_run" not in data and (   # THE OWED RUN is no triage request
            halt.stops_runs or halt.generation == appointed and request.get("standing") is True)
        if kept and halt.generation != appointed:
            raise AssignmentInput(f"the triage was appointed under halt {appointed}, but the standing halt is"
                                  f" {halt.generation}: launches halted; ordinary reservations refused (appoint the"
                                  " owner again under this halt)")
    if not kept:
        request.pop("triage_reason")
    return not kept


def check_halt_reservation(data: Record, request: Record, halt: Halt) -> None:
    """A new reservation under the halt, or none: refused unless it is one WHAT A HALT ADMITS names."""
    if "triage_reason" in request:
        if halt.generation is None:
            refuse("triage reservations require an active halt")
    elif halt.stops_runs and not any(mark in data for mark in HALT_MARKS):
        raise halt_refusal("reservations", request, data.get("placed_for"))


def check_request_id(identity: str, records: dict[str, Record]) -> None:
    """A request id that a run, a window or any later action takes: its grammar, and no other spelling of a record's."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", identity):
        raise AssignmentInput("invalid request_id")
    # APFS commonly preserves case but aliases filenames differing only by case.
    # Preserve existing mixed-case identities; never publish another spelling over them.
    if any(name.casefold() == identity.casefold() and name != identity for name in records):
        raise AssignmentInput("request_id collides with an existing identity by case")


def check_same_assignment(record: Record, request: Record, given: Record) -> None:
    """A retry names its record's own assignment: the request, and what goes beside it (``given``)."""
    if record["request"] != request:
        raise AssignmentInput("request_id already names a different assignment")
    if record.get("checkout") != given["checkout"]:
        raise AssignmentInput(f"request_id already names a different checkout ({json.dumps(record.get('checkout'))});"
                              f" a reservation's checkout is fixed when it is taken")
    if record.get("triage_boxes") != given["triage_boxes"]:
        raise AssignmentInput(f"request_id already names different triage_boxes ({json.dumps(record.get('triage_boxes'))});"
                              f" a triage record's boxes are fixed when it is taken")
    if record.get("tip_run") != given["tip_run"]:
        raise AssignmentInput(f"request_id already names a different tip_run mark ({json.dumps(record.get('tip_run'))});"
                              f" a record's tip_run mark is fixed when it is taken")
    if record.get("slot_reservation") != given["slot_reservation"]:
        raise AssignmentInput(f"request_id already names a different slot_reservation mark"
                              f" ({json.dumps(record.get('slot_reservation'))}); a record's slot_reservation mark is fixed when it is taken")
    if record.get("reserved_by") != given["reserved_by"]:
        raise AssignmentInput(f"request_id already names a different reserved_by ({json.dumps(record.get('reserved_by'))});"
                              f" a record's reserved_by is fixed when it is taken")
    if record.get("integration_leg") != given["integration_leg"]:
        raise AssignmentInput(f"request_id already names a different integration_leg"
                              f" ({json.dumps(record.get('integration_leg'))}); a record's integration_leg is fixed when it is taken")
    for key in ("inputs", "owner_branch", "settings_only"):
        if record.get(key) != given[key]:
            raise AssignmentInput(f"request_id already names another {key} ({json.dumps(record.get(key))});"
                                  f" a measurement's {key} is fixed when it is taken")
    if record.get("placed_for") != given["placed_for"]:
        raise AssignmentInput(f"request_id already names a different placed_for ({json.dumps(record.get('placed_for'))});"
                              f" a placed run's original request is fixed when it is taken")
    if "need" in record and record["need"] != given["need"]:
        raise AssignmentInput(f"request_id already names a different need ({json.dumps(record['need'])});"
                              f" a run's need is fixed when it is taken")


def check_window_retry(record: Record) -> None:
    if not record.get("window"):
        raise AssignmentInput("request_id already names a measurement that opened no window")


def check_dispatchable(identity: str, record: Record, records: dict[str, Record], token: str) -> None:
    """The record ``run`` is asked to dispatch is this coordinator's, still ``reserved`` and no placed one."""
    if record["state"] == "suspended":
        # Never dispatched, if suspended from `reserved`: the window restores it, and its
        # facts say when (THE HOLDER'S FACTS), as the suspension refusal below does.
        refuse(suspended_refusal(record, records))
    if record["state"] != "reserved":
        refuse(f"assignment already dispatched (state {record['state']}); reconcile, never run twice")
    if record.get("placed_for") is not None:
        # THE PLACED REQUEST: a placed run back at reserved answers a request the registry does not store.
        raise AssignmentInput(f"{identity} is a run placed for {record['placed_for']} and is reserved, not"
                              " dispatched: a placed run is never dispatched again; conclude it not-launched")
    if record["lease_token"] != token:
        raise AssignmentInput("adopted assignment must be reconciled before dispatch")


def halted_requests(asked: Any, records: dict[str, Record], token: str, halt: Halt) -> dict[str, str]:
    """``halted``'s answer (WHAT A HALT ADMITS): the refusal of each reservation in ``asked`` that the halt, or before
    it the request id or the record it names, refuses."""
    if not isinstance(asked, list):
        refuse("a halted payload is {requests: [<reservation>, ...]}")
    refused: dict[str, str] = {}
    for item in cast(list[Any], asked):
        data = as_object(item)
        if data is None:
            refuse("a halted payload is {requests: [<reservation>, ...]}")
        nonempty(data, ["request_id", "kind"])
        identity = data["request_id"]
        record = records.get(identity)
        request = {k: v for k, v in data.items() if k not in BESIDE | {"evidence", "resolved_revision"}}
        if record is not None and record["state"] != "reserved":
            continue
        try:
            check_request_id(identity, records)
            appointed_away = resolve_appointment(data, request, record, halt)
            if record is None:
                check_halt_reservation(data, request, halt)
                continue
            given = {key: data.get(key) for key in BESIDE}
            check_same_assignment(record, request, given | {"triage_boxes": None} if appointed_away else given)
            if data["kind"] == "measurement":
                check_window_retry(record)   # a retried window dispatches nothing, so no halt stops it
            else:
                check_dispatchable(identity, record, records, token)
                check_halt_dispatch(dict(record), halt, "owed_run" in data)
        except AssignmentInput as exc:
            refused[identity] = str(exc)
    return refused


def check_halt_dispatch(record: Record, halt: Halt, owed: bool = False) -> str:
    """A dispatch under the halt, or none: refused unless the record is the current halt's triage, a
    marked tip-run record (THE LOOP RUN UNDER A HALT) or this call's THE OWED RUN, whose ``owed_halt``
    it sets; returns the note an admitted record's dispatch evidence carries under a halt, else ""."""
    record.pop("owed_halt", None)
    triage = record["request"].get("triage_reason")
    if triage and (halt.generation is None or halt_generation(record.get("halt_identity")) != halt.generation):
        raise AssignmentInput("triage assignment belongs to a different or ended halt")
    if not halt.stops_runs or triage:
        return ""
    if record.get("slot_reservation"):
        return (f"; admitted under halt {halt.generation} as the integration loop's slot reservation"
                f" (THE SLOT RESERVATION); the halt's reason: {halt_reason(halt.text)}")
    if owed:
        record["owed_halt"] = halt.generation
        return (f"; admitted under halt {halt.generation} as a run an open PR in review already owes (THE OWED RUN);"
                f" the halt's reason: {halt_reason(halt.text)}")
    if not record.get("tip_run"):
        raise halt_refusal("dispatch", record["request"], record.get("placed_for"))
    return (f"; admitted under halt {halt.generation} as an execution tip-run loop run (the verdict the halt "
            f"waits for); the halt's reason: {halt_reason(halt.text)}")


def check_issue(request: Record) -> None:
    """A NEW request's `issue` (see the header): absent, or one issue spelled `owner/name#N`."""
    if "issue" in request and not ISSUE.fullmatch(request["issue"]):
        refuse(f"issue {request['issue']!r} is not one issue spelled owner/name#N: name the issue the work is for, "
               "or omit the field (a post-wave task, an integration run) and say what the work is in purpose")


def credit_ok(sha: str, citation: str) -> bool:
    """The two disjoint citation forms, also used on the statement wire."""
    host, colon, path = citation.partition(":")
    return bool(re.fullmatch("[0-9a-f]{40}", sha) and re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]*", host)
                and (not colon or re.fullmatch(r"(?:/[A-Za-z0-9._+@-]+)+", path)
                     and not {".", ".."}.intersection(path.split("/"))))


def check_credit(record: Record, records: dict[str, Record] | None = None) -> None:
    credit = as_object(record["credit"])
    if credit is None or set(credit) != {"sha", "record"}:
        refuse("credit requires sha and record")
    nonempty(credit, ["sha", "record"])
    sha, citation = credit["sha"], credit["record"]
    request = record["request"]
    if not (credit_ok(sha, citation) and record.get("tip_run") and request.get("integration")
            and not request["purpose"].startswith("GPU integration loop")
            and record["state"] == "concluded" and record.get("verdict") == "pass"
            and record.get("handle") == "credit:" + citation and record.get("observed_sha") != sha):
        refuse("credit requires an integration tip pass and a distinct executed source")
    if records is None or ":" in citation:
        return
    source = records.get(citation)
    prefix, _, number = record["request_id"].rpartition("-")
    if not (source and number.isdigit() and re.fullmatch(re.escape(prefix) + "-[0-9]+", citation, re.I)
            and source.get("tip_run") and source["request"].get("integration")
            and source["request"]["wave"] == request["wave"]
            and source["request"]["repository"].lower() == request["repository"].lower()
            and source["state"] == "concluded" and source["verdict"] == "pass"
            and "credit" not in source and source["observed_sha"] == sha
            and source["handle"].startswith("bg-run:")
            and any(event["data"].get("state") == "running" for event in source["history"])):
        refuse("credit needs this loop's executed pass at the cited SHA")


def select_leg(record: Record, attempt: str | None) -> bool:
    """THE LEG'S END: supersede a different attempt, preserving the stamp on an idempotent retry."""
    if attempt == record.get("leg_attempt"):
        return False
    record.pop("leg_ended_at", None)
    if attempt is None:
        del record["leg_attempt"]
    else:
        record["leg_attempt"] = attempt
    return True


def valid_attempt(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{16}", value) is not None


def validate_record(data: Any, path: Path) -> Record:
    record = as_object(data)
    if record is None:
        refuse(f"invalid execution record: {path}")
    nonempty(record, ["request_id", "coordinator", "lease_token", "state", "created_at", "updated_at"])
    if record["request_id"] != path.stem or record["state"] not in STATES:
        refuse(f"invalid execution record: {path}")
    validate_request(record.get("request"), new=False)
    if record["request"]["request_id"] != record["request_id"]:
        refuse(f"mismatched request identity: {path}")
    history = record.get("history")
    if not isinstance(history, list) or not history:
        refuse(f"missing execution history: {path}")
    for item in cast(list[Any], history):
        event = as_object(item)
        if event is None or as_object(event.get("data")) is None:
            refuse(f"invalid execution history: {path}")
        nonempty(event, ["at", "coordinator", "action"])
    for key in ("remote_checkout", "handle", "log", "observed_sha", "verdict", "halt_identity", "owed_halt"):
        if key in record:
            nonempty(record, [key])
    if "checkout" in record:
        try:
            checkout_ok(record["checkout"])
        except ValueError:
            refuse(f"invalid checkout: {path}")
    if "triage_boxes" in record:
        try:
            triage_boxes_ok(record["triage_boxes"], record["request"])
        except ValueError:
            refuse(f"invalid triage boxes: {path}")
    if any(key in record for key in ("inputs", "owner_branch", "measured_branch", "settings_only")):
        try:
            stored = inputs_ok(record["inputs"], record["request"]) if "inputs" in record else None
            if "owner_branch" in record:
                owner_branch_ok(record["owner_branch"], stored)
            if "measured_branch" in record:
                measured_branch_ok(record["measured_branch"], record.get("owner_branch"))
            if "settings_only" in record:
                settings_only_ok(record["settings_only"], stored)
        except ValueError:
            refuse(f"invalid measurement inputs: {path}")
    if "placed_for" in record:
        try:
            placed_for_ok(record["placed_for"], "run", record["request"])
        except ValueError:
            refuse(f"invalid placed_for: {path}")
    if "movable" in record:
        try:
            movable_ok(record["movable"], "run", record["request"])
        except ValueError:
            refuse(f"invalid movable: {path}")
    if "need" in record:
        try:
            need_ok(record["need"], "run", record["request"])
        except ValueError:
            refuse(f"invalid need: {path}")
    if "released_at" in record and waiter_time(record["released_at"]) is None:
        refuse(f"invalid released_at: {path}")
    if "leg_attempt" in record and (record.get("window") is not True or "released_at" not in record
                                    or not valid_attempt(record["leg_attempt"])):
        refuse(f"invalid leg_attempt: {path}")
    if "leg_ended_at" in record and ("leg_attempt" not in record or waiter_time(record["leg_ended_at"]) is None):
        refuse(f"invalid leg_ended_at: {path}")
    if "tip_run" in record and record["tip_run"] is not True:
        refuse(f"invalid tip_run mark: {path}")
    if "slot_reservation" in record and (record["slot_reservation"] is not True or record["request"].get("standing") is not True):
        refuse(f"invalid slot_reservation mark: {path}")
    if "reserved_by" in record and not (isinstance(record["reserved_by"], str) and record.get("tip_run") is True):
        refuse(f"invalid reserved_by: {path}")
    if "integration_leg" in record:
        try:
            integration_leg_ok(record["integration_leg"], record.get("tip_run"), record["request"])
        except ValueError:
            refuse(f"invalid integration_leg: {path}")
    if "credit" in record:
        check_credit(record)
    if "pinned_backend" in record:
        try:
            pinned_backend_ok(record["pinned_backend"], record["request"])
        except ValueError:
            refuse(f"invalid pinned backend: {path}")
    # THE LOOP'S COVERAGE: a boolean, only beside the mark; the mark alone is a record written before it.
    if "full_loop" in record and (not isinstance(record["full_loop"], bool) or "pinned_backend" not in record):
        refuse(f"invalid full_loop mark: {path}")
    if "observed_sha" in record and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", record["observed_sha"]):
        refuse(f"invalid observed SHA: {path}")
    if "resolved_revision" in record and not (isinstance(record["resolved_revision"], str)
                                              and OBJECT_ID.fullmatch(record["resolved_revision"])
                                              and record["request"]["requested_revision"].startswith(HEAD_OF)):
        refuse(f"invalid resolved revision: {path}")
    if "rebound_revision" in record and not (isinstance(record["rebound_revision"], str)
                                             and OBJECT_ID.fullmatch(record["rebound_revision"])
                                             and not record["request"].get("standing")
                                             and OBJECT_ID.fullmatch(record["request"]["requested_revision"])):
        refuse(f"invalid rebound revision: {path}")
    # A suspension is exactly the state and its two fields, on a standing record (see the header).
    if record["state"] == "suspended":
        nonempty(record, ["suspended_by", "suspended_from"])
        if record["suspended_from"] not in SUSPENDABLE or not record["request"].get("standing"):
            refuse(f"invalid suspension: {path}")
    elif {"suspended_by", "suspended_from"} & set(record):
        refuse(f"suspension fields on a record that is not suspended: {path}")
    if "window" in record and (record["window"] is not True or record["request"]["kind"] != "measurement"):
        refuse(f"invalid measurement window: {path}")
    if {"deadline", "deadline_at", "hold_opened_at", "hold_deadline_at"} & set(record):
        # Keep the legacy invariant for callers shipping the parent validator. Hold timing is
        # additional metadata; only this version's listing projects it as the effective deadline.
        try:
            seconds = deadline_ok(record.get("deadline"))
            created = datetime.fromisoformat(record["created_at"])
            at = datetime.fromisoformat(record["deadline_at"]) if isinstance(record.get("deadline_at"), str) else None
            due = created + timedelta(seconds=seconds)
        except (ValueError, OverflowError):
            at = due = None
        if at is None or at.tzinfo is None or at != due or record.get("window") is not True:
            refuse(f"invalid window deadline: {path}")
        if {"hold_opened_at", "hold_deadline_at"} & set(record):
            try:
                created = datetime.fromisoformat(record["created_at"])
                seconds = deadline_ok(record["deadline"])
                if "hold_opened_at" not in record:
                    raise ValueError("missing hold opening")
                opened = record["hold_opened_at"]
                origin = created if opened is None else datetime.fromisoformat(opened)
                end = datetime.fromisoformat(record["hold_deadline_at"])
                if origin.tzinfo is None or origin < created:
                    raise ValueError("invalid hold opening")
                expected = origin + timedelta(seconds=seconds + (WINDOW_START_WAIT if opened is None else 0))
                if end.tzinfo is None or end != expected:
                    raise ValueError("invalid hold deadline")
            except (ValueError, TypeError, KeyError, OverflowError):
                refuse(f"invalid window hold deadline: {path}")
    if "asked_deadline" in record:
        try:
            if record["asked_deadline"] is not None:
                deadline_ok(record["asked_deadline"])
            if "deadline" not in record:
                raise ValueError("no deadline was raised")
        except ValueError:
            refuse(f"invalid asked deadline: {path}")
    if record["state"] == "concluded":
        nonempty(record, ["verdict", "log"])
        if record["verdict"] not in {"pass", "fail", "timeout", "cancelled", "not-launched"}:
            refuse(f"invalid terminal verdict: {path}")
        if record["verdict"] != "not-launched":
            nonempty(record, ["observed_sha", "remote_checkout", "handle"])
    return record


WINDOW_DEADLINE_MAX = 7 * 24 * 3600   # a week: longer is no window, and any datetime holds it


def deadline_ok(value: Any) -> int:
    """A window's deadline: a positive whole number of seconds, never a boolean, at most
    ``WINDOW_DEADLINE_MAX`` (THE WINDOW'S DEADLINE)."""
    if type(value) is not int or not 1 <= value <= WINDOW_DEADLINE_MAX:
        refuse(f"a window's deadline must be a whole number of seconds from 1 to {WINDOW_DEADLINE_MAX},"
               f" not {json.dumps(value)}")
    return value


def set_budget(record: Record, seconds: int) -> None:
    """THE WINDOW'S DEADLINE of a window whose hold has not opened: ``seconds``, its pending
    launch/drain bound beside it; the hold's opening starts the actual budget."""
    created = datetime.fromisoformat(record["created_at"])
    record["deadline"] = seconds
    record["hold_opened_at"] = None
    record["deadline_at"] = (created + timedelta(seconds=seconds)).isoformat()
    record["hold_deadline_at"] = (created + timedelta(seconds=WINDOW_START_WAIT + seconds)).isoformat()


def raise_budget(record: Record, seconds: int) -> bool:
    """THE HOLD'S DEADLINE (see the header): raise an unopened window's budget to ``seconds``;
    whether it moved."""
    unopened = "deadline" not in record or ("hold_opened_at" in record and record["hold_opened_at"] is None)
    if record.get("window") is not True or not unopened or seconds <= record.get("deadline", 0):
        return False
    record.setdefault("asked_deadline", record.get("deadline"))
    set_budget(record, seconds)
    return True


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def halt_generation(marker: str | None) -> str | None:
    if marker is None:
        return None
    first_line = marker.splitlines()[0] if marker.splitlines() else ""
    match = re.match(r"^\S+ id=(\S+) ", first_line)
    # Also recognizes records saved by the earlier full-marker representation.
    return match.group(1) if match else first_line


def standing_halts(root: Path) -> set[str]:
    """The generations of the halts that stand (lease.py's two marker paths), for THE MERGE LISTING."""
    found: set[str] = set()
    for marker in (root / "HALT", *(root / "leases").glob("*/HALT")):
        try:
            generation = halt_generation(marker.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if generation:
            found.add(generation)
    return found


def halt_here(root: str) -> Halt:
    """The halt that stops this caller, as lease.py's ``standing_halt`` reads it: the wider of the fleet-wide one
    and its own wave's, in the lease directory LEASE_MUTATION exported (FLEET_LEASE), the fleet-wide one on a tie."""
    own_lease = os.environ.get("FLEET_LEASE")
    found = Halt()
    for path in [Path(root) / "HALT", *([Path(own_lease) / "HALT"] if own_lease else [])]:
        if absent(path):
            continue
        text = path.read_text()
        generation = halt_generation(text)
        if generation is None or not generation.strip():
            refuse("invalid empty halt record")
        halt = Halt(generation, text, LAUNCHES_ONLY.match(text) is None)
        if halt.stops_runs:
            return halt
        if found.generation is None:
            found = halt
    return found


def merge_facts(record: Record, halts: set[str]) -> Record:
    """THE MERGE LISTING's two derived fields of one record (the header)."""
    facts: Record = {}
    if record["state"] != "concluded":
        if (commit := bound_commit(record)) is not None:
            facts["bound_revision"] = commit
        if "halt_identity" in record:
            facts["halt_stands"] = halt_generation(record["halt_identity"]) in halts
    return facts


def correctness_slots(spec: str, canonical_hosts: set[str]) -> dict[str, int]:
    """`<box>=<n>` pairs; a box the spec does not name has one slot."""
    slots: dict[str, int] = {}
    for pair in spec.split():
        box, _, count = pair.partition("=")
        if not box or not count.isdigit() or int(count) < 1:
            raise AssignmentInput(f"FLEET_BOX_CORRECTNESS_SLOTS entry must be <box>=<positive n>: {pair}")
        if box not in canonical_hosts:
            raise AssignmentInput(f"FLEET_BOX_CORRECTNESS_SLOTS names {box}, which is not in FLEET_BOXES")
        slots[box] = int(count)
    return slots


def endpoint_boxes(spec: str) -> dict[str, str]:
    """The endpoint map as {casefolded alias: box}; each row is `<box> <alias>...`."""
    boxes: dict[str, str] = {}
    for row in spec.splitlines():
        words = row.split()
        for alias in words:
            owner = boxes.setdefault(alias.casefold(), words[0])
            if owner != words[0]:
                refuse(f"the endpoint map puts {alias} on both {owner} and {words[0]}; fix ENDPOINT_MAP in wake-lab.sh")
    return boxes


def check_one_entry_per_box(roster: list[str], map_spec: str) -> None:
    """Refuse a roster naming two aliases of one physical box (see the header)."""
    boxes = endpoint_boxes(map_spec)
    seen: dict[str, str] = {}
    for entry in roster:
        box = boxes.get(entry.casefold(), entry.casefold())
        other = seen.setdefault(box, entry)
        if other != entry:
            refuse(f"FLEET_BOXES lists {other} and {entry}, two aliases of the one box {box}: a measurement "
                   f"on one would not exclude a run on the other; keep one entry per physical box")


def on_one_box(selected: list[Record], host: str, boxes: str, map_spec: str) -> list[Record]:
    """`list --host` (ludics-lite#557): the records whose execution host is the same box as `host`,
    by the one-box rule of the header (the endpoint map's rows, then case), so an alias (`rog`)
    selects its roster entry's (`rog-nv-linux`) records. A host that is no roster entry's box is
    refused rather than answered with an empty list a typo would read as an idle box."""
    wanted = box_key(host, map_spec)
    if wanted not in {box_key(entry, map_spec) for entry in boxes.split()}:
        refuse(f"list --host {host}: no FLEET_BOXES entry ({boxes}) is that box, by the endpoint map or by case")
    return [record for record in selected if box_key(record["request"]["execution_host"], map_spec) == wanted]


def box_key(name: str, map_spec: str) -> str:
    """Which box ``name`` is, by the one-box rule of the header: its endpoint-map row, then case."""
    return endpoint_boxes(map_spec).get(name.casefold(), name).casefold()


LANE_LOCKS: list[int] = []   # lane-lock descriptors held SHARED until this process exits (see the header)


def check_lab_host(host: str, box: str, anchor: str, lab: str) -> None:
    """Refuse unless this anchor is the machine whose lock directory holds the lab's lane locks."""
    if not anchor or not lab:
        raise AssignmentInput(f"{host} is lab box {box}, and the anchor's and lab host's names were not passed, so this "
                              "anchor cannot be shown to hold the lab's lane locks")
    if anchor.casefold() != lab.casefold():
        raise AssignmentInput(f"{host} is lab box {box}, whose lane lock is a flock on the lab host {lab} (FLEET_LAB_HOST), "
                              f"but this registry, on the anchor {anchor} (FLEET_ANCHOR), reads {anchor}'s lock directory, "
                              "so a running lane could not be seen: the anchor must be the machine that runs "
                              "wake-lab.sh and the sweep, and FLEET_LAB_HOST names that machine")
    site = Path(os.environ.get("WAKE_LAB_HOSTS") or Path.home() / ".config/wake-lab/hosts.sh")
    if not (site.is_file() and os.access(site, os.R_OK)):
        raise AssignmentInput(f"{host} is lab box {box}, and the anchor {anchor}, declared the lab host, has no readable "
                              f"wake-lab site file ({site}), so it cannot be the machine whose wake-lab.sh drives the "
                              "lab and holds its lane locks: a running lane could not be seen")


def check_lane_lock(host: str, map_spec: str, anchor: str, lab: str) -> None:
    """Refuse a measurement on a box whose lab LANE lock is held; hold it shared if free."""
    box = endpoint_boxes(map_spec).get(host.casefold())
    if box is None:
        return
    check_lab_host(host, box, anchor, lab)
    directory = Path(os.environ.get("WAKE_LAB_LOCK_DIR") or Path.home() / ".local/state/wake-lab")
    path = directory / (box + ".lock")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDONLY | os.O_CREAT, 0o644)
    except OSError:
        return
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        try:
            with open(descriptor, errors="replace", closefd=False) as stream:
                line = stream.readline()
        except OSError:
            line = ""
        os.close(descriptor)
        holder = re.sub(r"[\x00-\x1f\x7f]", "", line)[:200] or "an unnamed holder"
        refuse(f"{host} is lab box {box}, whose lane lock is held by {holder} ({path}): a measurement "
               f"needs the box to itself; wait for that lane to end (`wake-lab.sh status {box}`)")
    except OSError as exc:
        os.close(descriptor)
        refuse(f"{host} is lab box {box}, whose lane lock {path} could not be probed ({exc}), so a sweep "
               f"lane there cannot be ruled out")
    LANE_LOCKS.append(descriptor)


CONCLUSION_MARKS = ("unreached_leg", "never_started")  # THE RELEASE's, each beside `not-launched` alone


def unreached_refusal(record: Record, mark: str = "unreached_leg") -> str:
    """THE RELEASE's conclusion clauses (see the header): why ``record`` cannot be concluded
    ``not-launched`` under ``mark``, or '' when it can. Read by ``execution conclude --unreached-leg``
    and ``--never-started`` on the listing, and again here under the lock when that conclusion commits."""
    identity = record.get("request_id")
    state = record.get("state")
    request = record.get("request")
    if state != "launching" and not (mark == "never_started" and state == "reserved"):
        return (f"{identity} is {state}, not {'reserved or ' if mark == 'never_started' else ''}launching"
                " (dispatched, with nothing recorded since)")
    fields: dict[str, Any] = cast(dict[str, Any], request) if isinstance(request, dict) else {}
    if fields.get("standing") is True:
        return f"{identity} is a standing reservation, which its worker's hand-back concludes"
    if fields.get("transport") == "coordinator" or record.get("tip_run") is True:
        # The coordinator's own launchers (tip-run, windows-witness) run their command with no leg.
        return f"{identity} is a coordinator request, whose launcher runs it with no leg to release"
    for key in ("observed_sha", "handle", "remote_checkout", "log"):
        if key in record:
            return f"{identity} records {key} {record[key]}: evidence of a run"
    if record.get("hold_opened_at") is not None:
        return f"{identity}'s measurement hold opened at {record['hold_opened_at']}: its runner may run"
    if "released_at" in record:
        return (f"a leg of {identity} was released to its box at {record['released_at']}: its body was sent,"
                " so a runner may have started")
    return ""


RETRIED = "retried"  # in ``conclude``'s answer only, never in a record: the identical conclusion was already on record


def lease_free(record: Record, compact: bool = False) -> Record:
    """A record as this module prints it, in a listing or an action's answer (THE LEASE TOKEN):
    never its ``lease_token``, nor, compact, its ``history``."""
    # status.SECRET_KEYS also filters compact records before publishing them.
    hidden = {"lease_token", "history"} if compact else {"lease_token"}
    return {key: value for key, value in record.items() if key not in hidden}


def check_capacity(data: Record, records: dict[str, Record], canonical_hosts: set[str], slots_spec: str,
                   window: bool = False, reserved_by: str | None = None, need: str | None = None,
                   need_limit: int | None = None) -> str | None:
    """Refuse when the requested host cannot take this assignment beside the outstanding ones.

    Returns the open measurement window a standing request is queued behind, if any."""
    host, kind = data["execution_host"], data["kind"]
    slots = correctness_slots(slots_spec, canonical_hosts)
    outstanding = [r for r in records.values()
                   if r["state"] != "concluded" and r["request"]["execution_host"] == host]
    if window:
        # A window suspends the standing records and nothing else (see the header).
        outstanding = [r for r in outstanding if not r["request"].get("standing")]
    if not outstanding:
        return None
    owners = owner_list(outstanding)
    measuring = [r for r in outstanding if r["request"]["kind"] == "measurement"]
    # THE HOLDER'S FACTS (see the header): the measurement's own clause, after the words above it.
    now = datetime.now(timezone.utc)
    facts = "".join(f"; {holder_facts(r, now)}" for r in measuring)
    if window:
        opened = [r["request_id"] for r in measuring if r.get("window")]
        if opened:
            raise HeldRefusal(f"measurement window {opened[0]} is already open on {host}; open the next one when it"
                              f" concludes{facts}", measuring, now)
        message = (f"box owned by {owners} (a measurement window suspends only standing reservations, "
                   f"and needs {host} otherwise to itself){facts}")
        if measuring:
            raise HeldRefusal(message, measuring, now)
        refuse(message)
    if kind == "measurement":
        hint = ("; every one is standing, which `fleet-worker.sh execution window` suspends for the measurement"
                if all(r["request"].get("standing") for r in outstanding) else "")
        refuse(f"box owned by {owners} (measurement needs {host} to itself{hint}){facts}")
    if measuring:
        windows = [r["request_id"] for r in measuring if r.get("window")]
        if windows and data.get("standing"):
            return windows[0]
        raise HeldCapacityRefusal(f"box owned by {owners} (a measurement holds {host} exclusively){facts}", measuring, now)
    # Standing iteration records hold nothing at run time, so they neither fill a slot nor can
    # be refused for want of one; they remain outstanding for measurement exclusivity above.
    if data.get("standing"):
        return None
    if need is not None and need_limit is not None:
        check_need_limit(data, records, need, need_limit)
    counted = [r for r in outstanding if not r["request"].get("standing")]
    cap = slots.get(host, 1)
    reserved = reservation_on(records, host)
    if reserved is not None:
        # THE SLOT RESERVATION: the run in the reserved slot is bounded by it, every other one by the rest.
        if reserved_by is not None:
            return None
        mine = reserved["request_id"].lower()
        counted = [r for r in counted if str(r.get("reserved_by", "")).lower() != mine]
        if len(counted) >= cap - 1:
            raise CapacityRefusal(f"correctness slots {len(counted)}/{cap - 1} on {host} taken; one more is reserved for"
                                  f" the integration loop by {reserved['request_id']}{slot_holders(outstanding, counted, reserved)}")
        return None
    if len(counted) >= cap:
        raise CapacityRefusal(f"correctness slots {len(counted)}/{cap} on {host} taken{slot_holders(outstanding, counted, None)}")
    return None


def check_need_limit(request: Record, records: dict[str, Record], need: str, limit: int) -> None:
    """THE NEED's refusal (see the header) of one more run of ``need`` on the box of ``request``."""
    host = request["execution_host"]
    runs = [r for r in records.values() if r["state"] != "concluded" and r["request"]["execution_host"] == host
            and not r["request"].get("standing") and of_need(r, request, need)]
    if len(runs) >= limit:
        raise LimitRefusal(f"{host} has {len(runs)} of the {limit} runs of need {need} it takes at once; held by"
                           f" {owner_list(runs)}", need, limit, runs)


def owner_list(records: list[Record]) -> str:
    """The records a refusal names, each as its worker, request and coordinator."""
    return ", ".join(f"{one_line(r['request']['worker'])} request={r['request_id']} coordinator={r['coordinator']}"
                     for r in records)


# Every control and line separator, and the lone surrogates, which JSON text can carry and no UTF-8
# file or stream can.
LINE_BREAKING = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def one_line(value: Any) -> str:
    """A request's free text (its wave, its worker) as one line of a refusal: every control or
    line-separating character, and every lone surrogate, written as its ``\\uXXXX`` escape, so no
    payload splits the line a reader keeps (waveloop's `NOT STARTED` line; THE HOLDER'S FACTS) or
    stops the writer encoding it (wavedrive.py's A LONG WINDOW)."""
    return LINE_BREAKING.sub(lambda found: f"\\u{ord(found.group()):04x}", str(value))


def holder_facts(record: Record, now: datetime | None = None) -> str:
    """THE HOLDER'S FACTS (see the header): one clause naming a measurement's wave, task and
    deadline. ``now`` is this anchor's clock; without it the minutes are the listing's
    ``deadline_left``, and absent that they are not given. Read defensively: a near-side caller
    hands it a record off a listing."""
    request = as_object(record.get("request")) or {}
    what = "measurement window" if record.get("window") is True else "measurement"
    owner = (f"{what} {one_line(record.get('request_id'))} of wave {one_line(request.get('wave'))},"
             f" task {one_line(request.get('worker'))}")
    at = record.get("hold_deadline_at") or record.get("deadline_at")
    when: datetime | None = None
    if isinstance(at, str):
        with contextlib.suppress(ValueError):
            when = datetime.fromisoformat(at)
    if when is None or when.tzinfo is None:
        due = "with no deadline recorded"
    else:
        left = record.get("deadline_left")
        seconds = time_left(cast(str, at), now) if now is not None else left if type(left) is int else None
        due = f"due by {at}" + ("" if seconds is None else " (past due)" if seconds <= 0
                                else f" (in {math.ceil(seconds / 60)} min)")
    opened = ("; its hold has not opened yet, and its budget starts when it does"
              if "hold_opened_at" in record and record["hold_opened_at"] is None else "")
    return f"{owner}, {due}{opened}"


def seconds_left(record: Record, now: datetime) -> int | None:
    """THE HELD BOX's ``left``."""
    at = record.get("hold_deadline_at") or record.get("deadline_at")
    return None if at is None else signed_left(at, now)


def suspended_refusal(record: Record, records: dict[str, Record]) -> str:
    """Why a suspended record takes no `run`, dispatch, record or reconcile, with its window's facts
    (THE HOLDER'S FACTS) when that window is in ``records``."""
    holder = records.get(str(record["suspended_by"]))
    return (f"{record['request_id']} is suspended by measurement window {record['suspended_by']}, which restores it "
            f"when it concludes; conclude it only once its worker has handed back"
            + (f"; {holder_facts(holder, datetime.now(timezone.utc))}" if holder is not None else ""))


def pending_facts(mark: Record) -> str:
    """THE HOLDER'S FACTS for a pending window's mark (see the header): it has no deadline yet."""
    budget = mark.get("deadline")
    lapse = mark.get("expires_left")
    return (f"pending window {one_line(mark.get('id'))} of wave {one_line(mark.get('wave'))},"
            f" task {one_line(mark.get('worker'))}, not open yet,"
            " so no deadline runs; "
            + (f"once its hold opens it is due within {math.ceil(budget / 60)} min" if type(budget) is int and budget > 0
               else "it records no budget")
            + (f"; its mark lapses in {math.ceil(lapse / 60)} min unless it is asked again"
               if type(lapse) is int and lapse > 0 else ""))


def slot_holders(outstanding: list[Record], counted: list[Record], reserved: Record | None) -> str:
    """A slot-count refusal's tail (ludics#1706): the records it counted, named, then the standing
    ones as a count, since a standing record holds no slot and concluding one frees none. The slot
    reservation is no such record (its clause names it), nor is the loop run it admits."""
    standing = [r for r in outstanding if r["request"].get("standing") and r is not reserved]
    tail = f"; held by {owner_list(counted)}" if counted else ""  # none when the reservation is the whole cap
    if standing:
        tail += f"; {len(standing)} standing record{'s hold' if len(standing) != 1 else ' holds'} no slot"
    return tail


def standing_on_host(records: Iterable[Record], host: str) -> list[Record]:
    """The unconcluded standing reservations on ``host``, whoever's: what a measurement window there
    suspends (those already suspended are another window's, or this one's on a retry) and restores."""
    return [r for r in records if r.get("state") != "concluded" and (request := as_object(r.get("request"))) is not None
            and request.get("execution_host") == host and request.get("standing") is True]


def displaced_workers(records: Iterable[Record], host: str, wave: Any, worker: Any) -> list[Record]:
    """Of ``standing_on_host``, the reservations of workers other than the one a measurement on ``host``
    is for (its ``wave`` and ``worker``, together): a worker's transport only, so never the integration
    loop's slot reservation, a ``coordinator`` record. A standing reservation is a live claim until it
    is concluded; no process and no board is read."""
    return [r for r in standing_on_host(records, host) if r["request"].get("transport") in WORKER_TRANSPORTS
            and (r["request"].get("wave"), r["request"].get("worker")) != (wave, worker)]


def suspend(record: Record, window: str, now: str, coordinator: str) -> None:
    """Move a standing record into the window's suspension (see the header)."""
    record["suspended_from"] = record["state"]
    record["state"] = "suspended"
    record["suspended_by"] = window
    record["updated_at"] = now
    record["history"].append({"at": now, "coordinator": coordinator, "action": "suspend", "data": {
        "request_id": record["request_id"], "evidence": f"suspended by measurement window {window}"}})


class Gap(ValueError):
    """A new window inside the gap after its box's last measurement (see the header): not a
    refusal of the request, an answer the near side waits out."""

    def __init__(self, answer: Record, line: str) -> None:
        super().__init__(line)
        self.answer = answer


def check_gap(host: str, gap: int, records: dict[str, Record], now: datetime, waiting: list[str]) -> None:
    """Raise Gap when a measurement on ``host`` concluded less than ``gap`` seconds before ``now``
    and batches are waiting for the box (``waiting``, the waiter ids ``fresh_waiters`` read; see
    the header)."""
    if gap <= 0 or not waiting:
        return
    ended: list[tuple[datetime, str]] = []
    for r in records.values():
        if (r["state"] == "concluded" and r["request"]["execution_host"] == host
                and r["request"]["kind"] == "measurement"):
            try:
                at = datetime.fromisoformat(r["updated_at"])
            except ValueError:
                refuse(f"{r['request_id']}: updated_at {r['updated_at']!r} is no ISO 8601 time, so the gap"
                       f" after it cannot be measured")
            ended.append((at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc), r["request_id"]))
    if not ended:
        return
    at, after = max(ended)
    ago = (now - at).total_seconds()
    if ago >= gap:
        return
    # A conclusion stamped ahead of this clock (one stepped back) waits the gap and no more: the near
    # side asks again with the gap less what it has waited, so its whole wait is the gap at most.
    wait = min(gap, max(1, int(gap - ago + 0.999)))
    raise Gap({"gap": {"box": host, "after": after, "ago": max(0, int(ago)), "gap": gap, "wait": wait,
                       "waiting": waiting}},
              f"measurement {after} concluded on {host} {max(0, int(ago))}s ago, and batches are waiting for"
              f" {host} ({', '.join(waiting)}): they get {gap}s to take its slots before the next window"
              f" (ludics-lite#667, #719); {wait}s to go")


PENDING_TTL = 1800  # seconds a pending window's mark holds a reserved loop back unless renewed


class Pending(Gap):
    """A new window its box's non-standing records keep from opening (THE PENDING WINDOW): marked, not
    refused, an answer its coordinator retries."""


def window_blockers(host: str, records: dict[str, Record]) -> list[str]:
    """The outstanding non-standing correctness records on ``host`` a new window cannot open beside;
    none while a measurement is outstanding there, whose window is refused as before (see the header)."""
    outstanding = [r for r in records.values() if r["state"] != "concluded" and r["request"]["execution_host"] == host
                   and not r["request"].get("standing")]
    if any(r["request"]["kind"] == "measurement" for r in outstanding):
        return []
    return sorted(r["request_id"] for r in outstanding)


def sweep_pending(directory: Path, now: datetime) -> None:
    """Remove every pending-window mark already expired (an unreadable one is left for a person)."""
    for path in directory.glob("*.json"):
        try:
            existing = as_object(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
        expires = waiter_time(existing.get("expires")) if existing is not None else None
        if expires is not None and expires <= now:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()


def mark_pending(directory: Path, request: Record, identity: str, blockers: list[str], now: datetime,
                 deadline: int | None = None) -> NoReturn:
    """THE PENDING WINDOW's mark, written whole, then its answer (exit 3). ``deadline`` is the window's
    budget, which the mark carries for THE HOLDER'S FACTS."""
    directory.mkdir(parents=True, exist_ok=True)
    sweep_pending(directory, now)
    host = request["execution_host"]
    expires = now + timedelta(seconds=PENDING_TTL)
    mark = {"box": host, "id": identity, "worker": request["worker"], "wave": request["wave"], "deadline": deadline,
            "seen": now.isoformat(), "expires": expires.isoformat()}
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(mark, stream)
            stream.write("\n")
        os.replace(temporary, directory / (identity.lower() + ".json"))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    raise Pending({"pending": {"box": host, "id": identity, "blockers": blockers, "expires": expires.isoformat()}},
                  f"window {identity} pending: {', '.join(blockers)} outstanding on {host}, so it cannot open yet;"
                  f" a reserved integration loop starts no new run there for {PENDING_TTL}s unless the window is asked"
                  f" again; ask again once they conclude (THE PENDING WINDOW)")


def live_pending(directory: Path, now: datetime) -> list[Record]:
    """The live pending-window marks, each with ``expires_left`` by this clock. A mark this cannot read
    is listed as a mark on no box, named by its file, so a reader can say so."""
    if absent(directory):
        return []
    try:
        names = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
    except OSError:
        # Fail-closed, as fresh_waiters is: a directory it cannot list may hold live marks.
        return [{"id": f"{directory} (unlistable)", "unreadable": True}]
    marks: list[Record] = []
    for path in (directory / name for name in names):
        try:
            data = as_object(json.loads(path.read_text()))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            data = None
        expires = waiter_time(data.get("expires")) if data is not None else None
        if data is None or expires is None or not isinstance(data.get("box"), str):
            marks.append({"id": path.stem, "unreadable": True})
        elif expires > now:
            marks.append({**data, "expires_left": math.ceil((expires - now).total_seconds())})
    return marks


WAITER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
WAITER_FIELDS = {"id", "command", "ttl"}   # and exactly one of `box` and `request`
WAITER_TTL_MAX = 3600


def waiter_time(value: Any) -> datetime | None:
    """A waiter file's ISO 8601 time, as UTC when naive; None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def fresh_waiters(directory: Path, host: str, map_spec: str, now: datetime) -> list[str]:
    """The ids of the waiters on ``host``'s box whose heartbeat has not expired at ``now`` (THE
    WAITERS in the header). Fail-closed toward the gap: a waiter file this cannot read or parse
    counts as a waiter on every box, named by its file, since the cost of a wrong guess either way
    is a gap paid (60 s) against a batch starved (its whole --wait-window bound). A directory this
    cannot list counts the same way, as one waiter named by the directory (#1076)."""
    if absent(directory):
        return []
    try:
        names = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
    except OSError:
        return [f"{directory} (unreadable)"]
    wanted = box_key(host, map_spec)
    waiting: list[str] = []
    for path in (directory / name for name in names):
        try:
            data = as_object(json.loads(path.read_text()))
        except FileNotFoundError:
            continue   # released or expired since the listing: nobody waits there
        except (OSError, ValueError):
            data = None
        expires = waiter_time(data.get("expires")) if data is not None else None
        box = data.get("box") if data is not None else None
        if data is None or expires is None or not isinstance(box, str):
            waiting.append(f"{path.name} (unreadable)")
        elif expires > now and box_key(box, map_spec) == wanted:
            waiting.append(path.stem)
    return waiting


def record_waiter(directory: Path, waiter: Any, boxes: str, map_spec: str, now: datetime,
                  records: dict[str, Record]) -> None:
    """``wait``'s heartbeat (THE WAITERS in the header): one file per waiter, replaced whole, its
    expiry ``ttl`` seconds from this anchor's clock; and every other waiter file already expired
    is removed. A waiter named by ``request`` waits for that record's execution host; an unknown
    request records nothing (its caller refuses it on the listing)."""
    data = as_object(waiter)
    if data is not None and set(data) == {"id", "done"}:
        # The waiter no longer needs the gap (it holds its slot, or it was refused): its file goes.
        if data["done"] is not True or not isinstance(data["id"], str) or not WAITER_ID.fullmatch(data["id"]):
            refuse("a waiter that is done is {id, done: true}")
        with contextlib.suppress(FileNotFoundError):
            (directory / (data["id"] + ".json")).unlink()
        return
    if (data is None or not WAITER_FIELDS <= set(data) or set(data) - WAITER_FIELDS - {"box", "request"}
            or ("box" in data) == ("request" in data)):
        refuse("a waiter is {box or request, id, command, ttl}")
    nonempty(data, ["id", "command", "box" if "box" in data else "request"])
    if "request" in data:
        known = records.get(data["request"])
        if known is None:
            return
        data = {**data, "box": known["request"]["execution_host"]}
    if not WAITER_ID.fullmatch(data["id"]):
        refuse("invalid waiter id")
    ttl = data["ttl"]
    if type(ttl) is not int or not 0 < ttl <= WAITER_TTL_MAX:
        refuse(f"a waiter's ttl must be a whole number of seconds from 1 to {WAITER_TTL_MAX}")
    if box_key(data["box"], map_spec) not in {box_key(entry, map_spec) for entry in boxes.split()}:
        refuse(f"waiter box {data['box']}: no FLEET_BOXES entry ({boxes}) is that box, by the endpoint map or by case")
    # Under `waiters/.lock`, which the caller holds (`lock_waiters`): the removal of expired files
    # and the renewal of one are serialized with each other and with a window's admission. Without
    # it, one waiter could read another's file expired, the owner renew it, and the first remove
    # the renewal, unseen until the next poll.
    for path in directory.glob("*.json"):
        try:
            existing = as_object(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue   # unreadable: fresh_waiters counts it; a person removes it
        expires = waiter_time(existing.get("expires")) if existing is not None else None
        if expires is not None and expires <= now:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
    record = {"box": data["box"], "id": data["id"], "command": data["command"][:300], "seen": now.isoformat(),
              "expires": (now + timedelta(seconds=ttl)).isoformat()}
    fd, temporary = tempfile.mkstemp(prefix=".waiter-", dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(record, stream)
            stream.write("\n")
        os.replace(temporary, directory / (data["id"] + ".json"))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def publish(directory: Path, record: Record) -> None:
    """Write one record atomically and durably: exactly one `os.replace` per record."""
    directory.mkdir(exist_ok=True)
    # Sync even on retry: an earlier failed sync may have left the new directory visible.
    sync_directory(directory.parent)
    fd, temporary = tempfile.mkstemp(prefix=".execution-", dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / (record["request_id"] + ".json"))
        sync_directory(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def payload_word(word: str) -> str:
    """The JSON payload argv names: the word itself, or for `-` the one JSON string on fd 3 (the
    header). boardstore.py carries the same reader: each shipped module is self-contained."""
    if word != "-":
        return word
    try:
        with open(3, "rb") as stream:
            data = stream.read()
    except OSError as exc:
        raise ValueError(f"payload `-` names file descriptor 3, which cannot be read ({exc.strerror})") from None
    text: Any = json.loads(data.decode("ascii"))
    if not isinstance(text, str):
        raise ValueError("the payload on file descriptor 3 must be one JSON string")
    return text


def absent(path: Path) -> bool:
    """True only when nothing is at ``path``: ``lstat``'s ENOENT (no file, no link). Any other
    failure to look it up raises, a refusal (#1076: ``Path.exists()`` is False on EACCES or ELOOP
    too, and ``Path.glob`` lists an unreadable directory as empty, so either read an unreadable
    ledger or halt as "nothing there"). Unlike ludics.fs.absent, this shipped helper does not
    walk ancestors: fs.absent also refuses a dangling ancestor, whose ENOENT here means absent.
    Keep this module self-contained for shipment to the anchor.
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    return False


def load_records(directory: Path) -> dict[str, Record]:
    """Every record under ``executions/``, validated: a corrupt record blocks dispatch instead of
    silently making its box available, and so does a directory that cannot be listed (#1076)."""
    records: dict[str, Record] = {}
    if absent(directory):
        return records
    for name in sorted(name for name in os.listdir(directory) if name.endswith(".json")):
        path = directory / name
        records[path.stem] = validate_record(json.loads(path.read_text()), path)
    return records


WAITER_LOCKS: list[int] = []   # `waiters/.lock`, held until `run` returns (THE WAITERS)


def lock_waiters(directory: Path) -> None:
    """Take ``waiters/.lock`` exclusively until `run` returns: a heartbeat with the listing
    read after it, and a window from its waiter check through its publication, are serialized, so
    either the window sees the heartbeat or the listing sees the window (THE WAITERS)."""
    # parents: on a fresh anchor no lease has created the state root yet, and `wait` takes none.
    directory.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(directory / ".lock", os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    WAITER_LOCKS.append(descriptor)


LOCK_WAIT = 120   # seconds an action waits for `executions.lock` before it is refused (THE SNAPSHOT)
SNAPSHOT_LOCKS: list[int] = []   # `executions.lock`, held until `run` returns (THE SNAPSHOT)
WINDOW_START_WAIT = 3600  # bounded launch/drain allowance before a hold publishes its opening

READERS = {"list", "wait", "pending-windows", "halted"}   # the actions that take it SHARED; every other one EXCLUSIVE


def lock_snapshot(root: Path, shared: bool) -> None:
    """Take ``executions.lock`` under the state root, SHARED for a listing and EXCLUSIVE for any
    other action, polling for at most ``LOCK_WAIT`` seconds (THE SNAPSHOT in the header)."""
    # parents: on a fresh anchor no lease has created the state root yet, and `list` takes none.
    root.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(root / "executions.lock", os.O_CREAT | os.O_RDWR, 0o644)
    mode = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
    give_up, pause = time.monotonic() + LOCK_WAIT, 0.01
    while True:
        try:
            fcntl.flock(descriptor, mode)
            break
        except BlockingIOError:
            if time.monotonic() >= give_up:
                os.close(descriptor)
                refuse(f"the registry is busy: another action has held {root / 'executions.lock'} for {LOCK_WAIT}s"
                       " (ludics-lite#711); retry, and if it persists find the registry process holding it")
            time.sleep(pause)
            pause = min(pause * 2, 0.25)
        except OSError:
            os.close(descriptor)
            raise
    SNAPSHOT_LOCKS.append(descriptor)


def unlock_snapshot() -> None:
    """Release `executions.lock`, and `waiters/.lock` with it: `run` does, before it says anything."""
    while SNAPSHOT_LOCKS:
        os.close(SNAPSHOT_LOCKS.pop())
    while WAITER_LOCKS:
        os.close(WAITER_LOCKS.pop())


def signed_left(deadline_at: str, now: datetime) -> int:
    """Whole seconds to `deadline_at` by this clock, rounded UP while any time is left, so a waiter never
    gives up before the deadline; negative once past, so a reader can allow a margin."""
    return math.ceil((datetime.fromisoformat(deadline_at) - now).total_seconds())


def time_left(deadline_at: str, now: datetime) -> int:
    """A listing's `deadline_left`: ``signed_left``, 0 once the deadline has passed."""
    return max(0, signed_left(deadline_at, now))


def main(argv: list[str]) -> None:
    root, action, coordinator, token, word, boxes = argv[1:7]
    raw = payload_word(word)
    slots_spec = argv[7] if len(argv) > 7 else ""
    map_spec = argv[8] if len(argv) > 8 else ""
    anchor, lab = (argv[9:11] + ["", ""])[:2]
    directory = Path(root) / "executions"
    # THE SNAPSHOT (ludics-lite#711): before anything reads the records, and before `wait`'s
    # `waiters/.lock` (the lock order in the header).
    lock_snapshot(Path(root), shared=action in READERS)
    if action == "wait":
        # THE WAITERS (ludics-lite#719): the heartbeat, then -- under the same lock, which an admitted
        # window holds until it is published -- the listing `list` gives, read after it.
        payload = as_object(json.loads(raw))
        if payload is None or "waiter" not in payload:
            refuse("a wait payload is {waiter, ...list options}")
        lock_waiters(Path(root) / "waiters")
        record_waiter(Path(root) / "waiters", payload["waiter"], boxes, map_spec, datetime.now(timezone.utc),
                      load_records(directory))
        raw = json.dumps({key: value for key, value in payload.items() if key != "waiter"})
        action = "list"
    if action == "pending-windows":
        # THE PENDING WINDOW's reader: the live marks, nothing written.
        if as_object(json.loads(raw)) != {}:
            refuse("a pending-windows read takes the empty payload {}")
        print(json.dumps(live_pending(Path(root) / "pending-windows", datetime.now(timezone.utc))))
        return
    records = load_records(directory)
    if action == "list":
        options = as_object(json.loads(raw))
        # Only the driver's unfiltered snapshot pairs marks with records. Ordinary listings and
        # waiter replies remain arrays of execution records, even while a window is pending.
        drive = (argv[2] == "list" and options is not None and set(options) == {"active", "compact", "pending"}
                 and all(value is True for value in options.values()))
        if drive and options is not None:
            del options["pending"]
        if (options is None or set(options) - {"active", "compact", "host", "inputs"}
                or any(type(value) is not bool for key, value in options.items() if key != "host")):
            refuse("list options must be active/compact/inputs booleans and a host")
        if "host" in options:
            nonempty(options, ["host"])
        flags = options
        # Validate the entire ledger above before filtering: a compact view must not hide
        # corrupt ownership evidence, including a malformed terminal record.
        selected = [record for record in records.values()
                    if not flags.get("active") or record["state"] != "concluded" or (flags.get("inputs") and "inputs" in record)]
        if "host" in flags:
            selected = on_one_box(selected, flags["host"], boxes, map_spec)
        selected = [lease_free(record, compact=bool(flags.get("compact"))) for record in selected]
        # THE WINDOW'S DEADLINE: the time left by THIS clock, so a waiter on another host compares no
        # clocks (a listing's field only, never written to a record).
        now = datetime.now(timezone.utc)
        for index, record in enumerate(selected):
            if "deadline_at" in record:
                at = record.get("hold_deadline_at", record["deadline_at"])
                selected[index] = record | {"deadline_at": at, "deadline_left": time_left(at, now)}
            if (ended := waiter_time(record.get("leg_ended_at"))) is not None:
                selected[index]["leg_ended_ago"] = max(0, int((now - ended).total_seconds()))
        if flags.get("inputs"):
            halts = standing_halts(Path(root))
            selected = [record | merge_facts(record, halts) for record in selected]
        if drive:
            print(json.dumps({"records": selected, "pending": live_pending(Path(root) / "pending-windows", now)}))
        else:
            print(json.dumps(selected, indent=None if flags.get("compact") else 2))
        return
    decoded: Any = json.loads(raw)
    if action == "halted":
        payload = as_object(decoded)
        if payload is None or set(payload) != {"requests"}:
            refuse("a halted payload is {requests: [<reservation>, ...]}")
        print(json.dumps(halted_requests(payload["requests"], records, token, halt_here(root))))
        return
    window_box: str | None = None
    window_gap = 0
    window_deadline: int | None = None   # THE WINDOW'S DEADLINE (see the header)
    if action == "window":
        payload = as_object(decoded)
        if payload is None or set(payload) - {"gap", "deadline"} != {"box", "request"}:
            refuse("window payload must be {box, request}, with an optional gap and deadline")
        nonempty(payload, ["box"])
        gap_value = payload.get("gap", 0)
        if type(gap_value) is not int or gap_value < 0:
            refuse("a window's gap must be a whole number of seconds")
        if "deadline" in payload:
            window_deadline = deadline_ok(payload["deadline"])
        window_box, window_gap, decoded = cast(str, payload["box"]), gap_value, payload["request"]
    request_data = as_object(decoded)
    if request_data is None:
        refuse("request must be a JSON object")
    data: Record = request_data
    nonempty(data, ["request_id"])
    identity = data["request_id"]
    check_request_id(identity, records)
    clock = datetime.now(timezone.utc)
    now = clock.isoformat()
    halt = halt_here(root)
    record: Record | None = records.get(identity)
    named = (record["request"] if record is not None else data).get("repository")
    if isinstance(named, str) and (holder := other_wave(named)) is not None:
        refuse(f"request {identity} is {named}'s, which is in the lease of {holder}: that wave's coordinator owns it")
    events: list[tuple[str, Record]] = []   # (action, data) pairs appended to the history, in order
    before: list[Record] = []   # other records to publish BEFORE this one (a window's restorations)
    after: list[Record] = []    # other records to publish AFTER this one (a window's suspensions)
    canonical_hosts: set[str] = set()
    if action in {"reserve", "run", "dispatch", "window"}:
        roster = list(dict.fromkeys(boxes.split()))   # a repeated entry is the same entry
        canonical_hosts = set(roster)
        if not canonical_hosts:
            raise AssignmentInput("FLEET_BOXES must name the canonical fleet hosts")
        try:
            check_one_entry_per_box(roster, map_spec)
        except ValueError as exc:
            raise AssignmentInput(str(exc)) from exc
        # A changed roster cannot silently erase ownership recorded under an old alias.
        # Keep reads and evidence/conclusion available to reconcile those records.
        for existing in records.values():
            if existing["state"] != "concluded" and existing["request"]["execution_host"] not in canonical_hosts:
                raise AssignmentInput(f"reconcile noncanonical execution host on request {existing['request_id']} before dispatch")
    if action in {"reserve", "run", "window"}:
        # `run` is reserve + dispatch under one lock: the payload is the reservation, plus an
        # optional `evidence` for the dispatch step (ludics-lite: four calls per execution
        # were a third of a coordinator's tool calls on 2026-09-15). `window` is `run` for a
        # measurement that suspends its box's standing records (see the header).
        # THE CHECKOUT (see the header): beside the request, never in it.
        checkout = data.get("checkout")
        if "checkout" in data:
            checkout_ok(checkout)
        # THE HALT'S TRIAGE's box list rides beside the request as the checkout does (see the header).
        triage_boxes: list[str] | None = data.get("triage_boxes")
        # THE LOOP RUN UNDER A HALT's mark rides beside the request too (see the header).
        tip_run: bool | None = data.get("tip_run")
        # THE SLOT RESERVATION's mark rides beside the request as well (see the header).
        slot_reservation: bool | None = data.get("slot_reservation")
        reserved_by: str | None = data.get("reserved_by")
        integration_leg: str | None = data.get("integration_leg")
        # THE MEASUREMENT'S INPUTS and their owner ride beside the request too (see the header).
        inputs: list[str] | None = data.get("inputs")
        owner_branch: str | None = data.get("owner_branch")
        measured_branch: str | None = data.get("measured_branch")
        settings_only: bool | None = data.get("settings_only")
        # THE PLACED REQUEST's original id rides beside the request too (see the header).
        placed_for: str | None = data.get("placed_for")
        # THE OWED RUN's mark is this call's word, never the record's (see the header).
        owed = "owed_run" in data
        request = {k: v for k, v in data.items() if k not in BESIDE}
        # THE APPOINTED TRIAGE (see the header): resolved before any check reads the request.
        appointed_away = resolve_appointment(data, request, record, halt)
        if appointed_away:
            triage_boxes = None
        dispatch_evidence = ("measurement window opened: reserved and dispatched in one step (execution window)"
                             if action == "window" else "reserved and dispatched in one step (execution run)")
        if action in {"run", "window"}:
            request = {k: v for k, v in request.items() if k not in {"evidence", "resolved_revision"}}
            if "evidence" in data:
                nonempty(data, ["evidence"])
                dispatch_evidence = data["evidence"]
        try:
            validate_request(request, new=True)
        except ValueError as exc:
            raise AssignmentInput(str(exc)) from exc
        if request["execution_host"] not in canonical_hosts:
            raise AssignmentInput("execution_host must exactly match a canonical FLEET_BOXES entry")
        if action == "window":
            if request["kind"] != "measurement":
                refuse("a window opens for a measurement: kind must be measurement")
            if request["execution_host"] != window_box:
                refuse(f"the window is for {window_box}, but the measurement names {request['execution_host']}")
        if "tip_run" in data:
            tip_run = tip_run_ok(tip_run, action, request)
        if owed:
            owed_run_ok(data["owed_run"], action, request)
        if "slot_reservation" in data:
            slot_reservation = slot_reservation_ok(slot_reservation, action, request)
        if "reserved_by" in data:
            reserved_by = reserved_by_ok(reserved_by, tip_run)
            check_reserved_by(reserved_by, records, request["execution_host"])
        if "integration_leg" in data:
            integration_leg = integration_leg_ok(integration_leg, tip_run, request)
        if "inputs" in data:
            inputs = inputs_ok(inputs, request)
        if "owner_branch" in data:
            owner_branch = owner_branch_ok(owner_branch, inputs)
        if "measured_branch" in data:
            measured_branch = measured_branch_ok(measured_branch, owner_branch)
        if "settings_only" in data:
            settings_only = settings_only_ok(settings_only, inputs)
        if "placed_for" in data:
            try:
                placed_for = placed_for_ok(placed_for, action, request)
            except ValueError as exc:
                raise AssignmentInput(str(exc)) from exc
        movable = "movable" in data and movable_ok(data["movable"], action, request)
        need = need_ok(data["need"], action, request) if "need" in data else None
        need_limit = need_limit_ok(data["need_limit"], need) if "need_limit" in data else None
        if "triage_boxes" in data and not appointed_away:
            triage_boxes = triage_boxes_ok(triage_boxes, request)
            for box in triage_boxes:
                if box not in canonical_hosts:
                    refuse(f"triage_boxes entry {box} must exactly match a canonical FLEET_BOXES entry")
        queued: str | None = None      # the open window a standing request is admitted suspended by
        dispatch = action in {"run", "window"}
        if record:
            check_same_assignment(record, request, {
                "checkout": checkout, "triage_boxes": triage_boxes, "tip_run": tip_run, "slot_reservation": slot_reservation,
                "reserved_by": reserved_by, "integration_leg": integration_leg, "inputs": inputs, "owner_branch": owner_branch,
                "settings_only": settings_only, "placed_for": placed_for, "need": need})
            if action == "reserve":
                sync_directory(directory.parent)
                sync_directory(directory)
                print(json.dumps(lease_free(record), indent=2))
                return
            if action == "window":
                # A retried window never dispatches again: it finishes the suspensions below.
                check_window_retry(record)
                asked_deadline = record["asked_deadline"] if "asked_deadline" in record else record.get("deadline")
                if asked_deadline != window_deadline:
                    raise AssignmentInput(f"request_id already names a window with a different deadline"
                                          f" ({json.dumps(asked_deadline)}); a window's deadline is fixed when it opens")
                if record["state"] == "concluded":
                    sync_directory(directory.parent)
                    sync_directory(directory)
                    print(json.dumps(lease_free(record), indent=2))
                    return
                dispatch = False
            else:
                # A repeated `run` never repeats a launch: the connection that dropped after the
                # first one may have started the runner. Only a still-reserved own record proceeds.
                check_dispatchable(identity, record, records, token)
                if need is not None and need_limit is not None and not of_need(record, request, need):
                    check_need_limit(request, records, need, need_limit)   # this dispatch makes it one more
                # The dispatch step, rechecked: a reservation can wait hours for its launch.
                if record["request"]["kind"] == "measurement":
                    check_lane_lock(record["request"]["execution_host"], map_spec, anchor, lab)
        else:
            try:
                check_issue(request)
            except ValueError as exc:
                raise AssignmentInput(str(exc)) from exc
            if checkout is not None and dotted(checkout):  # a new record's alone: THE CHECKOUT (see the header)
                raise AssignmentInput(f"checkout {json.dumps(checkout)} must have no .. component: name the directory itself")
            # THE PLACED REQUEST (see the header): one request is dispatched once, on one box.
            check_placed_unique(identity, placed_for, records)
            try:
                check_placed_checkout(identity, placed_for, records, request["execution_host"], checkout)
            except AssignmentInput:
                # Two calls can choose one worktree for two runs. A limit the later one is over is said instead
                # (THE NEED): it sends that run on, where a taken worktree stops it.
                if need is not None and need_limit is not None:
                    check_need_limit(request, records, need, need_limit)
                raise
            if request.get("integration") and (facts := lease_facts()) is not None:
                held = cast(list[str], facts[cast(str, my_lease())])[2:]
                if request["repository"].lower() not in held:
                    refuse(f"an integration run is its repository's verdict, and {request['repository']} is not in your "
                           f"lease [{' '.join(held)}]")
            if request.get("standing") and checkout is None:
                refuse("a standing reservation must name its checkout: \"checkout\": the worker's worktree, absolute on "
                       "the execution host, which its hand-back's --observed-from must be (ludics-lite#731)")
            # Before the box: no box takes it while the halt stands, so none is worth a retry (THE OWED RUN).
            check_halt_reservation(data, request, halt)
            # THE PENDING WINDOW (see the header): the capacity refusal it replaces is answered last,
            # once every other admission check (the lane lock, the halt and its triage) has passed.
            blockers = window_blockers(request["execution_host"], records) if action == "window" else []
            queued = None if blockers else check_capacity(request, records, canonical_hosts, slots_spec,
                                                          window=action == "window", reserved_by=reserved_by,
                                                          need=need, need_limit=need_limit)
            if slot_reservation:
                check_slot_reservation(request, records, slots_spec, canonical_hosts)
            if request["kind"] == "measurement":
                check_lane_lock(request["execution_host"], map_spec, anchor, lab)
            if halt.generation is not None and "triage_reason" in request:
                nonempty(request, ["triage_reason"])
                # One explicitly named owner, not an unrestricted force flag (THE HALT'S TRIAGE).
                check_triage(request, triage_boxes, records, halt.generation, window=action == "window")
            if blockers:
                mark_pending(Path(root) / "pending-windows", request, identity, blockers, clock, window_deadline)
            if action == "window":
                # Last of the admission checks: a gap answer is retried, and only a window every
                # other check admits may wait for one.
                if window_gap > 0:
                    # Held from this check through the window's publication (THE WAITERS).
                    lock_waiters(Path(root) / "waiters")
                check_gap(request["execution_host"], window_gap, records, clock,
                          fresh_waiters(Path(root) / "waiters", request["execution_host"], map_spec, clock)
                          if window_gap > 0 else [])
            record = {"request_id": identity, "request": request, "coordinator": coordinator,
                      "lease_token": token, "state": "reserved", "created_at": now, "history": []}
            if "triage_reason" in request:
                record["halt_identity"] = halt.generation
            if action == "window":
                record["window"] = True
                if window_deadline is not None:
                    set_budget(record, window_deadline)
            if checkout is not None:
                record["checkout"] = checkout
            if triage_boxes is not None:
                record["triage_boxes"] = triage_boxes
            if tip_run:
                record["tip_run"] = True
            if slot_reservation:
                record["slot_reservation"] = True
            if reserved_by is not None:
                record["reserved_by"] = reserved_by
            if integration_leg is not None:
                record["integration_leg"] = integration_leg
            if inputs is not None:
                record["inputs"] = inputs
            if owner_branch is not None:
                record["owner_branch"] = owner_branch
            if measured_branch is not None:
                record["measured_branch"] = measured_branch
            if settings_only:
                record["settings_only"] = True
            if placed_for is not None:
                record["placed_for"] = placed_for
            if movable:
                record["movable"] = True
            if need is not None:
                record["need"] = need
            beside = {k: v for k, v in (("checkout", checkout), ("triage_boxes", triage_boxes), ("tip_run", tip_run),
                                        ("slot_reservation", slot_reservation), ("reserved_by", reserved_by),
                                        ("integration_leg", integration_leg), ("inputs", inputs), ("owner_branch", owner_branch),
                                        ("measured_branch", measured_branch), ("settings_only", settings_only), ("placed_for", placed_for),
                                        ("movable", movable or None), ("need", need))
                      if v is not None}
            events.append(("reserve", {**request, **beside}))
        if dispatch:
            under_halt = check_halt_dispatch(record, halt, owed)
            if need is not None:
                record["need"] = need   # a record from before THE NEED; any other already holds it
            record["state"] = "launching"
            dispatched: Record = {"request_id": identity, "evidence": dispatch_evidence + under_halt}
            resolve_dispatch(record, data.get("resolved_revision"), dispatched)
            events.append(("dispatch", dispatched))
        if queued:
            # Queued behind the open window rather than refused: restored when it concludes.
            record["suspended_from"] = record["state"]
            record["state"] = "suspended"
            record["suspended_by"] = queued
            events.append(("suspend", {"request_id": identity, "evidence": f"queued behind measurement window {queued}"}))
        if action == "window":
            # The measurement is published first: a crash before the suspensions leaves standing
            # records outstanding beside it (refused at run time all the same), which a retried
            # window finishes, never a record suspended by a measurement that does not exist.
            host = request["execution_host"]
            for other in standing_on_host(records.values(), host):
                if other["request_id"] != identity and other["state"] != "suspended":
                    suspend(other, identity, now, coordinator)
                    after.append(other)
    else:
        if record is None:
            refuse("unknown request_id")
        if set(data) - {"request_id", "state", "evidence", "observed_sha", "remote_checkout", "handle", "log", "verdict",
                        "execution_host", "resolved_revision", "pinned_backend", "full_loop", "rebound_revision",
                        "deadline", "leg_attempt", "credit", *CONCLUSION_MARKS}:
            refuse("unknown evidence fields")
        if "leg_attempt" in data:
            if action not in {"release", "hold-open", "leg-end"} or record.get("window") is not True or not valid_attempt(data["leg_attempt"]):
                refuse("leg_attempt requires a window release, hold-open or leg-end and 16 lowercase hex digits")
        if "deadline" in data:
            if action not in {"hold-open", "release"}:
                refuse("deadline is only valid for hold-open or release (THE HOLD'S DEADLINE)")
            deadline_ok(data["deadline"])
        marks = [mark for mark in CONCLUSION_MARKS if mark in data]
        for mark in marks:
            if action != "conclude" or data[mark] is not True or data.get("verdict") != "not-launched":
                refuse(f"{mark} is true, and only beside a not-launched conclusion (THE RELEASE)")
            if set(data) - {"request_id", "verdict", "log", "evidence", mark}:
                # What `conclude --unreached-leg` or `--never-started` composes, and nothing a run would carry.
                refuse(f"{'an' if mark == 'unreached_leg' else 'a'} {mark} conclusion carries request_id, verdict, log"
                       " and evidence only (THE RELEASE)")
        if "resolved_revision" in data and action != "dispatch":
            refuse("resolved_revision is only valid for dispatch")
        if ("rebound_revision" in data) != (action == "rebind"):
            refuse("rebound_revision is required for rebind, and only valid for it")
        if action != "conclude":
            nonempty(data, ["evidence"])
        # Evidence read on a named box binds to the box that was reserved: a run record at the
        # same path on another machine cannot conclude this assignment.
        if action in {"hold-open", "release", "leg-end"} and "execution_host" not in data:
            refuse(f"{action} requires execution_host")
        if "execution_host" in data:
            nonempty(data, ["execution_host"])
            if data["execution_host"] != record["request"]["execution_host"]:
                refuse(f"evidence from {data['execution_host']} cannot conclude an assignment reserved on {record['request']['execution_host']}")
            data = {k: v for k, v in data.items() if k != "execution_host"}
        if "verdict" in data and action != "conclude":
            refuse("verdict is only valid for conclude")
        if "state" in data and action not in {"record", "reconcile"}:
            refuse("state is only valid for record or reconcile")
        if "full_loop" in data or "pinned_backend" in data:
            # THE BACKEND MARK and THE LOOP'S COVERAGE (see the header): written by a record, both or
            # neither, the backend the purpose names, and the coverage written once.
            if action != "record":
                refuse("pinned_backend and full_loop are only valid for record")
            if ("full_loop" in data) != ("pinned_backend" in data):
                refuse("pinned_backend and full_loop are written together (the pin, and whether the run was the loop's full command)")
            pinned_backend_ok(data["pinned_backend"], record["request"])
            if not isinstance(data["full_loop"], bool):
                refuse(f"full_loop {json.dumps(data['full_loop'])} must be true or false")
            if "full_loop" in record and record["full_loop"] is not data["full_loop"]:
                refuse(f"full_loop is already {json.dumps(record['full_loop'])} on this record, and is never changed")
        if record["state"] == "concluded":
            # Terminal records are immutable; retries of the final payload are harmless. The answer alone
            # says it was one (RETRIED), for a caller whose own conclusion this may not have been.
            if action == "conclude" and record["history"][-1]["data"] == data:
                sync_directory(directory.parent)
                sync_directory(directory)
                print(json.dumps(lease_free(record) | {RETRIED: True}, indent=2))
                return
            refuse("assignment already concluded")
        if "credit" in data:
            if action != "conclude" or record["state"] != "launching" or halt.generation is not None:
                refuse("credit only concludes an unstarted tip-run outside a halt")
            check_credit({**record, **data, "state": "concluded"}, records)
            record["credit"] = data["credit"]
        if record["state"] == "suspended" and action not in {"conclude", "release"}:
            refuse(suspended_refusal(record, records))
        if action == "dispatch":
            if record["state"] != "reserved":
                refuse("dispatch requires reserved state; reconcile an uncertain launch")
            if record["lease_token"] != token:
                refuse("adopted assignment must be reconciled before dispatch")
            under_halt = check_halt_dispatch(record, halt)
            if under_halt:
                data = {**data, "evidence": data["evidence"] + under_halt}
            # Rechecked at dispatch, the moment the timed work starts: a reservation can wait hours
            # for its launch, and a lane harness that reads no registry can take the box meanwhile.
            if record["request"]["kind"] == "measurement":
                check_lane_lock(record["request"]["execution_host"], map_spec, anchor, lab)
            resolve_dispatch(record, data.get("resolved_revision"), {})
            state = "launching"
        elif action == "hold-open":
            if (set(data) - {"deadline", "leg_attempt"} != {"request_id", "evidence"} or record.get("window") is not True
                    or record["state"] not in {"launching", "running", "uncertain"}):
                refuse("hold-open requires a dispatched window and its execution_host")
            if "deadline" in data:
                raise_budget(record, data["deadline"])
            opens = "hold_opened_at" in record and record["hold_opened_at"] is None
            # A legacy holder supplies no attempt. Keep its near side's release until it reports.
            fresh = False
            if "released_at" in record and ("leg_attempt" in data or "leg_ended_at" in record):
                fresh = select_leg(record, data.get("leg_attempt"))
            if not opens and record["state"] != "launching":
                if fresh:
                    publish(directory, record)
                print(json.dumps(lease_free(record), indent=2))
                return
            if opens:
                record["hold_opened_at"] = now
                record["hold_deadline_at"] = (clock + timedelta(seconds=record["deadline"])).isoformat()
            state = "running"
        elif action == "release":
            # The original release stamp survives later attempts (THE RELEASE).
            if set(data) - {"deadline", "leg_attempt"} != {"request_id", "evidence"}:
                refuse("release takes request_id, execution_host, evidence, a deadline and a window leg_attempt only")
            if record["state"] not in {"launching", "running", "uncertain", "suspended"}:
                refuse(f"{identity} is {record['state']}, not dispatched: no leg of it is released")
            raised = "deadline" in data and raise_budget(record, data["deadline"])
            fresh = select_leg(record, data.get("leg_attempt"))
            if fresh or raised or "released_at" not in record:
                record.setdefault("released_at", now)
                publish(directory, record)
            else:
                sync_directory(directory.parent)
                sync_directory(directory)
            print(json.dumps(lease_free(record), indent=2))
            return
        elif action == "leg-end":
            if (set(data) != {"request_id", "evidence", "leg_attempt"} or record["state"] not in {"launching", "running", "uncertain"}
                    or data["leg_attempt"] != record.get("leg_attempt")):
                refuse("leg-end requires the current release attempt of a dispatched window")
            if "leg_ended_at" not in record:
                record["leg_ended_at"] = now
                publish(directory, record)
            print(json.dumps(lease_free(record), indent=2))
            return
        elif action == "record":
            if record["state"] not in {"launching", "running", "uncertain"}:
                refuse("record requires dispatch; use reconcile for recovered execution evidence")
            state = data.get("state")
            if state not in {"running", "uncertain"}:
                refuse("record state must be running or uncertain")
        elif action == "reconcile":
            state = data.get("state")
            if state not in {"reserved", "running", "uncertain"}:
                refuse("reconcile state must be reserved, running or uncertain")
            if (state != "reserved" and record["request"]["requested_revision"].startswith(HEAD_OF)
                    and "resolved_revision" not in record):
                # Only a dispatch resolves the branch: an active record without that commit would
                # name none, and any revision would pass for it.
                refuse(f"{record['request']['requested_revision']} was never resolved (no dispatch): reconcile it "
                       f"to reserved and dispatch it, which resolves the branch")
            # reserved means evidence establishes no launch occurred and no process can run.
            record["lease_token"] = token
        elif action == "rebind":
            # THE REBIND (see the header): the record's binding moves; its state and evidence do not.
            if set(data) - {"request_id", "evidence", "rebound_revision"}:
                refuse("rebind takes request_id, evidence and rebound_revision only: it records no run")
            if record["lease_token"] != token:
                refuse("adopted assignment must be reconciled before rebind")
            new = data["rebound_revision"]
            if not (isinstance(new, str) and OBJECT_ID.fullmatch(new)):
                refuse("rebound_revision must be an exact Git object ID")
            bound = bound_commit(record)
            if bound is None:
                refuse(f"{identity} binds no commit: a standing request or a revision that is no exact commit runs at "
                       f"whatever commit it has, and a head-of request is bound by its dispatch; nothing to rebind")
            if bound == new:
                # A retry, or a rebind to what already binds: answered with the record, nothing written.
                sync_directory(directory.parent)
                sync_directory(directory)
                print(json.dumps(lease_free(record), indent=2))
                return
            seen = record.get("observed_sha")
            if seen is not None and seen != new:
                refuse(f"{identity} records observed_sha {seen}, evidence of a run at that commit: conclude it there, "
                       f"and reserve {new} under a new request id")
            if record["request"]["requested_revision"].startswith(HEAD_OF):
                record["resolved_revision"] = new
            else:
                record["rebound_revision"] = new
            state = record["state"]
        elif action == "conclude":
            for mark in marks:
                # THE RELEASE's other half, under the same lock: nothing may have been released.
                why = unreached_refusal(record, mark)
                if why:
                    refuse(why)
            # Only these three fields may be inherited from a prior dispatch. The current
            # conclusion supplies its own evidence, verdict and log, checked together.
            inherited = {key: record.get(key) for key in ("observed_sha", "remote_checkout", "handle")}
            fields = ["evidence", "verdict", "log"]
            if data.get("verdict") != "not-launched":
                fields += list(inherited)
            nonempty({**inherited, **data}, fields)
            if data["verdict"] not in {"pass", "fail", "timeout", "cancelled", "not-launched"}:
                refuse("invalid terminal verdict")
            state = "concluded"
            record.pop("suspended_by", None)
            record.pop("suspended_from", None)
            # A window's conclusion, whatever its verdict, restores what it suspended, and those
            # records are published first: a crash between leaves the window open with some
            # records restored early (refused at run time all the same), never a record suspended
            # by a concluded measurement.
            for other in records.values():
                if other["state"] == "suspended" and other.get("suspended_by") == identity:
                    other["state"] = other.pop("suspended_from")
                    del other["suspended_by"]
                    other["updated_at"] = now
                    other["history"].append({"at": now, "coordinator": coordinator, "action": "restore", "data": {
                        "request_id": other["request_id"],
                        "evidence": f"measurement window {identity} concluded {data['verdict']}"}})
                    before.append(other)
        else:
            refuse("unknown operation")
        if "observed_sha" in data and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", data["observed_sha"]):
            refuse("observed_sha must be an exact Git object ID")
        check_binding(record, data, action)
        for key in ("observed_sha", "remote_checkout", "handle", "log", "verdict", "pinned_backend"):
            if key in data:
                nonempty(data, [key])
                record[key] = data[key]
        if "full_loop" in data:
            record["full_loop"] = data["full_loop"]
        record["state"] = state
        events.append((action, data))
    for other in before:
        publish(directory, other)
    if action == "conclude":
        # A conclusion is stamped when it is published, after the restorations: its `updated_at`
        # is when the box reads free, which the gap after it is measured from (see the header).
        now = datetime.now(timezone.utc).isoformat()
    if events:
        record["updated_at"] = now
        for event_action, event_data in events:
            record["history"].append({"at": now, "coordinator": coordinator, "action": event_action, "data": event_data})
        publish(directory, record)
    else:
        # A retried window: its record stands as it was written.
        sync_directory(directory.parent)
        sync_directory(directory)
    for other in after:
        publish(directory, other)
    host = record["request"]["execution_host"]
    if before:
        print(f"EXECUTION WINDOW {host}: {identity} concluded; restored "
              + ", ".join(f"{r['request_id']} ({r['state']})" for r in before), file=sys.stderr)
    if action == "window":
        # THE PENDING WINDOW: the window is open, so its mark goes (after the record is published).
        with contextlib.suppress(FileNotFoundError):
            (Path(root) / "pending-windows" / (identity.lower() + ".json")).unlink()
        suspended = sorted(r["request_id"] for r in records.values()
                           if r.get("suspended_by") == identity and r["state"] == "suspended")
        print(f"EXECUTION WINDOW {host}: {identity} open; suspended "
              + (", ".join(suspended) or "nothing (no standing reservation on the box)"), file=sys.stderr)
    print(json.dumps(lease_free(record), indent=2))


def run(argv: list[str]) -> int:
    """`main` with the registry's refusal contract: one `EXECUTION REFUSED: <why>` line on stderr, exit 1;
    internal run/window calls from assign opt in to exit 5 for `AssignmentInput`.
    A window inside the gap (see the header) is exit 3, its answer on stdout. Everything an action
    says is buffered and written only once the snapshot lock is released (THE SNAPSHOT): a caller
    that stops reading its pipe then stalls this process alone, never every other action behind
    the lock. The lock is released whatever the outcome, so an in-process caller's next action
    does not wait on it either."""
    _FACTS.clear()
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return outcome(argv)
    finally:
        unlock_snapshot()
        sys.stdout.write(out.getvalue())
        sys.stderr.write(err.getvalue())
        sys.stdout.flush()
        sys.stderr.flush()


def outcome(argv: list[str]) -> int:
    """`main`, its refusals and its gap answer said, and its status (`run`'s contract). THE LEASE FACTS
    are read first, before this program opens a file of its own that could take descriptor 4."""
    try:
        lease_facts()
        main(argv)
    except Gap as gap:   # a gap's answer, or THE PENDING WINDOW's (a Gap of its own)
        print(f"EXECUTION WINDOW {next(iter(gap.answer.values()))['box']}: {gap}", file=sys.stderr)
        print(json.dumps(gap.answer, separators=(",", ":")))
        return 3
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"EXECUTION REFUSED: {exc}", file=sys.stderr)
        if isinstance(exc, AssignmentInput) and argv[11:] == [ASSIGN_STATUS_ARG]:
            return ASSIGN_ACTION_REQUIRED
        if isinstance(exc, HeldRefusal) and argv[11:] == [ASSIGN_STATUS_ARG]:
            print(json.dumps({"held": exc.held}, separators=(",", ":")))
        if isinstance(exc, LimitRefusal) and argv[11:] == [ASSIGN_STATUS_ARG]:
            print(json.dumps({"limit": exc.limit}, separators=(",", ":")))
        if isinstance(exc, CapacityRefusal) and argv[11:] == [ASSIGN_STATUS_ARG]:
            return ASSIGN_CAPACITY
        return 1
    return 0


# A program (`python - <argv>` on the anchor, `python registry.py`) or `runpy.run_path`, never an
# import: the in-process suite reads LANE_LOCKS from the namespace runpy returns.
if __name__ in ("__main__", "<run_path>"):
    status = run(sys.argv)
    if status != 0:
        sys.exit(status)

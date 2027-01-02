"""``execution leg``: one reserved run of a project's runner on a fleet box, at an exact commit
(ludics-lite#558).

Every worker that needed a correctness leg on another box hand-wrote the same script -- create or
refresh a worktree at an exact SHA there, run the project's runner, maybe apply a patch that must
make it fail -- and the 2026-10-05 wave paid for each copy: a fetch resolved from a linked worktree,
which cannot see the main checkout's ``FETCH_HEAD``; a hard-coded commit re-pinned twice. This verb
is that script, once, inside the reservation:

    execution leg --request <id> [--box <box>] --rev <sha|branch> --checkout <dir> --worktree <dir>
                  [--remote <name>] [--base <branch>] [--control <patch>] [--file <local file>] [--reads-no-config]
                  [--cpu|--gpu] [--wait <s>] [--wait-window[=<s>]] [--deadline <s>] -- <runner command...>

``execution hold --request <id> --worktree <dir> --rev <rev> [--checkout <dir>]`` is this verb on
the box it runs on, for a measurement (``hold_in_worktree``, ludics-lite#816).

THE CLI OPTIONS (ludics#1292). ``CLI_OPTIONS`` is the one table both this verb's parser
(``parse_args``) and ``execution assign`` read, and is the closed boundary of direct ``execution
leg`` options: each entry states its argument form (``OptionSpec.value``; ``REQUIRED_VALUE_FLAGS``
names the entries requiring a value in the next argv entry), its parser destination
(``OptionSpec.target``: ``value``, ``slot`` or ``no_config``), and its assignment policy
(``AssignPolicy``: ``AllowInLegOptions``, ``SetByAssign``, ``RefuseInRequest``, or ``RunnerOnly``).
``parse_args`` accepts only options in ``CLI_OPTIONS`` plus the ``--`` separator before the runner
argv; words after ``--`` belong to the runner and are outside this table.

THE RESERVATION. ``--request`` names a dispatched record (``launching``, ``running`` or
``uncertain``; a standing iteration record counts), read from the anchor's registry, which needs no
coordinator identity. The box is the record's execution host (``--box``, when given, must be it);
a correctness record runs the runner under ``execution slot`` on that box (``--cpu``/``--gpu``,
``--wait``, ``--deadline`` passed to it; ``--wait`` defaults to LEG_SLOT_WAIT, an
hour, not the slot's 600 s: ludics#1620), a measurement under ``execution hold
--request <id>`` (``--deadline`` alone, which the release also records on its window: registry.py's
THE HOLD'S DEADLINE). When the registry binds the record to one commit
(``registry.bound_commit``: a non-standing ``head-of:<branch>`` request's ``resolved_revision``, or a
non-standing request whose ``requested_revision`` is exactly one commit, ludics-lite#634), ``--rev``
must come to exactly that commit; a standing record binds none (ludics#703), so its leg runs any.

THE WINDOW WAIT (ludics-lite#666). A suspended correctness request or a measurement listed on
its host refuses at once unless the leg was given ``--wait-window[=<s>]``. Then it waits here, on the
caller's box, in the slot's own wait (``slot.await_measurements``, in this verb's voice): until no
measurement is outstanding on the record's box and the record is no longer suspended, re-reading
the anchor's registry, for at most the bound (when none is given, to the window's recorded deadline,
or an hour where it records none: ludics-lite#737); past it, refused naming
the measurement, as the slot is. A bare wait refuses a window that needs longer than the leg's
``--wait`` on any read, including the first (slot.py's THE LONG WAIT, ludics#1829). An explicit
bound still waits. The record counts too, as held by the window it names, because a
listing is no snapshot: a conclusion restores the records it suspended and then concludes the
window, file by file, and an opening publishes the window and then suspends, so one read can show
the window concluded, or not yet listed, beside the record still suspended. A suspension the
registry never ends (which its conclusion rules out) is therefore waited out to the bound like a
window. A window opened after this wait can send the leg back here once (THE WINDOW AT THE BOX).

Its boundary: a bounded, best-effort wait that re-reads the registry. It ends at once when the
record is gone or concluded (a worker handing back mid-window), without the wait's line that the
box is free and the leg runs, which would be false there (ludics#710); otherwise it proceeds only on a
read in which the record is active again; the leg then judges that record as above (launching,
running or uncertain), so it never runs against a record that read showed suspended or concluded.
It refuses loudly on a registry it cannot read at the bound, and at the bound. When a refusal
lands within a poll interval of the window's own end, or which of two failed reads it names, is
outside it.

THE CHECKOUT AND THE REVISION, on the box (paths absolute, or ``~/``, with no ``..``: ``box_path``): ``--checkout`` is a git
checkout of the project there, ``--worktree`` a LINKED worktree of it (never the main one), made
with ``git worktree add --detach`` when the path does not exist and checked out ``--detach`` at
the commit when it does -- refused when it is another repository's; one that is not clean, before
or once at the commit, submodules included, is never overwritten: it is set aside where a leg made
it, else refused (THE DIRTY WORKTREE), as is one git warned it could not read whole. A ``~/`` must arrive
quoted: one the caller's shell expanded names that host's home, and a checkout or worktree refused
under a home directory that is not the box's says so (``NOT_HOME``, ludics-lite#669). A runner that is no
executable command in the worktree is refused before it is counted as run. A full SHA already in the checkout is used as it is; anything else is
fetched from ``--remote`` (``origin``) -- a branch as ``refs/heads/<rev>``, so a tag of the same
name is never taken for it -- INTO A PRIVATE REF of the checkout, ``refs/fleet-leg/<pid>``,
and resolved there: never through ``FETCH_HEAD``, which a linked worktree cannot see and which two
legs fetching in one checkout would overwrite. The ref is deleted once the worktree holds the
commit. ``observed_sha`` is the worktree's ``git rev-parse HEAD`` before the runner starts, and its line
says ``worktree clean``, or ``worktree UNREAD (<why>)`` when git warned as it read the tree the runner gets, a
fresh one or one THE SLOT PLAN ran in, which refuses nothing (``tree_state``, ludics#2028). The fetch is
bounded by FLEET_FETCH_TIMEOUT (300 s). One leg at a time holds a worktree, from its status check
through the control's revert (a flock under ``$STATE/leg-locks``, keyed by the worktree's physical
path, held by every process the leg starts, the runner's wrapper included, so it outlives a far
shell that dies first), since a worktree moved under a running leg would make it test another commit
than the one it reports. A second waits for it (THE WORKTREE WAIT).

THE WORKTREE WAIT (ludics#1662). Three workers of one wave relaunched by hand legs refused as
``another leg is using it``. So a leg whose worktree's lock is held waits for it, as a batch waits for
a slot: ``leg_flock <bound> <line> <pid>`` (LEG_FLOCK_PY) says the line once and blocks in flock(2),
which a release wakes at once, for at most the bound from before its first try -- one monotonic
clock, whose tick is armed before the line is written, so an output pipe that stalls the write cannot carry
the wait past the bound, and a lock taken past it is released and refused (the confirm checkpoint's
finding 1 on #1672). The bound is a correctness leg's slot ``--wait`` (else LEG_SLOT_WAIT), and a
measurement's LEG_SLOT_WAIT (``execution hold --worktree`` takes no ``--wait``); ``--wait 0`` refuses
at once, as before. A waiter whose far shell is gone (a stop, a dropped connection) gives up within a
second -- read once its interpreter is up, so a shell killed while ``scripts/py`` still selects one
leaves a waiter that waits out its bound and is then refused, nothing ran (bounded, never a wrong
result). The leg claims its staged files (THE SWEEP) before it waits. A lock taken after waiting
REFUSES a ``--worktree`` that no longer exists: a close-out
removed it (``farside-close``, of any revision, marked or not), or the leg ahead never made it; only a
leg that did not wait makes a worktree. Its boundary: a wait, not a queue, so waiters take the
worktree in no promised order; its bound and the slot's are two waits, each under it.

THE DIRTY WORKTREE (ludics#1742). A run that left its worktree dirty made the next leg there refuse
before it ran. One policy for a placed run's worktree and a wave's leg worktree, applied here, under
the worktree's lock: the leg moves the dirty tree whole (``git worktree move``) to
``<parent>/.fleet-leg-aside.<name>.<k>``, beside it, says so, and makes a fresh one at its own path. Nothing is
reset: the tree may be a red run's evidence, and the leg cannot tell its runner's output from a person's
edits. The path stays the record's, which THE RECORD'S CHECKOUT, a hand-back's ``--observed-from`` and
``farside-close`` all read, so no run is sent to another index: a standing leg could not follow one.
Dirty is what ``dirt`` prints, a status git cannot read, or one it warned of (a directory it cannot open
hides its paths), read before the checkout and again at the commit (output the old commit ignored and the
new one does not). A warning that is not of the tree (an unreadable git configuration) counts too.
Its boundary, a fail-closed allowlist; any other dirty tree is refused as it stands, saying why:
  - a leg made it: its git directory holds leg_mark, which ``git worktree add`` here is followed by, and
    which names the commit the last leg checked out there. A worker's own worktree, or one made
    before this rule, has none;
  - its HEAD is detached, as a leg leaves it: a branch checked out there is someone's work;
  - ``--worktree`` is the directory itself by its own name, no symlink;
  - git moves it: it refuses a locked worktree, and one with initialized submodules.
The destination is no worktree's own path: a leg refuses a ``--worktree`` whose physical path has a component
that begins ``.fleet-leg-aside.``. ``<k>`` is the first from 1 with nothing of any kind there, chosen under the
lock of the worktree it is named after, so nothing is replaced and no other leg picks the same; the parent is
the worktree's own, physical, and ``git worktree move`` makes the rest, so legs share no directory of these.
This protects the wave's legs from each other. A process of the same user that plants or swaps a path between
the look and the move is out of scope, as for every worktree the scripts make.
The moved tree's git directory then says where it came from (aside_mark). ``farside-close`` clears what was
set aside with the worktree it came from (its SET ASIDE). A tree set aside keeps its build output until then, and the fresh one is cold: THE FREE-SPACE FLOOR is
what refuses a disk they fill.

THE GATE (ludics#1662, #1620). Every reading of the registry a leg makes before it waits is a
snapshot, and a leg waits up to an hour for its worktree, then up to an hour for its slot (or for its
hold's drain): a rebind, a conclusion or a window's suspension in between left it running against a
record the registry no longer held. So the registry is read once more AFTER THE LAST WAIT, while the
worktree and the slot or hold are held: each wrapper the leg starts (the main ``execution slot`` or
``execution hold --request``, and THE SLOT PLAN's) runs GATE_SH before its command, which runs the
judge (GATE_PY) and execs the command only on its ``go``. The judge reads the box's ``fleet-worker.sh
execution list`` (through the caller's forwarded anchor settings, as the slot's own read; stdout only,
bounded by FLEET_FETCH_TIMEOUT) and, for the leg's record: listed; dispatched; reserved on the same
host, of the same kind, with the same recorded checkout when it names one; bound to the commit the
caller bound it to (``registry.bound_commit``'s reading; a standing record binds none); and, for a
correctness record, not ``suspended`` and with no measurement outstanding on its host -- both, since
an opening publishes the window before it suspends, and a conclusion restores before it concludes. A
measurement's own record ignores the box's measurements. ``changed`` and ``unread`` refuse the leg,
nothing ran (a rebind names the new commit), and so does ``held``, naming the measurement and its
holder's facts (registry.py's THE HOLDER'S FACTS, ludics#1698, where the box's checkout has them). A
wrapper that refused before its command keeps its own refusal. Its read runs in the judge's process
group, so the slot's or hold's kill of its command's group -- at a stop, at a deadline -- ends it with
the judge, and at its own bound the judge kills the reader's whole process tree -- best effort, on one
``ps`` snapshot: a transport the reader starts after it may outlive the bound until its own ssh
timeout, holding nothing of the leg's. Its boundary: one read, at that point; a change after it is the run's, as for any batch that started,
and the main run and the control then run in that slot with no wait between. It reads no worktree
(the setup verified it under the same lock, still held). The judge is shipped in the leg's script,
so a box whose skills checkout predates it runs it; its readings of the registry are restated, and
the unit suite holds them to the package's.

THE WINDOW AT THE BOX (ludics#1744). A correctness leg never waits out a window in the far
slot. The measurement may have drained every slot and need this worktree, regardless of who
owns it. The shipped judge checks the admission listing and polls while queued (the caller's
window poll, at queue passes). It runs synchronously in each outer slot wrapper, plan and main.
A held verdict ends that wrapper before its command, even on a leg with no retry. The final
gate still decides after acquisition. Unread queue probes cannot grant a yield or start a run.
An admission read whose lookup of the anchor's name failed is made again (slot.py's THE LOOKUP RETRY),
for a minute at most. No slot is held meanwhile. The leg's own worktree is, the one exception (decided on
ludics#2432), for that minute at most and as through the queue that follows: another leg for it waits that much
longer (THE WORKTREE WAIT), or with ``--wait 0`` is refused. The record is judged on the read that succeeds.

The read is a guarded command group. Only its stdout goes to a fresh anonymous regular file
(TemporaryFile, no destination path accepted). The existing private gate file carries the verdict.
The box's scheduler still owns acquisition. For earlier packages with the queue API of f1e92f30,
the entry point adapts the slot's admission read and pre-flock queue pass in this process alone.
A poll can miss a window entirely between reads. The read deadline bounds admission, with group
cleanup additional. As with the gate, intentional escape from the command group is outside it.

Only the first attempt with window time available can return ``execution-leg <token>: held: <sha>``
after cleanup, exit 3. The caller requires this complete final line, its own released token and
no runner status. A second window on the box refuses with the holder facts. A retry follows a
fresh registration and validation, repeats setup (including copies and any slot plan) at that
SHA and rejoins the queue. No main run or control is replayed. A retry cannot certify that no
body was sent. The explicit allowance covers both caller waits including the retry listing,
excluding time on the box. A caller inside a live slot on that host refuses a window wait,
since the drain needs its slot, and so does one inside a live measurement hold there, which it
would wait for (``slot.enclosing_hold``). The leg owns every registry read it makes on the caller's
side (``execution.listing``'s ``owned``): stopped, it leaves no reader behind on either attempt.
Keep the input files available for the whole invocation.

THE BASE (ludics#1042). A leg's worktree on macbook-pro computed its reach against a stale
``origin/master``: the project's ``affected`` counted 65 changed paths where the real diff had 4, and
the leg ran that scope. The revision's fetch writes only its private ref, and a SHA already in the
checkout fetches nothing, so a reused far-side checkout's remote-tracking refs stood at whatever its
last ``git fetch`` left. So, once the commit is resolved and before the worktree moves, the leg
fetches ONE branch, the base, into its remote-tracking ref of the checkout
(``+refs/heads/<branch>:refs/remotes/<remote>/<branch>``, which the worktree shares): the branch
``--base <branch>`` names -- the launch's fact (a project's base, ``main`` or ``master``), checked as a
branch name -- or, with none, the one the checkout's ``refs/remotes/<remote>/HEAD`` names (the
remote's default branch, as ``git clone`` recorded it). ``FLEET_BASE_REF`` is not read: it is the
site's one launch default (``origin/master``), not this project's. It is said, ``EXECUTION LEG <box>:
base <remote>/<branch> at <sha> (<--base|<remote>/HEAD>), fetched from <remote> before the run; was
<old sha|unset>``, so the log names the base the runner saw. A fetch that fails (retried once, a
second later: a concurrent fetch of that ref holds its lock) or reaches FLEET_FETCH_TIMEOUT REFUSES the
leg, nothing run: the leg exists to keep a wrong scope from reporting green, and a runner whose diff
reads no base asks only for a reachable remote, which its revision's fetch needs anyway. A checkout
with no ``<remote>/HEAD`` and no ``--base`` is a WARNING, and the leg goes on: there is no base to
name, and the warning says how to name one. The boundary: the checkout's remote-tracking ref of that
one branch is all it writes -- no checkout, reset or branch of the checkout moves (a served clone
stays on its branch), no other ref is fetched, and ``<remote>/HEAD`` is read, never set. It
establishes that ``<remote>/<branch>`` is the remote's tip at the leg's start, not that the runner
diffs against it: which ref a project's reach reads, and how (a merge base, ``FETCH_HEAD``, another
remote), is the project's. A base that moves during the run is not followed.

THE FREE-SPACE FLOOR (ludics#981). A disk left with 17 MB cut off a CUDA integration run with dune
exit 2 and no named failure, and a leg (``run-29``) spent a slot and died mid-checkout. So a leg is
refused, ``EXECUTION LEG REFUSED <box>: only <n> GiB free ...`` naming the box, the free space and the
floor, when the filesystem of ``--checkout`` or of ``--worktree`` (its nearest existing ancestor, for
one not made yet) has less than the selected floor free to this user. A nonempty site knob
FLEET_LEG_MIN_FREE_GIB overrides ``min-free-gib <GiB>`` in ``.github/fleet-leg`` at the tested
commit, which overrides the default 20. Site 0 disables the check. Project 0 removes the baseline. A project
states its cold-tree requirement; no project tree size is assumed here. The knob is read where
the leg is run, as FLEET_FETCH_TIMEOUT is (the caller or ``~/.config/fleet/env.sh``), and a malformed
knob is a usage error. An explicit site floor is checked before the worktree lock and fetch.
Without it the project/default floor is checked after revision resolution and config parsing,
before ``git worktree add`` and the slot: the requested commit may need fetching to read its floor.
With a positive ``run-writes-gib`` W (ludics#1856), after parsing the config all three readers
(leg, tip-run and assignment) require max(floor, W) + W per other run, in GiB. The floor already
prices a cold tree. Charge the whole W even for a warm tree, using this project's estimate across
projects. Count unconcluded non-standing correctness records on the host, excluding self, from the
latest listing at admission. For standing records (even suspended ones while a window drains),
count distinct held leg locks only: an idle
reservation and a slot reservation write nothing. Inspect only existing regular lock files with a
nonblocking shared flock, never creating any. An unreadable lock is conservatively counted.
This is a snapshot, not a disk reservation. A site floor is still checked before fetching.
A merge build (ship-pr's) is not counted (ludics#1926): one OCANNL checkout peaked at 4.31 GiB
(ludics#1833) where a full run writes about 31, no record or leg lock names it, and charging it W
would refuse legs for several times what it writes, while charging its own size needs a second
declared figure. What it does take is left to the floor's slack and to DISK FULL below.
It reads ``shutil.disk_usage`` through ``scripts/py``, which the worktree's lock
needs on the box anyway, rather than ``df``, so no output format and no coreutils are read (GNU,
uutils and BSD alike), and directly rather than under ``bounded``, whose scratch files a full disk
would deny, turning the refusal into a note. A read that fails is a NOTE and the leg goes on, naming
the floor and any declared run-writes-gib left unchecked (``unread_floor``): the
floor refuses a disk it has read, never one it could not. Its boundary: admission checks before the
run. What a run then writes, and a filesystem neither path is on (``$STATE``, ``$TMPDIR``), is outside
it; the files a leg copies to the box before its far shell starts are written first, and a refusal
removes them as any refusal does. ``farside-close`` (``ludics.fleetworker.farsideclose``) is what
frees a closed wave's far-side worktrees. ``execution tip-run`` takes the same program and the same
knob (ludics#991; tiprun.py, THE FREE-SPACE FLOOR).

DISK FULL (#1856). Independently of the admission floor, sample the checkout, worktree and
results filesystem every five seconds during each nested runner slot and once at runner exit.
No blocks available to this user on any one is a failed leg, even on a zero exit. Say which
run and path on stderr, let the nested slot reap the runner group, and return 1 through
the wrapper without writing a result or running hooks. The missing result takes the same outer
revert and sentinel path as an interrupted run. A failed revert still needs manual cleanup.
Only observed exhaustion counts. Ignore unreadable samples, runner text and project records.
Short-lived exhaustion, quotas, other mounts and a lost connection can escape this check.

THE RUNNER. The command after ``--`` runs in the worktree, its argv passed untouched (each word
quoted for the box's shell), stdin closed; nothing here names a project's runner. Barring DISK FULL its status is the
leg's, unchanged -- a 125 or a signal's 128+n survives the trip -- and the last line on stdout is
``execution-leg: exit: <status>``, the sentinel ``conclude --from-bg-run`` reads. This verb prints
that line itself, once the far side has ended, and only when the far side reported the status under
this invocation's own random token (``execution-leg <token>: exit: <status>``, then THE RUN'S
FACTS where the runner ended: its status, the commit and ``clean`` or ``UNREAD``; consumed, never
passed through): a runner's output -- a nested leg's sentinel, say -- cannot stand in for it, even
when the connection drops after printing it. A runner's own plain sentinel lines pass through as
output.

For a released window leg only, that same status, including a far refusal, triggers a bounded
report after the sentinel is flushed (registry.py's THE LEG'S END, ludics#1637). It gives wave
drive an exit time, never a verdict. A missing status gives none and a failed report only warns.

Each run (the main one, the control) is a nested ``execution slot --deadline`` inside the leg's slot
or hold, taking none of its own: its process group is reaped when the runner returns, so nothing the
runner left in the background overlaps the next run. The bound is the leg's ``--deadline``, or a
day, for each run; the enclosing slot or hold takes none, so a main run cannot spend the control's.
After the control, the reverted worktree must be clean at the commit again, or it is NO CONTROL.

THE CONTROL. With ``--control <patch>`` (a file on this box, copied to the box's state directory),
the patch must apply (``git apply --check``) before anything runs. After a main run that passed it
is applied, the runner runs again in the same slot and must FAIL, and the patch is reverted. The
leg's status is then 0 when the control failed (1-127 except 75 and 124); 1 when it
passed (``CONTROL PASSED``: the runner does not see what the patch breaks); the control's own status
when it was cut by the deadline or a signal (124, 128+), the patch reverted all the same; a patch
that cannot be reverted is ``CONTROL NOT REVERTED``, status 1, whatever the control did. A control
that is not exercised is ``NO CONTROL``, status 1, never a pass: its nested slot never started the
runner, the runner was no executable command with the patch applied, or the main run left the
worktree at another commit than the one the leg reports, or not clean. A runner that starts but
cannot admit its own batch must return 75 (slot refused). The leg treats every control exit 75
as NO CONTROL, since a patch can change the slot needed after the plan ran (#1858). A main run
that failed is the leg's status, and the control does not run.

After the run, beside the warning that the runner moved HEAD, a worktree the runner left with
changed or untracked paths is said (``WARNING: <wt> has N uncommitted path(s) after the run``,
ludics-lite#749): the next leg sets that worktree aside (THE DIRTY WORKTREE), and the runner that
auto-promoted goldens into it should be caught by the leg that ran it. Where git warned as it read
the tree (``whole_status``), the warning says that instead of a count, which would not be whole, and the
tree is not clean for THE OWED RECORD or the control either (ludics#2104). It is a warning, never a status. It is not printed when
the control patch was applied (the after-control check judges that state) or when the main run
already recorded the dirt as NO CONTROL.

WHAT THE STATUS MEANS. The runner's, when the sentinel line was printed. Without it, nothing ran to
an end: an ``EXECUTION LEG REFUSED`` line says why (1; 2 usage; the slot's own refusal status when
the slot never started the runner), or ``EXECUTION LEG UNREACHABLE`` (4) that the box never answered
or the connection dropped (``UNRESOLVED``, also 4, that ssh refused a name: sshlog.py), with the
runner perhaps started -- find out on the box before a retry -- unless the line ends ``nothing that
runs was sent to it, so nothing ran`` or ``nothing ran``: then the leg released no body (THE
ACKNOWLEDGEMENT), and its receipt says so (THE RECEIPT).

THE RECORD'S CHECKOUT (ludics-lite#749). A record that names a ``checkout`` (registry.py's THE
CHECKOUT: the one checkout its conclusion reads, for a leg the far-side worktree) refuses a
``--worktree`` that is not it, before anything is copied to the box: a leg under a standing id must
not move another worker's worktree. The comparison is the rule ``conclude --observed-from`` applies,
for a POSIX path (a leg's box is one): lexical, byte-equal once trailing ``/`` are dropped -- a
trailing ``\\`` is a character of the name there, not a separator -- no symlink resolved, no ``~``
expanded, so another spelling of the same directory is refused, naming the recorded one. A record that names none is not checked; ``--checkout`` is not.

THE BACKEND PIN (ludics-lite#766). Four legs meant for CUDA or HIP ran with no backend selected,
resolved to the CPU backend, and reported green. The backend's names are the project's, so the
project states them: ``.github/fleet-leg``, read on the box from the checkout's object store AT THE
COMMIT under test (``git cat-file blob <sha>:.github/fleet-leg``; one holding a NUL byte is refused), before the worktree is touched. Its
grammar, a fail-closed allowlist: blank lines, ``#`` comment lines, and
  - ``pin-flag <option>``: the runner's argv holds ``<option> <value>`` or ``<option>=<value>``, the
    value nonempty, among its words after the first and before its first ``--`` (what follows a
    ``--`` is passed on to something else);
  - ``pin-env <NAME>``: the runner is ``env NAME=<value> ... <command>``, its first word ``env``, NAME's
    last assignment among those that directly follow it nonempty, and a command after them -- any
    command, a ``bash -c '...'`` composite included (ludics#864: a leading ``env`` pin is how a
    composite carries one);
  - ``slot-plan <path>``, at most one: THE SLOT PLAN below;
  - ``run-report <path>``, at most one: THE RUN REPORT below;
  - ``owed-record <path>``, at most one: THE OWED RECORD below;
  - ``fail-lines <shell command>``, at most one, the rest of the line (no CR): THE FAILING LINES below;
  - ``merge-check <need> <shell command>``, at most one for a need (one plain word), the rest of the line
    (no CR): what ``execution assign`` asks before it reserves (mergecheck.py). No leg runs it;
  - ``min-free-gib <GiB>``, at most one, decimal digits only: THE FREE-SPACE FLOOR above;
  - ``run-writes-gib <GiB>``, at most one, 1 to 9 decimal digits: THE FREE-SPACE FLOOR above;
  - ``stop-grace <s>``, at most one, 1 to 4 decimal digits: the seconds the project's runner needs to end on a
    SIGTERM, which every layer's grace is built on (graces.py, THE PROJECT'S LINE). It is read
    where a run is started, and a leg of a commit whose line is another figure is refused. Write it only once every box's ``refresh`` prints ``grammar=8`` or later: an older
    checkout refuses the file, and with it every leg of the project;
  - ``requires-grammar <N>``, at most one, the first line that is not blank or a comment: THE
    GRAMMAR FLOOR (grammar.py, ludics#936). A file requiring a grammar above the sending
    checkout's version is refused before any other line is read, naming both versions and the
    refresh, and a directive newer than the file's floor is refused asking for the header.
Any other line refuses the leg, naming it: a file the fleet cannot read is never ignored. A leg that
may hold the GPU -- one that does not declare ``--cpu``, the slot's own fail-closed definition, so a
measurement's too -- whose repository's file names a pin and whose argv satisfies none is refused
before anything runs, naming the forms that pass. A shell composite (``sh``, ``bash``, ``dash``,
``zsh``, ``ksh``) can carry its pin as a leading ``env`` assignment before the shell executable.
Keep the pin in the runner's argv when shipping a list or script with ``--file`` (THE FILE).
The boundary: argv words as given, nothing else -- a pin inside a
``sh -c`` string, an environment the caller exported (it does not travel to the box), or a project
file that selects the backend does not count. It establishes that the command NAMES a backend, never
that the run held it: that is the runner's own check (OCANNL's ``--expect-backend``), and no refusal
here is GPU evidence. A repository without the file, a ``--cpu`` leg, and a ``--reads-no-config``
leg are not checked (the file is still parsed for each, so a line this version cannot read refuses
them too). ``execution assign`` asks the same rule before it reserves (assign.py's THE CHECK BEFORE THE
SLOT, by ``pin_judged``).

``--reads-no-config`` (ludics#864) is the caller's declaration that the runner reads none of the
project's configuration -- a standalone C probe of the driver, which no backend variable reaches:
such measurements were refused, then re-run under a meaningless ``env OCANNL_BACKEND=hip``. It
stands where ``--cpu`` stands, a caller's declaration the leg cannot check, and it is said on the
leg's output (``--reads-no-config: ... no backend pin was asked of it``) so a reader of the log sees
that no pin was asked. It is not the project's to grant: the gate is against a forgotten pin, and a
declaration is not one. (Not ``--probe``, the issue's word: ``execution slot --probe`` asks whether
a slot is free, and OCANNL's runner calls it.)

THE FILE (ludics#864). ``--file <local file>`` copies a file of the caller's box (an alias list a
pre-push run reads) to the box's state directory beside the control patch, under the request and the
invocation's token, and each runner word that is exactly ``{file}`` becomes that copy's absolute path,
so a long list reaches the runner as a file it reads (OCANNL's ``--targets-file {file}``) rather than
through a ``sh -c`` that would hide the pin. For a multi-step script use
``--file /absolute/path/check.sh -- env BACKEND=example /bin/bash '{file}'``, with the project's
declared environment pin in place of ``BACKEND=example``. A ``--file`` with no ``{file}`` word, and a ``{file}``
word with no ``--file``, are usage errors; a word that merely contains ``{file}`` is not replaced. The
copy is removed when the leg ends, as the patch is; it is never in the worktree, which stays clean.

THE SLOT PLAN (ludics#864). A correctness leg that declares neither ``--cpu`` nor ``--gpu`` takes a slot
that may hold the GPU, though its runs may not: a CPU batch holding a GPU token. A project whose
``.github/fleet-leg`` names ``slot-plan <path>`` (relative, in the worktree; no ``..``) states how to
tell: once the worktree is clean at the commit, the leg runs ``<path> <runner argv...>`` there, under an
``execution slot --cpu --short`` of its own with the leg's slot flags, its stdout shown on stderr,
and only an exit 0 whose last nonblank stdout line is ``cpu`` makes both runs ``--cpu``
(``slot plan <path> ...: cpu``). ``gpu``, another line, a nonzero exit or a path that is no
executable file leave the slot as given, the fail-closed default, said (a WARNING for anything but
``gpu``). A plan that moved HEAD or left the worktree not clean refuses the leg, since the runs would
not be at the commit. The plan asks as a short ``--cpu`` batch (ludics#1989), so a long CPU batch does not
keep the leg from learning its slot: it tries the short lane first (slot.py, THE SHORT LANE), then an
ordinary ``--cpu`` batch's slots. ``--short`` bounds it at ``SHORT_BOUND``, or at the leg's
``--deadline`` where that is smaller, and a plan ended at its bound exited nonzero: it names no kind. On
a box whose GPU tokens bind it takes no token (slot.py, THE GPU TOKENS; ludics#1750), save under its THE
SHARED TOKENS: with the lane and the CPU slots all busy it waits though a token is free, and a plan
refused its slot refuses the leg. A leg declared ``--gpu`` asks no plan and waits for a token alone.
The plan is the project's: what it reads (OCANNL's runner has ``plan``, which names the slot its
``run`` would take) is outside this verb. The boundary: it decides the leg's
slot kind only; the backend pin is judged before it on the leg's own flags, so a leg the plan makes
``--cpu`` was still asked for its pin. A wrong ``cpu`` cannot put a GPU batch past the tokens: a
runner that takes its own slot inside the leg's is refused a GPU batch in a ``--cpu`` slot that is no
GPU token (slot.py, THE NESTED SLOT), and one that does not is the project's plan to keep right. A measurement takes no slot and runs no plan. A stop during the plan ends its wrapper as it
ends a run's, and the leg is refused with nothing run.

THE RUN REPORT (ludics#829). A runner that keeps its detail in a log on the box (OCANNL's
``tools/test-run.sh`` prints a digest, and a test's stderr -- its "(not part of the golden)" tables --
stays in the run's log there) left every worker reading that log over ssh. A project whose
``.github/fleet-leg`` names ``run-report <path>`` (the slot plan's path grammar) states what a reader
of the leg needs: after each run that started (the main run, and the control, before its revert), the
leg runs ``<path> <runner argv...>`` in the worktree, under a nested ``execution slot --deadline 300``
(with the run's ``--cpu``/``--gpu``), and puts its stdout and stderr together, the last 200 lines, on
the leg's stderr between ``EXECUTION LEG <box>: run report <path> after the <main|control> run (exit
<n>), report exit <m>, <count>:`` and ``EXECUTION LEG <box>: end of the run report (<run> run)``,
before the status line: next to the verdict, in the same log. What it prints is the project's (a log's
tail, the lines a reader asks for); the leg reads none of it. Its status is said, never the leg's: a
report that fails, times out or is no executable file (said as such, 127) changes no verdict. The
boundary: the report runs where the run ran, in the slot that held it, so what it leaves in the
worktree is the run's (a moved HEAD or dirt is the main run's NO CONTROL, or the after-run warning);
it runs after no refusal and no run that never started; and a stop ends it as it ends a run. A
runner's own stderr needs no report: it reaches the caller as it is written, over ssh's stderr.

Which leg a report is about (#1768): a record an earlier leg left at the same commit, one killed with
SIGKILL say, looks like this leg's. So the main run's report and ``fail-lines`` get ``FLEET_LEG_RUN_RECORD``, the
absolute path of THE RUN FILE below, the same string the main runner got: a runner that stores it in
its record lets the report compare the two. Compare the path and do not need the file: the owed-record
hook runs first and may have removed it. The control's runner and both its hooks get the variable
unset. A hook that finds it unset or empty cannot tie a record to this leg (callers before #1768
for reports, before #1858 for ``fail-lines``).

THE RUN FILE (#1219, #1768, #1858). When the project configures ``run-report``, ``fail-lines`` or ``owed-record``, the
leg writes a temporary run file in a private directory of its own on the box before the main run, and
removes both when it ends; a SIGKILL leaves them behind. Its path identifies this invocation even when
a request is reused. The leg clears any inherited ``FLEET_LEG_RUN_RECORD`` and sets it to that path
for its own main runner, so the runner can bind its record to this invocation. The file's contents are
internal and kept separate from the leg's verdict markers.

THE OWED RECORD (#1219). A project can publish a record for a run its merge build owes. A configured
``owed-record <path>`` (the run report's path grammar) runs once when all of these hold:
  - the main runner started and its nested slot returned 0;
  - HEAD still resolves to the observed commit;
  - git status succeeds, warns of nothing and reports no staged, changed or untracked paths,
    including submodules (ignored files are allowed). A warning is said, with the hook skipped.
These checks are at main runner return, before the run report and any control patch. A refusal,
failure, timeout or dirt at that point gives no publication callback. The control never triggers
publication and its later verdict is independent of this main-run callback.

In the worktree on the execution box, the hook receives exactly three arguments: the path to
this leg's run file (THE RUN FILE above), the request ID and the observed commit SHA.

The hook runs with closed stdin, in a nested slot with the run's CPU/GPU flags and a
300-second deadline. Its output goes to stderr. A missing executable, timeout or nonzero exit
is a warning with the hook status. That status never replaces the runner's or control's verdict.
The hook is responsible for leaving the worktree unchanged and deciding which runs to publish.

THE RECEIPT POINTER (#1313, #1411). With an ``owed-record`` configured, the main runner also gets
``FLEET_LEG_RECEIPT_LINK``, a vacant path beside the run file in this invocation's private directory.
To select its receipt it creates a symlink at that path to the receipt directory's absolute path.
After the publication checks above, the leg inspects the pointer with ``scripts/py`` (``lstat``,
``readlink``, ``stat``), accepting only a symlink to an existing absolute directory and passing its
exact target to the hook as ``FLEET_LEG_RECEIPT_DIR``. Only a genuinely absent pointer (``ENOENT``
from ``lstat`` inside a searchable invocation directory) calls the hook with that variable unset. Any
other failure — missing or unsearchable pointer directory, ``lstat`` lookup error (such as ``EIO``),
non-symlink entry, unreadable symlink (``readlink`` failure), malformed non-absolute target, missing
or inaccessible target (dangling symlink), non-directory target (including ``ENOTDIR`` through
symlinks), or helper failure — warns distinctly and skips publication rather than invoking the hook
with ``FLEET_LEG_RECEIPT_DIR`` unset. The leg clears both inherited receipt variables. It reads only
this pointer, with no search or receipt-content checks. The hook still checks the receipt's binding
to the invocation and its eligibility. Leg cleanup unlinks the pointer and record, including after a
failed or stopped run, and removes their directory. Cleanup can remove an empty directory at the
pointer path. It warns if unexpected contents prevent removal and keeps the runner's receipt
directory.

THE FAILING LINES (ludics#1040). A failed leg's log carried the runner's verdict and the names of
the goldens that differ, but not the claims that failed, so each failed GPU leg cost its worker an
ssh session to the far side (ahrefs/ocannl#2075). Which lines are a failure's, and where they are,
are the project's facts: its ``.github/fleet-leg`` names ``fail-lines <shell command>``, the rest of
the line as written (blanks around it dropped). After each run that started and exited nonzero (the
main run, or the control, which must fail, before its revert), the leg runs that command with
``bash -c`` in the worktree, the runner's argv as its ``$1...``, under a nested ``execution slot
--deadline 300`` (with the run's ``--cpu``/``--gpu``), after the run report, and copies its stdout and
stderr together onto the leg's stderr, BOUNDED: its first 16384 bytes, and of those its first 100
lines, between ``EXECUTION LEG <box>: failing lines (fail-lines in .github/fleet-leg) after the
<main|control> run (exit <n>), their command exit <m>, <count>:`` and ``EXECUTION LEG <box>: end of
the failing lines (<run> run)``. ``<count>`` is ``<k> line(s)``, or, when a bound cut it,
``TRUNCATED to the first <k> of its <N> line(s), <s> of its <B> bytes``, and the closing line then
adds ``; TRUNCATED: <B - s> byte(s) not copied``. The command's text is the project's, read at the
commit under test as the runner and the run report are, so it is no new trust; what it prints is the
project's, and the leg reads none of it. Its status is said, never the leg's (a ``grep`` that matched
nothing exits 1). The boundary: a project that declares none, a run that passed, and a run that never
started copy nothing, and run no command; the bounds are the leg's, the same for every project; the
command's whole output is kept on the box (``$TMPDIR``) until it is copied, then removed; what the
command leaves in the worktree is the run's, as for the run report; and a stop ends it as it ends a
run.

THE HALT (ludics-lite#796). A leg reads no halt: the registry refuses new reservations and dispatch
under one of scope ``all``, so the only records a leg can find newly dispatched there are the halt's triage owner's,
one on each box its triage names (registry.py's THE HALT'S TRIAGE). A record dispatched before the
halt keeps its legs, as it keeps its slot batches: a halt launches nothing new, and is no pause.

THE RUN'S REQUEST (ludics#1063). A leg run as a ``bg-run.sh`` directory's own command writes the
request it runs for into that directory, as ``request`` (one line, the ``--request`` given), so
``execution conclude --from-bg-run`` can tie the directory to its request where the box alone
cannot (execution.py's THE RUN'S REQUEST). It is the directory's own command when ``BG_RUN_DIR``
(bg-run.sh's, for the command it starts) is absolute and that directory's ``cpid`` names this
process's own pid: ``bg-run.sh spawn <parent> -- fleet-worker.sh execution leg ...`` keeps one pid
from bg-run.sh's publication through the shims' execs to Python. Anything else writes nothing, and
the directory keeps today's reading: a leg not under bg-run.sh, a leg that inherited BG_RUN_DIR
from a suite or a wrapper (``sh -c '... && fleet-worker.sh execution leg ...'``, whose pid is not
cpid), a pid space where bg-run.sh's ``$$`` is not Python's (Git Bash). It is written once the
arguments are accepted and before the registry is read, so a leg refused by the registry or the box
still names its request; a ``request`` already there is never replaced, and a write the filesystem
refuses is a warning on stderr, never the leg's failure. ``hold_in_worktree`` is this verb, so it
writes one too; an ``execution slot`` without ``--request`` (slot.py's THE RUN'S BINDING) and a plain
``execution hold -- <command>`` write none: their directory is on the box that runs them, the
reservation's execution host, where the box alone binds it (execution.py's ``bg_run_boxes``).

THE ACKNOWLEDGEMENT (ludics#1530). A dropped connection used to leave a far shell that could start
late, after the leg had given up, holding the whole script it was sent. Now the leg writes its far
shell one line first, ``ack_stub``, which prints the shell's pid under this invocation's token, and
nothing else: the body (the prelude and LEG, everything that can take the worktree's lock or run
the runner) is written only once the leg has read that line, at a line's end (a login banner with no
newline before it passes through), in its normal reading -- never in a stop's -- and the anchor has
released it (registry.py's THE RELEASE; refused once the request is concluded, so no leg can send a
body after a conclusion that saw none released). The release's anchor process is the stream's child,
owned as the far side is: spawned under the same stop deferral and held before it clears, then
killed (its session) and reaped by the stream after the answer, or by its stop handler, whatever
interrupted the release. Otherwise the leg closes the far shell's stdin
with the body unsent -- at EOF, a stop, a refusal, an anchor that did not answer, or no pid line in
FLEET_LEG_ACK_WAIT seconds (120; the client is then killed) -- so a far shell started at any time
reads the stub, prints its pid and ends. The boundary: what is copied before the far shell (the
control patch, the --file) is inert, and swept (THE SWEEP); a far side that answers and then hangs
before its pid line is bounded by the wait, one that hangs after it is not.

THE RUN'S FACTS (ludics#2291, ``runfacts.py``). A leg that is a run directory's own command, once its box has
reported the runner's end, leaves there what it ran, on which commit and box, for ``pr-review.sh run-evidence``.
Facts that arrive damaged are left out, and the status beside them stands.

THE RECEIPT (ludics#1530). A leg that ends unreachable with no body released -- ssh's 255 or the
wait before the pid line (stage ``ack``), an anchor that did not answer the release (``release``),
a copy that failed (``control-copy``, ``file-copy``) -- writes ``unsent`` into the bg-run.sh
directory it is the command of, as it writes ``request`` (THE RUN'S REQUEST: complete, by link,
never over one there, nothing from a leg that is not the directory's own command): one line,
``v1 <request> <execution host> <stage>``. It is the evidence ``execution conclude --unreached-leg``
reads; its absence proves nothing, and a write the filesystem refuses is a warning, the leg's status
unchanged.

THE STOP (ludics-lite#767). The far side reports its shell's pid first, under this invocation's
token (``execution-leg <token>: far: <pid>``, consumed, never passed through: THE ACKNOWLEDGEMENT). While the leg streams,
a SIGTERM, SIGINT or SIGHUP to it (``bg-run.sh stop`` signals the run's whole group; a Ctrl-C) ends
the far side too, where until #767 it ran on holding the worktree's lock: the leg starts ``STOP`` on
the box in a session of its own (so the stop's group signals do not cut it), which, once the pid
still carries the token, sends SIGTERM to the far shell (in its setup this ends it; during the runs
a trap defers it, and INT and HUP) and, every second for up to the far shell's grace (``graces.py``'s
FAR_SHELL: 25 s at the default input), to the far shell's ``execution slot`` or ``execution hold`` child, the wrapper, which ends the runner's process group and dies (group.py, THE
SIGNALLED WRAPPER). The far shell then winds down as after any ended run -- the control reverted,
its files removed -- even with its connection gone, since it ignores SIGPIPE once the wrapper has
returned. The leg waits up to LEG's grace (30 s at the default input) for the stop's report, then
dies of the signal it got; the stop says its own last line when its ssh ends, then or later
(``sshlog.alone``). A second signal ends the leg at once. Those graces, and the wrappers' inside
them, are THE GRACES (ludics#827): each strictly longer than the one inside it, from the input settled where
the leg was started, before it reaches the box, which its far side's wrappers are handed. The far side refuses a
tested commit whose ``stop-grace`` is another figure (graces.py, THE LEG'S CHECK). The boundary: only a signal the leg receives while it streams reaches the
far side. On the caller's own box the far shell runs in a session of its own, as over ssh, so a
signal aimed at the leg's group reaches it only through the stop (ludics-lite#816: until then the
group signal reached the wrapper before the far stop could see its tree, THE ESCAPED). A SIGKILL of
the leg, a dropped connection, and a box that ssh cannot reach at stop time
(``EXECUTION LEG STOP UNREACHABLE``, which prints the pid and the command that ends it there) leave
the runner running, as UNREACHABLE says. A stop in the far side's setup ends its shell, and a git
command it started finishes on its own; its private ref and staged files are left, for a later leg's
SWEEP. The stop reads ``ps`` on the box (Linux, macOS, WSL).

THE SWEEP (ludics#715). A leg's staged files (the control patch, the ``--file``) are copied to the box
before its far shell starts, so one whose ssh or bash cannot start leaves them there, and a stop or a
kill in the far side's setup leaves them and its ``refs/fleet-leg/<pid>``; nothing reads them and
they hold no lock. So each far shell, before it takes its worktree's lock (which THE WORKTREE WAIT may
wait an hour for), CLAIMS its own staged files
-- a shared flock on a descriptor of its own, which every process it starts inherits, the slot or
hold wrapper included, as the worktree's lock is (a claim it finds already swept refuses the leg,
nothing run) -- and then sweeps: it removes each staged file of ``$STATE/leg-control`` and
``$STATE/leg-files`` older than STAGED_GRACE (an hour) whose exclusive flock it can take, and each
``refs/fleet-leg/<pid>`` of its own ``--checkout`` whose pid is no live process on the box (this
shell's own excepted), said in one line (``swept what earlier legs left``). The age bound is not the
leg's run bound: a leg that runs for days holds its claim for as long as any process of it runs, so
the age covers only the gap from the copy to the claim -- seconds (the second copy, ssh's connect,
the far side's first checks) -- and an hour is outlived only by a file whose leg never claimed it.
The boundary, a fail-closed allowlist: regular files directly in those two directories named as the
leg names them (``<request>.<16 hex token>.<name>``, each part in ``[A-Za-z0-9._-]``), and refs
``refs/fleet-leg/<digits>``; anything else there is left. What it does not do: sweep a box no later
leg reaches, or a checkout no later leg names; remove a ref whose pid the system has given to another
process since (it waits for that process to end), or any ref when ``ps`` cannot see the far shell
itself; or stop the ``git fetch`` a stopped setup left running, which may write its ref back after the
sweep, for the next one. A file a claim misses -- one whose far shell took over an hour to reach its
first checks -- is swept, and that leg refuses (above), never runs without its patch.

THE ESCAPED (ludics-lite#816). The wrapper's group kill reaches only its group, and a runner may
leave it: OCANNL's ``tools/test-run.sh`` runs dune in a group of its own, holding the runner's
worktree lock, which its supervisor reaps on a TERM -- when the supervisor is ended first (until
ludics#827 every wrapper escalated to SIGKILL after the same 10 s grace; now one whose input
under-states the runner's reap still does), dune runs on and the next run there is
refused, "another test-run is active", until ``tools/test-run.sh stop`` reaps the group it
recorded (a stopped leg of wave-20261026, ahrefs/ocannl#1638's hand-back). So the far stop records
the wrapper's whole process tree (pid, group and ``ps -o lstart`` start time), before its SIGTERM
and every second after while the wrapper runs, and once the far shell has ended it ends what of
those trees still runs with the start time it was seen with: SIGTERM to each, and to the group it
leads (members it started since), then SIGKILL after 10 s, said on the far stop's output. What it
does not reach: a process that left the tree before the stop (a daemon that double-forked away),
one born after the last look at the tree, and a tree whose far shell still runs at the FAR_SHELL bound
(said, as before). The far shell's own processes outside the wrapper (its setup's git, the
control's revert) are not in it.
"""

import contextlib
import os
import re
import secrets
import select
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import FrameType, MappingProxyType
from typing import IO, Any, Literal, NoReturn, assert_never, cast

from ludics import cli, grammar, proc
from ludics.fleetworker import execution, graces, revision, runfacts, slot
from ludics.fleetworker.config import SHORT_BOUND, Config, fetch_timeout_s
from ludics.fleetworker.farargs import NAMED_ARGS, NamedArgs
from ludics.fleetworker.farside import clear_git_repo_vars
from ludics.fleetworker.identity import die
from ludics.fleetworker.preflight import knob
from ludics.fleetworker.registry import bound_commit, holder_facts, ref_name_ok, standing_on_host
from ludics.fleetworker.runfacts import own_run_dir, place_run_file
from ludics.fleetworker.sshlog import SshLog, alone, not_reached
from ludics.fleetworker.transport import UNREACHABLE, Done, fleet_name, far_argv, is_local, prelude, put_file, substitution
from ludics.shellquote import shell_quote
from ludics.worktreeadd import WORKTREE_ADD

USAGE = (
    "execution leg --request <id> [--box <box>] --rev <sha|branch> --checkout <dir> --worktree <dir>"
    " [--remote <name>] [--base <branch>] [--control <patch>] [--file <local file>] [--reads-no-config] [--cpu|--gpu]"
    " [--wait <seconds>] [--wait-window[=<seconds>]] [--deadline <seconds>] -- <runner command...>"
)
FILE_WORD = "{file}"  # the runner word THE FILE replaces with the shipped copy's path
OptionValue = Literal["none", "string", "whole", "positive", "optional_whole"]
OptionTarget = Literal["value", "slot", "no_config"]


@dataclass(frozen=True)
class AllowInLegOptions:
    """Accepted in ``execution assign``'s ``leg_options`` (for any kind, or correctness only)."""

    kinds: Literal["any", "correctness"] = "any"
    refuse_in_runner: bool = False
    exclusive_slot: bool = False


@dataclass(frozen=True)
class SetByAssign:
    """Owned by the reservation or request fields; never accepted in ``leg_options``."""

    owner: str


@dataclass(frozen=True)
class RefuseInRequest:
    """Refused in runner requests: neither accepted in ``leg_options`` nor passed through ``runner``."""


@dataclass(frozen=True)
class RunnerOnly:
    """Never accepted in ``leg_options``; a matching word in ``runner`` keeps its runner meaning."""


AssignPolicy = AllowInLegOptions | SetByAssign | RefuseInRequest | RunnerOnly


@dataclass(frozen=True)
class OptionSpec:
    """One direct CLI option ``execution leg`` accepts, its parser target, and its assignment policy."""

    value: OptionValue
    target: OptionTarget
    assign: AssignPolicy

    @property
    def takes_value(self) -> bool:
        """Whether the option requires a value in the next argv entry."""
        return self.value in ("string", "whole", "positive")


# THE CLI OPTIONS (ludics#1292): the one table both this parser and execution assign read.
CLI_OPTIONS: Mapping[str, OptionSpec] = MappingProxyType({
    "--request": OptionSpec("string", "value", SetByAssign("request_id")),
    "--box": OptionSpec("string", "value", SetByAssign("reservation execution_host")),
    "--rev": OptionSpec("string", "value", SetByAssign("requested_revision")),
    "--checkout": OptionSpec("string", "value", SetByAssign("clone")),
    "--worktree": OptionSpec("string", "value", SetByAssign("checkout")),
    "--remote": OptionSpec("string", "value", AllowInLegOptions("any")),
    "--base": OptionSpec("string", "value", AllowInLegOptions("any")),
    "--control": OptionSpec("string", "value", AllowInLegOptions("any")),
    "--file": OptionSpec("string", "value", AllowInLegOptions("any")),
    "--reads-no-config": OptionSpec("none", "no_config", AllowInLegOptions("any", refuse_in_runner=True)),
    "--cpu": OptionSpec("none", "slot", AllowInLegOptions("correctness", refuse_in_runner=True, exclusive_slot=True)),
    "--gpu": OptionSpec("none", "slot", AllowInLegOptions("correctness", refuse_in_runner=True, exclusive_slot=True)),
    "--wait": OptionSpec("whole", "slot", AllowInLegOptions("correctness")),
    "--wait-window": OptionSpec("optional_whole", "slot", AllowInLegOptions("correctness")),
    "--deadline": OptionSpec("positive", "slot", AllowInLegOptions("any")),
})
# Direct CLI flags taking a required value in the next argv entry (derived from CLI_OPTIONS).
REQUIRED_VALUE_FLAGS = frozenset(flag for flag, spec in CLI_OPTIONS.items() if spec.takes_value)
DISPATCHED = execution.DISPATCHED
HEX = re.compile(r"[0-9a-fA-F]{7,}")
OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REMOTE = re.compile(r"[A-Za-z0-9._-]+")
SECONDS = re.compile(r"[1-9][0-9]*")
WHOLE = re.compile(r"[0-9]+")
RUN_BOUND = "86400"  # each run's --deadline when the leg names none: a day, a bound only to reap with
# A correctness leg's slot --wait when it names none (ludics#1620): a standing-leg box is shared by a
# wave's legs, each some 25 minutes, so the slot's own 600 s default refused legs that would have
# run in their turn (the slot's queue keeps that turn, slot.py's THE QUEUE).
LEG_SLOT_WAIT = "3600"
HELD_BACK = 128  # a private status line may carry a 64-hex commit and a 16-hex token

# A HINT FOR A PATH FROM ANOTHER BOX'S HOME (ludics-lite#669), appended to the far side's refusals of
# a --checkout or --worktree it cannot use. A `~` the CALLER's shell expanded arrives as that box's
# home (rog's /home/<user> at mac-studio, whose home is /Users/<user>), which expand_tilde, seeing no
# `~`, cannot undo. Its boundary, an allowlist: a path under /home/<name> or /Users/<name> whose home
# directory is neither this box's $HOME nor, physically, the directory $HOME is, and which is not
# under $HOME, gets the hint; any other path, and a box with no $HOME, gets none (empty output). It
# says why only as a question: another user's home on this box is the same shape.
NOT_HOME = r"""not_home() {
  local rest name top here
  case "$1" in /home/?*|/Users/?*) ;; *) return 0 ;; esac
  [ -n "${HOME:-}" ] || return 0
  case "$1" in "${HOME%/}"|"${HOME%/}"/*) return 0 ;; esac
  rest=${1#/*/}; name=${rest%%/*}; [ -n "$name" ] || return 0
  top="${1%%/"$rest"}/$name"
  here=$(cd "$HOME" 2>/dev/null && pwd -P) || here=${HOME%/}
  [ -d "$top" ] && [ "$(cd "$top" 2>/dev/null && pwd -P)" = "$here" ] && return 0
  printf "; %s is not %s's home directory (%s): a ~ expanded by the caller's shell? spell far-side paths absolutely, or quote '~/...'" "$top" "$BOX" "$HOME"
}
"""

# THE BACKEND PIN (see the header), one parser for every reader of .github/fleet-leg (the leg here,
# `execution tip-run`'s GPU-loop check, ludics-lite#793). Bash 3.2: no arrays of its own, no case
# conversion. Each function prints why (one line, no prefix) and returns 1 when it refuses.
#   fleet_leg_read <checkout> <sha>: prints the file's text at <sha> (exit 0), nothing (exit 2) when
#     <sha> has none, or why it is unreadable (exit 1: git failed, or a NUL byte, which a shell
#     variable would drop, making a binary file read as one with no pins).
#   backend_pin <file text> <gpu: 0|1> <runner argv...>: exit 0 when the leg may run. The file is
#     parsed whatever the leg declares, so a line this version cannot read refuses a --cpu leg too.
#   backend_unpinned <the same arguments>: its judgment alone, for a caller that has reserved nothing
#     (`execution assign`): exit 2 when the argv lacks a pin, 1 when the file is not one the fleet reads.
#   backend_pin_to <file text> <backend> <runner argv...>: exit 0 only when the argv pins <backend>
#     and nothing else -- every pin it satisfies names exactly <backend> -- and the file names a pin.
# pin_grammar and pin_scan set the caller's locals (bash scopes dynamically): pin_flags, pin_envs and
# pin_asks (the file's pins, the asks with `<backend>` for the value), pin_plan (its slot-plan path,
# or empty), pin_floor and pin_writes (its disk settings, or empty), pin_report (its run-report path, or empty),
# pin_owed (its owed-record path, or empty), pin_fail (its fail-lines command, or empty),
# pin_checks (its merge-checks, a `<need> <command>` line each, or empty), pin_grace (its stop-grace, or empty),
# and pin_any (a pin the argv satisfies) and pin_other (the first one naming another backend
# than pin_target, as `<how>`).
# THE GRAMMAR FLOOR (grammar.py, ludics#936): FLEET_LEG_GRAMMAR is this reader's version and
# FLEET_LEG_SINCE its `<directive>=<version>` words for directives after grammar 1, rendered from
# grammar.py into the script, so the version that judges a file is the sending checkout's.
PIN = f"""FLEET_LEG_GRAMMAR={grammar.VERSION} FLEET_LEG_SINCE='{" ".join(f"{d}={v}" for d, v in sorted(grammar.FLEET_LEG_SINCE.items()))}'
""" + r"""fleet_leg_read() {
  local co="$1" sha="$2" text
  # The commit's own list: an entry whose content git cannot read (a partial clone, offline) is no absent file.
  text=$(git -C "$co" ls-tree --full-tree "$sha" -- .github/fleet-leg) || { printf '%s' "cannot list .github/fleet-leg at $sha in $co (above)"; return 1; }
  case "$text" in *" blob "*) ;; *) return 2 ;; esac
  text=$(git -C "$co" cat-file blob "$sha:.github/fleet-leg") || { printf '%s' "cannot read .github/fleet-leg at $sha in $co (above)"; return 1; }
  [ "$(git -C "$co" cat-file blob "$sha:.github/fleet-leg" | tr -d '\000' | wc -c)" -eq "$(git -C "$co" cat-file -s "$sha:.github/fleet-leg")" ] ||
    { printf '%s' ".github/fleet-leg at $sha holds NUL bytes, which the fleet does not read"; return 1; }
  printf '%s' "$text"
}
pin_grammar() {
  local text="$1" raw d w extra good n=0 sp cr nl previous need="" first=1 since s
  sp=" $(printf '\t')" cr=$(printf '\r') nl='
'
  pin_flags="" pin_envs="" pin_asks="" pin_plan="" pin_report="" pin_owed="" pin_floor="" pin_writes="" pin_fail="" pin_checks="" pin_grace=""
  while IFS= read -r raw || [ -n "$raw" ]; do
    n=$((n + 1))
    d="" w="" extra=""
    read -r d w extra <<<"$raw"
    case "$d" in ''|'#'*) continue ;; esac
    # THE GRAMMAR FLOOR: only as the first line that is not blank or a comment, so it is judged
    # before any directive this reader may not know.
    if [ "$d" = requires-grammar ]; then
      case "$w" in [1-9]|[1-9][0-9]|[1-9][0-9][0-9]) good=1 ;; *) good="" ;; esac
      if [ -z "$first" ] || [ -z "$good" ] || [ -n "$extra" ]; then
        printf '%s' ".github/fleet-leg line $n is not a grammar floor the fleet reads ($d${w:+ $w}${extra:+ $extra}): requires-grammar <N>, N from 1 to 999 with no leading zero, once, as the file's first line that is not blank or a # comment"
        return 1
      fi
      if [ "$w" -gt "$FLEET_LEG_GRAMMAR" ]; then
        printf '%s' ".github/fleet-leg requires grammar $w (line $n), and the skills checkout that sent this leg or run reads fleet-leg grammar $FLEET_LEG_GRAMMAR: refresh it (fleet-worker.sh refresh <its box>; a caller in a separate worktree updates that worktree or runs from a current checkout) and send it again"
        return 1
      fi
      need=$w first=""
      continue
    fi
    first=""
    good=""
    case "$d" in
      pin-flag) case "$w" in -*[!A-Za-z0-9_.-]*|-|--) ;; -*) good=1 ;; esac ;;
      pin-env) case "$w" in *[!A-Za-z0-9_]*|[0-9]*|'') ;; *) good=1 ;; esac ;;
      # A path in the worktree: relative, no `..` or `.` component, no empty one, not an option.
      slot-plan|run-report|owed-record)
        case "$d" in
          slot-plan) previous=$pin_plan ;;
          run-report) previous=$pin_report ;;
          owed-record) previous=$pin_owed ;;
        esac
        case "$w" in ''|/*|-*|*[!A-Za-z0-9_./-]*|*//*|*/|.|..|./*|../*|*/./*|*/../*|*/.|*/..) ;;
          *) [ -n "$previous" ] || good=1 ;;
        esac ;;
      min-free-gib) case "$w" in ''|*[!0-9]*) ;; *) [ -n "$pin_floor" ] || good=1 ;; esac ;;
      run-writes-gib) case "$w" in ''|*[!0-9]*|??????????*) ;; *) [ -n "$pin_writes" ] || good=1 ;; esac ;;
      stop-grace) case "$w" in ''|*[!0-9]*|?????*) ;; *) [ -n "$pin_grace" ] || good=1 ;; esac ;;
      # THE FAILING LINES: the rest of the line, as written, is one shell command (no CR, as no
      # other line takes one).
      fail-lines) case "$raw" in *"$cr"*) ;; *) [ -n "$w" ] && [ -z "$pin_fail" ] && good=1 extra="" ;; esac ;;
      merge-check)
        case "$w" in ''|[!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) ;;
          *) case "$raw$nl$pin_checks" in *"$cr"*|*"$nl$w "*) ;; *) [ -z "$extra" ] || good=1 extra="" ;; esac ;;
        esac ;;
    esac
    if [ -z "$good" ] || [ -n "$extra" ]; then
      printf '%s' ".github/fleet-leg line $n is not one the fleet reads ($d${w:+ $w}${extra:+ $extra}): pin-flag <option>, pin-env <NAME>, one slot-plan <path in the worktree>, one run-report <path in the worktree>, one owed-record <path in the worktree>, one fail-lines <shell command>, one min-free-gib <GiB>, one run-writes-gib <GiB> (1-9 digits), one stop-grace <seconds> (1-4 digits), one merge-check <need> <shell command> a need, requires-grammar <N> as the first of them (this reader reads grammar $FLEET_LEG_GRAMMAR), a # comment or a blank line"
      return 1
    fi
    since=1
    for s in $FLEET_LEG_SINCE; do [ "${s%%=*}" != "$d" ] || since=${s#*=}; done
    if [ "$since" -gt "${need:-1}" ]; then
      printf '%s' ".github/fleet-leg line $n uses $d, which fleet-leg grammar $since introduced, but the file requires grammar ${need:-1}: open it with requires-grammar $since, so a checkout older than that refuses on the floor rather than on this line"
      return 1
    fi
    case "$d" in
      pin-flag) pin_flags="$pin_flags $w"; pin_asks="$pin_asks, $w <backend>" ;;
      pin-env) pin_envs="$pin_envs $w"; pin_asks="$pin_asks, env $w=<backend>" ;;
      slot-plan) pin_plan=$w ;;
      run-report) pin_report=$w ;;
      owed-record) pin_owed=$w ;;
      min-free-gib) pin_floor=$w ;;
      run-writes-gib) case "$w" in *[1-9]*) pin_writes=$w ;; *) pin_writes=0 ;; esac ;;
      stop-grace) pin_grace=$w ;;
      # The line less its leading blanks, the key, the blanks after it and its trailing blanks.
      fail-lines) pin_fail=${raw#"${raw%%[!$sp]*}"}; pin_fail=${pin_fail#fail-lines}; pin_fail=${pin_fail#"${pin_fail%%[!$sp]*}"}
        pin_fail=${pin_fail%"${pin_fail##*[!$sp]}"} ;;
      merge-check) s=${raw#*"$d"}; s=${s#*"$w"}; s=${s#"${s%%[!$sp]*}"}
        pin_checks="$pin_checks$w ${s%"${s##*[!$sp]}"}$nl" ;;
    esac
  done <<FLEET_LEG_PIN
$text
FLEET_LEG_PIN
  pin_asks=${pin_asks#, }
}
# A value the argv pins: counted, and compared with pin_target when there is one.
pin_seen() {
  pin_any=1
  [ -z "$pin_target" ] || [ -n "$pin_other" ] || [ "$1" = "$pin_target" ] || pin_other="$2"
}
pin_scan() {
  local a f prev first cmd
  if [ -n "$pin_envs" ] && [ "${1##*/}" = env ]; then
    # Each NAME's value is its LAST assignment among those after `env` (empty ones included), as env
    # applies them: `NAME=cuda NAME=` leaves it empty. A command must follow them: a bare `env
    # NAME=cuda` runs no runner, only prints the environment, and exits 0. Any word holding a `=` is
    # an assignment to env (GNU env takes `1=x` as one), so the command is the first word without.
    for f in $pin_envs; do
      first=1; prev=""; cmd=""
      for a in "$@"; do
        if [ -n "$first" ]; then first=""; continue; fi
        case "$a" in *=*) ;; *) cmd=1; break ;; esac
        case "$a" in "$f="*) prev=${a#*=} ;; esac
      done
      [ -z "$prev" ] || [ -z "$cmd" ] || pin_seen "$prev" "$f=$prev"
    done
  fi
  first=1; prev=""
  for a in "$@"; do
    if [ -n "$first" ]; then first=""; continue; fi
    [ "$a" != -- ] || break
    [ -z "$prev" ] || [ -z "$a" ] || pin_seen "$a" "$prev $a"
    prev=""
    for f in $pin_flags; do
      [ "$a" != "$f" ] || prev=$f
      case "$a" in "$f="?*) pin_seen "${a#*=}" "$a" ;; esac
    done
  done
}
backend_unpinned() {
  local text="$1" gpu="$2" pin_flags pin_envs pin_asks pin_plan pin_report pin_owed pin_floor pin_writes pin_fail pin_checks pin_grace pin_any="" pin_other="" pin_target="" hint="" e
  shift 2
  pin_grammar "$text" || return 1
  [ "$gpu" = 1 ] && [ -n "$pin_flags$pin_envs" ] || return 0
  pin_scan "$@"
  [ -z "$pin_any" ] || return 0
  # A shell's -c string is one word to this reader: say the form that carries the pin outside it.
  case "${1##*/}" in
    sh|bash|dash|zsh|ksh)
      case "${2:-}" in
        --*) ;;
        -*c*)
          if [ -n "$pin_envs" ]; then
            for e in $pin_envs; do break; done
            hint="; a pin inside a ${1##*/} -c string is no word of the argv: lead with it, env $e=<backend> ${1##*/} -c '...', or keep that leading env pin and give the runner a list or script as a file, --file <local file> and the runner word {file}"
          else
            hint="; a pin inside a ${1##*/} -c string is no word of the argv: run the runner itself, its pin among its words, and give it a list or script as a file, --file <local file> and the runner word {file}"
          fi ;;
      esac ;;
  esac
  printf '%s' "this leg may hold the GPU (no --cpu), but its runner pins no backend, and .github/fleet-leg asks for one of: $pin_asks; pin it (as words of the runner's own argv)$hint."
  printf '%s' \
    ' In a runner request, use {"leg_options":["--cpu"]} for a correctness leg that holds no GPU (replacing any --gpu),' \
    ' or {"leg_options":["--reads-no-config"]} for a runner that reads no project configuration.' \
    ' Keep other entries in leg_options. In a full leg command, put the option before --.'
  return 2
}
backend_pin() {
  local rc=0
  backend_unpinned "$@" || rc=$?
  [ "$rc" -ne 0 ] || return 0
  [ "$rc" -ne 2 ] || printf '%s' \
    ' Send the refusal log to the coordinator before resubmitting an assignment.' \
    ' To reassign the same correctness request, the coordinator reconciles it to reserved after verifying that nothing ran and no process remains'
  return 1
}
backend_pin_to() {
  local text="$1" pin_target="$2" pin_flags pin_envs pin_asks pin_plan pin_report pin_owed pin_floor pin_writes pin_fail pin_checks pin_grace pin_any="" pin_other=""
  shift 2
  pin_grammar "$text" || return 1
  if [ -z "$pin_flags$pin_envs" ]; then
    printf '%s' "this run is the $pin_target backend's, but .github/fleet-leg names no pin-flag or pin-env, so whether its command selects $pin_target cannot be checked"
    return 1
  fi
  pin_scan "$@"
  if [ -z "$pin_any" ]; then
    printf '%s' "this run is the $pin_target backend's, but its command pins no backend, and .github/fleet-leg asks for one of: $pin_asks; pin $pin_target (as words of the command's own argv)"
    return 1
  fi
  [ -z "$pin_other" ] || { printf '%s' "this run is the $pin_target backend's, but its command pins another ($pin_other)"; return 1; }
}
"""

# THE SWEEP (ludics#715, see the header). A staged file's claim must be taken within this many seconds
# of its copy: the --file's copy, ssh's connect (ConnectTimeout=15) and the far side's first checks
# come between, so an hour is a bound only a file whose leg never started outlives.
STAGED_GRACE = 3600
# What the sweep reads, a fail-closed allowlist: regular files directly in $STATE/leg-control and
# $STATE/leg-files named as run_leg names them (<request>.<16 hex token>.<name>, each part in
# [A-Za-z0-9._-]), and refs refs/fleet-leg/<digits> of the leg's own --checkout. Anything else there
# is not the fleet's and is left alone.
SWEEP_PY = r"""import fcntl, os, re, stat, sys, time
state, grace, own = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
# The claim: a shared flock on each of this leg's own files, through the descriptor the far shell
# opened, and the file still at its path (a sweep that won the race unlinked it): else exit 3.
for fd, path in zip(own[0::2], own[1::2]):
    try:
        fcntl.flock(int(fd), fcntl.LOCK_SH | fcntl.LOCK_NB)
        mine, there = os.fstat(int(fd)), os.stat(path)
    except OSError:
        sys.exit(3)
    if (mine.st_dev, mine.st_ino) != (there.st_dev, there.st_ino):
        sys.exit(3)
named = re.compile(r"[A-Za-z0-9._-]+\.[0-9a-f]{16}\.[A-Za-z0-9._-]+")
now = time.time()
for sub in ("leg-control", "leg-files"):
    where = os.path.join(state, sub)
    try:
        names = sorted(os.listdir(where))
    except OSError:
        continue
    for name in names:
        path = os.path.join(where, name)
        try:
            st = os.lstat(path)
            if not named.fullmatch(name) or not stat.S_ISREG(st.st_mode) or now - st.st_mtime < grace:
                continue
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            # Claimed: its leg, or a process it started, still holds it.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held, there = os.fstat(fd), os.lstat(path)
            if (held.st_dev, held.st_ino) == (there.st_dev, there.st_ino):
                os.unlink(path)
                print(path)
        except OSError:
            pass
        finally:
            os.close(fd)
"""
SWEEP = (f"STAGED_GRACE={STAGED_GRACE}\nSWEEP_PY={shlex.quote(SWEEP_PY)}\n" + r"""# sweep_staged <checkout> [<fd> <path>]...: claim this leg's own staged files (exit 3 when one was
# lost), then remove the stale ones earlier legs left; each path or ref removed on stdout.
sweep_staged() {
  local co="$1" r p
  shift
  "$SKILLS_REPO/scripts/py" -c "$SWEEP_PY" "$STATE" "$STAGED_GRACE" "$@" </dev/null || return
  # A private ref whose far shell is no live process on this box: nothing will read it. A ps that
  # cannot see this shell sees no process, so it sweeps no ref.
  ps -p "$$" >/dev/null 2>&1 || return 0
  git -C "$co" for-each-ref --format='%(refname)' refs/fleet-leg/ 2>/dev/null | while IFS= read -r r; do
    p=${r#refs/fleet-leg/}
    case "$p" in ''|*[!0-9]*) continue ;; esac
    [ "$p" != "$$" ] || continue
    if ps -p "$p" >/dev/null 2>&1; then continue; fi
    git -C "$co" update-ref -d "$r" >/dev/null 2>&1 && printf '%s\n' "$r"
  done
  return 0
}
""")

# What every far side that judges a leg's worktree shares (this verb, `farside-close`): one reading
# of what the checkout is and is holding, and above all ONE LOCK. A second spelling of the lock's key
# would name another file, and a close-out would remove a worktree a leg still runs in.
#   common <path>, gitdir <path>: its git common directory, its git directory, physical; empty when
#     it is no checkout. A failed `git rev-parse` stops them before the `cd` that makes its answer
#     absolute: bash 3.2's `cd ""` succeeds and stays put, so a plain directory would read as its own.
#   dirt <path>: what makes a worktree not the commit at its HEAD: changed, staged or untracked paths
#     and submodules, whatever the configuration says to show or ignore; git's own failure is its
#     status, never an empty (clean) answer.
#   leg_mark: the file in a linked worktree's git directory that says a leg made it, holding the
#     commit the last leg checked out there; aside_mark: beside it, in one a leg set aside, the physical
#     path it was moved from (THE DIRTY WORKTREE); aside_prefix: how the name of
#     such a tree begins (ASIDE); on_branch <path>: HEAD is a branch.
#   canon <path>: the nearest existing ancestor's physical path, then the rest as given, so a leg
#     before the worktree exists and one after it name the same lock.
#   leg_lock_file <canon's output>, leg_flock [<seconds> [<line> [<pid>]]]: the lock's file, and a flock on
#     descriptor 9 (the caller opens the descriptor, so a refusal can name a failed open). Without
#     seconds, or with 0, it tries once: exit 0 taken, 3 held. With them, held at the first try, it
#     waits (THE WORKTREE WAIT, LEG_FLOCK_PY): exit 10 taken after waiting, 3 at the bound or once
#     the shell whose pid it is given (its parent's, without one) is gone. A flock belongs to the open file, so it holds until the last process
#     that inherited it has exited. Taken by scripts/py (Python >= 3.12, which `execution slot` needs
#     on the box anyway), since macOS has no flock(1).
# LEG_FLOCK_PY: THE WORKTREE WAIT's helper. One monotonic deadline from the first contended try; the
# tick is armed against the time left BEFORE the waiting line is written, so an output pipe that
# stalls the write cannot carry the wait past it; a lock taken late, or as the tick fired, is
# released (LOCK_UN: the far shell's own descriptor keeps the open file, and with it the lock, after
# this process exits) and reported as held.
LEG_FLOCK_PY = r"""import fcntl, os, signal, sys, time
# The deadline is taken before the first try, so a helper descheduled after it cannot start a fresh
# one; the shell it waits for is the pid it is given (the far shell's own), alive or not, never
# whichever process adopted it.
end = time.monotonic() + (int(sys.argv[1]) if len(sys.argv) > 1 else 0)
first, parent = os.getppid(), int(sys.argv[3]) if len(sys.argv) > 3 else os.getppid()
def gone():
    # Reparented (its shell ended, reaped or not), or the shell it was given no longer exists (one
    # that ended before this process first asked who its parent is).
    if os.getppid() != first:
        return True
    try:
        os.kill(parent, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False
def release():
    try:
        fcntl.flock(9, fcntl.LOCK_UN)
    except OSError:
        pass
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    sys.exit(0)
except BlockingIOError:
    if end - time.monotonic() <= 0:
        sys.exit(3)
class Over(Exception):
    pass
def tick(signum, frame):
    left = end - time.monotonic()
    if left <= 0 or gone():
        raise Over
    signal.setitimer(signal.ITIMER_REAL, min(1.0, left))
signal.signal(signal.SIGALRM, tick)
signal.setitimer(signal.ITIMER_REAL, max(0.001, min(1.0, end - time.monotonic())))
try:
    if len(sys.argv) > 2 and sys.argv[2]:
        sys.stderr.write(sys.argv[2] + "\n")
        sys.stderr.flush()
    fcntl.flock(9, fcntl.LOCK_EX)
    signal.setitimer(signal.ITIMER_REAL, 0)
except Over:
    signal.setitimer(signal.ITIMER_REAL, 0)
    release()
    os._exit(3)
if time.monotonic() > end or gone():
    release()
    os._exit(3)
os._exit(10)
"""
ASIDE = ".fleet-leg-aside."  # a tree set aside is <parent>/<ASIDE><name>.<k> (THE DIRTY WORKTREE)
WORKTREE = f"LEG_FLOCK_PY={shlex.quote(LEG_FLOCK_PY)}\naside_prefix={ASIDE}\n" + r"""common() { (cd "$1" 2>/dev/null && d=$(git rev-parse --git-common-dir 2>/dev/null) && cd "$d" 2>/dev/null && pwd -P); }
gitdir() { (cd "$1" 2>/dev/null && d=$(git rev-parse --git-dir 2>/dev/null) && cd "$d" 2>/dev/null && pwd -P); }
dirt() { git -C "$1" status --porcelain --untracked-files=all --ignore-submodules=none 2>/dev/null; }
leg_mark=fleet-leg aside_mark=fleet-leg-aside
on_branch() { git -C "$1" symbolic-ref -q HEAD >/dev/null 2>&1; }
canon() {
  local p="$1" rest="" base
  while [ ! -d "$p" ] && [ "$p" != / ] && [ "$p" != . ]; do rest="/$(basename "$p")$rest"; p=$(dirname "$p"); done
  base=$(cd "$p" && pwd -P) || return 1
  printf '%s%s' "${base%/}" "$rest"
}
leg_lock_file() { printf '%s' "$STATE/leg-locks/$(printf '%s' "$1" | cksum | tr ' ' -)"; }
leg_flock() {
  "$SKILLS_REPO/scripts/py" -c "$LEG_FLOCK_PY" "$@" </dev/null
}
"""

UNPINNED = 2  # backend_unpinned's exit for a runner without a pin


@dataclass(frozen=True)
class DiskPolicy:
    floor: str = ""
    writes: int = 0
    problem: str = ""


def disk_policy(text: str) -> DiskPolicy:
    """Read the same two settings as the far side. The blob is data on stdin, never shell source."""
    if "\0" in text:
        return DiskPolicy(problem=".github/fleet-leg holds NUL bytes")
    script = PIN + 'pins=$(cat) && pin_grammar "$pins" || exit 1\nprintf "%s:%s" "$pin_floor" "$pin_writes"\n'
    read = proc.run_tool("bash", ["-c", script], stdin=text.encode("utf-8", "surrogateescape"), timeout=30)
    if read.rc or not re.fullmatch(r"[0-9]*:[0-9]{0,9}", read.stdout):
        return DiskPolicy(problem=read.stdout or read.stderr or f"cannot parse .github/fleet-leg (exit {read.rc})")
    floor, writes = read.stdout.split(":")
    return DiskPolicy(floor, int(writes or "0"))


def pin_judged(checkout: str, sha: str, argv: Sequence[str], timeout: float) -> tuple[int, str]:
    """THE BACKEND PIN of a runner that may hold the GPU, by the leg's own reader of the file at ``sha`` in a local
    ``checkout``: 0 when it pins a backend or none is asked, ``UNPINNED`` with the refusal, any other status when
    the file could not be read or judged, with why."""
    script = PIN + """pins=$(fleet_leg_read "$1" "$2") || { rc=$?; [ "$rc" -ne 2 ] || exit 0; printf '%s' "$pins"; exit 1; }
shift 2
backend_unpinned "$pins" 1 "$@"
"""
    env = dict(os.environ)
    clear_git_repo_vars(env)
    read = proc.run_tool("bash", ["-c", script, "pin", checkout, sha, *argv], stdin=subprocess.DEVNULL, timeout=timeout,
                         env={**env, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"})
    return read.rc, " ".join(text for text in (read.stdout.strip(), read.stderr.strip()) if text) if read.rc != UNPINNED else read.stdout


def merge_checks(text: str) -> dict[str, str]:
    """The ``merge-check`` command of each need that a ``.github/fleet-leg`` declares (mergecheck.py), by the
    leg's own grammar; none from a file it refuses, whose problem ``disk_policy`` says."""
    if "merge-check" not in text or "\0" in text:
        return {}
    script = PIN + 'pins=$(cat) && pin_grammar "$pins" >&2 || exit 1\nprintf "%s" "$pin_checks"\n'
    read = proc.run_tool("bash", ["-c", script], stdin=text.encode("utf-8", "surrogateescape"), timeout=30)
    return {need: command for need, _, command in (line.partition(" ") for line in read.stdout.split("\n") if line)} if read.rc == 0 else {}


def disk_claims(records: Sequence[dict[str, Any]], host: str, request: str, sent: int = 0) -> str:
    """Ship the listing's count and standing paths in the script, outside ssh's argv limit.
    A standing checkout can also be the worktree of a non-standing request, already charged."""
    runs = [r for r in records if r.get("state") != "concluded"
            and execution.field(r, "request", "execution_host") == host
            and execution.field(r, "request", "kind") == "correctness"
            and execution.field(r, "request", "standing") is not True]
    charged = [p for r in runs if (p := execution.recorded_checkout(r))]
    paths = [path for r in standing_on_host(records, host)
             if r.get("state") in (*DISPATCHED, "suspended") and not r.get("slot_reservation")
             and r.get("request_id") != request and (path := execution.recorded_checkout(r))]
    others = sent + sum(r.get("request_id") != request for r in runs)
    return (f"floor_others={others}\nfloor_standing=({shlex.join(paths)})\n"
            f"floor_charged=({shlex.join(charged if paths else [])})\n")


# THE FREE-SPACE FLOOR: exit 3 with the shortfall clause, 0 with room, 1 for an unreadable disk.
# Lock paths come from WORKTREE's physical keys. Only the worktree owner takes an exclusive lock.
FLOOR_PY = r"""import fcntl, os, shlex, shutil, stat, sys
floor, writes, others, count = map(int, sys.argv[1:5])
where, locks, paths = sys.argv[5], sys.argv[6:6+count], sys.argv[6+count:]
def held(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return True
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)
def room(path):
    while path and not os.path.exists(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path).free
others += sum(map(held, set(locks)))
need = max(floor, writes) + writes * others
try:
    least, path = min((room(path), path) for path in paths)
except OSError:
    sys.exit(1)
if least < need * 2**30:
    why = f"under the floor of {floor} GiB (FLEET_LEG_MIN_FREE_GIB)"
    if writes:
        why = (f"need {need} GiB (floor {floor} GiB, run-writes-gib {writes} GiB, "
               f"{others} other runs on the box)")
    print(f"only {least // 2**20 / 1024:.2f} GiB free on the filesystem of {shlex.quote(path) if writes else path}{where}, {why}")
    sys.exit(3)
"""
FLOOR = f"FLOOR_PY={shlex.quote(FLOOR_PY)}\n" + r"""disk_room() {
  local py="$1" where="$2" path key others="${floor_others:-0}"
  local -a locks charged
  shift 2
  locks=() charged=()
  if [ "${pin_writes:-0}" != 0 ]; then
    for path in ${floor_charged[@]+"${floor_charged[@]}"}; do
      key=$(canon "$path") && charged+=("$key")
    done
    for path in ${floor_standing[@]+"${floor_standing[@]}"}; do
      key=$(canon "$path") || { others=$((others + 1)); continue; }
      for path in ${charged[@]+"${charged[@]}"}; do [ "$key" != "$path" ] || continue 2; done
      [ "$key" = "${wkey:-}" ] || locks+=("$(leg_lock_file "$key")")
    done
  fi
  "$py" -c "$FLOOR_PY" "$min_free" "${pin_writes:-0}" "$others" "${#locks[@]}" "$where" ${locks[@]+"${locks[@]}"} "$@" </dev/null 2>/dev/null
}
# What a failed read leaves unchecked; the other runs' share is not named, since it may be unread too.
unread_floor() {
  if [ "${pin_writes:-0}" = 0 ]; then printf 'the floor of %s GiB (FLEET_LEG_MIN_FREE_GIB) is not checked' "$min_free"
  else printf 'the floor of %s GiB (FLEET_LEG_MIN_FREE_GIB) and the run-writes-gib of %s GiB are not checked' "$min_free" "$pin_writes"
  fi
}
"""


# THE RECEIPT POINTER (#1313, #1411): self-contained stdlib inspector run via scripts/py inside
# FLEET_LEG_RUNS (no single quotes or $ so it embeds verbatim in -c '...' and stays outside
# test_bash_fragments). Exit 0: stdout is raw target bytes + "." (protects trailing newlines);
# exit 3: genuinely absent pointer (ENOENT inside a searchable parent directory); exit 2: stdout is
# the single-line diagnostic for an invalid, unreadable, or unresolvable pointer.
RECEIPT_LINK_PY = r"""import errno, os, shlex, stat, sys
pointer = sys.argv[1] if len(sys.argv) > 1 else ""
def show(path):
    return repr(path) if any(ord(c) < 32 or ord(c) == 127 for c in path) else shlex.quote(path)
def bad(reason):
    sys.stdout.write(reason + "\n")
    sys.exit(2)
if not pointer:
    sys.exit(3)
if "/" in pointer:
    parent = os.path.dirname(pointer) or "/"
    try:
        pst = os.stat(parent)
    except OSError as exc:
        bad(f"receipt pointer directory {show(parent)} is missing or unsearchable ({exc.strerror or exc})")
    if not stat.S_ISDIR(pst.st_mode) or not os.access(parent, os.X_OK):
        bad(f"receipt pointer directory {show(parent)} is missing or unsearchable")
try:
    lst = os.lstat(pointer)
except OSError as exc:
    if exc.errno == errno.ENOENT:
        sys.exit(3)
    bad(f"receipt pointer lookup failed ({exc.strerror or exc})")
if not stat.S_ISLNK(lst.st_mode):
    bad("receipt pointer is not a symlink")
try:
    target = os.readlink(pointer)
except OSError as exc:
    bad(f"receipt pointer is unreadable (readlink failed: {exc.strerror or exc})")
if not target.startswith("/"):
    bad(f"receipt pointer target {show(target)} is malformed (must be an absolute path)")
try:
    st = os.stat(target)
except OSError as exc:
    if exc.errno == errno.ENOTDIR:
        bad(f"receipt pointer target {show(target)} is not a directory")
    bad(f"receipt pointer target {show(target)} is missing or inaccessible (dangling symlink: {exc.strerror or exc})")
if not stat.S_ISDIR(st.st_mode):
    bad(f"receipt pointer target {show(target)} is not a directory")
sys.stdout.buffer.write(os.fsencode(target) + b".")
"""

# THE BASE (see the header). refresh_base <checkout> <remote> <branch or empty> <bound in seconds>
# [<how>]: fetch the base branch into its remote-tracking ref, `refs/remotes/<remote>/<branch>`, the
# branch `--base` names or, with none, the one `refs/remotes/<remote>/HEAD` names in the checkout.
# `execution tip-run` runs it too (tiprun.py, THE BASE), naming the flag a named branch came from
# as <how> (default `--base`). git's own words go to stderr; one line on stdout, `<branch> <how> <old>
# <sha>` (how: that flag or `<remote>/HEAD`; old: the ref's commit before the fetch or `unset`; sha:
# after it, or `-` when the fetch did not land). Exit 0 fetched, 3 no base to fetch (no branch named
# and no `<remote>/HEAD`), 124 the bound reached, else git's failure, after one retry a second later (a
# concurrent fetch of the same ref in this checkout holds its lock for a moment). The leg runs it
# without the worktree lock's descriptor, as the revision's fetch is run.
BASE = r"""refresh_base() {
  local co="$1" remote="$2" base="$3" bound="$4" how="${5:---base}" head old sha=- rc tries=0
  if [ -z "$base" ]; then
    head=$(git -C "$co" symbolic-ref -q "refs/remotes/$remote/HEAD" 2>/dev/null) || return 3
    case "$head" in "refs/remotes/$remote/"?*) base=${head#"refs/remotes/$remote/"} ;; *) return 3 ;; esac
    how="$remote/HEAD"
  fi
  old=$(git -C "$co" rev-parse -q --verify "refs/remotes/$remote/$base^{commit}" 2>/dev/null) || old=unset
  while :; do
    bounded "$bound" env GIT_TERMINAL_PROMPT=0 git -C "$co" fetch -q --no-tags "$remote" "+refs/heads/$base:refs/remotes/$remote/$base" >&2; rc=$?
    [ "$rc" -ne 0 ] && [ "$rc" -ne 124 ] && [ "$tries" -eq 0 ] || break
    tries=1; sleep 1
  done
  [ "$rc" -ne 0 ] || sha=$(git -C "$co" rev-parse -q --verify "refs/remotes/$remote/$base^{commit}" 2>/dev/null) || { sha=-; rc=1; }
  printf '%s %s %s %s\n' "$base" "$how" "$old" "$sha"
  return "$rc"
}
"""

# THE GATE's judge (see the header), shipped in the leg's script, so a box whose skills checkout
# predates it runs it all the same. Args: the verdict file, the box's fleet-worker.sh, the request,
# the commit run_leg bound it to (or empty), its execution host's fleet name, its kind, the
# --worktree as the caller gave it, the read's bound in seconds. It reads `execution list` (stdout
# only, its stderr apart; in the command group, killed with it; no descriptor of the
# leg's passed on) and writes ONE line to the verdict file: `go`, `changed <why>`, `held <why>` or
# `unread <why>`; exit 0 on go, 3 otherwise. Its readings of the binding, the dispatched states and a
# box's measurements are registry.bound_commit's, DISPATCHED and slot.measurement_records',
# restated (a box's own package may be older), and test_fleetworker_leg holds them to those.
GATE_PY = r"""import json, os, re, signal, subprocess, sys
verdict, fw, request, want, host, kind, worktree, timeout = sys.argv[1:9]
DISPATCHED = """ + repr(DISPATCHED) + r"""
OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
def obj(value):
    return value if isinstance(value, dict) else {}
def bound(record):
    request = record.get("request")
    request = request if isinstance(request, dict) else None
    if request is not None and request.get("standing") is True:
        return None
    resolved = record.get("resolved_revision")
    if isinstance(resolved, str) and OBJECT_ID.fullmatch(resolved):
        return resolved
    if request is None:
        return None
    for value in (record.get("rebound_revision"), request.get("requested_revision")):
        if isinstance(value, str) and OBJECT_ID.fullmatch(value):
            return value
    return None
try:  # THE HOLDER'S FACTS (registry.py, ludics#1698), where the box's checkout has them
    from ludics.fleetworker.registry import holder_facts
except Exception:
    holder_facts = None
def facts(records):
    try:
        return "".join(f"; {holder_facts(r)}" for r in records) if holder_facts else ""
    except Exception:
        return ""
def measurements(records, box):
    return [r for r in records if isinstance(r, dict) and r.get("state") != "concluded"
            and obj(r.get("request")).get("execution_host") == box
            and obj(r.get("request")).get("kind") == "measurement"]
def judge(records):
    if not isinstance(records, list):
        return "unread", "the registry listing is not a list of records"
    record = next((r for r in records if isinstance(r, dict) and r.get("request_id") == request), None)
    if record is None:
        return "changed", "its record is gone from the registry"
    req, state = obj(record.get("request")), record.get("state")
    if state not in DISPATCHED and state != "suspended":
        return "changed", f"its record is {state}, no longer dispatched ({', '.join(DISPATCHED)})"
    if req.get("execution_host") != host:
        return "changed", f"it is now reserved on {req.get('execution_host')}, not {host}"
    if (req.get("kind") or "") != kind:
        return "changed", f"it is now a {req.get('kind') or 'kindless'} request, not {kind or 'kindless'}"
    checkout = record.get("checkout")
    if isinstance(checkout, str) and checkout.rstrip("/") != worktree.rstrip("/"):
        return "changed", f"its recorded checkout is now {checkout}, not --worktree {worktree}"
    now = bound(record) or ""
    if now != want:
        return "changed", (f"it was rebound to {now}, not {want or 'no commit'}: run the leg with --rev {now}" if now
                           else f"it is now bound to no commit, not {want}")
    if kind != "measurement":
        if state == "suspended":
            by = [r for r in records if isinstance(r, dict) and r.get("request_id") == record.get("suspended_by")]
            return "held", f"it is suspended by measurement window {record.get('suspended_by')}{facts(by)}"
        held = measurements(records, host)
        if held:
            return "held", f"measurement {', '.join(str(r.get('request_id')) for r in held)} is outstanding on {host}{facts(held)}"
    if state not in DISPATCHED:
        return "changed", f"its record is {state}, not dispatched"
    return "go", ""
def tree(root):
    # The reader and every process under it, from one ``ps`` listing (Linux, macOS, WSL).
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return [root]
    kids = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, todo = [], [root]
    while todo:
        pid = todo.pop()
        found.append(pid)
        todo.extend(kids.get(pid, []))
    return found
def read():
    # In the judge's own process group (no session of its own), so the slot's or hold's kill of its
    # command's group, a stop's included, ends the read with the judge; at the bound the judge kills
    # the reader's whole tree (its transport included) itself, since a wrapper with no deadline
    # reaps no group of a command that ended.
    try:
        child = subprocess.Popen([fw, "execution", "list"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
    except OSError as exc:
        return None, f"cannot run {fw}: {exc.strerror}"
    try:
        out, err = child.communicate(timeout=int(timeout))
    except subprocess.TimeoutExpired:
        for pid in tree(child.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        child.wait()
        return None, f"execution list did not answer in {timeout}s (FLEET_FETCH_TIMEOUT)"
    if child.returncode != 0:
        last = [line for line in err.decode("utf-8", "replace").splitlines() if line.strip()]
        return None, f"execution list exit {child.returncode}" + (f": {last[-1][:200]}" if last else "")
    try:
        return json.loads(out), ""
    except ValueError:
        return None, "the registry listing is not JSON"
# A correctness wrapper runs this same file as its slot entry point. The check
# and the scheduler run serially, so the gate cannot start while a probe yields.
def slot_entry(poll, args):
    import inspect, tempfile, time
    from ludics import cli
    from ludics.fleetworker import group, slot
    from ludics.fleetworker.config import load_config, pin_refusal

    class Stopped(Exception):
        pass

    def probe(left, bound=None):
        nonlocal next_poll
        if left and time.monotonic() < next_poll:
            return []
        # Leave the queue record time to refresh before it goes stale.
        # ``bound``: an admission read that is made again gets what is left of THE LOOKUP RETRY (slot.py).
        budget = min(int(timeout), bound or int(timeout)) if left is None else min(int(timeout), left or slot.WINDOW_OPEN_CHECK, slot.QUEUE_STALE / 2)
        if budget <= 0:
            return []
        # group.run forwards all inheritable descriptors and merges the two
        # streams with output=. Give only stdout a private anonymous file.
        with tempfile.TemporaryFile() as listing:
            sys.stdout.flush()
            output = os.dup(1)
            saved = []
            try:
                for lock in (9, 7, 6):
                    try:
                        if os.get_inheritable(lock):
                            os.set_inheritable(lock, False)
                            saved.append(lock)
                    except OSError:
                        pass
                os.dup2(listing.fileno(), 1)
                outcome = group.run([fw, "execution", "list"], budget, "leg registry probe", lambda line: None, grace=1)
            finally:
                os.dup2(output, 1)
                os.close(output)
                for lock in saved:
                    os.set_inheritable(lock, True)
            next_poll = time.monotonic() + poll
            if isinstance(outcome, group.Interrupted):
                raise Stopped(outcome.signum)
            records = None
            if isinstance(outcome, group.Exited) and outcome.code == 0:
                listing.seek(0)
                try:
                    records = json.load(listing)
                except ValueError:
                    pass
            if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
                if left is not None:
                    return []
                unread = "EXECUTION LEG REFUSED: cannot read the registry at slot admission"
                unreached = isinstance(outcome, group.Exited) and outcome.code == 4
                if not hasattr(slot, "past_lookup"):  # an older slot, which cannot ask again
                    raise cli.Exit(4 if unreached else 1, unread)
                from ludics.fleetworker.execution import LOOKUP_FAILED
                listing.seek(0)
                failed = unreached and any(line.startswith(LOOKUP_FAILED.encode() + b" ") for line in listing)
                return slot.Unread(4 if unreached else 1, (unread,), "the leg's probe read no registry",
                                   retry_for=min(slot.LOOKUP_WAIT, int(timeout)) if failed else 0)
        word, why = judge(records)
        if word != "go":
            publish(word, why)
            raise cli.Exit(3)
        return records

    def older_slot(cfg, flags):
        # Before the leg hook (including f1e92f30), queued_ahead runs before
        # each flock pass. Keep the box's scheduler, including its slot order.
        if not all(callable(getattr(slot, name, None)) for name in
                   ("take_slot", "queued_ahead", "WaitingRecord", "read_registry")):
            raise cli.Exit(1, "EXECUTION LEG REFUSED: refresh the box's slot implementation")
        take, ahead, waiting = slot.take_slot, slot.queued_ahead, slot.WaitingRecord
        def queued(box, directory, cap, tokens, cpu, wait, *rest, **kwargs):
            deadline = time.monotonic() + wait
            live = None
            def track(*a, **kw):
                nonlocal live
                live = waiting(*a, **kw)
                return live
            def check(directory, mine):
                if live is not None:
                    if (left := deadline - time.monotonic()) > 0:
                        probe(left)
                    if time.monotonic() >= deadline:
                        probe(0)
                        raise cli.Exit(1, f"EXECUTION SLOT REFUSED {box}: slot wait elapsed after {wait}s")
                return ahead(directory, mine)
            slot.WaitingRecord, slot.queued_ahead = track, check
            try:
                return take(box, directory, cap, tokens, cpu, wait, *rest, **kwargs)
            finally:
                if live is not None:
                    live.done()
        slot.take_slot = queued
        slot.read_registry = lambda *a, **kw: probe(None)
        return slot.cmd_slot(cfg, flags)

    def dispatch(argv):
        cfg = load_config(argv[0], os.environ)
        refusal = pin_refusal(cfg)
        if refusal:
            raise cli.Exit(1, refusal)
        if argv[1:3] != ["execution", "slot"]:
            raise cli.Exit(2, "expected execution slot")
        try:
            if "leg_read" in inspect.signature(slot.cmd_slot).parameters:
                return slot.cmd_slot(cfg, argv[3:], leg_read=probe)
            return older_slot(cfg, argv[3:])
        except Stopped as stop:
            group.die_of(stop.args[0])

    next_poll = 0
    sys.argv[1:] = args
    return cli.main("fleet-worker.sh", dispatch)

def publish(word, why):
    with open(verdict, "w", encoding="utf-8") as file:
        file.write(f"{word} {why}".rstrip() + "\n")

if len(sys.argv) > 9:
    sys.exit(slot_entry(float(sys.argv[9]), sys.argv[10:]))
records, why = read()
word, why = judge(records) if records is not None else ("unread", why)
publish(word, why)
sys.exit(0 if word == "go" else 3)
"""
# THE GATE's wrapper command: the judge, then, on go only, the file of lines it is given (the main
# run's `observed_sha=` line, said only once the gate let the run go) on stderr, and the command
# after its `--`, exec'd (so the slot or hold still holds it, and the worktree's lock with it). Files
# beside the leg's scratch files, so the slot's "held for" line names them rather than quoting them
# (a quoted `observed_sha=` there would be read as the leg's own). Args (farargs.py): scripts/py, the judge's
# file, the judge's eight args under the leg's own names for them, the lines' file (or empty), then the command.
GATE_ARGS = NamedArgs("leg-gate", "py prog gated fw request want host rkind wgiven fetch_timeout observed", rest=True)
GATE_SH = NAMED_ARGS + GATE_ARGS.take + r"""( exec 9>&- 7<&- 6<&-; exec "$py" "$prog" "$gated" "$fw" "$request" "$want" "$host" "$rkind" "$wgiven" "$fetch_timeout" ) </dev/null || exit 3
[ -z "$observed" ] || cat "$observed" >&2
exec "$@"
"""
GATE = f"GATE_PY={shlex.quote(GATE_PY)}\nGATE_SH={shlex.quote(GATE_SH)}\n"

# The monitor leads the nested slot's group. Even its abrupt death makes the slot reap
# the runner before rollback. The private pipe carries ordinary statuses (including 1)
# separately from failure of the monitor itself. Borrow unused stdin for the original stdout
# because even low-numbered descriptors above 2 can be inherited slot locks.
DISK_WATCH_PY = r"""import os, shlex, subprocess, sys
from ludics.cli import restore_caller_environment
restore_caller_environment(os.environ)
box, tag, checkout, worktree, scratch = sys.argv[1:6]
runner = subprocess.Popen(sys.argv[6:], stdin=subprocess.DEVNULL, stdout=0, close_fds=False)
while True:
    try:
        runner.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    for path in (worktree, checkout, scratch):
        try:
            free = os.statvfs(path).f_bavail
        except OSError:
            continue
        if free <= 0:
            state = "ending runner" if runner.returncode is None else f"runner exit {runner.returncode}"
            print(f"EXECUTION LEG {box}: DISK FULL during {tag} run: no blocks available on "
                  f"the filesystem of {shlex.quote(path)} ({state})", file=sys.stderr, flush=True)
            sys.exit(1)
    if runner.returncode is not None:
        print(runner.returncode if runner.returncode >= 0 else 128 - runner.returncode)
        break
"""

# The runs script's arguments: the leg's own values under its own names, but for its words' counted list
# (``nnest`` nested-slot flags, then the runner's argv).
RUNS_ARGS = NamedArgs("leg-runs", "py co wt patch results box fw head report fail owed request run_record receipt_link nnest", rest=True)
# The far side, after the prelude. Args (farargs.py): checkout, worktree, remote, rev, want (the assigned commit or
# empty), pname the patch's name (in $STATE/leg-control, or empty), request id, the fetch's bound in seconds
# (FLEET_FETCH_TIMEOUT), the status token (see the header), fname the shipped --file's name (in
# $STATE/leg-files, or empty), no_config the --reads-no-config declaration (0|1), the free-space floor in GiB
# (FLEET_LEG_MIN_FREE_GIB, 0 for none), the --base branch (or empty), lock_wait THE WORKTREE WAIT's bound in
# seconds (0: refuse a held worktree at once), THE GATE's inputs (rkind the record's kind; its host's fleet
# name; wgiven the --worktree as the caller gave it), the queue poll, retry eligibility, and the counts of the two
# lists that lead the other words: nwrap words of the wrapper (fleet-worker.sh's own verb and flags, ending before its
# `--`), then nnest of each run's nested-slot flags, then the runner's argv.
LEG_ARGS = NamedArgs("leg", "co wt remote rev want pname request fetch_timeout token fname no_config min_free base lock_wait"
                            " rkind host wgiven poll can_yield nwrap nnest", rest=True)
LEG = execution.WHOLE_STATUS + NOT_HOME + PIN + SWEEP + WORKTREE_ADD + WORKTREE + FLOOR + BASE + GATE + f"short_bound={SHORT_BOUND} grace_default={graces.DEFAULT}\n" + LEG_ARGS.take + r"""co=$(expand_tilde "$co") wt=$(expand_tilde "$wt")
# THE STOP's pid line came first, in the stub (``ack_stub``): this body is sent only once it was read.
# No trailing `/`: `[ -L "$wt/" ]` follows the link and reads the directory behind it.
wt=${wt%"${wt##*[!/]}"}; wt=${wt:-/}
# A nested leg must never tag a runner with its enclosing leg's identity.
unset FLEET_LEG_RUN_RECORD FLEET_LEG_RECEIPT_LINK FLEET_LEG_RECEIPT_DIR
fw="$SKILLS_REPO/issue-wave/scripts/fleet-worker.sh"
wrap=("$fw")
while [ "$nwrap" -gt 0 ]; do wrap+=("$1"); shift; nwrap=$((nwrap - 1)); done
nest=()
while [ "$nnest" -gt 0 ]; do nest+=("$1"); shift; nnest=$((nnest - 1)); done
patch=""; [ -z "$pname" ] || patch="$STATE/leg-control/$pname"
lfile=""; [ -z "$fname" ] || lfile="$STATE/leg-files/$fname"
ref="refs/fleet-leg/$$"; ran=""; results=""; planned=""; run_state=""; run_record=""; receipt_link=""; gated=""
say() { printf 'EXECUTION LEG %s: %s\n' "$BOX" "$*" >&2; }
# What the leg's line says of a worktree that dirt let pass: `clean`, or `UNREAD (<why>)` where git's
# read is not silent. Git exits 0 with a warning, which dirt drops, when it cannot open a directory,
# whose paths it then does not list (ludics#2028). It refuses nothing.
tree_state() {
  local said rc=0
  said=$(git -C "$1" status --porcelain --untracked-files=all --ignore-submodules=none 2>&1) || rc=$?
  if [ "$rc" = 0 ] && [ -z "$said" ]; then printf 'clean'; return; fi
  printf 'UNREAD (git exit %s: %s)' "$rc" "$(printf '%s\n' "$said" | head -n 1 | LC_ALL=C tr -d '\000-\037\177')"
}
# What a run left in $wt, by one whole_status: $left the paths git lists, $unread empty or `UNREAD
# (<why>)`, the paths then not all; its exit status is whole_status's.
left_after() {
  local rc=0 nl=$'\n'
  unread=""
  left=$(whole_status -C "$wt" status --porcelain --untracked-files=all --ignore-submodules=none 2>&1) || rc=$?
  [ "$rc" != 0 ] || return 0
  unread="UNREAD (${left##*"$nl"})"  # whole_status's own line comes last
  case "$left" in *"$nl"*) left=${left%"$nl"*} ;; *) left="" ;; esac
  return "$rc"
}
# THE DIRTY WORKTREE (see the header). unfit <the words for changed paths>: 0 when no leg may run in $wt as
# it stands, $wrong saying what is wrong with it; tree_state's reading, so a warning of git's counts.
unfit() {
  local dirty rc=0
  dirty=$(dirt "$wt") || rc=$?
  if [ "$rc" != 0 ]; then wrong="has a status git cannot read (exit $rc)"
  elif [ -n "$dirty" ]; then wrong="$1 ($(listed "$dirty"))"
  else
    wrong=$(tree_state "$wt")
    [ "$wrong" != clean ] || return 1
    wrong="cannot be read whole: $wrong"
  fi
  return 0
}
# set_aside: 0 once $wt, which is $wrong, is moved away; else 1, $wt as it was and $stays saying why.
set_aside() {
  local k=1 said to="${wkey%/*}/$aside_prefix${wkey##*/}"
  if [ "$wkey" != "$(canon "${wt%/*}/")/${wt##*/}" ]; then stays="it is a symlink, or not named by its own name"; return 1; fi
  if [ ! -f "$(gitdir "$wt")/$leg_mark" ]; then stays="no leg's mark is on it"; return 1; fi
  if on_branch "$wt"; then stays="a branch is checked out there"; return 1; fi
  # Between legs only: a process of the same user that puts something there after this look is out of scope.
  while [ -e "$to.$k" ] || [ -L "$to.$k" ]; do k=$((k + 1)); done
  to="$to.$k"
  if said=$(git -C "$co" worktree move "$wt" "$to" 2>&1 </dev/null); then
    say "--worktree $wt $wrong: set aside whole as $to, which farside-close clears with it; this leg makes a fresh one"
    printf '%s\n' "$wkey" >"$(gitdir "$to")/$aside_mark" || say "NOTE: cannot mark $to, so farside-close will keep it"
    return 0
  fi
  stays="git worktree move: $(printf '%s\n' "$said" | head -n 1)"
  return 1
}
listed() { printf '%s path(s): %s' "$(printf '%s\n' "$1" | grep -c '')" "$(printf '%s\n' "$1" | head -n 3 | tr '\n' ';')"; }
cleanup() {
  [ -z "$patch" ] || rm -f "$patch"
  [ -z "$lfile" ] || rm -f "$lfile"
  [ -z "$planned" ] || rm -f "$planned"
  [ -z "$run_record" ] || rm -f "$run_record"
  if [ -n "$receipt_link" ]; then
    if [ ! -L "$receipt_link" ] && [ -d "$receipt_link" ]; then
      rmdir "$receipt_link" 2>/dev/null
    else
      rm -f "$receipt_link"
    fi
  fi
  if [ -n "$run_state" ] && ! rmdir "$run_state" 2>/dev/null; then
    printf 'EXECUTION LEG %s: WARNING: could not remove run file directory %q\n' "$BOX" "$run_state" >&2
  fi
  [ -z "$results" ] || rm -f "$results" "$results.sh" "$results.report" "$results.fail" "$results.fail.shown"
  [ -z "$gated" ] || rm -f "$gated" "$gated.py" "$gated.sh" "$gated.say"
  git -C "$co" update-ref -d "$ref" >/dev/null 2>&1
  return 0
}
refuse() { printf 'EXECUTION LEG REFUSED %s: %s\n' "$BOX" "$*" >&2; cleanup; exit 1; }
finish() { cleanup; printf 'execution-leg %s: exit: %s%s\n' "$token" "$1" "$ran"; exit "$1"; }
[ -x "$fw" ] || refuse "no executable fleet-worker.sh at $fw (the skills checkout on $BOX; run fleet-worker.sh refresh $BOX)"
cdir=$(common "$co"); [ -n "$cdir" ] || refuse "--checkout $co is not a git checkout on $BOX$(not_home "$co")"
# One leg at a time in a worktree, from the status check through the control's revert: a second
# leg moving it would make the first test another commit than the observed_sha it reports. The lock
# (WORKTREE) is taken on descriptor 9 of this shell, which every process started from here inherits
# -- the slot or hold wrapper included, which stays the parent of the runner's group for as long as
# any of it runs -- so this shell dying while the runner runs on (a dropped connection) does not free
# the worktree.
wkey=$(canon "$wt") || refuse "cannot resolve --worktree $wt on $BOX$(not_home "$wt")"
case "$(printf '%s/' "$wkey" | LC_ALL=C tr '[:upper:]' '[:lower:]')" in
  */"$aside_prefix"*) refuse "--worktree $wt is at or under a ${aside_prefix}*, a worktree a leg set aside; name another path" ;;
esac
# An explicit site floor can be checked before fetching the project config.
pin_writes=""
check_floor() {
if [ "$min_free" != 0 ] || [ "${pin_writes:-0}" != 0 ]; then
  room=$(disk_room "$SKILLS_REPO/scripts/py" "" "$co" "$wkey"); frc=$?
  [ "$frc" -ne 3 ] || refuse "${room}; nothing ran: free space there first (fleet-worker.sh farside-close <wave> removes a closed wave's far-side worktrees), or lower the knob for a run that fits"
  [ "$frc" -eq 0 ] || say "NOTE: cannot read the free space of $co or $wt (exit $frc), so $(unread_floor); the leg goes on"
fi
}
[ -z "$min_free" ] || check_floor
# THE SWEEP (see the header): this leg's own staged files claimed, on descriptors every process
# started from here inherits, as the worktree's lock is; then what earlier legs left is removed.
# Claimed before the worktree's lock, which THE WORKTREE WAIT may wait an hour for: a file waiting
# unclaimed past STAGED_GRACE would be another leg's to sweep.
own=()
if [ -n "$patch" ]; then exec 7<"$patch" || refuse "the control patch did not arrive at $patch"; own+=(7 "$patch"); fi
if [ -n "$lfile" ]; then exec 6<"$lfile" || refuse "the --file did not arrive at $lfile"; own+=(6 "$lfile"); fi
swept=$(sweep_staged "$co" ${own[@]+"${own[@]}"}); src=$?
[ "$src" -ne 3 ] || refuse "this leg's staged files were swept as stale before it claimed them (they waited over ${STAGED_GRACE}s for the leg to start); nothing ran"
[ "$src" -eq 0 ] || refuse "cannot claim this leg's staged files or sweep stale ones ($SKILLS_REPO/scripts/py exit $src, above); nothing ran"
[ -z "$swept" ] || say "swept what earlier legs left (ludics#715): $(printf '%s' "$swept" | tr '\n' ' ')"
mkdir -p "$STATE/leg-locks" || refuse "cannot create $STATE/leg-locks on $BOX"
wlock=$(leg_lock_file "$wkey")
exec 9>>"$wlock" || refuse "cannot open the worktree lock $wlock on $BOX"
# THE WORKTREE WAIT (see the header): held, the leg waits for it up to its bound, as a batch waits
# for a slot; a worktree gone once it is taken after waiting refuses.
leg_flock "$lock_wait" "EXECUTION LEG $BOX: --worktree $wt: another leg is using it (lock $wlock); waiting up to ${lock_wait}s for it" "$$"; lrc=$?
if [ "$lrc" -eq 3 ] && [ "$lock_wait" -gt 0 ]; then
  refuse "--worktree $wt: another leg is using it (lock $wlock), still after ${lock_wait}s; wait for it, or name another worktree"
fi
[ "$lrc" -ne 3 ] || refuse "--worktree $wt: another leg is using it (lock $wlock); wait for it, or name another worktree"
[ "$lrc" -eq 0 ] || [ "$lrc" -eq 10 ] || refuse "cannot lock --worktree $wt ($SKILLS_REPO/scripts/py exit $lrc, above)"
if [ "$lrc" -eq 10 ]; then
  if [ ! -e "$wt" ] && [ ! -L "$wt" ]; then
    refuse "--worktree $wt is gone, though the leg ahead of this one held its lock: a close-out (farside-close) removed it, or the leg ahead never made it; nothing ran, and a leg that waited makes no worktree: run the leg again if its wave is still open"
  fi
  say "--worktree $wt: the other leg is done; this leg takes it"
fi
# The commit, into a private ref of the checkout (never FETCH_HEAD: see the module header).
case "$rev" in *[!0-9a-f]*) sha_like=0 ;; *) case ${#rev} in 40|64) sha_like=1 ;; *) sha_like=0 ;; esac ;; esac
if [ "$sha_like" = 1 ] && git -C "$co" cat-file -e "$rev^{commit}" 2>/dev/null; then
  sha=$rev how="already in $co"
else
  # A branch is named as one (refs/heads/...): an unqualified source would take a tag of the same
  # name first. A SHA is fetched as itself.
  src=$rev; [ "$sha_like" = 1 ] || src="refs/heads/$rev"
  # Without the worktree lock's descriptor: a transport process the bound outlives (a stalled
  # upload-pack's child) must not hold the worktree for the next leg.
  # (A subshell's `exec 9>&-`, not a redirection on the call, which bash keeps a saved copy of.)
  ( exec 9>&-; bounded "$fetch_timeout" env GIT_TERMINAL_PROMPT=0 git -C "$co" fetch -q --no-tags "$remote" "+$src:$ref" >&2 ); frc=$?
  [ "$frc" -ne 124 ] || refuse "git fetch $remote $rev in $co did not finish in ${fetch_timeout}s (FLEET_FETCH_TIMEOUT)"
  [ "$frc" -eq 0 ] || refuse "git fetch $remote $rev in $co failed (above): no such branch or commit on $remote, or $remote is unreachable from $BOX"
  sha=$(git -C "$co" rev-parse --verify -q "$ref^{commit}") || refuse "$rev fetched from $remote is not a commit"
  [ "$sha_like" = 0 ] || [ "$sha" = "$rev" ] || refuse "fetching $rev from $remote gave $sha"
  how="fetched from $remote"
fi
[ -z "$want" ] || [ "$sha" = "$want" ] ||
  refuse "$rev is $sha, but request $request was assigned $want: run --rev $want (a rebase since? its coordinator can rebind $request to the new head: execution rebind, ludics#829)"
# THE BASE (see the header): the branch the project's reach diffs against, fetched into its
# remote-tracking ref, so the runner in the worktree reads <remote>/<branch> as the remote has it now.
binfo=$( exec 9>&-; refresh_base "$co" "$remote" "$base" "$fetch_timeout" ); brc=$?
read -r bname bhow bold bsha <<<"$binfo"
case $brc in
  0) say "base $remote/$bname at $bsha ($bhow), fetched from $remote before the run; was $bold" ;;
  3) say "WARNING: no base fetched: $co has no $remote/HEAD and the leg names no --base, so a runner that diffs against a branch of $remote reads it as $co last fetched it; name the project's base with --base <branch>" ;;
  124) refuse "git fetch $remote $bname (the base, $bhow) in $co did not finish in ${fetch_timeout}s (FLEET_FETCH_TIMEOUT); a runner diffing against $remote/$bname would read it stale (ludics#1042), so nothing ran" ;;
  *) refuse "git fetch $remote $bname (the base, $bhow) in $co failed (above), retried once: no such branch on $remote, or $remote is unreachable from $BOX; a runner diffing against $remote/$bname would read it stale (ludics#1042), so nothing ran" ;;
esac
# THE BACKEND PIN (see the header): the project's rule at this commit, before the worktree moves.
pins=$(fleet_leg_read "$co" "$sha"); prc=$?
[ "$prc" -ne 1 ] || refuse "$pins; nothing ran"
pin_plan="" pin_report="" pin_owed="" pin_floor="" pin_writes="" pin_fail="" pin_grace=""
if [ "$prc" -eq 0 ]; then
  case " ${nest[*]} " in *" --cpu "*) gpu=0 ;; *) gpu=1 ;; esac
  # --reads-no-config: the caller declares a runner that reads none of the project's configuration, so no
  # pin is asked of it; the file is still read, and a line this version cannot read still refuses.
  [ "$no_config" != 1 ] || gpu=0
  why=$(backend_pin "$pins" "$gpu" "$@") || refuse "$why (.github/fleet-leg at $sha); nothing ran"
  pin_grammar "$pins"
  [ "$no_config" != 1 ] || say "--reads-no-config: the runner is declared to read none of the project's configuration, so no backend pin was asked of it (.github/fleet-leg at $sha); its result is no backend's evidence"
fi
# THE LEG'S CHECK (graces.py): the input the leg settled, `<source>:<figure>`, against this commit's own line.
grace=${grace_settled:-$grace_default}
if [ -n "$pin_grace" ] && [ "${grace%%:*}" != given ]; then
  if [ "$((10#$pin_grace))" -ne "${grace#*:}" ]; then
    from="the default, no stop-grace having been found where it was started"
    [ "${grace%%:*}" = default ] || from="the stop-grace of the checkout it was started in"
    refuse "$sha states stop-grace $pin_grace (.github/fleet-leg), and this leg's graces were settled on ${grace#*:} s ($from): start the leg, and any bg-run.sh around it, from a checkout at that commit, or give FLEET_RUNNER_GRACE=$((10#$pin_grace)); nothing ran"
  fi
  grace=line:${grace#*:}
fi
FLEET_FORWARD+=("FLEET_GRACE_SETTLED=$grace")
[ "${grace%%:*}" = default ] || FLEET_FORWARD+=("FLEET_RUNNER_GRACE=${grace#*:}")
# With no site override, select the project floor (or default) only after parsing the config.
if [ -z "$min_free" ]; then
  min_free=${pin_floor:-20}
  check_floor
elif [ "$min_free" != 0 ] && [ "${pin_writes:-0}" != 0 ]; then
  check_floor
fi
# The worktree: a linked worktree of the checkout, made or moved to the commit, never overwritten.
if [ -e "$wt" ] || [ -L "$wt" ]; then
  [ -d "$wt" ] || refuse "--worktree $wt exists and is not a directory"
  [ "$(common "$wt")" = "$cdir" ] || refuse "--worktree $wt exists but is not a worktree of $co; name a new path, or a worktree of that checkout"
  top=$(cd "$wt" && git rev-parse --show-toplevel 2>/dev/null)
  [ -n "$top" ] && [ "$(cd "$top" && pwd -P)" = "$(cd "$wt" && pwd -P)" ] || refuse "--worktree $wt is inside a worktree, not its top"
  [ "$(gitdir "$wt")" != "$cdir" ] || refuse "--worktree $wt is the repository's main checkout; a leg moves only a linked worktree"
  [ "$(cd "$wt" && pwd -P)" != "$(cd "$co" && pwd -P)" ] || refuse "--worktree $wt is --checkout $co itself; a leg moves only another worktree"
  if unfit "has uncommitted changes"; then
    set_aside || refuse "--worktree $wt $wrong, and a leg never overwrites it or runs in it so: clean it, or name another worktree (not set aside: $stays)"
  else
    git -C "$wt" checkout -q --detach "$sha" </dev/null >&2 || refuse "git checkout --detach $sha in $wt failed (above)"
    made=refreshed
    # Only a mark already there is moved on: a checkout gives a worktree no leg made none.
    mark="$(gitdir "$wt")/$leg_mark"
    [ ! -f "$mark" ] || printf '%s\n' "$sha" >"$mark" || say "NOTE: cannot write $mark"
    if unfit "is not clean at $sha"; then
      set_aside || refuse "--worktree $wt $wrong: a submodule that does not follow the checkout, or a file it left; a leg updates no submodule (not set aside: $stays)"
    fi
  fi
fi
if [ ! -e "$wt" ] && [ ! -L "$wt" ]; then
  git -C "$co" worktree prune >/dev/null 2>&1
  worktree_add "$co" "$wt" "$sha" || refuse "git worktree add --detach $wt $sha in $co failed (above)$(not_home "$wt")"
  made=created
  mark="$(gitdir "$wt")/$leg_mark"
  printf '%s\n' "$sha" >"$mark" || say "NOTE: cannot write $mark, so a later leg refuses this worktree if a run leaves it dirty"
fi
head=$(git -C "$wt" rev-parse --verify -q 'HEAD^{commit}') || refuse "cannot read HEAD of $wt"
[ "$head" = "$sha" ] || refuse "HEAD of $wt is $head after checking out $sha"
# Clean at the commit, submodules included: a submodule the checkout moved past is refused, never
# updated, since the runner would test its old commit under this one's observed_sha.
dirty=$(dirt "$wt") || refuse "cannot read the status of $wt"
[ -z "$dirty" ] || refuse "$wt is not clean at $sha ($(printf '%s\n' "$dirty" | head -n 3 | tr '\n' ';')): a submodule that does not follow the checkout, or a file it left; a leg updates no submodule"
git -C "$co" update-ref -d "$ref" >/dev/null 2>&1
if [ -n "$patch" ]; then
  [ -f "$patch" ] || refuse "the control patch did not arrive at $patch"
  git -C "$wt" apply --check "$patch" >&2 || refuse "the control patch does not apply to $sha in $wt (above)"
fi
# THE FILE (see the header): each runner word that is exactly {file} becomes the shipped copy's path.
if [ -n "$lfile" ]; then
  [ -f "$lfile" ] || refuse "the --file did not arrive at $lfile"
  words=()
  for a in "$@"; do if [ "$a" = '{file}' ]; then words+=("$lfile"); else words+=("$a"); fi; done
  set -- "${words[@]}"
fi
[ -z "$lfile" ] || say "--file shipped as $lfile, the runner's {file}"
# THE SLOT PLAN (see the header): a correctness leg that names neither --cpu nor --gpu, in a project
# whose .github/fleet-leg names a slot-plan, asks it whether the runs hold the GPU. The plan runs
# here, in the worktree at the commit, under a slot of its own taken --cpu --short with the leg's slot
# flags; only its exit 0 with `cpu` as its last stdout line makes the runs --cpu.
# Anything else leaves the leg's slot as given (it may hold the GPU: the fail-closed default), said.
# THE GATE (see the header): each wrapper below runs GATE_SH before its command, so the registry is
# read after the wrapper's own wait, even if its admission read allowed the leg.
gated=$(mktemp "${TMPDIR:-/tmp}/fleet-leg-gate.XXXXXX") || refuse "cannot create a scratch file on $BOX"
{ printf '%s' "$GATE_PY" >"$gated.py" && printf '%s' "$GATE_SH" >"$gated.sh"; } ||
  refuse "cannot write a scratch file on $BOX"
gate=(bash "$gated.sh" py="$SKILLS_REPO/scripts/py" prog="$gated.py" gated="$gated" fw="$fw" request="$request" want="$want"
  host="$host" rkind="$rkind" wgiven="$wgiven" fetch_timeout="$fetch_timeout")
entry=()
if [ "${wrap[2]}" = slot ]; then
  entry=("$SKILLS_REPO/scripts/py" "$gated.py" "$gated" "$fw" "$request" "$want" "$host" "$rkind" "$wgiven" "$fetch_timeout" "$poll")
fi
# Only a positive gate verdict permits the plan. A wrapper that did not
# reach the gate preserves its own refusal unless its probe saw a window.
gate_after() {
  local what="$1" verdict word why
  verdict=$(cat "$gated" 2>/dev/null)
  : >"$gated"
  [ -n "$verdict" ] || return 3
  word=${verdict%% *} why=${verdict#"$word"}; why=${why# }
  case "$word" in
    go) return 0 ;;
    held)
      [ "$can_yield" = 1 ] || refuse "$request cannot run before $what: $why; nothing ran: run the leg again once that concludes"
      say "$request yielding before $what: $why; nothing ran"
      cleanup
      exec 9>&-
      [ -z "$stop_asked" ] || exit 1
      printf 'execution-leg %s: held: %s\n' "$token" "$head"
      exit 3 ;;
    changed) refuse "$request changed before $what: $why; nothing ran" ;;
    *) refuse "cannot re-read $request's record before $what: ${why:-no verdict}; nothing ran" ;;
  esac
}
if [ -n "$pin_plan" ] && [ "${wrap[2]}" = slot ] && case " ${nest[*]} " in *" --cpu "*|*" --gpu "*) false ;; *) true ;; esac; then
  planned=$(mktemp "${TMPDIR:-/tmp}/fleet-leg-plan.XXXXXX") || refuse "cannot create a scratch file on $BOX"
  stop_asked=""
  trap 'stop_asked=1' TERM INT HUP
  if [ -f "$wt/$pin_plan" ] && [ -x "$wt/$pin_plan" ]; then
    # In this shell, not a subshell: the wrapper must be its child, which THE STOP ends.
    here=$PWD
    # --short refuses a larger --deadline, and each run's default is a day.
    plan_bound=${nest[1]}
    [ "$plan_bound" -le "$short_bound" ] 2>/dev/null || plan_bound=$short_bound
    cd "$wt" || refuse "cannot enter $wt for the slot plan"
    # No runner starts in this slot, so its batch line has no mark to find (batchlog.py, LEG_ENV and NO_MARKS).
    FLEET_SLOT_LEG="$request"$'\n'"$#"$'\n'/dev/null$'\n'"$wt" \
      fleet_worker ${entry[@]+"${entry[@]}"} "${wrap[@]}" --cpu --short --deadline "$plan_bound" -- "${gate[@]}" observed= -- "./$pin_plan" "$@" </dev/null >"$planned"; plrc=$?
    cd "$here" || cd / || refuse "cannot leave $wt after the slot plan"
    # Only the plan's gate's go lets the leg go on: a plan's slot that refused before its gate (a
    # window at its admission, say) or a gate that left no verdict refuses the leg, whatever the
    # main slot's admission would say later.
    if [ -z "$stop_asked" ]; then
      gate_after "the slot plan" || refuse "the slot plan's slot never let its gate pass (exit $plrc, above); nothing ran"
    fi
  else
    printf 'no executable %s in %s\n' "$pin_plan" "$wt" >&2; plrc=127
  fi
  trap - TERM INT HUP
  [ -z "$stop_asked" ] || refuse "stopped during the slot plan (exit $plrc); nothing ran"
  cat "$planned" >&2
  kind=$(sed '/^[[:space:]]*$/d' "$planned" | tail -n 1)
  rm -f "$planned"; planned=""
  now=$(git -C "$wt" rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null)
  [ "$now" = "$head" ] || refuse "the slot plan $pin_plan moved HEAD of $wt to ${now:-unreadable}, not $head; nothing ran"
  dirty=$(dirt "$wt") || refuse "cannot read the status of $wt after the slot plan"
  [ -z "$dirty" ] || refuse "the slot plan $pin_plan left $wt not clean at $head ($(printf '%s\n' "$dirty" | head -n 3 | tr '\n' ';')); nothing ran"
  if [ "$plrc" -eq 0 ] && [ "$kind" = cpu ]; then
    wrap+=(--cpu); nest+=(--cpu)
    say "slot plan $pin_plan (.github/fleet-leg at $sha): cpu, so the runs take their slot --cpu"
  elif [ "$plrc" -eq 0 ] && [ "$kind" = gpu ]; then
    say "slot plan $pin_plan (.github/fleet-leg at $sha): gpu, so the runs take a slot that may hold the GPU"
  else
    say "WARNING: slot plan $pin_plan (.github/fleet-leg at $sha) named no kind (exit $plrc, last line: ${kind:-none}; it prints cpu or gpu last): the runs take a slot that may hold the GPU, as given"
  fi
fi
# Said by the gate once the record still stands (THE GATE): a leg its gate refuses names no observed_sha.
# Read here, past the slot plan, the last thing to touch the worktree before the gate.
launched=$(tree_state "$wt")
observed="EXECUTION LEG $BOX: $made $wt at $sha ($rev, $how) for request $request, worktree $launched; observed_sha=$head"
printf '%s\n' "$observed" >"$gated.say" || refuse "cannot write a scratch file on $BOX"
results=$(mktemp "${TMPDIR:-/tmp}/fleet-leg.XXXXXX") || refuse "cannot create a scratch file on $BOX"
if [ -n "$pin_report$pin_fail$pin_owed" ]; then
  # THE RUN FILE (see the header): the invocation's identity, independent of the private verdict markers.
  run_state=$(mktemp -d "${TMPDIR:-/tmp}/fleet-leg-run.XXXXXX") || refuse "cannot create a run file directory on $BOX"
  run_dir=$(CDPATH= cd "$run_state" && pwd -P) || refuse "cannot resolve the run file directory on $BOX"
  run_record="$run_dir/record"
  [ -z "$pin_owed" ] || receipt_link="$run_dir/record.receipt"
  printf 'request=%s\nobserved_sha=%s\n' "$request" "$head" >"$run_record" || refuse "cannot write the run file on $BOX"
fi
# The runs, under ONE slot (or the measurement's hold): the main run, then the control. Each step
# that ends is written to the results file, so a wrapper that refused is told from a runner that ran.
# The script is a file beside it, so the slot's "held for" line names it rather than quoting it.
# Each run is a nested `execution slot --deadline` (inside the enclosing slot or hold, taking none
# of its own): with a deadline it leads a process group of its own, and a command that ends first
# takes anything it left running in that group with it (group.py, ludics-lite#566), so a runner's
# leftover background child cannot overlap the control run, nor outlive the leg.
cat > "$results.sh" <<'FLEET_LEG_RUNS' || refuse "cannot write a scratch file on $BOX"
""" + NAMED_ARGS + RUNS_ARGS.take + r"""nest=(); while [ "$nnest" -gt 0 ]; do nest+=("$1"); shift; nnest=$((nnest - 1)); done
cd "$wt" || exit 1
# THE RUN REPORT (see the header): after a run that started, the project's report, in its own nested
# slot (300 s), stdout and stderr together, its last 200 lines on stderr
# between two lines that say whose it is. Its status is said, never the leg's.
said() {
  local tag="$1" rc="$2" out n rrc
  shift 2
  [ -n "$report" ] && grep -qx "$tag-started" "$results" || return 0
  out="$results.report"
  if [ -f "$report" ] && [ -x "$report" ]; then
    # The report's stderr joins its stdout inside the slot, whose own lines stay on stderr, outside it.
    "$fw" execution slot --deadline 300 "${nest[@]:2}" -- bash -c 'exec "$0" "$@" 2>&1' "./$report" "$@" </dev/null >"$out"; rrc=$?
  else
    printf "no executable %s in %s\n" "$report" "$wt" >"$out"; rrc=127
  fi
  n=$(grep -c "" "$out")
  if [ "$n" -gt 200 ]; then n="the last 200 of its $n lines"; else n="$n line(s)"; fi
  printf "EXECUTION LEG %s: run report %s after the %s run (exit %s), report exit %s, %s:\n" "$box" "$report" "$tag" "$rc" "$rrc" "$n" >&2
  tail -n 200 "$out" >&2
  printf "EXECUTION LEG %s: end of the run report (%s run)\n" "$box" "$tag" >&2
  rm -f "$out"
}
""" + execution.WHOLE_STATUS + r"""# The paths the main run left in the worktree, a whole_status.
run_left() { whole_status status --porcelain --untracked-files=all --ignore-submodules=none; }
# THE OWED RECORD (see the header): judge the main runner's tree before another hook can change it.
publish_owed() {
  local now dirty orc receipt rrc py FLEET_LEG_RECEIPT_DIR
  [ -n "$owed" ] && [ "$1" -eq 0 ] && grep -qx main-started "$results" || return 0
  now=$(git rev-parse --verify -q 'HEAD^{commit}') && [ "$now" = "$head" ] || return 0
  if ! dirty=$(run_left); then
    printf 'EXECUTION LEG %s: WARNING: owed-record %q skipped: git could not read the whole worktree (above)\n' "$box" "$owed" >&2
    return 0
  fi
  [ -z "$dirty" ] || return 0
  py="$(dirname "$fw")/../../scripts/py"
  # The helper appends a trailing dot on exit 0 to protect trailing newlines from command substitution.
  if receipt=$("$py" -c '""" + RECEIPT_LINK_PY + r"""' "$receipt_link" </dev/null); then
    receipt=${receipt%.}
    export FLEET_LEG_RECEIPT_DIR="$receipt"
  else
    rrc=$?
    if [ "$rrc" -eq 2 ]; then
      printf 'EXECUTION LEG %s: WARNING: owed-record %q skipped: %s\n' "$box" "$owed" "${receipt:-receipt pointer could not be resolved (exit 2)}" >&2
      return 0
    elif [ "$rrc" -ne 3 ]; then
      printf 'EXECUTION LEG %s: WARNING: owed-record %q skipped: receipt pointer inspection failed (exit %s)\n' "$box" "$owed" "$rrc" >&2
      return 0
    fi
  fi
  if [ -f "$owed" ] && [ -x "$owed" ]; then
    "$fw" execution slot --deadline 300 "${nest[@]:2}" -- "./$owed" "$run_record" "$request" "$head" </dev/null >&2
    orc=$?
  else
    printf 'EXECUTION LEG %s: no executable %q in %q\n' "$box" "$owed" "$wt" >&2
    orc=127
  fi
  if [ "$orc" -ne 0 ]; then
    printf 'EXECUTION LEG %s: WARNING: owed-record %q failed (exit %s)\n' "$box" "$owed" "$orc" >&2
  fi
}
# THE FAILING LINES (see the header): after a run that started and FAILED, the project's fail-lines
# command, in its own nested slot (300 s), stdout and stderr together, the runner's argv its $1...;
# its first 16384 bytes, and of those its first 100 lines, on stderr between two lines that say
# whose they are and, when it is cut, how much was not copied. Its status is said, never the leg's.
failing() {
  local tag="$1" rc="$2" out n b sn sb frc cut="" left=""
  shift 2
  [ -n "$fail" ] && [ "$rc" -ne 0 ] && grep -qx "$tag-started" "$results" || return 0
  out="$results.fail"
  # The command's stderr joins its stdout inside the slot, whose own lines stay on stderr, outside it.
  "$fw" execution slot --deadline 300 "${nest[@]:2}" -- bash -c 'exec bash -c "$0" fail-lines "$@" 2>&1' "$fail" "$@" </dev/null >"$out"; frc=$?
  head -c 16384 "$out" | head -n 100 >"$out.shown"
  n=$(grep -c "" "$out"); b=$(wc -c <"$out" | tr -d " ")
  sn=$(grep -c "" "$out.shown"); sb=$(wc -c <"$out.shown" | tr -d " ")
  if [ "$sb" -lt "$b" ]; then
    cut="TRUNCATED to the first $sn of its $n line(s), $sb of its $b bytes"
    left="; TRUNCATED: $((b - sb)) byte(s) not copied"
  else
    cut="$n line(s)"
  fi
  printf "EXECUTION LEG %s: failing lines (fail-lines in .github/fleet-leg) after the %s run (exit %s), their command exit %s, %s:\n" "$box" "$tag" "$rc" "$frc" "$cut" >&2
  cat "$out.shown" >&2
  # A line the byte bound cut ends here, so the closing line stands on its own.
  [ ! -s "$out.shown" ] || [ -z "$(tail -c 1 "$out.shown")" ] || printf "\n" >&2
  printf "EXECUTION LEG %s: end of the failing lines (%s run%s)\n" "$box" "$tag" "$left" >&2
  rm -f "$out" "$out.shown"
}
# Both hooks identify the main run by its run file path. Keep it local so no control inherits it.
reports() {
  local FLEET_LEG_RUN_RECORD
  [ "$1" != main ] || export FLEET_LEG_RUN_RECORD="$run_record"
  said "$@"
  failing "$@"
}
# Only the runner shell writes <tag>-started, immediately before exec. A failed monitor
# cannot establish that the runner started or supply a control failure.
go() {
  local tag="$1" status wrapper; shift
  status=$("$fw" execution slot "${nest[@]}" -- "$py" -c """ + shlex.quote(DISK_WATCH_PY) + r""" "$box" "$tag" "$co" "$wt" "$results" bash -c '
    case "$5" in */*) [ -f "$5" ] && [ -x "$5" ] ;; *) command -v "$5" >/dev/null ;; esac ||
      { printf "%s-unexecutable\n" "$1" >> "$2"; printf "EXECUTION LEG: %s is not an executable command here\n" "$5" >&2; exit 127; }
    if [ "$1" = main ]; then
      [ -z "$3" ] || export FLEET_LEG_RUN_RECORD="$3"
      [ -z "$4" ] || export FLEET_LEG_RECEIPT_LINK="$4"
    fi
    printf "%s-started\n" "$1" >> "$2" || exit 1
    shift 4; exec "$@"' leg-run "$tag" "$results" "$run_record" "$receipt_link" "$@")
  wrapper=$?
  if [ "$wrapper" -ne 0 ]; then
    # A refusal can have its own stdout. A deadline or signal still gets the usual reports.
    [ -z "$status" ] || printf "%s\n" "$status" >&2
    [ "$wrapper" -eq 124 ] || [ "$wrapper" -ge 128 ] || exit "$wrapper"
    status=$wrapper
  fi
  case "$status" in ""|*[!0-9]*) printf 'EXECUTION LEG %s: missing or invalid %s runner status\n' "$box" "$tag" >&2; exit 1 ;; esac
  printf "%s=%s\n" "$tag" "$status" >> "$results" || exit 1
  return "$status"
} 0>&1
printf "started\n" >> "$results" || exit 1
go main "$@"; rc=$?
publish_owed "$rc"
reports main "$rc" "$@"
{ [ "$rc" -eq 0 ] && [ -n "$patch" ] && grep -qx main-started "$results"; } || exit "$rc"
# The control is made against the commit the leg reports, clean, or not at all.
now=$(git rev-parse --verify -q "HEAD^{commit}")
[ "$now" = "$head" ] || { printf "moved=%s\n" "${now:-unreadable}" >> "$results"; exit 0; }
st=$(run_left) || { printf "dirty=unreadable\n" >> "$results"; exit 0; }
[ -z "$st" ] || { printf "dirty=%s\n" "$(printf "%s\n" "$st" | grep -c "")" >> "$results"; exit 0; }
git apply "$patch" >&2 || { printf "apply=failed\n" >> "$results"; exit 1; }
if ! printf "applied\n" >> "$results" || ! grep -qx applied "$results"; then
  # Without this marker the outer shell cannot know it owes a revert.
  printf "EXECUTION LEG %s: NO CONTROL: cannot record the applied patch; reverting now\n" "$box" >&2
  git apply -R "$patch" >&2 || printf "EXECUTION LEG %s: CONTROL NOT REVERTED\n" "$box" >&2
  exit 1
fi
printf "EXECUTION LEG %s: control patch applied; the runner again, which must fail\n" "$box" >&2
go control "$@"; crc=$?
reports control "$crc" "$@"
git apply -R "$patch" >&2 && printf "revert=ok\n" >> "$results"
exit 0
FLEET_LEG_RUNS
# THE STOP (see the header): a TERM to this shell while the wrapper runs is deferred by the trap,
# never cutting a run; the stop ends the wrapper instead. INT and HUP too: a Ctrl-C or a hangup
# that reaches this shell directly (a far side started without the leg's stop armed, sharing its
# caller's group) must still let it wind down. A trap with a command is not inherited, so
# the wrapper and the runner get these signals at their defaults. Once the wrapper has returned this shell ignores
# SIGPIPE (never before: an ignored signal would be the runner's too), so a connection that is gone
# does not end it before the control is reverted and its files are removed.
stop_asked=""
trap 'stop_asked=1' TERM INT HUP
# THE BATCH LOG (batchlog.py, LEG_ENV): whose slot this is, that its command ends in the runner's words,
# and where the runner's start is marked: a leg refused at its gate leaves no line.
FLEET_SLOT_LEG="$request"$'\n'"$#"$'\n'"$results"$'\n'"$wt" \
  fleet_worker ${entry[@]+"${entry[@]}"} "${wrap[@]}" -- "${gate[@]}" observed="$gated.say" -- bash "$results.sh" py="$SKILLS_REPO/scripts/py" co="$co" wt="$wt" patch="$patch" results="$results" \
  box="$BOX" fw="$fw" head="$head" report="$pin_report" fail="$pin_fail" owed="$pin_owed" request="$request" run_record="$run_record" \
  receipt_link="$receipt_link" nnest="${#nest[@]}" -- "${nest[@]}" "$@" </dev/null; wrc=$?
trap '' PIPE
[ -z "$stop_asked" ] || say "stopped (a signal from the leg's stop, or its group's): the wrapper exit $wrc"
# THE GATE's verdict, when the gate ran and the wrapper was not stopped (a stop is said as it was).
[ -n "$stop_asked" ] || grep -qx started "$results" || [ ! -s "$gated" ] || gate_after "the runner"
fact() { sed -n "s/^$1=//p" "$results" | head -n1; }
main=$(fact main)
now=$(git -C "$wt" rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null)
[ "$now" = "$head" ] || say "WARNING: HEAD of $wt is ${now:-unreadable} after the run, not $head (the runner moved it)"
# A worktree the run left dirty (ludics-lite#749), unless the control's checks below judge it.
if ! grep -qx applied "$results" && [ -z "$(fact dirty)" ]; then
  if left_after || [ "$?" = 2 ]; then
    if [ -n "$unread" ]; then say "WARNING: $wt cannot be read whole after the run: $unread${left:+; git lists $(listed "$left")}"
    elif [ -n "$left" ]; then say "WARNING: $wt has $(printf '%s\n' "$left" | grep -c '') uncommitted path(s) after the run ($(printf '%s\n' "$left" | head -n 3 | tr '\n' ';')): the runner left them, and the next leg sets this worktree aside, or refuses it where it cannot"
    fi
  else
    say "WARNING: cannot read the status of $wt after the run"
  fi
fi
if grep -qx main-unexecutable "$results"; then
  printf 'EXECUTION LEG REFUSED %s: the runner is not an executable command in %s (above); nothing ran\n' "$BOX" "$wt" >&2
  cleanup; exit 1
fi
if [ -z "$main" ]; then
  if grep -qx main-started "$results"; then
    say "no runner status recorded (wrapper exit $wrc)"
    finish "$wrc"
  fi
  printf 'EXECUTION LEG REFUSED %s: the runner never started: %s exit %s (above)\n' "$BOX" "${wrap[*]}" "$wrc" >&2
  cleanup; exit "$wrc"
fi
if ! grep -qx main-started "$results"; then
  printf 'EXECUTION LEG REFUSED %s: the runner never started: its nested execution slot exit %s (above)\n' "$BOX" "$main" >&2
  cleanup; exit "$main"
fi
ran=" $main $head ${launched%% *}"  # THE RUN'S FACTS
say "runner exit $main at $head"
{ [ "$main" -eq 0 ] && [ -n "$patch" ]; } || finish "$main"
moved=$(fact moved)
if [ -n "$moved" ]; then
  say "NO CONTROL: the main run left $wt at $moved, not $head, so a control there would not be about $head; no control verdict"
  finish 1
fi
left=$(fact dirty)
if [ "$left" = unreadable ]; then
  say "NO CONTROL: git could not read the whole of $wt after the main run (above), so a control failing there need not be the patch's doing; no control verdict"
  finish 1
fi
if [ -n "$left" ]; then
  say "NO CONTROL: the main run left $left changed or untracked path(s) in $wt, so a control failing there need not be the patch's doing; no control verdict"
  finish 1
fi
if [ "$(fact apply)" = failed ]; then
  printf 'EXECUTION LEG REFUSED %s: the control patch passed --check but did not apply after the run (above); %s may be dirty\n' "$BOX" "$wt" >&2
  cleanup; exit 1
fi
crc=$(fact control)
# A deadline or a signal that ended the control run ended the script that would have reverted the
# patch with it: the revert is made here, once the wrapper has reaped the group, while the patch is
# still on the box.
if [ "$(fact revert)" != ok ] && grep -qx applied "$results"; then
  if git -C "$wt" apply -R "$patch" >&2; then
    say "control patch reverted after the control run"
  else
    # The worktree is not the commit the leg reports, so no control verdict stands on it.
    say "CONTROL NOT REVERTED: the control patch could not be reverted in $wt (above), which a later leg sets aside, or refuses where it cannot; no control verdict"
    finish 1
  fi
fi
# Reverted is not clean: the control run may have left files of its own, or moved HEAD.
if grep -qx applied "$results"; then
  left_after || [ "$?" = 2 ] || left="(git status failed)"
  [ -z "$unread" ] || left=$(printf '%s\n' "$unread" "$left")
  now=$(git -C "$wt" rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null)
  if [ -n "$left" ] || [ "$now" != "$head" ]; then
    say "NO CONTROL: after the control run $wt is not clean at $head ($(printf '%s\n' "$left" | head -n 3 | tr '\n' ';') HEAD ${now:-unreadable}), which a later leg sets aside, or refuses where it cannot; no control verdict"
    finish 1
  fi
fi
if [ -z "$crc" ]; then
  say "no control status recorded (wrapper exit $wrc): no control verdict"
  finish "$wrc"
elif grep -qx control-unexecutable "$results"; then
  say "NO CONTROL: the control run could not execute the runner (the patch removed it, or its mode); no control verdict"
  finish 1
elif ! grep -qx control-started "$results"; then
  say "NO CONTROL: the control's nested execution slot never started the runner (exit $crc, above); no control verdict"
  finish 1
elif [ "$crc" -eq 75 ]; then
  say "NO CONTROL: the control runner reported a slot refusal (exit 75); no control verdict"
  finish 1
elif [ "$crc" -eq 0 ]; then
  say "CONTROL PASSED: the runner passed with $pname applied, so it does not detect what the patch breaks"
  finish 1
elif [ "$crc" -eq 124 ] || [ "$crc" -ge 128 ]; then
  say "the control run was cut (exit $crc): no control verdict"
  finish "$crc"
fi
say "control failed as required (exit $crc), patch reverted"
finish 0
"""

# THE STOP's far side (see the header), after the prelude. Args: the far shell's pid, the leg's token,
# the bound in seconds (THE GRACES' FAR_SHELL). It ignores SIGPIPE so that a connection cut under it does not end it before
# its signals are sent.
STOP_ARGS = NamedArgs("leg-stop", "pid token bound")
STOP = STOP_ARGS.take + r"""trap '' PIPE
say() { printf 'EXECUTION LEG STOP %s: %s\n' "$BOX" "$*" >&2; }
# Still this leg: the pid's command line carries the token (bash -s -- ... token=<token> ...), which a
# process the system gave the pid since does not.
ours() { case " $(ps -ww -o args= -p "$pid" 2>/dev/null) " in *" token=$token "*) return 0 ;; esac; return 1; }
ours || { say "no leg with token $token runs as pid $pid: it has ended; nothing was signalled"; exit 0; }
# THE ESCAPED (ludics-lite#816): every process under the wrapper, as `<pid> <pgid> <start time>`, the
# start time as `ps -o lstart=` gives it in one locale and zone, blanks as `_`; zombies left out.
procs() { TZ=UTC LC_ALL=C ps -A -ww -o pid=,ppid=,pgid=,stat=,lstart= 2>/dev/null; }
tree() {
  procs | awk -v root="$1" '
    { n++; id[n] = $1; up[n] = $2; grp[n] = $3; st[n] = $4; t = $5; for (i = 6; i <= NF; i++) t = t "_" $i; at[n] = t }
    END {
      want[root] = 1
      do { more = 0; for (i = 1; i <= n; i++) if (!(id[i] in want) && (up[i] in want)) { want[id[i]] = 1; more = 1 } } while (more)
      for (i = 1; i <= n; i++) if ((id[i] in want) && st[i] !~ /^[ZX]/) print id[i], grp[i], at[i]
    }'
}
seen=""
# In its setup this ends the far shell; while the wrapper runs, its trap defers it.
kill -TERM "$pid" 2>/dev/null
sent=" "; t=0
while ours; do
  for kid in $(ps -A -ww -o pid=,ppid=,args= 2>/dev/null | awk -v p="$pid" '$2 == p && / execution (slot|hold)( |$)/ { print $1 }'); do
    # The wrapper's tree, every second while it runs: what a member that leaves the group leaves.
    seen="$seen$(tree "$kid")
"
    case "$sent" in *" $kid "*) continue ;; esac
    sent="$sent$kid "
    kill -TERM "$kid" 2>/dev/null && say "SIGTERM to the leg's wrapper (pid $kid), which ends the runner's process group"
  done
  [ "$t" -lt "$bound" ] || { say "the leg (pid $pid) still runs after ${bound}s, holding its worktree's lock; look on $BOX"; exit 1; }
  sleep 1; t=$((t + 1))
done
# THE ESCAPED: what the wrapper's group kill did not reach -- a process of its tree that had left
# the group (a group or a session of its own) -- still running once the far shell has ended: each
# `<pid> <pgid>` of the trees seen whose pid is live with the start time it was seen with.
left() {
  { printf '%s\n' "$seen"; echo --; procs; } | awk '
    $0 == "--" { now = 1; next }
    !now { if ($1 != "") was[$1 " " $3] = $2; next }
    $4 !~ /^[ZX]/ {
      t = $5; for (i = 6; i <= NF; i++) t = t "_" $i
      k = $1 " " t; if ((k in was) && !(k in done)) { done[k] = 1; print $1, was[k] }
    }'
}
pids() { left | awk '{ printf "%s%s", (NR > 1 ? " " : ""), $1 }'; }
# signal_left <signal>: to each such process, and to the group it leads (a member it started since).
signal_left() {
  local p g
  left | while read -r p g; do
    kill "-$1" "$p" 2>/dev/null
    [ "$g" != "$p" ] || kill "-$1" -- "-$g" 2>/dev/null
  done
}
esc=$(pids)
if [ -n "$esc" ]; then
  say "the leg (pid $pid) has ended, but its run left process(es) $esc running, which the wrapper's group kill did not reach: SIGTERM"
  signal_left TERM
  t=0
  while [ -n "$(left)" ] && [ "$t" -lt 50 ]; do sleep 0.2; t=$((t + 1)); done
  how=TERM
  if [ -n "$(left)" ]; then
    signal_left KILL
    how="TERM, then KILL after 10 s"
    t=0
    while [ -n "$(left)" ] && [ "$t" -lt 10 ]; do sleep 0.2; t=$((t + 1)); done
    still=$(pids)
    [ -z "$still" ] || { say "process(es) $still of the leg's run still run after SIGKILL; look on $BOX"; exit 1; }
  fi
  say "the leg's run has ended: process(es) $esc too ($how)"
  exit 0
fi
say "the leg (pid $pid) has ended"
"""
# THE GRACES (graces.py, ludics#827): the far stop waits FAR_SHELL's grace for the far shell, which
# outlasts its wrapper's (WRAPPER's, whose nested per-run slot has NESTED's), and the leg waits LEG's
# for the far stop's report, under bg-run.sh stop's BG_RUN, each from the run's one input.
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
ANNOUNCED = 1.0  # seconds a stop reads the far side's output for a pid line it has not yet consumed
# THE ACKNOWLEDGEMENT (see the header): how long the leg waits for its far shell's pid line before it
# gives the body up (FLEET_LEG_ACK_WAIT, whole seconds), and the UNREACHABLE line's reason for each
# stage at which nothing that runs was sent -- the receipt's stage, but for ``ack-wait``, written ``ack``.
ACK_WAIT = 120.0
UNSENT_WHY = {
    "ack": "ssh failed or the connection dropped before the far shell acknowledged its start",
    "ack-wait": "the far shell did not acknowledge its start within {ack_wait:g}s",
    "release": "the anchor did not answer the release of the leg's body",
}
# The same for a name ssh refused before connecting (sshlog.py), the anchor's at the release.
UNRESOLVED_WHY = {
    "ack": "ssh refused the box's name before connecting",
    "ack-wait": "ssh refused the box's name before connecting",
    "release": "ssh refused the anchor's name when the leg asked it to release the leg's body",
}
NOTHING_SENT = "nothing that runs was sent to it, so nothing ran"
RECEIPT_VERSION = "v1"  # THE RECEIPT's first word (execution.py's THE UNREACHED LEG reads it)
RECEIPT_STAGES = ("ack", "release", "control-copy", "file-copy")


class LegStopped(Exception):
    """A signal ended the leg while it streamed (THE STOP); the far side was dealt with."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def ack_wait_s(cfg: Config) -> float:
    """THE ACKNOWLEDGEMENT's bound: FLEET_LEG_ACK_WAIT, positive whole seconds, ACK_WAIT when unset
    or empty; anything else is a usage error before anything reaches the box."""
    value = cfg.env.get("FLEET_LEG_ACK_WAIT", "")
    if not value:
        return ACK_WAIT
    if not SECONDS.fullmatch(value):
        die(f"execution leg: FLEET_LEG_ACK_WAIT must be a positive whole number of seconds, not {value!r}")
    return float(value)


def min_free_gib(cfg: Config) -> str:
    """THE FREE-SPACE FLOOR's knob, as the far side takes it; anything but a whole number is a usage
    error, in `leg` and in `tip-run` alike. Empty means select the project/default on the box."""
    value = knob(cfg, "FLEET_LEG_MIN_FREE_GIB", "")
    if value and not WHOLE.fullmatch(value):
        die(f"FLEET_LEG_MIN_FREE_GIB must be a whole number of GiB (0 for no floor), not {value!r}")
    return "0" if value and not value.strip("0") else value


def refused(text: str, rc: int = 1) -> int:
    cli.say(f"EXECUTION LEG REFUSED: {text}")
    return rc


def mark_run_request(env: Mapping[str, str], request: str) -> None:
    """THE RUN'S REQUEST: write ``request`` into the bg-run.sh directory this process is the command
    of, once; nothing for a process that is not that directory's own command."""
    publish_run_file(env, "request", request + "\n", f"request {request}")


def publish_run_file(env: Mapping[str, str], name: str, text: str, what: str) -> None:
    """Write ``text`` as ``name`` in the bg-run.sh directory this process is the command of (its
    ``cpid``), complete before it is visible and never over one already there; nothing for a
    process that is not that directory's own command, and a warning when the filesystem refuses
    (THE RUN'S REQUEST, THE RECEIPT)."""
    run_dir = own_run_dir(env)
    if not run_dir:
        return
    try:
        place_run_file(run_dir, name, text)
    except OSError as exc:
        cli.note("execution leg", f"warning: cannot record {what} in {shlex.quote(run_dir)}: {exc}")


# ``unread``: a leg's 4 is a box or an anchor that did not answer (WHAT THE STATUS MEANS); a read that failed is
# its refusal, 1, as at its own first read.
LEG_VOICE = slot.Voice("EXECUTION LEG", "running the leg", "nothing ran", subject="leg", unread=1,
                       elsewhere="run the batch on another box (use an EXECUTION_REQUEST if needed)")


def slot_wait(slot_flags: list[str]) -> str:
    """One --wait for the caller's long-window check and the box's worktree and slot waits."""
    return slot_flags[slot_flags.index("--wait") + 1] if "--wait" in slot_flags else LEG_SLOT_WAIT


def window_bound(slot_flags: list[str]) -> slot.WindowBound | None:
    """The leg's ``--wait-window`` bound, the last given winning as in the slot: its seconds, or for a
    bare one ``slot.BY_DEADLINE`` (the window's own deadline, ludics-lite#737); None without one."""
    bound: slot.WindowBound | None = None
    for flag in slot_flags:
        if flag == "--wait-window":
            bound = slot.BY_DEADLINE
        elif flag.startswith("--wait-window="):
            bound = int(flag[len("--wait-window=") :])
    return bound


@dataclass(frozen=True)
class Held:
    """A released far attempt yielded before its runner. Retry only this commit."""

    sha: str


def await_window(cfg: Config, request: str, record: dict[str, Any], records: list[dict[str, Any]],
                 slot_flags: list[str], runner: list[str], *, cutoff: float | None = None,
                 waiter_id: str | None = None) -> dict[str, Any] | int:
    """Wait on the caller for both the suspension and any host measurement to end."""
    host = execution.jq_text(execution.field(record, "request", "execution_host"))
    suspended = record.get("state") == "suspended"
    blocking = slot.measurement_records(records, host)
    window = (execution.jq_text(record.get("suspended_by")) if suspended else
              ", ".join(execution.jq_text(r.get("request_id")) for r in blocking))
    bound = window_bound(slot_flags)
    if bound is None:
        if not suspended:
            return refused(f"measurement {window} holds {host}; run {request} once it concludes, or give it"
                           f" --wait-window{slot.facts_of(blocking)}")
        facts = "".join(f"; {holder_facts(r)}" for r in records if r.get("request_id") == window and "request" in r)
        return refused(f"{request} is suspended by measurement window {window}; run the leg once that window"
                       f" concludes, or give it --wait-window, which waits for it{facts}")

    def holders(read: list[dict[str, Any]]) -> list[dict[str, Any]] | slot.Ended:
        # The box's measurements; else the window this record is still suspended by, from the read
        # or by its id alone when the read does not list it (a torn read, see the header).
        own = execution.record_of(read, request)
        if own is None or own.get("state") not in ("suspended", *DISPATCHED):
            # Gone or concluded: nothing to wait for, and the leg refuses it -- without the wait's
            # line that the box is free and the leg runs (ludics#710).
            return slot.Ended(read)
        held = slot.measurement_records(read, host)
        if held or own.get("state") != "suspended":
            return held
        by = execution.jq_text(own.get("suspended_by"))
        return [execution.record_of(read, by) or {"request_id": by, "window": True}]

    waited = slot.await_measurements(cfg, host, records, bound, runner, LEG_VOICE, holders, registered=True,
                                     patience=int(slot_wait(slot_flags)), cutoff=cutoff, waiter_id_override=waiter_id)
    if isinstance(waited, int):
        return waited
    again = execution.record_of(waited, request)
    if again is None:
        return refused(f"unknown request_id {request} after waiting for window {window}: a leg runs only inside"
                       " a dispatched reservation")
    # The disk check needs the same snapshot as the restored record, after the wait.
    records[:] = waited
    return again


def box_path(value: str, flag: str) -> str:
    """A path on the box: absolute, or ``~/`` (expanded there), with no ``..``: behind a link, the shell's ``cd``
    and git's ``-C`` take one to two places, so the far side would judge and lock one tree and move another."""
    if not (value.startswith("/") or value.startswith("~/")):
        die(f"execution leg: {flag} must be absolute on the box (or ~/...), not {value!r}")
    if ".." in value.split("/"):
        die(f"execution leg: {flag} must have no .. component, not {value!r}: name the directory itself")
    return value


def remote_name_ok(name: str) -> bool:
    return bool(REMOTE.fullmatch(name)) and not name.startswith("-")


def base_branch_ok(name: str) -> bool:
    return ref_name_ok(name) and revision.git_branch_ok(name)


def file_word_problem(shipped: str, runner: list[str]) -> str | None:
    if shipped and FILE_WORD not in runner:
        shown = execution.shown(shipped) if shipped.isprintable() else ascii(shipped)
        return (f"--file {shown} is shipped to the box for the runner word {FILE_WORD}, which the runner"
                f" does not have: name it where the runner reads the file (e.g. --targets-file {FILE_WORD})")
    if not shipped and FILE_WORD in runner:
        return f"the runner word {FILE_WORD} names the leg's --file <local file>, which was not given"
    return None


def cmd_leg(cfg: Config, args: list[str], *, hold: bool = False) -> int:
    try:
        return leg_command(cfg, args, hold=hold)
    except LegStopped as stopped:
        # THE STOP: die of the signal, as the slot's wrapper does, so a caller reads what it sent.
        signal.signal(stopped.signum, signal.SIG_DFL)
        os.kill(os.getpid(), stopped.signum)
        return 128 + stopped.signum


@dataclass(frozen=True)
class ParsedLeg:
    values: dict[str, str]
    slot_flags: list[str]
    runner: list[str]
    no_config: bool


def refuse_option(arg: str) -> NoReturn:
    owner = ", which belongs to `execution slot`" if arg.partition("=")[0] == "--short" else ""
    die(f"execution leg: does not take {shell_quote(arg)}{owner} ({USAGE})")


def parse_args(args: list[str]) -> ParsedLeg:
    """Parse direct ``execution leg`` options from ``CLI_OPTIONS`` up to ``--``."""
    values: dict[str, str] = {}
    slot_flags: list[str] = []
    runner: list[str] = []
    no_config = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            runner = args[i + 1 :]
            break
        flag, equals, bound = arg.partition("=")
        spec = CLI_OPTIONS.get(flag)
        if spec is None:
            refuse_option(arg)
        if equals:
            if spec.value != "optional_whole" or not WHOLE.fullmatch(bound):
                refuse_option(arg)
            match spec.target:
                case "slot":
                    slot_flags.append(arg)
                case "value" | "no_config":
                    raise ValueError(f"{flag}: optional_whole option must target 'slot'")
                case _:
                    assert_never(spec.target)
            i += 1
            continue
        match spec.value:
            case "none":
                match spec.target:
                    case "no_config":
                        no_config = True
                    case "slot":
                        slot_flags.append(flag)
                    case "value":
                        raise ValueError(f"{flag}: target 'value' requires a value")
                    case _:
                        assert_never(spec.target)
                i += 1
            case "optional_whole":
                match spec.target:
                    case "slot":
                        slot_flags.append(flag)
                    case "value" | "no_config":
                        raise ValueError(f"{flag}: optional_whole option must target 'slot'")
                    case _:
                        assert_never(spec.target)
                i += 1
            case "string":
                if i + 1 >= len(args) or not args[i + 1]:
                    die(f"execution leg: expected a value for {flag}")
                match spec.target:
                    case "value":
                        values[flag] = args[i + 1]
                    case "slot":
                        slot_flags += [flag, args[i + 1]]
                    case "no_config":
                        raise ValueError(f"{flag}: target 'no_config' takes no value")
                    case _:
                        assert_never(spec.target)
                i += 2
            case "whole" | "positive":
                if spec.target == "slot" and flag in slot_flags:
                    die(f"execution leg: {flag} given twice")
                pattern = SECONDS if spec.value == "positive" else WHOLE
                if i + 1 >= len(args) or not pattern.fullmatch(args[i + 1]):
                    die(f"execution leg: {flag} takes a {'positive ' if spec.value == 'positive' else ''}whole number of seconds")
                match spec.target:
                    case "slot":
                        slot_flags += [flag, args[i + 1]]
                    case "value":
                        values[flag] = args[i + 1]
                    case "no_config":
                        raise ValueError(f"{flag}: target 'no_config' takes no value")
                    case _:
                        assert_never(spec.target)
                i += 2
            case _:
                assert_never(spec.value)
    if not runner:
        die(USAGE)
    return ParsedLeg(values, slot_flags, runner, no_config)


def leg_command(cfg: Config, args: list[str], *, hold: bool = False) -> int:
    parsed = parse_args(args)
    words = [] if hold else [cfg.script, "execution", "leg", *args]  # THE RUN'S FACTS: a hold's are not told
    values, slot_flags, runner, no_config = parsed.values, parsed.slot_flags, parsed.runner, parsed.no_config
    try:  # THE GRACES' input, settled or refused before anything reaches the box
        cfg = replace(cfg, env={**cfg.env, **graces.handed(graces.settle(cfg.env))})
    except ValueError as exc:
        die(f"execution {'hold' if hold else 'leg'}: {exc}")
    for flag in ("--request", "--rev", "--checkout", "--worktree"):
        if flag not in values:
            die(f"execution leg: {flag} required ({USAGE})")
    request, rev = values["--request"], values["--rev"]
    checkout = box_path(values["--checkout"], "--checkout")
    worktree = box_path(values["--worktree"], "--worktree")
    if checkout.rstrip("/") == worktree.rstrip("/"):
        die("execution leg: --worktree must not be --checkout; a leg moves only a linked worktree")
    remote = values.get("--remote", "origin")
    if not remote_name_ok(remote):
        die(f"execution leg: --remote must be a remote's name, not {remote!r}")
    if not ref_name_ok(rev) or (not OBJECT_ID.fullmatch(rev) and not revision.git_branch_ok(rev)):
        die(f"execution leg: --rev must be a full commit SHA or a branch name, not {rev!r}")
    if HEX.fullmatch(rev) and not OBJECT_ID.fullmatch(rev):
        die(f"execution leg: --rev {rev} looks like an abbreviated or uppercase SHA: give the full one (git rev-parse)")
    # THE BASE (see the header): a branch of --remote, by git's rules and the registry's alphabet.
    base = values.get("--base", "")
    if base and not base_branch_ok(base):
        die(f"execution leg: --base must be a branch name of {remote}, not {base!r}")
    control = values.get("--control", "")
    if control and not (os.path.isfile(control) and os.access(control, os.R_OK)):
        die(f"execution leg: --control {control} is not a readable patch file")
    # THE FILE (see the header): a --file and a runner word {file} come together, or not at all.
    shipped = values.get("--file", "")
    if shipped and not (os.path.isfile(shipped) and os.access(shipped, os.R_OK)):
        die(f"execution leg: --file {shipped} is not a readable file on this box")
    file_problem = file_word_problem(shipped, runner)
    if file_problem:
        die(f"execution leg: {file_problem}")

    fetch_timeout = fetch_timeout_s(cfg)
    min_free_gib(cfg)  # a usage error before the reservation is read; run_leg passes it on
    ack_wait_s(cfg)  # so is this one
    mark_run_request(cfg.env, request)  # THE RUN'S REQUEST, before anything can refuse the leg

    # Each registration has its own id. The first release can still be in
    # flight when a quick admission refusal sends us back to the anchor.
    bound = window_bound(slot_flags)
    remaining = float(bound) if isinstance(bound, int) else None
    original: tuple[str, str | None, str | None] | None = None
    cutoff: float | None = None
    for attempt in range(2):
        waiter = slot.waiter_of(cfg, runner, request=request) if bound is not None else None
        if waiter and attempt:
            waiter["id"] += "-retry"
        try:
            done = execution.listing(cfg, waiter, timeout=None if cutoff is None else cutoff - time.monotonic(), owned=True)
            if done.unreachable:
                cli.say(not_reached(done, "EXECUTION LEG", cfg.anchor, f": cannot read request {request}'s record; nothing ran"))
                return 4
            if cutoff is not None and time.monotonic() >= cutoff:
                return refused(f"{request}: --wait-window expired while re-reading the reservation; nothing ran")
            records = execution.records_of(done.out) if done.rc == 0 else None
            if records is None:
                cli.emit(substitution(done.out))
                return refused("the anchor's registry could not be read; nothing ran")
            record = execution.record_of(records, request)
            if record is None:
                return refused(f"unknown request_id {request}: a leg runs only inside a dispatched reservation")
            host = execution.jq_text(execution.field(record, "request", "execution_host"))
            box = values.get("--box", host)
            if fleet_name(cfg, box) != host:
                return refused(f"{request} is reserved on {host}, not {box}")
            kind = execution.field(record, "request", "kind")
            if original is None:
                original = (host, execution.recorded_checkout(record), bound_commit(record))

            def changed(current: dict[str, Any]) -> bool:
                return (execution.field(current, "request", "kind") != "correctness" or
                        (execution.field(current, "request", "execution_host"), execution.recorded_checkout(current),
                         bound_commit(current)) != original)

            if attempt and changed(record):
                return refused(f"{request} changed before retry; nothing ran")
            if record.get("state") == "suspended" or (kind == "correctness" and record.get("state") in DISPATCHED
                                                      and slot.measurement_records(records, host)):
                if bound is not None:
                    facts = slot.facts_of(slot.measurement_records(records, host))
                    if (holding := slot.enclosing_hold(cfg, host, records, LEG_VOICE.prefix)) is not None:
                        return refused(f"{request} cannot wait for a measurement inside the hold of {holding} on {host},"
                                       f" which must end first; nothing ran{facts}")
                    if slot.enclosing_slot(cfg, host):
                        return refused(f"{request} cannot wait for a measurement inside a slot on {host}; nothing ran{facts}")
                start = time.monotonic()
                waited = await_window(cfg, request, record, records, slot_flags, runner, cutoff=cutoff,
                                      waiter_id=waiter["id"] if waiter else None)
                if isinstance(waited, int):
                    return waited
                record = waited
                if attempt and changed(record):
                    return refused(f"{request} changed during the window; nothing ran")
                if remaining is not None:
                    remaining -= time.monotonic() - start
            elif not attempt:
                slot.release_waiter(cfg, waiter)
                waiter = None
            can_yield = not attempt and kind == "correctness" and bound is not None and (remaining is None or remaining > 0)
            result = run_leg(cfg, request, record, slot_flags, runner, box, checkout, worktree, remote, rev, control,
                             fetch_timeout, records=records, hold=hold, shipped=shipped, no_config=no_config, base=base,
                             can_yield=can_yield, retry=bool(attempt), words=words)
            if isinstance(result, int):
                return result
            if not can_yield:
                return refused(f"{request} is held again; run the leg once the measurement concludes")
            rev = result.sha
            if remaining is not None:
                cutoff = time.monotonic() + remaining
        finally:
            slot.release_waiter(cfg, waiter)
    raise AssertionError("a second attempt cannot yield")


def run_leg(cfg: Config, request: str, record: dict[str, Any], slot_flags: list[str], runner: list[str], box: str, checkout: str, worktree: str, remote: str, rev: str, control: str,
            fetch_timeout: str, *, records: Sequence[dict[str, Any]] = (), hold: bool = False, shipped: str = "", no_config: bool = False, base: str = "",
            can_yield: bool = False, retry: bool = False, words: Sequence[str] = ()) -> int | Held:
    """The leg on its dispatched record: refuse what the registry would not record, then run it on
    ``box`` (the far side's slot or hold around it) and stream its result."""
    state = execution.jq_text(record.get("state"))
    if state not in DISPATCHED:
        return refused(f"{request} is {state}, not dispatched (launching, running or uncertain); nothing ran")
    # THE RECORD'S CHECKOUT (see the header).
    bound = execution.recorded_checkout(record)
    if bound and bound.rstrip("/") != worktree.rstrip("/"):
        host = execution.jq_text(execution.field(record, "request", "execution_host"))
        return refused(f"--worktree {execution.shown(worktree)} is not {request}'s recorded checkout"
                       f" {execution.shown(bound)} on {host}"
                       " (ludics-lite#749: a leg moves only its own record's worktree); nothing ran")
    kind = execution.jq_text(execution.field(record, "request", "kind"))
    if hold and kind != "measurement":
        return refused(f"{request} is a {kind or 'kindless'} request, not a measurement: `execution hold --worktree` runs a"
                       " measurement's command; a correctness run in a worktree is an `execution leg`; nothing ran")
    if kind == "measurement":
        extra = [flag for flag in slot_flags if flag.startswith("--") and flag != "--deadline"]
        if extra:
            die(f"execution leg: {request} is a measurement, run under `execution hold`, which takes no slot: drop {' '.join(extra)}")
    # The bound is each run's (the leg's --deadline, or a day), carried by the nested slot of each
    # run, which reaps that run's group as it ends; the enclosing wrapper, holding both runs, takes
    # none, so a main run cannot spend the control's time.
    deadline = slot_flags[slot_flags.index("--deadline") + 1] if "--deadline" in slot_flags else RUN_BOUND
    budget: int | None = None  # what the release raises a measurement's record to; none for a leg that names none
    if "--deadline" in slot_flags:
        at = slot_flags.index("--deadline")
        if kind == "measurement":
            budget = execution.leg_budget(int(deadline), bool(control))
        slot_flags = slot_flags[:at] + slot_flags[at + 2 :]
    if kind == "measurement":
        wrap = ["execution", "hold", "--request", request, *slot_flags]
        lock_wait = LEG_SLOT_WAIT  # THE WORKTREE WAIT (see the header): a measurement's, which has no --wait
    else:
        lock_wait = slot_wait(slot_flags)
        wait = [] if "--wait" in slot_flags else ["--wait", lock_wait]
        # Waiting on the far side would tie up the measurement's worktree.
        flags = [*wait, *[flag for flag in slot_flags if flag != "--wait-window" and not flag.startswith("--wait-window=")]]
        wrap = ["execution", "slot", *flags]
    nest = ["--deadline", deadline, *[flag for flag in slot_flags if flag in ("--cpu", "--gpu")]]
    # The registry's binding (ludics-lite#634): the commit it would accept as this record's
    # observed_sha, so the leg runs nothing the registry would refuse to record.
    want = bound_commit(record) or ""
    requested = execution.field(record, "request", "requested_revision")
    standing = execution.field(record, "request", "standing") is True
    if isinstance(requested, str) and requested.startswith("head-of:") and not want and not standing:
        # Reconciled to running without a dispatch, say: the branch was never resolved, so no commit
        # is this request's, and any --rev would pass.
        return refused(f"{request} follows {requested} but records no resolved_revision (it was never dispatched);"
                       " reconcile it to reserved and dispatch it, which resolves the branch")

    # Two random tokens per attempt: the status line's (see the header), and one for the staged files' names on
    # the box, which no other leg's can share. A runner is given its {file}'s name, so that token is no secret.
    token = secrets.token_hex(8)
    stem = f"{re.sub(r'[^A-Za-z0-9._-]', '_', request)}.{secrets.token_hex(8)}"
    host = fleet_name(cfg, box)

    def unsent(stage: str) -> None:
        if retry:
            return  # the first body was released, so an unreached-leg receipt would be false
        # THE RECEIPT (see the header): this leg sent its box nothing that runs.
        publish_run_file(cfg.env, "unsent", f"{RECEIPT_VERSION} {request} {host} {stage}\n", "the unsent receipt")

    pname = ""
    if control:
        pname = f"{stem}.patch"
        sent = put_file(cfg, box, control, f"{cfg.state}/leg-control/{pname}")
        if sent.rc != 0:
            if sent.unreachable:
                unsent("control-copy")
                cli.say(not_reached(sent, "EXECUTION LEG", box, ": the control patch's copy is not confirmed; nothing ran"))
                return 4
            return refused(f"the control patch could not be copied to {box} (exit {sent.rc}); nothing ran")
    fname = ""
    shipping: dict[str, object] = {"control": control} if control else {}  # THE RUN'S FACTS
    if shipped:
        shipping["file"] = shipped

        def sending(data: bytes) -> None:
            shipping.update(runfacts.script_shipped(cfg.env, data))

        # The copy keeps the file's own name after the stem, so the runner's messages still say it.
        fname = f"{stem}.{re.sub(r'[^A-Za-z0-9._-]', '_', os.path.basename(shipped))}"
        sent = put_file(cfg, box, shipped, f"{cfg.state}/leg-files/{fname}", sending)
        if sent.rc != 0:
            if sent.unreachable:
                unsent("file-copy")
                cli.say(not_reached(sent, "EXECUTION LEG", box, ": the --file's copy is not confirmed; nothing ran"))
                return 4
            return refused(f"the --file could not be copied to {box} (exit {sent.rc}); nothing ran")

    # A hold can open out of release order after the worktree wait. Give it the public
    # attempt as well, never the far shell's private status token.
    attempt = secrets.token_hex(8) if kind == "measurement" and record.get("window") is True else ""
    report = f"FLEET_FORWARD+=({shlex.quote(f'FLEET_WINDOW_LEG={request} {attempt}')})\n" if attempt else ""
    settled = f"grace_settled={shlex.quote(cfg.env.get(graces.SETTLED, ''))}\n"
    script = prelude(cfg, box) + report + settled + disk_claims(records, host, request) + LEG
    argv = far_argv(
        cfg, box,
        [*LEG_ARGS.words(
            co=checkout, wt=worktree, remote=remote, rev=rev, want=want, pname=pname, request=request,
            fetch_timeout=fetch_timeout, token=token, fname=fname, no_config="1" if no_config else "0",
            min_free=min_free_gib(cfg), base=base, lock_wait=lock_wait, rkind=kind, host=host, wgiven=worktree,
            poll=str(slot.window_poll(cfg)), can_yield="1" if can_yield else "0", nwrap=str(len(wrap)), nnest=str(len(nest))),
         *wrap, *nest, *runner],
    )

    def stop(far_pid: str) -> tuple[list[str], str]:
        return far_argv(cfg, box, STOP_ARGS.words(pid=far_pid, token=token, bound=str(graces.seconds(graces.FAR_SHELL, cfg.env)))), prelude(cfg, box) + STOP

    def ended() -> None:
        try:
            rc = execution.end_leg(cfg, request, host, attempt)
            if rc == 0:
                return
            why = f"exit {rc}"
        except (OSError, cli.Exit) as exc:
            why = str(exc)
        sys.stderr.write(f"EXECUTION LEG WARNING: could not confirm the end of {request} on the anchor ({why})"
                         " so wave drive may miss the open window\n")

    def ran(code: int, commit: str, tree: str) -> None:
        runfacts.batch_ended(cfg.env, words, "leg", {"command": runner, "box": host, "exit": code, "commit": commit,
                                                     "tree": tree, **shipping})

    ack_wait = ack_wait_s(cfg)  # THE ACKNOWLEDGEMENT's bound, and the release's

    return stream(argv, script, box, token, local=is_local(cfg, box), stop=stop,
                  stop_wait=graces.seconds(graces.LEG, cfg.env),
                  gate=Gate(lambda spawn: execution.release_leg(cfg, request, host, ack_wait, spawn=spawn, deadline=budget, attempt=attempt),
                            unsent, ended if attempt else None),
                  ack_wait=ack_wait, can_yield=can_yield, ran=ran if words else None)


def hold_in_worktree(cfg: Config, request: str, rev: str, checkout: str, worktree: str, deadline: int | None,
                     command: list[str], *, no_config: bool = False) -> int:
    """``execution hold --request <id> --worktree <dir> --rev <rev> [--checkout <dir>] [--reads-no-config]``
    (ludics-lite#816):
    the measurement's command in a worktree of THIS box, made or moved to the commit, as a leg on this
    box -- THE CHECKOUT AND THE REVISION, THE RECORD'S CHECKOUT, THE BACKEND PIN and THE STOP as above,
    under the ``execution hold --request`` a measurement's leg runs in, its status line the leg's. The
    record must be a measurement dispatched on this box. ``--checkout`` defaults to the checkout the
    hold is run from (the top of the current directory's worktree), which is where a hold without
    ``--worktree`` runs its command."""
    if not cfg.local_box:
        die("execution hold: --request needs this host's fleet name; set FLEET_LOCAL_BOX")
    # This hold's command runs in the worktree's far side, which clears these too, so nothing is passed on.
    clear_git_repo_vars(os.environ)
    if not checkout:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
        checkout = top.stdout.strip()
        if top.returncode != 0 or not checkout:
            die("execution hold: --worktree needs a checkout of the project to make the worktree from: run it from"
                " one, or name it with --checkout")
    args = ["--request", request, "--box", cfg.local_box, "--rev", rev, "--checkout", checkout, "--worktree", worktree]
    if deadline is not None:
        args += ["--deadline", str(deadline)]
    if no_config:
        args.append("--reads-no-config")
    return cmd_leg(cfg, [*args, "--", *command], hold=True)


def end_far(box: str, far_pid: str | None, signum: int, stop: Callable[[str], tuple[list[str], str]], *,
            local: bool, wait: float) -> None:
    """THE STOP (see the header): end the far side whose shell reported ``far_pid``, through a far
    stop in a session of its own, waiting up to ``wait`` seconds (THE GRACES' LEG) for its report."""
    name = signal.Signals(signum).name
    if far_pid is None:
        cli.say(f"EXECUTION LEG STOPPED {box}: {name} before the far side reported its pid; whether the runner"
                f" started there is unknown -- look on {box} before running the leg again")
        return
    cli.say(f"EXECUTION LEG STOPPING {box}: {name}; ending the far side (pid {far_pid})")
    argv, script = stop(far_pid)
    sys.stdout.flush()
    sys.stderr.flush()
    remedy = f"ssh {box} pkill -TERM -P {far_pid} -f 'execution (slot|hold)'"

    def verdict(rc: str, refusal: str) -> str:
        """The line of a stop that did not end well: the stop's own to say over ssh (``sshlog.alone``),
        and the leg's for one that ended without it."""
        if rc == str(UNREACHABLE) and not local:
            return not_reached(Done(UNREACHABLE, "", unresolved=refusal), "EXECUTION LEG STOP", box,
                               f": ssh failed; the far side (pid {far_pid}) may still run and hold its worktree's lock: {remedy}")
        return f"EXECUTION LEG STOPPING {box}: the far stop exit {rc} (above); if the far side still runs: {remedy}"

    try:
        proc = subprocess.Popen(alone(argv, verdict), stdin=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        cli.say(f"EXECUTION LEG STOP UNREACHABLE {box}: {argv[0]}: {exc.strerror}; the far side (pid {far_pid})"
                f" may still run and hold its worktree's lock: {remedy}")
        return
    stop_in = proc.stdin
    assert stop_in is not None

    def feed() -> None:
        # From a thread, so a stop ssh that is slow to read cannot hold this past the wait.
        try:
            stop_in.write(script.encode("utf-8", "surrogateescape"))
            stop_in.close()
        except OSError:
            pass

    threading.Thread(target=feed, daemon=True).start()
    try:
        rc = proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        cli.say(f"EXECUTION LEG STOPPING {box}: the far stop goes on after {wait:g}s; its last line follows on"
                " this output")
    else:
        if rc != 0:
            cli.say(verdict(str(rc), ""))


@dataclass(frozen=True)
class Gate:
    """THE ACKNOWLEDGEMENT (see the header): ``release`` asks the anchor to release the
    leg's body once its far shell has acknowledged, starting its process with the spawn it is given
    (the stream's, which defers a stop as the far side's own spawn does) (``execution.release_leg``: rc 0 released, an
    unreachable Done the anchor did not answer, any other a refusal, its text in ``out``), and
    ``unsent`` publishes the run's receipt for a stage at which nothing that runs was sent."""

    release: Callable[[execution.Spawn], Done]
    unsent: Callable[[str], None]
    ended: Callable[[], None] | None = None  # THE LEG'S END, only for a measurement window


def ack_stub(token: str) -> str:
    """The far script's first line, all a far shell gets before the release: its pid, under the
    token (THE STOP's pid line, which is also THE ACKNOWLEDGEMENT)."""
    return f"printf 'execution-leg %s: far: %s\\n' {token} \"$$\"\n"


def stream(argv: list[str], script: str, box: str, token: str, *, local: bool,
           stop: Callable[[str], tuple[list[str], str]] | None = None, stop_wait: float | None = None,
           gate: Gate | None = None, ack_wait: float = ACK_WAIT, can_yield: bool = False,
           ran: Callable[[int, str, str], None] | None = None) -> int | Held:
    """A complete pre-run yield can return Held (THE WINDOW AT THE BOX).
    Run the far side with its stdout passed through, watching for its status line under
    ``token``: the runner's status when it came (printed last, as the plain sentinel), else the far
    side's own (or UNREACHABLE for ssh's 255). THE ACKNOWLEDGEMENT (see the header): only
    ``ack_stub`` is written before this token's pid line is read and ``gate.release`` agrees (no
    gate: agreed); ``script``, the body, after. With ``stop``, which builds the far stop's argv and
    script for a pid, a SIGTERM, SIGINT or SIGHUP while it streams ends the far side too, waiting up
    to ``stop_wait`` seconds for the far stop (THE GRACES' LEG; by default the default input's), and
    raises LegStopped (THE STOP). ``ran`` is told what the status line says of the runner (THE RUN'S FACTS)."""
    # The status line ends the far side's output; after a runner whose output ended with no newline
    # it ends that line, whose text is kept and ended. The pid line is read at a line's end, so a
    # banner the far login printed with no newline before it does not hide it.
    # A suffix ends before another status, so a damaged one never takes the last status's place.
    reported = re.compile(rb"execution-leg " + re.escape(token.encode()) +
                          rb": exit: ([0-9]{1,3})(?: ((?:(?!execution-leg )[^\r\n])*))?\r?\n?\Z")
    told = re.compile(rb"([0-9]{1,3}) ([0-9a-f]{40}|[0-9a-f]{64}) (clean|UNREAD)")
    far = re.compile(rb"execution-leg " + re.escape(token.encode()) + rb": far: ([0-9]+)\r?\n\Z")
    yielded = re.compile(rb"execution-leg " + re.escape(token.encode()) + rb": held: ([0-9a-f]{40}|[0-9a-f]{64})\r?\n\Z")
    held: Held | None = None
    ambiguous = False
    sentinel: int | None = None
    facts: re.Match[bytes] | None = None
    far_pid: str | None = None
    out = sys.stdout.buffer

    def line_out(line: bytes) -> None:
        nonlocal sentinel, facts, far_pid, held, ambiguous
        if held is not None:
            ambiguous = True
        if can_yield and released and (match := yielded.fullmatch(line)):
            held = Held(match.group(1).decode())
            return
        if far_pid is None and (pid := far.search(line)):
            far_pid = pid.group(1).decode()
            if pid.start() > 0:
                out.write(line[: pid.start()] + b"\n")
            return
        found = reported.search(line)
        if found:
            sentinel = int(found.group(1))
            facts = told.fullmatch(found[2] or b"")
            if found.start() > 0:
                out.write(line[: found.start()] + b"\n")
        else:
            out.write(line)

    # While the far side is being spawned a signal is only noted, and raised once ``child`` holds
    # it: raised inside Popen it would leave a started child no stop can reach. ``noted`` is never
    # cleared, and ``spawning`` turns off in one assignment, so a signal is either noted and raised
    # below or raised by the handler itself.
    spawning = False
    noted = 0

    def stopped(signum: int, frame: FrameType | None) -> None:
        nonlocal noted
        if spawning:
            noted = noted or signum
            return
        raise LegStopped(signum)

    def acked() -> bool:
        # Read through a call: ``line_out`` sets far_pid, which a checker would narrow to None here.
        return far_pid is not None

    # The release's anchor call is this stream's child, owned as the far side is: spawned under the
    # same deferral and held here before the deferral clears, so from its spawn to its reap one owner
    # ends it -- ``end_anchor``, after the release's answer, and the stop handler below whatever
    # interrupted the release (a TERM mid-handoff, at its deadline, during cleanup).
    anchors: list["subprocess.Popen[bytes]"] = []

    def owned_spawn(argv: list[str], **kwargs: Any) -> "subprocess.Popen[bytes]":
        nonlocal spawning
        spawning = True
        try:
            kwargs["start_new_session"] = True  # a session of its own, which end_anchor kills whole
            anchors.append(cast("subprocess.Popen[bytes]", subprocess.Popen(argv, **kwargs)))
        finally:
            spawning = False
        if noted:
            raise LegStopped(noted)
        return anchors[-1]

    def end_anchor() -> None:
        # Its session, killed while it may run (never once reaped: that group may be another's by
        # then), then reaped; idempotent, so a stop that lands in here runs it again, whole.
        for spawned in anchors:
            if spawned.returncode is None:
                with contextlib.suppress(OSError):
                    os.killpg(spawned.pid, signal.SIGKILL)
                spawned.wait()
            for pipe in (spawned.stdin, spawned.stdout):
                if pipe is not None:
                    with contextlib.suppress(OSError):
                        pipe.close()
        anchors.clear()

    sys.stdout.flush()
    sys.stderr.flush()
    # The handlers go in before the far side starts, so no moment of it runs unreachable by a stop.
    previous: dict[signal.Signals, Any] = {}
    child: "subprocess.Popen[bytes] | None" = None
    feeder: threading.Thread | None = None
    pending = b""
    # THE ACKNOWLEDGEMENT's state: ``released`` turns on before the body's first byte is written,
    # and only here, in the normal reading below -- never in a stop's ``announced`` read; ``unsent``
    # names why the body was not sent (the receipt's stage) once that is final.
    released = False
    unsent = ""
    refusal = ""

    def take(chunk: bytes) -> None:
        nonlocal pending
        pending += chunk
        *lines, pending = pending.split(b"\n")
        for line in lines:
            line_out(line + b"\n")
        if len(pending) > HELD_BACK:
            out.write(pending[:-HELD_BACK])
            pending = pending[-HELD_BACK:]
        out.flush()

    def announced(fd: int, within: float) -> None:
        # The far side's pid line may already sit in the pipe, unread, when the signal lands: read
        # what comes within ``within`` seconds, until it is seen or the far side's output ends.
        until = time.monotonic() + within
        while far_pid is None and (left := until - time.monotonic()) > 0:
            if not select.select([fd], [], [], left)[0]:
                return
            chunk = os.read(fd, 65536)
            if not chunk:
                return
            take(chunk)

    def write_all(stdin: IO[bytes], data: bytes) -> None:
        # The pipe is raw (bufsize=0): a write may take part of the data, so it goes on until done.
        view = memoryview(data)
        while view:
            n = stdin.write(view)
            view = view[n or 0 :]

    def hold_back(stdin: IO[bytes], why: str) -> str:
        # The body is never sent: closing stdin gives a far shell started at any time EOF after the stub.
        try:
            stdin.close()
        except OSError:
            pass
        return why

    log = SshLog(argv)
    unreached = Done(UNREACHABLE, "")  # which connection failed, and how, for the lines below
    try:
        if stop is not None and threading.current_thread() is threading.main_thread():
            for sig in STOP_SIGNALS:
                previous[sig] = signal.signal(sig, stopped)
        spawning = True
        try:
            # On the caller's own box the far shell gets a session of its own, as ssh's far side has
            # (THE ESCAPED): a group signal aimed at the leg must not reach the wrapper before the far
            # stop has seen its tree. Only where the stop is armed, which then reaches it.
            child = subprocess.Popen(log.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                                     start_new_session=local and bool(previous))
        except OSError as exc:
            sys.stderr.write(f"{argv[0]}: {exc.strerror}\n")
            return 127
        finally:
            spawning = False
        if noted:
            raise LegStopped(noted)
        assert child.stdin is not None and child.stdout is not None
        stdin = child.stdin
        try:
            # One short line, far under a pipe's buffer: written here, before anything is read.
            write_all(stdin, ack_stub(token).encode())
        except OSError:
            pass
        body = script.encode("utf-8", "surrogateescape")

        def feed() -> None:
            # From a thread of its own: bash reads a script on stdin as it runs it, so a far side
            # that writes before it has read the whole body must never wait for this write.
            try:
                write_all(stdin, body)
                stdin.close()
            except OSError:
                pass

        # Bounded reads, not readline: a runner's output with no newline in it (progress bars,
        # binary) passes through as it comes, and only a short tail of an unfinished line is held
        # back, enough for a sentinel at its end to be seen.
        fd = child.stdout.fileno()
        until = time.monotonic() + ack_wait
        while True:
            if not released and not unsent:
                left = until - time.monotonic()
                if left <= 0 or not select.select([fd], [], [], left)[0]:
                    # No acknowledgement in time: the body stays here, and the transport goes, with
                    # no further read (a process the far login left holding the pipe never ends it).
                    unsent = hold_back(stdin, "ack-wait")
                    child.kill()
                    break
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            take(chunk)
            if acked() and not released and not unsent:
                try:
                    answer = gate.release(owned_spawn) if gate is not None else Done(0, "")
                finally:
                    end_anchor()  # whatever ended the release; a stop in here is the handler's, which runs it again
                if answer.rc == 0:
                    released = True
                    feeder = threading.Thread(target=feed, daemon=True)
                    feeder.start()
                    continue
                if answer.unreachable:
                    unreached = answer
                    unsent = hold_back(stdin, "release")
                else:
                    refusal = substitution(answer.out)
                    unsent = hold_back(stdin, "refused")
                # The far shell holds the stub alone and has nothing more to say: the transport goes.
                child.kill()
                break
        if pending:
            line_out(pending)
            out.flush()
        if not released and not unsent:
            unsent = hold_back(stdin, "ack")
        if released:
            rc = child.wait()
        else:
            # Nothing runs there, so the transport's end is bounded by what is left of the wait.
            try:
                rc = child.wait(timeout=max(0.0, until - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                rc = child.wait()
        ended = Done(rc, "", **log.ended(rc))
        if unsent != "release":
            unreached = ended
    except LegStopped as why:
        # A second signal ends this process at once; the far stop runs in a session of its own.
        for sig in previous:
            signal.signal(sig, signal.SIG_DFL)
        end_anchor()
        try:
            out.flush()
        except OSError:
            pass
        assert stop is not None
        if child is not None and child.stdin is not None and not released:
            unsent = hold_back(child.stdin, "stopped")
        if far_pid is None and child is not None and child.stdout is not None:
            # The far shell's first line is its pid: read it if it is already written (up to
            # ANNOUNCED seconds). With none, on the caller's box this is the far shell before its
            # first line, which nothing else has started (in its own session, so a group signal did
            # not reach it), and over ssh the client.
            try:
                announced(child.stdout.fileno(), ANNOUNCED)
            except OSError:
                pass
            if far_pid is None:
                child.kill()
        end_far(box, far_pid, why.signum, stop, local=local,
                wait=graces.seconds(graces.LEG, {}) if stop_wait is None else stop_wait)
        if child is not None and child.stdout is not None:
            child.stdout.close()
        raise
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        log.close()
    if feeder is not None:
        feeder.join()
    if sentinel is not None:
        out.write(b"execution-leg: exit: %d\n" % sentinel)
        out.flush()
        if ran is not None and facts is not None:
            ran(int(facts[1]), facts[2].decode(), facts[3].decode())
        if released and gate is not None and gate.ended is not None:
            gate.ended()
        return sentinel
    if held is not None and not ambiguous and rc == 3:
        return held
    if unsent == "refused":
        return refused(f"the anchor did not release the leg's body ({refusal or 'no reason given'});"
                       " nothing that runs was sent to the far shell, so nothing ran")
    if unsent and (unsent != "ack" or (rc == UNREACHABLE and not local)):
        # Nothing that runs was sent (THE ACKNOWLEDGEMENT): the receipt says so, for
        # `execution conclude --unreached-leg`.
        if gate is not None:
            gate.unsent("ack" if unsent == "ack-wait" else unsent)
        why = (UNRESOLVED_WHY if unreached.unresolved else UNSENT_WHY)[unsent].format(ack_wait=ack_wait)
        cli.say(not_reached(unreached, "EXECUTION LEG", box, f": {why}; {NOTHING_SENT}"))
        return 4
    if unsent:
        # The far side ended without acknowledging, and the transport did not fail (ssh with
        # StdinNull, say, ran the shell on empty input): the body was never sent.
        return refused(f"the far side on {box} ended without acknowledging its start (exit {rc});"
                       " nothing that runs was sent to it, so nothing ran")
    if rc == UNREACHABLE and not local:
        cli.say(
            f"EXECUTION LEG UNREACHABLE {box}: ssh failed or the connection dropped before the leg reported;"
            " the runner may have started there -- check the box before running the leg again"
        )
        return 4
    return rc

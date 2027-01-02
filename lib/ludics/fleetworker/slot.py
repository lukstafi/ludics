"""``execution slot`` and ``execution hold``: the run-time correctness slots of THIS box, and its
OS-level sleep guard (fleet-worker.sh's ``cmd_execution_slot``, ``cmd_execution_hold`` and the
Python program they ran, ``run_py``, whose four modes -- slot, nested, measured, bare, hold -- are
the functions below, in one process).

The design notes, moved verbatim from fleet-worker.sh, are the comment blocks below this
docstring (THE SLOTS, THE GPU TOKENS, THE NESTED SLOT, THE GUARD; then ``execution hold``'s THE
MEASUREMENT'S OWN RUN and THE DRAIN); issue-wave/references/executions.md is the user's side. In
brief:

- THE SLOTS (ludics-lite#160): one flock file per slot under the box's own state directory, held on
  an open descriptor that survives the exec of the wrapped command, so the kernel releases it
  however the batch dies. There is no ``--box``: a slot on another machine is a lock on the wrong
  disk.
- THE GPU TOKENS (ludics-lite#391): where a box has T tokens, fewer than its slots, the first T
  slot files are the tokens. Fail-closed: a batch is a GPU batch unless it declares ``--cpu``, and
  a ``--cpu`` batch takes a slot past the tokens, an ordinary one the highest free one it may take,
  never a token (ludics#1750), except under THE SHARED TOKENS.
- THE SHARED TOKENS (ludics#1981): on a box FLEET_BOX_CPU_ON_TOKENS names, a ``--cpu`` batch may
  take a free token slot too. An ordinary one does when the slots past the tokens that it may take are
  held, the highest free token first; THE SHORT LANE says where a ``--short`` one goes first. A GPU
  batch still takes only a token, so no more than T run at once in any mix; its cost is that a CPU batch can keep
  a GPU batch waiting. What it changes is a ``--cpu`` batch's order and what follows from it (the
  refusal's words, a lane that never yields to it, the loop's slot count, the wave driver's open
  boxes), and only where the tokens bind; every rule read off a slot's index stands, the
  ``FLEET_SLOT_HELD`` marker included. So a GPU batch nested in a ``--cpu`` one runs where that one
  holds a token (it is counted there) and is refused past them.
- THE NESTED SLOT (ahrefs/ocannl#1004) and THE MEASUREMENT'S OWN RUN (ludics-lite#480): an
  enclosing slot's ``FLEET_SLOT_HELD`` marker, or an enclosing ``hold --request``'s
  ``FLEET_MEASUREMENT_HELD``, is JUDGED, never trusted -- it must name this box and a lock held
  NOW -- and a batch it covers runs under the enclosing hold, taking nothing. The two judgements
  are one shape, ``Judged``: Inside, Take (the marker does not cover the batch: say why, take a slot
  of its own), or Refused.
- THE REQUEST KIND (ludics#1155): before a direct hold with --request takes any locks, it
  reads the registry and refuses a correctness record, naming execution slot. An unreadable registry
  warns once with a bounded cause (anchor unreachable, registry failure or malformed data)
  and proceeds, preserving measurement admission; it never replays refusal advice or raw registry
  output. Unknown ids and other kinds retain their existing behaviour; bare holds and the worktree
  form keep their own paths (the latter already requires a measurement in leg.py).
- THE EXCLUSIVE HOLD (ludics#2337): a hold warns and goes on where it cannot vouch that nothing runs beside
  its command, which a measurement can bear and an update of a library the box shares cannot. ``hold
  --request <id> --exclusive`` refuses instead, its command never started and every lock gone with this
  process. Its conditions, a fail-closed allowlist: the registry was read (else exit 4) and holds ``<id>`` as
  an outstanding measurement WINDOW on this box, so a plain measurement is refused like an unknown id; the
  box's slot count reads; no enclosing hold of ``<id>`` is live, since that one may have gone on without a
  slot; every slot file and ``measurement.lock`` was locked, the latter EXCLUSIVE until the command's tree
  has ended, for the same reason: it waits out a hold of ``<id>`` that went on without a slot, and a later one
  waits for it. The opening published just before the command then has the registry confirm the window under
  its own lock. Any refusal before THE RUN RECORD's facts are written leaves the ``--record`` directory empty
  for the next hold; past that, the record stays, unfinished. The limits: a hold that could not lock
  ``measurement.lock`` either is not seen, and one that carries this hold's marker is taken for nested in it.
- THE DRAIN (ludics-lite#481): a ``hold --request`` takes every slot of the box before its command
  starts, so no batch runs beside a measurement. Drained, and just before the command, the hold of a
  window publishes its opening and its ``--deadline`` on the anchor, from any box (registry.py's THE
  HOLD'S DEADLINE, ludics#1755); one that cannot starts nothing. A nested hold publishes nothing.
- THE HOLDER RECORD (ludics-lite#668): whoever takes a slot writes into its lock file who it is
  (pid, command, start, ``--deadline``), and a drain waiting on a slot reports that record on
  stderr, as recorded, at once and then every ``FLEET_HOLD_DRAIN_REPEAT`` seconds, so the
  coordinator can decide without first finding what the drain waits for; and the line after it
  says whether this box confirms that record is the holder's (ludics-lite#712, holders.py's THE
  CONFIRMATION). The record and its reader are ``slotrecord.py``'s.
- THE WINDOW WAIT (ludics-lite#557): ``slot --wait-window[=<seconds>]`` turns the refusal beside an
  outstanding measurement on this box (a window or not) into a bounded wait for it to conclude, then
  queues for a slot under ``--wait`` as usual: two waits, each with its own bound and refusal line.
  It is a separate flag, so a caller that relies on the immediate refusal (a runner's nested slot)
  is never parked for a whole window, and it does not wait inside a measurement's hold, where it
  would wait for its own measurement. A bare ``--wait-window`` waits to the window's own deadline
  where its record holds one (ludics-lite#737, ``window_cutoff``), an hour where it does not; an
  explicit ``--wait-window=<seconds>`` waits exactly that. A pending window's first hold opening
  updates its initial launch/drain bound; later windows never extend the wait (ludics#1193).
  Until that opening the wait also follows the window's budget when it is raised, or first given to
  a window opened with none (registry.py, THE HOLD'S DEADLINE; ludics#1715): a raise moves the
  cutoff and leaves the opening its one update. A final check is bounded to 15s plus at most 5s of
  output drainage, and cannot admit a late free-box answer; only a raise (each a larger budget, at
  most a week) or the one opening renews the wait.
- A correctness leg's outer slots (leg.py, THE WINDOW AT THE BOX) take a private registry
  reader at admission and on queue passes. It can yield the worktree to a measurement while
  the box is drained. Only the caller waits out that measurement, under the remaining bound.
- THE LOOKUP RETRY (ludics#2432): a batch's admission read that fails because this box found no address for
  the anchor's name is made again every ``LOOKUP_POLL`` seconds before the batch is refused; the last line of
  that refusal says how long it tried. The bound is ``LOOKUP_WAIT`` seconds from the first read's start, over
  the pauses and the reads made again, each of which gets what is left of it; a leg's slot, which reads through
  its own probe, has that probe's bound where it is shorter. Nothing else is asked again: an anchor that was
  looked up and does not answer, or answers with a failure, refuses at once. It is this read alone, made
  before the batch holds or queues for anything and ended by any signal that ends the batch, and never that of
  a batch inside a measurement's hold, whose locks would be held meanwhile. The one exception is a leg's lock
  on its own worktree, kept for those ``LOOKUP_WAIT`` seconds at most (leg.py, THE WINDOW AT THE BOX). The
  other reads repeat by themselves (the window wait's, the queue's) or run under a bound of seconds, with the
  slot in hand or the wait spent; ``--idle-leg`` is a query, and a ``hold`` goes on without the registry, or
  refuses at once with ``--exclusive``.
- THE LONG WAIT (ludics#1715): a bare ``--wait-window`` is refused at once, exit 1 (``LONG WINDOW``),
  when a measurement on the box still needs longer than the batch's ``--wait``: the batch would sit
  out hours another box could run it in. A 5 h window held four workers so. It is judged on every
  successful read (``too_long``), the first before any wait is announced, a late one and the final
  check included, so a raise and a window that follows the first one count too. What a
  window needs (``still_needs``) is its recorded ``deadline`` while its hold has not opened, since its
  listed time left then adds an hour for the launch and drain that no window is expected to use;
  once open, its time left. One that records no readable deadline, or is past it, says nothing and is
  waited for as before. The line names the window, its deadline and the ways on: another box, or an
  explicit ``--wait-window=<seconds>``, which is never refused early. A suspended ``execution leg``
  shares this check on the caller's box, with the leg's own ``--wait`` (ludics#1829).
- THE WAITERS (ludics-lite#719): a batch waiting out a measurement reads the registry with
  ``wait``, which records on the anchor that it waits for this box (registry.py's THE WAITERS), so a
  new window keeps its gap only while someone waits; and a batch waiting here, for a window or for a
  free slot, keeps a ``waiting.<pid>`` record in the slot directory, flocked for as long as it
  waits, which ``--holders`` lists (``WaitingRecord``).
- THE QUEUE (ludics#1620): a batch waiting for a slot keeps its place: its waiting record carries
  when it joined, and a free slot goes to the earliest live waiter that takes it, never to a batch
  that arrived later. A refusal names each holder's pid, whether it still runs, its age and its
  --deadline left (THE REFUSAL'S HOLDERS), so a stale holder shows.
- THE RESERVED SLOT (ludics#1187): while the anchor's registry holds an outstanding slot
  reservation on this box (registry.py, THE SLOT RESERVATION: the cc integration loop's), its
  highest slot is the loop's. A batch that names that record, ``--reserved <id>``, takes that slot
  and no other; every other batch takes the rest, in its usual order. What it reads, a fail-closed
  allowlist: the records of the registry read the slot makes anyway, those outstanding on this box
  whose top-level ``slot_reservation`` is ``true`` (suspended ones included: a window holds the box
  then all the same); any one of them reserves the one highest slot. A ``--reserved`` batch is
  refused when its id is no such record, when the record is suspended, and when it is a GPU batch
  on a box whose tokens bind (the highest slot is never a token there). A box of one slot reserves
  nothing (a NOTE says so). A drain (``hold --request``) still takes every slot, the reserved one
  included. The boundary: the reservation is read once, at the batch's start, as the measurement
  check is; a batch that already held the highest slot when the reservation was taken keeps it
  until it ends, and the loop's batch is refused meanwhile.
- THE SHORT LANE (ludics#1749): full-suite legs of 30 to 110 minutes held every slot of a box for
  hours, and a worker's minute-long batches (a type check, one alias, a formatter, a merge build)
  were refused after their whole wait. So one slot of a box of N >= 3 slots, slot N-1, is a lane
  that only a batch declaring ``--short`` takes (``lane_slot``); slot N stays THE RESERVED SLOT's. A
  box of two has its slot 2 as the lane while no slot reservation is outstanding there, and no lane
  while one is (its one other slot is the workers' pool); a box of one has none. Where tokens bind,
  a lane past them yields the same way when it would leave an ordinary ``--cpu`` batch no slot: on a
  box of four with two tokens, while a slot reservation is outstanding (ludics#1750), but not under THE
  SHARED TOKENS, which leave that batch the tokens. The lane is a
  slot index, not a count of long holders, so the slot's own flock is the whole admission (no box-wide
  lock), THE QUEUE needs nothing new (an ordinary waiter's published ``order`` never names the lane,
  so no ordinary waiter ahead is allotted it), and no holder record is read to decide it. An
  ordinary batch's order drops the lane; a short batch's tries it first, then its usual order
  (``slot_order``). The lane is a slot of the batch's legal order or not at all: on a box whose GPU
  tokens bind, a lane past the tokens is no GPU batch's, and a lane that is a token leaves token 1
  to the rest. ``--short`` is also a bound: it sets ``--deadline`` to ``SHORT_BOUND`` (config.py), or
  keeps a smaller one, and refuses a larger one, so THE GROUP's kill ends a batch that overruns its
  declaration wherever it runs, lane or not, nested or not; a kill line then names the bound. The
  bound is the command's run: the slot is held a little longer, for the guard's start before it and
  the group's TERM-to-KILL grace after. A refusal is worded from the batch's own order and class: an
  ordinary batch's counts the slots it may take and says which is the lane and who takes it; a
  short batch's says the lane was busy too, or why it had none. Neither promises that a lock seen
  free would have admitted the batch: THE QUEUE may have allotted it to a waiter ahead. What the lane
  reads, a fail-closed allowlist: the box's slot and token counts, and the slot reservation THE
  RESERVED SLOT reads; nothing else. The boundary: a batch holding the lane's slot when it became
  the lane (a slot-2 batch of a two-slot box whose reservation ended, a batch started by a
  fleet-worker older than #1749) keeps it until it ends, and a waiting batch keeps the order it worked
  out at its start, as THE RESERVED SLOT's reading is once; and the bound ends the command's process
  group, as every ``--deadline`` does, so a batch it detaches (``bg-run.sh spawn``, a nested
  ``execution slot --bg``) leaves that group with the inherited lock. ``--short`` bypasses no measurement, no
  drain, no token and no reservation, and is refused beside ``--reserved``.
- THE IDLE LEG (ludics#1544, ``idleleg.py``): ``execution slot --idle-leg <runs parent>``, a query
  that takes nothing, reads the registry and names each standing leg of the caller's worker on
  another box that no run of the worker's under that parent appears to hold: advice for a batch
  queued here. The wait's line points at it in one fixed sentence; no lookup runs in the wait.
- THE OWN MEASUREMENT (#875): ``slot --own-checkout <dir>`` names the checkout a batch is its
  worker's from (a merge build passes its clone, prreview/mergebuild.py). The worker is the one the
  registry binds to that checkout: an outstanding STANDING record on this box whose ``checkout`` is
  ``<dir>``, compared as THE CHECKOUT compares (execution.py's ``same_checkout``), names its ``wave``
  and ``worker`` -- exactly one distinct pair, or the checkout proves no owner. A measurement outstanding on
  this box whose request names that same wave and worker is that worker's own, and concludes only
  once it reports its EXECUTION_RESULT, so a batch of its waiting for it waits for itself: the batch
  is refused, exit 5, the command never run, saying to conclude it first. It is asked at admission,
  on every read of a ``--wait-window`` wait, and every ``OWN_POLL`` seconds of a wait for a free
  slot (a window opened since, whose hold drains the box). The boundary, fail-closed toward today's
  wait: ownership is the registry's own wave-and-worker binding, never a revision or the
  measurement's checkout; no standing record at ``<dir>`` (another spelling, a merge run from
  elsewhere, a worker with no standing reservation), two workers' standing records at it, a
  measurement naming another worker, or a read that fails leaves the batch waiting exactly as
  without the flag. The free-slot wait's read gets what is left of ``--wait`` (the timed read), and
  such a wait checks its deadline before every slot acquisition, so the ask never stretches it; a
  wait without the flag keeps its last flock attempt, as before.
- THE CHECK BEFORE THE HOLD (#875): one batch is let past THE OWN MEASUREMENT, ``pr-review.sh merge-build
  --recheck-only``, which a worker owes on a rebased head before its measurement can start. The hold
  drains the box before it measures, so a check that ran before it disturbs nothing. The slot knows the
  check by its command, which must be the one ``merge-build`` composes for it (``mergebuild.recheck_run``;
  no flag asks for this, so no caller can pass one by habit). One decision, ``OwnMeasurements.judge``, is
  made of every registry read the batch makes: the worker's own window is left out while its hold has not
  opened, and refuses the batch, exit 5, once it has. Not opened is a record whose ``hold_opened_at`` is
  null (``unopened``). Whose windows are its own is kept from the first read that proves it, so a standing
  record concluded meanwhile changes nothing. The orders: a check that is running when the hold starts is waited for by THE DRAIN; one still
  waiting when the hold opens is refused at the next ask or, when a slot came free first, by the read
  every check makes with the slot in hand (``take_slot``'s ``confirm``). That read settles it: a hold opens
  only once it has every slot, so none opens between the read and the command. Unread, the check does not
  start, exit 4. Another worker's measurement holds the check as it holds any batch: refused or waited
  out at the start, and not looked for in the wait for a free slot, since its drain waits for the batch. The
  boundary, fail-closed: a measurement whose record does not say that its hold is unopened (one that is
  no window, a window opened with no deadline) refuses the check as before. The limit: opened is what the
  registry records, and a hold that could not read it at its start goes ahead and publishes no opening (THE
  REQUEST KIND). The check never runs beside that hold's command, since the hold has every slot, but it is
  not refused for it either: it waits for a slot, and may start once the hold has given them back, the
  measurement not concluded.
- THE TREE LINES (ludics#2028, ``treestate.py``): ``slot --own-checkout <dir>`` also writes the
  commit and the state of that checkout to the batch's log, as its command starts and once it has
  ended, so the log alone shows whether a green ran on a clean tree. They report and never refuse.
- THE RUN'S FACTS (ludics#2291, ``runfacts.py``): a batch that is a bg-run.sh run's own command and took a slot
  leaves its command, its box and THE TREE LINES' start in the run directory, for ``pr-review.sh run-evidence``.
  One inside a run that is no slot or leg (a script that takes a slot) leaves them too, with its status, marked as
  an inner batch (ludics#2373); where it named no ``--own-checkout``, the tree is read as they read it and not logged.
- THE BATCH LOG (ludics#181, ``batchlog.py``): a batch that took a slot leaves one line in the box's
  ``batches.jsonl`` once its command has ended: command, start, end, status, and how long it waited.
  One refused after a wait leaves a line too, with no end (ludics#2105).
- THE RUN'S BINDING (ludics#1933): ``slot --request <id>`` names the reservation the batch's
  bg-run.sh directory belongs to, as leg.py's THE RUN'S REQUEST does for a leg, so a close-out can
  tie the run to it (execution.py's THE RUN'S REQUEST). ``--bg`` passes it to the run it spawns;
  without ``--bg`` the slot must itself be the direct command of a bg-run.sh run (``own_run_dir``).
  It is written before a slot is waited for, so a batch refused one is bound too, and it prints
  nothing and leaves the status alone. Asking for the binding makes it a condition: no such
  directory, anything already at its ``request`` (a file, a link or whatever else, the same id
  included), or a write the filesystem refuses, refuses the batch, exit 1, the command never run.
  Binding checks the id's shape alone; the close-out compares it with the record it concludes.
- THE DIRECT RELEASE (ludics#1636). On the execution host a slot with --request (including
  --wait-window) after acquisition and its final check, or a non-window hold with --request
  after drain, asks the anchor for registry.py's lease-free release before starting the command.
  Only for its own kind and box and a dispatch the admission read still allows an unreached leg
  to conclude. A window keeps hold-open and its leg attempt. No inference from checkout, no mark
  for nested commands or anonymous runs. A failed write warns and proceeds, as does an ordinary
  hold whose admission read failed: check the box before assuming such a request never ran.
- THE GUARD (ludics-lite#317): a logind ``block`` inhibitor on sleep:idle, held by a HELPER beside
  the command (systemd-inhibit closes the descriptors of the process it runs, SIGTERMs it, and
  rewrites its exit status, so it must never wrap the batch), alive for as long as anything in the
  command's tree holds the lifetime pipe. Fail-open, and loudly. On macOS, where no
  systemd-inhibit resolves, the helper is ``caffeinate -i -s`` instead (ludics#538).
- THE GROUP (ludics-lite#566, ``group.py``): the command leads a process group of its own, this
  process its parent, and ``--deadline``, a signal to this process, or a SIGKILL of it (through a
  guardian) ends the whole group; a deadline exits 124. A nested batch is exec'd in its enclosing
  group instead (``run_command``), so the enclosing wrapper's group kill reaches its tree. The
  group's TERM-to-KILL grace is ``graces.py``'s (ludics#827): ``WRAPPER``'s, or ``NESTED``'s for a
  nested ``--deadline`` batch, from ``FLEET_RUNNER_GRACE`` or the project's ``stop-grace`` line
  (``settle_graces``), either refused before anything is taken when it cannot be read.
- THE CO-TENANTS (ludics-lite#566, ``cotenants.py``): a ``hold --request`` records the box's
  GPU-using processes outside its own tree when its command starts and once it has ended, into
  ``<slot dir>/<box>/measurement.<id>.gpu.jsonl``, which the measurement's conclusion cites. A hold
  nested in a hold of the same measurement records its own pair too.

THE LOST RESULT (ludics#1926): a batch run directly gives its status to its caller and writes no
result. A ``--bg`` one's log and exit status are on its run directory's volume, and a batch that fills
it leaves neither, this process's own lines included; the caller's ``bg-run.sh wait`` is what says so
(its header, THE LOST RESULT), with no second marker on the same full disk.

A wrapper must not change a batch's verdict: the command's status is this process's, a command
killed by a signal (SIGKILL too) kills this process with the same one, and the signal dispositions Python
changed (SIGPIPE, SIGXFSZ ignored) are put back for the command.

THE STATUSES of a ``slot`` whose command never ran, each beside a line that says why (a command may exit
with any of them itself, so the line tells, not the number):

- 1: refused: no slot within ``--wait``, a measurement on the box, a reservation, a ``--request`` it cannot
  bind, or a box configuration it cannot use;
- 2: usage;
- 3: a leg's slot, given up while it queued: a measurement holds the box, or the leg's record no longer
  admits it (leg.py);
- 4: the anchor's registry is unread (ludics#2105): the anchor did not answer, or it answered and the read
  failed or did not parse. At admission (after THE LOOKUP RETRY), or at the end of a ``--wait-window`` whose last read failed. A leg
  makes these reads itself, and only an anchor that did not answer is 4 there. Also THE CHECK BEFORE THE
  HOLD's last read, its slot given back;
- 5: THE OWN MEASUREMENT;
- 126: ``--bg`` could not start bg-run.sh;
- 127: the command cannot be run.
"""


# ===============================================================================================
# From fleet-worker.sh, above the shell's `run_py`:
#
# `execution slot [--wait <seconds>] -- <command...>`: the RUN-TIME half of the correctness cap
# (ludics-lite#160). The registry reservation is ownership and evidence, held for a worker's whole
# life including its review waits, so counting it against the box's slots capped agents in flight
# rather than concurrent load -- on 2026-09-16 a fourth worker was refused a standing reservation
# while the three holding the slots were reading their briefs and nothing was running at all. So a
# standing record consumes no slot (`"standing": true` in the reservation), and the slots are taken
# HERE instead, by the worker itself, around one suite or batch.
#
# The lock is a real flock, N holders: one file per slot under the box's own state directory, and
# the holder is the open descriptor, inherited across the exec of the wrapped command. That is why
# there is no stale-lock reclaim to get wrong -- the kernel drops the lock when the process dies,
# however it dies, including a kill -9 of a whole batch. The repository's own mkdir `take_lock`
# could not serve: it is defined in the far-side prelude, for scripts shipped to a box, and this
# lock has to outlive the acquiring process's exec on THIS box. There is no --box for the same
# reason: a slot on another machine would be a lock on the wrong disk.
#
# THE GPU TOKENS (ludics-lite#391). On rog-nv-linux the bound is the GPU's 12 GiB, not the box:
# three concurrent cuda batches ran out of device memory, while two ran clean beside two cc
# batches. So where FLEET_BOX_GPU_TOKENS gives a box T tokens, fewer than its slots, the first T
# slot files are its GPU tokens: a GPU batch may take only slot.1..slot.T, and a batch declared
# `--cpu` only the slots past them, except under THE SHARED TOKENS, above. Two properties follow, and
# both are why this is not a second lock pool beside the slots:
#   - fail-closed: a batch is a GPU batch unless it declares `--cpu` (`--gpu` says the default),
#     so one whose caller forgot to declare it is still held to T, and a CPU batch that forgot
#     only waits longer;
#   - safe across the switch: the script before #391 gave rog-nv-linux two slots and took the
#     first free one, so a batch it started holds slot.1 or slot.2 -- which this version counts as
#     a token. A separate token pool would have seen two free tokens beside two such batches and
#     let four cuda batches onto the GPU while the box's checkout moved from one version to the
#     other.
# Until ludics#1750 a `--cpu` batch that found the higher slots held fell back into a token and kept
# it until it ended: on rog-nv-linux, with THE SHORT LANE out of an ordinary batch's order, the
# second ordinary CPU batch on the box took a token, and two of them starved every CUDA batch. The
# cost of refusing it is that a token's slot stands empty while CPU batches wait: a box of four slots
# and two tokens runs one ordinary CPU batch and one short one at a time, however idle its GPU. A
# refusal says so. A batch started by a fleet-worker older than that may still hold a token until it ends.
# A GPU batch waiting on a token holds no slot meanwhile. Where a
# box has as many tokens as slots nothing binds, and every batch takes the first free slot as
# before, so every box but the ones the token spec narrows is unchanged. A box named in
# FLEET_BOX_CPU_ON_TOKENS chose the other side of #1750's trade: THE SHARED TOKENS, above. The site
# default chose it for rog-nv-linux too (ludics#2018): four CPU batches had waited there beside a free
# token, at a load of 9 on 24 cores.
#
# THE NESTED SLOT (ahrefs/ocannl#1004). A project runner may take the slot itself (OCANNL's
# tools/test-run.sh does, declaring --cpu from the backend it resolves), so no brief has to name
# the wrapper and no worker can forget it -- but a worker that still wraps the runner would then
# hold two slots for one batch, and four such workers on a four-slot box would each hold one and
# wait for another until the deadline refused them all. So a held slot exports FLEET_SLOT_HELD
# (`<box> <slot> <slots> <gpu|cpu>`, the last saying whether that slot may hold the GPU) to the
# command, and an `execution slot` that finds it runs its command under the enclosing slot rather
# than taking a second one: no flock, no registry read (the enclosing take made it), no second
# sleep guard. The marker is judged, never trusted: it must name this box and a slot this spec
# has, and that slot must be held NOW (a non-blocking flock on it must fail), so a marker exported
# by hand, or outliving its batch, is said so and ignored and a slot is taken as usual. Whether
# the slot may hold the GPU is judged from the current token spec, not from the marker's own word,
# and a GPU batch is refused only inside a slot past the token count (one only a --cpu batch can
# take): the enclosing declaration was wrong, and running would put a GPU batch past the tokens.
# On a box with as many tokens as slots every slot is a token, and a --cpu enclosing batch admits a
# GPU batch inside it, as one that got a token under THE SHARED TOKENS does.
#
# The measurement check is a point-in-time gate read from the anchor's registry, exactly as
# `execution dispatch` is: it refuses to start a batch beside an outstanding measurement, and
# a measurement reserved afterwards is the registry's exclusivity to enforce, not this lock's.
# The one batch it admits there is the measurement's own, run inside that measurement's
# `execution hold --request` (THE MEASUREMENT'S OWN RUN, at `execution hold`).
#
# EVERY correctness run on the box goes through this lock, an assigned one (a full suite, a
# cross-box leg) exactly as much as a standing worker's batch: it is the single run-time
# mechanism, and the registry's reservation cap stays a bound on how many non-standing
# assignments may be QUEUED there. Subtracting outstanding assignments from the cap here would
# re-introduce the very thing #160 removes - a run refused because of a record that is not
# running, its own included.
#
# Inside the slot the command runs under the OS-level sleep guard `execution hold` takes
# (ludics-lite#317, below), so a correctness batch on a native Linux box carries the guard a
# measurement does, for exactly as long as the batch runs. One Python program serves both
# subcommands; `slot` is `hold` plus the flock.
# Exit: the wrapped command's own status; 124 when --deadline ended its process group
# (ludics-lite#566); THE STATUSES (the module's docstring) when the command never ran. The command
# is run and not interpreted, so a builtin goes as `sh -c '...'`. A pipeline there would make the
# slot's exit its last stage's, so a suite is never piped (issue-wave SKILL.md, ludics#989).
#
# THE GUARD (ludics-lite#317). Under WSL the Windows-side holder kept a lane's box alive; on
# native Ubuntu nothing at the OS level stopped another session's `wake-lab.sh sleep`, or an idle
# suspend, from taking a box out from under a running worker, because the lab locks are advisory
# and bind only sessions that go through wake-lab.sh. A logind BLOCK inhibitor on sleep:idle is
# the OS-side answer: systemd 259's `systemctl --check-inhibitors=yes suspend` (wake-lab.sh's
# path) refuses on any `block` inhibitor covering sleep, the caller's own uid included -- only
# `block-weak` exempts the same user, which is why the mode here is `block` -- and logind itself
# refuses a suspend request from anyone without `suspend-ignore-inhibit`, a GDM greeter's
# included.
#
# The inhibitor is held by a HELPER beside the command, never by a wrapper around it, and that
# shape is forced by what systemd-inhibit does to the process it runs (measured on rog-nv-linux,
# systemd 259): it closes every descriptor above 2 in its child, so a batch run UNDER it would
# no longer inherit the slot's flock; it SIGTERMs that child when it dies itself; and it turns a
# command killed by a signal into exit 1 and adds a "<cmd> failed with exit status <n>." line --
# a wrapper that changes verdicts, and a PID that is not the workload's, so killing `$!` would
# kill systemd-inhibit and not the batch (PR #323 review, round 1). So the helper is
# `systemd-inhibit ... -- sh -c 'echo HELD; exec cat'`, reading a LIFETIME PIPE whose write end
# the command inherits, and the command is run exactly as before (since ludics-lite#566 as this
# process's child, in a group of its own, inheriting the flock and the pipe alike):
# the inhibitor then lives as long as anything in the command's process tree holds that pipe --
# the same lifetime as the flock, ended by the kernel however the tree ends, including a kill -9
# of the command alone. The helper is double-forked so it is never the command's child: a
# workload that waits for all of its children would otherwise wait on it forever. It reports
# through a readiness pipe -- HELD once the inhibitor is taken, or systemd-inhibit's own refusal
# and EOF -- and the command starts only after that answer, so there is no window in which the
# run has started and the box is not yet held.
#
# Fail-open, and loudly. An unprivileged ssh session is a REMOTE subject to polkit, so
# `org.freedesktop.login1.inhibit-block-sleep` falls under its `allow_any`, which stock Ubuntu
# sets to auth_admin_keep: until the box's one-time polkit grant is installed (executions.md,
# "The OS-level sleep guard") the request is denied. A run refused for that would stop every
# batch on the box over a setup step, so a denial prints a WARNING naming it and runs the command
# bare -- exactly as it runs on macOS, or on a Linux host with no systemd-inhibit at all.
# No `--no-ask-password`: systemd-inhibit gained it in v257, so 255 (Ubuntu 24.04) and 256 reject
# it as an unknown option, which would turn every hold there into the unguarded path (PR #323
# review, round 1). It is not needed either: the helper runs in a session of its own (`setsid` in
# the middle process), which has no controlling terminal, so the agent systemd-inhibit starts finds
# no /dev/tty to ask on and a denial comes back at once. Pipes for its stdio are not enough: the
# agent opens /dev/tty itself, and in the caller's session that is the caller's terminal
# (ludics#2140). There it asks for a password, and where the caller is a background process group
# of that terminal (an agent tool's pty) its change of the terminal's mode has the kernel stop the
# whole group with SIGTTOU, this process included, so HOLD_WAIT never ran out. A signal to the
# caller's group no longer reaches the helper; the lifetime pipe alone ends it.
#
# macOS (ludics#538). A Mac has no logind, and since wake-lab.sh can put the MacBook to sleep from
# the coordinator, a run there needs the same guard. Where no systemd-inhibit resolves, the helper
# is `caffeinate -i -s -- sh -c '<wait for the assertion>; echo HELD; exec cat'` (MAC_HELPER) in the
# same double-forked shape: caffeinate holds PreventUserIdleSystemSleep and PreventSystemSleep for
# as long as the shell it runs is alive, which is as long as the lifetime pipe is open. A requested `pmset sleepnow` overrides both
# assertions, so they are not what refuses wake-lab's sleep: wake-lab.sh reads them first and
# refuses while a caffeinate holds one. PreventSystemSleep does keep a box that a network wake left
# in DarkWake from drifting back to sleep under the run. caffeinate takes no reason, so its
# assertion names no run; the HELD line here does. Which tool was found travels with it (Guard): a
# FLEET_SYSTEMD_INHIBIT that resolves always wins, so a Linux host never takes this arm.
#
# ===============================================================================================
# From fleet-worker.sh, above the shell's `cmd_execution_hold`:
#
# `execution hold [--why <text>] [--request <id>] -- <command...>`: run the command under THIS
# box's OS-level guard against sleep and nothing else -- no slot, no registry read, no lease
# (ludics-lite#317; the guard itself is described under THE GUARD above). It is the wrapper for an
# exclusive measurement, which runs the runner without a slot of its own because `execution slot`
# refuses every batch beside an outstanding measurement, and `slot` takes the same guard inside
# the flock, so both kinds of run carry it through one implementation. Where no systemd-inhibit
# resolves it runs the command bare and says nothing. Needs python3, as `slot` does (the per-box
# preflight checks it).
#
# THE MEASUREMENT'S OWN RUN (ludics-lite#480). A runner that takes the slot itself (OCANNL's
# tools/test-run.sh) asked for one inside its own measurement's hold and was refused by that very
# measurement (exit 75, SLOT REFUSED), five times in one wave, and the workaround was folklore
# every brief had to carry (`OCANNL_TOOL_FLEET_WORKER=none`). So `--request <id>` names the
# measurement this hold runs: the command gets FLEET_MEASUREMENT_HELD=`<box> <id>` and inherits a
# SHARED flock on `<slot dir>/measurement.lock`, and an `execution slot` that finds the marker
# runs its command under this hold, with no slot taken, instead of refusing it -- as the nested
# slot runs under an enclosing one. The marker is judged, never trusted, and what confirms it is
# exactly this, nothing else: it names this box, the registry's outstanding measurements on this
# box are that one request id and no other (so an unknown, concluded or correctness request, or
# another box's, is not confirmed), and the lock is held NOW by some `hold --request` on this box.
# That last check is per box, not per request: the registry admits one measurement on a box at a
# time, so a live hold there is that measurement's. An unconfirmed marker is said so and ignored,
# and the batch is refused while any measurement is outstanding -- as is a batch with no marker,
# an independent correctness batch on the measured box among them. The hold reads the registry
# only to refuse a correctness request (ludics#1155); an unreadable registry warns and proceeds,
# so an anchor outage never refuses a measurement. A mistyped id is caught by the first `slot`
# inside it, which is refused.
#
# THE DRAIN (ludics-lite#481): with --request the hold also takes every slot of the box before the
# command starts, waiting for a batch that holds one, and the command's tree inherits them, so no
# batch runs beside a measurement: not one running when it was reserved (a measurement window
# reserves one on a box whose workers are iterating), nor one that was waiting for a slot then.
# The slot check reads the registry once, at the batch's start, and cannot see either. A nested
# hold of the same live measurement takes none, since its enclosing hold holds them.
#
# THE HOLDER RECORD (ludics-lite#668). A worker's cold tuned search, capped at 100 minutes, ran as a
# correctness batch under its standing reservation; a window's drain waited for it with every other
# slot of the box idle, and said only `waits for the batch in slot <n> to end` -- the coordinator
# had to find the batch before it could decide to stop it or the hold. So every take of a slot, a
# batch's or a drain's, writes into the slot's own lock file a one-line JSON record of who holds it
# (`record_holder`), and the drain, when the slot it waits on is held, still says that line,
# unchanged, and then names the holder (`holder_line`) whenever it may hold the slot long. The
# record is written by the holder AFTER its flock, so the content of a held file is its holder's,
# except across an upgrade: a batch started by a fleet-worker older than #668 writes nothing, and
# the file then holds an earlier taker's record. That is why the line says "recorded" and judges
# nothing: the coordinator reads it as the record, and looks before stopping anything. The line
# after it (ludics-lite#712) says whether the box confirms the record is the holder's: `recorded
# holder, confirmed`, `unconfirmed` or `unknown`, read from what the kernel reports about the slot
# file, never from ps (holders.py's THE CONFIRMATION). The waiting
# itself is still a blocking flock (in a thread, so the main one can speak), so a freed slot still
# wakes the drain at once, ahead of a batch polling for one each second.
# Exit: the command's own status; 127 with `EXECUTION HOLD REFUSED` when it cannot be run; 2 usage;
# 124 when --deadline ended the command's process group (ludics-lite#566).

import contextlib
import fcntl
import functools
import math
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, NamedTuple, NoReturn, assert_never, cast

from ludics import cli
from ludics.fleetworker.config import (
    SHORT_BOUND,
    Config,
    SpecError,
    box_correctness_slots,
    box_cpu_on_tokens,
    box_gpu_tokens,
    in_roster,
    short_hostname,
)
from ludics.fleetworker import batchlog, cotenants, graces, group, holders, idleleg, runfacts, slotrecord, treestate
# HOLDER_READ is re-exported for the tests; ``read_holder`` is called by its name here, so a test
# patching ``slot.read_holder`` reaches the drain.
from ludics.fleetworker.slotrecord import HOLDER_READ as HOLDER_READ, Holder, read_holder, record_holder
from ludics.fleetworker.execution import BATCH_SLOT_WAIT, field, jq_text, listing, open_hold, record_of, records_of, registry_source, release_run, same_checkout
from ludics.fleetworker.holdrecord import RunRecord
from ludics.fleetworker.identity import die
from ludics.fleetworker.registry import WINDOW_START_WAIT, holder_facts, one_line, unreached_refusal
from ludics.fleetworker.sshlog import not_reached, unresolved
from ludics.fleetworker.transport import bg_run_path, substitution
from ludics.shellquote import shell_line

HOLD_WAIT = 30  # seconds for systemd-inhibit to answer HELD or refuse; it answers at once
# caffeinate starts its utility BEFORE it takes the assertions (measured on mac-studio, 2026-10-30:
# an assertion read at the utility's start found none), so the macOS helper says HELD only once
# `pmset -g assertions` lists one taken on behalf of its own pid, for 5 s at most; a caffeinate that
# never takes one is the WARNING path, as a refused systemd-inhibit is.
MAC_HELPER = (
    'i=0; until pmset -g assertions 2>/dev/null | grep -q "on behalf of .*(pid $$)"; do'
    ' i=$((i + 1)); [ "$i" -lt 50 ] || { echo "caffeinate took no sleep assertion within 5s"; exit 1; };'
    " sleep 0.1; done; echo HELD; exec cat >/dev/null"
)
SLOT_PREFIX = "EXECUTION SLOT"
HOLD_PREFIX = "EXECUTION HOLD"


@dataclass(frozen=True)
class Inside:
    """The marker covers this batch: run it under the enclosing hold, taking nothing."""


@dataclass(frozen=True)
class Take:
    """The marker does not cover this batch: take a slot of its own."""


@dataclass(frozen=True)
class Refused:
    """The batch must not run: the line to print, exit 1."""

    line: str


type Judged = Inside | Take | Refused


def errline(text: str) -> None:
    sys.stdout.flush()
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def unguarded_pipeline(command: Sequence[str]) -> bool:
    """Recognised forms (closed): literal sh -c / bash -c, script in the next argv word,
    simple command lists with literal unquoted command names separated by ;, newline, && or ||,
    and an unquoted single-line top-level |.
    Only an initial `set -o pipefail` or `set -euo pipefail` statement (terminated by ; or
    newline) is recognised as enabling pipefail. Quoted/escaped characters are opaque words.
    Deliberately not read: pipes inside quotes, substitutions ($(), ${}, backticks), here-docs,
    functions/compound commands, eval/source/time/command/builtin, other set invocations,
    assignment-leading or expanded command names,
    redirections, script files, env wrappers, zsh -c, shell paths
    or other shell flags. Any unsupported/ambiguous syntax silences the whole scan; this is a
    warning allowlist, not a shell parser or proof of a batch's exit status.
    """
    if len(command) < 3 or command[0] not in ("sh", "bash") or command[1] != "-c":
        return False
    script = command[2]
    tokens: list[str] = []
    word = ""
    quote = ""
    index = 0
    while index < len(script):
        char = script[index]
        # Even inside double quotes these can introduce syntax we do not read.
        if quote != "'" and (char == "`" or script[index:index + 2] in ("$(", "${")):
            return False
        if quote:
            if char == quote:
                quote = ""
            elif char == "\\" and quote == '"':
                following = script[index + 1:index + 2]
                if not following or following == "\n":
                    return False
                if following in '"\\$`':
                    index += 1  # shell-escaped quote/dollar/backslash cannot end the word
        elif char in "'\"":
            quote = char
            word += "?"  # quoted words cannot impersonate keywords or set options
        elif char == "\\":
            if index + 1 >= len(script) or script[index + 1] == "\n":
                return False
            word += "?"
            index += 1
        elif char in "(){}<>" or char == "#":
            return False
        elif char in " ;\n\t|&":
            if word:
                tokens.append(word)
                word = ""
            if char in ";\n|&":
                if char in "|&" and script[index:index + 2] == char * 2:
                    tokens.append(char * 2)
                    index += 1
                elif char == "&":
                    return False
                else:
                    tokens.append(char)
        else:
            word += char
        index += 1
    if quote:
        return False
    if word:
        tokens.append(word)
    while tokens and tokens[0] == "\n":
        tokens.pop(0)
    if tokens[:3] in (["set", "-o", "pipefail"], ["set", "-euo", "pipefail"]):
        if len(tokens) == 3 or tokens[3] in (";", "\n"):
            return False
    # Refuse incomplete lists/operators rather than warning on shell syntax errors.
    separators = {";", "\n", "&&", "||", "|"}
    previous = ";"
    for token in tokens:
        if token in separators and previous in separators:
            if token != "\n" or previous not in (";", "\n"):
                return False
        if previous in separators:
            if token in {"if", "then", "else", "elif", "fi", "for", "while", "until", "do",
                         "done", "case", "esac", "function", "select", "!", "[[", "]]",
                         "eval", "source", ".", "set", "time", "command", "builtin"}:
                return False  # other set forms and indirect commands are not read
            if any(char in token for char in "?$*=["):
                return False  # an opaque command name/assignment could enable pipefail
        previous = token
    if tokens and tokens[-1] in ("|", "&&", "||"):
        return False
    return "|" in tokens


def _is_held(path: str) -> bool | None:
    """Whether some process holds the flock on ``path`` now: a non-blocking exclusive lock on a new
    descriptor fails even for a descendant of the holder. None when the file cannot be opened."""
    try:
        descriptor = os.open(path, os.O_RDWR)
    except OSError:
        return None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(descriptor)
    return False


# --- THE HOLDER RECORD ----------------------------------------------------------------------------
#
# The record and its reader's boundary are slotrecord.py's.
#
# What the drain says is what the record says, labelled as recorded: the slot, the recorded pid,
# the command, how long ago the slot was taken, and the cap. It judges nothing about the pid --
# whether it still runs, was reused, or is a zombie whose descendant holds the lock -- and advises
# no action: the coordinator, who can look, decides (ludics-lite#677's review, rounds 1-3, found a
# corner of such advice each round, so it is not given). The one reading it computes is the cap
# left, on the clock the deadline is enforced on: ``group.run`` waits on ``time.monotonic()``,
# which on Linux and macOS is one system-wide clock that a wall-clock step does not move, and
# ``expires`` is read against the same clock here, on the box the slot file is on.

HOLDER_REPEAT = 300  # FLEET_HOLD_DRAIN_REPEAT's default: seconds between the naming lines


def span(seconds: float) -> str:
    """``1h40m``, ``12m``, ``45s``: a duration at the precision a decision needs."""
    whole = max(int(seconds), 0)
    if whole < 60:
        return f"{whole}s"
    hours, minutes = divmod(whole // 60, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m"


def printable(text: str) -> str:
    """A recorded command, shell-quoted and on one line: what the file says is data."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in text)


def holder_line(box: str, request: str, index: int, holder: Holder | None, now: float, clock: float,
                waited: float | None) -> str:
    """The line reporting slot ``index``'s holder record. ``now`` is the wall clock, ``clock`` this
    box's ``time.monotonic()``; ``waited``: seconds the drain has waited so far, None for the
    first line. Every held slot gets it, whatever its recorded cap: a record may be an earlier
    taker's (THE HOLDER RECORD), so no record of it may silence the line."""
    lead = (f"{HOLD_PREFIX} {box}: measurement {request} " +
            (f"waits on slot {index}" if waited is None else f"still waits for slot {index} after {span(waited)}") + ": ")
    if holder is None:
        return lead + ("its holder left no record of its command or --deadline (a batch started by a fleet-worker"
                       " older than ludics-lite#668, or one whose record could not be written), so nothing says"
                       " when it ends")
    return lead + (f"recorded holder pid {holder.pid}, slot taken {span(now - holder.started)} ago,"
                   f" {cap_text(holder, clock)}; for: {printable(shlex.join(holder.command))}")


def cap_text(holder: Holder, clock: float) -> str:
    """What a holder record says of its --deadline, against this box's ``time.monotonic()``."""
    if holder.deadline is None:
        return "no --deadline recorded"
    # Before its command starts the deadline has not begun to count: all of it is ahead.
    left = holder.deadline if holder.expires is None else holder.expires - clock
    return f"recorded --deadline {holder.deadline}s, about {span(left)} left"


def confirmation_line(box: str, request: str, index: int, confirmation: holders.Confirmation) -> str:
    """The line after ``holder_line`` (ludics-lite#712): whether this box confirms the record is the
    holder's (holders.py's THE CONFIRMATION), on a line of its own, so the record's line stays as
    it was."""
    return (f"{HOLD_PREFIX} {box}: measurement {request} slot {index}: recorded holder, {confirmation.verdict}"
            f" ({printable(confirmation.why)})")


def confirmed_line(box: str, request: str, index: int, path: str, pid: int) -> str:
    """``confirmation_line`` for a record of ``pid`` on slot ``index``, read now, the drain's own
    pid excluded; a confirmation that fails is said as unknown."""
    try:
        confirmation = holders.confirm(path, pid, holders.read_lock_table(holders.PROC_LOCKS),
                                       cotenants.run_bounded, holders.PROC, os.getpid())
    except Exception as exc:  # a diagnostic: never the measurement's end
        confirmation = holders.Confirmation("unknown", "", None, f"the confirmation failed: {exc!r}")
    return confirmation_line(box, request, index, confirmation)


def drain_slot(box: str, request: str, path: str, descriptor: int, index: int, repeat: float) -> None:
    """Take slot ``index`` (its lock file ``path``, open on ``descriptor``) for the measurement,
    waiting for its batch to end: the unchanged ``waits for the batch`` line, then the holder's
    record (``holder_line``) and its confirmation (``confirmation_line``) at once and every
    ``repeat`` seconds. The wait is a blocking flock in a thread, so a freed slot wakes it at once.
    The confirmation runs in a thread of its own (``lsof`` may take its whole bound), so neither
    the record's line nor the take waits for it, and it is said only while the drain still waits.
    Raises OSError (the take's own failure only: naming the holder is a diagnostic, and nothing it
    raises stops the drain)."""
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    except BlockingIOError:
        pass
    errline(f"{HOLD_PREFIX} {box}: measurement {request} waits for the batch in slot {index} to end")
    failure: list[OSError] = []
    saying = threading.Lock()
    taken: list[bool] = []

    def take() -> None:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            failure.append(exc)
            return
        with saying:  # a line being said finishes first; none is said after this
            taken.append(True)

    waiter = threading.Thread(target=take, name=f"drain-slot-{index}", daemon=True)
    start = time.monotonic()
    waiter.start()
    waiter.join(0.2)  # a batch ending in this instant needs no naming
    waited: float | None = None

    def say(line: str) -> None:
        with saying:
            if not taken and waiter.is_alive():
                errline(line)

    def confirm(pid: int) -> None:
        say(confirmed_line(box, request, index, path, pid))

    confirming: threading.Thread | None = None
    while waiter.is_alive():
        holder: Holder | None = None
        try:
            holder = read_holder(path)
            line = holder_line(box, request, index, holder, time.time(), time.monotonic(), waited)
        except Exception as exc:  # a diagnostic: never the measurement's end
            line = f"{HOLD_PREFIX} {box}: measurement {request} waits on slot {index}: its record is unread ({exc!r})"
        say(line)
        if holder is not None and (confirming is None or not confirming.is_alive()):
            confirming = threading.Thread(target=confirm, args=(holder.pid,), name=f"drain-confirm-{index}", daemon=True)
            confirming.start()
        waiter.join(repeat)
        waited = time.monotonic() - start
    if failure:
        raise failure[0]


# --- the judgements -------------------------------------------------------------------------------


def enclosing_slot(cfg: Config, box: str) -> bool:
    """A leg cannot wait for a measurement that still needs its caller's slot."""
    marker = cfg.env.get("FLEET_SLOT_HELD", "")
    if not marker or box != cfg.local_box:
        return False
    try:
        cap = box_correctness_slots(cfg, box)
    except SpecError:
        return True
    directory = os.path.join(cfg.path(cfg.slot_state), box)
    return isinstance(judge_nested(box, directory, cap, 0, True, marker, ["execution", "leg"]), Inside)


def enclosing_hold(cfg: Config, box: str, records: list[dict[str, Any]], prefix: str) -> str | None:
    """The measurement whose live hold on ``box`` this process runs inside, or None: a wait there for
    a measurement would wait for its own caller, which holds every slot of the box (THE DRAIN).
    ``records`` is the listing that found the box held. A marker of this box that does not cover the
    caller is said, with why, after ``prefix``. Its boundary is ``judge_measurement``'s: the lock is
    the box's, not one request's, so an enclosing hold whose own measurement has concluded while
    another is outstanding reads as a stale marker, and that wait ends at its bound."""
    marker = cfg.env.get("FLEET_MEASUREMENT_HELD", "")
    if not marker or box != cfg.local_box:
        return None
    judged = judge_measurement(box, os.path.join(cfg.path(cfg.slot_state), box), marker,
                               outstanding_measurements(records, box, window_only=False))
    match judged:
        case Covered(request=request):
            return request
        case Uncovered(reason=reason):
            errline(f"{prefix} {box}: FLEET_MEASUREMENT_HELD={marker!r} does not cover this caller ({reason})")
            return None
        case _:
            assert_never(judged)


def judge_nested(box: str, directory: str, cap: int, tokens: int, cpu: bool, marker: str,
                 command: Sequence[str]) -> Judged:
    """An enclosing ``execution slot``'s marker, ``<box> <slot> <slots> <gpu|cpu>`` (THE NESTED SLOT)."""

    def not_here(reason: str) -> Judged:
        errline(f"{SLOT_PREFIX} {box}: FLEET_SLOT_HELD={marker!r} does not cover this batch ({reason}); taking a slot")
        return Take()

    fields = marker.split()
    if len(fields) != 4 or not (fields[1].isdigit() and fields[1].isascii()):
        return not_here("malformed")
    if fields[0] != box:
        return not_here("another box's")
    index = int(fields[1])
    if not 1 <= index <= cap:
        return not_here(f"no slot {index} among this box's {cap}")
    # The slot must be held NOW: a marker copied into a shell by hand, or left behind in an
    # environment that outlived its batch, names a slot nobody holds.
    held = _is_held(os.path.join(directory, f"slot.{index}"))
    if held is None:
        return not_here(f"slot {index} has no lock file")
    if not held:
        return not_here(f"slot {index} is not held")
    # A live `execution hold --request` holds every slot (THE DRAIN), and no batch inside it
    # carries this marker, so the slot above being held proves nothing while one is live.
    if _is_held(os.path.join(directory, "measurement.lock")):
        return not_here("a measurement's `execution hold --request` holds this box's slots")
    # Whether that slot may hold the GPU is judged from THIS spec, never from the marker's own
    # word: the tokens are the first <tokens> slot files.
    if tokens and index > tokens and not cpu:
        return Refused(
            f"{SLOT_PREFIX} REFUSED {box}: this batch runs inside slot {index} of {cap}, which an enclosing batch"
            " took as --cpu and is not a GPU token; a batch that holds the GPU must not run there"
            " (the enclosing `execution slot` must not declare --cpu)"
        )
    errline(f"{SLOT_PREFIX} {box}: inside slot {index} of {cap}, held by an enclosing batch, for: {' '.join(command)}")
    return Inside()


@dataclass(frozen=True)
class Covered:
    """The measurement an ``execution slot`` here runs inside, and a note when the registry
    no longer lists it (the live hold still holds the box's slots)."""

    request: str
    note: str


@dataclass(frozen=True)
class Uncovered:
    reason: str


type Measured = Covered | Uncovered


def judge_measurement(box: str, directory: str, marker: str, measuring: str | None) -> Measured:
    """An enclosing ``execution hold --request``'s marker, ``<box> <id>`` (THE MEASUREMENT'S OWN
    RUN), against the registry's outstanding measurements on this box (``", "``-joined), or against
    the lock alone when ``measuring`` is None (the probe, which reads no registry)."""
    fields = marker.split()
    if len(fields) != 2:
        return Uncovered("malformed")
    if fields[0] != box:
        return Uncovered("another box's")
    note = ""
    if measuring is not None:
        outstanding = [i for i in measuring.split(", ") if i]
        if not outstanding:
            # Concluded (or never was) while its runner still runs. The live hold holds every slot
            # of the box (THE DRAIN), so a slot of its own would wait for that very hold.
            note = f"the registry has no outstanding measurement {fields[1]} on {box}"
        elif fields[1] not in outstanding:
            return Uncovered(f"the registry has no outstanding measurement {fields[1]} on {box}")
        elif outstanding != [fields[1]]:
            return Uncovered(f"other measurements are outstanding on {box} too: {measuring}")
    # The hold must be live NOW, as an enclosing slot must be.
    held = _is_held(os.path.join(directory, "measurement.lock"))
    if held is None:
        return Uncovered(f"no `execution hold --request` has run on {box}")
    if held:
        return Covered(fields[1], note)
    return Uncovered(f"no `execution hold --request` is live on {box}")


def measured_verdict(box: str, marker: str, judged: Measured, command: Sequence[str]) -> Judged:
    match judged:
        case Uncovered(reason=reason):
            errline(f"{SLOT_PREFIX} {box}: FLEET_MEASUREMENT_HELD={marker!r} does not cover this batch ({reason})")
            return Take()
        case Covered(request=request, note=note):
            if note:
                errline(
                    f"{SLOT_PREFIX} {box}: inside the enclosing `execution hold --request {request}`, which holds"
                    f" this box's slots ({note}); no slot taken, for: {' '.join(command)}"
                )
            else:
                errline(
                    f"{SLOT_PREFIX} {box}: inside measurement {request}, held by an enclosing `execution hold`;"
                    f" no slot taken, for: {' '.join(command)}"
                )
            return Inside()
        case _:
            assert_never(judged)


# --- running the command --------------------------------------------------------------------------


def refuse_unrunnable(prefix: str, box: str, command: Sequence[str], reason: object) -> NoReturn:
    cli.say(f"{prefix} REFUSED {box}: cannot run {command[0]}: {reason}")
    sys.stdout.flush()
    raise cli.Exit(127)


class Guard(NamedTuple):
    """The binary a run's sleep guard is taken with, and which interface it speaks: caffeinate's
    (``mac``) or systemd-inhibit's. Carried from ``inhibitor_path``, never read off the file name, so
    a FLEET_CAFFEINATE wrapper of any name is still called as caffeinate."""

    path: str
    mac: bool


def start_guard(box: str, guard: Guard, why: str) -> None:
    """Take the sleep:idle block inhibitor (on macOS, caffeinate's sleep assertions) in a
    double-forked helper, in a session of its own, reading a lifetime pipe whose write end the
    command inherits; report HELD, or run bare under a WARNING."""
    inhibitor, mac = guard
    if len(why) > 160:  # one line of `systemd-inhibit --list` and of `wake-lab.sh status`
        why = why[:157] + "..."  # before --why is built: a long command must not overflow its argv
    if mac:
        argv = [inhibitor, "-i", "-s", "--", "sh", "-c", MAC_HELPER]
    else:
        argv = [inhibitor, "--what=sleep:idle", "--mode=block", "--who=fleet-worker", "--why=" + why,
                "--", "sh", "-c", "echo HELD; exec cat >/dev/null"]
    sys.stdout.flush()
    sys.stderr.flush()  # nothing buffered may be written twice by a fork
    life_r, life_w = os.pipe()
    ready_r, ready_w = os.pipe()
    middle = os.fork()
    if middle == 0:
        os.setsid()  # no terminal for the inhibitor's password agent (THE GUARD above)
        helper = os.fork()
        if helper == 0:
            try:
                os.dup2(life_r, 0)
                os.dup2(ready_w, 1)
                os.dup2(ready_w, 2)
                os.closerange(3, 65536)  # the slot flock, the lifetime pipe's write end, all of it
                signal.signal(signal.SIGPIPE, signal.SIG_DFL)
                os.execv(inhibitor, argv)
            finally:
                os._exit(127)
        os.write(ready_w, b"PID %d\n" % helper)
        os._exit(0)
    os.waitpid(middle, 0)
    os.close(life_r)
    os.close(ready_w)
    text, helper_pid, held = b"", None, False
    deadline = time.monotonic() + HOLD_WAIT
    while not held:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([ready_r], [], [], left)[0]:
            text += b"no answer from %s after %ds" % (os.path.basename(inhibitor).encode(), HOLD_WAIT)
            break
        chunk = os.read(ready_r, 4096)
        if not chunk:
            break
        text += chunk
        lines = text.split(b"\n")
        held = b"HELD" in lines
        for line in lines:
            if line.startswith(b"PID "):
                helper_pid = int(line[4:])
    os.close(ready_r)
    if held:
        what = "sleep assertions (caffeinate -i -s)" if mac else "sleep:idle block inhibitor"
        errline(f"{HOLD_PREFIX} {box}: {what} held for: {why}")
        os.set_inheritable(life_w, True)
        return
    if helper_pid is not None:
        try:
            os.kill(helper_pid, signal.SIGTERM)
        except OSError:
            pass
    os.close(life_w)
    detail = b" ".join(part for part in text.split(b"\n") if part and not part.startswith(b"PID "))
    errline(
        f"{HOLD_PREFIX} {box}: WARNING: running WITHOUT a sleep inhibitor, so nothing at the OS level"
        f" stops a suspend under it -- {inhibitor} refused: {detail.decode('utf-8', 'replace')[:200]}"
        + ("" if mac else
           " (the one-time polkit grant: issue-wave/references/executions.md, \"The OS-level sleep guard\")")
    )


def run_command(prefix: str, box: str, command: Sequence[str], inhibitor: Guard | None, why: str,
                deadline: int | None, nested: bool = False,
                recorder: "Recorder | None" = None, on_start: Callable[[], None] | None = None,
                record: RunRecord | None = None, expired: str = "",
                tree: treestate.TreeLines | None = None, logged: batchlog.BatchLine | None = None,
                facts: Callable[[int], None] | None = None) -> NoReturn:
    """Run the command: resolved before the guard (a command that cannot be found takes no
    inhibitor), the guard beside it when there is one, then the command as the leader of a process
    group of its own, which a deadline or a signal to this wrapper ends (THE GROUP, ``group.py``).

    A NESTED batch -- one an enclosing slot or measurement hold covers, taking nothing -- is exec'd
    on this pid in the enclosing group instead, so the enclosing wrapper's group kill reaches its
    whole tree (ludics-lite#566): a group of its own would leave that tree to this wrapper's own
    reaping. Only a nested ``--deadline`` starts one, since a bound needs a group to end; the
    enclosing kill still reaches it through this wrapper, which ends its group when signalled, and
    through its guardian when this wrapper is killed outright.

    ``recorder`` (THE CO-TENANTS) takes its opening snapshot just before the command starts and
    writes it once the command has started, and takes its closing one once the command's leader
    has ended, however it ended, before this wrapper exits or dies: a command that cannot be
    started records nothing, and the deadline counts from the command's start as before.
    ``on_start`` (THE HOLDER RECORD) is called first, once the command has started, the moment its
    deadline starts to count. ``record`` (THE RUN RECORD, ``holdrecord.py``: a hold's ``--record``)
    takes the command's output and, once it has ended, its status. ``expired`` (THE SHORT LANE) is
    said once the deadline has ended the command, before the wrapper exits 124. ``tree`` (THE TREE
    LINES) is a slot batch's, written around the command; ``logged`` (THE BATCH LOG) is one's too,
    appended once the command has ended, and so is ``facts`` (THE RUN'S FACTS), called with its status."""
    if shutil.which(command[0]) is None:
        refuse_unrunnable(prefix, box, command, "no such executable")
    if prefix == SLOT_PREFIX and unguarded_pipeline(command):
        errline(f"{SLOT_PREFIX} WARNING {box}: shell pipeline without recognised pipefail; "
                "the last stage can hide a failed batch; never pipe a suite")
    assert record is None or not nested, "a run record is a hold's, and a hold's command is never exec'd"
    if not (nested and deadline is None):
        group.default_sigchld()  # the guard's helper and the group are this process's to wait for
    if inhibitor:
        start_guard(box, inhibitor, why)
    sys.stdout.flush()
    sys.stderr.flush()
    if nested and deadline is None:
        exec_command(prefix, box, command)
    pgid: list[int] = []
    if recorder is not None:
        recorder.prepare()
    if tree is not None:
        tree.started()
    # Last before the spawn, so the launch source is the tree the command starts on; a record that
    # cannot be written refuses the hold with nothing started (the guard ends with this wrapper).
    output = record.launch(command) if record is not None else None

    def started(leader: int) -> None:
        pgid.append(leader)
        if on_start is not None:
            on_start()
        if recorder is not None:
            recorder.opened(leader)

    # THE GRACES (graces.py): a nested --deadline batch is the rung inside its enclosing wrapper's.
    grace = graces.seconds(graces.NESTED if nested else graces.WRAPPER, os.environ)
    try:
        outcome = group.run(command, deadline, f"{prefix} {box}", errline, grace=grace, started=started, output=output,
                              reap="" if record is None else "--record")
    except OSError as exc:
        # A script whose interpreter is missing passes the lookup above and fails here.
        refuse_unrunnable(prefix, box, command, exc)
    finally:
        if output is not None:
            os.close(output)
    if recorder is not None and pgid:
        recorder.closed(pgid[0])
    if record is not None and pgid:
        record.ended(pgid[0], *ending(outcome))
    if logged is not None:
        logged.ended(*ending(outcome))
    if facts is not None and pgid:
        facts(ending(outcome)[0])
    if tree is not None:
        tree.ended(f"SIG{signal_word(outcome.signum)}" if isinstance(outcome, group.Interrupted) else "")
    match outcome:
        case group.Exited(code=code):
            raise cli.Exit(code)
        case group.Expired():
            if expired:
                errline(expired)
            raise cli.Exit(124)
        case group.Killed(signum=signum) | group.Interrupted(signum=signum):
            group.die_of(signum)
        case _:
            assert_never(outcome)


def ending(outcome: group.Outcome) -> tuple[int, str]:
    """The shell status a command's end reads as, and a record's words for how it ended (holdrecord.py's
    ``outcome``)."""
    match outcome:
        case group.Exited(code=code):
            return code, "exited"
        case group.Expired():
            return 124, "deadline"
        case group.Killed(signum=signum):
            return 128 + signum, f"signal {signal_word(signum)}"
        case group.Interrupted(signum=signum):
            return 128 + signum, f"interrupted {signal_word(signum)}"
        case _:
            assert_never(outcome)


def signal_word(signum: int) -> str:
    """A signal as a hold's ``outcome`` names it: its name without ``SIG``, or its number where
    Python names none (Linux's intermediate real-time signals)."""
    try:
        return signal.Signals(signum).name.removeprefix("SIG")
    except ValueError:
        return str(signum)


def exec_command(prefix: str, box: str, command: Sequence[str]) -> NoReturn:
    """Exec the command on this pid (a nested batch, ``run_command``)."""
    try:
        # Python ignores SIGPIPE (and SIGXFSZ), and an IGNORED disposition survives exec: without
        # this the wrapped batch would see `yes | head -n1` exit 1 with a "Broken pipe" diagnostic
        # where the same script run directly exits 141. A wrapper must not change verdicts.
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        if hasattr(signal, "SIGXFSZ"):
            signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
        os.execvp(command[0], list(command))
    except OSError as exc:
        # A script whose interpreter is missing passes the lookup above and fails here.
        refuse_unrunnable(prefix, box, command, exc)


def waiting_holders(directory: str, order: Sequence[int]) -> str:
    """Diagnostic boundary: only candidate slot files, read_holder's bounded JSON fields,
    and a live recorded PID in a currently locked file. This is recorded identity, not kernel
    confirmation of ownership; free files and dead PIDs never name a holder. No ps or registry scan.
    """
    named: list[str] = []
    for index in order:
        path = os.path.join(directory, f"slot.{index}")
        holder = read_holder(path)
        if holder is None:
            continue
        try:
            os.kill(holder.pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass  # live, but owned by another user
        if _is_held(path) is True:
            named.append(f"slot {index}: recorded holder pid {holder.pid}, command {shlex.join(holder.command)}")
    return printable("; ".join(named)) if named else "holder identity unavailable (no live recorded holder)"


HOLDER_COMMAND = 200  # characters of a holder's command a refusal quotes


def holder_ages(directory: str, order: Sequence[int]) -> str:
    """THE REFUSAL'S HOLDERS (ludics#1620): for each slot of ``order`` held now, its holder record's
    pid (labelled recorded: a record may be an earlier taker's, THE HOLDER RECORD), whether that pid still runs here, how long ago the slot was taken and what its --deadline
    leaves, so a refused batch shows a stale holder (a day-old leg, a pid gone while its tree keeps
    the lock) without a second look. As recorded, the drain's way (THE HOLDER RECORD): ``alive`` is
    a signal-0 test of the recorded pid, not the confirmation ``--holders`` reads."""
    now, clock = time.time(), time.monotonic()
    named: list[str] = []
    for index in order:
        path = os.path.join(directory, f"slot.{index}")
        if _is_held(path) is not True:
            continue
        holder = read_holder(path)
        if holder is None:
            named.append(f"slot {index}: held, its holder left no record")
            continue
        try:
            os.kill(holder.pid, 0)
            state = "alive"
        except ProcessLookupError:
            state = "gone: a stale record, or a tree that kept the lock"
        except PermissionError:
            state = "another user's"
        command = printable(shlex.join(holder.command))
        if len(command) > HOLDER_COMMAND:
            command = command[: HOLDER_COMMAND - 3] + "..."
        named.append(f"slot {index}: recorded holder pid {holder.pid} ({state}), taken {span(now - holder.started)} ago,"
                     f" {cap_text(holder, clock)}, for: {command}")
    return "holders: " + ("; ".join(named) if named else "none named")


# THE QUEUE (ludics#1620). The slot wait was a scramble: every waiter polled each second, so a batch
# arriving as a slot freed took it ahead of one that had waited 50 minutes, and on a wave's shared
# leg box four legs at a time kept refusing the rest. Now a waiter keeps its place: from the pass it
# starts to wait for a slot, its waiting record (``WaitingRecord``) carries ``queued`` (when it
# joined), ``order`` (the slots it takes, in the order it tries them) and ``polled`` (its latest
# pass), both on this box's ``time.monotonic()``, one system-wide clock a wall-clock step does not
# move. Each pass gives every live waiter ahead (earlier ``queued``, ties by pid, a batch not yet
# waiting being behind every waiter), in queue order, the first free slot of its ``order`` not
# already given to one before it, and a batch takes only a free slot left over: one per waiter
# ahead is held back, never every slot it could take. What it reads, a fail-closed allowlist: a record
# whose flock is held now (``holders.waiting_files``), in phase ``slot``, whose ``queued`` and
# ``polled`` are finite numbers, ``polled`` within QUEUE_STALE seconds (a waiter stopped, not dead,
# keeps its flock and stops polling), and whose ``order`` is a list of slot indices; any other record
# (an older fleet-worker's, one past HOLDER_READ for its long argv) holds no place, and its batch
# scrambles as before. Its boundary: best-effort fairness, not admission control. A batch's queue
# read and its flock are two steps, so a waiter that joins between them, as the slot frees, can be
# passed once; the cost is the old scramble, never a refusal or a slot over the cap.
# Only slots both want are deferred, so a GPU batch queued for a token never holds back a CPU batch
# from a slot past the tokens. A refused waiter's place goes with its record: the remedy is a wait
# sized for the box (``execution leg``'s LEG_SLOT_WAIT), not a re-queue.
QUEUE_STALE = 30


def queued_ahead(directory: str, mine: tuple[float, int] | None) -> list[tuple[float, int, list[int]]]:
    """The live waiters ahead of this batch (THE QUEUE), in queue order: ``(queued, pid, order)``;
    ``mine`` is this batch's ``(queued, pid)``, None before it waits."""
    now = time.monotonic()
    ahead: list[tuple[float, int, list[int]]] = []
    for pid, path in holders.waiting_files(directory):
        if pid == os.getpid():
            continue
        record = slotrecord.read_object(path)
        if record is None or record.get("phase") != "slot":
            continue
        queued, polled, order = record.get("queued"), record.get("polled"), record.get("order")
        if not (finite(queued) and finite(polled) and isinstance(order, list)):
            continue
        indices = cast(list[Any], order)
        if not all(isinstance(i, int) and not isinstance(i, bool) for i in indices):
            continue
        joined = float(cast(float, queued))
        if now - float(cast(float, polled)) > QUEUE_STALE:
            continue
        if mine is None or (joined, pid) < mine:
            ahead.append((joined, pid, cast(list[int], indices)))
    return sorted(ahead)


def held_back(directory: str, ahead: list[tuple[float, int, list[int]]]) -> set[int]:
    """THE QUEUE's allotment: the free slots the waiters ahead take, one each, in queue order."""
    given: set[int] = set()
    for _, _, order in ahead:
        for index in order:
            # Not held: free, or a slot file not made yet (None), which the waiter's take creates.
            if index not in given and _is_held(os.path.join(directory, f"slot.{index}")) is not True:
                given.add(index)
                break
    return given


def finite(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # a JSON integer past a float's range
        return False


def lane_slot(cap: int, tokens: int, reservation: "Reservation | None", cpu_on_tokens: bool = False) -> int | None:
    """THE SHORT LANE's slot on a box of ``cap`` slots and ``tokens`` GPU tokens, given the slot
    reservation outstanding there (THE RESERVED SLOT, any batch's), or None for no lane.
    ``cpu_on_tokens``: the box is under THE SHARED TOKENS."""
    lane = cap - 1 if cap >= 3 else 2 if cap == 2 and reservation is None else None
    if lane is None or lane <= tokens or cpu_on_tokens:
        return lane
    # A lane past the tokens leaves an ordinary --cpu batch a slot of its own, or yields to it.
    kept = {lane} if reservation is None else {lane, reservation.index}
    return lane if set(range(tokens + 1, cap + 1)) - kept else None


def slots_text(cap: int, tokens: int) -> str:
    """A box's slots, and its tokens where they bind, as a line that says why it has no lane counts them."""
    held = f", {tokens} of them GPU token{'s' if tokens != 1 else ''}" if 0 < tokens < cap else ""
    return f"{cap} slot{'s' if cap != 1 else ''}{held}"


def slot_order(cap: int, tokens: int, cpu: bool, reservation: "Reservation | None", lane: int | None,
               short: bool, cpu_on_tokens: bool = False) -> list[int]:
    """The slots a batch tries, in the order it tries them: THE GPU TOKENS' order, THE RESERVED
    SLOT's filter, then THE SHORT LANE's: an ordinary batch never the lane, a short one the lane first
    when its legal order has it. ``cpu_on_tokens``: the box is under THE SHARED TOKENS."""
    if not tokens:
        order = list(range(1, cap + 1))
    else:
        order = list(range(cap, 0 if cpu_on_tokens else tokens, -1)) if cpu else list(range(1, tokens + 1))
    if reservation is not None:
        # THE RESERVED SLOT: the reservation's batch takes its slot alone, every other batch the rest.
        if reservation.mine:
            return [reservation.index]
        order = [i for i in order if i != reservation.index]
    if lane is None:
        return order
    rest = [i for i in order if i != lane]
    return [lane, *rest] if short and lane in order else rest


def lane_text(box: str, cap: int, tokens: int, lane: int | None, short: bool, order: Sequence[int],
              reservation: "Reservation | None", kept_out: bool) -> str:
    """THE SHORT LANE's clause in a refusal: the class that takes the lane, and whether this batch was it."""
    if lane is None:
        if not short:
            return ""
        why = slots_text(cap, tokens) + (", one reserved for the integration loop" if reservation else "")
        return f"; {box} has no short-batch lane ({why})"
    if short and lane in order:
        return f", the short-batch lane (slot {lane}) included"
    if short and lane <= tokens:
        return f"; the short-batch lane, slot {lane} of {cap}, is a GPU token"
    if short:
        return (f"; the short-batch lane, slot {lane} of {cap}, is no GPU token: a short batch that holds no GPU"
                " declares --cpu")
    if kept_out:
        return (f"; slot {lane} of {cap} is the short-batch lane, which only a batch declaring --short"
                f" (bounded {SHORT_BOUND}s) takes")
    return ""


def short_expired(box: str, bound: int | None) -> str:
    """THE SHORT LANE's line after a --short batch's deadline ended it."""
    return (f"{SLOT_PREFIX} {box}: the batch declared --short, which bounds a batch at {SHORT_BOUND}s (its --deadline"
            f" {bound}s); a batch that needs longer runs without --short")


# A leg supplies its shipped judge. None requests the admission listing, later
# calls receive the remaining queue time and can end the wait before a slot frees.
# Zero requests the final, bounded check at timeout (THE HOLDER'S FACTS).
# An admission listing that could not be read is an Unread, for THE LOOKUP RETRY to judge, whose
# reads give a second argument, their bound.
type LegRead = Callable[..., "list[dict[str, Any]] | Unread"]


def take_slot(box: str, directory: str, cap: int, tokens: int, cpu: bool, wait: int, inhibitor: Guard | None,
              command: Sequence[str], bound: int | None, waiting: "WaitingRecord | None" = None,
              release: Callable[[], None] = lambda: None, reservation: "Reservation | None" = None,
              owed: Callable[[float], str | None] | None = None,
              measuring: Callable[[], str] | None = None, own_checkout: str = "",
              lane: int | None = None, short: bool = False, leg_read: LegRead | None = None,
              cpu_on_tokens: bool = False, logged: batchlog.BatchLine | None = None, words: Sequence[str] = (),
              around: int | None = None,
              confirm: Callable[[], tuple[int, Sequence[str]] | None] | None = None) -> NoReturn:
    """Wait up to ``wait`` seconds for a slot (a GPU token unless ``cpu``), then run the command in it;
    from the first pass that finds none free, under a WaitingRecord (``waiting``, when the window
    wait already keeps one). ``owed`` (THE OWN MEASUREMENT) is asked every ``OWN_POLL`` seconds of
    that wait, given what is left of it: a line it returns refuses the batch, exit ``OWN_STATUS``;
    the deadline is checked before every acquisition, so a late answer never starts the command.
    ``measuring`` (THE HOLDER'S FACTS, registry.py, ludics#1698) is asked once, at a timeout, after
    the wait, and its answer ends the refusal; an empty answer leaves the line as it was. THE
    BOUNDARY: it names the measurements outstanding on the box at the registry read made after the
    wait (``outstanding_at_timeout``), and says so; it does not say which of them, if any, holds a
    slot this batch tried -- the holders clause before it names what holds the slots. No slot is
    taken past the wait's bound, but the read can delay the refusal by up to its own bound
    (``WINDOW_OPEN_CHECK``) when the anchor is slow. ``own_checkout`` (``--own-checkout``, resolved
    by the caller) goes into the holder record, so ``--holders`` can say whose checkout a confirmed
    hold is (ludics#1745), and is the checkout THE TREE LINES read. ``lane`` is THE SHORT LANE's slot (``lane_slot``, resolved by the caller;
    None: no lane), ``short`` whether this batch declared ``--short``, ``cpu_on_tokens`` whether the
    box is under THE SHARED TOKENS. ``logged`` is THE BATCH LOG's, told when the slot is taken.
    ``words`` is what this process was called with, for THE RUN'S FACTS, and ``around`` the open directory of the run it is an inner batch of.
    ``confirm`` (THE CHECK BEFORE THE HOLD and THE DIRECT RELEASE) is asked once, with the slot in hand: a status and lines
    it returns give the slot back and refuse the batch."""
    order = slot_order(cap, tokens, cpu, reservation, lane, short, cpu_on_tokens)
    # The lane as this batch's class sees it: an ordinary batch kept out of a slot of its legal order.
    kept_out = lane is not None and not short and lane in slot_order(cap, tokens, cpu, reservation, None, False,
                                                                             cpu_on_tokens)
    deadline = time.monotonic() + wait
    announced = False
    mine: tuple[float, int] | None = None  # THE QUEUE: this batch's place, once it waits
    asked = time.monotonic()  # THE OWN MEASUREMENT: the admission read was the first ask
    tried = False  # an ownership-aware wait (``owed``) past its first pass: the deadline comes before an acquisition
    ahead: list[tuple[float, int, list[int]]] = []

    def out_of_time(ahead: list[tuple[float, int, list[int]]]) -> NoReturn:
        if logged is not None:
            logged.gave_up()
        if waiting is not None:
            waiting.done()
        release()
        # THE REFUSAL'S HOLDERS, and the waiters ahead that kept this batch from a free slot.
        tail = f"; {holder_ages(directory, order)}"
        if ahead:
            tail += f"; {len(ahead)} waiting batch(es) ahead of this one in the slot queue"
        if measuring is not None:
            tail += measuring()
        if reservation is not None and reservation.mine:
            cli.say(f"{SLOT_PREFIX} REFUSED {box}: slot {reservation.index} of {cap}, reserved by {reservation.holder},"
                    f" busy after {wait}s{tail}")
            raise cli.Exit(1)
        # THE SHORT LANE: the slots counted are this batch's own order; the clause says the class.
        # A --cpu batch beside binding tokens says they are not its, so a token standing free is no surprise
        # (under THE SHARED TOKENS they are, and its own count names them).
        by_class = cpu and tokens > 0
        who = f"{'an ordinary' if kept_out else 'a'}{' --cpu' if by_class else ''} batch"
        may = f" {who} may take ({', '.join(str(i) for i in sorted(order))} of {cap})" if kept_out or by_class else ""
        lane_clause = lane_text(box, cap, tokens, lane, short, order, reservation, kept_out)
        if by_class and not cpu_on_tokens:
            lane_clause += (f"; {f'slots 1-{tokens} are GPU tokens' if tokens > 1 else 'slot 1 is a GPU token'},"
                            " which no --cpu batch takes")
        if reservation is not None and not (tokens and not cpu):
            cli.say(f"{SLOT_PREFIX} REFUSED {box}: all {len(order)} run-time correctness slots{may} busy after {wait}s"
                    f" (slot {reservation.index} of {cap} is reserved for the integration loop by {reservation.holder})"
                    f"{lane_clause}{tail}")
        elif tokens and not cpu:
            spread = (f"an ordinary batch may take (slots {', '.join(str(i) for i in order)} of {cap})" if kept_out
                      else f"(slots 1-{tokens} of {cap})")
            cli.say(f"{SLOT_PREFIX} REFUSED {box}: all {len(order)} GPU tokens {spread} busy"
                    f" after {wait}s; a batch that holds no GPU declares --cpu{lane_clause}{tail}")
        else:
            cli.say(f"{SLOT_PREFIX} REFUSED {box}: all {len(order)} run-time correctness slots{may} busy after {wait}s"
                    f"{lane_clause}{tail}")
        raise cli.Exit(1)

    while True:
        if (owed is not None or leg_read is not None) and tried and time.monotonic() >= deadline:
            # A registry probe can consume the remainder. Ordinary waits keep their last try.
            out_of_time(ahead)
        tried = True
        ahead = queued_ahead(directory, mine)
        deferred = held_back(directory, ahead)
        for index in order:
            if index in deferred:
                continue  # a waiter ahead takes it (THE QUEUE)
            descriptor = os.open(os.path.join(directory, f"slot.{index}"), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(descriptor)
                continue
            # The lock lives on this descriptor, which the command inherits. Nothing releases it
            # afterwards -- the kernel does, when the last process holding it ends.
            os.set_inheritable(descriptor, True)
            if waiting is not None:
                waiting.done()
            release()   # held: the anchor's heartbeat has done its work (THE WAITERS)
            # THE HOLDER RECORD, for a drain waiting on it; its deadline's end once that counts.
            in_lane = index == lane
            batch = None if logged is None else logged.identity()
            taken = record_holder(descriptor, command, bound, own_checkout=own_checkout or None, short=short,
                                  lane=in_lane, batch=batch)
            if confirm is not None and (stop := confirm()) is not None:
                os.close(descriptor)
                for line in stop[1]:
                    cli.say(line)
                raise cli.Exit(stop[0])
            if logged is not None:
                logged.took(index, taken)

            def counting() -> None:
                if bound is not None:
                    record_holder(descriptor, command, bound, time.monotonic() + bound, taken,
                                  own_checkout=own_checkout or None, short=short, lane=in_lane, batch=batch)

            held = f"slot {index} of {cap}"
            if tokens and index <= tokens:
                held += f", GPU token {index} of {tokens}"
            if in_lane:
                held += ", the short-batch lane"
            errline(f"{SLOT_PREFIX} {box}: {held}{',' if in_lane else ''} held for: {shell_line(command)}")
            # The marker a nested `execution slot` (and a runner that takes its own slot) reads.
            os.environ["FLEET_SLOT_HELD"] = f"{box} {index} {cap} {'gpu' if not tokens or index <= tokens else 'cpu'}"
            tree = treestate.TreeLines(f"{SLOT_PREFIX} {box}", own_checkout) if own_checkout else (
                treestate.UnloggedTree() if around is not None else None)
            name = secrets.token_hex(8)
            script: dict[str, object] = {}
            if (around is not None or runfacts.own_run_dir(os.environ)) and (
                    named := runfacts.named_script(command, treestate.tracked)) is not None:
                script = {"file": named[0], **runfacts.script_named(os.environ if around is None else {}, named[1])}

            def inner(**end: int) -> None:
                if around is not None and tree is not None:
                    line = {"batch": name, "command": list(command), "box": box, **script, **tree.facts, **end}
                    with contextlib.suppress(OSError):
                        batchlog.append(runfacts.INNER, line, around)

            def started() -> None:
                counting()
                inner()

            def facts(code: int) -> None:
                read = tree.facts if tree is not None and own_checkout else {"untold": "the batch named no --own-checkout"}
                runfacts.batch_ended(os.environ, words, "slot", {"command": list(command), "box": box, **script, **read})
                inner(exit=code)

            run_command(SLOT_PREFIX, box, command, inhibitor, f"{box} {held}: {' '.join(command)}", bound,
                        on_start=started, expired=short_expired(box, bound) if short else "",
                        tree=tree, logged=logged, facts=facts)
        if leg_read is not None and waiting is not None and (left := deadline - time.monotonic()) > 0:
            try:
                leg_read(left)
            except BaseException:
                waiting.done()
                release()
                raise
        if owed is not None and time.monotonic() - asked >= OWN_POLL and (left := deadline - time.monotonic()) > 0:
            asked = time.monotonic()
            if (line := owed(left)) is not None:
                if waiting is not None:
                    waiting.done()
                release()
                cli.say(line)
                raise cli.Exit(OWN_STATUS)
        if time.monotonic() >= deadline:
            out_of_time(ahead)
        if not announced:
            errline(f"{SLOT_PREFIX} {box}: waiting up to {wait}s for an execution slot; "
                    f"{waiting_holders(directory, order)}")
            errline(f"{SLOT_PREFIX} {box}: {IDLE_LEG_POINTER}")
            announced = True
        if waiting is None:
            waiting = WaitingRecord(directory, command, "slot", "cpu" if cpu else "gpu", short, logged)
        else:
            waiting.phase("slot")
        mine = waiting.queue(order)
        time.sleep(1)


def hold(box: str, inhibitor: Guard | None, why: str, hold_lock: str, marker: str, cap: int,
         command: Sequence[str], deadline: int | None, repeat: float = HOLDER_REPEAT,
         opened: Callable[[], None] | None = None, record: RunRecord | None = None,
         exclusive: bool = False) -> NoReturn:
    """``execution hold``: with a measurement (``hold_lock``), THE DRAIN and the marker's shared lock
    first, then the command under the guard, THE CO-TENANTS recorded before and after it, and THE
    RUN RECORD (``record``) written around it. ``exclusive`` is THE EXCLUSIVE HOLD's."""
    recorder: Recorder | None = None
    nested = False
    taken: list[tuple[int, float]] = []  # THE HOLDER RECORD: each slot drained, and when

    def counting() -> None:
        if deadline is not None:
            expires = time.monotonic() + deadline
            for descriptor, when in taken:
                record_holder(descriptor, command, deadline, expires, when)

    if hold_lock:
        request = marker.split()[1]
        directory = os.path.dirname(hold_lock)
        indices = set(range(1, cap + 1))
        try:
            indices.update(int(name[5:]) for name in os.listdir(directory)
                           if name.startswith("slot.") and name[5:].isdigit() and name[5:].isascii())
        except OSError as exc:
            raise cli.Exit(1, f"{HOLD_PREFIX} REFUSED {box}: cannot list drain directory {shlex.quote(directory)}: {exc}; nothing started")

        def unlocked(what: str, exc: OSError) -> cli.Exit:
            return cli.Exit(1, f"{HOLD_PREFIX} REFUSED {box}: --exclusive, and {what} cannot be locked: {exc}; nothing started,"
                               f" and the window stays open: hold again, or `execution conclude {request} --never-started`")

        # A hold nested in a live hold of this same measurement finds the slots held by its
        # enclosing one, and waiting for them would wait for itself.
        nested = os.environ.get("FLEET_MEASUREMENT_HELD") == marker and _is_held(hold_lock) is True
        if nested:
            if exclusive:
                raise cli.Exit(1, f"{HOLD_PREFIX} REFUSED {box}: --exclusive inside a live hold of {request}, whose slots this"
                                  " one cannot vouch for: give the option to the outer hold; nothing started")
            indices = set[int]()
        for index in sorted(indices):
            try:
                path = os.path.join(directory, f"slot.{index}")
                descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
                drain_slot(box, request, path, descriptor, index, repeat)
                os.set_inheritable(descriptor, True)
                # No earlier taker's record outlives the take. While the drain goes on, nothing bounds
                # this hold: its --deadline starts with its command, after the drain.
                taken.append((descriptor, record_holder(descriptor, command, None)))
            except OSError as exc:
                if exclusive:
                    raise unlocked(f"slot {index}", exc)
                errline(f"{HOLD_PREFIX} {box}: WARNING: slot {index} is not held for the measurement, so a batch"
                        f" may run beside it -- {exc}")
        # The measurement's marker and the lock that proves it live: SHARED, so a second hold of the
        # same measurement is not refused, and inherited by the whole command tree. Fail-open. THE EXCLUSIVE
        # HOLD's is not shared: only a hold nested in it goes on without the lock, which its outer one keeps.
        try:
            descriptor = os.open(hold_lock, os.O_CREAT | os.O_RDWR, 0o644)
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            try:
                fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
            except BlockingIOError:
                if not nested:
                    errline(f"{HOLD_PREFIX} {box}: measurement {request} waits for {hold_lock}, which another hold has")
                    fcntl.flock(descriptor, mode)
            os.set_inheritable(descriptor, True)
        except OSError as exc:
            if exclusive:
                raise unlocked("the measurement's own lock", exc)
            errline(f"{HOLD_PREFIX} {box}: WARNING: no measurement marker, so an `execution slot`"
                    f" inside this hold is refused -- cannot lock {hold_lock}: {exc}")
        else:
            os.environ["FLEET_MEASUREMENT_HELD"] = marker
            errline(f"{HOLD_PREFIX} {box}: measurement {request} held; an `execution slot` inside it runs"
                    " under this hold")
        # THE CO-TENANTS: every hold records its own pair, a nested one too, since nothing bounds
        # its life by its enclosing hold's (a backgrounded nested hold outlives it).
        recorder = Recorder(box, request, directory, os.getpgrp() if nested else None)
    if opened is not None and not nested:
        opened()
    run_command(HOLD_PREFIX, box, command, inhibitor, why, deadline, recorder=recorder, on_start=counting, record=record)


class Recorder:
    """THE CO-TENANTS (``cotenants.py``) of one hold: the opening snapshot is TAKEN before the
    command starts (``prepare``: nothing of the hold's tree runs yet, and the command's deadline is
    not yet counting) and WRITTEN once it has started (``opened``, an append, instant), so a command
    that cannot be started leaves no record; the closing one once its leader has ended. Fail-open,
    and loudly: a record that cannot be written is a WARNING, never a refused measurement."""

    def __init__(self, box: str, request: str, directory: str, enclosing: int | None) -> None:
        self.box, self.request, self.enclosing = box, request, enclosing
        self.path = cotenants.record_path(directory, request)
        self.label = f"{HOLD_PREFIX} {box}: measurement {request}"
        self.first: dict[str, Any] | None = None

    def snap(self, event: str, pgid: int | None) -> dict[str, Any] | None:
        try:
            return cotenants.snapshot(os.environ, event, self.request, self.box, os.getpid(), pgid,
                                      enclosing=self.enclosing)
        except Exception as exc:  # a snapshot is evidence, and never stops the measurement
            errline(f"{self.label}: WARNING: no GPU co-tenant snapshot {event} -- {exc!r}")
            return None

    def write(self, line: dict[str, Any]) -> None:
        # Called inside group.run while the command runs (the opening line): nothing raised here
        # may leave the command unwaited for.
        try:
            cotenants.append(self.path, line)
        except Exception as exc:
            errline(f"{self.label}: WARNING: the GPU co-tenants {line.get('event')} are not recorded for the"
                    f" conclusion, only said here -- {self.path}: {exc}")

    def prepare(self) -> None:
        self.first = self.snap("opened", None)

    def opened(self, pgid: int) -> None:
        if self.first is not None:
            self.write(self.first)
            errline(f"{self.label}: {cotenants.opened_line(self.first)}")

    def closed(self, pgid: int) -> None:
        line = self.snap("closed", pgid)
        if line is not None:
            self.write(line)
            errline(f"{self.label}: {cotenants.closed_line(line)}")


def inhibitor_path(cfg: Config) -> Guard | None:
    """The systemd-inhibit this box would take the guard with, else its caffeinate (macOS), or
    None for none."""
    if found := shutil.which(cfg.inhibit):
        return Guard(found, mac=False)
    if found := shutil.which(cfg.caffeinate):
        return Guard(found, mac=True)
    return None


# --- the commands ---------------------------------------------------------------------------------

SLOT_USAGE = (
    "execution slot [--bg <parent>] [--wait <seconds>] [--wait-window[=<seconds>]] [--cpu|--gpu] [--deadline <seconds>]"
    " [--short] [--reserved <id>] [--own-checkout <dir>] [--request <id>]"
    " -- <command> [args...]"
    " | execution slot --probe"
    " | execution slot --holders"
    " | execution slot --idle-leg <runs parent>"
)
# THE IDLE LEG's one fixed sentence in the wait's output: a pointer, no lookup.
IDLE_LEG_POINTER = ("a standing leg of yours on another box may be idle: from your worktree,"
                    " `execution slot --idle-leg <your runs parent>` names one no run of yours appears to hold")
WINDOW_OPEN_CHECK = 15  # the final pending-window read and a slot wait's timeout read; ending a late one adds 1s
WINDOW_WAIT = 3600  # a bare --wait-window's bound behind a measurement that records no deadline
BY_DEADLINE: Literal["deadline"] = "deadline"  # a bare --wait-window: the window's own deadline (#737)
type WindowBound = int | Literal["deadline"]  # --wait-window=<seconds>, or bare
WINDOW_PROGRESS = 60  # seconds between the lines that say a waiting batch is still waiting
OWN_STATUS = 5  # THE OWN MEASUREMENT: --own-checkout's refusal, the command never run
OWN_POLL = 15  # seconds between THE OWN MEASUREMENT's registry reads while a batch waits for a free slot
HOLD_USAGE = (
    "execution hold [--why <text>] [--request <id> [--worktree <dir> --rev <sha|branch> [--checkout <dir>]"
    " [--reads-no-config]]]"
    " [--deadline <seconds>] [--record <dir>] [--exclusive] -- <command> [args...]"
)


@dataclass(frozen=True)
class SlotArgs:
    wait: int
    kind: str  # "", "--cpu" or "--gpu"
    probe: bool
    bg: str
    command: list[str]
    window_wait: WindowBound | None = None  # --wait-window's bound; None: refuse at once under a measurement
    deadline: int | None = None
    holders: bool = False  # --holders (ludics-lite#639): list who holds this box's slots, take nothing
    idle_leg: str = ""  # --idle-leg <runs parent> (THE IDLE LEG): name the worker's idle standing legs, take nothing
    reserved: str = ""  # --reserved <id> (THE RESERVED SLOT): the slot reservation this batch runs under
    own_checkout: str = ""  # --own-checkout <dir> (THE OWN MEASUREMENT): whose worker's measurement it never waits for, and the tree its log records
    short: bool = False  # --short (THE SHORT LANE): may take the lane, and ``deadline`` is at most SHORT_BOUND
    request: str = ""  # --request <id> (THE RUN'S BINDING): the reservation this bg-run.sh run belongs to


def parse_deadline(verb: str, args: list[str], i: int) -> int:
    """``--deadline <seconds>`` at ``args[i]``: a positive whole number (THE DEADLINE, group.py)."""
    if i + 1 >= len(args) or not re.fullmatch(r"[0-9]+", args[i + 1]) or int(args[i + 1]) < 1:
        die(f"execution {verb}: --deadline takes a positive whole number of seconds")
    return int(args[i + 1])


def parse_slot(args: list[str]) -> SlotArgs:
    if args and args[0] == "--holders":
        # A read of the box's locks, taking none: it takes no option, so no word is accepted and
        # then ignored (a --probe line's options are a runner's, the holders' have no such caller).
        if len(args) > 1:
            die("execution slot: --holders takes no other word; it runs nothing")
        return SlotArgs(600, "", False, "", [], holders=True)
    if args and args[0] == "--idle-leg":
        # A query, like --holders: one absolute directory, no other word.
        if len(args) != 2 or not os.path.isabs(args[1]):
            die("execution slot: --idle-leg takes one word, the absolute directory your bg-run.sh runs are under;"
                " it runs nothing")
        return SlotArgs(600, "", False, "", [], idle_leg=args[1])
    wait, kind, probe, bg, reserved, own_checkout, short, request = 600, "", False, "", "", "", False, ""
    deadline: int | None = None
    window_wait: WindowBound | None = None
    wait_text = "600"
    i = 0
    command: list[str] = []
    while i < len(args):
        arg = args[i]
        if arg == "--probe":
            probe = True
        elif arg == "--holders":
            die("execution slot: --holders takes no other word; it runs nothing")
        elif arg == "--idle-leg":
            die("execution slot: --idle-leg takes one word, the absolute directory your bg-run.sh runs are under;"
                " it runs nothing")
        elif arg == "--bg":
            if i + 1 >= len(args) or not args[i + 1]:
                die("execution slot: expected a parent directory for --bg")
            bg = args[i + 1]
            i += 1
        elif arg == "--wait":
            if i + 1 >= len(args):
                die("execution slot: expected value for --wait")
            wait_text = args[i + 1]
            if not re.fullmatch(r"[0-9]+", wait_text):
                die("execution slot: --wait takes a whole number of seconds")
            wait = int(wait_text)
            i += 1
        elif arg == "--deadline":
            deadline = parse_deadline("slot", args, i)
            i += 1
        elif arg == "--own-checkout":
            if i + 1 >= len(args) or not os.path.isabs(args[i + 1]):
                die("execution slot: --own-checkout takes the absolute checkout the batch is its worker's from")
            own_checkout = args[i + 1]
            i += 1
        elif arg == "--reserved":
            if i + 1 >= len(args) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args[i + 1]):
                die("execution slot: --reserved takes the slot reservation's request id")
            reserved = args[i + 1]
            i += 1
        elif arg == "--request":
            if i + 1 >= len(args) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args[i + 1]):
                die("execution slot: --request takes the request id of the reservation the run belongs to")
            request = args[i + 1]
            i += 1
        elif arg == "--short":
            short = True
        elif arg == "--wait-window":
            window_wait = BY_DEADLINE
        elif arg.startswith("--wait-window="):
            # Its value only after `=`: a bare `--wait-window` is the flag, so the next word is never
            # taken for a bound it was not meant as.
            if not re.fullmatch(r"[0-9]+", arg[len("--wait-window=") :]):
                die("execution slot: --wait-window takes a whole number of seconds, as --wait-window=<seconds>")
            window_wait = int(arg[len("--wait-window=") :])
        elif arg in ("--cpu", "--gpu"):
            if kind and kind != arg:
                die("execution slot: --cpu and --gpu are exclusive")
            kind = arg
        elif arg == "--":
            command = args[i + 1 :]
            break
        else:
            die(SLOT_USAGE)
        i += 1
    if probe and bg:
        die("execution slot: --probe takes no --bg; it runs nothing")
    if probe and deadline is not None:
        die("execution slot: --probe takes no --deadline; it runs nothing")
    if probe and reserved:
        die("execution slot: --probe takes no --reserved; it runs nothing")
    if probe and own_checkout:
        die("execution slot: --probe takes no --own-checkout; it runs nothing")
    if probe and request:
        die("execution slot: --probe takes no --request; it runs nothing")
    if probe and short:
        die("execution slot: --probe takes no --short; it runs nothing")
    if short and reserved:
        die("execution slot: --short and --reserved are exclusive: a reserved batch takes its reserved slot alone")
    if short:
        # THE SHORT LANE: the declaration is a bound, resolved once every option is read.
        if deadline is None:
            deadline = SHORT_BOUND
        elif deadline > SHORT_BOUND:
            die(f"execution slot: --short bounds a batch at {SHORT_BOUND}s, and --deadline {deadline} exceeds it:"
                " drop --short for a longer batch, or give a --deadline within the bound")
    if not probe and not command:
        die("execution slot: a command to hold the slot around is required, after --")
    return SlotArgs(wait, kind, probe, bg, command, window_wait, deadline, reserved=reserved, own_checkout=own_checkout,
                    short=short, request=request)


def measurement_records(records: list[dict[str, Any]], box: str) -> list[dict[str, Any]]:
    """The outstanding measurements on ``box``, a window or not."""
    return [
        r
        for r in records
        if r.get("state") != "concluded"
        and field(r, "request", "execution_host") == box
        and field(r, "request", "kind") == "measurement"
    ]


def outstanding_measurements(records: list[dict[str, Any]], box: str, window_only: bool) -> str:
    ids = [
        str(r.get("request_id"))
        for r in measurement_records(records, box)
        if not window_only or r.get("window") is True
    ]
    return ", ".join(ids)


@dataclass(frozen=True)
class Voice:
    """Who is waiting, in ``await_measurements``' lines: the slot itself, or a caller that waits
    before it reaches one (``execution leg``, ludics-lite#666), whose lines are its own."""

    prefix: str  # what every line starts with
    proceed: str  # said once nothing holds the box any more
    refused: str  # what a refusal at the bound adds: what did not happen
    subject: str = "batch"  # whose --wait a long window exceeds
    unread: int = 4  # the status when the anchor answered and its registry was not read (THE STATUSES)
    elsewhere: str = "run the batch on another box (a standing leg, or an EXECUTION_REQUEST)"


SLOT_VOICE = Voice(SLOT_PREFIX, "taking a slot", "no slot taken")


@dataclass(frozen=True)
class Ended:
    """What a caller's ``holders`` returns when the read is the wait's answer but the box is not free
    for it (ludics#710): ``execution leg``'s own record concluded or gone mid-wait, which nothing
    will restore. ``await_measurements`` hands back that read, ``records``, without saying the box
    is free (its ``voice.proceed``): the caller judges the read, and refuses."""

    records: list[dict[str, Any]]


@dataclass(frozen=True)
class Unread:
    """The anchor's registry could not be read: the lines a refusal prints, and its status."""

    rc: int
    lines: tuple[str, ...]
    reason: str  # bounded admission diagnostic, separate from refusal advice
    retry_for: float = 0.0  # THE LOOKUP RETRY's bound where this box found no address for the anchor's name, else 0


# wake-lab.sh's anchor allowlist (its `--wait` check of WAKE_LAB_ANCHOR), restated as the boundary
# of the retry line below: the wake command is offered only for an anchor wake-lab accepts, and
# any other spelling (an IPv6 literal, a scoped one) gets the retry advice without it. Fail-closed:
# a spelling this does not match is never handed a command that would refuse it.
WAKE_LAB_ANCHOR = re.compile(r"[A-Za-z0-9._@][A-Za-z0-9._@-]*")


def unreachable_lines(anchor: str, caller: str, voice: Voice = SLOT_VOICE, unread: object = None) -> tuple[str, ...]:
    """The UNREACHABLE refusal: the registry line, then why a freshly woken box may only need a retry.
    ``caller`` is the box whose ssh to the anchor failed, or empty where this host has no fleet name;
    ``unread`` the read's Done. A name ssh refused gets the same retry: a freshly woken box's resolver
    may be up later than its sshd."""
    box = shlex.quote(caller) if caller else "<box>"
    word = "UNRESOLVED" if unresolved(unread) else "UNREACHABLE"
    retry = (f"{voice.prefix} {word} {anchor}: a box woken in the last few minutes may only need its"
             f" ssh to {anchor} to come up; retry in a minute")
    if WAKE_LAB_ANCHOR.fullmatch(anchor):
        retry += (f" (on a native-Linux or macOS box, WAKE_LAB_ANCHOR={anchor} wake-lab.sh --wait {box} waits for that"
                  " leg; it does not ask a WSL guest's)")
    else:
        retry += ", once its route to the anchor is up"
    return (not_reached(unread, voice.prefix, anchor, f": registry unread, {voice.refused}"), retry)


def read_registry(cfg: Config, box: str, voice: Voice = SLOT_VOICE,
                  waiter: dict[str, Any] | None = None, *, timeout: float | None = None,
                  owned: bool = False) -> list[dict[str, Any]] | Unread:
    done = listing(cfg, waiter, timeout=timeout, owned=owned)
    if done.unreachable:
        # Refused at once, never retried here (a batch's admission alone asks again, and only after a
        # failed lookup: THE LOOKUP RETRY): later in a box's uptime an anchor that does not
        # answer is the answer. The first minute after a wake is the exception (ludics-lite#617):
        # the box's sshd answers before its own ssh to the anchor does, so the second line tells
        # the caller that a retry may be all it needs, and -- for an anchor wake-lab accepts, on a
        # native-Linux or macOS box -- that `wake-lab.sh --wait` waits for it. The command names this
        # anchor, this box's spelling of it, as WAKE_LAB_ANCHOR wants: wake-lab's own default
        # (mac-studio) is FLEET_ANCHOR's default, not whatever this one is. The box it names is this
        # host, whose ssh failed: a leg's ``box`` is its execution host, which made no read here.
        return Unread(4, unreachable_lines(cfg.anchor, cfg.local_box, voice, done),
                      f"anchor {shlex.quote(cfg.anchor)} {'unresolved' if done.unresolved else 'unreachable'}",
                      retry_for=LOOKUP_WAIT if getattr(done, "lookup_failed", False) else 0.0)  # an older transport's has none
    if done.rc != 0:
        # Only the first line can prove that a bg-run never launched its batch.
        line = f"{voice.prefix} REFUSED {box}: the anchor's registry could not be read"
        detail = substitution(done.out)
        return Unread(voice.unread, (line, detail) if detail else (line,), f"registry read failed (exit {done.rc})")
    records = records_of(done.out)
    if records is None:
        return Unread(voice.unread, (f"{voice.prefix} REFUSED {box}: the anchor's registry did not parse",),
                      "registry data did not parse")
    return records


LOOKUP_WAIT = 60.0
LOOKUP_POLL = 10.0


def past_lookup(cfg: Config, box: str, read: Callable[[float | None], list[dict[str, Any]] | Unread]) -> list[dict[str, Any]] | Unread:
    """THE LOOKUP RETRY (the header) over ``read``, an admission read given its bound in seconds (None: its own)."""
    start, reads, left = time.monotonic(), 0, None
    while True:
        got, reads = read(left), reads + 1
        if not isinstance(got, Unread) or (reads == 1 and not got.retry_for):
            return got
        spent = time.monotonic() - start
        pause = min(LOOKUP_POLL, got.retry_for / 6)  # a bound of a few seconds is asked within too
        if spent + pause < got.retry_for:
            if reads == 1:
                errline(f"{SLOT_PREFIX} {box}: no address was found for the name of the anchor {shlex.quote(cfg.anchor)};"
                        f" asking again for up to {int(got.retry_for)}s")
            time.sleep(pause)
            spent = time.monotonic() - start  # read again: a sleep may end late, past the bound
            if (left := got.retry_for - spent) > 0:
                continue
        tried = (f"{SLOT_PREFIX} {box}: tried for {int(spent)}s ({reads} read{'s' if reads > 1 else ''}), since no address"
                 f" was found for the name of the anchor {shlex.quote(cfg.anchor)}")
        return replace(got, lines=(*got.lines, tried))


def describe_measurement(box: str, record: dict[str, Any], prefix: str = SLOT_PREFIX) -> str:
    """Which measurement holds the box, and whose: one line, said once per measurement waited for.
    A holder with no ``request`` is one a caller knows only by id (``execution leg``'s suspending
    window, absent from a read), said so."""
    what = "measurement window" if record.get("window") is True else "measurement"
    if "request" not in record:
        return (f"{prefix} {box}: {what} {jq_text(record.get('request_id'))} holds {box} (its record is not in"
                " this read of the registry)")
    # Free text one line (registry.py's one_line): a line break would split the line before its facts.
    owner = one_line(jq_text(record.get("coordinator")))
    worker = one_line(jq_text(field(record, "request", "worker")))
    # A request without an issue (ludics-lite#664: a post-wave task, an integration run) is named by its purpose.
    issue = one_line(jq_text(field(record, "request", "issue") or field(record, "request", "purpose")))
    since = jq_text(record.get("created_at"))
    due = deadline_of(record)
    end = "no expected end is recorded" if due is None else f"due to conclude by {jq_text(record.get('deadline_at'))}"
    return (
        f"{prefix} {box}: {what} {jq_text(record.get('request_id'))} holds {box} (coordinator {owner};"
        f" {worker} for {issue}; reserved {since}; {end})"
    )


def facts_line(box: str, record: dict[str, Any], prefix: str = SLOT_PREFIX) -> str:
    """THE HOLDER'S FACTS (registry.py, ludics#1698) in a wait, on a line of their own: built only
    from the registry record's fields (escaped by ``holder_facts``), never spliced into a line that
    carries a command or other free text. A holder known only by its id (``execution leg``'s
    suspending window, absent from a read) says that id and nothing inferred."""
    if "request" not in record:
        return f"{prefix} {box}: window facts: {one_line(jq_text(record.get('request_id')))}: no recorded window facts"
    return f"{prefix} {box}: window facts: {holder_facts(record)}"


def facts_of(records: list[dict[str, Any]]) -> str:
    """THE HOLDER'S FACTS (registry.py, ludics#1698) of each measurement a refusal names, as clauses
    of their own after its words: empty for none."""
    return "".join(f"; {holder_facts(record)}" for record in records)


def deadline_of(record: dict[str, Any]) -> datetime | None:
    """THE WINDOW'S DEADLINE (ludics-lite#737, the registry's header): when the measurement is due to
    be concluded, as its record's ``deadline_at`` says on the anchor's clock; None when it records
    none, or none that is an ISO 8601 time with a zone."""
    text = record.get("deadline_at")
    if not isinstance(text, str):
        return None
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


def deadline_left(record: dict[str, Any]) -> int | None:
    """The seconds the listing says are left to the measurement's deadline, by the anchor's own clock
    (its ``deadline_left``, ludics-lite#737), so no clock here is compared with the anchor's; None
    when it gives none, or a record that names no readable deadline."""
    left = record.get("deadline_left")
    return left if type(left) is int and left >= 0 and deadline_of(record) is not None else None


def window_cutoff(holding: list[dict[str, Any]]) -> tuple[int, str]:
    """A bare ``--wait-window``'s give-up (ludics-lite#737), frozen when the wait starts, in whole
    seconds from then: the latest of each measurement's time left to its deadline as the listing
    that found the box held gave it (``deadline_left``, by the anchor's clock), or ``WINDOW_WAIT``
    for one that gives none; and what the lines say it is. A deadline already past
    gives up at once. A pending window follows its raises and first hold opening in await_measurements.
    Windows that open later do not move it: a waiter's bound runs across
    back-to-back windows, and the gap is where it gets out. The boundary: the time left is counted
    from when that listing reached this process, so the cutoff falls after the recorded deadline by
    the read's return latency (seconds over ssh). That errs only toward waiting longer for the
    window's conclusion: the batch is still admitted only on a read that finds the box free."""
    cutoff, said = WINDOW_WAIT, "--wait-window"
    candidates: list[tuple[int, str]] = []
    for record in holding:
        left = deadline_left(record)
        if left is None:
            candidates.append((WINDOW_WAIT, "--wait-window"))
        else:
            candidates.append((left,
                               f"--wait-window, to measurement {jq_text(record.get('request_id'))}'s deadline"
                               f" {jq_text(record.get('deadline_at'))}"))
    if candidates:
        cutoff, said = max(candidates, key=lambda candidate: candidate[0])
    return cutoff, said


def unopened(record: dict[str, Any]) -> bool:
    """A window that records its hold's opening and has none yet; never one from before that field."""
    return "hold_opened_at" in record and record["hold_opened_at"] is None


def still_needs(record: dict[str, Any]) -> int | None:
    """THE LONG WAIT (the header): the seconds a measurement still needs, its whole budget while its hold
    has not opened and its listed time left after; None where the record does not say, or is past due."""
    # A leg can still be waiting for its record's restoration beside a concluded window.
    if record.get("state") == "concluded":
        return None
    left = deadline_left(record)
    if not left:
        return None
    budget = record.get("deadline")
    return budget if unopened(record) and type(budget) is int else left


def wait_out(record: dict[str, Any], poll: float) -> int:
    """The explicit ``--wait-window=<seconds>`` THE LONG WAIT's line names, which no opening moves: the time
    left, or, while the hold has not opened, the registry's launch allowance and the whole budget from
    now; and three polls more, since an exact bound admits nothing once it is spent. Advice, under one
    model (ludics#1715): each registry read returns within a poll interval. A read asked just before the
    window concludes then takes one interval at most, the sleep after it another, and the read that sees
    the conclusion the third, so a window concluded by its deadline is read as concluded. Slower reads,
    or a window that overruns, may still meet the cutoff's ordinary refusal."""
    needs = still_needs(record) or 0
    return needs + (WINDOW_START_WAIT if unopened(record) else 0) + math.ceil(3 * poll)


def window_poll(cfg: Config) -> float:
    """``FLEET_SLOT_WINDOW_POLL``: the seconds between a window wait's reads (15)."""
    try:
        return max(float(cfg.env.get("FLEET_SLOT_WINDOW_POLL", "15")), 0.1)
    except ValueError:
        return 15.0


def waiter_of(cfg: Config, command: Sequence[str], **where: str) -> dict[str, Any]:
    """The heartbeat a window wait's reads carry (THE WAITERS): ``where`` is ``box=`` or, for a leg
    that learns its box from the read, ``request=``; fresh for three polls' worth (at least 30 s),
    so the heartbeat of the read that finds the box free outlasts the moment it takes to get its slot."""
    return {**where, "id": waiter_id(cfg), "command": " ".join(command)[:300],
            "ttl": min(max(30, math.ceil(3 * window_poll(cfg))), 3600)}


def release_waiter(cfg: Config, waiter: dict[str, Any] | None) -> None:
    """Tell the anchor this waiter no longer needs the gap (THE WAITERS), and never wait for the
    answer: best effort, since a heartbeat that is not released expires, and nothing may wait on an
    anchor that stopped answering (ssh gives one about two minutes) -- not a slot just taken, which
    would sit idle, nor a refusal past its bound, nor a leg on its way to its box. A double fork, so
    nothing is left for this process to reap; the grandchild closes every descriptor it inherited
    before it asks -- a slot's lock among them, which it must never hold past the batch, and the
    batch's output pipes, whose reader would otherwise wait for it."""
    if waiter is None:
        return
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        child = os.fork()
    except OSError:
        return  # the heartbeat expires
    if child:
        with contextlib.suppress(ChildProcessError):
            os.waitpid(child, 0)
        return
    try:
        if os.fork() == 0:
            os.setsid()
            os.closerange(3, 65536)  # the slot flock, the batch's pipes: all of it
            devnull = os.open(os.devnull, os.O_RDWR)
            for target in (0, 1, 2):
                os.dup2(devnull, target)
            listing(cfg, {"id": waiter["id"], "done": True})
    except BaseException:
        pass
    os._exit(0)


def waiter_id(cfg: Config) -> str:
    """This waiter's id on the anchor (THE WAITERS): where it runs and its pid, in the registry's
    id alphabet."""
    origin = re.sub(r"[^A-Za-z0-9._-]", "-", cfg.local_box or socket.gethostname().split(".")[0] or "host")
    return f"{origin if origin[:1].isalnum() else 'host'}-{os.getpid()}"


class WaitingRecord:
    """THE WAITING RECORD (ludics-lite#719): ``<slot directory>/waiting.<pid>``, one JSON object
    (``pid``, ``command``, ``argv``, ``since``, ``phase`` -- ``window`` while it waits out a
    measurement, ``slot`` while it waits for a free slot -- and ``kind``, the slot it asks for, and ``short``, whether it declared ``--short`` (THE SHORT
    LANE), and ``batch``, which batch it is (batchlog.py's THE IDENTITY), left out where a reader's limit has no room for it; in phase ``slot``, THE QUEUE's ``queued``, ``order`` and ``polled`` too), flocked by this process for as long as it waits. ``command`` is text for a person, the words
    joined with no quoting and cut to 300 characters; ``argv`` is those words whole, for a reader
    that has to tell them apart (``holders.waiting_records``: a merge build's PR is its last word).
    ``slot --holders`` lists a record only while its flock is held,
    so a waiter that died leaves nothing listed, and the kernel is what says so. It is written to a
    temporary name, locked, and only then renamed into place, so a ``waiting.<pid>`` that is not
    locked is one whose owner has gone, and the next waiter removes it. ``done`` removes the record
    and releases it before the batch runs or is refused: the descriptor is not inherited, but this
    process outlives its command as its parent, and would otherwise hold it for the whole batch."""

    def __init__(self, directory: str, command: Sequence[str], phase: str, kind: str, short: bool = False,
                 logged: batchlog.BatchLine | None = None) -> None:
        self.path = os.path.join(directory, f"waiting.{os.getpid()}")
        self.fields: dict[str, Any] = {"pid": os.getpid(), "command": " ".join(command)[:300],
                                       "argv": list(command),
                                       "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "kind": kind,
                                       "short": short}
        if logged is not None:
            self.fields["batch"] = logged.identity()
        self.descriptor: int | None = None
        self.written = 0  # bytes of the record's text in the file (``write``)
        try:
            os.makedirs(directory, exist_ok=True)
            for name in os.listdir(directory):
                # A record whose owner has gone; or a temporary one a waiter killed between its
                # creation and its rename left, once it is old enough not to be one about to be locked.
                path = os.path.join(directory, name)
                with contextlib.suppress(OSError):
                    stale = name.startswith("waiting.") or (
                        name.startswith(".waiting-") and time.time() - os.lstat(path).st_mtime > 60)
                    if stale and holders.held_now(path) is False:
                        os.unlink(path)
            descriptor, temporary = tempfile.mkstemp(prefix=".waiting-", dir=directory)
            os.fchmod(descriptor, 0o644)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            self.descriptor = descriptor
            self.phase(phase)
            os.rename(temporary, self.path)
        except OSError as exc:
            # A trace for a person, never a gate: a batch is not refused for want of one.
            errline(f"{SLOT_PREFIX}: no waiting record in {directory} ({exc.strerror or exc}); --holders will not list"
                    " this batch while it waits")
            self.done()

    def phase(self, phase: str) -> None:
        if self.descriptor is None or phase == self.fields.get("phase"):
            return
        self.fields["phase"] = phase
        self.write()

    def queue(self, order: Sequence[int]) -> tuple[float, int] | None:
        """THE QUEUE: this waiter's place (joined at its first call, kept after), its slots, and this
        pass's ``polled``; the place, or None when no record could be written (it then holds none)."""
        now = time.monotonic()
        self.fields.setdefault("queued", now)
        self.fields["order"] = list(order)
        self.fields["polled"] = now
        self.write()
        return (float(self.fields["queued"]), os.getpid()) if self.descriptor is not None else None

    def write(self) -> None:
        if self.descriptor is None:
            return
        # ASCII-escaped, as the holder record is: an argument's undecodable bytes reach Python as lone
        # surrogates, which a UTF-8 encode would refuse.
        # One pwrite over the old text, never a truncate first: a reader of THE QUEUE then never finds
        # the record empty between the two, and blanks pad a shorter text (JSON ignores them).
        text = slotrecord.record_text(self.fields, (",", ":"))[:-1]
        text = text.ljust(self.written - 1) + b"\n"
        with contextlib.suppress(OSError):
            os.pwrite(self.descriptor, text, 0)
            self.written = len(text)

    def done(self) -> None:
        if self.descriptor is None:
            return
        with contextlib.suppress(OSError):
            os.unlink(self.path)
        os.close(self.descriptor)
        self.descriptor = None


def await_measurements(cfg: Config, box: str, records: list[dict[str, Any]], bound: WindowBound,
                       command: Sequence[str], voice: Voice = SLOT_VOICE,
                       holders: Callable[[list[dict[str, Any]]], list[dict[str, Any]] | Ended] | None = None,
                       registered: bool = False, patience: int | None = None, *, cutoff: float | None = None,
                       waiter_id_override: str | None = None) -> list[dict[str, Any]] | int:
    """``--wait-window`` (ludics-lite#557): block until no measurement is outstanding on ``box``,
    re-reading the registry every ``FLEET_SLOT_WINDOW_POLL`` seconds (15), for at most ``bound``
    seconds -- or, for a bare ``--wait-window`` (``BY_DEADLINE``), until ``window_cutoff`` -- the
    registry it last read, or the refusal's status. A measurement on another box is
    not this box's (``measurement_records``), so it never blocks. Each measurement waited for is
    named once, and a line every ``WINDOW_PROGRESS`` seconds says the batch is still waiting.
    ``execution leg`` waits here too, on the agent host for its execution host's box, in its own
    ``voice``, with ``holders`` (what holds the box in a registry read; the box's measurements when
    not given) adding the window its record is still suspended by (ludics-lite#666), or ending the
    wait on a read that answers it otherwise (``Ended``, ludics#710): that read is handed back, and
    the line saying nothing holds the box is not said. ``patience``: the batch's ``--wait``, past which a
    bare wait is refused at once (THE LONG WAIT); None for a caller that is not. ``waiter_id_override``
    is the id the caller registered under, and nothing else. Every read of the wait is this process's
    to end (``execution.listing``'s ``owned``). A returning leg gives, for an explicit wait, the monotonic cutoff
    taken before re-listing. Keep the fractional remainder even for a one-second wait."""
    poll = window_poll(cfg)
    # THE WAITERS (ludics-lite#719): every read in the wait tells the anchor this batch waits for the
    # box. ``registered`` says the read that found the box held already did (the caller's, made with
    # ``waiter_of``); otherwise the first read here is at once, so a window opened before the first
    # poll would be due sees this waiter too.
    waiter = waiter_of(cfg, command, box=box)
    if waiter_id_override is not None:
        waiter["id"] = waiter_id_override

    def reread(timeout: float | None = None) -> list[dict[str, Any]] | Unread:
        return read_registry(cfg, box, voice, waiter, timeout=timeout, owned=True)

    beat = not registered
    start = time.monotonic()
    # The bound in whole seconds, said as it is: never read back off the monotonic clock, where
    # (start + 30) - start can come to 29.99... (round 4 of #771's CI).
    def holding_in(read: list[dict[str, Any]]) -> list[dict[str, Any]] | Ended:
        return holders(read) if holders is not None else measurement_records(read, box)

    first = holding_in(records)
    if isinstance(first, Ended):
        return first.records
    if bound == BY_DEADLINE:
        shown, said = window_cutoff(first)
    else:
        shown, said = bound, "--wait-window"
    deadline = start + shown if cutoff is None else cutoff
    # Each original blocker keeps its own clock: opening or raising one must not restart another's
    # hour, or import a later window from a subsequent read.
    cutoffs = {jq_text(r.get("request_id")): (start + left, reason)
               for r in first for left, reason in [window_cutoff([r])]} if bound == BY_DEADLINE else {}
    # The original windows whose bound can still move, each with the budget last read (None: none yet).
    pending = {jq_text(r.get("request_id")): r.get("deadline") for r in first
               if r.get("window") is True and ("deadline" not in r or unopened(r))} if bound == BY_DEADLINE else {}
    progress = start + WINDOW_PROGRESS
    named: set[str] = set()
    unread: Unread | None = None
    late_holding: list[dict[str, Any]] | Ended | None = None
    # When ``records`` and ``late_holding`` were read: a refusal's countdown is aged from its read.
    read_at = late_at = start

    def refresh_bounds(holding: list[dict[str, Any]]) -> bool:
        """The cutoff moved by each original window whose hold opened, or whose budget was raised before
        it did (THE WINDOW WAIT, the header); whether any moved."""
        def moved(record: dict[str, Any]) -> bool:
            identity = jq_text(record.get("request_id"))
            # A record whose time left does not read moves nothing: no fresh hour for an unreadable bound.
            if identity not in pending or deadline_left(record) is None:
                return False
            if record.get("hold_opened_at") is not None:
                return True
            # Larger only: a read older than the last one judged (``records``, after a late read) is no raise.
            budget, seen = record.get("deadline"), pending[identity]
            return type(budget) is int and (seen is None or budget > seen)

        changed = [r for r in holding if moved(r)]
        if not changed:
            return False
        nonlocal deadline, shown, said
        now = time.monotonic()
        for record in changed:
            identity = jq_text(record.get("request_id"))
            left, reason = window_cutoff([record])
            cutoffs[identity] = (now + left, reason)
            if record.get("hold_opened_at") is not None:
                del pending[identity]
            else:
                pending[identity] = record.get("deadline")
        deadline, said = max(cutoffs.values(), key=lambda cutoff: cutoff[0])
        shown = max(0, math.ceil(deadline - start))
        return True

    def too_long(holding: list[dict[str, Any]] | Ended) -> bool:
        """THE LONG WAIT (the header), over what a read just made says holds the box, whenever it came: the
        refusal said when a window needs longer than ``patience``. Every successful read is judged here
        once, after ``holders`` and before it may move the cutoff or be waited on."""
        if patience is None or bound != BY_DEADLINE or isinstance(holding, Ended):
            return False
        long = [r for r in holding if (needs := still_needs(r)) is not None and needs > patience]
        if not long:
            return False
        ids = ", ".join(jq_text(r.get("request_id")) for r in long)
        cli.say(f"{voice.prefix} REFUSED {box}: LONG WINDOW: measurement {ids} needs longer than this {voice.subject}'s --wait"
                f" {patience}, so it is not waited for; {voice.refused}: {voice.elsewhere}, or wait here all the same with"
                f" --wait-window={max(wait_out(r, poll) for r in long)}{facts_of(long)}")
        return True

    if too_long(first):
        return 1
    while True:
        holding = holding_in(records)
        if isinstance(holding, Ended):
            # Only a fresh read can end it so (the first was judged above, and a read that failed
            # or came back past the bound leaves ``records`` as it was).
            return holding.records
        if not holding and unread is None and (cutoff is None or time.monotonic() < cutoff):
            if named:
                errline(f"{voice.prefix} {box}: no measurement holds {box} after {int(time.monotonic() - start)}s;"
                        f" {voice.proceed}")
            return records
        if pending:
            refresh_bounds(holding)
        for record in holding:
            identity = jq_text(record.get("request_id"))
            if identity not in named:
                named.add(identity)
                errline(describe_measurement(box, record, voice.prefix))
                errline(facts_line(box, record, voice.prefix))
                errline(f"{voice.prefix} {box}: waiting up to {shown}s ({said}) for it to conclude, then for a"
                        f" slot, for: {' '.join(command)}")
        now = time.monotonic()
        if now >= deadline:
            at_cutoff = holding if late_holding is None else late_holding
            if pending:
                # A hold may have opened, or its budget been raised, during the last sleep. Only an
                # original window's can renew the cutoff; a late free-box/Ended answer is never an admission.
                final = reread(WINDOW_OPEN_CHECK)
                if isinstance(final, Unread):
                    unread = final
                else:
                    unread = None
                    final_holding = holding_in(final)
                    if too_long(final_holding):
                        return 1
                    if (not isinstance(final_holding, Ended) and refresh_bounds(final_holding)
                            and time.monotonic() < deadline):
                        records, read_at = final, time.monotonic()
                        late_holding = None
                        continue
                    at_cutoff, late_holding, late_at = final_holding, final_holding, time.monotonic()
            if unread is not None:
                for line in unread.lines:
                    cli.say(line)
                if unread.rc != SLOT_VOICE.unread:  # a status that does not say it: a leg's refusal
                    errline(f"{voice.prefix} {box}: exit {unread.rc} for a registry unread at the end of the wait: {unread.reason}")
                return unread.rc
            if isinstance(at_cutoff, Ended) or not at_cutoff:
                reason = "wait cutoff elapsed"
            else:
                ids = ", ".join(jq_text(r.get("request_id")) for r in at_cutoff)
                reason = f"measurement {ids} still holds {box}"
            spent = time.monotonic() - (read_at if late_holding is None else late_at)
            facts = "" if isinstance(at_cutoff, Ended) else facts_of(aged([r for r in at_cutoff if "request" in r], spent))
            cli.say(f"{voice.prefix} REFUSED {box}: {reason} after {shown}s ({said}); {voice.refused}{facts}")
            return 1
        if now >= progress:
            ids = ", ".join(jq_text(r.get("request_id")) for r in holding)
            errline(f"{voice.prefix} {box}: still waiting for measurement {ids}"
                    f" ({int(now - start)}s of {shown}s, {said})")
            # THE HOLDER'S FACTS off the current read, aged from it, each on its own line: a hold
            # that opened since the first line moved the deadline, and this is where the wait says so.
            for record in aged(holding, now - read_at):
                errline(facts_line(box, record, voice.prefix))
            progress += WINDOW_PROGRESS
        if not beat:
            time.sleep(min(poll, deadline - now))
            if time.monotonic() >= deadline:
                # Ordinary polling stops here. A still-pending original window gets the bounded
                # opening check above, which cannot admit a merely late free-box answer.
                continue
        beat = False
        if cutoff is None:
            read = reread()
        else:
            left = cutoff - time.monotonic()
            if left <= 0:
                continue
            read = reread(left)
        observed = None if isinstance(read, Unread) else holding_in(read)
        if observed is not None and too_long(observed):
            return 1
        if time.monotonic() >= deadline:
            # Only an original pending window's opening or raise can move admission past this cutoff.
            # Other late answers are used for the refusal only (ludics-lite#683).
            if not isinstance(read, Unread) and observed is not None:
                if (pending and not isinstance(observed, Ended) and refresh_bounds(observed)
                        and time.monotonic() < deadline):
                    records, unread, read_at = read, None, time.monotonic()
                    continue
                late_holding, late_at = observed, time.monotonic()
            unread = read if isinstance(read, Unread) else None
            continue
        if isinstance(read, Unread):
            # One failed read mid-wait is not the window's answer: said, and asked again until the
            # bound, when the refusal is the read's own.
            unread = read
            errline(f"{voice.prefix} {box}: the registry could not be read while waiting"
                    f" ({' '.join(line for line in read.lines if line)}); asking again")
            continue
        records, unread, read_at = read, None, time.monotonic()


def aged(records: list[dict[str, Any]], seconds: float) -> list[dict[str, Any]]:
    """THE HOLDER'S FACTS at a wait's bound: each record's ``deadline_left`` less the whole seconds
    since the read that gave it, so a refusal said after that read does not count from it (the
    local review's round 1). Elapsed time on this monotonic clock, never a comparison of clocks."""
    spent = math.floor(max(0.0, seconds))
    return [r | {"deadline_left": max(0, r["deadline_left"] - spent)} if type(r.get("deadline_left")) is int else r
            for r in records]


def settle_graces(verb: str) -> None:
    """THE GRACES' input (graces.py, THE SETTLEMENT), for this process and all it starts; refused (usage,
    exit 2) before the slot or hold takes anything."""
    try:
        os.environ.update(graces.handed(graces.settle(os.environ)))
    except ValueError as exc:
        die(f"execution {verb}: {exc}")


@dataclass(frozen=True)
class Reservation:
    """THE RESERVED SLOT: the slot ``index`` is the reservation ``holder``'s; ``mine`` when this batch is it."""
    index: int
    holder: str
    mine: bool


def slot_reservations(records: list[dict[str, Any]], box: str) -> list[dict[str, Any]]:
    """THE RESERVED SLOT's records: those outstanding on ``box`` that reserve a slot (suspended included)."""
    return [r for r in records if r.get("state") != "concluded" and r.get("slot_reservation") is True
            and field(r, "request", "execution_host") == box]


def reserved_slot(box: str, cap: int, tokens: int, cpu: bool, records: list[dict[str, Any]],
                  named: str, cpu_on_tokens: bool = False) -> Reservation | Refused | None:
    """THE RESERVED SLOT (see the header) off the registry read: the reservation, or None, or the refusal
    of a ``--reserved`` batch that is not the reservation's, or of a ``--cpu`` batch it leaves no slot."""
    held = slot_reservations(records, box)
    ids = ", ".join(str(r.get("request_id")) for r in held)
    if held and cap < 2:
        errline(f"{SLOT_PREFIX} NOTE {box}: {ids} reserves a slot, but {box} has one; nothing is reserved")
        held = []
    if not named:
        if held and cpu and tokens == cap - 1 and not cpu_on_tokens:
            # Read once, at the batch's start, the reservation leaves this batch no slot to wait for.
            return Refused(f"{SLOT_PREFIX} REFUSED {box}: slot {cap} of {cap}, the only one that is no GPU token, is"
                           f" reserved for the integration loop by {ids}, and no --cpu batch takes a token; nothing ran")
        return Reservation(cap, str(held[0].get("request_id")), False) if held else None
    mine = next((r for r in held if str(r.get("request_id")).lower() == named.lower()), None)
    if mine is None:
        return Refused(f"{SLOT_PREFIX} REFUSED {box}: --reserved names {named}, which is no outstanding slot reservation"
                       f" on {box} ({ids or 'none is'}{' holds it' if ids else ''}); nothing ran")
    if mine.get("state") == "suspended":
        window = [r for r in records if r.get("request_id") == mine.get("suspended_by")]
        return Refused(f"{SLOT_PREFIX} REFUSED {box}: the slot reservation {named} is suspended by"
                       f" {mine.get('suspended_by')}, a measurement window holding {box}; nothing ran{facts_of(window)}")
    if tokens and not cpu:
        return Refused(f"{SLOT_PREFIX} REFUSED {box}: slot {cap}, the reserved one, is no GPU token of {box}"
                       f" ({tokens} of {cap}): a reserved batch declares --cpu")
    return Reservation(cap, named, True)


def idle_leg_query(cfg: Config, box: str, parent: str) -> int:
    """THE IDLE LEG: ``--idle-leg <runs parent>``'s answer, one line per idle leg or one saying none,
    from a registry read; exit 0 (advice), or the read's own status when it cannot be read."""
    registry_source()
    records = read_registry(cfg, box)
    if isinstance(records, Unread):
        for line in records.lines:
            cli.say(line)
        return records.rc
    found = idleleg.lines(box, records, parent, os.path.join(cfg.here, "bg-run.sh"))
    for line in found or [f"{SLOT_PREFIX} {box}: no standing leg of yours on another box appears idle"
                          f" from the runs under {shlex.quote(parent)}"]:
        cli.say(line)
    return 0


def checkout_worker(records: list[dict[str, Any]], box: str, checkout: str) -> tuple[str, str] | None:
    """The wave and worker whose standing reservation the registry binds to ``checkout`` (THE OWN
    MEASUREMENT); None where the checkout proves no owner."""
    mine = {(field(r, "request", "wave"), field(r, "request", "worker")) for r in records
            if r.get("state") != "concluded" and field(r, "request", "standing") is True
            and field(r, "request", "execution_host") == box  # a checkout is a path on its own host
            and isinstance(r.get("checkout"), str) and same_checkout(r["checkout"], checkout)}
    if len(mine) != 1 or not all(isinstance(part, str) and part for part in next(iter(mine))):
        return None  # no owner, or two workers at one checkout (as idleleg.legs requires): proves none
    return next(iter(mine))


def owned_by(records: list[dict[str, Any]], box: str, worker: tuple[str, str] | None) -> list[dict[str, Any]]:
    """The measurements outstanding on ``box`` that ``worker`` owes."""
    return [r for r in measurement_records(records, box)
            if (field(r, "request", "wave"), field(r, "request", "worker")) == worker]


def own_measurement(records: list[dict[str, Any]], box: str, checkout: str) -> str | None:
    """THE OWN MEASUREMENT: the refusal line when a measurement outstanding on ``box`` is owed by the
    worker whose standing reservation the registry binds to ``checkout``, else None (the header)."""
    owned = owned_by(records, box, checkout_worker(records, box, checkout))
    return own_refusal(owned[0], box, checkout) if owned else None


def own_refusal(record: dict[str, Any], box: str, checkout: str) -> str:
    """THE OWN MEASUREMENT's line for ``record``, the measurement of ``checkout``'s worker."""
    return (f"{SLOT_PREFIX} REFUSED {box}: OWN MEASUREMENT {jq_text(record.get('request_id'))} is owed by"
            f" {one_line(jq_text(field(record, 'request', 'worker')))} of {one_line(jq_text(field(record, 'request', 'wave')))},"
            f" the worker whose standing reservation is checkout {one_line(shlex.quote(checkout))}; it concludes only once that worker"
            " reports its EXECUTION_RESULT, so this batch would wait for itself: conclude your EXECUTION_RESULT first, then retry; no slot taken"
            + facts_of([record]))


class OwnMeasurements:
    """THE OWN MEASUREMENT and THE CHECK BEFORE THE HOLD as one ``--own-checkout`` batch judges them, the
    same way at every registry read it makes."""

    def __init__(self, box: str, checkout: str, command: Sequence[str]) -> None:
        self.box, self.checkout = box, checkout
        self.check = False
        if len(command) == 7:  # the check's own length: no other batch loads that module
            from ludics.prreview.mergebuild import recheck_run

            self.check = recheck_run(command)
        self.worker: tuple[str, str] | None = None  # the check's, from the first read that proves it

    def judge(self, read: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
        """``read`` less the windows this batch is let past, and the refusal of one it is not."""
        if not self.check:
            return read, own_measurement(read, self.box, self.checkout)
        self.worker = self.worker or checkout_worker(read, self.box, self.checkout)
        past: set[object] = set()
        for record in owned_by(read, self.box, self.worker):
            if not unopened(record):
                return read, own_refusal(record, self.box, self.checkout)
            past.add(record.get("request_id"))
        return ([r for r in read if r.get("request_id") not in past] if past else read), None


class Owed(Exception):
    """THE OWN MEASUREMENT found mid-wait (``await_measurements``' read): its refusal line."""

    def __init__(self, line: str) -> None:
        super().__init__(line)
        self.line = line


def bind_run(cfg: Config, box: str, request: str) -> str | None:
    """THE RUN'S BINDING: write ``request`` into the bg-run.sh directory this batch is the command
    of, or the refusal line."""
    refused = f"{SLOT_PREFIX} REFUSED {box}: --request {request}"
    run_dir = runfacts.own_run_dir(cfg.env)
    if not run_dir:
        bgrun = shlex.quote(bg_run_path(cfg))
        return (f"{refused} names a bg-run.sh run's reservation, and this batch is not the direct command of one:"
                " give it --bg <parent>, or run it as `bg-run.sh spawn <parent> -- <this command>`; no slot taken."
                f" In the foreground (a turn that may not end on a spawned run): `{bgrun} new <parent>` prints <dir>, then"
                f" `{bgrun} start <dir> -- <this command>`")
    try:
        placed = runfacts.place_run_file(run_dir, "request", request + "\n")
    except OSError as exc:
        return f"{refused} cannot be recorded in {shlex.quote(run_dir)}: {exc}; no slot taken"
    if not placed:
        return (f"{refused}: the run {shlex.quote(run_dir)} is already bound, by its request file, and a run is bound"
                " once; start a fresh run; no slot taken")
    return None


def direct_release(cfg: Config, box: str, request: str, records: list[dict[str, Any]], prefix: str) -> Callable[[], None] | None:
    """THE DIRECT RELEASE. Only a record still eligible for unreached recovery needs the mark."""
    record = record_of(records, request) if request else None
    kind = "correctness" if prefix == SLOT_PREFIX else "measurement"
    if (record is None or record.get("window") is True or field(record, "request", "execution_host") != box
            or field(record, "request", "kind") != kind or unreached_refusal(record)):
        return None

    def publish() -> None:
        try:
            rc = release_run(cfg, request, box, WINDOW_OPEN_CHECK)
            if not rc:
                return
            why = f"exit {rc}"
        except (OSError, cli.Exit) as exc:
            why = one_line(str(exc))
        errline(f"{prefix} WARNING {box}: release of {shlex.quote(request)} unconfirmed ({why}); proceeding;"
                " check this box before concluding not-launched")

    return publish


def cmd_slot(cfg: Config, args: list[str], *, leg_read: LegRead | None = None) -> int:
    batch: list[batchlog.BatchLine] = []
    try:
        code = slot_batch(cfg, args, leg_read, batch)
    except cli.Exit as exc:
        for line in batch:
            line.refused(exc.rc)
        raise
    for line in batch:
        line.refused(code)
    return code


def slot_batch(cfg: Config, args: list[str], leg_read: LegRead | None, batch: list[batchlog.BatchLine]) -> int:
    """``cmd_slot``, but for THE BATCH LOG's line of a refusal: that is ``cmd_slot``'s, in one place for every
    way out from here on, once ``batch`` holds this batch's line."""
    parsed = parse_slot(args)
    if not (parsed.holders or parsed.idle_leg or parsed.probe):  # a query stops nothing, so it needs no grace
        settle_graces("slot")
    command = parsed.command
    box = cfg.local_box
    if not box:
        die("execution slot: this host has no fleet name; set FLEET_LOCAL_BOX (the slot is this box's own)")
    # An alias or a typo would lock under a name of its own and read measurements under another.
    if not in_roster(cfg, box):
        cli.say(f"{SLOT_PREFIX} REFUSED {box}: not a canonical FLEET_BOXES entry ({cfg.boxes})")
        return 1
    try:
        cap = box_correctness_slots(cfg, box)
        tokens = box_gpu_tokens(cfg, box)
    except SpecError as exc:
        cli.say(f"{SLOT_PREFIX} REFUSED {box}: {exc}")
        return 1
    # Where there are as many tokens as slots the tokens cannot bind, and every batch takes any slot.
    if tokens >= cap:
        tokens = 0
    directory = os.path.join(cfg.path(cfg.slot_state), box)
    cpu = parsed.kind == "--cpu"
    marker_measure = os.environ.get("FLEET_MEASUREMENT_HELD", "")
    if parsed.holders:
        # THE HOLDERS (ludics-lite#639, ``holders.py``): who holds this box's slots now, one JSON line
        # per held slot; like the probe, it takes nothing and reads no registry.
        # The waiters are read first: the holders' confirmations may each take lsof's bound.
        waiters = holders.waiters(box, directory)
        # THE QUEUE's place of each live waiter, and the slots it takes, in its order; null for one that holds none.
        places = {pid: (place, order) for place, (_, pid, order) in enumerate(queued_ahead(directory, None), 1)}
        for line in waiters:
            line["place"], line["order"] = places.get(line["pid"], (None, None))
        sys.stdout.write(holders.render(holders.holders(box, directory, cap, tokens) + waiters))
        return 0
    if parsed.idle_leg:
        return idle_leg_query(cfg, box, parsed.idle_leg)
    if parsed.probe:
        # THE PROBE: what a slot here would be, taking nothing and reading no registry; inside a
        # live `execution hold --request` here, the measurement it runs. fleet-worker.sh answers
        # the probe itself, needing no Python (THE PROBE WITHOUT PYTHON there), and asks this only
        # for the measurement.
        inside = ""
        if marker_measure:
            judged = judge_measurement(box, directory, marker_measure, None)
            if isinstance(judged, Covered):
                inside = judged.request
        cli.say(f"{SLOT_PREFIX} PROBE {box} {cap} {tokens or cap}" + (f" measurement {inside}" if inside else ""))
        return 0
    try:
        cpu_on_tokens = box_cpu_on_tokens(cfg, box)
    except SpecError as exc:
        cli.say(f"{SLOT_PREFIX} REFUSED {box}: {exc}")
        return 1
    if parsed.bg:
        # THE DETACHED BATCH (ludics-lite#181): bg-run.sh `spawn` runs this same slot detached and
        # prints its run directory; the run inherits this environment, an enclosing slot included.
        bgrun = os.path.join(cfg.here, "bg-run.sh")
        again = os.path.join(cfg.here, os.path.basename(cfg.script))
        argv = [bgrun, "spawn", parsed.bg, "--", again, "execution", "slot", "--wait", str(parsed.wait)]
        if parsed.window_wait == BY_DEADLINE:
            argv.append("--wait-window")  # bare: the run works out its window's deadline itself
        elif parsed.window_wait is not None:
            argv.append(f"--wait-window={parsed.window_wait}")
        if parsed.kind:
            argv.append(parsed.kind)
        if parsed.deadline is not None:
            argv += ["--deadline", str(parsed.deadline)]
        if parsed.short:
            argv.append("--short")
        if parsed.reserved:
            argv += ["--reserved", parsed.reserved]
        if parsed.own_checkout:
            argv += ["--own-checkout", parsed.own_checkout]
        if parsed.request:
            argv += ["--request", parsed.request]
        argv += ["--", *command]
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            os.execv(bgrun, argv)
        except OSError as exc:
            errline(f"{bgrun}: {exc.strerror}")
            return 126
    if parsed.request and (unbound := bind_run(cfg, box, parsed.request)) is not None:
        cli.say(unbound)
        return 1
    marker_slot = os.environ.get("FLEET_SLOT_HELD", "")
    if marker_slot:
        verdict = judge_nested(box, directory, cap, tokens, cpu, marker_slot, command)
        match verdict:
            case Refused(line=line):
                cli.say(line)
                return 1
            case Inside():
                run_command(SLOT_PREFIX, box, command, None, "", parsed.deadline, nested=True,
                            expired=short_expired(box, parsed.deadline) if parsed.short else "")
            case Take():
                del os.environ["FLEET_SLOT_HELD"]
            case _:
                assert_never(verdict)
    registry_source()  # `execution: missing helper` before the registry is asked anything
    # THE WAITERS (ludics-lite#719): a batch that may wait out a window registers as a waiter in the
    # read that may find one, so no window can conclude and the next open between that read and its
    # first heartbeat; a batch that then finds the box free leaves a heartbeat that only a window
    # opened in the next half minute reads, and that window's drain waits for the batch anyway.
    # That read and the wait's own are this process's to end (``owned``): one that outlived a stopped
    # batch could still write its heartbeat, and hold a window's drain for a batch that is gone.
    window_wait = parsed.window_wait if not marker_measure else None
    waiter = waiter_of(cfg, command, box=box) if window_wait is not None else None

    def admission(left: float | None) -> list[dict[str, Any]] | Unread:
        if leg_read is not None:
            return leg_read(None) if left is None else leg_read(None, left)
        return read_registry(cfg, box, waiter=waiter, timeout=left, owned=waiter is not None or left is not None)

    records = admission(None) if marker_measure else past_lookup(cfg, box, admission)
    if isinstance(records, Unread):
        for line in records.lines:
            # A leg's goes to stderr: its slot plan's stdout is a file that a refusal removes unread.
            (cli.say if leg_read is None else errline)(line)
        return records.rc
    measuring = outstanding_measurements(records, box, window_only=False)
    window = outstanding_measurements(records, box, window_only=True)
    if marker_measure:
        verdict = measured_verdict(box, marker_measure, judge_measurement(box, directory, marker_measure, measuring), command)
        match verdict:
            case Inside():
                run_command(SLOT_PREFIX, box, command, None, "", parsed.deadline, nested=True,
                            expired=short_expired(box, parsed.deadline) if parsed.short else "")
            case Take():
                del os.environ["FLEET_MEASUREMENT_HELD"]
            case Refused(line=line):
                cli.say(line)
                return 1
            case _:
                assert_never(verdict)
    own = parsed.own_checkout
    # Before the batch log takes the variable out of the environment.
    around = None if batchlog.LEG_ENV in os.environ else runfacts.run_around(os.environ, bg_run_path(cfg))
    # THE BATCH LOG: its wait counts from here, past this batch's own admission read.
    logged = batchlog.BatchLine(directory, box, command, "cpu" if cpu else "gpu", parsed.request, own)
    batch.append(logged)
    mine = OwnMeasurements(box, own, command) if own else None
    kept, line = (records, None) if mine is None else mine.judge(records)
    if line is not None:
        # THE OWN MEASUREMENT, at admission: refused at once, the window wait or not.
        release_waiter(cfg, waiter)
        cli.say(line)
        return OWN_STATUS
    if kept is not records:
        records = kept
        errline(f"{SLOT_PREFIX} {box}: your own measurement's hold has not opened, so this merged-tree check may run"
                " before it; the hold waits for it")
        measuring = outstanding_measurements(records, box, window_only=False)
        window = outstanding_measurements(records, box, window_only=True)
    # --wait-window waits here, and never inside a measurement's hold (a batch carrying its
    # marker that the judgement above did not admit): there it would wait for its own measurement.
    waiting: WaitingRecord | None = None
    if measuring and window_wait is not None:
        waiting = WaitingRecord(directory, command, "window", "cpu" if cpu else "gpu", parsed.short, logged)

        def owed_or_holding(read: list[dict[str, Any]]) -> list[dict[str, Any]]:
            # THE OWN MEASUREMENT, on every read of the wait: a window of the worker's own that opens
            # meanwhile (or replaces another's) ends the wait.
            if mine is not None:
                read, owed = mine.judge(read)
                if owed is not None:
                    raise Owed(owed)
            return measurement_records(read, box)

        try:
            waited = await_measurements(cfg, box, records, window_wait, command, registered=True,
                                        holders=owed_or_holding if own else None, patience=parsed.wait)
        except Owed as owed:
            waiting.done()
            release_waiter(cfg, waiter)
            cli.say(owed.line)
            return OWN_STATUS
        if isinstance(waited, int):
            waiting.done()
            release_waiter(cfg, waiter)
            return waited
        records = waited if mine is None else mine.judge(waited)[0]
        measuring = outstanding_measurements(records, box, window_only=False)
        window = outstanding_measurements(records, box, window_only=True)
    elif measuring and parsed.window_wait is not None:
        errline(f"{SLOT_PREFIX} {box}: --wait-window does not wait inside a measurement's hold, where it would"
                " wait for its own measurement")
    if window or measuring:
        if waiting is not None:
            waiting.done()
        release_waiter(cfg, waiter)
    if window:
        cli.say(
            f"{SLOT_PREFIX} REFUSED {box}: measurement window {window} is open on {box}, and holds the box"
            " exclusively; standing reservations here are suspended until it concludes, so retry this batch"
            " then (no request needed), or wrap it in `execution slot --wait-window`, which waits for that;"
            " only a batch inside its own `execution hold --request <id>` runs there"
            + facts_of(measurement_records(records, box))
        )
        return 1
    if measuring:
        cli.say(
            f"{SLOT_PREFIX} REFUSED {box}: a measurement holds the box exclusively ({measuring}); only a batch"
            " inside its own `execution hold --request <id>` runs there"
            + ("" if marker_measure or parsed.window_wait is not None else ", and `--wait-window` waits for it")
            + facts_of(measurement_records(records, box))
        )
        return 1
    reservation = reserved_slot(box, cap, tokens, cpu, records, parsed.reserved, cpu_on_tokens)
    if isinstance(reservation, Refused):
        if waiting is not None:
            waiting.done()
        release_waiter(cfg, waiter)
        cli.say(reservation.line)
        return 1
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError:
        die(f"execution slot: cannot create the slot directory {directory}")
    def owed_now(mine: OwnMeasurements, budget: float) -> str | None:
        # THE OWN MEASUREMENT while queued for a free slot: a window of the worker's own whose hold
        # drains the box would keep this batch waiting for itself. The read gets what is left of the
        # wait (the timed read); an unread registry, a late one included, says nothing.
        read = read_registry(cfg, box, timeout=budget, owned=True)
        return None if isinstance(read, Unread) else mine.judge(read)[1]

    def hold_opened(mine: OwnMeasurements) -> tuple[int, Sequence[str]] | None:
        # THE CHECK BEFORE THE HOLD, with the slot in hand. Every check asks, whatever its earlier reads
        # found: a window may have been assigned, held and released since the last of them.
        read = read_registry(cfg, box, timeout=WINDOW_OPEN_CHECK, owned=True)
        if isinstance(read, Unread):
            return read.rc, read.lines
        line = mine.judge(read)[1]
        return None if line is None else (OWN_STATUS, (line,))

    def measuring_now() -> str:
        # THE HOLDER'S FACTS at the slot wait's timeout (take_slot's ``measuring``). One bounded
        # read; an unread registry says nothing.
        if leg_read is not None:
            # A short queue may expire before its first periodic check.
            leg_read(0)
            return ""
        read = read_registry(cfg, box, timeout=WINDOW_OPEN_CHECK, owned=True)
        return "" if isinstance(read, Unread) else outstanding_at_timeout(read, box)

    publish = direct_release(cfg, box, parsed.request, records, SLOT_PREFIX) if leg_read is None else None
    check = mine if mine is not None and mine.check else None

    def confirm() -> tuple[int, Sequence[str]] | None:
        if check is not None and (stop := hold_opened(check)) is not None:
            return stop
        if publish is not None:
            publish()
        return None

    # The marker as it stands now: a stale one inherited from a finished hold was cleared above.
    inside = bool(os.environ.get("FLEET_MEASUREMENT_HELD"))
    take_slot(box, directory, cap, tokens, cpu, parsed.wait, inhibitor_path(cfg), command, parsed.deadline, waiting,
              lambda: release_waiter(cfg, waiter), reservation, owed=None if mine is None else functools.partial(owed_now, mine),
              measuring=None if inside else measuring_now, leg_read=leg_read,
              own_checkout=os.path.realpath(own) if own else "",
              lane=lane_slot(cap, tokens, reservation, cpu_on_tokens), short=parsed.short, cpu_on_tokens=cpu_on_tokens,
              logged=logged, words=[cfg.script, "execution", "slot", *args], around=around,
              confirm=confirm if check is not None or publish is not None else None)


def outstanding_at_timeout(records: list[dict[str, Any]], box: str) -> str:
    """THE HOLDER'S FACTS at a slot wait's timeout: the measurements outstanding on ``box`` in the
    registry read made after the wait, as one clause worded as exactly that -- what that read
    found, never when it began or which hold took which slot (THE BOUNDARY in take_slot's
    docstring); empty for none."""
    held = measurement_records(records, box)
    if not held:
        return ""
    return f"; outstanding on {box} at the registry read after the wait: " + "; ".join(holder_facts(r) for r in held)


def cmd_hold(cfg: Config, args: list[str]) -> int:
    why, request, record_dir = "", "", ""
    deadline: int | None = None
    command: list[str] = []
    place: dict[str, str] = {}  # --worktree, --rev, --checkout (THE WORKTREE, leg.hold_in_worktree)
    no_config = False  # --reads-no-config, leg.py's: a command that reads none of the project's configuration
    exclusive = False  # --exclusive (THE EXCLUSIVE HOLD): refuse where the hold would warn and go on
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--reads-no-config":
            no_config = True
        elif arg == "--exclusive":
            exclusive = True
        elif arg in ("--worktree", "--rev", "--checkout"):
            if i + 1 >= len(args) or not args[i + 1]:
                die(f"execution hold: expected a value for {arg}")
            place[arg] = args[i + 1]
            i += 1
        elif arg == "--why":
            if i + 1 >= len(args) or not args[i + 1]:
                die("execution hold: expected text for --why")
            why = args[i + 1]
            i += 1
        elif arg == "--request":
            if i + 1 >= len(args) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args[i + 1]):
                die("execution hold: --request takes the measurement's request id ([A-Za-z0-9][A-Za-z0-9._-]*)")
            request = args[i + 1]
            i += 1
        elif arg == "--deadline":
            deadline = parse_deadline("hold", args, i)
            i += 1
        elif arg == "--record":
            if i + 1 >= len(args) or not args[i + 1]:
                die("execution hold: expected a directory for --record")
            record_dir = args[i + 1]
            i += 1
        elif arg == "--":
            command = args[i + 1 :]
            break
        else:
            die(HOLD_USAGE)
        i += 1
    if not command:
        die("execution hold: a command to hold the box around is required, after --")
    if no_config and "--worktree" not in place:
        die("execution hold: --reads-no-config goes with --worktree, whose leg asks the backend pin of the command"
            f" ({HOLD_USAGE})")
    if exclusive and (place or not request):
        die("execution hold: --exclusive goes with --request, and not with --worktree, whose hold is a leg's"
            f" ({HOLD_USAGE})")
    settle_graces("hold")
    if place:
        if "--worktree" not in place:
            die(f"execution hold: --rev and --checkout go with --worktree ({HOLD_USAGE})")
        if "--rev" not in place or not request:
            die("execution hold: --worktree takes --rev and --request: the measurement's command runs in a worktree"
                f" of this box made or moved to that commit ({HOLD_USAGE})")
        if why:
            die("execution hold: --why does not go with --worktree, which runs the hold as a leg on this box")
        if record_dir:
            die("execution hold: --record does not go with --worktree, which runs the hold as a leg on this box,"
                " whose record is the leg's")
        from ludics.fleetworker import leg

        return leg.hold_in_worktree(cfg, request, place["--rev"], place.get("--checkout", ""), place["--worktree"],
                                    deadline, command, no_config=no_config)
    box = cfg.local_box or short_hostname()
    hold_lock, marker, cap = "", "", 0
    opened: Callable[[], None] | None = None
    if request:
        # The marker names the box the slot reads it on, so it needs the name the slot has.
        if not cfg.local_box:
            die("execution hold: --request needs this host's fleet name; set FLEET_LOCAL_BOX")
        records = read_registry(cfg, box, Voice(HOLD_PREFIX, "", "no hold taken"))
        if isinstance(records, Unread):
            if exclusive:
                cli.say(f"{HOLD_PREFIX} REFUSED {box}: --exclusive, and the registry is unread ({records.reason}), so no open"
                        f" window of {request} is known; no hold taken")
                return records.rc
            errline(f"{HOLD_PREFIX} WARNING {box}: registry unread ({records.reason}); kind of {shlex.quote(request)} not checked;"
                " proceeding with hold without a release mark; check this box before concluding not-launched")
        elif any(r.get("request_id") == request and field(r, "request", "kind") == "correctness" for r in records):
            cli.say(f"{HOLD_PREFIX} REFUSED {box}: {shlex.quote(request)} is a correctness request;"
                    f" run it as: execution slot --cpu --wait {BATCH_SLOT_WAIT} --wait-window -- <command>; no hold taken")
            return 1
        elif exclusive and not any(r.get("request_id") == request and r.get("window") is True
                                   for r in measurement_records(records, box)):
            found = ("is no request the registry knows" if all(r.get("request_id") != request for r in records)
                     else f"has no measurement window open on {box}")
            cli.say(f"{HOLD_PREFIX} REFUSED {box}: --exclusive, and {request} {found}; open one with `execution window`;"
                    " no hold taken")
            return 1
        if not isinstance(records, Unread) and any(
                r.get("request_id") == request and r.get("window") is True for r in records):
            def publish_opening() -> None:
                done = open_hold(cfg, request, box, deadline)
                if done.rc != 0:
                    raise cli.Exit(1, f"{HOLD_PREFIX} REFUSED {box}: the window's opening is not confirmed; nothing started")
            opened = publish_opening
        elif not isinstance(records, Unread):
            opened = direct_release(cfg, box, request, records, HOLD_PREFIX)
        directory = os.path.join(cfg.path(cfg.slot_state), box)
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError:
            die(f"execution hold: cannot create the slot directory {directory}")
        hold_lock, marker = os.path.join(directory, "measurement.lock"), f"{box} {request}"
        # THE DRAIN takes every slot file there and slots 1..<count>; a spec it cannot read costs
        # only the second half, never the measurement.
        try:
            cap = box_correctness_slots(cfg, box)
        except SpecError as exc:
            if exclusive:
                cli.say(f"{HOLD_PREFIX} REFUSED {box}: --exclusive, and the box's slots cannot be counted: {exc}; no hold taken")
                return 1
            cap = 0
    if not why:
        why = f"{box} {'measurement ' + request + ' ' if request else ''}hold: {' '.join(command)}"
    try:
        repeat = float(cfg.env.get("FLEET_HOLD_DRAIN_REPEAT", str(HOLDER_REPEAT)))
    except ValueError:
        repeat = HOLDER_REPEAT
    repeat = max(repeat, 0.1) if math.isfinite(repeat) else HOLDER_REPEAT
    # THE RUN RECORD is claimed last, past every refusal, so a refused hold leaves no record behind.
    record = RunRecord.claim(record_dir, f"{HOLD_PREFIX} {box}", request, box=box) if record_dir else None
    try:
        hold(box, inhibitor_path(cfg), why, hold_lock, marker, cap, command, deadline, repeat, opened=opened,
             record=record, exclusive=exclusive)
    except cli.Exit:
        if exclusive and record is not None:
            record.withdraw()
        raise

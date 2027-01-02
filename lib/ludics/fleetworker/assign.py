"""``execution assign``: a worker's ``EXECUTION_REQUEST`` blocks answered in one call (ludics#869).

By hand, a coordinator completed each request's reservation, ran ``execution run`` (or ``execution
window`` for a measurement), then composed the ``EXECUTION_ASSIGNED`` message -- and once sent one for
a window the registry had REFUSED, since nothing tied the message to the step's exit. This verb is
those steps, in that order, with the message printed only for a request whose step exited 0:

    execution assign <base.json> <requests file|-> [--request <id>]... [--no-gap] [--deadline <s>]
                     [--allow-suspend <id>]... [--allow-drift <id>]... [--owed <id>]... [--wake] [--wave <wave.json>]
                     [--skip <box>]... [--message <file>] [--unstick <box> <name>] [--status <file>] [--queue]

It composes the existing ``execution run`` and ``execution window`` calls, each a fleet-worker.sh
of this checkout invoked as the coordinator invokes it, so every check they make (the lease, the
halt, the cap, measurement exclusivity, the revision check, a ``head-of:`` resolution, the refresh)
applies unchanged, and no second reservation path exists. A correctness request is ``run``; a
measurement is ``window <its execution_host>``, with ``--no-gap`` passed to it and always a
``--deadline`` (THE MEASUREMENT'S DEADLINE); a window over a box holding no standing record is
``run``'s admission, so one form serves both.

WHAT IS READ, a fail-closed allowlist; anything outside it refuses the whole call (exit 2) before
the registry is asked, so a malformed request reserves nothing, and neither do its siblings:

- ``<base.json>``: one JSON object, the coordinator's completion of every request in the call, of
  BASE_FIELDS only: ``wave``, ``worker``, ``transport``, ``agent_host``, ``repository`` (required,
  nonempty strings), ``issue``, ``purpose`` and ``note`` (optional strings), THE TRIAGE BASE and THE MEASUREMENT'S OWNER. The base's
  ``purpose`` is retained for the shared Windows witness base format. Assignment takes its purpose
  from the request block. Nothing a worker cannot be trusted to choose comes from the worker: a
  block cannot set the transport, the wave, ``standing``, ``integration`` or any triage field, so
  ``assign`` never takes a standing or integration reservation (those keep their own verbs:
  ``run``, ``tip-run``), and a triage one only as the coordinator's base says.
- THE NOTE (ludics#1967): the base's ``note`` is the coordinator's word to the worker (a box rule
  lifted since its brief, a merge hold lifted). Until the coordinator removes it from the file, every
  assignment prints it, on its ``note:`` line, and the dispatch's evidence quotes it. It is never in the
  request, whose fields a retry must repeat exactly, so a note edited between two calls refuses nothing.
- THE TRIAGE BASE (ludics#1476): a triage owner's base, as ``wave prep --triage`` writes it
  (waveprep.py's THE TRIAGE OWNER), also gives all three of ``triage_reason`` and ``triage_halt``
  (nonempty strings) and ``triage_boxes`` (a nonempty list of distinct box names), or none: a base
  without its box list could found a triage on whatever host a request names. ``triage_reason`` goes into each request; ``triage_boxes`` and ``triage_halt`` ride beside
  it, as THE CHECKOUT does, and the registry resolves them against the halt standing at the
  reservation (registry.py's THE APPOINTED TRIAGE): a triage under the halt the owner was appointed
  under, an ordinary request with no halt, a refusal under any other (but for THE OWED RUN). ``execution windows-witness``
  reads the same base, so its reservation carries them the same way.
- THE MEASUREMENT'S OWNER (ludics#1695): the base may give ``branch`` (one branch name), the branch
  the task's PR ships, as ``wave prep`` writes it. It is never a request field: it rides beside a
  measurement block's ``inputs`` as the record's ``owner_branch`` (registry.py's THE MEASUREMENT'S
  INPUTS), so the one PR ``pr-review.sh merge`` lets change them is the coordinator's word, never
  the worker's. A block's ``settings_only`` (``true``: the measurement only chooses a setting, so its
  inputs need no protection once it concludes, ludics#1923) rides beside them too, and covers the
  combined declaration: it says what the result is for, which no pattern list changes.
  Before any assignment check, append the base's optional ``inputs`` to each measurement
  block, skipping patterns already declared by the worker. Both lists and their union must pass
  ``inputs_problem``. No combined declaration means no owner. Correctness and the separate Windows
  witness never inherit these fields.
- THE MEASURED BRANCH (ludics#2379): a task may ship a second PR from another branch, which the base's
  ``branch`` does not name, and its own measurement then refused it. So for each measurement that THE
  DECLARED INPUTS lets through, with a base that gives ``branch``, the worker's worktree is read
  (``measured_branch``), and the branch it is on rides beside ``owner_branch`` as the record's
  ``measured_branch`` when that is another branch, holds the measured commit, and the base's branch does not
  hold it. merge's gate then admits a PR from either branch (prreview/measurement.py). ``owner_branch`` stays
  the base's: with only the new branch recorded, a task's first PR, still open under a second one
  stacked on it, would wait for that second one.
    Which checkout: the one the worker's outstanding standing reservation on its agent host records, which
  the coordinator's prep wrote. The block's ``checkout`` is not read: on the agent host it is the same tree,
  and on another box it is a leg's, always detached (leg.py), so it could name no branch.
    A request cannot give itself another task's branch: nothing of its text is read for this but the
  measured commit, which only narrows. And a worktree that is on such a branch gives none: one that
  another prep manifest of the wave names, or another worker's record of the repository in the listing, or the
  wave's vars.MAIN. Nor does a worktree that another worker's outstanding standing reservation records too.
  Manifests that cannot be read exclude every branch. Not covered: a branch of another task that neither names.
    When no branch is recorded and the worktree was not simply on the base's, an ``ASSIGN NOTE`` says why: no
  such reservation, a box that did not answer within THE PROBE's bound, a worktree that is gone, a detached HEAD, a
  branch excluded above. The record is then today's, and the assignment goes on.
    The read is made once, before the window is taken, while the worker waits for its answer, and the record
  keeps it: a retry of a record already taken reads no worktree, and says what the record names. So a worker
  that switches branches afterwards changes nothing, and a PR from a third branch is held as any other
  until the coordinator concludes the task's standing reservations.
- the requests file (``-``: stdin): the worker's final message as written, of which only the blocks
  are read -- a line that is, stripped of blanks, ``EXECUTION_REQUEST``, then everything up to a line
  that is, stripped, ``END_EXECUTION_REQUEST``, which must be one JSON object of BLOCK_FIELDS only.
  Text outside the blocks is not read (prose, code fences, the brief's indentation). Required:
  ``request_id``, ``execution_host``, ``kind`` (correctness or measurement), ``requested_revision``
  and ``purpose`` (nonempty strings), and exactly one of ``command`` (a string, sent as written) or
  ``runner`` (a string, or an array of strings, the box-relative runner command of a leg).
  Optional: ``checkout`` (absolute; kept beside the request as the record's, THE CHECKOUT),
  ``inputs`` on a measurement only (``registry.inputs_problem``'s list of path patterns, kept beside
  the request: registry.py's THE MEASUREMENT'S INPUTS), ``settings_only`` on a measurement only (a
  boolean, ``false`` as absent, and nothing without inputs to release), ``deadline`` on a measurement only (a whole
  number of seconds, at most a week: THE MEASUREMENT'S DEADLINE), ``merge_evidence`` (a boolean, ``true``
  when absent: THE CHECK BEFORE THE SLOT), ``log`` (a string, ``-`` when absent), ``needs`` (THE PLACEMENT, below: one plain word, on a
  correctness ``runner`` block only; with it ``execution_host`` may be left out, and then ``clone``
  and ``checkout`` must be too), and, with ``runner``,
  ``clone`` (the leg's ``--checkout``) and ``leg_options`` (see THE RUNNER); beside a ``command``,
  ``clone`` is refused with what to write instead. An unterminated block, a block in a block,
  no block, two blocks with one ``request_id``, and a ``--request`` naming no block are refused.
- THE RUNNER (quirk 9): a block with ``runner`` is assigned as the leg form, ``<this fleet-worker.sh>
  execution leg --request <id> --rev <revision> --checkout <clone> --worktree <checkout> [leg options]
  -- <runner>`` -- its ``clone`` and ``checkout`` required (absolute), its ``requested_revision`` a full
  40-hex SHA or ``head-of:<branch>`` (free text names no commit a leg can move to), ``--wait-window``
  defaulted for correctness, the slot ``--wait`` left to the leg (leg.py's LEG_SLOT_WAIT, longer than
  THE BATCH WAIT; a ``--wait`` in ``leg_options`` is the worker's own). ``leg.CLI_OPTIONS`` is the one table both ``leg.py`` and this module
  read, and is the closed boundary (ludics#1292): every direct ``execution leg`` option has one
  ``AssignPolicy`` there (``AllowInLegOptions``, ``SetByAssign``, ``RefuseInRequest`` or
  ``RunnerOnly``), from which ``LEG_OPTIONS``, ``CORRECTNESS_LEG_OPTIONS``, ``LEG_SLOT_FLAGS`` and
  ``RUNNER_LEG_FLAGS`` are derived (options outside ``leg.CLI_OPTIONS`` are neither accepted in
  ``leg_options`` nor classified as leg flags in ``runner``). The closed ``leg_options`` allowlist
  (an array of argv words): ``--remote <name>``, ``--base <branch>``, ``--control <patch>``,
  ``--file <local file>``, ``--reads-no-config``, ``--deadline <positive seconds, at most a week>``; correctness also
  takes ``--cpu`` or ``--gpu``, ``--wait <seconds>`` and ``--wait-window[=<seconds>]``. Each option
  occurs at most once. A supplied window bound replaces the default. The reservation and the shorthand
  fields own ``--box``, ``--request``, ``--rev``, ``--checkout`` and ``--worktree`` (``SetByAssign``).
  Assignment checks remote and branch name syntax, and the ``--file`` / ``{file}`` pairing for a
  runner array. The leg checks file readability, remote refs and the runtime argv of a string runner.
  The shorthand takes the complete runner command, including its executable. The exact words
  ``--cpu``, ``--gpu`` and ``--reads-no-config`` in ``runner`` are refused before asking the registry.
  Other words (e.g. ``--file``) retain their runner meaning. Redirection and control operator tokens,
  and words starting with ``#``, require an array for literal arguments or a full ``command`` for shell
  syntax. It does not expand shell syntax, inspect the project for an executable, or infer whether
  a flag belongs to the leg or the runner. Use a full ``command`` for a runner that owns one of the
  reserved words. A string runner follows ``--`` as written; an array is shell-joined.
  This fleet-worker.sh is named by its absolute path, ``$HOME`` written ``~``, so the
  worker's own box reads the same layout. A block with ``command`` is assigned that text unchanged.
- THE BATCH WAIT (ludics#1766): the assignment's run-it-as line names a bare correctness batch's
  wrapper as ``BATCH_FORM``, the brief's batch form: ``execution slot --cpu --wait <seconds>
  --wait-window``, the seconds ``execution.BATCH_SLOT_WAIT``, the value the brief renders too, then
  ``--own-checkout`` and the block's ``checkout`` where it names one, without which the batch's record has no
  commit (ludics#2402). Only a slot directly under bg-run can add --request (slot.py's THE RUN'S BINDING).

THE MEASUREMENT'S DEADLINE (ludics#1755). Every window this verb opens records a deadline, since a
worker blocked on a measurement with none reads as stalled (wavedrive.py's A STALL) and a batch
behind it cannot tell when it ends. It is the first of: the coordinator's ``--deadline`` (every
measurement of the call), the block's ``deadline``, else ``MEASUREMENT_DEADLINE``. The registry keeps
it in the record's ``deadline`` (registry.py's THE WINDOW'S DEADLINE: counted from the hold's opening),
where the measurement's own ``--deadline``, its hold's or its leg's, raises it once it runs (THE HOLD'S
DEADLINE). The boundary: no ``command``, ``runner`` or ``leg_options`` is read for one here. The
assignment names the recorded value.

THE ASSIGNMENT. ``--request <id>`` (repeatable) selects blocks; none selects every block. The
registry is read once first (an unreachable or unreadable one: exit 4, nothing asked). Each selected
block, in file order (those WHAT THE HALT REFUSES first), then has one outcome, said in one line on stderr:

- ``ASSIGN ASSIGNED <id> <kind> <box> <revision>``: its ``run``/``window`` exited 0, and its
  ``EXECUTION_ASSIGNED <id>`` text (command, revision, checkout, log) is printed on stdout. The
  revision is the record's ``resolved_revision`` for a ``head-of:`` request (read off the step's
  stdout, the record), else the request's ``requested_revision``.
- ``ASSIGN ASLEEP <id> <box>: ...``: THE PROBE (below) found the block's execution host not
  answering, so its step was not asked: nothing reserved (a ``reserved`` record stays so), nothing
  printed. A retryable refusal (exit 1); the box joins THE STATUS's ``asleep``. Wake it and the same
  call is its retry.
- ``ASSIGN UNRESOLVED <id> <box>: ...`` (ludics#2137): ssh refused the name of the block's execution
  host. The whole call is action required, nothing asked and nothing woken, ``--wake`` included: neither a
  wake nor a retry mends a name. The box is not in THE STATUS's ``asleep``, which an older driver would wake.
- ``ASSIGN NOT READY <id> <box>: ...``: with ``--wake`` only (THE WAKE ON THE HAND PATH): its host,
  asleep at the first probe, answers now though its wake failed, or the probe after the wakes did not
  ask it; held as ASLEEP is (exit 1).
- ``ASSIGN HELD <id>: ...``: THE HELD CALL (ludics#1475): while any block's host is ASLEEP, every other
  block the call would ask is held, nothing asked (exit 1), so a worker is never resumed with part
  of its turn and left waiting on the rest; ALREADY blocks are answered as always.
- ``ASSIGN REFUSED <id>: ...``: the step exited nonzero but 4 (its refusal is above); nothing is
  printed for it. A window that exited 3 is pending (registry.py, THE PENDING WINDOW), and the line
  says so: the same call later is its retry. An exit 2 or 5 needs a change or reconciliation before
  trying that block again. It wins over other refusals in this call, even if some blocks assigned.
- ``ASSIGN ALREADY <id>: ...``: the registry already holds the request past ``reserved`` (an earlier
  call dispatched it, or it is concluded), so it is not asked again and nothing is printed: a
  ``run`` would refuse it, and an assignment printed twice is two runs. A still-``reserved`` record is
  dispatched by ``run`` like a new one. When the block's ``inputs`` (with the base's owner) differ
  from the record's, ``ASSIGN INPUTS DIFFER <id>: ...`` precedes it and the call exits
  ``ASSIGN_ACTION_REQUIRED`` (no retry changes a fixed field): only the record's inputs are
  protected, whatever a replay declares.
- ``ASSIGN UNKNOWN <id>: ...``: the step exited 4 (the anchor did not answer), output could not be
  collected after the child started, or the step exited 0 with a record this verb cannot read the
  revision off. Reconcile it before retrying. If stderr fails while reporting this unknown step
  result, the call stops with exit 4 before publishing an assignment message. A stream that still
  fails to flush is redirected to the null device so shutdown preserves the exit.
- ``ASSIGN LEASE LOST <id>: ...``: the step exited ``LEASE_LOST_STATUS``, the lease is not this
  coordinator's (lease.py, THE LOST LEASE STATUS, which every step of assign is asked for through
  ``ASSIGN_STEP_ENV``); nothing is printed for it. So does a board placement write (below) that
  exits so. A lost lease ends the asking: each later block is ``ASSIGN SKIPPED <id>: ...``, nothing
  asked of the registry or the board.

A payload staging error before child startup says ``nothing asked`` and is a retryable refusal.
Once a step has dispatched or returned an unknown outcome, an I/O error that escapes a subsequent
placement, relay or report stops the call with exit 4 and writes ``--status`` if supplied. This
includes a closed stdout pipe during assignment publication, where exit 4 supersedes the generic
CLI's SIGPIPE exit. A known lost lease still takes precedence. Check the registry and worker state
before retrying. The status says how far the call got with ``--unstick``.

An assign that returns exit 5 ends stderr with one ``ASSIGN ACTION REQUIRED `` summary, with the
ID and diagnostic for each step that exited 2 or 5. Only the step's first ``fleet-worker.sh: ``
usage line (exit 2) or ``EXECUTION REFUSED: `` admission line (exit 5) supplies diagnostic text.
The child's other stderr is relayed live and its stdout is echoed afterwards.

So a RETRY after a partial failure is the same call again: what was assigned answers ALREADY and is
not dispatched or printed again, a refused request is asked afresh, and an unknown one is answered by
the registry's retry rule (``run`` refuses a dispatched record, so it is never launched twice). The
message for an earlier call's assignment is not recomposed: keep it with ``--message``.

THE PROBE (ludics#1475). A leg assigned to a box that is asleep strands its worker: its ssh fails at
once, and its record stays ``launching``. So before a block's step is asked, its ``execution_host``
is asked to answer, once per host per call: ``ssh -n -o BatchMode=yes -o ConnectTimeout=10 -o
StrictHostKeyChecking=accept-new -o LogLevel=INFO -- <host> exit 0``, the preflight's cross-box probe
(farside.py), its
whole run bounded by FLEET_CROSS_TIMEOUT (20 s). Its boundary, what it reads: the host as the block
names it (an exact ssh alias, so another OS of the same machine answering does not count), ssh's
exit status, and of its stderr only its last line, ssh's terminal diagnostic (its log level set, so a user's
adds nothing after it), matched whole against sshlog.py's closed form of a refused name (``said_of``) and
its two credential refusals (THE CREDENTIAL REFUSALS there: a line ending ``: Permission denied (<methods>).``,
the identity and methods opaque, and
``Host key verification failed.``); an earlier line, a local identity-file warning, is not read, and
``connect to host ...: Permission denied`` is a connection failure, not a credential refusal.
  - exit 0 (or any status the far shell returned): the host answers; the step is asked;
  - a refused name: ``ASSIGN UNRESOLVED``, the step not asked;
  - no answer within the bound, or ssh's own failure (255) that is neither refusal: ``ASSIGN
    ASLEEP``, the step not asked;
  - ``Permission denied`` or ``Host key verification failed``, or no ssh client here: an ``ASSIGN
    NOTE``, and the step is asked as before -- a credential of this box says nothing about the box
    being down, and the leg runs from the worker's box.
Not probed: this box itself, a host outside the roster (FLEET_BOXES: the registry refuses it, and
nothing off the roster reaches ssh or a wake), and a block the registry already holds past
``reserved`` (ALREADY). ``--`` ends ssh's options before the host.
The probe says the host did not answer this box at this moment, nothing about its power state:
waking it is the caller's (wave drive wakes it once, wavedrive.py's THE ANSWERS), or ``--wake``'s.

THE WAKE ON THE HAND PATH (ludics#1664). Without ``--wake`` nothing below happens. With it, once THE
PROBE has found every ASLEEP host of the call, and before any step is asked (so no registry lock and
no board lock is held: those are taken inside the steps and the placement writes, all later), each
ASLEEP host is woken once, in block order, by THE WAKE ROUTINE (below), the driver's own. First, once:
FLEET_BOXES must name one entry per physical box (the registry's ``check_one_entry_per_box``, which a
listing does not ask), else nothing is woken (two aliases would wake one box twice). Before each wake,
the anchor gate's lease check (``lease_held``): ``LEASE_LOST_STATUS``, a session that holds no lease
with every lease read, is ``ASSIGN LEASE LOST`` naming the host not woken, nothing more woken or asked;
any other nonzero exit (an unreadable lease, an unreachable anchor) leaves that host unwoken. The
wake's output goes to stderr (stdout stays the message). Its outcome, by exit status alone:
  - 0: ``ASSIGN WOKE <box>``; the wake's word admits nothing;
  - 3, wake-lab's NEEDS A PERSON (the waking-NIC test: the box has no waking NIC in the site file, as
    tuf, so nothing was sent to it): the box stays ASLEEP, its line saying a person must wake it;
  - a routine that refuses the box: it stays ASLEEP, its line naming the cause, nothing sent;
  - any other exit (the wake ran and wake-lab did not call the box ready: its anchor leg, its WSL):
    it stays ASLEEP, and is UNREADY for the rest of the call.
When at least one wake exited 0, admission runs again, once: the registry is read afresh (the wake
took minutes; an unreadable one is exit 4, nothing asked) and every host is probed again. That
probe's observation stands, and it alone admits, but a host the first probe found ASLEEP is admitted
only by its ``up``: one it leaves unprobed (no ssh client, a credential refusal) is ``ASSIGN NOT
READY <id> <box>: ...`` with that reason (exit 1, nothing asked), held as an ASLEEP one is, and so is
an UNREADY host that answers it, as the driver assigns it no more either. A host still ASLEEP is not woken again in this call; its line gives the wake's
outcome. The rest is THE HELD CALL as without ``--wake``. A call killed during a wake has asked
nothing. The wake is bounded by wake-lab's own waits, not here: a coordinator gives the call the
minutes a boot takes.

THE WAKE ROUTINE (ludics#1475's, wave drive's and ``--wake``'s one routine, ``wake_plan``): the target
must be one word of exactly one row of this checkout's endpoint map (``wake-lab.sh endpoint-map``),
plain, never ``all``, so no roster name can widen a wake to the lab; then ``wake-lab.sh --wait --wsl
<box>`` runs on FLEET_LAB_HOST from its served checkout (the prelude's SKILLS_REPO), through the
transport (a local bash, or ssh), under WAKE_LAB_ANCHOR=<the anchor's fleet name> (``local`` is the
coordinator's FLEET_LOCAL_BOX; a coordinator with none refuses, nothing sent). Wave drive spawns it
under ``bg-run.sh`` and reads its exit on a later tick; ``--wake`` runs it in the foreground.

THE PLACEMENT (ludics#1694). A worker's owed correctness run used to name one box, and a full box
held it for the driver's six retries while other boxes sat idle. A correctness ``runner`` block
that names a need (``"needs": "<run class>"``) is placed instead, inside this one call, so a move is
never a partial turn: with ``--wave <wave.json>``, which must be the base's wave and repository,
assign reads THE PLACEMENT's facts (placement.py: the wave's ``places``, each eligible box's needs and
clone, and the project's ``.github/fleet-placement`` order at ``origin/<MAIN>``) and asks ``run`` box
by box, in order: the block's own ``execution_host`` first when it names one (but for THE LEG WITH ONE
BOX; its probe, hold and wake as above), then every other box the wave places the need on (within the
base's ``triage_boxes`` when it has them), in the project's order and then the roster's, as THE
RANKING rearranges it. It
moves on for lack of disk (below) or when ``run`` exits ASSIGN_CAPACITY (7, registry.py's THE CAPACITY REFUSAL: no free
correctness slot there now, a measurement holds the box, or it is at a limit of THE BOX RULES), which a refused ``run`` writes
nothing for; any other outcome is the block's, as for any block. Every box full is ``ASSIGN
REFUSED`` (exit 1, the driver's retry). An alternate is probed when it is reached, once per call,
and asked only when it answers (or is this box): one that does not is skipped with an ``ASSIGN
NOTE``, never a hold and never woken by this call, ``--wake`` included; so is, unprobed, one that
``--skip <box>`` names (the caller's word that it is not known ready; a block's own box is asked all
the same). When no box took the block, its alternates the probe found asleep join THE STATUS's
``asleep``, marked ``alternates`` (ludics#1743; an unprobed one, or one whose name ssh refuses,
does not): the box most likely to be
free is the one the idle policy put to sleep, so the caller may wake one and ask again, as wave drive
does (wavedrive.py, AN ALTERNATE'S WAKE). On another box than its own
the block is asked as ``<id>.on-<box>`` with ``placed_for: <id>`` beside the request (registry.py,
THE PLACED REQUEST, which refuses a second record answering one request, in any state, however the
callers raced), the box's clone from the wave, and the worktree ``<clone>-placed/<worker>-<k>``
(``<worker>`` the base's worker as one path component, placement.py's ``worker_word``; ``k`` the lowest
no unconcluded record and no other placement of this call holds there, by the registry's
``checkout_key``: beside ``<clone>-worktrees/``, never in it, so never a worker's or a leg's own). Its assignment says
``placed: <box> (request <id>; <why>)``, and ``ASSIGN PLACED`` and ``ASSIGN ASSIGNED`` name the
box; the board placement is the placed box's. A replay looks first, before any probe, for the
record placed for each request id, whatever its state and its box. Only an exact replay (``answers``:
this wave's and this worker's record, placed for this very id, of the request's kind, revision and
purpose, and for a placed record past ``reserved``) counts: it is ``ALREADY``, its board placement
repaired. Any other match under the id -- a placed record that does not answer exactly, a reserved
placed record (never dispatched again; the registry refuses it under its lock too), a request whose
own id is a placed record's, any non-exact direct match of a block that names a need, a direct match
of a box-less one -- is one generic refusal, action required (exit 5): ``request id <id> collides
with an existing record; resend under a fresh request id``, naming no other record. After a ``--wake``
re-reads the listing, its checks run again and the call places nothing: a named block keeps its box,
a box-less one is refused for now (exit 1) and placed by the next call. A request that names a box the wave places, but not for its need,
contradicts itself: action required before anything is asked (unless the registry already holds it:
then it is ``ALREADY``, whatever the wave says now). A named box the wave does not place
at all keeps today's meaning: the worker's choice, asked first. Never placed: a
measurement (``needs`` on one is refused: its box is part of its result), a ``command`` block, a
block with no ``needs``. A block that names no box and cannot be placed (no ``--wave``, an order
that cannot be read, no eligible box on the roster) is action required before anything is asked
or woken, the whole call held; a block that names its box is then not moved (an ``ASSIGN NOTE``
says why). THE DISK CHECK (ludics#1856). For a movable need and a positive run-writes-gib at the order's
commit, ask each reached roster candidate before run, on its clone and proposed worktree. Use
leg.py's THE FREE-SPACE FLOOR, including its standing locks, coordinator site override (0 disables)
and other runs from this listing plus this call's new dispatches (unknown outcomes included).
One bounded sample per attempt: paths can differ even on one host. Only the floor program's
exit 3 means ASSIGN NO ROOM, carried as "no room" into the placement or retry. Its stdout is
a diagnostic only. A reserved home record already owns the id, so a disk refusal there retries
on that host alone. An unreadable disk gives a NOTE and run is asked. An invalid project policy
is action required before dispatch. The leg rechecks at its tested commit under its caller's knob.
The boundary: placement reads the wave file, the two project blobs, the listing, the disk check,
each box's probe word, each step's exit status and what THE RANKING reads, never a refusal's text; that the leg can fetch the commit
and prepare the worktree on the box is the leg's own check, and a probe says only that the box
answers this one.

THE RANKING (ludics#2055). The project's order cannot say which box is fastest now: the boxes' order by
speed differs from project to project, and a queue changes it by the hour. So when a placed block is
about to be asked on its alternates, those with a recorded time of its command are asked in the order
the run is expected to finish there: runtimes.py's THE EXPECTED FINISH, the wait for a slot and then the
median of that project's passes of that command on that box. They are sorted among the places they hold
in THE PLACEMENT's order, a tie as there; a box with no recorded time keeps its place, so with none
at all the order is THE PLACEMENT's. The assignment's ``placed:`` line says which of the two rules
placed the run, with the numbers, or why its box has none (``rule_said``). The time ranks and does nothing else: every check above and ``run``
itself decide as before, and a block's own box is still asked first (but for THE LEG WITH ONE BOX).
  What is read, once a call for each box, all at once, each under THE PROBE's bound (``read_box``): the
box's clock, ``execution slot --holders`` of its served fleet-worker.sh, and the last MiB of its batch log;
and, here, the fleet's slot settings and the listing (a slot reservation, and the runs assigned to the box
that have not started, with those this call dispatched before it). Its ssh is also THE PROBE of the
alternates that answer it or are asleep. Nothing is read for fewer than two alternates that are not skipped or known not
to answer, nor for a command with no kind (runtimes.py), nor where nothing is placed. A box
that could not be read keeps its place, with an ``ASSIGN NOTE``; nothing is refused for it.
  The boundary: an assigned run is known to have started by its request id, or by its checkout, in
the box's slots or log (batchlog.py's ``is_workers``), a loop's too, so a batch of the worker's own in that checkout
reads as it; and where a batch there does not say which it is (an older fleet-worker's), only the runs
of this call are counted.

THE LEG WITH ONE BOX (ludics#2247). A Metal leg can run on one box, and waited there behind a placed run that
had others. So a box where such a leg waits is asked last: after every other box, the block's own
``execution_host`` included, since with a need that name is a preference (a run truly bound to a box has a
need that only that box serves, and has no other to go to). The order is otherwise THE PLACEMENT's and THE
RANKING's, on both sides: with no such leg, or one on every box left, nothing moves. An ``ASSIGN NOTE`` and
the ``placed:`` line name the box and the leg, also when the run comes back to the box it named.
  A LEG WITH ONE BOX is a correctness run no other box could take: it names its box and no need, or a need
that no other box of its wave serves. It is a registry record that is not ``movable`` (registry.py, THE
MOVABLE REQUEST) and no loop's (``tip_run``, ``slot_reservation``: a loop starts a run only where a slot is
free at once), or another block of this call.
  IT WAITS when it is queued for a slot there, or is assigned there and has not started (``waiting_to_start``).
A batch is its run when it names its request, or names none and is in its checkout, as an assigned local
command is (``own_batch``); a standing reservation's only by its request, since its checkout is where the
worker's own batches run. A leg that runs has its slot, and a standing reservation by itself waits for nothing.
  Which slots the two want is not compared, a GPU token included: what a run will take is known only once its
leg asks the project's slot plan on the box, and the box still takes the run when no other does, so asking it
last without need costs little.
  What is read: the listing, and THE RANKING's read of each box that has such a record, the named box too,
only while another box could take the run. On a box that could not be read, what is assigned to it and not
recorded running counts.
  The boundary: a leg refused for want of a slot is in no listing until it is asked again, a standing
reservation's leg still in its slot plan names no request to its slot, and a measurement is not counted
(``run`` refuses its box). A request already reserved on its box is asked there alone, in turn.

THE BOX RULES (ludics#2377). A coordinator kept two rules by hand that the wave file cannot say: one full run at a
time on a box, and a box that is not to be used now. They are ``box-rules.json`` beside the ``--wave`` file, whose
closed grammar is placement.py's THE BOX RULES, read once in each call, so an edit is the next call's. No file is
no rule. A file outside the grammar is action required (exit 5) and nothing is asked: a driver's attention quotes
an exit 5's reason, and only counts an exit 2. A need that the wave places on no box is an ``ASSIGN NOTE``.
  A LIMIT rides beside the ``run`` of a block that names the need, on whichever box it is asked, its own included.
The registry counts and refuses under its own lock (registry.py, THE NEED: what counts, and the lock). Over the
limit is a full box to everything here, exit 7: the next box, else the retry, with ``--queue`` too. The answer
names the limit: ``ASSIGN AT LIMIT``, the ``placed:`` line, the refusal and the queue's line.
  A CLOSED BOX refuses a block that names it and that this call would ask, action required (exit 5) with the
file's reason, the whole call held as for a request that cannot be placed; that box is not probed or woken. ``*``
does so for every block, a measurement or a ``command`` included. For the others it is no candidate: it is not
read, probed or asked, and the ``placed:`` line names it. A block whose every candidate is closed is refused with
each reason.
  The boundary: a block the registry already holds past ``reserved`` is ALREADY, whatever the file says now; and
what does not come through this call reads no rule, which is a call without ``--wave``, ``execution run`` by hand,
the integration loop, another wave's call (it reads its own file), and a worker's ``execution leg`` on its
standing reservation, which names no need and runs where the wave directory need not be.

THE SHARED CLONE (ludics#1752). A ``checkout`` naming the box's shared clone, not the worker's worktree
there, used to be reserved and refused only at the leg's start (leg.py's THE RECORD'S CHECKOUT), its
request stranded. Now it is action required (exit 5) before any reservation or wake (THE PROBE, which
reserves nothing, has run), the whole call held as for a request that cannot be placed, and the line names the worktree to use. Its boundary, a
closed list of what says a path is the clone on the block's ``execution_host``: the block's own
``clone``; with ``--wave``, the checkout the wave file gives that box (``checkout`` for its agent host,
``hosts``, ``legs``, ``places``); and the registry's records on that box, whoever's, one of which is at
``<path>-worktrees/<name>`` or ``<path>-placed/<name>``. Paths compare by the registry's
``checkout_key``; no symlink is resolved and nothing is read on the box. The worktree named is the one
a standing record of this wave and worker holds there (a standing record, since an earlier request's
may repeat the mistake), else ``<clone>-worktrees/<name>``, said to be the convention's, ``<name>`` that of
the worker's worktree on its agent host or else the worker's. Admitted: a checkout that is itself this
worker's standing one (but a ``clone`` equal to it is refused, as the leg refuses it); a path nothing above calls a clone, a wrong one included (the leg refuses it); a
block the registry already holds past ``reserved`` (ALREADY). The command's text is not read for paths.

THE LONG WINDOW (ludics#1715). A measurement window suspends every standing reservation on its box
until it concludes; a 5 h one, assigned as a routine turn, stopped four workers and no line said so.
So a measurement whose deadline is past ``window_attention_seconds`` (the ``--wave`` file's, else
``wave.WINDOW_ATTENTION``, 1800 s) is action required (exit 5) while other workers hold standing
reservations on its box, before any reservation or wake, the whole call held as for a request that
cannot be placed; the line names the deadline, how it was reached where the request's own
``deadline`` is not the whole of it, and each such worker. The coordinator moves them or
waits, and the same call assigns it, or approves that one request with ``--allow-suspend <id>``, which
wave drive never passes and no block can carry. The deadline judged is the one to be recorded (THE
MEASUREMENT'S DEADLINE) or, where it is longer, what the leg's release raises the record to for the
block's ``leg_options --deadline`` (``execution.leg_budget``, the release's own: doubled with
``--control``, at most a week). The boundary: who is displaced is
registry.py's ``displaced_workers`` over the listing the call read (again after a wake); a worker
launched after it is queued into the window as one launched after the opening is, and a
``command``'s text, a ``runner`` and the ``purpose`` are not read. A block the registry already
holds past ``reserved`` (ALREADY) is not judged, and ``execution window`` by hand is not gated.

THE DECLARED INPUTS (ludics#1828). Before reservation or wake, and again on fresh admission,
compare selected measurements still to dispatch against the live tip of the wave's vars.MAIN.
Only a full SHA or head-of:<branch> identifies a measured commit. inputs.py defines the Git
reads. A changed or conflicted path matching a declaration holds the whole call (exit 5), unless
the coordinator names this historical run with ``--allow-drift <id>``, independent of suspension.
An unavailable comparison also holds, without an override. Without inputs there is no comparison.
Missing inputs and patterns naming no file warn in the assignment too, since wave drive does not
deliver successful stderr. Neither warning alone holds. No inference of missing dependencies,
no protection against main moving after the read. A window resolving a checked worker branch
to another commit refuses before dispatch, even after a gap (execution.with_resolution).

THE PRS IT HOLDS (ludics#1923). A broad declaration stops the wave's merges, and nothing said so
before the window was taken. For each measurement this comparison lets through, ``ASSIGN INPUTS HOLD
<id>: ...`` says on stderr, before any reservation or wake, how many of the wave's other open PRs
change a declared input, their numbers, and until when their merges wait. The wave's PRs are the
repository's open ones on a branch that a ``prep/*.json`` of the ``--wave`` file's directory names, less
the base's own ``branch``. Each is read and matched as merge's gate does it (prreview/measurement.py's
THE COUNT), four requests or more a PR, once per admission. Not counted: a PR on any other branch
(another wave's, one a worker adopted), and one opened or pushed later. A PR whose changes could not
be established is named with the reason. The count holds nothing: one that cannot be made is an
``ASSIGN NOTE`` saying why.
Wave drive asks for no approval on it, and relays it with the rest of this verb's stderr, on return.

THE OWED RUN (ludics#1965). A halt stops new work, not the correctness run that an open PR in review
already owes. ``--owed <id>`` (repeatable) is the coordinator's word that a request is such a run: its
``run`` carries registry.py's THE OWED RUN mark, so a standing ``all`` halt admits it and the record's
``owed_halt`` names that halt; with none the flag changes nothing. It names a correctness block of
the call by the worker's own request id, wherever THE PLACEMENT then runs it; wave drive never passes
it and no block can carry it. A triage owner's request it names is an owed run like any other, not
the triage's: it runs beside the owner's own records. Any other ordinary request is refused (WHAT
THE HALT REFUSES), its diagnostic naming this flag where it applies. The boundary: the PR is not
read, so that it is open and owes the run is the coordinator's to know.

WHAT THE HALT REFUSES (ludics#2038). Once per call, after the listing and before THE PROBE, the
registry is asked which of the blocks this call would ask the standing halt refuses (its ``halted``:
the rule ``run`` and ``window`` apply, not a copy of it, with a malformed request id or a ``reserved``
record of another assignment refused as they refuse it). A block that collides with a record (THE
PLACEMENT) is never asked for, so it is not in the question and its host is not probed: it keeps that
refusal. Each block so refused is ``ASSIGN REFUSED``, action required (exit 5), its diagnostic the
registry's, and nothing else of the call reads it: its host is not probed or woken, it holds no other
block and nothing holds it, so a call whose every block is refused reaches no box. The other blocks go
on as if it were not in the call. It is asked under the lease: a lost one is ``ASSIGN LEASE LOST``, and
any other failure to read the halt asks nothing more (exit 4 for an anchor that did not answer, else 1,
retryable), as the reservation would have been refused for the same cause. The boundary: a halt set
after this read is met at the ``run`` or ``window``, with the same diagnostic, and one lifted after it
leaves the refusal to the next call; a triage request THE HALT'S TRIAGE has no place for now (another
owner, a second record on the box) is the ``run``'s to refuse, since that ends with its records; and
with no coordinator identity nothing is asked here, the step refusing the call in its own words.

THE QUEUE (ludics#1967). A worker's batch of requests can fill its own box: the first ones take the last
slots and the rest are refused. With ``--queue`` (wave drive's), when a call assigned something and every
block it did not assign was refused by a capacity refusal alone (THE PLACEMENT's exit 7, on each box that
answered one) or by a measurement (THE WINDOW REFUSAL: a window that waits for the runs on its box, those
this call assigned included, or a request a window holds back; ludics#2032), the message ends with an
``EXECUTION_QUEUED <id>...`` line: the worker runs what it was given, reports it, and sends the queued
blocks again. The worker holds the queue: a slot frees when its own results are concluded, a refused ``run`` wrote nothing, and a block sent again is an ordinary
request, with its retries, wakes and window waits. THE STATUS's ``queued`` names them. The boundary: a
call that assigned nothing queues nothing (the caller's retry is the wait), and one block refused any
other way, held, ALREADY or unknown leaves the whole call as it is without the flag. A queued window keeps
no place: its mark lapses (registry.py's PENDING_TTL) unless the worker's next request renews it.

THE CHECK BEFORE THE SLOT (ludics#2257). A project may declare, for a need, a check that says whether a run
could count for a merge (mergecheck.py). Each block of the call with that need that the registry does not
already hold, and that does not say ``"merge_evidence": false``, is put to it at its requested revision (a
``head-of:`` branch's head now), after everything else that can hold the call and before any wake or
reservation; again when a wake makes admission run again. The outcomes:
  - it could count, or the check could not say (``ASSIGN NOTE``): the block is asked as before;
  - it could not: ``ASSIGN REFUSED``, and nothing of the call is asked, its other blocks included. The message is then
    ``EXECUTION_REFUSED <id>...`` with the check's own words, for the worker, handed over as an assignment is
    (stdout, ``--message``, ``--unstick``), and the call exits 0: the turn is answered. THE STATUS's
    ``refused`` names the blocks. The message says that nothing of the turn is reserved, so where that is not
    known (``--request`` left a block out, a halt stopped one, or the registry has a record of one, a
    ``reserved`` one included) nothing is sent, and the refusal is action required (exit 5).
The boundary: a call without ``--wave`` has no project file to read, and says so in an ``ASSIGN NOTE``; one
whose file cannot be read is not checked; a runner string a shell could change (runtimes.py's
``literal_argv``) is not put to the check, with a note; and a branch that moves between the check and its
reservation is not checked again. A project that declares no check for the need is asked, and told, nothing.
  The project's backend pin (leg.py's THE BACKEND PIN) is asked in the same place, with the same outcomes
(ludics#2410): a leg reads it only once it starts, so a runner without one was assigned, refused on its box and
sent back. Asked is each ``runner`` block, a measurement's too, whose ``leg_options`` give neither ``--cpu`` nor
``--reads-no-config``, whatever its ``needs`` and ``merge_evidence``. The rule and its reader are the leg's
(``leg.pin_judged``), on the file at the requested commit, which is fetched as the merge check's is and under the
same bound. The refusal names the forms that satisfy the pin; a block both rules refuse is told both.
  The boundary: where the leg could still say otherwise the block goes on, with a note, and the leg decides. That is
a commit that cannot be had here, a file this checkout cannot read (a newer one on the worker's box may), and a
runner string a shell could change. Not asked, and not said: a ``command``, sent as written even when it is a
leg, and a call without ``--wave``, which names no checkout to read.

THE BOARD / RECOVERY BOUNDARY. For a selected block with an explicit checkout, a successful
run/window, or ASSIGN ALREADY from the registry, unions the pair (execution_host, checkout) into
the unique row whose worker matches the base, as one of its structured placements (boardstore's THE
PLACEMENTS, ludics#1558), and its host into exec_hosts. This internal board write holds its lease
lock across read/union/write, preserves other placements, and is safe to retry after an
interrupted write or dispatch. With the lease held, no board or no matching worker row is a noted
no-op: assign also serves workers without boards. An ambiguous row or a failed write is a NOTE and
exit 1; the assignment still prints, and the same call repairs the board via ALREADY without
redispatch. The pair is stored exactly as dispatch accepted it (a blank or a Windows ``C:/`` path
included): the store judges only its shape, which every dispatched checkout already has, so a
retry writes what the first call could not. A row from before ludics#1558 keeps its old
``farside`` text beside the new pair, and reads unconverted until its repair.
An ALREADY write also requires the registry's wave, worker, execution_host and checkout to match
the base/block; a mismatched retry cannot register an unrelated cleanup path.
Blocks without checkout and nonzero dispatch outcomes add nothing. Checkout is explicit data,
never inferred from command text; this records a requested checkout, not proof a leg made it.

stdout is the message, the assignments only, and a closing line asking for one ``EXECUTION_RESULT``
line per assignment (or THE CHECK BEFORE THE SLOT's refusal, alone); for a native worker it is what the coordinator sends with SendMessage.
``--message`` and ``--status`` are under THE OUTPUT RULE (outputs.py), read against the base, the
requests (redirected into ``-`` included), the ``--wave`` file and its ``box-rules.json``, there or not. ``--message <file>`` writes the same text to the file, and only when there is
a message, so a retry that assigns nothing never overwrites the earlier one. ``--unstick <box> <name>`` (a CLI
worker; it requires ``--message``) then runs ``fleet-worker.sh unstick <box> <name> --message <file>``
once, only when there is a message and the lease was not lost; a failed unstick leaves the records
dispatched (after a refusal there are none) and is said with the command that resends the file (exit 4):
never assign again. A refusal that was delivered answers the turn: nothing of it waits for a retry.

THE CLI WORKER'S RESUME (ludics#1696). A base whose ``transport`` is ``cli`` names a detached CLI
worker, which no message reaches but an ``unstick``, so such a call without ``--unstick`` is usage
(exit 2), nothing asked or reserved. In wave-20261209-ocannl a coordinator answered a Gemini (agy)
worker's request with ``--wake --message <its own note>`` (read as resuming the worker; it wakes an
execution host, and ``--message`` is written, so the note was replaced), then without either flag
captured ``> file 2>&1``: the steps' records, relayed on stderr, went into the text it resumed the
worker with. Every other transport's message stays the caller's to send, from stdout alone. The
refusal guards only the call without ``--unstick``: with it, ``--message`` is still written over
before the unstick sends it, so it names a file of its own, never the coordinator's note.

THE STATUS (ludics#1234). ``--status <file>`` writes one JSON object to the file as assign's last
act, whatever its exit but usage (2, nothing asked, no file written), so a caller reads the outcome
of this call and no line of its stderr, where the steps' relayed lines sit beside assign's own:

  exit        assign's exit status, so a reader can tell the file is this call's
  unstick     the ``--unstick`` outcome, a closed set: ``landed`` (it exited 0: the worker was
              resumed with the message file), ``failed`` (attempted without a confirmed success),
              ``not-asked`` (no ``--unstick``), and, asked but not run, ``nothing-assigned`` (no
              message reached the unstick stage), ``message-unwritten`` (the ``--message`` file
              could not be written) and ``lease-lost`` (a step had already found the lease lost)
  tally       the ``BOARD TALLY WARNING`` and ``NOTE`` lines of the unstick's own stderr
              (``tally.said_lines``), in order; empty unless it ran
  lease_lost  which call found the lease lost (``the halt check``, ``the run of <id>``, ``the placement of <id>``, ``the
              unstick of <box>/<name>``), the first one; empty when none did
  asleep      the execution hosts THE PROBE found not answering (``ASSIGN ASLEEP``), each once, in
              block order; empty when none (with ``--wake``, the last admission's)
  alternates  ``true``, and absent otherwise: no host held the call, and ``asleep`` is instead the
              sleeping alternates of the blocks no box took (THE PLACEMENT), each once, in the order
              they were reached; no block waits on any one of them
  windows     THE WINDOW REFUSAL (ludics#1962), absent otherwise: every block of the call was
              refused, each by a measurement. One ``{"request", "pending", "left", "facts"}`` per block:
              ``request`` its id; ``pending`` false, a measurement holds its box, ``left`` the seconds to that one's deadline
              by the anchor's clock, negative once past; ``pending`` true, the block is a window the
              registry answered pending, which has no deadline yet, so ``left`` is the whole of the one it
              would get if opened now (registry.py's WINDOW_START_WAIT plus its budget), to count from
              its first such answer. ``facts`` is one line naming the measurement

  queued      THE QUEUE's request ids, absent otherwise: the message told the worker to send them again
  refused     THE CHECK BEFORE THE SLOT's request ids, absent otherwise: the message is their refusal, and
              nothing was assigned

A running driver can be older than this file (ludics#2032): it ignores a field it does not know, and still
checks the ones above, so a new fact gets a new field and none of these changes its meaning or its values.

THE WINDOW REFUSAL's boundary, a closed list of what it reads: the step's exit and its one JSON answer,
``held`` (registry.py's THE HELD BOX) or ``pending`` (its THE PENDING WINDOW), never a refusal's text. A
holder with no deadline recorded, a full box, a gap answer, a halt, a failed read and every other
refusal are none, and one block with any other outcome leaves the whole call an ordinary refusal; so
does an ALREADY one, whose worker may never have been resumed with what an earlier call dispatched.
The halt is read before the box (WHAT THE HALT REFUSES), so a halted request is no window's to wait
for; it checks the lane lock after it, so that one is met, and refuses in the ordinary way, only once
the measurement has ended. A block asked on several boxes (THE PLACEMENT) is one when a measurement holds any of them,
the others merely full or skipped, and names the one due first: the box to wait for, and, once it is
overdue, never hidden behind a later one.

The boundary: the file says what assign observed of its own calls; it reads no step's output for
the tally (a step's echoed ``BOARD TALLY WARNING`` is not the unstick's), and its lease answer is the
exit status of the gated calls, never their words. The file is replaced whole (a temporary file
renamed over it); one that cannot be written is a ``ASSIGN STATUS NOTE`` line, and the exit is
unchanged.

Exit: 0 every selected request ASSIGNED or ALREADY, or the whole call answered by THE CHECK BEFORE THE
SLOT's refusal (and the unstick, if asked, landed); 1 one or
more REFUSED, ASLEEP or BOARD NOTE failures that can be retried (a block no box took among them),
none UNKNOWN; 2 usage, nothing asked;
4 one or more UNKNOWN, a registry that could not be read first, or an unstick that did not land;
5 one or more refusals need action before retry and none are UNKNOWN; ``LEASE_LOST_STATUS`` (6) a
step, a placement write or the unstick found the lease not this coordinator's, which wins over every
other outcome (the new holder reconciles what this call dispatched). An exit 5 or 6 with a message
still dispatched the assignments in that message. What the steps print themselves (the record,
the refresh line, a refusal) goes to stderr.
"""

import functools
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, assert_never, cast

from ludics import cli, proc
from ludics.fleetworker import batchlog, cotenants, execution, inputs, leg, mergecheck, placement, revision as revisions, runtimes, slot, sshlog
from ludics.fleetworker.board import record_placement
from ludics.fleetworker.config import Config, SpecError, box_correctness_slots, box_cpu_on_tokens, box_gpu_tokens, in_roster
from ludics.fleetworker.handoff import REQUEST_CLOSE as CLOSE, REQUEST_OPEN as OPEN  # THE HANDOFF GRAMMAR's request block
from ludics.fleetworker.identity import check_identity, die
from ludics.fleetworker.lease import LEASE_LOST_STATUS, anchor_gate
from ludics.fleetworker.outputs import resolve_outputs
from ludics.fleetworker.registry import (ASSIGN_ACTION_REQUIRED, ASSIGN_CAPACITY, check_one_entry_per_box, checkout_key,
                                         WINDOW_DEADLINE_MAX, WINDOW_START_WAIT, deadline_ok, displaced_workers, inputs_problem, one_line, ref_name_ok)
from ludics.fleetworker.sshlog import ADVICE, LEVEL, is_ssh, said_of
from ludics.fleetworker.tally import said_lines
from ludics.fleetworker.wave import WINDOW_ATTENTION, load_wave
from ludics.fleetworker.transport import (BoxRefused, Done, Unforwardable, aside, err, far_argv, fleet_box_of, is_local, prelude,
                                          run_on)
from ludics.prreview.core import GhSession, load_config as load_pr_config
from ludics.prreview.measurement import hits, measures, open_rows

USAGE = ("execution assign <base.json> <requests file|-> [--request <id>]... [--no-gap] [--deadline <seconds>]"
         " [--allow-suspend <id>]... [--allow-drift <id>]... [--owed <id>]... [--wake] [--wave <wave.json>] [--skip <box>]... [--message <file>]"
         " [--unstick <box> <name>] [--status <file>] [--queue]")
BASE_REQUIRED = ("wave", "worker", "transport", "agent_host", "repository")
BASE_TRIAGE = ("triage_reason", "triage_boxes", "triage_halt")  # THE TRIAGE BASE (the header)
BASE_BESIDE = ("triage_boxes", "triage_halt")  # beside the request, as THE CHECKOUT is (registry.py)
BASE_OWNER = ("branch", "inputs")  # THE MEASUREMENT'S OWNER (the header): beside a measurement's inputs, never in a request
BASE_WORDS = ("purpose", "note")  # the coordinator's words, in no request: the witness's purpose and THE NOTE (the header)
BASE_FIELDS = frozenset((*BASE_REQUIRED, "issue", *BASE_WORDS, *BASE_TRIAGE, *BASE_OWNER))
BLOCK_REQUIRED = ("request_id", "execution_host", "kind", "requested_revision", "purpose")
BLOCK_FIELDS = frozenset((*BLOCK_REQUIRED, "checkout", "command", "runner", "clone", "leg_options", "log", "inputs", "needs",
                          "deadline", "settings_only", "merge_evidence"))
MEASUREMENT_DEADLINE = 3600  # THE MEASUREMENT'S DEADLINE's default: the hour a bare --wait-window gives an unbounded one
OBJECT_ID = re.compile(r"[0-9a-f]{40}")
HEAD_OF = "head-of:"


def option_sets(
    options: Mapping[str, leg.OptionSpec],
) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    """Derive assignment's closed option sets from ``leg.CLI_OPTIONS``."""
    allowed: set[str] = set()
    correctness_only: set[str] = set()
    slot_flags: set[str] = set()
    runner_refused: set[str] = set()
    for flag, spec in options.items():
        match spec.assign:
            case leg.AllowInLegOptions(kinds=kinds, refuse_in_runner=refuse_in_runner, exclusive_slot=exclusive_slot):
                allowed.add(flag)
                if kinds == "correctness":
                    correctness_only.add(flag)
                if exclusive_slot:
                    slot_flags.add(flag)
                if refuse_in_runner:
                    runner_refused.add(flag)
            case leg.RefuseInRequest():
                runner_refused.add(flag)
            case leg.SetByAssign() | leg.RunnerOnly():
                pass
            case _:
                assert_never(spec.assign)
    return frozenset(allowed), frozenset(correctness_only), frozenset(slot_flags), frozenset(runner_refused)


LEG_OPTIONS, CORRECTNESS_LEG_OPTIONS, LEG_SLOT_FLAGS, RUNNER_LEG_FLAGS = option_sets(leg.CLI_OPTIONS)
SHELL_PUNCTUATION = "();<>|&"
ABSOLUTE = re.compile(r"/|[A-Za-z]:[/\\]")
ACTION_REQUIRED_LINE = "ASSIGN ACTION REQUIRED "
ACTION_DIAGNOSTIC_PREFIX = {2: "fleet-worker.sh: ", ASSIGN_ACTION_REQUIRED: "EXECUTION REFUSED: "}


@dataclass
class AssignArgs:
    base: str
    requests: str
    only: list[str] = field(default_factory=lambda: list[str]())
    no_gap: bool = False
    deadline: str = ""
    message: str = ""
    unstick: tuple[str, str] | None = None
    status: str = ""
    wake: bool = False
    wave: str = ""
    skip: list[str] = field(default_factory=lambda: list[str]())
    drift: list[str] = field(default_factory=lambda: list[str]())
    allow: list[str] = field(default_factory=lambda: list[str]())  # THE LONG WINDOW's approved requests
    owed: list[str] = field(default_factory=lambda: list[str]())  # THE OWED RUN's requests
    queue: bool = False  # THE QUEUE


def parse(args: list[str]) -> AssignArgs:
    """The command line, flags anywhere after ``assign``; a usage death (exit 2) otherwise."""
    positional: list[str] = []
    only: list[str] = []
    skip: list[str] = []
    allow: list[str] = []
    drift: list[str] = []
    owed: list[str] = []
    no_gap = wake = queue = False
    deadline = message = status = wave = ""
    unstick: tuple[str, str] | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--request", "--deadline", "--message", "--status", "--wave", "--skip", "--allow-suspend", "--allow-drift",
                   "--owed"):
            if i + 1 >= len(args) or not args[i + 1]:
                die(f"execution assign: expected a value for {arg} ({USAGE})")
            value = args[i + 1]
            if arg == "--request":
                only.append(value)
            elif arg == "--skip":
                skip.append(value)
            elif arg == "--allow-suspend":
                allow.append(value)
            elif arg == "--allow-drift":
                drift.append(value)
            elif arg == "--owed":
                owed.append(value)
            elif arg == "--deadline":
                if not re.fullmatch(r"[0-9]+", value) or int(value) < 1:
                    die("execution assign: --deadline takes a positive whole number of seconds")
                deadline = value
            elif arg == "--status":
                status = value
            elif arg == "--wave":
                wave = value
            else:
                message = value
            i += 2
        elif arg == "--unstick":
            if i + 2 >= len(args) or not args[i + 1] or not args[i + 2]:
                die(f"execution assign: --unstick takes a box and a worker name ({USAGE})")
            unstick = (args[i + 1], args[i + 2])
            i += 3
        elif arg == "--no-gap":
            no_gap = True
            i += 1
        elif arg == "--wake":
            wake = True
            i += 1
        elif arg == "--queue":
            queue = True
            i += 1
        elif arg.startswith("--"):
            die(USAGE)
        else:
            positional.append(arg)
            i += 1
    if len(positional) != 2:
        die(USAGE)
    if unstick is not None and not message:
        die("execution assign: --unstick sends the --message file; name one, where the text is kept for a resend")
    message, status = resolve_outputs("execution assign", [("--message", message), ("--status", status)],
                                      # The wave file as load_wave opens it, the others as read_text does ("-", stdin).
                                      (wave and os.path.abspath(wave), wave and placement.rules_path(os.path.dirname(os.path.abspath(wave))),
                                       *(0 if p == "-" else p for p in positional)))
    return AssignArgs(positional[0], positional[1], list(dict.fromkeys(only)), no_gap, deadline, message, unstick, status, wake,
                      wave, skip, drift=list(dict.fromkeys(drift)), allow=list(dict.fromkeys(allow)),
                      owed=list(dict.fromkeys(owed)), queue=queue)


def read_text(path: str, what: str) -> str:
    try:
        if path == "-":
            return sys.stdin.read()
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except OSError as exc:
        die(f"execution assign: cannot read {what} {execution.shown(path)}: {exc.strerror}")


def base_problem(base: Any) -> str | None:
    """THE BASE (see the header): None when it is the coordinator's completion, else why not."""
    if not isinstance(base, dict):
        return "the base is not one JSON object"
    fields = cast(dict[str, Any], base)
    unknown = sorted(set(fields) - BASE_FIELDS)
    if unknown:
        return f"the base names {', '.join(unknown)}; it takes only {', '.join(sorted(BASE_FIELDS))}"
    for key in BASE_REQUIRED:
        if not (isinstance(fields.get(key), str) and fields[key]):
            return f"the base must give {key}, a nonempty string"
    for key in ("issue", *BASE_WORDS, "triage_reason", "triage_halt"):
        if key in fields and not (isinstance(fields[key], str) and fields[key].strip()):
            return f"the base's {key} must be a nonempty string"
    if "branch" in fields and not (isinstance(fields["branch"], str) and ref_name_ok(fields["branch"])):
        return "the base's branch must be one branch name: the branch the task's PR ships"
    if "inputs" in fields and (problem := inputs_problem(fields["inputs"])):
        return f"the base's {problem}"
    given = [key for key in BASE_TRIAGE if key in fields]
    if given and len(given) != len(BASE_TRIAGE):
        return f"the base gives {', '.join(BASE_TRIAGE)} together or none of them (THE TRIAGE BASE), not only {', '.join(given)}"
    if "triage_boxes" in fields:
        boxes: Any = fields["triage_boxes"]
        if (not isinstance(boxes, list) or not boxes
                or not all(isinstance(box, str) and box for box in cast(list[Any], boxes))
                or len(set(cast(list[str], boxes))) != len(cast(list[str], boxes))):
            return "the base's triage_boxes must be a nonempty list of distinct box names"
    return None


def base_request(base: dict[str, Any]) -> dict[str, Any]:
    """The base's request fields: all but BASE_WORDS and what rides beside a request."""
    return {key: base[key] for key in sorted(BASE_FIELDS)
            if key in base and key not in (*BASE_WORDS, *BASE_BESIDE, *BASE_OWNER)}


def base_beside(base: dict[str, Any]) -> dict[str, Any]:
    """THE TRIAGE BASE's fields that ride beside the request (registry.py's THE APPOINTED TRIAGE)."""
    return {key: base[key] for key in BASE_BESIDE if key in base}


def read_blocks(text: str, opening: str = OPEN, closing: str = CLOSE) -> list[Any] | str:
    """THE BLOCKS (see the header): each block's decoded JSON, in order, or why the text is refused.
    ``execution windows-witness`` reads its ``WINDOWS_WITNESS_REQUEST`` blocks by the same rule."""
    blocks: list[Any] = []
    inside: list[str] | None = None
    for line in text.split("\n"):
        word = line.strip()
        if inside is None:
            if word == opening:
                inside = []
            elif word == closing:
                return f"an {closing} line with no {opening} before it"
            continue
        if word == opening:
            return f"an {opening} line inside a block"
        if word == closing:
            try:
                blocks.append(json.loads("\n".join(inside)))
            except ValueError:
                return f"block {len(blocks) + 1} is not one JSON object"
            inside = None
            continue
        inside.append(line)
    if inside is not None:
        return f"block {len(blocks) + 1} has no {closing} line"
    if not blocks:
        return f"no {opening} ... {closing} block"
    return blocks


def is_absolute(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and bool(ABSOLUTE.match(value))


def leg_options_problem(options: Any, kind: str, runner: str | list[str]) -> str | None:
    if not isinstance(options, list):
        return "leg_options must be an array of argv words"
    words = cast(list[Any], options)
    if not all(isinstance(word, str) and word and "\0" not in word for word in words):
        return "leg_options must be an array of nonempty strings without NUL bytes"
    try:
        "".join(words).encode("utf-8")
    except UnicodeEncodeError:
        return "leg_options must be encodable as UTF-8"
    seen: set[str] = set()
    shipped = ""
    i = 0
    while i < len(words):
        word = cast(str, words[i])
        flag, equals, bound = word.partition("=")
        spec = leg.CLI_OPTIONS.get(flag)
        if spec is None or flag not in LEG_OPTIONS or (equals and spec.value != "optional_whole"):
            return f"leg_options has unsupported option {execution.shown(word) if word.isprintable() else ascii(word)}"
        if flag in CORRECTNESS_LEG_OPTIONS and kind == "measurement":
            return f"leg_options {flag} is only for correctness requests"
        if flag in seen:
            return f"leg_options gives {flag} twice"
        seen.add(flag)
        if len(LEG_SLOT_FLAGS & seen) > 1:
            return f"leg_options {' and '.join(sorted(LEG_SLOT_FLAGS & seen))} are exclusive"
        i += 1
        if equals and not leg.WHOLE.fullmatch(bound):
            return f"leg_options {flag}=<seconds> takes a whole number of seconds"
        if flag in leg.REQUIRED_VALUE_FLAGS:
            if i == len(words) or words[i].startswith("--"):
                return f"leg_options {flag} needs a value in the next array entry"
            value = cast(str, words[i])
            if spec.value == "whole" and not leg.WHOLE.fullmatch(value):
                return f"leg_options {flag} takes a whole number of seconds"
            if spec.value == "positive" and not leg.SECONDS.fullmatch(value):
                return f"leg_options {flag} takes a positive whole number of seconds"
            # Its length first: a number of thousands of digits converts to no int at all.
            if spec.value == "positive" and (len(value) > len(str(WINDOW_DEADLINE_MAX)) or int(value) > WINDOW_DEADLINE_MAX):
                return f"leg_options {flag} takes at most {WINDOW_DEADLINE_MAX} seconds, a week"
            if flag == "--remote" and not leg.remote_name_ok(value):
                return "leg_options --remote must be a remote's name"
            if flag == "--base" and not leg.base_branch_ok(value):
                return "leg_options --base must be a branch name"
            if flag == "--file":
                shipped = value
            i += 1
    if isinstance(runner, list):
        return leg.file_word_problem(shipped, runner)
    return None


def runner_problem(runner: str | list[str], kind: str, revision: str) -> str | None:
    if isinstance(runner, str):
        lexer = shlex.shlex(runner, posix=True, punctuation_chars=SHELL_PUNCTUATION)
        lexer.whitespace_split = True
        lexer.commenters = ""
        try:
            words = list(lexer)
        except ValueError:
            return 'runner must contain complete shell words; use an argument array or a full leg in "command"'
        if "\n" in runner or any(word and (word.startswith("#") or not word.strip(SHELL_PUNCTUATION)) for word in words):
            return ('runner takes one line of shell words; use an argument array for literal punctuation or "#" words,'
                    ' or a full leg in "command" for shell syntax')
    else:
        words = runner
    if not words or not words[0]:
        return "runner must begin with its executable"
    flags = RUNNER_LEG_FLAGS.intersection(words)
    if not flags:
        return None

    # Show the form without echoing request data (a usage refusal: exit 2, no THE STATUS file).
    choices = {flag for flag in flags if flag in LEG_OPTIONS and (kind == "correctness" or flag not in CORRECTNESS_LEG_OPTIONS)}
    guidance = ""
    if choices:
        options = [sorted(choices)]
        if LEG_SLOT_FLAGS <= choices:
            options = [sorted(choices - {flag}) for flag in sorted(LEG_SLOT_FLAGS)]
        blocks = [json.dumps({"leg_options": option, "runner": ["<executable>", "<remaining args>"]})
                  for option in options]
        guidance = (' Move leg flags into "leg_options", keeping any existing leg options and other fields: '
                    + " or ".join(blocks) + ".")
    if kind == "measurement" and flags & LEG_SLOT_FLAGS:
        guidance += " Omit leg slot flags for a measurement."
    guidance += (' For runner-owned flags, replace "runner", "clone" and any "leg_options"'
                 ' with a full leg in "command" with those flags after --.')
    if revision.startswith(HEAD_OF):
        guidance += " Pin the same full SHA in the command and requested_revision."
    return f'runner contains {" and ".join(sorted(flags))}.{guidance}'


def block_problem(block: Any) -> str | None:
    """One block's shape (see the header): None, or why it is refused."""
    if not isinstance(block, dict):
        return "is not one JSON object"
    fields = cast(dict[str, Any], block)
    unknown = sorted(set(fields) - BLOCK_FIELDS)
    if unknown:
        return f"names {', '.join(unknown)}; a request block takes only {', '.join(sorted(BLOCK_FIELDS))}"
    if "needs" in fields:
        # THE PLACEMENT (the header): a need moves a correctness runner, and leaves a box-less one to it.
        if not (isinstance(fields["needs"], str) and placement.NEED.fullmatch(fields["needs"])):
            return f"needs must be one need name, a plain word ({placement.NEED.pattern})"
        if fields.get("kind") != "correctness":
            return "needs is for a correctness request: a measurement's box is part of its result, so it names its box"
        if "runner" not in fields:
            return "needs places a runner (the leg form, which assign composes for the box it chooses); a command is sent as written"
        if "execution_host" not in fields and ("clone" in fields or "checkout" in fields):
            return "a request that names no execution_host leaves clone and checkout to the placement"
    for key in BLOCK_REQUIRED:
        if key == "execution_host" and "needs" in fields and key not in fields:
            continue
        if not (isinstance(fields.get(key), str) and fields[key].strip()):
            return f"must give {key}, a nonempty string"
    if fields["kind"] not in ("correctness", "measurement"):
        return "kind must be correctness or measurement"
    if "log" in fields and not (isinstance(fields["log"], str) and fields["log"]):
        return "log must be a nonempty string"
    if "checkout" in fields and not is_absolute(fields["checkout"]):
        return "checkout must be an absolute path on the execution host"
    if "inputs" in fields:
        if fields["kind"] != "measurement":
            return "inputs are a measurement's (the paths whose change would invalidate it): a correctness block declares none"
        if (problem := inputs_problem(fields["inputs"])) is not None:
            return problem
    if "settings_only" in fields:
        if fields["kind"] != "measurement":
            return "settings_only is a measurement's (its inputs are released when it concludes): a correctness block holds none"
        if not isinstance(fields["settings_only"], bool):
            return "settings_only must be true or false"
    if not isinstance(fields.get("merge_evidence", True), bool):
        return "merge_evidence must be true or false"
    if "deadline" in fields:
        if fields["kind"] != "measurement":
            return "deadline is a measurement's, its window's budget: a correctness batch is bounded by its own --deadline"
        try:
            deadline_ok(fields["deadline"])
        except ValueError as exc:
            return str(exc)
    if ("command" in fields) == ("runner" in fields):
        return "must give exactly one of command (sent as written) or runner (wrapped into the leg form)"
    if "command" in fields:
        if not (isinstance(fields["command"], str) and fields["command"].strip()):
            return "command must be a nonempty string"
        if "clone" in fields:
            return ('gives clone beside command, which is sent as written: drop "clone" (a leg names it itself, as'
                    ' `execution leg --checkout <clone> --worktree <checkout>`) and give as "checkout" your worktree on'
                    ' the execution host, never the clone; or give "runner", the words after the leg\'s --, in place'
                    ' of "command", and assign composes the leg from "clone" and "checkout"')
        if "leg_options" in fields:
            return "leg_options is only for runner requests; a command carries its own leg options"
        return None
    runner = fields["runner"]
    words = cast(list[Any], runner) if isinstance(runner, list) else None
    if not ((isinstance(runner, str) and runner.strip())
            or (words and all(isinstance(word, str) and word for word in words))):
        return "runner must be a nonempty string or a nonempty array of nonempty strings"
    for key, flag in (("clone", "--checkout"), ("checkout", "--worktree")):
        if "execution_host" in fields and not is_absolute(fields.get(key)):
            return f"a runner needs {key}, absolute on the execution host: the leg's {flag}"
    revision = fields["requested_revision"]
    if not (OBJECT_ID.fullmatch(revision) or revision.startswith(HEAD_OF)):
        return "a runner's requested_revision must be a full 40-hex SHA or head-of:<branch>: the leg moves to one commit"
    argv = cast(str | list[str], runner)
    return (leg_options_problem(fields.get("leg_options", []), fields["kind"], argv)
            or runner_problem(argv, fields["kind"], revision))


# THE BATCH WAIT (see the header): the slot wrapper a bare correctness batch is assigned with.
BATCH_FORM = f"execution slot --cpu --wait {execution.BATCH_SLOT_WAIT} --wait-window"


def fleet_worker_word(cfg: Config) -> str:
    """This fleet-worker.sh, absolute, ``$HOME`` written ``~`` and the rest shell-quoted."""
    path = os.path.abspath(cfg.script)
    home = (cfg.env.get("HOME") or "").rstrip("/")
    if home and path.startswith(home + "/"):
        return "~/" + shlex.quote(path[len(home) + 1 :])
    return shlex.quote(path)


def leg_command(fw: str, block: dict[str, Any], revision: str) -> str:
    """THE RUNNER (see the header): the block's runner wrapped into the leg form."""
    runner = block["runner"]
    tail = runner if isinstance(runner, str) else shlex.join(cast(list[str], runner))
    options = cast(list[str], block.get("leg_options", []))
    words = ["execution", "leg", "--request", block["request_id"], "--rev", revision,
             "--checkout", block["clone"], "--worktree", block["checkout"]]
    if block["kind"] == "correctness" and not any(word.partition("=")[0] == "--wait-window" for word in options):
        words.append("--wait-window")
    words.extend(options)
    return f"{fw} {shlex.join(words)} -- {tail}"


def payload_of(base: dict[str, Any], block: dict[str, Any], *, owed: bool = False, movable: bool = False,
               limit: int | None = None) -> dict[str, Any]:
    """The ``run``/``window`` reservation: the base, the block's request fields, its checkout and its need beside
    them (registry.py, THE CHECKOUT and THE NEED), and the worker's command as the dispatch's evidence; ``owed`` adds
    THE OWED RUN's mark, ``movable`` THE MOVABLE REQUEST's, ``limit`` THE BOX RULES' for this box."""
    request = base_request(base)
    request.update({key: block[key] for key in BLOCK_REQUIRED})
    asked = block.get("command") if "command" in block else block["runner"]
    shown = asked if isinstance(asked, str) else shlex.join(cast(list[str], asked))
    noted = f"; the coordinator's note: {base['note']}" if "note" in base else ""
    payload: dict[str, Any] = {**request, "evidence": f"assigned by execution assign; the worker asked: {shown}{noted}",
                               **base_beside(base)}
    if "checkout" in block:
        payload["checkout"] = block["checkout"]
    payload.update(measured_inputs(base, block))
    if "placed_for" in block:
        payload["placed_for"] = block["placed_for"]  # registry.py, THE PLACED REQUEST
    if movable:
        payload["movable"] = True
    if "needs" in block:
        payload["need"] = block["needs"]
        if limit is not None:
            payload["need_limit"] = limit
    if owed:
        payload["owed_run"] = True  # registry.py, THE OWED RUN
    return payload


def measured_inputs(base: dict[str, Any], block: dict[str, Any]) -> dict[str, Any]:
    """THE MEASUREMENT'S OWNER (see the header): a measurement's declared ``inputs``, and with them
    the base's ``branch`` as the record's ``owner_branch`` and the block's ``settings_only``; nothing for
    a block declaring none."""
    if "inputs" not in block:
        return {}
    return {"inputs": block["inputs"], **({"owner_branch": base["branch"]} if "branch" in base else {}),
            **({"settings_only": True} if block.get("settings_only") else {})}


def standing_checkouts(records: list[dict[str, Any]], base: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    """The base's worker's standing reservations that record a checkout, each with it, an outstanding one first."""
    found = [(record, path) for record in records if (path := execution.recorded_checkout(record))
             and execution.field(record, "request", "standing") is True
             and all(execution.field(record, "request", key) == base[key] for key in ("wave", "worker"))]
    return sorted(found, key=lambda pair: pair[0].get("state") == "concluded")


def measurement_deadline(given: str, block: dict[str, Any]) -> int:
    """THE MEASUREMENT'S DEADLINE (see the header) of one measurement block, ``given`` the call's
    ``--deadline`` ('' for none)."""
    if given:
        return int(given)
    if "deadline" in block:
        return cast(int, block["deadline"])
    return MEASUREMENT_DEADLINE


def long_window(block: dict[str, Any], base: dict[str, Any], records: list[dict[str, Any]], given: str, bound: int) -> str:
    """THE LONG WINDOW (see the header) for one measurement block: why it goes to the coordinator, or ''.
    One line: the block's fields and the registry's are both escaped."""
    options = cast(list[str], block.get("leg_options", []))
    own = int(options[options.index("--deadline") + 1]) if "--deadline" in options else 0
    runs = execution.leg_budget(own, "--control" in options)
    deadline = max(measurement_deadline(given, block), runs)
    if deadline <= bound:
        return ""
    box = block["execution_host"]
    displaced = displaced_workers(records, box, base["wave"], base["worker"])
    if not displaced:
        return ""
    count = len({(r["request"].get("wave"), r["request"].get("worker")) for r in displaced})
    written = f"the request's deadline is {block['deadline']}s" if "deadline" in block else "the request gives no deadline"
    how = [f"the call's --deadline is {given}s"] if given else [] if "deadline" in block else [f"the default is {MEASUREMENT_DEADLINE}s"]
    if own:
        how.append(f"its leg's --deadline {own}s{', doubled by --control,' if '--control' in options else ''} needs {runs}s")
    derived = f" ({'; '.join([written, *how])})" if how else ""
    who = ", ".join(one_line(f"{r['request'].get('worker')} of {r['request'].get('wave')} ({r.get('request_id')})") for r in displaced)
    return one_line(f"its measurement window on {execution.shown(box)}, deadline {deadline}s{derived}, is past the {bound}s this wave"
                    f" assigns without asking, and suspends {count} other worker{'s' if count > 1 else ''}"
                    f" there until it concludes: {who}; move them to another box or wait for them and assign it again, or"
                    f" approve it with --allow-suspend {execution.shown(block['request_id'])}")


def assigned_revision(stdout: str, block: dict[str, Any]) -> str | None:
    """The revision the assignment names: the dispatched record's ``resolved_revision`` for a
    ``head-of:`` request, read off the step's stdout (the record, first), else the requested one."""
    if not block["requested_revision"].startswith(HEAD_OF):
        return block["requested_revision"]
    try:
        record, _ = json.JSONDecoder().raw_decode(stdout.lstrip())
    except ValueError:
        return None
    resolved = cast(dict[str, Any], record).get("resolved_revision") if isinstance(record, dict) else None
    return resolved if isinstance(resolved, str) and OBJECT_ID.fullmatch(resolved) else None


def assignment_text(block: dict[str, Any], command: str, revision: str, placed: str = "", deadline: int = 0,
                    warning: str = "", note: str = "") -> str:
    if "runner" in block:
        form = "run it as: the command above already uses execution leg, which chooses slot or hold from the record's kind"
    else:
        record = "--record <a new run directory, EXECUTION_RESULT's run>"
        own = f" --own-checkout {shlex.quote(block['checkout'])}" if "checkout" in block else ""
        wrapper = (f"{BATCH_FORM}{own} -- <command> (use --gpu instead of --cpu for a GPU batch), a plain"
                   f" harness or benchmark as <command> = fleet-worker.sh execution hold {record} -- <it>"
                   if block["kind"] == "correctness"
                   else f"execution hold --request {shlex.quote(block['request_id'])} {record} -- <command>")
        form = ("run it as: an execution leg command runs as written; for a bare batch on "
                f"{shlex.quote(block['execution_host'])}, {wrapper}; when <command> is the project's test runner, its own"
                " record is the run")
        if block["kind"] == "correctness":
            form += (f". When the slot is bg-run.sh's direct command, add --request {shlex.quote(block['request_id'])}"
                     " before -- to mark its release")
    return "\n".join((
        f"EXECUTION_ASSIGNED {block['request_id']}",
        f"command: {command}",
        form,
        f"revision: {revision}",
        f"checkout: {block.get('checkout', '-')}",
        f"log: {block.get('log', '-')}",
        *([f"placed: {placed}"] if placed else []),
        *([f"deadline: {deadline}s from the hold's opening, as the registry records it; a longer --deadline on your"
           " execution hold or leg raises it"] if deadline else []),
        *([f"warning: {warning}"] if warning else []),
        *([f"note: {one_line(note)} (the coordinator's)"] if note else []),
    ))


@dataclass(frozen=True)
class StepResult(Done):
    diagnostic: str = ""


def relay(argv: list[str], stdout: Any) -> tuple[int, list[str]] | None:
    """``argv`` as a step of assign (``ASSIGN_STEP_ENV``: its lost lease is ``LEASE_LOST_STATUS``), its stdout
    to ``stdout`` and its stderr relayed as it arrives, so an operator sees the reason before a window
    sleeps, and kept: the status and the kept lines, or None when it could not start (said). An OSError
    once it started propagates: that outcome is the caller's to call unknown."""
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        child = subprocess.Popen(argv, stdout=stdout, stderr=subprocess.PIPE, env={**os.environ, execution.ASSIGN_STEP_ENV: "1"})
    except OSError as exc:
        err(f"{execution.shown(argv[0])}: {exc.strerror}")
        return None
    kept: list[str] = []
    with child:
        assert child.stderr is not None
        for raw in child.stderr:
            line = proc.decode(raw)
            sys.stderr.write(line)
            sys.stderr.flush()
            kept.append(line)
        return child.wait(), kept


def step(cfg: Config, args: Sequence[str], payload: dict[str, Any]) -> StepResult:
    """This checkout's fleet-worker.sh with ``args`` and the payload file last, through ``relay``."""
    script = os.path.join(cfg.here, os.path.basename(cfg.script))
    path = ""
    started = False
    diagnostics: dict[str, str] = {}
    try:
        descriptor, path = tempfile.mkstemp(prefix="fw-assign.", suffix=".json", dir=os.environ.get("TMPDIR") or "/tmp")
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
        # Spool stdout so a large registry response cannot block the child as we relay stderr.
        with tempfile.TemporaryFile() as stdout:
            sys.stdout.flush()
            sys.stderr.flush()
            started = True  # relay says a child that could not start itself; any OSError from it came after
            ran = relay([script, *args, path], stdout)
            if ran is None:
                return StepResult(127, "")
            rc, lines = ran
            for line in lines:
                for prefix in ACTION_DIAGNOSTIC_PREFIX.values():
                    if line.startswith(prefix):
                        diagnostics.setdefault(prefix, line.splitlines()[0].removeprefix(prefix))
            stdout.seek(0)
            out = proc.decode(stdout.read())
        if out:
            err(out.removesuffix("\n"))
    except OSError as exc:
        if started:
            return StepResult(4, "", f"could not collect the step's output after it started: {exc.strerror or exc}")
        err(f"execution assign: cannot stage the payload: {exc.strerror}; nothing asked")
        return StepResult(1, "")
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    prefix = ACTION_DIAGNOSTIC_PREFIX.get(rc)
    if prefix is None:
        return StepResult(rc, out)
    detail = diagnostics.get(prefix) or next(
        (line.removeprefix(prefix) for line in out.splitlines() if line.startswith(prefix)), ""
    )
    return StepResult(rc, out, detail)


def unstick(cfg: Config, box: str, name: str, message: str) -> Done:
    """This checkout's ``unstick``, a step of assign (its lost lease is ``LEASE_LOST_STATUS``): its stdout
    on our stderr, its stderr relayed as it arrives and kept, the status and that stderr returned
    (THE STATUS reads the tally lines off it)."""
    script = os.path.join(cfg.here, os.path.basename(cfg.script))
    stdout = sys.stderr.fileno()
    try:
        ran = relay([script, "unstick", box, name, "--message", message], stdout)
    except OSError as exc:
        # It started, so it may have reached the worker: a failed unstick (THE STATUS's "failed"), never "landed".
        err(f"execution assign: the unstick's output could not be read after it started: {exc.strerror or exc}")
        return Done(4, "")
    return Done(127, "") if ran is None else Done(ran[0], "".join(ran[1]))


Step = Callable[[Config, Sequence[str], dict[str, Any]], StepResult]
Unstick = Callable[[Config, str, str, str], Done]


def window_refusal(request: str, answer: StepResult, told: dict[str, Any], deadline: int) -> dict[str, Any] | None:
    """THE WINDOW REFUSAL (the header) one step answered for the worker's ``request``, or None for any
    other outcome; ``told`` is its ``refusal_answer``, ``deadline`` the budget its own window was asked with."""
    if (mark := execution.pending_answer(answer)) is not None:
        return {"request": request, "pending": True, "left": WINDOW_START_WAIT + deadline,
                "facts": one_line(f"window {mark.get('id')} is pending behind {', '.join(map(str, mark.get('blockers') or []))}")}
    held = execution.record_list(told.get("held"))
    return soonest([{"request": request, "pending": False, "left": h["left"], "facts": one_line(h.get("facts"))}
                    for h in held or [] if type(h.get("left")) is int])


def refusal_answer(answer: StepResult) -> dict[str, Any]:
    """The one JSON object a refused step answers on stdout (registry.py, THE HELD BOX and THE NEED), or {}
    for another outcome."""
    if answer.rc not in (1, ASSIGN_CAPACITY):
        return {}
    try:
        decoded: Any = json.loads(answer.out)
    except ValueError:
        return {}
    return cast(dict[str, Any], decoded) if isinstance(decoded, dict) else {}


def limit_refusal(told: dict[str, Any]) -> str:
    """THE BOX RULES: the limit a step's ``refusal_answer`` names, or ''."""
    limit: Any = told.get("limit")
    if not isinstance(limit, dict):
        return ""
    rule = cast(dict[str, Any], limit)
    return one_line(f"{rule.get('limit')} of need {rule.get('need')} at once")


def soonest(refusals: list[dict[str, Any]]) -> dict[str, Any] | None:
    return min(refusals, key=lambda refusal: refusal["left"], default=None)


def cross_timeout(cfg: Config) -> int:
    """FLEET_CROSS_TIMEOUT, the preflight's bound on one cross-box probe: positive seconds, else 20."""
    value = cfg.env.get("FLEET_CROSS_TIMEOUT", "")
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,4}", value) else 20


def probe(cfg: Config, box: str) -> tuple[str, str]:
    """THE PROBE (the header): ``("up", "")``, or ``asleep``, ``unprobed`` or ``unresolved`` with why."""
    bound = cross_timeout(cfg)
    argv = ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new",
            "-o", LEVEL, "--", box, "exit", "0"]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              timeout=bound, check=False)
    except subprocess.TimeoutExpired:
        return "asleep", f"no answer in {bound} s"
    except OSError as exc:
        return "unprobed", f"ssh could not be started here: {exc.strerror or exc}"
    if done.returncode == 0:
        return "up", ""
    return ssh_word(done.returncode, done.stderr.decode("utf-8", "replace"))


def ssh_word(rc: int, stderr: str) -> tuple[str, str]:
    """THE PROBE's reading of an ssh that ended with a status other than 0."""
    said = stderr.strip().splitlines()
    last = said[-1].strip() if said else f"ssh exit {rc}"
    # The whole terminal line is classified (never an earlier warning, never a cut), then cut for display.
    # Through the module, not a name imported from it: a `wave review` that began before sshlog had this
    # name imports this module late, for `github`, and must still find every name the import asks for.
    if sshlog.credential_refusal(last):
        return "unprobed", f"no non-interactive ssh to it from here: {last[:200]}"
    if refused := said_of(rc, stderr)["unresolved"]:
        return "unresolved", f"ssh: {refused}; {ADVICE}"
    if rc == 255:
        return "asleep", last[:200]
    return "up", ""


Probe = Callable[[Config, str], tuple[str, str]]


ROOM = leg.WORKTREE + leg.FLOOR + r"""min_free="$1" pin_writes="$2"
disk_room "$SKILLS_REPO/scripts/py" "" "$3" "$4"
"""


def disk_room(cfg: Config, box: str, floor: str, writes: int, claims: str, clone: str, worktree: str) -> Done:
    """One bounded attempt, including transport. Never turn a failed read into a capacity refusal."""
    try:
        argv = far_argv(cfg, box, [floor, str(writes), clone, worktree])
        script = prelude(cfg, box) + claims + ROOM
        read = proc.run_tool(argv[0], argv[1:], stdin=script.encode("utf-8", "surrogateescape"), timeout=cross_timeout(cfg))
    except (BoxRefused, OSError) as exc:
        return Done(1, str(exc))
    return Done(read.rc, one_line(read.stdout.strip() or read.stderr.strip()))


# THE RANKING's one read of a box: its clock and slots, then its batch log as SLOT_RECORD prints it.
# Args: box, log file name.
BOX_TIMES = (r"""slots=$(fleet_worker "$(expand_tilde "$SKILLS_REPO")/issue-wave/scripts/fleet-worker.sh" execution slot --holders </dev/null) || exit 9
printf 'now=%s\n%s\n' "$(date +%s)" "$slots"
""" + execution.SLOT_RECORD)


def read_box(cfg: Config, box: str) -> tuple[tuple[str, str] | None, runtimes.Box | str]:
    """One box for THE RANKING: THE PROBE's word where the read's own ssh gives it, and what was read, or why nothing was.
    No word for this box, when the bound ran out, or when ssh refused a credential, the box's host key or its name: THE
    PROBE then asks for itself, as only it accepts the key of a box this one never met, and its far side alone
    writes nothing that could read as ssh's refusal."""
    try:
        argv = far_argv(cfg, box, [box, batchlog.NAME])
        if is_ssh(argv):
            argv[1:1] = ["-o", LEVEL]  # a user's QUIET would leave a refused name reading as asleep
        read = proc.run_tool(argv[0], argv[1:], stdin=(prelude(cfg, box) + BOX_TIMES).encode("utf-8", "surrogateescape"),
                             timeout=cross_timeout(cfg))
    except (BoxRefused, OSError) as exc:
        return None, one_line(str(exc))
    # 124 and 127: the bound ran out, or no ssh was found. Neither says how the box is.
    word = None if is_local(cfg, box) or read.rc in (124, 127) else ("up", "") if read.rc == 0 else ssh_word(read.rc, read.stderr)
    if word is not None and word[0] in ("unprobed", "unresolved"):
        word = None
    clock, _, rest = read.stdout.partition("\n")
    lines = rest.split("\n")
    end = next((n for n, line in enumerate(lines) if line.startswith(("path=", "none="))), len(lines))
    log = execution.slot_record_of("\n".join(lines[end:]))
    slots = cotenants.read_lines("\n".join(lines[:end]))
    if (read.rc != 0 or log is None or not re.fullmatch(r"now=[0-9]{1,12}", clock)
            or len(slots) != sum(bool(line) for line in lines[:end])):
        return word, f"exit {read.rc}" + (f", {one_line(read.stderr.strip()[-200:])}" if read.stderr.strip() else "")
    batches = [batch for line in cotenants.read_lines(log.text or "") if (batch := batchlog.batch_of(line)) is not None]
    return word, runtimes.Box(runtimes.Log(batches, float(clock[len("now="):])), slots)


# THE WAKE ROUTINE (the header; wave drive's and --wake's). Its far side, on the lab host after its prelude (which sets SKILLS_REPO, the served checkout as
# FLEET_SKILLS_REPO names it there). Args: the box, the anchor as a fleet name.
WAKE_FAR = 'exec env WAKE_LAB_ANCHOR="$2" "$SKILLS_REPO/scripts/wake-lab.sh" --wait --wsl "$1"\n'
PLAIN_BOX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


WAKE_NEEDS_A_PERSON = 3  # wake-lab.sh --wait's exit when only boxes with no waking NIC are left down


def wake_refusal(box: str, rows: str | None) -> str:
    """Why THE WAKE ROUTINE must not wake ``box``, or "": it must be one word of exactly one row of ``rows``, this
    checkout's endpoint map as its caller read it (``execution.endpoint_map``) -- never ``all``, an option, or a name
    wake-lab would read as anything but that one box."""
    if not PLAIN_BOX.fullmatch(box) or box == "all":
        return f"{box!r} is no plain box name wake-lab takes as one box"
    if rows is None:
        return "this checkout's endpoint map cannot be read"
    found = [row for row in rows.splitlines() if box in row.split()]
    if len(found) != 1:
        return f"{box} is on {len(found)} rows of the endpoint map, not one"
    return ""


def wake_anchor(cfg: Config, box: str) -> str:
    """The anchor as the woken box reaches it (the transport's ``fleet_box_of`` rule: ``local`` is the
    coordinator's fleet name); raises Unforwardable when the coordinator has none."""
    return fleet_box_of(cfg, box, "FLEET_ANCHOR", cfg.anchor)


def wake_argv(cfg: Config, box: str, script: str, anchor: str) -> list[str]:
    """THE WAKE ROUTINE (the header), as wave drive spawns it: ``wake-lab.sh --wait --wsl <box>`` on the lab host (FLEET_LAB_HOST), the
    far script ``script`` (its prelude and WAKE_FAR) fed to the transport's own command on stdin."""
    return ["/bin/sh", "-c", 'f=$1; shift; exec "$@" < "$f"', "sh", script, *far_argv(cfg, cfg.lab_host, [box, anchor])]


def wake_plan(cfg: Config, box: str, rows: str | None) -> tuple[str, str, str]:
    """THE WAKE ROUTINE's checks before anything is sent: ``(refusal, anchor, far script)``, the refusal
    "" and the other two set when ``box`` may be woken, else the refusal alone."""
    refused = wake_refusal(box, rows)
    if refused:
        return refused, "", ""
    try:
        return "", wake_anchor(cfg, box), prelude(cfg, cfg.lab_host) + WAKE_FAR
    except Unforwardable as why:
        return str(why), "", ""


def wake(cfg: Config, box: str) -> tuple[int | None, str]:
    """THE WAKE ON THE HAND PATH (the header): THE WAKE ROUTINE in the foreground, its stdout on our stderr
    (stdout is the message alone): ``(its exit, "")``, or ``(None, why)`` when it refused the box and
    sent nothing."""
    refused, anchor, script = wake_plan(cfg, box, execution.endpoint_map(cfg))
    if refused:
        return None, refused
    try:
        return run_on(cfg, cfg.lab_host, script, [box, anchor], stdout_to_stderr=True).rc, ""
    except BoxRefused as exc:
        return None, exc.message


Wake = Callable[[Config, str], tuple[int | None, str]]


def lease_held(cfg: Config) -> int:
    """THE WAKE ON THE HAND PATH's lease check: the anchor gate's lease check alone (lease.py's ``anchor_gate``,
    forced past the halt, any repository), its lines on stderr: 0 this session holds a lease,
    ``LEASE_LOST_STATUS`` it holds none (every lease was read), 1 a lease could not be read, 4 the anchor
    did not answer; 2 no coordinator identity (its refusal said)."""
    try:
        return anchor_gate(cfg, "ASSIGN WAKE", "lease check", True, lost=LEASE_LOST_STATUS, to_stderr=True)
    except cli.Exit as exc:
        err(f"execution assign: {exc.message}")
        return exc.rc


def halt_refusals(cfg: Config, reservations: list[dict[str, Any]]) -> dict[str, str] | int:
    """WHAT THE HALT REFUSES among ``reservations``: each refused one's diagnostic by request id, or the exit
    of a read that failed (its lines on stderr)."""
    try:
        check_identity(cfg)
    except cli.Exit:
        return {}  # its step is refused as usage, in its own words
    done = execution.halted_requests(cfg, reservations)
    if done.rc == 0 and not done.unreachable:
        try:
            decoded: Any = json.loads(done.out)
        except ValueError:
            decoded = None
        if isinstance(decoded, dict):
            return {str(k): str(v) for k, v in cast(dict[Any, Any], decoded).items()}
    if done.out:
        err(done.out.rstrip("\n"))
    return 4 if done.unreachable else done.rc if done.rc == LEASE_LOST_STATUS else 1


def roster_split(cfg: Config, rows: str | None) -> str:
    """Why no wake may be sent in this call, or "": FLEET_BOXES names two aliases of one physical box (the
    registry's one-entry-per-box rule, ``check_one_entry_per_box``, asked here before the first wake, since a
    listing passes such a roster), or the endpoint map that rule reads (``rows``) cannot be read."""
    if rows is None:
        return "this checkout's endpoint map cannot be read"
    try:
        check_one_entry_per_box(cfg.boxes.split(), rows)
    except ValueError as exc:
        return str(exc)
    return ""


@dataclass
class Status:
    """THE STATUS (the header): this call's outcome as ``--status`` writes it."""

    unstick: str
    tally: list[str] = field(default_factory=lambda: list[str]())
    lease_lost: str = ""
    asleep: list[str] = field(default_factory=lambda: list[str]())
    alternates: bool = False
    windows: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    queued: list[str] = field(default_factory=lambda: list[str]())
    refused: list[str] = field(default_factory=lambda: list[str]())

    def lost(self, where: str) -> None:
        self.lease_lost = self.lease_lost or where


def write_status(path: str, rc: int, status: Status) -> None:
    """THE STATUS, replaced whole; a failure is a NOTE and never changes the exit."""
    text = json.dumps({"exit": rc, "unstick": status.unstick, "tally": status.tally, "lease_lost": status.lease_lost,
                       "asleep": status.asleep, **({"alternates": True} if status.alternates else {}),
                       **({"windows": status.windows} if status.windows else {}),
                       **({"queued": status.queued} if status.queued else {}),
                       **({"refused": status.refused} if status.refused else {})},
                      ensure_ascii=False) + "\n"
    staged = ""
    try:
        descriptor, staged = tempfile.mkstemp(prefix=".assign-status.", dir=os.path.dirname(os.path.abspath(path)))
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(staged, path)
    except OSError as exc:
        try:
            err(f"ASSIGN STATUS NOTE: the status could not be written to {execution.shown(path)} ({exc.strerror}): {text.rstrip()}")
        except OSError:
            cli.flush_or_discard(sys.stdout)
            cli.flush_or_discard(sys.stderr)
        if staged:
            try:
                os.unlink(staged)
            except OSError:
                pass


@dataclass(frozen=True)
class Facts:
    """THE PLACEMENT's facts for one call: each eligible box's needs and clone (the wave's ``places``), the
    project's order (read only when a block names a need), and the triage's boxes, when the base has them."""
    needs: dict[str, tuple[str, ...]]
    clones: dict[str, str]
    order: placement.Order
    within: list[str] | None
    shared: dict[str, list[str]]  # THE SHARED CLONE: every checkout the wave file gives a box
    window_attention: int  # THE LONG WINDOW's bound
    checkout: str
    main: str
    directory: str  # the wave directory: THE PRS IT HOLDS reads its prep manifests
    rules: placement.Rules  # THE BOX RULES


def load_facts(path: str, base: dict[str, Any], ordered: bool, roster: Sequence[str]) -> Facts:
    """The ``--wave`` file, which must be the base's wave and repository (a usage death otherwise)."""
    wave = load_wave(path, "assign --wave")
    for key, value in (("wave", wave.wave), ("repository", wave.repository)):
        if base[key] != value:
            die(f"execution assign: --wave {execution.shown(path)} is {key} {value}, but the base's is {base[key]}")
    order = placement.project_order(wave.checkout, wave.vars.get("MAIN", "")) if ordered else placement.Order()
    within = cast(list[str], base["triage_boxes"]) if "triage_boxes" in base else None
    shared: dict[str, list[str]] = {wave.agent_host: [wave.checkout]}
    for named in (wave.hosts, wave.legs, wave.places):
        for box, entry in named.items():
            shared.setdefault(box, []).append(entry.checkout)
    return Facts({box: place.needs for box, place in wave.places.items()},
                 {box: place.checkout for box, place in wave.places.items()}, order, within, shared, wave.window_attention,
                 checkout=wave.checkout, main=wave.vars.get("MAIN", ""), directory=wave.directory,
                 rules=placement.read_rules(wave.directory, roster))


def show_paths(paths: list[str]) -> str:
    more = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
    return ", ".join(one_line(execution.shown(path)) for path in paths[:5]) + more


def input_check(block: dict[str, Any], facts: Facts | None,
                resolve: Callable[[str], str | tuple[str, int]]) -> inputs.Compared | inputs.Uncompared:
    if not facts or not facts.main:
        return inputs.Uncompared("supply --wave <wave.json> with vars.MAIN and the coordinator checkout")
    measured = str(block["requested_revision"])
    if branch := revisions.head_of(block):
        head = resolve(branch)
        if not isinstance(head, str):
            return inputs.Uncompared(head[0])
        measured = head
    elif not OBJECT_ID.fullmatch(measured):
        return inputs.Uncompared("name a full 40-hex SHA or head-of:<branch>")
    tip = resolve(facts.main)
    if not isinstance(tip, str):
        return inputs.Uncompared(f"measured {measured}, target unavailable: {tip[0]}")
    result = inputs.compare(facts.checkout, measured, tip, block["inputs"])
    if isinstance(result, inputs.Uncompared):
        return inputs.Uncompared(f"measured {measured}, {execution.shown(facts.main)} {tip}: {result.why}")
    return result


def requested_commit(block: dict[str, Any], head: Callable[[str], str | tuple[str, int]]) -> str | mergecheck.Unsaid:
    """The commit THE CHECK BEFORE THE SLOT reads for the block; ``head`` answers a ``head-of:`` branch's."""
    if (branch := revisions.head_of(block)) is None:
        return block["requested_revision"]
    try:
        sha = head(branch)
    except TimeoutError as exc:
        return mergecheck.Unsaid(str(exc))
    return sha if isinstance(sha, str) else mergecheck.Unsaid(one_line(sha[0]))


SHELL_WORDS = mergecheck.Unsaid("a shell could change its runner's words: give runner as an array")


def pin_check(block: dict[str, Any], facts: Facts | None, head: Callable[[str], str | tuple[str, int]],
              left: Callable[[], float]) -> mergecheck.Refused | mergecheck.Unsaid | None:
    """THE CHECK BEFORE THE SLOT's backend pin of one block: None where its leg would pass it, or nothing is asked."""
    if "runner" not in block or facts is None or {"--cpu", "--reads-no-config"}.intersection(block.get("leg_options", [])):
        return None
    if (argv := runtimes.literal_argv(block)) is None:
        return SHELL_WORDS
    if isinstance(sha := requested_commit(block, head), mergecheck.Unsaid):
        return sha
    try:
        if not inputs.have(facts.checkout, sha, left):
            return mergecheck.Unsaid(f"commit {sha} is not in the wave checkout, nor could it be fetched from origin")
        rc, said = leg.pin_judged(facts.checkout, sha, argv, left())
    except (OSError, ValueError) as exc:  # the budget's end, or a word no argv can hold
        return mergecheck.Unsaid(one_line(str(exc)))
    if rc == leg.UNPINNED:
        return mergecheck.Refused([one_line(said)])
    return mergecheck.Unsaid(one_line(said) or f"its reader ended with exit {rc}") if rc else None


def merge_check(block: dict[str, Any], facts: Facts | None, head: Callable[[str], str | tuple[str, int]],
                left: Callable[[], float]) -> mergecheck.Refused | mergecheck.Unsaid | None:
    """THE CHECK BEFORE THE SLOT (the header) of one block: None where it could count, or nothing is asked."""
    if "needs" not in block or not block.get("merge_evidence", True):
        return None
    if facts is None:
        return mergecheck.Unsaid("no --wave, so the project's file is not read")
    if (command := facts.order.checks.get(block["needs"])) is None:
        return None
    if (argv := runtimes.literal_argv(block)) is None:
        return SHELL_WORDS
    sha = requested_commit(block, head)
    return mergecheck.ask(facts.checkout, sha, command, argv, left) if isinstance(sha, str) else sha


@dataclass(frozen=True)
class Refusal:
    """One rule of THE CHECK BEFORE THE SLOT refusing one block, with its words."""
    block: dict[str, Any]
    rule: str  # "merge-check" or "backend pin"
    said: list[str]

    def line(self) -> str:
        return (f"{one_line(execution.shown(self.block['request_id']))}: the project's {self.rule} refuses it:"
                f" {quoted(' '.join(self.said))[:400]}")

    def text(self) -> str:
        """The worker's paragraph. The rule's lines are indented, so none reads as a marker."""
        block, at = self.block, f"in .github/fleet-leg, at {self.block['requested_revision']}"
        why = (f"the project's own check says this run could not count for a merge (merge-check {block['needs']} {at})"
               if self.rule == "merge-check" else f"its leg would refuse it at its start, by the project's backend pin ({at})")
        return "\n".join((f"EXECUTION_REFUSED {block['request_id']}: {why}:", *(f"    {line}" for line in self.said)))


def quoted(text: str) -> str:
    """A check's words for a line of stderr. ``wave drive`` looks for ``ASSIGN ALREADY <id>:`` anywhere in that stream,
    and one already running is not changed by a fix here, so no ``ASSIGN`` of the check's own is left as it was."""
    return text.replace("ASSIGN ", "\\u0041SSIGN ")


def refusal_text(refusals: list[Refusal]) -> str:
    """The worker's message of THE CHECK BEFORE THE SLOT."""
    closing = ("Nothing is reserved, for any request of this turn. Send every one of its blocks again, each refused one"
               " changed as its refusal says.")
    if any(refusal.rule == "merge-check" for refusal in refusals):
        closing += (" To run one that the merge-check refuses as it is, knowing that it is no merge evidence, add"
                    ' "merge_evidence": false to its block.')
        if any(refusal.rule == "backend pin" for refusal in refusals):
            closing += " That lifts the merge-check alone: a backend pin still applies."
    return "\n\n".join((*(refusal.text() for refusal in refusals), closing))


def wave_branches(directory: str) -> set[str] | str:
    """THE PRS IT HOLDS: the branches the wave's prep manifests name, or why they were not read."""
    branches: set[str] = set()
    for path in glob.glob(os.path.join(glob.escape(directory), "prep", "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                manifest: Any = json.load(f)
        except (OSError, ValueError):
            manifest = None
        match manifest:
            case {"branch": str(branch)}:
                branches.add(branch)
            case _:
                return f"no branch could be read off {execution.shown(path)}"
    return branches or f"{execution.shown(os.path.join(directory, 'prep'))} holds no prep manifest"


# THE MEASURED BRANCH's one read of the worker's worktree: the branch it is on, then whether the base's branch
# holds the measured commit too. Args: worktree, measured commit, the base's branch.
WORKTREE_BRANCH = r"""wt=$(expand_tilde "$1")
no() { printf '%s\n' "$1" >&2; exit 3; }
at() { git --no-replace-objects -C "$wt" merge-base --is-ancestor "$1" "$2" </dev/null 2>/dev/null; }
prefix=$(git -C "$wt" rev-parse --show-prefix </dev/null) || exit 3
[ -z "$prefix" ] || no "it is no worktree of its own"
ref=$(git -C "$wt" symbolic-ref --quiet HEAD </dev/null) || no "it is on no branch"
case "$ref" in refs/heads/*) ;; *) no "its HEAD names no branch" ;; esac
if [ "$ref" != "refs/heads/$3" ]; then
  at "$2" "$ref" || no "its branch ${ref#refs/heads/} does not hold the measured commit"
  # Only git's own two answers count: 2, there is no such branch (renamed, or deleted once merged), and then 1,
  # it does not hold the commit. Any other status is a failed read (a git before 2.43 has no --exists).
  git -C "$wt" show-ref --exists "refs/heads/$3" </dev/null 2>/dev/null
  case $? in
    0) at "$2" "refs/heads/$3"; held=$? ;;
    2) held=1 ;;
    *) held=unread ;;
  esac
  case $held in
    0) no "it is on ${ref#refs/heads/}, and the base's branch holds the measured commit" ;;
    1) ;;
    *) no "it is on ${ref#refs/heads/}, and whether the base's branch holds the measured commit could not be read" ;;
  esac
fi
printf '%s\n' "${ref#refs/heads/}"
"""


def measured_branch(cfg: Config, base: dict[str, Any], records: list[dict[str, Any]], facts: Facts, request_id: str,
                    measured: str) -> tuple[str, str]:
    """THE MEASURED BRANCH (the header) of the measurement ``request_id`` of the commit ``measured``: the branch
    to record beside the base's, or '', and what the call says of it ('' where the worktree is on the base's own)."""
    if "branch" not in base:
        return "", ""
    box, own = base["agent_host"], base["branch"]

    def only(why: str) -> tuple[str, str]:
        return "", f"only a PR from the base's branch {execution.shown(own)} is its own: {one_line(why)}"

    if (taken := execution.record_of(records, request_id)) is not None:
        # The registry keeps what the record says (its THE MEASUREMENT'S INPUTS), so that is what is said here.
        if not isinstance(kept := taken.get("measured_branch"), str):
            return only("its record was taken before this call, with no other")
        return kept, (f"a PR from {execution.shown(kept)} is its own too, beside the base's branch {execution.shown(own)}:"
                      " its record, taken before this call, names it")
    worker = (base["wave"], base["worker"])

    def of(record: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(execution.field(record, "request", name) for name in ("wave", "worker"))

    def live(record: dict[str, Any]) -> bool:
        return record.get("state") != "concluded" and execution.field(record, "request", "execution_host") == box

    trees = {checkout_key(path): path for record, path in standing_checkouts(records, base) if live(record)}
    if len(trees) != 1:
        return only(f"{len(trees) or 'no'} worktree{'s are' if trees else ' is'} recorded for its worker on {execution.shown(box)}")
    [(key, tree)] = trees.items()
    where = f"the worker's worktree {execution.shown(tree)} on {execution.shown(box)}"
    if any(live(record) and of(record) != worker and execution.field(record, "request", "standing") is True
           and checkout_key(execution.recorded_checkout(record) or "/") == key for record in records):
        return only(f"{where} is another worker's standing one too")
    try:
        argv = far_argv(cfg, box, [tree, measured, own])
        read = proc.run_tool(argv[0], argv[1:], stdin=(prelude(cfg, box) + WORKTREE_BRANCH).encode("utf-8", "surrogateescape"),
                             timeout=cross_timeout(cfg))
    except (BoxRefused, OSError) as exc:
        return only(f"{where} was not read ({exc})")
    if read.rc != 0:
        said = read.stderr.strip().splitlines()
        return only(f"{where} gives no other branch ({said[-1][:200] if said else f'exit {read.rc}'})")
    branch = read.stdout.removesuffix("\n")
    if branch == own:
        return "", ""
    if not ref_name_ok(branch):
        return only(f"{where} answered no branch name")
    others = wave_branches(facts.directory)
    if isinstance(others, str):
        return only(f"{where} is on {execution.shown(branch)}, and whether that is another task's is not known ({others})")
    others |= {claimed for record in records for key in ("owner_branch", "measured_branch")
               if isinstance(claimed := record.get(key), str) and of(record) != worker and measures(record, base["repository"])}
    if branch in others or branch == facts.main:
        return only(f"{where} is on {execution.shown(branch)}, which is another task's or the main branch")
    return branch, (f"a PR from {execution.shown(branch)} is its own too, beside the base's branch {execution.shown(own)}:"
                    f" {where} is on it, and it holds the measured commit")


def github(cfg: Config) -> GhSession:
    """THE PRS IT HOLDS' reads, every one a ``gh api`` call: one bounded attempt each, since the count is
    only advice, and of github.com whatever GH_HOST names, as the revisions beside it are read."""
    timeout = execution.gh_timeout(cfg)

    def run(name: str, args: Sequence[str]) -> proc.Completed:
        return proc.run_tool(name, [args[0], "--hostname", "github.com", *args[1:]], stdin=subprocess.DEVNULL, timeout=timeout)

    return GhSession(replace(load_pr_config(cfg.env), api_attempts=1), run=run)


def prs_held(base: dict[str, Any], block: dict[str, Any], pulls: dict[int, list[tuple[str, ...]] | str] | str) -> str:
    """THE PRS IT HOLDS: the line said of one measurement about to be asked."""
    shown_id = one_line(execution.shown(block["request_id"]))
    if isinstance(pulls, str):
        return (f"ASSIGN NOTE {shown_id}: the wave's open PRs were not counted against its declared inputs"
                f" ({one_line(pulls)}); it is asked all the same")
    held = [number for number, rows in pulls.items() if not isinstance(rows, str) and hits(rows, block["inputs"])]
    stored = measured_inputs(base, block)
    until = "until it concludes" + (
        " and, after a pass, until its own PR merges or closes (with none opened, until its worker hands back)"
        if "owner_branch" in stored and "settings_only" not in stored else "")
    numbers = " ".join(f"#{number}" for number in held)
    unread = "".join(f"; #{number} is not established ({one_line(rows)})" for number, rows in pulls.items() if isinstance(rows, str))
    return (f"ASSIGN INPUTS HOLD {shown_id}: {len(held)} of the wave's {len(pulls)} other open PRs change its declared"
            f" inputs{f' ({numbers})' if numbers else ''}; a PR that does waits {until}{unread}")


def shared_clone(block: dict[str, Any], base: dict[str, Any], records: list[dict[str, Any]], named: Sequence[str]) -> str:
    """THE SHARED CLONE (the header): why the block's checkout is refused, naming the worktree to use, or ''.
    ``named`` is what the wave file calls a checkout on the block's box."""
    if "checkout" not in block or "execution_host" not in block:
        return ""
    box, asked = block["execution_host"], checkout_key(block["checkout"])
    placed = [(record, path) for record in records if (path := execution.recorded_checkout(record))]
    standing = standing_checkouts(records, base)
    here = [path for record, path in standing if execution.field(record, "request", "execution_host") == box]
    own_clone = checkout_key(block["clone"]) if "clone" in block else ""
    if any(checkout_key(path) == asked for path in here):
        # Its own checkout, whatever else calls the path a clone; but no leg runs in the clone it is given.
        return "" if own_clone != asked else (
            f"its clone {execution.shown(block['clone'])} is its checkout, this worker's own on {execution.shown(box)}: give as clone"
            " the box's shared clone, which a leg never runs in")
    clones = {own_clone, *(checkout_key(path) for path in named)} - {""}
    clones |= {placement.worktree_clone(path) for record, path in placed if execution.field(record, "request", "execution_host") == box}
    if asked not in clones:
        return ""
    if here:
        use = f"the worktree recorded for this worker there, {execution.shown(here[0])}"
    else:
        # The agent host's worktree carries the plain name; a leg's on another box has that leg's suffix.
        name = next((os.path.basename(path.rstrip("/")) for record, path in standing if placement.worktree_clone(path)
                     and execution.field(record, "request", "execution_host") == base["agent_host"]),
                    placement.worker_word(base["worker"]))
        clone = os.path.normpath("/" + block["checkout"].lstrip("/")) if block["checkout"].startswith("/") else block["checkout"].rstrip("/")
        use = (f"this worker's worktree there, by the convention {execution.shown(clone + '-worktrees/' + name)}"
               " (none is recorded for it on that box)")
    return (f"its checkout {execution.shown(block['checkout'])} is the shared clone on {execution.shown(box)}, not a worktree:"
            f" give as checkout, and as the leg's --worktree, {use}")


def answering(records: list[dict[str, Any]], request_id: str) -> dict[str, Any] | None:
    """THE PLACED REQUEST's lookup: the record placed for ``request_id`` (its ``placed_for``), whatever its
    state and its box, the roster's present entries or not."""
    want = request_id.casefold()
    return next((r for r in records if isinstance(r.get("placed_for"), str) and r["placed_for"].casefold() == want), None)


def owned(record: dict[str, Any], block: dict[str, Any], base: dict[str, Any]) -> bool:
    """THE PLACEMENT's owner check: the record's request names this wave and this worker, and a placed record
    was placed for this very request id."""
    placed_for = record.get("placed_for")
    return (execution.field(record, "request", "wave") == base["wave"]
            and execution.field(record, "request", "worker") == base["worker"]
            and (placed_for is None or (isinstance(placed_for, str) and placed_for.casefold() == block["request_id"].casefold())))


def answers(record: dict[str, Any], block: dict[str, Any], base: dict[str, Any]) -> bool:
    """THE PLACEMENT's exact replay: the owner check, the request's kind, revision and purpose, and for a placed
    record a state past ``reserved`` (a placed run is never dispatched again). Anything else is a collision."""
    return (owned(record, block, base)
            and all(execution.field(record, "request", key) == block[key] for key in ("kind", "requested_revision", "purpose"))
            and not (record.get("placed_for") is not None and record.get("state") == "reserved"))


def collides(records: list[dict[str, Any]], block: dict[str, Any], base: dict[str, Any]) -> bool:
    """THE PLACEMENT's one collision rule: a record matches the block's id and is no exact replay of it (``answers``)."""
    placed, own = answering(records, block["request_id"]), execution.record_of(records, block["request_id"])
    return ((own is not None and isinstance(own.get("placed_for"), str))
            or (own is not None and "needs" in block and "execution_host" not in block)
            or any(found is not None and not answers(found, block, base)
                   for found in ((placed, own) if "needs" in block else (placed,))))


def would_ask(records: list[dict[str, Any]], block: dict[str, Any], base: dict[str, Any]) -> bool:
    """Whether a call that reads ``records`` asks for ``block``: neither it nor a run placed for it is past ``reserved``,
    no placed record answers it, and it does not collide with a record."""
    own = execution.record_of(records, block["request_id"])
    return (answering(records, block["request_id"]) is None and (own is None or own.get("state") == "reserved")
            and not collides(records, block, base))


def moved(block: dict[str, Any], box: str, clone: str, checkout: str, request_id: str) -> dict[str, Any]:
    """The block as placed on ``box``: its id, host, clone and worktree there, and the id it answers."""
    return {**block, "request_id": request_id, "execution_host": box, "clone": clone, "checkout": checkout,
            "placed_for": block["request_id"]}


@dataclass(frozen=True)
class Admitted:
    """One call as its admission left it (after any wake), which ``ask_blocks`` reads and does not change."""

    base: dict[str, Any]
    asking: list[dict[str, Any]]  # the selected blocks but those WHAT THE HALT REFUSES
    parsed: AssignArgs
    facts: Facts | None  # none without --wave
    fw: str
    site: str  # THE DISK CHECK: the coordinator's site override
    records: list[dict[str, Any]]
    reached: dict[str, tuple[str, str]]  # THE PROBE's word for each host
    woke: dict[str, str]
    refreshed: bool  # a wake re-read the listing, so this call places nothing (THE PLACEMENT)
    warnings: dict[str, str]
    checked_heads: dict[str, str]
    measured_branches: dict[str, str]  # THE MEASURED BRANCH of each measurement that has one


@dataclass
class Turn:
    """What the asking has come to. The caller makes it and ``ask_blocks`` fills it in, so that an I/O error
    raised part way leaves it readable: ``reconcile`` says whether that error is past a dispatch."""

    texts: list[str] = field(default_factory=lambda: list[str]())
    crowded: list[str] = field(default_factory=lambda: list[str]())  # THE QUEUE: the blocks a capacity or window refusal alone kept back
    action_required: list[str] = field(default_factory=lambda: list[str]())
    windows: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())  # THE WINDOW REFUSAL of each block refused by one alone
    refusal_status: int = 0
    unknown: bool = False
    reconcile: bool = False
    taken: dict[str, list[str]] = field(default_factory=lambda: dict[str, list[str]]())  # THE PLACEMENT: the worktrees this call placed a run in, per box
    probed: dict[str, tuple[str, str]] = field(default_factory=lambda: dict[str, tuple[str, str]]())  # ... and its alternates' probes, never a hold
    limited: dict[str, str] = field(default_factory=lambda: dict[str, str]())  # THE BOX RULES: each block a limit refused somewhere, and the limits
    dispatched: dict[str, int] = field(default_factory=lambda: dict[str, int]())  # dispatches absent from the listing, including named home runs
    ahead: dict[str, list[bool | None]] = field(default_factory=lambda: dict[str, list[bool | None]]())  # THE RANKING: whether each of those is a cpu run
    read: dict[str, runtimes.Box | str] = field(default_factory=lambda: dict[str, runtimes.Box | str]())  # ... and each box as read, or why not


@dataclass(frozen=True)
class Question:
    """One block as it is asked: the step's words, the boxes in order and what the registry holds of it."""

    block: dict[str, Any]
    shown_id: str
    record: dict[str, Any] | None
    verb: list[str]
    deadline: int
    boxes: list[str]
    movable: bool
    elsewhere: bool  # another box serves its need, whether or not this call may move it


@dataclass
class Asked:
    """What the boxes answered one ``Question``."""

    block: dict[str, Any]  # as asked last: moved to an alternate, or the worker's own
    answer: StepResult | None = None  # none when no box took it
    refusal: dict[str, Any] | None = None  # THE WINDOW REFUSAL of the last box asked
    holders: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())  # THE WINDOW REFUSAL of every box asked
    full: list[str] = field(default_factory=lambda: list[str]())
    limited: dict[str, str] = field(default_factory=lambda: dict[str, str]())  # THE BOX RULES: those of ``full`` that a limit refused, and the limit
    cramped: list[str] = field(default_factory=lambda: list[str]())
    skipped: list[str] = field(default_factory=lambda: list[str]())
    deferred: dict[str, str] = field(default_factory=lambda: dict[str, str]())  # THE LEG WITH ONE BOX: the boxes asked last, and the leg
    dozing: list[str] = field(default_factory=lambda: list[str]())  # the skipped ones that are asleep, reported only when no box takes the block
    ranked: dict[str, runtimes.Estimate | str] | None = None  # THE RANKING's estimates, or why a box has none; none when it was not made


def placement_write(cfg: Config, base: dict[str, Any], status: Status, block: dict[str, Any],
                    record: dict[str, Any] | None = None) -> bool:
    """The dispatched ``block``'s checkout unioned into the board (THE BOARD / RECOVERY BOUNDARY); with ``record``,
    an ALREADY one's, only where it matches. False when it was not written (said)."""
    if "checkout" not in block:
        return True
    if record is not None and (
        any(execution.field(record, "request", key) != base[key] for key in ("wave", "worker"))
        or execution.field(record, "request", "execution_host") != block["execution_host"]
        or execution.recorded_checkout(record) != block["checkout"]
    ):
        err(f"ASSIGN BOARD NOTE {execution.shown(block['request_id'])}: the registry's placement or owner"
            " differs from this request; reconcile it before recording a checkout")
        return False
    try:
        rc = record_placement(cfg, base["wave"], base["worker"], block["execution_host"], block["checkout"])
    except cli.Exit as exc:
        err(f"ASSIGN BOARD NOTE {execution.shown(block['request_id'])}: {exc.message};"
            " placement was not written, and remaining requests will still be handled")
        return False
    if rc == LEASE_LOST_STATUS:
        status.lost(f"the placement of {execution.shown(block['request_id'])}")
        err(f"ASSIGN LEASE LOST {execution.shown(block['request_id'])}: its placement write was refused on the lease (above)")
        return False
    if rc:
        err(f"ASSIGN BOARD NOTE {execution.shown(block['request_id'])}: placement write exit {rc};"
            " retry this assign call to repair the row without dispatching again")
    return rc == 0


def cpu_of(block: dict[str, Any]) -> bool | None:
    """Whether the request declares a cpu run (True) or a gpu one (False); None when it says neither."""
    options = block.get("leg_options", [])
    return True if "--cpu" in options else False if "--gpu" in options else None


def own_batch(batch: batchlog.Batch | batchlog.Identity, request: str, checkout: str) -> bool:
    """THE LEG WITH ONE BOX: whether a batch is the run of the record ``request`` at ``checkout``. One that names another
    request is another run, though it is in that checkout."""
    return batch.request == request if batch.request else batchlog.is_workers(batch, request, checkout)


def waiting_to_start(records: list[dict[str, Any]], box: str, seen: runtimes.Box,
                     its: Callable[[batchlog.Batch | batchlog.Identity, str, str], bool] = batchlog.is_workers) -> list[dict[str, Any]]:
    """THE RANKING: the records of the correctness runs the registry has assigned to ``box`` that have still to take an
    ordinary slot: no batch running, waiting or since ended there names their request or their checkout. None
    are counted where a batch does not say which it is, as it may be one of them. A run in the reserved
    slot (``reserved_by``) takes no other."""
    live = seen.live()
    if live is None:
        return []
    found: list[dict[str, Any]] = []
    for record in records:
        if (record.get("state") in ("concluded", "suspended") or execution.field(record, "request", "execution_host") != box
                or execution.field(record, "request", "kind") != "correctness" or execution.field(record, "request", "standing")
                or record.get("slot_reservation") or record.get("reserved_by")):
            continue
        request, checkout, created = str(record.get("request_id")), execution.recorded_checkout(record), str(record.get("created_at", ""))
        try:
            since = datetime.fromisoformat(created).timestamp()
        except ValueError:
            continue
        ended = [batch for batch in seen.log.batches if batch.ended.timestamp() >= since]
        if not any(its(batch, request, checkout) for batch in [*live, *ended]):
            found.append(record)
    return found


def answering_now(call: Admitted, turn: Turn, boxes: list[str]) -> list[str]:
    """Those of ``boxes`` that this call may ask, as far as is known."""
    known = {**call.reached, **turn.probed}
    return [box for box in boxes if box not in call.parsed.skip and known.get(box, ("up", ""))[0] == "up"]


def read_boxes(cfg: Config, turn: Turn, boxes: list[str]) -> None:
    """THE RANKING's read of each box not read yet in this call, all at once."""
    if unread := [box for box in boxes if box not in turn.read]:
        with ThreadPoolExecutor(max_workers=len(unread)) as pool:
            for box, (word, read) in zip(unread, pool.map(functools.partial(read_box, cfg), unread)):
                turn.read[box] = read
                if word is not None:
                    turn.probed.setdefault(box, word)


def one_box_only(record: dict[str, Any], box: str) -> bool:
    """A LEG WITH ONE BOX (the header): an outstanding record on ``box`` that could not have gone to another."""
    return (record.get("state") not in ("concluded", "suspended") and execution.field(record, "request", "execution_host") == box
            and execution.field(record, "request", "kind") == "correctness"
            and not any(record.get(mark) for mark in ("movable", "tip_run", "slot_reservation")))


def boxes_for(cfg: Config, facts: Facts | None, block: dict[str, Any]) -> list[str]:
    """THE PLACEMENT: every box that may take the block, in order: its own, then those the wave places its need on."""
    home = block.get("execution_host")
    own = [home] if home is not None else []
    if "needs" not in block or facts is None or facts.order.problem:
        return own
    return own + [box for box in need_boxes(cfg, facts, block["needs"], own) if not facts.rules.shut(box, block["needs"])]


def need_boxes(cfg: Config, facts: Facts, need: str, skip: Sequence[str] = ()) -> list[str]:
    """THE PLACEMENT's boxes of a need, in order, those THE BOX RULES close included."""
    return placement.candidates(need, facts.needs, facts.order, cfg.boxes.split(), skip=skip, within=facts.within)


def closed_to(facts: Facts | None, block: dict[str, Any]) -> str:
    """THE BOX RULES: why the box that ``block`` names is closed to it, or ''."""
    return facts.rules.shut(block.get("execution_host", ""), block.get("needs", "")) if facts is not None else ""


def leg_kept_waiting(turn: Turn, box: str, bound: list[dict[str, Any]]) -> str:
    """THE LEG WITH ONE BOX: the request id of one of the records ``bound`` that waits on ``box``, or ''."""
    seen = turn.read[box]
    if isinstance(seen, str):
        unstarted = [record for record in bound if record.get("state") != "running" and not execution.field(record, "request", "standing")]
    else:
        queued = [batch for line in seen.events("waiting") if (batch := batchlog.identity_of(line.get("batch"))) is not None]
        for record in bound:
            request = str(record.get("request_id"))
            checkout = "" if execution.field(record, "request", "standing") else execution.recorded_checkout(record)
            if any(own_batch(batch, request, checkout) for batch in queued):
                return request
        unstarted = waiting_to_start(bound, box, seen, own_batch)
    return str(unstarted[0].get("request_id")) if unstarted else ""


def ask_last(cfg: Config, call: Admitted, turn: Turn, question: Question, asked: Asked, boxes: list[str]) -> None:
    """THE LEG WITH ONE BOX over ``boxes``, into ``asked.deferred``."""
    beside = {box: str(b["request_id"]) for b in call.asking if b is not question.block and b["kind"] == "correctness"
              and would_ask(call.records, b, call.base) for box in boxes if boxes_for(cfg, call.facts, b) == [box]}
    bound = {box: found for box in boxes if box not in beside and (found := [r for r in call.records if one_box_only(r, box)])}
    read_boxes(cfg, turn, list(bound))
    for box in boxes:
        if request := beside.get(box) or (leg_kept_waiting(turn, box, bound[box]) if box in bound else ""):
            asked.deferred[box] = request


def ranking(cfg: Config, call: Admitted, turn: Turn, question: Question, asked: Asked, boxes: list[str]) -> list[str]:
    """THE RANKING (the header): the alternates in the order to ask them; ``asked.ranked`` says by what."""
    asking = answering_now(call, turn, boxes)
    command = runtimes.command_of(question.block)
    if len(asking) < 2 or not command or call.facts is None:
        return boxes
    read_boxes(cfg, turn, asking)
    asked.ranked = {}
    for box in asking:
        read = turn.read[box]
        if isinstance(read, str):
            asked.ranked[box] = "its batch log and slots were not read"
            err(f"ASSIGN NOTE {question.shown_id}: {execution.shown(box)} keeps its place, unranked: {asked.ranked[box]} ({read})")
            continue
        try:
            cap, tokens = box_correctness_slots(cfg, box), box_gpu_tokens(cfg, box)
            shared = box_cpu_on_tokens(cfg, box)
        except SpecError as exc:
            asked.ranked[box] = "its slot settings were not read"
            err(f"ASSIGN NOTE {question.shown_id}: {execution.shown(box)} keeps its place, unranked: {exc}")
            continue
        tokens = 0 if tokens >= cap else tokens
        held = slot.slot_reservations(call.records, box) if cap > 1 else []
        reservation = slot.Reservation(cap, str(held[0].get("request_id")), False) if held else None
        lane = slot.lane_slot(cap, tokens, reservation, shared)
        slots_of = functools.partial(slot.slot_order, cap, tokens, reservation=reservation, lane=lane, short=False, cpu_on_tokens=shared)
        pending = [*([None] * len(waiting_to_start(call.records, box, read))), *turn.ahead.get(box, [])]
        asked.ranked[box] = runtimes.estimate(read, call.facts.clones.get(box, ""), command, cap, slots_of, cpu_of(question.block), pending)
    return runtimes.ranked(boxes, {box: found.finish for box, found in asked.ranked.items() if isinstance(found, runtimes.Estimate)})


def rule_said(asked: Asked, box: str, tried: str, need: str) -> str:
    """Why ``box`` was asked when it was, for the ``placed:`` line: what was tried before it, then THE RANKING's
    rule. The times placed the run only where they were compared, with another box's not tried yet; else the order
    did, and what is known of this box's time is added."""
    ordered = tried or f"the first box of need {need}'s order"
    if asked.ranked is None or box not in asked.ranked:
        return ordered
    found = asked.ranked[box]
    if isinstance(found, str):
        return f"{ordered}; {found}"
    gone = {*asked.full, *asked.cramped, *asked.skipped, *(() if box in asked.deferred else asked.deferred)}
    left = sum(isinstance(other, runtimes.Estimate) for name, other in asked.ranked.items() if name not in gone)
    if left < 2:
        return f"{ordered}; no other box{' left' * bool(tried)} has an estimate to compare; expected to finish {found.said()}"
    return f"{tried}; of those left, " * bool(tried) + f"expected to finish first of the {left} boxes with an estimate, {found.said()}"


def ask_boxes(cfg: Config, call: Admitted, turn: Turn, question: Question, *, take: Step, ask: Probe) -> Asked:
    """THE PLACEMENT of one block: its step asked on each box in turn until one gives an outcome other than a
    full box or no room."""
    base, block, shown_id, record = call.base, question.block, question.shown_id, question.record
    request_id, kind, home = block["request_id"], block["kind"], block.get("execution_host")
    clones: dict[str, str] = call.facts.clones if call.facts is not None else {}
    disk = call.facts.order.disk if call.facts is not None else leg.DiskPolicy()
    asked = Asked(block)

    def in_turn() -> Iterator[str]:
        # The alternates are ranked only once one is wanted: a home that takes the run costs no read of them.
        alternates = [box for box in question.boxes if box != home]
        # A request reserved on its box is asked there alone: the registry refuses it a second record.
        choice = question.movable and record is None
        if home is not None:
            if choice and alternates:
                ask_last(cfg, call, turn, question, asked, [home])
            if home not in asked.deferred:
                yield home
        left = [*([home] if home in asked.deferred else []), *alternates]
        if choice and len(left) > 1:
            ask_last(cfg, call, turn, question, asked, answering_now(call, turn, alternates))
        if asked.deferred.keys() >= set(left):
            asked.deferred.clear()  # one on every box left: the order is as without them
        for box, request in asked.deferred.items():
            err(f"ASSIGN NOTE {question.shown_id}: {execution.shown(box)} is asked last: {execution.shown(request)} waits there"
                " and can run on no other box")
        order = [*(box for box in left if box == home), *ranking(cfg, call, turn, question, asked, alternates)]
        yield from (box for box in order if box not in asked.deferred)
        yield from (box for box in order if box in asked.deferred)

    for box in in_turn():
        if box == home:
            asked.block = block
        elif box in call.parsed.skip:
            err(f"ASSIGN NOTE {shown_id}: {execution.shown(box)} is skipped: --skip names it")
            asked.skipped.append(box)
            continue
        else:
            clone: str = clones.get(box, "")
            index = placement.worktree_index(call.records, box, clone, base["worker"], turn.taken.get(box, []))
            asked.block = moved(block, box, clone, placement.placed_worktree(clone, base["worker"], index),
                                placement.placed_id(request_id, box))
            if not is_local(cfg, box):
                if box not in turn.probed:
                    turn.probed[box] = call.reached.get(box) or ask(cfg, box)
                word, said = turn.probed[box]
                if word != "up":
                    err(f"ASSIGN NOTE {shown_id}: {execution.shown(box)} is skipped: it is no answering box here"
                        f" ({word}{': ' + said if said else ''}), and this call wakes no alternate")
                    asked.skipped.append(box)
                    if word == "asleep":
                        asked.dozing.append(box)
                    continue
        if question.movable and disk.writes and call.site != "0" and in_roster(cfg, box):
            claims = leg.disk_claims(call.records, box, request_id, turn.dispatched.get(box, 0))
            room = disk_room(cfg, box, call.site or disk.floor or "20", disk.writes, claims, asked.block["clone"], asked.block["checkout"])
            if room.rc == 3:
                asked.cramped.append(box)
                if record is not None:
                    err(f"ASSIGN NO ROOM {shown_id} {execution.shown(box)}: {room.out}; already reserved here")
                    break
                err(f"ASSIGN NO ROOM {shown_id} {execution.shown(box)}: {room.out}; asking the next box")
                continue
            if room.rc:
                err(f"ASSIGN NOTE {shown_id}: cannot read free space on {execution.shown(box)}"
                    f" (exit {room.rc}); asked as before")
        limit = call.facts.rules.limit(box, block["needs"]) if call.facts is not None and "needs" in block else None
        payload = payload_of(base, asked.block, owed=request_id in call.parsed.owed, movable=question.elsewhere, limit=limit)
        if request_id in call.checked_heads:
            payload["resolved_revision"] = call.checked_heads[request_id]
        if request_id in call.measured_branches:
            payload["measured_branch"] = call.measured_branches[request_id]  # registry.py, THE MEASUREMENT'S INPUTS
        answer = take(cfg, question.verb, payload)
        if kind == "correctness" and record is None and (answer.rc in (0, 4) or answer.unreachable):
            turn.dispatched[box] = turn.dispatched.get(box, 0) + 1
            turn.ahead.setdefault(box, []).append(cpu_of(block))
        told = refusal_answer(answer)
        asked.refusal = window_refusal(request_id, answer, told, question.deadline)
        if asked.refusal is not None:
            asked.holders.append(asked.refusal)
        if at_limit := limit_refusal(told):
            asked.limited[box] = at_limit
            err(f"ASSIGN AT LIMIT {shown_id} {execution.shown(box)}: {placement.RULES_FILE} lets it take {at_limit} (above)"
                + ("; already reserved here" if record is not None else "; asking the next box" if question.movable else ""))
        if answer.rc == ASSIGN_CAPACITY and question.movable:
            if not at_limit:
                err(f"ASSIGN FULL {shown_id} {execution.shown(box)}: no correctness slot is free there now, or a"
                    " measurement holds it (above); asking the next box")
            asked.full.append(box)
            if record is not None:
                break  # reserved here: the registry refuses it a second record on another box
            continue
        if answer.rc == ASSIGN_CAPACITY:
            turn.crowded.append(request_id)
            # A block that is not placed reads the capacity refusal as every other caller does: exit 1.
            answer = StepResult(1, answer.out, answer.diagnostic)
        asked.answer = answer
        break
    return asked


def ask_blocks(cfg: Config, call: Admitted, status: Status, turn: Turn, *, take: Step, ask: Probe) -> None:
    """Each such block's one outcome (THE ASSIGNMENT), in file order: said on stderr, and in ``turn`` and ``status``."""
    base, facts = call.base, call.facts
    clones: dict[str, str] = facts.clones if facts is not None else {}  # none without --wave
    for block in call.asking:
        request_id, kind = block["request_id"], block["kind"]
        home: str | None = block.get("execution_host")
        shown_id = execution.shown(request_id) if request_id.isprintable() else ascii(request_id)
        if status.lease_lost:
            # Every later call would be refused under the lease lock too: a lost lease ends the asking.
            err(f"ASSIGN SKIPPED {shown_id}: the lease was lost ({status.lease_lost}); nothing asked")
            continue
        record = execution.record_of(call.records, request_id)
        placed = answering(call.records, request_id)
        if collides(call.records, block, base):
            # One generic line, which names no other record.
            why = f"request id {shown_id} collides with an existing record; resend under a fresh request id"
            err(f"ASSIGN REFUSED {shown_id}: {why}; nothing asked")
            turn.action_required.append(f"{shown_id}: {why}")
            turn.refusal_status = ASSIGN_ACTION_REQUIRED
            continue
        if placed is not None:
            there = str(execution.field(placed, "request", "execution_host"))
            block = moved(block, there, clones.get(there, ""),
                          execution.recorded_checkout(placed), str(placed["request_id"]))
            record = placed
        if record is not None and record.get("state") != "reserved":
            if not placement_write(cfg, base, status, block, record):
                turn.refusal_status = turn.refusal_status or 1
            stored = {key: record[key] for key in ("inputs", "owner_branch", "settings_only") if key in record}
            if (asked := measured_inputs(base, block)) != stored:
                # A replay naming other inputs must not read as their protection (THE MEASUREMENT'S OWNER).
                err(f"ASSIGN INPUTS DIFFER {shown_id}: the registry's record declares"
                    f" {json.dumps(stored) if stored else 'no inputs'}, and this request"
                    f" {json.dumps(asked) if asked else 'none'}; a record's inputs are fixed when it is"
                    " taken, and only the record's are protected")
                turn.action_required.append(f"{shown_id}: the dispatched record's inputs are fixed; ask the worker which it measures")
                turn.refusal_status = ASSIGN_ACTION_REQUIRED  # no retry changes a fixed field
            err(f"ASSIGN ALREADY {block['request_id']}: the registry holds it {execution.jq_text(record.get('state'))};"
                " an earlier call dispatched it, so it is not asked or assigned again")
            continue
        if placed is None and home is not None:
            answered, why = call.reached.get(home, ("up", ""))
            if answered == "asleep":
                how = call.woke.get(home, f"wake it (wake-lab.sh --wait {execution.shown(home)}; a box with no waking NIC"
                                          " needs a person) and")
                err(f"ASSIGN ASLEEP {shown_id} {execution.shown(home)}: it does not answer ssh from here ({why});"
                    f" nothing asked: {how} assign again")
                turn.refusal_status = turn.refusal_status or 1
                continue
            if answered == "unready":
                err(f"ASSIGN NOT READY {shown_id} {execution.shown(home)}: {why}; nothing asked:"
                    " check it (wake-lab.sh status) and assign again")
                turn.refusal_status = turn.refusal_status or 1
                continue
        holding = [b for b, (word, _) in call.reached.items() if word in ("asleep", "unready")]
        if holding:
            which = "asleep or unready" if any(call.reached[b][0] == "unready" for b in holding) else "asleep"
            err(f"ASSIGN HELD {shown_id}: held with this call's {which} box(es) {' '.join(map(execution.shown, holding))};"
                " nothing asked: the same call assigns it once they answer")
            turn.refusal_status = turn.refusal_status or 1
            continue
        if placed is None and home is not None and call.reached.get(home, ("up", ""))[0] == "unprobed":
            err(f"ASSIGN NOTE {shown_id}: {execution.shown(home)} was not probed ({call.reached[home][1]}); asked as before")
        deadline = measurement_deadline(call.parsed.deadline, block) if kind == "measurement" else 0
        verb = ["execution", "run"] if kind == "correctness" else [
            "execution", "window", *(["--no-gap"] if call.parsed.no_gap else []),
            "--deadline", str(deadline), block["execution_host"]]
        # THE PLACEMENT: the boxes this block is asked on, in order -- its own (or the one an earlier call
        # placed it on), then, for a need, every other eligible box, each asked only after a capacity refusal.
        movable = "needs" in block and facts is not None and not facts.order.problem and not call.refreshed
        could = boxes_for(cfg, facts, block)
        boxes = could if movable else [home] if home is not None else []
        got = ask_boxes(cfg, call, turn, Question(block, shown_id, record, verb, deadline, boxes, movable, len(could) > 1), take=take, ask=ask)
        asked, answer, full = got.block, got.answer, got.full
        last = ", ".join(f"{execution.shown(b)} (leg {execution.shown(leg_id)} waits there and can run on no other box)"
                         for b, leg_id in got.deferred.items())
        limits = ", ".join(f"{execution.shown(b)} ({said})" for b, said in got.limited.items())
        if limits:
            turn.limited[request_id] = limits
        slotless = [execution.shown(b) for b in full if b not in got.limited]
        shut = [execution.shown(b) for b in need_boxes(cfg, facts, block["needs"]) if facts.rules.shut(b, block["needs"])] if (
            movable and facts is not None) else []
        tried = "; ".join(([f"asked last: {last}"] if last else []) + ([f"full: {' '.join(slotless)}"] if slotless else [])
                          + ([f"at its limit: {limits}"] if limits else []) + ([f"closed: {' '.join(shut)}"] if shut else [])
                          + ([f"no room: {' '.join(map(execution.shown, got.cramped))}"] if got.cramped else [])
                          + ([f"skipped: {' '.join(map(execution.shown, got.skipped))}"] if got.skipped else []))
        if answer is None:
            err(f"ASSIGN REFUSED {shown_id}: no box took it ({tried or ('a wake this call re-read the listing, so the next call places it' if call.refreshed else 'no box to ask')}); nothing assigned:"
                " the same call asks again"
                + (f"; asleep and eligible: {' '.join(map(execution.shown, got.dozing))} (wake one first, wake-lab.sh --wait"
                   " <box>, and it is asked too)" if got.dozing else ""))
            # A host that held the call would have held this block too, so ``asleep`` is alternates alone.
            status.asleep += [box for box in got.dozing if box not in status.asleep]
            status.alternates = bool(status.asleep)
            if (held := soonest(got.holders)) is not None:
                turn.windows.append(held)
            elif not full:
                turn.refusal_status = turn.refusal_status or 1
            if full:
                turn.crowded.append(request_id)
            continue
        box = asked["execution_host"]
        if answer.rc == 4 or answer.unreachable:
            detail = answer.diagnostic or "above"
            turn.reconcile = True
            err(f"ASSIGN UNKNOWN {shown_id}: the {verb[1]}'s outcome is unknown ({detail});"
                " reconcile it, never retry it blind")
            turn.unknown = True
            continue
        if answer.rc == LEASE_LOST_STATUS:
            status.lost(f"the {verb[1]} of {shown_id}")
            err(f"ASSIGN LEASE LOST {shown_id}: the {verb[1]} was refused on the lease (above); nothing assigned")
            continue
        if answer.rc != 0:
            # A window exiting 3 is pending (registry.py, THE PENDING WINDOW): refused for now, asked again later.
            pending = "; it is pending: ask again once the box's records conclude" if verb[1] == "window" and answer.rc == 3 else ""
            err(f"ASSIGN REFUSED {shown_id}: the {verb[1]} exited {answer.rc} (above); nothing assigned{pending}")
            if answer.rc in (2, ASSIGN_ACTION_REQUIRED):
                detail = answer.diagnostic or "inspect the assignment diagnostic before retrying"
                turn.action_required.append(f"{shown_id}: {detail}")
                turn.refusal_status = ASSIGN_ACTION_REQUIRED
            elif got.refusal is not None:
                turn.windows.append(got.refusal)
                if request_id not in turn.crowded:
                    turn.crowded.append(request_id)
            elif request_id not in turn.crowded:
                turn.refusal_status = turn.refusal_status or 1
            continue
        turn.reconcile = True
        if "placed_for" in asked:
            turn.taken.setdefault(box, []).append(asked["checkout"])
        if not placement_write(cfg, base, status, asked):
            turn.refusal_status = turn.refusal_status or 1
        revision = assigned_revision(answer.out, asked)
        if revision is None:
            err(f"ASSIGN UNKNOWN {asked['request_id']}: dispatched, but no resolved_revision could be read off its record (above);"
                " reconcile it, and assign its resolved_revision by hand")
            turn.unknown = True
            continue
        # A window retry can return its original record without resolving the branch again.
        if request_id in call.checked_heads and revision != call.checked_heads[request_id]:
            err(f"ASSIGN UNKNOWN {shown_id}: window returned {revision}, checked {call.checked_heads[request_id]};"
                " reconcile the existing window before assigning it")
            turn.unknown = True
            continue
        command = asked["command"] if "command" in asked else leg_command(call.fw, asked, revision)
        where = ""
        if "placed_for" in asked or got.deferred:
            reason = rule_said(got, box, tried, block["needs"])
            where = f"{box} (request {request_id}; {reason})"
            err(f"ASSIGN PLACED {asked['request_id']} {box}: for request {request_id}; {reason}")
        turn.texts.append(assignment_text(asked, command, revision, where, deadline, call.warnings.get(request_id, ""),
                                          base.get("note", "")))
        err(f"ASSIGN ASSIGNED {asked['request_id']} {kind} {box} {revision}")


def cmd_assign(cfg: Config, args: list[str], *, call: Step | None = None, resend: Unstick | None = None,
               reach: Probe | None = None, rouse: Wake | None = None) -> int:
    take = call or step  # each read at call time, so a test patches the module's step
    tell = resend or unstick  # ... and its unstick
    ask = reach or probe  # ... and its probe
    rise = rouse or wake  # ... and its wake
    hold = lease_held  # ... and its lease check
    parsed = parse(args)
    status = Status("not-asked" if parsed.unstick is None else "nothing-assigned")

    def finish(rc: int, last: str = "") -> int:
        """The exit, a lost lease winning over every other outcome, and THE STATUS written for it; ``last``
        (the ACTION REQUIRED summary) is said after the status, so it stays stderr's final line."""
        rc = LEASE_LOST_STATUS if status.lease_lost else rc
        if parsed.status:
            write_status(parsed.status, rc, status)
        if last:
            err(last)
        return rc

    try:
        base: Any = json.loads(read_text(parsed.base, "the base"))
    except ValueError:
        base = None
    problem = base_problem(base)
    if problem:
        die(f"execution assign: {problem} ({execution.shown(parsed.base)})")
    if base["transport"] == "cli" and parsed.unstick is None:
        # THE CLI WORKER'S RESUME (the header): a call that cannot resume the worker asks nothing.
        die(f"execution assign: the base names a CLI worker (transport cli; {execution.shown(parsed.base)}), which only"
            " --message <file> --unstick <agent-box> <worker> resumes with the assignments (assign writes that file:"
            " name a new one, never a note of yours); --wake wakes an asleep execution host, never the worker;"
            " nothing asked")
    read = read_blocks(read_text(parsed.requests, "the requests"))
    if isinstance(read, str):
        die(f"execution assign: {read} in {execution.shown(parsed.requests)}")
    fw = fleet_worker_word(cfg)
    blocks: list[dict[str, Any]] = []
    for n, block in enumerate(read, 1):
        problem = block_problem(block)
        if problem:
            name = cast(dict[str, Any], block).get("request_id") if isinstance(block, dict) else None
            label = f" ({name})" if isinstance(name, str) and execution.shown(name) == name else ""
            die(f"execution assign: block {n}{label} {problem}; nothing assigned")
        fields = cast(dict[str, Any], block)
        if fields["kind"] == "measurement" and "inputs" in base:
            # Drift approval, comparison, dispatch and replay must see exactly the same declaration.
            combined = list(dict.fromkeys([*fields.get("inputs", []), *base["inputs"]]))
            if problem := inputs_problem(combined):
                die(f"execution assign: block {n} with the base's inputs: {problem}; nothing assigned")
            fields["inputs"] = combined
        blocks.append(fields)
    ids = [block["request_id"] for block in blocks]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        die(f"execution assign: {', '.join(twice)} named by two blocks; nothing assigned")
    missing = [i for i in parsed.only if i not in ids]
    if missing:
        die(f"execution assign: --request {', '.join(missing)} names no block; nothing assigned")
    selected = [block for block in blocks if not parsed.only or block["request_id"] in parsed.only]
    for flag, approved in (("--allow-suspend", parsed.allow), ("--allow-drift", parsed.drift)):
        eligible = {b["request_id"] for b in selected if b["kind"] == "measurement" and (flag != "--allow-drift" or "inputs" in b)}
        if unasked := [i for i in approved if i not in eligible]:
            qualifier = " with declared inputs" if flag == "--allow-drift" else ""
            die(f"execution assign: {flag} {', '.join(map(execution.shown, unasked))} names no measurement this call assigns"
                f"{qualifier}; nothing assigned")
    correctness = {b["request_id"] for b in selected if b["kind"] == "correctness"}
    if unasked := [i for i in parsed.owed if i not in correctness]:
        die(f"execution assign: --owed {', '.join(map(execution.shown, unasked))} names no correctness request this call"
            " assigns; nothing assigned")
    base_fields = cast(dict[str, Any], base)
    # THE PLACEMENT's facts: the wave's places and, when a block names a need, the project's order.
    facts: Facts | None = load_facts(parsed.wave, base_fields, any("needs" in block for block in selected),
                                     cfg.boxes.split()) if parsed.wave else None
    if facts is not None:
        # THE BOX RULES, before anything is asked.
        if facts.rules.problem:
            why = one_line(facts.rules.problem)
            err(f"ASSIGN REFUSED: {why}; nothing asked")
            return finish(ASSIGN_ACTION_REQUIRED, ACTION_REQUIRED_LINE + why)
        served = {need for needs in facts.needs.values() for need in needs}
        ruled = {need for part in (facts.rules.limits, facts.rules.closed) for needs in part.values() for need in needs}
        if stray := sorted(ruled - served - {placement.EVERY_REQUEST}):
            err(f"ASSIGN NOTE: {placement.RULES_FILE} has a rule for need {', '.join(stray)}, which the wave file places on no box")

    def read_records() -> list[dict[str, Any]] | None:
        """The registry's records, or None for an unreadable registry (said); a new admission has found no host asleep."""
        status.asleep = []
        done = execution.listing(cfg)
        records = execution.records_of(done.out) if done.rc == 0 and not done.unreachable else None
        if records is None:
            # stdout is the message alone: nothing on it may read as an assignment.
            if done.out:
                aside(done.out.rstrip("\n"))
            aside(f"ASSIGN UNKNOWN: the registry on {cfg.anchor} could not be read; nothing asked")
        return records

    def hand_over(message: str, standing: str) -> int:
        """The message printed, written to ``--message`` and sent by ``--unstick``: 0, or 4 where that did not land.
        ``standing`` is what the call left in the registry, for the line on a failed unstick."""
        cli.say(message)
        sys.stdout.flush()
        if parsed.message:
            try:
                with open(parsed.message, "w", encoding="utf-8") as f:
                    f.write(message + "\n")
            except OSError as exc:
                status.unstick = "not-asked" if parsed.unstick is None else "message-unwritten"
                err(f"ASSIGN UNKNOWN: the message could not be written to {execution.shown(parsed.message)}"
                    f" ({exc.strerror}); it is the text above")
                return 4
        if parsed.unstick is not None and status.lease_lost:
            status.unstick = "lease-lost"
            err(f"ASSIGN UNSTICK SKIPPED: the lease was lost ({status.lease_lost}); the assignments above are"
                f" dispatched and kept in {execution.shown(parsed.message)} for the lease's holder")
        elif parsed.unstick is not None:
            box, name = parsed.unstick
            # A failed relay can leave the worker resumed with no observed result.
            status.unstick = "failed"
            sent = tell(cfg, box, name, parsed.message)
            status.unstick, status.tally = ("landed" if sent.rc == 0 else "failed"), said_lines(sent.out)
            if sent.rc == LEASE_LOST_STATUS:
                status.lost(f"the unstick of {box}/{name}")
            if sent.rc != 0:
                err(f"ASSIGN UNSTICK FAILED {box}/{name}: {standing}; once the worker's state is"
                    f" known, resend with: fleet-worker.sh unstick {shlex.quote(box)} {shlex.quote(name)} --message"
                    f" {execution.shown(parsed.message)} -- never assign again")
                return 4
        return 0

    records = read_records()
    if records is None:
        return finish(4)
    # WHAT THE HALT REFUSES, before any host is probed: those blocks leave the call here, said.
    stopped: list[str] = []
    asking = selected
    if would := [block for block in selected if would_ask(records, block, base_fields)]:
        # A box-less block has no host before it is placed, and the halt's rule reads none.
        halted = halt_refusals(cfg, [payload_of(base_fields, {"execution_host": "", **block}, owed=block["request_id"] in parsed.owed)
                                     for block in would])
        if halted == LEASE_LOST_STATUS:
            status.lost("the halt check")
            err("ASSIGN LEASE LOST: the halt check was refused on the lease (above); nothing asked")
            return finish(LEASE_LOST_STATUS)
        if isinstance(halted, int):
            err("ASSIGN HALT UNREAD: whether a halt refuses these requests could not be read (above); nothing asked:"
                " the same call asks again")
            return finish(halted)
        for block in would:
            if (why := halted.get(block["request_id"])) is not None:
                shown_id, why = one_line(execution.shown(block["request_id"])), one_line(why)
                err(f"ASSIGN REFUSED {shown_id}: {why}; nothing asked")
                stopped.append(f"{shown_id}: {why}")
        asking = [block for block in selected if block["request_id"] not in halted]

    def probe_hosts(records: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
        """THE PROBE: each roster host a block to be asked names, once; those asleep in ``status.asleep``."""
        reached: dict[str, tuple[str, str]] = {}
        for block in asking:
            if "execution_host" not in block or closed_to(facts, block) or not would_ask(records, block, base_fields):
                continue  # THE PLACEMENT probes its boxes as it reaches them; THE BOX RULES refuse a closed one
            box = block["execution_host"]
            if not is_local(cfg, box) and in_roster(cfg, box) and box not in reached:
                reached[box] = ask(cfg, box)
                if reached[box][0] == "asleep":
                    status.asleep.append(box)
        return reached

    # THE PROBE, before anything is asked. While any host sleeps the whole call is held (THE HELD CALL),
    # so a worker is never resumed with part of a turn.
    reached = probe_hosts(records)
    # THE PLACEMENT, before anything is asked or woken: a request that names no box and cannot be placed
    # (no --wave, an unreadable order, no eligible box), or that names a box the wave places for other needs,
    # is action required, and holds the whole call. Run again on the listing a wake refreshes.
    def unplaceable(listed: list[dict[str, Any]]) -> list[str]:
        refused: list[str] = []
        for block in asking:
            if "needs" not in block or answering(listed, block["request_id"]) is not None:
                continue  # a placed record answers it: the block loop's owner check and replay rules
            own = execution.record_of(listed, block["request_id"])
            if (own is not None and own.get("state") != "reserved" and "execution_host" in block
                    and owned(own, block, base_fields)):
                continue  # this worker's dispatched home run is ALREADY, its board repaired whatever the wave says now
            shown_id = execution.shown(block["request_id"])
            need = block["needs"]
            if facts and facts.order.disk.problem:
                why = one_line(f"cannot read project disk settings: {facts.order.disk.problem}")
            elif "execution_host" in block:
                # A named box the wave places, but not for this need, contradicts the request: never dispatched there.
                home = block["execution_host"]
                why = (f"it names {home} and need {need}, and the wave places {home} for"
                       f" {' '.join(facts.needs[home])} only: name a box that runs {need}, or none"
                       if facts is not None and home in facts.needs and need not in facts.needs[home] else "")
            elif facts is None or facts.order.problem:
                why = ("a request that names no box is placed from its wave's facts: assign it with --wave <wave.json>"
                       if facts is None else f"its need {need} cannot be ranked: {facts.order.problem}")
            else:
                able = need_boxes(cfg, facts, need)
                shut = [f"{execution.shown(box)} ({said})" for box in able if (said := facts.rules.shut(box, need))]
                why = (f"no box of the wave's places on the roster serves need {need}" if not able
                       else f"{placement.RULES_FILE} closes every box that serves need {need}: {', '.join(shut)}"
                       if len(shut) == len(able) else "")
            if why:
                err(f"ASSIGN REFUSED {shown_id}: {why}; nothing asked")
                refused.append(f"{shown_id}: {why}")
        return refused

    def shut_out(listed: list[dict[str, Any]]) -> list[str]:
        """THE BOX RULES over the blocks this call would ask on the box they name: each refused one, said."""
        refused: list[str] = []
        for block in asking:
            if (said := closed_to(facts, block)) and would_ask(listed, block, base_fields):
                shown_id = one_line(execution.shown(block["request_id"]))
                what = f"need {block['needs']}" if "needs" in block else "this request"
                why = f"{execution.shown(block['execution_host'])} is closed to {what} by {placement.RULES_FILE}: {said}"
                err(f"ASSIGN REFUSED {shown_id}: {why}; nothing asked")
                refused.append(f"{shown_id}: {why}")
        return refused

    def in_clone(listed: list[dict[str, Any]]) -> list[str]:
        """THE SHARED CLONE over the blocks this call would ask: each refused one, said."""
        refused: list[str] = []
        for block in asking:
            if not would_ask(listed, block, base_fields):
                continue
            why = shared_clone(block, base_fields, listed, facts.shared.get(block.get("execution_host", ""), []) if facts else [])
            if why:
                shown_id = execution.shown(block["request_id"])
                err(f"ASSIGN REFUSED {shown_id}: {why}; nothing asked")
                refused.append(f"{shown_id}: {why}")
        return refused

    warnings: dict[str, str] = {}
    checked_heads: dict[str, str] = {}
    measured_branches: dict[str, str] = {}

    def measurements(listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [block for block in asking if block["kind"] == "measurement" and would_ask(listed, block, base_fields)]

    def check_inputs(listed: list[dict[str, Any]], pending: list[dict[str, Any]]) -> list[str]:
        """THE DECLARED INPUTS. A wake can take minutes, so resolutions live for one admission."""
        @functools.cache
        def resolve(branch: str) -> str | tuple[str, int]:
            return revisions.branch_head(base_fields["repository"], branch, execution.gh_timeout(cfg))

        @functools.cache
        def opened() -> dict[int, list[tuple[str, ...]] | str] | str:
            assert facts is not None
            branches = wave_branches(facts.directory)
            if isinstance(branches, str):
                return branches
            others = branches - {base_fields.get("branch")}
            try:
                return open_rows(github(cfg), base_fields["repository"], others) if others else {}
            except cli.Exit as exc:  # a SHIP_PR_* setting it refuses, or gh refusing the call
                return exc.message or f"exit {exc.rc}"
            except OSError as exc:  # gh could not be started: a fork refused for want of processes or memory
                return f"gh could not be started: {exc.strerror}"

        refused: list[str] = []
        warnings.clear()
        checked_heads.clear()
        measured_branches.clear()
        for block in pending:
            request_id = block["request_id"]
            shown_id = one_line(execution.shown(request_id))
            why = ""
            if "inputs" not in block:
                warnings[request_id] = "EXACT HEAD ONLY: this measurement declared no inputs"
            else:
                found = input_check(block, facts, resolve)
                if isinstance(found, inputs.Uncompared):
                    why = f"could not compare declared inputs: {one_line(found.why)}"
                else:
                    assert facts is not None
                    if revisions.head_of(block):
                        checked_heads[request_id] = found.measured
                    if found.dead:
                        warnings[request_id] = (f"EXACT HEAD ONLY: {show_paths(found.dead)} matched no file at"
                                                f" {found.measured} (write a directory with a trailing /)")
                    report = (f"measured {found.measured}, {one_line(execution.shown(facts.main))} {found.tip},"
                              f" merge base {found.base}")
                    if found.changed:
                        report += f"; changed inputs: {show_paths(found.changed)}"
                    if found.conflicts:
                        report += f"; conflicting inputs: {show_paths(found.conflicts)}"
                    if not (found.changed or found.conflicts):
                        err(f"ASSIGN INPUTS COMPARED {shown_id}: {report}")
                    elif request_id in parsed.drift:
                        err(f"ASSIGN NOTE {shown_id}: historical run approved: {report}")
                    else:
                        why = (f"{report}; ask the worker to rebase and request again, or approve the historical"
                               f" run with --allow-drift {shown_id}")
                    if not why:
                        err(prs_held(base_fields, block, opened()))
                        branch, said = measured_branch(cfg, base_fields, listed, facts, request_id, found.measured)
                        if branch:
                            measured_branches[request_id] = branch
                        if said:
                            err(f"ASSIGN NOTE {shown_id}: {said}")
            if request_id in warnings:
                err(f"ASSIGN WARNING {shown_id}: {warnings[request_id]}")
            if why:
                err(f"ASSIGN REFUSED {shown_id}: {why}; nothing asked")
                refused.append(f"{shown_id}: {why}")
        return refused

    def misnamed(listed: list[dict[str, Any]]) -> list[str]:
        """The blocks whose execution host is a name ssh refused THE PROBE, each said."""
        refused: list[str] = []
        for block in asking:
            box: str = block.get("execution_host", "")
            word, said = reached.get(box, ("", ""))
            if word == "unresolved" and would_ask(listed, block, base_fields):
                shown_id, named = one_line(execution.shown(block["request_id"])), one_line(execution.shown(box))
                err(f"ASSIGN UNRESOLVED {shown_id} {named}: ssh refuses the name, so no wake can help ({said}); nothing asked:"
                    " correct it, then assign again")
                refused.append(f"{shown_id}: ssh refuses the name {named} ({said})")
        return refused

    def too_long(listed: list[dict[str, Any]], pending: list[dict[str, Any]]) -> list[str]:
        """THE LONG WINDOW over the measurements this call would ask: each refused one, said."""
        refused: list[str] = []
        bound = facts.window_attention if facts is not None else WINDOW_ATTENTION
        for block in pending:
            if block["request_id"] in parsed.allow:
                continue
            why = long_window(block, base_fields, listed, parsed.deadline, bound)
            if why:
                shown_id = one_line(execution.shown(block["request_id"]))
                err(f"ASSIGN REFUSED {shown_id}: {why}; nothing asked")
                refused.append(f"{shown_id}: {why}")
        return refused

    def uncounted(listed: list[dict[str, Any]]) -> list[Refusal]:
        """THE CHECK BEFORE THE SLOT over the blocks this call would ask: each rule's refusal of one, said."""
        refused: list[Refusal] = []
        left = mergecheck.Budget().left

        @functools.cache
        def head(branch: str) -> str | tuple[str, int]:
            return revisions.branch_head(base_fields["repository"], branch, min(left(), execution.gh_timeout(cfg)))

        for block in asking:
            if not would_ask(listed, block, base_fields):
                continue
            for rule, unknown, answer in (
                    ("backend pin", "whether its leg would pass the project's backend pin", pin_check(block, facts, head, left)),
                    ("merge-check", "whether it could count for a merge", merge_check(block, facts, head, left))):
                match answer:
                    case mergecheck.Unsaid(why=why):
                        shown_id = one_line(execution.shown(block["request_id"]))
                        err(f"ASSIGN NOTE {shown_id}: {unknown} is not known ({quoted(why)}); asked as before")
                    case mergecheck.Refused(said=said):
                        refused.append(Refusal(block, rule, said))
                        err(f"ASSIGN REFUSED {refused[-1].line()}; nothing asked")
                    case None:
                        pass
        return refused

    def held_call(listed: list[dict[str, Any]]) -> int | None:
        """What holds the whole call, judged before anything is asked or woken: its exit, or None."""
        pending = measurements(listed)
        held = (misnamed(listed) + shut_out(listed) + unplaceable(listed) + in_clone(listed) + too_long(listed, pending)
                + check_inputs(listed, pending))
        if not held and (refused := uncounted(listed)):
            # The message speaks for the whole turn, so the call must cover it, and the registry hold none of it.
            if not stopped and selected == blocks and not any(
                    answering(listed, i) or execution.record_of(listed, i) for i in ids):
                status.refused = list(dict.fromkeys(refusal.block["request_id"] for refusal in refused))
                return finish(hand_over(refusal_text(refused), "nothing is reserved"))
            held = [f"{refusal.line()} (its worker is not told: this call does not answer the whole turn)" for refusal in refused]
        return finish(ASSIGN_ACTION_REQUIRED, ACTION_REQUIRED_LINE + "; ".join(stopped + held)) if held else None

    if (ended := held_call(records)) is not None:
        return ended
    disk = facts.order.disk if facts else leg.DiskPolicy()
    site = leg.min_free_gib(cfg) if disk.writes else ""
    for block in asking:
        if "needs" in block and "execution_host" in block and (facts is None or facts.order.problem):
            err(f"ASSIGN NOTE {execution.shown(block['request_id'])}: it is not placed on another box if its own is full"
                f" ({'no --wave' if facts is None else facts.order.problem})")
    # THE WAKE ON THE HAND PATH (--wake): each asleep host woken once, before any step (no lock held), then
    # admission once more when a wake exited 0. ``woke`` is each asleep host's outcome, for its ASLEEP line;
    # ``rose`` the hosts whose wake exited 0; ``unready`` those whose wake ran and did not end 0 or 3, held
    # in this call whatever the second probe says (wake-lab did not call them ready).
    woke: dict[str, str] = {}
    rose: set[str] = set()
    refreshed = False  # THE PLACEMENT: a wake re-read the listing, so this call places nothing
    unready: dict[str, str] = {}
    if parsed.wake and status.asleep:
        split = roster_split(cfg, execution.endpoint_map(cfg))
        for box in status.asleep:
            if split:
                woke[box] = f"it is not woken ({split}):"
                continue
            held = hold(cfg)
            if held == LEASE_LOST_STATUS:
                status.lost(f"the lease check before waking {execution.shown(box)}")
                err(f"ASSIGN LEASE LOST: the lease check before waking {execution.shown(box)} found this session holds"
                    f" no lease (above); {execution.shown(box)} is not woken, and nothing is asked")
                return finish(LEASE_LOST_STATUS)
            if held != 0:
                woke[box] = f"it is not woken: the lease check exited {held} (above), so whether this session holds one is unknown;"
                continue
            err(f"ASSIGN WAKING {execution.shown(box)}: it does not answer ssh; waking it once"
                f" (wake-lab.sh --wait --wsl on {execution.shown(cfg.lab_host)}), nothing asked meanwhile")
            rc, refused = rise(cfg, box)
            if rc == 0:
                err(f"ASSIGN WOKE {execution.shown(box)}: its wake exited 0; admission runs again")
                rose.add(box)
                woke[box] = "its wake this call exited 0, and it still does not answer: check the box (wake-lab.sh status), then"
            elif rc == WAKE_NEEDS_A_PERSON:
                woke[box] = ("a person must wake it by hand: it has no waking NIC (wake-lab NEEDS A PERSON, manual wake);"
                             " ask the user to wake it, then")
            elif rc is None:
                woke[box] = f"it is not woken ({refused}): wake it by hand, then"
            else:
                woke[box] = f"its wake this call did not confirm it is up (wake-lab exit {rc}, above): wake it by hand, then"
                unready[box] = f"its wake this call ended wake-lab exit {rc} (above), so its readiness (the anchor leg, WSL) is unconfirmed"
        if rose:
            records = read_records()
            if records is None:
                return finish(4)
            reached = probe_hosts(records)
            # THE PLACEMENT after a wake: the listing changed under the first checks, so they run again, and this
            # call places nothing (each named block keeps its box; a box-less one waits for the next call).
            refreshed = True
            if (ended := held_call(records)) is not None:
                return ended
            # The second probe's observation stands, but only its "up" clears a host the first probe found
            # asleep: an unprobed one is not known to answer; and a host whose wake failed is held all the same.
            for box in woke:
                word, said = reached.get(box, ("", ""))
                if word == "unprobed":
                    reached[box] = ("unready", f"the probe after the wakes did not ask it ({said}), and before them it did"
                                               f" not answer; {unready.get(box, 'nothing since says it answers')}")
                elif word == "up" and box in unready:
                    reached[box] = ("unready", f"it answers ssh now, but {unready[box]}")

    turn = Turn(action_required=stopped, refusal_status=ASSIGN_ACTION_REQUIRED if stopped else 0)
    try:
        ask_blocks(cfg, Admitted(base_fields, asking, parsed, facts, fw, site, records, reached, woke, refreshed,
                                 warnings, checked_heads, measured_branches), status, turn, take=take, ask=ask)
        if turn.windows and len(turn.windows) == len(selected):
            status.windows = turn.windows
        if parsed.queue and turn.texts and len(turn.texts) + len(turn.crowded) == len(selected) and not turn.refusal_status:
            status.queued = turn.crowded
        if turn.windows or turn.crowded:
            turn.refusal_status = turn.refusal_status or 1
        if turn.texts:
            limits = "; ".join(f"{i}: {turn.limited[i]}" for i in status.queued if i in turn.limited)
            turn.texts.append(f"Run only the {len(turn.texts)} assignment{'s' if len(turn.texts) > 1 else ''} above, and end your turn"
                              " with one EXECUTION_RESULT line for each.")
            if status.queued:
                turn.texts.append(f"EXECUTION_QUEUED {' '.join(status.queued)}: no slot or window is free for {'them' if len(status.queued) > 1 else 'it'}"
                                  " yet, and nothing is reserved." + (f" At its limit: {limits}." if limits else "") +
                                  " Once those results are answered, send"
                                  f" {'these blocks' if len(status.queued) > 1 else 'this block'} again, unchanged, as a new request.")
            if rc := hand_over("\n\n".join(turn.texts), "the assignments are dispatched"):
                return finish(rc)
        elif parsed.unstick is not None:
            err("ASSIGN UNSTICK SKIPPED: nothing was assigned")
        summary = ACTION_REQUIRED_LINE + "; ".join(turn.action_required) if (
            not turn.unknown and not status.lease_lost and turn.refusal_status == ASSIGN_ACTION_REQUIRED) else ""
        return finish(4 if turn.unknown else turn.refusal_status, summary)

    except OSError:
        if not turn.reconcile:
            raise
        cli.flush_or_discard(sys.stdout)
        cli.flush_or_discard(sys.stderr)
        return finish(4)

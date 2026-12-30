"""``execution tip-run``: one run of a coordinator's integration loop, reserved, prepared and started
in one call (ludics-lite#615).

The coordinator's loops -- the cc integration loop and the opportunistic GPU loop beside it
(issue-wave's references/integration-loop.md) -- each run a project's suite at a revision on a
fleet box. By
hand that was a reservation payload, ``execution run``, an ssh into the box to fetch, check out and
check the checkout, a ``bg-run.sh`` spawn of the slot-wrapped command, and a record: wave-20261014's
coordinator wrote a script for it. This is that script, project-neutral: the checkout and the
command are the caller's, and so is the request, which says which loop the run belongs to (the cc
loop's carries ``"integration": true``; the GPU loop's does not, so the base gate never reads it).

In order, each step yielding rather than waiting:

 1. THE REQUEST is ``execution run``'s payload, a non-standing ``correctness`` request of transport
    ``coordinator`` whose ``requested_revision`` is exactly one full commit SHA: a red tip being
    rerun, or the tip itself. With ``--tip <branch>`` the payload names no ``requested_revision``
    and the run reads it (ludics-lite#616): the commit ``<branch>`` of the request's repository
    names on GitHub now (``revision.branch_head``, the read a ``head-of:`` request's dispatch
    makes), written into the request before anything else sees it, so the record holds that one
    SHA as if the caller had named it. A payload naming one beside ``--tip`` is refused: one
    source for the revision. Any other shape is a usage refusal (exit 2) before GitHub or the
    anchor is asked; a branch GitHub does not answer for starts nothing and reserves nothing (exit 1).
 2. THE YIELD. The registry is read, before the reservation and again once it is published (the
    first read is not atomic with it: of two runs racing, each then sees the other, or the later
    one the earlier one, so two never run at once), and a record outstanding on the execution
    host other than a standing reservation (a worker's assigned leg, a measurement or its window,
    another loop run) refuses the run: a loop run is the lowest-priority correctness on the box, so it never takes
    a seat or a token a worker's leg was reserved for, and never stands between a measurement and
    its window. Standing reservations are a worker's iteration on its own agent host, whose batches
    the slot below sees as they run. Before the reservation only, it also reads the anchor's live
    pending-window marks (registry.py, THE PENDING WINDOW; ludics#1356): a live mark naming this
    box, an unreadable mark, or a failed read refuses the run fail-closed, reserving nothing, while
    a lapsed mark or one on another box does not stop it; a mark written between that read and the
    reservation holds back at most this one run (the same boundary as THE RESERVED RUN). A run with
    ``--reserved <id>`` yields far less (THE RESERVED RUN, below). A loop's start on a box free by all
    of this may still be another loop's turn (THE TURN, below).
 3. ``execution run`` reserves and dispatches it, with every check the registry makes (lease,
    halt and the two records it admits: its triage, and a run marked as this verb's -- the payload
    is sent with ``"tip_run": true`` beside the request, registry.py's THE LOOP RUN UNDER A HALT,
    since a loop run is the verdict a halt waits for -- cap, measurement exclusivity) and the refresh of the box's
    skills checkout after it; on a remote box that refresh is asked again, and anything but
    ``REFRESH OK`` starts nothing, since the box's own ``fleet-worker.sh`` runs the slot. The
    request id must be one the registry does not hold yet: ``run``
    hands back an identical request's existing record, concluded or not, and a second run would
    start under the first one's evidence.
 4. On the box (the far side below): the checkout must be clean before anything touches it, must
    stand on a filesystem above THE FREE-SPACE FLOOR, and is fetched only when it lacks the commit;
    its base branch's remote-tracking ref is fetched then (THE BASE), and the checkout is checked
    out detached at the commit, and checked again (HEAD is the SHA, the tree clean). The command then starts in it under ``execution slot --bg
    <runs> --wait 0``: one GPU token unless ``--cpu``, taken only if one is free at once, never
    queued behind or among the workers' batches, and with no ``--wait-window``. An enclosing
    slot's or measurement's marker is dropped first: a loop run is never part of another batch. A stop grace
    settled around this call is dropped too (``farside.HELPERS``): the slot settles its own here, from the
    tested commit (graces.py, THE SETTLEMENT).
    The slot is told the run's request id and checkout as a leg tells its own (batchlog.py,
    ``LEG_ENV``), so its records say whose batch it is.
    That ``fleet-worker.sh`` is the box's own, run under the coordinator's fleet configuration
    (the prelude's ``fleet_worker``, ludics-lite#632: the roster, the anchor and its registry, the
    slot and token specs), never the box's own ``~/.config/fleet/env.sh``.
 5. THE SLOT'S ANSWER is read off the run's log for up to ``SETTLE`` seconds. The boundary, a
    fail-closed allowlist: the run STARTED when the log holds the line ``take_slot`` prints after
    it took the slot and before it runs the command (``EXECUTION SLOT <box>: slot <i> of <n>[, GPU
    token <j> of <t>] held for: ...``); it did NOT START when ``rc`` is published and the log
    holds no such line (the slot refused, or its registry read failed, and the command never ran);
    anything else at the bound is unsettled. Nothing else in the log is read: the command's own
    output follows that line, so it can neither start nor un-start the run.

THE RESERVED RUN (ludics#1187). The cc integration loop owns one slot of its home box for the wave
(registry.py, THE SLOT RESERVATION; ``wave loop`` takes it), and a run that names that standing
record, ``--reserved <id>``, is a correctness batch like any other: it takes that slot and yields
only to measurement. Its step 2, read off the same two registry reads, a fail-closed allowlist:
  - the reservation: ``<id>`` must be an outstanding record of the execution host carrying
    ``slot_reservation: true``; missing, concluded or on another box refuses the run, and a
    ``suspended`` one (a measurement window holds the box) refuses it as the window's;
  - the box's other outstanding records: a ``measurement`` refuses it (a window or not), and so
    does another loop run (``tip_run``) that is not yet ``running`` or runs in this ``--checkout``
    (its ``remote_checkout``, compared as THE CHECKOUT compares, trailing separators dropped): two
    runs never share a checkout. Every other record -- a worker's leg,
    an assigned suite, a loop run in another checkout -- is passed over;
  - before the reservation only, the anchor's live pending-window marks (registry.py, THE PENDING
    WINDOW): one naming this box refuses the run, so a window asked for while the loop ran opens
    before its next run; an unreadable mark counts on every box, and a read that fails refuses the
    run too (fail-closed toward the measurement, whose window the loop must not outrun). A mark made
    between that read and the reservation is seen by the window's next retry, which this run's
    record holds back for at most this run: the cost is one run, never two.
Its ``execution run`` payload carries ``"reserved_by": "<id>"`` beside the request, so the registry
admits it past the box's ordinary cap, and only it (registry.py, THE SLOT RESERVATION). A refusal
is ``TIP-RUN NOT STARTED`` (exit 1), concluded as any. The far side passes ``--reserved
<id>`` to its ``execution slot``, which takes only the reserved slot (slot.py, THE RESERVED SLOT),
still ``--wait 0``: a slot held by a batch that took it before the reservation stood refuses the
run, and the loop tries again at its next start. A running run is never stopped by any of this. A
run without ``--reserved`` -- a GPU loop's -- yields as step 2 says (non-standing records and live
pending-window marks). A yield to a measurement or a pending window ends with that window's wave,
task and deadline (registry.py, THE HOLDER'S FACTS, ludics#1698), so the loop's ``NOT STARTED`` line
carries them.

THE TURN (ludics#2121). A loop starts again at once after a pass, while one that was turned away tries
again only a poll later, so under steady merges the busier of two loops on a box shut the other out.
So a loop's start, once nothing above holds it, is turned away (``TIP-RUN NOT STARTED``, exit 1, nothing
reserved) while another loop of its wave is overdue on the box and waits for it:
  - A LOOP'S START is a run with ``--tip`` and ``--id-prefix`` and without ``--reserved``; the prefix is the
    loop's name. Any other run (a targeted rerun, a hand-made id, a payload that is itself the file
    at the mark's path) neither waits so nor is turned away so. Nor does a reserved run, which yields only
    to measurement: a loop beside one that owns a slot of the box still yields to its every run, so no
    backend's loop is homed there. That stays so (ludics#2189): launches wait for the cc loop's verdict,
    so no other loop may load its box and slow it.
  - WAITS: a start this verb turned away before its command (step 2, or this rule) leaves the mark
    ``<prefix>.waiting`` beside its payload, which for ``wave loop`` is the wave's ``logs/``, shared by its
    loops: ``{"wave", "loop", "box", "at", "poll", "overdue_after"}``, ``at`` in seconds since the epoch.
    It holds from ``at`` for ``poll`` seconds and ``TURN_SLACK`` more, until the loop has tried
    again; so a loop that has ended holds the others back for that long, once. Its next start removes
    it, once reserved: a loop turned away by its own checkout, pin or slot holds nobody back.
  - OVERDUE: this loop has started ``overdue_after`` runs on the box since the waiting one's newest there
    (or at all, where it has none). Of loops that wait for each other's turn the one whose newest run is
    oldest is held back by none, so they never all wait.
  The two numbers are the loop's own, read as it is turned away from the wave file in the directory above
its payload's, where ``wave loop`` has it: of the ``*.json`` files there that ``wave.load_wave`` takes, the
entry of this loop on this box (of several, the longest ``poll`` and the least ``overdue_after``); with
none, wave.py's defaults. A loop's entry is edited with its loop stopped, so it is what the driver waits by.
The rule is here and not in the driver, which keeps the code it started with: to a driver, however old, a
start turned away is the busy box it knows.
  The mark is a convenience, never a reason to refuse: one that cannot be written is a ``TIP-RUN NOTE``,
and one that is no regular file, does not read as above or is another wave's is passed over. Writing
renames a new file over the path, so an absent path, a regular file, a symlink (itself, never its target), a FIFO or a device
there is replaced, and a directory is the failed write.

Started, the record is moved to ``running`` with the revision, checkout, handle and log; not
started, anything reserved is concluded ``not-launched`` with the reason as evidence, so a box the
loop yielded on holds no record of it. The conclusion of a started run is ``execution conclude
--from-bg-run <dir> --request <id> --sha <sha>``, read on the execution host.

Exit: 0 started and recorded, one line ``TIP-RUN STARTED <id> <box> <sha> <run dir>`` on stdout
(printed only then); 1 not started, ``TIP-RUN NOT STARTED <id>: <why>``; 2 usage; 4 outcome
unknown, ``TIP-RUN UNKNOWN <id>: <why>`` (a run started but not recorded among them, its directory
named; the record is left for the coordinator to reconcile). What the steps print themselves (the
dispatched record, the refresh line) goes to stderr.

THE BACKEND PIN (ludics-lite#793). Two waves of GPU-loop records were cc runs: the loop's command
named no backend, the boxes' environments set none, and OCANNL's test config pins cc, so "cuda" and
"hip" passes ran the CPU backend. A request whose ``purpose`` begins ``GPU integration loop,
<backend>:`` (the prefix the loop's reads select on; a purpose beginning ``GPU integration loop``
in any other shape is a usage refusal) is checked on the box, after the commit is there and before
the checkout moves, against the project's ``.github/fleet-leg`` AT THAT COMMIT -- the file, its
reading and its grammar are ``execution leg``'s (leg.py, THE BACKEND PIN; one parser,
``backend_pin_to``). The run starts only when the command's argv pins that backend and nothing else:
some pin the file names is satisfied, and every satisfied pin's value is exactly ``<backend>`` (an
``env NAME=`` pin's value is NAME's last assignment). A commit without the file, a file naming no
pin, an unpinned command and one pinning another backend are each refused, concluded
``not-launched``: a GPU-loop record must never again be a cc run. The boundary is the leg's -- argv
words as given, so a pin inside ``sh -c`` or in an exported environment does not count -- and it
shows the command NAMES the backend, never that the run held it (the runner's own check, OCANNL's
``--expect-backend``). Only a GPU-loop purpose is checked: the cc loop's requests, and any other,
run as before, ``--cpu`` or not. A GPU-loop run that started says the check was made: its running
record carries ``"pinned_backend": "<backend>"`` (registry.py, THE BACKEND MARK), which the loop's
last-green read selects on, since the records before #793 carry the same purpose and were cc runs.
No other record carries it. Beside it the record carries ``"full_loop": true|false`` (registry.py,
THE LOOP'S COVERAGE): ``true`` only under ``--full-loop``, the caller's statement that the command is
the loop's full one (``wave loop`` passes it for the loop's own command, never for ``--rerun``'s
narrowed one), so the pin and the coverage are two facts and only a full-loop pass is a backend's
last green (gate.py). A started targeted GPU run prints one stderr NOTE naming its id,
``full_loop: false`` and its exclusion from last-green candidates; this is information, including
for ``wave loop --rerun``. The command is never compared with anything to decide it. ``--full-loop`` on a
request whose purpose names no backend is a usage refusal (exit 2), before GitHub or the anchor is
asked: there is no mark for it to qualify.
The prefix names the kind of loop, not the hardware: a backend that needs no GPU keeps it, and its
``--cpu`` asks for an ordinary slot, not a GPU token (slot.py, THE SHARED TOKENS, says where it may take one). It is fixed because registry.py refuses the whole
registry over a mark whose purpose lacks it, in every reader already running.

THE PINNED CC LOOP (ludics#1705). ``--pin-backend <backend>`` asks the same check of a run whose
purpose names no backend -- the cc integration loop, whose statement (loopstatement.py) names the
backend its passes ran: the far side refuses the run, concluded ``not-launched``, unless the
command pins ``<backend>`` by the project's ``.github/fleet-leg`` at the commit, exactly as above.
It marks no field: ``pinned_backend`` and ``full_loop`` stay the GPU loop's (registry.py, THE
BACKEND MARK ties the mark to the purpose). The running record's evidence, which begins with the
command as run (``ran_prefix``), ends with ``pin_checked``'s words, and the loop's statement takes
only a run whose evidence names its loop's command and backend so (loopstatement.py, WHO WRITES). On a GPU-loop purpose the flag must name the purpose's own backend (a usage refusal
otherwise, before GitHub or the anchor is asked); it then adds nothing.

THE CREDIT (ludics#1663). Only --credit with --tip, --id-prefix and --pin-backend on a
non-GPU integration request. After the reservation, checkout and pin checks, before the slot,
ask the project's .github/fleet-loop-credit at the tip (loopcredit.py owns the closed contract).
Missing, failed, timed out or off-contract means run. A changed or unreadable checkout refuses
the start. A pass here concludes the launching reservation directly, with no running event:
TIP-RUN CREDITED <id> <box> <tip> <tested sha> <citation>, exit 0. Only the last eligible
executed green and a merge's second parent are candidates. A red or cancellation forces
execution until a pass runs. The registry rechecks loop citations and excludes a standing
halt under lock. After a refused credit retry the ordinary start only on a confirmed still
launching reservation bound to the same commit. An uncertain conclusion needs reconciliation, never a blind start.

THE LEG (ludics#964). ``--leg <name>``, on an ``"integration": true`` request with no backend, says the
run is one of the integration legs the tested commit declares (``.github/integration-legs``,
ludics/integrationlegs.py). The file is read from GitHub at the revision, before anything is reserved,
and the run starts only when its command is word for word the one declared for that leg: a leg not
declared, another command, or a file that is missing, malformed or unread is ``TIP-RUN NOT STARTED``
(exit 1). So one leg's pass can never be recorded as another's. The mark goes to the registry beside
the request (``integration_leg``, registry.py). The boundary: it compares words, and does not judge
what the command runs.

THE FREE-SPACE FLOOR (ludics#991): ``execution leg``'s (leg.py, THE FREE-SPACE FLOOR; one program,
``FLOOR_PY``, and one knob, FLEET_LEG_MIN_FREE_GIB, read where the verb runs and carried to the box as
an argument; a value that is no whole number is a usage refusal before GitHub or the anchor is asked,
and 0 turns the check off). The site knob overrides the tested commit's
``min-free-gib <GiB>`` directive, then the default 20; the config is parsed even with no backend. An
explicit site floor precedes the fetch; without it the floor check follows the fetch and config
reading, before checkout or slot writes. A declared run-writes-gib is checked after parsing even
with a positive site floor, counting other runs from the post-reservation listing (ludics#1856). #981's first witness was this path: a CUDA integration run cut off at
17 MB free, dune exit 2 and no named failure. A disk it reads under the floor refuses the run, naming
the box, the free space and the floor, so it ends as any far-side refusal does, ``TIP-RUN NOT STARTED
<id>: only <n> GiB free ...``, its record concluded ``not-launched``, and the loop tries again at its
next start. The check follows the checkout's own checks (a path that is no clean checkout says
so, not what the disk under it holds) and before the checkout and the slot, each of which
fails with something else on a full disk; like the leg's it runs outside ``bounded``, whose scratch
files such a disk would deny. It runs the ``scripts/py`` of the ``fleet-worker.sh`` this run starts,
the one interpreter the slot needs on the box anyway, and not ``$SKILLS_REPO``'s, which a local box's
run does not use. A read that fails is a ``TIP-RUN NOTE <box>:`` on stderr and the run goes on: the
floor refuses a disk it has read, never one it could not. Its boundary: the filesystem
of ``--checkout``, before the run. What the run then writes, and a filesystem the checkout is not on
(``--runs``, ``$STATE``, a dune cache), is outside it.

THE LOST RESULT (ludics#1926). A run that fills the volume of its run directory can publish no exit
status there, so the warning is the caller's: ``bg-run.sh wait``'s line says that the
directory is on a full volume (its header, THE LOST RESULT), and this verb repeats that line, on ``TIP-RUN RUNNING``, on the
``TIP-RUN UNKNOWN`` a DIED run ends as, and on the start's ``no slot answer``. Nothing is concluded from
it: the record stays ``running`` for the coordinator. The far side of ``--wait`` writes no scratch file
and opens no here-document, either of which the same full disk could deny. The registry read before it
does open one (transport.py, ``shipped_python``), so where that read fails, ``--wait`` names a full
volume of the anchor's in its place (``full_volume``).

THE BASE (ludics#1067): ``execution leg``'s (leg.py, THE BASE; one helper, ``refresh_base``). The
checkout is reused, and a commit it already holds fetches nothing, so its ``origin/*`` refs stood
where its last ``git fetch`` left them, and a command reading ``origin/<base>`` (a project's reach
tool) computed against an old base: the #1042 trap. So once the commit is in the checkout, and
before the backend pin is read and the checkout moves, the far side fetches ONE branch into its
remote-tracking ref (``+refs/heads/<branch>:refs/remotes/origin/<branch>``): the branch ``--base
<branch>`` names (checked as the leg checks its own), else the ``--tip`` branch (a loop's tip is its
base: issue-wave's loops run ``--tip <base>``), else the one the checkout's
``refs/remotes/origin/HEAD``
names. It is said on stderr, ``TIP-RUN BASE <box>: origin/<branch> at <sha> (<--base|--tip|origin/HEAD>),
fetched from origin before the run; was <old sha|unset>``, and a started run's record ends its
evidence with the same words. A fetch that fails (retried once, a second later) or does not finish
in FLEET_FETCH_TIMEOUT seconds (THE FETCH BOUND) refuses the run, so it ends as any far-side refusal does,
``TIP-RUN NOT STARTED``, its record concluded ``not-launched``: no slot is taken and nothing runs. A
checkout with no ``origin/HEAD`` and neither flag is a WARNING on that line, carried into the
evidence, and the run goes on. The boundary is the leg's: that one remote-tracking ref is all it
writes (no other ref is fetched, ``origin/HEAD`` is read and never set), and it establishes that
``origin/<branch>`` was the remote's tip when the run started, not that the command diffs against
it; a base that moves during the run is not followed.

THE FETCH BOUND: config.py's ``fetch_timeout_s``, shared with ``execution leg``, preflight, launch
and farside-close (one knob, FLEET_FETCH_TIMEOUT,
default 300, read where the verb runs, the caller or ``~/.config/fleet/env.sh``, and carried to the
box as an argument; a value that is no positive whole number of seconds is a usage refusal before
GitHub or the anchor is asked). It bounds both far-side fetches, the commit's and THE BASE's, and a
fetch it cuts is refused naming it (``did not finish in <n>s (FLEET_FETCH_TIMEOUT)``), so a slow box
has one place to raise it. The skills preflight shares this fetch bound; ``refresh_box`` reads
FLEET_REFRESH_TIMEOUT instead. The slot's settle is ``SETTLE``'s, not this knob's.

THE REQUEST ID (ludics-lite#714). With ``--id-prefix <prefix>`` the payload names no
``request_id`` (one source, as for ``--tip``'s revision): the run takes ``<prefix>-<n>``, ``<n>``
one past the highest number the registry holds under ``<prefix>-`` (ignoring case, as the registry
compares ids), 1 with none, so a gap is never filled and ids keep their runs' order. It is chosen
off the first registry read, and every line after that names it (``TIP-RUN STARTED <id> ...``);
before it, a line names the run ``<prefix>-?``. The race boundary: the allocation is a read, not a
claim -- two tip-runs racing under one prefix could pick the same ``<n>``. One coordinator drives
the loops, the lease fencing every other out of ``execution run``, and it runs one loop run per box
at a time (the loop's own rule), so no second allocator exists to race. Outside the boundary, as
for a hand-kept id: a different request reserved under the pick meanwhile is refused by ``execution
run`` ("already names a different assignment"), but an identical one is handed back as this run's, and both would start.

THE END: ``execution tip-run --wait <id> [--within <s>]`` (ludics-lite#616) blocks on a started run
inside one foreground tool call and concludes it. It takes the request id alone: the box, the run
directory and the SHA are read off the record the start wrote, so the id and the directory a
waiter watches cannot drift apart (wave-20261014's hand-written loop watched the wrong one twice).
What it reads, a fail-closed allowlist:
  - a ``concluded`` record: its verdict is reported again (a retry after a lost answer), as
    ``TIP-RUN CONCLUDED <id> <verdict> <box> <sha> <dir>``, ``-`` for a field it has none of;
    nothing is read on a box;
  - a ``running`` record whose ``handle`` is ``bg-run:<execution host>:<absolute dir>`` and whose
    ``observed_sha`` is one full SHA -- what the start records, and nothing else: any other state
    or handle is refused (exit 1), naming it, and left to the coordinator.
On the box, the coordinator's own ``bg-run.sh`` (carried in the script, as ``--from-bg-run``'s far
side does) waits on the directory for up to ``--within`` seconds (``WITHIN``, 480: the tool call's
600 s cap less the registry and GitHub calls around it). Its verdict, the line's word as
``ludics.bgrun.parse`` reads it and only when it is wait's exit's, decides, and nothing else:
``rc=`` or ``STOPPED`` concludes the record with ``execution conclude --from-bg-run <dir> --request
<id> --sha <sha>`` (its verdict mapping is that one's) and reports the record's verdict as above,
exit 0; ``RUNNING`` prints ``TIP-RUN RUNNING <id> <box> <dir>: <wait's line>``, exit 3, to be
re-issued; any other answer (``STARTING``, ``DIED``, an unreachable box, a conclusion that did not
land) prints ``TIP-RUN UNKNOWN <id>: <why>``, exit 4, and concludes nothing. Exit 0 says the record
is concluded, not that the run passed: the verdict is the line's fourth word. With ``--tip <branch>``
a concluded answer adds the loop's next move (ludics-lite#618), read off GitHub as ``--tip`` reads
it at the start: ``TIP-RUN TIP <branch> <sha> moved`` (the tip is past the run: start the next one
now), ``... current`` (nothing new to run), or ``TIP-RUN TIP <branch> - unread: <why>``.

THE HALT NOTE (ludics#1064). Three loops (cc, CUDA, HIP) once reported one backend-independent red
that a halt already owned, as three. So a concluded answer whose verdict is red (``fail`` or
``timeout``) is followed, when a halt stands, by one line saying how the red matches the halt's
reason, before any ``TIP-RUN TIP`` line: ``TIP-RUN HALT <id> matches the standing halt: <fact>[;
<fact>...]; the halt's reason: <reason>``, a reason of several lines escaped onto it
(``one_line``). It is a note and nothing else: it changes no verdict, no
exit status, no record and no halt. What it reads, a fail-closed allowlist:
  - the halt that stops the caller (lease.py's ``standing_halt``: the wider of the fleet-wide one and
    its wave's; HALT_READ), absent only as the registry's
    ``absent`` is, when nothing at all is there (no file, no link) in a state directory that can be
    searched; a marker that is there but cannot be read (unreadable, a dangling or looping link) is
    unread, never no halt. Its text is read as the registry reads the marker (``halt_generation``,
    ``halt_reason``: the reason the marker states now). No halt, no note.
  - the record: its ``verdict``, its ``observed_sha`` (one full SHA), its ``repository`` and its
    ``bg-run:<box>:<dir>`` handle, the run's directory, whose ``log`` is read on that box.
  - in the reason, two shapes and no other words. A COMMIT is a run of 7 to 40 lowercase hex
    digits with no letter or digit on either side (``red at 67203021, rerun pending``). The run
    MATCHES it when the run's SHA begins with it (the red is at the halt's commit), or when GitHub
    compares the two as ``ahead`` (``gh api repos/<repository>/compare/<commit>...<sha>``: the
    run's commit descends from it, inside the halt's span; ``identical`` reads as at it). A TEST is a word ``test=<name>``
    (``<name>`` of ``[A-Za-z0-9_@./+-]``, a trailing ``.`` dropped) at the reason's start or after
    a space, ``(``, ``,`` or ``;``. The run MATCHES it when the log holds ``<name>`` as a fixed
    string between non-word characters (``grep -F -w``).
The line is printed when at least one shape matches; it names each match, and each named test the
log does not hold (a red at the halt's commit that names none of its tests may be a second red).
Anything not read -- the anchor or the box not answering, a record of another shape, a GitHub
answer other than a status -- notes nothing about that shape (one ``TIP-RUN NOTE <id>:`` line on
stderr says what was not read), never a guess. The boundary: a match says the run's commit is in
the halt's span or its log names the halt's test, not that its failure is only the owned one; and
the reason is the coordinator's text, so a commit or test it does not spell in those shapes is not
compared. Issue-wave's references/integration-loop.md, *On a red at the tip*, says how the halt's
reason spells them.

THE COVERAGE (ludics#941): ``execution tip-run --coverage <wave.json>`` answers which backend of the
wave's GPU loop is overdue (issue-wave's references/integration-loop.md, *A backend the loop has not
covered*). It reads the wave file, the registry and GitHub, and writes nothing. For each backend, then for each
box of it, one line:
  ``TIP-RUN COVERAGE <backend> overdue=<yes|no> newest=<id> verdict=<v> sha=<sha> reserved=<time> since=<other>:<n>,... [overdue_after=<n>] [running=<id>]``
  ``TIP-RUN COVERAGE <backend> box=<box> newest=...``, the same facts of that box's runs
``newest`` is the last full-loop run of the backend that passed or failed, exactly the records
``integration-records --pinned-backend`` lists (gate.py's ``loop_records``), of this wave and its
repository; ``-`` in it and the three facts after it says none did. ``since`` counts, for each other
backend, such runs reserved after it, or with none after THE FIRST MERGE, ``-`` with no other backend. A backend
is overdue when any one of those counts is at least its loop's ``overdue_after`` (the wave file's;
default 2, the least of several loops', shown where it is not the default) and no full-loop run of its own is
outstanding (``running``). A backend whose run takes several times as long as the others' needs a
higher one: they start that many runs during its own, which would read as overdue the moment it ended. A backend is any name: those the wave file's loops name in their purpose
(``GPU integration loop, <backend>:``), each with its box and its standby's, so one that never ran is listed, and those
of the wave's own marked records, with theirs, so a loop run by hand is too. The boundary: a run that timed out or was
cancelled covered nothing; the cc loop, whose purpose names no backend, has no line and counts
against none. THE FIRST MERGE is the earliest merge, by GitHub's search, of a pull request whose head
branch is a worker's of this wave (``<kind>/<worker_prefix>-...``, waveprep.py; of the 100 opened
first): a run before it covered nothing the wave landed, so it makes no backend overdue, and with
none merged every such count is 0. A pull request the wave adopted under another branch name is not
seen. Times are compared as instants, never as text (GitHub's end in ``Z``, the registry's in an
offset). The decided boundary, two cases within seconds of that one merge, each off by the runs
reserved there: the times are GitHub's and the anchor's, so their clocks' skew may put a run on the
wrong side; and a run whose tip was read before the merge and which was reserved after it is
counted, though its commit lacks the merge. Exit 0; 2 usage, the wave file's included; 4 ``TIP-RUN UNKNOWN``, the
registry or GitHub unread.
"""

import contextlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from ludics import bgrun, cli, integrationlegs, proc
from ludics.fleetworker.config import Config, fetch_timeout_s
from ludics.fleetworker import gate, lease, revision
from ludics.fleetworker.execution import field, gh_timeout, listing, pending_windows, record_of, records_of, same_checkout
from ludics.fleetworker.farargs import NamedArgs
from ludics.fleetworker.farside import WHOLE_STATUS
from ludics.fleetworker.identity import die, my_token
from ludics.fleetworker.leg import BASE, FLOOR, PIN, WORKTREE, disk_claims, min_free_gib
from ludics.fleetworker.preflight import refresh_box
from ludics.fleetworker.registry import bound_commit, credit_ok, halt_generation, halt_reason, holder_facts, one_line, pending_facts, ref_name_ok
from ludics.fleetworker.slot import measurement_records
from ludics.fleetworker.wave import KINDS, OVERDUE_AFTER, POLL, Loop, Wave, load_wave
from ludics.fleetworker.wavebrief import write_atomically
from ludics.fleetworker.sshlog import no_answer, refusal_note
from ludics.fleetworker.transport import (
    bg_run_path,
    bg_run_source,
    aside,
    err,
    is_local,
    prelude,
    run,
    run_on,
)

USAGE = (
    "execution tip-run <json-file> [--tip <branch>] [--base <branch>] --checkout <dir> [--id-prefix <prefix>] [--runs <dir>] [--cpu] [--full-loop]"
    " [--pin-backend <backend>] [--credit]"
    " [--reserved <id>] [--leg <leg>] -- <command> [args...],"
    " or tip-run --wait <id> [--within <s>] [--tip <branch>], or tip-run --coverage <wave.json>"
)
SHA40 = re.compile(r"[0-9a-f]{40}")
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # the registry's request_id grammar
LOOP = "GPU integration loop"
LOOP_PURPOSE = re.compile(r"GPU integration loop, ([A-Za-z0-9][A-Za-z0-9_.-]*):")
BACKEND = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
SETTLE = 60  # seconds the far side waits for the slot's answer; `--wait 0` answers in about one registry read
WITHIN = 480  # --wait's default bound on the box: under the 600 s tool cap with the calls around it
HANDLE = re.compile(r"bg-run:([^:]+):(/.*)", re.DOTALL)
RED = ("fail", "timeout")  # THE HALT NOTE's verdicts
WAITING = ".waiting"  # THE TURN's mark: its name after the loop's prefix
TURN_SLACK = 120  # seconds past its poll a waiting loop has to read the tip and the registry again
wall: Callable[[], float] = time.time  # the mark's clock, the tests' seam
HALT_COMMIT = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])")
HALT_TEST = re.compile(r"(?<![^\s(,;])test=([A-Za-z0-9_@./+-]+)")

# Far side, on the execution host, read by `bash -s` from stdin: so every child that could read
# stdin is given /dev/null, or it would eat the rest of this script. Args: checkout, sha, runs parent (empty: $STATE/tip-runs), the
# fleet-worker.sh to run there (empty: the box's skills checkout's), cpu|gpu, the settle bound, the
# backend a GPU-loop purpose or --pin-backend names (empty: none, nothing checked), the free-space floor in GiB
# (FLEET_LEG_MIN_FREE_GIB, 0 for none), the base branch (empty: origin/HEAD's) and the flag it came
# from, the fetch bound in seconds (FLEET_FETCH_TIMEOUT), the slot reservation (empty: none),
# credit branch, tested sha and request (empty when inapplicable), this run's request id, then the command. Prints `base=` (THE BASE's words), `dir=` and `slot=held|ended|unsettled`
# (and `said=`: for ended the log's first line, for unsettled bg-run.sh wait's), or one
# TIP-RUN REFUSED line, exit 1, when nothing was started.
FAR_ARGS = NamedArgs("tip-run", "co sha runs fw kind settle backend min_free base base_how fetch_timeout reserved credit_branch tested"
                                " tested_run request", rest=True)
FAR = WHOLE_STATUS + PIN + WORKTREE + FLOOR + BASE + FAR_ARGS.take + r"""refuse() { printf '%s\n' "TIP-RUN REFUSED: $*"; exit 1; }
[ -n "$runs" ] || runs="$(expand_tilde "$STATE")/tip-runs"
[ -n "$fw" ] || fw="$(expand_tilde "$SKILLS_REPO")/issue-wave/scripts/fleet-worker.sh"
[ -x "$fw" ] || refuse "no executable fleet-worker.sh at $fw on $BOX"
cd "$co" 2>/dev/null || refuse "no checkout $co on $BOX"
# A local replacement must not change the checkout, the pin rule or the diff the hook sees.
if [ -n "$credit_branch" ]; then export GIT_NO_REPLACE_OBJECTS=1; fi
# clean: 0 when git read the whole checkout and lists no change, else $unclean saying which it was. A path
# git could not read may be a change, and a run over one verifies nothing (ludics#2191).
clean() {
  local left rc=0 nl=$'\n'
  left=$(whole_status status --porcelain </dev/null 2>&1) || rc=$?
  if [ "$rc" != 0 ]; then unclean="has a status git cannot read whole (${left##*"$nl"})"  # whole_status's own line comes last
  elif [ -n "$left" ]; then unclean="has uncommitted changes ($(printf '%s\n' "$left" | grep -c '') path(s))"
  else return 0; fi
  return 1
}
clean || refuse "$co on $BOX $unclean: a run over uncommitted changes verifies nothing, and they are not this run's to discard"
# An explicit site floor precedes the fetch; the project floor needs the tested commit.
pin_writes=""
check_floor() {
if [ "$min_free" != 0 ] || [ "${pin_writes:-0}" != 0 ]; then
  room=$(disk_room "$(dirname "$fw")/../../scripts/py" " on $BOX" "$co"); frc=$?
  [ "$frc" -ne 3 ] || refuse "${room}; nothing ran: free space there first (fleet-worker.sh farside-close <wave> removes a closed wave's far-side worktrees), or lower the knob for a run that fits"
  [ "$frc" -eq 0 ] || printf '%s\n' "TIP-RUN NOTE $BOX: cannot read the free space of $co (exit $frc), so $(unread_floor); the run goes on" >&2
fi
}
[ -z "$min_free" ] || check_floor
if ! git cat-file -e "$sha^{commit}" 2>/dev/null; then
  bounded "$fetch_timeout" git fetch -q origin >/dev/null; frc=$?
  [ "$frc" -ne 124 ] || refuse "git fetch origin in $co on $BOX did not finish in ${fetch_timeout}s (FLEET_FETCH_TIMEOUT)"
  [ "$frc" -eq 0 ] || refuse "git fetch origin in $co on $BOX failed (exit $frc)"
  git cat-file -e "$sha^{commit}" 2>/dev/null || refuse "$co on $BOX does not have $sha even after fetching origin"
fi
# THE BASE (see the header): the base branch's remote-tracking ref, fetched, so a command in the
# checkout reads origin/<branch> as origin has it now.
binfo=$(refresh_base "$co" origin "$base" "$fetch_timeout" "$base_how"); brc=$?
read -r bname bhow bold bsha <<<"$binfo"
case $brc in
  0) said_base="origin/$bname at $bsha ($bhow), fetched from origin before the run; was $bold" ;;
  3) said_base="WARNING: no base fetched: $co has no origin/HEAD and the run names neither --base nor --tip, so a command reading a branch of origin reads it as $co last fetched it; name the project's base with --base <branch>" ;;
  124) refuse "git fetch origin $bname (the base, $bhow) in $co on $BOX did not finish in ${fetch_timeout}s (FLEET_FETCH_TIMEOUT); a command reading origin/$bname would read it stale (ludics#1067), so nothing ran" ;;
  *) refuse "git fetch origin $bname (the base, $bhow) in $co on $BOX failed (above), retried once: no such branch on origin, or origin is unreachable from $BOX; a command reading origin/$bname would read it stale (ludics#1067), so nothing ran" ;;
esac
printf '%s\n' "TIP-RUN BASE $BOX: $said_base" >&2
printf 'base=%s\n' "$said_base"
# THE BACKEND PIN (see the header): the project's rule at this commit, before the checkout moves.
pins=$(fleet_leg_read "$co" "$sha"); prc=$?
[ "$prc" -ne 1 ] || refuse "$pins"
pin_floor=""
if [ "$prc" -eq 0 ]; then
  why=$(pin_grammar "$pins") || refuse "$why (.github/fleet-leg at $sha)"
  pin_grammar "$pins"
fi
if [ -z "$min_free" ]; then
  min_free=${pin_floor:-20}
  check_floor
elif [ "$min_free" != 0 ] && [ "${pin_writes:-0}" != 0 ]; then
  check_floor
fi
if [ -n "$backend" ]; then
  [ "$prc" -ne 2 ] || refuse "this run is the $backend backend's (its purpose or --pin-backend), but $sha has no .github/fleet-leg, so whether its command selects $backend cannot be checked: the project states how its runner pins a backend there (pin-env <NAME>, pin-flag <option>)"
  [ "$prc" -eq 0 ] || refuse "$pins"
  why=$(backend_pin_to "$pins" "$backend" "$@") || refuse "$why (.github/fleet-leg at $sha)"
fi
git -c advice.detachedHead=false checkout -q --detach "$sha" </dev/null 2>/dev/null || refuse "cannot check out $sha in $co on $BOX"
head=$(git rev-parse HEAD 2>/dev/null)
[ "$head" = "$sha" ] || refuse "HEAD of $co on $BOX is $head after checking out $sha"
clean || refuse "$co on $BOX $unclean after checking out $sha"
unset FLEET_SLOT_HELD FLEET_MEASUREMENT_HELD
if [ -n "$credit_branch" ] && [ -x .github/fleet-loop-credit ]; then
  answer=$("$(dirname "$fw")/../../scripts/py" -m ludics.fleetworker.loopcredit \
      "$sha" "$credit_branch" "$backend" "$tested" "$tested_run" "$@" </dev/null) || answer=""
  head=$(git rev-parse HEAD </dev/null) && [ "$head" = "$sha" ] || refuse "HEAD changed during the credit query"
  clean || refuse "$co on $BOX $unclean after the credit query"
  if [ -n "$answer" ]; then printf 'credit=%s\n' "$answer"; exit 0; fi
fi
# Whose slot this is (batchlog.py, LEG_ENV): the command is the run itself, so no file marks its start.
export FLEET_SLOT_LEG="$request"$'\n'"$#"$'\n\n'"$co"
if [ "$kind" = cpu ]; then set -- --cpu -- "$@"; else set -- -- "$@"; fi
[ -z "$reserved" ] || set -- --reserved "$reserved" "$@"
dir=$(fleet_worker "$fw" execution slot --bg "$runs" --wait 0 "$@" </dev/null) || refuse "execution slot --bg did not start the run (above)"
case "$dir" in /*) [ -d "$dir" ] || refuse "execution slot --bg printed '$dir', not a run directory" ;; *) refuse "execution slot --bg printed '$dir', not a run directory" ;; esac
held='^EXECUTION SLOT [^ ]+: slot [0-9]+ of [0-9]+(, GPU token [0-9]+ of [0-9]+)? held for: '
holds() { LC_ALL=C grep -a -E -q "$held" "$dir/log" 2>/dev/null; }
waited=0
while :; do
  if holds; then printf 'dir=%s\nslot=held\n' "$dir"; exit 0; fi
  # rc after a miss: the held line is written before the command runs, so it is read once more.
  if [ -f "$dir/rc" ]; then
    if holds; then printf 'dir=%s\nslot=held\n' "$dir"; exit 0; fi
    printf 'dir=%s\nslot=ended\nsaid=%s\n' "$dir" "$(head -n1 "$dir/log" 2>/dev/null)"; exit 0
  fi
  if [ "$waited" -ge "$settle" ]; then
    printf 'dir=%s\nslot=unsettled\nsaid=%s\n' "$dir" "$("$(dirname "$fw")/bg-run.sh" wait "$dir" --within 0 </dev/null 2>/dev/null)"; exit 0
  fi
  sleep 1; waited=$((waited + 1))
done
"""


@dataclass(frozen=True)
class TipRunArgs:
    payload: str
    checkout: str
    runs: str
    cpu: bool
    command: list[str]
    tip: str = ""
    id_prefix: str = ""
    base: str = ""
    full_loop: bool = False  # THE BACKEND PIN's coverage: the caller ran the loop's full command
    reserved: str = ""  # THE RESERVED RUN: the slot reservation the run takes its slot under
    credit: bool = False
    pin_backend: str = ""  # THE PINNED CC LOOP: the backend the command must pin, on a purpose naming none
    leg: str = ""  # THE LEG: the declared integration leg the command must be


@dataclass(frozen=True)
class WaitArgs:
    request_id: str
    within: int
    tip: str = ""


def parse_wait(args: list[str]) -> WaitArgs:
    """``--wait <id> [--within <s>] [--tip <branch>]``, ``args`` starting at ``--wait``."""
    usage = "execution tip-run --wait <id> [--within <s>] [--tip <branch>]"
    if len(args) < 2 or not args[1] or args[1].startswith("-"):
        die(f"{usage}: the request id TIP-RUN STARTED printed is required")
    rest, within, tip = args[2:], WITHIN, ""
    while rest:
        if len(rest) < 2 or rest[0] not in ("--within", "--tip"):
            die(usage)
        if rest[0] == "--within":
            if not rest[1].isdigit():
                die(f"{usage}: --within takes whole seconds")
            within = int(rest[1])
        else:
            if not rest[1] or rest[1].startswith("-"):
                die(f"{usage}: expected a branch for --tip")
            tip = rest[1]
        rest = rest[2:]
    return WaitArgs(args[1], within, tip)


def parse(args: list[str]) -> TipRunArgs:
    payload, checkout, runs, cpu, tip, id_prefix, base, full_loop, reserved, pin = "", "", "", False, "", "", "", False, "", ""
    credit, leg = False, ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--tip", "--base"):
            if i + 1 >= len(args) or not args[i + 1] or args[i + 1].startswith("-"):
                die(f"execution tip-run: expected a branch for {arg}")
            if arg == "--tip":
                tip = args[i + 1]
            else:
                base = args[i + 1]
            i += 2
            continue
        if arg == "--id-prefix":
            if i + 1 >= len(args) or not IDENTITY.fullmatch(args[i + 1]):
                die("execution tip-run: --id-prefix takes a request id's leading part ([A-Za-z0-9][A-Za-z0-9._-]*), e.g. <wave>-gpu-<box>")
            id_prefix = args[i + 1]
            i += 2
            continue
        if arg == "--pin-backend":
            if i + 1 >= len(args) or not BACKEND.fullmatch(args[i + 1]):
                die("execution tip-run: --pin-backend takes a backend name ([A-Za-z0-9][A-Za-z0-9_.-]*)")
            pin = args[i + 1]
            i += 2
            continue
        if arg == "--leg":
            if i + 1 >= len(args) or not integrationlegs.NAME.fullmatch(args[i + 1]):
                die("execution tip-run: --leg takes an integration leg's name ([a-z0-9][a-z0-9-]*)")
            leg = args[i + 1]
            i += 2
            continue
        if arg == "--reserved":
            if i + 1 >= len(args) or not IDENTITY.fullmatch(args[i + 1]):
                die("execution tip-run: --reserved takes the slot reservation's request id")
            reserved = args[i + 1]
            i += 2
            continue
        if arg in ("--checkout", "--runs"):
            if i + 1 >= len(args) or not args[i + 1]:
                die(f"execution tip-run: expected a directory for {arg}")
            if not args[i + 1].startswith("/"):
                die(f"execution tip-run: {arg} must be absolute (it is a path on the execution host)")
            if arg == "--checkout":
                checkout = args[i + 1]
            else:
                runs = args[i + 1]
            i += 2
            continue
        if arg == "--cpu":
            cpu = True
        elif arg == "--credit":
            credit = True
        elif arg == "--full-loop":
            full_loop = True
        elif arg == "--":
            command = args[i + 1 :]
            if not command:
                die("execution tip-run: a command to run is required, after --")
            if not payload or not checkout:
                die(USAGE)
            # THE BASE (see the header): a branch of origin, by git's rules and the registry's alphabet.
            named = base or tip
            if named and not (ref_name_ok(named) and revision.git_branch_ok(named)):
                die(f"execution tip-run: {'--base' if base else '--tip'} names the base, so it must be a branch name of origin, not {named!r}")
            if credit and not (tip and id_prefix and pin and not full_loop):
                die("execution tip-run: --credit requires --tip, --id-prefix and --pin-backend on a cc loop")
            if leg and (pin or full_loop):
                die("execution tip-run: --leg is one leg of a repository's integration run, so it goes with no backend pin and no --credit")
            return TipRunArgs(payload, checkout, runs, cpu, command, tip, id_prefix, base, full_loop, reserved, credit, pin, leg)
        elif not payload and not arg.startswith("-"):
            payload = arg
        else:
            die(USAGE)
        i += 1
    die(USAGE)


def request_problem(request: Any, tip: bool = False, allocate: bool = False) -> str | None:
    """Why the payload cannot be a loop run's request, or None (the registry checks the rest).
    With ``tip`` (``--tip``) the revision is the run's to read, so the payload names none; with
    ``allocate`` (``--id-prefix``) so is the request id."""
    if not isinstance(request, dict):
        return "the payload is not a JSON object"
    fields = cast(dict[str, Any], request)
    if allocate and "request_id" in fields:
        return "--id-prefix allocates the request id, so the payload names no request_id: give one or the other"
    for key in ("execution_host", "repository") if allocate else ("request_id", "execution_host", "repository"):
        if not isinstance(fields.get(key), str) or not fields[key].strip():
            return f"{key} must be a nonempty string"
    purpose = fields.get("purpose")
    if isinstance(purpose, str) and purpose.startswith(LOOP) and not LOOP_PURPOSE.match(purpose):
        return f"a purpose beginning {LOOP!r} names its backend, as 'GPU integration loop, <backend>: ...' (the prefix the loop's reads select on)"
    if fields.get("kind") != "correctness":
        return "kind must be correctness: a loop run shares the box (a measurement is reserved with `execution run` or `window`)"
    if fields.get("transport") != "coordinator":
        return "transport must be coordinator: a loop run is the coordinator's own"
    if "standing" in fields:
        return "a loop run is never standing: it is one run, concluded when it ends"
    if "integration_leg" in fields:
        return "--leg names the leg, once the command is found to be that leg's (THE LEG), so the payload names no integration_leg"
    named = fields.get("requested_revision")
    if tip:
        if "requested_revision" in fields:
            return "--tip reads the revision, so the payload names no requested_revision: give one or the other"
        return None
    if not (isinstance(named, str) and SHA40.fullmatch(named)):
        return "requested_revision must be exactly one full 40-hex commit SHA, the revision the run checks out, or --tip <branch>"
    return None


def leg_problem(repo: str, sha: str, leg: str, command: list[str], timeout: float) -> str:
    """THE LEG: why the run may not be ``leg`` of the commit, or ""."""
    done = proc.run_tool("gh", ["api", "--hostname", "github.com", "-H", "Accept: application/vnd.github.raw",
                                f"repos/{repo}/contents/{integrationlegs.PATH}?ref={sha}"],
                         stdin=subprocess.DEVNULL, timeout=timeout)
    if done.rc != 0:
        said = (done.stderr.strip().splitlines() or [f"gh exit {done.rc}"])[-1].strip()
        return f"{integrationlegs.PATH} at {sha} in {repo} could not be read ({said})"
    legs = integrationlegs.parse(done.stdout)
    if isinstance(legs, str):
        return f"at {sha} in {repo}, {legs}"
    declared = legs.commands.get(leg)
    if declared is None:
        return f"{integrationlegs.PATH} at {sha} declares no leg {leg} (it has {', '.join(legs.commands)})"
    if declared != command:
        return (f"the command is not leg {leg}'s at {sha}: {integrationlegs.PATH} declares {shlex.join(declared)},"
                f" and this run is {shlex.join(command)}")
    return ""


def ran_prefix(command: list[str]) -> str:
    """The start of a started run's evidence: the command as run, then its box follows."""
    return f"tip-run: {shlex.join(command)} under execution slot --bg on "


def ran_head(command: list[str], box: str, sha: str, tip: str = "") -> str:
    """The head of a started run's evidence: the command as run, its box and commit, and, under
    ``--tip``, the branch whose tip that commit was. Fixed words at a fixed position, so a reader
    matches it as a prefix and no argv word can stand in for the branch (loopstatement.py)."""
    return f"{ran_prefix(command)}{box}, at {sha} in a clean checkout" + (tip_words(tip) if tip else "")


def tip_words(branch: str) -> str:
    """The words of a started run's evidence that say ``--tip`` read its commit off ``branch``."""
    return f" (the tip of {branch} on GitHub when the run started)"


def pin_checked(backend: str) -> str:
    """THE PINNED CC LOOP's words in a started run's evidence: the far side checked this pin."""
    return f"; the command's pin of backend {backend} checked on the box (--pin-backend)"


def loop_backend(fields: dict[str, Any]) -> str:
    """The backend a GPU-loop request's purpose names (``GPU integration loop, <backend>:``), or ""
    for any other request (request_problem refuses a malformed one)."""
    purpose = fields.get("purpose")
    found = LOOP_PURPOSE.match(purpose) if isinstance(purpose, str) else None
    return found.group(1) if found else ""


def running_at(record: dict[str, Any]) -> tuple[Any, Any]:
    """When the record moved to ``running`` (its history's first such event) and that event's
    evidence, or (None, None)."""
    history: Any = record.get("history")
    for event in cast(list[Any], history) if isinstance(history, list) else []:
        data: Any = cast(dict[str, Any], event).get("data") if isinstance(event, dict) else None
        if isinstance(data, dict) and cast(dict[str, Any], data).get("state") == "running":
            return cast(dict[str, Any], event).get("at"), cast(dict[str, Any], data).get("evidence")
    return None, None


def numbered(prefix: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The loop's own runs, ``<wave>-<name>-<n>``, in their numbers' order."""
    pattern = re.compile(re.escape(prefix) + r"-([0-9]+)", re.IGNORECASE)
    numbered: list[tuple[int, dict[str, Any]]] = []
    for r in records:
        rid = r.get("request_id")
        found = pattern.fullmatch(rid) if isinstance(rid, str) else None
        if found:
            numbered.append((int(found.group(1)), r))
    return [r for _, r in sorted(numbered, key=lambda pair: pair[0])]


def first_merge(wave: Wave, timeout: float) -> str | tuple[str]:
    """THE FIRST MERGE's time, "" with none yet, or (why,) when GitHub was not read."""
    heads = " ".join(f"head:{kind}/{wave.worker_prefix}-" for kind in KINDS)  # one qualifier repeated is an OR
    asked = gate.uri(f"repo:{wave.repository} is:pr is:merged {heads}")
    read = gate.github(f"search/issues?q={asked}&sort=created&order=asc&per_page=100",
                       'if .incomplete_results then error("incomplete results") else [.items[].pull_request.merged_at] | min // "" end', timeout)
    return (read,) if isinstance(read, str) else "".join(read)


def reserved_at(record: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(record["created_at"])


def coverage_lines(records: list[dict[str, Any]], wave: str, repository: str, declared: list[tuple[str, str]],
                   merged: str, after: dict[str, int]) -> list[str]:
    """THE COVERAGE's lines, ``declared`` being the (backend, box) of each loop the wave file names,
    ``merged`` THE FIRST MERGE, "" for none, and ``after`` each declared backend's ``overdue_after``."""
    mine = [r for r in records if field(r, "request", "wave") == wave
            and str(field(r, "request", "repository")).lower() == repository.lower()]
    marked = [(b, str(field(r, "request", "execution_host"))) for r in mine if isinstance(b := r.get("pinned_backend"), str)]
    places = list(dict.fromkeys([*declared, *marked]))
    since_merge = datetime.fromisoformat(merged) if merged else None
    ran = {b: sorted(gate.loop_records(mine, repository, b), key=reserved_at)
           for b in dict.fromkeys(b for b, _ in places)}
    lines: list[str] = []
    for backend, runs in ran.items():
        live = [r for r in mine if r.get("pinned_backend") == backend and r.get("full_loop", True) is True and r.get("state") != "concluded"]

        def facts(own: list[dict[str, Any]]) -> tuple[str, int]:
            newest = own[-1] if own else {}
            start = reserved_at(newest) if own else since_merge
            since = {b: sum(reserved_at(r) > start for r in other) if start else 0 for b, other in ran.items() if b != backend}
            shown = " ".join(f"{name}={newest.get(key, '-')}" for name, key in (
                ("newest", "request_id"), ("verdict", "verdict"), ("sha", "observed_sha"), ("reserved", "created_at")))
            return f"{shown} since={','.join(f'{b}:{n}' for b, n in since.items()) or '-'}", max(since.values(), default=0)

        shown, most = facts(runs)
        due = after.get(backend, OVERDUE_AFTER)
        overdue = "yes" if most >= due and not live else "no"
        lines.append(f"TIP-RUN COVERAGE {backend} overdue={overdue} {shown}"
                     + (f" overdue_after={due}" if due != OVERDUE_AFTER else "") + "".join(f" running={r['request_id']}" for r in live))
        for box in (box for b, box in places if b == backend):
            lines.append(f"TIP-RUN COVERAGE {backend} box={box} "
                         + facts([r for r in runs if field(r, "request", "execution_host") == box])[0])
    return lines


def cmd_coverage(cfg: Config, args: list[str]) -> int:
    if len(args) != 1 or not args[0] or args[0].startswith("-"):
        die("execution tip-run --coverage <wave.json>")
    wave = load_wave(args[0], "file (tip-run --coverage)")
    loops = [(b, loop) for loop in wave.loops.values() if (b := loop_backend({"purpose": loop.purpose}))]
    declared = [(b, box) for b, loop in loops for box, _ in loop.places()]
    after = {b: min(loop.overdue_after for other, loop in loops if other == b) for b, _ in loops}
    records = gate.registry_records(cfg)
    if records is None:
        cli.say(f"TIP-RUN UNKNOWN coverage of {wave.wave}: the registry on {cfg.anchor} could not be read")
        return 4
    merged = first_merge(wave, gh_timeout(cfg))
    if isinstance(merged, tuple):
        cli.say(f"TIP-RUN UNKNOWN coverage of {wave.wave}: its first merge in {wave.repository} could not be read ({merged[0]})")
        return 4
    lines = coverage_lines(records, wave.wave, wave.repository, declared, merged, after)
    cli.say("\n".join(lines) or f"TIP-RUN COVERAGE none: {wave.wave} names no GPU loop and has no run of one")
    return 0


def credit_evidence(command: list[str], box: str, sha: str, tip: str, backend: str) -> str:
    return f"tip-run: credited {shlex.join(command)} on {box} at {sha} (tip of {tip})" + pin_checked(backend)


def eligible(r: dict[str, Any], wave: str, repository: str, command: list[str], tip: str, backend: str) -> bool:
    """A run the statement may credit (loopstatement.py, WHO WRITES): of this wave and repository,
    carrying the coverage mark ``"integration": true``, its running evidence beginning with the words tip-run writes for the entry's command, at its
    box and SHA, at the tip of the entry's branch (``ran_head``, a fixed position no argv word can
    reach), and ending with the entry's backend pin checked."""
    sha, box, repo = r.get("observed_sha"), field(r, "request", "execution_host"), field(r, "request", "repository")
    if not (isinstance(sha, str) and SHA40.fullmatch(sha) and isinstance(box, str) and box
            and field(r, "request", "wave") == wave
            and isinstance(repo, str) and repo.lower() == repository.lower()):
        return False  # another wave's or repository's run under a colliding id
    if field(r, "request", "integration") is not True:
        return False  # no coverage mark: a targeted run under the loop's ids (registry.py, THE LOOP'S COVERAGE)
    if "credit" in r:
        return (r.get("state") == "concluded" and r.get("verdict") == "pass"
                and field(r["history"][-1], "data", "evidence") == credit_evidence(command, box, sha, tip, backend))
    evidence = running_at(r)[1]
    return (isinstance(evidence, str) and evidence.startswith(ran_head(command, box, sha, tip))
            and evidence.endswith(pin_checked(backend)))


def candidates(parsed: TipRunArgs, request: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    """Far-side credit arguments. A branch alone permits an owed run on the first merge."""
    if parsed.credit:
        for record in reversed(numbered(parsed.id_prefix, records)):
            if record.get("state") != "concluded" or record.get("verdict") == "not-launched":
                continue
            if record.get("verdict") != "pass":
                break  # explicit recovery must execute, even if the hook could cite an owed run
            if ("credit" not in record and record.get("tip_run") and not isinstance(started_run(record), str)
                    and eligible(record, request["wave"], request["repository"], parsed.command, parsed.tip, parsed.pin_backend)):
                return [parsed.tip, record["observed_sha"], record["request_id"]]
        else:
            return [parsed.tip, "", ""]
    return ["", "", ""]


def next_id(records: list[dict[str, Any]], prefix: str) -> str:
    """``<prefix>-<n>``, ``<n>`` one past the highest the registry holds under ``<prefix>-`` (1 with
    none): never a gap's number, so ids stay in the order their runs started. Compared ignoring
    case, as the registry refuses an id that differs from one it holds only by case."""
    pattern = re.compile(re.escape(prefix) + r"-([0-9]+)", re.IGNORECASE)
    numbers = [int(found.group(1)) for r in records
               if isinstance(rid := r.get("request_id"), str) and (found := pattern.fullmatch(rid))]
    return f"{prefix}-{max(numbers, default=0) + 1}"


def yielding_to(records: list[dict[str, Any]], box: str, request_id: str) -> list[str]:
    """The records a loop run on ``box`` yields to: everything outstanding there but standing
    reservations and the run's own record, as ``<id> (<state>)``."""
    return [
        f"{r.get('request_id')} ({r.get('state')})"
        for r in records
        if r.get("state") != "concluded"
        and field(r, "request", "execution_host") == box
        and field(r, "request", "standing") is not True
        and r.get("request_id") != request_id
    ]


def measurement_facts(records: list[dict[str, Any]], box: str) -> str:
    """THE HOLDER'S FACTS (registry.py, ludics#1698) of each measurement outstanding on ``box``
    (``slot.measurement_records``, the slot's own selector), as clauses of their own after a
    refusal's words: empty for none."""
    return "".join(f"; {holder_facts(r)}" for r in measurement_records(records, box))


def reserved_refusal(records: list[dict[str, Any]], box: str, request_id: str, checkout: str, reserved: str) -> str | None:
    """THE RESERVED RUN's step 2 off one registry read: why the run does not start, or None."""
    holder = next((r for r in records if str(r.get("request_id")).lower() == reserved.lower()), None)
    if (holder is None or holder.get("state") == "concluded" or holder.get("slot_reservation") is not True
            or field(holder, "request", "execution_host") != box):
        return f"{reserved} is no outstanding slot reservation on {box} (THE RESERVED RUN)"
    if holder.get("state") == "suspended":
        return (f"its slot reservation {reserved} is suspended by {holder.get('suspended_by')}, a measurement window"
                f" holding {box}{measurement_facts(records, box)}")
    busy = [f"{r.get('request_id')} ({r.get('state')})" for r in records
            if r.get("state") != "concluded" and field(r, "request", "execution_host") == box
            and r.get("request_id") != request_id
            and (field(r, "request", "kind") == "measurement"
                 or (r.get("tip_run") is True and (r.get("state") != "running"
                                                   or same_checkout(str(r.get("remote_checkout") or ""), checkout))))]
    if busy:
        return (f"{box} has {', '.join(busy)} outstanding; a reserved loop run yields to a measurement and to another"
                f" loop run in {checkout} or still starting{measurement_facts(records, box)}")
    return None


def pending_on(cfg: Config, box: str) -> str | None:
    """Pre-reservation pending-window read (step 2 and THE RESERVED RUN): why the run does not start, or None."""
    done = pending_windows(cfg)
    try:
        decoded: Any = json.loads(done.out) if done.rc == 0 and not done.unreachable else None
    except ValueError:
        decoded = None
    if not isinstance(decoded, list) or not all(isinstance(m, dict) for m in cast(list[Any], decoded)):
        return (f"the anchor's pending windows could not be read (exit {done.rc}), so whether a window waits for {box}"
                " is unknown; a loop run never outruns one")
    marks = cast(list[dict[str, Any]], decoded)
    named = [one_line(m.get("id")) + (" (unreadable)" if m.get("unreadable")
                                      else f" ({one_line(m.get('worker'))}, {m.get('expires_left')}s left)")
             for m in marks if m.get("unreadable") or m.get("box") == box]
    if named:
        facts = "".join(f"; {pending_facts(m)}" for m in marks if not m.get("unreadable") and m.get("box") == box)
        return (f"pending window {', '.join(named)} waits for {box}; a loop run starts no new run before it opens"
                f" (registry.py, THE PENDING WINDOW){facts}")
    return None


def turn_mark(parsed: TipRunArgs) -> str:
    """The path of this loop's THE TURN mark, or '' for a run that is no LOOP'S START, or whose payload is
    the file there, by whatever name or link: the mark would replace it."""
    if not (parsed.tip and parsed.id_prefix) or parsed.reserved:
        return ""
    path = os.path.join(os.path.dirname(os.path.abspath(parsed.payload)), parsed.id_prefix + WAITING)
    with contextlib.suppress(OSError):  # nothing there, or a link to nothing
        if os.path.samefile(path, parsed.payload):
            return ""
    return path


def own_terms(mark: str, loop: str, box: str) -> tuple[int, int]:
    """(``poll``, ``overdue_after``) of the loop whose mark this is, off its wave file (THE TURN)."""
    found: list[Loop] = []
    try:
        with os.scandir(os.path.dirname(os.path.dirname(mark))) as entries:
            paths = [e.path for e in entries if e.name.endswith(".json") and e.is_file()]
    except OSError:
        paths = []
    for path in paths:
        with contextlib.suppress(cli.Exit):  # no wave file
            wave = load_wave(path, "file (tip-run)")
            found += [entry for entry in wave.loops.values() if f"{wave.wave}-{entry.name}" == loop and entry.box == box]
    return (max((entry.poll for entry in found), default=POLL),
            min((entry.overdue_after for entry in found), default=OVERDUE_AFTER))


@dataclass(frozen=True)
class Waiting:
    """THE TURN's mark, as read."""

    wave: str
    loop: str
    box: str
    at: float
    poll: int
    overdue_after: int


def waiting_of(text: str) -> Waiting | None:
    """A mark's text, or None for another shape; a field it does not know is a later writer's."""
    try:
        read: Any = json.loads(text)
    except (ValueError, RecursionError):
        return None
    fields = cast(dict[str, Any], read) if isinstance(read, dict) else {}
    wave, loop, box, at = (fields.get(key) for key in ("wave", "loop", "box", "at"))
    poll, after = fields.get("poll"), fields.get("overdue_after")
    if not (isinstance(wave, str) and isinstance(loop, str) and loop and isinstance(box, str) and isinstance(at, float)
            and type(poll) is int and 0 < poll < 10**9 and type(after) is int and after > 0):
        return None
    return Waiting(wave, loop, box, at, poll, after)


def waiting_loops(mark: str, wave: str, box: str) -> list[Waiting]:
    """The other loops of ``wave`` whose marks beside ``mark`` say they wait for ``box`` now (THE TURN)."""
    found: list[Waiting] = []
    try:
        with os.scandir(os.path.dirname(mark)) as entries:
            paths = sorted(e.path for e in entries if e.name.endswith(WAITING) and e.path != mark and e.is_file(follow_symlinks=False))
    except OSError:
        return []
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                other = waiting_of(f.read())
        except OSError:
            continue  # its loop started meanwhile, or it is unreadable: no reason to refuse
        if other and (other.wave, other.box) == (wave, box) and 0 <= wall() - other.at <= other.poll + TURN_SLACK:
            found.append(other)
    return found


def turn_of(waiting: list[Waiting], records: list[dict[str, Any]], loop: str) -> str | None:
    """THE TURN: why ``loop``'s start is another's, off one registry read, or None."""
    for other in waiting:
        there = [r for r in records if field(r, "request", "wave") == other.wave and field(r, "request", "execution_host") == other.box
                 and running_at(r)[0] is not None]
        newest = max(map(reserved_at, numbered(other.loop, there)), default=None)
        since = sum(newest is None or reserved_at(r) > newest for r in numbered(loop, there))
        if since >= other.overdue_after:
            left = max(0, math.ceil(other.at + other.poll + TURN_SLACK - wall()))
            return (f"it is {other.loop}'s turn on {other.box}: {since} run(s) of {loop} started there since its newest, it is"
                    f" overdue after {other.overdue_after}, and the box is kept for its next try for at most {left}s (tiprun.py, THE TURN)")
    return None


def far_facts(text: str) -> dict[str, str]:
    """The far side's ``key=value`` lines (the first of each key)."""
    facts: dict[str, str] = {}
    for line in text.split("\n"):
        key, sep, value = line.partition("=")
        if sep and key in ("base", "dir", "slot", "said", "credit") and key not in facts:
            facts[key] = value
    return facts


def fleet_worker(cfg: Config, args: list[str], payload: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                 refusal: list[str] | None = None) -> int:
    """Run this fleet-worker.sh with ``args`` (and a payload file appended), its stdout on stderr, by way
    of this process: a stderr nobody reads would end the command by SIGPIPE after its registry write
    landed, and its status would then say that nothing did (ludics#1528).
    With ``refusal``, its stderr is read whole and then relayed, and each ``EXECUTION REFUSED: ``
    line's text is added to the list: the registry's own words at the instant it refused (THE
    HOLDER'S FACTS, registry.py, ludics#1698)."""
    path = ""
    try:
        if payload is not None:
            descriptor, path = tempfile.mkstemp(prefix="fw-tip-run.", suffix=".json", dir=os.environ.get("TMPDIR") or "/tmp")
            with os.fdopen(descriptor, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
            args = [*args, path]
        if refusal is not None:
            return relayed(cfg.shim_command(*args), refusal)
        done = run(cfg.shim_command(*args), capture=True)
        cli.diagnose(done.out)
        return done.rc
    except OSError as exc:
        err(f"{verb}: cannot stage a payload: {exc.strerror}")
        return 1
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


REFUSED_PREFIX = "EXECUTION REFUSED: "


def relayed(argv: list[str], refusal: list[str]) -> int:
    """``fleet_worker``'s ``refusal`` form: the command's stdout and then its stderr, each read whole,
    on stderr (stdout there as ever), and its refusal lines' texts added to ``refusal``. A command
    that cannot be started completes 127, as ``transport.run``'s does."""
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    except OSError as exc:
        err(f"{argv[0]}: {exc.strerror}")
        return 127
    text = done.stderr.decode("utf-8", "replace")
    cli.diagnose(done.stdout.decode("utf-8", "replace") + text)
    refusal.extend(line[len(REFUSED_PREFIX):] for line in text.splitlines() if line.startswith(REFUSED_PREFIX))
    return done.returncode


def not_started(cfg: Config, request_id: str, why: str, log: str, *, verb: str = "TIP-RUN") -> int:
    """Conclude the dispatched reservation not-launched, then say so; exit 1, or 4 when the
    conclusion is not confirmed (the record may stay dispatched). Preserve a driver's distinct lease refusal."""
    done = {"request_id": request_id, "verdict": "not-launched", "log": log, "evidence": f"{verb.lower()}: {why}"}
    rc = fleet_worker(cfg, ["execution", "conclude"], done, verb=verb)
    if rc != 0:
        cli.say(f"{verb} UNKNOWN {request_id}: nothing started ({why}), but the not-launched conclusion is not confirmed (above); conclude it")
        return rc if rc == lease.LEASE_LOST_STATUS else 4
    cli.say(f"{verb} NOT STARTED {request_id}: {why}")
    return 1


def cmd_tip_run(cfg: Config, args: list[str]) -> int:
    if args and args[0] == "--wait":
        return cmd_wait(cfg, parse_wait(args))
    if args and args[0] == "--coverage":
        return cmd_coverage(cfg, args[1:])
    parsed = parse(args)
    try:
        with open(parsed.payload, encoding="utf-8", errors="surrogateescape") as f:
            request: Any = json.loads(f.read())
    except (OSError, ValueError) as exc:
        die(f"execution tip-run: {parsed.payload} is not a readable JSON request ({exc})")
    problem = request_problem(request, bool(parsed.tip), bool(parsed.id_prefix))
    if problem:
        die(f"execution tip-run: {problem}")
    if parsed.full_loop and not loop_backend(cast(dict[str, Any], request)):
        die(f"execution tip-run: --full-loop says a GPU-loop run is the loop's full command, so it takes a purpose"
            f" beginning '{LOOP}, <backend>:' (THE BACKEND PIN), and this request's names no backend")
    named_backend = loop_backend(cast(dict[str, Any], request))
    if parsed.credit and (named_backend or cast(dict[str, Any], request).get("integration") is not True):
        die("execution tip-run: --credit requires a non-GPU integration request")
    if parsed.leg and cast(dict[str, Any], request).get("integration") is not True:
        die("execution tip-run: --leg requires an integration request (\"integration\": true)")
    if parsed.pin_backend and named_backend and parsed.pin_backend != named_backend:
        die(f"execution tip-run: --pin-backend {parsed.pin_backend} is not the backend this request's purpose names"
            f" ({named_backend}); THE PINNED CC LOOP's flag names the purpose's own backend or stands alone")
    min_free = min_free_gib(cfg)
    fetch_timeout = fetch_timeout_s(cfg)
    fields = cast(dict[str, Any], request)
    # Until --id-prefix's number is allocated (THE REQUEST ID), a line names the run `<prefix>-?`.
    label = f"{parsed.id_prefix}-?" if parsed.id_prefix else str(fields["request_id"])
    if parsed.tip:
        repo = str(fields["repository"])
        read = revision.branch_head(repo, parsed.tip, gh_timeout(cfg))
        if not isinstance(read, str):
            cli.say(read[0])
            cli.say(f"TIP-RUN NOT STARTED {label}: the tip of {parsed.tip} in {repo} could not be read (above); nothing reserved")
            return 1
        fields = {**fields, "requested_revision": read}
        err(f"TIP-RUN TIP {label}: {parsed.tip} is {read} in {repo} on GitHub now; the run checks out that commit")
    box, sha = fields["execution_host"], fields["requested_revision"]
    if parsed.leg and (why := leg_problem(str(fields["repository"]), sha, parsed.leg, parsed.command, gh_timeout(cfg))):
        cli.say(f"TIP-RUN NOT STARTED {label}: {why}; nothing reserved")
        return 1

    # THE TURN's marks are read before the registry: a loop removes its own only once its record is there.
    mark = turn_mark(parsed)
    waiting = waiting_loops(mark, str(fields.get("wave")), box) if mark else []

    def wait_turn() -> None:
        if mark:
            poll, overdue_after = own_terms(mark, parsed.id_prefix, box)
            try:
                write_atomically(mark, json.dumps({"wave": fields.get("wave"), "loop": parsed.id_prefix, "box": box, "at": wall(),
                                                   "poll": poll, "overdue_after": overdue_after}) + "\n")
            except OSError as exc:
                err(f"TIP-RUN NOTE {label}: {shlex.quote(mark)} was not written ({exc.strerror}), so no other loop gives way to"
                    " this one (THE TURN)")

    listed = listing(cfg)
    records = records_of(listed.out) if listed.rc == 0 else None
    if records is None:
        cli.say(f"TIP-RUN UNKNOWN {label}: the anchor's registry could not be read, so whether {box} is free is unknown; nothing reserved")
        return 4
    if parsed.id_prefix:
        fields = {**fields, "request_id": next_id(records, parsed.id_prefix)}
        err(f"TIP-RUN ID {fields['request_id']}: allocated under {parsed.id_prefix}-, one past the highest number the registry holds there")
    request_id = str(fields["request_id"])
    # A request id the registry holds is never run again (step 3).
    held = record_of(records, request_id)
    if held is not None:
        cli.say(f"TIP-RUN NOT STARTED {request_id}: the registry already holds it ({held.get('state')}); a loop run takes a fresh request id")
        return 1
    if parsed.reserved:
        why = reserved_refusal(records, box, request_id, parsed.checkout, parsed.reserved) or pending_on(cfg, box)
    else:
        busy = yielding_to(records, box, request_id)
        why = (f"{box} has {', '.join(busy)} outstanding; a loop run yields to it{measurement_facts(records, box)}" if busy
               else pending_on(cfg, box) or turn_of(waiting, records, parsed.id_prefix))
    if why:
        wait_turn()
        cli.say(f"TIP-RUN NOT STARTED {request_id}: {why}; nothing reserved")
        return 1

    # The request is staged anew, marked beside it as this verb's (registry.py, THE LOOP RUN UNDER A
    # HALT: a halt admits it, the verdict the halt waits for), with the revision and id resolved above.
    # THE RESERVED RUN: a run in the reserved slot names it beside the request (registry.py, THE SLOT RESERVATION).
    refused: list[str] = []
    rc = fleet_worker(cfg, ["execution", "run"], {**fields, "tip_run": True,
                                                   **({"reserved_by": parsed.reserved} if parsed.reserved else {}),
                                                   **({"integration_leg": parsed.leg} if parsed.leg else {})},
                      refusal=refused)
    if mark:
        with contextlib.suppress(OSError):
            os.unlink(mark)
    if rc != 0:
        if rc == 4:
            cli.say(f"TIP-RUN UNKNOWN {request_id}: the reservation's outcome is unknown (above); reconcile it")
        else:
            # THE HOLDER'S FACTS (registry.py, ludics#1698): the registry's refusal, as it said it
            # when it refused (a measurement reserved since the read above names itself there), on
            # the line the loop keeps; its owner text is one line (registry.py's one_line).
            said = f": {refused[-1]}" if refused else ""
            cli.say(f"TIP-RUN NOT STARTED {request_id}: the reservation was refused (above){said}")
        return rc
    # THE YIELD, AGAIN (step 2): the read above is not atomic with the reservation, so a leg or a
    # second loop run reserved in between is looked for once ours is published. Of two that race,
    # each sees the other's record and yields, or the later one sees the earlier one's: never both run.
    nothing = f"{box}:{parsed.checkout} (no run directory: nothing started)"
    listed = listing(cfg)
    records = records_of(listed.out) if listed.rc == 0 else None
    if records is None:
        return not_started(cfg, request_id, f"the registry could not be re-read after the reservation, so whether {box} is still free is unknown", nothing)
    if parsed.reserved:
        why = reserved_refusal(records, box, request_id, parsed.checkout, parsed.reserved)
        if why:
            return not_started(cfg, request_id, f"{why}, read once this run was reserved", nothing)
    else:
        busy = yielding_to(records, box, request_id)
        if busy:
            wait_turn()
            return not_started(cfg, request_id, f"{box} has {', '.join(busy)} outstanding, reserved beside this run; a loop run"
                                                f" yields to it{measurement_facts(records, box)}", nothing)

    # The box's own fleet-worker.sh runs the slot, so it must be the one `execution run` just tried
    # to bring current: that refresh reports and never fails the dispatch, so it is asked again
    # here (a current checkout answers at once) and anything but REFRESH OK starts nothing.
    if not is_local(cfg, box) and refresh_box(cfg, box, to_stderr=True) != 0:
        return not_started(cfg, request_id, f"the skills checkout on {box} is not confirmed fresh (above), so its fleet-worker.sh may be stale", nothing)
    fw = os.path.join(cfg.here, os.path.basename(cfg.script)) if is_local(cfg, box) else ""
    kind = "cpu" if parsed.cpu else "gpu"
    backend = loop_backend(fields)  # a GPU loop's: the far side checks it and the record is marked
    checked = backend or parsed.pin_backend  # THE PINNED CC LOOP: checked, never marked
    base, base_how = (parsed.base, "--base") if parsed.base else (parsed.tip, "--tip") if parsed.tip else ("", "")

    def far_words(credit_branch: str, tested: str, tested_run: str) -> list[str]:
        return [*FAR_ARGS.words(
            co=parsed.checkout, sha=sha, runs=parsed.runs, fw=fw, kind=kind, settle=str(SETTLE), backend=checked,
            min_free=min_free, base=base, base_how=base_how, fetch_timeout=fetch_timeout, reserved=parsed.reserved,
            credit_branch=credit_branch, tested=tested, tested_run=tested_run, request=request_id), *parsed.command]

    offer = candidates(parsed, fields, records)
    script = prelude(cfg, box) + disk_claims(records, box, request_id) + FAR
    done = run_on(cfg, box, script, far_words(*offer), capture=True)
    answer = far_facts(done.out).get("credit")
    if offer[0] and done.rc == 0 and answer:
        tested, _, citation = answer.partition(" ")
        if not credit_ok(tested, citation) or (":" not in citation and [tested, citation] != offer[1:]):
            cli.say(f"TIP-RUN UNKNOWN {request_id}: unreadable credit from {box}; reconcile it")
            return 4
        credit = {"sha": tested, "record": citation}
        conclusion = {"request_id": request_id, "verdict": "pass", "credit": credit,
                      "observed_sha": sha, "remote_checkout": parsed.checkout, "handle": "credit:" + citation,
                      "log": f"credited {citation} at {tested}",
                      "evidence": credit_evidence(parsed.command, box, sha, parsed.tip, parsed.pin_backend)}
        refused = []
        rc = fleet_worker(cfg, ["execution", "conclude"], conclusion, refusal=refused)
        current = read_record(cfg, request_id) if rc else None
        if not rc or (isinstance(current, dict) and current.get("credit") == credit and current.get("observed_sha") == sha):
            cli.say(f"TIP-RUN CREDITED {request_id} {box} {sha} {tested} {citation}")
            return 0
        if not (rc == 1 and refused and isinstance(current, dict) and current.get("state") == "launching"
                and bound_commit(current) == sha):
            cli.say(f"TIP-RUN UNKNOWN {request_id}: could not confirm the credit; reconcile it")
            return 4
        aside(f"TIP-RUN NOTE {request_id}: credit refused, starting the suite")
        done = run_on(cfg, box, script, far_words("", "", ""), capture=True)
    text = done.out.rstrip("\n")
    if done.unreachable:
        uncertain = {"request_id": request_id, "state": "uncertain",
                     "evidence": f"tip-run: ssh to {box} failed (exit 255) while preparing or starting the run; whether it started is unknown"
                                 + refusal_note(done)}
        fleet_worker(cfg, ["execution", "record"], uncertain)
        cli.say(f"TIP-RUN UNKNOWN {request_id}: "
                + no_answer(done, box, " while the run was being started; recorded uncertain, reconcile it"))
        return 4
    refusals = [line for line in text.split("\n") if line.startswith("TIP-RUN REFUSED: ")]
    if done.rc == 1 and refusals:
        why = refusals[-1][len("TIP-RUN REFUSED: ") :]
        return not_started(cfg, request_id, why, nothing)
    facts = far_facts(text)
    run_dir, slot = facts.get("dir", ""), facts.get("slot", "")
    if done.rc != 0 or not run_dir or slot not in ("held", "ended", "unsettled"):
        cli.emit(text)
        cli.say(f"TIP-RUN UNKNOWN {request_id}: unreadable answer from {box} (exit {done.rc}); the record stays dispatched, reconcile it")
        return 4
    if slot == "ended":
        why = f"the slot did not run the command ({facts.get('said') or 'no slot line in the log'})"
        return not_started(cfg, request_id, why, f"{box}:{run_dir}/log")
    if slot == "unsettled":
        waited = f" (bg-run.sh wait: {facts['said']})" if facts.get("said") else ""
        cli.say(f"TIP-RUN UNKNOWN {request_id}: no slot answer in {run_dir} on {box} within {SETTLE}s{waited};"
                " read its log, then record or conclude the reservation")
        return 4
    running = {"request_id": request_id, "state": "running",
               "evidence": ran_head(parsed.command, box, sha, parsed.tip)
                           + (f"; base {facts['base']}" if facts.get("base") else "")
                           + (pin_checked(parsed.pin_backend) if parsed.pin_backend and not backend else ""),
               "observed_sha": sha, "remote_checkout": parsed.checkout,
               "handle": f"bg-run:{box}:{run_dir}", "log": f"{box}:{run_dir}/log"}
    if backend:
        running["pinned_backend"] = backend  # the far side started it only past THE BACKEND PIN
        running["full_loop"] = parsed.full_loop  # and whether it was the loop's full command, as the caller says
    if fleet_worker(cfg, ["execution", "record"], running) != 0:
        cli.say(f"TIP-RUN UNKNOWN {request_id}: the run started in {run_dir} on {box} at {sha}, but the registry did not"
                " take its running record (above); the record stays dispatched, record it by hand")
        return 4
    cli.say(f"TIP-RUN STARTED {request_id} {box} {sha} {run_dir}")
    if backend and not parsed.full_loop:
        cli.note(f"TIP-RUN NOTE {shlex.quote(request_id)}",
                 "targeted GPU-loop run (full_loop: false); not a last-green candidate")
    return 0


# Far side of `--wait`, on the run's box: the coordinator's bg-run.sh, the rest of this script, waits on
# the directory. bash reads a script from a pipe no further than the line it runs, so the exec'd one
# reads on from there (THE LOST RESULT: no here-document); from a file bash 3.2 reads further, so
# `run_on` is told (`execs_reader`). Args: the run directory, the bound.
# Prints wait's one line and exits with its code
# (its heartbeats go to stderr, passed through), or one TIP-RUN REFUSED line, exit 1, for a
# directory that is not there.
WAIT_ARGS = NamedArgs("tip-run-wait", "dir within")
WAIT_HEAD = WAIT_ARGS.take + r"""[ -d "$dir" ] || { echo "TIP-RUN REFUSED: no run directory $dir on $BOX"; exit 1; }
exec bash -s -- wait "$dir" --within "$within"
"""


def started_run(record: dict[str, Any]) -> tuple[str, str, str] | str:
    """A running record the start wrote, as (box, dir, sha), or why it is not one."""
    host = field(record, "request", "execution_host")
    handle, sha = record.get("handle"), record.get("observed_sha")
    found = HANDLE.fullmatch(handle) if isinstance(handle, str) else None
    if found is None or found.group(1) != host:
        return f"its handle is {json.dumps(handle)}, not bg-run:{host}:<dir>, the one a started tip-run records"
    if not (isinstance(sha, str) and SHA40.fullmatch(sha)):
        return f"its observed_sha is {json.dumps(sha)}, not one full SHA"
    return found.group(1), found.group(2), sha


def concluded_line(record: dict[str, Any]) -> str:
    """``TIP-RUN CONCLUDED <id> <verdict> <box> <sha> <dir>`` off a concluded record, ``-`` for a
    field it lacks (a not-launched record names no run)."""
    handle = record.get("handle")
    found = HANDLE.fullmatch(handle) if isinstance(handle, str) else None
    words = [record.get("verdict"), field(record, "request", "execution_host"), record.get("observed_sha"),
             found.group(2) if found else None]
    shown = [w if isinstance(w, str) and w else "-" for w in words]
    return f"TIP-RUN CONCLUDED {record.get('request_id')} {' '.join(shown)}"


# Far side of ``full_volume``: for the anchor's state and each directory bash may keep a here-document
# in (3.2 on macOS takes /var/tmp whatever TMPDIR says), `dir=<path>` and df's line for it.
VOLUMES = r"""for d in "$(expand_tilde "$ANCHOR_STATE")" "${TMPDIR:-/tmp}" /tmp /var/tmp; do
  printf 'dir=%s\n' "$d"; LC_ALL=C df -Pk "$d" </dev/null 2>/dev/null | tail -n 1
done
"""
VOLUME_ROOM = re.compile(r"^dir=(.*)\n.* (-?[0-9]+) +[0-9]+%", re.MULTILINE)


def full_volume(cfg: Config) -> str:
    """THE LOST RESULT where the registry was not read: a clause naming the first of VOLUMES with
    under 1 MiB available (bg-run.sh's own bound), empty for none or none read. It states the room df
    read, never that it is why the read failed."""
    done = run_on(cfg, cfg.anchor, prelude(cfg, cfg.anchor) + VOLUMES, [], capture=True)
    for path, room in cast(list[tuple[str, str]], VOLUME_ROOM.findall(done.out)):
        if int(room) < 1024:
            return (f"; the volume of {shlex.quote(path)} on {cfg.anchor} is full ({max(int(room), 0)} KiB available),"
                    " and a run whose directory is on it may have lost its result")
    return ""


def read_record(cfg: Config, request_id: str) -> dict[str, Any] | None | str:
    """The record of ``request_id``, None when the registry holds none, or why it could not be read."""
    listed = listing(cfg)
    records = records_of(listed.out) if listed.rc == 0 else None
    if records is None:
        return f"the anchor's registry could not be read (exit {listed.rc})" + (refusal_note(listed) if listed.unreachable else full_volume(cfg))
    return record_of(records, request_id)


def cmd_wait(cfg: Config, parsed: WaitArgs) -> int:
    request_id = parsed.request_id
    record = read_record(cfg, request_id)
    if isinstance(record, str):
        cli.say(f"TIP-RUN UNKNOWN {request_id}: {record}; nothing waited on")
        return 4
    if record is None:
        cli.say(f"TIP-RUN REFUSED {request_id}: the registry holds no such request")
        return 1
    if record.get("state") == "concluded":
        return concluded(cfg, record, parsed.tip)
    if record.get("state") != "running":
        cli.say(f"TIP-RUN REFUSED {request_id}: it is {record.get('state')}, not a run tip-run started (running); reconcile it")
        return 1
    run_facts = started_run(record)
    if isinstance(run_facts, str):
        cli.say(f"TIP-RUN REFUSED {request_id}: {run_facts}; conclude it by hand")
        return 1
    box, run_dir, sha = run_facts
    bg_script = bg_run_path(cfg)
    try:
        source = bg_run_source(bg_script)
    except OSError as exc:
        die(f"execution tip-run --wait: cannot read {bg_script} ({exc.strerror})")
    script = prelude(cfg, box) + WAIT_HEAD + source
    done = run_on(cfg, box, script, WAIT_ARGS.words(dir=run_dir, within=str(parsed.within)), capture=True, execs_reader=True)
    lines = done.out.rstrip("\n").split("\n")
    said = lines[-1] if lines else ""
    if done.unreachable:
        cli.say(f"TIP-RUN UNKNOWN {request_id}: " + no_answer(done, box, "; nothing concluded, re-issue the wait"))
        return 4
    if done.rc == 1 and said.startswith("TIP-RUN REFUSED: "):
        cli.say(f"TIP-RUN UNKNOWN {request_id}: {said[len('TIP-RUN REFUSED: '):]}; nothing concluded, reconcile it")
        return 4
    verdict = bgrun.parse(said, done.rc)  # the line's word, and only when it is the exit's
    word = verdict.word if verdict is not None else None
    if word is bgrun.Word.RUNNING:
        cli.say(f"TIP-RUN RUNNING {request_id} {box} {run_dir}: {said}")
        return 3
    if word is not bgrun.Word.RC and word is not bgrun.Word.STOPPED:
        cli.say(f"TIP-RUN UNKNOWN {request_id}: bg-run.sh wait on {run_dir} on {box} said {said!r} (exit {done.rc});"
                " nothing concluded, reconcile it (bg-run.sh's header reads the verdict)")
        return 4
    rc = fleet_worker(cfg, ["execution", "conclude", "--from-bg-run", run_dir, "--request", request_id, "--sha", sha, "--box", box])
    if rc != 0:
        cli.say(f"TIP-RUN UNKNOWN {request_id}: the run in {run_dir} on {box} ended ({said}), but its conclusion is not confirmed"
                " (above); re-issue the wait")
        return 4
    record = read_record(cfg, request_id)
    if not isinstance(record, dict) or record.get("state") != "concluded":
        cli.say(f"TIP-RUN UNKNOWN {request_id}: concluded (above), but its record could not be read back; re-issue the wait to read its verdict")
        return 4
    return concluded(cfg, record, parsed.tip)


def concluded(cfg: Config, record: dict[str, Any], tip: str) -> int:
    """A concluded record's answer: its line, THE HALT NOTE on a red, and with ``--tip`` the next move."""
    cli.say(concluded_line(record))
    halt_note(cfg, record)
    return next_tip(cfg, record, tip)


# Far side of THE HALT NOTE's test match, on the box holding the run's directory. Args: the log,
# then the names. Prints `log=1` (else `log=0` alone), then `named=<name>` for each name the log
# holds as a fixed string between non-word characters, `unread=<name>` for one grep could not read.
LOG_NAMES_ARGS = NamedArgs("log-names", "log", rest=True)
LOG_NAMES = LOG_NAMES_ARGS.take + r"""[ -f "$log" ] || { printf 'log=0\n'; exit 0; }
printf 'log=1\n'
for name in "$@"; do
  LC_ALL=C grep -a -F -w -q -e "$name" "$log" </dev/null 2>/dev/null; grc=$?
  case $grc in 0) printf 'named=%s\n' "$name" ;; 1) ;; *) printf 'unread=%s\n' "$name" ;; esac
done
"""


# Far side of ``red_lines``, on the box holding the run's directory. Args: the log, a grep -E pattern.
# Prints `log=1` then the first matching lines, `log=0` for no log; exits 3 when grep could not read either.
LOG_LINES_ARGS = NamedArgs("log-lines", "log pattern")
LOG_LINES = LOG_LINES_ARGS.take + r"""[ -f "$log" ] || { printf 'log=0\n'; exit 0; }
printf 'log=1\n'
LC_ALL=C grep -a -E -m 200 -e "$pattern" "$log" </dev/null 2>/dev/null; grc=$?
[ "$grc" -le 1 ] || exit 3
"""


def red_lines(cfg: Config, box: str, run_dir: str, pattern: str) -> list[str] | str:
    """The distinct lines of the run's log that <pattern> matches, blanks folded (waveloop.py, THE RED
    LINES), or why they could not be read."""
    done = run_on(cfg, box, prelude(cfg, box) + LOG_LINES, LOG_LINES_ARGS.words(log=f"{run_dir}/log", pattern=pattern), capture=True)
    if done.unreachable:
        return no_answer(done, box)
    lines = done.out.rstrip("\n").split("\n")  # grep's records: a progress line's carriage returns split none
    if done.rc == 0 and lines[:1] == ["log=0"]:
        return f"no log {run_dir}/log on {box}"
    if done.rc != 0 or lines[:1] != ["log=1"]:
        return f"grep could not read the log or the pattern on {box} (exit {done.rc})"
    return list(dict.fromkeys(" ".join(line.split()) for line in lines[1:]))


# Far side of THE HALT NOTE's halt read, on the anchor. Prints `halt=0` (nothing at all at the
# marker's path, in a state directory that can be searched: the registry's ``absent``), `halt=1`
# then the marker's text, or `halt=unread` (a state directory that cannot be searched, or a marker
# there that cannot be read: a non-regular file, an unreadable file, a dangling or looping link).
HALT_READ_ARGS = NamedArgs("halt-read", "token")
HALT_READ = lease.LEASES + lease.HALT_STATE + HALT_READ_ARGS.take + r"""caller_halt "$token" || { printf 'halt=unread\n'; exit 0; }
if [ "$halt_present" = 0 ]; then printf 'halt=0\n'; exit 0; fi
printf 'halt=1\n%s\n' "$halt_text"
"""


def read_halt(cfg: Config) -> str | None | tuple[str]:
    """THE HALT NOTE's halt: the reason the standing halt's marker states, None with no halt, or
    (why,) when it could not be read (a marker the registry would refuse, as empty, included)."""
    done = run_on(cfg, cfg.anchor, prelude(cfg, cfg.anchor) + HALT_READ, HALT_READ_ARGS.words(token=my_token(cfg)), capture=True)
    if done.unreachable:
        return (no_answer(done, f"the anchor {cfg.anchor}"),)
    said, _, marker = done.out.partition("\n")
    if done.rc == 0 and said == "halt=0" and not marker:
        return None
    if done.rc == 0 and said == "halt=1":
        generation, reason = halt_generation(marker), halt_reason(marker).strip()
        if generation and generation.strip() and reason:
            return reason
        return (f"the marker on the anchor {cfg.anchor} states no halt the registry would read",)
    if done.rc == 0 and said == "halt=unread":
        return (f"the marker on the anchor {cfg.anchor} is there but cannot be read",)
    return (f"an unreadable answer from the anchor {cfg.anchor} (exit {done.rc})",)


def halt_shapes(reason: str) -> tuple[list[str], list[str]]:
    """THE HALT NOTE's two shapes in the halt's reason: its commits and its tests, each once, in order."""
    commits = list(dict.fromkeys(HALT_COMMIT.findall(reason)))
    tests = list(dict.fromkeys(name for found in HALT_TEST.findall(reason) if (name := found.rstrip("."))))
    return commits, tests


def commit_match(cfg: Config, repo: str, commit: str, sha: str) -> str | None | tuple[str]:
    """``at`` when ``sha`` begins with the halt's commit, ``past`` when GitHub says it descends from
    it, None when it does neither, or (why,) when GitHub's answer could not be read."""
    if sha.startswith(commit):
        return "at"
    if not revision.REPOSITORY.fullmatch(repo):
        return (f"the record's repository {repo!r} is not <owner>/<name> on GitHub",)
    done = proc.run_tool("gh", ["api", "--hostname", "github.com", f"repos/{repo}/compare/{commit}...{sha}", "-q", ".status"],
                         stdin=subprocess.DEVNULL, timeout=gh_timeout(cfg))
    status = done.stdout.strip()
    if done.rc == 0 and status in ("ahead", "identical"):
        return "past" if status == "ahead" else "at"
    if done.rc == 0 and status in ("behind", "diverged"):
        return None
    lines = done.stderr.strip().splitlines()
    return (f"GitHub's compare answered {status or (lines[-1].strip() if lines else f'gh exit {done.rc}')!r}",)


def log_names(cfg: Config, box: str, run_dir: str, names: list[str]) -> set[str] | str:
    """The names the run's log holds (LOG_NAMES), or why the log could not be read."""
    done = run_on(cfg, box, prelude(cfg, box) + LOG_NAMES, [*LOG_NAMES_ARGS.words(log=f"{run_dir}/log"), *names], capture=True)
    if done.unreachable:
        return no_answer(done, box)
    lines = done.out.rstrip("\n").split("\n")
    if done.rc != 0 or lines[0] != "log=1":
        return f"no log {run_dir}/log on {box}" if lines[0] == "log=0" else f"an unreadable answer from {box} (exit {done.rc})"
    unread = [line[len("unread="):] for line in lines[1:] if line.startswith("unread=")]
    if unread:
        return f"grep could not read {run_dir}/log on {box}"
    return {line[len("named="):] for line in lines[1:] if line.startswith("named=")}


def halt_note(cfg: Config, record: dict[str, Any]) -> None:
    """THE HALT NOTE (see the header): one stdout line when a red record matches the standing halt's
    reason, else nothing; what could not be read is one stderr note each, never a match."""
    request_id, sha = record.get("request_id"), record.get("observed_sha")
    if record.get("verdict") not in RED:
        return
    note = f"TIP-RUN NOTE {request_id}:"
    if not (isinstance(sha, str) and SHA40.fullmatch(sha)):
        err(f"{note} its observed_sha is {json.dumps(sha)}, not one full SHA, so no match with a halt is noted")
        return
    reason = read_halt(cfg)
    if reason is None:
        return
    if isinstance(reason, tuple):
        err(f"{note} the halt could not be read ({reason[0]}), so no match with it is noted")
        return
    commits, tests = halt_shapes(reason)
    facts: list[str] = []
    repo = str(field(record, "request", "repository"))
    for commit in commits:
        matched = commit_match(cfg, repo, commit, sha)
        if isinstance(matched, tuple):
            err(f"{note} whether {sha} descends from {commit} (the halt's reason names it) is unread: {matched[0]}")
        elif matched == "at":
            facts.append(f"its commit {sha} is {commit}, which the reason names")
        elif matched == "past":
            facts.append(f"its commit {sha} descends from {commit}, which the reason names (inside the halt's span)")
    missing: list[str] = []
    if tests:
        handle = record.get("handle")
        found = HANDLE.fullmatch(handle) if isinstance(handle, str) else None
        named = log_names(cfg, found.group(1), found.group(2), tests) if found else f"its handle is {json.dumps(handle)}, not bg-run:<box>:<dir>"
        if isinstance(named, str):
            err(f"{note} whether its log names {', '.join('test=' + t for t in tests)} (the halt's reason does) is unread: {named}")
        else:
            facts += [f"its log names test={t}, which the reason names" for t in tests if t in named]
            missing = [f"test={t}" for t in tests if t not in named]
    if facts:
        absent = f"; its log does not name {', '.join(missing)}" if missing else ""
        cli.say(f"TIP-RUN HALT {request_id} matches the standing halt: {'; '.join(facts)}{absent}; the halt's reason: {one_line(reason)}")


def next_tip(cfg: Config, record: dict[str, Any], branch: str) -> int:
    """With ``--tip``, the loop's next move once its run is concluded (ludics-lite#618: an idle loop
    starts again as soon as the tip moves): ``TIP-RUN TIP <branch> <sha> moved`` when the branch's
    head on GitHub is no longer the run's commit, ``... current`` when it is, ``... unread`` with why
    when GitHub did not answer. Only this line is added; the exit stays 0, the record is concluded."""
    if not branch:
        return 0
    repo = str(field(record, "request", "repository"))
    read = revision.branch_head(repo, branch, gh_timeout(cfg))
    if not isinstance(read, str):
        cli.say(f"TIP-RUN TIP {branch} - unread: {read[0]}")
    else:
        cli.say(f"TIP-RUN TIP {branch} {read} {'current' if read == record.get('observed_sha') else 'moved'}")
    return 0

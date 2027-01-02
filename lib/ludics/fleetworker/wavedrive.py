"""``wave drive`` and ``wave turn``: the routine answers to a CLI worker's returned turns.

A CLI worker ends its turn for every handoff: a review request, an execution request, a result, the
hand-back. wave-20261111-ocannl's coordinator read 142 such turns by hand, and 140 of them needed no
judgment: 55 hand-backs, 51 review requests, 14 execution requests, 12 results, 6 confirm requests.
Each cost it a handful of tool calls, and every slip it made came from that volume. This driver
answers those turns, so the coordinator is asked only what a rule cannot answer.

    wave drive <wave.json> [--poll <seconds>] [--once]   every CLI worker of the wave, until stopped
    wave turn <wave.json> <task>                          one worker's returned turn, once
    wave deliver <wave.json> <task> ...                   queue, list, ready or cancel deferred delivery (wavedeliver.py)

WHO IT SERVES. The board's rows whose ``transport`` is ``cli`` and ``kind`` is ``codex``,
``claude`` or ``gemini``, with a ``worker`` and an ``agent_host``, in a live state past ``pending``. A native
worker is outside it: its turn returns to its coordinator's own runtime, where no process can
resume it, and the coordinator answers it with the same verbs (``wave review``, ``execution
assign``). A driver that cannot tell two turns apart would answer one twice or never, so each
kind's turns are named by a counter that moves once per turn.

A TURN is a count, of one worker and session. A Codex worker's is its ``resumes`` (``status``'s
field: 0 for its launch, one more for each resume: a Codex turn is one process). A Claude worker's
process outlives its turns (a message is appended to it, and ``resumes`` does not move), so its
count is ``status``'s ``results=``, the turns its stream has ended (its ``result`` events since the
launch, across resumes): turn n is the one that wrote the n-th result, and turn 0 one that has
written none (it died at startup). Its ledger lines carry ``"count": "results"``, and a line
without it is a Codex turn's, so neither numbering is read as the other. A worker launched again
in a task's place, under another name or the same one (``launch --replace``), has a new session
and counts from 0 again, and it does not inherit the turns its predecessor was answered. The
ledger, ``<wave dir>/logs/drive.jsonl``, holds one line per step taken for a task, worker, session
and turn, and a turn whose last line is final (``answered`` or ``attention``) is never read again,
so a restarted driver answers nothing twice. ONE DRIVER per wave: an exclusive ``flock`` on
``logs/drive.lock``, taken without waiting; ``wave turn`` takes it too, so it refuses while a
driver runs.

EACH TICK, for each worker: ``status`` on its box. ``RUNNING`` is read for A STALL alone (below). ``EXITED`` (and, for
a Claude worker, ``IDLE``: its process up and its turn ended) with no final ledger line is a
returned turn, and THE TURN'S OWN MESSAGE is read before anything is answered: ``attach`` (which
returns at once for a process that has exited or is idle) must say ``DONE``, its verdict for a turn
that ended in ``turn.completed`` past the worker's turn offset, or for a Claude worker ``IDLE``,
its turn's reply to the latest message sent. A Claude worker's status line is read further, and
whatever it does not show is the next tick's, recorded nowhere: a line with no numeric
``results=`` names no turn; an ``IDLE`` line whose ``unread=`` is not 0 shows a message the CLI has
not echoed (an answer, or the coordinator's, on its way), so the idle turn is not that message's
reply, and one whose ``turn=`` is not ``ended`` or whose ``background_tasks=`` is not 0 shows a
turn that began after the far side read the state. THE RE-READ: once the message is read, ``status`` is read again, and the turn is answered
only when the session and the count are unchanged and the state is still a returned one. The
count only grows, so an unchanged count proves the message read was the n-th result's; a turn the
worker began on its own meanwhile (a ``ScheduleWakeup``) leaves the reading to the next tick. A
TURN THAT DIED: a Claude worker that is ``EXITED``, ``VANISHED`` or ``UNKNOWN`` while its count's
turn was ``answered`` took the answer and ended no turn since, which no count would ever show:
attention, once. ``ORPHANED`` is told the same way, its CLI outliving its tmux session (it may
still run that turn, and ``unstick --kill`` resumes it). A REVIEW OUTRUN: a Claude worker whose count moved past a turn whose
review (or peer plan relay: PAIRED PLANNING) still runs (a turn it began on its own meanwhile) has the newer turn's message read under
THE RE-READ, kept in its ``msgs/`` file and named in an attention line, once, before the review is
collected as before: the review's answer is sent, and two answers are not raced. Only then is the
final message read with ``log --last-result``, saved to ``msgs/<task>.<worker>.<session>.<turn>.md``
(every file of a turn is named by the turn's whole identity), and classified by
THE MARKERS. ``log --last-result`` alone would not do: it skips a turn that never completed and
prints the message of the turn before it, so a resumed worker that died at startup would be
answered with its previous handoff again. A verdict other than ``DONE`` (``FAILED``: killed, no
terminal event, a failed turn), the states ``ORPHANED``, ``VANISHED`` and ``UNKNOWN``, and a turn
with no final message are attention. A box that does not answer, and a status line this driver cannot read, are tried again
next tick and recorded nowhere: only a state the worker is really in ends a turn's reading.

THE BURIED MARKER (ludics#2311). A background task's late notice can wake a Claude worker for one more
short turn after the one that ended with its marker, and the driver then reads only the later. So
when a Claude turn's message is empty or has no handoff line at all, the driver reads the turns the
worker ended since it read the latest message sent to it, under THE RE-READ too. When exactly one
of the earlier ones holds a handoff line, that message is answered in the returned turn's place: it
becomes the turn's ``.md`` file, the later message is kept as ``.late.md``, and the ledger's lines
and the resume guards stay the returned turn's. A handoff line only the coordinator answers is
handed up the same way. WHICH RECORD says "since the last message": the worker's stream, by its
CLI's echo of the message the record names as the latest sent (farside.LOG_SINCE_MESSAGE), not this
ledger, which knows nothing of a message the coordinator sent by hand, nor ``resumes``, which does
not move for a live worker. Where the stream does not say, where none or several of the turns hold a
handoff line, the turn is attention, as any with no marker. NEVER TWICE: an answer sent is a message, so the turn it
answered is no longer since the last one. A step that sent nothing (an attention, a hand-back, a
retry) left a ledger line: when the earlier turn, or one between it and this, has any line, the
driver has taken that marker up, and the turn is attention. A review or a relay still running
for it is A REVIEW OUTRUN, read before this. BOUNDARY: the later message is not judged: one that
takes the marker back in prose alone does not stop the answer. A Codex or Gemini turn is one process,
which no notice wakes, and is read as before.

THE MARKERS, a fail-closed allowlist over the final message's non-blank lines. The scan begins
after ``log --last-result`` selects the text. Gemini step selection (farside.LOG_LAST_RESULT)
reads earlier steps with this list's fence forms, so a fenced example there is no marker. The closed list
of block forms excluded from marker reading is: explicit `>`-prefixed lines, backtick fences and
tilde fences, each with up to three leading spaces. A fence opens with at least three matching
characters and optional info (without backticks for a backtick fence), and ends at a fence of
the same character and at least the opening length with only trailing whitespace, or at EOF.
List-relative and indented code, lazy quote continuations, inline spans and HTML get no special
handling. The first position still refers to the original message. Exactly one of these
forms holds, or THE PAIR below them, or the turn goes to the re-prompt or attention path:
  windows   a line that is exactly ``WINDOWS_WITNESS_REQUEST`` (coordinator attention,
            never assigned; its payload is kept verbatim, not parsed or executed)
  request   a line that is exactly ``EXECUTION_REQUEST``
  result    one or more lines ``EXECUTION_RESULT {json}``, and no line that starts with the word
            ``EXECUTION_RESULT`` and is not that, whole (a wrapped, space-separated or cut result is
            never dropped beside a good one: the turn is attention, naming the expected JSON form)
  review    a line that is exactly ``REVIEW_REQUEST <pr> <40-hex sha>``, wherever it stands
            (ludics#1967: a worker that added a sentence after it waited for a review nobody started),
            and after it only prose: no line that starts with a handoff token. The same line twice is
            two markers. ``<pr>`` is a closed list: ``<n>``, ``#<n>``, or the pull request's link
            (#2258), whole and with nothing after its number:
            ``https://github.com/<owner>/<repo>/pull/<n>``
  confirm   likewise, ``CONFIRM_REQUEST <pr> <40-hex sha>``
  handback  the first line starts with the word ``HANDBACK``
THE PAIR (ludics#2415) is the one combination read: one or more ``result`` lines, then one ``review``
or ``confirm`` line, which is the message's last non-blank line (an excluded block counts as a line
here). No other line of the message starts with a handoff token; prose may stand before and between.
Any other two forms in one message (a request before a result, a request with even prose after it,
a later ``HANDBACK`` line beside another marker) are attention. Unrecognised messages are named by the last
line's first word. A paired worker's PLAN ENVELOPE is read first: a
message with a line that is exactly ``PLAN_READY`` from its first column, trailing blanks allowed,
and a later such ``END_PLAN_READY`` (``peerplan/transcript.py``'s ``marker``, the rule ``save-plan``
extracts by) is a ``plan`` turn (PAIRED PLANNING, below), whatever lines it holds, since a plan's
Verification section may quote a marker (an ``EXECUTION_REQUEST`` example) that is no request. A
handoff line outside the envelope makes it the coordinator's turn instead, and so does an envelope
whose marker lines are indented or padded: it is named, and no marker inside it is read. A ``plan``
turn may still hold a plan ``save-plan`` refuses by name: blank, opened twice, or beside a marker
line in a block excluded above, which ``save-plan`` reads. A token is read from a line as a
whole word, here and in every form above (``handoff.handoff_token``: a stripped line starting with
a ``HANDOFF_TOKENS`` token, no letter, digit or underscore after it, so ``PENDING_TTL`` and
``EXECUTION_RESULT_TTL`` are none). THE HANDOFF GRAMMAR (handoff.py, #1760) is the one
farside.LOG_LAST_RESULT's Gemini step selection reads, so a line it trims away is one classify
reads no marker from.

  re-prompt a Gemini final with no recognised or misplaced marker gets one automatic request
            to resend, per worker session. Explicit coordinator handoffs (``NEEDS_DESIGN``,
            ``PLAN_ESCALATION``, ``PLAN_RECONCILED``, ``PENDING``, ``EXECUTION_REBIND``) and malformed markers go to attention. The driver
            persists the attempt before calling unstick. If interrupted before it records an
            outcome and the same turn is still returned, it raises attention for reconciliation.
            A later marker-less final in that session goes to attention.

THE ANSWERS:
  windows   attention immediately, once per returned turn, naming the saved request. The
            coordinator follows executions.md, Bounded native Windows verification.
  request   ``execution assign <reserve/<task>-base.json> <message> --wave <wave.json> --message <file>
            --unstick <box> <worker> --status <file> --queue``: it reserves, dispatches and resumes in one call
            (``--wave`` gives assign THE PLACEMENT's facts, assign.py: a correctness runner that names a
            need is placed on another eligible box when its own is full, or from the first when it names
            none, inside this one call, so a move is never a partial turn), and its
            input omits the excluded blocks above, retaining every line inside a live request
            block for JSON validation. The saved final remains whole, and assignment attention
            names the file that assign actually read. Its
            status file (assign.py, THE STATUS; removed before the call, unread when that removal
            fails, and read only when its ``exit`` is the call's) says what its unstick did.
            Exit ``LEASE_LOST_STATUS`` (6) ends the driver. All lease-gated verbs now report loss
            by status (#1259), retiring the lease-refusal regex for diagnostics and review logs.
            Exit 0 whose status names ``refused`` blocks is the project's own check (assign.py's THE CHECK
            BEFORE THE SLOT): nothing was assigned, the worker was told why, and the turn is answered.
            A block an earlier call dispatched (assign's ``ASSIGN ALREADY`` line: a driver that died
            before it resumed the worker) is not assigned again, so its text is not in this call's message. Exit 0
            with no message printed means every block was such: the worker is resumed with that
            call's saved message, and where none was saved the turn is attention. Exit 0 with a
            message and such a block beside it has resumed the worker with part of its
            assignments, which is attention at once. Exit 1 with no message whose status names
            ``asleep`` boxes (assign's ``ASSIGN ASLEEP``: nothing asked for them; or the sleeping
            alternates of a block no box took) is THE WAKE's, below, and a wake spends no try. One
            whose status names ``windows`` is THE WINDOW'S WAIT, below, and spends none either. Any
            other exit 1 with no message is tried again each
            ``RETRY`` seconds, ``TRIES`` times, then attention (for example, a full box or a
            failed endpoint map read). The closed list of incurable refusals is
            assign usage (exit 2), and the following cases reported by assign as exit 5:
            - run/window usage
            - rejected revision checks (invalid revision or repository, an absent commit, a
              missing or unreadable-by-this-token ``head-of:`` branch returning 404, or a
              successful GitHub response that does not match the requested commit or name a head)
            - invalid request fields, issue or request id, including an id collision by case
            - a host outside the exact fleet roster, an empty or aliased roster, an endpoint map
              rejected by ``wake-lab.sh`` as inconsistent or incomplete or by the registry for
              conflicting aliases, an invalid correctness slot spec, an anchor
              without the required lab lock configuration, or an outstanding record on a host
              no longer in the roster
            - a reserved id whose assignment or window definition differs, or whose reservation
              was adopted and needs reconciliation
            - a measurement past ``window_attention_seconds`` that would suspend other workers
              (assign.py's THE LONG WINDOW): the note names them, and the coordinator moves them or
              approves it with ``--allow-suspend``, which this driver never passes.
            - declared measurement inputs changed or conflicted with main, or could not be compared
              (assign.py's THE DECLARED INPUTS). The driver never passes ``--allow-drift``.
            - a box the wave's ``box-rules.json`` closes to the request, or that file outside its grammar
              (assign.py's THE BOX RULES).
            - an ordinary request while a halt of scope ``all`` stands, or a triage owner's of another halt.
              The coordinator assigns a run an open PR already owes with ``--owed`` (assign.py's THE
              OWED RUN), which this driver never passes; any other waits for ``resume-launches``.
            The code sources are ``registry.AssignmentInput``, ``execution.endpoint_map``, the revision
            refusals through ``execution.fail(..., refusal_status=...)``, and assign's usage exits.
            Only assign's status classifies these refusals. Exit 1 or 5 with assignments in the
            message has resumed the worker with those, so it is attention at once for the
            unassigned blocks. Do not replay the assigned blocks. Not so an exit 1 whose status names
            ``queued`` blocks (assign.py's THE QUEUE, ludics#1967: full boxes alone kept them back, and the message
            told the worker to send them again; a measurement that holds one back is the same, ludics#2032): the turn is
            answered, unless an earlier call dispatched some of its blocks. Exit 5 with no message is
            attention at once. Its note copies the final line of assign's stderr only when
            framed by ``ASSIGN ACTION REQUIRED ``. Earlier stderr lines, stdout and the worker's
            request text supply no detail to that note.
            Other nonzero exits are also attention (exit 4 can require reconciliation before
            any further assignment); exit 4's line says whether the worker was resumed, which is
            exactly when the status's ``unstick`` is ``landed`` (an UNKNOWN beside an assignment),
            and otherwise names the status's outcome: ``failed`` (``ASSIGN UNSTICK FAILED``) or an
            unreadable status (missing, malformed, another call's, or one left that could not be
            removed first) beside a printed message is not known to have landed, so the worker's state is reconciled before
            any resend; ``message-unwritten`` and the other outcomes ran no unstick.
            Every answer ends with the status's ``tally`` lines, the unstick's own ``BOARD TALLY``
            lines (assign ran it: the answered note, the mixed-``ALREADY`` and partial-assignment
            attention, and an exit 4 beside a message), so a lost count is never silent; an answer
            whose assign ran no unstick carries none. The boundary: only the status file is read
            for these, never assign's stderr, so a step's echoed ``BOARD TALLY WARNING`` adds
            nothing; an answer whose assign printed a message and left no readable status says
            that instead, since its count is then unread.
            THE WINDOW'S WAIT (ludics#1962): when a measurement is all that refused the turn
            (assign.py's THE WINDOW REFUSAL), the turn is asked again each ``RETRY`` seconds, so an
            early conclusion is used and a pending window's mark is renewed, with its tries kept as
            they were, until ``WINDOW_MARGIN`` past the deadline that answer gives; then it is
            attention, naming the measurement. An open window's deadline is read afresh at each
            asking, so a raised one, or the next window's, is waited for in its turn. A pending
            window's counts from its request's first pending answer, kept on the ledger (``pending_since``,
            by request) across restarts, wakes and the retries of any other refusal, and starts again
            only once an answer of this kind says that the request itself was no longer pending. Every
            such answer writes the whole map, an empty one included, before anything else is decided
            on it (``time_windows``), so no wake or attention hides a change.
            The boundary: a measurement with no deadline recorded, and a turn any other cause also
            refused, spend tries; a turn partly assigned is answered as THE QUEUE answers it, and the block its worker
            sends again is this wait's from its own turn on. The clock only
            times a notice to the coordinator: it ends no wait of the registry's and cancels nothing.
  result    each line needs ``request_id``, an absolute ``run`` and a 40-hex ``observed_sha``, and is
            concluded off the run record: ``execution conclude --from-run``, and when that refuses,
            ``--from-bg-run`` (a refused conclusion concludes nothing, so trying both reads is
            safe). The worker is resumed with one ``EXECUTION_CONCLUDED <id> <verdict>`` line per
            result. A line that cannot be read or concluded is attention, and the worker waits.
            Where neither read concludes, the attention's ``why`` carries each one's exit status and
            own refusal (A WHOLE REFUSAL); so a registry's cut-off reply before it is not the reason. It advises on which directory to
            report only when both say the path is no record of theirs (execution.py's NO RUN
            RECORD); any other refusal is of the record, not the path (ludics#2299).
            A RECORD ALREADY CONCLUDED (ludics#2372): the coordinator may have concluded a run before its
            worker's turn ended. With other evidence, the registry refuses the driver's conclusion;
            with the same, it answers with the record and says so (registry.py's ``RETRIED``). One rule
            reads both, on that record or, where neither read concludes, on the request's as the
            registry lists it, never on the refusal's words. This worker's own record, concluded at the answer's ``observed_sha``, gives its
            verdict, the worker gets the same line, and the next result is read. The run directory is not
            compared: the coordinator may have concluded off another form of the same run. An integer
            ``exit`` must agree on whether the run passed (zero, and ``pass``), and ``not-launched``
            never agrees with an answer whose run observed a commit. A record concluded at another commit,
            for another worker or against the answer is attention naming both sides, and one the driver
            could not read is attention saying so beside the answer; neither resumes the worker. A
            driver stopped between two results reads the whole turn again when it starts: what it had
            concluded meets this rule, and the one resume carries every result's line. A run the
            driver itself concludes keeps its run's verdict whatever the answer's ``exit`` says; after
            such a stop that conclusion is one more on record, so a contradiction is then attention.
            One shape is read otherwise: an integer ``exit`` 4 with ``observed_sha`` absent or null
            (THE RECOVERY BOUNDARY below).
  review,   ``wave review ... --kind at-open|confirm`` as a ``bg-run.sh spawn`` under
  confirm   ``logs/drive-runs`` (a review takes minutes, and the driver serves the other workers
            meanwhile); the ledger keeps the run directory, and a later tick reads it with
            ``bg-run.sh wait``. Finished with exit 0, its line names the message file the worker is
            resumed with; ``decision=unreadable`` is attention besides (the worker is resumed, the
            review is the coordinator's to read). Exit 6 marks the round interrupted and stops
            the driver. On restart the same round runs with the same ``--asked``, recovering its saved reply
            if already posted. Every other unsuccessful end is attention. ``--asked`` names when the
            turn ended, by which ``wave review`` tells a new request at a reviewed head, which is a new
            round, from this request taken up again, which replays (wavereview.py, A NEW ROUND). It is
            not read off this ledger, which knows nothing of a review the coordinator made by hand
            (ludics#2406), but off a status line (``dated``), and kept in ``msgs/<turn's name>.asked``
            before the review is started, so every restart names the same time. ``wave turn`` is the
            same. A link to a pull
            request outside the wave's ``repository`` (compared as GitHub does, without case) is
            attention, naming both repositories: ``wave review`` would read the number in the wave's.
  the pair  ``result``, then ``review`` or ``confirm``, each as above, and one message for both: the
            ``EXECUTION_CONCLUDED`` lines, then the review's own message. What a run's verdict is does
            not matter (a ``fail`` is concluded, and its review starts); a step that fails does: the turn
            is attention, the worker waits, and the line names what was concluded and the review that
            was not started, or gave no verdict. By where a driver stops, the ledger's last line of
            the turn, and what the next driver does:
            - before every result is concluded: no line (the turn's ``--asked`` is kept first, and a turn not
              dated yet has nothing concluded). The turn is read again, and A RECORD ALREADY
              CONCLUDED covers the results already done.
            - all concluded: ``concluded``, with the lines the worker is owed and the review's run directory,
              made (``bg-run.sh new``) and recorded before anything starts in it. The review is started
              in that directory (``spawn --in``), which one start alone can claim: where the stopped
              driver had started it, the second start runs nothing, and the first run is the one collected.
              Nothing is concluded again.
            - the review started: ``concluded-reviewing``, with the same fields: collected as a review
              alone. ``concluded-review-interrupted`` after exit 6: a ``concluded`` line with a new directory
              comes next, and the same request (its ``--asked``) runs in it.
            - the answer being sent: ``concluded-relaying``, on record before the unstick, as a peer plan's
              relay is. Whether the worker has it is then unknown: attention, never a second send. A
              newer turn of a Claude worker is answered on its own marker beside that.
            - a step that failed: ``attention``, final.
            These words are this answer's own, so a driver older than it, which would send the
            review's message without the conclusions, reads no open review in them: it reads the turn
            again and hands it up as two markers. While one stands, the turn is an open review to A
            REVIEW OUTRUN and to ``wave deliver``.
  handback  the PR is the row's ``pr``, else the first ``/pull/<n>`` outside the excluded blocks. The message
            is saved as ``handbacks/<task>.md`` and the task closed with ``board close``, which
            verifies the merge on GitHub itself. Without a PR, each exact ``RUN /absolute/path``
            line outside the excluded blocks supplies a repeated ``--run`` to ``board close --no-pr``;
            no such line is attention.
            Trailing whitespace on the line (``str.rstrip()``: Markdown two-space line breaks, tabs,
            ``\r``) is trimmed; internal spaces stay, paths consume the rest of the line with no
            quoting, backslash stripping or prose, and leading whitespace, extra space after
            ``RUN``, bare ``/`` and relative paths are not read. A close that refuses is attention.
            So is a merge that THE CONFIRM does not cover: the coordinator is told, and then the
            row closes (in that order: a closed row is served no more).
  plan      PAIRED PLANNING, below.

PAIRED PLANNING (ludics#1669): steps 1-4 and 6 of issue-wave/references/paired-planning.md's
*Coordinator* section, each the ``peer-plan.sh`` verb the coordinator would run, and every answer a
routine one (the relay's first word, ``PEER_PLAN`` or ``PEER_CRITIQUE``, is tally.py's; unstick
counts it). The board row's ``planning`` (``paired`` or ``paired+critique``) and ``plan_dir``, as
prep wrote them, pair the task; peer-plan's own records in the plan directory (``plan-run``,
``critique-run``, ``peer-plan.md``, ``critique.md``) say what ran, so a planner the coordinator
started by hand pairs too. Read: those, bg-run verdicts, and a refusal's first line. Not read: the
plans' text (relayed verbatim), a transcript (the turn's saved final message is the plan's source).
  launch    a paired launch (A PAIRED LAUNCH, below): once ``wave launch`` exits 0, the row is
            read again (a task prepared this tick is in no earlier read) and ``peer-plan.sh start
            <plan_dir> --issue <issue or source> --checkout <the wave's checkout> --base <the launched
            base> --wave-file <wave.json> --task <task>`` runs, before the launch's ``answered`` line.
            A driver stopped between the launch and the start leaves no planner, and nothing tells
            of it until the worker's PLAN_READY, which is then unpaired (no ``plan-run``). The
            planner reads the issue here, once: decision comments are posted before the entry is
            queued (issue-wave SKILL.md's queued CLI task). A start that does not answer with its run
            is one attention line with the hand recipe; the launch stays answered.
  first     a turn's PLAN_READY with no earlier ``plan`` line of stage ``first`` for its worker and
            session: ``save-plan <plan_dir> --from-file <the saved message>`` (a whole replace, so
            a re-read saves again), then a non-final ``planning`` line keeping ``plan-run``'s run
            and the time read. THE STAGE advances only on a plan the driver saved: a refusal, a
            missing ``plan-run``, or a ``claude-plan.from`` naming another source than this turn's
            message (a first plan saved by hand, which this turn may not overwrite) records
            ``<stage>-held``, so the worker's next PLAN_READY is read as the same stage. An envelope
            with any marker or coordinator handoff outside it (``PLAN_ESCALATION``, a review request)
            is no plan turn: attention.
  second    ``paired+critique`` only, with stage ``first`` on record and no ``reconciled``:
            ``save-plan ... --reconciled`` and ``critique <plan_dir> --plan
            <plan_dir>/reconciled-plan.md --wave-file <wave.json>``, then a non-final
            ``critiquing`` line; a ``critique-run`` already recorded (a driver stopped after
            starting it) is adopted, never started twice.
  collect   ``bg-run.sh wait <run> --within 1``, each tick: RUNNING or STARTING waits (THE PEER
            DEADLINE, below, ends a wait at ``PLAN_WAIT``, 30 minutes). ``rc=0`` with readable, nonblank output
            relays it: ``PEER_PLAN`` or ``PEER_CRITIQUE``, a blank line, the file read once with its
            line endings kept (a CLI worker may be on another box, so never a path; one that does
            not read is attention), through ``unstick`` under ``--expect-session``,
            ``--expect-resumes`` and, for a Claude worker, ``--expect-results`` of the tick's
            reading (a replacement, or a turn begun since, refuses it: attention), after a non-final
            ``relaying`` line: a turn re-read on it is attention, never a second relay. At the last stage
            (THE LAST STAGE, below) ``peer-plan.sh clean``
            runs first: nothing reads the worktree after the last run, and clean is idempotent, so
            no stop between the two loses it; a clean that refuses is told, and the relay goes on.
The coordinator's, as attention, the worker left waiting: ``PLAN_ESCALATION`` (THE MARKERS); a
PLAN_READY the driver cannot pair (a row with no paired planning, no ``plan-run``, one more plan
than the mode takes); a ``save-plan`` or ``critique`` refusal; and a planner or critic that ended
otherwise than ``rc=0`` with its output, or ran past the wait. For the last, the step's
``PEER_PLAN_UNAVAILABLE``/``PEER_CRITIQUE_UNAVAILABLE`` message, with the run's log tail, is left
ready in ``msgs/`` and named. Only a live row in this round's board and a settled returned turn
matching the recorded worker, session, counter and turn get a resume command, with the same guards
as a relay. The guards check subsequent session and counter changes, not later board edits.
An unavailable message or undeliverable output at the last stage comes with the step 6 clean
even without a resume command. A ``paired+critique`` second plan after a first that went to
attention (the coordinator answered it by hand) is critiqued all the same: ``critique`` reads the
planning run's verdict itself. A Claude worker that begins a turn of its own while its relay
waits is A REVIEW OUTRUN's: the planning and critiquing lines are open runs as a review is.
The mode is the one the run's ledger line recorded at the first PLAN_READY, here as in THE LAST STAGE, so a
board edit of ``planning`` after it changes neither what plan is expected next nor the clean (ludics#2032).
THE LAST STAGE has one answer (``last_stage``), for the clean before a relay and for the clean a notice
names: the critique is the last, and the first plan is in ``paired``, by the mode the run's ledger line
recorded at its PLAN_READY, so a board edit of the mode after that changes neither. A line with no mode
(written before the driver recorded it) takes the board row's, while the row names the same plan
directory. Otherwise the answer is unknown: nothing is removed, and the coordinator is told to clean if
this was ``paired``.
THE PEER DEADLINE: the sweep reports, the turn only relays. Once a round, before any worker's
turn (``wave turn``'s round: its task's runs alone), every peer run in the ledger whose turn's last
``plan`` line is ``planning`` or ``critiquing`` (any task, worker, session or turn, its worker
served or not: replaced under its name or another, or its row dropped) is read once
(``bg-run.sh wait --within 1``). Still running past ``PLAN_WAIT`` after its PLAN_READY (RUNNING or
STARTING: paired-planning.md step 3's "still running 30 minutes after PLAN_READY"): the coordinator
is told FIRST (the task, the run and the ``bg-run.sh stop`` command), then a non-final ``expired``
line is written, then a best-effort stop whose answer is not read; a driver stopped anywhere in
between has left the coordinator holding the run, and a turn read on ``expired`` is attention,
never a relay. Ended other than ``rc=0`` with its output: the step's UNAVAILABLE attention on the
run's recorded turn, once (the final line closes that turn, so its own read never reports it
again). A valid output whose worker is gone, replaced or retired, or whose turn can no longer
collect it, goes to the coordinator by path in a final plan attention line. A busy worker or
unreadable status alone leaves the relay pending. The receiver probe times out after 15 seconds
so a hung box cannot block the sweep indefinitely. A REVIEW OUTRUN can still collect a valid output,
but the later turn gets no manual command for an earlier failure. BOUNDARY: the deadline is decided when a
round reads it: a run still running then is expired even if it would finish a moment later.
A first plan already in the plan directory whose ``claude-plan.from`` does not name this turn's
message (saved by hand, by an earlier driver, or a save cut before its record) is never
overwritten: attention, the stage held.
A Gemini CLI worker's plans are paired like any other's (#1754): agy's step selection
(farside.LOG_LAST_RESULT) keeps the whole response when an earlier step holds a handoff line
(handoff.HANDOFF_LINE, #1735, #1760), so a ``PLAN_ESCALATION`` beside the plan reaches THE MARKERS,
which make the turn the coordinator's.

A PLAN GATE (ludics#2040). A row with ``plan_gate=waiting`` is a plan-first worker's that has no GO yet
(``wave prep --plan-gate``; SKILL.md, *Wave mode*). The driver launches, answers and closes nothing for
it beyond what it does for any row, its peer planner's relays included, and never sends
``GO_IMPLEMENT``: GO also approves the plan, which no rule here can judge. Its turn that waits for GO
is a ``plan`` turn of a row with no paired planning, or, for any planning, one whose only handoff line
is ``PENDING PLAN_RECONCILED <url>`` (or ``PLAN_RECONCILED <url>``, as briefs had it first): attention,
once, as any such turn is, naming the wait. The wait itself is read each round off that turn's saved
final message, never off a field of the ledger's, so a turn an older driver handed up counts too. Then, once a full round finds launches not halted and THE GATE open, one
more attention line says that the worker waits, with the steps of a GO. It is told only while the
row still says ``waiting`` and the worker is still at that turn, with no message on its way to it. ONCE a
turn: the attention record carries the wait's identity (``plan_gate``) and is looked for there, so a
restart repeats nothing; a plan sent back and returned is a new turn. The gate is the queue's read, one
a round for both, with its notices and its backoff, and is not read once every wait is told. A task
prepared for another repository or base branch than this driver's wave file names (edited since) has a
gate the driver does not read: the line says that at once instead, and names the task's own.
BOUNDARY: the gate alone is read. Whether the task's prerequisites merged, or the gate closed again
after the line, is the coordinator's to check, whose own ``gate`` call gives GO its SHA. ``wave turn``
does not look, nor does a driver whose wave file names no ``vars.MAIN``. A driver older than this
hands up such a turn as plain attention and tells nothing when the gate opens. ``PENDING`` is there for
it: without a token it knows, it asks a Gemini worker to send its message again.

THE WAKE (ludics#1475; assign.py's THE WAKE ROUTINE, which ``execution assign --wake`` runs too). A box
assign found asleep is woken once a turn. Its target must be one word
of exactly one row of this checkout's endpoint map (``wake-lab.sh endpoint-map``), plain, never
``all``, and FLEET_BOXES must name one entry per physical box by that map (assign.py's ``roster_split``:
two names would wake one box twice): anything else is attention, nothing sent, so no roster name can
widen a wake to the lab.
Then assign.py's ``lease_held`` must confirm this session's lease. Only ``LEASE_LOST_STATUS`` stops
the driver. Any other nonzero exit, including an unread lease, leaves the wake for a retry.
With the lease confirmed, a non-final ledger line ``waking`` naming the box is written FIRST
(the intent: a driver killed before its spawn counts the box woken all the same, so no restart wakes
it twice). ``wake-lab.sh --wait --wsl <box>`` then runs on FLEET_LAB_HOST from its served checkout
(the prelude's SKILLS_REPO, FLEET_SKILLS_REPO there), through the transport (a local bash, or ssh),
under WAKE_LAB_ANCHOR=<the anchor's fleet name> (``local`` is the coordinator's FLEET_LOCAL_BOX, and a
coordinator with none is attention, nothing sent: wake-lab reads ``local`` as the woken box itself
and skips its anchor wait), as a ``bg-run.sh spawn`` under ``logs/drive-runs``,
and a second ``waking`` line keeps its directory. A later tick reads it with ``bg-run.sh wait`` (the
boot wait never holds a tick): rc 0 is a ``retry`` line due at once, assign asked again, which probes
the box itself -- the wake's word admits nothing; rc 3 (wake-lab's NEEDS A PERSON: the box has no
waking NIC, as tuf) is attention naming a person; any other end is attention naming its log. A box
asleep again after its wake, in the same turn, is attention. Assign holds its whole call while any
box sleeps (assign.py's THE HELD CALL), so a turn is assigned whole, once. Only exit statuses are
read: assign's status file and the wake's rc, never their lines.
AN ALTERNATE'S WAKE (ludics#1743): a status marked ``alternates`` says no host held the call, and its
``asleep`` is the sleeping alternates of a block no awake box took (assign.py, THE PLACEMENT and THE
STATUS). They are woken one at a time, in its order, each once a turn by the routine above, until a
box takes the block. The turn waits on no one of them, so a wake that does not bring one up is no
attention but a ``retry`` line due at once, spending no try; one the routine refuses is passed over.
With none left to wake, the refusal is a full fleet's, retried and then handed up as above, its line
naming those boxes. THE WAKE HISTORY is the boundary of both rules, read off the turn's ledger lines
in one place (``Driver.wakes``):
  - a woken alternate is usable in the turn only once its wake is recorded as succeeded (a ``woke``
    line, written on rc 0 alone). Any other end, NEEDS A PERSON included, a spawn that failed or
    whose answer was lost, and an intent with no outcome recorded all count as failed: the box is
    passed over for the turn (``assign --skip``) whatever its ssh says, and never woken again in it.
    Missing a usable box costs one wait; using an unready one costs a run.
  - boxes are compared by the registry's ``box_key`` over this checkout's endpoint map, never by name,
    so a turn read again under a roster that names the box otherwise finds the same box. The driver
    reads the map at most once in a tick's answer to the turn, and that one answer serves the
    history, the ``--skip`` words and the wake. An empty, absent, malformed or unreadable map is no
    answer: with a wake on record for the turn, that tick calls no assign and wakes nothing, and
    takes the ordinary retry, so a map a later tick may read makes no turn final.
Not covered: a map that reads and is wrong, or that changes within one tick. The one read is the
driver's: assign and its steps read the map themselves, each for the box it is about to use. With no
wake on record the history asks nothing of the map.
THE RECOVERY BOUNDARY: this covers a leg not yet dispatched, and one dispatched to a box that then did
not answer (ludics#1530). Its result line, ``"exit":4`` with ``observed_sha`` absent or null, is
concluded by ``execution conclude --unreached-leg <run> --request <id> --box <the worker's agent
host>`` (execution.py's THE UNREACHED LEG: the leg's receipt that it sent nothing that runs, and THE
RELEASE's registry check that no leg of the request was ever released, again under the lock at
commit), and the worker is resumed with ``EXECUTION_CONCLUDED <id> not-launched`` and a line telling
it to request again under a new id if it still needs the run -- only when the answer names that id
and ``not-launched``. Any other answer is attention, quoting its last line: whether that leg's far
side started is the coordinator's to find out and conclude. A result with an observed_sha, a string
exit or another status still takes the ordinary record readers. For a finished bg-run at rc 4,
``--from-bg-run`` now needs an immediate slot refusal, a runner sentinel or proof the slot command
ended (execution.py's EXIT 4). Otherwise its refusal sends the result to attention even with a SHA.

THE CONFIRM, read off ``wave review``'s records of the PR that were posted (a record with no
comment, a dry run's, is no review), the rounds ``--again`` set aside included (``<stem>.r<n>.json``:
their comments stay on the PR), and evaluated through ``prreview/checkpoint.py``'s ``hold_of``
policy against the merged head (``gh pr view --json headRefOid``):
  - for an ordinary task: when the newest at-open review blocks (``confirm`` or ``unreadable``), a
    merge is covered only when the newest confirm made after that review is ``cleared``, at the
    merged head;
  - for a measurement-accepted task (``acceptance=measurement`` on the board row, in the prep
    manifest, or in any posted review record; ludics#1412): ``hold_of(..., require_measurement=True)``
    requires exact 40-hex measurement clearance on the merged head, flagging zero posted
    checkpoints, a blocking or non-measurement checkpoint, a head that moved past the last clearing
    ``at-open`` or ``confirm``, or an unreadable head from GitHub.

ATTENTION is a line appended to ``<wave dir>/logs/attention.jsonl`` and printed as ``DRIVE ATTENTION
<task> turn <n>[ session=<sid>]: <why> (<file>)``, the session when the worker has one (what ``wave
deliver --session`` takes; ludics#1452), written before the turn is made final in the ledger: a driver
killed between the two tells the coordinator again on its restart (the turn is read again), and
never leaves a final turn nobody was told of. The driver goes on serving the other workers; ``wave heartbeat``
prints the new attention lines and returns early when one arrives, so it stays the coordinator's
one wake source. An attention turn is final: the coordinator answers it by hand, and the worker's
next turn is a new turn.

A STALL (ludics#1668): a worker RUNNING in one tool call ends no turn, so nothing above would ever
tell of it (wave-20261207-invargent: seven hours in one unbounded run, found by luck). Each tick's
``status`` line of a RUNNING worker is read further, a fail-closed allowlist: the stream's event
count and quiet seconds (``stream: <n> events, <s>s quiet, last=<event>``), the worktree's head hash,
dirty count and branch (``| head=<hex> <age> dirty=<n> branch=<b> |``, the age dropped: it moves
while the head stands still). A line
whose stream or worktree reading does not read (``? events``, ``?s quiet``, ``head=?``, ``dirty=?``,
a cwd that is no repository), or with no readable turn count, is not judged and moves no clock. Its
MARK is the session, the turn count, the event count, the head, the dirty count and the branch; the
clock is the ``quiet worker`` cause's (wave.py, ``clock_step``), kept in ``logs/drive.stall`` in
that cause's file format, keyed by task and worker, so a restarted driver or a ``--once`` run keeps
it. A worker read in a returned or gone state drops it; a status that did not read (no state this
driver names) keeps it; a task this driver no longer serves is pruned. The worker is told, ONCE,
when its mark has stood across this driver's reads for ``cli_stall_seconds`` (the wave file; at
least 900, default 3600) AND the far side's own quiet is at least that: a ``DRIVE ATTENTION`` line
through ``tell`` alone, with no ledger line, so the turn stays the driver's to answer when it
returns. Only a moved mark (an event, a commit, a dirty change, a new turn or session) re-arms it.
STALL ONCE: the attention record carries the stall's identity (``stall``: the key, the interval's
``since`` and the mark), and before telling, the driver looks for it there, so one stopped between
the line and the saved clock does not tell it again on its restart; a mark that moved and came back
(a scratch file made and removed) starts a new interval, a new ``since``, and is told anew. Its
boundary: a driver stopped in that window whose successor then restarts the interval without
movement (an explained wait begun and ended, a wall clock run back) may tell the unchanged stall
once more -- one duplicate line, never a silence.

A LONG WINDOW (ludics#1715). A measurement window suspends its box's workers until it concludes, and
the registry's ``EXECUTION WINDOW ... suspended ...`` line reaches only whoever opened it: a 5 h one
stopped four workers, and the stall clock, held off by design while a window explains a wait, said
nothing either. So each full round ends by reading the round's listing (the one EXPLAINED WAITS read,
one a round, read again after an assignment, a conclusion, a close or a launch of the driver's own) for open windows, whoever opened them, whose recorded ``deadline`` is past
``window_attention_seconds`` (the wave file) or absent. One that suspends workers is an attention line,
``DRIVE ATTENTION <box> window: <its facts>, suspends <worker> of <wave> (<reservation>), ...``, which
ends the heartbeat's sleep as every attention record does. Who is suspended is registry.py's
``displaced_workers``, so never the measuring worker. A wave is told of its own workers; the wave the
window belongs to, which can defer it, is told of every wave's. ONCE: the record carries the window's
id and the reservations named, and before telling, the driver looks for them there, so a restart
repeats nothing, and a worker launched into an open window is named alone. The boundary: the stored
``deadline`` is judged, so a raise past the bound (a hold's, a leg's) is told when it is recorded and a
pending window's start allowance never counts; a shorter window gets no length warning. It answers no
turn, resumes nobody and moves no stall clock. A registry that does not answer tells nothing, and the
next round asks again; a window opened and concluded between two reads is never seen; a wave with no
driver running has no such line, and ``wave turn`` does not look.

A LEG THAT ENDED (ludics#1637). On the same snapshot, the owning wave gets one line per reported
leg attempt still awaiting conclusion after ten minutes, enough time for the worker to hand back
its result. The anchor measures that age (registry.py's THE LEG'S END). Even a short window over
only a coordinator loop can strand it. Name all suspended reservations but keep this warning
independent of the long window's per-reservation reminders. It proves only that the leg reported
exit. No status, an older leg, a lost report or a plain hold gives no such signal. A later release
or hold may have overtaken the snapshot. Only the normal result path concludes the window.

EXPLAINED WAITS hold the clock off, as a native run in flight does, and neither they nor a wall
clock that ran back re-arm a stall already told. They are the registry's alone: in one bounded
``execution list --active --compact`` a round (``listing`` with ``REGISTRY_WAIT``, its timeout an
unread registry), a record naming exactly this wave and this worker that a window holds
``suspended``, or one whose listing projects a ``deadline_left`` above 0 (an open request with a
deadline; at 0 it explains nothing more). So a worker blocked on its own measurement, on any box, is
explained until the deadline ``execution assign`` recorded (assign.py's THE MEASUREMENT'S DEADLINE),
raised by its hold's or leg's own (registry.py's THE HOLD'S DEADLINE, ludics#1755), and its clock
starts afresh after it. That window also suspends the worker's own standing reservation on its box,
which explains nothing: it stays suspended until the conclusion, past the deadline. Only a record
some other worker's window suspends is an explained wait. It is read for a worker otherwise due, and on every read
after an explained wait, so a registry wait is read each poll while it lasts. A standing
reservation, which a worker holds its whole life, explains nothing. The first read after an
explained wait that finds none starts the interval afresh, a driver restarted across the wait
included. A registry that does not answer suppresses nothing: the line says the window and deadline
exemptions went unchecked. A batch waiting for a slot explains nothing either. Not read: the
transcript, a leg's far side, run directories. The dirty count counts paths, not bytes: a call
rewriting one already-dirty file reads as still.

THE OWN HOLD (ludics#1745). A worker due at the bound, with no registry wait, has its box's slots
read (``status --slots``: ``execution slot --holders`` there, stalltree.py's THE SLOTS). A held slot
whose record THE CONFIRMATION (holders.py) gives ``confirmed`` and whose ``own_checkout`` -- the
``--own-checkout`` its taker wrote, resolved as a launch resolves the row's ``worktree`` -- is that
``worktree`` (``same_checkout``) explains the quiet
while its ``--deadline`` has time left, or, with none, while it has held the slot less than
``cli_stall_seconds``. It is read again each poll while it explains, and it never restarts the
interval or marks it told: once it lapses, the next poll tells. Attribution is that written record
alone -- no open file, lock table or inode is matched against the worker (#1713's three rounds).
Nothing else is a hold of the worker's: another checkout's, an unconfirmed or unknown record, a
record with no ``own_checkout`` (a fleet-worker older than #1745, a batch with no flag), slots that
did not read (said in the line).

THE DECIDING READ: the slots are read as ``status --slots --tree``, which prints, after the
listing, the worker's tree and status again, and that newer reading decides. A worker it shows
returned or gone drops its clock; a MARK that moved since the poll's read starts the clock again
from it (a scratch file made between the two reads, removed by the next poll, is two moves, never
a told stall); a reading that does not show it running, or whose MARK does not read (``dirty=?``,
``head=?``, ``results=?``, as the poll's own read is judged), tells nothing this poll; and its quiet, the
smaller of the two (a stream write that left the event count as it was), must still reach the
bound. A busy child is judged in that later tree: one that ended in between, with the slot that
held it, is not credited outside any slot. A later tree that did not read falls back to the
poll's, toward the line.

THE CPU-BOUND CHILD (ludics#1745). Every read is ``status --tree``: the worker's tree, its CLI
processes (``live_pat``) and their strict descendants, with each one's cumulative CPU time
(stalltree.py's THE TREE), sampled into ``logs/drive.busy`` (THE BUSY STEP: a process busy at
``BUSY_SHARE`` of a CPU over each interval between two of this driver's reads keeps a streak). A
worker whose mark and far-side quiet have stood for ``cli_cpu_stall_seconds`` (the wave file; at
least 900, default 900) with a child whose streak is that long is due then, not at the hour: the
registry is read as above, then the slots, and a child with a confirmed holder's pid in its
ancestor chain (any checkout) runs in a slot and is not counted. A child left is told in the same
line, the same STALL ONCE identity, the clock marked told: the hour adds no second line. Unread
slots rule no child out (said). A process that left the tree (setsid, nohup, a detached bg-run), one
living within a poll, a busy child while the stream moves, and any other box are not read: a
runaway there waits for the hour, or for no line. Telling is all it does; nothing is killed.

THE BOUNDARY, failing toward the line: a worker quiet past the bound inside one long call -- a slot
wait, a batch not its checkout's confirmed hold, a hold past its deadline or its bound, a
correctness leg on another box with or without ``--deadline`` -- is told. That costs one attention line. The default
(an hour: wave.py's ``CLI_STALL``) covers a 30-minute slot queue (``execution slot --wait 1800``)
plus an ordinary batch of about 20 minutes; a window wait before the queue is the registry's, and an
approved longer run passes the hour inside its own hold. An exemption that outlived its bound, or
credited the worker with another's slot, would hide the stall this exists for.

THE QUEUE, ``<wave dir>/queue.json``, is the launches the coordinator decided and left to the driver:

    {"capacity": {"<box>": <n>, ...},
     "tasks": [{"task", "profile"[, "host" | "hosts": [<box>, ...]][, "legs": [<box>, ...]][, "mode"][, "after": [<task>, ...]]
                [, "issue" | "source"][, "tier"][, "acceptance"][, "reassignment_reason"][, "stage"]
                [, "inputs": [<pattern>, ...]][, "evidence": [<name>, ...]][, "triage"[, "triage_boxes": [<box>, ...]]]}, ...]}

Optional ``inputs`` (registry.inputs_problem) apply to every assigned measurement, independent of
acceptance. Forward each with ``--input`` or name it in a manual cue. A pending prep must agree
with the queue, since its assign base was fixed at prep. Optional ``evidence`` (waveprep.py's THE
EVIDENCE) goes the same way, as ``--evidence``.

A fail-closed allowlist, read each tick (the coordinator may add tasks while the driver runs): any
other key at the top (named), an entry without one it must have, a task named twice, a profile that is no profile of the wave file, a ``capacity`` that is no
whole number of at least 0 (A DRAINED BOX, below), a ``host`` that is no box name, a ``hosts`` that is no
nonempty list of distinct box names or stands beside a ``host``, a ``legs`` element that is no box name
(ludics#1941: prep splits its ``--legs`` on commas, so ``"a,b"`` was two legs there and none to the
placement, which could choose either as the worker's box), is named twice or is no key of the wave file's
``legs`` (ludics#2032; the file as it stands now, not the driver's copy: prep reads it afresh for its
legs, so one added while the driver runs counts), a box a CLI entry not yet launched
may launch on with no ``capacity`` (the box a prepared one's pending row names, alone; else each box it
may be placed on), an entry not yet prepared with no box at all (THE PLACEMENT AT LAUNCH,
below; A BOX ADDED SINCE there), a ``tier`` that is no tier of ``wave prep --tier`` (waveprep.py's THE TIER),
an ``acceptance`` that is no value of ``wave prep --acceptance`` (or ``measurement`` when the wave
file names no reviewer for the task's worker kind),
a ``reassignment_reason`` that is no nonblank single line of printable text, a ``stage`` that is no
``wave prep --stage`` (waveprep.py's THE STAGE: one stage of an issue several tasks share), a
``triage`` that is no nonblank single line of printable text, a ``triage_boxes`` that is no nonempty
list of distinct box names or stands without a ``triage``, an
``after`` that is no task id, or one that names the task itself or a task
queued LATER (the file's order is the launch order, so no two queued tasks can wait on each other)
refuses the whole file, said once as ``DRIVE QUEUE REFUSED`` and launching nothing until it reads.
Said once, it is also an attention record, task ``queue.json`` (the turn ``launch``), so the
heartbeat's sleep ends on it: a refused file holds every queued launch, and a record nobody wakes
for was read only at the next full tick (wave-20261115-ludics: ten minutes). It is no ledger line
and makes nothing final; a corrected file is read on the next tick, and a different refusal is
told again. Like the gate's, its "once" is this process's (#1130's fourth item).
A HELD ENTRY (ludics#2179) has a key its kind of entry does not take. A key there can only be a
condition on that entry's task, so it holds that task and no other: it is not prepared, launched or
cued, a task ``after`` it waits for its row as for any other's, and the rest of the queue goes on. The
coordinator is told once per set of keys (non-final, in memory), and the corrected entry is served on
the next tick. Of a held entry only the task id is read: a key this driver does not know may change what
the others mean. BOUNDARY: every other fault of an entry still refuses the whole file. An entry already
launched or cued is past its conditions, so its keys are not told.
A TAKEN NAME (ludics#2312). ``wave prep`` names an issue task's worker by the issue (and ``stage``) and
refuses a name another task's row has, so two entries that give one ``issue`` and no ``stage`` cannot
both launch: rows of a tracker queued with its number as ``issue`` in place of ``source``, say. Told
only by that prep, the first of them was already running as the task that closes the tracker. So of
the CLI entries with no row yet, one whose name is a row's is held, and so is each that shares its name
with another of them, but for the ``t<N>`` task of issue N itself, which is the issue's by its id.
Held is as above: that task alone, told once per reason (non-final, in memory), served on the next
tick once corrected. A softer sign holds nothing: an ``issue`` whose number is not in the task's id,
with no ``stage``, is told once and launched. BOUNDARY: names alone, from this file and the board's rows
of the tick, with no read of GitHub: one entry that gives a tracker's number as ``issue`` under an id
that has the number in it is told by nothing. A native or triage entry is prepared by the coordinator,
with flags the entry does not have, so it is neither held nor compared. Nor is an entry one of whose own
``after`` tasks ended without a merge: it can never come due, and its name is free. The names are built
with the wave file's ``worker_prefix`` as the file stands, as prep builds them.
AN UNRESOLVED ENTRY (ludics#2334) is one of the same entries that waveprep's ``resolve_subject`` refuses:
an ``issue`` or ``source`` that is not digits, or neither under an id that is no ``t<N>``.
No prep of it can succeed, so it is held and told as A TAKEN NAME is, with that refusal, before it is due.
A CLI entry whose task is already prepared (a prep manifest) with ``--plan-gate`` (waveprep.py's THE
PLAN GATE) is final attention: no entry says it, so a stale re-prep would drop it, and it stays the
coordinator's to launch, un-prepared or not. One prepared with other ``inputs``, ``evidence``,
``acceptance`` or ``stage`` than the entry names is told once per difference
(in memory, as the missing prerequisites are) and is not launched while it differs: the prepared
worker, branch and records are what a launch would use. An entry corrected to what was prepared
launches on the next tick; changing the preparation itself takes ``wave unprep`` first.
So does a wave file with no ``vars.MAIN``, the branch a queued task is prepared at. An ``after``
task that is not queued needs no row yet: it may be a native task the coordinator has still to
launch. With no file the driver launches nothing.
A DRAINED BOX (ludics#1753) is one whose ``capacity`` is 0: no queued task is prepared or launched on
it, and the workers it already has run on. An entry (no triage entry) every box of which is drained
-- the ``host`` it names, or its possible placements including any legal alternatives to its
pending row (A MOVE below) -- whose ``after`` tasks
have all landed is refused with one non-final attention line, whatever the halt and THE GATE say, and
the scan goes on past it before it reads the entry's prepared record: a record the entry disagrees
with is told, and the task launched, as for any entry once the capacity is raised. The line is said
once per entry and boxes while they stay drained (in memory: a restarted driver says it again). An
entry already launched (a row past ``pending``, or a last launch line that is final, ``cued`` or
``launching``) needs no capacity for its boxes, so a finished task pins no key.
For each drained box in a due entry's ``legs`` or ``triage_boxes`` the driver warns once per task and
box while drained, in memory (ludics#1838). A leg may run much later, so the warning holds nothing.
Only an explicit zero under that name in queue.json counts. A leg or triage box alone needs no
capacity. This reads the queue, not earlier preparations or aliases. Only this driver's launches
are held. A launch by hand, a resume or a leg on the box is outside that boundary.
A NATIVE ENTRY is one whose worker is not a CLI worker: it names a profile whose ``transport`` is not
``cli``, or it names no profile and the wave file's own ``transport`` is not ``cli`` (a wave whose
native workers are its default worker has no native profile to name). It takes ``task`` and
optionally ``profile``, ``after``, ``tier``, ``acceptance``, ``stage``, ``inputs``, ``evidence``, ``triage`` and ``triage_boxes``, and no other key: the
driver prepares nothing for it, so
prep's flags are the coordinator's (its cue names ``--tier``, ``--acceptance`` and ``--stage`` as the entry has them). The driver never refreshes, prepares, un-prepares or launches
it and counts it against no capacity; when it is due (as below, but for the capacity, the backoff
and the prepared record: no row or a ``pending`` one, every ``after`` row landed, not halted, THE
GATE open) it CUES it: one attention line, ``<task> is due: launch it``, then a ledger line
``cued`` (told first and recorded after, as ``attention`` does). A task with a ``cued`` line is
never cued again, so a restarted driver does not repeat it; ``cued`` is no final status, so no
reader takes it for a launch decision, and it holds no slot. A cue starts nothing: the scan
goes on past it. A native row past ``pending`` (the coordinator
launched it, cue or no cue) is not cued; a CLI task ``after`` a native entry waits on its row.
After the workers' turns, each tick starts every CLI task that is due, in file order (THE FILL,
below; THE GATE and the halt are read once a tick, for the cues and the starts alike):
  due       no row yet, or a ``pending`` row (prepared, its launch refused so far); every ``after``
            task's row ``merged`` or ``done``; a box with a free place for it (THE PLACEMENT AT
            LAUNCH, below: for an entry that names its ``host``, fewer CLI rows of this wave holding
            a slot there than the host's capacity); no final ``launch`` line in the ledger; launches
            not halted (``halted``,
            read once a tick: a halt is waited out, silently, and the scan goes on past an entry
            it holds, to A TRIAGE ENTRY's cue); THE GATE open
  started   with no row, ``refresh <agent host>`` (THE REFRESH), then ``wave prep <task> --base
            <origin/MAIN, fetched now> --profile ... [--host] [--legs] [--mode] [--issue|--source]
            [--tier] [--reassignment-reason]``
            (a dependent starts from the base its prerequisite merged into), then ``wave launch``
            Prep's split NOTE is passed through on stderr, with no change to the launch decision.
            Stale re-prep carries the manifest's approval across a restart by recording it in the ledger before unprep.
            It checks the wave, issue or source, effective profile, host and reason against the pending row and queue.
            Unprep compares the approved board fields when removing the row. Prep rechecks its resolved configuration.
THE FILL (ludics#1853). A tick's launch pass starts each due task in turn, where it used to start
one: at one launch a tick wave-20261216-ocannl paid about 95 s a launch, each merge closed THE GATE
for some six minutes, and its running workers fell from 18-20 to 12 while 15 tasks were due. Each
start is still one task's own ``wave launch``, with its own ``launching`` hold, launch id, status
file, retry and un-prepare. A place a start took counts for the rest of the pass: a launch answered,
one that ended holding its slot (A SLOT HELD), and a stale task un-prepared, which keeps its place
in the file's order for the tick that prepares it again. So does a stale task whose un-prepare
could not read its box alone (ludics#1940): it waits there for the next tick, no ledger line
written, and the pass goes on. The coordinator is told once per task and box (ludics#2032; non-final,
in memory: a restarted driver says it again), until an un-prepare of the task reads the box (which an
exit 4 says on a line of its own, waveunprep.py) or the task is no longer stale. THE PROBE's answer does not clear it: a box can answer that and still not
give this read, and the line would then repeat every tick.
For the rest of the pass nothing is placed on that box unprobed (an
entry that names it as its ``host``, or any entry when it is the agent host: THE PROBE), since a
launch there would end ``UNKNOWN``, final. The pass ends:
  - at a halt that did not answer, a closed gate or an unreachable anchor, as before;
  - before any start past the first, at a halt: ``halted`` is read again there, since prep and
    un-prepare refuse under one, and a refused prep is final. A halt raised inside one start is
    that start's, as it was the one launch's;
  - after a start that wrote no ledger line (a remote, an anchor or a prep that did not answer; a
    wave file prep found changed), or whose last line is none of ``answered``, ``attention`` and
    ``unprepared``: a ``retry`` above all, the launch's own gates refusing, which a base that
    turned red does to every task after it;
  - before a start, once the pass has run ``FILL`` (300) seconds since its first start began,
    THE PROBE's reads included: the returned turns are answered first, and the next tick goes on.
    At about a minute a start, a pass delays every answer by five minutes at most.
BOUNDARY: the bound is read before a start and never inside one, so a pass runs past it by one
slow start, its probes (30 s a box that does not answer, FLEET_REFRESH_TIMEOUT) and its launch. NOT ``wave launch``'s batch form (wavelaunch.py, THE BATCH), which reads one gate and
one preflight a box for all its tasks: its refusals are the batch's (a held task lock, a rival PR
or one box's preflight refuses every task), where each task's own retry, un-prepare and hold keep
them apart here, and a batch prepared at one tip is stale whole when the tip moves before its gate
read.
THE PLACEMENT AT LAUNCH (ludics#1853). The box of a queued CLI task is chosen when the task is
started, from the places free then. wave-20261216-ocannl copied each task's home box from the
plan: by the time a task was due its box was full while another stood empty, and a batch launched
by hand past the capacities put 8 workers on a box of 4.
  THE BOXES   of an entry: its ``host``, one box; else its ``hosts``, in their order; else every
              OPEN box of ``capacity``, in the file's order. A ``hosts`` box the wave file cannot
              host a worker on refuses the queue. A box is open when the wave file can
              host a worker there (its ``agent_host``, or a key of its ``hosts``); THE CPU PLACES
              say how many such entries it takes. A box the entry's ``legs`` name is never one of a
              ``hosts`` or open list: prep refuses a leg on the worker's own host.
  THE CPU PLACES (ludics#2401) of an open box: how many tasks whose entry names no box it takes at
              once, beside its ``capacity`` and never past it. Where the site gives the box fewer GPU
              tokens than correctness slots (FLEET_BOX_GPU_TOKENS and FLEET_BOX_CORRECTNESS_SLOTS,
              config.py) and its CPU batches may not take the tokens (FLEET_BOX_CPU_ON_TOKENS), they
              are the slots an ordinary ``--cpu`` batch may take (slot.py's ``slot_order``): those
              past the tokens, less a ``--short`` lane there and less the slot a loop's reservation
              holds on the box, by the registry read its placement goes by (WINDOWS; unread: none). More such tasks would queue their
              batches behind each other (wave-20261216-ocannl's rog-nv-linux: eight moved by hand).
              With three slots and one token that is one. On every other box the capacity alone
              bounds. A spec that does not read refuses the queue.
              COUNTED: the wave's CLI tasks on the box, a prepared one included, and A SLOT HELD's
              launches, whose entry names neither ``host`` nor ``hosts``; and one this driver
              launched (its launch answered, or may have started a worker) whose entry has left the
              queue, since nothing says what it named. Within a pass a start takes one once its
              launch was attempted (its ``launching`` line), refused or not; a prep that failed
              takes none, whatever it left behind.
              NOT COUNTED: a task whose entry names the box, or one launched by hand with no entry.
              Its CPU batches may hold the same slots, and the others then wait for them: the
              coordinator who named the box chose that, and ``capacity`` bounds them all.
              A box with none takes only the entries that name it. The coordinator is told once per
              box (non-final, in memory) by the first due entry that could go there, as a fresh
              placement or as A MOVE, and the entry waits for another box: the queue is not refused,
              since a reservation can end.
  A BOX ADDED SINCE (ludics#2349): THE BOXES are read off the copy of the wave file this driver
              started with (THE DRIVER'S CONFIG). Where that copy refuses a ``hosts`` box, or
              opens none to an entry that names none, and the file as it stands does not, the
              refusal says to restart the driver and how. A file that does not read changes
              no word of it. A ``host`` box refuses no queue: the config check tells it.
  FREE        is a count of workers: the box's ``capacity`` less the wave's CLI rows holding a
              slot there (``slots_held``: any kind, past ``pending`` and not done) and A SLOT
              HELD's launches, as the capacity was always counted; for an entry that names no box,
              no more than what is left of THE CPU PLACES. NOT read: the box's run-time
              slots in use and its queued batches. Those move by the minute and are every wave's,
              and a worker stays for hours; a capacity sized to the box's slots is how a box with
              room for a worker has room for its tests.
  WINDOWS     an open measurement window (even past due) or a live pending mark leaves its box
              no free place, including for a prepared task. Use A LONG WINDOW's bounded snapshot,
              with marks timed by the anchor. An unread registry excludes nothing. A mark needs
              a box and a valid request ID. This read cannot prevent a window from opening
              later. Hand launches, resumes, legs and workers already there are unchanged.
              For an otherwise due task with one possible box, tell the coordinator once per task
              and request (pending through opening, across restarts), without ending the launch turn. The next
              tick can use the box again as soon as the window concludes or the mark lapses.
  THE CHOICE  the box of THE BOXES with the most free places, the first of them on a tie. With no
              free place the task waits.
  PREPARED    prefer the recorded box even when a fresh placement would not choose it. A pending
              row still requires capacity there, and holds its one of THE CPU PLACES already. An
              approved re-prep (ledger ``reassignment``) goes back to its approved box when that is
              one of THE BOXES.
  THE PROBE   ask before prep or a prepared launch for an entry that names no ``host`` unless it
              is the agent host: ``refresh <box>``, the freshness check a launch's preflight
              begins with. Any exit but 0 (4: asleep or off the network; 1: a checkout the
              preflight would refuse) SHUTS the box for ``RETRY`` seconds: no task is placed
              there, the next choice is taken in the same tick, and the coordinator is told once
              per box and answer (non-final). A launch on a sleeping box would end ``WAVE LAUNCH
              UNKNOWN``, final and the coordinator's, and the emptiest box is the likeliest to
              have gone to sleep. An exit 4 whose line reads ``REFRESH UNRESOLVED`` (ludics#2137) is a
              name ssh refuses, not a sleeping box: shut alike, never woken, and told to be checked.
              A launch whose own gates refuse (``LAUNCH REFUSED``, a preflight)
              shuts its box the same way, untold beside the retry's own line. Not so one for the
              coordinator's own checkout (preflight.py's THE COORDINATOR'S CHECKOUT, ludics#2179): it
              says nothing of the box, which was not asked. It shuts none and is told once for all
              tasks, until its reason changes or a launch ends otherwise (in memory).
THE CODEX LOGIN (ludics#2446). A launch whose preflight found the box's Codex login ended goes on, and its
``--status`` says ``codex_login: ended``. That is attention, non-final, once per box and wave: its
attention record names the box in ``codex_login``, which a restarted driver reads. Nothing launch prints is read for
it, and a status that does not read raises none. No later answer re-arms it: a login that ends a second time in the
wave is on launch's stderr alone.
A WAKE FOR A LAUNCH (ludics#1862). Only after every awake place fails, try one box with
room whose probe exited 4 for want of an answer, in THE CHOICE's order.
Use THE WAKE's endpoint, roster, lease,
intent-before-spawn and completion checks. The ``wake`` turn is keyed by ``wake:<box_key>``
outside the task namespace, with ``queued`` naming the task. Each task gets one attempt per
physical box across restarts, including a lost spawn acknowledgement. Launches share an
in-flight wake and count a place each in the pass. A failed wake is told without ending the
launch, including NEEDS A PERSON. A successful wake clears the sleep backoff. Only the next
probe admits the box, after the usual gates and WINDOWS. No launch wake reserves a future slot.
A MOVE (ludics#1862). A shut or drained preparation with an answering alternative can be
un-prepared through A STALE PREPARED TASK's guarded step. Check the queue as for a fresh
placement first. The destination counts for this pass and the next pass places afresh.
A host refusal's retry deadline also ends the shut interval, so the move alone can bypass
that backoff. A fenced removal can finish inside it too. A clean worktree at the prepared
base prevents a move. If drained, tell the coordinator once for manual inspection, final.
Otherwise keep the preparation for retry there, with one notice per task and box. Keep the
refused host and deadline across restart. Probe failures and their notices stay in memory. waveunprep.py's A MOVE defines the unreachable worktree boundary.
BOUNDARY: a ``host`` entry bypasses probing, moving and waking. A reassignment approval
binds its host. Full capacity or a window alone leaves a preparation in place. The box
can still disappear between a probe and launch, where A SLOT HELD continues to apply.
A PAIRED LAUNCH starts its peer planner on the launched sha once the launch answers (PAIRED
PLANNING, above): both plans read one tree. It is paired by the entry's ``mode`` when this tick
prepared it, and by the pending row's ``planning`` when it was prepared before (the brief launched
is the row's).
A TRIAGE ENTRY (ludics#1552), CLI or native, carries ``triage`` (the triage reason) and optionally
``triage_boxes``: the owner the coordinator means to appoint for the standing halt's triage
(waveprep.py's THE TRIAGE OWNER). The driver only CUES it, and never prepares or launches it (the
coordinator's decision on #1552: the automated path's race surface was not worth one hand launch a
halt): when its ``after`` tasks merged and ``halted`` reads a standing halt with an id -- the line
``HALTED[ fleet-wide] <stamp> id=<generation> ...``, the generation as the anchor's own sed reads
it -- it is one final attention line naming the task, the halt's id, its reason and its boxes,
whether prepared or not. Any drained leg or triage box is told just before that
cue (A DRAINED BOX). The coordinator prepares and launches it by hand (``wave prep --triage``, then ``wave
launch`` or the gate and the spawn). Host capacity, the gate and any prepared record do not govern
the cue. With no halt, or a halt with no id read (a legacy marker, ``HALTED: cannot read``), it
waits, told once per reason (in memory, non-final); one waiting on ``after`` tasks with no row or
queue entry is told it is cued when they merge if a halt with an id still stands. Every other entry is held by any halt
(``halted`` exit 1) and skipped, never ending the scan, so an entry above a triage entry does not
hold up its cue; a ``halted`` that did not answer ends the scan as before. BOUNDARY: the cue names
what the queue and ``halted`` say; the driver checks neither that the reason names the red nor
that no other owner exists.
THE REFRESH: ``wave prep`` runs from the agent host's served skills checkout, and the project part
it renders is read at the fetched tip, so a checkout one merge behind can lack a built-in that part
names (a ``WAVE PREP REFUSED`` wave-20261113b-ludics saw). ``refresh`` brings it to its origin, or
says why not, and resets nothing; its exit never stops a prep, and when the prep then refuses, the
refresh's line is beside the prep's in that attention.
When otherwise due, a task waiting only on ``after`` tasks with neither rows nor queue entries
is told through a non-final attention line naming those tasks; it still starts (a native entry:
is still cued) when they merge.
The last missing-task list told for each task is kept in memory (as the queue's and gate's
refusals are): an unchanged list is said once, an empty list clears it, and a restarted driver
tells it again. A task also
waiting on capacity, a halt, THE GATE or a prerequisite with a row or queue entry stays silent.
THE GATE is the launch gate, ``gate --target-repo <repository> --base-branch <MAIN>``, read BEFORE
a task is prepared, with ``--no-wait``: a single checker read, no base observer held and no
polling pause. Pending (exit 4) is read again next tick, without a retry backoff. After 600 seconds of
pending snapshots at the same observed remote tip (or continuously unreadable tip samples),
one non-final attention line wakes the heartbeat. Every 1800 seconds of NO VERDICT with no
run in flight or pending source reported wakes it again. A running, source-pending or unknown
sample breaks this second interval.
Both clocks are in memory and reset on any non-4 exit, a changed tip sample (including
readable↔unreadable), or a driver restart. Neither notice admits anything or changes a retry.
RUN STATUS (#1860). Read off gate's stderr, from the last line of ``prreview/base.py``'s THE ACTIVITY LINE
there and nothing else of the report (ludics#2032): a run in flight at the tip, one at an older commit or
a pending source can each still settle the tip, through a push filter or a merged PR's checks.
No such line, one about another commit than the sampled tip, a word this driver does not know, an
unreadable tip or an unanswered anchor leaves run status unknown.
Only pending reads sample ``git ls-remote origin refs/heads/<MAIN>`` (10 s timeout);
this diagnostic sample observes changes between ticks, not moves away and back between reads,
and is never an admission proof. A tick with no gate read leaves the sample unchanged; elapsed wall time includes those gaps;
the coordinator's waiting gate keeps its one observer. VERDICT FILE BOUNDARY: no saved gate verdict is accepted, for any SHA, age or writer.
Every admission comes from this invocation's checker read of the branch, under gate.py's policy;
logs and foreign or stale verdict files admit nothing. A launch needs the branch's tip to be the prepared base, and a prep is not
done twice, so a task prepared under a red base would be stale the moment the fix merged. While the
gate refuses, nothing is prepared or launched. For other refusals, the coordinator is told once
for each refusal it
has not been told (kept in memory: a restarted driver tells it again), and the gate is read again
after ``RETRY`` seconds.
A WHOLE REFUSAL (ludics#2334). What a verb said when it refused goes into the ledger line and the
attention record whole: of each of its streams, from the first line that opens with a refusal's heading
(``REFUSAL``) to its end, stderr's first, since a cause is there and the outcome on stdout; or its last
line where none does. The lines are joined into one, since every reader takes one line per item. What
stands before a heading (a NOTE, progress) is no part of it, nor is a registry record behind one. So nothing in ``preflight``'s refusals, which it joins in the order its checks
run, hides a later one, and that order decides nothing. Two bounds: a text past ``TEXT_BOUND``
characters is cut in the middle, says so there, and names the file under ``logs/drive-texts/`` that has
it whole; and the ``DRIVE <task>`` progress line, a display of the ledger's line, shows ``LINE_WIDTH``
characters of its note. A verb's answer carries its own stderr (``Answer``), and the one reader
(``refusal_of``) takes the whole answer: a launch, a prep, an un-prepare, an ``unstick``, a ``conclude``, a
``board close``, a ``log``, an ``attach`` that printed no line and a ``refresh`` (stdout decides, stderr is told
when stdout is blank, and ``REFRESH UNRESOLVED`` counts on stdout alone). BOUNDARY: a ``peer-plan.sh`` refusal
is its first line, and the launch gate's its last, off both streams; an ``execution assign`` is told from its
exit status and its status file, whose tally its stderr repeats; a run the driver spawns (``bg-run.sh``) and
its own reads through ``git`` and ``gh`` tell at least their exit status.
A PREPARED task (a ``pending`` row) is launched where and at what its prep recorded, the manifest's
launch record (wavelaunch.py), never the queue's entry: an entry whose ``host`` or ``hosts`` do not
name the record's box, or one naming none whose record names a box with no ``capacity`` (not its
row's, which refuses the queue), is attention, final, and leaves the task to the coordinator. A STALE PREPARED TASK, one
whose record's base is no longer the branch's tip (prepared, its launch refused or not yet made,
and the branch moved), is un-prepared with ``wave unprep`` (waveunprep.py, under its own refusals:
a launch on record, a ledger line holding a slot, a reservation of its standing ids, a row that
is not its prep's pending row): exit 0 is a non-final ledger line ``unprepared`` and the
coordinator told once, and with no row left the task is due again, prepared at the tip under its
own id on a later tick (an approved reassignment records progress in the ledger alone); exit 4
(a shared read) and exit 7 (the task's box alone, THE FILL) are the next tick's; any other exit
is attention, final, with the verb's line. A task whose manifest ends with the verb's fence (an un-prepare that stopped, with
its row removed or not) is un-prepared again the same way before anything else, never sent to a
prep or a launch that would refuse on that manifest.
A task whose ``after`` task's row ended without a merge (``closed``, ``dropped``) can never come
due: that is attention, final, since nothing else would say the task is not going to start.
A prep that refuses (a rival PR, a branch that exists, a missing task part) is attention, final:
the coordinator launches that task by hand.
THE DRIVER'S CONFIG (ludics#1383): the driver holds the wave file it loaded at its start, and an
edit of that file mid-drive is the coordinator's act, to be seen, not followed. Before it prepares a
task with no row, the driver reads the file again and compares waveprep's ``launch_config`` (its
fail-closed key list is in waveprep.py's THE DRIVER'S CONFIG) of its own copy with the file's. On a
difference, the driver does not refresh, read the gate or prepare the task. It tells one non-final
attention line naming each changed key with both values, once per difference whichever tasks it
holds (in memory, like the missing-task notice: a wave-level key's edit is one line, not one a
task), and the scan goes on to the next task. A file that agrees again
(the edit reverted) clears it, so the task is prepared on that tick. A restarted driver holds the
edited file and prepares the task. The prep call carries the object as ``--driver-config``, so an
edit between this read and prep's is refused by prep with its own status (waveprep's
``CONFIG_CHANGED``). The driver tells that as the same non-final line, with prep's difference, and
reads the file no further for it; any other prep refusal is final, whatever the file says by then.
A pending row is launched from its manifest and is not compared. A launch its own gates refuse started no worker and
may clear: exit 1 with a ``LAUNCH REFUSED`` line (a preflight, a halt, a fetch) or the base gate's ``BASE
REFUSED:`` (a base that turned red after THE GATE read it), and THE STATUS (below) saying ``pre-start``.
Any other outcome is no retry, whatever the lines say: the reservation is spent or may be. Where the status
does not read, ``LAUNCH REFUSED`` counts as stdout's last line or on stderr alone. It is told
once and retried each ``RETRY`` seconds unless A MOVE or a stale base intervenes. Any other
end of ``wave launch`` (its own refusal, exit 3 with a NOTE, exit 4) is attention, final.
A SLOT HELD: such an end may have started a worker whose row still says ``pending`` (exit 3 with
the row not set, exit 4 with the reservation dispatched), so it holds a slot on the task's host
until the row leaves ``pending`` (the coordinator set it ``launched``, where the row itself then
counts, or closed it). Only ``WAVE LAUNCH REFUSED``, the verb's own reads refusing before it
starts anything, holds none. The launch is written to the ledger (``launching``, carrying a fresh
``launch_id`` matching ``boardstore.LAUNCH_ID`` — each ``wave launch`` invocation, including a retry
after a pre-start refusal, gets its own attempt number so a status file from an earlier invocation
can never match a later one) before it is made: a driver that stops inside one
leaves that line, and the next driver makes it attention, final, holding the slot, since it cannot
know how the launch ended. The driver passes ``--status <file> --launch-id <id>`` to ``wave launch``
(wavelaunch.py, THE STATUS; ludics#1290). On a lost lease (exit 6), the driver reads only that status
file fail-closed (matching exit, wave, task, host and ``launch_id``), never stdout/stderr prose:
only when ``wave launch`` explicitly states ``outcome == "pre-start"`` does the driver record a
non-final ``lease-lost`` line without ``holds`` (releasing the slot hold so the next tick can launch
on that host) before stopping; a post-start loss (``started``), a post-reservation loss
(``reserved``), or a missing/malformed/mismatched status keeps the ``launching`` hold as before. An anchor, a remote or GitHub that does not answer is the next tick's.

WHAT IT DOES NOT DO. It scopes nothing and orders nothing (the queue is the coordinator's; it places
a task only among the boxes its entry leaves it), reads
no hand-back's proposals (the editorial pass is the
coordinator's, at close-out, over ``handbacks/``), and decides nothing a marker does not state.
The driver requests ``--lease-status`` for unstick, execution conclude, board close, gate and
wave prep/unprep/launch/review, and ``--host-status`` for unprep. A review's completed command status comes from bg-run. Assign
reports a lost lease itself.

It stops on a stop file (``<wave dir>/drive.stop``, read before each tick) with exit 0, on a board
it cannot read as this wave's (exit 1; an anchor that does not answer is tried again), and on a
lost lease. ``--once`` runs one tick. Exit 2 is usage.
"""

import glob
import hashlib
import json
import os
import re
import select
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from ludics import bgrun, cli
from ludics.fleetworker import execution
from ludics.fleetworker.assign import (ACTION_REQUIRED_LINE, CLOSE as REQUEST_CLOSE, OPEN as REQUEST_OPEN, WAKE_NEEDS_A_PERSON,
                                       lease_held, roster_split, wake_argv, wake_plan)
from ludics.fleetworker.boardstore import LAUNCH_ID
from ludics.fleetworker.config import Config, SpecError, box_correctness_slots, box_cpu_on_tokens, box_gpu_tokens
from ludics.fleetworker.farside import CODEX_ENDED
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import LEASE_LOST_STATUS
from ludics.fleetworker.loopstatement import utc
from ludics.fleetworker.preflight import OWN_CHECKOUT
from ludics.fleetworker.registry import (ASSIGN_ACTION_REQUIRED, as_object, box_key, displaced_workers, endpoint_boxes,
                                        RETRIED, holder_facts, inputs_problem, one_line, pending_facts)
from ludics.fleetworker.slot import Reservation, lane_slot, slot_order, slot_reservations
from ludics.fleetworker.takeover import DONE_STATES, REQUEST_ID, board_document, state_word
from ludics.fleetworker.tally import said, suffix
from ludics.fleetworker.transport import Done, substitution
from ludics.fleetworker.execution import NO_RECORD, field, listing, record_list, record_of, records_of
# THE HANDOFF GRAMMAR, the one farside.LOG_LAST_RESULT's gemini prefix guard is generated from (#1760).
from ludics.fleetworker.handoff import FENCE_TAIL, MARKER_FENCE, MARKER_QUOTE, MARKER_TOKENS, handoff_token
from ludics.fleetworker.stalltree import Hold, Tree, busy_for, busy_step, in_slot, load_busy, own_hold, parse_slots, parse_tree, save_busy
from ludics.fleetworker.wave import (DELIVER, LAUNCH, REPOSITORY, USAGE, WAKE, WINDOW, WORD, Wave, acquire_startup_lock, clock_step, load_quiet,
                                     load_wave, parse_wave, read_jsonl, save_quiet, shim, turn_label as label, unknown_keys, utc_now)
from ludics.fleetworker.wavebrief import write_atomically
from ludics.fleetworker.wavelaunch import PLAN_GATE_WAITING, Record, read_manifest, read_wave_launch_status
from ludics.fleetworker.waveprep import (
    CONFIG_CHANGED, CONFIG_CHANGED_LINE, REASSIGNMENT_KEYS, REASSIGNMENT_REASON_PROBLEM, TASK, TIERS, Stop, config_drift, launch_config,
    reassignment_of, reassignment_row, resolve_subject, stage_problem, stem_of, unreadable_wave, valid_reassignment_reason,
)
from ludics.fleetworker.waveunprep import FENCE, HOST_READ_LINE, HOST_STATUS_ARG, HOST_UNREAD, KEEP_PREP, legacy_reassignment
from ludics.peerplan.plan import plan_text
from ludics.peerplan.transcript import CLOSE as PLAN_CLOSE, OPEN as PLAN_OPEN, marker
from ludics.prreview.base import Activity, read_activity
from ludics.prreview.checkpoint import ACCEPTANCES, Post, UNREADABLE, Verdict, comment_id, hold_of
from ludics.prreview.evidence import names_problem

sleep: Callable[[float], None] = time.sleep  # the tests' seam, as waveloop's
now: Callable[[], float] = time.time


# How a verb's refusal opens: ``LAUNCH REFUSED``, ``WAVE PREP FAILED``, ``LAUNCH NOT STARTED``.
REFUSAL = re.compile(r"(?:[A-Z][A-Z-]* )+(?:REFUSED|UNREACHABLE|UNRESOLVED|UNKNOWN|FAILED|NOT STARTED)\b")
# A registry record as the registry prints it: a launch that concludes its reservation relays one behind its refusal.
RECORD = re.compile(r'^\{\n(?=(?:  .*\n)*?  "request_id": )(?:  .*\n)+\}\n?', re.M)
TEXT_BOUND, TEXT_TAIL = 20000, 5000  # characters a record keeps of one text, many times the longest refusal, and of its end
LINE_WIDTH = 1000  # characters a ``DRIVE <task>`` progress line shows of its ledger line's note


def flat(text: str) -> str:
    """Several lines as one: each record's reader takes one line per item."""
    return one_line(" ".join(line for line in text.splitlines() if line.strip()))


def said_lines(text: str) -> list[str]:
    return [line for line in RECORD.sub("", text).splitlines() if line.strip() and line != NO_RECORD]


def refused(text: str) -> str:
    """One stream's refusal: from its first heading to its end, "" when no line has one."""
    lines = said_lines(text)
    at = next((at for at, line in enumerate(lines) if REFUSAL.match(line)), len(lines))
    return flat("\n".join(lines[at:]))


@dataclass(frozen=True)
class Answer(Done):
    """What a fleet verb answered this driver, its stderr with it: no later call replaces that, and no reader is handed one stream."""

    err: str


def refusal_of(done: Answer, silent: str = "it said nothing") -> str:
    """What a verb that refused said (A WHOLE REFUSAL, the header); ``silent`` when that is nothing."""
    both = " ".join(filter(None, (refused(done.err), refused(done.out))))
    return both or flat("\n".join((said_lines(done.out) or said_lines(done.err))[-1:])) or silent


def refresh_refusal(done: Answer) -> str:
    """Why a ``refresh`` failed: its answer is on stdout, and its stderr is told when that is blank."""
    return refusal_of(replace(done, err="") if done.out.strip() else done, f"refresh exit {done.rc}")


def execute(argv: Sequence[str], timeout: float | None = None) -> tuple[int, str, str]:
    """A command's status, stdout and stderr (the tests' seam for every command the driver runs). Its
    stderr is passed on to ours line by line as it arrives and kept for the caller, so a verb's own
    lines stay in the driver's output and are read while it still works (assign's ``ASSIGN INPUTS HOLD``
    before its window step, ludics#2032). With ``timeout`` (seconds), a command still running then is
    killed and completes 124, timeout(1)'s status."""
    # Our stdout first: a stream that carries both (a ``bg-run.sh`` log, a ``2>&1``) then reads in write
    # order, the verb's own lines above the driver's line about them.
    sys.stdout.flush()
    deadline = None if timeout is None else time.monotonic() + timeout
    # stdout is spooled, so a large answer cannot block the child while its stderr is read.
    with tempfile.TemporaryFile() as spool:
        try:
            child = subprocess.Popen(list(argv), stdout=spool, stderr=subprocess.PIPE)
        except OSError as exc:
            return 127, "", f"{argv[0]}: {exc.strerror}\n"
        with child:
            try:
                err = "".join(stderr_lines(child, deadline))
                rc = child.wait(None if deadline is None else max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                return 124, "", f"{argv[0]}: no answer in {timeout}s\n"
            except BaseException:
                child.kill()  # as subprocess.run: a driver stopped here leaves no command behind
                raise
        spool.seek(0)
        return rc, spool.read().decode("utf-8", "replace"), err


def stderr_lines(child: subprocess.Popen[bytes], deadline: float | None) -> Iterator[str]:
    """The child's stderr by whole lines, each written to ours before it is yielded, but for execution.py's
    NO RUN RECORD, a word to this driver that would read as a fault where the next read concludes. ``deadline`` (monotonic)
    bounds the reads themselves, since a grandchild can hold the pipe open past the child's end."""
    assert child.stderr is not None
    fd, held = child.stderr.fileno(), list[bytes]()  # held: the last line's pieces, no newline among them
    while True:
        left = None if deadline is None else deadline - time.monotonic()
        if left is not None and (left <= 0 or not select.select([fd], [], [], left)[0]):
            raise subprocess.TimeoutExpired(child.args, left)
        chunk = os.read(fd, 65536)
        end = chunk.rfind(b"\n") + 1
        if end or not chunk:
            text = b"".join([*held, chunk[:end]]).decode("utf-8", "replace")
            held.clear()
            sys.stderr.write(text.replace(NO_RECORD + "\n", ""))
            sys.stderr.flush()
            yield text
        if not chunk:
            return
        held.append(chunk[end:])


POLL = 30
ATTACH_WAIT = 60.0  # attach answers at once for an exited worker; one that started running since is left for the next tick
RETRY, TRIES = 300, 6
GATE_REMINDER = 1800  # seconds between alerts while the snapshot shows no verdict or activity
FILL = 300.0  # THE FILL: a tick's launch pass starts no further task once it has run this long
FINAL = ("answered", "attention")
RECONCILED = re.compile(r"(?:PENDING\s+)?PLAN_RECONCILED(?![A-Za-z0-9_]).*")  # A PLAN GATE: a paired worker's handoff that waits for GO
WAKING = "waking"  # THE WAKE's ledger status: not final
REVIEWING, INTERRUPTED = "reviewing", "review-interrupted"
CONCLUDED = "concluded"  # THE PAIR's ledger words: its results concluded, and with a suffix its review's own state
RELAYING = "relaying"  # PAIRED PLANNING: a relay on record before its unstick, so never sent twice
SENDING = f"{CONCLUDED}-{RELAYING}"  # THE PAIR: likewise, its one message
OPEN_REVIEW = (REVIEWING, INTERRUPTED, CONCLUDED, f"{CONCLUDED}-{REVIEWING}", f"{CONCLUDED}-{INTERRUPTED}", SENDING)
PLANNING, CRITIQUING, EXPIRED = "planning", "critiquing", "expired"
OPEN_PLAN = (PLANNING, CRITIQUING, EXPIRED)  # PAIRED PLANNING: a peer run the next answer waits on (expired: its attention)
OPEN_RUNS = (*OPEN_REVIEW, *OPEN_PLAN)  # a turn whose answer a background run still owns
PAIRED = ("paired", "paired+critique")  # the board's ``planning`` values that pair a task
LEG_RESULT_WAIT = 600  # A LEG THAT ENDED: allow time for the worker to report EXECUTION_RESULT
WINDOW_MARGIN = LEG_RESULT_WAIT  # THE WINDOW'S WAIT: a run that used its whole budget is still reported and concluded
PLAN_WAIT = 1800.0  # PAIRED PLANNING: a peer run still going this long after its PLAN_READY is stopped
PEER_STATUS_WAIT = 15.0  # a terminal run's receiver check must leave the sweep free to expire other runs
PEER_PLAN_WAIT = 300.0  # a peer-plan.sh verb's own bound: gh, the board, a worktree and a spawn
ISSUE_REF = re.compile(r"[\w.-]+/[\w.-]+#[0-9]+")  # peer-plan.sh start's --issue
RETURNED = re.compile(r"(EXITED\([0-9]+\)|IDLE)")
GONE = ("ORPHANED", "VANISHED", "UNKNOWN")  # states that are no returned turn and will not become one
WORKING = "RUNNING"  # the worker's state while its turn runs (farside.py's state_of), not bg-run.sh's verdict word
STATUS = re.compile(r"(\S+) \S+/\S+ .*?\bsession=(\S*) .*\bresumes=([0-9]*)(?: results=(\S+))?")
# A stream worker's turn state, listed background tasks and messages not yet echoed (farside.STATUS).
CHANNEL = re.compile(r"\| turn=(\S+) background_tasks=(\S+) unread=([0-9]+) \|")
SERVED = ("codex", "claude", "gemini")
# A STALL (the header): the status line's stream and worktree fields (farside.STATUS).
STREAM = re.compile(r" stream: ([0-9]+) events, ([0-9]+)s quiet, last=(\S*)")
WORKTREE = re.compile(r" \| head=([0-9a-f]{4,}) [^|]*?\bdirty=([0-9]+) branch=(\S*) \|")
REGISTRY_WAIT = 60.0  # A STALL's registry read: an anchor that answers ssh and hangs is unread past this
ASK = re.compile(r"(REVIEW|CONFIRM)_REQUEST (?:#?|https://github\.com/(" + REPOSITORY.pattern + r")/pull/)([1-9][0-9]*) ([0-9a-f]{40})")
RESULT = re.compile(r"EXECUTION_RESULT (\{.*\})")
PULL = re.compile(r"/pull/([1-9][0-9]*)")
SHA40 = re.compile(r"[0-9a-f]{40}")
REF = re.compile(r"[^#\s]+#([1-9][0-9]*)")
REVIEWED = re.compile(r"WAVE REVIEW \S+: .* decision=([a-z]+) comment=\S+ message=(.+?\.message\.md)(?: \(already reviewed.*)?")
ALREADY = re.compile(r"ASSIGN ALREADY (\S+):")


def append_line(path: str, record: dict[str, Any]) -> None:
    """One JSON record appended as a whole line, fsynced. A file whose last write was cut (a driver
    killed mid-line: no final newline) gets its newline first, so the torn piece stays a line of its
    own, which every reader skips, and never swallows the record appended after it."""
    with open(path, "a+b") as f:
        f.seek(0, os.SEEK_END)
        if f.tell() > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())


def nonempty(path: str) -> bool:
    return os.path.isfile(path) and os.path.getsize(path) > 0


def saved_from(origin: str) -> str:
    """The message file ``save-plan --from-file`` recorded in ``claude-plan.from``, "" for any other record."""
    try:
        data: Any = json.loads(read_text(origin))
    except ValueError:
        return ""
    found: Any = cast(dict[str, Any], data).get("file") if isinstance(data, dict) else None
    return found if isinstance(found, str) else ""


def read_text(path: str) -> str:
    """A file's text, "" when it cannot be read (a peer-plan record the caller then reads as absent)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


LANDED = ("merged", "done")  # the row states of an ``after`` task that let its dependents start
# A launch its own gates refused before anything started, which may clear (THE QUEUE): the launch
# verb's refusal, or the base gate's, which is on stderr.
PRESTART = re.compile(r"^(?:LAUNCH REFUSED[ :]|BASE REFUSED: ).*$", re.M)
QUEUE_KEYS, QUEUED_REQUIRED = ("capacity", "tasks"), ("task", "profile")
QUEUED_OPTIONAL = ("host", "hosts", "legs", "mode", "after", "issue", "source", "tier", "acceptance", "reassignment_reason", "stage",
                   "triage", "triage_boxes", "inputs", "evidence")
NATIVE_KEYS = ("profile", "after", "tier", "acceptance", "stage", "triage", "triage_boxes", "inputs", "evidence")  # beside ``task`` (A NATIVE ENTRY, the header)
# ``halted``'s line for a standing halt with an id (A TRIAGE ENTRY, the header): the marker's first line is
# ``<stamp> id=<generation> <reason>``, read as the anchor's own sed reads it; any other line names no generation.
HALT_LINE = re.compile(r"HALTED(?: fleet-wide)? \S+ id=([^ \n]+) ")
CUED = "cued"  # a native entry's ledger status once its cue was told: never told again, and no launch decision
BEGUN = (*FINAL, CUED, "launching")  # a launch line of a task that is past "not yet launched" (A DRAINED BOX, the header)


GATE_ACTIVITY = {  # RUN STATUS (the header), in the pending gate's notice; None: no line about the sampled tip
    Activity.TIP: "snapshot reports runs in flight at the tip",
    Activity.OLDER: "snapshot reports a run in flight at an older commit",
    Activity.SOURCE: "snapshot reports a pending verdict source",
    Activity.NONE: "snapshot reports no run in flight or pending verdict source",
    None: "no verdict, or the anchor did not answer",
}


@dataclass(frozen=True)
class Queued:
    task: str
    profile: str
    host: str  # the one box the entry names; "" when it names none (THE PLACEMENT AT LAUNCH, the header)
    legs: tuple[str, ...]
    mode: str
    after: tuple[str, ...]
    issue: str
    source: str
    native: bool = False  # A NATIVE ENTRY (the header): cued, never prepared or launched
    tier: str = ""  # wave prep's --tier (waveprep.py's THE TIER); "" when the entry names none
    reassignment_reason: str = ""
    acceptance: str = ""  # wave prep's --acceptance (waveprep.py's THE ACCEPTANCE); "" when absent
    stage: str = ""  # wave prep's --stage (waveprep.py's THE STAGE); "" when absent
    triage: str = ""  # A TRIAGE ENTRY (the header): the triage reason; "" for every other entry
    triage_boxes: tuple[str, ...] = ()  # ...and the boxes its triage names
    hosts: tuple[str, ...] = ()  # the boxes the entry may be placed on; () with ``host``, or for any open box
    inputs: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()  # wave prep's --evidence (waveprep.py's THE EVIDENCE)
    unknown: str = ""  # A HELD ENTRY (the header): why, naming its unknown keys; no field but ``task`` and ``native`` is read then

    @property
    def names_box(self) -> bool:
        return bool(self.host or self.hosts)

    def prep_flags(self) -> list[str]:
        return [word for flag, values in (("--input", self.inputs), ("--evidence", self.evidence)) for v in values for word in (flag, v)]

    def drained_legs(self, capacity: dict[str, int]) -> set[str]:
        return {box for box in (*self.legs, *self.triage_boxes) if capacity.get(box) == 0}


def prepared_otherwise(manifest: dict[str, Any], queued: Queued) -> str:
    """The first thing a task was prepared with that its queue entry does not name the same (THE QUEUE, the header), as
    the line to tell, or "" when they agree."""
    def named(key: str, value: object) -> str:
        return f"no {key}" if value in ("", []) else f"{key} {value!r}"

    for key, prepared, entry in (("inputs", manifest.get("inputs", []), list(queued.inputs)),
                                 ("evidence", manifest.get("evidence", []), list(queued.evidence)),
                                 ("acceptance", manifest.get("acceptance", ""), queued.acceptance),
                                 ("stage", manifest.get("stage", ""), queued.stage)):
        if prepared != entry:
            return (f"the task is prepared with {named(key, prepared)}, and the queue names {named(key, entry)}: a launch would use"
                    f" what was prepared, so it waits until the entry names the prepared {key} again (or unprep it by hand, to have"
                    " it prepared as the entry says)")
    return ""


def launch_attempt_id(wave_name: str, task: str, attempt: int) -> str:
    """One launch-attempt identity in ``boardstore.LAUNCH_ID``'s recipe: ``<wave>-<task-slug>-<n>``."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", task).strip("-") or "task"
    candidate = f"{wave_name}-{slug}-{attempt}"
    assert LAUNCH_ID.fullmatch(candidate), candidate
    return candidate


def wave_now(wave: Wave) -> Wave:
    """The wave file as it stands, which is what prep reads; the loaded copy when it does not read, which is THE
    DRIVER'S CONFIG's to tell."""
    try:
        with open(wave.path, encoding="utf-8") as f:
            return parse_wave(wave.path, json.load(f))
    except (OSError, ValueError):
        return wave


def hosts_of(wave: Wave) -> set[str]:
    """The boxes the wave file can host a worker on."""
    return {wave.agent_host, *wave.hosts}


def ended_after(queued: Queued, rows: dict[str, dict[str, str]]) -> list[str]:
    """The ``after`` tasks that ended without a merge: with one, the task can never come due (THE QUEUE, the header)."""
    states = {dep: state_word(rows.get(dep, {}).get("state", "")) for dep in queued.after}
    return sorted(dep for dep, word in states.items() if word in DONE_STATES and word not in LANDED)


def issue_names(wave: Wave, ahead: list[Queued], rows: dict[str, dict[str, str]]) -> tuple[dict[str, str], dict[str, str]]:
    """A TAKEN NAME and AN UNRESOLVED ENTRY (the header) over the entries not yet launched: why each held one is held, and what to say
    of each other one whose id does not name its issue, by task."""
    held: dict[str, str] = {}
    names: dict[str, tuple[str, str]] = {}  # each issue entry still to be prepared: its issue's number, its worker's name
    for q in ahead:
        if q.native or q.unknown or q.triage or q.task in rows or ended_after(q, rows):
            continue
        try:
            number, issue_ref, _ = resolve_subject(wave, q.task, q.issue, q.source)
        except ValueError as exc:
            held[q.task] = (f"wave prep cannot tell what its entry is about: {exc}. It is not launched until its entry is corrected (its"
                            " issue or source in queue.json), and a task queued after it waits; the rest of the queue goes on")
            continue
        if issue_ref:
            names[q.task] = number, f"{wave.worker_prefix}-{stem_of(q.task, number, q.stage)}"
    owners = {fields["worker"].casefold(): task for task, fields in rows.items() if fields.get("worker")}
    doubted: dict[str, str] = {}
    for q in ahead:
        if q.task not in names:
            continue
        number, name = names[q.task]
        owner = owners.get(name.casefold())
        sharing = [task for task, (_, other) in names.items() if other == name and task != q.task]
        if owner is not None or (sharing and q.task != f"t{number}"):
            whose = f"task {owner}'s on the board" if owner is not None else f"also that of the queued {', '.join(sharing)}"
            held[q.task] = (f"its worker would be {name}, {whose}, and wave prep refuses a second task of that name. It is not launched"
                            f" until its entry is corrected; the rest of the queue goes on. Give source in place of issue if its PR does"
                            f" not close issue {number} (a tracker's row), or a stage of its own if it is one part of that issue")
        elif not q.stage and number not in re.findall("[0-9]+", q.task):
            doubted[q.task] = (f"its entry gives issue {number}, which its id does not name, so its worker is told that its PR closes that"
                               " issue. This does not hold the task. If the issue is a tracker, give source in place of issue")
    return held, doubted


NO_TASK = f"is no task id ({TASK.pattern}), or is queued twice"
OUT_OF_ORDER = ("comes after itself, or is queued after a task that waits on it: the file's order is the launch order, so a task's"
                " queued prerequisites are above it")


def read_queue(wave: Wave) -> tuple[dict[str, int], list[Queued]] | str | None:
    """THE QUEUE (the header): the capacities and the tasks, None with no file, or why it is refused.
    A host with no capacity is the driver's to refuse (``Driver.unplaced``): it takes the board's rows."""
    path = os.path.join(wave.directory, "queue.json")
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return f"{path} is not readable JSON ({exc})"
    shape = f"is one object with the keys {', '.join(QUEUE_KEYS)} and no other"
    if not isinstance(data, dict):
        return f"{path} {shape}"
    top = cast(dict[str, Any], data)
    if unknown := unknown_keys(top, QUEUE_KEYS):
        return f"{path} has unknown key(s) {unknown}: it {shape}"
    raw_capacity: Any = top.get("capacity", {})
    raw_tasks: Any = top.get("tasks", [])
    if not isinstance(raw_capacity, dict) or not isinstance(raw_tasks, list):
        return f"{path}: capacity is an object of <box>: <n>, and tasks a list"
    capacity: dict[str, int] = {}
    for box, n in cast(dict[str, Any], raw_capacity).items():
        if not WORD.fullmatch(box) or not isinstance(n, int) or isinstance(n, bool) or n < 0:
            return f"{path}: capacity.{box} must be a whole number of workers, at least 0 (0 drains the box)"
        capacity[box] = n
    known_legs = wave_now(wave).legs
    tasks: list[Queued] = []
    later: set[str] = set()  # the tasks an entry so far comes after: none of them may be queued from here on, or be the entry
    for entry in cast(list[Any], raw_tasks):
        if not isinstance(entry, dict):
            return f"{path}: a task is an object"
        item = cast(dict[str, Any], entry)
        name = item.get("task")
        what = f"{path}: task {json.dumps(name)}"
        # A NATIVE ENTRY (the header): its worker's transport, its profile's or with none the wave's own, is not cli.
        named: Any = item.get("profile")
        native = (wave.transport != "cli" if "profile" not in item
                  else isinstance(named, str) and named in wave.profiles and wave.profiles[named].transport != "cli")
        takes = (f"takes task and optionally {', '.join(NATIVE_KEYS)}: the driver prepares nothing for it, so prep's flags are yours"
                 " when you launch it" if native else
                 f"takes {', '.join(QUEUED_REQUIRED)} and optionally {', '.join(QUEUED_OPTIONAL)}")
        if unknown := unknown_keys(item, ("task", *NATIVE_KEYS) if native else (*QUEUED_REQUIRED, *QUEUED_OPTIONAL)):
            # A HELD ENTRY (the header). Others name it by its task id, so that must still read.
            if not isinstance(name, str) or not TASK.fullmatch(name) or any(q.task == name for q in tasks):
                return f"{what} {NO_TASK}; it has unknown key(s) {unknown}"
            if name in later:
                return f"{what} {OUT_OF_ORDER}; it has unknown key(s) {unknown}"
            tasks.append(Queued(name, "", "", (), "", (), "", "", native, unknown=f"its queue entry has unknown key(s) {unknown}"
                                f" ({'a native' if native else 'an'} entry {takes})"))
            continue
        if any(key not in item for key in (("task",) if native else QUEUED_REQUIRED)):
            return f"{what} {'is a native entry, which ' if native else ''}{takes}"
        if "inputs" in item and (problem := inputs_problem(item["inputs"])):
            return f"{what}: {problem}"
        if "evidence" in item and (problem := names_problem(item["evidence"])):
            return f"{what}: {problem}"
        lists = {key: item.get(key, []) for key in ("legs", "after", "triage_boxes", "hosts")}
        texts = {key: item.get(key, "") for key in ("task", "profile", "host", "mode", "issue", "source", "tier", "acceptance",
                                                    "reassignment_reason", "stage", "triage")}
        if not all(isinstance(v, str) for v in texts.values()) or not all(
                isinstance(v, list) and all(isinstance(x, str) and x for x in cast(list[Any], v)) for v in lists.values()):
            return f"{what}: its values are text, and legs, after, triage_boxes and hosts lists of text"
        if not TASK.fullmatch(texts["task"]) or any(q.task == texts["task"] for q in tasks):
            return f"{what} {NO_TASK}"
        chosen = wave.profiles.get(texts["profile"])
        if native:
            pass  # no host, so no capacity: the driver only cues it
        elif chosen is None:
            return (f"{what}: profile {texts['profile']!r} is no profile of the wave file (a cli profile's task is launched,"
                    " a native one's cued)")
        among = cast(list[str], lists["hosts"])
        if "hosts" in item and ("host" in item or not among or len(set(among)) != len(among)
                                or not all(WORD.fullmatch(box) for box in among)):
            return f"{what}: hosts is a nonempty list of distinct box names, in place of host"
        if "host" in item and not WORD.fullmatch(texts["host"]):
            return f"{what}: host is a box name; leave it out for the driver to place the task"
        for leg in cast(list[str], lists["legs"]):
            if not WORD.fullmatch(leg):
                return f"{what}: legs is a list of box names, one to an element, not {leg!r}"
            if leg not in known_legs:
                return f"{what}: legs names {leg!r}, which the wave file's legs do not (it has: {', '.join(known_legs) or 'none'})"
        if len(set(lists["legs"])) != len(lists["legs"]):
            return f"{what}: legs names a box twice"
        if texts["issue"] and texts["source"]:
            return f"{what} names both an issue and a source"
        if "tier" in item and texts["tier"] not in TIERS:
            return f"{what}: tier is one of {', '.join(TIERS)}, not {texts['tier']!r}"
        if "acceptance" in item and texts["acceptance"] not in ACCEPTANCES:
            return f"{what}: acceptance is one of {', '.join(ACCEPTANCES)}, not {texts['acceptance']!r}"
        if texts["acceptance"] == "measurement":
            worker_kind = chosen.kind if chosen is not None else wave.kind
            if wave.review_for(worker_kind) is None:
                return f"{what}: acceptance 'measurement' needs a configured reviewer for worker kind {worker_kind!r}"
        if "evidence" in item and wave.review_for(kind := chosen.kind if chosen is not None else wave.kind) is None:
            return f"{what}: evidence needs a configured reviewer for worker kind {kind!r}"
        if "stage" in item and (problem := stage_problem(wave, texts["stage"], bool(texts["source"]))):
            return f"{what}: stage {problem}"
        if "reassignment_reason" in item and not valid_reassignment_reason(texts["reassignment_reason"]):
            return f"{what}: reassignment_reason {REASSIGNMENT_REASON_PROBLEM}"
        if "triage" in item and not valid_reassignment_reason(texts["triage"]):
            return f"{what}: triage (the triage reason wave prep --triage takes) {REASSIGNMENT_REASON_PROBLEM}"
        boxes = cast(list[str], lists["triage_boxes"])
        if "triage_boxes" in item and ("triage" not in item or not boxes or len(set(boxes)) != len(boxes)
                                       or not all(WORD.fullmatch(box) for box in boxes)):
            return f"{what}: triage_boxes is a nonempty list of distinct box names, beside a triage reason only"
        if any(not TASK.fullmatch(dep) for dep in cast(list[str], lists["after"])):
            return f"{what}: after takes task ids ({TASK.pattern})"
        later.update(cast(list[str], lists["after"]))
        if texts["task"] in later:
            return f"{what} {OUT_OF_ORDER}"
        tasks.append(Queued(texts["task"], texts["profile"], texts["host"], tuple(cast(list[str], lists["legs"])), texts["mode"],
                            tuple(cast(list[str], lists["after"])), texts["issue"], texts["source"], native, texts["tier"],
                            texts["reassignment_reason"], texts["acceptance"], texts["stage"], texts["triage"], tuple(boxes),
                            inputs=tuple(item.get("inputs", [])), evidence=tuple(item.get("evidence", [])), hosts=tuple(among)))
    return capacity, tasks


@dataclass(frozen=True)
class Wakes:
    """THE WAKE HISTORY (the header) of one turn: each woken box by its ``box_key``, True once its wake is recorded as
    succeeded. ``rows`` is the endpoint map the keys are read off, "" when no box was woken and it was not read."""

    rows: str
    boxes: dict[str, bool]

    def tried(self, box: str) -> bool:
        return box_key(box, self.rows) in self.boxes

    def unready(self, roster: Sequence[str]) -> list[str]:
        """The roster's entries that are a box whose wake is not known to have succeeded."""
        return [box for box in roster if self.boxes.get(box_key(box, self.rows)) is False]


class LeaseLost(Exception):
    """A gated verb reported an absent or foreign coordinator lease."""


UNSTICK_OUTCOMES = ("landed", "failed", "not-asked", "nothing-assigned", "message-unwritten", "lease-lost")


def assign_status(path: str, rc: int) -> dict[str, Any] | None:
    """``execution assign``'s status file (assign.py, THE STATUS), its known fields read fail-closed: None unless it
    is one object with its four fields and, optionally, ``asleep`` (absent: none), ``alternates`` (absent:
    false), ``windows``, ``queued`` and ``refused`` (absent: none), its ``exit`` this call's status, its ``unstick`` a known outcome, its ``tally`` single lines,
    its ``lease_lost`` a single line, its ``asleep`` distinct single-line box names, its
    ``alternates`` a boolean, its ``queued`` and ``refused`` single-line request ids and its ``windows`` each a ``request`` id, a ``pending``
    boolean, whole ``left`` seconds and single-line ``facts``. A key it does not know, there or in a window, is
    ignored (ludics#2032): assign runs from the served checkout, which can be newer than a running driver."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    status = cast(dict[str, Any], data)
    tally: Any = status.get("tally")
    lines = cast(list[Any], tally) if isinstance(tally, list) else None
    lost: Any = status.get("lease_lost")
    asleep: Any = status.setdefault("asleep", [])
    boxes = cast(list[Any], asleep) if isinstance(asleep, list) else None
    if (boxes is None or not all(isinstance(box, str) and box and box.isprintable() for box in boxes)
            or len(set(boxes)) != len(boxes)):
        return None
    if type(status.setdefault("alternates", False)) is not bool:
        return None
    for key in ("queued", "refused"):
        ids: Any = status.setdefault(key, [])
        if not isinstance(ids, list) or not all(isinstance(i, str) and i and "\n" not in i for i in cast(list[Any], ids)):
            return None
    windows = record_list(status.setdefault("windows", []))
    if windows is None or not all(w.keys() >= {"request", "pending", "left", "facts"} and isinstance(w["request"], str)
                                  and type(w["pending"]) is bool and type(w["left"]) is int
                                  and isinstance(w["facts"], str) and "\n" not in w["facts"] for w in windows):
        return None
    if (not status.keys() >= {"exit", "unstick", "tally", "lease_lost"} or type(status["exit"]) is not int or status["exit"] != rc
            or status["unstick"] not in UNSTICK_OUTCOMES or lines is None
            or not all(isinstance(line, str) and line and "\n" not in line for line in lines)
            or not isinstance(lost, str) or "\n" in lost):
        return None
    return status


@dataclass(frozen=True)
class Worker:
    task: str
    name: str
    box: str
    fields: dict[str, str]
    session: str = ""  # status's session= (a Codex thread id, a Claude session id), read each tick: part of a turn's identity
    count: str = "resumes"  # the status field that numbers its turns (A TURN): ``results`` for a Claude worker


def relay_guards(worker: Worker, turn: int, resumes: str) -> list[str]:
    return [*(["--expect-session", worker.session] if worker.session else []),
            *(["--expect-resumes", resumes] if resumes and resumes.isdigit() else []),
            *(["--expect-results", str(turn)] if worker.count == "results" else [])]


def unstick_argv(worker: Worker, message: str, guard: Sequence[str]) -> list[str]:
    return ["unstick", worker.box, worker.name, *guard, "--message", message]


def last_stage(worker: Worker, entry: dict[str, Any]) -> bool | None:
    """Whether nothing of the planning follows the peer run on this ledger line (THE LAST STAGE, the
    header); None when no record says. It belongs to the recorded planning, even if a replacement has a
    different mode or directory."""
    if entry.get("stage") == "reconciled":
        return True
    mode = entry.get("planning")
    if not mode and worker.fields.get("plan_dir") == str(entry.get("plan_dir", "")):
        mode = worker.fields.get("planning")  # older ledger lines predate the recorded mode
    return mode == "paired" if mode in PAIRED else None


def peer_cleanup(worker: Worker, entry: dict[str, Any], *, resume: bool = False) -> str:
    """What a notice says of step 6: nothing before the last stage, a condition when that is unknown."""
    last = last_stage(worker, entry)
    if last is False:
        return ""
    command = f"`peer-plan.sh clean {shlex.quote(str(entry.get('plan_dir', '')))}`, step 6"
    if last is None:
        return f" If this was paired without critique, clean it once the directory is no longer needed ({command})."
    if resume:
        return f"; that ends its planning, so clean it after the resume ({command})"
    return f" Clean it once no worker or run needs the directory ({command})."


@dataclass(frozen=True)
class PeerOutcome:
    word: bgrun.Word | None
    output: str
    payload: str
    ended: str


@dataclass(frozen=True)
class Turn:
    kind: str  # windows, request, result, review, confirm, handback, plan, reconciled, or other
    why: str = ""  # other, reconciled: what the turn is, for the attention line
    pr: str = ""
    sha: str = ""
    repository: str = ""  # review, confirm: the <owner>/<repo> of a link; "" for a bare number, which is the wave's
    results: tuple[str, ...] = ()  # result, and THE PAIR's review or confirm: each line's JSON
    concluded: str = ""  # THE PAIR: what the worker is owed of its results, once all are concluded
    run: str = ""  # THE PAIR: the review's run directory, on record before the review starts
    markerless: bool = False
    request_text: str = ""  # the assign input when it differs from the saved final


def marker_lines(message: str) -> Iterator[str | None]:
    """THE MARKERS (the header). Keep line positions when excluding a block."""
    fence = ""
    in_request = False
    for line in message.split("\n"):
        if in_request:
            # Assignment validates the worker's JSON verbatim, including malformed payload lines.
            in_request = line.strip() != REQUEST_CLOSE
            yield line
            continue
        boundary = MARKER_FENCE.fullmatch(line)
        if fence:
            if boundary and boundary[1].startswith(fence) and not boundary[2].strip(FENCE_TAIL):
                fence = ""
            yield None
        elif boundary and (boundary[1][0] == "~" or "`" not in boundary[2]):
            fence = boundary[1]
            yield None
        elif MARKER_QUOTE.match(line):
            yield None
        else:
            in_request = line.strip() == REQUEST_OPEN
            yield line


def classify(message: str) -> Turn:
    """THE MARKERS (the header)."""
    original = [line for line in message.split("\n") if line.strip()]
    if not original:
        return Turn("other", "an empty final message")
    marked = list(marker_lines(message))
    positioned = [line.strip() if line is not None else None for line in marked]
    positioned = [line for line in positioned if line != ""]
    lines = [line for line in positioned if line is not None]
    marks = [marker(line) for line in marked if line is not None and line.strip()]  # beside ``lines``
    if PLAN_OPEN in marks and PLAN_CLOSE in marks[marks.index(PLAN_OPEN):]:
        opened = marks.index(PLAN_OPEN)
        closed = opened + marks[opened:].index(PLAN_CLOSE)
        handoff = [token for line in lines[:opened] + lines[closed + 1:] if (token := handoff_token(line))]
        if handoff:
            # A marker beside a plan (PLAN_ESCALATION: the user's question; a request, a review) is one
            # the relay would drop: the turn is the coordinator's, whatever plan it carries.
            return Turn("other", f"a PLAN_READY plan beside another marker ({handoff[0]})")
        return Turn("plan")
    if PLAN_OPEN in lines and PLAN_CLOSE in lines[lines.index(PLAN_OPEN):]:
        return Turn("other", "a PLAN_READY envelope with an indented or padded marker line: save-plan reads both bare, from the first column")
    found: list[Turn] = []
    if "WINDOWS_WITNESS_REQUEST" in lines:
        found.append(Turn("windows"))
    if REQUEST_OPEN in lines:
        request_text = "\n".join(line or "" for line in marked) if None in marked else ""
        found.append(Turn("request", request_text=request_text))
    claimed = [line for line in lines if handoff_token(line) == "EXECUTION_RESULT"]
    results = tuple(m.group(1) for m in (RESULT.fullmatch(line) for line in claimed) if m)
    if len(results) != len(claimed):
        # One result read and another dropped would conclude part of a turn and resume the worker.
        return Turn(
            "other",
            'an EXECUTION_RESULT line that is not `EXECUTION_RESULT {"request_id":"...","run":"/abs/path","exit":0,"observed_sha":"<40-hex>"}` whole on its own line',
        )
    if results:
        found.append(Turn("result", results=results))
    asked = 0
    for n, line in enumerate(lines):
        if ask := ASK.fullmatch(line):
            asked = n
            found.append(Turn("review" if ask.group(1) == "REVIEW" else "confirm", pr=ask.group(3), sha=ask.group(4),
                              repository=ask.group(2) or ""))
    if handoff_token(positioned[0] or "") == "HANDBACK":
        pull = PULL.search("\n".join(lines))
        found.append(Turn("handback", pr=pull.group(1) if pull else ""))
    elif found and any(handoff_token(line) == "HANDBACK" for line in lines):
        # A later HANDBACK beside another marker must never let the other marker execute alone (#1308).
        found.append(Turn("handback"))
    if len(found) == 1:
        # What follows a review marker may be a handoff no form above reads (NEEDS_DESIGN, a cut marker).
        after = [token for line in lines[asked + 1:] if (token := handoff_token(line))]
        if found[0].kind in ("review", "confirm") and after:
            return Turn("other", f"a {found[0].kind} marker with a later {after[0]} line")
        return found[0]
    if len(found) == 2 and found[0].kind == "result" and found[1].kind in ("review", "confirm"):
        # THE PAIR. The token list is the order and the exclusion at once: every handoff line, results first.
        tokens = [token for line in lines if (token := handoff_token(line))]
        if tokens[:-1] == ["EXECUTION_RESULT"] * len(results) and ASK.fullmatch(positioned[-1] or ""):
            return replace(found[1], results=results)
    if found:
        return Turn("other", "a final message with more than one marker: " + ", ".join(t.kind for t in found))
    handoffs = [line for line in lines if handoff_token(line)]
    return Turn("reconciled" if len(handoffs) == 1 and RECONCILED.fullmatch(handoffs[0]) else "other",
                f"no marker this driver answers; the last line starts {original[-1].split()[0][:40]!r}", markerless=not handoffs)


def rows_of(doc: dict[str, Any]) -> list[tuple[str, dict[str, str]]]:
    """The board's rows as (task, fields), a row with no fields object left out."""
    out: list[tuple[str, dict[str, str]]] = []
    tasks: Any = doc.get("tasks")
    for row in cast(list[Any], tasks) if isinstance(tasks, list) else []:
        raw: Any = cast(dict[str, Any], row).get("fields") if isinstance(row, dict) else None
        if isinstance(raw, dict):
            out.append((str(cast(dict[str, Any], row).get("task")), {str(k): str(v) for k, v in cast(dict[Any, Any], raw).items()}))
    return out


def workers_of(doc: dict[str, Any]) -> list[Worker]:
    """WHO IT SERVES (the header)."""
    out: list[Worker] = []
    for task, fields in rows_of(doc):
        word = state_word(fields.get("state", ""))
        if fields.get("transport") != "cli" or fields.get("kind") not in SERVED or not fields.get("worker") or not fields.get("agent_host"):
            continue
        if word is None or word == "pending" or word in DONE_STATES:
            continue
        out.append(Worker(task, fields["worker"], fields["agent_host"], fields,
                          count="results" if fields.get("kind") == "claude" else "resumes"))
    return out


def unmarked(message: str) -> bool:
    """THE BURIED MARKER (the header): an empty message, or one with no handoff line."""
    return not message.strip() or classify(message).markerless


def waits_for_go(worker: Worker) -> bool:
    """A PLAN GATE (the header): the row says that the worker has no GO yet."""
    return worker.fields.get("plan_gate") == PLAN_GATE_WAITING


def status_of(worker: Worker, out: str) -> tuple[str, str, int | None, re.Match[str] | None]:
    """``status``'s output read: the state, the session, the turn (None: a status line whose counter
    this driver cannot read) and the line's match. The status line is the output's last line
    (``--tree`` and ``--slots`` print theirs before it)."""
    line = substitution(out).splitlines()[-1] if out.strip() else ""
    read = STATUS.match(line)
    state = read.group(1) if read else (line.split() or [""])[0]
    if read is None:
        # A line STATUS does not read names no turn; only a gone worker's own line (UNKNOWN: never
        # launched here) is read at turn 0, of no session, for either kind.
        return state, "", 0 if worker.count == "resumes" or state in GONE else None, None
    counter = read.group(4) if worker.count == "results" else (read.group(3) or "0")
    return state, read.group(2), int(counter) if counter is not None and counter.isdigit() else None, read


def stall_mark(session: str, turn: int, line: str) -> dict[str, Any] | None:
    """A STALL's MARK (the header) of a status line, or None for a line whose stream or worktree does
    not read."""
    stream, tree = STREAM.search(line), WORKTREE.search(line)
    if stream is None or tree is None:
        return None
    return {"session": session, "count": turn, "events": int(stream.group(1)),
            "head": tree.group(1), "dirty": int(tree.group(2)), "branch": tree.group(3)}


def stall_key(worker: Worker) -> str:
    """A STALL's clock key: the task and its worker (the session is in the mark)."""
    return f"{worker.task} {worker.name}"


def record_waits(record: dict[str, Any], own: Collection[str]) -> bool:
    """A STALL's registry exemptions: a record a window suspends, unless that window is one of the
    worker's ``own`` request ids; or an open one with a deadline still left: the worker's own
    measurement, on any box, until that deadline (the listing is ``--active``; a concluded record
    explains nothing whatever it carries)."""
    left = record.get("deadline_left")
    if record.get("state") == "suspended":
        return record.get("suspended_by") not in own
    return record.get("state") != "concluded" and type(left) is int and left > 0


@dataclass(frozen=True)
class RegistrySnapshot:
    records: list[dict[str, Any]] | None
    blocked: dict[str, dict[str, str]]  # canonical launch host -> window request -> holder facts

    @classmethod
    def read(cls, done: Done) -> "RegistrySnapshot":
        try:
            data = as_object(json.loads(done.out)) if done.rc == 0 else None
        except ValueError:
            data = None
        if data is None:
            return cls(None, {})
        records = record_list(data.get("records"))
        blocked: dict[str, dict[str, str]] = {}
        for window in records or []:
            host = field(window, "request", "execution_host")
            if window.get("window") is True and isinstance(host, str):
                blocked.setdefault(host, {})[str(window.get("request_id"))] = holder_facts(window)
        for mark in record_list(data.get("pending")) or []:
            host, identity = mark.get("box"), mark.get("id")
            # live_pending checks expiry and box only. The ID goes into the UTF-8 attention log.
            if isinstance(host, str) and isinstance(identity, str) and REQUEST_ID.fullmatch(identity):
                # An opening can leave its mark behind. Prefer the actual deadline in that case.
                blocked.setdefault(host, {}).setdefault(identity, pending_facts(mark))
        return cls(records, blocked)


def past_launch(last: dict[str, Any] | None, row: dict[str, str] | None, ends: tuple[str, ...]) -> bool:
    """A queued task whose row is past ``pending``, or whose last ``launch`` line's status is one of ``ends``."""
    return (last is not None and last.get("status") in ends) or (
        row is not None and state_word(row.get("state", "")) != "pending")


def slots_held(doc: dict[str, Any]) -> dict[str, int]:
    """THE QUEUE's capacity count: for each host, the wave's CLI rows that hold a slot there. That is
    every CLI row of ANY kind that is not ``pending`` and not done, whether or not this driver answers
    its turns (a row of a kind it does not serve, or with no worker yet, fills a slot too), and a row whose state it cannot read counts:
    an unreadable row frees no slot."""
    held: dict[str, int] = {}
    for _, fields in rows_of(doc):
        word = state_word(fields.get("state", ""))
        if fields.get("transport") == "cli" and fields.get("agent_host") and word != "pending" and word not in DONE_STATES:
            held[fields["agent_host"]] = held.get(fields["agent_host"], 0) + 1
    return held


def open_review_in(ledger: Sequence[dict[str, Any]], worker: Worker, turn: int) -> dict[str, Any] | None:
    """A Claude worker's earlier turn whose review or peer plan relay still runs: its count moved past
    it (a turn the worker began on its own), which no reading of the current count would find. Shared by
    ``Driver.open_review`` and ``wavedeliver.cmd_deliver``."""
    if worker.count != "results":
        return None
    lasts: dict[int, dict[str, Any]] = {}
    for e in ledger:
        if (e.get("task") == worker.task and e.get("worker") == worker.name and e.get("session") == worker.session
                and e.get("count") == worker.count and type(e.get("turn")) is int and 0 <= e["turn"] < turn):
            lasts[e["turn"]] = e
    pending = [e for _, e in sorted(lasts.items()) if e.get("status") in OPEN_RUNS]
    return pending[0] if pending else None


def owned(record: dict[str, Any], wave: str, worker: str) -> bool:
    return field(record, "request", "wave") == wave and field(record, "request", "worker") == worker


def answers(record: dict[str, Any], sha: str, status: object) -> bool:
    """A RECORD ALREADY CONCLUDED (the header): whether its verdict is this result's."""
    verdict = record.get("verdict")
    return (record.get("observed_sha") == sha and verdict != "not-launched"
            and (type(status) is not int or (status == 0) == (verdict == "pass")))


class Driver:
    def __init__(self, cfg: Config, wave: Wave) -> None:
        self.cfg, self.wave = cfg, wave
        self.script = shim(cfg)
        self.gated_shim = replace(cfg, lease_loss_status=LEASE_LOST_STATUS).shim_command()
        self.ledger_path = self.path("logs", "drive.jsonl")
        self.ledger: list[dict[str, Any]] = []
        self.queue_refusal = ""  # the queue's refusal last said, so it is said once
        self.queue_missing: dict[str, tuple[str, ...]] = {}  # each task's missing prerequisites last told
        self.held_told: dict[str, str] = {}  # A HELD ENTRY (the header): each one's unknown keys last told
        self.names_told: dict[str, str] = {}  # A TAKEN NAME and AN UNRESOLVED ENTRY (the header): what each entry was last told
        self.prep_told: dict[str, str] = {}  # each prepared task's difference from its entry last told (THE QUEUE, the header)
        self.triage_told: dict[str, str] = {}  # each triage entry's wait last told (A TRIAGE ENTRY, the header)
        self.drain_told: dict[str, str] = {}  # each refused task's drained box(es) last told (A DRAINED BOX, the header)
        self.legs_told: set[tuple[str, str]] = set()  # independent drains can come and go on the same task
        self.shut: dict[str, float] = {}  # THE PLACEMENT AT LAUNCH: each box no task is placed on, and until when
        self.shut_told: dict[str, str] = {}  # ...and why, as last told
        self.closed_told: set[str] = set()  # THE CPU PLACES: each box with none, once told
        self.own_told = ""  # the coordinator's own checkout's refusal last told, whichever task's launch met it
        self.asleep: set[str] = set()  # only an unreachable probe can justify a wake
        self.unread: dict[str, str] = {}  # THE FILL: this pass's stale tasks whose box did not answer, and the box
        self.unread_told: dict[str, str] = {}  # ...and each task's such box as last told, across passes
        self.wake_told: dict[str, str] = {}
        self.drifts: dict[str, str] = {}  # THE DRIVER'S CONFIG: each drifted task's difference
        self.drift_told: set[str] = set()  # ...and the differences told, each once whatever the tasks it holds
        self.halt: tuple[int, str] | None = None  # ``halted``'s exit and a standing halt's generation (A TRIAGE ENTRY), once a tick
        self.admitted: bool | None = None  # this round's one read of launches not halted and THE GATE open, made when first wanted
        self.awaiting_go: list[tuple[Worker, int, str]] = []  # A PLAN GATE: this round's (worker, turn, saved message)
        self.gate_refusal, self.gate_next = "", 0.0  # THE GATE's refusal last told, and when it is read again
        self.gate_pending_tip: str | None = None
        self.gate_pending_since = 0.0
        self.gate_pending_told = False
        self.gate_idle_since: float | None = None
        self.deliver_refusals: dict[str, tuple[int, int, str]] = {}  # corrupt deliveries/*.json told once per signature
        self.stall_path = self.path("logs", "drive.stall")
        self.stalls: dict[str, dict[str, Any]] = {}  # A STALL's clocks, loaded each round
        self.busy_path = self.path("logs", "drive.busy")
        self.busy: dict[str, dict[str, Any]] = {}  # A STALL's CPU samples (stalltree.py), loaded each round
        self.tree: Tree | None = None  # the last ``status --tree`` reading's tree (None: unread)
        self.listed: RegistrySnapshot | None = None
        self.relay_guard: list[str] = []  # the --expect-* guards of the worker reading this tick (PAIRED PLANNING)

    def path(self, *parts: str) -> str:
        return os.path.join(self.wave.directory, *parts)

    def turn_file(self, worker: Worker, turn: int, suffix: str) -> str:
        """A file of one turn under ``msgs/``, named by the turn's whole identity (A TURN, the header):
        a worker launched in a task's place never reads, or is resumed with, its predecessor's file."""
        session = re.sub(r"[^A-Za-z0-9._-]", "_", worker.session) or "nosession"
        return self.path("msgs", f"{worker.task}.{worker.name}.{session}.{turn}.{suffix}")

    # --- the ledger and the lines -----------------------------------------------------------------

    def load(self) -> None:
        self.ledger = read_jsonl(self.ledger_path)  # a torn last line: the step is taken again, and each step is a re-read

    def turn_lines(self, worker: Worker, turn: int) -> list[dict[str, Any]]:
        """The ledger's lines of this turn of this worker's session, in order."""
        return [e for e in self.ledger
                if e.get("task") == worker.task and e.get("worker") == worker.name and e.get("session") == worker.session
                and e.get("turn") == turn and e.get("count", "resumes") == worker.count]

    def last(self, worker: Worker, turn: int) -> dict[str, Any] | None:
        mine = self.turn_lines(worker, turn)
        return mine[-1] if mine else None

    def bounded(self, text: str) -> str:
        """A record's text (A WHOLE REFUSAL, the header): itself, or a runaway one cut in the middle, since what
        to do stands at its end. The file is named by its content, so a retried refusal keeps one."""
        if len(text) <= TEXT_BOUND:
            return text
        path = self.path("logs", "drive-texts", hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16] + ".txt")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_atomically(path, text)
        return (f"{text[:TEXT_BOUND - TEXT_TAIL]} [... cut here: {len(text) - TEXT_BOUND} of {len(text)} characters;"
                f" the whole text is {path} ...] {text[-TEXT_TAIL:]}")

    def note(self, worker: Worker, turn: int, kind: str, status: str, text: str, **more: Any) -> None:
        # A Claude turn's line is tagged with its counter (A TURN): the untagged lines are numbered by resumes.
        tag = {} if worker.count == "resumes" else {"count": worker.count}
        text = self.bounded(text)
        entry = {"at": utc_now(), "task": worker.task, "worker": worker.name, "session": worker.session, "turn": turn,
                 **tag, "kind": kind, "status": status, "note": text, **more}
        append_line(self.ledger_path, entry)
        self.ledger.append(entry)
        if status != "attention":
            shown = text if len(text) <= LINE_WIDTH else f"{text[:LINE_WIDTH]} ... (whole in {self.ledger_path})"
            self.say(f"DRIVE {worker.task} {label(turn)}: {kind} {status}: {shown}")

    def attention(self, worker: Worker, turn: int, kind: str, why: str, file: str = "", **more: Any) -> None:
        """The coordinator is told first, and the turn made final after: a driver that dies between
        the two tells it again on its restart, never not at all."""
        self.tell(worker, turn, why, file)
        self.note(worker, turn, kind, "attention", why, file=file, **more)

    def tell(self, worker: Worker, turn: int, why: str, file: str = "", stall: str = "", *, launch_window: str = "",
             plan_gate: str = "", codex_login: str = "") -> None:
        """The attention line itself, with no ledger entry: what must reach the coordinator before a
        step that would stop this turn from being read again (a resume, a close). ``stall``: A
        STALL's identity, kept on the record (STALL ONCE); ``plan_gate``: A PLAN GATE's; ``codex_login``:
        THE CODEX LOGIN's box."""
        extra = {"session": worker.session} if worker.session else {}
        why = self.bounded(why)
        append_line(self.path("logs", "attention.jsonl"),
                    {"at": utc_now(), "task": worker.task, "turn": turn, **extra, "why": why, "file": file,
                     **({"stall": stall} if stall else {}), **({"launch_window": launch_window} if launch_window else {}),
                     **({"plan_gate": plan_gate} if plan_gate else {}), **({"codex_login": codex_login} if codex_login else {})})
        sid = f" session={worker.session}" if worker.session else ""
        self.say(f"DRIVE ATTENTION {worker.task} {label(turn)}{sid}: {why}" + (f" ({file})" if file else ""))

    def tell_queue(self, why: str) -> None:
        """A refused queue file's attention record (THE QUEUE, the header): the heartbeat wakes on it.
        The ``DRIVE QUEUE REFUSED`` line already said it, so this writes the record alone."""
        append_line(self.path("logs", "attention.jsonl"),
                    {"at": utc_now(), "task": "queue.json", "turn": LAUNCH, "why": why, "file": self.path("queue.json")})

    def attention_records(self) -> list[dict[str, Any]]:
        return read_jsonl(self.path("logs", "attention.jsonl"))

    def tell_window(self, box: str, identity: Any, why: str, **facts: Any) -> None:
        append_line(self.path("logs", "attention.jsonl"),
                    {"at": utc_now(), "task": one_line(box), "turn": WINDOW, "why": why, "file": "", "window": identity, **facts})
        self.say(f"DRIVE ATTENTION {one_line(box)} {label(WINDOW)}: {why}")

    def windows(self) -> None:
        """A LONG WINDOW and A LEG THAT ENDED share the round's read, but have different audiences."""
        def names(held: list[dict[str, Any]]) -> str:
            return ", ".join(one_line(f"{field(r, 'request', 'worker')} of {field(r, 'request', 'wave')} ({r.get('request_id')})")
                             for r in held)

        records = self.outstanding() or []
        for window in records:
            if window.get("window") is not True:
                continue
            identity, owner = window.get("request_id"), field(window, "request", "wave")
            box = str(field(window, "request", "execution_host"))
            age, attempt = window.get("leg_ended_ago"), window.get("leg_attempt")
            if (owner == self.wave.wave and type(age) is int and age >= LEG_RESULT_WAIT and isinstance(attempt, str)
                    and not any(a.get("window") == identity and a.get("leg_attempt") == attempt for a in self.attention_records())):
                suspended = [r for r in records if r.get("state") == "suspended" and r.get("suspended_by") == identity]
                impact = f", suspending {names(suspended)}" if suspended else ""
                self.tell_window(box, identity, f"{holder_facts(window)}: its leg ended {age // 60} min ago and the window is"
                                 f" still open{impact}. Check the run and recover the worker's EXECUTION_RESULT.", leg_attempt=attempt)
            deadline = window.get("deadline")
            if type(deadline) is int and deadline <= self.wave.window_attention:
                continue
            held = [r for r in displaced_workers(records, box, owner, field(window, "request", "worker"))
                    if r.get("suspended_by") == identity and self.wave.wave in (owner, field(r, "request", "wave"))]
            if not held:
                continue
            told = {i for record in self.attention_records() if record.get("window") == identity for i in record.get("suspended", [])}
            fresh = [r for r in held if r.get("request_id") not in told]
            if not fresh:
                continue
            why = (f"{holder_facts(window)}, suspends {names(fresh)}: their batches on {one_line(box)} cannot run until it concludes, so move"
                   " them to another box or end the measurement (said once per reservation)")
            self.tell_window(box, identity, why, suspended=[r.get("request_id") for r in fresh])

    def say(self, line: str) -> None:
        cli.say(line)
        with open(self.path("logs", "drive.log"), "a", encoding="utf-8") as f:
            f.write(f"{utc_now()} {line}\n")

    def call(self, *args: str, timeout: float | None = None, gated: bool = False) -> Answer:
        """Run a fleet verb, requesting the distinct lease status only for gated calls."""
        if args[0] in ("execution", "board", "wave"):
            self.listed = None  # an assignment, a conclusion, a close or a launch moves the registry past the round's listing
        command = self.gated_shim if gated else [self.script]
        rc, out, err = execute([*command, *args], timeout)
        if gated and rc == LEASE_LOST_STATUS:
            cli.emit(substitution(out))
            verb = " ".join(args[:2]) if args[0] in ("board", "execution", "wave") else args[0]
            raise LeaseLost(f"{verb} exit {rc}")
        return Answer(rc, out, err)

    # --- one worker, one tick ---------------------------------------------------------------------

    def reading(self, worker: Worker, tree: bool = False,
                timeout: float | None = None) -> tuple[str, str, int | None, re.Match[str] | None] | None:
        """One ``status`` read: the state, the session, the turn (None: a status line whose counter this
        driver cannot read) and the line's match; None when the box did not answer. ``tree``: read with
        ``--tree``, its tree kept in ``self.tree`` for A STALL."""
        done = self.call("status", worker.box, worker.name, *(["--tree"] if tree else []), timeout=timeout)
        self.tree = None
        if done.rc in (4, 124):
            return None
        if tree:
            self.tree = parse_tree(done.out)
        return status_of(worker, done.out)

    def tick(self, worker: Worker) -> None:
        got = self.reading(worker, tree=True)
        if got is None:
            return  # the box did not answer: next tick
        state, session, turn, read = got
        if RETURNED.fullmatch(state) or state in GONE:
            self.stalls.pop(stall_key(worker), None)  # A STALL: a turn that ended or is gone starts no stall
            self.busy.pop(stall_key(worker), None)
        elif turn is not None and read is not None:
            self.stall(worker, session, turn, read.string.rstrip("\n"))
        if state == WORKING or turn is None:
            return  # a running turn, or a Claude status line with no readable results=: next tick
        worker = replace(worker, session=session)
        # PAIRED PLANNING's relay is sent only to the session and count this reading saw (unstick's
        # --expect-* guards, as wave deliver's): a replacement or a turn begun since refuses it.
        counted = read.group(3) if read is not None else ""
        self.relay_guard = relay_guards(worker, turn, counted)
        last = self.last(worker, turn)
        earlier = self.open_review(worker, turn)
        if earlier is not None and earlier.get("status") == SENDING:
            self.collect(worker, int(earlier["turn"]), earlier)  # told, and final: this turn is then read as any
            earlier = self.open_review(worker, turn)
        if earlier is not None and RETURNED.fullmatch(state) and (state != "IDLE" or self.replied(read)):
            # A REVIEW OUTRUN (the header): the newer turn's message kept and handed up, then the review collected.
            if last is None or last.get("status") not in FINAL:
                read_log = self.confirmed(worker, turn)
                if read_log is None:
                    return
                kept = self.turn_file(worker, turn, "md") if read_log.rc == 0 else ""
                if kept:
                    write_atomically(kept, read_log.out)
                k = int(earlier["turn"])
                which = label(turn) if turn == k + 1 else f"turns {k + 1} to {turn}"
                owner = "review" if earlier.get("status") in OPEN_REVIEW else "peer plan relay"
                self.attention(worker, turn, "turn", f"{which} ended while the {owner} {label(k)} asked for still runs: the {owner}'s"
                                                     " answer is still sent; " + (f"{label(turn)}'s message is kept, and is yours" if kept
                                                                                 else f"{label(turn)} has no final message ("
                                                                                 f"{refusal_of(read_log)})"), kept)
            return self.collect(worker, int(earlier["turn"]), earlier)
        if (worker.count == "results" and last is not None
                and (last.get("status") == "answered" or self.delivered_at(worker, turn))
                and (state in GONE or state.startswith("EXITED("))):
            # A TURN THAT DIED (the header): answered, and the process gone with no result since.
            what = (" its CLI outlived its tmux session and may still run the turn the answer started; `unstick --kill`"
                    " resumes it in a new session" if state == "ORPHANED" else
                    " the turn the answer started died; read its log, then resume it by hand")
            return self.attention(worker, turn, "state", f"the worker is {state} on {worker.box} after {label(turn)} was answered,"
                                                         f" and no turn has ended since:{what}")
        if last is not None and last.get("status") in FINAL:
            if waits_for_go(worker) and RETURNED.fullmatch(state) and (state != "IDLE" or self.replied(read)):
                message = self.turn_file(worker, turn, "md")
                if last.get("status") == "attention" and last.get("file") == message and self.ended_for_go(worker, turn, message):
                    self.awaiting_go.append((worker, turn, message))
            return
        if state in GONE:
            peer = (f"; its peer run {last.get('run')} is still open: stop it (`bg-run.sh stop`) or relay it by hand"
                    if last is not None and last.get("status") in OPEN_PLAN else "")
            return self.attention(worker, turn, "state", f"the worker is {state} on {worker.box}, no returned turn{peer}")
        if not RETURNED.fullmatch(state):
            return  # a status line that is no state's (a transient failure): read again next tick
        if worker.count == "results" and state == "IDLE" and not self.replied(read):
            return  # a message the CLI has not echoed yet: this idle turn is not its reply
        if last is not None and last.get("status") in OPEN_RUNS:
            return self.collect(worker, turn, last)
        if last is not None and last.get("status") == WAKING:
            return self.collect_wake(worker, turn, last)
        if last is not None and last.get("status") == RELAYING:
            return self.attention(worker, turn, "plan", "a peer plan relay may have been sent before the driver stopped (its line"
                                                        " says relaying): check the worker before resuming it", stage=last.get("stage", ""))
        if last is not None and last.get("status") == "retry" and now() < float(last.get("next", 0)):
            return
        ended = self.call("attach", worker.box, worker.name, timeout=ATTACH_WAIT)
        if ended.rc in (4, 124):
            return  # the box did not answer, or the worker runs again: next tick
        verdict = substitution(ended.out).splitlines()[-1] if ended.out.strip() else ""
        if not verdict.startswith("DONE ") and not (worker.count == "results" and verdict.startswith("IDLE ")):
            return self.attention(worker, turn, "turn", f"the turn did not complete: {verdict or refusal_of(ended, f'attach exit {ended.rc}')}")
        message = self.turn_file(worker, turn, "md")
        if worker.count == "results":
            # THE RE-READ (the header): the message is turn n's only if the count still says n.
            got_log = self.confirmed(worker, turn)
            if got_log is None:
                return
            read_log = got_log
        else:
            read_log = self.call("log", worker.box, worker.name, "--last-result")
            if read_log.rc == 4:
                return
        if read_log.rc != 0:
            return self.attention(worker, turn, "turn", f"the turn ended with no final message ({refusal_of(read_log)})")
        write_atomically(message, read_log.out)
        what = classify(read_log.out)
        if worker.count == "results" and turn > 1 and unmarked(read_log.out):
            found = self.buried(worker, turn, read_log.out)
            if found is None:
                return
            earlier_turn, text = found
            if earlier_turn:
                late = self.turn_file(worker, turn, "late.md")
                write_atomically(late, read_log.out)
                write_atomically(message, text)
                what = classify(text)
                if last is None:  # said once, not at each retry
                    self.say(f"DRIVE {worker.task} {label(turn)}: no marker in its message ({late}); reading {label(earlier_turn)}'s,"
                             " the only one since the last message sent")
            else:
                what = replace(what, why=what.why + text)
        match what.kind:
            case "windows":
                self.attention(worker, turn, "windows", "Windows witness needs the coordinator; no execution assign attempted", message)
            case "request":
                if what.request_text:
                    message = self.turn_file(worker, turn, "request.md")
                    write_atomically(message, what.request_text)
                self.assign(worker, turn, message, last)
            case "result":
                self.conclude(worker, turn, message, what)
            case "review" | "confirm":
                self.ask(worker, turn, message, what)
            case "handback":
                self.handback(worker, turn, message, what)
            case "plan":
                self.plan(worker, turn, message)
            case "reconciled" if waits_for_go(worker):
                self.await_go(worker, turn, "turn", "the plan is reconciled", message)
            case _:
                if what.markerless and worker.fields.get("kind") == "gemini":
                    self.reprompt(worker, turn, message, what.why, last)
                else:
                    self.attention(worker, turn, "turn", what.why, message)

    def halt_read(self) -> tuple[int, str]:
        if self.halt is None:
            done = self.call("halted")
            found = HALT_LINE.match(done.out) if done.rc == 1 else None
            self.halt = (done.rc, found.group(1) if found else "")
        return self.halt

    def admits(self, slot: Worker) -> bool:
        """Launches not halted and THE GATE open: one read a round, for the queue and A PLAN GATE alike."""
        if self.admitted is None:
            self.admitted = self.halt_read()[0] == 0 and self.gate_open(slot)
        return self.admitted

    def ended_for_go(self, worker: Worker, turn: int, message: str) -> bool:
        """A PLAN GATE (the header): the turn's saved final message is one that waits for GO."""
        try:
            kind = classify(read_text(message)).kind
        except (OSError, ValueError):
            return False
        return kind == "reconciled" or kind == "plan" and self.planning(worker, turn)[1] not in PAIRED

    def await_go(self, worker: Worker, turn: int, kind: str, what: str, message: str, **more: Any) -> None:
        """A PLAN GATE (the header): the turn that waits for GO, told as the coordinator's."""
        self.attention(worker, turn, kind, f"{what}, and the worker waits for GO (plan_gate={PLAN_GATE_WAITING}): the plan is yours to"
                                           " read, a line tells you when the launch gate is open, and this driver sends no GO",
                       message, **more)

    def plan_gates(self) -> None:
        """A PLAN GATE (the header): each wait for GO told once, when launches are not halted and THE GATE is open."""
        main = self.wave.vars.get("MAIN")
        if not self.awaiting_go or not main:
            return
        told = {record.get("plan_gate") for record in self.attention_records()}
        for worker, turn, plan in self.awaiting_go:
            identity = f"{worker.task} {worker.name} {worker.session} {turn}"
            if identity in told or self.delivered_at(worker, turn):  # read here: this round's deliveries follow the ticks
                continue
            record = self.prepared(worker.task)
            read, own = (self.wave.repository, main), (record.repository, record.main) if record is not None else None
            if own in (None, read):
                if not self.admits(Worker(worker.task, "", worker.box, {})):
                    continue
                gate = "the launch gate is open"
            else:
                gate = f"this driver does not read the launch gate the task was prepared for (it reads {read[1]} of {read[0]})"
            repository, branch = own or read
            command = shlex.join(["fleet-worker.sh", "gate", "--target-repo", repository, "--base-branch", branch])
            self.tell(worker, turn, f"{gate}, and the plan-first worker waits for GO. When you approve its plan and"
                                    f" what the task waited on has merged: `{command}`, `GO_IMPLEMENT <the SHA of its tip line>` to {worker.box} {worker.name} with"
                                    f" unstick, then `board set {self.wave.wave} {worker.task} plan_gate=go`", plan, plan_gate=identity)

    def open_review(self, worker: Worker, turn: int) -> dict[str, Any] | None:
        return open_review_in(self.ledger, worker, turn)

    # --- A STALL (the header) ---------------------------------------------------------------------

    def stall(self, worker: Worker, session: str, turn: int, line: str) -> None:
        """A RUNNING worker's status line read for A STALL: its clock moved, and the coordinator told
        once when the stream and the worktree stood still past the bound with no wait explaining it."""
        key, at, bound = stall_key(worker), now(), self.wave.cli_stall
        if (sample := busy_step(self.busy.get(key), self.tree, at)) is not None:
            self.busy[key] = sample  # THE BUSY STEP, on every RUNNING read whatever its other fields
        stream, tree, mark = STREAM.search(line), WORKTREE.search(line), stall_mark(session, turn, line)
        if stream is None or tree is None or mark is None:
            return  # not judged: an unreadable quiet time or worktree, and the clock kept
        prev = self.stalls.get(key)

        def step(flight: bool) -> dict[str, Any]:
            # An explained wait holds the clock off (the quiet worker's run in flight), and a wall
            # clock that ran back restarts it; neither re-arms a stall already told on this mark:
            # only movement does.
            entry = clock_step(prev, mark, flight, at)
            if prev is not None and prev["mark"] == mark and prev["woke"]:
                entry["woke"] = True
            self.stalls[key] = entry
            return entry

        def waits(owned: list[dict[str, Any]] | None) -> bool:
            own = {str(r.get("request_id")) for r in owned or []}
            return any(record_waits(r, own) for r in owned or [])

        if prev is not None and prev["flight"]:
            # The read after an explained wait: the registry is read again (a window or a deadline
            # that still holds keeps the clock off), and the first clear read starts the interval.
            if waits(self.owned_records(worker)):
                step(True)
            else:
                step(False)["since"] = at
            return
        entry = step(False)
        quiet, since = int(stream.group(2)), float(entry["since"])
        if entry["woke"]:
            return
        # THE CPU-BOUND CHILD (the header): a child busy all along brings the bound in.
        cpu = self.wave.cli_cpu_stall
        busy = busy_for(self.busy.get(key), self.tree, cpu) if quiet >= cpu and at - since >= cpu else []
        due = quiet >= bound and at - since >= bound
        if not busy and not due:
            return
        owned = self.owned_records(worker)
        if waits(owned):
            step(True)
            return
        holds, again, later = self.slots(worker)
        if again is not None:
            # THE DECIDING READ (the header): the status printed after the slots is the newer reading.
            state2, session2, turn2, read2 = again
            if RETURNED.fullmatch(state2) or state2 in GONE:
                self.stalls.pop(key, None)  # it returned or went meanwhile: no stall, as tick drops it
                self.busy.pop(key, None)
                return
            mark2 = stall_mark(session2, turn2, read2.string) if turn2 is not None and read2 is not None else None
            if mark2 is not None and mark2 != mark:
                self.stalls[key] = clock_step(entry, mark2, False, now())  # its movement starts the clock again
                return
            stream2 = STREAM.search(read2.string) if read2 is not None else None
            if state2 != WORKING or mark2 is None or stream2 is None:
                return  # a reading that does not show it running with a readable MARK: the next poll judges
            quiet = min(quiet, int(stream2.group(2)))  # a stream write that left the count as it was
        # A busy child is judged in the tree read AFTER the slots (``later``): one that ended, or whose
        # slot was released with it, in between is not credited outside any slot.
        judged = later if later is not None else self.tree
        alive = {p.key: p for p in judged.procs} if judged is not None else {}
        outside = [b for b in busy if quiet >= cpu and judged is not None and b.proc.key in alive
                   and (holds is None or not in_slot(alive[b.proc.key], judged, holds))]
        if due and quiet < bound and not outside:
            return  # the newer reading's quiet is under the bound
        if outside:
            child = max(outside, key=lambda b: b.through - b.since)
            said = (f"pid {child.proc.pid} ({shlex.quote(child.proc.args[:120])}) has used {child.share:.0%} of a CPU"
                    f" for {int(child.through - child.since) // 60}m outside any slot ("
                    + ("no confirmed slot holder is its ancestor" if holds is not None
                       else "the box's slots did not read, so none was ruled out") + ")")
        elif not due:
            return  # every busy child runs in a slot: the hour is still the bound
        else:
            # THE OWN HOLD (the header): explained now, so read again next poll, the clock running on.
            hold, said = (own_hold(holds, self.worker_checkout(worker), bound) if holds is not None
                          else (None, "the box's slots did not read, so a slot batch of its checkout is unchecked"))
            if hold is not None:
                return
        identity = f"{key} since={since!r} {json.dumps(mark, sort_keys=True)}"  # this interval's, not the mark's alone
        if not self.told_stall(worker, identity):
            # STALL ONCE: the record carries the stall's identity, so a driver stopped between this
            # line and the saved clock finds it on its restart and does not tell it again.
            registry_said = ("no open execution request of its with a deadline left and no other worker's window suspending it"
                             if owned is not None else "the registry did not answer, so a window or a request's deadline is unchecked")
            self.tell(replace(worker, session=session), turn,
                      f"RUNNING and stalled on {worker.box}: stream quiet {quiet // 60}m (last={stream.group(3)}), head"
                      f" {tree.group(1)} with {tree.group(2)} dirty path(s) and its events unchanged across this driver's"
                      f" reads for {int(at - since) // 60}m; {said}; {registry_said}: read `fleet-worker.sh status"
                      f" {shlex.quote(worker.box)} {shlex.quote(worker.name)} --tree --slots`; a batch its checkout's"
                      f" confirmed slot holds is held off to its --deadline, else for {bound // 60}m of its hold"
                      " (said once per stall)",
                      stall=identity)
        entry["woke"] = True
        save_quiet(self.stall_path, self.stalls)

    def slots(self, worker: Worker) -> tuple[list[Hold] | None, tuple[str, str, int | None, re.Match[str] | None] | None,
                                              Tree | None]:
        """A STALL's deciding read (``status --slots --tree``): the box's confirmed holds (None unread:
        the box did not answer, or its listing did not run), then the status and the tree read AFTER
        them (each None when it did not read), so a worker that moved, returned or lost its busy
        child meanwhile is not told on the earlier read."""
        done = self.call("status", worker.box, worker.name, "--slots", "--tree")
        if done.rc == 4:
            return None, None, None
        return parse_slots(done.out), status_of(worker, done.out), parse_tree(done.out)

    @staticmethod
    def worker_checkout(worker: Worker) -> str:
        """THE OWN HOLD's checkout: the board row's ``worktree``, which a launch records resolved, as
        the slot resolves a batch's ``--own-checkout`` into its record."""
        return worker.fields.get("worktree", "")

    def told_stall(self, worker: Worker, identity: str) -> bool:
        """Whether ``logs/attention.jsonl`` already holds this stall's line (STALL ONCE)."""
        return any(r.get("task") == worker.task and r.get("stall") == identity for r in self.attention_records())

    def snapshot(self) -> RegistrySnapshot:
        """One bounded read for stalls, placement and long windows. Cache even a failed read until
        the next round or a call of the driver's own that may have moved the registry (``call``)."""
        if self.listed is None:
            done = listing(self.cfg, None, {"active": True, "compact": True, "pending": True}, timeout=REGISTRY_WAIT)
            self.listed = RegistrySnapshot.read(done)
        return self.listed

    def outstanding(self) -> list[dict[str, Any]] | None:
        """Active execution records alone. Pending marks never suspend a worker."""
        return self.snapshot().records

    def owned_records(self, worker: Worker) -> list[dict[str, Any]] | None:
        """The worker's outstanding execution records, this wave's and its name's exactly, off the
        round's one read (``outstanding``); None unread."""
        records = self.outstanding()
        if records is None:
            return None
        return [r for r in records if owned(r, self.wave.wave, worker.name)]

    def delivered_at(self, worker: Worker, turn: int) -> bool:
        """True when a deferred delivery answered this Claude turn and no later state-attention reported it."""
        answered = False
        for e in self.ledger:
            if (e.get("task") == worker.task and e.get("worker") == worker.name
                    and e.get("session") == worker.session and e.get("count", "resumes") == worker.count):
                if e.get("turn") == DELIVER and e.get("status") == "answered" and e.get("basis_turn") == turn:
                    answered = True
                elif answered and e.get("turn") == turn and e.get("kind") == "state" and e.get("status") == "attention":
                    answered = False
        return answered

    def deliveries(self, doc: dict[str, Any], only: str = "") -> None:
        """Evaluate active deferred deliveries (wavedeliver.py), strictly after ``tick``."""
        from ludics.fleetworker import wavedeliver

        wavedeliver.process_deliveries(self, doc, only=only)

    @staticmethod
    def replied(read: re.Match[str] | None) -> bool:
        """An IDLE stream worker's line shows its turn ended, no background task listed and every
        message it was sent echoed (``turn=ended background_tasks=0 unread=0``). The fields are read
        after the state on the far side, so they can show a turn that began since it read IDLE."""
        chan = CHANNEL.search(read.string) if read is not None else None
        return chan is not None and chan.groups() == ("ended", "0", "0")

    def confirmed(self, worker: Worker, turn: int, which: str = "--last-result") -> Answer | None:
        """``log`` (``which`` of its readings) of a Claude worker's turn, kept only when THE RE-READ (the header)
        still shows that turn returned; None when it does not, or the box did not answer."""
        read_log = self.call("log", worker.box, worker.name, which)
        if read_log.rc == 4:
            return None
        return read_log if self.reread(worker, turn) is not None else None

    def reread(self, worker: Worker, turn: int) -> str | None:
        """THE RE-READ's status line (the header), or None when it does not show this turn returned."""
        again = self.reading(worker)
        if again is None or again[1] != worker.session or again[2] != turn or not RETURNED.fullmatch(again[0]) or (
                again[0] == "IDLE" and not self.replied(again[3])):
            return None
        return again[3].string if again[3] is not None else None

    def asked(self, worker: Worker, turn: int) -> str:
        """The turn's kept request time (``dated``), "" without one."""
        return read_text(self.turn_file(worker, turn, "asked")).strip()

    def dated(self, worker: Worker, turn: int) -> str:
        """When a returned turn asked for its review, kept for every later try of it; "" leaves it to the next
        tick, as any status line this driver cannot read. It is this box's clock before the read, less the
        stream's quiet time, so the two boxes' clocks are never compared. The line is one begun after another
        had shown this turn ended: a line's quiet time is read before its count, so the first line to show a
        count may carry the quiet time of the turn before. BOUNDARY: a review begun in the turn's last moments,
        within the read's delay, is taken as this request's; and THE BURIED MARKER's request is dated by the
        later turn, so a review made by hand between the two is made again."""
        polled = now()
        stream = STREAM.search(self.reread(worker, turn) or "")
        if stream is None:
            return ""
        asked = utc(polled - int(stream.group(2)))
        write_atomically(self.turn_file(worker, turn, "asked"), asked + "\n")
        return asked

    def buried(self, worker: Worker, turn: int, message: str) -> tuple[int, str] | None:
        """THE BURIED MARKER (the header): the earlier turn to answer in this one's place and its message,
        or 0 and what the attention line adds; None when THE RE-READ leaves it to the next tick."""
        read = self.confirmed(worker, turn, "--results-since-message")
        if read is None:
            return None
        try:
            parsed: Any = json.loads(read.out) if read.rc == 0 else None
        except ValueError:
            parsed = None
        since = cast(list[Any], parsed) if isinstance(parsed, list) else []
        # The last must be the message just read, or the two readings differ on which turn is the last (a stream
        # that wrote a result again); more turns than the count would number an earlier one wrongly.
        if (not 0 < len(since) <= turn or not all(text is None or isinstance(text, str) for text in since)
                or f"{since[-1]}\n" != message):
            why = refusal_of(read) if read.rc else f"the {len(since)} listed do not end with this turn's message"
            return 0, f"; the turns since the last message sent were not read ({why})"
        first = turn - len(since) + 1
        marked = [(k, text + "\n") for k, text in enumerate(since[:-1], first) if text is not None and not unmarked(text)]
        if not marked:
            return 0, ""
        if len(marked) > 1:
            return 0, f"; {', '.join(label(k) for k, _ in marked)} each had one, with no message sent between"
        if any(self.turn_lines(worker, k) for k in range(marked[0][0], turn)):
            return 0, f"; {label(marked[0][0])} had one, and this driver has already taken it up"
        return marked[0]

    def resume(self, worker: Worker, turn: int, kind: str, message: str, text: str, guard: Sequence[str] = (), **more: Any) -> bool:
        done = self.call(*unstick_argv(worker, message, guard), gated=True)
        if done.rc != 0:
            self.attention(worker, turn, kind, f"{text}, and the worker is not confirmed resumed (unstick exit {done.rc}:"
                                               f" {refusal_of(done)}); resume it with {message}", message)
            return False
        self.note(worker, turn, kind, "answered", text + said(done.err), **more)
        return True

    def reprompt(self, worker: Worker, turn: int, message: str, why: str, last: dict[str, Any] | None) -> None:
        if last is not None and last.get("status") == "reprompting":
            self.attention(worker, turn, "reprompt", "the re-prompt may have been sent before the driver stopped;"
                                                   " check the worker before resuming it", message)
            return
        if any(e.get("task") == worker.task and e.get("worker") == worker.name and e.get("session") == worker.session
               and e.get("status") == "reprompting" for e in self.ledger):
            self.attention(worker, turn, "turn", why, message)
            return
        reply = self.turn_file(worker, turn, "reprompt.md")
        markers = ", ".join(token for token in MARKER_TOKENS if token not in ("PLAN_READY", "END_PLAN_READY"))
        write_atomically(reply, f"Please resend the same final message with its handoff marker on the first line."
                                f" The driver reads {markers}. For REVIEW_REQUEST and CONFIRM_REQUEST,"
                                " send the marker line by itself so it is also the last line."
                                " If your final is a question for the coordinator, resend the question as written.\n")
        self.note(worker, turn, "reprompt", "reprompting", why, file=message, reply=reply)
        self.resume(worker, turn, "reprompt", reply, f"asked for the same final message with a marker first ({reply})")

    def assign(self, worker: Worker, turn: int, message: str, last: dict[str, Any] | None) -> None:
        tries = int(last.get("tries", 0)) + 1 if last is not None and last.get("status") == "retry" else 1
        wakes = self.wakes(worker, turn)
        if wakes is None:
            why = "a box was woken this turn, and no endpoint map reads to tell it by: nothing is assigned or woken"
            if tries < TRIES:
                return self.note(worker, turn, "request", "retry", f"{why} (try {tries} of {TRIES})", tries=tries, next=now() + RETRY)
            return self.attention(worker, turn, "request", f"{why}, after {tries} tries: repair the map (wake-lab.sh"
                                  " endpoint-map), then assign the turn's request by hand", message)
        out = self.turn_file(worker, turn, "assigned.md")
        status_file = self.turn_file(worker, turn, "assign-status.json")
        stale = False  # a file left by an earlier try of this turn, which this call cannot be told from
        try:
            os.unlink(status_file)
        except FileNotFoundError:
            pass
        except OSError:
            stale = True
        unready = wakes.unready(self.cfg.boxes.split())
        done = self.call("execution", "assign", self.path("reserve", f"{worker.task}-base.json"), message,
                         "--wave", self.wave.path, *(word for box in unready for word in ("--skip", box)),
                         "--message", out, "--unstick", worker.box, worker.name, "--status", status_file, "--queue")
        status = None if stale else assign_status(status_file, done.rc)
        if done.rc == LEASE_LOST_STATUS:
            where = status["lease_lost"] if status is not None and status["lease_lost"] else "one of its calls"
            raise LeaseLost(f"execution assign exit {done.rc}: the lease refused {where}")
        # The alternates the turn gets nothing from, named on the retry and on its attention.
        idle = f"; passed over this turn, no wake of it known to have succeeded: {', '.join(unready)}" if unready else ""
        asleep: list[str] = status["asleep"] if status is not None else []
        windows: list[dict[str, Any]] = status["windows"] if status is not None and done.rc == 1 else []
        # THE WINDOW'S WAIT: before any return, so every window answer is on the ledger. Its sleepers are alternates.
        overdue = self.time_windows(worker, turn, windows, last, (f"; eligible but asleep: {', '.join(asleep)}" if asleep else "")
                                    + idle) if windows else ""
        earlier = ALREADY.findall(done.err)
        # Every answer carries the tally lines of the unstick assign ran (none when it ran none); a printed
        # message with no readable status says its count is unread rather than nothing.
        counted = suffix(status["tally"]) if status is not None else (
            f"; no readable assign status ({status_file}): its unstick's tally is unread" if done.out.strip() else "")
        if done.rc == 0 and not done.out.strip():
            # Nothing assigned by this call: an earlier one dispatched every block and never resumed the worker.
            if os.path.isfile(out):
                self.resume(worker, turn, "request", out, f"dispatched by an earlier call; resumed with its saved message {out}")
                return
            return self.attention(worker, turn, "request", "every block was dispatched by an earlier call, the worker was not"
                                  " resumed, and no assignment message was saved: resume it by hand with its assignments", message)
        if done.rc == 0 and earlier:
            # Some blocks assigned now and some by an earlier call whose message never reached the worker.
            return self.attention(worker, turn, "request", f"the worker was resumed with part of its assignments ({out}): an"
                                  f" earlier call had dispatched {', '.join(earlier)} and its message is not in this one; send"
                                  f" the worker those assignments{counted}", message)
        if done.rc == 0 and status is not None and status["refused"]:
            return self.note(worker, turn, "request", "answered", "nothing assigned: the project's own check refuses"
                             f" {', '.join(status['refused'])}, and the worker was told why with {out}{counted}")
        if done.rc == 0:
            return self.note(worker, turn, "request", "answered", f"assigned and resumed with {out}{counted}")
        if done.rc == 1 and status is not None and status["queued"] and not earlier:
            return self.note(worker, turn, "request", "answered", f"assigned and resumed with {out}; no free slot or window yet for"
                             f" {', '.join(status['queued'])}, which the worker was told to send again{counted}")
        if done.rc in (1, ASSIGN_ACTION_REQUIRED) and done.out.strip():
            return self.attention(worker, turn, "request", "execution assign refused some of the turn's blocks and resumed the"
                                  f" worker with the rest ({out}); its lines name the refused ones, which the worker still waits"
                                  f" for{counted}", message)
        if done.rc == ASSIGN_ACTION_REQUIRED:
            report = done.err.rstrip("\n").rpartition("\n")[2]
            detail = report[len(ACTION_REQUIRED_LINE):] if report.startswith(ACTION_REQUIRED_LINE) else ""
            detail = detail or "read the assignment diagnostic before retrying"
            return self.attention(worker, turn, "request", f"execution assign needs action before retrying: {detail}", message)
        if done.rc == 1 and asleep:
            # THE WAKE (the header): nothing was asked for the asleep blocks; each box is woken once a turn.
            spare = status is not None and status["alternates"]
            stuck = [box for box in asleep if wakes.tried(box)]
            if stuck and not spare:
                return self.attention(worker, turn, "request", f"{', '.join(stuck)} still does not answer ssh after its wake"
                                      " this turn: nothing was asked for its blocks; check the box (wake-lab.sh status), then"
                                      f" assign the turn's request by hand{counted}", message)
            carried = int(last.get("tries", 0)) if last is not None and last.get("status") == "retry" else 0
            rows = wakes.rows if wakes.boxes else execution.endpoint_map(self.cfg)
            # AN ALTERNATE'S WAKE: the next one that may be woken; with none, a full fleet's retry below.
            box = next((b for b in asleep if not wakes.tried(b) and not self.wakeable(b, rows)[0]), "") if spare else asleep[0]
            if box:
                return self.wake(worker, turn, box, rows, carried, message, spare)
            idle = f"; eligible but asleep: {', '.join(asleep)}{idle}"
        if overdue:
            return self.attention(worker, turn, "request", f"past its deadline and the {WINDOW_MARGIN // 60} min after it, a"
                                  f" measurement still holds the turn's request back: {overdue}. Conclude what holds the box"
                                  f" (fleet-worker.sh execution list --active), then assign the request by hand{idle}", message)
        if windows:
            return
        if done.rc == 1 and tries < TRIES:
            return self.note(worker, turn, "request", "retry", f"execution assign refused a block (try {tries} of {TRIES}){idle}",
                             tries=tries, next=now() + RETRY)
        resumed = ""
        if done.rc == 4:
            # Only a landed unstick says the worker has its message; a failed or unread one may have reached it.
            # No message printed: assign never reached its unstick, whatever became of its status.
            outcome = status["unstick"] if status is not None else "unreadable" if done.out.strip() else "nothing-assigned"
            resumed = (f"; its unstick landed: the worker was resumed with {out}" if outcome == "landed" else
                       f"; no unstick of assign's is known to have landed ({outcome}): reconcile the worker's state"
                       f" before sending it {out}, and never assign again" if outcome in ("failed", "unreadable") else
                       f"; no unstick of assign's ran ({outcome}): the worker was not sent its assignments")
        self.attention(worker, turn, "request", f"execution assign exit {done.rc}" + (f" after {tries} tries" if done.rc == 1 else "")
                       + f": read its lines before anything else{resumed}; the request is in the turn's message{idle}{counted}", message)

    def time_windows(self, worker: Worker, turn: int, windows: list[dict[str, Any]], last: dict[str, Any] | None, idle: str) -> str:
        """THE WINDOW'S WAIT (the header): the answer's whole clock map on the ledger, in the retry line that a wake
        or attention may follow. Returns the facts of the measurements past their deadline and margin."""
        at = now()
        told = [e["pending_since"] for e in self.turn_lines(worker, turn) if "pending_since" in e]
        first: dict[str, Any] = (as_object(told[-1]) if told else None) or {}
        since = {w["request"]: float(first.get(w["request"], at)) for w in windows if w["pending"]}
        self.note(worker, turn, "request", "retry", "a measurement holds the request back, no try spent:"
                  f" {'; '.join(w['facts'] for w in windows)}{idle}", next=at + RETRY, pending_since=since,
                  tries=int(last.get("tries", 0)) if last is not None and last.get("status") == "retry" else 0)
        return "; ".join(w["facts"] for w in windows if w["left"] + WINDOW_MARGIN <= at - since.get(w["request"], at))

    def wakes(self, worker: Worker, turn: int) -> Wakes | None:
        """THE WAKE HISTORY (the header) of the turn: every box its ``waking`` lines name, the intent included. None
        when there is one and the endpoint map gives no answer, so no box can be told from a woken one."""
        lines = [e for e in self.turn_lines(worker, turn) if e.get("status") == WAKING or "woke" in e]
        if not lines:
            return Wakes("", {})
        rows = execution.endpoint_map(self.cfg)
        try:
            if not rows or not endpoint_boxes(rows):
                return None
        except ValueError:
            return None
        return Wakes(rows, {box_key(str(e.get("woke") or e.get("box")), rows): "woke" in e for e in lines})

    def wakeable(self, box: str, rows: str | None) -> tuple[str, str, str]:
        """THE WAKE's checks before anything is sent, ``wake_plan``'s triple: the roster's, then the box's."""
        split = roster_split(self.cfg, rows)
        return (split, "", "") if split else wake_plan(self.cfg, box, rows)

    def wake(self, worker: Worker, turn: int, box: str, rows: str | None, tries: int, message: str, spare: bool) -> None:
        """THE WAKE: the lease confirmed, then the intent recorded, so a box is woken at most once a turn
        across restarts, and never by a driver whose lease another coordinator holds now."""
        refused, anchor, script_text = self.wakeable(box, rows)
        if refused:
            return self.attention(worker, turn, "request", f"{box} does not answer ssh, and is not woken: {refused}; wake it"
                                  " by hand, then assign the turn's request", message)
        held = self.wake_lease(box)
        if held != 0:
            return self.note(worker, turn, "request", "retry", f"the lease could not be read (lease check exit {held});"
                             f" {box} is not woken yet", tries=tries, next=now() + RETRY)
        failed = self.send_wake(worker, turn, "request", box, anchor, script_text, tries=tries, file=message, alternate=spare)
        if failed:
            self.unwoken(worker, turn, spare, tries, failed,
                         ": wake it by hand (wake-lab.sh --wait), then assign the turn's request", message)

    def wake_lease(self, box: str) -> int:
        held = lease_held(self.cfg)
        if held == LEASE_LOST_STATUS:
            raise LeaseLost(f"lease check exit {held}: this session holds no lease, so {box} is not woken")
        return held

    def send_wake(self, worker: Worker, turn: int, kind: str, box: str, anchor: str, script_text: str, **facts: Any) -> str:
        """Record intent before spawn. A lost acknowledgement spends this attempt too."""
        self.note(worker, turn, kind, WAKING, f"{box} does not answer: waking it once", box=box, **facts)
        runs = self.path("logs", "drive-runs")
        os.makedirs(runs, exist_ok=True)
        script = os.path.join(runs, "wake.sh")
        write_atomically(script, script_text)
        rc, out, _ = execute([os.path.join(self.cfg.here, "bg-run.sh"), "spawn", runs, "--", *wake_argv(self.cfg, box, script, anchor)])
        where = substitution(out).splitlines()[-1] if out.strip() else ""
        if rc != 0 or not where.startswith("/"):
            return f"the wake of {box} could not be started (bg-run.sh spawn exit {rc})"
        self.note(worker, turn, kind, WAKING, f"the wake of {box} started in {where}", box=box, run=where, **facts)
        return ""

    def unwoken(self, worker: Worker, turn: int, spare: bool, tries: int, why: str, act: str, file: str) -> None:
        """A wake that did not bring its box up: attention saying what to do (``act``), or, for AN ALTERNATE'S
        WAKE, the request assigned again at once."""
        if spare:
            return self.note(worker, turn, "request", "retry", f"{why}; the turn does not wait on it: assigning again ({file})",
                             tries=tries, next=now())
        self.attention(worker, turn, "request", why + act, file)

    def collect_wake(self, worker: Worker, turn: int, last: dict[str, Any]) -> None:
        box, where, message = str(last.get("box", "")), str(last.get("run", "")), str(last.get("file", ""))
        tries, spare = int(last.get("tries", 0)), last.get("alternate") is True
        if not where:
            # Only the intent was recorded: the driver stopped before the spawn's line. Counted as woken all the same.
            return self.note(worker, turn, "request", "retry", f"the wake of {box} was meant and its run is unrecorded;"
                             " assigning again", tries=tries, next=now())
        end = self.wake_end(box, where)
        if end is None:
            return
        status, why = end
        if status == 0:
            return self.note(worker, turn, "request", "retry", f"woke {box}; assigning again", tries=tries, next=now(),
                             woke=box)
        act = (f"; ask the user to wake it, then assign the turn's request by hand ({message})" if status == WAKE_NEEDS_A_PERSON else
               f": read its log, then wake it by hand and assign the turn's request ({message})")
        self.unwoken(worker, turn, spare, tries, why, act, os.path.join(where, "log"))

    def wake_end(self, box: str, where: str) -> tuple[int, str] | None:
        """Only a parsed zero counts as success. None leaves the run for the next tick."""
        rc, out, _ = execute([os.path.join(self.cfg.here, "bg-run.sh"), "wait", where, "--within", "1"])
        line = substitution(out).splitlines()[-1] if out.strip() else ""
        verdict = bgrun.parse(line, rc)
        if verdict is not None and verdict.word in (bgrun.Word.RUNNING, bgrun.Word.STARTING):
            return None
        status = verdict.status if verdict is not None and verdict.word is bgrun.Word.RC else None
        if status == 0:
            return 0, f"woke {box}"
        if status == WAKE_NEEDS_A_PERSON:
            return status, f"a person must wake {box} by hand: it has no waking NIC (wake-lab NEEDS A PERSON, manual wake)"
        return status or -1, f"the wake of {box} did not confirm it is up ({line or 'no wait line'})"

    def concluded_record(self, request: str) -> dict[str, Any] | None:
        """The request's record once concluded, empty while it is open or unknown; None when the registry was not read."""
        done = listing(self.cfg, None, {"compact": True}, timeout=REGISTRY_WAIT)
        records = records_of(done.out) if done.rc == 0 else None
        if records is None:
            return None
        record = record_of(records, request)
        return record if record is not None and record.get("state") == "concluded" else {}

    def conclude(self, worker: Worker, turn: int, message: str, what: Turn) -> None:
        done = self.conclusions(worker, turn, message, what)
        if done is None:
            return
        out = self.turn_file(worker, turn, "concluded.md")
        write_atomically(out, done[1] + "\n\nContinue with your task.\n")
        self.resume(worker, turn, "result", out, done[0])

    def conclusions(self, worker: Worker, turn: int, message: str, what: Turn) -> tuple[str, str] | None:
        """Every result of the turn concluded: the ledger's note and the worker's text; None when one was
        not, which is told, with THE PAIR's review that waits on it."""
        lines: list[str] = []
        unreached = False

        def stop(why: str) -> None:
            pair = (f"; concluded before it: {'; '.join(lines) or 'nothing'}; the {what.kind} the same message asks for, of"
                    f" #{what.pr} at {what.sha}, was NOT started" if what.kind != "result" else "")
            self.attention(worker, turn, "result", why + pair, message)

        for raw in what.results:
            try:
                data: Any = json.loads(raw)
            except ValueError:
                data = None
            result = cast(dict[str, Any], data) if isinstance(data, dict) else {}
            request, where, sha = result.get("request_id"), result.get("run"), result.get("observed_sha")
            status = result.get("exit")
            if (isinstance(request, str) and request and isinstance(where, str) and where.startswith("/") and sha is None
                    and type(status) is int and status == 4):
                # THE RECOVERY BOUNDARY (see the header): a leg that ended unreachable, observing nothing.
                done = self.call("execution", "conclude", "--unreached-leg", where, "--request", request,
                                 "--box", worker.box, gated=True)
                try:
                    answer: Any = json.loads(done.out) if done.rc == 0 else None
                except ValueError:
                    answer = None
                landed = cast(dict[str, Any], answer) if isinstance(answer, dict) else {}
                if landed.get("request_id") != request or landed.get("verdict") != "not-launched":
                    return stop(f"{request}'s leg ended unreachable (exit 4, no observed_sha),"
                                " and `execution conclude --unreached-leg` did not conclude it not-launched"
                                f" (exit {done.rc}: {refusal_of(done, 'no answer')}); whether its far side"
                                " started is the coordinator's to find out, then conclude it by hand; worker"
                                " was NOT resumed")
                lines.append(f"EXECUTION_CONCLUDED {request} not-launched")
                unreached = True
                continue
            if not (isinstance(request, str) and request and isinstance(where, str) and where.startswith("/")
                    and isinstance(sha, str) and SHA40.fullmatch(sha)):
                return stop("an EXECUTION_RESULT line names no request_id, absolute run and"
                            " 40-hex observed_sha; nothing more concluded")
            verdict = ""
            held: dict[str, Any] | None = {}  # the request's record, where another conclusion came first
            refusals: list[str] = []
            no_record = True
            for form in ("--from-run", "--from-bg-run"):
                done = self.call("execution", "conclude", form, where, "--request", request, "--sha", sha, gated=True)
                if done.rc == 0:
                    try:
                        record: Any = json.loads(done.out)
                    except ValueError:
                        record = None
                    found = cast(dict[str, Any], record) if isinstance(record, dict) else {}
                    if found.get(RETRIED) is True:
                        held = found
                    else:
                        verdict = str(found.get("verdict", ""))
                refusals.append(f"{form} exit {done.rc}: "
                                + (refusal_of(done) if done.rc else "this conclusion was already on record" if held
                                   else "its answer names no verdict"))
                no_record = no_record and NO_RECORD in done.err.splitlines()
                if done.rc == 0:
                    break
            if not verdict:
                held = held or self.concluded_record(request)
                if held and owned(held, self.wave.wave, worker.name) and answers(held, sha, status):
                    verdict = str(held.get("verdict"))
            if not verdict:
                relay = (", then relay to the worker: run future assigned commands under bg-run.sh new/start"
                         " (a Claude worker: spawn/wait) and report that record's directory as run, not its runs/"
                         " parent or a plain log directory; the run-record rule beside EXECUTION_RESULT in Requests also allows"
                         " tools/test-run.sh paths run last when the assignment itself is the project runner" if no_record else "")
                record_says, todo = "", f"reconcile this completed run and conclude it by hand{relay}"
                answer = f"the answer says exit {json.dumps(status)} at {sha}"
                rest = "conclude the turn's results after it, and resume the worker by hand with every result's verdict"
                if held is None:
                    record_says = f" its record could not be read either, and {answer};"
                    todo = ("read its record once the registry answers (fleet-worker.sh execution list); if it is concluded, hold it"
                            f" against that answer, else {todo}; then {rest}")
                elif held:
                    record_says = (f" its record is already concluded {held.get('verdict')} at {held.get('observed_sha') or 'no commit'}"
                                   f" (worker {field(held, 'request', 'worker')} of wave {field(held, 'request', 'wave')}),"
                                   f" and {answer};")
                    todo = f"a concluded record does not change, so find out which of the two holds, {rest}"
                return stop(f"{request} could not be concluded off {where} ({'; '.join(refusals)});"
                            f"{record_says} worker was NOT resumed: {todo};"
                            " do not rerun this completed command")
            lines.append(f"EXECUTION_CONCLUDED {request} {verdict}")
        again = ("\n\nA not-launched request ran nothing: if you still need its run, send a new EXECUTION_REQUEST"
                 " under a new request id." if unreached else "")
        return "; ".join(lines), "\n".join(lines) + again

    def ask(self, worker: Worker, turn: int, message: str, what: Turn) -> None:
        """A turn that asks for a review, its results (THE PAIR) concluded first and put on record before the review starts."""
        foreign = bool(what.repository) and what.repository.casefold() != self.wave.repository.casefold()
        asked = "" if foreign else self.asked(worker, turn) or self.dated(worker, turn)
        if not (foreign or asked):
            return  # not dated yet: the next tick's, with nothing concluded
        if what.results:
            done = self.conclusions(worker, turn, message, what)
            if done is None:
                return
            what = replace(what, concluded=done[1])
        if foreign:
            return self.attention(worker, turn, what.kind, f"the {what.kind} marker links pull request {what.pr} of {what.repository},"
                                                           f" and this wave's repository is {self.wave.repository}: no review started"
                                                           f"{self.untold(what.concluded)}", message)
        start = self.review_pair if what.concluded else self.review
        start(worker, turn, what, asked)

    def review_pair(self, worker: Worker, turn: int, what: Turn, asked: str) -> None:
        """THE PAIR's review, its run directory on record before it starts, so a restart finds the run or is the one to start it."""
        runs = self.path("logs", "drive-runs")
        os.makedirs(runs, exist_ok=True)
        rc, out, _ = execute([os.path.join(self.cfg.here, "bg-run.sh"), "new", runs])
        where = substitution(out).splitlines()[-1] if out.strip() else ""
        if rc != 0 or not where.startswith("/"):
            return self.attention(worker, turn, what.kind, f"the review could not be started (bg-run.sh new exit {rc}){self.untold(what.concluded)}")
        self.note(worker, turn, what.kind, CONCLUDED, f"{flat(what.concluded)}; the {what.kind} of #{what.pr} at {what.sha[:8]} is next, in {where}",
                  run=where, pr=what.pr, sha=what.sha, concluded=what.concluded)
        self.review(worker, turn, replace(what, run=where), asked)

    @staticmethod
    def untold(concluded: str) -> str:
        """What an attention line adds when THE PAIR's review gave the worker no message to carry its conclusions."""
        return f"; its results are concluded, and the worker has not been told: {flat(concluded)}" if concluded else ""

    def review(self, worker: Worker, turn: int, what: Turn, asked: str) -> None:
        subject: list[str] = []
        for key, flag in (("issue", "--issue"), ("source", "--source")):
            ref = REF.fullmatch(worker.fields.get(key, ""))
            if ref and not subject:
                subject = [flag, ref.group(1)]
        acceptance = ["--acceptance", "measurement"] if worker.fields.get("acceptance") == "measurement" else []
        kind = "at-open" if what.kind == "review" else "confirm"
        runs = self.path("logs", "drive-runs")
        os.makedirs(runs, exist_ok=True)
        helper = os.path.join(self.cfg.here, "bg-run.sh")
        # THE PAIR's review runs in the directory on record, which is claimed once: started again, it runs nothing.
        rc, out, _ = execute([helper, "spawn", *(["--in", what.run] if what.run else [runs]), "--", *self.gated_shim, "wave", "review", self.wave.path, worker.task, what.pr,
                              what.sha, "--kind", kind, *subject, *acceptance, *(["--asked", asked] if asked else [])])
        where = substitution(out).splitlines()[-1] if out.strip() else ""
        if rc != 0 or not where.startswith("/"):
            return self.attention(worker, turn, what.kind, f"the review could not be started (bg-run.sh spawn exit {rc})"
                                                           f"{self.untold(what.concluded)}")
        pair = {"concluded": what.concluded} if what.concluded else {}
        self.note(worker, turn, what.kind, f"{CONCLUDED}-{REVIEWING}" if pair else REVIEWING, f"wave review {kind} of #{what.pr} at {what.sha[:8]} started in {where}",
                  run=where, pr=what.pr, sha=what.sha, **pair)

    def collect(self, worker: Worker, turn: int, last: dict[str, Any]) -> None:
        if last.get("status") in OPEN_PLAN:
            return self.collect_plan(worker, turn, last)
        where, kind, concluded = str(last.get("run", "")), str(last.get("kind")), str(last.get("concluded", ""))
        interrupted = f"{CONCLUDED}-{INTERRUPTED}" if concluded else INTERRUPTED
        if last.get("status") == SENDING:
            return self.attention(worker, turn, kind, "the one message with the results' conclusions and the review's answer may have been sent"
                                                      " before the driver stopped: check whether the worker has it, and resume it with that"
                                                      " message only if not", str(last.get("file", "")))
        if last.get("status") in (CONCLUDED, interrupted):
            what = Turn(kind, pr=last["pr"], sha=last["sha"], concluded=concluded, run=where if last["status"] == CONCLUDED else "")
            # A turn with no kept time is an older driver's: a plain replay.
            again = self.review_pair if concluded and not what.run else self.review
            return again(worker, turn, what, self.asked(worker, turn))
        rc, out, _ = execute([os.path.join(self.cfg.here, "bg-run.sh"), "wait", where, "--within", "1"])
        line = substitution(out).splitlines()[-1] if out.strip() else ""
        verdict = bgrun.parse(line, rc)
        if verdict is not None and verdict.word in (bgrun.Word.RUNNING, bgrun.Word.STARTING):
            return
        log = os.path.join(where, "log")
        if verdict is not None and verdict.status == LEASE_LOST_STATUS:
            reason = f"wave review exit {verdict.status}, log {log}"
            self.note(worker, turn, kind, interrupted, reason, run=where, pr=last["pr"], sha=last["sha"],
                      **({"concluded": concluded} if concluded else {}))
            raise LeaseLost(reason)
        said: re.Match[str] | None = None
        if verdict is not None and verdict.word is bgrun.Word.RC and verdict.status == 0:
            try:
                with open(log, encoding="utf-8", errors="replace") as f:
                    found = [m for m in (REVIEWED.fullmatch(text.rstrip("\n")) for text in f) if m]
            except OSError:
                found = []
            said = found[-1] if found else None
        if said is None:
            return self.attention(worker, turn, kind, f"the review did not end with a verdict ({line or 'no wait line'}); its log"
                                                      f" says why, and the worker waits{self.untold(concluded)}", log)
        decision, message = said.group(1), said.group(2)
        if concluded:
            answer = read_text(message)
            if not answer.strip():
                return self.attention(worker, turn, kind, f"the review ended decision={decision}, and its message does not read: the"
                                                          f" worker waits{self.untold(concluded)}", message)
            message = self.turn_file(worker, turn, "answered.md")
            write_atomically(message, f"{concluded}\n\n{answer}")
        if decision == "unreadable":
            # Told before the worker is resumed and the turn made final, so no crash in between loses it.
            self.tell(worker, turn, "the review ended on no verdict line: the worker is told to ask for a confirm; the review"
                                    " is yours to read", message)
        if concluded:
            self.note(worker, turn, kind, SENDING, f"decision={decision}, sending {message}", file=message, pr=last.get("pr"), sha=last.get("sha"))
        # pr and sha on the answered line are what the --again of a driver started before --asked reads.
        self.resume(worker, turn, kind, message, f"decision={decision}, resumed with {message}", pr=last.get("pr"), sha=last.get("sha"))

    # --- PAIRED PLANNING (the header) ---------------------------------------------------------------

    def peer_plan(self, verb: str, *args: str) -> tuple[int, str, str]:
        """One ``peer-plan.sh`` verb, bounded: its status, its last stdout line and the first line of its
        refusal (stderr's first nonblank line, else stdout's last: #1644 reworded what follows it)."""
        rc, out, err = execute([os.path.join(self.cfg.here, "peer-plan.sh"), verb, *args], PEER_PLAN_WAIT)
        said = [line for line in substitution(out).splitlines() if line.strip()]
        refused = [line for line in substitution(err).splitlines() if line.strip()] or said
        return rc, said[-1] if said else "", refused[0] if refused else f"exit {rc}"

    def start_planner(self, slot: Worker, queued: Queued, mode: str, base: str) -> str:
        """A paired launch's step 1: the peer planner started on the launched base, from the row prep
        wrote (a task prepared this tick is in no earlier board read). What the launch line adds."""
        hand = (f"start it by hand on {base} with --wave-file {shlex.quote(self.wave.path)} --task {shlex.quote(queued.task)}"
                " (paired-planning.md, Coordinator, step 1)")
        doc = board_document(self.cfg, self.wave.wave)
        fields = dict(rows_of(doc)).get(queued.task) if isinstance(doc, dict) else None
        d = (fields or {}).get("plan_dir", "")
        ref = (fields or {}).get("issue") or (fields or {}).get("source", "")
        if fields is None:
            why = "its board row did not read after the launch"
        elif fields.get("planning") not in PAIRED or not os.path.isabs(d):
            why = f"its row pairs no planning (planning={fields.get('planning', '')!r}, plan_dir={d!r})"
        elif not ISSUE_REF.fullmatch(ref):
            why = f"its row names no <owner/repo>#<n> issue or source ({ref!r})"
        else:
            rc, run, refused = self.peer_plan("start", d, "--issue", ref, "--checkout", self.wave.checkout, "--base", base,
                                              "--wave-file", self.wave.path, "--task", queued.task)
            if rc == 0 and run.startswith("/"):
                return f"; its peer planner started on {base[:12]} in {run}"
            why = f"peer-plan.sh start exit {rc}: {refused}"
        self.tell(slot, LAUNCH, f"launched {mode} at {base}, and its peer planner did not start: {why}; {hand}")
        return f"; its peer planner did not start ({why})"

    def planning(self, worker: Worker, turn: int) -> tuple[list[dict[str, Any]], str]:
        """The session's plan lines before the turn, and the mode the turn is read by: the one recorded at the
        first PLAN_READY; the row's before it, and over a ledger that predates the record."""
        plans = [e for e in self.ledger
                 if e.get("task") == worker.task and e.get("worker") == worker.name and e.get("session") == worker.session
                 and e.get("count", "resumes") == worker.count and e.get("kind") == "plan"
                 and type(e.get("turn")) is int and 0 <= e["turn"] < turn]
        recorded = next((str(e["planning"]) for e in plans if e.get("stage") == "first" and e.get("planning")), "")
        return plans, recorded or worker.fields.get("planning", "")

    def plan(self, worker: Worker, turn: int, message: str) -> None:
        """A PLAN_READY turn: the first plan saved and the planner's run waited on, or, in
        ``paired+critique``, the reconciled plan saved and the critique started on it."""
        (plans, mode), d = self.planning(worker, turn), worker.fields.get("plan_dir", "")
        stages = {e.get("stage") for e in plans}
        stage = "first" if "first" not in stages else "reconciled" if mode == "paired+critique" and "reconciled" not in stages else ""
        if mode not in PAIRED and waits_for_go(worker):
            return self.await_go(worker, turn, "plan", "the plan is ready", message, stage="unpaired")
        unpaired, held = "", ""  # held: the stage a PLAN_READY is read as again (THE STAGE, the header)
        origin = os.path.join(d, "claude-plan.from") if os.path.isabs(d) else ""
        if mode not in PAIRED or not os.path.isabs(d):
            unpaired = f"the board pairs no planning for the task (planning={mode!r}, plan_dir={d!r})"
        elif not stage:
            unpaired = f"one more PLAN_READY than {mode} takes (an earlier turn's was read)"
        elif stage == "first" and not nonempty(os.path.join(d, "plan-run")):
            unpaired, held = f"no peer planner run is recorded in {d} (plan-run)", stage
        elif (stage == "first" and os.path.lexists(os.path.join(d, "claude-plan.md"))
              and saved_from(origin) != os.path.realpath(message)):
            # A first plan whose provenance does not name this turn's message (saved by hand, by a driver
            # before this one, or a save cut before its record) is no plan this turn may overwrite:
            # whether this PLAN_READY is a resend or the reconciled plan is unknown. Fails toward attention.
            unpaired, held = (f"{d} already holds a first plan saved from {saved_from(origin) or 'a source claude-plan.from does not name'}",
                              stage)
        if unpaired:
            again = f"; a PLAN_READY it sends next is read as its {held} plan again" if held else ""
            return self.attention(worker, turn, "plan", f"a PLAN_READY the driver cannot pair: {unpaired}; it is yours"
                                                        f" (paired-planning.md, Coordinator){again}", message,
                                  stage=f"{held}-held" if held else "past" if not stage else "unpaired")
        marker = os.path.join(d, "plan-run" if stage == "first" else "critique-run")
        steps = ([("save-plan", "--from-file", message)] if stage == "first" else [] if nonempty(marker) else
                 # A critique started by a driver that stopped before its line is adopted, never started twice.
                 [("save-plan", "--from-file", message, "--reconciled"),
                  ("critique", "--plan", os.path.join(d, "reconciled-plan.md"), "--wave-file", self.wave.path)])
        for verb, *args in steps:
            rc, _, refused = self.peer_plan(verb, d, *args)
            if rc != 0:
                # A refusal advances no stage: the worker's next PLAN_READY is read as this one again.
                return self.attention(worker, turn, "plan", f"peer-plan.sh {verb} refused (exit {rc}): {refused}; the worker waits"
                                                            f" for {'PEER_PLAN' if stage == 'first' else 'PEER_CRITIQUE'}, and it is"
                                                            " yours (paired-planning.md, Coordinator); a PLAN_READY it sends"
                                                            f" next is read as its {stage} plan again", message, stage=f"{stage}-held")
        run = read_text(marker).strip()
        if not run.startswith("/"):
            return self.attention(worker, turn, "plan", f"{marker} names no run to wait on; the worker waits, and it is yours",
                                  message, stage=stage, planning=mode)
        status, who = ("planning", "peer planner") if stage == "first" else ("critiquing", "critic")
        self.note(worker, turn, "plan", status, f"the {who}'s run {run} waited on for the {stage} plan", run=run, stage=stage,
                  plan_dir=d, planning=mode, since=now())
        self.collect_plan(worker, turn, self.ledger[-1])

    def peer_outcome(self, entry: dict[str, Any]) -> PeerOutcome:
        """The sweep and the relay must agree on what counts as a plan, including a blank rc=0 result."""
        run = str(entry.get("run", ""))
        name = "critique.md" if entry.get("stage") == "reconciled" else "peer-plan.md"
        output = os.path.join(str(entry.get("plan_dir", "")), name)
        rc, out, _ = execute([os.path.join(self.cfg.here, "bg-run.sh"), "wait", run, "--within", "1"])
        line = substitution(out).splitlines()[-1] if out.strip() else ""
        verdict = bgrun.parse(line, rc)
        if verdict is None or verdict.word is not bgrun.Word.RC or verdict.status != 0:
            return PeerOutcome(verdict.word if verdict else None, output, "", f"ended {line or f'bg-run.sh wait exit {rc}'}")
        try:
            if not os.path.isfile(output):
                return PeerOutcome(verdict.word, output, "", f"ended rc=0 with no {name}")
            payload = plan_text(output)
        except OSError:
            return PeerOutcome(verdict.word, output, "", f"ended rc=0, and its {name} did not read")
        if not payload:
            return PeerOutcome(verdict.word, output, "", f"ended rc=0, but its {name} was blank")
        return PeerOutcome(verdict.word, output, payload, "")

    def peer_receiver(self, owner: Worker, turn: int, entry: dict[str, Any], live: Worker | None) -> tuple[str, list[str]]:
        """Proof of a lost receiver, or guards for an exact returned turn. Neither means a relay may
        still be collected, but there is no safe manual instruction for this turn."""
        if live is None or (live.name, live.count) != (owner.name, owner.count):
            return "the board no longer serves this worker", []
        if self.last(owner, turn) is not entry:
            return "a later ledger line superseded this turn's peer run", []
        # Even in collect_plan, save-plan and critique may have taken minutes since the tick's reading.
        got = self.reading(live, timeout=PEER_STATUS_WAIT)
        if got is None:
            return "", []
        state, session, current, read = got
        if state in GONE:
            return f"the worker is {state}", []
        if read is None or not session:
            return "", []
        if session != owner.session:
            return "the worker's session changed", []
        if current is None or not read.group(3):
            return "", []
        if current != turn:
            if owner.count == "results" and current > turn:
                return "", []  # A REVIEW OUTRUN: automatic collection alone may answer the earlier turn
            return "the worker's turn changed", []
        if not RETURNED.fullmatch(state) or (owner.count == "resumes" and (state == "IDLE" or read.group(4) is not None)):
            return "", []
        if owner.count == "results" and (state == "IDLE" or CHANNEL.search(read.string)) and not self.replied(read):
            return "", []
        return "", relay_guards(owner, turn, read.group(3))

    def expire_peer_runs(self, rows: dict[str, dict[str, str]], served: dict[str, Worker], only: str = "") -> None:
        """THE PEER DEADLINE covers every recorded peer run, served or not. Only wave turn narrows it
        to one task. A later state attention can prevent collection without closing the run."""
        last: dict[tuple[Any, ...], dict[str, Any]] = {}
        for e in self.ledger:
            if e.get("kind") == "plan" and (not only or e.get("task") == only):
                last[(e.get("task"), e.get("worker"), e.get("session"), e.get("count", "resumes"), e.get("turn"))] = e
        helper = os.path.join(self.cfg.here, "bg-run.sh")
        for e in last.values():
            if e.get("status") not in (PLANNING, CRITIQUING) or type(e.get("turn")) is not int:
                continue
            task, run = str(e.get("task")), str(e.get("run", ""))
            live = served.get(task)
            fields = rows.get(task, {})
            owner = Worker(task, str(e.get("worker")), fields.get("agent_host", ""), fields, session=str(e.get("session", "")),
                           count=str(e.get("count", "resumes")))
            result = self.peer_outcome(e)
            if result.word is None:
                continue  # unread: the next round's
            if result.word in (bgrun.Word.RUNNING, bgrun.Word.STARTING):
                if now() - float(e.get("since", 0)) < PLAN_WAIT:
                    continue
                # paired-planning.md step 3: a planner STILL running 30 minutes after PLAN_READY is stopped.
                self.tell(owner, e["turn"], f"the peer run {run} of {task} is still running {int(PLAN_WAIT) // 60}m after its"
                                            " PLAN_READY: expired, so nothing from it is relayed, and being stopped; check it"
                                            f" and stop it if it runs on: `{shlex.quote(helper)} stop {shlex.quote(run)}`")
                self.note(owner, e["turn"], "plan", EXPIRED, f"the peer run {run} expired {int(PLAN_WAIT) // 60}m after its"
                                                              " PLAN_READY", run=run, stage=e.get("stage", ""),
                          plan_dir=e.get("plan_dir", ""), planning=e.get("planning"), since=e.get("since", 0))
                execute([helper, "stop", run])
                continue
            lost, guard = self.peer_receiver(owner, e["turn"], e, live)
            if not result.payload:
                self.unavailable(owner, e["turn"], e, result.ended, guard, lost)
            elif lost:
                self.attention(owner, e["turn"], "plan", f"the peer run {shlex.quote(run)} for {shlex.quote(owner.name)}"
                               f" finished but {lost}. Nothing sent. The output is yours.{peer_cleanup(owner, e)}",
                               result.output, stage=e.get("stage", ""))

    def collect_plan(self, worker: Worker, turn: int, last: dict[str, Any]) -> None:
        """A peer run read without waiting: still going is the next tick's until PLAN_WAIT, a plan is
        relayed (the planning cleaned first at its last stage), and anything else is the coordinator's."""
        stage, d = str(last.get("stage", "")), str(last.get("plan_dir", ""))
        critic = stage == "reconciled"
        if last.get("status") == EXPIRED:
            # THE PEER DEADLINE's mark is final for the run, whatever it did after: never a relay.
            lost, guard = self.peer_receiver(worker, turn, last, worker)
            return self.unavailable(worker, turn, last, f"was not relayed within {int(PLAN_WAIT) // 60}m of the PLAN_READY and is"
                                    " expired: the coordinator was told, with its stop command (a stop"
                                    " refused, or a run with no pid, still runs: check it)", guard, lost)
        result = self.peer_outcome(last)
        if result.word in (bgrun.Word.RUNNING, bgrun.Word.STARTING):
            return  # still going: THE PEER DEADLINE, read before every tick's turns, ends the wait
        if result.payload:
            output = result.output
            word = "PEER_CRITIQUE" if critic else "PEER_PLAN"
            relay = self.turn_file(worker, turn, os.path.basename(output))
            write_atomically(relay, f"{word}\n\n{result.payload}")
            cleaned = ""
            ends = last_stage(worker, last)
            if ends:
                # Step 6 before the last resume: nothing reads the worktree after the last run, and clean is
                # idempotent, so a driver that stops between the two loses no clean.
                done, _, refused = self.peer_plan("clean", d)
                if done == 0:
                    cleaned = "; its worktree cleaned"
                else:
                    self.tell(worker, turn, f"peer-plan.sh clean {d} refused (exit {done}): {refused}; clean it by hand once no"
                                            " run there is live (paired-planning.md, step 6)")
            elif ends is None:
                self.tell(worker, turn, f"{word} is being relayed from {output}, and no record says whether that ends the"
                                        f" planning, so its worktree stays.{peer_cleanup(worker, last)}")
            # The relay is on record before it is sent (as a re-prompt is): a driver stopped inside the
            # unstick leaves ``relaying``, which is attention, never a second relay or an open run.
            self.note(worker, turn, "plan", RELAYING, f"{word} from {output} being sent{cleaned}", stage=stage)
            self.resume(worker, turn, "plan", relay, f"{word} relayed from {output}{cleaned}", self.relay_guard, stage=stage)
            return
        lost, guard = self.peer_receiver(worker, turn, last, worker)
        self.unavailable(worker, turn, last, result.ended, guard, lost)

    def unavailable(self, worker: Worker, turn: int, last: dict[str, Any], what: str, guard: list[str], lost: str) -> None:
        """A peer run that gave no plan: the coordinator's, with the step's UNAVAILABLE message ready."""
        run, critic = str(last.get("run", "")), last.get("stage") == "reconciled"
        word, who, step = ("PEER_CRITIQUE_UNAVAILABLE", "critic", 4) if critic else ("PEER_PLAN_UNAVAILABLE", "peer planner", 3)
        try:
            with open(os.path.join(run, "log"), encoding="utf-8", errors="replace") as f:
                tail = [text.rstrip() for text in f.readlines()[-8:]]
        except OSError:
            tail = ["(no log)"]
        ready = self.turn_file(worker, turn, "unavailable.md")
        write_atomically(ready, f"{word} the {who}'s run {run} {what}. Its log ends:\n\n"
                                + "".join(f"    {text}\n" for text in tail))
        if guard:
            command = shlex.join(unstick_argv(worker, ready, guard))
            action = (f"the worker waits: resume it with the prepared message (`{command}`), or start the {who} again"
                      f" by hand (paired-planning.md, step {step})")
        else:
            action = f"{lost or 'no matching returned turn confirmed'} for {shlex.quote(worker.name)}. Prepared message not sent."
        clean = peer_cleanup(worker, last, resume=bool(guard))
        self.attention(worker, turn, "plan", f"the {who}'s run {shlex.quote(run)} {what}; {action}{clean}", ready,
                       stage=str(last.get("stage", "")))

    def unconfirmed(self, worker: Worker, pr: str) -> str:
        """THE CONFIRM (the header): why the PR's merge is uncovered by posted clearance, or ""."""
        def records(kind: str) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, tuple[str, dict[str, Any]]]]]:
            posted_out: list[tuple[str, dict[str, Any]]] = []
            unresolved_out: list[tuple[str, tuple[str, dict[str, Any]]]] = []
            for path in sorted(glob.glob(glob.escape(self.path("reviews")) + f"/{pr}-{kind}-*.json")):
                base = os.path.basename(path)
                if not re.fullmatch(re.escape(pr) + "-" + kind + r"-[0-9a-f]{12}(\.r[0-9]+)?\.json", base):
                    continue
                try:
                    with open(path, encoding="utf-8") as f:
                        data: Any = json.load(f)
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                rec = cast(dict[str, Any], data)
                if rec.get("comment") and isinstance(rec.get("at"), str):
                    posted_out.append((kind, rec))
                elif not rec.get("comment") and rec.get("post_attempted"):
                    unresolved_out.append((base, (kind, rec)))
            return posted_out, unresolved_out

        def post_of_record(kind: str, rec: dict[str, Any]) -> Post:
            decision = str(rec.get("decision", ""))
            if decision in ("merge", "cleared"):
                verdict = Verdict("clean", 0, 0, "VERDICT: clean")
            elif decision == "unreadable":
                verdict = UNREADABLE
            else:
                verdict = Verdict("blocking", 1, 0, "VERDICT: blocking (1 blocking, 0 suggestions)")
            acc = str(rec.get("acceptance") or "")
            sha = str(rec.get("sha") or "")
            return Post(str(rec.get("comment") or ""), kind, sha, verdict, acc if acc in ACCEPTANCES else "")

        open_posted, open_unresolved = records("at-open")
        conf_posted, conf_unresolved = records("confirm")
        raw_found = [*open_posted, *conf_posted]
        unresolved = [*open_unresolved, *conf_unresolved]
        ids = [comment_id(str(rec.get("comment") or "")) for _, rec in raw_found]
        unique_ids = [cid for cid in ids if cid is not None]
        ats = [str(rec["at"]) for _, rec in raw_found]
        all_distinct_ids = len(unique_ids) == len(raw_found) and len(set(unique_ids)) == len(raw_found)
        manifest = self.prep_manifest(worker.task)
        raw_posts = [post_of_record(kind, rec) for kind, rec in raw_found]
        unresolved_posts = [post_of_record(kind, rec) for _, (kind, rec) in unresolved]
        is_measurement = (
            worker.fields.get("acceptance") == "measurement"
            or manifest.get("acceptance") == "measurement"
            or any(post.measurement for post in raw_posts)
            or any(post.measurement for post in unresolved_posts)
        )
        if unresolved:
            names = ", ".join(sorted(name for name, _ in unresolved))
            if is_measurement:
                return (f"the hand-back reports #{pr} merged (acceptance: measurement), and an unposted review"
                        f" publication is unresolved ({names}); clearance is unverified; the task is being closed")
            if any(post.blocks for post in unresolved_posts):
                return (f"the hand-back reports #{pr} merged, with an unresolved blocking review publication"
                        f" ({names}); clearance is unverified; the task is being closed")
        order_verified = True
        if len(raw_found) <= 1:
            found = raw_found
        elif all_distinct_ids:
            # Exact GitHub comment creation order (HTML #issuecomment-<id> or REST /issues/comments/<id>;
            # immune to 1-second timestamp ties and --posted recovery).
            found = [item for _, item in sorted(zip(unique_ids, raw_found, strict=True), key=lambda pair: pair[0])]
        elif not is_measurement and not unique_ids and len(set(ats)) == len(raw_found):
            # Legacy ordinary records without GitHub comment IDs whose local timestamps are strictly distinct.
            found = sorted(raw_found, key=lambda item: str(item[1]["at"]))
        else:
            # Mixed ID/non-ID URLs, duplicate IDs, tied timestamps, or multi-post measurement records
            # lacking GitHub comment IDs: local records cannot prove GitHub comment order, so fail closed.
            order_verified = False
            found = raw_found
        posts = [post_of_record(kind, rec) for kind, rec in found]
        if not order_verified:
            if is_measurement:
                return (f"the hand-back reports #{pr} merged (acceptance: measurement), and checkpoint comment order"
                        " could not be verified from local records; clearance is unverified; the task is being closed")
            if any(post.blocks for post in posts):
                return (f"the hand-back reports #{pr} merged, with a blocking review and checkpoint comment order"
                        " could not be verified from local records; clearance is unverified; the task is being closed")
            return ""
        if not is_measurement:
            opened = [i for i, post in enumerate(posts) if post.at_open]
            if not opened or not posts[opened[-1]].blocks:
                return ""
            after = [post for post in posts[opened[-1] + 1:] if post.kind == "confirm"]
            plain_msg = (f"the hand-back reports #{pr} merged, with a blocking review and no cleared confirm of the"
                         " merged head on record; the task is being closed")
            if not after or after[-1].blocks:
                return plain_msg
            rc, out, _ = execute(["gh", "pr", "view", pr, "--repo", self.wave.repository, "--json", "headRefOid", "--jq", ".headRefOid"])
            merged_head = out.strip()
            if rc != 0 or not after[-1].matches_head(merged_head) or hold_of(posts, merged_head) is not None:
                return plain_msg
            return ""
        # Measurement-accepted task: shared head-bound checkpoint policy (checkpoint.hold_of).
        opened = [i for i, post in enumerate(posts) if post.at_open]
        after = [post for post in posts[opened[-1] + 1:] if post.kind == "confirm"] if opened else [
            post for post in posts if post.kind == "confirm"
        ]
        candidate = (after[-1] if after else posts[opened[-1]]) if (after or opened) else None
        if candidate is None or candidate.blocks or not candidate.measurement:
            why = hold_of(posts, "", require_measurement=True) or "no clearing measurement checkpoint on record"
            return (f"the hand-back reports #{pr} merged (acceptance: measurement), with no clearing measurement"
                    f" checkpoint of the merged head on record ({why}); the task is being closed")
        rc, out, _ = execute(["gh", "pr", "view", pr, "--repo", self.wave.repository, "--json", "headRefOid", "--jq", ".headRefOid"])
        if rc != 0:
            return (f"the hand-back reports #{pr} merged (acceptance: measurement), and its merged head could not be"
                    f" read from GitHub (gh exit {rc}), so clearance is unverified; the task is being closed")
        why = hold_of(posts, out.strip(), require_measurement=True)
        if why is None:
            return ""
        return (f"the hand-back reports #{pr} merged (acceptance: measurement), with no clearing measurement"
                f" checkpoint of the merged head on record ({why}); the task is being closed")

    def handback(self, worker: Worker, turn: int, message: str, what: Turn) -> None:
        pr = worker.fields.get("pr", "") or what.pr
        kept = self.path("handbacks", f"{worker.task}.md")
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        with open(message, encoding="utf-8", errors="surrogateescape") as f:
            contents = f.read()
        write_atomically(kept, contents)
        visible = "\n".join(line or "" for line in marker_lines(contents))
        runs = [
            path for m in re.finditer(r"^RUN (/[^\r\n]+)\r?$", visible, re.MULTILINE)
            if (path := m.group(1).rstrip()) != "/"
        ]
        if not pr and not runs:
            return self.attention(worker, turn, "handback", "the hand-back names no PR (the row has none, the message no"
                                                            " /pull/<n>); close the task by hand", kept)
        # THE CONFIRM is read, and the coordinator told, before the close: a closed row is served no
        # more, so a driver killed after the close could never come back to say it.
        uncovered = self.unconfirmed(worker, pr) if pr else ""
        if uncovered:
            self.tell(worker, turn, uncovered, kept)
        form = ["--pr", pr] if pr else ["--no-pr", *[arg for directory in runs for arg in ("--run", directory)]]
        done = self.call("board", "close", self.wave.wave, worker.task, *form, "--evidence", f"hand-back {kept}", gated=True)
        silent = f"board close exit {done.rc}"
        if done.rc != 0:
            return self.attention(worker, turn, "handback", f"board close refused: {refusal_of(done, silent)}", kept)
        said = substitution(done.out).splitlines()[-1] if done.out.strip() else silent
        if uncovered:
            return self.note(worker, turn, "handback", "attention", f"{uncovered} ({said})", file=kept)
        self.note(worker, turn, "handback", "answered", said)

    # --- the queue ----------------------------------------------------------------------------------

    def open_boxes(self, capacity: dict[str, int], wave: Wave | None = None) -> list[str]:
        """THE PLACEMENT AT LAUNCH (the header): the boxes an entry that names none may go to, in the capacity's order.
        ``wave``: read by that copy of the wave file, not the driver's own."""
        hosted = hosts_of(wave or self.wave)
        return [box for box in capacity if box in hosted]

    def cpu_places(self, box: str) -> int | None:
        """THE CPU PLACES (the header) of ``box`` by the registry as last read (``snapshot``), or None where its tokens do not bound it."""
        # Every spec is read whatever one says: a slot refuses under one that does not read.
        shared, tokens, cap = box_cpu_on_tokens(self.cfg, box), box_gpu_tokens(self.cfg, box), box_correctness_slots(self.cfg, box)
        if shared or tokens >= cap:
            return None
        reservation = Reservation(cap, "", False) if slot_reservations(self.outstanding() or [], box) else None
        return len(slot_order(cap, tokens, True, reservation, lane_slot(cap, tokens, reservation), False))

    @staticmethod
    def unnamed_on(tasks: list[Queued], rows: dict[str, dict[str, str]], ends: dict[str, dict[str, Any]]) -> dict[str, set[str]]:
        """THE CPU PLACES' count (the header): for each box, the tasks there that take one. ``ends``: each task's last launch line."""
        named = {q.task: q.names_box for q in tasks}
        found: dict[str, set[str]] = {}
        for task in {*rows, *ends}:
            row, end = rows.get(task), ends.get(task, {})
            if row is None:
                box = str(end.get("holds") or "")
            else:
                live = row.get("transport") == "cli" and state_word(row.get("state", "")) not in DONE_STATES
                box = row.get("agent_host", "") if live else ""
            launched = end.get("status") == "answered" or bool(end.get("holds"))  # a cue or a refused prep launched nothing
            if box and not named.get(task, not launched):
                found.setdefault(box, set()).add(task)
        return found

    def tell_closed(self, queued: Queued, box: str, home: str) -> None:
        """THE CPU PLACES (the header): once per box, that it has none for a due task that could go there but for that."""
        if box in self.closed_told:
            return
        how = f"in its hosts, beside {home}, where it is prepared" if home else "in its host or hosts"
        self.tell(Worker(queued.task, "", box, {}), LAUNCH,
                  f"{box} takes no task that names no box: its GPU tokens and the loop's reserved slot leave an ordinary --cpu batch"
                  f" no slot there. Such a task goes to another box, or waits; to start this one there, name {box} {how}")
        self.closed_told.add(box)

    def opened_since(self, capacity: dict[str, int]) -> list[str]:
        """A BOX ADDED SINCE (the header): the open boxes by the file as it stands."""
        return self.open_boxes(capacity, wave_now(self.wave))

    @staticmethod
    def boxes_of(queued: Queued, open_boxes: list[str]) -> list[str]:
        """THE PLACEMENT AT LAUNCH (the header): the boxes the entry may be placed on, in its order."""
        if queued.host:
            return [queued.host]
        return [box for box in (queued.hosts or open_boxes) if box not in queued.legs]

    def launch_boxes(self, queued: Queued, open_boxes: list[str], row: dict[str, str] | None, last: dict[str, Any] | None) -> list[str]:
        """Where a waiting entry may still launch: the host it names; else the box its pending row was prepared
        on (alternatives are considered separately for A MOVE); else the boxes
        it may be placed on, which an approved re-prep (``last``: the ledger's ``reassignment``) narrows to the
        box its approval names."""
        prepared = (row or {}).get("agent_host", "")
        if not queued.host and prepared:
            return [prepared]
        boxes = self.boxes_of(queued, open_boxes)
        again: Any = last.get("reassignment") if last is not None and last.get("status") in ("unpreparing", "unprepared") else None
        approved: Any = cast(dict[str, Any], again).get("host") if isinstance(again, dict) else None
        return [approved] if approved in boxes else boxes

    def unplaced(self, capacity: dict[str, int], waiting: list[Queued], open_boxes: list[str], rows: dict[str, dict[str, str]]) -> str:
        """Why the queue is refused for a CLI task not yet launched (``waiting``) with a box that has no capacity,
        or no box at all, or "". A task prepared already is read by the box it was prepared on, alone."""
        for queued in waiting:
            what = f"{self.path('queue.json')}: task {json.dumps(queued.task)}"
            prepared = self.launch_boxes(queued, open_boxes, rows.get(queued.task), None)
            if not queued.host and rows.get(queued.task, {}).get("agent_host"):
                if prepared[0] not in capacity:
                    return f"{what} is prepared on {prepared[0]!r}, which has no capacity"
                continue
            boxes = self.boxes_of(queued, open_boxes)
            for box in boxes:
                if box not in capacity:
                    return f"{what}: host {box!r} has no capacity"
                if queued.hosts and box not in hosts_of(self.wave):
                    if box in hosts_of(wave_now(self.wave)):
                        return f"{what}: hosts names {box!r}, {self.restart_to_take()}"
                    return (f"{what}: hosts names {box!r}, which is neither the wave file's agent host nor one of its hosts"
                            f" (it has: {', '.join(self.wave.hosts) or 'none'}), so no worker can be placed there")
            if not boxes:
                if not queued.hosts and (added := self.boxes_of(queued, self.opened_since(capacity))):
                    return f"{what} names no host, and the only box open to it is {', '.join(map(repr, added))}, {self.restart_to_take()}"
                return (f"{what}: its hosts are all legs of it" if queued.hosts else
                        f"{what} names no host, and no box with a capacity is open to it: one the wave file hosts"
                        " that is no leg of the task")
        return ""

    def restart_to_take(self) -> str:
        """A BOX ADDED SINCE (the header): what a refusal says of a box that only the file as it stands has."""
        stop = shlex.quote(self.path("drive.stop"))
        return (f"which the wave file has now and had not when this driver started: restart the driver to take it (touch {stop}, and once"
                " the driver has exited, remove that file and start wave drive again)")

    def tell_held(self, held: list[Queued]) -> None:
        """A HELD ENTRY (the header). Told apart from the launch scan, which can end before it reaches one."""
        for queued in held:
            if self.held_told.get(queued.task) != queued.unknown:
                self.tell(Worker(queued.task, "", "", {}), LAUNCH, f"{queued.unknown}. Such a key may be a condition on the task, so it is not"
                          " launched, and a task queued after it waits; the rest of the queue goes on. Correct the entry, restart the"
                          " driver if the key is newer than it, or launch the task by hand")
        self.held_told = {queued.task: queued.unknown for queued in held}

    def tell_names(self, told: dict[str, str]) -> None:
        """A TAKEN NAME and AN UNRESOLVED ENTRY (the header): what ``issue_names`` says of each entry, once while it says the same."""
        for task, why in told.items():
            if self.names_told.get(task) != why:
                self.tell(Worker(task, "", "", {}), LAUNCH, why)
        self.names_told = told

    def tell_drained_legs(self, slot: Worker, queued: Queued, capacity: dict[str, int]) -> None:
        for box in sorted(queued.drained_legs(capacity)):
            if (slot.task, box) not in self.legs_told:
                role = "triage box" if box in queued.triage_boxes else "leg"
                self.tell(slot, LAUNCH, f"its {role} {box} is drained (capacity 0 in queue.json). This does not hold the task."
                                       " Move the work or warn the worker before using the box.")
                self.legs_told.add((slot.task, box))

    def tell_drained(self, capacity: dict[str, int], waiting: list[Queued], rows: dict[str, dict[str, str]],
                     open_boxes: list[str], alternatives: dict[str, list[str]]) -> None:
        """A DRAINED BOX (the header): each due entry it holds or warns. A pass of its own, since the
        launch scan ends at the first task the halt or THE GATE turns away."""
        held = {q.task: ",".join(boxes) for q in waiting if not q.triage
                for boxes in [self.launch_boxes(q, open_boxes, rows.get(q.task), self.last(Worker(q.task, "", q.host, {}), LAUNCH))]
                if all(capacity[box] == 0 for box in boxes + alternatives.get(q.task, []))}
        self.drain_told = {task: boxes for task, boxes in held.items() if self.drain_told.get(task) == boxes}
        self.legs_told.intersection_update((q.task, box) for q in waiting for box in q.drained_legs(capacity))
        for queued in waiting:
            if queued.triage or any(state_word(rows.get(dep, {}).get("state", "")) not in LANDED for dep in queued.after):
                continue
            slot = Worker(queued.task, "", queued.host, {})
            self.tell_drained_legs(slot, queued, capacity)
            if queued.task not in held or queued.task in self.drain_told:
                continue
            where = (f"its host {queued.host} is drained (capacity 0 in queue.json), so it is not launched there; it waits until the"
                     " capacity is raised or its entry names another host" if queued.host else
                     f"every box it may launch on is drained (capacity 0 in queue.json: {held[queued.task]}), so it is not"
                     " launched; it waits until a capacity is raised")
            self.tell(slot, LAUNCH, f"the queued task is due, and {where}")
            self.drain_told[queued.task] = held[queued.task]

    def available_boxes(self, slot: Worker, boxes: list[str]) -> list[str]:
        """Exclude windows from the final choice and probe fallback. Only a due task gets launch advice."""
        blocked = self.snapshot().blocked
        if len(boxes) == 1 and boxes[0] in blocked:
            told = [r.get("launch_window") for r in self.attention_records() if r.get("task") == slot.task]
            for identity, facts in blocked[boxes[0]].items():
                if identity not in told:
                    self.tell(slot, LAUNCH, f"waiting to launch on {one_line(boxes[0])}: {facts}; launch by hand to start it sooner",
                              launch_window=identity)
        return [box for box in boxes if box not in blocked]

    def collect_launch_wakes(self) -> None:
        """Finish even a wake whose entry has left the queue. Only a fresh probe can admit a box."""
        last = {e["task"]: e for e in self.ledger if e.get("turn") == WAKE}
        for key, entry in last.items():
            if entry.get("status") != WAKING:
                continue
            box, task, where = entry["box"], entry["queued"], entry.get("run", "")
            end = self.wake_end(box, where) if where else (-1, f"the wake of {box} was meant and its run is unrecorded")
            if end is None:
                # After a restart the booting box might answer before the anchor or WSL is ready.
                self.shut[box] = now() + RETRY
                self.asleep.add(box)
                continue
            status, why = end
            if status == 0 or not where:
                self.shut.pop(box, None)
                self.asleep.discard(box)
                self.shut_told.pop(box, None)
            if status != 0:
                self.tell(Worker(task, "", box, {}), LAUNCH, why, os.path.join(where, "log") if where else "")
            self.note(Worker(key, "", box, {}), WAKE, "wake", "woke" if status == 0 else "unwoken", why, box=box, queued=task)

    def wake_for(self, slot: Worker, sleepers: list[str]) -> str:
        """One launch wake at a time for this task and physical box. Return the place to count this pass."""
        if not sleepers:
            return ""
        rows = execution.endpoint_map(self.cfg)
        history = [e for e in self.ledger if e.get("turn") == WAKE]
        latest = {e["task"]: e for e in history}
        running = {key: e["queued"] for key, e in latest.items() if e["status"] == WAKING}
        for box in sleepers:
            refused, anchor, script = self.wakeable(box, rows)
            if refused or rows is None:
                if self.wake_told.get(box) != refused:
                    self.tell(slot, LAUNCH, f"{box} is not woken: {refused}; wake it by hand")
                    self.wake_told[box] = refused
                continue
            self.wake_told.pop(box, None)
            key = "wake:" + box_key(box, rows)
            if key in running:
                return box
            if slot.task in running.values() or any(e["task"] == key and e["queued"] == slot.task for e in history):
                continue
            if self.wake_lease(box) != 0:
                return ""
            target = Worker(key, "", box, {})
            failed = self.send_wake(target, WAKE, "wake", box, anchor, script, queued=slot.task)
            if failed:
                self.tell(slot, LAUNCH, failed)
                self.note(target, WAKE, "wake", "unwoken", failed, box=box, queued=slot.task)
                return ""
            return box
        return ""

    def place(self, queued: Queued, ranked: list[str]) -> str:
        """THE PROBE: try boxes with a free place in order, remembering why each failed."""
        for host in ranked:
            if host in self.unread.values() and (queued.host or host == self.wave.agent_host):
                continue  # THE FILL (the header): no probe below would find that the box still does not answer
            if queued.host:
                return host
            if now() < self.shut.get(host, 0):
                continue
            if host == self.wave.agent_host:
                return host
            done = self.call("refresh", host)
            why = refresh_refusal(done)
            unresolved = done.rc == 4 and refused(done.out).startswith(f"REFRESH UNRESOLVED {host}:")
            self.asleep.discard(host)
            if done.rc == 4 and not unresolved:
                self.asleep.add(host)
            if done.rc == 0:
                self.shut_told.pop(host, None)
                return host
            self.shut[host] = now() + RETRY
            if self.shut_told.get(host) != why:
                self.tell(Worker(queued.task, "", host, {}), LAUNCH,
                          f"no task is placed on {host} (asked again every {RETRY} s): {why};"
                          f" {'no wake mends a name: check it' if unresolved else 'wake or repair the box'}, or drain it"
                          " (capacity 0 in queue.json)")
                self.shut_told[host] = why
        return ""

    def launches(self, doc: dict[str, Any]) -> None:
        """THE QUEUE (the header): every due task started, each on a box with room (THE FILL)."""
        self.collect_launch_wakes()
        rows = dict(rows_of(doc))
        queue = read_queue(self.wave)
        if queue is None:
            return
        waiting: list[Queued] = []  # the CLI tasks not yet launched (A DRAINED BOX, the header)
        held: list[Queued] = []  # A HELD ENTRY (the header): those not yet launched
        open_boxes: list[str] = []  # THE PLACEMENT AT LAUNCH: where an entry that names no box may go
        if isinstance(queue, tuple):
            ahead = [q for q in queue[1]
                     if not past_launch(self.last(Worker(q.task, "", q.host, {}), LAUNCH), rows.get(q.task), BEGUN)]
            waiting = [q for q in ahead if not q.native and not q.unknown]
            held = [q for q in ahead if q.unknown]
            try:
                open_boxes = self.open_boxes(queue[0]) if any(not q.names_box for q in waiting) else []
                for box in open_boxes:
                    self.cpu_places(box)  # a spec that does not read refuses the queue here
                queue = self.unplaced(queue[0], waiting, open_boxes, rows) or queue
            except SpecError as exc:
                queue = f"{self.path('queue.json')}: a task that names no host cannot be placed: {exc}"
        if not self.wave.vars.get("MAIN"):
            queue = f"{self.wave.path} names no vars.MAIN, the branch a queued task is prepared at"
        if isinstance(queue, str):
            if queue != self.queue_refusal:
                self.say(f"DRIVE QUEUE REFUSED {self.wave.wave}: {queue}; nothing is launched until it reads")
                self.tell_queue(f"the queue is refused: {queue}; nothing is launched until it reads")
            self.queue_refusal = queue
            return
        self.queue_refusal = ""
        capacity, tasks = queue
        queued_tasks = {task.task for task in tasks}
        # A valid preparation can name a box a fresh placement could never use. Never undo it
        # for a move that would leave the entire queue invalid on the next tick.
        alternatives: dict[str, list[str]] = {}
        for q in waiting:
            pending = rows.get(q.task)
            if (pending and not q.host and not q.reassignment_reason and not pending.get("reassignment_reason")
                    and not self.unplaced(capacity, [q], open_boxes, {})):
                alternatives[q.task] = [b for b in self.boxes_of(q, open_boxes) if b != pending.get("agent_host")]
        self.tell_held(held)
        taken, doubted = issue_names(wave_now(self.wave), waiting, rows)
        self.tell_names({**taken, **doubted})
        self.tell_drained(capacity, [q for q in waiting if q.task not in taken], rows, open_boxes, alternatives)
        live = slots_held(doc)
        # A SLOT HELD (the header): a launch that may have started a worker whose row does not say so yet.
        launch_ends: dict[str, dict[str, Any]] = {}
        for entry in self.ledger:
            if entry.get("turn") != LAUNCH:
                continue
            launch_ends[str(entry.get("task"))] = entry
            # A host refusal can outlive the task that moved away and launched elsewhere.
            if entry.get("shut") and entry.get("next", 0) > now():
                box = entry["shut"]
                self.shut[box] = max(self.shut.get(box, 0), entry["next"])
        for task, entry in launch_ends.items():
            if entry.get("holds") and state_word(rows.get(task, {}).get("state", "pending")) == "pending":
                live[str(entry["holds"])] = live.get(str(entry["holds"]), 0) + 1
        unnamed = self.unnamed_on(tasks, rows, launch_ends)
        began: float | None = None  # THE FILL: when this tick's first start began
        self.unread = {}

        def free(queued: Queued, box: str) -> int:
            """FREE (the header). A prepared task's own box is asked for its capacity alone: it has its CPU place."""
            places, home = capacity[box] - live.get(box, 0), rows.get(queued.task, {}).get("agent_host", "")
            if queued.names_box or box == home or (cpu := self.cpu_places(box)) is None:
                return places
            if cpu == 0 and capacity[box] > 0:
                self.tell_closed(queued, box, home)
            return min(places, cpu - len(unnamed.get(box, ())))

        def ranked(queued: Queued, boxes: list[str]) -> list[str]:
            """Most free places first, retaining queue order on ties."""
            return sorted((box for box in boxes if free(queued, box) > 0), key=lambda box: -free(queued, box))

        def take_cpu(queued: Queued, box: str) -> None:
            if not queued.names_box:
                unnamed.setdefault(box, set()).add(queued.task)

        def take(queued: Queued, box: str) -> None:
            live[box] = live.get(box, 0) + 1
            take_cpu(queued, box)

        for queued in tasks:
            slot = Worker(queued.task, "", queued.host, {})
            last = self.last(slot, LAUNCH)
            row = rows.get(queued.task)
            if past_launch(last, row, (*FINAL, CUED)):
                continue
            if last is not None and last.get("status") == "launching":
                self.attention(slot, LAUNCH, "launch", "a launch of the task was begun and its end was not recorded (the driver stopped"
                                                       f" meanwhile): read its worker's status on {last.get('holds')}; the task is yours from here",
                               holds=last.get("holds"))
                continue
            if queued.unknown or queued.task in taken:
                continue  # A HELD ENTRY, A TAKEN NAME or AN UNRESOLVED ENTRY (the header): already told
            states = {dep: state_word(rows.get(dep, {}).get("state", "")) for dep in queued.after}
            ended = ended_after(queued, rows)
            if ended:
                self.attention(slot, LAUNCH, "launch", f"the queued task cannot come due: {', '.join(ended)}, which it comes after, ended"
                                                       f" without a merge ({states[ended[0]]}); launch it by hand, or take it off the queue")
                continue
            missing = tuple(sorted(dep for dep in states if dep not in rows and dep not in queued_tasks))
            if not missing:
                self.queue_missing.pop(queued.task, None)
            if any(word not in LANDED and dep not in missing for dep, word in states.items()):
                continue
            if queued.triage:
                # A TRIAGE ENTRY (the header): under a halt with an id, one final cue; never prepared or launched here.
                if missing and self.queue_missing.get(queued.task) == missing:
                    continue
                standing, generation = self.halt_read()
                if standing not in (0, 1):
                    return  # a halt that did not answer is the next tick's, for every task
                if not generation:
                    why = ("no halt stands" if standing == 0
                           else "the standing halt has no id (a legacy marker, or one halted could not read), so no triage can name it")
                    if self.triage_told.get(queued.task) != why:
                        self.tell(slot, LAUNCH, f"the queued triage entry waits: {why}; it is cued as the triage owner under a halt"
                                               " with an id (take it off the queue if its triage is over)")
                        self.triage_told[queued.task] = why
                    continue
                if missing:
                    self.tell_missing(slot, queued, missing)
                    continue
                self.tell_drained_legs(slot, queued, capacity)
                boxes = f", its triage boxes {','.join(queued.triage_boxes)}" if queued.triage_boxes else ""
                flags = f", prep with {shlex.join(queued.prep_flags())}" if queued.prep_flags() else ""
                self.attention(slot, LAUNCH, "launch", f"{queued.task} is due as the triage owner of halt {generation}: its triage reason"
                                                       f" {queued.triage!r}{boxes}{flags}")
                continue  # a cue starts nothing: the scan goes on
            if queued.native:
                # A NATIVE ENTRY (the header): cued once when due, and never prepared, launched or counted.
                if missing and self.queue_missing.get(queued.task) == missing:
                    continue
                if self.halt_read()[0] == 1:
                    continue  # A TRIAGE ENTRY (the header): a halt holds this entry, not the scan
                if not self.admits(slot):
                    return  # a halt, a closed gate or an unreachable anchor is the next tick's, for every task
                if missing:
                    self.tell_missing(slot, queued, missing)
                    continue
                merged = f"its after tasks {', '.join(queued.after)} merged" if queued.after else "it waits on no task"
                prep_flags = "".join([f" --tier {queued.tier}" if queued.tier else "",
                                      f" --acceptance {queued.acceptance}" if queued.acceptance else "",
                                      f" --stage {queued.stage}" if queued.stage else "",
                                      f" {shlex.join(queued.prep_flags())}" if queued.prep_flags() else ""])
                self.tell(slot, LAUNCH, f"{queued.task} is due: launch it ({merged}, launches not halted, the launch gate open):"
                                       f" wave prep{prep_flags}, then gate --wait right before the spawn")
                self.note(slot, LAUNCH, "launch", CUED, f"{queued.task} is due ({merged}); the coordinator launches it")
                continue  # a cue starts nothing: the scan goes on
            boxes = self.launch_boxes(queued, open_boxes, row, last)
            others = alternatives.get(queued.task, [])
            if all(capacity[box] == 0 for box in boxes + others):
                continue  # A DRAINED BOX (the header): ``tell_drained`` told it, and its prepared record is read once the capacity is raised
            record = self.prepared(queued.task) if row is not None else None
            given = [queued.host] if queued.host else list(queued.hosts)
            if record is not None and (record.host not in capacity or given and record.host not in given):
                names = (f"the queue names {', '.join(given)} for it" if given and record.host not in given else
                         "queue.json gives that box no capacity")
                self.attention(slot, LAUNCH, "launch", f"the task is prepared on {record.host}, and {names}:"
                                                       " a prepared task launches where it was prepared; launch it by hand")
                continue
            # Check saved prep manifest even when the board row is already absent (a rowless fenced unprep).
            manifest = self.prep_manifest(queued.task)
            if manifest:
                if manifest.get("plan_gate"):
                    self.attention(slot, LAUNCH, "launch", "the task is prepared with --plan-gate, which no queue entry says, and"
                                   " a stale one would be prepared again without it: the queue leaves it to you. Launch it by hand"
                                   " (wave launch, with --plan-only before the launch gate opens); to drop the gate, wave unprep,"
                                   " prep it without --plan-gate and launch it by hand too")
                    continue
                if why := prepared_otherwise(manifest, queued):
                    if self.prep_told.get(queued.task) != why:
                        self.tell(slot, LAUNCH, why)
                        self.prep_told[queued.task] = why
                    continue
                self.prep_told.pop(queued.task, None)
            home = record.host if record else ""
            steps: Any = manifest.get("done")
            fenced = isinstance(steps, list) and cast(list[Any], steps)[-1:] == [FENCE]
            if (not home or "reassignment" in manifest or home != (row or {}).get("agent_host", "")
                    or (fenced and "moving_from" not in manifest)):
                others = []
            # A host refusal shuts the box until exactly the retry deadline. Waiting out
            # that deadline before looking elsewhere would send the task straight back.
            if not fenced and last and last.get("status") == "retry" and now() < float(last.get("next", 0)):
                if not others or last.get("shut") != home:
                    continue
            if home:
                boxes = [home]
            gone = home and not queued.host and (capacity[home] == 0 or now() < self.shut.get(home, 0))
            if not ranked(queued, boxes + others if gone else boxes):
                continue
            if missing and self.queue_missing.get(queued.task) == missing:
                continue  # already told: do not spend another potentially blocking gate read on it
            if row is None and self.drifted(slot, queued):
                continue  # THE DRIVER'S CONFIG (the header): nothing is prepared, and the next task may start
            if self.halt_read()[0] == 1:
                continue  # A TRIAGE ENTRY (the header): a halt holds this entry, not the scan
            if not self.admits(slot):
                return  # a closed gate or an unreachable anchor (or halt) is the next tick's, for every task
            if missing:
                self.tell_missing(slot, queued, missing)
                continue  # a missing prerequisite must not hold up another due task
            if began is not None:
                if now() - began >= FILL:
                    return  # THE FILL (the header): the returned turns are answered before the next start
                self.halt = None
                if self.halt_read()[0] != 0:
                    return  # ...and a halt raised since the pass began ends it: a prep under one is refused, final
            boxes = self.available_boxes(slot, boxes)
            if not boxes:
                continue
            began = now() if began is None else began
            host = self.place(queued, ranked(queued, boxes))
            if not host and others and (capacity[home] == 0 or now() < self.shut.get(home, 0)):
                # A window on the prepared host already stopped this entry above. Filter
                # alternatives too, without issuing a single-host notice for a fallback.
                boxes = self.available_boxes(slot, [home, *others])
                host = self.place(queued, ranked(queued, [box for box in boxes if box != home]))
            if not host:
                sleepers = [box for box in ranked(queued, boxes) if box in self.asleep and now() < self.shut.get(box, 0)]
                if not queued.host and (waiting_on := self.wake_for(slot, sleepers)):
                    take(queued, waiting_on)
                continue
            lines = len(self.ledger)
            if home and host != home:
                if self.drifted(slot, queued):
                    continue
                self.unprepare(slot, f"{home} is shut or drained and {host} has room", away=home, drained=capacity[home] == 0)
            else:
                self.start(queued, slot, row, record, last, host)
                if any(e.get("status") == "launching" for e in self.ledger[lines:]):
                    take_cpu(queued, host)  # its launch was attempted, so it stands prepared there even where that was refused
            if unread := self.unread.get(queued.task):
                take(queued, unread)
                continue  # THE FILL (the header): the task waits on its box, whose place it keeps
            end = self.ledger[-1] if len(self.ledger) > lines else {}
            if end.get("status") in ("answered", "unprepared") or end.get("holds"):
                # THE FILL (the header): launched, A SLOT HELD, or un-prepared and due again: the place is taken for the pass.
                take(queued, host)
            if end.get("status") not in ("answered", "attention", "unprepared"):
                return  # a refusal that may clear, or a read that did not answer: the next tick's, for every task

    def drifted(self, slot: Worker, queued: Queued) -> bool:
        """THE DRIVER'S CONFIG (the header): the wave file differs from this driver's copy, told once per difference."""
        try:
            with open(self.wave.path, encoding="utf-8") as f:
                found = launch_config(parse_wave(self.wave.path, json.load(f)), queued.profile)
            drift = config_drift(launch_config(self.wave, queued.profile), found)
        except (OSError, ValueError) as exc:
            drift = unreadable_wave(exc)
        if not drift:
            self.drifts.pop(queued.task, None)
            self.drift_told &= set(self.drifts.values())  # a difference no task holds any more is told again if it comes back
            return False
        self.tell_drift(slot, queued, drift)
        return True

    def codex_login(self, slot: Worker, host: str, status: dict[str, Any] | None) -> None:
        """THE CODEX LOGIN (the header)."""
        ended = status is not None and status.get("codex_login") == "ended"
        if ended and not any(r.get("codex_login") == host for r in self.attention_records()):
            self.tell(slot, LAUNCH, f"{CODEX_ENDED.format(box=host)} (said once for the box; launches there go on)", codex_login=host)

    def tell_drift(self, slot: Worker, queued: Queued, drift: str) -> None:
        """THE DRIVER'S CONFIG's one non-final line, said once per difference: a wave-level key's edit, the same for
        every queued task, or a profile's, the same for every task under it, is one line, not one a task."""
        self.drifts[queued.task] = drift
        if drift not in self.drift_told:
            self.tell(slot, LAUNCH, f"the wave file changed since this driver started, so no queued task it differs for is prepared:"
                                   f" {drift}; revert the edit, or restart the driver to take it")
            self.drift_told.add(drift)

    def tell_missing(self, slot: Worker, queued: Queued, missing: tuple[str, ...]) -> None:
        """The missing-prerequisite notice (THE QUEUE, the header), told once per unchanged list: one text for every kind."""
        which, then = (("queued triage task", "it is cued when they merge, if a halt with an id still stands") if queued.triage
                       else ("queued native task", "it is cued when they merge") if queued.native
                       else ("queued task", "this task will still start when they merge"))
        self.tell(slot, LAUNCH, f"the {which} waits only on after tasks with no row or queue entry: {', '.join(missing)};"
                               f" check their names, or launch them when ready; {then}")
        self.queue_missing[queued.task] = missing

    def prepared(self, task: str) -> Record | None:
        """A prepared task's launch record, or None when its manifest does not read (``wave launch`` says why)."""
        try:
            return read_manifest(self.path("prep", f"{task}.json"), task)[1]
        except Stop:
            return None

    def prep_manifest(self, task: str) -> dict[str, Any]:
        """The manifest's recovery fields, including any fence left by a stopped unprep."""
        try:
            with open(self.path("prep", f"{task}.json"), encoding="utf-8") as f:
                data: Any = json.load(f)
        except (OSError, ValueError):
            return {}
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    def approved_reassignment(self, queued: Queued, saved: object, host: str) -> dict[str, str] | None:
        """The matching saved approval, or None when the queue's resolved inputs require attention. A key this
        driver does not know is no match: it may be a condition of the approval (waveprep's ``REASSIGNMENT_KEYS``)."""
        if not isinstance(saved, dict):
            return None
        approval = cast(dict[str, object], saved)
        reason = approval.get("reason")
        if not isinstance(reason, str) or not valid_reassignment_reason(reason) or queued.reassignment_reason not in ("", reason):
            return None
        try:
            _, issue, source = resolve_subject(self.wave, queued.task, queued.issue, queued.source)
        except ValueError:
            return None
        expected = reassignment_of(self.wave.wave, reason, issue, source, self.wave.profiles[queued.profile], host)
        return expected if expected == approval else None

    def gate_open(self, slot: Worker) -> bool:
        """THE GATE (the header)."""
        if now() < self.gate_next:
            return False
        done = self.call("gate", "--target-repo", self.wave.repository, "--base-branch", self.wave.vars["MAIN"], "--no-wait", gated=True)
        if done.rc != 4:
            self.gate_pending_tip = None
            self.gate_pending_told = False
            self.gate_idle_since = None
        if done.rc == 0:
            self.gate_refusal = ""
            return True
        if done.rc == 4:
            rc, tip, _ = execute(["git", "-C", self.wave.checkout, "ls-remote", "origin",
                                  f"refs/heads/{self.wave.vars['MAIN']}"], timeout=10)
            fields = tip.split()
            sha = fields[0] if rc == 0 and len(fields) == 2 and SHA40.fullmatch(fields[0]) and fields[1] == f"refs/heads/{self.wave.vars['MAIN']}" else ""
            stamp = now()
            if sha != self.gate_pending_tip:
                self.gate_pending_tip, self.gate_pending_since, self.gate_pending_told = sha, stamp, False
                self.gate_idle_since = None
            activity = read_activity(done.err, sha)
            if activity is not Activity.NONE:
                self.gate_idle_since = None
            elif self.gate_idle_since is None:
                self.gate_idle_since = stamp
            if self.gate_idle_since is not None and stamp - self.gate_idle_since >= GATE_REMINDER:
                self.tell(slot, LAUNCH, f"the launch gate cannot judge this tip ({sha}). For at least {GATE_REMINDER} s,"
                          " snapshots have shown no verdict, no run in flight and no pending source. Check which workflow has no verdict.")
                self.gate_idle_since = stamp
                self.gate_pending_told = True
            elif not self.gate_pending_told and stamp - self.gate_pending_since >= 600:
                self.tell(slot, LAUNCH, f"the launch gate has stayed pending ({GATE_ACTIVITY[activity]}) for at least 600 s;"
                          f" tip sample {sha or 'unreadable'};"
                          " no queued task is admitted; retrying next tick")
                self.gate_pending_told = True
            return False  # pending snapshot or unanswered anchor: try the next tick
        self.gate_next = now() + RETRY
        lines = [line for line in (substitution(done.out) + "\n" + done.err).splitlines() if line.strip()]
        why = lines[-1].strip() if lines else f"gate exit {done.rc}"
        if why != self.gate_refusal:
            self.tell(slot, LAUNCH, f"the launch gate refuses, so no queued task is prepared or launched until it passes (read again every {RETRY} s): {why}")
        self.gate_refusal = why
        return False

    def next_launch_id(self, task: str) -> str:
        """Next 1-based launch-attempt id for ``task``, past both recorded ``launching`` lines and ids."""
        prefix = launch_attempt_id(self.wave.wave, task, 1).rsplit("-", 1)[0] + "-"
        pattern = re.compile(re.escape(prefix) + r"([1-9][0-9]*)")
        seen = 0
        highest = 0
        for e in self.ledger:
            if e.get("task") != task or e.get("turn") != LAUNCH:
                continue
            if e.get("status") == "launching":
                seen += 1
            lid = e.get("launch_id")
            if isinstance(lid, str) and (m := pattern.fullmatch(lid)):
                highest = max(highest, int(m.group(1)))
        return launch_attempt_id(self.wave.wave, task, max(seen, highest) + 1)

    def unprepare(self, slot: Worker, moved: str, approval: dict[str, str] | None = None, *,
                  away: str | None = None, drained: bool = False) -> None:
        """Both stale and displaced preparations pass through the same fenced removal."""
        bound = (["--reassignment-approval", json.dumps(approval)] if approval is not None else
                 ["--host-away", away] if away else [])
        done = self.call("wave", "unprep", self.wave.path, slot.task, HOST_STATUS_ARG, *bound, gated=True)
        silent = f"wave unprep exit {done.rc}"
        said = refusal_of(done, silent) if done.rc != 0 else (substitution(done.out).splitlines() or [silent])[-1]
        if HOST_READ_LINE + slot.task in done.out.splitlines() or done.rc not in (4, HOST_UNREAD):
            self.unread_told.pop(slot.task, None)
        if done.rc == 4:
            return  # a read that did not answer: the next tick's
        if done.rc == HOST_UNREAD:
            # The manifest's box, not the pass's choice: a rowless fenced entry can be placed elsewhere.
            if (record := self.prepared(slot.task)) is not None:
                self.unread[slot.task] = record.host
                if self.unread_told.get(slot.task) != record.host:
                    self.tell(slot, LAUNCH, f"{moved}, and the task waits on {record.host}, which its un-prepare cannot read"
                                            f" (tried again each tick): {said}; wake or repair the box")
                    self.unread_told[slot.task] = record.host
            return
        if away and done.rc == KEEP_PREP:
            if drained:
                return self.attention(slot, LAUNCH, "launch", f"{away} is drained and the checkout prevents a move."
                                      f" Inspect it by hand before unpreparing or launching this task: {said}")
            if not any(e.get("kept") == away for e in self.turn_lines(slot, LAUNCH)):
                self.tell(slot, LAUNCH, f"{said}. Keeping the preparation for a retry on {away}")
            # A refused launch alternating with a refused move is still one retry sequence.
            tries = (self.last(slot, LAUNCH) or {}).get("tries", 0)
            return self.note(slot, LAUNCH, "launch", "retry", said, kept=away, tries=tries, next=now() + RETRY)
        if done.rc != 0:
            return self.attention(slot, LAUNCH, "launch", f"{moved}, and its un-prepare"
                                                          f" refused: {said}; it is yours")
        if approval is not None:
            return self.note(slot, LAUNCH, "launch", "unprepared", said, reassignment=approval)
        self.tell(slot, LAUNCH, f"{moved}: un-prepared, to be prepared again at the tip under its own id: {said}")
        self.note(slot, LAUNCH, "launch", "unprepared", said)

    def start(self, queued: Queued, slot: Worker, row: dict[str, str] | None, record: Record | None, last: dict[str, Any] | None,
              host: str) -> None:
        """One due task on ``host``: its prepared record's box, else the one THE PLACEMENT AT LAUNCH chose."""
        main = self.wave.vars["MAIN"]
        checkout = self.wave.checkout
        fetched = execute(["git", "-C", checkout, "fetch", "-q", "origin", main])[0]
        rc, sha, _ = execute(["git", "-C", checkout, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{main}^{{commit}}"])
        if fetched != 0 or rc != 0 or not SHA40.fullmatch(sha.strip()):
            return  # the remote did not answer: the next tick's
        manifest = self.prep_manifest(queued.task)
        steps: Any = manifest.get("done")
        fenced = isinstance(steps, list) and cast(list[Any], steps)[-1:] == [FENCE]
        stale = fenced or (record is not None and record.base != sha.strip())
        checkpoint = (last if last is not None and last.get("status") in ("unpreparing", "unprepared")
                      and "reassignment" in last else None)
        approval: dict[str, str] | None = None
        if (stale and ("reassignment" in manifest or (row and row.get("reassignment_reason")))) or checkpoint is not None:
            if checkpoint is not None and not manifest and row is None:
                approval = self.approved_reassignment(queued, checkpoint["reassignment"], host)
            elif manifest.get("task") == queued.task and manifest.get("wave") == self.wave.wave:
                saved = manifest.get("reassignment")
                if "reassignment" not in manifest and record is not None and queued.reassignment_reason:
                    saved = legacy_reassignment(self.wave, record, queued.reassignment_reason)
                approval = self.approved_reassignment(queued, saved, host)
            if (approval is None
                    or (checkpoint is not None and checkpoint["reassignment"] != approval)
                    or (row is not None and any(row.get(key, "") != value for key, value in reassignment_row(approval).items()))):
                held = (manifest.get("reassignment"), checkpoint["reassignment"] if checkpoint is not None else None)
                unknown = unknown_keys({key for one in held if isinstance(one, dict) for key in cast(dict[object, object], one)}, REASSIGNMENT_KEYS)
                return self.attention(slot, LAUNCH, "launch", "the stale re-prep has no matching reassignment approval for its"
                                      " wave, issue or source, effective profile, host and reason"
                                      + (f" (the saved one has unknown key(s) {unknown})" if unknown else "")
                                      + ". Re-prep and launch are yours.")
        bound = ["--reassignment-approval", json.dumps(approval)] if approval is not None else []
        if stale:
            # A STALE PREPARED TASK (the header): un-prepared here, prepared again at the tip on a later tick.
            # A fenced manifest, its row there or not, is an un-prepare that stopped: it is finished first.
            moved = (f"{main} moved since the task was prepared at {record.base[:12]} (now {sha.strip()[:12]})" if not fenced and record
                     else "an un-prepare of the task stopped before it ended (its manifest ends with the fence)")
            if approval is not None and checkpoint is None:
                # Unprep may remove the row and manifest before this driver gets its exit status.
                self.note(slot, LAUNCH, "launch", "unpreparing", moved, reassignment=approval)
            away = manifest.get("moving_from") if fenced else None
            return self.unprepare(slot, moved, approval, away=away if isinstance(away, str) else None)
        self.unread_told.pop(slot.task, None)  # un-prepared by hand meanwhile: a later wait is a new one
        if row is None:
            # THE REFRESH (the header): the served checkout's prep code, brought to its origin first.
            refreshed = self.call("refresh", self.wave.agent_host)
            fresh = "" if refreshed.rc == 0 else refresh_refusal(refreshed)
            manual = ["--reassignment-reason", queued.reassignment_reason] if queued.reassignment_reason else []
            done = self.call("wave", "prep", self.wave.path, queued.task, "--base", sha.strip(), "--profile", queued.profile,
                             *(["--host", host] if host != self.wave.agent_host else []),
                             *(["--legs", ",".join(queued.legs)] if queued.legs else []),
                             *(["--mode", queued.mode] if queued.mode else []),
                             *(["--issue", queued.issue] if queued.issue else []),
                             *(["--source", queued.source] if queued.source else []),
                             *(["--tier", queued.tier] if queued.tier else []),
                             *(["--acceptance", queued.acceptance] if queued.acceptance else []),
                             *queued.prep_flags(),
                             *(["--stage", queued.stage] if queued.stage else []),
                             "--driver-config", json.dumps(launch_config(self.wave, queued.profile)),
                             *(bound or manual), gated=True)
            if done.rc == 4:
                return
            if done.rc == CONFIG_CHANGED:
                # THE DRIVER'S CONFIG (the header): an edit between the two reads, told with prep's own difference.
                said = (substitution(done.out).splitlines() or [""])[-1]
                found = said.partition(CONFIG_CHANGED_LINE)[2].removesuffix("; nothing made") or refusal_of(done, "prep did not say what")
                return self.tell_drift(slot, queued, found)
            if done.rc != 0:
                said = refusal_of(done, f"wave prep exit {done.rc}")
                return self.attention(slot, LAUNCH, "launch", f"the queued task was not prepared: {said}; launch it by hand"
                                      + (f" (the refresh of {self.wave.agent_host}'s skills checkout before it: {fresh})" if fresh else ""))
        launch_id = self.next_launch_id(queued.task)
        with tempfile.TemporaryDirectory(prefix="ludics-drive-launch-") as status_dir:
            status_file = os.path.join(status_dir, "status.json")
            # A SLOT HELD (the header): the launch is on record before it is made, so a driver that stops
            # inside it leaves a line the next one reads. Create the status directory first so a
            # temp-directory error cannot leave a slot held without invoking wave launch.
            self.note(slot, LAUNCH, "launch", "launching", f"wave launch on {host}", holds=host, launch_id=launch_id)
            try:
                done = self.call("wave", "launch", self.wave.path, queued.task,
                                 "--status", status_file, "--launch-id", launch_id, gated=True)
            except LeaseLost:
                status = read_wave_launch_status(status_file, LEASE_LOST_STATUS, self.wave.wave, queued.task, host, launch_id)
                if status is not None and status["outcome"] == "pre-start":
                    self.note(slot, LAUNCH, "launch", "lease-lost",
                              f"wave launch on {host} lost the lease before starting anything; slot hold released",
                              launch_id=launch_id)
                raise
            status = read_wave_launch_status(status_file, done.rc, self.wave.wave, queued.task, host, launch_id)
        said = (substitution(done.out).splitlines() or [f"wave launch exit {done.rc}"])[-1]
        self.codex_login(slot, host, status)
        own_told, self.own_told = self.own_told, ""  # kept by the same refusal alone: after any other end it is told again
        if done.rc == 0:
            # PAIRED PLANNING (the header): the planner reads the tree the worker launched from. A driver
            # stopped before it started leaves none, and the worker's PLAN_READY is then unpaired attention.
            # A task prepared before this tick launches the brief its row records, whatever the entry says.
            mode = row.get("planning", "") if row is not None else queued.mode
            planner = self.start_planner(slot, queued, mode, record.base if record is not None else sha.strip()) if mode in PAIRED else ""
            return self.note(slot, LAUNCH, "launch", "answered", said + planner, launch_id=launch_id)
        # A launch refused past its reservation opens as one refused before it does, on either stream, and a retry
        # would find the reservation spent: the status decides. With none, only stdout's last line is a refusal's.
        outcome = status["outcome"] if status is not None else ""
        gate = PRESTART.search(done.out if outcome else said) or PRESTART.search(done.err) if outcome in ("", "pre-start") else None
        if done.rc == 1 and gate:
            said = refusal_of(done)
            until = now() + RETRY
            refusal = gate.group(0).startswith("LAUNCH REFUSED")
            why = flat(gate.string[gate.start():]).partition(": ")[2] if refusal else ""  # past the label, which names the task's worker
            if why.startswith(OWN_CHECKOUT):
                if why != own_told:
                    self.tell(slot, LAUNCH, f"every queued launch is refused until this checkout is repaired, and no box is shut for it"
                                            f" (each task is tried again every {RETRY} s): {why}")
                self.own_told = why
                # No try of the task's own: its first refusal past this one is still told.
                return self.note(slot, LAUNCH, "launch", "retry", said, tries=0, next=until, launch_id=launch_id)
            tries = int(last.get("tries", 0)) + 1 if last is not None and last.get("status") == "retry" else 1
            if tries == 1:
                self.tell(slot, LAUNCH, f"the queued launch was refused and is tried again every {RETRY} s: {said}")
            if refusal:
                self.shut[host] = until
                self.asleep.discard(host)
            return self.note(slot, LAUNCH, "launch", "retry", said, tries=tries, next=until, launch_id=launch_id,
                             **({"shut": host} if refusal else {}))
        # A SLOT HELD (the header): only wave launch's own refusal is known to have started nothing.
        started_nothing = done.rc == 1 and said.startswith("WAVE LAUNCH REFUSED ")
        # Exit 3 is a worker started: stdout says so, and each NOTE why the rest is not confirmed.
        told = " ".join(filter(None, (refused(done.err), flat(done.out)))) if done.rc == 3 else refusal_of(done, said)
        self.attention(slot, LAUNCH, "launch", f"wave launch exit {done.rc}: {told}; the task is yours from here",
                       launch_id=launch_id, **({} if started_nothing else {"holds": host}))

    # --- the loop -----------------------------------------------------------------------------------

    def round(self, only: str = "") -> int:
        """One tick over the wave's CLI workers (``only``: one task). 0, or the status to end with."""
        doc = board_document(self.cfg, self.wave.wave)
        if doc == 4:
            return 0  # the anchor did not answer: next tick
        if isinstance(doc, int):
            cli.say(f"DRIVE STOPPED {self.wave.wave}: its board cannot be read (above)")
            return 1
        self.load()
        self.stalls, self.listed = load_quiet(self.stall_path), None
        self.halt, self.admitted, self.awaiting_go = None, None, []
        self.busy = load_busy(self.busy_path)
        busy_before = dict(self.busy)
        workers = workers_of(doc)
        if only and not any(w.task == only for w in workers):
            from ludics.fleetworker import wavedeliver

            if wavedeliver.has_active_delivery(self.wave, only):
                self.deliveries(doc, only=only)
                return 0
            cli.say(f"DRIVE REFUSED {self.wave.wave}: {only} is no live CLI worker's task on the board")
            return 1
        before = dict(self.stalls)
        # THE PEER DEADLINE (the header): every recorded peer run, served or not.
        self.expire_peer_runs(dict(rows_of(doc)), {w.task: w for w in workers}, only)
        for worker in workers:
            if not only or worker.task == only:
                self.tick(worker)
        if not only:
            served = {stall_key(w) for w in workers}
            self.stalls = {key: entry for key, entry in self.stalls.items() if key in served}
            self.busy = {key: sample for key, sample in self.busy.items() if key in served}
        if self.stalls != before:
            save_quiet(self.stall_path, self.stalls)
        if self.busy != busy_before:
            save_busy(self.busy_path, self.busy)
        self.deliveries(doc, only=only)
        if not only:
            self.plan_gates()
            self.launches(doc)
            self.windows()  # last: a registry that hangs to its bound delays no answer
        return 0


def locked(cfg: Config, wave: Wave, body: Callable[[Driver], int]) -> int:
    os.makedirs(os.path.join(wave.directory, "logs"), exist_ok=True)
    os.makedirs(os.path.join(wave.directory, "msgs"), exist_ok=True)
    with open(os.path.join(wave.directory, "logs", "drive.lock"), "a", encoding="utf-8") as lock:
        try:
            acquire_startup_lock(lock.fileno())
        except OSError:
            cli.say(f"DRIVE REFUSED {wave.wave}: another driver holds {lock.name}")
            return 1
        try:
            return body(Driver(cfg, wave))
        except LeaseLost as lost:
            cli.say(f"DRIVE STOPPED {wave.wave}: coordinator lease lost ({lost})")
            return 1


def cmd_drive(cfg: Config, args: list[str]) -> int:
    if not args or args[0].startswith("--"):
        die(f"wave drive: name the wave file; usage: {USAGE}")
    poll, once = POLL, False
    rest = args[1:]
    while rest:
        if rest[0] == "--once":
            once, rest = True, rest[1:]
        elif rest[0] == "--poll" and len(rest) > 1 and rest[1].isdigit() and int(rest[1]) > 0:
            poll, rest = int(rest[1]), rest[2:]
        else:
            die(f"wave drive: takes --poll <whole seconds> and --once; usage: {USAGE}")
    wave = load_wave(args[0], "drive")
    stop = os.path.join(wave.directory, "drive.stop")

    def body(driver: Driver) -> int:
        while True:
            if os.path.lexists(stop):
                cli.say(f"DRIVE STOPPED {wave.wave}: stop file {stop}")
                return 0
            rc = driver.round()
            if rc != 0 or once:
                return rc
            sleep(poll)

    return locked(cfg, wave, body)


def cmd_turn(cfg: Config, args: list[str]) -> int:
    if len(args) != 2 or args[0].startswith("--") or not TASK.fullmatch(args[1]):
        die(f"wave turn: name the wave file and the task; usage: {USAGE}")
    wave = load_wave(args[0], "turn")
    return locked(cfg, wave, lambda driver: driver.round(args[1]))

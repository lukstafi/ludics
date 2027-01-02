"""``wave``: the coordinator kit (ludics#1047), the per-wave tooling every coordinator re-wrote.

Each wave's coordinator rebuilt the same scripts under ``$ISSUE_WAVE_STATE/<wave>/`` -- a brief
renderer, a launch-prep ``next.sh``, an integration-loop ``loop.sh``, a ``heartbeat.sh`` -- and each
copy re-learnt an old trap: an exit status lost in a pipe, a ``tail`` cutting a PR line, a restarted
loop orphaning its run. The kit is those four, project-neutral, so a wave directory holds data:

  wave render [--set NAME=VALUE]... [--set-file NAME=<path>]... [--out <file>] <part>...   wavebrief.py
  wave prep <wave.json> <task> --base <base-or-stacked-rev>                                waveprep.py
            [--issue <N> | --source <N>] [--mode none|paired|paired+critique] [--legs <box,...>] [--allow-rival <pr>]...
            [--profile <name>] [--host <box>] [--tier D1|D1/D2|D2|D2/D3|D3] [--acceptance measurement] [--input <pattern>]...
            [--evidence <name>]... [--plan-gate]
  wave launch <wave.json> <task> [--plan-only] [--status <file>] [--launch-id <id>]        wavelaunch.py
  wave launch <wave.json> <task> <task>... [--plan-only]                                   wavelaunch.py
  wave unprep <wave.json> <task>                                                           waveunprep.py
  wave loop <wave.json> <name> [--resume-after <request id> |                              waveloop.py
            --rerun <red id> -- <command> | --release]
  wave heartbeat <wave.json> [--sleep <seconds>] [--until-attention] [--max-quiet <seconds>] [--worker-quiet <seconds>] here
  wave drive <wave.json> [--poll <seconds>] [--once]                                       wavedrive.py
  wave turn <wave.json> <task>                                                             wavedrive.py
  wave deliver <wave.json> (<task> --turn <n> --message <file> <cond>... | --list | --ready <id> | --cancel <id>)  wavedeliver.py
  wave decide <wave.json> <issue> --tier 2|mid-wave|3 --call <line> --body-file <file>     wavedecide.py
              --by <model> [--task <task> | --issue-wide] [--posted <url>]
  wave decisions <wave.json>                                                               wavedecide.py
  wave defaults --project <core>                                                           wavedefaults.py
  wave review <wave.json> <task> <pr> <sha> --kind at-open|confirm                         wavereview.py
              [--issue <N> | --source <N>] [--acceptance measurement] [--dry-run | --posted <url> | --again | --asked <UTC>]
  wave ab <wave.json>... [--json] [--no-github]                                            waveab.py
  wave ab judge <claude|codex|gemini> --pairs <dir> --out <dir> --checkout <dir>           waveabjudge.py
                --model <model> [--effort <e>] [--repository <owner/name>] [--pair <P..>]...
                [--timeout <seconds>]
  wave ab-pairs (<wave.json>... | --from-json <ab.json>) --out <dir> --key <file>          waveabpairs.py
                [--arms <armA> <armB>] [--group D1+D1/D2|D2|D2/D3+D3]
                [--max-pairs <N>] [--seed <int>] [--scrub <word>]...
  wave audit-critiques <wave.json> [--out <dir>] [--table <path>]                          wavecritiques.py
                       [--judge <claude|codex|gemini>] [--judge-model <family=model|model>]...
                       [--judge-effort <effort>] [--direction <file>] [--timeout <seconds>]
                       [--seed <int>] [--record-decision agree|disagree --reason <text>]
                       [--force] [--dry-run] [--json]

It wraps the mechanisms that exist and re-implements none: ``execution run`` takes the
reservations, ``board set`` writes the row, ``execution tip-run`` runs and concludes each loop run,
``prs`` and ``halted`` are the heartbeat's reads. The launch gate (``gate --wait``) and the
PLAN_READY extractor (``peer-plan.sh save-plan --from-transcript``) are verbs already, and stay the
coordinator's calls.

THE WAVE FILE, ``wave.json``, the per-wave facts and the only place a project's facts enter the kit.
Its directory is the wave directory. A fail-closed allowlist: a key not listed here, a required key
missing, or a value of the wrong shape is a usage refusal (exit 2) before anything is read or run.

  wave              the wave id                                       required
  repository        <owner>/<name>: the PR repository, the worktrees' required
  checkout          the local primary checkout (absolute); worktrees  required
                    go under ``<checkout>-worktrees/`` (``launch``'s convention, farside.py).
                    This and every ``checkout`` below hold no ``..`` component
  worker_prefix     the worker is ``<prefix>-<N>`` (``<prefix>-<task>`` required
                    for a --source task, ``<prefix>-<N>-<stage>`` with
                    ``wave prep --stage``), its branch ``<kind>/<worker>``
  agent_host        the box the workers' agents run on                required
  transport         the workers' transport: ``subagent``, ``app`` or  required
                    ``cli`` (WORKER_TRANSPORTS, registry.py); any other value is refused
  kind              ``claude``, ``codex`` or ``gemini``               required
  standing_purpose  the agent host's standing reservation purpose,    required
                    rendered with the task's placeholders (waveprep.py)
  issue_repository  <owner>/<name> the issues live in                 default: repository
  vars              {NAME: text}: wave-wide placeholder values (the   default: {}
                    coordinator's session id, a lock path); a built-in NAME is refused.
                    The shipped template (waveprep.py, THE PARTS) names COORDINATOR
                    (the coordinator's session id) and MAIN (the main branch)
  project_part      the project's own brief part, a path relative to  default: none
                    the checkout, read at the task's base, else origin/<vars.MAIN>
                    (waveprep.py, THE PROJECT PART); no leading ``/``, no ``..`` component
  legs              {<box>: {checkout, suffix, purpose[, vars]}}: a   default: {}
                    GPU home box --legs may name; its far-side worktree is
                    ``<checkout>-worktrees/<worker>-<suffix>``, ``vars`` are the leg's own NAMEs;
                    each suffix is its leg's alone and none is ``base``, since a leg's payload
                    file is ``reserve/<task>-<suffix>.json``
  loops             {<name>: {box, purpose, checkout, tip, command    default: {}
                    [, cpu][, integration][, poll][, reserve_slot][, standby {box, checkout}]
                    [, failover_after][, backend][, red_lines][, leg][, wake]
                    [, overdue_after]}}: an integration loop (waveloop.py;
                    ``reserve_slot``, ``standby`` and ``failover_after`` are THE RESERVED SLOT's:
                    ``reserve_slot`` needs ``cpu``, ``standby`` needs ``reserve_slot`` and another
                    box, ``failover_after`` -- whole seconds, default 1800 -- needs ``standby``;
                    ``backend``, a backend name its command pins, needs ``integration`` and makes
                    the loop publish its statement, loopstatement.py; ``red_lines``, one line, is a
                    ``grep -E`` pattern of the log lines that name a failing test in the project's
                    runner, waveloop.py's THE RED LINES; ``leg``, the integration leg its command is,
                    needs ``integration`` and no ``backend``, and ``wake`` wakes the box a start goes
                    to: THE LEG and THE WAKE there; ``overdue_after``, a whole number of runs,
                    default 2, needs a purpose naming a backend: tiprun.py, THE COVERAGE and THE TURN)
  split             {by, odd, even}: an A/B split of the wave's tasks  default: none
                    (waveprep.py, THE ISSUE-NUMBER SPLIT, whose NOTE it enables): ``by`` is
                    "issue-number", ``odd`` and ``even`` each name one of ``profiles``, the arm
                    an issue of that parity runs under, and the two differ. The older text form,
                    "issue-number" alone, names no profile: its arms are a kind each
                    (``LEGACY_SPLIT_KINDS``), as the wave files written before the object form read
  profiles          {<name>: {transport, kind[, model][, effort][, critic]}}: a  default: {}
                    kind of worker ``wave prep --profile`` gives a task in place of the wave's
                    own transport and kind (a mixed wave: native workers beside CLI ones);
                    ``transport`` is ``subagent`` or ``cli``, ``model`` and ``effort``
                    are a CLI worker's (``wave launch`` passes them to its CLI), and optional
                    ``critic`` is a ``{model[, effort]}`` override for ``paired+critique``
                    preceding ``planning.by_kind`` and ``planning.critic``
  hosts             {<box>: {checkout, scratch}}: where a CLI worker     default: {}
                    lives on a box that is not the agent host: the box's clone of the repository
                    (its worktree goes under ``<checkout>-worktrees/``) and the directory its
                    scratch goes under (``<scratch>/<wave>/<task>``), both absolute there
  places            {<box>: {needs[, checkout]}}: THE PLACEMENT's eligible  default: {}
                    boxes (placement.py; ``execution assign --wave``): the needs (run classes,
                    plain words, the project's names: ``cc-full``) the box may run for a request
                    that names one, and its clone -- the one ``hosts``, ``legs`` or, for the agent
                    host, ``checkout`` already names, which ``checkout`` here may only repeat; a
                    box none of them names gives its own. A placed run's worktree goes under
                    ``<clone>-placed/``
  review          {kind, model[, effort][, label][, project_part][, timeout][, by_kind]}: default: none
                    the review checkpoint's reviewer (wavereview.py): ``kind`` the CLI that runs
                    it (``claude``, ``codex``, or ``gemini`` for Antigravity's ``agy``), ``model``
                    its model (an agy model's slug carries its effort: ``gemini-4-neon-high``),
                    ``effort`` reasoning effort for ``codex``/``claude`` (default ``high``),
                    ``label`` the name its posts carry (default: the model) unless a ``claude``
                    reviewer's answer reports the model that ran, ``project_part``
                    the project's own review part, a path as ``project_part`` above,
                    ``timeout`` whole seconds (default 1800). Optional ``by_kind`` maps worker kind (``claude``/``codex``/``gemini``)
                    to a reviewer object (inheriting top-level ``project_part`` and ``timeout``);
                    ``by_kind`` may be used alone for cross-family reviews without a top-level
                    default reviewer.
  planning          {[planner][, critic][, by_kind]}:                  default: none
                    default paired-planning models read by ``peer-plan.sh --wave-file`` and
                    ``preflight --planner`` so the coordinator needs no ``--model`` overrides.
                    ``planner`` and ``critic`` are ``{model[, effort]}`` objects; optional
                    ``by_kind`` maps worker kind (``claude``/``codex``/``gemini``) to
                    ``{[planner][, critic]}`` overrides.
  cli_stall_seconds whole seconds a RUNNING CLI worker's stream and     default: 3600
                    worktree must stand still before ``wave drive`` says it stalled
                    (wavedrive.py, A STALL), at least 900 (``CLI_STALL_MIN``: past the longest
                    foreground wait a worker blocks in); no per-task override, where a stall hides
                    behind it
  cli_cpu_stall_seconds  the shorter bound for a RUNNING CLI worker one of     default: 900
                    whose children has been CPU-bound outside any slot all along
                    (wavedrive.py, A STALL; ludics#1745), at least 900; one at or past
                    ``cli_stall_seconds`` never comes first
  window_attention_seconds  a measurement window's deadline past which,     default: 1800
                    where it would suspend other workers, the coordinator is asked first
                    (assign.py's THE LONG WINDOW), and past which ``wave drive`` tells the coordinator of
                    one that opened (wavedrive.py's A LONG WINDOW); whole seconds, at most the registry's week

``wave heartbeat`` is one tick, re-armed by the coordinator (issue-wave SKILL.md, the heartbeat):
it sleeps, then prints, in order and nothing piped, ``prs <repository> --wave <wave>`` whole and
``HEARTBEAT prs exit=<n>``, ``halted`` and ``HEARTBEAT halted exit=<n>``, a ``HEARTBEAT loop <name>:
<last line>`` for each configured loop (``no log yet`` when it has none), THE DRIVER's lines, and
last ``HEARTBEAT <wave> <UTC time>``. It decides nothing: what the lines mean is the coordinator's.
It exits 0 after a tick whatever its reads exited (each status is printed), 2 on usage.

THE JUDGMENTS (ludics#1966). A loop's line is its log's last, so a pass is hidden by the next start.
Every full read therefore also prints, before its reads, one ``HEARTBEAT judged <line>`` for each line
of a configured loop's log that no earlier read printed (a byte offset kept in ``logs/loop-<name>.seen``)
and that is a judgment: ``LOOP <name>`` followed by ``PASS``, ``CREDITED``, ``RED`` or ``SPAN`` as a
whole word (waveloop.py writes them; no other line is printed). They wake nobody: a red does by its own
line, and a quiet tick moves no offset. A plain tick with one unprinted is a full read. A line still
being written waits for its newline.

THE DRIVER's lines (``wave drive``, wavedrive.py), printed only for a wave directory that has a
driver's files: ``HEARTBEAT drive: running|not running`` (whether a process holds
``logs/drive.lock``) with the last line of ``logs/drive.log``, then one ``HEARTBEAT attention``
line (``<task> turn <n>[ session=<sid>]: <why> (<file>)``, as the driver's ``DRIVE ATTENTION``;
``turn_label`` words a record that is no turn's, a launch, a delivery or a measurement window)
per record of ``logs/attention.jsonl`` not printed by an earlier heartbeat (a byte offset kept
in ``logs/attention.seen``; the first heartbeat prints every record there is). The sleep ends early
when the attention file grows past that offset, so a turn the driver cannot answer wakes the
coordinator within ``ATTENTION_POLL`` seconds, not at the next tick.

THE SLEEP is ``--sleep <seconds>``, by default ``HEARTBEAT_SLEEP``, 1200 s (ludics#1157's
follow-up). Since #1175 and #1182 every wake that needs an answer ends it early (a driver attention
line, a cued native task, a refused queue file), and a native worker's hand-off returns on its own,
so a full tick is a liveness read only. It was 600 s, to stay under the Claude Desktop app's pause
of an idle coordinator after about fifteen minutes; on 2026-11-15 a lone 25-minute background
command, with nothing else running and no message meanwhile, re-invoked an idle desktop
coordinator 12 s after it exited, so a tracked command's exit wakes it past that pause.

THE NO-CHANGE LINE (ludics#1157). Every read is taken before anything is printed, and compared with
the last full read, kept in ``logs/heartbeat.last`` (versioned JSON, replaced whole). A tick that
compares equal prints ONE line in place of the read: ``HEARTBEAT <wave> <UTC time> unchanged since
<the last full read's time> (prs exit=<n>, halted exit=<n>, drive running|drive NOT RUNNING|no
driver): the last full read is <that file>``, whose ``read`` holds the lines it printed. Any other
tick prints the whole read as above, after a ``HEARTBEAT changed since <time>: <parts>`` line when
there is a saved read, and is saved. The board-rows part names up to five changed tasks in
sorted order, with old→new state words, ``added``/``removed``, or ``fields changed`` when the
state word stayed the same, then a count of the remaining changed rows. Task names are capped
at 40 characters and quoted to keep control characters on one line; state words at 24.
If duplicate rows collapse to the same task fields, fall back to plain ``board rows``.
An unreadable saved row shape yields ``board rows (previous rows unavailable)``.
Boundary, a fail-closed allowlist of what is compared:
  board rows  each row's task and fields (``board show --json``); a board that does not read makes
              the tick a full read (``HEARTBEAT board: did not read ...``), never an unchanged one,
              and is not saved
  prs         its stdout lines, with the fields that move with the clock alone cut
              (supervision.steady_prs_line: the head's age, a merge build's elapsed seconds and a
              queued one's wait), and its exit
  halted      its stdout and exit
  loops       each loop's line
  driver      THE DRIVER's own line (running or not, and the last line of ``logs/drive.log``)
  attention   any new record makes a full read, whatever its text
Nothing else is read: no stderr, and no field a read's stdout does not print. A loop whose last
line carries a time makes every tick a full read, which is safe. A missing, torn or other-version
state file is no saved read. Two heartbeats run at once race on the file, as on
``logs/attention.seen``: the kit runs one per wave.

UNTIL-ATTENTION MODE (ludics#1312). ``wave heartbeat <wave.json> --until-attention`` keeps ticking
(its sleep, then its reads) and exits 0 only when a tick meets one of this closed list of exit
conditions or reaches the stall bound ``--max-quiet <seconds>`` (positive whole seconds; default
``HEARTBEAT_MAX_QUIET``, 14400 s / 4 h). Plain ``wave heartbeat`` stays one tick by default;
``--max-quiet`` and ``--worker-quiet`` require ``--until-attention``, and ``--until-attention``
requires a positive ``--sleep``. Only until-attention probes loop locks. A plain tick carries forward the last sampled
loop state. When ``logs/heartbeat.last`` exists, the first until-attention tick compares against it
and recognizes a loop held before the first sleep or at the last sample. When no saved read exists
and no unread attention record is pending, a silent baseline read is taken before the first sleep without
advancing ``logs/attention.seen``, so transitions during the first sleep are caught and pre-existing
done rows do not wake immediately.

Closed list of exit conditions (fail-closed):
  attention       any new JSON-object record in ``logs/attention.jsonl`` past ``logs/attention.seen``
                  when ``logs/drive.lock`` exists (also ends the sleep early within ``ATTENTION_POLL``)
  loop alert      a configured loop ``<name>`` whose log's last non-blank line changed and matches
                  ``LOOP <name> RED`` or ``LOOP <name> UNKNOWN`` (optionally preceded by a UTC
                  timestamp ``YYYY-MM-DDTHH:MM:SSZ ``, followed by end-of-line, space or ``:`` --
                  what ``waveloop.py`` writes; no other wording or substring matches)
  loop stopped    a configured loop ``<name>`` whose ``logs/loop-<name>.lock`` went from held to not held
  halt            ``halted`` exited 1 when the last readable ``halted`` read did not exit 1
                  (``halt appeared``), or exited 1 with a different normalized halt reason/id
                  (``halt changed``; leading UTC timestamps on ``HALTED`` / ``update`` lines are
                  ignored so reissuing the same reason stays quiet while the full read keeps the
                  original text); clearing a halt (exit 0) or an unreachable anchor (exit 4) does
                  not exit, and a transient unreadable ``halted`` preserves the last readable halt
                  state in memory
  board done      a board row whose derived phase (``takeover.phase_of``: ``merged``, ``done``,
                  ``closed``, ``dropped``) is in ``DONE_STATES`` now and was not in the previous read
                  (including a newly added done row; bounded to 5 tasks + ``+N more``), unless its
                  ``transport`` is one of ``OWN_CLOSE`` (``subagent``, ``app``): only the coordinator
                  closes a native or app worker's row, after reading its hand-back, so that wake
                  reported the coordinator's own write (wave-20261205-ludics: 21 wakes, each for a
                  merge already handled). A fail-closed allowlist: a row of any other transport, or
                  of none, wakes, a CLI row the coordinator closed by hand included. Live-state or
                  field changes do not exit
  converge        a PR that ``prs`` reports due on its own ``CONVERGE due``, ``CONVERGE
                  confirms due`` or ``CONVERGE past the <T>-round cap`` line
                  (``supervision.prs_sets``; never read off a PR line, which ends in the PR's
                  title) and that is not in the set kept from earlier reads (bounded to 5 PRs +
                  ``+N more``): the one PR change no worker's turn reports. A PR is due per reason
                  (``<repo>#<n>`` its review rounds, ``<repo>#<n>/confirms`` its peer-confirm
                  rounds, ``<repo>#<n>/round<k>`` each round ``k`` past ship-pr's cap up to its
                  own), so each reason wakes once, and each round past the cap is a reason of its
                  own: a native worker running rounds past the cap inside one turn wakes the
                  coordinator on every rise, and never on a fall (ludics#1653). The set keeps a key
                  while ``prs`` still lists its PR, since a round count only grows: a read that could
                  not count its rounds, and so wrote no note for it, drops nothing, and neither
                  does a read that ended before its closing line. An unread board saves the set's
                  source in ``alert_state``, as it does a halt. At least once: a re-armed heartbeat
                  starts from the saved read's due line alone, so a PR whose rounds that read
                  could not count may wake once more
  quiet worker    a native worker gone quiet mid-turn (ludics#1561: a worker on a permission prompt
                  nobody saw ends no turn, so no other cause wakes for it), printed
                  ``quiet worker (<task> <m>m since <UTC>: no run in flight under <runs>; runs, tip
                  <sha12>, PR #<n> line|no PR line unchanged)``, 5 tasks + ``+N more``. Boundary, a
                  fail-closed allowlist. A row is judged only when its ``transport`` is in
                  ``OWN_CLOSE``, its state word (``state``, else a legacy ``status``, as ``board
                  check`` reads it) is in ``QUIET_STATES`` (the live words but
                  ``pending``, no worker yet, and ``blocked``, a declared wait), its ``agent_host``
                  is the wave's, so its paths are this box's, and these reads all answer: ``runs``
                  (absolute or ``~/``), the parent itself and the entries of each ``run-<N>`` in it,
                  one level, by mtime alone (nothing followed, no content read), and each such run
                  without a published ``rc`` asked ``bg-run.sh wait <dir> --within 0`` (this
                  fleet-worker.sh's, at most ``QUIET_PROBES`` per row); ``git --no-optional-locks
                  rev-parse refs/heads/<branch>`` in ``worktree``; and its line in this tick's
                  ``prs`` read (the steady line, split on LF alone, by the row's ``pr`` key alone:
                  never by branch, as a printed line drops whether its PR is a fork's; no ``pr`` key
                  or no line is a valid read, a read with no closing listed line, or a list cut at
                  its cap without the PR, is none), so the cause adds no GitHub call. Nothing else is read: no transcript, no process list, no agent
                  listing (one runtime's). A row not judged neither wakes nor moves its clock. Its
                  MARK is the runs mtime, the tip, the PR line and the row's ``agent``; a mark that
                  changed, or a run RUNNING (or answering no verdict), restarts its clock, and a row
                  whose mark has stood for ``--worker-quiet <seconds>`` (positive whole seconds;
                  default ``HEARTBEAT_WORKER_QUIET``, 1800 s) wakes ONCE; it wakes again only after
                  its mark moves and stands again. STARTING, DIED and STOPPED are not in flight (a
                  run's directory moved the mark when it was made). The clocks live in
                  ``logs/heartbeat.quiet`` (versioned JSON, ``{task: {mark, since, seen, woke,
                  flight}}``, wall seconds), kept across re-arms and gaps, so a gap can wake at
                  once; a wall clock behind the row's last read restarts it. The cold-start baseline
                  read starts the clocks (waking none). Each sleep is capped to the nearest deadline
                  of a row not yet woken and with no run in flight at its last read, saved
                  deadlines included, with marks read at ticks. What it costs: a worker that handed back and waits on
                  the coordinator (a plan, a request) reads quiet too, once per spell; ``blocked``
                  on its row keeps it out
  driver stopped  ``logs/drive.lock`` went from held (``HEARTBEAT drive: running``) to not held or absent
  max-quiet       no compared part (THE NO-CHANGE LINE's allowlist) and no loop lock state changed
                  for at least ``--max-quiet`` seconds (each sleep is capped to the remaining budget);
                  any non-exit change resets the quiet timer; an unread board does not reset it

A CLI WORKER STALLED IN ONE TOOL CALL needs no cause of its own (ludics#1668). ``wave drive`` reads
every CLI worker's ``status`` each poll, on whatever box it runs, and says a RUNNING one whose stream
and worktree stood still past ``cli_stall_seconds`` as a driver attention record (wavedrive.py, A
STALL), which ``attention`` above already ends the wait on. ``quiet worker`` stays the native rows'
(``OWN_CLOSE``): its reads are this box's paths and a native worker's run records, and it has no
stream or dirty count to read for a CLI row, so widening it would be a second detector that sees
less, on one box only. The two share one clock step (``clock_step``).

A non-exit tick prints nothing to stdout (capturing board-read diagnostics such as
``BOARD UNREACHABLE`` so they do not leak on quiet ticks) and still updates ``logs/heartbeat.last``:
when the board reads, unchanged ticks keep ``at`` and ``read`` from the last complete snapshot
while updating ``checked_at`` and ``loop_running``; when the board is unreadable, the last complete
``at``/``parts``/``read`` stays untouched while ``alert_state`` records the latest non-board state
so a reported alert is not replayed on re-arm. The last read printed to the coordinator (or the
cold-start baseline) is tracked separately and persisted in ``logs/heartbeat.last`` as optional
``reported`` (``{"at", "parts"}``) whenever it differs from ``at``/``parts``, or ``null`` when
unknown (omitted when equal; an omitted ``reported`` falls back to ``at``/``parts``, and a present
``null`` or malformed one yields no diff and stays ``null`` across silent saves until a full read
re-establishes it). Silent ticks advance ``at``/``parts``/``read`` for plain ticks without advancing
``reported`` (a plain tick's ``unchanged since`` check still compares against ``at``/``parts``,
while a printed plain full read diffs against ``reported`` and clears it when the board reads). When an exit condition or the stall bound triggers, it prints
``HEARTBEAT wake <wave>: <comma-separated causes>`` first, then the full read with
``HEARTBEAT changed since`` diffed against the last reported read (including any captured board
diagnostic and ending with ``HEARTBEAT <wave> <UTC time>``), and updates ``logs/heartbeat.last``
(on an unreadable-board wake — or a plain full read with an unreadable board when state exists —
``reported`` advances to the read's time and non-board parts while preserving its last reported
``board rows``).
"""

import contextlib
import fcntl
import io
import json
import os
import re
import shlex
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from ludics import cli
from ludics.fleetworker.briefparts import BUILTIN
from ludics.fleetworker.config import Config
from ludics.fleetworker.identity import die
from ludics.fleetworker.registry import LEG_NAME, LOOP_PURPOSE, WINDOW_DEADLINE_MAX, WORKER_TRANSPORTS, dotted, ref_name_ok
from ludics.fleetworker.transport import run
from ludics.fleetworker.wavebrief import NAME, cmd_render, write_atomically

USAGE = (
    "wave render [--set NAME=VALUE]... [--set-file NAME=<path>]... [--out <file>] <part>... | "
    "wave prep <wave.json> <task> --base <base-or-stacked-rev> [--issue <N> | --source <N>] [--mode none|paired|paired+critique]"
    " [--legs <box,...>] [--allow-rival <pr>]... [--profile <name>] [--host <box>] [--tier D1|D1/D2|D2|D2/D3|D3]"
    " [--acceptance measurement] [--input <pattern>]... [--evidence <name>]... [--plan-gate] [--reassignment-reason <reason>] [--triage <reason> [--triage-boxes <box,...>]] [--stage <s>] | wave launch <wave.json> <task> [--plan-only] [--status <file>] [--launch-id <id>] | wave launch <wave.json> <task> <task>... [--plan-only] | "
    "wave unprep <wave.json> <task> | "
    "wave loop <wave.json> <name> [--resume-after <request id> | --rerun <red id> -- <command> | --release] | "
    "wave heartbeat <wave.json> [--sleep <seconds>] [--until-attention] [--max-quiet <seconds>] [--worker-quiet <seconds>] | "
    "wave drive <wave.json> [--poll <seconds>] [--once] | wave turn <wave.json> <task> | "
    "wave deliver <wave.json> (<task> --turn <n> [--session <sid>] --message <file> (--after-execution <id> | --after-task <task>"
    " | --when-no-measurement <box> | --when-ready)... [--for-request <id>[=<sha>]]... | --list [--task <task>] [--all]"
    " | --ready <id> | --cancel <id>) | "
    "wave decide <wave.json> <issue> --tier 2|mid-wave|3 --call <line> --body-file <file> --by <model> [--task <task> | --issue-wide]"
    " [--posted <url>] | wave decisions <wave.json> | "
    "wave defaults --project <core> | "
    "wave review <wave.json> <task> <pr> <sha> --kind at-open|confirm [--issue <N> | --source <N>]"
    " [--acceptance measurement] [--dry-run | --posted <url> | --again | --asked <UTC>] | "
    "wave ab <wave.json>... [--json] [--no-github] | "
    "wave ab judge <claude|codex|gemini> --pairs <dir> --out <dir> --checkout <dir> --model <model> [--effort <effort>]"
    " [--repository <owner/name>] [--pair <P..>]... [--timeout <seconds>] | "
    "wave ab-pairs (<wave.json>... | --from-json <ab.json>) --out <dir> --key <file>"
    " [--arms <armA> <armB>] [--group D1+D1/D2|D2|D2/D3+D3] [--max-pairs <N>] [--seed <int>] [--scrub <word>]... | "
    "wave audit-critiques <wave.json> [--out <dir>] [--table <path>] [--judge <claude|codex|gemini>]"
    " [--judge-model <family=model|model>]... [--judge-effort <effort>] [--direction <file>] [--timeout <seconds>]"
    " [--seed <int>] [--record-decision agree|disagree --reason <text>] [--force] [--dry-run] [--json]"
)
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
TASK = re.compile(r"[A-Za-z][A-Za-z0-9-]*")  # a task id wave prep takes: its manifest, brief and scratch are named by it
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+")
TOP_REQUIRED = ("wave", "repository", "checkout", "worker_prefix", "agent_host", "transport", "kind", "standing_purpose")
TOP_OPTIONAL = ("issue_repository", "vars", "legs", "loops", "project_part", "review", "planning", "profiles", "hosts", "split",
                "cli_stall_seconds", "cli_cpu_stall_seconds", "places", "window_attention_seconds")
# The default ``cli_stall_seconds``: wavedrive.py's A STALL bound, an hour (ludics#1668). It covers a
# 30-minute slot queue (``execution slot --wait 1800``, execution.BATCH_SLOT_WAIT) plus an ordinary batch of about 20 minutes, so
# such a batch draws no line. A window wait before the queue (``--wait-window``), or an approved
# longer run, can cross it, and then draws one attention line (the wave's recorded decision).
CLI_STALL = 3600
# Its floor: past the longest foreground wait a worker's brief makes it block in (Claude's Bash cap,
# 600 s; a ``bg-run.sh wait`` of up to 540 s), each ending in a stream event.
CLI_STALL_MIN = 900
# ``cli_cpu_stall_seconds``: A STALL's shorter bound for a worker one of whose children has been
# CPU-bound outside any slot all along (ludics#1745), about the 15 minutes #1668 asked for; its floor
# is the stall's own.
CLI_CPU_STALL = 900
# ``window_attention_seconds``: the 30 minutes executions.md bounds an ordinary measurement window at.
WINDOW_ATTENTION = 1800
ISSUE_NUMBER_SPLIT = "issue-number"
SPLIT_REQUIRED = ("by", "odd", "even")
PARITIES = ("odd", "even")
# The text form's arms, a worker kind per parity: what "issue-number" alone meant when it was the
# only form, kept so a wave file of that time still loads and still gets its NOTE.
LEGACY_SPLIT_KINDS = {"odd": "codex", "even": "gemini"}
PROFILE_REQUIRED, PROFILE_OPTIONAL = ("transport", "kind"), ("model", "effort", "critic")
PROFILE_TRANSPORTS = ("subagent", "cli")
KINDS = ("claude", "codex", "gemini")
HOST_REQUIRED = ("checkout", "scratch")
PLACE_REQUIRED, PLACE_OPTIONAL = ("needs",), ("checkout",)
REVIEW_REQUIRED, REVIEW_OPTIONAL = ("kind", "model"), ("effort", "label", "project_part", "timeout")
REVIEW_TOP_KEYS = (*REVIEW_REQUIRED, *REVIEW_OPTIONAL, "by_kind")
REVIEW_KINDS = ("claude", "gemini", "codex")
# What a planner, a critic or a reviewer with no effort of its own runs at: a headless CLI left to
# itself takes its own default, which no wave file shows. A gemini slug carries its effort.
DEFAULT_EFFORT = "high"
PLANNING_KEYS = ("planner", "critic", "by_kind")
PLANNING_MODEL_REQUIRED, PLANNING_MODEL_OPTIONAL = ("model",), ("effort",)
# A reviewer's model and label: what a CLI flag and pr-review.sh comment's footer both take.
REVIEW_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._+/-]*[A-Za-z0-9._+/-])?")
LEG_REQUIRED, LEG_OPTIONAL = ("checkout", "suffix", "purpose"), ("vars",)
LOOP_REQUIRED = ("box", "purpose", "checkout", "tip", "command")
LOOP_OPTIONAL = ("cpu", "integration", "poll", "reserve_slot", "standby", "failover_after", "backend", "red_lines",
                 "leg", "wake", "overdue_after")
LOOP_BACKEND = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # one ref component of the statement's name (loopstatement.py)
FAILOVER_AFTER = 1800  # a loop's failover_after default: longer than about one cc tip run (ludics#1187)
OVERDUE_AFTER = 2  # a loop's overdue_after default
POLL = 300  # a loop's poll default, in seconds


@dataclass(frozen=True)
class Leg:
    box: str
    checkout: str
    suffix: str
    purpose: str
    vars: dict[str, str]


@dataclass(frozen=True)
class Loop:
    name: str
    box: str
    purpose: str
    checkout: str
    tip: str
    command: list[str]
    cpu: bool
    integration: bool
    poll: int
    reserve_slot: bool = False  # THE RESERVED SLOT (waveloop.py): the loop owns one slot of its box
    standby: "Standby | None" = None  # the one box and checkout it fails over to
    failover_after: int = FAILOVER_AFTER  # seconds of home refusals before it does
    backend: str = ""  # THE STATEMENT (loopstatement.py): the backend the loop's command pins; "" publishes none
    red_lines: str = ""  # THE RED LINES (waveloop.py): the pattern of a line naming a failing test; "" names none
    leg: str = ""  # THE LEG (waveloop.py): the declared integration leg the loop's command is
    wake: bool = False  # THE WAKE (waveloop.py): a start wakes its box first
    overdue_after: int = OVERDUE_AFTER  # THE COVERAGE (tiprun.py): the runs of one other backend that make its own overdue; and THE TURN there

    def places(self) -> list[tuple[str, str]]:
        """The (box, checkout) pairs its runs may start in: home, then the standby."""
        return [(self.box, self.checkout), *([(self.standby.box, self.standby.checkout)] if self.standby else [])]


@dataclass(frozen=True)
class Standby:
    box: str
    checkout: str


@dataclass(frozen=True)
class Profile:
    transport: str
    kind: str
    model: str = ""  # "" when the profile names none: the CLI's own default
    effort: str = ""
    critic: "PlanningModel | None" = None


@dataclass(frozen=True)
class Host:
    box: str
    checkout: str
    scratch: str


@dataclass(frozen=True)
class Place:
    box: str
    needs: tuple[str, ...]
    checkout: str  # the box's clone: its own, or the one hosts, legs or the agent host's checkout names


@dataclass(frozen=True)
class Review:
    kind: str
    model: str
    label: str
    project_part: str  # relative to checkout; "" when the wave file names none
    timeout: int
    effort: str = ""


@dataclass(frozen=True)
class PlanningModel:
    model: str
    effort: str = ""


@dataclass(frozen=True)
class Planning:
    planner: PlanningModel | None = None
    critic: PlanningModel | None = None
    by_kind: dict[str, tuple[PlanningModel | None, PlanningModel | None]] = field(default_factory=lambda: {})

    def planner_for(self, worker_kind: str) -> PlanningModel | None:
        pair = self.by_kind.get(worker_kind)
        return pair[0] if pair is not None and pair[0] is not None else self.planner

    def critic_for(self, worker_kind: str) -> PlanningModel | None:
        pair = self.by_kind.get(worker_kind)
        return pair[1] if pair is not None and pair[1] is not None else self.critic

    def all_planners(self) -> list[tuple[str, PlanningModel]]:
        out: list[tuple[str, PlanningModel]] = []
        if self.planner is not None:
            out.append(("planner", self.planner))
        for worker_kind, (planner, _) in self.by_kind.items():
            if planner is not None:
                out.append((f"planner ({worker_kind})", planner))
        return out

    def all_critics(self) -> list[tuple[str, PlanningModel]]:
        out: list[tuple[str, PlanningModel]] = []
        if self.critic is not None:
            out.append(("critic", self.critic))
        for worker_kind, (_, critic) in self.by_kind.items():
            if critic is not None:
                out.append((f"critic ({worker_kind})", critic))
        return out


@dataclass(frozen=True)
class Wave:
    path: str  # the wave file, absolute
    directory: str  # the wave directory: the file's
    wave: str
    repository: str
    checkout: str
    worker_prefix: str
    agent_host: str
    transport: str
    kind: str
    standing_purpose: str
    issue_repository: str
    project_part: str = ""  # relative to checkout; "" when the wave file names none
    vars: dict[str, str] = field(default_factory=lambda: {})
    legs: dict[str, Leg] = field(default_factory=lambda: {})
    loops: dict[str, Loop] = field(default_factory=lambda: {})
    review: Review | None = None
    reviews_by_kind: dict[str, Review] = field(default_factory=lambda: {})
    planning: Planning | None = None
    profiles: dict[str, Profile] = field(default_factory=lambda: {})
    hosts: dict[str, Host] = field(default_factory=lambda: {})
    split: str = ""  # "" or ISSUE_NUMBER_SPLIT
    split_arms: dict[str, str] = field(default_factory=lambda: {})  # parity -> profile name; {} for the text form
    cli_stall: int = CLI_STALL  # ``cli_stall_seconds`` (wavedrive.py, A STALL)
    cli_cpu_stall: int = CLI_CPU_STALL  # ``cli_cpu_stall_seconds`` (wavedrive.py, A STALL)
    places: dict[str, Place] = field(default_factory=lambda: {})  # THE PLACEMENT's eligible boxes (placement.py)
    window_attention: int = WINDOW_ATTENTION  # ``window_attention_seconds`` (assign.py, THE LONG WINDOW)

    def has_review(self) -> bool:
        return self.review is not None or bool(self.reviews_by_kind)

    def review_for(self, worker_kind: str) -> Review | None:
        return self.reviews_by_kind.get(worker_kind, self.review)

    def all_reviews(self) -> list[tuple[str, Review]]:
        out: list[tuple[str, Review]] = []
        if self.review is not None:
            out.append(("reviewer", self.review))
        for worker_kind, rev in self.reviews_by_kind.items():
            out.append((f"reviewer ({worker_kind})", rev))
        return out

    def critic_for(self, worker_kind: str, profile: str = "") -> PlanningModel | None:
        if profile:
            chosen = self.profiles.get(profile)
            if chosen is not None and chosen.critic is not None:
                return chosen.critic
        return self.planning.critic_for(worker_kind) if self.planning is not None else None

    def all_profile_critics(self) -> list[tuple[str, PlanningModel]]:
        return [(name, prof.critic) for name, prof in self.profiles.items() if prof.critic is not None]


def keys_problem(obj: dict[str, Any], what: str, required: tuple[str, ...], optional: tuple[str, ...]) -> str | None:
    unknown = sorted(set(obj) - set(required) - set(optional))
    if unknown:
        return f"{what} has unknown key(s) {', '.join(unknown)} (it takes {', '.join(required + optional)})"
    missing = [k for k in required if k not in obj]
    if missing:
        return f"{what} lacks {', '.join(missing)}"
    return None


def text(obj: dict[str, Any], key: str, what: str, pattern: re.Pattern[str] | None = None) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value or "\n" in value:
        raise ValueError(f"{what}.{key} must be one non-empty line of text, not {json.dumps(value)}")
    if pattern is not None and not pattern.fullmatch(value):
        raise ValueError(f"{what}.{key} {json.dumps(value)} does not match {pattern.pattern}")
    return value


def absolute(obj: dict[str, Any], key: str, what: str) -> str:
    value = text(obj, key, what)
    if not value.startswith("/"):
        raise ValueError(f"{what}.{key} must be an absolute path, not {json.dumps(value)}")
    return value.rstrip("/") or "/"


def checkout_path(obj: dict[str, Any], key: str, what: str) -> str:
    """An ``absolute`` path the registry takes as a checkout: it refuses a ``..`` in a new record, which
    would otherwise surface only at the first prep or loop."""
    value = absolute(obj, key, what)
    if dotted(value):
        raise ValueError(f"{what}.{key} must hold no .. component, not {json.dumps(value)}")
    return value


def var_map(value: Any, what: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object of NAME: text")
    out: dict[str, str] = {}
    for name, given in cast(dict[str, Any], value).items():
        if not NAME.fullmatch(name):
            raise ValueError(f"{what} names {json.dumps(name)}, no placeholder name ([A-Z][A-Z0-9_]*)")
        if name in BUILTIN:
            raise ValueError(f"{what} names {name}, a NAME wave prep gives itself")
        if not isinstance(given, str):
            raise ValueError(f"{what}.{name} must be text")
        out[name] = given
    return out


def relative(obj: dict[str, Any], key: str, what: str) -> str:
    value = text(obj, key, what)
    if value.startswith("/") or ".." in value.split("/") or "\\" in value:
        raise ValueError(f"{what}.{key} must be a path relative to the checkout, with no .. component,"
                         f" not {json.dumps(value)}")
    return value


def objects(value: Any, what: str) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    out: dict[str, dict[str, Any]] = {}
    for name, entry in cast(dict[str, Any], value).items():
        if not WORD.fullmatch(name):
            raise ValueError(f"{what} names {json.dumps(name)}, which does not match {WORD.pattern}")
        if not isinstance(entry, dict):
            raise ValueError(f"{what}.{name} must be an object")
        out[name] = cast(dict[str, Any], entry)
    return out


def _parse_review_item(entry: dict[str, Any], what: str, *, default_part: str = "", default_timeout: int = 1800) -> Review:
    problem = keys_problem(entry, what, REVIEW_REQUIRED, REVIEW_OPTIONAL)
    if problem:
        raise ValueError(problem)
    kind = text(entry, "kind", what)
    if kind not in REVIEW_KINDS:
        raise ValueError(f"{what}.kind must be one of {', '.join(REVIEW_KINDS)}, not {json.dumps(kind)}")
    model = text(entry, "model", what, REVIEW_NAME)
    if kind == "gemini" and "effort" in entry:
        raise ValueError(f"{what}.effort is not used with gemini (an agy model's slug carries its effort)")
    default_effort = "" if kind == "gemini" else DEFAULT_EFFORT
    effort = text(entry, "effort", what, REVIEW_NAME) if "effort" in entry else default_effort
    timeout: Any = entry.get("timeout", default_timeout)
    if not (isinstance(timeout, int) and not isinstance(timeout, bool) and timeout > 0):
        raise ValueError(f"{what}.timeout must be a positive whole number of seconds")
    part = relative(entry, "project_part", what) if "project_part" in entry else default_part
    return Review(kind, model, text(entry, "label", what, REVIEW_NAME) if "label" in entry else model, part, timeout, effort)


def parse_review(value: Any) -> tuple[Review | None, dict[str, Review]]:
    what = "review"
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    entry = cast(dict[str, Any], value)
    unknown = sorted(set(entry) - set(REVIEW_TOP_KEYS))
    if unknown:
        raise ValueError(f"{what} has unknown key(s) {', '.join(unknown)} (it takes {', '.join(REVIEW_TOP_KEYS)})")
    default_part = relative(entry, "project_part", what) if "project_part" in entry else ""
    default_timeout: Any = entry.get("timeout", 1800)
    if not (isinstance(default_timeout, int) and not isinstance(default_timeout, bool) and default_timeout > 0):
        raise ValueError(f"{what}.timeout must be a positive whole number of seconds")
    by_kind: dict[str, Review] = {}
    if "by_kind" in entry:
        raw_map = entry["by_kind"]
        if not isinstance(raw_map, dict) or not raw_map:
            raise ValueError(f"{what}.by_kind must be a non-empty object mapping worker kind to a reviewer")
        for worker_kind, sub in cast(dict[str, Any], raw_map).items():
            if worker_kind not in KINDS:
                raise ValueError(f"{what}.by_kind key {json.dumps(worker_kind)} must be one of {', '.join(KINDS)}")
            if not isinstance(sub, dict):
                raise ValueError(f"{what}.by_kind.{worker_kind} must be an object")
            by_kind[worker_kind] = _parse_review_item(
                cast(dict[str, Any], sub), f"{what}.by_kind.{worker_kind}",
                default_part=default_part, default_timeout=default_timeout,
            )
    top_item = {k: v for k, v in entry.items() if k != "by_kind"}
    has_direct = any(k in top_item for k in ("kind", "model", "effort", "label"))
    if has_direct or not by_kind:
        return _parse_review_item(top_item, what), by_kind
    return None, by_kind


def _parse_planning_model(value: Any, what: str) -> PlanningModel:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    entry = cast(dict[str, Any], value)
    problem = keys_problem(entry, what, PLANNING_MODEL_REQUIRED, PLANNING_MODEL_OPTIONAL)
    if problem:
        raise ValueError(problem)
    model = text(entry, "model", what, REVIEW_NAME)
    effort = text(entry, "effort", what, REVIEW_NAME) if "effort" in entry else ""
    if model.startswith("gemini-") and effort:
        raise ValueError(f"{what}.effort is not used with a gemini model (its agy slug carries its effort)")
    return PlanningModel(model, effort)


def parse_planning(value: Any) -> Planning:
    what = "planning"
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    entry = cast(dict[str, Any], value)
    unknown = sorted(set(entry) - set(PLANNING_KEYS))
    if unknown:
        raise ValueError(f"{what} has unknown key(s) {', '.join(unknown)} (it takes {', '.join(PLANNING_KEYS)})")
    planner = _parse_planning_model(entry["planner"], f"{what}.planner") if "planner" in entry else None
    critic = _parse_planning_model(entry["critic"], f"{what}.critic") if "critic" in entry else None
    by_kind: dict[str, tuple[PlanningModel | None, PlanningModel | None]] = {}
    if "by_kind" in entry:
        raw_map = entry["by_kind"]
        if not isinstance(raw_map, dict) or not raw_map:
            raise ValueError(f"{what}.by_kind must be a non-empty object mapping worker kind to planner/critic")
        for worker_kind, sub in cast(dict[str, Any], raw_map).items():
            if worker_kind not in KINDS:
                raise ValueError(f"{what}.by_kind key {json.dumps(worker_kind)} must be one of {', '.join(KINDS)}")
            if not isinstance(sub, dict):
                raise ValueError(f"{what}.by_kind.{worker_kind} must be an object")
            sub_dict = cast(dict[str, Any], sub)
            sub_unknown = sorted(set(sub_dict) - {"planner", "critic"})
            if sub_unknown:
                raise ValueError(f"{what}.by_kind.{worker_kind} has unknown key(s) {', '.join(sub_unknown)} (it takes planner, critic)")
            if not sub_dict:
                raise ValueError(f"{what}.by_kind.{worker_kind} must name planner and/or critic")
            sub_planner = _parse_planning_model(sub_dict["planner"], f"{what}.by_kind.{worker_kind}.planner") if "planner" in sub_dict else None
            sub_critic = _parse_planning_model(sub_dict["critic"], f"{what}.by_kind.{worker_kind}.critic") if "critic" in sub_dict else None
            by_kind[worker_kind] = (sub_planner, sub_critic)
    if planner is None and critic is None and not by_kind:
        raise ValueError(f"{what} must name planner, critic, and/or by_kind")
    return Planning(planner, critic, by_kind)


def parse_split(top: dict[str, Any], profiles: dict[str, Profile]) -> tuple[str, dict[str, str]]:
    """The wave file's ``split``: what it splits by, and the profile each parity names (none for the text form)."""
    w = "the wave file"
    arms: dict[str, str] = {}
    if isinstance(top["split"], dict):
        what = f"{w}.split"
        entry = cast(dict[str, Any], top["split"])
        problem = keys_problem(entry, what, SPLIT_REQUIRED, ())
        if problem:
            raise ValueError(problem)
        by = text(entry, "by", what)
        if by != ISSUE_NUMBER_SPLIT:
            raise ValueError(f"{what}.by must be {json.dumps(ISSUE_NUMBER_SPLIT)}, not {json.dumps(by)}")
        for parity in PARITIES:
            arms[parity] = text(entry, parity, what, WORD)
            if arms[parity] not in profiles:
                raise ValueError(f"{what}.{parity} names {json.dumps(arms[parity])}, which is none of the wave file's profiles")
        if arms["odd"] == arms["even"]:
            raise ValueError(f"{what} names one profile, {json.dumps(arms['odd'])}, for both arms")
        return by, arms
    by = text(top, "split", w)
    if by != ISSUE_NUMBER_SPLIT:
        raise ValueError(f"{w}.split must be {json.dumps(ISSUE_NUMBER_SPLIT)}, not {json.dumps(by)}")
    return by, arms


def parse_places(value: Any, hosts: dict[str, Host], legs: dict[str, Leg], agent_host: str, checkout: str) -> dict[str, Place]:
    """The wave file's ``places`` (THE PLACEMENT, placement.py): each box's needs, and its clone resolved
    through the one rule -- the clone ``hosts``, ``legs`` or the agent host's ``checkout`` names, which a
    ``checkout`` of its own may only repeat; a box none of them names must give its own."""
    places: dict[str, Place] = {}
    for box, entry in objects(value, "places").items():
        what = f"places.{box}"
        problem = keys_problem(entry, what, PLACE_REQUIRED, PLACE_OPTIONAL)
        if problem:
            raise ValueError(problem)
        needs: Any = entry["needs"]
        if not (isinstance(needs, list) and needs and all(isinstance(n, str) and WORD.fullmatch(n) for n in cast(list[Any], needs))):
            raise ValueError(f"{what}.needs must be a non-empty list of need names ({WORD.pattern})")
        named = cast(list[str], needs)
        if len(set(named)) != len(named):
            raise ValueError(f"{what}.needs names a need twice")
        known = {where: clone for where, clone in (
            (f"hosts.{box}.checkout", hosts[box].checkout if box in hosts else ""),
            (f"legs.{box}.checkout", legs[box].checkout if box in legs else ""),
            ("checkout (the agent host's)", checkout if box == agent_host else "")) if clone}
        own = checkout_path(entry, "checkout", what) if "checkout" in entry else ""
        clones: set[str] = set(known.values()) | ({own} if own else set[str]())
        if len(clones) > 1:
            said = "; ".join(f"{where} {json.dumps(clone)}" for where, clone in
                             [*known.items(), *([(f"{what}.checkout", own)] if own else [])])
            raise ValueError(f"{what}: the wave file names two clones for {box} ({said}): one box has one served clone")
        if not clones:
            raise ValueError(f"{what}.checkout is required: no hosts, legs or agent host entry names {box}'s clone")
        clone = clones.pop()
        if os.path.normpath(clone) != clone or clone.startswith("//") or unicodedata.normalize("NFC", clone) != clone:
            # A placed worktree's path is the board's placement, which close-out reads in this one spelling.
            raise ValueError(f"{what}: {box}'s clone {json.dumps(clone)} is not spelled canonically (no ., .. or //, NFC)")
        places[box] = Place(box, tuple(named), clone)
    return places


def top_transport(value: str, what: str) -> str:
    # The wave's own transport is a worker's: a misspelt one would make every unprofiled task native.
    if value not in WORKER_TRANSPORTS:
        raise ValueError(f"{what}.transport must be one of {', '.join(WORKER_TRANSPORTS)}, not {json.dumps(value)}")
    return value


def parse_wave(path: str, data: Any) -> Wave:
    """The wave file's facts, or ValueError naming the first thing wrong with it."""
    if not isinstance(data, dict):
        raise ValueError("it is not one JSON object")
    top = cast(dict[str, Any], data)
    problem = keys_problem(top, "the wave file", TOP_REQUIRED, TOP_OPTIONAL)
    if problem:
        raise ValueError(problem)
    w = "the wave file"
    kind = text(top, "kind", w)
    if kind not in KINDS:
        raise ValueError(f"{w}.kind must be one of {', '.join(KINDS)}, not {json.dumps(kind)}")
    profiles: dict[str, Profile] = {}
    for name, entry in objects(top.get("profiles", {}), "profiles").items():
        what = f"profiles.{name}"
        problem = keys_problem(entry, what, PROFILE_REQUIRED, PROFILE_OPTIONAL)
        if problem:
            raise ValueError(problem)
        transport, its_kind = text(entry, "transport", what), text(entry, "kind", what)
        if transport not in PROFILE_TRANSPORTS or its_kind not in KINDS:
            raise ValueError(f"{what} must have a transport of {' or '.join(PROFILE_TRANSPORTS)} and a kind of"
                             f" {' or '.join(KINDS)}, not {json.dumps(transport)} and {json.dumps(its_kind)}")
        prof_model = text(entry, "model", what, REVIEW_NAME) if "model" in entry else ""
        prof_effort = text(entry, "effort", what, REVIEW_NAME) if "effort" in entry else ""
        prof_critic = _parse_planning_model(entry["critic"], f"{what}.critic") if "critic" in entry else None
        profiles[name] = Profile(transport, its_kind, prof_model, prof_effort, prof_critic)
    split, split_arms = parse_split(top, profiles) if "split" in top else ("", {})
    hosts: dict[str, Host] = {}
    for box, entry in objects(top.get("hosts", {}), "hosts").items():
        what = f"hosts.{box}"
        problem = keys_problem(entry, what, HOST_REQUIRED, ())
        if problem:
            raise ValueError(problem)
        hosts[box] = Host(box, checkout_path(entry, "checkout", what), absolute(entry, "scratch", what))
    legs: dict[str, Leg] = {}
    for box, entry in objects(top.get("legs", {}), "legs").items():
        what = f"legs.{box}"
        problem = keys_problem(entry, what, LEG_REQUIRED, LEG_OPTIONAL)
        if problem:
            raise ValueError(problem)
        suffix = text(entry, "suffix", what, WORD)
        # A leg's payload is reserve/<task>-<suffix>.json, kept from prep to a CLI worker's launch: two
        # legs with one suffix would share a file, and `base` is the assign base's own name.
        if suffix == "base" or any(leg.suffix == suffix for leg in legs.values()):
            raise ValueError(f"{what}.suffix {json.dumps(suffix)} is another leg's, or the reserved name base: each leg's payload"
                             " file is named by its suffix")
        legs[box] = Leg(box, checkout_path(entry, "checkout", what), suffix, text(entry, "purpose", what),
                        var_map(entry.get("vars", {}), f"{what}.vars"))
    loops: dict[str, Loop] = {}
    for name, entry in objects(top.get("loops", {}), "loops").items():
        what = f"loops.{name}"
        problem = keys_problem(entry, what, LOOP_REQUIRED, LOOP_OPTIONAL)
        if problem:
            raise ValueError(problem)
        command: Any = entry.get("command")
        if not (isinstance(command, list) and command and all(isinstance(c, str) for c in cast(list[Any], command))):
            raise ValueError(f"{what}.command must be a non-empty list of argv words")
        for flag in ("cpu", "integration", "wake"):
            if flag in entry and not isinstance(entry[flag], bool):
                raise ValueError(f"{what}.{flag} must be true or false")
        poll: Any = entry.get("poll", POLL)
        if not (isinstance(poll, int) and not isinstance(poll, bool) and poll > 0):
            raise ValueError(f"{what}.poll must be a positive whole number of seconds")
        if "reserve_slot" in entry and not isinstance(entry["reserve_slot"], bool):
            raise ValueError(f"{what}.reserve_slot must be true or false")
        reserve = bool(entry.get("reserve_slot", False))
        if reserve and not entry.get("cpu", False):
            raise ValueError(f"{what}.reserve_slot needs cpu: true (the reserved slot is a box's highest, never a GPU token)")
        box = text(entry, "box", what, WORD)
        standby: Standby | None = None
        if "standby" in entry:
            if not reserve:
                raise ValueError(f"{what}.standby needs reserve_slot: true (the loop fails over to a slot reserved there)")
            spare = objects({"standby": entry["standby"]}, what)["standby"]
            problem = keys_problem(spare, f"{what}.standby", ("box", "checkout"), ())
            if problem:
                raise ValueError(problem)
            standby = Standby(text(spare, "box", f"{what}.standby", WORD), checkout_path(spare, "checkout", f"{what}.standby"))
            if standby.box == box:
                raise ValueError(f"{what}.standby.box must be another box than {what}.box")
        failover: Any = entry.get("failover_after", FAILOVER_AFTER)
        if "failover_after" in entry and standby is None:
            raise ValueError(f"{what}.failover_after needs a standby")
        if not (isinstance(failover, int) and not isinstance(failover, bool) and failover > 0):
            raise ValueError(f"{what}.failover_after must be a positive whole number of seconds")
        backend: Any = entry.get("backend", "")
        if "backend" in entry:
            if not (isinstance(backend, str) and LOOP_BACKEND.fullmatch(backend)):
                raise ValueError(f"{what}.backend must be a backend name ([A-Za-z0-9][A-Za-z0-9_-]*)")
            if entry.get("integration") is not True:
                raise ValueError(f"{what}.backend needs integration: true (only the integration loop publishes a statement,"
                                 " loopstatement.py)")
            if not ref_name_ok(str(entry.get("tip", ""))):
                raise ValueError(f"{what}.tip must be a branch name a ref can carry, as the statement's ref names it")
            if any("\n" in word or "\r" in word for word in cast(list[str], command)):
                raise ValueError(f"{what}.command words carry no line break: the statement holds the command on one line")
        red_lines: Any = entry.get("red_lines", "")
        if "red_lines" in entry and not (isinstance(red_lines, str) and red_lines.strip() and red_lines.isprintable()):
            raise ValueError(f"{what}.red_lines must be one non-blank line, a grep -E pattern")
        leg: Any = entry.get("leg", "")
        if "leg" in entry:
            if not (isinstance(leg, str) and LEG_NAME.fullmatch(leg)):
                raise ValueError(f"{what}.leg must be an integration leg's name ([a-z0-9][a-z0-9-]*)")
            if entry.get("integration") is not True or "backend" in entry:
                raise ValueError(f"{what}.leg needs integration: true and no backend (a leg is part of a repository's"
                                 " integration run, .github/integration-legs)")
        overdue: Any = entry.get("overdue_after", OVERDUE_AFTER)
        if not (isinstance(overdue, int) and not isinstance(overdue, bool) and overdue > 0):
            raise ValueError(f"{what}.overdue_after must be a positive whole number of runs")
        if "overdue_after" in entry and not LOOP_PURPOSE.match(str(entry.get("purpose", ""))):
            raise ValueError(f"{what}.overdue_after needs a purpose naming a backend, 'GPU integration loop, <backend>: ...'"
                             " (only such a loop is counted, tiprun.py's THE COVERAGE)")
        loops[name] = Loop(name, box, text(entry, "purpose", what), checkout_path(entry, "checkout", what),
                           text(entry, "tip", what), list(cast(list[str], command)), bool(entry.get("cpu", False)),
                           bool(entry.get("integration", False)), poll, reserve, standby, failover, str(backend),
                           str(red_lines), str(leg), bool(entry.get("wake", False)), overdue)
    review, reviews_by_kind = parse_review(top["review"]) if "review" in top else (None, {})
    planning = parse_planning(top["planning"]) if "planning" in top else None
    repository = text(top, "repository", w, REPOSITORY)
    agent_host, checkout = text(top, "agent_host", w, WORD), checkout_path(top, "checkout", w)
    places = parse_places(top.get("places", {}), hosts, legs, agent_host, checkout)
    return Wave(
        path=path,
        directory=os.path.dirname(path),
        wave=text(top, "wave", w, WORD),
        repository=repository,
        checkout=checkout,
        worker_prefix=text(top, "worker_prefix", w, WORD),
        agent_host=agent_host,
        transport=top_transport(text(top, "transport", w, WORD), w),
        kind=kind,
        standing_purpose=text(top, "standing_purpose", w),
        issue_repository=text(top, "issue_repository", w, REPOSITORY) if "issue_repository" in top else repository,
        project_part=relative(top, "project_part", w) if "project_part" in top else "",
        vars=var_map(top.get("vars", {}), "vars"),
        legs=legs,
        loops=loops,
        review=review,
        reviews_by_kind=reviews_by_kind,
        planning=planning,
        profiles=profiles,
        hosts=hosts,
        split=split,
        split_arms=split_arms,
        cli_stall=stall_seconds(top),
        cli_cpu_stall=stall_seconds(top, "cli_cpu_stall_seconds", CLI_CPU_STALL),
        places=places,
        window_attention=window_attention_seconds(top),
    )


def window_attention_seconds(top: dict[str, Any]) -> int:
    """``window_attention_seconds``: whole seconds from 1 to a window's longest deadline, the default when absent."""
    value: Any = top.get("window_attention_seconds", WINDOW_ATTENTION)
    if type(value) is not int or not 1 <= value <= WINDOW_DEADLINE_MAX:
        raise ValueError(f"the wave file.window_attention_seconds must be a whole number of seconds from 1 to {WINDOW_DEADLINE_MAX}")
    return value


def stall_seconds(top: dict[str, Any], key: str = "cli_stall_seconds", default: int = CLI_STALL) -> int:
    """``cli_stall_seconds`` (or ``cli_cpu_stall_seconds``): whole seconds, at least ``CLI_STALL_MIN``,
    the default when absent."""
    value: Any = top.get(key, default)
    if not (isinstance(value, int) and not isinstance(value, bool) and value >= CLI_STALL_MIN):
        raise ValueError(f"the wave file.{key} must be a whole number of seconds, at least {CLI_STALL_MIN}"
                         " (past the longest foreground wait a worker blocks in)")
    return value


def load_wave(path: str, verb: str) -> Wave:
    """The wave file at ``path``, or a usage refusal naming what is wrong with it."""
    absolute_path = os.path.abspath(path)
    try:
        with open(absolute_path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except (OSError, ValueError) as exc:
        die(f"wave {verb}: {path} is not a readable JSON wave file ({exc})")
    try:
        return parse_wave(absolute_path, data)
    except ValueError as exc:
        die(f"wave {verb}: {path}: {exc}")


def shim(cfg: Config) -> str:
    """This fleet-worker.sh, as tip-run's ``fleet_worker`` names it."""
    return cfg.shim_command()[0]


def loop_log(wave: Wave, name: str) -> str:
    return os.path.join(wave.directory, "logs", f"loop-{name}.log")


def loop_lock(wave: Wave, name: str) -> str:
    return os.path.join(wave.directory, "logs", f"loop-{name}.lock")


def acquire_startup_lock(fd: int) -> None:
    """Give a heartbeat probe time to release its shared lock, while bounding startup contention."""
    deadline = time.monotonic() + 0.05
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.005, remaining))


def lock_held(path: str) -> bool | None:
    """True when another process holds an exclusive flock on ``path``, False when unlocked, None when absent."""
    if not os.path.exists(path):
        return None
    with open(path, "rb") as held:
        try:
            fcntl.flock(held.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def probe_loops(wave: Wave, *, previously_running: dict[str, bool] | None = None) -> dict[str, bool]:
    # A confirmed running loop must still be reported if it stopped before re-arming.
    previous = previously_running if previously_running is not None else {}
    return {name: previous.get(name, False) or lock_held(loop_lock(wave, name)) is True for name in wave.loops}


def last_line(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [line for line in f.read().split("\n") if line.strip()]
    except OSError:
        return None
    return lines[-1] if lines else None


def unknown_keys(found: Iterable[object], known: Collection[str]) -> str:
    """The keys of ``found`` outside ``known``, for a refusal to name: JSON-quoted, so one line whatever the
    file holds; "" when there is none."""
    return ", ".join(sorted(json.dumps(key) for key in found if key not in known))


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


ATTENTION_POLL = 5
HEARTBEAT_SLEEP = 1200  # THE SLEEP (the header)
HEARTBEAT_MAX_QUIET = 14400  # 4 h default stall bound for --until-attention (ludics#1312)
HEARTBEAT_WORKER_QUIET = 1800  # default --worker-quiet bound (UNTIL-ATTENTION MODE, quiet worker; ludics#1561)
sleep: Callable[[float], None] = time.sleep  # the tests' seam, as waveloop's
clock: Callable[[], float] = time.monotonic  # the quiet bound and nap's clock, the tests' seam too
wall: Callable[[], float] = time.time  # a quiet worker's clock, kept across re-arms; the tests' seam too


def read_offset(path: str) -> int:
    """The byte offset a cursor file holds, 0 when it holds none."""
    try:
        with open(path, encoding="ascii") as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def attention_state(wave: Wave) -> tuple[str, str, int, int]:
    """The attention file, the cursor file, the offset already printed, and the file's size."""
    path, seen = os.path.join(wave.directory, "logs", "attention.jsonl"), os.path.join(wave.directory, "logs", "attention.seen")
    offset = read_offset(seen)
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return path, seen, min(offset, size), size


def has_unread_attention(wave: Wave) -> bool:
    """True when a driver's lock file exists and ``attention.jsonl`` has bytes past ``attention.seen``."""
    if not os.path.exists(os.path.join(wave.directory, "logs", "drive.lock")):
        return False
    _, _, offset, size = attention_state(wave)
    return size > offset


def nap(wave: Wave, seconds: float) -> None:
    """The heartbeat's sleep, ended early by a new attention record (THE DRIVER's lines)."""
    deadline = clock() + seconds
    while (left := deadline - clock()) > 0:
        if has_unread_attention(wave):
            return
        sleep(min(ATTENTION_POLL, left))


def read_jsonl(path: str) -> list[dict[str, Any]]:
    """The JSON objects of a driver's append-only file (``logs/drive.jsonl``, ``logs/attention.jsonl``), in
    order; none with no file. A torn line is skipped, one torn inside a character too."""
    out: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry: Any = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    out.append(cast(dict[str, Any], entry))
    except FileNotFoundError:
        pass
    return out


# The ``turn`` of a driver record that is no worker's turn, none of them one (turns count from 0).
LAUNCH = -1  # a queued task's launch
DELIVER = -2  # a deferred delivery (wavedeliver.py)
WINDOW = -3  # a measurement window over workers (wavedrive.py, A LONG WINDOW); the record's ``task`` is its box
WAKE = -4  # a launch wake, keyed by physical box outside the task namespace
TURN_WORDS = {LAUNCH: "launch", DELIVER: "deliver", WINDOW: "window", WAKE: "wake"}


def turn_label(turn: object) -> str:
    """How a driver's line and the heartbeat's name a record's ``turn``."""
    return TURN_WORDS.get(turn, f"turn {turn}") if type(turn) is int else f"turn {turn}"


def driver_lines(wave: Wave, *, consume: bool = True) -> tuple[list[str], list[str]]:
    """THE DRIVER's lines (the header): the driver's own line and the new attention lines; none for a
    wave no driver has served. Reading them moves the attention cursor unless ``consume`` is False."""
    running = lock_held(os.path.join(wave.directory, "logs", "drive.lock"))
    if running is None:
        return [], []
    last = last_line(os.path.join(wave.directory, "logs", "drive.log"))
    own = [f"HEARTBEAT drive: {'running' if running else 'NOT RUNNING'}; {last if last is not None else 'no log yet'}"]
    lines: list[str] = []
    if consume:
        path, seen, offset, size = attention_state(wave)
        if size > offset:
            with open(path, "rb") as f:
                f.seek(offset)
                fresh = f.read(size - offset)
            for raw in fresh.decode("utf-8", "replace").splitlines():
                try:
                    record: Any = json.loads(raw)
                except ValueError:
                    record = None
                if isinstance(record, dict):
                    entry = cast(dict[str, Any], record)
                    where = f" ({entry.get('file')})" if entry.get("file") else ""
                    session = entry.get("session")
                    sid = f" session={session}" if isinstance(session, str) and session else ""
                    lines.append(f"HEARTBEAT attention {entry.get('task')} {turn_label(entry.get('turn'))}{sid}: {entry.get('why')}{where}")
            with open(seen, "w", encoding="ascii") as f:
                f.write(f"{size}\n")
    return own, lines


def loop_judgments(wave: Wave, *, consume: bool) -> list[str]:
    """THE JUDGMENTS (the header) no full read has printed; ``consume`` moves the offsets past them."""
    out: list[str] = []
    for name in wave.loops:
        judged = re.compile(rf"(?:\S+ )?LOOP {re.escape(name)} (?:PASS|CREDITED|RED|SPAN)(?:[: ].*)?")
        seen = os.path.join(wave.directory, "logs", f"loop-{name}.seen")
        try:
            with open(loop_log(wave, name), "rb") as f:
                offset = min(read_offset(seen), f.seek(0, os.SEEK_END))
                f.seek(offset)
                fresh = f.read()
        except OSError:
            continue  # no log yet
        fresh = fresh[:fresh.rfind(b"\n") + 1]
        out += [f"HEARTBEAT judged {line}" for line in fresh.decode("utf-8", "replace").split("\n") if judged.fullmatch(line)]
        if consume and fresh:
            with open(seen, "w", encoding="ascii") as f:
                f.write(f"{offset + len(fresh)}\n")
    return out


HEARTBEAT_STATE = 1  # the version of ``logs/heartbeat.last`` (THE NO-CHANGE LINE): another one is no saved read


def board_rows(cfg: Config, wave: Wave) -> list[Any] | None:
    """The board's rows, as ``[task, [[field, value], ...]]`` in task order, or None when it does not read."""
    from ludics.fleetworker.takeover import board_document
    from ludics.fleetworker.wavedrive import rows_of

    doc = board_document(cfg, wave.wave)
    if isinstance(doc, int):
        return None
    return sorted([task, sorted([k, v] for k, v in fields.items())] for task, fields in rows_of(doc))


def _load_state(path: str) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    doc = cast(dict[str, Any], data)
    return doc if doc.get("v") == HEARTBEAT_STATE else None


def _read_lines(saved: dict[str, Any] | None) -> list[str] | None:
    raw = saved.get("read") if saved is not None else None
    if isinstance(raw, list) and all(isinstance(x, str) for x in cast(list[Any], raw)):
        return list(cast(list[str], raw))
    return None


def saved_read(path: str) -> dict[str, Any] | None:
    """The last full read (THE NO-CHANGE LINE), or None for a missing, torn or other-version file."""
    saved = _load_state(path)
    if saved is None or not isinstance(saved.get("at"), str) or not isinstance(saved.get("parts"), dict):
        return None
    return saved


def decode_board_rows(raw: Any) -> dict[str, dict[str, str]] | None:
    """Decode ``parts['board rows']`` into ``{task: {field: value}}``, or None on an unexpected shape."""
    if not isinstance(raw, list):
        return None
    result: dict[str, dict[str, str]] = {}
    for item in cast(list[Any], raw):
        if not isinstance(item, list):
            return None
        row = cast(list[Any], item)
        if len(row) != 2 or not isinstance(row[0], str) or not isinstance(row[1], list):
            return None
        fields: dict[str, str] = {}
        for pair in cast(list[Any], row[1]):
            if not isinstance(pair, list):
                return None
            field_pair = cast(list[Any], pair)
            if len(field_pair) != 2 or not isinstance(field_pair[0], str) or not isinstance(field_pair[1], str):
                return None
            fields[field_pair[0]] = field_pair[1]
        result[row[0]] = fields
    return result


def _quote_task(task: str) -> str:
    return shlex.quote(task[:40].encode("unicode_escape").decode("ascii"))


def changed_board_rows(previous: Any, current: list[Any]) -> str:
    """Bounded detail for THE NO-CHANGE LINE's board part; compare every field, summarize states."""
    from ludics.fleetworker.takeover import state_word

    old, new = decode_board_rows(previous), decode_board_rows(current)
    if old is None or new is None:
        return "board rows (previous rows unavailable)"
    changed = sorted(task for task in old.keys() | new.keys() if old.get(task) != new.get(task))
    if not changed:
        return "board rows"
    names: list[str] = []
    for task in changed[:5]:
        name = _quote_task(task)
        if task not in old:
            detail = "added"
        elif task not in new:
            detail = "removed"
        else:
            before = (state_word(old[task].get("state", "")) or "unknown")[:24]
            after = (state_word(new[task].get("state", "")) or "unknown")[:24]
            detail = f"{before}→{after}" if before != after else "fields changed"
        names.append(f"{name} {detail}")
    if len(changed) > 5:
        names.append(f"+{len(changed) - 5} more")
    return f"board rows ({'; '.join(names)})"


OWN_CLOSE = frozenset({"subagent", "app"})  # the transports whose rows only the coordinator closes (UNTIL-ATTENTION MODE)


def done_board_rows(previous: Any, current: list[Any]) -> str | None:
    """Bounded detail for tasks reaching a done phase since ``previous`` (UNTIL-ATTENTION MODE), or None."""
    from ludics.fleetworker.takeover import DONE_STATES, phase_of

    old, new = decode_board_rows(previous), decode_board_rows(current)
    if old is None or new is None:
        return None
    reached: list[str] = []
    for task in sorted(new):
        after = phase_of(new[task])
        if after not in DONE_STATES or new[task].get("transport") in OWN_CLOSE:
            continue
        before = phase_of(old[task]) if task in old else None
        if before not in DONE_STATES:
            reached.append(f"{_quote_task(task)} {after}")
    if not reached:
        return None
    shown = reached[:5]
    if len(reached) > 5:
        shown.append(f"+{len(reached) - 5} more")
    return f"board done ({'; '.join(shown)})"


def converge_sets(prs: Any) -> tuple[frozenset[str], frozenset[str] | None] | None:
    """``supervision.prs_sets`` of ``parts['prs']`` (the due PRs, and the listed ones or None for a
    read that did not finish), or None on an unexpected shape."""
    from ludics.fleetworker.supervision import prs_sets

    if not isinstance(prs, list) or not all(isinstance(line, str) for line in cast(list[Any], prs)):
        return None
    return prs_sets(cast(list[str], prs))


def converge_due(prs: Any) -> frozenset[str] | None:
    """The PRs ``parts['prs']`` reports due, or None on an unexpected shape."""
    sets = converge_sets(prs)
    return None if sets is None else sets[0]


def next_converge(previous: frozenset[str] | None, prs: Any) -> frozenset[str] | None:
    """The set the next tick compares against (UNTIL-ATTENTION MODE, converge): this read's due
    keys, and of ``previous`` those whose PR the read still lists (``supervision.due_pr``), or all
    of them when it did not finish."""
    from ludics.fleetworker.supervision import due_pr

    sets = converge_sets(prs)
    if sets is None:
        return previous
    due, listed = sets
    if previous is None:
        return due
    return due | (previous if listed is None else frozenset(key for key in previous if due_pr(key) in listed))


# A QUIET WORKER (UNTIL-ATTENTION MODE, quiet worker; ludics#1561): the reads, the mark and the clock.
QUIET_STATES = ("launched", "implementing", "measuring", "reviewing", "merging", "reconciling")
QUIET_STATE = 1  # the version of ``logs/heartbeat.quiet``: another one is no saved clock
QUIET_PROBES = 16  # bg-run.sh waits per row per tick; a row with more runs lacking an rc is not judged
QUIET_PROBE_TIMEOUT = 20.0
_RUN_DIR = re.compile(r"run-[0-9]+")
_TIP = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_PR_KEY = re.compile(r"[1-9][0-9]*")


def runs_liveness(bg_run: str, runs: str) -> tuple[int, bool] | None:
    """``(newest mtime_ns, a run in flight)`` for a worker's ``runs`` parent: the parent itself and
    the entries of each ``run-<N>`` in it, one level, nothing followed and nothing read; each run
    with no published ``rc`` asked ``bg-run.sh wait <dir> --within 0``, RUNNING or no verdict being
    in flight. None when the parent does not read or more than ``QUIET_PROBES`` runs would be asked."""
    from ludics import bgrun
    from ludics.fleetworker.idleleg import asked, published_rc

    pending: list[str] = []
    try:
        newest = os.stat(runs).st_mtime_ns
        with os.scandir(runs) as entries:
            for entry in entries:
                if not (_RUN_DIR.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)):
                    continue
                newest = max(newest, entry.stat(follow_symlinks=False).st_mtime_ns)
                with os.scandir(entry.path) as inner:
                    for item in inner:
                        newest = max(newest, item.stat(follow_symlinks=False).st_mtime_ns)
                if published_rc(entry.path) is None:
                    pending.append(entry.path)
    except OSError:
        return None
    if len(pending) > QUIET_PROBES:
        return None
    for path in sorted(pending):
        verdict = asked(bg_run, path, QUIET_PROBE_TIMEOUT)
        if verdict is None or verdict.word is bgrun.Word.RUNNING:
            return newest, True
    return newest, False


def branch_tip(worktree: str, branch: str) -> str | None:
    """The commit ``refs/heads/<branch>`` names in ``worktree`` (no optional locks), or None."""
    import subprocess

    try:
        done = subprocess.run(
            ["git", "--no-optional-locks", "-C", os.path.expanduser(worktree), "rev-parse", "--verify", "--quiet",
             f"refs/heads/{branch}^{{commit}}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and _TIP.fullmatch(sha) else None


def row_pr_line(prs: Any, repository: str, fields: dict[str, str]) -> tuple[bool, str | None]:
    """``(read, line)``: the row's line(s) in ``parts['prs']`` (the steady ones, one per LF record),
    by its ``pr`` key's ``<repo>#<n> `` prefix alone; None for a row with no ``pr`` key or no such
    line. Never by branch: a printed line drops whether the PR is a fork's, so a fork's branch of the
    same name would be taken for the worker's. ``read`` is False when the read did not finish (no
    closing listed line), or when the row's PR has no line in a list cut at its cap (``PRS
    INCOMPLETE``), so no line is known."""
    sets = converge_sets(prs)
    if sets is None or sets[1] is None:
        return False, None
    pr = fields.get("pr", "")
    if not _PR_KEY.fullmatch(pr):
        return True, None
    hit = [line for line in cast(list[str], prs) if line.startswith(f"{repository}#{pr} ")]
    if not hit and any(line.startswith("PRS INCOMPLETE ") for line in cast(list[str], prs)):
        return False, None
    return True, "\n".join(hit) if hit else None


def quiet_path(wave: Wave) -> str:
    return os.path.join(wave.directory, "logs", "heartbeat.quiet")


def load_quiet(path: str) -> dict[str, dict[str, Any]]:
    """The saved clocks (``{task: {mark, since, seen, woke, flight}}``); a missing, torn or
    other-version file, or an entry of another shape, is none."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or cast(dict[str, Any], data).get("v") != QUIET_STATE:
        return {}
    rows: Any = cast(dict[str, Any], data).get("rows")
    if not isinstance(rows, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for task, raw in cast(dict[Any, Any], rows).items():
        if not isinstance(task, str) or not isinstance(raw, dict):
            continue
        entry = cast(dict[str, Any], raw)
        since, seen = entry.get("since"), entry.get("seen")
        if (isinstance(entry.get("mark"), dict) and _seconds(since) and _seconds(seen)
                and isinstance(entry.get("woke"), bool) and isinstance(entry.get("flight"), bool)):
            out[task] = {"mark": entry["mark"], "since": float(cast(float, since)), "seen": float(cast(float, seen)),
                         "woke": entry["woke"], "flight": entry["flight"]}
    return out


def _seconds(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def quiet_due(clocks: dict[str, dict[str, Any]], bound: int) -> float | None:
    """The nearest wall-clock deadline of a clock not yet woken and with no run in flight at its last
    read (a run in flight restarts the clock at every tick, so its deadline never comes)."""
    return min((entry["since"] + bound for entry in clocks.values() if not entry["woke"] and not entry["flight"]),
               default=None)


def save_quiet(path: str, rows: dict[str, dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_atomically(path, json.dumps({"v": QUIET_STATE, "rows": rows}, ensure_ascii=False, sort_keys=True) + "\n")


def clock_step(prev: dict[str, Any] | None, mark: dict[str, Any], flight: bool, now: float) -> dict[str, Any]:
    """One read of a quiet clock (``{mark, since, seen, woke, flight}``, wall seconds), shared by the
    ``quiet worker`` cause and the driver's A STALL (wavedrive.py): a mark that moved, a wait in
    flight, or a wall clock behind the last read starts the clock again, unwoken; else it keeps
    running from its ``since``."""
    if prev is None or prev["mark"] != mark or flight or now < prev["seen"]:
        return {"mark": mark, "since": now, "seen": now, "woke": False, "flight": flight}
    return {**prev, "seen": now, "flight": False}


def quiet_workers(
    cfg: Config, wave: Wave, tick: "HeartbeatTick", saved: dict[str, dict[str, Any]], bound: int, now: float,
    *, wake: bool = True,
) -> tuple[str | None, dict[str, dict[str, Any]], float | None]:
    """UNTIL-ATTENTION MODE's ``quiet worker`` cause over the tick's board rows: the cause (or None),
    the clocks to save, and the nearest wall-clock deadline of a judged row not yet woken with no run
    in flight. ``wake=False`` (the cold-start baseline read) starts and keeps clocks but wakes none."""
    from ludics.fleetworker.takeover import BRANCH, row_state, state_word
    from ludics.fleetworker.transport import bg_run_path

    rows = decode_board_rows(tick.rows)
    if rows is None:
        return None, saved, None
    bg_run = bg_run_path(cfg)
    clocks: dict[str, dict[str, Any]] = {}
    woke: list[str] = []
    nearest: float | None = None
    for task in sorted(rows):
        fields = rows[task]
        runs = os.path.expanduser(fields.get("runs", ""))
        worktree, branch = fields.get("worktree", ""), fields.get("branch", "")
        state = row_state(fields)  # ``state``, else a legacy ``status``, as ``board check`` reads it
        if (fields.get("transport") not in OWN_CLOSE or state is None or state_word(state[1]) not in QUIET_STATES
                or fields.get("agent_host") != wave.agent_host or not os.path.isabs(runs)):
            continue
        prev = saved.get(task)
        live = runs_liveness(bg_run, runs)
        tip = branch_tip(worktree, branch) if worktree and BRANCH.fullmatch(branch) else None
        pr_read, pr_line = row_pr_line(tick.parts.get("prs"), wave.repository, fields)
        if live is None or tip is None or not pr_read:
            if prev is not None:
                clocks[task] = prev  # not judged: no wake, the clock kept
            continue
        mark: dict[str, Any] = {"runs": live[0], "tip": tip, "pr": pr_line, "agent": fields.get("agent")}
        entry = clock_step(prev, mark, live[1], now)
        if not entry["woke"] and not entry["flight"]:
            if wake and now - entry["since"] >= bound:
                entry["woke"] = True
                since = cast(float, entry["since"])
                number = re.match(r"\S+#([0-9]+) ", pr_line) if pr_line else None
                pr_said = f"PR #{number.group(1)} line" if number else "no PR line"
                stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
                woke.append(f"{_quote_task(task)} {int(now - since) // 60}m since {stamp}: no run in flight under"
                            f" {shlex.quote(runs)}; runs, tip {tip[:12]}, {pr_said} unchanged")
            else:
                deadline = cast(float, entry["since"]) + bound
                nearest = deadline if nearest is None else min(nearest, deadline)
        clocks[task] = entry
    if not woke:
        return None, clocks, nearest
    shown = woke[:5] + ([f"+{len(woke) - 5} more"] if len(woke) > 5 else [])
    return f"quiet worker ({'; '.join(shown)})", clocks, nearest


def loop_alert(name: str, line: str | None) -> str | None:
    """``RED`` or ``UNKNOWN`` when ``line`` matches ``waveloop.py``'s terminal alert shape, else None."""
    if line is None:
        return None
    match = re.match(
        r"^(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z )?LOOP " + re.escape(name) + r" (RED|UNKNOWN)(?:$|[: ])",
        line,
    )
    return match.group(1) if match else None


_HALT_STAMP = re.compile(r"^(HALTED(?: fleet-wide)?|update) \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z(?: |(?=,))")


def halt_signature(lines: tuple[str, ...]) -> tuple[str, ...]:
    """Normalize leading UTC timestamps on ``halted`` lines so reissuing the same reason stays quiet;
    the scope after one (``,scope=launches``: lease.py's THE HALT'S SCOPE) stays, so a halt that widens wakes."""
    return tuple(_HALT_STAMP.sub(r"\1 ", line) for line in lines)


def halt_state(raw: Any) -> tuple[int, tuple[str, ...]] | None:
    """``(exit_code, stdout_lines)`` from ``parts['halted']``, or None on an unexpected shape."""
    if not isinstance(raw, list) or not raw:
        return None
    items = cast(list[Any], raw)
    if not all(isinstance(x, str) for x in items):
        return None
    lines = cast(list[str], items)
    tail = lines[-1]
    if not tail.startswith("exit="):
        return None
    code = tail.removeprefix("exit=")
    if not (code.isascii() and code.isdigit()):
        return None
    return int(code), tuple(lines[:-1])


def driver_running(own: Any) -> bool:
    """True when ``parts['driver']`` reports the handoff driver as running."""
    if not isinstance(own, list) or not own:
        return False
    first = cast(list[Any], own)[0]
    return isinstance(first, str) and first.startswith("HEARTBEAT drive: running")


def _parse_bool_map(raw: Any) -> dict[str, bool] | None:
    if not isinstance(raw, dict):
        return None
    result: dict[str, bool] = {}
    for k, v in cast(dict[Any, Any], raw).items():
        if not isinstance(k, str) or not isinstance(v, bool):
            return None
        result[k] = v
    return result


def saved_loop_running(saved: dict[str, Any] | None) -> dict[str, bool] | None:
    """``loop_running`` map from ``heartbeat.last``, or None when absent or malformed."""
    return _parse_bool_map(saved.get("loop_running")) if saved is not None else None


def _loops_by_name(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw, list):
        for entry in cast(list[Any], raw):
            if isinstance(entry, str) and entry.startswith("HEARTBEAT loop ") and ": " in entry:
                head, _, body = entry.partition(": ")
                out[head.removeprefix("HEARTBEAT loop ")] = body
    return out


def saved_alert_state(path: str) -> dict[str, Any] | None:
    """Read ``alert_state`` from ``heartbeat.last`` (persisted across unread-board wakes), or None."""
    doc = _load_state(path)
    if doc is None or not isinstance(doc.get("alert_state"), dict):
        return None
    return cast(dict[str, Any], doc["alert_state"])


def saved_reported(path: str) -> tuple[str, dict[str, Any]] | None:
    """Read ``reported`` (the last read printed to the coordinator) from ``heartbeat.last``, or None.
    Falls back to ``at``/``parts`` when ``reported`` is absent; a present malformed ``reported`` returns None."""
    doc = _load_state(path)
    if doc is None:
        return None
    if "reported" in doc:
        raw = doc["reported"]
        if isinstance(raw, dict):
            rep = cast(dict[str, Any], raw)
            if isinstance(rep.get("at"), str) and isinstance(rep.get("parts"), dict):
                return cast(str, rep["at"]), dict(cast(dict[str, Any], rep["parts"]))
        return None
    if isinstance(doc.get("at"), str) and isinstance(doc.get("parts"), dict):
        return cast(str, doc["at"]), dict(cast(dict[str, Any], doc["parts"]))
    return None


@dataclass(frozen=True)
class HeartbeatTick:
    stamp: str
    prs_rc: int
    halted_rc: int
    parts: dict[str, Any]
    read: list[str]
    own: list[str]
    attention: list[str]
    rows: list[Any] | None
    loop_raw: dict[str, str | None]
    loop_running: dict[str, bool]
    board_notes: list[str]


def lf_records(text: str) -> list[str]:
    """``prs``' lines, split on its LF record delimiter alone: a PR title keeps any other line
    separator (U+2028, a form feed) that ``str.splitlines`` would cut it at, so no title's tail can
    stand as a line of its own (a forged ``<repo>#<n> `` PR line)."""
    records = text.split("\n")
    return records[:-1] if records and records[-1] == "" else records


def take_tick(cfg: Config, wave: Wave, *, probe_loop_locks: bool = False, consume_attention: bool = True) -> HeartbeatTick:
    """Capture one heartbeat read without printing or writing ``heartbeat.last``."""
    from ludics.fleetworker.supervision import steady_prs_line

    script = shim(cfg)
    # Each read is printed whole, never piped: no tail can cut a PR line (#1050), and its exit is
    # printed after it rather than lost in a pipe. It is captured first, for THE NO-CHANGE LINE.
    prs = run([script, "prs", wave.repository, "--wave", wave.wave], capture=True)
    halted = run([script, "halted"], capture=True)
    loop_raw = {name: last_line(loop_log(wave, name)) for name in wave.loops}
    loop_running = probe_loops(wave) if probe_loop_locks else {}
    loops = [f"HEARTBEAT loop {name}: {line if line is not None else 'no log yet'}" for name, line in loop_raw.items()]
    own, attention = driver_lines(wave, consume=consume_attention)
    # Capture stdout emitted by board_rows (e.g. BOARD UNREACHABLE) so quiet ticks print nothing
    # and waking ticks still print HEARTBEAT wake first.
    board_buf = io.StringIO()
    with contextlib.redirect_stdout(board_buf):
        rows = board_rows(cfg, wave)
    board_notes = board_buf.getvalue().splitlines()
    parts: dict[str, Any] = {
        "board rows": rows,
        "prs": [steady_prs_line(line) for line in lf_records(prs.out)] + [f"exit={prs.rc}"],
        "halted": [*halted.out.splitlines(), f"exit={halted.rc}"],
        "loops": loops,
        "driver": own,
    }
    stamp = utc_now()
    read = [
        *lf_records(prs.out),
        f"HEARTBEAT prs exit={prs.rc}",
        *halted.out.splitlines(),
        f"HEARTBEAT halted exit={halted.rc}",
        *loops,
        *own,
        *attention,
        f"HEARTBEAT {wave.wave} {stamp}",
    ]
    return HeartbeatTick(stamp, prs.rc, halted.rc, parts, read, own, attention, rows, loop_raw, loop_running, board_notes)


def _alert_state_of(tick: HeartbeatTick, prev_halted: tuple[int, tuple[str, ...]] | None) -> dict[str, Any]:
    cur_h = halt_state(tick.parts["halted"])
    if cur_h is not None and cur_h[0] in (0, 1):
        halted_part: Any = tick.parts["halted"]
    elif prev_halted is not None:
        halted_part = [*prev_halted[1], f"exit={prev_halted[0]}"]
    else:
        halted_part = tick.parts["halted"]
    return {
        "loops": tick.parts["loops"],
        "loop_running": tick.loop_running,
        "halted": halted_part,
        "driver": tick.own,
        "prs": tick.parts["prs"],
    }


def _partial_reported(tick: HeartbeatTick, prior_parts: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    parts = dict(tick.parts)
    if prior_parts is not None and "board rows" in prior_parts:
        parts["board rows"] = prior_parts["board rows"]
    return tick.stamp, parts


def save_heartbeat_state(
    state: str,
    *,
    at: str | None,
    checked_at: str,
    parts: dict[str, Any] | None,
    read: list[str],
    loop_running: dict[str, bool] | None,
    alert_state: dict[str, Any] | None = None,
    reported: tuple[str, dict[str, Any]] | Literal["same", "unknown"] = "same",
) -> None:
    os.makedirs(os.path.dirname(state), exist_ok=True)
    payload: dict[str, Any] = {
        "v": HEARTBEAT_STATE,
        "at": at,
        "checked_at": checked_at,
        "parts": parts,
        "read": read,
    }
    if loop_running is not None:
        payload["loop_running"] = loop_running
    if alert_state is not None:
        payload["alert_state"] = alert_state
    if reported == "unknown":
        payload["reported"] = None
    elif reported != "same" and (reported[0] != at or reported[1] != parts):
        payload["reported"] = {"at": reported[0], "parts": reported[1]}
    write_atomically(state, json.dumps(payload, ensure_ascii=False) + "\n")


def emit_full_read(wave: Wave, tick: HeartbeatTick, prev_at: str | None, prev_parts: dict[str, Any] | None) -> None:
    moved = [
        key for key in tick.parts
        if prev_parts is not None and (key != "board rows" or tick.rows is not None)
        and prev_parts.get(key) != tick.parts[key]
    ]
    if prev_parts is not None and "board rows" in moved and tick.rows is not None:
        moved[moved.index("board rows")] = changed_board_rows(prev_parts.get("board rows"), tick.rows)
    if prev_at is not None and (moved or tick.attention):
        cli.say(f"HEARTBEAT changed since {prev_at}: {', '.join([*moved, *(['attention'] if tick.attention else [])])}")
    for note in tick.board_notes:
        cli.say(note)
    if tick.rows is None:
        cli.say("HEARTBEAT board: did not read, so this tick is not called unchanged")
    tick.read[:0] = loop_judgments(wave, consume=True)  # saved with the read, since no later one prints them
    for line in tick.read:
        cli.say(line)


def attention_causes(
    wave: Wave,
    prev_rows: Any,
    prev_loops: dict[str, str],
    prev_loop_running: dict[str, bool],
    prev_halted: tuple[int, tuple[str, ...]] | None,
    prev_driver_running: bool,
    prev_converge: frozenset[str] | None,
    tick: HeartbeatTick,
) -> list[str]:
    """Closed list of event causes that end ``wave heartbeat --until-attention`` (UNTIL-ATTENTION MODE)."""
    causes: list[str] = []
    if tick.attention:
        causes.append("attention")

    for name in wave.loops:
        raw = tick.loop_raw.get(name)
        alert = loop_alert(name, raw)
        cur_body = raw if raw is not None else "no log yet"
        if alert is not None and cur_body != prev_loops.get(name):
            causes.append(f"loop {name} {alert}")
        if prev_loop_running.get(name) is True and not tick.loop_running.get(name, False):
            causes.append(f"loop {name} stopped")

    cur_halted = halt_state(tick.parts["halted"])
    if cur_halted is not None and cur_halted[0] == 1:
        if prev_halted is None or prev_halted[0] != 1:
            causes.append("halt appeared")
        elif halt_signature(cur_halted[1]) != halt_signature(prev_halted[1]):
            causes.append("halt changed")

    if prev_rows is not None and tick.rows is not None:
        done_now = done_board_rows(prev_rows, tick.rows)
        if done_now is not None:
            causes.append(done_now)

    due = converge_due(tick.parts["prs"])
    if prev_converge is not None and due is not None and (fresh := sorted(due - prev_converge)):
        causes.append(f"converge ({'; '.join(fresh[:5] + ([f'+{len(fresh) - 5} more'] if len(fresh) > 5 else []))})")

    if prev_driver_running and not driver_running(tick.own):
        causes.append("driver stopped")

    return causes


def _whole_seconds(raw: str) -> int | None:
    return int(raw) if raw.isascii() and raw.isdigit() else None


def cmd_heartbeat(cfg: Config, args: list[str]) -> int:
    if not args or args[0].startswith("--"):
        die(f"wave heartbeat: name the wave file; usage: {USAGE}")
    seconds: int | None = None
    until_attention = False
    max_quiet: int | None = None
    worker_quiet: int | None = None
    rest = args[1:]
    while rest:
        opt = rest[0]
        if opt == "--sleep":
            if seconds is not None or len(rest) < 2 or (val := _whole_seconds(rest[1])) is None:
                die(f"wave heartbeat: --sleep takes one <whole seconds>; usage: {USAGE}")
            seconds, rest = val, rest[2:]
        elif opt == "--until-attention":
            if until_attention:
                die(f"wave heartbeat: --until-attention given twice; usage: {USAGE}")
            until_attention, rest = True, rest[1:]
        elif opt == "--max-quiet":
            if max_quiet is not None or len(rest) < 2 or (val := _whole_seconds(rest[1])) is None or val <= 0:
                die(f"wave heartbeat: --max-quiet takes one <positive whole seconds>; usage: {USAGE}")
            max_quiet, rest = val, rest[2:]
        elif opt == "--worker-quiet":
            if worker_quiet is not None or len(rest) < 2 or (val := _whole_seconds(rest[1])) is None or val <= 0:
                die(f"wave heartbeat: --worker-quiet takes one <positive whole seconds>; usage: {USAGE}")
            worker_quiet, rest = val, rest[2:]
        else:
            die(f"wave heartbeat: takes --sleep <whole seconds>, --until-attention, --max-quiet <positive whole seconds> and"
                f" --worker-quiet <positive whole seconds>; usage: {USAGE}")
    if max_quiet is not None and not until_attention:
        die(f"wave heartbeat: --max-quiet requires --until-attention; usage: {USAGE}")
    if worker_quiet is not None and not until_attention:
        die(f"wave heartbeat: --worker-quiet requires --until-attention; usage: {USAGE}")
    sleep_seconds = HEARTBEAT_SLEEP if seconds is None else seconds
    if until_attention and sleep_seconds <= 0:
        die(f"wave heartbeat: --until-attention requires a positive --sleep; usage: {USAGE}")
    quiet_bound = HEARTBEAT_MAX_QUIET if max_quiet is None else max_quiet
    worker_bound = HEARTBEAT_WORKER_QUIET if worker_quiet is None else worker_quiet

    wave = load_wave(args[0], "heartbeat")
    state = os.path.join(wave.directory, "logs", "heartbeat.last")
    if not until_attention:
        if sleep_seconds:
            nap(wave, sleep_seconds)
        saved = saved_read(state)
        tick = take_tick(cfg, wave)
        if saved is not None and tick.rows is not None and not tick.attention and saved["parts"] == tick.parts\
                and not loop_judgments(wave, consume=False):
            drive = ("no driver" if not tick.own else "drive running" if driver_running(tick.own) else "drive NOT RUNNING")
            cli.say(f"HEARTBEAT {wave.wave} {tick.stamp} unchanged since {saved['at']} (prs exit={tick.prs_rc}, halted exit={tick.halted_rc}, {drive}):"
                    f" the last full read is {state}")
            return 0
        prior_reported = saved_reported(state)
        emit_full_read(wave, tick, prior_reported[0] if prior_reported is not None else None,
                       prior_reported[1] if prior_reported is not None else None)
        if tick.rows is not None:
            loop_running = saved_loop_running(saved if saved is not None else saved_alert_state(state))
            save_heartbeat_state(state, at=tick.stamp, checked_at=tick.stamp, parts=tick.parts, read=tick.read,
                                 loop_running=loop_running)
        else:
            alerts = saved_alert_state(state)
            if saved is not None or alerts is not None:
                read_lines = _read_lines(saved) or []
                loop_running = saved_loop_running(saved if saved is not None else alerts)
                save_heartbeat_state(
                    state,
                    at=cast(str, saved["at"]) if saved is not None else None,
                    checked_at=tick.stamp,
                    parts=cast(dict[str, Any], saved["parts"]) if saved is not None else None,
                    read=read_lines,
                    loop_running=loop_running,
                    alert_state=alerts,
                    reported=_partial_reported(tick, prior_reported[1] if prior_reported is not None else None),
                )
        return 0

    saved = saved_read(state)
    alerts = saved_alert_state(state)
    reported = saved_reported(state)
    # Complete-snapshot fields (at, parts, read) always stay in lockstep; non-board alert baselines
    # may advance ahead of them when the board is temporarily unreadable. Reported fields stay on
    # the last read printed to the coordinator (or cold-start baseline) across silent ticks.
    saved_parts: dict[str, Any] | None = None
    saved_at: str | None = None
    saved_read_lines: list[str] | None = None
    reported_at: str | None = reported[0] if reported is not None else None
    reported_parts: dict[str, Any] | None = reported[1] if reported is not None else None
    prev_loops: dict[str, str] = {}
    prev_loop_running: dict[str, bool] = {}
    prev_halted: tuple[int, tuple[str, ...]] | None = None
    prev_driver_running = False
    prev_converge: frozenset[str] | None = None
    if saved is not None:
        saved_parts = dict(cast(dict[str, Any], saved["parts"]))
        saved_at = cast(str, saved["at"])
        saved_read_lines = _read_lines(saved)
        prev_loops = _loops_by_name(saved_parts.get("loops"))
        prev_loop_running = saved_loop_running(saved) or {}
        h = halt_state(saved_parts.get("halted"))
        if h is not None and h[0] in (0, 1):
            prev_halted = h
        prev_driver_running = driver_running(saved_parts.get("driver"))
        prev_converge = converge_due(saved_parts.get("prs"))
    if alerts is not None:
        prev_loops = _loops_by_name(alerts.get("loops"))
        alert_loops = _parse_bool_map(alerts.get("loop_running"))
        if alert_loops is not None:
            prev_loop_running = alert_loops
        h = halt_state(alerts.get("halted"))
        if h is not None and h[0] in (0, 1):
            prev_halted = h
        prev_driver_running = driver_running(alerts.get("driver"))
        if "prs" in alerts:
            prev_converge = converge_due(alerts["prs"])
    clocks = load_quiet(quiet_path(wave))
    if saved is not None or alerts is not None:
        prev_loop_running = probe_loops(wave, previously_running=prev_loop_running)
    elif not has_unread_attention(wave):
        base = take_tick(cfg, wave, probe_loop_locks=True, consume_attention=False)
        if base.rows is not None:  # a worker already quiet is timed from this read, not the first tick's
            _, clocks, _ = quiet_workers(cfg, wave, base, clocks, worker_bound, wall(), wake=False)
            save_quiet(quiet_path(wave), clocks)
        prev_loops = _loops_by_name(base.parts["loops"])
        prev_loop_running = dict(base.loop_running)
        h = halt_state(base.parts["halted"])
        if h is not None and h[0] in (0, 1):
            prev_halted = h
        prev_driver_running = driver_running(base.own)
        prev_converge = converge_due(base.parts["prs"])
        reported_at = base.stamp
        reported_parts = dict(base.parts)
        if base.rows is not None:
            saved_parts = dict(base.parts)
            saved_at = base.stamp
            saved_read_lines = base.read
            save_heartbeat_state(state, at=base.stamp, checked_at=base.stamp, parts=base.parts, read=base.read,
                                 loop_running=base.loop_running)
        else:
            save_heartbeat_state(state, at=None, checked_at=base.stamp, parts=None, read=[],
                                 loop_running=base.loop_running, alert_state=_alert_state_of(base, prev_halted),
                                 reported=(reported_at, reported_parts))

    quiet_since = clock()
    quiet_deadline = quiet_since + quiet_bound
    # The nearest quiet-worker deadline on the wall clock, from the saved clocks too, so a re-arm
    # checks an overdue worker at its first tick; None while the board does not read.
    worker_due = quiet_due(clocks, worker_bound)
    while True:
        remaining = quiet_deadline - clock()
        wait = min(float(sleep_seconds), max(0.0, remaining))
        if worker_due is not None:
            wait = min(wait, max(0.0, worker_due - wall()))
        if wait > 0:
            nap(wave, wait)
        tick = take_tick(cfg, wave, probe_loop_locks=True)
        causes = attention_causes(
            wave,
            saved_parts.get("board rows") if saved_parts is not None else None,
            prev_loops,
            prev_loop_running,
            prev_halted,
            prev_driver_running,
            prev_converge,
            tick,
        )
        if tick.rows is not None:
            quiet_cause, clocks, worker_due = quiet_workers(cfg, wave, tick, clocks, worker_bound, wall())
            save_quiet(quiet_path(wave), clocks)
            if quiet_cause is not None:
                causes.append(quiet_cause)
        else:
            worker_due = None  # an unread board judges no row: its deadlines would only spin the loop
        snapshot_changed = tick.rows is not None and (saved_parts is None or saved_parts != tick.parts)
        moved = tick.rows is not None and (snapshot_changed or prev_loop_running != tick.loop_running)
        now = clock()
        if not causes:
            if moved:
                quiet_since = now
                quiet_deadline = now + quiet_bound
            elif now >= quiet_deadline:
                elapsed = max(quiet_bound, int(now - quiet_since + 1e-9))
                causes.append(f"quiet {elapsed}s (max-quiet {quiet_bound}s)")
        if causes:
            cli.say(f"HEARTBEAT wake {wave.wave}: {', '.join(causes)}")
            emit_full_read(wave, tick, reported_at, reported_parts)
            if tick.rows is not None:
                save_heartbeat_state(state, at=tick.stamp, checked_at=tick.stamp, parts=tick.parts, read=tick.read,
                                     loop_running=tick.loop_running)
            else:
                save_heartbeat_state(
                    state,
                    at=saved_at,
                    checked_at=tick.stamp,
                    parts=saved_parts,
                    read=saved_read_lines if saved_read_lines is not None else [],
                    loop_running=tick.loop_running,
                    alert_state=_alert_state_of(tick, prev_halted),
                    reported=_partial_reported(tick, reported_parts),
                )
            return 0
        reported_state: tuple[str, dict[str, Any]] | Literal["unknown"] = (
            (reported_at, reported_parts) if reported_at is not None and reported_parts is not None else "unknown"
        )
        if tick.rows is not None:
            if snapshot_changed or saved_at is None:
                saved_at = tick.stamp
                saved_read_lines = tick.read
                saved_parts = dict(tick.parts)
            save_heartbeat_state(
                state,
                at=saved_at,
                checked_at=tick.stamp,
                parts=saved_parts,
                read=saved_read_lines if saved_read_lines is not None else tick.read,
                loop_running=tick.loop_running,
                reported=reported_state,
            )
        else:
            save_heartbeat_state(
                state,
                at=saved_at,
                checked_at=tick.stamp,
                parts=saved_parts,
                read=saved_read_lines if saved_read_lines is not None else [],
                loop_running=tick.loop_running,
                alert_state=_alert_state_of(tick, prev_halted),
                reported=reported_state,
            )
        prev_loops = _loops_by_name(tick.parts["loops"])
        prev_loop_running = dict(tick.loop_running)
        h = halt_state(tick.parts["halted"])
        if h is not None and h[0] in (0, 1):
            prev_halted = h
        prev_driver_running = driver_running(tick.own)
        prev_converge = next_converge(prev_converge, tick.parts["prs"])


def cmd_wave(cfg: Config, args: list[str]) -> int:
    from ludics.fleetworker import (
        waveab, waveabjudge, waveabpairs, wavecritiques, wavedecide, wavedefaults, wavedeliver, wavedrive, wavelaunch, waveloop,
        waveprep, wavereview, waveunprep,
    )

    match args[:1]:
        case ["ab"]:
            if args[1:2] == ["judge"]:
                return waveabjudge.cmd_ab_judge(cfg, args[2:])
            return waveab.cmd_ab(cfg, args[1:])
        case ["ab-pairs"]:
            return waveabpairs.cmd_ab_pairs(cfg, args[1:])
        case ["audit-critiques"]:
            return wavecritiques.cmd_audit_critiques(cfg, args[1:])
        case ["render"]:
            return cmd_render(args[1:])
        case ["prep"]:
            return waveprep.cmd_prep(cfg, args[1:])
        case ["launch"]:
            return wavelaunch.cmd_launch(cfg, args[1:])
        case ["unprep"]:
            return waveunprep.cmd_unprep(cfg, args[1:])
        case ["loop"]:
            return waveloop.cmd_loop(cfg, args[1:])
        case ["heartbeat"]:
            return cmd_heartbeat(cfg, args[1:])
        case ["review"]:
            return wavereview.cmd_review(cfg, args[1:])
        case ["decide"]:
            return wavedecide.cmd_decide(cfg, args[1:])
        case ["decisions"]:
            return wavedecide.cmd_decisions(cfg, args[1:])
        case ["defaults"]:
            return wavedefaults.cmd_defaults(cfg, args[1:])
        case ["drive"]:
            return wavedrive.cmd_drive(cfg, args[1:])
        case ["turn"]:
            return wavedrive.cmd_turn(cfg, args[1:])
        case ["deliver"]:
            return wavedeliver.cmd_deliver(cfg, args[1:])
        case _:
            die(f"usage: {USAGE}")

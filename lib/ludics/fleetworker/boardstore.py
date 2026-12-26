"""Anchor-side wave boards (ludics-lite#619). Invoked by fleet-worker's ``board`` verb.

A board was a markdown file the coordinator edited with ``sed`` substitutions on table rows, which
broke on cell text holding ``#``, ``(``, ``)`` or ``/`` (OCANNL wave-20261014, three times). Now the
board is one JSON document per wave, ``<state root>/boards/<wave>.json``, and the markdown is a view
rendered from it: no cell text is ever a pattern, a delimiter or a shell word anywhere on its way in.

What a board is, and is not (the boundary every rule below is drawn against): a coordinator-only,
lease-gated, best-effort record of a wave, written in the coordinator's own words through this
verb. It is not a registry, a lock or a verdict source: nothing gates on it. So its durability is
that of one fsynced file replaced atomically -- a power loss may lose the latest write, never leave a
partial board -- with no directory sync. Its writer is the coordinator, and its recovery is a
re-read: a failed or interrupted write may or may not have landed (an acknowledgement lost after
the replace, a connection dropped), so before retrying one the coordinator re-reads the board with
``board show``. There is no outcome-unknown exit: 0 is written, anything else is re-read. Its
inputs are what the verb writes; a file edited by hand is read only as far as ``validate`` checks
its shape.

How it runs, as the execution registry runs (``registry.py``'s header): this module is SHIPPED.
``fleet-worker.sh board`` sends its source to the anchor, where a Python >= 3.12 runs it from stdin,
the writers inside the lease lock after the lease check (``lease.LEASE_MUTATION``), ``show`` with no
lock and no lease. So it imports nothing from the ``ludics`` package, and its argv is the contract:

Argv: <state root> <action> <coordinator> <json payload>

The payload word `-` says the payload is on file descriptor 3 (ludics-lite#636), one JSON string,
as ``registry.py``'s header states it for the registry; any other word is the payload itself.

  set   {"wave", "create", "new_row", "task", "fields": [[key, value], ...]}   a task's row: each key
        set, in order (a new key joins the row's end). A task with no row yet refuses unless
        ``new_row`` is true, when it joins the table's end (#1114: a task typed wrong, ``2032`` for
        ``t2032``, made an empty second row each time); the refusal names the nearest task the
        board has. ``new_row`` on a task that has its row is no refusal, as ``create`` is none on
        a board that exists. Four pairs are reserved, each a JSON array validated whole before
        anything is written (THE PLACEMENTS, below): ``placements`` UNIONS its pairs into the row's
        placements; ``unconfirmed_placements`` UNIONS its pairs into the placements and into the
        row's ``unconfirmed`` hold (a CLI task's prep, for its proposed legs);
        ``confirmed_placements`` UNIONS its pairs into the placements and RELEASES them from the hold
        (launch, for each leg it reserved); ``replace_placements`` REPLACES the placements, clears the
        hold and removes the row's legacy ``farside`` field in the same write, named alone. The key ``farside`` refuses: far-side worktrees are placements now (ludics#1558).
        A write of ``planner`` or ``planner_effort`` takes the existing paired row's
        ``plan_dir`` as a guard: give the same value in the write. Changing the directory
        or setting a mode other than ``paired`` or ``paired+critique`` clears the planner fields.
        THE LAUNCH STAMP: a write that leaves the row's ``state`` with ``launched`` as its first
        word (``;:,.`` stripped, case ignored) adds ``launched_at`` if the row has no stamp. The
        stamp is the store's clock (the same as ``updated_at``), and only a set naming
        ``launched_at`` can replace it.
        THE MERGE TIME (ludics#2120): ``merged_at`` is of the row's PR, written by ``board close``. A
        set that changes ``pr`` or ``repository`` and names no ``merged_at`` removes it, so ``board
        times`` never reads one PR's time for another.
        THE RELAUNCH COUNT (ludics#1236; the decision is ``ludics.fleetworker.tally``'s header):
        for compatibility, a set naming a ``launched`` state on a previously stamped row still
        counts a relaunch. A set that supplies its own ``relaunches`` writes that value directly.
        A set on the same CLI worker's row leaves counting to ``launch --replace``: the transport
        is ``cli`` or absent both times and ``worker`` and ``agent_host`` match as written.
        THE COUNTERS START AT ZERO: a set that creates a row also writes ``interventions=0``,
        ``routine_answers=0`` and ``relaunches=0`` after its own pairs (unless it names them), so a
        row that has the fields was measured from its start and a row without them (one made before
        ludics#1214, or for ``relaunches`` before ludics#1236) was not; a set on an existing row,
        ``--new-row`` again included, keeps the counts.
  spawned {"wave", "task", "agent", "transport", optional "model", optional "launch_id"} records the
        returned runtime identity on a prepared row (ludics#1264, ludics#1294). The runtime facts
        are nonblank text. An omitted model preserves the recorded one. It sets ``state=launched``
        and uses THE LAUNCH STAMP above. If ``launched_at`` was already present, it counts one
        relaunch for any transport. Both writers publish the row, counter and tally log together
        and acknowledge a relaunch with a ``BOARD TALLY`` line after the write acknowledgement. An
        invalid counter refuses the whole write.
        THE LAUNCH-ATTEMPT IDENTITY (ludics#1294; shared with ``wave launch``, ludics#1290): an
        optional caller-chosen opaque identifier matching ``LAUNCH_ID`` (same regex as ``WAVE`` and
        ``takeover.REQUEST_ID``: ``[A-Za-z0-9][A-Za-z0-9._-]*``, validated by ``launch_id_ok``; CLI
        flag ``--launch-id <id>``, payload key and row field ``launch_id``). The wave's recipe is
        ``<wave>-<task-slug>-<n>`` (for example ``w1123-t1294-1``, replacing characters outside
        ``[A-Za-z0-9._-]`` in task names such as ``ll#1``, where ``<n>`` is the 1-based attempt
        number chosen before spawning and reused on every retry of that attempt). ``launch_id`` is
        owned by ``spawned`` and refused by ``set``. When ``launch_id`` is supplied, ``spawned``
        writes ``fields["launch_id"]`` and records the attempt's runtime facts (``agent``,
        ``transport``, optional ``model``) and exact acknowledgement ``said`` under
        ``row["spawns"][launch_id]`` in the same atomic publish. Replaying an ID already in
        ``row["spawns"]`` with matching runtime facts is a no-op (nothing written, ``relaunches``
        and ``updated_at`` untouched, any later row state preserved) that prints the original
        ``said``; replaying it with different runtime facts refuses, nothing written. A distinct
        ``launch_id`` (even under the same ``agent``) counts a new spawn and updates
        ``fields["launch_id"]``. An unkeyed ``spawned`` or a legacy ``set`` relaunch behaves as
        before while clearing any stale ``fields["launch_id"]`` and keeping ``row["spawns"]``, and
        an unkeyed ``spawned`` still requires a re-read with ``show`` before retrying.
  tally {"counter", "why", "wave", "task", optional "turn_id", optional "message_sha256"} | {"counter", "why", "worker", "hosts": [box, ...], "done": [word, ...]}
        one more of a row's coordinator turns or relaunches (ludics#1214, ludics#1236, ludics#1342; the
        classifier and its closed list are ``ludics.fleetworker.tally``'s, near side): ``counter``
        is ``interventions``, ``routine_answers`` or ``relaunches``, and its value goes up by one
        under the same lease lock as set, in one publish, so two tallies never read one starting
        value. The value is a decimal count (``0`` or no leading zero), and a row without the key
        counts from 0; any other value refuses, nothing written. A row with none of the counters
        (one made before ludics#1214, its turns until now uncounted) also gets ``counted_from``,
        the tally's now, so its counts never read as a whole task's; a row with the others but
        without this one (``relaunches`` on a row made before ludics#1236) gets ``<counter>_from``
        instead. An ``interventions`` or ``relaunches`` tally also appends one log line in the same
        replace, ``<task> <counter>=<n>: <why>``; a ``routine_answers`` tally logs nothing. The row is
        named by ``wave`` and ``task`` (no row refuses, with the nearest task, as set does; no board
        refuses).
        THE TURN IDENTITY (ludics#1342): an optional caller-chosen opaque identifier matching
        ``TURN_ID`` (same regex as ``WAVE`` and ``LAUNCH_ID``: ``[A-Za-z0-9][A-Za-z0-9._-]*``,
        validated by ``turn_id_ok``; CLI flag ``--turn-id <id>``, payload key ``turn_id``).
        ``board tally`` passes the message file's name when no ``--turn-id`` is given (tally.py, THE
        TURN'S ID), so a wave names each message's file for its turn (``<task-slug>-<n>.md``).
        When ``turn_id`` is supplied, ``tally`` records the turn's facts (``counter``, ``why``,
        optional 64-hex ``message_sha256``) and exact acknowledgement ``said`` under
        ``row["tallies"][turn_id]`` in the same atomic publish. Replaying an ID already in
        ``row["tallies"]`` with matching facts is a no-op (nothing written, counter, log and
        ``updated_at`` untouched, any later row state preserved) that prints the original ``said``;
        replaying it with different facts (including differing ``counter``, ``why``, or
        ``message_sha256``, or presence/absence of ``message_sha256``) refuses, nothing written. A
        distinct ``turn_id`` counts one more, and an unkeyed ``tally`` behaves as before while
        keeping ``row["tallies"]`` and still requires a re-read with ``show`` before retrying.
        Recovery boundary: ``turn_id`` (and ``message_sha256``, which requires ``turn_id``) is
        accepted only on explicit ``wave``/``task`` payloads, never on worker-addressed tallies
        whose row lookup follows the currently active row. ``board tally`` hashes the raw message
        bytes into ``message_sha256`` so two different messages
        sharing a first line cannot silently collide under one ID; direct store callers without
        ``message_sha256`` match on ``counter`` and ``why`` alone.
        ``unstick`` and ``launch --replace`` know only a box and a worker, so they name
        ``worker`` and ``hosts`` (every spelling the near side knows: the fleet name and ``local``
        for this box, since a wave file may name either and prep writes it as given). The store
        uses ``scan``'s one listing of ``boards/`` and skips boards that fail to load or are not
        regular files. A matching row has the given ``worker``, an ``agent_host`` in ``hosts``, and
        ``transport`` ``cli`` or absent, since both verbs reach only CLI workers. Its state's first
        word (its ``state``, else its ``status``, with ``;:,.`` stripped and case ignored) is outside
        ``done``. Exactly one match is counted. Zero or multiple matches print
        ``BOARD TALLY NOTE ...; nothing counted`` on stdout and exit 0.
  placement {"wave", "worker", "host", "checkout"}                internal to execution assign:
        union the host into exec_hosts and the pair (host, checkout) into THE PLACEMENTS of the
        unique worker row, in one publish under the same lease lock as set. With the lease held, no
        board or no matching row is a no-op (assign also serves work without a wave board);
        ambiguous worker rows refuse. exec_hosts accepts commas or whitespace and is written
        comma-separated, its existing words in order, duplicates and the placeholder none gone. It
        and prep's first value stay only for Flotilla, which reads them in the board files until
        lukstafi/flotilla#13: ``status --json`` and ``board takeover`` derive the hosts instead
        (takeover.py's THE EXECUTION HOSTS), while ``show`` prints this text as stored, so it can still
        name a leg whose reservation failed. A pair outside THE PLACEMENTS' shape refuses before either
        changes. A row's legacy ``farside`` field is left as it is: this adds one checkout, it does not
        state the row's list.
        No row or board is created.
  forget {"wave", "task", "worker", "state"[, "expected_fields"]} internal to ``wave unprep``
        (waveunprep.py): remove the task's row, a compare-and-delete under the same lease lock as
        set, only while its ``state`` and ``worker`` fields are the given ones; any other row
        refuses, nothing written. No board or no row is a no-op (a retried removal whose first
        acknowledgement was lost). No other row, note or log line changes.
  note  {"wave", "create", "fields": [[key, value], ...]}           the wave's own facts (coordinator,
        scope, base, ...), shown above the table
  log   {"wave", "text"}                                            one line appended to the log,
        stamped with the time and the coordinator; nothing edits or removes a log line, and it
        never starts a board (an append is not idempotent: a retried first write must be)
  show  {"wave", "json"}                                            the markdown view, or the document
  scan  {"since_hours"}                                             every board, for ``status --json``
        (ludics#1165): no lock and no lease, as ``show``. It lists ``<root>/boards/`` once, keeps
        each entry named ``<wave>.json`` with the wave in the grammar below (anything else there --
        the writers' ``.board-`` temporaries included -- is skipped, not reported), and ``load``s
        each that is a regular file (a FIFO would block the scan): one that is not, does not
        validate or cannot be read is ``{"wave", "why"}`` under ``refused``, and the scan goes on. ``since_hours`` (a positive finite number, or null for
        every board) keeps a board whose ``updated_at`` is at or after this anchor's now less that
        many hours -- the clock that stamped it -- and refuses one whose ``updated_at`` is not this
        module's stamp (``%Y-%m-%dT%H:%M:%SZ``). No ``boards`` directory is no boards; a root or a
        ``boards`` that is no directory refuses. It prints one line, ``{"boards": [<document>...],
        "refused": [...]}``, the boards in name order. The payload names no wave.

THE PLACEMENTS (ludics#1558). A row's far-side worktrees are its ``placements`` member, beside
``fields``: an ordered JSON array of ``{"box": <box>, "path": <path>}`` objects, each exact pair
once, ``[]`` a known empty set. ``placements_ok`` is the one constructor, for ``validate``, ``set``
and ``placement`` alike. It checks shape only, a fail-closed allowlist: an object with exactly
those two keys, the box a nonblank string, the path valid UTF-8 text that is absolute as the
registry's checkouts are (``/``, or a drive letter and ``/`` or ``\\``). Nothing else about the text
is judged: a blank, a tab, a newline or a ``:`` is kept as written, since each producer (prep's legs,
launch's result, a dispatched checkout) already accepted it. Whether a path can be removed is the
reader's question (farside-close's allowlist), and how two spellings name one directory is
``board.place_key``'s, the one comparison prep and farside-close share. Every ordinary write
UNIONS, so no writer can erase a pair another recorded: ``set``'s ``placements=<JSON array>`` (prep
and launch, between which an assignment may land) and ``placement`` (assign) alike. The one
replacement is a deliberate statement of the whole list, ``set``'s ``replace_placements=<JSON
array>`` (``[]``: none), a coordinator's repair or correction; nothing else removes a pair.
UNCONFIRMED, a hold that only a confirmed reservation releases: a CLI task's prep records each
proposed leg (whose standing reservation launch takes later) as a placement AND in the row's
``unconfirmed`` list (same shape, ``set``'s ``unconfirmed_placements=``); launch releases a leg
(``confirmed_placements=``) only in the row write that records that leg's successful reservation.
So any launch that did not confirm a leg -- a refused or unanswered ``execution run``, a row write
that failed, a lost lease that skipped it, a launch never run -- leaves the hold. A native task's
prep reserves its legs before it writes the row (it stops otherwise), so it records them as plain
placements. A row with an ``unconfirmed`` pair needs reconciliation: farside-close keeps its every
placement before asking any box, naming the step (the coordinator reads the registry and the
worker's assignments, then states the row's list with ``replace_placements=``, which clears the
hold). The view writes each pair as one entry led by a status word, ``held`` (the hold names it) or
``placed``, and ``board takeover`` prints the hold as ``- unconfirmed:`` lines, each part through
``placement_part``. The boundary of that display: the status word is decided by the code and
precedes the data, the entries' separator (`` <br>``, a blank first) is the code's too, and
``placement_part`` keeps each value inside its one entry. How a markdown renderer draws the data
after the word is out of scope -- trimmed blanks, escapes, entities, links (a link title spanning
entries included), code spans -- since board values are written by the coordinator and prep, not
by untrusted input, and no writer of theirs builds markdown into a path. No placement is ever encoded in a string again: those four
pairs are the one text form, decoded here.

How rows written before ludics#1558 read: their far-side worktrees were one ``farside`` field,
whitespace-joined ``<box>:<path>`` words, which no verb splits any more. ``legacy_farside`` is the
one test of it: the field's text, or "" when it is absent, blank or ``none`` (whitespace around it
aside), a presence test and never a split. A row whose ``legacy_farside`` is not "" is
UNCONVERTED, whatever its ``placements`` holds (an assigned checkout may have joined it): its
readers refuse, keep or note it (each names how), and its repair is one ``set`` of
``replace_placements=[...]`` naming every worktree the row really has, from evidence (its
``worktree``, the prep manifest's legs, the registry's checkouts for its worker), which retires the
text. A pending CLI row (prepped by the old writer, not yet launched) is not repaired: its proposed
legs are no one's until its launch or cancellation settles them, so it stays opaque until then and
is reconciled after, from the registry and its assignments. Nothing else retires it: a union (prep, launch, assign) adds its pairs and leaves the text, so
a row prepared before the change and launched after it stays unconverted until that repair.

THE OWNER (ludics#1429). Several coordinators write boards at once, each under its own lease
(``lease.py``), so a board keeps the id of the lease that last wrote it, as ``lease``. A writer from
another lease is refused while the owner's lease is live, naming it; a board with no owner, or one
whose lease was released (nothing at all at its lease path, no file and no link: one that is there
and cannot be read refuses), is the next writer's. This module opens no lease file (ludics#1462):
the leases are THE LEASE FACTS that LEASE_MUTATION read under the lock and handed this program
on file descriptor 4 (``lease_facts``), the absence rule applied there alone, and the writer's lease
is ``my_lease``, from FLEET_LEASE, the directory it exports; with none (a direct call of this
module) nothing is checked or recorded. A tally by worker skips the boards another live lease owns.

What it accepts, fail-closed (anything else refuses, ``BOARD REFUSED: <why>`` on stderr, exit 1):
a wave is ``[A-Za-z0-9][A-Za-z0-9._-]*`` (it names a file); a key is ``[A-Za-z][A-Za-z0-9_-]*``; a
task is nonempty text with no control character (Unicode category Cc) and no line or paragraph
separator (Zl, Zp), not starting with ``-``; a value or a log line is any text that is valid UTF-8,
newlines included. ``set`` or ``note`` on a wave with no board refuses unless ``create`` is true;
``create`` on an existing board is no refusal, so a retried first write is safe. The flag is
deliberate (ludics#1697): a wave's name is a file's, so a write that started a board on its own
would turn a misspelt name into a second board, where the refusal names it. The skill's first board
write is spelled with it. ``log`` refuses a
wave with no board.

"No board" is a fact, not a sentence (#1047's follow-up): ``show`` of a wave with no board refuses
with exit NO_BOARD_EXIT (5), its line ``BOARD REFUSED: no board for wave <wave> on the anchor`` on
stderr for a person, and a reader (``takeover.board_status``) tests the exit, never the text. The
boundary of that exit, an allowlist: the state root is a directory and its ``boards/<wave>.json``
does not exist (``lstat`` says ENOENT: no file, no link, the ``boards`` directory absent with it).
Everything else stays exit 1 -- a root that is no directory, a ``boards`` that is a file, a path
that cannot be looked up or read, a dangling link, a board that is no board -- and so does a
writer's no-board refusal, which carries its hint. No other status is 5 on the far side's way
back: its shell exits 1 (no Python) or 255 (ssh), Python 1 or 2, a signal 128+.
A board file that does not parse as a board is refused, never overwritten. Every write is exactly
one ``os.replace`` of the whole document, so a reader without the lock sees the old board or the
new one, never a part.

The markdown view, and its boundary: the JSON document is the board, and the view is for reading.
Everywhere in it, a line break -- each one ``str.splitlines`` breaks at (``\\r\\n``, ``\\n``, ``\\r``,
``\\v``, ``\\f``, U+001C-U+001E, U+0085, U+2028, U+2029) -- is written ``<br>``, and any other
control character but the tab is written U+FFFD, so no text can end a row or a bullet. In a cell,
``|`` is written ``\\|`` with the backslashes just before it doubled, so the pipe stays escaped
whatever backslashes precede it (GFM's cell scanner reads ``\\\\`` as one escaped backslash); inside
a code span such a doubled backslash shows doubled. Nothing else is escaped, so text that is itself
markdown (backticks, links, emphasis) renders as markdown. Columns are the keys in the order the
rows first name them.

THE SCHEDULE (ludics#2055) is this store's other document: ``<state root>/schedule.json``, the
cross-coordinator's record of every project, kept by ``fleet-worker.sh schedule`` (``schedule.py``).
It lives here because a shipped program imports nothing from the package, and it is written as a
board is: ``publish``, one whole document under the anchor's one lock. Nothing gates on it. It is
one document for the fleet, outside ``boards/``, whose every ``.json`` is a wave:

  {"schedule": 1, "created_at", "updated_at", "keeper": {"id", "since"},
   "last_sweep_at": <UTC stamp>, "next_pause": "YYYY-MM-DD",
   "projects": {<project>: {"state", "wave", "shares": {<box>: <slots>}, "planned_at": <UTC stamp>,
                            "updated_at"}}}

``last_sweep_at``, ``next_pause``, ``wave``, ``shares`` and ``planned_at`` are absent while unset. A
project is named by the core name its wave ids carry, since one project may hold several
repositories. ``last_sweep_at`` is when the last complete slow sweep started, and says nothing per
backend or box: the sweep's own records do.

  schedule-show {"json"}                                    the markdown view, or the document
  schedule-take {}                                          make the caller the keeper; the only
        action that starts the file, and a no-op for the keeper it already has
  schedule-set  {"project", "new_project", "fields": [[key, value], ...]}   one project's fields, or
        the schedule's own dates when ``project`` is null, each key once. A project not there yet
        refuses unless ``new_project`` is true. ``none`` clears any field but ``state``. The values
        are ``PROJECT_KEYS``' and ``SCHEDULE_KEYS``' to judge, all before anything is written.

THE KEEPER. The cross-coordinator holds no lease, so the file names its one writer, the caller's
``<host>/<coordinator id>`` (the coordinator word of these actions). ``schedule-set`` refuses any
other caller; a session that replaces the keeper takes the file first, so the one it replaced is
refused at its next write instead of undoing its successor's. The lock keeps two writes apart, the
keeper two writers. It is a cooperative name, no authentication: two sessions given one
FLEET_COORDINATOR on one box are one keeper. No schedule action reads a lease.

LATER FIELDS join under version 1. A reader checks the members named above and no others, and the
view shows the rest as JSON; a writer keeps them, since it edits the document it loaded. A ``state``
outside today's words is read as text, and a stored box is never held against today's roster. Only
a change that an older reader would misread takes a new version number.

What may stand at the path, a closed list: nothing (``schedule-take`` creates it, ``schedule-show``
exits NO_BOARD_EXIT, ``schedule-set`` refuses), or a regular file that is a schedule (replaced
whole). Anything else (a symlink, a directory, a FIFO, a device, a socket, a file that is no
schedule) refuses, left as it is. No path is the caller's.
"""
import difflib
import json
import math
import os
import re
import shlex
import stat
import sys
import tempfile
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NoReturn, cast

type Doc = dict[str, Any]

WAVE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
PLANNER_KEYS = ("planner", "planner_effort")
PAIRED_MODES = ("paired", "paired+critique")
# THE LAUNCH-ATTEMPT IDENTITY (the header): the one launch-attempt ID grammar shared by
# ``board spawned`` (#1294) and ``wave launch`` (#1290), sharing WAVE's token grammar.
LAUNCH_ID = WAVE
SPAWN_FACT_KEYS = ("agent", "transport", "model")
SPAWN_RECORD_REQUIRED = frozenset({"agent", "transport", "said"})
SPAWN_RECORD_ALLOWED = frozenset({"agent", "transport", "model", "said"})
# THE TURN IDENTITY (the header): the one turn ID grammar for ``board tally`` (#1342), sharing
# WAVE's and LAUNCH_ID's token grammar.
TURN_ID = WAVE
SHA256 = re.compile(r"[0-9a-f]{64}")
TALLY_FACT_KEYS = ("counter", "why", "message_sha256")
TALLY_RECORD_REQUIRED = frozenset({"counter", "why", "said"})
TALLY_RECORD_ALLOWED = frozenset({"counter", "why", "message_sha256", "said"})
# What may not appear in a task name, which is a table row's first cell: a control character, or a
# character that breaks a line (U+0085 is Cc; U+2028 and U+2029 are Zl and Zp).
NOT_IN_TASK = frozenset({"Cc", "Zl", "Zp"})


NO_BOARD_EXIT = 5


class NoBoard(ValueError):
    """``show`` of a wave whose board, or of a schedule, that does not exist: exit NO_BOARD_EXIT (the header)."""


def refuse(message: str) -> NoReturn:
    raise ValueError(message)


def text_ok(value: Any, what: str) -> str:
    """Any string that is valid UTF-8 (a lone surrogate is a byte that was not)."""
    if not isinstance(value, str):
        refuse(f"{what} must be a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        refuse(f"{what} is not valid UTF-8 text")
    return value


def wave_ok(value: Any) -> str:
    if not isinstance(value, str) or not WAVE.fullmatch(value):
        refuse("a wave must be [A-Za-z0-9][A-Za-z0-9._-]*")
    return value


def key_ok(value: Any) -> str:
    if not isinstance(value, str) or not KEY.fullmatch(value):
        refuse(f"a key must be [A-Za-z][A-Za-z0-9_-]*: {json.dumps(value)}")
    return value


def launch_id_ok(value: Any) -> str:
    if not isinstance(value, str) or not LAUNCH_ID.fullmatch(value):
        refuse(f"a launch_id must be {LAUNCH_ID.pattern}")
    return value


def turn_id_ok(value: Any) -> str:
    if not isinstance(value, str) or not TURN_ID.fullmatch(value):
        refuse(f"a turn_id must be {TURN_ID.pattern}")
    return value


def sha256_ok(value: Any, what: str) -> str:
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        refuse(f"{what} must be 64 lowercase hex digits")
    return value


def task_ok(value: Any) -> str:
    task = text_ok(value, "a task")
    if not task or task.startswith("-") or any(unicodedata.category(c) in NOT_IN_TASK for c in task):
        refuse("a task must be nonempty, with no control character or line separator, and not start with '-'")
    return task


def planner_target_ok(
    task: str, planning: str | None, recorded_dir: str | None, plan_dir: str | None
) -> None:
    if planning not in PAIRED_MODES:
        refuse(f"planner fields require a paired planning mode on {json.dumps(task)}")
    if not plan_dir or plan_dir != recorded_dir:
        refuse(f"planner fields require the recorded plan_dir on {json.dumps(task)}"
               f" (has {json.dumps(recorded_dir)}, got {json.dumps(plan_dir)})")


def fields_ok(value: Any) -> list[tuple[str, str]]:
    if not isinstance(value, list) or not value:
        refuse("fields must be a nonempty list of [key, value] pairs")
    pairs: list[tuple[str, str]] = []
    for pair in cast(list[Any], value):
        if not isinstance(pair, list) or len(cast(list[Any], pair)) != 2:
            refuse("fields must be a nonempty list of [key, value] pairs")
        key, text = cast(list[Any], pair)
        pairs.append((key_ok(key), text_ok(text, "a value")))
    return pairs


def spawn_fields(payload: Doc) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for key in SPAWN_FACT_KEYS:
        if key == "model" and key not in payload:
            continue
        value = text_ok(payload.get(key), key)
        if not value.strip():
            refuse(f"{key} must not be blank")
        pairs.append((key, value))
    if "launch_id" in payload:
        pairs.append(("launch_id", launch_id_ok(payload["launch_id"])))
    return [*pairs, ("state", "launched")]


def spawns_ok(value: Any) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        refuse("spawns must be an object")
    out: dict[str, dict[str, str]] = {}
    for lid, raw in cast(dict[Any, Any], value).items():
        launch_id = launch_id_ok(lid)
        if not isinstance(raw, dict):
            refuse(f"spawn record {json.dumps(launch_id)} must be an object")
        entry = cast(dict[Any, Any], raw)
        keys = set(entry)
        if not SPAWN_RECORD_REQUIRED.issubset(keys) or not keys.issubset(SPAWN_RECORD_ALLOWED):
            refuse(f"spawn record {json.dumps(launch_id)} must hold agent, transport, said and optional model")
        record: dict[str, str] = {}
        for key in SPAWN_FACT_KEYS:
            if key in entry:
                text = text_ok(entry[key], f"spawn {key}")
                if not text.strip():
                    refuse(f"spawn {key} must not be blank")
                record[key] = text
        said = text_ok(entry["said"], "spawn said")
        if not said.strip():
            refuse("spawn said must not be blank")
        record["said"] = said
        out[launch_id] = record
    return out


def tallies_ok(value: Any) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        refuse("tallies must be an object")
    out: dict[str, dict[str, str]] = {}
    for tid, raw in cast(dict[Any, Any], value).items():
        turn_id = turn_id_ok(tid)
        if not isinstance(raw, dict):
            refuse(f"tally record {json.dumps(turn_id)} must be an object")
        entry = cast(dict[Any, Any], raw)
        keys = set(entry)
        if not TALLY_RECORD_REQUIRED.issubset(keys) or not keys.issubset(TALLY_RECORD_ALLOWED):
            refuse(f"tally record {json.dumps(turn_id)} must hold counter, why, said and optional message_sha256")
        record: dict[str, str] = {
            "counter": counter_ok(entry["counter"]),
            "why": text_ok(entry["why"], "tally why"),
        }
        if "message_sha256" in entry:
            record["message_sha256"] = sha256_ok(entry["message_sha256"], "tally message_sha256")
        said = text_ok(entry["said"], "tally said")
        if not said.strip():
            refuse("tally said must not be blank")
        record["said"] = said
        out[turn_id] = record
    return out


def string_map(value: Any, what: str) -> dict[str, str]:
    if not isinstance(value, dict):
        refuse(f"{what} must be an object")
    out: dict[str, str] = {}
    for key, text in cast(dict[Any, Any], value).items():
        out[key_ok(key)] = text_ok(text, "a value")
    return out


def validate(data: Any, wave: str, path: Path) -> Doc:
    """The document as this module writes it, or a refusal naming the file."""
    try:
        if not isinstance(data, dict):
            refuse("not an object")
        doc = cast(Doc, data)
        if type(doc.get("board")) is not int or doc.get("board") != 1 or doc.get("wave") != wave:
            refuse(f"not board version 1 of wave {wave}")
        for key in ("created_at", "created_by", "updated_at"):
            text_ok(doc.get(key), key)
        string_map(doc.get("notes"), "notes")
        tasks: Any = doc.get("tasks")
        if not isinstance(tasks, list):
            refuse("tasks must be a list")
        seen: set[str] = set()
        for entry in cast(list[Any], tasks):
            if not isinstance(entry, dict):
                refuse("a task entry must be an object")
            row = cast(Doc, entry)
            name = task_ok(row.get("task"))
            if name in seen:
                refuse(f"task {json.dumps(name)} appears twice")
            seen.add(name)
            string_map(row.get("fields"), "fields")
            text_ok(row.get("updated_at"), "updated_at")
            if "spawns" in row:
                spawns_ok(row["spawns"])
            if "tallies" in row:
                tallies_ok(row["tallies"])
            for member in ("placements", "unconfirmed"):
                if member in row:
                    placements_ok(row[member])  # THE PLACEMENTS (the header)
        log: Any = doc.get("log")
        if not isinstance(log, list):
            refuse("log must be a list")
        for entry in cast(list[Any], log):
            if not isinstance(entry, dict):
                refuse("a log entry must be an object")
            line = cast(Doc, entry)
            for key in ("at", "by", "text"):
                text_ok(line.get(key), f"log {key}")
        return doc
    except ValueError as exc:
        refuse(f"{path} is not a valid board ({exc}); nothing written")


def load(path: Path, wave: str) -> Doc | None:
    """The board at ``path``, or None when nothing is there (``lstat``'s ENOENT, the header's
    boundary); any other failure to look it up or read it raises (a refusal, exit 1)."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        refuse(f"{path} is not a valid board ({exc}); nothing written")
    return validate(data, wave, path)


def publish(path: Path, doc: Doc) -> None:
    """Write the whole document atomically: one fsynced file, then exactly one ``os.replace``, the last
    thing that can fail (the header: best effort, no directory sync)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".board-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(doc, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


# The view's boundary (the header): the line breaks str.splitlines breaks at.
LINE_BREAK = re.compile("\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
PIPE = re.compile(r"(\\*)\|")


def cell(text: str) -> str:
    """A table cell's markdown: one line, its pipes escaped whatever backslashes precede them."""
    return PIPE.sub(lambda m: m.group(1) * 2 + "\\|", lines(text))


def lines(text: str) -> str:
    """Text as one markdown line: line breaks as ``<br>``, other control characters as U+FFFD."""
    one = LINE_BREAK.sub("<br>", text)
    return "".join("\ufffd" if c != "\t" and unicodedata.category(c) == "Cc" else c for c in one)


def placement_part(text: str) -> str:
    """One box or path of THE PLACEMENTS as shown (the view and ``board takeover``): the text as stored
    when it is printable, holds no ``<`` or ``|`` and does not start with ``"``; otherwise JSON-quoted,
    ASCII-only and ``<`` as ``\\u003c``, so a value stays inside its one entry (no line break, no
    ``<br>``, no cell split) and never passes for another value's quoted form. A fail-closed allowlist
    for the raw form. Which entry is held is the status word's, never this text's (the header)."""
    if text.isprintable() and not text.startswith('"') and "<" not in text and "|" not in text:
        return text
    return json.dumps(text).replace("<", "\\u003c")


def render(doc: Doc) -> str:
    out = [f"# Board: {doc['wave']}", ""]
    notes = cast(dict[str, str], doc["notes"])
    for key, value in notes.items():
        out.append(f"- {key}: {lines(value)}")
    if notes:
        out.append("")
    tasks = cast(list[Doc], doc["tasks"])
    columns: list[str] = []
    for row in tasks:
        for key in cast(dict[str, str], row["fields"]):
            if key not in columns:
                columns.append(key)
    # THE PLACEMENTS (the header), one ``<status> <box>:<path>`` entry a line, the status word written by
    # this code before any data: ``held`` for a pair the UNCONFIRMED hold names (one held but not placed
    # is shown too), ``placed`` for any other; each part through ``placement_part``. The entries are
    # joined by `` <br>``, a blank first, so no value's last character (a Windows path's ``\``) can
    # escape the separator. A view, never read back.
    placed = any("placements" in row or "unconfirmed" in row for row in tasks)
    if tasks:
        out.append("| " + " | ".join(["task", *columns, *(["placements"] if placed else [])]) + " |")
        out.append("|" + " --- |" * (len(columns) + 1 + placed))
        for row in tasks:
            fields = cast(dict[str, str], row["fields"])
            cells = [cell(row["task"]), *(cell(fields.get(key, "")) for key in columns)]
            if placed:
                held = unconfirmed_of(row)
                pairs = placements_of(row)
                shown = [*pairs, *(pair for pair in held if pair not in pairs)]
                cells.append(cell(" \n".join(("held " if (box, path) in held else "placed ")
                                             + f"{placement_part(box)}:{placement_part(path)}" for box, path in shown)))
            out.append("| " + " | ".join(cells) + " |")
    else:
        out.append("(no tasks)")
    out.extend(["", "## Log"])
    for line in cast(list[Doc], doc["log"]):
        out.append(f"- {line['at']} {lines(line['text'])}")
    return "\n".join(out) + "\n"


def payload_word(word: str) -> str:
    """The JSON payload argv names: the word itself, or for ``-`` the one JSON string on fd 3 (the
    header). registry.py carries the same reader: each shipped module is self-contained."""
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


# THE PLACEMENTS (the header): a path absolute as registry.py's THE CHECKOUT reads one.
ABSOLUTE = re.compile(r"/|[A-Za-z]:[/\\]")
PLACEMENT_KEYS = frozenset({"box", "path"})
PLACEMENT_PAIRS = ("placements", "replace_placements", "unconfirmed_placements", "confirmed_placements")  # (the header)


def placement_ok(box: Any, path: Any) -> tuple[str, str]:
    """THE PLACEMENTS' shape (the header) for one pair: a nonblank box, an absolute path."""
    box = text_ok(box, "a placement's box")
    path = text_ok(path, "a placement's path")
    if not box.strip():
        refuse("a placement's box must not be blank")
    if not ABSOLUTE.match(path):
        refuse(f"a placement's path must be absolute (POSIX, or a drive letter): {json.dumps(path, ensure_ascii=False)}")
    return box, path


def placements_ok(value: Any) -> list[dict[str, str]]:
    """THE PLACEMENTS' one constructor (the header): the array as stored, each exact pair once, in
    first-seen order; anything but a list of ``{"box", "path"}`` objects refuses."""
    if not isinstance(value, list):
        refuse("placements must be a JSON array of {\"box\", \"path\"} objects")
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw in cast(list[Any], value):
        if not isinstance(raw, dict) or set(cast(dict[Any, Any], raw)) ^ PLACEMENT_KEYS:
            refuse("a placement must be an object with exactly box and path")
        entry = cast(dict[str, Any], raw)
        pair = placement_ok(entry["box"], entry["path"])
        if pair not in seen:
            seen.add(pair)
            out.append({"box": pair[0], "path": pair[1]})
    return out


def placements_of(row: Any) -> list[tuple[str, str]]:
    """A row's placements as (box, path) pairs, for a near-side reader of ``show --json``: none for a
    row without the member; a member outside the shape refuses (ValueError), as ``validate`` would."""
    if not isinstance(row, dict) or "placements" not in row:
        return []
    return [(entry["box"], entry["path"]) for entry in placements_ok(cast(dict[str, Any], row)["placements"])]


def unconfirmed_of(row: Any) -> list[tuple[str, str]]:
    """THE PLACEMENTS' UNCONFIRMED pairs of a row (the header), none without the member."""
    if not isinstance(row, dict) or "unconfirmed" not in row:
        return []
    return [(entry["box"], entry["path"]) for entry in placements_ok(cast(dict[str, Any], row)["unconfirmed"])]


def legacy_farside(fields: Any) -> str:
    """THE PLACEMENTS' test of a row from before ludics#1558 (the header): its ``farside`` text, or ""
    when it is absent, blank or ``none``. Never split."""
    text = cast(dict[str, Any], fields).get("farside", "") if isinstance(fields, dict) else ""
    text = text if isinstance(text, str) else str(text)
    return "" if text.strip() in ("", "none") else text


STAMP = "%Y-%m-%dT%H:%M:%SZ"


def launched(state: str) -> bool:
    """THE LAUNCH STAMP's test (the header): the state's first word is ``launched``."""
    words = state.split()
    return bool(words) and words[0].rstrip(";:,.").lower() == "launched"


COUNTERS = ("interventions", "routine_answers", "relaunches")  # tally's counters (the header)
LOGGED = ("interventions", "relaunches")  # the counters whose every count is a log line too
COUNT = re.compile(r"0|[1-9][0-9]*")


def counter_ok(value: Any) -> str:
    if value not in COUNTERS:
        refuse(f"a tally's counter is one of {', '.join(COUNTERS)}, not {json.dumps(value)}")
    return cast(str, value)


def cli_row(fields: dict[str, str]) -> bool:
    """A CLI worker's row: ``transport`` ``cli`` or absent (the header's tally by worker, and THE
    RELAUNCH COUNT's exception)."""
    return fields.get("transport", "cli") == "cli"


def bump(doc: Doc, row: Doc, counter: str, why: str, coordinator: str, now: str) -> str:
    """One more of the row's ``counter`` (the header's tally), written into ``doc`` and not yet
    published: the acknowledgement line, or a refusal for a value that is no count."""
    fields = cast(dict[str, str], row["fields"])
    old = fields.get(counter, "0")
    if not COUNT.fullmatch(old):
        refuse(f"the row of {json.dumps(row['task'])} holds {counter}={json.dumps(old)}, no count; nothing counted")
    if not any(key in fields for key in COUNTERS):
        fields["counted_from"] = now  # a row made before THE COUNTERS START AT ZERO: its counts are partial
    elif counter not in fields:
        fields[f"{counter}_from"] = now  # a row made before this counter was: its count of it is partial
    new = str(int(old) + 1)
    fields[counter] = new
    if counter in LOGGED:
        line = f"{row['task']} {counter}={new}: {why.strip() or '(no reason given)'}"
        cast(list[Doc], doc["log"]).append({"at": now, "by": coordinator, "text": line})
    row["updated_at"] = doc["updated_at"] = now
    return f"BOARD TALLY {doc['wave']}: {json.dumps(row['task'])} {counter}={new}"


def tally_request(payload: Doc) -> tuple[str, str, str | None, dict[str, str]]:
    """Validate a ``tally`` payload's counter, reason, optional turn_id and optional message_sha256."""
    counter = counter_ok(payload.get("counter"))
    why = text_ok(payload.get("why"), "a tally's why")
    turn_id = turn_id_ok(payload["turn_id"]) if "turn_id" in payload else None
    facts: dict[str, str] = {"counter": counter, "why": why}
    if "message_sha256" in payload:
        if turn_id is None:
            refuse("a tally's message_sha256 requires turn_id")
        facts["message_sha256"] = sha256_ok(payload["message_sha256"], "a tally's message_sha256")
    return counter, why, turn_id, facts


def count(path: Path, doc: Doc, row: Doc, coordinator: str, payload: Doc) -> str:
    """``tally``'s write (the header): the row's counter one more, its log line, optional turn_id
    record, one publish; or a no-op returning the original acknowledgement on a matching replay."""
    counter, why, turn_id, facts = tally_request(payload)
    if turn_id is not None:
        tallies = cast(dict[str, dict[str, str]], row.get("tallies") or {})
        if turn_id in tallies:
            recorded = tallies[turn_id]
            recorded_facts = {key: recorded[key] for key in TALLY_FACT_KEYS if key in recorded}
            if recorded_facts != facts:
                refuse(
                    f"turn_id {json.dumps(turn_id)} is already recorded on {json.dumps(row['task'])}"
                    " with different tally facts; nothing written"
                )
            return recorded["said"]
    said = bump(doc, row, counter, why, coordinator, now_utc().strftime(STAMP))
    if turn_id is not None:
        tallies = cast(dict[str, dict[str, str]], row.setdefault("tallies", {}))
        tallies[turn_id] = {**facts, "said": said}
    publish(path, doc)
    return said


def set_relaunched(before: dict[str, str], after: dict[str, str], pairs: list[tuple[str, str]]) -> bool:
    """The legacy set rule (THE RELAUNCH COUNT) after the first launch."""
    named = {key for key, _ in pairs}
    if "state" not in named or "relaunches" in named:
        return False
    if not launched(after.get("state", "")):
        return False
    same = all(before.get(key) == after.get(key) for key in ("worker", "agent_host"))
    return not (cli_row(before) and cli_row(after) and same)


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
        refuse(f"FLEET_LEASE {json.dumps(own)} names no lease id, so no lease's ownership can be read; nothing written")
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
            refuse(f"the lease facts on file descriptor {LEASE_FACTS_FD} cannot be read ({exc}); nothing written")
        facts: dict[str, list[str] | None] = {}
        for line in (line for line in raw.split("\n") if line):
            fields = line.split("\t")
            key = fields[1] if len(fields) > 1 else ""
            if fields[0] == "live" and len(fields) >= 4 and LEASE_ID.fullmatch(key) and key not in facts:
                facts[key] = [fields[2], fields[3], *(field for field in fields[4:] if field)]
            elif fields[0] == "unread" and len(fields) == 2 and (key == "" or (LEASE_ID.fullmatch(key) and key not in facts)):
                facts[key] = None
            else:
                refuse(f"the lease facts the mutation prelude read do not decode at {json.dumps(line)}; nothing written")
        if facts.get(mine) is None:
            refuse(f"the lease facts the mutation prelude read do not hold your lease as one that reads; nothing written")
        _FACTS.append(facts)
    return _FACTS[0]


def foreign_owner(doc: Doc) -> str | None:
    """THE OWNER (the header): the live lease of another coordinator that owns this board, as one
    readable phrase, or None when the caller may write it. Read from THE LEASE FACTS alone."""
    facts = lease_facts()
    owner = doc.get("lease")
    if facts is None or not isinstance(owner, str) or not owner or owner == my_lease():
        return None
    if owner not in facts:
        return None  # released: nothing at all at its lease path, no file and no link
    said = facts[owner]
    if said is None:
        refuse(f"the lease that owns the board of {doc['wave']} is there and cannot be read (leases/{owner}/lease on the"
               " anchor); nothing written")
    return f"{said[0]} since {said[1]} [{' '.join(said[2:])}]"


def own(doc: Doc) -> None:
    """Refuse another live lease's board; else mark it the caller's (THE OWNER)."""
    holder = foreign_owner(doc)
    if holder is not None:
        refuse(f"the board of {doc['wave']} belongs to the lease of {holder}; nothing written")
    if mine := my_lease():
        doc["lease"] = mine


def tally_by_worker(root: str, coordinator: str, payload: Doc) -> None:
    """``tally`` by ``worker`` and ``host`` (the header): the one row not done across every board."""
    if "turn_id" in payload or "message_sha256" in payload:
        refuse("turn_id requires an explicit wave and task")
    tally_request(payload)
    worker = text_ok(payload.get("worker"), "worker")
    hosts_raw: Any = payload.get("hosts")
    if not isinstance(hosts_raw, list) or not hosts_raw or not all(isinstance(h, str) and h for h in cast(list[Any], hosts_raw)):
        refuse("a tally by worker names its hosts, a nonempty list of text")
    hosts = [text_ok(h, "host") for h in cast(list[str], hosts_raw)]
    done_raw: Any = payload.get("done")
    if not isinstance(done_raw, list) or not all(isinstance(w, str) for w in cast(list[Any], done_raw)):
        refuse("a tally by worker names its done words, a list of text")
    done = {w.lower() for w in cast(list[str], done_raw)}
    if not worker:
        refuse("a tally by worker names a worker")
    found: list[tuple[Path, Doc, Doc]] = []
    for path, wave in board_files(root):
        try:
            doc = load_regular(path, wave)
        except (ValueError, OSError):
            continue  # a board that does not load holds no row this tally can count
        if doc is None or foreign_owner(doc) is not None:
            continue
        for row in cast(list[Doc], doc["tasks"]):
            fields = cast(dict[str, str], row["fields"])
            words = (fields["state"] if "state" in fields else fields.get("status", "")).split()
            word = words[0].rstrip(";:,.").lower() if words else ""
            if (fields.get("worker") == worker and fields.get("agent_host") in hosts and word not in done
                    and cli_row(fields)):
                found.append((path, doc, row))
    who = f"worker {json.dumps(worker)} on {' or '.join(json.dumps(h) for h in hosts)}"
    if not found:
        print(f"BOARD TALLY NOTE: no row of {who} that is not done, on any board; nothing counted")
        return
    if len(found) > 1:
        rows = ", ".join(f"{doc['wave']}/{row['task']}" for _, doc, row in found)
        print(f"BOARD TALLY NOTE: {who} names {len(found)} rows that are not done ({rows}); nothing counted")
        return
    path, doc, row = found[0]
    own(doc)
    print(count(path, doc, row, coordinator, payload))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


SCHEDULE_STATES = ("running", "closing", "ready", "held")
WITH_WAVE = ("running", "closing")  # the states of a project that has a wave
DATE = "%Y-%m-%d"
SHARE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)=(0|[1-9][0-9]{0,3})")


def dated(value: Any, form: str, what: str) -> datetime:
    """A time written exactly in ``form`` (STAMP or DATE): strptime alone also takes ``2027-1-3``."""
    try:
        at = datetime.strptime(value, form).replace(tzinfo=timezone.utc)
        if at.strftime(form) == value:
            return at
    except (TypeError, ValueError):
        pass
    refuse(f"{what} must be {'YYYY-MM-DDTHH:MM:SSZ' if form == STAMP else 'YYYY-MM-DD'}, not {json.dumps(value)}")


def shares_of(text: str) -> dict[str, int]:
    """``<box>=<slots>`` words, each box once: the shape alone (the roster is the near side's)."""
    out: dict[str, int] = {}
    for word in text.split():
        match = SHARE.fullmatch(word)
        if match is None or match[1] in out:
            refuse(f"shares are <box>=<slots> words, each box once, not {json.dumps(text)}")
        out[match[1]] = int(match[2])
    if not out:
        refuse("shares name at least one <box>=<slots>, or none")
    return out


def set_state(value: str, now: datetime) -> str:
    if value not in SCHEDULE_STATES:
        refuse(f"a project's state is one of {', '.join(SCHEDULE_STATES)}, not {json.dumps(value)}")
    return value


def set_moment(value: str, now: datetime) -> str:
    if value == "now":
        return now.strftime(STAMP)
    if dated(value, STAMP, "a time that is not `now`") > now:
        refuse(f"{value} is in the future on the anchor's clock ({now.strftime(STAMP)})")
    return value


def set_pause(value: str, now: datetime) -> str:
    # The date is a person's, in a zone this store does not know: it has passed once it has everywhere,
    # which is when it ends at UTC-12.
    if dated(value, DATE, "next_pause").date() < (now - timedelta(hours=12)).date():
        refuse(f"next_pause {value} has passed in every time zone (it is {now.strftime(STAMP)})")
    return value


# What ``schedule-set`` takes (THE SCHEDULE, the header): each key's judge of its text, given now.
PROJECT_KEYS: dict[str, Callable[[str, datetime], Any]] = {
    "state": set_state,
    "wave": lambda value, now: wave_ok(value),
    "shares": lambda value, now: shares_of(value),
    "planned_at": set_moment,
}
SCHEDULE_KEYS: dict[str, Callable[[str, datetime], Any]] = {"last_sweep_at": set_moment, "next_pause": set_pause}


def schedule_ok(data: Any) -> Doc:
    """The document as far as this version knows it (LATER FIELDS, the header), or a refusal."""
    if not isinstance(data, dict):
        refuse("not an object")
    doc = cast(Doc, data)
    if type(doc.get("schedule")) is not int or doc["schedule"] != 1:
        refuse("not schedule version 1")
    for key in ("created_at", "updated_at"):
        text_ok(doc.get(key), key)
    keeper: Any = doc.get("keeper")
    if not isinstance(keeper, dict):
        refuse("keeper must be an object")
    for key in ("id", "since"):
        text_ok(cast(Doc, keeper).get(key), f"keeper {key}")
    if "last_sweep_at" in doc:
        dated(doc["last_sweep_at"], STAMP, "last_sweep_at")
    if "next_pause" in doc:
        dated(doc["next_pause"], DATE, "next_pause")
    projects: Any = doc.get("projects")
    if not isinstance(projects, dict):
        refuse("projects must be an object")
    for name, entry in cast(dict[Any, Any], projects).items():
        project_name(name)
        if not isinstance(entry, dict):
            refuse(f"project {name} must be an object")
        project = cast(Doc, entry)
        for key in ("state", "updated_at"):
            text_ok(project.get(key), f"{name} {key}")
        if "wave" in project:
            wave_ok(project["wave"])
        elif project["state"] in WITH_WAVE:
            refuse(f"{name} is {project['state']}, which needs its wave")
        if "planned_at" in project:
            dated(project["planned_at"], STAMP, f"{name} planned_at")
        if "shares" in project:
            shares: Any = project["shares"]
            if not isinstance(shares, dict) or not all(
                    type(slots) is int and slots >= 0 for slots in cast(dict[str, Any], shares).values()):
                refuse(f"{name} shares must be an object of whole slot counts")
    return doc


def project_name(value: Any) -> str:
    if not isinstance(value, str) or not WAVE.fullmatch(value):
        refuse(f"a project must be {WAVE.pattern}, not {json.dumps(value)}")
    return value


def schedule_load(root: str, path: Path) -> Doc | None:
    """The schedule at ``path``, or None when nothing is there; every other kind refuses (the header)."""
    if not Path(root).is_dir():
        refuse(f"the anchor state root {root} is not a directory")
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        refuse(f"{path} is no regular file; left as it is")
    try:
        return schedule_ok(json.loads(path.read_text(encoding="utf-8")))
    except ValueError as exc:
        refuse(f"{path} is not a valid schedule ({exc}); left as it is")


def schedule_render(doc: Doc) -> str:
    """The view: every known member, ``-`` while unset, then each later one as JSON."""
    def shown(value: Any) -> str:
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    keeper = cast(dict[str, str], doc["keeper"])
    projects = cast(dict[str, Doc], doc["projects"])
    known = ("schedule", "created_at", "updated_at", "keeper", *SCHEDULE_KEYS, "projects")
    out = ["# Schedule", "", f"- keeper: {lines(keeper['id'])} since {lines(keeper['since'])}"]
    out += [f"- {key}: {lines(shown(doc.get(key, '-')))}" for key in ("updated_at", *SCHEDULE_KEYS)]
    later = {f"keeper {key}": value for key, value in keeper.items() if key not in ("id", "since")}
    later |= {key: value for key, value in doc.items() if key not in known}
    out += [f"- {lines(key)}: {lines(shown(value))}" for key, value in later.items()]
    columns = list(dict.fromkeys([*PROJECT_KEYS, "updated_at", *(key for entry in projects.values() for key in entry)]))
    out += ["", "| " + " | ".join(["project", *map(cell, columns)]) + " |", "|" + " --- |" * (len(columns) + 1)]
    for name, entry in projects.items():
        values = dict(entry)
        if "shares" in values:
            values["shares"] = " ".join(f"{box}={slots}" for box, slots in cast(dict[str, int], values["shares"]).items())
        out.append("| " + " | ".join([name, *(cell(shown(values.get(key, "-"))) for key in columns)]) + " |")
    return "\n".join(out) + "\n"


def schedule_main(argv: list[str]) -> None:
    """THE SCHEDULE's three actions (the header); the writers run under the anchor's lock."""
    root, action, caller, word = argv[1:5]
    decoded: Any = json.loads(payload_word(word))
    if not isinstance(decoded, dict):
        refuse("the payload must be a JSON object")
    payload = cast(Doc, decoded)
    path = Path(root) / "schedule.json"
    doc = schedule_load(root, path)
    if action == "schedule-show":
        if doc is None:
            raise NoBoard("no schedule on the anchor")
        sys.stdout.write(json.dumps(doc, indent=2, ensure_ascii=False) + "\n" if payload.get("json") else schedule_render(doc))
        return
    clock = now_utc()
    now = clock.strftime(STAMP)
    if not text_ok(caller, "the caller").strip():
        refuse("a schedule's writer needs a name")
    if action == "schedule-take":
        said = f"SCHEDULE TAKEN by {caller}"
        if doc is None:
            doc = cast(Doc, {"schedule": 1, "created_at": now, "updated_at": now, "projects": {}})
            said += " (started)"
        else:
            was = cast(dict[str, str], doc["keeper"])
            if was["id"] == caller:
                print(f"SCHEDULE TAKEN already by {caller} since {was['since']}")
                return
            said += f" -- was {lines(was['id'])} since {lines(was['since'])}, last written {lines(doc['updated_at'])}"
        doc["keeper"] = {**doc.get("keeper", {}), "id": caller, "since": now}
    elif action == "schedule-set":
        if doc is None:
            refuse("no schedule on the anchor (schedule take starts it)")
        keeper = cast(dict[str, str], doc["keeper"])
        if keeper["id"] != caller:
            refuse(f"the schedule is kept by {lines(keeper['id'])} since {lines(keeper['since'])}, last written"
                   f" {lines(doc['updated_at'])}, not by {caller}; if that session is gone, take over with"
                   " schedule take; nothing written")
        pairs = fields_ok(payload.get("fields"))
        named = [key for key, _ in pairs]
        if len(set(named)) < len(named):
            refuse("a set names each key once; nothing written")
        name = None if payload.get("project") is None else project_name(payload["project"])
        judges = SCHEDULE_KEYS if name is None else PROJECT_KEYS
        for key in named:
            if key not in judges:
                of = "the schedule's own" if name is None else "a project's"
                refuse(f"{key} is not one of {of} keys ({', '.join(judges)}); nothing written")
        changes = {key: None if value == "none" and key != "state" else judges[key](value, clock) for key, value in pairs}
        target = doc
        if name is not None:
            projects = cast(dict[str, Doc], doc["projects"])
            if name not in projects and payload.get("new_project") is not True:
                near = difflib.get_close_matches(name, list(projects), n=1)
                hint = f"; the nearest is {near[0]}" if near else ""
                refuse(f"no project {name} in the schedule{hint} (a new one takes set --new-project)")
            target = projects.setdefault(name, {})
            target["updated_at"] = now
        for key, value in changes.items():
            if value is None:
                target.pop(key, None)
            else:
                target[key] = value
        if name is not None:
            if "state" not in target:
                refuse(f"a new project needs its state ({', '.join(SCHEDULE_STATES)}); nothing written")
        said = f"SCHEDULE SET{'' if name is None else ' ' + name}: {' '.join(named)}"
    else:
        refuse(f"unknown action {action}")
    doc["updated_at"] = now
    publish(path, schedule_ok(doc))  # no writer leaves a file its readers refuse
    print(said)


def board_files(root: str) -> list[tuple[Path, str]]:
    """Every ``<wave>.json`` under ``<root>/boards/`` as (path, wave), in name order: ``scan``'s listing
    (the header), which ``tally`` by worker reads too. Any other entry is skipped, not reported; no
    ``boards`` directory is no boards; a root or a ``boards`` that is no directory refuses."""
    if not Path(root).is_dir():
        refuse(f"the anchor state root {root} is not a directory")
    directory = Path(root) / "boards"
    try:
        os.lstat(directory)
    except FileNotFoundError:
        return []
    if not directory.is_dir():
        refuse(f"{directory} is not a directory")
    with os.scandir(directory) as entries:
        names = sorted(entry.name for entry in entries)
    return [(directory / name, wave) for name in names
            if (wave := name.removesuffix(".json")) != name and WAVE.fullmatch(wave)]


def load_regular(path: Path, wave: str) -> Doc | None:
    """``load``, of a regular file only (a link to one included, as ``load`` reads it): a FIFO or a
    device would block the read, and every board after it."""
    if not stat.S_ISREG(os.stat(path).st_mode):
        refuse(f"{path} is no regular file")
    return load(path, wave)


def scan(root: str, payload: Doc) -> None:
    """``scan`` (the header): every board under ``root``, one JSON line, with no lock."""
    since: Any = payload.get("since_hours")
    if since is not None and (type(since) not in (int, float) or not math.isfinite(since) or since <= 0):
        refuse("since_hours must be a positive finite number of hours, or null")
    files = board_files(root)
    cutoff: datetime | None = None
    if since is not None:
        try:
            cutoff = now_utc() - timedelta(hours=since)
        except OverflowError:
            cutoff = datetime.min.replace(tzinfo=timezone.utc)  # a window wider than the calendar: every board
    boards: list[Doc] = []
    refused: list[Doc] = []
    for path, wave in files:
        try:
            doc = load_regular(path, wave)
            if doc is None:
                continue  # removed between the listing and the read
            if cutoff is not None:
                try:
                    stamp = datetime.strptime(doc["updated_at"], STAMP).replace(tzinfo=timezone.utc)
                except ValueError:
                    refuse(f"its updated_at {json.dumps(doc['updated_at'])} is no {STAMP} stamp, so no window can place it")
                if stamp < cutoff:
                    continue
        except (ValueError, OSError) as exc:
            refused.append({"wave": wave, "why": str(exc)})
            continue
        boards.append(doc)
    sys.stdout.write(json.dumps({"boards": boards, "refused": refused}, ensure_ascii=False) + "\n")


def main(argv: list[str]) -> None:
    root, action, coordinator, word = argv[1:5]
    raw = payload_word(word)
    decoded: Any = json.loads(raw)
    if not isinstance(decoded, dict):
        refuse("the payload must be a JSON object")
    payload = cast(Doc, decoded)
    if action == "scan":
        scan(root, payload)
        return
    if action == "tally" and "wave" not in payload:
        tally_by_worker(root, coordinator, payload)
        return
    wave = wave_ok(payload.get("wave"))
    path = Path(root) / "boards" / f"{wave}.json"
    doc = load(path, wave)
    if action == "show":
        if doc is None:
            if not Path(root).is_dir():
                refuse(f"the anchor state root {root} is not a directory")
            raise NoBoard(f"no board for wave {wave} on the anchor")
        sys.stdout.write(json.dumps(doc, indent=2, ensure_ascii=False) + "\n" if payload.get("json") else render(doc))
        return
    if doc is not None:
        own(doc)
    if action == "placement":
        worker = text_ok(payload.get("worker"), "worker")
        host = text_ok(payload.get("host"), "host")
        checkout = text_ok(payload.get("checkout"), "checkout")
        rows = [row for row in cast(list[Doc], doc["tasks"]) if row["fields"].get("worker") == worker] if doc else []
        if len(rows) > 1:
            refuse(f"worker {json.dumps(worker)} names multiple rows; nothing written")
        if not rows:
            print(f"BOARD PLACEMENT NOTE {wave}: no row for worker {json.dumps(worker)}; nothing written")
            return
        row = rows[0]
        # THE PLACEMENTS (the header): one pair unioned in through the one constructor, a legacy
        # ``farside`` field left as it is.
        placed = placements_ok([*cast(list[Any], row.get("placements", [])), {"box": host, "path": checkout}])
        fields = cast(dict[str, str], row["fields"])
        words = fields.get("exec_hosts", "").replace(",", " ").split()
        fields["exec_hosts"] = ",".join(dict.fromkeys([*(w for w in words if w != "none"), host]))
        row["placements"] = placed
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert doc is not None
        row["updated_at"] = doc["updated_at"] = now
        publish(path, doc)
        print(f"BOARD PLACEMENT {wave}: {json.dumps(worker)}")
        return
    if action == "forget":
        task = task_ok(payload.get("task"))
        worker = text_ok(payload.get("worker"), "worker")
        state = text_ok(payload.get("state"), "state")
        expected = fields_ok(payload["expected_fields"]) if "expected_fields" in payload else []
        tasks = cast(list[Doc], doc["tasks"]) if doc else []
        found = next((entry for entry in tasks if entry["task"] == task), None)
        if found is None:
            print(f"BOARD FORGET {wave}: {json.dumps(task)} has no row; nothing written")
            return
        fields = cast(dict[str, str], found["fields"])
        if fields.get("state") != state or fields.get("worker") != worker:
            refuse(f"the row of {json.dumps(task)} is state={json.dumps(fields.get('state'))} worker={json.dumps(fields.get('worker'))},"
                   f" not state={json.dumps(state)} worker={json.dumps(worker)}; nothing written")
        for key, value in expected:
            if fields.get(key, "") != value:
                refuse(f"the row of {shlex.quote(task)} changed field {shlex.quote(key)}. Nothing written.")
        assert doc is not None
        doc["tasks"] = [entry for entry in tasks if entry is not found]
        doc["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        publish(path, doc)
        print(f"BOARD FORGET {wave}: {json.dumps(task)}")
        return
    if action == "tally":
        if doc is None:
            refuse(f"no board for wave {wave} on the anchor")
        task = task_ok(payload.get("task"))
        tasks = cast(list[Doc], doc["tasks"])
        found = next((entry for entry in tasks if entry["task"] == task), None)
        if found is None:
            near = difflib.get_close_matches(task, [cast(str, entry["task"]) for entry in tasks], n=1)
            hint = f"; the nearest is {json.dumps(near[0])}" if near else ""
            refuse(f"no task {json.dumps(task)} on the board of {wave}{hint}; nothing counted")
        print(count(path, doc, found, coordinator, payload))
        return
    if action not in ("set", "spawned", "note", "log"):
        refuse(f"unknown action {action}")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if doc is None:
        if action not in ("set", "note") or payload.get("create") is not True:
            refuse(f"no board for wave {wave} on the anchor (start it with set or note --create;"
                   " no write starts one without it, so a misspelt wave name starts no second board)")
        doc = cast(Doc, {"board": 1, "wave": wave, "created_at": now, "created_by": coordinator,
                         "updated_at": now, "notes": {}, "tasks": [], "log": []})
        own(doc)
    match action:
        case "set" | "spawned":
            task = task_ok(payload.get("task"))
            pairs = spawn_fields(payload) if action == "spawned" else fields_ok(payload.get("fields"))
            if action == "set" and any(key == "launch_id" for key, _ in pairs):
                refuse("launch_id is recorded by board spawned, not board set")
            named = [key for key, _ in pairs]
            placed: list[dict[str, str]] | None = None
            unconfirmed: list[dict[str, str]] = []
            confirmed: list[dict[str, str]] = []
            replacing = False
            if action == "set":  # THE PLACEMENTS (the header): the reserved pairs, decoded and judged whole first
                if "farside" in named:
                    refuse("far-side worktrees are the row's placements now (ludics#1558): write"
                           " placements=[{\"box\": <box>, \"path\": <path>}, ...] to add, or replace_placements=[...]"
                           " to state the whole list, not farside; nothing written")
                given = [(key, value) for key, value in pairs if key in PLACEMENT_PAIRS]
                given_keys = [key for key, _ in given]
                if len(set(given_keys)) < len(given_keys) or ("replace_placements" in given_keys and len(given_keys) > 1):
                    refuse("a set names placements, unconfirmed_placements and confirmed_placements at most once each,"
                           " and replace_placements alone; nothing written")
                for key, value in given:
                    try:
                        decoded: Any = json.loads(value)
                    except json.JSONDecodeError as exc:
                        refuse(f"{key} is not JSON ({exc}); nothing written")
                    if key == "unconfirmed_placements":
                        unconfirmed = placements_ok(decoded)
                    elif key == "confirmed_placements":
                        confirmed = placements_ok(decoded)
                    else:
                        placed = placements_ok(decoded)
                        replacing = key == "replace_placements"
                pairs = [(k, v) for k, v in pairs if k not in PLACEMENT_PAIRS]
            tasks = cast(list[Doc], doc["tasks"])
            row: Doc | None = next((entry for entry in tasks if entry["task"] == task), None)
            if row is None:
                if action != "set" or payload.get("new_row") is not True:
                    near = difflib.get_close_matches(task, [cast(str, entry["task"]) for entry in tasks], n=1)
                    hint = f"; the nearest is {json.dumps(near[0])}" if near else ""
                    refuse(f"no task {json.dumps(task)} on the board of {wave}{hint} (a new row takes set --new-row)")
                row = {"task": task, "fields": {}, "updated_at": now}
                tasks.append(row)
                created = True
            else:
                created = False
            launch_id: str | None = None
            spawn_facts: dict[str, str] = {}
            if action == "spawned":
                spawn_facts = {key: value for key, value in pairs if key in SPAWN_FACT_KEYS}
                launch_id = next((value for key, value in pairs if key == "launch_id"), None)
                if launch_id is not None:
                    spawns = cast(dict[str, dict[str, str]], row.get("spawns") or {})
                    if launch_id in spawns:
                        recorded = spawns[launch_id]
                        recorded_facts = {key: recorded[key] for key in SPAWN_FACT_KEYS if key in recorded}
                        if recorded_facts != spawn_facts:
                            refuse(
                                f"launch_id {json.dumps(launch_id)} is already recorded on {json.dumps(task)}"
                                " with different spawn facts; nothing written"
                            )
                        print(recorded["said"])
                        return
            fields = cast(dict[str, str], row["fields"])
            before = None if created else dict(fields)
            if action == "set":
                changed = dict(pairs)
                planning = changed.get("planning", fields.get("planning"))
                if any(key in changed for key in PLANNER_KEYS):
                    planner_target_ok(task, planning, fields.get("plan_dir"), changed.get("plan_dir"))
                if (("planning" in changed and planning not in PAIRED_MODES)
                        or ("plan_dir" in changed and changed["plan_dir"] != fields.get("plan_dir"))):
                    for key in PLANNER_KEYS:
                        fields.pop(key, None)
                if any(key in changed and changed[key] != fields.get(key) for key in ("pr", "repository")):
                    fields.pop("merged_at", None)  # THE MERGE TIME (the header)
            for key, value in pairs:
                fields[key] = value
            if placed is not None and replacing:
                row["placements"] = placed
                row.pop("unconfirmed", None)  # THE PLACEMENTS: the list stated whole is the reconciliation
                fields.pop("farside", None)  # ...and retires the old text
            elif placed is not None or unconfirmed or confirmed:
                row["placements"] = placements_ok([*cast(list[Any], row.get("placements", [])), *(placed or []),
                                                   *unconfirmed, *confirmed])
            if unconfirmed or confirmed:  # THE PLACEMENTS' UNCONFIRMED hold: held, then released by a confirmation
                held = [e for e in placements_ok([*cast(list[Any], row.get("unconfirmed", [])), *unconfirmed]) if e not in confirmed]
                if held:
                    row["unconfirmed"] = held
                else:
                    row.pop("unconfirmed", None)
            if created:
                for key in COUNTERS:
                    fields.setdefault(key, "0")  # THE COUNTERS START AT ZERO (the header)
            if "launched_at" not in fields and launched(fields.get("state", "")):
                fields["launched_at"] = now  # THE LAUNCH STAMP (the header)
            row["updated_at"] = now
            # ASCII whatever the task holds (json escapes it; wave and keys are ASCII by grammar), so
            # no stdout encoding can fail the acknowledgement.
            if action == "spawned":
                said = f"BOARD SPAWNED {wave}: {json.dumps(task)}"
                lid_note = f" launch_id={launch_id}" if launch_id is not None else ""
                reason = f"board spawned agent={json.dumps(fields['agent'], ensure_ascii=False)}{lid_note}"
            else:
                said = f"BOARD SET {wave}: {json.dumps(task)} " + " ".join(named)
                reason = f"state={json.dumps(fields.get('state'), ensure_ascii=False)}"
            relaunching = False
            if before is not None and "launched_at" in before and (action == "spawned" or set_relaunched(before, fields, pairs)):
                relaunching = True
                why = f"{reason} on a row launched at {before['launched_at']}"
                said += "\n" + bump(doc, row, "relaunches", why, coordinator, now)
            if launch_id is None and (action == "spawned" or relaunching):
                # An unkeyed spawn or legacy set relaunch replaces the active launch, so drop any
                # prior launch_id from fields while retaining row["spawns"] for earlier replays.
                fields.pop("launch_id", None)
            if action == "spawned" and launch_id is not None:
                spawns = cast(dict[str, dict[str, str]], row.setdefault("spawns", {}))
                spawns[launch_id] = {**spawn_facts, "said": said}
        case "note":
            pairs = fields_ok(payload.get("fields"))
            notes = cast(dict[str, str], doc["notes"])
            for key, value in pairs:
                notes[key] = value
            said = f"BOARD NOTE {wave}: " + " ".join(key for key, _ in pairs)
        case _:
            text = text_ok(payload.get("text"), "a log line")
            if not text.strip():
                refuse("a log line must not be empty")
            log = cast(list[Doc], doc["log"])
            log.append({"at": now, "by": coordinator, "text": text})
            said = f"BOARD LOG {wave}: line {len(log)} at {now}"
    doc["updated_at"] = now
    publish(path, doc)
    print(said)


def run(argv: list[str]) -> int:
    """``main`` with the board's exit: any failure is one ``BOARD REFUSED: <why>`` line on stderr, exit
    1 (whether a failed write landed is a re-read's to say: the header), or NO_BOARD_EXIT for show's
    no board. A ``schedule-`` action is ``schedule_main``'s, refused as ``SCHEDULE REFUSED``."""
    _FACTS.clear()
    schedule = any(action.startswith("schedule-") for action in argv[2:3])
    try:
        if schedule:
            schedule_main(argv)
        else:
            lease_facts()   # first, before this program opens a file of its own that could take descriptor 4
            main(argv)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"{'SCHEDULE' if schedule else 'BOARD'} REFUSED: {exc}", file=sys.stderr)
        return NO_BOARD_EXIT if isinstance(exc, NoBoard) else 1
    return 0


# A program (``python - <argv>`` on the anchor) or ``runpy.run_path``, never an import.
if __name__ in ("__main__", "<run_path>"):
    if (status := run(sys.argv)) != 0:
        sys.exit(status)

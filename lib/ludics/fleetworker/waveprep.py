"""``wave prep``: one worker's launch prep in one call (ludics#1047).

``wave prep <wave.json> <task> --base <rev> [--issue <N> | --source <N>] [--mode none|paired|paired+critique]
[--legs <box,...>] [--allow-rival <pr>]... [--profile <name>] [--host <box>] [--tier <tier>]
[--acceptance measurement] [--reassignment-reason <reason>] [--triage <reason> [--triage-boxes <box,...>]]
[--stage <s>] [--input <pattern>]... [--evidence <name>]... [--plan-gate]`` makes what a worker needs before it is spawned: its
worktree and branch, its scratch directory, its standing reservations (the agent host's, and one per
GPU home box ``--legs`` names), its rendered brief, its ``execution assign`` base, and its board row.
Each wave's ``next.sh`` did this by hand, and each copy lost an exit status in a pipe, rendered the
brief after the worktree existed, and printed rival PRs without refusing on one.

ASSIGN BASE AND MANIFEST. In a trusted wave directory, prep requires both paths absent at
preflight (lexists rejects regular files, symlinks, FIFOs, devices and every other existing entry).
Only the manifest is replaced on later steps of this prep. No descriptor destinations or concurrent
changes to the directory are supported.

THE TASK. ``<task>`` is the board's task id. A ``t<N>`` task is issue N of the wave file's
``issue_repository`` unless ``--issue`` names another; any other id (a post-wave ``p8``) is no
issue's and needs ``--source <N>``, the issue it came from: it gets no ``ISSUE`` placeholder and no
``issue=`` on its row, so a template that still speaks of closing an issue refuses to render rather
than give a no-issue task a closing keyword. The worker is ``<worker_prefix>-<N>`` (``-<task>``
for a --source task), its branch ``<kind>/<worker>``, its worktree
``<checkout>-worktrees/<worker>``, its scratch ``<wave dir>/scratch/<task>``.

THE STAGE (ludics#1491). ``--stage <s>`` names one stage of an issue split into several issue
tasks. It appends ``-<s>`` to the name the worker and the plan directory are built from
(``Prep.stem``, ``<N>``), so each stage has its own worker, branch, worktrees and plan directory.
It changes nothing else: the task id still keys the row, the manifest (which records ``stage``),
the scratch and the reservations, and the subject and its closing are the task's as before. The
names stay disjoint by grammar: ``STAGE`` is lowercase letters and digits (no case-only twins on a
case-insensitive filesystem, and no hyphen, so ``<N>-<s>`` is never another stage's leg worktree
``<N>-<t>-<suffix>``); a stage that is a leg's ``suffix``, or its first hyphenated words, refuses
(``<N>-<s>`` would be ``<N>``'s leg worktree); an issue task's stem starts with a digit, a --source
task's with a letter; and a --source task takes no stage, since its task id names it already. THE
BOARD read refuses a task whose worker another task's row already names (``worker=``, compared
case-folded): two tasks of one issue need a stage each but one. It also refuses a worktree of this
task, its host's or a leg's, that another row records (``agent_host=`` with ``worktree=``, and each
of the row's structured placements, boardstore's THE PLACEMENTS): one comparison of placements,
whatever the legs are named or the wave file says now (it may have changed between two preps; the
board keeps what each made). A placement's key is the box's fleet name (``transport.fleet_name``:
``local`` is this box) and the path NFC-normalized, its leading slashes collapsed to one,
``os.path.normpath``-ed and case-folded, one key for recorded and proposed paths alike
(``board.place_key``, shared with farside-close's live-row gate), so a trailing ``/``, a ``//``
root, a lexical ``..``, a case-only difference or an NFD spelling a writer recorded (``execution
assign`` keeps a checkout as given) compares equal to the same directory. What prep itself proposes it spells one
way: it refuses a checkout (the host's or a leg's) that is not canonical (``canonical``:
``os.path.normpath`` leaves it as it is, no leading ``//``, Unicode NFC). Each placement is read as
its writer recorded it, a pair (a blank, a Windows ``C:/src``, anything absolute), and only one on
this task's boxes is compared at all, so an unrelated row never stops a prep. The one refusal on the
board's side is a row from before ludics#1558 (boardstore's ``legacy_farside``: a ``farside`` text
that is not blank or ``none``), on any box: its worktrees cannot be read, so disjointness cannot be
shown, and the refusal names the repair (one ``board set ... replace_placements=[...]`` from evidence).
Paths are not ``realpath``-ed (most are another box's, and a symlink there cannot be read here).
Prep writes its new row's placements, its legs' worktrees (``[]`` with none), through
``board.placements_field``: a native task's as plain placements (its standing legs are reserved
before the row is written), a CLI task's held UNCONFIRMED (boardstore's header) until its launch
confirms each leg's reservation.

THE WORKER'S KIND AND HOST (a mixed wave). ``--profile <name>`` gives the task one of the wave
file's ``profiles`` in place of the wave's own transport and kind, and ``--host <box>`` puts a CLI
worker's agent on another box than the wave's agent host (a native worker runs where its
coordinator does, so ``--host`` with a ``subagent`` transport refuses). A host that is not the
agent host is one of the wave file's ``hosts``: the worktree is then
``<hosts.<box>.checkout>-worktrees/<worker>`` and the scratch ``<hosts.<box>.scratch>/<wave>/<task>``,
both on that box. HOST, WT, SCR and CHECKOUT (the host's clone) are the task's own.

THE TRIAGE OWNER (ludics#1476). ``--triage <reason>`` appoints the task the owner of the standing
halt's triage (issue-wave's references/integration-loop.md, *On a regression, stop the world*): the
one prep the halt admits. The anchor gate's halt check becomes a read of the halt's generation
(``lease.triage_gate``), and no halt, or a legacy one with no id, refuses, nothing made. The
triage's boxes are the task's standing boxes (its host and each leg's) and those
``--triage-boxes`` names (the boxes of its later assignments and its Windows witness's Linux host,
each a FLEET_BOXES entry), sorted. Prep writes the three facts -- ``triage_reason``,
``triage_boxes`` and ``triage_halt``, the generation -- into what the later verbs read: each
standing payload (``triage_reason`` in the request, the others beside it), the ``execution
assign`` base, and the launch record (``wave launch`` then passes ``launch --force --allow-red-base
<reason> --triage-halt <id>``). The row gets them too (``triage``, ``triage_boxes``,
``triage_halt``), as the record a reader sees; no verb reads them back from it. Every reservation
made from them is admitted by registry.py's THE APPOINTED TRIAGE: under that halt as its triage,
with no halt as an ordinary one, under any other ``all`` halt not at all (its rule for a ``launches``
halt is there). The boundary: prep does not check
that the reason names the red, or that no other owner holds the triage (the registry refuses a
second owner at its first reservation: a native task's here, a CLI task's at its launch).

THE ISSUE-NUMBER SPLIT. With a ``split`` in the wave file (wave.py), successful prep emits a NOTE
on stderr for a worker that is off its issue's arm: the profile ``split`` names for the parity of
the resolved decimal issue number (the source for a post-wave task). The worker is off the arm when
its profile is the other arm's, its resolved kind differs from the arm's, or its model or effort
differs where both name one. So a third profile of the arm's kind and model (a native alias of a
CLI arm) is on it, and so is the wave's own worker of that kind. Where ``split`` names profiles, a
second NOTE says when the arm's profile or the worker leaves its model or its effort unnamed: ``wave ab``
counts a row in a declared arm only when both name both (waveab.py, THE DECLARED ARM). A gemini model's
slug carries its effort, so a gemini one is noted for its model alone. The text form's arm is a kind
alone (``LEGACY_SPLIT_KINDS``). The check reads neither tier nor prose. A ``--reassignment-reason <reason>`` is a nonblank single line
of printable text; it suppresses both NOTEs and is stored verbatim on the board row and with its
resolved prep inputs.
Presence of that field marks the reassignment. The comparison changes neither the worker nor
the prep exit status. The driver's internal ``--reassignment-approval`` carries a saved approval
instead of a manual reason. Prep checks it against the inputs it resolves before making anything.

THE DRIVER'S CONFIG (ludics#1383). ``wave drive`` holds the wave file it loaded at its start, and
each prep reads the file as it is now. The driver's internal ``--driver-config <json>`` is
``launch_config`` of the driver's copy: the keys a queued task's prep is decided and made by. Prep
computes the same object from the file it loaded and, on any difference, refuses before reading or
making anything, with its own exit status ``CONFIG_CHANGED`` (3) and one line naming each changed
key with the driver's value and the file's. Only the keys the driver sent are compared: a key a newer
prep adds to ``launch_config`` is no edit under a driver that does not know it (ludics#2032), while one
the driver sent and prep no longer has reads as ``absent`` in the file. The compared keys
are a fail-closed allowlist: ``wave``, ``repository``, ``issue_repository``, ``checkout``,
``agent_host``, ``vars.MAIN``, ``hosts`` (its box names, sorted: the driver places a task among
them, wavedrive.py's THE PLACEMENT AT LAUNCH, ludics#1853) and the named profile's ``transport``,
``kind``, ``model`` and ``effort``. A profile or var that is absent reads as ``absent``, and a file
that no longer parses is the same refusal (``unreadable_wave``), not a usage exit. Every other key
(other profiles, a host's ``checkout`` and ``scratch``, ``legs``, ``loops``, ``review``, other
``vars``, the wave's own ``transport`` and ``kind``) is not compared: the driver reads none of them
to decide or build a queued CLI task's prep call, so only prep's own read of them counts. A prep run by hand passes no such object and is
not compared.

A CLI TASK (transport ``cli``) is prepared and not made. ``fleet-worker.sh launch`` makes a CLI
worker's worktree on its box and takes its standing reservation in one fenced step, so prep makes
neither: it writes the brief, the standing payloads (the host's without a ``checkout``, which
launch fills in; unreserved), the assign base and the pending row, and its manifest records what
``wave launch <wave.json> <task>`` (wavelaunch.py) needs to start the worker. Its reads skip what
only the host can answer (a remote host's worktree path and local branch); ``launch`` refuses those
on the box. Its shipped template directory is ``cli-<kind>``.

THE TIER. ``--tier`` is the task's difficulty tier as the sequencing plan rates it, one of ``TIERS``
(D1, D1/D2, D2, D2/D3, D3), written to the row as ``tier=``. It changes nothing prep makes; it is
there so a comparison of worker profiles (issue-wave's references/ab-testing.md) reads each
row's tier, ``model=`` and ``launched_at`` beside its PR's outcome, not the task part's prose. A
task prepared with no ``--tier`` gets no ``tier=``. When both ``light`` and ``strong`` exist and no
``split`` applies, successful prep notes a missing or different profile for a supplied tier unless
there is a reassignment reason. Launch's ``-native`` alias counts for its profile when it is a
subagent with the same kind, model and effort.

THE CRITIC. Independently, successful ``paired+critique`` prep notes an exact match between the
worker's named model and a critic resolved from this wave file. It
cannot predict a later override or infer an unnamed worker model. Both notes go to stderr only.

THE ACCEPTANCE (ludics#1412). ``--acceptance measurement`` marks a measurement-accepted task, one
of ``ACCEPTANCES`` (``measurement``), written to the prep manifest (top-level ``"acceptance"``) and
to the board row as ``acceptance=measurement``. Measurement acceptance is enforced through the peer
review checkpoint (``wave review`` and ``prreview/checkpoint.py``), so prep refuses
``--acceptance measurement`` when the wave file names no reviewer (``Wave.review_for``) for the
task's effective worker kind. A task prepared with no ``--acceptance`` gets no ``acceptance=``.

THE EVIDENCE (ludics#1966). Each ``--evidence <name>`` (evidence.py's NAME, repeatable) declares a run
the task owes at its merge, such as a comparison that ends after the review. It goes to the prep
manifest (``"evidence"``), whence ``wave review`` declares it on the PR under the at-open checkpoint's
heading, and ``merge`` holds the PR for its result (prreview/evidence.py). That post is what publishes
it, so prep refuses ``--evidence`` where no reviewer is configured, as for the acceptance.

THE PLAN GATE (ludics#2109). ``--plan-gate`` adds ``plan-gate.md`` to the brief: the worker plans, ends
its turn with the plan and implements only at ``GO_IMPLEMENT <sha>``. The manifest records it as a
top-level ``"plan_gate": true``, and has no such key without the option, so an ordinary prep's manifest is
what it was. ``wave launch --plan-only`` refuses a task whose manifest does not say it (wavelaunch.py's
PLAN ONLY). A triage owner is refused with it: it acts now. BOUNDARY: prep records that the part was
rendered, not what it says, so a wave directory's own ``plan-gate.md`` is the coordinator's to get right.

THE BRIEF is wavebrief.py's render of these parts, in this order: THE COMMON PARTS; ``tasks/<task>.md``;
with --legs, ``legs.md``, whose ``@@LEGLINES@@`` is ``leg.md`` rendered once per leg; with a --mode
other than none, ``planning-<mode>.md``; with --plan-gate, ``plan-gate.md``; and ``tail.md`` when it exists. Every part but tail.md is
required. The NAMEs every part is given: WAVE, T (the task), N, ISSUE (``<issue_repository>#<N>``,
issue tasks only) or SOURCE (--source tasks only), REPO, ISSUE_REPO (the wave file's
issue_repository, every task), CHECKOUT (the repository's clone on the worker's host), WAVE_DIR,
WT, BR, BASE (the full SHA), BASE_ORIGIN (the verified origin at prep time, or the explicit base
revision), SCR, SCR_PARENT (the host-local, wave-shared parent of SCR), WORKER, HOST (the agent
host), MODE, ACCEPTANCE (``measurement`` when ``--acceptance measurement`` was passed, else
``standard``), EVIDENCE (the ``--evidence`` names, else ``none``), SLOT_WAIT (a batch's slot ``--wait``, execution.BATCH_SLOT_WAIT: THE BATCH WAIT, which
``execution assign`` names too), SHORT_BOUND (``execution slot --short``'s bound, config.SHORT_BOUND:
slot.py's THE SHORT LANE), PROJECT (THE PROJECT PART, only where a part names it), and the wave file's ``vars``;
``leg.md`` is given LEG (the box), LEG_ID (its reservation id), LEG_WT (the far-side worktree),
LEG_CHECKOUT and the leg's ``vars`` besides. The reservations' purposes are rendered with the same
NAMEs, PROJECT aside.

THE TASK PATHS (ludics#1759: four workers of one wave were sent to files that did not exist). The
rendered task part's file lines are checked against the tree at the task's base, and a path absent
there refuses, before anything is made. Recognised forms (closed), and nothing else is read:
  - a LABEL LINE: a line of the task part that starts, after optional indentation, an optional
    ``- `` or ``* `` list marker and an optional ``**``, with ``Main files`` or ``Files you own``,
    an optional ``**``, and ``:``, case as written;
  - its BLOCK: that line and the lines after it up to (not including) the first blank line,
    heading (``#``), list item (``-``, ``*``, ``+`` or ``1.``/``1)`` and a space) or other label line;
  - its SPANS, paired as CommonMark pairs them: outside a span a backslash escapes the ASCII
    punctuation after it (an escaped backtick opens nothing), a run of backticks closes at the next
    run of the same length, and a run that never closes is text;
  - a PATH: the text of a span opened by a single backtick, ``[A-Za-z0-9_.-]`` segments joined by
    ``/``, at least two of them, an optional trailing ``/`` (a directory), no ``.`` or ``..`` segment;
    checked with ``git cat-file --batch-check`` as ``<base>:<path>`` in the wave's checkout, a
    trailing ``/`` kept, so it names a directory only;
  - an EXEMPT path: one whose closing backtick is followed at once by `` (new)``, a file the task creates.
NOT read: a span with no ``/`` (a bare name such as ``wavebrief.py``, whose directory the prose
gives), a span holding a space, ``{``, ``*``, ``<``, ``~``, ``#``, ``@`` or any other character
outside the segment set (a glob, a brace list, a placeholder, an absolute or home path, an
``owner/name#N``), a span opened by two or more backticks, a path anywhere else in the task part or in any other part
(the common parts, the project part, the legs', planning and tail parts), and whether a path is the
right file, only that it exists.

THE HOST PATH BOUNDARY. For a worker outside the wave's agent host, prep refuses the exact
``@@WAVE_DIR@@`` placeholder in every part it renders (including the selected project part,
leg parts and reservation purposes). WAVE_DIR is the coordinator's path; SCR_PARENT is shared
by this wave's workers on the worker's host. This checks placeholders in selected parts only:
not literal paths, prose, unused parts or the meaning of values supplied by wave/leg vars.
Agent-host workers may still name WAVE_DIR. Generic ``wave render`` has no host and is unchanged.

THE COMMON PARTS, the sections every worker's brief opens with. A wave directory's ``common.md`` is
all of them, whole, when it exists (a wave that writes its own brief). Else they are ``COMMON``, in
order: ``who.md``, ``where.md``, ``startup.md``, ``task.md``, ``tests.md``, ``requests.md``,
``blocking.md``, ``context.md``, ``landing.md``, ``checkpoint.md`` (only for a wave file that names
a ``review``: the review checkpoint's protocol, wavereview.py) and ``after-merge.md``. Each is the
first of: the wave directory's ``common/<part>``; the shipped part of the worker's own kind,
``issue-wave/templates/<native|cli>-<kind>/<part>``; the shipped ``issue-wave/templates/shared/<part>``.
The repository ships a kind's ``OWN`` parts (who it is, how it runs tests, how it holds a long run,
its context) for ``native-claude``, ``native-codex``, ``native-gemini``, ``cli-claude``, ``cli-codex`` and
``cli-gemini``, and the ``SHARED`` parts once, so a rule both transports follow is stated in one file.
A part found nowhere refuses, naming it.

THE PARTS, where each other part is found (ludics#1072): the wave directory's part wins; for the
``PLANNING`` parts (``planning-paired.md``, ``planning-paired+critique.md``, ``plan-gate.md``) the shipped
``issue-wave/templates/shared/<part>`` stands in when the wave directory has none and the worker's
kind is one of ``PAIRED`` (``native-claude``, ``native-gemini``, ``cli-claude``, ``cli-codex``, ``cli-gemini``; a
native Codex worker sends its plan mid-turn, so a wave that pairs or gates one supplies its own); any other part
is the wave directory's or refuses. The shipped parts are the reference brief, where a worker's
rules live (issue-wave SKILL.md's *The brief* says what a task part adds to them), and
are read by check-prompts (checkprompts/brieftemplate.py). They hold no project fact: the NAMEs they use are the built-ins
above plus briefparts.py's ``SHIPPED_VARS`` (COORDINATOR, the coordinator's session id, and MAIN, the main branch),
which the wave file's ``vars`` supply, and PROJECT. The common parts and the planning parts speak of
no ISSUE and no SOURCE (a plan comment goes on ``@@ISSUE_REPO@@#@@N@@``, the source issue for a
--source task), so they render for a --source task, paired or not (ludics#1491).

THE PROJECT PART, the value of PROJECT, read only when some part names ``@@PROJECT@@``: the wave
directory's ``project.md`` when it exists, else the file the wave file's ``project_part`` names,
read from the checkout at the task's base, else at the local remote-tracking default-branch tip
(``origin/<vars.MAIN>``). Prep never fetches or reads the checked-out tree. It reports the selected
path and revision. The default tip is resolved once with the base, so the origin label and
fallback refer to the same commit even if a remote-tracking ref moves meanwhile. A fallback
needs vars.MAIN and its remote-tracking commit; neither available refuses.
BASE_ORIGIN calls a base the default tip only when its SHA equals that local tip; otherwise it names the explicit revision, without guessing which sibling branch owns it. Either is
rendered first with every NAME above but PROJECT and the legs', and its result is the value. Neither
existing, or the path absent at both revisions, refuses.

IN ORDER, every read before any write:
  1. THE READS. The anchor gate (the lease and the halt, ``launch``'s ``anchor_gate``), so no
     worktree is made under another coordinator's wave. ``--base`` resolved to a full SHA in the
     checkout. The rival PRs. The worktree path, the branch in ``git worktree list``, the local
     branch and origin's branch: any one existing refuses. A prep manifest for the task refuses
     (THE RECOVERY BOUNDARY), and so does any file this prep would write that exists already (a
     payload, the assign base, the brief): the names are built from the task id and the legs'
     suffixes, and a CLI task's files must still be its own at its launch. The registry holding any of the task's standing ids, and the board
     holding the task's row, refuse. Every template part read and rendered, in memory, with the
     purposes: an unrendered placeholder refuses here, before anything is made.
  2. THE WRITES: the manifest (the identities about to be made), ``git worktree add -b``, the
     scratch ``runs/`` directory, the standing reservations by ``execution run`` (the agent host's
     first, ``<wave>-<task>-<agent_host>-iterate`` on the worktree; then each leg's
     ``<wave>-<task>-<box>-iterate`` on its far-side worktree, each with its own execution host),
     the brief (``briefs/brief-<task>.md``) and the assign base (``reserve/<task>-base.json``,
     ``execution assign``'s base: wave, worker, transport, agent_host, repository, the task's branch
     and optional measurement inputs from --input (assign.py's THE MEASUREMENT'S OWNER),
     and issue for an issue task; a --source task's records and base name no issue), then the
     board row with ``state=pending`` (``tier=`` with --tier; and, with a --mode, ``plan_dir=$ISSUE_WAVE_STATE/plans/<wave>-<N>``,
     ``<wave>-<task>`` for a --source task, so two tasks of one source never share one; ``<wave>-<N>-<stage>`` with --stage). Each step's exit is read, never piped away, and recorded in
     the manifest once it is confirmed.
  3. ``WAVE PREP <task>: ready ...`` on stdout, exit 0.

What prep does NOT do: spawn the worker, run the launch gate (``gate --wait``, right before the
spawn, since a pass is a point in time), name an ``agent`` or mark the row launched (the spawn's
identity is the runtime's), or run the provider preflight (``preflight <box> --native-claude`` or
``--native-codex``, once per box per wave: a prerequisite, not a step).

THE RIVAL PR read, a preliminary check and not the coordinator's whole search: ``gh pr list --state
open --limit 100`` in the repository, ``--head <branch>`` for every task and ``--search <N>`` beside
it for an issue task (a number search misses a PR whose head is the branch and whose text names no
number). An issue task also reads GitHub's issue-side closing connection so a manually linked
PR can be found without a text hit. Rivals are open PRs in the target repository on the task's
head branch, linked as closing the issue, or carrying a closing directive in their title or body
in the forms read by closekw.py's ``closing_refs``. Bare closing references belong to the PR's
repository. Other title/body hits of the number token (the ``rival_token`` pattern) get a NOTE.
The text scan is bounded by closekw.py's line, sentence, URL and indentation rules. Comments,
commit messages, closed PRs, PRs in other repositories and topic-only matches are outside this
check. A full page of 100 hits on any read refuses. ``--allow-rival <pr>`` exempts that PR.

THE BOARD read: a row is found only on a board that reads. A board that does not answer is unknown
(exit 4). A board the store refuses to show is taken as no row only when the refusal is the
store's own exit for a wave with no board yet (``boardstore.NO_BOARD_EXIT``, never its text;
``board set --create`` then starts it); any other refusal (a malformed board) refuses, before
anything is made. The far-side leg worktree is not read (no ssh): ``execution leg``
makes it on first use.

THE RECOVERY BOUNDARY. Prep is not resumable, and never deletes or concludes anything. A refusal
in the reads makes nothing. A failure in the writes prints ``WAVE PREP FAILED <task> at <step>:
<why>`` (``WAVE PREP UNKNOWN`` when the anchor, git's remote or gh did not answer), then one
``WAVE PREP MADE <task>: <what>`` line per step the manifest records as done, and the manifest's path,
and exits 1 (4). A second prep of the task refuses on that manifest. A CLI task's prep, ready or
part-way, that nothing has launched is taken back by ``wave unprep`` (waveunprep.py), after which
the task is prepared again under its own id; for a native task, and for what that verb refuses,
what to keep, conclude or remove is the coordinator's call, made from those lines.

THE TASK LOCK (``task_lock``): prep holds ``<wave dir>/prep/<task>.lock`` from its first read to its
last write, as ``wave launch`` and ``wave unprep`` hold it, so no two of them run on one task at
once; a held lock refuses, nothing made.

Exit: 0 ready; 1 refused or failed; 2 usage; 4 unknown.
"""

import contextlib
import fcntl
import json
import os
import re
import shlex
import string
import unicodedata
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Any, cast

from ludics import cli, proc
from ludics.fleetworker.board import place_key, placements_field, row_placements
from ludics.fleetworker.boardstore import NO_BOARD_EXIT, legacy_farside
from ludics.fleetworker.briefparts import COMMON, OWN as OWN, PLAN_GATE, PLANNING, SHARED as SHARED, SHIPPED_VARS as SHIPPED_VARS
from ludics.fleetworker.config import SHORT_BOUND, Config, in_roster
from ludics.fleetworker.execution import BATCH_SLOT_WAIT, gh_timeout, listing, records_of
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import anchor_gate, mutation_failure_status, triage_gate
from ludics.fleetworker.registry import inputs_problem
from ludics.fleetworker.takeover import board_status, row_of
from ludics.fleetworker.transport import fleet_name, run
from ludics.fleetworker.wave import ISSUE_NUMBER_SPLIT, LEGACY_SPLIT_KINDS, TASK, USAGE, Leg, Profile, Wave, load_wave, parse_wave, unknown_keys
from ludics.fleetworker.wavebrief import PLACEHOLDER, Part, render, write_atomically
from ludics.prreview.checkpoint import ACCEPTANCES
from ludics.prreview.closekw import closing_refs
from ludics.prreview.core import shell_quote
from ludics.prreview.evidence import names_problem
from ludics.prreview.jqsem import path as json_path
from ludics.worktreeadd import worktree_add, worktree_list

MODES = ("none", "paired", "paired+critique")
# THE TIER: the site's profile for each difficulty tier (issue-wave/SKILL.md, Launch).
TIER_PROFILES = {"D1": "light", "D1/D2": "light", "D2": "strong", "D2/D3": "strong", "D3": "strong"}
TIERS = tuple(TIER_PROFILES)
STAGE = re.compile(r"[a-z0-9]+")  # THE STAGE (the header)
ISSUE_TASK = re.compile(r"t([0-9]+)")
SHA40 = re.compile(r"[0-9a-f]{40}")
PR_PAGE = 100
# THE PARTS: the shipped reference template, four directories above this module (lib/ludics/fleetworker/).
TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
                         "issue-wave", "templates")
PAIRED = ("native-claude", "native-gemini", "cli-claude", "cli-codex", "cli-gemini")  # the kinds the shipped PLANNING parts are for (THE PARTS)
CONFIG_CHANGED = 3  # THE DRIVER'S CONFIG: prep's exit when the file differs from the driver's --driver-config
CONFIG_CHANGED_LINE = "the wave file changed under the driver: "
READY = "ready"  # the manifest's last step: every write of prep landed (wave launch starts nothing without it)


def stem_of(task: str, issue: str, stage: str) -> str:
    """THE STAGE (the header): what a task's worker is named by; ``issue`` is "" for a --source task."""
    return f"{issue or task}{'-' + stage if stage else ''}"


@dataclass
class Prep:
    wave: Wave
    task: str
    number: str
    issue_ref: str  # "" for a --source task
    source_ref: str  # "" for an issue task
    base: str
    mode: str
    legs: list[Leg]
    allow_rival: set[str]
    state: str  # ISSUE_WAVE_STATE, as the config reads it: the plans directory's parent
    profile: str = ""  # --profile: one of the wave file's profiles; "" for the wave's own transport and kind
    host: str = ""  # --host: the worker's agent host; "" for the wave's
    tier: str = ""  # --tier (THE TIER); "" when prep was given none
    acceptance: str = ""  # --acceptance (THE ACCEPTANCE); "" when prep was given none
    worker: str = ""
    branch: str = ""
    worktree: str = ""
    scratch: str = ""
    transport: str = ""
    kind: str = ""
    model: str = ""
    effort: str = ""
    host_checkout: str = ""  # the repository's clone on the host
    base_origin: str = ""
    default_tip: str | None = None
    done: list[str] = field(default_factory=lambda: [])
    task_section: str = ""  # The rendered task part of the brief, saved for the review checkpoint.
    reassignment_reason: str = ""
    triage: str = ""  # --triage (THE TRIAGE OWNER); "" for every other task
    triage_extra: list[str] = field(default_factory=lambda: [])  # --triage-boxes, as named
    triage_halt: str = ""  # the halt's generation the triage gate read; "" until then
    inputs: list[str] = field(default_factory=lambda: [])
    stage: str = ""  # --stage (THE STAGE); "" for an unstaged task
    evidence: list[str] = field(default_factory=lambda: [])  # --evidence (THE EVIDENCE)
    plan_gate: bool = False  # --plan-gate (THE PLAN GATE)

    def __post_init__(self) -> None:
        chosen = self.wave.profiles[self.profile] if self.profile else Profile(self.wave.transport, self.wave.kind)
        self.transport, self.kind, self.model, self.effort = chosen.transport, chosen.kind, chosen.model, chosen.effort
        self.host = self.host or self.wave.agent_host
        place = self.wave.hosts[self.host] if self.remote else None
        self.host_checkout = place.checkout if place else self.wave.checkout
        self.worker = f"{self.wave.worker_prefix}-{self.stem}"
        self.branch = f"{self.kind}/{self.worker}"
        self.worktree = f"{self.host_checkout}-worktrees/{self.worker}"
        self.scratch = (os.path.join(place.scratch, self.wave.wave, self.task) if place
                        else os.path.join(self.wave.directory, "scratch", self.task))

    @property
    def stem(self) -> str:
        """THE STAGE (the header): the name the worker and the plan directory are built from."""
        assert not (self.stage and self.source_ref), "a --source task takes no stage"
        return stem_of(self.task, self.number if self.issue_ref else "", self.stage)

    @property
    def cli(self) -> bool:
        return self.transport == "cli"

    @property
    def remote(self) -> bool:
        """The worker's host is another box than the wave's agent host (the coordinator's)."""
        return self.host != self.wave.agent_host

    @property
    def boxes(self) -> list[str]:
        """The boxes the task has a standing reservation on: its host, then each leg's."""
        return [self.host, *(leg.box for leg in self.legs)]

    @property
    def triage_boxes(self) -> list[str]:
        """THE TRIAGE OWNER's box set: the standing boxes and the named ones, sorted."""
        return sorted({*self.boxes, *self.triage_extra})

    def triage_fields(self) -> dict[str, Any]:
        """THE TRIAGE OWNER's three facts as a payload's: empty for every other task."""
        return ({"triage_reason": self.triage, "triage_boxes": self.triage_boxes, "triage_halt": self.triage_halt}
                if self.triage else {})

    def standing_id(self, box: str) -> str:
        return f"{self.wave.wave}-{self.task}-{box}-iterate"

    def leg_worktree(self, leg: Leg) -> str:
        return f"{leg.checkout}-worktrees/{self.worker}-{leg.suffix}"

    def path(self, *parts: str) -> str:
        return os.path.join(self.wave.directory, *parts)

    @property
    def manifest(self) -> str:
        return self.path("prep", f"{self.task}.json")

    @property
    def reassignment(self) -> dict[str, str]:
        profile = Profile(self.transport, self.kind, self.model, self.effort)
        return reassignment_of(self.wave.wave, self.reassignment_reason, self.issue_ref, self.source_ref, profile, self.host)


@dataclass(frozen=True)
class Rivalry:
    """What the rival-PR read needs of a task: prep's own (``rivalry_of``), or for ``wave launch`` the
    one its manifest recorded."""
    task: str
    verb: str  # how a refusal names its caller: WAVE PREP, WAVE LAUNCH
    repository: str
    branch: str
    number: str
    issue_ref: str  # "" for a --source task
    allow_rival: frozenset[str]


def rivalry_of(prep: Prep) -> Rivalry:
    return Rivalry(prep.task, "WAVE PREP", prep.wave.repository, prep.branch, prep.number, prep.issue_ref, frozenset(prep.allow_rival))


class Stop(Exception):
    """A refusal or failure: its exit status and its line."""

    def __init__(self, rc: int, line: str) -> None:
        super().__init__(line)
        self.rc = rc
        self.line = line


@contextlib.contextmanager
def task_lock(directory: str, task: str, verb: str) -> Generator[None]:
    """THE TASK LOCK: ``wave prep``, ``wave launch`` and ``wave unprep`` of one task hold an exclusive
    ``flock`` on ``<wave dir>/prep/<task>.lock``, taken without waiting, so none of them runs while
    another of the task's does. A held lock is ``<verb> REFUSED`` (Stop, exit 1), nothing done. It is
    not the driver's ``logs/drive.lock``: the driver takes none, its subprocesses take this one."""
    path = os.path.join(directory, "prep", f"{task}.lock")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        handle = open(path, "a", encoding="utf-8")
    except OSError as exc:
        raise Stop(1, f"{verb} REFUSED {task}: cannot open the task lock {shlex.quote(path)} ({exc.strerror}); nothing done") from None
    with handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Stop(1, f"{verb} REFUSED {task}: another wave prep, launch or unprep of the task holds"
                          f" {shlex.quote(path)}; nothing done") from None
        yield


REASSIGNMENT_REASON_PROBLEM = "needs a nonblank single line of printable text"


def canonical(path: str) -> bool:
    """THE STAGE (the header): a path spelled the one way the placement comparison reads."""
    return os.path.normpath(path) == path and not path.startswith("//") and unicodedata.normalize("NFC", path) == path


def stage_problem(wave: Wave, stage: str, source: bool) -> str:
    """THE STAGE (the header): why ``stage`` cannot name a stage of this wave's tasks, "" when it can."""
    if source:
        return "is for an issue task: a --source task is named by its task id already"
    if not STAGE.fullmatch(stage):
        return f"is lowercase letters and digits ({STAGE.pattern}), not {stage!r}"
    for leg in wave.legs.values():
        if leg.suffix.casefold() == stage or leg.suffix.casefold().startswith(f"{stage}-"):
            return f"{stage!r} would name a worktree another task's leg {leg.suffix!r} names: pick another"
    return ""


def valid_reassignment_reason(reason: str) -> bool:
    return reason.isprintable() and bool(reason.strip())


def parse(args: list[str]) -> tuple[str, str, dict[str, Any]]:
    if len(args) < 2 or args[0].startswith("--") or args[1].startswith("--"):
        die(f"wave prep: name the wave file and the task; usage: {USAGE}")
    opts: dict[str, Any] = {"base": "", "issue": "", "source": "", "mode": "none", "legs": "", "allow_rival": set(),
                            "profile": "", "host": "", "tier": None, "acceptance": None, "reassignment_reason": None,
                            "reassignment_approval": None, "driver_config": None, "triage": None, "triage_boxes": None,
                            "stage": None, "inputs": [], "evidence": [], "plan_gate": False}
    rest = args[2:]
    i = 0
    while i < len(rest):
        word = rest[i]
        if word == "--plan-gate":
            opts["plan_gate"] = True
            i += 1
            continue
        key = {"--base": "base", "--issue": "issue", "--source": "source", "--mode": "mode", "--legs": "legs",
               "--allow-rival": "allow_rival", "--profile": "profile", "--host": "host",
               "--tier": "tier", "--acceptance": "acceptance", "--reassignment-reason": "reassignment_reason",
               "--reassignment-approval": "reassignment_approval", "--driver-config": "driver_config",
               "--triage": "triage", "--triage-boxes": "triage_boxes", "--stage": "stage", "--input": "inputs",
               "--evidence": "evidence"}.get(word)
        if key is None or i + 1 >= len(rest):
            die(f"wave prep: {'unknown option ' + word if key is None else word + ' needs a value'}; usage: {USAGE}")
        if key in ("inputs", "evidence"):
            opts[key].append(rest[i + 1])
        elif key == "allow_rival":
            opts[key].add(rest[i + 1].lstrip("#"))
        else:
            opts[key] = rest[i + 1]
        i += 2
    return args[0], args[1], opts


def resolve_subject(wave: Wave, task: str, issue: str, source: str) -> tuple[str, str, str]:
    """What a task is about, as ``(number, issue_ref, source_ref)``: the issue of a ``t<N>`` task or of
    ``--issue``, or the issue a ``--source`` task came from; one ref is empty. ``wave review`` reads a
    task the same way."""
    if issue and source:
        raise ValueError("--issue and --source exclude each other")
    for given in (issue, source):
        if given and not given.isdigit():
            raise ValueError(f"an issue number is digits, not {given!r}")
    issue_task = ISSUE_TASK.fullmatch(task)
    if source:
        return source, "", f"{wave.issue_repository}#{source}"
    if issue or issue_task:
        number = issue or (issue_task.group(1) if issue_task else "")
        return number, f"{wave.issue_repository}#{number}", ""
    raise ValueError(f"task {task} is no t<N>: name its issue with --issue <N>, or with --source <N> the issue a no-issue task came from")


def subject(wave: Wave, task: str, issue: str, source: str, verb: str) -> tuple[str, str, str]:
    try:
        return resolve_subject(wave, task, issue, source)
    except ValueError as exc:
        die(f"wave {verb}: {exc}")


def reassignment_of(wave: str, reason: str, issue_ref: str, source_ref: str, profile: Profile, host: str) -> dict[str, str]:
    return {"wave": wave, "reason": reason, "issue": issue_ref, "source": source_ref, "host": host, "transport": profile.transport,
            "kind": profile.kind, "model": profile.model, "effort": profile.effort}


PROFILE_KEYS = ("transport", "kind", "model", "effort")
# ``reassignment_of``'s keys. An approval with any other is refused, by its name: it may be a condition
# its writer set, and a reader that ignored it would act against that. Spelled out apart from
# PROFILE_KEYS: a config key added there is no approval field.
REASSIGNMENT_KEYS = ("wave", "reason", "issue", "source", "host", "transport", "kind", "model", "effort")


def launch_config(wave: Wave, profile: str) -> dict[str, str | None]:
    """THE DRIVER'S CONFIG (the header): the compared keys, None for a profile or var the file lacks."""
    chosen = wave.profiles.get(profile)
    return {"wave": wave.wave, "repository": wave.repository, "issue_repository": wave.issue_repository, "checkout": wave.checkout,
            "agent_host": wave.agent_host, "vars.MAIN": wave.vars.get("MAIN"), "hosts": " ".join(sorted(wave.hosts)),
            **{f"profiles.{profile}.{key}": getattr(chosen, key) if chosen else None for key in PROFILE_KEYS}}


def config_drift(held: dict[str, str | None], found: dict[str, str | None]) -> str:
    """Each key of ``held`` whose value differs, the driver's value then the file's; "" when they agree
    (THE DRIVER'S CONFIG, the header: a key of ``found`` alone is no difference)."""
    def shown(value: str | None) -> str:
        return "absent" if value is None else json.dumps(value)

    return "; ".join(f"{key} is {shown(held[key])} in the driver's config and {shown(found.get(key))} in the file"
                     for key in held if held[key] != found.get(key))


def parse_driver_config(raw: str) -> dict[str, str | None]:
    try:
        held: Any = json.loads(raw)
    except ValueError:
        held = None
    if isinstance(held, dict) and all(isinstance(key, str) and (value is None or isinstance(value, str))
                                      for key, value in cast(dict[object, object], held).items()):
        return cast(dict[str, str | None], held)
    die("wave: --driver-config needs the driver's launch_config object")


def parse_reassignment(raw: str) -> dict[str, str]:
    try:
        approval: Any = json.loads(raw)
    except ValueError:
        approval = None
    unknown = ""
    if isinstance(approval, dict):
        fields = cast(dict[object, object], approval)
        reason = fields.get("reason")
        unknown = unknown_keys(fields, REASSIGNMENT_KEYS)
        if (set(fields) == set(REASSIGNMENT_KEYS)
                and all(isinstance(value, str) for value in fields.values())
                and isinstance(reason, str) and valid_reassignment_reason(reason)):
            return cast(dict[str, str], fields)
    die("wave: --reassignment-approval needs the saved reassignment object from prep"
        + (f"; this one has unknown key(s) {unknown}" if unknown else ""))


def board_model(model: str, effort: str) -> str:
    return f"{model}/{effort}" if model and effort else model


def reassignment_row(approval: dict[str, str]) -> dict[str, str]:
    return {"issue": approval["issue"], "source": approval["source"], "agent_host": approval["host"],
            "transport": approval["transport"], "kind": approval["kind"],
            "model": board_model(approval["model"], approval["effort"]), "reassignment_reason": approval["reason"]}


def unreadable_wave(exc: Exception) -> str:
    """THE DRIVER'S CONFIG's difference for a file that no longer parses: the driver's and prep's one text."""
    return f"the wave file cannot be read as a wave file ({str(exc)[:200]})"


def build(cfg: Config, path: str, task: str, opts: dict[str, Any]) -> Prep:
    held = parse_driver_config(opts["driver_config"]) if opts["driver_config"] is not None else None
    if held is None:
        wave = load_wave(path, "prep")
    else:
        try:  # THE DRIVER'S CONFIG (the header): a file broken since the driver read it is that refusal, not a usage exit
            with open(path, encoding="utf-8") as f:
                wave = parse_wave(os.path.abspath(path), json.load(f))
        except (OSError, ValueError) as exc:
            raise Stop(CONFIG_CHANGED, f"WAVE PREP REFUSED {shlex.quote(task)}: {CONFIG_CHANGED_LINE}{unreadable_wave(exc)};"
                                       " nothing made") from None
    if not TASK.fullmatch(task):
        die(f"wave prep: task {task!r} does not match {TASK.pattern}")
    if held is not None:
        # THE DRIVER'S CONFIG (the header): compared before any other read of the file's values.
        drift = config_drift(held, launch_config(wave, opts["profile"]))
        if drift:
            raise Stop(CONFIG_CHANGED, f"WAVE PREP REFUSED {shlex.quote(task)}: {CONFIG_CHANGED_LINE}{drift}; nothing made")
    if opts["mode"] not in MODES:
        die(f"wave prep: --mode is one of {', '.join(MODES)}, not {opts['mode']!r}")
    if opts["tier"] is not None and opts["tier"] not in TIERS:
        die(f"wave prep: --tier is one of {', '.join(TIERS)}, not {opts['tier']!r}")
    if opts["acceptance"] is not None and opts["acceptance"] not in ACCEPTANCES:
        die(f"wave prep: --acceptance is one of {', '.join(ACCEPTANCES)}, not {opts['acceptance']!r}")
    reason = opts["reassignment_reason"]
    if reason is not None and not valid_reassignment_reason(reason):
        die(f"wave prep: --reassignment-reason {REASSIGNMENT_REASON_PROBLEM}")
    approval = None
    if opts["reassignment_approval"] is not None:
        if reason is not None:
            die("wave prep: --reassignment-reason and --reassignment-approval exclude each other")
        approval = parse_reassignment(opts["reassignment_approval"])
        reason = approval["reason"]
    triage, named = opts["triage"], opts["triage_boxes"]
    if triage is not None and not valid_reassignment_reason(triage):
        die("wave prep: --triage needs a nonblank single line of printable text (the triage reason)")
    if named is not None and triage is None:
        die("wave prep: --triage-boxes is only for a --triage task")
    if opts["plan_gate"] and triage is not None:
        die("wave prep: --plan-gate and --triage exclude each other: a triage owner acts now, on a red base its record admits")
    extra = [box for box in named.split(",")] if named is not None else []
    for box in extra:
        if not in_roster(cfg, box):
            die(f"wave prep: --triage-boxes names {box!r}, which is not a FLEET_BOXES entry")
    if len(set(extra)) != len(extra):
        die("wave prep: --triage-boxes names a box twice")
    if opts["inputs"] and (problem := inputs_problem(opts["inputs"])):
        die(f"wave prep: {problem}")
    if opts["evidence"] and (problem := names_problem(opts["evidence"])):
        die(f"wave prep: {problem}")
    if opts["stage"] is not None:
        problem = stage_problem(wave, opts["stage"], bool(opts["source"]))
        if problem:
            die(f"wave prep: --stage {problem}")
    if not opts["base"]:
        die("wave prep: --base <rev> is required (the verified base the worktree starts from)")
    number, issue_ref, source_ref = subject(wave, task, opts["issue"], opts["source"], "prep")
    profile, host = opts["profile"], opts["host"]
    if profile and profile not in wave.profiles:
        die(f"wave prep: --profile names {profile!r}, which the wave file's profiles do not (it has: {', '.join(wave.profiles) or 'none'})")
    transport = wave.profiles[profile].transport if profile else wave.transport
    if host and host != wave.agent_host:
        if transport != "cli":
            die(f"wave prep: --host {host} needs a cli transport: a {transport} worker runs on the agent host, {wave.agent_host}")
        if host not in wave.hosts:
            die(f"wave prep: --host names {host!r}, which the wave file's hosts do not (it has: {', '.join(wave.hosts) or 'none'})")
    legs: list[Leg] = []
    for box in [b for b in opts["legs"].split(",") if b] if opts["legs"] else []:
        if box not in wave.legs:
            die(f"wave prep: --legs names {box!r}, which the wave file's legs do not (it has: {', '.join(wave.legs) or 'none'})")
        if box == (host or wave.agent_host) or any(leg.box == box for leg in legs):
            die(f"wave prep: --legs names {box} twice, or the worker's own host")
        legs.append(wave.legs[box])
    prep = Prep(wave, task, number, issue_ref, source_ref, opts["base"], opts["mode"], legs, opts["allow_rival"],
                cfg.path(cfg.state), profile, host, opts["tier"] or "", opts["acceptance"] or "", reassignment_reason=reason or "",
                triage=triage or "", triage_extra=extra, stage=opts["stage"] or "", inputs=opts["inputs"], evidence=opts["evidence"],
                plan_gate=opts["plan_gate"])
    if prep.acceptance == "measurement" and prep.wave.review_for(prep.kind) is None:
        die(f"wave prep: --acceptance measurement needs a configured reviewer for worker kind {prep.kind!r} in {path}")
    if prep.evidence and prep.wave.review_for(prep.kind) is None:
        die(f"wave prep: --evidence needs a configured reviewer for worker kind {prep.kind!r} in {path}: its checkpoint declares it on the PR")
    if approval is not None and approval != prep.reassignment:
        raise Stop(1, f"WAVE PREP REFUSED {shlex.quote(task)}: the resolved inputs differ from the stored reassignment approval")
    return prep


def note_issue_number_split(prep: Prep) -> None:
    if prep.wave.split != ISSUE_NUMBER_SPLIT or prep.reassignment_reason or not prep.number.isdecimal():
        return
    parity = "odd" if int(prep.number[-1]) % 2 else "even"
    name = prep.wave.split_arms.get(parity, "")
    other = prep.wave.split_arms.get("even" if parity == "odd" else "odd", "")
    arm = prep.wave.profiles[name] if name else Profile("", LEGACY_SPLIT_KINDS[parity])
    named = ((prep.model, arm.model), (prep.effort, arm.effort))
    if (prep.profile and prep.profile == other) or prep.kind != arm.kind or any(mine and its and mine != its for mine, its in named):
        chosen = f"profile {shlex.quote(prep.profile)} ({prep.kind})" if prep.profile else f"the wave default ({prep.kind})"
        assigned = f"profile {shlex.quote(name)} ({arm.kind})" if name else f"a {arm.kind} worker"
        cli.note(f"WAVE PREP NOTE {shlex.quote(prep.task)}",
                 f"{shlex.quote(prep.issue_ref or prep.source_ref)} is {parity}: the split assigns {assigned}. Prep used {chosen}.")
    if not name:
        return
    sides = [(f"the arm's profile {shlex.quote(name)}", arm.kind, arm.model, arm.effort)]
    if prep.profile != name:
        worker = f"the worker's profile {shlex.quote(prep.profile)}" if prep.profile else "the wave default"
        sides.append((worker, prep.kind, prep.model, prep.effort))
    unnamed = {"model": [who for who, _, model, _ in sides if not model],
               "effort": [who for who, kind, _, effort in sides if kind != "gemini" and not effort]}
    said = [f"no {what} is named by {' or '.join(who)}" for what, who in unnamed.items() if who]
    if said:
        cli.note(f"WAVE PREP NOTE {shlex.quote(prep.task)}",
                 f"{' and '.join(said)}: wave ab will not count this row in the split's declared arm.")


def note_tier_profile(prep: Prep) -> None:
    profiles = prep.wave.profiles
    if not prep.tier or prep.wave.split or prep.reassignment_reason or not {"light", "strong"} <= profiles.keys():
        return
    name = TIER_PROFILES[prep.tier]
    expected = profiles[name]
    if prep.profile == name:
        return
    if (prep.profile == f"{name}-native" and prep.transport == "subagent"
            and (prep.kind, prep.model, prep.effort) == (expected.kind, expected.model, expected.effort)):
        return
    chosen = f"profile {shlex.quote(prep.profile)}" if prep.profile else "the wave default (no --profile)"
    cli.note(f"WAVE PREP NOTE {shlex.quote(prep.task)}",
             f"tier {shlex.quote(prep.tier)} calls for profile {name}. Prep used {chosen}.")


def note_worker_critic(prep: Prep) -> None:
    if prep.mode != "paired+critique" or not prep.model:
        return
    critic = prep.wave.critic_for(prep.kind, prep.profile)
    if critic is not None and prep.model == critic.model:
        cli.note(f"WAVE PREP NOTE {shlex.quote(prep.task)}",
                 f"the worker and its paired+critique critic both use model {shlex.quote(prep.model)}.")


def git(prep: Prep, *args: str, timeout: float | None = None) -> proc.Completed:
    return proc.run_tool("git", ["-C", prep.wave.checkout, *args], timeout=timeout)


# --- the reads ------------------------------------------------------------------------------------

def default_tip(prep: Prep) -> str | None:
    main = prep.wave.vars.get("MAIN")
    if not main:
        return None
    tip = git(prep, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{main}^{{commit}}")
    sha = tip.stdout.strip()
    return sha if tip.rc == 0 and SHA40.fullmatch(sha) else None


def resolve_base(prep: Prep) -> None:
    done = git(prep, "rev-parse", "--verify", "--quiet", f"{prep.base}^{{commit}}")
    sha = done.stdout.strip()
    if done.rc != 0 or not SHA40.fullmatch(sha):
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: --base {prep.base} is no commit in {prep.wave.checkout} (fetch first?)")
    prep.base_origin = f"explicit revision {prep.base} at prep"
    prep.base = sha
    prep.default_tip = default_tip(prep)
    if prep.default_tip == sha:
        prep.base_origin = f"origin/{prep.wave.vars['MAIN']} at prep"


def rival_token(number: str) -> re.Pattern[str]:
    return re.compile(rf"(?:^|[^\w&]|[\w.-]/[\w.-]+)#{number}(?![0-9])")


def read_rival_prs(cfg: Config, prep: Rivalry, args: list[str], selection: str) -> list[dict[str, Any]]:
    done = proc.run_tool("gh", args, timeout=gh_timeout(cfg))
    try:
        prs: Any = json.loads(done.stdout) if done.rc == 0 else None
    except ValueError:
        prs = None
    if not isinstance(prs, list) or not all(isinstance(p, dict) and type(cast(dict[str, Any], p).get("number")) is int
                                            for p in cast(list[Any], prs)):
        raise Stop(4, f"{prep.verb} UNKNOWN {prep.task}: the open PRs of {prep.repository} could not be read"
                      f" ({selection}: gh exit {done.rc}: {done.stderr.strip()[-200:]}); nothing made")
    listed = cast(list[dict[str, Any]], prs)
    if len(listed) >= PR_PAGE:
        raise Stop(1, f"{prep.verb} REFUSED {prep.task}: {len(listed)} open PRs match {selection}, a full page;"
                      " read them by hand")
    return listed


def open_prs(cfg: Config, prep: Rivalry, select: list[str]) -> list[dict[str, Any]]:
    return read_rival_prs(cfg, prep,
                         ["pr", "list", "--repo", prep.repository, "--state", "open", *select, "--limit",
                          str(PR_PAGE), "--json", "number,title,body,headRefName"], shlex.join(select))


def linked_prs(cfg: Config, prep: Rivalry, issue_repo: str) -> list[dict[str, Any]]:
    # The inverse of closingIssuesReferences supplies PRs the number search cannot discover.
    owner, name = issue_repo.split("/", 1)
    query = ("query($owner: String!, $name: String!, $number: Int!, $limit: Int!) {"
             " repository(owner: $owner, name: $name) { issue(number: $number) {"
             " closedByPullRequestsReferences(first: $limit, includeClosedPrs: false) {"
             " nodes { number title state repository { nameWithOwner } } } } } }")
    prs = read_rival_prs(cfg, prep,
                        ["api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}",
                         "-F", f"number={prep.number}", "-F", f"limit={PR_PAGE}",
                         "--jq", ".data.repository.issue.closedByPullRequestsReferences.nodes"],
                        f"closing links for {shlex.quote(prep.issue_ref)}")
    repo = prep.repository.casefold()
    linked: list[dict[str, Any]] = []
    for pr in prs:
        # GitHub can return MERGED rows even with includeClosedPrs: false.
        state = pr.get("state")
        if state in ("CLOSED", "MERGED"):
            continue
        if state != "OPEN":
            raise Stop(4, f"{prep.verb} UNKNOWN {prep.task}: a closing link for {shlex.quote(prep.issue_ref)}"
                          " lacks its PR state; nothing made")
        link_repo = json_path(pr, "repository", "nameWithOwner")
        if not isinstance(link_repo, str) or not link_repo:
            raise Stop(4, f"{prep.verb} UNKNOWN {prep.task}: a closing link for {shlex.quote(prep.issue_ref)}"
                          " lacks its PR repository; nothing made")
        if link_repo.casefold() == repo:
            linked.append(pr)
    return linked


def check_rivals(cfg: Config, prep: Rivalry) -> None:
    # The head read always, since a search for the number does not find a PR whose head is the
    # branch and whose text names no number; an issue task's number search beside it.
    listed = open_prs(cfg, prep, ["--head", prep.branch])
    linked: list[dict[str, Any]] = []
    wanted = ""
    if prep.issue_ref:
        issue_repo = prep.issue_ref.rpartition("#")[0]
        wanted = f"#{prep.number}" if issue_repo.casefold() == prep.repository.casefold() else prep.issue_ref.casefold()
        listed += open_prs(cfg, prep, ["--search", prep.number])
        linked = linked_prs(cfg, prep, issue_repo)
    token = rival_token(prep.number)
    linked_numbers = {p["number"] for p in linked}
    seen = set(prep.allow_rival)
    rivals: list[str] = []
    for pr in [*listed, *linked]:
        number = str(pr["number"])
        if number in seen:
            continue
        seen.add(number)
        title = str(pr.get("title") or "")
        body = str(pr.get("body") or "")
        if (pr["number"] in linked_numbers or pr.get("headRefName") == prep.branch
                or (prep.issue_ref and any(ref.casefold() == wanted
                                           for text in (title, body) for ref in closing_refs(text, prep.repository)))):
            rivals.append(f"#{number} {shell_quote(title[:80])}")
        elif prep.issue_ref and token.search(f"{title}\n{body}"):
            cli.say(f"{prep.verb} NOTE {prep.task}: open PR #{number} mentions issue number #{prep.number}")
    if rivals:
        raise Stop(1, f"{prep.verb} REFUSED {prep.task}: open rival PR(s) {'; '.join(rivals)} -- adopt one instead of"
                      " a competitor, or pass --allow-rival <pr> for one that is no rival")


def check_fresh(prep: Prep) -> None:
    if not prep.remote:  # a remote host's worktree and local branch are its launch's to refuse, on the box
        if os.path.lexists(prep.worktree):
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the worktree path {prep.worktree} exists")
        listed = worktree_list(prep.wave.checkout, "--porcelain")
        if listed.rc != 0:
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: git worktree list failed in {prep.wave.checkout}: {listed.stderr.strip()}")
        if f"branch refs/heads/{prep.branch}" in listed.stdout.split("\n"):
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: branch {prep.branch} is checked out in another worktree")
        if git(prep, "show-ref", "--verify", "--quiet", f"refs/heads/{prep.branch}").rc == 0:
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: branch {prep.branch} exists in {prep.wave.checkout}")
    remote = git(prep, "ls-remote", "--heads", "origin", f"refs/heads/{prep.branch}", timeout=60)
    if remote.rc != 0:
        raise Stop(4, f"WAVE PREP UNKNOWN {prep.task}: origin's branches could not be read ({remote.stderr.strip()[-200:]}); nothing made")
    if remote.stdout.strip():
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: branch {prep.branch} exists on origin (an earlier attempt pushed it)")
    if os.path.lexists(prep.manifest):
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: a prep manifest {prep.manifest} exists (an earlier prep; its"
                      " WAVE PREP MADE lines say what it made)")
    for path in artifacts(prep):
        if os.path.lexists(path):
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: {path} exists, a file this prep would write: another task's"
                          " (a task id that ends in a leg's suffix or in -base shares the name) or an earlier prep's; nothing made")


def artifacts(prep: Prep) -> list[str]:
    """Every file prep writes under the wave directory besides its manifest: the payloads, the assign
    base and the brief. A CLI task's must last until its launch, so none may be another task's."""
    names = [f"{prep.task}.json", *(f"{prep.task}-{leg.suffix}.json" for leg in prep.legs), f"{prep.task}-base.json"]
    return [*(prep.path("reserve", name) for name in names), prep.path("briefs", f"brief-{prep.task}.md")]


def check_registry(cfg: Config, prep: Prep) -> None:
    listed = listing(cfg)
    records = records_of(listed.out) if listed.rc == 0 else None
    if records is None:
        raise Stop(4, f"WAVE PREP UNKNOWN {prep.task}: the anchor's registry could not be read; nothing made")
    held = {str(r.get("request_id")).lower() for r in records}
    for box in prep.boxes:
        if prep.standing_id(box).lower() in held:
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the registry holds {prep.standing_id(box)} already")


def check_board(cfg: Config, prep: Prep) -> None:
    doc = board_status(cfg, prep.wave.wave)
    if doc == 4:
        raise Stop(4, f"WAVE PREP UNKNOWN {prep.task}: the board of {prep.wave.wave} could not be read; nothing made")
    if isinstance(doc, int) and doc != NO_BOARD_EXIT:
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the board of {prep.wave.wave} could not be read (above), and"
                      " it is not a wave with no board yet; nothing made")
    if isinstance(doc, dict) and row_of(doc, prep.task) is not None:
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the board of {prep.wave.wave} has a row for {prep.task}")
    for what, path in (("checkout", prep.host_checkout), *((f"{leg.box} leg's checkout", leg.checkout) for leg in prep.legs)):
        if not canonical(path):  # THE STAGE (the header): placements compare as spelled, so they are spelled one way
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the {what} {shlex.quote(path)} is not in canonical form"
                          " (os.path.normpath, no leading //, Unicode NFC); spell it so in the wave file; nothing made")

    def place(box: str, path: str) -> tuple[str, str]:
        return place_key(cfg, box, path)  # THE STAGE's one comparison key (board.place_key)

    if isinstance(doc, dict):
        # THE STAGE (the header): another task's worker or worktree is this one's too.
        mine = {place(prep.host, prep.worktree), *(place(leg.box, prep.leg_worktree(leg)) for leg in prep.legs)}
        hosts = {box for box, _ in mine}
        rows: Any = doc.get("tasks")
        for row in cast(list[Any], rows) if isinstance(rows, list) else []:
            fields: Any = cast(dict[str, Any], row).get("fields") if isinstance(row, dict) else None
            if not isinstance(fields, dict):
                continue
            got = cast(dict[str, Any], fields)
            other = shlex.quote(str(cast(dict[str, Any], row).get("task")))
            worker: Any = got.get("worker")
            if isinstance(worker, str) and worker.casefold() == prep.worker.casefold():
                raise Stop(1, f"WAVE PREP REFUSED {prep.task}: worker {prep.worker} is task {other}'s on the board of"
                              f" {prep.wave.wave}, and so would be its branch and plan directory: give this task a --stage"
                              " (wave prep --stage, a queue entry's stage); nothing made")
            if old := legacy_farside(got):
                # boardstore's THE PLACEMENTS: an unconverted row's worktrees cannot be read, so no
                # disjointness can be shown against it.
                raise Stop(1, f"WAVE PREP REFUSED {prep.task}: task {other}'s row on the board of {prep.wave.wave} records its"
                              f" far-side worktrees as farside={shlex.quote(old)}, from before ludics#1558, which no verb"
                              " reads; record them with board set " + shlex.join([prep.wave.wave, str(cast(dict[str, Any], row).get("task"))])
                              + " 'replace_placements=[{\"box\": ..., \"path\": ...}, ...]' from evidence (its worktree=, its prep manifest's"
                              " legs, the registry's checkouts for its worker), then prep again; do not repair a pending CLI row:"
                              " reconcile it after its launch or cancel, from the registry and its assignments; nothing made")
            for box, path in row_placements(row):
                if fleet_name(cfg, box) not in hosts:
                    continue  # another box's placement: read and compared only on its own box
                if place(box, path) in mine:
                    raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the worktree {shlex.quote(path)} on {box} is task {other}'s"
                                  f" on the board of {prep.wave.wave}: give this task another --stage; nothing made")


# --- the render -----------------------------------------------------------------------------------

def values_of(prep: Prep) -> dict[str, str]:
    values = dict(prep.wave.vars)
    values.update({"WAVE": prep.wave.wave, "T": prep.task, "N": prep.number, "REPO": prep.wave.repository,
                   "ISSUE_REPO": prep.wave.issue_repository, "CHECKOUT": prep.host_checkout,
                   "WAVE_DIR": prep.wave.directory, "WT": prep.worktree, "BR": prep.branch, "BASE": prep.base,
                   # Pure rendering callers can supply a Prep without resolving repository refs.
                   "BASE_ORIGIN": prep.base_origin or f"explicit commit {prep.base}", "SCR": prep.scratch, "WORKER": prep.worker,
                   "SCR_PARENT": os.path.dirname(prep.scratch), "HOST": prep.host, "MODE": prep.mode,
                   "ACCEPTANCE": prep.acceptance or "standard",
                   "EVIDENCE": ", ".join(f"`{name}`" for name in prep.evidence) or "none", "SLOT_WAIT": BATCH_SLOT_WAIT,
                   "SHORT_BOUND": str(SHORT_BOUND)})
    if prep.issue_ref:
        values["ISSUE"] = prep.issue_ref
    else:
        values["SOURCE"] = prep.source_ref
    return values


def leg_values(prep: Prep, leg: Leg) -> dict[str, str]:
    return {**values_of(prep), **leg.vars, "LEG": leg.box, "LEG_ID": prep.standing_id(leg.box),
            "LEG_WT": prep.leg_worktree(leg), "LEG_CHECKOUT": leg.checkout}


def shipped_kind(kind: str, cli: bool = False) -> str:
    return f"{'cli' if cli else 'native'}-{kind}"


def shipped_dir(kind: str, cli: bool = False) -> str:
    return os.path.join(TEMPLATES, shipped_kind(kind, cli))


def read_or_none(prep: Prep, path: str) -> Part | None:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return Part(path, f.read())
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: cannot read {path} ({exc.strerror})")


def common_parts(prep: Prep) -> list[Part]:
    """THE COMMON PARTS (the header)."""
    whole = read_or_none(prep, prep.path("common.md"))
    if whole is not None:
        return [whole]
    parts: list[Part] = []
    for name in COMMON:
        if name == "checkpoint.md" and prep.wave.review_for(prep.kind) is None:
            continue
        places = [prep.path("common", name), os.path.join(shipped_dir(prep.kind, prep.cli), name),
                  os.path.join(TEMPLATES, "shared", name)]
        found = next((p for p in (read_or_none(prep, place) for place in places) if p is not None), None)
        if found is None:
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the common part {name} exists nowhere: not {prep.path('common.md')}"
                          f" (the whole of them), nor {', nor '.join(places)}")
        parts.append(found)
    return parts


def part(prep: Prep, *name: str, required: bool = True) -> Part | None:
    """The wave directory's part, else (a PLANNING part) the shipped one, else None or Stop (THE PARTS)."""
    path = prep.path(*name)
    found = read_or_none(prep, path)
    if found is not None:
        return found
    rel = "/".join(name)
    shipped = os.path.join(TEMPLATES, "shared", rel) if rel in PLANNING and shipped_kind(prep.kind, prep.cli) in PAIRED else ""
    found = read_or_none(prep, shipped) if shipped else None
    if found is None and required:
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the template part {path} does not exist"
                      + (f", nor the shipped {shipped}" if shipped else ""))
    return found


def names(parts: list[Part]) -> set[str]:
    return {m.group(1) for p in parts for m in PLACEHOLDER.finditer(p.text)}


def project_value(prep: Prep) -> str:
    """THE PROJECT PART: wave project.md, else project_part at the base, else the default tip."""
    own = read_or_none(prep, prep.path("project.md"))
    if own is None:
        where = prep.wave.project_part
        if not where:
            raise Stop(1, f"WAVE PREP REFUSED {prep.task}: a part names @@PROJECT@@, and neither"
                          f" {prep.path('project.md')} exists nor does the wave file name a project_part")
        revision, source = prep.base, "base"
        shown = git(prep, "show", f"{revision}:{where}")
        if shown.rc != 0:
            main = prep.wave.vars.get("MAIN")
            tip = prep.default_tip
            if tip is None:
                raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the project part {shlex.quote(where)} cannot be read in"
                              f" {shlex.quote(prep.wave.checkout)} at base {prep.base}; fallback needs vars.MAIN"
                              " and its origin remote-tracking commit (fetch first?)")
            revision, source = tip, f"origin/{main} fallback"
            shown = git(prep, "show", f"{revision}:{where}")
            if shown.rc != 0:
                raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the project part {shlex.quote(where)} cannot be read in"
                              f" {shlex.quote(prep.wave.checkout)} at base {prep.base} or {source} {revision}"
                              f" ({shown.stderr.strip()[-200:]})")
        own = Part(f"{os.path.join(prep.wave.checkout, where)} at {revision}", shown.stdout)
        cli.say(f"WAVE PREP {prep.task}: project part {shlex.quote(where)} at {revision} ({source})")
    else:
        cli.say(f"WAVE PREP {prep.task}: project part {shlex.quote(own.name)} (wave override)")
    return rendered(prep, [own], values_of(prep)).rstrip("\n")


def rendered(prep: Prep, parts: list[Part], values: dict[str, str]) -> str:
    if prep.remote:
        for item in parts:
            if "WAVE_DIR" in names([item]):
                raise Stop(1, f"WAVE PREP REFUSED {prep.task}: {shlex.quote(item.name)} names @@WAVE_DIR@@, a path on"
                              f" {shlex.quote(prep.wave.agent_host)}, but this worker runs on {shlex.quote(prep.host)};"
                              " use @@SCR_PARENT@@ for the host-local wave scratch parent; nothing made")
    result = render(parts, values)
    if isinstance(result, list):
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: " + "; ".join(result) + "; nothing made")
    return result


def brief_text(prep: Prep) -> str:
    parts = common_parts(prep)
    task_part = part(prep, "tasks", f"{prep.task}.md")
    assert task_part is not None
    parts.append(task_part)
    if prep.legs:
        item = part(prep, "leg.md")
        assert item is not None
        lines = "".join(rendered(prep, [item], leg_values(prep, leg)) for leg in prep.legs).rstrip("\n")
        legs = part(prep, "legs.md")
        assert legs is not None
        parts.append(Part(legs.name, rendered(prep, [legs], {**values_of(prep), "LEGLINES": lines})))
    if prep.mode != "none":
        planning = part(prep, f"planning-{prep.mode}.md")
        assert planning is not None
        parts.append(planning)
    if prep.plan_gate:  # after the planning part, whose last step it holds back
        gate = part(prep, PLAN_GATE)
        assert gate is not None
        parts.append(gate)
    tail = part(prep, "tail.md", required=False)
    if tail is not None:
        parts.append(tail)
    values = values_of(prep)
    if "PROJECT" in names(parts):
        values["PROJECT"] = project_value(prep)
    brief = rendered(prep, parts, values)
    prep.task_section = rendered(prep, [task_part], values)
    check_task_paths(prep, task_part.name, prep.task_section)
    return brief


# THE TASK PATHS (the header): the label line, what ends its block, a path span, a path.
PATH_LABEL = re.compile(r"[ \t]*(?:[-*][ \t]+)?(?:\*\*)?(?:Main files|Files you own)(?:\*\*)?:")
PATH_BLOCK_END = re.compile(r"[ \t]*(?:$|#|[-*+][ \t]|[0-9]+[.)][ \t])")
BACKTICKS = re.compile(r"`+")
REPO_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?")


def code_spans(text: str) -> Generator[tuple[int, str, int]]:
    """Each code span of ``text`` as CommonMark pairs them, walked left to right: outside a span a
    backslash before ASCII punctuation escapes it (an escaped backtick is text, never an opener); a run of backticks closes at the next run of the same length, inside which a backslash
    is literal; and a run that never closes is text. (its run length, its text, its end). The same
    walk as checkprompts/links.py's ``render_spans``."""
    pos = 0
    while pos < len(text):
        if text[pos] == "\\" and pos + 1 < len(text) and text[pos + 1] in string.punctuation:
            pos += 2
            continue
        opening = BACKTICKS.match(text, pos)
        if opening is None:
            pos += 1
            continue
        pos = opening.end()
        closing = BACKTICKS.search(text, pos)
        while closing is not None and len(closing.group()) != len(opening.group()):
            closing = BACKTICKS.search(text, closing.end())
        if closing is not None:
            yield len(opening.group()), text[opening.end():closing.start()], closing.end()
            pos = closing.end()


def task_paths(text: str) -> list[tuple[int, str]]:
    """Each PATH of THE TASK PATHS in ``text``, with the line number of its label line, in order."""
    lines = text.split("\n")
    found: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        if not PATH_LABEL.match(lines[i]):
            i += 1
            continue
        end = i + 1
        while end < len(lines) and not PATH_BLOCK_END.match(lines[end]) and not PATH_LABEL.match(lines[end]):
            end += 1
        block = "\n".join(lines[i:end])
        for ticks, path, after in code_spans(block):
            if ticks != 1 or block.startswith(" (new)", after) or not REPO_PATH.fullmatch(path):
                continue
            # The trailing slash stays in the query: git answers ``<base>:<dir>/`` only for a tree,
            # so a regular file spelled as a directory is absent.
            if any(segment in (".", "..") for segment in path.rstrip("/").split("/")):
                continue
            found.append((i + 1, path))
        i = end
    return found


def check_task_paths(prep: Prep, name: str, text: str) -> None:
    """THE TASK PATHS: refuse (Stop 1, nothing made) when a path is absent at the base."""
    paths = task_paths(text)
    if not paths:
        return
    asked = "".join(f"{prep.base}:{path}\n" for _, path in paths).encode()
    done = proc.run_tool("git", ["-C", prep.wave.checkout, "cat-file", "--batch-check"], stdin=asked)
    answers = done.stdout.splitlines()
    if done.rc != 0 or len(answers) != len(paths):
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: cannot check the task part's paths at base {prep.base} in"
                      f" {shlex.quote(prep.wave.checkout)} (git cat-file --batch-check: {done.stderr.strip()[-200:]});"
                      " nothing made")
    missing = [f"{shlex.quote(path)} (line {line})" for (line, path), answer in zip(paths, answers)
               if answer.endswith(" missing") or answer.endswith(" ambiguous")]
    if missing:
        raise Stop(1, f"WAVE PREP REFUSED {prep.task}: the task part {shlex.quote(name)} names "
                      + ", ".join(missing) + f" on a Main files:/Files you own: line, absent at base {prep.base};"
                      " correct the path, or write a file the task creates as `<path>` (new); nothing made")


def reservation(prep: Prep, box: str, checkout: str, purpose: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request_id": prep.standing_id(box), "wave": prep.wave.wave, "worker": prep.worker, "transport": prep.transport,
        "purpose": purpose, "agent_host": prep.host, "execution_host": box, "repository": prep.wave.repository,
        "requested_revision": prep.base, "kind": "correctness", "standing": True}
    if checkout:  # a CLI worker's own record names none: launch fills in the worktree it made (A CLI TASK)
        payload["checkout"] = checkout
    if prep.issue_ref:  # a --source task is no issue's work: its records name none (prs --wave reads them)
        payload["issue"] = prep.issue_ref
    return {**payload, **prep.triage_fields()}  # THE TRIAGE OWNER: the reason in the request, the rest beside


def reservations(prep: Prep) -> list[tuple[str, dict[str, Any]]]:
    """(file name, payload): the worker's host's first, then each leg's."""
    own = Part("the wave file's standing_purpose", prep.wave.standing_purpose)
    out = [(f"{prep.task}.json", reservation(prep, prep.host, "" if prep.cli else prep.worktree,
                                             rendered(prep, [own], values_of(prep)).rstrip("\n")))]
    for leg in prep.legs:
        text = Part(f"legs.{leg.box}.purpose", leg.purpose)
        out.append((f"{prep.task}-{leg.suffix}.json", reservation(prep, leg.box, prep.leg_worktree(leg),
                                                                  rendered(prep, [text], leg_values(prep, leg)).rstrip("\n"))))
    return out


# --- the writes -----------------------------------------------------------------------------------

def record(prep: Prep, step: str) -> None:
    prep.done.append(step)
    os.makedirs(os.path.dirname(prep.manifest), exist_ok=True)
    reassignment = {"reassignment": prep.reassignment} if prep.reassignment_reason else {}
    acceptance = {"acceptance": prep.acceptance} if prep.acceptance else {}
    stage = {"stage": prep.stage} if prep.stage else {}
    write_atomically(prep.manifest, json.dumps({
        "task": prep.task, "wave": prep.wave.wave, "worker": prep.worker, "branch": prep.branch, "base": prep.base,
        "worktree": prep.worktree, "standing": [prep.standing_id(b) for b in prep.boxes], "task_section": prep.task_section,
        **({"profile": prep.profile} if prep.profile else {}),
        # THE LAUNCH RECORD: everything ``wave launch`` does for a CLI task, as prepared here. It reads
        # this and re-derives nothing from the wave file, so no later edit of that file can make it
        # launch one thing and reserve or record another (wavelaunch.py). A running driver older than this
        # prep ignores a key it does not know (ludics#2032), so a new one may not change what these mean.
        "launch": {
            "wave": prep.wave.wave, "repository": prep.wave.repository, "main": prep.wave.vars.get("MAIN", ""),
            "transport": prep.transport, "kind": prep.kind, "model": prep.model, "effort": prep.effort,
            "host": prep.host, "remote": prep.remote, "host_checkout": prep.host_checkout, "scratch": prep.scratch,
            "worker": prep.worker, "branch": prep.branch, "base": prep.base, "worktree": prep.worktree,
            "number": prep.number, "issue_ref": prep.issue_ref, "allow_rival": sorted(prep.allow_rival),
            "standing": prep.standing_id(prep.host),
            "legs": [{"box": leg.box, "suffix": leg.suffix, "worktree": prep.leg_worktree(leg), "standing": prep.standing_id(leg.box)}
                     for leg in prep.legs],
            **({"triage": prep.triage, "triage_halt": prep.triage_halt} if prep.triage else {})},
        **({"inputs": prep.inputs} if prep.inputs else {}), **({"evidence": prep.evidence} if prep.evidence else {}),
        **({"plan_gate": True} if prep.plan_gate else {}), **acceptance, **stage, **reassignment, "done": prep.done}, indent=1) + "\n")


def board_fields(prep: Prep, brief: str) -> list[str]:
    hosts = prep.boxes
    fields = [f"issue={prep.issue_ref}" if prep.issue_ref else f"source={prep.source_ref}",
              f"repository={prep.wave.repository}", f"worktree={prep.worktree}", f"branch={prep.branch}",
              f"base={prep.base}", f"transport={prep.transport}", f"kind={prep.kind}",
              f"agent_host={prep.host}", f"exec_hosts={','.join(hosts)}", f"brief={brief}",
              f"brief_host={prep.wave.agent_host}", f"worker={prep.worker}",
              f"standing={' '.join(prep.standing_id(h) for h in hosts)}", "requests=none",
              f"runs={os.path.join(prep.scratch, 'runs')}", "state=pending"]
    if prep.model:
        fields.append(f"model={board_model(prep.model, prep.effort)}")
    if prep.tier:
        fields.append(f"tier={prep.tier}")
    if prep.acceptance:
        fields.append(f"acceptance={prep.acceptance}")
    if prep.reassignment_reason:
        fields.append(f"reassignment_reason={prep.reassignment_reason}")
    if prep.triage:
        fields += [f"triage={prep.triage}", f"triage_boxes={','.join(prep.triage_boxes)}", f"triage_halt={prep.triage_halt}"]
    if prep.mode != "none":
        plan = f"{prep.wave.wave}-{prep.stem}"
        fields += [f"planning={prep.mode}", f"plan_dir={os.path.join(prep.state, 'plans', plan)}"]
    # THE PLACEMENTS ([] for none). A CLI task's legs are proposals until its launch reserves them: they
    # go in held (boardstore's UNCONFIRMED); a native task's were reserved above, before this write.
    legs = [(leg.box, prep.leg_worktree(leg)) for leg in prep.legs]
    fields.append(placements_field(legs, "unconfirmed_placements" if prep.cli and legs else "placements"))
    return fields


def write(cfg: Config, prep: Prep, brief: str, payloads: list[tuple[str, dict[str, Any]]]) -> None:
    def fail(step: str, why: str, rc: int = 1) -> Stop:
        word = "UNKNOWN" if rc == 4 else "FAILED"
        return Stop(rc, f"WAVE PREP {word} {prep.task} at {step}: {why}")

    record(prep, "manifest")
    if not prep.cli:
        added = worktree_add(prep.wave.checkout, prep.worktree, prep.base, new_branch=prep.branch)
        if added.rc != 0:
            raise fail("worktree", f"git worktree add exited {added.rc}: {added.stderr.strip()[-300:]}")
        record(prep, f"worktree {prep.worktree} on branch {prep.branch} at {prep.base}")
    try:
        if not prep.remote:
            os.makedirs(os.path.join(prep.scratch, "runs"), exist_ok=True)
        os.makedirs(prep.path("reserve"), exist_ok=True)
        os.makedirs(prep.path("briefs"), exist_ok=True)
    except OSError as exc:
        raise fail("scratch", f"cannot make the wave's directories ({exc.strerror})")
    if not prep.remote:
        record(prep, f"scratch {os.path.join(prep.scratch, 'runs')}")
    command = cfg.shim_command()
    for name, payload in payloads:
        path = prep.path("reserve", name)
        try:
            write_atomically(path, json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
        except OSError as exc:
            raise fail("reservation", f"cannot write {path} ({exc.strerror})")
        if prep.cli:
            record(prep, f"standing payload {payload['request_id']} for {payload['execution_host']} ({path}), unreserved")
            continue
        rc = run([*command, "execution", "run", path], stdout_to_stderr=True).rc
        if rc != 0:
            raise fail("reservation", f"execution run {path} exited {rc} (above)", mutation_failure_status(rc))
        record(prep, f"standing reservation {payload['request_id']} on {payload['execution_host']} ({path})")
    brief_path = prep.path("briefs", f"brief-{prep.task}.md")
    base_path = prep.path("reserve", f"{prep.task}-base.json")
    base: dict[str, Any] = {
        "wave": prep.wave.wave, "worker": prep.worker, "transport": prep.transport,
        "agent_host": prep.host, "repository": prep.wave.repository,
        # THE MEASUREMENT'S OWNER (assign.py): the one PR a measurement's declared inputs admit.
        "branch": prep.branch}
    if prep.issue_ref:
        base["issue"] = prep.issue_ref
    if prep.inputs:
        base["inputs"] = prep.inputs
    base.update(prep.triage_fields())
    try:
        write_atomically(brief_path, brief)
        write_atomically(base_path, json.dumps(base, separators=(",", ":"), ensure_ascii=False) + "\n")
    except OSError as exc:
        raise fail("brief", f"cannot write the brief or the assign base ({exc.strerror})")
    record(prep, f"brief {brief_path} and assign base {base_path}")
    fields = board_fields(prep, brief_path)
    rc = run([*command, "board", "set", "--create", "--new-row", prep.wave.wave, prep.task, *fields], stdout_to_stderr=True).rc
    if rc != 0:
        raise fail("board", f"board set exited {rc} (above)", mutation_failure_status(rc))
    record(prep, f"board row {prep.wave.wave} {prep.task} (state=pending)")
    record(prep, READY)


def cmd_prep(cfg: Config, args: list[str]) -> int:
    path, task, opts = parse(args)
    try:
        prep = build(cfg, path, task, opts)
        with task_lock(prep.wave.directory, task, "WAVE PREP"):
            return prepared(cfg, prep)
    except Stop as stop:
        cli.say(stop.line)
        return stop.rc


def prepared(cfg: Config, prep: Prep) -> int:
    task = prep.task
    try:
        if prep.triage:  # THE TRIAGE OWNER: the halt's generation in place of its refusal
            gated, prep.triage_halt = triage_gate(cfg, "WAVE PREP", task, repo=prep.wave.repository)
        else:
            gated = anchor_gate(cfg, "WAVE PREP", task, False, repo=prep.wave.repository)
        if gated != 0:
            return gated
        resolve_base(prep)
        check_fresh(prep)
        check_rivals(cfg, rivalry_of(prep))
        check_registry(cfg, prep)
        check_board(cfg, prep)
        brief = brief_text(prep)
        payloads = reservations(prep)
    except Stop as stop:
        cli.say(stop.line)
        return stop.rc
    try:
        write(cfg, prep, brief, payloads)
    except (Stop, OSError) as stop:
        line = stop.line if isinstance(stop, Stop) else f"WAVE PREP FAILED {task}: {stop}"
        cli.say(line)
        for step in prep.done:
            if step not in ("manifest", READY):
                cli.say(f"WAVE PREP MADE {task}: {step}")
        cli.say(f"WAVE PREP MADE {task}: the manifest {prep.manifest}" if prep.done else f"WAVE PREP MADE {task}: nothing")
        return stop.rc if isinstance(stop, Stop) else 1
    note_issue_number_split(prep)
    note_tier_profile(prep)
    note_worker_critic(prep)
    standing = " ".join(prep.standing_id(b) for b in prep.boxes)
    cli.say(f"WAVE PREP {task}: ready: brief {prep.path('briefs', f'brief-{task}.md')} worktree {prep.worktree}"
            f" branch {prep.branch} base {prep.base} standing {standing}"
            + (f" (a CLI worker on {prep.host}, nothing made or reserved yet: wave launch starts it)" if prep.cli else ""))
    return 0

"""``pr-review.sh base [owner/name] [branch] [--wait[=s]] [--interim] [--integration-records f]``

SNAPSHOT (#1154). ``--snapshot`` applies the waiting gate's admission checks in one round,
with no observer claim or polling pause. It requires --wait=0 (the default); a missing tip,
a tip not yet covered, or a pending source cannot fall back to an older green merely because
there is no wait. The ordinary exact-tip, interim and push path filter proofs can still admit it.
No saved gate verdict is consumed, of any SHA, age or writer. An absent run's elapsed grace
is not carried between snapshots; the launch gate uses a positive grace and needs a proof or
a judged tip.

``pr-review.sh base [owner/name] [branch] --last-green <red sha> [--greens <file>|-]``

Is the base branch's CI green? Ported from the shell's ``cmd_base`` and the helpers only it uses
(ludics-lite#403): ``base_red_detail``, ``base_page_judged``, ``base_push_trigger``, the
paths-ignore settle (``range_files``, ``commit_files``, ``commits_ignored``,
``tip_within_paths_ignore``), and the two named sources of a tip no push run judges
(``tip_pr_head_verdict``, ``tip_named_source``). The shell's comments carry the incident history
of every rule here; this file keeps the load-bearing ones, and the shell region they came from
(``cmd_base`` and the helpers above it, in ship-pr/scripts/pr-review.sh at c856bb0, the v2 branch
point) is where to read the rest. The helpers ``base`` shares with ``checks``/``merge`` -- the
workflow-file readers, ``range_files`` and ``commit_files`` (workflows.Reads), the advisory list
(ere.Matcher) and the gate itself (gate.Gate) -- are ported once, there.

WHY ``base`` EXISTS, and why ``--wait``. The other half of ahrefs/ocannl#694: the confusion lands
on whoever branches off a broken master, so the base's own CI is read before work starts, not
only before merging. ``--wait`` is for the other end of a branch's life, the roll-forward
policy's complement: "after a merge, read the base's CI on what you just landed" -- and a plain
``base`` seconds after a merge answers with the PREVIOUS tip's green, because the merge's own run
is queued or not created yet. So ``--wait`` re-reads until nothing non-advisory is mid-flight and
every non-advisory workflow's newest judged run is about the CURRENT tip -- or, with nothing in
flight and NO run for the tip at all, until the workflow's own push path filter says none can be
created for this tip (a docs-only push never gets one), or failing that until a grace expires
(SHIP_PR_BASE_ABSENT_GRACE, all that separates "never coming" from "not yet"). Then it settles
for the verdicts in hand, saying which commit each is about. Two absences it will not settle: a
run that EXISTS for the tip and has not judged it (only that run can answer), and a run in flight
anywhere on the branch (it judges a tree the tip contains). A red at the tip breaks the wait at
once: it is a verdict. The workflows read are the repository's ACTIVE ones (``Base.workflow_list``):
a disabled one (``disabled_manually``, ``disabled_inactivity``, ...) can create no run, so it has
no verdict to wait for and is no newcomer; one whose ``state`` is missing counts as active.
(``--last-green`` still reads every workflow: its question is about runs already made.)
A workflow whose newest run is the tip's own, completed ``cancelled`` (two pushes raced into its
concurrency group), with no judged run of the tip in the rows read and not released by ``--advisory-red``,
gets a note naming the budgeted whole-run re-run of that run, ``rerun tip`` (rerun.py, #1489):
no later run will judge the tip. An older run of that workflow still active at the tip, which a newer
stopped run (``cancelled``, released or not, ``stale``, ``action_required``) would hide, is named on a
line of its own (#1929), which moves no verdict. Any such run may still judge the tip, so the re-run note
says to wait for them all first (#2037), and names the same command.
WHAT IS IN FLIGHT (#2107) is one count, which every settle and the interim read: a workflow is in flight
when its newest run is active, or when a run at the tip newer than the tip's own judged run is, since that
one can still replace the verdict; under another commit's newer run it is named on the same kind of line.
A red at the tip ends a wait all the same. BOUNDARY: a stopped run ``--advisory-red`` released, an active
run older than the tip's judged run, and an active run at ANOTHER commit under a newer run hold nothing:
the last cannot judge the tip, so it does not hold the tip's own green.
A tip whose own newest judged run of a workflow FAILED is red though a newer run at another commit is
that workflow's verdict (a branch reset to an older commit): ``Wait.hidden_tip_red``, over the rows read.

Stdout: the verdict line, then on a green or a red the full SHA of the tip read (``  tip      <sha>``,
what a launch or a GO names), then one line per workflow (and its notes). Exit: 0 green (an interim
green under --interim included); 1 red; 2 usage or configuration; 3 UNKNOWN (a read the verdict
rests on failed); 4 no verdict (nothing ran, nothing judged the tip, or --wait ran out).

THE ACTIVITY LINE (ludics#2032). Under ``--snapshot`` a no verdict also says, for a program, what may
still settle the tip: one line ``  activity <word> <the tip's full sha>``, below the verdict line, the word one
of ``Activity``'s: ``tip`` a run in flight at the tip, ``older`` one at another commit alone, ``source`` a named
source still pending, ``none`` none of these. The first that holds is said, in that order. Legs that all
passed and whose last read did not hold (``recheck``) are no pending source: nothing need be running. It is computed
from the round's counts, so it covers what the report covers: the newest run per workflow, and an older one
at the tip where a line of the report names it, which makes the word ``tip``. Its reader is ``read_activity``,
which takes the last such line (one gate call can print two reports) and reads no other. BOUNDARY: a red, a green and an UNKNOWN carry none,
nor does a read without ``--snapshot``. A ``wave drive`` started before the line reads the report's own words
instead (its RUN STATUS then), so those stay as they are.

CHANGED WORKFLOW FILES (ludics#1951). The push path filter proof for one workflow is refused, by
the file's name and commit, when its range changed that workflow's own file. When it changed
another workflow's, the proof stands only for one of four reasons, a closed list: this round
judged that workflow (``_Round.judged``), the workflow is disabled, no workflow file of that
name stands at the tip, or it NEVER RUNS ON A PUSH (below). Any other may owe the tip a push run that
no line here reports. Its row in GitHub's list, which lags a push and describes the default branch, is
no reason: an edit to an advisory workflow that has ``push`` refuses too. The
next push run of the workflow being proven clears either refusal, and so does a full manual run of it.
A file the range left alone is not asked about.

NEVER RUNS ON A PUSH (ludics#2343). A path filter proof is not held for a workflow of which two facts
hold together: its file at the tip was read whole and declares no ``push`` (``push_trigger``'s
``pushless``), and it has no push run on the branch. The text alone is no reason, since a misread would let
an unjudged push run pass. The run list is a witness only once a first run has had its time: the tip's newest
push run, the one clock of how long the tip has stood, must be older than the grace. Everything else holds, fail
closed: an undated tip, a failed read, a file refused, a changed file GitHub's list lacks; a file not at the
tip has its own rule (NOT ON THE BRANCH).
A workflow with push runs keeps its rules, a retired one's (ludics-lite#401) included, and a push run once
read counts for the rest of the command (``Base.push_rows``), whatever a later page leaves out (ludics-lite#550):
``report`` asks the record once, before any green, and gives no verdict where it has a workflow the round took as
having no push run. A page that leaves a run out is stale, so the next read settles it.
BOUNDARY: a green never rests on "no push run" against an answer of the same command. A run GitHub left out of
every answer cannot be known here, and the file's text is then the only witness; how soon a wait recovers from
such answers is not claimed (it stops there, exit 4); ``--last-green`` is a separate command.
A settled report names each such workflow on a ``pushless`` line, which judges nothing.

NOT ON THE BRANCH (ludics#2418). GitHub lists a workflow for the whole repository once it has run on any branch,
and takes a push run's workflow files from the pushed commit
(https://docs.github.com/en/actions/concepts/workflows-and-actions/workflows). So a workflow with no push run on the
branch and no file at the tip can owe the tip no run: it needs no window for a first one, and holds no dated tip.
The absence is one that was read (``push_trigger``'s ``absent``: the file's read answered 404 and the
directory's listing at the tip leaves it out), of a path under ``WORKFLOW_DIR``: a dynamic workflow (Pages') has
no file on any branch, so its absence says nothing and it holds as before. So do a read that failed and an
undated tip. A report names each absence the command read, once, on an ``off-branch`` line, which judges nothing
and is made of no read of its own. BOUNDARY: "no push run" is the claim above, under the same record: where any
answer of the command showed a push run of it on the branch, ``report`` gives no green and does not name it here.
A run GitHub left out of every answer cannot be known, and is of an older commit: the tip has none.

WHAT A SNAPSHOT WAITS FOR. A snapshot that ends with no verdict for the tip says what holds it (``_Round.held``) in
its note and on a verdict line of its own, first because the launch gate shows the first: the exact workflow
where a proof, a first run window or a pending source gives it, or that the tip moved, else every workflow
contradictory, in flight or unjudged at the tip. The unnamed line follows as it was, since a ``wave drive``
started before THE ACTIVITY LINE matches it whole; it names the tip's own runs in flight already, and is then alone.
BOUNDARY: the name is no part of the verdict; a route that yields none keeps the unnamed line, which still
refuses. A snapshot never settles on elapsed grace: its reads' own time is no wait for a run.

READING A PROOF AGAIN (ludics#2107). A wait keeps a proof, and a refusal that rests on what GitHub
answered about commits, for its whole length: neither can change. A proof that excused a changed file by
its workflow's empty run list (NEVER RUNS ON A PUSH), a stop at the read cap, a read that
failed, and an answer that gives no proof and no reason are asked again the next round. A read that
failed is named where the wait or the snapshot ends without the proof, beside what stopped a manual run
from starting it.

A MANUAL RUN AS THE PROOF'S START. Where the range since the judged push run proves nothing, the
workflow's newest ``workflow_dispatch`` run on the branch that was not stopped may start it: the range from
that run's commit to the tip is proven by the same rules, and a run at the tip itself leaves none to
prove. BOUNDARY, fail closed: no newer manual run is going, nor did an earlier round of this wait read
one; the run concluded ``success`` with every job of it, the whole list read, ``success`` (a skipped
job was not run); and the workflow's file at its commit was read, declares ``workflow_dispatch`` and
nowhere says ``inputs``, so no input narrowed it. A step a job skips on its own ``if`` is not seen. It
starts that proof and does nothing else: a push run's red stands, a workflow no push run on the branch
has judged stays unjudged, a push run at the tip that has not judged it is waited for, and a manual red
is no red here. Without a path filter it is not read.

``--advisory-red <file>`` is the fleet-worker gate's (ludics-lite#651). The repository's
advisory list (``.github/ship-pr-advisory-checks`` on its default branch, read as ``checks`` and
``merge`` read it, the first time a red needs it) names CHECKS, and a workflow's red is a run; so
a workflow whose verdict run is red only in jobs that list names, with every other job of it
passed, is taken out of the verdict -- green for the wait and for the report, on an
``advisory-red`` line of its own -- and each such job is written to the file at a green. Every other
red this file records has such a line too, which says where its run stands (#2199). A list or
jobs read that failed keeps the red. It is a flag of ``base`` and not a reading of its red by the
gate because a red at the tip ends the wait at once and outranks every pending workflow in the
report: a gate that discounted the red afterwards would take workflows the wait never waited for.

The same flag puts the interim under that one list (ludics-lite#659), at its two other places:
the merged PR head's build signal (source (a)) and the interim's "nothing else in flight". A
merged head is judged as ``checks``/``merge`` judged it when it merged -- jobs the list names still
running, or red, do not hold it, nor stopped (``Gate.run_stopped_hold``: ``merge`` cancels the merged
head's runs left going only on them, #873) -- and a run at an older commit still in flight ONLY on jobs the
list names, every other job of it passed (``Gate.run_inflight_hold``, the rule ``checks``
releases a head's run by), is not in flight for the interim, on a note line of its own. A run the
rule does not release names, on a line of its own too, the job that kept it and why (#930's
``held`` reason, as ``checks`` and ``merge`` print it), and the merged head's run re-run by a
workflow says the same inside its source line -- as does a merged head the gate holds pending
on a run in flight, whose source line carries the gate's own ``held`` lines.
BOUNDARY, fail closed: a list or jobs read that fails releases nothing, and judges no head (no
interim); a run with no job yet, or any job the list does not name unfinished or not green, is in
flight. The file records the branch's own push runs' advisory reds only: a merged head's are
the ones ``merge`` admitted. Without the flag every reading here is BUILD_ADVISORY's, as before,
so ``base --wait`` (the integration loop's) and the base watch's ``--interim`` are unchanged.

The flag's third place (#967) is a workflow whose newest run, completed at the tip, concluded
``cancelled``: its jobs are read, and when advisory jobs alone explain the stop -- at least one job
the list names stopped or unfinished, every other job green (``Gate.run_stopped_hold``, the release
``checks`` and ``merge`` give a head's cancelled run, #958) -- that run is the tip's verdict, green,
on an ``advisory-stopped`` line of its own, where without the flag it is stopped-not-judged and a
``--wait`` ends with no tip verdict. BOUNDARY, fail closed: only ``cancelled`` (not ``stale`` or
``action_required``), only the tip's newest run of the workflow and only once it is completed; a
required job red, cancelled or unfinished, no advisory job stopped, or a list or jobs read that
fails, keeps today's reading, with a note naming why. A released run is the tip's verdict even
when none of the workflow's newest 100 runs judged the branch: no history past it is needed. The jobs read is the gate's, the run's latest
attempt, as ``checks`` reads it; no stopped job is written to the file, which records reds.
The release excuses its own run alone (#2043): the tip's newest JUDGED run of the workflow in the rows
read, whatever runs stand between, is read under it, and its red is the tip's red unless it is in
advisory jobs alone. BOUNDARY: another commit's older red does not hold a released tip, whose required
jobs all passed, as it does not hold a green one; and a stopped run under the release judged nothing,
as anywhere here, whatever its jobs say.

The flag's file is an OUTPUT: ``base`` writes it, and never reads it as the advisory list -- the
list is the default branch's, over the API (#704: a coordinator passed the checkout's
``.github/ship-pr-advisory-checks`` and the green replaced it with ``[]``). So the path is
refused (exit 2, before any read; and again just before the write, exit 3) unless, by an
ALLOWLIST read with ``advisory_red_refusal``: it does not exist, or it is a regular file (not a
symlink, not a directory) whose text is blank or one JSON array -- what this flag or the gate's
staging writes -- AND no directory from the file's own (symlinks resolved) up to the root holds
a ``.git`` entry (a work tree, a linked worktree, a submodule). BOUNDARY: that walk is all it asks
of git -- a tree whose git dir lives elsewhere (``GIT_DIR``/``core.worktree``) is not seen; an
unreadable file or directory is refused, never guessed at; and the instant between the second
check and the write is not closed (the flag guards against a wrong path, not a racing writer).
It does not take fleetworker/outputs.py's OUTPUT RULE: this allowlist also reads what the file
holds, so an ``--integration-records`` or ``--greens`` file named here is refused by its lines.

``--last-green <red sha>`` is not a verdict but the integration loop's attribution lookup
(ludics-lite#602): for each workflow whose push run at that SHA concluded red, the nearest commit
below it on its first-parent chain with a successful push run created before the red run -- the
``<last green>`` of ``git log --first-parent <last green>..<red tip>`` and ``git bisect``.
``--greens <file>`` (``-``: stdin) gives the candidates instead, a local loop's ``pass`` records'
SHAs; an empty list (or one naming only the red tip) is exit 4 with nothing read. Exit 0 found,
3 a read failed, 4 none. Its boundary is at ``last_green`` below.

THE INTERIM'S CHAIN (#1016). Under ``--interim`` a run at an older commit still in flight (and not
released by the advisory list) no longer refuses by itself: through a burst where pushes do not
cancel, every merge's run is going at once. It is excused when the whole SPAN is a chain of green
roll-forwards -- every commit from the tip's first parent down to the deepest commit with such a
run, inclusive, whether its own runs are in flight, ended or never were -- each GitHub's clean
merge of one PR into this branch whose head built green every workflow those runs are of (source
(a)'s proof, ``tip_pr_head_verdict``; not asked at a merge whose integration legs all passed, nor
below one: THE INTEGRATION LEGS), with no integration record at it but a pass (an unmarked pass does
not stand in for the head), and none of its push runs red (any run, its latest attempt; under
``--advisory-red`` an advisory-only red is released and written to the file). The verdict line
names every link. BOUNDARY, fail closed: the span is read at most INTERIM_CHAIN_DEPTH (10)
first-parent steps below the tip, and an excused commit not met by then -- or a parent that cannot
be read or is not a SHA, a commit met twice, a root -- is no chain; any read the chain needs that
fails (a commit, its PRs, its head's gate or runs or jobs, its push runs, paginated whole) is no
chain: unknown is never green. Each excused run is read again by id after the chain, and one that
finished or was re-run re-rounds, as the tip's does; the instant after that read is not closed.
Runs of advisory workflows, which the round does not read, are not read at the links either. The
hard holds stand as before: an exhausted page, a deeper read that fails, a red newest judged run at
an older commit. Without ``--interim`` (``base --wait``, the integration loop's) none of it is read.

The merged PR head's build signal (source (a)) is ``gate_checks``, the ``checks`` subcommand's
gate (gate.Gate), run as ``tip_pr_head_verdict`` ran it: no wait, under this command's advisory
list (the repository's under ``--advisory-red``), its report captured and its stderr dropped.
"""

import contextlib
import io
import json
import math
import os
import re
import shlex
import stat
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, NamedTuple, assert_never

from ludics import cli, integrationlegs, proc
from ludics.prreview import jqsem
from ludics.prreview import knobs
from ludics.prreview.ere import Matcher
from ludics.prreview.gate import GateConfig, Gate, load_gate_config
from ludics.prreview.workflows import CLEARED_BY, WORKFLOW_DIR, Reads
from ludics.prreview.checkruns import conclusion_class, newest_first
from ludics.prreview.runners import tip_whole_run_advice
from ludics.prreview.budget import pause, sleep_for_poll
from ludics.prreview.clock import Clock, FuncClock, age_of, clock_from_env
from ludics.prreview.shtext import encode_ref, herestring_lines, tab_fields
from ludics.prreview.workflow_yaml import (
    UnsupportedPaths, paths_ignore_covers, push_paths, workflow_filter, workflow_keys,
)
from ludics.prreview.core import (
    GhFailed,
    GhOk,
    GhRefusedOwn,
    GhResult,
    GhSession,
    GhUnanswered,
    Json,
    die,
    fail,
    json_stream,
    repo_from_cwd,
    repos_disagree,
    shell_quote,
    warn,
)

# --- configuration --------------------------------------------------------------------------------

_DEFAULT_ADVISORY = "^(claude|Claude Code|github pages docs)$"
_DIGITS = re.compile(r"[0-9]+")
_HEX = re.compile(r"[0-9a-f]+")


@dataclass(frozen=True)
class Knobs:
    """The source-time constants ``base`` reads beyond the core's: the absence grace and the
    poll's interval, ceiling and heartbeat (whole seconds), and the advisory list as the shell
    resolved it (``BUILD_ADVISORY``: only ``--advisory-red`` reads a repository's advisory file,
    for a red run's jobs and the interim's, ludics-lite#651/#659)."""

    absent_grace: int
    checks_interval: int
    checks_wait: int
    checks_heartbeat: int
    advisory: str


def load_knobs(env: Mapping[str, str]) -> Knobs:
    """The shell's source-time constants ``base`` reads (knobs.py), in the shell's order."""
    grace = knobs.absent_grace(env)
    timing = knobs.checks_timing(env)
    return Knobs(grace, timing.interval, timing.wait, timing.heartbeat, knobs.build_advisory(env))


# --- jq's renderings, which the shell's projections fixed -------------------------------------------


def jq_raw(value: Json) -> str:
    """What ``jq -r`` prints for a scalar (and ``tostring`` returns): a string as itself, null as
    ``null``, a boolean or number as its JSON text."""
    if isinstance(value, str):
        return value
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e17 else repr(value)
    return _json_text(value)


def _json_text(value: Json) -> str:
    import json

    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def tsv(value: Json) -> str:
    """One ``@tsv`` field: null empty, a string with its tab, newline, CR and backslash escaped."""
    if value is None:
        return ""
    if isinstance(value, str):
        return (
            value.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
        )
    return jq_raw(value)


def alt(value: Json, default: Json) -> Json:
    """jq's ``value // default``: null and false take the default."""
    return default if value is None or value is False else value


def get(value: Json, *path: str | int) -> Json:
    """``.a.b[0]`` over parsed JSON; anything missing on the way is null."""
    for key in path:
        if isinstance(key, int):
            if not isinstance(value, list) or not -len(value) <= key < len(value):
                return None
            value = value[key]
        else:
            if not isinstance(value, dict):
                return None
            value = value.get(key)
    return value


def _items(value: Json) -> list[Json] | None:
    return value if isinstance(value, list) else None


# The conclusions that are a verdict (conclusion_class red or green).
_JUDGED = frozenset(("failure", "timed_out", "startup_failure", "success", "skipped", "neutral"))

# The workflow states that stop every run of it, on every branch. ``deleted`` is not one: it is the
# default branch's, and another branch can keep the file.
_DISABLED = frozenset(("disabled_manually", "disabled_inactivity", "disabled_fork"))

# How far below the tip the interim's chain is read (#1016): first-parent steps, each one merge.
INTERIM_CHAIN_DEPTH = 10


def iso_seconds(text: str) -> float | None:
    """jq's ``fromdateiso8601`` (jqsem's), as epoch seconds, else None."""
    try:
        return float(jqsem.fromdateiso8601(text))
    except jqsem.JqError:
        return None


# --- the rows ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunRow:
    """One push run as ``BASE_RUN_ROWS`` projected it: every field the text the TSV carried."""

    wid: str
    name: str
    status: str
    conclusion: str
    head_sha: str
    created_at: str
    url: str
    run_id: str
    # ``run_attempt``, 0 when unread: what tells a re-run of a judged run from a stale page
    # (ludics-lite#550). Not one of BASE_RUN_ROWS's fields, so not in ``line``.
    attempt: int = 0

    def line(self) -> str:
        return "\t".join((self.wid, self.name, self.status, self.conclusion, self.head_sha,
                          self.created_at, self.url, self.run_id))


def _run_row(run: Json) -> RunRow:
    return RunRow(
        wid=jq_raw(get(run, "workflow_id")),
        name=tsv(get(run, "name")),
        status=tsv(get(run, "status")),
        conclusion=tsv(alt(get(run, "conclusion"), "pending")),
        head_sha=tsv(get(run, "head_sha")),
        created_at=tsv(get(run, "created_at")),
        url=tsv(alt(get(run, "html_url"), "-")),
        run_id=jq_raw(get(run, "id")),
        attempt=_attempt(get(run, "run_attempt")),
    )


def _attempt(value: Json) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def page_judged(rows: Sequence[RunRow]) -> bool:
    """``base_page_judged``: a row that JUDGED the branch -- completed, red or green."""
    return any(r.status == "completed" and r.conclusion in _JUDGED for r in rows)


def _deeper_stale(first: Sequence[RunRow], deeper: Sequence[RunRow]) -> list[str]:
    """Where a workflow's hundred-deep page is OLDER than the page of ten read just before it: a
    run of the first page that the deeper one lacks, reads at an earlier ``run_attempt``, or reads
    unfinished or with another conclusion at the same attempt. Runs only accumulate, and a hundred
    rows hold the newest ten, so a fresh deeper read has every one of them, as new or newer."""
    by_id = {r.run_id: r for r in deeper}
    stale: list[str] = []
    for r in first:
        d = by_id.get(r.run_id)
        if d is None:
            stale.append(f"run {r.run_id} on the page of ten is not on the deeper page")
        elif d.attempt < r.attempt:
            stale.append(f"run {r.run_id} reads at attempt {d.attempt} on the deeper page, {r.attempt}"
                         " on the page of ten")
        elif (d.attempt == r.attempt and r.status == "completed"
              and (d.status != "completed" or d.conclusion != r.conclusion)):
            stale.append(f"run {r.run_id} reads {d.status}/{d.conclusion} on the deeper page,"
                         f" {r.status}/{r.conclusion} on the page of ten")
    return stale


def page_green(rows: Sequence[RunRow]) -> bool:
    """A row that judged the branch GREEN: what bounds a red streak from below. A full page without
    one is read deeper, a page that judged nothing included."""
    return any(r.status == "completed" and conclusion_class(r.conclusion) == "green" for r in rows)


@dataclass(frozen=True)
class Folded:
    """One workflow of the fold: its newest run at all, newest COMPLETED run, and newest JUDGED
    run ("-" or "pending" where it has none), keyed by the workflow id."""

    name: str
    status: str
    sha: str
    concl: str
    csha: str
    cwhen: str
    curl: str
    vconcl: str
    vsha: str
    vwhen: str
    vurl: str
    wfid: str
    # The run ids and attempts of the newest completed and newest judged runs ("" and 0 where
    # there is none): the run a red verdict is read from, for ``--advisory-red``'s jobs read.
    crun: str = ""
    vrun: str = ""
    cattempt: int = 0
    vattempt: int = 0


def judged_run(rows: Sequence[RunRow], wfid: str, sha: str) -> RunRow | None:
    """The newest judged run of workflow ``wfid`` at ``sha`` in ``rows``, whatever ran after it."""
    return next((r for r in rows if r.wid == wfid and r.head_sha == sha and r.status == "completed"
                 and r.conclusion in _JUDGED), None)


def fold(rows: Sequence[RunRow]) -> list[Folded]:
    """The awk fold over the assembled rows, grouped by workflow id in order of first sight."""
    order: list[str] = []
    first: dict[str, RunRow] = {}
    done: dict[str, RunRow] = {}
    judged: dict[str, RunRow] = {}
    for r in rows:
        if r.wid == "":
            continue
        if r.wid not in first:
            first[r.wid] = r
            order.append(r.wid)
        if r.status == "completed" and r.wid not in done:
            done[r.wid] = r
        if r.status == "completed" and r.wid not in judged and r.conclusion in _JUDGED:
            judged[r.wid] = r
    out: list[Folded] = []
    for k in order:
        f, c, v = first[k], done.get(k), judged.get(k)
        out.append(Folded(
            name=f.name, status=f.status, sha=f.head_sha,
            concl=c.conclusion if c else "pending", csha=c.head_sha if c else "-",
            cwhen=c.created_at if c else "-", curl=c.url if c else "-",
            vconcl=v.conclusion if v else "-", vsha=v.head_sha if v else "-",
            vwhen=v.created_at if v else "-", vurl=v.url if v else "-", wfid=k,
            crun=c.run_id if c else "", vrun=v.run_id if v else "",
            cattempt=c.attempt if c else 0, vattempt=v.attempt if v else 0,
        ))
    return out


def advisory_only(jobs: Sequence[tuple[str, str]],
                  is_advisory: Callable[[str], bool]) -> tuple[list[tuple[str, str]], str]:
    """Is a red run red ONLY in advisory jobs (``--advisory-red``)? Its red jobs and "" when it
    has at least one, each named and matched by ``is_advisory``, and every job the list does not
    name passed (green-class: a cancelled or unfinished required job is no pass); else no jobs and
    the first reason it is not. The list matches job names, as it matches check-run names in
    ``checks``: a job's name is its check run's."""
    reds = [(name, concl) for name, concl in jobs if conclusion_class(concl) == "red"]
    if not reds:
        return [], "no job in its run concluded red"
    for name, concl in jobs:
        advisory = bool(name) and is_advisory(name)
        if conclusion_class(concl) == "red" and not advisory:
            return [], f"{tsv(name) or 'a job with no name'} ({tsv(concl)}) is not advisory"
        if not advisory and conclusion_class(concl) != "green":
            return [], f"{tsv(name) or 'a job with no name'} ({tsv(concl)}) did not pass"
    return reds, ""


@dataclass(frozen=True)
class Record:
    """One integration record ``fleet-worker.sh gate`` handed in; ``leg`` and ``box`` are a leg's
    (THE INTEGRATION LEGS), "" on any other."""

    sha: str
    verdict: str
    rid: str
    when: str
    leg: str = ""
    box: str = ""

    def line(self) -> str:
        return "\t".join((self.sha, self.verdict, self.rid, self.when))

    @property
    def said(self) -> str:
        return f"{self.leg} {self.rid} on {self.box}" if self.leg else self.rid


_RECORD_SHA = re.compile(r"[0-9a-f]{40}")
_RECORD_RID = re.compile(r"[A-Za-z0-9._-]+")
_RECORD_WHEN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+Z-]+")


def load_records(path: str) -> list[Record]:
    """The ``--integration-records`` file, every row validated before any is believed: a row this
    cannot read is refused WHOLE (exit 2), never skipped -- a skipped red would leave an older
    source to answer for the tip."""
    if not (os.path.isfile(path) and os.access(path, os.R_OK)):
        die(f"base: --integration-records: cannot read '{path}'")
    try:
        with open(path, "rb") as handle:
            text = proc.decode(handle.read())
    except OSError:
        die(f"base: --integration-records: cannot read '{path}'")
    lines = text.split("\n")
    records: list[Record] = []
    for index, line in enumerate(lines):
        last = index == len(lines) - 1
        sha, verdict, rid, when, leg, box = tab_fields(line, 6)
        # `read || [ -n "$rsha" ]`: an unterminated last line is a row when it has a first field.
        if last and not sha:
            continue
        if not (sha + verdict + rid + when):
            continue
        if not (_RECORD_SHA.fullmatch(sha) and _RECORD_RID.fullmatch(rid) and _RECORD_WHEN.fullmatch(when)
                and (verdict in ("pass", "fail", "timeout") and integrationlegs.NAME.fullmatch(leg)
                     and _RECORD_RID.fullmatch(box) if leg else verdict in ("pass", "fail"))):
            die("base: --integration-records: a row is not <sha> <pass|fail> <request id> <concluded at>,"
                " or a leg's <sha> <pass|fail|timeout> <request id> <concluded at> <leg> <box>,"
                f" tab-separated: {shell_quote(chr(9).join((sha, verdict, rid, when, leg, box)).rstrip(chr(9)))}")
        records.append(Record(sha, verdict, rid, when, leg, box))
    return records


# --- the named sources ------------------------------------------------------------------------------
# A default branch without push CI (ludics-lite#401). A workflow that used to run on pushes to this
# branch and whose file at the tip no longer declares `push` leaves its push runs standing
# forever: `event=push` pages never age out, so the fold would keep presenting the last push run's
# verdict -- days or months old -- as the base's. A stale green is worse than none. So such a
# workflow's push rows are not read as a verdict at all, and the tip's verdict for it comes only
# from a source this file can NAME, in this order:
#
#   (b) an INTEGRATION RECORD: a wave coordinator's own run concluded at exactly the tip, handed in
#       by `fleet-worker.sh gate` as `--integration-records <file>`. About the tip's own tree, so
#       it goes first, and a failed one is RED. Where the commit declares integration legs, the
#       source is every leg's pass together (THE INTEGRATION LEGS, below).
#   (a) the MERGED PR'S HEAD RUN under the roll-forward rule: the tip is GitHub's own merge commit
#       of one merged pull request into this branch, its second parent is that PR's head, and the
#       head's build signal -- the one `merge` gated on -- is green (or red).
#
# Anything else is "no verdict", never an older green. Source (c), the latest sweep record
# at or after the tip, has no machine-readable form on this side and is not read (#414).
#
# "Clean merge" is established from the commit, not assumed: exactly two parents, committed by
# GitHub itself (`noreply@github.com`) with a signature GitHub verified. GitHub makes a merge
# commit only for a PR it can merge without conflict, so its own merge carries nothing the head did
# not; a merge made elsewhere can carry a resolution the head's run never saw, and a squash or a
# rebase keeps no head in the history at all. The workflows the verdict is FOR must each have a run
# of their own at the head that concluded `success` with a non-advisory job that succeeded: the
# head's build signal is an aggregate, and on a docs-only PR a retired workflow can be filtered out
# by its `pull_request` paths-ignore while another workflow passes (review rounds 1 and 2).

#
# THE INTEGRATION LEGS (ludics#964). `.github/integration-legs` AT THE JUDGED COMMIT declares the legs
# that together judge it for one push workflow (ludics/integrationlegs.py). `Base.judged_at` is the
# one reader of the records at a commit, for the tip and for a chain's link:
#   - the newest record of each leg counts, by its conclusion time, a red winning a tie;
#   - a leg's `fail` or `timeout` is red, beside a green push run too, and so is a failed record
#     naming no leg;
#   - every declared leg's pass is green, for the declared workflow alone, matched by its file's path;
#   - fewer legs, or a pass that names no leg, is nothing: the other sources answer as before.
# Records at different commits never combine. A commit that declares none reads as before the legs:
# its newest record, for any workflow. The file is read only where a record stands at the commit, and
# one that cannot be read, or is malformed, is UNKNOWN (exit 3).
#
# At the tip that green stands in for a push run that has not judged it -- queued, in flight, stopped
# or absent -- and older runs in flight do not hold it (`Wait.legs_stand`). A JUDGED push red holds,
# the tip's or an older commit's, until a push run answers it: a leg runs the jobs its box can, not
# the workflow's others (a Windows one), so its pass is no answer to them. The fold's verdict is read
# as without the legs. Where it is another commit's (a branch reset to an older SHA), the tip's own
# newest judged run in the rows read is checked beside it, and only ever adds a red
# (`Wait.hidden_tip_red`); an advisory-only release excuses its own run alone. A workflow no push run
# of which stands on the branch is not covered. Before such a green, the tip's run is read again by
# id, since one that finished meanwhile is the tip's verdict (`Wait.recheck`).

type SourceVerdict = Literal["green", "red", "pending", "none"]


@dataclass(frozen=True)
class Judged:
    """``Base.judged_at``'s answer: the records' verdict on a commit, the records in a few words, the
    sentence, and the one workflow file it speaks for ("" where the commit declares no legs)."""

    verdict: Literal["green", "red", "none"]
    name: str = ""
    why: str = ""
    workflow: str = ""


@dataclass(frozen=True)
class TipPr:
    """``tip_pr_head_verdict``'s TIP_PR_*: the verdict, the sentence naming its source or why there
    is none, and the PR and head when one was found. ``first``: on a verdict that can be green,
    the judged commit's first parent, parsed from the same commit read by ``first_parent``'s rule,
    so the interim's chain steps below it without reading the commit again (#1037); None when it
    was not parsed or is not a full SHA, and the chain then reads it through ``first_parent``."""

    verdict: SourceVerdict
    why: str
    num: str = ""
    head: str = ""
    first: str | None = None


@dataclass(frozen=True)
class Source:
    """``tip_named_source``'s SRC_*: the verdict, the sentence, the source in a few words, and
    source (a)'s ``TipPr.first`` (None from a record: the chain reads the tip's parent itself)."""

    verdict: SourceVerdict
    why: str
    name: str
    first: str | None = None


@dataclass(frozen=True)
class Link:
    """One merge of the interim's chain below the tip (#1016): its SHA, the PR it merged and that
    PR's head (or ``source``), the source sentence that judged it, and the workflows whose runs at it are in
    flight and excused by it (none for a merge whose runs ended)."""

    sha: str
    num: str
    head: str
    why: str
    excused: tuple[str, ...]
    source: str = ""  # judged by integration legs, its own or a later link's: their words, and no PR

    @property
    def said(self) -> str:
        return f"{self.sha[:8]} ({self.source or f'PR #{self.num}, head {self.head[:8]}'})"


@dataclass(frozen=True)
class Trigger:
    """``base_push_trigger``'s answer: whether the workflow's file AT THE TIP declares ``push``
    (``pushless``: read, parsed, and names no push; ``unparsed``: read and refused by the narrow
    reader; ``absent``: established not to be at the tip), and the file's text and path."""

    kind: Literal["push", "pushless", "unparsed", "absent"]
    body: str
    path: str

    @property
    def off_branch(self) -> bool:
        """Whether the tip lacks a file the workflow would need to run there (NOT ON THE BRANCH)."""
        return self.kind == "absent" and self.path.startswith(WORKFLOW_DIR)


@dataclass(frozen=True)
class GateSignal:
    """What ``gate_checks`` leaves for ``tip_pr_head_verdict``: its VERDICT, its ``build
    signal`` line, and the ``held`` lines its report carries under that line (``Gate.check_holds``:
    the runs in flight that keep a no-verdict head pending, each with its job and why, #930)."""

    verdict: str
    line: str
    holds: str = ""


# ``gate_checks <pr> 0`` for source (a); None when it ended without a verdict. Injectable for the
# unit tests, which judge the named sources without fixturing a whole gate.
type GateRunner = Callable[[str], GateSignal | None]
type Want = tuple[str, str]  # (workflow id, display name)


# --- the clock --------------------------------------------------------------------------------------


# --- one `base` invocation --------------------------------------------------------------------------


class Activity(Enum):
    """THE ACTIVITY LINE's words (the header)."""

    TIP = "tip"
    OLDER = "older"
    SOURCE = "source"
    NONE = "none"


def read_activity(report: str, tip: str) -> Activity | None:
    """What the last activity line of ``report`` says of ``tip``; None with no such line, one about another
    commit, or a word this reader does not know."""
    said = re.findall(r"^  activity ([a-z]+) ([0-9a-f]{40})$", report, re.M)
    if not said or said[-1][1] != tip:
        return None
    return next((a for a in Activity if a.value == said[-1][0]), None)


@dataclass
class _Round:
    """What one round of the wait read and folded: the counts its breaks read, each workflow's
    rows as read (``by_wid``, a workflow read with no rows included), the pages as gh answered
    them (``pages``), and why the round contradicts an earlier one (``inconsistent``,
    ludics-lite#550), which no settle accepts."""

    out: str = ""
    red: int = 0
    pend: int = 0
    inflight: int = 0
    uncovered: int = 0
    red_at_tip: int = 0
    nogo_at_tip: int = 0
    norun: int = 0
    tip_unjudged: int = 0
    unrun: list[tuple[str, str, str]] = field(default_factory=lambda: [])
    # The ids of the workflows ``judge`` spoke for: listed ones it skipped are not here.
    judged: set[str] = field(default_factory=lambda: set())
    pushless: list[Want] = field(default_factory=lambda: [])
    # THE INTEGRATION LEGS: the workflow they judge at the tip, and its runs in flight there, by id.
    legs: list[Want] = field(default_factory=lambda: [])
    legsfly: list[tuple[str, str]] = field(default_factory=lambda: [])
    legs_red: bool = False
    legs_name: str = ""
    moved: bool = False
    # Owned by this round: never retain a PR head signal across tip reads (#1094).
    tip_proofs: dict[tuple[str, str, str], TipPr | None] = field(default_factory=lambda: {})
    src_pending: bool = False
    # Of ``src_pending``, a named source that is itself pending, not one whose ``recheck`` did not hold.
    src_waits: bool = False
    src_none: bool = False
    tipfly: list[Want] = field(default_factory=lambda: [])
    # What ``held`` derives from: the exact workflow, shell-quoted, that a proof, a first run window or
    # ``recheck`` holds the round for; how the tip moved; the workflows contradictory, in flight or unjudged at the tip.
    exact: str = ""
    left: str = ""
    open: list[str] = field(default_factory=lambda: [])
    # ``never_on_push``'s lines for a settle, which ``report`` prints once the record of push runs allows them.
    never: str = ""
    uncov_nofly: int = 0
    pend_fly: int = 0
    norun_ids: list[Want] = field(default_factory=lambda: [])
    exhausted_wids: set[str] = field(default_factory=lambda: set())
    exhausted: list[str] = field(default_factory=lambda: [])
    # --advisory-red: (workflow, sha, run id, job, conclusion) per red job of a red run the
    # advisory list took out of the verdict.
    advisory_red: list[tuple[str, str, str, str, str]] = field(default_factory=lambda: [])
    folded: list[Folded] = field(default_factory=lambda: [])
    by_wid: dict[str, list[RunRow]] = field(default_factory=lambda: {})
    names: dict[str, str] = field(default_factory=lambda: {})
    pages: list[tuple[str, str]] = field(default_factory=lambda: [])
    inconsistent: list[str] = field(default_factory=lambda: [])
    # A run in flight at the tip that is not its workflow's newest and that the report names (#1929, #2107).
    under_newer: bool = False
    # The earliest end of the graces that hold the round (``held_until``), a second of ``Clock.now``.
    grace_ends: int | None = None

    def held_until(self, end: int) -> None:
        """A grace still running holds this round until ``end``; the earliest such end ends the round's pause.
        BOUNDARY: it decides only when the wait reads again, never what the wait concludes, and a round that
        something else holds (a run in flight, a stale page) keeps its ordinary pause."""
        self.grace_ends = end if self.grace_ends is None else min(self.grace_ends, end)

    def discount(self, name: str, concl: str, sha: str, when: str, run: str, url: str,
                 jobs: Iterable[tuple[str, str]], where: str = "") -> str:
        """Records the red jobs the advisory list takes out of the verdict, for ``--advisory-red``'s file,
        and returns the report line that names them ("" for none). The one writer of ``advisory_red``,
        so no red is discounted without a line (#2199)."""
        reds = list(jobs)
        if not reds:
            return ""
        self.advisory_red.extend((name, sha, run, job, jconcl) for job, jconcl in reds)
        named = ", ".join(f"{tsv(job)} ({tsv(jconcl)})" for job, jconcl in reds)
        return f"  advisory-red  {name} — {concl} at {sha[:8]} ({when}){where}, only in advisory job(s): {named}  {url}\n"

    def undiscounted(self, run: str, jobs: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
        """The jobs of ``run`` that this round has not recorded yet: two of its reads can meet one run."""
        seen = {(r, job) for _, _, r, job, _ in self.advisory_red}
        return [(job, concl) for job, concl in jobs if (run, job) not in seen]

    @property
    def activity(self) -> "Activity":
        """THE ACTIVITY LINE's word. ``inflight`` counts ``tipfly``, so with that empty it is runs elsewhere."""
        if self.tipfly or self.legsfly or self.under_newer:
            return Activity.TIP
        return Activity.OLDER if self.inflight else Activity.SOURCE if self.src_waits else Activity.NONE

    @property
    def pushless_names(self) -> str:
        return ", ".join(name for _, name in self.pushless)

    @property
    def legs_names(self) -> str:
        return ", ".join(name for _, name in self.legs)

    @property
    def held(self) -> str:
        """What holds a round that ended with no verdict for the tip, or "" (WHAT A SNAPSHOT WAITS FOR)."""
        if not self.exact and self.left:
            return self.left
        source = self.pushless if self.src_waits else self.legs
        names = [name for _, name in source] if self.src_pending else self.open
        waits = self.exact or ", ".join(dict.fromkeys(shell_quote(name) for name in names))
        return f"waiting for {waits}" if waits else ""

    @property
    def tipfly_names(self) -> str:
        return ", ".join(name for _, name in self.tipfly)


@dataclass(frozen=True)
class FilterResult:
    """One workflow's push path-filter outcome for ``(wfid, vsha, tip)``. ``final``: reading again
    cannot change it, so the wait keeps it (READING A PROOF AGAIN)."""

    reason: str | None
    refusal: str = ""
    final: bool = True


class Filtered(NamedTuple):
    """``Base.tip_filtered``'s answer: whether every workflow asked about is proven, the filters that
    prove it in words, why one is not, a report line per manual run a proof starts at, and the
    workflow that is not proven, shell-quoted."""

    proven: bool
    why: str = ""
    refusal: str = ""
    manual: str = ""
    waits: str = ""


@dataclass(frozen=True)
class Known:
    """What a round knows that can excuse another workflow's changed file (CHANGED WORKFLOW FILES):
    the workflows it judged, the branch as a query spells it, whether the tip is dated past the window a
    first push run may still appear in, the round's pages, where a runs page read for the answer is kept,
    and the workflows such a page had no run of, each asked once a round."""

    judged: frozenset[str]
    ebranch: str
    aged: bool
    pages: list[tuple[str, str]] = field(compare=False)
    empty: set[str] = field(default_factory=lambda: set(), compare=False)


class Base:
    """The reads ``base`` makes, and what it remembers across the rounds of one ``--wait``: the
    red runs' job lines, the workflows' push triggers at a tip, and the paths-ignore answers."""

    def __init__(
        self,
        session: GhSession,
        knobs: Knobs,
        repo: str,
        *,
        clock: Clock | FuncClock | None = None,
        gate_config: GateConfig | None = None,
        gate: GateRunner | None = None,
        records: Sequence[Record] = (),
        repo_advisory: bool = False,
    ) -> None:
        self.session = session
        self.knobs = knobs
        self.repo = repo
        self.clock: Clock | FuncClock = clock if clock is not None else clock_from_env(os.environ)
        self.gate_config = gate_config if gate_config is not None else load_gate_config(os.environ)
        self._gate: GateRunner = gate if gate is not None else self._gate_checks
        self.records = list(records)
        # --advisory-red: the repository's advisory list judges the interim too (#659).
        self.repo_advisory = repo_advisory
        self.is_advisory = Matcher(knobs.advisory)
        # The workflow-file readers and the paths-ignore walk, shared with checks/merge.
        self.reads = Reads(session, repo, self.gate_config.limits, self.is_advisory)
        self._jobs_cache: dict[tuple[str, int], list[tuple[str, str]]] = {}
        self._advisory_jobs: Matcher | None = None
        self._repo_gate: Gate | None = None
        self._trigger_cache: dict[str, Trigger] = {}
        self._filter_cache: dict[tuple[str, str, str, Known], FilterResult] = {}
        # The workflows some answer of this command showed a push run of on the branch (``push_rows``).
        self.ran: set[str] = set()
        # The list ``workflow_list`` last read: each workflow's id, its file, whether it is disabled.
        self._listed: list[tuple[str, str, bool]] = []
        self._legs_cache: dict[str, integrationlegs.Legs | Literal["none"]] = {}
        # The newest manual run each workflow's page has shown, and its attempt (``manual_start``).
        self._manual_seen: dict[str, tuple[tuple[float, int], int]] = {}

    # --- gh ---

    def gh(self, args: Sequence[str]) -> GhResult:
        """A READ through the session's retry policy."""
        return self.session.retry("read", args)

    def err_line(self) -> str:
        """``gh_err_line``: the last failed read's first stderr line (the gate's reads included)."""
        return self.session.err_line()

    def gh_json(self, args: Sequence[str]) -> Json | GhFailed | GhUnanswered:
        """A read answered with one JSON document. A body that does not parse is a failure
        (``--jq`` erroring made gh fail in the shell)."""
        result = self.gh(args)
        match result:
            case GhFailed() | GhUnanswered():
                return result
            case GhOk(stdout=out):
                docs = json_stream(out)
                if docs is None or len(docs) != 1:
                    return GhFailed()
                return docs[0]
            case _:
                assert_never(result)

    def gh_pages(self, args: Sequence[str]) -> list[Json] | GhFailed | GhUnanswered:
        """A ``--paginate`` read: one JSON document per page."""
        result = self.gh(args)
        match result:
            case GhFailed() | GhUnanswered():
                return result
            case GhOk(stdout=out):
                docs = json_stream(out)
                return GhFailed() if docs is None else docs
            case _:
                assert_never(result)

    def tip_sha(self, ebranch: str) -> str:
        """The branch tip, or "" when it could not be read."""
        doc = self.gh_json(["api", f"repos/{self.repo}/commits/{ebranch}"])
        if isinstance(doc, (GhFailed, GhUnanswered)):
            return ""
        return jq_raw(get(doc, "sha")) if isinstance(doc, dict) else ""

    def workflow_list(self, *, active_only: bool = True) -> list[Want] | None:
        """The repository's ACTIVE workflows, or None when the list could not be read. A workflow
        whose ``state`` is anything else (``disabled_manually``, ``disabled_inactivity``,
        ``disabled_fork``, ``deleted``) can create no run: listed, one with no push run on the
        branch would count as the newcomer and hold a snapshot read forever. A missing ``state``
        counts as active (fail closed: waited for, as before). ``active_only=False`` lists every
        workflow, for ``--last-green``: a disable stops future runs, not the history it asks about."""
        doc = self.gh_json(["api", f"repos/{self.repo}/actions/workflows?per_page=100"])
        if isinstance(doc, (GhFailed, GhUnanswered)):
            return None
        items = _items(get(doc, "workflows"))
        if items is None:
            return None
        self._listed = [(jq_raw(get(w, "id")), tsv(get(w, "path")), get(w, "state") in _DISABLED) for w in items]
        return [(jq_raw(get(w, "id")), tsv(get(w, "name"))) for w in items
                if not active_only or get(w, "state") in (None, "active")]

    def runs_page(self, wid: str, ebranch: str, per_page: int,
                  keep: list[tuple[str, str]] | None = None) -> list[RunRow] | None:
        """One workflow's push runs on the branch, a page of ``per_page``; the endpoint and the
        page as gh answered it are appended to ``keep`` (the round's evidence, ludics-lite#550)."""
        endpoint = (f"repos/{self.repo}/actions/workflows/{wid}/runs"
                    f"?branch={ebranch}&event=push&per_page={per_page}")
        result = self.gh(["api", endpoint])
        match result:
            case GhFailed() | GhUnanswered():
                return None
            case GhOk(stdout=out):
                pass
            case _:
                assert_never(result)
        if keep is not None:
            keep.append((endpoint, out))
        docs = json_stream(out)
        if docs is None or len(docs) != 1:
            return None
        runs = _items(get(docs[0], "workflow_runs"))
        if runs is None:
            return None
        return self.push_rows(runs)

    def push_rows(self, runs: Sequence[Json]) -> list[RunRow]:
        """Push runs on the branch as rows, their workflows recorded in ``ran``: the one way every reader
        of them takes an answer in (NEVER RUNS ON A PUSH)."""
        rows = [_run_row(r) for r in runs]
        self.ran.update(r.wid for r in rows)
        return rows

    # --- the red report ---

    def red_detail(self, wfid: str, rows: Sequence[RunRow]) -> str:
        """``base_red_detail``: WHICH job failed and WHERE the red started, as indented notes for
        the RED line (ludics-lite#73). Decoration on a verdict already reached: a failed jobs read
        prints UNKNOWN and leaves the red standing, and is not remembered."""
        indent = "           "
        run_id = first_sha = first_when = ""
        attempt = 0
        reds = 0
        bounded = False
        for r in rows:
            if r.wid != wfid or r.status != "completed":
                continue
            klass = conclusion_class(r.conclusion)
            if klass == "red":
                reds += 1
                if not run_id:
                    run_id, attempt = r.run_id, r.attempt
                first_sha, first_when = r.head_sha, r.created_at
            elif klass == "green":
                bounded = True
                break
        if reds == 0:
            return ""
        if bounded:
            detail = (f"{indent}red since {first_sha[:8]} (run created {first_when}), {reds} run(s)"
                      " back; the judged run before it was not red\n")
        else:
            detail = (f"{indent}red for all {reds} judged run(s) in the window, back to"
                      f" {first_sha[:8]} (run created {first_when}) — the window holds no\n"
                      f"{indent}green under it, so the red may start further back\n")
        if not _DIGITS.fullmatch(run_id):
            return detail
        jobs = self.run_jobs(run_id, attempt)
        if jobs is None:
            return (detail + f"{indent}which job failed is UNKNOWN ({self.err_line()}) — the red above"
                    " stands; open the run\n")
        failed = [f"{tsv(name)} ({tsv(concl)})" for name, concl in jobs
                  if name and conclusion_class(concl) == "red"]
        if failed:
            line = f"{indent}failed job(s): {', '.join(failed)}"
        else:
            line = f"{indent}no job in that run concluded red — a startup or workflow-level failure"
        return detail + line + "\n"

    def run_jobs(self, run_id: str, attempt: int) -> list[tuple[str, str]] | None:
        """Every job of the run at that attempt, ``(name, conclusion)`` as the API spells them (a
        job with no conclusion is ``pending``), or None when the read failed -- which is not
        remembered: one that answered is, since a completed attempt's jobs do not change. A re-run
        keeps the run id and raises ``run_attempt``, so the attempt is the key and the read; an
        attempt the page did not carry (0) reads the run's latest jobs."""
        key = (run_id, attempt)
        cached = self._jobs_cache.get(key)
        if cached is not None:
            return cached
        path = (f"repos/{self.repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100" if attempt
                else f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100")
        pages = self.gh_pages(["api", "--paginate", path])
        if isinstance(pages, (GhFailed, GhUnanswered)):
            return None
        jobs: list[tuple[str, str]] = []
        for page in pages:
            for job in _items(get(page, "jobs")) or []:
                name = get(job, "name")
                jobs.append((name if isinstance(name, str) else "",
                             jq_raw(alt(get(job, "conclusion"), "pending"))))
        self._jobs_cache[key] = jobs
        return jobs

    def repo_gate(self) -> Gate | None:
        """``--advisory-red``'s list: the repository's own advisory file, read as ``checks`` and
        ``merge`` read it (``Gate.advisory_policy``, #530), the first time something needs it, and
        held by a gate whose job reads judge under it. None when that read was refused or
        unanswered (said on stderr): what it would have released then stands. Not remembered on a
        failure, so a later round asks again."""
        if self._repo_gate is None:
            gate = Gate(self.session, self.repo, self.gate_config, clock=self.clock)
            if gate.advisory_policy() != 0:
                return None
            self._repo_gate = gate
        return self._repo_gate

    def advisory_jobs(self) -> Matcher | None:
        """``repo_gate``'s list as a matcher, or None as there."""
        if self._advisory_jobs is None:
            gate = self.repo_gate()
            if gate is None:
                return None
            self._advisory_jobs = Matcher(gate.advisory)
        return self._advisory_jobs

    def inflight_hold(self, run_id: str) -> str | None:
        """Under ``--advisory-red`` (#659): None for a run not yet completed whose every unfinished
        job the repository's list names and whose every finished job it does not name passed --
        the rule ``checks`` releases a head's run by (``Gate.run_inflight_hold``, its job-list
        settle included) -- else the run holds, and this is why: the gate's reason naming the job
        (#930), or the read that failed. Without the flag every run in flight holds and there is no
        release to explain: "" (held, nothing to name). Which runs hold is the gate's None/not-None
        and nothing else, so a reason's wording never changes a decision."""
        if not self.repo_advisory:
            return ""
        if not _DIGITS.fullmatch(run_id):
            return "its run id is not known, so its jobs cannot be read"
        gate = self.repo_gate()
        if gate is None:
            return "the repository's advisory list could not be read, so it releases nothing"
        return gate.run_inflight_hold(run_id)

    def stopped_hold(self, run_id: str) -> str | None:
        """Under ``--advisory-red`` (#967): None for a run that concluded ``cancelled`` whose stop
        the repository's advisory jobs alone explain -- at least one job the list names stopped or
        unfinished, every other job green: the rule ``checks`` and ``merge`` release a head's
        cancelled run by (``Gate.run_stopped_hold``, #958) -- else why the run stays stopped, not
        judged: the gate's reason naming the job, or the read that failed. Fail closed as
        ``inflight_hold``: a list or jobs read that fails releases nothing."""
        if not _DIGITS.fullmatch(run_id):
            return "its run id is not known, so its jobs cannot be read"
        gate = self.repo_gate()
        if gate is None:
            return "the repository's advisory list could not be read, so it releases nothing"
        hold = gate.run_stopped_hold(run_id)
        return None if hold is None else hold[0]

    def advisory_red(self, run_id: str, attempt: int) -> tuple[list[tuple[str, str]], str]:
        """Under ``--advisory-red``: the red run's red jobs when every one of them is a job the
        advisory list names and every other job passed, with "" -- else no jobs and why the red
        stands. Fail closed: an unreadable list or jobs read keeps the red."""
        if not _DIGITS.fullmatch(run_id):
            return [], "its run is not known"
        matcher = self.advisory_jobs()
        if matcher is None:
            return [], f"the repository's advisory list could not be read ({self.err_line()})"
        jobs = self.run_jobs(run_id, attempt)
        if jobs is None:
            return [], f"its jobs could not be read ({self.err_line()})"
        return advisory_only(jobs, matcher)

    # --- the workflow file ---

    def push_trigger(self, wid: str, tip: str) -> Trigger | None:
        """``base_push_trigger``: does this workflow's file AT THE TIP declare ``push`` at all
        (ludics-lite#401)? None is UNKNOWN (exit 3 at the caller), not remembered: a transport
        failure, and any refusal of the API's (403, 401, or a 404 the directory listing does not
        confirm), since a token that may read Actions but not the file would otherwise pass for a
        file with no trigger to read.

        BOUNDARY, as a fail-closed allowlist: ``pushless`` is claimed only for a file that was read
        whole and whose ``on:`` block the narrow reader parsed and found without ``push`` in any of
        its three forms (mapping, scalar, flow). ``unparsed`` and ``absent`` are read as a push
        workflow, exactly as before #401 (but one with no push run on the branch: NOT ON THE BRANCH, the
        header), and so is a ``push`` whose ``branches:`` filter does not reach this branch, which this does not evaluate (#176: what a push filter reaches is not
        answerable from these feeds). An ABSENT file is claimed only when the directory at the tip
        was read and does not hold it: a workflow the tip deleted (or a dynamic one, like Pages'
        ``dynamic/pages/...``, which has no file) keeps the reading it had before #401."""
        key = f"{wid}/{tip}"
        hit = self._trigger_cache.get(key)
        if hit is not None:
            return hit
        kind: Literal["push", "pushless", "unparsed", "absent"] = "unparsed"
        path = self.reads.workflow_path(wid)
        if path is None:
            return None
        body = self.reads.workflow_body(path, tip)
        if body is None:
            # The last read's own error: one that SUCCEEDED with an empty body cleared it.
            if "HTTP 404" not in self.session.err_line():
                return None
            files = self.reads.workflow_files_at(tip)
            if files is None or path in files:
                return None
            kind, body = "absent", ""
        else:
            events = workflow_keys(body)
            if events is not None:
                kind = "push" if "push" in events else "pushless"
        trigger = Trigger(kind, body, path)
        self._trigger_cache[key] = trigger
        return trigger

    def off_branch(self, wid: str, tip: str) -> bool:
        """``Trigger.off_branch``, of a workflow with no push run on the branch; False where a read failed."""
        trigger = self.push_trigger(wid, tip)
        return trigger is not None and trigger.off_branch

    def read_off_branch(self, wid: str, tip: str) -> bool:
        """``off_branch`` as this command has read it already: it asks nothing, so a report may use it after the
        round's last check, where a failed read made again could wait a quota hold out."""
        trigger = self._trigger_cache.get(f"{wid}/{tip}")
        return trigger is not None and trigger.off_branch

    # --- the push path filter settle ---

    def _filter_reason(self, wfid: str, name: str, vsha: str, tip: str, known: Known) -> FilterResult:
        trigger = self.push_trigger(wfid, tip)
        if trigger is None or not trigger.body:
            return FilterResult(None, final=trigger is not None)
        body = trigger.body
        try:
            patterns = push_paths(body)
        except UnsupportedPaths as exc:
            warn(f"base: {shell_quote(name)} push filter refused ({exc})")
            return FilterResult(None)
        ignore_pats = None if patterns is not None else workflow_filter(body, "push", "paths-ignore")
        if patterns is None and not ignore_pats:
            return FilterResult(None)
        unproven = f"path-filter proof for {shell_quote(name)} not attempted: "
        files = self.reads.range_files(vsha, tip, trigger.path)
        if files is None:
            why = self.reads.range_unproven
            return FilterResult(None, unproven + why if why else "",
                                final=bool(self.reads.range_refusal) and not self.reads.range_capped)
        reason = None
        if patterns is not None:
            # The file reader returns @tsv fields. An escaped name cannot prove a non-match.
            if files and all("\\" not in f and not any(p.search(f) for p in patterns) for f in files):
                reason = "outside the paths filter of"
        elif ignore_pats and paths_ignore_covers(ignore_pats, files):
            reason = "within the paths-ignore of"
        if reason is not None:
            other, unread, final = self.uncovered_workflow(self.reads.range_edits, tip, known)
            if other:
                return FilterResult(
                    None, f"{unproven}{shell_quote(other)} changed at {self.reads.range_edits[other][:8]},"
                          f" and its push runs are not judged here; {CLEARED_BY}{unread}", final=final)
            return FilterResult(reason, final=final)
        return FilterResult(None)

    def uncovered_workflow(self, edited: Iterable[str], tip: str, known: Known) -> tuple[str, str, bool]:
        """The first of the ``edited`` workflow files that may owe the tip a push run no line of
        this command would report, or "": every one but those the module header's CHANGED WORKFLOW
        FILES excuses. Then, where a read that could have excused it failed, a clause saying so, else "".
        Then whether the answer is final (READING A PROOF AGAIN): not one that rests on a failed read, nor
        on a runs page with no run, since a later one can have it."""
        covered = {path for wid, path, disabled in self._listed if disabled or wid in known.judged}
        changed = [f for f in edited if f not in covered]
        if not changed:
            return "", "", True
        at_tip = self.reads.workflow_files_at(tip)
        if at_tip is None:
            return changed[0], ("; whether the tip still has that file could not be read"
                                f" ({self.err_line() or 'the listing was not one this reads'})"), False
        standing = [f for f in changed if f in at_tip]
        for f in standing:
            if (unread := self.may_run_on_push(f, tip, known)) is not None:
                return f, unread, not unread
        return "", "", not standing

    def may_run_on_push(self, path: str, tip: str, known: Known) -> str | None:
        """None where the workflow at ``path`` NEVER RUNS ON A PUSH (the module header), else "", or the
        clause for a read that failed. The runs are read here, since a round reads no advisory workflow's."""
        wids = [wid for wid, listed, _ in self._listed if listed == path]
        if not known.aged or not wids:
            return ""
        for wid in wids:
            trigger = self.push_trigger(wid, tip)
            if trigger is None:
                return f"; whether it runs on a push could not be read ({self.err_line()})"
            if trigger.kind != "pushless" or trigger.path != path or wid in self.ran:
                return ""
            if wid in known.empty:
                continue
            rows = self.runs_page(wid, known.ebranch, 10, known.pages)
            if rows is None:
                return f"; whether it has run on a push could not be read ({self.err_line() or 'the answer was no runs page'})"
            if rows:
                return ""
            known.empty.add(wid)
        return None

    def manual_start(self, wfid: str, branch: str) -> tuple[RunRow | None, str]:
        """The manual run a path-filter proof may start at (the module header's A MANUAL RUN), or
        None and, where one stands on the branch, why it may not. Read afresh each round: a manual
        run can end during a wait, and a page older than an earlier round's (ludics-lite#550) offers
        none. Nor does a runs page that cannot be read, and that is said."""
        doc = self.gh_json(["api", f"repos/{self.repo}/actions/workflows/{wfid}/runs"
                            f"?branch={encode_ref(branch)}&event=workflow_dispatch&per_page=10"])
        items = None if isinstance(doc, (GhFailed, GhUnanswered)) else _items(get(doc, "workflow_runs"))
        if items is None:
            return None, f"its manual runs could not be read ({self.err_line() or 'the answer was no runs page'})"
        # The page is the server's filter; what it answered is checked, not trusted.
        rows = [_run_row(r) for r in items
                if get(r, "event") == "workflow_dispatch" and get(r, "head_branch") == branch]
        rows = [r for r in rows if r.status != "completed" or r.conclusion in _JUDGED]
        if not rows:
            return None, ""
        run = newest_first(rows, lambda r: r.created_at, lambda r: r.run_id, lambda r: r.line())[0]
        said = f"its manual run {run.run_id} at {run.head_sha[:8]} does not stand in: "
        key = _row_key(run)
        if key is None or not _FULL_SHA.fullmatch(run.head_sha) or not _DIGITS.fullmatch(run.run_id):
            return None, f"{said}its id, commit or time could not be read"
        if (key, run.attempt) < self._manual_seen.get(wfid, (key, 0)):
            return None, f"{said}an earlier round read a newer one, so this page is stale"
        self._manual_seen[wfid] = (key, run.attempt)
        if run.status != "completed":
            return None, f"{said}it is still running"
        if run.conclusion != "success":
            return None, f"{said}it concluded {run.conclusion}"
        trigger = self.push_trigger(wfid, run.head_sha)
        if trigger is None or "workflow_dispatch" not in (workflow_keys(trigger.body) or []):
            return None, f"{said}its workflow file there could not be read for a manual trigger"
        if "inputs" in trigger.body:
            return None, f"{said}its workflow file names inputs, which can narrow a run"
        jobs = self.whole_jobs(run)
        if not jobs:
            return None, f"{said}its jobs could not be read whole"
        if short := next(((name, concl) for name, concl in jobs if concl != "success"), None):
            return None, f"{said}its job {shell_quote(tsv(short[0]))} concluded {tsv(short[1])}"
        return run, ""

    def whole_jobs(self, run: RunRow) -> list[tuple[str, str]] | None:
        """``run_jobs`` for a claim about EVERY job: None unless each page is a jobs page and they
        hold as many as each says the attempt has."""
        pages = self.gh_pages(["api", "--paginate", f"repos/{self.repo}/actions/runs/{run.run_id}/attempts/"
                               f"{run.attempt}/jobs?per_page=100"])
        if isinstance(pages, (GhFailed, GhUnanswered)):
            return None
        jobs: list[tuple[str, str]] = []
        for page in pages:
            items = _items(get(page, "jobs"))
            if items is None:
                return None
            jobs += [(jq_raw(get(job, "name")), jq_raw(alt(get(job, "conclusion"), "pending"))) for job in items]
        return jobs if all(get(page, "total_count") == len(jobs) for page in pages) else None

    def tip_filtered(self, unrun: Sequence[tuple[str, str, str]], branch: str, tip: str,
                     known: Known) -> Filtered:
        """Every workflow trailing the tip with no run at it needs its own proof, from its judged
        push run or else from a full manual run. ``refusal`` names the workflow whose range was
        refused and why, where the refusal has a reason to name; ``waits`` names it always."""
        why: dict[str, list[str]] = {}
        manual = ""
        for wfid, name, vsha in unrun:
            who = shell_quote(name)
            if vsha in ("", "-"):
                return Filtered(False, waits=who)
            res = self._filtered_from(wfid, name, vsha, tip, known)
            if res.reason is None and self.push_filtered(wfid, tip):
                run, unfit = self.manual_start(wfid, branch)
                if run is None:
                    return Filtered(False, refusal="; ".join(x for x in (res.refusal, unfit) if x), waits=who)
                again = (FilterResult("") if run.head_sha == tip
                         else self._filtered_from(wfid, name, run.head_sha, tip, known))
                if again.reason is None:
                    second = f"from its manual run {run.run_id} at {run.head_sha[:8]}: {again.refusal}" if again.refusal else ""
                    return Filtered(False, refusal="; ".join(x for x in (res.refusal, second) if x), waits=who)
                res = again
                manual += (f"  manual   {name} — success at {run.head_sha[:8]} ({run.created_at}), every job"
                           f" of it; its path-filter proof starts there  {run.url}\n")
            if res.reason is None:
                return Filtered(False, refusal=res.refusal, waits=who)
            if res.reason:
                why.setdefault(res.reason, []).append(who)
        return Filtered(bool(unrun), " and ".join(f"{reason} {', '.join(names)}" for reason, names in why.items()),
                        manual=manual)

    def _filtered_from(self, wfid: str, name: str, sha: str, tip: str, known: Known) -> FilterResult:
        key = (wfid, sha, tip, known)
        res = self._filter_cache.get(key)
        if res is None:
            res = self._filter_reason(wfid, name, sha, tip, known)
            if res.final:
                self._filter_cache[key] = res
        return res

    def push_filtered(self, wfid: str, tip: str) -> bool:
        """Whether the workflow's file at the tip puts a path filter this reads on ``push``."""
        trigger = self.push_trigger(wfid, tip)
        if trigger is None or not trigger.body:
            return False
        try:
            return push_paths(trigger.body) is not None or bool(workflow_filter(trigger.body, "push", "paths-ignore"))
        except UnsupportedPaths:
            return False

    # --- the named sources ---

    def _gate_checks(self, num: str) -> GateSignal | None:
        """``gate_checks <num> 0``, as ``tip_pr_head_verdict`` ran it: no wait, under this
        command's advisory list (BUILD_ADVISORY; the repository's advisory file under
        ``--advisory-red``, #659), its report captured and its stderr dropped. None where the
        shell's subshell ended without its trailer: the gate ended the command (a usage or
        configuration exit) -- or the repository's list could not be read. A refusal of the
        gate's own gh call (GhRefusedOwn) ends this command too, as it did."""
        advisory = self.knobs.advisory
        if self.repo_advisory:
            listed = self.repo_gate()
            if listed is None:
                return None
            advisory = listed.advisory
        gate = Gate(self.session, self.repo, self.gate_config, clock=self.clock, advisory=advisory)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                gate.check(num, 0)
        except GhRefusedOwn:
            raise
        except cli.Exit:
            return None
        line = next((ln[len("build signal "):] for ln in out.getvalue().split("\n")
                     if ln.startswith("build signal ")), "")
        return GateSignal(gate.verdict, line, gate.check_holds)

    def _tip_pr_head_proof(self, branch: str, sha: str, noun: str) -> TipPr | None:
        """The workflow-independent part of source (a), including failed or absent proof."""
        if not sha or not _HEX.fullmatch(sha):
            return TipPr("none", "there is no tip SHA to judge")
        doc = self.gh_json(["api", f"repos/{self.repo}/commits/{sha}"])
        if isinstance(doc, (GhFailed, GhUnanswered)):
            return None
        parents = alt(get(doc, "parents"), [])
        n = str(len(parents)) if isinstance(parents, (list, dict, str)) else "0"
        p1 = _field(alt(get(doc, "parents", 1, "sha"), "-"))
        email = _field(alt(get(doc, "commit", "committer", "email"), "-"))
        verified = _field(jq_raw(alt(get(doc, "commit", "verification", "verified"), False)))
        first = _first_parent_of(doc)
        s8 = sha[:8]
        if n != "2":
            return TipPr("none", f"{noun} {s8} is not a merge commit ({n} parent(s)), so no PR head's"
                         " run speaks for it")
        if email != "noreply@github.com" or verified != "true":
            return TipPr("none", f"{noun} {s8} is a merge commit GitHub did not make (committer {email},"
                         f" verified {verified}), so it may carry a resolution no PR head's run saw")
        pulls = self.gh_json(["api", f"repos/{self.repo}/commits/{sha}/pulls?per_page=100"])
        if isinstance(pulls, (GhFailed, GhUnanswered)) or not isinstance(pulls, list):
            return None
        prs = [(_field(jq_raw(get(p, "number"))), _field(alt(get(p, "head", "sha"), "-")),
                _field(alt(get(p, "base", "ref"), "-")))
               for p in pulls
               if get(p, "merged_at") is not None and get(p, "merge_commit_sha") == sha]
        if not prs:
            # GitHub made and signed this merge, yet no PR of this repository merged it: it was made
            # for a PR of another repository and pushed here (a fork staging the PRs of the one it
            # mirrors). That PR, and the integration records naming it, are that repository's.
            return TipPr("none", f"no single merged pull request has {noun} {s8} as its merge"
                         f" commit: GitHub made it, but no pull request of {self.repo} did, so if this"
                         " branch is pushed from another repository's, read that one, where the PR and"
                         " its records are")
        if len(prs) != 1:
            return TipPr("none", f"no single merged pull request has {noun} {s8} as its merge commit")
        num, head, bref = prs[0]
        if not _DIGITS.fullmatch(num):
            return None
        if head != p1 or bref != branch:
            return TipPr("none", f"PR #{num} merged as {noun} {s8}, but its head {head[:8]} is not the"
                         f" merge's second parent or it was merged into '{bref}', not '{branch}'")
        signal = self._gate(num)
        if signal is None:
            return None
        verdict: SourceVerdict
        match signal.verdict:
            case "green":
                verdict = "green"
            case "red" | "runred":
                verdict = "red"
            case "pending" | "unjudged":
                verdict = "pending"
            case "mixed" | "absent":
                verdict = "none"
            case _:
                return None
        h8 = head[:8]
        why = (f"PR #{num}'s head {h8}, which GitHub merged cleanly as {noun} {s8} (roll-forward rule):"
               f" {signal.line}")
        # The held runs the gate's report named under its line (#930): joined on, as the gate's own
        # heartbeat joins them, so every line that carries this source names the run, job and why.
        why = "; ".join([why, *(h.strip() for h in herestring_lines(signal.holds) if h)])
        return TipPr(verdict, why, num, head, first)

    def tip_pr_head_verdict(self, branch: str, sha: str, wants: Sequence[Want], *,
                            noun: str = "the tip",
                            proofs: dict[tuple[str, str, str], TipPr | None] | None = None) -> TipPr | None:
        """Source (a): a clean merge's head signal, then the requested workflows' own builds.
        ``proofs`` belongs to one _Round, shared by judge and interim; it remembers only the
        commit, /pulls and aggregate gate proof. Runs and jobs remain specific to each request.
        Callers outside a round read afresh. ``noun`` names the tip or a merge below it."""
        key = (branch, sha, noun)
        if proofs is None:
            proof = self._tip_pr_head_proof(branch, sha, noun)
        else:
            if key not in proofs:
                proofs[key] = self._tip_pr_head_proof(branch, sha, noun)
            proof = proofs[key]
        if proof is None or proof.verdict != "green" or not wants:
            return proof
        verdict, why, num, head, first = (proof.verdict, proof.why, proof.num, proof.head, proof.first)
        s8, h8 = sha[:8], head[:8]
        pages = self.gh_pages(["api", "--paginate",
                               f"repos/{self.repo}/actions/runs?head_sha={head}&per_page=100"])
        if isinstance(pages, (GhFailed, GhUnanswered)):
            return None
        runs = [
            (tsv(alt(get(r, "created_at"), "-")), jq_raw(alt(get(r, "id"), 0)),
             jq_raw(alt(get(r, "workflow_id"), 0)), tsv(alt(get(r, "status"), "-")),
             tsv(alt(get(r, "conclusion"), "pending")), jq_raw(alt(get(r, "run_attempt"), 0)))
            for page in pages for r in _items(get(page, "workflow_runs")) or []
        ]
        runs = newest_first(runs, lambda r: r[0], lambda r: r[1], lambda r: "\t".join(r))
        # Which jobs built nothing: the command's list, or under --advisory-red the repository's,
        # which also releases a run going or red only in jobs it names (#659).
        is_advisory: Callable[[str], bool] = self.is_advisory
        if self.repo_advisory:
            listed = self.advisory_jobs()
            if listed is None:
                return None
            is_advisory = listed
        unbuilt: list[str] = []
        rerun: list[str] = []
        released: list[str] = []
        stopped: list[str] = []
        for wid, wname in wants:
            row = next((r for r in runs if r[2] == wid), None)
            if row is not None and row[3] != "completed":
                if (hold := self.inflight_hold(row[1])) is not None:
                    rerun.append(f"{wname} (run {row[1]} held: {hold})" if hold else wname)
                    continue
                released.append(wname)
            elif row is not None and row[4] == "cancelled" and self.repo_advisory and self.stopped_hold(row[1]) is None:
                # The run in flight above, once ``merge`` cancelled it as moot (rerun.py's AFTER A
                # MERGE, #873): stopped in advisory jobs alone, so released by the same list.
                stopped.append(wname)
            else:
                concl = row[4] if row is not None else ""
                if concl != "success" or row is None:
                    if not (row is not None and self.repo_advisory and conclusion_class(concl) == "red"
                            and self.advisory_red(row[1], int(row[5]) if _DIGITS.fullmatch(row[5]) else 0)[0]):
                        unbuilt.append(f"{wname} ({concl or 'no run'})")
                        continue
            jobs = self.gh_pages(["api", "--paginate",
                                  f"repos/{self.repo}/actions/runs/{row[1]}/jobs?per_page=100"])
            if isinstance(jobs, (GhFailed, GhUnanswered)):
                return None
            built = False
            for page in jobs:
                for job in _items(get(page, "jobs")) or []:
                    jname = tsv(alt(get(job, "name"), "-"))
                    jconcl = tsv(alt(get(job, "conclusion"), "pending"))
                    if not jname or is_advisory(jname):
                        continue
                    if jconcl == "success":
                        built = True
            if not built:
                unbuilt.append(f"{wname} (no job succeeded)")
        if unbuilt:
            return TipPr("none", f"PR #{num}'s head {h8}, which GitHub merged cleanly as {noun} {s8},"
                         f" has no successful run of {', '.join(unbuilt)}: its green is about other"
                         " workflows", num, head)
        if rerun:
            return TipPr("pending", f"PR #{num}'s head {h8}, which GitHub merged cleanly as {noun} {s8},"
                         f" is being re-run by {', '.join(rerun)}", num, head)
        if released:
            why += (f" ({', '.join(released)} still running there only in jobs the repository's advisory"
                    " list names)")
        if stopped:
            why += (f" ({', '.join(stopped)} cancelled there only in jobs the repository's advisory"
                    " list names)")
        return TipPr(verdict, why, num, head, first)

    def named_source(self, branch: str, sha: str, wants: Sequence[Want], *,
                     proofs: dict[tuple[str, str, str], TipPr | None] | None = None) -> Source | None:
        """``tip_named_source``: (b) the integration records at the tip (``judged_at``), where they
        speak for every workflow wanted or are red, else (a). Nothing is remembered between rounds: a PR head's runs can be re-run."""
        rec = self.judged_at(sha)
        if rec is None:
            return None
        if rec.verdict == "red" or (rec.verdict == "green" and self.speaks_for(rec, wants)):
            return Source("green" if rec.verdict == "green" else "red", f"source (b): {rec.why}", rec.name)
        tp = self.tip_pr_head_verdict(branch, sha, wants, proofs=proofs)
        if tp is None:
            return None
        name = f"PR #{tp.num}'s head run (roll-forward rule)"
        if tp.verdict == "none":
            return Source(tp.verdict, f"{rec.why or f'no integration record judged the tip {sha[:8]}'}, and {tp.why}", name)
        return Source(tp.verdict, f"source (a): {tp.why}", name, tp.first)

    def legs_at(self, sha: str) -> integrationlegs.Legs | Literal["none"] | None:
        """The legs the commit declares, or None when that could not be read."""
        if sha in self._legs_cache:
            return self._legs_cache[sha]
        body = self.reads.workflow_body(integrationlegs.PATH, sha)
        legs: integrationlegs.Legs | Literal["none"]
        if body is None:
            if "HTTP 404" not in self.session.err_line() or not self.reads.absent_at(
                    integrationlegs.DIRECTORY, integrationlegs.LEAF, sha):
                return None
            legs = "none"
        else:
            read = integrationlegs.parse(body)
            if isinstance(read, str):
                fail(3, f"{self.repo} at {sha[:8]}: {read}; what judges that commit is UNKNOWN, which is NOT 'green'.")
            legs = read
        self._legs_cache[sha] = legs
        return legs

    def judged_at(self, sha: str, noun: str = "the tip") -> Judged | None:
        """What the integration records say of the commit (THE INTEGRATION LEGS), or None when the
        legs it declares could not be read."""
        at = [r for r in self.records if r.sha == sha]
        if not at:
            return Judged("none")
        legs = self.legs_at(sha)
        if legs is None:
            return None
        # Oldest first and a red after a pass of the same time, so the last of each leg stands.
        at.sort(key=lambda r: (r.when.encode("utf-8", "surrogateescape"), r.verdict != "pass",
                               r.line().encode("utf-8", "surrogateescape")))
        newest = {r.leg: r for r in at}
        workflow = "" if legs == "none" else legs.workflow
        reds = [r for r in at if newest[r.leg] is r and r.verdict != "pass"]
        if reds:
            rec = reds[-1]
            return Judged("red", f"integration record {rec.said}", f"integration record {rec.said} judged"
                          f" {noun} {sha[:8]} and concluded {rec.verdict} ({rec.when})", workflow)
        wanted = [""] if legs == "none" else list(legs.commands)
        missing = [leg for leg in wanted if leg not in newest]
        if missing:
            return Judged("none", why=f"no integration record judged {noun} {sha[:8]} for its leg(s) {', '.join(missing)}"
                          if legs != "none" else "", workflow=workflow)
        passed = [newest[leg] for leg in wanted]
        name = ("integration legs " if workflow else "integration record ") + ", ".join(r.said for r in passed)
        return Judged("green", name, f"{name} judged {noun} {sha[:8]} and concluded pass"
                      f" ({', '.join(r.when for r in passed)})", workflow)

    def speaks_for(self, judged: Judged, wants: Iterable[Want]) -> bool:
        """Whether the records' verdict is about each of these workflows."""
        paths = {wid: path for wid, path, _ in self._listed}
        return not judged.workflow or all(paths.get(wid) == judged.workflow for wid, _ in wants)

    # --- the interim's chain (#1016) ---

    def first_parent(self, sha: str) -> str | None:
        """The commit's first parent: "" at a root commit, None when the read failed or its
        answer is not a parent list whose first entry is a full SHA (unknown, never a root)."""
        doc = self.gh_json(["api", f"repos/{self.repo}/commits/{sha}"])
        if isinstance(doc, (GhFailed, GhUnanswered)):
            return None
        return _first_parent_of(doc)

    def runs_at(self, sha: str, ebranch: str) -> list[RunRow] | None:
        """Every push run on the branch at this commit, every workflow, every page: None when a
        page could not be read or is not a runs page (an incomplete list is never "no red")."""
        pages = self.gh_pages(["api", "--paginate", f"repos/{self.repo}/actions/runs?head_sha={sha}"
                               f"&event=push&branch={ebranch}&per_page=100"])
        if isinstance(pages, (GhFailed, GhUnanswered)):
            return None
        rows: list[RunRow] = []
        for page in pages:
            items = _items(get(page, "workflow_runs"))
            if items is None:
                return None
            rows.extend(self.push_rows(items))
        return rows

    # --- the interim's deeper read ---

    def older_runs(self, wid: str, ebranch: str, tip: str) -> tuple[list[RunRow], str, RunRow | None] | None:
        """The hundred-deep read before an interim (ludics-lite#533): the runs at another commit
        that have not completed, the newest JUDGED conclusion among them ("none"), and that run
        (for ``--advisory-red``'s jobs read)."""
        doc = self.gh_json(["api", f"repos/{self.repo}/actions/workflows/{wid}/runs"
                            f"?branch={ebranch}&event=push&per_page=100"])
        if isinstance(doc, (GhFailed, GhUnanswered)):
            return None
        runs = _items(get(doc, "workflow_runs"))
        if runs is None:
            return None
        self.push_rows(runs)
        others = [r for r in runs if get(r, "head_sha") != tip]
        # `sort_by(.created_at, .id) | reverse`: a stable ascending sort, then the whole list
        # reversed -- ties come out in the reverse of the feed's order, as jq's do.
        others.sort(key=lambda r: (_jq_order(get(r, "created_at")), _jq_order(get(r, "id"))))
        others.reverse()
        unfinished = [_run_row(r) for r in others if get(r, "status") != "completed"]
        judged = next((r for r in others
                       if get(r, "status") == "completed" and get(r, "conclusion") in _JUDGED), None)
        if judged is None:
            return unfinished, "none", None
        return unfinished, jq_raw(get(judged, "conclusion")), _run_row(judged)


@dataclass(frozen=True)
class _Seen:
    """A workflow's newest judged run as an earlier round of the wait read it: its order key
    (creation time, then id) and what names it in a note."""

    key: tuple[float, int]
    run_id: str
    sha: str
    attempt: int


def _row_key(r: RunRow) -> tuple[float, int] | None:
    """A run's place in the branch's history: its creation time, a same-second tie to the higher
    id. None when the time does not parse, which no comparison is made on."""
    at = iso_seconds(r.created_at)
    if at is None:
        return None
    return (at, int(r.run_id) if _DIGITS.fullmatch(r.run_id) else 0)


# How many settles' pages the state directory keeps (ludics-lite#550): the newest, by their time.
KEPT_PAGES = 20
_KEPT_NAME = re.compile(r"([0-9]+)\.[0-9]+\..*\.txt")


def _field(value: Json) -> str:
    """The shell's ``map(if type == "string" and length > 0 then . else "-" end) | @tsv``."""
    return tsv(value) if isinstance(value, str) and value else "-"


def _jq_order(value: Json) -> tuple[int, float | str]:
    """jq's sort order: null < false < true < numbers < strings < arrays < objects."""
    if value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (2 if value else 1, 0)
    if isinstance(value, (int, float)):
        return (3, float(value))
    if isinstance(value, str):
        return (4, value)
    return (5 if isinstance(value, list) else 6, _json_text(value))


# --- --last-green: the attribution step's lower end (ludics-lite#602) ------------------------------
# The integration loop's attribute step reads `git log --first-parent <last green>..<red tip>`
# and, when that is ambiguous, bisects the same endpoints. "The newest successful push run" is
# the wrong last green once a merge lands during the rerun and goes green: that run is a
# DESCENDANT of the red tip, the range comes out empty, and `git bisect` refuses the endpoints.
# So the last green is the NEAREST commit below the red tip on its first-parent chain that a
# green judged, and this computes it rather than leaving it to a pasted pipeline.
#
# BOUNDARY, fail closed. It reads, and believes, only these: in runs mode, each workflow's push
# runs on the branch AT the red SHA (a workflow none of whose runs there concluded red -- failure,
# timed_out, startup_failure -- is not attributed), and that workflow's push runs on the branch
# that concluded `success` and were created before the earliest such red run (one page of 100,
# the issue's "created before the red run"); with --greens, the 40-hex SHAs the file lists, every
# line validated before any is believed; and the red SHA's first parents, one Git-database
# commit read per step, at most LAST_GREEN_DEPTH steps. It does not read job lines, the advisory
# list (a red run is a red run here: the coordinator is attributing it, not gating on it), the
# workflow files, merged PR heads or the integration records file. A read that fails is exit 3
# with nothing on stdout, never a shorter walk; no candidate on the chain within the bound is exit
# 4, never the newest candidate off it (a SHA is printed only for a workflow it was found for).
LAST_GREEN_DEPTH = 300
_FULL_SHA = re.compile(r"[0-9a-f]{40}")


def _first_parent_of(doc: Json) -> str | None:
    """A commit read's first parent, by ``Base.first_parent``'s rule: "" at a root commit, None
    when the answer is not a parent list whose first entry is a full SHA."""
    parents = _items(get(doc, "parents"))
    if parents is None:
        return None
    if not parents:
        return ""
    first = jq_raw(get(parents[0], "sha"))
    return first if _FULL_SHA.fullmatch(first) else None
_ISO_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def load_greens(path: str) -> list[str]:
    """The ``--greens`` file (``-`` is stdin): one full SHA per line, blank lines skipped. Any
    other line refuses the whole file (exit 2), never skipped."""
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            with open(path, "rb") as handle:
                text = proc.decode(handle.read())
    except OSError:
        die(f"base: --greens: cannot read '{path}'")
    shas: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        if not _FULL_SHA.fullmatch(line):
            die(f"base: --greens: a line is not a full lowercase SHA: {shell_quote(line)}")
        shas.append(line)
    return shas


class FirstParents:
    """The red SHA's first-parent chain below it, read lazily and shared by every workflow."""

    def __init__(self, base: Base, red: str) -> None:
        self.b = base
        self.chain: list[str] = []
        self.cur = red
        self.root = False

    def _parent(self, sha: str) -> str:
        """The first parent, "" at a root commit; a failed or malformed read is exit 3."""
        doc = self.b.gh_json(["api", f"repos/{self.b.repo}/git/commits/{sha}"])
        parents = None if isinstance(doc, (GhFailed, GhUnanswered)) else _items(get(doc, "parents"))
        if parents is None:
            fail(3, f"base: --last-green: could not read the parents of {sha[:8]}"
                 f" ({self.b.err_line()}) -- the last green is UNKNOWN, not absent.")
        if not parents:
            return ""
        first = jq_raw(get(parents[0], "sha"))
        if not _FULL_SHA.fullmatch(first):
            fail(3, f"base: --last-green: the first parent of {sha[:8]} is not a SHA -- the last"
                 " green is UNKNOWN.")
        return first

    def nearest(self, candidates: set[str]) -> tuple[str, int] | None:
        """The nearest chain commit in ``candidates`` and how many first-parent steps below the
        red SHA it is, or None when the chain ended or the bound was reached first."""
        for depth, sha in enumerate(self.chain, 1):
            if sha in candidates:
                return sha, depth
        while not self.root and len(self.chain) < LAST_GREEN_DEPTH:
            parent = self._parent(self.cur)
            if not parent:
                self.root = True
                break
            self.chain.append(parent)
            self.cur = parent
            if parent in candidates:
                return parent, len(self.chain)
        return None

    def why_none(self) -> str:
        return ("the chain reached its root commit" if self.root
                else f"none within {LAST_GREEN_DEPTH} first-parent commits")


def last_green(b: Base, branch: str, red: str, greens: Sequence[str] | None) -> int:
    """``base --last-green <red sha>``: 0 every red workflow's last green found, 4 one has none."""
    chain = FirstParents(b, red)
    if greens is not None:
        if not set(greens) - {red}:
            # Nothing to look for: the walk would read 300 parents to find nothing (a GPU loop with
            # no marked pass yet), and a failed read on the way would say UNKNOWN for a known none.
            print(f"{b.repo}: no last green below {red[:8]}: no SHA was given but the red tip's own")
            return 4
        found = chain.nearest(set(greens) - {red})
        if found is None:
            print(f"{b.repo}: no last green below {red[:8]} among the {len(greens)} SHA(s) given:"
                  f" {chain.why_none()}")
            return 4
        sha, depth = found
        print(f"{b.repo}: last green {sha}, {depth} first-parent commit(s) below the red tip"
              f" {red[:8]} (of the {len(greens)} SHA(s) given)")
        return 0
    ebranch = encode_ref(branch)
    wants = b.workflow_list(active_only=False)
    if wants is None:
        fail(3, f"base: --last-green: could not list {b.repo}'s workflows ({b.err_line()}) -- the"
             " last green is UNKNOWN.")
    reds: list[tuple[str, str, RunRow]] = []
    for wid, name in wants:
        page = b.gh_json(["api", f"repos/{b.repo}/actions/workflows/{wid}/runs"
                          f"?branch={ebranch}&event=push&head_sha={red}&per_page=100"])
        items = None if isinstance(page, (GhFailed, GhUnanswered)) else _items(get(page, "workflow_runs"))
        if items is None:
            fail(3, f"base: --last-green: could not read {name}'s push runs at {red[:8]}"
                 f" ({b.err_line()}) -- the last green is UNKNOWN.")
        red_rows = [r for r in map(_run_row, items)
                    if r.head_sha == red and r.status == "completed" and conclusion_class(r.conclusion) == "red"]
        if red_rows:
            reds.append((wid, name, min(red_rows, key=lambda r: r.created_at)))
    if not reds:
        print(f"{b.repo} {branch}: no push run at {red[:8]} concluded red, so there is nothing to"
              " attribute (a rerun that passed was a flake; or check the SHA)")
        return 4
    # Buffered: a later workflow's failed read ends the command with 3 and NO line (Codex review).
    rc = 0
    lines: list[str] = []
    for wid, name, red_run in reds:
        if not _ISO_UTC.fullmatch(red_run.created_at):
            fail(3, f"base: --last-green: {name}'s red run {red_run.run_id} has no readable creation"
                 f" time ({shell_quote(red_run.created_at)}) -- the last green is UNKNOWN.")
        page = b.gh_json(["api", f"repos/{b.repo}/actions/workflows/{wid}/runs?branch={ebranch}"
                          f"&event=push&status=success&created=%3C{red_run.created_at}&per_page=100"])
        items = None if isinstance(page, (GhFailed, GhUnanswered)) else _items(get(page, "workflow_runs"))
        if items is None:
            fail(3, f"base: --last-green: could not read {name}'s successful push runs"
                 f" ({b.err_line()}) -- the last green is UNKNOWN.")
        greens_of: dict[str, RunRow] = {}
        for r in map(_run_row, items):
            # The page is the server's filter; what it answered is checked, not trusted.
            if (r.conclusion == "success" and _ISO_UTC.fullmatch(r.created_at)
                    and r.created_at < red_run.created_at and r.head_sha != red
                    and r.head_sha not in greens_of):
                greens_of[r.head_sha] = r
        found = chain.nearest(set(greens_of))
        if found is None:
            lines.append(f"{b.repo} {branch}: no last green for {name} below {red[:8]} (red run"
                         f" {red_run.run_id}, created {red_run.created_at}) among {len(greens_of)}"
                         f" successful push run(s) created before it: {chain.why_none()}")
            rc = 4
            continue
        sha, depth = found
        green = greens_of[sha]
        lines.append(f"{b.repo} {branch}: last green for {name}: {sha} (run {green.run_id}, created"
                     f" {green.created_at}), {depth} first-parent commit(s) below the red tip {red[:8]}"
                     f" (red run {red_run.run_id}, created {red_run.created_at})")
    for line in lines:
        print(line)
    return rc


# --- the command ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Args:
    repo: str
    branch: str
    wait_for: int
    interim: bool
    records: str
    advisory_red: str = ""
    last_green: str = ""
    greens: str = ""
    snapshot: bool = False


def advisory_red_refusal(path: str) -> str:
    """Why ``--advisory-red``'s file may not be written, or "" (#704; the module docstring has
    the allowlist and its boundary). The work tree is asked first: it is the incident's reason."""
    d = os.path.dirname(os.path.realpath(path))
    while True:
        try:
            os.lstat(os.path.join(d, ".git"))
            return f"it is inside the git work tree at {shell_quote(d)}"
        except FileNotFoundError:
            pass
        except OSError as e:
            return f"{shell_quote(d)} cannot be examined for a .git entry ({e.strerror})"
        up = os.path.dirname(d)
        if up == d:
            break
        d = up
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return ""
    except OSError as e:
        return f"it cannot be examined ({e.strerror})"
    if not stat.S_ISREG(st.st_mode):
        return "it exists and is not a regular file"
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        return f"it exists and cannot be read ({e.strerror})"
    except UnicodeDecodeError:
        return "it exists and is not UTF-8 text, which this flag never wrote"
    if text.strip():
        try:
            doc: object = json.loads(text)
        except ValueError:
            doc = None
        if not isinstance(doc, list):
            return "it exists and holds something other than a JSON array, which this flag never wrote"
    return ""


def positional_target(words: Sequence[str], repo: str, repo_flag: bool) -> tuple[str, str]:
    """``(repo, branch)`` from ``base``'s words that are not options, ``[owner/name] [branch]`` in
    either order (#1526). ``repo`` is the configured one ("" for none), and ``repo_flag`` says
    whether it was given as ``--repo`` (an explicit target) or comes from ``REPO=`` in the
    environment (a session default, which a word overrides, as ``run watch`` treats it).

    A branch carries slashes too (``claude/...``, ludics-lite ffefd9a), so a slash alone does not
    make a word the repository. BOUNDARY, by word count and position, and nothing else is read
    into a word (no read asks GitHub which one a word is):
    - none: the configured repo, the default branch;
    - one: after ``--repo``, the branch, whatever it is called, even a slashed one or one that
      spells the repo: the fleet-worker gate's ``--repo <r> base <branch>``. Otherwise a slashed
      word is the repository, its default branch (``REPO=x/y base o/r`` reads o/r), and an
      unslashed one is the branch. So under ``REPO=`` alone a lone slashed BRANCH is read as a
      repository, and where a repository by that name exists the command returns ITS verdict
      (a word spelling ``REPO=`` itself returns that repository's default branch's), with
      nothing to say a branch was meant. The spelling for a slashed branch is
      ``pr-review.sh --repo x/y base o/r``, or the repository beside it (``base x/y o/r``);
    - two: the first slashed word names the repository, by position alone, and the other word is
      the branch; two words with no slash are two branches, refused;
    - three or more: refused.
    A repository word that disagrees with ``--repo`` (compared case-blind, as GitHub names compare)
    is refused before any read: the two are explicit targets, and reading either one would hand
    back a verdict about a repository the other spelling did not mean. Against ``REPO=`` the word
    wins: the caller named it in this command."""
    if len(words) > 2:
        die(f"base: takes at most [owner/name] [branch], got {len(words)} words:"
            f" {' '.join(shell_quote(w) for w in words)}")
    named = ""
    branch = ""
    if len(words) == 1:
        word = words[0]
        if "/" in word and not (repo and repo_flag):
            named = word
        else:
            branch = word
    elif len(words) == 2:
        slashed = [k for k, w in enumerate(words) if "/" in w]
        if not slashed:
            die(f"base: {shell_quote(words[0])} and {shell_quote(words[1])} are two branches;"
                " name one, with the repository as owner/name")
        named, branch = words[slashed[0]], words[1 - slashed[0]]
    if repo_flag and repos_disagree(named, repo):
        die(f"base: {shell_quote(named)} names the repository and --repo names {shell_quote(repo)},"
            " two explicit targets that disagree; name the repo once.")
    return (named or repo), branch


def parse_args(args: Sequence[str], repo: str, knobs: Knobs, *, repo_flag: bool = True) -> Args:
    """The shell's parse, in its case order, with the words that are not options read by
    ``positional_target``. ``repo`` is ``--repo``'s, or ``REPO=``'s when ``repo_flag`` is false."""
    interim = False
    snapshot = False
    records = ""
    advisory_red = ""
    last_green_red = ""
    greens = ""
    waited = False
    words: list[str] = []
    wait_text = "0"
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--snapshot":
            snapshot = True
        elif arg == "--interim":
            interim = True
        elif arg == "--integration-records":
            if i + 1 >= len(args):
                die("base: --integration-records takes a file")
            records = args[i + 1]
            i += 1
        elif arg.startswith("--integration-records="):
            records = arg[len("--integration-records="):]
        elif arg == "--advisory-red":
            if i + 1 >= len(args) or not args[i + 1]:
                die("base: --advisory-red takes a file")
            advisory_red = args[i + 1]
            i += 1
        elif arg.startswith("--advisory-red="):
            advisory_red = arg[len("--advisory-red="):]
            if not advisory_red:
                die("base: --advisory-red takes a file")
        elif arg in ("--last-green", "--greens") or arg.startswith(("--last-green=", "--greens=")):
            name, eq, value = arg.partition("=")
            if not eq:
                if i + 1 >= len(args):
                    die(f"base: {name} takes a value")
                value = args[i + 1]
                i += 1
            if name == "--last-green":
                if not _FULL_SHA.fullmatch(value):
                    die(f"base: --last-green takes the red tip's full lowercase SHA, got {shell_quote(value)}")
                last_green_red = value
            else:
                if not value:
                    die("base: --greens takes a file, or - for stdin")
                greens = value
        elif arg == "--wait":
            wait_text = str(knobs.checks_wait)
            waited = True
        elif arg.startswith("--wait="):
            wait_text = arg[len("--wait="):]
            waited = True
        elif arg.startswith("-"):
            die(f"base: unknown option '{arg}'")
        else:
            words.append(arg)
        i += 1
    repo, branch = positional_target(words, repo, repo_flag)
    if not _DIGITS.fullmatch(wait_text):
        die(f"base: --wait takes seconds, got '{wait_text}'")
    if snapshot and int(wait_text) != 0:
        die("base: --snapshot cannot be combined with a positive --wait")
    if greens and not last_green_red:
        die("base: --greens is --last-green's candidate list; name the red tip with --last-green <sha>")
    if last_green_red and (waited or snapshot or interim or records or advisory_red):
        die("base: --last-green is a lookup, not a verdict: it takes none of --wait, --interim,"
            " --integration-records, --advisory-red (a local loop's pass records go in as --greens)")
    return Args(repo, branch, int(wait_text), interim, records, advisory_red, last_green_red, greens, snapshot)


def run(session: GhSession, args: list[str], *, clock: Clock | FuncClock | None = None,
        gate: GateRunner | None = None, env: Mapping[str, str] | None = None) -> int:
    environ = os.environ if env is None else env
    knobs = load_knobs(environ)
    parsed = parse_args(args, session.config.repo, knobs, repo_flag=session.config.repo_flag)
    if parsed.advisory_red and (why := advisory_red_refusal(parsed.advisory_red)):
        die(f"base: --advisory-red names the file base WRITES (the advisory reds it discounted, as a"
            f" JSON array), never the advisory list it reads; refusing {shell_quote(parsed.advisory_red)}:"
            f" {why}. Pass a scratch file outside any checkout (the fleet-worker gate stages its own).")
    records = load_records(parsed.records) if parsed.records else []
    grace, interval = knobs.absent_grace, knobs.checks_interval
    wait_for = parsed.wait_for
    # A --wait sized to outlive the grace but not by a whole poll interval is warned about
    # (ludics-lite#175). Not a refusal: such a wait can still settle.
    if grace > 0 and grace < wait_for < grace + interval:
        warn(f"base: --wait={wait_for} is inside the {grace}s absence grace's own round",
             f"(SHIP_PR_BASE_ABSENT_GRACE={grace}, SHIP_PR_CHECKS_INTERVAL={interval}).",
             "That leaves less than one poll interval of margin after the grace, and a tip that moves",
             "restamps the grace, which can use the margin up. Size it from the two knobs instead:",
             f"--wait={grace + interval} or more (ludics-lite#175).")
    # A standing quota hold is exit 3 from the resolution itself (repo_from_cwd), never a guess.
    repo = parsed.repo or repo_from_cwd(budget=session.budget) or ""
    if not repo:
        die("base: name the repo — `base owner/name [branch]`, --repo, or REPO=.",
            "cwd inference only works from a checkout, and not from a background shell.")
    base = Base(session, knobs, repo, clock=clock, gate_config=load_gate_config(environ), gate=gate,
                records=records, repo_advisory=bool(parsed.advisory_red))
    if parsed.last_green:
        greens = load_greens(parsed.greens) if parsed.greens else None
        branch = parsed.branch
        if greens is None and not branch:
            doc = base.gh_json(["api", f"repos/{repo}"])
            branch = "" if isinstance(doc, (GhFailed, GhUnanswered)) else jq_raw(get(doc, "default_branch"))
            if not branch:
                fail(3, f"could not read {repo}'s default branch ({base.err_line()}) -- the last green"
                     " is UNKNOWN.")
        return last_green(base, branch, parsed.last_green, greens)
    return Wait(base, parsed, records).run()


class Wait:
    """``cmd_base``'s loop: one round per tip read, until a break or, without --wait, once."""

    def __init__(self, base: Base, args: Args, records: Sequence[Record]) -> None:
        self.b = base
        self.args = args
        self.records = list(records)
        self.repo = base.repo
        self.branch = args.branch
        self.ebranch = ""
        self.wf: list[Want] | None = None
        self.last_tip = ""
        self.allruns: list[RunRow] = []
        self.rerounds = 0
        self.interim_name = ""
        self.interim_why = ""
        # The interim's chain below the tip, newest first (#1016): empty when no older run held it.
        self.interim_links: list[Link] = []
        self.pushless_name = ""
        # What the earlier rounds of this wait saw (ludics-lite#550): each workflow's newest judged
        # run, and the runs each workflow had at a tip.
        self.judged_seen: dict[str, _Seen] = {}
        self.tip_seen: dict[tuple[str, str], set[str]] = {}
        self.attempts_seen: dict[tuple[str, str], int] = {}

    def tip_read(self) -> str:
        return self.b.tip_sha(self.ebranch)

    def tip_stands(self, rnd: _Round, tip: str) -> bool:
        """Whether the branch is still at ``tip`` as the round is about to settle; where it is not, the round says so."""
        now = self.tip_read()
        rnd.left = "" if now == tip else f"the tip moved to {now[:8]} while it was read" if now else "the tip could not be read again"
        return now == tip

    def run(self) -> int:
        b, repo = self.b, self.repo
        knobs = b.knobs
        grace, wait_for = knobs.absent_grace, self.args.wait_for
        started = b.clock.now()
        # A --wait is the branch's observer in the polling budget (ludics-lite#551): it waits a
        # quota hold out within its ceiling from its first read (the default branch's, when none is
        # named), and it is one per branch, refused before it reads the runs.
        budget = b.session.budget
        if wait_for > 0 and budget is not None:
            budget.wait_from = started
            budget.wait_until = started + wait_for
        if not self.branch:
            doc = b.gh_json(["api", f"repos/{repo}"])
            branch = "" if isinstance(doc, (GhFailed, GhUnanswered)) else jq_raw(get(doc, "default_branch"))
            if not branch:
                fail(3, f"could not read {repo}'s default branch", f"({b.err_line()}) — the base's health"
                     " is UNKNOWN, which is not 'fine'.")
            self.branch = branch
        branch = self.branch
        self.ebranch = encode_ref(branch)
        if wait_for > 0 and budget is not None:
            budget.base_claim(repo, branch)
        cap = budget.build_cap if budget is not None else knobs.checks_interval
        last_sig = ""
        last_pause: int | None = None
        beat = grace_from = started
        waited_note = ""
        no_tip_verdict = False
        interim_green = False
        rnd = _Round()
        tip = ""
        while True:
            rnd = _Round()
            refusal = ""
            # A round that waits a quota hold out between its reads is two moments, not one: what it
            # read before the hold may have moved by its end. No verdict is taken from such a round;
            # it is read again whole (``held_over``), as the checks gate does.
            if budget is not None:
                budget.waited = False
            # Re-read every round: a push during the wait moves the goal with it.
            tip = self.tip_read()
            if not tip and (wait_for != 0 or self.args.snapshot):
                fail(3, f"could not read {repo} {branch}'s tip ({b.err_line()}) — base --wait cannot know",
                     "which commit needs the verdict. This is UNKNOWN, not green: retry.")
            # The workflow list is re-read whenever the observed tip moves: a sibling merge can ADD
            # a workflow, and a stale list would never query it.
            if tip != self.last_tip or not self.wf:
                self.wf = b.workflow_list()
                if self.wf is None:
                    fail(3, f"could not read {repo}'s workflow list ({b.err_line()});",
                         "the base's health is UNKNOWN, which is NOT 'green'.")
            # The clock the interim's newcomer hold ages the tip on: taken BEFORE the reads, so an
            # age measured on it can only come out short, which holds longer, never less.
            snap_at = b.clock.now()
            raw = self.read_runs(rnd)
            self.consistency(rnd, tip)
            if not raw:
                rnd.uncovered = 1
            else:
                self.allruns = raw
                self.judge(rnd, tip, raw, snap_at)
            if rnd.inconsistent:
                rnd.out += ("           (this round's runs page contradicts an earlier round's: "
                            + "; ".join(rnd.inconsistent)
                            + " — a stale read, so nothing is settled on it; read again, ludics-lite#550)\n")
            # An interim green rests on the page as much as a settle does: none on a stale one.
            if (self.args.interim or rnd.moved) and not rnd.inconsistent:
                outcome = "reround" if rnd.moved and self.rerounds < 2 else self.interim(rnd, tip, snap_at)
                if outcome == "green":
                    interim_green = True
                elif outcome == "reround":
                    self.rerounds += 1
                    if tip != self.last_tip:
                        if self.last_tip:
                            grace_from = b.clock.now()
                        self.last_tip = tip
                    continue
            if interim_green:
                if self.held_over():
                    interim_green = False
                    continue
                break
            if wait_for <= 0 and not self.args.snapshot:
                # Nothing here waits on them: read for the report's ``off-branch`` lines alone.
                for wid, _ in rnd.norun_ids if tip else []:
                    b.push_trigger(wid, tip)
                break
            # Only a red AT THE TIP ends the wait early, and only once the tip is confirmed.
            if rnd.red_at_tip > 0 and self.tip_stands(rnd, tip):
                if self.held_over():
                    continue
                break
            now = b.clock.now()
            # The grace runs from the last time the tip MOVED; the first observation does not
            # restamp it (ludics-lite#156).
            if tip != self.last_tip:
                if self.last_tip:
                    grace_from = now
                self.last_tip = tip
            if rnd.inconsistent:
                # Only a red AT THE TIP (above) and the ceiling (below) end a wait on a round whose
                # page contradicts an earlier one: a stale page can hide the tip's run, and every
                # settle here reads what the page does NOT hold as an answer (ludics-lite#550).
                pass
            elif rnd.inflight == 0 and rnd.uncovered == 0 and not rnd.src_pending:
                # A listed workflow with no push run on the branch: dispatch-only, or one the tip
                # just added -- held until the tip has had that newcomer's creation window.
                hold = False
                if rnd.norun > 0:
                    seen = ""
                    for f in rnd.folded:
                        if f.csha == tip and f.cwhen > seen:
                            seen = f.cwhen
                    age = age_of(seen, b.clock.time())
                    if age is not None and age < grace and (
                            owing := [shell_quote(n) for wid, n in rnd.norun_ids if not b.off_branch(wid, tip)]):
                        hold = True
                        rnd.held_until(now + grace - age)
                        rnd.exact = ", ".join(owing)
                        refusal = (f"{rnd.exact}: no push run on {branch} yet, and the tip is {age}s old, inside the {grace}s"
                                   " window a first run may still appear in")
                pushless = "" if hold else self.never_on_push(rnd, tip)
                if not hold and self.tip_stands(rnd, tip):
                    if self.held_over():
                        continue
                    if rnd.norun > 0:
                        # Settled over a workflow's ABSENCE from the branch: its empty page is
                        # evidence the way an uncovered tip's is (ludics-lite#550).
                        self.keep_pages(rnd, tip, f"(settled with no push run on {branch} for"
                                        f" {', '.join(n for _, n in rnd.norun_ids)})")
                    rnd.never = pushless
                    break
            elif (rnd.uncovered > 0 and rnd.tip_unjudged == 0 and rnd.inflight == 0
                  and not rnd.src_pending):
                settle_why = ""
                window = self.first_run_window(tip, snap_at)
                proof = self.newcomer(rnd, tip, window) or b.tip_filtered(
                    rnd.unrun, branch, tip, Known(frozenset(rnd.judged), self.ebranch, not window, rnd.pages))
                refusal, rnd.exact = proof.refusal, proof.waits
                if proof.proven:
                    settle_why = (
                        "(every commit on the first-parent path from the judged commit up to the tip"
                        f" changes only paths {proof.why}, so no run for it is"
                        " coming — the verdicts above are about the commit each line names)" if proof.why else
                        "(a manual run judged the tip itself, on the line below)")
                elif now - grace_from >= grace and not self.args.snapshot:
                    settle_why = (f"(waited {(now - started) // 60} min: no run for the tip appeared and"
                                  " none is in flight for it — the verdicts above may trail it)")
                else:
                    rnd.held_until(grace_from + grace)
                pushless = self.never_on_push(rnd, tip) if settle_why else ""
                # The settle accepts verdicts about an OLDER commit: confirm the tip first.
                if settle_why and self.tip_stands(rnd, tip):
                    if self.held_over():
                        continue
                    if refusal:
                        rnd.out += f"           ({refusal})\n"
                    rnd.out += proof.manual
                    rnd.never = pushless
                    waited_note = settle_why
                    self.keep_pages(rnd, tip, settle_why)
                    break
            elif rnd.inflight == 0 and rnd.nogo_at_tip > 0:
                if now - grace_from >= grace:
                    waited_note = ("(the tip's newest run completed stopped-not-judged and no replacement"
                                   " appeared within the grace — NOT absence and NOT a verdict: re-run the"
                                   " workflow; a cancelled run's note names the command)")
                    no_tip_verdict = True
                    break
                rnd.held_until(grace_from + grace)
            if not now - started < wait_for:
                if self.args.snapshot:
                    detail = "".join(f"; {x}" for x in (rnd.held, refusal) if x)
                    waited_note = f"(snapshot: no admission proof for the tip{detail}; not polling)"
                else:
                    if refusal:
                        rnd.out += f"           ({refusal})\n"
                    waited_note = (f"(--wait ceiling of {wait_for // 60} min reached with a run still"
                                   " unfinished or the tip unjudged — NOT a verdict for the tip)")
                no_tip_verdict = True
                break
            if now - beat >= knobs.checks_heartbeat:
                warn(f"still waiting on {repo} {branch}: {rnd.inflight} run(s) in flight,"
                     f" {rnd.uncovered} workflow(s)",
                     f"not yet judged at the tip, after {(now - started) // 60} min")
                beat = now
            # The budget's pause: the interval after a round that saw the branch move (its tip, its
            # runs, what the round made of them), doubling toward the build cap while it sits still,
            # and capped at what is left of the ceiling, and of the first grace to end (``held_until``).
            sig = "|".join((
                tip, str(rnd.red), str(rnd.pend), str(rnd.inflight), str(rnd.uncovered),
                str(rnd.red_at_tip), str(rnd.nogo_at_tip), str(rnd.norun), str(rnd.tip_unjudged),
                " ".join(f"{r.run_id}:{r.status}:{r.conclusion}" for r in raw),
            ))
            sleep_for = pause(knobs.checks_interval, cap, last_pause, sig != last_sig)
            last_sig = sig
            last_pause = sleep_for
            remaining = started + wait_for - now
            if rnd.grace_ends is not None:
                remaining = min(remaining, max(0, rnd.grace_ends - b.clock.now()))
            sleep_for_poll(
                b.clock, min(sleep_for, remaining), backed_off=sleep_for > knobs.checks_interval,
                subject=f"base {shlex.quote(repo)} {shlex.quote(branch)}",
                reason="push CI is in flight" if rnd.inflight else "waiting for a verdict at the tip",
            )
        return self.report(rnd, tip, waited_note, no_tip_verdict, interim_green)

    def held_over(self) -> bool:
        """Whether a read of this round waited a quota hold out (``Budget.waited``): its pages
        are then older than its end, and the round is read again rather than settled on."""
        budget = self.b.session.budget
        if budget is None or not budget.waited:
            return False
        warn("a quota hold was waited out inside this round's reads; reading the round again")
        return True

    def read_runs(self, rnd: _Round) -> list[RunRow]:
        """Each listed non-advisory workflow's push runs on the branch, a page of ten, each ordered
        newest first. A full page with no GREEN row is read a hundred deep: one that judged nothing
        (ludics-lite#535), whose verdict is below it, and one red to its end, whose streak's floor
        is (#403's port-time item from #546), so ``red_detail`` can say where the red starts."""
        b, repo, branch = self.b, self.repo, self.branch
        raw: list[RunRow] = []
        for wid, wname in self.wf or []:
            if not wid or b.is_advisory(wname):
                continue
            rows = b.runs_page(wid, self.ebranch, 10, rnd.pages)
            if rows is None:
                fail(3, f"could not read {repo}'s '{wname}' runs on {branch}",
                     f"({b.err_line()}); the base's health is UNKNOWN, which is NOT 'green'.")
            if len(rows) >= 10 and not page_green(rows):
                deeper = b.runs_page(wid, self.ebranch, 100, rnd.pages)
                stale = _deeper_stale(rows, deeper) if deeper is not None else []
                if stale:
                    # The deeper read is a second moment, and it can be the staler one: a run the
                    # first page holds is missing from it, or reads there at an earlier attempt or
                    # unfinished. Keep the first page's verdicts and settle nothing on this round.
                    rnd.inconsistent.extend(f"{wname}'s {why}" for why in stale)
                    rnd.open.append(wname)
                elif deeper is not None:
                    rows = deeper
                elif not page_judged(rows):
                    fail(3, f"could not read {repo}'s '{wname}' runs on {branch} past its newest ten,",
                         f"none of which judged it ({b.err_line()}); the base's health is UNKNOWN,"
                         " which is NOT 'green'.")
                # A page that judged it red keeps its red when the floor's read fails: the floor is
                # decoration on a verdict already reached, and the streak walk then says the red
                # may start further back.
                if len(rows) >= 100 and not page_judged(rows):
                    rnd.exhausted_wids.add(wid)
            ordered = newest_first(rows, lambda r: r.created_at, lambda r: r.run_id, lambda r: r.line())
            rnd.by_wid[wid] = ordered
            rnd.names[wid] = wname
            if rows:
                raw.extend(ordered)
            else:
                # Listed, with no push run here yet: still unjudged at the tip (the newcomer).
                rnd.norun += 1
                rnd.norun_ids.append((wid, wname))
        return raw

    def tip_dated(self, tip: str) -> tuple[str, float | None]:
        """When the newest push run read at the tip was created, as text and as epoch seconds: the one
        clock of how long the tip has stood there. "" and None where no run dates it."""
        seen = max((r.created_at for r in self.allruns if r.head_sha == tip), default="")
        return seen, iso_seconds(seen)

    def first_run_window(self, tip: str, snap_at: int) -> str:
        """Why a first push run may still be on its way to the tip, or "" once its time is over."""
        grace = self.b.knobs.absent_grace
        seen, at = self.tip_dated(tip)
        if at is None:
            return "the tip's age could not be read" + ("" if seen else f": no push run at {tip[:8]} dates it")
        age = max(0, math.floor(snap_at - at))
        return f"the tip is {age}s old, inside the {grace}s window a first run may still appear in" if age < grace else ""

    def newcomer(self, rnd: _Round, tip: str, window: str) -> Filtered | None:
        """The refusal of a path filter proof over a listed workflow with no push run on the branch,
        whose filter no proof here reads, or None where each of them NEVER RUNS ON A PUSH or is NOT ON THE
        BRANCH of a dated tip (the header)."""
        for wid, wname in rnd.norun_ids:
            trigger = self.b.push_trigger(wid, tip)
            match trigger.kind if trigger is not None else None:
                case None:
                    why = f"whether it runs on a push could not be read ({self.b.err_line()})"
                case "push":
                    why = "its file at the tip declares a push trigger"
                case "unparsed":
                    why = "its file at the tip could not be parsed for its triggers"
                case "absent":
                    dated = self.tip_dated(tip)[1] is not None
                    why = "its file is not at the tip" if not self.b.off_branch(wid, tip) else "" if dated else window
                case "pushless":
                    why = window
            if why:
                who = shell_quote(wname)
                return Filtered(False, refusal=f"path-filter proof not attempted: {who} has no push run on"
                                f" {self.branch}, and {why}", waits=who)
        return None

    def never_on_push(self, rnd: _Round, tip: str) -> str:
        """The report's lines for the workflows with no push run on the branch that a settle left out
        because their files at the tip declare no push trigger. It decides nothing."""
        return "".join(
            f"  pushless {wname} — never runs on a push: no push trigger at the tip, and no push run on {self.branch}\n"
            for wid, wname in rnd.norun_ids
            if (trigger := self.b.push_trigger(wid, tip)) is not None and trigger.kind == "pushless")

    def consistency(self, rnd: _Round, tip: str) -> None:
        """ludics-lite#550: GitHub's run listing can serve a stale page while a run changes status,
        and a round that read one settled green on a weeks-old verdict with the tip's own run in
        flight. Within one wait, this round contradicts an earlier one when a workflow's newest
        judged run is OLDER than the newest an earlier round judged (or it has none), or when a run
        an earlier round saw at this tip is not on the page, or when a run reads at an earlier
        ``run_attempt`` than an earlier round read it at. Runs only accumulate on a branch: none of
        these happens to a fresh read short of a deleted run or a tip forced back, and either of
        those leaves the wait to its ceiling, no verdict, rather than to a settle on a stale page.
        The one way history does step back is a re-run of the judged run (its attempt up), which
        un-judges it: that lowers what is remembered for the workflow to what this page judges.
        The reasons go in ``rnd.inconsistent``; what was seen is otherwise never lowered."""
        for wid, rows in rnd.by_wid.items():
            name, known = rnd.names.get(wid, wid), len(rnd.inconsistent)
            newest = next((r for r in rows if r.status == "completed" and r.conclusion in _JUDGED), None)
            key = _row_key(newest) if newest is not None else None
            seen = self.judged_seen.get(wid)
            for r in rows:
                had_attempt = self.attempts_seen.get((wid, r.run_id), 0)
                if r.attempt and r.attempt < had_attempt:
                    rnd.inconsistent.append(f"{name}'s run {r.run_id} at {r.head_sha[:8]} reads at attempt"
                                            f" {r.attempt}, where an earlier round read attempt {had_attempt}")
                self.attempts_seen[(wid, r.run_id)] = max(had_attempt, r.attempt)
            again = next((r for r in rows if seen is not None and r.run_id == seen.run_id), None)
            if seen is not None and again is not None and seen.attempt and again.attempt > seen.attempt:
                # The run an earlier round judged by was re-run since: what it judged no longer
                # stands, and an older run newest-judged is the branch's history, not a stale page.
                del self.judged_seen[wid]
                seen = None
            if seen is not None:
                if newest is None:
                    rnd.inconsistent.append(f"{name} has no judged run on it, where an earlier round's"
                                            f" newest was run {seen.run_id} at {seen.sha[:8]}")
                elif key is not None and key < seen.key:
                    rnd.inconsistent.append(f"{name}'s newest judged run is run {newest.run_id} at"
                                            f" {newest.head_sha[:8]}, older than run {seen.run_id} at"
                                            f" {seen.sha[:8]}, which an earlier round judged by")
            if newest is not None and key is not None and (seen is None or key > seen.key):
                self.judged_seen[wid] = _Seen(key, newest.run_id, newest.head_sha, newest.attempt)
            if tip:
                had = self.tip_seen.setdefault((tip, wid), set())
                lost = sorted(had - {r.run_id for r in rows})
                if lost:
                    rnd.inconsistent.append(f"{name}'s run {', '.join(lost)} at the tip {tip[:8]}, which"
                                            " an earlier round saw, is not on it")
                had.update(r.run_id for r in rows if r.head_sha == tip)
            if len(rnd.inconsistent) > known:
                rnd.open.append(name)

    def keep_pages(self, rnd: _Round, tip: str, why: str) -> None:
        """Keep the raw runs pages of a round that settled on ABSENCE, under the state directory
        (``base-pages/``, the newest KEPT_PAGES), and name the file on stderr: the settle reads
        what a page does NOT hold, so the next stale page that gets past ``consistency`` carries
        its own record (ludics-lite#550). A debug path: no state directory keeps nothing, and a
        failed write is said and changes no verdict."""
        budget = self.b.session.budget
        directory = budget.dir if budget is not None else ""
        if not directory:
            return
        # Joined with "/", as the state directory itself is spelled (a native Windows one by
        # ``cygpath -m``): the path named on stderr is one the caller's shell can open as printed.
        pages_dir = f"{directory.rstrip('/')}/base-pages"
        now = self.b.clock.now()
        path = f"{pages_dir}/{now}.{os.getpid()}.{self.repo.replace('/', '~')}.txt"
        lines = [
            "# pr-review.sh base: the runs pages of a round that settled on absence (ludics-lite#550)",
            f"# repo {self.repo} branch {self.branch} tip {tip}"
            f" at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))} pid {os.getpid()}",
            f"# {why}",
        ]
        for endpoint, body in rnd.pages:
            lines.append(f"## {endpoint}")
            lines.append(body.rstrip("\n"))
        try:
            os.makedirs(pages_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8", errors="surrogateescape") as handle:
                handle.write("\n".join(lines) + "\n")
            kept = sorted((int(m.group(1)), n) for n in os.listdir(pages_dir)
                          if (m := _KEPT_NAME.fullmatch(n)))
            for _, n in kept[:-KEPT_PAGES]:
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(pages_dir, n))
        except OSError as e:
            warn(f"base: could not keep this settle's runs pages in {pages_dir} ({e.strerror})")
            return
        warn(f"base: this settle on absence kept the runs pages it read in {path} (ludics-lite#550)")

    def judge(self, rnd: _Round, tip: str, raw: list[RunRow], snap_at: int) -> None:
        """The fold's verdict per workflow, the report's lines, and the round's counts."""
        b, repo, branch = self.b, self.repo, self.branch
        rnd.folded = fold(raw)
        out: list[str] = []
        legs = b.judged_at(tip) if tip else Judged("none")
        if legs is None:
            fail(3, f"could not read {integrationlegs.PATH} at the tip {tip} ({b.err_line()}), where an"
                 " integration record stands:", "what judges the tip is UNKNOWN, which is NOT 'green'.")
        rnd.legs_name = legs.name
        if legs.workflow and legs.verdict == "red":
            rnd.legs_red = True
            rnd.red += 1
            rnd.red_at_tip += 1
            out.append(f"  RED      integration legs — {legs.why}\n")
        tip_red: set[str] = set()  # the workflows `hidden_tip_red` found a standing red for
        for f in rnd.folded:
            name, status, sha = f.name, f.status, f.sha
            concl, csha, cwhen, curl = f.concl, f.csha, f.cwhen, f.curl
            if not name or b.is_advisory(name):
                continue
            rnd.judged.add(f.wfid)
            # --advisory-red (#967): the tip's own newest run, completed and concluded cancelled,
            # whose stop the repository's advisory jobs alone explain (``Base.stopped_hold``, the
            # release ``checks``/``merge`` give a head's run, #958), is the tip's verdict: green for
            # the wait and the report, on an ``advisory-stopped`` line of its own, unless the tip's own
            # judged run under it is red (#2043, below). A run it does not release is read as
            # without the flag, with a note saying why.
            released = False
            stopped_standing = ""
            if (self.args.advisory_red and tip and status == "completed" and f.csha == tip
                    and f.concl == "cancelled"):
                hold = b.stopped_hold(f.crun)
                released = hold is None
                stopped_standing = hold or ""
            vsha = tip if released else f.vsha
            trig_note = ""
            # A workflow whose newest judged run is not the tip's is asked whether its file at the
            # tip still runs on push (ludics-lite#401); one that does not is set aside, and the
            # tip's verdict for it comes from a named source below.
            if not tip or vsha != tip:
                trigger = b.push_trigger(f.wfid, tip or self.ebranch)
                if trigger is None:
                    fail(3, f"could not read {repo}'s '{name}' workflow file at the tip"
                         f" {tip or 'of ' + branch}",
                         f"({b.err_line()}): whether it still runs on push is UNKNOWN, which is NOT 'green'.")
                if trigger.kind == "pushless" and not tip:
                    fail(3, f"could not read {repo} {branch}'s tip, and '{name}' no longer runs on push:"
                         " only a", "source about the tip can judge it, so the base's verdict is UNKNOWN,"
                         " which is NOT 'green'.")
                match trigger.kind:
                    case "pushless":
                        rnd.pushless.append((f.wfid, name))
                        out.append(f"  retired  {name} — no push trigger at the tip, so its newest judged"
                                   f" push run ({f.vconcl} at {f.vsha[:8]}) is history, not the tip's"
                                   " verdict\n")
                        continue
                    case "unparsed":
                        trig_note = (f"           ({name}'s file at the tip could not be parsed for its"
                                     " triggers, so it is read as a push workflow)\n")
                    case "absent":
                        trig_note = (f"           ({name}'s file is not at the tip, so its standing"
                                     " verdict is read as it was before ludics-lite#401)\n")
                    case "push":
                        pass
                    case _:
                        assert_never(trigger.kind)
            if tip and vsha != tip and self.hidden_tip_red(rnd, out, tip, f, raw):
                tip_red.add(f.wfid)
            if tip and vsha != tip and self.legs_stand(rnd, out, legs, f):
                rnd.legs.append((f.wfid, name))
                rnd.legsfly += [(name, r.run_id) for r in raw
                                if r.wid == f.wfid and r.head_sha == tip and r.status != "completed"]
                continue
            # ONE COUNT (#2107), which every settle reads: the newest run in flight, or a run at the tip
            # that can still replace its verdict, whatever newer run the fold reads over it.
            at_tip = [r for r in raw if r.wid == f.wfid and r.head_sha == tip] if tip else []
            own = judged_run(at_tip, f.wfid, tip)
            unsuperseded = at_tip if own is None else at_tip[:at_tip.index(own)]
            can_replace = [] if released else [r for r in unsuperseded if r.status != "completed"]
            if status != "completed" or can_replace:
                rnd.inflight += 1
            if status != "completed" or can_replace or not (tip and vsha == tip):
                rnd.open.append(name)
            # The tip's OWN run in flight: what a merge burst leaves on every tip (#308).
            fly = status != "completed" and bool(tip) and sha == tip
            if fly:
                rnd.tipfly.append((f.wfid, name))
            if not (tip and vsha == tip):
                rnd.uncovered += 1
                if not fly:
                    rnd.uncov_nofly += 1
                # WHICH absence: a run for the tip EXISTS and has not judged it (only it can
                # answer), or none exists (the not-created-yet window, or a filtered push).
                if any(r.wid == f.wfid and r.head_sha == tip for r in self.allruns):
                    rnd.tip_unjudged += 1
                else:
                    rnd.unrun.append((f.wfid, name, f.vsha))
            if conclusion_class(concl) == "nogo" and tip and csha == tip and not released:
                rnd.nogo_at_tip += 1
            # The newest JUDGED run carries the verdict; a stopped run over it is context.
            stopped_note = ""
            # #1929: the fold reads a workflow's newest run, so a stop at the tip hides an older run
            # still active there, a stop --advisory-red released included: the release is that run's
            # verdict and says nothing of the older one. An older driver reads this line's ending, as it
            # does the newest run's below (THE ACTIVITY LINE).
            if status == "completed" and conclusion_class(concl) == "nogo" and tip and csha == tip:
                hidden, over = [r for r in at_tip if r.status != "completed"], f"the {concl} run {f.crun}"
            else:
                # Under another commit's newer run it is named only where it holds the wait, as its reason.
                hidden, over = [] if fly else can_replace, f"a newer run at {sha[:8]}"
            older_active = "".join(f"           (older run {r.run_id} of {shell_quote(name)}, under {over},"
                                   f" is running now at {tip[:8]})\n" for r in hidden)
            rnd.under_newer = rnd.under_newer or bool(hidden)
            # #1489: the tip's newest run of the workflow, completed and cancelled (two pushes raced
            # into its concurrency group), with nothing later in flight and no judged run of the tip
            # anywhere in the rows read (a branch reset back to an older SHA leaves that commit's
            # judged run below another commit's): no later run judges the tip, so the report names the
            # budgeted re-run -- to be sent once none of the older runs named above it, each of which
            # can judge the tip at no cost in runners, has done so (#2037).
            tip_rerun = ""
            if (status == "completed" and tip and f.csha == tip and f.concl == "cancelled"
                    and f.crun and not released and judged_run(raw, f.wfid, tip) is None):
                first = (" wait first for every older run named above, since any may still judge the tip; if"
                         " none does," if older_active else "")
                tip_rerun = (f"           (the tip's own run was cancelled;{first} put the tip back in line with:"
                             f" {tip_whole_run_advice(f.crun, repo, branch)})\n")
            crun, cattempt = f.crun, f.cattempt
            history: Sequence[RunRow] = self.allruns
            if released:
                out.append(f"  advisory-stopped  {name} — {concl} at {csha[:8]} ({cwhen}), stopped only in"
                           " jobs the repository's advisory list names, every other job of it passed"
                           f"  {curl}\n")
                # The release excuses its own run alone (#2043): a red of the tip's under it is judged
                # below as any red is, its detail read from that run down, not from a newer commit's.
                own = judged_run(raw, f.wfid, tip)
                if own is not None and conclusion_class(own.conclusion) == "red":
                    concl, csha, cwhen, curl = own.conclusion, own.head_sha, own.created_at, own.url
                    crun, cattempt = own.run_id, own.attempt
                    history = raw[raw.index(own):]
            elif conclusion_class(concl) == "nogo" and f.vsha != "-":
                stopped_note = (f"           (newest completed run: {concl} at {csha[:8]}, stopped not"
                                " judged — verdict above is the newest judged run)\n")
                concl, csha, cwhen, curl = f.vconcl, f.vsha, f.vwhen, f.vurl
                crun, cattempt = f.vrun, f.vattempt
            klass = conclusion_class(concl)
            # --advisory-red (the fleet-worker gate's, ludics-lite#651): a run red ONLY in jobs the
            # repository's advisory list names is not this workflow's red. It reads as green for
            # the wait and the verdict, on its own line, and is written to the file at a green.
            standing = ""
            advisory = False
            if klass == "red" and self.args.advisory_red:
                reds, standing = b.advisory_red(crun, cattempt)
                if reds:
                    out.append(rnd.discount(name, concl, csha, cwhen, crun, curl, reds))
                    advisory = True
            match klass:
                case "nogo" if released:
                    pass
                case "red" if advisory:
                    pass
                case "red":
                    # A workflow red at the tip and at the newer run's commit is one failed workflow.
                    rnd.red += f.wfid not in tip_red
                    if tip and csha == tip:
                        rnd.red_at_tip += 1
                    out.append(f"  RED      {name} — {concl} at {csha[:8]} ({cwhen})  {curl}\n")
                    out.append(b.red_detail(f.wfid, history))
                    if standing:
                        out.append(f"           (not an advisory-only red: {standing})\n")
                case "green":
                    out.append(f"  green    {name} — {concl} at {csha[:8]}\n")
                case "pending":
                    rnd.pend += 1
                    if status != "completed":
                        rnd.pend_fly += 1
                        out.append(f"  pending  {name} — no run of it has finished on {branch} yet, and"
                                   " one is in flight\n")
                    else:
                        out.append(f"  no verdict  {name} — has never completed on {branch}\n")
                case "nogo":
                    rnd.pend += 1
                    if status != "completed":
                        rnd.pend_fly += 1
                        out.append(f"  pending  {name} — {concl} at {csha[:8]} (stopped, not judged; no"
                                   " earlier judged run in the window), and a later run is in flight"
                                   f"  {curl}\n")
                    else:
                        out.append(f"  no verdict  {name} — {concl} at {csha[:8]} (stopped, not judged;"
                                   f" no earlier judged run in the window)  {curl}\n")
                case _:
                    assert_never(klass)
            if stopped_standing:
                stopped_note += (f"           (the tip's cancelled run is not stopped only in advisory jobs:"
                                 f" {stopped_standing})\n")
            out.append(stopped_note + older_active + tip_rerun + trig_note)
            # A released tip run judges the tip, so no history past the rows read is needed.
            if f.wfid in rnd.exhausted_wids and not released:
                rnd.exhausted.append(name)
                out.append(f"           ({name}: none of its newest 100 push runs on {branch} judged it,"
                           " and this read stops there — a judged run further back, a red included, is"
                           " not seen: no verdict, never green)\n")
            if csha == "-":
                csha = ""
            if status != "completed":
                out.append(f"           ({name} is running now at {sha[:8]})\n")
            elif tip and csha and csha != tip:
                out.append(f"           (that verdict is about {csha[:8]}, not the tip {tip[:8]})\n")
        # The retired workflows get the tip's verdict from a NAMED source, once for all of them.
        if rnd.pushless:
            names = rnd.pushless_names
            src = b.named_source(branch, tip, rnd.pushless, proofs=rnd.tip_proofs)
            if src is None:
                fail(3, f"could not read a verdict source for {repo} {branch}'s tip {tip[:8]}",
                     f"({b.err_line()}): the tip's verdict is UNKNOWN, which is NOT 'green'.")
            match src.verdict:
                case "green":
                    out.append(f"  green    {names} — {src.why}\n")
                case "red":
                    rnd.red += 1
                    rnd.red_at_tip += 1
                    out.append(f"  RED      {names} — {src.why}\n")
                case "pending":
                    rnd.pend += 1
                    rnd.src_pending = rnd.src_waits = True
                    out.append(f"  no verdict  {names} — not yet: {src.why}\n")
                case "none":
                    rnd.pend += 1
                    rnd.src_none = True
                    out.append(f"  no verdict  {names} — no named source judges the tip: {src.why}\n")
                case _:
                    assert_never(src.verdict)
            self.pushless_name = src.name
        if rnd.legs:
            names = rnd.legs_names
            why, rnd.moved = self.recheck(rnd, tip, snap_at, rnd.norun_ids, rnd.legsfly)
            if why:
                rnd.pend += 1
                rnd.src_pending = True
                out.append(f"  no verdict  {names} — not yet: {legs.why}, but {why}\n")
            elif green := ", ".join(name for wid, name in rnd.legs if wid not in tip_red):
                unjudged = all(judged_run(raw, wid, tip) is None for wid, _ in rnd.legs if wid not in tip_red)
                out.append(f"  green    {green} — source (b): {legs.why}"
                           f"{'; no push run of it has judged the tip' if unjudged else ''}\n")
            if rnd.legsfly:
                out.append(f"           ({names} is running now at {tip[:8]})\n")
        rnd.out += "".join(out)

    def hidden_tip_red(self, rnd: _Round, out: list[str], tip: str, f: Folded, raw: Sequence[RunRow]) -> bool:
        """The tip's newest judged push run, where another commit's newer one is the fold's verdict:
        its red is told beside the fold's, never in place of it. Whether such a red stands, no
        advisory release excusing it."""
        own = judged_run(raw, f.wfid, tip)
        if own is None or conclusion_class(own.conclusion) != "red":
            return False
        jobs = self.b.advisory_red(own.run_id, own.attempt)[0] if self.args.advisory_red else []
        if jobs:
            out.append(rnd.discount(f.name, own.conclusion, tip, own.created_at, own.run_id, own.url, jobs,
                                    ", under another commit's newer run"))
        else:
            rnd.red += 1
            rnd.red_at_tip += 1
            out.append(f"  RED      {f.name} — {own.conclusion} at {tip[:8]} ({own.created_at}), under another"
                       f" commit's newer run  {own.url}\n")
        return not jobs

    def legs_stand(self, rnd: _Round, out: list[str], legs: Judged, f: Folded) -> bool:
        """Whether the integration legs' green judges this workflow at the tip, which no push run of
        its own has judged (THE INTEGRATION LEGS): it is the declared one, and its newest judged push
        run is green, or red only in advisory jobs under ``--advisory-red``. A read that found no
        judged run within its hundred cannot tell a standing red from none, so nothing stands in."""
        if (legs.verdict != "green" or not legs.workflow or not self.b.speaks_for(legs, [(f.wfid, f.name)])
                or f.wfid in rnd.exhausted_wids):
            return False
        if conclusion_class(f.vconcl) != "red":
            return True
        if not self.args.advisory_red:
            return False
        jobs, _ = self.b.advisory_red(f.vrun, f.vattempt)
        out.append(rnd.discount(f.name, f.vconcl, f.vsha, f.vwhen, f.vrun, f.vurl, jobs,
                                ", its newest judged push run"))
        return bool(jobs)

    def recheck(self, rnd: _Round, tip: str, snap_at: int, norun: Sequence[Want],
                flying: Sequence[tuple[str, str]], excused: Sequence[RunRow] = ()) -> tuple[str, bool]:
        """The last reads before a green that a source gives over what the tip's push runs have not
        said: no push workflow new to the branch may still get its first run, each of the tip's runs
        ``flying`` and each run the interim's chain ``excused`` is read again by id, and the tip has
        not moved. Why the green must wait, or ""; and whether another round would read past it."""
        b, repo, branch = self.b, self.repo, self.branch
        grace = b.knobs.absent_grace
        for wid, wname in norun:
            trigger = b.push_trigger(wid, tip)
            rnd.exact = shell_quote(wname)
            if trigger is None:
                return (f"whether {wname}, which has no push run on {branch}, runs on push could not"
                        f" be read ({b.err_line()})"), False
            if trigger.kind == "pushless":
                continue
            seen, at = self.tip_dated(tip)
            if at is None:
                # No other clock stands in for a run's: how long the tip has been there is not known, so
                # neither is whether the first run of ``wname`` had its time (#2107).
                clears = ("" if seen else f": no push run at {tip[:8]} dates it. A push to {branch} that starts"
                          f" a run clears this, and so does disabling {shell_quote(wname)} if it is not meant to run there")
                return (f"{wname} may run on push and has no run on {branch}, and the tip's age could"
                        f" not be read{clears}"), False
            age = max(0, math.floor(snap_at - at))
            if age < grace and not trigger.off_branch:
                rnd.held_until(math.ceil(at) + grace)
                return (f"{wname} may run on push and has no run on {branch} yet, and the tip is"
                        f" {age}s old, inside the {grace}s window its first run may still appear in"), False
        rnd.exact = ""
        # The tip's runs read again, by id: one that finished meanwhile is the tip's verdict.
        for wname, rid in flying:
            status = ""
            if _DIGITS.fullmatch(rid):
                doc = b.gh_json(["api", f"repos/{repo}/actions/runs/{rid}"])
                if not isinstance(doc, (GhFailed, GhUnanswered)):
                    status = tsv(alt(get(doc, "status"), "-"))
            if not status:
                return f"the tip's run of {wname} could not be read again after the source ({b.err_line()})", False
            if status == "completed":
                return (f"the tip's run of {wname} finished while the source was read, so it is"
                        " the tip's verdict"), True
        # And each run the chain excused, by id: one that finished or was re-run meanwhile is
        # read as itself on the next round, not excused on this one's reading of it (#1016).
        for r in excused:
            doc = (b.gh_json(["api", f"repos/{repo}/actions/runs/{r.run_id}"])
                   if _DIGITS.fullmatch(r.run_id) else GhFailed())
            status = "" if isinstance(doc, (GhFailed, GhUnanswered)) else tsv(alt(get(doc, "status"), "-"))
            attempt = 0 if isinstance(doc, (GhFailed, GhUnanswered)) else _attempt(get(doc, "run_attempt"))
            at_link = f"run {r.run_id} of {r.name} at {r.head_sha[:8]}"
            if not status:
                return f"the {at_link}, which the chain excused, could not be read again ({b.err_line()})", False
            if status == "completed" or (attempt and r.attempt and attempt != r.attempt):
                return (f"the {at_link} finished or was re-run while the chain was read, so its own"
                        " result is read next"), True
        if self.tip_read() != tip:
            return "the tip moved while the source was read", True
        return "", False

    def interim(self, rnd: _Round, tip: str, snap_at: int) -> Literal["green", "reround", "no"]:
        """The INTERIM verdict (ludics-lite#308), under --interim only: nothing red, every workflow
        still owed a verdict at the tip has the tip's own run in flight, and nothing else is in
        flight on the branch (under --advisory-red, a run going only on jobs the repository's
        advisory list names is not, #659: ``held_by``) unless the chain below the tip excuses it
        (#1016: ``chain``) -- then a named source's green for exactly those workflows is an
        interim green. A failed integration record at the tip is the tip's red, read first."""
        b, branch = self.b, self.branch
        if not rnd.tipfly or not self.args.interim:
            return "no"
        names = rnd.tipfly_names
        if any(r.sha == tip for r in self.records) and not rnd.legs_red:
            # The records' own red alone: the merged PR's red head, which a set of legs not all there
            # leaves as the source, holds the interim below and is no red of the tip's.
            judged = b.judged_at(tip)
            if judged is not None and judged.verdict == "red":
                rnd.red += 1
                rnd.red_at_tip += 1
                rnd.out += f"  RED      {names} — its push run is still in flight, but source (b): {judged.why}\n"
        pushless_wids = {wid for wid, _ in [*rnd.pushless, *rnd.legs]}
        self.interim_links = []
        # EVERY row read, not the fold's newest per workflow: an older run beside the tip's. A run
        # that holds is kept aside (``held``) rather than refusing at once: the chain below may
        # excuse it (#1016). ``older_fly`` counts the holds nothing excuses.
        released: dict[str, bool] = {}
        notes: dict[str, tuple[str, str]] = {}
        held: dict[str, RunRow] = {}
        for r in self.held_by(rnd, [r for r in self.allruns if r.wid != "" and r.status != "completed"
                                    and r.head_sha != tip and r.wid not in pushless_wids], released, notes):
            held.setdefault(r.run_id, r)
        older_fly = 0
        if rnd.exhausted:
            older_fly = 1
            rnd.out += (f"           (no interim verdict: none of the newest 100 push runs of"
                        f" {', '.join(rnd.exhausted)} judged the branch, and nothing past them was read)\n")
        if older_fly == 0:
            # The burst a page of ten cannot hold (#533): each tip workflow read a hundred deep.
            for wid, wname in rnd.tipfly:
                older = b.older_runs(wid, self.ebranch, tip)
                if older is None:
                    older_fly = 1
                    rnd.out += (f"           (no interim verdict for {wname}: its push runs could not be"
                                f" read past the first page ({b.err_line()}))\n")
                    break
                still_open, newest, judged = older
                for r in self.held_by(rnd, still_open, released, notes):
                    held.setdefault(r.run_id, r)
                # An advisory-only red is no red here either (--advisory-red): the same run the
                # fold took out of the verdict, or an older one the page of ten did not hold.
                if conclusion_class(newest) == "red" and self.args.advisory_red and judged is not None:
                    reds, standing = b.advisory_red(judged.run_id, judged.attempt)
                    if reds:
                        rnd.out += rnd.discount(
                            wname, judged.conclusion, judged.head_sha, judged.created_at, judged.run_id, judged.url,
                            rnd.undiscounted(judged.run_id, reds), ", its newest judged push run at an older commit")
                        continue
                    rnd.out += f"           (not an advisory-only red: {standing})\n"
                if conclusion_class(newest) == "red":
                    older_fly += 1
                    rnd.out += (f"           (no interim verdict for {wname}: its newest judged push run"
                                f" at an older commit is {newest} — the burst's verdict, not the PR"
                                " head's)\n")
        if not (rnd.red == 0 and not rnd.src_pending and not rnd.src_none
                and rnd.inflight == len(rnd.tipfly) and rnd.uncov_nofly == 0 and older_fly == 0
                and (self.args.wait_for > 0 or self.args.snapshot or rnd.pend > 0)):
            return "no"
        src = b.named_source(branch, tip, rnd.tipfly, proofs=rnd.tip_proofs)
        if src is None:
            rnd.out += (f"           (no interim verdict for {names}: a verdict source could not be read"
                        f" ({b.err_line()}))\n")
            return "no"
        if src.verdict != "green":
            rnd.out += f"           (no interim verdict for {names}: {src.why})\n"
            return "no"
        excused = list(held.values())
        if excused:
            links, why = self.chain(rnd, tip, excused, src.first)
            if why:
                rnd.out += f"           (no interim verdict for {names}: {why})\n"
                return "no"
            # The holds the chain excused are no longer holds: their notes say so instead.
            for r in excused:
                if r.run_id in notes:
                    line, hold = notes[r.run_id]
                    rnd.out = rnd.out.replace(
                        line, f"           (run {r.run_id} of {r.name} at {r.head_sha[:8]} is still running"
                        f" ({hold}) — excused by the chain of green roll-forwards below)\n")
            self.interim_links = links
        self.interim_name, self.interim_why = src.name, src.why
        flying = [(wname, next((r.run_id for r in self.allruns if r.wid == wid), "")) for wid, wname in rnd.tipfly]
        hold_why, moved = self.recheck(rnd, tip, snap_at, rnd.norun_ids, [*flying, *rnd.legsfly], excused)
        if not hold_why:
            return "green"
        if moved and self.rerounds < 2:
            return "reround"
        rnd.out += f"           (no interim verdict for {names}: {hold_why})\n"
        return "no"

    def chain(self, rnd: _Round, tip: str, excused: Sequence[RunRow],
              first: str | None = None) -> tuple[list[Link], str]:
        """The interim's chain (#1016): the runs in ``excused`` are in flight at older commits and
        hold the interim, and it may still answer when every merge from the tip's first parent down
        to the deepest of their commits, inclusive -- the SPAN, every merge in it whether its runs
        are in flight, ended or never were -- is a green roll-forward of its own: GitHub's clean
        merge of one PR into this branch whose head built green each workflow ``excused`` holds
        (``tip_pr_head_verdict``, the tip's own proof), with no integration record at it but a pass,
        and no push run at it red (the run's latest attempt; under ``--advisory-red`` an
        advisory-only red is released and recorded, as the newest judged run's is). A merge whose
        integration legs all passed needs no PR head, where they speak for every workflow held
        (THE INTEGRATION LEGS), and nor does a merge below it, which that tree holds; a red record or
        push run at any of them is a red in the span all the same (#964). The links,
        newest first, or why there is no chain. Fail closed: a read that fails, a parent that is
        not a SHA, a commit met twice, a root, or more than INTERIM_CHAIN_DEPTH steps before every
        excused commit is met is no chain. Each commit is read once (#1037): a step's parent is the
        one its judge parsed (``first``, the tip's source (a); then each link's ``TipPr.first``), and
        only one not parsed is read through ``first_parent``, so a parent not a SHA still refuses."""
        b, branch = self.b, self.branch
        wants: list[Want] = []
        for r in excused:
            if all(wid != r.wid for wid, _ in wants):
                wants.append((r.wid, rnd.names.get(r.wid, r.name)))
        owed = {r.head_sha for r in excused}
        build = set(rnd.names) - {wid for wid, _ in rnd.pushless}
        links: list[Link] = []
        reds: list[tuple[RunRow, list[tuple[str, str]]]] = []
        seen = {tip}
        cur = tip
        above = ""  # the nearest merge walked whose integration legs judged every tree below it
        while owed:
            if len(links) >= INTERIM_CHAIN_DEPTH:
                return [], (f"the run(s) in flight at {', '.join(sorted(s[:8] for s in owed))} are not"
                            f" within {INTERIM_CHAIN_DEPTH} first-parent commits of the tip, so no chain"
                            " of green roll-forwards reaches them")
            parent = first if first is not None else b.first_parent(cur)
            if parent is None:
                return [], f"the first parent of {cur[:8]} could not be read ({b.err_line()}), so no chain"
            if not parent:
                return [], (f"the tip's first-parent chain reached its root before"
                            f" {', '.join(sorted(s[:8] for s in owed))}, where run(s) are in flight")
            if parent in seen:
                return [], f"the tip's first-parent chain meets {parent[:8]} twice, so no chain"
            seen.add(parent)
            c8 = parent[:8]
            here = tuple(sorted({r.name for r in excused if r.head_sha == parent}))
            flying = (f"{', '.join(here)} in flight at the merge {c8}" if here
                      else f"the merge {c8} between the tip and the run(s) in flight")
            rec = b.judged_at(parent, "the merge")
            if rec is None:
                return [], f"{flying}: the integration legs it declares could not be read ({b.err_line()})"
            if rec.verdict == "red":
                return [], f"{flying}: {rec.why}"
            legs = rec.verdict == "green" and rec.workflow and b.speaks_for(rec, wants)
            tp = (TipPr("green", rec.why) if legs else
                  TipPr("green", f"the tree {above} judged holds this merge") if above else
                  b.tip_pr_head_verdict(branch, parent, wants, noun="the merge"))
            if tp is None:
                return [], f"{flying}: its PR head could not be judged ({b.err_line()})"
            if tp.verdict != "green":
                return [], f"{flying} is not a green roll-forward: {tp.why}"
            runs = b.runs_at(parent, self.ebranch)
            if runs is None:
                return [], f"{flying}: its push runs could not be read ({b.err_line()})"
            for r in runs:
                if r.wid not in build or r.status != "completed" or conclusion_class(r.conclusion) != "red":
                    continue
                if self.args.advisory_red:
                    jobs, standing = b.advisory_red(r.run_id, r.attempt)
                    if jobs:
                        reds.append((r, jobs))
                        continue
                    return [], (f"{flying}: its push run {r.run_id} of {r.name} concluded {r.conclusion},"
                                f" a red in the span (not an advisory-only red: {standing})")
                return [], f"{flying}: its push run {r.run_id} of {r.name} concluded {r.conclusion}, a red in the span"
            links.append(Link(parent, tp.num, tp.head, tp.why, here, rec.name if legs else f"below {above}" if above else ""))
            above = f"{c8}'s legs" if legs else above
            owed.discard(parent)
            cur, first = parent, tp.first
        for r, jobs in reds:
            rnd.out += rnd.discount(r.name, r.conclusion, r.head_sha, r.created_at, r.run_id, r.url,
                                    rnd.undiscounted(r.run_id, jobs), ", in the chain below the tip")
        return links, ""

    def held_by(self, rnd: _Round, rows: Sequence[RunRow], released: dict[str, bool],
                notes: dict[str, tuple[str, str]]) -> list[RunRow]:
        """Which of these runs at an older commit, each not completed, hold the interim. Under
        ``--advisory-red`` a run going only on jobs the repository's advisory list names, every other job
        of it passed, does not (#659), and one that holds says which job kept it and why (#930's
        reason): either is named on a note line, once per run however many reads hold it
        (``released`` remembers the answers within the round). A holding run's note line and
        reason go in ``notes`` by run id, so a chain that excuses the run (#1016) can say so."""
        held: list[RunRow] = []
        for r in rows:
            if r.run_id not in released:
                hold = self.b.inflight_hold(r.run_id)
                released[r.run_id] = hold is None
                if hold is None:
                    rnd.out += (f"           (run {r.run_id} of {r.name} at {r.head_sha[:8]} is still running,"
                                " but only jobs the repository's advisory list names — not waited for)\n")
                elif hold:
                    line = (f"           (run {r.run_id} of {r.name} at {r.head_sha[:8]} holds the"
                            f" interim: {hold})\n")
                    rnd.out += line
                    notes[r.run_id] = (line, hold)
            if not released[r.run_id]:
                held.append(r)
        return held

    def write_advisory_red(self, rnd: _Round) -> None:
        """At a green under ``--advisory-red``: the file holds a JSON array, one object per job the
        advisory list took out of the verdict (``workflow``, ``sha``, ``run``, ``job``,
        ``conclusion``), ``[]`` for none -- so a reader can tell "none" from a file never written.
        A write that fails is exit 3: the green would otherwise hide the reds it stands over."""
        path = self.args.advisory_red
        if not path:
            return
        rows = [{"workflow": w, "sha": sha, "run": run, "job": job, "conclusion": concl}
                for w, sha, run, job, concl in rnd.advisory_red]
        # Checked again here: the wait can last minutes, and the path is not ours (#704).
        if why := advisory_red_refusal(path):
            fail(3, f"base: refusing to write --advisory-red's file {shell_quote(path)}: {why};",
                 "the verdict is UNKNOWN, which is NOT 'green'.")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(json.dumps(rows) + "\n")
        except OSError as e:
            fail(3, f"base: could not write --advisory-red's file {shell_quote(path)} ({e.strerror});",
                 "the verdict is UNKNOWN, which is NOT 'green'.")

    def sources(self, rnd: _Round) -> list[str]:
        """The verdict line's words for each source but a push run that judged workflows at the tip."""
        return ([f"{rnd.pushless_names} judged by {self.pushless_name}"] if rnd.pushless else []) + (
            [f"{rnd.legs_names} judged by {rnd.legs_name}"] if rnd.legs else [])

    def report(self, rnd: _Round, tip: str, waited_note: str, no_tip_verdict: bool,
               interim_green: bool) -> int:
        repo, branch, out = self.repo, self.branch, rnd.out
        t8 = tip[:8]
        at_tip = f" (tip {t8})" if tip else ""
        # On every report the fleet-worker gate can pass over: a green, an interim, and a red that
        # --allow-red-base admits. A no verdict has THE ACTIVITY LINE, which names the tip too.
        full_tip = f"  tip      {tip}\n" if tip else ""
        activity = f"  activity {rnd.activity.value} {tip}\n" if self.args.snapshot and tip else ""
        # The record of push runs, asked here because every green passes here (NEVER RUNS ON A PUSH).
        ran = [shell_quote(name) for wid, name in rnd.norun_ids if wid in self.b.ran]
        torn = (f"waiting for {', '.join(ran)}: GitHub's answers disagree about its push runs on {branch}, so read again"
                if ran and rnd.red == 0 and not no_tip_verdict else "")
        if waited_note and not torn:
            cli.say(waited_note)
        if not ran:
            out += rnd.never
        out += "".join(
            f"  off-branch {name} — not on {branch}: no workflow file at the tip, and no push run on {branch}\n"
            for wid, name in rnd.norun_ids if wid not in self.b.ran and self.b.read_off_branch(wid, tip))
        # A wait that ended WITHOUT the tip's verdict says so before the red branch: an older
        # tip's red is not the tip's.
        if no_tip_verdict or torn:
            if rnd.tipfly and not torn:
                cli.say(f"{repo} {branch}: NO VERDICT for the tip {t8} — pending: its own run of"
                        f" {rnd.tipfly_names} is still in flight; not green, not red (see above)")
            else:
                if held := torn or (rnd.held if self.args.snapshot else ""):
                    cli.say(f"{repo} {branch}: NO VERDICT for the tip{' ' + t8 if tip else ''} — {held}")
                cli.say(f"{repo} {branch}: NO VERDICT for the tip{' ' + t8 if tip else ''} — not green,"
                        " not red (see above)")
            sys.stdout.write(activity + out)
            return 4
        if interim_green:
            self.write_advisory_red(rnd)
            judged = "".join(f"; {x}" for x in self.sources(rnd))
            # Every link of the chain, oldest first, on the verdict line itself (#1016): an interim
            # over older runs in flight is weaker evidence than one over the tip's run alone.
            links = list(reversed(self.interim_links))
            chained = ("; older runs in flight, every merge below the tip to them a green roll-forward: "
                       + ", ".join(k.said for k in links)
                       if links else "")
            cli.say(f"{repo} {branch}: green, interim (tip {t8}; {rnd.tipfly_names} still running at"
                    f" the tip, judged meanwhile by {self.interim_name}{judged}{chained})")
            sys.stdout.write(full_tip + out + f"  interim  {rnd.tipfly_names} — the tip's own run is in flight;"
                             f" {self.interim_why}\n")
            for k in links:
                flying = f"{', '.join(k.excused)} in flight there" if k.excused else "no run in flight there"
                sys.stdout.write(f"  chain    {k.sha[:8]} — {flying}; source ({'b' if k.source else 'a'}): {k.why}\n")
            return 0
        if rnd.red > 0:
            cli.say(f"!!! {repo} {branch} is RED — {rnd.red} workflow(s) failed on the tip you are about"
                    " to branch from")
            sys.stdout.write(full_tip + out)
            cli.say("!!! Branching off a red base makes every later 'is this my change?' question"
                    " expensive.")
            cli.say("!!! Read the run above first: if it is already broken, say so before starting, and"
                    " do not")
            cli.say("!!! spend the session bisecting someone else's break.")
            return 1
        # Asked of what the round judged, never of the report's text, which also holds lines that judge nothing.
        if not rnd.judged:
            cli.say(f"{repo} {branch}: no build workflow has run on it (nothing to read, not a green"
                    " light)")
            sys.stdout.write(activity + out)
            return 4
        if rnd.exhausted:
            cli.say(f"{repo} {branch}: NO VERDICT{at_tip} — none of the newest 100 push runs of"
                    f" {', '.join(rnd.exhausted)} judged the branch, and the read stops there; a red"
                    " further back is not seen; not green, not red")
            sys.stdout.write(activity + out)
            return 4
        if rnd.legs and rnd.src_pending and not rnd.pushless:
            cli.say(f"{repo} {branch}: NO VERDICT (tip {t8}) — {rnd.legs_name} passed, and the last"
                    " read before that is taken did not hold (see below); not green, not red")
            sys.stdout.write(activity + out)
            return 4
        if rnd.src_none or rnd.src_pending:
            cli.say(f"{repo} {branch}: NO VERDICT (tip {t8}) — {rnd.pushless_names} no longer run(s) on"
                    " push, and no named source has judged the tip; an older verdict is not the tip's"
                    " (see below)")
            sys.stdout.write(activity + out)
            return 4
        if rnd.pend > 0 and rnd.pend_fly == rnd.pend:
            cli.say(f"{repo} {branch}: NO VERDICT YET{at_tip} — pending: a run is in flight, and no"
                    " finished run in the window judged the branch; not green, not red")
            sys.stdout.write(activity + out)
            return 4
        if rnd.pend > 0:
            cli.say(f"{repo} {branch}: NO VERDICT{at_tip} — some workflow was never judged here; not"
                    " green, not red")
            sys.stdout.write(activity + out)
            return 4
        self.write_advisory_red(rnd)
        if sources := self.sources(rnd):
            cli.say(f"{repo} {branch}: green (tip {t8}; {'; '.join(sources)})")
        else:
            cli.say(f"{repo} {branch}: green{at_tip}")
        sys.stdout.write(full_tip + out)
        return 0

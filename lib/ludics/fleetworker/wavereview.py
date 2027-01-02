"""``wave review``: the review checkpoint, a second reviewer's read of a worker's PR (ludics#1108).

wave-20261111-ocannl ran a checkpoint on every Codex worker's PR: a review by another model when
the PR opened, and a confirm before the merge when that review was blocking. Of 44 such reviews 12
were blocking, several on PRs the automated reviewer had approved. The coordinator did each by hand
with scripts of its own: render a prompt, spawn a reviewer, post its file, tell the worker what the
verdict meant. The last step matched the verdict line with a shell ``case``, ``*suggestions*``
matched inside ``blocking (1 blocking, 2 suggestions)``, and five blocking verdicts were told to
merge. This verb is those steps, the verdict parsed:

    wave review <wave.json> <task> <pr> <sha> --kind at-open|confirm [--issue <N> | --source <N>]
                [--acceptance measurement] [--dry-run | --posted <url> | --again | --asked <UTC>]

WHAT IT DOES, in this order:

1. The wave file names a reviewer (``review``, wave.py's header) and ``vars.MAIN``, the base branch.
   The task is an issue's or a source task as ``wave prep`` reads it (``waveprep.subject``).
   With neither subject flag, the prep manifest's launch record supplies the issue number
   and identifies a source task by its empty issue ref. Explicit subject flags must agree
   with a recorded subject. A legacy manifest without a launch record uses the CLI subject.
2. ONE CALL per PR, kind and head: an exclusive ``flock`` on ``reviews/<stem>.lock``, taken without
   waiting and held to the end, so a call retried while the first still reviews refuses (exit 1)
   and neither a second reviewer runs nor a second comment is posted. A record of this PR, kind
   and head under ``<wave dir>/reviews/`` is the review already made: the reviewer is not run
   again, and a record that was posted is printed again and nothing else (THE RECOVERY BOUNDARY).
3. The lease (not the halt: a halted wave still reviews what is open).
4. GitHub: the PR is open and its head is ``<sha>``, else refused: a review of a head the PR left
   answers nobody. The head is fetched into the wave's checkout (``refs/pull/<pr>/head``; nothing is
   checked out) and must be a commit there.
5. ``confirm`` reads the newest ``at-open`` record of the PR. None refuses. For an ordinary task,
   one whose verdict was not blocking is answered ``cleared`` with no reviewer run: there is
   nothing to confirm. For a measurement-accepted task (``acceptance: measurement``, ludics#1412),
   ``confirm`` invokes the reviewer whenever the at-open review blocked, the head moved past the
   at-open SHA, the at-open review lacked measurement acceptance, ``--again`` was requested, or a
   later confirm already ran after at-open.
   OPEN THREADS (ludics#2138): ``pr-review.sh merge`` refuses on a review thread nobody resolved, and a
   fix for one makes a new head that needs another confirm. So a confirm that has no recorded review
   reads the PR's threads first, by the merge's own reader (``prreview.threads.unresolved_threads``),
   and is answered with each open one's id and link: no reviewer runs, nothing is posted, and no
   record or row is written, so the worker's next request is a first call. Not read: whether an open
   thread was answered (the merge does not ask), and the threads at an at-open review or when a
   recorded review is posted or replayed. A read that fails holds nothing: a NOTE says so, and the
   confirm goes on, as ``--dry-run`` does past open threads.
   RED CHECKS (ludics#2417): the merge also refuses on a red required check. So a confirm that OPEN
   THREADS lets by reads the head's checks as the merge's gate folds them (``prreview.gate.Gate``: the
   repository's advisory list, superseded runs and advisory workflows left out), and is answered with
   each red one's name and link, on the same terms: no reviewer, no post, no record. That answer is
   given once a head: it leaves ``<stem>.red-checks``, and any later request at this head is reviewed
   with no check read, so a red its worker cannot clear does not lock the review out. Red is a
   finished check run that failed, timed out or could not start. Holding nothing: one queued, running
   or cancelled, and a read that fails (a NOTE). Not read: a workflow run that failed before it made
   any check run, which the merge still refuses on, and the checks where the threads are not read.
6. The prompt, rendered through ``wavebrief.render`` from the shipped parts
   (``issue-wave/templates/review/``; a wave directory's ``review/<part>`` overrides one; adding
   ``measurement.md`` for measurement-accepted tasks), then the
   project's part when there is one: ``<wave dir>/review/project.md``, else ``review.project_part``
   read from the checkout at ``origin/<MAIN>`` (the base's copy, so a PR does not write its own
   reviewer's instructions). The prep manifest's rendered task section is included whole beside
   the issue or source. This reads that named field as prose and never searches Markdown for
   headings or scope keywords. For older or manual tasks, the reviewer can read the worker brief.
   SCOPE DECISIONS (ludics#1693): the coordinator narrows a task mid-wave in a comment on the task's
   issue (a source task's: its source issue) whose first line is ``wavedecide.scope_heading``,
   ``## Scope decision (<wave>, <task>)``, as ``wave decide`` posts it. ``scope_decisions`` reads
   the issue's comments (``gh issue view --json comments``, or a codex reviewer's issue snapshot,
   so the quoted decisions and the offline copy are one read) at every reviewer run and quotes each
   such comment whole (its line ends made LF), oldest first, in the shipped ``scope.md`` part after
   the task section, which tells the reviewer they are part of the assignment. Its boundary, a
   fail-closed allowlist: a comment counts only when its first non-blank line, stripped (``wave
   decide``'s reading), is that exact line for this wave and task, its author's association is
   OWNER, MEMBER or COLLABORATOR (anyone may comment on a public issue; those roles can edit the
   issue the reviewer judges against anyway). A decision is withdrawn by a later one, not by hiding
   it: a hidden comment is still quoted. A later decision that widens the scope again is weighed by
   a fresh at-open review: a confirm judges the change since its reviewed head, and an ordinary
   confirm after a non-blocking at-open runs no reviewer (step 5). Not read:
   other headings or spellings, another task's or wave's decisions, the comment's prose, the
   decisions ledger, and comments on any other issue or on the PR. A read that does not answer refuses the review (exit 4), so a decision is
   never dropped unread; a body that spells a placeholder (``@@NAME@@``) is refused by the render.
   A confirm's part names its round on the PR (``confirm_round``: 1 + the PR's earlier confirms,
   ``--again`` rounds and ambiguous posts included): the reviewer judges which share an area (ludics#1447).
   RAISED CEILINGS (ludics#1553): when the head holds check-prompts's word-ceiling register
   (``checkprompts.ceilings.CEILINGS``), the shipped ``ceilings.md`` part follows ``checkpoint.md``
   and quotes each line the head holds higher than the PR's fork point does, or that the fork point
   lacks, with both ceilings, the delta and the file's words at the head (``ceiling_lines``). The
   fork point is the merge base of the PR's ``baseRefOid`` and ``<sha>``, the one step 7 names to a
   gemini or codex reviewer (read here for a claude reviewer too), so a line the base lowered after
   the fork is not quoted, and neither is a line the PR lowers or leaves. What it reads is the two
   revisions' register text by ``ceilings.ENTRY`` (``ceiling_raises``'s header): not whether the
   raise was justified, which is the reviewer's to weigh, and no register at another path. Paths
   are looked up literally. A register or quoted file that git cannot list or show refuses the
   review (exit 4), and so does a register that is no regular file (exit 1: a symbolic link's blob
   would read as no lines), so a raise is never dropped unread; a head without a register adds
   nothing. A raise is quoted whatever its file is at the head: a link, or a path git's tree lookup
   does not reach (one under a linked directory), carries its delta with its count marked unread. A path that spells a
   placeholder (``@@NAME@@``) is refused by the render, as any value carrying one is.
   MEASURED INPUTS (ludics#1761): committing a measurement's results makes a new head, so the
   measurement itself ran at an earlier commit. ``measurement.md`` therefore carries one computed
   line per measurement of this worker's (``measured_lines``): what changed between the commit it
   measured and ``<sha>`` in the paths its request declared as ``inputs``. The reviewer accepts an
   earlier commit on that line, never on the PR's word; the checkpoint still names and clears
   ``<sha>`` alone. The boundary, a fail-closed allowlist. Read: the registry's records of this wave,
   this repository (letter case aside) and the worker of the prep manifest's launch record, of
   ``kind`` ``measurement``, ``concluded`` with the verdict ``pass``; of each its ``observed_sha``,
   ``inputs``, box and id; and the two commits' trees, compared whole (a rebased head's sibling
   merges included), both names of a rename counting, by prreview/measurement.py's path grammar. A
   line says an input is unchanged only when the request declared inputs, every declared pattern
   names a file at the measured commit (``src`` for ``src/`` names none) and no changed path matches
   one. Everything else leaves the exact-head rule: no launch record (the registry is not read), no
   such record, no ``inputs``, a ``settings_only`` request (ludics#1923: its inputs were released when
   it concluded), a pattern naming no file, a measured commit that cannot be fetched.
   Not read: whether the measured tree was clean, whether the declared inputs are complete (the line
   lists the other changed paths for the reviewer to judge that), what a symbolic link points to, and
   what the base changed after ``<sha>``. A registry that does not answer, or a comparison git does
   not answer, refuses the review (exit 4); a path that spells a placeholder is refused by the render.
   OWED EVIDENCE (ludics#1966; prreview/evidence.py owns the lines). The prep manifest's ``evidence``
   names are declared by ``owes`` lines under the at-open post's heading, and named in the prompt
   (``owed.md``). A new confirm reads the PR's comments, and for each finding at ``<sha>`` nobody
   answered runs the reviewer whatever the at-open verdict was, its comment quoted whole
   (``findings.md``); a verdict that does not block posts ``answered`` lines for exactly the findings
   quoted, and a ``findings.md`` of the wave that does not quote them refuses. So a finding that lands meanwhile stays open, and so does one by an author outside
   ``TRUSTED``, which is never put in a prompt: the message says the coordinator answers it. A confirm
   after a blocking one since the at-open, its post unresolved or not, always runs the reviewer. A posted confirm of
   this head is replayed, not reopened: a finding after it needs a new round (A NEW ROUND). Comments
   that do not read refuse the review (exit 4).
7. The reviewer, headless, the prompt on its stdin (``reviewer_call``). Its final message is the
   review. READ-ONLY is enforced by the CLI, not only the prompt's word, in one of two forms:

   - ``claude`` (built by ``ludics.claude.readonly_argv``): ``--strict-mcp-config`` with no
     ``--mcp-config`` bounds MCP tools by ignoring all MCP servers configured on the box, while
     ``--allowedTools`` and ``--disallowedTools`` bound built-in tools only: a fail-closed
     allowlist of the file readers, ``git -C <checkout>`` with a reading verb (``GIT_READS``),
     ``gh`` with a reading one (``GH_READS``), one exact paginated GET of the current PR's inline
     comments (including replies in resolved threads) for confirms, and the filters a pipe ends in
     (``FILTERS``). Other API paths and arguments are outside the allowlist, and editing tools are
     refused by name. What that does not stop: an allowed verb's own writing option
     (``git show --output=<file>``), and anything ``gh`` reads with the fleet's token.
   - ``codex``: ``codex exec --json -m <model> -c model_reasoning_effort=<effort> -s read-only -C
     <checkout> --ephemeral -o <answer> -``. Codex's ``read-only`` sandbox enforces no writes and no
     network, so this verb pre-fetches the PR metadata, the issue's JSON (a source task's source
     issue, whose comments a scope decision is weighed against), and inline PR comments (for
     confirms) into local snapshot files beside the prompt, and names the PR's fork
     point ``@@FORK@@`` via the shipped ``codex.md`` part so the reviewer reads the exact diff with
     ``git -C <checkout> diff <fork> <sha>`` and never calls ``gh``.
   - ``gemini`` (Antigravity's ``agy``): A CLONE (``ludics.agy``'s header says why agy's own
     permission rules cannot be the bound). The reviewer runs with every tool approved in a
     disposable local clone of the checkout at ``<sha>``, with no remote and ``origin/<MAIN>`` as
     the checkout has it: the clone is its working directory and its ``@@CHECKOUT@@``, and is
     removed after the turn (a SIGTERM, ``bg-run.sh stop``'s, included), so nothing it writes
     reaches the checkout. The part names the PR's diff as ``git diff <fork> <sha>`` in the
     clone, ``<fork>`` the merge base of the PR's ``baseRefOid`` and ``<sha>``, so the diff read is
     the reviewed head's whatever GitHub's head is meanwhile. Posting, pushing and running builds
     or suites are forbidden by the shipped ``clone.md`` part, not by a tool list.
8. THE VERDICT, below, and what it decides.
9. Under a per-PR publication lock (``reviews/<pr>.publish.lock``), the PR is read again (step 4's
   check: a recorded review, a dry run's included, is never posted on a PR that closed or whose
   head moved since), and for a ``confirm`` the active posted ``at-open`` checkpoint is revalidated
   so a concurrent ``at-open --again`` blocker can never be cleared by an in-flight confirm. Then
   the review is posted on the PR (``pr-review.sh comment --coordinator``, whose footer marks it as
   the wave's own post), the message for the worker is written, the record is written, and the row
   gets ``review=<word>@<sha8>`` (``confirm=...`` for a confirm).
   WHO SIGNS (ludics#1956): a ``claude`` reviewer's ``model`` may be an alias, which can run two
   models on one box, so the footer names the id its answer reports (``ran_model``), kept in the
   record as ``model`` for a re-run that only posts. A confirm no reviewer ran for signs as the
   at-open review it stands on. The boundary: ``modelUsage`` is read as naming the reviewer only when
   it holds exactly one entry whose key the footer takes (``REVIEW_NAME``); several are not ranked.
   Anything else signs with ``review.label``, said in a NOTE when the reviewer answers. The ``codex`` and ``gemini`` reviewers
   are named an exact model, so their posts carry the label.

THE VERDICT (and the posted form a merge reads: prreview/checkpoint.py, which owns the grammar and
the heading), a fail-closed grammar. The review's last non-blank line, trailing blanks dropped, is
the verdict line when it is, whole, one of
    VERDICT: clean                                      (or with counts, 0 blocking)
    VERDICT: suggestions                                (or with counts, 0 blocking)
    VERDICT: blocking (<n> blocking, <m> suggestions)   (the counts required)
with decimal counts of at most nine digits, and ``suggestion`` read as ``suggestions`` at any count (#1448).
Only the blocking count decides: more than zero blocks. Anything else is ``unreadable``: no such
line, another word, a count that contradicts its word (``clean (1 blocking, ...)``), a line wrapped
in backticks, text after it. Unreadable is treated as blocking, never as a
merge, and the line this verb prints says ``decision=unreadable`` for the coordinator to read the
review. What is not read: the review's prose, and whether the counts match the findings written.

THE DECISION, and the message the worker is resumed with (``<wave dir>/reviews/<stem>.message.md``):
  at-open  merge       not blocking: answer the findings in the ship-pr loop, merge when it ends
           confirm     blocking: before merging, end the turn with ``CONFIRM_REQUEST <pr> <head>``
  confirm  threads     ``MERGE NOT CLEARED <pr> <sha>``, naming the OPEN THREADS: no review ran, so there
                       is no verdict (the line says ``verdict=none``)
           checks      the same answer, naming the RED CHECKS
           cleared     ``MERGE CLEARED <pr> <sha>``
           findings    ``MERGE NOT CLEARED <pr> <sha>``: fix or rebut, then ``CONFIRM_REQUEST`` again, or
                       ``NEEDS_DESIGN <pr> <class>`` for an invariant an earlier verdict blocked on (#1767)
                       or consecutive blocks on confirm-requested machinery (#1736). The reviewer and worker
                       judge the preceding posted verdict and provenance from the PR feed, not the round count;
                       from confirm round ``STEER_ROUND`` on, a steer to enforce it more simply
  either   unreadable  as ``confirm`` / ``findings``, saying no verdict line was read

THE RECOVERY BOUNDARY. A re-run of the same call is the recovery. The record
(``reviews/<pr>-<kind>-<sha12>.json``) is written once the review is parsed and again once it is
posted, so a call that died after the reviewer answered posts that review and does not buy another,
and a ``--dry-run``'s review is the one a later real call posts. Not recovered: a comment whose
answer was lost (``pr-review.sh comment`` exit 3 may have posted; the refusal says to read the PR,
and ``--posted <url>`` records the comment found there), and a board write that failed (a NOTE; the
record, not the row, is what a later step reads).

A NEW ROUND ON THE SAME HEAD is asked for, never inferred. A worker that answers a blocking confirm
with a rebuttal and no commit asks again at the same SHA, and so does a retry of a call whose line
was lost; nothing here can tell the two apart, and the second must not buy a review. So the same
call replays its record, and ``--again`` starts the new round: it needs a posted record of this
PR, kind and head, moves that record's files aside as ``<stem>.r<n>.*`` (the comment stays on the
PR), and reviews as a first call does. Whoever resumes the worker knows which it is: a new request
from the worker is a new round. ``--asked <YYYY-MM-DDThh:mm:ssZ>``, the driver's form, says when the
request was made, and the call decides under its lock: a record whose review began before then
(``began``; ``at`` in a record without it) answered an earlier request, whoever made it, and is set
aside for a new round; one begun since is this request's, and replays (ludics#2406). So an unposted
review older than the request, a ``--dry-run``'s included, is not posted as its answer, and one whose
post is ambiguous refuses until it is resolved. By hand, where no time is given, the same call
replays and ``--again`` is yours to add. A confirm with no record at all takes ``--again`` as a first call:
the request before it was answered with its OPEN THREADS or RED CHECKS, which its caller cannot tell
from a review.

``--dry-run`` renders, runs the reviewer and writes the files; it takes no lease, checks the PR's
head only as a NOTE (so a merged PR can be reviewed for a trial), posts nothing and sets no row.

Exit: 0 reviewed (whatever the verdict), or a confirm answered with OPEN THREADS or RED CHECKS; 1 refused; 2 usage;
4 the anchor, GitHub or the reviewer did not answer, the reviewer's timeout included: no verdict, and
nothing posted.
"""

import contextlib
import fcntl
import functools
import glob
import json
import os
import re
import shlex
import shutil
import signal
import tempfile
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from typing import Any, cast

from ludics import agy, claude, cli, proc
from ludics.checkprompts.ceilings import CEILINGS, ceiling_raises, words
from ludics.fleetworker.briefparts import REVIEW_NAMES, REVIEW_PART_NAMES
from ludics.fleetworker.config import Config
from ludics.fleetworker.execution import field, listing, records_of
from ludics.fleetworker.identity import die
from ludics.fleetworker.inputs import DIFF, FETCH_TIMEOUT, FILES
from ludics.fleetworker.lease import LEASE_LOST_STATUS, anchor_gate
from ludics.fleetworker.takeover import gh_json
from ludics.fleetworker.transport import run, substitution
from ludics.fleetworker.wave import REVIEW_NAME, USAGE, Review, Wave, load_wave, utc_now
from ludics.fleetworker.wavebrief import Part, render, write_atomically
from ludics.fleetworker.wavedecide import scope_heading
from ludics.fleetworker.wavelaunch import Record, record_of
from ludics.fleetworker.waveprep import SHA40, TASK, TEMPLATES, subject
from ludics.prreview.advisoryreds import TRUSTED
from ludics.prreview.checkpoint import (
    ACCEPTANCES, LABEL_SUFFIX, UNREADABLE, Verdict, comment_id, headed, heading, parse_verdict,
)
from ludics.prreview.core import json_stream, shell_quote
from ludics.prreview import evidence
from ludics.prreview.knobs import threads_page_cap
from ludics.prreview.measurement import hits, measures, unmatched
from ludics.prreview.reply import thread_url
from ludics.prreview.shtext import tab_fields
from ludics.prreview.threads import OpenThreads, WalkRejected, WalkUnread, threads_advice, unresolved_threads

KINDS = ("at-open", "confirm")
SHIPPED = ("checkpoint.md", "ceilings.md", "clone.md", "codex.md", "issue.md", "source.md", "scope.md", "owed.md", "findings.md",
           "confirm.md", "measurement.md", "verdict.md")
# This module's names for the leaf's review tables.
COMMON_NAMES = REVIEW_NAMES
PART_NAMES = REVIEW_PART_NAMES
# The confirm round from which a blocking confirm's message steers a recurring invariant to a simpler enforcement,
# a stuck parser to accepting less (ludics#1447).
STEER_ROUND = 3
ASKED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")  # utc_now's form, which sorts as it reads
LISTING_TIMEOUT = 60.0  # the registry's read for MEASURED INPUTS
SHOWN_PATHS = 60  # a MEASURED INPUTS line names this many paths of a list, and counts the rest
PR_NUMBER = re.compile(r"[1-9][0-9]*")


GIT_READS = ("show", "diff", "log", "cat-file", "ls-tree", "grep", "blame", "merge-base", "rev-parse", "rev-list")
GH_READS = ("pr view", "pr diff", "issue view")
FILTERS = ("head", "tail", "wc", "grep")


def reviewer_call(call: "Call", prompt: str) -> tuple[str, list[str], bytes]:
    """The tool, its arguments and its stdin that run ``review.kind`` headless under READ-ONLY (the
    header, step 7). wave.py's ``REVIEW_KINDS`` is the allowlist; a kind without a line here cannot be parsed."""
    review, checkout = call.review, call.wave.checkout
    if review.kind == "claude":
        allowed = ([f"Bash(git -C {checkout} {verb}:*)" for verb in GIT_READS] + [f"Bash(gh {verb}:*)" for verb in GH_READS]
                   + [f"Bash({name}:*)" for name in FILTERS] + ["Read", "Grep", "Glob"])
        if call.kind == "confirm":
            allowed.append(f"Bash({call.inline_comments})")
        return "claude", claude.readonly_argv(
            review.model,
            claude.ToolRules(allowed, ("Edit", "Write", "NotebookEdit")),
            effort=review.effort,
            persist=False,
        ), prompt.encode("utf-8", "surrogateescape")
    if review.kind == "gemini":
        return "agy", agy.argv(review.model), agy.message(prompt)
    if review.kind == "codex":
        return "codex", codex_argv(review.model, review.effort, checkout, call.answer), \
            prompt.encode("utf-8", "surrogateescape")
    raise AssertionError(f"no reviewer for kind {review.kind}")


def codex_argv(model: str, effort: str, checkout: str, answer: str) -> list[str]:
    """``codex exec`` headless in its ``read-only`` sandbox rooted at ``checkout`` (the header, step
    7), the prompt on stdin and the final message written to ``answer``; ``wave ab judge``'s too."""
    return ["exec", "--json", "-m", model, "-c", f"model_reasoning_effort={effort}",
            "-s", "read-only", "-C", checkout, "--ephemeral", "-o", answer, "-"]


def _codex_jsonl_message(stdout: str) -> str:
    """Last completed ``agent_message`` text from ``codex exec --json`` stdout, or ""."""
    last = ""
    for raw in stdout.split("\n"):
        try:
            event: Any = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        fields = cast(dict[str, Any], event)
        item = fields.get("item")
        if fields.get("type") == "item.completed" and isinstance(item, dict):
            item_d = cast(dict[str, Any], item)
            text = item_d.get("text")
            if item_d.get("type") == "agent_message" and isinstance(text, str) and text.strip():
                last = text
    return last


def final_message(kind: str, stdout: str, answer_file: str = "") -> tuple[str, str]:
    """The reviewer's final message, or "" and why there is none."""
    if kind == "gemini":
        text, _, why = agy.result(stdout, review=True)
        return text, why
    if kind == "codex":
        if answer_file and os.path.isfile(answer_file):
            try:
                with open(answer_file, encoding="utf-8", errors="surrogateescape") as f:
                    written = f.read()
                if written.strip():
                    return written, ""
            except OSError:
                pass
        fallback = _codex_jsonl_message(stdout)
        if fallback:
            return fallback, ""
        return "", "it ended with no final message"
    try:
        answer: Any = json.loads(stdout)
    except ValueError:
        answer = None
    data = cast(dict[str, Any], answer) if isinstance(answer, dict) else {}
    text = data.get("result")
    if data.get("is_error") is not False or not (isinstance(text, str) and text.strip()):
        return "", "it ended with no final message"
    return text, ""


def ran_model(stdout: str) -> tuple[str, str]:
    """The model id a ``claude`` reviewer's answer reports (WHO SIGNS, the header), or "" and why there is none.
    ``stdout`` is one ``final_message`` read a review from: a JSON object."""
    usage: Any = json.loads(stdout).get("modelUsage")
    ids = list(cast(dict[str, Any], usage)) if isinstance(usage, dict) else []
    if not ids:
        return "", "its answer reports no modelUsage"
    if len(ids) > 1:
        return "", f"its modelUsage names {len(ids)} models ({', '.join(map(shell_quote, ids))})"
    if not REVIEW_NAME.fullmatch(ids[0]):
        return "", f"its modelUsage names {shell_quote(ids[0])}, which a footer does not take"
    return ids[0], ""


def judge_model_ran(family: str, stdout: str) -> tuple[str, str]:
    """The model id a judge's answer reports, for ``wave audit-critiques``' and ``wave ab judge``'s
    records, or "" and why it is unknown. Only claude's answer is read (``ran_model``): codex's events name
    no model, and agy's ``init`` event is not read, since it may only echo the ``--model`` it was given."""
    return ran_model(stdout) if family == "claude" else ("", f"a {family} judge's answer is not read for a model id")


def decision_of(kind: str, verdict: Verdict) -> str:
    """THE DECISION (the header)."""
    if verdict.word == "unreadable":
        return "unreadable"
    if kind == "at-open":
        return "confirm" if verdict.blocks else "merge"
    return "findings" if verdict.blocks else "cleared"


class Stop(Exception):
    """A refusal or failure: its exit status and its line."""

    def __init__(self, rc: int, line: str) -> None:
        super().__init__(line)
        self.rc = rc
        self.line = line


@dataclass
class Call:
    wave: Wave
    review: Review
    task: str
    pr: str
    sha: str
    kind: str
    issue_ref: str  # "" for a --source task
    source_ref: str  # "" for an issue task
    number: str
    dry_run: bool
    posted: str  # --posted <url>: the comment an ambiguous post left, found on the PR
    again: bool = False  # --again: a new round on a head already reviewed and posted
    task_section: str = ""
    acceptance: str = ""  # "" or "measurement" (ludics#1412)
    worker: str = ""  # the prep manifest's launch record's worker, "" without one (MEASURED INPUTS)
    owed: tuple[str, ...] = ()  # the prep manifest's evidence names (OWED EVIDENCE)
    findings: tuple[evidence.Event, ...] = ()  # a confirm's unanswered findings, as quoted to its reviewer
    quoted: str = ""  # those findings' comments
    outside: tuple[str, ...] = ()  # the comments of unanswered findings by authors outside TRUSTED
    blocked_by: str = ""  # the blocking confirm since a non-blocking at-open: its URL, or its file when the post is unresolved
    clone: str = ""  # a gemini reviewer's clone, its working directory (step 7)
    fork: str = ""  # the merge base of the PR's baseRefOid and <sha>, named to a gemini or codex reviewer
    pr_file: str = ""  # a codex reviewer's snapshotted PR metadata JSON
    issue_file: str = ""  # a codex reviewer's snapshotted issue JSON (when issue_ref)
    comments_file: str = ""  # a codex reviewer's snapshotted PR inline comments JSON (for confirm)
    answer_file: str = ""  # fresh per-invocation codex -o path (set by run_reviewer)
    model: str = ""  # the id the post is signed with, "" for the label (WHO SIGNS)
    asked: str = ""  # --asked: when the request was made, which decides ``again`` (A NEW ROUND)
    began: str = ""  # when the recorded review began
    confirm_round: int = 0  # a confirm's round on this PR (``confirm_round``, set by reviewed, ludics#1447)

    def path(self, *parts: str) -> str:
        return os.path.join(self.wave.directory, *parts)

    @property
    def stem(self) -> str:
        return self.path("reviews", f"{self.pr}-{self.kind}-{self.sha[:12]}")

    @property
    def red_named(self) -> str:
        """The mark that a confirm at this head was answered with its RED CHECKS."""
        return self.stem + ".red-checks"

    @property
    def answer(self) -> str:
        return self.answer_file or (self.stem + ".answer.md")

    @property
    def where(self) -> str:
        return f"{self.wave.repository}#{self.pr} {self.kind} at {self.sha[:8]}"

    @property
    def inline_comments(self) -> str:
        return f"gh api --method GET --paginate repos/{self.wave.repository}/pulls/{self.pr}/comments"

    def refused(self, why: str, rc: int = 1) -> Stop:
        word = "REFUSED" if rc == 1 else "NO VERDICT"
        return Stop(rc, f"WAVE REVIEW {word} {self.task}: {self.where}: {why}")


def task_manifest(wave: Wave, task: str) -> tuple[Record | None, str, str, tuple[str, ...]]:
    """The prep record, rendered task section, acceptance mode and owed evidence, if recorded by prep."""
    path = os.path.join(wave.directory, "prep", f"{task}.json")
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except FileNotFoundError:
        return None, "", "", ()
    except (OSError, ValueError) as exc:
        die(f"wave review: cannot read prep manifest {path!r} ({exc})")
    manifest = cast(dict[str, Any], data) if isinstance(data, dict) else {}
    if manifest.get("task") != task or manifest.get("wave") != wave.wave:
        die(f"wave review: prep manifest {path!r} belongs to a different task or wave")
    raw_acc: Any = manifest.get("acceptance", "")
    if not isinstance(raw_acc, str) or (raw_acc and raw_acc not in ACCEPTANCES):
        die(f"wave review: prep manifest {path!r} has invalid acceptance {raw_acc!r}")
    declared: Any = manifest.get("evidence", [])
    if declared != [] and (problem := evidence.names_problem(declared)):
        die(f"wave review: prep manifest {path!r}: {problem}")
    if "launch" not in manifest:
        return None, "", raw_acc, tuple(declared)
    launch = record_of(manifest["launch"])
    if launch is None or launch.wave != wave.wave or launch.repository != wave.repository or not launch.number.isdigit():
        die(f"wave review: prep manifest {path!r} needs a launch record for this wave and repository")
    recorded: Any = manifest.get("task_section", "")
    if not isinstance(recorded, str):
        die(f"wave review: prep manifest {path!r} has a non-text task section")
    return launch, recorded, raw_acc, tuple(declared)


def parse(args: list[str]) -> Call:
    if len(args) < 4 or any(word.startswith("--") for word in args[:4]):
        die(f"wave review: name the wave file, the task, the PR and its head; usage: {USAGE}")
    path, task, pr, sha = args[:4]
    opts = {"--kind": "", "--issue": "", "--source": "", "--posted": "", "--asked": ""}
    acceptance_opt: str | None = None
    dry_run = again = False
    rest = args[4:]
    i = 0
    while i < len(rest):
        word = rest[i]
        if word in ("--dry-run", "--again"):
            dry_run, again = dry_run or word == "--dry-run", again or word == "--again"
            i += 1
            continue
        if word == "--acceptance":
            if i + 1 >= len(rest):
                die(f"wave review: --acceptance needs a value; usage: {USAGE}")
            acceptance_opt = rest[i + 1]
            i += 2
            continue
        if word not in opts or i + 1 >= len(rest):
            die(f"wave review: {'unknown option ' + word if word not in opts else word + ' needs a value'}; usage: {USAGE}")
        opts[word] = rest[i + 1]
        i += 2
    wave = load_wave(path, "review")
    if not wave.has_review():
        die(f"wave review: {path} names no reviewer (a review object: kind, model or by_kind; wave.py's header)")
    if "MAIN" not in wave.vars:
        die(f"wave review: {path} names no vars.MAIN, the base branch the reviewer reads the PR against")
    if not TASK.fullmatch(task):
        die(f"wave review: task {task!r} does not match {TASK.pattern}")
    if not PR_NUMBER.fullmatch(pr.lstrip("#")):
        die(f"wave review: a PR is its number, not {pr!r}")
    if not SHA40.fullmatch(sha):
        die(f"wave review: the head is a full commit SHA, not {sha!r}")
    if opts["--kind"] not in KINDS:
        die(f"wave review: --kind is one of {', '.join(KINDS)}, not {opts['--kind']!r}")
    if acceptance_opt is not None and acceptance_opt not in ACCEPTANCES:
        die(f"wave review: --acceptance is one of {', '.join(ACCEPTANCES)}, not {acceptance_opt!r}")
    if opts["--posted"] and dry_run:
        die("wave review: --posted records a comment a real call left; it takes no --dry-run")
    if again and (dry_run or opts["--posted"]):
        die("wave review: --again starts a new round, to be reviewed and posted; it takes no --dry-run and no --posted")
    if opts["--asked"] and (again or dry_run or opts["--posted"]):
        die("wave review: --asked decides itself whether the request is a new round; it takes no --again, no --dry-run and no --posted")
    if opts["--asked"] and not ASKED.fullmatch(opts["--asked"]):
        die(f"wave review: --asked is a UTC time as YYYY-MM-DDThh:mm:ssZ, not {opts['--asked']!r}")
    launch, task_section, manifest_acceptance, owed = task_manifest(wave, task)
    worker_kind = launch.kind if launch is not None else wave.kind
    selected = wave.review_for(worker_kind)
    if selected is None:
        die(f"wave review: {path} names no reviewer for worker kind {worker_kind!r}")
    if launch is not None and not (opts["--issue"] or opts["--source"]):
        opts["--issue" if launch.issue_ref else "--source"] = launch.number
    number, issue_ref, source_ref = subject(wave, task, opts["--issue"], opts["--source"], "review")
    if launch is not None and (number != launch.number or issue_ref != launch.issue_ref):
        die(f"wave review: the subject {issue_ref or source_ref!r} differs from prep for {task!r}; review the prepared subject")
    acceptance = manifest_acceptance or (acceptance_opt or "")
    return Call(wave, selected, task, pr.lstrip("#"), sha, opts["--kind"], issue_ref, source_ref, number, dry_run,
                opts["--posted"], again, task_section, acceptance, launch.worker if launch is not None else "", owed,
                asked=opts["--asked"])


# --- the record -----------------------------------------------------------------------------------

def read_record(path: str) -> dict[str, Any] | None:
    """A record this verb wrote, or None when nothing is at ``path``. One it cannot read as its own raises."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} is no readable review record ({exc})") from None
    verdict: Any = cast(dict[str, Any], data).get("verdict") if isinstance(data, dict) else None
    if not (isinstance(verdict, dict) and isinstance(cast(dict[str, Any], verdict).get("word"), str)):
        raise ValueError(f"{path} is no review record (no verdict)")
    return cast(dict[str, Any], data)


def verdict_of(record: dict[str, Any]) -> Verdict:
    raw = cast(dict[str, Any], record["verdict"])

    def count(key: str) -> int:
        value = raw.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    word = str(raw["word"])
    if word not in ("clean", "suggestions", "blocking"):
        return UNREADABLE
    return Verdict(word, count("blocking"), count("suggestions"), str(raw.get("line", "")))


def record_acceptance(record: dict[str, Any], path: str) -> str:
    raw: Any = record.get("acceptance", "")
    if not isinstance(raw, str) or (raw and raw not in ACCEPTANCES):
        raise ValueError(f"{path} has invalid acceptance {raw!r}")
    return raw


def at_open_ref(earlier: dict[str, Any] | None) -> dict[str, str] | None:
    """Immutable identity of the ``at-open`` checkpoint a confirm reviewed, for revalidation."""
    if earlier is None:
        return None
    return {
        "sha": str(earlier.get("sha") or ""),
        "at": str(earlier.get("at") or ""),
        "comment": str(earlier.get("comment") or ""),
        "decision": str(earlier.get("decision") or ""),
        "acceptance": str(earlier.get("acceptance") or ""),
    }


def write_record(
    call: Call,
    verdict: Verdict,
    comment: str,
    dry_run: bool,
    *,
    synthetic: bool = False,
    reviewed_at_open: dict[str, str] | None = None,
    post_attempted: bool = False,
) -> None:
    acceptance = {"acceptance": call.acceptance} if call.acceptance else {}
    synth = {"synthetic": True} if synthetic else {}
    reviewed = {"reviewed_at_open": reviewed_at_open} if reviewed_at_open is not None else {}
    attempted = {"post_attempted": True} if (post_attempted and not comment) else {}
    owed = {"evidence": list(call.owed)} if call.kind == "at-open" and call.owed else {}
    outside = {"outside": list(call.outside)} if call.outside else {}
    rnd = {"confirm_round": call.confirm_round} if call.confirm_round else {}
    model = {"model": call.model} if call.model else {}
    began = {"began": call.began} if call.began else {}
    write_atomically(call.stem + ".json", json.dumps({
        "task": call.task, "pr": call.pr, "kind": call.kind, "sha": call.sha, "at": utc_now(),
        "verdict": {"word": verdict.word, "blocking": verdict.blocking, "suggestions": verdict.suggestions, "line": verdict.line},
        "decision": decision_of(call.kind, verdict), "review": call.stem + ".md", "message": call.stem + ".message.md",
        "comment": comment, "dry_run": dry_run, **acceptance, **synth, **reviewed, **attempted, **owed, **outside, **rnd, **model, **began}, indent=1) + "\n")


def confirm_records(call: Call) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every confirm record of this PR, archived ``--again`` rounds included, with its absolute path.
    One that cannot be read as a record refuses the call."""
    name = re.compile(re.escape(call.pr) + r"-confirm-[0-9a-f]{12}(\.r[0-9]+)?\.json")
    for path in glob.glob(glob.escape(call.path("reviews")) + f"/{call.pr}-confirm-*.json"):
        if not name.fullmatch(os.path.basename(path)):
            continue
        try:
            record = read_record(path)
        except ValueError as exc:
            raise call.refused(str(exc)) from None
        if record is not None:
            yield os.path.abspath(path), record


def posted_confirms(call: Call) -> list[dict[str, Any]]:
    """All posted confirm records of this PR, including archived ``--again`` rounds."""
    return [record for _, record in confirm_records(call) if record.get("comment") and isinstance(record.get("at"), str)]


def confirm_round(call: Call, record: dict[str, Any] | None) -> int:
    """A confirm's round on this PR (ludics#1447). A record of this call keeps the round its review was
    rendered with (recovery never renumbers it); otherwise 1 + the PR's other confirm records that were
    posted, or whose post was attempted and left ambiguous (it may be on GitHub: counted, so a lost answer
    never delays the round-3 steer). ``--again`` rounds set aside count; this call's own record never does."""
    kept: Any = record.get("confirm_round") if record is not None else None
    if isinstance(kept, int) and not isinstance(kept, bool) and kept > 0:
        return kept
    own_record = os.path.abspath(call.stem + ".json")
    return 1 + sum(1 for path, other in confirm_records(call)
                   if path != own_record and (other.get("comment") or other.get("post_attempted")))


def confirm_short_circuits(call: Call, earlier: dict[str, Any] | None) -> bool:
    """Whether a confirm may clear synthetically without invoking the peer reviewer.

    Also carries measurement acceptance forward from ``earlier`` and from any posted measurement
    confirm on the PR so a PR upgraded via ``confirm --acceptance measurement`` stays measurement-gated,
    and notes in ``call.blocked_by`` a blocking confirm since ``earlier``, which none clears unreviewed.
    """
    if earlier is None:
        return False
    try:
        earlier_acc = record_acceptance(earlier, str(earlier.get("review", "at-open")))
    except ValueError as exc:
        raise call.refused(str(exc)) from None
    all_confirms = posted_confirms(call)
    confirm_has_measurement = False
    for prior in all_confirms:
        try:
            if record_acceptance(prior, str(prior.get("review", "confirm"))) == "measurement":
                confirm_has_measurement = True
        except ValueError as exc:
            raise call.refused(str(exc)) from None
    if (earlier_acc == "measurement" or confirm_has_measurement) and not call.acceptance:
        call.acceptance = "measurement"
    earlier_id = comment_id(str(earlier.get("comment") or ""))
    since_at_open: list[dict[str, Any]] = []
    for prior in all_confirms:
        prior_id = comment_id(str(prior.get("comment") or ""))
        if earlier_id is not None and prior_id is not None:
            if prior_id > earlier_id:
                since_at_open.append(prior)
        else:
            # Without numeric GitHub comment IDs on both records, never assume the prior confirm
            # predates at-open (fail closed and invoke the peer reviewer).
            since_at_open.append(prior)
    # Any confirm whose live post() was attempted and left unresolved (post_attempted=True,
    # comment="" — e.g. exit 3 or mid-post crash) may already be on GitHub; never short-circuit past it.
    own_record = os.path.abspath(call.stem + ".json")
    unresolved = [(path, rec) for path, rec in confirm_records(call)
                  if path != own_record and not rec.get("comment") and rec.get("post_attempted")]
    blocking = [str(prior.get("comment")) for prior in since_at_open if verdict_of(prior).blocks]
    blocking += [path[:-5] + ".md" for path, rec in unresolved if verdict_of(rec).blocks]
    call.blocked_by = blocking[0] if blocking else ""
    return (
        not verdict_of(earlier).blocks
        and not call.blocked_by
        and (
            call.acceptance != "measurement"
            or (
                str(earlier["sha"]) == call.sha
                and earlier_acc == "measurement"
                and not call.again
                and not since_at_open
                and not unresolved
            )
        )
    )


def at_open_record(call: Call, *, posted_only: bool = False) -> dict[str, Any] | None:
    """The newest at-open record of this PR in the wave directory (step 5).

    When ``posted_only`` is True (live confirms):
    - Unpublished records whose ``post()`` was never attempted (``--dry-run`` records or reviews
      aborted at ``check_head`` / definite non-post before posting) are skipped so an unpublished
      record never masks a posted checkpoint or deadlocks later heads.
    - Unposted records with ``post_attempted=True`` (from ``pr-review.sh comment`` exit 3 or a
      crash mid-``post()``) refuse the confirm until posting or ``--posted`` recovery finishes, so
      a confirm never falls back to an older archived clean ``at-open``.
    - When multiple posted ``at-open`` records exist (including archived ``.r<n>.json`` rounds),
      selection requires distinct numeric GitHub comment IDs (``#issuecomment-<id>`` or
      ``/issues/comments/<id>``); if local URLs cannot establish order, live confirmation refuses
      rather than falling back to local ``at``.
    """
    found: list[dict[str, Any]] = []
    pattern = r"-at-open-[0-9a-f]{12}(\.r[0-9]+)?\.json" if posted_only else r"-at-open-[0-9a-f]{12}\.json"
    name = re.compile(re.escape(call.pr) + pattern)  # a record, not its <stem>.run.json
    for path in sorted(glob.glob(glob.escape(call.path("reviews")) + f"/{call.pr}-at-open-*.json")):
        if not name.fullmatch(os.path.basename(path)):
            continue
        try:
            record = read_record(path)
        except ValueError as exc:
            raise call.refused(str(exc)) from None
        if record is None or not (isinstance(record.get("sha"), str) and isinstance(record.get("at"), str)):
            continue
        if posted_only and not record.get("comment"):
            if record.get("post_attempted"):
                raise call.refused(
                    f"an unposted live at-open review of #{call.pr} ({os.path.basename(path)}) has an ambiguous"
                    " publication; finish posting it, record it with --posted <URL>, or remove the record if"
                    " nothing was posted on GitHub before confirming"
                )
            continue
        sibling_md = path[:-5] + ".md"
        if os.path.isfile(sibling_md):
            record = {**record, "review": sibling_md}
        found.append(record)
    if not found:
        return None
    if len(found) == 1:
        return found[0]
    ids = [comment_id(str(r.get("comment") or "")) for r in found]
    parsed_ids = [cid for cid in ids if cid is not None]
    if len(parsed_ids) == len(found) and len(set(parsed_ids)) == len(found):
        return max(zip(found, parsed_ids, strict=True), key=lambda pair: pair[1])[0]
    if posted_only:
        raise call.refused(
            f"cannot determine the latest posted at-open checkpoint of #{call.pr} from local comment URLs"
            " (expected distinct GitHub comment URLs ending in #issuecomment-<id> or /issues/comments/<id>);"
            " nothing posted"
        )
    return max(found, key=lambda r: (str(r["at"]), 1 if verdict_of(r).blocks else 0))


def set_aside(call: Call) -> None:
    """A NEW ROUND (the header): this stem's files moved to ``<stem>.r<n>.*``, but the lock and the
    RED CHECKS mark, which holds for every later round at this head."""
    directory, base = os.path.split(call.stem)
    n = 1
    while glob.glob(glob.escape(call.stem) + f".r{n}.*"):
        n += 1
    for name in sorted(os.listdir(directory)):
        if name.startswith(base + ".") and name not in (base + ".lock", os.path.basename(call.red_named)) and not re.fullmatch(r"r[0-9]+\..*", name[len(base) + 1:]):
            os.replace(os.path.join(directory, name), os.path.join(directory, f"{base}.r{n}.{name[len(base) + 1:]}"))


# --- the reads ------------------------------------------------------------------------------------

def check_head(cfg: Config, call: Call) -> None:
    """Step 4's GitHub read. Under --dry-run a difference is a NOTE."""
    got = gh_json(cfg, ["pr", "view", call.pr, "--repo", call.wave.repository, "--json", "state,headRefOid"])
    if isinstance(got, str):
        raise call.refused(f"the PR could not be read ({got})", 4)
    data = cast(dict[str, Any], got) if isinstance(got, dict) else {}
    state, head = data.get("state"), data.get("headRefOid")
    why = (f"the PR is {state}, not open" if state != "OPEN" else
           f"the PR's head is {head}, not {call.sha}: a review answers the head the worker asked at" if head != call.sha else "")
    if why and not call.dry_run:
        raise call.refused(f"{why}; nothing reviewed")
    if why:
        cli.say(f"WAVE REVIEW NOTE {call.task}: {why} (--dry-run goes on)")


def git(call: Call, *args: str, timeout: float | None = None) -> proc.Completed:
    return proc.run_tool("git", ["-C", call.wave.checkout, *args], timeout=timeout)


def fetch_head(call: Call) -> None:
    """Step 4's fetch: the head a commit of the checkout, nothing checked out."""
    if git(call, "cat-file", "-e", f"{call.sha}^{{commit}}").rc == 0:
        return
    done = git(call, "fetch", "-q", "origin", f"refs/pull/{call.pr}/head", timeout=FETCH_TIMEOUT)
    if done.rc != 0:
        raise call.refused(f"refs/pull/{call.pr}/head could not be fetched into {call.wave.checkout}"
                           f" ({done.stderr.strip()[-200:]})", 4)
    if git(call, "cat-file", "-e", f"{call.sha}^{{commit}}").rc != 0:
        raise call.refused(f"{call.sha} is no commit of {call.wave.checkout} after fetching refs/pull/{call.pr}/head")


def read_part(call: Call, name: str) -> Part:
    """A part: the wave directory's ``review/<name>``, else the shipped one."""
    for path in (call.path("review", name), os.path.join(TEMPLATES, "review", name)):
        try:
            with open(path, encoding="utf-8", errors="surrogateescape") as f:
                return Part(path, f.read())
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise call.refused(f"cannot read {path} ({exc.strerror})") from None
    raise call.refused(f"the shipped part {os.path.join(TEMPLATES, 'review', name)} is missing")


def project_part(call: Call) -> Part | None:
    """Step 6's project part, or None when the wave has none."""
    own = call.path("review", "project.md")
    try:
        with open(own, encoding="utf-8", errors="surrogateescape") as f:
            return Part(own, f.read())
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise call.refused(f"cannot read {own} ({exc.strerror})") from None
    where = call.review.project_part
    if not where:
        return None
    rev = f"origin/{call.wave.vars['MAIN']}"
    shown = git(call, "show", f"{rev}:{where}")
    if shown.rc != 0:
        raise call.refused(f"the project's review part {where} cannot be read in {call.wave.checkout} at {rev}"
                           f" ({shown.stderr.strip()[-200:]})")
    return Part(f"{os.path.join(call.wave.checkout, where)} at {rev}", shown.stdout)


def _pr_fork(cfg: Config, call: Call, *, with_meta: bool = False) -> tuple[str, str]:
    """Resolve the PR's merge-base fork point against ``call.sha`` (and optionally return raw PR JSON)."""
    from ludics.fleetworker.execution import gh_timeout

    fields = "title,body,headRefOid,baseRefOid,comments,reviews" if with_meta else "baseRefOid"
    view = proc.run_tool("gh", ["pr", "view", call.pr, "--repo", call.wave.repository, "--json", fields],
                         timeout=gh_timeout(cfg))
    try:
        data: Any = json.loads(view.stdout) if view.rc == 0 else None
    except ValueError:
        data = None
    base = cast(dict[str, Any], data).get("baseRefOid") if isinstance(data, dict) else None
    if not (isinstance(base, str) and SHA40.fullmatch(base)):
        raise call.refused(f"the PR's baseRefOid could not be read (gh exit {view.rc}); nothing reviewed", 4)
    if git(call, "cat-file", "-e", f"{base}^{{commit}}").rc != 0 and \
            git(call, "fetch", "-q", "origin", base, timeout=FETCH_TIMEOUT).rc != 0:
        raise call.refused(f"the PR's base {base[:12]} could not be fetched into {call.wave.checkout}; nothing reviewed", 4)
    fork = git(call, "merge-base", base, call.sha)
    if fork.rc != 0:
        raise call.refused(f"the PR's fork point could not be read in {call.wave.checkout}; nothing reviewed", 4)
    return fork.stdout.strip(), view.stdout


@contextlib.contextmanager
def review_clone(cfg: Config, call: Call) -> Generator[None]:
    """A gemini reviewer's working directory and the PR's fork point (the header, step 7); the
    clone is removed afterwards whatever happened, a SIGTERM included."""
    fork_sha, _ = _pr_fork(cfg, call)
    main = git(call, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{call.wave.vars['MAIN']}")
    if main.rc != 0:
        raise call.refused(f"origin/{call.wave.vars['MAIN']} could not be read in"
                           f" {call.wave.checkout}; nothing reviewed", 4)

    def stopped(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, stopped)
    parent = tempfile.mkdtemp(prefix="wave-review-")
    try:
        clone = os.path.join(parent, "clone")
        why = agy.clone(call.wave.checkout, call.sha, clone, call.stem,
                        {f"refs/remotes/origin/{call.wave.vars['MAIN']}": main.stdout.strip()})
        if why:
            raise call.refused(f"the reviewer's clone could not be made: {why}; nothing reviewed", 4)
        call.clone, call.fork = clone, fork_sha
        yield
    finally:
        shutil.rmtree(parent, ignore_errors=True)
        call.clone = call.fork = ""
        signal.signal(signal.SIGTERM, previous)


@contextlib.contextmanager
def codex_context(cfg: Config, call: Call) -> Generator[None]:
    """Snapshot GitHub data to local files for a read-only codex reviewer (no network in sandbox)."""
    from ludics.fleetworker.execution import gh_timeout

    timeout = gh_timeout(cfg)
    fork_sha, pr_json = _pr_fork(cfg, call, with_meta=True)
    pr_file = call.stem + ".pr.json"
    write_atomically(pr_file, pr_json)
    issue_file = ""
    if call.number:  # the task's issue, or a source task's source issue (its comments may hold binding decisions)
        issue = proc.run_tool(
            "gh", ["issue", "view", call.number, "--repo", call.wave.issue_repository,
                   "--json", "number,title,body,comments"], timeout=timeout,
        )
        if issue.rc != 0 or not issue.stdout.strip():
            raise call.refused(f"the issue {call.issue_ref or call.source_ref} could not be read (gh exit {issue.rc}); nothing reviewed", 4)
        issue_file = call.stem + ".issue.json"
        write_atomically(issue_file, issue.stdout)
    comments_file = ""
    if call.kind == "confirm":
        comments = proc.run_tool(
            "gh", ["api", "--method", "GET", "--paginate", f"repos/{call.wave.repository}/pulls/{call.pr}/comments"],
            timeout=timeout,
        )
        if comments.rc != 0:
            raise call.refused(f"PR inline comments could not be read (gh exit {comments.rc}); nothing reviewed", 4)
        comments_file = call.stem + ".comments.json"
        write_atomically(comments_file, comments.stdout)
    if os.path.lexists(call.answer):
        os.remove(call.answer)
    call.fork, call.pr_file, call.issue_file, call.comments_file = fork_sha, pr_file, issue_file, comments_file
    try:
        yield
    finally:
        call.fork = call.pr_file = call.issue_file = call.comments_file = ""


REGULAR = ("100644", "100755")


def mode_at(call: Call, rev: str, path: str) -> str:
    """``path``'s entry mode at ``rev`` in the checkout, read literally (no pathspec magic), ``""``
    when the tree has no such entry (a path through a linked directory included: git's tree lookup
    does not follow links). A listing git does not answer refuses (exit 4)."""
    listed = git(call, "--literal-pathspecs", "ls-tree", "-z", rev, "--", path)
    if listed.rc != 0:
        raise call.refused(f"{shell_quote(path)} could not be listed at {rev[:12]} in {shell_quote(call.wave.checkout)}"
                           f" ({listed.stderr.strip()[-200:]}); nothing reviewed", 4)
    return listed.stdout.split(" ", 1)[0] if listed.stdout else ""


def text_at(call: Call, rev: str, path: str) -> str:
    """A regular file's text at ``rev``; a read git does not answer refuses (exit 4)."""
    shown = git(call, "show", f"{rev}:{path}")
    if shown.rc != 0:
        raise call.refused(f"{shell_quote(path)} could not be read at {rev[:12]} in {shell_quote(call.wave.checkout)}"
                           f" ({shown.stderr.strip()[-200:]}); nothing reviewed", 4)
    return shown.stdout


def register_at(call: Call, rev: str) -> str | None:
    """The register's text at ``rev``, None when the tree has none. A register that is no regular
    file refuses (exit 1): a symbolic link's blob is its target's name, which would read as a
    register with no lines, and every raise would drop unread."""
    mode = mode_at(call, rev, CEILINGS)
    if not mode:
        return None
    if mode not in REGULAR:
        raise call.refused(f"{CEILINGS} is no regular file at {rev[:12]} (mode {mode}): the ceilings part reads"
                           " a regular register only; nothing reviewed")
    return text_at(call, rev, CEILINGS)


def size_at_head(call: Call, path: str) -> str:
    """The annotation beside a quoted raise: the file's words at the head when git holds it there as
    a regular file. Otherwise the delta still stands, with the count marked unavailable."""
    mode = mode_at(call, call.sha, path)
    if mode in REGULAR:
        return f"{words(text_at(call, call.sha, path))} words at the head"
    if mode:
        return f"its words not counted here: no regular file in the head's tree (mode {mode})"
    return "its words not counted here: no file at this path in the head's tree (or one under a linked directory)"


def ceiling_lines(cfg: Config, call: Call) -> tuple[str, str]:
    """Step 6's RAISED CEILINGS: the fork point and one line per raise, or ``("", "")`` for none."""
    head = register_at(call, call.sha)
    if head is None:
        return "", ""
    fork = call.fork or _pr_fork(cfg, call)[0]
    lines: list[str] = []
    for up in ceiling_raises(register_at(call, fork) or "", head):
        step = f"a new line at {up.new}" if up.old is None else f"{up.old} -> {up.new} (+{up.new - up.old})"
        lines.append(f"- `{up.path}`: {step}; {size_at_head(call, up.path)}")
    return (fork, "\n".join(lines)) if lines else ("", "")


def scope_decisions(cfg: Config, call: Call) -> str:
    """Step 6's SCOPE DECISIONS: each counted comment on the task's issue, quoted whole and oldest
    first, or ``""`` for none."""
    from ludics.fleetworker.execution import gh_timeout

    issue = f"{call.wave.issue_repository}#{call.number}"
    if call.issue_file:  # a codex reviewer's snapshot: the decisions quoted are the ones its offline copy holds
        try:
            with open(call.issue_file, encoding="utf-8") as f:
                text, rc = f.read(), 0
        except OSError:
            text, rc = "", 1
    else:
        read = proc.run_tool("gh", ["issue", "view", call.number, "--repo", call.wave.issue_repository, "--json", "comments"],
                             timeout=gh_timeout(cfg))
        text, rc = read.stdout, read.rc
    try:
        data: Any = json.loads(text) if rc == 0 else None
    except ValueError:
        data = None
    listed: Any = cast(dict[str, Any], data).get("comments") if isinstance(data, dict) else None
    if not isinstance(listed, list):
        raise call.refused(f"the comments of {issue} could not be read for its scope decisions (gh exit {rc});"
                           " nothing reviewed", 4)
    wanted = scope_heading(call.wave.wave, call.task)
    quoted: list[str] = []
    for raw in cast(list[Any], listed):
        comment = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
        body = comment.get("body")
        if not isinstance(body, str) or comment.get("authorAssociation") not in TRUSTED:
            continue
        first = next((line.strip() for line in body.splitlines() if line.strip()), "")
        if first == wanted:
            text = "\n".join(body.strip().splitlines())
            quoted.append(f"Posted {comment.get('createdAt', '')} at {comment.get('url', '')}:\n\n{text}")
    return "\n\n---\n\n".join(quoted)


def read_findings(cfg: Config, call: Call) -> None:
    """OWED EVIDENCE's findings: ``call.findings`` and ``call.quoted``, from the PR's own comments."""
    from ludics.fleetworker.execution import gh_timeout

    read = proc.run_tool("gh", ["api", "--method", "GET", "--paginate",
                                f"repos/{call.wave.repository}/issues/{call.pr}/comments?per_page=100"], timeout=gh_timeout(cfg))
    pages = json_stream(read.stdout) if read.rc == 0 else None
    if not pages or not all(isinstance(page, list) for page in pages):
        raise call.refused(f"the PR's comments could not be read for its evidence (gh exit {read.rc}); nothing reviewed", 4)
    comments = [cast(dict[str, Any], c) for page in pages for c in cast(list[Any], page) if isinstance(c, dict)]
    bodies = {str(c.get("html_url")): str(c.get("body") or "") for c in comments}
    trusted = {str(c.get("html_url")) for c in comments if c.get("author_association") in TRUSTED}
    events, _ = evidence.read(list(bodies.items()))
    unanswered = evidence.unanswered(events, call.sha)
    call.findings = tuple(e for e in unanswered if e.url in trusted)
    call.outside = tuple(dict.fromkeys(e.url for e in unanswered if e.url not in trusted))
    call.quoted = "\n\n---\n\n".join(f"At {url}:\n\n" + "\n".join(bodies[url].strip().splitlines())
                                      for url in dict.fromkeys(e.url for e in call.findings))


def open_threads(cfg: Config, call: Call) -> list[tuple[str, str]]:
    """OPEN THREADS: each one's id and the line that names it to the worker, or none, a read that fails
    included (a NOTE says so)."""
    from ludics.fleetworker.assign import github

    try:
        read = unresolved_threads(github(cfg), call.wave.repository, call.pr, threads_page_cap(cfg.env))
    except cli.Exit as stopped:  # gh refused an argument, or a SHIP_PR_* setting does not parse
        read = WalkUnread(stopped.message)
    except OSError as exc:  # gh could not be started: a fork refused for want of processes or memory
        read = WalkUnread(f"gh could not be started: {exc.strerror}")
    match read:
        case WalkRejected(line=why) | WalkUnread(line=why):
            cli.say(f"WAVE REVIEW NOTE {call.task}: {call.where}: its open review threads are not known ({why}); the confirm"
                    " goes on, and pr-review.sh merge reads them again")
            return []
        case OpenThreads(rows=rows):
            named: list[tuple[str, str]] = []
            for row in rows:
                ident, author, path, _original, _current = tab_fields(row, 5)
                url = thread_url(call.wave.repository, call.pr, ident)
                named.append((ident, f"{ident} by {author} on {shell_quote(path)}: {url}"))
            return named


def red_checks(cfg: Config, call: Call) -> list[tuple[str, str]]:
    """RED CHECKS: each one's name, quoted, and its link, or none, a read that fails included (a NOTE says so)."""
    from ludics.fleetworker.assign import github
    from ludics.prreview.gate import Gate, load_gate_config  # here: no other fleet verb should load the gate

    def read() -> list[tuple[str, str]] | str:
        session = github(cfg)
        gate = Gate(session, call.wave.repository, load_gate_config(cfg.env))
        if gate.advisory_policy() != 0:
            return "the repository's advisory list could not be read"
        rows = gate.build_checks(call.sha)
        if rows is None:
            return session.err_line() or "gh did not answer"
        gate.summarize(rows)
        if not gate.red_jobs:
            return []
        rows = gate.drop_unjudged_suites(call.sha, call.pr, rows)
        if gate.runs_unread is not None:  # so it dropped nothing: a red here may be no required one
            return gate.runs_unread or "gh did not answer"
        gate.summarize(rows)
        return [(shell_quote(job.name), job.url) for job in gate.red_jobs]

    try:
        found = read()
    except cli.Exit as stopped:  # as for the threads: a refused argument, or a setting that does not parse
        found = stopped.message
    except OSError as exc:
        found = f"gh could not be started: {exc.strerror}"
    if isinstance(found, str):
        cli.say(f"WAVE REVIEW NOTE {call.task}: {call.where}: its red checks are not known ({found}); the confirm goes on,"
                " and pr-review.sh merge reads them again")
        return []
    return found


def changed_paths(call: Call, measured: str) -> list[str] | None:
    """Every path that differs between the measured commit and the head, both names of a rename
    (mergebuild.py's diff); None when the measured commit cannot be had. A failed diff refuses (exit 4)."""
    if git(call, "cat-file", "-e", f"{measured}^{{commit}}").rc != 0 and \
            git(call, "fetch", "-q", "origin", measured, timeout=FETCH_TIMEOUT).rc != 0:
        return None
    diff = git(call, *DIFF, measured, call.sha, "--")
    if diff.rc != 0 or (diff.stdout and not diff.stdout.endswith("\0")):
        raise call.refused(f"the paths changed between the measured {measured[:12]} and {call.sha[:12]} could not be read in"
                           f" {call.wave.checkout} ({diff.stderr.strip()[-200:]}); nothing reviewed", 4)
    return diff.stdout.split("\0")[:-1]


def files_at(call: Call, measured: str) -> list[str]:
    """Every file of the measured commit, no directory among them."""
    tree = git(call, *FILES, measured)
    if tree.rc != 0:
        raise call.refused(f"the files of the measured {measured[:12]} could not be listed in {call.wave.checkout}"
                           f" ({tree.stderr.strip()[-200:]}); nothing reviewed", 4)
    return tree.stdout.split("\0")[:-1]


def path_list(call: Call, number: int, rows: list[tuple[str, ...]]) -> str:
    """A line's changed paths, each with the pattern it matched when it is an input. A list cut short
    names the file that holds it whole (a reviewer's clone may not hold the measured commit), by the
    line's ``number``: a request id may be as long as a file name can be."""
    shown = ", ".join(shell_quote(path) + "".join(f" ({shlex.quote(p)})" for p in pattern) for path, *pattern in rows[:SHOWN_PATHS])
    if len(rows) <= SHOWN_PATHS:
        return shown or "none"
    whole = f"{call.stem}.changed-{number}.txt"
    write_atomically(whole, "".join(json.dumps(row) + "\n" for row in rows))
    return f"{shown} and {len(rows) - SHOWN_PATHS} more (all {len(rows)}, one JSON array a line: `{whole}`)"


def measured_lines(cfg: Config, call: Call) -> str:
    """Step 6's MEASURED INPUTS: one line per measurement of this worker's, its status first."""
    if not call.worker:
        return "- EXACT HEAD ONLY: no launch record names this task's worker, so no measurement record was looked up."
    done = listing(cfg, options={"compact": True}, timeout=LISTING_TIMEOUT)
    records = records_of(done.out) if done.rc == 0 else None
    if records is None:
        raise call.refused(f"the execution registry could not be read for this task's measurements (exit {done.rc});"
                           " nothing reviewed", 4)
    # Read once per measured commit, however many boxes measured it.
    changed_since = functools.cache(functools.partial(changed_paths, call))
    files = functools.cache(functools.partial(files_at, call))

    def status(number: int, measured: str, inputs: list[str], settings_only: bool) -> str:
        if measured == call.sha:
            return "AT HEAD: it measured the reviewed head"
        if not inputs:
            return "EXACT HEAD ONLY: its request declared no inputs, so nothing bounds what it depended on"
        if settings_only:
            return "EXACT HEAD ONLY: its request said settings_only, so its inputs were released when it concluded"
        changed = changed_since(measured)
        if changed is None:
            return "EXACT HEAD ONLY: the measured commit could not be fetched, so nothing was compared"
        declared = f"declared inputs {', '.join(shlex.quote(p) for p in inputs)}"
        touched = hits([(path,) for path in changed], inputs)
        if touched:
            return (f"CHANGED: {len(touched)} path(s) among its {declared} changed since:"
                    f" {path_list(call, number, [(path, pattern) for path, pattern, _ in touched])}")
        if dead := unmatched(files(measured), inputs):
            return (f"EXACT HEAD ONLY: {', '.join(shlex.quote(p) for p in dead)} among its {declared} names no file at the"
                    " measured commit, so it bounds nothing (a directory is written with a trailing `/`)")
        return (f"UNCHANGED: no declared input changed; {declared}. Other paths changed since:"
                f" {path_list(call, number, [(path,) for path in changed])}")

    lines: list[str] = []
    for record in records:
        if (measures(record, call.wave.repository) and record.get("state") == "concluded" and record.get("verdict") == "pass"
                and field(record, "request", "wave") == call.wave.wave and field(record, "request", "worker") == call.worker):
            measured = str(record.get("observed_sha"))
            said = status(len(lines) + 1, measured, cast(list[str], record.get("inputs") or []), record.get("settings_only") is True)
            lines.append(f"- `{record.get('request_id')}` on {field(record, 'request', 'execution_host')}, measured at"
                         f" `{measured}`: {said}.")
    return "\n".join(lines) or (f"- EXACT HEAD ONLY: the registry holds no concluded, passing measurement of worker"
                                f" `{call.worker}` in this wave.")


def prompt_of(cfg: Config, call: Call, earlier: dict[str, Any] | None) -> str:
    """Step 6: the rendered prompt."""
    brief = call.path("briefs", f"brief-{call.task}.md")
    values = {"WAVE": call.wave.wave, "KIND": call.kind, "REPO": call.wave.repository, "PR": call.pr, "SHA": call.sha,
              "SHA8": call.sha[:8], "CHECKOUT": call.wave.checkout, "MAIN": call.wave.vars["MAIN"], "BRIEF": brief,
              "HEADING": heading(call.kind, call.sha, call.acceptance)}
    gemini = call.review.kind == "gemini"
    codex = call.review.kind == "codex"
    if gemini:
        values |= {"CHECKOUT": call.clone, "FORK": call.fork}
    if codex:
        ctx_lines: list[str] = []
        if call.issue_file and call.issue_ref:
            ctx_lines.append(f"- Issue {call.issue_ref} body and comments: `{call.issue_file}`")
        elif call.issue_file:
            ctx_lines.append(f"- Source issue {call.source_ref} body and comments (its body is not the task's specification;"
                             f" a maintainer's decision in its comments binds): `{call.issue_file}`")
        if call.comments_file:
            ctx_lines.append(f"- PR inline review comments (including resolved threads): `{call.comments_file}`")
        values |= {"FORK": call.fork, "PR_FILE": call.pr_file, "CONTEXT_FILES": "\n".join(ctx_lines)}
    fork, raises = ceiling_lines(cfg, call)
    if raises:
        values |= {"FORK": fork, "CEILING_RAISES": raises}
    parts = [read_part(call, "checkpoint.md"),
             *([read_part(call, "ceilings.md")] if raises else []),
             *([read_part(call, "clone.md")] if gemini else []),
             *([read_part(call, "codex.md")] if codex else [])]
    if call.issue_ref:
        values |= {"ISSUE": call.issue_ref, "ISSUE_N": call.number, "ISSUE_REPO": call.wave.issue_repository}
        parts.append(read_part(call, "issue.md"))
    else:
        if not call.task_section and not os.path.isfile(brief):
            raise call.refused(f"a --source task is judged against its brief, and {brief} is no file")
        values["SOURCE"] = call.source_ref
        parts.append(read_part(call, "source.md"))
    if call.task_section:
        parts.append(Part("recorded task section", "## Assigned scope\n\n" + call.task_section))
    decisions = scope_decisions(cfg, call)
    if decisions:
        values |= {"SCOPE_HEADING": scope_heading(call.wave.wave, call.task),
                   "SCOPE_ISSUE": f"{call.wave.issue_repository}#{call.number}", "SCOPE_DECISIONS": decisions}
        parts.append(read_part(call, "scope.md"))
    if call.owed:
        values["EVIDENCE_OWED"] = "This PR owes " + ", ".join(f"`{name}`" for name in call.owed)
        parts.append(read_part(call, "owed.md"))
    if call.findings:
        values["EVIDENCE_FINDINGS"] = call.quoted
        parts.append(read_part(call, "findings.md"))
    project = project_part(call)
    if project is not None:
        parts.append(project)
    if call.acceptance == "measurement":
        values["MEASURED_INPUTS_DIFF"] = measured_lines(cfg, call)
        parts.append(read_part(call, "measurement.md"))
    if earlier is not None:
        if not os.path.isfile(str(earlier.get("review", ""))):
            raise call.refused(f"the at-open review this confirm checks, {earlier.get('review')!r}, is missing or unreadable;"
                               " nothing reviewed")
        reviewed_sha = str(earlier["sha"])
        confirm_summary = (
            f"An earlier review of this PR, at head `{reviewed_sha}`, found blocking defects."
            if verdict_of(earlier).blocks else
            f"An earlier review of this PR, at head `{reviewed_sha}`, was not blocking, but this task has"
            f" measurement acceptance and requires head-bound confirmation for `{call.sha}`."
            if call.acceptance == "measurement" else
            f"An earlier review of this PR, at head `{reviewed_sha}`, was not blocking, but the confirm at"
            f" {call.blocked_by} was, and its blocking findings are the earlier ones to judge."
            if call.blocked_by else
            f"An earlier review of this PR, at head `{reviewed_sha}`, was not blocking, but evidence the PR owed has"
            " ended with a finding since, which this confirm answers (*Evidence that ended with a finding*, above)."
        )
        values |= {"REVIEWED_SHA": reviewed_sha, "REVIEW_FILE": str(earlier.get("review", "")),
                   "INLINE_COMMENTS": call.inline_comments, "CONFIRM_SUMMARY": confirm_summary,
                   "CONFIRM_ROUND": str(call.confirm_round)}
        parts.append(read_part(call, "confirm.md"))
    parts.append(read_part(call, "verdict.md"))
    result = render(parts, values)
    if isinstance(result, list):
        raise call.refused("the prompt does not render: " + "; ".join(result))
    if call.findings and call.quoted not in result:
        # The part may be the wave's own: a verdict answers only findings its reviewer was shown.
        raise call.refused("the prompt's findings.md does not quote the evidence findings (its EVIDENCE_FINDINGS placeholder);"
                           " nothing reviewed")
    if gemini and agy.size(result) > agy.MESSAGE_BOUND:
        raise call.refused(f"the prompt is {agy.size(result)} bytes, past agy's one-message bound ({agy.MESSAGE_BOUND}):"
                           " agy would cut its end, the answer part; nothing reviewed", 4)
    return result


def run_reviewer(call: Call, prompt: str) -> str:
    """Step 7: the reviewer's final message."""
    tmp_answer = ""
    if call.review.kind == "codex":
        fd, tmp_answer = tempfile.mkstemp(
            prefix=f"{os.path.basename(call.stem)}.", suffix=".answer.md", dir=call.path("reviews"),
        )
        os.close(fd)
        os.remove(tmp_answer)
        call.answer_file = tmp_answer
    try:
        tool, argv, stdin = reviewer_call(call, prompt)
        done = proc.run_tool(tool, argv, cwd=call.clone or call.wave.directory, stdin=stdin, timeout=float(call.review.timeout),
                             env=agy.environment() if call.clone else None)
        with open(call.stem + ".run.json", "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(done.stdout)
        if done.rc != 0:
            raise call.refused(f"the reviewer ({tool}) exited {done.rc} ({done.stderr.strip()[-300:]}); its output is"
                               f" {call.stem}.run.json", 4)
        result, why = final_message(call.review.kind, done.stdout, call.answer)
        if not result:
            raise call.refused(f"the reviewer ({tool}) gave no review: {why}; its output is {call.stem}.run.json", 4)
        if call.review.kind == "claude":
            call.model, unnamed = ran_model(done.stdout)
            if unnamed:
                cli.say(f"WAVE REVIEW NOTE {call.task}: the review is signed with the label {shlex.quote(call.review.label)},"
                        f" not the model that ran: {unnamed}; its output is {call.stem}.run.json")
        return result.strip() + "\n"
    finally:
        if tmp_answer:
            with contextlib.suppress(FileNotFoundError):
                os.remove(tmp_answer)
            call.answer_file = ""


# --- the writes -----------------------------------------------------------------------------------

def message_of(call: Call, verdict: Verdict, comment: str) -> str:
    """THE DECISION's message for the worker."""
    said = verdict.line or "The review ended on no readable verdict line, so it is taken as blocking."
    where = f"Review checkpoint ({call.kind}) of {call.wave.repository}#{call.pr} at {call.sha}: {comment or 'not posted (a dry run)'}"
    ask = f"end your turn with `CONFIRM_REQUEST {call.pr} <head sha>` as the last line of your final message"
    if call.kind == "at-open":
        if verdict.blocks:
            body = ("The verdict is blocking. Fix or rebut each blocking finding in your ship-pr loop and reply on the PR."
                    f" Before merging, {ask}.")
        elif call.acceptance == "measurement":
            body = (f"The verdict is not blocking, and this task has measurement acceptance: head {call.sha} is cleared."
                    " Answer its findings with the reviewer's round in your ship-pr loop (fix or rebut each, and reply"
                    " on the PR), and merge when the loop ends with no CONFIRM_REQUEST if the head does not move."
                    f" If you push any commit after {call.sha}, a measurement you have still counts for the new head only"
                    " when no input its request declared changed between the commit it ran at and that head; re-run any"
                    f" other on the new head. Either way, before merging {ask}.")
        else:
            body = ("The verdict is not blocking. Answer its findings with the reviewer's round in your ship-pr loop (fix or"
                    " rebut each, and reply on the PR), and merge when the loop ends, with no CONFIRM_REQUEST.")
        if call.owed:
            body += (f" This PR owes evidence ({', '.join(call.owed)}): post each result for the head you merge, as *The"
                     " review checkpoint* in your brief says. A finding there needs a CONFIRM_REQUEST, whatever this verdict.")
        return f"REVIEW_POSTED {call.pr} {call.sha}\n{said}\n\n{where}\n\n{body}\n"
    if verdict.blocks:
        steer = "" if call.confirm_round < STEER_ROUND else (
            f" This was confirm round {call.confirm_round} on this PR: settle such a class by enforcing the invariant more"
            " simply, never by another case, or rebut on the module's stated boundary; for a parser or scrubber, narrow"
            " what it accepts to what its producers emit and refuse the rest.")
        return (f"MERGE NOT CLEARED {call.pr} {call.sha}\n{said}\n\n{where}\n\nBlocking findings remain. Fix or rebut each and"
                f" reply on the PR, then {ask}. For a blocker you cannot rebut and no scope decision has settled,"
                " stop before fixing it if an earlier verdict blocked on that invariant, or if the last two confirms"
                " since the latest at-open both have positive blocking counts and the finding concerns machinery"
                " any earlier confirm since that at-open requested or its fix added. Propose one design, considering removal"
                " first. End your turn with"
                " alternatives for the whole class, your recommendation, and the last line"
                f" `NEEDS_DESIGN {call.pr} <the invariant's class>`.{steer}\n")
    outside = (f" First ask the wave coordinator to answer the evidence finding at {', '.join(call.outside)}: its author is"
               " outside the repository, so no reviewer was shown it, and it holds the merge until then." if call.outside else "")
    return (f"MERGE CLEARED {call.pr} {call.sha}\n{said}\n\n{where}\n\nMerge this head as ship-pr says.{outside} A push after"
            " this message is a new head: ask again before merging it.\n")


def threads_message(call: Call, threads: list[tuple[str, str]]) -> str:
    """The answer to a confirm asked for over OPEN THREADS."""
    listed = "\n".join(f"- {line}" for _, line in threads)
    return (f"MERGE NOT CLEARED {call.pr} {call.sha}\nNo review ran: {len(threads)} review thread(s) of"
            f" {call.wave.repository}#{call.pr} are still open, and the merge would refuse on them.\n\n{listed}\n\n"
            f"{threads_advice(call.wave.repository, call.pr)}. Then end your turn with"
            f" `CONFIRM_REQUEST {call.pr} <head sha>` as the last line of your final message again, at the same head when"
            " you pushed nothing.\n")


def checks_message(call: Call, red: list[tuple[str, str]]) -> str:
    """The answer to a confirm asked for over RED CHECKS."""
    pr = f"{call.wave.repository}#{call.pr}"
    listed = "\n".join(f"- {name}: {url}" for name, url in red)
    return (f"MERGE NOT CLEARED {call.pr} {call.sha}\nNo review ran: {len(red)} required check(s) of {pr} finished red at"
            f" this head, and the merge would refuse on them.\n\n{listed}\n\n"
            "Read each one. Where this PR causes it, fix it and push. Where it does not, re-run it (pr-review.sh rerun"
            f" {pr} <run id>), or say on the PR why it is red. Then end your turn with"
            f" `CONFIRM_REQUEST {call.pr} <head sha>` as the last line of your final message again. A second request at this"
            " head is reviewed whatever its checks say.\n")


def post(cfg: Config, call: Call) -> str:
    """Step 9's comment: its URL.

    Only exits 1 and 2 establish that nothing was posted (API 4xx rejection or argument refusal);
    exit 3, signal/terminated exits, and exit 0 without a usable URL are ambiguous (rc 4) so
    ``post_attempted`` remains set until recovery.
    """
    helper = os.path.join(cfg.checkout, "ship-pr", "scripts", "pr-review.sh")
    done = run([helper, "comment", f"{call.wave.repository}#{call.pr}", "--body-file", call.stem + ".md",
                "--coordinator", f"{call.model or call.review.label}{LABEL_SUFFIX}"], capture=True)
    lines = substitution(done.out).splitlines()
    url = lines[-1].strip() if lines else ""
    if done.rc == 0 and url.startswith("https://"):
        return url
    if done.rc in (1, 2):
        raise call.refused(f"pr-review.sh comment exit {done.rc}: the review is not posted; it is {call.stem}.md,"
                           " and a re-run posts it without another review")
    why = (f"pr-review.sh comment exit 0 returned no comment URL" if done.rc == 0
           else f"pr-review.sh comment exit {done.rc}")
    raise call.refused(f"{why}: the review may or may not be posted. Read the PR; when it is"
                       f" there, re-run with --posted <its URL>, else re-run as is. The review is {call.stem}.md", 4)


def line_of(call: Call, verdict: Verdict, comment: str) -> str:
    return (f"WAVE REVIEW {call.task}: {call.where}: verdict={verdict.word} blocking={verdict.blocking}"
            f" suggestions={verdict.suggestions} decision={decision_of(call.kind, verdict)} comment={comment or '-'}"
            f" message={call.stem}.message.md")


@contextlib.contextmanager
def publish_lock(call: Call) -> Generator[None]:
    """Serialize checkpoint publication per PR (always taken inside ``<stem>.lock`` to prevent deadlock)."""
    with open(call.path("reviews", f"{call.pr}.publish.lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def reviewed(cfg: Config, call: Call) -> int:
    os.makedirs(call.path("reviews"), exist_ok=True)
    with open(call.stem + ".lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise call.refused(f"another call is reviewing this head (it holds {lock.name}); wait for its line") from None
        return reviewed_locked(cfg, call)


def answered_unreviewed(call: Call, what: str, decision: str, message: str) -> int:
    """A confirm's answer with no review behind it (OPEN THREADS, RED CHECKS): the message and the line, no record."""
    if os.path.exists(call.stem + ".json"):
        set_aside(call)  # an unposted record of an earlier at-open: left here, it would refuse the next --again
    write_atomically(call.stem + ".message.md", message)
    cli.say(f"WAVE REVIEW {call.task}: {call.where}: verdict=none {what} decision={decision} comment=-"
            f" message={call.stem}.message.md")
    return 0


def reviewed_locked(cfg: Config, call: Call) -> int:
    try:
        record = read_record(call.stem + ".json")
    except ValueError as exc:
        raise call.refused(str(exc)) from None
    if record is not None:
        try:
            rec_acc = record_acceptance(record, call.stem + ".json")
        except ValueError as exc:
            raise call.refused(str(exc)) from None
        for key, expected in (("task", call.task), ("pr", call.pr), ("kind", call.kind), ("sha", call.sha)):
            if key in record and str(record[key]) != expected:
                raise call.refused(f"existing review record {call.stem}.json belongs to {key}={record[key]!r}, not {expected!r}")
        call.began = str(record.get("began") or record.get("at") or "")
        if call.asked and call.began < call.asked:
            if not record.get("comment") and record.get("post_attempted"):
                raise call.refused(f"existing review record {call.stem}.json, made before this request, has an ambiguous"
                                   " publication (post_attempted=true); resolve it with --posted <URL>, or remove the record"
                                   " if nothing was posted on GitHub, then review this request")
            call.again = True
        if call.acceptance == "measurement" and rec_acc != "measurement" and not call.again:
            raise call.refused(f"existing review record {call.stem}.json was recorded without measurement acceptance;"
                               " pass --again (if posted) or remove the unposted record to run a measurement review")
        if rec_acc == "measurement" and not call.acceptance:
            call.acceptance = "measurement"
    comment = str(record.get("comment") or "") if record is not None else ""
    if call.posted and record is None:
        raise call.refused(f"--posted names a comment, and no review of this head is recorded ({call.stem}.json)")
    if (record is not None and call.kind == "at-open" and not comment and not call.posted
            and not call.again and record.get("evidence", []) != list(call.owed)):
        raise call.refused(f"existing review record {call.stem}.json declares other owed evidence than the prep manifest;"
                           " remove the unposted record to review again")
    if call.again and record is None and call.kind == "confirm":
        call.again = False  # A NEW ROUND: the request before this one was answered with its OPEN THREADS or RED CHECKS
    if call.again:
        if not comment and not call.asked:
            raise call.refused("--again starts a new round after a posted review, and this head has none posted"
                               f" ({call.stem}.json); run the call without it")
        try:
            with publish_lock(call):
                set_aside(call)
        except OSError as exc:
            raise call.refused(f"cannot set the earlier round's files aside ({exc.strerror}); nothing reviewed") from None
        record, comment = None, ""
    synthetic = bool(record.get("synthetic")) if record is not None else False
    unresolved_post = bool(record is not None and not comment and record.get("post_attempted"))
    raw_ref: Any = record.get("reviewed_at_open") if record is not None else None
    reviewed_ref: dict[str, str] | None = (
        cast(dict[str, str], raw_ref) if isinstance(raw_ref, dict) else None
    )
    if unresolved_post and call.dry_run:
        raise call.refused(
            f"existing review record {call.stem}.json has an ambiguous publication (post_attempted=true);"
            " resolve it with --posted <URL>, finish posting it, or remove the record if nothing was posted"
            " on GitHub before running --dry-run"
        )
    if record is not None and not comment and not call.posted and call.kind == "confirm":
        # Never repost or reuse an unposted confirm (synthetic or peer-reviewed) if the active
        # at-open checkpoint changed since it was made, or if a synthetic shortcut no longer holds.
        current_earlier = at_open_record(call, posted_only=not call.dry_run)
        current_ref = at_open_ref(current_earlier)
        if (current_earlier is None or reviewed_ref != current_ref
                or (synthetic and not confirm_short_circuits(call, current_earlier))):
            if unresolved_post:
                raise call.refused(
                    f"existing confirm record {call.stem}.json has an ambiguous publication (post_attempted=true)"
                    " and the active at-open checkpoint changed; resolve it with --posted <URL> or remove the"
                    " record if nothing was posted on GitHub before re-confirming"
                )
            record, synthetic, reviewed_ref = None, False, None
    if record is not None and (comment or call.dry_run):
        cli.say(line_of(call, verdict_of(record), comment) + " (already reviewed; --again starts a new round on this head)")
        return 0
    if not call.dry_run:
        gated = anchor_gate(cfg, "WAVE REVIEW", call.task, True)
        if gated != 0:
            return gated
    if call.kind == "confirm":
        call.confirm_round = confirm_round(call, record)
    if record is not None:
        verdict = verdict_of(record)
        call.model = str(record.get("model") or "")
        call.outside = tuple(record.get("outside") or ())
    else:
        call.began = utc_now()
        check_head(cfg, call)
        fetch_head(call)
        earlier = at_open_record(call, posted_only=not call.dry_run) if call.kind == "confirm" else None
        if call.kind == "confirm" and earlier is None:
            note = " (posted)" if not call.dry_run else ""
            raise call.refused(f"no at-open review of #{call.pr} is recorded{note} under {call.path('reviews')}; nothing to confirm")
        reviewed_ref = at_open_ref(earlier)
        if call.kind == "confirm" and (threads := open_threads(cfg, call)):
            ids = ", ".join(ident for ident, _ in threads)
            if not call.dry_run:
                return answered_unreviewed(call, f"open threads {ids}", "threads", threads_message(call, threads))
            cli.say(f"WAVE REVIEW NOTE {call.task}: {call.where}: open review threads {ids} (--dry-run goes on)")
        if call.kind == "confirm" and not os.path.exists(call.red_named) and (red := red_checks(cfg, call)):
            names = ", ".join(name for name, _ in red)
            if not call.dry_run:
                rc = answered_unreviewed(call, f"red checks {names}", "checks", checks_message(call, red))
                write_atomically(call.red_named, "")
                return rc
            cli.say(f"WAVE REVIEW NOTE {call.task}: {call.where}: red checks {names} (--dry-run goes on)")
        # Only here: a synthetic confirm answers no finding, so the replays below stay safe without it.
        if call.kind == "confirm":
            read_findings(cfg, call)
        if confirm_short_circuits(call, earlier) and not call.findings:
            assert earlier is not None
            synthetic = True
            call.model = str(earlier.get("model") or "")
            review = (f"{heading('confirm', call.sha, call.acceptance)}\n\nThe at-open review, at"
                      f" {str(earlier['sha'])[:8]}, was not blocking, so there is nothing to confirm.\n\nVERDICT: clean\n")
        else:
            synthetic = False
            ctx = (review_clone(cfg, call) if call.review.kind == "gemini"
                   else codex_context(cfg, call) if call.review.kind == "codex"
                   else contextlib.nullcontext())
            with ctx:
                prompt = prompt_of(cfg, call, earlier)
                write_atomically(call.stem + ".prompt.md", prompt)
                review = run_reviewer(call, prompt)
        verdict = parse_verdict(review)
        lines = [evidence.owes_line(name) for name in call.owed] if call.kind == "at-open" else []
        if not verdict.blocks:
            lines += [evidence.answered_line(e.name, e.run) for e in call.findings]
        review = headed(call.kind, call.sha, review, call.acceptance, lines)
        write_atomically(call.stem + ".md", review)
        write_record(call, verdict, "", call.dry_run, synthetic=synthetic, reviewed_at_open=reviewed_ref)
    if not call.dry_run:
        with publish_lock(call):
            if call.posted:
                comment = call.posted
            else:
                check_head(cfg, call)
                if call.kind == "confirm":
                    latest_earlier = at_open_record(call, posted_only=True)
                    latest_ref = at_open_ref(latest_earlier)
                    if (latest_earlier is None or reviewed_ref != latest_ref
                            or (synthetic and not confirm_short_circuits(call, latest_earlier))):
                        raise call.refused(
                            f"the active posted at-open checkpoint of #{call.pr} changed before this confirm posted;"
                            " nothing posted — re-run to confirm the latest at-open"
                        )
                # Mark post_attempted=True right before post() so exit 3 (ambiguous post) or a
                # crash mid-post holds waiting confirms; clear it on a definite non-post refusal
                # (rc != 4) so pre-post/definite failures never deadlock later heads.
                write_record(call, verdict, "", False, synthetic=synthetic, reviewed_at_open=reviewed_ref, post_attempted=True)
                try:
                    comment = post(cfg, call)
                except Stop as exc:
                    if exc.rc != 4 and not unresolved_post:
                        write_record(call, verdict, "", False, synthetic=synthetic, reviewed_at_open=reviewed_ref)
                    raise
            write_atomically(call.stem + ".message.md", message_of(call, verdict, comment))
            write_record(call, verdict, comment, call.dry_run, synthetic=synthetic, reviewed_at_open=reviewed_ref)
    else:
        write_atomically(call.stem + ".message.md", message_of(call, verdict, comment))
        write_record(call, verdict, comment, call.dry_run, synthetic=synthetic, reviewed_at_open=reviewed_ref)
    if not call.dry_run:
        key = "review" if call.kind == "at-open" else "confirm"
        rc = run(cfg.shim_command("board", "set", call.wave.wave, call.task, f"{key}={verdict.word}@{call.sha[:8]}"),
                 stdout_to_stderr=True).rc
        if rc != 0:
            cli.say(f"WAVE REVIEW NOTE {call.task}: board set exited {rc}; the row does not carry this review (the record does)")
            if rc == LEASE_LOST_STATUS:
                return rc
    cli.say(line_of(call, verdict, comment))
    return 0


def cmd_review(cfg: Config, args: list[str]) -> int:
    call = parse(args)
    try:
        return reviewed(cfg, call)
    except Stop as stop:
        cli.say(stop.line)
        return stop.rc

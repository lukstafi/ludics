"""``pr-review.sh rerun <pr> [<run-id>... [--all]]``, ``rerun <pr> cancel <run-id>... [--force]``: the PR
head's workflow runs, and the re-run of the failed jobs of the ones named (with ``--all``, of every
job), or their cancel, inside the polling budget (ludics#1111, #1484). ``rerun tip <owner/name>
<branch> [<run-id>... [--all]]``: the same listing and re-run for a branch tip's runs (#1489,
THE TIP FORM below), and ``rerun tip <owner/name> <branch> wait <run-id> [seconds]`` the verdict of
one run of the branch (#2378, THE BRANCH RUN'S WAIT below). A pull_request rerun keeps the merge
commit the original run built (#1831), so the PR listing and rerun name how to pick up a repaired base.

Why. In the OCANNL wave of 2026-11-11 the fleet's one token reached 0 of 5000 core requests with
20 PRs open during an apt-mirror outage. The budget's hold worked for every ``pr-review.sh``
observer; what drained the quota beside them was workers' own ``gh run view`` and ``gh run rerun``
loops, which pass no budget (a ``retry`` caller's call is outside it too, budget.py). This verb is
those two calls as this script's OWN: gated by the hold, and setting it on a quota refusal.

RECOVERY READ BOUNDARY. `rerun <pr> jobs|failed-jobs <run-id>` reads only jobs of
that PR's current head run, latest attempt, paginated. Failed means a red conclusion, not
cancelled/skipped. `job-log <run-id> <job-id> [tail-lines]` reads a completed red job's
full text log and prints its last 80 lines by default; it does not inspect artifacts or
other attempts. `wait <run-id> [seconds]` is read-only: it reads the PR head and its run
list until the named run completes (any conclusion), disappears from the current head,
a read fails, or its ceiling (default 900 seconds) expires. It never reruns or cancels.
It claims the PR's build observer before reading, waits holds within its ceiling, and
backs off on unchanged status. Exit 0 means finished, not green; 4 means unfinished.
This does not reuse runwatch: completion is readiness to rerun here, rather than a
workflow verdict, and membership in the current PR head must be revalidated each poll.
A second build observer is refused before any read. Non-wait reads exit 3 under a hold.

THE JOB LOG (ludics#1386). `job-log` reads with ``--allow-escape-sequences``, since without it
gh withholds a coloured log; a gh that refuses the flag as unknown (before 2.101, which withholds
nothing) gets the plain read instead, its refusal having sent nothing. It saves the log as the
budgeted read returns it, escapes kept: ``$(gh ...)``'s text, the shared read's (core.py), so NUL
bytes are dropped and a non-empty log ends in one newline. That is not the response byte for
byte. The file is ``<state>/job-logs/<owner>--<repo>--<job-id>.log``, ``<state>`` being the budget's directory
(the gating budget's own, else as ``budget_dir`` resolves it: SHIP_PR_STATE_DIR, else
``${XDG_STATE_HOME:-$HOME/.local/state}/ship-pr``; the system temp directory only when a
forwarded LUDICS_PR_BUDGET_DIR is empty), and a stderr line
names the file. Only the tail on stdout is sanitized. A log that cannot be saved costs the
file, not the tail: the stderr line says so, and the exit stays 0.

JOB-LOG SANITIZER BOUNDARY (``sanitize_log``), a fail-closed allowlist. Stdout keeps TAB, LF and
every code point that is not a control character or a lone surrogate. Removed, in this order:
(1) whole escape sequences, so their parameters do not leak as text: CSI (``ESC [`` or C1 CSI
U+009B, parameter bytes 0x30-0x3F, intermediate bytes 0x20-0x2F, a final byte 0x40-0x7E); the
control strings OSC, DCS, SOS, PM and APC (``ESC ]``, ``ESC P``, ``ESC X``, ``ESC ^``, ``ESC _``,
or their C1 forms U+009D, U+0090, U+0098, U+009E, U+009F) through the first BEL, ST (``ESC \\``)
or C1 ST (U+009C), or to the end of their line when unterminated; any other escape (``ESC``,
intermediates 0x20-0x2F, a final byte 0x30-0x7E); (2) every remaining C0 control except TAB and
LF (so CR and a bare ESC), DEL, and every C1 control (U+0080-U+009F); (3) lone surrogates (bytes
that are not UTF-8, which stdout's surrogateescape would write back raw, 0x9B among them) become
U+FFFD, a byte's parameters after it staying as text. The tail's line count is of sanitized lines. Not
read: printable Unicode, format characters (bidi overrides, zero-width) included, which are not
terminal control sequences; and the saved file, which is the reader's to open.

WHAT IT DOES. With no run id it lists the head's runs and writes nothing: one line a run, newest
first, with its status, conclusion and attempt, and which of them it would re-run. With run ids it
sends ``gh run rerun <id> --failed`` for each, the call ``merge --wait``'s recovery sends
(merge.py), and says so on one line a run. With ``--all`` (anywhere after ``<pr>``, beside at
least one id) it sends ``gh run rerun <id>``, the whole run: the fallback ``merge``'s exit 6 and 7
name after a failed-jobs rerun that got no further. ``cancel <run-id>...`` sends ``gh run cancel
<id>`` for each: the first step for a NEVER STARTED job (runners.py), whose run is then re-run
here once it completes. It waits for nothing: the verdict of a re-run is ``checks <pr> --wait``'s
to read, and a cancel's completion is ``rerun <pr> wait <run-id>``'s. A re-run keeps its run id,
and the run list may serve the old attempt for a while, so a ``checks --wait`` started at once can
come back red on the attempt just re-run: the line after a re-run names, per run, the attempt to
see in the listing first (the attempt read plus one, or "a new attempt" when none was read), or a
moved head, whose own runs ``checks`` then judges (#1527). BOUNDARY: the listed attempt is the
readiness named, not the new attempt's check runs, which ``checks`` reads apart from the run list;
GitHub created a re-run's jobs one to two seconds after its attempt started on this repository's
runs, and a job it creates later (behind ``needs``, a dynamic matrix) is not waited for here.

BOUNDARY -- what it re-runs, a fail-closed allowlist. A run-level re-run requires that (a) the run
list of the PR's head, read by ``head_sha`` in this call, holds it: a run of another head or
another repository is refused (another PR or branch at the same commit is not told apart: its
runs are the same head's, the ones ``checks`` and ``merge`` judge it by); (b) it reads ``completed``: GitHub re-runs a finished run
only, so a run in flight is refused rather than cancelled; and (c) its conclusion is red
(``failure``, ``timed_out``, ``startup_failure``) or ``cancelled``: a green run has no failed job,
and ``stale`` and ``action_required`` are answered by an approval, not a re-run. ``--all`` keeps
(a)-(c): it widens which jobs of an allowed run re-run, never which runs. A run id is cancelled
only under (a) and when its status is one of ``IN_FLIGHT`` (``queued``, ``in_progress``,
``waiting``, ``requested``, ``pending``): a finished run has nothing to cancel, and a status this
cannot read refuses. Before any write, every named run must pass and a cancel must also read
each run's latest jobs whole and nonempty. Any job outside runners.IDLE_STATUSES blocks the
batch unless ``cancel`` has ``--force`` (#1634). Before a gateway retry, the jobs check repeats
for all remaining runs. A refusal then leaves earlier successful cancellations in place.
These are snapshots: a job can start between its read and the cancel. Not read: which jobs
failed, whether a job is advisory, and the run's attempt as a limit (it is printed;
``merge --wait --rerun-failed-once`` is the path that re-runs once and stops).

``rerun <pr> repeat <run-id> <job-id>`` (#1840) keeps (a) and (b) and requires success
on both the run and the completed job. The job id must appear exactly once in the run's
latest jobs list, read whole. As with ``jobs``, membership is GitHub's latest view, without
filtering again by attempt number. These reads are snapshots, with no lock against another
rerun or a push. One call sends one ``gh run rerun --job``, never resent on a gateway error.
GitHub also repeats dependent jobs. Pick a leaf for an isolated repeat. After the new attempt
appears and succeeds, read ``jobs`` for the next id. A red repeat of a required job makes
the head red. This does not inspect workflow dependencies or change advisory policy.
A re-run refused for a successful run of a PR's head names this form (#1934); a tip's, a
skipped or a neutral run's does not, since ``repeat`` refuses those.

THE TIP FORM (#1489), for a run that is no PR's: what ``base`` names when a branch's tip is left
with only a cancelled run (two pushes raced into its concurrency group). The head is the branch's
tip, read in this call from the exact ref ``repos/R/git/ref/heads/<branch>`` (``.object.sha``, a
full SHA, or the read is unread: a deleted branch has no tip, whatever a same-named tag points at),
and the run list is ``actions/runs?head_sha=<tip>&branch=<branch>&event=push``, the push runs
``base`` judges a branch by. BOUNDARY, the PR form's (a) with the tip for the head: a run id is
re-run only when that list holds it, so a run of an older commit of the branch, of the same commit
on another branch, or of another event (a fork PR's run whose branch is named alike included) is
refused, every id checked before any write; (b) and (c) and ``--all`` are as above. A re-run keeps
its run id, so the line after it names the attempt to see in the listing before ``base --wait``
(or a moved tip, whose own run is then base's to judge), as the PR form's does before ``checks``. It does not cancel (``cancel`` is refused before
any read: a run in flight at the tip is the branch's answer to come), and it has no recovery reads
(``jobs``, ``failed-jobs``, ``job-log``), which revalidate a PR's head. Not read: whether
the tip moves between the read and the write (the next ``base`` judges the new tip). The verdict
of its re-run is ``--repo <owner/name> base <branch> --wait``'s to read. The repository is the
positional one: ``REPO=`` is a default it overrides, and a ``--repo`` that disagrees with it
(compared case-blind, as GitHub names compare) is refused before any read (#1924).

THE BRANCH RUN'S WAIT (#2378), ``rerun tip <owner/name> <branch> wait <run-id> [seconds]``: read-only,
for a run that ``checks`` (a PR's head) and ``base`` (push runs) do not judge, as a scheduled
workflow's first run, dispatched by hand. ``retry run watch`` awaits a run by its id alone; this one
is also told the branch, and says what the run's answer is an answer about. It reads the run itself
(``actions/runs/<run-id>``) until it completes or the ceiling (default 900 seconds) is spent, on
``rerun <pr> wait``'s cadence.

Exit, each with a text of its own: 0 GREEN; 1 RED; 5 STOPPED, cancelled or replaced (or ``stale``,
``action_required``), so not judged; 4 unfinished at the ceiling. 2 is usage, a refused run and a
taken observer, 3 a read that did not answer. 3 and 4 are ``rerun <pr> wait``'s; its 0 says finished
only, and its 1 (a run that is not the head's) is 2 here, so that 1 is the workflow's red alone, as
``checks`` and ``retry run watch`` have it. The colours are ``conclusion_class``'s, so a ``skipped``
or ``neutral`` run is GREEN there; every verdict prints the conclusion.

BOUNDARY, a fail-closed allowlist, checked on every read and so before the first sleep: the
repository holds the run; the run's branch is in that repository, not a fork; it is exactly
``<branch>``; and its event is none of the ``pull_request`` family, whose runs test a merge commit
and are the PR form's. A refusal names what it found. Not told apart: a run of a tag named as the
branch (GitHub gives both as ``head_branch``); a repository's old name, which GitHub follows; and a
hand cancel from a replacement by a newer run, which the run does not record, so the text says
both. The verdict holds at the commit it names, which is the run's and may not be the branch's tip;
the tip is not read.

ATTEMPT: the latest one GitHub serves at the read that finds the run completed, and the verdict
names it. A re-run made during the wait is waited for, and an attempt older than one this wait has
read is not judged. A re-run made just before the wait is not known to it: GitHub may still serve the
attempt before that one.

CEILING: it bounds the pauses and the quota holds, as in the other waits here. A read that GitHub
fails in transit is retried as every own call is (core.py), which can end after it.

OBSERVER: the run's own (``Budget.observe_run``), claimed before the first read. A second wait on the
run exits 2 naming the first's pid, with nothing read. It takes neither a PR's build observer nor
the branch's ``base --wait`` one, so it never keeps an integration loop out.

AFTER A MERGE (#873), ``cancel_merged``, which ``merge`` calls once REST confirms the PR merged at
the head its gate judged: a merged PR's runs went on holding runners while the base's own run queued
(a merge burst of about 25 merges in 2.5 h; three runners freed by hand). It cancels, with this
verb's own call (``cancel_args``), runs the merge made moot, and no other: it lists no runs at all.

BOUNDARY, a closed allowlist: a run is cancelled only when ALL of (a)-(e) hold. (a) The merge gate's
LAST round released it for THIS PR at the judged head (``Gate.released_runs``, captured before the
merge and passed in as (run id, attempt)): a ``pull_request`` run in flight that
``Gate.run_inflight_hold`` let go -- every unfinished job advisory, every finished non-advisory job
green, its job list settled -- whose ``pull_requests`` named this PR and no other at that read, by
every row of the read that lists the run (an id whose rows disagree on event, attempt or PRs is left
out). Each run id gets ONE jobs judgment per gate round, which both the round's verdict and this
release use: a run the round held is never released, and an id appears once (positive association: a
fork PR's run, which lists none, and a run another open PR shares are never released for it). So a
run the gate never saw (one created after the gate's read), one it held (a required job running at
the gate, as under ``--allow-no-verdict``), a run of another event (``push``, ``schedule``,
``workflow_dispatch``, ``merge_group``, ``pull_request_target``) or of the default branch's runs,
and a sibling PR's run are out by construction. (b) The PR's head branch, read in this call, is not
its base repository's default branch. (c) At cleanup ``run_inflight_hold`` still releases it: only
advisory jobs unfinished. (d) Re-read right after that jobs read, the run is still in flight, at the
very attempt the gate released, ``event`` ``pull_request``, at the merged head and the PR's head
branch: since an attempt only grows, the jobs judged in (c) were that attempt's. The attempt
cancelled is the one the gate released, which may itself be a re-run already in flight at that
round; an attempt changed by the re-read (a re-run made after the gate) prevents the cancel. Each
released run id is judged once more here and sent at most one cancel. (e) No call of this cleanup
has met the API quota (the polling budget's hold, or GitHub's refusal): from the first that does,
nothing more is read or cancelled.

Why the gate's own release, and only for its last round: the merge was decided on that round, and
every run it released had only advisory jobs left, which the merge did not wait for -- the merge
made it moot, and ``base`` reads its cancel as it read the run in flight (``tip_pr_head_verdict``'s
``stopped`` release under ``--advisory-red``). A run with a required job still running is one the
gate never released, so its result may still be read (``base``'s source (a) reads the merged head's
runs).

Not closed: the one call between the re-read in (d) and the cancel (GitHub's cancel names a run, not
an attempt). Each cancel is sent once (a gateway refusal is not resent, since a resend could reach
an attempt no read judged), and nothing here changes the merge's exit: a failed read or write is a
warning naming the hand command (``cancel_advice``), and ``merge`` turns any exit raised in here (a
gh that refuses an argument, ``GhRefusedOwn``) into a warning.

THE BUDGET. All calls are own calls (``GhSession.retry``): the PR head, its runs,
jobs and logs (reads), and each re-run or cancel (a write). Except for the two read-only ``wait`` observers
described above, under a hold no call is made and it exits 3 at once, saying when the hold ends; a write is never repeated on an
ambiguous failure (a 500, a 504), whose exit 3 says it may have landed.

Stdout: the lines above, then the trailer ``rerun: head=<sha> sent=<n>``, ``<n>`` being how many
re-runs (or cancels) were sent (0 for a listing). Exit: 0 listed, or every named run re-run or
cancelled; 1 a refusal before any write, or GitHub rejected a write; 2 usage; 3 a read did
not answer, the hold stands, or a write's outcome needs checking. (The waits' are above.) That includes a cancel
whose gateway retry the fresh jobs check stopped, even on the first run.
"""

import contextlib
import json
import os
import re
import shlex
import tempfile
from dataclasses import dataclass
from collections.abc import Callable, Sequence
from functools import partial
from typing import Literal, NoReturn, assert_never, cast

from ludics import cli
from ludics.prreview.branchtip import FULL_SHA, REF_JQ
from ludics.prreview.budget import budget_dir, pause, sleep_for_poll
from ludics.prreview.clock import Clock, clock_from_env
from ludics.prreview.checkruns import conclusion_class, newest_first_lines
from ludics.prreview.core import (
    GhFailed, GhOk, GhRefusedOwn, GhResult, GhSession, GhUnanswered, api_rejection, die, fail, parse_ref, pr_arg,
    repos_disagree, warn,
)
from ludics.prreview.knobs import INTMAX, Timing, checks_timing, is_digits, positive_seconds
from ludics.prreview.runners import cancel_advice, cancel_args, gh_text, read_jobs_complete, rerun_args, running_besides
from ludics.prreview.shtext import encode_ref, herestring_lines, placeholder, tab_fields

USAGE = ("usage: rerun <pr> [<run-id>... [--all]]; cancel <run-id>... [--force];"
         " rerun <pr> repeat <run-id> <job-id> (one successful job and its dependents;"
         " a red repeat of a required job makes the head red);"
         " rerun tip <owner/name> <branch> [<run-id>... [--all]];"
         " rerun tip <owner/name> <branch> wait <run-id> [seconds] (read-only: one branch run's verdict)")
ESCAPES_FLAG = "--allow-escape-sequences"

INHERITED_RED = (
    "A pull_request rerun keeps the original merge commit. If the base caused the failure, once"
    " it is fixed, close and reopen the PR and wait for a new run of that workflow on this head,"
    " or push a new head."
)

# The run statuses ``cancel`` takes as in flight: a fail-closed allowlist, so an unread status
# (``unknown``) refuses the whole call before any write.
IN_FLIGHT = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})

type Action = Literal["failed", "all", "cancel", "repeat"]

# The JOB-LOG SANITIZER BOUNDARY's three steps (module header); the alternation's order matters:
# a control string before the catch-all escape, which would otherwise take only its ESC ].
_ESCAPE_SEQUENCE = re.compile(
    r"(?:\x1b\[|\x9b)[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"
    r"|(?:\x1b[\]PX^_]|[\x90\x98\x9d\x9e\x9f])[^\n]*?(?:\x07|\x1b\\|\x9c|(?=\n)|\Z)"
    r"|\x1b[\x20-\x2f]*[\x30-\x7e]"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SURROGATE = re.compile("[\udc80-\udcff]")

RUNS_JQ = (
    '.workflow_runs[] | [(.created_at // "-"), ((.id // 0) | tostring), (.name // "-"), (.event // "-"),\n'
    '          (.status // "unknown"), (.conclusion // "pending"), ((.run_attempt // "-") | tostring)]\n'
    '          | map(if type == "string" and length > 0 then . else "-" end) | @tsv'
)


@dataclass(frozen=True)
class Run:
    """One of the head's workflow runs, as ``RUNS_JQ`` projects it."""

    rid: str
    name: str
    event: str
    status: str
    conclusion: str
    attempt: str

    def state(self) -> str:
        return f"{self.status}/{self.conclusion}" if self.status == "completed" else self.status

    def repeatable(self) -> bool:
        """Whether ``repeat`` takes this run: a completed success, so not a skipped or neutral one."""
        return self.status == "completed" and self.conclusion == "success"

    def refusal(self) -> str:
        """Why this run is not re-run (the module docstring's boundary); "" when it is."""
        if self.status != "completed":
            return f"it is {self.status}, and GitHub re-runs the failed jobs of a finished run only"
        if conclusion_class(self.conclusion) == "red" or self.conclusion == "cancelled":
            return ""
        if conclusion_class(self.conclusion) == "green":
            return f"it concluded {self.conclusion}, so no job of it failed"
        return f"it concluded {self.conclusion}, which a re-run of failed jobs does not answer"

    def cancel_refusal(self) -> str:
        """Why this run is not cancelled (the module docstring's boundary); "" when it is."""
        if self.status in IN_FLIGHT:
            return ""
        if self.status == "completed":
            return f"it is completed/{self.conclusion}, so there is nothing to cancel"
        return f"its status reads {self.status}, which is not a status of a run in flight"


def parse_runs(raw: str) -> list[Run]:
    """The projection's rows, newest first; a row without a numeric id is dropped."""
    runs: list[Run] = []
    for line in herestring_lines(newest_first_lines(raw, 1, 2)):
        _created, rid, name, event, status, conclusion, attempt = tab_fields(line, 7)
        if is_digits(rid) and rid != "0":
            runs.append(Run(rid, placeholder(name), placeholder(event), status, conclusion, placeholder(attempt)))
    return runs


def _unread(session: GhSession, what: str, outcome: str = "nothing was re-run") -> NoReturn:
    held = " The polling budget made no call: wait for its hold, do not repeat this sooner." if session.quota_stopped() else ""
    fail(3, f"rerun: could not read {what} ({session.err_line() or 'it did not answer'}); {outcome}.{held}")


def _check_cancel_jobs(session: GhSession, repo: str, ids: Sequence[str], force: bool,
                       sent: int = 0, pending: str = "") -> None:
    """A manual cancel names no queued job to exclude. Even that job may have started by now."""
    blocked: list[str] = []
    for rid in ids[sent:]:
        jobs = read_jobs_complete(session, repo, rid)
        if not jobs:
            _unread(session, f"a complete nonempty jobs list for run {rid}", pending or "nothing was cancelled")
        running = running_besides(jobs, "")
        if running and not force:
            names = ", ".join(f"{shlex.quote(job.name)} (job {job.jid})" for job in running)
            blocked.append(f"run {rid} has jobs that may be running: {names}")
    if blocked:
        if pending:
            fail(3, f"rerun: REFUSING to retry: {'; '.join(blocked)}. {pending}.")
        fail(1, f"rerun: REFUSING, nothing was cancelled: {'; '.join(blocked)}.",
             "Use cancel with --force to discard running work.")


def _check_repeat(session: GhSession, repo: str, run: Run, jid: str) -> None:
    # gh --job takes a repository-wide id. Bind it to the head's run before sending it.
    if not run.repeatable():
        fail(1, f"rerun: REFUSING, run {run.rid} is {run.state()}. Repeat requires a completed successful run.")
    jobs = read_jobs_complete(session, repo, run.rid)
    if not jobs:
        _unread(session, f"a complete nonempty jobs list for run {run.rid}")
    matches = [job for job in jobs if job.jid == jid]
    if len(matches) != 1 or matches[0].status != "completed" or matches[0].conclusion != "success":
        fail(1, f"rerun: REFUSING, expected one completed successful job {jid} in run {run.rid}'s latest jobs.")


def _one_tip_repo(session: GhSession, repo: str) -> None:
    if session.config.repo_flag and repos_disagree(repo, session.config.repo):
        die(f"rerun: tip names {shlex.quote(repo)} and --repo names {shlex.quote(session.config.repo)},"
            " two explicit targets that disagree; name the repo once.")


def run(session: GhSession, args: list[str]) -> int:
    if not args or not args[0]:
        die(USAGE)
    tip = args[0] == "tip"
    if tip:
        # ``owner/name#1`` is parse_ref's own check of a repository name, the whole of it.
        if len(args) < 3 or parse_ref(f"{args[1]}#1") is None or not args[2] or args[2].startswith("-"):
            die(f"rerun: tip names <owner/name> <branch>; {USAGE}")
        ids = args[3:]
        if ids[:1] == ["wait"]:
            return tip_wait(session, args[1], args[2], ids[1:])
    elif len(args) > 1 and args[1] in ("jobs", "failed-jobs", "job-log", "wait"):
        return recovery_read(session, args)
    else:
        ids = args[1:]
    action: Action = "failed"
    force = False
    jid = ""
    if ids and ids[0] == "repeat":
        if tip or len(ids) != 3 or any(not is_digits(i) or not i.strip("0") for i in ids[1:]):
            die(USAGE)
        action, ids, jid = "repeat", [ids[1]], ids[2]
    elif ids and ids[0] == "cancel":
        if tip:
            die("rerun: tip re-runs a branch tip's finished runs and never cancels one: a run in flight"
                f" there is the branch's answer to come; {USAGE}")
        action, ids = "cancel", ids[1:]
        if "--force" in ids:
            if ids.count("--force") > 1:
                die(f"rerun: --force is named twice; {USAGE}")
            force = True
            ids.remove("--force")
        if not ids:
            die(f"rerun: cancel names at least one run id; {USAGE}")
    elif "--all" in ids:
        if ids.count("--all") > 1:
            die(f"rerun: --all is named twice; {USAGE}")
        action, ids = "all", [rid for rid in ids if rid != "--all"]
        if not ids:
            die(f"rerun: --all re-runs the runs named, and names none; {USAGE}")
    for rid in ids:
        if not is_digits(rid):
            die(f"rerun: a run id is a number, got '{rid}'; {USAGE}")
    if len(set(ids)) != len(ids):
        die(f"rerun: a run id is named twice; {USAGE}")
    if tip:
        repo, branch = args[1], args[2]
        _one_tip_repo(session, repo)
        label = f"{repo} {branch}"
        lister = f"pr-review.sh rerun tip {shlex.quote(repo)} {shlex.quote(branch)}"
        # The repository as ``--repo``: ``base``'s own first slashed word is a branch once REPO is set.
        verdict = f"pr-review.sh --repo {shlex.quote(repo)} base {shlex.quote(branch)} --wait"
        head = session.retry("read", ["api", f"repos/{repo}/git/ref/heads/{encode_ref(branch)}", "--jq", REF_JQ])
        if not isinstance(head, GhOk) or not FULL_SHA.fullmatch(head.stdout):
            _unread(session, f"{repo} {branch}'s tip")
        sha = head.stdout
        whose = f"{label}'s tip {sha[:8]}"
        query = f"head_sha={sha}&branch={encode_ref(branch)}&event=push"
    else:
        target = pr_arg(args[0], session.config.repo, session)
        repo, pr = target.repo, target.num
        label = f"{repo}#{pr}"
        lister = f"pr-review.sh rerun {label}"
        verdict = f"pr-review.sh checks {label} --wait"
        head = session.retry("read", ["api", f"repos/{repo}/pulls/{pr}", "--jq", '.head.sha // "-"'])
        if not isinstance(head, GhOk) or head.stdout in ("", "-"):
            _unread(session, f"{label}'s head")
        sha = head.stdout
        whose = f"{label}'s head {sha[:8]}"
        query = f"head_sha={sha}"
    listed = session.retry(
        "read", ["api", "--paginate", f"repos/{repo}/actions/runs?{query}&per_page=100", "--jq", RUNS_JQ]
    )
    if not isinstance(listed, GhOk):
        _unread(session, f"the workflow runs of {label} @{sha[:8]}")
    runs = parse_runs(listed.stdout)
    by_id = {r.rid: r for r in runs}
    if not ids:
        cli.say(f"rerun {label} @{sha[:8]}: {len(runs)} workflow run(s) on the {'tip' if tip else 'head'};"
                " none re-run (name run ids to re-run)")
        for r in runs:
            why = r.refusal()
            mark = "re-runnable" if not why else "not re-run"
            cli.say(f"  run {r.rid}  {r.name}  ({r.event})  {r.state()}  attempt {r.attempt or '?'}  {mark}")
        if not tip and any(r.event == "pull_request" for r in runs):
            cli.say(INHERITED_RED)
        cli.say(f"rerun: head={sha} sent=0")
        return 0
    refused: list[str] = []
    repeats: list[str] = []
    for rid in ids:
        found = by_id.get(rid)
        if found is None:
            refused.append(f"run {rid} is not a workflow run of {whose}")
        elif action == "repeat":
            _check_repeat(session, repo, found, jid)
        else:
            why = found.cancel_refusal() if action == "cancel" else found.refusal()
            if why:
                refused.append(f"run {rid} ({found.name}): {why}")
                # The tip form has no ``repeat``.
                if action != "cancel" and not tip and found.repeatable():
                    repeats.append(f"To repeat one successful job of run {rid}: `{lister} repeat {rid} <job-id>`"
                                   f" (`{lister} jobs {rid}` lists the ids; a red repeat of a required job"
                                   " makes the head red).")
    done = "cancelled" if action == "cancel" else "re-run"
    if refused:
        fail(
            1,
            f"rerun: REFUSING, nothing was {done}: {'; '.join(refused)}.",
            f"`{lister}` lists the {'tip' if tip else 'head'}'s runs.",
            *repeats,
        )
    if action == "cancel":
        _check_cancel_jobs(session, repo, ids, force)
    sent = 0
    noun = "cancel(s)" if action == "cancel" else "re-run(s)"
    for rid in ids:
        found = by_id[rid]
        if action == "repeat":
            argv = ["run", "rerun", "--job", jid, "--repo", repo]
        elif action == "cancel":
            argv = cancel_args(rid, repo)
        else:
            argv = rerun_args(rid, repo, failed=action == "failed")
        command = gh_text(argv)
        after = f" {sent} {noun} were sent before it." if sent else ""
        recheck = _no_resend if action == "repeat" else None
        if action == "cancel":
            # As on exhausted retries, distinguish a write already attempted from a preflight refusal.
            pending = (f"`{command}` failed at the gateway and may have landed.{after}"
                       f" Read `{lister}` (its status) before repeating it")
            recheck = partial(_check_cancel_jobs, session, repo, ids, force, sent, pending)
        try:
            result = session.retry("write", argv, before_retry=recheck)
        except _NoResend:
            result = GhUnanswered()
        match result:
            case GhOk():
                sent += 1
                what = {"failed": "its failed jobs re-run", "all": "every job re-run", "cancel": "cancelled",
                        "repeat": f"job {jid} and its dependents re-run"}[action]
                cli.say(
                    f"rerun {label} @{sha[:8]}: run {rid} ({shlex.quote(found.name)},"
                    f" {found.status if action == 'cancel' else found.conclusion}, attempt"
                    f" {found.attempt or '?'}): {what} — {command}"
                )
            case GhUnanswered() if session.quota_stopped():
                fail(
                    3,
                    f"rerun: `{command}` was not sent ({session.err_line()}): the polling budget made no call.{after}",
                    "Wait for its hold; do not repeat this sooner.",
                )
            case GhFailed() if api_rejection(session.err_line()) and session.unclear_attempts() == 0:
                fail(1, f"rerun: `{command}` was rejected: {session.err_line()}.{after}")
            case GhFailed() | GhUnanswered():
                fail(
                    3,
                    f"rerun: `{command}` failed ({session.err_line()}) and may have landed.{after}",
                    f"Read `{lister}` (its {'status' if action == 'cancel' else 'attempt'})"
                    " before repeating it.",
                )
            case _:
                assert_never(result)
    if action == "cancel":
        target = shlex.quote(label)
        waits = "; ".join(f"pr-review.sh rerun {target} wait {rid}" for rid in ids)
        cli.say(
            f"rerun {label}: await the cancel with: {waits};"
            f" then re-run with: pr-review.sh rerun {target} {' '.join(ids)}"
        )
    else:
        # A re-run keeps its id, and the list can serve the old attempt for a while after it, so a
        # wait started at once can read the attempt just re-run (#1489, #1527): the verdict to await
        # is the new attempt's, and a tip or head that moved meanwhile is judged afresh by the wait.
        if not tip and any(by_id[rid].event == "pull_request" for rid in ids):
            cli.say(INHERITED_RED)
        attempts = ", ".join(
            f"run {rid} at attempt {int(by_id[rid].attempt) + 1}" if is_digits(by_id[rid].attempt)
            else f"run {rid} at a new attempt" for rid in ids)
        cli.say(f"rerun {label}: once `{lister}` lists {attempts} (or the {'tip' if tip else 'head'} has"
                f" moved), await the verdict with: {verdict}")
        if action == "repeat":
            cli.say(f"A red repeat of a required job makes the head red. After that attempt succeeds,"
                    f" get the next job id with: {lister} jobs {ids[0]}")
    cli.say(f"rerun: head={sha} sent={sent}")
    return 0


# The PR read ``cancel_merged`` starts from: its head and head branch, and its base repository's
# default branch.
MERGED_PR_JQ = (
    '[(.head.sha // "-"), (.head.ref // "-"), (.base.repo.default_branch // "-")]'
    ' | map(if type == "string" and length > 0 then . else "-" end) | @tsv'
)
# One released run re-read right before its cancel: what (d) binds, at that instant.
MERGED_RUN_JQ = (
    '[(.status // "unknown"), ((.run_attempt // 0) | tostring), (.event // "-"), (.head_sha // "-"),'
    ' (.head_branch // "-")] | map(if type == "string" and length > 0 then . else "-" end) | @tsv'
)


class _NoResend(Exception):
    """Send once (``before_retry``): a resend could reach an attempt no read judged."""


def _no_resend() -> None:
    raise _NoResend


def cancel_merged(session: GhSession, repo: str, pr: str, head: str, released: Sequence[tuple[str, str]],
                  hold: Callable[[str], str | None]) -> int:
    """AFTER A MERGE (the module header's boundary, (a)-(e)): cancel those of ``released`` -- the
    (run id, attempt) pairs the merge gate's last round released for this PR at ``head`` -- that
    still hold, ``hold`` being the gate's ``run_inflight_hold``; say which on stdout, and which it
    left running and why; how many cancels were sent. Nothing else is read or cancelled, and with
    nothing released no call is made. A failed read or write is a warning, the merge having landed."""
    if not released:
        return 0
    label, h8 = f"{repo}#{pr}", head[:8]
    lister = f"pr-review.sh rerun {shlex.quote(label)}"

    def quota() -> str:
        return "" if not session.quota_stopped() else (
            " on the API quota (the polling budget's hold, or GitHub refusing the call): no later run is read"
            " or cancelled")

    def stop(what: str) -> None:
        warn(f"after the merge, {what} could not be read ({session.err_line() or 'it did not answer'}){quota()};"
             f" no further run was cancelled. A pull_request run still going there holds a runner: `{lister}` lists them.")

    # (b): the PR's head branch, which is not the repository's default branch.
    pr_read = session.retry("read", ["api", f"repos/{repo}/pulls/{pr}", "--jq", MERGED_PR_JQ])
    pr_head, ref, default = tab_fields(pr_read.stdout if isinstance(pr_read, GhOk) else "", 3)
    if not isinstance(pr_read, GhOk) or "-" in (ref, default) or pr_head != head:
        stop(f"{label}'s head branch at the merged head {h8}")
        return 0
    if ref == default:
        cli.say(f"after the merge, {label}: no run of the merged head {h8} is cancelled: its head is the"
                f" default branch {default}")
        return 0
    sent = 0
    for rid, attempt in released:
        # (c): only advisory jobs still unfinished, read now; (e) after it.
        why = hold(rid)
        if session.quota_stopped():
            stop(f"run {rid}'s jobs")
            return sent
        if why is None:
            # (d): the same attempt, still in flight, read after the jobs (an attempt only grows,
            # so the jobs judged were that attempt's).
            again = session.retry("read", ["api", f"repos/{repo}/actions/runs/{rid}", "--jq", MERGED_RUN_JQ])
            if not isinstance(again, GhOk):
                stop(f"run {rid}")
                return sent
            now = tab_fields(again.stdout, 5)
            if now[0] not in IN_FLIGHT or now[1:] != [attempt, "pull_request", head, ref]:
                why = (f"it is no longer the attempt {attempt} in flight the gate released"
                       f" (now {now[0]}, attempt {now[1]})")
        if why is not None:
            cli.say(f"after the merge, {label}: run {rid} of the merged head {h8}, released by the gate at attempt"
                    f" {attempt}, is left running: {why}")
            continue
        argv = cancel_args(rid, repo)
        command = gh_text(argv)
        by_hand = cancel_advice(rid, repo, pr)
        try:
            result = session.retry("write", argv, before_retry=_no_resend)
        except _NoResend:
            warn(f"after the merge, `{command}` was refused at the gateway ({session.err_line()}) and is not"
                 f" resent: `{lister}` reads its status before {by_hand}.")
            continue
        match result:
            case GhOk():
                sent += 1
                cli.say(f"after the merge, {label}: run {rid} of the merged head {h8}, attempt {attempt}, in flight"
                        f" only in advisory jobs, cancelled — {command}")
            case GhUnanswered() if session.quota_stopped():
                warn(f"after the merge, `{command}` was not done{quota()}. Once the quota allows: {by_hand}")
                return sent
            case GhFailed() if api_rejection(session.err_line()) and session.unclear_attempts() == 0:
                warn(f"after the merge, `{command}` was rejected: {session.err_line()}.")
            case GhFailed() | GhUnanswered():
                warn(f"after the merge, `{command}` failed ({session.err_line()}) and may have landed:"
                     f" `{lister}` reads its status before {by_hand}.")
            case _:
                assert_never(result)
    return sent


def recovery_read(session: GhSession, args: list[str]) -> int:
    """Budgeted recovery reads; see the module header for the readiness boundary."""
    verb = args[1]
    expected = (4, 5) if verb == "job-log" else (3, 4) if verb == "wait" else (3,)
    if len(args) not in expected or not is_digits(args[2]) or not args[2].strip("0"):
        die("usage: rerun <pr> jobs|failed-jobs <run-id>; job-log <run-id> <job-id> [tail-lines]; wait <run-id> [seconds]")
    extra = args[3:]
    # GitHub identifiers are not signed 32-bit counters; only sizes/durations are bounded.
    bounds = extra[1:] if verb == "job-log" else extra
    if verb == "job-log" and (not is_digits(extra[0]) or not extra[0].strip("0")):
        die("rerun: job id must be a positive integer")
    if any(not is_digits(x) or not 0 < int(x) <= INTMAX for x in bounds):
        die(f"rerun: tail lines and wait seconds must be positive integers up to {INTMAX}")
    target = pr_arg(args[0], session.config.repo, session)
    repo, pr, rid = target.repo, target.num, args[2]
    clock = clock_from_env(os.environ)
    timing = checks_timing(os.environ)
    seconds = int(extra[0]) if verb == "wait" and extra else 900
    deadline = clock.now() + seconds
    if verb == "wait" and session.budget is not None:
        session.budget.observe("build", seconds, repo, pr)
    last: str | None = None
    delay: int | None = None
    while True:
        head = session.retry("read", ["api", f"repos/{repo}/pulls/{pr}", "--jq", '.head.sha // "-"'])
        if not isinstance(head, GhOk) or head.stdout in ("", "-"):
            _unread(session, "the PR head")
        # A head read that waited answers the current head; a later held read may be
        # addressed with that now-stale SHA. Repeat from the head before judging it.
        if session.budget is not None:
            session.budget.waited = False
        listed = session.retry("read", ["api", "--paginate",
            f"repos/{repo}/actions/runs?head_sha={head.stdout}&per_page=100", "--jq", RUNS_JQ])
        if not isinstance(listed, GhOk):
            _unread(session, "the head's runs")
        if session.budget is not None and session.budget.waited:
            continue
        found = next((r for r in parse_runs(listed.stdout) if r.rid == rid), None)
        if found is None:
            fail(1, f"rerun: run {rid} is not on {repo}#{pr}'s current head")
        if verb != "wait":
            break
        cli.say(f"rerun wait: run {rid} {found.state()}")
        if found.status == "completed":
            return 0
        if clock.now() >= deadline:
            fail(4, f"rerun wait: run {rid} still unfinished; wait spent")
        delay = _wait_pause(session, clock, timing, deadline, delay, last != found.state(),
                            f"run {rid} on {shlex.quote(f'{repo}#{pr}')}")
        last = found.state()
    jobs = read_jobs(session, repo, rid)
    if verb == "job-log":
        jid = extra[0]
        job = next((j for j in jobs if str(j.get("id")) == jid), None)
        if job is None or job.get("status") != "completed" or conclusion_class(str(job.get("conclusion"))) != "red":
            fail(1, f"rerun: job {jid} is not a completed failed job of run {rid}")
        log = read_job_log(session, repo, jid)
        if not isinstance(log, GhOk):
            _unread(session, f"job {jid}'s log")
        lines = int(extra[1]) if len(extra) > 1 else 80
        cli.say("\n".join(sanitize_log(log.stdout).splitlines()[-lines:]))
        state = session.budget.dir if session.budget is not None else budget_dir(os.environ)
        cli.note("rerun job-log", save_log(log.stdout, repo, jid, state))
    else:
        for job in jobs:
            if verb == "failed-jobs" and conclusion_class(str(job.get("conclusion"))) != "red":
                continue
            cli.say(f"job {job.get('id')} {shlex.quote(str(job.get('name')))} "
                    f"{job.get('status')}/{job.get('conclusion')}")
    return 0


def _wait_pause(session: GhSession, clock: Clock, timing: Timing, deadline: int, delay: int | None,
                changed: bool, subject: str) -> int:
    """Sleep between two reads of a wait, within its deadline; the pause, for the next one's backoff."""
    cap = session.budget.build_cap if session.budget is not None else timing.interval
    delay = pause(timing.interval, cap, delay, changed)
    nap = min(delay, max(0, deadline - clock.now()))
    sleep_for_poll(clock, nap, backed_off=delay > timing.interval, subject=f"rerun wait for {subject}",
                   reason="the run is unfinished")
    return delay


# One run by its id: the fields THE BRANCH RUN'S WAIT binds and judges, from one response.
BRANCH_RUN_JQ = (
    '[((.id // 0) | tostring), (.status // "unknown"), (.conclusion // "pending"), ((.run_attempt // "-") | tostring),'
    ' (.event // "-"), (.head_sha // "-"), (.repository.full_name // "-"), (.head_repository.full_name // "-"),'
    ' (.head_branch // "-"), ((.workflow_id // "-") | tostring), (.name // "-")]'
    ' | map(if type == "string" and length > 0 then . else "-" end) | @tsv'
)


def tip_wait(session: GhSession, repo: str, branch: str, args: Sequence[str]) -> int:
    """THE BRANCH RUN'S WAIT (module header): the verdict of one run of ``branch``."""
    if len(args) not in (1, 2) or not is_digits(args[0]) or not args[0].strip("0"):
        die("usage: rerun tip <owner/name> <branch> wait <run-id> [seconds]")
    seconds = positive_seconds(args[1], "rerun: wait's [seconds]") if len(args) == 2 else 900
    _one_tip_repo(session, repo)
    rid = args[0].lstrip("0")
    clock = clock_from_env(os.environ)
    timing = checks_timing(os.environ)
    deadline = clock.now() + seconds
    if session.budget is not None:
        session.budget.observe_run(seconds, repo, rid)
    where = f"{repo} {shlex.quote(branch)}"
    unknown = "the run's state is unknown, neither green nor red"
    last: tuple[str, int] | None = None
    delay: int | None = None
    state, newest = "", 0
    while True:
        read = session.retry("read", ["api", f"repos/{repo}/actions/runs/{rid}", "--jq", BRANCH_RUN_JQ])
        if not isinstance(read, GhOk):
            if api_rejection(session.err_line()):
                die(f"rerun wait: REFUSING run {rid}: {repo} has no such run readable here"
                    f" ({session.err_line()}). That says nothing of a run's outcome.")
            _unread(session, f"run {rid} of {repo}", unknown)
        got, status, conclusion, attempt, event, sha, own, source, ref, workflow, name = tab_fields(read.stdout, 11)
        if got != rid or not FULL_SHA.fullmatch(sha) or not is_digits(attempt) or "-" in (event, own):
            fail(3, f"rerun: run {rid} of {repo} read without its id, commit, attempt, event or repository; {unknown}.")
        if source != own:
            whose = "a repository that is gone" if source == "-" else source
            die(f"rerun wait: REFUSING run {rid}: it is a run of branch {shlex.quote(ref)} of {whose}, not of {where}.")
        if ref != branch:
            die(f"rerun wait: REFUSING run {rid}: it is a run of branch {shlex.quote(ref)}, not of {where}.")
        if event.startswith("pull_request"):
            die(f"rerun wait: REFUSING run {rid}: it is a {event} run, a PR's and not {where}'s own;"
                " `rerun <pr> wait` and `checks <pr> --wait` read those.")
        served = f"{status}/{conclusion}" if status == "completed" else status
        # A late answer about an attempt already replaced: neither judged nor the run's state.
        late = int(attempt) < newest
        cli.say(f"rerun wait: run {rid} {served}, attempt {attempt}"
                + (f" (a late answer: attempt {newest} was read before)" if late else ""))
        if not late:
            state, newest = served, int(attempt)
        # Completed before its conclusion is served, the run is not judged yet.
        judged = status == "completed" and not late
        verdict = conclusion_class(conclusion) if judged else "pending"
        if verdict != "pending":
            break
        if clock.now() >= deadline:
            fail(4, f"rerun wait: run {rid} of {where} still unfinished ({state}, attempt {newest}) after"
                    f" {seconds} s; wait spent, no verdict.")
        delay = _wait_pause(session, clock, timing, deadline, delay, last != (state, newest), f"run {rid} of {where}")
        last = (state, newest)
    what = f"run {rid} ({shlex.quote(name)}, {event}) of {where}, attempt {attempt}, concluded {conclusion}"
    match verdict:
        case "green":
            cli.say(f"rerun wait: GREEN: {what}. It holds at commit {sha}.")
            return 0
        case "red":
            fail(1, f"rerun wait: RED: {what}, at commit {sha}.")
        case "nogo":
            how = "cancelled, by hand or replaced by a newer run (GitHub does not record which)" \
                if conclusion == "cancelled" else "stopped"
            fail(5, f"rerun wait: STOPPED: {what}, at commit {sha}. It was {how}, so it judged nothing. The workflow's runs there:"
                    f" gh run list --repo {repo} --branch {shlex.quote(branch)} --workflow {workflow}")
        case _:
            assert_never(verdict)


def read_job_log(session: GhSession, repo: str, jid: str) -> GhResult:
    """One budgeted read of a job's full log, escapes kept (THE JOB LOG); advisoryreds.py's too."""
    read = ["api", f"repos/{repo}/actions/jobs/{jid}/logs"]
    try:
        return session.retry("read", [*read, ESCAPES_FLAG])
    except GhRefusedOwn:
        # A gh before 2.101 knows no such flag, and withholds no log either (core.py's
        # _ESCAPE_REFUSAL); its refusal sent nothing, so the plain read is the one call.
        if session.err_line() != f"unknown flag: {ESCAPES_FLAG}":
            raise
        return session.retry("read", read)


def sanitize_log(text: str) -> str:
    """The text with every terminal control sequence gone (the JOB-LOG SANITIZER BOUNDARY)."""
    return _SURROGATE.sub("\ufffd", _CONTROL.sub("", _ESCAPE_SEQUENCE.sub("", text)))


def save_log(text: str, repo: str, jid: str, state: str) -> str:
    """Write the log as read, escapes kept, under ``state``, atomically; the stderr line that says where."""
    directory = os.path.join(state, "job-logs") if state else tempfile.gettempdir()
    path = os.path.join(directory, f"{repo.replace('/', '--')}--{jid}.log")
    tmp = ""
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".new.", dir=directory)
        with os.fdopen(fd, "wb") as out:
            out.write((text + "\n" if text else "").encode("utf-8", "surrogateescape"))
        os.replace(tmp, path)
    except OSError as exc:
        if tmp:
            with contextlib.suppress(OSError):
                os.remove(tmp)
        return f"the log as read was not saved to {shlex.quote(path)} ({exc.strerror}); only stdout's sanitized tail was printed"
    return f"the log as read (terminal escapes kept) is saved at {shlex.quote(path)}; stdout's tail is sanitized"


def read_jobs(session: GhSession, repo: str, rid: str) -> list[dict[str, object]]:
    """Current attempt's jobs, paginated; reusable by other recovery readers."""
    result = session.retry("read", ["api", "--paginate",
        f"repos/{repo}/actions/runs/{rid}/jobs?filter=latest&per_page=100", "--jq", '.jobs[] | @json'])
    if not isinstance(result, GhOk):
        _unread(session, f"run {rid}'s jobs")
    jobs: list[dict[str, object]] = []
    try:
        for line in result.stdout.splitlines():
            value: object = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError("not a job object")
            job = cast(dict[str, object], value)
            if not isinstance(job.get("id"), int):
                raise ValueError("missing job id")
            jobs.append(job)
    except (ValueError, TypeError):
        fail(3, "rerun: unreadable jobs response")
    return jobs

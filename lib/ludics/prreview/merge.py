"""``pr-review.sh merge <pr> [-C <clone>] [--override <reason>] [--wait[=s]] [--rerun-failed-once]
[--allow-no-verdict] [--require-green] [--over-checkpoint <reason>] [--over-measurement <reason>]
[--over-run <reason>] [--evidence-base <sha>] [-- <gh pr merge args...>]``: read the build signal, then
merge the head it was read for. ``-C`` names the clone the merge build uses (mergebuild.py), read first of all. Every
option may also stand before ``<pr>`` (``merge -C <clone> <pr>``, as ``git -C`` is written), up to a
``--``.

Ported from the shell's ``cmd_merge`` with ``refuse_merge_queue``, ``await_mergeable`` and
``absent_base_holds`` (ludics-lite#403). The gate and the merge are one command on purpose
(ahrefs/ocannl#694: a gate you have to remember to run separately is the gate that was missing for
seven merges). The order of the reads is the shell's, and it is load-bearing -- each position was a
review round:

  the body's closing-keyword scan (lead time), the merge queue (a close-out merge), the advisory
  list, the branch tip (#960, ``branch_tip_gate``), --evidence-base's base (EVIDENCE BASE below), a --wait's clone preflight without ``-C`` (#944,
  mergebuild.py's ``clone_preflight``) and conflict preflight (ludics-lite#729,
  ``conflict_preflight``), the gate (with the override's waiver), the branch tip again after a
  --wait that did not end green, the close-out refusals, the merge-build config, where there is one
  the open review threads, the review checkpoint's hold and the evidence the PR owes, a first time
  (#2246, #2271, ``holds_preflight``), the merge lease where
  the repository's merges take turns (#1921), with that config --evidence-base's base again, the base drift, where that
  drift asks for a build the measurement inputs and the assigned runs a first time (#2293, ``fleet_holds_preflight``), the build of
  the would-be merge commit where the repository asks for one (mergebuild.py, #611), then the
  merge lease where the config itself names it; then before
  EVERY attempt and gateway resend: the body again, the commit series, the open review threads,
  the merge queue, an ABSENT verdict's base (ludics-lite#523), the review checkpoint's hold on the
  gated head — including head-bound measurement checkpoints (#1412) — with ``--over-checkpoint``'s one post (checkpoint.py, #1242),
  on the same read of the comments the evidence the PR owes at that head (evidence.py, #1966),
  the MEASUREMENT INPUTS of active measurements and passing results awaiting their owners, read afresh
  from the fleet's registry (measurement.py, #1695), with ``--over-measurement``'s one post, the assigned
  correctness runs of that same read the merge would conflict with (assignedrun.py, #1964), with ``--over-run``'s
  one post, then the lease's ownership
  and the head branch tip (read with the current base when a local build ran, #1241), then
  --evidence-base's base, last;
  then what the merge goes over (an override's
  waived red, a merge-build failure the base alone shares, an unread signal), announced once, after every refusal before the first call has
  passed; then the call, bound to the gated head (``--match-head-commit``), and the merged state confirmed
  over REST, with the head it merged at (``confirm``, ludics#823); merged at the gated head, the cancel of
  that head's ``pull_request`` runs the merge made moot (rerun.py's AFTER A MERGE, #873), then the
  config's ``post-merge`` command (mergebuild.py's AFTER THE LANDING, #1864), neither of which
  changes the exit.

POST-WRITE LANDING CONFIRMATION -- the recovery boundary (#1289, #1340). Once a first ``gh pr merge``
write has been sent (an outer retry or a gateway-backoff resend), any pre-write exit with status in
(1, 3, 4, 5) reads the PR's state over REST before refusing:
  - any refusal during ``pre_merge_reads`` (including a stale build before a gateway resend);
  - the ABSENT retry limit (``attempt >= 3`` after a moved base re-gates);
  - a build refresh failure or refresh-limit refusal (``refresh_build``, ``refuse_stale_build``);
  - a dispatch-time lease refusal (``lease.require_current`` before announcing or in
    ``before_dispatch`` after the polling budget gate, on either an outer retry or a resend).
On ``merged: true``, ``confirm`` uses that same read (#1830), judging the original
gated head frozen after ``judge()`` (even if an ABSENT re-gate read a successor). On
``merged: false``, the original refusal and exit stand. Report armed auto-merge on an open PR and
under ``--require-green`` try to disable it, reporting the outcome. A disable that fails outranks the
refusal (#1925): exit 3, the PR still armed to land a later head ungated, in one message that puts the
disable by hand before the refusal it quotes. This is a single snapshot, with no wait for a later
landing or arming. An unanswered or non-boolean probe leaves
the landing unknown (exit 3), quoting the refusal: another caller could have merged, or a forwarded
``--delete-branch`` could have failed its cleanup with a gateway's text after landing.

Exits outside this boundary NEVER probe REST ``.merged``:
  - any refusal before the first merge write is dispatched (initial gate, initial build, lease
    acquisition, first-attempt pre-merge reads, initial refreshes, and first-attempt dispatch);
  - usage/configuration errors (exit 2) and signal terminations (128+n);
  - recognized answers of ``gh pr merge`` itself (``_MERGE_REFUSALS``: base/head moves and
    ``recheck-mergeable`` exits);
  - ``confirm`` itself and post-call lease release.

AMBIGUOUS FAILURE (#1723). Any other failure of the ``gh pr merge`` call (a 500, a 504, a transport
error, GraphQL's "Something went wrong", the gateway refusing every attempt, a quota refusal) does
not say whether the PR merged, so the PR is read back over REST (``settle_ambiguous``) and what it
says is the answer. The write is never sent again after one (#708). ``merged=true`` goes to
``confirm``: the merge commit named, exit 0 at the gated head and 1 at another. ``merged=false`` on
an open PR is read up to ``LANDING_READS`` times with a ``LANDING_PAUSE`` s pause between (each read's
own retries are on top), since a backend the gateway gave up on may still be finishing; then exit 3 with the state, the head and whether auto-merge is armed (under
``--require-green`` the first read that finds it armed disables it, as ``confirm`` does). A PR closed
without merging is exit 1. A read that does not answer leaves the landing unknown: exit 3, asking for
that read. A gateway refusal (502, 503) is resent by the retry policy as before, except that with
flags forwarded after ``--`` the text may be a later step's (``--delete-branch``'s, after the merge
landed), so there the PR is read back before each resend, and only one that reads open is sent
again. The boundary: a request that lands after the last read is the caller's re-read to find,
and what a forwarded flag does after the merge (``--delete-branch``) is not verified.

EVIDENCE BASE (#2288). ``--evidence-base <sha>`` names the base commit the PR's evidence was measured
against, for a PR that owes a comparison with the newest base. Without it nothing here is read or said.
With it the merge goes on only while the base branch's tip IS that commit (drift.py's ``base_advance``):
  - commits past it: exit 1, the commits and their changed paths listed, and the command to run once
    the comparison is repeated at the new tip;
  - a commit that is not on the base branch (the PR's own head) or not in the repository: exit 1, saying
    that, and never that the base moved. A value that is no full SHA: exit 2, with nothing read;
  - a read that fails: a warning at the two early looks, exit 3 at the last.
It looks before the wait, before a merge build (once the merge lease is held), and last before every call
and resend, after a build's own base check and before a rebuild on a moved base. ``--auto`` and a base
with a merge queue are refused, and an auto-merge found armed after the call is disabled as under
``--require-green``, since each lands the PR later, on a base this did not read. The paths listed are the
commits' net change, for the reader: the command does not know what the evidence reads, so it always
asks for the comparison again. A base that moves between the last look and GitHub's
write is the integration loop's to catch, as for every read here.

MERGE LEASE (#1269). ``lease fleet`` with ``trigger always`` in the default-branch merge-build
config makes upgraded callers sharing the same fleet anchor and state directory serialize per
case-normalized ``owner/name``. The initial build runs in parallel. The lease covers final checks, refreshes (slot
waits included), and the merge call and its resends. An owner token and 120-second expiry on the
anchor's clock live under ``FLEET_ANCHOR_STATE/merge-leases/``. Renewal while held keeps a live
holder current. An unanswered renewal leaves the current proof usable until its deadline. A dead
holder's token expires, and a waiter can take over. The wait for the lease is what is left of
``--wait``, at least 1800 seconds, and the line that starts it says how long (#2407). The build that
passed before it is used if the base has not moved, and refreshed if it has. No later call takes it
over. A wait that runs out or an expired or lost lease refuses a new merge write. Removing the config
line restores unleased merges. Roll out the reader on every merging box, then drain in-flight merges
before enabling it. Older readers reject the new config line and exit 2.

TURNS (#1921). Where the default branch has ``.github/ship-pr-merge-turns`` (mergebuild.py's MERGE
TURNS) and the build config has no ``lease fleet``, a merge takes the same lease BEFORE it reads the
base, build or no build, so no merge that takes turns can land during another's build. The config is read
again once the lease is held. The wait for a turn is what is left of ``--wait``, at least 7200
seconds. A turn makes one attempt at a slot, whose waits ``--wait`` does not lengthen: a slot that does not start
the build ends the merge with exit 3, which frees the lease, and the caller runs the merge again. The order
is always lease, then slot. A turn rides out an anchor that gives no answer for less than the lease's
120 seconds, and then refuses: not reaching the anchor says nothing of the holder, which may be
renewing. While the anchor is down these merges therefore stop, until it is back or a push or a web
merge removes the file. A caller from before this file existed takes no turn: it merges as before, and can
make a holder refresh. Waiters poll, so turns are not first come, first served.

The lease cannot fence web merges, direct pushes, deferred auto-merges or any other writer outside
this protocol, including a request already sent by a holder that loses its lease. GitHub pins only
the head. Before every send, the live base must equal the checked base. A moved base gets up to
two refreshes, with a proven disjoint fast-forward delta required for the second. A base that moves
before a gateway resend still refuses, as does movement of an ABSENT verdict's base at that point.
The interval between the last read and GitHub's write remains the integration loop's to catch.

Exit: 0 merged at the gated head; 1 refused (red, a moved head, a head that is not the branch's, a
real conflict, an open thread, a review checkpoint that holds it, evidence it owes, a measurement's declared inputs it
changes, an assigned correctness run it would conflict with, a base that is not --evidence-base's
commit, a deferred merge) or merged at a head the gate did not judge;
2 usage; 3 something that decides it could not be read (the branch tip at the last read before the
call included) -- under ``--wait``, a read of the gate's
that did not answer (the head's, the check runs', the workflow runs') is read again after a pause
instead (ludics-lite#795, ludics#808), so there 3 means the wait's budget was spent with none
answering, or GitHub refused the read, and the message names the failures; 4 no verdict (a merge
build past its bound among them: its refusal says whether a re-run would repeat it, #982); 5 the head was superseded;
6 no verdict because a build job never got a runner (runners.py: NO RUNNER, NEVER STARTED), and the
one recovery ``--wait`` makes per head run (``Recovery``) is spent or failed, or there was no wait
to make it in -- the refusal names the commands; 7 no verdict because a head run completed
``cancelled`` with no red (a job's ``timeout-minutes`` cap, a person's or a concurrency cancel), and
``--wait``'s one rerun of it (``Recovery``) was cancelled again, did not take, or failed -- the
refusal names the rerun commands (#928); or such a run was started by ``workflow_dispatch``, which
``--wait`` never reruns (#1036: evidence someone asked for, not the PR's own build), and the refusal
names the ways past it (a re-push, or ``--override``, which waives a check or run cancelled at the
gate's first read). Without ``--wait`` such a run is a 4, as before. ``--allow-no-verdict`` still
merges a 6 or a 7 unread.

``--rerun-failed-once`` (#1065; needs ``--wait``, refused beside ``--override`` and
``--allow-no-verdict``): the wait settles a red (``checks --settle``'s hold), then reruns the failed
jobs of its runs once with a fresh budget (``Recovery``, RED), saying so on a ``RERUN`` line. A red
again after the rerun, or one it does not rerun, is the ordinary 1, the refusal naming both attempts
or why no rerun was made.
"""

import os
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Literal, NoReturn, assert_never

from ludics import cli
from ludics.prreview.checkpoint import hold_of, posts_of, read_comments
from ludics.prreview.branchtip import FULL_SHA, Clear, Gone, Lags, Tip, Unread, classify_tip, read_tip, warning
from ludics.prreview.checks import parse_wait
from ludics.prreview.knobs import SLOT_WAIT_MAX, positive_seconds
from ludics.prreview.closekw import MultiClose, SeriesClose
from ludics.prreview.core import (
    GhArgsRefused,
    GhOutputWithheld,
    GhFailed,
    GhOk,
    GhResult,
    GhSession,
    GhUnanswered,
    api_rejection,
    die,
    fail,
    pr_arg,
    shell_quote,
    warn,
)
from ludics.prreview.reply import MARKER, mention_refusal
from ludics.prreview.rerun import INHERITED_RED, cancel_merged
from ludics.prreview.drift import (
    Advance, AdvanceUnread, Drift, OffBase, base_advance, read_base_drift, say_advance,
)
from ludics.prreview.clock import Clock, clock_from_env
from ludics.prreview.gate import Gate, GateConfig, RunKey, load_gate_config
from ludics.prreview.mergebuild import (
    CONFIG_FILE, BuildConfig, BuildVerdict, Ceiling, SlotOverride, clone_of, clone_preflight, merge_build,
    owed_evidence, post_merge, read_config, read_local_sides, read_turns, refresh_build,
    retained_build_logs, select_steps, slot_override, window_bound,
)
from ludics.prreview.mergelease import WAIT as LEASE_WAIT, MergeLease
from ludics.prreview import assignedrun, evidence, measurement
from ludics.prreview.runners import (
    HeadRun,
    Idle,
    Orphan,
    Step,
    Stop,
    Wait,
    cancel_advice,
    cancel_args,
    cancel_safe,
    gh_text,
    read_jobs_complete,
    recovery_text,
    rerun_advice,
    rerun_args,
    rerun_command,
    whole_run_advice,
)
from ludics.prreview.shtext import tab_fields
from ludics.prreview.threads import merge_threads_gate

USAGE = (
    "usage: merge <pr> [-C <clone>] [--override <reason>] [--wait[=seconds]] [--rerun-failed-once]"
    " [--allow-no-verdict] [--require-green] [--over-checkpoint <reason>] [--over-measurement <reason>]"
    " [--over-run <reason>] [--evidence-base <sha>] [--slot-wait <seconds>] [-- <gh pr merge args...>]"
)

_SPACE = " \t\n\r\f\v"
_REASON = re.compile(f"[^{_SPACE}]+[{_SPACE}]+[^{_SPACE}]+")
_MAX_BUILD_REFRESHES = 2
_TURN_WAIT = 7200  # the least a merge waits for its turn: each one ahead may hold it for a build
# How a head that nothing builds gets a run (ludics#552), for a refusal with no verdict. It judges no workflow
# of the base's and promises no run. No dispatch: GitHub reads the workflow files at the event's own ref
# (https://docs.github.com/en/actions/concepts/workflows-and-actions/workflows), and the head's lacks the base's.
GET_A_RUN = (
    "GitHub starts no run when only the base moves: where no run or check is named above to wait for, merge the"
    " base in and push, or close and reopen the PR, then re-run merge. If neither gets a run, verify the head"
    " locally and have the maintainer merge it with --allow-no-verdict."
)
# What clears the gate's ``conflict`` (ludics#1110): neither a run nor a waiver does.
RESOLVE_CONFLICT = "Merge or rebase the base in, resolve, push, then run merge again for the new head."


@dataclass
class Options:
    pr: str
    override: str = ""
    wait_for: int = 0
    allow_no_verdict: bool = False
    require_green: bool = False
    # ``--rerun-failed-once`` (#1065): a settled red is rerun once under the wait (``Recovery``).
    rerun_failed_once: bool = False
    gh_args: list[str] = field(default_factory=lambda: list[str]())
    forwarded: bool = False
    # ``--over-checkpoint <reason>`` (#1242): merge over the review checkpoint's hold, the reason
    # posted on the PR just before the merge call (checkpoint.py).
    over_checkpoint: str = ""
    # ``--over-measurement <reason>`` (#1695): merge over the declared inputs of a protected
    # measurement, accepting its re-measurement, the reason posted on the PR (measurement.py).
    over_measurement: str = ""
    # ``--over-run <reason>`` (#1964): merge over an assigned correctness run this merge conflicts
    # with, accepting that it is run again, the reason posted on the PR (assignedrun.py).
    over_run: str = ""
    # ``--evidence-base <sha>`` (#2288): the base commit the evidence was measured against (EVIDENCE
    # BASE), and which of ``words`` holds it (``Merge.again``).
    evidence_base: str = ""
    evidence_at: int = 0
    # ``-C <dir>``: the clone the merge build uses (mergebuild.py, ludics-lite#730); None is the
    # working directory. It never names the repository, which comes from the PR argument (#92).
    checkout: str | None = None
    # ``--slot-wait <seconds>`` (#1724): the merge build's free-slot wait, over its default and
    # SHIP_PR_MERGE_SLOT_WAIT (mergebuild.py's THE SLOT WAIT); None: not given.
    slot_wait: int | None = None
    # The words given, and which of them is the PR (``Merge.again``).
    words: tuple[str, ...] = ()
    pr_at: int = 0

    @property
    def undeferred(self) -> str:
        """What a merge that lands now or not at all is called, empty for one GitHub may land later."""
        if self.require_green:
            return "a close-out merge"
        return "a merge with --evidence-base" if self.evidence_base else ""


def parse(args: list[str], config: GateConfig) -> Options:
    """The PR is the first word that is not an option or an option's value: the options may stand
    before it as well as after it (``merge -C <clone> <pr>``, the order of ``git -C``), up to a
    ``--``, after which every word is ``gh pr merge``'s."""
    opts = Options(pr="")
    rest = list(args)
    while rest:
        arg = rest[0]
        if arg == "--override":
            if len(rest) < 2 or not rest[1]:
                fail(1, "--override needs a reason")
            opts.override = rest[1]
            rest = rest[2:]
            continue
        if arg == "--over-checkpoint":
            if len(rest) < 2 or not rest[1]:
                die("merge: --over-checkpoint needs a reason: why this head merges without a confirm clearing it")
            opts.over_checkpoint = rest[1]
            rest = rest[2:]
            continue
        if arg == "--over-measurement":
            if len(rest) < 2 or not rest[1]:
                die("merge: --over-measurement needs a reason: why this PR merges over a measurement's inputs")
            opts.over_measurement = rest[1]
            rest = rest[2:]
            continue
        if arg == "--over-run":
            if len(rest) < 2 or not rest[1]:
                die("merge: --over-run needs a reason: why this PR merges over an assigned correctness run")
            opts.over_run = rest[1]
            rest = rest[2:]
            continue
        if arg == "--evidence-base" or arg.startswith("--evidence-base="):
            if opts.evidence_base:
                die("merge: --evidence-base is given twice; name one commit")
            used = 2 if arg == "--evidence-base" else 1
            value = "".join(rest[1:2]) if used == 2 else arg[len("--evidence-base=") :]
            if not FULL_SHA.fullmatch(value):
                die(
                    "merge: --evidence-base takes the full 40-character SHA of the base commit the evidence was",
                    f"measured against, not {shell_quote(value)}. Nothing was read.",
                )
            opts.evidence_base, opts.evidence_at = value, len(args) - len(rest) + used - 1
            rest = rest[used:]
            continue
        if arg == "-C":
            if len(rest) < 2 or not rest[1]:
                die("merge: -C needs a directory, a clone of the PR's repository for the merge build")
            if opts.checkout is not None:
                die("merge: -C is given twice; give the clone once (ludics#1759)")
            opts.checkout = rest[1]
            rest = rest[2:]
            continue
        if arg == "--slot-wait":
            if len(rest) < 2:
                die("merge: --slot-wait needs whole seconds, how long the merge build waits for a free slot")
            opts.slot_wait = positive_seconds(rest[1], "merge: --slot-wait", SLOT_WAIT_MAX)
            rest = rest[2:]
            continue
        if arg.startswith("--slot-wait="):
            opts.slot_wait = positive_seconds(arg[len("--slot-wait=") :], "merge: --slot-wait", SLOT_WAIT_MAX)
        elif arg.startswith("--override="):
            opts.override = arg[len("--override=") :]
        elif arg.startswith("--over-checkpoint="):
            opts.over_checkpoint = arg[len("--over-checkpoint=") :]
        elif arg.startswith("--over-measurement="):
            opts.over_measurement = arg[len("--over-measurement=") :]
        elif arg.startswith("--over-run="):
            opts.over_run = arg[len("--over-run=") :]
        elif arg == "--wait":
            opts.wait_for = config.checks_wait
        elif arg.startswith("--wait="):
            opts.wait_for = parse_wait(arg[len("--wait=") :], "merge")
        elif arg == "--allow-no-verdict":
            opts.allow_no_verdict = True
        elif arg == "--require-green":
            opts.require_green = True
        elif arg == "--rerun-failed-once":
            opts.rerun_failed_once = True
        elif arg == "--check" or arg.startswith("--check="):
            die(
                "merge: --check is checks-only. merge's gate is every non-advisory check of the head,",
                "never a subset; wait on one check with `checks <pr> --wait --check <ERE>`, then merge.",
            )
        elif arg == "--":
            opts.gh_args = rest[1:]
            break
        elif not opts.pr and not arg:
            fail(1, USAGE)
        elif not opts.pr and not arg.startswith("-"):
            opts.pr = arg
            opts.words, opts.pr_at = tuple(args), len(args) - len(rest)
        else:
            die(f"merge: unknown option '{arg}' (extra `gh pr merge` flags go after --)")
        rest = rest[1:]
    if not opts.pr:
        fail(1, USAGE)
    opts.forwarded = bool(opts.gh_args)
    if not opts.gh_args:
        opts.gh_args = ["--merge"]  # the repo convention: preserve the commit series
    for arg in opts.gh_args:
        if arg == "--match-head-commit" or arg.startswith("--match-head-commit="):
            die(
                "merge: --match-head-commit is set by the",
                "script to the head the build signal was read for, and cannot be forwarded.",
            )
    if opts.rerun_failed_once:
        if opts.wait_for <= 0:
            die("merge: --rerun-failed-once needs a --wait of more than 0 seconds: the rerun is waited for")
        if opts.override:
            die(
                "merge: --rerun-failed-once cannot be combined with --override — the override decides to",
                "merge over a red, the rerun asks the red again; give one.",
            )
        if opts.allow_no_verdict:
            die(
                "merge: --rerun-failed-once cannot be combined with --allow-no-verdict — a rerun still",
                "running at the deadline would merge unread over the red it was asked about.",
            )
    if opts.require_green:
        for arg in opts.gh_args:
            if arg == "--auto" or arg.startswith("--auto="):
                die(
                    "merge: --require-green cannot be combined with --auto — a close-out",
                    "merge lands the gated head now or refuses; it is never deferred to auto-merge.",
                )
    if opts.evidence_base and any(arg == "--auto" or arg.startswith("--auto=") for arg in opts.gh_args):
        die(
            "merge: --evidence-base cannot be combined with --auto — auto-merge lands the PR later,",
            "on whatever base it has then.",
        )
    # grep reads lines: a reason is two words on ONE line of it.
    if opts.override and not any(_REASON.search(line) for line in opts.override.split("\n")):
        die(
            f"merge: --override takes a REASON in words, not '{opts.override}'. Say why this red (or",
            "cancelled) check is known-unrelated to this PR — e.g. --override 'ci Deps step fails on an opam solve,",
            "same red on master before this branch existed'.",
        )
    if opts.over_checkpoint and not any(_REASON.search(line) for line in opts.over_checkpoint.split("\n")):
        die(
            f"merge: --over-checkpoint takes a REASON in words, not '{opts.over_checkpoint}'. Say why this head",
            "merges without a confirm clearing it; the reason is posted on the PR.",
        )
    if opts.over_checkpoint:
        mention_refusal("merge", opts.over_checkpoint)
    if opts.over_measurement and not any(_REASON.search(line) for line in opts.over_measurement.split("\n")):
        die(
            f"merge: --over-measurement takes a REASON in words, not '{opts.over_measurement}'. Say why this PR",
            "merges over a measurement's declared inputs, accepting its re-measurement; the reason is posted on the PR.",
        )
    if opts.over_measurement:
        mention_refusal("merge", opts.over_measurement)
    if opts.over_run and not any(_REASON.search(line) for line in opts.over_run.split("\n")):
        die(
            f"merge: --over-run takes a REASON in words, not '{opts.over_run}'. Say why this PR merges over an",
            "assigned correctness run it conflicts with, accepting that it is run again; the reason is posted on the PR.",
        )
    if opts.over_run:
        mention_refusal("merge", opts.over_run)
    return opts


@dataclass
class _Recovered:
    """What the recovery did to one head run: ``cancel`` (a NEVER STARTED, the rerun still to
    come) or ``rerun``; the attempt it acted on; and when (the clock's seconds)."""

    action: Literal["cancel", "rerun"]
    attempt: int | None
    at: int


@dataclass
class _Red:
    """One run ``--rerun-failed-once`` reran: its name, and the conclusion and attempt it reran;
    ``second`` the rerun's attempt and conclusion once it read completed."""

    name: str
    conclusion: str
    attempt: int
    second: tuple[int, str] | None = None


class Recovery:
    """``merge --wait``'s one recovery per head run per wait, from a job that never got a runner
    (runners.py; ludics-lite#560, #728). Its writes are the only ones it makes, both on a run of
    the gated head, each recorded BEFORE it is sent so an ambiguous one is never sent again:

    - NO RUNNER: ``gh run rerun <id> --failed``, and the wait's deadline moves to at least
      ``now + wait`` -- the rerun gets the budget the first run had.
    - NEVER STARTED: the run's jobs re-read (runners.py's ``cancel_safe``: the job still ``queued``,
      no other job that may be running, ludics#1534), then ``gh run cancel <id>``, and the deadline
      moves to at least ``TRANSITION`` seconds on; on a later round that sees the run completed,
      the rerun as above. The re-read is applied to each of the run's candidates: one it refutes
      leaves the gate's orphans (no report line, no advice), and the run is cancelled when any
      survives. A cancel that has not completed the
      run within ``TRANSITION`` seconds ends the wait, naming a second cancel only when a fresh
      whole read shows nothing of the run running, else the read of the head's runs.
    - After a rerun, a job of the run that again never got a runner on a LATER attempt is the second
      occurrence: the wait ends. Jobs still of the attempt that was rerun are the API showing the
      old attempt, ignored for ``TRANSITION`` seconds, after which the rerun did not take and the
      wait ends too.

    - CANCELLED (#928): the newest completed run of a workflow and event (the run ``run_signal``
      judges), not advisory, concluded ``cancelled`` -- no red, or the fold would be RED and nothing
      recovers -- with no NO RUNNER of its own, no newer run of that workflow and event in
      flight, and not cancelled only in advisory jobs (``Gate.run_stopped_hold``, ludics#958: such
      a run holds neither ``checks`` nor the wait, so it is never rerun and never a 7). A job its
      own ``timeout-minutes`` cap stopped has this shape (the job and the run read ``cancelled``,
      the check run too). The run is re-read (``status``, ``conclusion``,
      ``run_attempt``) and, still completed ``cancelled`` at a readable attempt, rerun once as a NO
      RUNNER is, with the same deadline move. A LATER attempt read ``cancelled`` again is the second
      cancellation and ends the wait; the attempt that was rerun still read after ``TRANSITION``
      seconds is a rerun that did not take, and ends it too. These ends are ``code`` 7.
    - A run whose event is ``workflow_dispatch`` gets no write of this recovery (#1036): a
      dispatch is evidence someone asked for, not the PR's own build, and a rerun of it spent
      another full run (90 min on #1028) on something that judges nothing. CANCELLED of one,
      re-read still completed ``cancelled`` (a NO RUNNER of one included: it is completed
      cancelled too), ends the wait, ``code`` 7 with ``dispatched`` set; merge's refusal names the
      ways past it. A NEVER STARTED of one ends it as a recovery-less wait would, ``code`` 6.
    - A run ``--override`` recorded as cancelled at the gate's first read (``cancelled-run:<id>``)
      gets no write either, its jobs that never got a runner included: the override is the
      decision to merge over it.
    - RED (#1065), under ``--rerun-failed-once`` alone: a red round with no check of the fold left
      running (``Gate.recover_red``; merge sets ``Gate.settle`` with it, so a red does not end the
      wait while a check runs). The targets are ``Gate.failed_runs``: each red check's run and each
      red run no check shows, all or none. Each is re-read; a run not yet ``completed`` waits
      (GitHub reruns the failed jobs of a finished run only) within the deadline as it stands, and
      a read that fails waits too. A run at ``run_attempt`` above 1 was rerun already, by anyone
      (this wait's NO RUNNER or CANCELLED among them), and is never rerun again: no target is
      rerun, and the red ends the wait. Otherwise every target gets ``gh run rerun <id>
      --failed``, the same record-then-send write and deadline move as a NO RUNNER, and a
      ``RERUN`` line on stdout; there is one such rerun per wait. After it, a target still read at
      the attempt that was rerun waits ``TRANSITION`` seconds, then ends the wait (the rerun did
      not take); a later attempt waits until it reads completed; once every target has, a red
      round ends the wait as the ordinary red, exit 1, and merge's refusal names both attempts
      (``rerun_lines``). Never rerun: a red the advisory list explains (it is no red of the fold or
      of ``run_signal``, so it is no target), a red only a check of another app shows (it maps to
      no run), and a red under ``--override`` (merge refuses the combination). Not read: the
      fleet's launch halt (issue-wave's ``HALT``). It lives on the fleet's anchor box and names a
      red of the default branch's tip in prose, not a PR head's run, so nothing here could tell
      which run a halt names; a rerun writes nothing a halt holds back.

    Boundary of CANCELLED: it reads the round's run list, one jobs read per completed
    ``cancelled`` run, and one run read per such run, nothing else. It reruns ``cancelled``
    alone: ``stale`` and ``action_required`` stop a run too, but a rerun answers neither (an
    approval does), so they stay the 4 they were. A jobs read or run read that fails, or a run
    read that answers no attempt, classifies nothing that round: no write, and the gate's wait
    goes on as it would without a recovery. A run a person cancelled on purpose is rerun too (a
    dispatched one aside); stop the merge, not the run, to keep it from landing.

    Before each write the PR head is re-read: a head that moved is ``superseded`` (5), and nothing
    is written; one that could not be re-read is ``unread`` (3). Every other end leaves ``why`` and
    ``commands`` for merge's exit ``code``: 6 for a job that never got a runner, 7 for a cancelled
    run."""

    TRANSITION = 300

    def __init__(
        self, session: GhSession, repo: str, num: str, gate: Gate, clock: Clock, wait_for: int,
        rerun_red: bool = False,
    ) -> None:
        self.session = session
        self.repo = repo
        self.num = num
        self.gate = gate
        self.clock = clock
        self.wait_for = wait_for
        self.done: dict[str, _Recovered] = {}
        self.why = ""
        self.commands: list[str] = []
        self.superseded = ""
        self.unread = False
        self.code = 6
        # The id of the dispatched run the wait ended on (#1036), for merge's refusal; "" none.
        self.dispatched = ""
        # RED (#1065): on under --rerun-failed-once; the runs it reran, by id; why it made none.
        self.rerun_red = rerun_red
        self.reds: dict[str, _Red] = {}
        self.red_skip = ""

    def advice(self, rid: str) -> str:
        """The re-run of ``rid``'s failed jobs by hand, for ``commands``: the budgeted verb, never
        the raw call ``write`` sends (runners.py's ``rerun_advice``)."""
        return rerun_advice(rid, self.repo, self.num)

    def whole_run(self, rid: str) -> str:
        """The whole-run rerun, named after ``advice`` as its fallback and not as a second step:
        sent after a failed-jobs rerun that took, it meets a run in flight (which ``rerun``'s
        boundary refuses). The budgeted verb's ``--all`` form (runners.py's ``whole_run_advice``)."""
        return f"or, where that rerun gets no further, the whole run: {whole_run_advice(rid, self.repo, self.num)}"

    def cancel(self, rid: str) -> str:
        """The cancel of ``rid`` by hand, for ``commands``: the budgeted verb's ``cancel`` form
        (runners.py's ``cancel_advice``), never the raw call ``write`` sends."""
        return cancel_advice(rid, self.repo, self.num)

    def listing(self) -> str:
        """The budgeted read of the head's runs (``rerun <pr>`` with no run id), for advice."""
        return f"pr-review.sh rerun {shlex.quote(f'{self.repo}#{self.num}')}"

    def stop(self, why: str, *commands: str, code: int = 6) -> Stop:
        self.why = why
        self.commands = list(commands)
        self.code = code
        return Stop()

    def head_moved(self) -> bool:
        read = self.session.retry("read", ["api", f"repos/{self.repo}/pulls/{self.num}", "--jq", '.head.sha // "-"'])
        if not isinstance(read, GhOk) or read.stdout in ("", "-"):
            self.why = f"the PR head could not be re-read before the recovery's write ({self.session.err_line()})"
            self.unread = True
            return True
        if read.stdout != self.gate.check_sha:
            self.superseded = read.stdout
            return True
        return False

    def write(self, rid: str, action: Literal["cancel", "rerun"], attempt: int | None, now: int,
              reason: str = "a build job never got a runner") -> bool:
        """Record, then send, one write; False (with ``why``) when it was not sent or failed."""
        if self.head_moved():
            return False
        self.done[rid] = _Recovered(action, attempt, now)
        args = cancel_args(rid, self.repo) if action == "cancel" else rerun_args(rid, self.repo)
        warn(f"{self.repo}#{self.num}: run {rid}: {reason}; recovering once: {gh_text(args)}")
        result = self.session.retry("write", args)
        if isinstance(result, GhOk):
            return True
        # An attempt that failed without saying whether it ran (a 500, a 504: #708) may have landed.
        unclear = isinstance(result, GhUnanswered) or self.session.unclear_attempts() > 0
        # The call itself is the warn line's above; the refusal names the action (#1484 review), so
        # the only commands it prints are the budgeted verb's.
        what = "cancel" if action == "cancel" else "rerun of the failed jobs"
        self.why = (
            f"the recovery's {what} of run {rid} failed ({self.session.err_line()})"
            + (
                f"; it may have landed — read the head's runs (`{self.listing()}`) before repeating it, and"
                " where they no longer hold the run, the PR has left that head: merge again instead"
                if unclear else ""
            )
        )
        self.commands = [self.advice(rid)] if action == "rerun" else [self.cancel(rid), self.advice(rid)]
        return False

    def cancelled_runs(self, runs: list[HeadRun]) -> list[HeadRun]:
        """The round's head runs CANCELLED reads (the class docstring): newest first, one per
        workflow and event, completed ``cancelled``, not advisory, no newer run of the key in
        flight, and held by the gate (``Gate.run_stopped_hold``): a run cancelled only in advisory
        jobs holds nothing, so it is not rerun (ludics#958), and one whose job list did not answer
        classifies nothing that round. A run the override waived (#1036) is left out."""
        seen: set[str] = set()
        out: list[HeadRun] = []
        for run in runs:
            if not run.rid or self.gate.is_advisory(run.name):
                continue
            key = f"{run.wid}/{run.event}"
            if key in seen:
                continue
            seen.add(key)
            if self.gate.waives(RunKey("cancelled-run", run.rid)):
                continue
            if run.status == "completed" and run.conclusion == "cancelled":
                hold = self.gate.run_stopped_hold(run.rid)
                if hold is not None and not hold[1]:
                    out.append(run)
        return out

    def read_run(self, rid: str) -> tuple[str, str, int] | None:
        """The run's status, conclusion and attempt as it stands; None when the read failed or
        answered no attempt."""
        result = self.session.retry(
            "read",
            [
                "api",
                f"repos/{self.repo}/actions/runs/{rid}",
                "--jq",
                '[(.status // "-"), (.conclusion // "-"), ((.run_attempt // "-") | tostring)] | @tsv',
            ],
        )
        if not isinstance(result, GhOk):
            return None
        status, concl, attempt = tab_fields(result.stdout, 3)
        return (status, concl, int(attempt)) if re.fullmatch("[0-9]+", attempt) else None

    def not_rerun(self, run: HeadRun) -> Stop | None:
        """A CANCELLED run started by ``workflow_dispatch`` (#1036), re-read still completed
        ``cancelled``: the wait ends on it, ``code`` 7, and nothing is written. The command named
        is the rerun by hand, for its verdict. None when the re-read fails or reads it moved (a
        rerun by hand since the round's run list): nothing this round."""
        state = self.read_run(run.rid)
        if state is None or state[:2] != ("completed", "cancelled"):
            return None
        self.dispatched = run.rid
        return self.stop(
            f"run {run.rid} ({shlex.quote(run.name)}) was started by workflow_dispatch, evidence someone asked"
            " for and not the PR's own build, so merge --wait does not rerun it",
            self.advice(run.rid),
            code=7,
        )

    def rerun_cancelled(self, run: HeadRun, now: int) -> Step | None:
        """CANCELLED for one run: Stop, Wait (a rerun sent, or one still to show), or None (nothing
        to do this round)."""
        rid = run.rid
        done = self.done.get(rid)
        state = self.read_run(rid)
        if state is None:
            return None
        status, concl, attempt = state
        if status != "completed" or concl != "cancelled":
            return None
        if done is None:
            if not self.write(rid, "rerun", attempt, now, "it was cancelled before its jobs were judged"):
                self.code = 7
                return Stop()
            return Wait(now + self.wait_for)
        if done.attempt is not None and attempt > done.attempt:
            return self.stop(
                f"run {rid} was cancelled again on its rerun (attempt {attempt}): the one rerun this wait"
                " makes per run is spent",
                self.advice(rid),
                self.whole_run(rid),
                code=7,
            )
        if now - done.at >= self.TRANSITION:
            return self.stop(
                f"run {rid} still reads cancelled at attempt {attempt} {(now - done.at) // 60} min after"
                " its rerun, which did not take",
                self.advice(rid),
                code=7,
            )
        return Wait()

    def rerun_failed(self, now: int) -> Step:
        """RED for a red round with no check left running (the class docstring): Wait (a rerun
        sent, a target not finished, or a rerun still to show), Stop (a write that failed or a
        rerun that did not take), or Idle (the red ends the wait)."""
        if self.reds:
            return self.after_rerun(now)
        self.red_skip = ""
        targets, why = self.gate.failed_runs()
        if why or not targets:
            self.red_skip = why
            return Idle()
        sent: list[tuple[str, str, str, int]] = []
        for rid, name in targets:
            label = f"run {rid} ({shlex.quote(name)})"
            state = self.read_run(rid)
            if state is None:
                self.red_skip = f"{label} could not be re-read ({self.session.err_line() or 'it answered no attempt'})"
                return Wait(why=f"--rerun-failed-once holds the red: {self.red_skip}")
            status, concl, attempt = state
            if status != "completed":
                self.red_skip = f"{label} was still {status}, and GitHub reruns the failed jobs of a finished run only"
                return Wait(why=f"--rerun-failed-once holds the red: {self.red_skip}")
            if attempt > 1:
                self.red_skip = f"{label} is at attempt {attempt}: it was rerun already, and a head run is rerun once"
                return Idle()
            sent.append((rid, name, concl, attempt))
        for rid, name, concl, attempt in sent:
            if not self.write(rid, "rerun", attempt, now, f"it concluded {concl} (--rerun-failed-once)"):
                return Stop()
            self.reds[rid] = _Red(name, concl, attempt)
            cli.say(
                f"RERUN: {self.repo}#{self.num}: run {rid} ({shlex.quote(name)}) concluded {concl} at attempt"
                f" {attempt}; its failed jobs re-run once (--rerun-failed-once), with a fresh"
                f" {self.wait_for // 60} min wait: {rerun_command(rid, self.repo)}"
            )
        return Wait(now + self.wait_for, self.rerun_why())

    def after_rerun(self, now: int) -> Step:
        """RED after its rerun: Wait until every rerun run reads completed at a later attempt, Stop
        once one still reads the attempt that was rerun ``TRANSITION`` seconds on, else Idle."""
        # Keep the record even when the rerun no longer counts. The one retry is spent.
        for rid, red in self.reds.items():
            if red.second is not None or self.gate.run_superseded(rid):
                continue
            state = self.read_run(rid)
            if state is None:
                return Wait(why=self.rerun_why())
            status, concl, attempt = state
            if attempt <= red.attempt:
                at = self.done[rid].at
                if now - at >= self.TRANSITION:
                    self.why = (
                        f"run {rid} still reads attempt {attempt} {(now - at) // 60} min after its rerun,"
                        " which did not take"
                    )
                    return Stop()
                return Wait(why=self.rerun_why())
            if status != "completed":
                return Wait(why=self.rerun_why())
            red.second = (attempt, concl)
        return Idle()

    def rerun_why(self) -> str:
        """The heartbeat's note while the reruns have not finished: no check of the red may read
        running yet, so the runs rerun are what the wait names."""
        runs = ", ".join(f"run {rid} ({shlex.quote(red.name)})" for rid, red in self.reds.items()
                         if red.second is None and not self.gate.run_superseded(rid))
        return f"--rerun-failed-once reran the failed jobs of {runs}; waiting for the rerun to finish"

    def rerun_lines(self) -> list[str]:
        """What ``--rerun-failed-once`` did, for merge's red refusal: both attempts of each run it
        reran, or why it made no rerun."""
        if not self.reds:
            why = self.why or self.red_skip or (
                "the red had not settled when the wait ended (a check of it was still running)"
                if self.gate.check_pending > 0
                else "nothing was rerun"
            )
            return [f"--rerun-failed-once made no rerun: {why}."]
        lines: list[str] = []
        for rid, red in self.reds.items():
            first = f"run {rid} ({shlex.quote(red.name)}) concluded {red.conclusion} at attempt {red.attempt}"
            if red.second is not None:
                lines.append(f"--rerun-failed-once: {first}, and {red.second[1]} at attempt {red.second[0]}, its one rerun.")
            elif self.gate.run_superseded(rid):
                lines.append(f"--rerun-failed-once: {first}, rerun once and superseded.")
            else:
                lines.append(f"--rerun-failed-once: {first}, rerun once; {self.why or 'its rerun has no verdict yet'}.")
        return lines

    def still_queued(self, rid: str) -> bool:
        """The re-read right before the cancel: the scan's rule (``cancel_safe``) applied to EACH of
        the run's NEVER STARTED candidates against one fresh, complete read. The survivors replace
        the run's candidates in the gate's orphans, so neither its report nor merge's refusal names
        a job that read refuted (ludics#1534); True when any survived, and the run is cancelled."""
        fresh = read_jobs_complete(self.session, self.repo, rid)
        self.gate.orphans = [
            o for o in self.gate.orphans
            if not (o.rid == rid and o.kind == "never-started") or cancel_safe(fresh, o.job.jid)
        ]
        return any(o.rid == rid and o.kind == "never-started" for o in self.gate.orphans)

    def __call__(self, orphans: list[Orphan], runs: list[HeadRun]) -> Step:
        now = self.clock.now()
        if self.rerun_red and self.gate.verdict in ("red", "runred") and self.gate.check_pending == 0:
            return self.rerun_failed(now)
        until = 0
        acted = False
        by_run: dict[str, Orphan] = {}
        for orphan in orphans:
            by_run.setdefault(orphan.rid, orphan)
        # No write on a run the override waived as cancelled, nor on a dispatched one (#1036; the
        # class docstring): a completed one is CANCELLED's below, a dispatch never started ends here.
        events = {run.rid: run.event for run in runs}
        for rid in list(by_run):
            if self.gate.waives(RunKey("cancelled-run", rid)):
                del by_run[rid]
            elif events.get(rid) == "workflow_dispatch" and rid not in self.done:
                orphan = by_run.pop(rid)
                if orphan.kind == "never-started":
                    return self.stop(
                        f"run {rid} was started by workflow_dispatch, evidence someone asked for and not the"
                        " PR's own build, so merge --wait does not recover its job that never started",
                        recovery_text(orphan, self.repo, self.num),
                    )
        for rid, orphan in by_run.items():
            done = self.done.get(rid)
            attempt = orphan.job.attempt
            if done is None:
                acted = True
                if orphan.kind == "never-started":
                    if not self.still_queued(rid):
                        continue
                    if not self.write(rid, "cancel", attempt, now):
                        return Stop()
                    # The wait outlives the cancel's window, so the rerun it promises is made (or
                    # the window's end is what stops it), however near its deadline it was sent.
                    until = max(until, now + self.TRANSITION)
                    continue
                if not self.write(rid, "rerun", attempt, now):
                    return Stop()
                until = max(until, now + self.wait_for)
            elif done.action == "cancel" and orphan.kind == "no-runner":
                acted = True
                if not self.write(rid, "rerun", done.attempt, now):
                    return Stop()
                until = max(until, now + self.wait_for)
            elif done.action == "rerun" and attempt is not None and done.attempt is not None and attempt > done.attempt:
                return self.stop(
                    f"run {rid} got no runner again on its rerun (attempt {attempt}): the one recovery this wait"
                    " makes per run is spent",
                    # A NEVER STARTED on the new attempt leaves the run in flight: cancel it first.
                    recovery_text(orphan, self.repo, self.num),
                    self.whole_run(rid),
                )
            elif now - done.at >= self.TRANSITION:
                return self.stop(
                    f"run {rid} still shows the job that never got a runner {(now - done.at) // 60} min after"
                    f" its {done.action}, which did not take",
                    recovery_text(orphan, self.repo, self.num),
                )
            else:
                acted = True
        # A cancelled run whose job did read as started after all (a runner took it between the
        # re-read and the cancel) is no NO RUNNER, but it was stopped by this recovery: rerun it.
        for run in runs:
            done = self.done.get(run.rid)
            if done is None or done.action != "cancel" or run.rid in by_run:
                continue
            acted = True
            if run.status == "completed":
                if not self.write(run.rid, "rerun", done.attempt, now):
                    return Stop()
                until = max(until, now + self.wait_for)
            elif now - done.at >= self.TRANSITION:
                # A second cancel is named only on a fresh, complete read with nothing of the run
                # running (runners.py's ``cancel_safe``, ludics#1534); else the run's state is read.
                if cancel_safe(read_jobs_complete(self.session, self.repo, run.rid), None):
                    return self.stop(
                        f"run {run.rid} is still in flight {(now - done.at) // 60} min after its cancel",
                        self.cancel(run.rid),
                        self.advice(run.rid),
                    )
                return self.stop(
                    f"run {run.rid} is still in flight {(now - done.at) // 60} min after its cancel, a job of it"
                    " running or its jobs not read whole, so no second cancel is named: read its runs, and once"
                    " it completes rerun it",
                    self.listing(),
                    self.advice(run.rid),
                )
        # A head run cancelled with no red (#928): nothing the gate holds on moves until it is
        # rerun. A run with an orphan, or one this recovery cancelled, is the loops' above.
        for run in self.cancelled_runs(runs):
            done = self.done.get(run.rid)
            if run.rid in by_run or (done is not None and done.action == "cancel"):
                continue
            if done is None and run.event == "workflow_dispatch":
                stop = self.not_rerun(run)
                if stop is not None:
                    return stop
                continue
            step = self.rerun_cancelled(run, now)
            match step:
                case None:
                    pass
                case Stop():
                    return step
                case Wait(until=at):
                    acted = True
                    until = max(until, at)
                case Idle():
                    pass
                case _:
                    assert_never(step)
        return Wait(until) if acted else Idle()


class _AlreadyMerged(Exception):
    """A read saw a landing. Confirm it without another merge write, from ``state`` when that read
    was ``_STATE_JQ``'s own."""

    def __init__(self, state: GhOk | None = None) -> None:
        super().__init__()
        self.state = state


class Merge:
    def __init__(
        self, session: GhSession, repo: str, num: str, config: GateConfig, clock: Clock, opts: Options
    ) -> None:
        self.session = session
        self.repo = repo
        self.num = num
        self.config = config
        self.clock = clock
        self.opts = opts
        self.gate = Gate(session, repo, config, clock, orphans_on=True, images_on=True, conflicts_on=True)
        # The one recovery from a job that never got a runner, under --wait only: a merge that does
        # not wait does not rerun (runners.py; Recovery above).
        self.recovery = Recovery(session, repo, num, self.gate, clock, opts.wait_for, opts.rerun_failed_once)
        self.multi = MultiClose(session, repo)
        self.series = SeriesClose(session, repo)
        # What the merge goes over (--override's waived red, --allow-no-verdict's unread signal):
        # each a stdout line and its stderr record, held by judge() and said by announce() just
        # before the first merge call. Said at the verdict, "merging" stood above a refusal that
        # followed it -- --require-green's, the merge build's, an open thread's (ludics-lite#684).
        self.announced: list[tuple[str, tuple[str, ...]]] = []
        # The hold --over-checkpoint's reason was last posted for (checkpoint_gate), and whether
        # its "nothing to go over" note was said: a hold read on a later attempt that is not the
        # one posted is posted too, so no attempt goes over a hold unrecorded.
        self.over_checkpoint_posted: str | None = None
        self.over_checkpoint_noted = False
        # measurement_gate's: the holds --over-measurement's reason was last posted for, whether its
        # no-hold note was said, and the unread notes already said (one each, the read is per attempt).
        self.over_measurement_posted: frozenset[str] | None = None
        self.over_measurement_noted = False
        self.measurement_unread: set[str] = set()
        self.measurement_owned: set[str] = set()
        # The merge-build config that judges this merge, once run() has read it: confirm() runs its
        # post-merge command.
        self.build_config: BuildConfig | None = None
        # run_gate's: the (run, commit) pairs --over-run's reason was last posted for, and the notes said.
        self.over_run_posted: frozenset[tuple[str, str]] | None = None
        self.run_notes: set[str] = set()
        self.no_list_noted = False  # evidence_owed's: that the project has no EVIDENCE LIST was said

    def drift(self) -> Drift:
        def local(base_ref: str, base_sha: str, head_sha: str, merge_base: str) -> Drift | str:
            where = self.opts.checkout or os.getcwd()  # the build's clone
            return read_local_sides(self.repo, self.num, where, base_ref, base_sha, head_sha, merge_base)

        return read_base_drift(self.session, self.repo, self.num, self.config.stale_base, local=local)

    def refuse_merge_queue(self) -> None:
        """``refuse_merge_queue``: a close-out merge (or one with --evidence-base) refuses a base with a
        merge queue (1), and one whose queue could not be read (3) -- the queue is GraphQL-only, and
        unread is not "no queue"."""
        repo, pr = self.repo, self.num
        kind = self.opts.undeferred
        base = self.session.retry("read", ["api", f"repos/{repo}/pulls/{pr}", "--jq", ".base.ref"])
        if not isinstance(base, GhOk) or not base.stdout:
            fail(
                3,
                f"NOT merging {repo}#{pr}: the base branch",
                f"could not be read ({self.session.err_line()}), so whether it has a merge queue is unknown.",
            )
        base_ref = base.stdout
        owner, _, rest = repo.partition("/")
        queue = self.session.retry(
            "read",
            [
                "api",
                "graphql",
                "-f",
                "query=query($o:String!,$r:String!,$b:String!){repository(owner:$o,name:$r){mergeQueue(branch:$b){id}}}",
                "-f",
                f"o={owner}",
                "-f",
                f"r={rest if '/' in repo else repo}",
                "-f",
                f"b={base_ref}",
                "--jq",
                '.data.repository.mergeQueue.id // ""',
            ],
        )
        if not isinstance(queue, GhOk):
            fail(
                3,
                f"NOT merging {repo}#{pr}: could not read whether {base_ref} has a",
                f"merge queue ({self.session.err_line()}); {kind} does not guess. Retry.",
            )
        if queue.stdout:
            fail(
                1,
                f"REFUSING to merge {repo}#{pr}: {base_ref} has a merge queue, so",
                f"`gh pr merge` would ENQUEUE the PR to land later on whatever head it has then, and {kind}",
                "lands the gated head now or not at all. Hand the merge to the maintainer",
                "with the record on the PR.",
            )

    def await_mergeable(self, sleep: Callable[[float], None]) -> str:
        """``await_mergeable``: GitHub's recomputed answer, true or false; ``unknown`` when the read
        failed, ``null`` when it was still computing after eight reads five seconds apart."""
        for _ in range(8):
            result = self.session.retry(
                "read", ["api", f"repos/{self.repo}/pulls/{self.num}", "--jq", ".mergeable | tostring"]
            )
            if not isinstance(result, GhOk):
                return "unknown"
            if result.stdout in ("true", "false"):
                return result.stdout
            sleep(5)
        return "null"

    # The preflight's reads while GitHub has not computed the answer yet: await_mergeable's bound.
    PREFLIGHT_READS = 8
    PREFLIGHT_PAUSE = 5
    _MERGEABILITY_JQ = '"\\(.mergeable)\\t\\(.mergeable_state // "-")\\t\\(.base.ref // "-")"'

    def conflict_preflight(self) -> None:
        """A ``--wait``'s first question (ludics-lite#729): does the PR conflict with its base? A
        conflict ends no wait in a merge -- on ocannl-staging#1259 it surfaced only at the merge
        call, after 120 minutes on CI -- so it is refused before the wait, exit 1.

        BOUNDARY (a fail-closed allowlist). One REST read of the PR, two fields: ``mergeable``
        (true / false / null) and ``mergeable_state``. GitHub computes them lazily, so ``null`` or
        ``unknown`` in EITHER field is "not computed yet": re-read, at most PREFLIGHT_READS reads
        PREFLIGHT_PAUSE s apart and never a pause past the command's own wait ceiling (the gate's
        deadline, from the same start), and never read as clean or as conflicting. Refused: exactly
        ``mergeable=false`` or ``mergeable_state=dirty``, read while neither field is still
        computing. Silent: exactly ``mergeable=true`` with any other state (``behind``,
        ``blocked``, ``unstable``, ``draft``, ``has_hooks``, ``clean``: the drift read's and the
        gate's, not this one's). Anything else -- a read that failed, a shape outside those
        words, or still computing after the last read -- is said on stderr and the wait goes on:
        this read can only refuse early, so not knowing refuses nothing, and it never says clean.
        Not read: a conflict that arises DURING the wait. The gate reads that one on a round with
        nothing to wait for (``Gate.conflicting``, ludics#1110: this read's ``unknown`` in an outage
        left a conflicting head waiting for runs GitHub never creates), ``judge`` refusing on it;
        beside running checks it is the drift read's warning after the gate and the merge call's
        own refusal, decided by the mergeable field (``await_mergeable``) as before. A merge with
        no wait reads nothing here: its gate is one read, and the call's refusal answers a conflict
        at once."""
        repo, pr, clock = self.repo, self.num, self.clock
        started = clock.now()
        budget = self.session.budget
        if budget is not None and budget.wait_from is not None:
            started = budget.wait_from
        deadline = started + self.opts.wait_for
        mergeable = state = base = ""
        reads = 0
        while reads < self.PREFLIGHT_READS:
            if reads and clock.now() + self.PREFLIGHT_PAUSE > deadline:
                break
            if reads:
                clock.sleep(self.PREFLIGHT_PAUSE)
            reads += 1
            result = self.session.retry("read", ["api", f"repos/{repo}/pulls/{pr}", "--jq", self._MERGEABILITY_JQ])
            if not isinstance(result, GhOk):
                warn(
                    f"whether {repo}#{pr} conflicts with its base is UNREAD ({self.session.err_line()}),",
                    "which is not 'no conflict'; waiting for the build signal, and the merge call re-checks it.",
                )
                return
            mergeable, state, base = tab_fields(result.stdout, 3)
            if mergeable == "null" or state == "unknown":
                continue
            if mergeable == "false" or state == "dirty":
                fail(
                    1,
                    f"REFUSING to merge {repo}#{pr} before the wait: it CONFLICTS with its base",
                    f"{shlex.quote(base)} (mergeable={mergeable}, mergeable_state={state}), so no build verdict",
                    f"can end in a merge. Merge or rebase {shlex.quote('origin/' + base)} in, resolve, push,",
                    "then run merge --wait again for the new head.",
                )
            if mergeable == "true":
                return
            warn(
                f"{repo}#{pr}'s mergeability read answered a shape this check does not know",
                f"(mergeable={shlex.quote(mergeable)}, mergeable_state={shlex.quote(state)}): not read as",
                "clean or as conflicting; waiting for the build signal, and the merge call re-checks it.",
            )
            return
        warn(
            f"{repo}#{pr}'s mergeability is NOT YET COMPUTED after {reads} read(s) within the wait",
            f"(mergeable={mergeable}, mergeable_state={state}): not read as clean or as conflicting;",
            "waiting for the build signal, and the merge call re-checks it.",
        )

    def branch_tip_gate(self, last: bool) -> None:
        """Is the head the branch's (branchtip.py, #960, whose header bounds the read)? A head that
        is not, or a branch that is gone, is refused, exit 1: no override or --allow-no-verdict goes
        over it, since each waives a verdict on the head and this says the head is the wrong one.

        Unread, an earlier read warns and goes on, as ``conflict_preflight`` does: its job is to
        refuse early, and a wait must not end on one outage. The ``last`` read, before each merge
        call, is the one that decides, so unread there is exit 3. That read is the guarantee, and it
        stops at the call: ``--match-head-commit`` binds the call to the gated head at GitHub, and
        a push landing after this read is that pin's, as far as it reaches (branchtip.py)."""
        self.require_branch_tip(read_tip(self.session, self.repo, self.num), last=last)

    def require_branch_tip(self, tip: Tip, *, last: bool) -> None:
        repo, pr = self.repo, self.num
        match tip:
            case Clear():
                return
            case Lags() | Gone():
                fail(1, f"REFUSING to merge {repo}#{pr}: {warning(tip, repo, pr)} Nothing was merged.")
            case Unread():
                if last:
                    fail(3, f"NOT merging {repo}#{pr}: {warning(tip, repo, pr)} Nothing was merged. Retry.")
                warn(warning(tip, repo, pr), "Going on; the last read before the merge call decides.")

    def absent_base_holds(self, *, resend: bool) -> bool:
        """``absent_base_holds``: is the PR's base still the one the ABSENT verdict was read against?
        An outer attempt can gate a moved base again (no wait, no waiver) and answers False once
        that passes on the SAME head. A gateway resend needs a fresh invocation if the base moved."""
        repo, pr = self.repo, self.num
        gated = self.gate.check_sha
        was = self.gate.gate_base
        read = self.session.retry("read", ["api", f"repos/{repo}/pulls/{pr}", "--jq", '.base.sha // "-"'])
        if not isinstance(read, GhOk) or read.stdout in ("", "-"):
            fail(
                3,
                f"NOT merged: {repo}#{pr}'s base could not be re-read ({self.session.err_line()}), and its ABSENT",
                "verdict holds only on the base it was read against. Re-run merge.",
            )
        base = read.stdout
        if base == was:
            return True
        if resend:
            fail(
                1,
                f"NOT merged: {repo}#{pr}'s base moved before a merge request could be resent",
                f"({was} -> {base}), and its ABSENT verdict was read against the old base. Re-run merge.",
            )
        warn(
            f"{repo}#{pr}'s base moved since its ABSENT verdict was read ({was[:8]} -> {base[:8]});",
            "gating the head again against the new base",
        )
        rc = self.gate.check(pr, 0)
        if rc != 0:
            conflict = self.gate.verdict == "conflict"
            fail(
                rc,
                f"NOT merged: {repo}#{pr}'s base moved since its ABSENT verdict",
                f"was read, and the gate read against the new base is {self.gate.verdict} (above).",
                RESOLVE_CONFLICT if conflict else GET_A_RUN if rc == 4 else "Re-run merge.",
            )
        if self.gate.check_sha != gated:
            fail(
                5,
                f"NOT merged: {repo}#{pr}'s head moved too ({gated[:8]}",
                f"-> {self.gate.check_sha[:8]}) while its base was re-gated; re-run merge to judge the new head.",
            )
        self.drift()
        return False

    def announce_override(self, waived: int) -> None:
        repo, pr, why = self.repo, self.num, self.opts.override
        cancelled = self.gate.waived_cancelled
        if cancelled:
            self.announced.append((
                f"OVERRIDE: merging {repo}#{pr} over a RED or CANCELLED build signal — {why}",
                (
                    f"OVERRIDE: merging {repo}#{pr} over {waived} red or cancelled build check(s)/run(s)",
                    f"({cancelled} cancelled), each so when the override was given (marked WAIVED above) — {why}",
                ),
            ))
            return
        self.announced.append((
            f"OVERRIDE: merging {repo}#{pr} over a RED build signal — {why}",
            (
                f"OVERRIDE: merging {repo}#{pr} over {waived} red build",
                f"check(s)/run(s), each red when the override was given (marked WAIVED above) — {why}",
            ),
        ))

    def announce(self, shared: str | None) -> None:
        """Say what the merge goes over, once, after every refusal before the call has passed."""
        for line, record in self.announced:
            cli.say(line)
            warn(*record)
        self.announced = []
        if shared:
            repo, pr, why = self.repo, self.num, self.opts.override
            cli.say(f"OVERRIDE: merging {repo}#{pr} over {shared} — {why}")
            warn(f"OVERRIDE: merging {repo}#{pr} over {shared}: the base's own failure, not the merge's — {why}")

    def judge(self) -> None:
        """The gate's verdict, and every refusal the merge makes on it."""
        repo, pr, opts, gate = self.repo, self.num, self.opts, self.gate
        # The recovery rides on this wait alone; a re-gate after it (absent_base_holds) writes nothing.
        gate.recover = self.recovery if opts.wait_for > 0 else None
        # --rerun-failed-once (#1065): the wait settles a red before the recovery may rerun it.
        gate.settle = gate.recover_red = opts.rerun_failed_once
        rc = gate.check(pr, opts.wait_for, waive=bool(opts.override))
        gate.recover = None
        gate.settle = gate.recover_red = False
        # The gate's verdict is about the moment of its last round. Nothing after it waits a quota
        # hold out: a read here during one is 3, so the merge never lands on a verdict the wait made
        # old (the polling budget, budget.py).
        if self.session.budget is not None:
            self.session.budget.wait_until = None
        # A wait can outlive the first read, and a refusal below would then name a head nobody's
        # branch stands on: the tip is said first, as the incident's old red never was (#960).
        if opts.wait_for > 0 and rc != 0:
            self.branch_tip_gate(last=False)
        waived = gate.check_waived + gate.run_waived
        recovery = self.recovery
        if recovery.superseded:
            fail(
                5,
                f"NOT merging {repo}#{pr}: the head moved ({gate.check_sha[:8]} -> {recovery.superseded[:8]})",
                "before the rerun of a job that never got a runner was sent; nothing was written. Re-run merge",
                "to judge the new head.",
            )
        if recovery.unread:
            fail(
                3,
                f"NOT merging {repo}#{pr}: {recovery.why}; nothing was written. Retry.",
            )
        # The gate's own conflict read (``Gate.conflicting``, ludics#1110), exit 1 as the
        # preflight's: no --allow-no-verdict goes over it, since the merge call would refuse.
        if gate.verdict == "conflict":
            fail(
                1,
                f"REFUSING to merge {repo}#{pr}: it CONFLICTS with its base (mergeable_state=dirty), so",
                "GitHub builds no pull_request run for this head and no build verdict can end in a merge.",
                RESOLVE_CONFLICT,
            )
        if rc == 4 and recovery.why and recovery.code == 7 and not opts.allow_no_verdict:
            self.refuse_cancelled()
        if rc == 4 and (gate.orphans or recovery.why) and not opts.allow_no_verdict:
            self.refuse_no_runner()
        match rc:
            case 1:
                if opts.override and gate.verdict == "waived":
                    self.announce_override(waived)
                elif opts.override:
                    fail(
                        1,
                        f"REFUSING to merge {repo}#{pr}: a build check or run is RED that --override did not",
                        "waive (listed above without WAIVED). The override covers only what was red at the gate's",
                        "first read, one check at a time: this red came after that read, so nobody has read it",
                        "yet, or it shares its workflow and name with another check, which nothing tells apart.",
                        "Open it; if it came later and is just as unrelated, re-run merge with an --override",
                        "whose reason covers it too (a new run records the reds it finds then).",
                    )
                else:
                    fail(
                        1,
                        f"REFUSING to merge {repo}#{pr}: {gate.check_red} build check(s) concluded failure on the",
                        "head commit (listed above).",
                        *(recovery.rerun_lines() if opts.rerun_failed_once else []),
                        *([INHERITED_RED] if gate.has_red_pr_run() else []),
                        "Fix it, or — only if that red is genuinely not about this",
                        "change — re-run with --override '<why this red is unrelated>'.",
                    )
            case 3:
                fail(
                    3,
                    f"NOT merging {repo}#{pr}: the build signal could not be READ. Nothing is known,",
                    "so this is not 'nothing is red' — retry rather than merging past it.",
                )
            case 5:
                fail(5, f"NOT merging {repo}#{pr}: the observed head was SUPERSEDED; re-run to judge the new head.")
            case 4:
                if opts.allow_no_verdict and waived > 0:
                    self.announced.append((
                        f"ALLOW-NO-VERDICT: merging {repo}#{pr} with NO verdict on the unfinished build signal"
                        " (listed above)",
                        (
                            f"ALLOW-NO-VERDICT: merging {repo}#{pr} with checks or runs still unjudged (see",
                            "above) — beside a red the override waives, so this is not 'nothing has failed'.",
                        ),
                    ))
                    self.announce_override(waived)
                elif opts.allow_no_verdict:
                    self.announced.append((
                        f"ALLOW-NO-VERDICT: merging {repo}#{pr} with NO build verdict on the head commit",
                        (
                            f"ALLOW-NO-VERDICT: merging {repo}#{pr} unread — nothing has failed, nothing has",
                            "passed either (see above).",
                        ),
                    ))
                elif waived > 0:
                    fail(
                        4,
                        f"REFUSING to merge {repo}#{pr}: --override waives what is marked WAIVED above, but",
                        f"no verdict after {opts.wait_for // 60} min on the rest (listed above) — a check still",
                        "running, or stopped after the gate's first read, is not what the override read, and no",
                        "override covers it. Wait for it (--wait holds up to",
                        f"{self.config.checks_wait // 60} min, SHIP_PR_CHECKS_WAIT).",
                    )
                else:
                    fail(
                        4,
                        f"REFUSING to merge {repo}#{pr}: no verdict after {opts.wait_for // 60} min —",
                        "re-run with --allow-no-verdict to merge unread, or wait (--wait holds up to",
                        f"{self.config.checks_wait // 60} min, SHIP_PR_CHECKS_WAIT) for a run or check named above, or",
                        f"for a fresh push's run. {GET_A_RUN}",
                    )
            case _:
                pass
        # A red --override waived is a verdict READ (ludics-lite#623: a coordinated wave's owned base
        # red), so a close-out merge may go over it and keeps every other refusal of --require-green.
        if opts.require_green and gate.verdict not in ("green", "waived"):
            fail(
                4,
                f"REFUSING to merge {repo}#{pr}: --require-green and the build signal is {gate.verdict},",
                "not green. A close-out merge needs a green verdict READ on the final head. If the head",
                "genuinely runs no build (path filters), get one onto it — dispatch the workflow on the",
                "branch (gh workflow run) — or hand the merge to the maintainer with the record; a",
                "close-out merge is never made by dropping --require-green.",
            )
        if opts.require_green and gate.check_passed == 0:
            waived = gate.verdict == "waived"
            fail(
                4,
                f"REFUSING to merge {repo}#{pr}: --require-green and every build check on the head"
                + (" beside the red --override waived" if waived else ""),
                "was skipped or neutral — " + ("no build RAN green" if waived else "green, but no build RAN")
                + ". A close-out merge needs at least one",
                "check that concluded success. If the head genuinely runs no build (job-level path",
                "filters), get one onto it (gh workflow run) or hand the merge to the maintainer with",
                "the record; a close-out merge is never made by dropping --require-green.",
            )

    def refuse_no_runner(self) -> None:
        """Exit 6: no verdict because a build job never got a runner (runners.py), and the one
        recovery is spent, failed, or -- without --wait -- not made. Names the commands."""
        repo, pr, recovery = self.repo, self.num, self.recovery
        # The recovery's own commands where it ended on one run; else each orphan's, once a run.
        commands = list(recovery.commands) or list(
            dict.fromkeys(recovery_text(orphan, repo, pr) for orphan in self.gate.orphans)
        )
        if recovery.why:
            why = recovery.why
        elif self.opts.wait_for > 0:
            why = "the wait ended on it"
        else:
            why = "merge reruns a run only under --wait"
        fail(
            6,
            f"NOT merging {repo}#{pr}: a build job never got a runner (NO RUNNER / NEVER STARTED, listed above) —",
            f"{why}. No verdict comes of it until the run is re-run. By hand: {'; '.join(commands)};",
            "then merge again (--wait). --allow-no-verdict merges without the verdict instead.",
        )

    def refuse_cancelled(self) -> None:
        """Exit 7: no verdict because a head run was cancelled with no red, and ``--wait``'s one
        rerun of it is spent, did not take, or failed (#928) -- or it is a dispatched run, which
        ``--wait`` does not rerun (#1036). Names the commands, and for a dispatch the ways past it."""
        repo, pr, recovery = self.repo, self.num, self.recovery
        if recovery.dispatched:
            fail(
                7,
                f"NOT merging {repo}#{pr}: a workflow_dispatch run of the head was cancelled before its jobs were",
                f"judged (listed above) — {recovery.why}. Two ways past it: re-push the head, so the dispatch",
                "no longer sits on it; or merge again with --override '<why this cancelled run is not about",
                "this PR>', which waives a check or run that reads cancelled at the gate's first read. For",
                f"its verdict instead, rerun it by hand: {'; '.join(recovery.commands)}; then merge again (--wait).",
            )
        fail(
            7,
            f"NOT merging {repo}#{pr}: a workflow run of the head was cancelled before its jobs were judged",
            f"(listed above) — {recovery.why}. No verdict comes of it until the run is re-run. By hand:",
            f"{'; '.join(recovery.commands)}; then merge again (--wait). A run cancelled again by its",
            "own timeout-minutes cap is a hang to read, not a runner to wait for. --allow-no-verdict",
            "merges without the verdict instead.",
        )

    # Fail-closed allowlist for the final failed `gh pr merge` answer (#1257). Read exactly
    # GhSession.err_line(), the whole first stderr line from a colour-disabled CLI. GraphQL rows
    # include the mutation path (core.py's grammar). The CLI preflight rows fill only the target
    # repository and PR number.
    # Stdout, later lines, fragments, extra text, and other answers are outside this table:
    # the write may have landed, so the PR is read back (the module's AMBIGUOUS FAILURE).
    _MERGE_REFUSALS: dict[str, Literal["base-moved", "head-moved", "recheck-mergeable"]] = {
        "GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)": "base-moved",
        "GraphQL: Head branch was modified. Review and try the merge again. (mergePullRequest)": "head-moved",
        "GraphQL: Pull Request has merge conflicts (mergePullRequest)": "recheck-mergeable",
        "X Pull request {repo}#{pr} is not mergeable: the merge commit cannot be cleanly created.": "recheck-mergeable",
        "X Pull request {repo}#{pr} is not mergeable: the base branch policy prohibits the merge.": "recheck-mergeable",
        "X Pull request {repo}#{pr} is not mergeable: the head branch is not up to date with the base branch.": "recheck-mergeable",
    }

    _BUILD_REFS_QUERY = (
        "query MergeBuildRefs($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n)"
        "{state baseRefName baseRef{name target{oid}} headRefName headRefOid headRef{target{oid}}"
        " headRepository{nameWithOwner}}}}"
    )
    _BUILD_REFS_JQ = (
        '.data.repository.pullRequest | [(.state // "-"), (.baseRefName // "-"), (.baseRef.name // "-"),'
        ' (.baseRef.target.oid // "-"), (.headRefOid // "-"),'
        ' (if .headRef == null then "-" else (.headRef.target.oid // "!") end),'
        ' (.headRefName // "-"), (.headRepository.nameWithOwner // "-")] | @tsv'
    )

    def read_refs(self) -> list[str]:
        """``_BUILD_REFS_JQ``'s eight fields, each empty when the read failed."""
        owner, _, name = self.repo.partition("/")
        result = self.session.retry("read", [
            "api", "graphql", "-f", f"query={self._BUILD_REFS_QUERY}", "-f", f"o={owner}",
            "-f", f"r={name}", "-F", f"n={self.num}", "--jq", self._BUILD_REFS_JQ,
        ])
        return tab_fields(result.stdout if isinstance(result, GhOk) else "", 8)

    def evidence_base_gate(self, *, last: bool, built: tuple[str, str] | None = None) -> None:
        """EVIDENCE BASE's look (the module's header). ``built``: the base branch and the tip a build's own
        check just read, which already refused a merged PR."""
        repo, pr, since = self.repo, self.num, self.opts.evidence_base
        if not since:
            return
        if built is None:
            refs = self.read_refs()
            state, base, base_ref, tip = refs[:4]
            if state == "MERGED":
                # The base's new commits may be this PR's own; confirm() judges the landing.
                if last:
                    raise _AlreadyMerged
                return
            read = base not in ("", "-") and base_ref == base and FULL_SHA.fullmatch(tip) is not None
            if read and last:  # this answer is newer than branch_tip_gate's
                self.require_ref_tip(refs)
        else:
            (base, tip), read = built, True
        branch = shlex.quote(base) if read else "the base branch"
        found = base_advance(self.session, repo, since, tip) if read else AdvanceUnread(
            f"its tip could not be read: {self.session.err_line() or 'no target branch in the response'}"
        )
        match found:
            case None:
                return
            case AdvanceUnread(why=why):
                unread = f"whether {branch} has commits past --evidence-base {since} is UNREAD ({why})"
                if last:
                    fail(3, f"NOT merging {repo}#{pr}: {unread}. Nothing was merged. Retry.")
                warn(f"{unread}. Going on; the last read before the merge call decides.")
            case OffBase(why=why):
                fail(
                    1,
                    f"REFUSING to merge {repo}#{pr}: --evidence-base {since} is not a commit of {branch}",
                    f"(tip {tip}): {why}. Name the commit of {branch} the evidence was measured against,",
                    "not the PR's own head.",
                )
            case Advance(count=count):
                say_advance(branch, since, tip, found)
                fail(
                    1,
                    f"REFUSING to merge {repo}#{pr}: {branch} has moved {count} commit(s) past --evidence-base",
                    f"{since}, to {tip} (listed above with their changed paths). Repeat the comparison at {tip}, then run:",
                    self.again(evidence_base=tip),
                )

    def require_ref_tip(self, refs: list[str]) -> None:
        """The branch tip's last look (``branch_tip_gate``) on ``read_refs``' own answer."""
        head, head_tip, head_ref, head_repo = refs[4:]
        observed = None if head_tip == "-" else head_tip
        self.require_branch_tip(
            classify_tip(refs[0].lower(), head, head_ref, head_repo, lambda: observed, full_shas=True), last=True,
        )

    def built_base_tip(self, build: BuildVerdict) -> str:
        """Check both live refs in one response so neither waits behind a separate read."""
        repo, pr = self.repo, self.num
        branch = shlex.quote(build.base_ref)
        refs = self.read_refs()
        state, base, base_ref, tip, head = refs[:5]
        if state == "MERGED":
            raise _AlreadyMerged
        if state == "CLOSED":
            fail(1, f"NOT merging {repo}#{pr}: the PR closed after the merge build.")
        if state != "OPEN" or base in ("", "-"):
            detail = self.session.err_line() or "no open PR and target branch in the response"
            fail(3, f"NOT merging {repo}#{pr}: the target of the merge build on {branch} at {build.base_sha}",
                 f"could not be re-read ({detail}). Re-run merge.")
        if base != build.base_ref:
            fail(1, f"NOT merging {repo}#{pr}: the PR was retargeted from {branch} at {build.base_sha}",
                 f"to {shlex.quote(base)} after its merge build. Re-run merge.")
        if base_ref != base or not FULL_SHA.fullmatch(tip):
            fail(3, f"NOT merging {repo}#{pr}: could not re-read a full commit SHA for the tip of {branch}.",
                 f"The merge-build verdict applies only to {build.base_sha}. Re-run merge.")
        self.require_ref_tip(refs)
        if head != build.head_sha:
            fail(1, f"NOT merging {repo}#{pr}: its head moved from {build.head_sha} to {head}. Re-run merge.")
        return tip

    def refuse_stale_build(self, build: BuildVerdict, tip: str, when: str) -> NoReturn:
        fail(
            1, f"NOT merging {self.repo}#{self.num}: {shlex.quote(build.base_ref)} moved {when}",
            f"({build.base_sha} -> {tip}). Re-run merge.{retained_build_logs(build.log_paths)}",
        )

    def checkpoint_gate(self, comments: list[tuple[str, str]]) -> None:
        """The review checkpoint's hold on the gated head (checkpoint.py, #1242), read before every
        attempt, ahead of the merge build's last ref check, so the read after a rebuild is the one
        the call goes on and an override's post is behind that check too. A hold refuses, exit 1,
        unless --over-checkpoint, whose reason is posted once per hold it goes over (a hold first
        read on a retry, or another than the one posted, is posted then); an unread read is 3
        (``read_comments``)."""
        repo, pr, head, why = self.repo, self.num, self.gate.check_sha, self.opts.over_checkpoint
        hold = hold_of(posts_of(comments), head)
        if hold is None:
            if why and not self.over_checkpoint_noted:
                warn(f"--over-checkpoint: the review checkpoint does not hold {repo}#{pr} at {head[:8]}; nothing is posted")
                self.over_checkpoint_noted = True
            return
        if not why:
            fail(
                1,
                f"REFUSING to merge {repo}#{pr} at {head[:8]}: the review checkpoint holds it — {hold}.",
                "The CONFIRM checkpoint is owed for this head: a wave worker ends its turn with",
                f"`CONFIRM_REQUEST {pr} {head}`, which the coordinator answers with",
                f"`fleet-worker.sh wave review <wave.json> <task> {pr} {head} --kind confirm`. Merge again once",
                "a confirm clears this head. Only to merge over the hold on purpose: --over-checkpoint '<why>',",
                "which posts the reason on the PR.",
            )
        if self.over_checkpoint_posted == hold:
            return
        body = f"Merging at head {head[:8]} over the review checkpoint (`merge --over-checkpoint`): {why}\n\nThe hold it goes over: {hold}.{MARKER}"
        cli.say(f"OVER-CHECKPOINT: merging {repo}#{pr} over its review checkpoint — {why}")
        self.post_override("--over-checkpoint", "OVER-CHECKPOINT", body)
        self.over_checkpoint_posted = hold

    def holds_preflight(self) -> None:
        """The holds only an answer on the PR releases, in ``pre_merge_reads``' order, ahead of the wait for a
        turn and the merge build (#2246, #2271), so a PR already held pays for neither. Only a repository
        with a merge-build config can make it pay. Whether THIS merge builds is known only from the drift,
        which is read inside the turn, so one that then builds nothing has made these reads twice."""
        if self.build_config is None:
            return
        self.refuse_early(lambda: merge_threads_gate(self.session, self.repo, self.num, self.config.threads_page_cap))
        self.refuse_early(self.comment_holds_preflight)

    def comment_holds_preflight(self) -> None:
        """Under --over-checkpoint the checkpoint is not judged here: no hold of it stops that merge, and
        its post belongs to the read the merge call goes on, since a build that then fails must leave no
        "Merging at head ..." on the PR. No option goes over the evidence, so that is judged."""
        comments = read_comments(self.session, self.repo, self.num)
        if not self.opts.over_checkpoint:
            self.checkpoint_gate(comments)
        self.evidence_gate(comments)

    def refuse_early(self, gate: Callable[[], None]) -> None:
        """``gate``, except that a read it could not make (exit 3) decides nothing: ``pre_merge_reads``
        makes it again, and a failure over by then must not have stopped the merge."""
        try:
            gate()
        except cli.Exit as refusal:
            if refusal.rc != 3:
                raise
            pr = f"NOT merging {self.repo}#{self.num}"
            why = refusal.message.removeprefix(f"{pr}: ").removeprefix(f"{pr} at {self.gate.check_sha[:8]}: ")
            warn(f"EARLY READ of {self.repo}#{self.num}'s holds failed, so nothing is decided on it; it is made again"
                 f" before the merge call. It said: {why}")

    def fleet_holds_preflight(self, drift: Drift) -> None:
        """The holds of the fleet's registry, before the build ``drift`` asks for (#2293). Where it selects
        neither the command nor the guard they are read once, before the call. ``merge_build`` can still leave a
        selected build out (comments only, a candidate that passed, the merge ref's jobs): it finds that out
        later, so such a merge has made these reads twice. A concluded measurement's hold refuses here: it ends only
        with its owner's PR or hand-back. A live record can end during the build, so its hold is only named.
        Read once the merge's turn is held, not in ``holds_preflight``: the merge waited for may be the owner's,
        and while this one has the turn no other that takes turns can land and release the hold."""
        if self.build_config is None:
            return
        steps, _ = select_steps(drift, self.build_config)
        if not (steps.command or steps.guard):
            return
        records = measurement.read_records(os.environ)
        self.refuse_early(lambda: self.measurement_gate(records, early=True))
        self.refuse_early(lambda: self.run_gate(records, early=True))

    def name_hold(self, held: str, over: str) -> None:
        """Say a hold the build goes on under; ``over`` is the option that goes over it, if it was given."""
        then = (f"{over} goes over it: the last read before the merge call posts the reason" if over else
                "It may end during the build, which goes on; the last read before the merge call decides")
        warn(f"HELD: {self.repo}#{self.num} at {self.gate.check_sha[:8]}, before its merge build: {held}. {then}.")

    def evidence_owed(self) -> tuple[dict[str, str], str]:
        """What THE EVIDENCE LIST (mergebuild.py) owes the gated head, and measurement.OwnRows' ``stored``. Read
        at every attempt: the head is pinned, but a retarget changes the PR's files under it."""
        repo, pr = self.repo, self.num
        listed = self.build_config.evidence if self.build_config is not None else ()
        if not listed:
            if not self.no_list_noted:
                warn(f"EVIDENCE: {repo} lists no run that changed paths owe (`evidence` lines in {CONFIG_FILE}),"
                     " so only what the PR's comments declare is checked")
            self.no_list_noted = True
            return {}, ""
        own = measurement.own_rows(self.session, repo, pr, self.gate.check_sha)
        if isinstance(own, str):
            fail(3, f"NOT merging {repo}#{pr}: {CONFIG_FILE} lists evidence that changed paths owe, and the PR's",
                 f"changed files could not be established: {own}. Re-run merge.")
        return owed_evidence(own.rows, listed), own.stored

    def evidence_gate(self, comments: list[tuple[str, str]]) -> None:
        """THE HOLD of evidence.py (#1966) on the comments checkpoint_gate had, after it: evidence the PR
        owes with no result at the gated head, or a finding nobody answered, is refused, exit 1. No
        option goes over it: the answer on the PR is what releases it."""
        repo, pr, head = self.repo, self.num, self.gate.check_sha
        owed, stored = self.evidence_owed()
        events, malformed = evidence.read(comments)
        holds = evidence.holds_of(events, owed, head)
        if not holds and not malformed:
            return
        steps: list[str] = []
        if malformed:
            steps.append("Edit each line named unreadable to one of evidence.py's four forms.")
        if any(not h.findings for h in holds):
            steps.append("Post each missing result as the first line of a comment (`pr-review.sh comment`): "
                         + "; ".join(f"`{evidence.result_line(h.name, head)}`" for h in holds if not h.findings) + ".")
        if any(h.findings for h in holds):
            steps.append(f"A finding is the reviewer's or the coordinator's to answer: a wave worker ends its turn with"
                         f" `CONFIRM_REQUEST {pr} {head}`, and a confirm that does not block answers it"
                         f" (`fleet-worker.sh wave review <wave.json> <task> {pr} {head} --kind confirm`, with --again when"
                         " this head has a confirm). A coordinator may answer with `pr-review.sh comment --coordinator`: "
                         + "; ".join(f"`{evidence.answered_line(e.name, e.run)}`" for h in holds for e in h.findings) + ".")
        if stored and any(h.name in owed and not h.findings for h in holds):
            steps.append(f"The project's list was matched against the PR's stored file list, because {stored}."
                         f" {measurement.refresh_advice(repo, pr)}, then re-run merge.")
        said = [*(f"{m.url} has an unreadable line {shlex.quote(m.line[:200])}" for m in malformed),
                *(evidence.said(h, owed, head) for h in holds)]
        fail(1, f"REFUSING to merge {repo}#{pr} at {head[:8]}: evidence it owes holds it — {'; '.join(said)}.", *steps)

    def post_override(self, flag: str, label: str, body: str) -> None:
        """Post an override's reason on the PR before the merge goes over what it overrides: posted,
        or the merge ends (a gateway's refusal 3, a rejection 1, an ambiguous answer 3)."""
        repo, pr = self.repo, self.num
        result = self.session.retry(
            "write",
            ["api", "-X", "POST", f"repos/{repo}/issues/{pr}/comments", "-f", f"body={body}", "--jq", ".html_url"],
            include=True,
        )
        match result:
            case GhOk(stdout=url):
                cli.say(f"{label}: the reason is posted: {url}")
            case GhUnanswered():
                fail(3, f"NOT merged: {flag}'s reason could not be posted on {repo}#{pr}, refused at the",
                     f"gateway ({self.session.err_line()}); nothing was posted. Retry.")
            case GhFailed():
                if api_rejection(self.session.err_line()):
                    fail(1, f"NOT merged: {flag}'s reason was REJECTED on {repo}#{pr}: {self.session.err_line()}.")
                fail(3, f"NOT merged: posting {flag}'s reason on {repo}#{pr} failed AMBIGUOUSLY",
                     f"({self.session.err_line()}); it may have landed. Read the PR before re-running merge.")
            case _:
                assert_never(result)

    def measurement_gate(self, records: list[dict[str, Any]] | measurement.NotRead, *, early: bool = False) -> None:
        """The MEASUREMENT INPUTS (measurement.py, #1695), read afresh before every attempt and resend,
        after the review checkpoint: a PR changing a protected measurement's declared inputs is
        refused, exit 1, unless --over-measurement, whose reason is posted once per set of holds it
        goes over; files that could not be established beside such a measurement are 3; a registry
        that could not be read is said, once per reason, and merges (fail open). ``early`` is
        ``fleet_holds_preflight``'s look: it posts nothing, names a hold that is live or overridden, and
        an unread registry is ``refuse_early``'s to say."""
        repo, pr, head, why = self.repo, self.num, self.gate.check_sha, self.opts.over_measurement
        outcome = measurement.gate(self.session, repo, pr, head, records)
        if not isinstance(outcome, measurement.NotRead):
            for reason in outcome.unread:
                if reason not in self.measurement_unread:
                    self.measurement_unread.add(reason)
                    warn(f"MEASUREMENT INPUTS UNREAD: {reason}")
        match outcome:
            case measurement.NotRead(why=unread):
                if early and unread:
                    fail(3, unread)
                if unread and unread not in self.measurement_unread:
                    self.measurement_unread.add(unread)
                    warn(f"MEASUREMENT INPUTS UNREAD: {unread}; {repo}#{pr} is not checked against a measurement's inputs"
                         " or an assigned correctness run")
                return
            case measurement.Unknown(why=unknown):
                fail(3, f"NOT merging {repo}#{pr} at {head[:8]}: a measurement of {repo} declares protected inputs,",
                     f"and the PR's changed files could not be established: {unknown}. Re-run merge.")
            case measurement.Clear(owned=owned):
                for rid in owned:
                    if rid not in self.measurement_owned:
                        self.measurement_owned.add(rid)
                        warn(f"{repo}#{pr} is the own PR of measurement {rid}: its declared inputs do not hold it")
                if why and not early and not self.over_measurement_noted:
                    warn(f"--over-measurement: no measurement's inputs hold {repo}#{pr} at {head[:8]}; nothing is posted")
                    self.over_measurement_noted = True
                return
            case measurement.Held(holds=holds):
                pass
            case _:
                assert_never(outcome)
        said = "; ".join(measurement.said(h) for h in holds)
        if early and (why or not any(h.record.get("state") == "concluded" for h in holds)):
            self.name_hold(f"this PR changes protected measurement inputs — {said}", "--over-measurement" if why else "")
            return
        if not why:
            ids = " ".join(f"--after-execution {shlex.quote(measurement.describe_id(h.record))}" for h in holds
                           if h.record.get("state") != "concluded")
            waits: list[str] = []
            if ids:
                waits.append(f"Recheck active measurements at conclusion (`wave deliver ... {ids}`).")
            if any(h.record.get("owner_branch") and h.record.get("settings_only") is not True for h in holds):
                waits.extend(["After a pass wait for the owner's PR to merge or close. If none opens, wait for hand-back.",
                              "Use `wave deliver ... --after-task <owner task>` for a same-wave merge, or --when-ready otherwise."])
            fail(
                1,
                f"REFUSING to merge {repo}#{pr} at {head[:8]}: this PR changes protected measurement inputs — {said}.",
                "Report this refusal to the coordinator and retry once all holds clear.", *waits,
                "Only to merge on purpose,",
                "accepting the re-measurement: --over-measurement '<why>', which posts the reason on the PR.",
            )
        key = frozenset(measurement.describe_id(h.record) for h in holds)
        if self.over_measurement_posted == key:
            return
        body = (f"Merging at head {head[:8]} over a measurement's declared inputs (`merge --over-measurement`): {why}"
                f"\n\nThe measurement this goes over, to be measured again: {measurement.unmentioned(said)}.{MARKER}")
        mention_refusal("merge", body)  # the reason was checked at parse; this is the whole body's
        cli.say(f"OVER-MEASUREMENT: merging {repo}#{pr} over a measurement's inputs — {why}")
        self.post_override("--over-measurement", "OVER-MEASUREMENT", body)
        self.over_measurement_posted = key

    def run_gate(self, records: list[dict[str, Any]] | measurement.NotRead, *, early: bool = False) -> None:
        """The ASSIGNED RUNS (assignedrun.py, #1964), from the registry read measurement_gate had, after
        it: a merge that would conflict with an assigned run's commit is refused, exit 1, unless
        --over-run, whose reason is posted once per set of runs and commits it goes over. An unread
        registry is measurement_gate's to say. ``early`` as there: every hold here is a live run's, so it
        is only named."""
        if isinstance(records, measurement.NotRead):
            return
        repo, pr, head, why = self.repo, self.num, self.gate.check_sha, self.opts.over_run
        found = assignedrun.gate(self.session, repo, pr, head, records, self.opts.checkout or os.getcwd(), os.environ)
        notes = list(found.notes)
        if why and not early and not found.holds:
            notes.append(f"--over-run: no assigned run holds {repo}#{pr} at {head[:8]}; nothing is posted")
        for note in notes:
            if note not in self.run_notes:
                self.run_notes.add(note)
                warn(f"ASSIGNED RUNS: {note}")
        if not found.holds:
            return
        said = "; ".join(assignedrun.said(h) for h in found.holds)
        if early:
            self.name_hold(f"this merge would conflict with an assigned run — {said}", "--over-run" if why else "")
            return
        if not why:
            ids = " ".join(f"--after-execution {shlex.quote(measurement.describe_id(h.record))}" for h in found.holds)
            fail(
                1,
                f"REFUSING to merge {repo}#{pr} at {head[:8]}: this merge would conflict with an assigned run — {said}.",
                "Its result would be lost to a rebase. Report this refusal to the coordinator and merge again once the run",
                f"concludes (`wave deliver ... {ids}`). Only to merge on purpose, accepting that it is run again:",
                "--over-run '<why>', which posts the reason on the PR.",
            )
        key = frozenset((measurement.describe_id(h.record), h.sha) for h in found.holds)
        if self.over_run_posted == key:
            return
        body = (f"Merging at head {head[:8]} over an assigned correctness run (`merge --over-run`): {why}"
                f"\n\nThe run this goes over, to be rebased and run again: {measurement.unmentioned(said)}.{MARKER}")
        mention_refusal("merge", body)
        cli.say(f"OVER-RUN: merging {repo}#{pr} over an assigned correctness run — {why}")
        self.post_override("--over-run", "OVER-RUN", body)
        self.over_run_posted = key

    def pre_merge_reads(
        self, build: BuildVerdict | None, lease: MergeLease | None, *, resend: bool,
    ) -> tuple[bool, str | None]:
        """Return whether the gate still holds and the new base tip if it moved after a build.

        Both callers check in this order because review state and refs can change without
        changing the gated head. Re-gating on a moved ABSENT base restarts the sequence.
        """
        self.multi.warn(self.num, again=True)
        self.series.warn(self.num, self.gate.check_sha)
        merge_threads_gate(self.session, self.repo, self.num, self.config.threads_page_cap)
        if self.opts.undeferred:
            self.refuse_merge_queue()
        if self.gate.verdict == "absent" and not self.absent_base_holds(resend=resend):
            return False, None
        comments = read_comments(self.session, self.repo, self.num)
        self.checkpoint_gate(comments)
        self.evidence_gate(comments)
        records = measurement.read_records(os.environ)
        self.measurement_gate(records)
        self.run_gate(records)
        if lease is not None:
            lease.verify()
        if build is None:
            self.branch_tip_gate(last=True)
            self.evidence_base_gate(last=True)
            return True, None
        tip = self.built_base_tip(build)
        self.evidence_base_gate(last=True, built=(build.base_ref, tip))
        return True, tip if tip != build.base_sha else None

    def check_landing_after_refusal(self, refusal: cli.Exit, *, resend: bool) -> None:
        if refusal.rc not in (1, 3, 4, 5):
            return
        # A gate can stop the retry or resend before the live refs report a concurrent merge.
        state = self._read_state()
        if isinstance(state, GhOk):
            line, _, _, armed = self._state_fields(state.stdout)
            if line.startswith("merged=true "):
                raise _AlreadyMerged(state) from None
            if line.startswith("merged=false "):
                if line == "merged=false state=closed" or armed != "true":
                    return
                if self.opts.undeferred:
                    self.disarm(line, refusal=refusal)
                warn(f"{self.repo}#{self.num} auto-merge ARMED: {gh_text(self.disable_args())} takes it back")
                return
        action = "the resend of a merge request the gateway refused" if resend else "the retry of a refused merge request"
        answer = f"it answered {state.stdout!r}" if isinstance(state, GhOk) else self.session.err_line()
        fail(
            3,
            f"UNKNOWN whether {self.repo}#{self.num} merged: a gate stopped {action},",
            f"and REST did not say whether it landed ({answer}). The gate's refusal:",
            f"{refusal.message} -- Read the PR's state before re-running merge.",
        )

    def before_resend(self, build: BuildVerdict | None, lease: MergeLease | None) -> None:
        try:
            _, tip = self.pre_merge_reads(build, lease, resend=True)
            if tip is not None:
                assert build is not None
                self.refuse_stale_build(build, tip, "before a merge request could be resent")
        except cli.Exit as refusal:
            self.check_landing_after_refusal(refusal, resend=True)
            raise

    def merge_call(self, build: BuildVerdict | None, ceiling: Ceiling | None, lease: MergeLease | None = None) -> None:
        """The attempts: every pre-call read, the bound call, and its failures told apart."""
        repo, pr, opts, gate = self.repo, self.num, self.opts, self.gate
        refusals = {line.format(repo=repo, pr=pr.lstrip("0")): route for line, route in self._MERGE_REFUSALS.items()}
        attempt = 1
        refreshes = 0
        override_base = build.base_sha if build is not None and opts.override else None
        sent_build: BuildVerdict | None = None
        write_attempted = False
        while True:
            try:
                base_holds, tip = self.pre_merge_reads(build, lease, resend=False)
                if not base_holds:
                    if attempt >= 3:
                        fail(
                            1,
                            f"NOT merged: {repo}#{pr}'s base kept moving under its ABSENT",
                            f"verdict ({attempt} gate reads). Re-run merge.",
                        )
                    attempt += 1
                    continue
                if tip is not None:
                    assert build is not None
                    if refreshes >= _MAX_BUILD_REFRESHES:
                        self.refuse_stale_build(
                            build, tip, f"after refreshing the merge build {_MAX_BUILD_REFRESHES} times (refresh limit)"
                        )
                    warn(f"{repo}#{pr}'s base moved since its merge build ({build.base_sha} -> {tip}); rebuilding")
                    build = refresh_build(
                        repo, pr, build, tip, checkout=opts.checkout, ceiling=ceiling, prior_override_base=override_base,
                        require_disjoint=refreshes > 0, slot_wait=self.slot_wait(),
                        turn=self.again() if lease is not None and lease.turn else "",
                    )
                    refreshes += 1
                    continue
                if lease is not None:
                    lease.require_current()
            except cli.Exit as refusal:
                if write_attempted:
                    self.check_landing_after_refusal(refusal, resend=False)
                raise
            self.announce(build.shared_failure if build is not None and build is not sent_build else None)
            sent_build = build
            resending = False

            def before_retry(active_build: BuildVerdict | None = build) -> None:
                nonlocal resending
                resending = True
                if opts.forwarded:
                    # Its gateway text can be a cleanup's, after the merge (AMBIGUOUS FAILURE).
                    self.read_back(f"gh pr merge failed before a resend: {self.session.err_line()}.")
                self.before_resend(active_build, lease)

            def before_dispatch(active_lease: MergeLease) -> None:
                try:
                    active_lease.require_current()
                except cli.Exit as refusal:
                    if write_attempted or resending:
                        self.check_landing_after_refusal(refusal, resend=resending)
                    raise

            dispatch_check = partial(before_dispatch, lease) if lease is not None else None
            args = ["pr", "merge", pr, "--repo", repo, "--match-head-commit", gate.check_sha, *opts.gh_args]
            if opts.forwarded:
                # Still this script's own call, so the polling budget gates it.
                result = self.session.retry_caller(
                    "write", args, listed=False, budgeted=True, before_retry=before_retry, before_dispatch=dispatch_check,
                )
            else:
                result = self.session.retry("write", args, before_retry=before_retry, before_dispatch=dispatch_check)
            write_attempted = True
            match result:
                case GhOk(stdout=out):
                    cli.emit(out)
                    return
                case GhFailed() | GhUnanswered() | GhArgsRefused() | GhOutputWithheld():
                    pass
                case _:
                    assert_never(result)
            err = self.session.err_line()
            refusal = refusals.get(err)
            if refusal == "base-moved":
                head = self.session.retry("read", ["api", f"repos/{repo}/pulls/{pr}", "--jq", '.head.sha // "-"'])
                if not isinstance(head, GhOk) or head.stdout in ("", "-"):
                    fail(
                        3,
                        f"NOT merged: {repo}#{pr}'s base moved during the call ({err}) and its head could",
                        f"not be re-read ({self.session.err_line()}); re-run merge.",
                    )
                if head.stdout == gate.check_sha:
                    if gate.verdict == "absent":
                        fail(
                            1,
                            f"NOT merged: {repo}#{pr}'s base moved during the call,",
                            "and its ABSENT verdict was recognized against the old base. Re-run merge so the gate",
                            "reads the new one.",
                        )
                    if attempt >= 3:
                        fail(
                            1,
                            f"NOT merged: {repo}#{pr}'s base moved during each of",
                            f"{attempt} merge calls; its head is still {gate.check_sha[:8]}. Re-run merge.",
                        )
                    warn(
                        f"{repo}#{pr}'s BASE moved during the merge call, not its head (still",
                        f"{gate.check_sha[:8]});",
                        "re-reading the drift and retrying" if build is None else "checking the merge-build base before retrying",
                    )
                    if build is None:
                        self.drift()
                    attempt += 1
                    continue
            if refusal in ("head-moved", "base-moved"):
                fail(
                    1,
                    f"NOT merged: {repo}#{pr}'s head is no longer {gate.check_sha[:8]}, the commit the build",
                    f"signal was read for ({err}). A push moved it; re-run merge so the gate reads the new head.",
                )
            if refusal == "recheck-mergeable":
                if attempt >= 3:
                    fail(
                        1,
                        f"merge of {repo}#{pr} keeps failing as not mergeable",
                        f"after {attempt} attempts: this is base drift, merge or rebase origin/<base> in.",
                    )
                mergeable = self.await_mergeable(self.clock.sleep)
                if mergeable == "true":
                    warn("'not mergeable' was the stale pre-recompute verdict (mergeable=true now); retrying")
                    attempt += 1
                    continue
                if mergeable == "false":
                    fail(
                        1,
                        f"{repo}#{pr} really does not merge cleanly (mergeable=false after the",
                        "recompute): merge or rebase the base branch in, push, then merge again.",
                    )
                fail(
                    3,
                    f"{repo}#{pr} failed to merge as 'not mergeable' and its mergeable field is",
                    f"{mergeable} — GitHub is still computing, or did not answer. Re-read before concluding.",
                )
            self.settle_ambiguous(err)

    # AMBIGUOUS FAILURE's reads while the PR is open and unmerged: await_mergeable's bound.
    LANDING_READS = 8
    LANDING_PAUSE = 5

    def read_back(self, said: str) -> tuple[str, str, bool]:
        """One read of the PR after a failed merge call (the module's AMBIGUOUS FAILURE), ``said``
        leading every refusal: raise ``_AlreadyMerged`` for a landing, refuse an unread answer and a
        closed PR, disarm an ``undeferred`` merge's auto-merge, else its state line, head and whether it is armed."""
        repo, pr = self.repo, self.num
        confirm = f"(api repos/{repo}/pulls/{pr} --jq .merged)"
        answer = self._read_state()
        if not isinstance(answer, GhOk):
            fail(
                3,
                f"{said} It may have LANDED, and the PR could not be read back",
                f"({self.session.err_line()}) — confirm over REST {confirm} before retrying.",
            )
        line, head, _, armed = self._state_fields(answer.stdout)
        if line.startswith("merged=true "):
            warn(
                f"{said} The PR reads back MERGED, so no further call was sent; anything it was to do",
                "after the merge (a forwarded --delete-branch) may be undone.",
            )
            raise _AlreadyMerged(answer)
        if not line.startswith("merged=false "):
            fail(3, f"{said} It may have LANDED: REST answered {answer.stdout!r} — confirm {confirm} before retrying.")
        if line == "merged=false state=closed":
            fail(1, f"{said} {repo}#{pr} is CLOSED without merging ({line}); no further call was sent.")
        if armed == "true" and self.opts.undeferred:
            self.disarm(line)
        return line, head, armed == "true"

    def settle_ambiguous(self, err: str) -> NoReturn:
        """The module's AMBIGUOUS FAILURE: raise ``_AlreadyMerged`` for a landing, else refuse with
        the state REST gives."""
        repo, pr, gated = self.repo, self.num, self.gate.check_sha
        said = f"gh pr merge failed AMBIGUOUSLY: {err}."
        line, head, armed = "", "", False
        for read in range(self.LANDING_READS):
            if read:
                self.clock.sleep(self.LANDING_PAUSE)
            line, head, armed = self.read_back(said)
        fail(
            3,
            f"{said} {repo}#{pr} is NOT merged after {self.LANDING_READS} reads with {self.LANDING_PAUSE}s pauses ({line},",
            f"head {head[:8]}{'' if head == gated else f', no longer the gated {gated[:8]}'}"
            f"{f', auto-merge ARMED: {gh_text(self.disable_args())} takes it back' if armed else ''}),",
            f"and no further call was sent. Read it once more over REST (api repos/{repo}/pulls/{pr} --jq .merged)",
            "before retrying: the request may still land.",
        )

    # The state line, then a tab and the head (ludics#823). A merged PR's REST ``.head.sha`` is the
    # head it was merged at, frozen by the merge (lukstafi/ludics#822 after its merge: head.sha
    # 3ee60da3 = the second parent of its merge commit 8119d447; the api contract pins it on its
    # merged anchor, whose head.sha must be its merge commit's second parent). Then, each after a
    # tab, the merge commit and whether auto-merge is armed (#1723).
    _STATE_JQ = (
        '"merged=\\(.merged) state=\\(.state)\\t\\(.head.sha // "-")\\t\\(.merge_commit_sha // "-")'
        '\\t\\(.auto_merge != null)"'
    )

    def _read_state(self) -> GhResult:
        return self.session.retry("read", ["api", f"repos/{self.repo}/pulls/{self.num}", "--jq", self._STATE_JQ])

    @staticmethod
    def _state_fields(answer: str) -> tuple[str, str, str, str]:
        """``_STATE_JQ``'s state line, head, merge commit and armed flag; "" for each one missing."""
        line, head, landed, armed, *_ = [*answer.split("\t"), "", "", ""]
        return line, head, landed, armed

    def confirm(self, judged_head: str, *, already_merged: bool = False, seen: GhOk | None = None) -> int:
        """The merged state over REST: ``gh pr merge`` returns 0 having only ENABLED auto-merge when
        the base defers merges, so its status is not the answer.

        And the head it merged at (ludics#823). ``gh pr merge`` on a PR it finds already merged
        makes no merge request and exits 0 (gh v2.101.0, ``pkg/cmd/pr/merge/merge.go``: ``merge()``
        returns nil when ``pr.State`` is MERGED, so ``--match-head-commit`` is never sent): a first
        call on a PR merged elsewhere, or the retry after a "not mergeable" on a PR merged
        meanwhile (a merged PR's mergeability reads ``true``, #818). So ``merged=true`` alone does
        not say the gated head landed. The merged head equal to ``judged_head`` is ``merged``,
        exit 0, whoever merged it -- a race at the judged head is normal in a wave. Another head is
        exit 1, the fact (this gate's head landed) does not hold: it HAS landed, so the message
        says not to re-merge. A merged state whose head did not read (no tab, empty, ``-``) is
        exit 3, never ``merged``. ``seen``: the read that already found the landing, judged as it
        stands, since another could fail."""
        repo, pr = self.repo, self.num
        state = seen or self._read_state()
        if not isinstance(state, GhOk):
            fail(
                3,
                "merge command returned but the state could not be confirmed",
                f"({self.session.err_line()}) — do NOT re-merge; re-read repos/{repo}/pulls/{pr} first.",
            )
        line, head, landed, _ = self._state_fields(state.stdout)
        if "merged=true" in line and landed not in ("", "-"):
            cli.say(f"{repo}#{pr} merge commit {landed}")
        cli.say(f"{repo}#{pr} {line}")
        if self.gate.unread:
            warn(self.gate.unread_note())
        if "merged=true" in line:
            if head in ("", "-"):
                fail(
                    3,
                    f"{repo}#{pr} is merged, but the head it was merged at could not be read, so whether it",
                    f"is the head the gate judged ({judged_head[:8]}) is unknown — do NOT re-merge; read",
                    f"repos/{repo}/pulls/{pr} --jq .head.sha first.",
                )
            if head != judged_head:
                fail(
                    1,
                    f"{repo}#{pr} is MERGED at an UNJUDGED head {head[:8]} (the gate judged {judged_head[:8]}):",
                    "it was merged by another call, at a head this merge never read a build signal for —",
                    "not this merge. It has landed, so do NOT re-merge; judge what landed on the base.",
                )
            # The merged head's pull_request runs the merge made moot hold runners the base's own
            # run queues for (#873): those the gate's last round released, cancelled here.
            try:
                released = [(rid, attempt) for sha, rid, attempt in self.gate.released_runs if sha == head]
                cancel_merged(self.session, repo, pr, head, released, self.gate.run_inflight_hold)
            except cli.Exit as stopped:  # GhRefusedOwn among them: the landing stands, exit 0.
                warn(f"after the merge, the cancel of {repo}#{pr}'s moot runs stopped: {stopped.message}")
            if self.build_config is not None and self.build_config.post_merge is not None:
                post_merge(repo, pr, head, landed, self.build_config.post_merge, self.opts.checkout)
            return 0
        if already_merged:
            fail(
                3, f"an earlier read found {repo}#{pr} merged but REST could not confirm the landing",
                f"({line}). Re-read the PR before attempting another merge.",
            )
        if self.opts.undeferred:
            self.disarm(line)
        fail(
            1,
            f"{repo}#{pr} is not merged ({line}) — `gh pr merge` returned having only enabled",
            "auto-merge. It will land when the base's required checks pass; do not treat it as landed.",
            f"{self.multi.deferred_note()} {self.series.deferred_note()}",
        )

    def disable_args(self) -> list[str]:
        """The gh call that takes auto-merge back, sent or advised. It names the PR and its repository:
        without them gh acts on the current branch's PR, whatever checkout the reader is in."""
        return ["pr", "merge", self.num, "--repo", self.repo, "--disable-auto"]

    def disarm(self, line: str, *, refusal: cli.Exit | None = None) -> NoReturn:
        """Take back the auto-merge of a merge that is never deferred (``Options.undeferred``). A gate that already refused owns the exit, unless the PR
        stays armed: the refusal's own advice (fix, re-run merge) is unsafe before the disable (#1925)."""
        repo, pr = self.repo, self.num
        args = self.disable_args()
        disable = self.session.retry("write", args)
        if isinstance(disable, GhOk):
            disabled = f"NOT merged, and auto-merge DISABLED again: {repo}#{pr} ({line})"
            if refusal is not None:
                warn(disabled)
                raise refusal
            fail(
                1,
                f"{disabled} — the base defers",
                f"merges to its required checks or a merge queue, and {self.opts.undeferred} is never",
                "deferred. Merge it when the base allows a direct merge, or hand it to the maintainer",
                "with the record on the PR.",
            )
        fail(
            3,
            f"NOT merged, and auto-merge could NOT be disabled ({self.session.err_line()}): {repo}#{pr}",
            f"({line}) is armed to land a LATER head ungated. Disable it by hand ({gh_text(args)})",
            "before anything else.",
            *([] if refusal is None else [f"Only then act on the gate's refusal (exit {refusal.rc}): {refusal.message}"]),
        )

    def check_checkout(self) -> None:
        """``-C <dir>`` read before anything else (ludics-lite#730): a directory inside a git checkout
        with a remote naming the PR's repository, or exit 2 (3 where git does not say) -- so a
        --wait never ends on it. Whether
        the build needs a FULL clone is the build's to say, since only a config asks for one."""
        path = self.opts.checkout
        if path is None:
            return
        root, remote = clone_of(self.repo, path)
        if root is None:
            die(
                f"merge: -C {shlex.quote(path)} is not a directory inside a git checkout; -C names a clone of",
                f"{self.repo} for the merge build. Nothing was read.",
            )
        if remote is None:
            die(
                f"merge: -C {shlex.quote(path)}: the checkout {shlex.quote(root)} has no remote naming {self.repo};",
                "-C names a clone of the PR's repository for the merge build. Nothing was read.",
            )

    def slot_wait(self) -> SlotOverride | None:
        """THE SLOT WAIT's override (mergebuild.py): --slot-wait, else SHIP_PR_MERGE_SLOT_WAIT."""
        return slot_override(self.opts.slot_wait, self.config.merge_slot_wait)

    def ceiling(self) -> Ceiling | None:
        """The wait's deadline as the gate left it (a recovery's extension included), for the merge
        build's window wait (mergebuild.py's THE WINDOW WAIT); None without --wait."""
        deadline = self.gate.deadline
        if self.opts.wait_for <= 0 or deadline is None:
            return None
        return Ceiling(self.clock, deadline)

    def read_build_config(self) -> BuildConfig | None:
        return read_config(self.session, self.repo, self.config.limits.contents_dir_cap)

    def again(self, *, evidence_base: str = "") -> str:
        """The command that runs this merge again: the words given, the PR's in full, and ``evidence_base`` in
        place of --evidence-base's commit. ``shell_quote``, not ``shlex.quote``, which keeps a newline: a
        multiline ``--body`` would break the refusal's one line."""
        words = list(self.opts.words) or [""]
        words[self.opts.pr_at] = f"{self.repo}#{self.num}"
        if evidence_base:
            at = self.opts.evidence_at
            words[at] = words[at].replace(self.opts.evidence_base, evidence_base)
        return "pr-review.sh merge " + " ".join(map(shell_quote, words))

    def build_and_call(self, judged_head: str, ceiling: Ceiling | None, turn: MergeLease | None = None) -> None:
        """The base's drift, the build it asks for and the merge call, under ``turn`` when the
        merge holds one, else under the config's own ``lease fleet`` from after the first build."""
        if self.build_config is not None:  # only a build is worth a look before the last one
            self.evidence_base_gate(last=False)
        drift = self.drift()
        self.fleet_holds_preflight(drift)
        # The would-be merge commit's build, where the repository asks for one (mergebuild.py,
        # ludics-lite#611): after the drift read it is decided on, before the merge call.
        # Under --override it may go over a failure the base alone shares (mergebuild.py's THE
        # BASE ALONE, #860), announced with the gate's override, just before the call.
        build = merge_build(
            self.session, self.repo, self.num, judged_head, drift, self.build_config,
            checkout=self.opts.checkout, ceiling=ceiling, override=self.opts.override, slot_wait=self.slot_wait(),
            clock=self.clock, turn="" if turn is None else self.again(),
        )
        if turn is None and build is not None and build.config.fleet_lease:
            lease = MergeLease(self.repo, self.num, wait=window_bound(ceiling, LEASE_WAIT))
            with lease.held(self.clock):
                self.merge_call(build, ceiling, lease)
        else:
            self.merge_call(build, ceiling, turn)

    def in_turn(self, judged_head: str, ceiling: Ceiling | None) -> None:
        """``build_and_call`` under the merge lease (the module's MERGE LEASE, TURNS)."""
        turn = MergeLease(self.repo, self.num, wait=window_bound(ceiling, _TURN_WAIT), turn=True)
        with turn.held(self.clock):
            # The wait for the turn can be long, and the merges it waited for can change the config.
            self.build_config = self.read_build_config()
            self.build_and_call(judged_head, ceiling, turn)

    def run(self) -> int:
        self.check_checkout()
        self.multi.warn(self.num)
        if self.opts.undeferred:
            self.refuse_merge_queue()
        policy = self.gate.advisory_policy()
        if policy != 0:
            return policy
        self.branch_tip_gate(last=False)
        self.evidence_base_gate(last=False)
        if self.opts.wait_for > 0:
            if self.opts.checkout is None:
                # The working directory as the build's clone (#944): -C was checked first of all.
                clone_preflight(self.session, self.repo, self.num, os.getcwd())
            self.conflict_preflight()
        self.judge()
        # An ABSENT re-gate can overwrite check_sha even when it refuses the successor.
        judged_head = self.gate.check_sha
        ceiling = self.ceiling()
        # Read here, this copy (or a turn's later one) is also what a landing runs (AFTER THE LANDING).
        config = self.build_config = self.read_build_config()
        self.holds_preflight()
        try:
            if config is not None and not config.fleet_lease and read_turns(
                self.session, self.repo, self.config.limits.contents_dir_cap
            ):
                self.in_turn(judged_head, ceiling)
            else:
                self.build_and_call(judged_head, ceiling)
        except _AlreadyMerged as landed:
            return self.confirm(judged_head, already_merged=True, seen=landed.state)
        return self.confirm(judged_head)


def run(session: GhSession, args: list[str]) -> int:
    config = load_gate_config(os.environ)
    opts = parse(args, config)
    target = pr_arg(opts.pr, session.config.repo, session)
    # A --wait is the PR's build observer from its first read on, the body's included (the polling
    # budget, budget.py).
    if session.budget is not None:
        session.budget.observe("build", opts.wait_for, target.repo, target.num)
    return Merge(session, target.repo, target.num, config, clock_from_env(os.environ), opts).run()

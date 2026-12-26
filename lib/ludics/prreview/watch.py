"""``pr-review.sh watch <pr> [watermark]``: wait for the reviewer's next round, and say what it was.

Ported from ``cmd_watch``, ``watch_loop`` and their helpers (``watch_round``, ``watch_note_past``,
``watch_quiet_line``, ``watch_act``, ``watch_round_counts``/``_trailer``/``_note``,
``watch_settle``, ``watch_preserve_unarmed_nudge``, ``watch_end``, ``watch_grace_deadline``,
``watch_post_request``, ``item_about_head``, ``tmp_sweep_stale``). The shell's comments above each
of them carry the incidents behind every rule kept here -- they are pr-review.sh as of the port's
parent commit (``git show 14f2ca7:ship-pr/scripts/pr-review.sh``); read them before changing one:

- the wait ends only on reviewer activity ABOUT the head being watched (ludics-lite#72); items
  about another commit are printed for the record on stderr and the watermark moves past them.
  Watermark / head-matching boundary (ludics#1403): a watermark-less ``watch`` still starts from
  ``0,0,0`` with no synthetic default watermark (a higher-id late item about an older head must not
  hide a lower-id item about the current head), and sparing a first watch from replaying history on
  stderr (ludics#77's residual bullet) remains separate. Stamped items (``inline``'s
  ``original_commit_id``, ``review``'s ``commit_id``, ``summary``'s ``Reviewed commit:`` footer)
  match ``head.sha`` by prefix (``item_about_head``). Unstamped reviewer issue comments
  (``commit=-``) are treated as ``NOT about head`` only through ``state.comment_about_other_head``'s
  fail-closed allowlist (``INIT_FAILURE_GIT_RE`` naming another ``Provided git ref``, or
  ``INIT_FAILURE_ENV_RE``, ref-less ``INIT_FAILURE_GIT_RE``, or ``COMMITLESS_RECEIPT_RE`` strictly
  before the head's readable arrival floor capped at this watch's first sight of that head). Any
  other unstamped comment, same-second ties, any unstamped ``inline``/``review`` item, an unread
  head, or an unread push stays actionable and ends the wait as before;
- every verdict that says "nothing is coming" polls once more first, re-reads the state, and is
  withheld (exit 3) when either did not answer -- a nudge over a round that just landed clears
  the 👍 it was about to get;
- "keep waiting" is said only while something runs: a live round or a fresh nudge extends the
  window ONCE, to a frozen deadline (handed off once from a nudge's pickup to its review). A live
  👀 at the quiet window's deadline extends it to at most ``SHIP_PR_REVIEW_GRACE`` after that
  reaction started, and later reactions cannot renew it. A plain '@codex review' first observed by
  this watch (a hand nudge carried in on the last watch's watermark; the ``comment`` helper's
  automation footer is accepted) buys one grace window, from its creation time or from the head's
  arrival when the head came after it, past the ordinary timeout and after a failed or stalled
  review too; older review results count as preceding it, and an approval newer than it settles
  the status at once (queued findings still printed). An unreadable status read keeps the last
  healthy deadline without renewing it. The outgoing watermark consumes a nudge whose grace this
  watch spent, so carrying it into another watch buys no fresh grace. It does NOT consume one the
  watch left pending, and says so on stderr: a round that ends on other actionable items holds the
  issue-comment cursor below the nudge ("nudge N remains pending; keep an observer"), and a nudge
  first seen on the final poll, or without a healthy status read, stays pending too; re-arm on the
  printed watermark and the next watch owes it its grace. Comments that arrive after the extension
  was fixed stay pending for the next watch. Ordinary replies and edits reset nothing, and a quiet
  exit reports the extended elapsed time. All of this holds under ``--no-nudge`` too, where a
  request posted by hand is the one that buys the window;
- a `failed` run (a Failed summary row, or a Completed one naming no commit, #787, or recording
  no findings either way, #1387) is re-requested by the watch itself, once per head per process,
  on a state read fresh after the round, once the write gate passes (ludics#2033), and the request
  is sent ONCE whatever its error (it may have landed);
  the row names seven digits, so on a collision an old head's failure reads as the new head's;
  so is a first initialization failure (#792), when ``state.stall_nudge_read`` also finds nothing
  standing for the head, and the watch waits out that request's grace; a failure after a request
  on the head (``-again``) is handed back at once, through the final read, with no grace. The
  failure comment is not a round (ludics#824, ``only_init_failure``): a round whose only items
  about the head are that comment, over such a first failure, prints it for the record and goes on
  to the request rather than ending on it. So does one that a final poll is first to see
  (ludics#839): ``settle`` hands its round back to the loop (``_REOPENED``), which posts the request
  and extends the window by its grace, or under ``--no-nudge`` names it. A failed run that a final
  poll is first to see goes the same way, read off the state, since a Failed row is an edit and no
  item (ludics#2033). A failure comment that a
  request has answered since (``state.failure_answered``) is spent and ends no wait, so a watch
  re-armed below it with no watermark waits for the request's round. A first failure the wait does
  end on, since other items about the head came with it, is named with its move
  (``unanswered_failure``);
- an `expected` verdict -- a 👀 round that ended without a review of the head (a push landed
  during it), or a head with no 👀 past its grace -- is answered with the watch's own
  '@codex review' (ludics-lite#570), once per head, when the verdict's re-reads stand and
  ``state.nudge_read`` finds nothing for the head, its request record included; the watch then
  waits out that request's grace for the head's round. A ``nudged`` head past its grace is
  answered the same way, held the same way, when ``state.nudge_read`` reads its request as an
  earlier head's (a supplied watermark keeps a pre-push request pending, ludics#1539); a request
  on the head draws the once-per-head remedy instead, never a second one. It is held, not given, while this watch
  has seen the head for less than ``PICKUP`` (a head may be long pushed and new to it), while a
  request on the head is younger than its grace, and for a draft or a PR that conflicts with its
  base. A request that rests on the head's age needs a push the final poll itself read, a whole
  grace old (``nudge_hold``, ludics#2034): while the push does not read, nothing is posted, and the
  window ends naming it and the move by hand (``unread_push_advice``);
- ``--no-nudge`` posts nothing and decides as the automatic nudge does (ludics#1623): the same
  holds, request record, evidence and write gate run, and the command is printed only where the
  watch would have posted. What bars a request is named with its move, never followed by advice to
  post. A hold (a head new to this watch, or a request the state does not read as pending: a quoted
  one, or one at or below the watermark) is waited out inside the window the caller set, which it
  does not extend: a verdict handed back at once would never converge, since a re-armed watch sees
  the head for the first time again. Where the window ends first, the exit says to re-arm. A first failure's advice reads its
  gate (``failure_gate``, the automatic re-request's own) on the final poll, and no state line of
  the watch advises a post (``status_line``'s ``gated``);
- a ``stalled`` round -- a 👀 or Running row up longer than a round takes -- does not end the wait
  (ludics-lite#760). When ``state.stall_nudge_read`` finds nothing standing for the head (no 👍,
  no verdict, no request since it arrived) and the write gate passes, the watch posts its one
  '@codex review' for the head (the same once-per-head record as the ``expected`` nudge) and waits
  out that request's grace for the new round, once it has seen the head for ``PICKUP`` (a push
  under an old head's hung 👀 reads stalled at once) and on a round whose poll answered. Otherwise, and always under ``--no-nudge``, it posts
  nothing and keeps waiting, bounded by the window: the reviewer posting ends it as any round does,
  a state that leaves ``stalled`` goes on by that state's rules, and a stall still standing at the
  window's end is answered as a verdict, with the move the final read names. That advice keeps
  the same holds and the write gate (``stall_remedy``): inside the pickup margin or a standing
  request's grace it says re-arm, not post, under ``--no-nudge`` too; and a 👍 on the PR, from
  whatever head, bars any nudge, since a request clears it.

Every exit that reports a state (0 or 1) prints, before its watermark (and in a round, before the
rounds trailer), a ``review threads:`` line: the open review threads written on the head and on
earlier heads, the earlier ones named (ludics-lite#587, ``threads.threads_line``). It costs at most
one GraphQL walk per exit, the one the round's approval gate already made when it made one; a
polling round still reads no threads unless it is reporting an approval.

Exit: 0 something to act on (a round, an approval, a verdict); 1 a quiet window; 3 the window, its
tail or the verdict's re-reads were not observed. The last stdout line is always the watermark.
"""

import glob
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import assert_never

from ludics.proc import windows_command_line
from ludics.prreview import knobs
from ludics.prreview.budget import pause as budget_pause
from ludics.prreview.budget import sleep_for_poll
from ludics.prreview.core import (
    GhFailed,
    GhOk,
    GhSession,
    GhUnanswered,
    Json,
    die,
    mark_of,
    pr_arg,
    warn,
)
from ludics.prreview.clock import Clock, age_of, clock_from_env, fmt_age
from ludics.prreview.drift import warn_base_drift
from ludics.prreview.branchtip import Tip, qualified, read_tip, warning
from ludics.prreview.feeds import Ctx, pr_head_read
from ludics.prreview.jqsem import JqError, idx, jstr, login_is
from ludics.prreview.mergebuild import sweep_scratch, sweep_staging
from ludics.prreview.poll import poll
from ludics.prreview.state import (
    NudgeBarred,
    NudgeClear,
    NudgeRead,
    Rounds,
    State,
    approval_gate,
    comment_about_other_head,
    failure_answered,
    gated_state,
    is_init_failure,
    nudge_read,
    pr_feed_command,
    pr_reactions_command,
    push_unread,
    review_rounds,
    stall_nudge_read,
    state_threads,
    status_line,
    status_state,
)
from ludics.prreview.threads import threads_line

_NUMBER = re.compile(r"[0-9]+")
_WATERMARK = re.compile(r"[0-9].*,[0-9].*,[0-9].*", re.DOTALL)
_REQUEST_BODY = "@codex review\n\n_\U0001f916 Addressed by an automated coding agent_"
# end()'s answer when it posted the automatic nudge: the loop goes on, watching the request.
_NUDGED = -1
# end()'s answer when its final poll read a head the nudge is held for (a new head, or a request
# younger than its grace): the loop goes on to ``held_until``.
_HELD = -2
# settle()'s answer, and so end()'s and window_end()'s, when the final poll's only news is a first
# failure: the loop goes on, taking that poll as its next round.
_REOPENED = -3
# The pickup margin (knobs.PICKUP), held from this watch's own first sight of a head.
PICKUP = knobs.PICKUP


@dataclass(frozen=True)
class WatchConfig:
    """The watch's source-time constants (validated, as the shell validated them, before anything
    is read) and its two environment knobs (read when the watch starts)."""

    grace: int
    stall: int
    stale_base: int | None
    interval: int = 90
    timeout: int = 900


def _number(env: Mapping[str, str], name: str, default: str, what: str) -> int:
    text = env.get(name, "") or default
    if not _NUMBER.fullmatch(text):
        die(f"{name} must be {what}, got '{text}'")
    return int(text)


def load_watch_config(env: Mapping[str, str]) -> WatchConfig:
    grace, stall = knobs.review_clocks(env)
    return WatchConfig(grace, stall, knobs.stale_base(env))


def with_window(cfg: WatchConfig, env: Mapping[str, str]) -> WatchConfig:
    """``${WATCH_INTERVAL:-90}`` and ``${WATCH_TIMEOUT:-900}``. The shell fed them to its
    arithmetic unchecked; a value that is not whole seconds is a usage error here."""
    return replace(
        cfg,
        interval=_number(env, "WATCH_INTERVAL", "90", "whole seconds"),
        timeout=_number(env, "WATCH_TIMEOUT", "900", "whole seconds"),
    )


def _err(text: str) -> None:
    """``echo ... >&2``: a line on stderr, after whatever stdout already holds."""
    sys.stdout.flush()
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _strip(text: str) -> str:
    """What ``$(...)`` keeps of a command's output: trailing newlines dropped."""
    return text.rstrip("\n")


def _drop_last_line(text: str) -> str:
    """``$(sed '$d' <<<"$text")``."""
    return _strip("\n".join(text.split("\n")[:-1]))


def _last_line(text: str) -> str:
    """``$(tail -n 1 <<<"$text")``."""
    return text.split("\n")[-1]


def _upto(text: str, sep: str) -> str:
    """``${text%%<sep>*}``."""
    return text.split(sep, 1)[0]


def _after(text: str, sep: str) -> str:
    """``${text#*<sep>}``: everything after the first separator, or all of it when there is none."""
    return text.split(sep, 1)[1] if sep in text else text


# The `failed` kinds whose first move is the one '@codex review' the watch posts itself: the run
# the summary marks Failed (or Completed naming no commit, #787, or with no findings recorded,
# #1387), and the initialization failures (#792). Their `-again` kinds, after a request on the
# head, are handed back.
_FIRST_FAILURES = ("run", "env", "git")


@dataclass(frozen=True)
class Refused:
    """Why a request is not posted or advised, and the move instead of one."""

    why: str
    move: str


def _cut_f12(text: str) -> str:
    """``cut -d'|' -f1-2``: a line without the delimiter prints whole."""
    parts = text.split("|")
    return text if len(parts) == 1 else "|".join(parts[:2])


def item_about_head(stamp: str, head: str) -> bool:
    """Is a rendered item about the head being watched? A prefix test, either way round; YES for
    an item with no stamp and for any item when the head could not be read."""
    if stamp in ("", "-") or not head:
        return True
    return head.startswith(stamp) or stamp.startswith(head)


# The forwarding shell's own bash, handed over by pr-review.sh under Git Bash only (py_forward).
CALLER_SHELL = "LUDICS_CALLER_SHELL"


def _live_msys_pids(env: Mapping[str, str], pids: set[str]) -> set[str] | None:
    """Which of these MSYS pids are alive, asked of the caller's own Git Bash with the shell's
    ``kill -0``: a native Windows interpreter cannot ask about an MSYS pid itself, and its
    ``os.kill(pid, 0)`` TERMINATES whatever Windows process has that number. None when there is
    no such bash or it did not answer, which sweeps nothing."""
    shell = env.get(CALLER_SHELL, "")
    if not shell:
        return None
    script = 'for p; do kill -0 "$p" 2>/dev/null && printf "%s\\n" "$p"; done; exit 0'
    try:
        done = subprocess.run(
            windows_command_line([shell, "-c", script, "_", *sorted(pids)]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return set(done.stdout.decode("ascii", "replace").split())


def tmp_sweep_stale(env: Mapping[str, str]) -> None:
    """Sweep build trees in state and the temporary families in TMPDIR for this user's dead pids.
    A name with no pid in it names no owner and is left alone.

    Under Git Bash (a native Python) the pids in those names are MSYS pids, so their liveness is
    the caller's bash's ``kill -0`` (``_live_msys_pids``), and ownership is not read: Windows
    reports no owner through ``stat`` and the scratch root is the user's own. Without that bash a
    leftover stays, the safe way round, as it is for a reused pid."""
    sweep_scratch(env)
    root = env.get("TMPDIR", "") or "/tmp"
    if root.endswith("/"):
        root = root[:-1]
    if not root or not os.path.isdir(root):
        return
    windows = os.name == "nt"
    uid = None if windows else os.geteuid()
    found: list[tuple[str, str]] = []
    for family in ("snap", "err", "gh", "probe", "test", "build"):
        prefix = f"pr-review-{family}."
        for path in sorted(glob.glob(os.path.join(glob.escape(root), prefix + "*"))):
            try:
                if not os.path.exists(path) or (uid is not None and os.stat(path).st_uid != uid):
                    continue
            except OSError:
                continue
            pid_text = os.path.basename(path)[len(prefix):].split(".", 1)[0]
            if pid_text.isdigit() and pid_text.isascii():
                found.append((path, pid_text))
    if not found:
        return
    live: set[str] | None = None
    if windows:
        live = _live_msys_pids(env, {pid for _, pid in found})
        if live is None:
            return
    for path, pid_text in found:
        if live is not None:
            if pid_text in live:
                continue
        else:
            try:
                os.kill(int(pid_text), 0)
                continue
            except (OSError, OverflowError, ValueError):
                pass
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass


@dataclass
class Polled:
    """``watch_round``'s POLLED_* globals."""

    rc: int = 0
    out: str = ""
    mark: str = ""
    head: str = ""
    on: str = ""
    on_n: int = 0
    past: str = ""
    past_n: int = 0
    # The items about the head that are the reviewer's initialization failure (ludics#824), counted
    # in on_n too: the loop hands them to the state's `failed` move instead of ending on them.
    init: str = ""
    init_n: int = 0
    # The initialization failures a request has answered since (ludics#839), not counted in on_n.
    spent: str = ""
    spent_n: int = 0


class Watch:
    def __init__(
        self,
        ctx: Ctx,
        pr: str,
        mark: str,
        cfg: WatchConfig,
        round_gap: int,
        threshold: str,
        nudge: bool = True,
    ) -> None:
        self.ctx = ctx
        self.pr = pr
        self.mark = mark
        self.watch_from = mark
        self.cfg = cfg
        self.round_gap = round_gap
        self.threshold = threshold
        self.clock: Clock = ctx.clock
        self.polled = Polled()
        self.saw = 0
        self.blind = 0
        self.past_seen = 0
        self.past_last = ""
        self.last_healthy_mark = mark
        self.state: State = State("unknown", None, "-", "")
        self.rounds_now = Rounds(None, "")
        self.rounds_before = Rounds(None, "")
        self.nudge = nudge
        # The heads (full SHAs; `State.head` is a failure's) this process posted its request on, over a
        # stall, a failure or an overdue round, and when: the in-process half of the once-per-head
        # record (the feed is the other, nudge_read), which also covers a comments feed that has not
        # caught up with the post yet.
        self.own_nudges: dict[str, int] = {}
        # When this process first read each head (round()), reset per arrival for pickup grace.
        self.first_seen: dict[str, int] = {}
        self.last_head = ""
        self.held_until = 0
        # Under --no-nudge: the last round's verdict is held, so a window ending on it says so.
        self.advice_held = False
        # The heads whose automatic nudge over a stalled round was attempted and did not go
        # through, with the failure line the window's end prints: an attempt is once per head as a
        # post is, but it buys no request grace (review of #770, round 1).
        self.stall_failed: dict[str, str] = {}
        # The state that read the final poll's round as only a first failure (_REOPENED): the loop
        # takes that round and this state as its next, and polls neither again.
        self.reopened: State | None = None
        # The state read behind the last final poll that ended nothing (settle()'s 0).
        self.settled: State = self.state
        # The first failures the loop has taken up, by the state's detail, which dates a failed run:
        # a final poll hands back only one the loop has not, so the one before that failure's own
        # verdict ends the wait.
        self.failures_taken: set[str] = set()
        # This round's branch-tip read (#960), read only where something is reported on it.
        self.tip_read: Tip | None = None

    # --- the pieces of a round -------------------------------------------------------------------

    @property
    def repo(self) -> str:
        return self.ctx.repo

    def branch_tip(self) -> Tip:
        """Once a round at most, and only when a line needs it: never a read a quiet poll pays for."""
        if self.tip_read is None:
            self.tip_read = read_tip(self.ctx.session, self.repo, self.pr)
        return self.tip_read

    def line(self, state: State) -> str:
        """The state line. An approval is qualified by the tip here, so no exit reports one bare
        (#960); an approval ends the wait, so this read is not one per poll."""
        line = status_line(state, self.repo, self.pr, gated=True)
        return qualified(state, line, self.branch_tip()) if state.tok in ("approved", "unresolved") else line

    def tip_note(self) -> None:
        """An exit's warning that the head is not the branch's, in every state: a push the PR has not
        picked up is also a head no reviewer is coming to, so the quiet exits need it most."""
        note = warning(self.branch_tip(), self.repo, self.pr)
        if note:
            _say(f"WARNING: {note}")

    def drift_note(self) -> None:
        warn_base_drift(self.ctx.session, self.repo, self.pr, self.cfg.stale_base, say=_err, err=_err)

    def round(self) -> None:
        """``watch_round``: one poll, the head read after it, and the split of its items."""
        self.tip_read = None
        snap = self.ctx.snap
        snap.arm()
        result = poll(self.ctx, self.pr, self.mark)
        p = Polled(rc=result.rc, out=_strip(result.text), mark=self.mark)
        self.polled = p
        if p.rc != 0:
            snap.drop()
            return
        if _WATERMARK.fullmatch(result.watermark):
            p.mark = result.watermark
        head = pr_head_read(self.ctx, self.pr)
        snap.put_head(self.pr, head)
        p.head = head.sha
        if head.sha and head.sha != self.last_head:
            # From each arrival: a head that comes back (A, B, A) is a new push of it, and so is
            # any head read after one that did not read (it may have moved and come back unseen).
            self.arrived(head.sha)
        elif not head.sha:
            self.last_head = ""
        try:
            reviewer_comments = {
                jstr(idx(c, "id")): c for c in self.ctx.snap.comments
                if login_is(c, self.ctx.reviewer)
            }
            failures = {
                cid for cid, c in reviewer_comments.items() if is_init_failure(c)
            }
        except JqError:
            # Unread, an item is what it always was: activity the wait ends on.
            reviewer_comments = dict[str, Json]()
            failures = set[str]()
        for entry in result.items.split():
            kind = _upto(entry, ":")
            rest = _after(entry, ":")
            ident = _upto(rest, ":")
            rest = _after(rest, ":")
            commit = _upto(rest, ":")
            rest = _after(rest, ":")
            login = _upto(rest, ":")
            state = _after(rest, ":")
            desc = f"{kind} id={ident}"
            if state != "-":
                desc += f" state={state}"
            desc += f" commit={commit} by {login}"
            about = item_about_head(commit, p.head)
            if about and kind == "summary" and commit in ("", "-"):
                comment = reviewer_comments.get(ident)
                if comment is not None:
                    try:
                        about = not comment_about_other_head(self.ctx, comment, head)
                    except JqError:
                        about = True
            spent = False
            if about and kind == "summary" and ident in failures:
                try:
                    spent = failure_answered(
                        self.ctx.snap.comments, reviewer_comments[ident], self.ctx.reviewer)
                except JqError:
                    pass
            if spent:
                p.spent_n += 1
                p.spent = p.spent or desc
            elif about:
                p.on_n += 1
                p.on = p.on or desc
                if kind == "summary" and ident in failures:
                    p.init_n += 1
                    p.init = p.init or desc
            else:
                p.past_n += 1
                p.past = p.past or desc

    def arrived(self, head: str) -> None:
        self.first_seen[head] = self.clock.now()
        self.last_head = head
        self.ctx.pushed.pop(head, None)

    def note_past(self) -> None:
        p = self.polled
        if p.past_n > 0:
            self.past_seen += p.past_n
            self.past_last = p.past
            warn(
                f"PR {self.repo}#{self.pr}: {p.past_n} item(s) NOT about head {p.head[:7]} (first:"
                f" {p.past}) — printed below for the record; the watermark advances past them and the"
                " wait continues, but a thread among them left unresolved still holds an approval back"
                " from `merge`"
            )
        if p.spent_n > 0:
            warn(
                f"PR {self.repo}#{self.pr}: {p.spent_n} item(s) are the reviewer's initialization"
                f" failure (first: {p.spent}), answered by a '@codex review' request since — printed"
                " below for the record; the wait is for that request's round"
            )
        if p.past_n > 0 or p.spent_n > 0:
            self.record()

    def first_failure(self, state: State) -> bool:
        """Is this the failure whose one request the loop posts, or names, itself: a first kind on
        a head this process has not asked on?"""
        kind = _upto(_after(state.detail, "|"), "|")
        return state.tok == "failed" and kind in _FIRST_FAILURES and not self.asked(state.head)

    def only_init_failure(self, state: State) -> bool:
        """Is everything this round saw about the head the reviewer's initialization failure, over
        a state that reads it as a FIRST failure the loop answers itself (ludics#824)? Then it is
        not a round: on ludics#821 the window opened on that state, said "`watch` posts it itself",
        and ended at its first poll on the failure comment, unposted, so only a re-armed watch
        already past the comment posted the request. Boundary, fail-closed: only items
        ``is_init_failure`` reads in the round's own comments feed, all of the round's items about
        the head, and only while the state is ``failed`` with a first kind (``run``, ``env``,
        ``git``) on a head this process has not re-requested. Anything else about the head -- a
        review, an inline finding, any other comment -- and a failure the state reads otherwise
        (``-again``, unattributed, unread) end the wait as before, the failure comment with them."""
        p = self.polled
        return p.init_n > 0 and p.init_n == p.on_n and self.first_failure(state)

    def note_init_failure(self) -> None:
        p = self.polled
        warn(
            f"PR {self.repo}#{self.pr}: {p.init_n} item(s) about head {p.head[:7]} are the"
            f" reviewer's initialization failure (first: {p.init}) — not a round: printed below for"
            " the record, the watermark advances past them, and the state's move answers them"
        )
        if p.past_n <= 0 and p.spent_n <= 0:
            self.record()

    def record(self) -> None:
        """The round's rendered items on stderr, for the record, without its trailer lines."""
        p = self.polled
        kept = [
            ln for ln in p.out.split("\n")
            if not ln.startswith("watermark: ") and not ln.startswith("items: ")
        ]
        sys.stdout.flush()
        sys.stderr.write("".join(f"{ln}\n" for ln in kept))
        sys.stderr.flush()

    def quiet_line(self, window: str) -> str:
        p = self.polled
        about = f"head {p.head[:7] or 'UNREAD'}"
        if p.rc != 0:
            about = "the head (the last poll did not answer)"
        out = f"no reviewer activity about {about}"
        if window != "-":
            out += f" in {window}s"
        if self.past_seen:
            out += (
                f"; {self.past_seen} item(s) about another commit scrolled past (last:"
                f" {self.past_last})"
            )
        return out

    def round_counts(self) -> None:
        self.rounds_now = review_rounds(self.ctx, self.pr, self.round_gap)
        self.rounds_before = review_rounds(
            self.ctx, self.pr, self.round_gap, mark_of(self.watch_from, 2), mark_of(self.watch_from, 3)
        )

    def rounds_trailer(self) -> str:
        return (
            f"watch-rounds: from={self.rounds_before.token()} to={self.rounds_now.token()}"
            f" threshold={self.threshold}"
        )

    def round_note(self) -> str:
        now, before = self.rounds_now, self.rounds_before
        if now.count is None or before.count is None:
            detail = before.detail if now.count is not None else now.detail
            return f" — round UNKNOWN ({detail}); read `rounds` before citing a round number"
        n, b = now.count, before.count
        past = ""
        if not _NUMBER.fullmatch(self.threshold):
            of = " (no threshold set)"
        else:
            t = int(self.threshold)
            of = f" of {t}"
            if n > t:
                if n > b + 1 and b + 1 <= t:
                    past = (
                        f"; from round {t + 1} on PAST the threshold: blocking-only there,"
                        f" rounds {b + 1}–{t} in full"
                    )
                else:
                    past = ", PAST the threshold: blocking-only from here"
        if n <= b:
            return f" — this window opened no round; rounds with findings: {n}{of}{past}"
        if n == b + 1:
            return f" — this window opened round {n}{of}{past}"
        return f" — this window opened rounds {b + 1}–{n}{of}{past}"

    def preserve_unarmed_nudge(self, pre_mark: str, previous: State | None, new: State) -> None:
        old_issue = mark_of(pre_mark, 2)
        next_issue = mark_of(self.mark, 2)
        if next_issue <= old_issue:
            return
        match new.tok:
            case "nudged":
                if previous is not None and previous.tok == "nudged" and previous.detail == new.detail:
                    return
            case "unknown":
                pass
            case _:
                return
        self.mark = f"{mark_of(self.mark, 1)},{old_issue},{mark_of(self.mark, 3)}"
        warn(
            "keeping the final poll's issue comments pending for the next watch; a new nudge may"
            " still need its grace"
        )

    def act(self, state: State) -> None:
        """``watch_act``: what the wait ended on, by name, and the round itself on stdout."""
        p = self.polled
        extra = ""
        original_mark = self.mark
        if p.on_n > 1:
            extra = f" (+{p.on_n - 1} more about this head)"
        if p.past_n != 0:
            extra += f" (+{p.past_n} about another commit, below)"
        if p.spent_n != 0:
            extra += f" (+{p.spent_n} initialization failure(s) already answered by a request, below)"
        if not p.head:
            extra += " (the head did not read this round, so nothing was held back for being old)"
        if state.tok == "nudged":
            pending = _upto(state.detail, "|")
            if _NUMBER.fullmatch(pending):
                pid = int(pending)
                if pid > 0 and mark_of(self.mark, 2) >= pid:
                    self.mark = f"{mark_of(self.mark, 1)},{pid - 1},{mark_of(self.mark, 3)}"
                    warn(
                        f"nudge {pending} remains pending; keep an observer after handling these"
                        " review items"
                    )
        elif state.tok == "unknown":
            self.preserve_unarmed_nudge(self.last_healthy_mark, None, state)
        if self.mark != original_mark:
            p.out = _drop_last_line(p.out) + f"\nwatermark: {self.mark}"
        _err(f"status: {self.line(state)}")
        self.drift_note()
        self.round_counts()
        warn(
            f"PR {self.repo}#{self.pr}: ending the wait on {p.on or 'reviewer activity'}{extra}"
            f"{self.round_note()}"
        )
        threads = self.threads_line()
        last = _last_line(p.out)
        if last.startswith("watermark: "):
            p.out = f"{_drop_last_line(p.out)}\n{threads}\n{self.rounds_trailer()}\n{last}"
        else:
            p.out = f"{p.out}\n{threads}\n{self.rounds_trailer()}"
        self.tip_note()
        move = self.unanswered_failure(state)
        if move:
            _say(move)
        _say(p.out)

    def unanswered_failure(self, state: State) -> str:
        """The move over a first failure standing as the wait ends on activity, or "": the loop
        answers one itself, but not one that came with other items about the head."""
        fsha, _, rest = state.detail.partition("|")
        kind = _upto(rest, "|")
        if state.tok != "failed" or kind not in _FIRST_FAILURES:
            return ""
        if state.head in self.stall_failed:
            return self.stall_failed[state.head]
        if state.head in self.own_nudges:
            return (
                f"this watch's own '@codex review' on head {fsha},"
                f" {fmt_age(self.clock.now() - self.own_nudges[state.head])} ago, does not read in the comments"
                " feed yet, so this failure may be its answer: re-arm the watch before any nudge"
            )
        if not self.nudge:
            return self.failure_advice(state.head, kind)
        what = "run" if kind == "run" else "initialization"
        return (
            f"the failed {what} on head {fsha} is not answered yet, since the wait ended with it:"
            " re-arm the watch, which posts the one '@codex review' when nothing bars it"
        )

    def threads_line(self) -> str:
        """The open review threads on the round's head and on earlier heads (ludics-lite#587), from
        the round's walk when its approval gate made one, else from one walk here."""
        return threads_line(state_threads(self.ctx, self.pr), self.polled.head)

    def finish(self) -> None:
        """The last two lines of an exit that reports a state: the thread count, then the
        watermark, under the warning of a head that is not the branch's. An exit that read nothing
        (exit 3) prints the watermark alone."""
        self.tip_note()
        _say(self.threads_line())
        _say(f"watermark: {self.mark}")

    def settle(self) -> int:
        """``watch_settle``, a final poll: 0 nothing new; 1 a round about the head arrived, and is
        reported; 3 no answer; ``_REOPENED`` a first failure and nothing else about the head, which
        the loop answers: an initialization failure's comment (``only_init_failure``, ludics#839),
        or a failure only the state shows, a Failed row being an edit and no item (ludics#2033)."""
        self.round()
        self.mark = self.polled.mark
        if self.polled.rc == 0:
            self.saw = 1
            self.blind = 0
        else:
            self.blind += 1
            return 3
        if self.polled.on_n != 0:
            state = gated_state(self.ctx, self.pr)
            if self.only_init_failure(state):
                self.reopened = state
                return _REOPENED
            self.act(state)
            return 1
        self.settled = status_state(self.ctx, self.pr)
        if self.first_failure(self.settled) and self.settled.detail not in self.failures_taken:
            self.reopened = self.settled
            return _REOPENED
        self.note_past()
        return 0

    def end(self, verdict: str, message: str, remedy: str = "", aged: bool = False) -> int:
        """``watch_end``: the final poll and state re-read before a nothing-is-coming verdict. With
        ``remedy="due"`` (the nothing-is-coming verdicts on a due head), the message gets its
        remedy, or the verdict is answered with the automatic nudge (``_NUDGED``) or held
        (``_HELD``; ``aged`` is ``nudge_hold``'s); with ``remedy="failed-run"`` (``--no-nudge``), the
        message is the final read's.
        ``_REOPENED`` is ``settle``'s."""
        before_settle = self.mark
        before_state = self.state
        rc = self.settle()
        where = f"PR {self.repo}#{self.pr}"
        if rc == 1:
            return 0
        if rc == _REOPENED:
            return rc
        if rc == 3:
            _say(
                f"the final poll before the '{verdict}' verdict on {where} did not answer"
                f" ({self.ctx.session.err_line()}), so nothing rules out a round that landed while"
                " the state was being read — the verdict is WITHHELD, and this window says nothing"
                " about the reviewer; re-arm"
            )
            _say(f"watermark: {self.mark}")
            return 3
        state = self.settled
        self.preserve_unarmed_nudge(before_settle, before_state, state)
        state = approval_gate(self.ctx, self.pr, state)
        self.state = state
        tok = state.tok
        if tok == "unknown":
            _say(
                f"the state could not be re-read after the final poll on {where}, so the"
                f" '{verdict}' verdict is WITHHELD — {state.detail}; this is NOT 'the reviewer"
                " stayed quiet', re-arm"
            )
            _say(f"watermark: {self.mark}")
            return 3
        if tok in ("approved", "unresolved") and verdict != "approved":
            _say(
                f"the '{verdict}' verdict on {where} was dropped: the 👍 landed while it was being"
                f" read — {self.line(state)}"
            )
            self.finish()
            return 0
        if tok == "nudged" and before_state.tok == "nudged" and before_state.detail != state.detail:
            _say(
                f"the '{verdict}' verdict on {where} was dropped: a newer nudge still needs its"
                " grace; re-arm"
            )
            self.finish()
            return 1
        if tok != verdict:
            _say(
                f"the '{verdict}' verdict on {where} was dropped: the state moved to '{tok}' while"
                f" it was being read — {self.line(state)}; nothing here says the reviewer is done,"
                " re-arm"
            )
            self.finish()
            return 1
        if remedy == "due":
            # Again on the final poll's own read: a head it read first, or a request it read, holds
            # the nudge as it would have held the loop's (review of #583, round 2), and so does a
            # push it read as new, or did not read (ludics#2034).
            read = nudge_read(self.ctx, self.pr)
            hold = self.nudge_hold(state, aged, read)
            if hold is not None:
                self.held_until = hold
                return _HELD
            move = self.nudge_or_remedy(state, message, read)
            if move is None:
                return _NUDGED
            if isinstance(move, int):
                self.held_until = move
                return _HELD
            message += move
        elif remedy == "stalled":
            message = self.stall_remedy()
        elif remedy == "failed-run":
            # --no-nudge on a failed run: the remedy is the FINAL read's, since a request landing
            # in the final poll turns `run` into `run-again`, whose line names the move itself.
            message = self.failure_advice(state.head, _upto(_after(state.detail, "|"), "|"))
        self.drift_note()
        if message:
            _say(message)
        _say(f"{self.quiet_line('-')}; status: {self.line(state)}")
        self.finish()
        return 0

    def stall_hold(self, read: NudgeRead) -> int | None:
        """Until when a stalled round's nudge is held rather than posted or advised (review of
        #770, round 2), as ``nudge_hold`` holds the ``expected`` one: while this watch has seen the
        head for less than ``PICKUP`` (a push under an old head's hung 👀 reads stalled at once),
        and while a request standing on the head is younger than its grace."""
        head = self.polled.head
        if not head:
            return None
        now = self.clock.now()
        hold = self.first_seen.get(head, now) + self.ctx.pickup
        return hold if hold > now else self.request_hold(read)

    def stall_nudge(self, read: NudgeRead) -> str | None:
        """The automatic '@codex review' over a stalled round (ludics-lite#760): None when it was
        posted, else why not. Posted only when ``stall_nudge_read`` finds nothing standing for the
        head and the write gate reads the PR open, on that same head. It is sent once whatever its
        error (it may have landed): a post is recorded in ``own_nudges``, a failed one in
        ``stall_failed``, and a head in either is never attempted again."""
        match read:
            case NudgeBarred(why=why):
                return why
            case NudgeClear(head=head):
                if self.asked(head):
                    return f"this watch already nudged head {head[:7]}"
                pr_state, now_head = self.write_gate()
                if pr_state != "open":
                    return f"the PR reads {pr_state or 'UNREAD'}, not open"
                if now_head != head:
                    return "the head moved while the nudge was being read"
                posted, post_err = self.post_request()
                if not posted:
                    self.stall_failed[head] = (
                        f"the automatic '@codex review' over the stalled round on head {head[:7]} did"
                        f" not go through ({post_err}): read the PR's comments before posting it by"
                        " hand, since a request that failed ambiguously may have landed"
                    )
                    return self.stall_failed[head]
                self.own_nudges[head] = self.clock.now()
                warn(
                    f"PR {self.repo}#{self.pr}: posted '@codex review' on head {head[:7]} — the round"
                    " on it STALLED, with no 👍, no verdict and no request on the head; one automatic"
                    " nudge per head (--no-nudge turns it off), watching for the round it asks for"
                )
                return None
            case _:
                assert_never(read)

    def new_head_advice(self) -> str:
        return (
            f"read the PR feed ({pr_feed_command(self.repo, self.pr)}), then push a new head"
            " (an amend suffices: git commit --amend --no-edit && git push --force-with-lease)"
            " or hand it to the maintainer"
        )

    def feed_advice(self) -> str:
        return (
            f"Read the PR feed ({pr_feed_command(self.repo, self.pr)}) and check PR reactions"
            f" ({pr_reactions_command(self.repo, self.pr)})."
            " Never re-request while a 👍 may stand"
        )

    def post_command(self) -> str:
        return f"pr-review.sh comment {self.repo}#{self.pr} '@codex review'"

    def unread_push_advice(self, state: State) -> str:
        """At the window's end: the move for a head the watch asked no review of because its push does
        not read (ludics#2034), or "" where that is not what stopped it. What bars a request is read
        as for the automatic one, so nothing barred is advised."""
        if state.tok not in ("expected", "nudged") or self.asked(self.polled.head):
            return ""
        unread = push_unread(self.ctx, self.pr)
        if not unread:
            return ""
        move = self.nudge_or_remedy(state, "", nudge_read(self.ctx, self.pr), by_hand=True)
        return (
            f"no review is requested by itself on PR {self.repo}#{self.pr} while its head's push is unread:"
            f" {unread}{move if isinstance(move, str) else f'. {self.held_advice()}'}"
        )

    def held_advice(self) -> str:
        """Inside the pickup margin or a standing request's grace: what holds the automatic nudge
        holds the advice too (review of #770, round 2)."""
        flag = "" if self.nudge else "--no-nudge: "
        return (
            f"{flag}not nudged yet — head {self.polled.head[:7]} is new to this watch, or a"
            " request on it is still inside its grace, and the round it may draw has not had"
            " its time: re-arm the watch before any nudge"
        )

    def write_refusal(self, head: str) -> Refused | None:
        """What the write gate holds against a request for ``head`` (a full SHA)."""
        pr_state, now_head = self.write_gate()
        if pr_state != "open":
            return Refused(
                f"the PR reads {pr_state or 'UNREAD'}, not open",
                "Deal with that first, then re-arm the watch",
            )
        if not head or now_head != head:
            return Refused("the head moved while the request was being read", "Re-arm the watch")
        return None

    def failure_advice(self, failed: str, kind: str) -> str:
        """``--no-nudge`` over a failure: the request to post by hand, once what may bar it has
        been read. "" for a kind whose status line names the move itself (``-again``)."""
        if kind not in _FIRST_FAILURES:
            return ""
        what = "the failed run" if kind == "run" else "the initialization failure"
        refused = self.failure_gate(failed, kind)
        said = f"--no-nudge: the watch did not re-request {what} on head {failed[:7]}"
        if refused is not None:
            return f"{said}: {refused.why}. {refused.move}"
        return f"{said}; post it yourself, once ({self.post_command()}), and re-arm the watch"

    def stall_remedy(self) -> str:
        """What a stall still standing at the window's end says to do, from the final read."""
        failed = self.stall_failed.get(self.polled.head)
        if failed is not None:
            return failed
        own = self.own_nudge()
        if own is not None:
            return (
                f"this watch's own '@codex review' on head {self.polled.head[:7]},"
                f" {fmt_age(self.clock.now() - own)} ago, drew no finished round, and a second is"
                f" never posted automatically: {self.new_head_advice()}"
            )
        flag = "" if self.nudge else "--no-nudge: "
        read = stall_nudge_read(self.ctx, self.pr)
        if self.stall_hold(read) is not None:
            return self.held_advice()
        match read:
            case NudgeBarred(why=why, asked=asked) if asked:
                return f"{flag}not nudged — {why}, so no second one: {self.new_head_advice()}"
            case NudgeBarred(why=why):
                return f"{flag}not nudged — {why}. {self.feed_advice()}"
            case NudgeClear(head=head):
                pr_state, now_head = self.write_gate()
                if pr_state != "open" or now_head != head:
                    # The automatic write's own gate, so the advice never asks for a post the
                    # watch would have refused (review of #770, round 2).
                    moved = "the head moved" if pr_state == "open" else f"the PR reads {pr_state or 'UNREAD'}"
                    return (
                        f"{flag}not nudged — {moved}, not an open PR on head {head[:7]}: deal with"
                        " that first, then re-arm the watch"
                    )
                return (
                    f"{flag}the watch did not nudge the stalled round on head {head[:7]}; nothing"
                    " stands for it (no 👍, no verdict, no request since it arrived), so post it"
                    f" once ({self.post_command()}) and re-arm the watch"
                )
            case _:
                assert_never(read)

    def own_nudge(self) -> int | None:
        """When this process nudged the head the last round read, if it did."""
        return self.own_nudges.get(self.polled.head)

    def asked(self, head: str) -> bool:
        """Has this process attempted its one request on this head (a full SHA), whichever of a stall, a failure
        or an overdue round drew it? It attempts no second, though the feed may show none: the
        attempt may have landed all the same, or not read there yet."""
        return head in self.own_nudges or head in self.stall_failed

    def nudge_or_remedy(
        self, state: State, verdict: str, read: NudgeRead, by_hand: bool = False
    ) -> str | int | None:
        """The remedy a due head's verdict prints, or None when the watch posted the nudge itself
        (on an ``expected`` head, or a ``nudged`` one whose request ``nudge_read`` reads as an
        earlier head's; an ``idle`` one has the reviewer's word), or the time to hold to when a
        request on the head is still inside its grace or the head moved under the write gate. A draft
        or a conflict comes first: no round lands that head, whatever was asked on it.
        ``--no-nudge`` goes the same way up to the post, and prints the command there; so does
        ``by_hand``, for a head whose push does not read (``unread_push_advice``).

        ``read`` must be the one ``nudge_hold`` decided the hold on: a second read here could clear
        a post whose push age and pickup margin that hold never checked, the first having failed
        (the scope decision on ludics#2034). A read that failed bars the post, and is named."""
        where = f"PR {self.repo}#{self.pr}"
        unposted = "not nudged automatically" if self.nudge else "--no-nudge: not nudged"
        failed = self.stall_failed.get(self.polled.head)
        if failed is not None:
            # This process already attempted the head's one request, over its stall.
            return f" — {failed}"
        own = self.own_nudge()
        if own is not None:
            return (
                f" — this watch's own '@codex review' on head {self.polled.head[:7]},"
                f" {fmt_age(self.clock.now() - own)} ago, drew no review, and a second is never posted"
                f" automatically: {self.new_head_advice()}"
            )
        if state.tok not in ("expected", "nudged"):
            why = f" ({read.why})" if isinstance(read, NudgeBarred) else ""
            return f" — {unposted}{why}. {self.feed_advice()}"
        if state.merge in ("dirty", "draft"):
            return (
                f" — {unposted}: a review of this head cannot land it until the"
                " status below is dealt with (a draft marked ready, a conflict merged), so take"
                " that move first"
            )
        # Every "no second one" below calls a request spent, and only that request's own age says so,
        # here where it is said: the state's age may be another request's (review of #1998).
        hold = self.request_hold(read)
        if hold is not None:
            return hold
        if state.tok == "nudged":
            # ludics#1539: a supplied watermark keeps a request above it pending even from before
            # the push (the fresher head clock, ludics#1443), so the state's `nudged` does not say
            # whose head the request was. The request record does. Only a CLEAR read -- the
            # request was an earlier head's, and nothing else stands for the head -- leaves the
            # head due, and it goes on to its one automatic nudge. A request on the head that stood
            # through its grace and drew nothing keeps the once-per-head remedy, as one below the
            # watermark does (review of #583, round 6); any other bar -- the reviewer's word on the
            # head since that request, a read that did not answer -- is named as what it is.
            if isinstance(read, NudgeBarred) and not read.asked:
                return f" — {unposted} ({read.why}). {self.feed_advice()}"
            if not isinstance(read, NudgeClear):
                return (
                    " — a '@codex review' request on this head drew no review in its grace,"
                    f" so no second one: {self.new_head_advice()}"
                )
        match read:
            case NudgeBarred(why=why, asked=asked) if asked:
                return f" — {why}, so no second one: {self.new_head_advice()}"
            case NudgeBarred(why=why):
                return f" — {unposted} ({why}). {self.feed_advice()}"
            case NudgeClear(head=head):
                pr_state, now_head = self.write_gate()
                if pr_state != "open":
                    return (
                        f" — {unposted}: the PR reads {pr_state or 'UNREAD'}, not open. Deal with"
                        " that first, then re-arm the watch"
                    )
                if now_head != head:
                    # A push since the nudge's read: that head starts its own pickup margin.
                    if now_head:
                        self.arrived(now_head)
                    return self.clock.now() + self.ctx.pickup
                if by_hand:
                    return (
                        f" — {unposted}: nothing stands for head {head[:7]}. Re-arm the watch, which reads"
                        " the push again; if it stays unread, post the request yourself, once, when the"
                        f" head has stood for {fmt_age(self.cfg.grace)} ({self.post_command()})"
                    )
                if not self.nudge:
                    return (
                        " — consider nudging with a '@codex review' comment: nothing stands for head"
                        f" {head[:7]}, so post it once ({self.post_command()}) and re-arm the watch"
                    )
                # Recorded before the post: it is sent once whatever its error (it may have landed).
                self.own_nudges[head] = self.clock.now()
                posted, post_err = self.post_request()
                if not posted:
                    return (
                        f" — the automatic '@codex review' nudge for head {head[:7]} did not go"
                        f" through ({post_err}): read the PR's comments before posting it by hand,"
                        " since a request that failed ambiguously may have landed"
                    )
                warn(
                    f"{where}: posted '@codex review' on head {head[:7]} — {verdict}, with no"
                    " review, no verdict, no 👍 and no request on it; one automatic nudge per head"
                    " (--no-nudge turns it off), watching for the round it asks for"
                )
                return None
            case _:
                assert_never(read)

    def failure_gate(self, failed: str, kind: str) -> Refused | None:
        """What bars the one request over a first failure of this kind, posted or advised. A failed
        run's state already read the reviewer's word and the requests on its head, so only the write
        gate is left to read."""
        return self.write_refusal(failed) if kind == "run" else self.init_failure_gate(failed)

    def init_failure_gate(self, failed: str) -> Refused | None:
        """Why the one request over a first initialization failure (ludics-lite#792) is not
        posted (nor advised, under ``--no-nudge``), or None to post it. The state read said no
        request on the head before the failure; the stall's read (``stall_nudge_read``) re-reads the rest -- a 👍 on the PR
        whatever head it is for, a verdict for the head, the request record across processes --
        and the write gate, as the stall nudge's does, an open non-draft PR without conflicts
        still on the head that read cleared, which must be the head that ``failed`` (review of
        #805, round 1: a push between the state read and this one is a head that has not failed)."""
        read = stall_nudge_read(self.ctx, self.pr)
        match read:
            case NudgeBarred(why=why, asked=asked) if asked:
                return Refused(
                    why, "Re-arm the watch before any nudge: that request may still draw its round")
            case NudgeBarred(why=why):
                return Refused(why, self.feed_advice())
            case NudgeClear(head=head):
                if not failed or head != failed:
                    return Refused(
                        f"the head moved to {head[:7]} since the failure was read", "Re-arm the watch")
                return self.write_refusal(head)
            case _:
                assert_never(read)

    def write_gate(self) -> tuple[str, str]:
        """The PR's state as the automatic write's last gate reads it fresh, and its head (review
        of #583, rounds 3 to 5: a PR closed, merged, made a draft or conflicted mid-watch is still
        `expected`, and a push between the nudge's read and its post would be nudged unheld). The
        state is ``open`` only for an open, non-draft PR whose mergeability is not ``dirty`` or
        ``draft``; otherwise it names what it is, "" unread."""
        result = self.ctx.session.retry(
            "read",
            [
                "api", f"repos/{self.repo}/pulls/{self.pr}", "--jq",
                '[(.state // "-"), (.head.sha // "-"), (.draft | tostring), (.mergeable_state // "-")] | @tsv',
            ],
        )
        match result:
            case GhOk(stdout=out):
                fields = (out.strip().split("\t") + ["", "", "", ""])[:4]
                state, head, draft, merge = fields
                head = "" if head in ("", "-") else head
                if head:
                    self.ctx.earliest_seen.setdefault(head, self.clock.now())
                if state == "-" or not state:
                    return "", head
                if state == "open" and draft == "true":
                    return "a draft", head
                if state == "open" and merge in ("dirty", "draft"):
                    return f"open but mergeable_state={merge}", head
                return state, head
            case GhFailed() | GhUnanswered():
                return "", ""
            case _:
                assert_never(result)

    def nudge_hold(self, state: State, aged: bool, read: NudgeRead) -> int | None:
        """Until when a due head's verdict is held rather than given, when it is: the watch would
        nudge it (``nudge_or_remedy``), or under ``--no-nudge`` advise it, but has seen the head
        for less than ``PICKUP``, or a request on the head is younger than its grace. Read before ``end`` and its final poll, from the
        round's own snapshot; ``end`` decides the nudge afresh.

        ``aged`` is a verdict that rests on how long the head has been due, and ``end`` asks with its
        final poll's state: the request then needs a push that poll read, a whole grace old. No other
        time stands in for the push, so one that does not read holds the verdict, and the window is
        not lengthened for it. Two limits (the scope decision on ludics#2034): a head that comes back
        between that read and the post may still draw one early request, and a 👀 that ended without
        a review is no verdict on age, so its request is not checked here."""
        head = self.polled.head
        if (
            state.tok not in ("expected", "nudged") or state.merge in ("dirty", "draft")
            or not head or self.asked(head)
        ):
            return None
        now = self.clock.now()
        if state.tok == "nudged":
            # ludics#1539: a `nudged` head is nudged only when its request was an earlier head's
            # (``nudge_or_remedy``), and then held as an `expected` one is; a request standing on
            # the head holds its remedy for its own grace, which the state's age is not: the state
            # reads plain requests, the record a quoted one too, which may be newer.
            if not isinstance(read, NudgeClear):
                return self.request_hold(read)
        if aged:
            if push_unread(self.ctx, self.pr):
                return now
            if state.age is not None and state.age < self.cfg.grace:
                return now + self.cfg.grace - state.age
        hold = self.first_seen.get(head, now) + self.ctx.pickup
        if hold > now:
            return hold
        return self.request_hold(read)

    def grace_deadline(self, state: State) -> int | None:
        if state.tok not in ("reviewing", "nudged") or state.age is None:
            return None
        return self.clock.now() + self.cfg.grace - state.age

    def request_hold(self, read: NudgeRead) -> int | None:
        """Until when a request standing on the head holds a nudge: the rest of its grace."""
        if not isinstance(read, NudgeBarred) or not read.asked:
            return None
        age = age_of(read.asked, self.clock.time())
        if age is not None and age < self.cfg.grace:
            return self.clock.now() + self.cfg.grace - age
        return None

    def post_request(self) -> tuple[bool, str]:
        """The watch's one write, ATTEMPTED ONCE: a failure that did land would otherwise
        be a second review run nobody asked for (review of #465, round 4). Returns whether it
        posted, and its error line, which the failure message quotes. The shell's gh_err_line
        quoted the LAST FAILED call's error: the post's when the drift read after it succeeded,
        but the drift read's own when that failed too (its command substitutions wrote the shared
        err file). That message says the re-request did not go through, so it quotes the
        re-request's error either way; the drift read's is on stderr in its own UNKNOWN line."""
        session = self.ctx.session
        saved = session.config
        session.config = replace(saved, api_attempts=1)
        try:
            result = session.retry(
                "write",
                [
                    "api", "-X", "POST", f"repos/{self.repo}/issues/{self.pr}/comments", "-f",
                    f"body={_REQUEST_BODY}", "--jq", ".html_url",
                ],
                include=True,
            )
        finally:
            session.config = saved
        return isinstance(result, GhOk), session.err_line()

    def window_end(self, start: int, extended: bool, extension_mark: str) -> int:
        """The window is over: its final poll, and the quiet exit when that finds nothing, on the state
        read behind that poll: an approval there ends the window as one does in the loop.
        ``_REOPENED`` is ``settle``'s."""
        where = f"PR {self.repo}#{self.pr}"
        timeout = self.cfg.timeout
        if self.state.tok == "stalled":
            return self.end("stalled", "", remedy="stalled")
        rc = self.settle()
        if rc == 1:
            return 0
        if rc == _REOPENED:
            return rc
        if mark_of(self.mark, 2) > mark_of(self.last_healthy_mark, 2):
            final_state = self.settled if rc == 0 else status_state(self.ctx, self.pr)
            self.preserve_unarmed_nudge(self.last_healthy_mark, self.state, final_state)
        if extension_mark and mark_of(self.mark, 2) > mark_of(extension_mark, 2):
            self.mark = f"{mark_of(self.mark, 1)},{mark_of(extension_mark, 2)},{mark_of(self.mark, 3)}"
            warn("comments after the fixed grace began remain pending; re-arm to observe any newer request")
        if self.saw == 0:
            _say(
                f"could not read {where} for the whole {timeout}s window — NOT the same as quiet;"
                " nothing was observed, so re-arm the watch rather than concluding the reviewer is"
                " silent"
            )
            _say(f"watermark: {self.mark}")
            return 3
        if self.blind > 0:
            _say(
                f"the last {self.blind} poll(s) of the {timeout}s window on {where} did not answer,"
                " so the tail of this window was NOT observed — nothing here says the reviewer"
                " stayed quiet; re-arm"
            )
            _say(f"watermark: {self.mark}")
            return 3
        # The state behind the final poll, not the last round's: an approval that lands without an item
        # (a bare 👍) is a verdict here as it is in the loop (ludics#2107).
        self.state = approval_gate(self.ctx, self.pr, self.settled)
        if self.state.tok in ("approved", "unresolved"):
            _say(self.line(self.state))
            self.finish()
            return 0
        unread = self.unread_push_advice(self.state)
        if unread:
            _say(unread)
        elif self.advice_held:
            _say(self.held_advice())
        elapsed = timeout if not extended else self.clock.now() - start
        _say(f"{self.quiet_line(str(elapsed))}; status: {self.line(self.state)}")
        self.finish()
        return 1

    # --- the loop ------------------------------------------------------------------------------------

    def run(self) -> int:
        ctx = self.ctx
        cfg = self.cfg
        pr = self.pr
        where = f"PR {self.repo}#{pr}"
        interval, timeout = cfg.interval, cfg.timeout
        start = self.clock.now()
        quiet = 0
        extension_end: int | None = None
        extension_kind = ""
        extension_mark = ""
        last_key: str | None = None
        last_pause: int | None = None
        ctx.nudge_after = mark_of(self.mark, 2)
        ctx.no_watermark = not self.watch_from
        # The review observer of this PR (the polling budget, budget.py), which may wait a quota
        # hold out within its window.
        budget = ctx.session.budget
        if budget is not None:
            budget.observer_claim("review", self.repo, pr)
            budget.wait_until = self.clock.now() + timeout
        cap = budget.review_cap if budget is not None else interval

        self.state = status_state(ctx, pr)
        was = self.state.tok
        candidate_end = self.grace_deadline(self.state)
        candidate_kind: str = was
        _err(
            f"watching {where}, every {interval}s for up to {timeout}s; from:"
            f" {self.line(self.state)}"
        )

        while True:
            reopened, self.reopened = self.reopened, None
            if reopened is None:
                self.round()
            self.mark = self.polled.mark
            if self.polled.rc == 0:
                self.saw = 1
                self.blind = 0
            else:
                self.blind += 1

            state = gated_state(ctx, pr) if reopened is None else reopened
            tok = state.tok
            # Decided on the state that read the failure: one that moves on under the fresh read below
            # (a request posted meanwhile, a 👀) leaves the comment no more of a round.
            failure_only = self.only_init_failure(state)
            if tok == "failed":
                failed = state.head
                fkind = _cut_f12(state.detail)
                if self.first_failure(state):
                    self.failures_taken.add(state.detail)
                    ctx.snap.drop()
                    state = gated_state(ctx, pr)
                    tok = state.tok
                    if state.head != failed or _cut_f12(state.detail) != fkind:
                        what = "run" if _after(fkind, "|") == "run" else "initialization"
                        warn(
                            f"{where}: not re-requesting the failed {what} on {_upto(fkind, '|')} — a"
                            f" fresh read says: {self.line(state)}"
                        )
            self.state = state
            self.advice_held = False
            if tok != "unknown":
                if not (was == "reviewing" and tok != "reviewing" and tok != "nudged" and quiet == 0):
                    candidate_end = self.grace_deadline(state)
                    candidate_kind = tok
                self.last_healthy_mark = self.mark
            own = self.own_nudge()
            if own is not None and (candidate_end is None or candidate_end < own + cfg.grace):
                # The automatic nudge's grace, while the feed has not caught up with it: a state
                # with no deadline (`expected`), or one still reading the request the nudge was
                # posted over (an earlier head's, ludics#1539), whose grace had already run out.
                candidate_end = own + cfg.grace
                candidate_kind = "nudged"

            if self.polled.on_n > 0 and not failure_only:
                self.act(state)
                return 0
            if self.polled.on_n > 0:
                # Only the failure: the state's move below answers it.
                self.note_init_failure()
            self.note_past()
            warn(f"{where}: {self.line(state)}")

            match tok:
                case "unknown":
                    warn(f"state unreadable this round on {where}; holding '{was}'")
                case "approved" | "unresolved":
                    _say(self.line(state))
                    self.finish()
                    return 0
                case "stalled":
                    # Not a verdict yet (ludics-lite#760): nudge once when nothing stands for the
                    # head, else keep waiting; the window's end answers a stall still standing. A
                    # round whose poll did not answer posts nothing: it may have missed a round.
                    # Nor does a head this watch has seen for less than PICKUP: a 👀 is a level, so
                    # a push under an old head's hung 👀 reads STALLED at once, before the
                    # reviewer's own review of the push has had time to start (#770's own head
                    # 1af99c3, 81 minutes "stalled" on the 👀 its predecessor's round left up).
                    # Held, the window stays open to the hold, as for the expected nudge.
                    if self.nudge and own is None and self.polled.rc == 0 and self.polled.head:
                        read = stall_nudge_read(ctx, pr)
                        hold = self.stall_hold(read)
                        if hold is not None:
                            if candidate_end is None or candidate_end < hold:
                                candidate_end = hold
                                candidate_kind = "nudged"
                            if extension_end is not None and extension_end < hold:
                                extension_end = hold
                                extension_kind = "nudged"
                        elif self.stall_nudge(read) is None:
                            candidate_end = self.clock.now() + cfg.grace
                            candidate_kind = "nudged"
                            if extension_end is not None:
                                extension_end = candidate_end
                                extension_kind = "nudged"
                            was = "nudged"
                            quiet = 0
                case "failed":
                    detail = state.detail
                    failed = state.head
                    fsha = failed[:7]
                    fkind = _upto(_after(detail, "|"), "|")
                    first = fkind in _FIRST_FAILURES
                    if first and failed in self.stall_failed:
                        rc = self.end(tok, self.stall_failed[failed])
                        if rc == _REOPENED:
                            continue
                        return rc
                    if first and not self.asked(failed) and not self.nudge:
                        rc = self.end(tok, "", remedy="failed-run")
                        if rc == _REOPENED:
                            continue
                        return rc
                    if first and not self.asked(failed):
                        refused = self.failure_gate(failed, fkind)
                        if refused is not None:
                            over = "failed run" if fkind == "run" else "initialization failure"
                            rc = self.end(
                                tok,
                                f"the watch did not post the '@codex review' over the {over} on head"
                                f" {fsha}: {refused.why}. {refused.move}",
                            )
                            if rc == _REOPENED:
                                continue
                            return rc
                        posted, post_err = self.post_request()
                        if posted:
                            self.own_nudges[failed] = self.clock.now()
                            candidate_end = self.own_nudges[failed] + cfg.grace
                            candidate_kind = "nudged"
                            if extension_end is not None:
                                extension_end = candidate_end
                                extension_kind = "nudged"
                            what = "run" if fkind == "run" else "initialization"
                            warn(
                                f"{where}: re-requested the review with '@codex review' — the"
                                f" {what} on head {fsha} failed with no review and no 👍 of its own to clear;"
                                " watching for the new round"
                            )
                        else:
                            self.drift_note()
                            _say(
                                f"the '@codex review' re-request for the failed"
                                f" {'run' if fkind == 'run' else 'initialization'} on head {fsha}"
                                f" did not go through ({post_err}) — read the PR's"
                                " comments before posting it by hand, since a request that failed"
                                " ambiguously may have landed"
                            )
                            _say(f"status: {self.line(state)}")
                            self.finish()
                            return 0
                        was = tok
                        quiet = 0
                    elif first:
                        candidate_end = self.own_nudges[failed] + cfg.grace
                        candidate_kind = "nudged"
                        was = tok
                        quiet = 0
                    else:
                        rc = self.end(tok, "")
                        if rc == _REOPENED:
                            continue
                        return rc
                case "reviewing" | "expected" | "idle" | "nudged":
                    verdict = ""
                    aged = False
                    if was == "reviewing" and tok != "reviewing" and tok != "nudged":
                        quiet += 1
                        if quiet >= 2:
                            verdict = (
                                f"the 👀 round on {where} ended without a review of the head commit"
                            )
                    else:
                        quiet = 0
                        was = tok
                    if (
                        not verdict
                        and tok in ("expected", "nudged")
                        and not (was == "reviewing" and quiet == 1)
                    ):
                        # A head this watch nudged is due from its own request, whatever the feed
                        # says yet.
                        due = state.age
                        if own is not None:
                            due = min(due, self.clock.now() - own) if due is not None else self.clock.now() - own
                        if due is not None and due >= cfg.grace:
                            aged = True
                            verdict = (
                                f"no review materialized on {where} in the {fmt_age(due)} since it"
                                " became due"
                            )
                    hold = self.nudge_hold(state, aged, nudge_read(ctx, pr)) if verdict else None
                    if verdict and hold is None:
                        rc = self.end(tok, verdict, remedy="due", aged=aged)
                        if rc == _REOPENED:
                            continue
                        if rc == _HELD:
                            hold = self.held_until
                        elif rc != _NUDGED:
                            return rc
                        else:
                            # The request's grace is the next window; it replaces a deadline already
                            # fixed, once per head, since the request is a new one.
                            candidate_end = self.clock.now() + cfg.grace
                            candidate_kind = "nudged"
                            if extension_end is not None:
                                extension_end = candidate_end
                                extension_kind = "nudged"
                            was = "nudged"
                            quiet = 0
                    self.advice_held = hold is not None and not self.nudge
                    if hold is not None and self.nudge:
                        # Held: the window stays open to the hold, as it does for a fresh nudge, an
                        # extension already running included (each hold is bounded: the pickup
                        # margin from a head's first sight, a request's grace from its post).
                        if candidate_end is None or candidate_end < hold:
                            candidate_end = hold
                            candidate_kind = "nudged"
                        if extension_end is not None and extension_end < hold:
                            extension_end = hold
                            extension_kind = "nudged"
                case _:
                    assert_never(tok)

            # The budget's pause: back to the interval after a round whose state moved, doubling
            # toward the review cap while it does not. Moved is the token, the head or the state's
            # detail -- never its age, which moves on every read (ludics-lite#551: a new head inside
            # one token was read at the doubled pause).
            key = "\t".join((tok, self.polled.head, state.detail))
            pause = budget_pause(interval, cap, last_pause, key != last_key)
            last_key = key
            last_pause = pause
            # A pause the budget GREW past the window's end is cut to it, so the budget never ends
            # a window earlier than the fixed interval would have: its last read is at the window's
            # end, not up to a whole cap before it. A pause still at the interval keeps the
            # fixed-interval rule.
            now = self.clock.now()
            remaining = timeout - (now - start)
            if pause > interval and 0 < remaining < pause:
                pause = remaining
            if now - start + pause > timeout:
                if candidate_end is not None and extension_end is None and candidate_end > now:
                    extension_end = candidate_end
                    extension_kind = candidate_kind
                    extension_mark = self.mark
                    warn(
                        "extending watch for the live review or fresh nudge, at most"
                        f" {candidate_end - now}s beyond this poll"
                    )
                if candidate_end is None or extension_end is None:
                    remaining = 0
                else:
                    if extension_kind == "nudged" and candidate_kind == "reviewing":
                        extension_end = candidate_end
                        extension_kind = "reviewing"
                        warn("review started after the nudge; handing off to its fixed live-review deadline")
                    remaining = extension_end - self.clock.now()
                if remaining <= 0:
                    rc = self.window_end(start, extension_end is not None, extension_mark)
                    if rc == _REOPENED:
                        continue
                    return rc
                if pause > remaining:
                    pause = remaining
            sleep_for_poll(self.clock, pause, backed_off=last_pause > interval,
                           subject=f"watching {shlex.quote(f'{self.repo}#{pr}')}",
                           reason="the review is in flight" if tok == "reviewing" else "review state is unchanged")


def run(session: GhSession, args: list[str], env: Mapping[str, str] | None = None) -> int:
    e = dict(os.environ) if env is None else env
    cfg = load_watch_config(e)
    tmp_sweep_stale(e)
    if not args or not args[0]:
        # The shell's `${1:?usage: ...}`: bash's own message, and its exit status 1.
        sys.stdout.flush()
        sys.stderr.write("pr-review.sh: 1: usage: watch <pr> [watermark] [--no-nudge]\n")
        return 1
    nudge = "--no-nudge" not in args[1:]
    rest = [a for a in args[1:] if a != "--no-nudge"]
    # A misspelt opt-out must not leave the writes on: anything but one watermark is refused.
    for a in rest:
        if a.startswith("-"):
            die(f"watch: unknown option '{a}' (usage: watch <pr> [watermark] [--no-nudge])")
    if len(rest) > 1:
        die(f"watch: one watermark at most, got {len(rest)} arguments after the PR")
    mark = rest[0] if rest else ""
    target = pr_arg(args[0], session.config.repo, session)
    sweep_staging(e)
    cfg = with_window(cfg, e)
    threshold = "off" if session.config.round_threshold is None else str(session.config.round_threshold)
    ctx = Ctx(session, target.repo, session.config.reviewer, clock_from_env(e), cfg.stall,
              pickup=knobs.pickup(cfg.grace))
    return Watch(ctx, target.num, mark, cfg, session.config.round_gap, threshold, nudge).run()

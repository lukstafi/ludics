"""THE STATEMENT: what the cc integration loop publishes about itself in its repository (ludics#1705).

A project's merge plan can owe a run the wave's integration loop also makes (ahrefs/ocannl#2766: a
CROSS-CUTTING change's full cc suite). To leave that run to the loop, the plan must be able to see,
from the repository alone, that a full-loop run of a backend is live for its base branch and which
tip it last judged. The registry knows; a project's tool reads the repository. So ``wave loop``
(waveloop.py) publishes this statement, and this header is the one place that says what it is.

WHERE. One ref per backend and base branch in the loop's repository (the wave file's
``repository``): ``refs/integration-loop/<backend>/<branch>``, e.g. ``refs/integration-loop/cc/master``.
As a project's owed-run records are, it names a commit whose ONLY parent is the judged tip (else
the last tip started, else the tip read at the write) and whose tree is that parent's tree: it moves
no branch, runs no CI and carries no code. Anyone who can read the repository reads it with git
alone -- ``git ls-remote <url> refs/integration-loop/<backend>/<branch>``, ``git fetch <url> <ref>``,
``git cat-file commit FETCH_HEAD`` -- anonymously on a public repository. It is written through
GitHub's REST API with the coordinator's ``gh`` (``git/commits`` read for the parent's tree,
``git/commits`` created, ``git/refs`` updated with force or created), so no local clone is touched.

THE FORMAT. The commit message's lines beginning ``integration-loop: v1 `` are the statement, one
fact each, ``<kind>`` then ``key=value`` words (no value holds a space, except ``cmd``, the rest of
its line); the subject line and anything else are for people and are not read:

  integration-loop: v1 loop repository=<owner/repo> branch=<branch> backend=<backend> wave=<wave> loop=<name> coverage=full cmd=<the loop's command, shell-quoted>
  integration-loop: v1 state live written=<UTC> valid-until=<UTC>
  integration-loop: v1 state stopped written=<UTC> why=<stop-file|red|cancelled|refused|unknown|release>
  integration-loop: v1 judged sha=<40 hex> verdict=<pass|fail|timeout> at=<UTC> record=<request id> box=<box>
  integration-loop: v1 started sha=<40 hex> at=<UTC> record=<request id> box=<box>
  integration-loop: v1 green sha=<40 hex> record=<request id>

``loop`` and ``state`` stand once each; ``judged`` once the loop's runs have judged a tip, ``started``
once one started, ``green`` only beside a red ``judged`` whose span the driver reported: the
nearest commit below it on its first-parent chain that a pass judged (THE RED SPAN). Times are UTC, ``YYYY-MM-DDTHH:MM:SSZ``.
``judged``'s ``at`` is its record's conclusion and ``started``'s the record's move to ``running``,
both read off the registry, so a retried write never moves them; ``written`` and ``valid-until``
are the driver's clock at the write.

WHO WRITES, AND FROM WHAT. Only ``wave loop`` of a loop entry naming ``backend`` (wave.py; it needs
``integration: true``), under the loop's flock, so one writer per loop. Each start passes
``--pin-backend <backend>`` to ``execution tip-run``, whose far side starts the run only when its
command pins that backend by the project's ``.github/fleet-leg`` (tiprun.py, THE PINNED CC LOOP).
``judged`` is taken only from the loop's own ``<wave>-<name>-<n>`` records concluded ``pass``,
``fail`` or ``timeout`` that carry ``"integration": true`` -- the cc loop's coverage mark: its start
sets it and ``wave loop --rerun`` drops it (registry.py, THE LOOP'S COVERAGE) -- whose request names
the wave and the repository, and whose running evidence begins with the words tip-run writes for the
loop's command as the entry names it now, at the run's box and commit, at the tip of the entry's
branch (tiprun.py's ``ran_head``: fixed words at a fixed position, so no argv word can stand in for
the branch), and ends with its pin of the entry's backend checked (``pin_checked``); ``started``
from those records too. The driver itself holds the same line: such a run alone makes a tip judged
at THE RECOVERY, and a recovered run outside it is waited on without renewing anything and its pass
judges nothing, so the tip runs again as the entry stands. So a run
from before the entry named the backend, of a command or branch the entry has since changed, or of
another wave whose ids collide with this loop's, is neither: the statement never credits a run with
a command, branch, pin or repository it did not have. A rerun is another code path with other ids
and never writes the statement; nor does a ``not-launched`` or ``cancelled`` record, which judged
nothing. It writes ``live`` only where the loop covers the tip: after each start, after each
conclusion, and as a heartbeat (THE BOUND); ``stopped``: before each terminal line (a stop file, a
red, a cancel, a refusal, an unknown outcome) and at ``wave loop --release``. A stop or a red that
finds no facts of its own keeps the ref's: with the registry unread, a stop by a driver that has
published nothing withdraws the ref's statement as it stands (its producer, command and events,
relabelled to nothing), and a red judgment keeps the ``green`` an earlier driver reported for it.
A read of the ref that fails where its facts are needed leaves the ref as it is, never overwritten
with less; and a ``live`` write never stands on cached facts: with the registry unread it is not
made.

THE BOUND (the writer's promise, and what a reader accepts as live). The driver renews ``live``
only while it covers the tip: waiting on a run it started (or recovered), or idle at the tip it just
read and its last run judged. Then it writes again once HEARTBEAT seconds have passed since its last
write, and it cuts its idle poll and each ``tip-run --wait``'s ``--within`` to that deadline
(rounded up to whole seconds), so the gap between writes is HEARTBEAT plus one call's overhead (a
``--wait``'s ssh and registry reads, a tip read) and under a second of rounding, across a run of 80
minutes or more. It writes nothing at a restart
before a start or an idle tip, nor while its starts are refused or the tip is unread: coverage is
never renewed while no box runs the suite, and an expired statement stays expired. Each ``live`` carries ``valid-until`` = written + 3 x HEARTBEAT + the loop's poll. A
reader takes the loop as LIVE only when all hold, a fail-closed allowlist: the ref is there and
fetched; every ``integration-loop: v1`` line parses, with one ``loop`` and one ``state``; the
``loop`` line's repository, branch and backend are the reader's own; ``state live``; ``written`` is
not ahead of the reader's clock by more than its skew allowance; the reader's clock is before
``valid-until``; and the commit's only parent is ``judged``'s sha when a ``judged`` stands.
Anything else is no live loop, the rule without a loop. A project may hold a tighter bound of its
own on ``written``. ``parse`` and ``live`` below are this reader, for the tests and as a reference.

THE BOUNDARY. The statement says a driver held the loop and wrote by ``written``, which tip its last
full-loop run judged, with which verdict and when; it says the far side checked that each start's
command pins the backend. It does not say the driver is alive now, only that it promised to write
again before ``valid-until``: a driver killed outright (no stop written) is read as live until then,
at most 3 x HEARTBEAT + poll. Nor does it say that the command covers what the project needs:
``cmd`` is printed so the project checks that by its own rule. A failed write never changes the
loop's course (a ``NOTE`` in its log, retried no sooner than one poll later, so a refusal never
turns into a busy retry), nor holds it: its registry read is bounded (waveloop.py's STATEMENT_READ)
and each GitHub call by FLEET_GH_TIMEOUT: a reader then finds the statement
expiring, which is the rule without a loop. Two drivers of one backend and branch in one
repository at once (two waves) overwrite each other's statement; one wave runs one cc loop. A
failover to the loop's standby changes only the ``box`` words: home and standby write the same ref.

THE RED SPAN. On a red (``fail``, ``timeout``), fresh or recorded at THE RECOVERY, the driver lists
in its log, on ``SPAN <id>:`` lines before the ``LOOP RED`` line (never ``RED`` first: ``wave
heartbeat`` wakes on ``LOOP <name> RED``), the commits on the red tip's first-parent chain from just
above the last green through the red tip, oldest first: the merges that landed since the last
green, whatever their parent count. The last green is the nearest commit strictly below the red on
that chain that a pass among the base gate's own candidates judged (gate.py's ``loop_records``,
``execution integration-records --verdict pass``'s rows), read through GitHub's ``git/commits`` as
``pr-review.sh base --last-green`` reads it, at most WALK_BOUND commits deep and SPAN_DEADLINE
seconds long (a fresh red's registry read is bounded the same), so a slow GitHub or anchor never
holds back the terminal line the coordinator acts on. A recorded red's span reads the registry
snapshot that found it. A read that fails, a chain with no green within the bounds, and a red SHA that a pass also judged (the red may be a flake:
no merge lies between) each say so on a line of their own, never a guessed range. The span is the
starting point of *On a red at the tip*'s attribution, not the attribution.
"""

import re
import shlex
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ludics import proc

clock: Callable[[], float] = time.monotonic  # THE RED SPAN's deadline clock (the tests' seam)
HEARTBEAT = 600  # seconds between the driver's live writes (THE BOUND)
VALID_FACTOR = 3  # valid-until = written + VALID_FACTOR * HEARTBEAT + poll
WALK_BOUND = 100  # first-parent commits THE RED SPAN reads at most
SPAN_DEADLINE = 120  # seconds THE RED SPAN's walk takes at most, so the red's terminal line is not held
LINE = "integration-loop: v1 "
SHA40 = re.compile(r"[0-9a-f]{40}")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
WORD = re.compile(r"[^\s=]+=\S+")
STOP_WHY = ("stop-file", "red", "cancelled", "refused", "unknown", "release")
JUDGED = ("pass", "fail", "timeout")


def ref_name(backend: str, branch: str) -> str:
    return f"refs/integration-loop/{backend}/{branch}"


def utc(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def utc_of(stamp: Any) -> str | None:
    """A registry timestamp (ISO 8601 with an offset) as THE FORMAT's UTC, or None."""
    if not isinstance(stamp, str):
        return None
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seconds_of(stamp: str) -> float:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def is_utc(stamp: str) -> bool:
    """THE FORMAT's UTC, a real date and time (``2026-02-30T...`` is not)."""
    if not UTC.fullmatch(stamp):
        return False
    try:
        seconds_of(stamp)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class Event:
    """A ``judged`` (with its verdict) or ``started`` fact."""

    sha: str
    at: str
    record: str
    box: str
    verdict: str = ""


@dataclass(frozen=True)
class Statement:
    repository: str
    branch: str
    backend: str
    wave: str
    loop: str
    command: str  # shell-quoted, one line
    state: str  # live | stopped
    written: str
    valid_until: str = ""  # live only
    why: str = ""  # stopped only
    judged: Event | None = None
    started: Event | None = None
    green: tuple[str, str] | None = None  # (sha, record), beside a red judged

    @property
    def parent(self) -> str:
        """The commit the statement's commit stands on: judged, else started ("" for neither)."""
        return self.judged.sha if self.judged else self.started.sha if self.started else ""


def render(st: Statement) -> str:
    """The commit message (THE FORMAT)."""
    subject = f"integration-loop {st.backend} {st.branch}: {st.state}" + (
        f", judged {st.judged.sha[:12]} {st.judged.verdict}" if st.judged else "")
    lines = [subject, "",
             f"{LINE}loop repository={st.repository} branch={st.branch} backend={st.backend} wave={st.wave}"
             f" loop={st.loop} coverage=full cmd={st.command}",
             f"{LINE}state live written={st.written} valid-until={st.valid_until}" if st.state == "live"
             else f"{LINE}state stopped written={st.written} why={st.why}"]
    if st.judged:
        j = st.judged
        lines.append(f"{LINE}judged sha={j.sha} verdict={j.verdict} at={j.at} record={j.record} box={j.box}")
    if st.started:
        s = st.started
        lines.append(f"{LINE}started sha={s.sha} at={s.at} record={s.record} box={s.box}")
    if st.green:
        lines.append(f"{LINE}green sha={st.green[0]} record={st.green[1]}")
    return "\n".join(lines) + "\n"


def _words(rest: str, keys: tuple[str, ...]) -> dict[str, str] | None:
    words = rest.split(" ")
    if len(words) != len(keys) or not all(WORD.fullmatch(w) for w in words):
        return None
    pairs = dict(w.split("=", 1) for w in words)
    return pairs if tuple(pairs) == keys else None


def parse(message: str) -> Statement | str:
    """THE FORMAT, read fail-closed: the statement, or why it is none."""
    found: dict[str, list[str]] = {}
    for line in message.split("\n"):
        if line.startswith(LINE):
            kind, _, rest = line[len(LINE):].partition(" ")
            found.setdefault(kind, []).append(rest)
    if set(found) - {"loop", "state", "judged", "started", "green"}:
        return f"an unknown line kind ({', '.join(sorted(set(found) - {'loop', 'state', 'judged', 'started', 'green'}))})"
    if any(len(v) != 1 for v in found.values()) or "loop" not in found or "state" not in found:
        return "not exactly one loop and one state line (and at most one of each other)"
    head, _, cmd = found["loop"][0].partition(" coverage=full cmd=")
    loop = _words(head, ("repository", "branch", "backend", "wave", "loop"))
    if loop is None or not cmd:
        return "a malformed loop line"
    word, _, rest = found["state"][0].partition(" ")
    state = _words(rest, ("written", "valid-until") if word == "live" else ("written", "why"))
    if word not in ("live", "stopped") or state is None or not is_utc(state["written"]):
        return "a malformed state line"
    if word == "live" and not is_utc(state["valid-until"]):
        return "a malformed valid-until"
    if word == "stopped" and state["why"] not in STOP_WHY:
        return "an unknown stop reason"
    events: dict[str, Event] = {}
    for kind, keys in (("judged", ("sha", "verdict", "at", "record", "box")), ("started", ("sha", "at", "record", "box"))):
        if kind in found:
            got = _words(found[kind][0], keys)
            if got is None or not SHA40.fullmatch(got["sha"]) or not is_utc(got["at"]):
                return f"a malformed {kind} line"
            if kind == "judged" and got["verdict"] not in JUDGED:
                return "a judged verdict that judged nothing"
            events[kind] = Event(got["sha"], got["at"], got["record"], got["box"], got.get("verdict", ""))
    green: tuple[str, str] | None = None
    if "green" in found:
        got = _words(found["green"][0], ("sha", "record"))
        if got is None or not SHA40.fullmatch(got["sha"]):
            return "a malformed green line"
        green = (got["sha"], got["record"])
    return Statement(loop["repository"], loop["branch"], loop["backend"], loop["wave"], loop["loop"], cmd, word,
                     state["written"], state.get("valid-until", ""), state.get("why", ""),
                     events.get("judged"), events.get("started"), green)


def live(st: Statement, repository: str, branch: str, backend: str, now: float, parent: str, skew: float = 300) -> str | None:
    """THE BOUND's reader: None when the statement says a live loop, else why not. ``parent`` is
    the statement commit's only parent ("" when it has none or several)."""
    if (st.repository.lower(), st.branch, st.backend) != (repository.lower(), branch, backend):
        return "the statement is another loop's"
    if st.state != "live":
        return f"the loop stopped ({st.why}) at {st.written}"
    if seconds_of(st.written) > now + skew:
        return f"written {st.written}, ahead of this clock"
    if now >= seconds_of(st.valid_until):
        return f"stale: valid until {st.valid_until}"
    if st.judged and parent != st.judged.sha:
        return "the commit does not stand on the judged tip"
    return None


# --- GitHub ------------------------------------------------------------------------------------


def gh_api(args: list[str], timeout: float) -> proc.Completed:
    """``gh api`` on github.com (the tests' seam)."""
    return proc.run_tool("gh", ["api", "--hostname", "github.com", *args], stdin=subprocess.DEVNULL, timeout=timeout)


def _said(done: proc.Completed) -> str:
    lines = done.stderr.strip().splitlines()
    return lines[-1].strip() if lines else f"gh exit {done.rc}"


@dataclass
class Publisher:
    """Writes a loop's statement ref; remembers each parent's tree."""

    repository: str
    ref: str
    timeout: float
    trees: dict[str, str]

    def read(self) -> Statement | str | None:
        """The statement the ref names now; None when there is no ref or it holds no statement (one
        that does not parse); else why it could not be read -- a failure, never an absence."""
        done = gh_api([f"repos/{self.repository}/git/{self.ref.replace('refs/', 'ref/', 1)}", "-q", ".object.sha"], self.timeout)
        if done.rc != 0:
            return None if "HTTP 404" in done.stderr else f"the ref could not be read ({_said(done)})"
        commit = done.stdout.strip()
        done = gh_api([f"repos/{self.repository}/git/commits/{commit}", "-q", ".message"], self.timeout)
        if done.rc != 0:
            return f"the statement commit could not be read ({_said(done)})"
        found = parse(done.stdout)
        return found if isinstance(found, Statement) else None

    def publish(self, parent: str, message: str) -> str | None:
        """None once the ref names a new statement commit on ``parent``, else why not."""
        repo = self.repository
        tree = self.trees.get(parent)
        if tree is None:
            done = gh_api([f"repos/{repo}/git/commits/{parent}", "-q", ".tree.sha"], self.timeout)
            tree = done.stdout.strip()
            if done.rc != 0 or not SHA40.fullmatch(tree):
                return f"the tree of {parent[:12]} could not be read ({_said(done)})"
            self.trees[parent] = tree
        done = gh_api(["-X", "POST", f"repos/{repo}/git/commits", "-f", f"message={message}", "-f", f"tree={tree}",
                       "-f", f"parents[]={parent}", "-q", ".sha"], self.timeout)
        commit = done.stdout.strip()
        if done.rc != 0 or not SHA40.fullmatch(commit):
            return f"the statement commit could not be created ({_said(done)})"
        done = gh_api(["-X", "PATCH", f"repos/{repo}/git/{self.ref}", "-f", f"sha={commit}", "-F", "force=true"], self.timeout)
        if done.rc == 0:
            return None
        if "HTTP 422" not in done.stderr and "HTTP 404" not in done.stderr:
            return f"{self.ref} could not be updated ({_said(done)})"
        created = gh_api(["-X", "POST", f"repos/{repo}/git/refs", "-f", f"ref={self.ref}", "-f", f"sha={commit}"], self.timeout)
        if created.rc != 0:
            return f"{self.ref} could not be updated ({_said(done)}) or created ({_said(created)})"
        return None


# --- THE RED SPAN ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Span:
    green: str  # "" when none was found
    landings: list[tuple[str, str]]  # (sha, subject), oldest first, the red tip last
    why: str  # "" when the span is whole; else what stopped it
    red_was_green: bool


def red_span(repository: str, red: str, greens: set[str], timeout: float,
             read: Callable[[list[str], float], proc.Completed] | None = None) -> Span:
    """The first-parent landings from just above the nearest green strictly below ``red``
    through ``red`` (THE RED SPAN)."""
    read = read or gh_api
    chain: list[tuple[str, str]] = []
    cur = red
    deadline = clock() + SPAN_DEADLINE
    while True:
        left = deadline - clock()
        if left <= 0:
            return Span("", chain[::-1], f"the walk ran out of its {SPAN_DEADLINE} s", red in greens)
        done = read([f"repos/{repository}/git/commits/{cur}", "-q",
                     '[(.parents[0].sha // ""), (.message | split("\\n")[0])] | @tsv'], min(timeout, left))
        first, sep, subject = done.stdout.rstrip("\n").partition("\t")
        if done.rc != 0 or not sep or not (first == "" or SHA40.fullmatch(first)):
            return Span("", chain[::-1], f"the commit {cur[:12]} could not be read ({_said(done)})", red in greens)
        chain.append((cur, subject))
        if not first:
            return Span("", chain[::-1], "the chain reached its root commit with no green", red in greens)
        if first in greens:
            return Span(first, chain[::-1], "", red in greens)
        if len(chain) >= WALK_BOUND:
            return Span("", chain[::-1], f"no green within {WALK_BOUND} first-parent commits", red in greens)
        cur = first


def command_line(command: list[str]) -> str:
    return shlex.join(command)

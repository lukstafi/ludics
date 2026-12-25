"""``scripts/age-check.sh [--dry-run] [--config FILE]``: is a slow sweep or a plan overdue? (#2055)

Nothing runs the sweep or the planning by the clock: a session starts them, so where none does,
nobody would notice. launchd runs this once a day. It opens ONE issue when something is overdue,
keeps its text to what is overdue now, and closes it when everything reads fresh. A day with nothing
to say prints nothing and writes nothing.

OVERDUE is more than ``LIMIT`` (10 days; the reason stands beside it), for both ages:

- a slow sweep: per backend and box, the start of the last one that ran there;
- a plan: the time its last planning run read GitHub, and one of the project's repositories has
  moved since. A project that did not move owes no plan, however old the last one is.

WHAT IT READS, as a fail-closed allowlist. Anything else it meets there is NOT CHECKED, which goes
into the issue like an overdue item and keeps it open; it is never read as fresh.

- The configuration (``scripts/age-check.conf``, beside the shim), whose own header states its
  lines. A line of any other form refuses the run, exit 2.
- The sweep's records, on this box, under the configured directory:
  - ``logs/<stamp>-run.tsv``, the newest by name. The first line is ``schema<TAB><number>``. The
    ``backend<TAB><backend><TAB><box>`` lines say which box runs what now, so a backend that moved is
    aged on its new box alone. Lines with any other first field are not read.
  - ``history.tsv``: exactly the header ``HEADER``, then ten fields a row. Six are read. A row is a
    slow sweep when ``slow`` is 1, ``target`` is ``<all>``, ``execution`` is ``forced`` and
    ``outcome`` is ``pass`` or ``fail``: the suite ran to its end, red or green (a red one is the
    sweep's to report). A timeout, an error, a skip and a gate are no run. One row of another shape,
    or with a stamp that is no time or lies ahead, leaves every sweep unchecked.
  The backends checked are those the configuration names, and any other with such a slow row that the
  run record still lists.
- The plans, on GitHub and not in a checkout, which may be behind. NO LINE OF A PLAN'S TEXT is read.
  Read are the names in the plans directory (``<project>.md``; a name of another form is no plan)
  and, of the plan's last 100 commits, the newest message with a line that starts
  ``Plans-checked:``, the trailer every planning run writes. Its value is a UTC time,
  ``YYYY-MM-DDTHH:MM:SSZ``, not ahead of now. A hand edit has no such line and does not make a
  plan younger.
- Movement, only for a plan past the limit: the last push to each repository's default branch, and
  any issue or pull request updated at or after the plan's time, a comment included. For a
  repository the configuration narrows, only its issues, or only one author's pull requests. This
  script's own issues do not count, or each one would age the project whose repository it is in.

What the issue says: projects, backends, boxes and days, and which check could not be made. It is
public, so no error text goes into it and no name the configuration lacks: a plan with no ``project``
line is counted there, and an overdue unit's backend or box is called one the configuration does not
name. The names and the errors go to stderr, which is launchd's log.

ONE ISSUE. It is found among the open issues of the configured repository by its label, ``LABEL``, its
author, the account ``gh`` is logged in as, and its body's first line, ``MARK`` exactly; a text that
quotes the mark elsewhere is not taken for it. The label is there so that one request answers: over
a list of several pages, an issue closed between two of them can hide another. A run holds the lock
below from before that look until it ends, and one that finds the lock held leaves the day to the
other. The creation is sent once, whatever the answer: a gateway's refusal can come after GitHub
made the issue, and the next run finds it. Should two be open all the same (a run on another box),
the lowest number is kept and the others are closed. Closed by hand, or without its label, while
something is overdue, it is opened anew the next day.

Not covered: a box that is off (launchd starts a missed run at the next wake), a launchd job that is
not installed, and a ``gh`` that cannot read or write the configured repository. The last ends the
run with exit 1 and its findings on stderr, where nobody is told.

The one file it writes is ``~/.local/state/ludics/age-check.lock`` (``AGE_CHECK_LOCK`` names another).
An absent one is created, a regular one is locked and its content left alone, and any other kind (a
symlink, a directory, a FIFO, a device) refuses, exit 2.

Exit: 0 done, or another run is at work; 1 GitHub did not let it find, open, update or close the
issue; 2 usage, configuration or the lock. ``--dry-run`` takes no lock, writes nothing on GitHub and
prints what it would do.
"""

import fcntl
import os
import re
import stat
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, assert_never

from ludics import cli, proc
from ludics.fs import require_regular
from ludics.prreview.core import (
    GhFailed, GhOk, GhSession, GhUnanswered, Json, json_stream, load_config,
)
from ludics.prreview.shtext import encode_ref
from ludics.shellquote import shell_quote

PROG = "age-check.sh"
USAGE = "usage: age-check.sh [--dry-run] [--config FILE]"
CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "age-check.conf")
# Both are due once a week, at the weekly pause, which has a day but no hour: the sweep starts once the
# last live wave has closed, and waves have run up to 41 h. So two on schedule can end about nine days
# apart (the maintainer's decision on #2055), and one day more is slack.
LIMIT = timedelta(days=10)
MARK = "<!-- ludics-age-check -->"
LABEL = "age-check"
TITLE = "Age check: a slow sweep or a plan is overdue, or could not be checked"
HEADER = "when\tmachine\tbackend\tref\toutcome\tseconds\ttarget\tslow\tlog\texecution"
# A gh that never answers would hold the lock, and every later run would leave the day to it.
CALL_TIMEOUT = 120.0
TRAILER = "Plans-checked:"

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
RUN_RECORD = re.compile(r"[0-9]{8}T[0-9]{6}Z-run\.tsv")
SWEEP_STAMP = (re.compile(r"[0-9]{8}T[0-9]{6}Z"), "%Y%m%dT%H%M%SZ")
UTC_STAMP = (re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"), "%Y-%m-%dT%H:%M:%SZ")


class NotRead(Exception):
    """A source that did not read, with the reason for the log."""


@dataclass(frozen=True)
class Watched:
    """One repository of a project and what moves it: everything, its issues alone, or the pull
    requests of ``by`` alone."""

    repo: str
    kind: Literal["all", "issues", "prs"] = "all"
    by: str = ""

    def counts(self, issue: dict[str, Json]) -> bool:
        """GitHub lists pull requests among the issues, each with a ``pull_request`` field."""
        return self.kind == "all" or ("pull_request" in issue) == (self.kind == "prs")


@dataclass(frozen=True)
class Settings:
    report: str
    plans: str
    plans_dir: str
    sweep: str
    backends: tuple[str, ...]
    boxes: tuple[str, ...]
    projects: dict[str, tuple[Watched, ...]]


@dataclass(frozen=True)
class SweepOverdue:
    """``what`` is for the issue, without a name the configuration lacks; the other two are for the log."""

    what: str
    backend: str
    box: str
    last: datetime | None


@dataclass(frozen=True)
class PlanOverdue:
    project: str
    last: datetime


@dataclass(frozen=True)
class NotChecked:
    """``what`` is for the issue; ``why`` may quote anything and is for the log alone."""

    what: str
    why: str


type Finding = SweepOverdue | PlanOverdue | NotChecked


# --- the configuration ----------------------------------------------------------------------------


def read_settings(path: str) -> Settings:
    try:
        require_regular(path)
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
    except (OSError, UnicodeDecodeError) as e:
        cli.exit_with(2, f"cannot read the configuration {shell_quote(path)}: {e}")
    once: dict[str, list[str]] = {}
    projects: dict[str, tuple[Watched, ...]] = {}
    for number, line in enumerate(lines, 1):
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        key, args = words[0], words[1:]
        ok = False
        if key == "project" and len(args) >= 2 and NAME.fullmatch(args[0]) and args[0] not in projects:
            watched = [_watched(word) for word in args[1:]]
            found = tuple(w for w in watched if w is not None)
            ok = len(found) == len(watched)
            projects[args[0]] = found
        elif key not in once:
            match key, args:
                case "report", [repo]:
                    ok = REPO.fullmatch(repo) is not None
                case "plans", [repo, folder]:
                    ok = REPO.fullmatch(repo) is not None and NAME.fullmatch(folder) is not None
                case "sweep", [folder, *backends]:
                    ok = folder.startswith(("/", "~/")) and bool(backends) and all(map(NAME.fullmatch, backends))
                case "boxes", [_, *_]:
                    ok = all(map(NAME.fullmatch, args))
                case _:
                    pass
            once[key] = args
        if not ok:
            cli.exit_with(2, f"{shell_quote(path)}, line {number}: not a line its header states: {shell_quote(line)}")
    missing = [key for key in ("report", "plans", "sweep", "boxes") if key not in once]
    if not projects:
        missing.append("project")
    if missing:
        cli.exit_with(2, f"{shell_quote(path)} has no line for: {' '.join(missing)}")
    return Settings(once["report"][0], once["plans"][0], once["plans"][1], os.path.expanduser(once["sweep"][0]),
                    tuple(once["sweep"][1:]), tuple(once["boxes"]), projects)


def _watched(word: str) -> Watched | None:
    repo, colon, rest = word.partition(":")
    if not REPO.fullmatch(repo):
        return None
    if not colon:
        return Watched(repo)
    if rest == "issues":
        return Watched(repo, "issues")
    author = rest.removeprefix("prs-by=")
    if author != rest and NAME.fullmatch(author):
        return Watched(repo, "prs", author)
    return None


# --- the sweep ------------------------------------------------------------------------------------


def _time(text: str, form: tuple[re.Pattern[str], str], now: datetime) -> datetime:
    grammar, layout = form
    try:
        if not grammar.fullmatch(text):
            raise ValueError
        when = datetime.strptime(text, layout).replace(tzinfo=UTC)
    except ValueError:
        raise NotRead(f"{shell_quote(text)} is not a time") from None
    if when > now:
        raise NotRead(f"{shell_quote(text)} lies ahead of now")
    return when


def _lines(path: str) -> list[str]:
    try:
        require_regular(path)
        with open(path, encoding="utf-8", newline="\n") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise NotRead(f"{shell_quote(path)}: {e}") from None
    return text.removesuffix("\n").split("\n")


def _units(state: str) -> list[tuple[str, str]]:
    """The (backend, box) pairs of the newest run record."""
    logs = os.path.join(state, "logs")
    try:
        records = [name for name in os.listdir(logs) if RUN_RECORD.fullmatch(name)]
    except OSError as e:
        raise NotRead(f"{shell_quote(logs)}: {e}") from None
    if not records:
        raise NotRead(f"{shell_quote(logs)} holds no run record")
    path = os.path.join(logs, max(records))
    lines = _lines(path)
    if not re.fullmatch(r"schema\t[0-9]+", lines[0]):
        raise NotRead(f"{shell_quote(path)} does not open with its schema")
    units: list[tuple[str, str]] = []
    for line in lines:
        fields = line.split("\t")
        if fields[0] != "backend":
            continue
        if len(fields) != 3 or not all(map(NAME.fullmatch, fields[1:])):
            raise NotRead(f"{shell_quote(path)}: not a backend line: {shell_quote(line)}")
        units.append((fields[1], fields[2]))
    return units


def _slow_runs(state: str, now: datetime) -> dict[tuple[str, str], datetime]:
    """The start of the last slow sweep of each (backend, box)."""
    path = os.path.join(state, "history.tsv")
    lines = _lines(path)
    if lines[0] != HEADER:
        raise NotRead(f"{shell_quote(path)} has another header: {shell_quote(lines[0])}")
    last: dict[tuple[str, str], datetime] = {}
    for number, line in enumerate(lines[1:], 2):
        fields = line.split("\t")
        if len(fields) != 10:
            raise NotRead(f"{shell_quote(path)}, line {number}: {len(fields)} fields, not 10")
        stamp, box, backend, _, outcome, _, target, slow, _, execution = fields
        when = _time(stamp, SWEEP_STAMP, now)
        if (slow, target, execution) == ("1", "<all>", "forced") and outcome in ("pass", "fail"):
            last[backend, box] = max(when, last.get((backend, box), when))
    return last


def check_sweeps(settings: Settings, now: datetime) -> list[Finding]:
    try:
        units = _units(settings.sweep)
        last = _slow_runs(settings.sweep, now)
    except NotRead as e:
        return [NotChecked("the slow sweeps: the sweep's records did not read", str(e))]
    findings: list[Finding] = []
    for backend in settings.backends:
        if not any(backend == name for name, _ in units):
            findings.append(NotChecked(f"the slow sweep of `{backend}`: the last run record names no box for it",
                                       f"{backend} is on the configuration's sweep line"))
    slow = {*settings.backends, *(backend for backend, _ in last)}
    for backend, box in units:
        when = last.get((backend, box))
        if backend in slow and (when is None or now - when > LIMIT):
            what = f"`{backend}`" if backend in settings.backends else "a backend the configuration does not name"
            what += f" on `{box}`" if box in settings.boxes else " on a box the configuration does not name"
            findings.append(SweepOverdue(what, backend, box, when))
    return findings


# --- GitHub ---------------------------------------------------------------------------------------


def _get(session: GhSession, path: str) -> Json:
    """One GET, one page; only one whole JSON document is an answer."""
    result = session.retry("read", ["api", path])
    match result:
        case GhOk(stdout=text):
            docs = json_stream(text)
            if docs is None or len(docs) != 1:
                raise NotRead(f"{path}: the answer is not one JSON document")
            return docs[0]
        case GhFailed() | GhUnanswered():
            raise NotRead(f"{path}: {session.err_line()}")
        case _:
            assert_never(result)


def _records(answer: Json, what: str) -> list[dict[str, Json]]:
    if isinstance(answer, list):
        found = [item for item in answer if isinstance(item, dict)]
        if len(found) == len(answer):
            return found
    raise NotRead(f"{what}: the answer is not a list of objects")


def _text(record: Json, *keys: str) -> str:
    for key in keys:
        record = record.get(key) if isinstance(record, dict) else None
    if not isinstance(record, str):
        raise NotRead(f"an answer has no {'.'.join(keys)}")
    return record


def is_ours(issue: dict[str, Json], login: str) -> bool:
    body = issue.get("body")
    return (isinstance(body, str) and body.replace("\r\n", "\n").split("\n")[0] == MARK
            and _text(issue, "user", "login") == login and "pull_request" not in issue)


# --- the plans ------------------------------------------------------------------------------------


def _planned(session: GhSession, settings: Settings, project: str, now: datetime) -> datetime:
    path = f"repos/{settings.plans}/commits?path={settings.plans_dir}/{project}.md&per_page=100"
    for commit in _records(_get(session, path), path):
        for line in reversed(_text(commit, "commit", "message").split("\n")):
            if line.startswith(TRAILER):
                return _time(line.removeprefix(TRAILER).strip(), UTC_STAMP, now)
    raise NotRead(f"{path}: no commit has a {TRAILER} line")


def _moved(session: GhSession, watched: Watched, since: datetime, login: str) -> bool:
    if watched.kind == "all":
        branch = _text(_get(session, f"repos/{watched.repo}"), "default_branch")
        path = f"repos/{watched.repo}/activity?ref=refs/heads/{encode_ref(branch)}&per_page=1"
        for push in _records(_get(session, path), path):
            pushed = _text(push, "timestamp")
            if not UTC_STAMP[0].fullmatch(pushed):
                raise NotRead(f"{path}: {shell_quote(pushed)} is not a time")
            if pushed >= since.strftime(UTC_STAMP[1]):
                return True
    author = f"&creator={watched.by}" if watched.by else ""
    path = f"repos/{watched.repo}/issues?state=all&per_page=100&since={since.strftime(UTC_STAMP[1])}{author}"
    page = 1
    while True:
        # Newest first, and nothing leaves this list, so a change between two pages hides no issue.
        issues = _records(_get(session, f"{path}&page={page}"), path)
        if any(watched.counts(issue) and not is_ours(issue, login) for issue in issues):
            return True
        if len(issues) < 100:
            return False
        page += 1


def _check_plan(session: GhSession, settings: Settings, project: str, now: datetime, login: str) -> Finding | None:
    try:
        planned = _planned(session, settings, project, now)
    except NotRead as e:
        return NotChecked(f"the plan of `{project}`: when it was last made did not read", str(e))
    if now - planned <= LIMIT:
        return None
    unread: list[str] = []
    for watched in settings.projects[project]:
        try:
            if _moved(session, watched, planned, login):
                return PlanOverdue(project, planned)
        except NotRead as e:
            unread.append(str(e))
    if unread:
        return NotChecked(f"the plan of `{project}`, last made on {planned:%Y-%m-%d}: whether its repositories moved"
                          " since did not read", "; ".join(unread))
    return None


def check_plans(session: GhSession, settings: Settings, now: datetime, login: str) -> list[Finding]:
    path = f"repos/{settings.plans}/contents/{settings.plans_dir}"
    findings: list[Finding] = []
    names: set[str] | None = None
    try:
        names = {_text(entry, "name").removesuffix(".md") for entry in _records(_get(session, path), path)
                 if _text(entry, "name").endswith(".md")}
    except NotRead as e:
        findings.append(NotChecked("whether every plan has a project here: the list of plans did not read", str(e)))
    if names is not None and (extra := sorted(names - set(settings.projects))):
        findings.append(NotChecked(f"plans with no `project` line in `scripts/age-check.conf`: {len(extra)}",
                                   "no project line for: " + " ".join(map(shell_quote, extra))))
    for project in settings.projects:
        if names is not None and project not in names:
            findings.append(NotChecked(f"the plan of `{project}`: there is no such plan", f"{path} does not list it"))
        elif finding := _check_plan(session, settings, project, now, login):
            findings.append(finding)
    return findings


# --- the issue ------------------------------------------------------------------------------------


def issue_body(findings: Sequence[Finding]) -> str:
    sweeps: list[str] = []
    plans: list[str] = []
    unread: list[str] = []
    for finding in findings:
        match finding:
            case SweepOverdue(what=what, last=last):
                sweeps.append(f"- {what}: " + (f"last ran on {last:%Y-%m-%d}" if last else "none on record"))
            case PlanOverdue(project=project, last=last):
                plans.append(f"- `{project}`: last planned on {last:%Y-%m-%d}")
            case NotChecked(what=what):
                unread.append(f"- {what}")
            case _:
                assert_never(finding)
    parts = [MARK]
    if sweeps:
        parts.append(f"**No slow sweep for over {LIMIT.days} days.** Run the sweep, in its weekly form, on:\n\n" + "\n".join(sweeps))
    if plans:
        parts.append(f"**No plan for over {LIMIT.days} days, and the project's repositories have moved since.** Plan:\n\n"
                     + "\n".join(plans))
    if unread:
        parts.append("**Not checked**, so not known to be fresh. The reason is in the log of the run:\n\n" + "\n".join(unread))
    parts.append("`scripts/age-check.sh` writes this text once a day, over any edit, and closes the issue when every"
                 " check reads fresh. Comments are left alone.")
    return "\n\n".join(parts) + "\n"


def _open_issues(session: GhSession, repo: str, login: str) -> list[tuple[int, str]]:
    """This script's open issues, each with its body, the lowest number first."""
    path = f"repos/{repo}/issues?state=open&per_page=100&creator={login}&labels={LABEL}"
    found: list[tuple[int, str]] = []
    for issue in _records(_get(session, path), path):
        if is_ours(issue, login):
            number = issue.get("number")
            if not isinstance(number, int):
                raise NotRead("an open issue has no number")
            found.append((number, _text(issue, "body")))
    return sorted(found)


def _write(session: GhSession, args: Sequence[str], doing: str) -> str:
    """A write, giving its answer's page."""
    result = session.retry("read", ["api", *args, "--jq", ".html_url"])
    match result:
        case GhOk(stdout=url):
            return url
        case GhFailed() | GhUnanswered():
            raise NotRead(f"{doing}: {session.err_line()}")
        case _:
            assert_never(result)


def _open(session: GhSession, repo: str, body: str, doing: str) -> str:
    once = GhSession(replace(session.config, api_attempts=1), run=_gh)
    # The label comes first: an issue without it would not be found again.
    try:
        _get(session, f"repos/{repo}/labels/{LABEL}")
    except NotRead:
        _write(once, ["-X", "POST", f"repos/{repo}/labels", "-f", f"name={LABEL}"], f"make the label {LABEL}")
    return _write(once, ["-X", "POST", f"repos/{repo}/issues", "-f", f"title={TITLE}", "-f", f"body={body}",
                                   "-f", f"labels[]={LABEL}"], doing)


def settle(session: GhSession, repo: str, login: str, findings: Sequence[Finding], dry_run: bool) -> None:
    ours = _open_issues(session, repo, login)
    keep = ours[0] if findings and ours else None
    body = issue_body(findings)

    def patch(number: int, fields: Sequence[str], doing: str, done: str) -> None:
        """Setting the same state again changes nothing, so an unclear failure is repeated."""
        if dry_run:
            cli.say(f"dry run: {doing} {repo}#{number}")
            return
        words = [word for field in fields for word in ("-f", field)]
        cli.say(f"{done} {_write(session, ['-X', 'PATCH', f'repos/{repo}/issues/{number}', *words], doing)}")

    if findings and dry_run:
        cli.say(f"{TITLE}\n\n{body}")
    if findings and keep is None:
        doing = f"open an issue in {repo}"
        cli.say(f"dry run: {doing}" if dry_run else f"opened {_open(session, repo, body, doing)}")
    if keep is not None and keep[1].replace("\r\n", "\n").rstrip("\n") != body.rstrip("\n"):
        patch(keep[0], [f"body={body}"], "update", "updated")
    for number, _ in ours:
        if keep is None or number != keep[0]:
            patch(number, ["state=closed", f"state_reason={'not_planned' if keep else 'completed'}"], "close", "closed")


# --- the run --------------------------------------------------------------------------------------


def take_lock(path: str) -> int | None:
    """The lock's descriptor, or None where another run holds it. It is held until this one ends."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
    except OSError as e:
        cli.exit_with(2, f"cannot use the lock {shell_quote(path)}: {e}")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return None
    return fd


def _gh(name: str, args: Sequence[str]) -> proc.Completed:
    # The host is fixed as GhSession fixes it for a caller that brings no runner of its own (#2041).
    return proc.run_tool(name, args, env={**os.environ, "GH_HOST": "github.com"}, stdin=subprocess.DEVNULL,
                         timeout=CALL_TIMEOUT)


def run(argv: list[str]) -> int:
    dry_run, config = False, CONFIG
    rest = list(argv)
    while rest:
        word = rest.pop(0)
        if word == "--dry-run":
            dry_run = True
        elif word == "--config" and rest:
            config = rest.pop(0)
        elif word in ("-h", "--help"):
            cli.say(USAGE)
            return 0
        else:
            cli.exit_with(2, USAGE)
    settings = read_settings(config)
    if not dry_run:
        lock = os.environ.get("AGE_CHECK_LOCK") or os.path.expanduser("~/.local/state/ludics/age-check.lock")
        if take_lock(lock) is None:
            cli.note(PROG, "another run is at work; nothing to do")
            return 0
    now = datetime.now(UTC)
    session = GhSession(load_config(os.environ), run=_gh)
    findings = check_sweeps(settings, now)
    try:
        login = _text(_get(session, "user"), "login")
        findings += check_plans(session, settings, now, login)
    except NotRead as e:
        _log(findings)
        cli.exit_with(1, f"the plans were not checked and no issue was written: {e}")
    _log(findings)
    try:
        settle(session, settings.report, login, findings, dry_run)
    except NotRead as e:
        cli.exit_with(1, f"the issue is not known to say this: {e}")
    return 0


def _log(findings: Sequence[Finding]) -> None:
    for finding in findings:
        match finding:
            case SweepOverdue(backend=backend, box=box, last=last):
                cli.note(PROG, f"overdue: slow sweep of {backend} on {box}, last {last or 'none on record'}")
            case PlanOverdue(project=project, last=last):
                cli.note(PROG, f"overdue: plan of {project}, last {last}")
            case NotChecked(what=what, why=why):
                cli.note(PROG, f"not checked: {what}: {why}")
            case _:
                assert_never(finding)


if __name__ == "__main__":
    sys.exit(cli.main(PROG, run))

"""``pr-review.sh advisory-reds <owner/name> <branch> [--post]``: the branch's advisory reds -- the
red jobs of its newest scheduled or dispatched workflow runs, which ``base`` never reads -- each
named with its run, job and first failing line, and matched against the signatures open flake
issues register; with ``--post``, a matching job's sighting is commented on its issue (#920).

Why. ``base`` folds a branch's ``push`` runs only (base.py), so what runs on a schedule or by hand
-- ludics's macOS suites in ``macos-weekly.yml`` since #974, the Windows nightly -- reaches no
verdict anyone reads. In the wave that filed #920 three advisory reds went unread for a week: two
sightings of a known flake's holder line, linked to its issue only by a 137-log sweep; a case red
on every bash 3.2 run, met by a worker on unmodified main; and a flake's second sighting, found at
close-out. The integration loop runs this beside its verdict (issue-wave's
references/integration-loop.md), so a red is named the day it lands and a known flake is linked to
its issue by the run that sees it.

WHAT IT READS, a fail-closed allowlist. (1) The repository's ``active`` workflows. (2) For each, its
newest ``completed`` run on ``<branch>`` of event ``schedule`` and of event ``workflow_dispatch``
(one read per event), the newer of the two by creation time: the runs ``base`` does not fold.
Another event (``push``, ``pull_request``, ``workflow_run``), another branch, a run still in flight
and an earlier run are not read; a workflow with no such run adds nothing. (3) For a run whose
conclusion is not ``success``, ``skipped`` or ``neutral``: its latest attempt's jobs, and every job
concluded ``failure``, ``timed_out`` or ``cancelled`` is red. A red run with no red job (a
``startup_failure``) is reported as a red of the run. (4) For each red job, its log, ONCE, however
many signatures there are: the API cost is one log per red job, never one per signature. (5) The
signature register (below), read once, and only when a red job was found. Nothing is cached
between calls: each call reads afresh, so a signature registered after a red was first seen is
matched at the next call.

THE FAILING LINE. A log line is read with its runner timestamp (``2026-12-08T03:18:43.27Z ``) taken
off and terminal controls removed (rerun.py's JOB-LOG SANITIZER BOUNDARY). The first failing line is
the first that OPENS with ``FAIL``, ``FAILED`` or ``ERROR`` as a word (this repository's suites'
``FAIL:``, unittest's ``FAIL:``/``ERROR:``), ``not ok`` (TAP) or ``##[error]`` (GitHub's own
annotation, which is where a step's exit or a cancel shows). A line that only contains one of them
is not read; a log with no such line says so.

THE SIGNATURE REGISTER, a fail-closed allowlist. An OPEN issue (not a pull request) of the
repository registers signatures in its BODY -- never a comment -- with one fenced form:

    ```flake-signature
    <one ERE per line>
    ```

The opener is a line that is exactly three backticks and ``flake-signature``, at the line's start
with nothing after it; the block ends at the next line that is exactly three backticks. Each line
between is one ERE, matched by ``grep -E`` (as the advisory list is, ere.py) against the job's log
lines read as above. An issue registers nothing, and is reported as ``SIGNATURE REFUSED``, when:
its author's association is not ``OWNER``, ``MEMBER`` or ``COLLABORATOR`` (anyone may open an issue
on a public repository; only those may edit its body); a block is not closed, is empty or holds a
blank line; a fence-like line (opening with three backticks or tildes, any indent) names
``flake-signature`` but is not the opener; grep refuses an ERE; or an ERE matches an empty line,
which would match every log. Not read: a closed issue, a comment, any prose, another fence (a
tilde fence, an indented or longer one), and an inline ``flake-signature`` mention. One issue may
hold several blocks; every line of every block is its signature.

THE SIGHTING. A red job whose log matches an issue's signature is a sighting on that issue: one
``SIGHTING`` line per issue, however many of its EREs match. With ``--post`` a comment goes on the
issue: the run, the job, the EREs that matched and up to five matching lines of each, in a fence,
with ``@`` defanged so no log text notifies anyone. It opens with the marker ``<!-- flake-sighting
run=<id> attempt=<n> job=<id> -->``, and the issue's comments are read for that marker first, so a
sighting is posted once per job attempt however often this runs. Without ``--post`` nothing is
written and the line says what would be. A red job no signature matches is ``UNMATCHED``: new, an
owner to find. A job whose log could not be read is matched by nothing and reported so.

OUTPUT: ``GREEN`` or ``RED`` per run read; per red job a ``RED`` line, its first failing line, its
``SIGHTING`` or ``UNMATCHED`` lines; ``UNREAD`` for a read that failed and ``SIGNATURE REFUSED`` per
refused issue; and a last ``advisory-reds:`` trailer with the counts.

Exit: 0 every run read is green; 1 a red (matched or not); 2 usage; 3 a read or a post failed, so
the report is partial (the lines printed stand).
"""

import json
import re
import shlex
from dataclasses import dataclass, field
from typing import cast

from ludics import cli, proc
from ludics.prreview.core import GhFailed, GhOk, GhSession, GhUnanswered, die, parse_ref
from ludics.prreview.rerun import read_job_log, sanitize_log
from ludics.prreview.shtext import encode_ref

USAGE = "usage: advisory-reds <owner/name> <branch> [--post]"
PROG = "advisory-reds"
EVENTS = ("schedule", "workflow_dispatch")
GREEN_RUN = frozenset({"success", "skipped", "neutral"})
RED_JOB = frozenset({"failure", "timed_out", "cancelled"})
TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
OPENER = "```flake-signature"
CLOSER = "```"
NO_BLOCK = f"no {OPENER} block"
MATCH_LINES = 5
LINE_CAP = 300

_STAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z ?", re.MULTILINE)
_FAILING = re.compile(r"(?:(?:FAILED|FAIL|ERROR|not ok)(?![A-Za-z0-9_])|##\[error\])")
_FENCE_LIKE = re.compile(r"^[ \t]*(?:```|~~~)")
_SHA = re.compile(r"[0-9a-f]{40}")
_ID = re.compile(r"[1-9][0-9]*")
_WORD = re.compile(r"[a-z_]+")
_MARKER = re.compile(r"<!-- flake-sighting run=[0-9]+ attempt=[0-9]+ job=[0-9]+ -->")

WORKFLOWS_JQ = '.workflows[] | select(.state == "active") | [(.id | tostring), .path] | @tsv'
RUN_JQ = (
    '.workflow_runs[] | [(.id | tostring), ((.run_attempt // 1) | tostring), (.conclusion // "-"),'
    ' (.head_sha // "-"), (.created_at // "-"), (.event // "-"), (.html_url // "-")] | @tsv'
)
JOBS_JQ = '.jobs[] | {id, name, conclusion, html_url} | @json'
ISSUES_JQ = (
    '.[] | select(.pull_request == null) | select((.body // "") | contains("flake-signature"))'
    ' | {number, author_association, body: (.body // "")} | @json'
)
MARKERS_JQ = '.[] | (.body // "") | scan("<!-- flake-sighting run=[0-9]+ attempt=[0-9]+ job=[0-9]+ -->")'


@dataclass(frozen=True)
class Run:
    workflow: str
    rid: str
    attempt: str
    conclusion: str
    sha: str
    created: str
    event: str
    url: str

    def label(self) -> str:
        return (f"{shlex.quote(self.workflow)} run {self.rid} attempt {self.attempt}"
                f" ({self.event} {self.created}) at {self.sha[:12]}")


@dataclass(frozen=True)
class Job:
    jid: str
    name: str
    conclusion: str
    url: str


@dataclass(frozen=True)
class Signature:
    issue: int
    pattern: str


@dataclass
class Tally:
    red: int = 0
    matched: int = 0
    unmatched: int = 0
    unread: int = 0
    failed_posts: int = 0
    refused: list[str] = field(default_factory=lambda: list[str]())


def strip_log(text: str) -> list[str]:
    """The log's lines as matched and searched: sanitized, each runner timestamp taken off."""
    return _STAMP.sub("", sanitize_log(text)).splitlines()


def first_failing_line(lines: list[str]) -> str | None:
    """THE FAILING LINE: the first line that opens with one of the allowlisted failure words."""
    return next((line for line in lines if _FAILING.match(line)), None)


def _grep_lines(pattern: str, text: str) -> list[str] | None:
    """The lines of ``text`` grep -E matches with ``pattern``; None when grep fails (status 2)."""
    done = proc.run_tool("grep", ["-E", "--", pattern], stdin=text.encode("utf-8", "surrogateescape"))
    if done.rc == 1:
        return []
    if done.rc != 0:
        return None
    return done.stdout.splitlines()


def parse_register(body: str) -> tuple[list[str], str]:
    """THE SIGNATURE REGISTER's grammar over one issue body: its EREs and "", or [] and why the
    issue registers nothing. The EREs are not yet asked of grep (``refuse_patterns``)."""
    lines = body.replace("\r\n", "\n").split("\n")
    patterns: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line == OPENER:
            j = i + 1
            while j < len(lines) and lines[j] != CLOSER:
                j += 1
            if j == len(lines):
                return [], f"the {OPENER} block opened at line {i + 1} is not closed by a {CLOSER} line"
            block = lines[i + 1:j]
            if not block:
                return [], f"the {OPENER} block at line {i + 1} holds no ERE"
            for k, pattern in enumerate(block):
                if not pattern.strip():
                    return [], f"line {i + 2 + k} of the {OPENER} block is blank; one ERE per line"
            patterns.extend(block)
            i = j + 1
            continue
        if _FENCE_LIKE.match(line) and "flake-signature" in line:
            return [], f"line {i + 1} names flake-signature but is not the opener, exactly {OPENER} at the line's start"
        i += 1
    if not patterns:
        return [], NO_BLOCK
    return patterns, ""


def refuse_patterns(patterns: list[str]) -> str:
    """Why grep's reading of the EREs refuses the issue, or "": grep refuses one, or one matches an
    empty line (and so every log)."""
    for pattern in patterns:
        done = proc.run_tool("grep", ["-Eq", "--", pattern], stdin=b"\n")
        if done.rc == 0:
            return f"the ERE {shlex.quote(pattern)} matches an empty line, so every log"
        if done.rc != 1:
            return f"grep -E refuses the ERE {shlex.quote(pattern)}"
    return ""


def defang(text: str) -> str:
    """No ``@name`` in posted text notifies anyone: a word joiner after every ``@``."""
    return text.replace("@", "@⁠")


def fence_for(text: str) -> str:
    """A backtick fence longer than any backtick run inside ``text`` (at least three)."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


class Reader:
    def __init__(self, session: GhSession, repo: str, branch: str, post: bool) -> None:
        self.session = session
        self.repo = repo
        self.branch = branch
        self.post = post
        self.tally = Tally()
        self.signatures: list[Signature] | None = None
        self.markers: dict[int, set[str] | None] = {}

    def unread(self, what: str) -> None:
        self.tally.unread += 1
        err = self.session.err_line()
        cli.say(f"UNREAD {what}" + (f": {err}" if err else ""))

    def read(self, args: list[str]) -> str | None:
        result = self.session.retry("read", ["api", *args])
        return result.stdout if isinstance(result, GhOk) else None

    def workflows(self) -> list[tuple[str, str]] | None:
        out = self.read(["--paginate", f"repos/{self.repo}/actions/workflows?per_page=100", "--jq", WORKFLOWS_JQ])
        if out is None:
            return None
        rows: list[tuple[str, str]] = []
        for line in out.splitlines():
            fields = line.split("\t")
            if len(fields) != 2 or not _ID.fullmatch(fields[0]) or not fields[1]:
                return None
            rows.append((fields[0], fields[1]))
        return rows

    def newest_run(self, wid: str, path: str) -> tuple[bool, Run | None]:
        """Whether the reads answered, and the workflow's newest completed off-push run on the
        branch (None for none)."""
        best: Run | None = None
        for event in EVENTS:
            out = self.read([
                f"repos/{self.repo}/actions/workflows/{wid}/runs?branch={encode_ref(self.branch)}"
                f"&event={event}&status=completed&per_page=1",
                "--jq", RUN_JQ,
            ])
            if out is None:
                return False, None
            for line in out.splitlines()[:1]:
                fields = line.split("\t")
                if (len(fields) != 7 or not _ID.fullmatch(fields[0]) or not _ID.fullmatch(fields[1])
                        or not _WORD.fullmatch(fields[2]) or not _SHA.fullmatch(fields[3])):
                    return False, None
                found = Run(path, *fields)
                if best is None or found.created > best.created:
                    best = found
        return True, best

    def jobs(self, run: Run) -> list[Job] | None:
        out = self.read(["--paginate", f"repos/{self.repo}/actions/runs/{run.rid}/jobs?filter=latest&per_page=100",
                         "--jq", JOBS_JQ])
        if out is None:
            return None
        jobs: list[Job] = []
        try:
            for line in out.splitlines():
                value = cast(dict[str, object], json.loads(line))
                jid = value.get("id")
                if not isinstance(jid, int):
                    return None
                jobs.append(Job(str(jid), str(value.get("name") or ""), str(value.get("conclusion") or ""),
                                str(value.get("html_url") or "")))
        except (ValueError, TypeError, AttributeError):
            return None
        return jobs

    def register(self) -> list[Signature] | None:
        """The signature register, read once (THE SIGNATURE REGISTER); None when unread."""
        if self.signatures is not None:
            return self.signatures
        out = self.read(["--paginate", f"repos/{self.repo}/issues?state=open&per_page=100", "--jq", ISSUES_JQ])
        if out is None:
            self.unread("the signature register (the repository's open issues)")
            return None
        signatures: list[Signature] = []
        for line in out.splitlines():
            try:
                value = cast(dict[str, object], json.loads(line))
            except ValueError:
                self.unread("the signature register (an issue that is not JSON)")
                return None
            number, body, who = value.get("number"), value.get("body"), value.get("author_association")
            if not isinstance(number, int) or not isinstance(body, str):
                self.unread("the signature register (an issue without a number or body)")
                return None
            patterns, why = parse_register(body)
            if patterns and who not in TRUSTED:
                patterns, why = [], (f"its author's association is {shlex.quote(str(who))},"
                                     " not OWNER, MEMBER or COLLABORATOR")
            if patterns:
                why = refuse_patterns(patterns)
            if why:
                # A body that names flake-signature in prose alone registers nothing, silently.
                if why != NO_BLOCK:
                    self.tally.refused.append(f"SIGNATURE REFUSED #{number}: {why}")
                continue
            signatures.extend(Signature(number, pattern) for pattern in patterns)
        self.signatures = signatures
        return signatures

    def posted(self, issue: int) -> set[str] | None:
        if issue not in self.markers:
            out = self.read(["--paginate", f"repos/{self.repo}/issues/{issue}/comments?per_page=100", "--jq", MARKERS_JQ])
            self.markers[issue] = None if out is None else set(out.splitlines())
        return self.markers[issue]

    def sighting(self, run: Run, job: Job, issue: int, hits: list[tuple[str, list[str]]]) -> None:
        marker = f"<!-- flake-sighting run={run.rid} attempt={run.attempt} job={job.jid} -->"
        patterns = ", ".join(shlex.quote(pattern) for pattern, _ in hits)
        head = f"  SIGHTING #{issue} ({patterns}):"
        if not self.post:
            cli.say(f"{head} to post (with --post)")
            return
        seen = self.posted(issue)
        if seen is None:
            self.tally.failed_posts += 1
            cli.say(f"{head} not posted: its comments could not be read for an earlier post ({self.session.err_line()})")
            return
        if marker in seen:
            cli.say(f"{head} already posted")
            return
        quoted = "\n".join(
            f"{pattern}\n" + "\n".join(f"    {line[:LINE_CAP]}" for line in lines[:MATCH_LINES])
            for pattern, lines in hits
        )
        fence = fence_for(quoted)
        body = defang("\n".join([
            marker,
            f"## Flake sighting: {run.workflow} run {run.rid}, attempt {run.attempt}",
            "",
            "A red advisory job's log matches this issue's registered signature.",
            "",
            f"- Run: {run.url} ({run.event}, {run.created}) at {run.sha} on {self.branch}",
            f"- Job: {job.url} ({job.conclusion}): {job.name}",
            "",
            f"Each matched ERE, then up to {MATCH_LINES} of its matching lines:",
            "",
            f"{fence}text",
            quoted,
            fence,
            "",
            "_Posted by `pr-review.sh advisory-reds` from the job's log: evidence, not a decision._",
        ]))
        result = self.session.retry(
            "write",
            ["api", "-X", "POST", f"repos/{self.repo}/issues/{issue}/comments", "-f", f"body={body}", "--jq", ".html_url"],
            include=True,
        )
        match result:
            case GhOk(stdout=url):
                seen.add(marker)
                cli.say(f"{head} posted {url}")
            case GhFailed() | GhUnanswered():
                self.tally.failed_posts += 1
                cli.say(f"{head} not posted ({self.session.err_line()})")

    def red_job(self, run: Run, job: Job) -> None:
        self.tally.red += 1
        cli.say(f"RED {run.label()}: job {shlex.quote(job.name)} {job.conclusion} {job.url}")
        log = read_job_log(self.session, self.repo, job.jid)
        if not isinstance(log, GhOk):
            cli.say(f"  first failing line: unknown, the job's log could not be read ({self.session.err_line()})")
            self.tally.unmatched += 1
            cli.say("  UNMATCHED: no log was read to match; give it an owner")
            return
        lines = strip_log(log.stdout)
        failing = first_failing_line(lines)
        cli.say("  first failing line: " + (shlex.quote(failing[:LINE_CAP]) if failing is not None
                                            else "none opens with FAIL, FAILED, ERROR, not ok or ##[error]"))
        signatures = self.register()
        if signatures is None:
            cli.say("  not matched: the signature register was not read")
            return
        text = "\n".join(lines) + "\n"
        by_issue: dict[int, list[tuple[str, list[str]]]] = {}
        for signature in signatures:
            hit = _grep_lines(signature.pattern, text)
            if hit is None:
                cli.note(PROG, f"grep failed on #{signature.issue}'s ERE {shlex.quote(signature.pattern)}; read as no match")
            elif hit:
                by_issue.setdefault(signature.issue, []).append((signature.pattern, hit))
        if not by_issue:
            self.tally.unmatched += 1
            cli.say("  UNMATCHED: no registered flake signature matches; give it an owner")
            return
        self.tally.matched += 1
        for issue, hits in sorted(by_issue.items()):
            self.sighting(run, job, issue, hits)

    def run(self) -> int:
        workflows = self.workflows()
        if workflows is None:
            self.unread(f"{self.repo}'s workflows")
            return self.finish(0)
        runs = 0
        for wid, path in workflows:
            answered, newest = self.newest_run(wid, path)
            if not answered:
                self.unread(f"{shlex.quote(path)}'s runs on {shlex.quote(self.branch)}")
                continue
            if newest is None:
                continue
            runs += 1
            if newest.conclusion in GREEN_RUN:
                cli.say(f"GREEN {newest.label()}")
                continue
            jobs = self.jobs(newest)
            if jobs is None:
                self.unread(f"run {newest.rid}'s jobs")
                continue
            red = [job for job in jobs if job.conclusion in RED_JOB]
            if not red:
                self.tally.red += 1
                self.tally.unmatched += 1
                cli.say(f"RED {newest.label()}: the run concluded {newest.conclusion} with no red job {newest.url}")
                cli.say("  UNMATCHED: no job log to match; give it an owner")
            for job in red:
                self.red_job(newest, job)
        return self.finish(runs)

    def finish(self, runs: int) -> int:
        for line in self.tally.refused:
            cli.say(line)
        t = self.tally
        cli.say(f"{PROG}: {self.repo} {self.branch}: runs={runs} red={t.red} matched={t.matched}"
                f" unmatched={t.unmatched} unread={t.unread} failed-posts={t.failed_posts}")
        if t.unread or t.failed_posts:
            return 3
        return 1 if t.red else 0


def run(session: GhSession, args: list[str]) -> int:
    post = args.count("--post")
    if post > 1:
        die(f"advisory-reds: --post is named twice; {USAGE}")
    rest = [arg for arg in args if arg != "--post"]
    if len(rest) != 2 or parse_ref(f"{rest[0]}#1") is None or not rest[1] or rest[1].startswith("-"):
        die(USAGE)
    return Reader(session, rest[0], rest[1], post == 1).run()

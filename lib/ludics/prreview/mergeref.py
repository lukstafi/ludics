"""What a PR's own merge-ref runs already tested (#1726): the evidence on which ``merge`` may leave
out the part of its merge build that named CI jobs ran on the identical candidate.

A ``pull_request`` run checks out GitHub's merge of the head into the base. When that is the merge
``merge`` is about to build, the box would test the same tree again: lukstafi/ocannl-staging#2644's
build held a slot for 1558 s on the tree its merge ref already had. The tree alone proves little,
though: on that PR every job running what the build runs was ``skipped``. So the config names the
jobs (mergebuild.py's THE MERGE REF), and this module says which commit each of them tested.

THE BOUNDARY, a fail-closed allowlist. ``tested`` answers with evidence only when, for every named
job, all of this holds; anything else is a reason, in words, and the merge builds:

  the run    the newest (``created_at``, then id) ``pull_request`` run of the job's workflow file at
             the gated head, ``completed`` with conclusion ``success``. An older green run never
             stands in for a newer one. Listed rows of that run that disagree, and a row of any run
             without a readable time or id, are no answer.
  the job    in the attempt that row names, exactly one job of exactly that name, ``completed`` with
             conclusion ``success``: ``skipped`` and ``neutral`` ran nothing. A re-run's attempt
             also lists the jobs it carried over. It finished at most ``buildhistory.REUSE_SECONDS``
             ago; a time that is missing, unreadable or in the future is no answer.
  the commit the job's own log, which names what ``actions/checkout`` left checked out: the one
             line ``[command]<absolute path of git> log -1 --format=%H`` and, just after it, a full
             SHA. Any other line of that command (quoted, a Windows path, a second checkout) is no
             answer, wherever it stands.
  its tree   that commit as GitHub has it: a full tree SHA and exactly two parents, the second the
             gated head.

The log, because nothing else says it: a run's ``head_sha`` is the PR's head, the PR's
``merge_commit_sha`` is recomputed when the base moves, and a re-run replays the old merge commit.
The caller compares the tree and the first parent with its own candidate. Not read: what a job does
after its checkout, and what its steps run; the config's author vouches for those.

Every read goes through the session's retry and budget, and one that fails or goes unanswered is a
reason too. The exception is core.py's everywhere: gh refusing an argument of this script
(``GhRefusedOwn``) ends the command with exit 2; ``read_job_log`` handles the flag an older gh lacks.
"""

import json
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from ludics.prreview import buildhistory
from ludics.prreview.advisoryreds import records, strip_log
from ludics.prreview.branchtip import FULL_SHA
from ludics.prreview.checkruns import newest_first
from ludics.prreview.clock import age_of
from ludics.prreview.core import GhOk, GhResult, GhSession
from ludics.prreview.rerun import read_job_log

RUNS_JQ = (
    '.workflow_runs[] | [(.created_at // "-"), ((.id // 0) | tostring), ((.run_attempt // 0) | tostring),'
    ' (.path // "-"), (.event // "-"), (.head_sha // "-"), (.status // "-"), (.conclusion // "-")] | @tsv'
)
JOBS_JQ = ".jobs[] | {id, name, status, conclusion, completed_at} | @json"
COMMIT_JQ = '[.sha, .tree.sha, (.parents | map(.sha) | join(" "))] | @tsv'

_ID = re.compile(r"[1-9][0-9]*")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")  # sorts as text
_HEAD_COMMAND = re.compile(r"\[command\].*\bgit(?:\.exe)?\W* log -1\b.*")  # any spelling of it
_HEAD_READ = re.compile(r"\[command\]/(?:\S*/)?git log -1 --format=%H")  # the one that is read


@dataclass(frozen=True)
class Job:
    """A ``merge-ref-job`` line: a workflow's file name under ``.github/workflows/``, a job's name."""

    workflow: str
    name: str


@dataclass(frozen=True)
class Tested:
    """What one named job tested: the merge commit ``sha``, its ``tree`` and first parent ``base``,
    and the run attempt's URL."""

    job: Job
    url: str
    sha: str
    tree: str
    base: str


@dataclass(frozen=True)
class _Run:
    created: str
    rid: str
    attempt: str
    path: str
    event: str
    head: str
    status: str
    conclusion: str


class _NoAnswer(Exception):
    """Why the merge ref does not stand in, in words."""


def tested(session: GhSession, repo: str, gated: str, jobs: Sequence[Job], now: float) -> tuple[Tested, ...] | str:
    """What each of ``jobs`` tested at the gated head (the module's BOUNDARY), or why that is not
    established."""
    try:
        runs = _runs(session, repo, gated)
        listed: dict[str, tuple[_Run, list[dict[str, object]]]] = {}
        commits: dict[str, tuple[str, str]] = {}
        found: list[Tested] = []
        for job in jobs:
            if job.workflow not in listed:
                run = _newest(runs, job.workflow, gated)
                listed[job.workflow] = run, _jobs(session, repo, run)
            run, rows = listed[job.workflow]
            sha = _checked_out(session, repo, _job_id(rows, job, run, now), job)
            if sha not in commits:
                commits[sha] = _commit(session, repo, sha, gated)
            tree, base = commits[sha]
            url = f"https://github.com/{repo}/actions/runs/{run.rid}/attempts/{run.attempt}"
            found.append(Tested(job, url, sha, tree, base))
        return tuple(found)
    except _NoAnswer as why:
        return str(why)


def _read(session: GhSession, result: GhResult, what: str) -> str:
    if not isinstance(result, GhOk):
        raise _NoAnswer(f"{what} could not be read ({session.err_line()})")
    return result.stdout


def _runs(session: GhSession, repo: str, gated: str) -> list[_Run]:
    what = "the head's pull_request runs"
    path = f"repos/{repo}/actions/runs?head_sha={gated}&event=pull_request&per_page=100"
    runs: list[_Run] = []
    for line in records(_read(session, session.retry("read", ["api", "--paginate", path, "--jq", RUNS_JQ]), what)):
        fields = line.split("\t")
        shapes = zip((_STAMP, _ID, _ID), fields, strict=False)
        if len(fields) != 8 or not all(shape.fullmatch(field) for shape, field in shapes):
            raise _NoAnswer(f"{what} could not be read (a row of another shape)")
        runs.append(_Run(*fields))
    return runs


def _newest(runs: list[_Run], workflow: str, gated: str) -> _Run:
    path = f".github/workflows/{workflow}"
    mine = [r for r in runs if r.path == path and r.event == "pull_request" and r.head == gated]
    if not mine:
        raise _NoAnswer(f"{workflow} has no pull_request run at {gated[:8]}")
    run = newest_first(mine, lambda r: r.created, lambda r: r.rid, repr)[0]
    if any(r != run for r in runs if r.rid == run.rid):
        raise _NoAnswer(f"{workflow}'s run {run.rid} is listed twice, differently")
    if (run.status, run.conclusion) != ("completed", "success"):
        raise _NoAnswer(f"{workflow}'s newest run {run.rid} is {run.status}/{run.conclusion}, not completed/success")
    return run


def _jobs(session: GhSession, repo: str, run: _Run) -> list[dict[str, object]]:
    what = f"the jobs of run {run.rid}"
    path = f"repos/{repo}/actions/runs/{run.rid}/attempts/{run.attempt}/jobs?per_page=100"
    rows: list[dict[str, object]] = []
    for line in records(_read(session, session.retry("read", ["api", "--paginate", path, "--jq", JOBS_JQ]), what)):
        try:
            row: object = json.loads(line)
        except (ValueError, RecursionError):
            row = None
        if not isinstance(row, dict):
            raise _NoAnswer(f"{what} could not be read (a row that is no job)")
        rows.append(cast(dict[str, object], row))
    return rows


def _job_id(rows: list[dict[str, object]], job: Job, run: _Run, now: float) -> str:
    """The id of the one green, recent job the line names."""
    mine = [row for row in rows if row.get("name") == job.name]
    where = f"run {run.rid} of {job.workflow}"
    if len(mine) != 1:
        raise _NoAnswer(f"{where} has {len(mine) or 'no'} job(s) named {shlex.quote(job.name)}")
    row = mine[0]
    if row.get("status") != "completed" or row.get("conclusion") != "success":
        raise _NoAnswer(f"{shlex.quote(job.name)} in {where} is {row.get('status')}/{row.get('conclusion')}, not completed/success")
    stamp, jid = row.get("completed_at"), row.get("id")
    age = age_of(stamp, now) if isinstance(stamp, str) else None
    if age is None or age > buildhistory.REUSE_SECONDS:
        raise _NoAnswer(f"{shlex.quote(job.name)} in {where} finished at {stamp!r}, not within the last {buildhistory.REUSE_SECONDS // 3600} h")
    if type(jid) is not int or jid < 1:
        raise _NoAnswer(f"{shlex.quote(job.name)} in {where} has no id")
    return str(jid)


def _checked_out(session: GhSession, repo: str, jid: str, job: Job) -> str:
    """The commit the job's log says was checked out (the module's BOUNDARY, the commit)."""
    lines = strip_log(_read(session, read_job_log(session, repo, jid), f"the log of job {jid} ({shlex.quote(job.name)})"))
    at = [i for i, line in enumerate(lines) if _HEAD_COMMAND.fullmatch(line)]
    if len(at) != 1:
        raise _NoAnswer(f"the log of {shlex.quote(job.name)} (job {jid}) names {len(at) or 'no'} checked-out commit(s), not one")
    said = lines[at[0] + 1] if at[0] + 1 < len(lines) else ""
    if not _HEAD_READ.fullmatch(lines[at[0]]) or not FULL_SHA.fullmatch(said):
        raise _NoAnswer(f"the log of {shlex.quote(job.name)} (job {jid}) names its checked-out commit in a form not read here")
    return said


def _commit(session: GhSession, repo: str, sha: str, gated: str) -> tuple[str, str]:
    """The tree and the first parent of the merge commit ``sha``, whose second must be ``gated``."""
    what = f"the tested commit {sha[:8]}"
    path = f"repos/{repo}/git/commits/{sha}"
    fields = _read(session, session.retry("read", ["api", path, "--jq", COMMIT_JQ]), what).split("\t")
    parents = fields[2].split(" ") if len(fields) == 3 else []
    if len(fields) != 3 or fields[0] != sha or not all(FULL_SHA.fullmatch(s) for s in (fields[1], *parents)):
        raise _NoAnswer(f"{what} could not be read (an answer of another shape)")
    if len(parents) != 2 or parents[1] != gated:
        raise _NoAnswer(f"{what} is not a merge of {gated[:8]} into a base")
    return fields[1], parents[0]

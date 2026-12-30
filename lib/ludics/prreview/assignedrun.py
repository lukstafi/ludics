"""Merge's ASSIGNED RUNS gate (ludics#1964): a PR is not merged while landing it would make the
commit of an assigned or running correctness run conflict textually with the base.

A full correctness run of half an hour describes one commit. A merge that conflicts with that commit
forces its owner to rebase, so a run that then passes is evidence about a head nobody can merge.

WHAT IS READ -- the boundary:
  - the registry listing measurement.py's ``read_records`` answered, read once per attempt and resend
    for both gates, and once before a merge build, where a hold is said and does not refuse (#2293).
    Candidates: ``correctness`` records of this repository (case insensitive),
    neither ``standing`` nor ``tip_run`` (a loop runs the base's own tip), in state ``launching``,
    ``running`` or ``uncertain``. A worker asks for such a record when a batch exceeds its standing
    reservation, so no command, purpose or suite name is read to tell a full run from another: a
    shorter one holds for its own length only. ``reserved`` is not assigned, and a ``concluded``
    record holds nothing, passed or not: the hold ends with the run's record.
  - the run's commit is ``bound_revision``, the anchor's own ``bound_commit`` (registry.py's THE MERGE
    LISTING), so a rebind moves the hold to the new head.
  - the candidate is the would-be merge commit, the base branch's tip now plus the gated head, made
    in the clone ``merge`` runs in (``-C``, else the working directory) by ``git merge-tree
    --write-tree`` and ``commit-tree``. Missing commits are fetched as objects only. No ref, index,
    worktree or FETCH_HEAD changes, a submodule's included; the objects stay in the clone, unnamed.

THE OUTCOME, for each distinct commit of a candidate run:
  - it merges cleanly with the candidate: no hold.
  - it conflicts with the candidate and not with the base alone: a ``Hold``; merge refuses (exit 1)
    unless ``--over-run``.
  - the base alone already conflicts with it: no hold, said. Its owner has to rebase and run again
    whatever this PR does.
  - it could not be established (no clone of the repository, a shallow one, a commit that is not
    fetched, a run that names no commit, a git without ``merge-tree --write-tree``): no hold, said.
    FAIL OPEN, where the measurement gate fails closed: a missed hold costs one more run, as before
    this gate, while a commit nobody can fetch would stop every merge of the repository until the
    record ends.

WHOSE PR. A run never holds its owner's PR, whose rebase is what conflicts with it, and nothing here
holds the repair of a standing halt: a repair that waits lengthens the halt. The PR is shown to be a
worker's by three facts together: the clone is the ``checkout`` of a live standing reservation on
this box; every such reservation there names one (wave, worker); and that clone has the PR's head
branch, of this repository and not a fork, checked out. It is a halt's repair when one of that
worker's live standing records is of the triage of a halt that still stands (``halt_stands``). A run
at ``head-of:<the PR's branch>`` is the PR's own too. A repair or a run's own PR merged from anywhere
else is not recognised: ``--over-run``.

NOT COVERED: a semantic conflict (the merge build's, the integration loop's); a squash or rebase
merge forwarded after ``--``, tried as the merge commit all the same, so a run stacked on this PR's
own commits, which those rewrite, reads clean; web merges and direct
pushes; a run assigned between the last read and GitHub's write; a batch under a standing
reservation. A leaked record holds conflicting merges until it is reconciled; its age is said.
"""

import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from ludics import proc
from ludics.prreview import measurement
from ludics.prreview.branchtip import FULL_SHA, REF_JQ
from ludics.prreview.core import GhOk, GhSession
from ludics.prreview.mergebuild import CloneUnread, clone_of, fetch_objects, first_line, run_git
from ludics.prreview.shtext import encode_ref

ACTIVE = ("launching", "running", "uncertain")
_SHOWN = 5
# The clone's own ``refs/replace/*`` would answer for a commit the registry or GitHub named by its SHA.
_AS_WRITTEN = ["--no-replace-objects"]
_IDENTITY = ("-c", "user.name=ship-pr trial merge", "-c", "user.email=ship-pr@localhost")


@dataclass(frozen=True)
class Hold:
    """One run the PR's landing would conflict with, and the conflicted paths git named."""

    record: dict[str, Any]
    sha: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Checked:
    """The runs that hold the PR, and what the caller is told besides (THE OUTCOME, WHOSE PR)."""

    holds: tuple[Hold, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Untried:
    why: str


def _request(record: dict[str, Any]) -> dict[str, Any]:
    request = record.get("request")
    return cast(dict[str, Any], request) if isinstance(request, dict) else {}


def _of_repo(record: dict[str, Any], repo: str) -> bool:
    name = _request(record).get("repository")
    return isinstance(name, str) and name.lower() == repo.lower()


def candidates(records: list[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """The records whose run a merge to ``repo`` must not conflict with (WHAT IS READ)."""
    return [r for r in records if _of_repo(r, repo) and _request(r).get("kind") == "correctness"
            and r.get("state") in ACTIVE and _request(r).get("standing") is not True and r.get("tip_run") is not True]


def _owner(record: dict[str, Any]) -> tuple[Any, Any]:
    return _request(record).get("wave"), _request(record).get("worker")


def standing_at(records: list[dict[str, Any]], box: str, root: str) -> list[dict[str, Any]]:
    """The live standing records of the one worker whose checkout on ``box`` is ``root``; none when no
    worker or several are there."""
    live = [r for r in records if _request(r).get("standing") is True and r.get("state") != "concluded"]
    here = {_owner(r) for r in live if box and _request(r).get("execution_host") == box
            and isinstance(r.get("checkout"), str) and os.path.realpath(r["checkout"]) == os.path.realpath(root)}
    return [r for r in live if _owner(r) in here] if len(here) == 1 else []


def _git(root: str, args: list[str]) -> proc.Completed:
    return run_git([*_AS_WRITTEN, *args], root)


def _fetched(root: str, remote: str, sha: str) -> bool:
    have = ["cat-file", "-e", f"{sha}^{{commit}}"]
    if _git(root, have).rc == 0:
        return True
    fetch_objects(_AS_WRITTEN, root, remote, sha)
    return _git(root, have).rc == 0


def trial(root: str, ours: str, theirs: str) -> tuple[str, tuple[str, ...]] | str | Untried:
    """Merge two commits: the merged tree when it is clean, ``(tree, conflicted paths)`` on a textual
    conflict, else why it was not established. Git's exit decides; the paths are only shown."""
    done = _git(root, ["merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", ours, theirs])
    tree, *paths = done.stdout.split("\0")
    if done.rc not in (0, 1) or not FULL_SHA.fullmatch(tree):
        return Untried(f"git merge-tree failed ({first_line(done)}; it needs git >= 2.38)")
    return (tree, tuple(p for p in paths if p)) if done.rc else tree


def _candidate(root: str, tip: str, head: str) -> str | Untried:
    """The would-be merge commit, or why there is none to try."""
    merged = trial(root, tip, head)
    if isinstance(merged, Untried):
        return merged
    if isinstance(merged, tuple):
        return Untried("the PR itself conflicts with its base")
    made = _git(root, [*_IDENTITY, "commit-tree", merged, "-p", tip, "-p", head, "-m", "ship-pr trial merge"])
    sha = made.stdout.strip()
    return sha if made.rc == 0 and FULL_SHA.fullmatch(sha) else Untried(f"git commit-tree failed ({first_line(made)})")


def _against(root: str, remote: str, tip: str, candidate: str, sha: str) -> tuple[str, ...] | str | None:
    """The paths on which the run's commit conflicts because of this PR; None for no conflict; else
    the note that says why a possible one does not hold."""
    if not _fetched(root, remote, sha):
        return f"its commit {sha[:8]} is not in {shlex.quote(root)} and could not be fetched, so no conflict was looked for"
    with_pr = trial(root, candidate, sha)
    if isinstance(with_pr, Untried):
        return f"{with_pr.why}, so no conflict was looked for"
    if isinstance(with_pr, str):
        return None
    alone = trial(root, tip, sha)
    if isinstance(alone, Untried):
        return f"it conflicts with this merge, and whether the base alone does is unknown: {alone.why}"
    if isinstance(alone, tuple):
        return f"its commit {sha[:8]} already conflicts with the base at {tip[:8]}, so it needs a rebase and another run anyway"
    return with_pr[1]


def gate(session: GhSession, repo: str, num: str, head: str, records: list[dict[str, Any]],
         where: str, env: Mapping[str, str]) -> Checked:
    """THE OUTCOME for ``repo#num`` at the gated ``head``, from the listing ``records`` and the clone at ``where``."""
    runs = candidates(records, repo)
    if not runs:
        return Checked()
    try:
        return _gate(session, repo, num, head, records, runs, where, env)
    except OSError as exc:  # git cannot be spawned
        return Checked(notes=(_unchecked(runs, f"git could not be run ({exc.strerror})"),))


def _unchecked(runs: list[dict[str, Any]], why: str) -> str:
    return f"{why}; not checked against {', '.join(measurement.describe_id(r) for r in runs)}"


def _gate(session: GhSession, repo: str, num: str, head: str, records: list[dict[str, Any]],
          runs: list[dict[str, Any]], where: str, env: Mapping[str, str]) -> Checked:
    pr = measurement.read_pr(session, repo, num)
    if isinstance(pr, str):
        return Checked(notes=(_unchecked(runs, pr),))
    ours = cast(dict[str, Any], pr.get("head") or {})
    base = cast(dict[str, Any], pr.get("base") or {}).get("ref")
    source = cast(dict[str, Any], ours.get("repo") or {}).get("full_name")
    branch = ours.get("ref") if isinstance(source, str) and source.lower() == repo.lower() else None
    if ours.get("sha") != head or not isinstance(base, str) or not base:
        return Checked(notes=(_unchecked(runs, "the PR's read names another head, or no base branch"),))
    if isinstance(branch, str) and branch:
        runs = [r for r in runs if _request(r).get("requested_revision") != f"head-of:{branch}"]
    if not runs:
        return Checked()
    try:
        root, remote = clone_of(repo, where)
    except CloneUnread as unread:
        return Checked(notes=(_unchecked(runs, unread.message.removesuffix(".")),))
    if root is None or remote is None:
        return Checked(notes=(_unchecked(runs, f"{shlex.quote(where)} is in no clone of {repo} (name one with -C <clone>)"),))
    notes: list[str] = []
    cfg = measurement.fleet_config(env)
    mine = [] if isinstance(cfg, measurement.NotRead) else standing_at(records, cfg.local_box, root)
    if mine and branch and _git(root, ["symbolic-ref", "--quiet", "HEAD"]).stdout.strip() == f"refs/heads/{branch}":
        if any(r.get("halt_stands") is True for r in mine):
            return Checked(notes=(f"{repo}#{num} is the repair of the halt that stands, by its triage owner"
                                  f" {measurement.text(_owner(mine[0])[1])}: no assigned run holds it",))
        runs = [r for r in runs if _owner(r) != _owner(mine[0])]
        if not runs:
            return Checked()
    if _git(root, ["rev-parse", "--is-shallow-repository"]).stdout.strip() != "false":
        return Checked(notes=(_unchecked(runs, f"the clone {shlex.quote(root)} is shallow, or its depth could not be read"),))
    read = session.retry("read", ["api", f"repos/{repo}/git/ref/heads/{encode_ref(base)}", "--jq", REF_JQ])
    tip = read.stdout.strip() if isinstance(read, GhOk) else ""
    if not FULL_SHA.fullmatch(tip) or not all(_fetched(root, remote, sha) for sha in (tip, head)):
        return Checked(notes=(_unchecked(runs, f"the tip of {shlex.quote(base)} or the gated head could not be read"),))
    candidate = _candidate(root, tip, head)
    if isinstance(candidate, Untried):
        return Checked(notes=(_unchecked(runs, candidate.why),))
    answers: dict[str, tuple[str, ...] | str | None] = {}
    holds: list[Hold] = []
    for record in runs:
        sha = record.get("bound_revision")
        if not isinstance(sha, str) or not FULL_SHA.fullmatch(sha):
            notes.append(f"{describe(record)} names no commit, so no conflict was looked for")
            continue
        if sha not in answers:
            answers[sha] = _against(root, remote, tip, candidate, sha)
        match answers[sha]:
            case None:
                pass
            case str() as why:
                notes.append(f"{describe(record)} does not hold {repo}#{num}: {why}")
            case tuple() as paths:
                holds.append(Hold(record, sha, paths))
    return Checked(tuple(holds), tuple(notes))


def describe(record: dict[str, Any]) -> str:
    """One run as a refusal names it: whose, where, in what state, and since when."""
    request, text = _request(record), measurement.text
    return (f"correctness run {measurement.describe_id(record)} (wave {text(request.get('wave'))}, worker"
            f" {text(request.get('worker'))} for {text(request.get('issue') or request.get('purpose') or '?')}; on"
            f" {text(request.get('execution_host'))}; {text(record.get('state'))}, assigned {text(record.get('created_at'))})")


def said(hold: Hold) -> str:
    shown = ", ".join(shlex.quote(p) for p in hold.paths[:_SHOWN]) or "paths git did not name"
    more = f" and {len(hold.paths) - _SHOWN} more" if len(hold.paths) > _SHOWN else ""
    return f"{describe(hold.record)} runs {hold.sha[:8]}, which would conflict in {shown}{more}"

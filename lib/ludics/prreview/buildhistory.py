"""How long ``merge``'s builds of a repository's command have taken on this box (#982), what an
overrun says from it, and which candidate merge already passed here (#1723).

Why. ahrefs/ocannl#1735's merge build hit its 1200 s bound, the refusal said ``Re-run merge, or raise
the timeout``, and the worker re-ran it until told not to: nothing said the bound was already tight,
though the wave had seen a 1145 s pass. The build's output says how far it got (mergebuild.py prints
the tail); this module is the other half, what the same command has taken before.

THE RECORD. One JSON line per completed command attempt (THE PASSED CANDIDATE adds one), appended to
``merge-builds/<owner>--<name>.jsonl`` under pr-review's state directory (``budget.budget_dir``), the
repository in lower case however the caller spelled it (``_path``, for writing and reading alike), so
per box: a duration is this box's, under this box's load. Its fields: ``at`` (UTC, ISO 8601),
``command`` (a digest of the config's command), ``outcome``, ``seconds`` (the command's own run,
slot and window waits left out; for ``unstarted``, the wrapper wait instead) and ``bound`` (the
``timeout`` it ran under). ``outcome`` is ``passed``, ``overran``, ``failed`` or ``unstarted`` (the
command never began). Rows also name ``log_dir``, the retained attempt's directory (mergebuild.py,
LOG RETENTION). If that path is missing, the pair was replaced or removed. Legacy rows without
an attempt directory remain readable for timing advice. Failed and unstarted rows are excluded
from that advice because a failure stops early and an unstarted command has no duration.

THE TIER -- the boundary. A repository's command is one opaque string, and which tiers it runs is
its own choice (mergebuild.py, THE COMMAND'S CONTRACT), so "what this tier took before" is read as
"what this command took before", on this box: a command whose cheap and dear tiers both pass shows
its dear tier as the slowest pass, and one whose dear tier has never passed here shows only its cheap
one. The advice says so, and the tail of the output names the tier where the command does. No tier
is read from the log: its wording is the project's.

THE READER, a fail-closed allowlist: the file's last ``READ_BYTES`` (the first line of a cut read is
dropped) and in them the lines with a JSON object naming this command's digest, a string ``at``,
an outcome of ``passed`` or ``overran``, nonnegative integer seconds and a positive integer bound.
The timing reader ignores ``log_dir`` and other fields. Any other line is skipped. A file that
cannot be read is no history.
These reads, and every write, inform a message, so they are fail-open: a write that fails is dropped,
and neither changes a merge's verdict. Two other readers can spare a build, THE PASSED CANDIDATE and
NO UNRESOLVED ATTEMPT, and both read THE WHOLE HISTORY instead. Artifact copying and its failure
policy belong to mergebuild.py (LOG RETENTION). Nothing trims the file.

THE WHOLE HISTORY (``_whole``), the one answer to which file holds this box's record of a repository,
whether it is the only one, and what is in it. It is that there is no such file, or its every line, or
not known, in words, and then nothing is spared: an unnecessary build is always acceptable. Not known:
the directory could not be listed; a file of the repository under another spelling, from before names
were in lower case, stands beside this one, or alone where this name does not open it; the file is not a
regular one or could not be opened or read; no state directory. A line that is no row (not UTF-8, not a
JSON object, no ``command``) could be a later attempt's, so it undoes every attempt before it.

THE ADVICE (``overrun_advice``). A re-run LIKELY REPEATS the overrun when an earlier run overran a
bound at least this high, or when the slowest pass took ``TIGHT`` or more of the bound: the bound is
then that close to the command's honest time, so load alone can put it over. Otherwise, with passes
on record, this overrun is out of line for the command; with none, nothing is known, and it says so.
It is advice in the refusal's words, never a gate: nothing refuses a re-run.

THE PASSED CANDIDATE (``passed``, #1723). A merge whose build passed and whose ``gh pr merge`` call
then failed is re-armed on the same head and base; the rebuild would test the same merge again, under
a merge commit that differs only by its timestamp. So the row of a merge's own build also names its
``candidate``, by content, and a build that passed gets a second row naming it (``settle``:
``retained`` true, no ``outcome``, so the timing reader skips it) once LOG RETENTION has completed:

    head         the PR's gated head commit
    base_tree    the TREE of the base's tip, so a base commit that changed no file is the same base
    merge_bases  every merge base of the two, space-separated: with the two above, all that a
                 command can diff each side by (mergebuild.py, THE COMMAND'S CONTRACT)
    tree         the merged tree, the one the command ran in
    base_ref     the PR's target branch name (``SHIP_PR_MERGE_BASE_REF``), so a pass for one branch
                 never stands for another branch at the same commit

Reuse is an allowlist of one case. Of the rows of THE WHOLE HISTORY that name that candidate
and this command's digest, the LATEST attempt is a ``passed`` first-build one (not a ``refresh``),
no more than ``REUSE_SECONDS`` old and not from the future; a ``retained`` row after it names that
same attempt, by its ``log_dir``; and that directory still holds a ``build.status`` of ``0``. Two
merges can interleave their rows, so a ``retained`` row confirms its own attempt only, never
outranking a later one. Anything else builds: a later failure, a refresh pass
(``SHIP_PR_MERGE_REFRESH=1``), a pass whose retention the merge refused, a legacy row, a line after
the attempt that does not decode (it could be a later attempt's), an unread file or stamp. The
boundary: an unnecessary rebuild is always acceptable, a wrong reuse never is. Removing the
``log_dir`` forces a rebuild. Not known here: an attempt whose own receipt could not be written.
The key names neither commit ids of the base nor what the command reads outside the tree (other
environment variables, the box's toolchain, a service), which the age bounds; and a pass is this
box's and this command's, so a ``recheck`` pass never stands for ``command``. A CI run that stands
in for a build (mergebuild.py, THE MERGE REF) leaves no row: it has no attempt on this box. Dry
runs (``merge-build``) and THE BASE ALONE name no candidate.

NO UNRESOLVED ATTEMPT (``unresolved``, #1726). Evidence from elsewhere stands in for a build only on
a positive answer that this box holds no unresolved attempt of that candidate and command: THE WHOLE
HISTORY is known, and either no started attempt of them is in it, with every line a row, or the latest
one is a first-build pass with only rows after it. An ``unstarted`` attempt resolves nothing, and a
``refresh`` pass cannot resolve an earlier failure (while a failed refresh still blocks). The boundary
is what the box recorded: a receipt whose write failed, and a row that names no candidate (one from
before #1723, or of a build whose key git did not give), are not attempts it can find.
"""

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Literal, cast

from ludics.prreview.budget import budget_dir

READ_BYTES = 64 * 1024
TIGHT = 0.8  # THE ADVICE: a slowest pass at this share of the bound or more leaves no room for load

REUSE_SECONDS = 86400  # THE PASSED CANDIDATE: an older pass builds again

type Outcome = Literal["passed", "overran"]
type Recorded = Outcome | Literal["failed", "unstarted"]


@dataclass(frozen=True)
class Row:
    outcome: Outcome
    seconds: int
    bound: int


@dataclass(frozen=True)
class Candidate:
    """THE PASSED CANDIDATE's key: what a merge build tested, by content and target branch."""

    head: str
    base_tree: str
    merge_bases: str
    tree: str
    base_ref: str = ""


@dataclass(frozen=True)
class Pass:
    """A recorded pass of a candidate: when, how long the command ran, and its retained attempt."""

    at: str
    seconds: int
    log_dir: str


def state_dir(env: Mapping[str, str]) -> str | None:
    """The shared root of merge-build receipts and artifacts, when state is enabled."""
    state = budget_dir(env)
    return os.path.join(state, "merge-builds") if state else None


def _path(repo: str) -> str | None:
    """The repository's receipt file, when both state and the repository are known. GitHub reads a
    repository's name in any case, so this is the one place that settles it."""
    state = state_dir(os.environ)
    return os.path.join(state, repo.lower().replace("/", "--") + ".jsonl") if state and repo else None


def _digest(command: str) -> str:
    return hashlib.sha256(command.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _row(line: str, digest: str) -> Row | None:
    """The line's row (the module's READER), or None."""
    try:
        decoded: Any = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(decoded, dict):
        return None
    fields = cast(dict[str, Any], decoded)
    outcome, seconds, bound = fields.get("outcome"), fields.get("seconds"), fields.get("bound")
    if fields.get("command") != digest or not isinstance(fields.get("at"), str):
        return None
    if type(seconds) is not int or type(bound) is not int or seconds < 0 or bound < 1:
        return None
    if outcome == "passed":
        return Row("passed", seconds, bound)
    if outcome == "overran":
        return Row("overran", seconds, bound)
    return None


def read(repo: str, command: str) -> list[Row]:
    """This command's rows on this box, oldest first (the module's READER)."""
    digest = _digest(command)
    return [row for line in _tail(repo) if (row := _row(line, digest))]


def _tail(repo: str) -> list[str]:
    """The receipt file's last ``READ_BYTES`` as lines, a cut first one dropped; none when unread. For
    timing advice only: THE WHOLE HISTORY is what can spare a build."""
    path = _path(repo)
    if path is None:
        return []
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(size - READ_BYTES, 0))
            data = handle.read(READ_BYTES)
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").split("\n")
    return lines[1:] if size > READ_BYTES else lines


def _whole(repo: str) -> list[str] | str:
    """THE WHOLE HISTORY: every line of the repository's one file (none when there is no file), or why
    they are not known. Every reader whose answer can spare a build asks this first."""
    path = _path(repo)
    if path is None:
        return "this box keeps no build history"
    folder, leaf = os.path.split(path)
    try:
        named = [name for name in os.listdir(folder) if name.lower() == leaf]
    except FileNotFoundError:
        return []
    except OSError as exc:
        return f"this box's build history could not be read ({folder}: {exc.strerror})"
    if not named:
        return []
    if len(named) > 1:
        return f"this box's build history is in more than one file ({', '.join(sorted(named))} in {folder})"
    try:
        if not os.path.isfile(path):
            return f"this box's build history could not be read ({named[0]} in {folder} is not {leaf}, a regular file)"
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        return f"this box's build history could not be read ({path}: {exc.strerror})"
    # Rows are ASCII: a byte that is not UTF-8 makes its line no row, not a row of another command.
    return ["not UTF-8" if "\ufffd" in line else line for line in data.decode("utf-8", "replace").split("\n")]


def _latest(lines: list[str], command: str, candidate: Candidate, *, started: bool = False) -> tuple[dict[str, Any], bool]:
    """The latest attempt of ``candidate`` in ``lines``, and whether a ``retained`` row settled it;
    empty when there is none, an ``unreadable`` outcome after a line that is no row (it could be a
    later attempt's). ``started``: attempts whose command never began are passed over."""
    digest, key = _digest(command), asdict(candidate)
    latest: dict[str, Any] = {}
    settled = False
    for line in lines:
        if not line:
            continue
        try:
            decoded: Any = json.loads(line)
        except (ValueError, RecursionError):
            decoded = None
        fields = cast(dict[str, Any], decoded) if isinstance(decoded, dict) else {}
        if not isinstance(fields.get("command"), str):
            latest, settled = {"outcome": "unreadable"}, False
            continue
        if fields.get("command") != digest or fields.get("candidate") != key:
            continue
        if fields.get("retained") is True:
            settled = settled or (bool(latest) and fields.get("log_dir") == latest.get("log_dir"))
        elif not started or fields.get("outcome") != "unstarted":
            if started and fields.get("refresh") is True and fields.get("outcome") == "passed":
                continue
            latest, settled = fields, False
    return latest, settled


def unresolved(repo: str, command: str, candidate: Candidate) -> str | None:
    """NO UNRESOLVED ATTEMPT: None when that is established, else why it is not, in words."""
    lines = _whole(repo)
    if isinstance(lines, str):
        return lines
    latest = _latest(lines, command, candidate, started=True)[0]
    if not latest or latest.get("outcome") == "passed":
        return None
    if latest.get("outcome") == "unreadable":
        return f"a line of this box's build history could not be read ({_path(repo)})"
    return f"this box's latest build of this very merge is recorded as {latest.get('outcome')}"


def passed(repo: str, command: str, candidate: Candidate) -> Pass | None:
    """The pass that stands for building ``candidate`` again (THE PASSED CANDIDATE), or None."""
    lines = _whole(repo)
    if isinstance(lines, str):
        return None
    latest, settled = _latest(lines, command, candidate)
    if not settled or latest.get("outcome") != "passed" or latest.get("refresh") is True:
        return None
    at, seconds, log_dir = latest.get("at"), latest.get("seconds"), latest.get("log_dir")
    if not isinstance(at, str) or type(seconds) is not int or not isinstance(log_dir, str):
        return None
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(at)).total_seconds()
        with open(os.path.join(log_dir, "build.status"), encoding="utf-8") as handle:
            status = handle.read().strip()
    except (OSError, ValueError, TypeError):  # TypeError: a stamp with no zone
        return None
    # `at` is cut to the second, so a row of this very second never reads as the future's.
    return Pass(at, seconds, log_dir) if 0 <= age <= REUSE_SECONDS and status == "0" else None


def record(repo: str, command: str, outcome: Recorded, seconds: int,
           bound: int, *, log_dir: str | None = None, candidate: Candidate | None = None,
           refresh: bool = False) -> None:
    """Append one row (the module's THE RECORD). ``candidate``: what a merge's own build tested
    (THE PASSED CANDIDATE). ``refresh``: True for a refresh run (``SHIP_PR_MERGE_REFRESH=1``),
    whose pass never stands for a first build."""
    _append(repo, command, {
        "outcome": outcome, "seconds": seconds, "bound": bound, "log_dir": log_dir,
        **({"candidate": asdict(candidate)} if candidate else {}),
        **({"refresh": True} if refresh else {}),
    })


def settle(repo: str, command: str, seconds: int, log_dir: str, candidate: Candidate) -> None:
    """The row that lets the pass of ``candidate`` at ``log_dir`` stand, written once its retention
    completed (THE PASSED CANDIDATE)."""
    _append(repo, command, {"retained": True, "seconds": seconds, "log_dir": log_dir, "candidate": asdict(candidate)})


def _append(repo: str, command: str, fields: dict[str, Any]) -> None:
    """One row, in one write; a failure is dropped."""
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    line = json.dumps({"at": at, "command": _digest(command), **fields})
    path = _path(repo)
    if path is None:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(descriptor, (line + "\n").encode("utf-8"))
        finally:
            os.close(descriptor)
    except OSError:
        pass


def overrun_advice(earlier: list[Row], bound: int, config_file: str) -> list[str]:
    """What the refusal says of an overrun of ``bound`` (the module's THE ADVICE): the record, then
    whether a re-run is likely to repeat it. ``earlier`` is the rows from before this overrun."""
    passes = [row.seconds for row in earlier if row.outcome == "passed"]
    overran = [row for row in earlier if row.outcome == "overran" and row.bound >= bound]
    raising = f"raise `timeout` in {config_file} on the default branch, to fit the slowest honest run"
    if not earlier:
        return [
            "No earlier build of this command is on record on this box, so whether a re-run repeats this overrun is",
            f"unknown. Read the output above before spending another {bound}s: if it was still working, {raising}.",
        ]
    slowest = max(passes, default=0)
    shown = f"{len(passes)} passed" + (f", slowest {slowest}s, last {passes[-1]}s" if passes else "")
    said = [f"Earlier builds of this command on this box: {shown}; {len(overran)} overran a bound of {bound}s or more."]
    if overran or slowest >= TIGHT * bound:
        why = [] if not overran else [f"{len(overran)} earlier overrun(s)"]
        why += [f"the slowest pass took {slowest * 100 // bound}% of the bound"] if slowest >= TIGHT * bound else []
        return [*said, f"A re-run will likely repeat this overrun ({' and '.join(why)}): do not re-run it as it stands;", f"{raising}."]
    if passes:
        return [
            *said,
            f"This overrun is out of line for the command (the slowest pass took {slowest * 100 // bound}% of the bound),",
            "unless it ran a heavier selection than those: the output above says how far it got. One re-run may pass;",
            f"a second overrun here will say to {raising}.",
        ]
    return [*said, "No pass is on record to compare it with, so whether a re-run repeats it is unknown."]

"""Merge's MEASUREMENT INPUTS gate (ludics#1695): a PR is not merged while it changes the declared
inputs of an active measurement or a passing result awaiting its owner (ludics#1741).

An exclusive measurement window protects its box, not what it measures: a PR merged mid-measurement
that changes the measured code leaves the measurement describing a tree that is no longer the base
(the InvarGenT wave re-measured for 3 1/2 hours). Assignment combines worker and coordinator ``inputs``,
path patterns kept on its execution-registry record (registry.py's THE MEASUREMENT'S INPUTS), and
``merge`` reads them before every attempt and every resend (merge.py's ``measurement_gate``).

WHAT IS READ -- the boundary, a fail-closed allowlist:
  - the anchor's registry, by its lease-free ``list`` action (active records plus concluded declarations, compact), shipped
    from this checkout's ``registry.py`` as TEXT -- never imported, its ``fcntl`` would end a merge
    on Git Bash before this gate could fail open. Only when the caller is a fleet box (its
    FLEET_LOCAL_BOX, or the hostname map's box, is in FLEET_BOXES) or names FLEET_ANCHOR itself:
    any other caller reads nothing, and merges as before (the default anchor would send every
    merge on every machine to ssh). Bounded by ``TIMEOUT`` seconds, read afresh on every call. ``merge``
    hands the one listing to assignedrun.py's gate too (ludics#1964).
  - candidates are measurements of this repository (case insensitive) with nonempty top-level
    ``inputs``. Every unconcluded one counts, even overdue. After conclusion only a ``pass`` with
    ``owner_branch`` can count, while a same-repository PR on the exact branch it awaits is open, and never one
    marked ``settings_only`` (ludics#1923: a changed input leaves the setting it chose usable).
  - owner reads: all pages of open pulls once, then all states by head for each absent branch
    with a live worker (an unconcluded standing reservation of this repository, wave and worker).
    Read only state, number, closed_at, head ref and both repositories. A closure at or after
    the measurement's creation (GitHub and anchor UTC, whole seconds) releases unless another
    PR is open. Earlier closures belong to a previous use of the branch. Without such a PR the
    hold lasts until the last standing reservation concludes. No board or process is read.
    The branch a result awaits is its ``measured_branch`` where the record has one, else its
    ``owner_branch``: a task's second PR may ship what was measured after its first one has closed.
  - only with a candidate still protected after the owner reads: THE PR'S OWN DIFFERENCE (below) from the live
    tip of its base branch, never from the PR's ``base.sha``, which GitHub leaves behind (ludics#2435), and
    the base's own changes since the merge base up to that same tip (``compare/<head>...<tip>``): its
    renames, to count where the merge carries the PR's edits. A list of those at GitHub's 300-file compare
    cap may be cut, which is UNKNOWN. The PR (``pulls/<n>``) is read before and after: the head SHA, which
    must be the gated head, the base ref, SHA and repository and the file count must be the same in both.
    A tip that moved meanwhile has it all read again, ``TIP_READS`` times at most, and is then UNKNOWN.
    Where the PR's own difference is cut at that cap or unread, a PR is not held for its size: GitHub's
    stored list (``pulls/<n>/files``, every page) stands in, whole. Its row count must be the PR's
    ``changed_files`` (counted before a rename's old name is added), at most GitHub's 3000-file listing
    cap. It compares with ``base.sha``, so of a PR that merged a later base in it names the base's files
    too, except one the PR put back as it was: what the base changed from ``base.sha`` to the merge base
    is added, and is UNKNOWN where that is cut or unread. Comparisons from two merge bases are UNKNOWN. Not covered:
    a base branch that was rewound, and several merge bases where GitHub names one both ways or does
    not answer the PR's own comparison.
    A PR's OWN candidate is dropped: its ``owner_branch`` (the branch the
    measuring task's PR ships, the coordinator's word, from ``wave prep``'s assign base) or its
    ``measured_branch`` (ludics#2379: the task's other branch, which held the measured commit when
    ``execution assign`` read it off the worker's own checkout, assign.py's THE MEASURED BRANCH) is the PR's
    head ref, and the PR's head and base repositories are the request's. No other identity counts:
    not a commit the PR contains (a PR stacked on the measuring branch contains it), not an issue.
  - a path matches a pattern when ``fnmatch.fnmatchcase`` matches the WHOLE repository-relative
    path (``*`` crossing ``/``, mergebuild.py's BUILD INPUTS grammar), a pattern ending in ``/``
    being that directory's every path (``bench/`` is ``bench/*``, never ``benchmark/x``). Every row
    counts, a deletion and both names of a PR-side rename included, and the new name a base-side
    rename gave a PR path (the merge carries the PR's edit of ``tools/run.py`` to the base's
    ``bench/run.py``). A hold names the path that matched, with the PR's own name beside it when
    a rename made them differ.

THE OUTCOMES. ``NotRead``: no fleet here (silent: no FLEET_ANCHOR, and this box's name -- as
FLEET_LOCAL_BOX or the hostname map gives it -- is not in FLEET_BOXES, decided before any other
setting is validated), or the registry could not be read -- a config refusal, a pin refusal, a nonzero exit (ssh's 255, the bound's 124), an answer that is not a JSON
array of objects; the merge goes on, saying so (FAIL OPEN: this protects a measurement, not the
default branch). An unread owner list (failed call, missing or malformed pages) warns and
skips only the concluded results dependent on that read. ``Clear``: no candidate, or none this PR touches. ``Held``: a candidate whose
inputs the PR changes; merge refuses (exit 1) unless ``--over-measurement``. ``Unknown``: a
candidate stands and the PR's files or the base's changes could not be established (unread,
unparsed, cut, moved during the read); merge refuses with exit 3 -- unknown is never disjoint (FAIL CLOSED).

NOT COVERED: web merges and direct pushes; a window opening between the last read and GitHub's
write; clock skew or branch reuse within one second; ownership changes after a read; a missing owner branch beyond conclusion. A leaked standing
reservation keeps the pre-PR hold until reconciled. A hand window without standing has no pre-PR hold.

THE OTHER READER. ``wave review`` (wavereview.py's MEASURED INPUTS, ludics#1761) asks of a CONCLUDED
measurement whether its declared inputs changed up to the reviewed head, with this module's
``measures``, ``matches`` and ``hits``, also used by execution assign for drift and conflicts (ludics#1828).
Both readers use ``unmatched`` for the exact-head warning.

THE COUNT (ludics#1923): before a window is taken, execution assign asks ``open_rows`` what this gate
would read of the wave's open PRs, and matches it with ``hits``. One path construction serves both, so
a PR counted is a PR held, and one the gate would call ``Unknown`` is said to be unestablished.

THE PR'S OWN DIFFERENCE (ludics#2412) is ``compare/<tip>...<head>``, from the merge base with the base's live
tip. GitHub does not work ``pulls/<n>/files`` out again when the base is merged into the branch, so that
list can give the PR what other PRs changed. ``own_rows`` reads it for THE EVIDENCE LIST (mergebuild.py),
``_merge_rows`` for the gate and THE COUNT above, with the base's renames.
"""

import fnmatch
import json
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from ludics import cli, proc
from ludics.fleetworker.config import (DEFAULT_BOXES, DEFAULT_HOSTNAME_MAP, Config, detect_local_box, load_config,
                                       pin_refusal, short_hostname)
from ludics.fleetworker.transport import PAYLOAD_ON_FD, REGISTRY_PY, far_argv, prelude, registry_command
from ludics.prreview.branchtip import FULL_SHA, REF_JQ
from ludics.prreview.core import (COMPARE_CAP, GhFailed, GhOk, GhSession, GhUnanswered, ListOk, ListUnparsed, api_list,
                                  json_stream)
from ludics.prreview.fleetpath import fleet_worker_path
from ludics.prreview.shtext import encode_ref

TIMEOUT = 20
FILES_CAP = 3000  # GitHub lists at most this many of a PR's files
TIP_READS = 3  # the gate's reads against the base's tip, when other merges keep moving it
_SHOWN = 5


@dataclass(frozen=True)
class NotRead:
    """No registry was read: ``why`` is empty when this caller is no fleet box (nothing to say)."""

    why: str


@dataclass(frozen=True)
class Clear:
    """No candidate stands against the PR; ``owned`` the request ids it was let through as its own."""

    owned: tuple[str, ...] = ()
    unread: tuple[str, ...] = ()


@dataclass(frozen=True)
class Hold:
    """One candidate the PR changes: its record, and per path the merge changes that matched, ``(the
    matching path, the pattern, the PR's own name for it)`` -- the last differs only by a rename."""

    record: dict[str, Any]
    hits: tuple[tuple[str, str, str], ...]
    owner_pr: int | None = None


@dataclass(frozen=True)
class Held:
    holds: tuple[Hold, ...]
    unread: tuple[str, ...] = ()


@dataclass(frozen=True)
class Unknown:
    why: str
    unread: tuple[str, ...] = ()


@dataclass(frozen=True)
class OwnRows:
    """The names the PR itself changes, a row a file. ``stored`` is empty when they are its difference from
    the base's tip, else why they are GitHub's stored list, which can be as old as the base the PR was opened on."""

    rows: list[tuple[str, ...]]
    stored: str = ""


type Outcome = NotRead | Clear | Held | Unknown


def text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def on_the_fleet(env: Mapping[str, str]) -> bool:
    """Whether this caller reads the registry (THE OUTCOMES): it names FLEET_ANCHOR, or its box is a
    FLEET_BOXES entry -- read as load_config reads them, before any other setting is validated, so a
    malformed one is said, never taken for an off-fleet caller."""
    if env.get("FLEET_ANCHOR"):
        return True
    box = env["FLEET_LOCAL_BOX"] if "FLEET_LOCAL_BOX" in env else detect_local_box(
        env.get("FLEET_HOSTNAME_MAP") or DEFAULT_HOSTNAME_MAP, short_hostname())
    return bool(box) and box in (env.get("FLEET_BOXES") or DEFAULT_BOXES).split()


def fleet_config(env: Mapping[str, str]) -> Config | NotRead:
    """The fleet configuration when this caller is to read the registry (WHAT IS READ), else why not."""
    if not on_the_fleet(env):
        return NotRead("")
    try:
        cfg = load_config(str(fleet_worker_path()), env)
    except cli.Exit as exc:
        return NotRead(f"the fleet configuration was refused ({exc.message})")
    if why := pin_refusal(cfg):
        return NotRead(why)
    return cfg


def read_records(env: Mapping[str, str]) -> list[dict[str, Any]] | NotRead:
    """The anchor's active records and concluded input declarations (compact), or why they were not read."""
    cfg = fleet_config(env)
    if isinstance(cfg, NotRead):
        return cfg
    anchor = shlex.quote(cfg.anchor)
    try:
        with open(REGISTRY_PY, encoding="utf-8") as f:
            source = f.read()
    except OSError as exc:
        return NotRead(f"this checkout's registry program could not be read ({exc.strerror})")
    payload = json.dumps({"active": True, "inputs": True, "compact": True}, separators=(",", ":"))
    try:
        script = prelude(cfg, cfg.anchor) + "shift 3\n" + registry_command(source, payload)
        argv = far_argv(cfg, cfg.anchor, ["EXECUTION", "x", "x", "list", "x", "x", PAYLOAD_ON_FD, cfg.boxes, cfg.slots])
    except cli.Exit as exc:  # the transport's BoxRefused: an anchor word it will not hand ssh
        return NotRead(f"the anchor {anchor} was refused by the transport ({exc.message})")
    try:
        done = proc.run_tool(argv[0], argv[1:], stdin=script.encode("utf-8", "surrogateescape"), timeout=TIMEOUT)
    except OSError as exc:
        return NotRead(f"the registry on {anchor} could not be asked ({exc.strerror})")
    if done.rc != 0:
        last = next((line for line in reversed(done.stderr.splitlines()) if line.strip()), "")
        how = (f"did not answer in {TIMEOUT}s" if done.rc == 124 else
               "was not reached (ssh exit 255)" if done.rc == 255 else f"answered exit {done.rc}")
        return NotRead(f"the registry on {anchor} {how}{f': {last.strip()}' if last else ''}")
    try:
        decoded: Any = json.loads(done.stdout)
    except ValueError:
        decoded = None
    if not isinstance(decoded, list) or not all(isinstance(r, dict) for r in cast(list[Any], decoded)):
        return NotRead(f"the registry on {anchor} answered something that is not a JSON array of records")
    return cast(list[dict[str, Any]], decoded)


def measures(record: dict[str, Any], repo: str) -> bool:
    """Is it a measurement of ``repo``, letter case aside."""
    request = record.get("request")
    if not isinstance(request, dict):
        return False
    fields = cast(dict[str, Any], request)
    repository = fields.get("repository")
    return fields.get("kind") == "measurement" and isinstance(repository, str) and repository.lower() == repo.lower()


def candidates(records: list[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """The records whose inputs a PR to ``repo`` must not change (WHAT IS READ)."""
    return [record for record in records if measures(record, repo) and isinstance(record.get("inputs"), list)
            and record["inputs"] and (record.get("state") != "concluded"
                                     or (record.get("verdict") == "pass" and record.get("owner_branch")
                                         and record.get("settings_only") is not True))]


def matches(name: str, pattern: str) -> bool:
    """One path against one declared pattern (WHAT IS READ: the whole path, a trailing ``/`` a directory)."""
    return fnmatch.fnmatchcase(name, pattern + "*" if pattern.endswith("/") else pattern)


def unmatched(names: list[str], inputs: list[str]) -> list[str]:
    """A result can carry to another head only if every pattern names a measured file."""
    return [pattern for pattern in inputs if not any(matches(name, pattern) for name in names)]


def hits(rows: list[tuple[str, ...]], inputs: list[Any]) -> tuple[tuple[str, str, str], ...]:
    """Each PR file (by any of its names, the PR's own first) with the name and the first declared
    pattern that matched: ``(matched name, pattern, the PR's name)``."""
    found: list[tuple[str, str, str]] = []
    patterns = [p for p in inputs if isinstance(p, str) and p]
    for names in rows:
        hit = next(((n, p) for n in names for p in patterns if matches(n, p)), None)
        if hit is not None:
            found.append((hit[0], hit[1], names[0]))
    return tuple(found)


def awaited(record: dict[str, Any]) -> Any:
    """The branch whose PR ships what was measured, which a passing result awaits (WHAT IS READ)."""
    return record.get("measured_branch") or record.get("owner_branch")


def owns(record: dict[str, Any], pr: dict[str, Any]) -> bool:
    """Is the PR the measuring task's own (WHAT IS READ), from either of its branches."""
    return any(ships(record, pr, record.get(key)) for key in ("owner_branch", "measured_branch"))


def ships(record: dict[str, Any], pr: dict[str, Any], branch: Any) -> bool:
    """Is the PR's head ref ``branch``, and its head and base repositories the request's."""
    request = cast(dict[str, Any], record.get("request") or {})
    repo = request.get("repository")
    if not (isinstance(branch, str) and branch and isinstance(repo, str)):
        return False
    head = cast(dict[str, Any], pr.get("head") or {})
    base = cast(dict[str, Any], pr.get("base") or {})
    head_repo = cast(dict[str, Any], head.get("repo") or {}).get("full_name")
    base_repo = cast(dict[str, Any], base.get("repo") or {}).get("full_name")
    return (head.get("ref") == branch and isinstance(head_repo, str) and head_repo.lower() == repo.lower()
            and isinstance(base_repo, str) and base_repo.lower() == repo.lower())


def _owner_pulls(session: GhSession, repo: str, branch: str = "") -> list[dict[str, Any]] | str:
    """Unlike api_list, require a page even for an empty history: only [] means no PR yet."""
    query = f"state=all&head={repo.split('/')[0]}:{encode_ref(branch)}" if branch else "state=open"
    result = session.retry("read", ["api", "--paginate", f"repos/{repo}/pulls?{query}&per_page=100"])
    if not isinstance(result, GhOk):
        return session.err_line() or "no answer"
    pages = json_stream(result.stdout)
    if not pages or not all(isinstance(page, list) for page in pages):
        return "expected paginated PR lists"
    pulls: list[dict[str, Any]] = []
    for page in cast(list[list[Any]], pages):
        for item in page:
            if not isinstance(item, dict):
                return "expected a PR object"
            pull = cast(dict[str, Any], item)
            if (pull.get("state") not in ("open", "closed") or (not branch and pull["state"] != "open")
                    or type(pull.get("number")) is not int or pull["number"] <= 0):
                return "invalid PR state or number"
            for side in ("head", "base"):
                end = pull.get(side)
                if not isinstance(end, dict):
                    return f"missing PR {side}"
                fields = cast(dict[str, Any], end)
                if side == "head" and not (isinstance(fields.get("ref"), str) and fields["ref"]):
                    return "missing PR head ref"
                if side == "head" and "repo" in fields and fields["repo"] is None:
                    continue  # a deleted fork cannot own a measurement of this repository
                origin = fields.get("repo")
                if not isinstance(origin, dict) or not isinstance(cast(dict[str, Any], origin).get("full_name"), str):
                    return f"missing PR {side} repository"
            pulls.append(pull)
    return pulls


def _awaiting(session: GhSession, repo: str, records: list[dict[str, Any]], passed: list[dict[str, Any]]
              ) -> tuple[dict[str, int | None], tuple[str, ...]]:
    """Held request IDs, mapped to the open PR or None before opening, and fail-open warnings."""
    if not passed:
        return {}, ()
    opened = _owner_pulls(session, repo)
    if isinstance(opened, str):
        return {}, (f"skipping concluded measurements of {repo}: open PRs unread ({opened})",)
    live = {(r["request"]["wave"], r["request"]["worker"]) for r in records
            if r.get("state") != "concluded" and r["request"].get("standing") is True
            and r["request"]["repository"].lower() == repo.lower()}
    pending: dict[str, int | None] = {}
    warnings: list[str] = []
    history: dict[str, list[dict[str, Any]] | str] = {}
    for record in passed:
        branch = awaited(record)
        rid = describe_id(record)
        if owner := next((p for p in opened if ships(record, p, branch)), None):
            pending[rid] = owner["number"]
            continue
        request = record["request"]
        if (request["wave"], request["worker"]) not in live:
            continue
        if branch not in history:
            history[branch] = _owner_pulls(session, repo, branch)
        rows = history[branch]
        if isinstance(rows, str):
            warnings.append(f"skipping concluded measurement {describe_id(record)}: {shlex.quote(branch)} PRs unread ({rows})")
            continue
        matching = [p for p in rows if ships(record, p, branch)]
        if owner := next((p for p in matching if p["state"] == "open"), None):
            pending[rid] = owner["number"]  # opened between the two reads
            continue
        if matching:
            # GitHub timestamps closures to the second. A previous use of this branch cannot
            # release a new worker's measurement before it opens its own PR.
            try:
                created = datetime.fromisoformat(record["created_at"]).replace(microsecond=0)
                if any(datetime.fromisoformat(p["closed_at"]) >= created for p in matching):
                    continue
            except (KeyError, TypeError, ValueError):
                warnings.append(f"skipping concluded measurement {rid}: unread PR closure or measurement creation time")
                continue
        pending[rid] = None
    return pending, tuple(warnings)


def _identity(pr: dict[str, Any]) -> tuple[Any, ...]:
    head = cast(dict[str, Any], pr.get("head") or {})
    base = cast(dict[str, Any], pr.get("base") or {})
    return (head.get("sha"), base.get("ref"), base.get("sha"), cast(dict[str, Any], base.get("repo") or {}).get("full_name"),
            pr.get("changed_files"))


def read_pr(session: GhSession, repo: str, num: str) -> dict[str, Any] | str:
    result = session.retry("read", ["api", f"repos/{repo}/pulls/{num}"])
    match result:
        case GhOk(stdout=out):
            try:
                decoded: Any = json.loads(out)
            except ValueError:
                return "the PR's read did not parse"
            return cast(dict[str, Any], decoded) if isinstance(decoded, dict) else "the PR's read is not an object"
        case GhUnanswered() | GhFailed():
            return f"the PR could not be read ({session.err_line() or 'no answer'})"
        case _:
            return "the PR could not be read"


def _names(items: list[Any]) -> list[tuple[str, ...]] | None:
    """Each file's names, both of a rename, or None when a row names no file."""
    rows: list[tuple[str, ...]] = []
    for item in items:
        name = cast(dict[str, Any], item).get("filename") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name:
            return None
        previous = cast(dict[str, Any], item).get("previous_filename")
        rows.append((name, previous) if isinstance(previous, str) and previous else (name,))
    return rows


def _read_rows(session: GhSession, repo: str, num: str) -> list[tuple[str, ...]] | str:
    result = api_list(session, f"pulls/{num}/files?per_page=100", repo)
    match result:
        case ListOk(items=items):
            rows = _names(items)
            return "a row of the PR's files names no file" if rows is None else rows
        case ListUnparsed():
            return "the PR's files did not parse"
        case GhUnanswered() | GhFailed():
            return f"the PR's files could not be read ({session.err_line() or 'no answer'})"


def _read_base_renames(session: GhSession, repo: str, head: str, tip: str) -> tuple[dict[str, str], str] | str:
    """The base's renames since the merge base up to ``tip``, old name to new (WHAT IS READ), with that merge
    base, or why unknown."""
    result = session.retry("read", ["api", f"repos/{repo}/compare/{head}...{tip}", "--jq",
                                    '{n: (.files | length), r: [.files[] | select(.status == "renamed")'
                                    ' | [.previous_filename, .filename]], m: .merge_base_commit.sha}'])
    match result:
        case GhOk(stdout=out):
            try:
                decoded: Any = json.loads(out)
            except ValueError:
                return "the base's compare did not parse"
        case GhUnanswered() | GhFailed():
            return f"the base's changes could not be read ({session.err_line() or 'no answer'})"
        case _:
            return "the base's changes could not be read"
    doc = cast(dict[str, Any], decoded) if isinstance(decoded, dict) else {}
    count, pairs = doc.get("n"), doc.get("r")
    if not isinstance(count, int) or isinstance(count, bool) or not isinstance(pairs, list):
        return "the base's compare is not a file list"
    if count >= COMPARE_CAP:
        return (f"the base changed {count} files since the merge base, where GitHub's compare may cut its list;"
                " merging the base into the PR's branch shortens it")
    moved: dict[str, str] = {}
    for pair in cast(list[Any], pairs):
        old, new = (cast(list[Any], pair) + [None, None])[:2] if isinstance(pair, list) else (None, None)
        if not (isinstance(old, str) and old and isinstance(new, str) and new):
            return "a rename in the base's compare names no file"
        moved[old] = new
    fork = doc.get("m")
    return (moved, fork) if isinstance(fork, str) and FULL_SHA.fullmatch(fork) else "the base's compare names no merge base"


def _other_head(pr: dict[str, Any], head: str) -> str:
    """Why the PR read ``pr`` is not at the gated ``head``, or ''."""
    pr_head = cast(dict[str, Any], pr.get("head") or {}).get("sha")
    return "" if pr_head == head else f"the PR's head is {text(pr_head)}, not the gated {head}"


def _file_count(pr: dict[str, Any], head: str) -> int | str:
    """How many files the PR read ``pr`` says it changes at ``head``, or why its list cannot be whole."""
    if why := _other_head(pr, head):
        return why
    count = pr.get("changed_files")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        return "the PR's read gives no changed_files count"
    if count > FILES_CAP:
        return f"the PR changes {count} files, and GitHub lists at most {FILES_CAP}"
    return count


def _base_tip(session: GhSession, repo: str, pr: dict[str, Any]) -> str:
    """The live tip of the PR's base branch, or '' when it was not read. The PR's ``base.sha`` is as old as
    its stored list."""
    base = cast(dict[str, Any], pr.get("base") or {}).get("ref")
    if not isinstance(base, str) or not base:
        return ""
    read = session.retry("read", ["api", f"repos/{repo}/git/ref/heads/{encode_ref(base)}", "--jq", REF_JQ])
    tip = read.stdout.strip() if isinstance(read, GhOk) else ""
    return tip if FULL_SHA.fullmatch(tip) else ""


def _own_difference(session: GhSession, repo: str, tip: str, head: str) -> tuple[list[tuple[str, ...]] | str, str]:
    """The files that differ between ``head`` and its merge base with ``tip``, or why they are unknown, and that
    merge base, of a cut list too ('' when no answer names it)."""
    if not tip:
        return "the tip of its base could not be read", ""
    result = session.retry("read", ["api", f"repos/{repo}/compare/{tip}...{head}?per_page=1"])
    if not isinstance(result, GhOk):
        return "its comparison with the base's tip could not be read", ""
    try:
        doc: Any = json.loads(result.stdout)
    except ValueError:
        doc = None
    items = cast(dict[str, Any], doc).get("files") if isinstance(doc, dict) else None
    rows = _names(cast(list[Any], items)) if isinstance(items, list) else None
    if rows is None:
        return "its comparison with the base's tip is not a file list", ""
    named = cast(dict[str, Any], cast(dict[str, Any], doc).get("merge_base_commit") or {}).get("sha")
    fork = named if isinstance(named, str) else ""
    if len(rows) >= COMPARE_CAP:
        return f"its comparison with the base's tip lists {len(rows)} files, where GitHub may cut it", fork
    return rows, fork


def refresh_advice(repo: str, num: str) -> str:
    """The way out of a stored list as old as the base the PR was opened on."""
    return ("GitHub's stored file list of a PR can name what the base changed, where the base was merged into the branch."
            f" Changing the PR's base refreshes it at the same head: `gh pr edit {num} --repo {repo} --base <another"
            " branch at the base's tip>`, then `--base` with the base again")


def own_rows(session: GhSession, repo: str, num: str, head: str) -> OwnRows | str:
    """THE PR'S OWN DIFFERENCE at ``head``, or why it could not be established. The comparison runs from the
    merge base to ``head``, so its 300-file cap counts the PR's files, never the base's. Where it is cut or
    unread, the stored list stands, whole, since a cut one could hide a path that owes evidence. A PR or a
    base's tip that moved meanwhile is a reason: the comparison was with another base than the merge's, and
    the stored list need not name what the new one makes the PR's. A move after these reads is not ruled
    out: ``merge`` pins ``head``, and reads this again at each attempt."""
    pr = read_pr(session, repo, num)
    if isinstance(pr, str):
        return pr
    if why := _other_head(pr, head):
        return why
    tip = _base_tip(session, repo, pr)
    own, _ = _own_difference(session, repo, tip, head)
    if not isinstance(own, str):
        after = read_pr(session, repo, num)
        if isinstance(after, str):
            return after
        if _identity(after) != _identity(pr) or _base_tip(session, repo, after) != tip:
            return "the PR's head or base, or its base's tip, moved or was not read again while the two were compared"
        return OwnRows(own)
    count = _file_count(pr, head)
    if isinstance(count, str):
        return f"{count}, and {own}. {refresh_advice(repo, num)}"
    rows = _read_rows(session, repo, num)
    if isinstance(rows, str):
        return rows
    return _unmoved(session, repo, num, pr, rows, count) or OwnRows(rows, own)


def _unmoved(session: GhSession, repo: str, num: str, before: dict[str, Any], rows: list[tuple[str, ...]], count: int) -> str:
    """Why ``rows`` may not be the whole list of the PR read as ``before``, or ''. The pages are separate
    reads, so a retarget between two of them can hide a path and keep the count: the PR is read again."""
    after = read_pr(session, repo, num)
    if isinstance(after, str):
        return after
    if _identity(after) != _identity(before):
        return "the PR's head, base or file count moved while its files were read"
    return f"GitHub listed {len(rows)} of the PR's {count} changed files" if len(rows) != count else ""


def _merge_rows(session: GhSession, repo: str, num: str, head: str, before: dict[str, Any]) -> list[tuple[str, ...]] | str:
    """Every name the merge of ``repo#num`` at ``head`` changes, a row a file for ``hits`` (WHAT IS READ),
    or why they could not be established. ``before`` is the PR as read first."""
    if why := _other_head(before, head):
        return why
    for _ in range(TIP_READS):
        tip = _base_tip(session, repo, before)
        if not tip:
            return "the tip of the PR's base could not be read"
        rows = _rows_onto(session, repo, num, head, before, tip)
        if isinstance(rows, str) or _base_tip(session, repo, before) == tip:
            return rows
    return "the tip of the PR's base moved, or was not read again, each time the two were compared"


def _rows_onto(session: GhSession, repo: str, num: str, head: str, before: dict[str, Any], tip: str) -> list[tuple[str, ...]] | str:
    """``_merge_rows`` for the base at ``tip``: the PR's files and the base's renames, both against it."""
    base = _read_base_renames(session, repo, head, tip)
    if isinstance(base, str):
        return base
    moved, fork = base
    own, seen = _own_difference(session, repo, tip, head)
    if seen and seen != fork:
        return ("GitHub compared the PR and its base from two merge bases; merging the base into the PR's branch"
                " leaves one")
    if isinstance(own, str):
        rows = _stored_rows(session, repo, num, head, before, fork, own)
        if isinstance(rows, str):
            return rows
    else:
        rows = own
        after = read_pr(session, repo, num)
        if isinstance(after, str):
            return after
        if _identity(after) != _identity(before):
            return "the PR's head, base or file count moved while its files were read"
    return [(*names, *(moved[n] for n in names if n in moved and moved[n] not in names)) for names in rows]


def _stored_rows(session: GhSession, repo: str, num: str, head: str, before: dict[str, Any], fork: str, own: str
                 ) -> list[tuple[str, ...]] | str:
    """GitHub's stored list of the PR, whole, where its own difference is unknown for the reason ``own``, with
    what the base changed from the list's ``base.sha`` to ``fork``, the merge base (WHAT IS READ)."""
    count = _file_count(before, head)
    if isinstance(count, str):
        return f"{count}, and {own}"
    rows = _read_rows(session, repo, num)
    if isinstance(rows, str):
        return rows
    base_sha = cast(dict[str, Any], before.get("base") or {}).get("sha")
    if not isinstance(base_sha, str) or not base_sha:
        return "the PR's read names no base SHA"
    since: list[tuple[str, ...]] = []
    if fork != base_sha:
        changed = _own_difference(session, repo, base_sha, fork)[0]
        if isinstance(changed, str):
            return (f"{own}, and what its base changed after {base_sha[:8]}, which GitHub's stored list of the PR compares"
                    f" with, could not be established. {refresh_advice(repo, num)}")
        since = changed
    return _unmoved(session, repo, num, before, rows, count) or list(dict.fromkeys([*rows, *since]))


def open_rows(session: GhSession, repo: str, branches: set[str]) -> dict[int, list[tuple[str, ...]] | str] | str:
    """THE COUNT: by number, what the gate would read of each open PR of ``repo`` from one of its own
    ``branches``, or why that one could not be established; one string when the listing was not read."""
    opened = _owner_pulls(session, repo)
    if isinstance(opened, str):
        return opened
    found: dict[int, list[tuple[str, ...]] | str] = {}
    for pull in opened:
        origin = cast(dict[str, Any], pull["head"].get("repo") or {}).get("full_name")
        if pull["head"]["ref"] not in branches or not isinstance(origin, str) or origin.lower() != repo.lower():
            continue
        num = str(pull["number"])
        before = read_pr(session, repo, num)
        found[pull["number"]] = before if isinstance(before, str) else _merge_rows(
            session, repo, num, text(cast(dict[str, Any], before.get("head") or {}).get("sha")), before)
    return found


def gate(session: GhSession, repo: str, num: str, head: str, records: list[dict[str, Any]] | NotRead) -> Outcome:
    """THE OUTCOMES (see the module docstring) for ``repo#num`` at the gated ``head``, from the listing
    ``read_records`` answered, which merge reads once for this gate and assignedrun.py's."""
    if isinstance(records, NotRead):
        return records
    standing = candidates(records, repo)
    # A historical pass alone must never make a failed gated-PR read refuse a merge.
    pending, unread = _awaiting(session, repo, records, [r for r in standing if r.get("state") == "concluded"])
    standing = [r for r in standing if r.get("state") != "concluded" or describe_id(r) in pending]
    if not standing:
        return Clear(unread=unread)
    before = read_pr(session, repo, num)
    if isinstance(before, str):
        return Unknown(before, unread)
    owned = tuple(describe_id(r) for r in standing if owns(r, before))
    standing = [r for r in standing if not owns(r, before)]
    if not standing:
        return Clear(owned, unread)
    rows = _merge_rows(session, repo, num, head, before)
    if isinstance(rows, str):
        return Unknown(rows, unread)
    held = tuple(Hold(r, found, pending.get(describe_id(r))) for r in standing
                 if (found := hits(rows, cast(list[Any], r["inputs"]))))
    return Held(held, unread) if held else Clear(owned, unread)


def describe(record: dict[str, Any], owner_pr: int | None = None) -> str:
    """One record as a refusal names it: what, whose, where, and when it is due."""
    request = cast(dict[str, Any], record.get("request") or {})
    what = "measurement window" if record.get("window") is True else "measurement"
    for_what = text(request.get("issue") or request.get("purpose") or "?")
    due = record.get("deadline_at")
    left = record.get("deadline_left")
    end = ("no deadline recorded" if not isinstance(due, str) else
           f"due to conclude by {due}" + (" (overdue)" if isinstance(left, (int, float)) and not isinstance(left, bool) and left <= 0 else ""))
    if record.get("state") == "concluded":
        branch = shlex.quote(awaited(record))
        end = (f"owner PR #{owner_pr} on {branch} is open" if owner_pr else
               f"awaiting the first PR on {branch} while the worker holds standing reservations")
    return (f"{what} {text(record.get('request_id'))} (wave {text(request.get('wave'))}, worker"
            f" {text(request.get('worker'))} for {for_what}; on {text(request.get('execution_host'))};"
            f" {text(record.get('state'))}; {end})")


def said(hold: Hold) -> str:
    """A hold as one clause: the record, then the paths that matched with their patterns (and the
    PR's own name for one a rename moved)."""
    shown = ", ".join(f"{shlex.quote(path)} ({shlex.quote(pattern)}"
                      + (f"; the PR's {shlex.quote(own)}" if own != path else "") + ")"
                      for path, pattern, own in hold.hits[:_SHOWN])
    more = f" and {len(hold.hits) - _SHOWN} more" if len(hold.hits) > _SHOWN else ""
    return f"{describe(hold.record, hold.owner_pr)} declares inputs this PR changes: {shown}{more}"


def unmentioned(text: str) -> str:
    """Generated text made mention-safe for a posted body: a word joiner after every ``@``, so no
    file name, purpose or id read from GitHub or the registry can summon a reviewer (reply.py's
    ``mention_refusal``, which the posted body still passes)."""
    return text.replace("@", "@\u2060")


def describe_id(record: dict[str, Any]) -> str:
    return text(record.get("request_id"))

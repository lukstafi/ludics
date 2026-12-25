"""``gate``: the point-in-time check before a native worker's dispatch -- lease (the target
repository in the caller's) and halt on the anchor, the target's base CI, and the lease and halt again (fleet-worker.sh's ``cmd_gate``,
``base_gate``, ``base_checker``, ``integration_records``).

Not a reservation: it reads, and a refusal blocks the dispatch. The base verdict is ship-pr's
``pr-review.sh base``, run on the coordinator (where gh is authenticated), found from this
checkout's physical root. Its clocks are pinned here so the ceiling cannot drift from them
(ludics-lite#175): the ceiling is the absence grace plus one poll interval.

``launch`` reads the same gate, with the commit it fetched as ``expected``: the target branch's
tip must still be that commit once the verdict is in, or the worker would start from a base the
verdict never judged. The launch read is always a fresh snapshot (``--wait=0 --snapshot``),
so a coordinator holding the branch's observer cannot refuse it. Pending and unknown still
refuse dispatch; no earlier caller's verdict is trusted or reused.

The read passes ``--advisory-red <file>`` (ludics-lite#651): a workflow red only in jobs the
repository's own ``.github/ship-pr-advisory-checks`` names is the checker's to take out of the
verdict, and at a green it writes those jobs to the file; the gate prints one ``ADVISORY-RED``
line per job when it admits. The file is read as an allowlist: at a green, a JSON array of
objects whose ``job`` is a non-empty string and whose ``sha`` is 40 lower-case hex, and nothing
else -- an empty, unwritten or malformed file refuses the gate.

``execution integration-records`` (ludics-lite#811) prints the same records, so the coordinator's
last-green reads (issue-wave's references/integration-loop.md, *On a red at the tip* and *The GPU
integration loop*) take the gate's selection rather than a hand-written second one: a read of the
listing, never a write.

THE COVERING TIP (ludics#941). ``integration-records ... --covering <sha>`` prints one row, the pass
that first covered the landing <sha> (one full SHA, a commit on the first-parent chain of the
repository's default branch, where the loops' tips are): of the passes the same options list, those
at <sha> or a later commit of that chain, the one concluded first. The row is that record's, and its
last column is the run that executed, ``<box>:<run directory>``. A credited pass (tiprun.py, THE
CREDIT) keeps its own tip, id and time, has ``credit:<citation>`` in the column before the last, and
names there the execution it cites. A record of a handle in no ``bg-run:`` form has that handle. The chain is GitHub's (``compare``, every page), so
neither clocks nor the records' order decide what a tip covers. A pull request's own head is on no
such chain unless it was fast-forwarded: name the commit that landed it. Exit 1, printing no row, says that no pass
covers <sha> or that <sha> is no landing there, stderr saying which; 3 that the registry or GitHub
was not read. It says which commit's tree the run judged, not that what <sha> changed is still there.

SINGLE READ (#1154). ``gate --no-wait`` gives the base checker ``--wait=0 --snapshot``:
the waiting gate's admission checks, with no polling pause and no base observer claim. It may read beside the coordinator's waiting
observer, as any one-shot ``base`` does; it never becomes a second polling observer. No saved gate verdict
file is reused, regardless of its SHA, age or writer: the checker reads GitHub and the current
integration records under the ordinary policy. A pending refusal returns exit 4 (not this
tick); other base refusals return 1. Ordinary gate refusals retain exit 1. This option
cannot be combined with ``--wait`` (which would make a second polling loop).

THE WAIT (#872). ``gate --wait <seconds>`` reads the base again after a refusal the next read may
lift, until a read passes, a refusal that no later read lifts arrives, or the deadline runs out.
Through a merge burst nearly every first read was refused for minutes and passed on a re-read, and
coordinators retried around the gate by hand (wave-20261110-ocannl's ``gate-retry.sh``).
BOUNDARY, a fail-closed allowlist of the refusals it waits on, each told by an exit status or by
which refusal the gate itself made, never by reading prose:
  - the checker's exit 4, NO VERDICT (``prreview/base.py``: nothing judged the tip yet -- a tip
    run in flight, the tip inside the window its first run may still appear in, no interim yet,
    or its own ``--wait`` ceiling reached); and
  - the gate's own refusal of a green after an integration record concluded during each of its
    two reads (its words: "re-run the gate").
Every other refusal ends the wait at once: a red (exit 1, the triage override applying as
without ``--wait``), UNKNOWN (exit 3: a read the verdict rests on failed, and re-reading through
a quota hold would only spend it), a usage or configuration exit, any other exit, an unreadable
registry, a file the gate could not stage or read, a moved tip, and the lease or halt (the
anchor's read, unreachable included). Some exit-4 shapes never lift by waiting (no workflow
ever ran, the newest 100 runs judge nothing); those run to the deadline, never green. The halt
and lease are read before every pause, so a halt recorded during a read ends the wait without
another pause, and once more after the passing read, as without ``--wait``. Between reads the
gate pauses ``FLEET_GATE_REREAD_INTERVAL`` seconds (default the checker's poll interval, 60).
THE DEADLINE counts from the gate's start and bounds when a RE-read may START (the first read is
the plain gate's, always made): none starts at or after it -- a re-read the pause would put there
is not made, and the gate refuses then, before the deadline; the clock is read again after the
pause, so a late wake refuses too -- and a read under way at it runs to its own ceiling (one
``BASE_WAIT``, two with the integration re-read), so the gate can return that much past the
deadline. Expiry is a refusal, exit 1, whose line names the last read's reason: the checker's
verdict line (the first line of its report that begins with the target), or the gate's own
refusal line when it has none.
``launch --wait`` and ``launch --batch <file> --wait`` run the same loop (``read_until``) over the
launch's snapshot reads against its fetched base, its deadline counted from its first base read
and the launch's lease-and-halt read as the fence (workers.py's THE BATCH); a tip that moves past
that base during the wait is a refusal, not a wait.
"""

import json
import os
import shlex
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from typing import Any, NamedTuple, cast

from ludics import cli, proc
from ludics.integrationlegs import NAME as LEG_NAME
from ludics.fleetworker.config import Config
from ludics.fleetworker.execution import field, gh_timeout, listing, record_of, records_of
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import anchor_gate, pinned_red_reason
from ludics.fleetworker.revision import REPOSITORY
from ludics.fleetworker.transport import err, run, substitution

BASE_ABSENT_GRACE = 300
BASE_POLL_INTERVAL = 60
BASE_WAIT = BASE_ABSENT_GRACE + BASE_POLL_INTERVAL

# Gate policy and bounds are not inherited from an unrelated ship-pr operation; connection, auth,
# state paths and review-only settings are kept.
UNSET_FOR_CHECKER = (
    "SHIP_PR_ADVISORY_CHECKS",
    "SHIP_PR_TEST_SOURCE_ONLY",
    "SHIP_PR_CHECKS_WAIT",
    "SHIP_PR_CHECKS_HEARTBEAT",
    "SHIP_PR_API_ATTEMPTS",
    "SHIP_PR_API_BACKOFF",
)


def _checker_env(cfg: Config) -> dict[str, str]:
    env = {k: v for k, v in cfg.env.items() if k not in UNSET_FOR_CHECKER}
    env["SHIP_PR_BASE_ABSENT_GRACE"] = str(BASE_ABSENT_GRACE)
    env["SHIP_PR_CHECKS_INTERVAL"] = str(BASE_POLL_INTERVAL)
    return env


def base_checker(cfg: Config, argv: list[str]) -> tuple[int, str]:
    """Run the checker with the gate's own policy, its stdout on our stderr once it returns (its
    progress lines are stderr, and stream), and returned as well: its exit and its report."""
    done = run(argv, env=_checker_env(cfg), capture=True)
    sys.stderr.write(done.out)
    sys.stderr.flush()
    return done.rc, done.out


def verdict_line(report: str, target: str) -> str:
    """The checker's verdict line, for a refusal to name: the first line of its report that begins
    with ``<target> ``, or "" when none does. A line to show, never one to classify by."""
    return next((line for line in report.splitlines() if line.startswith(f"{target} ")), "")


def base_checker_read(cfg: Config, argv: list[str]) -> str | None:
    """Run the checker with the gate's own policy for what it prints: ``$(base_checker ...)``,
    None when it failed."""
    done = run(argv, env=_checker_env(cfg), capture=True)
    return substitution(done.out) if done.rc == 0 else None


def uri(text: str) -> str:
    """jq's ``@uri``: every byte outside ``[A-Za-z0-9-_.~]`` percent-encoded, upper-case hex."""
    return urllib.parse.quote(text.encode("utf-8", "surrogateescape"), safe="-_.~")


def _ascii_downcase(text: str) -> str:
    return text.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))


def _tsv(fields: list[str]) -> str:
    """jq's ``@tsv``."""
    escaped = [f.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r") for f in fields]
    return "\t".join(escaped)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _loop_run(r: dict[str, Any], repo: str) -> bool:
    """A coordinator's loop run that judged the repository: concluded, pass or fail (or, an
    integration leg's, timeout: a leg that did not finish is a red one) at an exact observed SHA, a non-standing correctness run of transport ``coordinator``, the repository
    compared without case."""
    sha = r.get("observed_sha")
    return bool(
        r.get("state") == "concluded"
        and r.get("verdict") in (("pass", "fail", "timeout") if "integration_leg" in r else ("pass", "fail"))
        and field(r, "request", "transport") == "coordinator"
        and field(r, "request", "kind") == "correctness"
        and isinstance(field(r, "request", "repository"), str)
        and _ascii_downcase(field(r, "request", "repository")) == _ascii_downcase(repo)
        and field(r, "request", "standing") in (None, False)
        and isinstance(sha, str)
        and re.fullmatch(r"[0-9a-f]{40}", sha)
    )


def _row(r: dict[str, Any]) -> str:
    leg = [_text(r["integration_leg"]), _text(field(r, "request", "execution_host"))] if "integration_leg" in r else []
    return _tsv([_text(r.get("observed_sha")), _text(r.get("verdict")), _text(r.get("request_id")), _text(r.get("updated_at")), *leg])


def loop_records(records: list[dict[str, Any]], repo: str, backend: str = "") -> list[dict[str, Any]]:
    """The cc loop's records for the repository: a loop run (``_loop_run``) marked
    ``"integration": true``. With ``backend``, the GPU loop's records of that backend instead
    (ludics-lite#811): a loop run whose record carries ``"pinned_backend": "<backend>"``
    (registry.py, THE BACKEND MARK), never an unmarked one, whatever its purpose says, and that ran
    the loop's full command (ludics#1158, registry.py THE LOOP'S COVERAGE): ``"full_loop": true``,
    or no ``full_loop`` at all, a record written before the field, which the header shows was a
    full run. A ``false`` one, a targeted rerun, is no row of the backend's, whatever its verdict."""
    return [
        r for r in records
        if (r.get("pinned_backend") == backend and r.get("full_loop", True) is True
            if backend else field(r, "request", "integration") is True)
        and _loop_run(r, repo)
    ]  # fmt: skip


def integration_rows(records: list[dict[str, Any]], repo: str) -> str:
    """The registry's INTEGRATION RECORDS for the repository (ludics-lite#401), the cc loop's
    (``loop_records``): one ``<sha>\\t<verdict>\\t<request id>\\t<concluded at>`` row each, an integration
    leg's with ``\\t<leg>\\t<box>`` after it (registry.py, THE INTEGRATION LEG)."""
    return "\n".join(_row(r) for r in loop_records(records, repo))


def registry_records(cfg: Config) -> list[dict[str, Any]] | None:
    """The registry's records, or None when it could not be read."""
    done = listing(cfg)
    return records_of(done.out) if done.rc == 0 else None


def integration_records(cfg: Config, repo: str) -> str | None:
    """The rows, or None when the registry could not be read (which refuses the gate: a failed
    record there would outrank a green PR head)."""
    records = registry_records(cfg)
    return None if records is None else integration_rows(records, repo)


def executed(r: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    """THE COVERING TIP's last columns: the pass's citation where it is a credit, then its run."""
    handle = _text(r.get("handle"))
    if "credit" not in r:
        return [handle.removeprefix("bg-run:")]
    citation = handle.removeprefix("credit:")  # <box>:<dir> itself, or this loop's executed pass
    cited = None if ":" in citation else record_of(records, citation)
    return [handle, _text(cited.get("handle")).removeprefix("bg-run:") if cited else citation]


RECORDS_USAGE = "execution integration-records <owner/repo> [--verdict pass|fail] [--pinned-backend <backend> | --leg <leg>] [--shas] [--covering <sha>]"


def github(path: str, query: str, timeout: float) -> list[str] | str:
    """The lines ``gh api <path> -q <query>`` prints, or why there are none (the tests' seam)."""
    done = proc.run_tool("gh", ["api", "--hostname", "github.com", path, "-q", query], stdin=subprocess.DEVNULL, timeout=timeout)
    if done.rc == 0:
        return done.stdout.splitlines()
    return (done.stderr.strip().splitlines() or [f"gh exit {done.rc}"])[-1].strip()


def landings_from(repo: str, sha: str, timeout: float) -> set[str] | None | str:
    """THE COVERING TIP's chain: ``sha`` and every later commit on the first-parent chain of the default
    branch, None when ``sha`` is not on it, or what could not be read."""
    head = github(f"repos/{repo}/commits/HEAD", ".sha", timeout)
    if isinstance(head, str) or len(head) != 1:
        return f"the head of {repo}: {head}"
    parents: dict[str, str] = {}  # each commit the head has and sha has not, with its first parent
    page, total = 1, 1
    while len(parents) < total:
        # One pinned head for every page: a branch that moves between two would shift the pages.
        read = github(f"repos/{repo}/compare/{sha}...{head[0]}?per_page=100&page={page}",
                      '.status, .total_commits, (.commits[] | "\\(.sha) \\(.parents[0].sha // "")")', timeout)
        if isinstance(read, str) or len(read) < 2 or not read[1].isdigit():
            return f"what {repo} landed since {sha}: {read}"
        status, total, held = read[0], int(read[1]), len(parents)
        if status in ("behind", "diverged"):
            return None
        parents.update((commit, parent) for commit, _, parent in (line.partition(" ") for line in read[2:]))
        if len(parents) == held and held < total:
            return f"what {repo} landed since {sha}: GitHub listed {held} of {total} commits"
        page += 1
    chain, at = {sha}, head[0]
    while at in parents:
        chain.add(at)
        at = parents[at]
    return chain if at == sha else None


def cmd_integration_records(cfg: Config, args: list[str]) -> int:
    """``execution integration-records`` (ludics-lite#811): the rows the base gate reads, printed, so
    a last-green read takes the gate's own selection instead of a second, hand-written one. A read:
    no lease, no write. ``--verdict`` keeps one verdict's rows, ``--pinned-backend`` reads the GPU
    loop's full-loop records of that backend instead of the cc loop's (``loop_records``), and ``--shas`` prints the SHA column
    alone, one per line, the shape ``pr-review.sh base --last-green <red> --greens`` reads. ``--leg``
    keeps one integration leg's rows. ``--shas`` over legs' records without it is refused: a commit one
    leg passed is no green, and the column would not say which leg that was. So is ``--covering``
    (THE COVERING TIP), which keeps one pass.

    Exit 0 with the rows (none is an empty output), 2 usage, 3 when the registry could not be read:
    unknown, never an empty list, so a caller saving the output first cannot take an unread
    registry for no candidates."""
    if not args or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args[0]):
        die(RECORDS_USAGE)
    repo, rest = args[0], args[1:]
    verdict, backend, leg, shas, covering = "", "", "", False, ""
    while rest:
        arg, rest = rest[0], rest[1:]
        if arg == "--shas":
            shas = True
        elif arg == "--verdict" and rest and rest[0] in ("pass", "fail"):
            verdict, rest = rest[0], rest[1:]
        elif arg == "--pinned-backend" and rest and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", rest[0]):
            backend, rest = rest[0], rest[1:]
        elif arg == "--leg" and rest and LEG_NAME.fullmatch(rest[0]):
            leg, rest = rest[0], rest[1:]
        elif arg == "--covering" and rest and re.fullmatch(r"[0-9a-f]{40}", rest[0]):
            covering, rest = rest[0], rest[1:]
        else:
            die(RECORDS_USAGE)
    if (backend and leg) or (covering and verdict == "fail"):
        die(RECORDS_USAGE)
    verdict = "pass" if covering else verdict
    records = registry_records(cfg)
    if records is None:
        err(f"EXECUTION INTEGRATION-RECORDS: the registry on {cfg.anchor} could not be read; unknown, not empty")
        return 3
    kept = [r for r in loop_records(records, repo, backend)
            if (not verdict or r.get("verdict") == verdict) and (not leg or r.get("integration_leg") == leg)]
    if (shas or covering) and not leg and (legs := sorted({_text(r["integration_leg"]) for r in kept if "integration_leg" in r})):
        die(f"execution integration-records: {'--covering' if covering else '--shas'} over the records of integration legs {', '.join(legs)}:"
            " name one with --leg (a commit one leg passed is not green)")
    if covering:
        chain = landings_from(repo, covering, gh_timeout(cfg))
        if isinstance(chain, str):
            err(f"EXECUTION INTEGRATION-RECORDS: {chain}; whether a pass covers {covering} is unknown")
            return 3
        kept = sorted((r for r in kept if r.get("observed_sha") in (chain or ())), key=lambda r: _text(r.get("updated_at")))[:1]
        if not kept:
            err(f"EXECUTION INTEGRATION-RECORDS: no pass covers {covering} in {repo} yet" if chain else
                f"EXECUTION INTEGRATION-RECORDS: {covering} is no landing on {repo}'s default branch (its first-parent"
                " chain): name the commit that landed it there")
            return 1
        if not shas:
            cli.emit(_row(kept[0]) + "\t" + _tsv(executed(kept[0], records)))
            return 0
    cli.emit("\n".join(_text(r.get("observed_sha")) if shas else _row(r) for r in kept))
    return 0


def stage_records(rows: str) -> str | None:
    """The rows in a scratch file, whole, or None (and no file): an empty or cut file is valid
    input to the checker, and a record lost in the write would let a green head stand for a failed tip."""
    path = ""
    try:
        descriptor, path = tempfile.mkstemp(prefix="fw-integration.", dir=os.environ.get("TMPDIR") or "/tmp")
        with os.fdopen(descriptor, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(rows + "\n")
        return path
    except OSError:
        if path:
            _remove(path)
        return None


def advisory_red_jobs(text: str) -> list[tuple[str, str]] | None:
    """The checker's ``--advisory-red`` file at a green: ``(job, sha)`` per job it took out of the
    verdict, ``[]`` for none, or None for anything that is not that array (the module's
    allowlist), which refuses the gate."""
    try:
        doc: object = json.loads(text)
    except ValueError:
        return None
    if not isinstance(doc, list):
        return None
    jobs: list[tuple[str, str]] = []
    for row in cast(list[object], doc):
        if not isinstance(row, dict):
            return None
        fields = cast(dict[object, object], row)
        job, sha = fields.get("job"), fields.get("sha")
        if not (isinstance(job, str) and job and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)):
            return None
        jobs.append((job, sha))
    return jobs


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except OSError:
        return None


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def checker_read(cfg: Config, helper: str, target: str, branch: str, where: str, rows: str, *, no_wait: bool = False) -> tuple[int, str | None, str] | None:
    """One read of the checker over the records ``rows``: its exit, its --advisory-red file's
    text and its report, or None (having refused) when a file it needs could not be staged. The ordinary base read
    may carry an older green while the tip is running: --wait, bounded by the derived ceiling, and
    --interim (ludics-lite#308), which names a green PR head meanwhile. And --advisory-red
    (ludics-lite#651): the repository's own advisory file decides a red that is only in jobs it
    names, and the checker writes those jobs to this file at a green."""
    advisory = stage_records("")
    if advisory is None:
        err(f"BASE REFUSED: {where}: cannot stage the checker's advisory-red file; dispatch blocked")
        return None
    argv = [helper, "--repo", target, "base"] + ([branch] if branch else []) + [f"--wait={0 if no_wait else BASE_WAIT}", "--interim"]
    if no_wait:
        argv += ["--snapshot"]
    argv += ["--advisory-red", advisory]
    records = ""
    if rows:
        staged = stage_records(rows)
        if staged is None:
            _remove(advisory)
            err(f"BASE REFUSED: {where}: cannot stage the integration records; dispatch blocked")
            return None
        records = staged
        argv += ["--integration-records", records]
    rc, report = base_checker(cfg, argv)
    if records:
        _remove(records)
    text = _read(advisory)
    _remove(advisory)
    return rc, text, report


class Read(NamedTuple):
    """One base read: ``rc`` 0 the base may be built on, 1 refused (its line already on stderr);
    ``pending`` a refusal of the module's BOUNDARY allowlist (THE WAIT), which a later read may
    lift; ``why`` the refusal's reason, for the line that ends a wait."""

    rc: int
    pending: bool = False
    why: str = ""
    overridden: bool = False  # a red verdict admitted by --allow-red-base (BASE TRIAGE OVERRIDE)


def _refused(line: str, *, pending: bool = False, why: str = "") -> Read:
    err(line)
    return Read(1, pending, why or line)


def target_or_die(target: str) -> None:
    """The base gate's usage error (2) for a ``--target-repo`` that is not an owner/repo."""
    if not REPOSITORY.fullmatch(target):
        die("base gate: --target-repo <owner/repo> required")


def branch_or_die(branch: str) -> None:
    """The base gate's usage error (2) for a ``--base-branch`` no branch can have."""
    if branch.startswith("-") or "\n" in branch:
        die("base gate: invalid --base-branch")


def base_read(cfg: Config, target: str, branch: str, force: bool, reason: str, expected: str = "", *, no_wait: bool = False) -> Read:
    """``base_gate``'s read, with whether its refusal is one a later read may lift; a usage error
    dies (2)."""
    target_or_die(target)
    if reason and not force:
        die("base gate: --allow-red-base requires --force for a triage worker")
    branch_or_die(branch)
    helper = os.path.join(cfg.checkout, "ship-pr", "scripts", "pr-review.sh")
    if not (os.path.exists(helper) and os.access(helper, os.X_OK)):
        return _refused(f"BASE REFUSED: coordinator base checker missing: {helper}")
    where = f"{target} {branch or 'default branch'}"
    rows = integration_records(cfg, target)
    if rows is None:
        return _refused(
            f"BASE REFUSED: {where}: the execution registry could not be read, so whether an integration"
            " record judges its tip is unknown; dispatch blocked"
        )
    rc = 0
    report = ""
    admitted: list[tuple[str, str]] = []
    # The records were a snapshot, and the read can wait minutes: a green is taken only over the
    # records it was given (review round 6 of #401). With integration loops running a record often
    # concludes during a read, and the answer was always the same re-run (#982: several launches of
    # one wave, a read taking two minutes), so the gate makes that re-run itself, once, over the
    # records as they now stand. Any other verdict of the first read stands: only a green read
    # over an outdated snapshot is read again.
    for attempt in (1, 2):
        read = checker_read(cfg, helper, target, branch, where, rows, no_wait=no_wait)
        if read is None:
            return Read(1)
        rc, text, report = read
        if rc != 0:
            break
        later = integration_records(cfg, target)
        if later is None:
            return _refused(f"BASE REFUSED: {where}: the execution registry could not be re-read after the verdict; dispatch blocked")
        if later != rows:
            if attempt == 1:
                err(f"BASE: {where}: an integration record concluded during the read; reading once more over it")
                rows = later
                continue
            return _refused(
                f"BASE REFUSED: {where}: an integration record for it concluded during the read, and another"
                " during the one more read the gate makes; neither verdict saw them all; re-run the gate",
                pending=True,
            )
        jobs = advisory_red_jobs(text) if text is not None else None
        if jobs is None:
            return _refused(
                f"BASE REFUSED: {where}: the checker's green came without a readable advisory-red record"
                " (its --advisory-red file is empty, unwritten or malformed); dispatch blocked"
            )
        admitted = jobs
        break
    overridden = rc == 1 and force and bool(reason)
    if overridden:
        err(f"BASE TRIAGE OVERRIDE: {where}: {reason}")
        rc = 0
    def moved(tip: str) -> str:
        # Each value interpolated once: a branch may hold braces (``release-{candidate}``).
        return f"BASE REFUSED: {target} {branch} moved or differs from fetched base {expected} (now {tip}); dispatch blocked"

    if rc != 0:
        if rc == 4 and expected:
            # A NO VERDICT on a tip past the launch's fetched base is no wait (gate.py's header): no
            # later verdict is for the base it fetched. A tip that cannot be read leaves it pending.
            tip = base_checker_read(cfg, [helper, "--repo", target, "retry", "--read", "api", f"repos/{target}/commits/{uri(branch)}", "--jq", ".sha"])
            if tip is not None and re.fullmatch(r"[0-9a-f]{40}", tip) and tip != expected:
                return _refused(moved(tip))
        # Exit 4 is the checker's NO VERDICT, the one exit a later read may turn (THE WAIT).
        return _refused(
            f"BASE REFUSED: {where} (base checker exit {rc}); dispatch blocked",
            pending=rc == 4,
            why=verdict_line(report, target),
        )
    if expected:
        tip = base_checker_read(cfg, [helper, "--repo", target, "retry", "--read", "api", f"repos/{target}/commits/{uri(branch)}", "--jq", ".sha"])
        if tip is None:
            return _refused(f"BASE REFUSED: cannot confirm {target} {branch} after verdict")
        if not re.fullmatch(r"[0-9a-f]{40}", tip):
            return _refused("BASE REFUSED: invalid target tip")
        if tip != expected:
            return _refused(moved(tip))
    for job, sha in admitted:
        err(f"ADVISORY-RED: {shlex.quote(job)} at {sha}; launching")
    return Read(0, overridden=overridden)


def base_gate(cfg: Config, target: str, branch: str, force: bool, reason: str, expected: str = "") -> int:
    """0 the base may be built on, 1 refused (its line on stderr); a usage error dies (2). With
    ``expected`` (launch's fetched base), the branch's tip must still be that commit.
    Always a fresh snapshot: launch must coexist with the coordinator's waiting observer,
    even when called directly rather than after the driver's own gate read."""
    return base_check(cfg, target, branch, force, reason, expected).rc


def base_check(cfg: Config, target: str, branch: str, force: bool, reason: str, expected: str = "") -> Read:
    """``base_gate``'s read whole: launch reads ``overridden`` off it (a triage owner's launch admitted
    on its red-base override starts only under that halt: workers.py's --triage-halt)."""
    return base_read(cfg, target, branch, force, reason, expected, no_wait=True)


GATE_USAGE = ("gate: expected --target-repo <owner/repo> [--base-branch <branch>] [--wait <seconds> | --no-wait]"
              " [--force [--allow-red-base <reason> [--triage-halt <halt id>]]]")
REREAD = "FLEET_GATE_REREAD_INTERVAL"


def reread_pause(cfg: Config, verb: str) -> int:
    """THE WAIT's pause between reads: ``FLEET_GATE_REREAD_INTERVAL`` seconds, default the checker's
    poll interval; anything but a whole number is the ``verb``'s usage error (2)."""
    interval = cfg.env.get(REREAD) or str(BASE_POLL_INTERVAL)
    if not re.fullmatch(r"[0-9]{1,6}", interval):
        die(f"{verb}: {REREAD} must be a whole number of seconds")
    return int(interval)


def read_until(read_once: Callable[[], Read], fence: Callable[[], int], wait: int, pause: int, started: float,
               verb: str, label: str, where: str) -> Read:
    """THE WAIT's loop, ``gate``'s and ``launch``'s (workers.py's THE BATCH): ``read_once`` until a
    read passes, or refuses with no ``wait`` or outside the BOUNDARY allowlist (that read returned
    whole), the ``fence`` (the halt and the lease, read before every pause) refuses (``Read(<its
    exit>)``), or THE DEADLINE, ``wait`` seconds from ``started``, leaves no re-read to start
    (``Read(1)``, its line naming the last read's reason). Its lines open with ``verb`` and
    ``label`` (``GATE WAIT native-worker``)."""
    reads = 0
    while True:
        read = read_once()
        reads += 1
        if read.rc == 0 or not (wait and read.pending):
            return read
        # The halt and the lease before every pause (THE WAIT): a halt never waits out a deadline.
        rc = fence()
        if rc != 0:
            return Read(rc)
        # No re-read starts at or past the deadline: not one the pause would put there, and not one
        # a late wake from the pause would (review round 1), so the clock is read on both sides.
        left = started + wait - time.monotonic()
        if left > pause:
            err(
                f"{verb} WAIT {label}: {where}: read {reads} refused for now ({read.why}); reading again"
                f" in {pause}s, {left:.0f}s of --wait {wait} left"
            )
            time.sleep(pause)
        if left <= pause or time.monotonic() >= started + wait:
            err(
                f"{verb} REFUSED {label}: {where}: --wait {wait}s ran out after {reads} read(s);"
                f" the last refused: {read.why}"
            )
            return Read(1)


def cmd_gate(cfg: Config, args: list[str]) -> int:
    started = time.monotonic()
    force, target, branch, reason, wait = False, "", "", "", 0
    triage_halt = ""  # waveprep.py's THE TRIAGE OWNER: the halt a native owner was appointed under
    no_wait = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--allow-red-base":
            if i + 1 >= len(args) or not re.search(r"[^ \t\n\r\f\v]", args[i + 1]):
                die("base gate: --allow-red-base requires a triage reason")
            reason = args[i + 1]
            i += 1
        elif arg == "--force":
            force = True
        elif arg == "--triage-halt":
            if i + 1 >= len(args) or not args[i + 1].strip():
                die("gate: --triage-halt <the halt's id> required")
            triage_halt = args[i + 1]
            i += 1
        elif arg == "--no-wait":
            no_wait = True
        elif arg == "--wait":
            if i + 1 >= len(args) or not re.fullmatch(r"[1-9][0-9]{0,6}", args[i + 1]):
                die("gate: --wait takes a whole number of seconds, 1 to 9999999")
            wait = int(args[i + 1])
            i += 1
        elif arg in ("--target-repo", "--base-branch"):
            if i + 1 >= len(args) or not args[i + 1]:
                die(f"gate: expected value for {arg}")
            if arg == "--target-repo":
                target = args[i + 1]
            else:
                branch = args[i + 1]
            i += 1
        else:
            die(GATE_USAGE)
        i += 1
    if no_wait and wait:
        die("gate: --no-wait cannot be combined with --wait")
    if triage_halt and not (force and reason):
        die("gate: --triage-halt is a triage owner's, with --force --allow-red-base <reason>")
    # base_read's usage error, before the lease is read: the anchor gate would refuse a malformed
    # target as a lease refusal (1), which a --wait loop around the gate may take as retryable.
    target_or_die(target)
    # A triage owner's halt gates admit only the halt it was appointed under, and its red base only
    # while that halt stands (registry.py's THE APPOINTED TRIAGE); --force lifts no other halt.
    halt_force = force and not triage_halt
    pause = reread_pause(cfg, "gate")
    rc = anchor_gate(cfg, "GATE", "native-worker", halt_force, repo=target, triage_halt=triage_halt, cotenancy=True)
    if rc != 0:
        return rc
    if triage_halt:
        reason = pinned_red_reason(cfg, "GATE", "native-worker", triage_halt, reason)
    read = read_until(
        lambda: base_read(cfg, target, branch, force, reason, no_wait=no_wait),
        lambda: anchor_gate(cfg, "GATE", "native-worker", halt_force, repo=target, triage_halt=triage_halt, cotenancy=True),
        wait, pause, started, "GATE", "native-worker", f"{target} {branch or 'default branch'}",
    )
    if read.rc != 0:
        return 4 if no_wait and read.pending else read.rc
    # A red base admitted on the triage's override is admitted only under that halt, still standing.
    return anchor_gate(cfg, "GATE", "native-worker", halt_force, repo=target, triage_halt=triage_halt,
                       strict=read.overridden, cotenancy=True)

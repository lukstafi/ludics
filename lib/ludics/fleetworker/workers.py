"""The CLI worker's life: ``launch``, ``attach``, ``status``, ``log``, ``unstick``, ``close`` and ``ls``
(fleet-worker.sh's ``cmd_launch``, ``cmd_attach``, ``cmd_status``, ``cmd_log``, ``cmd_unstick``,
``cmd_close``, ``cmd_ls``).

``--result-file <local path>`` opts into a JSON object with worker, host, session and
worktree. Only the remote result stdout is written there; human output is on stderr.
The file is written only after start succeeds. It is evidence of startup, not readiness;
on a missing/malformed result reconcile status and reservations before retrying.

``--status <local path>`` (ludics#1290) writes one JSON object atomically as ``launch``'s
last act on every non-usage exit (never on usage exit 2): ``{"exit", "host", "worker",
"outcome"}``, where ``outcome`` is one of ``LAUNCH_OUTCOMES``:
  - ``pre-start``: refused or failed before any standing reservation was created and before
    any spawn was issued (including an initial or pre-preparation lease gate refusal, and a
    standing ``execution run`` lease refusal before registry mutation; in the ``execution run``
    case a clean prepared worktree at prep's base may already exist on the host, which step 3
    of the next ``wave launch`` reuses);
  - ``not-started``: a standing reservation was created and cleanly concluded ``not-launched``;
  - ``reserved``: a standing reservation was created and could not be concluded (for example,
    post-reservation lease loss or a failed ``not-launched`` conclusion);
  - ``started``: worker startup succeeded (and ``--result-file``, if requested, was written);
  - ``uncertain``: any other outcome whose reservation or startup state is not proven.
A failure to write ``--status`` prints a ``LAUNCH STATUS NOTE`` on stderr and leaves the exit
status unchanged. Callers read ``--status`` fail-closed and never infer pre-start from prose.

A CLI worker is a detached tmux session on its box with its record under the box's
``$STATE/workers/<name>/`` (fleet-worker.sh's header has the model, the two kinds and their
states). Every read and every change of a record is the far side's (``ludics.fleetworker.farside``),
run on the box; this module is the near side: the command line, the lease and halt fences on the
anchor, the preflight and base gate in front of a launch, the staging of every prompt as a FILE
(issue prose is full of backticks and $() a shell would expand before the model saw them), and the
retry of an ``attach`` whose box dropped off the network -- the worker runs on regardless.

Every verb that changes a worker -- ``launch``, ``unstick``, ``close`` -- requires a lease;
``launch`` also refuses a ``--target-repo`` outside it, and while halted (``--force`` admits the
one triage worker). ``launch`` records that repository in the worker's meta (``target_repo``), and
``unstick`` and ``close`` read it back first, so only the lease holding it may intervene in the
worker (ludics#1459); a record from before the field is admitted by any lease. A box that does
not answer is ``<VERB> UNREACHABLE ...``, exit 4, never a verdict about the worker.

THE BATCH (#872). ``launch --batch <file> [--wait <seconds>]`` launches several workers on one base
verdict: twelve sequential launches each paid the preflight and the gate read. The file is one JSON
array of launches, each the argument list one ``launch`` takes (``["<box>", "<name>", <option>...,
"--", <CLI arg>...]``), read fail-closed (``read_batch``), and every launch parsed (``parse_spec``)
and checked before anything is asked of a box or the anchor: its box word, the base read's own
usage checks (``--target-repo``, the base branch), and RECOGNISED FORMS (closed), a fail-closed
allowlist: a worker name is ``[A-Za-z0-9._-]`` (``valid_name``) and no two are equal
ASCII-lowercased; a ``--status`` or ``--result-file`` has no ``..``, is written into an existing
directory, resolved once and given to its writers so resolved, its supplied basename
``[A-Za-z0-9._-]`` and no symbolic link (anything else refuses), and no output equals another
ASCII-lowercased within its directory's identity, or is the same existing file (dev, inode) as
another output or as any input (the batch file, a brief, a payload) (``resolve_output``,
``file_identity``). BOUNDARY, what is read once for the batch and
what stays each launch's:
  - once: the first lease-and-halt read; the preflight per box (by fleet name), probe mode, probe
    CLI args and ``--no-cross`` (``preflight_key``); the fetch per box, checkout and ``--base``;
    and the base gate, one read (re-read under ``--wait``, gate.py's THE WAIT) against the one
    commit the fetches resolved. So the launches share what that verdict is read for
    (``Spec.gate_key``): ``--target-repo`` and the base branch; and their fetched bases resolve to
    one commit. A batch that differs in the first is a usage error before anything is read; one
    that differs in the second is refused before the gate is read.
  - each launch's: the last lease-and-halt fence before anything is written, the preparation, the
    brief, the standing reservation, the start, its ``--status`` and ``--result-file``, and its
    outcome. A launch refused there leaves the others to start.
Until the gate admits the batch nothing of any launch has started, so a refusal up to and including
it refuses the batch whole: one ``LAUNCH BATCH REFUSED <label>: nothing launched (exit <n>)`` line
after the refusal's own, and every launch's ``--status`` ``pre-start`` with that exit. A forced
launch (``--force``, ``--allow-red-base``: the one triage worker, its red base and its halt)
launches alone. Exit, once admitted: 0 every launch started; 4 when any launch's recorded outcome
is ``uncertain``; else the first launch's refusal. A ``LAUNCH BATCH`` line on stderr counts what
started and names each launch that did not.

PLAN ONLY (#872). ``launch ... --plan-only`` starts a plan-first worker, which edits nothing before
its ``GO_IMPLEMENT <sha>`` (issue-wave/SKILL.md, *Wave mode*), so the base gate is read at GO (``gate``) and
not here: a ``BASE GATE DEFERRED`` line on stderr names that command. BOUNDARY:
  - only the base-gate read is skipped. The lease and halt fences, the preflight, the fetch and pin,
    the ownership checks, the reservation and the start are every launch's; a halt still refuses.
  - the record keeps ``startup_head``, the commit the checkout was at when the worker started, read
    on the box as the last step before the start (farside.LAUNCH_START): a reused worktree or a
    ``--cwd`` need not be at the fetched pin. A checkout with no readable HEAD starts nothing. The
    LAUNCHED line and the ``--result-file`` object carry it too. It says nothing of uncommitted
    edits, or of a process outside the fleet that moves HEAD afterwards; a resume leaves it as it is.
  - refused with it, before anything is asked: ``--wait`` (no gate read to wait for) and ``--force``,
    ``--allow-red-base``, ``--triage-halt`` (a triage owner acts now); and the ``--target-repo`` and
    ``--base-branch`` the skipped read would refuse. A batch is all plan-only or none of it, and a
    plan-only one may start from several commits, since no verdict judges one tip for it.
  - that the gate passes before GO is the coordinator's to see to, as for a native worker: no verb
    refuses a GO sent without it.
"""

import json
import os
import re
import shlex
import stat
import time
from dataclasses import dataclass
from typing import Any, cast

from ludics import cli
from ludics.fleetworker import farside, tally, tiprun
from ludics.fleetworker.config import Config, fetch_timeout_s, short_hostname
from ludics.fleetworker.gate import Read, base_check, branch_or_die, read_until, reread_pause, target_or_die
from ludics.fleetworker.identity import die, gen_uuid
from ludics.fleetworker.lease import LEASE_LOST_STATUS, anchor_gate, lost_status, pinned_red_reason
from ludics.fleetworker.preflight import knob, run_preflight, siblings_of
from ludics.fleetworker.revision import REPOSITORY
from ludics.fleetworker.transport import check_box, err, fleet_name, is_local, prelude, put_file, run_on, substitution
from ludics.fleetworker.wavebrief import write_atomically

_NAME = re.compile(r"[A-Za-z0-9._-]+")
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGITS = re.compile(r"[0-9]+")

LAUNCH_OUTCOMES = ("pre-start", "not-started", "reserved", "started", "uncertain")


def write_status_file(path: str, fields: dict[str, Any], note_prefix: str) -> None:
    """Atomically write a JSON status file; a write failure emits a NOTE and never changes the exit."""
    payload = json.dumps(fields, ensure_ascii=False) + "\n"
    try:
        write_atomically(path, payload)
    except OSError as exc:
        err(f"{note_prefix}: cannot write {shlex.quote(path)} ({exc.strerror}): {payload.rstrip()}")


def read_status_file(path: str, expected: dict[str, Any], outcomes: tuple[str, ...]) -> dict[str, Any] | None:
    """Read a JSON status file fail-closed: exact key set, matching expected fields, known outcome."""
    try:
        with open(path, encoding="utf-8") as f:
            data: Any = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    st = cast(dict[str, Any], data)
    if (set(st) != {*expected, "outcome"}
            or st["outcome"] not in outcomes
            or any(type(st[key]) is not type(val) or st[key] != val for key, val in expected.items())):
        return None
    return st


def write_launch_status(path: str, rc: int, host: str, worker: str, outcome: str) -> None:
    """Write ``launch --status`` atomically; a write failure is a NOTE and never changes the exit."""
    write_status_file(path, {"exit": rc, "host": host, "worker": worker, "outcome": outcome},
                      f"LAUNCH STATUS NOTE {host}/{worker}")


def read_launch_status(path: str, rc: int, host: str, worker: str) -> dict[str, Any] | None:
    """Read ``launch --status`` fail-closed: exact schema, matching exit/host/worker, known outcome."""
    return read_status_file(path, {"exit": rc, "host": host, "worker": worker}, LAUNCH_OUTCOMES)


def valid_name(name: str) -> bool:
    """A worker name: [A-Za-z0-9._-]+, and no leading dot -- a `*` glob (the fleet inventory) would
    not see such a record."""
    return bool(_NAME.fullmatch(name)) and not name.startswith(".")


def feeder_wait_ok(cfg: Config) -> bool:
    """The run.sh feeder bound, checked by the commands that write one: a whole number of seconds,
    above zero (a zero bound would refuse every CLI whose feeder took one poll to record its pid)."""
    return bool(_DIGITS.fullmatch(cfg.feeder_wait)) and not cfg.feeder_wait.startswith("0")


def stamp() -> str:
    """``$(date -u +%Y%m%dT%H%M%SZ)-$$``: a staged file's name, unique per coordinator process."""
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid()}"


# ``stamp()``'s shape as an ERE (Python's ``re`` and bash's ``[[ =~ ]]`` alike): ``launch --replace``
# archives a record as ``replaced/<name>-<stamp>``, so a reader that takes ``<name>-`` and this
# shape, whole, takes the name's own archives and never a longer name's (``stream``).
STAMP_ERE = "[0-9]{8}T[0-9]{6}Z-[0-9]+"


def _box_and_name(args: list[str], verb: str) -> tuple[str, str]:
    box = args[0] if args else ""
    name = args[1] if len(args) > 1 else ""
    if not box or not name:
        die(f"{verb}: <box> <name> required")
    return box, name


def _value(args: list[str], i: int) -> str:
    """``${2:-}``: the option's value, or empty when there is none."""
    return args[i + 1] if i + 1 < len(args) else ""


def _unreachable(line: str) -> int:
    cli.say(line)
    return 4


def preflight_note(pf: str) -> str:
    """``${pf#*skills=* }``: the OK line past its ``skills=<sha> `` field (the notes it carries)."""
    start = pf.find("skills=")
    if start < 0:
        return pf
    space = pf.find(" ", start + len("skills="))
    return pf if space < 0 else pf[space + 1 :]


# --- launch ------------------------------------------------------------------------------------


def standing_request(path: str, box: str, target: str) -> dict[str, Any]:
    """Read one JSON object only; bind standing correctness to this launch's host/repository.

    The registry validates all remaining fields. Checkout is supplied after preparation; the
    caller's file is never rewritten. No existing dispatch is adopted on retry.
    """
    try:
        with open(path, encoding="utf-8") as source:
            request = json.load(source)
    except (OSError, ValueError):
        die(f"launch: --standing {shlex.quote(path)} must be a readable JSON reservation")
    if not isinstance(request, dict):
        die("launch: --standing requires one JSON object")
    request = cast(dict[str, Any], request)
    if request.get("standing") is not True or request.get("kind") != "correctness":
        die("launch: --standing requires standing=true and kind=correctness")
    if request.get("execution_host") != box or request.get("repository") != target:
        die("launch: --standing execution_host and repository must match the launch box and --target-repo")
    return request


@dataclass
class Spec:
    """One launch's command line, read and checked whole: every usage error dies (2) before anything
    is asked of a box or the anchor. ``pinned`` is the base commit the fetch resolved, once made."""

    box: str
    name: str
    kind: str
    brief: str
    cwd: str
    repo: str
    branch: str
    target: str
    base_branch: str
    base: str
    reason: str
    standing: str
    result_file: str
    status_file: str
    triage_halt: str  # --triage-halt (waveprep.py's THE TRIAGE OWNER): the halt the owner was appointed under
    force: bool
    replace: bool
    no_cross: bool
    wait: int
    extra: list[str]
    host: str
    fetch_timeout: str
    request: dict[str, Any] | None
    plan_only: bool = False  # PLAN ONLY (the header)
    pinned: str = ""
    outcome: str = ""  # the LAUNCH_OUTCOMES word its finish recorded

    @property
    def label(self) -> str:
        return f"{self.box}/{self.name}"

    @property
    def halt_force(self) -> bool:
        # A triage owner's --force admits its red base; its halt gates admit only the halt it was
        # appointed under (registry.py's THE APPOINTED TRIAGE), so no other halt is lifted for it.
        return self.force and not self.triage_halt

    @property
    def gate_key(self) -> tuple[str, str, bool]:
        """What one base-gate verdict is read for (THE BATCH): the repository and the branch, and
        whether it is read at all (PLAN ONLY)."""
        return (self.target, self.base_branch, self.plan_only)

    def finish(self, rc: int, outcome: str) -> int:
        self.outcome = outcome
        if self.status_file:
            write_launch_status(self.status_file, rc, self.host, self.name, outcome)
        return rc


WAIT_VALUE = re.compile(r"[1-9][0-9]{0,6}")


def parse_spec(cfg: Config, args: list[str], *, batch: bool = False) -> Spec:
    """One ``launch``'s arguments, ``<box> <name> [options] [-- <CLI args>]``; in a batch (THE BATCH)
    ``--wait`` is the batch's and a forced launch (the one triage worker) launches alone."""
    box, name = _box_and_name(args, "launch")
    if not valid_name(name):
        die("launch: name must be [A-Za-z0-9._-]+ and not start with a dot")
    kind = brief = cwd = repo = branch = target = base_branch = reason = standing = result_file = status_file = ""
    triage_halt = ""
    base = cfg.env.get("FLEET_BASE_REF") or "origin/master"
    force = replace = no_cross = plan_only = False
    wait = 0
    extra: list[str] = []
    rest = args[2:]
    i = 0
    while i < len(rest):
        arg = rest[i]
        match arg:
            case "--target-repo" | "--base-branch":
                if i + 1 >= len(rest) or not rest[i + 1]:
                    die(f"launch: expected value for {arg}")
                if arg == "--target-repo":
                    target = rest[i + 1]
                else:
                    base_branch = rest[i + 1]
                i += 1
            case "--kind":
                kind = _value(rest, i)
                i += 1
            case "--result-file":
                result_file = _value(rest, i)
                if not result_file:
                    die("launch: --result-file <local path> required")
                i += 1
            case "--status":
                if status_file:
                    die("launch: --status may be given at most once")
                status_file = _value(rest, i)
                if not status_file or status_file.startswith("-"):
                    die("launch: --status <local path> required")
                i += 1
            case "--standing":
                standing = _value(rest, i)
                if not standing:
                    die("launch: --standing <reserve.json> required")
                i += 1
            case "--brief":
                brief = _value(rest, i)
                i += 1
            case "--cwd":
                cwd = _value(rest, i)
                i += 1
            case "--repo":
                repo = _value(rest, i)
                i += 1
            case "--branch":
                branch = _value(rest, i)
                i += 1
            case "--base":
                base = _value(rest, i)
                i += 1
            case "--allow-red-base":
                if i + 1 >= len(rest) or not re.search(r"[^ \t\n\r\f\v]", rest[i + 1]):
                    die("base gate: --allow-red-base requires a triage reason")
                reason = rest[i + 1]
                i += 1
            case "--triage-halt":
                triage_halt = _value(rest, i)
                if not triage_halt.strip():
                    die("launch: --triage-halt <the halt's id> required")
                i += 1
            case "--wait":
                if batch:
                    die("launch: in a batch --wait is the batch's: launch --batch <file> --wait <seconds>")
                if not WAIT_VALUE.fullmatch(_value(rest, i)):
                    die("launch: --wait takes a whole number of seconds, 1 to 9999999")
                wait = int(rest[i + 1])
                i += 1
            case "--force":
                force = True
            case "--replace":
                replace = True
            case "--no-cross":
                no_cross = True
            case "--plan-only":
                plan_only = True
            case "--":
                extra = rest[i + 1 :]
                break
            case _:
                die(f"launch: unknown option {arg}")
        i += 1
    if plan_only and (wait or force or reason or triage_halt):
        die("launch: --plan-only reads no base gate and admits no triage: it takes no --wait, --force, --allow-red-base"
            " or --triage-halt (wait at GO: gate --wait <seconds>)")
    if triage_halt and not (force and reason and standing):
        die("launch: --triage-halt is a triage owner's, with --force --allow-red-base <reason> and its --standing payload")
    if batch and (force or reason):
        die("launch: --force and --allow-red-base admit the one triage worker, which launches alone, never in a batch")
    if kind not in ("claude", "codex", "gemini"):
        die("launch: --kind claude|codex|gemini")
    if kind == "gemini" and any(a in ("--conversation", "--continue", "-c") or a.startswith("--conversation=") for a in extra):
        die("launch: a gemini worker's conversation is its own: --conversation and --continue are the launcher's to pass, on a"
            " recorded resume, never a launch's (the preflight's probe would otherwise speak into that conversation)")
    if not feeder_wait_ok(cfg):
        die("launch: FLEET_FEEDER_WAIT must be a positive number of seconds")
    if "\n" in cwd + repo + branch + base:
        die("launch: paths and refs must not contain newlines (the record is line-oriented)")
    if not brief or not os.access(brief, os.R_OK):
        die("launch: --brief <readable file>")
    if status_file and os.path.realpath(status_file) in {os.path.realpath(p) for p in (result_file, brief, standing) if p}:
        die("launch: --status names a file of its own, never --result-file, --brief or --standing")
    if wait:
        reread_pause(cfg, "launch")
    fetch_timeout = fetch_timeout_s(cfg)
    host = fleet_name(cfg, box)
    request = standing_request(standing, host, target) if standing else None
    if triage_halt and request is not None and (
            request.get("worker") != name or request.get("triage_reason") != reason or request.get("triage_halt") != triage_halt):
        # The registry's one-owner rule (THE HALT'S TRIAGE) is met at this payload's reservation, so
        # the payload must be this owner's appointment: prep's, as wave launch passes it.
        die("launch: --triage-halt needs a --standing payload of this worker's appointment: its worker, triage_reason and"
            " triage_halt the launch's name, --allow-red-base reason and --triage-halt")
    if not cwd and (not repo or not branch):
        die("launch: --cwd <dir>, or --repo <dir> --branch <branch>")
    # Worktree creation names its base already. An explicit CI branch is needed for non-origin refs
    # (tags, SHAs, or another remote); an existing cwd uses the repository's default branch.
    if not cwd and not base_branch:
        if not base.startswith("origin/"):
            die("launch: --base-branch required for a non-origin --base")
        base_branch = base[len("origin/") :]
    if plan_only:  # the usage checks of the read it skips
        target_or_die(target)
        branch_or_die(base_branch)
    return Spec(box, name, kind, brief, cwd, repo, branch, target, base_branch, base, reason, standing, result_file,
                status_file, triage_halt, force, replace, no_cross, wait, extra, host, fetch_timeout, request, plan_only)


def repo_is_a_path(cfg: Config, spec: Spec) -> int | None:
    """--repo is a checkout path on the box while --target-repo is owner/repo, and the two are easily
    swapped. An existing path is a path whatever its shape (asked of the box, where it resolves); only
    a missing one shaped like owner/name is refused (dies), before the lease is read. 4 the box did
    not answer, None to go on."""
    if spec.cwd or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+", spec.repo):
        return None
    done = run_on(cfg, spec.box, prelude(cfg, spec.box) + farside.LAUNCH_EXISTS, [spec.repo])
    if done.unreachable:
        return _unreachable(f"LAUNCH UNREACHABLE {spec.box}")
    if done.rc != 0:
        die(
            f"launch: --repo takes the path of a checkout on {spec.box}, not a GitHub owner/name like {spec.repo};"
            " the GitHub repository goes in --target-repo"
        )
    return None


def preflight_key(spec: Spec) -> tuple[str, str, tuple[str, ...], bool]:
    """What one preflight answers for (THE BATCH): the box by its fleet name (``local`` and the
    local box's own name are one box), the probe's mode, the CLI args the probe runs with (a codex
    or gemini probe's only), and whether the sibling reach probes run."""
    mode = {"codex": "1", "gemini": "gemini"}.get(spec.kind, "0")
    return (spec.host, mode, tuple(spec.extra) if mode != "0" else (), spec.no_cross)


def launch_preflight(cfg: Config, spec: Spec, label: str) -> int | None:
    """The box's preflight in front of a launch: None it passed, else the exit to refuse with (its line said).

    The Codex probe runs with the worker's own args, so a model this box's codex cannot serve is
    refused now rather than found as a worker that died at launch (ludics#539). --no-cross skips the
    sibling reach probes, for a wave with no cross-box legs: each sleeping sibling costs one
    FLEET_CROSS_TIMEOUT, serially, on every preflight."""
    box = spec.box
    _, mode, cli_args, no_cross = preflight_key(spec)
    cross = "" if no_cross else siblings_of(cfg, box)
    done = run_preflight(cfg, box, mode, "1", cross, capture=True, cli_args=list(cli_args))
    if done.unreachable:
        return _unreachable(f"LAUNCH UNREACHABLE {box}")
    pf = substitution(done.out)
    if done.rc != 0:
        cli.say(f"LAUNCH REFUSED {label}: {pf}")
        return 1
    # A passing preflight can still carry a note the coordinator must see before briefing a
    # cross-box leg: a sibling that did not answer. Said on stderr, so the LAUNCHED line stays the
    # one thing on stdout.
    if "cross-box unreachable" in pf or "GitHub unreachable" in pf:
        err(f"preflight note for {label}: {preflight_note(pf)}")
    return None


def fetch_base(cfg: Config, spec: Spec) -> tuple[int | None, str]:
    """Fetch before reading CI, and carry an immutable object into worktree add: ``(None, <sha>)``,
    or the exit to refuse with."""
    done = run_on(cfg, spec.box, prelude(cfg, spec.box) + farside.LAUNCH_FETCH, [spec.repo, spec.base, spec.fetch_timeout],
                  capture=True)
    if done.unreachable:
        return _unreachable(f"LAUNCH UNREACHABLE {spec.box}"), ""
    if done.rc != 0:
        return done.rc, ""
    pinned = substitution(done.out)
    if not _SHA.fullmatch(pinned):
        die("launch: could not resolve base commit")
    return None, pinned


def read_base(cfg: Config, specs: list[Spec], label: str, reason: str) -> Read:
    """The base gate, read once for ``specs`` (one launch, or THE BATCH's, all of one ``gate_key``):
    against the commit their fetch pinned, re-read under ``--wait`` (gate.py's THE WAIT, the launch's
    lease and halt as its fence)."""
    head = specs[0]
    where = f"{head.target} {head.base_branch or 'default branch'}"
    expected = next((spec.pinned for spec in specs if spec.pinned), "")
    return read_until(
        lambda: base_check(cfg, head.target, head.base_branch, head.force, reason, expected),
        lambda: anchor_gate(cfg, "LAUNCH", label, head.halt_force, repo=head.target, triage_halt=head.triage_halt, cotenancy=True),
        head.wait, reread_pause(cfg, "launch") if head.wait else 0, time.monotonic(), "LAUNCH", label, where,
    )


def gate_deferred(spec: Spec, label: str) -> None:
    """PLAN ONLY's line: the gate this launch did not read, as the command to run before GO."""
    branch = f" --base-branch {shlex.quote(spec.base_branch)}" if spec.base_branch else ""
    err(f"BASE GATE DEFERRED {label}: --plan-only; before GO_IMPLEMENT run fleet-worker.sh gate --target-repo {spec.target}{branch}")


def cmd_launch(cfg: Config, args: list[str]) -> int:
    if args[:1] == ["--batch"]:
        return cmd_launch_batch(cfg, args[1:])
    spec = parse_spec(cfg, args)
    rc = repo_is_a_path(cfg, spec)
    if rc is not None:
        return spec.finish(rc, "pre-start")
    rc = anchor_gate(cfg, "LAUNCH", spec.label, spec.halt_force, repo=spec.target, triage_halt=spec.triage_halt, cotenancy=True)
    if rc != 0:
        return spec.finish(rc, "pre-start")
    rc = launch_preflight(cfg, spec, spec.label)
    if rc is not None:
        return spec.finish(rc, "pre-start")
    if not spec.cwd:
        rc, spec.pinned = fetch_base(cfg, spec)
        if rc is not None:
            return spec.finish(rc, "pre-start")
    if spec.plan_only:
        gate_deferred(spec, spec.label)
        return start(cfg, spec, False)
    reason = spec.reason
    if spec.triage_halt:  # the red base is admitted only while the owner's halt stands (waveprep.py's THE TRIAGE OWNER)
        reason = pinned_red_reason(cfg, "LAUNCH", spec.label, spec.triage_halt, reason)
    read = read_base(cfg, [spec], spec.label, reason)
    if read.rc != 0:
        return spec.finish(read.rc, "pre-start")
    # A launch admitted on that override starts only under that halt: the gates below are strict.
    return start(cfg, spec, bool(spec.triage_halt) and read.overridden)


def start(cfg: Config, spec: Spec, strict: bool) -> int:
    """Past the base gate: the last fence, the preparation, the brief's staging, the standing
    reservation and the far side's start, each refusal concluded as LAUNCH_OUTCOMES says."""
    box, name, label, kind, request, result_file = spec.box, spec.name, spec.label, spec.kind, spec.request, spec.result_file
    finish, halt_force, target, triage_halt = spec.finish, spec.halt_force, spec.target, spec.triage_halt
    cwd, repo, branch, replace, host, extra = spec.cwd, spec.repo, spec.branch, spec.replace, spec.host, spec.extra
    base, fetch_timeout = spec.pinned or spec.base, spec.fetch_timeout
    # The preflight and fetch may take minutes; a halt or adoption during that window must
    # still fence this launch, so the gate is read again right before anything is written.
    rc = anchor_gate(cfg, "LAUNCH", label, halt_force, repo=target, triage_halt=triage_halt, strict=strict, cotenancy=True)
    if rc != 0:
        return finish(rc, "pre-start")
    # A claude worker's session id, and the uuid the brief's input line carries (its replay
    # proves delivery).
    sid, bid = (gen_uuid(), gen_uuid()) if kind == "claude" else ("", "")
    # The brief lands beside the record, not on it: the far side moves it into place only after
    # the guards pass, so a refused launch leaves a finished worker's brief untouched.
    when = stamp()
    prefix = prelude(cfg, box) + farside.ghprobe(knob(cfg, "FLEET_GH_TIMEOUT", "30"))
    far_args = [
        name, kind, cwd, repo, branch, base, sid, short_hostname(), "1" if replace else "0", when,
        fetch_timeout, bid, host, target.lower() if REPOSITORY.fullmatch(target) else "",
        "1" if spec.plan_only else "0", *extra,
    ]  # fmt: skip
    script = prefix + farside.LAUNCH
    request_id = ""
    if request is not None:
        preparation = (farside.structured_launch(prefix + farside.LAUNCH_WORKTREE)
                       if result_file else prefix + farside.LAUNCH_PREPARE)
        done = run_on(cfg, box, preparation, far_args, capture=True)
        if done.unreachable:
            return finish(_unreachable(f"LAUNCH UNREACHABLE {box}"), "uncertain")
        if done.rc != 0:
            cli.emit(done.out)
            return finish(done.rc, "pre-start")
        if result_file:
            try:
                prepared = json.loads(done.out)["worktree"]
                if not isinstance(prepared, str) or not prepared.startswith("/") or "\0" in prepared:
                    raise ValueError("invalid worktree")
            except (ValueError, KeyError, TypeError):
                cli.say("LAUNCH UNKNOWN: preparation did not return a structured checkout; reconcile before retrying")
                return finish(4, "uncertain")
        else:
            # Legacy callers retain preparation's human output and path convention.
            lines = substitution(done.out).split("\n")
            prepared = lines[-1]
            for notice in lines[:-1]:
                cli.say(notice)
            if not prepared.startswith("/"):
                die("launch: preparation did not return an absolute checkout")
        request["checkout"] = prepared
        check = f'[ "$cwd" = {shlex.quote(prepared)} ] || refuse "worktree path changed after reservation"\n'
        # Revalidation must not call a worktree this preparation made an existing reuse.
        script = prefix + "launch_revalidation=1\n{\n" + farside.LAUNCH_STANDING_WORKTREE + "} >&2\n" + check + farside.LAUNCH_STANDING_START
    # Stage before admission: failure here cannot leave a dispatched reservation behind.
    done = put_file(cfg, box, spec.brief, f"{cfg.state}/incoming/{name}-{when}.md")
    if done.unreachable:
        return finish(_unreachable(f"LAUNCH UNREACHABLE {box}"), "pre-start")
    if done.rc != 0:
        cli.say(f"LAUNCH REFUSED {label}: cannot stage the brief under the worker state dir on {box} (unwritable, or a file in the way)")
        return finish(1, "pre-start")
    if request is not None:
        request_id = str(request.get("request_id", ""))
        rc = tiprun.fleet_worker(cfg, ["execution", "run"], request, verb="LAUNCH")
        if rc != 0:
            run_on(cfg, box, prelude(cfg, box) + farside.LAUNCH_DROP_BRIEF, [f"{name}-{when}.md"])
            if rc == 4:
                cli.say(f"LAUNCH UNKNOWN {label}: reservation {request_id} outcome unknown; reconcile it; worktree kept")
                return finish(4, "uncertain")
            cli.say(f"LAUNCH REFUSED {label}: standing reservation failed; worktree kept")
            # Only LEASE_LOST_STATUS (lease_mutation before registry_command) proves no reservation
            # was published: exit 1 can follow a post-publish directory sync failure in registry.py.
            return finish(rc, "pre-start" if rc == LEASE_LOST_STATUS else "uncertain")
        # A halt/adoption while reserving still fences startup. No start was attempted here,
        # so conclude not-launched; a failed conclusion must be reported as unknown.
        rc = anchor_gate(cfg, "LAUNCH", label, halt_force, repo=target, triage_halt=triage_halt, strict=strict, cotenancy=True)
        if rc != 0:
            run_on(cfg, box, prelude(cfg, box) + farside.LAUNCH_DROP_BRIEF, [f"{name}-{when}.md"])
            if rc == LEASE_LOST_STATUS:
                cli.say(f"LAUNCH REFUSED {label}: reconcile reservation {request_id}; worker startup was not attempted")
                return finish(rc, "reserved")
            nrc = tiprun.not_started(cfg, request_id, f"{label}: post-reservation launch gate refused (exit {rc})",
                                     "none: worker startup was not attempted", verb="LAUNCH")
            return finish(nrc, "not-started" if nrc == 1 else "reserved")
    done = run_on(cfg, box, farside.structured_launch(script) if result_file else script, far_args, capture=bool(result_file))
    if result_file and done.rc == 0:
        try:
            with open(result_file, "w", encoding="utf-8") as output:
                output.write(done.out)
        except OSError:
            cli.say("LAUNCH UNKNOWN: cannot write structured result; inspect status before retrying")
            return finish(4, "uncertain")
    if request is not None and done.rc == farside.LAUNCH_NOT_STARTED:
        # The one proven pre-start outcome (farside's closed list): the far side's refusal above
        # says why, and the reservation is concluded not-launched.
        nrc = tiprun.not_started(cfg, request_id, f"{label}: far-side startup refused before starting anything",
                                 "none: worker startup refused before run.sh", verb="LAUNCH")
        return finish(nrc, "not-started" if nrc == 1 else "reserved")
    if request is not None and done.rc != 0:
        # Anything else may follow run.sh starting (tm_worker's trc=2), or is not proven (a signal,
        # a shell error, a dropped connection). Do not conclude it automatically:
        # preserve that evidence and name the reservation to repair.
        cli.say(f"LAUNCH UNKNOWN {label}: reservation {request_id} remains dispatched; inspect status and execution list; "
                "conclude not-launched only if no worker started, otherwise reconcile what ran")
        return finish(4, "uncertain")
    if done.unreachable:
        return finish(_unreachable(f"LAUNCH UNREACHABLE {box}"), "uncertain")
    if done.rc == 0 and replace:
        # The row's relaunch, when this launch replaced a record (tally.py: THE RELAUNCH DECISION),
        # on stderr, never this launch's exit.
        tally.after_replace(cfg, box, name, when)
    return finish(done.rc, "started" if done.rc == 0 else "uncertain")


BATCH_USAGE = ("launch --batch <file> [--wait <seconds>]: <file> one JSON array of launches, each the argument list"
               " one launch takes: [\"<box>\", \"<name>\", <option>..., \"--\", <CLI arg>...]")


def read_batch(path: str) -> list[list[str]]:
    """THE BATCH's file, read fail-closed: one JSON array of one or more arrays, each of strings."""
    try:
        with open(path, encoding="utf-8") as source:
            data: Any = json.load(source)
    except (OSError, ValueError):
        die(f"launch: --batch {shlex.quote(path)} must be a readable JSON file; usage: {BATCH_USAGE}")
    if not isinstance(data, list) or not data:
        die(f"launch: --batch {shlex.quote(path)} holds no launches; usage: {BATCH_USAGE}")
    launches: list[list[str]] = []
    for entry in cast(list[Any], data):
        if not isinstance(entry, list) or not all(isinstance(word, str) and "\0" not in word for word in cast(list[Any], entry)):
            die(f"launch: --batch {shlex.quote(path)}: every launch is an array of strings, none holding a NUL"
                f" (no process takes one as an argument); usage: {BATCH_USAGE}")
        launches.append(cast(list[str], entry))
    return launches


OUTPUT_NAME = re.compile(r"[A-Za-z0-9._-]+")


def file_identity(path: str) -> set[tuple[Any, ...]]:
    """The file a path names, when it exists: ``{(dev, inode)}``, so a hard link or any other
    alias of it is the same file; ``set()`` when nothing is there."""
    try:
        st = os.stat(path)
    except OSError:
        return set()
    return {("file", st.st_dev, st.st_ino)}


def resolve_output(path: str) -> tuple[str, set[tuple[Any, ...]]]:
    """A batch's ``--status`` or ``--result-file`` resolved once, and what it names, compared
    fail-closed (THE BATCH's RECOGNISED FORMS), every check before anything is asked of a box or the
    anchor. Returns ``(destination, keys)``; the destination is what every writer of that file is
    given, so the check and the write name one place.
      - No ``..`` component in the path as supplied (a writer that collapses it lexically and a
        filesystem that traverses it through a link would name two places).
      - Its directory, as supplied, must stat as an existing directory (a launch's own staging could
        otherwise create it under another spelling; a dangling link or a link loop refuses), and is
        compared by that identity (dev, inode); only then is it resolved once (``realpath``).
      - Its basename, as supplied, must be ``[A-Za-z0-9._-]+`` (not ``.``), compared
        ASCII-lowercased (a fresh ``W.json`` and ``w.json`` are one file on a case-insensitive
        volume; on a case-sensitive one the refusal is merely conservative).
      - A destination that is a symbolic link refuses (the status writer replaces the link itself).
      - An existing file adds its identity, so a hard link to another output or an input is the
        same file."""
    if ".." in path.split(os.sep):
        die(f"launch: --batch takes no '..' in a --status or --result-file path: {shlex.quote(path)}")
    parent, base = os.path.split(path)
    if not OUTPUT_NAME.fullmatch(base) or base == ".":
        die(f"launch: --batch takes --status and --result-file names of [A-Za-z0-9._-] only, not {shlex.quote(base)}")
    # The supplied spelling is traversed first, as the kernel traverses it (a dangling link, a link
    # loop refuse); only then is the destination resolved, once, for both writers.
    try:
        where = os.stat(parent or ".")
    except OSError:
        where = None
    if where is None or not stat.S_ISDIR(where.st_mode):
        die(f"launch: --batch writes --status and --result-file only into an existing directory, not {shlex.quote(parent or '.')}")
    destination = os.path.join(os.path.realpath(parent or "."), base)
    try:
        st = os.lstat(destination)
    except OSError:
        st = None
    if st is not None and stat.S_ISLNK(st.st_mode):
        die(f"launch: --batch takes no symbolic link as --status or --result-file: {shlex.quote(path)}")
    keys: set[tuple[Any, ...]] = {("name", ("dir", where.st_dev, where.st_ino), base.lower())}
    if st is not None:
        keys.add(("file", st.st_dev, st.st_ino))
    return destination, keys


def batch_exit(rcs: list[int], outcomes: list[str]) -> int:
    """THE BATCH's exit once its gate admitted it: 0 every launch started; 4 when any launch's
    outcome is unknown, by the outcome its status records, whatever its exit (its reconciliation
    comes first); else the first launch's refusal, whatever exit a later one had (an unreachable
    anchor at a fence before anything started is a known outcome)."""
    return 4 if "uncertain" in outcomes else next((rc for rc in rcs if rc != 0), 0)


def cmd_launch_batch(cfg: Config, args: list[str]) -> int:
    """``launch --batch <file> [--wait <seconds>]``: THE BATCH (the module's header)."""
    if not args or args[0].startswith("-"):
        die(f"launch: --batch <file> required; usage: {BATCH_USAGE}")
    path, rest, wait = args[0], args[1:], 0
    if rest[:1] == ["--wait"] and len(rest) == 2 and WAIT_VALUE.fullmatch(rest[1]):
        wait = int(rest[1])
    elif rest:
        die(f"launch: --batch takes its file and --wait <seconds> alone; usage: {BATCH_USAGE}")
    specs = [parse_spec(cfg, launch, batch=True) for launch in read_batch(path)]
    for spec in specs:
        # The base read's own usage checks, made before anything is asked: one read stands for all.
        target_or_die(spec.target)
        branch_or_die(spec.base_branch)
    # A worker's record directory is named by its name ([A-Za-z0-9._-], valid_name), which a
    # case-insensitive volume folds: compared ASCII-lowercased.
    if len({(spec.host, spec.name.lower()) for spec in specs}) != len(specs):
        die("launch: --batch names one worker twice (worker names compared without case)")
    if len({spec.gate_key for spec in specs}) != 1:
        die("launch: --batch reads one base gate for all its launches, so they share --target-repo, --base-branch"
            " (or the branch --base names) and are all --plan-only or none")
    if wait and specs[0].plan_only:
        die("launch: --batch reads no base gate for --plan-only launches, so it takes no --wait (wait at GO: gate --wait <seconds>)")
    own: list[set[tuple[Any, ...]]] = []
    for spec in specs:
        # Each output resolved once; that destination is the one every writer of it is given.
        if spec.status_file:
            spec.status_file, keys = resolve_output(spec.status_file)
            own.append(keys)
        if spec.result_file:
            spec.result_file, keys = resolve_output(spec.result_file)
            own.append(keys)
    # The inputs exist (each was read), so an output naming one resolves to its identity.
    read_only = file_identity(path).union(*(file_identity(p) for spec in specs for p in (spec.brief, spec.standing) if p))
    if any(a & b for i, a in enumerate(own) for b in own[i + 1 :]) or any(keys & read_only for keys in own):
        die("launch: --batch gives each launch its own --status and --result-file, never another's file, the batch file,"
            " any brief or any --standing")
    for spec in specs:
        check_box(cfg, spec.box)  # every box word before any box or the anchor is asked
    if wait:
        reread_pause(cfg, "launch")
        for spec in specs:
            spec.wait = wait
    label = "batch[" + " ".join(spec.label for spec in specs) + "]"

    def refuse(rc: int) -> int:
        # One line for the batch, every launch's status the same: nothing of any launch started.
        cli.say(f"LAUNCH BATCH REFUSED {label}: nothing launched (exit {rc})")
        for spec in specs:
            spec.finish(rc, "pre-start")
        return rc

    for spec in specs:
        rc = repo_is_a_path(cfg, spec)
        if rc is not None:
            return refuse(rc)
    head = specs[0]
    rc = anchor_gate(cfg, "LAUNCH", label, False, repo=head.target, cotenancy=True)
    if rc != 0:
        return refuse(rc)
    checked: set[tuple[str, str, tuple[str, ...], bool]] = set()
    for spec in specs:
        if preflight_key(spec) not in checked:
            checked.add(preflight_key(spec))
            rc = launch_preflight(cfg, spec, label)
            if rc is not None:
                return refuse(rc)
    fetched: dict[tuple[str, str, str], str] = {}
    for spec in [spec for spec in specs if not spec.cwd]:
        key = (spec.host, spec.repo, spec.base)
        if key not in fetched:
            rc, fetched[key] = fetch_base(cfg, spec)
            if rc is not None:
                return refuse(rc)
        spec.pinned = fetched[key]
    if head.plan_only:
        gate_deferred(head, label)
    else:
        pins = sorted({spec.pinned for spec in specs if spec.pinned})
        if len(pins) > 1:
            cli.say(f"LAUNCH REFUSED {label}: its launches' bases resolve to different commits ({' '.join(pins)});"
                    " one base-gate verdict judges one tip: batch the launches of each base apart")
            return refuse(1)
        read = read_base(cfg, specs, label, "")
        if read.rc != 0:
            return refuse(read.rc)
    rcs = [start(cfg, spec, False) for spec in specs]
    on = "--plan-only, the base gate deferred to GO" if head.plan_only else "on one base verdict"
    err(f"LAUNCH BATCH {label}: {rcs.count(0)} of {len(specs)} started {on}"
        + "".join(f"; {spec.label} exit {rc}" for spec, rc in zip(specs, rcs) if rc != 0))
    return batch_exit(rcs, [spec.outcome for spec in specs])


# --- attach, status, log -------------------------------------------------------------------------

ATTACH_TRIES = 40
ATTACH_RETRY = 60


def cmd_attach(cfg: Config, args: list[str]) -> int:
    box, name = _box_and_name(args, "attach")
    if not valid_name(name):
        die("attach: name must be [A-Za-z0-9._-]+")
    interval = "30"
    rest = args[2:]
    i = 0
    while i < len(rest):
        if rest[i] != "--interval":
            die(f"attach: unknown option {rest[i]}")
        interval = _value(rest, i) or "30"
        i += 2
    if not _DIGITS.fullmatch(interval) or interval == "0":
        die("attach: --interval must be a positive number of seconds")
    # The far side waits; a dropped connection (box asleep, tailnet blip) is retried here, from the
    # coordinator, because the worker is still running on its box regardless.
    script = prelude(cfg, box) + farside.VERDICT + farside.ATTACH
    tries = 0
    while True:
        done = run_on(cfg, box, script, [name, interval])
        if not done.unreachable:
            return done.rc
        tries += 1
        if tries >= ATTACH_TRIES:
            return _unreachable(f"ATTACH UNREACHABLE {box}/{name}: gave up after {tries} attempts")
        cli.say(f"attach: {box} unreachable (attempt {tries}), retrying in {ATTACH_RETRY}s")
        time.sleep(ATTACH_RETRY)


# ludics#1745. Their far sides run in this order: the slots, then the tree, so a tree read with the
# slots is the later reading (wave drive's deciding read judges a busy child in it).
STATUS_FLAGS = {"--slots": farside.STATUS_SLOTS, "--tree": farside.STATUS_TREE}


def cmd_status(cfg: Config, args: list[str]) -> int:
    """``status <box> <name> [--tree] [--slots]``: the worker's one status line, last; ``--tree`` adds
    its process tree's lines and ``--slots`` the box's slot holders' lines before it (farside.py's
    STATUS_TREE and STATUS_SLOTS: wave drive's A STALL reads them)."""
    box, name = _box_and_name(args, "status")
    if not valid_name(name):
        die("status: name must be [A-Za-z0-9._-]+")
    flags = args[2:]
    for flag in flags:
        if flag not in STATUS_FLAGS or flags.count(flag) > 1:
            die(f"status: takes --tree and --slots, each at most once, after <box> <name>; not {flag!r}")
    extra = "".join(STATUS_FLAGS[flag] for flag in STATUS_FLAGS if flag in flags)
    done = run_on(cfg, box, prelude(cfg, box) + extra + farside.STATUS, [name])
    if done.unreachable:
        return _unreachable(f"STATUS UNREACHABLE {box}/{name}")
    return done.rc


def cmd_log(cfg: Config, args: list[str]) -> int:
    box, name = _box_and_name(args, "log")
    if not valid_name(name):
        die("log: name must be [A-Za-z0-9._-]+")
    lines = "40"
    last_result = n_given = False
    rest = args[2:]
    i = 0
    while i < len(rest):
        if rest[i] == "--last-result":
            last_result = True
            i += 1
            continue
        if rest[i] != "-n":
            die(f"log: unknown option {rest[i]}")
        lines = _value(rest, i) or "40"
        n_given = True
        i += 2
    # The final message is read whole or not at all: a tail of it could cut off the lines a
    # coordinator parses it for (EXECUTION_REQUEST / EXECUTION_RESULT, the hand-back report).
    if last_result and n_given:
        die("log: --last-result prints the whole final message; -n does not apply to it")
    if last_result:
        done = run_on(cfg, box, prelude(cfg, box) + farside.LOG_LAST_RESULT, [name])
    else:
        done = run_on(cfg, box, prelude(cfg, box) + farside.LOG, [name, lines])
    if done.unreachable:
        return _unreachable(f"LOG UNREACHABLE {box}/{name}")
    return done.rc


# --- unstick, close ------------------------------------------------------------------------------


def worker_repo(cfg: Config, verb: str, box: str, name: str, lost: int | None = None) -> tuple[int, str, str]:
    """(0, the GitHub repository the worker's record names or "" for no record or one from before
    the field, the record's ``target_repo=`` line as read) for the lease gate and the far side's
    re-check of it under the worker's lock; or (status, "", "") with its line printed: 4 the box did
    not answer, 1 a record that could not be read or names no owner/repo -- never "" for those,
    which any lease would admit (ludics#1459). Before either, a caller with no lease at all gets the
    gate's own refusal and status (THE LOST LEASE STATUS), as it did before the record was read."""
    label = f"{box}/{name}"
    done = run_on(cfg, box, prelude(cfg, box) + farside.RECORD_TARGET, [name], capture=True)
    line = "" if done.unreachable else substitution(done.out)
    repo = line.removeprefix("target_repo=")
    if done.rc == 0 and (not line or (repo != line and REPOSITORY.fullmatch(repo))):
        return 0, repo.lower(), line
    rc = anchor_gate(cfg, verb, label, True, lost)
    if rc != 0:
        return rc, "", ""
    if done.unreachable:
        return _unreachable(f"{verb} UNREACHABLE {label}"), "", ""
    if done.rc != 0:
        cli.say(f"{verb} REFUSED {label}: the worker's record was not read for its repository -- {line or f'exit {done.rc}'}")
    else:
        cli.say(f"{verb} REFUSED {label}: the worker's record names the repository {shlex.quote(repo)}, not an owner/repo"
                " -- the lease holding it cannot be told")
    return 1, "", ""


REGISTRY_WAIT = 60.0  # open_executions' registry read, in seconds (wavedrive.py's A STALL bounds its own alike)


def open_executions(cfg: Config, name: str) -> str:
    """THE GEMINI INTERRUPT's registry read (farside.UNSTICK, ludics#1756), UNSTICK's ``held``: the
    anchor's outstanding (not concluded) records whose ``request.worker`` is ``name`` and that are
    not standing -- a leg, a hold, a measurement; a standing record is the worker's whole life and
    holds nothing -- as one line, ``<id> (<kind>, <state>, on <host>)`` each, ``; ``-joined; empty
    for none; or ``?<why>`` when the registry was not read, which the far side refuses on as it does
    on a record. Read for every interrupt (the near side does not know the worker's kind); only a
    gemini worker's far side reads the answer. One ``execution list --active --compact`` (the records
    not concluded, without their history), bounded by ``REGISTRY_WAIT`` as wave drive's read is: an
    anchor that answers ssh and then hangs is unread past it."""
    from ludics.fleetworker.execution import listing, records_of

    done = listing(cfg, None, {"active": True, "compact": True}, timeout=REGISTRY_WAIT)
    if done.unreachable:
        return f"?the registry on {cfg.anchor} did not answer"
    records = records_of(done.out) if done.rc == 0 else None
    if records is None:
        return f"?the registry on {cfg.anchor} could not be listed (exit {done.rc})"
    held: list[str] = []
    for record in records:
        request: Any = record.get("request")
        if record.get("state") == "concluded" or not isinstance(request, dict):
            continue
        request = cast(dict[str, Any], request)
        if request.get("worker") != name or request.get("standing") is True:
            continue
        held.append(f"{record.get('request_id')} ({request.get('kind')}, {record.get('state')},"
                    f" on {request.get('execution_host')})")
    return "; ".join(held)


def cmd_unstick(cfg: Config, args: list[str]) -> int:
    box, name = _box_and_name(args, "unstick")
    if not valid_name(name):
        die("unstick: name must be [A-Za-z0-9._-]+")
    msg = ""
    exp_session = exp_resumes = exp_results = ""
    kill = interrupt = given = False
    extra: list[str] = []
    rest = args[2:]
    i = 0
    while i < len(rest):
        match rest[i]:
            case "--message":
                msg = _value(rest, i)
                i += 1
            case "--expect-session":
                exp_session = _value(rest, i)
                if not exp_session or any(c.isspace() for c in exp_session):
                    die("unstick: --expect-session <non-whitespace session id>")
                i += 1
            case "--expect-resumes":
                exp_resumes = _value(rest, i)
                if not _DIGITS.fullmatch(exp_resumes):
                    die("unstick: --expect-resumes <whole number>")
                i += 1
            case "--expect-results":
                exp_results = _value(rest, i)
                if not _DIGITS.fullmatch(exp_results):
                    die("unstick: --expect-results <whole number>")
                i += 1
            case "--kill":
                kill = True
            case "--interrupt":
                interrupt = True
            case "--":
                extra = rest[i + 1 :]
                given = True
                break
            case _:
                die(f"unstick: unknown option {rest[i]}")
        i += 1
    if (exp_session or exp_resumes or exp_results) and (kill or interrupt):
        die("unstick: --expect-* guards a returned-turn delivery and does not combine with --kill or --interrupt")
    if interrupt:
        if kill:
            die("unstick: --interrupt stops the turn and keeps the process, --kill replaces the process; pass one")
        if given:
            die("unstick: --interrupt reaches a live process, which takes no CLI arguments (they need --kill)")
        if msg and not os.access(msg, os.R_OK):
            die("unstick: --message <readable file>")
    elif not msg or not os.access(msg, os.R_OK):
        die("unstick: --message <readable file> (or --interrupt)")
    dwait = knob(cfg, "FLEET_DELIVERY_WAIT", "20")
    if not _DIGITS.fullmatch(dwait):
        die("unstick: FLEET_DELIVERY_WAIT must be a number of seconds")
    if not feeder_wait_ok(cfg):
        die("unstick: FLEET_FEEDER_WAIT must be a positive number of seconds")
    # The uuid the message's input line carries: its replay in the stream proves delivery. An
    # interrupt's request_id plays the same part for the CLI's receipt of it.
    mid = gen_uuid()
    rid = gen_uuid() if interrupt else ""
    label = f"{box}/{name}"
    rc, target, line = worker_repo(cfg, "UNSTICK", box, name, lost_status(cfg.lease_loss_status))
    if rc != 0:
        return rc
    rc = anchor_gate(cfg, "UNSTICK", label, True, lost_status(cfg.lease_loss_status), repo=target)
    if rc != 0:
        return rc
    # No message (a bare --interrupt): nothing to stage, and an empty stamp tells the far side so.
    when = ""
    if msg:
        when = stamp()
        done = put_file(cfg, box, msg, f"{cfg.state}/incoming/{name}-{when}.md")
        if done.unreachable:
            return _unreachable(f"UNSTICK UNREACHABLE {box}")
        if done.rc != 0:
            cli.say(f"UNSTICK REFUSED {label}: cannot stage the message under the worker state dir on {box} (unwritable, or a file in the way)")
            return 1
    # An interrupt's open executions, read before the lease's last re-read (the listing can wait on
    # the registry's lock), so an adoption during it still fences this intervention.
    held = open_executions(cfg, name) if interrupt else ""
    # Re-read the lease after the upload, right before the worker is touched: an adoption that
    # completed meanwhile fences this intervention (residual window: one ssh round trip).
    rc = anchor_gate(cfg, "UNSTICK", label, True, lost_status(cfg.lease_loss_status), repo=target)
    if rc != 0:
        return rc
    script = prelude(cfg, box) + farside.ghprobe(knob(cfg, "FLEET_GH_TIMEOUT", "30")) + farside.UNSTICK
    # given: the unstick named its CLI args (`--`, even with none after it), which replace the
    # recorded ones; without it a resume reuses the launch's (ludics#539).
    done = run_on(cfg, box, script, [name, "1" if kill else "0", when, mid, dwait, rid, "1" if given else "0",
                                     exp_session, exp_resumes, exp_results, line, held, *extra])
    if done.unreachable:
        return _unreachable(f"UNSTICK UNREACHABLE {box}/{name}")
    if done.rc == 0:
        # The row's count of this coordinator turn (tally.py: the message classifies itself), on
        # stderr, never this unstick's exit.
        tally.after_unstick(cfg, box, name, msg, kill=kill, interrupt=interrupt)
    return done.rc


def cmd_close(cfg: Config, args: list[str]) -> int:
    box, name = _box_and_name(args, "close")
    if not valid_name(name):
        die("close: name must be [A-Za-z0-9._-]+")
    if len(args) > 2:
        die(f"close: unknown option {args[2]}")
    cwait = knob(cfg, "FLEET_CLOSE_WAIT", "60")
    if not _DIGITS.fullmatch(cwait):
        die("close: FLEET_CLOSE_WAIT must be a number of seconds")
    rc, target, line = worker_repo(cfg, "CLOSE", box, name)
    if rc != 0:
        return rc
    rc = anchor_gate(cfg, "CLOSE", f"{box}/{name}", True, repo=target)
    if rc != 0:
        return rc
    done = run_on(cfg, box, prelude(cfg, box) + farside.VERDICT + farside.CLOSE, [name, cwait, line])
    if done.unreachable:
        return _unreachable(f"CLOSE UNREACHABLE {box}/{name}")
    return done.rc


# --- ls ------------------------------------------------------------------------------------------


def cmd_ls(cfg: Config, args: list[str]) -> int:
    """Every worker on each box named, or on this box and every other roster box (exit 4 when one
    did not answer, else 1 when one's inventory failed)."""
    boxes = " ".join(args).split()
    if not boxes:
        boxes = ["local", *(b for b in cfg.boxes.split() if not is_local(cfg, b))]
    for box in boxes:  # every word before any box is asked: the transport's own check (ludics#1528)
        check_box(cfg, box)
    worst = 0
    for box in boxes:
        done = run_on(cfg, box, prelude(cfg, box) + farside.LS, [])
        if done.unreachable:
            cli.say(f"{box}: unreachable")
            worst = 4
        elif done.rc != 0:
            cli.say(f"{box}: inventory failed (exit {done.rc})")
            if worst != 4:
                worst = 1
    return worst

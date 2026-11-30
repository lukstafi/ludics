"""``wave audit-critiques``: portable close-out audit of ``paired+critique`` critiques (ludics#1408).

Replaces the unversioned per-box retro scripts (``crit.sh``, ``crit_agg.py``, ``jload.py``) with
one versioned coordinator-kit verb:

    fleet-worker.sh wave audit-critiques <wave.json>
      [--out <dir>] [--table <path>]
      [--judge <claude|codex|gemini>] [--judge-model <family=model|model>]...
      [--judge-effort <effort>] [--direction <file>] [--timeout <seconds>] [--seed <int>]
      [--record-decision agree|disagree --reason <text>]
      [--force] [--dry-run] [--json]

WHAT IT READS (fail-closed allowlist):
  wave file     ``wave.load_wave`` (``wave``, ``directory``, ``repository``, ``issue_repository``,
                ``checkout``, ``kind``, ``profiles``). No lock, no lease, no coordinator identity.
  board         anchor board via ``takeover.board_document`` + ``wavedrive.rows_of``. Selects rows
                with ``planning == "paired+critique"``; unmerged rows (``takeover.phase_of != "merged"``),
                missing ``plan_dir``, or unavailable ``critique.md`` are omitted with explicit notes.
  plan dir      ``meta.json`` (via ``peerplan.plan.load_meta``), ``critic.json`` (via
                ``peerplan.plan.load_critic`` when present, else ``meta.critic_model`` /
                ``plan.CRITIC_MODEL``), ``critique.md``, pre-critique ``reconciled-plan.md``
                (fallback ``claude-plan.md``), ``peer-plan.md`` (honoring ``plan-run`` verdict via
                ``plan.settled`` when present so a failed planner's partial file is not treated as
                delivered; fallback legacy ``astra-plan.md``), and ``issue.json`` (pre-planning
                snapshot). Optional ``prep/<task>.json`` supplies ``profile``.
  GitHub & git  for eligible merged tasks only, through ``ludics.prreview.core.GhSession.retry("read", ...)``:
                ``gh pr view <pr> --repo <repo> --json state,mergeCommit,body`` (verified against
                board ``merge`` via ``waveab.merge_agrees``), ``gh issue view <N> --repo <irepo>
                --json title,body,comments`` (to extract the worker's posted reconciled-plan
                comment), and the merged diff via local ``git -C <checkout> diff <mc>^1 <mc>``
                when the merge commit and its first parent exist locally, falling back to
                ``gh pr diff <pr> --repo <repo>``.
  templates     ``issue-wave/templates/critique-audit/{prompt.md,direction.md}`` (with optional
                override ``<wave dir>/critique-audit/direction.md`` or ``--direction <file>``).

NEUTRAL-JUDGE SELECTION BOUNDARY (fail-closed):
  - Closed family set: ``{"gemini", "claude", "codex"}``, derived from board ``kind`` (validated
    against ``wave.KINDS``) and ``peerplan.plan.is_claude`` / ``is_gemini`` on model slugs (every
    other non-empty model slug maps to ``"codex"``, matching ``peerplan/plan.py`` and
    ``preflight.py``). A task whose worker family cannot be determined is omitted.
  - Contestants: ``{worker_family, critic_family}`` (the implementer whose plan was critiqued and
    the critic whose critique is being judged). A judge family is admissible ONLY when disjoint
    from ``contestants``.
  - Tie-breaking when two neutral families remain (``worker_family == critic_family``): prefer a
    family also disjoint from ``planner_family`` when the peer plan was delivered, then
    deterministic order ``("gemini", "claude", "codex")`` filtered by CLI presence on ``PATH``.
  - Explicit ``--judge <family>`` naming a contestant family is refused (exit 2). An absent CLI
    for the only admissible neutral family fails closed for that task rather than falling back to
    a contestant family. Family is never guessed from prose.

JSON EXTRACTION / FALLBACK BOUNDARY (fail-closed):
  - Envelope unwrapping:
      ``gemini``  ``ludics.agy.result`` on ``stream-json`` stdout, or single-JSON ``{"response": ...}``
      ``claude``  ``peerplan.plan.claude_result`` on ``--output-format json`` stdout
      ``codex``   ``-o`` output file text, falling back to the last completed ``agent_message``
                  from ``codex exec --json`` stdout
  - Stage 1 (``raw_decode`` scan): scan every ``{`` offset with ``json.JSONDecoder().raw_decode``,
    validating against the closed verdict schema: ``claims`` list of dicts with ``claim`` (str),
    ``note`` (str), ``real`` in ``{"yes", "partly", "no"}`` (str), ``kind`` in ``{"design", "test",
    "evidence", "process", "other"}`` (str), ``outcome`` in ``{"improved", "no-effect",
    "rebutted-correctly", "wrongly-adopted", "wrongly-rejected"}`` (str), and boolean
    ``misattributed`` / ``review_would_catch``; non-boolean integer ``value`` in ``1..5``,
    ``noise`` in ``1..5``, and ``0 <= unique_design_catches <= qualifying_claims`` (where
    ``qualifying_claims`` counts claims with ``real in {"yes", "partly"}``, ``kind == "design"``,
    and ``not review_would_catch``); optional ``misguided_patterns`` (list of str), ``summary``
    (str), and ``id`` (str). Objects repeating any JSON key are rejected via ``object_pairs_hook``.
    Equivalent duplicate JSON objects collapse (``parse_mode="json_dedup"``); conflicting valid
    objects, duplicate keys, or schema-invalid verdict JSON refuse fail-closed.
  - Stage 2a (per-candidate string-aware trailing-comma repair): runs ONLY on text outside Stage 1's
    strictly decoded spans, starting with fresh string state at each ``{`` offset (so an unmatched
    quote in surrounding prose can neither alter a strictly decoded verdict nor corrupt string state
    for a trailing-comma candidate). Strips trailing commas immediately before ``}`` or ``]`` outside
    double-quoted JSON strings (following a value token, never leading or double commas) and runs
    ``raw_decode`` (with duplicate-key rejection) + schema validation. Tagged
    ``parse_mode="json_repaired"``.
  - Stage 2b (per-candidate sequential top-level member parser on residual text outside Stage 1 +
    Stage 2a spans when verdict keys remain, e.g. unescaped quotes in ``summary``): isolates each
    top-level ``{...}`` candidate independently (refusing verdict keys outside balanced ``{...}``
    objects or unclosed objects) and parses its direct top-level members sequentially from ``{`` to
    ``}`` with strict JSON key decoding, duplicate-key rejection (blocking e.g.
    ``"claims":null,"claims":[]``), and strict JSON value decoding (allowing trailing-comma repair
    inside array/object values and one optional trailing comma before ``}``). Only for ``"summary"``
    or ``"id"`` string values that fail strict decoding on unescaped interior quotes, checks
    candidate closing ``"`` boundaries followed by ``}`` or ``,`` without crossing any ``{``,
    ``}``, or unescaped ``"<key>":`` JSON member token (requiring at least one unescaped interior
    quote to repair, escaping only those quotes, and decoding via ``json.loads`` so invalid
    escapes like ``\\q`` fail closed while valid escapes like ``\\n`` decode accurately; and
    committing immediately if strict decoding lands directly before ``,``, ``}``, or another
    ``"<key>":`` token, so a malformed string or missing comma can never merge two objects or
    hide a duplicate member) and requires **exactly one** complete admissible member-sequence
    parse through ``}`` with zero trailing bytes before validating the assembled dict through the
    exact same ``_validate_verdict`` used by Stage 1. All recovered verdicts across Stages 1, 2a,
    and 2b must agree on one canonical signature. Tagged ``parse_mode="regex_fallback"`` when
    Stage 2b alone recovers the verdict.
  - Deliberately NOT read: free-form prose lacking JSON key/value syntax, out-of-range or boolean
    scores, unrecognised or non-string enum values, ``unique_design_catches`` unsupported by
    recoverable qualifying claims, or outputs missing any of ``value``, ``noise``, or
    ``unique_design_catches`` (fail closed, never zero-filled).

GEMINI CLONE RESIDUAL:
  - As documented in ``lib/ludics/agy.py``, ``agy`` has no headless read-only permission mode, so
    Gemini judges run with ``--dangerously-skip-permissions`` in a disposable remote-less local
    clone at the verified merge SHA (removed on exit/SIGTERM). That clone isolates the served
    checkout; it does not sandbox host filesystem or network calls beyond the prompt's read-only
    and untrusted-data directives.

CROSS-WAVE LEDGER, THRESHOLD, AND SPOT-CHECK:
  - Versioned JSON ledger (default ``<cfg.state>/critique-audit.json``, locked with ``fcntl.flock``
    and written via ``wavebrief.write_atomically``). Entries key on ``(repository, wave, task,
    merge_sha)``, reusing already-scored rows on rerun unless ``--force``. Retains each entry's
    critique and worker answers so the ledger travels cleanly across coordinator boxes.
  - Grouping is by underlying identified worker model (splitting ``model/effort`` into
    ``worker_model`` and ``worker_effort``); rows lacking an explicit worker model stay visible
    as ``(unidentified <kind>)`` but are excluded from cross-model comparisons, readiness, and
    spot-check selection. Reports exact per-model means and per-judge-family slices without
    hard-coding a numeric tolerance for "about two". Readiness requires ``>= 6`` valid critiques
    (including genuine zero-catch verdicts) per identified worker model across at least two models.
  - On first crossing, one spot-check packet (``highest``, ``lowest``, and one ``random`` remaining
    critique across identified models) is frozen in the ledger with full snapshots of each selected
    verdict (including per-claim judgments), critique, and worker answer; the report displays that
    frozen evidence directly so retries, ``--force`` re-audits, and missing scratch directories
    never mutate or break the reviewed packet. ``--record-decision agree|disagree --reason <text>``
    records the maintainer's verdict against that packet (identical retries are idempotent; a
    conflicting second decision is refused so a recorded disagreement stays closed with no switch).

Exit: 0 clean (including 0 eligible tasks in the wave, printing the running ledger); 1 missing or
refused board, corrupt ledger, no frozen packet for ``--record-decision``, or all eligible tasks
failed; 2 usage or non-neutral ``--judge``; 3 partial success with task errors recorded; 4 anchor
unreachable.
"""

import collections
import contextlib
import fcntl
import json
import os
import random
import re
import secrets
import shlex
import shutil
import signal
import statistics
import subprocess
import tempfile
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, assert_never, cast

from ludics import agy, bgrun, claude as claude_cli, cli, proc
from ludics.fleetworker import takeover, waveab, waveabpairs, wavedrive, wavereview
from ludics.fleetworker.config import Config
from ludics.fleetworker.identity import die
from ludics.fleetworker.transport import err
from ludics.fleetworker.wave import KINDS, REVIEW_NAME, USAGE as WAVE_USAGE, WORD, Wave, load_wave, utc_now
from ludics.fleetworker.wavebrief import Part, render, write_atomically
from ludics.fleetworker.waveprep import TEMPLATES
from ludics.peerplan import plan
from ludics.prreview import core as prcore

VERSION = 1
RUBRIC_VERSION = 1
MIN_CRITIQUES_PER_MODEL = 6
DEFAULT_TIMEOUT = 1800

FAMILIES: tuple[str, ...] = ("gemini", "claude", "codex")
FAMILY_TOOL: dict[str, str] = {"gemini": "agy", "claude": "claude", "codex": "codex"}
DEFAULT_JUDGE_MODELS: dict[str, tuple[str, str]] = {
    "gemini": ("gemini-4-neon-high", ""),
    "claude": ("opus", "high"),
    "codex": ("gpt-6.2-sol", "high"),
}

# Shipped templates under issue-wave/templates/critique-audit/ (checked by checkprompts/brieftemplate.py).
CRITIQUE_AUDIT_PART_NAMES: dict[str, frozenset[str]] = {
    "prompt.md": frozenset({"REPO", "CHECKOUT", "DIR", "DIRECTION", "ID"}),
    "direction.md": frozenset(),
}

VALID_REAL = frozenset({"yes", "partly", "no"})
VALID_KIND = frozenset({"design", "test", "evidence", "process", "other"})
VALID_OUTCOME = frozenset({"improved", "no-effect", "rebutted-correctly", "wrongly-adopted", "wrongly-rejected"})

_ISSUE_REF_RE = re.compile(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)")
_PR_NUMBER_RE = re.compile(r"[1-9][0-9]*")
_INT_RE = re.compile(r"-?[0-9]+")
_POS_INT_RE = re.compile(r"[1-9][0-9]*")
_ISSUECOMMENT_URL_RE = re.compile(r"#issuecomment-([0-9]+)")
_RECONCILED_HEADING_RE = re.compile(r"^##\s+Reconciled\s+plan\b", re.IGNORECASE)
_FROM_SECTION_RE = re.compile(r"^##+\s+From\s+the\s+(?:critique|second\s+plan)\b", re.IGNORECASE | re.MULTILINE)

# Stage 2b candidate-boundary patterns (member parsing itself uses strict JSONDecoder;
# backslash parity on quotes is checked via _is_unescaped_quote rather than negative lookbehind).
_VERDICT_KEYS = frozenset({"claims", "value", "noise", "unique_design_catches"})
_SOFT_QUOTE_KEYS = frozenset({"summary", "id"})
_RE_VERDICT_KEY = re.compile(r'"(?:claims|value|noise|unique_design_catches)"\s*:')
_RE_CLAIMS_START = re.compile(r'"claims"\s*:\s*\[')
_RE_KEY_COLON = re.compile(r'"(?:[^"\\]|\\.)+"\s*:')
_RE_NEXT_OBJ = re.compile(r"\s*\{")


@dataclass(frozen=True)
class Options:
    wave_path: str
    out_dir: str | None
    table_path: str | None
    judge: str | None
    judge_models: dict[str, str]
    judge_effort: str
    direction_path: str | None
    timeout: int
    seed: int | None
    record_decision: str | None
    reason: str
    force: bool
    dry_run: bool
    as_json: bool


@dataclass(frozen=True)
class GatheredTask:
    task: str
    wave: str
    repository: str
    issue: str
    pr: str
    merge_sha: str
    worker_kind: str
    worker_model: str
    worker_effort: str
    worker_profile: str
    planner_model: str
    planner_family: str | None
    planner_delivered: bool
    critic_model: str
    critic_family: str
    plan_dir: str
    in_dir: str
    has_reconciled_comment: bool
    critique_text: str
    reconciled_answer_text: str

    @property
    def entry_key(self) -> str:
        return f"{self.repository}:{self.wave}:{self.task}:{self.merge_sha}"


@dataclass(frozen=True)
class JudgeOutcome:
    judge_family: str
    judge_model: str
    judge_effort: str
    verdict: dict[str, Any]
    parse_mode: str


# --- argument parsing -----------------------------------------------------------------------------

def parse_args(args: list[str]) -> Options:
    wave_paths: list[str] = []
    out_dir: str | None = None
    table_path: str | None = None
    judge: str | None = None
    raw_judge_models: list[str] = []
    judge_effort = ""
    direction_path: str | None = None
    timeout = DEFAULT_TIMEOUT
    timeout_set = False
    seed: int | None = None
    record_decision: str | None = None
    reason = ""
    force = False
    dry_run = False
    as_json = False

    i = 0
    while i < len(args):
        word = args[i]
        if word == "--force":
            force = True
            i += 1
        elif word == "--dry-run":
            dry_run = True
            i += 1
        elif word == "--json":
            as_json = True
            i += 1
        elif word == "--out":
            if i + 1 >= len(args):
                die(f"wave audit-critiques: --out requires a directory path; usage: {WAVE_USAGE}")
            if out_dir is not None:
                die("wave audit-critiques: --out may be given at most once")
            out_dir = os.path.abspath(args[i + 1])
            i += 2
        elif word == "--table":
            if i + 1 >= len(args):
                die(f"wave audit-critiques: --table requires a file path; usage: {WAVE_USAGE}")
            if table_path is not None:
                die("wave audit-critiques: --table may be given at most once")
            table_path = os.path.abspath(args[i + 1])
            i += 2
        elif word == "--judge":
            if i + 1 >= len(args):
                die(f"wave audit-critiques: --judge requires one of {', '.join(FAMILIES)}")
            if judge is not None:
                die("wave audit-critiques: --judge may be given at most once")
            val = args[i + 1]
            if val not in FAMILIES:
                die(f"wave audit-critiques: --judge must be one of {', '.join(FAMILIES)}, not {val!r}")
            judge = val
            i += 2
        elif word == "--judge-model":
            if i + 1 >= len(args):
                die("wave audit-critiques: --judge-model requires <family>=<model> or <model>")
            raw_judge_models.append(args[i + 1])
            i += 2
        elif word == "--judge-effort":
            if i + 1 >= len(args):
                die("wave audit-critiques: --judge-effort requires a value")
            if judge_effort:
                die("wave audit-critiques: --judge-effort may be given at most once")
            val = args[i + 1]
            if not REVIEW_NAME.fullmatch(val):
                die(f"wave audit-critiques: --judge-effort must match {REVIEW_NAME.pattern}, got {val!r}")
            judge_effort = val
            i += 2
        elif word == "--direction":
            if i + 1 >= len(args):
                die("wave audit-critiques: --direction requires a file path")
            if direction_path is not None:
                die("wave audit-critiques: --direction may be given at most once")
            direction_path = os.path.abspath(args[i + 1])
            i += 2
        elif word == "--timeout":
            if i + 1 >= len(args):
                die("wave audit-critiques: --timeout requires positive whole seconds")
            if timeout_set:
                die("wave audit-critiques: --timeout may be given at most once")
            raw_t = args[i + 1]
            if not _POS_INT_RE.fullmatch(raw_t):
                die(f"wave audit-critiques: --timeout takes positive whole seconds, not {raw_t!r}")
            timeout = int(raw_t)
            timeout_set = True
            i += 2
        elif word == "--seed":
            if i + 1 >= len(args):
                die("wave audit-critiques: --seed requires an integer")
            if seed is not None:
                die("wave audit-critiques: --seed may be given at most once")
            raw_s = args[i + 1]
            if not _INT_RE.fullmatch(raw_s):
                die(f"wave audit-critiques: --seed takes an integer, not {raw_s!r}")
            seed = int(raw_s)
            i += 2
        elif word == "--record-decision":
            if i + 1 >= len(args):
                die("wave audit-critiques: --record-decision requires agree or disagree")
            if record_decision is not None:
                die("wave audit-critiques: --record-decision may be given at most once")
            val = args[i + 1]
            if val not in ("agree", "disagree"):
                die(f"wave audit-critiques: --record-decision must be agree or disagree, not {val!r}")
            record_decision = val
            i += 2
        elif word == "--reason":
            if i + 1 >= len(args):
                die("wave audit-critiques: --reason requires text")
            if reason:
                die("wave audit-critiques: --reason may be given at most once")
            val = args[i + 1]
            if not val.strip() or not val.isprintable() or "\n" in val:
                die("wave audit-critiques: --reason must be a nonblank single line of printable text")
            reason = val.strip()
            i += 2
        elif word.startswith("--"):
            die(f"wave audit-critiques: unknown option {word}; usage: {WAVE_USAGE}")
        else:
            wave_paths.append(word)
            i += 1

    if len(wave_paths) != 1:
        die(f"wave audit-critiques: expected exactly one <wave.json>; usage: {WAVE_USAGE}")
    if record_decision is not None and not reason:
        die("wave audit-critiques: --record-decision requires --reason <text>")
    if reason and record_decision is None:
        die("wave audit-critiques: --reason requires --record-decision agree|disagree")
    if record_decision is not None and dry_run:
        die("wave audit-critiques: --record-decision cannot be combined with --dry-run")

    judge_models: dict[str, str] = {}
    for spec in raw_judge_models:
        if "=" in spec:
            fam, _, model = spec.partition("=")
            if fam not in FAMILIES:
                die(f"wave audit-critiques: --judge-model family must be one of {', '.join(FAMILIES)}, not {fam!r}")
        else:
            model = spec
            fam = judge if judge is not None else model_family(model)
        if not REVIEW_NAME.fullmatch(model):
            die(f"wave audit-critiques: --judge-model model must match {REVIEW_NAME.pattern}, got {model!r}")
        if fam in judge_models:
            die(f"wave audit-critiques: --judge-model for {fam} given twice")
        if fam == "gemini" and not plan.is_gemini(model):
            die(f"wave audit-critiques: --judge-model for gemini must start with 'gemini-', got {model!r}")
        if fam == "claude" and not plan.is_claude(model):
            die(f"wave audit-critiques: --judge-model for claude must be a claude model, got {model!r}")
        if fam == "codex" and (plan.is_claude(model) or plan.is_gemini(model)):
            die(f"wave audit-critiques: --judge-model for codex cannot be a claude/gemini model, got {model!r}")
        judge_models[fam] = model

    if judge == "gemini" and judge_effort:
        die("wave audit-critiques: --judge-effort is not used with --judge gemini (its agy slug carries its effort)")

    return Options(
        wave_path=wave_paths[0],
        out_dir=out_dir,
        table_path=table_path,
        judge=judge,
        judge_models=judge_models,
        judge_effort=judge_effort,
        direction_path=direction_path,
        timeout=timeout,
        seed=seed,
        record_decision=record_decision,
        reason=reason,
        force=force,
        dry_run=dry_run,
        as_json=as_json,
    )


# --- neutral-family judge selection ---------------------------------------------------------------

def model_family(model: str) -> str:
    """Closed family mapping matching ``peerplan/plan.py`` and ``preflight.py``."""
    base = model.split("/", 1)[0].strip()
    if plan.is_claude(base):
        return "claude"
    if plan.is_gemini(base):
        return "gemini"
    return "codex"


def worker_family_of(kind: str | None, model: str | None) -> str | None:
    if kind and kind in KINDS:
        return kind
    if model and model.strip():
        return model_family(model)
    return None


def _default_cli_available(tool: str) -> bool:
    return proc.command_argv(tool) is not None


def select_neutral_judge(
    worker_family: str,
    critic_family: str,
    planner_family: str | None = None,
    *,
    forced_judge: str | None = None,
    cli_available: Callable[[str], bool] | None = None,
) -> tuple[str | None, str]:
    """Select an admissible neutral judge family per NEUTRAL-JUDGE SELECTION BOUNDARY.

    Returns ``(family, "")`` on selection, or ``(None, reason)`` on refusal.
    """
    check_cli = cli_available if cli_available is not None else _default_cli_available
    contestants = {worker_family, critic_family}
    if forced_judge is not None:
        if forced_judge not in FAMILIES:
            return None, f"unknown judge family {forced_judge!r}"
        if forced_judge in contestants:
            return None, (
                f"--judge {forced_judge} is not neutral to contestants "
                f"(worker={worker_family}, critic={critic_family})"
            )
        tool = FAMILY_TOOL[forced_judge]
        if not check_cli(tool):
            return None, f"neutral judge {forced_judge} CLI ({tool}) is absent from PATH"
        return forced_judge, ""

    admissible = [fam for fam in FAMILIES if fam not in contestants]
    if not admissible:
        return None, f"no neutral judge family outside contestants (worker={worker_family}, critic={critic_family})"

    if len(admissible) > 1 and planner_family in admissible:
        ordered = [fam for fam in admissible if fam != planner_family] + [planner_family]
    else:
        ordered = admissible

    for fam in ordered:
        if check_cli(FAMILY_TOOL[fam]):
            return fam, ""

    missing = ", ".join(f"{fam} ({FAMILY_TOOL[fam]})" for fam in ordered)
    return None, f"no neutral judge CLI available on PATH (needed one of: {missing})"


# --- JSON extraction and fallback -----------------------------------------------------------------

def unwrap_provider_output(family: str, raw: str) -> tuple[str, str]:
    """Extract the model's final text from a provider CLI's output envelope."""
    if family == "gemini":
        text, _, why = agy.result(raw)
        if text and not why:
            return text, ""
        # Also accept single-JSON ``agy --output-format json`` envelopes.
        try:
            doc: Any = json.loads(raw)
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            resp = cast(dict[str, Any], doc).get("response")
            if isinstance(resp, str) and resp.strip():
                return resp, ""
        return "", why or "agy returned no response"
    if family == "claude":
        text, _, failed = plan.claude_result(raw)
        if text.strip() and not failed:
            return text, ""
        if failed:
            return "", "claude returned an error result"
        return "", "claude returned an empty result"
    if family == "codex":
        if raw.strip():
            return raw, ""
        return "", "codex returned empty output"
    return "", f"unknown judge family {family!r}"


def _is_strict_int(val: Any) -> bool:
    return type(val) is int


def _validate_claim(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    obj = cast(dict[str, Any], raw)
    claim_text = obj.get("claim")
    real = obj.get("real")
    misattributed = obj.get("misattributed")
    kind = obj.get("kind")
    review_would_catch = obj.get("review_would_catch")
    outcome = obj.get("outcome")
    note = obj.get("note", "")
    if not isinstance(claim_text, str):
        return None
    if not (isinstance(real, str) and isinstance(kind, str) and isinstance(outcome, str)):
        return None
    if real not in VALID_REAL or kind not in VALID_KIND or outcome not in VALID_OUTCOME:
        return None
    if type(misattributed) is not bool or type(review_would_catch) is not bool:
        return None
    if not isinstance(note, str):
        return None
    return {
        "claim": claim_text,
        "real": real,
        "misattributed": misattributed,
        "kind": kind,
        "review_would_catch": review_would_catch,
        "outcome": outcome,
        "note": note,
    }


def _qualifying_design_claims(claims: list[dict[str, Any]]) -> int:
    return sum(
        1 for c in claims
        if c["real"] in ("yes", "partly") and c["kind"] == "design" and not c["review_would_catch"]
    )


def _validate_verdict(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    obj = cast(dict[str, Any], raw)
    claims_raw = obj.get("claims")
    value = obj.get("value")
    noise = obj.get("noise")
    unique = obj.get("unique_design_catches")
    if not isinstance(claims_raw, list):
        return None
    if not (_is_strict_int(value) and 1 <= cast(int, value) <= 5):
        return None
    if not (_is_strict_int(noise) and 1 <= cast(int, noise) <= 5):
        return None
    if not (_is_strict_int(unique) and cast(int, unique) >= 0):
        return None

    claims: list[dict[str, Any]] = []
    for item in cast(list[Any], claims_raw):
        checked = _validate_claim(item)
        if checked is None:
            return None
        claims.append(checked)
    if cast(int, unique) > _qualifying_design_claims(claims):
        return None

    patterns_raw = obj.get("misguided_patterns", [])
    if not isinstance(patterns_raw, list) or not all(isinstance(p, str) for p in cast(list[Any], patterns_raw)):
        return None
    summary = obj.get("summary", "")
    if not isinstance(summary, str):
        return None
    vid = obj.get("id", "")
    if not isinstance(vid, str):
        return None

    return {
        "id": vid,
        "claims": claims,
        "value": cast(int, value),
        "noise": cast(int, noise),
        "unique_design_catches": cast(int, unique),
        "misguided_patterns": list(cast(list[str], patterns_raw)),
        "summary": summary,
    }


def _verdict_signature(verdict: dict[str, Any]) -> str:
    """Canonical signature for collapsing equivalent duplicate JSON verdict objects."""
    core = {
        "claims": verdict["claims"],
        "value": verdict["value"],
        "noise": verdict["noise"],
        "unique_design_catches": verdict["unique_design_catches"],
    }
    return json.dumps(core, sort_keys=True, separators=(",", ":"))


def _strip_trailing_commas_with_map(text: str) -> tuple[str, list[int]]:
    """Remove trailing commas immediately before ``}`` or ``]`` outside double-quoted JSON strings.

    Only strips a comma following a value token (not ``{``, ``[``, ``,``, or ``:``), so leading
    commas (``[,]``), empty values (``{"a":,}``), and double commas (``,,}``) remain invalid.
    Returns ``(repaired_text, orig_index_map)`` where ``orig_index_map[k]`` is the index in
    ``text`` of ``repaired_text[k]``.
    """
    out: list[str] = []
    idx_map: list[int] = []
    n = len(text)
    in_str = False
    escaped = False
    last_sig = ""
    i = 0
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            idx_map.append(i)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
                last_sig = '"'
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            idx_map.append(i)
            i += 1
            continue
        if ch == "," and last_sig not in ("", "{", "[", ",", ":"):
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        idx_map.append(i)
        if ch not in " \t\r\n":
            last_sig = ch
        i += 1
    return "".join(out), idx_map


class _DuplicateKeyError(ValueError):
    """Raised when a JSON object contains duplicate keys."""


def _no_duplicate_keys_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _DuplicateKeyError(f"duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _scan_json_verdicts(text: str) -> tuple[list[dict[str, Any]], list[tuple[int, int]], bool]:
    """Scan every ``{`` offset with ``raw_decode`` (rejecting duplicate keys), returning
    ``(valid_verdicts, valid_spans, saw_invalid)``.
    """
    dec = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys_hook)
    plain_dec = json.JSONDecoder()
    valid_objs: list[dict[str, Any]] = []
    valid_spans: list[tuple[int, int]] = []
    saw_invalid_verdict_json = False
    pos = text.find("{")
    while pos != -1:
        try:
            obj, end = dec.raw_decode(text, pos)
        except _DuplicateKeyError:
            try:
                plain_obj, end = plain_dec.raw_decode(text, pos)
            except ValueError:
                saw_invalid_verdict_json = True
                pos = text.find("{", pos + 1)
                continue
            if isinstance(plain_obj, dict) and (set(cast(dict[str, Any], plain_obj)) & _VERDICT_KEYS):
                saw_invalid_verdict_json = True
            pos = text.find("{", end)
            continue
        except ValueError:
            pos = text.find("{", pos + 1)
            continue
        checked = _validate_verdict(obj)
        if checked is not None:
            valid_objs.append(checked)
            valid_spans.append((pos, end))
            pos = text.find("{", end)
        else:
            if isinstance(obj, dict) and (set(cast(dict[str, Any], obj)) & _VERDICT_KEYS):
                saw_invalid_verdict_json = True
            pos = text.find("{", pos + 1)
    return valid_objs, valid_spans, saw_invalid_verdict_json


def _span_containing(pos: int, spans: list[tuple[int, int]]) -> tuple[int, int] | None:
    """Return the first ``(start, end)`` span in ``spans`` covering ``pos``, or ``None``."""
    for s, e in spans:
        if s <= pos < e:
            return (s, e)
    return None


def _scan_repaired_verdicts(
    text: str,
    *,
    skip_spans: list[tuple[int, int]] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[int, int]], bool]:
    """Scan undecoded ``{`` offsets on unmodified ``text`` with fresh per-candidate trailing-comma repair."""
    skips = skip_spans or []
    dec = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys_hook)
    plain_dec = json.JSONDecoder()
    valid_objs: list[dict[str, Any]] = []
    valid_spans: list[tuple[int, int]] = []
    saw_invalid_verdict_json = False
    pos = text.find("{")
    while pos != -1:
        hit = _span_containing(pos, skips)
        if hit is not None:
            pos = text.find("{", hit[1])
            continue
        repaired_slice, idx_map = _strip_trailing_commas_with_map(text[pos:])
        try:
            obj, rep_end = dec.raw_decode(repaired_slice, 0)
        except _DuplicateKeyError:
            try:
                plain_obj, rep_end = plain_dec.raw_decode(repaired_slice, 0)
            except ValueError:
                saw_invalid_verdict_json = True
                pos = text.find("{", pos + 1)
                continue
            orig_end = pos + idx_map[rep_end - 1] + 1
            if isinstance(plain_obj, dict) and (set(cast(dict[str, Any], plain_obj)) & _VERDICT_KEYS):
                saw_invalid_verdict_json = True
            pos = text.find("{", orig_end)
            continue
        except ValueError:
            pos = text.find("{", pos + 1)
            continue
        orig_end = pos + idx_map[rep_end - 1] + 1
        checked = _validate_verdict(obj)
        if checked is not None:
            valid_objs.append(checked)
            valid_spans.append((pos, orig_end))
            pos = text.find("{", orig_end)
        else:
            if isinstance(obj, dict) and (set(cast(dict[str, Any], obj)) & _VERDICT_KEYS):
                saw_invalid_verdict_json = True
            pos = text.find("{", pos + 1)
    return valid_objs, valid_spans, saw_invalid_verdict_json


def _outside_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """Return all text outside the decoded ``(start, end)`` spans."""
    parts: list[str] = []
    cursor = 0
    for s, e in spans:
        if s > cursor:
            parts.append(text[cursor:s])
        cursor = max(cursor, e)
    if cursor < len(text):
        parts.append(text[cursor:])
    return "\n".join(parts)


def _find_matching_bracket(tail: str) -> int:
    """Find the closing ``]`` matching an already-consumed ``[``, respecting JSON string escapes."""
    depth = 1
    in_str = False
    escaped = False
    for idx, ch in enumerate(tail):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _skip_ws(text: str, pos: int) -> int:
    n = len(text)
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _is_unescaped_quote(text: str, pos: int) -> bool:
    """Return True if ``text[pos] == '"'`` and is preceded by an even number of backslashes."""
    if text[pos] != '"':
        return False
    slashes = 0
    j = pos - 1
    while j >= 0 and text[j] == "\\":
        slashes += 1
        j -= 1
    return (slashes % 2) == 0


def _has_verdict_key(text: str) -> bool:
    """Return True if ``text`` contains any unescaped verdict key token."""
    return any(_is_unescaped_quote(text, m.start()) for m in _RE_VERDICT_KEY.finditer(text))


def _contains_key_colon(raw_val: str) -> bool:
    """Return True if ``raw_val`` contains any unescaped ``"<key>":`` JSON member token."""
    return any(_is_unescaped_quote(raw_val, m.start()) for m in _RE_KEY_COLON.finditer(raw_val))


def _decode_unescaped_quote_string(raw_val: str) -> str | None:
    """Escape only unescaped interior ``"`` characters in ``raw_val`` and decode via ``json.loads``.

    Requires at least one unescaped interior ``"`` (refusing strings that failed strict decoding
    for another reason, such as an invalid escape like ``\\q``), and validates all remaining JSON
    escapes via ``json.loads``.
    """
    out: list[str] = []
    repaired = 0
    for idx, ch in enumerate(raw_val):
        if ch == '"' and _is_unescaped_quote(raw_val, idx):
            out.append('\\"')
            repaired += 1
        else:
            out.append(ch)
    if repaired == 0:
        return None
    try:
        decoded: Any = json.loads(f'"{"".join(out)}"')
    except ValueError:
        return None
    return decoded if isinstance(decoded, str) else None


def _find_candidate_object_end(text: str, start: int) -> int:
    """Find the exclusive end index of a top-level ``{...}`` Stage 2b candidate starting at ``start``.

    Skips balanced ``"claims": [...]`` arrays via string-aware bracket matching so braces inside
    claim strings never perturb depth. Pass 1 tracks double-quoted strings and aborts if an
    unescaped quote leaves string state open across a literal newline (illegal in JSON strings) or
    reaches EOF; Pass 2 then closes on raw brace depth while still skipping ``"claims": [...]``.
    Returns ``-1`` if no closing ``}`` matches.
    """
    n = len(text)
    # Pass 1: string-aware brace scan (abort on illegal unescaped newline inside string).
    depth = 1
    in_str = False
    escaped = False
    i = start + 1
    while i < n:
        if not in_str and depth == 1 and _is_unescaped_quote(text, i):
            m_cl = _RE_CLAIMS_START.match(text, i)
            if m_cl is not None:
                close_idx = _find_matching_bracket(text[m_cl.end():])
                if close_idx == -1:
                    return -1
                i = m_cl.end() + close_idx + 1
                continue
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            elif ch in "\r\n":
                break
            elif ch == "}" and depth == 1 and _RE_NEXT_OBJ.match(text, i + 1) is not None:
                break
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1

    # Pass 2: raw brace depth outside balanced "claims": [...] arrays (handles odd unescaped quotes).
    depth = 1
    i = start + 1
    while i < n:
        if depth == 1 and _is_unescaped_quote(text, i):
            m_cl = _RE_CLAIMS_START.match(text, i)
            if m_cl is not None:
                close_idx = _find_matching_bracket(text[m_cl.end():])
                if close_idx == -1:
                    return -1
                i = m_cl.end() + close_idx + 1
                continue
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _split_stage2b_candidates(
    text: str,
    *,
    skip_spans: list[tuple[int, int]] | None = None,
) -> tuple[list[str] | None, str]:
    """Isolate top-level ``{...}`` verdict candidates on unmodified ``text``, skipping ``skip_spans``.

    Every candidate keeps its original unmodified contents (so any decoded child remains present
    when validating its parent). Fails closed if any verdict key appears outside a balanced
    ``{...}`` object or if a candidate object is unclosed.
    """
    skips = skip_spans or []
    candidates: list[str] = []
    cursor = 0
    while True:
        pos = text.find("{", cursor)
        if pos == -1:
            if _has_verdict_key(text[cursor:]):
                return None, "verdict keys outside balanced JSON object"
            break
        hit = _span_containing(pos, skips)
        if hit is not None:
            if _has_verdict_key(text[cursor:hit[0]]):
                return None, "verdict keys outside balanced JSON object"
            cursor = hit[1]
            continue
        if _has_verdict_key(text[cursor:pos]):
            return None, "verdict keys outside balanced JSON object"
        end = _find_candidate_object_end(text, pos)
        if end == -1:
            if _has_verdict_key(text[pos:]):
                return None, "unclosed verdict object"
            break
        chunk = text[pos:end]
        inner_skips = [(s - pos, e - pos) for s, e in skips if pos <= s and e <= end]
        undecoded_chunk = _outside_spans(chunk, inner_skips) if inner_skips else chunk
        if _has_verdict_key(undecoded_chunk):
            candidates.append(chunk)
        cursor = end
    if not candidates:
        return None, "no verdict candidate object found"
    return candidates, ""


def _parse_stage2b(text: str) -> tuple[dict[str, Any] | None, str]:
    """Sequential top-level object-member parser for one isolated ``{...}`` candidate.

    Walks ``text`` member-by-member from ``{`` to ``}`` with strict JSON key decoding, duplicate-key
    rejection, and strict value decoding (with trailing-comma repair on nested ``[...]``/``{...}``
    values and an optional single trailing comma before ``}``). Only for ``"summary"`` or ``"id"``
    string values that fail strict decoding on unescaped interior quotes, explores closing ``"``
    boundaries followed by ``}`` or ``,`` and requires **exactly one** complete member-sequence
    parse through ``}`` with zero trailing bytes, then validates via ``_validate_verdict``.
    """
    s = text.strip()
    n = len(s)
    if n < 2 or s[0] != "{" or s[-1] != "}":
        return None, "candidate is not a braced JSON object"

    dec = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys_hook)
    results: list[dict[str, Any]] = []

    def _walk(pos: int, obj: dict[str, Any]) -> None:
        if len(results) >= 2:
            return
        pos = _skip_ws(s, pos)
        if pos >= n:
            return
        if s[pos] == "}":
            if _skip_ws(s, pos + 1) == n:
                results.append(dict(obj))
            return
        if s[pos] != '"':
            return
        try:
            key, key_end = dec.raw_decode(s, pos)
        except ValueError:
            return
        if not isinstance(key, str) or key in obj:
            return
        pos = _skip_ws(s, key_end)
        if pos >= n or s[pos] != ":":
            return
        val_start = _skip_ws(s, pos + 1)
        if val_start >= n:
            return

        def _continue_after(val: Any, val_end: int) -> None:
            after = _skip_ws(s, val_end)
            if after >= n:
                return
            next_obj = {**obj, key: val}
            if s[after] == "}":
                if _skip_ws(s, after + 1) == n:
                    results.append(next_obj)
                return
            if s[after] != ",":
                return
            nxt = _skip_ws(s, after + 1)
            if nxt >= n:
                return
            if s[nxt] == "}":
                if _skip_ws(s, nxt + 1) == n:
                    results.append(next_obj)
                return
            if s[nxt] == '"':
                _walk(nxt, next_obj)

        # Path A: strict JSON value (or trailing-comma-repaired [...]/ {...} value).
        parsed_a = False
        val_a: Any = None
        end_a = -1
        try:
            val_a, end_a = dec.raw_decode(s, val_start)
            parsed_a = True
        except _DuplicateKeyError:
            return
        except ValueError:
            if s[val_start] in "[{":
                rep_slice, idx_map = _strip_trailing_commas_with_map(s[val_start:])
                try:
                    val_a, rep_end = dec.raw_decode(rep_slice, 0)
                    end_a = val_start + idx_map[rep_end - 1] + 1
                    parsed_a = True
                except ValueError:
                    return
            elif not (key in _SOFT_QUOTE_KEYS and s[val_start] == '"'):
                return

        if parsed_a:
            if key not in _SOFT_QUOTE_KEYS or s[val_start] != '"':
                _continue_after(val_a, end_a)
                return
            after_a = _skip_ws(s, end_a)
            if after_a < n and s[after_a] in ",}":
                # Commit unconditionally to a strictly decoded string followed by a member
                # delimiter so downstream errors (e.g. a duplicate score) propagate rather than
                # being absorbed by later quotes.
                _continue_after(val_a, end_a)
                return
            if after_a < n and _RE_KEY_COLON.match(s, after_a) is not None:
                # Reject a missing comma between a strictly decoded string and the next JSON key.
                return

        # Path B: only when strict decoding of a summary/id string did not land on ',', '}', or
        # another '"<key>":' token, try unescaped-quote closing boundaries strictly beyond end_a
        # without crossing any '{', '}', or unescaped '"<key>":' member token. Stop scanning once
        # a boundary violation is reached so inadmissible later quotes cannot poison an earlier
        # admissible parse.
        if key in _SOFT_QUOTE_KEYS and s[val_start] == '"':
            q_start = end_a if parsed_a else (val_start + 1)
            q = s.find('"', q_start)
            while q != -1 and len(results) < 2:
                if _is_unescaped_quote(s, q):
                    raw_val = s[val_start + 1:q]
                    if "{" in raw_val or "}" in raw_val or _contains_key_colon(raw_val):
                        break
                    after_q = _skip_ws(s, q + 1)
                    if after_q < n and s[after_q] in ",}":
                        decoded_val = _decode_unescaped_quote_string(raw_val)
                        if decoded_val is not None:
                            _continue_after(decoded_val, q + 1)
                q = s.find('"', q + 1)

    _walk(1, {})
    if len(results) > 1:
        return None, "ambiguous unescaped quote boundary in verdict object"
    if not results:
        return None, "fallback member parser rejected malformed verdict object"
    checked = _validate_verdict(results[0])
    if checked is None:
        return None, "recovered verdict object failed schema validation"
    return checked, ""


def parse_verdict_text(text: str) -> tuple[dict[str, Any] | None, str, str]:
    """Parse a judge's response text per JSON EXTRACTION / FALLBACK BOUNDARY.

    Returns ``(verdict, parse_mode, "")`` on success or ``(None, "", reason)`` on failure.
    """
    if not text or not text.strip():
        return None, "", "empty judge response"

    # Stage 1: strict JSON scan. Decoded spans are skipped (never excised) by later stages so any
    # enclosing parent candidate is still validated against its original unmodified contents.
    raw_valid, raw_spans, raw_invalid = _scan_json_verdicts(text)
    if raw_invalid:
        return None, "", "verdict JSON failed schema validation"

    # Stage 2a: per-candidate trailing-comma repair on unmodified text, skipping Stage 1 spans.
    rep_valid, rep_spans, rep_invalid = _scan_repaired_verdicts(text, skip_spans=raw_spans)
    if rep_invalid:
        return None, "", "verdict JSON failed schema validation"

    # Stage 2b: if verdict keys remain outside Stage 1 + Stage 2a spans, isolate and validate every
    # remaining verdict-keyed candidate against its original unmodified contents.
    decoded_spans = sorted([*raw_spans, *rep_spans])
    stage2b_valid: list[dict[str, Any]] = []
    if _has_verdict_key(_outside_spans(text, decoded_spans)):
        candidates, split_err = _split_stage2b_candidates(text, skip_spans=decoded_spans)
        if candidates is None:
            return None, "", f"unparseable verdict candidate ({split_err})"
        for cand in candidates:
            recovered, err_2b = _parse_stage2b(cand)
            if recovered is None:
                return None, "", err_2b
            stage2b_valid.append(recovered)

    all_verdicts = [*raw_valid, *rep_valid, *stage2b_valid]
    if not all_verdicts:
        return None, "", "no valid verdict JSON found"

    sigs = {_verdict_signature(v) for v in all_verdicts}
    if len(sigs) > 1:
        return None, "", f"conflicting JSON verdict objects ({len(sigs)} distinct verdicts)"

    if not rep_valid and not stage2b_valid:
        mode = "json" if len(raw_valid) == 1 else "json_dedup"
    elif not stage2b_valid:
        mode = "json_repaired"
    elif not raw_valid and not rep_valid:
        mode = "regex_fallback"
    else:
        mode = "json_repaired" if rep_valid else "json_dedup"
    return all_verdicts[0], mode, ""


# --- evidence gathering ---------------------------------------------------------------------------

def _read_text(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _nonempty(path: str) -> bool:
    return os.path.isfile(path) and os.path.getsize(path) > 0


def _prep_profile(wave: Wave, task: str) -> str:
    manifest_path = os.path.join(wave.directory, "prep", f"{task}.json")
    try:
        raw: Any = json.loads(_read_text(manifest_path))
    except (OSError, ValueError):
        return ""
    if isinstance(raw, dict):
        prof = cast(dict[str, Any], raw).get("profile")
        if isinstance(prof, str):
            return prof
    return ""


def _peer_plan_delivered(plan_dir: str) -> tuple[bool, str]:
    """Honor ``peerplan/plan.py:critique``'s peer-plan availability rule."""
    peer = os.path.join(plan_dir, "peer-plan.md")
    legacy = os.path.join(plan_dir, "astra-plan.md")
    marker = os.path.join(plan_dir, "plan-run")
    if _nonempty(marker):
        run_dir = _read_text(marker).strip()
        try:
            verdict = plan.settled(run_dir)
        except cli.Exit:
            # Cleaned or moved plan-run directory: fall back to rc file if present.
            rc_path = os.path.join(run_dir, "rc")
            if _nonempty(rc_path) and _read_text(rc_path).strip() == "0" and _nonempty(peer):
                return True, _read_text(peer)
            return False, "(the second planner produced no plan)\n"
        if verdict is not None and verdict.word is bgrun.Word.RC and verdict.status == 0 and _nonempty(peer):
            return True, _read_text(peer)
        return False, "(the second planner produced no plan)\n"
    if _nonempty(peer):
        return True, _read_text(peer)
    if _nonempty(legacy):
        return True, _read_text(legacy)
    return False, "(the second planner produced no plan)\n"


def _critique_delivered(plan_dir: str) -> tuple[bool, str, str]:
    """Honor the paired-planning delivery rule: a critique is delivered only when ``critique.md``
    is non-empty and any recorded ``critique-run`` settled with ``rc=0``."""
    critique_path = os.path.join(plan_dir, "critique.md")
    if not _nonempty(critique_path):
        return False, "", "critique.md missing or empty"
    marker = os.path.join(plan_dir, "critique-run")
    if _nonempty(marker):
        run_dir = _read_text(marker).strip()
        try:
            verdict = plan.settled(run_dir)
        except cli.Exit:
            rc_path = os.path.join(run_dir, "rc")
            if _nonempty(rc_path) and _read_text(rc_path).strip() == "0":
                return True, _read_text(critique_path), ""
            return False, "", "critique-run verdict unreadable (not delivered)"
        if verdict is None:
            return False, "", "critique-run is still live (not delivered)"
        if not (verdict.word is bgrun.Word.RC and verdict.status == 0):
            return False, "", f"critique-run ended {verdict.line.strip()} (not delivered)"
    return True, _read_text(critique_path), ""


def _load_critic_model(plan_dir: str, meta: plan.Meta) -> tuple[str | None, str]:
    """Read ``critic.json`` fail-closed when present; use legacy fallback only when absent."""
    critic_path = os.path.join(plan_dir, "critic.json")
    if os.path.lexists(critic_path):
        try:
            return plan.load_critic(plan_dir).model, ""
        except cli.Exit as exc:
            return None, f"unreadable critic.json ({exc.message})"
    return meta.critic_model or plan.CRITIC_MODEL, ""


def _format_issue_md(issue_doc: dict[str, Any], comments: list[dict[str, Any]]) -> str:
    title = str(issue_doc.get("title") or "")
    body = str(issue_doc.get("body") or "")
    parts = [f"# {title}\n\n{body}\n"]
    for c in comments:
        cbody = c.get("body")
        if isinstance(cbody, str):
            parts.append(f"\n---\n## comment\n{cbody}\n")
    return "".join(parts)


def _first_nonblank_line(text: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s:
            return s
    return ""


def _snapshot_comment_ids(issue_snapshot: dict[str, Any] | None) -> set[str]:
    if issue_snapshot is None:
        return set()
    raw = issue_snapshot.get("comments")
    if not isinstance(raw, list):
        return set()
    ids: set[str] = set()
    for c in cast(list[Any], raw):
        if isinstance(c, dict):
            url = str(cast(dict[str, Any], c).get("url") or "")
            m = _ISSUECOMMENT_URL_RE.search(url)
            if m:
                ids.add(m.group(1))
            cid = cast(dict[str, Any], c).get("id")
            if isinstance(cid, str) and cid:
                ids.add(cid)
    return ids


def _planning_cutoff_iso(plan_dir: str, issue_snapshot: dict[str, Any] | None, launched_at: str | None) -> str:
    """UTC ISO cutoff before which unlinked issue comments are pre-planning (never worker answers).

    Prefers stable timestamps (pre-planning ``issue.json`` comments, then board ``launched_at``)
    over ``plan-brief.md`` filesystem mtime, which can shift when a plan directory is copied.
    """
    if issue_snapshot is not None:
        raw_comments = issue_snapshot.get("comments")
        if isinstance(raw_comments, list) and raw_comments:
            stamps = [
                str(cast(dict[str, Any], c).get("createdAt") or "")
                for c in cast(list[Any], raw_comments)
                if isinstance(c, dict) and isinstance(cast(dict[str, Any], c).get("createdAt"), str)
            ]
            if stamps:
                return max(stamps)
    if launched_at and launched_at.strip():
        return launched_at.strip()
    brief_path = os.path.join(plan_dir, "plan-brief.md")
    if os.path.isfile(brief_path):
        mtime = os.path.getmtime(brief_path)
        return datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ""


def select_reconciled_comment(
    comments: list[dict[str, Any]],
    wave_name: str,
    task: str,
    *,
    pr_body: str = "",
    cutoff_iso: str = "",
    pre_planning_ids: set[str] | None = None,
) -> tuple[str, bool]:
    """Select the worker's posted final reconciled-plan comment answering the critique.

    Resolves an explicit PR-body ``#issuecomment-<id>`` link FIRST (before applying timestamp
    heuristics that can break when a plan directory is copied), excluding only comments already
    present in the pre-planning ``issue.json`` snapshot. Then applies ``cutoff_iso`` to unlinked
    candidates, preferring ``## Reconciled plan (<wave>, <task>)``, ``## Reconciled plan``, and
    ``## From the critique`` / ``## From the second plan``.
    """
    excluded_ids = pre_planning_ids or set()
    nonblank: list[dict[str, Any]] = [
        c for c in comments if isinstance(c.get("body"), str) and str(c["body"]).strip()
    ]

    # 1. Explicit PR-body #issuecomment-<id> link with a reconciled-plan heading (independent of mtime cutoff).
    linked_ids = set(_ISSUECOMMENT_URL_RE.findall(pr_body))
    if linked_ids:
        for c in reversed(nonblank):
            url = str(c.get("url") or "")
            cid = str(c.get("id") or "")
            m_url = _ISSUECOMMENT_URL_RE.search(url)
            url_id = m_url.group(1) if m_url else ""
            if url_id and url_id in linked_ids and url_id not in excluded_ids and cid not in excluded_ids:
                body_text = str(c["body"])
                if _RECONCILED_HEADING_RE.search(_first_nonblank_line(body_text)) or _FROM_SECTION_RE.search(body_text):
                    return body_text, True

    post: list[dict[str, Any]] = []
    for c in nonblank:
        url = str(c.get("url") or "")
        cid = str(c.get("id") or "")
        m_url = _ISSUECOMMENT_URL_RE.search(url)
        if (m_url and m_url.group(1) in excluded_ids) or (cid and cid in excluded_ids):
            continue
        created = c.get("createdAt")
        if cutoff_iso and isinstance(created, str) and created <= cutoff_iso:
            continue
        post.append(c)

    # 2. Exact heading: ## Reconciled plan (<wave>, <task>)
    exact_pat = re.compile(
        rf"^##\s+Reconciled\s+plan\s*\(\s*{re.escape(wave_name)}\s*,\s*{re.escape(task)}\s*\)\s*$",
        re.IGNORECASE,
    )
    exact_hits = [c for c in post if exact_pat.fullmatch(_first_nonblank_line(str(c["body"])))]
    if exact_hits:
        return str(exact_hits[-1]["body"]), True

    # 3. Any post-planning comment with ## Reconciled plan heading
    headed = [c for c in post if _RECONCILED_HEADING_RE.search(_first_nonblank_line(str(c["body"])))]
    if headed:
        return str(headed[-1]["body"]), True

    # 4. Last post-planning comment containing ## From the critique / ## From the second plan
    sectioned = [c for c in post if _FROM_SECTION_RE.search(str(c["body"]))]
    if sectioned:
        return str(sectioned[-1]["body"]), True

    return "(the worker posted no reconciled-plan comment)\n", False


def _gh_json(session: prcore.GhSession, args: list[str]) -> tuple[Any | None, str]:
    res = session.retry("read", args)
    match res:
        case prcore.GhOk(stdout=stdout):
            try:
                return json.loads(stdout), ""
            except ValueError as exc:
                return None, f"gh {' '.join(args[:3])} returned invalid JSON ({exc})"
        case prcore.GhFailed():
            return None, f"gh {' '.join(args[:3])} failed: {session.err_line()}"
        case prcore.GhUnanswered():
            return None, f"gh {' '.join(args[:3])} unanswered: {session.err_line()}"
        case _:
            assert_never(res)


def _merged_diff(session: prcore.GhSession, checkout: str, repo: str, pr: str, merge_sha: str) -> tuple[str, str]:
    """Read the merged PR's landed diff: local ``git diff <mc>^1 <mc>`` ONLY for a genuine merge
    commit (two or more parents, so rebase-merges don't drop earlier commits), else ``gh pr diff``."""
    env = agy.environment()
    has_mc = proc.run_tool("git", ["-C", checkout, "rev-parse", "--verify", "--quiet", f"{merge_sha}^{{commit}}"],
                           stdin=subprocess.DEVNULL, env=env)
    has_p1 = proc.run_tool("git", ["-C", checkout, "rev-parse", "--verify", "--quiet", f"{merge_sha}^1^{{commit}}"],
                           stdin=subprocess.DEVNULL, env=env)
    has_p2 = proc.run_tool("git", ["-C", checkout, "rev-parse", "--verify", "--quiet", f"{merge_sha}^2^{{commit}}"],
                           stdin=subprocess.DEVNULL, env=env)
    if has_mc.rc == 0 and has_p1.rc == 0 and has_p2.rc == 0:
        diff_done = proc.run_tool("git", ["-C", checkout, "diff", f"{merge_sha}^1", merge_sha],
                                  stdin=subprocess.DEVNULL, env=env)
        if diff_done.rc == 0 and diff_done.stdout.strip():
            return diff_done.stdout, ""
    res = session.retry("read", ["pr", "diff", pr, "--repo", repo])
    match res:
        case prcore.GhOk(stdout=stdout):
            if stdout.strip():
                return stdout, ""
            return "", f"could not read merged diff for {repo}#{pr}: empty diff"
        case prcore.GhFailed() | prcore.GhUnanswered():
            return "", f"could not read merged diff for {repo}#{pr}: {session.err_line()}"
        case _:
            assert_never(res)


def _scrub_terms(wave: Wave, worker_model: str, critic_model: str, planner_model: str) -> tuple[str, ...]:
    raw: list[str] = []
    for name in wave.profiles:
        if len(name) >= waveabpairs.MIN_PROFILE_SCRUB_LEN:
            raw.append(name)
    for m in (worker_model, critic_model, planner_model):
        if m:
            raw.append(m)
            base = m.split("/", 1)[0]
            if base and base != m:
                raw.append(base)
    seen: set[str] = set()
    out: list[str] = []
    for term in sorted((t.strip() for t in raw if t.strip()), key=lambda s: (-len(s), s.lower())):
        low = term.lower()
        if low not in seen:
            seen.add(low)
            out.append(term)
    return tuple(out)


def split_model_effort(raw_model: str) -> tuple[str, str]:
    """Split board ``model/effort`` into ``(base_model, effort)`` so effort variants group together."""
    cleaned = raw_model.strip()
    if "/" in cleaned:
        base, _, effort = cleaned.partition("/")
        return base.strip(), effort.strip()
    return cleaned, ""


def _safe_task_dir(out_dir: str, task: str) -> str | None:
    """Return ``<out_dir>/<task>`` only if ``task`` is one safe, non-symlinked directory inside ``out_dir``."""
    if not WORD.fullmatch(task):
        return None
    base_real = os.path.realpath(out_dir)
    target = os.path.join(base_real, task)
    if os.path.islink(target):
        return None
    resolved = os.path.realpath(target)
    try:
        if os.path.commonpath([base_real, resolved]) != base_real or resolved == base_real:
            return None
    except ValueError:
        return None
    return resolved


def _safe_child_dir(parent_dir: str, name: str) -> str | None:
    """Create/validate a non-symlinked child directory resolved strictly inside ``parent_dir``."""
    parent_real = os.path.realpath(parent_dir)
    child = os.path.join(parent_real, name)
    if os.path.islink(child) or (os.path.lexists(child) and not os.path.isdir(child)):
        return None
    os.makedirs(child, exist_ok=True)
    child_real = os.path.realpath(child)
    try:
        if os.path.commonpath([parent_real, child_real]) != parent_real or child_real == parent_real:
            return None
    except ValueError:
        return None
    return child_real


def gather_wave_critiques(
    cfg: Config,
    wave: Wave,
    out_dir: str,
    session: prcore.GhSession,
) -> tuple[list[GatheredTask], list[str], list[str], int]:
    """Read the wave's board and gather evidence for every eligible merged ``paired+critique`` task.

    Returns ``(gathered, omissions, errors, board_rc)`` where ``board_rc != 0`` aborts immediately.
    """
    doc = takeover.board_document(cfg, wave.wave)
    if isinstance(doc, int):
        return [], [], [], doc

    rows = wavedrive.rows_of(doc)
    gathered: list[GatheredTask] = []
    omissions: list[str] = []
    errors: list[str] = []

    for task, fields in rows:
        if fields.get("planning") != "paired+critique":
            continue
        task_out = _safe_task_dir(out_dir, task)
        if task_out is None:
            errors.append(f"{task!r}: invalid task id for staging under {out_dir}")
            continue
        phase = takeover.phase_of(fields)
        if phase != "merged":
            omissions.append(f"{task}: omitted (phase is {phase}, not merged)")
            continue
        plan_dir = fields.get("plan_dir", "").strip()
        if not plan_dir or not os.path.isdir(plan_dir):
            omissions.append(f"{task}: omitted (plan_dir {plan_dir!r} missing or not a directory)")
            continue
        crit_ok, critique_raw, crit_why = _critique_delivered(plan_dir)
        if not crit_ok:
            omissions.append(f"{task}: omitted ({crit_why})")
            continue
        try:
            meta = plan.load_meta(plan_dir)
        except cli.Exit as exc:
            errors.append(f"{task}: cannot read meta.json ({exc.message})")
            continue
        critic_model, critic_err = _load_critic_model(plan_dir, meta)
        if critic_model is None:
            errors.append(f"{task}: {critic_err}")
            continue

        # Pre-critique plan handed to critic (reconciled-plan.md when present, else claude-plan.md).
        reconciled_pre = os.path.join(plan_dir, "reconciled-plan.md")
        first_plan = os.path.join(plan_dir, "claude-plan.md")
        if _nonempty(reconciled_pre):
            worker_plan_raw = _read_text(reconciled_pre)
        elif _nonempty(first_plan):
            worker_plan_raw = _read_text(first_plan)
        else:
            omissions.append(f"{task}: omitted (neither reconciled-plan.md nor claude-plan.md present)")
            continue

        pr = fields.get("pr", "").strip()
        if not _PR_NUMBER_RE.fullmatch(pr):
            omissions.append(f"{task}: omitted (no numeric PR on board row)")
            continue
        repo = fields.get("repository", "").strip() or wave.repository
        board_merge = fields.get("merge", "").strip() or None

        pr_data, pr_err = _gh_json(session, ["pr", "view", pr, "--repo", repo, "--json", "state,mergeCommit,body"])
        if pr_err or not isinstance(pr_data, dict):
            errors.append(f"{task}: {pr_err or 'PR view returned non-object'}")
            continue
        pr_dict = cast(dict[str, Any], pr_data)
        if str(pr_dict.get("state") or "").upper() != "MERGED":
            omissions.append(f"{task}: omitted (PR {repo}#{pr} state is {pr_dict.get('state')!r}, not MERGED)")
            continue
        mc_obj = pr_dict.get("mergeCommit")
        merge_sha = str(cast(dict[str, Any], mc_obj).get("oid") or "") if isinstance(mc_obj, dict) else ""
        if not merge_sha:
            errors.append(f"{task}: PR {repo}#{pr} has no mergeCommit.oid")
            continue
        if not waveab.merge_agrees(board_merge, merge_sha):
            errors.append(f"{task}: board merge {board_merge!r} disagrees with GitHub mergeCommit {merge_sha!r}")
            continue

        diff_text, diff_err = _merged_diff(session, wave.checkout, repo, pr, merge_sha)
        if diff_err:
            errors.append(f"{task}: {diff_err}")
            continue

        m_issue = _ISSUE_REF_RE.fullmatch(meta.issue)
        if m_issue is None:
            errors.append(f"{task}: invalid meta.issue {meta.issue!r}")
            continue
        irepo, inum = m_issue.group(1), m_issue.group(2)
        issue_data, issue_err = _gh_json(session, ["issue", "view", inum, "--repo", irepo, "--json", "title,body,comments"])
        if issue_err or not isinstance(issue_data, dict):
            errors.append(f"{task}: {issue_err or 'issue view returned non-object'}")
            continue
        issue_dict = cast(dict[str, Any], issue_data)

        # Pre-planning snapshot for task.md.
        snapshot_path = os.path.join(plan_dir, "issue.json")
        issue_snapshot: dict[str, Any] | None = None
        if _nonempty(snapshot_path):
            try:
                loaded_snap: Any = json.loads(_read_text(snapshot_path))
                if isinstance(loaded_snap, dict):
                    issue_snapshot = cast(dict[str, Any], loaded_snap)
            except ValueError:
                issue_snapshot = None

        cutoff_iso = _planning_cutoff_iso(plan_dir, issue_snapshot, fields.get("launched_at"))
        live_comments_raw = issue_dict.get("comments")
        live_comments: list[dict[str, Any]] = [
            cast(dict[str, Any], c)
            for c in (cast(list[Any], live_comments_raw) if isinstance(live_comments_raw, list) else [])
            if isinstance(c, dict)
        ]

        if issue_snapshot is not None:
            snap_raw = issue_snapshot.get("comments")
            snap_comments = [
                cast(dict[str, Any], c)
                for c in (cast(list[Any], snap_raw) if isinstance(snap_raw, list) else [])
                if isinstance(c, dict)
            ]
            task_md_raw = _format_issue_md(issue_snapshot, snap_comments)
        else:
            pre_comments = [
                c for c in live_comments
                if cutoff_iso and isinstance(c.get("createdAt"), str) and str(c["createdAt"]) < cutoff_iso
            ]
            task_md_raw = _format_issue_md(issue_dict, pre_comments)

        pr_body = str(pr_dict.get("body") or "")
        reconciled_raw, has_reconciled = select_reconciled_comment(
            live_comments,
            wave.wave,
            task,
            pr_body=pr_body,
            cutoff_iso=cutoff_iso,
            pre_planning_ids=_snapshot_comment_ids(issue_snapshot),
        )

        planner_delivered, second_plan_raw = _peer_plan_delivered(plan_dir)
        critic_family = model_family(critic_model)
        planner_model = meta.model
        planner_family = model_family(planner_model) if planner_delivered and planner_model else None

        worker_kind_raw = fields.get("kind", "").strip()
        worker_model_raw = fields.get("model", "").strip()
        worker_model, worker_effort = split_model_effort(worker_model_raw)
        worker_family = worker_family_of(worker_kind_raw, worker_model_raw)
        if worker_family is None:
            omissions.append(f"{task}: omitted (cannot determine worker family from kind={worker_kind_raw!r}, model={worker_model_raw!r})")
            continue
        worker_profile = _prep_profile(wave, task)

        # Scrub model/family/profile names in prose; leave final.diff intact.
        terms = _scrub_terms(wave, worker_model_raw, critic_model, planner_model)
        in_dir = _safe_child_dir(task_out, "in")
        if in_dir is None:
            errors.append(f"{task}: staging directory under {out_dir} is symlinked or invalid")
            continue
        staged_bad = False
        for fname in ("task.md", "worker-plan.md", "second-plan.md", "critique.md", "reconciled-plan.md", "final.diff"):
            fpath = os.path.join(in_dir, fname)
            if os.path.islink(fpath):
                errors.append(f"{task}: refusing to overwrite symlinked staging file {fpath}")
                staged_bad = True
                break
        if staged_bad:
            continue
        for fname, raw_text in (
            ("task.md", task_md_raw),
            ("worker-plan.md", worker_plan_raw),
            ("second-plan.md", second_plan_raw),
            ("critique.md", critique_raw),
            ("reconciled-plan.md", reconciled_raw),
        ):
            scrubbed, _ = waveabpairs.scrub_text(raw_text, terms)
            write_atomically(os.path.join(in_dir, fname), scrubbed)
        with open(os.path.join(in_dir, "final.diff"), "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(diff_text)

        gathered.append(GatheredTask(
            task=task,
            wave=wave.wave,
            repository=repo,
            issue=meta.issue,
            pr=pr,
            merge_sha=merge_sha,
            worker_kind=worker_family,
            worker_model=worker_model,
            worker_effort=worker_effort,
            worker_profile=worker_profile,
            planner_model=planner_model,
            planner_family=planner_family,
            planner_delivered=planner_delivered,
            critic_model=critic_model,
            critic_family=critic_family,
            plan_dir=plan_dir,
            in_dir=in_dir,
            has_reconciled_comment=has_reconciled,
            critique_text=critique_raw,
            reconciled_answer_text=reconciled_raw,
        ))

    return gathered, omissions, errors, 0


# --- template resolution & judge execution --------------------------------------------------------

def resolve_templates(wave: Wave, direction_override: str | None) -> tuple[Part, str]:
    """Return ``(prompt_part, direction_file_path)``."""
    shipped_dir = os.path.join(TEMPLATES, "critique-audit")
    prompt_path = os.path.join(shipped_dir, "prompt.md")
    wave_prompt = os.path.join(wave.directory, "critique-audit", "prompt.md")
    chosen_prompt = wave_prompt if os.path.isfile(wave_prompt) else prompt_path
    if not os.path.isfile(chosen_prompt):
        die(f"wave audit-critiques: prompt template {shlex.quote(chosen_prompt)} is missing")
    prompt_part = Part(chosen_prompt, _read_text(chosen_prompt))

    if direction_override is not None:
        resolved_override = os.path.abspath(direction_override)
        if not os.path.isfile(resolved_override):
            die(f"wave audit-critiques: --direction {shlex.quote(direction_override)} is not a regular file")
        direction_path = resolved_override
    else:
        wave_dir_file = os.path.join(wave.directory, "critique-audit", "direction.md")
        shipped_dir_file = os.path.join(shipped_dir, "direction.md")
        direction_path = os.path.abspath(wave_dir_file if os.path.isfile(wave_dir_file) else shipped_dir_file)
        if not os.path.isfile(direction_path):
            die(f"wave audit-critiques: direction template {shlex.quote(direction_path)} is missing")
    return prompt_part, direction_path


def render_prompt(prompt_part: Part, *, repo: str, checkout: str, in_dir: str, direction: str, audit_id: str) -> str:
    rendered = render(
        [prompt_part],
        {"REPO": repo, "CHECKOUT": checkout, "DIR": in_dir, "DIRECTION": direction, "ID": audit_id},
    )
    if isinstance(rendered, list):
        raise ValueError("; ".join(rendered))
    return rendered


@contextlib.contextmanager
def _disposable_agy_clone(checkout: str, merge_sha: str, owner: str) -> Generator[str]:
    """Create a disposable ``agy`` clone at exact ``merge_sha`` and remove it on exit/SIGTERM."""
    env = agy.environment()
    res = proc.run_tool("git", ["-C", checkout, "rev-parse", "--verify", "--quiet", f"{merge_sha}^{{commit}}"],
                        stdin=subprocess.DEVNULL, env=env)
    if res.rc != 0 or not res.stdout.strip():
        raise RuntimeError(f"merge commit {merge_sha} is not present in {checkout} (fetch origin first)")
    target_sha = res.stdout.strip()

    parent = tempfile.mkdtemp(prefix="wave-audit-agy-")
    clone_dir = os.path.join(parent, "clone")

    def _cleanup() -> None:
        if os.path.isdir(clone_dir) and agy.owned(clone_dir, owner):
            shutil.rmtree(clone_dir, ignore_errors=True)
        shutil.rmtree(parent, ignore_errors=True)

    prev_term = signal.getsignal(signal.SIGTERM)

    def _on_term(signum: int, _frame: Any) -> None:
        _cleanup()
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_term)
    try:
        why = agy.clone(checkout, target_sha, clone_dir, owner)
        if why:
            raise RuntimeError(f"cannot create disposable agy clone: {why}")
        yield clone_dir
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        _cleanup()


@contextlib.contextmanager
def _merged_source_tree(checkout: str, merge_sha: str) -> Generator[str]:
    """Provide a read-only source tree checked out at exact ``merge_sha`` for Claude/Codex judges."""
    env = agy.environment()
    res = proc.run_tool("git", ["-C", checkout, "rev-parse", "--verify", "--quiet", f"{merge_sha}^{{commit}}"],
                        stdin=subprocess.DEVNULL, env=env)
    if res.rc != 0 or not res.stdout.strip():
        raise RuntimeError(f"merge commit {merge_sha} is not present in {checkout} (fetch origin first)")
    target_sha = res.stdout.strip()
    head_res = proc.run_tool("git", ["-C", checkout, "rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
                             stdin=subprocess.DEVNULL, env=env)
    dirty_res = proc.run_tool("git", ["--no-optional-locks", "-C", checkout, "status", "--porcelain"],
                              stdin=subprocess.DEVNULL, env=env)
    if head_res.rc == 0 and head_res.stdout.strip() == target_sha and dirty_res.rc == 0 and not dirty_res.stdout.strip():
        yield checkout
        return

    parent = tempfile.mkdtemp(prefix="wave-audit-wt-")
    wt_dir = os.path.join(parent, "tree")

    def _cleanup() -> None:
        proc.run_tool("git", ["-C", checkout, "worktree", "remove", "--force", wt_dir], stdin=subprocess.DEVNULL, env=env)
        shutil.rmtree(parent, ignore_errors=True)

    prev_term = signal.getsignal(signal.SIGTERM)

    def _on_term(signum: int, _frame: Any) -> None:
        _cleanup()
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_term)
    try:
        added = proc.run_tool("git", ["-C", checkout, *agy.NO_HOOKS, "worktree", "add", "--detach", wt_dir, target_sha],
                              stdin=subprocess.DEVNULL, env=env)
        if added.rc != 0:
            raise RuntimeError(f"cannot create detached worktree at {target_sha[:12]}: {added.stderr.strip()[-200:]}")
        yield wt_dir
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        _cleanup()


def _judge_model_and_effort(family: str, opts: Options) -> tuple[str, str]:
    default_model, default_effort = DEFAULT_JUDGE_MODELS[family]
    model = opts.judge_models.get(family, default_model)
    effort = "" if family == "gemini" else (opts.judge_effort or default_effort)
    return model, effort


def run_judge(
    task: GatheredTask,
    wave: Wave,
    judge_family: str,
    prompt_part: Part,
    direction_path: str,
    opts: Options,
) -> tuple[JudgeOutcome | None, str]:
    """Run one neutral-family judge turn and parse its verdict."""
    model, effort = _judge_model_and_effort(judge_family, opts)
    task_dir = os.path.dirname(task.in_dir)
    raw_path = os.path.join(task_dir, f"{judge_family}.raw")
    log_path = os.path.join(task_dir, f"{judge_family}.log")
    prompt_path = os.path.join(task_dir, f"{judge_family}.prompt.md")
    parsed_path = os.path.join(task_dir, f"{judge_family}.json")

    audit_id = f"{task.wave}:{task.task}"

    if judge_family == "gemini":
        owner = f"wave-audit:{task.wave}:{task.task}"
        try:
            with _disposable_agy_clone(wave.checkout, task.merge_sha, owner) as clone_dir:
                # Allocate a fresh audit-owned staging dir inside the clone so no tracked symlink can intercept writes.
                audit_root = tempfile.mkdtemp(prefix=".ludics-audit-", dir=clone_dir)
                clone_in = os.path.join(audit_root, "in")
                os.mkdir(clone_in)
                for name in ("task.md", "worker-plan.md", "second-plan.md", "critique.md", "reconciled-plan.md", "final.diff"):
                    shutil.copyfile(os.path.join(task.in_dir, name), os.path.join(clone_in, name))
                clone_dir_file = os.path.join(audit_root, "direction.md")
                shutil.copyfile(direction_path, clone_dir_file)

                prompt_text = render_prompt(
                    prompt_part,
                    repo=task.repository,
                    checkout=clone_dir,
                    in_dir=clone_in,
                    direction=clone_dir_file,
                    audit_id=audit_id,
                )
                write_atomically(prompt_path, prompt_text)
                if agy.size(prompt_text) > agy.MESSAGE_BOUND:
                    return None, f"rendered prompt exceeds agy.MESSAGE_BOUND ({agy.MESSAGE_BOUND})"
                done = proc.run_tool(
                    "agy",
                    agy.argv(model),
                    cwd=clone_dir,
                    stdin=agy.message(prompt_text),
                    env=agy.environment(),
                    timeout=opts.timeout,
                )
        except (RuntimeError, OSError, ValueError) as exc:
            return None, str(exc)

        write_atomically(raw_path, done.stdout)
        write_atomically(log_path, done.stderr)
        if done.rc == 124:
            return None, f"agy judge timed out after {opts.timeout}s"
        if done.rc != 0:
            return None, f"agy judge exited {done.rc}"
        unwrapped, why = unwrap_provider_output("gemini", done.stdout)
        if why:
            return None, why

    elif judge_family == "claude":
        try:
            with _merged_source_tree(wave.checkout, task.merge_sha) as tree_dir:
                prompt_text = render_prompt(
                    prompt_part,
                    repo=task.repository,
                    checkout=tree_dir,
                    in_dir=task.in_dir,
                    direction=direction_path,
                    audit_id=audit_id,
                )
                write_atomically(prompt_path, prompt_text)
                direction_dir = os.path.dirname(os.path.abspath(direction_path))
                argv = claude_cli.readonly_argv(
                    model,
                    claude_cli.BuiltinTools("Read,Grep,Glob"),
                    effort=effort,
                    persist=False,
                )
                add_dirs = [tree_dir, task.in_dir]
                if direction_dir not in add_dirs:
                    add_dirs.append(direction_dir)
                for d in add_dirs:
                    argv += ["--add-dir", d]

                # Run from a fresh directory outside the project checkout so project hooks are not inherited.
                with tempfile.TemporaryDirectory(prefix="wave-audit-claude-") as cwd_dir:
                    done = proc.run_tool(
                        "claude",
                        argv,
                        cwd=cwd_dir,
                        stdin=prompt_text.encode("utf-8", "surrogateescape"),
                        timeout=opts.timeout,
                    )
        except (RuntimeError, OSError, ValueError) as exc:
            return None, str(exc)

        write_atomically(raw_path, done.stdout)
        write_atomically(log_path, done.stderr)
        if done.rc == 124:
            return None, f"claude judge timed out after {opts.timeout}s"
        if done.rc != 0:
            return None, f"claude judge exited {done.rc}"
        unwrapped, why = unwrap_provider_output("claude", done.stdout)
        if why:
            return None, why

    elif judge_family == "codex":
        try:
            with _merged_source_tree(wave.checkout, task.merge_sha) as tree_dir, tempfile.TemporaryDirectory(
                prefix="wave-audit-codex-"
            ) as codex_tmp:
                # Allocate -o inside a fresh audit-owned directory so no dangling symlink under --out can redirect it.
                answer_path = os.path.join(codex_tmp, "answer")
                prompt_text = render_prompt(
                    prompt_part,
                    repo=task.repository,
                    checkout=tree_dir,
                    in_dir=task.in_dir,
                    direction=direction_path,
                    audit_id=audit_id,
                )
                write_atomically(prompt_path, prompt_text)
                argv = [
                    "exec", "--json", "-m", model, "-c", f"model_reasoning_effort={effort}",
                    "-s", "read-only", "-C", tree_dir, "--ephemeral", "--skip-git-repo-check",
                    "-o", answer_path, "-",
                ]
                done = proc.run_tool(
                    "codex",
                    argv,
                    cwd=tree_dir,
                    stdin=prompt_text.encode("utf-8", "surrogateescape"),
                    timeout=opts.timeout,
                )
                answer_text, codex_why = wavereview.final_message("codex", done.stdout, answer_path)
        except (RuntimeError, OSError, ValueError) as exc:
            return None, str(exc)
        write_atomically(raw_path, done.stdout)
        write_atomically(log_path, done.stderr)
        if done.rc == 124:
            return None, f"codex judge timed out after {opts.timeout}s"
        if done.rc != 0:
            return None, f"codex judge exited {done.rc}"
        if codex_why:
            return None, f"codex judge gave no response ({codex_why})"
        unwrapped, why = unwrap_provider_output("codex", answer_text)
        if why:
            return None, why
    else:
        return None, f"unsupported judge family {judge_family!r}"

    verdict, parse_mode, parse_err = parse_verdict_text(unwrapped)
    if verdict is None:
        return None, f"{judge_family} verdict parse failed: {parse_err}"
    write_atomically(parsed_path, json.dumps({"parse_mode": parse_mode, "verdict": verdict}, indent=2) + "\n")
    return JudgeOutcome(judge_family, model, effort, verdict, parse_mode), ""


# --- ledger, aggregation, threshold, and spot-check -----------------------------------------------

def empty_ledger() -> dict[str, Any]:
    return {"version": VERSION, "rubric_version": RUBRIC_VERSION, "entries": [], "spot_check": None}


def validate_ledger(data: Any, path: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    doc = cast(dict[str, Any], data)
    if doc.get("version") != VERSION:
        raise ValueError(f"{path} has unsupported version {doc.get('version')!r} (expected {VERSION})")
    entries = doc.get("entries")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in cast(list[Any], entries)):
        raise ValueError(f"{path}.entries must be a list of objects")
    spot = doc.get("spot_check")
    if spot is not None and not isinstance(spot, dict):
        raise ValueError(f"{path}.spot_check must be null or an object")
    return {
        "version": VERSION,
        "rubric_version": doc.get("rubric_version", RUBRIC_VERSION),
        "entries": list(cast(list[dict[str, Any]], entries)),
        "spot_check": cast(dict[str, Any] | None, spot),
    }


@contextlib.contextmanager
def ledger_lock(table_path: str) -> Generator[None]:
    parent = os.path.dirname(os.path.abspath(table_path))
    os.makedirs(parent, exist_ok=True)
    lock_path = table_path + ".lock"
    with open(lock_path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def load_ledger(table_path: str) -> dict[str, Any]:
    if not os.path.exists(table_path):
        return empty_ledger()
    try:
        raw: Any = json.loads(_read_text(table_path))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read ledger {table_path}: {exc}") from None
    return validate_ledger(raw, table_path)


def save_ledger(table_path: str, ledger: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(table_path)), exist_ok=True)
    write_atomically(table_path, json.dumps(ledger, indent=2, ensure_ascii=False) + "\n")


def build_entry(task: GatheredTask, outcome: JudgeOutcome) -> dict[str, Any]:
    v = outcome.verdict
    claims = cast(list[dict[str, Any]], v["claims"])
    real_counts = collections.Counter(c["real"] for c in claims)
    outcomes = dict(collections.Counter(c["outcome"] for c in claims))
    real_claims = [c for c in claims if c["real"] in ("yes", "partly")]
    real_design_not_review = sum(1 for c in real_claims if c["kind"] == "design" and not c["review_would_catch"])
    misattributed = sum(1 for c in claims if c["misattributed"])
    return {
        "key": task.entry_key,
        "repository": task.repository,
        "wave": task.wave,
        "task": task.task,
        "issue": task.issue,
        "pr": task.pr,
        "merge_sha": task.merge_sha,
        "worker_kind": task.worker_kind,
        "worker_model": task.worker_model,
        "worker_effort": task.worker_effort,
        "worker_profile": task.worker_profile,
        "planner_model": task.planner_model,
        "planner_family": task.planner_family,
        "planner_delivered": task.planner_delivered,
        "critic_model": task.critic_model,
        "critic_family": task.critic_family,
        "judge_family": outcome.judge_family,
        "judge_model": outcome.judge_model,
        "judge_effort": outcome.judge_effort,
        "rubric_version": RUBRIC_VERSION,
        "parse_mode": outcome.parse_mode,
        "audited_at": utc_now(),
        "plan_dir": task.plan_dir,
        "audit_dir": os.path.dirname(task.in_dir),
        "has_reconciled_comment": task.has_reconciled_comment,
        "claims_total": len(claims),
        "real_yes": real_counts["yes"],
        "real_partly": real_counts["partly"],
        "real_no": real_counts["no"],
        "misattributed": misattributed,
        "real_design_not_review": real_design_not_review,
        "unique_design_catches": v["unique_design_catches"],
        "value": v["value"],
        "noise": v["noise"],
        "outcomes": outcomes,
        "misguided_patterns": v["misguided_patterns"],
        "summary": v["summary"],
        "claims": claims,
        "critique_text": task.critique_text,
        "reconciled_answer_text": task.reconciled_answer_text,
    }


def upsert_entry(entries: list[dict[str, Any]], new_entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Replace any existing entry for the same ``(repository, wave, task)`` or append."""
    repo, wname, tname = new_entry["repository"], new_entry["wave"], new_entry["task"]
    out = [
        e for e in entries
        if not (e.get("repository") == repo and e.get("wave") == wname and e.get("task") == tname)
    ]
    out.append(new_entry)
    return out


def _score_key(entry: dict[str, Any]) -> tuple[int, int, int, str, str, str]:
    """Deterministic ordering key for highest/lowest spot-check selection."""
    return (
        int(entry["value"]),
        int(entry["unique_design_catches"]),
        -int(entry["noise"]),
        str(entry["wave"]),
        str(entry["task"]),
        str(entry["key"]),
    )


def _entry_model_info(entry: dict[str, Any]) -> tuple[str, bool]:
    """Return ``(group_label, identified)`` for a ledger entry.

    Rows without an explicit worker model (or with only a bare kind name) stay visible in the
    table but are excluded from cross-model comparisons and readiness counts.
    """
    raw = str(entry.get("worker_model") or "").strip()
    base, _ = split_model_effort(raw)
    if base and base not in KINDS:
        return base, True
    kind = str(entry.get("worker_kind") or "unknown").strip() or "unknown"
    return f"(unidentified {kind})", False


def _spot_snapshot(role: str, entry: dict[str, Any]) -> dict[str, Any]:
    """Self-contained frozen snapshot of a spot-check selection so later --force re-audits never mutate it."""
    model_label, _ = _entry_model_info(entry)
    _, effort = split_model_effort(str(entry.get("worker_model") or ""))
    return {
        "role": role,
        "key": str(entry["key"]),
        "wave": str(entry["wave"]),
        "task": str(entry["task"]),
        "issue": str(entry["issue"]),
        "pr": str(entry["pr"]),
        "worker_model": model_label,
        "worker_effort": str(entry.get("worker_effort") or effort),
        "critic_model": str(entry["critic_model"]),
        "judge_family": str(entry["judge_family"]),
        "value": int(entry["value"]),
        "noise": int(entry["noise"]),
        "unique_design_catches": int(entry["unique_design_catches"]),
        "real_design_not_review": int(entry["real_design_not_review"]),
        "summary": str(entry.get("summary", "")),
        "claims": list(cast(list[dict[str, Any]], entry.get("claims", []))),
        "misguided_patterns": list(cast(list[str], entry.get("misguided_patterns", []))),
        "plan_dir": str(entry.get("plan_dir", "")),
        "audit_dir": str(entry.get("audit_dir", "")),
        "critique_text": str(entry.get("critique_text", "")),
        "reconciled_answer_text": str(entry.get("reconciled_answer_text", "")),
    }


def select_spot_checks(entries: list[dict[str, Any]], seed: int | None = None) -> dict[str, Any]:
    """Select highest-scored, lowest-scored, and one random remaining critique across identified models."""
    identified = [e for e in entries if _entry_model_info(e)[1]]
    chosen_seed = seed if seed is not None else secrets.randbelow(2**31)
    by_model = collections.Counter(_entry_model_info(e)[0] for e in identified)
    highest = max(identified, key=_score_key)
    remaining_after_high = [e for e in identified if e["key"] != highest["key"]]
    selections: list[dict[str, Any]] = [_spot_snapshot("highest", highest)]
    if remaining_after_high:
        lowest = min(remaining_after_high, key=_score_key)
        selections.append(_spot_snapshot("lowest", lowest))
        pool = sorted(
            (e for e in remaining_after_high if e["key"] != lowest["key"]),
            key=lambda e: (str(e["wave"]), str(e["task"]), str(e["key"])),
        )
        if pool:
            rand_entry = random.Random(chosen_seed).choice(pool)
            selections.append(_spot_snapshot("random", rand_entry))
    return {
        "id": f"spot-{utc_now().replace(':', '').replace('-', '')}-{chosen_seed}",
        "created_at": utc_now(),
        "seed": chosen_seed,
        "models": dict(sorted(by_model.items())),
        "selections": selections,
        "decision": None,
    }


def _mean(vals: list[int | float]) -> float | None:
    return round(statistics.mean(vals), 2) if vals else None


def summarize_ledger(ledger: dict[str, Any], *, seed: int | None = None, freeze_spot_check: bool = True) -> dict[str, Any]:
    """Compute per-worker-model aggregates, per-judge slices, readiness, and frozen spot-check."""
    entries = cast(list[dict[str, Any]], ledger["entries"])
    by_model: dict[str, tuple[bool, list[dict[str, Any]]]] = {}
    for e in entries:
        label, ident = _entry_model_info(e)
        if label not in by_model:
            by_model[label] = (ident, [])
        by_model[label][1].append(e)

    model_rows: list[dict[str, Any]] = []
    for model_name in sorted(by_model):
        ident, group = by_model[model_name]
        critics = dict(sorted(collections.Counter(str(e.get("critic_model", "")) for e in group).items()))
        judges = dict(sorted(collections.Counter(str(e.get("judge_family", "")) for e in group).items()))
        by_judge: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for e in group:
            by_judge[str(e.get("judge_family", ""))].append(e)
        judge_slices = [
            {
                "judge_family": jf,
                "n": len(jg),
                "unique_design_per_crit": _mean([int(e["unique_design_catches"]) for e in jg]),
                "real_design_not_review_per_crit": _mean([int(e["real_design_not_review"]) for e in jg]),
                "value_mean": _mean([int(e["value"]) for e in jg]),
                "noise_mean": _mean([int(e["noise"]) for e in jg]),
            }
            for jf, jg in sorted(by_judge.items())
        ]
        model_rows.append({
            "worker_model": model_name,
            "identified": ident,
            "n": len(group),
            "claims_per_crit": _mean([int(e["claims_total"]) for e in group]),
            "real_yes": sum(int(e["real_yes"]) for e in group),
            "real_partly": sum(int(e["real_partly"]) for e in group),
            "real_no": sum(int(e["real_no"]) for e in group),
            "misattributed": sum(int(e["misattributed"]) for e in group),
            "real_design_not_review_total": sum(int(e["real_design_not_review"]) for e in group),
            "real_design_not_review_per_crit": _mean([int(e["real_design_not_review"]) for e in group]),
            "unique_design_per_crit": _mean([int(e["unique_design_catches"]) for e in group]),
            "value_mean": _mean([int(e["value"]) for e in group]),
            "noise_mean": _mean([int(e["noise"]) for e in group]),
            "critics": critics,
            "judges": judges,
            "judge_slices": judge_slices,
        })

    identified_rows = [row for row in model_rows if row["identified"]]
    counts = {row["worker_model"]: int(row["n"]) for row in identified_rows}
    unidentified_counts = {row["worker_model"]: int(row["n"]) for row in model_rows if not row["identified"]}
    ready = len(identified_rows) >= 2 and all(int(row["n"]) >= MIN_CRITIQUES_PER_MODEL for row in identified_rows)

    spot_check = cast(dict[str, Any] | None, ledger.get("spot_check"))
    newly_frozen = False
    if ready and spot_check is None and freeze_spot_check:
        spot_check = select_spot_checks(entries, seed=seed)
        ledger["spot_check"] = spot_check
        newly_frozen = True

    entry_by_key = {str(e["key"]): e for e in entries}
    spot_details: list[dict[str, Any]] = []
    if spot_check is not None:
        for item in cast(list[dict[str, Any]], spot_check.get("selections", [])):
            # Prefer the frozen snapshot embedded in the packet; fall back to key lookup only for legacy packets.
            if "value" in item and "worker_model" in item:
                spot_details.append(dict(item))
                continue
            e = entry_by_key.get(str(item.get("key", "")))
            if e is None:
                continue
            spot_details.append(_spot_snapshot(str(item["role"]), e))

    return {
        "version": VERSION,
        "rubric_version": ledger.get("rubric_version", RUBRIC_VERSION),
        "threshold_per_model": MIN_CRITIQUES_PER_MODEL,
        "ready": ready,
        "counts": counts,
        "unidentified_counts": unidentified_counts,
        "models": model_rows,
        "spot_check": spot_check,
        "spot_check_details": spot_details,
        "newly_frozen": newly_frozen,
    }


def format_report(
    wave: Wave,
    table_path: str,
    summary: dict[str, Any],
    *,
    newly_audited: list[str],
    reused: list[str],
    omissions: list[str],
    errors: list[str],
    dry_run_plan: list[str] | None = None,
) -> str:
    lines: list[str] = [
        f"WAVE AUDIT-CRITIQUES {wave.wave} (ledger: {table_path}, rubric v{summary['rubric_version']})",
    ]
    if dry_run_plan is not None:
        lines.append(f"DRY RUN: {len(dry_run_plan)} task(s) planned; no judges run and ledger not updated")
        for item in dry_run_plan:
            lines.append(f"  plan: {item}")
    else:
        lines.append(
            f"Wave summary: audited={len(newly_audited)} reused={len(reused)} "
            f"omitted={len(omissions)} errors={len(errors)}"
        )
    for note in omissions:
        lines.append(f"  omit: {note}")
    for e in errors:
        lines.append(f"  error: {e}")

    lines.append("")
    lines.append("| worker_model | n | claims/crit | real y/p/n | misattr | real_design_not_rev/crit | unique_design/crit | value | noise | critics | judges |")
    lines.append("| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |")
    for row in cast(list[dict[str, Any]], summary["models"]):
        critics_s = ", ".join(f"{k}:{v}" for k, v in cast(dict[str, int], row["critics"]).items())
        judges_s = ", ".join(f"{k}:{v}" for k, v in cast(dict[str, int], row["judges"]).items())
        lines.append(
            f"| {row['worker_model']} | {row['n']} | {row['claims_per_crit']} | "
            f"{row['real_yes']}/{row['real_partly']}/{row['real_no']} | {row['misattributed']} | "
            f"{row['real_design_not_review_per_crit']} | {row['unique_design_per_crit']} | "
            f"{row['value_mean']} | {row['noise_mean']} | {critics_s} | {judges_s} |"
        )
        for sl in cast(list[dict[str, Any]], row["judge_slices"]):
            if len(cast(list[Any], row["judge_slices"])) > 1:
                lines.append(
                    f"  slice {row['worker_model']} judge={sl['judge_family']}: "
                    f"n={sl['n']} unique_design/crit={sl['unique_design_per_crit']} "
                    f"real_design_not_rev/crit={sl['real_design_not_review_per_crit']} "
                    f"value={sl['value_mean']} noise={sl['noise_mean']}"
                )

    lines.append("")
    counts = cast(dict[str, int], summary["counts"])
    counts_s = ", ".join(f"{k}={v}" for k, v in counts.items()) or "none"
    if not summary["ready"]:
        lines.append(
            f"READY: no (need >= {MIN_CRITIQUES_PER_MODEL} critiques per worker model across >= 2 models; "
            f"have: {counts_s})"
        )
    else:
        lines.append(
            f"READY: yes ({counts_s}; compare exact means against the rule: < 1 vs ~2 real design catches per critique)"
        )
    spot = cast(dict[str, Any] | None, summary["spot_check"])
    if spot is not None:
        decision = cast(dict[str, Any] | None, spot.get("decision"))
        lines.append(f"SPOT-CHECK PACKET {spot['id']} (seed={spot['seed']}, frozen in {table_path}):")
        for item in cast(list[dict[str, Any]], summary["spot_check_details"]):
            lines.append(
                f"  - [{item['role']}] {item['wave']} {item['task']} ({item['issue']} PR #{item['pr']}) "
                f"worker={item['worker_model']} critic={item['critic_model']} judge={item['judge_family']} "
                f"value={item['value']} noise={item['noise']} unique_design={item['unique_design_catches']}"
            )
            if item.get("summary"):
                lines.append(f"    summary: {item['summary']}")
            for idx, cl in enumerate(cast(list[dict[str, Any]], item.get("claims", [])), 1):
                lines.append(
                    f"    claim {idx}: [{cl.get('real')}/{cl.get('kind')}/"
                    f"review_catches={cl.get('review_would_catch')}/{cl.get('outcome')}] "
                    f"{cl.get('claim', '')} ({cl.get('note', '')})"
                )
            crit_text = str(item.get("critique_text") or "").strip()
            ans_text = str(item.get("reconciled_answer_text") or "").strip()
            if crit_text:
                lines.append("    --- frozen critique ---")
                lines.extend(f"    {ln}" for ln in crit_text.splitlines())
            if ans_text:
                lines.append("    --- frozen worker answers ---")
                lines.extend(f"    {ln}" for ln in ans_text.splitlines())
        if decision is None:
            lines.append(
                "DECISION: pending maintainer spot-check — inspect the critiques with worker answers above, "
                "then record agree/disagree via --record-decision agree|disagree --reason <text> "
                "(on agree, set profiles.<name>.critic in wave.json for later waves; on disagree, nothing switches)."
            )
        elif decision.get("verdict") == "disagree":
            lines.append(
                f"DECISION: DISAGREE recorded at {decision.get('recorded_at')} — nothing switches "
                f"(reason: {decision.get('reason')})"
            )
        else:
            lines.append(
                f"DECISION: AGREE recorded at {decision.get('recorded_at')} — ready to set "
                f"profiles.<name>.critic in later wave files (reason: {decision.get('reason')})"
            )
    return "\n".join(lines)


# --- command entry point --------------------------------------------------------------------------

def cmd_audit_critiques(cfg: Config, args: list[str]) -> int:
    opts = parse_args(args)
    wave = load_wave(opts.wave_path, "audit-critiques")
    table_path = opts.table_path or os.path.join(cfg.path(cfg.state), "critique-audit.json")
    out_dir = opts.out_dir or os.path.join(wave.directory, "critique-audit")

    # Fast path: record maintainer decision against an already-frozen spot-check packet.
    if opts.record_decision is not None:
        with ledger_lock(table_path):
            try:
                ledger = load_ledger(table_path)
            except ValueError as exc:
                err(f"WAVE AUDIT-CRITIQUES REFUSED: {exc}")
                return 1
            spot = cast(dict[str, Any] | None, ledger.get("spot_check"))
            if spot is None:
                err(f"WAVE AUDIT-CRITIQUES REFUSED: {table_path} has no frozen spot-check packet yet")
                return 1
            existing = cast(dict[str, Any] | None, spot.get("decision"))
            if existing is not None:
                if existing.get("verdict") == opts.record_decision and existing.get("reason") == opts.reason:
                    summary = summarize_ledger(ledger, freeze_spot_check=False)
                else:
                    err(
                        f"WAVE AUDIT-CRITIQUES REFUSED: spot-check packet {spot.get('id')} already closed with "
                        f"decision {existing.get('verdict')!r} (reason: {existing.get('reason')!r})"
                    )
                    return 1
            else:
                spot["decision"] = {
                    "verdict": opts.record_decision,
                    "reason": opts.reason,
                    "recorded_at": utc_now(),
                }
                save_ledger(table_path, ledger)
                summary = summarize_ledger(ledger, freeze_spot_check=False)
        if opts.as_json:
            cli.say(json.dumps({"table": table_path, "summary": summary}, indent=2))
        else:
            cli.say(format_report(wave, table_path, summary, newly_audited=[], reused=[], omissions=[], errors=[]))
        return 0

    prompt_part, direction_path = resolve_templates(wave, opts.direction_path)

    # Validate existing ledger before doing GitHub/judge work.
    try:
        initial_ledger = load_ledger(table_path)
    except ValueError as exc:
        err(f"WAVE AUDIT-CRITIQUES REFUSED: {exc}")
        return 1

    session = prcore.GhSession(prcore.load_config(cfg.env))
    gathered, omissions, errors, board_rc = gather_wave_critiques(cfg, wave, out_dir, session)
    if board_rc != 0:
        return board_rc

    existing_by_key = {str(e.get("key", "")): e for e in cast(list[dict[str, Any]], initial_ledger["entries"])}

    # Pre-validate neutral judge selection for every gathered task that will run.
    tasks_to_run: list[tuple[GatheredTask, str]] = []
    reused: list[str] = []
    dry_run_plan: list[str] = []

    for task in gathered:
        if not opts.force and task.entry_key in existing_by_key:
            reused.append(task.task)
            if opts.dry_run:
                dry_run_plan.append(f"{task.task}: cached in ledger ({existing_by_key[task.entry_key].get('judge_family')})")
            continue
        fam, why = select_neutral_judge(
            task.worker_kind,
            task.critic_family,
            task.planner_family,
            forced_judge=opts.judge,
        )
        if fam is None:
            if opts.judge is not None and "is not neutral" in why:
                die(f"wave audit-critiques: {task.task}: {why}")
            errors.append(f"{task.task}: {why}")
            continue
        tasks_to_run.append((task, fam))
        if opts.dry_run:
            jmodel, jeffort = _judge_model_and_effort(fam, opts)
            dry_run_plan.append(
                f"{task.task}: worker={task.worker_model or f'(unidentified {task.worker_kind})'} ({task.worker_kind}) "
                f"critic={task.critic_model} ({task.critic_family}) "
                f"-> judge={fam} ({jmodel}{('/' + jeffort) if jeffort else ''})"
            )

    if opts.dry_run:
        summary = summarize_ledger(initial_ledger, seed=opts.seed, freeze_spot_check=False)
        if opts.as_json:
            cli.say(json.dumps({
                "wave": wave.wave,
                "table": table_path,
                "dry_run": True,
                "plan": dry_run_plan,
                "omissions": omissions,
                "errors": errors,
                "summary": summary,
            }, indent=2))
        else:
            cli.say(format_report(
                wave, table_path, summary,
                newly_audited=[], reused=reused, omissions=omissions, errors=errors, dry_run_plan=dry_run_plan,
            ))
        return 3 if errors and (reused or tasks_to_run) else (1 if errors and not reused and not tasks_to_run else 0)

    new_entries: list[dict[str, Any]] = []
    newly_audited: list[str] = []
    for task, judge_family in tasks_to_run:
        outcome, jerr = run_judge(task, wave, judge_family, prompt_part, direction_path, opts)
        if outcome is None:
            errors.append(f"{task.task}: {jerr}")
            continue
        new_entries.append(build_entry(task, outcome))
        newly_audited.append(task.task)

    # Persist into locked ledger (reread-and-commit so concurrent waves don't clobber each other).
    with ledger_lock(table_path):
        try:
            ledger = load_ledger(table_path)
        except ValueError as exc:
            err(f"WAVE AUDIT-CRITIQUES REFUSED: {exc}")
            return 1
        entries = cast(list[dict[str, Any]], ledger["entries"])
        for entry in new_entries:
            entries = upsert_entry(entries, entry)
        ledger["entries"] = entries
        summary = summarize_ledger(ledger, seed=opts.seed, freeze_spot_check=True)
        if new_entries or summary["newly_frozen"] or not os.path.exists(table_path):
            save_ledger(table_path, ledger)

    # Save wave-local summary beside staged inputs.
    os.makedirs(out_dir, exist_ok=True)
    wave_record = {
        "version": VERSION,
        "wave": wave.wave,
        "audited_at": utc_now(),
        "table": table_path,
        "newly_audited": newly_audited,
        "reused": reused,
        "omissions": omissions,
        "errors": errors,
        "summary": summary,
    }
    write_atomically(os.path.join(out_dir, "audit.json"), json.dumps(wave_record, indent=2, ensure_ascii=False) + "\n")

    if opts.as_json:
        cli.say(json.dumps(wave_record, indent=2, ensure_ascii=False))
    else:
        cli.say(format_report(
            wave, table_path, summary,
            newly_audited=newly_audited, reused=reused, omissions=omissions, errors=errors,
        ))

    if errors:
        return 3 if (newly_audited or reused) else 1
    return 0

"""``preflight`` and ``refresh``: is a box fit to run a worker, and bring its skills checkout current
(fleet-worker.sh's ``cmd_preflight``, ``preflight_script``, ``siblings_of``, ``slots_report``,
``cmd_refresh``, ``refresh_box``).

Both run on the box that will run the work, because that box's ~/.claude/skills symlinks serve
whatever its checkout holds (ludics-lite#3). The checks themselves are the far side's
(``farside.PREFLIGHT``, ``farside.REFRESH``, sharing ``farside.FRESHNESS`` so the two can never
disagree about what "current" means); this module composes them, reads the knobs that bound them,
and reports the correctness slots this configuration gives each roster box.

THE COORDINATOR'S CHECKOUT (ludics#2113). The preflight's text is this checkout's, while the box brings
its own to main before the text runs: a coordinator one merge behind a new top-level skill sent a
check that refused the box for the link that skill's own preflight exempts. So ``launch`` and
``preflight <box>`` first bring the checkout they run from to main (``own_checkout``: ``refresh``'s
far side, run here), then start themselves again from it, so every module and far-side text of the
launch is read from the refreshed tree. They start again even where the refresh found nothing to do:
another launch may have moved the checkout after this process read its modules. Both do it before
they read their arguments, so the refreshed tree's roster and options judge them, and a batch file
or a payload on a pipe is read once. BOUNDARY:
  - only the served checkout (FLEET_SKILLS_REPO) is refreshed. A command run from any other tree (a
    worktree, a suite's copy) sends that tree's text, as whoever ran it there means it to.
  - a checkout FRESHNESS does not find at main (local changes, another branch, commits of its own, a
    failed fetch) refuses with that reason, exit 1, before anything is asked of the anchor or the box.
    It is never reset.
  - a merge landing between this refresh and the box's own is not covered: that preflight can still
    refuse, and the next launch reads the new text.
  - ``--planner`` sends no preflight text and refreshes nothing.

A GITHUB TOKEN IN THE ENVIRONMENT (ludics#588) refuses, in the session or in the tmux server a CLI
worker would start in. ``farside.PREFLIGHT``'s THE TOKEN IN THE ENVIRONMENT states the boundary, a
token set for one call and a CI runner's included.

CODEX FOR THE LOCAL REVIEW (ludics#2446). Every kind of worker is asked for a local Codex review before
its PR opens, so the preflight of a Claude or Gemini CLI worker asks the box's codex whether its login
still works. It never refuses: the worker can go on, and its PR has its other reviews.
  - THE ASK (``farside.CODEX_ASK``) is ``account/rateLimits/read`` of ``codex app-server``: an authenticated
    read, under a second, that costs no model turn. ``codex login status`` cannot stand in for it, nor can
    ``codex doctor``: with an invalid token in a throwaway CODEX_HOME both exit 0, the first saying "Logged
    in using ChatGPT" (codex-cli 0.180.0), where this read answers 401.
  - A 401 alone is not taken for an ended login, since a turn may still renew the token. It is followed by
    one short ``codex exec`` turn, and only codex's own "could not be refreshed" or "sign in again" there is
    ENDED. So a model turn is spent only where a 401 was the token's alone.
  - The answer is a word on a line of its own after the OK line (farside.py's THE CODEX LINE). ``launch`` repeats
    its text on stderr where codex does not simply work, and puts the word in ``--status``, where ``wave drive``
    makes ENDED attention. Codex missing, no ChatGPT login, over its limit and no answer in 30 s are notes alone.
  - It is asked last, once the checkout's lock is released: no launch or ``refresh`` waits for a slow codex.
  - Every launch asks afresh and no answer is kept, so none can be old.
  - NOT ASKED: a Codex worker's box (its live turn refuses already), the ``--native-*`` modes and
    ``--no-probe``. An API-key login cannot be asked this way and reads as no ChatGPT login.
  - It is asked where the live Claude probe runs (``tmux_run``), not in a tmux session. A CODEX_HOME that only
    the tmux server or a shell's startup file sets names another login, which this does not see.
  - Codex's own words are never printed.

COORDINATOR CHECK. ``preflight <box> --planner <wave.json> [--mode none|paired|paired+critique]
[--model <m>] [--effort <e>] [--critic-model <m>] [--critic-effort <e>]`` runs in the coordinator's own session on the wave's agent host.
It probes the wave's reviewers and, for paired modes, requires a planner for each worker kind.
``paired+critique`` also requires a critic, honoring profile overrides. Resolve all roles before any
probe. As in peer-plan, ``--model`` and ``--effort`` override the planner, ``--critic-model`` and
``--critic-effort`` the critic. It does not infer modes from briefs,
queues or board rows. Each selected role gets one tool-free prompt in an empty temporary directory.
An absent executable is skipped. Success is point-in-time evidence for this process's
environment and the selected models. A refusal records no readiness; repair and repeat the same
command. This mode does not refresh skills, prepare a task or persist a readiness marker.

CLAUDE AUTH BOUNDARY. After an unsuccessful turn, read stderr and the error result's ``result`` and
``errors`` strings (or plain stdout if the CLI exited nonzero without a JSON object). Only recognized
login and credential diagnostics get the auth repair. A successful answer, other JSON fields, and
unrecognized errors are outside that classification. Raw provider output is never printed.

GEMINI TOKEN BOUNDARY. On ``preflight <box> --gemini`` (after a reachable far-side preflight), read
only the regular file ``$HOME/.gemini/antigravity-cli/antigravity-oauth-token`` on the target box
(``agy`` CLI's SSH file-based token store, ``NewCLITokenStorage`` with ``product=antigravity``).
Extract on the target box only a single RFC 3339 timestamp string from ``.token.expiry`` (``agy``'s
``StoredToken`` envelope) or top-level ``.expiry`` (bare ``oauth2.Token``), filtered by a closed
timestamp pattern before leaving the box and validated again in Python (rejecting invalid dates and
Go's zero/pre-epoch sentinel ``year <= 1970``); no secret token field is ever transmitted or printed.
Report remaining lifetime (or elapsed time since expiry) when present, and a plain ``lifetime unknown``
line when the file is absent, unreadable, non-JSON, lacks a valid non-zero timestamp, ``jq`` is absent,
or the probe fails. Deliberately does not inspect macOS Keychain, Linux secret-service keyrings,
``ANTIGRAVITY_APP_DATA_DIR`` overrides, or standalone server token files, and never changes preflight's
exit status.

The bounds, each a wall-clock limit read as the shell read it (``${X:-default}``):
FLEET_PROBE_TIMEOUT (the live headless turn, 120), FLEET_FETCH_TIMEOUT (the skills fetch, 300),
FLEET_CROSS_TIMEOUT (each cross-box reach probe, 20), FLEET_GH_TIMEOUT (each GitHub call, 30) and
FLEET_REFRESH_TIMEOUT (``refresh``'s fetch, 30: it runs after every cross-box ``execution run``,
where a coordinator is waiting on it).
"""

import json
import os
import re
import shlex
import signal
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

from ludics import agy, claude, cli, proc
from ludics.fleetworker import farside
from ludics.fleetworker.config import (
    GPU_TOKENS_DEFAULT,
    OWN_REFRESHED_ARG,
    Config,
    SpecError,
    box_correctness_slots_text,
    box_cpu_on_tokens,
    box_gpu_tokens_text,
    fetch_timeout_s,
    in_roster,
)
from ludics.fleetworker.identity import die
from ludics.fleetworker.registry import one_line
from ludics.fleetworker.sshlog import not_reached
from ludics.fleetworker.transport import BoxRefused, Done, aside, err, is_local, prelude, run_on, substitution
from ludics.fleetworker.wave import Planning, PlanningModel, load_wave
from ludics.peerplan import plan

# The boxes the site's slot default (config.DEFAULT_SLOTS) gives more than one slot: a spec under
# the default roster that does not name one of them collapses it to one slot (ludics-lite#329,
# #316). Spelled here as well as in the default, on purpose: the preflight fixture checks both
# directions -- the site default draws no warning, and an empty spec warns about exactly the boxes
# the site default gives more than one slot -- so a box added to one and not the other fails there.
WIDENED = ["mac-studio", "rog-nv-linux", "minix-amd-linux", "tuf-amd-linux", "macbook-pro", "elite-nv-wsl"]

CLAUDE_AUTH = re.compile(
    r"login reached its time limit and cannot be renewed|not logged in|please run /login|"
    r"authentication_error|invalid api key|oauth token has expired|\b401 unauthorized\b",
    re.IGNORECASE,
)


def knob(cfg: Config, name: str, default: str) -> str:
    """``${NAME:-default}``."""
    return cfg.env.get(name) or default


def siblings_of(cfg: Config, box: str) -> str:
    """The fleet minus one box: what that box's preflight probes ssh to. ``local`` and the
    coordinator's own name both stand for the box running this, so neither is a sibling of itself."""
    out = [b for b in cfg.boxes.split() if b != box and not (is_local(cfg, box) and is_local(cfg, b))]
    return " ".join(out)


def preflight_script(cfg: Config, box: str) -> str:
    return (
        prelude(cfg, box)
        + farside.FRESHNESS
        + farside.ghprobe(knob(cfg, "FLEET_GH_TIMEOUT", "30"))
        + farside.FLEET_PYTHON
        + farside.PREFLIGHT
    )


def preflight_args(cfg: Config, box: str, codex: str, probe: str, cross: str, cli_args: list[str]) -> list[str]:
    """The far side's named arguments, then the CLI args the worker will run with (ludics#539): the
    Codex probe runs with them, so a model the box's codex cannot serve refuses here."""
    return [
        *farside.PREFLIGHT_ARGS.words(
            codex=codex,
            probe=probe,
            probe_timeout=knob(cfg, "FLEET_PROBE_TIMEOUT", "120"),
            fetch_timeout=fetch_timeout_s(cfg),
            cross=cross,
            cross_timeout=knob(cfg, "FLEET_CROSS_TIMEOUT", "20"),
            gh_timeout=knob(cfg, "FLEET_GH_TIMEOUT", "30"),
        ),
        *cli_args,
    ]


def run_preflight(
    cfg: Config, box: str, codex: str, probe: str, cross: str, *, capture: bool = False, cli_args: list[str] | None = None
) -> Done:
    """The far-side preflight on the box: exit 0 with a PREFLIGHT OK line and THE CODEX LINE, 1 with the refusal."""
    words = preflight_args(cfg, box, codex, probe, cross, cli_args or [])
    return run_on(cfg, box, preflight_script(cfg, box), words, capture=capture)


def runs_served(cfg: Config) -> bool:
    """Whether this command runs from the served checkout: the same directory, not the same spelling,
    since realpath keeps the caller's capitals on a case-insensitive volume."""
    try:
        return os.path.samefile(cfg.checkout, os.path.expanduser(cfg.path(cfg.skills_repo)))
    except OSError:
        return False


OWN_CHECKOUT = "the coordinator's own checkout "  # how each refusal of ``own_checkout`` begins: wavedrive.py tells one by it


def own_checkout(cfg: Config, words: list[str]) -> str:
    """THE COORDINATOR'S CHECKOUT, for the verb and arguments ``words``: does not return where it
    refreshed the served checkout, since the command then runs again from it. Otherwise "" to go on
    (already started again, or not run from the served checkout), or why the verb refuses."""
    if cfg.own_refreshed or not runs_served(cfg):
        return ""
    box = cfg.local_box or "local"
    # A launch onto this box holds the same lock through its live probes: wait as long as a preflight does.
    bounds = farside.REFRESH_ARGS.words(
        fetch_timeout=fetch_timeout_s(cfg), probe_timeout=knob(cfg, "FLEET_PROBE_TIMEOUT", "120"),
        gh_timeout=knob(cfg, "FLEET_GH_TIMEOUT", "30"), cross_timeout=knob(cfg, "FLEET_CROSS_TIMEOUT", "20"),
        siblings=siblings_of(cfg, box))
    done = run_on(cfg, box, prelude(cfg, box) + farside.FRESHNESS + farside.REFRESH, bounds, capture=True)
    said = one_line(substitution(done.out).replace("\n", "; "))
    if done.rc != 0:
        return f"{OWN_CHECKOUT}{shlex.quote(cfg.checkout)} is not at main, and the box was not asked: {said or f'exit {done.rc}'}"
    aside(said)
    argv = cfg.shim_command(OWN_REFRESHED_ARG, *words)
    sys.stdout.flush()
    sys.stderr.flush()
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # Python's SIG_IGN would survive the exec
    try:
        os.execv(argv[0], argv)
    except OSError as exc:
        return f"{OWN_CHECKOUT}{shlex.quote(cfg.checkout)} was refreshed, and the command cannot start again from it: {shlex.quote(argv[0])} ({exc.strerror})"


def claude_probe_result(done: proc.Completed) -> str:
    """An empty string means success; a failure carries the bounded diagnostic above."""
    try:
        obj: object = json.loads(done.stdout)
    except ValueError:
        obj = None
    diagnostics = [done.stderr]
    if isinstance(obj, dict):
        result = cast(dict[str, object], obj)
        answer = result.get("result")
        if done.rc == 0 and result.get("is_error") is False and isinstance(answer, str) and answer.strip():
            return ""
        if result.get("is_error") is True:
            if isinstance(answer, str):
                diagnostics.append(answer)
            errors = result.get("errors")
            if isinstance(errors, list):
                diagnostics.extend(e for e in cast(list[object], errors) if isinstance(e, str))
    elif done.rc != 0:
        diagnostics.append(done.stdout)
    if any(CLAUDE_AUTH.search(line) for line in diagnostics):
        return ("claude authentication failed. Replace any rejected exported credential or unset it to use a stored login."
                " Repair on this box with `claude auth login` or use `claude setup-token` for an unattended token")
    return "claude returned no successful headless result"


def probe_coordinator_turn(tool: str, model: str, effort: str, timeout: int) -> str:
    """Run an initial headless turn, keeping any resulting files out of the wave and checkout."""
    prompt = "Reply with the single word ok. Do not use tools.\n"
    with tempfile.TemporaryDirectory(prefix="fleet-planner-probe-") as directory:
        answer = Path(directory) / "answer"
        stdin = prompt.encode()
        if tool == "claude":
            try:
                argv = claude.readonly_argv(model, claude.BuiltinTools(""), effort=effort, persist=False)
            except ValueError as exc:
                return str(exc)
        elif tool == "agy":
            # The real planner and reviewer need tool access. This prompt needs no approvals.
            argv = ["--model", model, "--input-format", "stream-json", "--output-format", "stream-json",
                    "--settings", '{"toolPermission":"strict"}']
            stdin = agy.message(prompt)
        else:
            argv = ["exec", "--json", "-m", model, "-c", f"model_reasoning_effort={effort}",
                    "-s", "read-only", "--ephemeral", "--skip-git-repo-check", "-o", str(answer), "-"]
        try:
            done = proc.run_tool(tool, argv, cwd=directory, stdin=stdin, timeout=timeout)
        except OSError as exc:
            return f"{tool} could not start ({exc.strerror})"
        if done.rc == 124:
            return f"{tool} headless probe timed out after {timeout}s"
        if tool == "claude":
            return claude_probe_result(done)
        if done.rc == 0 and (agy.result(done.stdout)[0] if tool == "agy"
                             else answer.is_file() and answer.read_text(encoding="utf-8").strip()):
            return ""
        return f"{tool} returned no successful headless result (exit {done.rc})"


def coordinator_preflight(cfg: Config, box: str, args: list[str]) -> int:
    from ludics.fleetworker.waveprep import MODES  # prep's execution reads also use worker preflight

    if not args or len(args) % 2 == 0 or args[0].startswith("--"):
        die("preflight --planner: give the wave file, optionally followed by --mode, --model, --effort,"
            " --critic-model and --critic-effort with values")
    options: dict[str, str] = {}
    for name, value in zip(args[1::2], args[2::2], strict=True):
        if name not in ("--mode", "--model", "--effort", "--critic-model", "--critic-effort") or name in options:
            die(f"preflight --planner: invalid option or value for {shlex.quote(name)}")
        options[name] = value
    try:
        plan.validate_options(options)
    except ValueError as exc:
        die(f"preflight --planner: {exc}")
    mode = options.get("--mode", "none")
    if mode not in MODES:
        die(f"preflight --planner: --mode must be one of {', '.join(MODES)}")
    if mode == "none" and ("--model" in options or "--effort" in options):
        die("preflight --planner: --model and --effort require a paired --mode")
    if mode != "paired+critique" and ("--critic-model" in options or "--critic-effort" in options):
        die("preflight --planner: --critic-model and --critic-effort require --mode paired+critique")
    wave = load_wave(args[0], "preflight --planner")
    if not is_local(cfg, box) or not is_local(cfg, wave.agent_host):
        die(f"preflight --planner: run on the wave's coordinator box {shlex.quote(wave.agent_host)}")

    planning = wave.planning or Planning()
    worker_kinds = {wave.kind, *(p.kind for p in wave.profiles.values())}
    active_kinds = sorted(worker_kinds | planning.by_kind.keys())
    roles: list[tuple[str, str, str, str]] = []

    def probe_role(label: str, configured: PlanningModel | None, model_flag: str, effort_flag: str) -> tuple[str, str, str, str]:
        try:
            selected = plan.select_model(label, configured, options.get(model_flag), options.get(effort_flag))
        except ValueError as exc:
            die(f"preflight --planner: {exc}")
        model = selected.model
        tool = "claude" if plan.is_claude(model) else "agy" if plan.is_gemini(model) else "codex"
        return label, tool, model, selected.effort

    if mode != "none":
        if "--model" in options or not planning.by_kind:
            roles.append(probe_role("planner", planning.planner, "--model", "--effort"))
        else:
            for kind in active_kinds:
                pm = planning.planner_for(kind)
                if pm is not None or kind in worker_kinds:
                    roles.append(probe_role(f"planner ({kind})", pm, "--model", "--effort"))
    if mode == "paired+critique":
        critics: list[tuple[str, str, str, str]] = []
        if "--critic-model" in options or not planning.by_kind:
            critics.append(probe_role("critic", planning.critic, "--critic-model", "--critic-effort"))
        else:
            # A kind available only through profiles with their own critics needs no bare critic.
            bare = {wave.kind, *(p.kind for p in wave.profiles.values() if p.critic is None)}
            for kind in active_kinds:
                cm = planning.critic_for(kind)
                if cm is not None or kind in bare:
                    critics.append(probe_role(f"critic ({kind})", cm, "--critic-model", "--critic-effort"))
        if "--critic-model" not in options:
            seen = {entry[1:] for entry in critics}
            for name, cm in wave.all_profile_critics():
                entry = probe_role(f"critic (profile {name})", cm, "--critic-model", "--critic-effort")
                if entry[1:] not in seen:
                    critics.append(entry)
                    seen.add(entry[1:])
        roles.extend(critics)
    for role_name, rev in wave.all_reviews():
        rev_tool = "claude" if rev.kind == "claude" else "agy" if rev.kind == "gemini" else "codex"
        roles.append((role_name, rev_tool, rev.model, rev.effort))
    if not roles:
        return 0

    bound = knob(cfg, "FLEET_PROBE_TIMEOUT", "120")
    if not re.fullmatch(r"[1-9][0-9]*", bound):
        die(f"preflight --planner: FLEET_PROBE_TIMEOUT must be positive whole seconds, got {shlex.quote(bound)}")
    refused = False
    for role, tool, model, effort in roles:
        label = f"{shlex.quote(wave.agent_host)} {role} ({tool} {shlex.quote(model)})"
        if proc.command_argv(tool) is None:
            cli.say(f"PREFLIGHT SKIP {label}: {tool} is absent from PATH")
            continue
        why = probe_coordinator_turn(tool, model, effort, int(bound))
        if why:
            err(f"PREFLIGHT REFUSED {label}: {why}")
            refused = True
        else:
            cli.say(f"PREFLIGHT OK {label}")
    return int(refused)


def cmd_preflight(cfg: Config, args: list[str]) -> int:
    box = args[0] if args else ""
    if not box:
        die("preflight: which box?")
    if args[1:2] == ["--planner"]:
        return coordinator_preflight(cfg, box, args[2:])
    stale = own_checkout(cfg, ["preflight", *args])
    if stale:
        cli.say(f"PREFLIGHT REFUSED {shlex.quote(box)}: {stale}")
        return 1
    # The box word must name a fleet box (ludics#1490). A zsh caller's unquoted `$a` does not split,
    # so `a="mac-studio --codex"; preflight $a` handed ssh the one word as a host name; ssh refused it
    # ("hostname contains invalid characters", exit 255), and that status read as UNREACHABLE.
    if not in_roster(cfg, box) and not is_local(cfg, box):
        hint = "; a box and its options go as separate words" if box.split() != [box] else ""
        die(f"preflight: {shlex.quote(box)} is no box of this fleet (FLEET_BOXES: {' '.join(cfg.boxes.split())}){hint}")
    codex, probe, cross = "0", "1", siblings_of(cfg, box)
    cli_args: list[str] = []
    rest = args[1:]
    if "--" in rest:
        cli_args = rest[rest.index("--") + 1 :]
        rest = rest[: rest.index("--")]
    for arg in rest:
        match arg:
            case "--codex":
                codex = "1"
            case "--gemini":
                codex = "gemini"
            case "--native-codex":
                codex = "native"
            case "--native-claude":
                codex = "native-claude"
            case "--native-gemini":
                codex = "native-gemini"
            case "--no-probe":
                probe = "0"
            case "--no-cross":
                cross = ""
            case _:
                die(f"preflight: unknown option {arg}")
    if cli_args and codex not in ("1", "gemini"):
        die("preflight: -- <args> goes with --codex or --gemini (the args a Codex or Gemini CLI worker will run with)")
    done = run_preflight(cfg, box, codex, probe, cross, cli_args=cli_args)
    if done.unreachable:
        cli.say(not_reached(done, "PREFLIGHT", box))
        slots_report(cfg)
        return 4
    if codex == "gemini":
        gemini_token_report(cfg, box)
    slots_report(cfg)
    return done.rc


GEMINI_TOKEN_PATH = "~/.gemini/antigravity-cli/antigravity-oauth-token"
_GEMINI_EXPIRY_RE = re.compile(
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]+)?([Zz]|[+-][0-9]{2}:[0-9]{2})$"
)

# Read-only far-side inspection of agy's SSH token file: only a status keyword or a validated
# RFC 3339 timestamp string ever leaves the box (never access_token, refresh_token or raw JSON).
GEMINI_TOKEN_PROBE = r"""[ -n "${HOME:-}" ] || { printf '%s\n' absent; exit 0; }
f="$HOME/.gemini/antigravity-cli/antigravity-oauth-token"
if [ ! -e "$f" ] && [ ! -L "$f" ]; then
  printf '%s\n' absent
elif [ ! -f "$f" ] || [ ! -r "$f" ]; then
  printf '%s\n' unreadable
elif ! command -v jq >/dev/null 2>&1; then
  printf '%s\n' no-jq
else
  jq -sr '
    if length != 1 or (.[0] | type) != "object" then "invalid"
    else
      .[0]
      | ((if (.token | type) == "object" then .token.expiry else null end) // .expiry)
      | if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?([Zz]|[+-][0-9]{2}:[0-9]{2})$")
        then "expiry " + .
        else "no-expiry"
        end
    end
  ' "$f" 2>/dev/null || printf '%s\n' invalid
fi
"""


def parse_gemini_expiry(raw: str) -> datetime | None:
    """Parse an RFC 3339 timestamp from agy's SSH token file into UTC, or None if invalid/zero."""
    match = _GEMINI_EXPIRY_RE.fullmatch(raw.strip())
    if match is None:
        return None
    base, tz = match.groups()
    if tz in ("Z", "z"):
        tz = "+00:00"
    try:
        dt = datetime.fromisoformat(f"{base}{tz}")
        if dt.tzinfo is None or dt.year <= 1970:
            return None
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def format_duration(seconds: int) -> str:
    """Compact non-negative duration: days+hours, hours+minutes, minutes, or seconds."""
    secs = max(0, seconds)
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, rem = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes:
        return f"{minutes}m"
    return f"{rem}s"


def gemini_token_line(box: str, probe_out: str, *, now: datetime | None = None) -> str:
    """Format the PREFLIGHT GEMINI TOKEN line from the far-side probe's stdout."""
    line = next((ln.strip() for ln in probe_out.splitlines() if ln.strip()), "")
    prefix = f"PREFLIGHT GEMINI TOKEN {box}:"
    match line:
        case "absent":
            return f"{prefix} lifetime unknown (no SSH token file at {GEMINI_TOKEN_PATH})"
        case "unreadable":
            return f"{prefix} lifetime unknown (cannot read {GEMINI_TOKEN_PATH})"
        case "no-jq":
            return f"{prefix} lifetime unknown (jq absent on {box})"
        case "invalid":
            return f"{prefix} lifetime unknown (token file at {GEMINI_TOKEN_PATH} is not a JSON object)"
        case "no-expiry":
            return f"{prefix} lifetime unknown (token file at {GEMINI_TOKEN_PATH} states no expiry)"
        case _:
            if not line.startswith("expiry "):
                return f"{prefix} lifetime unknown (could not inspect {GEMINI_TOKEN_PATH})"
            exp = parse_gemini_expiry(line.removeprefix("expiry "))
            if exp is None:
                return f"{prefix} lifetime unknown (token file at {GEMINI_TOKEN_PATH} states no valid expiry)"
            cur = (now if now is not None else datetime.now(timezone.utc)).astimezone(timezone.utc)
            delta = int((exp - cur).total_seconds())
            iso = exp.strftime("%Y-%m-%dT%H:%M:%SZ")
            if delta > 0:
                return f"{prefix} {format_duration(delta)} remaining (expires {iso}, file {GEMINI_TOKEN_PATH})"
            return f"{prefix} expired {format_duration(-delta)} ago (expired {iso}, file {GEMINI_TOKEN_PATH})"


def gemini_token_report(cfg: Config, box: str) -> None:
    """Report the remaining lifetime of agy's SSH token file on ``box`` without affecting exit status."""
    done = run_on(cfg, box, GEMINI_TOKEN_PROBE, [], capture=True)
    if done.unreachable or done.rc != 0:
        cli.say(f"PREFLIGHT GEMINI TOKEN {box}: lifetime unknown (could not inspect {GEMINI_TOKEN_PATH})")
        return
    cli.say(gemini_token_line(box, done.out))


def slots_report(cfg: Config) -> None:
    """One PREFLIGHT SLOTS line with the correctness slot count this configuration gives every
    roster box -- what the registry admits (every reservation carries this spec) and what
    ``execution slot`` takes on this machine; a remote box's own batches read that box's
    environment. The count showed nowhere but in a batch's own slot line, so when an exported
    default roster dropped mac-studio to one slot, nine workers serialized on one flock with every
    preflight passing (ludics-lite#329). Under the default roster, a spec that does not name a box
    the slot default widens is that collapse for that box, and is one warning on stderr per box; a
    spec naming the box explicitly, even at one slot, is someone's choice and is not. A box whose
    GPU tokens are fewer than its slots shows them as ``<box>=<slots>(gpu=<tokens>)``
    (ludics-lite#391), with ``cpu-on-tokens`` after them where its ``--cpu`` batches may take a free one
    (slot.py's THE SHARED TOKENS), and a token spec that leaves out a box the site's token default narrows is
    the same kind of warning. A box with a short-batch lane (slot.py's THE SHORT LANE, ``lane_slot``
    with no reservation outstanding) names the lane's slot, ``<box>=<slots>(lane=<slot>)`` or
    ``<box>=<slots>(gpu=<tokens>,lane=<slot>)``: only a ``--short`` batch takes that slot, so the box
    runs one ordinary batch fewer than its count (#1780). The lane of a two-slot box, or of one with
    two slots past its GPU tokens and no ``cpu-on-tokens``, yields to an outstanding slot
    reservation, which this line does not read (``fleet-worker.sh status <box>`` does). Never changes the preflight's verdict."""
    from ludics.fleetworker.slot import lane_slot  # slot.py imports execution.py, which imports this module

    out = ""
    for b in cfg.boxes.split():
        try:
            n = box_correctness_slots_text(cfg, b)
        except SpecError as exc:
            err(f"PREFLIGHT SLOTS WARNING: {exc}; every `execution slot` and reservation under it refuses")
            return
        try:
            t = box_gpu_tokens_text(cfg, b)
            shared = box_cpu_on_tokens(cfg, b)
        except SpecError as exc:
            err(f"PREFLIGHT SLOTS WARNING: {exc}; every `execution slot` refuses")
            return
        # The GPU tokens only where they bind (ludics-lite#391): fewer than the slots. The lane
        # wherever the box has one.
        lane = lane_slot(int(n), int(t), None, shared)
        notes = [f"gpu={t}", *(["cpu-on-tokens"] if shared else [])] if int(t) < int(n) else []
        notes += [f"lane={lane}"] if lane is not None else []
        out += f" {b}={n}({','.join(notes)})" if notes else f" {b}={n}"
    env = cfg.env
    if "FLEET_BOX_CORRECTNESS_SLOTS" in env:
        src = "FLEET_BOX_CORRECTNESS_SLOTS"
    elif cfg.default_roster:
        src = "site default"
    else:
        src = "custom roster: one slot each"
    if "FLEET_BOX_GPU_TOKENS" in env:
        src += "; FLEET_BOX_GPU_TOKENS"
    if "FLEET_BOX_CPU_ON_TOKENS" in env:
        src += "; FLEET_BOX_CPU_ON_TOKENS"
    cli.say(f"PREFLIGHT SLOTS{out} ({src})")
    if not cfg.default_roster:
        return
    named = {pair.partition("=")[0] for pair in cfg.slots.split()}
    for b in WIDENED:
        if b not in named:
            err(
                f'PREFLIGHT SLOTS WARNING: the default roster, but FLEET_BOX_CORRECTNESS_SLOTS="{cfg.slots}" does not'
                f" name {b}, which falls to one slot (the site default gives it more); every correctness batch there"
                " serializes"
            )
    # The mirror image for the token pool: a GPU-token spec that leaves out a box the site default
    # holds to fewer GPU batches than slots lets every slot there hold the GPU -- rog-nv-linux's
    # measured CUDA_ERROR_OUT_OF_MEMORY shape. Only when the box has more slots than that default.
    tokened = {pair.partition("=")[0] for pair in cfg.gpu_tokens.split()}
    for pair in GPU_TOKENS_DEFAULT.split():
        b, _, t = pair.partition("=")
        if b in tokened:
            continue
        try:
            n = box_correctness_slots_text(cfg, b)
        except SpecError:
            continue  # the roster loop above has already warned, and returned
        if int(n) > int(t):
            err(
                f'PREFLIGHT SLOTS WARNING: the default roster, but FLEET_BOX_GPU_TOKENS="{cfg.gpu_tokens}" does not'
                f" name {b}, so all {n} of its slots may hold its GPU at once (the site default allows {t}); GPU"
                " batches there can run out of device memory"
            )


def refresh_box(cfg: Config, box: str, *, to_stderr: bool = False) -> int:
    """The far-side refresh on one box: its line on stdout (stderr with ``to_stderr``, as the
    refresh after an ``execution run`` prints it beside the record), exit 0/1 (1 also for a REFRESH
    REFUSED line: a word off the allowlist), or 4 with a REFRESH UNREACHABLE line when the box
    did not answer (asleep, off the network: not checked), REFRESH UNRESOLVED when ssh refused its name."""
    script = prelude(cfg, box) + farside.FRESHNESS + farside.REFRESH
    say = aside if to_stderr else cli.say
    bounds = farside.REFRESH_ARGS.words(fetch_timeout=knob(cfg, "FLEET_REFRESH_TIMEOUT", "30"), probe_timeout="", gh_timeout="",
                                        cross_timeout="", siblings="")
    try:
        done = run_on(cfg, box, script, bounds, stdout_to_stderr=to_stderr)
    except BoxRefused as refused:
        # A refusal is this box's line, not the end of the caller: a dispatch's best-effort refresh
        # keeps the dispatch's own status, and `refresh a b` goes on to b.
        say(one_line(f"REFRESH REFUSED {box}: {refused.message}"))
        return 1
    if done.unreachable:
        say(not_reached(done, "REFRESH", box, ": the state of its skills checkout is unknown"))
        return 4
    return done.rc


def cmd_refresh(cfg: Config, args: list[str]) -> int:
    """``refresh <box>...``: bring each box's skills checkout to origin/main, or report why not.
    Exit 1 when any box was not refreshed (a word that names no box is a REFRESH REFUSED line, and the
    boxes after it are still refreshed), else 4 when any did not answer, else 0."""
    if not args:
        die("refresh: which box(es)?")
    for box in args:
        if box.startswith("-"):
            die(f"refresh: unknown option {box}")
    worst = 0
    for box in args:
        rc = refresh_box(cfg, box)
        if rc == 1 or (rc != 0 and worst == 0):
            worst = rc
    return worst

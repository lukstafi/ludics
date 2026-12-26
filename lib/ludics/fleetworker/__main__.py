"""``scripts/py -m ludics.fleetworker <fleet-worker.sh path> <verb> <args...>``

What fleet-worker.sh runs for every verb, before the shell reads any configuration of its own: the
script's path as it was invoked (``"$0"``, from which the checkout and its sibling scripts are
found, and whose header is the usage text), then the verb and its arguments exactly as given. Every
knob is read from the environment, as the shell read it (``ludics.fleetworker.config``).

Every verb is served here (ludics-lite#403): the coordinator lease (claim, release, coordinator),
the halt (halt, resume-launches, halted), the native gate (gate), every ``execution`` action, the
preflight and refresh (``preflight``), a CLI worker's life (``workers``: launch, attach, status,
log, unstick, close, ls), the supervision reads (``supervision``: load, prs), the observers' read
(``status``: status --json), a new scan's check
of the open sibling heads (``siblingscan``) and the wave board (``board``: set, spawned, note, log,
show, check, takeover, close, tally) and the fleet's schedule (``schedule``). The one answer
fleet-worker.sh still gives itself is ``execution slot --probe``, which must answer on a box with no
Python >= 3.12 (THE PROBE WITHOUT PYTHON, in fleet-worker.sh). Under a coordinator's far side,
every verb first checks the registry pin (``config.pin_refusal``, ludics-lite#632).
"""

import os
import re
import sys
from dataclasses import replace

from ludics import cli
from ludics.fleetworker import board, execution, farsideclose, gate, lease, preflight, siblingscan, status, supervision, wave, workers
from ludics.fleetworker.config import LEASE_STATUS_ARG, OWN_REFRESHED_ARG, Config, load_config, pin_refusal
from ludics.fleetworker.farside import clear_git_repo_vars
from ludics.fleetworker.identity import PROG, die

VERBS = (
    "preflight",
    "refresh",
    "gate",
    "launch",
    "attach",
    "status",
    "log",
    "stream",
    "unstick",
    "close",
    "ls",
    "load",
    "prs",
    "last-pushed",
    "sibling-scan",
    "board",
    "schedule",
    "farside-close",
    "wave",
    "execution",
    "halt",
    "resume-launches",
    "halted",
    "claim",
    "release",
    "coordinator",
)


# The verbs that run the caller's own command in this process's environment. That command gets git's
# repository variables as the caller set them: a batch under a git hook may need the hook's
# GIT_INDEX_FILE. The git these two run for themselves leaves the variables out at each call
# (treestate.py, holdrecord.py, leg.hold_in_worktree).
RUNS_CALLERS_COMMAND = (["execution", "slot"], ["execution", "hold"])


def usage_text(script: str) -> str:
    """``sed -n '/^# Usage:/,/^# Exit:/p' "$0" | sed 's/^# \\{0,1\\}//'``: the script header's usage
    block, from its ``# Usage:`` line through its ``# Exit:`` line, the comment marks dropped."""
    try:
        with open(script, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().split("\n")
    except OSError:
        return ""
    out: list[str] = []
    inside = False
    for line in lines:
        if not inside and line.startswith("# Usage:"):
            inside = True
        elif not inside:
            continue
        out.append(re.sub(r"^# ?", "", line))
        if line.startswith("# Exit:") and len(out) > 1:
            inside = False
    return "".join(line + "\n" for line in out)


def usage(cfg: Config) -> int:
    sys.stdout.flush()
    sys.stderr.write(usage_text(cfg.script))
    sys.stderr.flush()
    return 2


def dispatch(argv: list[str]) -> int:
    if not argv:
        die("usage: python -m ludics.fleetworker <fleet-worker.sh path> <verb> [args...]")
    cfg = load_config(argv[0], os.environ)
    refusal = pin_refusal(cfg)
    if refusal:
        # Under a coordinator's far side, a box that would read another registry than the
        # coordinator's refuses every verb before it reads anything (ludics-lite#632).
        cli.exit_with(1, refusal)
    args = argv[1:]
    if args[:1] == [LEASE_STATUS_ARG]:
        cfg = replace(cfg, lease_loss_status=lease.LEASE_LOST_STATUS)
        args = args[1:]
    if args[:1] == [OWN_REFRESHED_ARG]:
        cfg = replace(cfg, own_refreshed=True)
        args = args[1:]
    if args[:2] not in RUNS_CALLERS_COMMAND:
        # Every other verb names its checkout, by `git -C` or by the directory it runs in, and an
        # inherited GIT_DIR would outrank both, here and in every command the verb starts (ludics#2115).
        clear_git_repo_vars(os.environ)
    return run_verb(cfg, args[0] if args else "", args[1:])


def run_verb(cfg: Config, verb: str, rest: list[str]) -> int:
    """The verb table: each arm hands one verb to the module that serves it, and anything else
    prints the usage. Kept apart from ``dispatch``'s reads, which every verb passes, so the suite
    map can send a change to an arm to the ``usage`` section and the arm's own module's line
    (lib/ludics/README.md, *Which suites drive each module*, ludics#1035)."""
    match verb:
        case "preflight":
            return preflight.cmd_preflight(cfg, rest)
        case "refresh":
            return preflight.cmd_refresh(cfg, rest)
        case "gate":
            return gate.cmd_gate(cfg, rest)
        case "launch":
            return workers.cmd_launch(cfg, rest)
        case "attach":
            return workers.cmd_attach(cfg, rest)
        case "status":
            # `status --json` is the observers' read (status.py); any other first word is a box,
            # alone its window line (status.py, THE BOX'S WINDOW), with a name a CLI worker's stall read.
            if rest[:1] == ["--json"]:
                return status.cmd_status_json(cfg, rest)
            if len(rest) == 1 and not rest[0].startswith("-"):
                return status.cmd_status_box(cfg, rest)
            return workers.cmd_status(cfg, rest)
        case "log":
            return workers.cmd_log(cfg, rest)
        case "stream":
            # Imported in its arm, as `wave` imports its modules: the import line stays untouched.
            from ludics.fleetworker import stream

            return stream.cmd_stream(cfg, rest)
        case "unstick":
            return workers.cmd_unstick(cfg, rest)
        case "close":
            return workers.cmd_close(cfg, rest)
        case "ls":
            return workers.cmd_ls(cfg, rest)
        case "load":
            return supervision.cmd_load(cfg, rest)
        case "prs":
            return supervision.cmd_prs(cfg, rest)
        case "last-pushed":
            from ludics.fleetworker import lastpushed

            return lastpushed.cmd_last_pushed(rest)
        case "sibling-scan":
            return siblingscan.cmd_sibling_scan(cfg, rest)
        case "board":
            return board.cmd_board(cfg, rest)
        case "schedule":
            from ludics.fleetworker import schedule

            return schedule.cmd_schedule(cfg, rest)
        case "farside-close":
            return farsideclose.cmd_farside_close(cfg, rest)
        case "wave":
            return wave.cmd_wave(cfg, rest)
        case "execution":
            return execution.cmd_execution(cfg, rest)
        case "halt":
            return lease.cmd_halt(cfg, rest)
        case "resume-launches":
            return lease.cmd_resume_launches(cfg, rest)
        case "halted":
            return lease.cmd_halted(cfg, rest)
        case "claim":
            return lease.cmd_claim(cfg, rest)
        case "release":
            return lease.cmd_release(cfg, rest)
        case "coordinator":
            return lease.cmd_coordinator(cfg, rest)
        case _:
            return usage(cfg)


def main() -> int:
    # The caller's PYTHONPATH comes back before anything runs (cli.main), so a batch under
    # `execution slot`/`hold` sees the environment it was given; a reader that goes away ends the
    # verb by SIGPIPE, as it ended the shell (cli.die_of_sigpipe).
    return cli.main(PROG, dispatch)


if __name__ == "__main__":
    sys.exit(main())

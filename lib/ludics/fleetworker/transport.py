"""Reaching a box: how the far-side shell scripts travel (fleet-worker.sh's ``run_on``, ``put_file``,
``prelude``).

fleet-worker.sh's FAR SIDE stays bash (``ludics.fleetworker.farside``), composed by the near side
and read by ``bash -s`` on the box -- a local child for this box (``is_local``), ``ssh <box> bash -s``
for any other -- with its arguments as its words (by name for farside.py's, leg.py's
and tiprun.py's: farargs.py). Only the near side moved to Python
(ludics-lite#403), so every line a box runs is exactly what it ran, and the anchor's lease lock
(``take_lock``, a mkdir lock recording its holder's pid and start time) is still one implementation.

``prelude`` is what every far side starts with: the paths, BOX and its locality, the coordinator's
fleet configuration for any fleet-worker.sh the far side starts (``fleet_worker``, below), then the
shell's prelude helpers byte for byte. ``run`` starts a process with a script on its stdin and the far
side's stderr passed through. ``ludics.proc.run_tool`` also accepts script bytes as stdin and captures
both output streams for callers such as the bounded registry read.
"""

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import IO

from ludics import cli
from ludics.fleetworker import graces
from ludics.fleetworker.config import REGISTRY_PIN, Config, anchor_name, in_roster, registry_pin
from ludics.fleetworker.farside import FLEET_PYTHON, HELPERS
from ludics.fleetworker.sshlog import SshLog

SSH_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=15",
    "-o", "ServerAliveInterval=30",
    "-o", "ServerAliveCountMax=4",
]  # fmt: skip

# ssh's own transport failure; a local child cannot produce it, so it always means the box never
# answered, or ssh refused its name (``Done.unresolved``), and the caller concludes nothing.
UNREACHABLE = 255


@dataclass(frozen=True)
class Done:
    """A finished far-side run: its status, its stdout when it was captured (else empty), and where ssh
    itself failed, of its own log (sshlog.py, which has said why): its sentence when it refused the box's
    name before connecting (else empty), whether it shows ssh got past the name (PAST THE NAME), and whether
    its lookup of the name failed (THE FAILED LOOKUP)."""

    rc: int
    out: str
    unresolved: str = field(default="", kw_only=True)
    past_name: bool = field(default=False, kw_only=True)
    lookup_failed: bool = field(default=False, kw_only=True)

    @property
    def unreachable(self) -> bool:
        """ssh did not reach the box: it did not answer, or its name was refused (``unresolved``)."""
        return self.rc == UNREACHABLE


def is_local(cfg: Config, box: str) -> bool:
    return box == "local" or (cfg.local_box != "" and box == cfg.local_box)


def fleet_name(cfg: Config, box: str) -> str:
    """A configured box as a fleet name: ``local`` is this box's own name, when it has one."""
    return cfg.local_box if box == "local" and cfg.local_box else box


# ONE BOX-WORD CHECK, IN THE TRANSPORT (ludics#1528). Every far side reaches its box through
# ``far_argv`` (``run_on``'s, and the bounded callers' that start it with ``proc.run_tool``) or
# ``put_file``, so the box word is checked here, once, not per verb. ssh exits 255 both when a box
# does not answer and when it refuses its own arguments, and every caller reads 255 as UNREACHABLE:
# a typo, or `"box --flag"` handed over as one word (ludics#1490), sent someone to wake a box that
# was up.
#
# The boundary, a fail-closed allowlist. The transport reaches ``local``, this box's own fleet name,
# an exact FLEET_BOXES word, the configured anchor (FLEET_ANCHOR) and the configured lab host
# (FLEET_LAB_HOST); the last two are names the configuration gives ssh, and need not be roster
# entries. A remote word starting with `-` is never admitted, since ssh would read it as an option.
# Any other word is refused by name (``BoxRefused``, exit 2) before anything connects, so nothing
# has changed when it ends the verb. A verb with a stricter rule of its own keeps it beside this one
# (``preflight <box>`` and farside-close: a roster box or this box only). Of the multi-box verbs,
# ``ls`` checks every word first; ``refresh`` refuses a word on its own line and refreshes the others.
#
# An admitted word must also be a host ssh takes: SSH_REFUSES is the characters OpenSSH's own check
# refuses ("hostname contains invalid characters", exit 255), read in the host, the part after the last
# `@`, which may not start with `-` either. ssh's own list may be longer in another version; such a word ends as a box that did not answer.
# A name that does not resolve is ssh's to find: ``run_on`` and ``put_file`` report it as
# ``Done.unresolved`` (sshlog.py).
SSH_REFUSES = re.compile(r"""['"`$\\;&<>|(){},\s\x00-\x1f\x7f]""")


class BoxRefused(cli.Exit):
    """A box word the transport will not hand ssh: the verb ends exit 2 with the reason, before
    anything connected, so nothing ran on any box by that word."""

    def __init__(self, message: str) -> None:
        super().__init__(2, message)


def box_refusal(cfg: Config, box: str) -> str:
    """Why the transport will not reach ``box`` (the allowlist above), or empty when it will."""
    if is_local(cfg, box):
        return ""
    # A word ssh would read as an option is never a destination, whatever the configuration says.
    if box and not box.startswith("-") and (in_roster(cfg, box) or box in (cfg.anchor, cfg.lab_host)):
        host = box.rpartition("@")[2]
        bad = SSH_REFUSES.search(host)
        what = f"holds {bad[0]!r}, which ssh takes in no host name" if bad else (
            "names a host that starts with '-', which ssh takes for none" if host.startswith("-") else "")
        return f"{shlex.quote(box)} {what}; nothing was run" if what else ""
    hint = "; a box and its options go as separate words" if len(box.split()) > 1 else ""
    return (
        f"{shlex.quote(box)} is no box of this fleet (FLEET_BOXES: {' '.join(cfg.boxes.split())};"
        f" anchor {shlex.quote(cfg.anchor)}; lab host {shlex.quote(cfg.lab_host)}){hint}; nothing was run"
    )


def check_box(cfg: Config, box: str) -> None:
    """Raise ``BoxRefused`` for a box word the transport will not reach."""
    why = box_refusal(cfg, box)
    if why:
        raise BoxRefused(why)


def emit_var(name: str, value: str) -> str:
    """A far-side assignment: a leading literal ``$HOME/`` stays expandable there, the rest quoted."""
    if value.startswith("$HOME/"):
        return f'{name}="$HOME"/{shlex.quote(value[len("$HOME/") :])}\n'
    return f"{name}={shlex.quote(value)}\n"


# THE COORDINATOR'S FLEET CONFIGURATION ON THE FAR SIDE (ludics-lite#632). A fleet-worker.sh that a
# far side starts on a box -- `execution leg`'s slot or hold, `execution tip-run`'s `slot --bg` --
# reads its configuration from its environment, which on a remote box is that box's own (its
# ~/.config/fleet/env.sh, sourced by the ssh shell's ~/.bashrc, and the header's defaults). So
# every such start goes through the prelude's `fleet_worker`, which runs it under the
# coordinator's resolved value of each knob below: the facts every box must resolve alike.
#
# The boundary, a fail-closed allowlist: FORWARDED alone travels. Never forwarded, because each is
# the box's own: FLEET_LOCAL_BOX (its name), FLEET_SLOT_STATE (its slot locks, which every caller
# on the box must share, or two caps would count two lock sets), ISSUE_WAVE_STATE (its worker
# state; the far side's own paths already come from the prelude's STATE), FLEET_SYSTEMD_INHIBIT,
# FLEET_CAFFEINATE and FLEET_TMUX_SOCKET; nor the per-call bounds (FLEET_*_TIMEOUT, FLEET_*_WAIT, FLEET_SLOT_WINDOW_POLL)
# or the identity (FLEET_COORDINATOR: a far side's verbs read the registry, which needs none). Only
# a far side that starts fleet-worker.sh gets the knobs, and only for that process and what it
# starts: never the far shell itself, whose children include a launch's tmux server, which would
# keep them in its global environment for every later session (the hazard ludics-lite#327 names).
# Where the far side reaches a box by a hand-written ssh instead (no run_on), nothing travels:
# that is what `execution leg` is for.
#
# The registry's location is pinned too (config.REGISTRY_PIN): FLEET_ANCHOR travels as a fleet
# name, so a coordinator anchor of `local` becomes the coordinator's own box name, and with no name
# to give it the start is REFUSED on the far side, never run against the box's own state. The pin
# goes with the knobs, and any fleet-worker.sh under the started one checks it.
#
# FLEET_RUNNER_GRACE (THE GRACES, graces.py, ludics#827) travels as the operator's value, empty
# with none. A figure settled from a project's file does not (graces.operators): a leg, whose far wrappers must
# take their graces from the input it sized its far stop's bound and its own wait by, hands that on itself, and a
# loop run's slot settles its own on the box.
FORWARDED = (
    "FLEET_BOXES",
    "FLEET_HOSTNAME_MAP",
    "FLEET_ANCHOR",
    "FLEET_ANCHOR_STATE",
    "FLEET_LAB_HOST",
    "FLEET_BOX_CORRECTNESS_SLOTS",
    "FLEET_BOX_GPU_TOKENS",
    "FLEET_BOX_CPU_ON_TOKENS",
    "FLEET_SKILLS_REPO",
    "FLEET_RUNNER_GRACE",
)

# The far side's runner of a fleet-worker.sh: `fleet_worker <fleet-worker.sh> <verb> ...`, its
# configuration FLEET_FORWARD (the names above and the pin, as `env` assignments), or, when the
# coordinator's configuration cannot be given to this box, a refusal naming why (exit 2, as a
# usage refusal: the call cannot be made from here as configured).
FLEET_WORKER = r"""fleet_worker() {
  if [ -n "$FLEET_FORWARD_REFUSED" ]; then
    printf '%s\n' "fleet-worker.sh not started on $BOX: $FLEET_FORWARD_REFUSED" >&2
    return 2
  fi
  env "${FLEET_FORWARD[@]}" "$@"
}
"""


class Unforwardable(Exception):
    """The coordinator's configuration names something the box cannot resolve as it does."""


def fleet_box_of(cfg: Config, box: str, variable: str, value: str) -> str:
    """A box-valued knob for the far side: ``local`` is the coordinator's own box, by name."""
    if value != "local" or is_local(cfg, box):
        return value
    if cfg.local_box:
        return cfg.local_box
    raise Unforwardable(
        f"the coordinator's {variable} is local, and its own box has no fleet name to give {box}"
        " (set FLEET_LOCAL_BOX on the coordinator)"
    )


def forwarded(cfg: Config, box: str) -> list[tuple[str, str]]:
    """The coordinator's resolved value of each FORWARDED knob, then the registry pin, as the far
    side's fleet-worker.sh must read them. Values travel unexpanded: a ``$HOME/`` path is expanded
    where it is used (the anchor's state on the anchor), never on the box in between."""
    anchor = fleet_box_of(cfg, box, "FLEET_ANCHOR", cfg.anchor)
    values = {
        "FLEET_BOXES": cfg.boxes,
        "FLEET_HOSTNAME_MAP": cfg.hostname_map,
        "FLEET_ANCHOR": anchor,
        "FLEET_ANCHOR_STATE": cfg.anchor_state,
        "FLEET_LAB_HOST": fleet_box_of(cfg, box, "FLEET_LAB_HOST", cfg.lab_host),
        "FLEET_BOX_CORRECTNESS_SLOTS": cfg.slots,
        "FLEET_BOX_GPU_TOKENS": cfg.gpu_tokens,
        "FLEET_BOX_CPU_ON_TOKENS": cfg.cpu_on_tokens,
        "FLEET_SKILLS_REPO": cfg.skills_repo,
        "FLEET_RUNNER_GRACE": graces.operators(cfg.env),
    }
    pin = registry_pin(anchor if anchor != "local" else anchor_name(cfg), cfg.anchor_state)
    return [(name, values[name]) for name in FORWARDED] + [(REGISTRY_PIN, pin)]


def forward_text(cfg: Config, box: str) -> str:
    """The prelude's FLEET_FORWARD and FLEET_FORWARD_REFUSED, then ``fleet_worker``."""
    try:
        pairs = forwarded(cfg, box)
    except Unforwardable as why:
        return f"FLEET_FORWARD=()\nFLEET_FORWARD_REFUSED={shlex.quote(str(why))}\n" + FLEET_WORKER
    words = " ".join(shlex.quote(f"{name}={value}") for name, value in pairs)
    return f"FLEET_FORWARD=({words})\nFLEET_FORWARD_REFUSED=''\n" + FLEET_WORKER


def prelude(cfg: Config, box: str) -> str:
    """What every far-side script here starts with: BOX is the name the coordinator addressed the
    box by, so every line it prints is greppable by that name."""
    return (
        emit_var("STATE", cfg.state)
        + emit_var("SKILLS_REPO", cfg.skills_repo)
        + emit_var("ANCHOR_STATE", cfg.anchor_state)
        + f"TMUX_SOCKET={shlex.quote(cfg.tmux_socket)}\n"
        + f"BOX={shlex.quote(box)}\n"
        + f"FEEDER_WAIT={shlex.quote(cfg.feeder_wait)}\n"
        + f"BOX_IS_LOCAL={1 if is_local(cfg, box) else 0}\n"
        + forward_text(cfg, box)
        + HELPERS
    )


# A SHIPPED PROGRAM'S PAYLOAD (ludics-lite#636). The execution registry and the board store run on the
# anchor as Python reading its program from stdin (a here-document of the module's source), their
# small words -- state root, action, coordinator, token, roster, slots, endpoint map, names -- as
# argv. Their JSON payload does not ride argv: one argv word is capped (Linux's MAX_ARG_STRLEN,
# 128 KiB, for the local `bash -s` and for ssh's one remote command word alike), and a payload past
# it failed execve (exit 127) with nothing recorded. It travels inside the far-side script instead,
# which is the far shell's stdin and has no such cap, as a second here-document: the program's file
# descriptor 3, holding ONE line, the payload as a JSON string (ASCII-escaped, so no line of it can
# be the delimiter, it starts with `"`, and no byte of it is ever a shell word). The program's argv
# says so with the payload word PAYLOAD_ON_FD, which no JSON payload can be; the program reads fd 3
# to its end, decodes the one string, and closes it (registry.py's and boardstore.py's
# ``payload_word``). Any other payload word is the payload itself, as a direct ``python registry.py``
# call and the in-process suites pass it.
PAYLOAD_ON_FD = "-"


def shipped_python(find_python: str, source: str, tag: str, payload: str) -> str:
    """The far side's last lines: ``source`` run as a program from stdin by the ``$py`` that
    ``find_python`` sets, ``"$ANCHOR_STATE" "$@"`` its argv (the payload word PAYLOAD_ON_FD among
    them), ``payload`` on its fd 3 (the contract above), and on its fd 4 THE LEASE FACTS the
    lease-mutation prelude read (``lease.lease_scan``'s ``lease_facts_out``; empty with no prelude,
    when the program checks no lease). ``tag`` delimits the source; ``tag_PAYLOAD`` the payload."""
    return (
        find_python
        + f"\"$py\" -X utf8 -P - \"$ANCHOR_STATE\" \"$@\" 4<<<\"${{lease_facts_out-}}\" 3<<'{tag}_PAYLOAD' <<'{tag}'\n"
        + json.dumps(payload)
        + f"\n{tag}_PAYLOAD\n"
        + source
        + f"\n{tag}\n"
    )


# The far side's interpreter for the execution registry: the first that reports >= 3.12, in
# scripts/py's order (farside.FLEET_PYTHON, which the preflight's probe of a box shares). Here, not
# in execution.py, so a reader that must not import registry.py (its fcntl: pr-review.sh merge's
# MEASUREMENT INPUTS on Git Bash) composes the same far side.
FIND_PYTHON = (
    FLEET_PYTHON
    + 'py=$(fleet_python) || { echo "EXECUTION REFUSED: no Python >= 3.12 on $BOX to run the execution registry'
    + " (scripts/py's probe; install one, or name it in LUDICS_PY_CANDIDATES)\" >&2; exit 1; }\n"
)

# The execution registry's program, read as text and shipped to the anchor (never imported here).
REGISTRY_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "registry.py")


def registry_command(source: str, payload: str) -> str:
    """The far side's last lines: the registry's source as the program, its argv after it, and the
    payload on its fd 3 (``shipped_python``; the argv's payload word is PAYLOAD_ON_FD)."""
    return shipped_python(FIND_PYTHON, source, "FLEET_EXECUTION_PY", payload)


# THE CARRIED BG-RUN.SH. A far side that reads a bg-run directory runs the coordinator's own
# bg-run.sh -- the one beside this fleet-worker.sh -- never the far box's skills checkout's copy, so
# every run's `wait` line is printed by the version whose grammar ludics.bgrun reads, however far
# that box's checkout lags or leads (ludics#826's one parser). The source travels inside the far-side
# script, the far shell's stdin, as a here-document: a script opens it with ``<<'BG_RUN_TAG'``
# (quoted, so nothing in it is expanded) and ``carried_bg_run`` is its body and closing line. Its
# readers: ``conclude --from-bg-run`` (one `bash -s` of it) and ``board takeover`` (it writes it to a
# scratch file, once, for its loop over the runs). ``tip-run --wait`` takes the bare source
# (``bg_run_source``): bash may keep a here-document in a temporary file, which a full disk denies.
BG_RUN_TAG = "FLEET_BG_RUN_SH"


def bg_run_path(cfg: Config) -> str:
    """The coordinator's bg-run.sh: the one beside this fleet-worker.sh."""
    return os.path.join(cfg.here, "bg-run.sh")


def bg_run_source(path: str) -> str:
    """bg-run.sh at ``path`` (``bg_run_path``'s, but for a suite), newline-terminated. Raises OSError
    when it cannot be read; each caller says so in its own words."""
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        source = f.read()
    return source + ("" if source.endswith("\n") else "\n")


def carried_bg_run(path: str) -> str:
    """``bg_run_source`` as a here-document's body and closing ``BG_RUN_TAG`` line."""
    return bg_run_source(path) + BG_RUN_TAG + "\n"


def run(
    argv: Sequence[str],
    *,
    stdin: bytes | IO[bytes] | None = None,
    capture: bool = False,
    stdout_to_stderr: bool = False,
    stderr_null: bool = False,
    env: Mapping[str, str] | None = None,
) -> Done:
    """Start ``argv``; stderr is the caller's (or the null device: ``2>/dev/null``). stdin is
    ``stdin`` when given, bytes to feed it or an open file (else inherited), stdout captured, sent to our stderr (the shell's ``>&2``),
    or the caller's. A program that cannot be started completes 127, as the shell's would."""
    sys.stdout.flush()
    sys.stderr.flush()
    out = subprocess.PIPE if capture else (sys.stderr.fileno() if stdout_to_stderr else None)
    try:
        proc = subprocess.run(
            list(argv),
            input=stdin if isinstance(stdin, bytes) else None,
            stdin=None if isinstance(stdin, bytes) else stdin,
            stdout=out,
            stderr=subprocess.DEVNULL if stderr_null else None,
            env=None if env is None else dict(env),
            check=False,
        )
    except OSError as exc:
        if not stderr_null:
            sys.stderr.write(f"{argv[0]}: {exc.strerror}\n")
        return Done(127, "")
    text = proc.stdout.decode("utf-8", "surrogateescape") if capture else ""
    return Done(proc.returncode, text)


def run_on(
    cfg: Config, box: str, script: str, args: Sequence[str], *, capture: bool = False, stdout_to_stderr: bool = False,
    execs_reader: bool = False,
) -> Done:
    """Run ``script`` (on stdin) on the box, ``args`` as its words: a local ``bash -s`` here, ``bash -s``
    over ssh for any other box, its arguments quoted for the remote login shell (bash on every box).
    ``execs_reader`` is for a script whose own shell ``exec``s a program that reads the rest of it: it
    travels in a pipe here too (``_script_file``).
    A box word the transport will not reach raises BoxRefused (exit 2) before anything starts."""
    argv = far_argv(cfg, box, args)
    data = script.encode("utf-8", "surrogateescape")
    if is_local(cfg, box) and not execs_reader and (source := _script_file(data)) is not None:
        with source:
            return run(argv, stdin=source, capture=capture, stdout_to_stderr=stdout_to_stderr)
    return _run_far(argv, data, capture=capture, stdout_to_stderr=stdout_to_stderr)


def _script_file(data: bytes) -> IO[bytes] | None:
    """``data`` in a file for a local ``bash -s``, which reads a pipe one byte at a time and a file by the
    block. The file has no name from the moment it is made: two calls at once share nothing, and it goes
    with its last reader, however either ends. None where none can be written (a full disk): the pipe serves.
    Before it forks a child, bash moves the file back to the line it is at, so the child reads on from there; bash
    3.2 (macOS's) does not before an ``exec``, whose program starts past the block: ``run_on``'s ``execs_reader``."""
    try:
        source = tempfile.TemporaryFile()
    except OSError:
        return None
    try:
        source.write(data)
        source.seek(0)
    except OSError:
        with contextlib.suppress(OSError):
            source.close()
        return None
    return source


def _run_far(argv: Sequence[str], stdin: bytes, *, capture: bool = False, stdout_to_stderr: bool = False) -> Done:
    with SshLog(argv) as log:
        done = run(log.argv, stdin=stdin, capture=capture, stdout_to_stderr=stdout_to_stderr)
        return replace(done, **log.ended(done.rc))


def far_argv(cfg: Config, box: str, args: Sequence[str]) -> list[str]:
    """The command that reads a far-side script on stdin on the box (``run_on``'s). A box word the
    transport will not reach (``box_refusal``) raises BoxRefused, and nothing is started."""
    if is_local(cfg, box):
        return [_bash(), "-s", "--", *args]
    check_box(cfg, box)
    quoted = "".join(" " + shlex.quote(a) for a in args)
    return [_ssh(), *SSH_OPTS, box, "bash -s --" + quoted]


def _bash() -> str:
    return shutil.which("bash") or "/bin/bash"


def _ssh() -> str:
    return shutil.which("ssh") or "ssh"


# The writer of a file on the box: its bytes are stdin, so nothing in it is ever a shell word anywhere.
_PUT = 'mkdir -p "$(dirname "$1")" && cat > "$1"'


def put_file(cfg: Config, box: str, src: str, dst: str, shipped: Callable[[bytes], None] | None = None) -> Done:
    """Copy a local file to a path on the box, its parent created (fleet-worker.sh's ``put_file``).
    The destination travels as ONE quoted word ($HOME kept expandable, the rest quoted), never
    interpolated into the command text where a quote or $() in a configured path would run.
    ``shipped`` is told the bytes that are sent: a second read of ``src`` may find others."""
    if not is_local(cfg, box):
        check_box(cfg, box)  # before the source is opened: a refused box never reads it
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError as exc:
        sys.stderr.write(f"{src}: {exc.strerror}\n")
        return Done(1, "")
    if shipped is not None:
        shipped(data)
    if is_local(cfg, box):
        return run([_bash(), "-c", _PUT, "--", cfg.path(dst)], stdin=data)
    if dst.startswith("$HOME/"):
        word = '"$HOME"/' + shlex.quote(dst[len("$HOME/") :])
    else:
        word = shlex.quote(dst)
    return _run_far([_ssh(), *SSH_OPTS, box, f"bash -c '{_PUT}' -- {word}"], data)


def err(text: str) -> None:
    """A line on stderr as the shell's ``echo ... >&2`` wrote it: no prefix, after any stdout."""
    sys.stdout.flush()
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def aside(text: str) -> None:
    """``err`` where the line may be lost: beside an outcome that stands whatever stderr does
    (``cli.diagnose``). ``err`` raises when it cannot write, which ``assign`` reads as an outcome unknown."""
    cli.diagnose(text + "\n")


def substitution(text: str) -> str:
    """What the shell's ``$(...)`` keeps of a command's output: every trailing newline dropped."""
    return text.rstrip("\n")


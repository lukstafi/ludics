"""Reaching a box: how the far-side shell scripts travel (fleet-worker.sh's ``run_on``, ``put_file``,
``prelude``).

fleet-worker.sh's FAR SIDE stays bash (``ludics.fleetworker.farside``), composed by the near side
and read by ``bash -s`` on the box -- a local child for this box (``is_local``), ``ssh <box> bash -s``
for any other -- with its arguments as positional parameters. Only the near side moved to Python
(ludics-lite#403), so every line a box runs is exactly what it ran, and the anchor's lease lock
(``take_lock``, a mkdir lock recording its holder's pid and start time) is still one implementation.

``prelude`` is what every far side starts with: the paths, BOX and its locality, the coordinator's
fleet configuration for any fleet-worker.sh the far side starts (``fleet_worker``, below), then the
shell's prelude helpers byte for byte. ``run`` starts a process with a script on its stdin and the far
side's stderr passed through. ``ludics.proc.run_tool`` also accepts script bytes as stdin and captures
both output streams for callers such as the bounded registry read.
"""

import json
import os
import re
import shlex
import shutil
import queue
import select
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ludics import cli
from ludics.fleetworker.config import REGISTRY_PIN, Config, anchor_name, in_roster, registry_pin
from ludics.fleetworker.farside import HELPERS

SSH_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=15",
    "-o", "ServerAliveInterval=30",
    "-o", "ServerAliveCountMax=4",
]  # fmt: skip

# ssh's own transport failure; a local child cannot produce it, so it always means the box never
# answered and the caller may retry rather than conclude anything.
UNREACHABLE = 255


@dataclass(frozen=True)
class Done:
    """A finished far-side run: its status, and its stdout when it was captured (else empty).
    ``refused`` is ssh's own line when ssh refused the box before connecting (``ssh_refusal``); the
    run is then still ``unreachable``, the fail-safe reading every caller already handles."""

    rc: int
    out: str
    refused: str = field(default="", kw_only=True)  # keyword-only: subclasses add positional fields

    @property
    def unreachable(self) -> bool:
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
# has changed when it ends the verb. A verb with a stricter rule of its own (``preflight <box>``: a
# roster box only) keeps it; the multi-box verbs (``refresh``, ``ls``) check every word first.
#
# And ssh's own refusals (``ssh_refusal``), a CLOSED list: a word that passes may still be a name
# ssh refuses before it connects. Recognised, and only when ssh exits 255 with it as the LAST line of
# its stderr: `hostname contains invalid characters`, and `ssh: Could not resolve hostname <h>: <why>`
# for any <why> but a resolver's temporary failure. Everything else (any other line, a temporary
# resolver failure, which waiting may lift) stays UNREACHABLE, the old fail-safe reading. A
# recognised refusal does not end the verb: an ssh run can come in the middle of an operation that
# has already changed fleet state (a reservation published, a message delivered), whose own
# fail-safe handling of a 255 must still run. So the run stays ``unreachable`` (exit 4 where the
# caller says so), carries ssh's line as ``Done.refused``, and the transport says what it was on
# stderr, under the caller's own line: `SSH REFUSED <box> before connecting: ...`. A read-only verb
# that has nothing to keep reports it as its own refusal instead (``refresh``: REFRESH REFUSED,
# ``stream``, ``ls``, ``board takeover``'s sections). Not told apart: a far side that itself ends 255
# right after printing such a line (a nested ssh of its own) reads as a refusal too.
SSH_REFUSAL = re.compile(
    r"hostname contains invalid characters"
    r"|ssh: Could not resolve hostname [^:]*: (?!temporary failure in name resolution).*",
    re.IGNORECASE,
)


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
        return ""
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


def ssh_refusal(stderr: str) -> str:
    """ssh's own refusal before connecting, read off the last line of its stderr, or empty."""
    lines = [line.strip("\r \t") for line in stderr.splitlines() if line.strip()]
    return lines[-1] if lines and SSH_REFUSAL.fullmatch(lines[-1]) else ""


def ssh_done(box: str, rc: int, out: str, stderr: str) -> Done:
    """A finished ssh run for ``box`` as a Done: when ssh refused before connecting (exit 255 and one
    of SSH_REFUSAL's lines last on its stderr), ``refused`` is that line and the transport's own
    `SSH REFUSED` line goes to stderr."""
    why = ssh_refusal(stderr) if rc == UNREACHABLE else ""
    if why:
        err(f"SSH REFUSED {shlex.quote(box)} before connecting: {why}; the box was not reached, and this is"
            " no sign that it is asleep or off the network")
    return Done(rc, out, refused=why)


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
# FLEET_RUNNER_GRACE (THE GRACES, graces.py, ludics#827) travels as the coordinator's raw value, empty
# when unset (the far side's default then, which is the coordinator's too): a leg's far wrappers must
# take their graces from the input the leg sized its far stop's bound and its own wait by, not from
# the box's.
FORWARDED = (
    "FLEET_BOXES",
    "FLEET_HOSTNAME_MAP",
    "FLEET_ANCHOR",
    "FLEET_ANCHOR_STATE",
    "FLEET_LAB_HOST",
    "FLEET_BOX_CORRECTNESS_SLOTS",
    "FLEET_BOX_GPU_TOKENS",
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
        "FLEET_SKILLS_REPO": cfg.skills_repo,
        "FLEET_RUNNER_GRACE": cfg.env.get("FLEET_RUNNER_GRACE", ""),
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


# THE CARRIED BG-RUN.SH. A far side that reads a bg-run directory runs the coordinator's own
# bg-run.sh -- the one beside this fleet-worker.sh -- never the far box's skills checkout's copy, so
# every run's `wait` line is printed by the version whose grammar ludics.bgrun reads, however far
# that box's checkout lags or leads (ludics#826's one parser). The source travels inside the far-side
# script, the far shell's stdin, as a here-document: a script opens it with ``<<'BG_RUN_TAG'``
# (quoted, so nothing in it is expanded) and ``carried_bg_run`` is its body and closing line. Its
# readers: ``conclude --from-bg-run`` and ``tip-run --wait`` (each `bash -s` of it once) and
# ``board takeover`` (it writes it to a scratch file, once, for its loop over the runs).
BG_RUN_TAG = "FLEET_BG_RUN_SH"


def bg_run_path(cfg: Config) -> str:
    """The coordinator's bg-run.sh: the one beside this fleet-worker.sh."""
    return os.path.join(cfg.here, "bg-run.sh")


def carried_bg_run(path: str) -> str:
    """bg-run.sh at ``path`` (``bg_run_path``'s, but for a suite) as a here-document's body and
    closing ``BG_RUN_TAG`` line. Raises OSError when it cannot be read; each caller says so in its
    own words."""
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        source = f.read()
    return source + ("" if source.endswith("\n") else "\n") + BG_RUN_TAG + "\n"


def run(
    argv: Sequence[str],
    *,
    stdin: bytes | None = None,
    capture: bool = False,
    stdout_to_stderr: bool = False,
    stderr_null: bool = False,
    env: Mapping[str, str] | None = None,
) -> Done:
    """Start ``argv``; stderr is the caller's (or the null device: ``2>/dev/null``). stdin is
    ``stdin`` when given (else inherited), stdout captured, sent to our stderr (the shell's ``>&2``),
    or the caller's. A program that cannot be started completes 127, as the shell's would."""
    sys.stdout.flush()
    sys.stderr.flush()
    out = subprocess.PIPE if capture else (sys.stderr.fileno() if stdout_to_stderr else None)
    try:
        proc = subprocess.run(
            list(argv),
            input=stdin,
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


# How much of ssh's stderr ``run_ssh`` keeps for ``ssh_refusal``: ssh's own refusal is its last line.
_STDERR_TAIL = 4096
# How long the tee keeps reading after ssh has exited: a process ssh left behind may hold the pipe.
_STDERR_GRACE = 2.0


class _StderrTee:
    """ssh's stderr on its way to ours. One thread READS the pipe and keeps its tail; another WRITES
    to our stderr, so a reader of ours that has paused cannot hold back what ssh wrote before it
    exited, and the tail is whole when the run is classified. ``finish`` (after ssh has exited)
    lets the reader run to the pipe's end or for _STDERR_GRACE more, then closes it, and waits for
    every byte read to be written, in order."""

    def __init__(self, name: str) -> None:
        self.read_fd, self.write_fd = os.pipe()
        self._tail = bytearray()
        self._chunks: "queue.SimpleQueue[bytes | None]" = queue.SimpleQueue()
        self._exited: float | None = None
        self._reader = threading.Thread(target=self._read, name=f"{name}-read", daemon=True)
        self._writer = threading.Thread(target=self._write, name=f"{name}-write", daemon=True)

    def start(self) -> None:
        """After the child holds ``write_fd``: close ours, and start both threads."""
        os.close(self.write_fd)
        self._reader.start()
        self._writer.start()

    def abandon(self) -> None:
        """No child was started: close both ends."""
        os.close(self.read_fd)
        os.close(self.write_fd)

    def _read(self) -> None:
        try:
            while True:
                exited = self._exited
                if exited is not None and time.monotonic() >= exited + _STDERR_GRACE:
                    return
                if not select.select([self.read_fd], [], [], 0.1)[0]:
                    continue
                chunk = os.read(self.read_fd, 65536)
                if not chunk:
                    return
                del self._tail[: max(0, len(self._tail) + len(chunk) - _STDERR_TAIL)]
                self._tail.extend(chunk[-_STDERR_TAIL:])
                self._chunks.put(chunk)
        finally:
            os.close(self.read_fd)
            self._chunks.put(None)

    def _write(self) -> None:
        passing = True  # a closed stderr of ours stops the copy, never the reading
        while (chunk := self._chunks.get()) is not None:
            view = memoryview(chunk)
            while passing and view:
                try:
                    view = view[os.write(2, view) :]
                except OSError:
                    passing = False

    def finish(self) -> str:
        """The child has exited: everything it wrote, read and passed on; its tail as text."""
        self._exited = time.monotonic()
        self._reader.join()
        self._writer.join()
        return bytes(self._tail).decode("utf-8", "replace")


def run_ssh(box: str, argv: Sequence[str], *, stdin: bytes, capture: bool = False, stdout_to_stderr: bool = False) -> Done:
    """``run`` for an ssh ``argv`` to ``box``: its stderr still reaches ours as it comes (_StderrTee),
    and an exit 255 that ssh's own refusal ended carries it as ``Done.refused`` (``ssh_done``)."""
    sys.stdout.flush()
    sys.stderr.flush()
    out = subprocess.PIPE if capture else (sys.stderr.fileno() if stdout_to_stderr else None)
    tee = _StderrTee(f"ssh-stderr-{box}")
    try:
        proc = subprocess.Popen(list(argv), stdin=subprocess.PIPE, stdout=out, stderr=tee.write_fd)
    except OSError as exc:
        tee.abandon()
        sys.stderr.write(f"{argv[0]}: {exc.strerror}\n")
        return Done(127, "")
    tee.start()
    try:
        stdout, _ = proc.communicate(stdin)
    except BaseException:
        proc.kill()
        proc.wait()
        tee.finish()
        raise
    tail = tee.finish()
    return ssh_done(box, proc.returncode, stdout.decode("utf-8", "surrogateescape") if capture else "", tail)


def run_on(
    cfg: Config, box: str, script: str, args: Sequence[str], *, capture: bool = False, stdout_to_stderr: bool = False
) -> Done:
    """Run ``script`` (on stdin) on the box, ``args`` as its $1..: a local ``bash -s`` here, ``bash -s``
    over ssh for any other box, its arguments quoted for the remote login shell (bash on every box).
    A box word the transport will not reach raises BoxRefused (exit 2) before anything starts."""
    argv = far_argv(cfg, box, args)
    data = script.encode("utf-8", "surrogateescape")
    if is_local(cfg, box):
        return run(argv, stdin=data, capture=capture, stdout_to_stderr=stdout_to_stderr)
    return run_ssh(box, argv, stdin=data, capture=capture, stdout_to_stderr=stdout_to_stderr)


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


def put_file(cfg: Config, box: str, src: str, dst: str) -> Done:
    """Copy a local file to a path on the box, its parent created (fleet-worker.sh's ``put_file``).
    The destination travels as ONE quoted word ($HOME kept expandable, the rest quoted), never
    interpolated into the command text where a quote or $() in a configured path would run."""
    if not is_local(cfg, box):
        check_box(cfg, box)  # before the source is opened: a refused box never reads it
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError as exc:
        sys.stderr.write(f"{src}: {exc.strerror}\n")
        return Done(1, "")
    if is_local(cfg, box):
        return run([_bash(), "-c", _PUT, "--", cfg.path(dst)], stdin=data)
    if dst.startswith("$HOME/"):
        word = '"$HOME"/' + shlex.quote(dst[len("$HOME/") :])
    else:
        word = shlex.quote(dst)
    return run_ssh(box, [_ssh(), *SSH_OPTS, box, f"bash -c '{_PUT}' -- {word}"], stdin=data)


def err(text: str) -> None:
    """A line on stderr as the shell's ``echo ... >&2`` wrote it: no prefix, after any stdout."""
    sys.stdout.flush()
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def substitution(text: str) -> str:
    """What the shell's ``$(...)`` keeps of a command's output: every trailing newline dropped."""
    return text.rstrip("\n")


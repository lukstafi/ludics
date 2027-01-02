"""What ssh itself says, kept apart from what the far side says (ludics#1528): telling a name ssh
REFUSED before connecting from a box that DID NOT ANSWER, and saying why ssh failed.

ssh exits 255 for both. Its own message tells them apart, but on stderr that message is mixed with the
far side's, and reading it from a relay makes a verdict depend on when a line was read (both tries of
PR #1586). So ssh is started with ``-E<file>``: the client writes its messages to a scratch file, the
far side's stderr still goes straight to ours, and the file is read once ssh has exited, when it is
whole. A process that outlives ssh holding our stderr delays nothing.

THE REASON of every failure is said here and nowhere else (``_say``): one line on stderr, ssh's last
message in its own words, before the caller's verdict. No caller carries it, so none can lose it; and it
claims what ssh claims, where a 255 alone never shows whether the far side acted. The command waits at
most SAY_WAIT for the write, so a stderr nobody reads costs the line and that second, never the verdict
or the status. ssh's other messages (a warning on a connection that worked) are not shown.

ssh's last message is the last line of the file that is not blank. No line is left out for its text,
which may be a reason's own (``debug@box: Permission denied (publickey).``): LEVEL sets what ssh writes
there instead, so a user's LogLevel has no effect on a run that keeps a log.

THE RECOGNISED FORM (closed). ``unresolved`` is ssh's own sentence only when ssh exited 255 and
THE REASON is ``ssh: Could not resolve hostname <h>: <why>``, ``<why>`` whole one of
PERMANENT, a resolver's answers that asking again does not change. Everything else is a box that did not
answer: "Temporary failure in name resolution", a timeout, a refused or dropped connection, a jump
host's own refusal (its process's stderr, not this log), a wording not listed, no log at all. The other
refusal before connecting, "hostname contains invalid characters", depends on the word alone, so
``transport.box_refusal`` refuses that word before ssh is started.

What it claims: THIS ssh process never connected, so it sent nothing. It says nothing of an earlier
connection to the box, and not that the box is up. A caller therefore keeps exit 4 and whatever it does
about an unknown outcome (``Done.unreachable`` holds for both), and changes the word, UNRESOLVED for
UNREACHABLE, and the advice: waking a box, or asking it again, mends no name.

THE FAILED LOOKUP (``Done.lookup_failed``), what a slot's admission asks again on (slot.py's THE LOOKUP
RETRY): ssh exited 255 and THE REASON is ``ssh: Could not resolve hostname <h>: <why>``, whatever
``<why>`` is. So it holds for every ``unresolved``, and for "Temporary failure in name resolution" too: a
resolver out of reach for a moment may answer with either, and on macOS with the words of an unknown name.
It changes no caller's word; ``unresolved`` alone does.

THE CREDENTIAL REFUSALS (closed): CREDENTIAL_REFUSALS, for the two probes that ask only whether a box lets
us in, ``execution assign``'s and the preflight's of its siblings (ludics#2180). Read off ssh's last
message alone, whole: the server took no key, or its host key is not the one known. Everything else is
no credential's fault, ``ssh: connect to host ... port 22: Permission denied`` from a local firewall
included; an earlier ``Load key ...: Permission denied`` is not read, and neither is a jump host's
refusal, which "Connection closed by UNKNOWN port 65535" follows.

PAST THE NAME (``Done.past_name``), what ``workers.attach`` retries a refusal on, is the log's own word
that this ssh had an address: a line of _PAST_NAME. No such line is no evidence, not a failed lookup.

THE SCRATCH FILE: a regular file ``mkstemp`` makes in the temporary directory, removed when ssh has
ended, or on any way out of the ``with`` that unwinds. A process that a signal ends may leave it, as it
may the package's other scratch files. Where none can be made (and on native Windows, whose ssh may not
take the path) ssh runs without one: its messages reach our stderr as they come and nothing is
classified.

A module of its own, importing nothing of the package, because a process that lives long (``wave drive``,
a waiting slot) loads some modules late, from a newer checkout than its ``transport`` came from: they
must find here every name they need, and read a ``Done`` that lacks a field as unclassified.
"""

import contextlib
import os
import re
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from types import TracebackType
from typing import Self, TypedDict

SSH_FAILED = 255  # ssh's own failure, whatever its cause
TAIL = 65536  # the bytes of a log that are read for its verdict
LEVEL = "LogLevel=INFO"  # ssh's default: neither a user's DEBUG after THE REASON, nor a QUIET without it
SAID_MAX = 512  # bytes of THE REASON's line, a write no pipe splits (POSIX's least PIPE_BUF)
SAY_WAIT = 1.0  # seconds

PERMANENT = (
    "Name or service not known",  # glibc, Cygwin
    "No address associated with hostname",  # glibc
    "nodename nor servname provided, or not known",  # macOS, BSD
    "no address associated with name",  # BSD
    "Name does not resolve",  # musl
    "Name has no usable address",  # musl
)
_REFUSAL = re.compile(r"ssh: (?P<said>Could not resolve hostname .*: (?:" + "|".join(map(re.escape, PERMANENT)) + "))")
_LOOKUP_FAILED = re.compile(r"ssh: Could not resolve hostname .*: .+")

# Shell-pattern spelling, `*` its one special character, since the preflight's far side matches these too
# (farside.SSH_REFUSED). The identity and the method list are opaque: a login name may hold a space, and
# the list may be empty.
CREDENTIAL_REFUSALS = ("*: Permission denied (*).", "Host key verification failed.")
_CREDENTIAL = re.compile("|".join(".*".join(map(re.escape, form.split("*"))) for form in CREDENTIAL_REFUSALS))

ADVICE = "check the name, its ssh config entry and this host's name resolution"

# After the address is known: a connection that failed or was lost. A jump host's failure reads
# "Connection closed by UNKNOWN port 65535", which says nothing of this name.
_PAST_NAME = re.compile(r"ssh: connect to host .* port [0-9]+: .+|Connection (?:closed|reset) by (?!UNKNOWN ).+"
                        r"|Connection to .+ closed.*|Timeout, server .+|client_loop: .+")


class Said(TypedDict):
    """ssh's log as ``Done``'s fields."""

    unresolved: str
    past_name: bool
    lookup_failed: bool


def _lines(log: str) -> list[str]:
    return [line.rstrip("\r") for line in log.split("\n") if line.strip()]


def said_of(rc: int, log: str) -> Said:
    """What the log of an ssh that exited ``rc`` says: only a 255 is ssh's own failure."""
    lines = _lines(log) if rc == SSH_FAILED else []
    found = _REFUSAL.fullmatch(lines[-1]) if lines else None
    return Said(unresolved=found["said"] if found else "", past_name=any(map(_PAST_NAME.fullmatch, lines)),
                lookup_failed=bool(lines and _LOOKUP_FAILED.fullmatch(lines[-1])))


def credential_refusal(last: str) -> bool:
    """Whether ``last``, ssh's last message, is one of THE CREDENTIAL REFUSALS."""
    return _CREDENTIAL.fullmatch(last) is not None


def _say(reason: str) -> None:
    """THE REASON on stderr. A raw write from a thread that is not waited for past SAY_WAIT: a blocked
    one holds no lock of ``sys.stderr``'s, which the caller's next line and the exit would wait for."""
    line = reason.encode("utf-8", "replace")[: SAID_MAX - 1] + b"\n"

    def write() -> None:
        with contextlib.suppress(OSError):
            os.write(2, line)

    if sys.__stderr__ is not None:  # started with none: descriptor 2 may be another file's by now
        said = threading.Thread(target=write, daemon=True)
        with contextlib.suppress(RuntimeError):  # no thread to be had
            said.start()
            said.join(SAY_WAIT)


class SshLog:
    """One start of ssh with its log: start ``argv``, then ``ended(rc)`` with its status. ``close``, or
    leaving a ``with``, removes a log ``ended`` did not see (a start that failed, a stop).
    Only a command that is ssh keeps a log: ``transport.far_argv`` gives this box a local ``bash -s``.
    ``quiet``: THE REASON is not said, for a caller that takes ssh's stderr and shows none of it."""

    def __init__(self, argv: Sequence[str], *, quiet: bool = False) -> None:
        self.argv, self.quiet = list(argv), quiet
        self.path = ""
        if not is_ssh(self.argv):
            return
        with contextlib.suppress(OSError):
            fd, self.path = tempfile.mkstemp(prefix="fleet-ssh-")
            os.close(fd)
            # -E is one word: a wrapper or a test's ssh that skips option words needs to know nothing of it.
            self.argv[1:1] = [f"-E{self.path}", "-o", LEVEL]

    def ended(self, rc: int) -> Said:
        """ssh exited ``rc``: what its log says of that; the log is removed and THE REASON said."""
        text = b""
        if self.path and rc == SSH_FAILED:
            with contextlib.suppress(OSError), open(self.path, "rb") as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - TAIL))
                text = f.read()
        self.close()
        log = text.decode("utf-8", "replace")
        if (lines := _lines(log)) and not self.quiet:
            _say(lines[-1])
        return said_of(rc, log)

    def close(self) -> None:
        if self.path:
            with contextlib.suppress(OSError):
                os.unlink(self.path)
            self.path = ""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, why: BaseException | None, trace: TracebackType | None) -> None:
        self.close()


def is_ssh(argv: Sequence[str]) -> bool:
    return os.path.basename(argv[0]) == "ssh" and os.name != "nt"


# THE SSH THAT MAY OUTLIVE ITS STARTER (leg.py's THE STOP). This program runs it, in the session it is
# started in, and is the one speaker of its verdict, on the output it was given: the starter may be gone
# by then. It reads the end of ssh's log, removes the log, says the line and exits 0. Any other status
# is a program that ended before it had done that. The words of its lines and this module's pattern are
# arguments: nothing is loaded from a checkout that may have moved.
_ALONE = r"""
import contextlib, os, re, subprocess, sys, tempfile
tail, level, pattern, refused, failed, other = sys.argv[1:7]
command, log, path, status = sys.argv[7:], -1, "", 1
def remove():
    with contextlib.suppress(OSError):
        os.unlink(path)
try:
    with contextlib.suppress(OSError):
        log, path = tempfile.mkstemp(prefix="fleet-ssh-")
        command[1:1] = ["-E" + path, "-o", level]
    lines = []
    try:
        rc = subprocess.run(command, check=False).returncode
        if log >= 0:
            text = os.pread(log, int(tail), max(0, os.fstat(log).st_size - int(tail)))
            lines = [line.rstrip("\r") for line in text.decode("utf-8", "replace").split("\n") if line.strip()]
    except OSError as exc:
        rc, lines = 255, [f"{command[0]}: {exc.strerror}"]
    remove()
    found = re.fullmatch(pattern, lines[-1]) if lines else None
    if rc == 255:
        said = f" (ssh: {lines[-1].removeprefix('ssh: ')})" if lines else ""
        print(refused.replace("\1", found["said"]) if found else failed + said, flush=True)
    elif rc:
        print(other.replace("\1", str(rc)), flush=True)
    status = 0
finally:
    remove()
    os._exit(status)
"""


def alone(argv: Sequence[str], line: Callable[[str, str], str]) -> list[str]:
    """The command that runs ``argv`` and says ``line(status, refusal)`` itself, for a start in a session
    of its own: it exits 0 having said what there was to say. An ``argv`` that is no ssh is returned as
    it is, its status its starter's to tell."""
    if not is_ssh(argv):
        return list(argv)
    failed = str(SSH_FAILED)
    return [sys.executable, "-I", "-c", _ALONE, str(TAIL), LEVEL, _REFUSAL.pattern,
            line(failed, "\1"), line(failed, ""), line("\1", ""), *argv]


# --- what a caller says of a far side that ssh did not reach (a ``Done`` with ``unreachable``) -------


def unresolved(done: object) -> str:
    """The refusal a ``Done`` carries; empty for none, and for an older ``Done`` (the header)."""
    return getattr(done, "unresolved", "")


def refusal_note(done: object) -> str:
    """`` (ssh: <the refusal>; <advice>)``, to end a caller's line with; empty when ssh refused nothing."""
    said = unresolved(done)
    return f" (ssh: {said}; {ADVICE})" if said else ""


def not_reached(done: object, label: str, what: str, tail: str = "") -> str:
    """``<label> UNREACHABLE <what><tail>``, or ``<label> UNRESOLVED ...`` with ssh's reason."""
    return f"{label} {'UNRESOLVED' if unresolved(done) else 'UNREACHABLE'} {what}{tail}{refusal_note(done)}"


def no_answer(done: object, box: str, tail: str = "") -> str:
    """``<box> did not answer<tail>``, or that its name was refused, for a sentence of the caller's."""
    if unresolved(done):
        return f"{box} was not reached, its name does not resolve{tail}{refusal_note(done)}"
    return f"{box} did not answer{tail}"

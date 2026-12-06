"""Starting external programs: the one place in the package that does.

Every external tool -- ``gh``, ``git`` -- is run as a BINARY resolved on PATH, never replaced by an
HTTP client or a library, so the fixtures that drive the shell scripts drive the Python too: a
fake ``gh`` first on PATH answers both.

The shell bridge. The pr-review suites do not put a fake ``gh`` on PATH: they SOURCE the script
and define ``gh`` as a shell FUNCTION, whose answers read the suite's own variables. A Python
process cannot call a function of the shell that started it, so the shell's forwarder (``py_forward``
in pr-review.sh) hands it the next best thing when, and only when, one of the commands it would
run is a shell function there:

  LUDICS_BRIDGE_FUNCS  the names that are functions in the forwarding shell (``gh git``);
  LUDICS_BRIDGE_STATE  a file holding that shell's functions and variables (``declare -f``,
                       ``declare -p``) and its ``-u``/``pipefail`` options;
  LUDICS_BRIDGE_SHELL  that shell's own bash (``$BASH``), so the file is read by the bash that
                       wrote it -- bash 3.2's output in bash 3.2.

A bridged call runs ``<bash> -c '. <state>; <name> "$@"'``: a fresh shell holding the same
definitions and values the forwarder's shell had, which is what the shell implementation's
``$(gh ...)`` saw -- it, too, ran every gh call in a subshell, so a fixture already keeps
anything that must outlive one call in a FILE. With none of the three set, which is every
production run, a tool is the binary on PATH and nothing else.
"""

import os
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import IO

# Every word double-quoted for an MSYS program (its docstring); a module of its own, since
# issue-wave/scripts/cache-misses.py loads it under any python3 (ludics#1550).
from ludics.winargs import windows_command_line as windows_command_line

BRIDGE_FUNCS = "LUDICS_BRIDGE_FUNCS"
BRIDGE_STATE = "LUDICS_BRIDGE_STATE"
BRIDGE_SHELL = "LUDICS_BRIDGE_SHELL"
# scripts/py's note, under Git Bash only, of this interpreter's pid as Git Bash numbers it.
SHELL_PID = "LUDICS_SHELL_PID"
_shell_pid: int | None = None


@dataclass(frozen=True)
class Completed:
    """A finished process: its status and both streams, decoded as UTF-8 with surrogateescape so
    any bytes round-trip back out unchanged."""

    rc: int
    stdout: str
    stderr: str


def take_shell_pid(env: MutableMapping[str, str]) -> None:
    """Take scripts/py's ``LUDICS_SHELL_PID`` out of ``env``, keeping it for ``own_pid``: the note
    names this interpreter, and a program it runs is another process."""
    global _shell_pid
    text = env.pop(SHELL_PID, None)
    if text is not None and text.isascii() and text.isdigit():
        _shell_pid = int(text)


def own_pid() -> int:
    """This process's pid in the namespace the shell's ``kill -0`` reads, which is the one a lock
    shared with the shell implementation names: ``os.getpid()``, except under Git Bash, where a
    native interpreter's own pid is a WINDOWS pid and the shell's are MSYS pids, two numberings
    that overlap (MSYS pid 2380 and an unrelated svchost.exe of Windows pid 2380). There it is the
    MSYS pid scripts/py noted (``take_shell_pid``)."""
    return os.getpid() if _shell_pid is None else _shell_pid


def decode(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def bridge_argv(name: str, args: Sequence[str], env: Mapping[str, str]) -> list[str] | None:
    """The argv that runs ``name`` through the shell bridge, or None when it is not bridged."""
    funcs = env.get(BRIDGE_FUNCS, "").split()
    state = env.get(BRIDGE_STATE, "")
    shell = env.get(BRIDGE_SHELL, "")
    if name not in funcs or not state or not shell:
        return None
    # The state's own errors (a readonly variable it cannot reassign) are the bridge's, not the
    # tool's: they must not reach the stderr the caller classifies.
    script = '. "$1" 2>/dev/null; shift; ' + name + ' "$@"'
    return [shell, "-c", script, name, state, *args]


_WINDOWS_EXECUTABLE_SUFFIXES = (".exe", ".com", ".bat", ".cmd")


def is_script(path: str) -> bool:
    """A file Windows cannot start by itself: no executable suffix, and a ``#!`` line."""
    if path.lower().endswith(_WINDOWS_EXECUTABLE_SUFFIXES):
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return False


def windows_lookup(name: str, env: Mapping[str, str] | None = None) -> str | None:
    """PATH as Git Bash searches it: in each directory, the bare name (a ``#!`` script such as a
    suite's fake ``gh`` or ``git``) and then the name with each executable suffix, first match
    winning. ``shutil.which`` tries the suffixes only, so it passes over a fake ``gh`` to the real
    ``gh.exe`` further along PATH."""
    environ = os.environ if env is None else env
    suffixes = [s for s in environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if s]
    if os.path.dirname(name):
        # A path, not a name (the bridge's own bash, ``$BASH`` made native): the shell searches no
        # PATH for it, and the file it names is the command whatever its suffix.
        for candidate in [name, *(name + suffix.lower() for suffix in suffixes)]:
            if os.path.isfile(candidate):
                return candidate
        return None
    for directory in environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        for candidate in [name, *(name + suffix.lower() for suffix in suffixes)]:
            path = os.path.join(directory, candidate)
            if os.path.isfile(path) and (candidate != name or is_script(path)):
                return path
    return None


def command_argv(name: str, env: Mapping[str, str] | None = None) -> list[str] | None:
    """The argv prefix that runs ``name`` as the shell found it on PATH.

    Under Git Bash the shell ran a ``#!`` script on PATH -- a suite's fake ``gh`` or ``git``, a
    wrapper a box installs -- through its own exec, which reads the line; Windows cannot start such
    a file, so a native interpreter hands it to the bash on PATH, which is Git Bash's own.
    Elsewhere the file is started directly, as the shell started it."""
    environ = os.environ if env is None else env
    if os.name != "nt":
        exe = shutil.which(name, path=environ.get("PATH"))
        return None if exe is None else [exe]
    exe = windows_lookup(name, environ)
    if exe is None:
        return None
    if is_script(exe):
        shell = shutil.which("bash", path=environ.get("PATH"))
        if shell is not None:
            return [shell, exe]
    return [exe]


def run_tool(
    name: str,
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    stdin: int | bytes | None = None,
    timeout: float | None = None,
) -> Completed:
    """Run the tool ``name`` with ``args``, capturing both streams. stdin is inherited unless
    ``stdin`` names another: a file descriptor or ``subprocess.DEVNULL`` (the shell's
    ``</dev/null``), or bytes to feed it (a shell ``printf '%s' "$x" | tool``).

    With ``timeout`` (seconds), a tool still running then is killed with its descendants -- on
    POSIX its whole process group, started for it; under Windows ``taskkill /T``, the process tree
    -- and completes 124, timeout(1)'s status, with ``<name>: no answer in <timeout>s`` closing its
    stderr. What it wrote is read for five seconds more at most: a descendant that escaped the kill
    and still holds the pipes forfeits its output rather than the bound.

    A tool that is not on PATH completes with 127 and the shell's message, as ``gh`` would have
    in the shell implementation, so callers classify it the same way.
    """
    environ = dict(os.environ if env is None else env)
    argv = bridge_argv(name, args, environ)
    if argv is None:
        prefix = command_argv(name, environ)
        if prefix is None:
            return Completed(127, "", f"{name}: command not found\n")
        argv = [*prefix, *args]
    # Under Windows the bridge's bash, and a #! tool handed to it, are MSYS programs: each word
    # must reach them quoted (``windows_command_line``).
    spawn: list[str] | str = windows_command_line(argv) if os.name == "nt" else argv
    if timeout is not None:
        return _bounded(name, spawn, environ, cwd, stdin, timeout)
    if isinstance(stdin, bytes):
        proc = subprocess.run(
            spawn, input=stdin, capture_output=True, env=environ, cwd=cwd, check=False
        )
    else:
        proc = subprocess.run(
            spawn, stdin=stdin, capture_output=True, env=environ, cwd=cwd, check=False
        )
    return Completed(proc.returncode, decode(proc.stdout), decode(proc.stderr))


def _bounded(
    name: str, spawn: list[str] | str, environ: Mapping[str, str], cwd: str | None, stdin: int | bytes | None, timeout: float
) -> Completed:
    """``run_tool`` under a wall-clock bound (its docstring)."""
    if os.name == "nt":
        return _bounded_windows(name, spawn, environ, cwd, stdin, timeout)
    with subprocess.Popen(
        spawn,
        stdin=subprocess.PIPE if isinstance(stdin, bytes) else stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environ,
        cwd=cwd,
        start_new_session=True,
    ) as child:
        try:
            out, err = child.communicate(stdin if isinstance(stdin, bytes) else None, timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                out, err = child.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            return Completed(124, decode(out), decode(err) + f"{name}: no answer in {timeout:g}s\n")
        return Completed(child.returncode, decode(out), decode(err))


def _bounded_windows(
    name: str, spawn: list[str] | str, environ: Mapping[str, str], cwd: str | None, stdin: int | bytes | None, timeout: float
) -> Completed:
    """``_bounded`` under Windows, where the tool writes to temporary FILES, not pipes. Past the
    bound the tree goes by ``taskkill /T``, and the files hold what was written by then. Pipes
    would need ``communicate``'s reader threads, which read on until the last writer exits and
    hold each pipe's lock meanwhile, so even closing them waits for a descendant the kill did not
    reach (an MSYS background job, in ludics#1550's Git Bash leg).

    Such a descendant may still be writing, through a handle it inherited from this process's
    own, and an inherited handle SHARES the file position: a seek and read through this
    process's handle would move the position its writes land at, and they could overwrite the
    start of the capture. So this process never reads through that handle. It takes each file's
    size once the direct child is done or killed, closes its handle, and reads that many bytes
    through a handle of its own, opened again by path. Nothing written later is read. A file is
    removed afterwards; one a surviving descendant still holds open cannot be, and stays in the
    temporary directory."""
    captures: list[tuple[int, str]] = []
    feed: IO[bytes] | None = None
    try:
        for _ in range(2):
            captures.append(tempfile.mkstemp(prefix="ludics-run-"))
        given: IO[bytes] | int | None
        if isinstance(stdin, bytes):
            feed = tempfile.TemporaryFile()
            feed.write(stdin)
            feed.seek(0)
            given = feed
        else:
            given = stdin
        child = subprocess.Popen(spawn, stdin=given, stdout=captures[0][0], stderr=captures[1][0], env=environ, cwd=cwd)
        try:
            rc: int | None = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(child.pid)],
                stdin=subprocess.DEVNULL, capture_output=True, check=False,
            )
            child.kill()
            child.wait()
            rc = None
        sizes = [os.fstat(fd).st_size for fd, _ in captures]
        taken: list[bytes] = []
        for (fd, path), size in zip(captures, sizes):
            os.close(fd)
            with open(path, "rb") as own:
                taken.append(own.read(size))
        captures = [(-1, path) for _, path in captures]
    finally:
        if feed is not None:
            feed.close()
        for fd, path in captures:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(path)
            except OSError:
                pass
    out, err = taken
    if rc is None:
        return Completed(124, decode(out), decode(err) + f"{name}: no answer in {timeout:g}s\n")
    return Completed(rc, decode(out), decode(err))


def substitution(text: str) -> str:
    """What the shell's ``$(...)`` keeps of a command's output: every NUL byte dropped (bash drops
    them as it reads, with a warning on 5.x) and then every trailing newline."""
    return text.replace("\0", "").rstrip("\n")

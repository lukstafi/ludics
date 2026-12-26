"""The command line and the file selection of the text guards (ludics#1626): check-bidi-controls.sh,
check-mac-addresses.sh, check-mkdir-claims.sh and check-ps-pipes.sh are each ``run`` with their own usage text and judge.

THE COMMAND LINE (closed): ``[--root DIR]``, ``[--] FILE...`` or ``-h | --help`` alone. ``--root``
is given once, not empty, and never beside a file; every word after ``--`` is a file; any other
word that starts with ``-`` is refused. With neither a directory nor a file (a bare ``--``
included), this checkout is swept.

WHICH FILES A GUARD IS HANDED:
- A sweep takes what ``git ls-files`` lists at DIR, which must be the root of a git work tree,
  whatever repository the caller's GIT_* variables name. Each path is judged as it is on disk, once,
  when it is a regular file and every directory above it, up to the root, is a real one. A symlink
  or Windows junction (the file, or a directory on the way, wherever it leads, a loop included), a
  submodule, a FIFO, a socket, a device and a path absent from the disk are left out silently;
  untracked files are never listed. A sweep left with no file is refused, since a guard that read
  nothing is not clean.
- A named file is taken as given, tracked or not, and through symlinks; what it resolves to must be
  a regular file. It is shown relative to this checkout when it resolves to a path inside it.

Each guard's own rules (which of these files it reads, and what it finds in one) are its package's.
"""

import os
import shlex
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import assert_never

from ludics import cli, proc
from ludics.checkbidi.scanner import REFUSED, WARNED

type Target = tuple[str, str]  # the path to open, and the path to show


@dataclass(frozen=True)
class Help:
    pass


@dataclass(frozen=True)
class Sweep:
    root: str  # empty: this checkout


@dataclass(frozen=True)
class Files:
    paths: tuple[str, ...]


type Mode = Help | Sweep | Files


def parse(argv: list[str], usage: str) -> Mode:
    root = ""
    paths: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            paths.extend(argv[i + 1 :])
            break
        if arg in ("-h", "--help"):
            if len(argv) == 1:
                return Help()
            raise cli.Exit(2, usage, raw=True)
        if arg == "--root":
            if i + 1 >= len(argv) or not argv[i + 1]:
                raise cli.Exit(2, "--root needs a directory")
            if root:
                raise cli.Exit(2, "--root may be given only once")
            root = argv[i + 1]
            i += 2
            continue
        if arg.startswith("-"):
            raise cli.Exit(2, f"unknown option: {quote_path(arg)}")
        paths.append(arg)
        i += 1
    if root and paths:
        raise cli.Exit(2, "--root cannot be combined with explicit file paths")
    if paths:
        return Files(tuple(paths))
    return Sweep(root)


def run(argv: list[str], *, usage: str, here_env: str, judge: Callable[[list[Target]], int]) -> int:
    """A guard's whole command: ``judge`` gets the files ``argv`` selects and returns the exit status."""
    match parse(argv, usage):
        case Help():
            cli.say(usage)
            return 0
        case Sweep(given):
            return judge(tracked_regular(resolve_git_root(given or this_checkout(here_env))))
        case Files(paths):
            return judge(explicit(paths, this_checkout(here_env)))
        case _ as unreachable:
            assert_never(unreachable)


def this_checkout(here_env: str) -> str:
    """The checkout of the guard's script, whose directory the script exports as ``here_env``; run
    without the script, the checkout of this module."""
    here = os.environ.get(here_env, "")
    if here:
        return os.path.realpath(os.path.join(here, ".."))
    return os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))


# Not git's whole --local-env-vars list: a caller's -c settings (GIT_CONFIG_PARAMETERS,
# GIT_CONFIG_COUNT) redirect neither rev-parse --show-toplevel nor ls-files, core.worktree included,
# and may hold the safe.directory without which git refuses this checkout.
GIT_STRIP_ENV: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_SHALLOW_FILE",
)


def git_env() -> dict[str, str]:
    """Strip repo-local git env vars so ``git -C <root>`` always judges ``<root>``."""
    return {k: v for k, v in os.environ.items() if k not in GIT_STRIP_ENV}


def _git_said(done: proc.Completed) -> str:
    return spell_out(done.stderr.strip()) or f"git exited {done.rc}"


def resolve_git_root(given: str) -> str:
    if not os.path.isdir(given):
        raise cli.Exit(2, f"no such directory: {quote_path(given)}")
    real = os.path.realpath(given)
    done = proc.run_tool(
        "git", ["-C", real, "rev-parse", "--show-toplevel"], env=git_env(), stdin=subprocess.DEVNULL
    )
    if done.rc != 0:
        raise cli.Exit(2, f"not the root of a git work tree: {quote_path(given)} ({_git_said(done)})")
    toplevel = done.stdout.removesuffix("\n")  # git's one terminator: a directory's name may end in CR or LF
    if not toplevel or os.path.realpath(toplevel) != real:
        raise cli.Exit(2, f"not the root of a git work tree: {quote_path(given)}")
    return real


def tracked_regular(root: str) -> list[Target]:
    """The tracked files of ``root`` a sweep judges (this module's header has the rule)."""
    done = proc.run_tool("git", ["-C", root, "ls-files", "-z"], env=git_env(), stdin=subprocess.DEVNULL)
    if done.rc != 0:
        raise cli.Exit(2, f"git ls-files failed under {quote_path(root)}: {_git_said(done)}")
    # An unmerged path is listed once per stage.
    tracked = [rel for rel in dict.fromkeys(done.stdout.split("\0")) if rel]
    if not tracked:
        raise cli.Exit(2, f"no tracked files under {quote_path(root)}")
    real_dirs: dict[str, bool] = {}
    out: list[Target] = []
    for rel in tracked:
        full = _regular_path(root, rel, real_dirs)
        if full is not None:
            out.append((full, rel))
    if not out:
        raise cli.Exit(2, f"no regular tracked files under {quote_path(root)}")
    return out


def _regular_path(root: str, rel: str, real_dirs: dict[str, bool]) -> str | None:
    """Return disk path if every parent of ``rel`` under ``root`` is a real directory and the
    leaf is a regular file (never following symlinks); return None when absent or non-regular.

    Component by component, not ``realpath(full) == full``: Windows' realpath answers in the disk's
    own letter case, so a file git records in another case would be left out with no symlink there."""
    parts = rel.split("/")  # git's separator on every platform
    cur = root
    for part in parts[:-1]:
        cur = os.path.join(cur, part)
        ok = real_dirs.get(cur)
        if ok is None:
            # lstat calls a Windows junction a directory.
            ok = real_dirs[cur] = stat.S_ISDIR(_mode(cur, rel)) and not os.path.isjunction(cur)
        if not ok:
            return None
    full = os.path.join(cur, parts[-1])
    return full if stat.S_ISREG(_mode(full, rel)) else None


def _mode(path: str, rel: str) -> int:
    """``lstat``'s mode, 0 (no file type) when nothing is there."""
    try:
        return os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return 0
    except OSError as exc:
        raise cli.Exit(2, f"cannot stat {quote_path(rel)}: {exc.strerror or exc}") from None


def explicit(paths: tuple[str, ...], checkout: str) -> list[Target]:
    """The named files, each with the path to show: with ``/`` on every platform, as git spells it."""
    out: list[Target] = []
    for path in paths:
        try:
            st = os.stat(path)
        except FileNotFoundError:
            raise cli.Exit(2, f"no such file: {quote_path(path)}") from None
        except OSError as exc:
            raise cli.Exit(2, f"cannot stat {quote_path(path)}: {exc.strerror or exc}") from None
        if not stat.S_ISREG(st.st_mode):
            raise cli.Exit(2, f"not a regular file: {quote_path(path)}")
        real = os.path.realpath(path)
        display = os.path.relpath(real, checkout) if real.startswith(checkout + os.sep) else path
        out.append((path, display.replace(os.sep, "/")))
    return out


def read_bytes(disk_path: str, display: str) -> bytes:
    try:
        with open(disk_path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise cli.Exit(2, f"cannot read {quote_path(display)}: {exc.strerror or exc}") from None


def spell_out(text: str) -> str:
    """On one line, with no character check-bidi-controls.sh refuses or warns on."""
    return "".join(
        f"\\u{ord(ch):04x}" if (ord(ch) in REFUSED or ord(ch) in WARNED or ch in "\r\n") else ch
        for ch in text
    )


def quote_path(path: str) -> str:
    """``path``, or any other word of the caller's, as every refusal here shows it."""
    return shlex.quote(spell_out(path))

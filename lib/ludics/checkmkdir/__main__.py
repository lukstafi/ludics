"""``scripts/py -m ludics.checkmkdir [--root DIR | [--] file...]``: CLI for check-mkdir-claims.sh.

Which files are judged (the boundary of what is read inside one is scanner.py's docstring): in a
sweep, the regular tracked files of the work tree, as they are on disk, reached through no symlink;
explicit paths are judged as given. A file is SHELL when its name ends in ``.sh`` or its ``#!``
interpreter (the basename of the line's first word, or of the program ``env`` runs, its options,
assignments and ``-S`` string read as env reads them, ``\\_`` as a blank; env's other ``-S``
escapes are not read) is sh, bash,
dash, ksh or zsh; PYTHON when it ends in ``.py`` or that interpreter is python[N[.M]]; anything
else is not read. Test fixtures (scanner.is_fixture) are skipped in both modes.
"""

import codecs
import io
import os
import re
import shlex
import stat
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from typing import assert_never

from ludics import cli, proc
from ludics.checkbidi.__main__ import gh_escape_data, gh_escape_property, git_env, resolve_git_root
from ludics.checkmkdir.scanner import FileResult, Finding, is_fixture, scan_python, scan_shell

PROG = "check-mkdir-claims.sh"
HERE_ENV = "LUDICS_CHECK_MKDIR_HERE"
USAGE = (
    "Usage: check-mkdir-claims.sh [--root DIR]\n"
    "       check-mkdir-claims.sh [--] <file>...\n"
    "       check-mkdir-claims.sh -h | --help\n"
    "\n"
    "Refuse a shell mkdir without -p (in shell scripts and in Python's string literals) unless a\n"
    "'( set -C; : > FILE )' follows it or '# mkdir-not-a-claim: <reason>' marks it (ludics#973).\n"
    "Exit: 0 clean, 1 refused site or annotation, 2 usage/IO error."
)

SHELL_NAME = re.compile(r"(?:ba|da|k|z)?sh")
PYTHON_NAME = re.compile(r"python[0-9.]*")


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


@dataclass
class Tally:
    shell: int = 0
    python: int = 0
    fixtures: int = 0
    admitted: int = 0


def parse(argv: list[str]) -> Mode:
    root = ""
    paths: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            paths.extend(argv[i + 1 :])
            break
        if arg in ("-h", "--help"):
            if i == 0 and len(argv) == 1:
                return Help()
            raise cli.Exit(2, USAGE, raw=True)
        if arg == "--root":
            if i + 1 >= len(argv) or not argv[i + 1]:
                raise cli.Exit(2, "--root needs a directory")
            if root:
                raise cli.Exit(2, "--root may be given only once")
            root = argv[i + 1]
            i += 2
            continue
        if arg.startswith("-"):
            raise cli.Exit(2, f"unknown option: {shlex.quote(arg)}")
        paths.append(arg)
        i += 1
    if root and paths:
        raise cli.Exit(2, "--root cannot be combined with explicit file paths")
    if paths:
        return Files(tuple(paths))
    return Sweep(root)


def this_checkout() -> str:
    here = os.environ.get(HERE_ENV, "")
    if here:
        return os.path.realpath(os.path.join(here, ".."))
    return os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))


ENV_OPERAND_OPTIONS = frozenset(("-u", "-C", "-P", "--unset", "--chdir"))


def _env_program(words: list[str]) -> str:
    """The program ``env WORDS...`` runs: options (``-S``'s string split as env splits it, and an
    option's operand) and NAME=VALUE assignments skipped. Empty when it cannot be told."""
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if word in ("-S", "--split-string") or word.startswith(("-S", "--split-string=")):
            inline = word[2:] if word.startswith("-S") else word.partition("=")[2]
            # env's own separator escape, \_, is a blank outside quotes; its other escapes are not read.
            rest = " ".join(([inline] if inline else []) + words[i:]).replace("\\_", " ")
            try:
                return _env_program(shlex.split(rest))
            except ValueError:
                return ""
        if word in ENV_OPERAND_OPTIONS:
            i += 1
        elif word == "--":  # options end; assignments do not
            return next((w for w in words[i:] if "=" not in w), "")
        elif not word.startswith("-") and "=" not in word:
            return word
    return ""


def interpreter(data: bytes) -> str:
    """The basename of the ``#!`` line's interpreter, or of the program ``env`` runs; else empty."""
    if not data.startswith(b"#!"):
        return ""
    words = data[2:].split(b"\n", 1)[0].decode("utf-8", errors="replace").split()
    name = words[0].rsplit("/", 1)[-1] if words else ""
    if name == "env":
        name = _env_program(words[1:]).rsplit("/", 1)[-1]
    return name


def kind_of(path: str, data: bytes) -> str:
    """``shell``, ``python`` or empty (not read), by name and then by the ``#!`` interpreter."""
    if path.endswith(".sh"):
        return "shell"
    if path.endswith(".py"):
        return "python"
    name = interpreter(data)
    if SHELL_NAME.fullmatch(name):
        return "shell"
    if PYTHON_NAME.fullmatch(name):
        return "python"
    return ""


def source_encoding(data: bytes) -> str:
    """Python's own reading of a source file's encoding: a BOM or a coding cookie, else UTF-8."""
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    except SyntaxError:
        return "utf-8"
    try:
        codecs.lookup(encoding)
    except LookupError:
        return "utf-8"
    return encoding


def read_bytes(disk_path: str, display: str) -> bytes:
    try:
        with open(disk_path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise cli.Exit(2, f"cannot read {shlex.quote(display)}: {exc.strerror or exc}") from None


def judge(targets: list[tuple[str, str]]) -> tuple[list[Finding], Tally]:
    findings: list[Finding] = []
    tally = Tally()
    for disk_path, display in targets:
        if is_fixture(display):
            tally.fixtures += 1
            continue
        data = read_bytes(disk_path, display)
        kind = kind_of(display, data)
        if not kind:
            continue
        text = data.decode(source_encoding(data) if kind == "python" else "utf-8", errors="replace")
        result: FileResult
        if kind == "shell":
            tally.shell += 1
            result = scan_shell(display, text)
        else:
            tally.python += 1
            result = scan_python(display, text)
        findings.extend(result.findings)
        tally.admitted += result.admitted
    return findings, tally


def tracked_regular(root: str) -> list[tuple[str, str]]:
    """The tracked paths that are regular files on disk, reached through no symlink."""
    done = proc.run_tool("git", ["-C", root, "ls-files", "-z"], env=git_env(), stdin=subprocess.DEVNULL)
    if done.rc != 0:
        detail = done.stderr.strip() or f"git exited {done.rc}"
        raise cli.Exit(2, f"git ls-files failed under {shlex.quote(root)}: {detail}")
    out: list[tuple[str, str]] = []
    for rel in dict.fromkeys(done.stdout.split("\0")):
        if not rel:
            continue
        full = os.path.join(root, *rel.split("/"))  # git's separator is /, Windows Python's is not
        try:
            regular = stat.S_ISREG(os.lstat(full).st_mode) and os.path.realpath(full) == full
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            raise cli.Exit(2, f"cannot stat {shlex.quote(rel)}: {exc.strerror or exc}") from None
        if regular:
            out.append((full, rel))
    if not out:
        raise cli.Exit(2, f"no regular tracked files under {shlex.quote(root)}")
    return out


def explicit(paths: tuple[str, ...], checkout: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for path in paths:
        try:
            st = os.stat(path)
        except FileNotFoundError:
            raise cli.Exit(2, f"no such file: {shlex.quote(path)}") from None
        except OSError as exc:
            raise cli.Exit(2, f"cannot stat {shlex.quote(path)}: {exc.strerror or exc}") from None
        if not stat.S_ISREG(st.st_mode):
            raise cli.Exit(2, f"not a regular file: {shlex.quote(path)}")
        real = os.path.realpath(path)
        display = os.path.relpath(real, checkout) if real.startswith(checkout + os.sep) else path
        out.append((path, display.replace(os.sep, "/")))
    return out


def report(findings: list[Finding], tally: Tally, *, actions: bool) -> int:
    for f in findings:
        detail = f"{shlex.quote(f.path)}:{f.line}:{f.col}: {f.message}"
        if actions:
            cli.say(f"::error file={gh_escape_property(f.path)},line={f.line},col={f.col}::{gh_escape_data(detail)}")
        else:
            cli.say(f"{PROG}: {detail}")
    counts = (f"{tally.shell} shell and {tally.python} Python file(s) read, {tally.fixtures} fixture(s)"
              f" skipped, {tally.admitted} non-p mkdir site(s) admitted")
    if findings:
        cli.note(PROG, f"refused ({len(findings)} finding(s); {counts})")
        return 1
    cli.say(f"{PROG}: clean ({counts})")
    return 0


def run(argv: list[str]) -> int:
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    match parse(argv):
        case Help():
            cli.say(USAGE)
            return 0
        case Sweep(given):
            root = resolve_git_root(given or this_checkout())
            return report(*judge(tracked_regular(root)), actions=actions)
        case Files(paths):
            return report(*judge(explicit(paths, this_checkout())), actions=actions)
        case _ as unreachable:
            assert_never(unreachable)


def main() -> int:
    return cli.main(PROG, run)


if __name__ == "__main__":
    sys.exit(main())

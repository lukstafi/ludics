"""``scripts/py -m ludics.checkpspipe [--root DIR | [--] file...]``: CLI for check-ps-pipes.sh.

Which files are judged (the boundary of what is read inside one is scanner.py's docstring): in a
sweep, the regular tracked files of the work tree, as they are on disk, reached through no symlink;
explicit paths are judged as given. A file is judged when it is SHELL as check-mkdir-claims.sh
tells it (a name ending in ``.sh``, or a ``#!`` that runs sh, bash, dash, ksh or zsh, directly or
through ``env``); anything else is not read. No file is skipped as a test fixture: #917's
instance was in a test suite.
"""

import os
import shlex
import sys
from dataclasses import dataclass
from typing import assert_never

from ludics import cli
from ludics.checkbidi.__main__ import gh_escape_data, gh_escape_property, resolve_git_root
from ludics.checkmkdir.__main__ import explicit, kind_of, read_bytes, tracked_regular
from ludics.checkpspipe.scanner import Finding, scan_shell

PROG = "check-ps-pipes.sh"
HERE_ENV = "LUDICS_CHECK_PS_PIPES_HERE"
USAGE = (
    "Usage: check-ps-pipes.sh [--root DIR]\n"
    "       check-ps-pipes.sh [--] <file>...\n"
    "       check-ps-pipes.sh -h | --help\n"
    "\n"
    "Refuse a ps pipe in a shell script whose consumer may stop reading while ps writes (an awk\n"
    "exit outside END, head, grep -q, ...): under pipefail that is a latent exit 141 (ludics#926).\n"
    "'# ps-pipe-ok: <reason>' admits one reviewed site.\n"
    "Exit: 0 clean, 1 refused site or annotation, 2 usage/IO error."
)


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
    admitted: int = 0
    annotated: int = 0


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


def judge(targets: list[tuple[str, str]]) -> tuple[list[Finding], Tally]:
    findings: list[Finding] = []
    tally = Tally()
    for disk_path, display in targets:
        data = read_bytes(disk_path, display)
        if kind_of(display, data) != "shell":
            continue
        tally.shell += 1
        result = scan_shell(display, data.decode("utf-8", errors="replace"))
        findings.extend(result.findings)
        tally.admitted += result.admitted
        tally.annotated += result.annotated
    return findings, tally


def report(findings: list[Finding], tally: Tally, *, actions: bool) -> int:
    for f in findings:
        detail = f"{shlex.quote(f.path)}:{f.line}:{f.col}: {f.message}"
        if actions:
            cli.say(f"::error file={gh_escape_property(f.path)},line={f.line},col={f.col}::{gh_escape_data(detail)}")
        else:
            cli.say(f"{PROG}: {detail}")
    counts = (f"{tally.shell} shell file(s) read, {tally.admitted} ps pipe(s) admitted,"
              f" {tally.annotated} by annotation")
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

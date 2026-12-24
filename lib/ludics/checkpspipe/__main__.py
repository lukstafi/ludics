"""``scripts/py -m ludics.checkpspipe [--root DIR | [--] file...]``: CLI for check-ps-pipes.sh.

The command line, and which files a sweep or a named path selects, are ludics/trackedfiles.py's; the
boundary of what is read inside a file is scanner.py's docstring. A file is judged when it is SHELL
as check-mkdir-claims.sh tells it (a name ending in ``.sh``, or a ``#!`` that runs sh, bash, dash, ksh or zsh, directly or
through ``env``); anything else is not read. No file is skipped as a test fixture: #917's
instance was in a test suite.
"""

import os
import shlex
import sys
from dataclasses import dataclass

from ludics import cli, trackedfiles
from ludics.checkbidi.__main__ import gh_escape_data, gh_escape_property
from ludics.checkmkdir.__main__ import kind_of
from ludics.checkpspipe.scanner import Finding, scan_shell
from ludics.trackedfiles import Target, read_bytes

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


@dataclass
class Tally:
    shell: int = 0
    admitted: int = 0
    annotated: int = 0


def judge(targets: list[Target]) -> tuple[list[Finding], Tally]:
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
    return trackedfiles.run(argv, usage=USAGE, here_env=HERE_ENV,
                            judge=lambda targets: report(*judge(targets), actions=actions))


def main() -> int:
    return cli.main(PROG, run)


if __name__ == "__main__":
    sys.exit(main())

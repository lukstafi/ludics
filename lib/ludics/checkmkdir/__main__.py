"""``scripts/py -m ludics.checkmkdir [--root DIR | [--] file...]``: CLI for check-mkdir-claims.sh.

The command line, and which files a sweep or a named path selects, are ludics/trackedfiles.py's; the
boundary of what is read inside a file is scanner.py's docstring. A file is SHELL when its name
ends in ``.sh`` or its ``#!`` interpreter (the basename of the line's first word, or of the program ``env`` runs, its options,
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
import sys
import tokenize
from dataclasses import dataclass

from ludics import cli, trackedfiles
from ludics.checkbidi.__main__ import gh_escape_data, gh_escape_property
from ludics.checkmkdir.scanner import FileResult, Finding, is_fixture, scan_python, scan_shell
from ludics.trackedfiles import Target, quote_path, read_bytes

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


@dataclass
class Tally:
    shell: int = 0
    python: int = 0
    fixtures: int = 0
    admitted: int = 0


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


def judge(targets: list[Target]) -> tuple[list[Finding], Tally]:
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


def report(findings: list[Finding], tally: Tally, *, actions: bool) -> int:
    for f in findings:
        detail = f"{quote_path(f.path)}:{f.line}:{f.col}: {f.message}"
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
    return trackedfiles.run(argv, usage=USAGE, here_env=HERE_ENV,
                            judge=lambda targets: report(*judge(targets), actions=actions))


def main() -> int:
    return cli.main(PROG, run)


if __name__ == "__main__":
    sys.exit(main())

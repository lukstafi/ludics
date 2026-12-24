"""``scripts/py -m ludics.checkbidi [--root DIR | [--] file...]``: CLI for check-bidi-controls.sh."""

import os
import sys

from ludics import cli, trackedfiles
from ludics.checkbidi.scanner import Hit, SweepResult, scan_bytes
from ludics.trackedfiles import Target, quote_path, read_bytes

PROG = "check-bidi-controls.sh"
HERE_ENV = "LUDICS_CHECK_BIDI_HERE"
USAGE = (
    "Usage: check-bidi-controls.sh [--root DIR]\n"
    "       check-bidi-controls.sh [--] <file>...\n"
    "       check-bidi-controls.sh -h | --help\n"
    "\n"
    "Refuse literal Trojan Source bidi controls (U+202A-U+202E, U+2066-U+2069) and warn on\n"
    "literal U+FFFD in tracked UTF-8 text files (or explicit file paths).\n"
    "Exit: 0 clean (including U+FFFD warnings only), 1 refused code point found, 2 usage/IO error."
)


def scan_targets(targets: list[Target]) -> SweepResult:
    scanned = 0
    skipped_binary = 0
    refused: list[Hit] = []
    warnings: list[Hit] = []
    for disk_path, display in targets:
        data = read_bytes(disk_path, display)
        res = scan_bytes(display, data)
        if res.binary:
            skipped_binary += 1
            continue
        scanned += 1
        for hit in res.hits:
            if hit.severity == "refused":
                refused.append(hit)
            else:
                warnings.append(hit)
    return SweepResult(
        scanned=scanned,
        skipped_binary=skipped_binary,
        refused=tuple(refused),
        warnings=tuple(warnings),
    )


def gh_escape_property(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def gh_escape_data(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def format_hit(hit: Hit, *, actions: bool) -> str:
    loc = f"{quote_path(hit.path)}:{hit.line}:{hit.col}"
    code = f"U+{hit.codepoint:04X}"
    if hit.severity == "refused":
        detail = f"{loc}: refused literal {code} ({hit.name})"
        if actions:
            return f"::error file={gh_escape_property(hit.path)},line={hit.line},col={hit.col}::{gh_escape_data(detail)}"
        return f"{PROG}: {detail}"
    detail = f"{loc}: warning: literal {code} ({hit.name})"
    if actions:
        return f"::warning file={gh_escape_property(hit.path)},line={hit.line},col={hit.col}::{gh_escape_data(detail)}"
    return f"{PROG}: {detail}"


def emit_report(result: SweepResult, *, actions: bool) -> int:
    for hit in result.refused:
        cli.say(format_hit(hit, actions=actions))
    for hit in result.warnings:
        cli.say(format_hit(hit, actions=actions))
    if result.refused:
        cli.note(
            PROG,
            f"refused ({len(result.refused)} refused, {len(result.warnings)} warning(s), "
            f"{result.scanned} text file(s) scanned, {result.skipped_binary} binary skipped)",
        )
        return 1
    cli.say(
        f"{PROG}: clean ({result.scanned} text file(s) scanned, "
        f"{result.skipped_binary} binary skipped, {len(result.warnings)} warning(s))"
    )
    return 0


def run(argv: list[str]) -> int:
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    return trackedfiles.run(argv, usage=USAGE, here_env=HERE_ENV,
                            judge=lambda targets: emit_report(scan_targets(targets), actions=actions))


def main() -> int:
    return cli.main(PROG, run)


if __name__ == "__main__":
    sys.exit(main())

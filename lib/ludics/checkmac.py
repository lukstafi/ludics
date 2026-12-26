"""``scripts/py -m ludics.checkmac [--root DIR | [--] file...]``: check-mac-addresses.sh, whose header
states the closed form and what is deliberately not read (ludics#2110)."""

import os
import re
import sys

from ludics import cli, trackedfiles
from ludics.checkbidi.__main__ import gh_escape_data, gh_escape_property
from ludics.trackedfiles import Target, quote_path, read_bytes

PROG = "check-mac-addresses.sh"
HERE_ENV = "LUDICS_CHECK_MAC_HERE"
USAGE = (
    "Usage: check-mac-addresses.sh [--root DIR]\n"
    "       check-mac-addresses.sh [--] <file>...\n"
    "       check-mac-addresses.sh -h | --help\n"
    "\n"
    "Refuse a hardware (MAC) address, six hex pairs joined by ':' or '-', in tracked files (or the\n"
    "named ones). 00:00:00 and aa:bb:cc as its first three pairs mark a placeholder.\n"
    "Exit: 0 clean, 1 an address found, 2 usage/IO error."
)
# A lookahead, so every six pairs of a longer run are read: a placeholder at its head hides nothing.
ADDRESS = re.compile(rb"(?=[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5})(?!(?:00[:-]00[:-]00|aa[:-]bb[:-]cc)[:-])", re.I)


def places(data: bytes) -> list[tuple[int, int]]:
    """The line and byte column of the first address on each line that holds one."""
    return [(n, hit.start() + 1) for n, line in enumerate(data.split(b"\n"), 1) if (hit := ADDRESS.search(line))]


def judge(targets: list[Target]) -> int:
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    found = 0
    for disk_path, display in targets:
        for line, col in places(read_bytes(disk_path, display)):
            found += 1
            detail = f"{quote_path(display)}:{line}:{col}: refused hardware address (not printed here)"
            cli.say(f"::error file={gh_escape_property(display)},line={line},col={col}::{gh_escape_data(detail)}"
                    if actions else f"{PROG}: {detail}")
    if found:
        cli.note(PROG, f"refused ({found} line(s), {len(targets)} file(s) scanned): keep the address in an untracked"
                       " file, or write a placeholder that starts 00:00:00 or aa:bb:cc")
        return 1
    cli.say(f"{PROG}: clean ({len(targets)} file(s) scanned)")
    return 0


def run(argv: list[str]) -> int:
    return trackedfiles.run(argv, usage=USAGE, here_env=HERE_ENV, judge=judge)


if __name__ == "__main__":
    sys.exit(cli.main(PROG, run))

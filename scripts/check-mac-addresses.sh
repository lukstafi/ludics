#!/usr/bin/env bash
# Refuse a hardware (MAC) address in a tracked file: this repository is public, and the addresses
# wake-lab.sh wakes belong in the untracked site file alone. preflight.sh meets one before the push
# publishes it, and CI's lint job judges every head, whichever suites it skips (ludics#2110).
#
# RECOGNISED FORM (CLOSED): six pairs of hex digits, either case, joined by five separators, each `:`
# or `-` (the two that wake-lab.sh's magic packet takes, mixed or not), anywhere in a file's bytes,
# in a longer run of pairs or against other text too. Any such six are refused but a placeholder,
# whose first three pairs are 00:00:00 or aa:bb:cc with either separator. The documentation range of
# RFC 7042 is refused like any other. An address is reported by its place, once a line, and never
# printed: a log would publish it again.
# Files: every regular tracked file, binary ones included, or the files named
# (lib/ludics/trackedfiles.py has the rule and the command line).
# Deliberately NOT recognised: any other spelling (dotted `xxxx.xxxx.xxxx`, twelve digits with no
# separator, pairs split over lines or string literals, a pair without its leading zero, an address
# inside an IPv6 one), UTF-16 text, compressed content, file names, symlink targets, commit messages,
# untracked files and earlier commits.
#
# Usage: check-mac-addresses.sh [--root DIR]
#        check-mac-addresses.sh [--] <file>...
#        check-mac-addresses.sh -h | --help
# Exit 0 clean, 1 an address found, 2 usage/IO error.
#
# Implementation: lib/ludics/checkmac.py (run through scripts/py, Python >= 3.12).
set -euo pipefail
LUDICS_CHECK_MAC_HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P) || exit 2
export LUDICS_CHECK_MAC_HERE
exec "$LUDICS_CHECK_MAC_HERE/py" -m ludics.checkmac "$@"

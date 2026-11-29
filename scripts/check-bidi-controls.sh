#!/usr/bin/env bash
# Refuse literal Trojan Source bidirectional control characters in tracked text files, and warn on
# literal U+FFFD replacement characters (ludics#1404).
#
# RECOGNISED FORMS (CLOSED):
#   Refused (exit 1) -- literal UTF-8 encodings of the nine bidi controls (CVE-2021-42574):
#     U+202A (LRE), U+202B (RLE), U+202C (PDF), U+202D (LRO), U+202E (RLO),
#     U+2066 (LRI), U+2067 (RLI), U+2068 (FSI), U+2069 (PDI).
#   Warned (warning printed, exit 0 unless a refused code point or error occurs):
#     U+FFFD (REPLACEMENT CHARACTER) -- decoding casualty rather than a bidi override.
#   Deliberately NOT recognised:
#     - source escapes written in ASCII (\u202e, \u{202E}, \U0000202E, &#x202e;, \xe2\x80\xae, U+202E);
#     - other Unicode code points outside the closed tables above;
#     - binary files (a NUL byte in the first 8000 bytes);
#     - non-UTF-8 encodings (invalid UTF-8 bytes never fabricate U+FFFD and never hide bidi hits);
#     - non-regular tracked entries (symlinks, submodules, deleted-on-disk entries) and untracked files
#       in default repo sweeps; filenames and git commit metadata.
#
# Usage: check-bidi-controls.sh [--root DIR]
#        check-bidi-controls.sh [--] <file>...
#        check-bidi-controls.sh -h | --help
#
# Implementation: lib/ludics/checkbidi/ (run through scripts/py, Python >= 3.12).
set -euo pipefail
LUDICS_CHECK_BIDI_HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P) || exit 2
export LUDICS_CHECK_BIDI_HERE
exec "$LUDICS_CHECK_BIDI_HERE/py" -m ludics.checkbidi "$@"

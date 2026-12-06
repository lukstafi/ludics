#!/usr/bin/env bash
# Refuse a shell mkdir without -p used as a claim: uutils coreutils (Ubuntu's since 25.10) can report
# success to both of two racers for one name (#921), so a new mkdir-as-claim site must not land
# unread (ludics#973). #968 found the last one by reading 432 hits by hand.
#
# RECOGNISED FORMS (CLOSED), a fail-closed allowlist (the full grammar is
# lib/ludics/checkmkdir/scanner.py's docstring): every mkdir word in a judged file is a site,
# refused unless
#   - it has -p/--parents among its literal leading options on its line;
#   - #968's noclobber create, `( set -C; : > FILE )` exactly (or `set -o noclobber`), opens one
#     of the next two lines (after blanks and if/elif/then/!/&&/|| words only);
#   - an annotation `# mkdir-not-a-claim: <reason>` marks it, on its line or in the whole-line
#     comments directly above, with no quote character after it on its line; one annotation admits
#     one site, and one that admits none, or gives no reason, is refused;
#   - its file is a test fixture: a basename test-* or test_*, or under lib/ludics/tests/ (and the
#     scanner's own package, whose strings describe mkdir).
# Any other safe spelling is the annotation's to admit, not a reason to widen the grammar.
# Judged files: tracked *.sh and files whose `#!` runs sh/bash/dash/ksh/zsh (every line but a
# whole-line comment is code), and tracked *.py and files whose `#!` runs python (their string
# constants as Python evaluates them, docstrings excepted, read as shell). Deliberately not read: Markdown, YAML (workflow
# `run:` steps), PowerShell, Python code outside strings (os.mkdir is the kernel's exclusive call),
# and whether a noclobber create is actually conditioned on its mkdir -- a reviewer's question.
#
# Usage: check-mkdir-claims.sh [--root DIR]
#        check-mkdir-claims.sh [--] <file>...
#        check-mkdir-claims.sh -h | --help
#
# Implementation: lib/ludics/checkmkdir/ (run through scripts/py, Python >= 3.12).
set -euo pipefail
LUDICS_CHECK_MKDIR_HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P) || exit 2
export LUDICS_CHECK_MKDIR_HERE
exec "$LUDICS_CHECK_MKDIR_HERE/py" -m ludics.checkmkdir "$@"

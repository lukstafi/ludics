#!/usr/bin/env bash
# Refuse a ps pipe whose consumer may stop reading while ps still writes: an awk that exits at its
# first match closes the pipe, ps dies of SIGPIPE once the process table outgrows the pipe buffer,
# and pipefail turns the pipeline into exit 141 -- a rare red on a busy box. #917 fixed the one
# instance; this keeps a new one from landing (ludics#926).
#
# RECOGNISED FORMS (CLOSED), a fail-closed allowlist that models no shell (the full grammar is
# lib/ludics/checkpspipe/scanner.py's docstring; the ruling is ludics#926 issuecomment-7476810927):
# every `ps` word outside a comment with a `|` after it in its pipe is a site, in command position
# or not, and so is one whose pipe's end cannot be established. A site passes only if
#   - the whole pipeline is literal: no $ or backquote outside single quotes, no <( or >(, no
#     non-ASCII character, no unquoted glob or brace pattern, no backslash-newline anywhere;
#   - every redirect is one whole token from the closed list 2>/dev/null, >/dev/null, 2>&1, >&2
#     (none touches fd 0); any other redirect form is refused;
#   - it is not inside a quoted string (an sh -c string) nor in an expanding heredoc's body, and
#     no heredoc whose delimiter cannot be established comes before it in its file;
#   - every stage after ps is awk/gawk/mawk/nawk with only -v/-F options and a program that has a
#     rule other than BEGIN, no `exit` or `nextfile` outside END, and never mentions ARGV, ARGC,
#     SYMTAB, getline, close or @; or cat, cut, tr, uniq or wc; or sed with no q or Q -- the
#     readers and sed with only their allowlisted short options, before their operands;
# The invariant: a ps word yields a verdict or a refusal, and "no site" only when its pipeline was
# read to its end and holds no | after the ps; anything the reader cannot consume (a redirect off
# the list, a backslash-newline, a substitution, an unclosed quote) refuses the word at once.
# A refused site passes only if an annotation `# ps-pipe-ok: <reason>` marks it, on its line or in
# the whole-line comments directly above, with no quote character after it on its line; one
# annotation admits one site, and one that admits none, or gives no reason, is refused.
# Judged files: tracked *.sh and files whose `#!` runs sh/bash/dash/ksh/zsh, test suites included,
# pipefail or not (a sourced file runs under its sourcer's pipefail, as #917's probe did); every
# line but a whole-line comment, heredoc bodies and quoted strings included. Deliberately not
# read: Python, Markdown, YAML (workflow `run:` steps), PowerShell, a ps reached through a function
# or a variable, and whether an early stop is reachable at all (the annotation's reason to give).
#
# Usage: check-ps-pipes.sh [--root DIR]
#        check-ps-pipes.sh [--] <file>...
#        check-ps-pipes.sh -h | --help
#
# Implementation: lib/ludics/checkpspipe/ (run through scripts/py, Python >= 3.12).
set -euo pipefail
LUDICS_CHECK_PS_PIPES_HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P) || exit 2
export LUDICS_CHECK_PS_PIPES_HERE
exec "$LUDICS_CHECK_PS_PIPES_HERE/py" -m ludics.checkpspipe "$@"

#!/usr/bin/env bash
# Refuse a ps pipe whose consumer may stop reading while ps still writes: an awk that exits at its
# first match closes the pipe, ps dies of SIGPIPE once the process table outgrows the pipe buffer,
# and pipefail turns the pipeline into exit 141 -- a rare red on a busy box. #917 fixed the one
# instance; this keeps a new one from landing (ludics#926).
#
# RECOGNISED FORMS (CLOSED), a fail-closed allowlist (the full grammar is
# lib/ludics/checkpspipe/scanner.py's docstring): every `ps` word outside a comment with a `|`
# after it in its pipe is a site, in command position or not (a quoted string or a heredoc body is
# code once something runs it), refused unless every stage after ps leaves its fd 0 to the pipe,
# takes no file operand, and is
#   - awk/gawk/mawk/nawk with only -v/-F options, no unquoted expansion or "$@" among them, and one
#     literal program word (in an unquoted heredoc or a double-quoted string, with no $ expansion
#     or backtick) that has a rule other than BEGIN, no `exit` and no `nextfile` outside an END
#     block, no ARGV/ARGC, no close of stdin and no gawk @ syntax (strings, comments and regexes
#     lexed, braces balanced);
#   - cat, cut, tr, uniq or wc with only their allowlisted short options;
#   - sed with only -n/-E/-r/-e, whose literal arguments hold no q and no Q at all;
# or an annotation `# ps-pipe-ok: <reason>` marks it, on its line or in the whole-line comments
# directly above, with no quote character after it on its line; one annotation admits one site,
# and one that admits none, or gives no reason, is refused. Any other consumer (head, grep, a while
# loop, a subshell) and any pipe the lexer cannot read are refused.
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

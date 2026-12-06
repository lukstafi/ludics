#!/usr/bin/env bash
# The `::error` annotation the shell guards print, escaped once (#1541). Sourced, never run:
# scripts/check-jq-shapes.sh, scripts/check-parse-guards.sh and scripts/check-scratch-dirs.sh print
# their refusals through gh_error below. scripts/preflight.sh's fail_file keeps its own copy of the
# same escaping: its suite runs patched copies of it from scratch trees and under a PATH with no
# `dirname`, so it sources nothing.
#
# GitHub Actions reads `::error file=<f>,line=<n>::<message>` as a workflow command, and its two
# parts take two escapings. The message (the DATA) escapes `%`, CR and LF; a property value escapes
# those and also `:` and `,`, which are the command's own separators -- so a raw `scripts/a,b.sh`
# annotates `scripts/a` and hands GitHub a stray `b.sh` property, and a `:` ends the properties
# early (#1504 fixed it in preflight's fail_file; #1541 brought the three scanners to it). The
# rules are GitHub's toolkit's escapeData/escapeProperty, and lib/ludics/checkbidi/__main__.py's
# gh_escape_data/gh_escape_property are the same two in Python.
#
# THE BOUNDARY: this escapes what it is handed. It does not decide whether to annotate (the
# scanners always do, CI or not), it does not make a path repo-relative (each caller strips its
# own ROOT), and it does not validate a line number -- the callers pass awk's NR or a count they
# computed, and an empty line drops the property.
#
# Usage (sourced):
#   gh_error <file> <line or empty> <message>   one annotation on stdout
#   gh_error_lines <file>                       one annotation per `<line><TAB><reason>` record
#                                               on stdin, the message `<file>:<line>: <reason>`
#                                               (the shape an awk scanner prints; a blank record
#                                               is skipped)
#   gh_escape_data <value>, gh_escape_property <value>   the escaped value on stdout, no newline

gh_escape_data() {
  local s=$1 pct='%' cr=$'\r' lf=$'\n'
  s=${s//$pct/%25}
  s=${s//$cr/%0D}
  s=${s//$lf/%0A}
  printf '%s' "$s"
}

gh_escape_property() {
  local s
  s=$(gh_escape_data "$1")
  s=${s//:/%3A}
  s=${s//,/%2C}
  printf '%s' "$s"
}

gh_error() {
  local file msg line
  file=$(gh_escape_property "$1")
  msg=$(gh_escape_data "$3")
  if [ -n "$2" ]; then
    line=$(gh_escape_property "$2")
    printf '::error file=%s,line=%s::%s\n' "$file" "$line" "$msg"
  else
    printf '::error file=%s::%s\n' "$file" "$msg"
  fi
}

gh_error_lines() {
  local rec line reason tab=$'\t'
  while IFS= read -r rec || [ -n "$rec" ]; do
    [ -n "$rec" ] || continue
    line=${rec%%"$tab"*}
    reason=${rec#*"$tab"}
    gh_error "$1" "$line" "$1:$line: $reason"
  done
}

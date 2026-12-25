#!/usr/bin/env bash
# Exercises scripts/check-mkdir-claims.sh end to end (ludics#973): this checkout passes; #968's
# claim in bg-run.sh `new` with its noclobber create taken away is refused, as the same file under
# a fixture name is not; a scratch repository's sweep refuses an unmarked site and admits a marked
# one, in the plain and the GitHub Actions form; usage errors exit 2. The grammar's cases, each
# admission beside its refused control, are lib/ludics/tests/test_checkmkdir.py's.
#
# Usage: test-check-mkdir-claims.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
{
unset GITHUB_ACTIONS
# Git's repository-local variables as `git rev-parse --local-env-vars` lists them (#1437); the five
# that redirect a write are named outright too, so a failed probe cannot leave them set.
# shellcheck disable=SC2046 # one variable name per word
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY $(git rev-parse --local-env-vars)
# The user's Git configuration stays out too (#502): the system files, the global one, and the ignore
# and attributes files Git reads under XDG_CONFIG_HOME whatever GIT_CONFIG_GLOBAL names.
export GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null XDG_CONFIG_HOME=/dev/null
HERE=$(cd "$(dirname "$0")" && pwd -P)
ROOT=$(cd "$HERE/.." && pwd -P)
CM="$HERE/check-mkdir-claims.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/check-mkdir-claims-test.XXXXXX") || exit 1
TMP=$(CDPATH= cd "$TMP" && pwd -P) || exit 1
# ludics#925: a 0 exit counts only from the foot. SUITE_AT_FOOT is set after the last case, so a
# stray `exit 0` (a helper's, or a skip's) that leaves cases unrun fails here instead of passing.
# Boundary: the shell's own exit, read in this trap; a subshell's early exit is its caller's to read.
# Cleared first, so an exported SUITE_AT_FOOT cannot stand in for the foot.
SUITE_AT_FOOT=""
suite_foot() {
  [ "$1" -ne 0 ] || [ -n "${SUITE_AT_FOOT:-}" ] || {
    printf '%s\n' "FAIL: the suite exited 0 before its foot, so its cases did not all run (ludics#925)" >&2
    exit 1
  }
}
trap 'suite_rc=$?; rm -rf "$TMP"; suite_foot "$suite_rc"' EXIT

pass=0
fail=0
ok() {
  pass=$((pass + 1))
  printf 'PASS: %s\n' "$*"
}
ko() {
  fail=$((fail + 1))
  printf 'FAIL: %s\n' "$*"
}

# expect LABEL WANT_RC WANT_SUBSTRING -- COMMAND...
expect() {
  local label="$1" want_rc="$2" want="$3" out rc
  shift 3
  [ "$1" = -- ] && shift
  out=$("$@" 2>&1)
  rc=$?
  if [ "$rc" -eq "$want_rc" ] && grep -qF -- "$want" <<<"$out"; then
    ok "$label"
  else
    ko "$label (rc=$rc want $want_rc; want /$want/) -- $out"
  fi
}

# --- this checkout, and #968's claim with its noclobber create taken away ------------------------

expect "this checkout passes" 0 'check-mkdir-claims.sh: clean (' -- "$CM"

BG="$ROOT/issue-wave/scripts/bg-run.sh"
line=$(grep -n 'set -C; : > "$d/.made"' "$BG" | cut -d: -f1)
if [ -n "$line" ]; then
  expect "bg-run.sh as it is passes" 0 'clean (1 shell and 0 Python file(s) read' -- "$CM" "$BG"
  # The control: #968's conversion undone, as far as the scanner can tell -- the noclobber create
  # gone, the mkdir left alone.
  sed "${line}s/set -C; : > /: > /" "$BG" >"$TMP/bg-run.sh"
  site=$((line - 1))
  expect "bg-run.sh without its noclobber create is refused at the mkdir" \
    1 "bg-run.sh:$site:8: refused mkdir without -p" -- "$CM" "$TMP/bg-run.sh"
  cp "$TMP/bg-run.sh" "$TMP/test-bg-run-copy.sh"
  expect "...and under a fixture's name the same file is skipped" \
    0 'clean (0 shell and 0 Python file(s) read, 1 fixture(s) skipped' -- "$CM" "$TMP/test-bg-run-copy.sh"
else
  ko "bg-run.sh carries no 'set -C; : > \"\$d/.made\"' line: the control would prove nothing"
fi

# --- a scratch repository's sweep ---------------------------------------------------------------

REPO="$TMP/repo"
if git init -q "$REPO" >/dev/null 2>&1; then
  printf '%s\n' '#!/bin/sh' 'mkdir -p "$d"' '# mkdir-not-a-claim: scratch of our own' 'mkdir "$d/x"' >"$REPO/tool"
  printf '%s\n' 'S = "mkdir \"$lock\" || exit 3"' >"$REPO/lib.py"
  git -C "$REPO" add tool >/dev/null 2>&1
  expect "a marked site in an extensionless sh script is admitted" \
    0 'clean (1 shell and 0 Python file(s) read, 0 fixture(s) skipped, 1 non-p mkdir site(s) admitted)' -- "$CM" --root "$REPO"
  git -C "$REPO" add lib.py >/dev/null 2>&1
  expect "an unmarked site in a tracked Python string is refused" \
    1 'check-mkdir-claims.sh: lib.py:1:6: refused mkdir without -p' -- "$CM" --root "$REPO"
  expect "...in the GitHub Actions form under GITHUB_ACTIONS=true" \
    1 '::error file=lib.py,line=1,col=6::lib.py:1:6: refused mkdir without -p' -- env GITHUB_ACTIONS=true "$CM" --root "$REPO"
  expect "a subdirectory is not a --root" 2 'not the root of a git work tree' -- "$CM" --root "$ROOT/scripts"
else
  ko "could not initialize the scratch repository: these cases would prove nothing"
fi

expect "--help prints usage" 0 'Usage: check-mkdir-claims.sh' -- "$CM" --help
expect "an unknown option exits 2" 2 'unknown option' -- "$CM" --bogus
expect "a missing file exits 2" 2 'no such file' -- "$CM" "$TMP/absent.sh"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

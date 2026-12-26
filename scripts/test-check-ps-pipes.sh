#!/usr/bin/env bash
# Exercises scripts/check-ps-pipes.sh end to end (ludics#926): this checkout passes; a tree site
# the literal grammar admits (test-wake-lab.sh's naps) is refused with an exit added to its awk;
# the annotated sites the issue named (bg-run.sh, run-against-base.sh, #917's probe in
# test-post-merge-cleanup.sh, wake-lab-wsl.sh's ps -p reads) are refused at the ps with their
# annotations taken away; a scratch repository's sweep refuses a planted instance and admits its
# END form, in the plain and the GitHub Actions form; usage errors exit 2. The grammar's cases,
# each admission beside its refused control, are lib/ludics/tests/test_checkpspipe.py's.
#
# Usage: test-check-ps-pipes.sh   (exit 0 all pass, 1 otherwise)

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
CP="$HERE/check-ps-pipes.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/check-ps-pipes-test.XXXXXX") || exit 1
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

# The planted pipes spell ps through this variable, so this file's own text holds no ps pipe for
# the sweep of this checkout to judge.
P=ps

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

# undo LABEL FILE SED_EXPR EDIT_ANCHOR SITE_ANCHOR WANT -- FILE as it is passes; with SED_EXPR
# applied to the one line holding EDIT_ANCHOR (a fixed string), it is refused at the one line
# holding SITE_ANCHOR, with WANT after that line's number.
line_of() {
  local n
  n=$(grep -nF -- "$2" "$1" | cut -d: -f1)
  case $n in '' | *[!0-9]*) return 1 ;; esac
  printf '%s\n' "$n"
}
undo() {
  local label="$1" file="$2" expr="$3" edit site copy
  copy="$TMP/$(basename "$file")"
  if ! edit=$(line_of "$file" "$4") || ! site=$(line_of "$file" "$5"); then
    ko "$label: $(basename "$file") has no single line holding each anchor, so the control would prove nothing"
    return 0
  fi
  expect "$label: as it is, it passes" 0 'clean (1 shell file(s) read' -- "$CP" "$file"
  sed "${edit}${expr}" "$file" >"$copy"
  if cmp -s "$file" "$copy"; then
    ko "$label: the edit changed nothing, so the control would prove nothing"
    return 0
  fi
  expect "$label: with its fix or annotation undone, it is refused at the ps" 1 "$(basename "$file"):$site:$6" -- "$CP" "$copy"
}

# --- this checkout, and each fix undone ---------------------------------------------------------

expect "this checkout passes" 0 'check-ps-pipes.sh: clean (' -- "$CP"

# A site the literal grammar admits, with an exit added to its awk.
naps='naps() { '"$P"' -eo pid,command 2>/dev/null | awk'
undo "test-wake-lab.sh's literal naps() read" "$ROOT/scripts/test-wake-lab.sh" \
  's/{ print }/{ print; exit }/' "$naps" "$naps" "21: refused ps pipe: awk's exit at"
# Annotated sites, each with its annotation taken away (the comment left empty, so no line moves).
strip='s/# ps-pipe-ok: .*/#/'
a917='# ps-pipe-ok: the probe of #917'
undo "#917's probe in test-post-merge-cleanup.sh" "$ROOT/ship-pr/scripts/test-post-merge-cleanup.sh" \
  "$strip" "$a917" "$a917" "17: refused ps pipe: it stands in the body of a heredoc"
undo "run-against-base.sh's sample of a run" "$ROOT/scripts/run-against-base.sh" \
  "$strip" '# ps-pipe-ok: awk reads to its END; only its -v operand' \
  "$P -A -o pid=,ppid=,pgid=,stat=,rss= 2>/dev/null | awk" "10: refused ps pipe: the pipeline is not literal"
# bg-run.sh's annotation is the comment line above its ps.
undo "bg-run.sh's process table" "$ROOT/issue-wave/scripts/bg-run.sh" \
  "$strip" '# ps-pipe-ok: awk reads every line; its getline' \
  "$P -A -o pid= -o ppid= -o pgid= -o stat= 2>/dev/null | awk" "13: refused ps pipe: awk's program mentions getline"
wlw='"$d $HOLD_CMD_LEGACY" # ps-pipe-ok:'
undo "wake-lab-wsl.sh's annotated ps -p reads" "$ROOT/scripts/wake-lab-wsl.sh" \
  "$strip" "$wlw" "$wlw" "5: refused ps pipe: the pipeline is not literal"

# --- a scratch repository's sweep ---------------------------------------------------------------

REPO="$TMP/repo"
if git init -q "$REPO" >/dev/null 2>&1; then
  printf '%s\n' '#!/bin/sh' 'set -o pipefail' "x=\$($P -A | awk 'END { print NR }')" >"$REPO/tool"
  printf '%s\n' 'set -o pipefail' "x=\$($P -A | awk '{ print; exit }')" >"$REPO/test-probe.sh"
  git -C "$REPO" add tool >/dev/null 2>&1
  expect "an END-only awk in an extensionless sh script is admitted" \
    0 'clean (1 shell file(s) read, 1 ps pipe(s) admitted, 0 by annotation)' -- "$CP" --root "$REPO"
  git -C "$REPO" add test-probe.sh >/dev/null 2>&1
  expect "an awk exiting at its match in a tracked test file is refused" \
    1 "check-ps-pipes.sh: test-probe.sh:2:5: refused ps pipe: awk's exit at 2:27" -- "$CP" --root "$REPO"
  expect "...in the GitHub Actions form under GITHUB_ACTIONS=true" \
    1 '::error file=test-probe.sh,line=2,col=5::test-probe.sh:2:5: refused ps pipe' -- env GITHUB_ACTIONS=true "$CP" --root "$REPO"
  expect "a subdirectory is not a --root" 2 'not the root of a git work tree' -- "$CP" --root "$ROOT/scripts"
else
  ko "could not initialize the scratch repository: these cases would prove nothing"
fi

expect "--help prints usage" 0 'Usage: check-ps-pipes.sh' -- "$CP" --help
expect "an unknown option exits 2" 2 'unknown option' -- "$CP" --bogus
expect "a missing file exits 2" 2 'no such file' -- "$CP" "$TMP/absent.sh"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

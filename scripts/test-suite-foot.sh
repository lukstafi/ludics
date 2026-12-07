#!/usr/bin/env bash
# Holds every flat suite to its foot (ludics#925): a suite that leaves with status 0 before its last
# case fails instead of passing. Each flat suite below is copied, `exit 0` planted after its EXIT
# trap together with a PASS line, and the copy run: it must exit 1 and say why. And every tracked
# `test-*.sh` under scripts/, */scripts/ and */hooks/ must be one this file knows: a flat suite
# listed here, a suite that sources ship-pr/scripts/test-pr-review-lib.sh and ends in its run_tests
# call (whose runner the lib's own cases hold to the same rule), or one of the three runners with
# cases of their own. A new suite is refused until it is classified.
#
# Boundary: what it reads is the tracked file list, each other suite's source line and foot, and,
# in each flat suite, the first line of the form `trap '<body>' EXIT`, where it plants; the copy
# runs only the suite's lines above that plant. It does not read where a suite sets SUITE_AT_FOOT,
# nor whether its cases are well written: a mark set too early in the body is past this check.
#
# Usage: test-suite-foot.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
{
# Git's repository-local variables as `git rev-parse --local-env-vars` lists them (#1437); the five
# that redirect a write are named outright too, so a failed probe cannot leave them set.
# shellcheck disable=SC2046 # one variable name per word
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY $(git rev-parse --local-env-vars)
HERE=$(cd "$(dirname "$0")" && pwd -P)
ROOT=$(cd "$HERE/.." && pwd -P)
TMP=$(mktemp -d "${TMPDIR:-/tmp}/suite-foot-test.XXXXXX") || exit 1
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

# The flat suites: one shell, cases inline, a `N passed, M failed` foot. This file is one of them.
FLAT=(
  issue-wave/scripts/test-bg-run.sh
  scripts/test-check-bidi-controls.sh
  scripts/test-check-jq-shapes.sh
  scripts/test-check-mkdir-claims.sh
  scripts/test-check-parse-guards.sh
  scripts/test-check-scratch-dirs.sh
  scripts/test-preflight.sh
  scripts/test-py.sh
  scripts/test-run-against-base.sh
  scripts/test-run-bash32.sh
  scripts/test-suite-foot.sh
  scripts/test-sync-routines.sh
  scripts/test-wake-lab.sh
  scripts/test-wake-lab-linux.sh
  wait-and-proceed/scripts/test-wait-for.sh
)
# The runners that hold the rule with cases of their own: the pr-review library's run_tests
# (test_a_case_or_suite_that_exits_0_early_fails), post-merge cleanup's run_case (#917's
# test_runner_fails_a_case_that_did_not_finish), and test-fleet-worker.sh's "section watchdog".
OWN=(
  ship-pr/scripts/test-pr-review-lib.sh
  ship-pr/scripts/test-post-merge-cleanup.sh
  issue-wave/scripts/test-fleet-worker.sh
)
is_one_of() {
  local want=$1 x
  shift
  for x in "$@"; do [ "$x" = "$want" ] && return 0; done
  return 1
}

# lib_suite <file>: a suite over the pr-review library: it sources the library, and its foot is a
# run_tests call (`-- "$@"` on the last line before `exit "$?"`), where a flat suite's is a tally.
# The foot is what tells a library suite from a flat one whose fixture merely mentions the source.
lib_suite() {
  grep -Eq '^ *source "\$[A-Za-z_]+/test-pr-review-lib\.sh"$' "$1" &&
    awk '$0 == "exit \"$?\"" { foot = prev } NF { prev = $0 } END { exit !(foot ~ /-- "\$@"$/) }' "$1"
}

# --- every tracked suite is classified ----------------------------------------------------------
# The whole file list, matched here rather than by git pathspecs, which an exported
# GIT_LITERAL_PATHSPECS or GIT_NOGLOB_PATHSPECS would read literally.
tracked=()
while IFS= read -r -d '' f; do
  case "$f" in scripts/test-*.sh | */scripts/test-*.sh | */hooks/test-*.sh) tracked+=("$f") ;; esac
done < <(git -C "$ROOT" ls-files -z)
[ "${#tracked[@]}" -gt "${#FLAT[@]}" ] && ok "the checkout lists ${#tracked[@]} suites" ||
  ko "the checkout lists ${#tracked[@]} suites, fewer than the ${#FLAT[@]} flat ones named here"
unknown=""
for f in ${tracked[@]+"${tracked[@]}"}; do
  if is_one_of "$f" "${FLAT[@]}" || is_one_of "$f" "${OWN[@]}"; then continue; fi
  lib_suite "$ROOT/$f" && continue
  unknown="$unknown $(printf '%q' "$f")"
done
[ -z "$unknown" ] && ok "every tracked suite is a flat one named here, a pr-review library suite, or a runner of its own" ||
  ko "suites this file does not classify:$unknown -- name a flat suite in FLAT, with its foot"
for f in "${FLAT[@]}" "${OWN[@]}"; do
  is_one_of "$f" ${tracked[@]+"${tracked[@]}"} || ko "$f is named here but not a tracked suite"
done

# --- a flat suite's early exit 0 fails -----------------------------------------------------------
plant='echo "PASS: printed before the early exit"; exit 0'
n=0
for f in "${FLAT[@]}"; do
  n=$((n + 1))
  mkdir -p "$TMP/$n"
  copy="$TMP/$n/$(basename "$f")"
  PLANT="$plant" awk 'done != 1 && /^trap '\''.*'\'' EXIT$/ { print; print ENVIRON["PLANT"]; done = 1; next } { print }' \
    "$ROOT/$f" >"$copy"
  if [ "$(grep -cxF -- "$plant" "$copy")" != 1 ]; then
    ko "$f: no \`trap '...' EXIT\` line to plant the early exit after"
    continue
  fi
  "$BASH" "$copy" >"$TMP/$n/out" 2>&1 </dev/null
  rc=$?
  out=$(cat "$TMP/$n/out")
  if [ "$rc" -eq 1 ] &&
    grep -qxF "PASS: printed before the early exit" <<<"$out" &&
    grep -qxF "FAIL: the suite exited 0 before its foot, so its cases did not all run (ludics#925)" <<<"$out"; then
    ok "$f: a PASS line and then exit 0 fails the suite, exit 1"
  else
    ko "$f: the early exit 0 was not failed (rc=$rc) -- $out"
  fi
done

echo
printf '%s\n' "$pass passed, $fail failed"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

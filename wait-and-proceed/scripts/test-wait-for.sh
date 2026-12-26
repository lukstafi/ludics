#!/usr/bin/env bash
# Fixture tests for wait-for.sh's branch mode, in scratch git repositories with a stub `gh` on
# PATH -- no network. Every wait runs with --timeout 0, so a case takes one tick: a PR the stub
# reports as merged clears it, and anything else ends in TIMEOUT.
#
# What it pins: which repository the PR is asked for. The branch is watched on origin, so its PR
# is looked up on origin's repository by URL, even when the checkout also has an `upstream` remote
# -- the one gh resolves to by itself without `gh repo set-default`, which would miss a squash
# merge on origin that git cannot see (ludics-lite#404 was the same bug in the ship-pr Stop hook).
# A checkout whose origin has no URL falls back to gh's default.
#
# And what --repo takes: a checkout path. A GitHub owner/name that is not a path here is refused
# with exit 2, a message naming the confusion, and no gh call; a relative path of the same shape
# that IS a checkout is still a path; a directory that is not a checkout is exit 4, saying --repo
# wants a checkout.
#
# And that its own fixtures are built: a fixture command that fails stops the suite red with a
# FIXTURE FAILED line naming the command, and a global config planting a failing hook shows it
# (#1537). The caller's own Git configuration does not reach them (#502).
#
# Usage: test-wait-for.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command (ludics-lite#10, #247);
# scripts/check-parse-guards.sh checks the shape.
{
# A git hook or `git rebase --exec` exports git's repository-local variables (GIT_DIR, GIT_INDEX_FILE
# ...), and this suite's scratch-repository git would then write into the caller's repository and
# index (#1437). Cleared as `git rev-parse --local-env-vars` lists them; the
# five that redirect a write are named outright too, so a failed probe cannot leave them set.
# shellcheck disable=SC2046 # one variable name per word
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY $(git rev-parse --local-env-vars)
# The user's Git configuration stays out too (#502): the system files, the global one, and the ignore
# and attributes files Git reads under XDG_CONFIG_HOME whatever GIT_CONFIG_GLOBAL names.
export GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null XDG_CONFIG_HOME=/dev/null
# WAIT_FOR_TEST_GITCONFIG is test_planted_hook_stops_the_suite's: the global file of its inner run.
[ -z "${WAIT_FOR_TEST_GITCONFIG:-}" ] || export GIT_CONFIG_GLOBAL="$WAIT_FOR_TEST_GITCONFIG"
HERE=$(cd "$(dirname "$0")" && pwd)
WAIT_FOR="$HERE/wait-for.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/wait-for-test.XXXXXX") || exit 1
# Physical path, so the origin URL the stub is told to expect is the one git reports; on macOS
# $TMPDIR sits under /var, a link to /private/var.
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

export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.com
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.com

# A fixture step: run it, and on a non-zero exit stop the whole suite red, naming the command. A
# fixture that half-built its repositories verifies nothing -- a commit refused by a hook or a
# signing program, a push with no branch to send -- and the cases after it would still pass
# against what is left (#1537). Called only in the suite's own shell (its top level, a test
# function, run_wait), never inside a command substitution or pipeline, so `exit` leaves the
# suite and not a subshell. A file write
# goes as `fixture write_to <path>` with the content on stdin, so a destination the shell cannot
# open fails inside the checked step and the diagnostic names it.
fixture() {
  "$@" && return 0
  local rc=$?
  printf 'FIXTURE FAILED (exit %s):' "$rc" >&2
  printf ' %q' "$@" >&2
  printf '\n%s\n' "suite stopped: a fixture it relies on was not built" >&2
  exit 1
}

write_to() {
  cat >"$1"
}

# The stub answers a merged PR only when asked about FAKE_GH_REPO (empty: asked with no --repo),
# and for any other repository behaves as gh does for a branch with no PR there.
fixture mkdir -p "$TMP/bin"
fixture write_to "$TMP/bin/gh" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$GH_LOG"
repo=""
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) repo="$2"; shift 2 ;;
    *) shift ;;
  esac
done
[ "$repo" = "$FAKE_GH_REPO" ] || { echo "no pull requests found" >&2; exit 1; }
echo "MERGED 1234abcd"
EOF
fixture chmod +x "$TMP/bin/gh"
export PATH="$TMP/bin:$PATH"

pass=0
fail=0
check() {
  if [ "$1" = "$2" ]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    printf 'FAIL: %s\n  expected: %s\n  actual:   %s\n' "$3" "$2" "$1"
  fi
}
check_contains() {
  case "$1" in
    *"$2"*) pass=$((pass + 1)) ;;
    *) fail=$((fail + 1)); printf 'FAIL: %s\n  expected to contain: %s\n  actual: %s\n' "$3" "$2" "$1" ;;
  esac
}

# A work checkout on `topic`, one commit past main; with an origin, topic is pushed there and NOT
# an ancestor of origin/main -- the shape a squash merge leaves, which only the PR can report.
make_checkout() {
  local dir="$1" with_origin="$2"
  fixture git init -q -b main "$dir"
  fixture git -C "$dir" commit -q --allow-empty -m base
  if [ "$with_origin" = yes ]; then
    fixture git init -q --bare "$dir.origin.git"
    fixture git -C "$dir" remote add origin "$dir.origin.git"
    fixture git -C "$dir" push -q origin main
  fi
  fixture git -C "$dir" checkout -q -b topic
  fixture git -C "$dir" commit -q --allow-empty -m work
  if [ "$with_origin" = yes ]; then
    fixture git -C "$dir" push -q origin topic
  fi
}

run_wait() {
  local dir="$1"
  GH_LOG="$dir.gh-log"
  fixture write_to "$GH_LOG" </dev/null
  export GH_LOG
  OUT=$("$WAIT_FOR" branch topic --base origin/main --repo "$dir" --timeout 0 --interval 1 2>&1)
  RC=$?
}

# ludics-lite#404's shape: origin is the fork, `upstream` its parent, no `gh repo set-default`.
# The PR merged on origin; asking gh's default would have asked upstream and timed out.
test_fork_checkout_asks_origin() {
  local dir="$TMP/fork"
  make_checkout "$dir" yes
  fixture git -C "$dir" remote add upstream https://github.com/example/parent.git
  FAKE_GH_REPO="$dir.origin.git" run_wait "$dir"
  check "$RC" 0 "fork checkout: a PR merged on origin clears the wait"
  check_contains "$OUT" "CLEAR: topic merged (1234abcd)" "fork checkout: the PR reported the landing"
  check_contains "$(cat "$GH_LOG")" "--repo $dir.origin.git" "fork checkout: gh was asked about origin"
}

# Without an origin URL there is nothing to name, and gh's own resolution is all there is.
test_no_origin_falls_back_to_gh_default() {
  local dir="$TMP/bare"
  make_checkout "$dir" no
  FAKE_GH_REPO="" run_wait "$dir"
  check "$RC" 0 "no origin: gh's default repository is asked"
  check_contains "$OUT" "CLEAR: topic merged (1234abcd)" "no origin: the PR reported the landing"
  case "$(cat "$GH_LOG")" in
    *--repo*) check "has --repo" "no --repo" "no origin: gh was called without --repo" ;;
    *) check ok ok "no origin: gh was called without --repo" ;;
  esac
}

# The staging#889 call: --repo lukstafi/ocannl-staging, as every other fleet tool spells it.
test_owner_name_is_refused() {
  local out rc
  GH_LOG="$TMP/owner-name.gh-log"
  fixture write_to "$GH_LOG" </dev/null
  export GH_LOG
  out=$(CDPATH= cd "$TMP" && "$WAIT_FOR" branch topic --repo lukstafi/ocannl-staging --timeout 0 --interval 1 2>&1)
  rc=$?
  check "$rc" 2 "owner/name: refused as a usage error"
  check_contains "$out" "--repo takes the path of a local checkout, not a GitHub owner/name like lukstafi/ocannl-staging" \
    "owner/name: the refusal names the confusion"
  check "$(cat "$GH_LOG")" "" "owner/name: refused before gh was asked anything"
}

# The shape alone does not decide: a relative path that exists is a path.
test_relative_checkout_of_owner_name_shape() {
  fixture mkdir -p "$TMP/rel/owner"
  make_checkout "$TMP/rel/owner/name" yes
  GH_LOG="$TMP/rel.gh-log"
  fixture write_to "$GH_LOG" </dev/null
  export GH_LOG
  OUT=$(CDPATH= cd "$TMP/rel" && FAKE_GH_REPO="$TMP/rel/owner/name.origin.git" \
    "$WAIT_FOR" branch topic --base origin/main --repo owner/name --timeout 0 --interval 1 2>&1)
  RC=$?
  check "$RC" 0 "relative checkout path shaped like owner/name: watched as a checkout"
  check_contains "$OUT" "CLEAR: topic merged (1234abcd)" "relative checkout path: the PR reported the landing"
}

test_non_checkout_dir_is_error() {
  fixture mkdir -p "$TMP/plain"
  OUT=$("$WAIT_FOR" branch topic --repo "$TMP/plain" --timeout 0 --interval 1 2>&1)
  RC=$?
  check "$RC" 4 "a directory that is not a checkout: exit 4"
  check_contains "$OUT" "(--repo takes the path of a local checkout)" "a directory that is not a checkout: the error says what --repo wants"
}

# The suite's own fixtures under a hostile environment (#1537): a global config whose hooks refuse
# every commit. The suite run inside it must stop red at its first fixture commit, naming that
# command, before any case reports -- not pass its cases against repositories it never built, nor
# stop only at a later step the ignored commit broke. The hook's own line in the output shows the
# refusal came from the plant, which the inner suite takes as its global file only because
# WAIT_FOR_TEST_GITCONFIG names it. The same file as the user's (HOME's, and GIT_CONFIG_GLOBAL)
# must not reach the suite, which then passes (#502). Git >= 2.32, the first to read
# GIT_CONFIG_GLOBAL: under an older one this case is red. The inner run skips this case, so a
# regression ends in a summary line instead of recursing.
test_planted_hook_stops_the_suite() {
  [ -z "${WAIT_FOR_TEST_INNER:-}" ] || return 0
  local first line user
  fixture mkdir -p "$TMP/planted/home" "$TMP/planted/hooks" "$TMP/planted/tmp"
  fixture write_to "$TMP/planted/hooks/pre-commit" <<'EOF'
#!/bin/sh
echo "planted hook refused" >&2
exit 1
EOF
  fixture chmod +x "$TMP/planted/hooks/pre-commit"
  fixture git config --file "$TMP/planted/home/.gitconfig" core.hooksPath "$TMP/planted/hooks"
  for user in HOME="$TMP/planted/home" GIT_CONFIG_GLOBAL="$TMP/planted/home/.gitconfig"; do
    OUT=$(env -u GIT_CONFIG_GLOBAL "$user" WAIT_FOR_TEST_INNER=1 \
      TMPDIR="$TMP/planted/tmp" "$HERE/test-wait-for.sh" 2>&1)
    check "$?" 0 "planted failing hook through the user's ${user%%=*}: the suite passes"
  done
  OUT=$(env WAIT_FOR_TEST_GITCONFIG="$TMP/planted/home/.gitconfig" WAIT_FOR_TEST_INNER=1 \
    TMPDIR="$TMP/planted/tmp" "$HERE/test-wait-for.sh" 2>&1)
  RC=$?
  check "$RC" 1 "planted failing hook: the suite exits red"
  check_contains "$OUT" "planted hook refused" "planted failing hook: the plant ran"
  # The first line the wrapper wrote (it begins the line; a traced git line does not), matched on
  # its exit status and the command's trailing arguments, whatever %q made of the scratch path.
  first=""
  while IFS= read -r line; do
    case "$line" in "FIXTURE FAILED "*) first="$line"; break ;; esac
  done <<<"$OUT"
  case "$first" in
    "FIXTURE FAILED (exit 1): git -C "*" commit -q --allow-empty -m base")
      check ok ok "planted failing hook: the suite stopped at the refused commit, naming it" ;;
    *) check "$first" "FIXTURE FAILED (exit 1): git -C .../fork commit -q --allow-empty -m base" \
      "planted failing hook: the suite stopped at the refused commit, naming it" ;;
  esac
  if grep -Eq '^[0-9]+ passed, [0-9]+ failed$' <<<"$OUT"; then
    check "a summary line" "no summary line" "planted failing hook: the suite stopped before any case reported"
  else
    check ok ok "planted failing hook: the suite stopped before any case reported"
  fi
}

test_fork_checkout_asks_origin
test_no_origin_falls_back_to_gh_default
test_owner_name_is_refused
test_relative_checkout_of_owner_name_shape
test_non_checkout_dir_is_error
test_planted_hook_stops_the_suite

printf '%s passed, %s failed\n' "$pass" "$fail"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

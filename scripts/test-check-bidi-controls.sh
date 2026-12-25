#!/usr/bin/env bash
# Exercises scripts/check-bidi-controls.sh end to end: every refused Trojan Source bidi control
# (U+202A-U+202E, U+2066-U+2069) failing with file/line/code-point, literal U+FFFD warning without
# refusal, source-level escapes passing, binary/non-UTF-8/symlink/tracked-scope rules, GitHub
# Actions annotations, and this checkout passing clean (ludics#1404).
#
# Usage: test-check-bidi-controls.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
{
# Unset ambient GITHUB_ACTIONS and repo-local git variables so plain vs Actions output and
# scratch-repo git writes are isolated from the caller's environment and index.
unset GITHUB_ACTIONS
# Git's repository-local variables as `git rev-parse --local-env-vars` lists them, GIT_CONFIG_COUNT
# and GIT_CONFIG_PARAMETERS among them (#1437); the five that redirect a write are named outright
# too, so a failed probe cannot leave them set.
# shellcheck disable=SC2046 # one variable name per word
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY $(git rev-parse --local-env-vars)
# The user's Git configuration stays out too (#502): the system files, the global one, and the ignore
# and attributes files Git reads under XDG_CONFIG_HOME whatever GIT_CONFIG_GLOBAL names.
export GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null XDG_CONFIG_HOME=/dev/null
HERE=$(cd "$(dirname "$0")" && pwd -P)
ROOT=$(cd "$HERE/.." && pwd -P)
CB="$HERE/check-bidi-controls.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/check-bidi-controls-test.XXXXXX") || exit 1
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

# expect_absent LABEL WANT_RC UNWANTED_SUBSTRING -- COMMAND...
expect_absent() {
  local label="$1" want_rc="$2" unwanted="$3" out rc
  shift 3
  [ "$1" = -- ] && shift
  out=$("$@" 2>&1)
  rc=$?
  if [ "$rc" -eq "$want_rc" ] && ! grep -qF -- "$unwanted" <<<"$out"; then
    ok "$label"
  else
    ko "$label (rc=$rc want $want_rc; unwanted /$unwanted/) -- $out"
  fi
}

# disp_path PATH: display path as check-bidi-controls.sh spells it (repo-relative under $ROOT).
disp_path() {
  case "$1" in
  "$ROOT"/*) printf '%s' "${1#"$ROOT"/}" ;;
  *) printf '%s' "$1" ;;
  esac
}

# qpath PATH: shell-quoted display path, matching shlex.quote when TMPDIR has spaces or quotes.
qpath() {
  local d
  d=$(disp_path "$1")
  case "$d" in
  *[!A-Za-z0-9_@%+=:,./-]*)
    printf "'%s'" "$(printf '%s' "$d" | sed "s/'/'\"'\"'/g")"
    ;;
  '') printf "''" ;;
  *) printf '%s' "$d" ;;
  esac
}

# gh_prop PATH: GitHub Actions property-escaped display path (for ::error/::warning file=...).
gh_prop() {
  local d
  d=$(disp_path "$1")
  printf '%s' "$d" | sed -e 's/%/%25/g' -e 's/:/%3A/g' -e 's/,/%2C/g'
}

# --- every refused bidi control code point (UTF-8 octal bytes; no literals in this file) --------

# Pairs of CODEPOINT:OCTAL_UTF8:NAME for all 9 refused bidi controls.
REFUSED_CASES=(
  'U+202A:\342\200\252:LEFT-TO-RIGHT EMBEDDING'
  'U+202B:\342\200\253:RIGHT-TO-LEFT EMBEDDING'
  'U+202C:\342\200\254:POP DIRECTIONAL FORMATTING'
  'U+202D:\342\200\255:LEFT-TO-RIGHT OVERRIDE'
  'U+202E:\342\200\256:RIGHT-TO-LEFT OVERRIDE'
  'U+2066:\342\201\246:LEFT-TO-RIGHT ISOLATE'
  'U+2067:\342\201\247:RIGHT-TO-LEFT ISOLATE'
  'U+2068:\342\201\250:FIRST STRONG ISOLATE'
  'U+2069:\342\201\251:POP DIRECTIONAL ISOLATE'
)

for entry in "${REFUSED_CASES[@]}"; do
  cp=${entry%%:*}
  rest=${entry#*:}
  oct=${rest%%:*}
  name=${rest#*:}
  probe="$TMP/bad_${cp#U+}.txt"
  # shellcheck disable=SC2059
  printf 'line one\nabc'"$oct"'xyz\n' >"$probe"
  expect "literal $cp ($name) is refused naming file, line, col and code point" \
    1 "$(qpath "$probe"):2:4: refused literal $cp ($name)" -- "$CB" "$probe"
done

# --- literal U+FFFD warns without refusing ------------------------------------------------------

printf 'first\nsecond \357\277\275 tail\n' >"$TMP/warn_fffd.txt"
expect "literal U+FFFD warns with location and exits 0" \
  0 "$(qpath "$TMP/warn_fffd.txt"):2:8: warning: literal U+FFFD (REPLACEMENT CHARACTER)" -- "$CB" "$TMP/warn_fffd.txt"
expect "...and summary reports the warning count" \
  0 '1 warning(s)' -- "$CB" "$TMP/warn_fffd.txt"
expect "...and under GitHub Actions emits a ::warning annotation" \
  0 "::warning file=$(gh_prop "$TMP/warn_fffd.txt"),line=2,col=8::" -- env GITHUB_ACTIONS=true "$CB" "$TMP/warn_fffd.txt"

# --- literal U+FFFD combined with a refused bidi control still refuses --------------------------

printf 'warn \357\277\275\nbad \342\200\256\n' >"$TMP/both.txt"
expect "literal U+FFFD beside U+202E still refuses" \
  1 "$(qpath "$TMP/both.txt"):2:5: refused literal U+202E (RIGHT-TO-LEFT OVERRIDE)" -- "$CB" "$TMP/both.txt"
expect "...while still reporting the U+FFFD warning" \
  1 "$(qpath "$TMP/both.txt"):1:6: warning: literal U+FFFD (REPLACEMENT CHARACTER)" -- "$CB" "$TMP/both.txt"

# --- escaped forms and out-of-boundary characters pass ------------------------------------------

cat >"$TMP/escaped.py" <<'EOF'
# Source-level escapes for every refused code point and U+FFFD must pass.
ALL_PY = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufffd"
BRACED = "\u{202E}"
LONG_PY = "\U0000202E"
HTML = "&#x202e;"
RAW_BYTES = b"\xe2\x80\xae\xef\xbf\xbd"
PROSE = "U+202A through U+202E, U+2066 through U+2069, and U+FFFD"
EOF
expect "escaped forms in source pass clean with zero warnings" \
  0 'clean (1 text file(s) scanned, 0 binary skipped, 0 warning(s))' -- "$CB" "$TMP/escaped.py"

# Invalid UTF-8 bytes (e.g. Latin-1 0xE9) must not fabricate a U+FFFD warning.
printf 'caf\351\n' >"$TMP/latin1.txt"
expect_absent "invalid UTF-8 bytes do not fabricate a U+FFFD warning" \
  0 'U+FFFD' -- "$CB" "$TMP/latin1.txt"

# Invalid UTF-8 earlier on the line must not hide a literal bidi control later on the line.
printf 'caf\351 \342\200\256\n' >"$TMP/latin1_and_bidi.txt"
expect "invalid UTF-8 earlier on the line does not hide a literal U+202E" \
  1 'refused literal U+202E (RIGHT-TO-LEFT OVERRIDE)' -- "$CB" "$TMP/latin1_and_bidi.txt"

# Binary file (NUL byte in first 8000 bytes) is skipped even if bytes match E2 80 AE.
printf '\211PNG\r\n\032\n\000\342\200\256' >"$TMP/blob.bin"
expect "binary file with NUL in probe window is skipped" \
  0 'clean (0 text file(s) scanned, 1 binary skipped, 0 warning(s))' -- "$CB" "$TMP/blob.bin"

# GitHub Actions error annotation on refusal.
expect "under GitHub Actions, a refusal emits ::error with file, line and col" \
  1 "::error file=$(gh_prop "$TMP/bad_202E.txt"),line=2,col=4::" -- env GITHUB_ACTIONS=true "$CB" "$TMP/bad_202E.txt"

# Shell-quoting of hostile filenames.
bad_name="$TMP/file with \$(evil)'quote.txt"
printf '\342\200\256\n' >"$bad_name"
expect "shell metacharacters in filenames are shell-quoted in diagnostics" \
  1 "$(qpath "$bad_name"):1:1: refused literal U+202E" -- "$CB" "$bad_name"

# --- repository sweep scope (--root) and fail-closed refusals -----------------------------------

mkdir -p "$TMP/not_git"
printf 'ok\n' >"$TMP/not_git/a.txt"
expect "non-git directory is refused fail-closed" \
  2 'not the root of a git work tree' -- "$CB" --root "$TMP/not_git"

REPO="$TMP/repo"
mkdir -p "$REPO/sub"
if git -C "$REPO" init -q >/dev/null 2>&1; then
  ok "scratch git repository created"
  expect "empty repo with no tracked files is refused fail-closed" \
    2 'no tracked files' -- "$CB" --root "$REPO"

  printf 'clean \\u202e\n' >"$REPO/ok.py"
  printf 'untracked \342\200\256\n' >"$REPO/scratch.py"
  ln -s scratch.py "$REPO/tracked_link.py"
  git -C "$REPO" add ok.py tracked_link.py >/dev/null 2>&1

  expect "subdirectory inside repo is not accepted as --root" \
    2 'not the root of a git work tree' -- "$CB" --root "$REPO/sub"
  expect "untracked bidi file and tracked symlink to it are out of repo sweep scope" \
    0 'clean (1 text file(s) scanned, 0 binary skipped, 0 warning(s))' -- "$CB" --root "$REPO"

  git -C "$REPO" add scratch.py >/dev/null 2>&1
  expect "staging the bidi file brings it into tracked scope and refuses it with repo-relative path" \
    1 'scratch.py:1:11: refused literal U+202E (RIGHT-TO-LEFT OVERRIDE)' -- "$CB" --root "$REPO"

  # Working-tree edits to tracked files are judged immediately (before commit).
  git -C "$REPO" rm -qf scratch.py >/dev/null 2>&1
  printf 'edited \342\201\247\n' >>"$REPO/ok.py"
  expect "unstaged edit to a tracked file is judged on disk" \
    1 'ok.py:2:8: refused literal U+2067 (RIGHT-TO-LEFT ISOLATE)' -- "$CB" --root "$REPO"
else
  ko "could not initialize scratch git repository"
fi

# Usage errors and --help.
expect "--help prints usage" 0 'Usage: check-bidi-controls.sh' -- "$CB" --help
expect "unknown option exits 2" 2 'unknown option' -- "$CB" --bogus
expect "missing explicit file exits 2" 2 'no such file' -- "$CB" "$TMP/does-not-exist.txt"

# --- the real checkout passes clean -------------------------------------------------------------

expect "the current repository tree passes check-bidi-controls.sh clean" \
  0 'check-bidi-controls.sh: clean (' -- "$CB"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

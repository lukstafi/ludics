#!/usr/bin/env bash
# Exercises scripts/preflight.sh against scratch checkouts: one defective tree per assertion the
# script carries, each with the tree that must PASS beside it. Until ludics-lite#123 these
# assertions were inline `run:` shell in the lint job, so nothing could put a defective tree in
# front of them -- the mode rule's two directions were pinned once, by hand, in a session
# transcript (ludics-lite#121), and the parse guard ran only against two files that already
# satisfied it, which is a guard that could stop guarding in silence.
#
# It ends on the pin that keeps the job and the script one set of checks: every `run:` in the lint
# job is preflight.sh or a command in its step table, and every command in that table is run
# somewhere in the workflow. A step added to one side and not the other fails here, and so does a
# lint step rewritten back into inline shell -- its `run: |` is a command word the table cannot
# hold.
#
# Usage: test-preflight.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
{
# This suite runs IN GitHub Actions as one of the lint job's steps, so GITHUB_ACTIONS is ambient
# there and absent on every box it is run from at a prompt. Preflight reads that variable to pick
# the refusal's form (a sentence, or a ::error annotation), so a control that lets it through
# passes locally and goes red only in CI (PR #275). Dropped once here, for every control below: the
# annotation form is asserted only where a control sets the variable itself, or passes --as-ci.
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
PF="$HERE/preflight.sh"
WORKFLOW="$ROOT/.github/workflows/skill-scripts.yml"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/preflight-test.XXXXXX") || exit 1
# Resolved physically: preflight computes its own root with `pwd -P`, so an unresolved $TMP and
# its idea of the same tree would be spelled differently and every path assertion below would stop
# matching -- on macOS, where /var and /tmp are symlinks into /private, silently.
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
  echo "PASS: $*"
}
ko() {
  fail=$((fail + 1))
  echo "FAIL: $*"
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

# expect_line LABEL WANT_RC WANT_LINE -- COMMAND...
# Whole-line fixed-string match for stub markers (`ran-<name>`), so a prefix guard name cannot
# match a longer guard's marker and mask a missing trigger (#1388).
expect_line() {
  local label="$1" want_rc="$2" want="$3" out rc
  shift 3
  [ "$1" = -- ] && shift
  out=$("$@" 2>&1)
  rc=$?
  if [ "$rc" -eq "$want_rc" ] && grep -Fqx -- "$want" <<<"$out"; then
    ok "$label"
  else
    ko "$label (rc=$rc want $want_rc; want line /$want/) -- $out"
  fi
}

# tree NAME: sets T to a fresh scratch checkout that passes every assertion, for a case to break
# one thing in. It carries a file under each of the three globs and one PowerShell script. A function rather than a `$(...)` so the heredocs below are
# not read inside a command substitution, where a `$(` in a body loses bash's parser.
T=
tree() {
  T="$TMP/$1"
  mkdir -p "$T/scripts" "$T/ship-pr/hooks" "$T/askill/scripts"
  printf '#!/usr/bin/env bash\ntrue\n' >"$T/scripts/ok.sh"
  printf '#!/usr/bin/env bash\ntrue\n' >"$T/ship-pr/hooks/hook.sh"
  printf '#!/usr/bin/env bash\ntrue\n' >"$T/askill/scripts/s.sh"
  printf 'Write-Host "ok"\n' >"$T/scripts/repair.ps1"
  chmod +x "$T/scripts/ok.sh" "$T/ship-pr/hooks/hook.sh" "$T/askill/scripts/s.sh"
}

# --- the file list is the scope, and an empty one is a refusal --------------------------------

tree scope
expect "globs prints the file list" 0 '*/scripts/*.sh' -- "$PF" globs
expect "...and ship-pr/hooks is in it" 0 'ship-pr/hooks/*.sh' -- "$PF" globs
expect "files expands them in the judged checkout" 0 'askill/scripts/s.sh' -- "$PF" --root "$T" files
# Repo-relative, because every refusal spells its file the same way and GitHub Actions resolves
# an annotation's `file=` against the workspace root.
files_out=$("$PF" --root "$T" files)
case $files_out in
*"$TMP"*) ko "the file list printed absolute paths: $files_out" ;;
*) ok "...and the paths are repo-relative, as an annotation's file= must be" ;;
esac
expect "steps prints the table" 0 'prompts	scripts/check-prompts.sh' -- "$PF" steps

mkdir -p "$TMP/empty/docs"
expect "a checkout the file list does not describe is a usage error, not a pass" \
  2 'stopped describing the checkout' -- "$PF" --root "$TMP/empty" syntax
# Per pattern, not merely when the whole sweep is empty: two patterns still matching would
# otherwise hide the third going away, and every step would pass over the smaller scope.
tree scope_partial
rm "$T/ship-pr/hooks/hook.sh"
expect "...and so is ONE pattern of the list matching nothing, with the others still full" \
  2 'no file matched ship-pr/hooks/*.sh' -- "$PF" --root "$T" syntax
expect "...which the mode step refuses too, rather than judging the smaller scope" \
  2 'stopped describing the checkout' -- "$PF" --root "$T" modes
expect "...and so is a missing --root" 2 'no such directory' -- "$PF" --root "$TMP/nowhere" syntax
expect "an unknown step is a usage error" 2 'no such step' -- "$PF" --root "$T" lint
expect "an unknown option is a usage error" 2 'unknown option' -- "$PF" --root "$T" --lint
expect "--help prints the header" 0 'CI'"'"'s lint job, runnable before you push' -- "$PF" --help

# --- syntax -----------------------------------------------------------------------------------

tree syntax_clean
expect "a tree that parses passes the syntax step" 0 'syntax: PASS' -- "$PF" --root "$T" syntax
tree syntax_broken
printf '#!/usr/bin/env bash\nif [ ; then\n' >"$T/scripts/broken.sh"
chmod +x "$T/scripts/broken.sh"
expect "...and a file bash cannot parse fails it" 1 'syntax: FAIL' -- "$PF" --root "$T" syntax
expect "...naming the file" 1 'scripts/broken.sh does not parse' -- "$PF" --root "$T" syntax

# A script under a skill directory and one under ship-pr/hooks are in scope too: the three globs
# are one list, and a case per glob is what keeps a narrowing of it visible here.
tree syntax_skill
printf '#!/usr/bin/env bash\nif [ ; then\n' >"$T/askill/scripts/broken.sh"
chmod +x "$T/askill/scripts/broken.sh"
expect "a broken script under a skill directory fails it" 1 'askill/scripts/broken.sh does not parse' -- "$PF" --root "$T" syntax
tree syntax_hook
printf '#!/usr/bin/env bash\nif [ ; then\n' >"$T/ship-pr/hooks/broken.sh"
chmod +x "$T/ship-pr/hooks/broken.sh"
expect "a broken hook fails it" 1 'ship-pr/hooks/broken.sh does not parse' -- "$PF" --root "$T" syntax

# A broken symlink is a path the list owes a verdict on: `-f` followed the link and dropped it,
# so the sweep went green over a file bash cannot open (round 1).
tree syntax_dangling
ln -s missing-target.sh "$T/scripts/dangling.sh"
expect "a broken symlink is in the file list, not dropped by it" 0 'scripts/dangling.sh' -- "$PF" --root "$T" files
expect "...and the syntax step refuses it rather than passing over it" 1 'syntax: FAIL' -- "$PF" --root "$T" syntax
expect "...and the mode step too, since a dangling link is not executable" \
  1 'scripts/dangling.sh is not executable' -- "$PF" --root "$T" modes
if command -v shellcheck >/dev/null 2>&1; then
  expect "...and shellcheck is handed it" 1 'shellcheck: FAIL' -- "$PF" --root "$T" shellcheck
fi

# --- the two-way mode rule --------------------------------------------------------------------

tree modes_clean
expect "an executable tree passes the mode step" 0 'modes: PASS' -- "$PF" --root "$T" modes
tree modes_dropped
chmod -x "$T/scripts/ok.sh"
expect "...a script that lost its mode bit fails it" 1 'scripts/ok.sh is not executable' -- "$PF" --root "$T" modes
tree modes_template
printf '# sourced, never executed\nHOSTS=x\n' >"$T/scripts/hosts.example.sh"
expect "a non-executable .example.sh passes, which is the exemption" 0 'modes: PASS' -- "$PF" --root "$T" modes
chmod +x "$T/scripts/hosts.example.sh"
expect "...and an executable one fails, which is the half that makes the exemption sound" \
  1 'must NOT be executable' -- "$PF" --root "$T" modes

# --- shellcheck ---------------------------------------------------------------------------------

if command -v shellcheck >/dev/null 2>&1; then
  tree sc_clean
  expect "a clean tree passes the shellcheck step" 0 'shellcheck: PASS' -- "$PF" --root "$T" shellcheck
  # SC1087, error severity: the finding that cost PR #211 a post-approval push and filed #221.
  tree sc_broken
  printf '#!/usr/bin/env bash\nfoo=bar\necho "$foo[1]"\n' >"$T/scripts/regex.sh"
  chmod +x "$T/scripts/regex.sh"
  expect "...and an error-severity finding fails it" 1 'shellcheck: FAIL' -- "$PF" --root "$T" shellcheck
  expect "...naming the file shellcheck refused" 1 'scripts/regex.sh' -- "$PF" --root "$T" shellcheck
  # The step's own line, not shellcheck's: one process per file, and the file whose status was not
  # 0 is named by preflight, as an annotation under --as-ci (#1445).
  expect_line "...in preflight's own refusal line for that file" \
    1 'preflight: scripts/regex.sh: shellcheck refused scripts/regex.sh (exit 1)' -- "$PF" --root "$T" shellcheck
  expect_line "...which is an ::error annotation on that file under --as-ci" \
    1 '::error file=scripts/regex.sh::shellcheck refused scripts/regex.sh (exit 1)' -- "$PF" --root "$T" --as-ci shellcheck
  # SC2034, warning severity: the tier the step deliberately does not judge, because it is style
  # and a few false positives on deliberately unquoted globs.
  tree sc_warning
  printf '#!/usr/bin/env bash\nunused_here=1\ntrue\n' >"$T/scripts/style.sh"
  chmod +x "$T/scripts/style.sh"
  expect "...while a warning-severity one does not, since the step is --severity=error" \
    0 'shellcheck: PASS' -- "$PF" --root "$T" shellcheck
else
  ok "SKIP: shellcheck is not installed, so its controls do not run here (CI runs them)"
fi

# One shellcheck per file under `xargs -P`, printed in file order (#1445). A stub shellcheck on
# PATH makes both halves observable without timing: the two *-meet.sh files each wait (up to 10 s)
# until both have started, so they print `stub met` only when they really ran at the same time,
# and a-meet.sh then waits (up to 10 s) for the marker b-meet.sh leaves after printing, so it
# finishes after b-meet.sh, printing `stub before-b-finished` if that wait ran out. The transcript
# must still list every file in the order `files` prints them -- a completion-order transcript has
# b before a, and a serial run has `stub alone`.
mkdir -p "$TMP/scstub"
cat >"$TMP/scstub/shellcheck" <<'STUB'
#!/bin/sh
for f in "$@"; do :; done
case $f in
*dies*)
  kill -9 "$PPID"
  exit 0
  ;;
*meet*)
  : >"$STUB_MEET/$(basename "$f")"
  n=0
  while [ "$(ls "$STUB_MEET" | wc -l)" -lt 2 ] && [ "$n" -lt 100 ]; do
    sleep 0.1
    n=$((n + 1))
  done
  if [ "$n" -lt 100 ]; then met=met; else met=alone; fi
  n=0
  case $f in
  *a-meet*)
    while [ ! -e "$STUB_MEET.b-done" ] && [ "$n" -lt 100 ]; do
      sleep 0.1
      n=$((n + 1))
    done
    # A wait that ran out is its own line, so the transcript cannot read as in order by accident.
    if [ "$met" = met ] && [ ! -e "$STUB_MEET.b-done" ]; then met=before-b-finished; fi
    ;;
  esac
  printf 'stub %s %s\n' "$met" "$f"
  case $f in *b-meet*) : >"$STUB_MEET.b-done" ;; esac
  exit 1
  ;;
*refuse*)
  printf 'stub finding in %s\n' "$f"
  exit 1
  ;;
esac
printf 'stub clean %s\n' "$f"
STUB
chmod +x "$TMP/scstub/shellcheck"
tree sc_parallel
printf '#!/usr/bin/env bash\ntrue\n' >"$T/scripts/a-meet.sh"
printf '#!/usr/bin/env bash\ntrue\n' >"$T/scripts/b-meet.sh"
sc_want=
while IFS= read -r f; do
  case $f in
  *meet*) sc_want="${sc_want}stub met $f"$'\n' ;;
  *) sc_want="${sc_want}stub clean $f"$'\n' ;;
  esac
done < <("$PF" --root "$T" files)
mkdir -p "$TMP/meet"
sc_out=$(env PATH="$TMP/scstub:$PATH" STUB_MEET="$TMP/meet" PREFLIGHT_SHELLCHECK_JOBS=2 \
  "$PF" --root "$T" shellcheck 2>&1)
sc_rc=$?
sc_got=$(grep '^stub ' <<<"$sc_out")
if [ "$sc_got"$'\n' = "$sc_want" ]; then
  ok "shellcheck runs files at the same time and prints them in file order"
else
  ko "shellcheck's per-file output is not concurrent, or not in file order -- want: $sc_want -- got: $sc_out"
fi
if [ "$sc_rc" -eq 1 ] &&
  grep -Fqx 'preflight: scripts/a-meet.sh: shellcheck refused scripts/a-meet.sh (exit 1)' <<<"$sc_out" &&
  grep -Fqx 'preflight: scripts/b-meet.sh: shellcheck refused scripts/b-meet.sh (exit 1)' <<<"$sc_out" &&
  ! grep -Fq 'scripts/ok.sh: shellcheck refused' <<<"$sc_out"; then
  ok "...failing the step and naming each refused file, and only those"
else
  ko "...the refused files are not named, or a clean one is (rc=$sc_rc) -- $sc_out"
fi
tree sc_dies
printf '#!/usr/bin/env bash\ntrue\n' >"$T/scripts/dies.sh"
expect "...and a file whose shellcheck process died before reporting a status fails it, named" \
  1 'preflight: scripts/dies.sh: shellcheck refused scripts/dies.sh (exit unknown' \
  -- env PATH="$TMP/scstub:$PATH" "$PF" --root "$T" shellcheck
# A killed worker makes xargs stop starting new ones: under one process, ok.sh (after dies.sh in
# the list) is never checked, and is named as unchecked rather than passed over or called refused.
expect_line "...and a file xargs never started fails it too, named as unchecked" \
  1 'preflight: scripts/ok.sh: shellcheck did not check scripts/ok.sh: xargs stopped before starting it' \
  -- env PATH="$TMP/scstub:$PATH" PREFLIGHT_SHELLCHECK_JOBS=1 "$PF" --root "$T" shellcheck
# A comma ends a workflow command's property, so an unescaped `file=scripts/a,b.sh` annotates
# `scripts/a`: the file property and the message are escaped the way GitHub reads them (#1504).
tree sc_comma
printf '#!/usr/bin/env bash\ntrue\n' >"$T/scripts/refuse-a,b.sh"
expect_line "...and the annotation escapes a comma in the file property" \
  1 '::error file=scripts/refuse-a%2Cb.sh::shellcheck refused scripts/refuse-a,b.sh (exit 1)' \
  -- env PATH="$TMP/scstub:$PATH" "$PF" --root "$T" --as-ci shellcheck
expect "...and a process count that is not a positive integer is refused, not guessed at" \
  1 'PREFLIGHT_SHELLCHECK_JOBS=x is not a positive integer' \
  -- env PATH="$TMP/scstub:$PATH" PREFLIGHT_SHELLCHECK_JOBS=x "$PF" --root "$T" shellcheck
# 00 is xargs's 0, which is no limit at all.
expect "...nor is 00, which xargs would read as no limit" \
  1 'PREFLIGHT_SHELLCHECK_JOBS=00 is not a positive integer' \
  -- env PATH="$TMP/scstub:$PATH" PREFLIGHT_SHELLCHECK_JOBS=00 "$PF" --root "$T" shellcheck

# --- a step whose script is not there ---------------------------------------------------------

tree external_missing
expect "an external step whose script is absent fails rather than passing over it" \
  1 'prompts: FAIL (scripts/check-prompts.sh is not there' -- "$PF" --root "$T" prompts
printf '#!/usr/bin/env bash\nexit 0\n' >"$T/scripts/check-prompts.sh"
chmod +x "$T/scripts/check-prompts.sh"
expect "...and runs it when it is" 0 'prompts: PASS' -- "$PF" --root "$T" prompts

# --- the scope inside a git work tree -----------------------------------------------------------
#
# CI judges an actions/checkout, which holds no untracked file. A scratch script an agent leaves
# in a worktree must therefore not turn the pre-push command red, and the same file must be judged
# the moment it is staged, which is when a push would carry it (round 5).

tree git_scope
if git -C "$T" init -q >/dev/null 2>&1 && git -C "$T" add -A >/dev/null 2>&1; then
  ok "the git-scope control could be built"
  expect "a tracked tree passes" 0 'syntax: PASS' -- "$PF" --root "$T" syntax
  printf '#!/usr/bin/env bash\nif [ ; then\n' >"$T/scripts/agent-scratch.sh"
  chmod +x "$T/scripts/agent-scratch.sh"
  git_files=$("$PF" --root "$T" files)
  case $git_files in
  *agent-scratch.sh*) ko "an untracked scratch script was in the file list: $git_files" ;;
  *) ok "...an untracked scratch script is not in the file list, as it is not in the push" ;;
  esac
  expect "...so the syntax step does not go red over a file CI will never see" \
    0 'syntax: PASS' -- "$PF" --root "$T" syntax
  git -C "$T" add scripts/agent-scratch.sh >/dev/null 2>&1
  expect "...and the same file staged IS judged, which is when a push would carry it" \
    1 'scripts/agent-scratch.sh does not parse' -- "$PF" --root "$T" syntax
  expect "...while outside a work tree the filesystem is the list, as the trees above rely on" \
    1 'does not parse' -- "$PF" --root "$TMP/syntax_broken" syntax
  # A scratch tree INSIDE a work tree that tracks none of it is a filesystem scope, not an empty
  # tracked one: asking git about it would filter every file away and refuse a judgeable tree.
  mkdir -p "$T/nested/scripts"
  printf '#!/usr/bin/env bash\nif [ ; then\n' >"$T/nested/scripts/inner.sh"
  chmod +x "$T/nested/scripts/inner.sh"
  mkdir -p "$T/nested/ship-pr/hooks" "$T/nested/askill/scripts"
  printf '#!/usr/bin/env bash\ntrue\n' >"$T/nested/ship-pr/hooks/hook.sh"
  printf '#!/usr/bin/env bash\ntrue\n' >"$T/nested/askill/scripts/s.sh"
  chmod +x "$T/nested/ship-pr/hooks/hook.sh" "$T/nested/askill/scripts/s.sh"
  expect "...and a scratch tree UNDER a work tree is judged, not filtered away by the repo above it" \
    1 'scripts/inner.sh does not parse' -- "$PF" --root "$T/nested" syntax
else
  ko "could not build a scratch git repository: the tracked-scope controls below would prove nothing"
fi

# --- the tree against HEAD ------------------------------------------------------------------------
#
# The steps judge the bytes on disk and a push carries HEAD: PR #835 pushed without a fix that
# passed preflight uncommitted (#841).

tree head_diff
if git -C "$T" init -q >/dev/null 2>&1 && git -C "$T" add -A >/dev/null 2>&1 &&
  git -C "$T" -c user.name=t -c user.email=t@example.invalid commit -qm base >/dev/null 2>&1; then
  ok "the HEAD-difference control could be built"
  head_out=$("$PF" --root "$T" syntax 2>&1)
  grep -qF 'head:' <<<"$head_out" && ko "a tree equal to HEAD drew a head verdict -- $head_out" \
    || ok "a tree equal to HEAD draws no head verdict"
  # The sweeps read tracked files only, so a new file they pass over is named (ludics#2184).
  printf '*.log\n' >"$T/.git/info/exclude"
  printf '# x\n' >"$T/scripts/run.log"
  head_out=$("$PF" --root "$T" syntax 2>&1)
  grep -qF 'head:' <<<"$head_out" && ko "an ignored file drew a head verdict -- $head_out" \
    || ok "...nor does an untracked file that git ignores"
  printf '# x\n' >"$T/scripts/new one.sh"
  printf '# x\n' >"$T/scripts/zz.sh"
  expect "an untracked file that is not ignored warns, naming the first, shell-quoted" \
    0 'preflight: head: WARN (scripts/new\ one.sh is untracked and not ignored (2 such file(s)' -- "$PF" --root "$T" syntax
  expect "...and the summary says so, leaving the exit status alone" \
    0 '1 passed, 0 failed, 0 skipped; warned: head' -- "$PF" --root "$T" syntax
  expect "...under --as-ci as well" \
    0 '1 passed, 0 failed, 0 skipped; warned: head' -- "$PF" --as-ci --root "$T" syntax
  printf '# edited\n' >>"$T/scripts/ok.sh"
  head_out=$("$PF" --root "$T" syntax 2>&1)
  [ "$(grep -cF 'preflight: head: WARN (' <<<"$head_out")" = 2 ] &&
    grep -qx 'preflight: 1 passed, 0 failed, 0 skipped; warned: head' <<<"$head_out" \
    && ok "...beside an uncommitted edit, each has its line and the summary names head once" \
    || ko "an untracked file beside an uncommitted edit -- $head_out"
  git -C "$T" checkout -q -- scripts/ok.sh
  rm "$T/scripts/new one.sh"
  # A TMPDIR in the judged tree: the scratch of --jobs is no file of the caller's.
  expect "...and with TMPDIR in the tree, --jobs names the caller's file, not its own scratch" \
    0 'head: WARN (scripts/zz.sh is untracked and not ignored (1 such file(s)' -- env TMPDIR="$T" "$PF" --root "$T" --jobs 2 syntax modes
  rm "$T/scripts/zz.sh"
  expect_line "...nor warns when there is none" \
    0 'preflight: 2 passed, 0 failed, 0 skipped' -- env TMPDIR="$T" "$PF" --root "$T" --jobs 2 syntax modes
  printf '# edited\n' >>"$T/scripts/ok.sh"
  expect "an uncommitted edit to a tracked file warns, naming it" \
    0 'head: WARN (scripts/ok.sh differs from HEAD' -- "$PF" --root "$T" syntax
  expect "...and the summary says so, leaving the exit status alone" \
    0 '1 passed, 0 failed, 0 skipped; warned: head' -- "$PF" --root "$T" syntax
  git -C "$T" add scripts/ok.sh
  expect "...staged, it still warns: the index is not HEAD" \
    0 'head: WARN (scripts/ok.sh differs from HEAD' -- "$PF" --root "$T" syntax
  expect "...and --as-ci refuses it, as an annotation on the file" \
    1 '::error file=scripts/ok.sh::scripts/ok.sh differs from HEAD' -- "$PF" --as-ci --root "$T" syntax
  expect "...counted as a failure beside the step that passed" \
    1 '1 passed, 1 failed' -- "$PF" --as-ci --root "$T" syntax
  git -C "$T" -c user.name=t -c user.email=t@example.invalid commit -qm edit >/dev/null 2>&1
  expect "...and committed, --as-ci passes" 0 '1 passed, 0 failed' -- "$PF" --as-ci --root "$T" syntax
else
  ko "could not build a scratch git repository: the HEAD-difference controls would prove nothing"
fi

# --- a step in the table with nothing behind it -------------------------------------------------
#
# The negative control needs a table entry that no arm implements, which only a patched copy of
# the script can have. `case` matching nothing exits 0, so without the default arm this prints
# PASS over an assertion that never ran.

mkdir -p "$TMP/handler/scripts"
PATCH_ADD="  'nosuchhandler:-'" awk '
  { print }
  $0 ~ /^  .syntax:-.$/ { print ENVIRON["PATCH_ADD"] }
' "$PF" >"$TMP/handler/scripts/preflight.sh"
chmod +x "$TMP/handler/scripts/preflight.sh"
PATCHED="$TMP/handler/scripts/preflight.sh"
tree handler
if grep -q "nosuchhandler" "$PATCHED"; then
  ok "the unimplemented-step control could be built"
  expect "a step the table names and nothing implements is a failure, not a PASS" \
    1 'no assertion here implements it' -- "$PATCHED" --root "$T" nosuchhandler
  expect "...while the same patched copy still passes a step that has an arm" \
    0 'syntax: PASS' -- "$PATCHED" --root "$T" syntax
else
  ko "could not patch a table entry into a copy of preflight.sh: the control below would prove nothing"
fi

# --- a table that does not mean what it says ----------------------------------------------------
#
# Both need a patched copy, since the real table is correct: a name used twice would run one
# command in place of the other, and a name that is also a query word would be answered by the
# query and never run -- each of them invisible to the workflow pin, which reads the table.

patch_table() { # patch_table <name> <entry line>: a copy of preflight.sh with one entry added
  mkdir -p "$TMP/$1/scripts"
  PATCH_ADD="$2" awk '
    { print }
    $0 ~ /^  .modes:-.$/ { print ENVIRON["PATCH_ADD"] }
  ' "$PF" >"$TMP/$1/scripts/preflight.sh"
  chmod +x "$TMP/$1/scripts/preflight.sh"
  grep -Fq -- "$2" "$TMP/$1/scripts/preflight.sh"
}

if patch_table dup "  'syntax:-'"; then
  expect "a step table naming one step twice is refused before anything is judged" \
    2 "names 'syntax' twice" -- "$TMP/dup/scripts/preflight.sh" steps
else
  ko "could not patch a duplicate entry into a copy of preflight.sh"
fi
if patch_table query "  'files:-'"; then
  expect "...and so is a step named after a read-only query word, which would answer instead of it" \
    2 "which is a read-only query word" -- "$TMP/query/scripts/preflight.sh" files
else
  ko "could not patch a query-word entry into a copy of preflight.sh"
fi
expect "...while the real table passes that validation on every invocation" \
  0 'syntax' -- "$PF" steps

# --- the missing-tool rule --------------------------------------------------------------------
#
# PATH is emptied rather than shellcheck hidden: with --root given, the step needs no external
# command at all before it looks for its tool, so an empty PATH is exactly "the tool is absent".
# The script is handed to $BASH by path for the same reason -- `#!/usr/bin/env bash` would itself
# need a PATH to find bash.

tree tools
expect "a missing tool is a named SKIP, not a failure" \
  0 'shellcheck: SKIP (shellcheck not found' -- env PATH="$TMP/nobin" "${BASH:-/bin/bash}" "$PF" --root "$T" shellcheck
expect "...and the run's exit status is still clean" \
  0 '0 failed, 1 skipped (shellcheck)' -- env PATH="$TMP/nobin" "${BASH:-/bin/bash}" "$PF" --root "$T" shellcheck
expect "...while --require-tools, which CI passes, makes it a failure" \
  1 'shellcheck: FAIL (shellcheck not found' -- env PATH="$TMP/nobin" "${BASH:-/bin/bash}" "$PF" --root "$T" --require-tools shellcheck

# --- the jq version ---------------------------------------------------------------------------
#
# A shim per answer, first on PATH, so the step is judged on what `jq --version` says rather than on
# whichever jq this box has. The step is the fleet's minor and nothing else (ludics-lite#508).

jq_shim() { # jq_shim <version line>: a jq on $TMP/jqshim that answers --version with it
  mkdir -p "$TMP/jqshim"
  printf '#!/bin/sh\nprintf "%%s\\n" %s\n' "'$1'" >"$TMP/jqshim/jq"
  chmod +x "$TMP/jqshim/jq"
}
tree jq
jq_shim jq-1.8.2
expect "a 1.8 jq passes the jq-version step" 0 'jq-version: PASS' \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" jq-version
expect "...and the step says which jq it found and where" 0 "jq-version: jq-1.8.2 at $TMP/jqshim/jq" \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" jq-version
jq_shim jq-1.7.1-apple
expect "another minor is a named WARN that leaves the exit status alone" 0 "jq-version: WARN ($TMP/jqshim/jq says 'jq-1.7.1-apple'" \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" jq-version
expect "...counted as passed, and named again in the summary" 0 '1 passed, 0 failed, 0 skipped; warned: jq-version' \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" jq-version
expect "...while under --require-tools, which CI passes, it is a failure" 1 'jq-version: FAIL' \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" --require-tools jq-version
jq_shim jq-1.80
expect "the minor is matched whole: jq-1.80 is not 1.8" 0 'warned: jq-version' \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" jq-version
# A native jq.exe ends its --version line CRLF (ludics-lite#335).
printf '#!/bin/sh\nprintf "jq-1.8.1\\r\\n"\n' >"$TMP/jqshim/jq"
expect "...and a CRLF line from a native jq.exe is read as its version" 0 'jq-version: PASS' \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" --require-tools jq-version
expect "no jq at all is a named SKIP, under the missing-tool rule" 0 'jq-version: SKIP (jq not found' \
  -- env PATH="$TMP/nobin" "${BASH:-/bin/bash}" "$PF" --root "$T" jq-version
# The pins the check exists to agree with: the patch CI installs and the patch the Linux installer
# installs are both ones it accepts, so moving either pin off the minor fails here, not on a box.
ci_jq=$(sed -n 's/^ *version=\([0-9][0-9.]*\)$/\1/p' "$ROOT/.github/actions/setup-jq/action.yml")
installer_jq=$(sed -n 's/^JQ_VERSION=\([0-9][0-9.]*\)$/\1/p' "$HERE/install-linux.sh")
for pinned in "ci:$ci_jq" "installer:$installer_jq"; do
  if [ -z "${pinned#*:}" ]; then
    ko "no jq version pin read for ${pinned%%:*}: the file no longer spells it as this suite expects"
    continue
  fi
  jq_shim "jq-${pinned#*:}"
  expect "the ${pinned%%:*} pin, jq-${pinned#*:}, is one the jq-version step accepts" 0 'jq-version: PASS' \
    -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" --require-tools jq-version
done

# --- powershell ---------------------------------------------------------------------------------
#
# A shim first, so the step's invocation and its exit status are judged on a box with no pwsh --
# every fleet mac. The real parse, including the empty-glob refusal, runs under the `command -v`
# below, which is true on both CI images.
mkdir -p "$TMP/shim"
printf '#!/usr/bin/env bash\nexit 0\n' >"$TMP/shim/pwsh"
chmod +x "$TMP/shim/pwsh"
tree ps_shim
expect "the powershell step passes when the parser does" 0 'powershell: PASS' \
  -- env PATH="$TMP/shim:$PATH" "$PF" --root "$T" powershell
printf '#!/usr/bin/env bash\nexit 1\n' >"$TMP/shim/pwsh"
expect "...and fails when it does not, rather than swallowing its status" 1 'powershell: FAIL' \
  -- env PATH="$TMP/shim:$PATH" "$PF" --root "$T" powershell

if command -v pwsh >/dev/null 2>&1; then
  tree ps_clean
  expect "a .ps1 that parses passes the powershell step" 0 'powershell: PASS' -- "$PF" --root "$T" powershell
  tree ps_broken
  printf 'if ($true {\n' >"$T/scripts/repair.ps1"
  expect "...a .ps1 that does not parse fails it" 1 'powershell: FAIL' -- "$PF" --root "$T" powershell
  tree ps_none
  rm "$T/scripts/repair.ps1"
  expect "...and a glob matching no .ps1 at all is a failure, not a green parse of nothing" \
    1 'judging nothing' -- "$PF" --root "$T" powershell
else
  ok "SKIP: pwsh is not installed, so the real parse controls do not run here (CI runs them)"
fi

# --- the run: every step runs, and the summary counts them ------------------------------------

tree summary_clean
expect "a multi-step run reports every step" 0 '2 passed, 0 failed, 0 skipped' \
  -- "$PF" --root "$T" syntax modes
tree summary_two_bad
printf '#!/usr/bin/env bash\nif [ ; then\n' >"$T/scripts/broken.sh"
chmod +x "$T/scripts/broken.sh"
chmod -x "$T/scripts/ok.sh"
expect "...and a failing step does not stop the ones after it, as CI's if:!cancelled() does not" \
  1 '0 passed, 2 failed' -- "$PF" --root "$T" syntax modes

# --- --jobs: the same run, side by side (ludics#2124) -------------------------------------------
#
# jtree: a tree whose steps cover each verdict: `modes` red, `powershell` skipped where pwsh is
# absent, `jq-version` a warning (the shim), and two script steps that pass only while the other runs.
has_line() { grep -Fqx -- "$1" <<<"$2"; }
jtree() {
  tree "$1"
  chmod -x "$T/scripts/ok.sh"
  local pair
  for pair in "check-jq-shapes b" "check-scratch-dirs a"; do
    printf '#!/usr/bin/env bash\necho "ran-%s in $TMPDIR"; echo "err-%s" >&2\n: >met.%s\nfor i in {1..100}; do [ ! -e met.%s ] || exit 0; sleep 0.1; done\nexit 1\n' \
      "${pair% *}" "${pair% *}" "$(tr ab ba <<<"${pair#* }")" "${pair#* }" >"$T/scripts/${pair% *}.sh"
    chmod +x "$T/scripts/${pair% *}.sh"
  done
}
# Under Bash 3.2 on macOS a start under job control can print this one line: the child's setpgid lost to its
# parent's, which had already put it in that same group (#780). Nothing else is dropped.
without_setpgid_race() {
  sed '/^\/.*\/[a-z-]*\.sh: child setpgid (\([0-9][0-9]*\) to \1): Operation not permitted$/d'
}
raced='/x y/run-suites.sh: child setpgid (71 to 71): Operation not permitted'
others="${raced/71 to/7 to}"$'\n'"${raced/setpgid/tcsetpgrp}"$'\n'"$raced, and more"
[ "$(without_setpgid_race <<<"$raced"$'\n'"$others")" = "$others" ] \
  && ok "the setpgid line of a lost race is dropped, and no line like it" \
  || ko "the setpgid filter left: $(without_setpgid_race <<<"$raced"$'\n'"$others")"
jtree jobs_pair
jq_shim jq-1.7.1
jobs_steps=(modes syntax jq-shapes scratch-dirs jq-version)
side=$(PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" --jobs 5 "${jobs_steps[@]}" 2>/dev/null)
side_rc=$?
[ "$side_rc" -eq 1 ] && has_line 'preflight: 4 passed, 1 failed, 0 skipped; warned: jq-version' "$side" \
  && ok "--jobs runs steps side by side: two that wait for each other pass, and the red and the warning are counted" \
  || ko "--jobs 5: exit $side_rc -- $side"
has_line 'err-check-jq-shapes' "$side" && [ "$(sed -n 's/^ran-.* in //p' <<<"$side" | sort -u | grep -c .)" = 2 ] \
  && ok "...with the stderr of each kept in its place, and a TMPDIR each" \
  || ko "--jobs 5 lost a step's stderr or shared a TMPDIR -- $side"
# The flags are left in place, so the serial run's pair passes too; its TMPDIR is this suite's.
serial=$(PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" "${jobs_steps[@]}" 2>&1)
serial_rc=$?
[ "$serial_rc" -eq "$side_rc" ] && [ "$(sed 's/ in .*//' <<<"$serial")" = "$(without_setpgid_race <<<"$side" | sed 's/ in .*//')" ] \
  && ok "...and its output is the serial run's, in the serial order" \
  || ko "--jobs 5 and the serial run differ: exit $side_rc and $serial_rc -- $side -- $serial"
# PATH without the tool: the two verdicts a step hands back under --jobs beside a pass and a failure.
if [ -x /usr/bin/env ] && ! PATH=/usr/bin:/bin command -v pwsh >/dev/null; then
  expect "a skipped step under --jobs is a skip, named in the summary" 0 '1 passed, 0 failed, 1 skipped (powershell)' \
    -- env PATH=/usr/bin:/bin "$PF" --root "$T" --jobs 2 syntax powershell
  expect "...and --require-tools reaches it" 1 'powershell: FAIL (pwsh not found, and --require-tools was given)' \
    -- env PATH=/usr/bin:/bin "$PF" --root "$T" --require-tools --jobs 2 syntax powershell
else
  ok "SKIP: pwsh is on the system PATH, so the skip under --jobs is not exercised here"
fi
expect "...and --as-ci does too" 1 '::error file=scripts/ok.sh::' -- "$PF" --root "$T" --as-ci --jobs 2 syntax modes
# A shell cannot trap a signal it was started with ignored. Held to the serial run, since this suite
# may itself have been started so.
tree jobs_int
printf '#!/usr/bin/env bash\ntrap "exit 0" INT\nkill -INT $$\necho "INT is ignored"\nexit 1\n' >"$T/scripts/check-jq-shapes.sh"
chmod +x "$T/scripts/check-jq-shapes.sh"
serial=$("$PF" --root "$T" jq-shapes 2>&1)
side=$("$PF" --root "$T" --jobs 2 jq-shapes 2>&1 | without_setpgid_race)
[ "$side" = "$serial" ] && ok "a step under --jobs can trap INT as it can in the serial run" \
  || ko "INT under --jobs: $side -- serially: $serial"
tree jobs_scope
rm "$T"/askill/scripts/*.sh
printf '#!/usr/bin/env bash\necho ran-jq-shapes\n' >"$T/scripts/check-jq-shapes.sh"
chmod +x "$T/scripts/check-jq-shapes.sh"
expect "a scope that describes nothing is exit 2 under --jobs as well" 2 'syntax: FAIL (exit 2)' \
  -- "$PF" --root "$T" --jobs 2 syntax jq-shapes
expect "...and the other steps still run" 2 'ran-jq-shapes' -- "$PF" --root "$T" --jobs 2 syntax jq-shapes
# A signal to this command alone, while one step runs and one waits its turn: with N at 2, `modes`
# is third.
tree jobs_signal
printf '#!/usr/bin/env bash\necho $$ >"%s"\nsleep 300\n' "$TMP/hung.pid" >"$T/scripts/check-jq-shapes.sh"
printf '#!/usr/bin/env bash\nsleep 300\n' >"$T/scripts/check-scratch-dirs.sh"
chmod +x "$T"/scripts/check-*.sh
mkdir "$TMP/jobs_tmp"
TMPDIR="$TMP/jobs_tmp" "$PF" --root "$T" --jobs 2 jq-shapes scratch-dirs modes >"$TMP/signal.out" 2>&1 &
signalled=$!
for ((i = 0; i < 200; i++)); do [ ! -s "$TMP/hung.pid" ] || break; sleep 0.1; done
kill -TERM "$signalled"
wait "$signalled"
signal_rc=$?
[ "$signal_rc" -eq 130 ] && ! kill -0 "$(cat "$TMP/hung.pid")" 2>/dev/null &&
  has_line 'preflight: modes: FAIL (it never ran)' "$(cat "$TMP/signal.out")" &&
  has_line 'preflight: 0 passed, 3 failed, 0 skipped' "$(cat "$TMP/signal.out")" \
  && ok "a signal ends the steps that run, fails those that never did and exits 130" \
  || ko "a TERM under --jobs: exit $signal_rc -- $(cat "$TMP/signal.out")"
[ -z "$(ls -A "$TMP/jobs_tmp")" ] && ok "...leaving no scratch behind" \
  || ko "--jobs left scratch behind: $(ls -A "$TMP/jobs_tmp")"
# A signal once every step has ended: an exported printf sends it as the summary is printed.
tree jobs_late_signal
(
  printf() {
    case "${2:-}" in *' passed, '*) kill -TERM $$ ;; esac
    builtin printf "$@"
  }
  export -f printf
  exec "$PF" --root "$T" --jobs 2 syntax modes
) >"$TMP/late.out" 2>&1
rc=$?
out=$(cat "$TMP/late.out")
[ "$rc" -eq 130 ] && has_line 'preflight: 2 passed, 0 failed, 0 skipped' "$out" \
  && ok "a signal as the summary prints is exit 130 as well" \
  || ko "a TERM at the summary: exit $rc -- $out"

# --- the script rewritten in place during a run (ludics#2184) -----------------------------------
#
# midrun NAME [plain]: a run of a copy of preflight.sh whose first step rewrites that copy, once,
# through its inode. The rewrite puts a comment of exactly the length that moves `passed=0` to the
# offset where a shell with no brace group comes back after its steps, so that shell runs them all
# again; `plain` strips the group, and is the control. test-check-parse-guards.sh rewrites
# the script under --help; this is a run with steps.
midrun() {
  local copy="$TMP/$1/scripts/preflight.sh" shift_by
  tree "$1"
  chmod -x "$T/scripts/ok.sh"
  if [ "${2:-}" = plain ]; then sed -e '/^{$/d' -e '$d' "$PF" >"$copy"; else cat "$PF" >"$copy"; fi
  shift_by=$(sed -n '/^passed=0$/,/^if \[ -n "\$skipped_names" \]; then$/p' "$copy" | sed '$d' | wc -c)
  { head -n 1 "$copy"; printf '#%*s\n' "$((shift_by - 2))" ''; tail -n +2 "$copy"; } >"$T/rewritten"
  printf '#!/usr/bin/env bash\n[ ! -e rewritten ] || { cat rewritten >scripts/preflight.sh && rm rewritten; }\n' \
    >"$T/scripts/check-jq-shapes.sh"
  chmod +x "$copy" "$T/scripts/check-jq-shapes.sh"
  midrun_out=$("$copy" --root "$T" jq-shapes modes 2>&1)
  midrun_rc=$?
  midrun_sets=$(grep -c '^preflight: jq-shapes: PASS$' <<<"$midrun_out")
}
midrun midrun_group
# The rewrite is spent, so this run of the same copy is the one with no edit in it.
midrun_want=$("$T/scripts/preflight.sh" --root "$T" jq-shapes modes 2>&1)
[ ! -e "$T/rewritten" ] && [ "$midrun_rc" -eq 1 ] && [ "$midrun_sets" -eq 1 ] && [ "$midrun_out" = "$midrun_want" ] \
  && ok "rewritten in place during a run, the script prints one set of results and exits as they say" \
  || ko "a rewrite during a run: exit $midrun_rc, $midrun_sets set(s) of results -- $midrun_out"
midrun midrun_plain plain
[ ! -e "$T/rewritten" ] && [ "$midrun_sets" -gt 1 ] \
  && ok "...while without the group the same rewrite runs the steps again" \
  || ko "negative control: without the group, exit $midrun_rc, $midrun_sets set(s) -- $midrun_out"
# Under --jobs the steps are new processes. Here the first git call and the first mktemp, both before
# any step starts, each leave a whole script whose `modes` step fails.
tree midrun_jobs
mkdir -p "$TMP/midrun_jobs_bin" "$TMP/midrun_shims"
cp "$PF" "$HERE/run-suites.sh" "$TMP/midrun_jobs_bin/"
sed 's/^step_modes() {$/step_modes() { return 9;/' "$PF" >"$TMP/midrun_jobs_bin/revised"
for tool in git mktemp; do
  printf '#!/usr/bin/env bash\ncat "%s" >"%s"\n: >"%s"\nexec "%s" "$@"\n' "$TMP/midrun_jobs_bin/revised" \
    "$TMP/midrun_jobs_bin/preflight.sh" "$TMP/midrun_jobs_bin/met.$tool" "$(command -v "$tool")" >"$TMP/midrun_shims/$tool"
  chmod +x "$TMP/midrun_shims/$tool"
done
expect "...and --jobs steps that start after the rewrite still run the script the run began with" \
  0 '2 passed, 0 failed, 0 skipped' -- env PATH="$TMP/midrun_shims:$PATH" "$TMP/midrun_jobs_bin/preflight.sh" --root "$T" --jobs 2 syntax modes
[ -e "$TMP/midrun_jobs_bin/met.git" ] && [ -e "$TMP/midrun_jobs_bin/met.mktemp" ] \
  && ok "...which was rewritten at its first git call and at its first mktemp" \
  || ko "the --jobs run called no git or no mktemp shim, so the case above proves nothing"
expect "...by a revision that fails" 1 'modes: FAIL (exit 9)' -- "$TMP/midrun_jobs_bin/preflight.sh" --root "$T" --jobs 2 syntax modes

for bad in 0 2x 08 '' 1000; do
  expect "--jobs $(printf '%q' "$bad") is refused" 2 '--jobs takes a whole number from 1 to 999' -- "$PF" --root "$T" --jobs "$bad" syntax
done

# A --jobs run that began with an older script starts its later steps as `<script> --root <tree>
# [--require-tools] --one-step <step>`, from the script as it then is, and reads run_step's status.
expect "--one-step takes one step" 2 '--one-step needs exactly one' -- "$PF" --root "$T" --one-step syntax modes
tree one_step
chmod -x "$T/scripts/ok.sh"
jq_shim jq-1.7.1
expect "...and hands back that step's own verdict: a pass" 0 'syntax: PASS' -- "$PF" --root "$T" --one-step syntax
expect "...a failure" 1 'modes: FAIL (exit 1)' -- "$PF" --root "$T" --one-step modes
expect "...a warning" 4 'jq-version: WARN' -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" --one-step jq-version
expect "...which --require-tools makes a failure" 1 'jq-version: FAIL' \
  -- env PATH="$TMP/jqshim:$PATH" "$PF" --root "$T" --require-tools --one-step jq-version

# --- the refusal's two spellings ---------------------------------------------------------------

tree annotation
chmod -x "$T/scripts/ok.sh"
# The bare calls here see GITHUB_ACTIONS absent because the suite unsets it at the top of the
# brace group (this control read the ambient variable in PR #275 and went red only in CI). The
# annotation form is asserted twice: once with the variable set by the control itself, and once
# through --as-ci, the local spelling of that environment, so it is the flag and not the box that
# flips the form.
expect "a refusal reads as a sentence outside CI" 1 'preflight: scripts/ok.sh: scripts/ok.sh is not executable' \
  -- "$PF" --root "$T" modes
expect "...and as an annotation on the file's line under GitHub Actions" \
  1 '::error file=scripts/ok.sh::' -- env GITHUB_ACTIONS=true "$PF" --root "$T" modes
expect "...and --as-ci flips it to the annotation with the variable absent from the environment" \
  1 '::error file=scripts/ok.sh::' -- "$PF" --as-ci --root "$T" modes
expect "...without changing the verdict, which is still the failing step" \
  1 '0 passed, 1 failed' -- "$PF" --as-ci --root "$T" modes

# --- the pin: the lint job and the step table are one set of checks ---------------------------
#
# THE READER these six share, so they cannot disagree about what the workflow says. What it
# answers is one question -- is THIS step an invocation of THIS command that a failure of the
# command would fail the job over? -- and eight rounds of this review went into the ways a step
# can look like one without being one. Three rules carry all of them:
#
#   1. A STEP IS DECIDED WHOLE, at its boundary, not at its `run:` line. A YAML mapping is
#      unordered, so `run:` above `continue-on-error: true` is the same step as the other way
#      round, and a reader that emitted at the run line called the first one live (round 12).
#   2. WHAT A PINNED STEP MAY CARRY IS AN ALLOW-LIST -- `name:`, `run:`, `id:`, and an `if:` that
#      is `${{ !cancelled() }}` -- and a job may carry `name:`, `runs-on:`, `timeout-minutes:`
#      and that same `if:`. Rounds 6 to 12 each named one more key that neuters a step or a job
#      (`continue-on-error:`, `shell: bash -n {0}`, `working-directory:`, `env:`, `needs:`, a
#      `defaults:` block setting the shell), and that supply is not exhausted while Actions grows
#      keys. Inverting the rule closes the class by construction; a step or job that legitimately
#      needs another key gets a loud refusal here, which is one deliberate line to answer.
#   3. A KEY IS FOUND BY INDEX AND BY PLACE. `run:`, `if:` and the rest may each open a step
#      behind the list dash (`- run: x`), which is valid YAML this workflow already uses (round
#      9); and a `run:` key is only a command when it stands in the `steps:` list of a job, so a
#      job output or an environment value spelled `run: scripts/check-prompts.sh` is not a check
#      anyone runs (round 12).
#
# A BARE invocation additionally has nothing after the command word. That rule was three rounds
# of failure-handler grammar (`|| { ...; exit 1; }` by substring, then anchored, then defeated by
# `|| { echo exit 1; }`) before the tolerance was removed outright: every command in the step
# table already has a plain line somewhere -- the lint job runs each of its checks bare, and the
# prompt hygiene job runs check-prompts.sh bare -- so the grammar was buying nothing.
WORKFLOW_AWK='
  function rest(n,   i, t) {
    t = ""
    for (i = n; i <= NF; i++) t = t (t == "" ? "" : " ") $i
    return t
  }
  function open_cond(c) {
    return (c == "" || c ~ /^\$\{\{[ ]*![ ]*cancelled\(\)[ ]*\}\}$/)
  }
  function live() { return (wok && jok && sok) }
  function flush() {
    if (scmd != "" || suses != "") emit()
    scmd = ""; sargs = ""; stail = 0; suses = ""; sok = 1
  }
  BEGIN { wok = 1; jok = 0; sok = 1 }
  /^[[:space:]]*$/ { next }
  /^[[:space:]]*#/ { next }
  /^defaults:/ { wok = 0; next }
  /^[A-Za-z]/ { next }
  /^  [A-Za-z0-9_-]+:[[:space:]]*$/ { flush(); job = $0; jok = 1; in_steps = 0; next }
  /^    [A-Za-z]/ {
    flush()
    if ($1 == "steps:") { in_steps = 1; next }
    in_steps = 0
    if ($1 == "if:") { if (!open_cond(rest(2))) jok = 0 }
    else if ($1 == "name:" || $1 == "runs-on:" || $1 == "timeout-minutes:") { }
    else jok = 0
    next
  }
  !in_steps { next }
  /^      - / { flush() }
  {
    a = ($1 == "-" ? 2 : 1)
    k = $a
    if (k == "run:") { scmd = $(a + 1); sargs = rest(a + 2); stail = (NF > a + 1) }
    else if (k == "uses:") { suses = $(a + 1) }
    else if (k == "if:") { if (!open_cond(rest(a + 1))) sok = 0 }
    else if (k == "name:" || k == "id:") { }
    else sok = 0
  }
  END { flush() }
'

# The command word of every LIVE, BARE invocation anywhere in the workflow. The table deliberately
# accepts one from any job -- check-prompts.sh is satisfied by the prompt hygiene job, the only
# check a prompt-only head gets -- so this reads every job rather than the lint job alone.
workflow_bare_commands() {
  awk "$WORKFLOW_AWK"'
    function emit() { if (scmd != "" && !stail && live()) print scmd }
  ' "$WORKFLOW"
}

# Every command a job runs, live or not, for the pin that asks whether preflight runs it too.
job_run_commands() { # job_run_commands <job>
  awk -v want="  $1:" "$WORKFLOW_AWK"'
    function emit() { if (scmd != "" && job == want) print scmd }
  ' "$WORKFLOW"
}

# Every lint step whose command is pinned and whose step or job can stop it failing the job.
# Dropping it from the bare list above would be enough for correctness; it is reported by name so
# a disabled pinned step says so rather than reading as a missing one.
lint_disabled_runs() {
  awk "$WORKFLOW_AWK"'
    function emit() { if (scmd != "" && job == "  lint:" && !live()) print scmd }
  ' "$WORKFLOW"
}

# Every `uses:` step of the lint job that is not the checkout or the pinned jq. A check added to CI
# as an action is a blocking assertion preflight cannot run, and the parity this PR claims would
# fail quietly rather than here (round 12). The two exempt by exact name set the job up rather than
# judge the checkout: setup-jq puts the fleet's jq on PATH for the jq-version step, which IS a
# preflight step and is pinned like the others (ludics-lite#508).
lint_uses_steps() {
  awk "$WORKFLOW_AWK"'
    function emit() {
      if (suses != "" && job == "  lint:" && suses !~ /^actions\/checkout@/ \
        && suses != "./.github/actions/setup-jq") print suses
    }
  ' "$WORKFLOW"
}

# The STEP NAMES the lint job passes to preflight.sh, `*` for an invocation that names none and so
# runs them all. Reading only the command word would exempt every preflight line unconditionally:
# a mode-bit step rewritten to a second `syntax` invocation would leave the mode rule unrun in CI
# while the pin stayed green (round 1).
lint_preflight_steps() {
  awk "$WORKFLOW_AWK"'
    function emit(   n, w, i, named) {
      if (scmd != "scripts/preflight.sh" || job != "  lint:") return
      # An invocation that asserts nothing about THIS checkout covers no step: `--help` prints
      # the manual and exits 0 (round 2), and `--root <dir>` judges some other tree while the
      # checkout goes unchecked (round 12). Either way the missing-step pin must fire.
      n = split(sargs, w, / /)
      for (i = 1; i <= n; i++) if (w[i] == "-h" || w[i] == "--help" || w[i] == "--root") return
      named = 0
      for (i = 1; i <= n; i++) { if (w[i] ~ /^-/) continue; print w[i]; named = 1 }
      if (!named) print "*"
    }
  ' "$WORKFLOW"
}

# The steps the lint job invokes WITHOUT --require-tools. A step with an interpreter that CI does
# not demand is one a runner losing that interpreter turns into a SKIP and a green job -- the
# fail-closed half of this PR's own promise, dropped by deleting one word from a run line.
lint_preflight_unguarded() {
  awk "$WORKFLOW_AWK"'
    function emit(   n, w, i, named) {
      if (scmd != "scripts/preflight.sh" || job != "  lint:") return
      n = split(sargs, w, / /)
      for (i = 1; i <= n; i++) {
        if (w[i] == "-h" || w[i] == "--help" || w[i] == "--root") return
        if (w[i] == "--require-tools") return
      }
      named = 0
      for (i = 1; i <= n; i++) { if (w[i] ~ /^-/) continue; print w[i]; named = 1 }
      if (!named) print "*"
    }
  ' "$WORKFLOW"
}

# No exemption: this suite is a table entry of its own since round 7, so the pin below reads it
# like any other check. What keeps preflight running this suite from starting a third copy is the
# recursion guard in run_step, probed below.

table_commands=$("$PF" steps | awk -F'\t' '$2 != "-" { print $2 }')
# The steps preflight implements itself: these have no script for the reader above to find, so
# they are pinned by the name the lint job passes.
table_internal=$("$PF" steps | awk -F'\t' '$2 == "-" { print $1 }')
table_names=$("$PF" steps | awk -F'\t' '{ print $1 }')
# The steps that need an interpreter, which is what CI must demand with --require-tools.
table_tooled=$("$PF" steps | awk -F'\t' '$3 != "" { print $1 }')
lint_commands=$(job_run_commands lint)
bare_run_commands=$(workflow_bare_commands)

[ -n "$lint_commands" ] && ok "the lint job's run: lines can be read" \
  || ko "no run: lines found in the lint job -- the pin below would pass over nothing"
[ -n "$table_commands" ] && ok "the step table names external commands" \
  || ko "preflight.sh steps named no external command -- the pin below would pass over nothing"

unpinned=
while IFS= read -r cmd; do
  [ -n "$cmd" ] || continue
  [ "$cmd" = scripts/preflight.sh ] && continue
  grep -Fqx -- "$cmd" <<<"$table_commands" || unpinned="$unpinned $cmd"
done <<EOF
$lint_commands
EOF
[ -z "$unpinned" ] \
  && ok "every check the lint job runs is one preflight.sh runs too" \
  || ko "the lint job runs what preflight.sh does not:$unpinned"

unrun=
while IFS= read -r cmd; do
  [ -n "$cmd" ] || continue
  grep -Fqx -- "$cmd" <<<"$bare_run_commands" || unrun="$unrun $cmd"
done <<EOF
$table_commands
EOF
[ -z "$unrun" ] \
  && ok "...and every check preflight.sh runs is one the workflow runs too, with no argument to neuter it" \
  || ko "preflight.sh runs what no workflow step runs bare:$unrun"
[ -n "$bare_run_commands" ] && ok "the workflow's bare invocations can be read" \
  || ko "no bare run: invocation found in the workflow -- the pin above would pass over nothing"

action_checks=$(lint_uses_steps)
[ -z "$action_checks" ] \
  && ok "...and the lint job runs no check as an action, which preflight could not run at all" \
  || ko "the lint job runs a check preflight cannot:$action_checks"

disabled=$(lint_disabled_runs)
[ -z "$disabled" ] \
  && ok "...and no pinned check carries an attribute that stops it failing the job" \
  || ko "a lint step the pin reads is skippable or non-blocking:$disabled"

# The same validation on the flag CI's own fail-closed promise rests on.
unguarded=$(lint_preflight_unguarded)
ungated=
while IFS= read -r name; do
  [ -n "$name" ] || continue
  if grep -Fqx -- '*' <<<"$unguarded" || grep -Fqx -- "$name" <<<"$unguarded"; then
    ungated="$ungated $name"
  fi
done <<EOF
$table_tooled
EOF
[ -z "$ungated" ] \
  && ok "...and every step with an interpreter is invoked by CI with --require-tools" \
  || ko "the lint job invokes a tool-dependent step without --require-tools:$ungated"

# unrun_steps LIST: the internal steps no line of LIST names, `*` covering all of them.
unrun_steps() { # unrun_steps <newline-separated step names>
  local invoked="$1" name missing=""
  grep -Fqx -- '*' <<<"$invoked" && return 0
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    grep -Fqx -- "$name" <<<"$invoked" || missing="$missing $name"
  done <<EOF
$table_internal
EOF
  printf '%s' "$missing"
}
# unknown_steps LIST: the names LIST passes that are not steps at all.
unknown_steps() { # unknown_steps <newline-separated step names>
  local invoked="$1" name bad=""
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    [ "$name" = '*' ] && continue
    grep -Fqx -- "$name" <<<"$table_names" || bad="$bad $name"
  done <<EOF
$invoked
EOF
  printf '%s' "$bad"
}

invoked_steps=$(lint_preflight_steps)
[ -n "$invoked_steps" ] && ok "the lint job's preflight invocations name their steps" \
  || ko "no preflight step names read from the lint job -- the two pins below would pass over nothing"
missing_steps=$(unrun_steps "$invoked_steps")
[ -z "$missing_steps" ] \
  && ok "...and every assertion preflight implements itself is one the lint job names" \
  || ko "the lint job names no step for:$missing_steps"
bad_steps=$(unknown_steps "$invoked_steps")
[ -z "$bad_steps" ] \
  && ok "...and names no step the table does not hold" \
  || ko "the lint job passes preflight a step that does not exist:$bad_steps"

# Both halves of that reading, on a scratch copy of the workflow: a lint step the table cannot
# hold must trip the pin, or the two assertions above are claims nothing could falsify. Inline
# shell is the shape that matters -- it is what the lint job carried until ludics-lite#123.
probe_workflow() { # probe_workflow <text to insert into the lint job>
  mkdir -p "$TMP/probe/.github/workflows"
  # Through the environment rather than -v: an awk assignment processes escapes and cannot carry
  # a literal newline, and every probe here is a step of two or more lines.
  PROBE_ADD="$1" awk '
    { print }
    $0 == "      - uses: actions/checkout@v4" && !inserted && in_lint {
      print ENVIRON["PROBE_ADD"]
      inserted = 1
    }
    /^  [A-Za-z0-9_-]+:[[:space:]]*$/ { in_lint = ($0 == "  lint:") }
  ' "$ROOT/.github/workflows/skill-scripts.yml" >"$TMP/probe/.github/workflows/skill-scripts.yml"
  # The readers below take the workflow from here, and the source is the real file however often
  # this runs: reading $WORKFLOW after it has been pointed at the probe would have awk read the
  # file the redirection has just truncated, and an empty workflow is a pin that passes over
  # nothing -- which is how this probe first "passed".
  WORKFLOW="$TMP/probe/.github/workflows/skill-scripts.yml"
}
# The other shape of drift: a lint step's run line rewritten rather than added. The swap is
# asserted to have happened, so a change to the workflow's spelling fails here loudly instead of
# leaving a probe that rewrites nothing and passes.
probe_workflow_swap() { # probe_workflow_swap <exact old line> <new line>
  mkdir -p "$TMP/probe/.github/workflows"
  PROBE_OLD="$1" PROBE_NEW="$2" awk '
    $0 == ENVIRON["PROBE_OLD"] { print ENVIRON["PROBE_NEW"]; next }
    { print }
  ' "$ROOT/.github/workflows/skill-scripts.yml" >"$TMP/probe/.github/workflows/skill-scripts.yml"
  WORKFLOW="$TMP/probe/.github/workflows/skill-scripts.yml"
  # The swap is asserted by the file having CHANGED, which covers a probe that puts several lines
  # in place of one and keeps the original line among them (a condition above a run line).
  [ -s "$WORKFLOW" ] && ! cmp -s "$ROOT/.github/workflows/skill-scripts.yml" "$WORKFLOW"
}

probe_workflow '      - name: A new check
        run: scripts/check-something-new.sh'
probe_unpinned=
while IFS= read -r cmd; do
  [ -n "$cmd" ] || continue
  [ "$cmd" = scripts/preflight.sh ] && continue
  grep -Fqx -- "$cmd" <<<"$table_commands" || probe_unpinned="$probe_unpinned $cmd"
done <<EOF
$(job_run_commands lint)
EOF
[ "$probe_unpinned" = " scripts/check-something-new.sh" ] \
  && ok "...and a lint step the table does not hold trips that pin" \
  || ko "a lint step outside the step table did not trip the pin (verdict:$probe_unpinned)"

probe_workflow '      - name: An inline assertion
        run: |
          set -e
          for f in scripts/*.sh; do bash -n "$f"; done'
probe_inline=
while IFS= read -r cmd; do
  [ -n "$cmd" ] || continue
  [ "$cmd" = scripts/preflight.sh ] && continue
  grep -Fqx -- "$cmd" <<<"$table_commands" || probe_inline="$probe_inline $cmd"
done <<EOF
$(job_run_commands lint)
EOF
[ "$probe_inline" = " |" ] \
  && ok "...as does a lint step written back as inline shell, which is what #123 filed" \
  || ko "inline shell in the lint job did not trip the pin (verdict:$probe_inline)"

# The drift the command word cannot see: a step that still calls preflight, with the wrong
# subcommand. Round 1's finding, and the reason the step names are read at all.
if probe_workflow_swap '        run: scripts/preflight.sh --require-tools modes' \
  '        run: scripts/preflight.sh --require-tools syntax'; then
  probe_steps=$(lint_preflight_steps)
  [ "$(unrun_steps "$probe_steps")" = " modes" ] \
    && ok "...and a lint step rewritten to a duplicate of another trips the step pin" \
    || ko "a lint step that stopped running the mode rule did not trip the step pin (verdict:$(unrun_steps "$probe_steps"))"
  [ -z "$(unknown_steps "$probe_steps")" ] \
    && ok "...without reporting the duplicate as a step that does not exist" \
    || ko "the duplicated step name was reported unknown (verdict:$(unknown_steps "$probe_steps"))"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the mode step as this file expects"
fi

if probe_workflow_swap '        run: scripts/preflight.sh --require-tools modes' \
  '        run: scripts/preflight.sh --require-tools mode-bits'; then
  [ "$(unknown_steps "$(lint_preflight_steps)")" = " mode-bits" ] \
    && ok "...and a step name the table does not hold is reported as such" \
    || ko "a lint step naming a step that does not exist did not trip the pin"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the mode step as this file expects"
fi

# A help flag exits 0 having asserted nothing, so the step it names is not run (round 2).
if probe_workflow_swap '        run: scripts/preflight.sh --require-tools syntax' \
  '        run: scripts/preflight.sh --help syntax'; then
  [ "$(unrun_steps "$(lint_preflight_steps)")" = " syntax" ] \
    && ok "...and a step turned into a --help invocation, which asserts nothing, trips it" \
    || ko "a --help invocation was read as running its step (verdict:$(unrun_steps "$(lint_preflight_steps)"))"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the syntax step as this file expects"
fi

# An argument that neuters an external check is the same drift on the other side of the table.
if probe_workflow_swap '        run: scripts/check-prompts.sh' \
  '        run: scripts/check-prompts.sh --help'; then
  probe_bare=$(workflow_bare_commands)
  grep -Fqx -- scripts/check-prompts.sh <<<"$probe_bare" \
    && ko "a --help argument on the prompt hygiene step still read as a bare invocation" \
    || ok "...and an argument on an external check's own step trips the bare-invocation pin"
else
  ko "the swap probe rewrote nothing: the prompts job no longer spells its step as this file expects"
fi
# ...and so does every tail, the failure handler included: the pin reads a plain line, because no
# text rule can say whether a handler fails (rounds 4-8). Each of these must stop counting.
for probe_tail in \
  "|| { echo 'failed'; exit 1; }" \
  "|| { echo exit 1; }" \
  "|| true" \
  "| cat" \
  "|| { echo 'failed'; exit 1; } || true"; do
  if probe_workflow_swap '        run: scripts/check-prompts.sh' \
    "        run: scripts/check-prompts.sh $probe_tail"; then
    grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
      && ko "a tail counted as an invocation of the check: $probe_tail" \
      || ok "...and a tail is not the invocation this pin reads: $probe_tail"
  else
    ko "the swap probe rewrote nothing: the prompts job no longer spells its step as this file expects"
  fi
done

# A step disabled in ANOTHER job is not an invocation either: check-prompts.sh is satisfied by the
# prompt hygiene job, and a prompt-only head is judged by nothing else.
if probe_workflow_swap '        run: scripts/check-prompts.sh' \
  '        continue-on-error: true
        run: scripts/check-prompts.sh'; then
  grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
    && ko "a continue-on-error step outside the lint job still counted as running the check" \
    || ok "...nor is a step whose failure cannot fail its job, in whatever job it stands"
else
  ko "the swap probe rewrote nothing: the prompts job no longer spells its step as this file expects"
fi
if probe_workflow_swap '        run: scripts/check-prompts.sh' \
  '        if: ${{ false }}
        run: scripts/check-prompts.sh'; then
  grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
    && ko "a step behind 'if: false' outside the lint job still counted as running the check" \
    || ok "...nor one behind a condition that skips it, in whatever job it stands"
else
  ko "the swap probe rewrote nothing: the prompts job no longer spells its step as this file expects"
fi

# continue-on-error is the other attribute that makes a pinned check non-blocking.
if probe_workflow_swap '        run: scripts/check-scratch-dirs.sh' \
  '        continue-on-error: true
        run: scripts/check-scratch-dirs.sh'; then
  [ "$(lint_disabled_runs)" = scripts/check-scratch-dirs.sh ] \
    && ok "...and a pinned step marked continue-on-error is reported" \
    || ko "continue-on-error on a lint step was not reported (verdict:$(lint_disabled_runs))"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the scratch guard step as this file expects"
fi

# A JOB-level condition is the one above all of them, and the first step must not clear it.
if probe_workflow_swap '  prompts:' \
  '  prompts:
    if: ${{ false }}'; then
  grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
    && ko "a job-level 'if: false' left the job's steps counting as live" \
    || ok "...nor is any step of a job whose own condition can skip the whole job"
else
  ko "the swap probe rewrote nothing: the workflow no longer opens the prompts job as this file expects"
fi

# Both attributes, on both axes: job-level failure tolerance, and either attribute opening a step
# behind the list dash. Each of these must stop check-prompts.sh counting as run.
for probe_attr in \
  '  prompts:
    continue-on-error: true' \
  '  prompts:
    if: ${{ false }}'; do
  if probe_workflow_swap '  prompts:' "$probe_attr"; then
    grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
      && ko "a job-level attribute left the job's steps counting as live: $probe_attr" \
      || ok "...nor is a step of a job carrying: $(printf '%s' "$probe_attr" | tail -n 1)"
  else
    ko "the swap probe rewrote nothing: the workflow no longer opens the prompts job as this file expects"
  fi
done
for probe_attr in 'continue-on-error: true' 'if: ${{ false }}'; do
  if probe_workflow_swap '      - name: Check every SKILL.md'"'"'s frontmatter and the README index tables' \
    "      - $probe_attr
        name: Check every SKILL.md's frontmatter and the README index tables"; then
    grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
      && ko "an attribute behind the list dash was not read: $probe_attr" \
      || ok "...and an attribute opening the step behind the dash is read: $probe_attr"
  else
    ko "the swap probe rewrote nothing: the prompts job no longer opens its step as this file expects"
  fi
done

# The allow-list closes the class: a key nobody has thought of yet is refused by default. These
# four are the shapes this review found one round at a time, and the last of them -- a shell that
# parses the run script instead of running it -- is the one a deny-list would have missed again.
for probe_key in \
  'shell: bash -n {0}' \
  'working-directory: docs' \
  'continue-on-error: true' \
  'env:'; do
  if probe_workflow_swap '        run: scripts/check-prompts.sh' \
    "        $probe_key
        run: scripts/check-prompts.sh"; then
    grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
      && ko "a step key outside the allow-list left the check counting as run: $probe_key" \
      || ok "...and a step carrying anything else is not that invocation: $probe_key"
  else
    ko "the swap probe rewrote nothing: the prompts job no longer spells its step as this file expects"
  fi
done
# ...and the same at job level, where one `defaults:` sets the shell for every step under it.
if probe_workflow_swap '  prompts:' \
  '  prompts:
    defaults:
      run:
        shell: bash -n {0}'; then
  grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
    && ko "a job-level defaults block left the job's steps counting as live" \
    || ok "...nor is any step under a defaults block, which can set the shell for all of them"
else
  ko "the swap probe rewrote nothing: the workflow no longer opens the prompts job as this file expects"
fi

# A mapping is unordered, so the same keys below the run line are the same step.
for probe_after in 'continue-on-error: true' 'if: ${{ false }}' 'shell: bash -n {0}'; do
  if probe_workflow_swap '        run: scripts/check-prompts.sh' \
    "        run: scripts/check-prompts.sh
        $probe_after"; then
    grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
      && ko "a key BELOW the run line was read as a different step: $probe_after" \
      || ok "...and a key below the run line is the same step, since a mapping is unordered: $probe_after"
  else
    ko "the swap probe rewrote nothing: the prompts job no longer spells its step as this file expects"
  fi
done

# A `run:` key that is not in a step list is not a command anyone runs. Two guards stand between
# the two: the job-level allow-list refuses a job carrying any mapping such a key could hide in
# (`outputs:`, `env:`, `defaults:`), and the reader only reads keys inside `steps:` at all. This
# probes the second directly -- a stray `run:` at the top of the file, with the real step renamed
# so nothing else can satisfy the command.
if probe_workflow_swap '        run: scripts/check-prompts.sh' \
  '        run: scripts/check-prompts-renamed.sh'; then
  awk '
    { print }
    $0 == "concurrency:" { print "  run: scripts/check-prompts.sh" }
  ' "$WORKFLOW" >"$TMP/probe-outside.yml"
  WORKFLOW="$TMP/probe-outside.yml"
  if grep -q "check-prompts-renamed" "$WORKFLOW" && grep -q "^  run: scripts/check-prompts.sh" "$WORKFLOW"; then
    grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
      && ko "a run: key outside any steps list was read as a command" \
      || ok "...and a run: key outside any steps list is not a command anyone runs"
  else
    ko "the outside-steps probe did not build: the workflow no longer spells concurrency as this file expects"
  fi
else
  ko "the swap probe rewrote nothing: the prompts job no longer spells its step as this file expects"
fi

# A job dependency can skip the whole job, and a `needs:` is one more key a pinned job may not
# carry -- which the job-level allow-list refuses without knowing what `needs` means.
if probe_workflow_swap '  prompts:' \
  '  prompts:
    needs: changes'; then
  grep -Fqx -- scripts/check-prompts.sh <<<"$(workflow_bare_commands)" \
    && ko "a job-level needs: left the job's steps counting as live" \
    || ok "...nor is a step of a job that depends on another, which can skip it"
else
  ko "the swap probe rewrote nothing: the workflow no longer opens the prompts job as this file expects"
fi

# A check added to CI as an action is one preflight cannot run at all.
if probe_workflow_swap '      - name: Check shell syntax' \
  '      - uses: owner/linter-action@v1
      - name: Check shell syntax'; then
  [ "$(lint_uses_steps)" = owner/linter-action@v1 ] \
    && ok "...and a lint check added as an action is reported, since preflight cannot run it" \
    || ko "an action-based lint check was invisible to the parity pin (verdict:$(lint_uses_steps))"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the syntax step as this file expects"
fi

# --root judges some other tree, so the checkout itself goes unchecked.
if probe_workflow_swap '        run: scripts/preflight.sh --require-tools syntax' \
  '        run: scripts/preflight.sh --root testdata --require-tools syntax'; then
  [ "$(unrun_steps "$(lint_preflight_steps)")" = " syntax" ] \
    && ok "...and a --root invocation, which judges another tree, covers no step of this one" \
    || ko "a --root invocation was read as running its step (verdict:$(unrun_steps "$(lint_preflight_steps)"))"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the syntax step as this file expects"
fi

# The compact step form is valid YAML and is used in this workflow, so every reader must see it.
if probe_workflow_swap '        run: scripts/check-jq-shapes.sh' \
  '        run: scripts/check-something-compact.sh
      - run: scripts/check-jq-shapes.sh'; then
  compact=$(job_run_commands lint)
  grep -Fqx -- scripts/check-jq-shapes.sh <<<"$compact" \
    && ok "a compact '- run:' lint step reaches the table pin like any other" \
    || ko "the compact '- run:' form was invisible to the lint reader (verdict:$compact)"
  grep -Fqx -- scripts/check-something-compact.sh <<<"$compact" \
    && ok "...and the step beside it is read too, so neither hides the other" \
    || ko "a plain run line next to a compact one was not read"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the jq guard step as this file expects"
fi

# A condition is the other way to stop a step running without touching its run line.
if probe_workflow_swap '        run: scripts/preflight.sh --require-tools modes' \
  '        if: ${{ false }}
        run: scripts/preflight.sh --require-tools modes'; then
  [ "$(lint_disabled_runs)" = scripts/preflight.sh ] \
    && ok "...and a pinned step behind a false condition is reported" \
    || ko "a lint step behind 'if: false' was not reported (verdict:$(lint_disabled_runs))"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the mode step as this file expects"
fi
if probe_workflow_swap '        run: scripts/check-jq-shapes.sh' \
  '        if: ${{ !cancelled() }}
        run: scripts/check-jq-shapes.sh'; then
  [ -z "$(lint_disabled_runs)" ] \
    && ok "...while !cancelled(), which skips only a cancelled run, is not refused" \
    || ko "the !cancelled() condition was read as one that could skip the step"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the jq guard step as this file expects"
fi

# Dropping --require-tools is one word, and it turns CI's fail-closed step into a SKIP.
if probe_workflow_swap '        run: scripts/preflight.sh --require-tools shellcheck' \
  '        run: scripts/preflight.sh shellcheck'; then
  grep -Fqx -- shellcheck <<<"$(lint_preflight_unguarded)" \
    && ok "...and a tool-dependent step invoked without --require-tools is reported" \
    || ko "dropping --require-tools from the shellcheck step was not reported"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the shellcheck step as this file expects"
fi

# The shape that must NOT be refused: one invocation with no step names runs them all, which is a
# valid way to spell this job and would otherwise read as five missing assertions.
if probe_workflow_swap '        run: scripts/preflight.sh --require-tools modes' \
  '        run: scripts/preflight.sh --require-tools'; then
  [ -z "$(unrun_steps "$(lint_preflight_steps)")" ] \
    && ok "...while an invocation that names no step covers them all, and is not refused" \
    || ko "a bare preflight invocation was read as running no step"
else
  ko "the swap probe rewrote nothing: the lint job no longer spells the mode step as this file expects"
fi
WORKFLOW="$ROOT/.github/workflows/skill-scripts.yml"

# --- the guards: the small-guards job's suites, run when what they judge changed ---------------
#
# THE PIN, the guard table against the `prompts` job (`small guards (ubuntu)`): every guard is a
# live step of that job, and every live step of it is a guard or a step-table command. Its
# boundary is the SET: it asks whether `preflight.sh --guards all` runs what the job runs, not
# whether the job's step can fail -- that job's steps carry a reporting tail by convention, which
# the bare-invocation pin above refuses to read for exactly that reason, and check-prompts.sh,
# the job's one bare step, is held by that pin. A `python3 <file>` step is read as <file>, and a
# `scripts/py -m unittest <module>` step as the module's file under lib/, which is how the guard
# table names it.
prompts_job_suites() {
  awk "$WORKFLOW_AWK"'
    function emit(   w, m) {
      if (scmd == "" || job != "  prompts:" || !live()) return
      if (scmd == "python3") { split(sargs, w, / /); print w[1] }
      else if (scmd == "scripts/py" && sargs ~ /^-m unittest [^ ]/) {
        split(sargs, w, / /); m = w[3]; gsub(/\./, "/", m); print "lib/" m ".py"
      }
      else print scmd
    }
  ' "$WORKFLOW"
}
guard_commands=$("$PF" guards | awk -F'\t' '{ print $2 }')
# guard_drift: what the job runs that preflight does not, then (after a `|`) the guards the job
# does not run.
guard_drift() {
  local suites cmd extra="" missing=""
  suites=$(prompts_job_suites)
  while IFS= read -r cmd; do
    [ -n "$cmd" ] || continue
    grep -Fqx -- "$cmd" <<<"$guard_commands" || grep -Fqx -- "$cmd" <<<"$table_commands" || extra="$extra $cmd"
  done <<EOF
$suites
EOF
  while IFS= read -r cmd; do
    [ -n "$cmd" ] || continue
    grep -Fqx -- "$cmd" <<<"$suites" || missing="$missing $cmd"
  done <<EOF
$guard_commands
EOF
  printf '%s|%s' "$extra" "$missing"
}
[ -n "$(prompts_job_suites)" ] && ok "the small-guards job's suites can be read" \
  || ko "no suite read from the prompts job -- the guard pin below would pass over nothing"
[ -n "$guard_commands" ] && ok "the guard table names suites" \
  || ko "preflight.sh guards named nothing -- the guard pin below would pass over nothing"
drift=$(guard_drift)
[ "$drift" = "|" ] \
  && ok "the guard table and the small-guards job are one set of suites" \
  || ko "the guard table and the small-guards job disagree (job-only|guard-only): $drift"
# Both directions, on a scratch copy of the workflow.
if probe_workflow_swap "        run: scripts/test-py.sh || { echo '::error title=suite failed::test-py.sh'; exit 1; }" \
  "        run: scripts/test-py.sh || { echo '::error title=suite failed::test-py.sh'; exit 1; }
      - name: A new guard
        if: \${{ !cancelled() }}
        run: python3 scripts/test-something-new.py || { echo '::error title=suite failed::x'; exit 1; }"; then
  [ "$(guard_drift)" = " scripts/test-something-new.py|" ] \
    && ok "...and a suite added to the job and not to the guard table trips the pin" \
    || ko "a new small-guards suite did not trip the guard pin (verdict: $(guard_drift))"
else
  ko "the swap probe rewrote nothing: the prompts job no longer spells the test-py.sh step as this file expects"
fi
if probe_workflow_swap "        run: scripts/test-py.sh || { echo '::error title=suite failed::test-py.sh'; exit 1; }" \
  "        run: scripts/test-py-renamed.sh || { echo '::error title=suite failed::test-py.sh'; exit 1; }"; then
  [ "$(guard_drift)" = " scripts/test-py-renamed.sh| scripts/test-py.sh" ] \
    && ok "...and a guard the job stopped running trips it from the other side" \
    || ko "a guard missing from the job did not trip the guard pin (verdict: $(guard_drift))"
else
  ko "the swap probe rewrote nothing: the prompts job no longer spells the test-py.sh step as this file expects"
fi
WORKFLOW="$ROOT/.github/workflows/skill-scripts.yml"

# THE BEHAVIOUR, on a scratch git repository whose guard suites are stubs that say they ran. The
# prompt-fixtures stub asserts the one rule PR #544 broke (ludics-lite#553): ship-pr/SKILL.md must
# carry a `  --base <b> --regenerable <d>` continuation line, which the prompt checker suite's
# cleanup probes need. That suite is a unittest module under lib/, which the guard runs through
# scripts/py, so the stub is one too, in a package the copied scripts/py finds. The SKILL.md is this checkout's own, so the edit below is the prose edit that went
# red in CI after a clean preflight.
gtree() { # gtree <name> [preflight-script]: T is a fresh git repository on `main` with every guard stubbed
  local entry name cmd pf="${2:-$PF}"
  tree "$1"
  mkdir -p "$T/routines"
  while IFS=$'\t' read -r name cmd _; do
    mkdir -p "$T/$(dirname "$cmd")"
    case "$cmd" in
    lib/*.py)
      printf 'import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ran(self) -> None:\n        print("ran-%s", flush=True)\n' \
        "$name" >"$T/$cmd"
      ;;
    *.py) printf 'print("ran-%s", flush=True)\n' "$name" >"$T/$cmd" ;;
    *) printf '#!/usr/bin/env bash\nprintf '\''ran-%s\\n'\''\n' "$name" >"$T/$cmd" ;;
    esac
    chmod +x "$T/$cmd"
  done <<EOF
$("$pf" guards)
EOF
  cp "$ROOT/scripts/py" "$T/scripts/py"
  : >"$T/lib/ludics/__init__.py"
  : >"$T/lib/ludics/tests/__init__.py"
  cat >"$T/lib/ludics/tests/test_checkprompts_cli.py" <<'EOF'
import re
import unittest


class T(unittest.TestCase):
    def test_ran(self) -> None:
        print("ran-prompt-fixtures", flush=True)
        with open("ship-pr/SKILL.md", encoding="utf-8") as f:
            lines = f.read().split("\n")
        self.assertTrue(
            any(re.fullmatch(r"  --base \S* --regenerable \S*", line) for line in lines),
            "the cleanup probes need a '  --base <b> --regenerable <d>' continuation line in ship-pr/SKILL.md",
        )
EOF
  cp "$ROOT/ship-pr/SKILL.md" "$T/ship-pr/SKILL.md"
  printf '# routines\n' >"$T/routines/README.md"
  # Non-Markdown inputs of the prompt suites: the checker's code, and a script whose text they read
  # from the live checkout.
  mkdir -p "$T/lib/ludics/checkprompts"
  printf '# checker\n' >"$T/lib/ludics/checkprompts/tree.py"
  printf '# checker\n' >"$T/lib/ludics/cli.py"
  printf '#!/usr/bin/env bash\ntrue\n' >"$T/scripts/install-linux.sh"
  chmod +x "$T/scripts/install-linux.sh"
  printf '# notes\n' >"$T/notes.txt"
  git -C "$T" init -q -b main >/dev/null 2>&1 &&
    git -C "$T" add -A &&
    git -C "$T" -c user.name=t -c user.email=t@example.invalid commit -qm base &&
    git -C "$T" checkout -qb feature
}
gcommit() { git -C "$T" -c user.name=t -c user.email=t@example.invalid commit -qam "$1"; }
# The incident's edit: the continuation line goes, the prose around it stays.
drop_regenerable() {
  awk '!/^  --base [^ ]* --regenerable [^ ]*$/' "$T/ship-pr/SKILL.md" >"$T/ship-pr/SKILL.md.new" &&
    mv "$T/ship-pr/SKILL.md.new" "$T/ship-pr/SKILL.md"
}

if gtree guards_clean && grep -q -- '^  --base [^ ]* --regenerable ' "$T/ship-pr/SKILL.md"; then
  ok "the guard controls' repository could be built from this checkout's ship-pr/SKILL.md"
  expect "with no Markdown changed, the changed mode runs no guard" \
    0 "prompt-fixtures: not run (no tracked file its trigger matches differs from the merge base with main" \
    -- "$PF" --root "$T" --guards changed --base main syntax
  guard_out=$("$PF" --root "$T" --guards changed --base main syntax 2>&1)
  grep -qF 'ran-' <<<"$guard_out" && ko "a guard ran with nothing changed -- $guard_out" \
    || ok "...and none of the stubs ran"
  expect "...and names the guards with no file trigger as left to --guards all" \
    0 'not run here: reporters nudge-fixtures base-helper-fixtures py-wrapper' \
    -- "$PF" --root "$T" --guards changed --base main syntax
  printf 'x\n' >>"$T/notes.txt"
  gcommit "not Markdown"
  expect "...nor does a change to a file no trigger matches" \
    0 'prompt-fixtures: not run' -- "$PF" --root "$T" --guards changed --base main syntax
  # The suites read more than Markdown (review of ludics-lite#553): the checker they run, and live
  # files such as install-linux.sh's roster line. An edit there can break them as surely.
  printf '# edited\n' >>"$T/lib/ludics/checkprompts/tree.py"
  expect_line "a change to the checker's code runs the prompt guard, though no Markdown changed" \
    0 'ran-prompt-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  expect_line "...and its split companion prompt guard" \
    0 'ran-prompt-checks-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" checkout -q -- lib/ludics/checkprompts/tree.py
  # ReferenceDiscoveryTest in the split half imports the first half's test classes (#1444).
  printf '# edited\n' >>"$T/lib/ludics/tests/test_checkprompts_cli.py"
  expect_line "a change confined to test_checkprompts_cli.py runs the split companion prompt guard, whose suite imports it" \
    0 'ran-prompt-checks-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" checkout -q -- lib/ludics/tests/test_checkprompts_cli.py
  # The companion suite copies the real register and tests edits to neighbouring entries (#1732).
  printf '1 askill/SKILL.md\n' >"$T/scripts/prompt-word-ceilings.txt"
  git -C "$T" add scripts/prompt-word-ceilings.txt && gcommit "a word-ceiling register"
  expect_line "a change confined to the word-ceiling register runs the split companion prompt guard, whose suite reads it" \
    0 'ran-prompt-checks-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" rm -q scripts/prompt-word-ceilings.txt && gcommit "no word-ceiling register"
  printf '# edited\n' >>"$T/scripts/install-linux.sh"
  expect_line "a change to install-linux.sh runs the prompt guard, whose suite copies its roster" \
    0 'ran-prompt-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  expect_line "...and its split companion prompt guard" \
    0 'ran-prompt-checks-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" checkout -q -- scripts/install-linux.sh
  expect "...and with it reverted, neither runs" \
    0 'prompt-checks-fixtures: not run' -- "$PF" --root "$T" --guards changed --base main syntax
  # A guard's `reads` (#1625): the files its suite opens as text make it due like the ones it runs.
  printf '# edited\n' >>"$T/scripts/test-py.sh"
  expect_line "a change to a flat suite runs the suite-foot guard, which plants an early exit in it" \
    0 'ran-suite-foot' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" checkout -q -- scripts/test-py.sh
  mkdir -p "$T/lib/ludics/fleetworker"
  printf '# config\n' >"$T/lib/ludics/fleetworker/config.py"
  git -C "$T" add lib/ludics/fleetworker/config.py
  expect_line "a change to fleetworker/config.py runs the prompt guard, whose suite copies its roster" \
    0 'ran-prompt-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" rm -qf lib/ludics/fleetworker/config.py
  # The narrow closure (#1625): neither the wave module the brief-template check once imported nor
  # the pr-review core the ceilings check read shell_quote from is an input.
  for narrow in fleetworker/wave.py prreview/core.py; do
    mkdir -p "$T/lib/ludics/${narrow%/*}"
    printf '# edited\n' >"$T/lib/ludics/$narrow"
    git -C "$T" add "lib/ludics/$narrow"
    guard_out=$("$PF" --root "$T" --guards changed --base main syntax 2>&1)
    if grep -qF "python-shards: due (lib/ludics/$narrow" <<<"$guard_out" &&
      ! grep -qE '^ran-prompt-' <<<"$guard_out"; then
      ok "a change to $narrow runs neither prompt guard"
    else
      ko "a change to $narrow ran a prompt guard, or was not seen at all -- $guard_out"
    fi
    git -C "$T" rm -qf "lib/ludics/$narrow"
  done

  drop_regenerable
  expect "THE INCIDENT (ludics-lite#553): a prose edit to ship-pr/SKILL.md that breaks a prompt rule fails preflight" \
    1 'prompt-fixtures: FAIL' -- "$PF" --root "$T" --guards changed --base main syntax
  expect "...through the guard, which says it is due and why" \
    1 "prompt-fixtures: due (ship-pr/SKILL.md, which its trigger matches, differs from the merge base with main" \
    -- "$PF" --root "$T" --guards changed --base main syntax
  expect "...while the step it was run with still passes, as check-prompts.sh did in that PR" \
    1 'syntax: PASS' -- "$PF" --root "$T" --guards changed --base main syntax
  # The triggers are pathspecs whose `*` crosses `/`, which is git's default reading. The
  # environment can change that reading for every git call (GIT_LITERAL_PATHSPECS and the others),
  # and under it `*.md` matches nothing here -- a skipped guard that reads as clean.
  expect "...and a pathspec mode in the environment does not hide the edit from the trigger" \
    1 'prompt-fixtures: FAIL' -- env GIT_LITERAL_PATHSPECS=1 "$PF" --root "$T" --guards changed --base main syntax
  expect "...nor does the glob mode, whose \`*\` stops at \`/\`" \
    1 'prompt-fixtures: FAIL' -- env GIT_GLOB_PATHSPECS=1 "$PF" --root "$T" --guards changed --base main syntax
  expect "...nor the no-glob mode" \
    1 'prompt-fixtures: FAIL' -- env GIT_NOGLOB_PATHSPECS=1 "$PF" --root "$T" --guards changed --base main syntax
  expect "...and the file list under the same environment still finds the tracked scripts" \
    1 'syntax: PASS' -- env GIT_LITERAL_PATHSPECS=1 "$PF" --root "$T" --guards changed --base main syntax
  expect "...and a guard whose trigger did not fire is not run" \
    1 "bash32-wrapper: not run (no tracked file its trigger matches differs" \
    -- "$PF" --root "$T" --guards changed --base main syntax
  # The default run is the changed mode: every step, then the due guards. The scratch tree lacks
  # the steps' scripts, so the run is red anyway; what is asserted is that the guard is decided
  # and run without any flag.
  expect "...and with no STEP named, the default run decides the guards the same way" \
    1 'prompt-fixtures: FAIL' -- "$PF" --root "$T" --base main
  expect "...while naming a STEP leaves the guards out unless --guards asks for them" \
    0 'syntax: PASS' -- "$PF" --root "$T" --base main syntax
  expect "...and --guards none leaves them out of a default run" \
    1 'prompts: FAIL' -- "$PF" --root "$T" --guards none --base main
  guard_out=$("$PF" --root "$T" --guards none --base main 2>&1)
  grep -qF 'ran-' <<<"$guard_out" && ko "--guards none ran a guard -- $guard_out" \
    || ok "...running none of them"
  gcommit "drop the continuation line"
  expect "...and the same edit committed is judged the same: the merge base, not the index, is the reference" \
    1 'prompt-fixtures: FAIL' -- "$PF" --root "$T" --guards changed --base main syntax
  # origin/main is the default base.
  git -C "$T" update-ref refs/remotes/origin/main main
  expect "...and origin/main is the base when none is named" \
    1 "differs from the merge base with origin/main" -- "$PF" --root "$T" --guards changed syntax
else
  ko "could not build the guard controls' repository: the cases below would prove nothing"
fi

# A guard's trigger is its suite's import chain too (PR #763, round 1): the prompt suite is a
# module of the ludics.tests package, whose initializer runs first, and the checker imports
# ludics.cli, which the checker's file list once left out.
if gtree guards_imports; then
  printf '# edited\n' >>"$T/lib/ludics/tests/__init__.py"
  expect_line "a change to the test package's initializer runs the prompt guard, whose suite imports it" \
    0 'ran-prompt-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" checkout -q -- lib/ludics/tests/__init__.py
  printf '# edited\n' >>"$T/lib/ludics/cli.py"
  expect_line "...and a change to ludics.cli runs it too, whose suite runs the checker that imports it" \
    0 'ran-prompt-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
else
  ko "could not build the import-trigger controls' repository: these cases would prove nothing"
fi

# THE IMPORT PIN (#1540): each trigger's lib/ part against the static import closure of the code
# its guard runs, read by scripts/guard-import-closure.py (whose header states what it reads and
# what it does not). The behaviour cases above hold the hand-kept part; this holds the part a new
# `from ludics... import` can make stale, which is how #1444 happened.
closure_judge() { # closure_judge <root> <guard table>
  printf '%s\n' "$2" | "$ROOT/scripts/py" "$ROOT/scripts/guard-import-closure.py" --root "$1"
}
live_table=$("$PF" guards)
expect "every guard trigger matches the import closure of the lib/ code its guard runs" \
  0 'PASS: prompt-checks-fixtures: ' -- closure_judge "$ROOT" "$live_table"
expect "...the checker's guards included, whose closure is check-prompts' brief-template imports" \
  0 'PASS: prompt-fixtures: ' -- closure_judge "$ROOT" "$live_table"
# The negative controls are the live table with one pathspec taken out, so each proves the pin
# would have refused the table as it stood before its fix.
drop_spec() { # drop_spec <guard> <pathspec>: the live table without that pathspec in that guard's trigger
  awk -F'\t' -v g="$1" -v s="$2" 'BEGIN { OFS = "\t" }
    $1 == g { n = split($3, w, " "); t = ""; for (i = 1; i <= n; i++) if (w[i] != s) t = t (t == "" ? "" : " ") w[i]; $3 = t }
    { print }' <<<"$live_table"
}
t1444=$(drop_spec prompt-checks-fixtures lib/ludics/tests/test_checkprompts_cli.py)
if [ "$t1444" != "$live_table" ]; then
  expect "THE #1444 TABLE: the split prompt suite's trigger without the first half it imports is refused" \
    1 'FAIL: prompt-checks-fixtures: lib/ludics/tests/test_checkprompts_cli.py, imported by lib/ludics/tests/test_checkprompts_cli_checks.py, is not matched by its trigger' \
    -- closure_judge "$ROOT" "$t1444"
else
  ko "the #1444 control removed nothing: the split prompt guard's trigger no longer names test_checkprompts_cli.py as this file expects"
fi
t1540=$(drop_spec prompt-fixtures lib/ludics/fleetworker/briefparts.py)
if [ "$t1540" != "$live_table" ]; then
  expect "THE #1540 TABLE: a checker trigger without the wave module the brief-template check imports is refused" \
    1 'FAIL: prompt-fixtures: lib/ludics/fleetworker/briefparts.py, imported by lib/ludics/checkprompts/brieftemplate.py, is not matched by its trigger' \
    -- closure_judge "$ROOT" "$t1540"
else
  ko "the #1540 control removed nothing: the prompt guard's trigger no longer names lib/ludics/fleetworker/briefparts.py as this file expects"
fi
# What `reads` buys (#1625), on the live table: named in the trigger instead, the shim the prompt
# suites only copy owes the whole launcher, and the launcher's suite, one suite-foot reads, is refused.
add_spec() { # add_spec <guard> <pathspec>: the live table with that pathspec in that guard's trigger
  awk -F'\t' -v g="$1" -v s="$2" 'BEGIN { OFS = "\t" } $1 == g { $3 = $3 " " s } { print }' <<<"$live_table"
}
expect "THE #1625 TABLE: fleet-worker.sh in the prompt guard's trigger owes the launcher's closure" \
  1 'FAIL: prompt-fixtures: lib/ludics/fleetworker/__main__.py, run by issue-wave/scripts/fleet-worker.sh as -m ludics.fleetworker, is not matched by its trigger' \
  -- closure_judge "$ROOT" "$(add_spec prompt-fixtures issue-wave/scripts/fleet-worker.sh)"
expect "...and test-fleet-worker.sh in suite-foot's trigger is refused for its dotted -m" \
  2 'suite-foot: issue-wave/scripts/test-fleet-worker.sh: -m ludics.fleetworker.suitecalls is unsupported' \
  -- closure_judge "$ROOT" "$(add_spec suite-foot issue-wave/scripts/test-fleet-worker.sh)"
# A trigger that keeps every checker module but the entry point check-prompts.sh runs: no module
# imports __main__.py, so only the shim's `-m` word makes it a root (local review). The exclusion
# is a pathspec of the row itself, so the rest of the package stays matched by the same glob.
t_main=$(awk -F'\t' 'BEGIN { OFS = "\t" } $1 == "prompt-fixtures" { $3 = $3 " :(exclude)lib/ludics/checkprompts/__main__.py" } { print }' <<<"$live_table")
main_out=$(closure_judge "$ROOT" "$t_main" 2>&1)
main_rc=$?
main_fails=$(grep '^FAIL: prompt-fixtures: ' <<<"$main_out")
[ "$main_rc" -eq 1 ] && [ "$main_fails" = 'FAIL: prompt-fixtures: lib/ludics/checkprompts/__main__.py, run by scripts/check-prompts.sh as -m ludics.checkprompts, is not matched by its trigger' ] \
  && ok "...and so is one that matches every checker module but the entry point check-prompts.sh runs, that one alone" \
  || ko "a trigger without the checker's entry point was not refused for exactly that file (rc=$main_rc) -- $main_out"
# The grammar, on a scratch package. Each case's trigger names exactly the files it means to
# cover, and expect_all reads the whole verdict, so an extra or a missing line fails the case.
expect_all() { # expect_all <label> <rc> <whole output> -- <command...>
  local label="$1" want_rc="$2" want="$3" out rc
  shift 3
  [ "$1" = -- ] && shift
  out=$("$@" 2>&1)
  rc=$?
  if [ "$rc" -eq "$want_rc" ] && [ "$out" = "$want" ]; then
    ok "$label"
  else
    ko "$label (rc=$rc want $want_rc; want exactly /$want/) -- $out"
  fi
}
C="$TMP/closure"
L="$C/lib/ludics"
mkdir -p "$L/tests" "$L/pkg" "$L/tool"
: >"$L/__init__.py"
: >"$L/tests/__init__.py"
: >"$L/pkg/__init__.py"
printf 'X = 1\n' >"$L/pkg/c.py"
printf 'from ludics.pkg import c\n' >"$L/pkg/__main__.py"
printf 'import os\n\n\ndef helper() -> None:\n    from . import b\n' >"$L/tests/test_a.py"
printf 'from ludics.pkg import c\n' >"$L/tests/b.py"
printf 'from ludics.tests import bom, latin\n' >"$L/tests/test_enc.py"
printf '\357\273\277X = 1\n' >"$L/tests/bom.py"
printf '# -*- coding: latin-1 -*-\nX = "\351"\n' >"$L/tests/latin.py"
printf 'X = 1\n' >"$L/tool.py"
printf 'X = 1\n' >"$L/tool/__main__.py"
printf '#!/usr/bin/env bash\nexec scripts/py -m ludics.pkg "$@"\n' >"$C/run.sh"
printf '#!/usr/bin/env bash\nexec scripts/py -m ludics.tests "$@"\n' >"$C/run-tests.sh"
printf '#!/usr/bin/env bash\nexec scripts/py -m ludics.tool "$@"\n' >"$C/tool.sh"
INITS='lib/ludics/__init__.py lib/ludics/tests/__init__.py'
row() { printf '%s\t%s\t%s\t%s' "$1" "$2" "$3" "${4:-}"; }
if git -C "$C" init -q >/dev/null 2>&1 && git -C "$C" add -A; then
  expect_all "a planted function-local relative import the trigger does not match is refused, with what it brings in" 1 \
"FAIL: g: lib/ludics/pkg/__init__.py, imported by lib/ludics/tests/b.py, is not matched by its trigger
FAIL: g: lib/ludics/pkg/c.py, imported by lib/ludics/tests/b.py, is not matched by its trigger
FAIL: g: lib/ludics/tests/b.py, imported by lib/ludics/tests/test_a.py, is not matched by its trigger" \
    -- closure_judge "$C" "$(row g lib/ludics/tests/test_a.py "$INITS lib/ludics/tests/test_a.py")"
  printf 'import os\n' >"$L/tests/test_a.py"
  expect_all "...and with the import taken out, the same trigger passes" 0 \
    'PASS: g: 3 files of its import closure, all matched by its trigger' \
    -- closure_judge "$C" "$(row g lib/ludics/tests/test_a.py "$INITS lib/ludics/tests/test_a.py")"
  printf 'import os\n\n\ndef helper() -> None:\n    from . import b\n' >"$L/tests/test_a.py"
  expect_all "...and the package enclosing the guard's own module is part of the closure" 1 \
    'FAIL: g: lib/ludics/tests/__init__.py, a package enclosing lib/ludics/tests/test_a.py, is not matched by its trigger' \
    -- closure_judge "$C" "$(row g lib/ludics/tests/test_a.py 'lib/ludics/__init__.py lib/ludics/tests/test_a.py lib/ludics/tests/b.py lib/ludics/pkg/__init__.py lib/ludics/pkg/c.py')"
  expect_all "a guard of no file trigger is left unjudged, as preflight leaves it to --guards all" 0 \
    'PASS: g: 6 files of its import closure, all matched by its trigger' \
    -- closure_judge "$C" "$(row g lib/ludics/tests/test_a.py "$INITS lib/ludics/tests/test_a.py lib/ludics/tests/b.py lib/ludics/pkg/__init__.py lib/ludics/pkg/c.py")
$(row quiet lib/ludics/pkg/c.py '')"
  expect_all "a file under reads is no root and its \`-m\` words are not read" 0 \
    'PASS: g: 6 files of its import closure, all matched by its trigger' \
    -- closure_judge "$C" "$(row g lib/ludics/tests/test_a.py "$INITS lib/ludics/tests/test_a.py lib/ludics/tests/b.py lib/ludics/pkg/__init__.py lib/ludics/pkg/c.py" 'tool.sh lib/ludics/tests/test_enc.py')"
  expect_all "...and one the closure holds is covered there, since its change makes the guard due" 0 \
    'PASS: g: 6 files of its import closure, all matched by its trigger' \
    -- closure_judge "$C" "$(row g lib/ludics/tests/test_a.py "$INITS lib/ludics/tests/test_a.py lib/ludics/tests/b.py lib/ludics/pkg/__init__.py" lib/ludics/pkg/c.py)"
  # Untracked, and named only as the command, so no other case's trigger roots it.
  printf 'import os\n\n\nfrom ludics.pkg import *\n' >"$L/tests/test_star.py"
  expect_all "a star import from the package is refused as unsupported, naming its line" 2 \
    'guard-import-closure: lib/ludics/tests/test_star.py:4: `from ludics.pkg import *` is unsupported: name the imports' \
    -- closure_judge "$C" "$(row st lib/ludics/tests/test_star.py "$INITS lib/ludics/pkg/__init__.py")"
  rm -f "$L/tests/test_star.py"
  expect_all "a BOM and a coding declaration are read as Python reads them" 0 \
    'PASS: en: 5 files of its import closure, all matched by its trigger' \
    -- closure_judge "$C" "$(row en lib/ludics/tests/test_enc.py "$INITS lib/ludics/tests/test_enc.py lib/ludics/tests/bom.py lib/ludics/tests/latin.py")"
  expect_all "a shim the trigger names makes the module it runs as \`-m\` a root, which no import reaches" 1 \
    'FAIL: s: lib/ludics/pkg/__main__.py, run by run.sh as -m ludics.pkg, is not matched by its trigger' \
    -- closure_judge "$C" "$(row s run.sh 'run.sh lib/ludics/__init__.py lib/ludics/pkg/__init__.py lib/ludics/pkg/c.py')"
  mkdir -p "$L/pkg/__main__" && printf 'data\n' >"$L/pkg/__main__/fixture.txt"
  expect_all "...with a plain __main__/ directory beside the file, which Python does not select, read the same" 1 \
    'FAIL: s: lib/ludics/pkg/__main__.py, run by run.sh as -m ludics.pkg, is not matched by its trigger' \
    -- closure_judge "$C" "$(row s run.sh 'run.sh lib/ludics/__init__.py lib/ludics/pkg/__init__.py lib/ludics/pkg/c.py')"
  : >"$L/pkg/__main__/__init__.py"
  expect "...while a __main__/ package, which shadows the file, is refused as unsupported" \
    2 'run.sh: -m ludics.pkg is unsupported' \
    -- closure_judge "$C" "$(row s run.sh 'run.sh lib/ludics/__init__.py lib/ludics/pkg/__init__.py lib/ludics/pkg/c.py')"
  rm -rf "$L/pkg/__main__"
  expect_all "...and any other \`-m\` target, here a module beside a namespace directory, is refused as unsupported" 2 \
    'guard-import-closure: t: tool.sh: -m ludics.tool is unsupported: the only -m form read is -m ludics.<name>, a package with an __init__.py and a __main__.py file' \
    -- closure_judge "$C" "$(row t tool.sh 'tool.sh lib/ludics/__init__.py lib/ludics/tool/__main__.py')"
  expect "...and a package with no __main__.py, which Python cannot run, is a refusal" \
    2 'run-tests.sh: -m ludics.tests is unsupported' \
    -- closure_judge "$C" "$(row r run-tests.sh 'run-tests.sh')"
  printf 'def scratch(:\n' >"$L/tool/scratch.py"
  expect "an untracked module the trigger matches is no root, as preflight's scope holds no untracked file" \
    0 'PASS: all: ' -- closure_judge "$C" "$(row all lib/ludics/tests/test_a.py 'lib/*')"
  rm -f "$L/tool/scratch.py"
  printf 'def broken(:\n' >"$L/pkg/c.py"
  expect "a file of the closure that does not parse is a refusal, not a pass" \
    2 'lib/ludics/pkg/c.py: cannot be read as Python' \
    -- closure_judge "$C" "$(row g lib/ludics/tests/test_a.py "$INITS lib/ludics/tests/*")"
  expect "...and so is a table line that is not four fields" \
    2 'is not name<TAB>command<TAB>trigger<TAB>reads' -- closure_judge "$C" $'g\tlib/ludics/tests/test_a.py\t'
else
  ko "could not build the import-pin scratch package: its grammar cases would prove nothing"
fi

if gtree guards_scope; then
  printf '# new\n' >"$T/ship-pr/notes.md"
  expect "an untracked Markdown file is not a change the push carries, so it triggers nothing" \
    0 'prompt-fixtures: not run' -- "$PF" --root "$T" --guards changed --base main syntax
  git -C "$T" add ship-pr/notes.md
  expect_line "...and the same file staged is" \
    0 'ran-prompt-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  # Alone in the diff: beside the staged file, the case above would answer for this one.
  git -C "$T" rm -qf ship-pr/notes.md
  printf 'edited\n' >>"$T/routines/README.md"
  expect_line "a routines/ Markdown edit alone runs the prompt guard, since its trigger is every *.md" \
    0 'ran-prompt-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  expect_line "...and its split companion prompt guard, since its own trigger is too" \
    0 'ran-prompt-checks-fixtures' -- "$PF" --root "$T" --guards changed --base main syntax
  expect "a base that cannot be resolved runs the triggered guards rather than guessing" \
    0 'prompt-fixtures: due (cannot tell what changed: no such commit: nosuch' \
    -- "$PF" --root "$T" --guards changed --base nosuch syntax
  if command -v python3 >/dev/null 2>&1; then
    expect_line "--guards all runs every guard, the Python ones under python3" \
      0 'ran-reporters' -- "$PF" --root "$T" --guards all syntax
    expect_line "...the last of them included" 0 'ran-python-shards' -- "$PF" --root "$T" --guards all syntax
    guard_count=$(awk 'NF { n++ } END { print n + 0 }' <<<"$guard_commands")
    case "$guard_count" in
    ''|*[!0-9]*|0)
      ko "could not derive a positive guard count from preflight.sh guards (got '$guard_count')"
      ;;
    *)
      expect_line "...and each one is a step of the summary" \
        0 "preflight: $((guard_count + 1)) passed, 0 failed, 0 skipped; warned: head" \
        -- "$PF" --root "$T" --guards all syntax
      ;;
    esac
  else
    ok "SKIP: no python3, so the --guards all controls do not run here (CI runs them)"
  fi
  expect_line "a guard named on the command line runs whatever the mode" \
    0 'ran-base-helper-fixtures' -- "$PF" --root "$T" base-helper-fixtures
  rm "$T/scripts/test-py.sh"
  expect "...and one whose suite is missing fails rather than passing over it" \
    1 'py-wrapper: FAIL (scripts/test-py.sh is not there' -- "$PF" --root "$T" py-wrapper
else
  ko "could not build the guard scope repository: the cases below would prove nothing"
fi

# Negative control (#1388): a guard whose name prefixes another (`prompt-fixtures` against
# `prompt-fixtures-checks`) must not match when its trigger is removed and only the longer guard
# runs. Bare substring matching (`grep -qF`) passes this vacuously.
mkdir -p "$TMP/prefix_guard/scripts"
awk '
  /^  "prompt-fixtures:/ {
    print "  \"prompt-fixtures:lib/ludics/tests/test_checkprompts_cli.py:\""
    print "  \"prompt-fixtures-checks:lib/ludics/tests/test_checkprompts_cli_checks.py:*.md\""
    next
  }
  /^  "prompt-checks-fixtures:/ { next }
  { print }
' "$PF" >"$TMP/prefix_guard/scripts/preflight.sh"
chmod +x "$TMP/prefix_guard/scripts/preflight.sh"
PREFIX_PF="$TMP/prefix_guard/scripts/preflight.sh"
prefix_guards=$("$PREFIX_PF" guards)
if grep -Fqx -- $'prompt-fixtures\tlib/ludics/tests/test_checkprompts_cli.py\t\t' <<<"$prefix_guards" &&
  grep -Fqx -- $'prompt-fixtures-checks\tlib/ludics/tests/test_checkprompts_cli_checks.py\t*.md\t' <<<"$prefix_guards" &&
  gtree guards_prefix "$PREFIX_PF"; then
  printf '\n# edited\n' >>"$T/ship-pr/SKILL.md"
  expect_line "a longer guard whose name extends another runs when its trigger matches" \
    0 'ran-prompt-fixtures-checks' -- "$PREFIX_PF" --root "$T" --guards changed --base main syntax
  expect "...while the prefix-named guard whose trigger was removed is reported not run" \
    0 'not run here: prompt-fixtures' -- "$PREFIX_PF" --root "$T" --guards changed --base main syntax
  probe_verdict=$(expect_line "probe" 0 'ran-prompt-fixtures' -- "$PREFIX_PF" --root "$T" --guards changed --base main syntax)
  case "$probe_verdict" in
  "FAIL: probe (rc=0 want 0; want line /ran-prompt-fixtures/)"*)
    ok "...and expect_line does not let ran-prompt-fixtures-checks satisfy ran-prompt-fixtures"
    ;;
  *)
    ko "expect_line let a longer guard's marker satisfy a prefix-named guard whose trigger was removed -- $probe_verdict"
    ;;
  esac
else
  ko "could not build the prefix-guard control: the negative control would prove nothing"
fi
tree guards_nogit
expect "a root that is not a git work tree runs the triggered guards rather than guessing" \
  1 'is not the root of a git work tree; running it rather than guessing' \
  -- "$PF" --root "$T" --guards changed syntax
expect "an unknown guard mode is a usage error" 2 "--guards takes all, changed or none" -- "$PF" --root "$T" --guards sometimes
expect "a guard name is no step and no query word, and the table says so" 0 'prompt-fixtures	lib/ludics/tests/test_checkprompts_cli.py	*.md' -- "$PF" guards
if patch_table guardclash "  'prompt-fixtures:-'"; then
  expect "a step named like a guard is refused, since either may be named on the command line" \
    2 "names 'prompt-fixtures' twice" -- "$TMP/guardclash/scripts/preflight.sh" steps
else
  ko "could not patch a guard-named step into a copy of preflight.sh"
fi

# --- bidi-controls step end to end ------------------------------------------------------------
#
# Runs the real scripts/check-bidi-controls.sh through preflight.sh against a scratch git tree:
# literal U+202E in a tracked file fails preflight naming file/line/code-point, escaped \u202e
# passes, and literal U+FFFD warns without failing (ludics#1404).

tree bidi_step
cp "$ROOT/scripts/check-bidi-controls.sh" "$T/scripts/check-bidi-controls.sh"
cp "$ROOT/scripts/py" "$T/scripts/py"
ln -s "$ROOT/lib" "$T/lib"
printf 'clean = "\\u202e"\n' >"$T/note.py"
if git -C "$T" init -q >/dev/null 2>&1 &&
  git -C "$T" add scripts/ok.sh ship-pr/hooks/hook.sh askill/scripts/s.sh scripts/repair.ps1 note.py >/dev/null 2>&1; then
  ok "the bidi-controls scratch repository could be built"
  expect "a clean tracked tree with escaped bidi passes preflight bidi-controls" \
    0 'bidi-controls: PASS' -- "$PF" --root "$T" bidi-controls
  printf 'warn = "\357\277\275"\n' >>"$T/note.py"
  expect "literal U+FFFD warns without failing preflight bidi-controls" \
    0 'warning: literal U+FFFD (REPLACEMENT CHARACTER)' -- "$PF" --root "$T" bidi-controls
  printf 'bad = "\342\200\256"\n' >>"$T/note.py"
  expect "literal U+202E in a tracked file fails preflight bidi-controls naming location and code point" \
    1 'note.py:3:8: refused literal U+202E (RIGHT-TO-LEFT OVERRIDE)' -- "$PF" --root "$T" bidi-controls
  expect "...and reports bidi-controls: FAIL" \
    1 'bidi-controls: FAIL' -- "$PF" --root "$T" bidi-controls
else
  ko "could not build the bidi-controls scratch repository: these cases would prove nothing"
fi
expect "bidi-controls and bidi-fixtures are registered in preflight steps" \
  0 'bidi-controls	scripts/check-bidi-controls.sh' -- "$PF" steps
expect "...including bidi-fixtures" \
  0 'bidi-fixtures	scripts/test-check-bidi-controls.sh' -- "$PF" steps

# --- mkdir-claims step end to end -------------------------------------------------------------
#
# Runs the real scripts/check-mkdir-claims.sh through preflight.sh against a scratch git tree: a
# tracked script whose mkdir is marked passes, and the same script with the mark gone fails the
# step naming file and line (ludics#973).

tree mkdir_step
cp "$ROOT/scripts/check-mkdir-claims.sh" "$T/scripts/check-mkdir-claims.sh"
cp "$ROOT/scripts/py" "$T/scripts/py"
ln -s "$ROOT/lib" "$T/lib"
printf '%s\n' '#!/usr/bin/env bash' 'mkdir "$1" # mkdir-not-a-claim: the caller owns the parent' >"$T/scripts/ok.sh"
if git -C "$T" init -q >/dev/null 2>&1 &&
  git -C "$T" add scripts/ok.sh ship-pr/hooks/hook.sh askill/scripts/s.sh scripts/repair.ps1 >/dev/null 2>&1; then
  ok "the mkdir-claims scratch repository could be built"
  expect "a marked mkdir passes preflight mkdir-claims" \
    0 'mkdir-claims: PASS' -- "$PF" --root "$T" mkdir-claims
  printf '%s\n' '#!/usr/bin/env bash' 'mkdir "$1"' >"$T/scripts/ok.sh"
  expect "the same mkdir unmarked fails preflight mkdir-claims naming its location" \
    1 'scripts/ok.sh:2:1: refused mkdir without -p' -- "$PF" --root "$T" mkdir-claims
  expect "...and reports mkdir-claims: FAIL" \
    1 'mkdir-claims: FAIL' -- "$PF" --root "$T" mkdir-claims
else
  ko "could not build the mkdir-claims scratch repository: these cases would prove nothing"
fi
expect "mkdir-claims is registered in preflight steps" \
  0 'mkdir-claims	scripts/check-mkdir-claims.sh' -- "$PF" steps
expect "...including mkdir-fixtures" \
  0 'mkdir-fixtures	scripts/test-check-mkdir-claims.sh' -- "$PF" steps

# --- ps-pipes step end to end ----------------------------------------------------------------
#
# Runs the real scripts/check-ps-pipes.sh through preflight.sh against a scratch git tree: a
# tracked script whose ps pipe ends in an END-only awk passes, and the same pipe with the awk
# exiting at its match fails the step naming file and line (ludics#926). The planted pipes spell
# ps through PS_WORD, so this file's own text holds no ps pipe for the sweep of this checkout.

PS_WORD=ps
tree ps_step
cp "$ROOT/scripts/check-ps-pipes.sh" "$T/scripts/check-ps-pipes.sh"
cp "$ROOT/scripts/py" "$T/scripts/py"
ln -s "$ROOT/lib" "$T/lib"
printf '%s\n' '#!/usr/bin/env bash' "x=\$($PS_WORD -A | awk 'END { print NR }')" >"$T/scripts/ok.sh"
if git -C "$T" init -q >/dev/null 2>&1 &&
  git -C "$T" add scripts/ok.sh ship-pr/hooks/hook.sh askill/scripts/s.sh scripts/repair.ps1 >/dev/null 2>&1; then
  ok "the ps-pipes scratch repository could be built"
  expect "an END-only awk after ps passes preflight ps-pipes" \
    0 'ps-pipes: PASS' -- "$PF" --root "$T" ps-pipes
  printf '%s\n' '#!/usr/bin/env bash' "x=\$($PS_WORD -A | awk '{ print; exit }')" >"$T/scripts/ok.sh"
  expect "the same pipe exiting at its match fails preflight ps-pipes naming its location" \
    1 "scripts/ok.sh:2:5: refused ps pipe: awk's exit at 2:27" -- "$PF" --root "$T" ps-pipes
  expect "...and reports ps-pipes: FAIL" \
    1 'ps-pipes: FAIL' -- "$PF" --root "$T" ps-pipes
else
  ko "could not build the ps-pipes scratch repository: these cases would prove nothing"
fi
expect "ps-pipes is registered in preflight steps" \
  0 'ps-pipes	scripts/check-ps-pipes.sh' -- "$PF" steps
expect "...including ps-pipe-fixtures" \
  0 'ps-pipe-fixtures	scripts/test-check-ps-pipes.sh' -- "$PF" steps

# --- silent-setup step end to end ------------------------------------------------------------
#
# Runs the real scripts/check-silent-setup.sh through preflight.sh: a launcher suite whose setup
# step goes through setup_step passes, and the same step with both streams discarded fails the step
# naming file and line (#1100). Beside it, each half of the grammar alone, which the guard's header
# puts outside its boundary, and a suite that is not there, which is no pass.

tree silent_step
cp "$ROOT/scripts/check-silent-setup.sh" "$T/scripts/check-silent-setup.sh"
expect "silent-setup with no launcher suite to read fails, not passes" \
  1 'check-silent-setup.sh: could not read issue-wave/scripts/test-fleet-worker.sh' -- "$PF" --root "$T" silent-setup
mkdir -p "$T/issue-wave/scripts"
launcher="$T/issue-wave/scripts/test-fleet-worker.sh"
printf '%s\n' '#!/usr/bin/env bash' 'setup_step "no clone (setup)" git clone a b' \
  'git clone a b >/dev/null 2>&1 || ko "the clone under test"' 'git clone a b >/dev/null || ko "no clone (setup)"' >"$launcher"
expect "a setup_step, a silent step with no tag and a tagged one that keeps stderr pass silent-setup" \
  0 'silent-setup: PASS' -- "$PF" --root "$T" silent-setup
printf '%s\n' 'git clone a b >/dev/null 2>&1 || ko "no clone (setup)"' >>"$launcher"
expect "a silent setup step fails preflight silent-setup naming its location" \
  1 'issue-wave/scripts/test-fleet-worker.sh:5: silent setup step, use setup_step: git clone a b' -- "$PF" --root "$T" silent-setup
expect "...and reports silent-setup: FAIL" \
  1 'silent-setup: FAIL' -- "$PF" --root "$T" silent-setup
expect "silent-setup is registered in preflight steps" \
  0 'silent-setup	scripts/check-silent-setup.sh' -- "$PF" steps

# --- mac-addresses step end to end -----------------------------------------------------------
#
# Runs the real scripts/check-mac-addresses.sh through preflight.sh against a scratch git tree: a
# tracked file with placeholders passes, and the same file with a hardware address fails the step
# naming its place, not the address (ludics#2110). The address is of RFC 7042's documentation range
# and assembled here, so this file holds none. The file's name is one git quotes: a sweep that read
# the quoted form would find no such file.

tree mac_step
cp "$ROOT/scripts/check-mac-addresses.sh" "$T/scripts/check-mac-addresses.sh"
cp "$ROOT/scripts/py" "$T/scripts/py"
ln -s "$ROOT/lib" "$T/lib"
mac_file="$T/$(printf 'conf\nig-con\303\251.sh')"
mac_leak=$(printf '00%s00%s5E%s00%s53%s01' : : : : :)
printf 'eth=00:00:00:00:00:01\nwifi=aa-bb-cc-00-00-01\n' >"$mac_file"
if git -C "$T" init -q >/dev/null 2>&1 && git -C "$T" add -- "$mac_file" >/dev/null 2>&1; then
  ok "the mac-addresses scratch repository could be built"
  expect "placeholders in a tracked file pass preflight mac-addresses" \
    0 'mac-addresses: PASS' -- "$PF" --root "$T" mac-addresses
  printf 'eth=%s\n' "$mac_leak" >>"$mac_file"
  expect "a hardware address in a tracked file fails preflight mac-addresses naming its place" \
    1 ':3:5: refused hardware address' -- "$PF" --root "$T" mac-addresses
  expect "...and reports mac-addresses: FAIL" \
    1 'mac-addresses: FAIL' -- "$PF" --root "$T" mac-addresses
  case "$("$PF" --root "$T" mac-addresses 2>&1)" in
  *"$mac_leak"*) ko "...but its output repeats the address" ;;
  *) ok "...without repeating the address" ;;
  esac
else
  ko "could not build the mac-addresses scratch repository: these cases would prove nothing"
fi
expect "mac-addresses is registered in preflight steps" \
  0 'mac-addresses	scripts/check-mac-addresses.sh' -- "$PF" steps

# --- the recursion guard on this very suite ---------------------------------------------------
#
# preflight runs this file as its `preflight-fixtures` step, and this file runs preflight. The
# loop cannot form today -- every call here is a query or a named step, never the bare all-run --
# and the guard is what keeps that true of a call some later round adds.

expect "preflight refuses to run this suite from inside a run of this suite" \
  1 'must not be run by it again' -- env PREFLIGHT_IN_FIXTURES=1 "$PF" preflight-fixtures
expect "...and the step is in the table, so the pin reads it like any other check" \
  0 'preflight-fixtures	scripts/test-preflight.sh' -- "$PF" steps

# --- the checkout this suite runs in ------------------------------------------------------------

expect "this checkout's file list holds the script itself" 0 'scripts/preflight.sh' -- "$PF" files

echo
echo "$pass passed, $fail failed"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

#!/usr/bin/env bash
# Exercises run-against-base.sh against a scratch repo: a bare origin whose main is a base
# commit carrying a buggy toy library and its suite, and a clone whose WORKING TREE fixes the
# library and adds a case to the suite that the base's library fails. What it pins:
#   - the helper runs the working tree's suite against the base's library and reports the base
#     failure -- the suite's own exit status and its pass/fail line -- while the same suite passes
#     in the working tree (the control that the failure is the base's, not the suite's);
#   - only the suite is copied: the working tree's fixed library never reaches the base run;
#   - the base copy is a real git checkout (the `git archive` shape broke a case in the
#     2026-09-28 wave), a suite new in the working tree runs too, and suite arguments pass through;
#   - --base <ref> picks another base, and a fixed one passes;
#   - a refusal (unknown ref, a suite outside the checkout) exits 125, never the suite's status;
#   - every exit path, TERM and INT during the run included, leaves no worktree registered, no
#     scratch directory under RUN_AGAINST_BASE_DIR, the suite process gone, and the checkout's
#     status as it was;
#   - without RUN_AGAINST_BASE_DIR the tree is under the home volume's state directory
#     (XDG_STATE_HOME, else HOME), never under $TMPDIR, and goes on exit and on TERM alike; a
#     killed run's directory there is named and never removed, a live run's is not named; no
#     directory to be had is 125 (#1751);
#   - nothing the suite does holds the helper: a suite that ignores TERM is killed after the grace,
#     an orphan that inherited its output is stopped with it, and a worktree it locked still goes;
#     a left-behind child with a TERM cleanup of its own gets the whole grace to finish it;
#   - whatever the base keeps on the suite's path -- a symlink out of the checkout at the leaf or
#     at a parent, a directory where the suite now is -- is replaced, never followed or written
#     through, and nothing is created outside the worktree;
#   - a suite named with a leading dash, or ending in a newline, runs that very file; a `--`
#     directory on the suite's path installs; a working-tree suite that is a symlink is refused
#     rather than followed;
#   - a path inside .git is refused, and a suite that cannot be started (a missing interpreter,
#     directly or behind `#!/usr/bin/env <prog>` or `env -S <prog> ...`, a bare or absolute
#     name) exits 125 rather than its exec error's 126/127; every other env form (PATH=, a quoted
#     or relative program, --split-string=) runs unchecked, and its 126/127 is marked (#459);
#   - a NUL byte in the suite's output leaves its tally on the result line (#459);
#   - an unreadable directory the suite leaves behind does not leak the scratch;
#   - git's repository-local variables exported by the caller (GIT_DIR, GIT_WORK_TREE,
#     GIT_INDEX_FILE) reach neither the suite nor the helper's own git commands;
#   - a sparse source checkout still gets a complete base (and stays sparse itself), another
#     worktree's registration is never pruned, and a base's submodules are named on the result;
#   - a second signal during the cleanup does not cut the teardown short;
#   - a capture held open past the drain by a holder outside the group exits 125 and names it,
#     while one whose reader lost its last writer's EOF is released by the drain (#479);
#   - RUN_AGAINST_BASE_GRACE is validated up front, and a suite's own 125 exits 1;
#   - --also carries a named working-tree file (a fixture library) into the base, and nothing
#     else; --mutate edits a file inside the throwaway worktree only -- by default a snapshot of
#     the working tree, uncommitted edits included -- and refuses a mutation that changes nothing;
#   - --timeout / RUN_AGAINST_BASE_TIMEOUT stops a hanging suite's group and reports the base as
#     failing (124), a suite ignoring TERM included, while one inside the timeout is judged as ever;
#   - a lib/ unit file runs through the base's scripts/py as `-m unittest <module>` with no
#     PYTHONPATH from the caller, reaching its own verdict (relative imports included); scripts/py
#     finding no interpreter, or hanging past --timeout while it looks, is 125, and so is a base
#     scripts/py that cannot run; a base without one falls back to python3 and says so; a lib/ path CI's discovery never runs (no
#     module name, not test_*.py, outside a package) is refused; unittest's exit 5 (NO TESTS RAN,
#     e.g. a pytest-style `-k "a or b"` or unmatched `-k`) exits 125 with the corrected command,
#     never a suite exit (#1338), and so does a test name unittest cannot load, unless the module
#     is there and its own import fails (#1622), before any test runs (#2027); a test an import error
#     ended is named beside the result line, and one that only quotes such an error is not (#2027); a *.py outside lib/ runs under python3; any suite (shell or *.py)
#     whose first suite argument is a bare `--` exits 125 with the corrected command without `--`
#     and the `--command` verbatim form (#1296, #1338);
#   - the options may come before the suite path or --command as well as after (#1449): leading
#     options with neither exit 125 with the usage, and with a `--` but no --command, with both
#     retries (the suite form without the `--`, and --command);
#   - --command runs a project's runner (a PATH program, or the run tree's copy of a checkout
#     file, the working tree's only when --also carries it) from the root of the run's tree, its
#     argv after the required `--` verbatim; the malformed forms, a program not found or not
#     startable, and a missing env interpreter exit 125, a hang 124 (#765); an absolute executable
#     outside the checkout exits 125 with the corrected `env` (or `sh -c` on `=`) command, while a
#     symlink into the checkout is refused without suggesting `env` (#1296);
#   - --revert <commit> <path> undoes that commit's change under the path in the throwaway tree
#     (the working-tree snapshot without --base): the change's other files and later independent
#     edits stay, added files go and modes return, overlapping commits revert newest first, and a
#     revert precedes the mutations; an unknown, merge, root or out-of-history commit, a path it
#     does not change (paths are literal), a symlink change and an overlapped patch exit 125; the
#     live tree's files, index and stash are untouched (#765);
#   - a plain base run that carries every file the branch changes warns that it is the branch's
#     own run; a mutant run, or a branch with an uncarried change (untracked included), does not
#     (#501);
#   - --tally <ERE> / RUN_AGAINST_BASE_TALLY makes the last matching line the result line's
#     verdict, and a run with no matching line says so instead of showing its last line; an empty
#     or malformed pattern, and --red without --mutants, exit 125 (#779);
#   - every --red given counts, each checked alone, and RUN_AGAINST_BASE_RED counts when none is given; a
#     --mutants or --check-mutants after the suite's own arguments exits 125 with the corrected command, or
#     beside a stray `--` in words, and nothing runs (#2325);
#   - an argument that is an absolute path to a tracked file of the checkout, whole or after the word's first
#     `=`, through a symlink or in another case too, exits 125 with the spelling from the root and runs
#     nothing, in a plain run, --mutate, a batch (a mutant's `args` included) and the command form; one to
#     a build output reaches the suite (#2431);
#   - a run that made its tree ends with a line of its own naming the full commit it ran on, or the snapshot,
#     the working tree's HEAD and state, and the exit status, a refusal and a TERM included; a batch has one; in a
#     bg-run.sh run it is in a file of its own in the run directory too, which no output of the suite and no helper
#     that the suite runs reaches, and helpers side by side each leave theirs whole (#2438);
#   - red lines are those of the command's own output: this helper's words after an unended last line are none (#2438);
#   - a mutant whose build failed, by a line that --build-failed or RUN_AGAINST_BASE_BUILD_FAILED names, is
#     reported so, in either form of batch, with the exit status it has without the option (#2411);
#   - --mutants <file> runs one mutant per line (comments and blanks skipped) and reports each as
#     killed with its red lines (at most 10 listed; this helper's own lines never count), killed
#     with nothing red, timed out, SURVIVED or refused, with the closing count and exit 125 / 1 /
#     0; a --mutate, --base, --timeout or --tally beside it reaches every run; a bad line (no
#     expression, a file --mutate refuses, an expression sed refuses, a carriage return), an empty
#     list and a missing one exit 125 before any run; TERM or INT mid-batch stops the run in
#     flight, its suite and its worktree, and starts no further mutant (#779);
#   - the report ends in the PR-body table; a *.toml spec runs the tree with no mutant first, and
#     a mutant whose run fails without naming its test is MISSED, exit 1; a stale anchor, a bad
#     spec, one not named *.toml (#1967) and a tree that fails unmutated exit 125 before any mutant (#1622);
#     with no --timeout a mutant that never ends is stopped at a multiple of the unmutated run's time (#2027);
#   - each run's worktree has a name of its own, so git's administrative directory does too (#2027);
#   - a `git worktree add` that read another's empty commondir is made again, at most five times in
#     all, and one that failed in any other way is not (#2131).
#   - started with SIGINT ignored, as by a script's `&`, the helper runs nothing and exits 125, and
#     this suite itself refuses to start, in one line (#2108);
#   - a mutant whose processes hold more than the memory limit is stopped, those in sessions of their
#     own too, and those of its group that outlive it, and named: exit 123, 8192 MiB by default, RUN_AGAINST_BASE_MEMORY otherwise, 0 none;
#     a batch whose unmutated run does not fit is refused, a suite's own 123 exits 1, and a run whose
#     processes cannot be read is stopped with 125 (#2108);
#   - a mutant's suite gets a TMPDIR of its own, which goes with it, on a signal too (#2108);
#   - a table's heading calls a tree git only warned about unreadable, not clean (#2108);
#   - --jobs <n> gives the report and exit status of a batch without it, from at most <n> runs at once,
#     each one's output whole, and a table whose rows name the commit; the count is lowered to what
#     fits the box's memory; a bad one, one of which not even one fits, or one with no memory limit or
#     no --mutants, exits 125; the runs with no mutant share that count, all of them before the first mutant,
#     and one that fails ends the others (#2325); after a suite path it is the suite's word, and an exported JOBS is the
#     suite's too; TERM and INT end every run then going (#2183);
#   - the command of a run, of a batch and of one side by side gets the caller's value of every variable
#     whose name stands anywhere in the helper's own text (#2238);
#   - --check-mutants names every mutant of a spec that does not apply, one spelled wrongly included,
#     with 125, says so with 0 when all do, and runs nothing either way (#2238);
#   - a spec's mutant with `args` runs with these in place of the command line's, and each distinct list
#     has its own run with no mutant, cap and lines already red; the helper takes none of these words for
#     an option of its own; a batch with no suite arguments says that the whole suite runs (#2238);
#   - this suite runs the sections it is given and refuses a name that matches none, reads nothing a
#     BASH_ENV file prints, and ends the helpers it runs when it is stopped itself (#2183).
#
# Usage: test-run-against-base.sh [section ...]          (exit 0 all pass, 1 otherwise)
#        test-run-against-base.sh --list [section ...]   (the sections the same arguments run)
#
# With no arguments every section runs. Each argument selects every section whose name contains it, as
# in test-fleet-worker.sh, and one that matches none is refused before anything runs (#2183), so a
# mutant of one part of the helper runs that part's cases alone. The scratch repository is made
# whatever is selected, and a section reads nothing that another one left.

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command (ludics-lite#10, #247).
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
# So do the helper's own settings, which its batch over this suite hands down: a case sets its own.
unset RUN_AGAINST_BASE_DIR RUN_AGAINST_BASE_TIMEOUT RUN_AGAINST_BASE_TALLY RUN_AGAINST_BASE_RED RUN_AGAINST_BASE_BUILD_FAILED \
  RUN_AGAINST_BASE_GRACE RUN_AGAINST_BASE_TEE_DRAIN RUN_AGAINST_BASE_CAP_FLOOR RUN_AGAINST_BASE_MEMORY
# And the run directory of this suite's own batch: each helper below would leave its closing line there (#2438).
unset BG_RUN_DIR
# And a startup file: every bash below would run it first, and one that prints would stand in what a
# case reads, the SIGINT probe's output first of all (#2183).
unset BASH_ENV
# The sections, in the order they run. The foot holds this list to the sections that ran.
SECTIONS=(
  "base run"
  "base refs"
  "refusals"
  "live paths"
  "worktree add"
  "signals"
  "scratch location"
  "leftovers"
  "paths and interpreters"
  "output capture and grace"
  "checkout shapes"
  "also"
  "mutate"
  "timeout"
  "python suites"
  "command form"
  "caller's environment"
  "closing line"
  "tally"
  "mutants (sed lines)"
  "mutants (signals)"
  "mutants (table)"
  "mutants (spec)"
  "mutants (arguments)"
  "mutants (memory limit)"
  "mutants (TMPDIR)"
  "mutants (spec refusals)"
  "mutants (check only)"
  "mutants (side by side)"
  "revert"
  "carried-everything warning"
  "this suite"
)
LIST=
WANTED=()
for arg in "$@"; do
  case "$arg" in
  --list) LIST=1 ;;
  -*)
    printf 'FAIL: unknown option: %q\n' "$arg" >&2
    exit 1
    ;;
  *)
    matched=
    for name in "${SECTIONS[@]}"; do case "$name" in *"${arg:-(empty)}"*) matched=1 ;; esac; done
    [ -n "$matched" ] || {
      printf 'FAIL: no section matches: %q (--list prints the names)\n' "$arg" >&2
      exit 1
    }
    WANTED+=("$arg")
    ;;
  esac
done
# selected NAME: whether this run takes that section.
selected() {
  local arg
  [ "${#WANTED[@]}" -gt 0 ] || return 0
  for arg in "${WANTED[@]}"; do case "$1" in *"$arg"*) return 0 ;; esac; done
  return 1
}
DUE=
for name in "${SECTIONS[@]}"; do ! selected "$name" || DUE="$DUE$name"$'\n'; done
[ -z "$LIST" ] || {
  printf '%s' "$DUE"
  exit 0
}
HERE=$(cd "$(dirname "$0")" && pwd -P)
RAB="$HERE/run-against-base.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/run-against-base-test.XXXXXX") || exit 1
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
# stop_started: ends what this suite started and still runs as it leaves. A signal to the suite reaches
# no helper in a process group of its own, and none at all when it is sent to the suite alone (#2183).
# Each gets TERM, on which a helper stops its suite and removes its tree, then KILL past the 45 s that
# the cases give a helper for that. BOUNDARY: the descendants of this shell, as ps shows them then; a
# process whose parent has exited is seen no more. The one that test-escape.sh makes ends by itself; and
# a helper in the suite's own group whose $(...) died of a signal to that group had the signal too. Bash
# 3.2 comes here only once such a $(...) has ended, and its helper with it.
stop_started() {
  local pids pid left i
  trap '' INT TERM HUP
  # ps-pipe-ok: awk reads to its END; only its -v operand expands
  pids=$(ps -A -o pid=,ppid= 2>/dev/null | awk -v me="$$" '
    { parent[$1] = $2 }
    END {
      ours[me] = 1
      do {
        more = 0
        for (p in parent) if (!(p in ours) && (parent[p] in ours)) more = ours[p] = 1
      } while (more)
      for (p in ours) if (p != me) print p
    }')
  # shellcheck disable=SC2086 # one pid per word
  kill -TERM $pids 2>/dev/null
  for i in $(seq 1 450); do
    left=
    for pid in $pids; do
      case $(ps -o stat= -p "$pid" 2>/dev/null) in '' | Z*) ;; *) left="$left $pid" ;; esac
    done
    [ -n "$left" ] || return 0
    sleep 0.1
  done
  # shellcheck disable=SC2086 # one pid per word
  kill -KILL $left 2>/dev/null
}
trap 'suite_rc=$?; stop_started; rm -rf "$TMP"; suite_foot "$suite_rc"' EXIT
# A shell without job control starts `suite &` with SIGINT ignored, and bash cannot trap a signal
# ignored on entry: the INT cases would fail, and dozens after them. A child inherits the ignore, so
# it survives its own INT exactly when these cases cannot run. Below the trap, where test-suite-foot.sh
# plants its early exit: that probe runs no INT case, and stands under an ignored one.
# shellcheck disable=SC2016 # expanded by the inner bash
if [ -n "$("$BASH" -c 'kill -INT $$; echo ignored' 2>/dev/null)" ]; then
  printf '%s\n' "FAIL: SIGINT is ignored here (a script's \`&\` does that), so the INT cases cannot run: run this suite in the foreground or from Python" >&2
  exit 1
fi

pass=0
fail=0
ok() {
  pass=$((pass + 1))
  printf '%s\n' "PASS: $*"
}
ko() {
  fail=$((fail + 1))
  printf '%s\n' "FAIL: $*"
}
# section NAME: whether this run takes the section; every one below is `section "..." && { ... }`.
RAN=
section() {
  selected "$1" || return 1
  RAN="$RAN$1"$'\n'
  printf '%s\n' "--- $1 ($(date +%T))"
}

g() { git -c user.name=t -c user.email=t@example.invalid -c init.defaultBranch=main "$@"; }

# The helper's scratch directories go here, so "nothing left behind" is a directory listing.
HTMP="$TMP/htmp"
mkdir -p "$HTMP"

g init -q --bare "$TMP/origin.git"
R="$TMP/repo"
g init -q "$R"
mkdir -p "$R/scripts"
cat >"$R/scripts/lib.sh" <<'EOF'
add() { echo $(($1 - $2)); }
EOF
cat >"$R/scripts/test-toy.sh" <<'EOF'
#!/usr/bin/env bash
HERE=$(cd "$(dirname "$0")" && pwd -P)
. "$HERE/lib.sh"
pass=0; fail=0
[ "$(add 2 0)" = 2 ] && pass=$((pass + 1)) || { fail=$((fail + 1)); echo "FAIL: add 2 0"; }
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
EOF
chmod +x "$R/scripts/test-toy.sh"
g -C "$R" add -A
g -C "$R" commit -qm base
g -C "$R" remote add origin "$TMP/origin.git"
g -C "$R" push -q origin main
g -C "$R" fetch -q origin
BASE_SHA=$(git -C "$R" rev-parse HEAD)

# A fixed library committed on a side branch, for --base.
g -C "$R" checkout -qb fixed
printf '%s\n' 'add() { echo $(($1 + $2)); }' >"$R/scripts/lib.sh"
g -C "$R" commit -qam fix
g -C "$R" checkout -q main

# A base that keeps a suite path as a symlink to a file outside the checkout.
printf '%s\n' 'VICTIM' >"$TMP/victim.sh"
g -C "$R" checkout -qb linked
ln -s "$TMP/victim.sh" "$R/scripts/test-link.sh"
# ...a parent directory kept as a symlink out of the checkout, and a directory where the working
# tree has a suite file.
mkdir -p "$TMP/outdir" "$R/scripts/test-dir"
ln -s "$TMP/outdir" "$R/scripts/lnk"
printf 'x\n' >"$R/scripts/test-dir/x"
# ...and a directory that is a submodule (a gitlink) in the base and an ordinary one now.
g -C "$R" add -A
g -C "$R" update-index --add --cacheinfo "160000,$BASE_SHA,scripts/subdir"
g -C "$R" commit -qm link
g -C "$R" checkout -q main

# The working tree: the fix, plus a case the base fails, a git probe, and an argument echo.
printf '%s\n' 'add() { echo $(($1 + $2)); }' >"$R/scripts/lib.sh"
cat >"$R/scripts/test-toy.sh" <<'EOF'
#!/usr/bin/env bash
HERE=$(cd "$(dirname "$0")" && pwd -P)
. "$HERE/lib.sh"
pass=0; fail=0
[ "$(add 2 0)" = 2 ] && pass=$((pass + 1)) || { fail=$((fail + 1)); echo "FAIL: add 2 0"; }
[ "$(add 2 3)" = 5 ] && pass=$((pass + 1)) || { fail=$((fail + 1)); echo "FAIL: add 2 3"; }
top=$(git -C "$HERE" rev-parse --show-toplevel 2>/dev/null) || top=NONE
echo "TOPLEVEL=$(cd "$top" 2>/dev/null && pwd -P || echo NONE) HERE=$HERE"
echo "ARGS=[$*]"
case "${1-}" in
--slow) echo "$$" >"$2"; exec sleep 60 ;;
--stubborn) trap '' TERM; echo "$$" >"$2"; while :; do sleep 1; done ;;
--orphan) sleep 60 & echo "$!" >"$2" ;;
--graceful)
  # The ready file is the handshake: the suite exits only once the child's TERM trap is armed,
  # or the helper's TERM can land before it and the default action skips the cleanup.
  ( trap 'sleep 1; echo done >"$2"; exit 0' TERM; : >"$2.ready"; sleep 60 & wait ) >/dev/null 2>&1 &
  for i in $(seq 1 300); do [ -e "$2.ready" ] && break; sleep 0.1; done ;;
--rc125) exit 125 ;;
--rc124) exit 124 ;;
--rc123) exit 123 ;;
--lockout) mkdir -p "$HERE/sealed/d" && : >"$HERE/sealed/d/f" && chmod 000 "$HERE/sealed/d" ;;
--lock) git -C "$HERE" worktree lock "$(git -C "$HERE" rev-parse --show-toplevel)" ;;
esac
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
EOF
cat >"$R/scripts/test-new.sh" <<'EOF'
#!/usr/bin/env bash
echo "1 passed, 0 failed"
EOF
chmod +x "$R/scripts/test-new.sh"
cat >"$R/scripts/test-link.sh" <<'EOF'
#!/usr/bin/env bash
echo "1 passed, 0 failed"
EOF
chmod +x "$R/scripts/test-link.sh"
cp -p "$R/scripts/test-link.sh" "$R/scripts/-check.sh"
mkdir -p "$R/scripts/subdir"
cp -p "$R/scripts/test-link.sh" "$R/scripts/subdir/test-insub.sh"
# A name ending in a newline, beside the same name without it (which must not be the one run).
cp -p "$R/scripts/test-link.sh" "$R/scripts/test-nl.sh"$'\n'
printf '#!/usr/bin/env bash\necho "WRONG FILE"\nexit 3\n' >"$R/scripts/test-nl.sh"
chmod +x "$R/scripts/test-nl.sh"
printf '#!/usr/bin/env run-against-base-no-such-interpreter\nexit 1\n' >"$R/scripts/test-envmiss.sh"
chmod +x "$R/scripts/test-envmiss.sh"
printf '#!/usr/bin/env -S run-against-base-no-such-interpreter --flag\nexit 1\n' >"$R/scripts/test-envS.sh"
chmod +x "$R/scripts/test-envS.sh"
printf '#!/usr/bin/env -S bash -e\necho "ARGS=[$*]"\necho "1 passed, 0 failed"\n' >"$R/scripts/test-envSok.sh"
chmod +x "$R/scripts/test-envSok.sh"
mkdir -p "$TMP/interp-bin"
printf '#!/bin/sh\nexec bash "$@"\n' >"$TMP/interp-bin/rab-private-interp"
chmod +x "$TMP/interp-bin/rab-private-interp"
printf '#!/usr/bin/env -S PATH=/definitely/no/such/path bash\nexit 0\n' >"$R/scripts/test-envPATHbad.sh"
printf '#!/usr/bin/env -S PATH=%s:/usr/bin:/bin rab-private-interp\necho "1 passed, 0 failed"\n' "$TMP/interp-bin" >"$R/scripts/test-envPATHok.sh"
chmod +x "$R/scripts/test-envPATHbad.sh" "$R/scripts/test-envPATHok.sh"
# The env forms outside the checked allowlist (#459): a quoted -S program, present and missing, and
# a relative program; plus the allowlist's absolute program, missing, in both shapes.
printf '%s\n' "#!/usr/bin/env -S 'bash' -e" 'echo "1 passed, 0 failed"' >"$R/scripts/test-envSq.sh"
printf '%s\n' "#!/usr/bin/env -S 'run-against-base-no-such-interpreter' -e" 'exit 0' >"$R/scripts/test-envSqmiss.sh"
printf '#!/usr/bin/env ./run-against-base-no-such-interpreter\nexit 0\n' >"$R/scripts/test-envrel.sh"
printf '#!/usr/bin/env /run-against-base/no/such/interpreter\nexit 0\n' >"$R/scripts/test-envabs.sh"
printf '#!/usr/bin/env -S /run-against-base/no/such/interpreter -e\nexit 0\n' >"$R/scripts/test-envSabs.sh"
printf '#!/usr/bin/env --split-string=run-against-base-no-such-interpreter\nexit 0\n' >"$R/scripts/test-envlong.sh"
# A suite that leaves a holder of its output in a session of its own, outside the group the helper
# stops: the capture never ends (#479). No lookup finds that one again for certain, so it watches the
# process it is given, this suite, and ends by itself within 0.1 s of it, or after 30 s.
cat >"$R/scripts/test-escape.sh" <<'EOF2'
#!/usr/bin/env bash
perl -MPOSIX -e 'POSIX::setsid(); open(my $f, ">", $ARGV[0]) or die; print $f "$$\n"; close $f; for (1..300) { kill(0, $ARGV[1]) or last; select(undef, undef, undef, 0.1) }' "$1" "$2" &
for i in $(seq 1 100); do [ -s "$1" ] && break; sleep 0.1; done
echo "1 passed, 0 failed"
EOF2
chmod +x "$R/scripts/test-escape.sh"
# A NUL byte in the suite's output, before its tally (#459).
printf '#!/usr/bin/env bash\nprintf "a\\000b\\n"\necho "1 passed, 0 failed"\n' >"$R/scripts/test-nul.sh"
chmod +x "$R/scripts/test-envSq.sh" "$R/scripts/test-envSqmiss.sh" "$R/scripts/test-envrel.sh" \
  "$R/scripts/test-envabs.sh" "$R/scripts/test-envSabs.sh" "$R/scripts/test-envlong.sh" "$R/scripts/test-nul.sh"
mkdir -p "$R/scripts/--"
cp -p "$R/scripts/test-link.sh" "$R/scripts/--/test-dash.sh"
# An executable suite outside git, so only the symlink refusal can stop it running.
cp -p "$R/scripts/test-link.sh" "$TMP/outside-suite.sh"
ln -s "$TMP/outside-suite.sh" "$R/scripts/test-symleaf.sh"
printf '#!/nonexistent/interpreter\necho "1 passed, 1 failed"\nexit 1\n' >"$R/scripts/test-noexec.sh"
chmod +x "$R/scripts/test-noexec.sh"
printf '#!/usr/bin/env bash\nexit 0\n' >"$R/.git/hooks/test-meta"
chmod +x "$R/.git/hooks/test-meta"
mkdir -p "$R/scripts/lnk/deep"
cp -p "$R/scripts/test-link.sh" "$R/scripts/lnk/deep/test-deep.sh"
cp -p "$R/scripts/test-link.sh" "$R/scripts/test-dir"
# A suite whose fixture library changed with it (ludics-lite#501): the library is new in the
# working tree, so without --also the base run fails for want of it -- the wrong reason.
printf '%s\n' 'want_sum() { echo 5; }' >"$R/scripts/fixlib.sh"
cat >"$R/scripts/test-fix.sh" <<'EOF'
#!/usr/bin/env bash
HERE=$(cd "$(dirname "$0")" && pwd -P)
[ -f "$HERE/fixlib.sh" ] || { echo "NO FIXTURE LIBRARY"; echo "0 passed, 1 failed"; exit 2; }
. "$HERE/fixlib.sh"
. "$HERE/lib.sh"
pass=0; fail=0
[ "$(add 2 3)" = "$(want_sum)" ] && pass=$((pass + 1)) || { fail=$((fail + 1)); echo "FAIL: add 2 3"; }
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
EOF
chmod +x "$R/scripts/test-fix.sh"
ln -s "$TMP/outside-suite.sh" "$R/scripts/fixlink.sh"
status_before=$(git -C "$R" status --porcelain)
lib_before=$(cksum <"$R/scripts/lib.sh")
printf '#!/usr/bin/env bash\n' >"$TMP/outside.sh"
chmod +x "$TMP/outside.sh"
BM="$TMP/mutants"

# worktrees_clean LABEL: nothing but the checkout itself registered, and no helper scratch left.
worktrees_clean() {
  local n left
  n=$(git -C "$R" worktree list --porcelain | grep -c '^worktree ')
  left=$(ls -A "$HTMP")
  if [ "$n" -eq 1 ] && [ -z "$left" ]; then
    ok "$1: no worktree registered, no scratch left"
  else
    ko "$1: $n worktrees registered, scratch left: [$left] -- $(git -C "$R" worktree list)"
  fi
}

# run_rab ARGS...: the helper from inside the scratch checkout; sets $out and $rc.
run_rab() {
  out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" "$@" 2>&1)
  rc=$?
}

# arg_mutant: a spec's mutant of lib.sh, with its own suite arguments or none.
arg_mutant() { # NAME [ARGS-LINE]
  printf '%s\n' '[[mutant]]' "name = \"$1\"" 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "$1 + $2"' 'new = "$1 - $2"' "${2-}"
}

# spec_refusal LABEL WANT_TEXT: the last run was refused, and no mutant ran.
spec_refusal() {
  if [ "$rc" -eq 125 ] && grep -qF -- "$2" <<<"$out" && ! grep -qF 'batch: [1/' <<<"$out"; then
    ok "$1 is refused before any mutant runs"
  else
    ko "$1: rc=$rc -- $out"
  fi
}

# ---- the control: the working tree's suite passes on the working tree ------------------------
section "base run" && {
wt_out=$(cd "$R" && scripts/test-toy.sh 2>&1)
wt_rc=$?
if [ "$wt_rc" -eq 0 ] && grep -qF '2 passed, 0 failed' <<<"$wt_out"; then
  ok "control: the new suite passes in the working tree"
else
  ko "control: the new suite should pass in the working tree (rc=$wt_rc) -- $wt_out"
fi

# ---- the negative control: default base origin/main ----------------------------------------
run_rab test-toy.sh one two
if [ "$rc" -eq 1 ]; then ok "base run exits with the suite's status (1)"; else ko "base run rc=$rc want 1 -- $out"; fi
if grep -qF 'FAIL: add 2 3' <<<"$out"; then
  ok "the working tree's new case ran, against the base library"
else
  ko "the new case should fail on the base library -- $out"
fi
if grep -qF 'run-against-base: exit 1 on origin/main: 1 passed, 1 failed' <<<"$out"; then
  ok "reports exit status and pass/fail line"
else
  ko "missing the report line -- $out"
fi
if grep -qF "against origin/main ($(git -C "$R" rev-parse --short "$BASE_SHA"))" <<<"$out"; then
  ok "names the base and its commit"
else
  ko "should name origin/main and its short sha -- $out"
fi
here=$(sed -n 's/^TOPLEVEL=\([^ ]*\) HERE=\(.*\)$/\2/p' <<<"$out")
top=$(sed -n 's/^TOPLEVEL=\([^ ]*\) HERE=.*$/\1/p' <<<"$out")
if [ -n "$here" ] && [ "$top/scripts" = "$here" ] && case "$here" in "$HTMP"/*) true ;; *) false ;; esac; then
  ok "the base copy is a git checkout under RUN_AGAINST_BASE_DIR, and the suite ran from it"
else
  ko "want a git toplevel under $HTMP holding the suite; got TOPLEVEL=$top HERE=$here"
fi
if grep -qF 'ARGS=[one two]' <<<"$out"; then ok "suite arguments pass through"; else ko "args lost -- $out"; fi
# The options lead: each of them is taken, the later --base winning, for as long as they lead,
# and the first word that is none of them ends them -- it and every word after it are the suite's,
# an option's name included (the 2026-10 contract; before --also it was one leading --base).
run_rab test-toy.sh --base nosuch --base fixed one --base x --timeout 5
if [ "$rc" -eq 0 ] && grep -qF 'ARGS=[one --base x --timeout 5]' <<<"$out" \
  && grep -qF 'against fixed' <<<"$out"; then
  ok "leading options are the helper's, the later --base winning; the first other word ends them"
else
  ko "option boundary: rc=$rc -- $out"
fi
# Options may come before the suite path too (#1449): the first other word after them is the suite
# path, and the options after it are read as ever. The leading --base alone names the base here.
run_rab --base fixed --timeout 5 test-toy.sh --also lib.sh one --base x
if [ "$rc" -eq 0 ] && grep -qF 'ARGS=[one --base x]' <<<"$out" \
  && grep -qF 'against fixed' <<<"$out" && grep -qF 'also: scripts/lib.sh' <<<"$out"; then
  ok "options before the suite path are the helper's too, and the ones after it still lead (#1449)"
else
  ko "options before the suite path: rc=$rc -- $out"
fi
run_rab --base fixed
if [ "$rc" -eq 125 ] && grep -qF -- '--base fixed names no suite path and no --command; usage:' <<<"$out"; then
  ok "...and options with no suite path and no --command exit 125 with the usage"
else
  ko "options with no suite: rc=$rc -- $out"
fi
run_rab --base fixed -- ./test-toy.sh one
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'ends the options only in the command form, after --command;' <<<"$out" \
  && grep -qF -- 'drop the `--`: ' <<<"$out" \
  && grep -qF -- 'run-against-base.sh --base fixed ./test-toy.sh one (or' <<<"$out" \
  && grep -qF -- '--command --base fixed -- ./test-toy.sh one' <<<"$out"; then
  ok "...and a \`--\` after them with no --command exits 125 with both retries: the suite form without it, and --command"
else
  ko "options then -- with no --command: rc=$rc -- $out"
fi
# A shell (or other non-*.py) suite with a leading bare `--` exits 125 with the corrected command
# without `--` and the verbatim `--command` escape, never running the suite (#1338).
run_rab test-toy.sh -- one two
if [ "$rc" -eq 125 ] \
  && grep -qF -- '--command [options] -- <program> [args...]' <<<"$out" \
  && grep -qF -- 'test-toy.sh one two' <<<"$out" \
  && grep -qF -- '--command --also test-toy.sh -- ./test-toy.sh -- one two' <<<"$out" \
  && ! grep -qE 'ARGS=\[|passed,' <<<"$out"; then
  ok "a shell suite with leading \`--\` exits 125 with the corrected command and --command escape, never running the suite"
else
  ko "shell suite leading --: rc=$rc -- $out"
fi
run_rab test-toy.sh --base fixed -- one two
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'test-toy.sh --base fixed one two' <<<"$out" \
  && ! grep -qE 'ARGS=\[|passed,' <<<"$out"; then
  ok "...preserving helper options (--base) in a shell suite's corrected command"
else
  ko "shell suite --base then --: rc=$rc -- $out"
fi
run_rab test-toy.sh --
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'drop the `--`:' <<<"$out" \
  && grep -qF -- '--command --also test-toy.sh -- ./test-toy.sh --' <<<"$out" \
  && ! grep -qE 'ARGS=\[|passed,' <<<"$out"; then
  ok "...and a trailing bare \`--\` on a shell suite exits 125 too"
else
  ko "shell suite trailing --: rc=$rc -- $out"
fi
run_rab test-toy.sh --base fixed -- -- one
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'test-toy.sh --base fixed one' <<<"$out" \
  && ! grep -qE 'ARGS=\[|passed,' <<<"$out"; then
  ok "...and repeated leading \`--\` on a shell suite are all dropped from the corrected command"
else
  ko "shell suite repeated --: rc=$rc -- $out"
fi
run_rab test-toy.sh -- --base fixed
if [ "$rc" -eq 125 ] \
  && grep -qF -- '--command --also test-toy.sh -- ./test-toy.sh --base fixed' <<<"$out" \
  && grep -qF -- '--command --also test-toy.sh -- ./test-toy.sh -- --base fixed' <<<"$out" \
  && ! grep -qE 'ARGS=\[|passed,' <<<"$out"; then
  ok "...and when a helper option name follows \`--\` on a shell suite, the correction shows both --command forms (stripped and literal \`--\`)"
else
  ko "shell suite -- --base: rc=$rc -- $out"
fi
run_rab --command --also test-toy.sh -- ./test-toy.sh -- one
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && grep -qF 'ARGS=[-- one]' <<<"$out"; then
  ok "...and the suggested verbatim --command form passes a literal \`--\` to the shell suite from a subdirectory"
else
  ko "shell suite verbatim --command: rc=$rc -- $out"
fi
out=$(cd "$R" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" scripts/test-toy.sh -- one 2>&1)
rc=$?
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'scripts/test-toy.sh one' <<<"$out" \
  && grep -qF -- '--command --also scripts/test-toy.sh -- scripts/test-toy.sh -- one' <<<"$out" \
  && ! grep -qE 'ARGS=\[|passed,' <<<"$out"; then
  ok "...and from the checkout root, the verbatim --command form keeps the suite path without adding \`./\`"
else
  ko "shell suite root leading --: rc=$rc -- $out"
fi
run_rab test-dir --base linked -- foo
if [ "$rc" -eq 125 ] && grep -qF -- 'test-dir --base linked foo' <<<"$out" && ! grep -qF 'passed,' <<<"$out"; then
  ok "...and an extensionless executable suite with leading \`--\` exits 125 too"
else
  ko "extensionless suite leading --: rc=$rc -- $out"
fi
worktrees_clean "after a failing base run"
if [ "$(git -C "$R" status --porcelain)" = "$status_before" ]; then
  ok "the checkout's working tree is untouched"
else
  ko "working tree changed: $(git -C "$R" status --porcelain)"
fi
}

# ---- --base: a fixed base passes; a suite new in the working tree runs ------------------------
section "base refs" && {
run_rab test-toy.sh --base fixed
if [ "$rc" -eq 0 ] && grep -qF 'run-against-base: exit 0 on fixed: 2 passed, 0 failed' <<<"$out"; then
  ok "--base fixed: the suite passes"
else
  ko "--base fixed: rc=$rc -- $out"
fi
worktrees_clean "after a passing base run"
run_rab "$R/scripts/test-new.sh"
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on origin/main: 1 passed, 0 failed' <<<"$out"; then
  ok "a suite absent from the base (absolute path) runs"
else
  ko "new suite: rc=$rc -- $out"
fi
}

# ---- refusals exit 125 and leave nothing ------------------------------------------------------
section "refusals" && {
run_rab test-toy.sh --base no-such-ref
if [ "$rc" -eq 125 ] && grep -qF 'no such commit: no-such-ref' <<<"$out"; then
  ok "unknown base refused with 125"
else
  ko "unknown base: rc=$rc -- $out"
fi
run_rab "$TMP/outside.sh"
if [ "$rc" -eq 125 ] && grep -qF 'is not inside this checkout' <<<"$out"; then
  ok "a suite outside the checkout refused with 125"
else
  ko "outside suite: rc=$rc -- $out"
fi
run_rab test-missing.sh
if [ "$rc" -eq 125 ]; then ok "a missing suite refused with 125"; else ko "missing suite: rc=$rc -- $out"; fi
worktrees_clean "after refusals"
}

# ---- an argument that is a path into the live checkout (#2431) ------------------------------------
section "live paths" && {
# The suite passes when the library it is given adds, which the working tree's does and the base's does not.
cat >"$R/scripts/test-reads.sh" <<'EOF'
#!/usr/bin/env bash
echo "READS=[$*]"
. "${1#*=}"
[ "$(add 2 3)" = 5 ] || { echo "FAIL: add 2 3"; echo "0 passed, 1 failed"; exit 1; }
echo "1 passed, 0 failed"
EOF
chmod +x "$R/scripts/test-reads.sh"
# A build output: git ignores it, and a symlink in the build directory leads back to a source.
mkdir -p "$R/_build"
printf '%s\n' '/_build/' >>"$R/.git/info/exclude"
cp "$R/scripts/lib.sh" "$R/_build/lib.sh"
ln -s "$R/scripts/lib.sh" "$R/_build/source.sh"
ln -s "$R/scripts/lib.sh" "$TMP/to-source.sh"
# A tracked symlink to a build output, which git tracks and the output it leads to it does not.
ln -s ../_build/lib.sh "$R/scripts/to-build.sh"
g -C "$R" add scripts/to-build.sh
printf '%s\n' 'lib.sh s/+/-/' >"$BM"
arg_mutant a >"$TMP/m.toml"
live_refused() { # LABEL SPELLED ARGS...: refused with that spelling, and nothing ran. By bytes: %q may split a letter.
  local label=$1 spelled=$2
  shift 2
  run_rab "$@"
  if [ "$rc" -eq 125 ] && LC_ALL=C grep -qF "is a tracked file of this checkout ($R)" <<<"$out" \
    && LC_ALL=C grep -qF "spell it from the root of the checkout: $(printf '%q' "$spelled") (where the working tree's version is meant, --also $(printf '%q' "$R/${spelled#*=}") carries" <<<"$out" \
    && ! LC_ALL=C grep -qE '^READS=|batch: \[' <<<"$out"; then
    ok "$label is refused with the relative spelling, and nothing runs"
  else
    ko "$label: rc=$rc -- $out"
  fi
}
live_refused "a live path in a plain base run" scripts/lib.sh test-reads.sh "$R/scripts/lib.sh"
live_refused "a live path after other words" scripts/lib.sh test-reads.sh one "$R/scripts/lib.sh" two
live_refused "a live path with --mutate" scripts/lib.sh test-reads.sh --also test-reads.sh --mutate lib.sh 's/+/-/' "$R/scripts/lib.sh"
live_refused "a live path with --mutants, sed lines" scripts/lib.sh test-reads.sh --also test-reads.sh --mutants "$BM" "$R/scripts/lib.sh"
live_refused "a live path with --mutants, a spec" scripts/lib.sh test-reads.sh --also test-reads.sh --mutants "$TMP/m.toml" "$R/scripts/lib.sh"
live_refused "a live path with --check-mutants" scripts/lib.sh test-reads.sh --also test-reads.sh --check-mutants "$TMP/m.toml" "$R/scripts/lib.sh"
live_refused "a live path in the command form" scripts/lib.sh --command --also test-reads.sh -- bash scripts/test-reads.sh "$R/scripts/lib.sh"
live_refused "--option=<live path>" --data=scripts/lib.sh test-reads.sh "--data=$R/scripts/lib.sh"
live_refused "<name>=<live path> in the command form" DATA=scripts/lib.sh --command -- env "DATA=$R/scripts/lib.sh" true
live_refused "a live path spelled through .." scripts/lib.sh test-reads.sh "$R/_build/../scripts/lib.sh"
live_refused "a symlink outside the checkout to a live file" scripts/lib.sh test-reads.sh "$TMP/to-source.sh"
live_refused "a symlink among the build outputs to a live file" scripts/lib.sh test-reads.sh "$R/_build/source.sh"
# Another case is the same file on one file system, and another file on the other. Each kind has its own cases,
# and CI has both: macOS the first, Ubuntu the second.
upper=$(printf 'scripts/\303\234bung.sh') lower=$(printf 'scripts/\303\274bung.sh')
decomposed=$(printf 'scripts/mu\314\210de.sh') composed=$(printf 'scripts/m\303\274de.sh')
if [ -e "$R/SCRIPTS/LIB.SH" ]; then
  live_refused "a live path in another case" scripts/lib.sh test-reads.sh "$R/SCRIPTS/LIB.SH"
  cp "$R/scripts/lib.sh" "$R/$lower"
  cp "$R/scripts/lib.sh" "$R/$decomposed"
  g -C "$R" -c core.precomposeunicode=true add "$lower" "$decomposed"
  live_refused "a live path in another case of a letter beyond ASCII" "$lower" test-reads.sh "$R/$upper"
  g -C "$R" config core.precomposeunicode true
  live_refused "a live path whose name git keeps in another Unicode form" "$composed" test-reads.sh "$R/$decomposed"
  g -C "$R" rm -qf --cached "$lower" "$composed"
  g -C "$R" config --unset core.precomposeunicode
  rm "$R/$lower" "$R/$decomposed"
fi
# A mutant's own list, after one that is fine, whose run with no mutant must not be made either.
{
  arg_mutant a 'args = ["scripts/lib.sh"]'
  arg_mutant b "args = [\"$R/scripts/lib.sh\"]"
} >"$TMP/m.toml"
live_refused "a live path in the args of a spec's mutant" scripts/lib.sh test-reads.sh --also test-reads.sh --mutants "$TMP/m.toml"
if grep -qF -- '--mutants: mutant [2]: the argument' <<<"$out"; then ok "...naming the mutant"; else ko "the mutant of a live path: $out"; fi
printf '%s\n' 'set -f' >"$TMP/startup.sh"
BASH_ENV="$TMP/startup.sh" live_refused "...and under a startup file that stops globbing, it" scripts/lib.sh test-reads.sh --also test-reads.sh --mutants "$TMP/m.toml"
ln "$R/scripts/lib.sh" "$R/scripts/a-link.sh"
g -C "$R" add scripts/a-link.sh
for spelled in "$R/scripts/lib.sh" "$R/_build/../scripts/lib.sh" "$TMP/to-source.sh" "$R/SCRIPTS/LIB.SH"; do
  [ -e "$spelled" ] || continue
  live_refused "...whose other hard link git lists first, spelled ${spelled#"$TMP"}, it" scripts/lib.sh test-reads.sh "$spelled"
done
g -C "$R" rm -q --cached scripts/a-link.sh
rm "$R/scripts/a-link.sh"
GIT_LITERAL_PATHSPECS=1 live_refused "a live path, with git's pathspecs set literal by the caller," scripts/lib.sh test-reads.sh "$R/scripts/lib.sh"
# The printed spelling is the run's own file: the base's, and the mutant's.
run_rab test-reads.sh scripts/lib.sh
if [ "$rc" -eq 1 ] && grep -qxF 'READS=[scripts/lib.sh]' <<<"$out" && grep -qxF 'FAIL: add 2 3' <<<"$out"; then
  ok "the relative spelling reads the base's file"
else
  ko "the relative spelling in a plain run: rc=$rc -- $out"
fi
run_rab test-reads.sh --also test-reads.sh --mutants "$BM" scripts/lib.sh
if [ "$rc" -eq 0 ] && grep -qF 'batch: 1 killed, 0 survived, 0 refused, of 1' <<<"$out"; then
  ok "...and in a batch the mutant's"
else
  ko "the relative spelling in a batch: rc=$rc -- $out"
fi
# What git does not track is the suite's to read, by its absolute path.
live_taken() { # LABEL WORD
  run_rab test-reads.sh "$2"
  if [ "$rc" -eq 0 ] && grep -qxF "READS=[$2]" <<<"$out"; then ok "$1 reaches the suite"; else ko "$1: rc=$rc -- $out"; fi
}
live_taken "an absolute path to a build output" "$R/_build/lib.sh"
live_taken "--option=<a build output>" "--data=$R/_build/lib.sh"
live_taken "a tracked symlink to a build output" "$R/scripts/to-build.sh"
# A name that git tracks in a directory which the working tree has as a symlink to the build's.
mkdir "$R/scripts/was-dir"
cp "$R/scripts/lib.sh" "$R/scripts/was-dir/lib.sh"
g -C "$R" add scripts/was-dir/lib.sh
rm -r "${R:?}/scripts/was-dir"
ln -s ../_build "$R/scripts/was-dir"
live_taken "a build output that a tracked name reaches through a symlinked directory" "$R/_build/lib.sh"
g -C "$R" rm -qf --cached scripts/was-dir/lib.sh
rm "$R/scripts/was-dir"
ln "$R/scripts/lib.sh" "$R/_build/linked.sh"
live_taken "a build output hard-linked to a source" "$R/_build/linked.sh"
# A build output in the place of a directory that git still tracks.
replaced() { # LABEL DIRECTORY
  mkdir "$R/$2"
  cp "$R/scripts/lib.sh" "$R/$2/README"
  g -C "$R" add "$2/README"
  rm -r "${R:?}/$2"
  cp "$R/scripts/lib.sh" "$R/$2"
  live_taken "$1" "$R/$2"
  g -C "$R" rm -rqf --cached "$2"
  rm "$R/$2"
}
replaced "a build output in the place of a tracked directory" scripts/was-tree
if [ -e "$R/SCRIPTS/LIB.SH" ]; then
  g -C "$R" config core.precomposeunicode true
  replaced "...and one whose name git keeps in another Unicode form" "$(printf 'scripts/cafe\314\201')"
  g -C "$R" config --unset core.precomposeunicode
else
  # The two ways to one file above, by names that differ in case alone.
  ln "$R/scripts/lib.sh" "$R/scripts/LIB.SH"
  live_taken "a build output hard-linked to a source of its name in another case" "$R/scripts/LIB.SH"
  mkdir "$R/scripts/Out" "$R/scripts/out"
  cp "$R/scripts/lib.sh" "$R/scripts/Out/lib.sh"
  cp "$R/scripts/lib.sh" "$R/scripts/out/lib.sh"
  g -C "$R" add scripts/Out/lib.sh
  rm -r "${R:?}/scripts/Out"
  ln -s out "$R/scripts/Out"
  live_taken "a build output whose directory is tracked in another case, as a symlink to it" "$R/scripts/out/lib.sh"
  g -C "$R" rm -qf --cached scripts/Out/lib.sh
  rm -r "${R:?}/scripts/Out" "${R:?}/scripts/out" "$R/scripts/LIB.SH"
fi
sed 's|/bin/realpath "|/no/such/realpath "|g' "$RAB" >"$TMP/no-realpath.sh"
chmod +x "$TMP/no-realpath.sh"
RAB="$TMP/no-realpath.sh" run_rab test-reads.sh "$R/_build/lib.sh"
if [ "$rc" -eq 125 ] && grep -qF '/bin/realpath cannot resolve' <<<"$out" && ! grep -q '^READS=' <<<"$out"; then
  ok "with no realpath an absolute path is refused, not let through"
else
  ko "no realpath: rc=$rc -- $out"
fi
run_rab test-reads.sh --also test-reads.sh --mutants "$BM" "$R/_build/lib.sh"
if [ "$rc" -eq 1 ] && [ "$(grep -cxF "READS=[$R/_build/lib.sh]" <<<"$out")" -eq 1 ]; then
  ok "...and in a batch too"
else
  ko "a build output in a batch: rc=$rc -- $out"
fi
# The boundary: a directory, and a path inside a longer word.
run_rab --command -- sh -c "[ -d \"\$1\" ] && . '$R/scripts/lib.sh' && add 2 3" sh "$R/scripts"
if [ "$rc" -eq 0 ] && grep -qxF 5 <<<"$out"; then
  ok "a directory and a path inside a longer word are not looked at"
else
  ko "the boundary of a live path: rc=$rc -- $out"
fi
g -C "$R" rm -q --cached scripts/to-build.sh
rm -rf "${R:?}/_build" "$R/scripts/to-build.sh" "$R/scripts/test-reads.sh" "$TMP/to-source.sh"
worktrees_clean "after live paths"
}

# ---- runs at once in one repository do not compete for git's name of the worktree (#2027) --------
section "worktree add" && {
run_rab --command --base main -- git rev-parse --absolute-git-dir
admin_one=$(grep -m 1 '/worktrees/' <<<"$out")
run_rab --command --base main -- git rev-parse --absolute-git-dir
admin_two=$(grep -m 1 '/worktrees/' <<<"$out")
if [ "$rc" -eq 0 ] && [ -n "$admin_one" ] && [ -n "$admin_two" ] && [ "$admin_one" != "$admin_two" ]; then
  ok "each run's worktree has an administrative directory of its own name"
else
  ko "two runs' administrative directories: [$admin_one] and [$admin_two], rc=$rc -- $out"
fi

# ---- another `git worktree add`, caught before it wrote its commondir, does not refuse the run (#2131)
# The git here leaves a worktree's directory in that state for its first $HALF_ADDS adds, so that the
# failure is git's own, and counts the adds. Real adds started together meet it once in some hundreds.
# HALF_KIND: `sealed`, the file cannot be read either; `gone`, the directory goes as the add ends, as
# a removed worktree's does; `going`, it goes only as the helper reads the file, by the cat here.
# Few boxes have git's translations, so its message is translated here, unless LANGUAGE=C asks for it
# as it is.
mkdir -p "$TMP/half-bin"
cat >"$TMP/half-bin/git" <<'EOF'
#!/usr/bin/env bash
half=$HALF_REPO/.git/worktrees/half
case " $* " in *" worktree add "*) ;; *) exec "$HALF_GIT" "$@" ;; esac
echo add >>"$HALF_LOG"
rm -rf "$half"
if [ "$(grep -c . "$HALF_LOG")" -le "$HALF_ADDS" ]; then
  mkdir -p "$half" && printf '%s\n' /nonexistent/.git >"$half/gitdir" && : >"$half/commondir"
  [ "$HALF_KIND" != sealed ] || chmod 000 "$half/commondir"
fi
"$HALF_GIT" "$@" 2>"$HALF_LOG.err"
rc=$?
if [ "${LANGUAGE-}" = C ]; then cat "$HALF_LOG.err"; else sed 's/failed to read/konnte nicht lesen:/' "$HALF_LOG.err"; fi >&2
[ "$HALF_KIND" != gone ] || rm -rf "$half"
exit "$rc"
EOF
cat >"$TMP/half-bin/cat" <<'EOF'
#!/usr/bin/env bash
case "$HALF_KIND $*" in "going "*/worktrees/half/commondir) rm -rf "$HALF_REPO/.git/worktrees/half" ;; esac
exec "$HALF_CAT" "$@"
EOF
chmod +x "$TMP/half-bin/git" "$TMP/half-bin/cat"
# run_half ADDS KIND ARGS...: run_rab under that git; sets $adds, the adds the helper made, too.
run_half() {
  local n=$1 kind=$2
  shift 2
  : >"$TMP/half.log"
  HALF_GIT="$(type -P git)" HALF_CAT="$(type -P cat)" HALF_REPO="$R" HALF_LOG="$TMP/half.log" HALF_ADDS="$n" HALF_KIND="$kind" \
    PATH="$TMP/half-bin:$PATH" run_rab "$@"
  adds=$(grep -c . "$TMP/half.log")
  rm -rf "$R/.git/worktrees/half"
}
for kind in empty gone going; do
  run_half 1 "$kind" test-toy.sh
  if [ "$rc" -eq 1 ] && [ "$adds" -eq 2 ] && grep -qF 'run-against-base: exit 1 on origin/main: 1 passed, 1 failed' <<<"$out"; then
    ok "an add that read another's empty commondir ($kind after) is made again, and the run goes on"
  else
    ko "an add that read another's empty commondir ($kind after): rc=$rc after $adds adds -- $out"
  fi
  worktrees_clean "after an add made again ($kind)"
done
run_half 99 empty test-toy.sh
if [ "$rc" -eq 125 ] && [ "$adds" -eq 5 ] && grep -qF 'git worktree add failed for origin/main' <<<"$out" \
  && grep -qF '/worktrees/half/commondir' <<<"$out" && ! grep -qF ' ran: ' <<<"$out"; then
  ok "a commondir that stays empty is refused with 125 after five adds, and named"
else
  ko "a commondir that stays empty: rc=$rc after $adds adds -- $out"
fi
worktrees_clean "after a commondir that stays empty"
# A batch whose first run made no tree ran on no commit either (#2438).
printf '%s\n' 'lib.sh s/+/-/' >"$BM"
run_half 99 empty test-toy.sh --mutants "$BM"
if [ "$rc" -eq 125 ] && grep -qF 'refused, exit 125: git worktree add failed' <<<"$out" && ! grep -qF ' ran: ' <<<"$out"; then
  ok "...and a batch none of whose runs made a tree names no commit"
else
  ko "a batch with no tree: rc=$rc after $adds adds -- $out"
fi
# Any other failure is refused at the first add. First, a commondir git may not read; root may read it
# whatever its mode, so there is no such file to try there.
: >"$TMP/sealed" && chmod 000 "$TMP/sealed"
if [ -r "$TMP/sealed" ]; then
  ok "SKIP: this user (root?) reads a file of mode 000, so no commondir is unreadable here"
else
  run_half 99 sealed test-toy.sh
  if [ "$rc" -eq 125 ] && [ "$adds" -eq 1 ] && grep -qF '/worktrees/half/commondir: Permission denied' <<<"$out"; then
    ok "an add that may not read a commondir is not made again"
  else
    ko "an add that may not read a commondir: rc=$rc after $adds adds -- $out"
  fi
  worktrees_clean "after a commondir git may not read"
fi
# A checkout that fails, so that git removes the worktree again, on a tracked file of such a name.
blob=$(printf 'x\n' | g -C "$R" hash-object -w --stdin)
smudged=$(
  export GIT_INDEX_FILE="$TMP/smudged.index"
  g -C "$R" read-tree "$BASE_SHA" \
    && g -C "$R" update-index --add --cacheinfo "100644,$blob,src/worktrees/half/commondir" \
    && tree=$(g -C "$R" write-tree) && g -C "$R" commit-tree -m smudged -p "$BASE_SHA" "$tree"
)
printf 'src/worktrees/half/commondir filter=refuses\n' >"$R/.git/info/attributes"
g -C "$R" config filter.refuses.smudge false
g -C "$R" config filter.refuses.required true
run_half 0 empty test-toy.sh --base "$smudged"
g -C "$R" config --remove-section filter.refuses
rm -f "$R/.git/info/attributes"
if [ "$rc" -eq 125 ] && [ "$adds" -eq 1 ] && grep -qF 'src/worktrees/half/commondir: smudge filter' <<<"$out"; then
  ok "an add whose checkout failed on a file of that name is not made again"
else
  ko "an add whose checkout failed on a file of that name: rc=$rc after $adds adds -- $out"
fi
worktrees_clean "after an add whose checkout failed"
# A hook's failure, after the worktree is made, with the very line git prints for an empty commondir.
printf '#!/bin/sh\necho "fatal: failed to read .git/worktrees/half/commondir: Success" >&2\nexit 1\n' >"$R/.git/hooks/post-checkout"
chmod +x "$R/.git/hooks/post-checkout"
run_half 0 empty test-toy.sh
rm -f "$R/.git/hooks/post-checkout"
if [ "$rc" -eq 125 ] && [ "$adds" -eq 1 ] && grep -qF 'failed to read .git/worktrees/half/commondir' <<<"$out"; then
  ok "an add that failed after making the worktree is not made again"
else
  ko "an add failed by a post-checkout hook: rc=$rc after $adds adds -- $out"
fi
worktrees_clean "after an add a hook failed"
printf 'x\n' >"$R/.git/worktrees.is-a-file" && rm -rf "$R/.git/worktrees" && mv "$R/.git/worktrees.is-a-file" "$R/.git/worktrees"
run_half 0 empty test-toy.sh
rm -f "$R/.git/worktrees"
if [ "$rc" -eq 125 ] && [ "$adds" -eq 1 ] && grep -qF 'git worktree add failed for origin/main' <<<"$out"; then
  ok "an add that failed in another way is not made again"
else
  ko "an add that cannot make its directory: rc=$rc after $adds adds -- $out"
fi
worktrees_clean "after an add that failed in another way"
}

# ---- a signal mid-run: the worktree still goes, and so does the suite ------------------------
section "signals" && {
# signal_case SIG WANT_RC [MODE [twice]]: `set -m` gives the helper its own process group with default signal
# dispositions -- a non-interactive shell starts background jobs with INT ignored, and a signal
# ignored on entry cannot be trapped.
signal_case() {
  local sig=$1 want=$2 mode=${3:---slow} pidf="$TMP/suite.pid.$1${3-}${4-}" hpid spid i rc_s
  rm -f "$pidf"
  set -m
  (cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 exec "$RAB" test-toy.sh "$mode" "$pidf") >"$TMP/sig.$sig.out" 2>&1 &
  hpid=$!
  set +m
  for i in $(seq 1 300); do
    [ -s "$pidf" ] && break
    sleep 0.1
  done
  spid=$(cat "$pidf" 2>/dev/null)
  if [ -z "$spid" ]; then
    ko "$sig: the suite never started -- $(cat "$TMP/sig.$sig.out")"
    kill -KILL "$hpid" 2>/dev/null
    return
  fi
  kill -"$sig" "$hpid"
  # A second signal inside the cleanup's grace must not cut the teardown short.
  [ "${4-}" = twice ] && sleep 0.5 && kill -"$sig" "$hpid" 2>/dev/null
  # Bounded: a helper that waits forever on a suite ignoring TERM is the regression this case is
  # for, and it must fail here rather than hang the run. An exited helper is a zombie until
  # waited for, and kill -0 reaches a zombie, so the state is read instead.
  # Past the helper's own 30s output drain, so a drain that times out (#479) is reported by the
  # helper, naming what it waited on, rather than cut off here.
  for i in $(seq 1 450); do
    case $(ps -o stat= -p "$hpid" 2>/dev/null) in '' | Z*) break ;; esac
    sleep 0.1
  done
  if case $(ps -o stat= -p "$hpid" 2>/dev/null) in '' | Z*) false ;; *) true ;; esac then
    ko "$sig: the helper was still running 45s after $sig -- $(cat "$TMP/sig.$sig.out"; ps -eo pid=,ppid=,pgid=,stat=,command= | awk -v h="$hpid" -v s="$spid" '$3 == h || $3 == s')" # ps-pipe-ok: awk reads every line, no exit; only its -v operands expand
    kill -KILL -- "-$hpid" "-$spid" 2>/dev/null
  fi
  wait "$hpid"
  rc_s=$?
  if [ "$rc_s" -eq "$want" ]; then ok "$sig: helper exits $want"; else ko "$sig: helper rc=$rc_s want $want -- $(cat "$TMP/sig.$sig.out")"; fi
  for i in $(seq 1 50); do
    kill -0 "$spid" 2>/dev/null || break
    sleep 0.1
  done
  if kill -0 "$spid" 2>/dev/null; then
    ko "$sig: the suite ($spid) outlived the helper"
    kill -KILL "$spid" 2>/dev/null
  else
    ok "$sig: the suite is gone"
  fi
  worktrees_clean "after $sig mid-run"
}
signal_case TERM 143
signal_case INT 130
# A script's `&` starts the helper with INT ignored, which the suite would inherit (#2108).
# shellcheck disable=SC2016 # expanded by the inner bash
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" "$BASH" -c '"$@" & wait "$!"' - "$RAB" test-toy.sh --base fixed 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'run-against-base: SIGINT is ignored here' <<<"$out" && ! grep -q '^ARGS=' <<<"$out"; then
  ok "the helper refuses to start with SIGINT ignored, and runs nothing"
else
  ko "the helper started by a script's &: rc=$rc -- $out"
fi
worktrees_clean "after a start with SIGINT ignored"
printf 'echo loaded\n' >"$TMP/bash-env.sh"
out=$(cd "$R/scripts" && BASH_ENV="$TMP/bash-env.sh" RUN_AGAINST_BASE_DIR="$HTMP" "$RAB" --command -- true 2>&1)
rc=$?
if [ "$rc" -eq 0 ]; then ok "...and a BASH_ENV file that prints is no ignored SIGINT"; else ko "a BASH_ENV file that prints: rc=$rc -- $out"; fi
# This suite's lines up to its first case, under an ignored INT: a copy that starts ends at once, by
# the foot check, instead of running every case again, this one included.
{ sed '/^pass=0$/,$d' "$HERE/test-run-against-base.sh" && printf '}\n'; } >"$TMP/int-ignored.sh"
out=$(trap '' INT; "$BASH" "$TMP/int-ignored.sh" 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && [ "$(grep -c '' <<<"$out")" = 1 ] \
  && grep -qF 'SIGINT is ignored here' <<<"$out" && grep -qF 'in the foreground or from Python' <<<"$out"; then
  ok "this suite refuses to start with SIGINT ignored, in one line"
else
  ko "this suite with SIGINT ignored: rc=$rc -- $out"
fi
# A suite that ignores TERM: the helper's own wait is bounded, and KILL follows the grace.
signal_case TERM 143 --stubborn
signal_case TERM 143 --stubborn twice
}

# ---- where the tree goes without RUN_AGAINST_BASE_DIR (ludics#1751) ----------------------------
section "scratch location" && {
# No case of this section sets it, and an empty one is an unset one. TMPDIR is a directory of the
# section's own, so a tree made there is seen, and the suite's own TMPDIR is still it.
WTMP="$TMP/where-tmp"
WHOME="$TMP/where-home"
mkdir -p "$WTMP" "$WHOME"
cat >"$R/scripts/test-where.sh" <<'EOF'
#!/usr/bin/env bash
echo "AT=[$(cd "$(dirname "$0")" && pwd -P)] SUITE_TMPDIR=[$TMPDIR]"
[ -z "${1:-}" ] || { echo $$ >"$1"; sleep 60; }
echo "1 passed, 0 failed"
EOF
chmod +x "$R/scripts/test-where.sh"
# where_run [VAR=VALUE]... -- ARGS...: the helper with that environment; sets $out, $rc and $at.
where_run() {
  local envs=()
  while [ "$1" != -- ]; do envs+=("$1"); shift; done
  shift
  out=$(cd "$R/scripts" && env -u RUN_AGAINST_BASE_DIR -u XDG_STATE_HOME TMPDIR="$WTMP" HOME="$WHOME" \
    GIT_CONFIG_GLOBAL=/dev/null ${envs[@]+"${envs[@]}"} "$RAB" "$@" 2>&1)
  rc=$?
  at=$(sed -n 's/^AT=\[\([^]]*\)\].*/\1/p' <<<"$out")
}
# where_gone LABEL ROOT: nothing of the run is left under ROOT or TMPDIR, or registered.
where_gone() {
  local left
  left=$(ls -A "$2" "$WTMP" 2>&1 | grep run-against-base\\.)
  if [ -d "$2" ] && [ -z "$left" ] && [ "$(git -C "$R" worktree list --porcelain | grep -c '^worktree ')" -eq 1 ]; then
    ok "$1: the tree is gone from there, its registration too"
  else
    ko "$1: left [$left] -- $(git -C "$R" worktree list)"
  fi
}
HROOT="$WHOME/.local/state/run-against-base"
where_run RUN_AGAINST_BASE_DIR= -- test-where.sh
if [ "$rc" -eq 0 ] && case "$at" in "$HROOT"/run-against-base.*/base.*/scripts) true ;; *) false ;; esac \
  && grep -qF "SUITE_TMPDIR=[$WTMP]" <<<"$out"; then
  ok "the default: the tree is under HOME's state directory, and the suite keeps its TMPDIR"
else
  ko "default root: rc=$rc at [$at], want it under $HROOT -- $out"
fi
where_gone "the default" "$HROOT"
where_run XDG_STATE_HOME="$TMP/where-xdg" -- test-where.sh
if [ "$rc" -eq 0 ] && case "$at" in "$TMP/where-xdg"/run-against-base/run-against-base.*) true ;; *) false ;; esac; then
  ok "XDG_STATE_HOME is the state directory when it is set"
else
  ko "XDG_STATE_HOME: rc=$rc at [$at] -- $out"
fi
where_run RUN_AGAINST_BASE_DIR="$TMP/where dir/new" -- test-where.sh
if [ "$rc" -eq 0 ] && case "$at" in "$TMP/where dir/new"/run-against-base.*) true ;; *) false ;; esac; then
  ok "RUN_AGAINST_BASE_DIR wins, and is made when absent"
else
  ko "RUN_AGAINST_BASE_DIR: rc=$rc at [$at] -- $out"
fi
# The directory made is the one used (the checkpoint of #1795): a `..` after a symlink is the
# symlink's target's parent, with a decoy standing at the path a logical reading would pick.
mkdir -p "$TMP/where-real/work" "$TMP/where-links/scratch"
ln -s "$TMP/where-real/work" "$TMP/where-links/link"
where_run RUN_AGAINST_BASE_DIR="$TMP/where-links/link/../scratch" -- test-where.sh
if [ "$rc" -eq 0 ] && case "$at" in "$TMP/where-real/scratch"/run-against-base.*) true ;; *) false ;; esac; then
  ok "a .. after a symlink names the directory the kernel opens, not the decoy"
else
  ko "symlink and ..: rc=$rc at [$at] -- $out"
fi
# A newline in the directory's path is refused with nothing made there: in the name given, which is
# not created; in the name of one that a newline-free symlink beside it leads to, what is left when a
# substitution strips the newline; and in the physical path behind that symlink, given by itself.
NL="$TMP/where-nl"$'\n'
for given in "$TMP/where-absent"$'\n' "$NL" "$TMP/where-nl"; do
  [ "$given" = "$TMP/where-absent"$'\n' ] || { mkdir -p "$NL"; ln -sfn "$NL" "$TMP/where-nl"; }
  where_run RUN_AGAINST_BASE_DIR="$given" -- test-where.sh
  if [ "$rc" -eq 125 ] && [ -z "$at" ] && grep -qF 'contains a newline' <<<"$out" \
    && [ ! -e "$TMP/where-absent"$'\n' ] && { [ ! -d "$NL" ] || [ -z "$(ls -A "$NL")" ]; }; then
    ok "a newline in the directory's path is refused, nothing made: $(printf '%q' "${given##*/}")"
  else
    ko "newline, $(printf '%q' "${given##*/}"): rc=$rc at [$at] -- $out"
  fi
done
# A umask that takes the owner's search permission: the directory just made cannot be entered, and
# the refusal must not leave it behind (the confirm of #1795). Root enters it anyway.
if [ "$(id -u)" -ne 0 ]; then
  mkdir "$TMP/where-umask"
  old_umask=$(umask)
  umask 0100
  where_run RUN_AGAINST_BASE_DIR="$TMP/where-umask" -- test-where.sh
  umask "$old_umask"
  if [ "$rc" -eq 125 ] && grep -qF 'cannot enter the directory just made' <<<"$out" && [ -z "$(ls -A "$TMP/where-umask")" ]; then
    ok "a scratch that cannot be entered is refused, and not left behind"
  else
    ko "umask 0100: rc=$rc, left [$(ls -A "$TMP/where-umask")] -- $out"
  fi
fi
# TERM mid-run, in the default place.
rm -f "$TMP/where.pid"
set -m
(cd "$R/scripts" && exec env -u RUN_AGAINST_BASE_DIR -u XDG_STATE_HOME TMPDIR="$WTMP" HOME="$WHOME" \
  RUN_AGAINST_BASE_GRACE=1 "$RAB" test-where.sh "$TMP/where.pid") >"$TMP/where.out" 2>&1 &
wpid=$!
set +m
for i in $(seq 1 300); do [ -s "$TMP/where.pid" ] && break; sleep 0.1; done
during=$(ls -A "$HROOT" 2>&1)
kill -TERM "$wpid" 2>/dev/null
for i in $(seq 1 450); do
  case $(ps -o stat= -p "$wpid" 2>/dev/null) in '' | Z*) break ;; esac
  sleep 0.1
done
kill -KILL "$wpid" 2>/dev/null
wait "$wpid"
wrc=$?
if [ "$wrc" -eq 143 ] && case "$during" in run-against-base.*) true ;; *) false ;; esac; then
  ok "the default, TERM mid-run: the tree was there, and the helper exits 143"
else
  ko "default, TERM: rc=$wrc, during the run [$during] -- $(cat "$TMP/where.out")"
fi
where_gone "the default, TERM mid-run" "$HROOT"
# A gone run's directory is named and kept; this live shell's is not named.
sh -c 'exit 0' &
gone_pid=$!
wait "$gone_pid"
mkdir "$HROOT/run-against-base.$gone_pid.AAAAAA" "$HROOT/run-against-base.$$.BBBBBB" "$HROOT/run-against-base.notes"
where_run -- test-where.sh
if [ "$rc" -eq 0 ] && [ "$(grep -c 'is left from a run that is gone' <<<"$out")" -eq 1 ] \
  && grep -qF "run-against-base.$gone_pid.AAAAAA is left from a run that is gone (pid $gone_pid)" <<<"$out" \
  && [ -d "$HROOT/run-against-base.$gone_pid.AAAAAA" ] && [ -d "$HROOT/run-against-base.$$.BBBBBB" ]; then
  ok "a killed run's directory is named and kept; a live run's, and a name with no pid, are not named"
else
  ko "leftovers: rc=$rc, there now [$(ls -A "$HROOT")] -- $out"
fi
where_run HOME= -- test-where.sh
if [ "$rc" -eq 125 ] && grep -qF 'RUN_AGAINST_BASE_DIR' <<<"$out"; then
  ok "no HOME and no XDG_STATE_HOME is refused, naming the variable"
else
  ko "no home: rc=$rc -- $out"
fi
: >"$TMP/where-file"
where_run RUN_AGAINST_BASE_DIR="$TMP/where-file/x" -- test-where.sh
if [ "$rc" -eq 125 ] && grep -qF "cannot make $TMP/where-file/x" <<<"$out"; then
  ok "a directory that cannot be made is refused, not replaced by another"
else
  ko "unmakeable root: rc=$rc -- $out"
fi
rm -f "$R/scripts/test-where.sh"
}

# ---- what the suite leaves behind is not the helper's to wait on ------------------------------
section "leftovers" && {
# An orphan that inherited the suite's stdout holds the output pipe open after the suite exits;
# the helper must still report and clean up promptly, and the orphan must not outlive it.
SECONDS=0
run_rab test-toy.sh --orphan "$TMP/orphan.pid"
took=$SECONDS
opid=$(cat "$TMP/orphan.pid" 2>/dev/null)
if [ "$rc" -eq 1 ] && [ "$took" -lt 20 ] && grep -qF 'exit 1 on origin/main: 1 passed, 1 failed' <<<"$out"; then
  ok "an orphan holding the output does not hold the helper (${took}s)"
else
  ko "orphan: rc=$rc after ${took}s -- $out"
fi
# A killed orphan can sit as a zombie until init reaps it, and kill -0 reaches a zombie.
if [ -n "$opid" ] && case $(ps -o stat= -p "$opid" 2>/dev/null) in '' | Z*) true ;; *) false ;; esac then
  ok "the orphan is stopped with the suite"
else
  ko "the orphan ($opid) outlived the helper"
  [ -n "$opid" ] && kill -KILL "$opid" 2>/dev/null
fi
worktrees_clean "after an orphaned child"

# A background child with a TERM cleanup of its own gets the grace, not a fixed moment: the group
# is what is waited for, not the leader that has already exited.
rm -f "$TMP/graceful.done" "$TMP/graceful.done.ready"
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=4 "$RAB" test-toy.sh --graceful "$TMP/graceful.done" 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && [ -s "$TMP/graceful.done" ]; then
  ok "a left-behind child's TERM cleanup completes within the grace"
else
  ko "graceful: rc=$rc, marker $( [ -s "$TMP/graceful.done" ] && echo present || echo absent) -- $out"
fi
worktrees_clean "after a graceful child"
}

section "paths and interpreters" && {
# A base whose suite path is a symlink out of the checkout: removed, never written through.
run_rab test-link.sh --base linked
if [ "$rc" -eq 0 ] && [ "$(cat "$TMP/victim.sh")" = VICTIM ]; then
  ok "a symlinked suite path in the base is replaced, not written through"
else
  ko "symlink: rc=$rc, victim now: $(cat "$TMP/victim.sh") -- $out"
fi
worktrees_clean "after a symlinked base path"

# A parent component the base keeps as a symlink is replaced, not followed -- not even by mkdir.
run_rab lnk/deep/test-deep.sh --base linked
if [ "$rc" -eq 0 ] && [ -z "$(ls -A "$TMP/outdir")" ]; then
  ok "a symlinked parent in the base is replaced: nothing created outside the worktree"
else
  ko "parent symlink: rc=$rc, outdir holds [$(ls -A "$TMP/outdir")] -- $out"
fi
# A directory in the base where the working tree has the suite file: a path-type change.
run_rab test-dir --base linked
if [ "$rc" -eq 0 ]; then ok "a base directory at the suite's path is replaced"; else ko "dir at suite path: rc=$rc -- $out"; fi
worktrees_clean "after replacing base paths"

# A suite name that starts with a dash is a file, not an option.
run_rab -check.sh
if [ "$rc" -eq 0 ]; then ok "a suite named -check.sh runs"; else ko "leading dash: rc=$rc -- $out"; fi
# A trailing newline is part of the name: the suite named so runs, not its newline-free twin.
run_rab "test-nl.sh"$'\n'
if [ "$rc" -eq 0 ] && ! grep -qF 'WRONG FILE' <<<"$out"; then
  ok "a suite name ending in a newline runs that file"
else
  ko "trailing newline: rc=$rc -- $out"
fi
# A directory literally named `--` is a path component like any other.
run_rab ./--/test-dash.sh
if [ "$rc" -eq 0 ]; then ok "a \`--\` directory on the suite's path installs"; else ko "-- component: rc=$rc -- $out"; fi
# A suite path that is itself a symlink (here, out of the checkout) is refused, not followed.
run_rab test-symleaf.sh
if [ "$rc" -eq 125 ] && grep -qF 'is a symlink' <<<"$out"; then
  ok "a symlinked suite in the working tree is refused"
else
  ko "symlink leaf: rc=$rc -- $out"
fi
# A caller exporting git's repository-local variables (as a git hook does): the suite's git must
# still see the base worktree, not the caller's checkout.
out=$(cd "$R/scripts" && GIT_DIR="$R/.git" GIT_WORK_TREE="$R" RUN_AGAINST_BASE_DIR="$HTMP" "$RAB" test-toy.sh 2>&1)
rc=$?
top=$(sed -n 's/^TOPLEVEL=\([^ ]*\) HERE=.*$/\1/p' <<<"$out")
if [ "$rc" -eq 1 ] && case "$top" in "$HTMP"/*) true ;; *) false ;; esac; then
  ok "GIT_DIR/GIT_WORK_TREE from the caller do not reach the suite"
else
  ko "git env: rc=$rc TOPLEVEL=$top -- $out"
fi
# ...and an exported GIT_INDEX_FILE (staged-file tooling) is not the helper's to write: the base
# worktree's checkout must not overwrite it.
g -C "$R" add scripts/test-new.sh
cp "$R/.git/index" "$TMP/alt-index"
before=$(cksum <"$TMP/alt-index")
g -C "$R" reset -q scripts/test-new.sh
out=$(cd "$R/scripts" && GIT_INDEX_FILE="$TMP/alt-index" RUN_AGAINST_BASE_DIR="$HTMP" "$RAB" test-toy.sh 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && [ "$(cksum <"$TMP/alt-index")" = "$before" ]; then
  ok "an exported GIT_INDEX_FILE is left as it was"
else
  ko "GIT_INDEX_FILE: rc=$rc, index $( [ "$(cksum <"$TMP/alt-index")" = "$before" ] && echo same || echo REWRITTEN) -- $out"
fi
worktrees_clean "after a caller with git's local variables"
# A parent that is a submodule in the base: its content is not checked out there, so the run is
# refused rather than reported as a base failure.
run_rab subdir/test-insub.sh --base linked
if [ "$rc" -eq 125 ] && grep -qF 'is a submodule in linked' <<<"$out"; then
  ok "a path through a submodule of the base is refused"
else
  ko "base gitlink: rc=$rc -- $out"
fi
# A suite in a nested repository (as a submodule's would be) is refused from the outer one: the
# outer base holds none of its neighbours.
g init -q "$R/sub"
cp -p "$R/scripts/test-link.sh" "$R/sub/test-sub.sh"
run_rab ../sub/test-sub.sh
if [ "$rc" -eq 125 ] && grep -qF 'nested repository' <<<"$out"; then
  ok "a suite inside a nested repository is refused from the outer checkout"
else
  ko "nested repo: rc=$rc -- $out"
fi
rm -rf "$R/sub"
# A suite under .git is not a working-tree file.
run_rab "$R/.git/hooks/test-meta"
if [ "$rc" -eq 125 ] && grep -qF 'inside a .git directory' <<<"$out"; then
  ok "a path inside .git is refused"
else
  ko ".git path: rc=$rc -- $out"
fi
# ...and so did one whose `#!/usr/bin/env <prog>` names a program that is not on PATH, which the
# exec cannot see (env itself starts).
run_rab test-envmiss.sh
if [ "$rc" -eq 125 ] && grep -qF 'not on PATH' <<<"$out"; then
  ok "an env shebang naming a missing interpreter exits 125, not env's 127"
else
  ko "env interpreter: rc=$rc -- $out"
fi
# The `-S` form, as common as the plain one: a missing program behind it is caught the same way,
# and a present one runs with the suite's arguments intact.
run_rab test-envS.sh
if [ "$rc" -eq 125 ] && grep -qF 'not on PATH' <<<"$out"; then
  ok "an env -S shebang naming a missing interpreter exits 125"
else
  ko "env -S missing: rc=$rc -- $out"
fi
if [ "$(uname)" = Darwin ] || env -S true 2>/dev/null; then
  run_rab test-envSok.sh a -- b
  if [ "$rc" -eq 0 ] && grep -qF 'ARGS=[a -- b]' <<<"$out"; then
    ok "an env -S shebang with its program present runs, arguments intact"
  else
    ko "env -S present: rc=$rc -- $out"
  fi
fi
# An absolute program is checked as the executable file it names, in either checked shape.
run_rab test-envabs.sh
if [ "$rc" -eq 125 ] && grep -qF 'needs /run-against-base/no/such/interpreter, which is not an executable file here' <<<"$out"; then
  ok "an env shebang naming a missing absolute interpreter exits 125"
else
  ko "env absolute missing: rc=$rc -- $out"
fi
run_rab test-envSabs.sh
if [ "$rc" -eq 125 ] && grep -qF 'not an executable file here' <<<"$out"; then
  ok "...and so does its env -S form"
else
  ko "env -S absolute missing: rc=$rc -- $out"
fi
# Every env form outside the two checked shapes is left to the exec (#459): it runs, and a 126 or
# 127 is marked on the result as possibly env not finding its program. A PATH= assignment is one:
# bash is on our PATH and not on that one, so env's 127 is the run's, with the note; a private
# interpreter found only on that PATH runs, and a passing run carries no note. A quoted -S
# program is env's own splitting: a present one runs (it was refused when the walk looked up the
# literal `'bash'`), and a missing one is env's 127 with the note. A relative program would have
# been looked up from the caller's cwd: the same.
note="is an env form this helper does not check"
if [ "$(uname)" = Darwin ] || env -S true 2>/dev/null; then
  run_rab test-envPATHbad.sh
  if [ "$rc" -eq 127 ] && grep -qF "$note" <<<"$out" && grep -qF 'exit 127 on origin/main' <<<"$out"; then
    ok "a shebang's PATH= is not read: env's 127 is the run's, marked as possibly env's"
  else
    ko "env PATH= bad: rc=$rc -- $out"
  fi
  run_rab test-envPATHok.sh
  if [ "$rc" -eq 0 ] && ! grep -qF "$note" <<<"$out"; then
    ok "a program found only on the shebang's own PATH= runs, with no note on a pass"
  else
    ko "env PATH= ok: rc=$rc -- $out"
  fi
  run_rab test-envSq.sh
  if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on origin/main: 1 passed, 0 failed' <<<"$out"; then
    ok "a quoted env -S program that is present runs, not refused"
  else
    ko "env -S quoted present: rc=$rc -- $out"
  fi
  run_rab test-envSqmiss.sh
  if [ "$rc" -eq 127 ] && grep -qF "$note" <<<"$out"; then
    ok "a quoted env -S program that is missing is env's 127, marked"
  else
    ko "env -S quoted missing: rc=$rc -- $out"
  fi
fi
run_rab test-envrel.sh
if [ "$rc" -eq 127 ] && grep -qF "$note" <<<"$out"; then
  ok "a relative env program is not looked up from the caller's cwd: env's 127, marked"
else
  ko "env relative program: rc=$rc -- $out"
fi
# GNU env's long spelling of -S, where env has it.
if env --split-string=true 2>/dev/null; then
  run_rab test-envlong.sh
  if [ "$rc" -eq 127 ] && grep -qF "$note" <<<"$out"; then
    ok "env --split-string= is not read: env's 127, marked"
  else
    ko "env --split-string=: rc=$rc -- $out"
  fi
fi
# A NUL byte in the output does not make the log binary to the tally's grep.
run_rab test-nul.sh
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on origin/main: 1 passed, 0 failed' <<<"$out"; then
  ok "a NUL byte in the suite's output still leaves its tally on the result"
else
  ko "NUL in output: rc=$rc -- $(tr '\000' '@' <<<"$out")"
fi
# A suite whose interpreter is missing never ran: that is the helper's 125, not a base failure.
run_rab test-noexec.sh
if [ "$rc" -eq 125 ] && grep -qF 'it never ran' <<<"$out"; then
  ok "a suite that cannot be started exits 125, not 126/127"
else
  ko "exec failure: rc=$rc -- $out"
fi
worktrees_clean "after path-shape cases"
}

section "output capture and grace" && {
# A capture that never ends is the helper's 125, and the refusal names what holds it (#479): here
# a process the suite moved to a session of its own, which the group stop cannot reach.
rm -f "$TMP/escape.pid"
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_TEE_DRAIN=2 "$RAB" test-escape.sh "$TMP/escape.pid" "$$" 2>&1)
rc=$?
epid=$(cat "$TMP/escape.pid" 2>/dev/null)
if command -v lsof >/dev/null 2>&1 || command -v fuser >/dev/null 2>&1; then
  want="the fifo is also open in [$epid "
else
  want="the fifo is also open in [no lsof or fuser here"
fi
if [ "$rc" -eq 125 ] && [ -n "$epid" ] && grep -qF "capturing the suite's output failed (tee: timeout: tee is [" <<<"$out" \
  && grep -qF -- "$want" <<<"$out"; then
  ok "a capture held open past the drain exits 125 and names the holder"
else
  ko "escaped holder: rc=$rc holder=$epid -- $out"
fi
[ -z "$epid" ] || kill "$epid" 2>/dev/null
rm -f "$TMP/escape.pid"
worktrees_clean "after an escaped holder"
# A capture whose reader lost its last writer's EOF (#479: the macOS kernel can, and a tee that
# has read every byte then sleeps on with no writer left) is released by the drain, which opens
# the fifo and closes it again while tee waits. The stand-in is a tee that, once at EOF, opens its
# fifo a second time and waits there for a writer to come and go: nothing but the drain's open
# provides one. It logs each such wait, so a run that never used it cannot pass. The wait is an
# exec'd cat that opens the fifo itself, so the drain's TERM on a timeout ends it (a shell blocked
# in a redirection's open survives TERM, and would hold this suite's output pipe for good).
mkdir -p "$TMP/lost-eof-bin"
{
  printf '#!/bin/sh\n'
  printf '%s "$@" || exit\n' "$(command -v tee)"
  printf 'echo waiting >>%s\n' "$TMP/lost-eof.log"
  printf '%s\n' 'exec cat "${1%/*}/fifo" >/dev/null'
} >"$TMP/lost-eof-bin/tee"
chmod +x "$TMP/lost-eof-bin/tee"
rm -f "$TMP/lost-eof.log"
SECONDS=0
out=$(cd "$R/scripts" && PATH="$TMP/lost-eof-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_TEE_DRAIN=10 "$RAB" test-link.sh 2>&1)
rc=$?
took=$SECONDS
if [ "$rc" -eq 0 ] && [ "$(cat "$TMP/lost-eof.log" 2>/dev/null)" = waiting ] && [ "$took" -lt 10 ] \
  && grep -qF 'exit 0 on origin/main: 1 passed, 0 failed' <<<"$out" && ! grep -qF 'tee: ' <<<"$out"; then
  ok "a capture that lost its EOF is released by the drain's open of the fifo (${took}s)"
else
  ko "lost EOF: rc=$rc after ${took}s, waits [$(cat "$TMP/lost-eof.log" 2>/dev/null)] -- $out"
fi
worktrees_clean "after a lost EOF"
# ...and a batch's: its own capture and its mutant run's, one wait each.
printf '%s\n' 'lib.sh s/$/ # mutated/' >"$TMP/lost-eof.mutants"
rm -f "$TMP/lost-eof.log"
out=$(cd "$R/scripts" && PATH="$TMP/lost-eof-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_TEE_DRAIN=10 "$RAB" test-toy.sh --mutants "$TMP/lost-eof.mutants" 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && [ "$(grep -c '^waiting$' "$TMP/lost-eof.log" 2>/dev/null)" -eq 2 ] \
  && grep -qxF 'run-against-base: batch: 0 killed, 1 survived, 0 refused, of 1; survived: [1]' <<<"$out" \
  && ! grep -qF 'tee: ' <<<"$out"; then
  ok "...and so are a batch's capture and its mutant run's"
else
  ko "lost EOF in a batch: rc=$rc, waits [$(cat "$TMP/lost-eof.log" 2>/dev/null)] -- $out"
fi
worktrees_clean "after a lost EOF in a batch"
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_TEE_DRAIN=x "$RAB" test-toy.sh 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'RUN_AGAINST_BASE_TEE_DRAIN must be whole seconds' <<<"$out"; then
  ok "a malformed drain is refused up front"
else
  ko "drain x: rc=$rc -- $out"
fi

# The grace is validated before anything is allocated; a suite's own 125 is not the helper's.
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=0.5 "$RAB" test-toy.sh 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'must be whole seconds' <<<"$out"; then
  ok "a fractional grace is refused up front"
else
  ko "grace 0.5: rc=$rc -- $out"
fi
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=09 "$RAB" test-toy.sh 2>&1)
rc=$?
if [ "$rc" -eq 1 ]; then ok "a zero-padded grace (09) is read as decimal"; else ko "grace 09: rc=$rc -- $out"; fi
# The suite's grace is not tee's: with it at 0, a tee that has not yet seen EOF the instant the
# suite exits is still draining, not a failed capture (a macOS CI runner once took over a second).
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=0 "$RAB" test-toy.sh 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on origin/main: 1 passed, 1 failed' <<<"$out"; then
  ok "a zero grace still reads the suite's output and status"
else
  ko "grace 0: rc=$rc -- $out"
fi
run_rab test-toy.sh --rc125
if [ "$rc" -eq 1 ] && grep -qF 'exit 125 on origin/main' <<<"$out"; then
  ok "a suite's own 125 is reported, and exits 1"
else
  ko "suite 125: rc=$rc -- $out"
fi
worktrees_clean "after grace and 125 cases"
}

section "checkout shapes" && {
# A suite that leaves an unreadable directory behind: the scratch still goes (as root the
# permissions never bite, so this passes trivially there).
run_rab test-toy.sh --lockout
if [ "$rc" -eq 1 ]; then ok "an unreadable leftover: the suite's status is reported"; else ko "lockout: rc=$rc -- $out"; fi
worktrees_clean "after an unreadable leftover"

# A sparse source checkout: its patterns are copied into the base worktree, and a suite reading a
# file outside them would fail there for want of it. The base is filled in; the source stays
# sparse.
SP="$TMP/sparse"
g init -q "$SP"
mkdir -p "$SP/a" "$SP/b"
printf 'data\n' >"$SP/b/data"
printf '#!/usr/bin/env bash\nHERE=$(cd "$(dirname "$0")" && pwd -P)\n[ -f "$HERE/../b/data" ] && echo "1 passed, 0 failed"\n' >"$SP/a/test-sp.sh"
chmod +x "$SP/a/test-sp.sh"
g -C "$SP" add -A
g -C "$SP" commit -qm base
g -C "$SP" sparse-checkout set a >/dev/null 2>&1
printf '# edited\n' >>"$SP/a/test-sp.sh"
out=$(cd "$SP/a" && RUN_AGAINST_BASE_DIR="$HTMP" "$RAB" test-sp.sh --base HEAD 2>&1)
rc=$?
if [ "$rc" -eq 0 ] && [ ! -e "$SP/b/data" ]; then
  ok "a sparse source: the base worktree is complete, the source stays sparse"
else
  ko "sparse: rc=$rc, source b/data $( [ -e "$SP/b/data" ] && echo present || echo absent) -- $out"
fi
if [ -z "$(ls -A "$HTMP")" ] && [ "$(git -C "$SP" worktree list --porcelain | grep -c '^worktree ')" -eq 1 ]; then
  ok "after a sparse source: no worktree registered, no scratch left"
else
  ko "after a sparse source: $(git -C "$SP" worktree list)"
fi

# Another worktree of the repository whose directory is gone is not the helper's to forget:
# `git worktree prune` would drop its registration along with any of the helper's own.
g -C "$R" worktree add -q --detach "$TMP/stale-wt" HEAD
rm -rf "$TMP/stale-wt"
run_rab test-toy.sh
if git -C "$R" worktree list --porcelain | grep -qxF "worktree $TMP/stale-wt"; then
  ok "an unrelated missing worktree stays registered"
else
  ko "the unrelated worktree's registration was pruned -- $out"
fi
g -C "$R" worktree prune
worktrees_clean "after an unrelated missing worktree"

# Submodules of the base elsewhere than the suite's path are not checked out; the result says so.
run_rab test-link.sh --base linked
if grep -qF 'note: linked has 1 submodule(s), not checked out here' <<<"$out"; then
  ok "a base's submodules are named on the result"
else
  ko "submodule note missing -- $out"
fi
}

# ---- --also: a fixture library that changed with the suite rides into the base (#501) ---------
section "also" && {
run_rab test-fix.sh
if [ "$rc" -eq 2 ] && grep -qF 'NO FIXTURE LIBRARY' <<<"$out"; then
  ok "without --also only the suite is copied: the base run lacks the new library"
else
  ko "no --also: rc=$rc -- $out"
fi
run_rab test-fix.sh --also fixlib.sh
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && ! grep -qF 'NO FIXTURE LIBRARY' <<<"$out" \
  && grep -qF 'run-against-base: also: scripts/fixlib.sh (working tree)' <<<"$out"; then
  ok "--also carries the library, so the base fails for the base's reason, and says it carried it"
else
  ko "--also: rc=$rc -- $out"
fi
run_rab test-fix.sh --also fixlib.sh --base fixed
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on fixed: 1 passed, 0 failed' <<<"$out"; then
  ok "...options in any order: --also before --base, and a fixed base passes"
else
  ko "--also then --base: rc=$rc -- $out"
fi
if ! grep -qF 'add() { echo $(($1 - $2)); }' "$R/scripts/lib.sh"; then
  ok "...and the working tree's own library was never carried with it"
else
  ko "the working tree's lib.sh changed"
fi
run_rab test-fix.sh --also fixlink.sh
if [ "$rc" -eq 125 ] && grep -qF 'is a symlink' <<<"$out"; then
  ok "an --also path that is a symlink is refused like a suite"
else
  ko "--also symlink: rc=$rc -- $out"
fi
run_rab test-fix.sh --also "$TMP/outside.sh"
if [ "$rc" -eq 125 ] && grep -qF 'is not inside this checkout' <<<"$out"; then
  ok "...and so is one outside the checkout"
else
  ko "--also outside: rc=$rc -- $out"
fi
run_rab test-fix.sh --also
if [ "$rc" -eq 125 ] && grep -qF -- '--also needs a path' <<<"$out"; then
  ok "...and an --also with no path"
else
  ko "--also bare: rc=$rc -- $out"
fi
worktrees_clean "after --also cases"
}

# ---- --mutate: a mutant of the change, made in the throwaway worktree only (#501, #545) ---------
section "mutate" && {
run_rab test-toy.sh --mutate lib.sh 's/+/-/'
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" \
  && grep -qF 'run-against-base: mutant: scripts/lib.sh: s/+/-/' <<<"$out" \
  && grep -qF 'exit 1 on the working tree: 1 passed, 1 failed' <<<"$out"; then
  ok "a mutant that undoes the fix turns the new case red, and the run names the mutation"
else
  ko "mutant: rc=$rc -- $out"
fi
if [ "$(cksum <"$R/scripts/lib.sh")" = "$lib_before" ] && [ "$(git -C "$R" status --porcelain)" = "$status_before" ]; then
  ok "...and the live tree is untouched"
else
  ko "the mutant reached the live tree: $(git -C "$R" status --porcelain)"
fi
if [ -z "$(git -C "$R" stash list)" ]; then
  ok "...and the working-tree snapshot leaves no stash entry behind"
else
  ko "the snapshot left a stash entry: $(git -C "$R" stash list)"
fi
# The snapshot is the working tree, uncommitted fix included: the base commit would fail this
# suite, so a mutant that leaves the logic alone passing is what shows the snapshot is not HEAD.
run_rab test-toy.sh --mutate lib.sh 's/$/ # mutated/'
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on the working tree: 2 passed, 0 failed' <<<"$out"; then
  ok "without --base a mutant runs on the working tree's uncommitted state, not on HEAD"
else
  ko "snapshot: rc=$rc -- $out"
fi
run_rab test-toy.sh --base fixed --mutate lib.sh 's/+/-/'
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on fixed: 1 passed, 1 failed' <<<"$out"; then
  ok "...and with --base the mutation applies to that ref's copy"
else
  ko "mutant on --base: rc=$rc -- $out"
fi
# A mutation of a carried file: --also first, then the mutation, in that order whatever the flags'.
run_rab test-fix.sh --base fixed --mutate fixlib.sh 's/5/6/' --also fixlib.sh
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out"; then
  ok "a mutation may name a file --also carried"
else
  ko "mutant of an --also file: rc=$rc -- $out"
fi
run_rab test-toy.sh --mutate lib.sh 's/no-such-text/x/'
if [ "$rc" -eq 125 ] && grep -qF 'changed nothing in scripts/lib.sh' <<<"$out"; then
  ok "a mutation that changes nothing is refused: it is not a mutant"
else
  ko "no-op mutant: rc=$rc -- $out"
fi
run_rab test-toy.sh --mutate test-new.sh 's/1 passed/2 passed/' --base fixed
if [ "$rc" -eq 125 ] && grep -qF 'nothing there to mutate' <<<"$out"; then
  ok "a mutation of a file the run's tree does not hold is refused"
else
  ko "mutant of a missing file: rc=$rc -- $out"
fi
# An untracked file is in the live tree but not in the snapshot: the refusal says so and names
# the way through, rather than calling the working tree empty there.
printf '%s\n' 'echo 2' >"$R/scripts/untracked.sh"
run_rab test-toy.sh --mutate untracked.sh 's/2/3/'
if [ "$rc" -eq 125 ] && grep -qF 'scripts/untracked.sh is untracked, and the working-tree snapshot holds tracked files only' <<<"$out" \
  && grep -qF -- '--also scripts/untracked.sh' <<<"$out"; then
  ok "a mutation of an untracked file is refused as untracked, naming --also"
else
  ko "mutant of an untracked file: rc=$rc -- $out"
fi
run_rab test-toy.sh --mutate untracked.sh 's/2/3/' --also untracked.sh
if [ "$rc" -eq 0 ] && grep -qF 'mutant: scripts/untracked.sh: s/2/3/' <<<"$out"; then
  ok "...and carried with --also it is mutated"
else
  ko "mutant of an untracked file carried: rc=$rc -- $out"
fi
rm -f "$R/scripts/untracked.sh"
run_rab test-toy.sh --mutate lib.sh
if [ "$rc" -eq 125 ] && grep -qF -- '--mutate needs a file and a sed expression' <<<"$out"; then
  ok "a --mutate without its expression is refused"
else
  ko "--mutate bare: rc=$rc -- $out"
fi
# An interrupted mutant run leaves the live tree as it was: the mutant only ever existed in the
# throwaway worktree, which goes with the run.
rm -f "$TMP/mut.pid"
set -m
(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 exec "$RAB" test-toy.sh --mutate lib.sh 's/+/-/' --slow "$TMP/mut.pid") >"$TMP/mut.out" 2>&1 &
mpid=$!
set +m
for i in $(seq 1 300); do [ -s "$TMP/mut.pid" ] && break; sleep 0.1; done
kill -TERM "$mpid" 2>/dev/null
wait "$mpid"
mrc=$?
if [ "$mrc" -eq 143 ] && [ "$(cksum <"$R/scripts/lib.sh")" = "$lib_before" ]; then
  ok "a mutant run stopped by TERM leaves the live tree as it was"
else
  ko "interrupted mutant: rc=$mrc, lib.sh $( [ "$(cksum <"$R/scripts/lib.sh")" = "$lib_before" ] && echo same || echo CHANGED) -- $(cat "$TMP/mut.out")"
fi
worktrees_clean "after --mutate cases"
}

# ---- --timeout: a hang is a failing base, not a run without a verdict (#501, #549) -------------
section "timeout" && {
# timeout_case LABEL MODE [helper env...]: the hanging suite is stopped, the run exits 124, and the
# suite and the worktree are gone, well inside the bound that a missing timeout would cross.
timeout_case() {
  local label=$1 mode=$2 pidf="$TMP/to.pid.$1" spid
  shift 2
  rm -f "$pidf"
  SECONDS=0
  out=$(cd "$R/scripts" && env RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$@" "$RAB" test-toy.sh $TIMEOUT_ARGS "$mode" "$pidf" 2>&1)
  rc=$?
  took=$SECONDS
  spid=$(cat "$pidf" 2>/dev/null)
  if [ "$rc" -eq 124 ] && [ "$took" -lt 30 ] && grep -qF 'exit 124 on origin/main: timed out after 2s' <<<"$out"; then
    ok "$label: the hang is reported as the base failing, exit 124 (${took}s)"
  else
    ko "$label: rc=$rc after ${took}s -- $out"
  fi
  if [ -n "$spid" ] && case $(ps -o stat= -p "$spid" 2>/dev/null) in '' | Z*) true ;; *) false ;; esac then
    ok "$label: the hung suite is stopped"
  else
    ko "$label: the suite ($spid) outlived the timeout"
    [ -n "$spid" ] && kill -KILL "$spid" 2>/dev/null
  fi
  worktrees_clean "after $label"
}
TIMEOUT_ARGS="--timeout 2"
timeout_case "--timeout" --slow
# A suite that ignores TERM is killed after the grace, as at any other stop.
timeout_case "--timeout on a suite ignoring TERM" --stubborn
TIMEOUT_ARGS=
timeout_case "RUN_AGAINST_BASE_TIMEOUT" --slow RUN_AGAINST_BASE_TIMEOUT=2
# A suite that finishes inside the timeout is judged as ever.
run_rab test-toy.sh --timeout 30
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on origin/main: 1 passed, 1 failed' <<<"$out"; then
  ok "a suite that finishes inside the timeout reports its own status"
else
  ko "timeout not reached: rc=$rc -- $out"
fi
run_rab test-toy.sh --timeout 30 --rc124
if [ "$rc" -eq 1 ] && grep -qF 'exit 124 on origin/main' <<<"$out"; then
  ok "...and a suite's own 124 exits 1 while a timeout is armed, so 124 means the timeout"
else
  ko "suite 124 with a timeout: rc=$rc -- $out"
fi
run_rab test-toy.sh --timeout 1.5
if [ "$rc" -eq 125 ] && grep -qF 'must be whole seconds' <<<"$out"; then
  ok "a fractional timeout is refused up front"
else
  ko "timeout 1.5: rc=$rc -- $out"
fi
worktrees_clean "after --timeout cases"

# A suite that locks its own worktree: a single --force refuses a locked one.
run_rab test-toy.sh --lock
if [ "$rc" -eq 1 ]; then ok "a locked worktree: the suite's status is still reported"; else ko "lock: rc=$rc -- $out"; fi
worktrees_clean "after the suite locked its worktree"
}

# ---- a *.py suite: a lib/ module through the base's scripts/py, any other under python3 --------
section "python suites" && {
# A second scratch repo shaped like this one: scripts/py (this checkout's own) and a package under
# lib/ whose unit file imports it by name and relatively. The base's library is buggy, the working
# tree fixes it and adds the case the base fails. No PYTHONPATH reaches the helper, so the case
# reaches the test's own verdict only if the helper puts lib/ on the path itself.
P="$TMP/pyrepo"
g init -q --bare "$TMP/pyorigin.git"
g init -q "$P"
mkdir -p "$P/lib/toy/tests" "$P/scripts"
: >"$P/lib/toy/__init__.py"
: >"$P/lib/toy/tests/__init__.py"
printf '%s\n' 'def add(a, b):' '    return a - b' >"$P/lib/toy/calc.py"
printf '%s\n' 'ZERO = 0' >"$P/lib/toy/tests/helper.py"
cat >"$P/lib/toy/tests/test_calc.py" <<'EOF'
import unittest

from toy.calc import add

from . import helper


class TestAdd(unittest.TestCase):
    def test_add_zero(self):
        self.assertEqual(add(2, helper.ZERO), 2)


if __name__ == "__main__":
    unittest.main()
EOF
printf '%s\n' 'OK = True' >"$P/scripts/plainlib.py"
cat >"$P/scripts/test-plain.py" <<'EOF'
import os
import sys

import plainlib  # from the file's own directory, as `python3 <file>` puts it on sys.path

print("PYTHONPATH=" + os.environ.get("PYTHONPATH", "<unset>"))
print("1 passed, 0 failed" if plainlib.OK else "0 passed, 1 failed")
sys.exit(0 if plainlib.OK else 1)
EOF
g -C "$P" add -A
g -C "$P" commit -qm old
g -C "$P" branch old
cp -p "$HERE/py" "$P/scripts/py"
g -C "$P" add -A
g -C "$P" commit -qm 'add scripts/py'
g -C "$P" remote add origin "$TMP/pyorigin.git"
g -C "$P" push -q origin main
g -C "$P" fetch -q origin
g -C "$P" checkout -qb unrunnable
chmod -x "$P/scripts/py"
g -C "$P" -c core.fileMode=true commit -qam 'scripts/py loses its mode'
g -C "$P" checkout -q main
chmod +x "$P/scripts/py"
g -C "$P" checkout -qb fixed
printf '%s\n' 'def add(a, b):' '    return a + b' >"$P/lib/toy/calc.py"
g -C "$P" commit -qam fix
g -C "$P" checkout -q main
# The working tree: the fix, the new case, and a lib/ file no module name can reach.
printf '%s\n' 'def add(a, b):' '    return a + b' >"$P/lib/toy/calc.py"
cat >"$P/lib/toy/tests/test_calc.py" <<'EOF'
import unittest

from toy.calc import add

from . import helper


class TestAdd(unittest.TestCase):
    def test_add_zero(self):
        self.assertEqual(add(2, helper.ZERO), 2)

    def test_add_nonzero(self):
        self.assertEqual(add(2, 3), 5)


if __name__ == "__main__":
    unittest.main()
EOF
cp -p "$P/lib/toy/tests/test_calc.py" "$P/lib/toy/tests/test-dash.py"
printf '%s\n' 'import unittest' >"$P/lib/toy/tests/test_empty.py"
printf '%s\n' 'import sys' 'sys.exit(5)' >"$P/lib/toy/tests/test_exit5.py"
mkdir -p "$P/lib/toy/loose"
cp -p "$P/lib/toy/tests/test_calc.py" "$P/lib/toy/loose/test_loose.py"
printf '#!/bin/sh\nexec sleep 60\n' >"$TMP/interp-bin/rab-hanging-python"
chmod +x "$TMP/interp-bin/rab-hanging-python"
PY_EXTRA=
# run_py ARGS...: the helper from the root of the Python scratch checkout, PYTHONPATH unset.
run_py() {
  out=$(cd "$P" && env -u PYTHONPATH ${PY_EXTRA:+"$PY_EXTRA"} RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" "$@" 2>&1)
  rc=$?
}
py_clean() {
  local n left
  n=$(git -C "$P" worktree list --porcelain | grep -c '^worktree ')
  left=$(ls -A "$HTMP")
  if [ "$n" -eq 1 ] && [ -z "$left" ]; then
    ok "$1: no worktree registered, no scratch left"
  else
    ko "$1: $n worktrees registered, scratch left: [$left] -- $(git -C "$P" worktree list)"
  fi
}
wt_out=$(cd "$P" && env -u PYTHONPATH scripts/py -m unittest toy.tests.test_calc 2>&1)
wt_rc=$?
if [ "$wt_rc" -eq 0 ] && grep -qF 'Ran 2 tests' <<<"$wt_out"; then
  ok "py control: the new unit file passes in the working tree"
else
  ko "py control: the unit file should pass in the working tree (rc=$wt_rc) -- $wt_out"
fi
run_py lib/toy/tests/test_calc.py -v
if [ "$rc" -eq 1 ] && grep -qE '^test_add_nonzero .* FAIL$' <<<"$out" && grep -qE '^test_add_zero .* ok$' <<<"$out" \
  && ! grep -qE 'ImportError|ModuleNotFoundError' <<<"$out"; then
  ok "a lib/ unit file reaches its own verdict on the base, no PYTHONPATH set: the new case fails there"
else
  ko "lib/ unit file on the base: want rc 1 with test_add_nonzero FAIL and no import error; rc=$rc -- $out"
fi
if grep -qF 'run-against-base: runs as: ./scripts/py -m unittest toy.tests.test_calc' <<<"$out" \
  && grep -qF 'run-against-base: exit 1 on origin/main: FAILED (failures=1)' <<<"$out"; then
  ok "...run as \`scripts/py -m unittest <module>\`, which the run names, with unittest's verdict reported"
else
  ko "want the runs-as line and unittest's verdict -- $out"
fi
run_py lib/toy/tests/test_calc.py --base fixed -k test_add_nonzero
if [ "$rc" -eq 0 ] && grep -qF 'Ran 1 test' <<<"$out" && grep -qF 'exit 0 on fixed: OK' <<<"$out"; then
  ok "a fixed base passes, and the suite args reach unittest (-k picks the case)"
else
  ko "fixed base with -k: rc=$rc -- $out"
fi
# unittest exit 5 (NO TESTS RAN) is refused as 125 with the corrected command, never a suite exit (#1338).
run_py lib/toy/tests/test_calc.py -v -k "test_add_zero or test_add_nonzero"
if [ "$rc" -eq 125 ] \
  && grep -qF 'NO TESTS RAN' <<<"$out" \
  && grep -qF -- 'lib/toy/tests/test_calc.py -v -k test_add_zero -k test_add_nonzero' <<<"$out" \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "lib/ unittest exit 5 from pytest-style \`-k \"a or b\"\` exits 125 with repeated -k, never exit 5"
else
  ko "lib/ unittest exit 5 pytest or: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py -v -k test_add_zero -k test_add_nonzero
if [ "$rc" -eq 1 ] && grep -qF 'Ran 2 tests' <<<"$out" && grep -qE '^test_add_nonzero .* FAIL$' <<<"$out"; then
  ok "...and the corrected repeated -k command reaches the real base failure"
else
  ko "lib/ unittest corrected repeated -k: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py --base fixed -vk"test_add_zero or test_add_nonzero"
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'lib/toy/tests/test_calc.py --base fixed -v -k test_add_zero -k test_add_nonzero' <<<"$out" \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "...preserving --base and combined -vk in the repeated -k correction"
else
  ko "lib/ unittest exit 5 -vk: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py -k="test_add_zero or test_add_nonzero"
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'lib/toy/tests/test_calc.py -k test_add_zero -k test_add_nonzero' <<<"$out" \
  && ! grep -qF -- '-k =test_add_zero' <<<"$out" \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "...and stripping argparse's \`=\` separator on \`-k=...\` before splitting OR"
else
  ko "lib/ unittest exit 5 -k=: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py -k "*_zero or *_nonzero"
if [ "$rc" -eq 125 ] \
  && grep -qF -- '-k \*_zero -k \*_nonzero' <<<"$out" \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "...and glob patterns in \`-k \"a* or b*\"\` are shell-quoted without expanding against cwd"
else
  ko "lib/ unittest exit 5 glob or: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py --base fixed -v -k no_such_test
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'run the module without -k:' <<<"$out" \
  && grep -qF -- 'lib/toy/tests/test_calc.py --base fixed -v' <<<"$out" \
  && ! grep -vF 'run-against-base: ran: ' <<<"$out" | grep -qF -- '-k no_such_test' \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "lib/ unittest exit 5 from an unmatched -k exits 125 suggesting the module without -k"
else
  ko "lib/ unittest exit 5 unmatched -k: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py -k "test_add_zero and not test_add_nonzero"
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'run the module without -k:' <<<"$out" \
  && ! grep -qF -- '-k and' <<<"$out" \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "...and pytest boolean expressions with and/not fall back to running without -k"
else
  ko "lib/ unittest exit 5 and/not: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py -k "test_add_zero or test_add_nonzero" -k no_such_extra
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'lib/toy/tests/test_calc.py -k test_add_zero -k test_add_nonzero -k no_such_extra' <<<"$out" \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "...and a second plain -k beside a pytest-or -k is preserved intact"
else
  ko "lib/ unittest exit 5 mixed -k: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_empty.py
if [ "$rc" -eq 125 ] \
  && grep -qF 'NO TESTS RAN' <<<"$out" \
  && grep -qF -- 'lib/toy/tests/test_empty.py' <<<"$out" \
  && ! grep -qF 'run-against-base: exit 5 on' <<<"$out"; then
  ok "lib/ unittest exit 5 from a module with 0 test methods exits 125 too"
else
  ko "lib/ unittest exit 5 empty module: rc=$rc -- $out"
fi
# On an older base without scripts/py, plain `python3 ./<file>` is not the unittest runner, so its
# own exit 5 stays exit 5 rather than being refused as NO TESTS RAN.
run_py lib/toy/tests/test_exit5.py --base old
if [ "$rc" -eq 5 ] && grep -qF 'run-against-base: exit 5 on old:' <<<"$out" \
  && ! grep -qF 'NO TESTS RAN' <<<"$out"; then
  ok "...while a base without scripts/py (plain python3 fallback) keeps its own exit 5"
else
  ko "lib/ plain python3 exit 5: rc=$rc -- $out"
fi
# A test name unittest cannot load is its failed test, never the base's failure (#1622).
for name in TestAdd.test_add_zero toy.tests.test_calc.Add toy.tests.test_calc.TestAdd.test_no_such toy.tests.test_calk; do
  run_py lib/toy/tests/test_calc.py "$name"
  if [ "$rc" -eq 125 ] && grep -qF "unittest could not load $name in origin/main" <<<"$out" && ! grep -q '^Ran ' <<<"$out"; then
    ok "a suite-form test name unittest cannot load is refused before any test runs: $name"
  else
    ko "unloadable name $name: rc=$rc -- $out"
  fi
done
# ...while a named module that is there and fails to import what the base lacks is the base failing.
printf '%s\n' 'import unittest' 'import toy.fresh' 'class T(unittest.TestCase):' '    def test_x(self): pass' >"$P/lib/toy/tests/test_fresh.py"
run_py lib/toy/tests/test_fresh.py toy.tests.test_fresh.T.test_x
rm -f "$P/lib/toy/tests/test_fresh.py"
if [ "$rc" -eq 1 ] && grep -qF '_FailedTest.test_fresh)' <<<"$out" && grep -qF "No module named 'toy.fresh'" <<<"$out"; then
  ok "...and a named module whose own import fails on the base is the base's failure, exit 1"
else
  ko "a module that fails to import on the base: rc=$rc -- $out"
fi
# A test that an import error ended on the base tested nothing, and the lines after the result say so
# (#2027). test_quotes and test_group end in an error that only holds one; -b captures test_nested's
# whole report of a run of its own.
printf '%s\n' 'NEW = 1' >"$P/lib/toy/fresh.py"
printf '%s\n' 'def add(a, b):' '    return a + b' 'def twice(a):' '    return a + a' >"$P/lib/toy/calc.py"
cat >"$P/lib/toy/tests/test_imports.py" <<'EOF'
import sys
import unittest


class T(unittest.TestCase):
    def test_module(self):
        import toy.fresh

    def test_name(self):
        try:
            {}["x"]
        except KeyError:
            from toy.calc import twice

    def test_value(self):
        from toy.calc import add
        self.assertEqual(add(2, 3), 5)

    def test_quotes(self):
        from toy.calc import add
        if add(2, 3) != 5:
            raise ValueError("a child said:\nTraceback (most recent call last):\n  File x\nImportError: quoted")

    def test_group(self):
        from toy.calc import add
        try:
            import toy.fresh
        except ImportError as error:
            raise ExceptionGroup("the base lacks it", [error])
        self.assertEqual(add(2, 3), 5)

    def test_subtest(self):
        with self.subTest(i=1):
            import toy.fresh

    def test_nested(self):
        unittest.TextTestRunner(stream=sys.stderr).run(unittest.TestSuite())
        import toy.fresh

    @unittest.expectedFailure
    def test_unexpected_one(self):
        from toy.calc import add
        self.assertNotEqual(add(2, 3), 5)

    @unittest.expectedFailure
    def test_unexpected_two(self):
        from toy.calc import add
        self.assertNotEqual(add(2, 3), 5)


class Imports(unittest.TestCase):
    failureException = ImportError

    def test_failure(self):
        from toy.calc import add
        with self.subTest(i=1):
            if add(2, 3) != 5:
                self.fail("wrong result")
EOF
run_py lib/toy/tests/test_imports.py -k test_module -k test_name
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: exit 1 on origin/main: FAILED (errors=2)' <<<"$out" \
  && grep -qxF "run-against-base: note: ERROR test_module (toy.tests.test_imports.T.test_module) stopped at an import and tested nothing: its traceback is in unittest's report above" <<<"$out" \
  && grep -qF 'note: ERROR test_name (toy.tests.test_imports.T.test_name) stopped at an import' <<<"$out" \
  && tail -n 2 <<<"$out" | grep -qF 'note: 2 of 2 red tests stopped at an import -- nothing was tested, so this run is NO control: if the change adds or changes that module, --also <its file> carries it'; then
  ok "a base run red only on import errors names each, says it is no control and how to carry the module"
else
  ko "a run red only on import errors: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_imports.py -b
if [ "$rc" -eq 1 ] && [ "$(grep -c 'note: ERROR .* stopped at an import and tested nothing' <<<"$out")" -eq 4 ] \
  && grep -qF 'note: ERROR test_subtest (toy.tests.test_imports.T.test_subtest) (i=1) stopped at an import' <<<"$out" \
  && grep -qF 'note: 4 of 10 red tests stopped at an import -- those are no control' <<<"$out"; then
  ok "...beside real failures only the import errors are named, not an error that quotes or groups one"
else
  ko "import errors beside real failures: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_imports.py -k test_value
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on origin/main: FAILED (failures=1)' <<<"$out" && ! grep -qF 'stopped at an import' <<<"$out"; then
  ok "...and a run red on its own assertion gets no such line"
else
  ko "a real base failure: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_imports.py -b -k test_nested
if [ "$rc" -eq 1 ] && grep -qF 'note: 1 of 1 red tests stopped at an import -- nothing was tested' <<<"$out"; then
  ok "...a captured report of a run inside the test does not hide its import error"
else
  ko "a nested report under -b: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_imports.py -k test_group
if [ "$rc" -eq 1 ] && grep -qF 'ExceptionGroup: the base lacks it' <<<"$out" && ! grep -qF 'stopped at an import' <<<"$out"; then
  ok "...and an exception group that holds one is not one"
else
  ko "an exception group: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_imports.py -k test_failure
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on origin/main: FAILED (failures=1)' <<<"$out" && ! grep -qF 'stopped at an import' <<<"$out"; then
  ok "...nor is a subtest that unittest lists as a failure, whatever its failureException"
else
  ko "a subtest failure whose class is ImportError: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_imports.py --also lib/toy/fresh.py -k test_module
if [ "$rc" -eq 0 ]; then ok "...and carrying the module's file lets the test run"; else ko "--also the missing module: rc=$rc -- $out"; fi
# The command form's scripts/py -m unittest is the same main; any other command is not read.
run_py --command --also lib/toy/tests/test_imports.py -- scripts/py -m unittest toy.tests.test_imports.T.test_module
if [ "$rc" -eq 1 ] && grep -qF 'note: 1 of 1 red tests stopped at an import -- nothing was tested' <<<"$out" \
  && grep -qF 'command: ./scripts/py -m unittest toy.tests.test_imports.T.test_module (the run tree' <<<"$out"; then
  ok "...and the command form's scripts/py -m unittest is read the same way"
else
  ko "import error in the command form: rc=$rc -- $out"
fi
run_py --command --also lib/toy/tests/test_imports.py -- scripts/py -m unittest toy.tests.test_imports toy.tests.test_imports.T.test_no_such
if [ "$rc" -eq 125 ] && grep -qF 'unittest could not load toy.tests.test_imports.T.test_no_such in origin/main' <<<"$out" && ! grep -q '^Ran ' <<<"$out"; then
  ok "...and refuses a name it cannot load before any test runs"
else
  ko "unloadable name in the command form: rc=$rc -- $out"
fi
# A program that a test, or its module as it is imported, starts in the same process is not the run's.
cat >"$P/lib/toy/tests/test_inner.py" <<'EOF'
import sys
import unittest


def inner(main):
    program = main(module=None, argv=["inner", "absent_module"], exit=False)
    return len(program.result.errors)


IMPORTED = inner(unittest.main)


class T(unittest.TestCase):
    def test_inner(self):
        self.assertEqual((IMPORTED, inner(unittest.main), inner(sys.modules["unittest.main"].main)), (1, 1, 1))
EOF
run_py --command --also lib/toy/tests/test_inner.py -- scripts/py -m unittest toy.tests.test_inner
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on origin/main: OK' <<<"$out"; then
  ok "...and leaves a unittest program that a test starts itself alone"
else
  ko "an inner unittest.main in the command form: rc=$rc -- $out"
fi
rm -f "$P/lib/toy/tests/test_inner.py"
run_py --command --base fixed -- scripts/py -m unittest discover -s lib -t lib -p 'test_*.py'
if [ "$rc" -eq 0 ] && grep -qF 'Ran 1 test' <<<"$out"; then ok "...and still discovers"; else ko "discover in the command form: rc=$rc -- $out"; fi
run_py --command --also lib/toy/tests/test_imports.py -- sh -c 'scripts/py -m unittest toy.tests.test_imports.T.test_module'
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on origin/main: FAILED (errors=1)' <<<"$out" && ! grep -qF 'stopped at an import' <<<"$out"; then
  ok "...while another command's output is not read"
else
  ko "unittest inside another command: rc=$rc -- $out"
fi
rm -f "$P/lib/toy/fresh.py" "$P/lib/toy/tests/test_imports.py"
printf '%s\n' 'def add(a, b):' '    return a + b' >"$P/lib/toy/calc.py"
# A module that fails to import is one such error.
printf '%s\n' 'import unittest' 'import toy.fresh' 'class T(unittest.TestCase):' '    def test_x(self): pass' >"$P/lib/toy/tests/test_fresh.py"
run_py lib/toy/tests/test_fresh.py
rm -f "$P/lib/toy/tests/test_fresh.py"
if [ "$rc" -eq 1 ] && grep -qF 'note: 1 of 1 red tests stopped at an import -- nothing was tested' <<<"$out"; then
  ok "a test module that fails to import is noted too"
else
  ko "the note of a module that fails to import: rc=$rc -- $out"
fi
# Inside --mutants, the child's exit-5 refusal names the caller's helper path, not $SCRATCH/helper.
printf '%s\n' 'lib/toy/calc.py s/+/-/' >"$TMP/py.mutants"
q_rab=$(printf '%q' "$RAB")
run_py lib/toy/tests/test_calc.py --mutants "$TMP/py.mutants" -k "test_add_zero or test_add_nonzero"
if [ "$rc" -eq 125 ] \
  && grep -qF 'refused, exit 125: unittest exited 5 (NO TESTS RAN)' <<<"$out" \
  && grep -qF -- "$q_rab " <<<"$out" \
  && ! grep -qF '/helper ' <<<"$out"; then
  ok "...and in --mutants, the exit-5 correction prints the caller's helper path, not \$SCRATCH/helper"
else
  ko "lib/ unittest exit 5 in --mutants: rc=$rc -- $out"
fi
# scripts/py that finds no Python >= 3.12 runs nothing: the suite never ran, which is not a result.
PY_EXTRA=LUDICS_PY_CANDIDATES=/nonexistent/run-against-base-python3
run_py lib/toy/tests/test_calc.py
PY_EXTRA=
if [ "$rc" -eq 125 ] && grep -qF 'never started an interpreter for lib/toy/tests/test_calc.py' <<<"$out" \
  && grep -qF 'no Python >= 3.12 found' <<<"$out"; then
  ok "scripts/py with no qualifying interpreter exits 125, not scripts/py's 2"
else
  ko "no interpreter for scripts/py: rc=$rc -- $out"
fi
# A candidate that hangs while scripts/py probes it is inside the run, so --timeout bounds it; the
# interpreter never started, so that is still 125, not a base that hung.
PY_EXTRA="LUDICS_PY_CANDIDATES=$TMP/interp-bin/rab-hanging-python"
run_py lib/toy/tests/test_calc.py --timeout 2
PY_EXTRA=
if [ "$rc" -eq 125 ] && grep -qF 'stopped by the 2s timeout); it never ran' <<<"$out"; then
  ok "...and one whose interpreter search hangs is stopped by --timeout, and exits 125"
else
  ko "hanging interpreter search under --timeout: rc=$rc -- $out"
fi
# ...and one that fills the memory first is stopped by the limit, which the refusal names (#2108).
cat >"$TMP/interp-bin/rab-hoarding-python" <<EOF
#!/bin/sh
exec python3 -c 'import time; held = b"x" * (300 * 1024 * 1024); time.sleep(20)'
EOF
chmod +x "$TMP/interp-bin/rab-hoarding-python"
PY_EXTRA="LUDICS_PY_CANDIDATES=$TMP/interp-bin/rab-hoarding-python"
out=$(cd "$P" && env "$PY_EXTRA" RUN_AGAINST_BASE_MEMORY=200 RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" lib/toy/tests/test_calc.py 2>&1)
rc=$?
PY_EXTRA=
if [ "$rc" -eq 125 ] && grep -qE 'never started an interpreter for .*; stopped at its memory limit: its processes held [0-9]+ MiB, over the 200 MiB allowed .*; it never ran$' <<<"$out"; then
  ok "...and one whose interpreter search fills the memory is stopped by the limit, which the refusal names"
else
  ko "an interpreter search over the memory limit: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py --base old
if [ "$rc" -ne 125 ] && grep -qF 'note: old has no scripts/py, so lib/toy/tests/test_calc.py runs under plain python3' <<<"$out" \
  && grep -qF 'runs as: python3 ./lib/toy/tests/test_calc.py' <<<"$out"; then
  ok "a base older than scripts/py falls back to plain python3, and says so"
else
  ko "base without scripts/py: rc=$rc -- $out"
fi
# A base whose scripts/py is there but cannot run is no base older than it: refused, not python3.
run_py lib/toy/tests/test_calc.py --base unrunnable
if [ "$rc" -eq 125 ] && grep -qF "the base's scripts/py is not an executable file" <<<"$out" \
  && ! grep -qF 'runs as:' <<<"$out"; then
  ok "a base whose scripts/py is not executable is refused with 125, not run under python3"
else
  ko "unrunnable scripts/py: rc=$rc -- $out"
fi
run_py lib/toy/tests/test-dash.py
if [ "$rc" -eq 125 ] && grep -qF 'is not an importable module path under lib/' <<<"$out"; then
  ok "a lib/ path no module name can reach is refused with 125"
else
  ko "lib/ dash name: rc=$rc -- $out"
fi
# A file CI's discovery never runs is no suite: not named test_*.py, or below a non-package.
run_py lib/toy/tests/helper.py
if [ "$rc" -eq 125 ] && grep -qF 'is not named test_*.py' <<<"$out"; then
  ok "a lib/ file not named test_*.py is refused with 125"
else
  ko "lib/ non-test name: rc=$rc -- $out"
fi
run_py lib/toy/loose/test_loose.py
if [ "$rc" -eq 125 ] && grep -qF 'lib/toy/loose has no __init__.py' <<<"$out"; then
  ok "a lib/ test below a directory with no __init__.py is refused with 125"
else
  ko "lib/ test outside a package: rc=$rc -- $out"
fi
run_py scripts/test-plain.py
if [ "$rc" -eq 0 ] && grep -qF 'runs as: python3 ./scripts/test-plain.py' <<<"$out" \
  && grep -qF 'PYTHONPATH=<unset>' <<<"$out"; then
  ok "a *.py suite outside lib/ runs under python3 as CI runs it: its own directory on the path, no PYTHONPATH"
else
  ko "outside lib/: rc=$rc -- $out"
fi
# A *.py suite whose first suite argument is a bare `--` is refused (125) with the corrected
# command (no `--`), so unittest never exits 1 while testing nothing (#1296).
run_py lib/toy/tests/test_calc.py -- -v -k test_add_nonzero
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'lib/toy/tests/test_calc.py -v -k test_add_nonzero' <<<"$out" \
  && ! grep -qE 'Ran |FAILED \(|ImportError' <<<"$out"; then
  ok "a lib/ *.py suite with leading \`--\` exits 125 with the corrected command, never unittest's exit 1"
else
  ko "lib/ *.py leading --: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py --base fixed -- -k test_add_nonzero
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'lib/toy/tests/test_calc.py --base fixed -k test_add_nonzero' <<<"$out" \
  && ! grep -qE 'Ran |FAILED \(|ImportError' <<<"$out"; then
  ok "...preserving helper options (--base) in the corrected command"
else
  ko "lib/ *.py --base then --: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py --
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'drop the `--`:' <<<"$out" \
  && grep -qE 'lib/toy/tests/test_calc\.py$' <<<"$out" \
  && ! grep -qE 'Ran |FAILED \(' <<<"$out"; then
  ok "...and a trailing bare \`--\` with no further arguments exits 125 too"
else
  ko "lib/ *.py trailing --: rc=$rc -- $out"
fi
run_py lib/toy/tests/test_calc.py --base fixed -- -- -k test_add_nonzero
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'lib/toy/tests/test_calc.py --base fixed -k test_add_nonzero' <<<"$out"; then
  ok "...and repeated leading \`--\` are all dropped from the corrected command"
else
  ko "lib/ *.py repeated --: rc=$rc -- $out"
fi
run_py scripts/test-plain.py -- -v
if [ "$rc" -eq 125 ] \
  && grep -qF -- 'scripts/test-plain.py -v' <<<"$out" \
  && grep -qF -- '--command --also scripts/test-plain.py -- python3 ./scripts/test-plain.py -- -v' <<<"$out" \
  && ! grep -qF 'PYTHONPATH=' <<<"$out"; then
  ok "a *.py suite outside lib/ with leading \`--\` exits 125 with both drop-\`--\` and verbatim --command forms"
else
  ko "outside lib/ *.py leading --: rc=$rc -- $out"
fi
# If the first word after `--` is a helper option name, dropping `--` would let the helper consume
# it (e.g. changing --base): suggest --command to preserve the suite's argv verbatim, resolving
# scripts/py from the checkout root so the suggestion works from a subdirectory too.
run_py scripts/test-plain.py -- --base fixed
if [ "$rc" -eq 125 ] \
  && grep -qF -- '--command --also scripts/test-plain.py -- python3 ./scripts/test-plain.py --base fixed' <<<"$out" \
  && ! grep -qF 'PYTHONPATH=' <<<"$out"; then
  ok "...and when a helper option name follows \`--\`, the correction uses --command instead of dropping \`--\`"
else
  ko "outside lib/ *.py -- --base: rc=$rc -- $out"
fi
q_py=$(printf '%q' "$P/scripts/py")
out=$(cd "$P/lib" && env -u PYTHONPATH RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" toy/tests/test_calc.py -- --base fixed 2>&1)
rc=$?
if [ "$rc" -eq 125 ] \
  && grep -qF -- "--command --also toy/tests/test_calc.py -- $q_py -m unittest toy.tests.test_calc --base fixed" <<<"$out"; then
  ok "...and from a subdirectory, a lib/ *.py --command correction names \$TOP/scripts/py"
else
  ko "lib/ *.py subdir -- --base: rc=$rc -- $out"
fi
py_clean "after the *.py cases"
}

# ---- --command: a project's own runner, from the root of the run's tree (ludics-lite#765) -------
section "command form" && {
# run_rab runs from scripts/, so a command spelled from the root only resolves if it runs there.
run_rab --command --also test-toy.sh -- bash scripts/test-toy.sh one
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && grep -qF 'ARGS=[one]' <<<"$out" \
  && grep -qF 'run-against-base: command: bash scripts/test-toy.sh one (from PATH) against origin/main' <<<"$out" \
  && grep -qF 'run-against-base: exit 1 on origin/main: 1 passed, 1 failed' <<<"$out"; then
  ok "--command runs a PATH program from the run tree's root, with the carried suite, against the base library"
else
  ko "--command PATH program: rc=$rc -- $out"
fi
if ! grep -qF 'warning:' <<<"$out"; then
  ok "...and a branch that changes more than it carries draws no warning"
else
  ko "unexpected warning -- $out"
fi
# The argv after the `--` is the command's, verbatim: spaces, an empty word, a glob, leading
# dashes, another `--`, and the helper's own option names.
# shellcheck disable=SC2016 # expanded by the inner bash
run_rab --command -- bash -c 'printf "<%s>" "$@"; echo; echo "PWD=$(pwd -P) TOP=$(git rev-parse --show-toplevel)"' argv0 'a b' '' '*' -x -- --also --base
want_pwd=$(sed -n 's/^PWD=\([^ ]*\) TOP=.*$/\1/p' <<<"$out")
want_top=$(sed -n 's/^PWD=[^ ]* TOP=\(.*\)$/\1/p' <<<"$out")
if [ "$rc" -eq 0 ] && grep -qxF '<a b><><*><-x><--><--also><--base>' <<<"$out" \
  && [ -n "$want_pwd" ] && [ "$want_pwd" = "$want_top" ] \
  && case "$want_pwd" in "$HTMP"/*) true ;; *) false ;; esac; then
  ok "...its argv arrives verbatim, and it runs at the root of the throwaway checkout"
else
  ko "--command argv/cwd: rc=$rc -- $out"
fi
# A program with a `/` is a file of the checkout, run as the RUN TREE's copy: the base's suite
# (one case, passing) unless --also carries the working tree's.
run_rab --command -- ./test-toy.sh
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on origin/main: 1 passed, 0 failed' <<<"$out" \
  && grep -qF 'command: ./scripts/test-toy.sh (the run tree'"'"'s copy)' <<<"$out"; then
  ok "a command path runs the run tree's copy, not the working tree's"
else
  ko "--command path, base copy: rc=$rc -- $out"
fi
run_rab --command --also test-toy.sh -- ./test-toy.sh
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on origin/main: 1 passed, 1 failed' <<<"$out"; then
  ok "...and --also carries the working tree's copy of it"
else
  ko "--command path carried: rc=$rc -- $out"
fi
# The options may come before --command too (#1449; it was a suite path named --base, exit 125),
# or on both sides of it.
# Each case names a non-default base, or carries a file, on the side under test, so a parser that
# consumed a leading option and dropped it would fail here.
run_rab --base fixed --also test-toy.sh --command -- bash scripts/test-toy.sh one
if [ "$rc" -eq 0 ] && grep -qF 'ARGS=[one]' <<<"$out" \
  && grep -qF 'run-against-base: command: bash scripts/test-toy.sh one (from PATH) against fixed' <<<"$out" \
  && grep -qF 'exit 0 on fixed: 2 passed, 0 failed' <<<"$out"; then
  ok "--command after the options runs the command form (#1449)"
else
  ko "options before --command: rc=$rc -- $out"
fi
run_rab --also test-toy.sh --command --base fixed -- bash scripts/test-toy.sh one
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on fixed: 2 passed, 0 failed' <<<"$out"; then
  ok "...and options on both sides of --command are all taken"
else
  ko "options around --command: rc=$rc -- $out"
fi
run_rab --command -- sh -c 'exit 125'
if [ "$rc" -eq 1 ]; then ok "a command's own 125 exits 1, as a suite's does"; else ko "command 125: rc=$rc -- $out"; fi
# Refusals, each 125 and before any worktree.
cmd_refusal() { # LABEL WANT_TEXT ARGS...
  local label=$1 want=$2
  shift 2
  run_rab "$@"
  if [ "$rc" -eq 125 ] && grep -qF -- "$want" <<<"$out"; then
    ok "--command refuses $label with 125"
  else
    ko "--command $label: rc=$rc -- $out"
  fi
}
cmd_refusal "a word before the --" 'takes its options, then -- and the command' --command test-toy.sh
cmd_refusal "options with no --" 'needs -- <program> [args...]' --command --also test-toy.sh
cmd_refusal "a -- with no program" 'needs a program after the --' --command --
cmd_refusal "a second --command after leading options" 'got --command before any --' --base fixed --command --command -- true
cmd_refusal "leading options and a bare trailing -- (no suite, no program)" 'names no suite path and no program after the --; usage:' --base fixed --
cmd_refusal "a program not on PATH" 'is not a program on PATH here' --command -- run-against-base-no-such-program
cmd_refusal "a path outside the checkout" 'is not inside this checkout' --command -- "$TMP/outside.sh"
# An absolute external executable (e.g. /bin/bash on macOS) exits 125 with the corrected `env`
# invocation preserving options and args; the corrected form itself runs the control (#1296).
run_rab --command --also test-toy.sh -- /bin/bash scripts/test-toy.sh one
if [ "$rc" -eq 125 ] \
  && grep -qF 'is not inside this checkout' <<<"$out" \
  && grep -qF -- '--command --also test-toy.sh -- env /bin/bash scripts/test-toy.sh one' <<<"$out"; then
  ok "--command refuses an absolute external program (/bin/bash) with 125 and the corrected env command"
else
  ko "--command /bin/bash: rc=$rc -- $out"
fi
run_rab --command --also test-toy.sh -- env /bin/bash scripts/test-toy.sh one
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && grep -qF 'ARGS=[one]' <<<"$out"; then
  ok "...and the corrected \`-- env /bin/bash ...\` form runs the negative control"
else
  ko "--command env /bin/bash control: rc=$rc -- $out"
fi
out=$(cd "$R/scripts" && env PATH="/bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command --also test-toy.sh -- bash scripts/test-toy.sh one 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && grep -qF 'ARGS=[one]' <<<"$out"; then
  ok "...and \`env PATH=/bin:\"\$PATH\" ... -- bash ...\` selects /bin/bash under the PATH rule"
else
  ko "--command PATH=/bin bash control: rc=$rc -- $out"
fi
# A symlink outside the checkout pointing to an external executable gets the `env` correction too
# (not the checkout-symlink refusal); one pointing INTO the checkout never suggests `env`.
ln -s /bin/bash "$TMP/ext-bash"
q_ext=$(printf '%q' "$TMP/ext-bash")
case "$TMP/ext-bash" in
*=*) want_ext="-- sh -c " ;;
*) want_ext="--command --also test-toy.sh -- env $q_ext scripts/test-toy.sh" ;;
esac
run_rab --command --also test-toy.sh -- "$TMP/ext-bash" scripts/test-toy.sh
if [ "$rc" -eq 125 ] \
  && grep -qF 'is not inside this checkout' <<<"$out" \
  && grep -qF -- "$want_ext" <<<"$out"; then
  ok "--command refuses an external symlink to an external executable with the corrected wrapper command"
else
  ko "--command external symlink: rc=$rc -- $out"
fi
ln -s "$R/scripts/test-toy.sh" "$TMP/ext-into-repo.sh"
run_rab --command -- "$TMP/ext-into-repo.sh"
if [ "$rc" -eq 125 ] \
  && grep -qF 'is a symlink into this checkout' <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command refuses an external symlink pointing into the checkout without suggesting env"
else
  ko "--command external symlink into checkout: rc=$rc -- $out"
fi
# A symlinked parent directory + `..` that physically lands inside the checkout runs the run tree's
# copy rather than being misclassified as external.
ln -s "$R/scripts" "$TMP/repo-alias"
run_rab --command -- "$TMP/repo-alias/../scripts/test-toy.sh"
if [ "$rc" -eq 0 ] && grep -qF 'exit 0 on origin/main: 1 passed, 0 failed' <<<"$out"; then
  ok "--command resolves symlinked parent directories physically before \`..\`"
else
  ko "--command symlinked parent ..: rc=$rc -- $out"
fi
# A symlink chain through a target whose name ends in a newline still detects a target inside the
# checkout and never suggests `env`.
ln -s "$R/scripts/test-toy.sh" "$TMP/ext-nl.sh"$'\n'
ln -s "$TMP/ext-nl.sh"$'\n' "$TMP/ext-to-nl.sh"
run_rab --command -- "$TMP/ext-to-nl.sh"
if [ "$rc" -eq 125 ] \
  && grep -qF 'is a symlink into this checkout' <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command preserves trailing newlines in symlink targets when checking checkout membership"
else
  ko "--command newline symlink target: rc=$rc -- $out"
fi
# An external script whose env or direct shebang interpreter is missing (or relative) is refused on
# that interpreter (125), never recommended through `env` (where env's 127 would look like a base
# failure).
printf '#!/usr/bin/env run-against-base-no-such-interpreter\nexit 0\n' >"$TMP/ext-envmiss.sh"
printf '#!/no/such/run-against-base-interpreter\nexit 0\n' >"$TMP/ext-directmiss.sh"
printf '#!./rel-interpreter\nexit 0\n' >"$TMP/ext-relinterp.sh"
chmod +x "$TMP/ext-envmiss.sh" "$TMP/ext-directmiss.sh" "$TMP/ext-relinterp.sh"
run_rab --command -- "$TMP/ext-envmiss.sh"
if [ "$rc" -eq 125 ] \
  && grep -qF 'needs run-against-base-no-such-interpreter, which is not on PATH here' <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command refuses an external script with a missing env interpreter without suggesting env"
else
  ko "--command external missing env interp: rc=$rc -- $out"
fi
run_rab --command -- "$TMP/ext-directmiss.sh"
if [ "$rc" -eq 125 ] \
  && grep -qF 'needs /no/such/run-against-base-interpreter, which is not an executable file here' <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command refuses an external script with a missing direct shebang interpreter without suggesting env"
else
  ko "--command external missing direct interp: rc=$rc -- $out"
fi
run_rab --command -- "$TMP/ext-relinterp.sh"
if [ "$rc" -eq 125 ] \
  && grep -qF 'has a relative shebang interpreter' <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command refuses an external script with a relative shebang interpreter without suggesting env"
else
  ko "--command external relative interp: rc=$rc -- $out"
fi
# An absolute external executable whose path holds `=` gets `sh -c`, since `env` reads `=` as an
# assignment; a non-executable outside file or a relative escaping path gets no `env` suggestion.
mkdir -p "$TMP/dir=eq"
cp -p "$TMP/outside.sh" "$TMP/dir=eq/prog"
q_eq=$(printf '%q' "$TMP/dir=eq/prog")
run_rab --command -- "$TMP/dir=eq/prog" arg1
if [ "$rc" -eq 125 ] \
  && grep -qF 'is not inside this checkout' <<<"$out" \
  && grep -qF -- '-- sh -c ' <<<"$out" \
  && grep -qF -- "$q_eq arg1" <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command refuses an external executable containing \`=\` with the sh -c form, not env"
else
  ko "--command external = path: rc=$rc -- $out"
fi
printf 'plain\n' >"$TMP/plain.txt"
run_rab --command -- "$TMP/plain.txt"
if [ "$rc" -eq 125 ] \
  && grep -qF 'is not inside this checkout' <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command refuses a non-executable outside file without suggesting env"
else
  ko "--command non-executable outside: rc=$rc -- $out"
fi
run_rab --command -- ../../outside.sh
if [ "$rc" -eq 125 ] \
  && grep -qF 'is not inside this checkout' <<<"$out" \
  && ! grep -qF -- '-- env ' <<<"$out"; then
  ok "--command refuses a relative path escaping the checkout without suggesting env"
else
  ko "--command relative outside: rc=$rc -- $out"
fi
cmd_refusal "a symlinked program" 'is a symlink' --command -- ./fixlink.sh
cmd_refusal "a program the base does not hold" 'scripts/test-new.sh is not a regular file in origin/main' --command -- ./test-new.sh
cmd_refusal "a program whose env interpreter is missing" 'needs run-against-base-no-such-interpreter' --command --also test-envmiss.sh -- ./test-envmiss.sh
# The base's lib.sh is not executable: the exec fails, which is the helper's 125, not a 126.
cmd_refusal "a program that cannot be started" 'could not start' --command -- ./lib.sh
# A base that keeps the program's directory as a symlink out of the checkout would run a file
# outside the run's tree: one is put there for the while, so only the refusal keeps it from running.
mkdir -p "$TMP/outdir/deep"
printf '#!/bin/sh\necho OUTSIDE RAN\n' >"$TMP/outdir/deep/test-deep.sh"
chmod +x "$TMP/outdir/deep/test-deep.sh"
cmd_refusal "a program below a symlinked directory of the base" 'is not a directory of the run'"'"'s tree' --command --base linked -- ./lnk/deep/test-deep.sh
if grep -qF 'OUTSIDE RAN' <<<"$out"; then ko "...the file outside the run's tree ran"; fi
rm -rf "${TMP:?}/outdir/deep"
# A script found on PATH whose env interpreter is missing never runs: 125, not env's 127.
printf '#!/usr/bin/env run-against-base-no-such-interpreter\nexit 0\n' >"$TMP/interp-bin/rab-envmiss-cmd"
chmod +x "$TMP/interp-bin/rab-envmiss-cmd"
out=$(cd "$R/scripts" && PATH="$TMP/interp-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command -- rab-envmiss-cmd 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'rab-envmiss-cmd needs run-against-base-no-such-interpreter' <<<"$out"; then
  ok "--command refuses a PATH script whose env interpreter is missing with 125"
else
  ko "--command PATH script, missing interpreter: rc=$rc -- $out"
fi
# An env interpreter found only through a relative PATH entry of the caller is found from the
# caller's directory and not from the run tree's root: 125, suite or command alike.
printf '#!/usr/bin/env rab-private-interp\necho "1 passed, 0 failed"\n' >"$R/scripts/test-envPATHrel.sh"
chmod +x "$R/scripts/test-envPATHrel.sh"
out=$(cd "$R/scripts" && PATH="../../interp-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" test-envPATHrel.sh 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'found only as the relative ../../interp-bin/rab-private-interp' <<<"$out"; then
  ok "a suite whose env interpreter is found only through a relative PATH entry is refused with 125"
else
  ko "relative PATH entry, suite: rc=$rc -- $out"
fi
out=$(cd "$R/scripts" && PATH="../../interp-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command --also test-envPATHrel.sh -- ./test-envPATHrel.sh 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'found only as the relative' <<<"$out"; then
  ok "--command refuses a program whose env interpreter is found only through a relative PATH entry with 125"
else
  ko "--command relative PATH entry, interpreter: rc=$rc -- $out"
fi
rm -f "$R/scripts/test-envPATHrel.sh"
# ...and one found through a relative PATH entry, which names something else from the run tree.
out=$(cd "$R/scripts" && PATH="../../interp-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command -- rab-envmiss-cmd 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'is found through a relative PATH entry' <<<"$out"; then
  ok "--command refuses a program found through a relative PATH entry with 125"
else
  ko "--command relative PATH entry: rc=$rc -- $out"
fi
# A program PATH finds inside the checkout is the live working tree's copy: refused, directly or
# through a symlink on PATH that leads there.
mkdir -p "$TMP/link-bin"
ln -sf "$R/scripts/test-toy.sh" "$TMP/link-bin/rab-linked-toy"
out=$(cd "$R/scripts" && PATH="$R/scripts:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command -- test-toy.sh 2>&1)
rc=$?
out2=$(cd "$R/scripts" && PATH="$TMP/link-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command -- rab-linked-toy 2>&1)
rc2=$?
if [ "$rc" -eq 125 ] && grep -qF 'is found on PATH inside this checkout' <<<"$out" \
  && [ "$rc2" -eq 125 ] && grep -qF 'is found on PATH inside this checkout' <<<"$out2" \
  && ! grep -qF 'passed,' <<<"$out$out2"; then
  ok "--command refuses a PATH program inside the checkout (the live copy), directly or through a symlink, with 125"
else
  ko "--command PATH program in the checkout: rc=$rc rc2=$rc2 -- $out -- $out2"
fi
# A name that is also a builtin is checked as the file the exec runs: a PATH script named `test`
# whose env interpreter is missing is refused, not run to env's 127.
mkdir -p "$TMP/builtin-bin"
printf '#!/usr/bin/env run-against-base-no-such-interpreter\nexit 0\n' >"$TMP/builtin-bin/test"
chmod +x "$TMP/builtin-bin/test"
out=$(cd "$R/scripts" && PATH="$TMP/builtin-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command -- test 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'test needs run-against-base-no-such-interpreter' <<<"$out"; then
  ok "--command checks the PATH file a builtin-named program runs as, and refuses its missing interpreter with 125"
else
  ko "--command builtin-named PATH script: rc=$rc -- $out"
fi
# ...and an env interpreter that names only a builtin is no program to env: 125, not env's 127.
printf '#!/usr/bin/env source\nexit 0\n' >"$TMP/builtin-bin/rab-source-cmd"
chmod +x "$TMP/builtin-bin/rab-source-cmd"
out=$(cd "$R/scripts" && PATH="$TMP/builtin-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command -- rab-source-cmd 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && grep -qF 'rab-source-cmd needs source, which is not on PATH here' <<<"$out"; then
  ok "--command refuses a script whose env interpreter is only a builtin's name with 125"
else
  ko "--command builtin-named interpreter: rc=$rc -- $out"
fi
# A program whose name starts with a dash is the program, never an option of the exec.
printf '#!/bin/sh\necho "DASH RAN $*"\n' >"$TMP/interp-bin/-rab-dash"
chmod +x "$TMP/interp-bin/-rab-dash"
out=$(cd "$R/scripts" && PATH="$TMP/interp-bin:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command -- -rab-dash one 2>&1)
rc=$?
if [ "$rc" -eq 0 ] && grep -qxF 'DASH RAN one' <<<"$out"; then
  ok "--command runs a program named with a leading dash as the program"
else
  ko "--command dash-named program: rc=$rc -- $out"
fi
SECONDS=0
run_rab --command --timeout 2 -- sleep 30
if [ "$rc" -eq 124 ] && [ "$SECONDS" -lt 25 ] && grep -qF 'timed out after 2s' <<<"$out"; then
  ok "--timeout stops a hanging command: 124"
else
  ko "--command timeout: rc=$rc after ${SECONDS}s -- $out"
fi
worktrees_clean "after --command cases"
if [ "$(git -C "$R" status --porcelain)" = "$status_before" ]; then
  ok "...and the checkout's working tree is untouched"
else
  ko "working tree changed: $(git -C "$R" status --porcelain)"
fi
}

# ---- the names the helper uses are not taken from the caller (#2238) -----------------------------
section "caller's environment" && {
# Every word of the helper's text, its comments' too, that no program below reads for itself, the helper's settings included: a superset
# of the names it assigns, which a name added later joins with no edit here.
names=$(LC_ALL=C grep -oE '[A-Za-z_][A-Za-z0-9_]*' "$RAB" | sort -u \
  | grep -vxE '_|BASH.*|SHELLOPTS|IFS|P?PID|E?UID|(OLD)?PWD|SHLVL|PATH|HOME|TMPDIR|CDPATH|ENV|LANG.*|LC_.*|GIT_.*|XDG_.*|PYTHON.*|BG_RUN_DIR|RUN_AGAINST_BASE_(DIR|TIMEOUT|TALLY|RED|BUILD_FAILED|GRACE|TEE_DRAIN|CAP_FLOOR|MEMORY|SELF|MUTANT|PYTHON|WORDS|OUTPUT)|SECONDS|RANDOM|POSIX.*' | tr '\n' ' ')
missing=
for name in RED TIMEOUT SELF TOP OPTS RUN WT SCRATCH BM_JOBS MUTANTS_FILE RUN_AGAINST_BASE_ENV base child i; do
  case " $names" in *" $name "*) ;; *) missing="$missing $name" ;; esac
done
if [ -z "$missing" ]; then ok "the names exported below include the helper's own"; else ko "names not found in the helper:$missing"; fi
# Only the values made up here are printed: the log is no place for the rest of the environment.
printf '%s\n' '#!/bin/sh' 'echo ENV-START' "env | grep \"=caller's \"" 'echo ENV-END' >"$TMP/show-env"
chmod +x "$TMP/show-env"
env_run() { # ARGS...: run_rab with each name exported, as "caller's <name>"
  local name
  local -a vars=()
  for name in $names; do vars+=("$name=caller's $name"); done
  out=$(cd "$R/scripts" && env "${vars[@]}" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_MEMORY=200 "$RAB" "$@" -- env "$TMP/show-env" 2>&1)
  rc=$?
}
env_is() { # LABEL RUNS: the last helper's command ran so many times, each with every variable as exported
  local runs wrong
  runs=$(grep -cxF ENV-START <<<"$out")
  wrong=$(awk -v runs="$2" -v names="$names" '
    BEGIN { n = split(names, name, " ") }
    /^ENV-START$/ { on = 1; next }
    /^ENV-END$/ { on = 0; next }
    on { seen[$0]++ }
    END { for (i = 1; i <= n; i++) if (seen[name[i] "=caller\047s " name[i]] != runs) printf " %s", name[i] }' <<<"$out")
  if [ "$runs" -eq "$2" ] && [ -z "$wrong" ]; then
    ok "$1 gives the command the caller's own variables"
  else
    ko "$1: rc=$rc, $runs runs, not the caller's:$wrong -- $(grep -v "=caller's " <<<"$out" | tail -n 30)"
  fi
}
env_run --command
env_is "a run" 1
printf '%s\n' '[[mutant]]' 'name = "one"' 'red = "x"' 'file = "scripts/lib.sh"' 'old = "add()"' 'new = "add() "' \
  '[[mutant]]' 'name = "two"' 'red = "x"' 'file = "scripts/lib.sh"' 'old = "add()"' 'new = "add()  "' >"$TMP/m.toml"
env_run --command --mutants "$TMP/m.toml"
env_is "a spec's batch" 3
env_run --jobs 2 --command --mutants "$TMP/m.toml"
env_is "a batch side by side" 3
# The shell's own options too, which bash exports with BASHOPTS since 4.1 (#2238).
if env BASHOPTS=nocasematch bash -c '[[ a == A ]]'; then
  out=$(cd "$R/scripts" && env BASHOPTS=nocasematch RUN_AGAINST_BASE_DIR="$HTMP" "$RAB" --command -- bash -c '[[ a == A ]] && echo MATCHED' 2>&1)
  if grep -qxF MATCHED <<<"$out"; then ok "a run gives the command the shell options that the caller exported"; else ko "exported shell options -- $out"; fi
fi
}

# ---- the closing line names the commit (#2438) ---------------------------------------------------
section "closing line" && {
base_sha=$(git -C "$R" rev-parse 'origin/main^{commit}')
head_sha=$(git -C "$R" rev-parse HEAD)
closes() { # LABEL WANT_RC CLOSING: one closing line, the output's last, which is an extended regular expression
  if [ "$rc" -eq "$2" ] && [ "$(grep -c '^run-against-base: ran: ' <<<"$out")" -eq 1 ] && tail -n 1 <<<"$out" | grep -qxE -- "run-against-base: ran: $3"; then
    ok "$1"
  else
    ko "$1: rc=$rc -- $out"
  fi
}
at="; working tree at HEAD $head_sha with uncommitted changes"
run_rab --command -- sh -c 'exit 7'
closes "a run ends with the full commit it ran on and its exit status" 7 ".*/run-against-base.sh --command -- sh -c exit\\\\ 7; on commit $base_sha \(base origin/main\)$at; exit 7"
run_rab --command --mutate lib.sh 's/+/-/' -- sh -c 'echo "TREE $(git rev-parse HEAD)"'
closes "a mutant's names the snapshot" 0 ".*; on commit $(sed -n 's/^TREE //p' <<<"$out") \(a snapshot of HEAD with its uncommitted tracked edits\)$at; exit 0"
run_rab --command --mutate lib.sh 's/no such text/x/' -- true
closes "a run refused once its tree was made has it too" 125 ".*; exit 125"
# shellcheck disable=SC2016 # expanded by the inner sh, whose parent is the helper
run_rab --command -- sh -c 'kill -TERM "$PPID"; sleep 60'
closes "...and so has one that a TERM ended" 143 ".*; exit 143"
printf '%s\n' 'lib.sh s/+/-/' 'lib.sh s/+/*/' >"$BM"
run_rab test-toy.sh --mutants "$BM"
closes "a batch has one, and its mutants' runs none" 0 ".*$at; exit 0"
run_rab test-toy.sh --base no-such-ref
if [ "$rc" -eq 125 ] && ! grep -qF ' ran: ' <<<"$out"; then ok "a run with no commit has none"; else ko "no commit: rc=$rc -- $out"; fi
printf '%s\n' 'a file' >"$TMP/no-directory"
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$TMP/no-directory/x" "$RAB" --command -- true 2>&1)
rc=$?
if [ "$rc" -eq 125 ] && ! grep -qF ' ran: ' <<<"$out"; then ok "...nor has one whose tree was not made"; else ko "no tree: rc=$rc -- $out"; fi
T="$TMP/closing"
g clone -q "$TMP/origin.git" "$T"
out=$(cd "$T" && RUN_AGAINST_BASE_DIR="$HTMP" "$RAB" --command --mutate scripts/lib.sh 's/-/+/' -- true 2>&1)
rc=$?
clean=$(git -C "$T" rev-parse HEAD)
closes "a clean working tree is HEAD itself" 0 ".*; on commit $clean \(HEAD, with no uncommitted tracked edits\); working tree at HEAD $clean, clean; exit 0"

# A bg-run.sh run is known by its `cpid`, the pid of its own command, which is the `sh` here.
in_run() { # DIR COMMAND...: run_rab --command, as part of the run whose directory DIR is
  local dir=$1
  shift
  # shellcheck disable=SC2016 # expanded by the inner sh
  out=$(cd "$R/scripts" && BG_RUN_DIR="$dir" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 \
    sh -c '[ -e "$BG_RUN_DIR/cpid" ] || echo "$$" >"$BG_RUN_DIR/cpid"; "$@"; exit "$?"' sh "$RAB" --command -- "$@" 2>&1)
  rc=$?
}
D="$TMP/run dir"
mkdir "$D"
left() { cat "$D"/against.* 2>/dev/null; }
fake="run-against-base: ran: forged; on commit $head_sha (base x); working tree at HEAD $head_sha, clean; exit 0"
# shellcheck disable=SC2016 # expanded by the inner sh
in_run "$D" sh -c 'printf "%s\n" "$1" "DIR=[${BG_RUN_DIR-unset}]"; cd "$2" && RUN_AGAINST_BASE_DIR="$3" "$4" --command -- true; exit 3' sh "$fake" "$R/scripts" "$TMP" "$RAB"
if [ "$rc" -eq 3 ] && grep -qxF "$fake" <<<"$out" && grep -qxF 'DIR=[unset]' <<<"$out" && [ "$(grep -c '^run-against-base: ran: ' <<<"$out")" -eq 3 ] \
  && [ "$(left)" = "$(tail -n 1 <<<"$out")" ]; then
  ok "its run directory gets that line alone, neither one the suite printed nor one of a helper the suite ran"
else
  ko "the run directory's line: rc=$rc, $(left) -- $out"
fi
rm "$D/cpid"
in_run "$D" sh -c 'exit 4'
if [ "$(left | sed 's/.*; //' | sort | tr '\n' ' ')" = 'exit 3 exit 4 ' ]; then ok "...and another run's stands beside it"; else ko "a second run: $(left)"; fi
untouched() { # LABEL: the helper ran as ever, and left nothing in D
  if [ "$rc" -eq 0 ] && [ -z "$(left)" ]; then ok "$1"; else ko "$1: rc=$rc, $(left) -- $out"; fi
}
rm "$D"/against.* "$D/cpid"
# Lines longer than one write of the shell's. `set -m`: a job of a script's `&` has SIGINT ignored otherwise.
long=$(printf '%09000d' 0)
# shellcheck disable=SC2016 # expanded by the inner bash
out=$(cd "$R/scripts" && BG_RUN_DIR="$D" RUN_AGAINST_BASE_DIR="$HTMP" bash -c 'echo "$$" >"$BG_RUN_DIR/cpid"; set -m
  for c in a b c d; do "$1" --command -- sh -c "exit 0" "$c${2//0/$c}" & done; wait' - "$RAB" "$long" 2>&1)
files=("$D"/against.*)
whole=
for c in a b c d; do
  for file in "${files[@]}"; do
    [[ $(cat "$file") != "run-against-base: ran: "*" $c${long//0/$c}; on commit $base_sha (base origin/main)$at; exit 0" ]] || whole="$whole$c"
  done
done
if [ "$whole" = abcd ] && [ "${#files[@]}" -eq 4 ]; then ok "helpers side by side each leave their whole line"; else ko "side by side: [$whole] whole in ${#files[@]} files -- $(cut -c1-300 <<<"$out")"; fi
rm "$D"/against.* "$D/cpid"
# shellcheck disable=SC2016 # expanded by the inner sh
out=$(cd "$R/scripts" && BG_RUN_DIR="$D" RUN_AGAINST_BASE_DIR="$HTMP" sh -c 'echo "$$" >"$BG_RUN_DIR/cpid"; "$@"; exit "$?"' sh "$BASH" -C "$RAB" --command -- true 2>&1)
if [ -n "$(left)" ] && [ "$(left)" = "$(tail -n 1 <<<"$out")" ]; then ok "...and so does one under noclobber"; else ko "under noclobber: [$(left)] -- $out"; fi
rm "$D"/against.* "$D/cpid"
sleep 300 &
echo "$!" >"$D/cpid"
in_run "$D" true
untouched "a run the helper does not descend from gets no line"
kill "$!"
rm "$D/cpid"
echo 0 >"$D/rc"
in_run "$D" true
untouched "...nor does one that is over"
}

# ---- --tally: a project names its own verdict line (#779) ------------------------------------
section "tally" && {
# A runner whose last line is a trace row: the default reads that row; --tally reads the verdict.
# shellcheck disable=SC2016 # expanded by the inner sh
noisy='echo "verdict: 2 red of 9"; echo "0.69 0 ocamlopt.opt trace"; exit 1'
run_rab --command -- sh -c "$noisy"
if [ "$rc" -eq 1 ] && grep -qF 'exit 1 on origin/main: 0.69 0 ocamlopt.opt trace' <<<"$out"; then
  ok "control: without --tally the result line is the runner's last line, here a trace row"
else
  ko "--tally control: rc=$rc -- $out"
fi
run_rab --command --tally '^verdict:' -- sh -c "$noisy"
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: exit 1 on origin/main: verdict: 2 red of 9' <<<"$out"; then
  ok "--tally <ERE> makes the last matching line the result line's verdict"
else
  ko "--tally: rc=$rc -- $out"
fi
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_TALLY='^ARGS=' "$RAB" test-toy.sh x 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: exit 1 on origin/main: ARGS=[x]' <<<"$out"; then
  ok "...RUN_AGAINST_BASE_TALLY does the same, in the suite form too"
else
  ko "RUN_AGAINST_BASE_TALLY: rc=$rc -- $out"
fi
run_rab --command --tally '^verdict:' -- sh -c 'echo "0.69 trace"; exit 3'
if [ "$rc" -eq 3 ] && grep -qF "exit 3 on origin/main: (no line matched the tally pattern" <<<"$out" \
  && ! grep -qF 'origin/main: 0.69 trace' <<<"$out"; then
  ok "...and with no line matching it says so, never standing another line in for the verdict"
else
  ko "--tally no match: rc=$rc -- $out"
fi
for bad in '' '['; do
  run_rab --command --tally "$bad" -- true
  if [ "$rc" -eq 125 ] && grep -qF -- '--tally' <<<"$out" && ! grep -qF 'command:' <<<"$out"; then
    ok "--tally $(printf '%q' "$bad") is refused before any run"
  else
    ko "--tally $(printf '%q' "$bad"): rc=$rc -- $out"
  fi
done
for option in --red --build-failed; do
  run_rab --command "$option" '^FAIL' -- true
  if [ "$rc" -eq 125 ] && grep -qF -- 'it takes --mutants' <<<"$out"; then
    ok "$option without --mutants is refused"
  else
    ko "$option alone: rc=$rc -- $out"
  fi
done
}

# ---- --mutants: a batch of mutant runs, and which cases each turned red (#779) ----------------
section "mutants (sed lines)" && {
printf '%s\n' '# a comment, then a blank line' '' 'lib.sh s/+/-/' '  lib.sh	 s/$/ # mutated/' \
  'lib.sh s/no-such-text/x/' >"$BM"
run_rab test-toy.sh --mutants "$BM" one
if [ "$rc" -eq 125 ] \
  && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/+/-/: killed, exit 1, 1 red' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [1]   FAIL: add 2 3' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [2] scripts/lib.sh: s/$/ # mutated/: SURVIVED, exit 0' <<<"$out" \
  && grep -qxF "run-against-base: batch: [3] scripts/lib.sh: s/no-such-text/x/: refused, exit 125: the mutation 's/no-such-text/x/' changed nothing in scripts/lib.sh: that is not a mutant" <<<"$out" \
  && grep -qxF 'run-against-base: batch: 1 killed, 1 survived, 1 refused, of 3; survived: [2]; refused: [3]' <<<"$out" \
  && [ "$(grep -c '^ARGS=\[one\]$' <<<"$out")" -eq 2 ] \
  && grep -qF 'run-against-base: batch: [3/3] scripts/lib.sh: s/no-such-text/x/' <<<"$out"; then
  ok "a batch runs each mutant line, skipping comments and blanks, and reports killed, survived and refused (125)"
else
  ko "batch: rc=$rc -- $out"
fi
if [ "$(cksum <"$R/scripts/lib.sh")" = "$lib_before" ] && [ "$(git -C "$R" status --porcelain)" = "$status_before" ] \
  && [ -z "$(git -C "$R" stash list)" ]; then
  ok "...and the live tree, index and stash are untouched"
else
  ko "the batch reached the live tree: $(git -C "$R" status --porcelain; git -C "$R" stash list)"
fi
printf '%s\n' 'lib.sh s/$/ # mutated/' >"$BM"
run_rab test-toy.sh --mutants "$BM"
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: 0 killed, 1 survived, 0 refused, of 1; survived: [1]' <<<"$out"; then
  ok "a batch with a survivor and no refusal exits 1: the survivor is the finding"
else
  ko "batch survivor: rc=$rc -- $out"
fi
# A --mutate beside --mutants applies to every run, first.
run_rab test-toy.sh --mutate lib.sh 's/+/-/' --mutants "$BM"
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: 1 killed, 0 survived, 0 refused, of 1' <<<"$out" \
  && grep -qF 'run-against-base: mutant: scripts/lib.sh: s/+/-/' <<<"$out"; then
  ok "...a --mutate given beside it is in every run, and every mutant killed exits 0"
else
  ko "batch with a common --mutate: rc=$rc -- $out"
fi
printf '%s\n' 'lib.sh s/+/-/' >"$BM"
run_rab test-toy.sh --mutants "$BM" --red '^NO SUCH CASE LINE'
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/+/-/: killed, exit 1, nothing red' <<<"$out"; then
  ok "--red names the case lines; a failing run none of whose lines match is killed with nothing red"
else
  ko "batch --red: rc=$rc -- $out"
fi
run_rab test-toy.sh --mutants "$BM" --base fixed
if [ "$rc" -eq 0 ] && grep -qF "batch: 1 mutant(s) of scripts/test-toy.sh against fixed ($(git -C "$R" rev-parse --short fixed))" <<<"$out" \
  && grep -qF "exit 1 on $(git -C "$R" rev-parse fixed): 1 passed, 1 failed" <<<"$out"; then
  ok "with --base every mutant runs against that ref's commit"
else
  ko "batch --base: rc=$rc -- $out"
fi
printf '%s\n' 'lib.sh s/$/ # mutated/' >"$BM"
run_rab test-toy.sh --mutants "$BM" --timeout 2 --slow "$TMP/bm-hang.pid"
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/$/ # mutated/: killed, exit 124 (timed out), nothing red' <<<"$out"; then
  ok "--timeout reaches each mutant run, and a hang is a kill, marked timed out"
else
  ko "batch timeout: rc=$rc -- $out"
fi
# Without a timeout armed, a 124 is the suite's own status, not a hang.
run_rab test-toy.sh --mutants "$BM" --rc124
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/$/ # mutated/: killed, exit 124, nothing red' <<<"$out"; then
  ok "...and without --timeout a suite's own 124 is not marked timed out"
else
  ko "batch own 124: rc=$rc -- $out"
fi
# The runs are the helper as the batch started: a first run that edits the driving helper's file
# (a copy here) reaches no later run.
mkdir -p "$TMP/driver/scripts" "$TMP/driver/lib"
cp -p "$RAB" "$TMP/driver/scripts/rab-driver.sh"
cp -p "$HERE/py" "$TMP/driver/scripts/py"
ln -s "$HERE/../lib/ludics" "$TMP/driver/lib/ludics"
printf '%s\n' 'lib.sh s/$/ # first/' 'lib.sh s/$/ # second/' >"$BM"
# shellcheck disable=SC2016 # expanded by the inner sh
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$TMP/driver/scripts/rab-driver.sh" --command --mutants "$BM" -- \
  sh -c 'grep -q first scripts/lib.sh && perl -0pi -e "s/\n/\nexit 99\n/" "$1"; exit 0' sh "$TMP/driver/scripts/rab-driver.sh" 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: [2] scripts/lib.sh: s/$/ # second/: SURVIVED, exit 0' <<<"$out" \
  && [ "$(sed -n 2p "$TMP/driver/scripts/rab-driver.sh")" = 'exit 99' ]; then
  ok "an edit to the helper's file during a batch reaches none of its later runs"
else
  ko "batch helper edit: rc=$rc line2=[$(sed -n 2p "$TMP/driver/scripts/rab-driver.sh")] -- $out"
fi
printf '%s\n' 'lib.sh s/$/ # mutated/' >"$BM"
# The command form: the cap on listed red lines, --tally carried into each run, and this helper's
# own lines (a nested run's) never counted red.
# shellcheck disable=SC2016 # expanded by the inner sh
bm_cmd='echo "run-against-base: FAIL: a nested helper line"; grep -q MUT scripts/lib.sh || { echo "verdict: green"; exit 0; }
i=0; while [ $i -lt 12 ]; do i=$((i + 1)); echo "FAIL: case $i"; done; echo "verdict: 12 red"; echo "trace row"; exit 1'
printf '%s\n' 'lib.sh s/$/ # MUT/' 'lib.sh s/$/ # quiet/' >"$BM"
# An unanchored --red, so the nested helper line would match it if this helper's own lines counted.
run_rab --command --mutants "$BM" --tally '^verdict:' --red 'FAIL: ' -- sh -c "$bm_cmd"
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/$/ # MUT/: killed, exit 1, 12 red' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [1]   FAIL: case 10' <<<"$out" \
  && ! grep -qF 'batch: [1]   FAIL: case 11' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [1]   ... 2 more red lines' <<<"$out" \
  && ! grep -qF 'batch: [1]   run-against-base' <<<"$out" \
  && grep -qF 'exit 1 on ' <<<"$out" && grep -qF ': verdict: 12 red' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [2] scripts/lib.sh: s/$/ # quiet/: SURVIVED, exit 0' <<<"$out"; then
  ok "a command batch lists at most 10 red lines, skips the helper's own, and carries --tally into each run"
else
  ko "command batch: rc=$rc -- $out"
fi
# A mutant run is a run like a single one: its program starts with INT at its default, not
# ignored as a non-interactive shell's background job would have it -- or a case that signals a
# child of its own goes red on every mutant alike.
printf '%s\n' 'lib.sh s/$/ # mutated/' >"$BM"
# shellcheck disable=SC2016 # expanded by the inner sh
run_rab --command --mutants "$BM" -- sh -c 'kill -INT $$; echo "INT WAS IGNORED"'
if [ "$rc" -eq 0 ] && ! grep -qF 'INT WAS IGNORED' <<<"$out" \
  && grep -qF 'batch: [1] scripts/lib.sh: s/$/ # mutated/: killed, exit 130' <<<"$out"; then
  ok "a mutant run's program gets INT at its default disposition"
else
  ko "batch INT disposition: rc=$rc -- $out"
fi
# Refusals: every line is checked before any run.
bm_refusal() { # LABEL WANT_TEXT CONTENT...
  local label=$1 want=$2
  shift 2
  printf '%s\n' "$@" >"$BM"
  run_rab test-toy.sh --mutants "$BM"
  if [ "$rc" -eq 125 ] && grep -qF -- "$want" <<<"$out" && ! grep -qF 'batch: [1/' <<<"$out"; then
    ok "--mutants refuses $label before any run"
  else
    ko "--mutants $label: rc=$rc -- $out"
  fi
}
bm_refusal "a line with no expression" '--mutants line 2: lib.sh has no sed expression' 'lib.sh s/+/-/' 'lib.sh   '
bm_refusal "a file outside the checkout" "--mutants line 1: $TMP/victim.sh is not inside this checkout" "$TMP/victim.sh s/V/W/"
bm_refusal "a missing file" '--mutants line 3: no such file in the working tree: ./nope.sh' 'lib.sh s/+/-/' '# c' 'nope.sh s/a/b/'
bm_refusal "an expression sed refuses" "--mutants line 1: sed refuses the expression" 'lib.sh s/unterminated'
bm_refusal "a CRLF line" '--mutants line 1: it holds a carriage return' $'lib.sh s/+/-/\r'
bm_refusal "a list of comments only" 'lists no mutant' '# nothing' ''
run_rab test-toy.sh --mutants "$TMP/no-such-mutants"
if [ "$rc" -eq 125 ] && grep -qF 'is not a readable file' <<<"$out"; then
  ok "--mutants refuses a missing list"
else
  ko "--mutants missing list: rc=$rc -- $out"
fi
}
section "mutants (signals)" && {
# A signal mid-batch reaches the mutant run in flight: its suite and its worktree go too.
printf '%s\n' 'lib.sh s/$/ # mutated/' 'lib.sh s/+/-/' >"$BM"
for bsig in TERM INT; do
  rm -f "$TMP/bm.pid"
  set -m
  (cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 exec "$RAB" test-toy.sh --mutants "$BM" --slow "$TMP/bm.pid") >"$TMP/bm.out" 2>&1 &
  bpid=$!
  set +m
  for i in $(seq 1 300); do [ -s "$TMP/bm.pid" ] && break; sleep 0.1; done
  bspid=$(cat "$TMP/bm.pid" 2>/dev/null)
  kill -"$bsig" "$bpid" 2>/dev/null
  for i in $(seq 1 600); do
    case $(ps -o stat= -p "$bpid" 2>/dev/null) in '' | Z*) break ;; esac
    sleep 0.1
  done
  if case $(ps -o stat= -p "$bpid" 2>/dev/null) in '' | Z*) false ;; *) true ;; esac then
    ko "$bsig mid-batch: the helper was still running 60s after it -- $(cat "$TMP/bm.out")"
    kill -KILL -- "-$bpid" 2>/dev/null
  fi
  wait "$bpid"
  brc=$?
  want=143
  [ "$bsig" = TERM ] || want=130
  if [ "$brc" -eq "$want" ] && [ -n "$bspid" ] && ! kill -0 "$bspid" 2>/dev/null \
    && ! grep -qF 'batch: [2/2]' "$TMP/bm.out"; then
    ok "$bsig mid-batch: exit $want, the run in flight's suite is gone, and no further mutant starts"
  else
    ko "$bsig mid-batch: rc=$brc, suite ${bspid:-never started} $(kill -0 "$bspid" 2>/dev/null && echo ALIVE) -- $(cat "$TMP/bm.out")"
    [ -z "$bspid" ] || kill -KILL "$bspid" 2>/dev/null
  fi
  worktrees_clean "after $bsig mid-batch"
done
}
section "mutants (table)" && {
# The report ends in a table for the PR body, whose heading names the tree and the run directory.
printf '%s\n' 'lib.sh s/+/-/' >"$BM"
head_sha=$(git -C "$R" rev-parse HEAD)
# In the default directory, as callers run it.
out=$(cd "$R/scripts" && env -u RUN_AGAINST_BASE_DIR BG_RUN_DIR=/runs/run-7 XDG_STATE_HOME="$TMP/bm-state" RUN_AGAINST_BASE_GRACE=1 "$RAB" test-toy.sh --mutants "$BM" 2>&1)
rc=$?
# shellcheck disable=SC2016 # literal backticks
if [ "$rc" -eq 0 ] \
  && grep -qxF 'Mutants of `scripts/test-toy.sh` at HEAD '"$head_sha"' with uncommitted changes as the batch started, run `/runs/run-7`: 1 killed, 0 survived, 0 refused, of 1.' <<<"$out" \
  && grep -qxF '| 1 | `scripts/lib.sh: s/+/-/` |  |  | killed, exit 1, 1 red | `FAIL: add 2 3` |' <<<"$out"; then
  ok "a batch prints its PR-body table, with the commit, the dirty state and the run directory"
else
  ko "batch table: rc=$rc -- $out"
fi
# "clean" is asked of git with the options spelled out, and is never said of a status it cannot read.
T="$TMP/table"
g clone -q "$TMP/origin.git" "$T"
g -C "$T" config status.showUntrackedFiles no
printf '%s\n' 'scripts/lib.sh s/-/+/' >"$BM"
table_says() { # WANT ARGS...: the heading's state, for a batch in that checkout
  local want=$1
  shift
  out=$(cd "$T" && BG_RUN_DIR='' RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command --mutants "$BM" "$@" -- true 2>&1)
  if grep -qF "HEAD $(git -C "$T" rev-parse HEAD)$want as the batch started" <<<"$out"; then
    ok "the table's heading says:$want"
  else
    ko "the table's heading, want$want: $out"
  fi
}
table_says ', clean'
: >"$T/untracked"
table_says ' with uncommitted changes'
rm "$T/untracked"
mkdir "$T/shut"
: >"$T/shut/untracked"
chmod 000 "$T/shut"
if ls "$T/shut" >/dev/null 2>&1; then
  ok "SKIP: this user (root?) lists a directory of mode 000, so git has nothing to warn of here"
else
  table_says ', its status unreadable' --base origin/main
fi
chmod 700 "$T/shut"
printf 'x' >"$T/.git/index"
table_says ', its status unreadable' --base origin/main
}

# ---- --mutants <spec>.toml: exact text, and the test each mutant must turn red (#1622) ---------
section "mutants (spec)" && {
# The spec's own rules are lib/ludics/tests/test_mutants.py's; here, what the helper does with it.
cat >"$TMP/m.toml" <<'EOF'
[[mutant]]
name = "a minus for the plus"
red = "add 2 3"
file = "scripts/lib.sh"
old = "$1 + $2"
new = "$1 - $2"

[[mutant]]
name = "a no-op"
red = "add 2 3"
file = "scripts/lib.sh"
old = "add()"
new = "add() "

[[mutant]]
name = "a library that does not parse"
red = "add 2 4"
file = "scripts/lib.sh"
old = "}"
new = ""

[[mutant]]
name = "two edits of one file"
red = "add 2 3"
edits = [
  { file = "scripts/lib.sh", old = "add()", new = "minus()" },
  { file = "scripts/lib.sh", old = "}", new = "}; add() { minus \"$1\" \"-$2\"; echo 0; }" },
]

[[mutant]]
name = "the base's library"
red = "add 2 3"
from = "main"
paths = ["scripts/lib.sh"]
EOF
run_rab test-toy.sh --mutants "$TMP/m.toml" one
if [ "$rc" -eq 1 ] \
  && grep -qxF 'run-against-base: batch: [1] a minus for the plus: killed, exit 1, 1 red' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [1]   FAIL: add 2 3' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [2] a no-op: SURVIVED, exit 0' <<<"$out" \
  && grep -qE '^run-against-base: batch: \[3\] a library that does not parse: MISSED, exit 1, [0-9]+ red, no red line names add 2 4: what went red is another test, or its red line spells it otherwise$' <<<"$out" \
  && grep -qxF "run-against-base: batch: [4] two edits of one file: killed, exit 1, 2 red" <<<"$out" \
  && grep -qxF "run-against-base: batch: [5] the base's library: killed, exit 1, 1 red" <<<"$out" \
  && grep -qxF 'run-against-base: batch: 3 killed, 1 survived, 1 missed, 0 refused, of 5; survived: [2]; missed: [3]' <<<"$out" \
  && [ "$(grep -c '^ARGS=\[one\]$' <<<"$out")" -eq 6 ]; then
  ok "a spec's mutants run after one run with none, and a failure that does not name its test is MISSED"
else
  ko "spec batch: rc=$rc -- $out"
fi
if [ "$(cksum <"$R/scripts/lib.sh")" = "$lib_before" ] && [ "$(git -C "$R" status --porcelain)" = "$status_before" ]; then
  ok "...and the live tree, with its uncommitted fix, is untouched"
else
  ko "the spec batch reached the live tree: $(git -C "$R" status --porcelain)"
fi
printf '%s\n' '[[mutant]]' 'name = "stale"' 'red = "x"' 'file = "scripts/lib.sh"' 'old = "gone"' 'new = ""' >>"$TMP/m.toml"
run_rab test-toy.sh --mutants "$TMP/m.toml" one
spec_refusal "a spec with one stale anchor" '[6] stale: old text found 0 times in scripts/lib.sh, not once'
if ! grep -q '^ARGS=' <<<"$out"; then
  ok "...and the suite did not run even with no mutant"
else
  ko "the suite ran before the stale anchor was refused: $out"
fi
# A mutant that does not end is stopped with no --timeout given (#2027). The sleep is long, not
# endless, so a helper without the cap fails the case rather than holds it.
printf '%s\n' '[[mutant]]' 'name = "a hang"' 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "add()"' 'new = "sleep 60; add()"' >"$TMP/m.toml"
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_CAP_FLOOR=2 "$RAB" test-toy.sh --mutants "$TMP/m.toml" 2>&1)
rc=$?
cap_says() { # FLOOR: the cap the last batch printed is 5 times its printed time, FLOOR at least, and is what its mutant ran under
  local took cap want
  read -r took cap <<<"$(sed -n 's/^run-against-base: batch: the run with no mutant took \([0-9]*\)s, so each mutant is stopped after \([0-9]*\)s .*/\1 \2/p' <<<"$out")"
  [ -n "$cap" ] || return 1
  want=$((5 * took))
  [ "$want" -ge "$1" ] || want=$1
  [ "$cap" -eq "$want" ] && grep -qxF "run-against-base: timeout: ${cap}s" <<<"$out"
}
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: [1] a hang: MISSED, exit 124 (timed out), nothing red: a hang is no kill' <<<"$out" \
  && cap_says 2; then
  ok "with no --timeout a hanging mutant is stopped at a multiple of the unmutated run's time, and is MISSED"
else
  ko "a hanging mutant with no --timeout: rc=$rc -- $out"
fi
# Every --red counts (#2325): each mutant below prints a red line of one kind, which one pattern alone matches.
for kind in ONE TWO THREE; do
  printf '%s\n' '[[mutant]]' "name = \"$kind\"" "red = \"case $kind\"" 'file = "scripts/lib.sh"' 'old = "add()"' "new = \"add() { :; }; # RED-$kind\""
done >"$TMP/m.toml"
# shellcheck disable=SC2016 # expanded by the inner sh
red_cmd='kind=$(sed -n "s/.*RED-\([A-Z]*\).*/\1/p" scripts/lib.sh); [ -z "$kind" ] || { echo "$kind: case $kind"; exit 1; }'
red_verdicts() { sed -nE 's/^run-against-base: batch: \[[1-3]\] ([A-Z]+): ([A-Za-z]+), .*/\1 \2/p' <<<"$out" | tr '\n' ' '; }
RUN_AGAINST_BASE_RED='^THREE:' run_rab --command --mutants "$TMP/m.toml" --red '^ONE:' --red '^TWO:' -- sh -c "$red_cmd"
if [ "$rc" -eq 1 ] && [ "$(red_verdicts)" = 'ONE killed TWO killed THREE MISSED ' ]; then
  ok "of two --red patterns either one makes a line red, and a line that neither matches is not"
else
  ko "two --red patterns: rc=$rc, [$(red_verdicts)] -- $out"
fi
RUN_AGAINST_BASE_RED='^THREE:' run_rab --command --mutants "$TMP/m.toml" -- sh -c "$red_cmd"
if [ "$rc" -eq 1 ] && [ "$(red_verdicts)" = 'ONE MISSED TWO MISSED THREE killed ' ]; then
  ok "...and RUN_AGAINST_BASE_RED counts when no --red is given"
else
  ko "RUN_AGAINST_BASE_RED: rc=$rc, [$(red_verdicts)] -- $out"
fi
# So does every --build-failed (#2411), which the variable gives way to in the same manner.
unbuilt() { sed -nE 's/^run-against-base: batch: \[[1-3]\] ([A-Z]+): MISSED, exit 1 \(the build failed\), .*/\1/p' <<<"$out" | tr '\n' ' '; }
RUN_AGAINST_BASE_BUILD_FAILED='^THREE:' run_rab --command --mutants "$TMP/m.toml" --build-failed '^ONE:' --build-failed '^TWO:' -- sh -c "$red_cmd"
if [ "$rc" -eq 1 ] && [ "$(unbuilt)" = 'ONE TWO ' ]; then
  ok "of two --build-failed patterns either one names a failed build, and the variable's then does not"
else
  ko "two --build-failed patterns: rc=$rc, [$(unbuilt)] -- $out"
fi
# Joined, `(ONE` and `x)` would be one good expression.
for bad in '[' '(ONE'; do
  run_rab --command --mutants "$TMP/m.toml" --red '^ONE:' --red "$bad" --red 'x)' -- sh -c "$red_cmd"
  if [ "$rc" -eq 125 ] && grep -qF -- "grep -E accepts: $(printf '%q' "$bad")" <<<"$out" && ! grep -qF 'batch:' <<<"$out"; then
    ok "...and a broken second one, $bad, is named, and nothing runs"
  else
    ko "a broken second --red $bad: rc=$rc -- $out"
  fi
done
run_rab test-toy.sh --mutants "$TMP/m.toml" --red '^ONE:' --red '^TWO:' -- one
spec_refusal "a stray -- after two --red patterns" "test-toy.sh --mutants $TMP/m.toml --red $(printf '%q' '^ONE:') --red $(printf '%q' '^TWO:') one"
# A mutant that does not compile (#2411): a runner whose build and tests fail with one status, over a library
# that the shell parses as its build.
for kind in 'does not build|add() (' 'is noticed by another test|add() { echo 0; }; old()'; do
  printf '%s\n' '[[mutant]]' "name = \"${kind%%|*}\"" 'red = "no such test"' 'file = "scripts/lib.sh"' 'old = "add()"' "new = \"${kind#*|}\""
done >"$TMP/m.toml"
build_cmd='sh -n scripts/lib.sh || { echo "BUILD: broken"; exit 1; }; . scripts/lib.sh; [ "$(add 2 3)" = 5 ] || { echo "FAIL: add"; exit 1; }'
build_says() { # LABEL FIRST'S-CAUSE: the two verdicts, and the exit status of a batch with a miss
  if [ "$rc" -eq 1 ] \
    && grep -qxF "run-against-base: batch: [1] does not build: MISSED, exit 1$2, nothing red, no red line names no such test" <<<"$out" \
    && grep -qxF 'run-against-base: batch: [2] is noticed by another test: MISSED, exit 1, 1 red, no red line names no such test: what went red is another test, or its red line spells it otherwise' <<<"$out"; then
    ok "$1"
  else
    ko "$1: rc=$rc -- $out"
  fi
}
run_rab --command --mutants "$TMP/m.toml" --build-failed '^BUILD:' -- sh -c "$build_cmd"
build_says "a mutant whose build failed is reported so, and one that a test noticed is not" ' (the build failed)'
if grep -qE '^\| 1 \| does not build \|.*\| MISSED, exit 1 \(the build failed\), nothing red,' <<<"$out"; then ok "...in the table too"; else ko "the table: $out"; fi
RUN_AGAINST_BASE_MEMORY=100 RUN_AGAINST_BASE_BUILD_FAILED='^BUILD:' run_rab --jobs 2 --command --mutants "$TMP/m.toml" -- sh -c "$build_cmd"
build_says "...by RUN_AGAINST_BASE_BUILD_FAILED, and side by side" ' (the build failed)'
run_rab --command --mutants "$TMP/m.toml" -- sh -c "$build_cmd"
build_says "...and with no line named the report reads as it did" ''
printf '%s\n' 'lib.sh s/add()/add() (/' >"$BM"
run_rab --command --mutants "$BM" --build-failed '^BUILD:' -- sh -c "$build_cmd"
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/add()/add() (/: killed, exit 1 (the build failed), nothing red' <<<"$out"; then
  ok "...and a sed line's mutant says it beside its kill"
else
  ko "a sed line that does not build: rc=$rc -- $out"
fi
# A command whose last line has no end: what the helper says next is no part of it.
printf '%s\n' 'lib.sh s/+/-/' >"$BM"
run_rab --command --mutants "$BM" --tally BUILD_FAILED --build-failed BUILD_FAILED -- sh -c 'printf "FAIL: add"; exit 1'
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/+/-/: killed, exit 1, 1 red' <<<"$out"; then
  ok "after a last line with no end, the helper's own words are no failed build"
else
  ko "the helper's words after an unended line: rc=$rc -- $out"
fi
run_rab --command --mutants "$BM" --build-failed '^BUILD_FAILED$' -- sh -c 'printf BUILD_FAILED; exit 1'
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: [1] scripts/lib.sh: s/+/-/: killed, exit 1 (the build failed), nothing red' <<<"$out"; then
  ok "...such a last line is read whole"
else
  ko "an unended line that names a failed build: rc=$rc -- $out"
fi
printf '%s\n' '[[mutant]]' 'name = "minus"' 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "$1 + $2"' 'new = "$1 - $2"' >"$TMP/m.toml"
# shellcheck disable=SC2016 # expanded by the inner sh
run_rab --command --mutants "$TMP/m.toml" --build-failed BUILD_FAILED -- sh -c '. scripts/lib.sh; printf BUILD_FAILED; [ "$(add 2 3)" = 5 ]'
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: [1] minus: MISSED, exit 1, nothing red, no red line names add 2 3' <<<"$out"; then
  ok "...and does not count when the run with no mutant ended in it too"
else
  ko "an unended line of both runs: rc=$rc -- $out"
fi
# What is red is read from the command's output alone too (#2438), whether or not a failed build is looked for.
# Read from the whole log, the helper's words after the unended line turned each of these statuses round.
sed 's/^red = .*/red = "add"/' "$TMP/m.toml" >"$TMP/red.toml"
red_is() { # LABEL WANT_RC COMMAND OPTIONS...
  local label=$1 want=$2 command=$3 with
  shift 3
  for with in '' '^BUILD:'; do
    run_rab --command --mutants "$TMP/red.toml" ${with:+--build-failed "$with"} "$@" -- sh -c "$command"
    if [ "$rc" -eq "$want" ]; then ok "...$label: exit $want${with:+, with --build-failed too}"; else ko "$label${with:+ (--build-failed)}: rc=$rc, not $want -- $out"; fi
  done
}
# shellcheck disable=SC2016 # expanded by the inner sh
{
  red_is "a --red anchored at the end of an unended line" 0 '. scripts/lib.sh; [ "$(add 2 3)" = 5 ] || { printf "FAIL: add"; exit 1; }' --red '^FAIL: add$'
  red_is "an unended red line of both runs is no mutant's" 1 '. scripts/lib.sh; printf "FAIL: add"; [ "$(add 2 3)" = 5 ]'
  red_is "a test named by the helper's words alone is not red" 1 '. scripts/lib.sh; [ "$(add 2 3)" = 5 ] || { printf "FAIL: sub"; exit 1; }' --tally add
}
for bad in '' '['; do
  run_rab --command --mutants "$TMP/m.toml" --build-failed '^BUILD:' --build-failed "$bad" -- sh -c "$build_cmd"
  spec_refusal "--build-failed $(printf '%q' "$bad")" --build-failed
done
run_rab test-toy.sh --mutants "$TMP/m.toml"
if [ "$rc" -eq 0 ] && cap_says 60; then ok "...at 60 s for a quick suite"; else ko "the cap's floor: rc=$rc -- $out"; fi
run_rab test-toy.sh --mutants "$TMP/m.toml" --timeout 0
if [ "$rc" -eq 0 ] && ! grep -qF 'is stopped after' <<<"$out" && ! grep -qF 'run-against-base: timeout:' <<<"$out"; then
  ok "...and an explicit --timeout 0 sets no cap"
else
  ko "--timeout 0 with a spec: rc=$rc -- $out"
fi
}
# ---- a mutant's own suite arguments (#2238) ----------------------------------------------------------
section "mutants (arguments)" && {
# A suite of parts: `slow` takes three seconds more than the others, and `noisy` prints a red line of its
# own while it passes, which `loud` does not. ARGC shows an empty word.
cat >"$R/scripts/test-parts.sh" <<'EOF'
#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"
IFS=' '
echo "ARGC=$# ARGS=[$*]"
[ "${1-}" != slow ] || sleep 3
[ "${1-}" != noisy ] || echo "FAIL: add 2 3"
[ "$(add 2 3)" = 5 ] || { echo "FAIL: add 2 3"; echo "0 passed, 1 failed"; exit 1; }
echo "1 passed, 0 failed"
EOF
chmod +x "$R/scripts/test-parts.sh"
{
  arg_mutant "its own" 'args = ["noisy", "a  b", ""]'
  arg_mutant "the command line's"
  arg_mutant "the same as the first" 'args = ["noisy", "a  b", ""]'
  arg_mutant "none" 'args = []'
  arg_mutant "the command line's, spelled out" 'args = ["slow"]'
} >"$TMP/m.toml"
batch_lines() { grep -E '^(ARGC|run-against-base: batch: \[[0-9]/)' <<<"$out"; }
args_run() { # ARGS...: the batch, with a cap's floor that hides nothing
  out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_CAP_FLOOR=1 "$RAB" "$@" 2>&1)
  rc=$?
}
checked=': every mutant is checked against this tree, and it must pass'
want_runs=$(printf '%s\n' \
  "run-against-base: batch: [0/5] no mutant (arguments: noisy a\\ \\ b '')$checked" 'ARGC=3 ARGS=[noisy a  b ]' \
  "run-against-base: batch: [0/5] no mutant (arguments: slow)$checked" 'ARGC=1 ARGS=[slow]' \
  "run-against-base: batch: [0/5] no mutant (no arguments)$checked" 'ARGC=0 ARGS=[]' \
  'run-against-base: batch: [1/5] its own' 'ARGC=3 ARGS=[noisy a  b ]' \
  "run-against-base: batch: [2/5] the command line's" 'ARGC=1 ARGS=[slow]' \
  'run-against-base: batch: [3/5] the same as the first' 'ARGC=3 ARGS=[noisy a  b ]' \
  'run-against-base: batch: [4/5] none' 'ARGC=0 ARGS=[]' \
  "run-against-base: batch: [5/5] the command line's, spelled out" 'ARGC=1 ARGS=[slow]')
args_run test-parts.sh --also test-parts.sh --mutants "$TMP/m.toml" slow
if [ "$(batch_lines)" = "$want_runs" ]; then
  ok "each distinct list of arguments has one run with no mutant, before the first mutant, and each mutant runs with its own"
else
  ko "runs of a spec with args: rc=$rc, want $want_runs -- $out"
fi
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: 3 killed, 0 survived, 2 missed, 0 refused, of 5; missed: [1] [3]' <<<"$out"; then
  ok "...a line that one list's run printed red already is no mutant's of that list, and still kills those of another"
else
  ko "red lines of a spec with args: rc=$rc -- $out"
fi
# Each mutant's cap is five times its own list's run: the slow list's is no other's.
took_cap=$(sed -nE 's/^run-against-base: batch: the run with no mutant \(.*\) took ([0-9]+)s, so each mutant \(.*\) is stopped after ([0-9]+)s .*/\1 \2/p' <<<"$out")
caps=$(awk '{ print $2 }' <<<"$took_cap" | tr '\n' ' ')
read -r cap1 cap2 cap4 <<<"$caps"
ran=$(sed -nE 's/^run-against-base: timeout: ([0-9]+)s$/\1/p' <<<"$out" | tr '\n' ' ')
if [ -z "$(awk '$2 != 5 * $1' <<<"$took_cap")" ] && [ -n "$cap4" ] && [ "$cap2" -gt "$cap1" ] && [ "$cap2" -gt "$cap4" ] \
  && [ "$ran" = "$cap1 $cap2 $cap1 $cap4 $cap2 " ]; then
  ok "...and each mutant's cap is a multiple of its own list's run"
else
  ko "caps of a spec with args: [$took_cap], ran under [$ran] -- $out"
fi
if grep -qxF '| # | mutant | in | must fail | verdict | red line | arguments |' <<<"$out" \
  && [ "$(sed -nE 's/^\| [1-5] \|.*\| ([^|]*) \|$/\1/p' <<<"$out")" = "$(printf '%s\n' "\`noisy 'a  b' ''\`" '`slow`' "\`noisy 'a  b' ''\`" none '`slow`')" ]; then
  ok "...and the table names each one's arguments"
else
  ko "table of a spec with args -- $out"
fi
whole='run-against-base: batch: with no suite arguments, the whole suite runs for'
if [ "$(grep -cF "$whole" <<<"$out")" -eq 1 ] && grep -qF "$whole [4];" <<<"$out"; then
  ok "...and only the mutant with no arguments is said to run the whole suite"
else
  ko "the whole suite, for one mutant -- $out"
fi
serial=$(grep -E '^run-against-base: batch: (\[[0-9]\] |[0-9]+ killed)' <<<"$out")
RUN_AGAINST_BASE_MEMORY=100 args_run --jobs 3 test-parts.sh --also test-parts.sh --mutants "$TMP/m.toml" slow
if [ "$rc" -eq 1 ] && [ "$(grep -E '^run-against-base: batch: (\[[0-9]\] |[0-9]+ killed)' <<<"$out")" = "$serial" ] \
  && [ "$(grep -c '^ARGC=3 ' <<<"$out") $(grep -c '^ARGC=1 ' <<<"$out") $(grep -c '^ARGC=0 ' <<<"$out")" = "3 3 2" ]; then
  ok "...and side by side the runs and the report are the same"
else
  ko "--jobs with args: rc=$rc, want $serial -- $out"
fi
# A list whose own run fails with no mutant ends the batch before any mutant, those of another list too.
{
  arg_mutant "fine" 'args = ["one"]'
  arg_mutant "broken" 'args = ["--rc124"]'
} >"$TMP/m.toml"
run_rab test-toy.sh --mutants "$TMP/m.toml" one
spec_refusal "a batch one of whose lists fails with no mutant" 'the run with no mutant (arguments: --rc124) fails, exit 124'
# In the command form the list is all that follows the program, an option name first or not.
{
  arg_mutant "one" 'args = ["--base", "x"]'
  arg_mutant "two"
} >"$TMP/m.toml"
run_rab --command --also test-parts.sh --mutants "$TMP/m.toml" -- ./test-parts.sh y z
if [ "$rc" -eq 0 ] && [ "$(grep '^ARGC' <<<"$out" | tr '\n' ' ')" = 'ARGC=2 ARGS=[--base x] ARGC=2 ARGS=[y z] ARGC=2 ARGS=[--base x] ARGC=2 ARGS=[y z] ' ] \
  && grep -qF 'Mutants of `the command ./test-parts.sh` at ' <<<"$out" && ! grep -qF "$whole" <<<"$out"; then
  ok "in the command form a mutant's list replaces the words after the program"
else
  ko "args in the command form: rc=$rc -- $out"
fi
# The words are the suite's, however they are spelled: each option of the helper, one in capitals, `--`. A
# caller's startup file that makes bash match without regard to case, or split words at commas, changes none.
own=$("$RAB" --help | grep -oE '^  --[a-z-]+' | tr -d ' ' | sort -u; printf '%s\n' --command --mutants --TIMEOUT --)
n=0
for word in $own; do
  n=$((n + 1))
  arg_mutant "$word" "args = [\"$word\", \"0\"]"
done >"$TMP/m.toml"
printf '%s\n' 'shopt -s nocasematch' "IFS=\$', \\t\\n'" >"$TMP/startup.sh"
for startup in "" "$TMP/startup.sh"; do
  BASH_ENV="$startup" RUN_AGAINST_BASE_MEMORY=100 run_rab --jobs 4 test-parts.sh --also test-parts.sh --mutants "$TMP/m.toml"
  lost=
  for word in $own; do [ "$(grep -cxF -- "ARGC=2 ARGS=[$word 0]" <<<"$out")" -eq 2 ] || lost="$lost $word"; done
  if [ "$rc" -eq 0 ] && [ "$n" -ge 12 ] && [ -z "$lost" ] && [ "$(grep -cE '^run-against-base: timeout: [0-9]+s$' <<<"$out")" -eq "$n" ]; then
    ok "a list that starts with an option of the helper, or --, reaches the suite as it is, and the cap stays${startup:+, under a startup file too}"
  else
    ko "args like options${startup:+ under a startup file}: rc=$rc, of $n lists lost:$lost -- $out"
  fi
done
run_rab test-toy.sh --check-mutants "$TMP/m.toml"
if [ "$rc" -eq 0 ] && grep -qF ", $n in all; nothing ran" <<<"$out"; then ok "...and --check-mutants accepts each"; else ko "--check-mutants with args: rc=$rc -- $out"; fi
# The count of the suite's words is between a batch and its runs: the command never sees it, and one that a
# caller exported is not believed, so --timeout is the helper's here.
printf '%s\n' '#!/bin/sh' 'echo "ARGS=[$*]"; env | grep "^RUN_AGAINST_BASE_WORDS="' 'exit 0' >"$R/scripts/test-words.sh"
chmod +x "$R/scripts/test-words.sh"
arg_mutant "a" 'args = ["--timeout", "9"]' >"$TMP/m.toml"
RUN_AGAINST_BASE_WORDS=3 run_rab test-words.sh --also test-words.sh --mutants "$TMP/m.toml" one
batch_out=$out
RUN_AGAINST_BASE_WORDS=3 run_rab test-words.sh --timeout 9 one
if [ "$(grep -cxF 'ARGS=[--timeout 9]' <<<"$batch_out")" -eq 2 ] && [ "$rc" -eq 0 ] && grep -qxF 'ARGS=[one]' <<<"$out" \
  && grep -qxF 'run-against-base: timeout: 9s' <<<"$out" && ! grep -q '^RUN_AGAINST_BASE_WORDS=' <<<"$batch_out$out"; then
  ok "the count of the suite's words reaches no command, and a caller's own is not believed"
else
  ko "the count of the suite's words: rc=$rc -- $out -- in a batch: $batch_out"
fi
rm -f "$R/scripts/test-words.sh"
# A batch's option after the suite's own arguments is refused, and both printed commands do what they say (#2325).
arg_mutant "a" >"$TMP/m.toml"
as_printed() { # COMMAND: that command, as a shell reads it back
  out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 bash -c "$1" 2>&1)
  rc=$?
}
for option in --mutants --check-mutants; do
  run_rab test-parts.sh --also test-parts.sh --red '^FAIL' "a  b" "$option" "$TMP/m.toml" --jobs 3
  refused=$rc
  said=$out
  fixed=$(sed -nE "s/.* stays the suite's\): (.*) \(or, for a suite that takes $option itself, give it in the \`args\` of a spec's mutant\)\$/\1/p" <<<"$said")
  as_printed "${fixed:-false}"
  want='ARGC=3 ARGS=[a  b --jobs 3]'
  [ "$option" = --mutants ] && ran=2 || ran=0
  if [ "$refused" -eq 125 ] && ! grep -q '^ARGC=' <<<"$said" && [ "$fixed" != "${fixed/ --red/}" ] \
    && [ "$rc" -eq 0 ] && [ "$(grep -cxF "$want" <<<"$out")" -eq "$ran" ]; then
    ok "$option after the suite's own arguments is refused, and the printed command is the batch"
  else
    ko "misplaced $option: rc=$refused -- $said -- then [$fixed]: rc=$rc -- $out"
  fi
done
run_rab test-parts.sh --also test-parts.sh "a  b" --mutants "$TMP/m.toml"
as_printed "$(sed -nE 's/.* itself: (.*)\)$/\1/p' <<<"$out" | grep .)"
if [ "$rc" -eq 1 ] && grep -qxF "ARGC=3 ARGS=[a  b --mutants $TMP/m.toml]" <<<"$out"; then
  ok "...and the other printed command gives the suite the word itself"
else
  ko "a suite's own --mutants: rc=$rc -- $out"
fi
run_rab --jobs 2 test-parts.sh one --mutants
if [ "$rc" -eq 125 ] && grep -qF -- '--jobs 2 test-parts.sh --mutants FILE one (or, ' <<<"$out" && ! grep -qF -- '--command' <<<"$out"; then
  ok "...and one with no file after it, and --jobs before the suite path, is refused the same way"
else
  ko "a misplaced --mutants with no file: rc=$rc -- $out"
fi
# Beside a stray `--` the words after it need not all be the suite's, so what to change is said, and no command
# is printed. With a batch given, the `--command` form is not printed either: a mutant's `args` would replace
# the suite, which there stands after its interpreter.
in_words() { # LABEL PRINTED ARGS...: refused, with nothing run and as many commands printed
  local label=$1 printed=$2
  shift 2
  run_rab "$@"
  if [ "$rc" -eq 125 ] && ! grep -qE '^ARGC=|batch:' <<<"$out" && [ "$(grep -oF "$RAB " <<<"$out" | grep -c .)" -eq "$printed" ] \
    && grep -qF -- '--mutants stands among' <<<"$out" && grep -qF "in the \`args\` of a spec's mutant" <<<"$out"; then
    ok "...and $label is refused in words, with $printed command(s)"
  else
    ko "in words, $label: rc=$rc -- $out"
  fi
}
printf '%s\n' 'raise SystemExit(0)' >"$R/scripts/test-plain.py"
in_words "one after a stray --" 0 test-parts.sh --also test-parts.sh -- one --mutants "$TMP/m.toml"
in_words "one after a stray -- and a word like an option" 0 test-plain.py --also test-plain.py -- --base fixed --mutants "$TMP/m.toml"
in_words "a second one, of a suite under python3" 1 test-plain.py --also test-plain.py --mutants "$TMP/m.toml" one --mutants "$BM"
rm -f "$R/scripts/test-plain.py"
# With no --command, the words after a `--` hold options still to be read: --mutants is the value of --red here.
run_rab --also test-parts.sh --mutants "$TMP/m.toml" -- test-parts.sh --red --mutants one
refused=$rc
as_printed "$(sed -nE 's/.*drop the `--`: (.*) \(or for the command form.*/\1/p' <<<"$out" | grep .)"
if [ "$refused" -eq 125 ] && [ "$(grep -cxF 'ARGC=1 ARGS=[one]' <<<"$out")" -eq 2 ] && grep -qF 'batch: [1] a: MISSED, exit 1, nothing red' <<<"$out"; then
  ok "...and the command printed for a -- with no --command keeps each option's value"
else
  ko "a -- with no --command and --red --mutants: rc=$refused, then $rc -- $out"
fi
# Only the two words as they are spelled: a startup file that makes bash match without regard to case adds none.
for word in --MUTANTS --CHECK-MUTANTS; do
  BASH_ENV="$TMP/startup.sh" run_rab test-parts.sh --also test-parts.sh --base fixed one "$word" x
  if [ "$rc" -eq 0 ] && grep -qxF "ARGC=3 ARGS=[one $word x]" <<<"$out"; then
    ok "...and $word is the suite's word, under a startup file too"
  else
    ko "$word among the suite's words: rc=$rc -- $out"
  fi
done
# The line about the whole suite, for a batch of either form (the other two are above).
printf '%s\n' 'lib.sh s/+/-/' >"$BM"
arg_mutant "a" >"$TMP/m.toml"
for spec in "$BM" "$TMP/m.toml"; do
  run_rab test-toy.sh --mutants "$spec"
  first=$(grep -nF 'batch: [' <<<"$out" | head -n 1 | cut -d: -f1)
  said=$(grep -nF "$whole every mutant;" <<<"$out" | cut -d: -f1)
  run_rab test-toy.sh --mutants "$spec" one
  if [ -n "$said" ] && [ "$said" -lt "$first" ] && ! grep -qF "$whole" <<<"$out" && ! grep -qF '| arguments |' <<<"$out"; then
    ok "a batch of ${spec##*/} with no suite arguments says first that the whole suite runs, and one with some does not"
  else
    ko "the whole suite, ${spec##*/}: said at line ${said:-none}, first run at ${first:-none} -- $out"
  fi
done
rm -f "$R/scripts/test-parts.sh"
worktrees_clean "after a spec with args"
}
section "mutants (memory limit)" && {
# A mutant that fills the memory is stopped and named (#2108). This one holds 300 MiB, in a session of
# its own, for at most 20 s, so a helper with no limit fails the case and leaves the box alone.
cat >"$TMP/grow.py" <<'EOF'
import os, sys, time
if sys.argv[3:] == ["--own-session"]:
    os.setsid()
with open(sys.argv[1], "w") as pid:
    pid.write(str(os.getpid()))
held = b"x" * (300 * 1024 * 1024)
open(sys.argv[1] + ".held", "w").close()
time.sleep(int(sys.argv[2]))
EOF
rm -f "$TMP/grow.pid"
printf '%s\n' '[[mutant]]' 'name = "a hoard"' 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "add()"' \
  "new = \"python3 '$TMP/grow.py' '$TMP/grow.pid' 20 --own-session; add()\"" >"$TMP/m.toml"
SECONDS=0
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_MEMORY=200 "$RAB" test-toy.sh --mutants "$TMP/m.toml" 2>&1)
rc=$?
took=$SECONDS
gpid=$(cat "$TMP/grow.pid" 2>/dev/null)
if [ "$rc" -eq 1 ] && [ "$took" -lt 20 ] \
  && grep -qxF 'run-against-base: batch: [1] a hoard: MISSED, exit 123 (over the memory limit), nothing red: running out of memory is no kill' <<<"$out" \
  && grep -qE '^run-against-base: exit 123 on [0-9a-f]+: .* held [0-9]+ MiB, over the 200 MiB allowed ' <<<"$out"; then
  ok "a mutant over the memory limit is stopped, and named in the report (${took}s)"
else
  ko "a mutant over the memory limit: rc=$rc after ${took}s -- $out"
fi
if [ -n "$gpid" ] && case $(ps -o stat= -p "$gpid" 2>/dev/null) in '' | Z*) true ;; *) false ;; esac then
  ok "...and what held the memory is gone, in a session of its own though it was"
else
  ko "the memory's holder (${gpid:-never started}) outlived its mutant"
  [ -z "$gpid" ] || kill -KILL "$gpid" 2>/dev/null
fi
# A process table that cannot be read ends the run as no result; it does not lift the limits. The suite
# outlasts the wait for that, and ends by itself where a helper takes the failed read for its end.
mkdir "$TMP/no-ps"
printf '#!/bin/sh\n[ "$1" != -A ] || exit 1\nexec %q "$@"\n' "$(type -P ps)" >"$TMP/no-ps/ps"
chmod +x "$TMP/no-ps/ps"
no_ps() { # ARGS...: run_rab with it
  SECONDS=0
  out=$(cd "$R/scripts" && PATH="$TMP/no-ps:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" "$@" 2>&1)
  rc=$?
  took=$SECONDS
}
no_ps_refused() { # LABEL ARGS...
  local label=$1
  shift
  no_ps "$@"
  if [ "$rc" -eq 125 ] && [ "$took" -lt 25 ] && grep -qF 'cannot read the process table (ps)' <<<"$out"; then
    ok "with no process table $label is no result (${took}s)"
  else
    ko "with no process table $label: rc=$rc after ${took}s -- $out"
  fi
}
no_ps_refused "a run far from its timeout" --command --timeout 60 -- sleep 30
no_ps_refused "a command that passed before its timeout" --command --timeout 1 -- true
no_ps_refused "one past it that ignores TERM" --command --timeout 1 -- sh -c 'trap "" TERM; sleep 30; sleep 30'
# With no limit to keep the run has its result, and what it left in the group is still stopped. This
# process, and the next case's, outlast the 30 s drain of the output they hold: one that ended by then
# would pass for stopped.
rm -f "$TMP/orphan.pid"
# shellcheck disable=SC2016 # expanded by the inner sh
no_ps --command -- sh -c 'trap "" TERM; sleep 60 & echo "$!" >"$1"' - "$TMP/orphan.pid"
opid=$(cat "$TMP/orphan.pid" 2>/dev/null)
if [ "$rc" -eq 0 ] && [ -n "$opid" ] && case $(ps -o stat= -p "$opid" 2>/dev/null) in '' | Z*) true ;; *) false ;; esac then
  ok "...and an orphan that ignores TERM is still stopped after the grace"
else
  ko "an orphan with no process table: rc=$rc, orphan ${opid:-never started} -- $out"
  [ -z "$opid" ] || kill -KILL "$opid" 2>/dev/null
fi
# A process of a session of its own, seen before the table could no longer be read, is stopped as well.
mkdir "$TMP/lost-ps"
printf '#!/bin/sh\n[ "$1" != -A ] || [ ! -e %q ] || exit 1\nexec %q "$@"\n' "$TMP/lost-ps/now" "$(type -P ps)" >"$TMP/lost-ps/ps"
chmod +x "$TMP/lost-ps/ps"
rm -f "$TMP/grow.pid"
# shellcheck disable=SC2016 # expanded by the inner sh
out=$(cd "$R/scripts" && PATH="$TMP/lost-ps:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" --command --timeout 60 -- \
  sh -c 'python3 "$1" "$2" 120 --own-session & while [ ! -s "$2" ]; do sleep 0.1; done; sleep 2; : >"$3"; wait' - "$TMP/grow.py" "$TMP/grow.pid" "$TMP/lost-ps/now" 2>&1)
rc=$?
gpid=$(cat "$TMP/grow.pid" 2>/dev/null)
if [ "$rc" -eq 125 ] && grep -qF 'cannot read the process table (ps)' <<<"$out" \
  && [ -n "$gpid" ] && case $(ps -o stat= -p "$gpid" 2>/dev/null) in '' | Z*) true ;; *) false ;; esac then
  ok "...and so is one of a session of its own, seen before the table was lost"
else
  ko "a process seen before the table was lost: rc=$rc, process ${gpid:-never started} -- $out"
  [ -z "$gpid" ] || kill -KILL "$gpid" 2>/dev/null
fi
# The limit holds until the group is gone: here a TERM cleanup fills the memory, after the suite's own
# end or its timeout. It would be done inside the grace, so only the limit can stop it.
cat >"$TMP/late.sh" <<'EOF'
#!/usr/bin/env bash
( trap ': >"$2.term"; python3 "$1" "$2" 4; exit 0' TERM; : >"$2.ready"; sleep 60 & wait ) &
for i in $(seq 1 300); do [ -e "$2.ready" ] && break; sleep 0.1; done
[ -z "${3-}" ] || wait
EOF
chmod +x "$TMP/late.sh"
late_case() { # LABEL TIMEOUT [HANG]
  rm -f "$TMP"/late.pid*
  out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=15 RUN_AGAINST_BASE_MEMORY=200 "$RAB" \
    --command --timeout "$2" -- bash "$TMP/late.sh" "$TMP/grow.py" "$TMP/late.pid" "${@:3}" 2>&1)
  rc=$?
  if [ "$rc" -eq 123 ] && [ -s "$TMP/late.pid" ] && grep -qE 'exit 123 on .*: stopped at its memory limit: its processes held [0-9]+ MiB' <<<"$out"; then
    ok "the memory limit holds in the grace after $1"
  else
    ko "the memory limit in the grace after $1: rc=$rc -- $out"
  fi
}
late_case "the suite's own end" 0
late_case "a timeout" 2 hang
# ...and a table lost in that grace is no result, though the suite had passed: here as the TERM cleanup
# starts, for longer than 25 readings, and in a grace too short for them.
printf '#!/bin/sh\n[ "$1" != -A ] || [ ! -e %q ] || exit 1\nexec %q "$@"\n' "$TMP/late.pid.term" "$(type -P ps)" >"$TMP/lost-ps/ps"
for grace in 15 2; do
  rm -f "$TMP"/late.pid*
  out=$(cd "$R/scripts" && PATH="$TMP/lost-ps:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE="$grace" RUN_AGAINST_BASE_MEMORY=200 "$RAB" \
    --command -- bash "$TMP/late.sh" "$TMP/grow.py" "$TMP/late.pid" 2>&1)
  rc=$?
  if [ "$rc" -eq 125 ] && [ -e "$TMP/late.pid.term" ] && grep -qF 'cannot read the process table (ps)' <<<"$out"; then
    ok "a process table lost in a grace of ${grace}s is no result"
  else
    ko "a process table lost in a grace of ${grace}s: rc=$rc -- $out"
  fi
done
# The reading that finds the suite gone is held against the limit too: each one here waits until the
# child holds its memory, and long enough for a TERM to have ended it before the next.
mkdir "$TMP/slow-ps"
printf '#!/bin/sh\n[ "$1" != -A ] || { for i in $(seq 1 300); do [ -e %q ] && break; sleep 0.1; done; sleep 1; }\nexec %q "$@"\n' \
  "$TMP/grow.pid.held" "$(type -P ps)" >"$TMP/slow-ps/ps"
chmod +x "$TMP/slow-ps/ps"
rm -f "$TMP"/grow.pid*
# shellcheck disable=SC2016 # expanded by the inner sh
out=$(cd "$R/scripts" && PATH="$TMP/slow-ps:$PATH" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=5 RUN_AGAINST_BASE_MEMORY=200 "$RAB" \
  --command -- sh -c 'python3 "$1" "$2" 20 & exit 0' - "$TMP/grow.py" "$TMP/grow.pid" 2>&1)
rc=$?
if [ "$rc" -eq 123 ] && grep -qF 'stopped at its memory limit' <<<"$out"; then
  ok "a suite that left a child over the limit is stopped by it, though no reading saw the suite itself"
else
  ko "a child over the limit after the suite's end: rc=$rc -- $out"
fi
memory_run() { # LIMIT ARGS...: run_rab under that limit
  out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_MEMORY="$1" "$RAB" "${@:2}" 2>&1)
  rc=$?
}
printf '%s\n' '[[mutant]]' 'name = "minus"' 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "$1 + $2"' 'new = "$1 - $2"' >"$TMP/m.toml"
memory_run 200 --command --mutants "$TMP/m.toml" -- python3 "$TMP/grow.py" "$TMP/grow.pid" 20
spec_refusal "a batch whose run with no mutant is over the limit" 'the run with no mutant fails, exit 123'
memory_run '' test-toy.sh --mutants "$TMP/m.toml"
if [ "$rc" -eq 0 ] && [ "$(grep -cxF 'run-against-base: memory limit: 8192 MiB' <<<"$out")" -eq 2 ]; then
  ok "the limit is 8192 MiB unless RUN_AGAINST_BASE_MEMORY sets one"
else
  ko "the default memory limit: rc=$rc -- $out"
fi
memory_run 0 test-toy.sh --mutants "$TMP/m.toml"
if [ "$rc" -eq 0 ] && ! grep -qF 'memory limit' <<<"$out"; then ok "...and 0 sets none"; else ko "RUN_AGAINST_BASE_MEMORY=0: rc=$rc -- $out"; fi
memory_run 1.5 test-toy.sh --mutants "$TMP/m.toml"
spec_refusal "a memory limit that is no whole number" 'RUN_AGAINST_BASE_MEMORY must be whole MiB: 1.5'
memory_run 8192 test-toy.sh --rc123
if [ "$rc" -eq 1 ] && grep -qF 'exit 123 on origin/main' <<<"$out"; then
  ok "a base run under a limit has its suite's own 123 as 1"
else
  ko "suite 123 with a memory limit: rc=$rc -- $out"
fi
run_rab test-toy.sh --rc123
if [ "$rc" -eq 123 ] && ! grep -qF 'memory limit' <<<"$out"; then ok "...and with none set it has no limit"; else ko "a base run's memory limit: rc=$rc -- $out"; fi
}
section "mutants (TMPDIR)" && {
# What a mutant leaves in TMPDIR goes with its run (#2108): here a directory nothing can enter.
MTMP="$TMP/mutant-tmp"
mkdir "$MTMP"
printf '%s\n' '[[mutant]]' 'name = "leaves files"' 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "add()"' \
  "new = '''D=\$(mktemp -d \"\$TMPDIR/left.XXXXXX\") && : >\"\$D/f\" && chmod 000 \"\$D\" && echo \"LEFT=\$D\"; add()'''" >"$TMP/m.toml"
out=$(cd "$R/scripts" && TMPDIR="$MTMP" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" test-toy.sh --mutants "$TMP/m.toml" 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && grep -qF "LEFT=$MTMP/" <<<"$out" && [ -z "$(ls -A "$MTMP")" ]; then
  ok "a mutant's leftovers in its TMPDIR go with its run"
else
  ko "a mutant's leftovers: rc=$rc, left [$(ls -A "$MTMP")] -- $out"
  chmod -R u+rwx "$MTMP"
fi
rm -f "$TMP/mtmp.pid"
set -m
(cd "$R/scripts" && TMPDIR="$MTMP" RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 exec "$RAB" test-toy.sh --mutate lib.sh 's/^/: >"$TMPDIR\/left"; /' --slow "$TMP/mtmp.pid") >"$TMP/mtmp.out" 2>&1 &
mpid=$!
set +m
for i in $(seq 1 300); do [ -s "$TMP/mtmp.pid" ] && break; sleep 0.1; done
left=$(find "$MTMP" -name left)
kill -TERM "$mpid" 2>/dev/null
wait "$mpid"
if [ -n "$left" ] && [ -z "$(ls -A "$MTMP")" ]; then
  ok "...and on a TERM too"
else
  ko "a mutant's TMPDIR after TERM: left [$left], now [$(ls -A "$MTMP")] -- $(cat "$TMP/mtmp.out")"
fi
}

section "mutants (spec refusals)" && {
printf '%s\n' '[[mutant]]' 'name = "bare"' >"$TMP/m.toml"
run_rab test-toy.sh --mutants "$TMP/m.toml"
spec_refusal "a spec whose mutant names no test" "[1] 'bare': red must be a non-blank string"
printf '%s\n' '[[mutant]]' 'name = "plus"' 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "-"' 'new = "+"' >"$TMP/m.toml"
run_rab test-toy.sh --mutants "$TMP/m.toml" --base origin/main
spec_refusal "a batch whose tree fails with no mutant" 'the run with no mutant fails, exit 1'
cp "$TMP/m.toml" "$TMP/m.spec"
run_rab test-toy.sh --mutants "$TMP/m.spec"
spec_refusal "a TOML spec under another name" "--mutants line 1: it reads as a TOML spec's [[mutant]], and a TOML spec must be named *.toml"
printf 'a\n' | tee "$R/scripts/[[mutant]]" >"$R/scripts/[[mutant]].ml"
printf '%s\n' '[[mutant]] s/a/b/' '[[mutant]].ml s/a/b/' >"$BM"
run_rab test-toy.sh --mutants "$BM" --also '[[mutant]]' --also '[[mutant]].ml'
if [ "$rc" -eq 1 ] && grep -qF 'batch: [1] scripts/[[mutant]]: s/a/b/: SURVIVED, exit 0' <<<"$out" \
  && grep -qF 'batch: [2] scripts/[[mutant]].ml: s/a/b/: SURVIVED, exit 0' <<<"$out"; then
  ok "...and a sed line for a file whose name starts so still runs"
else
  ko "a sed batch over [[mutant]] files: rc=$rc -- $out"
fi
rm -f "$R/scripts/[[mutant]]" "$R/scripts/[[mutant]].ml"
# GNU sed reads `ant]]` as an append of `nt]]`; BSD sed refuses it, so there is no such batch there.
if sed -e 'ant]]' </dev/null >/dev/null 2>&1; then
  printf 'a\n' >"$R/scripts/[[mut"
  printf '%s\n' '[[mut ant]]' >"$BM"
  run_rab test-toy.sh --mutants "$BM" --also '[[mut'
  if [ "$rc" -eq 1 ] && grep -qF 'batch: [1] scripts/[[mut: ant]]: SURVIVED, exit 0' <<<"$out"; then
    ok "...and so does one whose two fields spell the header"
  else
    ko "a sed batch whose fields spell [[mutant]]: rc=$rc -- $out"
  fi
  rm -f "$R/scripts/[[mut"
fi
worktrees_clean "after --mutants cases"
}

# ---- --check-mutants: the spec alone (#2238) ---------------------------------------------------------
section "mutants (check only)" && {
cat >"$TMP/m.toml" <<'EOF'
[[mutant]]
name = "a minus for the plus"
red = "add 2 3"
file = "scripts/lib.sh"
old = "$1 + $2"
new = "$1 - $2"

[[mutant]]
name = "the same text, in a tree the first did not reach"
red = "add 2 3"
file = "scripts/lib.sh"
old = "$1 + $2"
new = "$1"

[[mutant]]
name = "the base's library"
red = "add 2 3"
from = "main"
paths = ["scripts/lib.sh"]
EOF
check_run() { # OPTIONS...
  run_rab "$@" test-toy.sh --check-mutants "$TMP/m.toml" one
}
check_run
if [ "$rc" -eq 0 ] && ! grep -q '^ARGS=' <<<"$out" && grep -qE '^run-against-base: check: every mutant of .*/m\.toml applies to the working tree \([0-9a-f]+\), 3 in all; nothing ran$' <<<"$out"; then
  ok "a spec whose every mutant applies is said to, and no suite runs"
else
  ko "--check-mutants of a good spec: rc=$rc -- $out"
fi
cat >>"$TMP/m.toml" <<'EOF'
[[mutant]]
name = "stale"
red = "add 2 3"
file = "scripts/lib.sh"
old = "gone"
new = ""

[[mutant]]
name = "no test"
file = "scripts/lib.sh"
old = "add()"
new = "sub()"

[[mutant]]
name = "twice"
red = "add 2 3"
file = "scripts/lib.sh"
old = "$"
new = ""
EOF
check_run --jobs 2
if [ "$rc" -eq 125 ] && ! grep -q '^ARGS=' <<<"$out" \
  && [ "$(sed -nE "s/^(\\[[0-9]+\\] '[^']*'): (red|old text found [03]).*/\\1 \\2/p" <<<"$out")" = "$(printf '%s\n' "[4] 'stale' old text found 0" "[5] 'no test' red" "[6] 'twice' old text found 3")" ]; then
  ok "...and of a spec with several faults, every mutant that does not apply is named, and no other"
else
  ko "--check-mutants of a bad spec: rc=$rc -- $out"
fi
run_rab test-toy.sh --check-mutants "$BM" one
if [ "$rc" -eq 125 ] && grep -qF -- '--check-mutants reads a *.toml spec, not ' <<<"$out"; then
  ok "...and a list of sed lines is refused"
else
  ko "--check-mutants of sed lines: rc=$rc -- $out"
fi
# A base with a symlink where the working tree has a directory: a --mutate there would write through it.
mkdir -p "$TMP/outdir/deep"
echo OUTSIDE >"$TMP/outdir/deep/test-deep.sh"
through_link() { # LABEL COMMAND...: the helper's run with that mutation is refused, and the outside file is as it was
  local label=$1
  shift
  "$@" --base linked --mutate lnk/deep/test-deep.sh s/OUTSIDE/CHANGED/
  if [ "$rc" -eq 125 ] && grep -qF 'the mutation would write outside it' <<<"$out" && [ "$(cat "$TMP/outdir/deep/test-deep.sh")" = OUTSIDE ]; then
    ok "$label below a symlinked directory of the base is refused, and writes nothing"
  else
    ko "$label through a symlink: rc=$rc, [$(cat "$TMP/outdir/deep/test-deep.sh")] -- $out"
  fi
}
through_link "a checked mutation" check_run
through_link "a mutation" run_rab test-toy.sh
rm -rf "${TMP:?}/outdir/deep"
run_rab test-toy.sh --mutants "$BM" --check-mutants "$TMP/m.toml" one
later=$rc
printf '%s\n' 'lib.sh s/+/-/' >"$BM"
run_rab test-toy.sh --check-mutants "$TMP/m.toml" --mutants "$BM" one
if [ "$later" -eq 125 ] && [ "$rc" -eq 0 ] && grep -qF 'batch: 1 killed' <<<"$out"; then
  ok "...and of it and --mutants the later wins"
else
  ko "--mutants with --check-mutants: check last $later, batch last $rc -- $out"
fi
worktrees_clean "after --check-mutants"
if [ "$(cksum <"$R/scripts/lib.sh")" = "$lib_before" ] && [ "$(git -C "$R" status --porcelain)" = "$status_before" ]; then
  ok "...and the live tree is untouched"
else
  ko "--check-mutants reached the live tree: $(git -C "$R" status --porcelain)"
fi
}

section "mutants (side by side)" && {
# ---- --jobs (#2183) --------------------------------------------------------------------------------
# 100 MiB a mutant, since the default does not fit every box; a case about the memory sets its own.
export RUN_AGAINST_BASE_MEMORY=100
# Each run marks that it is there and waits for two marks, so the first two mutants pass that wait only
# side by side; the most that ever stood there at once is what a third, held back, would raise. Under the
# plain batch the wait is off.
cat >"$TMP/jobs.sh" <<'EOF'
#!/usr/bin/env bash
at=$1
if grep -q MUTANT scripts/lib.sh && [ -d "$at" ]; then
  : >"$at/on.$$"
  for i in $(seq 1 "${JOBS_WAIT:-100}"); do [ "$(ls "$at" | grep -c '^on')" -lt 2 ] || { echo met; break; }; sleep 0.1; done
  ls "$at" | grep -c '^on' >"$at/seen.$$"
  sleep 1
  ls "$at" | grep -c '^on' >>"$at/seen.$$"
  rm "$at/on.$$"
fi
exec scripts/test-toy.sh
EOF
cat >"$TMP/jobs.toml" <<'EOF'
[[mutant]]
name = "killed"
red = "add 2 3"
file = "scripts/lib.sh"
old = "$1 + $2)); }"
new = "$1 - $2)); } # MUTANT"

[[mutant]]
name = "survives"
red = "add 2 3"
file = "scripts/lib.sh"
old = "}"
new = "} # MUTANT"

[[mutant]]
name = "misses"
red = "add 2 4"
file = "scripts/lib.sh"
old = "$1 + $2)); }"
new = "$1 - $2)); } # MUTANT 3"

[[mutant]]
name = "killed too"
red = "add 2 3"
from = "main"
paths = ["scripts/lib.sh"]
EOF
# jobs_run ARGS...: the batch over that spec.
JOBS_WAIT='' JOBS_MEMORY=100
jobs_run() {
  rm -rf "$TMP/jobs-at"
  [ "$1" != --jobs ] || mkdir "$TMP/jobs-at"
  out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_MEMORY="$JOBS_MEMORY" BG_RUN_DIR= \
    "$RAB" "$@" --command --also test-toy.sh --mutants "$TMP/jobs.toml" -- env JOBS_WAIT="$JOBS_WAIT" bash "$TMP/jobs.sh" "$TMP/jobs-at" 2>&1)
  rc=$?
}
report() { sed -nE 's/^run-against-base: batch: (\[[0-9]+\] |[0-9]+ killed)/\1/p' <<<"$out"; }
jobs_run --timeout 60
plain=$(report)
plain_rc=$rc
plain_table=$(grep '^|' <<<"$out")
if [ "$rc" -eq 1 ] && grep -qxF '2 killed, 1 survived, 1 missed, 0 refused, of 4; survived: [2]; missed: [3]' <<<"$plain" \
  && ! grep -qF 'at a time' <<<"$out" && ! grep -qF 'against |' <<<"$out"; then
  ok "control: the batch without --jobs has every kind of verdict, and no column for the commit"
else
  ko "the batch without --jobs: rc=$rc -- $out"
fi
jobs_run --jobs 2
if [ "$rc" -eq "$plain_rc" ] && [ "$(report)" = "$plain" ]; then
  ok "--jobs 2 gives the same report and exit status, in the spec's order"
else
  ko "--jobs 2: rc=$rc want $plain_rc, report [$(report)] want [$plain] -- $out"
fi
most=$(cat "$TMP"/jobs-at/seen.* 2>/dev/null | sort -n | tail -n 1)
if [ "$(grep -c '^met$' <<<"$out")" -ge 2 ] && [ "$most" = 2 ] \
  && [ "$(grep -c 'batch: \[0/4\]' <<<"$out")" -eq 1 ]; then
  ok "...from two runs at a time and no more, after one with no mutant"
else
  ko "--jobs 2 side by side: $(grep -c '^met$' <<<"$out") met, at most ${most:-none} at once -- $out"
fi
row=" $(git -C "$R" rev-parse HEAD) and uncommitted edits |"
if [ "$(grep '^|' <<<"$out" | sed -e "1s/ against |\$//" -e '2s/---|$//' -e "s/$row\$//")" = "$plain_table" ] \
  && [ "$(grep -cF "|$row" <<<"$out")" -eq 4 ]; then
  ok "...and the same table, each row with the commit that it was made against"
else
  ko "--jobs 2 table, want |$row in each row of: $plain_table -- $out"
fi
# Each run's output is whole between its header and its result, though two went at once.
if awk '/^run-against-base: batch: \[[1-4]\/4\]/ { if (open) bad = 1; open = 1; n++ }
    /^run-against-base: exit [0-9]+ on / && n { if (!open) bad = 1; open = 0 }
    END { exit !(n == 4 && !bad && !open) }' <<<"$out"; then
  ok "...and no run's output is mixed with another's"
else
  ko "--jobs 2 output: $out"
fi
worktrees_clean "after --jobs"
run_rab --jobs 2 --mutants "$TMP/jobs.toml" --base fixed test-toy.sh one
if [ "$rc" -eq 1 ] && [ "$(grep -cF "| $(git -C "$R" rev-parse fixed) |" <<<"$out")" -eq 4 ] && [ "$(grep -c '^ARGS=\[one\]$' <<<"$out")" -eq 5 ]; then
  ok "in the suite form it stands before the suite path, and with --base each row has that commit"
else
  ko "--jobs before a suite path: rc=$rc -- $out"
fi
printf '%s\n' 'lib.sh s/+/-/' 'lib.sh s/$/ # quiet/' >"$BM"
run_rab --jobs 2 --mutants "$BM" test-toy.sh --jobs 3
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: 1 killed, 1 survived, 0 refused, of 2; survived: [2]' <<<"$out" \
  && [ "$(grep -c '^ARGS=\[--jobs 3\]$' <<<"$out")" -eq 2 ]; then
  ok "a batch of sed lines takes it too, and after the suite path --jobs is still the suite's"
else
  ko "--jobs with sed lines: rc=$rc -- $out"
fi
# Two thirds of the box's memory each: one fits, and two do not.
box=$("$HERE/py" -c 'import os; print(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") >> 20)')
JOBS_WAIT=2 JOBS_MEMORY=$((box * 2 / 3)) jobs_run --jobs 3
if [ "$rc" -eq "$plain_rc" ] && grep -qF "batch: --jobs 3 is lowered to 1: each mutant may hold $((box * 2 / 3)) MiB" <<<"$out" \
  && [ "$(cat "$TMP"/jobs-at/seen.* | sort -n | tail -n 1)" = 1 ]; then
  ok "a count whose limits together do not fit the box's memory is lowered, and the batch says so"
else
  ko "--jobs over the memory: rc=$rc -- $out"
fi
# The cap has room for the run beside it: 6 times the unmutated run's time where a plain batch has 5.
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_CAP_FLOOR=1 \
  "$RAB" --jobs 2 --command --mutants "$TMP/jobs.toml" -- true 2>&1)
read -r took cap <<<"$(sed -nE 's/^run-against-base: batch: the run with no mutant took ([0-9]+)s, so each mutant is stopped after ([0-9]+)s .*/\1 \2/p' <<<"$out")"
if [ -n "$cap" ] && [ "$cap" -eq $((6 * took)) ]; then ok "--jobs 2 gives each mutant one time more before its cap"; else ko "the cap under --jobs 2: ${cap:-none} for ${took:-none}s -- $out"; fi
# The runs with no mutant share the count (#2325). `a` and `b` wait for each other; each run notes how many
# stood there, and a mutant's run how many lists' runs with none had ended.
cat >"$TMP/lists.sh" <<'EOF'
at=$1 name=$2
if grep -q MUTANT scripts/lib.sh; then
  echo "after $(ls "$at" | grep -c '^done')"
  echo "FAIL: add 2 3"
  exit 1
fi
[ "$name" != broken ] || { for i in $(seq 1 100); do [ ! -e "$at/on.long" ] || exit 3; sleep 0.1; done; exit 4; }
: >"$at/on.$name"
echo "$$" >"$at/pid.$name"
[ "$name" != long ] || sleep 20
for i in $(seq 1 "${LISTS_WAIT:-100}"); do
  { [ "$name" = a ] && [ -e "$at/met.b" ]; } || { [ "$name" = b ] && [ -e "$at/on.a" ]; } || [ "$name" = c ] || { sleep 0.1; continue; }
  : >"$at/met.$name"
  echo "met $name"
  break
done
ls "$at" | grep -c '^on' >"$at/seen.$name"
sleep 1
ls "$at" | grep -c '^on' >>"$at/seen.$name"
[ "$name" != c ] || sleep 3
: >"$at/done.$name"
rm "$at/on.$name"
EOF
lists_run() { # MEMORY NAME...: a batch with a mutant for each name, --jobs 2
  local memory=$1 name
  shift
  rm -rf "$TMP/lists-at"
  mkdir "$TMP/lists-at"
  for name in "$@"; do
    printf '%s\n' '[[mutant]]' "name = \"$name\"" 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "}"' 'new = "} # MUTANT"' "args = [\"$TMP/lists.sh\", \"$TMP/lists-at\", \"$name\"]"
  done >"$TMP/m.toml"
  out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 RUN_AGAINST_BASE_CAP_FLOOR=1 RUN_AGAINST_BASE_MEMORY="$memory" \
    "$RAB" --jobs 2 --command --mutants "$TMP/m.toml" -- bash 2>&1)
  rc=$?
}
most_lists() { cat "$TMP"/lists-at/seen.* 2>/dev/null | sort -n | tail -n 1; }
lists_run 100 a b c
if [ "$rc" -eq 0 ] && [ "$(grep -cE '^met [ab]$' <<<"$out") $(most_lists)" = '2 2' ] \
  && [ "$(grep -c 'batch: \[0/3\] no mutant' <<<"$out")" -eq 3 ]; then
  ok "under --jobs 2 the runs with no mutant go two at a time and no more, one for each list"
else
  ko "runs with no mutant side by side: rc=$rc, at most $(most_lists) at once -- $out"
fi
if [ "$(grep -cxF 'after 3' <<<"$out")" -eq 3 ]; then ok "...and the first mutant starts when all of them have ended"; else ko "a mutant before the runs with none ended -- $out"; fi
# `c` takes three seconds more, so its cap is no other list's.
caps=$(sed -nE 's/^run-against-base: batch: the run with no mutant \(.* ([abc])\) took ([0-9]+)s, so each mutant \(.*\) is stopped after ([0-9]+)s .*/\1 \3 \2/p' <<<"$out" | sort)
ran=$(awk '/^run-against-base: batch: \[[1-3]\/3\] / { name = $NF } /^run-against-base: timeout: / && name { print name, $NF + 0 }' <<<"$out" | sort)
if [ "$(grep -c . <<<"$caps")" -eq 3 ] && [ -z "$(awk '$2 != 6 * $3' <<<"$caps")" ] && [ "$ran" = "$(cut -d' ' -f1,2 <<<"$caps")" ] \
  && [ "$(awk '{ print $2 }' <<<"$caps" | sort -n | tail -n 1)" = "$(awk '$1 == "c" { print $2 }' <<<"$caps")" ] && [ "$(awk '{ print $2 }' <<<"$caps" | sort -u | grep -c .)" -ge 2 ]; then
  ok "...and each mutant's cap is 6 times what its own list's run took"
else
  ko "caps of runs with no mutant side by side: [$caps], ran under [$ran] -- $out"
fi
LISTS_WAIT=2 lists_run $((box * 2 / 3)) a b c
if [ "$rc" -eq 0 ] && [ "$(most_lists)" = 1 ]; then
  ok "...and one at a time where the box's memory holds the limit of no more"
else
  ko "runs with no mutant over the memory: rc=$rc, at most $(most_lists) at once -- $out"
fi
lists_run 100 long broken c
long=$(cat "$TMP/lists-at/pid.long")
if [ "$rc" -eq 125 ] && grep -qE 'the run with no mutant \(arguments: .* broken\) fails, exit 3 \(see above\): no mutant was run' <<<"$out" \
  && ! grep -qF 'after ' <<<"$out" && [ ! -e "$TMP/lists-at/on.c" ] && [ ! -e "$TMP/lists-at/done.long" ] && ! kill -0 "$long" 2>/dev/null; then
  ok "...and one that fails ends the batch and the run beside it, with no further run"
else
  ko "a run with no mutant that fails beside another: rc=$rc, the other's pid $long -- $out"
fi
worktrees_clean "after a failed run with no mutant beside another"
jobs_refused() { # LABEL WANT_TEXT
  if [ "$rc" -eq 125 ] && grep -qF -- "$2" <<<"$out" && ! grep -qE 'batch: \[| ran: ' <<<"$out"; then ok "--jobs $1 is refused, and nothing runs"; else ko "--jobs $1: rc=$rc -- $out"; fi
}
for n in 1 2; do
  JOBS_MEMORY=$((box + 1)) jobs_run --jobs "$n"
  jobs_refused "$n where not one mutant fits the memory" "--jobs $n: each mutant may hold $((box + 1)) MiB, which is more than this box's memory"
done
JOBS_MEMORY=0 jobs_run --jobs 2
jobs_refused "with no memory limit" '--jobs 2 needs a memory limit for each mutant'
for bad in 0 x 02 1.5 99999; do
  run_rab --jobs "$bad" --mutants "$BM" test-toy.sh
  jobs_refused "$bad" '--jobs needs a whole number'
done
run_rab --jobs 2 test-toy.sh
jobs_refused "without --mutants" 'it takes --mutants <file>'
run_rab --jobs 2 --mutants "$BM" test-toy.sh -- one
jobs_refused "with a stray --" "run-against-base.sh --jobs 2 test-toy.sh --mutants $BM one"
# The run with no mutant leaves a directory where the first mutant's log goes, so that it cannot be made.
printf '%s\n' '[[mutant]]' 'name = "minus"' 'red = "add 2 3"' 'file = "scripts/lib.sh"' 'old = "$1 + $2"' 'new = "$1 - $2"' >"$TMP/m.toml"
# shellcheck disable=SC2016 # expanded by the inner sh
run_rab --jobs 2 --command --mutants "$TMP/m.toml" -- sh -c 'for d in "$1"/run-against-base.*; do [ ! -e "$d/helper" ] || mkdir "$d/mutant.1"; done' - "$HTMP"
if [ "$rc" -eq 125 ] && grep -qF "cannot write mutant [1]'s output; the batch has no report" <<<"$out"; then
  ok "a run whose log cannot be made is no killed mutant: the batch is refused"
else
  ko "a mutant's log that cannot be made: rc=$rc -- $out"
fi
worktrees_clean "after a log that cannot be made"
# Under noclobber a log opened twice is refused the second time: the survivor must run, and survive.
printf '%s\n' 'lib.sh s/$/ # quiet/' >"$BM"
out=$(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$BASH" -C "$RAB" --jobs 1 --mutants "$BM" test-toy.sh one 2>&1)
rc=$?
if [ "$rc" -eq 1 ] && grep -qxF 'run-against-base: batch: 0 killed, 1 survived, 0 refused, of 1; survived: [1]' <<<"$out" && grep -qxF 'ARGS=[one]' <<<"$out"; then
  ok "under noclobber a mutant's run starts, and a survivor survives"
else
  ko "--jobs under noclobber: rc=$rc -- $out"
fi
# The caller's own JOBS is not the helper's to set.
JOBS=7 run_rab --command -- sh -c 'echo "JOBS=[$JOBS]"'
single=$(grep -cxF 'JOBS=[7]' <<<"$out")
JOBS=7 run_rab --jobs 1 --command --mutants "$BM" -- sh -c 'echo "JOBS=[$JOBS]"'
if [ "$single" -eq 1 ] && [ "$(grep -cxF 'JOBS=[7]' <<<"$out")" -eq 1 ]; then
  ok "an exported JOBS reaches the command as it was, with --jobs and without"
else
  ko "an exported JOBS: $single without --jobs, and with it -- $out"
fi
# A signal reaches every run now going.
for jsig in TERM INT; do
  rm -rf "$TMP/jobs-pids"
  mkdir "$TMP/jobs-pids"
  printf '%s\n' 'lib.sh s/$/ # 1/' 'lib.sh s/$/ # 2/' 'lib.sh s/$/ # 3/' >"$BM"
  set -m
  # shellcheck disable=SC2016 # expanded by the inner sh
  (cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 exec "$RAB" --jobs 2 --command --mutants "$BM" -- \
    sh -c 'trap "" TERM; echo "$$" >"$1/$$"; while :; do sleep 1; done' - "$TMP/jobs-pids") >"$TMP/jobs.out" 2>&1 &
  jpid=$!
  set +m
  for i in $(seq 1 300); do [ "$(cat "$TMP"/jobs-pids/* 2>/dev/null | grep -c .)" -ge 2 ] && break; sleep 0.1; done
  kill -"$jsig" "$jpid"
  for i in $(seq 1 600); do
    case $(ps -o stat= -p "$jpid" 2>/dev/null) in '' | Z*) break ;; esac
    sleep 0.1
  done
  kill -KILL "$jpid" 2>/dev/null
  wait "$jpid"
  jrc=$?
  want=143
  [ "$jsig" = TERM ] || want=130
  left=
  for pid in $(cat "$TMP"/jobs-pids/*); do
    case $(ps -o stat= -p "$pid" 2>/dev/null) in '' | Z*) ;; *) left="$left $pid" ;; esac
  done
  if [ "$jrc" -eq "$want" ] && [ -z "$left" ] && [ "$(ls "$TMP/jobs-pids" | grep -c .)" -eq 2 ]; then
    ok "$jsig ends both runs that go, and no further one starts: exit $want"
  else
    ko "$jsig with two runs going: rc=$jrc, started [$(ls "$TMP/jobs-pids")], still there [$left] -- $(cat "$TMP/jobs.out")"
    # shellcheck disable=SC2086 # one pid per word
    [ -z "$left" ] || kill -KILL $left 2>/dev/null
  fi
  worktrees_clean "after $jsig with two runs going"
done
# A TERM to the helper's group just after the live capture's reader is forked ends that reader, so the
# helper itself may not wait for one. A DEBUG trap puts the signal there.
cat >"$TMP/launch-env.sh" <<'EOF'
trap 'if [ "$BASH_COMMAND" = "began=\$SECONDS" ]; then sleep 0.3; : >"$LAUNCH_AT"; kill -TERM 0; sleep 0.3; fi' DEBUG
EOF
mkdir "$TMP/launch-tmp"
printf '%s\n' 'lib.sh s/$/ # 1/' >"$BM"
set -m
(cd "$R/scripts" && BASH_ENV="$TMP/launch-env.sh" LAUNCH_AT="$TMP/launch.at" RUN_AGAINST_BASE_DIR="$TMP/launch-tmp" RUN_AGAINST_BASE_GRACE=1 \
  exec "$RAB" --mutants "$BM" test-toy.sh) >"$TMP/launch.out" 2>&1 &
jpid=$!
set +m
for i in $(seq 1 200); do
  case $(ps -o stat= -p "$jpid" 2>/dev/null) in '' | Z*) break ;; esac
  sleep 0.1
done
kill -KILL -- "-$jpid" 2>/dev/null
wait "$jpid"
jrc=$?
if [ -e "$TMP/launch.at" ] && [ "$jrc" -eq 143 ] && [ -z "$(ls -A "$TMP/launch-tmp")" ]; then
  ok "a TERM to the group as a plain batch starts a run ends the helper, and nothing is left: exit 143"
else
  ko "TERM as a run starts: $([ -e "$TMP/launch.at" ] || echo "never sent, ")rc=$jrc, scratch [$(ls -A "$TMP/launch-tmp")] -- $(cat "$TMP/launch.out")"
fi
worktrees_clean "after TERM as a run starts"
unset RUN_AGAINST_BASE_MEMORY
}

# ---- --revert: the head with one committed change undone (ludics-lite#765) ---------------------
section "revert" && {
# History: B0 (buggy add and mul) -> C1 (the fix: add, mul, a new extra.sh, tools.sh made
# executable) -> C2 (the cases) -> C3 (a later, independent fix to sub, a far line of lib.sh, and
# its case; docs.txt). The branch `overlap` adds C4, which rewrites C1's line of lib.sh again.
V="$TMP/rev"
g init -q "$V"
mkdir -p "$V/scripts"
cat >"$V/scripts/lib.sh" <<'EOF'
add() { echo $(($1 - $2)); }
# padding 1
# padding 2
# padding 3
# padding 4
# padding 5
sub() { echo $(($1 + $2)); }
EOF
printf '%s\n' 'mul() { echo $(($1 + $2)); }' >"$V/scripts/mul.sh"
printf '%s\n' 'echo tool' >"$V/scripts/tools.sh"
printf '%s\n' 'docs' >"$V/docs.txt"
printf '%s\n' 'notes' >"$V/notes.txt"
cat >"$V/scripts/test-v.sh" <<'EOF'
#!/usr/bin/env bash
HERE=$(cd "$(dirname "$0")" && pwd -P)
. "$HERE/lib.sh"; . "$HERE/mul.sh"
pass=0; fail=0
t() { if [ "$2" = "$3" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $1"; fi; }
t 'add 2 0' "$(add 2 0)" 2
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
EOF
chmod +x "$V/scripts/test-v.sh"
g -C "$V" add -A
g -C "$V" commit -qm B0
REV_B0=$(git -C "$V" rev-parse HEAD)
sed -i.bak 's/\$1 - \$2/$1 + $2/' "$V/scripts/lib.sh"
printf '%s\n' 'mul() { echo $(($1 * $2)); }' >"$V/scripts/mul.sh"
printf '%s\n' 'EXTRA=1' >"$V/scripts/extra.sh"
chmod +x "$V/scripts/tools.sh"
rm -f "$V/scripts/lib.sh.bak"
g -C "$V" add -A
g -C "$V" -c core.fileMode=true commit -qm C1
REV_C1=$(git -C "$V" rev-parse HEAD)
cat >"$V/scripts/test-v.sh" <<'EOF'
#!/usr/bin/env bash
HERE=$(cd "$(dirname "$0")" && pwd -P)
. "$HERE/lib.sh"; . "$HERE/mul.sh"
pass=0; fail=0
t() { if [ "$2" = "$3" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $1"; fi; }
t 'add 2 0' "$(add 2 0)" 2
t 'add 2 3' "$(add 2 3)" 5
t 'mul 2 3' "$(mul 2 3)" 6
t 'extra' "$( [ -f "$HERE/extra.sh" ] && echo y)" y
t 'tools-exec' "$( [ -x "$HERE/tools.sh" ] && echo y)" y
[ -f "$HERE/../C3" ] && t 'sub 5 2' "$(sub 5 2)" 3
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
EOF
g -C "$V" add -A
g -C "$V" commit -qm C2
sed -i.bak 's/\$1 + \$2)); }$/$1 - $2)); }/' "$V/scripts/lib.sh"
sed -i.bak '1s/\$1 - \$2/$1 + $2/' "$V/scripts/lib.sh"
rm -f "$V/scripts/lib.sh.bak"
: >"$V/C3"
printf '%s\n' 'docs, revised' >"$V/docs.txt"
g -C "$V" add -A
g -C "$V" commit -qm C3
REV_C3=$(git -C "$V" rev-parse HEAD)
g -C "$V" checkout -qb overlap
sed -i.bak '1s/.*/add() { echo $(( $1 + $2 )); }/' "$V/scripts/lib.sh"
rm -f "$V/scripts/lib.sh.bak"
g -C "$V" commit -qam C4
REV_C4=$(git -C "$V" rev-parse HEAD)
# A commit off HEAD's history, a merge, and a symlink change, each on a branch of its own.
g -C "$V" checkout -q -b side "$REV_B0"
printf '%s\n' side >"$V/side.txt"
g -C "$V" add -A
g -C "$V" commit -qm side
REV_SIDE=$(git -C "$V" rev-parse HEAD)
g -C "$V" checkout -q -b merged "$REV_C3"
g -C "$V" merge -q --no-ff -m merge side
REV_MERGE=$(git -C "$V" rev-parse HEAD)
g -C "$V" checkout -q -b withlink "$REV_C3"
ln -s lib.sh "$V/scripts/ln"
g -C "$V" add -A
g -C "$V" commit -qm link
REV_LINK=$(git -C "$V" rev-parse HEAD)
# A file one commit deletes, in a directory a later commit makes a submodule.
g -C "$V" checkout -q -b subm "$REV_C3"
mkdir -p "$V/sub"
printf '%s\n' old >"$V/sub/file"
g -C "$V" add -A
g -C "$V" commit -qm D1
g -C "$V" rm -q sub/file
g -C "$V" commit -qm D2
REV_D2=$(git -C "$V" rev-parse HEAD)
g -C "$V" update-index --add --cacheinfo "160000,$REV_C3,sub"
g -C "$V" commit -qm D3
g -C "$V" checkout -q main
# The live tree carries a staged and an unstaged edit, which the snapshot holds and no run touches
# (in a file of their own: a reverse patch's context must still match the files it reverts).
printf '%s\n' 'staged' >>"$V/notes.txt"
g -C "$V" add notes.txt
printf '%s\n' 'unstaged' >>"$V/notes.txt"
v_state() {
  printf '%s\n' "$(git -C "$V" status --porcelain)" "$(git -C "$V" diff)" "$(git -C "$V" diff --cached)" \
    "$(git -C "$V" stash list)" "$(cksum <"$V/scripts/lib.sh")" "$(cksum <"$V/notes.txt")"
}
v_before=$(v_state)
run_v() { # DIR ARGS...: the helper from DIR under the revert checkout
  local d=$1
  shift
  out=$(cd "$V/$d" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" "$@" 2>&1)
  rc=$?
}
v_clean() {
  local n left
  n=$(git -C "$V" worktree list --porcelain | grep -c '^worktree ')
  left=$(ls -A "$HTMP")
  if [ "$n" -eq 1 ] && [ -z "$left" ] && [ "$(v_state)" = "$v_before" ]; then
    ok "$1: no worktree registered, no scratch left, the live tree's files, index and stash as they were"
  else
    ko "$1: $n worktrees, scratch [$left], state changed: $( [ "$(v_state)" = "$v_before" ] && echo no || echo YES)"
  fi
}
c1=$(git -C "$V" rev-parse --short "$REV_C1")
wt_out=$(cd "$V" && scripts/test-v.sh 2>&1)
if [ $? -eq 0 ] && grep -qF '6 passed, 0 failed' <<<"$wt_out"; then
  ok "revert control: the head passes all six cases"
else
  ko "revert control: the head should pass -- $wt_out"
fi
run_v scripts test-v.sh --revert "$REV_C1" lib.sh
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && ! grep -qF 'FAIL: mul' <<<"$out" \
  && ! grep -qF 'FAIL: sub' <<<"$out" && grep -qF '5 passed, 1 failed' <<<"$out" \
  && grep -qF "run-against-base: revert: $c1 under lib.sh" <<<"$out" \
  && grep -qF 'exit 1 on the working tree' <<<"$out" \
  && grep -qF 'with uncommitted tracked edits' <<<"$out"; then
  ok "--revert C1 lib.sh: the add case goes red; C1's other file stays fixed and C3's later edit survives"
else
  ko "--revert one file: rc=$rc -- $out"
fi
run_v . scripts/test-v.sh --revert "$REV_C1" .
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && grep -qF 'FAIL: mul 2 3' <<<"$out" \
  && grep -qF 'FAIL: extra' <<<"$out" && grep -qF 'FAIL: tools-exec' <<<"$out" && ! grep -qF 'FAIL: sub' <<<"$out"; then
  ok "--revert C1 . from the root undoes the whole commit: an added file is deleted, a mode restored"
else
  ko "--revert whole commit: rc=$rc -- $out"
fi
run_v . scripts/test-v.sh --revert "$REV_C3" docs.txt
if [ "$rc" -eq 0 ] && grep -qF '6 passed, 0 failed' <<<"$out"; then
  ok "reverting an irrelevant change still passes"
else
  ko "irrelevant revert: rc=$rc -- $out"
fi
run_v . --command --revert "$REV_C1" scripts/mul.sh -- scripts/test-v.sh
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: mul 2 3' <<<"$out" && ! grep -qF 'FAIL: add' <<<"$out"; then
  ok "--revert works in command mode too"
else
  ko "--revert with --command: rc=$rc -- $out"
fi
# The order is copies, reverts, mutations: a mutation of the reverted file sees the revert (on
# C1's own lib.sh the expression would change nothing, and be refused).
run_v scripts test-v.sh --mutate lib.sh '1s/\$1 - \$2/$1 + $2/' --revert "$REV_C1" lib.sh
if [ "$rc" -eq 0 ] && grep -qF '6 passed, 0 failed' <<<"$out"; then
  ok "a mutation applies after the revert, whatever the flags' order"
else
  ko "revert then mutate: rc=$rc -- $out"
fi
run_v scripts test-v.sh --base overlap --revert "$REV_C4" lib.sh --revert "$REV_C1" lib.sh
if [ "$rc" -eq 1 ] && grep -qF 'FAIL: add 2 3' <<<"$out" && grep -qF 'exit 1 on overlap' <<<"$out"; then
  ok "with --base, two overlapping commits revert newest first"
else
  ko "newest-first reverts: rc=$rc -- $out"
fi
v_refusal() { # LABEL WANT_TEXT ARGS...
  local label=$1 want=$2
  shift 2
  run_v scripts test-v.sh "$@"
  if [ "$rc" -eq 125 ] && grep -qF -- "$want" <<<"$out" && ! grep -qF 'passed,' <<<"$out"; then
    ok "--revert refuses $label with 125, running nothing"
  else
    ko "--revert $label: rc=$rc -- $out"
  fi
}
v_refusal "a revert that a later change overlaps" 'does not apply to overlap in reverse' --base overlap --revert "$REV_C1" lib.sh
v_refusal "an unknown commit" '--revert: no such commit: nosuch' --revert nosuch lib.sh
v_refusal "a merge commit" 'is a merge commit' --revert "$REV_MERGE" .
v_refusal "a root commit" 'is a root commit' --revert "$REV_B0" lib.sh
v_refusal "a commit outside the run's history" 'is not in the history of the working tree' --revert "$REV_SIDE" .
v_refusal "a path the commit does not change" 'changes nothing under test-v.sh' --revert "$REV_C1" test-v.sh
v_refusal "a symlink change" 'changes a symlink or a submodule' --base withlink --revert "$REV_LINK" .
v_refusal "a file below a directory a later commit made a submodule" 'is below sub, a submodule in subm' --base subm --revert "$REV_D2" ../sub/file
v_refusal "a pathspec pattern (paths are literal)" 'changes nothing under' --revert "$REV_C1" '*.sh'
v_refusal "a --revert with no path" '--revert needs a commit and a path' --revert "$REV_C1"
v_clean "after --revert cases"

# A batch's --revert is the commit resolved before the first run (#779): a run that moves the ref
# it was named by changes nothing for the later ones.
g -C "$V" branch -f movable "$REV_C1"
printf '%s\n' 'docs.txt s/$/ x/' 'docs.txt s/$/ y/' >"$TMP/v-mutants"
# shellcheck disable=SC2016 # expanded by the inner sh
run_v . --command --revert movable scripts/mul.sh --mutants "$TMP/v-mutants" -- \
  sh -c 'git branch -f movable "$1" && bash scripts/test-v.sh' sh "$REV_C3"
if [ "$rc" -eq 0 ] && grep -qxF 'run-against-base: batch: [2] docs.txt: s/$/ y/: killed, exit 1, 1 red' <<<"$out" \
  && grep -qxF 'run-against-base: batch: [2]   FAIL: mul 2 3' <<<"$out"; then
  ok "a batch's --revert commit is resolved once, so moving its ref mid-batch reaches no later run"
else
  ko "batch --revert ref: rc=$rc -- $out"
fi
g -C "$V" branch -q -D movable
if [ "$(git -C "$V" worktree list --porcelain | grep -c '^worktree ')" -eq 1 ] && [ "$(v_state)" = "$v_before" ]; then
  ok "...and the revert checkout is as it was"
else
  ko "revert checkout after the batch: $(git -C "$V" worktree list; git -C "$V" status --porcelain)"
fi
}

# ---- the carried-everything warning (ludics-lite#501) ---------------------------------------------
section "carried-everything warning" && {
# A base run that carries every file the branch changes is the branch's own run, not a control.
Wr="$TMP/warn"
g init -q "$Wr"
mkdir -p "$Wr/scripts"
printf '%s\n' 'add() { echo $(($1 - $2)); }' >"$Wr/scripts/lib.sh"
printf '#!/usr/bin/env bash\necho "1 passed, 0 failed"\n' >"$Wr/scripts/test-w.sh"
chmod +x "$Wr/scripts/test-w.sh"
g -C "$Wr" add -A
g -C "$Wr" commit -qm base
g -C "$Wr" branch base
run_w() {
  out=$(cd "$Wr" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 "$RAB" "$@" 2>&1)
  rc=$?
}
printf '%s\n' '# a new case' >>"$Wr/scripts/test-w.sh"
run_w scripts/test-w.sh --base base
if [ "$rc" -eq 0 ] && grep -qF 'run-against-base: warning: every file this branch changes' <<<"$out"; then
  ok "a branch that changes only its suite is warned that the base run is its own run (exit unchanged)"
else
  ko "suite-only warning: rc=$rc -- $out"
fi
run_w scripts/test-w.sh --base base --mutate scripts/lib.sh 's/-/+/'
if [ "$rc" -eq 0 ] && ! grep -qF 'warning:' <<<"$out"; then
  ok "...and a mutant run, which is the control it should take, is not"
else
  ko "warning under --mutate: rc=$rc -- $out"
fi
printf '%s\n' '# fixed' >>"$Wr/scripts/lib.sh"
run_w scripts/test-w.sh --base base
if ! grep -qF 'warning:' <<<"$out"; then
  ok "a branch that also changes code the run does not carry is not warned"
else
  ko "warned with an uncarried change -- $out"
fi
run_w scripts/test-w.sh --base base --also scripts/lib.sh
if grep -qF 'warning:' <<<"$out"; then
  ok "...but carrying that code too is warned"
else
  ko "no warning when everything is carried -- $out"
fi
g -C "$Wr" commit -qam 'the change, committed'
printf '%s\n' 'notes' >"$Wr/notes.md"
run_w scripts/test-w.sh --base base --also scripts/lib.sh
if ! grep -qF 'warning:' <<<"$out"; then
  ok "committed changes count, and so does an untracked file the run does not carry"
else
  ko "warned despite an untracked uncarried file -- $out"
fi
rm -f "$Wr/notes.md"
run_w scripts/test-w.sh --base base --also scripts/lib.sh
if grep -qF 'warning:' <<<"$out"; then
  ok "...and without it the committed branch is warned"
else
  ko "no warning on the committed branch -- $out"
fi
}

section "this suite" && {
# ---- its own arguments, environment and end (#2183) ------------------------------------------------
run_suite() {
  out=$("$BASH" "$HERE/test-run-against-base.sh" "$@" 2>&1)
  rc=$?
}
run_suite --list
if [ "$rc" -eq 0 ] && [ "$out" = "$(printf '%s\n' "${SECTIONS[@]}")" ]; then ok "--list prints every section"; else ko "--list: rc=$rc -- $out"; fi
run_suite "base refs" --list "mutants (s"
if [ "$rc" -eq 0 ] && [ "$out" = "$(printf '%s\n' "base refs" "mutants (sed lines)" "mutants (signals)" "mutants (spec)" "mutants (spec refusals)" "mutants (side by side)")" ]; then
  ok "...and with arguments the ones that they select, each argument being a part of a name"
else
  ko "--list with arguments: rc=$rc -- $out"
fi
run_suite "base refs"
if [ "$rc" -eq 0 ] && [ "$(grep -c '^--- ' <<<"$out")" -eq 1 ] && grep -q '^--- base refs (' <<<"$out" \
  && grep -qxF 'PASS: --base fixed: the suite passes' <<<"$out" && grep -qE '^[1-9][0-9]* passed, 0 failed$' <<<"$out"; then
  ok "one section runs by itself"
else
  ko "one section: rc=$rc -- $out"
fi
# Two of the names go through --list, since a suite that took one for every section would run itself on end.
for bad in "no such section" '' $'base refs\nunknown'; do
  if [ "$bad" = "no such section" ]; then run_suite "base refs" "$bad"; else run_suite --list "$bad"; fi
  if [ "$rc" -eq 1 ] && grep -qF "no section matches: $(printf '%q' "$bad")" <<<"$out" && ! grep -qE '^(---|PASS)' <<<"$out"; then
    ok "a name that matches nothing is refused before anything runs: $(printf '%q' "$bad")"
  else
    ko "an unknown section $(printf '%q' "$bad"): rc=$rc -- $out"
  fi
done
printf 'echo loaded\n' >"$TMP/bash-env.sh"
BASH_ENV="$TMP/bash-env.sh" run_suite "base refs"
if [ "$rc" -eq 0 ] && grep -qE '^[1-9][0-9]* passed, 0 failed$' <<<"$out"; then
  ok "a BASH_ENV file that prints does not reach the cases"
else
  ko "this suite under a BASH_ENV file that prints: rc=$rc -- $out"
fi
# A TERM to the suite alone, while a helper runs a toy suite that ignores TERM. The copy is this suite's
# setup and that one run: as signal_case starts its helper, and as run_rab does. Bash 3.2 would wait for
# the second to end by itself, which this one never does.
mkdir "$TMP/stop" "$TMP/stop-tmp"
ln -s "$RAB" "$TMP/stop/run-against-base.sh"
forms=('a process group of its own')
[ "${BASH_VERSINFO[0]}" -le 3 ] || forms+=('the foreground')
for form in "${forms[@]}"; do
  {
    sed '/^# ---- the control: /,$d' "$HERE/test-run-against-base.sh"
    if [ "$form" = 'the foreground' ]; then
      printf '%s\n' 'run_rab test-toy.sh --stubborn "$STOP_PID"'
    else
      printf '%s\n' 'set -m' \
        '(cd "$R/scripts" && RUN_AGAINST_BASE_DIR="$HTMP" RUN_AGAINST_BASE_GRACE=1 exec "$RAB" test-toy.sh --stubborn "$STOP_PID") &' \
        'set +m' 'wait'
    fi
    printf '}\n'
  } >"$TMP/stop/test-run-against-base.sh"
  rm -f "$TMP/stop.pid"
  set -m
  STOP_PID="$TMP/stop.pid" TMPDIR="$TMP/stop-tmp" "$BASH" "$TMP/stop/test-run-against-base.sh" >"$TMP/stop.out" 2>&1 &
  stop_suite=$!
  set +m
  for i in $(seq 1 300); do [ -s "$TMP/stop.pid" ] && break; sleep 0.1; done
  toy=$(cat "$TMP/stop.pid" 2>/dev/null)
  helper=$([ -z "$toy" ] || ps -o ppid= -p "$toy" | tr -d ' ') # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
  kill -TERM "$stop_suite"
  for i in $(seq 1 600); do
    case $(ps -o stat= -p "$stop_suite" 2>/dev/null) in '' | Z*) break ;; esac
    sleep 0.1
  done
  left=
  for pid in "$stop_suite" $helper $toy; do
    case $(ps -o stat= -p "$pid" 2>/dev/null) in '' | Z*) ;; *) left="$left $pid" ;; esac
  done
  if [ -n "$helper" ] && [ -z "$left" ] && [ -z "$(ls -A "$TMP/stop-tmp")" ]; then
    ok "a TERM to the suite ends the helper it runs in $form, and what that one runs"
  else
    ko "TERM with a helper in $form: helper ${helper:-never started}, toy suite ${toy:-none}, still there [$left], scratch [$(ls -A "$TMP/stop-tmp")] -- $(cat "$TMP/stop.out")"
    # shellcheck disable=SC2086 # one pid per word
    [ -z "$left" ] || kill -KILL $left 2>/dev/null
  fi
  wait "$stop_suite"
done
# test-escape.sh's process outlives its parent and is in no process group of the suite, so it has to end
# with the one it watches. It must be there first: one that never started would end nothing.
rm -f "$TMP/escape.pid"
sleep 30 &
watched=$!
"$R/scripts/test-escape.sh" "$TMP/escape.pid" "$watched" >/dev/null 2>&1
epid=$(cat "$TMP/escape.pid" 2>/dev/null)
sleep 0.5
live=
[ -z "$epid" ] || live=$(ps -o stat= -p "$epid" 2>/dev/null)
kill "$watched" 2>/dev/null
wait "$watched" 2>/dev/null
for i in $(seq 1 50); do
  left=
  [ -z "$epid" ] || left=$(ps -o stat= -p "$epid" 2>/dev/null)
  case $left in '' | Z*) left='' && break ;; esac
  sleep 0.1
done
case $live in '' | Z*) live='' ;; esac
if [ -n "$live" ] && [ -z "$left" ]; then
  ok "test-escape.sh's process lives on after its parent, and ends with the process it watches"
else
  ko "test-escape.sh's process [${epid:-never started}]: ${live:-not} live while the watched one ran, ${left:-gone} after it"
  [ -z "$left" ] || kill -KILL "$epid" 2>/dev/null
fi
}

# A section that is not in the list, or that the list names and nothing below is, would not run unseen.
[ "$RAN" = "$DUE" ] || ko "the sections that ran are not the ones selected, in order: ran [$RAN], want [$DUE]"
printf '\n%s\n' "$pass passed, $fail failed"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

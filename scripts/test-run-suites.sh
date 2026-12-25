#!/usr/bin/env bash
# Exercises scripts/run-suites.sh (ludics#217): the verdict of each command, what runs at once, the
# TMPDIR and log of each, a command past its time, a signal to the runner, and the refusals. That
# `run-bash32.sh --jobs` reaches it under Bash 3.2 is scripts/test-run-bash32.sh's to show.
#
# Usage: test-run-suites.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
{
HERE=$(cd "$(dirname "$0")" && pwd -P)
RUN="$HERE/run-suites.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/test-run-suites.XXXXXX") || exit 1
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
# end_strays: the runs and waiters still going, and the processes a broken runner may leave behind.
end_strays() {
  local f
  : >"$TMP/go"
  for f in $(jobs -p); do kill -KILL "$f" 2>/dev/null; done
  # The runners first: one that lives on keeps its reader, and with it this suite's output, open.
  for f in "$TMP"/*.run "$TMP"/*.pid; do [ ! -s "$f" ] || kill -KILL "$(cat "$f")" 2>/dev/null; done
}
trap 'suite_rc=$?; end_strays; rm -rf "$TMP"; suite_foot "$suite_rc"' EXIT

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
# check <label> <detail> <command>...: the case's label is the same red and green.
check() {
  local label=$1 detail=$2
  shift 2
  if "$@"; then ok "$label"; else ko "$label: $detail"; fi
}
has() { grep -q -- "$1" <<<"$2"; }
# ended <pid>: its status in rc, or a failure when it does not end in time: a hang is no verdict.
ended() {
  local tries=0
  while kill -0 "$1" 2>/dev/null && [ "$tries" -lt 200 ]; do sleep 0.1; tries=$((tries + 1)); done
  ! kill -KILL "$1" 2>/dev/null || ko "a run did not end within 20 s"
  wait "$1" 2>/dev/null
  rc=$?
}
# arrives <pid> <file>...: each file is written, unless the process ends first or 20 s pass.
arrives() {
  local pid=$1 f tries=0
  shift
  for f in "$@"; do
    while [ ! -s "$f" ]; do
      kill -0 "$pid" 2>/dev/null && [ "$tries" -lt 200 ] || return 1
      sleep 0.1
      tries=$((tries + 1))
    done
  done
}
# holds <label> <text> <line>...: each line is a whole line of the text.
holds() {
  local label=$1 text=$2 line
  shift 2
  for line in "$@"; do
    grep -qxF -- "$line" <<<"$text" || {
      ko "$label: no line '$line' -- $text"
      return
    }
  done
  ok "$label"
}
# The runner's scratch goes here, so that what it leaves can be read.
mkdir "$TMP/tmp"
export TMPDIR="$TMP/tmp"
cd "$TMP" || exit 1
# Every run whose length is a wait goes on beside the others and is read further down.
"$RUN" --jobs 2 --timeout 1 'trap "" TERM; echo stuck; echo $$ >stuck.pid; while :; do sleep 0.2; done' \
  'sleep 300 & echo $! >left.pid; echo leaving' >slow.out 2>&1 &
slow=$!
"$RUN" --jobs 2 'echo half; echo $$ >one.pid; sleep 300' 'echo $$ >two.pid; sleep 300' ': >third' >stopped.out 2>&1 &
stopped=$!
# Two that end and leave behind what ignores TERM, and one that ignores it itself when the signal
# comes: one grace after another would take three times the 8 s, and outlast the slot's own.
stubborn='trap "" TERM; while :; do sleep 0.2; done'
"$RUN" --jobs 3 "bash -c '$stubborn' & echo \$! >s1.pid" "bash -c '$stubborn' & echo \$! >s2.pid" \
  "echo \$\$ >s3.pid; $stubborn" >grace.out 2>&1 &
grace=$!
{ arrives "$grace" s3.pid && sleep 2 && kill -TERM "$grace"; } &
# A reader that takes nothing until `go` exists, and a first command with more output than a pipe
# holds: the second is due to end all the same, at a signal in its grace, at one in plain running, and
# at its own timeout.
blocked() { # <name> <option and value>... <command>...
  local name=$1
  shift
  bash -c 'echo $$ >"$0"; exec "$@"' "$name.run" "$RUN" --jobs 2 "$@" 2>&1 |
    { for ((i = 0; i < 300; i++)); do [ ! -e go ] || break; sleep 0.1; done; cat >"$name.out"; }
}
big='printf "%1048576s\n" x'
blocked both "$big; echo \$\$ >both1.pid; $stubborn" "echo \$\$ >both2.pid; $stubborn" &
both=$!
blocked plain "$big" 'echo $$ >plain2.pid; sleep 300' &
plain=$!
blocked late --timeout 2 "$big" 'echo $$ >late2.pid; sleep 300' &
late=$!
{ arrives "$both" both.run both1.pid both2.pid && sleep 1 && kill -TERM "$(cat both.run)"; } &
{ arrives "$plain" plain.run plain2.pid && sleep 1 && kill -TERM "$(cat plain.run)"; } &
# Two that each wait for the other: they pass only side by side.
meet='touch $0; for i in {1..50}; do [ ! -e $1 ] || exit 0; sleep 0.1; done; echo "FAIL: alone"; exit 1'
"$RUN" --jobs 2 "bash -c '$meet' a1 a2" "bash -c '$meet' a2 a1" >pair.out 2>&1 &
pair=$!
"$RUN" --jobs 1 "bash -c '${meet/50/3}' b1 b2" "bash -c '${meet/50/3}' b2 b1" >single.out 2>&1 &
single=$!

# --- verdicts, one a kind -------------------------------------------------------------------------
cat >suite.sh <<'SH'
#!/usr/bin/env bash
printf '%s|' "$@"; echo
SH
chmod +x suite.sh
out=$("$RUN" --jobs 1 './suite.sh "two words" $((1 + 1))' 'echo "  FAIL: a case"; exit 3' \
  'echo first; false; echo second' 'kill -KILL $$' 'false | true' './absent.sh' 2>/dev/null)
rc=$?
check "one that fails fails the run, exit 1" "rc=$rc -- $out" [ "$rc" -eq 1 ]
summary=$(sed -n '/^===== end of \[5\] =====$/,$p' <<<"$out" | sed 's/, [0-9]*s)/)/; s/ in [0-9]*s / /')
holds "an argument is a whole command line, and those after a failure still run" "$out" 'two words|2|'
holds "a nonzero exit with a FAIL line is FAIL, with its status" "$summary" 'FAIL [1] (exit 3) echo "  FAIL: a case"; exit 3'
holds "a death under set -e is named DIED, with the last line it printed" "$summary" \
  'DIED [2] (exit 1) echo first; false; echo second: no FAIL line; its last line: first'
holds "so is one by a signal" "$summary" 'DIED [3] (exit 137) kill -KILL $$: no FAIL line; its last line: none'
holds "a failure ahead of a pipe is no pass" "$summary" 'DIED [4] (exit 1) false | true: no FAIL line; its last line: none'
check "a missing suite is named" "$summary" has '^DIED \[5\] (exit .*\./absent.sh: No such file or directory' "$summary"
holds "the count and the runner's own status close the output" "$(tail -n 2 <<<"$out" | sed 's/ in [0-9]*s / /')" \
  'FAIL: 5 of 6 did not pass (--jobs 1)' 'run-suites: exit: 1'

# --- a pass, and the TMPDIR of each ---------------------------------------------------------------
out=$("$RUN" --jobs 2 'echo "exit: 1"; echo "at $TMPDIR"; : >"$TMPDIR/a b"; : >"$TMPDIR/.c"' \
  'echo "at $TMPDIR"; read -r x || echo "stdin is empty"' 2>&1 </dev/zero)
rc=$?
check "all passing exits 0" "rc=$rc -- $out" [ "$rc" -eq 0 ]
check "its own status line is the last, below a suite's" "$out" [ "$(tail -n 1 <<<"$out")" = 'run-suites: exit: 0' ]
check "each has a TMPDIR of its own" "$out" [ "$(grep '^at /' <<<"$out" | sort -u | grep -c .)" = 2 ]
check "what one left in its TMPDIR is named" "$out" has 'left in its TMPDIR: a\\ b \.c$' "$out"
holds "stdin is /dev/null" "$out" 'stdin is empty'

# --- side by side, bounded by --jobs --------------------------------------------------------------
ended "$pair"
check "--jobs 2 runs two at once" "rc=$rc -- $(cat pair.out)" [ "$rc" -eq 0 ]
ended "$single"
out=$(cat single.out)
check "--jobs 1 starts the second only when the first has ended" "rc=$rc -- $out" \
  eval '[ "$rc" -eq 1 ] && has "^FAIL \[0\]" "$out" && has "^PASS \[1\]" "$out"'

# --- --logs ---------------------------------------------------------------------------------------
"$RUN" --jobs 2 --logs kept 'echo zero' 'echo one; exit 4' >out 2>&1
check "--logs keeps each output and exit status" "$(ls -A kept) -- $(cat out)" \
  [ "$(cat kept/0.log kept/0.rc kept/1.log kept/1.rc)" = $'zero\n0\none\n4' ]
# DIR is what was made, whatever its spelling resolves to: each of these has a neighbour to spoil.
mkdir -p far/sub near nl
ln -s far/sub link
echo mine | tee near/0.log near/0.rc nl/0.log >nl/0.rc
"$RUN" --jobs 1 --logs link/../near 'echo a' >out 2>&1
"$RUN" --jobs 1 --logs $'nl\n' 'echo b' >>out 2>&1
check "--logs writes only into the directory it made" "$(tail far/near/* near/* nl/* 2>&1) -- $(cat out)" \
  [ "$(cat far/near/0.log near/0.log near/0.rc $'nl\n/0.log' nl/0.log nl/0.rc)" = $'a\nmine\nmine\nb\nmine\nmine' ]

# --- refusals: nothing runs -----------------------------------------------------------------------
refused() {
  local label=$1 want=$2 out rc=0
  shift 2
  rm -f ran
  out=$("$RUN" "$@" 2>&1) || rc=$?
  check "$label is refused" "rc=$rc -- $out" \
    eval '[ "$rc" -eq 2 ] && [ ! -e ran ] && [ "${out%"$want; nothing was run"}" != "$out" ]'
}
refused "a run without --jobs" "--jobs N, 1 or more, is required" ': >ran'
refused "--jobs 0" "--jobs N, 1 or more, is required" --jobs 0 ': >ran'
refused "a count that is no number" "--jobs needs a whole number, got 2x" --jobs 2x ': >ran'
refused "a missing value" "--timeout needs a value" --jobs 2 --timeout
refused "an unknown option" "unknown option --job" --job 2 ': >ran'
refused "no command" "no command given" --jobs 2
refused "an empty command" "an empty command" --jobs 2 ': >ran' ' '
refused "a command that does not parse" "a command that does not parse: echo\\ \\'" --jobs 2 ': >ran' "echo '"
: >file
mkdir directory
ln -s nowhere dangling
for kind in file directory dangling absent/below; do
  refused "--logs at $kind" "--logs needs a path that does not exist yet, in a directory that does" \
    --jobs 1 --logs "$kind" ': >ran'
done

# --- past its time, and a signal to the runner ----------------------------------------------------
# gone <pid file>...: each was written, and its process is no more. A zombie is no more, for as long
# as a container's PID 1 does not reap it.
gone() {
  local f pid state
  for f in "$@"; do
    [ -s "$f" ] || return
    pid=$(cat "$f")
    state=$(ps -o stat= -p "$pid" 2>/dev/null)
    case "$state" in '' | *Z*) ;; *) return 1 ;; esac
  done
}
arrives "$stopped" one.pid two.pid
kill -TERM "$stopped"
ended "$stopped"
out=$(sed 's/, [0-9]*s)/)/' stopped.out)
check "a TERM ends what runs, starts nothing more and exits 130" "rc=$rc -- $out" \
  eval '[ "$rc" -eq 130 ] && gone one.pid two.pid && [ ! -e third ]'
holds "...and says so for each, with the output so far" "$out" half 'NOT STARTED [2] (no exit status) : >third' \
  'INTERRUPTED [0] (exit 143) echo half; echo $$ >one.pid; sleep 300' 'run-suites: exit: 130'
mkdir fakes
# The signal lands while the last log is replayed, with nothing left to end: still no pass.
printf '#!/bin/sh\n/bin/cat\nkill -TERM "$(/bin/cat last.pid)"\nsleep 0.5\n' >fakes/cat
chmod +x fakes/cat
PATH="$TMP/fakes:$PATH" bash -c 'echo $$ >last.pid; exec "$@"' x "$RUN" --jobs 1 'echo fine' >last.out 2>&1 &
ended "$!"
out=$(cat last.out)
check "a signal after the last suite passed is no pass" "rc=$rc -- $out" \
  eval '[ "$rc" -eq 130 ] && has "^PASS \[0\]" "$out" && [ "$(tail -n 1 <<<"$out")" = "run-suites: exit: 130" ]'
ended "$grace"
out=$(cat grace.out)
took=$(sed -n 's/^FAIL: a signal ended the run; .* in \([0-9]*\)s .*/\1/p' <<<"$out")
check "several groups that ignore TERM have their graces at once" "rc=$rc, ${took:-no}s -- $out" \
  eval '[ "$rc" -eq 130 ] && [ "${took:-99}" -le 14 ] && gone s1.pid s2.pid s3.pid'
ended "$slow"
out=$(cat slow.out)
check "one past --timeout that ignores TERM is killed and fails" "rc=$rc -- $out" \
  eval '[ "$rc" -eq 1 ] && has "^TIMED OUT \[0\] (exit 137, " "$out" && gone stuck.pid'
check "a process a finished one left running is ended" "$out" eval 'has "^PASS \[1\]" "$out" && gone left.pid'
# due <label> <run> <status> <verdict line's start> <pid file>...: gone while the reader still takes nothing.
due() {
  local label=$1 name=$2 want=$3 line=$4 tries=0 still=""
  shift 4
  while ! gone "$@"; do
    [ "$tries" -lt 120 ] || { still="a process still runs; "; break; }
    sleep 0.1
    tries=$((tries + 1))
  done
  [ ! -s "$name.out" ] && [ ! -e go ] || still="${still}the reader was not blocked; "
  DUE+=("$label|$name|$want|$line|$still")
}
DUE=()
due "with its reader blocked, a signal kills every group that ignores TERM" both 130 'INTERRUPTED \[1\] (exit 137, ' both1.pid both2.pid
due "with its reader blocked, a signal in plain running ends the rest" plain 130 'INTERRUPTED \[1\] (exit 143, ' plain2.pid
due "with its reader blocked, a timeout ends the one it is for" late 1 'TIMED OUT \[1\] (exit 143, ' late2.pid
: >go
for each in "${DUE[@]}"; do
  IFS='|' read -r label name want line still <<<"$each"
  [ -n "$still" ] || ended "${!name}"
  check "$label" "$still$(tail -n 4 "$name.out")" \
    eval '[ -z "$still" ] && [ "$(tail -n 1 "$name.out")" = "run-suites: exit: $want" ] && grep -q "^$line" "$name.out"'
done

left=$(ls -A "$TMP/tmp")
check "no run left its scratch behind" "$left" [ -z "$left" ]

printf '\n%d passed, %d failed\n' "$pass" "$fail"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

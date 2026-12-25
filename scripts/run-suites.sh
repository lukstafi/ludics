#!/usr/bin/env bash
# scripts/run-suites.sh: run several suites side by side, each with its own log, exit status and
# TMPDIR, and one failing status overall (ludics#217). Under Bash 3.2 it is
# `scripts/run-bash32.sh --jobs N ...`, the command `ludics.owed` prints.
#
# Usage: scripts/run-suites.sh --jobs N [--timeout SECONDS] [--logs DIR] [--] <command>...
#        scripts/run-suites.sh -h | --help
#
# Each <command> is ONE argument holding a whole shell command: a suite's path, or a quoted line
# with its arguments and environment. The rest of this shell's words are further suites, not
# arguments of the one before:
#   scripts/run-bash32.sh --jobs 3 ship-pr/scripts/test-pr-review-lib.sh \
#     'python3 issue-wave/scripts/test-fleet-execution.py' \
#     'issue-wave/scripts/test-fleet-worker.sh --jobs 2 "wave kit" board'
# One suite's shards, or one case again and again, are commands like any other. Bash expands this
# to the four parts:
#   scripts/run-bash32.sh --jobs 4 SHIP_PR_TEST_SHARD={0..3}/4' ship-pr/scripts/test-pr-review-merge.sh'
#
#   --jobs N           how many run at once; the rest wait their turn, in the order given
#   --timeout SECONDS  a command still running after this long is ended and fails (default 3600, 0: never)
#   --logs DIR         keep each command's output in DIR/<n>.log and its exit status in DIR/<n>.rc
#
# Each command runs from the current directory as `bash -eo pipefail -c <command>`, with stdin at
# /dev/null, in a process group of its own. When it ends, its whole output is printed under a line
# with its verdict, and what it left running or in its TMPDIR is removed. A failure stops nothing.
# At the end come one line for each command, in the order given, a PASS or FAIL line, and
# `run-suites: exit: <status>`, which `execution conclude --from-bg-run` reads: a suite's own output
# may hold such a line of a run it meant to fail. The verdicts:
#   PASS  it exited 0. What that is worth is the suite's own affair (ludics#925).
#   FAIL  it exited nonzero, and a line of its output starts, after blanks, with FAIL, ERROR or `not ok`.
#   DIED  it exited nonzero and no such line says why: `set -e`, a signal, a missing file. Its last line of
#         output is repeated.
#   TIMED OUT, INTERRUPTED, NOT STARTED: the last two when INT, TERM or HUP ends this run.
#
# Exit status: 0 when all passed; 1 when any did not; 130 after a signal; 2 for a refusal, before
# anything runs: usage, a command that is empty or does not parse, a DIR that cannot be made.
#
# Boundary:
#   - Writes: its own scratch directory, removed at the end, and DIR. DIR must not exist yet. Any
#     path that does (a file, a directory even if empty, a symlink even if dangling) is refused.
#   - Ends a command's process group only: TERM, then KILL after GRACE seconds. A process that left the
#     group (setsid, a `set -m` job) is the suite's to end, and a KILL of this run ends nothing.
#   - --timeout is a guard against a stall, not a limit: it is read between other commands' cleanups,
#     each up to GRACE seconds, and a command that ends before it is read keeps its own verdict.
#   - Commands given together must be able to run together. It isolates TMPDIR and nothing else.

set -uo pipefail

# One brace group, so an edit to this file during a run cannot resume the shell at a shifted offset
# (scripts/check-parse-guards.sh says how).
{
refuse() {
  printf 'run-suites.sh: %s; nothing was run\n' "$1" >&2
  exit 2
}
usage() { awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; }
number() {
  case "$2" in
  '' | *[!0-9]* | 0?* | ????????*) refuse "$1 needs a whole number, got $(printf '%q' "$2")" ;;
  esac
}

GRACE=8 # inside FLEET_RUNNER_GRACE's default 10 (graces.py), and past the launcher suite's own 5
JOBS=0 TIMEOUT=3600 LOGS=""
while [ "$#" -gt 0 ]; do
  case "$1" in
  -h | --help)
    usage
    exit 0
    ;;
  --jobs | --timeout | --logs)
    [ "$#" -ge 2 ] || refuse "$1 needs a value"
    case "$1" in
    --jobs) number "$1" "$2" && JOBS=$2 ;;
    --timeout) number "$1" "$2" && TIMEOUT=$2 ;;
    --logs) LOGS=$2 && [ -n "$LOGS" ] || refuse "--logs needs a directory" ;;
    esac
    shift 2
    ;;
  --)
    shift
    break
    ;;
  -*) refuse "unknown option $(printf '%q' "$1")" ;;
  *) break ;;
  esac
done
[ "$JOBS" -gt 0 ] || refuse "--jobs N, 1 or more, is required"
[ "$#" -gt 0 ] || refuse "no command given"
COMMANDS=("$@")
for command in "$@"; do
  case "$command" in *[![:space:]]*) ;; *) refuse "an empty command" ;; esac
  bash -n -c "$command" 2>/dev/null || refuse "a command that does not parse: $(printf '%q' "$command")"
done

SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/run-suites.XXXXXX") || refuse "no scratch directory"
SCRATCH=$(CDPATH= cd "$SCRATCH" && pwd -P) || refuse "no scratch directory"
trap 'rm -rf "${SCRATCH:?}"' EXIT
if [ -n "$LOGS" ]; then
  # mkdir-not-a-claim: it refuses what is there already, and nothing here relies on being alone in DIR
  mkdir -- "$LOGS" || refuse "--logs needs a path that does not exist yet, in a directory that does"
  LOGS=$(CDPATH= cd -- "$LOGS" && pwd -P) || refuse "cannot enter the --logs directory"
else
  LOGS="$SCRATCH/logs"
  mkdir -p "$LOGS" || refuse "no log directory"
fi

# Indexed by a command's place in COMMANDS; PIDS holds the running ones only.
PIDS=() STARTED=() RESULTS=()
NEXT=0 FAILED=0
# Only a flag: an exit from inside the trap could fall between a spawn and its entry in PIDS.
STOP=""
trap 'STOP=1' INT TERM HUP

start() {
  local n=$1 pid=""
  mkdir -p "$SCRATCH/$n" || return
  # Job control for the spawn alone gives the command a process group of its own. The redirections
  # stand around the fork, so what bash says while forking goes to the log too (ludics#780).
  set -m
  { TMPDIR="$SCRATCH/$n" bash -eo pipefail -c "${COMMANDS[$n]}" & pid=$!; } >"$LOGS/$n.log" 2>&1 </dev/null
  set +m
  [ -n "$pid" ] || return
  PIDS[$n]=$pid
  STARTED[$n]=$SECONDS
}

# A stopped command (one that read the terminal) is not running, and a `wait` for it would not return.
alive() {
  case "
$(jobs -pr; jobs -ps)
" in *"
$1
"*) ;; *) return 1 ;; esac
}

# end_groups <pid>...: what is left of each group, all inside one GRACE.
end_groups() {
  local pid left tries=0
  for pid in "$@"; do kill -TERM -- "-$pid" 2>/dev/null; done
  while [ "$tries" -lt $((GRACE * 5)) ]; do
    left=""
    for pid in "$@"; do ! kill -0 -- "-$pid" 2>/dev/null || left=1; done
    [ -n "$left" ] || return 0
    sleep 0.2
    tries=$((tries + 1))
  done
  for pid in "$@"; do kill -KILL -- "-$pid" 2>/dev/null; done
}

# finish <n> [verdict]: the command's process has ended, or was ended for the verdict given.
finish() {
  local n=$1 verdict=${2:-} why="" rc=0 file left=""
  { wait "${PIDS[$n]}"; } 2>/dev/null || rc=$?
  end_groups "${PIDS[$n]}"
  unset "PIDS[$n]"
  printf '%s\n' "$rc" >"$LOGS/$n.rc"
  if [ -n "$verdict" ]; then
    :
  elif [ "$rc" -eq 0 ]; then
    verdict=PASS
  elif grep -Eq '^[[:space:]]*(FAIL|ERROR|not ok)' "$LOGS/$n.log"; then
    verdict=FAIL
  else
    verdict=DIED
    why=": no FAIL line; its last line: $(awk 'NF { last = $0 } END { print (last == "" ? "none" : last) }' "$LOGS/$n.log")"
  fi
  for file in "$SCRATCH/$n"/* "$SCRATCH/$n"/.[!.]*; do
    [ ! -e "$file" ] && [ ! -L "$file" ] || left="$left $(printf '%q' "${file##*/}")"
  done
  rm -rf "${SCRATCH:?}/$n"
  record "$n" "$verdict" "exit $rc, $((SECONDS - STARTED[n]))s" "$why${left:+; left in its TMPDIR:$left}"
  printf '===== %s =====\n' "${RESULTS[$n]}"
  cat "$LOGS/$n.log"
  printf '===== end of [%s] =====\n\n' "$n"
}
record() {
  RESULTS[$1]="$2 [$1] ($3) ${COMMANDS[$1]}$4"
  [ "$2" = PASS ] || FAILED=$((FAILED + 1))
}

SECONDS=0
while :; do
  # Read once a pass: a signal that lands inside the pass must not let `finish` wait for a command
  # whose group was not ended.
  stopping=$STOP
  [ -z "$stopping" ] || [ "${#PIDS[@]}" -eq 0 ] || end_groups "${PIDS[@]}"
  for n in ${PIDS[@]+"${!PIDS[@]}"}; do
    if [ -n "$stopping" ]; then
      finish "$n" INTERRUPTED
    elif ! alive "${PIDS[$n]}"; then
      finish "$n"
    elif [ "$TIMEOUT" -gt 0 ] && [ $((SECONDS - STARTED[n])) -ge "$TIMEOUT" ]; then
      end_groups "${PIDS[$n]}"
      finish "$n" "TIMED OUT"
    fi
  done
  while [ -z "$STOP" ] && [ "$NEXT" -lt "${#COMMANDS[@]}" ] && [ "${#PIDS[@]}" -lt "$JOBS" ]; do
    start "$NEXT" || record "$NEXT" "NOT STARTED" "no exit status" ""
    NEXT=$((NEXT + 1))
  done
  [ "${#PIDS[@]}" -gt 0 ] || break
  sleep 0.2
done
while [ "$NEXT" -lt "${#COMMANDS[@]}" ]; do
  record "$NEXT" "NOT STARTED" "no exit status" ""
  NEXT=$((NEXT + 1))
done

for n in "${!RESULTS[@]}"; do printf '%s\n' "${RESULTS[$n]}"; done
if [ "$FAILED" -eq 0 ]; then
  rc=0
  printf 'PASS: all %s passed in %ss (--jobs %s)\n' "${#COMMANDS[@]}" "$SECONDS" "$JOBS"
else
  rc=1
  [ -z "$STOP" ] || rc=130
  printf 'FAIL: %s of %s did not pass in %ss (--jobs %s)\n' "$FAILED" "${#COMMANDS[@]}" "$SECONDS" "$JOBS"
fi
printf 'run-suites: exit: %s\n' "$rc"
exit "$rc"
}

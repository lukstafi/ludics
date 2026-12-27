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
# /dev/null, in a process group of its own. When it ends, what it left running is ended too. A failure
# stops nothing.
#
# NOTHING IS PRINTED UNTIL ALL HAVE ENDED: the silence is no hang, and --logs DIR shows each output as
# it is written. Then come, in the order given, each command's whole output under a line with its
# verdict; one line for each command; a PASS or FAIL line; and `run-suites: exit: <status>`, which
# `execution conclude --from-bg-run` reads: a suite's own output may hold such a line of a run it
# meant to fail. The verdicts:
#   PASS  it exited 0. What that is worth is the suite's own affair (ludics#925).
#   FAIL  it exited nonzero, and a line of its output starts, after blanks, with FAIL, ERROR or `not ok`.
#   DIED  it exited nonzero and no such line says why: `set -e`, a signal, a missing file. Its last line of
#         output is repeated.
#   TIMED OUT, INTERRUPTED, NOT STARTED: the last two when INT, TERM or HUP ends this run.
#
# Exit status: 0 when all passed; 1 when any did not; 130 after a signal, even when all had passed;
# 2 for a refusal, before anything runs: usage, a command that is empty or does not parse, a DIR that
# cannot be made.
#
# Boundary:
#   - Writes: its own scratch directory, removed at the end, and DIR. DIR must not exist yet. Any
#     path that does (a file, a directory even if empty, a symlink even if dangling) is refused.
#   - Ends a command's process group only: TERM, then KILL after GRACE seconds. A process that left the
#     group (setsid, a `set -m` job) is the suite's to end, and a KILL of this run ends nothing.
#   - While a command runs, this one only starts, signals and collects: a reader that stops reading, or
#     a TMPDIR slow to remove, must not hold up the end of another group past the caller's own KILL.
#     So every TMPDIR stays until all have ended.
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
  # Used as spelled from here on (this shell stays where it is): resolving it could name another
  # directory, through a `..` after a symlink or a newline at its end.
  # mkdir-not-a-claim: it refuses what is there already, and nothing here relies on being alone in DIR
  mkdir -- "$LOGS" || refuse "--logs needs a path that does not exist yet, in a directory that does"
else
  LOGS="$SCRATCH/logs"
  mkdir -p "$LOGS" || refuse "no log directory"
fi

# Indexed by a command's place in COMMANDS; PIDS holds the running ones only, STATUS those that ended.
PIDS=() STARTED=() KILL_AT=() ENDED_AS=() TOOK=() STATUS=() RESULTS=()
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

# end <n> [verdict]: TERM what is left of the group, and set when what still runs then gets KILL.
end() {
  ENDED_AS[$1]=${2:-}
  TOOK[$1]=$((SECONDS - STARTED[$1]))
  KILL_AT[$1]=$((SECONDS + GRACE))
  kill -TERM -- "-${PIDS[$1]}" 2>/dev/null
}

# collect <n>: only for a command whose own process has ended, so the wait returns at once.
collect() {
  local rc=0
  wait "${PIDS[$1]}" || rc=$?
  unset "PIDS[$1]"
  STATUS[$1]=$rc
  printf '%s\n' "$rc" >"$LOGS/$1.rc"
}

# supervise: every command from its start to its status. It prints nothing and reads no output: what
# stands in this loop can hold up the end of a group.
supervise() {
  local n
  while :; do
    for n in ${PIDS[@]+"${!PIDS[@]}"}; do
      if [ -n "${KILL_AT[$n]:-}" ]; then
        # A zombie that no PID 1 reaps answers too, which costs the grace and changes no verdict.
        if ! kill -0 -- "-${PIDS[$n]}" 2>/dev/null; then
          collect "$n"
        elif [ "$SECONDS" -ge "${KILL_AT[$n]}" ]; then
          kill -KILL -- "-${PIDS[$n]}" 2>/dev/null
          alive "${PIDS[$n]}" || collect "$n"
        fi
      elif ! alive "${PIDS[$n]}"; then
        end "$n"
      elif [ -n "$STOP" ]; then
        end "$n" INTERRUPTED
      elif [ "$TIMEOUT" -gt 0 ] && [ $((SECONDS - STARTED[n])) -ge "$TIMEOUT" ]; then
        end "$n" "TIMED OUT"
      fi
    done
    while [ -z "$STOP" ] && [ "$NEXT" -lt "${#COMMANDS[@]}" ] && [ "${#PIDS[@]}" -lt "$JOBS" ]; do
      start "$NEXT"
      NEXT=$((NEXT + 1))
    done
    [ "${#PIDS[@]}" -gt 0 ] || return 0
    sleep 0.2
  done
}

# report <n>: its verdict and output, and its TMPDIR read and removed.
report() {
  local n=$1 verdict=${ENDED_AS[$1]:-} why="" file left=""
  if [ -z "${STATUS[$n]:-}" ]; then
    RESULTS[$n]="NOT STARTED [$n] (no exit status) ${COMMANDS[$n]}"
    FAILED=$((FAILED + 1))
    return
  fi
  if [ -n "$verdict" ]; then
    :
  elif [ "${STATUS[$n]}" -eq 0 ]; then
    verdict=PASS
  elif grep -Eq '^[[:space:]]*(FAIL|ERROR|not ok)' <"$LOGS/$n.log"; then
    verdict=FAIL
  else
    verdict=DIED
    why=": no FAIL line; its last line: $(awk 'NF { last = $0 } END { print (last == "" ? "none" : last) }' <"$LOGS/$n.log")"
  fi
  [ "$verdict" = PASS ] || FAILED=$((FAILED + 1))
  for file in "$SCRATCH/$n"/* "$SCRATCH/$n"/.[!.]*; do
    [ ! -e "$file" ] && [ ! -L "$file" ] || left="$left $(printf '%q' "${file##*/}")"
  done
  rm -rf "${SCRATCH:?}/$n"
  RESULTS[$n]="$verdict [$n] (exit ${STATUS[$n]}, ${TOOK[$n]}s) ${COMMANDS[$n]}$why${left:+; left in its TMPDIR:$left}"
  printf '===== %s =====\n' "${RESULTS[$n]}"
  cat <"$LOGS/$n.log"
  printf '===== end of [%s] =====\n\n' "$n"
}

SECONDS=0
# What bash and mkdir say meanwhile (a job killed, a full disk) waits in a file as well.
supervise 2>"$SCRATCH/said"
cat <"$SCRATCH/said" >&2
for n in "${!COMMANDS[@]}"; do report "$n"; done

trap '' INT TERM HUP # the verdict is decided here, and nothing may part it from the exit status
for n in "${!RESULTS[@]}"; do printf '%s\n' "${RESULTS[$n]}"; done
if [ -n "$STOP" ]; then
  rc=130
  printf 'FAIL: a signal ended the run; %s of %s did not pass in %ss (--jobs %s)\n' "$FAILED" "${#COMMANDS[@]}" "$SECONDS" "$JOBS"
elif [ "$FAILED" -gt 0 ]; then
  rc=1
  printf 'FAIL: %s of %s did not pass in %ss (--jobs %s)\n' "$FAILED" "${#COMMANDS[@]}" "$SECONDS" "$JOBS"
else
  rc=0
  printf 'PASS: all %s passed in %ss (--jobs %s)\n' "${#COMMANDS[@]}" "$SECONDS" "$JOBS"
fi
printf 'run-suites: exit: %s\n' "$rc"
exit "$rc"
exit "$?"
}

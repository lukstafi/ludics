#!/usr/bin/env bash
# Exercises fleet-worker.sh against the local box with shim `claude`/`codex` CLIs on PATH -- no
# model calls, no network, no ssh. Every case runs in a scratch HOME with its own tmux socket and
# state dir, so it is safe beside real workers. The far-side script is the same for local and
# remote boxes, so what passes here is what runs over ssh; only the transport is untested.
#
# Usage: test-fleet-worker.sh [section ...] (exit 0 all pass, 1 otherwise; skips with a notice
#                                          when tmux is not installed, which is the CI runner's
#                                          state unless the workflow installs it)
#        test-fleet-worker.sh --jobs N [section ...]  (up to N concurrent local parts)
#        test-fleet-worker.sh --shard I/N  (part I, 0-based, of N contiguous parts; see below)
#        test-fleet-worker.sh --sections-calling <verb> [action [--mode]]
#          lexical listing only; closed reader boundary: lib/ludics/fleetworker/suitecalls.py
#        test-fleet-worker.sh --list [...]  (the section names the same arguments would run)
#
# With no arguments every section runs; each argument selects every section whose name contains
# it, so a prefix or any distinctive substring will do. An argument matching no section is refused
# before anything runs. The setup the sections share -- the shim CLIs, the scratch skills checkout,
# the scratch project repo -- runs whatever is selected, and a section that needs more than that
# (the coordinator lease, a finished worker) takes it explicitly, so any section runs on its own.
#
# --jobs accepts only local section selectors. The list of sections that must run alone
# is empty. Each part writes stdout and stderr to one new regular file in a private
# mktemp directory. There are no caller-supplied log paths or pre-existing destinations.
# The parent waits for all parts and forwards interruptions to their supervisors.
#
# `--shard I/N` is how CI splits the suite across a matrix (ludics#974): the sections are cut into N
# contiguous parts at the exact section names in FLEET_WORKER_TEST_CUTS ('|'-separated, N-1 of
# them), and the run takes part I. A workflow passes `${{ strategy.job-index }}/${{
# strategy.job-total }}`, so a matrix that lost a row no longer matches its cut list and is refused,
# and a new section lands in whichever part its place in SECTIONS puts it. The cut list is the
# workflow's (it is balanced on that runner's measured section times); shard_select states what
# it refuses.
#
# Each section prints its elapsed time when it ends, and a run that blocks fails by name: a section
# (or the setup between two) still running after FLEET_WORKER_TEST_SECTION_TIMEOUT seconds (default
# 600; 0 or off disables the watchdog) is reported, and the run's process group stopped. See the
# section watchdog below. The default was sized on the slowest section measured: `unstick`, 350 s on
# GitHub's macOS runner, 240 s on its Ubuntu one and on a loaded mac-studio (ludics-lite#640's
# follow-up). When `unstick` reached 540 s on macOS it was split in two (ludics#1439): a section
# that nears the default is split, not given a longer bound. A CI job with a tighter cap sets its
# own bound in its workflow.

set -uo pipefail
# No `... | grep -q` under that pipefail: grep exits on its first match and the writer takes
# SIGPIPE, so the pipeline reads 141 -- a refusal message long enough for two writes turned the
# ownership-race assertion into a flake (the gh-ocannl-949 mechanism). Matches read from files or
# here-strings, which bash backs with a file.

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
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
HERE=$(cd "$(dirname "$0")" && pwd)
FW="$HERE/fleet-worker.sh"
if [ "${1:-}" = --sections-calling ]; then
  shift
  exec "$HERE/../../scripts/py" -m ludics.fleetworker.suitecalls "$0" "$@"
fi

# --- section selection ------------------------------------------------------------------------
# The `--- name` headers below, in the order they run. Arguments are matched against these, and a
# selected run still runs the sections in file order: each reads what the ones above it left.
SECTIONS=(
  "the real checkout under the README's install loops"
  "base gate"
  "coordinator lease"
  "preflight (probes, reach, slots and box tools)"
  "preflight (GitHub and git credentials)"
  "preflight (CLI probes, served checkout and skill links)"
  "preflight (tmux server environment)"
  "load"
  "launch / attach / status / log with a project repo and --repo/--branch"
  "failure verdicts"
  "unstick"
  "unstick (locks, ownership and retries)"
  "codex workers"
  "gemini workers"
  "log --last-result (fixture streams)"
  "halt"
  "board"
  "execution run and conclude --from-run"
  "execution conclude --from-bg-run"
  "execution tip-run"
  "execution revisions resolve"
  "execution assign"
  "execution windows-witness"
  "execution conclude --standing-handback"
  "execution leg"
  "execution leg (pins, files, slot plan)"
  "execution leg (reports, owed record, failing lines)"
  "execution leg (under bg-run, over ssh, stops, holds)"
  "execution leg (windows, floor, close-out)"
  "execution leg (gate)"
  "prs (the supervision read)"
  "last-pushed"
  "sibling-scan (a new scan on the open sibling heads)"
  "refresh (execution-only boxes)"
  "execution slot pipeline warning"
  "execution slot"
  "execution slot (sleep guard, holds, windows, groups)"
  "fixture copy"
  "wave kit"
  "wave kit (queue waits, lease loss, deliveries)"
  "usage"
  "section call listing"
  "shard selection"
  "section leftover check"
  "section watchdog"
)

usage() {
  cat <<'USAGE'
usage: test-fleet-worker.sh [--list] [[--jobs N] [section ...] | --shard I/N]
       test-fleet-worker.sh --sections-calling <verb> [action [--mode]]

--sections-calling lists lexical calls without running fixtures. Its closed reader
boundary is in lib/ludics/fleetworker/suitecalls.py; no match exits 1 with a warning.

With no arguments every section runs. Each argument selects every section whose
name contains it, so a prefix or any distinctive substring ("coord", "unstick",
"status") will do; --list prints the names the same arguments would run. An
argument matching no section is refused before anything runs.

--shard I/N runs part I (0-based) of N contiguous parts of the section list, cut
at the exact section names in FLEET_WORKER_TEST_CUTS ('|'-separated, N-1 of
them). A cut list that does not make N non-empty parts is refused.

--jobs N splits the selection among up to N concurrent processes in one slot.
Each has its own watchdog and prints one complete log. Any failed part fails
the run. The default is sequential. --list still prints the selection in file order.

Within each part, sections run in file order after their shared setup: the shim
CLIs, the scratch skills checkout and the scratch project repo. A section that
needs more than that -- the coordinator lease, a finished worker to read -- takes
it itself, so any section stands on its own.

Each section prints its elapsed time. One still running after
FLEET_WORKER_TEST_SECTION_TIMEOUT seconds (default 600; 0 or off disables this)
fails the run by its name, and the run's processes are stopped.
USAGE
}

NAMED=0
SELECTED=()
# select_section <name>: add it once. Two arguments can match the same section (`coord lease` both
# name the lease section), and a section running twice would assert against its own leftovers.
select_section() {
  local s
  for s in ${SELECTED[@]+"${SELECTED[@]}"}; do [ "$s" = "$1" ] && return 0; done
  SELECTED+=("$1")
}
# shard_refuse <message>: a --shard that cannot be cut, refused before anything runs.
shard_refuse() {
  printf '%s\n' "FAIL: --shard: $1" >&2
  printf '%s\n' "run with --list to see the ${#SECTIONS[@]} section names" >&2
  exit 1
}
# shard_select <I/N>: select part I (0-based, as GitHub's strategy.job-index) of N contiguous parts
# of SECTIONS, cut at the exact section names in FLEET_WORKER_TEST_CUTS ('|'-separated, in SECTIONS
# order; each cut is the first section of the part after it). Complete by construction: the parts
# of one cut list are every section once, so a section added anywhere lands in some part. What can
# drop one is refused: N other than the cuts plus one (a matrix that lost a row, passed as
# strategy.job-total), a cut that is not a section's exact name (a renamed section), cuts out of
# order or repeated, or at the first section (an empty part, which would pass green running
# nothing), and I outside 0..N-1. Boundary: this reads the cut list and SECTIONS, nothing else -- it
# cannot see whether a workflow passes job-index/job-total; that is the run line's shape.
shard_select() {
  local spec=$1 i n c k s at prev=0 lo=0 hi=${#SECTIONS[@]} cuts=()
  case "$spec" in
    [0-9]*/[0-9]*) i=${spec%%/*} n=${spec#*/} ;;
    *) shard_refuse "want I/N (part I of N, 0-based), got $(printf '%q' "$spec")" ;;
  esac
  case "$i$n" in *[!0-9]*) shard_refuse "want I/N (part I of N, 0-based), got $(printf '%q' "$spec")" ;; esac
  i=$((10#$i)) n=$((10#$n))
  [ "$n" -ge 1 ] && [ "$i" -lt "$n" ] || shard_refuse "part $i of $n does not exist (parts are 0..$((n - 1)))"
  [ -z "${FLEET_WORKER_TEST_CUTS:-}" ] || IFS='|' read -r -a cuts <<<"$FLEET_WORKER_TEST_CUTS"
  [ "${#cuts[@]}" -eq $((n - 1)) ] ||
    shard_refuse "$n parts need $((n - 1)) cut(s) in FLEET_WORKER_TEST_CUTS, which names ${#cuts[@]}: $(printf '%q' "${FLEET_WORKER_TEST_CUTS:-}")"
  for ((k = 0; k < ${#cuts[@]}; k++)); do
    c=${cuts[$k]} at=-1
    for ((s = 0; s < ${#SECTIONS[@]}; s++)); do [ "${SECTIONS[$s]}" = "$c" ] && at=$s; done
    [ "$at" -ge 0 ] || shard_refuse "cut $(printf '%q' "$c") is not a section's exact name"
    [ "$at" -gt "$prev" ] || shard_refuse "cut $(printf '%q' "$c") leaves an empty part (cuts go in section order, once each, after the first section)"
    prev=$at
    [ "$k" -eq $((i - 1)) ] && lo=$at
    [ "$k" -eq "$i" ] && hi=$at
  done
  for ((s = lo; s < hi; s++)); do select_section "${SECTIONS[$s]}"; done
}
ARGS=("$@")   # as given, for the section watchdog's run of this file
LIST=0
SHARD=""
JOBS=""
PART=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    -h | --help) usage; exit 0 ;;
    --list) LIST=1 ;;
    --jobs)
      case "${2:-}" in
        ''|0*|*[!0-9]*) printf '%s\n' 'FAIL: --jobs needs a positive decimal integer without leading zeros' >&2; exit 1 ;;
      esac
      [ -z "$JOBS" ] || { printf '%s\n' 'FAIL: repeated --jobs' >&2; exit 1; }
      JOBS=$2; shift
      ;;
    --exact=*)
      # Private part arguments: e.g. "execution leg" is itself a substring of five peers.
      PART=1
      name=${1#--exact=}
      matched=0
      for s in "${SECTIONS[@]}"; do
        if [ "$name" = "$s" ]; then select_section "$name"; matched=1; break; fi
      done
      [ "$matched" -eq 1 ] || { printf 'FAIL: unknown section %q\n' "$name" >&2; exit 1; }
      NAMED=1
      ;;
    --shard)
      [ "$#" -ge 2 ] || shard_refuse "want I/N after it"
      SHARD=$2; shift
      ;;
    -*) echo "FAIL: unknown option: $1" >&2; usage >&2; exit 1 ;;
    *)
      matched=0
      for s in "${SECTIONS[@]}"; do
        case "$s" in *"$1"*) select_section "$s"; matched=1 ;; esac
      done
      [ "$matched" -eq 1 ] || {
        echo "FAIL: no section matches: $1" >&2
        echo "run with --list to see the ${#SECTIONS[@]} section names" >&2
        exit 1
      }
      NAMED=1
      ;;
  esac
  shift
done
if [ -n "$SHARD" ]; then
  [ -z "$JOBS" ] || shard_refuse "cannot combine with --jobs"
  [ "$NAMED" -eq 0 ] || shard_refuse "it selects its own sections, so it takes no section arguments"
  shard_select "$SHARD"
  NAMED=1
fi
if [ "$LIST" -eq 1 ] || [ -n "$JOBS" ]; then
  # Resolve overlapping selectors once, in file order, before balancing.
  ordered=()
  for s in "${SECTIONS[@]}"; do
    keep=$((1 - NAMED))
    for t in ${SELECTED[@]+"${SELECTED[@]}"}; do [ "$t" = "$s" ] && keep=1; done
    [ "$keep" -eq 0 ] || ordered+=("$s")
  done
  if [ "$LIST" -eq 1 ]; then printf '%s\n' "${ordered[@]}"; exit 0; fi
fi
SECTION_TIMEOUT=${FLEET_WORKER_TEST_SECTION_TIMEOUT:-600}
case "$SECTION_TIMEOUT" in
  off) SECTION_TIMEOUT=0 ;;
  '' | *[!0-9]*)
    printf '%s\n' "FAIL: FLEET_WORKER_TEST_SECTION_TIMEOUT must be a number of seconds, 0, or off, got $(printf '%q' "$SECTION_TIMEOUT")" >&2
    exit 1
    ;;
  *) SECTION_TIMEOUT=$((10#$SECTION_TIMEOUT)) ;;
esac

CURRENT_SECTION=""   # the selected section running now, for section_left
SECTION_STARTED=0    # ...and $SECONDS when it started
SECTION_LEAKED=""    # newline-delimited request_ids already blamed on an earlier section
# section <name>: print the header, and say whether this run includes the section. Every section
# below is `section "..." && { ... }`, so an unselected one is skipped whole.
section() {
  local s found=0
  section_left
  [ "$NAMED" -eq 1 ] || found=1
  for s in ${SELECTED[@]+"${SELECTED[@]}"}; do [ "$s" = "$1" ] && found=1; done
  [ "$found" -eq 1 ] || return 1
  CURRENT_SECTION="$1"
  SECTION_STARTED=$SECONDS
  watch_now "section \"$1\""
  echo "--- $1"
}

# A host without tmux or jq runs nothing here, and says so. Under GITHUB_ACTIONS=true that is a
# FAIL instead: a matrix shard on a runner that lost its tmux install would read green having run
# nothing (ludics#925).
missing_tool() {
  if [ "${GITHUB_ACTIONS:-}" = true ]; then
    echo "FAIL: $1 not installed under GITHUB_ACTIONS=true: a CI run that skips here runs nothing and would read green" >&2
    exit 1
  fi
  echo "SKIP: $1 not installed"
  exit 0
}
command -v tmux >/dev/null 2>&1 || missing_tool tmux
command -v jq >/dev/null 2>&1 || missing_tool jq

# Split before the watchdog so each fresh shell gets its own supervisor, scratch tree
# and pid-based tmux sockets. A timeout kills only that part's process group.
if [ -n "$JOBS" ]; then
  count=${#ordered[@]}
  # Cap before shell arithmetic, even for a decimal too long to fit in a shell integer.
  if [ "${#JOBS}" -gt "${#count}" ] || [ "$JOBS" -gt "$count" ]; then JOBS=$count; fi
  weights=() totals=() parts=()
  for ((i=0; i<JOBS; i++)); do totals[i]=0; done
  # Serial seconds on macbook-pro (#1898). Unmeasured sections get one typical minute.
  for name in "${ordered[@]}"; do
    case "$name" in
      "base gate") seconds=55 ;;
      "launch / attach / status / log with a project repo and --repo/--branch") seconds=89 ;;
      "board") seconds=72 ;;
      "execution run and conclude --from-run") seconds=99 ;;
      "execution conclude --from-bg-run") seconds=54 ;;
      "execution tip-run") seconds=144 ;;
      "execution revisions resolve") seconds=50 ;;
      "execution assign") seconds=71 ;;
      "execution windows-witness") seconds=33 ;;
      "execution conclude --standing-handback") seconds=95 ;;
      "execution leg") seconds=128 ;;
      "execution leg (pins, files, slot plan)") seconds=72 ;;
      "execution leg (reports, owed record, failing lines)") seconds=101 ;;
      "execution leg (under bg-run, over ssh, stops, holds)") seconds=85 ;;
      "execution leg (windows, floor, close-out)") seconds=75 ;;
      "execution leg (gate)") seconds=29 ;;
      "prs (the supervision read)") seconds=26 ;;
      "refresh (execution-only boxes)") seconds=33 ;;
      "execution slot pipeline warning") seconds=3 ;;
      "execution slot") seconds=160 ;;
      "execution slot (sleep guard, holds, windows, groups)") seconds=214 ;;
      "wave kit") seconds=192 ;;
      "wave kit (queue waits, lease loss, deliveries)") seconds=164 ;;
      *) seconds=60 ;;
    esac
    weights+=("$seconds")
  done
  # Give the longest remaining section to the lightest part. Ties keep file order.
  for ((i=0; i<count; i++)); do
    longest=0 lightest=0
    for ((j=1; j<count; j++)); do
      if (( weights[j] > weights[longest] )); then longest=$j; fi
    done
    for ((j=1; j<JOBS; j++)); do
      if (( totals[j] < totals[lightest] )); then lightest=$j; fi
    done
    parts[longest]=$lightest
    totals[lightest]=$((totals[lightest] + weights[longest]))
    weights[longest]=0
  done

  logs=$(mktemp -d "${TMPDIR:-/tmp}/fleet-worker-parts.XXXXXX") || exit 1
  logs=$(CDPATH= cd "$logs" && pwd -P) || exit 1
  pids=() pending="" result=1
  finish_parts() {
    trap '' INT TERM HUP
    local pid owner
    # A later part may have finished long before its turn to print, freeing its
    # pid for reuse. Only a supervisor still parented by this shell gets TERM.
    for pid in ${pids[@]+"${pids[@]}"}; do
      read -r owner <<<"$(ps -o ppid= -p "$pid" 2>/dev/null)"
      [ "$owner" != "$$" ] || kill -TERM "$pid" 2>/dev/null
    done
    for pid in ${pids[@]+"${pids[@]}"}; do wait "$pid" 2>/dev/null; done
    rm -r "${logs:?}"
    exit "${pending:-$result}"
  }
  trap finish_parts EXIT
  # Defer a signal between launch and recording $!, as in the section watchdog.
  trap 'pending=130' INT
  trap 'pending=143' TERM HUP
  unset TEST_FLEET_WORKER_WATCH
  for ((i=0; i<JOBS; i++)); do
    args=()
    for ((j=0; j<count; j++)); do
      if [ "${parts[j]}" -eq "$i" ]; then args+=("--exact=${ordered[j]}"); fi
    done
    "$BASH" "$0" "${args[@]}" >"$logs/$i" 2>&1 </dev/null &
    pids[i]=$!
    [ -z "$pending" ] || exit "$pending"
  done
  trap 'pending=130; exit 130' INT
  trap 'pending=143; exit 143' TERM HUP
  [ -z "$pending" ] || exit "$pending"
  failed=0
  for ((i=0; i<JOBS; i++)); do
    wait "${pids[i]}"; rc=$?
    unset 'pids[i]'
    printf '\n=== fleet part %s/%s (exit %s) ===\n' "$((i+1))" "$JOBS" "$rc" || failed=1
    cat "$logs/$i" || failed=1
    [ "$rc" -eq 0 ] || failed=1
  done
  printf '\n%s parts (%s sections) in %ss\n' "$JOBS" "$count" "$SECONDS" || failed=1
  result=$failed
  exit "$result"
fi

# --- section watchdog (ludics-lite#640) -------------------------------------------------------
# A hang used to end in the CI job's own timeout, a cancel that named nothing: three heads of #633
# lost their 20 minutes each to an orphaned `sleep` holding a worktree lock's descriptor. So the
# suite runs as the child of a supervisor -- this same file, run again with TEST_FLEET_WORKER_WATCH
# naming a directory where the child records what runs now and since when (`watch_now`: a section,
# or the setup before or between them) and where its scratch tree is -- in a process group of its
# own (`set -m`). A label past SECTION_TIMEOUT seconds fails the run by that name. The group is
# sent TERM, which runs the child's own cleanup, and KILL after WATCH_GRACE seconds for whatever
# ignores it; then the supervisor removes what a killed child's cleanup left (its tmux servers and
# scratch tree). INT, TERM and HUP to the supervisor stop the group the same way, and a group left
# running after the child exits is stopped and noted. Boundary: the supervisor stops the child's
# process group, the orphan that kept it (the #633 shape) included, and the run's own tmux servers
# and scratch tree, nothing else. A process that left the group (setsid, a `set -m` job of its own)
# is the section's to stop, as in scripts/run-against-base.sh; a KILL of the supervisor itself
# gives it no chance to act, and the child then runs on unwatched, as the suite ran before. Process
# state is read with `ps -o` (a zombie still answers kill -0; a host whose ps cannot print fields
# is refused, since every run would read as already over), or with kill -0 on the Cygwin family,
# whose ps has no -o and whose kill skips exited processes; Git for Windows ships no tmux, so
# there the suite skips above before any of this runs. Why the KILL is load-bearing: a shell with
# an EXIT trap that is blocked reading a `$(...)` whose pipe an orphan holds -- the #633 shape --
# ignores TERM (bash 3.2 retries the interrupted read), so its own cleanup never runs either.
WATCH_GRACE=5
case "$(uname -s)" in MINGW* | MSYS* | CYGWIN*) PROC_READING=kill ;; *) PROC_READING=ps ;; esac
# proc_alive <pid> / group_alive <pgid>: running, zombies excluded.
proc_alive() {
  if [ "$PROC_READING" = kill ]; then kill -0 "$1" 2>/dev/null; return; fi
  case "$(ps -o stat= -p "$1" 2>/dev/null | tr -d ' ')" in '' | Z*) return 1 ;; esac # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
}
group_alive() {
  if [ "$PROC_READING" = kill ]; then kill -0 -- "-$1" 2>/dev/null; return; fi
  ps -A -o pgid=,stat= 2>/dev/null | awk -v g="$1" '$1 == g && $2 !~ /^Z/ { f = 1 } END { exit !f }' # ps-pipe-ok: awk reads to its END; only its -v operand expands
}
# group_list <pgid>: what is running in it, one `pid elapsed command` line each; nothing where ps has
# no -o. -ww: BSD ps otherwise cuts the command at the terminal's width.
group_list() {
  [ "$PROC_READING" = ps ] || return 0
  ps -A -ww -o pgid=,stat=,pid=,etime=,command= 2>/dev/null | awk -v g="$1" '$1 == g && $2 !~ /^Z/ { sub(/^ *[0-9]+ +[^ ]+ +/, "  "); print }' # ps-pipe-ok: awk reads every line, no exit; only its -v operand expands
}
proc_pgid() {
  if [ "$PROC_READING" = kill ]; then cat "/proc/$1/pgid" 2>/dev/null; return; fi
  ps -o pgid= -p "$1" 2>/dev/null | tr -d ' ' # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
}
# stop_group <pgid>: TERM, then KILL for what is still running after the grace.
stop_group() {
  local tries=0
  kill -TERM -- "-$1" 2>/dev/null
  while group_alive "$1" && [ "$tries" -lt $((WATCH_GRACE * 5)) ]; do sleep 0.2; tries=$((tries + 1)); done
  ! group_alive "$1" || kill -KILL -- "-$1" 2>/dev/null
  return 0
}
# run_cleanup <pid> <scratch>: a run's tmux servers, named after its shell's pid, and its scratch
# tree. The servers go first: they hold sockets and cwds inside the tree. A process a section has
# stopped (SIGSTOP), named in <scratch>/stopped.pid while it is, goes too: it is in a session of its
# own, and nothing it waits for would ever end it.
run_cleanup() {
  local s
  [ ! -s "$2/stopped.pid" ] || kill -KILL "$(cat "$2/stopped.pid")" 2>/dev/null
  for s in "fwtest-$1" "fwtest-env-$1" "fwtest-none-$1"; do
    tmux -L "$s" kill-server 2>/dev/null
    rm -f "${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)/$s"
  done
  for s in "$2"/*.dmg; do
    [ ! -e "$s" ] || hdiutil detach -quiet -force "${s%.dmg}" 2>/dev/null
  done
  rm -rf "${2:?}"
}
# watch_now <label>: tell the supervisor what runs from now on (a no-op in an unwatched run).
watch_now() {
  [ -n "${TEST_FLEET_WORKER_WATCH:-}" ] || return 0
  printf '%s %s\n' "$(date +%s)" "$1" > "$TEST_FLEET_WORKER_WATCH/now.new" &&
    mv -f "$TEST_FLEET_WORKER_WATCH/now.new" "$TEST_FLEET_WORKER_WATCH/now"
}
# watch_end <status>: the supervisor's exit -- stop whatever of the run is still going, remove what
# it left, and exit.
watch_end() {
  trap '' INT TERM HUP
  [ -z "$poll" ] || kill "$poll" 2>/dev/null
  if [ -n "$child" ]; then
    group_alive "$child" && stop_group "$child"
    wait "$child" 2>/dev/null
    left=$(cat "$WATCH/tmp" 2>/dev/null) || left=""
    case "$left" in */fleet-worker-test.*) [ ! -d "$left" ] || run_cleanup "$child" "$left" ;; esac
  fi
  rm -rf "${WATCH:?}"
  exit "$1"
}
# A parallel part needs the supervisor's group cleanup on interruption even with
# its timer disabled. The parent can only signal the supervisor itself.
if [ -z "${TEST_FLEET_WORKER_WATCH:-}" ] && { [ "$SECTION_TIMEOUT" -gt 0 ] || [ "$PART" -eq 1 ]; }; then
  # A ps that cannot print fields answers empty for every process, which reads as a run already
  # over: the watchdog would stop watching at once and block on the run instead. Refused up front.
  [ "$PROC_READING" = kill ] || ps -o pgid=,stat= -p "$$" >/dev/null 2>&1 || {
    echo "FAIL: the section watchdog reads processes with ps -o, which this host's ps refuses; FLEET_WORKER_TEST_SECTION_TIMEOUT=off runs the sequential suite unwatched" >&2
    exit 1
  }
  WATCH=$(mktemp -d "${TMPDIR:-/tmp}/fleet-worker-watch.XXXXXX")
  WATCH=$(CDPATH= cd "${WATCH:?}" && pwd -P) ||
    { echo "FAIL: could not create the section watchdog's scratch directory" >&2; exit 1; }
  child="" poll="" pending=""
  # Deferred until `child` is recorded: a signal taken in between would leave the run unstopped.
  trap 'pending=130' INT
  trap 'pending=143' TERM HUP
  set -m
  TEST_FLEET_WORKER_WATCH="$WATCH" "$BASH" "$0" ${ARGS[@]+"${ARGS[@]}"} </dev/null &
  child=$!
  set +m
  trap 'watch_end 130' INT
  trap 'watch_end 143' TERM HUP
  [ -z "$pending" ] || watch_end "$pending"
  # Proven, not trusted: a child outside a group of its own could not be stopped as one, and the
  # watchdog would then report a stop that never happened (job control's setpgid races on macOS).
  [ "$(proc_pgid "$child")" = "$child" ] || ! proc_alive "$child" || {
    kill -TERM "$child" 2>/dev/null
    echo "FAIL: the section watchdog could not place the run in a process group of its own"
    watch_end 1
  }
  since=$(date +%s) label="the start-up"
  while proc_alive "$child"; do
    [ ! -f "$WATCH/now" ] || read -r since label < "$WATCH/now" || true
    if [ "$SECTION_TIMEOUT" -gt 0 ] && [ $(($(date +%s) - since)) -ge "$SECTION_TIMEOUT" ]; then
      stop_group "$child"
      wait "$child" 2>/dev/null
      echo "FAIL: $label still running after ${SECTION_TIMEOUT}s (FLEET_WORKER_TEST_SECTION_TIMEOUT; raise it on a box this slow); the run's process group was stopped"
      watch_end 1
    fi
    # Waited in the background, so a signal is taken at once rather than after the sleep.
    sleep 1 >/dev/null 2>&1 </dev/null &
    poll=$!
    wait "$poll"
    poll=""
  done
  wait "$child"
  rc=$?
  # ludics#925: a 0 counts only from a run that reached its foot, which it marks in WATCH: an
  # `exit 0` anywhere before it, the setup's included, left sections unrun.
  if [ "$rc" -eq 0 ] && [ ! -e "$WATCH/foot" ]; then
    echo "FAIL: the run exited 0 before its foot, so its sections did not all run"
    rc=1
  fi
  if group_alive "$child"; then
    echo "note: the run left processes in its process group; the section watchdog stopped them (pid, elapsed time, command):"
    group_list "$child"
  fi
  watch_end "$rc"
fi

# Each step checked: an empty TMP would resolve to the cwd, which the cleanup below removes.
TMP=$(mktemp -d "${TMPDIR:-/tmp}/fleet-worker-test.XXXXXX") || exit 1
TMP=$(CDPATH= cd "$TMP" && pwd -P) || exit 1   # canonical: macOS mktemp answers under /var, which resolves to /private/var
# kill-server leaves the socket file behind, so each run's own are removed by name (run_cleanup,
# above, beside the watchdog that also calls it): never a prefix glob, since peer sessions run this
# suite concurrently on the same box. FLEET_TMUX_SOCKET is the first of its names.
# A 0 exit counts only from the foot (SUITE_AT_FOOT, ludics#925), in an unwatched run too: a stray
# `exit 0` that leaves sections unrun fails instead of passing. Installed as soon as the scratch
# tree exists, so the setup is covered. Boundary: this shell's own exit from here on; the lines
# above run no section, and in a watched run the watchdog's foot check covers them too.
SUITE_AT_FOOT=""
cleanup() {
  local rc=$?
  run_cleanup "$$" "$TMP"
  [ "$rc" -ne 0 ] || [ -n "$SUITE_AT_FOOT" ] || {
    echo "FAIL: the suite exited 0 before its foot, so its sections did not all run" >&2
    exit 1
  }
}
trap cleanup EXIT
[ -z "${TEST_FLEET_WORKER_WATCH:-}" ] || printf '%s\n' "$TMP" > "$TEST_FLEET_WORKER_WATCH/tmp"
watch_now "the setup before the first section"
export HOME="$TMP/home"
mkdir -p "$HOME/.claude/skills" "$HOME/.codex/skills" "$HOME/.gemini/config/skills" "$TMP/bin"
# Hermetic: every ambient FLEET_* and ISSUE_WAVE_* knob is cleared before the suite sets its own. A
# fleet box's ~/.config/fleet/env.sh exports the roster and, on the hub, a slot spec: an inherited
# `mac-studio=6` beside a `testbox other` roster refused every execution case as naming a box
# outside it (ludics-lite#329), and an inherited FLEET_SLOT_STATE would point the slot cases at the
# box's real locks. By prefix, so a knob added later cannot leak either. Every case that depends on
# the roster or the slot spec sets or unsets it itself.
while IFS= read -r v; do
  case "$v" in FLEET_*|ISSUE_WAVE_*) unset "$v" ;; esac
done < <(compgen -e)
# Paths with spaces on purpose: every far-side line that forgets to quote shows up here.
export ISSUE_WAVE_STATE="$TMP/st ate"
export FLEET_TMUX_SOCKET="fwtest-$$"
export FLEET_LOCAL_BOX="testbox"
export FLEET_ANCHOR="testbox"
# The coordinator identity, pinned: without either harness session variable the script refuses to
# guess (tested below), so a test must name it, as would any coordinator whose harness supplies no
# session identity.
export FLEET_COORDINATOR="test-coordinator"
# THE FREE-SPACE FLOOR (ludics#981) is off for every leg here, whatever disk runs the suite (a CI
# runner has about 14 GB free); the cases that mean it set it.
export FLEET_LEG_MIN_FREE_GIB=0
unset CLAUDE_CODE_SESSION_ID CODEX_THREAD_ID ANTIGRAVITY_CONVERSATION_ID
# An exported GitHub token changes the preflight's credential repair text (ludics-lite#360), so the
# runner's own must not reach it.
unset GH_TOKEN GITHUB_TOKEN
SUITE_PATH="$PATH"   # as the suite found it, for the section watchdog's copy of the suite
export PATH="$TMP/bin:$PATH"
# The local tmux reference starts from the account shell's non-interactive startup file.
# Give either fleet shell the fixture tools, including in the install test's second HOME.
tmux_startup() {
  mkdir -p "$1/.config/fleet"
  printf 'export PATH=%q\n' "$PATH" > "$1/.config/fleet/env.sh"
  printf '%s\n' '. "$HOME/.config/fleet/env.sh"' > "$1/.bashrc"
  cp "$1/.bashrc" "$1/.zshenv"
}
tmux_startup "$HOME"
# `execution slot` runs its command under `execution hold`, which wraps it in systemd-inhibit when
# one resolves (ludics-lite#317). The CI runner is Ubuntu, whose real systemd-inhibit would make
# every slot case below a probe of that runner's polkit, so the suite pins it to a name that
# resolves to nothing -- the bare arm -- and the cases that exercise the inhibitor point it at a
# stub instead. caffeinate, macOS's guard where no systemd-inhibit resolves, is pinned the same
# way, or every slot case run on a Mac would take a real sleep assertion.
export FLEET_SYSTEMD_INHIBIT="fleet-test-no-systemd-inhibit" FLEET_CAFFEINATE="fleet-test-no-caffeinate"
# A scratch git identity, so worktree/commit steps work on a bare runner.
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t


# WHAT THE FIXTURE COPIES (ludics#1731) is what a section's green depends on, so only what the copy
# runs travels: the package without its unit tests, its README and prreview/mergebuild.py, and no
# shipped brief template. The one reader of each installs it: the "wave kit" sections the parts they
# render, "prs (" mergebuild.py, which `prs` alone imports. Another section that comes to import it
# fails on the missing module. The "fixture copy" section pins it.
# copy_package <lib>: this checkout's package as that lib/. What is left out is named, so a new
# module or data file travels by itself, and is never opened: a file copied and then removed was read.
copy_package() {
  local entry
  mkdir -p "$1/ludics" || return 1
  for entry in "$HERE/../../lib/ludics"/*; do
    case "${entry##*/}" in tests|README.md|__pycache__|prreview) continue ;; esac
    cp -R "$entry" "$1/ludics/" || return 1
  done
  mkdir -p "$1/ludics/prreview" || return 1
  for entry in "$HERE/../../lib/ludics/prreview"/*; do
    case "${entry##*/}" in mergebuild.py|__pycache__) continue ;; esac
    cp -R "$entry" "$1/ludics/prreview/" || return 1
  done
}
# Copy the dispatcher beside a canned base helper: no live GitHub reads, and no
# production bypass knob. The production helper's own suites pin its red diagnostics.
mkdir -p "$TMP/dispatcher/issue-wave/scripts" "$TMP/dispatcher/ship-pr/scripts" "$TMP/dispatcher/scripts"
cp "$FW" "$TMP/dispatcher/issue-wave/scripts/fleet-worker.sh"
# The standalone registry while there is one; the interpreter wrapper and the package the ported
# subcommands forward to (ludics-lite#403) travel with the dispatcher either way.
[ ! -f "$HERE/fleet-execution.py" ] || cp "$HERE/fleet-execution.py" "$TMP/dispatcher/issue-wave/scripts/fleet-execution.py"
cp "$HERE/../../scripts/py" "$TMP/dispatcher/scripts/py"
copy_package "$TMP/dispatcher/lib" || { echo "FAIL: cannot copy the package into the fixture (setup, not the launcher)" >&2; exit 1; }
cp "$HERE/bg-run.sh" "$TMP/dispatcher/issue-wave/scripts/bg-run.sh"
cp "$HERE/windows-driver.ps1" "$TMP/dispatcher/issue-wave/scripts/windows-driver.ps1"   # execution windows-witness stages it
FW="$TMP/dispatcher/issue-wave/scripts/fleet-worker.sh"
export BASE_CALL_LOG="$TMP/base-calls"
export SHIM_FW="$FW"   # the dispatcher copy, for the shim's mid-read conclusion below
cat > "$TMP/dispatcher/ship-pr/scripts/pr-review.sh" <<'EOF'
#!/usr/bin/env bash
# The call is logged with --advisory-red's file spelled FILE: the gate stages a fresh one per read
# (ludics-lite#651), and the exact call lines below pin everything else about it.
logged="" prev="" advisory_file=""
for arg in "$@"; do
  if [ "$prev" = --advisory-red ]; then advisory_file="$arg"; arg=FILE; fi
  logged="${logged:+$logged }$arg"
  prev="$arg"
done
printf '%s\n' "$logged grace=${SHIP_PR_BASE_ABSENT_GRACE:-unset} interval=${SHIP_PR_CHECKS_INTERVAL:-unset}" >> "$BASE_CALL_LOG"
# `comment <owner/name#N> --body-file <file> ...` (wave review's post): the comment's URL.
if [ "$1" = comment ]; then echo "https://github.com/${2%%#*}/pull/${2##*#}#issuecomment-1"; exit 0; fi
# `prs` reads (SHIM_PRS names a fixture directory): the open-PR list, `rounds`, `checks` and the
# head commit's date, each answered from a file there, or 3 (the API never answered) without one.
# `rounds-N` holds the count, then optionally the trailer line to print instead of the real shape
# (`-` prints none); the confirm line above the trailer (ludics#1543) is `confirms-N`'s line when
# there is one (`-` prints none), else `confirms: n=0`, or `confirms: n=unknown` with no `rounds-N`;
# `checks-N` holds the exit status, the verdict's prose, and the trailer line
# as printed (empty: none), then any lines to print after it. A wave issue's cross-reference read
# (GraphQL, ludics-lite#650's follow-up) is answered from `xref-<owner>-<name>-<N>`: its pages as
# printed, or `exit <n>` alone for that status.
if [ -n "${SHIM_PRS:-}" ]; then
  printf '%s\n' "$* threshold=${SHIP_PR_ROUND_THRESHOLD:-unset}" >> "$SHIM_PRS/calls"
  # Every retry of prs passes the polling budget (ludics#1628); `held`, when there is one, is why it stops them.
  if [ "$1" = retry ]; then
    [ "$2 $3" = "--read --budgeted" ] || exit 2
    set -- retry --read "${@:4}"
    [ ! -f "$SHIM_PRS/held" ] || { echo "retry: held: $(cat "$SHIM_PRS/held")"; exit 3; }
  fi
  if [ "$1 $3 $4" = "retry api graphql" ]; then
    xo="" xn="" xi=""
    for arg in "$@"; do
      case "$arg" in owner=*) xo=${arg#owner=} ;; name=*) xn=${arg#name=} ;; number=*) xi=${arg#number=} ;; esac
    done
    case "$*" in *closingIssuesReferences*)
      jq --argjson n "$xi" '{data: {repository: {pullRequest: (.[] | select(.number == $n) |
        {number, closingIssuesReferences: {totalCount: (.closingIssuesReferences | length),
         nodes: .closingIssuesReferences, pageInfo: {hasNextPage: false, endCursor: null}}})}}}' "$SHIM_PRS/list.json"
      exit $? ;;
    esac
    xf="$SHIM_PRS/xref-$xo-$xn-$xi"
    [ -f "$xf" ] || exit 3
    case "$(head -n 1 "$xf")" in "exit "*) exit "$(head -n 1 "$xf" | cut -c6-)" ;; esac
    cat "$xf"; exit 0
  fi
  case "$1 $3" in
    "retry pr") [ -f "$SHIM_PRS/list.json" ] || exit 3; cat "$SHIM_PRS/list.json"; exit 0 ;;
    "retry api") [ -f "$SHIM_PRS/date-${4##*/}" ] || exit 3; cat "$SHIM_PRS/date-${4##*/}"; exit 0 ;;
  esac
  case "$1" in
    rounds)
      cl="confirms: n=0"; [ -f "$SHIM_PRS/rounds-${2##*#}" ] || cl="confirms: n=unknown"
      [ -f "$SHIM_PRS/confirms-${2##*#}" ] && cl=$(cat "$SHIM_PRS/confirms-${2##*#}")
      [ -f "$SHIM_PRS/rounds-${2##*#}" ] || { echo "review rounds: UNKNOWN — fixture; this is NOT 'no rounds yet', retry"; [ "$cl" = - ] || printf '%s\n' "$cl"; echo "rounds: n=unknown threshold=off first=unknown"; exit 3; }
      { read -r cnt; read -r trailer || trailer="rounds: n=$cnt threshold=off first=0"; } < "$SHIM_PRS/rounds-${2##*#}"
      echo "review rounds with findings: $cnt (fixture); no threshold set"
      [ "$cl" = - ] || printf '%s\n' "$cl"
      [ "$trailer" = - ] || printf '%s\n' "$trailer"; exit 0 ;;
    checks)
      [ -f "$SHIM_PRS/checks-${2##*#}" ] || exit 3
      { read -r crc; read -r line; read -r trailer; } < "$SHIM_PRS/checks-${2##*#}"
      printf 'build signal %s @abcdef12: %s\n  a check line\n' "$2" "$line"
      [ -z "$trailer" ] || printf '%s\n' "$trailer"
      tail -n +4 "$SHIM_PRS/checks-${2##*#}"; exit "$crc" ;;
  esac
  exit 2
fi
# The integration records the gate stages for the checker are logged by content: the file is
# removed once the read returns (ludics-lite#401).
prev=""
records_file=""
for arg in "$@"; do
  if [ "$prev" = --integration-records ]; then
    records_file="$arg"
    sed 's/^/records: /' "$arg" >> "$BASE_CALL_LOG"
  fi
  prev="$arg"
done
if [ "$3" = retry ]; then
  [ -z "${SHIM_BASE_TIP_FAIL:-}" ] || exit 3
  ref="${6##*/}"
  tip=$(git -C "$BASE_PROJECT" rev-parse "origin/$ref") || exit 3
  if [ -n "${SHIM_MOVE_REF_AFTER_CONFIRM:-}" ]; then
    git -C "$BASE_PROJECT" update-ref "refs/remotes/origin/$ref" "$SHIM_MOVE_REF_AFTER_CONFIRM" || exit 3
  fi
  echo "${SHIM_BASE_TIP:-$tip}"
  exit 0
fi
# Fail if the dispatch contract drifts; ambient REPO must not select this read.
[ "$1" = --repo ] && [ "$2" = example/project ] && [ "$3" = base ] || exit 2
[ "${SHIP_PR_BASE_ABSENT_GRACE:-}" = 300 ] || exit 3
# Pinned, not cleared: the ceiling below is arithmetic over the grace AND this interval, so the
# gate has to put both in force rather than leave one to the checker's default (ludics-lite#175).
[ "${SHIP_PR_CHECKS_INTERVAL:-}" = 60 ] || exit 3
for knob in SHIP_PR_ADVISORY_CHECKS SHIP_PR_TEST_SOURCE_ONLY SHIP_PR_CHECKS_WAIT SHIP_PR_CHECKS_HEARTBEAT SHIP_PR_API_ATTEMPTS SHIP_PR_API_BACKOFF; do
  [ -z "${!knob}" ] || exit 3
done
# The ordinary gate's base read is the bounded --wait one: `base --wait` settles a path-filtered tip
# for the older verdict itself (ludics-lite#156), so the gate has no second, plain read to make.
# Its ceiling is DERIVED from the two knobs above — the grace plus one round of the checker's
# wait — and is checked here as that arithmetic rather than against a literal, so a gate that
# moved either knob and left the ceiling behind fails here (ludics-lite#175).
case " $* " in *" --wait=0 "*|*" --wait=$((SHIP_PR_BASE_ABSENT_GRACE + SHIP_PR_CHECKS_INTERVAL)) "*) ;; *) exit 4 ;; esac
# The driver may instead request a one-shot --wait=0 (#1154), with no observer or polling.
case " $* " in *" --wait=0 "*) case " $* " in *" --snapshot "*) ;; *) exit 4 ;; esac ;; esac
# And it opts in to the interim verdict (ludics-lite#308): a launch through a merge burst is not
# waiting for the tip's own run, so every gate read carries --interim.
case " $* " in *" --interim "*) ;; *) exit 4 ;; esac
# And it hands the checker a file for --advisory-red (ludics-lite#651), which a green fills: with
# the jobs SHIM_BASE_ADVISORY_RED names (a JSON array, as the checker writes it), `[]` when it is
# unset, and nothing at all when it is set empty (a green that never wrote the file).
[ -n "$advisory_file" ] && [ -f "$advisory_file" ] || exit 4
# SHIM_BASE_RCS: a file of exits, one per read: the read takes the first line off it, and reads
# SHIM_BASE_RC's once it is empty -- a base whose verdict changes between `gate --wait`'s reads (#872).
base_rc="${SHIM_BASE_RC:-0}"
if [ -s "${SHIM_BASE_RCS:-}" ]; then
  base_rc=$(sed -n 1p "$SHIM_BASE_RCS")
  sed 1d "$SHIM_BASE_RCS" > "$SHIM_BASE_RCS.rest" && mv "$SHIM_BASE_RCS.rest" "$SHIM_BASE_RCS" || exit 3
fi
if [ "$base_rc" = 0 ]; then printf '%s' "${SHIM_BASE_ADVISORY_RED-[]}" > "$advisory_file" || exit 3; fi
# SHIM_BASE_TOUCH: a marker this read leaves behind, so a test can change the world between the
# preflight and the launch's far side (the tmux shim's SHIM_TMUX_GENV_WHEN reads it).
[ -z "${SHIM_BASE_TOUCH:-}" ] || touch "$SHIM_BASE_TOUCH"
# SHIM_BASE_CONCLUDE: a file listing execution conclusion payloads, one per read: the read takes the
# first line off it and concludes that payload while it "waits", as an integration run finishing
# mid-gate would (ludics-lite#401, review round 6; #982: a list, since the gate reads again).
if [ -s "${SHIM_BASE_CONCLUDE:-}" ]; then
  payload=$(sed -n 1p "$SHIM_BASE_CONCLUDE")
  sed 1d "$SHIM_BASE_CONCLUDE" > "$SHIM_BASE_CONCLUDE.rest" && mv "$SHIM_BASE_CONCLUDE.rest" "$SHIM_BASE_CONCLUDE" || exit 3
  env FLEET_BOXES="testbox other" "$SHIM_FW" execution conclude "$payload" >/dev/null || exit 3
fi
# SHIM_BASE_RED_OVER: a request id; a read handed that record reads red.
if [ -n "${SHIM_BASE_RED_OVER:-}" ] && grep -q "	$SHIM_BASE_RED_OVER	" "$records_file" 2>/dev/null; then
  echo 'BASE RED'; exit 1
fi
# SHIM_BASE_HALT: a halt reason the read records while it "waits", as a coordinator halting the
# fleet during a minutes-long base read would: the gate re-reads the lease and halt after it.
[ -z "${SHIM_BASE_HALT:-}" ] || "$SHIM_FW" halt "$SHIM_BASE_HALT" >/dev/null || exit 3
if [ -n "${SHIM_BASE_REQUIRE_PREFLIGHT:-}" ] && [ ! -e "$SHIM_BASE_REQUIRE_PREFLIGHT" ]; then
  echo 'base read occurred before preflight'; exit 3
fi
echo "${SHIM_BASE_MESSAGE:-BASE GREEN example/project tested abc1234}"
exit "$base_rc"
EOF
chmod +x "$TMP/dispatcher/ship-pr/scripts/pr-review.sh"

pass=0 fail=0
ok() { pass=$((pass + 1)); echo "PASS: $*"; }
ko() { fail=$((fail + 1)); echo "FAIL: $*"; [ -z "$SECTION_ENDS" ] || exit 1; }
# A section whose body is `( ends_at_failure; ...; section_done ); section_tally $?` ends at its
# first failed case, whatever reports it (ludics#1788): its cases each read the worker the ones
# before them left. The subshell is what a helper can end with an `exit`; its counts come back
# through a file. The section passes only on the mark its last statement leaves (the rule of
# SUITE_AT_FOOT): one cut short with no failure counted, by `ko` or in $TMP/overdue, is itself one.
SECTION_ENDS=""
ends_at_failure() { SECTION_ENDS=1; rm -f "$TMP/tally" "$TMP/section-done"; trap 'echo "$pass $fail" > "$TMP/tally"' EXIT; }
section_done() { : > "$TMP/section-done"; }
section_tally() {
  local p f before=$fail
  read -r p f < "$TMP/tally" && [ -n "$f" ] && pass=$p fail=$f
  [ ! -e "$TMP/section-done" ] || return 0
  if [ "$fail" -gt "$before" ] || [ -s "$TMP/overdue" ]; then echo "section \"$CURRENT_SECTION\" ended at its first failed case"
  else ko "section \"$CURRENT_SECTION\" left before its last case (exit $1), so its cases did not all run"; fi
  # What it left would fail the sections after it: live workers own the project worktree, which may
  # be moved aside, and a second coordinator may hold the lease.
  "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" kill-server 2>/dev/null
  [ ! -d "$proj.moved" ] || mv "$proj.moved" "$proj"
  env FLEET_COORDINATOR=wave-two "$FW" release >/dev/null 2>&1 || :
}
# expect <label> <want-rc> <want-substring> -- <cmd...>; captures output for later assertions in $out.
expect() {
  local label="$1" want_rc="$2" want="$3"; shift 3; [ "$1" = -- ] && shift
  out=$("$@" 2>&1); rc=$?
  if [ "$rc" -eq "$want_rc" ] && grep -q -- "$want" <<<"$out"; then ok "$label"
  else ko "$label (rc=$rc want $want_rc; want /$want/) -- $out"; fi
}
# gone_stderr <n> <command>...: run it with a stderr whose reader goes away after <n> lines (ludics#1528),
# its own status passed on (a signal's as 128 and its number). <n> counts the lines the command writes
# before it has done anything: one of those lost ends it, rightly, with nothing done.
gone_stderr() {
  python3 -c 'import os, subprocess, sys
r, w = os.pipe()
if sys.argv[1] == "0": os.close(r)
proc = subprocess.Popen(sys.argv[2:], stderr=w)
os.close(w)
left = int(sys.argv[1])
if left:
    while left and (byte := os.read(r, 1)): left -= byte == b"\n"
    os.close(r)
rc = proc.wait()
sys.exit(rc if rc >= 0 else 128 - rc)' "$@"
}
# fixture_done <id>: conclude a fixture reservation nothing ran under, so its box is free for the
# cases after it. The one helper every section concludes its fixtures through.
fixture_done() {
  jq -n --arg id "$1" '{request_id:$id, verdict:"not-launched", log:"/dev/null", evidence:"fixture: nothing ran"}' > "$TMP/done-$1.json"
  env FLEET_BOXES="testbox other" "$FW" execution conclude "$TMP/done-$1.json" >/dev/null || ko "could not conclude $1 (setup)"
}
# small_volume <dir>: make <dir> a parent for run directories that a batch can fill (ludics#1926): on
# macOS the mount of a 4 MB disk image (run_cleanup detaches one a section leaves), elsewhere, where
# a mount needs root, a plain directory, which FILL_RUN_DIR makes unwritable instead; LOST_WHY is what
# the wait then says. FILL_RUN_DIR never fills the box's own volume: it writes only beside the marker
# the image alone carries. Returns 2 where neither works (root, which no mode stops), said as a SKIP.
# small_volume_gone <dir> takes it away.
small_volume() {
  mkdir -p "$1" || return 1
  LOST_WHY="the run directory is not writable"
  if [ "$(uname -s)" != Darwin ]; then
    chmod 555 "$1"
    [ ! -w "$1" ] || { echo "SKIP: a mode-555 directory is still writable here (root); the lost result is not exercised"; return 2; }
    chmod 755 "$1"; return 0
  fi
  hdiutil create -quiet -size 4m -fs HFS+ -volname fleet-worker-test "$1.dmg" &&
    hdiutil attach -quiet -nobrowse -mountpoint "$1" "$1.dmg" && : > "$1/.small-volume" || return 1
  LOST_WHY="the run directory is on a full volume ([0-9]* KiB available)"
}
small_volume_gone() {
  [ ! -e "$1.dmg" ] || hdiutil detach -quiet -force "$1" || return 1
  rm -f "$1.dmg"; chmod -R u+w "$1"
}
# shellcheck disable=SC2016 # the batch's own sh expands these
FILL_RUN_DIR='if [ -e "$BG_RUN_DIR/../.small-volume" ]; then
  dd if=/dev/zero of="$BG_RUN_DIR/fill" bs=4k; dd if=/dev/zero of="$BG_RUN_DIR/fill2" bs=512
else chmod 555 "$BG_RUN_DIR"; fi 2>/dev/null; exit 0'
# setup_step <message> <cmd...>: run a fixture's setup step with its output held back. When the step
# fails, ko the message with its status and the last lines of its output (the registry's refusal,
# say), so a setup failure names its cause rather than reading like the cascade after it. The output
# goes to a file, not a command substitution: a step that leaves a detached child holding its stdout
# would hang a $(...). Returns ko's status, as the `cmd >/dev/null 2>&1 || ko` it replaces did.
setup_step() {
  local msg="$1" step_rc; shift
  "$@" >"$TMP/setup-step.out" 2>&1 && return 0
  step_rc=$?
  ko "$msg: rc=$step_rc -- $(tail -n 5 "$TMP/setup-step.out")"
}
# placed <box> <path>...: the ``placements=<JSON array>`` pair a board set takes for a row's far-side
# worktrees (boardstore's THE PLACEMENTS, ludics#1558), each path whole, a blank and all.
placed() { printf 'placements=%s' "$(jq -cn --args '[$ARGS.positional as $a | range(0; $a | length; 2) | {box: $a[.], path: $a[. + 1]}]' "$@")"; }
# section_left: after each section (section() runs it for the one before, and the foot for the
# last), fail THAT section by name for any active record it left outstanding on any fixture host.
# A leftover otherwise fails some later section's reservation, as a misleading "(setup)" or
# unrelated roster refusal (#417, #1384). Records already blamed on an earlier section are not
# re-blamed on later clean sections.
section_left() {
  local active left nl=$'\n'
  [ -n "$CURRENT_SECTION" ] || return 0
  # A worker that gave no reply within the suite's bound (`within`), whoever waited on it.
  if [ -s "$TMP/overdue" ]; then
    ko "section \"$CURRENT_SECTION\": no reply within ${REPLY_WAIT}s from $(sort -u "$TMP/overdue" | tr '\n' ' ')"
    rm -f "$TMP/overdue"
  fi
  if active=$(env FLEET_BOXES="testbox other" "$FW" execution list --active 2>/dev/null) &&
      [ -n "$active" ] &&
      left=$(jq -r --arg seen "$SECTION_LEAKED" '
        if type != "array" then error("expected array") else . end
        | ($seen | split("\n") | map(select(. != ""))) as $already
        | [.[] | select(.request_id as $id | ($already | index($id)) == null)]
        | sort_by(.request.execution_host // "", .request_id // "")
        | if length == 0 then empty
          else (map("\(.request_id) on \(.request.execution_host // "unknown") (\(.state))") | join(", ")),
               (.[].request_id // empty)
          end
      ' <<<"$active" 2>/dev/null); then
    if [ -n "$left" ]; then
      ko "section \"$CURRENT_SECTION\" left outstanding: ${left%%"$nl"*}"
      case "$left" in
        *"$nl"*) SECTION_LEAKED=$(printf '%s\n%s' "$SECTION_LEAKED" "${left#*"$nl"}") ;;
      esac
    fi
  else
    ko "section \"$CURRENT_SECTION\": the registry could not be read after it"
  fi
  echo "--- $((SECONDS - SECTION_STARTED))s: $CURRENT_SECTION"
  watch_now "the setup after section \"$CURRENT_SECTION\""
  CURRENT_SECTION=""
}

# --- shim CLIs ------------------------------------------------------------------------------
# claude: honours -p/--output-format/--session-id/--resume; the brief on stdin drives it: a line
# `SLEEP <n>` sleeps (a live worker to unstick), `FAIL` makes the result an error.
# With --input-format stream-json (a worker's channel, ludics-lite#259) it is the long-lived
# process the real CLI is: one turn per input line, alive until stdin closes, each message echoed
# under its uuid with --replay-user-messages. A line arriving during a SLEEP is taken mid-turn,
# as Claude Code 2.1.282 takes one at its next tool boundary, and its text joins the reply, which
# ends a SLEEP `until a message` at once (a turn held open by state, not by the clock, #1630); `BG
# <n>` ends the turn with a background task listed that finishes <n> s later and starts a turn
# of its own; `SILENT` exits 0 with no events; `FAIL` answers with an error result and stays up.
# A control request line (`unstick --interrupt`, ludics-lite#424) is answered as Claude Code 2.1.284
# answers it: a `control_response` receipt under its request_id, and, during a SLEEP, the turn
# ends at once in an aborted `result` (error_during_execution, terminal_reason aborted_tools);
# idle, the receipt alone. `NOINT` in a turn's message answers an interrupt with an error instead.
mkdir "$TMP/cli-pids"
cat > "$TMP/bin/claude" <<'EOF'
#!/usr/bin/env bash
sid=""; fmt=text; resume=""; infmt=text; replay=0; probe=0
while [ $# -gt 0 ]; do
  case "$1" in
    --session-id) sid="$2"; shift ;;
    --resume) resume="$2"; sid="$2"; shift ;;
    --output-format) fmt="$2"; shift ;;
    --input-format) infmt="$2"; shift ;;
    --replay-user-messages) replay=1 ;;
    --no-session-persistence) probe=1 ;;   # the preflight's live probe
  esac
  shift
done
if [ "$infmt" = stream-json ]; then
  [ -z "$sid" ] || { echo "$$" > "${0%/*}/../cli-pids/$sid"; } 2>/dev/null   # for the suite's end_worker
  # SHIM_CLAUDE_OLD: a CLI that predates the stream-json channel, as commander reports it.
  [ -z "${SHIM_CLAUDE_OLD:-}" ] || { echo "error: unknown option '--input-format'" >&2; exit 1; }
  if [ "$probe" = 1 ]; then
    [ -z "${SHIM_BASE_REQUIRE_PREFLIGHT:-}" ] || touch "$SHIM_BASE_REQUIRE_PREFLIGHT"
    [ -n "${SHIM_CLAUDE_HANG:-}" ] && sleep 30
  fi
  echo_line() { [ "$replay" = 0 ] || jq -c '. + {isReplay: true}' <<<"$1"; }
  say() { jq -cn --arg t "$1" '{type: "assistant", message: {content: [{type: "text", text: $t}]}}'; }
  result() { jq -cn --arg t "$1" --arg s "$sid" --argjson e "${2:-false}" --arg tr "${3:-}" '{type: "result", subtype: (if $e then "error_during_execution" else "success" end), is_error: $e, num_turns: 1, result: $t, session_id: $s} + (if $tr == "" then {} else {terminal_reason: $tr} end)'; }
  is_control() { [ "$(jq -r '.type // empty' <<<"$1" 2>/dev/null)" = control_request ]; }
  # control <line> [refuse]: the receipt of an interrupt, or with `refuse` an error answer.
  control() {
    local r; r=$(jq -r '.request_id // empty' <<<"$1")
    if [ -n "${2:-}" ]; then jq -cn --arg r "$r" '{type: "control_response", response: {subtype: "error", request_id: $r, error: "shim: not now"}}'; return 1; fi
    jq -cn --arg r "$r" '{type: "control_response", response: {subtype: "success", request_id: $r, response: {still_queued: []}}}'
  }
  # input_within <s>: a line, or the end of the input, is there to read. It consumes nothing: a
  # `read -t` whose timeout falls inside a line drops what it had read, and that message is then
  # never echoed nor answered (ludics#1788).
  input_within() { perl -e 'vec(my $r = "", 0, 1) = 1; exit(select($r, undef, undef, shift) > 0 ? 0 : 1)' "$1"; }
  init() { printf '{"type":"system","subtype":"init","session_id":"%s","resumed":%s}\n' "$sid" "$([ -n "$resume" ] && echo true || echo false)"; }
  while IFS= read -r line; do
    if is_control "$line"; then control "$line"; continue; fi
    msg=$(jq -r '.message.content // empty' <<<"$line" 2>/dev/null)
    init; echo_line "$line"
    grep -q '^SILENT' <<<"$msg" && exit 0
    # HALFTURN: answers, then starts another turn (as a ScheduleWakeup would) and exits in it.
    if grep -q '^HALFTURN' <<<"$msg"; then say "half"; result "half"; init; exit 0; fi
    extra=""
    n=$(sed -n '/^SLEEP [0-9]/ { s/^SLEEP \([0-9]*\).*/\1/; p; q; }' <<<"$msg")
    grep -q '^DETACH' <<<"$msg" && bash "${0%/*}/claude-tool.sh" > /dev/null 2>&1 < /dev/null   # the turn's tool command
    i=0; aborted=0; noint=""; grep -q 'NOINT' <<<"$msg" && noint=1
    until_msg=""; grep -q '^SLEEP .*until a message' <<<"$msg" && until_msg=1
    while [ -n "$n" ] && [ "$i" -lt "$n" ]; do
      if input_within 1; then
        if ! IFS= read -r more; then sleep 1   # the input ended: the turn still takes its time
        elif is_control "$more"; then control "$more" "$noint" && { aborted=1; break; }
        else
          echo_line "$more"; extra="$extra +msg: $(jq -r '.message.content // empty' <<<"$more" | tr '\n' ' ' | cut -c1-30)"
          [ -z "$until_msg" ] || break
        fi
      fi
      i=$((i + 1))
    done
    if [ "$aborted" = 1 ]; then
      echo '{"type":"system","subtype":"task_notification","task_id":"t1","status":"stopped"}'
      result "" true aborted_tools; continue
    fi
    text="did: $(printf '%s' "$msg" | tr '\n' ' ' | cut -c1-40)$extra"
    say "$text"
    if grep -q '^FAIL' <<<"$msg"; then result "boom: $text" true; continue; fi
    bg=$(sed -n '/^BG [0-9]/ { s/^BG \([0-9]*\).*/\1/; p; q; }' <<<"$msg")
    if [ -n "$bg" ]; then
      echo '{"type":"system","subtype":"background_tasks_changed","tasks":[{"task_id":"b1","task_type":"local_bash"}]}'
      result "$text"; sleep "$bg"
      # As the real CLI: the task list clears, then the notification lands, then the new turn's
      # init, in separate writes (gaps widened so a reader can land between them).
      echo '{"type":"system","subtype":"background_tasks_changed","tasks":[]}'
      sleep 2; echo '{"type":"system","subtype":"task_notification","task_id":"b1","status":"completed"}'
      sleep 2; init; text="background task done"; say "$text"
    fi
    result "$text"
  done
  exit 0
fi
brief=$(cat)
# The real CLI refuses an empty stdin prompt; the shim must too, or a probe whose prompt was lost
# on the way (bash 3.2 backgrounding, the mac-studio preflight failure) passes here and fails live.
[ -n "$brief" ] || { echo "Error: Input must be provided either through stdin or as a prompt argument when using --print" >&2; exit 1; }
sleep_s=$(sed -n '/^SLEEP [0-9]/ { s/^SLEEP \([0-9]*\).*/\1/; p; q; }' <<<"$brief")
[ -n "${SHIM_CLAUDE_HANG:-}" ] && sleep 30
if [ "$fmt" = json ]; then
  [ -z "${SHIM_BASE_REQUIRE_PREFLIGHT:-}" ] || touch "$SHIM_BASE_REQUIRE_PREFLIGHT"
  printf '{"type":"result","subtype":"success","is_error":false,"result":"ok","session_id":"%s"}\n' "${sid:-none}"; exit 0
fi
if grep -q '^SILENT' <<<"$brief"; then exit 0; fi
printf '{"type":"system","subtype":"init","session_id":"%s","resumed":%s}\n' "$sid" "$([ -n "$resume" ] && echo true || echo false)"
[ -n "$sleep_s" ] && sleep "$sleep_s"
text="did: $(LC_ALL=C; printf '%s' "${brief:0:40}" | tr '\n' ' ')"
printf '{"type":"assistant","message":{"content":[{"type":"text","text":"%s"}]}}\n' "$text"
if grep -q '^FAIL' <<<"$brief"; then
  printf '{"type":"result","subtype":"error_during_execution","is_error":true,"num_turns":1,"result":"boom","session_id":"%s"}\n' "$sid"; exit 1
fi
printf '{"type":"result","subtype":"success","is_error":false,"num_turns":1,"result":"%s","session_id":"%s"}\n' "$text" "$sid"
EOF
# codex: `exec --json ... -o <file> -` and `exec resume <id> --yolo --json -`.
cat > "$TMP/bin/codex" <<'EOF'
#!/usr/bin/env bash
[ "$1" = login ] && { [ -z "${SHIM_CODEX_LOGIN_DOWN:-}" ]; exit $?; }
[ "$1" = --version ] && { echo "codex-cli 0.0.0-shim"; exit 0; }
[ "$1" = exec ] && shift
case " $* " in *" -C / "*) case " $* " in *" --skip-git-repo-check "*) ;; *) echo "Not inside a trusted directory and --skip-git-repo-check was not specified." >&2; exit 1 ;; esac ;; esac
if [ -n "${SHIM_CODEX_DOWN:-}" ]; then printf '{"type":"thread.started","thread_id":"x"}\n{"type":"turn.failed","error":{"message":"401 Unauthorized"}}\n'; exit 1; fi
tid=""; out=""
resumed=""
if [ "${1:-}" = resume ]; then shift; tid="$1"; shift; resumed=1; fi
model=""
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; -m) model="$2"; shift ;; esac; shift; done
[ -n "$tid" ] || tid="0199-shim-$(date +%s)-$$"
brief=$(cat)
[ -n "$brief" ] || { echo "No prompt provided via stdin." >&2; exit 1; }
# A model this codex cannot serve (ludics#539: a stale Homebrew codex refused gpt-6.1-sol).
if [ "$model" = gpt-unservable ]; then printf '{"type":"thread.started","thread_id":"x"}\n{"type":"turn.failed","error":{"message":"The %s model is not supported"}}\n' "$model"; exit 1; fi
if [ -n "${SHIM_CODEX_SILENT_RESUME:-}" ] && [ "$1" != "" ] 2>/dev/null; then :; fi
if [ -n "${SHIM_CODEX_SILENT_RESUME:-}" ] && [ -n "$resumed" ]; then exit 0; fi
printf '{"type":"thread.started","thread_id":"%s"}\n{"type":"turn.started"}\n' "$tid"
# A message holding HOLD-WITH-TOOL runs codex-tool.sh beside the shims as codex runs a tool command: a
# session of its own, CODEX_SESSION_ID in its environment and no inherited descriptor. The turn then
# stays open for 60 s, and its end leaves the tool running (ludics#1927).
case "$brief" in *HOLD-WITH-TOOL*)
  CODEX_SESSION_ID="$tid" perl -MPOSIX -e 'POSIX::setsid(); POSIX::close($_) for 3 .. 255; exec @ARGV' bash "${0%/*}/codex-tool.sh" > /dev/null 2>&1 < /dev/null &
  sleep 60 & hold=$!; trap 'kill "$hold" 2>/dev/null; exit 143' TERM HUP INT; wait "$hold" ;; esac
sleep 1
text="codex did: $(LC_ALL=C; printf '%s' "${brief:0:40}" | tr '\n' ' ')"
# SHIM_CODEX_SAY names a file whose content is this turn's final message, whole (a marker a driver reads).
if [ -n "${SHIM_CODEX_SAY:-}" ] && [ -s "$SHIM_CODEX_SAY" ]; then
  text=$(cat "$SHIM_CODEX_SAY")
  jq -cn --arg t "$text" '{type:"item.completed",item:{type:"agent_message",text:$t}}'; printf '{"type":"turn.completed"}\n'
  [ -n "$out" ] && printf '%s\n' "$text" > "$out"
  exit 0
fi
printf '{"type":"item.completed","item":{"type":"agent_message","text":"%s"}}\n{"type":"turn.completed"}\n' "$text"
[ -n "$out" ] && printf '%s\n' "$text" > "$out"
exit 0
EOF
# agy (Antigravity, the gemini kind): `--input-format stream-json --output-format stream-json ...
# [--conversation <id>]`, the prompt one stream-json user line on stdin; init, then one result.
cat > "$TMP/bin/agy" <<'EOF'
#!/usr/bin/env bash
[ "$1" = --version ] && { echo "1.0.0-shim"; exit 0; }
cid=""; model=""; log=""; resumed=""
while [ $# -gt 0 ]; do case "$1" in --conversation) cid="$2"; resumed=1; shift ;; --model) model="$2"; shift ;; --log-file) log="$2"; shift ;; esac; shift; done
[ -z "$log" ] || : > "$log"
[ -n "$cid" ] || cid="agy-shim-$(date +%s)-$$"
msg=$(jq -r '.message.content // empty' 2>/dev/null)
[ -n "$msg" ] || { echo "Error: no stream-json user message on stdin" >&2; exit 1; }
if [ "$model" = gemini-unservable ]; then jq -cn --arg c "$cid" '{event:"result",result:{conversation_id:$c,status:"ERROR",response:"",error:"unknown model gemini-unservable"}}'; exit 1; fi
if [ -n "${SHIM_AGY_SILENT_RESUME:-}" ] && [ -n "$resumed" ]; then exit 0; fi
jq -cn --arg c "$cid" '{event:"init",conversation_id:$c,init:{model:"shim"}}'
# A message holding the word HOLD keeps its turn open for 60 s, a live turn for unstick --interrupt
# to stop (ludics#1756); a signal ends the turn and its sleep together. Its pid goes to hold.pid beside
# the --log-file (the worker's record), for the suite to see the stopped process gone. A message
# holding HOLD-WITH-TOOL first runs agy-tool.sh beside the shims as the turn's tool command, in a
# session of its own as agy runs one, which the turn's end leaves running (ludics#1789); one holding
# RUN-THE-TOOL runs it to its end.
case "$msg" in *HOLD*) [ -z "$log" ] || echo "$$" > "${log%/*}/hold.pid"
  case "$msg" in *HOLD-WITH-TOOL*)
    perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash "${0%/*}/agy-tool.sh" > /dev/null 2>&1 < /dev/null & ;; esac
  sleep 60 & hold=$!; trap 'kill "$hold" 2>/dev/null; exit 143' TERM HUP INT; wait "$hold" ;;
  *RUN-THE-TOOL*) bash "${0%/*}/agy-tool.sh" > /dev/null 2>&1 < /dev/null ;; esac
sleep 1
text="gemini did: $(LC_ALL=C; printf '%s' "${msg:0:40}" | tr '\n' ' ')"
# SHIM_AGY_SAY names a file whose content is this turn's final message, whole (a marker a driver reads).
if [ -n "${SHIM_AGY_SAY:-}" ] && [ -s "$SHIM_AGY_SAY" ]; then text=$(cat "$SHIM_AGY_SAY"); fi
jq -cn --arg c "$cid" '{event:"step_update",step_update:{conversation_id:$c,step_index:0,state:"DONE",step_type:"user_input"}}'
# SHIM_AGY_PROGRESS (optional) names a file whose lines are emitted as earlier DONE agent_response
# steps before the final reply, concatenated into .result.response as real agy does (#1308).
if [ -n "${SHIM_AGY_PROGRESS:-}" ] && [ -s "$SHIM_AGY_PROGRESS" ]; then
  full="" idx=1
  while IFS= read -r pline || [ -n "$pline" ]; do
    jq -cn --arg c "$cid" --argjson i "$idx" --arg d "${pline}"$'\n' \
      '{event:"step_update",step_update:{conversation_id:$c,step_index:$i,state:"DONE",step_type:"agent_response",text_delta:$d}}'
    full+="${pline}"$'\n'
    idx=$((idx + 1))
  done < "$SHIM_AGY_PROGRESS"
  jq -cn --arg c "$cid" --argjson i "$idx" --arg d "$text" \
    '{event:"step_update",step_update:{conversation_id:$c,step_index:$i,state:"DONE",step_type:"agent_response",text_delta:$d}}'
  jq -cn --arg c "$cid" --arg t "${full}${text}" '{event:"result",result:{conversation_id:$c,status:"SUCCESS",response:$t,num_turns:1}}'
else
  jq -cn --arg c "$cid" --arg t "$text" '{event:"result",result:{conversation_id:$c,status:"SUCCESS",response:$t,num_turns:1}}'
fi
exit 0
EOF
REAL_GIT=$(command -v git)
cat > "$TMP/bin/git" <<EOF
#!/usr/bin/env bash
if [ -n "\${SHIM_GIT_HANG_FETCH:-}" ]; then for a in "\$@"; do [ "\$a" = fetch ] && sleep 60; done; fi
exec "$REAL_GIT" "\$@"
EOF
chmod +x "$TMP/bin/git"
# Two PATH prefixes for one case each (ludics#953), off the suite's PATH: $TMP/bin-skew's ps answers
# an lstart read with another start time, as procps's does for a live process once the wall clock
# has stepped; $TMP/bin-racy's mkdir reports an existing directory made, as uutils's mkdir can
# answer the second of two racers (#921). Any other call is the real one.
mkdir -p "$TMP/bin-skew" "$TMP/bin-racy"
REAL_PS=$(command -v ps); REAL_MKDIR=$(command -v mkdir)
cat > "$TMP/bin-skew/ps" <<EOF
#!/usr/bin/env bash
case " \$* " in *" lstart= "*) echo "Thu Jan  1 00:00:01 1970"; exit 0 ;; esac
exec "$REAL_PS" "\$@"
EOF
cat > "$TMP/bin-racy/mkdir" <<EOF
#!/usr/bin/env bash
for last in "\$@"; do :; done
[ ! -d "\$last" ] || exit 0
exec "$REAL_MKDIR" "\$@"
EOF
chmod +x "$TMP/bin-skew/ps" "$TMP/bin-racy/mkdir"
REAL_TMUX=$(command -v tmux)
# A server started directly for a credential fixture must match our scratch HOME even
# when the runner itself has an opam switch or GPU paths.
fresh=(env -u ROCM_PATH -u HIP_PATH -u OPAM_SWITCH_PREFIX)
cat > "$TMP/bin/tmux" <<EOF
#!/usr/bin/env bash
# A worker's session only (iw-*): the GitHub probe's own session (ludics-lite#374) goes through.
if [ -n "\${SHIM_TMUX_FAIL_NEW:-}" ]; then case " \$* " in *" new-session "*" -s iw-"*) echo "shim: tmux refuses new-session" >&2; exit 1 ;; esac; fi
# A server caught exiting (ludics-lite#658): while the file SHIM_TMUX_EXITING names holds a count
# above 0, a new-session of a session named by the glob SHIM_TMUX_EXITING_S (any, unset) takes one
# off it and answers as a client that reached an exiting server does. SHIM_TMUX_EXITING_HOW says
# what the server did first (#716): nothing (unset); \`created\`, the real session, so it is up;
# \`ran\`, the real session, killed once its command has passed the worker's start fence (the
# directory its leading \`rmdir\` names), so the run started and is gone. SHIM_TMUX_EXITING_CMD
# names a file each such try's command is appended to.
if [ -n "\${SHIM_TMUX_EXITING:-}" ] && [ "\$(cat "\$SHIM_TMUX_EXITING")" -gt 0 ]; then
  case " \$* " in *" new-session "*" -s "\${SHIM_TMUX_EXITING_S:-*}" "*)
    echo \$((\$(cat "\$SHIM_TMUX_EXITING") - 1)) > "\$SHIM_TMUX_EXITING"
    for a in "\$@"; do [ "\$a" = ';' ] && break; cmd=\$a; done
    [ -z "\${SHIM_TMUX_EXITING_CMD:-}" ] || printf '%s\n' "\$cmd" >> "\$SHIM_TMUX_EXITING_CMD"
    case "\${SHIM_TMUX_EXITING_HOW:-}" in created|ran) "$REAL_TMUX" "\$@" || exit 1 ;; esac
    if [ "\${SHIM_TMUX_EXITING_HOW:-}" = ran ]; then
      pre=(); for a in "\$@"; do [ "\$a" = new-session ] && break; pre+=("\$a"); done
      s=""; prev=""; for a in "\$@"; do [ "\$prev" = -s ] && s=\$a; prev=\$a; done
      # The fence is the command's first argument as tm_worker quotes it (printf %q), and the
      # suite's state path holds a blank (ludics#953): cutting at the first blank waited on no
      # fence, so the kill raced the command's rmdir. Unquoted here; no fence path is a setup fault.
      f=\${cmd#rmdir }; f=\${f%%" 2>/dev/null && exec "*}; eval "f=\$f"
      [ -d "\${f%/*}" ] || { echo "shim: no start fence in: \$cmd" >&2; exit 1; }
      for _ in \$(seq 1 100); do [ -d "\$f" ] || break; sleep 0.1; done
      "$REAL_TMUX" "\${pre[@]}" kill-session -t "=\$s"
    fi
    echo "server exited unexpectedly" >&2; exit 1 ;;
  esac
fi
# The server the preflight's environment check reads (ludics-lite#327): SHIM_TMUX_GENV names a
# file holding \`show-environment -g\` output, or \`none\` for no server running; SHIM_TMUX_SESSIONS
# lists its session names and SHIM_TMUX_UPDATE_ENV its update-environment option; with
# SHIM_TMUX_GENV_WHEN it plays that server only once the named file exists. Unset, the real
# server on the test socket answers.
if [ -n "\${SHIM_TMUX_GENV:-}" ] && { [ -z "\${SHIM_TMUX_GENV_WHEN:-}" ] || [ -e "\$SHIM_TMUX_GENV_WHEN" ]; }; then
  case " \$* " in
    *" list-sessions "*|*" show-environment "*|*" show-options -gv update-environment "*|*" display-message "*)
      [ "\$SHIM_TMUX_GENV" != none ] || { echo "no server running on /tmp/shim/\${FLEET_TMUX_SOCKET:-default}" >&2; exit 1; }
      case " \$* " in
        *" list-sessions "*) for s in \${SHIM_TMUX_SESSIONS:-}; do echo "\$s"; done ;;
        *" display-message "*) echo "/shim/\${FLEET_TMUX_SOCKET:-default}" ;;
        *" show-options "*) for s in DISPLAY SSH_AUTH_SOCK \${SHIM_TMUX_UPDATE_ENV:-}; do echo "\$s"; done ;;
        *) cat "\$SHIM_TMUX_GENV" ;;
      esac
      exit 0 ;;
  esac
fi
exec "$REAL_TMUX" "\$@"
EOF
# ssh: the preflight's cross-box reach probe (ludics-lite#57) -- the one ssh shape these tests
# answer, `ssh <opts> <host> exit 0`. `SHIM_SSH_DENY=<host>` answers a missing credential,
# `SHIM_SSH_DOWN=<host>` a box that does not answer (`SHIM_SSH_DOWN_FILE=<file>`: the host the file
# names, while it exists, so a stand-in wake can bring it up); every other probed host is reachable. Any
# other invocation (run_on's `bash -s` to a box the tests never map as local) is unresolvable, as
# it would be for real: nothing in these tests reaches a real box. The one exception is
# `SHIM_SSH_LOCAL=<host>`, which runs whatever reaches that host here, as its remote shell would:
# the stand-in for a second box, so a cross-box path is exercised through run_on's real quoting.
# `SHIM_SSH_PY=<list>` is that box's own LUDICS_PY_CANDIDATES: a box whose Pythons are not the
# coordinator's, which the coordinator's own environment cannot fake (it runs under scripts/py too).
# `SHIM_SSH_ENV=<file>` is that box's own ~/.config/fleet/env.sh, sourced there as the ssh shell's
# ~/.bashrc sources it: a box whose fleet configuration is not the coordinator's (ludics-lite#632).
# `SHIM_SSH_MUTE=<host>` takes the connection, keeps every byte sent to it in SHIM_SSH_CAPTURE (its
# remote command in `.argv`) until the sender closes it, and drops it, running nothing: the far
# shell that could start after its leg gave up (ludics#1530).
# Every shape first meets Linux's cap on one argv word (MAX_ARG_STRLEN, 128 KiB), which macOS does not
# have: there execve of ssh fails E2BIG and run_on completes 127, so here too (ludics-lite#636).
cat > "$TMP/bin/ssh" <<'SHIMEOF'
#!/usr/bin/env bash
for word in "$@"; do [ "${#word}" -lt 131072 ] || { echo "ssh: Argument list too long" >&2; exit 127; }; done
host="" log=/dev/stderr
while [ $# -gt 0 ]; do case "$1" in -o) shift ;; -E*) log="${1#-E}" ;; -*) ;; *) host="$1"; break ;; esac; shift; done
shift
[ -z "${SHIM_SSH_LOCAL:-}" ] || [ "$host" != "$SHIM_SSH_LOCAL" ] || [ -z "${SHIM_SSH_PY:-}" ] || export LUDICS_PY_CANDIDATES="$SHIM_SSH_PY"
# shellcheck disable=SC1090  # the box's env.sh, named by the case
[ -z "${SHIM_SSH_LOCAL:-}" ] || [ "$host" != "$SHIM_SSH_LOCAL" ] || [ -z "${SHIM_SSH_ENV:-}" ] || . "$SHIM_SSH_ENV"
# SHIM_SSH_SESSION=1 runs that host's far side as sshd runs a command: in a session of its own, this
# process its client, so a signal to the client's group (bg-run.sh stop) does not reach it, and the
# client's death leaves it running (ludics-lite#767).
# SHIM_SSH_DROPS=<shell test>: a far side there for which it holds does its work, and then the connection
# is lost, as ssh's log says (the test may set another line, `lost`): exit 255 (ludics#1528).
# SHIM_SSH_UNRESOLVED=<host>: ssh refuses that name before connecting, as it does a name no resolver
# knows (ludics#1528), in its own log (-E); SHIM_SSH_UNRESOLVED_FOR=<word> only for a far side given that word.
if [ "$host" = "${SHIM_SSH_UNRESOLVED:-}" ]; then
  case " ${*//[\"\']/} " in *" ${SHIM_SSH_UNRESOLVED_FOR:-bash} "*)
    echo "ssh: Could not resolve hostname $host: nodename nor servname provided, or not known" >> "$log"; exit 255 ;;
  esac
fi
if [ -n "${SHIM_SSH_LOCAL:-}" ] && [ "$host" = "$SHIM_SSH_LOCAL" ]; then
  if [ -n "${SHIM_SSH_DROPS:-}" ] && eval "$SHIM_SSH_DROPS"; then
    bash -c "$*"; echo "${lost:-Connection to $host closed by remote host.}" >> "$log"; exit 255
  fi
  [ -z "${SHIM_SSH_SESSION:-}" ] || exec perl -MPOSIX -e 'my $p = fork; defined $p or die "fork: $!";
    if (!$p) { POSIX::setsid(); exec { $ARGV[0] } @ARGV; exit 127 }
    waitpid($p, 0); exit($? & 127 ? 128 + ($? & 127) : $? >> 8)' bash -c "$*"
  exec bash -c "$*"
fi
if [ -n "${SHIM_SSH_MUTE:-}" ] && [ "$host" = "$SHIM_SSH_MUTE" ]; then
  { cat > "$SHIM_SSH_CAPTURE"; printf '%s\n' "$*" > "$SHIM_SSH_CAPTURE.argv"; } <&0 > /dev/null 2>&1 &
  exit 255
fi
# Any other host's far side here does not answer, as ssh's own timeout says.
[ "$*" = "exit 0" ] || { echo "ssh: connect to host $host port 22: Operation timed out" >> "$log"; exit 255; }
[ "$host" = "${SHIM_SSH_HANG:-}" ] && sleep 30
[ "$host" = "${SHIM_SSH_SLURP:-}" ] && cat > /dev/null
[ "$host" = "${SHIM_SSH_DENY:-}" ] && { echo "$host: Permission denied (publickey)." >&2; exit 255; }
[ "$host" = "${SHIM_SSH_DOWN:-}" ] && { echo "ssh: connect to host $host port 22: Connection timed out" >&2; exit 255; }
[ -n "${SHIM_SSH_DOWN_FILE:-}" ] && [ -f "$SHIM_SSH_DOWN_FILE" ] && [ "$host" = "$(cat "$SHIM_SSH_DOWN_FILE")" ] &&
  { echo "ssh: connect to host $host port 22: Connection timed out" >&2; exit 255; }
exit 0
SHIMEOF
# gh: the preflight's GitHub credential call (ludics-lite#360), `gh api user -q .login`, in the
# shapes a real gh answers with: SHIM_GH=401 is gh 2.46 over a dead keyring token (the JSON body
# on stdout with no newline, then the error on stderr, exit 1; rog-nv-linux, 2026-09-24),
# `noauth` a box never logged in (exit 4), `down` a network that cannot reach api.github.com,
# `5xx` a GitHub outage, `hang` a call that never returns. Unset, it answers a login.
# It is also git's credential helper for https://github.com, configured in the suite's global git
# config the way `gh auth setup-git` writes it (the list reset first, so no system helper answers): the
# preflight's `git credential fill` (ludics-lite#374) gets a credential from it unless
# SHIM_GH_CRED=none (no credential, as gh with no login answers) or `hang`; `dead` returns one
# the API call then refuses, as GitHub refuses a stale password (the API call reads the token it
# was given, GH_TOKEN, as gh does), `other` one that answers as another account, and `slowcheck`
# one GitHub never answers for.
# SHIM_GH_SLOW=<s> delays every API answer; SHIM_GH_LOGIN=<login> answers as that account.
# It also answers `execution`'s commit check (ludics-lite#561), `gh api --hostname github.com
# repos/<owner>/<name>/commits/<sha> -q .sha`, as GitHub does: the SHA back, unless it is listed in
# SHIM_GH_NO_COMMIT (422: no commit), the repository is SHIM_GH_NO_REPO (404), SHIM_GH=down (no
# answer), `spam` (GitHub's other 422) or `hang` (a call that never returns, from a child process as
# a stalled connection would). Each such call appends its path to $SHIM_GH_COMMIT_LOG.
# A branch head (ludics-lite#558's head-of requests), `gh api --hostname github.com
# repos/<owner>/<name>/git/ref/heads/<branch> -q .object.sha`, is answered from SHIM_GH_HEADS, a file
# of `<branch> <sha>` lines (a branch it does not list is GitHub's 404), or not at all under
# SHIM_GH=down; each such call appends its path to $SHIM_GH_COMMIT_LOG too.
# `auth token -h github.com` answers gh's stored token (ludics-lite#567): SHIM_GH_STORED's value,
# or with none set gh's "no oauth token" (exit 1); `hang` never returns. Asked with GH_TOKEN or
# GITHUB_TOKEN in its environment, even empty, it fails loudly: gh would answer that variable, so
# the preflight must ask with both removed.
cat > "$TMP/bin/gh" <<'SHIMEOF'
#!/usr/bin/env bash
if [ "$#" -eq 6 ] && [ "$1 $2 $3 $5 $6" = "api --hostname github.com -q .object.sha" ]; then
  case "$4" in repos/*/*/git/ref/heads/*) ;; *) echo "gh shim: unexpected call: $*" >&2; exit 2 ;; esac
  printf '%s\n' "$4" >> "$SHIM_GH_COMMIT_LOG"
  [ "${SHIM_GH:-}" != down ] || { printf 'error connecting to api.github.com\n' >&2; exit 1; }
  branch=${4#repos/*/*/git/ref/heads/}
  sha=$(awk -v b="$branch" '$1 == b { print $2 }' "${SHIM_GH_HEADS:-/dev/null}" | tail -n 1)
  [ -n "$sha" ] || { printf '{"message":"Not Found","status":"404"}'; echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
  printf '%s\n' "$sha"; exit 0
fi
if [ "$#" -eq 6 ] && [ "$1 $2 $3 $5 $6" = "api --hostname github.com -q .sha" ]; then
  case "$4" in repos/*/*/commits/*) ;; *) echo "gh shim: unexpected call: $*" >&2; exit 2 ;; esac
  printf '%s\n' "$4" >> "$SHIM_GH_COMMIT_LOG"
  sha=${4##*/}; repo=${4#repos/}; repo=${repo%/commits/*}
  [ "${SHIM_GH:-}" != down ] || { printf 'error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com\n' >&2; exit 1; }
  [ "${SHIM_GH:-}" != spam ] || { echo "gh: Validation Failed: endpoint has been spammed (HTTP 422)" >&2; exit 1; }
  [ "${SHIM_GH:-}" != hang ] || sleep 30
  [ "$repo" != "${SHIM_GH_NO_REPO:-}" ] || { printf '{"message":"Not Found","status":"404"}'; echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
  case " ${SHIM_GH_NO_COMMIT:-} " in
    *" $sha "*) printf '{"message":"No commit found for SHA: %s","status":"422"}' "$sha"; echo "gh: No commit found for SHA: $sha (HTTP 422)" >&2; exit 1 ;;
  esac
  printf '%s\n' "$sha"; exit 0
fi
# `pr list`: the file SHIM_GH_PR_LIST names, only when it is set (wave prep's rival read, #1047).
if [ "$1 $2" = "pr list" ] && [ -n "${SHIM_GH_PR_LIST:-}" ]; then
  printf '%s\n' "$*" >> "$SHIM_GH_PR_LIST.calls"
  cat "$SHIM_GH_PR_LIST"; exit 0
fi
if [ "$1 $2" = "api graphql" ] && [[ "$*" == *closedByPullRequestsReferences* ]] && [ -n "${SHIM_GH_PR_LIST:-}" ]; then
  printf '%s\n' '[]'; exit 0
fi
# `issue view <n> --repo <r> --json comments`, wave review's scope-decision read (ludics#1693): the
# file SHIM_GH_ISSUE_COMMENTS names, or with none set an issue with no comments.
if [ "$#" -eq 7 ] && [ "$1 $2 $4 $6 $7" = "issue view --repo --json comments" ]; then
  [ "${SHIM_GH:-}" != down ] || { printf 'error connecting to api.github.com\n' >&2; exit 1; }
  if [ -n "${SHIM_GH_ISSUE_COMMENTS:-}" ]; then cat "$SHIM_GH_ISSUE_COMMENTS"; else printf '%s\n' '{"comments":[]}'; fi
  exit 0
fi
# A confirm's read of the PR's comments for its evidence (ludics#1966): none.
if [[ "$*" == "api --method GET --paginate repos/"*"/issues/"*"/comments?per_page=100" ]]; then printf '%s\n' '[]'; exit 0; fi
# `pr view`: the file SHIM_GH_PR_VIEW names (board close, #982).
if [ "$1 $2" = "pr view" ]; then
  [ "${SHIM_GH:-}" != down ] || { printf 'error connecting to api.github.com\n' >&2; exit 1; }
  cat "$SHIM_GH_PR_VIEW"; exit 0
fi
if [ "$*" = "api --method GET --paginate repos/example/project/pulls/12/comments" ] && [ -n "${SHIM_GH_INLINE_REPLIES:-}" ]; then
  cat "$SHIM_GH_INLINE_REPLIES"; exit 0
fi
if [ "$*" = "auth git-credential get" ]; then
  cat > /dev/null
  case "${SHIM_GH_CRED:-}" in none) exit 1 ;; hang) sleep 30 ;; esac
  case "${SHIM_GH_CRED:-}" in dead) tok=dead-token ;; other) tok=other-token ;; slowcheck) tok=slow-token ;; *) tok=shim-token ;; esac
  printf 'protocol=https\nhost=github.com\nusername=x-access-token\npassword=%s\n' "$tok"; exit 0
fi
if [ "$*" = "auth token -h github.com" ]; then
  [ -z "${GH_TOKEN+x}${GITHUB_TOKEN+x}" ] || { echo "gh shim: auth token asked with a token variable set"; exit 3; }
  case "${SHIM_GH_STORED:-}" in '') echo "no oauth token found for github.com" >&2; exit 1 ;; hang) sleep 30 ;; esac
  printf '%s\n' "$SHIM_GH_STORED"; exit 0
fi
[ "$*" = "api --hostname github.com user -q .login" ] || { echo "gh shim: unexpected call: $*" >&2; exit 2; }
[ -z "${SHIM_GH_SLOW:-}" ] || sleep "$SHIM_GH_SLOW"
[ "${GH_TOKEN:-}" != dead-token ] || { echo "gh: Bad credentials (HTTP 401)" >&2; exit 1; }
[ "${GH_TOKEN:-}" != other-token ] || { echo other-user; exit 0; }
[ "${GH_TOKEN:-}" != slow-token ] || sleep 30
[ -z "${SHIM_GH_DEAD_WHEN:-}" ] || [ ! -e "$SHIM_GH_DEAD_WHEN" ] || { echo "gh: Bad credentials (HTTP 401)" >&2; exit 1; }
case "${SHIM_GH:-}" in
  401) printf '{\n  "message": "Bad credentials",\n  "status": "401"\n}'; echo "gh: Bad credentials (HTTP 401)" >&2; exit 1 ;;
  noauth) printf 'To get started with GitHub CLI, please run:  gh auth login\n' >&2; exit 4 ;;
  down) printf 'error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com\n' >&2; exit 1 ;;
  5xx) echo "gh: Server Error (HTTP 502)" >&2; exit 1 ;;
  hang) sleep 30 ;;
esac
echo "${SHIM_GH_LOGIN:-shim-user}"
SHIMEOF
chmod +x "$TMP/bin/claude" "$TMP/bin/codex" "$TMP/bin/agy" "$TMP/bin/tmux" "$TMP/bin/ssh" "$TMP/bin/gh"
export SHIM_GH_COMMIT_LOG="$TMP/gh-commits.log"
# Through GIT_CONFIG_GLOBAL, not ~/.gitconfig: some sections preflight under a HOME of their own.
export GIT_CONFIG_GLOBAL="$TMP/gitconfig"
git config --global --add credential.https://github.com.helper ""
git config --global --add credential.https://github.com.helper "!gh auth git-credential"

# --- the real checkout, installed by the README's own loops, must pass the preflight ---------
# The scratch checkout further down is built to the layout the preflight expects, so the two
# can agree with each other while both disagree with the repository: after the extraction into
# this repo the preflight went on scanning a ClaudeDesktop/ tree that no longer existed, and the
# suite passed (ludics-lite#16). This pins the served-tree assumption to the actual tree. The
# commit this test lives in is pushed to a scratch origin, cloned to ~/ludics under a
# scratch HOME, installed with the install loops extracted from README.md (minus their git
# clone), and preflighted for both worker kinds, so the README's loop and the preflight's
# expected link target are read from where they live rather than restated here.
section "the real checkout under the README's install loops" && {
real_top=$(git -C "$HERE" rev-parse --show-toplevel)
readme_block() { # <text>: the first fenced code block of README.md containing the text
  awk -v want="$1" '
    /^```/ { if (inblock) { if (index(block, want)) { printf "%s", block; exit } block = "" }; inblock = !inblock; next }
    inblock { block = block $0 "\n" }
  ' "$real_top/README.md"
}
real_home="$TMP/real-home"; real_origin="$TMP/real-origin.git"
mkdir -p "$real_home"
tmux_startup "$real_home"
# Every fixture repository names its branch (#1073): a plain `git init` takes the box's
# init.defaultBranch, so a bare remote's HEAD, and with it a clone's origin/HEAD, would differ by box.
git init -q --bare -b main "$real_origin"
git -C "$real_top" push -q "$real_origin" HEAD:refs/heads/main || ko "could not push the real checkout's HEAD to the scratch origin (setup, not the launcher)"
# Use the transport even for a local path: push can leave background object maintenance
# running, and a local clone's hardlink walk races with repacking (seen in PR #149).
git clone --no-local -q -b main "$real_origin" "$real_home/ludics" || ko "could not clone the scratch origin (setup, not the launcher)"
claude_loop=$(readme_block 'ludics/*/' | grep -v '^git clone ')
codex_loop=$(readme_block 'for s in ship-pr wait-and-proceed after-merge' | grep -v '^git clone ')
gemini_loop=$(readme_block '.gemini/config/skills' | grep -v '^git clone ')
[ -n "$claude_loop" ] && [ -n "$codex_loop" ] && [ -n "$gemini_loop" ] && ok "README.md carries all three install loops" || ko "could not find the README's install loops"
( export HOME="$real_home"; eval "$claude_loop" && eval "$codex_loop" && eval "$gemini_loop" ) || ko "the README's install loops failed: $claude_loop $codex_loop $gemini_loop"

# Read the layout rather than naming today's skills. A new top-level directory has to declare
# itself as infrastructure here, or carry SKILL.md and therefore become part of the install set.
# What the repository tracks, not what the working tree holds: the agent harness writes an
# untracked `.claude/` into every checkout it opens, so reading the working tree failed this guard
# on every local run while CI, whose actions/checkout leaves no such scratch, stayed green -- a
# suite whose one local failure is always the same false positive is a suite people stop reading.
# Tracked paths close the class rather than one name (post-merge-cleanup.sh, which has to judge a
# real checkout rather than a declaration, exempts `.claude/` by name instead). `.git` is never
# tracked, so unlike under `find` it no longer has to be declared.
non_skill_dirs=".github docs lib routines scripts"
top_dirs() { # <checkout>: the top-level directories the repository declares, one per line
  git -C "$1" ls-files -z | while IFS= read -r -d '' path; do
    case $path in */*) printf '%s\n' "${path%%/*}" ;; esac
  done | sort -u
}
is_tracked_skill() { # <checkout> <name>: does that top-level directory declare a SKILL.md?
  git -C "$1" ls-files --error-unmatch -- "$2/SKILL.md" >/dev/null 2>&1
}
undeclared_dirs() { # <checkout>: declared directories that are neither a skill nor infrastructure
  top_dirs "$1" | while IFS= read -r name; do
    is_tracked_skill "$1" "$name" && continue
    declared=0
    for non_skill in $non_skill_dirs; do [ "$name" = "$non_skill" ] && declared=1; done
    [ "$declared" -eq 1 ] || printf ' %s' "$name"
  done
}
tree_skills=$(top_dirs "$real_top" | while IFS= read -r name; do
  is_tracked_skill "$real_top" "$name" && printf '%s\n' "$name"
done)
unknown_dirs=$(undeclared_dirs "$real_top")
[ -n "$tree_skills" ] && [ -z "$unknown_dirs" ] \
  && ok "every top-level directory is a skill or a declared non-skill ($non_skill_dirs)" \
  || ko "top-level directories without SKILL.md outside the declared non-skill set:$unknown_dirs"

# Both halves of that reading, on a clone of the real tree: the untracked scratch the harness
# leaves behind stays invisible, and a directory the tree actually gains -- declaring neither
# SKILL.md nor infrastructure -- still trips the guard, which is the whole point of having it.
guard_clone="$TMP/guard-clone"
git clone --no-local -q -b main "$real_origin" "$guard_clone" || ko "could not clone the scratch origin for the layout guard (setup, not the launcher)"
mkdir -p "$guard_clone/.claude/skills" && : > "$guard_clone/.claude/settings.json"
untracked_verdict=$(undeclared_dirs "$guard_clone")
[ -z "$untracked_verdict" ] \
  && ok "an untracked top-level directory does not reach the layout guard" \
  || ko "an untracked top-level directory tripped the layout guard:$untracked_verdict"
mkdir -p "$guard_clone/newthing" && : > "$guard_clone/newthing/notes.md"
git -C "$guard_clone" add newthing/notes.md || ko "could not track the guard clone's new directory (setup, not the launcher)"
tracked_verdict=$(undeclared_dirs "$guard_clone")
[ "$tracked_verdict" = " newthing" ] \
  && ok "...while a tracked directory that is neither a skill nor declared infrastructure trips it" \
  || ko "the layout guard missed a tracked undeclared top-level directory (verdict:$tracked_verdict)"

linked_skills=$(find "$real_home/.claude/skills" -mindepth 1 -maxdepth 1 -type l -exec basename {} \; | sort)
[ "$linked_skills" = "$tree_skills" ] \
  && ok "the README's Claude loop links exactly the skills the tree declares" \
  || ko "the README's Claude loop and tree disagree (tree: $tree_skills; links: $linked_skills)"

# Read the lint steps' patterns from the checkout rather than restating them: restating them here
# would let the test and workflow drift together. Until ludics-lite#221 that meant slicing them out
# of the workflow's own `run:` blocks; the list now lives once in scripts/preflight.sh, which the
# lint job calls, and `preflight.sh globs` is the reading of it. What this guard no longer sees on
# its own is a lint step rewritten to sweep something ELSE inline -- the globs would still be read
# from the script while CI ran the inline copy. That is scripts/test-preflight.sh's pin (every
# lint `run:` is preflight.sh or a command in its step table), and the two are the whole claim.
# Every shell file must be covered by BOTH the syntax and shellcheck step, which is one list today.
lint_globs() { # lint_globs <checkout>
  "$1/scripts/preflight.sh" globs
}
workflow_matches() { # workflow_matches <checkout> <newline-separated patterns>: the paths they cover
  # Expand the patterns the way the workflow's own shell does, over a tree holding exactly what the
  # repository TRACKS -- mirrored here as empty files, since only the paths decide the match.
  # Tracked paths on this side too, for the reason the other side reads them: expanding into the
  # checkout answers what the worktree HOLDS, so a tracked script the worktree is missing (an
  # unstaged deletion, a sparse checkout) would be matched by no pattern and reported uncovered,
  # which is the very false positive this guard was fixed for. Re-implementing the expansion over
  # a list of paths instead is the trap: `case` lets `*` cross a slash, and git's `:(glob)`
  # pathspec stops that but still matches a leading `.`, which bash does only under `dotglob` --
  # so a tracked `.github/scripts/check.sh` would read as covered while the workflow's glob never
  # expands to it. Mirroring keeps every rule of the expansion with the shell that has them.
  local checkout="$1" patterns="$2" mirror path matched
  mirror=$(mktemp -d "$TMP/glob-mirror.XXXXXX") || return 1
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    case $path in */*) mkdir -p "$mirror/${path%/*}" || return 1 ;; esac
    : > "$mirror/$path" || return 1
  done <<EOF
$(tracked_shell_files "$checkout")
EOF
  (
    cd "$mirror" || exit 1
    while IFS= read -r pattern; do
      [ -n "$pattern" ] || continue
      # Unquoted on purpose: this is the workflow's own pathname expansion, run by the same shell
      # over the same names. Only `*.sh` is mirrored, and every pattern ends in `.sh`.
      # shellcheck disable=SC2086
      for matched in $pattern; do [ -f "$matched" ] && printf '%s\n' "$matched"; done
    done <<EOF
$patterns
EOF
  ) | sort -u
  rm -rf "$mirror"
}
tracked_shell_files() { # <checkout>: the shell scripts the repository tracks, one per line
  # Tracked paths, for the reason the layout guard above reads them: CI's lint steps run over an
  # actions/checkout, which holds no untracked file, so a scratch `*.sh` an agent leaves in a local
  # worktree is not something these globs were ever meant to cover -- and under `find` it failed
  # this guard with a message about the workflow. `*.sh` here is a git pathspec, not a pathname
  # glob: its `*` crosses `/`, so it matches at every depth, which is what this guard wants, since
  # the workflow's globs cover nested paths too.
  git -C "$1" ls-files -z -- '*.sh' | while IFS= read -r -d '' path; do printf '%s\n' "$path"; done | sort
}
uncovered_shell_files() { # <checkout>: "<step>:<path>" for every tracked script a lint step misses
  local syntax_files shellcheck_files uncovered="" f
  # Both steps sweep the one list, so these two are the same set today; they stay separate
  # because the claim the verdict makes is per step, and a step given a narrower list of its own
  # would be read here without another edit.
  syntax_files=$(workflow_matches "$1" "$(lint_globs "$1")")
  shellcheck_files=$(workflow_matches "$1" "$(lint_globs "$1")")
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    grep -Fqx -- "$f" <<<"$syntax_files" || uncovered="$uncovered bash-n:$f"
    grep -Fqx -- "$f" <<<"$shellcheck_files" || uncovered="$uncovered shellcheck:$f"
  done <<EOF
$(tracked_shell_files "$1")
EOF
  printf '%s' "$uncovered"
}
syntax_globs=$(lint_globs "$real_top")
shellcheck_globs=$syntax_globs
uncovered=$(uncovered_shell_files "$real_top")
[ -n "$syntax_globs" ] && [ -n "$shellcheck_globs" ] && [ -z "$uncovered" ] \
  && ok "the lint job's own syntax and shellcheck globs cover every shell script in the tree" \
  || ko "lint shell globs are missing or leave files uncovered:$uncovered (bash -n: $syntax_globs; shellcheck: $shellcheck_globs)"

# Both halves of that reading, on the layout guard's clone: the scratch script an agent drops in a
# worktree stays invisible, and the same path once the tree TRACKS it -- at the root, where none of
# the workflow's globs reach -- is still reported against both lint steps.
printf '#!/usr/bin/env bash\ntrue\n' > "$guard_clone/scratch-probe.sh"
untracked_sh_verdict=$(uncovered_shell_files "$guard_clone")
[ -z "$untracked_sh_verdict" ] \
  && ok "an untracked shell script does not reach the lint-coverage guard" \
  || ko "an untracked shell script tripped the lint-coverage guard:$untracked_sh_verdict"
git -C "$guard_clone" add scratch-probe.sh || ko "could not track the guard clone's scratch script (setup, not the launcher)"
tracked_sh_verdict=$(uncovered_shell_files "$guard_clone")
[ "$tracked_sh_verdict" = " bash-n:scratch-probe.sh shellcheck:scratch-probe.sh" ] \
  && ok "...while a tracked shell script no lint glob covers trips it" \
  || ko "the lint-coverage guard missed a tracked uncovered shell script (verdict:$tracked_sh_verdict)"
rm "$guard_clone/scratch-probe.sh" "$guard_clone/scripts/age-check.sh" \
  || ko "could not remove the guard clone's shell scripts (setup, not the launcher)"
missing_sh_verdict=$(uncovered_shell_files "$guard_clone")
[ "$missing_sh_verdict" = " bash-n:scratch-probe.sh shellcheck:scratch-probe.sh" ] \
  && ok "...and both sides read the declaration: a covered script the worktree is missing stays covered" \
  || ko "a tracked script absent from the worktree changed the lint-coverage verdict (verdict:$missing_sh_verdict)"
# A hidden directory is the one place the expansion's rules decide the verdict rather than merely
# where it reads from: `*/scripts/*.sh` does not reach `.github/scripts/`, because bash matches a
# leading `.` only when the pattern spells it, so a script there is genuinely unlinted in CI.
mkdir -p "$guard_clone/.github/scripts" && : > "$guard_clone/.github/scripts/check.sh"
git -C "$guard_clone" add .github/scripts/check.sh || ko "could not track the guard clone's hidden-directory script (setup, not the launcher)"
hidden_sh_verdict=$(uncovered_shell_files "$guard_clone")
[ "$hidden_sh_verdict" = " bash-n:.github/scripts/check.sh shellcheck:.github/scripts/check.sh bash-n:scratch-probe.sh shellcheck:scratch-probe.sh" ] \
  && ok "...and a tracked script under a hidden directory, which the workflow's glob never expands to, trips it" \
  || ko "the lint-coverage guard read a hidden-directory script as covered (verdict:$hidden_sh_verdict)"

[ -L "$real_home/.claude/skills/ship-pr" ] && ok "the README's loop links ship-pr" || ko "the README's loop did not link ship-pr into ~/.claude/skills"
[ ! -e "$real_home/.claude/skills/routines" ] && ok "the README's loop keeps routines/ out of ~/.claude/skills" || ko "the README's loop linked routines/ into ~/.claude/skills"
[ ! -e "$real_home/.claude/skills/scripts" ] && ok "...and scripts/ too" || ko "the README's loop linked scripts/ into ~/.claude/skills"
# FLEET_SKILLS_REPO is at its default here on purpose: ~/ludics is where the README clones
# to, and the default must agree with it. Unset explicitly, since a configured fleet environment
# exports it, and an absolute value would send this preflight to the box's real checkout.
expect "the real checkout, installed the README's way, passes the claude preflight" 0 "PREFLIGHT OK" -- \
  env -u FLEET_SKILLS_REPO HOME="$real_home" "$FW" preflight testbox --no-probe
expect "...and the codex preflight" 0 "PREFLIGHT OK" -- \
  env -u FLEET_SKILLS_REPO HOME="$real_home" "$FW" preflight testbox --codex --no-probe
expect "...and the native-gemini preflight" 0 "PREFLIGHT OK" -- \
  env -u FLEET_SKILLS_REPO HOME="$real_home" "$FW" preflight testbox --native-gemini --no-probe
# The skills only a planning box or the lab host needs: the preflight passes without their link, and holds one that
# is there to this checkout.
unlinked_ok="issue-planning ocannl-sweep"
for s in $unlinked_ok; do
  grep -Fqx -- "$s" <<<"$tree_skills" || ko "$s, whose link the preflight may miss, is no skill of the tree"
  rm "$real_home/.claude/skills/$s"
  expect "a box without $s's link passes the claude preflight" 0 "PREFLIGHT OK" -- \
    env -u FLEET_SKILLS_REPO HOME="$real_home" "$FW" preflight testbox --no-probe
  ln -sfn "$real_home/ludics/ship-pr" "$real_home/.claude/skills/$s"
  expect "...while one linked to another skill refuses" 1 "skills/$s -> .*/ship-pr (not " -- \
    env -u FLEET_SKILLS_REPO HOME="$real_home" "$FW" preflight testbox --no-probe
  ln -sfn "$real_home/ludics/gone" "$real_home/.claude/skills/$s"
  expect "...and so does a dangling one" 1 "skills/$s -> missing/not a link" -- \
    env -u FLEET_SKILLS_REPO HOME="$real_home" "$FW" preflight testbox --no-probe
  ln -sfn "$real_home/ludics/$s" "$real_home/.claude/skills/$s"
done
unverified_skills=""
while IFS= read -r s; do
  [ -n "$s" ] || continue
  case " $unlinked_ok " in *" $s "*) continue ;; esac
  rm "$real_home/.claude/skills/$s"
  missing_out=$(env -u FLEET_SKILLS_REPO HOME="$real_home" "$FW" preflight testbox --no-probe 2>&1); missing_rc=$?
  if [ "$missing_rc" -ne 1 ] || ! grep -Fq ".claude/skills/$s -> missing" <<<"$missing_out"; then
    unverified_skills="$unverified_skills $s"
  fi
  ln -sfn "$real_home/ludics/$s" "$real_home/.claude/skills/$s"
done <<EOF
$tree_skills
EOF
[ -z "$unverified_skills" ] \
  && ok "production preflight refuses every other skill link derived from the tree when it is missing" \
  || ko "production preflight did not refuse these missing derived skill links:$unverified_skills"
}
section_left   # here, so the shared setup below is not timed as this section

# --- a scratch skills checkout with an origin, deployed the way the README deploys it --------
origin="$TMP/origin.git"; repo="$TMP/ludics lite"
git init -q --bare -b main "$origin"
git init -q -b main "$repo"
for s in issue-wave ship-pr wait-and-proceed after-merge; do
  mkdir -p "$repo/$s"; echo "# $s" > "$repo/$s/SKILL.md"
  ln -sfn "$repo/$s" "$HOME/.claude/skills/$s"
done
for s in ship-pr wait-and-proceed after-merge; do
  ln -sfn "$repo/$s" "$HOME/.codex/skills/$s"
  ln -sfn "$repo/$s" "$HOME/.gemini/config/skills/$s"
done
git -C "$repo" add -A && git -C "$repo" commit -q -m init
git -C "$repo" remote add origin "$origin" && git -C "$repo" push -q -u origin main
export FLEET_SKILLS_REPO="$repo"

# --- setup every section shares ---------------------------------------------------------------
# The project repo and the brief live here, not in the launch section, so a later section selected
# on its own still finds them; the two helpers below take what only some sections need.
proj="$TMP/pro j"; git init -q -b master "$proj" && echo a > "$proj/a" && git -C "$proj" add a && git -C "$proj" commit -q -m a
git init -q --bare -b master "$TMP/proj.git" && git -C "$proj" remote add origin "$TMP/proj.git" && git -C "$proj" push -q -u origin master
export BASE_PROJECT="$proj"
brief="$TMP/brief.md"; printf 'Fix issue #1: handle `$(rm -rf /)` and `backticks` in prose\n' > "$brief"
# The unstick message: the unstick, codex and usage sections all pass it to `unstick --message`.
printf 'Stop and answer now.\n' > "$TMP/msg.md"
# A second coordinator: its own state dir (own token), the same anchor state.
B=(env ISSUE_WAVE_STATE="$TMP/state-b" FLEET_ANCHOR_STATE="$ISSUE_WAVE_STATE" "$FW")
# need_lease: the coordinator lease, held by us -- what every section from the launches on assumes.
# The lease section leaves it unheld and the launch section claims it, and a claim by the holder is
# idempotent, so this is a no-op in a full run.
# lease_dir <owner/repo>: the anchor directory of the lease holding it (its `lease`, its HALT).
lease_dir() { dirname "$(grep -lx "repo=$1" "$ISSUE_WAVE_STATE"/leases/*/lease)"; }
need_lease() { "$FW" claim --repos example/project >/dev/null || ko "could not claim the coordinator lease (setup, not the launcher)"; }
# git_dir_repo <case>: a clone at $git_dir_repo, the case's own, on a branch no other repository has
# and with a commit of its origin still unfetched. No case names it to the launcher: with
# GIT_DIR=$git_dir_repo/.git, a far side that follows its caller's git variables reads or moves it
# (ludics#2042). git_dir_repo_unmoved: its refs are as they were made.
git_dir_repo() {
  git_dir_repo="$TMP/git-dir-$1"
  git init -q -b main "$git_dir_repo-up" && git -C "$git_dir_repo-up" commit -q --allow-empty -m one &&
    git clone --no-local -q "$git_dir_repo-up" "$git_dir_repo" && git -C "$git_dir_repo" checkout -q -b foreign-branch &&
    git -C "$git_dir_repo-up" commit -q --allow-empty -m two || ko "could not make the caller's repository (setup, not the launcher)"
  git_dir_refs=$(git -C "$git_dir_repo" show-ref --head)
}
git_dir_repo_unmoved() { [ -n "$git_dir_refs" ] && [ "$(git -C "$git_dir_repo" show-ref --head)" = "$git_dir_refs" ]; }
REPLY_WAIT=90   # seconds: for a reply, and for an echo where a case pins `delivered`
# end_worker <worker>: end its session, by its exact name, then the CLI and the feeder if they
# outlived it: the pids the fake claude and run.sh recorded, each only while its command line still
# holds this session's id or this record's input path, literally. Boundary: a codex or agy worker
# records no pid, so its session is all this ends.
end_worker() {
  local d="$ISSUE_WAVE_STATE/workers/$1" sid p
  sid=$(sed -n 's/^session=//p' "$d/meta")
  "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" kill-session -t "=iw-${1//./+}"
  p=$(cat "$TMP/cli-pids/${sid:-none}") && case "$(ps -ww -o command= -p "$p")" in *"$sid"*) kill -KILL "$p" ;; esac
  p=$(cat "$d/feeder.pid") && case "$(ps -ww -o command= -p "$p")" in *tail*"$d/input.jsonl"*) kill -KILL "$p" ;; esac
}
# within <worker> <attach command...>: an attach with a bound. attach waits for as long as its worker
# runs, so a message the CLI lost held a section to its watchdog (ludics#1788). Past REPLY_WAIT the
# worker is ended, which ends the attach, and named in $TMP/overdue, which fails the section even
# where the caller drops the verdict (section_left). In a section that ends at its first failure the
# exit ends it here, or fails the `expect` that runs this in its $(...), which ends it.
# With a different worker state, set ISSUE_WAVE_STATE on within too: end_worker reads it.
within() {
  local w="$1" bound wrc; shift
  rm -f "$TMP/overdue.$w"
  ( trap 'kill "$nap"; exit' TERM; sleep "$REPLY_WAIT" & nap=$!; wait "$nap"
    trap '' TERM; echo "$w" | tee "$TMP/overdue.$w" >> "$TMP/overdue"; end_worker "$w" ) >/dev/null 2>&1 &
  bound=$!
  "$@"; wrc=$?
  kill "$bound" 2>/dev/null; wait "$bound" 2>/dev/null
  [ -e "$TMP/overdue.$w" ] || return "$wrc"
  echo "($w gave no reply within ${REPLY_WAIT}s: the test ended it)"
  [ -z "$SECTION_ENDS" ] || exit 125
  return 125
}
# streamed <worker> <text>: wait until the worker's stream holds the text, REPLY_WAIT at most.
streamed() {
  local t0=$SECONDS
  until grep -qF -- "$2" "$ISSUE_WAVE_STATE/workers/$1/stream.jsonl" 2>/dev/null; do
    [ $((SECONDS - t0)) -lt "$REPLY_WAIT" ] || { ko "$1 did not stream $2 within ${REPLY_WAIT}s"; return 1; }
    sleep 0.25
  done
}
# echoed <worker>: ...the echo of its latest input line: the feeder is up and the CLI has read it.
echoed() { streamed "$1" "\"uuid\":\"$(tail -n 1 "$ISSUE_WAVE_STATE/workers/$1/input.jsonl" | jq -r .uuid)\""; }
# settle <name>: wait for the worker's turn to end, then end the worker. A claude worker's process
# outlives its turns (ludics-lite#259) and an IDLE one still owns its worktree, so a case that
# needs it finished closes it; for a worker that already ended, close prints its verdict.
settle() { within "$1" "$FW" attach testbox "$1" --interval 1 >/dev/null 2>&1; "$FW" close testbox "$1" >/dev/null 2>&1; }
# orphan_cli <worker> <seconds>: stand in for a CLI that outlived its tmux session, a process whose
# command line carries the worker's record. Call it with `&`. A TERM ends its sleep with it: a plain
# `bash -c 'sleep N; :'` dies alone and leaves the sleep in the run's process group (ludics#924).
orphan_cli() {
  # shellcheck disable=SC2016 # the stand-in's own shell expands these
  exec bash -c 'trap "kill \$! 2>/dev/null; exit 0" TERM; sleep '"$2"' & wait' claude "$ISSUE_WAVE_STATE/workers/$1/" >/dev/null 2>&1
}
# halt_id: the standing halt's generation, as `halted` prints its marker (registry.py's halt_generation).
halt_id() { "$FW" halted | sed -n 's/^HALTED.* id=\([^ ]*\) .*$/\1/p'; }
# need_worker <name>: a finished worker and its worktree, as the launch section leaves behind for
# the sections that read one. A no-op once that section has run.
need_worker() {
  [ -d "$ISSUE_WAVE_STATE/workers/$1" ] && return 0
  need_lease
  "$FW" launch testbox "$1" --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch "claude/$1" >/dev/null &&
    settle "$1" && [ -f "$ISSUE_WAVE_STATE/workers/$1/exit" ] ||
    ko "could not prepare worker $1 (setup, not the launcher)"
}

section "base gate" && {
need_lease
for verdict in 1 3 4; do
  expect "native gate blocks base exit $verdict with diagnostics" 1 "job broken; first red commit deadbee" -- \
    env SHIM_BASE_RC="$verdict" SHIM_BASE_MESSAGE="job broken; first red commit deadbee" "$FW" gate --target-repo example/project --base-branch topic
  expect "CLI blocks base exit $verdict before creating worker" 1 "dispatch blocked" -- \
    env SHIM_BASE_RC="$verdict" "$FW" launch testbox base-red --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/base-red
  [ ! -e "$ISSUE_WAVE_STATE/workers/base-red" ] && [ ! -e "$proj-worktrees/base-red" ] && ok "refusal left no worker or checkout" || ko "base refusal wrote worker state"
done
expect "native green pins target and wait despite ambient settings" 0 "BASE GREEN" -- env REPO=wrong/repo SHIP_PR_BASE_ABSENT_GRACE=0 SHIP_PR_ADVISORY_CHECKS=.* SHIP_PR_TEST_SOURCE_ONLY=1 SHIP_PR_CHECKS_INTERVAL=0 SHIP_PR_CHECKS_WAIT=0 SHIP_PR_CHECKS_HEARTBEAT=0 SHIP_PR_API_ATTEMPTS=0 SHIP_PR_API_BACKOFF=0 "$FW" gate --target-repo example/project --base-branch topic
expect "missing repository refuses" 2 "--target-repo" -- "$FW" gate
expect "triage force cannot bypass red base" 1 "dispatch blocked" -- env SHIM_BASE_RC=1 "$FW" gate --target-repo example/project --force
expect "explicit red triage override passes with reason" 0 "BASE TRIAGE OVERRIDE: example/project default branch: fix broken job" -- env SHIM_BASE_RC=1 "$FW" gate --target-repo example/project --force --allow-red-base 'fix broken job'
expect "override needs force" 2 "requires --force" -- "$FW" gate --target-repo example/project --allow-red-base fix
for verdict in 3 4; do
  expect "triage cannot override unknown $verdict" 1 "dispatch blocked" -- env SHIM_BASE_RC="$verdict" "$FW" gate --target-repo example/project --force --allow-red-base fix
done
expect "missing helper refuses with unknown diagnostic" 1 "checker missing" -- env SHIM_BASE_RC=0 bash -c 'mv "$1" "$1.saved"; "$2" gate --target-repo example/project; rc=$?; mv "$1.saved" "$1"; exit "$rc"' _ "$TMP/dispatcher/ship-pr/scripts/pr-review.sh" "$FW"
# Installed, the script is reached through ~/.claude/skills/issue-wave, a symlink: ship-pr's helper
# is found from the checkout the link points into, not beside the link, so a skills directory that
# holds no ship-pr link of its own still reaches it. A plain `cd` passes that alone -- bash retries a
# logical path that does not exist as a physical one -- so the decoy is what tells the two apart: a
# ship-pr beside the link that is some other checkout's, which a collapsed `..` would find first.
mkdir -p "$TMP/lone-skills" && ln -s "$TMP/dispatcher/issue-wave" "$TMP/lone-skills/issue-wave"
expect "the gate finds ship-pr's helper through an issue-wave symlink alone" 0 "BASE GREEN" -- \
  "$TMP/lone-skills/issue-wave/scripts/fleet-worker.sh" gate --target-repo example/project --base-branch topic
mkdir -p "$TMP/lone-skills/ship-pr/scripts" && printf '#!/usr/bin/env bash\necho "DECOY CHECKER"; exit 1\n' > "$TMP/lone-skills/ship-pr/scripts/pr-review.sh" &&
  chmod +x "$TMP/lone-skills/ship-pr/scripts/pr-review.sh" || ko "could not plant the decoy ship-pr (setup)"
expect "...and from that checkout, not from a ship-pr beside the link" 0 "BASE GREEN" -- \
  "$TMP/lone-skills/issue-wave/scripts/fleet-worker.sh" gate --target-repo example/project --base-branch topic
grep -q "DECOY" <<<"$out" && ko "the gate read the decoy checker beside the link: $out" || ok "...and the decoy was never read"
grep -Fxq -- '--repo example/project base topic --wait=360 --interim --advisory-red FILE grace=300 interval=60' "$BASE_CALL_LOG" && ok "explicit native branch passed to coordinator helper" || ko "native branch lost"
grep -Fxq -- '--repo example/project base master --wait=0 --interim --snapshot --advisory-red FILE grace=300 interval=60' "$BASE_CALL_LOG" && ok "worktree base branch passed to coordinator helper" || ko "worktree base lost"
# The value itself, and the relation behind it: 360 is 300 + 60, a whole round of margin over the
# grace. `--wait=301` left a one-second margin that one round's API latency swallowed, so the gate
# reached its ceiling and refused dispatch for a docs-only tip the next round would have settled
# (ludics-lite#175); the checker now warns loudly about that band, and nothing here may spell it.
grep -q -- '--wait=301 ' "$BASE_CALL_LOG" && ko "the hand-spelled 301 ceiling is back" || ok "no base read carries a ceiling inside the grace's own round"
# #1154: the driver's one-shot gate keeps the native coordinator's base observer free.
expect "a one-shot gate admits a green without the base polling wait" 0 "BASE GREEN" -- \
  "$FW" gate --target-repo example/project --base-branch topic --no-wait
grep -Fxq -- '--repo example/project base topic --wait=0 --interim --snapshot --advisory-red FILE grace=300 interval=60' "$BASE_CALL_LOG" &&
  ok "...the checker receives wait zero with the ordinary policy" || ko "one-shot checker arguments lost"
expect "a one-shot gate without a verdict refuses this tick" 4 "base checker exit 4" -- \
  env SHIM_BASE_RC=4 "$FW" gate --target-repo example/project --no-wait
expect "a one-shot gate cannot start an outer polling loop" 2 "cannot be combined" -- \
  "$FW" gate --target-repo example/project --no-wait --wait 600
# The shim must reject a plain nonwaiting read too: it does not preserve tip admission.
printf '%s\n' '' > "$TMP/one-shot-advisory"
ONE_SHOT_CHECKER=(env -u SHIP_PR_ADVISORY_CHECKS -u SHIP_PR_TEST_SOURCE_ONLY -u SHIP_PR_CHECKS_WAIT
  -u SHIP_PR_CHECKS_HEARTBEAT -u SHIP_PR_API_ATTEMPTS -u SHIP_PR_API_BACKOFF
  SHIP_PR_BASE_ABSENT_GRACE=300 SHIP_PR_CHECKS_INTERVAL=60
  "$TMP/dispatcher/ship-pr/scripts/pr-review.sh" --repo example/project base topic --wait=0
  --interim --advisory-red "$TMP/one-shot-advisory")
expect "the one-shot shim control accepts snapshot admission" 0 "BASE GREEN" -- "${ONE_SHOT_CHECKER[@]}" --snapshot
expect "the one-shot shim refuses plain wait zero without snapshot admission" 4 "" -- "${ONE_SHOT_CHECKER[@]}"
# A red only in jobs the repository's advisory file names (ludics-lite#651) is the checker's to
# take out of the verdict under --advisory-red, and it hands the jobs back in the file at its
# green: the gate admits and names each one. The checker's side -- which red is advisory-only,
# and that a required red or an unreadable list keeps the red -- is pinned in
# test-pr-review-base-red.sh; what is here is the gate reading the file, fail closed.
adv_sha=0123456789abcdef0123456789abcdef01234567
adv_row='{"workflow":"skill scripts","sha":"'"$adv_sha"'","run":"7","job":"bash 3.2 suites, a (macos)","conclusion":"failure"}'
expect "an advisory-only red is admitted, each job named with its commit" 0 \
  "ADVISORY-RED: 'bash 3.2 suites, a (macos)' at $adv_sha; launching" -- \
  env SHIM_BASE_ADVISORY_RED="[$adv_row,${adv_row/a (macos)/b (macos)}]" "$FW" gate --target-repo example/project --base-branch topic
grep -Fq "ADVISORY-RED: 'bash 3.2 suites, b (macos)' at $adv_sha; launching" <<<"$out" && ok "...one line per job" || ko "the second job was not named: $out"
expect "a green with no advisory red names none" 0 "BASE GREEN" -- "$FW" gate --target-repo example/project --base-branch topic
grep -q "ADVISORY-RED" <<<"$out" && ko "a plain green printed an advisory line: $out" || ok "...and prints no ADVISORY-RED line"
for bad in '' '{}' '[{"job":"x"}]' '[{"job":"","sha":"'"$adv_sha"'"}]' 'not json'; do
  expect "a green whose advisory-red file reads $(printf %q "$bad") refuses" 1 "without a readable advisory-red record" -- \
    env SHIM_BASE_ADVISORY_RED="$bad" "$FW" gate --target-repo example/project --base-branch topic
done
expect "an advisory-only red launches through the CLI too" 0 "ADVISORY-RED: 'bash 3.2 suites, a (macos)' at $adv_sha; launching" -- \
  env SHIM_BASE_ADVISORY_RED="[$adv_row]" "$FW" launch testbox advisory-red --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/advisory-red
settle advisory-red
original_base=$(git -C "$proj" rev-parse origin/master)
later_base=$(git -C "$proj" commit-tree 'HEAD^{tree}' -p HEAD -m later)
expect "new worktree uses confirmed SHA despite later ref movement" 0 "LAUNCHED testbox/pinned-base" -- env SHIM_MOVE_REF_AFTER_CONFIRM="$later_base" "$FW" launch testbox pinned-base --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/pinned-base
settle pinned-base
[ "$(git -C "$proj-worktrees/pinned-base" rev-parse HEAD)" = "$original_base" ] && ok "worktree starts from pinned SHA" || ko "worktree followed moving ref"
git -C "$proj" update-ref refs/remotes/origin/master "$original_base"
expect "target movement refuses new worktree" 1 "differs from fetched base" -- env SHIM_BASE_TIP=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa "$FW" launch testbox moved-base --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/moved-base
[ ! -e "$proj-worktrees/moved-base" ] && ok "moved base created no worktree" || ko "moved base created worktree"
expect "unreadable target confirmation blocks" 1 "cannot confirm" -- env SHIM_BASE_TIP_FAIL=1 "$FW" launch testbox unread-base --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/unread-base
expect "base read follows freshness preflight" 1 "dispatch blocked" -- env SHIM_BASE_REQUIRE_PREFLIGHT="$TMP/preflight-ran" SHIM_BASE_RC=1 "$FW" launch testbox base-order --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
# `gate --wait <seconds>` (#872) reads again after a NO VERDICT (the checker's exit 4), the refusal
# a merge burst hands every first read, until a read passes, a refusal no re-read lifts arrives,
# or the deadline runs out. FLEET_GATE_REREAD_INTERVAL shortens the pause between reads.
pending_msg="example/project topic: NO VERDICT YET (tip abcdef12) — pending: a run is in flight"
reads() { grep -c -- ' base topic --wait=' "$BASE_CALL_LOG"; }
printf '4\n4\n' > "$TMP/base-rcs"
: > "$BASE_CALL_LOG"
expect "gate --wait reads again through a NO VERDICT until the base passes" 0 "BASE GREEN" -- \
  env SHIM_BASE_RCS="$TMP/base-rcs" FLEET_GATE_REREAD_INTERVAL=0 "$FW" gate --target-repo example/project --base-branch topic --wait 600
[ "$(reads)" = 3 ] && ok "...three reads, the third green" || ko "not three reads: $(cat "$BASE_CALL_LOG")"
[ "$(grep -c '^GATE WAIT native-worker: example/project topic: read [12] refused for now' <<<"$out")" = 2 ] \
  && ok "...one GATE WAIT line per re-read" || ko "GATE WAIT lines: $out"
for verdict in 1 3; do
  : > "$BASE_CALL_LOG"
  expect "gate --wait ends at once on base exit $verdict" 1 "base checker exit $verdict" -- \
    env SHIM_BASE_RC="$verdict" FLEET_GATE_REREAD_INTERVAL=0 "$FW" gate --target-repo example/project --base-branch topic --wait 600
  [ "$(reads)" = 1 ] && ! grep -q 'GATE WAIT' <<<"$out" && ok "...after one read, no wait" || ko "exit $verdict was waited on: $out"
done
: > "$BASE_CALL_LOG"
expect "gate --wait runs out with the last read's reason" 1 \
  "^GATE REFUSED native-worker: example/project topic: --wait 2s ran out after [0-9][0-9]* read(s); the last refused: $pending_msg\$" -- \
  env SHIM_BASE_RC=4 SHIM_BASE_MESSAGE="$pending_msg" FLEET_GATE_REREAD_INTERVAL=0 "$FW" gate --target-repo example/project --base-branch topic --wait 2
[ "$(reads)" -ge 2 ] && ok "...having read again before the deadline" || ko "no re-read before the deadline: $(cat "$BASE_CALL_LOG")"
: > "$BASE_CALL_LOG"
expect "gate --wait makes no re-read its pause would start past the deadline" 1 "ran out after 1 read(s)" -- \
  env SHIM_BASE_RC=4 FLEET_GATE_REREAD_INTERVAL=30 "$FW" gate --target-repo example/project --base-branch topic --wait 20
[ "$(reads)" = 1 ] && ! grep -q 'GATE WAIT' <<<"$out" && ok "...and refuses then, without pausing" || ko "a re-read past the deadline: $out"
: > "$BASE_CALL_LOG"
expect "a halt recorded during a --wait read ends the wait at once" 1 "GATE REFUSED native-worker: launches halted -- .*halted mid-wait" -- \
  env SHIM_BASE_RC=4 SHIM_BASE_HALT="halted mid-wait" FLEET_GATE_REREAD_INTERVAL=0 "$FW" gate --target-repo example/project --base-branch topic --wait 600
[ "$(reads)" = 1 ] && ! grep -q 'GATE WAIT' <<<"$out" && ok "...before any pause" || ko "the halt was waited through: $out"
"$FW" resume-launches >/dev/null
expect "gate --wait refuses a malformed deadline" 2 "gate: --wait takes a whole number of seconds" -- "$FW" gate --target-repo example/project --wait 0
expect "gate refuses a malformed re-read interval" 2 "FLEET_GATE_REREAD_INTERVAL must be" -- env FLEET_GATE_REREAD_INTERVAL=soon "$FW" gate --target-repo example/project
# THE ONE-MACHINE RULE (lease.py, ludics#1562): a second coordinator's lease on this same machine
# whose set holds the skills repository refuses `gate` and `launch`, naming that lease and its
# holder; its release lets the next gate pass. One on another machine (a planted lease: claim
# records this box's hostname) warns on stderr and admits. Neither set holding it is silent.
expect "a lone lease passes the gate with no one-machine message" 0 "BASE GREEN" -- "$FW" gate --target-repo example/project --base-branch topic
grep -q "NOTE\|lease .* of " <<<"$out" && ko "a lone lease drew a one-machine line: $out" || ok "...and says nothing of other leases"
env FLEET_COORDINATOR=peer-same "$FW" claim --repos lukstafi/ludics >/dev/null || ko "could not claim the peer's lease (setup)"
same_host=$(sed -n 's/^host=//p' "$(lease_dir lukstafi/ludics)/lease")
expect "a same-machine lease on the skills repository refuses the gate, naming it and its holder" 1 \
  "^GATE REFUSED native-worker: lease [^ ]* of $same_host since [^ ]* \[lukstafi/ludics\] is held on [^,]*, this coordinator's machine too, and its set holds the skills repository lukstafi/ludics" -- \
  "$FW" gate --target-repo example/project --base-branch topic
expect "...and refuses a launch" 1 "LAUNCH REFUSED testbox/one-machine: lease [^ ]* of $same_host" -- \
  "$FW" launch testbox one-machine --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/one-machine
[ ! -e "$ISSUE_WAVE_STATE/workers/one-machine" ] && [ ! -e "$proj-worktrees/one-machine" ] && ok "...which wrote no worker or checkout" || ko "the refused launch wrote worker state"
expect "...as it refuses the peer, from its side" 1 "GATE REFUSED native-worker: lease [^ ]* of [^ ]*/test-coordinator since [^ ]* \[example/project\] is held on [^,]*, this coordinator's machine too, and your set holds" -- \
  env FLEET_COORDINATOR=peer-same "$FW" gate --target-repo lukstafi/ludics --base-branch topic
env FLEET_COORDINATOR=peer-same "$FW" release >/dev/null || ko "could not release the peer's lease (setup)"
expect "the peer's release lets the next gate pass" 0 "BASE GREEN" -- "$FW" gate --target-repo example/project --base-branch topic
env FLEET_COORDINATOR=peer-plain "$FW" claim --repos example/other >/dev/null || ko "could not claim the plain peer's lease (setup)"
expect "a same-machine lease with neither set holding the skills repository is silent" 0 "BASE GREEN" -- "$FW" gate --target-repo example/project --base-branch topic
grep -q "NOTE\|REFUSED" <<<"$out" && ko "neither set holds it, yet: $out" || ok "...no one-machine line"
env FLEET_COORDINATOR=peer-plain "$FW" release >/dev/null || ko "could not release the plain peer's lease (setup)"
far="$ISSUE_WAVE_STATE/leases/far-peer"; mkdir -p "$far"
printf 'host=elsewhere-box/session-far\ntoken=far-token\nsince=2026-12-08T00:00:00Z\nrepo=lukstafi/ludics\n' > "$far/lease"
expect "a lease on another machine warns, naming it, and admits" 0 \
  "^GATE NOTE native-worker: lease far-peer of elsewhere-box/session-far since 2026-12-08T00:00:00Z \[lukstafi/ludics\] is held on elsewhere-box, another machine" -- \
  "$FW" gate --target-repo example/project --base-branch topic
grep -q "BASE GREEN" <<<"$out" && ok "...through to the base read" || ko "the warned gate did not reach its base read: $out"
rm -rf "${far:?}"
"$FW" release >/dev/null
}

section "coordinator lease" && {
expect "no identity at all is refused, not guessed" 2 "no coordinator identity" -- env -u FLEET_COORDINATOR "$FW" claim --repos example/project
expect "a Codex thread id supplies the coordinator identity" 3 "nobody holds a lease" -- \
  env -u FLEET_COORDINATOR CODEX_THREAD_ID=test-thread "$FW" coordinator
expect "an Antigravity conversation id supplies the coordinator identity" 3 "nobody holds a lease" -- \
  env -u FLEET_COORDINATOR ANTIGRAVITY_CONVERSATION_ID=test-conv "$FW" coordinator
mkdir "$ISSUE_WAVE_STATE/COORDINATOR.lock" 2>/dev/null || { mkdir -p "$ISSUE_WAVE_STATE"; mkdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"; }
expect "a first claim also waits on the lease lock and fails after the bound" 1 "CLAIM FAILED: lease lock" -- env FLEET_LOCK_WAIT=1 "$FW" claim --repos example/project
rmdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
expect "coordinator: nobody yet, exit 3" 3 "nobody holds a lease" -- "$FW" coordinator
expect "claim takes the lease" 0 "CLAIMED coordinator lease on testbox" -- "$FW" claim --repos example/project
# Reproduce the holder's release after the real mkdir loses, before take_lock can see the lock.
mkdir "$TMP/bin-release-lock" "$ISSUE_WAVE_STATE/COORDINATOR.lock"
cat > "$TMP/bin-release-lock/mkdir" <<EOF
#!/usr/bin/env bash
if [ "\$#" -eq 1 ] && [ "\$1" = "\$ISSUE_WAVE_STATE/COORDINATOR.lock" ] && [ -d "\$1" ]; then
  "$REAL_MKDIR" "\$@" && exit 0
  rmdir "\$1" || exit 2
  exit 1
fi
exec "$REAL_MKDIR" "\$@"
EOF
chmod +x "$TMP/bin-release-lock/mkdir"
expect "claim takes the lock when it is released just after mkdir fails" 0 "CLAIMED already held" -- \
  env PATH="$TMP/bin-release-lock:$PATH" FLEET_LOCK_WAIT=0 "$FW" claim --repos example/project
expect "claim again is idempotent for the holder" 0 "CLAIMED already held" -- "$FW" claim --repos example/project
expect "coordinator: me" 0 "COORDINATOR: you" -- "$FW" coordinator
expect "a second coordinator's claim on a held repository is refused, naming it and its holder" 1 \
  "CLAIM REFUSED: example/project is in the lease of .*/test-coordinator since .* \[example/project\]" -- "${B[@]}" claim --repos example/project
expect "...however the repository is cased, as GitHub compares names" 1 "CLAIM REFUSED: example/project is in the lease of" -- "${B[@]}" claim --repos Example/Project
expect "...and a set that overlaps it is refused whole" 1 "CLAIM REFUSED: example/project is in the lease of" -- "${B[@]}" claim --repos example/free,example/project
expect "......nothing of it claimed" 1 "(not you)" -- "${B[@]}" coordinator
expect "a coordinator with no lease cannot halt" 1 "HALT REFUSED fleet: you hold no coordinator lease" -- "${B[@]}" halt "not mine"
expect "claim names its repositories" 2 "claim: expected --repos <owner/repo>" -- "$FW" claim
expect "...each one owner/repo" 2 "claim: expected --repos <owner/repo>" -- "$FW" claim --repos example
mkdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
expect "resume-launches waits for the lease lock and fails after the bound" 1 "RESUME-LAUNCHES FAILED: lease lock" -- env FLEET_LOCK_WAIT=1 "$FW" resume-launches
rmdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
expect "release by a coordinator with no lease removes nothing" 0 "^RELEASE: you hold no lease$" -- "${B[@]}" release
expect "...the holder still holds" 0 "COORDINATOR: you" -- "$FW" coordinator
expect "--take adopts the lease" 0 "CLAIMED (adopted) coordinator lease" -- "${B[@]}" claim --take --repos example/project
expect "the previous holder now sees the lease as not theirs" 1 "(not you)" -- "$FW" coordinator
expect "...and takes it back with --take" 0 "CLAIMED (adopted)" -- "$FW" claim --take --repos example/project
expect "another session on the same box (same state dir) is not the holder" 1 "CLAIM REFUSED" -- env FLEET_COORDINATOR=other-session "$FW" claim --repos example/project
expect "...and cannot launch through the holder's token" 1 "you hold no coordinator lease" -- env FLEET_COORDINATOR=other-session "$FW" launch testbox nope --target-repo example/project --kind claude --brief /dev/null --cwd "$TMP"
# Two adopters at once: the takeover lock serializes them, exactly one holds afterwards.
env FLEET_COORDINATOR=race-a "$FW" claim --take --repos example/project >"$TMP/race-a.out" 2>&1 & ra=$!
env FLEET_COORDINATOR=race-b "$FW" claim --take --repos example/project >"$TMP/race-b.out" 2>&1 & rb=$!
wait "$ra" "$rb"
holders=0
ra=$(env FLEET_COORDINATOR=race-a "$FW" coordinator 2>&1); grep -q "COORDINATOR: you" <<<"$ra" && holders=$((holders + 1))
rb=$(env FLEET_COORDINATOR=race-b "$FW" coordinator 2>&1); grep -q "COORDINATOR: you" <<<"$rb" && holders=$((holders + 1))
[ "$holders" -eq 1 ] && ok "concurrent takeovers leave exactly one holder" || ko "concurrent takeovers: $holders holders -- $(cat "$TMP/race-a.out" "$TMP/race-b.out")"
[ -d "$ISSUE_WAVE_STATE/COORDINATOR.lock" ] && ko "takeover lock left behind" || ok "takeover lock released"
mkdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
expect "a held lease lock makes --take fail after the bounded wait" 1 "CLAIM FAILED: lease lock" -- env FLEET_LOCK_WAIT=1 "$FW" claim --take --repos example/project
expect "release under a held lease lock fails after the bounded wait, not silently" 1 "RELEASE FAILED: lease lock" -- env FLEET_LOCK_WAIT=1 "$FW" release
rmdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
"$FW" claim --take --repos example/project >/dev/null
mkdir -p "$TMP/state-c"; : > "$TMP/state-c/tokens"
expect "a token that cannot be persisted refuses the claim" 1 "CLAIM REFUSED: cannot persist" -- env ISSUE_WAVE_STATE="$TMP/state-c" FLEET_ANCHOR_STATE="$ISSUE_WAVE_STATE" FLEET_COORDINATOR=c "$FW" claim --take --repos example/project
grep -qs '^token=$' "$ISSUE_WAVE_STATE"/leases/*/lease && ko "an empty token reached the lease" || ok "no empty-token lease was written"
"$FW" release >/dev/null 2>&1
env FLEET_COORDINATOR=fresh "$FW" claim --repos example/project >"$TMP/fresh-a.out" 2>&1 & fa=$!
env FLEET_COORDINATOR=fresh "$FW" claim --repos example/project >"$TMP/fresh-b.out" 2>&1 & fb=$!
wait "$fa" "$fb"
expect "two first claims of one new identity leave that identity holding" 0 "COORDINATOR: you" -- env FLEET_COORDINATOR=fresh "$FW" coordinator
env FLEET_COORDINATOR=fresh "$FW" release >/dev/null; "$FW" claim --repos example/project >/dev/null
expect "an identity outside the safe set is refused, not folded" 2 "coordinator identity 'team/a' must be" -- env FLEET_COORDINATOR=team/a "$FW" claim --repos example/project
chmod 555 "$ISSUE_WAVE_STATE"
expect "release on an unwritable anchor reports the cannot-create-lock diagnostic" 1 "RELEASE FAILED: lease lock on testbox: cannot create lock" -- "$FW" release
chmod 755 "$ISSUE_WAVE_STATE"
expect "release drops it" 0 "RELEASED coordinator lease" -- "$FW" release
expect "coordinator after release: nobody" 3 "nobody holds" -- "$FW" coordinator
# The lease lock is take_lock's: a lock whose recorded holder is dead (a coordinator killed mid
# mutation, a rebooted anchor) is reclaimed, not a wedge for every later claim.
mkdir "$ISSUE_WAVE_STATE/COORDINATOR.lock" && echo 999999 > "$ISSUE_WAVE_STATE/COORDINATOR.lock/pid"
expect "a lease lock left by a dead holder is reclaimed by the next claim" 0 "CLAIMED coordinator lease on testbox" -- env FLEET_LOCK_WAIT=1 "$FW" claim --repos example/project
[ -d "$ISSUE_WAVE_STATE/COORDINATOR.lock" ] && ko "the reclaimed lease lock was left behind" || ok "...and released afterwards"
"$FW" release >/dev/null
# A contender's ps has already read the process start that differs from the stale record.
# Delay delivery of that result until another real claim has reclaimed the lock, then keep
# that successor in its lease mutation until the later contender has answered.
race="$TMP/lease-reclaim"
lock="$ISSUE_WAVE_STATE/COORDINATOR.lock"
mkdir "$race" "$lock"
printf '%s\n' "$$" > "$lock/pid"
printf '%s\n' 'stale start' > "$lock/start"
real_mv=$(command -v mv)
cat > "$race/ps" <<'SH'
#!/usr/bin/env bash
if [ "$*" = "-o lstart= -p $RACE_STALE_PID" ] && [ ! -e "$RACE_DIR/stale-ready" ]; then
  observed=$("$RACE_PS" "$@") || exit 1
  : > "$RACE_DIR/stale-ready"
  for _ in $(seq 200); do
    if [ -e "$RACE_DIR/resume-stale" ]; then printf '%s\n' "$observed"; exit 0; fi
    sleep 0.1
  done
  exit 1
fi
exec "$RACE_PS" "$@"
SH
cat > "$race/mv" <<'SH'
#!/usr/bin/env bash
if [ -z "$RACE_STALE_PID" ] && [ "$#" -eq 3 ] && [[ "$3" == "$ISSUE_WAVE_STATE"/leases/*/lease ]]; then
  : > "$RACE_DIR/successor-ready"
  for _ in $(seq 200); do
    if [ -e "$RACE_DIR/resume-successor" ]; then exec "$RACE_MV" "$@"; fi
    sleep 0.1
  done
  exit 1
fi
exec "$RACE_MV" "$@"
SH
chmod +x "$race/ps" "$race/mv"
env PATH="$race:$PATH" RACE_DIR="$race" RACE_PS="$REAL_PS" RACE_MV="$real_mv" \
  RACE_STALE_PID="$$" FLEET_LOCK_WAIT=0 "$FW" claim --repos example/project > "$race/stale.out" 2>&1 &
later=$!
for _ in $(seq 200); do [ -e "$race/stale-ready" ] && break; sleep 0.1; done
[ -e "$race/stale-ready" ] || ko "the later contender never read the stale holder's process start"
# The successor needs the mv shim but must read the stale holder's process start without pausing.
env PATH="$race:$PATH" RACE_DIR="$race" RACE_PS="$REAL_PS" RACE_MV="$real_mv" \
  RACE_STALE_PID= FLEET_LOCK_WAIT=0 "$FW" claim --repos example/project > "$race/successor.out" 2>&1 &
successor=$!
for _ in $(seq 200); do [ -e "$race/successor-ready" ] && break; sleep 0.1; done
[ -e "$race/successor-ready" ] || ko "the successor never entered the lease mutation"
successor_pid=$(cat "$lock/pid" 2>/dev/null)
successor_start=$(cat "$lock/start" 2>/dev/null)
: > "$race/resume-stale"
wait "$later"; later_rc=$?
if [ "$later_rc" -eq 1 ] && [ -n "$successor_pid" ] &&
   grep -q "lock .* held by pid $successor_pid for 0s" "$race/stale.out"; then
  ok "a stale contender reports the successor as the holder"
else
  ko "a stale contender did not report the successor as the holder (exit $later_rc): $(cat "$race/stale.out")"
fi
if [ -n "$successor_start" ] && [ "$(cat "$lock/pid" 2>/dev/null)" = "$successor_pid" ] &&
   [ "$(cat "$lock/start" 2>/dev/null)" = "$successor_start" ]; then
  ok "the stale contender leaves the successor's pid and start intact"
else
  ko "the stale contender changed the successor's pid or start"
fi
: > "$race/resume-successor"
wait "$successor" && ok "the successor completes its lease mutation" ||
  ko "the successor failed to claim: $(cat "$race/successor.out")"
"$FW" release >/dev/null
expect "claim refuses an unknown option" 2 "claim: unknown option --tak" -- "$FW" claim --tak
# Lease and halt live on the anchor: one that does not answer is unreachable (exit 4), never a
# refusal or a verdict about the lease.
for verb in "claim --repos example/project" release coordinator; do
  label=$(printf '%s' "${verb%% *}" | tr 'a-z' 'A-Z')
  # shellcheck disable=SC2086  # the verb and its option are two words
  expect "${verb%% *} against an anchor that does not answer is unreachable" 4 "^$label UNREACHABLE far-anchor$" -- env FLEET_ANCHOR=far-anchor "$FW" $verb
done
chmod 555 "$ISSUE_WAVE_STATE/leases"
expect "a claim that cannot write the lease fails, not CLAIMED" 1 "CLAIM FAILED: could not write" -- "$FW" claim --repos example/project
chmod 755 "$ISSUE_WAVE_STATE/leases"
"${B[@]}" claim --repos example/project >/dev/null
chmod 555 "$(lease_dir example/project)"
expect "claim --take that cannot write the lease fails too" 1 "CLAIM FAILED: could not write" -- "$FW" claim --take --repos example/project
chmod 755 "$(lease_dir example/project)"
expect "...and the lease it would have adopted is intact" 0 "COORDINATOR: you" -- "${B[@]}" coordinator
"${B[@]}" release >/dev/null

"$FW" claim --repos example/project >/dev/null
# A repository is shown free only by reading every lease: an entry that is there and is no readable
# regular file refuses the claim and reads as unread to the observers, never as holding nothing.
held=$(lease_dir example/project); odd="$ISSUE_WAVE_STATE/leases/odd"
for shape in unreadable directory dangling; do
  case "$shape" in
    unreadable) [ "$(id -u)" != 0 ] || continue; chmod 000 "$held/lease" ;;
    directory) mkdir -p "$odd/lease" ;;
    dangling) mkdir -p "$odd" && ln -s nowhere "$odd/lease" ;;
  esac
  expect "a lease entry that is $shape refuses every claim" 1 "CLAIM FAILED: cannot read every lease under .* so no repository can be shown free" -- "${B[@]}" claim --repos example/other
  expect "...and status --json reads the leases as unread, exit 3" 3 '"leases": null' -- env -u FLEET_COORDINATOR "$FW" status --json
  expect "...and coordinator says so, never nobody" 1 "COORDINATOR: cannot read every lease under" -- "${B[@]}" coordinator
  if [ "$shape" = unreadable ]; then
    # The entry not read may be the holder's own lease, so its loss is unproven: exit 1, never the
    # lost lease status, from the mutation prelude and the gate alike (ludics#1462).
    expect "...and its holder's lease mutation refuses with exit 1, never the lost lease status" 1 \
      "^BOARD REFUSED fleet: cannot read every lease under .* so whether you still hold one is unknown$" -- \
      "$FW" --lease-status board set --create --new-row lt t1 state=pending
    expect "......and so does its gate" 1 "^GATE REFUSED native-worker: cannot read every lease under .* so whether you still hold one is unknown$" -- \
      "$FW" --lease-status gate --target-repo example/project
  else
    # Only a store that needs the unread lease's facts refuses (THE LEASE FACTS, ludics#1462).
    expect "...yet its holder still halts the fleet beside it" 0 "^HALTED fleet-wide: " -- "$FW" halt --fleet "beside an unread lease"
    "$FW" resume-launches --fleet >/dev/null
    expect "...and writes its own board" 0 "^BOARD SET lt: " -- "$FW" board set --create --new-row lt t1 state=pending
    rm -f "$ISSUE_WAVE_STATE/boards/lt.json"
  fi
  chmod 644 "$held/lease"; rm -rf "${odd:?}"
done
rm -f "$ISSUE_WAVE_STATE/boards/lt.json"
expect "with every lease read and none the holder's, its lease mutation exits the lost lease status" 6 \
  "^BOARD REFUSED fleet: you hold no coordinator lease" -- "${B[@]}" --lease-status board set --create --new-row lt t1 state=pending
# THE LEASE FACTS past one environment entry's cap (128 KiB on Linux) reach the stores on their file
# descriptor 4 and no other process, so a store write, a halt, its lifting and the lock's release
# all still run beside them, each leaving no lease lock behind (ludics#1462). Long names, not many:
# every verb parses the file again, in time that grows with its lines times its size (ludics#1648).
big="$ISSUE_WAVE_STATE/leases/big"; mkdir -p "$big"
{ printf 'host=big\ntoken=big-token\nsince=s\n'; for i in $(seq 50); do printf 'repo=example/big-%02d-%04000d-end\n' "$i" 0; done; } > "$big/lease"
[ "$(wc -c < "$big/lease")" -gt 140000 ] || ko "the big lease is not past the cap (setup)"
no_lease_lock() { [ -e "$ISSUE_WAVE_STATE/COORDINATOR.lock" ] && ko "$1 left the lease lock behind" || ok "...$1 releasing the lease lock"; }
expect "a store write beside lease facts past an environment entry's cap" 0 "^BOARD SET lt: " -- "$FW" board set --create --new-row lt t1 state=pending
no_lease_lock "the write"
# The big lease's whole row reaches the store: a board it owns is refused naming its last repository.
jq '.lease = "big"' "$ISSUE_WAVE_STATE/boards/lt.json" > "$TMP/lt.json" && mv "$TMP/lt.json" "$ISSUE_WAVE_STATE/boards/lt.json"
expect "...whose facts reach the store whole: the big lease's board is refused, its set to the last repository" 1 \
  "the board of lt belongs to the lease of big since s \[example/big-01-0*-end .* example/big-50-0*-end\]; nothing written$" -- "$FW" board log lt "not mine"
no_lease_lock "the refused write"
expect "...and a fleet-wide halt" 0 "^HALTED fleet-wide: " -- "$FW" halt --fleet "beside a big lease"
no_lease_lock "the halt"
expect "...and its lifting" 0 "^RESUMED launches" -- "$FW" resume-launches --fleet
no_lease_lock "the lifting"
rm -rf "${big:?}"; rm -f "$ISSUE_WAVE_STATE/boards/lt.json"
"$FW" release >/dev/null

# Project-set leases (ludics#1429): coordinators with disjoint sets hold leases side by side.
C=(env FLEET_COORDINATOR=third "$FW")
"$FW" claim --repos example/project,example/extra >/dev/null
expect "release --help prints usage with a live lease" 0 "usage: fleet-worker.sh release .*--repos" -- "$FW" release --help
expect "unknown release option is a usage error" 2 "usage: fleet-worker.sh release" -- "$FW" release --repo example/project
expect "coordinator --help prints usage" 0 "usage: fleet-worker.sh coordinator" -- "$FW" coordinator --help
expect "coordinator refuses unexpected arguments" 2 "usage: fleet-worker.sh coordinator" -- "$FW" coordinator stray
expect "help and usage errors kept both repositories" 0 "^COORDINATOR: you, .* \[example/project example/extra\]$" -- "$FW" coordinator
expect "release one repository by name" 0 "RELEASED example/extra .*still held \[example/project\]" -- "$FW" release --repos Example/Extra
expect "another coordinator can claim the released repository" 0 "CLAIMED coordinator lease" -- "${B[@]}" claim --repos example/extra
expect "the retained repository stays fenced" 1 "CLAIM REFUSED: example/project is in the lease of" -- "${B[@]}" claim --repos example/project
expect "release the last repository by name" 0 "RELEASED coordinator lease .*\[example/extra\]" -- "${B[@]}" release --repos example/extra
expect "reclaim the released repository" 0 "added example/extra" -- "$FW" claim --repos example/extra
expect "a second coordinator claims a disjoint set beside the first" 0 "CLAIMED coordinator lease on testbox for .*: \[example/other\]" -- "${B[@]}" claim --repos example/other
expect "coordinator lists every lease, the caller's marked" 0 "^COORDINATOR: you, .* \[example/project example/extra\]$" -- "$FW" coordinator
grep -q "^COORDINATOR: .* \[example/other\] (not you)$" <<<"$out" && ok "...the other's with its set" || ko "the leases listed: $out"
expect "a claim by the holder grows its set by a free repository" 0 "added example/more -- now \[example/project example/extra example/more\]" -- "$FW" claim --repos example/more
expect "...and is refused a repository another lease holds, its own set kept" 1 "CLAIM REFUSED: example/other is in the lease of" -- "$FW" claim --repos example/new,example/other
expect "......with nothing added, and the core project still first however a later claim orders them" 0 \
  "CLAIMED already held .* \[example/project example/extra example/more\]$" -- "$FW" claim --repos example/more,example/project
expect "a holder cannot adopt a second lease" 1 "CLAIM REFUSED: you already hold a lease, \[example/other\]" -- "${B[@]}" claim --take --repos example/project
expect "--take of a free repository adopts nothing" 1 "CLAIM REFUSED: no lease holds example/free" -- "${C[@]}" claim --take --repos example/free
expect "--take across two leases is refused" 1 "CLAIM REFUSED: example/project and example/other are in two leases" -- "${C[@]}" claim --take --repos example/project,example/other
expect "--take adopts the one lease holding the repository, with its whole set" 0 \
  "CLAIMED (adopted) coordinator lease on testbox for .*/third: \[example/project example/extra example/more\] -- was .*/test-coordinator" -- "${C[@]}" claim --take --repos example/extra
expect "...and nothing else: the other lease still holds its own" 0 "^COORDINATOR: you, .* \[example/other\]$" -- "${B[@]}" coordinator
expect "...the previous holder holds none" 1 "(not you)" -- "$FW" coordinator
"${C[@]}" halt "red at abc1234" >/dev/null
expect "a wave's standing halt refuses its release" 1 "RELEASE REFUSED: this wave's halt stands" -- "${C[@]}" release
expect "...including a named release" 1 "RELEASE REFUSED: this wave's halt stands" -- "${C[@]}" release --repos example/extra
"${C[@]}" resume-launches >/dev/null
expect "...which goes through once the halt is lifted" 0 "RELEASED coordinator lease on testbox: \[example/project example/extra example/more\]" -- "${C[@]}" release
expect "...leaving the other wave's lease" 1 "\[example/other\] (not you)" -- "$FW" coordinator
"${B[@]}" release >/dev/null
[ -z "$(ls "$ISSUE_WAVE_STATE/leases")" ] && ok "released leases leave nothing behind" ||
  ko "left: $(ls -R "$ISSUE_WAVE_STATE/leases")"
}

# Since the split (ludics#1535, below) every preflight section has a name of its own, so each can
# be selected alone; `preflight` selects all four.
section "preflight (probes, reach, slots and box tools)" && {
expect "clean main on origin passes (claude, live probe via shim)" 0 "PREFLIGHT OK" -- "$FW" preflight testbox
expect "clean main passes for codex (live probe via shim)" 0 "PREFLIGHT OK" -- "$FW" preflight testbox --codex
# ludics#539: the probe is a turn in a tmux session, with the worker's args, and says what it ran.
expect "...naming the codex a tmux session resolved, and its version" 0 "PREFLIGHT OK.*(codex in a tmux session: .*/bin/codex (codex-cli 0.0.0-shim))" -- "$FW" preflight testbox --codex --no-cross
expect "a model the box's codex cannot serve refuses the codex preflight given those args" 1 "codex cannot run headless in a tmux session with -m gpt-unservable: \"message\":\"The gpt-unservable model is not supported\"" -- \
  "$FW" preflight testbox --codex --no-cross -- -m gpt-unservable
expect "codex args go with --codex only" 2 "goes with --codex" -- "$FW" preflight testbox --no-cross -- -m gpt-6.1-sol
# ludics#1490: zsh's unsplit `$a` made one box word of "<box> --codex"; ssh refused it as a host name and
# the 255 read as UNREACHABLE. A box word outside the fleet is refused by name, before any ssh.
expect "a box word carrying its option is refused by name, not reported UNREACHABLE" 2 "preflight: 'otherbox --codex' is no box of this fleet (FLEET_BOXES: testbox otherbox); a box and its options go as separate words" -- \
  env FLEET_BOXES="testbox otherbox" "$FW" preflight "otherbox --codex" --no-cross
expect "gemini preflight reports lifetime unknown when no SSH token file exists" 0 "PREFLIGHT GEMINI TOKEN testbox: lifetime unknown (no SSH token file" -- \
  "$FW" preflight testbox --gemini --no-probe --no-cross
mkdir -p "$HOME/.gemini/antigravity-cli"
printf '%s\n' '{"token":{"access_token":"fixture","expiry":"2099-01-01T00:00:00Z"},"auth_method":"consumer"}' > "$HOME/.gemini/antigravity-cli/antigravity-oauth-token"
expect "gemini preflight reports remaining lifetime when the SSH token file states an expiry" 0 "PREFLIGHT GEMINI TOKEN testbox: .* remaining (expires 2099-01-01T00:00:00Z" -- \
  "$FW" preflight testbox --gemini --no-probe --no-cross
rm -f "$HOME/.gemini/antigravity-cli/antigravity-oauth-token"
expect "a stalling skills fetch is bounded and refused" 1 "git fetch in .* timed out after 2s" -- env SHIM_GIT_HANG_FETCH=1 FLEET_FETCH_TIMEOUT=2 "$FW" preflight testbox --no-probe
# Cross-box reach (ludics-lite#57): a missing credential refuses, a box that is down is noted.
expect "a sibling refusing the key refuses the preflight" 1 "no non-interactive ssh to otherbox from testbox: .*Permission denied" -- env FLEET_BOXES="testbox otherbox" SHIM_SSH_DENY=otherbox "$FW" preflight testbox --no-probe
expect "a sibling that does not answer is noted on the OK line" 0 "PREFLIGHT OK.*cross-box unreachable, asleep or off the network: otherbox" -- env FLEET_BOXES="testbox otherbox" SHIM_SSH_DOWN=otherbox "$FW" preflight testbox --no-probe
expect "a reachable sibling adds nothing to the OK line" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- env FLEET_BOXES="testbox otherbox" "$FW" preflight testbox --no-probe
expect "--no-cross skips the reach probe" 0 "PREFLIGHT OK" -- env FLEET_BOXES="testbox otherbox" SHIM_SSH_DENY=otherbox "$FW" preflight testbox --no-probe --no-cross
expect "a sibling whose login never returns is bounded and noted, not hung" 0 "PREFLIGHT OK.*otherbox(no answer in 2s)" -- env FLEET_BOXES="testbox otherbox" SHIM_SSH_HANG=otherbox FLEET_CROSS_TIMEOUT=2 "$FW" preflight testbox --no-probe
# The same through the DEFAULT roster (ludics-lite#320): tuf-amd-linux has no Wake-on-LAN and is woken by
# hand, so from mac-studio it is often the one sibling asleep. Its silence is a note naming it
# alone, never a refusal, and rog and minix answering add nothing (the `$` anchor says so).
expect "mac-studio with the default roster notes a sleeping TUF and still passes" 0 "PREFLIGHT OK mac-studio skills=[0-9a-f]* (cross-box unreachable, asleep or off the network: tuf-amd-linux)$" -- \
  env -u FLEET_BOXES FLEET_LOCAL_BOX=mac-studio SHIM_SSH_DOWN=tuf-amd-linux "$FW" preflight mac-studio --no-probe
[ -d "$repo/.git/fleet-checkout.lock" ] && ko "preflight lock left after the bounded reach probe" || ok "preflight lock released after the bounded reach probe"
# The slot count per roster box is on the preflight's output (ludics-lite#329): it showed nowhere
# but in a batch's own slot line, so a day of one-slot Mac batches passed every preflight. Each
# case sets or unsets both variables itself.
# A one-slot count is matched as `mac-studio[=]1`: check-prompts reads the bare pair anywhere in
# this file as a statement of the site default, and this is a count the fixture configured.
PFROSTER="mac-studio rog-nv-linux minix-amd-linux tuf-amd-linux macbook-pro elite-nv-wsl"
PFM=(env FLEET_LOCAL_BOX=mac-studio "$FW" preflight mac-studio --no-probe --no-cross)
expect "preflight prints the site default's slot counts under an exported default roster" 0 "^PREFLIGHT SLOTS mac-studio=6(lane=5) rog-nv-linux=4(gpu=2,cpu-on-tokens,lane=3) minix-amd-linux=4(lane=3) tuf-amd-linux=5(gpu=3,cpu-on-tokens,lane=4) macbook-pro=4(lane=3) elite-nv-wsl=1 (site default)$" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS FLEET_BOXES="$PFROSTER" "${PFM[@]}"
grep -q "WARNING" <<<"$out" && ko "...and warns about a configuration that is the site default -- $out" || ok "...and warns about nothing"
# The other direction of that pairing: the boxes the site default widens, read off its own line,
# are exactly the boxes an empty spec warns about -- so a box added to the default and not to the
# warning's list (or the reverse) fails here.
pf_widened=$(sed -n 's/^PREFLIGHT SLOTS \(.*\) (site default)$/\1/p' <<<"$out" | tr ' ' '\n' | sed 's/(.*)$//' | awk -F= '$2 + 0 > 1 {print $1}' | sort | tr '\n' ' ')
expect "an empty spec under the default roster warns, box by box" 0 "does not name" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
pf_warned=$(sed -n 's/^PREFLIGHT SLOTS WARNING: .* does not name \([^,]*\), which falls.*/\1/p' <<<"$out" | sort | tr '\n' ' ')
[ -n "$pf_widened" ] && [ "$pf_widened" = "$pf_warned" ] && ok "...about exactly the boxes the site default widens: $pf_warned" \
  || ko "the collapse warning names '$pf_warned', the site default widens '$pf_widened'"
expect "...the same under an unset roster" 0 "^PREFLIGHT SLOTS mac-studio=6(lane=5) .*(site default)$" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS -u FLEET_BOXES "${PFM[@]}"
expect "a spec that leaves mac-studio out under the default roster is a loud warning, not a refusal" 0 "PREFLIGHT SLOTS WARNING: the default roster, but FLEET_BOX_CORRECTNESS_SLOTS=\"rog-nv-linux=2\" does not name mac-studio, which falls to one slot" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="rog-nv-linux=2" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
grep -q "^PREFLIGHT OK mac-studio" <<<"$out" && grep -q "^PREFLIGHT SLOTS mac-studio[=]1 rog-nv-linux=2(lane=2) minix-amd-linux=1 tuf-amd-linux=1 macbook-pro=1 elite-nv-wsl=1 (FLEET_BOX_CORRECTNESS_SLOTS)$" <<<"$out" \
  && ok "...beside the OK line and the counts it names" || ko "the collapse warning lost the OK line or the counts -- $out"
expect "...as is an explicitly empty spec" 0 "PREFLIGHT SLOTS WARNING: .* does not name mac-studio" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
expect "a spec naming every widened box at one slot is a choice, printed without a warning" 0 "^PREFLIGHT SLOTS mac-studio[=]1 rog-nv-linux[=]1 minix-amd-linux[=]1 tuf-amd-linux[=]1 macbook-pro[=]1 elite-nv-wsl[=]1 (FLEET_BOX_CORRECTNESS_SLOTS)$" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="mac-studio=1 rog-nv-linux=1 minix-amd-linux=1 tuf-amd-linux=1 macbook-pro=1" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
grep -q "WARNING" <<<"$out" && ko "a spec naming every widened box at one slot drew a collapse warning -- $out" || ok "...and no warning"
# The hub's 2026-09-23 mitigation shape: a spec naming only the Mac collapses the native GPU boxes
# (ludics-lite#316) and the MacBook (ludics#538), so it warns about each of them and not about mac-studio.
expect "a spec naming only mac-studio warns about each native GPU box it leaves at one slot" 0 "does not name rog-nv-linux, which falls to one slot" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="mac-studio=4" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
grep -q "does not name minix-amd-linux, which falls" <<<"$out" && grep -q "does not name tuf-amd-linux, which falls" <<<"$out" \
  && grep -q "does not name macbook-pro, which falls" <<<"$out" && ! grep -q "does not name mac-studio" <<<"$out" \
  && ok "...minix-amd-linux, tuf-amd-linux and macbook-pro too, and not the Mac it names" || ko "the per-box collapse warnings are wrong -- $out"
expect "a roster over several lines prints every box" 0 "^PREFLIGHT SLOTS mac-studio=6(lane=5) rog-nv-linux=4(gpu=2,cpu-on-tokens,lane=3) minix-amd-linux=4(lane=3) tuf-amd-linux=5(gpu=3,cpu-on-tokens,lane=4) macbook-pro=4(lane=3) elite-nv-wsl=1 (site default)$" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS FLEET_BOXES="mac-studio rog-nv-linux
minix-amd-linux tuf-amd-linux
macbook-pro elite-nv-wsl" "${PFM[@]}"
expect "a custom roster prints one slot each, without a warning" 0 "^PREFLIGHT SLOTS testbox=1 otherbox=1 (custom roster: one slot each)$" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS FLEET_BOXES="testbox otherbox" "$FW" preflight testbox --no-probe --no-cross
grep -q "WARNING" <<<"$out" && ko "a custom roster drew a collapse warning -- $out" || ok "...and no warning"
expect "a malformed spec is a warning on the preflight, which still passes" 0 "PREFLIGHT SLOTS WARNING: FLEET_BOX_CORRECTNESS_SLOTS names stale-box, which is not in FLEET_BOXES" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="stale-box=2" FLEET_BOXES="testbox otherbox" "$FW" preflight testbox --no-probe --no-cross
# The GPU tokens (ludics-lite#391) show beside a box's slots where they are fewer, and a token
# spec that leaves out a box the site default narrows is the same loud warning, paired the same
# way: the boxes the default shows with `(gpu=` are exactly the ones an empty token spec names.
env -u FLEET_BOX_CORRECTNESS_SLOTS FLEET_BOXES="$PFROSTER" "${PFM[@]}" > "$TMP/pf-tokens.out" 2>&1
pf_tokened=$(sed -n 's/^PREFLIGHT SLOTS \(.*\) (site default)$/\1/p' "$TMP/pf-tokens.out" | tr ' ' '\n' | sed -n 's/=.*(gpu=.*//p' | sort | tr '\n' ' ')
expect "an empty GPU-token spec under the default roster warns about each box it un-narrows" 0 "PREFLIGHT SLOTS WARNING: the default roster, but FLEET_BOX_GPU_TOKENS=\"\" does not name rog-nv-linux, so all 4 of its slots may hold its GPU at once (the site default allows 2)" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS FLEET_BOX_GPU_TOKENS="" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
pf_twarned=$(sed -n 's/^PREFLIGHT SLOTS WARNING: .*FLEET_BOX_GPU_TOKENS=.* does not name \([^,]*\), so all.*/\1/p' <<<"$out" | sort | tr '\n' ' ')
[ -n "$pf_tokened" ] && [ "$pf_tokened" = "$pf_twarned" ] && ok "...about exactly the boxes the site default narrows: $pf_twarned" \
  || ko "the token warning names '$pf_twarned', the site default narrows '$pf_tokened'"
grep -q "^PREFLIGHT SLOTS mac-studio=6(lane=5) rog-nv-linux=4(lane=3) minix-amd-linux=4(lane=3) tuf-amd-linux=5(lane=4) macbook-pro=4(lane=3) elite-nv-wsl=1 (site default; FLEET_BOX_GPU_TOKENS)$" <<<"$out" \
  && ok "...beside a slots line with no tokens and the override named" || ko "the un-narrowed slots line is wrong -- $out"
expect "a token spec naming the narrowed boxes at every slot is a choice, printed without a warning" 0 "^PREFLIGHT SLOTS mac-studio=6(lane=5) rog-nv-linux=4(lane=3) minix" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS FLEET_BOX_GPU_TOKENS="rog-nv-linux=4 tuf-amd-linux=5" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
grep -q "WARNING" <<<"$out" && ko "a token spec naming the narrowed boxes drew a warning -- $out" || ok "...and no warning"
expect "...and so is a slot spec that leaves rog-nv-linux no more slots than the token default" 0 "rog-nv-linux=2(lane=2) minix" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="mac-studio=6 rog-nv-linux=2 minix-amd-linux=4 tuf-amd-linux=3 macbook-pro=4" FLEET_BOX_GPU_TOKENS="" FLEET_BOXES="$PFROSTER" "${PFM[@]}"
grep -q "WARNING" <<<"$out" && ko "a two-slot rog-nv-linux drew a token warning -- $out" || ok "...with no warning"
expect "a malformed token spec is a warning on the preflight, which still passes" 0 "PREFLIGHT SLOTS WARNING: FLEET_BOX_GPU_TOKENS names stale-box, which is not in FLEET_BOXES" -- \
  env FLEET_BOX_GPU_TOKENS="stale-box=1" FLEET_BOXES="testbox otherbox" "$FW" preflight testbox --no-probe --no-cross
# The probe must not read the far-side program off stdin: a sibling that swallows its stdin would
# otherwise end the preflight early with status 0 over an earlier refusal (Codex P1 on #67).
echo x >> "$repo/ship-pr/SKILL.md"
expect "a reachable sibling does not swallow the refusal that follows the probe" 1 "1 local change(s) in the served tree" -- env FLEET_BOXES="testbox otherbox" SHIM_SSH_SLURP=otherbox "$FW" preflight testbox --no-probe
git -C "$repo" checkout -q -- ship-pr/SKILL.md
[ -d "$repo/.git/fleet-checkout.lock" ] && ko "preflight lock left after the bounded fetch" || ok "preflight lock released after the bounded fetch"
# `execution slot` runs a flock on the box that runs the batches, and since ludics-lite#403 every
# fleet-worker.sh verb there but the slot probe runs under scripts/py: the first Python >= 3.12 in
# its order (LUDICS_PY_CANDIDATES replaces the order). So the preflight asks the box that order --
# never a bare python3, which on a Mac's non-interactive ssh is Xcode's 3.9 -- and refuses a box
# where it finds none, or one that cannot import fcntl. The coordinator runs under scripts/py
# itself, so a box without one is `other` (SHIM_SSH_PY is its own candidate list), and the local
# box's fixture is an interpreter that is Python >= 3.12 for everything but fcntl.
real_py=$("$TMP/dispatcher/scripts/py" -c 'import sys; print(sys.executable)')
mkdir -p "$TMP/pys"
printf '#!/bin/sh\ncase "$*" in *"import fcntl"*) exit 1 ;; esac\nexec "%s" "$@"\n' "$real_py" > "$TMP/pys/py-nofcntl"
printf '#!/bin/sh\nexit 1\n' > "$TMP/pys/not-python"
printf '#!/bin/sh\necho 3.9.6; exit 1\n' > "$TMP/pys/old-python"
chmod +x "$TMP/pys/py-nofcntl" "$TMP/pys/not-python" "$TMP/pys/old-python"
expect "a box whose Python >= 3.12 cannot import fcntl refuses (the run-time slot lock needs it)" 1 \
  "PREFLIGHT REFUSED testbox: $TMP/pys/py-nofcntl, the Python >= 3.12 scripts/py would run here, cannot import fcntl" -- \
  env LUDICS_PY_CANDIDATES="$TMP/pys/py-nofcntl" "$FW" preflight testbox --no-probe --no-cross
expect "a box with no Python >= 3.12 in scripts/py's order refuses, naming what it found" 1 \
  "PREFLIGHT REFUSED other: no Python >= 3.12 in scripts/py's order on other (tried $TMP/pys/missing: absent, $TMP/pys/old-python ($TMP/pys/old-python): Python 3.9.6, older than 3.12, $TMP/pys/not-python ($TMP/pys/not-python): did not run as Python (exit 1)): fleet-worker.sh runs under it here" -- \
  env FLEET_BOXES="testbox other" SHIM_SSH_LOCAL=other SHIM_SSH_PY="$TMP/pys/missing
$TMP/pys/old-python
$TMP/pys/not-python" "$FW" preflight other --no-probe --no-cross
expect "...and passes once the order reaches one" 0 "^PREFLIGHT OK other skills=[0-9a-f]*$" -- \
  env FLEET_BOXES="testbox other" SHIM_SSH_LOCAL=other SHIM_SSH_PY="$TMP/pys/old-python
$real_py" "$FW" preflight other --no-probe --no-cross
mkdir -p "$TMP/pk-yes" "$TMP/pk-no"; printf '#!/bin/sh\nexit 0\n' > "$TMP/pk-yes/pkcheck"; printf '#!/bin/sh\nexit 1\n' > "$TMP/pk-no/pkcheck"
chmod +x "$TMP/pk-yes/pkcheck" "$TMP/pk-no/pkcheck"; printf '#!/bin/sh\n' > "$TMP/pk-yes/fleet-test-inhibit"; chmod +x "$TMP/pk-yes/fleet-test-inhibit"
expect "a box with systemd-inhibit and the polkit grant adds nothing to the OK line" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  env PATH="$TMP/pk-yes:$PATH" FLEET_SYSTEMD_INHIBIT=fleet-test-inhibit "$FW" preflight testbox --no-probe --no-cross
expect "...and without the grant notes the unguarded sleep guard on the OK line" 0 "PREFLIGHT OK testbox skills=[0-9a-f]* (no polkit grant for the sleep guard (runs unguarded; see issue-wave/references/executions.md#the-os-level-sleep-guard))$" -- \
  env PATH="$TMP/pk-no:$TMP/pk-yes:$PATH" FLEET_SYSTEMD_INHIBIT=fleet-test-inhibit "$FW" preflight testbox --no-probe --no-cross
}

# Split from `preflight` (ludics#1535), as are the next two sections: the four, then one section,
# took 495 s on GitHub's macOS runner against the 600 s section watchdog, at about 3 s a preflight
# run with no single slow case, so it is cut along its subjects. This part is the GitHub API
# credential, the fleet PAT file and the credential git returns for a worker's push.
section "preflight (GitHub and git credentials)" && {
# The repairs that differ by box are read from `other`, a second box the ssh shim maps here, so
# they go through run_on's real ssh path; `testbox` is this suite's LOCAL box.
FWO=(env FLEET_BOXES="testbox other" SHIM_SSH_LOCAL=other "$FW")
# The GitHub credential call (ludics-lite#360): a refused token refuses in every mode with the
# user-side repair, a GitHub that does not answer is a note, as a sleeping sibling is.
expect "a live GitHub credential passes and adds nothing to the OK line" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- "$FW" preflight testbox --no-probe --no-cross
expect "a gh token answering HTTP 401 refuses with the repair" 1 "PREFLIGHT REFUSED other: GitHub credential refused in a non-interactive session on other (gh api user: gh: Bad credentials (HTTP 401)).*desktop console.*repair: ssh -t other 'gh auth login -h github.com -p https -w && gh auth setup-git'" -- \
  env SHIM_GH=401 "${FWO[@]}" preflight other --no-probe --no-cross
expect "...and refuses the native Claude preflight too" 1 "GitHub credential refused in a non-interactive session on testbox" -- env SHIM_GH=401 "$FW" preflight testbox --native-claude --no-cross
expect "...and the native Codex preflight" 1 "GitHub credential refused in a non-interactive session on testbox" -- env SHIM_GH=401 "$FW" preflight testbox --native-codex --no-cross
expect "...and the Codex CLI preflight" 1 "GitHub credential refused" -- env SHIM_GH=401 "$FW" preflight testbox --codex --no-probe --no-cross
expect "a rejected token exported in the session names it in the repair" 1 "repair: remove the GH_TOKEN this session exports (it outranks gh's stored login and blocks gh auth login) from other's shell startup, then restart any tmux server that inherited it; for the stored login: ssh -t other" -- \
  env SHIM_GH=401 GH_TOKEN=gho_dead "${FWO[@]}" preflight other --native-claude --no-cross
# The fleet's PAT file (2026-09-24): its contract is checked whatever gh answers, and a dead PAT
# is replaced in the file, never by gh auth login.
mkdir -p "$HOME/.config/fleet"; printf 'export GH_TOKEN=ghp_dead\n' > "$HOME/.config/fleet/gh-token.sh"; chmod 600 "$HOME/.config/fleet/gh-token.sh"
# Model only ls's mode/ACL listings for this token path, leaving every other listing real. Both
# markers are shimmed so Linux exercises the macOS xattr/ACL distinction without host ACL tools.
mkdir -p "$TMP/token-ls"
cat > "$TMP/token-ls/ls" <<'SH'
#!/bin/bash
if [ "$#" -eq 2 ] && [ "$2" = "$HOME/.config/fleet/gh-token.sh" ]; then
  case "$1" in -lnd|-lnde)
    [ "$1" != -lnde ] || [ "${SHIM_TOKEN_ACL:-}" != unreadable ] || exit 1
    printf '%s%s 1 %s 0 0 Jan 1 00:00 %s\n' "$SHIM_TOKEN_MODE" "$SHIM_TOKEN_MARKER" "$(id -u)" "$2"
    if [ "$1" = -lnde ] && [ "${SHIM_TOKEN_ACL:-}" = present ]; then
      printf '%s\n' ' 0: group:everyone allow read'
    fi
    exit 0 ;;
  esac
fi
exec /bin/ls "$@"
SH
chmod +x "$TMP/token-ls/ls"
for token_mode in -rw------- -r--------; do
  expect "a $token_mode token file with an @ xattr marker passes" 0 "PREFLIGHT OK" -- \
    env PATH="$TMP/token-ls:$PATH" SHIM_TOKEN_MODE="$token_mode" SHIM_TOKEN_MARKER=@ GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross
  expect "a $token_mode token file with a + ACL marker refuses and names the ACL" 1 "ACL.*repair: replace it here with a regular 0600 file.*if the replacement inherits an ACL.*chmod -N.*setfacl -b" -- \
    env PATH="$TMP/token-ls:$PATH" SHIM_TOKEN_MODE="$token_mode" SHIM_TOKEN_MARKER=+ GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross
  expect "a $token_mode token file with @ hiding an ACL refuses" 1 "ACL.*repair: replace it here with a regular 0600 file.*if the replacement inherits an ACL" -- \
    env PATH="$TMP/token-ls:$PATH" SHIM_TOKEN_MODE="$token_mode" SHIM_TOKEN_MARKER=@ SHIM_TOKEN_ACL=present GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross
done
expect "an @ token file whose ACL cannot be inspected refuses" 1 "ACL could not be checked.*repair: replace it here" -- \
  env PATH="$TMP/token-ls:$PATH" SHIM_TOKEN_MODE=-rw------- SHIM_TOKEN_MARKER=@ SHIM_TOKEN_ACL=unreadable GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross
# Two states pass (ludics-lite#567): the earlier one, where the session exports the file's token
# (noted, since every child process sees it), and the target, where the session exports none and
# gh's stored token is the file's. A session with no working credential in either is refused.
expect "the earlier state, the session exporting the file's PAT, passes with a note" 0 "PREFLIGHT OK testbox skills=[0-9a-f]* (this session exports the fleet PAT as GH_TOKEN, so every process it starts sees it: store it in gh and drop the export, ludics-lite#567)$" -- \
  env GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross
expect "...and so does one exporting it as GITHUB_TOKEN, named" 0 "PREFLIGHT OK other skills=[0-9a-f]* (this session exports the fleet PAT as GITHUB_TOKEN," -- \
  env GITHUB_TOKEN=ghp_dead "${FWO[@]}" preflight other --native-claude --no-cross
expect "the target state, no export and gh storing the file's PAT, passes clean" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  env -u GH_TOKEN -u GITHUB_TOKEN SHIM_GH_STORED=ghp_dead "$FW" preflight testbox --native-claude --no-cross
expect "...over ssh too" 0 "PREFLIGHT OK other skills=[0-9a-f]*$" -- \
  env -u GH_TOKEN -u GITHUB_TOKEN SHIM_GH_STORED=ghp_dead "${FWO[@]}" preflight other --native-claude --no-cross
expect "...and an empty GH_TOKEN is no export: gh is asked with it removed" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  env GH_TOKEN= SHIM_GH_STORED=ghp_dead "$FW" preflight testbox --native-claude --no-cross
out=$(env -u GH_TOKEN -u GITHUB_TOKEN SHIM_GH_STORED=ghp_other "$FW" preflight testbox --native-claude --no-cross 2>&1)
grep -q -e ghp_dead -e ghp_other <<<"$out" && ko "a token reached the preflight's output -- $out" || ok "neither the file's token nor gh's stored one reaches the output"
expect "no export and nothing stored in gh is refused with the store repair, on stdin" 1 "PREFLIGHT REFUSED other: this session exports no GitHub token and gh on other answers none stored (gh auth token -h github.com, bounded [0-9]*s) -- repair: store the fleet PAT in gh: ssh other '(. ~/.config/fleet/gh-token.sh; printenv GH_TOKEN) | env -u GH_TOKEN -u GITHUB_TOKEN gh auth login -h github.com --with-token --insecure-storage'$" -- \
  env -u GH_TOKEN -u GITHUB_TOKEN "${FWO[@]}" preflight other --native-claude --no-cross
expect "...in a terminal on the anchor" 1 "gh on testbox answers none stored .*-- repair: store the fleet PAT in gh: in a terminal on this box: (\. ~/.config/fleet/gh-token.sh; printenv GH_TOKEN) | env -u GH_TOKEN" -- \
  env -u GH_TOKEN -u GITHUB_TOKEN "$FW" preflight testbox --native-claude --no-cross
expect "...and a gh token store that never answers is bounded and refused" 1 "gh on testbox answers none stored (gh auth token -h github.com, bounded 2s)" -- \
  env -u GH_TOKEN -u GITHUB_TOKEN SHIM_GH_STORED=hang FLEET_GH_TIMEOUT=2 "$FW" preflight testbox --native-claude --no-cross
expect "a stored token other than the file's is a per-box login, refused though it is live" 1 "PREFLIGHT REFUSED testbox: gh's stored token on testbox is not the PAT in ~/.config/fleet/gh-token.sh (a per-box login) -- repair: store the fleet PAT in gh" -- \
  env -u GH_TOKEN -u GITHUB_TOKEN SHIM_GH_STORED=ghp_other "$FW" preflight testbox --native-claude --no-cross
expect "the stored file's PAT, dead, is refused with replace-then-store" 1 "repair: the PAT in ~/.config/fleet/gh-token.sh is dead: replace it from the anchor: ssh other .*; then store it in gh (ssh other '(. ~/.config/fleet/gh-token.sh; printenv GH_TOKEN) | env -u GH_TOKEN -u GITHUB_TOKEN gh auth login .*') and restart any tmux server that inherited the old value$" -- \
  env -u GH_TOKEN -u GITHUB_TOKEN SHIM_GH=401 SHIM_GH_STORED=ghp_dead "${FWO[@]}" preflight other --native-claude --no-cross
expect "a dead PAT from gh-token.sh is replaced from the anchor's file" 1 "repair: the PAT in ~/.config/fleet/gh-token.sh is dead: replace it from the anchor: ssh other 'f=~/.config/fleet/gh-token.sh; umask 077; cat > .*f.new.* && chmod 600 .*f.new.* && mv .*f.new.*' < ~/.config/fleet/gh-token.sh; then store it in gh (.*) and restart any tmux server that inherited the old value$" -- \
  env SHIM_GH=401 GH_TOKEN=ghp_dead "${FWO[@]}" preflight other --native-claude --no-cross
expect "a LIVE token a later startup line exports is refused as the override" 1 "PREFLIGHT REFUSED other: this session's GH_TOKEN is not the token ~/.config/fleet/gh-token.sh exports on other: a line of its shell startup sets it.*grep -Hnos -e GH_TOKEN -e GITHUB_TOKEN" -- \
  env GH_TOKEN=ghp_other "${FWO[@]}" preflight other --native-claude --no-cross
expect "...and a dead one points at that, not at the file" 1 "repair: fix the token file first (above)" -- \
  env SHIM_GH=401 GH_TOKEN=ghp_other "$FW" preflight testbox --native-claude --no-cross
expect "...and so is a LIVE GITHUB_TOKEN other than the file's, named" 1 "PREFLIGHT REFUSED other: this session's GITHUB_TOKEN is not the token ~/.config/fleet/gh-token.sh exports on other" -- \
  env GITHUB_TOKEN=ghp_other "${FWO[@]}" preflight other --native-claude --no-cross
expect "an empty GH_TOKEN with nothing stored is no credential in either place" 1 "this session exports no GitHub token and gh on testbox answers none stored" -- \
  env GH_TOKEN= "$FW" preflight testbox --native-claude --no-cross
expect "on the anchor, a mismatch says to re-source the file or open a new shell, with no ssh" 1 "this shell's GH_TOKEN is not the token ~/.config/fleet/gh-token.sh exports -- repair: unset GH_TOKEN (or open a new shell) and rerun" -- \
  env GH_TOKEN=ghp_other "$FW" preflight local --native-claude --no-cross
expect "...and so does the anchor addressed by its own name" 1 "this shell's GH_TOKEN is not the token ~/.config/fleet/gh-token.sh exports -- repair: unset GH_TOKEN" -- \
  env GH_TOKEN=ghp_other FLEET_LOCAL_BOX=anchorbox "$FW" preflight anchorbox --native-claude --no-cross
printf 'export GH_TOKEN=\n' > "$HOME/.config/fleet/gh-token.sh"
expect "a gh-token.sh exporting an empty GH_TOKEN is replaced" 1 "gh-token.sh on other exports no GH_TOKEN -- repair: replace it from the anchor" -- \
  env GH_TOKEN= "${FWO[@]}" preflight other --native-claude --no-cross
printf 'GH_TOKEN=ghp_dead\n' > "$HOME/.config/fleet/gh-token.sh"
expect "...and so is one that assigns GH_TOKEN without exporting it" 1 "gh-token.sh on testbox exports no GH_TOKEN" -- \
  env GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross
printf 'export GH_TOKEN=ghp_dead\n' > "$HOME/.config/fleet/gh-token.sh"
chmod 644 "$HOME/.config/fleet/gh-token.sh"
expect "a group-readable gh-token.sh refuses even with a live token, with the replace-the-file repair" 1 "gh-token.sh on other is not a regular mode-0600 file this user owns (-rw-r--r--@\{0,1\} uid [0-9]*).*repair: replace it from the anchor" -- \
  env GH_TOKEN=ghp_dead "${FWO[@]}" preflight other --native-claude --no-cross
rm "$HOME/.config/fleet/gh-token.sh"; mkdir "$HOME/.config/fleet/gh-token.sh"
expect "...and a directory, whose repair removes it before the copy" 1 "gh-token.sh on other is not a regular mode-0600 file this user owns (d.*repair: move the path aside first (ssh other 'mv ~/.config/fleet/gh-token.sh ~/.config/fleet/gh-token.sh.aside'" -- \
  env GH_TOKEN=ghp_dead "${FWO[@]}" preflight other --native-claude --no-cross
rmdir "$HOME/.config/fleet/gh-token.sh"; ln -s "$TMP" "$HOME/.config/fleet/gh-token.sh"
expect "...and a symlink to a directory, the same" 1 "gh-token.sh on other is not a regular mode-0600 file this user owns (l.*repair: move the path aside first (ssh other 'mv ~/.config/fleet/gh-token.sh ~/.config/fleet/gh-token.sh.aside'" -- \
  env GH_TOKEN=ghp_dead "${FWO[@]}" preflight other --native-claude --no-cross
rm "$HOME/.config/fleet/gh-token.sh"; ln -s /dev/null "$HOME/.config/fleet/gh-token.sh"
expect "...and so does a symlink" 1 "gh-token.sh on testbox is not a regular mode-0600 file this user owns (l" -- \
  env GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross
rm "$HOME/.config/fleet/gh-token.sh"
expect "a box never logged in to gh refuses (an unnamed failure fails closed)" 1 "GitHub credential refused.*gh auth login" -- env SHIM_GH=noauth "$FW" preflight testbox --no-probe --no-cross
expect "a GitHub that cannot be reached is noted on the OK line" 0 "PREFLIGHT OK testbox .*(GitHub unreachable from testbox: gh api user: check your internet connection" -- env SHIM_GH=down "$FW" preflight testbox --no-probe --no-cross
expect "a GitHub outage (HTTP 5xx) is noted, not refused" 0 "PREFLIGHT OK.*GitHub unreachable from testbox: gh api user: gh: Server Error (HTTP 502)" -- env SHIM_GH=5xx "$FW" preflight testbox --no-probe --no-cross
expect "a gh call that never returns is bounded and noted" 0 "PREFLIGHT OK.*GitHub unreachable from testbox: no answer from gh api user in 2s" -- env SHIM_GH=hang FLEET_GH_TIMEOUT=2 "$FW" preflight testbox --no-probe --no-cross
# The push half (ludics-lite#374): a live API token with no git credential for https://github.com
# is refused, since a worker's push asks git, not gh; the credential itself is never printed.
expect "no git credential for github.com refuses with gh auth setup-git" 1 "PREFLIGHT REFUSED other: git gets no GitHub credential in a non-interactive session on other (git credential fill for https://github.com: fatal: could not read Username for 'https://github.com': terminal prompts disabled), so a worker's push would fail -- repair: ssh other 'gh auth setup-git'$" -- \
  env SHIM_GH_CRED=none "${FWO[@]}" preflight other --native-claude --no-cross
expect "...on the anchor, in a terminal there" 1 "repair: in a terminal on this box: gh auth setup-git$" -- env SHIM_GH_CRED=none "$FW" preflight testbox --no-probe --no-cross
expect "...and a helper that never answers is bounded and refused" 1 "git credential fill for https://github.com: no answer from git's credential helper in 9s" -- env SHIM_GH_CRED=hang FLEET_GH_TIMEOUT=2 "$FW" preflight testbox --no-probe --no-cross
expect "...and the git probe still runs when GitHub's API did not answer" 1 "PREFLIGHT REFUSED testbox: git gets no GitHub credential" -- env SHIM_GH=down SHIM_GH_CRED=none "$FW" preflight testbox --no-probe --no-cross
expect "a git credential GitHub refuses is refused, though gh's own token passes" 1 "PREFLIGHT REFUSED other: GitHub rejects the credential git returns for https://github.com in a non-interactive session on other (gh: Bad credentials (HTTP 401)) though gh's own token passes, so a worker's push would fail -- repair: ssh other 'gh auth setup-git' (it makes gh git's helper for github.com)$" -- \
  env SHIM_GH_CRED=dead "${FWO[@]}" preflight other --native-claude --no-cross
grep -q 'dead-token' <<<"$out" && ko "the refused git credential reached the output -- $out" || ok "...and the credential it refused is not printed"
expect "GitHub not answering the try of git's credential is noted, not read as a helper timeout" 0 "PREFLIGHT OK testbox .*(GitHub unreachable from testbox: checking git's credential: no answer from gh api user in 2s)$" -- \
  env SHIM_GH_CRED=slowcheck FLEET_GH_TIMEOUT=2 "$FW" preflight testbox --native-claude --no-cross
expect "a git credential for another account than gh's is refused" 1 "PREFLIGHT REFUSED testbox: git's credential for https://github.com is another account's than gh's in a non-interactive session on testbox (git's credential is other-user's, gh's token is shim-user's), so a worker would push as one account and open its PR as the other -- repair: in a terminal on this box: gh auth setup-git" -- \
  env SHIM_GH_CRED=other "$FW" preflight testbox --native-claude --no-cross
out=$(env SHIM_GH=down SHIM_GH_CRED=none "$FW" preflight testbox --no-probe --no-cross 2>&1)
grep -q 'shim-token' <<<"$out" && ko "the git credential reached the preflight's output -- $out" || ok "the git credential never reaches the output"
out=$(env GH_TOKEN=ghp_dead "$FW" preflight testbox --native-claude --no-cross 2>&1)
grep -q 'shim-token' <<<"$out" && ko "the git credential reached a passing preflight's output -- $out" || ok "...nor a passing one's"
}

# Split from `preflight` (ludics#1535): the CLI live probes and logins, the served tree's
# cleanliness, the checkout against origin, and the deployed skill links.
section "preflight (CLI probes, served checkout and skill links)" && {
expect "a hanging live probe is bounded and refused" 1 "claude headless probe timed out after 2s" -- env SHIM_CLAUDE_HANG=1 FLEET_PROBE_TIMEOUT=2 "$FW" preflight testbox
expect "the live probe runs the worker's own stream-json mode: a CLI without it is refused" 1 "claude cannot run headless: error: unknown option '--input-format'" -- env SHIM_CLAUDE_OLD=1 "$FW" preflight testbox
expect "native preflight needs neither CLI login nor a model probe" 0 "PREFLIGHT OK" -- env SHIM_CODEX_LOGIN_DOWN=1 SHIM_CODEX_DOWN=1 SHIM_CLAUDE_DOWN=1 "$FW" preflight testbox --native-codex
expect "native Claude needs no CLI model probe" 0 "PREFLIGHT OK" -- env SHIM_CLAUDE_DOWN=1 SHIM_CODEX_LOGIN_DOWN=1 "$FW" preflight testbox --native-claude
expect "native Gemini needs no CLI model probe" 0 "PREFLIGHT OK" -- env SHIM_CLAUDE_DOWN=1 SHIM_CODEX_LOGIN_DOWN=1 "$FW" preflight testbox --native-gemini
expect "legacy preflight still requires CLI login" 1 "codex not logged in" -- env SHIM_CODEX_LOGIN_DOWN=1 "$FW" preflight testbox --codex --no-probe
expect "codex that cannot run headless refuses despite login status" 1 "codex cannot run headless in a tmux session: \"message\":\"401 Unauthorized\"" -- env SHIM_CODEX_DOWN=1 "$FW" preflight testbox --codex
echo x >> "$repo/ship-pr/SKILL.md"
expect "a tracked change under the served tree refuses" 1 "1 local change(s) in the served tree" -- "$FW" preflight testbox --no-probe
git -C "$repo" checkout -q -- .
touch "$repo/ship-pr/scripts.sh"
expect "untracked file under the served tree refuses" 1 "1 local change(s) in the served tree" -- "$FW" preflight testbox --no-probe
git -C "$repo" config status.showUntrackedFiles no
expect "...even when the box's git config hides untracked files" 1 "1 local change(s) in the served tree" -- "$FW" preflight testbox --no-probe
git -C "$repo" config --unset status.showUntrackedFiles
git -C "$repo" update-index --skip-worktree ship-pr/SKILL.md; echo hidden >> "$repo/ship-pr/SKILL.md"
expect "a skip-worktree edit under the served tree refuses" 1 "index-hidden (skip-worktree/assume-unchanged) file(s) in the served tree" -- "$FW" preflight testbox --no-probe
git -C "$repo" update-index --no-skip-worktree ship-pr/SKILL.md; git -C "$repo" checkout -q -- .
git -C "$repo" config status.relativePaths bogus
expect "a git status that cannot run refuses instead of passing an empty scan" 1 "git status failed in" -- "$FW" preflight testbox --no-probe
git -C "$repo" config --unset status.relativePaths
printf '*.tmp\n' > "$TMP/excludes"; git -C "$repo" config core.excludesFile "$TMP/excludes"; touch "$repo/ship-pr/x.tmp"
expect "an ignored file under the served tree still refuses" 1 "local change(s) in the served tree" -- "$FW" preflight testbox --no-probe
rm "$repo/ship-pr/x.tmp" "$repo/ship-pr/scripts.sh"
# Launch preflight uses the same cache cleanup as refresh.
printf '__pycache__/\n' > "$TMP/excludes"
cache="$repo/lib/ludics/__pycache__"
mkdir -p "$cache"
touch "$cache/cli.cpython-312.pyc"
expect "preflight removes an ignored bytecode cache" 0 "^PREFLIGHT OK testbox" -- "$FW" preflight testbox --no-probe
grep -qxF "REMOVED $(printf '%q' "$cache") (ignored bytecode cache)" <<<"$out" && [ ! -e "$cache" ] \
  && ok "...and logs the removed cache" || ko "preflight did not report a removal: $out"
if [ -d "$cache" ]; then rm "$cache/cli.cpython-312.pyc"; rmdir "$cache"; fi
rmdir "$repo/lib/ludics" "$repo/lib"
git -C "$repo" config --unset core.excludesFile
touch "$repo/ship-pr/a b.sh"
expect "an untracked served file whose path git would quote still refuses" 1 "1 local change(s) in the served tree" -- "$FW" preflight testbox --no-probe
rm "$repo/ship-pr/a b.sh"
mkdir -p "$repo/outside"; git -C "$repo" mv after-merge/SKILL.md outside/gone.md
expect "a file renamed out of the served tree refuses (the source side counts)" 1 "1 local change(s) in the served tree" -- "$FW" preflight testbox --no-probe
git -C "$repo" mv outside/gone.md after-merge/SKILL.md; rmdir "$repo/outside"
mkdir -p "$repo/.claude"; echo '{}' > "$repo/.claude/settings.local.json"
expect "a stray .claude/ (the one path outside the served tree) passes with a notice" 0 "PREFLIGHT OK.*ignored: .claude/" -- "$FW" preflight testbox --no-probe
git -C "$repo" mv ship-pr/SKILL.md .claude/moved.md
expect "a served file renamed into .claude/ refuses (the source side counts)" 1 "1 local change(s) in the served tree" -- "$FW" preflight testbox --no-probe
git -C "$repo" mv .claude/moved.md ship-pr/SKILL.md
rm -rf "$repo/.claude"
# Behind origin: a second clone pushes; the preflight must fast-forward and pass. The bare origin
# has no HEAD for `main` (the runner's git may default to master), so name the branch to clone.
git clone --no-local -q -b main "$origin" "$TMP/other" && echo more >> "$TMP/other/ship-pr/SKILL.md" \
  && git -C "$TMP/other" commit -q -am upstream && git -C "$TMP/other" push -q origin main \
  || ko "could not advance the scratch origin (setup, not the launcher)"
expect "behind origin fast-forwards and passes" 0 "PREFLIGHT OK" -- "$FW" preflight testbox --no-probe
[ "$(git -C "$repo" rev-parse HEAD)" = "$(git -C "$TMP/other" rev-parse HEAD)" ] && ok "checkout was fast-forwarded" || ko "checkout not fast-forwarded"
git_dir_repo preflight
echo again >> "$TMP/other/ship-pr/SKILL.md" && git -C "$TMP/other" commit -q -am upstream-2 && git -C "$TMP/other" push -q origin main \
  || ko "could not advance the scratch origin (setup, not the launcher)"
expect "a preflight under a caller's GIT_DIR checks the skills checkout" 0 "PREFLIGHT OK testbox skills=$(git -C "$TMP/other" rev-parse HEAD | cut -c1-9)" -- \
  env GIT_DIR="$git_dir_repo/.git" "$FW" preflight testbox --no-probe
[ "$(git -C "$repo" rev-parse HEAD)" = "$(git -C "$TMP/other" rev-parse HEAD)" ] && ok "...and fast-forwards it" || ko "the skills checkout was not fast-forwarded under a caller's GIT_DIR"
git_dir_repo_unmoved && ok "...leaving the caller's repository as it was" || ko "the preflight moved the caller's repository: $(git -C "$git_dir_repo" show-ref --head)"
echo local >> "$repo/after-merge/SKILL.md" && git -C "$repo" commit -q -am "unpushed"
expect "ahead of origin (unpushed local commit) refuses" 1 "!= origin/main" -- "$FW" preflight testbox --no-probe
git -C "$repo" reset -q --hard origin/main
git -C "$repo" checkout -q -b topic
expect "wrong branch refuses" 1 "checked out topic, not main" -- "$FW" preflight testbox --no-probe
git -C "$repo" checkout -q main && git -C "$repo" branch -q -D topic
rm "$HOME/.codex/skills/after-merge"
expect "missing codex skill link refuses only for codex" 1 "codex/skills/after-merge -> missing" -- "$FW" preflight testbox --codex --no-probe
expect "native preflight still requires Codex skill links" 1 "codex/skills/after-merge -> missing" -- "$FW" preflight testbox --native-codex
expect "...and claude preflight still passes" 0 "PREFLIGHT OK" -- "$FW" preflight testbox --no-probe
expect "native Claude does not require Codex skill links" 0 "PREFLIGHT OK" -- "$FW" preflight testbox --native-claude
ln -sfn "$repo/after-merge" "$HOME/.codex/skills/after-merge"
rm "$HOME/.gemini/config/skills/after-merge"
expect "missing gemini skill link refuses for --gemini" 1 "gemini/config/skills/after-merge -> missing" -- "$FW" preflight testbox --gemini --no-probe --no-cross
expect "...and for --native-gemini" 1 "gemini/config/skills/after-merge -> missing" -- "$FW" preflight testbox --native-gemini --no-cross
ln -sfn "$repo/after-merge" "$HOME/.gemini/config/skills/after-merge"
mkdir -p "$TMP/elsewhere"; ln -sfn "$TMP/elsewhere" "$HOME/.claude/skills/ship-pr"
expect "skill link pointing outside the checkout refuses" 1 "skills/ship-pr -> $TMP/elsewhere" -- "$FW" preflight testbox --no-probe
expect "native Claude still requires deployed Claude skill links" 1 "skills/ship-pr -> $TMP/elsewhere" -- "$FW" preflight testbox --native-claude
mkdir -p "$TMP/outside-skill"; ln -sfn "$repo/../outside-skill" "$HOME/.claude/skills/ship-pr"
expect "skill link that escapes the checkout through .. refuses" 1 "skills/ship-pr -> $TMP/outside-skill" -- "$FW" preflight testbox --no-probe
rm "$HOME/.claude/skills/ship-pr"; cp -R "$repo/ship-pr" "$HOME/.claude/skills/ship-pr"
expect "a real directory in place of the link refuses" 1 "skills/ship-pr -> missing/not a link" -- "$FW" preflight testbox --no-probe
rm -rf "$HOME/.claude/skills/ship-pr"; ln -sfn "$repo/wait-and-proceed" "$HOME/.claude/skills/ship-pr"
expect "a link swapped to a sibling skill refuses" 1 "skills/ship-pr -> .*/wait-and-proceed (not " -- "$FW" preflight testbox --no-probe
ln -sfn "$repo/ship-pr" "$HOME/.claude/skills/ship-pr"
}

# Split from `preflight` (ludics#1535): the stale tmux server environment and the GitHub probe run
# inside that server, mostly against real tmux servers.
section "preflight (tmux server environment)" && {
# A stale tmux server environment (ludics-lite#327): a new session takes the server's
# environment, so a server started before an env.sh/gpu.sh edit hands CLI workers the old values.
# real_server <socket> <session> [VAR=value ...]: a real tmux server on <socket> running <session>,
# started from a fresh shell with the variables given. A fixture that fails says so: a missing
# server otherwise reads as one whose credential works, and the case after it as a pass or a fail
# it does not test (ludics-lite#658).
real_server() {
  local sock=$1 s=$2; shift 2
  "${fresh[@]}" "$@" "$REAL_TMUX" -L "$sock" new-session -d -s "$s" 'sleep 60' || ko "fixture: no tmux server on $sock running $s"
}
# kill_real_server <socket>: kill-server returns before the server has closed its socket, and a
# client in that window reaches the exiting server ("server exited unexpectedly") instead of
# starting one of its own (ludics-lite#658: CI run 38894575944, whose next fixture so started no
# server). Waits until a client can no longer connect: tmux then says no server is running.
kill_real_server() {
  local e
  "$REAL_TMUX" -L "$1" kill-server 2>/dev/null
  for _ in $(seq 1 100); do
    e=$("$REAL_TMUX" -L "$1" list-sessions 2>&1 >/dev/null)
    case "$e" in *"no server running on "*|*"error connecting to "*) return 0 ;; esac
    sleep 0.1
  done
  ko "fixture: the tmux server on $1 still answers 10s after kill-server"
}
# prints_command <case> <tmux words>: the last output prints that command for the real server on
# $envsock, matched as text: its socket path is this host's (TMUX_TMPDIR), quoted as printed.
prints_command() {
  local q; q=$(printf '%q' "$("$REAL_TMUX" -L "$envsock" display-message -p '#{socket_path}')")
  case "$out" in *"\`tmux -S $q $2\`"*) ok "$1" ;; *) ko "$1: no \`tmux -S $q $2\` -- $out" ;; esac
}
printf 'PATH=%s\n-ROCM_PATH\nTERM=screen\n' "$PATH" > "$TMP/genv-match"
printf 'PATH=%s\nROCM_PATH=/usr\n' "$PATH" > "$TMP/genv-rocm"
printf 'PATH=/old/bin:%s\n' "$PATH" > "$TMP/genv-path"
expect "a tmux server whose environment matches a fresh shell passes" 0 "PREFLIGHT OK" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-match" SHIM_TMUX_SESSIONS="iw-live" "$FW" preflight testbox --no-probe
expect "no tmux server running passes (the next launch starts a fresh one)" 0 "PREFLIGHT OK" -- \
  "${fresh[@]}" HIP_PATH=/usr SHIM_TMUX_GENV=none "$FW" preflight testbox --no-probe
expect "a server still exporting a dropped ROCM_PATH refuses, naming it and the command that repairs it" 1 \
  "stale tmux server environment (ROCM_PATH is /usr in the server but unset in a fresh shell): .*; on testbox, run \`tmux -S /shim/$FLEET_TMUX_SOCKET set-environment -gu ROCM_PATH\` and try again (new sessions take these values; running workers keep theirs)" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-rocm" SHIM_TMUX_SESSIONS="iw-w7 iw-w8" "$FW" preflight testbox --no-probe
grep -q 'kill-server\|wait for' <<<"$out" && ko "a stale variable's remedy ends or waits for live sessions -- $out" \
  || ok "...with nothing to wait for or kill"
expect "a variable tmux refreshes from the client (update-environment) is not compared" 0 "PREFLIGHT OK" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-rocm" SHIM_TMUX_UPDATE_ENV="ROCM_PATH" "$FW" preflight testbox --no-probe
expect "...while the variables it does not refresh still are" 1 "PATH entry 1 is /old/bin in the server" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-path" SHIM_TMUX_UPDATE_ENV="ROCM_PATH" "$FW" preflight testbox --no-probe
printf 'export HIP_PATH=/usr\n' >> "$HOME/.config/fleet/env.sh"
expect "a variable the fresh shell gained since the server started refuses too" 1 "HIP_PATH is unset in the server but /usr in a fresh shell" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-match" "$FW" preflight testbox --no-probe
tmux_startup "$HOME"
expect "a PATH that moved since the server started refuses" 1 "PATH entry 1 is /old/bin in the server but .* in a fresh shell" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-path" "$FW" preflight testbox --no-probe
printf 'export OPAM_SWITCH_PREFIX=/o\n' >> "$HOME/.config/fleet/env.sh"
expect "every stale variable is named in one refusal" 1 "(ROCM_PATH is /usr in the server but unset in a fresh shell, OPAM_SWITCH_PREFIX is unset in the server but /o in a fresh shell)" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-rocm" "$FW" preflight testbox --no-probe
tmux_startup "$HOME"
expect "native workers never run under tmux, so a stale server does not refuse them" 0 "PREFLIGHT OK" -- \
  "${fresh[@]}" SHIM_TMUX_GENV="$TMP/genv-rocm" "$FW" preflight testbox --native-claude
# The same fact against a real tmux server, on a socket of its own: the shim above must not be the
# only thing that knows the output shape of show-environment.
envsock="fwtest-env-$$"
# A working CLI in the caller cannot vouch for the one on the fresh PATH.
mkdir -p "$TMP/old-cli"
printf '%s\n' '#!/bin/sh' 'printf "%s\n" "old CLI from startup" >&2' 'exit 1' > "$TMP/old-cli/claude"
chmod +x "$TMP/old-cli/claude"
printf 'export PATH=%q\n' "$TMP/old-cli:$PATH" > "$HOME/.config/fleet/env.sh"
expect "the Claude live probe runs the CLI from startup" 1 "claude cannot run headless: old CLI from startup" -- \
  "$FW" preflight testbox --no-cross
# Keep the driver's server alive between turns. A third ordering in the driver itself
# proves a new server starts with the checked PATH, even when the probe's server exited.
need_lease
printf 'export PATH=%q\n' "/a:/b:/c:$PATH" > "$HOME/.config/fleet/env.sh"
expect "a driver with its own PATH launches on a fresh socket" 0 "LAUNCHED testbox/path-order" -- \
  env FLEET_TMUX_SOCKET="$envsock" PATH="/c:/a:/b:$PATH" "$FW" launch testbox path-order --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
[ "$("$REAL_TMUX" -L "$envsock" show-environment -g PATH)" = "PATH=/a:/b:/c:$PATH" ] &&
  ok "the driver started the server with the fresh PATH" || ko "the server missed the fresh PATH"
"$REAL_TMUX" -L "$envsock" new-session -d -s holder1670 'sleep 60' || ko "cannot keep the driver's server alive"
FLEET_TMUX_SOCKET="$envsock" settle path-order
expect "a hand resume with the same entries reordered uses the driver's server" 0 "RESUMED testbox/path-order" -- \
  env FLEET_TMUX_SOCKET="$envsock" PATH="/b:/a:/c:$PATH" "$FW" unstick testbox path-order --message "$TMP/msg.md"
FLEET_TMUX_SOCKET="$envsock" settle path-order
printf 'export PATH=%q\n' "/a:/c:/b:$PATH" > "$HOME/.config/fleet/env.sh"
expect "an actual startup reorder refuses even when the caller matches the server" 1 "PATH entry 2 is /b in the server but /c in a fresh shell" -- \
  env FLEET_TMUX_SOCKET="$envsock" PATH="/a:/b:/c:$PATH" "$FW" unstick testbox path-order --message "$TMP/msg.md"
kill_real_server "$envsock"
"$FW" release >/dev/null || ko "could not release the PATH fixture's lease"
tmux_startup "$HOME"
real_server "$envsock" iw-real ROCM_PATH=/usr
expect "a real server started with ROCM_PATH=/usr refuses a fresh shell without it" 1 \
  "ROCM_PATH is /usr in the server but unset in a fresh shell)" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe
prints_command "...with the command for that server" "set-environment -gu ROCM_PATH"
# update-environment, on the real server: tmux copies ROCM_PATH from the launching client into
# each new session, so the stale global value reaches no worker and the launch is safe.
"$REAL_TMUX" -L "$envsock" set-option -ga update-environment ROCM_PATH
expect "a real server that refreshes ROCM_PATH from the client passes despite its stale global value" 0 "PREFLIGHT OK" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe
"$REAL_TMUX" -L "$envsock" set-option -gu update-environment
# exit-empty off: the server outlives its last session and a new one would still inherit from it.
"$REAL_TMUX" -L "$envsock" set-option -g exit-empty off
"$REAL_TMUX" -L "$envsock" kill-session -t iw-real
expect "a real server left with no session (exit-empty off) is still checked" 1 "ROCM_PATH is /usr in the server" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe
prints_command "...and its command names it" "set-environment -gu ROCM_PATH"
kill_real_server "$envsock"
# The printed remedy, followed as printed with a live worker session on the server (#1922): one
# variable moved, one (with a blank, and a last `;`, which tmux reads too) gained and two dropped
# since the server started. BASH_ENV turns on xpg_echo, under which an echo would unescape the
# commands.
printf 'shopt -s xpg_echo\n' > "$TMP/xpg-env"
printf 'export HIP_PATH="/opt/a b;"\n' >> "$HOME/.config/fleet/env.sh"
real_server "$envsock" iw-real PATH="/old/bin:$PATH" ROCM_PATH=/usr OPAM_SWITCH_PREFIX=/o
pane=$("$REAL_TMUX" -L "$envsock" list-panes -t =iw-real -F '#{pane_pid}')
expect "a server stale in all four variables refuses while its worker is live" 1 "stale tmux server environment (PATH entry 1 is /old/bin in the server" -- \
  "${fresh[@]}" BASH_ENV="$TMP/xpg-env" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
remedy=$(sed -n 's/.*; on testbox, run `\(.*\)` and try again.*/\1/p' <<<"$out")
[ -n "$remedy" ] && "${fresh[@]}" bash -c "$remedy" && ok "...printing commands that run" || ko "the printed remedy failed: $remedy -- $out"
expect "...after which the preflight passes" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
[ -n "$pane" ] && kill -0 "$pane" 2>/dev/null && [ "$("$REAL_TMUX" -L "$envsock" list-panes -t =iw-real -F '#{pane_pid}')" = "$pane" ] &&
  ok "...with the worker's session still running its process" || ko "the remedy cost the live session: pane $pane"
kill_real_server "$envsock"
tmux_startup "$HOME"
real_server "$envsock" iw-real
# The GitHub probe runs inside that server too (ludics-lite#374), as a throwaway session, and
# remain-on-exit must not leave it behind.
"$REAL_TMUX" -L "$envsock" set-option -g remain-on-exit on
expect "...and a real server started from the same environment passes" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
left=$("$REAL_TMUX" -L "$envsock" list-sessions -F '#{session_name}' 2>&1)
[ "$left" = iw-real ] && ok "...leaving no probe session behind" || ko "sessions after the probe: $left"
kill_real_server "$envsock"
# A server whose environment hands gh a dead credential (the shim reads SHIM_GH from the
# environment it runs in, as gh reads GH_TOKEN): this session's probe passes, the server's refuses.
real_server "$envsock" iw-real SHIM_GH=401
"$REAL_TMUX" -L "$envsock" new-session -d -s notes 'sleep 60' || ko "fixture: no second session on $envsock"
expect "a real server whose environment has a dead GitHub credential refuses a CLI launch" 1 \
  "PREFLIGHT REFUSED testbox: the running tmux server on testbox gives a new session a GitHub credential that does not work (gh api user: gh: Bad credentials (HTTP 401)): a CLI worker started now would inherit it; wait for its live worker session(s) (iw-real; .*to finish, then .*kill-server.* if it outlives them (kill-server also ends its non-worker session(s): notes)" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
expect "...but not a native one, which never runs under tmux" 0 "PREFLIGHT OK" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --native-claude --no-cross
# update-environment copies the variable from the launching client into each new session, so the
# worker gets this session's value whatever the global one is: the probe session does too.
"$REAL_TMUX" -L "$envsock" set-option -ga update-environment SHIM_GH
expect "...and passes once the server refreshes that variable from the client" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
kill_real_server "$envsock"
real_server "$envsock" notes SHIM_GH_CRED=none
expect "a real server whose git gets no credential refuses, and names kill-server" 1 \
  "server on testbox gives a new session a GitHub credential that does not work (git credential fill: fatal: could not read Username .*no worker session is live on it, so restart it with .* (kill-server also ends its non-worker session(s): notes) and try again" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
prints_command "...for that server" kill-server
kill_real_server "$envsock"
# The server must answer as the account this session proved, not merely with a live token: here it
# holds another account's, for gh and git alike.
real_server "$envsock" iw-real SHIM_GH_LOGIN=other-user
expect "a real server whose credential is another account's refuses" 1 "the running tmux server on testbox gives a new session a GitHub credential that does not work (gh api user answers as other-user, not as shim-user)" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
kill_real_server "$envsock"
# A server still holding the token every session used to export (ludics-lite#567): its credential
# works, so nothing refuses, but a CLI worker started there hands it to every process it starts.
real_server "$envsock" iw-real GH_TOKEN=ghp_dead
expect "a real server that still gives new sessions GH_TOKEN is noted, with the restart" 0 "PREFLIGHT OK testbox skills=[0-9a-f]* (a new session of the running tmux server on testbox gets GH_TOKEN, so a CLI worker started now hands the fleet PAT to every process it starts: wait for its live worker session(s) (iw-real; .*; ludics-lite#567)$" -- \
  "${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
expect "...and not when this session exports one too (its own export is the cause)" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  "${fresh[@]}" GH_TOKEN=ghp_dead FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
kill_real_server "$envsock"
# A probe session that reaches a server caught exiting is tried again, as a worker's session is
# (ludics-lite#658: a concurrent launch's probe session had been that server's last); one that
# keeps exiting still refuses, naming it.
echo 2 > "$TMP/exiting"
expect "a probe session that reaches an exiting tmux server is tried again, and passes" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  "${fresh[@]}" SHIM_TMUX_EXITING="$TMP/exiting" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
[ "$(cat "$TMP/exiting")" = 0 ] && ok "...past both of those refusals" || ko "the probe met $((2 - $(cat "$TMP/exiting"))) of the 2 exiting-server refusals, want both"
echo 9 > "$TMP/exiting"
expect "...while a server that keeps exiting still refuses, naming it" 1 "PREFLIGHT REFUSED testbox: tmux on testbox refused a probe session (server exited unexpectedly), so it would refuse a CLI worker's too" -- \
  "${fresh[@]}" SHIM_TMUX_EXITING="$TMP/exiting" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
[ "$(cat "$TMP/exiting")" = 4 ] && ok "...after five tries" || ko "tries against a server that keeps exiting: $((9 - $(cat "$TMP/exiting"))), want 5"
kill_real_server "$envsock"
# No server running: the worker's session starts one from this shell, run by tmux's default shell,
# whose startup can change the credential (zsh's ~/.zshenv sources env.sh on the anchor). A default
# shell that exports a dead one is refused though this shell's passes, and the probe's server exits
# with its session.
printf '#!/usr/bin/env bash\nexport SHIM_GH=401\nexec bash "$@"\n' > "$TMP/badshell"; chmod +x "$TMP/badshell"
nosock="fwtest-none-$$"
expect "with no server, a default shell whose startup sets a dead credential refuses" 1 "PREFLIGHT REFUSED testbox: a tmux server started from this session on testbox gives a new session a GitHub credential that does not work (gh api user: gh: Bad credentials (HTTP 401)), though this session's own passes: its default shell's startup files change it" -- \
  "${fresh[@]}" SHELL="$TMP/badshell" FLEET_TMUX_SOCKET="$nosock" "$FW" preflight testbox --no-probe --no-cross
for _ in $(seq 1 30); do "$REAL_TMUX" -L "$nosock" list-sessions >/dev/null 2>&1 || break; sleep 0.1; done
"$REAL_TMUX" -L "$nosock" list-sessions >/dev/null 2>&1 && ko "the probe left a tmux server running on $nosock" || ok "...and the server the probe started exits with it"
expect "...while a default shell that leaves it alone passes" 0 "PREFLIGHT OK testbox skills=[0-9a-f]*$" -- \
  "${fresh[@]}" SHELL="$(command -v bash)" FLEET_TMUX_SOCKET="$nosock" "$FW" preflight testbox --no-probe --no-cross
kill_real_server "$nosock"
printf '#!/usr/bin/env bash\nexport GITHUB_TOKEN=ghp_dead\nexec bash "$@"\n' > "$TMP/tokshell"; chmod +x "$TMP/tokshell"
expect "...and one whose startup exports a token is noted, naming the variable" 0 "PREFLIGHT OK testbox skills=[0-9a-f]* (a tmux server started from this session on testbox gives a new session GITHUB_TOKEN: its default shell's startup files export it" -- \
  "${fresh[@]}" SHELL="$TMP/tokshell" FLEET_TMUX_SOCKET="$nosock" "$FW" preflight testbox --no-probe --no-cross
kill_real_server "$nosock"
# A preflight killed outright (no trap runs) while its probe session is live: the probe ends that
# session itself, so a remain-on-exit server keeps no dead fw-ghprobe-* session.
real_server "$envsock" iw-real SHIM_GH_SLOW=3
"$REAL_TMUX" -L "$envsock" set-option -g remain-on-exit on
killtree() { local c; for c in $(pgrep -P "$1"); do killtree "$c"; done; kill -9 "$1" 2>/dev/null; }
"${fresh[@]}" FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross > /dev/null 2>&1 & pfpid=$!
seen=0; for _ in $(seq 1 150); do
  "$REAL_TMUX" -L "$envsock" list-sessions -F '#{session_name}' 2>/dev/null | grep -q '^fw-ghprobe-' && { seen=1; break; }
  sleep 0.1
done
killtree "$pfpid"; wait "$pfpid" 2>/dev/null
for _ in $(seq 1 100); do
  "$REAL_TMUX" -L "$envsock" list-sessions -F '#{session_name}' 2>/dev/null | grep -q '^fw-ghprobe-' || break
  sleep 0.1
done
left=$("$REAL_TMUX" -L "$envsock" list-sessions -F '#{session_name}' 2>&1)
if [ "$seen" = 1 ] && [ "$left" = iw-real ]; then ok "a probe session outlives no killed preflight, even under remain-on-exit"
else ko "probe session seen=$seen; sessions after the killed preflight: $left"; fi
kill_real_server "$envsock"
real_server "$envsock" iw-real SHIM_GH=hang
expect "a gh call that hangs only in the server is bounded and noted" 0 "PREFLIGHT OK .*(GitHub unreachable from testbox: in a tmux session: no answer from gh api user in 1s)" -- \
  "${fresh[@]}" FLEET_GH_TIMEOUT=1 FLEET_TMUX_SOCKET="$envsock" "$FW" preflight testbox --no-probe --no-cross
kill_real_server "$envsock"
}

# --- load: an asleep box is a row, not a failure ------------------------------------------------
# `load` is placement input, and the box it most often reports asleep is tuf-amd-linux (no Wake-on-LAN,
# manual wake; ludics-lite#320). The payload below is flotilla's own shape for an endpoint that did
# not answer, copied from http://mac-studio:7799/api/fleet on 2026-09-23 (`data` null, null
# averages, an ssh error). curl is shimmed on this case's PATH only.
section "load" && {
mkdir -p "$TMP/loadbin"
printf '#!/usr/bin/env bash\ncat "$SHIM_FLEET_JSON"\n' > "$TMP/loadbin/curl"; chmod +x "$TMP/loadbin/curl"
cat > "$TMP/fleet-asleep.json" <<'JSON'
{"machines":[
 {"name":"mac-studio","endpoints":{"local":{"kind":"unix","host":"local","ok":true,"data":{"counts":{"dune":0},"sessions":{"claude":[1],"codex":[]},"gpu":{"name":"Apple M4 Max"}},"avg":{"m5":{"cpu_pct":12.7,"gpu_util_pct":0}}}}},
 {"name":"tuf","sleep_status":null,"wol":false,"endpoints":{"linux":{"kind":"unix","host":"tuf-amd-linux","ok":false,"data":null,"error":"exit 255: ssh: connect to host tuf-amd-linux port 22: Operation timed out","fetched_at":null,"avg":{"m1":{"cpu_pct":null,"gpu_util_pct":null,"samples":0},"m5":{"cpu_pct":null,"gpu_util_pct":null,"samples":0},"m15":{"cpu_pct":null,"gpu_util_pct":null,"samples":0}}},"win":{"kind":"windows","host":"tuf-amd-win","ok":false,"data":null}}}
]}
JSON
tab=$'\t'
out=$(env PATH="$TMP/loadbin:$PATH" SHIM_FLEET_JSON="$TMP/fleet-asleep.json" "$FW" load 2>&1); rc=$?
if [ "$rc" -eq 0 ] && grep -q "^tuf${tab}tuf-amd-linux${tab}ok=false${tab}cpu5=?%" <<<"$out" &&
   grep -q "^mac-studio${tab}local${tab}ok=true" <<<"$out"; then
  ok "load reports a sleeping TUF as an ok=false row beside the live boxes, exit 0"
else ko "load over a sleeping TUF (rc=$rc) -- $out"; fi
# A number prints as the payload spelled it, as jq 1.8 prints a literal it did not compute with:
# 1E+2 stays 1E+2 (not 100.0), 3.50 keeps its zero, -0 its sign, and a lowercase exponent reads
# in jq's canonical spelling (1.5e3 is 1.5E+3), inside an array as well as alone; a number's
# length (its absolute value) keeps the literal too, its sign dropped.
cat > "$TMP/fleet-literals.json" <<'JSON'
{"machines":[{"name":3.50,"endpoints":{"e":{"kind":"unix","host":"h","ok":1.10,"data":{"counts":{"dune":-0},"sessions":{"claude":-3.50,"codex":-0},"gpu":{"name":[1.5e3,2]}},"avg":{"m5":{"cpu_pct":0.0000001,"gpu_util_pct":1E+2}}}}}]}
JSON
out=$(env PATH="$TMP/loadbin:$PATH" SHIM_FLEET_JSON="$TMP/fleet-literals.json" "$FW" load 2>&1); rc=$?
want="3.50${tab}h${tab}ok=1.10${tab}cpu5=1E-7%${tab}gpu5=1E+2%${tab}dune=-0${tab}claude=3.50${tab}codex=0${tab}gpu=[1.5E+3,2]"
if [ "$rc" -eq 0 ] && [ "$out" = "$want" ]; then
  ok "load prints each number as the payload spelled it, in jq 1.8's canonical form"
else ko "load over number literals (rc=$rc) -- got: $out -- want: $want"; fi
# A payload that parses only in part: jq printed the rows of every document before the one it
# could not parse, then refused -- the refusal comes after them, not instead of them.
{ printf '%s' '{"machines":[{"name":"a","endpoints":{"e":{"kind":"unix","host":"h","ok":true}}}]}'
  printf '%s' ' {"machines":[]} {"machines":'; } > "$TMP/fleet-cut.json"
out=$(env PATH="$TMP/loadbin:$PATH" SHIM_FLEET_JSON="$TMP/fleet-cut.json" FLEET_FLOTILLA=http://fl "$FW" load 2>&1); rc=$?
want="a${tab}h${tab}ok=true${tab}cpu5=?%${tab}gpu5=-%${tab}dune=?${tab}claude=0${tab}codex=0${tab}gpu=-
LOAD: unexpected payload from http://fl/api/fleet"
if [ "$rc" -eq 1 ] && [ "$out" = "$want" ]; then
  ok "load over a payload cut short prints the rows before the cut, then refuses, exit 1"
else ko "load over a cut payload (rc=$rc) -- got: $out -- want: $want"; fi
}

section "launch / attach / status / log with a project repo and --repo/--branch" && {
expect "launch without a lease refuses" 1 "LAUNCH REFUSED testbox/w1: you hold no coordinator lease" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w1
"$FW" claim --repos example/project >/dev/null
# --standing reserves only after worktree preparation, before any worker record/session exists.
jq -n '{request_id:"launch-standing", wave:"w", worker:"w-standing", transport:"cli",
  purpose:"fixture", agent_host:"testbox", execution_host:"testbox", repository:"example/project",
  requested_revision:"origin/master", kind:"correctness", standing:true, unexpected:true}' > "$TMP/standing.json"
expect "a refused standing reservation starts no worker" 1 "LAUNCH REFUSED testbox/w-standing: standing reservation failed; worktree kept" -- \
  env FLEET_BOXES=testbox "$FW" launch testbox w-standing --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w-standing --standing "$TMP/standing.json"
grep -q "notice: reusing existing worktree" <<<"$out" && ko "fresh preparation claimed reuse: $out" || ok "fresh preparation prints no reuse notice"
[ -d "$proj-worktrees/w-standing" ] && ok "...keeping the prepared worktree" || ko "reservation refusal lost the worktree"
[ ! -e "$ISSUE_WAVE_STATE/workers/w-standing" ] && ! "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" has-session -t iw-w-standing 2>/dev/null &&
  ok "...with no worker record or session" || ko "reservation refusal started a worker"
# The brief's removal is done and its connection then lost (ludics#1528): ssh's reason, and no word of ours on the brief.
jq '.agent_host = "other" | .execution_host = "other"' "$TMP/standing.json" > "$TMP/standing-lost.json"
expect "...nor on a box lost at the staged brief's removal" 1 "LAUNCH REFUSED other/w-lost: standing reservation failed; worktree kept" -- \
  env FLEET_BOXES="testbox other" SHIM_SSH_LOCAL=other SHIM_SSH_DROPS='case "$*" in "bash -s -- "*w-lost-*.md*) ;; *) false ;; esac' \
  "$FW" launch other w-lost --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w-lost --standing "$TMP/standing-lost.json"
grep -q "^Connection to other closed by remote host\.$" <<<"$out" && ! grep -qi "brief" <<<"$out" && ! ls "$ISSUE_WAVE_STATE/incoming"/w-lost-*.md >/dev/null 2>&1 &&
  ok "...whose brief is gone, with ssh's reason alone said of it" || ko "a removal lost: $out"
jq 'del(.unexpected)' "$TMP/standing.json" > "$TMP/standing-ok.json"
expect "a standing launch reuses the prepared worktree and reserves before starting" 0 "LAUNCHED testbox/w-standing " -- \
  env FLEET_BOXES=testbox "$FW" launch testbox w-standing --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w-standing --standing "$TMP/standing-ok.json"
grep -q "notice: reusing existing worktree" <<<"$out" && ok "pre-existing preparation prints its reuse notice" || ko "reuse notice missing: $out"
settle w-standing
"$FW" execution list > "$TMP/standing-record.json"
jq -e --arg co "$proj-worktrees/w-standing" 'any(.[]; .request_id == "launch-standing" and .state == "launching" and .checkout == $co)' "$TMP/standing-record.json" >/dev/null &&
  ok "...recording the resolved checkout" || ko "standing checkout was not filled"
jq -e 'has("checkout") | not' "$TMP/standing-ok.json" >/dev/null && ok "...leaving the input payload unchanged" || ko "launch rewrote the input payload"
cp "$ISSUE_WAVE_STATE/workers/w-standing/meta" "$TMP/standing-meta"
expect "--replace does not silently reuse an outstanding standing dispatch" 1 "already dispatched" -- \
  env FLEET_BOXES=testbox "$FW" launch testbox w-standing --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w-standing --standing "$TMP/standing-ok.json" --replace
cmp -s "$TMP/standing-meta" "$ISSUE_WAVE_STATE/workers/w-standing/meta" && ok "...preserving the previous worker record" || ko "refused retry changed the worker record"
jq -n '{request_id:"launch-standing", verdict:"not-launched", log:"/dev/null", evidence:"fixture complete"}' > "$TMP/standing-done.json"
"$FW" execution conclude "$TMP/standing-done.json" >/dev/null || ko "could not conclude fixture standing reservation"
# ludics#1023: a start refusal proven to precede run.sh (farside's LAUNCH_NOT_STARTED: here tmux
# refusing the session, the start fence still held) concludes the reservation not-launched itself;
# a start after which run.sh had run (tm_worker's 2) stays LAUNCH UNKNOWN with its record kept.
standing_req() { # <request id> <worker> -> a standing reservation payload for testbox
  jq -n --arg id "$1" --arg w "$2" '{request_id:$id, wave:"w", worker:$w, transport:"cli", purpose:"fixture",
    agent_host:"testbox", execution_host:"testbox", repository:"example/project", requested_revision:"origin/master",
    kind:"correctness", standing:true}' > "$TMP/$1.json"
  printf '%s\n' "$TMP/$1.json"
}
expect "a standing start refused before run.sh concludes its reservation not-launched" 1 \
  "^LAUNCH NOT STARTED launch-standing-nf: testbox/w-standing-nf: far-side startup refused before starting anything$" -- \
  env FLEET_BOXES=testbox SHIM_TMUX_FAIL_NEW=1 "$FW" launch testbox w-standing-nf --target-repo example/project --kind claude --brief "$brief" \
    --repo "$proj" --branch claude/w-standing-nf --standing "$(standing_req launch-standing-nf w-standing-nf)"
grep -q "^LAUNCH REFUSED testbox/w-standing-nf: tmux failed$" <<<"$out" && ! grep -q "LAUNCH UNKNOWN" <<<"$out" &&
  ok "...after the far side's own refusal line, with no UNKNOWN" || ko "proven pre-start refusal output -- $out"
"$FW" execution list > "$TMP/standing-nf.json"
"$FW" execution list --active > "$TMP/standing-nf-active.json"
jq -e 'any(.[]; .request_id == "launch-standing-nf" and .verdict == "not-launched")' "$TMP/standing-nf.json" >/dev/null &&
  jq -e 'all(.[]; .request_id != "launch-standing-nf")' "$TMP/standing-nf-active.json" >/dev/null &&
  ok "...its record concluded and gone from the outstanding list" || ko "proven pre-start record: $(jq -c '.[] | select(.request_id == "launch-standing-nf")' "$TMP/standing-nf.json")"
[ ! -e "$ISSUE_WAVE_STATE/workers/w-standing-nf" ] && [ -d "$proj-worktrees/w-standing-nf" ] &&
  ok "...with no worker record, the worktree kept" || ko "proven pre-start refusal: record $(ls "$ISSUE_WAVE_STATE/workers/w-standing-nf" 2>&1 | tr '\n' ' ')"
echo 1 > "$TMP/exiting-standing"
expect "a standing start after which run.sh had run stays UNKNOWN" 4 \
  "^LAUNCH UNKNOWN testbox/w-standing-rs: reservation launch-standing-rs remains dispatched" -- \
  env FLEET_BOXES=testbox SHIM_TMUX_EXITING="$TMP/exiting-standing" SHIM_TMUX_EXITING_S='iw-w-standing-rs' SHIM_TMUX_EXITING_HOW=ran \
    "$FW" launch testbox w-standing-rs --target-repo example/project --kind claude --brief "$brief" \
    --repo "$proj" --branch claude/w-standing-rs --standing "$(standing_req launch-standing-rs w-standing-rs)"
grep -q "run.sh had started" <<<"$out" && ! grep -q "NOT STARTED" <<<"$out" &&
  ok "...after the far side's run.sh-started line, concluding nothing" || ko "run.sh-started output -- $out"
"$FW" execution list --active > "$TMP/standing-rs-active.json"
jq -e 'any(.[]; .request_id == "launch-standing-rs" and .state == "launching")' "$TMP/standing-rs-active.json" >/dev/null &&
  [ -f "$ISSUE_WAVE_STATE/workers/w-standing-rs/meta" ] &&
  ok "...its reservation still outstanding and the worker record kept" || ko "run.sh-started record: $(jq -c '.' "$TMP/standing-rs-active.json")"
fixture_done launch-standing-rs
# --plan-only (#872, workers.py's PLAN ONLY): against a red base that refuses an ordinary launch, the
# worker starts, and its record names the commit its checkout was at, however the checkout was made.
startup_head() { sed -n 's/^startup_head=//p' "$ISSUE_WAVE_STATE/workers/$1/meta"; }
plan_only() { # <worker> <launch option>... -> the launch, against a red base
  local w="$1"; shift
  env FLEET_BOXES=testbox SHIM_BASE_RC=1 "$FW" launch testbox "$w" --target-repo example/project --kind claude --brief "$brief" "$@"
}
expect "a red base refuses an ordinary launch" 1 "BASE REFUSED" -- plan_only w-plan --repo "$proj" --branch claude/w-plan
expect "...and not a --plan-only one, which names the gate to run at GO" 0 \
  "^BASE GATE DEFERRED testbox/w-plan: --plan-only; before GO_IMPLEMENT run fleet-worker.sh gate --target-repo example/project --base-branch master$" -- \
  plan_only w-plan --repo "$proj" --branch claude/w-plan --plan-only --result-file "$TMP/w-plan.json"
planbase=$(git -C "$proj" rev-parse origin/master)
[ "$(startup_head w-plan)" = "$planbase" ] && grep -q "^LAUNCHED testbox/w-plan .* startup_head=$planbase cwd=" <<<"$out" &&
  jq -e --arg h "$planbase" '.startup_head == $h and .worker == "w-plan"' "$TMP/w-plan.json" >/dev/null &&
  ok "...its record, LAUNCHED line and result naming a fresh worktree's commit" || ko "fresh startup_head: $(startup_head w-plan) want $planbase; $(cat "$TMP/w-plan.json"); $out"
settle w-plan
git -C "$proj-worktrees/w-plan" commit -q --allow-empty -m "past the base"
planhead=$(git -C "$proj-worktrees/w-plan" rev-parse HEAD)
expect "--plan-only over a reused worktree past the fetched base" 0 "LAUNCHED testbox/w-plan .* startup_head=$planhead cwd=" -- \
  plan_only w-plan --repo "$proj" --branch claude/w-plan --plan-only --replace
[ "$planhead" != "$planbase" ] && [ "$(startup_head w-plan)" = "$planhead" ] &&
  ok "...records the worktree's own commit, not the base" || ko "reused startup_head: $(startup_head w-plan) want $planhead"
settle w-plan
git -C "$proj-worktrees/w-plan" commit -q --allow-empty -m "after the start"
printf 'go on\n' > "$TMP/plan-go.md"
expect "a resume of a --plan-only worker" 0 "RESUMED testbox/w-plan" -- "$FW" unstick testbox w-plan --message "$TMP/plan-go.md"
[ "$(startup_head w-plan)" = "$planhead" ] && ok "...keeps the commit it first started from" || ko "resumed startup_head: $(startup_head w-plan) want $planhead"
settle w-plan
git -C "$proj" worktree add -q --detach "$TMP/plan-cwd" "$planhead" || ko "no detached worktree (setup)"
expect "--plan-only over a detached --cwd" 0 "LAUNCHED testbox/w-plan-cwd .* startup_head=$planhead cwd=" -- plan_only w-plan-cwd --cwd "$TMP/plan-cwd" --plan-only
[ "$(startup_head w-plan-cwd)" = "$planhead" ] && ok "...records its commit" || ko "--cwd startup_head: $(startup_head w-plan-cwd) want $planhead"
settle w-plan-cwd
git init -q "$TMP/plan-unborn"
expect "a --plan-only checkout with no commit concludes its reservation not-launched" 1 \
  "^LAUNCH NOT STARTED launch-plan-unborn: testbox/w-plan-unborn: far-side startup refused before starting anything$" -- \
  plan_only w-plan-unborn --cwd "$TMP/plan-unborn" --plan-only --standing "$(standing_req launch-plan-unborn w-plan-unborn)"
grep -q "^LAUNCH REFUSED testbox/w-plan-unborn: --plan-only records the commit the worker starts from, and .* has no readable HEAD$" <<<"$out" &&
  [ ! -e "$ISSUE_WAVE_STATE/workers/w-plan-unborn" ] && ! "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" has-session -t iw-w-plan-unborn 2>/dev/null &&
  ok "...saying why, with no record or session" || ko "unborn HEAD refusal -- $out"
cp "$ISSUE_WAVE_STATE/workers/w-plan-cwd/meta" "$TMP/plan-cwd-meta"
expect "a --plan-only --replace refused for its HEAD" 1 "has no readable HEAD (previous record restored)" -- \
  plan_only w-plan-cwd --cwd "$TMP/plan-unborn" --plan-only --replace
cmp -s "$TMP/plan-cwd-meta" "$ISSUE_WAVE_STATE/workers/w-plan-cwd/meta" && ok "...puts the previous record back" || ko "a refused --replace changed the record"
[ -z "$(startup_head w-standing)" ] && ok "an ordinary launch's record has no startup_head" || ko "an ordinary record names $(startup_head w-standing)"
# --repo is a checkout path on the box; --target-repo is owner/repo. A missing --repo shaped like
# owner/name is the two swapped, refused as usage; an existing relative path of that shape is
# still a path (here a plain directory, so the launch goes on and fails at its fetch).
expect "launch refuses an owner/name --repo that is no path on the box" 2 "launch: --repo takes the path of a checkout on testbox, not a GitHub owner/name like example/project; the GitHub repository goes in --target-repo" -- \
  "$FW" launch testbox w-swap --target-repo example/project --kind claude --brief "$brief" --repo example/project --branch claude/w-swap
mkdir -p "$TMP/relrepo/example/project"
expect "an existing relative --repo shaped like owner/name is still a path" 1 "fetch failed in example/project" -- \
  bash -c 'cd "$1" && shift && "$@"' _ "$TMP/relrepo" "$FW" launch testbox w-rel --target-repo example/project --kind claude --brief "$brief" --repo example/project --branch claude/w-rel
expect "launch says on stderr which sibling did not answer, and still launches" 0 "preflight note for testbox/w-cross: (cross-box unreachable, asleep or off the network: otherbox)" -- \
  env FLEET_BOXES="testbox otherbox" SHIM_SSH_DOWN=otherbox "$FW" launch testbox w-cross --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
settle w-cross
echo x >> "$repo/ship-pr/SKILL.md"
expect "launch runs the preflight on the box and refuses a dirty served tree" 1 "LAUNCH REFUSED testbox/w1: PREFLIGHT REFUSED testbox: 1 local change(s) in the served tree" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w1
git -C "$repo" checkout -q -- .
# The launch's far side re-reads the tmux server just before new-session (ludics-lite#327): the
# base gate between it and the preflight can take minutes. Here the server turns stale during it.
printf 'PATH=%s\nROCM_PATH=/usr\n' "$PATH" > "$TMP/genv-late"; rm -f "$TMP/stale-now"
expect "a tmux server that turns stale after the preflight still refuses the launch" 1 "LAUNCH REFUSED testbox/wz: stale tmux server environment (ROCM_PATH is /usr in the server" -- \
  env -u ROCM_PATH -u HIP_PATH -u OPAM_SWITCH_PREFIX SHIM_TMUX_GENV="$TMP/genv-late" SHIM_TMUX_GENV_WHEN="$TMP/stale-now" SHIM_BASE_TOUCH="$TMP/stale-now" \
  "$FW" launch testbox wz --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
grep -q 'PREFLIGHT REFUSED' <<<"$out" && ko "the stale server was caught by the preflight, not the late re-read -- $out" || ok "the late re-read, not the preflight, caught it"
[ -e "$ISSUE_WAVE_STATE/workers/wz" ] && ko "a stale-server refusal left a record behind" || ok "a stale-server refusal leaves no record"
rm -f "$TMP/stale-now"
# ...and so is its GitHub probe of that server (ludics-lite#374): here the server's credential
# dies during the base gate, after the preflight's probe of the same server passed.
"${fresh[@]}" "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" new-session -d -s holder374 'sleep 300'
"$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" set-environment -g SHIM_GH_DEAD_WHEN "$TMP/gh-dead-now"; rm -f "$TMP/gh-dead-now"
expect "a tmux server whose GitHub credential dies after the preflight still refuses the launch" 1 "LAUNCH REFUSED testbox/wg: the running tmux server on testbox gives a new session a GitHub credential that does not work (gh api user: gh: Bad credentials (HTTP 401)): a CLI worker started now would inherit it" -- \
  env SHIM_BASE_TOUCH="$TMP/gh-dead-now" "$FW" launch testbox wg --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
[ -e "$ISSUE_WAVE_STATE/workers/wg" ] && ko "a GitHub refusal at launch left a record behind" || ok "...and leaves no record"
"$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" set-environment -gu SHIM_GH_DEAD_WHEN; rm -f "$TMP/gh-dead-now"
"$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" kill-session -t =holder374
# The late probe first re-proves the launch's own far-side shell, the one a new server would start
# from: here its credential dies during the base gate, with no server running.
nosock="fwtest-none-$$"
expect "with no tmux server, a credential that dies after the preflight still refuses the launch" 1 "LAUNCH REFUSED testbox/wn: GitHub credential refused in a non-interactive session on testbox (gh api user: gh: Bad credentials (HTTP 401)) -- \`fleet-worker.sh preflight testbox\` names the repair" -- \
  env FLEET_TMUX_SOCKET="$nosock" SHIM_GH_DEAD_WHEN="$TMP/gh-dead-now" SHIM_BASE_TOUCH="$TMP/gh-dead-now" "$FW" launch testbox wn --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
"$REAL_TMUX" -L "$nosock" list-sessions >/dev/null 2>&1 && ko "the refused launch started a tmux server on $nosock" || ok "...and starts no server"
[ -e "$ISSUE_WAVE_STATE/workers/wn" ] && ko "a no-server GitHub refusal left a record behind" || ok "...and leaves no record"
rm -f "$TMP/gh-dead-now"
expect "launch creates the worktree and reports the session" 0 "LAUNCHED testbox/w1 kind=claude session=[0-9a-f-]\{36\} model=opus effort=default cwd=$proj-worktrees/w1" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w1 -- --model opus
[ -d "$proj-worktrees/w1" ] && [ "$(git -C "$proj-worktrees/w1" rev-parse --abbrev-ref HEAD)" = claude/w1 ] && ok "worktree on the requested branch" || ko "worktree missing or wrong branch"
grep -q -- "--model opus" "$ISSUE_WAVE_STATE/workers/w1/run.sh" && ok "extra CLI args reach the command line" || ko "extra args lost"
# ludics-lite#259: a claude worker is one stream-json process fed from input.jsonl, the brief first.
grep -q -- "{ tail -n +1 -f .*input.jsonl .* | {" "$ISSUE_WAVE_STATE/workers/w1/run.sh" && grep -q -- "claude -p --input-format stream-json --output-format stream-json --verbose --replay-user-messages " "$ISSUE_WAVE_STATE/workers/w1/run.sh" &&
  ok "a claude worker runs one stream-json process fed from its input channel" || ko "claude command: $(cat "$ISSUE_WAVE_STATE/workers/w1/run.sh")"
[ "$(jq -j '.message.content' "$ISSUE_WAVE_STATE/workers/w1/input.jsonl")" = "$(cat "$brief")" ] && [ "$(grep -c '' "$ISSUE_WAVE_STATE/workers/w1/input.jsonl")" -eq 1 ] &&
  ok "the brief is the channel's first line, byte for byte" || ko "input.jsonl: $(cat "$ISSUE_WAVE_STATE/workers/w1/input.jsonl")"
expect "attach returns IDLE when the turn ends: the process stays up for the next message" 0 "IDLE testbox/w1 success is_error=false .* | awaiting input" -- within w1 "$FW" attach testbox w1 --interval 1
expect "...ls reads it as IDLE" 0 "testbox/w1 IDLE kind=claude" -- "$FW" ls testbox
expect "...status names the turn state and no unread input" 0 "IDLE testbox/w1 kind=claude .* | turn=ended background_tasks=0 unread=0 | " -- "$FW" status testbox w1
expect "...and attach re-armed on an IDLE worker answers at once" 0 "IDLE testbox/w1 " -- within w1 "$FW" attach testbox w1 --interval 30
expect "close ends an IDLE worker and prints the final verdict" 0 "DONE testbox/w1 exit=0 success is_error=false" -- "$FW" close testbox w1
[ ! -e "$ISSUE_WAVE_STATE/workers/w1/feeder.pid" ] && ok "the process's end removes its feeder pid" || ko "feeder pid left behind"
expect "close of an ended worker prints its verdict as it stands" 0 "DONE testbox/w1 exit=0" -- "$FW" close testbox w1
git -C "$proj" branch -q -f alt-base master && echo b > "$proj/b" && git -C "$proj" add b && git -C "$proj" commit -q -m b && git -C "$proj" push -q origin master alt-base
expect "FLEET_BASE_REF sets the worktree's start point when --base is not given" 0 "LAUNCHED testbox/wb " -- \
  env FLEET_BASE_REF=origin/alt-base "$FW" launch testbox wb --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/wb
[ "$(git -C "$proj-worktrees/wb" rev-parse HEAD)" = "$(git -C "$proj" rev-parse origin/alt-base)" ] && ok "worktree started from FLEET_BASE_REF" || ko "worktree did not start from FLEET_BASE_REF"
settle wb
[ "$(cat "$ISSUE_WAVE_STATE/workers/w1/brief.md")" = "$(cat "$brief")" ] && ok "brief crossed byte-for-byte" || ko "brief mangled"
expect "status after exit names head and branch" 0 "EXITED(0) testbox/w1 kind=claude .*branch=claude/w1" -- "$FW" status testbox w1
git_dir_repo status
expect "...the worktree's own, under a caller's GIT_DIR" 0 " | head=$(git -C "$proj-worktrees/w1" rev-parse --short HEAD) .* branch=claude/w1 " -- env GIT_DIR="$git_dir_repo/.git" "$FW" status testbox w1
expect "log prints the assistant text" 0 "did: Fix issue #1" -- "$FW" log testbox w1
expect "unknown worker is UNKNOWN, exit 3" 3 "UNKNOWN testbox/nope" -- "$FW" status testbox nope
expect "the literal box name local is the same box, labelled as typed" 0 "EXITED(0) local/w1 kind=claude" -- "$FW" status local w1
printf 'a different brief\n' > "$TMP/brief2.md"
expect "a finished worker's name is not reused silently" 1 "finished worker's record is here" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$TMP/brief2.md" --cwd "$proj-worktrees/w1"
[ "$(cat "$ISSUE_WAVE_STATE/workers/w1/brief.md")" = "$(cat "$brief")" ] && ok "a refused launch leaves the recorded brief untouched" || ko "refused launch overwrote brief.md"
grep -q '^w1-' <<<"$(ls "$ISSUE_WAVE_STATE/incoming/" 2>/dev/null)" && ko "refused launch left its staged brief behind" || ok "refused launch cleans up its staged brief"
git -C "$proj-worktrees/w1" checkout -q -b other
expect "a reused worktree on another branch refuses" 1 "exists but is on 'other', not claude/w1" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w1 --replace
git -C "$proj-worktrees/w1" checkout -q claude/w1 && git -C "$proj-worktrees/w1" branch -q -D other
foreign="$proj-worktrees/wx"; git init -q -b claude/wx "$foreign" && echo z > "$foreign/z" && git -C "$foreign" add z && git -C "$foreign" commit -q -m z
expect "a foreign repository at the derived path is refused even on the right branch" 1 "exists but is not a worktree of" -- \
  "$FW" launch testbox wx --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/wx
rm -rf "$foreign"
expect "a reused worktree on the requested branch is accepted" 0 "reusing existing worktree .* (on claude/w1)" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/w1 --replace
settle w1
orphan_cli w1 30 & orphan=$!
expect "--replace refuses while a process still carries the old worker's path" 1 "a CLI from the previous launch is still running" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj-worktrees/w1" --replace
kill "$orphan" 2>/dev/null; wait "$orphan" 2>/dev/null
rm -rf "$ISSUE_WAVE_STATE/replaced"; : > "$ISSUE_WAVE_STATE/replaced"
expect "--replace with an unusable archive namespace refuses and changes nothing" 1 "cannot archive the previous record .* nothing was changed" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj-worktrees/w1" --replace
[ -s "$ISSUE_WAVE_STATE/workers/w1/stream.jsonl" ] && [ -f "$ISSUE_WAVE_STATE/workers/w1/exit" ] && ok "the old record is intact" || ko "old record damaged by a failed archive"
rm -f "$ISSUE_WAVE_STATE/replaced"
oldstream=$(cat "$ISSUE_WAVE_STATE/workers/w1/stream.jsonl")
expect "--replace archives the previous record and starts a fresh one" 0 "LAUNCHED testbox/w1 .* replaced=.*/replaced/w1-" -- \
  "$FW" launch testbox w1 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj-worktrees/w1" --replace
arch=$(printf '%s' "$out" | sed -n 's/.* replaced=//p')
[ -n "$arch" ] && [ "$(cat "$arch/stream.jsonl")" = "$oldstream" ] && [ -f "$arch/exit" ] && ok "the archived record keeps the old stream and exit" || ko "archive missing or incomplete: $arch"
[ "$(cat "$ISSUE_WAVE_STATE/workers/w1/brief.md")" = "$(cat "$brief")" ] && ok "the fresh record has the new brief" || ko "fresh record brief wrong"
settle w1
expect "ls lists local workers with state" 0 "testbox/w1 EXITED(0) kind=claude" -- "$FW" ls testbox
out=$(FLEET_BOXES="testbox" "$FW" ls 2>&1)
[ "$(printf '%s\n' "$out" | grep -c '/w1 ')" -eq 1 ] && grep -q '^local/w1 ' <<<"$out" && ok "default ls sweeps the fleet minus the local box, once" || ko "default ls: $out"
}

section "failure verdicts" && {
need_lease   # this section and every one below launch workers; see the shared setup above
# Its result text says `is_error=false`: the verdict reads the field, never the text.
printf 'FAIL on purpose; is_error=false\n' > "$TMP/fail.md"
"$FW" launch testbox wf --target-repo example/project --kind claude --brief "$TMP/fail.md" --cwd "$proj" >/dev/null
expect "an erroring turn attaches as FAILED idle, exit 1: the process awaits input" 1 "FAILED testbox/wf idle error_during_execution is_error=true .* | awaiting input" -- within wf "$FW" attach testbox wf --interval 1
expect "...and its close reports the failed last turn" 1 "FAILED testbox/wf exit=0 error_during_execution is_error=true" -- "$FW" close testbox wf
tail -n +1 -f "$ISSUE_WAVE_STATE/workers/wf/input.jsonl" >/dev/null 2>&1 & stale=$!; echo "$stale" > "$ISSUE_WAVE_STATE/workers/wf/feeder.pid"
expect "close of an ended worker still prints its verdict" 1 "FAILED testbox/wf exit=0" -- "$FW" close testbox wf
sleep 0.5; kill -0 "$stale" 2>/dev/null && { ko "...but left a feeder that outlived its CLI running"; kill "$stale"; } || ok "...after ending a feeder that outlived its CLI"
wait "$stale" 2>/dev/null
# A CLI that outlived its session and finished its turn idles on its input forever: attach says so.
orphan_cli wf 6 & orphan=$!; t0=$(date +%s)
expect "attach reports an orphaned CLI whose turn ended, rather than waiting on it" 1 "ORPHANED testbox/wf: its turn ended but the CLI outlived its tmux session" -- within wf "$FW" attach testbox wf --interval 1
[ $(( $(date +%s) - t0 )) -lt 5 ] && ok "...at once" || ko "attach waited out the orphan"
kill "$orphan" 2>/dev/null; wait "$orphan" 2>/dev/null
printf 'HALFTURN\n' > "$TMP/half.md"
"$FW" launch testbox whalf --target-repo example/project --kind claude --brief "$TMP/half.md" --cwd "$proj" >/dev/null
expect "a process that ended inside a later turn is FAILED, not DONE on the earlier result" 1 "FAILED testbox/whalf exit=0 success is_error=false .* | the process ended mid-turn (turn=working" -- within whalf "$FW" attach testbox whalf --interval 1
printf 'SILENT\n' > "$TMP/silent.md"
"$FW" launch testbox wsil --target-repo example/project --kind claude --brief "$TMP/silent.md" --cwd "$proj" >/dev/null
expect "exit 0 with no terminal event is FAILED, not DONE" 1 "FAILED testbox/wsil exit=0 no terminal event" -- within wsil "$FW" attach testbox wsil --interval 1
printf 'SLEEP 30\n' > "$TMP/slow.md"
# status's unreadable sources (ludics#1668): a worker working in a repository of its own, which the
# cases below break, read once it has gone (status reads the same fields in any state).
git init -q "$TMP/wslot-repo" && git -C "$TMP/wslot-repo" -c user.name=t -c user.email=t@t commit -q --allow-empty -m init
"$FW" launch testbox wslot --target-repo example/project --kind claude --brief "$TMP/slow.md" --cwd "$TMP/wslot-repo" >/dev/null; sleep 1
tmux -L "$FLEET_TMUX_SOCKET" kill-session -t iw-wslot
# Unreadable sources read `?`, never a value (the driver judges none of them).
# The stream moved aside, so grep fails whatever the user (a mode-000 file reads under UID 0).
mv "$ISSUE_WAVE_STATE/workers/wslot/stream.jsonl" "$TMP/wslot-stream"
expect "status says ? events and ?s quiet for a stream it cannot read, not 0 and the epoch" 0 " stream: ? events, ?s quiet," -- "$FW" status testbox wslot
mv "$TMP/wslot-stream" "$ISSUE_WAVE_STATE/workers/wslot/stream.jsonl"
printf 'garbage' > "$TMP/wslot-repo/.git/index"
expect "...dirty=? for a git status that fails, not a clean tree" 0 " dirty=? branch=" -- "$FW" status testbox wslot
rm -f "$TMP/wslot-repo/.git/index"
born=$(git -C "$TMP/wslot-repo" symbolic-ref HEAD)
git -C "$TMP/wslot-repo" symbolic-ref HEAD refs/heads/unborn
expect "...head=? for a tip that does not read, not an empty hash" 0 " | head=? " -- "$FW" status testbox wslot
git -C "$TMP/wslot-repo" symbolic-ref HEAD "$born"
# A signed tip under log.showSignature: the signature's lines stay out of the one status line.
ssh-keygen -q -t ed25519 -N '' -f "$TMP/wslot-sign" </dev/null >/dev/null 2>&1 &&
  git -C "$TMP/wslot-repo" -c gpg.format=ssh -c user.signingkey="$TMP/wslot-sign.pub" -c user.name=t -c user.email=t@t \
    commit -q -S --allow-empty -m signed && git -C "$TMP/wslot-repo" config log.showSignature true ||
  ko "could not sign the fixture's tip (setup)"
out=$("$FW" status testbox wslot 2>/dev/null)
[ "$(grep -c . <<<"$out")" = 1 ] && grep -q " | head=[0-9a-f]\{4,\} " <<<"$out" &&
  ok "...and a signed tip under log.showSignature is one status line with its hash" || ko "signed tip status -- $out"
"$FW" launch testbox wv --target-repo example/project --kind claude --brief "$TMP/slow.md" --cwd "$proj" >/dev/null
sleep 1; tmux -L "$FLEET_TMUX_SOCKET" kill-session -t iw-wv
expect "a killed session with no exit record is VANISHED, exit 3" 3 "VANISHED testbox/wv" -- within wv "$FW" attach testbox wv --interval 1
expect "relaunching a vanished name refuses without --replace" 1 "left no exit record" -- "$FW" launch testbox wv --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
# An orphan: tmux gone, a process still carrying the worker's state dir. Supervision must see it.
orphan_cli wv 60 & orphan=$!; sleep 0.5
expect "status reports an orphaned CLI as ORPHANED" 0 "ORPHANED testbox/wv" -- "$FW" status testbox wv
# ludics#1745: `status --tree` lists the CLI's descendants for wave drive's A STALL, the status line
# last; a process outside the CLI's tree is not listed, and plain `status` stays one line.
sleep 59 & bystander=$!
# Its start is the kernel's start tick on Linux (T<tick>), ps's lstart elsewhere.
start_re='[A-Z][a-z][a-z] [A-Z][a-z][a-z] [0-9][0-9]* [0-9:]* [0-9]*'
[ "$(uname -s)" = Linux ] && start_re='T[0-9][0-9]*'
expect "status --tree lists the CLI's descendants with their CPU time and start" 0 \
  "^PROC [0-9][0-9]* $orphan [0-9][0-9:.-]* $start_re sleep 60$" -- "$FW" status testbox wv --tree
grep -q "^TREE roots=$orphan\$" <<<"$out" && ! grep -q "^PROC $bystander " <<<"$out" && [ "$(tail -n 1 <<<"$out" | cut -c1-9)" = "ORPHANED " ] &&
  ok "...under its TREE line, a bystander unlisted, the status line last" || ko "status --tree layout -- $out"
out=$("$FW" status testbox wv 2>&1)
[ "$(grep -c . <<<"$out")" = 1 ] && ok "...and plain status is still one line" || ko "plain status grew lines -- $out"
kill "$bystander" 2>/dev/null; wait "$bystander" 2>/dev/null
expect "status takes --tree and --slots only" 2 "takes --tree and --slots, each at most once" -- "$FW" status testbox wv --tree --tree
expect "ls reports it as ORPHANED too" 0 "testbox/wv ORPHANED" -- "$FW" ls testbox
# Release the orphan only once attach has observed it live and entered its interval sleep (ludics#1414).
real_sleep=$(command -v sleep)
mkdir -p "$TMP/bin-orphan-attach"
rm -f "$TMP/orphan-attach-polled"
cat > "$TMP/bin-orphan-attach/sleep" <<'SH'
#!/bin/sh
if [ "${1:-}" = "7" ]; then
  if [ ! -e "$ORPHAN_MARK" ] && kill -0 "$ORPHAN_PID" 2>/dev/null; then
    : > "$ORPHAN_MARK"
    kill "$ORPHAN_PID" 2>/dev/null || true
  fi
  exec "$REAL_SLEEP" 0.1
fi
exec "$REAL_SLEEP" "$@"
SH
chmod +x "$TMP/bin-orphan-attach/sleep"
expect "attach waits for the orphan to exit and then reports VANISHED" 3 "VANISHED testbox/wv" -- \
  within wv env PATH="$TMP/bin-orphan-attach:$PATH" REAL_SLEEP="$real_sleep" ORPHAN_PID="$orphan" ORPHAN_MARK="$TMP/orphan-attach-polled" \
  "$FW" attach testbox wv --interval 7
[ -e "$TMP/orphan-attach-polled" ] && ! kill -0 "$orphan" 2>/dev/null && ok "attach held while the orphan lived" || ko "attach returned before the orphan exited"
kill "$orphan" 2>/dev/null; wait "$orphan" 2>/dev/null
rm -rf "$TMP/bin-orphan-attach" "$TMP/orphan-attach-polled"
expect "status --tree says a worker with no CLI process" 0 "^TREE? no CLI process of testbox/wv" -- "$FW" status testbox wv --tree
# ludics-lite#361: a DONE turn that ended announcing a pending wait is marked, not failed.
printf 'The watch is ARMED; it will wake me\n' > "$TMP/strand.md"
"$FW" launch testbox wst --target-repo example/project --kind claude --brief "$TMP/strand.md" --cwd "$proj" >/dev/null
expect "a final message announcing a pending wait marks IDLE as a PROBABLE STRAND when no background task is listed, exit still 0" 0 \
  'IDLE testbox/wst .* | PROBABLE STRAND: the final message says "will wake me"; no background task of the worker is pending' -- within wst "$FW" attach testbox wst --interval 1
expect "...and so does the DONE its close prints" 0 \
  'DONE testbox/wst exit=0 .* | PROBABLE STRAND: the final message says "will wake me"' -- "$FW" close testbox wst
printf 'The watch returned rc=0 and it merged\n' > "$TMP/nostrand.md"
"$FW" launch testbox wns --target-repo example/project --kind claude --brief "$TMP/nostrand.md" --cwd "$proj" >/dev/null
out=$(within wns "$FW" attach testbox wns --interval 1 2>&1)
grep -q '^IDLE testbox/wns ' <<<"$out" && ! grep -q 'PROBABLE STRAND' <<<"$out" && ok "a final message with no listed phrase is a plain IDLE" || ko "unlisted final message: $out"
settle wns
# A turn that ends with a background task listed is not the worker idle: the task's completion
# starts a turn of its own (Claude Code 2.1.282), so attach waits it out.
printf 'BG 5 then report\n' > "$TMP/bg.md"
"$FW" launch testbox wbg --target-repo example/project --kind claude --brief "$TMP/bg.md" --cwd "$proj" >/dev/null
for i in $(seq 1 20); do grep -q '"background_tasks_changed","tasks":\[{' "$ISSUE_WAVE_STATE/workers/wbg/stream.jsonl" 2>/dev/null && break; sleep 0.25; done
expect "a turn ended with a background task listed reads as RUNNING, not IDLE" 0 "RUNNING testbox/wbg .* turn=ended background_tasks=1 " -- "$FW" status testbox wbg
for i in $(seq 1 40); do grep -q '"tasks":\[\]' "$ISSUE_WAVE_STATE/workers/wbg/stream.jsonl" 2>/dev/null && break; sleep 0.25; done
expect "...and the task list clearing starts the task's turn before its notification or init: RUNNING, turn=working" 0 "RUNNING testbox/wbg .* turn=working background_tasks=0 " -- "$FW" status testbox wbg
for i in $(seq 1 40); do grep -q '"task_notification"' "$ISSUE_WAVE_STATE/workers/wbg/stream.jsonl" 2>/dev/null && break; sleep 0.25; done
expect "...as does the notification before the init" 0 "RUNNING testbox/wbg .* turn=working background_tasks=0 " -- "$FW" status testbox wbg
expect "...attach waits for the turn the task's completion starts" 0 "IDLE testbox/wbg .*background task done" -- within wbg "$FW" attach testbox wbg --interval 1
settle wbg
# A feeder that outlived its CLI must not follow the archived record forever after a --replace.
tail -n +1 -f "$ISSUE_WAVE_STATE/workers/wbg/input.jsonl" >/dev/null 2>&1 & stale=$!; echo "$stale" > "$ISSUE_WAVE_STATE/workers/wbg/feeder.pid"
"$FW" launch testbox wbg --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace >/dev/null
sleep 0.5; kill -0 "$stale" 2>/dev/null && { ko "--replace left the old record's feeder running"; kill "$stale"; } || ok "--replace ends a feeder the old record left behind"
wait "$stale" 2>/dev/null; settle wbg
# The verdict of an ended process reads only what follows the echo of the latest message: a
# message echoed and never answered is no DONE, even with an earlier turn's result after the append.
printf 'BG 4\n' > "$TMP/bg4b.md"; printf 'SILENT\n' > "$TMP/silent-msg.md"
"$FW" launch testbox wqs --target-repo example/project --kind claude --brief "$TMP/bg4b.md" --cwd "$proj" >/dev/null
for i in $(seq 1 20); do grep -q '"background_tasks_changed","tasks":\[{' "$ISSUE_WAVE_STATE/workers/wqs/stream.jsonl" 2>/dev/null && break; sleep 0.25; done
FLEET_DELIVERY_WAIT=0 "$FW" unstick testbox wqs --message "$TMP/silent-msg.md" >/dev/null
expect "a message echoed but never answered before the CLI exited is FAILED, not the earlier turn's DONE" 1 "FAILED testbox/wqs exit=0 no terminal event" -- within wqs "$FW" attach testbox wqs --interval 1
}

section "unstick" && {
( ends_at_failure
need_lease
# ludics-lite#259: a live claude worker takes the message by append -- mid-turn it reaches the
# model at the next tool boundary, idle it starts the next turn -- with no kill and no resume.
wsd="$ISSUE_WAVE_STATE/workers/ws"
printf 'SLEEP 600 or until a message\n' > "$TMP/slow.md"
"$FW" launch testbox ws --target-repo example/project --kind claude --brief "$TMP/slow.md" --cwd "$proj" >/dev/null; echoed ws
pid_before=$(cat "$wsd/feeder.pid")
# results= (#1122): the driver's turn counter for a claude worker, its ended turns: 0 mid-first-turn.
expect "status counts a claude worker's ended turns: none mid-turn" 0 "^RUNNING testbox/ws kind=claude .* resumes=0 results=0 stderr=" -- "$FW" status testbox ws
expect "unstick of a live worker mid-turn appends the message and proves delivery from its echo" 0 \
  "APPENDED testbox/ws kind=claude session=[0-9a-f-]\{36\} to=RUNNING .* delivered (echoed by the CLI)" -- env FLEET_DELIVERY_WAIT="$REPLY_WAIT" "$FW" unstick testbox ws --message "$TMP/msg.md"
expect "...the turn in flight answers it: attach waits for that reply" 0 "IDLE testbox/ws success .*did: SLEEP 600 or until a message +msg: Stop and answer now" -- within ws "$FW" attach testbox ws --interval 1
[ "$(cat "$wsd/feeder.pid")" = "$pid_before" ] && ! grep -q '"resumed":true' "$wsd/stream.jsonl" && grep -q '^resumes=0$' "$wsd/meta" &&
  ok "...the same process took it: no restart, no resume" || ko "the append restarted the worker: $(cat "$wsd/meta")"
expect "...one turn ended: results=1" 0 "^IDLE testbox/ws .* resumes=0 results=1 stderr=" -- "$FW" status testbox ws
expect "...and it holds while the worker idles" 0 "^IDLE testbox/ws .* resumes=0 results=1 stderr=" -- "$FW" status testbox ws
[ "$(grep -c '' "$wsd/input.jsonl")" -eq 2 ] && [ "$(sed -n 2p "$wsd/input.jsonl" | jq -j '.message.content')" = "$(cat "$TMP/msg.md")" ] &&
  ok "...and input.jsonl logs the message after the brief" || ko "input.jsonl: $(cat "$wsd/input.jsonl")"
printf 'Now the next step.\n' > "$TMP/msg2.md"
expect "an append to an IDLE worker starts its next turn" 0 "APPENDED testbox/ws .* to=IDLE .* delivered" -- env FLEET_DELIVERY_WAIT="$REPLY_WAIT" "$FW" unstick testbox ws --message "$TMP/msg2.md"
expect "...whose reply attach returns" 0 "IDLE testbox/ws success .*did: Now the next step" -- within ws "$FW" attach testbox ws --interval 1
expect "...and the appended turn moves results once, the process and resumes unchanged" 0 "^IDLE testbox/ws .* resumes=0 results=2 stderr=" -- "$FW" status testbox ws
expect "a live worker refuses extra CLI args on the append path: they need a new process" 1 "UNSTICK REFUSED testbox/ws: extra CLI arguments (--model opus) cannot reach a live process" -- "$FW" unstick testbox ws --message "$TMP/msg.md" -- --model opus
mv "$proj" "$proj.moved"
expect "a live worker whose worktree is gone refuses the append too" 1 "UNSTICK REFUSED testbox/ws: recorded working directory .* is gone" -- "$FW" unstick testbox ws --message "$TMP/msg.md"
mv "$proj.moved" "$proj"
[ "$(grep -c '' "$wsd/input.jsonl")" -eq 3 ] && ok "...neither refusal touched the input channel" || ko "a refused append wrote input: $(cat "$wsd/input.jsonl")"
# meta naming a message input.jsonl never got (a writer killed between the two) strands nothing.
cp "$wsd/meta" "$TMP/ws.meta"; sed -i.bak 's/^awaiting=.*/awaiting=never-sent/' "$wsd/meta" && rm -f "$wsd/meta.bak"
expect "an awaited message missing from the input is not waited on: attach answers IDLE" 0 "IDLE testbox/ws " -- within ws "$FW" attach testbox ws --interval 1
cp "$TMP/ws.meta" "$wsd/meta"
# An appended line the CLI has not read (here: the CLI paused): close would drop it.
cpid=$(pgrep -f -- "session-id $(sed -n 's/^session=//p' "$wsd/meta")" | head -n1)
kill -STOP "$cpid"
printf 'Third message.\n' > "$TMP/msg3.md"
FLEET_DELIVERY_WAIT=0 "$FW" unstick testbox ws --message "$TMP/msg3.md" >/dev/null
expect "close refuses an IDLE worker whose latest message has no reply yet" 1 "CLOSE REFUSED testbox/ws: idle, but the latest message sent has no reply yet" -- "$FW" close testbox ws
kill -CONT "$cpid"
expect "...which it answers once it reads it" 0 "IDLE testbox/ws .*did: Third message" -- within ws "$FW" attach testbox ws --interval 1
cp "$wsd/feeder.pid" "$TMP/feeder.saved"; echo $$ > "$wsd/feeder.pid"
expect "a live session whose input feeder is gone refuses the append and names --kill" 1 "UNSTICK REFUSED testbox/ws: the CLI's session is up but its input channel is not" -- "$FW" unstick testbox ws --message "$TMP/msg.md"
cp "$TMP/feeder.saved" "$wsd/feeder.pid"
jq -cn '{type: "user", uuid: "x-1", message: {role: "user", content: "SLEEP 600 or until a message"}}' >> "$wsd/input.jsonl"; echoed ws
expect "close refuses a worker whose turn is in progress" 1 "CLOSE REFUSED testbox/ws: not idle (turn=working" -- "$FW" close testbox ws
# A record from before the channel, still running its one-shot turn: no input to append to.
sed -i.bak '/^channel=/d' "$wsd/meta" && rm -f "$wsd/meta.bak"
expect "a live one-shot claude worker still refuses without --kill" 1 "still running.*pass --kill" -- "$FW" unstick testbox ws --message "$TMP/msg.md"
echo "channel=stream-json" >> "$wsd/meta"
expect "unstick --kill stops a live worker and resumes the same session" 0 "RESUMED testbox/ws kind=claude session=[0-9a-f-]\{36\} resume=1 .*(kill-and-resume: --kill stopped the live CLI)" -- \
  "$FW" unstick testbox ws --message "$TMP/msg.md" --kill
sid=$(sed -n 's/^session=//p' "$wsd/meta")
grep -q -- "--resume $sid" "$wsd/run.sh" && grep -q -- "tail -n +6 -f " "$wsd/run.sh" && ok "the resume addresses the recorded session and feeds from the message's own line" || ko "resume command wrong: $(cat "$wsd/run.sh")"
expect "the resumed process answers the message and idles" 0 "IDLE testbox/ws .*did: Stop and answer now" -- within ws "$FW" attach testbox ws --interval 1
grep -q '"resumed":true' "$wsd/stream.jsonl" && ok "stream appended, not truncated, across the resume" || ko "stream lost the resume"
[ "$(tail -n +"$(( $(sed -n 's/^proc_offset=//p' "$wsd/meta") + 1 ))" "$wsd/stream.jsonl" | grep -c '"isReplay":true')" -eq 1 ] && ok "the resumed process read no line an earlier one had" || ko "the resume replayed old input"
grep -q '^resumes=1$' "$wsd/meta" && ok "meta counts the resume" || ko "meta resumes not bumped"
# A CLI that outlives its session (an orphan carrying this record's path) still holds close open.
bash -c 'sleep 4; :' claude "$wsd/" >/dev/null 2>&1 & orphan=$!; t0=$(date +%s)
expect "close ends it with the resumed turn's verdict" 0 "DONE testbox/ws exit=0 .*did: Stop and answer now" -- "$FW" close testbox ws
[ $(( $(date +%s) - t0 )) -ge 3 ] && ! kill -0 "$orphan" 2>/dev/null && ok "...and waits out a CLI still running past its session" || ko "close returned while an orphaned CLI still ran"
wait "$orphan" 2>/dev/null
# Delivery is proven by the echo, not assumed: a CLI that has not read the line yet (here inside a
# turn that reads nothing) leaves it queued and unread, and attach waits for its reply.
printf 'BG 20\n' > "$TMP/bg4.md"   # long enough for the two reads below on a slow box
"$FW" launch testbox wq --target-repo example/project --kind claude --brief "$TMP/bg4.md" --cwd "$proj" >/dev/null
streamed wq '"background_tasks_changed","tasks":[{'
expect "a message the CLI has not read is reported queued, not delivered" 0 "APPENDED testbox/wq .* queued: not echoed within 1s" -- env FLEET_DELIVERY_WAIT=1 "$FW" unstick testbox wq --message "$TMP/msg.md"
expect "...status counts it unread" 0 "turn=.* unread=1 " -- "$FW" status testbox wq
expect "...and attach returns the reply to it, not the turn that ended before it was read" 0 "IDLE testbox/wq .*did: Stop and answer now" -- within wq "$FW" attach testbox wq --interval 1
expect "...after which it is read" 0 "unread=0 " -- "$FW" status testbox wq
settle wq
# ludics#1214: an unstick that exits 0 counts its turn on the worker's row (tally.py), routine or an
# intervention by its message's first line; a worker with no row on any board (wq) is a NOTE.
grep -Eq '^BOARD TALLY NOTE: no row of worker "wq" on "testbox"( or "local")? that is not done, on any board; nothing counted$' <<<"$(env FLEET_DELIVERY_WAIT=0 "$FW" unstick testbox wq --message "$TMP/msg2.md" 2>&1)" &&
  ok "an unstick of a worker no board names counts nothing, and says so" || ko "no NOTE for a worker with no row"
settle wq
"$FW" board set --create --new-row tally t-wt worker=wt agent_host=testbox state=launched >/dev/null
"$FW" launch testbox wt --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" >/dev/null
within wt "$FW" attach testbox wt --interval 1 >/dev/null
printf 'REVIEW_POSTED 7 %s\nThe verdict is not blocking.\n' 0123456789abcdef0123456789abcdef01234567 > "$TMP/routine.md"
expect "a protocol answer through unstick counts in the row's routine_answers" 0 '^BOARD TALLY tally: "t-wt" routine_answers=1$' -- \
  "$FW" unstick testbox wt --message "$TMP/routine.md"
within wt "$FW" attach testbox wt --interval 1 >/dev/null
expect "...a nudge in its interventions" 0 '^BOARD TALLY tally: "t-wt" interventions=1$' -- "$FW" unstick testbox wt --message "$TMP/msg2.md"
within wt "$FW" attach testbox wt --interval 1 >/dev/null
expect "...an unstick that refuses counts nothing" 1 "UNSTICK REFUSED testbox/wt: extra CLI arguments" -- "$FW" unstick testbox wt --message "$TMP/msg.md" -- --model opus
expect "...and --kill is an intervention whatever its message" 0 '^BOARD TALLY tally: "t-wt" interventions=2$' -- \
  "$FW" unstick testbox wt --message "$TMP/routine.md" --kill
got=$("$FW" board show tally --json | jq -r '.tasks[0].fields | "\(.interventions) \(.routine_answers)"')
[ "$got" = "2 1" ] && ok "...the row holds both counts apart" || ko "counts: $got"
got=$("$FW" board show tally --json | jq -r '[.log[].text] | join("|")')
[ "$got" = 't-wt interventions=1: "Now the next step."|t-wt interventions=2: unstick --kill ("REVIEW_POSTED 7 0123456789abcdef0123456789abcdef01234567")' ] &&
  ok "...and each intervention its log line" || ko "log: $got"
settle wt
# ludics#1236: a launch --replace that replaced the worker's record counts one relaunch on its row
# (tally.py's THE RELAUNCH DECISION); the first launch above counted none, nor does a --replace that
# found no record to replace.
[ "$("$FW" board show tally --json | jq -r '.tasks[0].fields.relaunches')" = 0 ] &&
  ok "a first launch counts no relaunch" || ko "relaunches: $("$FW" board show tally --json | jq -c '.tasks[0].fields')"
expect "a launch --replace counts one relaunch on the worker's row" 0 '^BOARD TALLY tally: "t-wt" relaunches=1$' -- \
  "$FW" launch testbox wt --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
settle wt
got=$("$FW" board show tally --json | jq -r '.tasks[0].fields | "\(.relaunches) \(.interventions)"')
[ "$got" = "1 2" ] && ok "...apart from its interventions" || ko "counts: $got"
"$FW" board set --new-row tally t-wn worker=wn agent_host=testbox state=launched >/dev/null
out=$("$FW" launch testbox wn --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace 2>&1)
grep -q '^LAUNCHED testbox/wn ' <<<"$out" && ! grep -q 'BOARD TALLY' <<<"$out" &&
  [ "$("$FW" board show tally --json | jq -r '.tasks[1].fields.relaunches')" = 0 ] &&
  ok "...and a --replace that replaced no record is a first launch, counted nowhere" || ko "first --replace: $out"
settle wn
# A tally that did not reach the board, the anchor's name refused for it alone (ludics#1528), is a line on
# stderr and never the exit of the command it follows, with nobody reading that stderr either.
FWG=(env FLEET_BOXES="testbox other" FLEET_ANCHOR=other SHIM_SSH_LOCAL=other SHIM_SSH_UNRESOLVED=other SHIM_SSH_UNRESOLVED_FOR=tally)
expect "a launch --replace whose tally was refused says so, and exits 0" 0 '^BOARD TALLY WARNING testbox/wt: the launch replaced a record, .*(board exit 4)' -- \
  "${FWG[@]}" "$FW" launch testbox wt --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
settle wt
# (The line read first is the base gate's report.)
for unbuffered in "" 1; do
  expect "...with its stderr's reader gone too (PYTHONUNBUFFERED='$unbuffered')" 0 "^LAUNCHED testbox/wt " -- \
    gone_stderr 1 "${FWG[@]}" PYTHONUNBUFFERED="$unbuffered" "$FW" launch testbox wt --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
  settle wt
  expect "...and so does an unstick that reached the worker" 0 "^RESUMED testbox/wt " -- \
    gone_stderr 0 "${FWG[@]}" PYTHONUNBUFFERED="$unbuffered" "$FW" unstick testbox wt --message "$TMP/msg2.md" --kill
  settle wt
done
# A message still queued when the process is killed is fed to the resumed one, before the new one.
"$FW" launch testbox wr --target-repo example/project --kind claude --brief "$TMP/bg4.md" --cwd "$proj" >/dev/null
streamed wr '"background_tasks_changed","tasks":[{'
FLEET_DELIVERY_WAIT=0 "$FW" unstick testbox wr --message "$TMP/msg.md" >/dev/null
expect "a kill-and-resume over a queued message" 0 "RESUMED testbox/wr " -- "$FW" unstick testbox wr --message "$TMP/msg2.md" --kill
grep -q -- "tail -n +2 -f " "$ISSUE_WAVE_STATE/workers/wr/run.sh" && ok "...resumes from the first line the dead process never echoed" || ko "resume skipped the queued message: $(cat "$ISSUE_WAVE_STATE/workers/wr/run.sh")"
expect "...and the resumed process answers both, the new one last" 0 "IDLE testbox/wr .*did: Now the next step" -- within wr "$FW" attach testbox wr --interval 1
grep -q '"text":"did: Stop and answer now' "$ISSUE_WAVE_STATE/workers/wr/stream.jsonl" && ok "...the queued message had its own turn" || ko "queued message lost across the resume"
settle wr
# A partial last line (an append that failed) is never appended onto, and a resume drops it.
"$FW" launch testbox wp --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" >/dev/null
within wp "$FW" attach testbox wp --interval 1 >/dev/null
printf '{"type":"user","uuid":"par' >> "$ISSUE_WAVE_STATE/workers/wp/input.jsonl"
expect "an append onto a partial input line is refused and names --kill" 1 "UNSTICK REFUSED testbox/wp: .*input.jsonl ends in a partial line" -- "$FW" unstick testbox wp --message "$TMP/msg.md"
expect "...unstick --kill resumes" 0 "RESUMED testbox/wp " -- "$FW" unstick testbox wp --message "$TMP/msg.md" --kill
[ "$(grep -c '' "$ISSUE_WAVE_STATE/workers/wp/input.jsonl")" -eq 2 ] && ! grep -q '"par$' "$ISSUE_WAVE_STATE/workers/wp/input.jsonl" && ok "...with the partial line dropped and the message on its own line" || ko "input after the repair: $(cat "$ISSUE_WAVE_STATE/workers/wp/input.jsonl")"
expect "...and the message is answered" 0 "IDLE testbox/wp .*did: Stop and answer now" -- within wp "$FW" attach testbox wp --interval 1
settle wp
# A feeder whose pid cannot be recorded could never be closed: the worker stops before its CLI.
# FLEET_FEEDER_WAIT=1: a second of polling for the pid, not the default ten.
mkdir "$ISSUE_WAVE_STATE/workers/wr/feeder.pid"
FLEET_FEEDER_WAIT=1 "$FW" unstick testbox wr --message "$TMP/msg.md" >/dev/null
grep -q -- '-lt 5 ]' "$ISSUE_WAVE_STATE/workers/wr/run.sh" && ok "...FLEET_FEEDER_WAIT=1 bounds run.sh's feeder wait at five polls" || ko "run.sh ignored FLEET_FEEDER_WAIT: $(cat "$ISSUE_WAVE_STATE/workers/wr/run.sh")"
expect "an unwritable feeder pid file stops the worker before the CLI starts" 1 "FAILED testbox/wr exit=95" -- within wr "$FW" attach testbox wr --interval 1
rmdir "$ISSUE_WAVE_STATE/workers/wr/feeder.pid"

# ludics-lite#424: --interrupt stops the turn in flight, tool call included, through the same
# channel; a message given with it goes in only after the CLI's receipt, as the next turn.
wid="$ISSUE_WAVE_STATE/workers/wi"
# Its tool command detaches a bg-run.sh run and publishes its directory (ludics#1789).
printf 'SLEEP 60 then report\nDETACH\n' > "$TMP/detach60.md"
printf '%q spawn %q -- sleep 600 > %q && mv %q %q\n' "$HERE/bg-run.sh" "$TMP/wi-runs" "$TMP/wi-run.new" "$TMP/wi-run.new" "$TMP/wi-run" > "$TMP/bin/claude-tool.sh"
"$FW" launch testbox wi --target-repo example/project --kind claude --brief "$TMP/detach60.md" --cwd "$proj" >/dev/null; echoed wi
for _ in $(seq 100); do [ -s "$TMP/wi-run" ] && break; sleep 0.2; done
wi_run=$(cat "$TMP/wi-run") || ko "the claude turn detached no run (setup)"
pid_before=$(cat "$wid/feeder.pid"); t0=$(date +%s)
expect "unstick --interrupt --message stops a turn mid-tool, proven by the CLI's receipt" 0 \
  "^INTERRUPTED testbox/wi kind=claude session=[0-9a-f-]\{36\} from=RUNNING request=[0-9a-f-]\{36\} receipt: still_queued=0$" -- env FLEET_DELIVERY_WAIT="$REPLY_WAIT" "$FW" unstick testbox wi --interrupt --message "$TMP/msg.md"
# ludics#1789: the process and its context go on, and so does a run its turn detached (the real CLI,
# 2.1.347, ends the tool call's own tree and no more).
wi_said=$out
expect "...a detached bg-run.sh run goes on" 3 "^RUNNING " -- "$HERE/bg-run.sh" wait "$wi_run" --within 0
"$HERE/bg-run.sh" stop "$wi_run" >/dev/null; out=$wi_said
rid=$(sed -n 's/^INTERRUPTED .* request=\([0-9a-f-]*\) .*/\1/p' <<<"$out")
grep -q "^APPENDED testbox/wi .* delivered (echoed by the CLI)$" <<<"$out" && ok "...then appends the message, which the CLI echoes" || ko "no delivered append after the interrupt: $out"
expect "...the message is its own turn, answered at once" 0 "IDLE testbox/wi success .*did: Stop and answer now" -- within wi "$FW" attach testbox wi --interval 1
[ $(( $(date +%s) - t0 )) -lt 30 ] && ! grep -q '+msg: Stop' "$wid/stream.jsonl" && ok "...not after the 60 s call, and not folded into the aborted turn" || ko "the interrupt did not stop the turn: $(tail -n 5 "$wid/stream.jsonl")"
[ "$(cat "$wid/feeder.pid")" = "$pid_before" ] && ! grep -q '"resumed":true' "$wid/stream.jsonl" && grep -q '^resumes=0$' "$wid/meta" &&
  ok "...the same process: no restart, no resume" || ko "the interrupt restarted the worker: $(cat "$wid/meta")"
[ "$(jq -c 'select(.type == "result") | [.is_error, .terminal_reason]' "$wid/stream.jsonl" | tr '\n' ' ')" = '[true,"aborted_tools"] [false,null] ' ] &&
  ok "...the aborted turn ends in its own error result, before the message's" || ko "results: $(jq -c 'select(.type == "result")' "$wid/stream.jsonl")"
[ "$(sed -n 2p "$wid/input.jsonl" | jq -c .)" = "{\"type\":\"control_request\",\"request_id\":\"$rid\",\"request\":{\"subtype\":\"interrupt\"}}" ] &&
  [ "$(sed -n 3p "$wid/input.jsonl" | jq -j '.message.content')" = "$(cat "$TMP/msg.md")" ] &&
  ok "...and input.jsonl logs the request, then the message" || ko "input.jsonl: $(cat "$wid/input.jsonl")"
expect "status counts no unread message: a control line is not a message" 0 "turn=ended background_tasks=0 unread=0" -- "$FW" status testbox wi
expect "a bare --interrupt to an IDLE worker: a receipt, nothing to stop" 0 "^INTERRUPTED testbox/wi .* from=IDLE .* still_queued=0$" -- env FLEET_DELIVERY_WAIT="$REPLY_WAIT" "$FW" unstick testbox wi --interrupt
expect "...which leaves its last reply standing" 0 "IDLE testbox/wi success .*did: Stop and answer now" -- within wi "$FW" attach testbox wi --interval 1
jq -cn '{type: "user", uuid: "x-2", message: {role: "user", content: "SLEEP 60"}}' >> "$wid/input.jsonl"; echoed wi
expect "a bare --interrupt mid-turn stops it" 0 "^INTERRUPTED testbox/wi .* from=RUNNING " -- env FLEET_DELIVERY_WAIT="$REPLY_WAIT" "$FW" unstick testbox wi --interrupt
expect "...and attach names the aborted turn's terminal_reason, which a crash does not" 1 "FAILED testbox/wi idle error_during_execution is_error=true turns=[0-9]* terminal_reason=aborted_tools " -- within wi "$FW" attach testbox wi --interval 1
expect "...and attach reads the aborted turn as FAILED idle, awaiting input" 1 "FAILED testbox/wi idle error_during_execution is_error=true .*awaiting input" -- within wi "$FW" attach testbox wi --interval 1
jq -cn '{type: "user", uuid: "x-3", message: {role: "user", content: "SLEEP 60 NOINT"}}' >> "$wid/input.jsonl"; echoed wi
n_in=$(grep -c '' "$wid/input.jsonl")
expect "a CLI that answers the interrupt with an error: FAILED, and the message is not sent" 1 \
  "^INTERRUPT FAILED testbox/wi request=[0-9a-f-]\{36\}: the CLI answered it with an error: shim: not now; the message was NOT sent (it stays at .*/messages/" -- env FLEET_DELIVERY_WAIT="$REPLY_WAIT" "$FW" unstick testbox wi --interrupt --message "$TMP/msg2.md"
[ "$(grep -c '' "$wid/input.jsonl")" -eq $((n_in + 1)) ] && ok "...only the request went in" || ko "input after a failed interrupt: $(cat "$wid/input.jsonl")"
expect "--interrupt and --kill are refused together" 2 "unstick: --interrupt stops the turn and keeps the process" -- "$FW" unstick testbox wi --interrupt --kill
expect "--interrupt takes no CLI arguments" 2 "unstick: --interrupt reaches a live process, which takes no CLI arguments" -- "$FW" unstick testbox wi --interrupt -- --model opus
expect "a non-holder cannot interrupt" 1 "UNSTICK REFUSED testbox/wi: you hold no coordinator lease" -- env FLEET_COORDINATOR=other-session "$FW" unstick testbox wi --interrupt
"$FW" unstick testbox wi --message "$TMP/msg.md" --kill >/dev/null; settle wi
expect "an ended worker refuses --interrupt: it never falls back to a resume" 1 "UNSTICK REFUSED testbox/wi: --interrupt reaches only a live claude worker .* EXITED(0) .* nothing was sent" -- "$FW" unstick testbox wi --interrupt --message "$TMP/msg.md"
grep -q '^resumes=1$' "$wid/meta" && [ -f "$wid/exit" ] && ok "...and did not resume it" || ko "a refused interrupt resumed: $(cat "$wid/meta")"
# A CLI that never reads the request (here: inside a turn that reads nothing) sends no receipt:
# the message stays out, and a kill-and-resume behind a queued message does not feed the new
# process that request, which would abort the turn it resumes into.
printf 'BG 30\n' > "$TMP/bg30.md"   # reads nothing for 30 s; the --kill below ends it sooner
"$FW" launch testbox wu --target-repo example/project --kind claude --brief "$TMP/bg30.md" --cwd "$proj" >/dev/null
wud="$ISSUE_WAVE_STATE/workers/wu"
streamed wu '"background_tasks_changed","tasks":[{'
FLEET_DELIVERY_WAIT=0 "$FW" unstick testbox wu --message "$TMP/msg.md" >/dev/null
expect "an interrupt the CLI never answers is UNCONFIRMED, and the message is not sent" 1 \
  "^INTERRUPT UNCONFIRMED testbox/wu request=[0-9a-f-]\{36\}: on the input channel, but the CLI sent no receipt within 1s .*the message was NOT sent .*unstick --kill" -- \
  env FLEET_DELIVERY_WAIT=1 "$FW" unstick testbox wu --interrupt --message "$TMP/msg2.md"
[ "$(grep -c '' "$wud/input.jsonl")" -eq 3 ] && grep -q '^{"type":"control_request"' <<<"$(sed -n 3p "$wud/input.jsonl")" && ok "...the request is the input's last line" || ko "input: $(cat "$wud/input.jsonl")"
expect "a kill-and-resume behind a queued message and an unanswered interrupt" 0 "RESUMED testbox/wu " -- "$FW" unstick testbox wu --message "$TMP/msg2.md" --kill
grep -q -- "tail -n +2 -f " "$wud/run.sh" && [ "$(grep -c '' "$wud/input.jsonl")" -eq 3 ] && ! grep -q control_request "$wud/input.jsonl" &&
  ok "...feeds the queued message and drops the stale request" || ko "resume input: $(cat "$wud/run.sh") -- $(cat "$wud/input.jsonl")"
expect "...and the resumed process answers both, the new one last" 0 "IDLE testbox/wu success .*did: Now the next step" -- within wu "$FW" attach testbox wu --interval 1
grep -q '"text":"did: Stop and answer now' <<<"$(tail -n +"$(( $(sed -n 's/^proc_offset=//p' "$wud/meta") + 1 ))" "$wud/stream.jsonl")" && ok "...the queued message had its own turn" || ko "queued message lost across the resume"
settle wu

printf 'SLEEP 60\n' > "$TMP/slow.md"
"$FW" launch testbox a.b --target-repo example/project --kind claude --brief "$TMP/slow.md" --cwd "$proj" >/dev/null; echoed a.b
expect "a dotted name is killed by a literal match, not a regex" 0 "RESUMED testbox/a.b" -- "$FW" unstick testbox a.b --message "$TMP/msg.md" --kill
# tmux turns a `.` in a session name into `_`: the session must still be found by the worker's name.
expect "...and its session is found by its own name, not read as an orphan" 0 "^\(RUNNING\|IDLE\) testbox/a.b " -- "$FW" status testbox a.b
settle a.b
mkdir -p "$TMP/nouuid"; printf '#!/bin/sh\nexit 1\n' > "$TMP/nouuid/uuidgen"; chmod +x "$TMP/nouuid/uuidgen"
expect "no uuidgen: a fallback still yields a session id" 0 "LAUNCHED testbox/nu kind=claude session=[0-9a-f-]\{36\}" -- \
  env PATH="$TMP/nouuid:$PATH" "$FW" launch testbox nu --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
settle nu

"$FW" launch testbox wo --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" >/dev/null; settle wo
orphan_cli wo 30 & orphan=$!; disown; sleep 0.5
expect "an orphaned CLI (tmux gone) refuses a plain unstick" 1 "tmux is gone but a CLI still runs" -- "$FW" unstick testbox wo --message "$TMP/msg.md"
kill -0 "$orphan" 2>/dev/null && ok "the orphan was not killed by the refused unstick" || ko "plain unstick killed the orphan"
expect "unstick --kill terminates the orphan and resumes" 0 "RESUMED testbox/wo" -- "$FW" unstick testbox wo --message "$TMP/msg.md" --kill
kill -0 "$orphan" 2>/dev/null && ko "orphan survived --kill" || ok "--kill terminated the orphan"
settle wo
mv "$ISSUE_WAVE_STATE/workers/wo/run.sh" "$TMP/run.saved"; mkdir "$ISSUE_WAVE_STATE/workers/wo/run.sh"
expect "unstick refuses when the resume script cannot be written" 1 "UNSTICK REFUSED testbox/wo: cannot write .*run.sh" -- "$FW" unstick testbox wo --message "$TMP/msg.md"
[ -f "$ISSUE_WAVE_STATE/workers/wo/exit" ] && ok "a refused unstick keeps the previous exit record" || ko "refused unstick destroyed the exit record"
rmdir "$ISSUE_WAVE_STATE/workers/wo/run.sh"; mv "$TMP/run.saved" "$ISSUE_WAVE_STATE/workers/wo/run.sh"
bash -c 'sleep 3; :' tail -f "$ISSUE_WAVE_STATE/workers/wo/stream.jsonl" >/dev/null 2>&1 & disown; sleep 0.5
expect "a diagnostic process on the record does not block a plain unstick" 0 "RESUMED testbox/wo" -- "$FW" unstick testbox wo --message "$TMP/msg.md"
settle wo
cp "$ISSUE_WAVE_STATE/workers/wo/meta" "$TMP/meta.before"; cp "$ISSUE_WAVE_STATE/workers/wo/input.jsonl" "$TMP/input.before"
expect "a tmux failure during unstick restores exit and meta" 1 "tmux failed (previous exit record and meta kept)" -- env SHIM_TMUX_FAIL_NEW=1 "$FW" unstick testbox wo --message "$TMP/msg.md"
cmp -s "$ISSUE_WAVE_STATE/workers/wo/meta" "$TMP/meta.before" && [ -f "$ISSUE_WAVE_STATE/workers/wo/exit" ] && ok "meta and exit are as before the failed resume" || ko "meta or exit changed by a failed resume"
cmp -s "$ISSUE_WAVE_STATE/workers/wo/input.jsonl" "$TMP/input.before" && ok "...and the input channel takes the undelivered message back" || ko "input.jsonl changed by a failed resume: $(cat "$ISSUE_WAVE_STATE/workers/wo/input.jsonl")"
# A resume creates a tmux session with no preflight in front of it, so it runs the stale-server
# check itself (ludics-lite#327), before it touches the record.
printf 'PATH=%s\nROCM_PATH=/usr\n' "$PATH" > "$TMP/genv-stale"
expect "a resume refuses against a stale tmux server" 1 "UNSTICK REFUSED testbox/wo: stale tmux server environment (ROCM_PATH is /usr in the server but unset in a fresh shell)" -- \
  env -u ROCM_PATH -u HIP_PATH -u OPAM_SWITCH_PREFIX SHIM_TMUX_GENV="$TMP/genv-stale" "$FW" unstick testbox wo --message "$TMP/msg.md"
cmp -s "$ISSUE_WAVE_STATE/workers/wo/meta" "$TMP/meta.before" && [ -f "$ISSUE_WAVE_STATE/workers/wo/exit" ] && ok "a resume refused over a stale server leaves meta and exit as they were" || ko "meta or exit changed by a stale-server refusal"
expect "...and the worker still reads as its previous successful turn" 0 "DONE testbox/wo exit=0" -- within wo "$FW" attach testbox wo --interval 1
# ...and its GitHub probe of the server (ludics-lite#374): a server handing out a dead credential.
"${fresh[@]}" "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" new-session -d -s holder374 'sleep 300'
"$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" set-environment -g SHIM_GH 401
expect "a resume refuses against a tmux server whose GitHub credential is dead" 1 "UNSTICK REFUSED testbox/wo: the running tmux server on testbox gives a new session a GitHub credential that does not work (gh api user: gh: Bad credentials (HTTP 401))" -- \
  "$FW" unstick testbox wo --message "$TMP/msg.md"
"$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" set-environment -gu SHIM_GH
"$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" kill-session -t =holder374
cmp -s "$ISSUE_WAVE_STATE/workers/wo/meta" "$TMP/meta.before" && [ -f "$ISSUE_WAVE_STATE/workers/wo/exit" ] && ok "...leaving meta and exit as they were" || ko "meta or exit changed by a GitHub refusal"
expect "...and with no server running, against the credential of the shell that would start one" 1 "UNSTICK REFUSED testbox/wo: GitHub credential refused in a non-interactive session on testbox (gh api user: gh: Bad credentials (HTTP 401))" -- \
  env SHIM_GH=401 FLEET_TMUX_SOCKET="fwtest-none-$$" "$FW" unstick testbox wo --message "$TMP/msg.md"
cmp -s "$ISSUE_WAVE_STATE/workers/wo/meta" "$TMP/meta.before" && [ -f "$ISSUE_WAVE_STATE/workers/wo/exit" ] && ok "...leaving meta and exit as they were too" || ko "meta or exit changed by a no-server GitHub refusal"
echo 99 > "$ISSUE_WAVE_STATE/workers/wo/exit.prev"; echo "kind=stale" > "$ISSUE_WAVE_STATE/workers/wo/meta.prev"; cp "$ISSUE_WAVE_STATE/workers/wo/meta" "$TMP/wo.meta"
mv "$proj" "$proj.moved"
expect "unstick refuses when the recorded worktree is gone, before touching the record" 1 "recorded working directory .* is gone" -- "$FW" unstick testbox wo --message "$TMP/msg.md"
[ -f "$ISSUE_WAVE_STATE/workers/wo/exit" ] && [ "$(cat "$ISSUE_WAVE_STATE/workers/wo/exit")" = 0 ] && cmp -s "$ISSUE_WAVE_STATE/workers/wo/meta" "$TMP/wo.meta" && ok "the exit record survived and stale .prev files were not restored over it" || ko "exit/meta changed by the refused unstick: $(cat "$ISSUE_WAVE_STATE/workers/wo/exit")"
rm -f "$ISSUE_WAVE_STATE/workers/wo/exit.prev" "$ISSUE_WAVE_STATE/workers/wo/meta.prev"
mv "$proj.moved" "$proj"
expect "a non-holder cannot unstick" 1 "UNSTICK REFUSED testbox/wo: you hold no coordinator lease" -- env FLEET_COORDINATOR=other-session "$FW" unstick testbox wo --message "$TMP/msg.md"
expect "...and as a step of execution assign it exits the lost lease status (ludics#1234)" 6 "UNSTICK REFUSED testbox/wo: you hold no coordinator lease" -- \
  env LUDICS_EXECUTION_ASSIGN_STEP=1 FLEET_COORDINATOR=other-session "$FW" unstick testbox wo --message "$TMP/msg.md"
# ludics#1459: unstick and close go only to the lease holding the repository the worker's record
# names (launch's --target-repo), read before anything is staged or sent. The lease's adopter holds
# it; a record from before the field names none, and any lease may intervene in it as before.
wom="$ISSUE_WAVE_STATE/workers/wo/meta"
W2=(env FLEET_COORDINATOR=wave-two "$FW")
grep -qx 'target_repo=example/project' "$wom" && ok "launch records the worker's repository" || ko "no target_repo in the record: $(cat "$wom")"
"${W2[@]}" claim --repos example/other >/dev/null || ko "wave-two could not claim example/other (setup)"
cp "$wom" "$TMP/wo-fence.meta"; ls -A "$ISSUE_WAVE_STATE/incoming" > "$TMP/wo-fence.incoming" 2>/dev/null
expect "a coordinator holding another lease is refused unstick of a worker in a repository it does not hold" 1 \
  "UNSTICK REFUSED testbox/wo: example/project is in the lease of .*/test-coordinator" -- "${W2[@]}" unstick testbox wo --message "$TMP/msg.md"
expect "...and close of it" 1 "CLOSE REFUSED testbox/wo: example/project is in the lease of .*/test-coordinator" -- "${W2[@]}" close testbox wo
cmp -s "$wom" "$TMP/wo-fence.meta" && [ "$(ls -A "$ISSUE_WAVE_STATE/incoming" 2>/dev/null)" = "$(cat "$TMP/wo-fence.incoming")" ] && [ -f "$ISSUE_WAVE_STATE/workers/wo/exit" ] &&
  ok "...with nothing staged or sent: the record and the staging dir as they were" || ko "a refused intervention touched the worker: $(cat "$wom")"
# The record is read under the worker's lock, which a launch --replace holds while the old meta is
# moved aside and the new one not yet written: refused while it is held, before anything is staged.
mkdir -p "$ISSUE_WAVE_STATE/locks/wo"
expect "a record whose lock another launch holds is not read" 1 \
  "UNSTICK REFUSED testbox/wo: the worker's record was not read for its repository -- another launch or unstick of this name is in progress" -- \
  "$FW" unstick testbox wo --message "$TMP/msg.md"
[ "$(ls -A "$ISSUE_WAVE_STATE/incoming" 2>/dev/null)" = "$(cat "$TMP/wo-fence.incoming")" ] && ok "...and nothing is staged" || ko "a refused read staged: $(ls -A "$ISSUE_WAVE_STATE/incoming")"
rmdir "$ISSUE_WAVE_STATE/locks/wo"
if [ "$(id -u)" != 0 ]; then
  chmod 000 "$wom"
  expect "a record that cannot be read refuses, never reads as naming no repository" 1 "CLOSE REFUSED testbox/wo: the worker's record was not read for its repository -- cannot read .*/workers/wo/meta" -- "${W2[@]}" close testbox wo
  chmod 644 "$wom"
fi
sed -i.bak '/^target_repo=/d' "$wom" && rm -f "$wom.bak"
expect "a record from before the field is closed by any lease" 0 "DONE testbox/wo exit=0" -- "${W2[@]}" close testbox wo
expect "...and unstuck by it" 0 "RESUMED testbox/wo" -- "${W2[@]}" unstick testbox wo --message "$TMP/msg.md"
settle wo
echo "target_repo=example/project" >> "$wom"
"${W2[@]}" release >/dev/null
"${W2[@]}" claim --take --repos example/project >/dev/null || ko "wave-two could not adopt the lease (setup)"
expect "the lease's adopter unsticks the worker" 0 "RESUMED testbox/wo" -- "${W2[@]}" unstick testbox wo --message "$TMP/msg.md"
within wo "${W2[@]}" attach testbox wo --interval 1 >/dev/null
expect "...and closes it" 0 "DONE testbox/wo exit=0" -- "${W2[@]}" close testbox wo
"$FW" claim --take --repos example/project >/dev/null || ko "could not take the lease back from wave-two (setup)"
section_done
); section_tally $?
}

# Split from `unstick` (ludics#1439): together they took 540 s on GitHub's macOS runner against the
# 600 s section watchdog. This half is the name locks launch and unstick share, worktree ownership,
# the exiting-tmux-server retries and unstick's expected-basis guard.
section "unstick (locks, ownership and retries)" && {
need_lease
need_worker w1   # its own worktree, for the sibling-session case below
printf 'SLEEP 5\n' > "$TMP/slow5.md"
"$FW" launch testbox dup --target-repo example/project --kind claude --brief "$TMP/slow5.md" --cwd "$proj" >"$TMP/dup-a.out" 2>&1 & da=$!
"$FW" launch testbox dup --target-repo example/project --kind claude --brief "$TMP/slow5.md" --cwd "$proj" >"$TMP/dup-b.out" 2>&1 & db=$!
wait "$da" "$db"
launched=$(cat "$TMP/dup-a.out" "$TMP/dup-b.out" | grep -c '^LAUNCHED testbox/dup')
[ "$launched" -eq 1 ] && ok "two overlapping launches of one name: exactly one LAUNCHED" || ko "overlapping launches: $launched LAUNCHED -- $(cat "$TMP/dup-a.out" "$TMP/dup-b.out")"
# Three guards can refuse the loser, depending on where the winner is when the loser arrives: the
# name lock, the liveness guard, or -- once the winner has published its record and its CLI is up --
# the worktree ownership check. Each is a refusal; which one fires is timing.
grep -q 'another launch or unstick of this name is in progress\|already running\|already owned by live worker' "$TMP/dup-a.out" "$TMP/dup-b.out" && ok "the other was refused by the lock, the liveness guard or ownership" || ko "no refusal for the overlapping launch -- $(cat "$TMP/dup-a.out" "$TMP/dup-b.out")"
[ -d "$ISSUE_WAVE_STATE/locks/dup" ] && ko "launch lock left behind" || ok "launch lock released"
settle dup   # dup shares $proj; a live owner would refuse q
mkdir -p "$ISSUE_WAVE_STATE/locks/q"; echo 999999 > "$ISSUE_WAVE_STATE/locks/q/pid"
expect "a lock left by a dead holder is reclaimed" 0 "LAUNCHED testbox/q" -- "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
settle q
mkdir -p "$ISSUE_WAVE_STATE/locks/q"
expect "a fresh ownerless lock (registration in progress) still refuses" 1 "another launch or unstick of this name is in progress" -- "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
touch -t 202001010000 "$ISSUE_WAVE_STATE/locks/q"
expect "an old ownerless lock (shell died before the pid write) is reclaimed" 0 "LAUNCHED testbox/q" -- "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
settle q
mkdir -p "$ISSUE_WAVE_STATE/locks/q"; echo $$ > "$ISSUE_WAVE_STATE/locks/q/pid"; echo "bogus start" > "$ISSUE_WAVE_STATE/locks/q/start"
expect "a lock whose pid is live but whose start time differs (pid reuse) is reclaimed" 0 "LAUNCHED testbox/q" -- "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
settle q
# The holder's start token as take_lock records it (#953): on Linux its /proc start tick, else lstart.
start_token() { if [ "$(uname -s)" = Linux ]; then local s; s=$(cat "/proc/$1/stat"); set -- ${s##*") "}; printf '%s\n' "${20}"; else ps -o lstart= -p "$1" | tr -s ' '; fi; } # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
mkdir -p "$ISSUE_WAVE_STATE/locks/q"; echo $$ > "$ISSUE_WAVE_STATE/locks/q/pid"; start_token $$ > "$ISSUE_WAVE_STATE/locks/q/start"
expect "a lock held by a live process still refuses" 1 "another launch or unstick of this name is in progress" -- "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
if [ "$(uname -s)" = Linux ]; then
  # The boundary elsewhere: lstart is the token there, and a clock step still moves it.
  expect "...and still refuses once a clock step has moved the holder's lstart (Linux: the token is the kernel's tick)" 1 "another launch or unstick of this name is in progress" -- \
    env PATH="$TMP/bin-skew:$PATH" "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
fi
expect "...and when a mkdir answers a racer that it made the held lock's directory (uutils, #921)" 1 "another launch or unstick of this name is in progress" -- \
  env PATH="$TMP/bin-racy:$PATH" "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
ps -o lstart= -p $$ | tr -s ' ' > "$ISSUE_WAVE_STATE/locks/q/start" # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
expect "a lock recorded with an lstart (a far side from before #953) is read as one, and still refuses" 1 "another launch or unstick of this name is in progress" -- "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
rm -rf "$ISSUE_WAVE_STATE/locks/q"
"$FW" launch testbox q.mutating --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" >/dev/null; settle q.mutating
expect "a worker named like a lock suffix does not block its sibling" 0 "LAUNCHED testbox/q" -- "$FW" launch testbox q --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
settle q
settle dup
"$FW" unstick testbox dup --message "$TMP/msg.md" >"$TMP/un-a.out" 2>&1 & ua=$!
"$FW" unstick testbox dup --message "$TMP/msg.md" >"$TMP/un-b.out" 2>&1 & ub=$!
wait "$ua" "$ub"
resumed=$(cat "$TMP/un-a.out" "$TMP/un-b.out" | grep -c '^RESUMED testbox/dup')
# The other one either met the name lock, or came after the resume and appended to its process.
other=$(cat "$TMP/un-a.out" "$TMP/un-b.out" | grep -c '^APPENDED testbox/dup\|another launch or unstick of this name is in progress')
[ "$resumed" -eq 1 ] && [ "$other" -eq 1 ] && ok "two overlapping unsticks of one ended worker: exactly one RESUMED, the other locked out or appended" || ko "overlapping unsticks: $resumed RESUMED -- $(cat "$TMP/un-a.out" "$TMP/un-b.out")"
settle dup
bash -c 'sleep 3; :' tail -f "$ISSUE_WAVE_STATE/workers/dup/stream.jsonl" >/dev/null 2>&1 & disown; sleep 0.5
expect "a diagnostic process on a record file is not the worker" 0 "EXITED(0) testbox/dup" -- "$FW" status testbox dup
rm -rf "$ISSUE_WAVE_STATE/incoming"; : > "$ISSUE_WAVE_STATE/incoming"
expect "a brief that cannot be staged is a refusal, not an unreachable box" 1 "LAUNCH REFUSED testbox/blocked: cannot stage the brief" -- "$FW" launch testbox blocked --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
rm -f "$ISSUE_WAVE_STATE/incoming"
: > "$ISSUE_WAVE_STATE/workers/blocked"
expect "a record directory that cannot be created is a refusal naming it" 1 "LAUNCH REFUSED testbox/blocked: cannot create the worker record" -- "$FW" launch testbox blocked --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
rm -f "$ISSUE_WAVE_STATE/workers/blocked"

printf 'SLEEP 20\n' > "$TMP/slow20.md"
"$FW" launch testbox own-a --target-repo example/project --kind claude --brief "$TMP/slow20.md" --cwd "$proj" >/dev/null; sleep 1
expect "a second worker on a worktree a live worker owns is refused" 1 "already owned by live worker own-a" -- "$FW" launch testbox own-b --target-repo example/project --kind claude --brief "$brief" --cwd "$proj/"
"$FW" unstick testbox own-a --message "$TMP/msg.md" --kill >/dev/null; settle own-a
expect "...and allowed once that worker has finished" 0 "LAUNCHED testbox/own-b" -- "$FW" launch testbox own-b --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
settle own-b
"$FW" launch testbox race-x --target-repo example/project --kind claude --brief "$TMP/slow5.md" --cwd "$proj" >"$TMP/rx.out" 2>&1 & rx=$!
"$FW" launch testbox race-y --target-repo example/project --kind claude --brief "$TMP/slow5.md" --cwd "$proj" >"$TMP/ry.out" 2>&1 & ry=$!
wait "$rx" "$ry"
n=$(cat "$TMP/rx.out" "$TMP/ry.out" | grep -c '^LAUNCHED ')
[ "$n" -eq 1 ] && ok "two concurrent launches under different names on one worktree: exactly one LAUNCHED" || ko "worktree race: $n LAUNCHED -- $(cat "$TMP/rx.out" "$TMP/ry.out")"
grep -q 'already owned by live worker' "$TMP/rx.out" "$TMP/ry.out" && ok "the other was refused by ownership" || ko "no ownership refusal: $(cat "$TMP/rx.out" "$TMP/ry.out")"
[ -d "$ISSUE_WAVE_STATE/launch.lock" ] && ko "box-wide launch lock left behind" || ok "box-wide launch lock released"
for w in race-x race-y; do "$FW" unstick testbox $w --message "$TMP/msg.md" --kill >/dev/null 2>&1; settle $w; done
"$FW" launch testbox hold --target-repo example/project --kind claude --brief "$TMP/slow20.md" --cwd "$proj" >/dev/null; sleep 1
expect "unstick refuses to resume into a worktree another live worker now owns" 1 "UNSTICK REFUSED testbox/own-b: worktree .* is now owned by live worker hold" -- "$FW" unstick testbox own-b --message "$TMP/msg.md"
"$FW" unstick testbox hold --message "$TMP/msg.md" --kill >/dev/null; settle hold
"$FW" launch testbox p-1 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" >/dev/null; settle p-1
"$FW" launch testbox p-12 --target-repo example/project --kind claude --brief "$TMP/slow20.md" --cwd "$proj-worktrees/w1" >/dev/null; sleep 1   # its own worktree: ownership is not what this case tests
expect "a finished worker is not read as running through a prefix-matching sibling session" 0 "EXITED(0) testbox/p-1 " -- "$FW" status testbox p-1
expect "unstick --kill of the finished worker leaves the sibling session alone" 0 "RESUMED testbox/p-1" -- "$FW" unstick testbox p-1 --message "$TMP/msg.md" --kill
expect "...the sibling is still running" 0 "RUNNING testbox/p-12" -- "$FW" status testbox p-12
settle p-1
"$FW" unstick testbox p-12 --message "$TMP/msg.md" --kill >/dev/null; settle p-12
# A worker's session that meets an exiting tmux server (ludics-lite#658) is tried again only once
# nothing can have started (#716): "server exited unexpectedly" can follow a session the server did
# create, and a blind second try could start a second worker. Each try's command passes a start
# fence first, and the launcher claims a failed try's fence before the next.
sessions_named() { "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" list-sessions -F '#{session_name}' 2>/dev/null | grep -cx -- "$1"; }
echo 2 > "$TMP/exiting"; : > "$TMP/exiting-cmds"
expect "a launch whose worker session reaches an exiting tmux server, which created nothing, is tried again and launches" 0 "LAUNCHED testbox/te " -- \
  env SHIM_TMUX_EXITING="$TMP/exiting" SHIM_TMUX_EXITING_S='iw-*' SHIM_TMUX_EXITING_CMD="$TMP/exiting-cmds" "$FW" launch testbox te --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
[ "$(cat "$TMP/exiting")" = 0 ] && ok "...past both refusals" || ko "worker-session tries against an exiting server: $((2 - $(cat "$TMP/exiting"))), want 2 refused"
settle te
# The refused tries' commands, run late (a server that had forked them after all): each finds its
# fence claimed and exits before run.sh.
lines=$(grep -c '' "$ISSUE_WAVE_STATE/workers/te/stream.jsonl")
late=0; while IFS= read -r c; do sh -c "$c" </dev/null >/dev/null 2>&1 && late=$((late + 1)); done < "$TMP/exiting-cmds"
[ "$late" = 0 ] && [ "$(grep -c '' "$TMP/exiting-cmds")" = 2 ] && [ "$(grep -c '' "$ISSUE_WAVE_STATE/workers/te/stream.jsonl")" = "$lines" ] &&
  ok "...and a refused try's command run late starts nothing" || ko "late commands that ran: $late of $(grep -c '' "$TMP/exiting-cmds"), stream $lines -> $(grep -c '' "$ISSUE_WAVE_STATE/workers/te/stream.jsonl") lines"
echo 1 > "$TMP/exiting"; : > "$TMP/exiting-cmds"
expect "a launch whose exiting server had created the worker's session takes it, and starts no second one" 0 "LAUNCHED testbox/tc " -- \
  env SHIM_TMUX_EXITING="$TMP/exiting" SHIM_TMUX_EXITING_S='iw-tc' SHIM_TMUX_EXITING_HOW=created SHIM_TMUX_EXITING_CMD="$TMP/exiting-cmds" "$FW" launch testbox tc --target-repo example/project --kind claude --brief "$TMP/slow20.md" --cwd "$proj"
[ "$(grep -c '' "$TMP/exiting-cmds")" = 1 ] && [ "$(sessions_named iw-tc)" = 1 ] && ok "...in its one try, as the one session" ||
  ko "tries: $(grep -c '' "$TMP/exiting-cmds"), sessions named iw-tc: $(sessions_named iw-tc), want 1 and 1"
"$FW" unstick testbox tc --message "$TMP/msg.md" --kill >/dev/null; settle tc
echo 1 > "$TMP/exiting"; : > "$TMP/exiting-cmds"
expect "a launch whose run.sh started before its session went with the server is not tried again, and keeps the record" 1 \
  "LAUNCH REFUSED testbox/tr: tmux failed after the worker's run.sh had started, so it was not tried again; the record is kept" -- \
  env SHIM_TMUX_EXITING="$TMP/exiting" SHIM_TMUX_EXITING_S='iw-tr' SHIM_TMUX_EXITING_HOW=ran SHIM_TMUX_EXITING_CMD="$TMP/exiting-cmds" "$FW" launch testbox tr --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
[ "$(grep -c '' "$TMP/exiting-cmds")" = 1 ] && [ "$(sessions_named iw-tr)" = 0 ] && [ -f "$ISSUE_WAVE_STATE/workers/tr/meta" ] &&
  ok "...after its one try, no session, the record in place" || ko "tries: $(grep -c '' "$TMP/exiting-cmds"), sessions named iw-tr: $(sessions_named iw-tr), meta: $(ls "$ISSUE_WAVE_STATE/workers/tr" 2>&1 | tr '\n' ' ')"
echo 9 > "$TMP/exiting"
expect "a launch whose server keeps exiting still refuses" 1 "LAUNCH REFUSED testbox/tk: tmux failed" -- \
  env SHIM_TMUX_EXITING="$TMP/exiting" SHIM_TMUX_EXITING_S='iw-*' "$FW" launch testbox tk --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
[ "$(cat "$TMP/exiting")" = 4 ] && ok "...after five tries" || ko "tries against a server that keeps exiting: $((9 - $(cat "$TMP/exiting"))), want 5"
[ -d "$ISSUE_WAVE_STATE/workers/tk" ] && ko "the refused launch left a record" || ok "...leaving no record"
echo 1 > "$TMP/exiting"
expect "an unstick whose resumed session reaches an exiting server is tried again" 0 "RESUMED testbox/te " -- \
  env SHIM_TMUX_EXITING="$TMP/exiting" SHIM_TMUX_EXITING_S='iw-te' "$FW" unstick testbox te --message "$TMP/msg.md"
[ "$(cat "$TMP/exiting")" = 0 ] && ok "...past its refusal" || ko "the unstick never met the exiting server"
settle te
expect "a first launch whose tmux fails leaves no record behind" 1 "LAUNCH REFUSED testbox/tf: tmux failed" -- env SHIM_TMUX_FAIL_NEW=1 "$FW" launch testbox tf --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
[ -d "$ISSUE_WAVE_STATE/workers/tf" ] && ko "failed first launch left a record" || ok "no record left by the failed first launch"
expect "...so the name launches normally afterwards" 0 "LAUNCHED testbox/tf" -- "$FW" launch testbox tf --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
settle tf
expect "a --replace whose tmux fails restores the previous record" 1 "tmux failed (previous record restored)" -- env SHIM_TMUX_FAIL_NEW=1 "$FW" launch testbox tf --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --replace
expect "...and the previous worker still reads as done" 0 "EXITED(0) testbox/tf" -- "$FW" status testbox tf
# #1410: expected-basis guard inside UNSTICK's per-worker lock before message placement or tally.
tf_st=$("$FW" status testbox tf)
tf_sid=$(sed -n 's/.*session=\([^ ]*\).*/\1/p' <<<"$tf_st")
tf_res=$(sed -n 's/.*results=\([0-9]*\).*/\1/p' <<<"$tf_st")
tf_msgs_before=$(ls "$ISSUE_WAVE_STATE/workers/tf/messages" 2>/dev/null | wc -l | tr -d ' ')
expect "unstick --expect-session refuses on mismatch before placing a message" 1 \
  "UNSTICK REFUSED testbox/tf: worker state moved past expected basis (session=${tf_sid}, expected wrong-sid); nothing was sent" -- \
  "$FW" unstick testbox tf --message "$TMP/msg.md" --expect-session wrong-sid --expect-resumes 0 --expect-results "$tf_res"
expect "unstick --expect-resumes refuses on mismatch before placing a message" 1 \
  "UNSTICK REFUSED testbox/tf: worker state moved past expected basis (resumes=0, expected 9); nothing was sent" -- \
  "$FW" unstick testbox tf --message "$TMP/msg.md" --expect-session "$tf_sid" --expect-resumes 9 --expect-results "$tf_res"
expect "unstick --expect-results refuses on mismatch before placing a message" 1 \
  "UNSTICK REFUSED testbox/tf: worker state moved past expected basis (results=${tf_res}, expected 99); nothing was sent" -- \
  "$FW" unstick testbox tf --message "$TMP/msg.md" --expect-session "$tf_sid" --expect-resumes 0 --expect-results 99
[ "$(ls "$ISSUE_WAVE_STATE/workers/tf/messages" 2>/dev/null | wc -l | tr -d ' ')" = "$tf_msgs_before" ] &&
  ! ls "$ISSUE_WAVE_STATE/incoming"/tf-*.md >/dev/null 2>&1 &&
  ok "...refused guarded unsticks placed no message and left no staged file" || ko "guarded refusal touched worker messages or incoming"
expect "unstick --expect-* succeeds when basis matches" 0 "RESUMED testbox/tf " -- \
  "$FW" unstick testbox tf --message "$TMP/msg.md" --expect-session "$tf_sid" --expect-resumes 0 --expect-results "$tf_res"
settle tf
expect "...and repeating with the old resumes=0 now refuses" 1 \
  "UNSTICK REFUSED testbox/tf: worker state moved past expected basis (resumes=1, expected 0); nothing was sent" -- \
  "$FW" unstick testbox tf --message "$TMP/msg.md" --expect-session "$tf_sid" --expect-resumes 0 --expect-results "$tf_res"
expect "a stalling project fetch is bounded and refused before any record is touched" 1 "git fetch in .* timed out after 2s" -- \
  env SHIM_GIT_HANG_FETCH=1 FLEET_FETCH_TIMEOUT=2 "$FW" launch testbox fh --target-repo example/project --kind claude --brief "$brief" --repo "$proj" --branch claude/fh
[ -d "$ISSUE_WAVE_STATE/workers/fh" ] && ko "a refused fetch left a record" || ok "no record left by the refused fetch"
grep -q '^fh-' <<<"$(ls "$ISSUE_WAVE_STATE/incoming/" 2>/dev/null)" && ko "a refused fetch left a staged brief" || ok "no staged brief left by the refused fetch"
}

section "codex workers" && {
need_lease
expect "codex launch captures the thread id from the stream" 0 "LAUNCHED testbox/c1 kind=codex session=0199-shim-" -- \
  "$FW" launch testbox c1 --target-repo example/project --kind codex --brief "$brief" --cwd "$proj"
grep -qF -- "codex exec --json --yolo -C $(printf '%q' "$proj") -o " "$ISSUE_WAVE_STATE/workers/c1/run.sh" && grep -qF -- "last-message.md - < " "$ISSUE_WAVE_STATE/workers/c1/run.sh" && ok "codex command shape (brief on stdin, -o last message)" || ko "codex command: $(cat "$ISSUE_WAVE_STATE/workers/c1/run.sh")"
expect "codex attach reads turn.completed and the last message" 0 "DONE testbox/c1 exit=0 turn.completed .*codex did: Fix issue" -- within c1 "$FW" attach testbox c1 --interval 1
expect "codex log prints agent messages" 0 "codex did: Fix issue" -- "$FW" log testbox c1
printf '{"type":"item.completed","item":{"type":"agent_mes' >> "$ISSUE_WAVE_STATE/workers/c1/stream.jsonl"; printf '\n{"type":"item.completed","item":{"type":"agent_message","text":"after the damage"}}\n' >> "$ISSUE_WAVE_STATE/workers/c1/stream.jsonl"
expect "a truncated JSONL line does not hide the events after it" 0 "after the damage" -- "$FW" log testbox c1
sed -i.bak '/^session=/d' "$ISSUE_WAVE_STATE/workers/c1/meta" && rm -f "$ISSUE_WAVE_STATE/workers/c1/meta.bak"
expect "status recovers the thread id from the stream when meta lacks it" 0 "session=0199-shim-" -- "$FW" status testbox c1
expect "codex unstick resumes by thread id (from the stream) with --yolo" 0 "RESUMED testbox/c1 kind=codex session=0199-shim-" -- "$FW" unstick testbox c1 --message "$TMP/msg.md"
tid=$(sed -n '/^session=/ { s/^session=//; p; q; }' "$ISSUE_WAVE_STATE/workers/c1/meta")
grep -q -- "codex exec resume $tid --yolo --json -" "$ISSUE_WAVE_STATE/workers/c1/run.sh" && ok "codex resume command shape" || ko "codex resume: $(cat "$ISSUE_WAVE_STATE/workers/c1/run.sh")"
settle c1
if out=$(SHIM_CODEX_SILENT_RESUME=1 "$FW" unstick testbox c1 --message "$TMP/msg.md" 2>&1); then
  expect "a resumed turn that emits nothing is FAILED even though the first turn succeeded" 1 "FAILED testbox/c1 exit=0 no terminal event" -- \
    within c1 "$FW" attach testbox c1 --interval 1
else ko "could not resume c1 silently (setup): $out"; fi
"$FW" unstick testbox c1 --message "$TMP/msg.md" >/dev/null
expect "the resumed codex turn's verdict carries the NEW message, from the stream" 0 "DONE testbox/c1 exit=0 turn.completed .*| codex did: Stop and answer now" -- within c1 "$FW" attach testbox c1 --interval 1
printf 'Watch armed; it wakes me later\n' > "$TMP/cstrand.md"
"$FW" launch testbox cst --target-repo example/project --kind codex --brief "$TMP/cstrand.md" --cwd "$proj" >/dev/null
expect "a codex turn's last agent message is read for the strand mark too" 0 \
  'DONE testbox/cst exit=0 turn.completed .* | PROBABLE STRAND: the final message says "wakes me"' -- within cst "$FW" attach testbox cst --interval 1
# ludics#539: a resume keeps the launch's model args and writes the last message again.
expect "a codex launch names the model and effort its args resolve to" 0 "LAUNCHED testbox/c2 kind=codex session=0199-shim-[^ ]* model=gpt-6.1-sol effort=medium " -- \
  "$FW" launch testbox c2 --target-repo example/project --kind codex --brief "$brief" --cwd "$proj" --no-cross -- -m gpt-6.1-sol -c model_reasoning_effort=medium
c2=$ISSUE_WAVE_STATE/workers/c2
grep -qx 'box=testbox' "$c2/meta" && grep -q '^host=' "$c2/meta" && grep -qx 'model_from=args' "$c2/meta" && ok "meta records the fleet name, the host and where the model came from" || ko "c2 meta: $(cat "$c2/meta")"
within c2 "$FW" attach testbox c2 --interval 1 >/dev/null
expect "a resume without args reuses the launch's" 0 "RESUMED testbox/c2 kind=codex .* model=gpt-6.1-sol args=recorded " -- "$FW" unstick testbox c2 --message "$TMP/msg.md"
grep -qF -- "--yolo --json -o $(printf '%q' "$c2/last-message.md") -m gpt-6.1-sol -c model_reasoning_effort=medium - < " "$c2/run.sh" && ok "the resume's command carries -o and the recorded args" || ko "c2 resume: $(cat "$c2/run.sh")"
within c2 "$FW" attach testbox c2 --interval 1 >/dev/null
grep -q "codex did: Stop and answer now" "$c2/last-message.md" && ok "last-message.md is the resumed turn's" || ko "last-message.md after a resume: $(cat "$c2/last-message.md")"
expect "a resume's own args replace the recorded ones" 0 "RESUMED testbox/c2 kind=codex .* model=gpt-6-astra args=given " -- "$FW" unstick testbox c2 --message "$TMP/msg.md" -- -m gpt-6-astra
within c2 "$FW" attach testbox c2 --interval 1 >/dev/null
expect "...for later resumes too" 0 "RESUMED testbox/c2 kind=codex .* model=gpt-6-astra args=recorded " -- "$FW" unstick testbox c2 --message "$TMP/msg.md"
grep -qF -- " -m gpt-6-astra - < " "$c2/run.sh" && ! grep -q 'gpt-6.1-sol' "$c2/run.sh" && ok "...with the replacement args alone" || ko "c2 run.sh: $(cat "$c2/run.sh")"
within c2 "$FW" attach testbox c2 --interval 1 >/dev/null
expect "a launch whose model this box's codex cannot serve is refused at the preflight" 1 "LAUNCH REFUSED testbox/c3: .*codex cannot run headless in a tmux session with -m gpt-unservable" -- \
  "$FW" launch testbox c3 --target-repo example/project --kind codex --brief "$brief" --cwd "$proj" --no-cross -- -m gpt-unservable
[ ! -e "$ISSUE_WAVE_STATE/workers/c3" ] && ok "...leaving no record" || ko "a refused launch left $ISSUE_WAVE_STATE/workers/c3"
# With no flag, the box's config default, read as TOML: an inline comment is not part of the value.
printf '%s\n' 'model_provider = "openai"' 'model = "gpt-6.1-sol" # worker default' "model_reasoning_effort = 'high'" '[profiles.p]' 'model = "other"' > "$HOME/.codex/config.toml"
expect "with no model flag, meta takes the config's top-level model and effort" 0 "LAUNCHED testbox/c4 kind=codex session=0199-shim-[^ ]* model=gpt-6.1-sol effort=high " -- \
  "$FW" launch testbox c4 --target-repo example/project --kind codex --brief "$brief" --cwd "$proj" --no-cross
grep -qx 'model_from=config' "$ISSUE_WAVE_STATE/workers/c4/meta" && ok "...and says so (model_from=config)" || ko "c4 meta: $(cat "$ISSUE_WAVE_STATE/workers/c4/meta")"
rm -f "$HOME/.codex/config.toml"
within c4 "$FW" attach testbox c4 --interval 1 >/dev/null
# ludics#1927, THE CODEX SIGNS (farside.py): --kill stops the CLI alone, and a resume waits for what it
# started: a tool command below it, and one that had left its tree, known by its CODEX_SESSION_ID. That
# one is a python, whose environment macOS shows.
cat > "$TMP/bin/codex-tool.sh" <<EOF
perl -MPOSIX -e 'fork and exit; POSIX::setsid(); exec @ARGV' $(printf '%q' "$(command -v python3)") -c 'import os, sys, time
open(sys.argv[1] + ".new", "w").write(str(os.getpid())); os.rename(sys.argv[1] + ".new", sys.argv[1]); time.sleep(120)' $(printf '%q' "$TMP/cx-detached.pid")
echo "\$\$" > $(printf '%q' "$TMP/cx-tool.new") && mv $(printf '%q' "$TMP/cx-tool.new") $(printf '%q' "$TMP/cx-tool.pid")
exec sleep 120
EOF
printf 'HOLD-WITH-TOOL: this turn runs a tool command\n' > "$TMP/cx-brief.md"
setup_step "could not resume c4 with a tool command (setup)" "$FW" unstick testbox c4 --message "$TMP/cx-brief.md"
for _ in $(seq 1 150); do [ -s "$TMP/cx-tool.pid" ] && [ -s "$TMP/cx-detached.pid" ] && break; sleep 0.2; done
cx_tool=$(cat "$TMP/cx-tool.pid"); cx_left=$(cat "$TMP/cx-detached.pid")
expect "codex --kill refuses the resume beside the turn's tool commands and prints the way past it" 1 \
  "^UNSTICK REFUSED testbox/c4: .* still runs: .*pid $cx_tool (sleep 120).* first run on testbox: rm .*interrupted$" -- \
  "$FW" unstick testbox c4 --kill --message "$TMP/msg.md"
grep -q "still runs: .*pid $cx_left (" <<<"$out" && ok "...the detached one named too" || ko "the detached tool $cx_left: $out"
"$FW" status testbox c4 | grep -q '^RUNNING ' && ko "c4's CLI survived --kill" || { proc_alive "$cx_tool" && proc_alive "$cx_left" && ok "...the CLI stopped and neither tool signalled"; } || ko "--kill signalled a tool: $cx_tool $cx_left"
kill "$cx_tool"
expect "...a plain retry still refuses beside the detached one alone" 1 "^UNSTICK REFUSED testbox/c4: .* still runs: pid $cx_left (" -- \
  "$FW" unstick testbox c4 --message "$TMP/msg.md"
! grep -q "pid $cx_tool " <<<"$out" || ko "the stopped tool $cx_tool is still named: $out"
kill "$cx_left"
expect "...and resumes once it stops" 0 "^RESUMED testbox/c4 kind=codex " -- "$FW" unstick testbox c4 --message "$TMP/msg.md"
within c4 "$FW" attach testbox c4 --interval 1 >/dev/null
}

section "gemini workers" && {
need_lease
expect "gemini launch captures the conversation id from the stream" 0 "LAUNCHED testbox/g1 kind=gemini session=agy-shim-" -- \
  "$FW" launch testbox g1 --target-repo example/project --kind gemini --brief "$brief" --cwd "$proj"
g1=$ISSUE_WAVE_STATE/workers/g1
grep -qF -- "agy --input-format stream-json --output-format stream-json --dangerously-skip-permissions --log-file $(printf '%q' "$g1/agy.log") < $(printf '%q' "$g1/brief.jsonl") >> " "$g1/run.sh" &&
  ok "gemini command shape (the brief as one stream-json line on stdin, the state dir on the command line)" || ko "gemini command: $(cat "$g1/run.sh")"
[ "$(jq -r '.message.content' "$g1/brief.jsonl")" = "$(cat "$brief")" ] && [ "$(grep -c '' "$g1/brief.jsonl")" = 1 ] &&
  ok "...and brief.jsonl is the brief whole, one line, no shell word of it in run.sh" || ko "brief.jsonl: $(cat "$g1/brief.jsonl")"
expect "gemini attach reads the result's SUCCESS and its response" 0 "DONE testbox/g1 exit=0 result status=SUCCESS turns=1 gemini did: Fix issue" -- within g1 "$FW" attach testbox g1 --interval 1
expect "gemini log prints each turn's response" 0 "gemini did: Fix issue" -- "$FW" log testbox g1
expect "gemini status names the last event" 0 "kind=gemini session=agy-shim-.* last=result:SUCCESS" -- "$FW" status testbox g1
sed -i.bak '/^session=/d' "$g1/meta" && rm -f "$g1/meta.bak"
expect "status recovers the conversation id from the stream when meta lacks it" 0 "session=agy-shim-" -- "$FW" status testbox g1
expect "gemini unstick resumes the conversation in a new process" 0 "RESUMED testbox/g1 kind=gemini session=agy-shim-.*(gemini: one process per turn)" -- "$FW" unstick testbox g1 --message "$TMP/msg.md"
cid=$(sed -n '/^session=/ { s/^session=//; p; q; }' "$g1/meta")
grep -qF -- "--log-file $(printf '%q' "$g1/agy.log") --conversation $cid < $(printf '%q' "$g1/messages")/" "$g1/run.sh" &&
  ok "gemini resume command shape" || ko "gemini resume: $(cat "$g1/run.sh")"
expect "the resumed gemini turn's verdict carries the NEW message" 0 "DONE testbox/g1 exit=0 result status=SUCCESS .*gemini did: Stop and answer now" -- within g1 "$FW" attach testbox g1 --interval 1
if out=$(SHIM_AGY_SILENT_RESUME=1 "$FW" unstick testbox g1 --message "$TMP/msg.md" 2>&1); then
  expect "a resumed turn that emits nothing is FAILED" 1 "FAILED testbox/g1 exit=0 no terminal event" -- \
    within g1 "$FW" attach testbox g1 --interval 1
else ko "could not resume g1 silently (setup): $out"; fi
expect "a gemini launch names the model its args resolve to" 0 "LAUNCHED testbox/g2 kind=gemini session=agy-shim-[^ ]* model=gemini-4-neon-high effort=default " -- \
  "$FW" launch testbox g2 --target-repo example/project --kind gemini --brief "$brief" --cwd "$proj" --no-cross -- --model gemini-4-neon-high
within g2 "$FW" attach testbox g2 --interval 1 >/dev/null
expect "a resume without args reuses the launch's" 0 "RESUMED testbox/g2 kind=gemini .* model=gemini-4-neon-high args=recorded " -- "$FW" unstick testbox g2 --message "$TMP/msg.md"
grep -qF -- " --model gemini-4-neon-high --conversation " "$ISSUE_WAVE_STATE/workers/g2/run.sh" || grep -qF -- " --conversation " "$ISSUE_WAVE_STATE/workers/g2/run.sh" && grep -qF -- "gemini-4-neon-high" "$ISSUE_WAVE_STATE/workers/g2/run.sh" &&
  ok "...the resume's command carries the recorded args" || ko "g2 resume: $(cat "$ISSUE_WAVE_STATE/workers/g2/run.sh")"
within g2 "$FW" attach testbox g2 --interval 1 >/dev/null
expect "a launch whose model this box's agy cannot serve is refused at the preflight" 1 "LAUNCH REFUSED testbox/g3: .*agy cannot run headless in a tmux session with --model gemini-unservable" -- \
  "$FW" launch testbox g3 --target-repo example/project --kind gemini --brief "$brief" --cwd "$proj" --no-cross -- --model gemini-unservable
[ ! -e "$ISSUE_WAVE_STATE/workers/g3" ] && ok "...leaving no record" || ko "a refused launch left $ISSUE_WAVE_STATE/workers/g3"
head -c 200000 /dev/zero | tr '\0' 'x' > "$TMP/huge-brief.md"
expect "a brief past agy's one-message bound is refused, not sent cut" 1 "LAUNCH REFUSED testbox/g4: the message is 200000 bytes, past agy's one-message bound (180000)" -- \
  "$FW" launch testbox g4 --target-repo example/project --kind gemini --brief "$TMP/huge-brief.md" --cwd "$proj" --no-cross
# The bound is the content's bytes, not its JSON encoding's: quotes and newlines double under JSON.
head -c 100000 /dev/zero | tr '\0' '"' > "$TMP/quoted-brief.md"
expect "a brief under the bound whose JSON encoding is past it still launches" 0 "LAUNCHED testbox/g5 kind=gemini" -- \
  "$FW" launch testbox g5 --target-repo example/project --kind gemini --brief "$TMP/quoted-brief.md" --cwd "$proj" --no-cross
within g5 "$FW" attach testbox g5 --interval 1 >/dev/null
n5=$(sed -n 's/^resumes=//p' "$ISSUE_WAVE_STATE/workers/g5/meta")
expect "a resume message past the bound is refused before anything is stopped" 1 "UNSTICK REFUSED testbox/g5: the message is 200000 bytes, past agy's one-message bound (180000): agy would cut its end; nothing was changed" -- \
  "$FW" unstick testbox g5 --kill --message "$TMP/huge-brief.md"
[ "$(sed -n 's/^resumes=//p' "$ISSUE_WAVE_STATE/workers/g5/meta")" = "$n5" ] && ok "...and the record is as it was" || ko "g5 meta after a refused resume: $(cat "$ISSUE_WAVE_STATE/workers/g5/meta")"
expect "a launch naming its own conversation is refused before the probe speaks into it" 2 "launch: a gemini worker's conversation is its own" -- \
  "$FW" launch testbox g6 --target-repo example/project --kind gemini --brief "$brief" --cwd "$proj" --no-cross -- --conversation c-someone
# ludics#1756: --interrupt reaches a live gemini worker -- it stops the turn's process and resumes the
# conversation with the message, its first line saying the turn was interrupted -- refused, naming
# the record, while the worker holds an open execution of its own: an outstanding non-standing
# registry record of its, or a slot held for its worktree. The interrupt counts as an intervention.
printf 'HOLD this turn open until stopped\n' > "$TMP/hold-brief.md"
"$FW" board set --create --new-row gint t-gi worker=gi agent_host=testbox state=launched >/dev/null
setup_step "could not launch gi (setup)" "$FW" launch testbox gi --target-repo example/project --kind gemini --brief "$TMP/hold-brief.md" --cwd "$proj" --no-cross
gi=$ISSUE_WAVE_STATE/workers/gi
FWG=(env FLEET_BOXES="testbox other" FLEET_SKILLS_REPO="$HERE/../.." "$FW")
expect "a bare --interrupt to a gemini worker is refused: it resumes with a message" 1 \
  "UNSTICK REFUSED testbox/gi: a gemini interrupt stops the turn's process and resumes the conversation with a message -- pass --message <file>; nothing was stopped" -- \
  "${FWG[@]}" unstick testbox gi --interrupt
jq -n '{request_id:"gi-leg", wave:"w", worker:"gi", transport:"cli", issue:"o/r#1756", purpose:"a leg of the worker",
  agent_host:"testbox", execution_host:"other", repository:"o/r", requested_revision:"origin/master", kind:"correctness"}' > "$TMP/gi-leg.json"
setup_step "could not reserve gi-leg (setup)" "${FWG[@]}" execution reserve "$TMP/gi-leg.json"
expect "an interrupt is refused while the worker's own registry record is open, naming it" 1 \
  "UNSTICK REFUSED testbox/gi: it holds an open execution of its own, gi-leg (correctness, reserved, on other) -- an interrupt would stop that run mid-flight; nothing was stopped" -- \
  "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/msg.md"
fixture_done gi-leg
expect "an interrupt is refused when the box's slot holders do not read" 1 "UNSTICK REFUSED testbox/gi: this box's slot holders were not read (the listing exited .*); nothing was stopped" -- \
  env FLEET_BOXES="testbox other" FLEET_SKILLS_REPO="$TMP/no-skills" "$FW" unstick testbox gi --interrupt --message "$TMP/msg.md"
gi_wt=$(CDPATH= cd "$proj" && pwd -P)
"${FWG[@]}" execution slot --own-checkout "$proj" -- sleep 30 > "$TMP/slot-gi.log" 2>&1 &
gh1=$!
for _ in $(seq 40); do grep -q "slot 1 of 1 held" "$TMP/slot-gi.log" 2>/dev/null && break; sleep 0.5; done
expect "an interrupt is refused while a slot is held for the worker's worktree, naming the slot" 1 \
  "UNSTICK REFUSED testbox/gi: its worktree $gi_wt holds slot 1 (pid $gh1, taken .*sleep 30) on testbox -- an interrupt would stop that batch mid-flight; nothing was stopped" -- \
  "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/msg.md"
kill -9 "$gh1" 2>/dev/null; wait "$gh1" 2>/dev/null
grep -q '^resumes=0$' "$gi/meta" && "$FW" status testbox gi 2>&1 | grep -q 'RUNNING' &&
  ok "...every refusal left the turn running and resumed nothing" || ko "a refused interrupt touched the worker: $(cat "$gi/meta")"
for _ in $(seq 50); do [ -z "$("${FWG[@]}" execution slot --holders 2>/dev/null)" ] && break; sleep 0.1; done
gcid=$(sed -n 's/^session=//p' "$gi/meta" | head -n 1)
ghold=$(cat "$gi/hold.pid" 2>/dev/null)
[ -n "$ghold" ] && proc_alive "$ghold" && ok "the held gemini turn's process is live before the interrupt" || ko "no live held turn (hold.pid: ${ghold:-none})"
expect "an interrupt stops a live gemini turn's process" 0 "^INTERRUPTED testbox/gi kind=gemini session=$gcid from=RUNNING: the turn's process was stopped$" -- \
  "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/msg.md"
grep -q "^RESUMED testbox/gi kind=gemini session=$gcid resume=1 .*(interrupt: the gemini turn's process was stopped)$" <<<"$out" &&
  ok "...then resumes, its RESUMED line naming the conversation" || ko "no resume after the interrupt: $out"
grep -q '^BOARD TALLY gint: "t-gi" interventions=1$' <<<"$out" && ok "...counted as an intervention on the worker's row" || ko "the interrupt was not counted: $out"
# What the resumed agy really read: THIS resume's message (named on its RESUMED line), as the input
# line run.sh feeds it, whole -- the interrupt's line, a blank line, then the coordinator's file.
gmsg=$(sed -n "s/^RESUMED testbox\/gi .* message=\(.*\.md\) (interrupt: .*$/\1/p" <<<"$out")
gjsonl=${gmsg%.md}.jsonl
gwant="(fleet-worker: your previous turn was interrupted by the coordinator before it finished; re-read your worktree, branch and PR before acting on the message below.)"$'\n\n'"$(cat "$TMP/msg.md")"
ggot=$(jq -r '.message.content' "$gjsonl" 2>/dev/null)
[ -n "$gmsg" ] && grep -qF -- "--conversation $gcid < $(printf '%q' "$gjsonl")" "$gi/run.sh" && [ "$ggot" = "$gwant" ] &&
  ok "...resuming its own conversation on the whole message, prefixed by one line saying the turn was interrupted" ||
  ko "the resumed input: run.sh $(cat "$gi/run.sh") -- message $(cat "$gjsonl" 2>/dev/null)"
goff=$(sed -n 's/^turn_offset=//p' "$gi/meta" | head -n 1)
expect "...and the resumed turn reads it" 0 "DONE testbox/gi exit=0 result status=SUCCESS .*gemini did: (fleet-worker: your previous turn" -- within gi "$FW" attach testbox gi --interval 1
[ "$(tail -n +"$((goff + 1))" "$gi/stream.jsonl" | jq -r 'select(.event == "init") | .conversation_id')" = "$gcid" ] &&
  ok "...in the conversation the stopped turn had (the resumed agy's own init)" || ko "the resumed turn's init: $(tail -n +"$((goff + 1))" "$gi/stream.jsonl")"
[ -n "$ghold" ] && ! proc_alive "$ghold" &&
  jq -se 'all(.[] | select(.event == "result"); .result.response | startswith("gemini did: HOLD") | not)' "$gi/stream.jsonl" >/dev/null 2>&1 &&
  ok "...and the stopped turn's process is gone, never having reached its own result" || ko "the held turn survived or finished: pid ${ghold:-none}; $(grep 'HOLD' "$gi/stream.jsonl")"
expect "an interrupt to an ended gemini worker is refused: there is no turn to stop" 1 \
  "UNSTICK REFUSED testbox/gi: --interrupt reaches only a live claude worker on the stream-json channel or a live gemini worker, and this is kind=gemini, EXITED(0) -- nothing was sent" -- \
  "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/msg.md"
# ludics#1789, THE TURN LOCK (farside.py): the interrupt stops the turn's tool commands with it, where
# stopping agy alone left them running, reparented -- here a batch waiting out a measurement window in
# `execution slot --wait-window` -- and a resume is refused while anything the turn started still runs:
# the same batch under `bg-run.sh spawn`, which is not signalled.
gt_wait() { # <seconds> <cmd...>: until it succeeds
  local n=$(($1 * 5)); shift
  while [ "$n" -gt 0 ]; do "$@" && return 0; sleep 0.2; n=$((n - 1)); done; return 1
}
gt_waiters() { [ "$("${FWG[@]}" execution slot --holders 2>/dev/null | grep -c '"event":"waiting"')" = "$1" ]; }
gt_window() { # <id>: open a measurement window on the box
  jq -n --arg id "$1" '{request_id:$id, wave:"w", worker:"someone", transport:"cli", issue:"o/r#1", purpose:"a window to wait out",
    agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/master", kind:"measurement"}' > "$TMP/$1.json"
  setup_step "could not open $1 (setup)" "${FWG[@]}" execution window --no-gap testbox "$TMP/$1.json"
}
gt_tool() { # the turn's tool command, its script on stdin
  { echo 'export FLEET_BOXES="testbox other" FLEET_SLOT_WINDOW_POLL=1'
    printf 'FW=%q BGR=%q OWN=%q T=%q\n' "$FW" "$HERE/bg-run.sh" "$proj" "$TMP"; cat; } > "$TMP/bin/agy-tool.sh"
}
gt_batch() { # what the RESUMED turn runs: a batch in the box's one slot, which says so in a marker
  gt_tool <<'TOOL'
"$FW" execution slot --cpu --wait 60 --wait-window=600 --own-checkout "$OWN" -- sh -c 'echo "resumed turn in a slot: ${FLEET_SLOT_HELD:+held}" > "$0"' "$T/gt-resumed-ran"
TOOL
}
gt_resumed() { # the resumed turn ends, its batch having had the slot and no interrupted one
  expect "...and the resumed turn ends" 0 "DONE testbox/gi exit=0 " -- within gi "$FW" attach testbox gi --interval 1
  [ "$(cat "$TMP/gt-resumed-ran" 2>/dev/null)" = "resumed turn in a slot: held" ] && ok "...having taken the slot and run its batch" ||
    ko "the resumed turn ran no batch in the slot: $(cat "$TMP/gt-resumed-ran" 2>&1)"
  [ -z "$(ls "$TMP" | grep '^gt-ran-')" ] && ok "...no interrupted batch having run, nor the tool command's next step" || ko "an interrupted batch ran: $(ls "$TMP"/gt-ran-*)"
  rm -f "$TMP/gt-resumed-ran"
}
printf 'HOLD-WITH-TOOL: this turn runs a tool command\n' > "$TMP/tool-brief.md"
printf 'RUN-THE-TOOL: take the slot for your batch\n' > "$TMP/resumed-msg.md"
gt_window gt-window
gt_tool <<'TOOL'
cd "$OWN"
echo "$$" > "$T/gt-tool.pid"
"$FW" execution slot --cpu --wait 600 --wait-window=600 --own-checkout "$OWN" -- touch "$T/gt-ran-plain"
touch "$T/gt-ran-next"
TOOL
setup_step "could not resume gi with a tool command (setup)" "${FWG[@]}" unstick testbox gi --message "$TMP/tool-brief.md"
gt_wait 60 gt_waiters 1 || ko "the turn's waiter (setup): $("${FWG[@]}" execution slot --holders 2>&1)"
gt_shell=$(cat "$TMP/gt-tool.pid"); gt_batch
# A bystander whose command line reads as the worker's CLI, as a watch on its log can; its child is no
# part of the turn.
bash -c 'sleep 600 & echo "$!" > "$0"; wait' "$TMP/gt-bystander.pid" agy "$gi/agy.log" & gt_by=$!
gt_wait 20 test -s "$TMP/gt-bystander.pid" || ko "no bystander (setup)"
expect "an interrupt of a turn that waits in execution slot --wait-window stops it and resumes" 0 "^RESUMED testbox/gi kind=gemini session=$gcid resume=3 " -- \
  "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/resumed-msg.md"
grep -q "^INTERRUPT STOPPING testbox/gi pid $gt_shell: .*agy-tool.sh" <<<"$out" && grep -q "^INTERRUPT STOPPING testbox/gi pid [0-9]*: .* -m ludics.fleetworker " <<<"$out" &&
  ok "...printing each tool command it stopped" || ko "what the interrupt stopped: $out"
gt_wait 30 gt_waiters 1 && ! proc_alive "$gt_shell" && ok "...the waiter left is the resumed turn's own" ||
  ko "the interrupt left a waiter: $("${FWG[@]}" execution slot --holders 2>&1)"
proc_alive "$(cat "$TMP/gt-bystander.pid")" && ! grep -q "pid $(cat "$TMP/gt-bystander.pid"):" <<<"$out" && ok "...a bystander's child not signalled, whatever its parent's command line" ||
  ko "the interrupt signalled a bystander's child: $out"
kill "$(cat "$TMP/gt-bystander.pid")" "$gt_by" 2>/dev/null; wait "$gt_by" 2>/dev/null
fixture_done gt-window
gt_resumed
gt_window gt-window2
gt_tool <<'TOOL'
cd "$OWN"
"$BGR" spawn "$T/gt-runs" -- "$FW" execution slot --cpu --wait 600 --wait-window=600 --own-checkout "$OWN" -- touch "$T/gt-ran-detached" > "$T/gt-run"
sleep 600
TOOL
setup_step "could not resume gi with a detached run (setup)" "${FWG[@]}" unstick testbox gi --message "$TMP/tool-brief.md"
gt_wait 60 gt_waiters 1 || ko "the turn's detached waiter (setup): $("${FWG[@]}" execution slot --holders 2>&1)"
gt_run=$(cat "$TMP/gt-run"); gt_batch
expect "an interrupt refuses the resume beside a run the turn detached, naming it" 1 \
  "^UNSTICK REFUSED testbox/gi: its turn was interrupted, and something it started still runs: .*pid $(head -n 1 "$gt_run/pid") (.*bg-run.sh start $gt_run -- .* nothing was resumed" -- \
  "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/resumed-msg.md"
expect "...which it did not signal" 3 "^RUNNING " -- "$HERE/bg-run.sh" wait "$gt_run" --within 0
expect "...and the next unstick refuses while it runs" 1 "^UNSTICK REFUSED testbox/gi: .* something it started still runs: " -- "${FWG[@]}" unstick testbox gi --message "$TMP/resumed-msg.md"
"$HERE/bg-run.sh" stop "$gt_run" > /dev/null
expect "...and resumes once it is stopped" 0 "^RESUMED testbox/gi kind=gemini session=$gcid resume=5 " -- "${FWG[@]}" unstick testbox gi --message "$TMP/resumed-msg.md"
fixture_done gt-window2
gt_resumed
# A lock that is not there says nothing of the turn: refused, and past only by the command printed.
rm -f "$gi/hold.pid"
setup_step "could not resume gi to lose its lock (setup)" "${FWG[@]}" unstick testbox gi --message "$TMP/hold-brief.md"
# Its shim's own pid: this turn's run.sh has taken the lock by then, the earlier turns' file.
if gt_wait 30 test -s "$gi/hold.pid"; then rm -f "$gi/turn.lock"; else ko "the turn never started (setup)"; fi
expect "an interrupt whose turn has no lock file refuses the resume, saying so" 1 \
  "^UNSTICK REFUSED testbox/gi: .* cannot be told: $gi/turn.lock cannot be opened: No such file or directory -- .* first run on testbox: rm " -- \
  "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/msg.md"
eval "$(sed -n 's/^UNSTICK REFUSED .* first run on testbox: \(rm .*\)$/\1/p' <<<"$out")"
expect "...until the command it prints is run" 0 "^RESUMED testbox/gi kind=gemini session=$gcid resume=7 " -- "${FWG[@]}" unstick testbox gi --message "$TMP/msg.md"
within gi "$FW" attach testbox gi --interval 1 >/dev/null
# --kill stops just the CLI. Its tool in another session must still bar a resume (ludics#1844).
gt_tool <<'TOOL'
echo "$$" > "$T/gt-kill.new" && mv "$T/gt-kill.new" "$T/gt-kill.pid"
exec sleep 120
TOOL
setup_step "could not resume gi for --kill (setup)" "${FWG[@]}" unstick testbox gi --message "$TMP/tool-brief.md"
gt_wait 30 test -s "$TMP/gt-kill.pid" || ko "the tool command for --kill never started (setup)"
gt_cli=$(cat "$gi/hold.pid"); gt_child=$(cat "$TMP/gt-kill.pid")
expect "--kill refuses the resume beside the turn's tool command and prints the way past it" 1 \
  "^UNSTICK REFUSED testbox/gi: .* still runs: .*pid $gt_child (sleep 120).* first run on testbox: rm .*interrupted$" -- \
  "${FWG[@]}" unstick testbox gi --kill --message "$TMP/msg.md"
! proc_alive "$gt_cli" && proc_alive "$gt_child" && [ -f "$gi/interrupted" ] && grep -q '^resumes=8$' "$gi/meta" &&
  ok "...the CLI stopped, the child and marker remain, and no new turn started" || ko "after --kill of $gt_cli beside $gt_child: $out"
kill "$gt_child" 2>/dev/null
expect "...a plain retry resumes once the child stops" 0 "^RESUMED testbox/gi kind=gemini session=$gcid resume=9 " -- \
  "${FWG[@]}" unstick testbox gi --message "$TMP/msg.md"
within gi "$FW" attach testbox gi --interval 1 >/dev/null
# The peer shares the socket and name, but holds its own record's turn lock and owns its session.
FWP=(env ISSUE_WAVE_STATE="$TMP/peer st" "$FW"); git init -q -b master "$TMP/peer-proj"
gt_tool <<'TOOL'
echo "$$" > "$T/gt-peer.new" && mv "$T/gt-peer.new" "$T/gt-peer.pid"
exec sleep 600
TOOL
setup_step "could not claim the peer's lease (setup)" "${FWP[@]}" claim --repos example/project
setup_step "could not launch the peer's gi (setup)" "${FWP[@]}" launch testbox gi --target-repo example/project --kind gemini --brief "$TMP/tool-brief.md" --cwd "$TMP/peer-proj" --no-cross
gt_wait 30 test -s "$TMP/gt-peer.pid" || ko "the peer's tool command never started (setup)"
gt_peer=$(cat "$TMP/gt-peer.pid")
gt_peer_cli=$(cat "$TMP/peer st/workers/gi/hold.pid")
expect "the first record stays finished while the peer runs" 0 "^EXITED(0) testbox/gi " -- "$FW" status testbox gi
expect "launch still reserves the name across state directories" 1 "LAUNCH REFUSED testbox/gi: already running" -- \
  "$FW" launch testbox gi --replace --target-repo example/project --kind gemini --brief "$brief" --cwd "$proj" --no-cross
expect "--kill cannot take the peer's session" 1 "^UNSTICK REFUSED testbox/gi: .*belongs to another worker record" -- "$FW" unstick testbox gi --kill --message "$TMP/msg.md"
"$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" has-session -t =iw-gi && proc_alive "$gt_peer_cli" && [ ! -e "$gi/interrupted" ] &&
  ok "...the peer's session and CLI survive and no stop was marked" || ko "peer CLI $gt_peer_cli after --kill: $out"
expect "an interrupt of the finished record refuses" 1 "^UNSTICK REFUSED testbox/gi: .*EXITED(0)" -- "${FWG[@]}" unstick testbox gi --interrupt --message "$TMP/msg.md"
! grep -q "INTERRUPT STOPPING" <<<"$out" && proc_alive "$gt_peer" && ok "...signals no tool command of the peer's" || ko "the peer's tool command $gt_peer: $out"
kill "$gt_peer" 2>/dev/null
# A worker launched before the cutover. Prove the recovery command against the known peer.
setup_step "could not remove the owner (setup)" "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" set-option -u -t =iw-gi: @iw-owner
expect "an untagged session still reads as running" 0 "^RUNNING testbox/gi " -- "${FWP[@]}" status testbox gi
expect "a legacy kill refuses with the socket and recovery command" 1 \
  "no recorded owner .*on testbox, run there and retry: tmux -L $FLEET_TMUX_SOCKET set-option -o -t '=iw-gi:' @iw-owner [0-9-]*$" -- \
  "${FWP[@]}" unstick testbox gi --kill --message "$TMP/msg.md"
proc_alive "$gt_peer_cli" && [ ! -e "$TMP/peer st/workers/gi/interrupted" ] && ok "...before stopping or marking the turn" || ko "legacy CLI $gt_peer_cli: $out"
setup_step "could not restore the owner (setup)" "$REAL_TMUX" -L "$FLEET_TMUX_SOCKET" set-option -o -t =iw-gi: @iw-owner "${out##* }"
expect "the printed owner admits a retry" 0 "^RESUMED testbox/gi " -- "${FWP[@]}" unstick testbox gi --kill --message "$TMP/msg.md"
ISSUE_WAVE_STATE="$TMP/peer st" within gi "${FWP[@]}" attach testbox gi --interval 1 >/dev/null
}

section "log --last-result (fixture streams)" && {
# Hand-written records: the far side reads meta's kind and stream.jsonl, nothing else, so a
# fixture stream pins the turn rules (farside.LOG_LAST_RESULT) without a CLI run.
# fixture_stream <name> <kind>: a finished record whose stream is stdin.
fixture_stream() {
  local d="$ISSUE_WAVE_STATE/workers/$1"
  mkdir -p "$d" && printf 'kind=%s\n' "$2" > "$d/meta" && cat > "$d/stream.jsonl" && printf '0\n' > "$d/exit"
}
# expect_exact <label> <want-rc> <want-file> -- <cmd...>: stdout byte for byte, and the status.
expect_exact() {
  local label="$1" want_rc="$2" want="$3"; shift 3; [ "$1" = -- ] && shift
  "$@" > "$TMP/exact.out" 2>&1; rc=$?
  if [ "$rc" -eq "$want_rc" ] && cmp -s "$want" "$TMP/exact.out"; then ok "$label"
  else ko "$label (rc=$rc want $want_rc) -- $(diff "$want" "$TMP/exact.out" | head -n 8)"; fi
}
two=$(printf 'EXECUTION_REQUEST /state/workers/lr-turns/request.json\nThe hand-back, line two.')
jq -cn --arg two "$two" '
  {type:"system",subtype:"init",session_id:"s1"},
  {type:"assistant",message:{content:[{type:"text",text:"working on turn one"}]}},
  {type:"result",subtype:"success",is_error:false,result:"turn one final"},
  {type:"user",isReplay:true,uuid:"u2",message:{content:"continue"}},
  {type:"assistant",message:{content:[{type:"text",text:"working on turn two"}]}},
  {type:"result",subtype:"success",is_error:false,result:$two}' | fixture_stream lr-turns claude
printf '%s\n' "$two" > "$TMP/want-turns"
expect_exact "a claude stream of several turns prints the last result alone, whole" 0 "$TMP/want-turns" -- "$FW" log testbox lr-turns --last-result
printf '%s\n' '{"type":"user","isReplay":true,"uuid":"u3","message":{"content":"more"}}' '{"type":"assistant","message":{"content":[{"type":"text","text":"turn three, mid-flight"}]}}' >> "$ISSUE_WAVE_STATE/workers/lr-turns/stream.jsonl"
expect_exact "...and a turn still in progress leaves the latest ended turn's result in place" 0 "$TMP/want-turns" -- "$FW" log testbox lr-turns --last-result
seq -f 'hand-back line %g' 1 60 > "$TMP/want-long"
jq -cn --rawfile r "$TMP/want-long" '($r | rtrimstr("\n")) as $t
  | {type:"assistant",message:{content:[{type:"text",text:$t}]}}, {type:"result",subtype:"success",is_error:false,result:$t}' | fixture_stream lr-long claude
expect_exact "a result longer than log's 40-line default prints whole" 0 "$TMP/want-long" -- "$FW" log testbox lr-long --last-result
out=$("$FW" log testbox lr-long 2>&1); [ "$(grep -c '' <<<"$out")" -eq 40 ] && ok "...where plain log still shows the 40-line tail" || ko "plain log of lr-long: $(grep -c '' <<<"$out") lines"
expect "-n with --last-result is refused" 2 "log: --last-result prints the whole final message; -n does not apply" -- "$FW" log testbox lr-long --last-result -n 5
jq -cn '{type:"system",subtype:"init",session_id:"s1"}, {type:"assistant",message:{content:[{type:"text",text:"still going"}]}}' | fixture_stream lr-none claude
printf 'NO RESULT testbox/lr-none: no result event in the stream: no turn has ended yet\n' > "$TMP/want-none"
expect_exact "a claude stream with no result event is one NO RESULT line, exit 1" 1 "$TMP/want-none" -- "$FW" log testbox lr-none --last-result
jq -cn '{type:"result",subtype:"error_max_turns",is_error:true}' | fixture_stream lr-notext claude
expect "a last result with no text names its subtype" 1 "^NO RESULT testbox/lr-notext: the latest turn ended (error_max_turns) with no result text$" -- "$FW" log testbox lr-notext --last-result
expect "an unknown worker stays UNKNOWN, exit 3" 3 "^UNKNOWN testbox/lr-nope" -- "$FW" log testbox lr-nope --last-result
# codex: a turn is turn.started .. turn.completed|turn.failed; each resume appends one.
jq -cn '
  {type:"thread.started",thread_id:"t1"}, {type:"turn.started"},
  {type:"item.completed",item:{type:"agent_message",text:"codex turn one final"}}, {type:"turn.completed"},
  {type:"thread.started",thread_id:"t1"}, {type:"turn.started"},
  {type:"item.completed",item:{type:"agent_message",text:"codex turn two, a progress note"}},
  {type:"item.completed",item:{type:"command_execution",command:"dune test"}},
  {type:"item.completed",item:{type:"agent_message",text:"EXECUTION_RESULT /state/result.json\ncodex turn two final"}}, {type:"turn.completed"},
  {type:"thread.started",thread_id:"t1"}, {type:"turn.started"},
  {type:"item.completed",item:{type:"agent_message",text:"a turn the exec never finished"}}' | fixture_stream lr-codex codex
printf 'EXECUTION_RESULT /state/result.json\ncodex turn two final\n' > "$TMP/want-codex"
expect_exact "a codex stream prints the last agent_message of the last completed turn" 0 "$TMP/want-codex" -- "$FW" log testbox lr-codex --last-result
printf '%s\n' '{"type":"thread.started","thread_id":"t1"}' '{"type":"turn.started"}' '{"type":"turn.failed","error":{"message":"Selected model is at capacity"}}' >> "$ISSUE_WAVE_STATE/workers/lr-codex/stream.jsonl"
expect "...and a latest turn that failed is NO RESULT naming the failure" 1 "^NO RESULT testbox/lr-codex: the latest turn ended turn.failed: Selected model is at capacity$" -- "$FW" log testbox lr-codex --last-result
jq -cn '{type:"thread.started",thread_id:"t2"}, {type:"turn.started"}, {type:"item.completed",item:{type:"agent_message",text:"mid-turn"}}' | fixture_stream lr-codex-none codex
expect "a codex stream with no ended turn is NO RESULT" 1 "^NO RESULT testbox/lr-codex-none: no turn.completed or turn.failed in the stream" -- "$FW" log testbox lr-codex-none --last-result
# gemini: every agy turn ends with one result event; each resume appends one.
jq -cn '
  {event:"init",conversation_id:"g1"}, {event:"result",result:{conversation_id:"g1",status:"SUCCESS",response:"gemini turn one final"}},
  {event:"init",conversation_id:"g1"}, {event:"step_update",step_update:{step_type:"agent_response",state:"ACTIVE",text_delta:"partial"}},
  {event:"result",result:{conversation_id:"g1",status:"SUCCESS",response:"EXECUTION_RESULT /state/result.json\ngemini turn two final"}},
  {event:"init",conversation_id:"g1"}, {event:"step_update",step_update:{step_type:"agent_response",state:"ACTIVE",text_delta:"a turn never finished"}}' | fixture_stream lr-gemini gemini
printf 'EXECUTION_RESULT /state/result.json\ngemini turn two final\n' > "$TMP/want-gemini"
expect_exact "a gemini stream prints the response of the last ended turn" 0 "$TMP/want-gemini" -- "$FW" log testbox lr-gemini --last-result
printf '%s\n' '{"event":"init","conversation_id":"g1"}' '{"event":"result","result":{"conversation_id":"g1","status":"ERROR","response":"","error":"quota exhausted"}}' >> "$ISSUE_WAVE_STATE/workers/lr-gemini/stream.jsonl"
expect "...and a latest turn that ended ERROR is NO RESULT naming it" 1 "^NO RESULT testbox/lr-gemini: the latest turn ended ERROR: quota exhausted$" -- "$FW" log testbox lr-gemini --last-result
jq -cn '{event:"init",conversation_id:"g2"}' | fixture_stream lr-gemini-none gemini
expect "a gemini stream with no result is NO RESULT" 1 "^NO RESULT testbox/lr-gemini-none: no result event in the stream" -- "$FW" log testbox lr-gemini-none --last-result
# #1308: agy concatenates earlier reactive-wakeup agent_response steps into .result.response;
# log --last-result returns only the last non-empty DONE agent_response step when it is a
# line-boundary suffix of .result.response, and falls back fail-closed to .result.response otherwise.
jq -cn '
  {event:"init",conversation_id:"g3"},
  {event:"step_update",step_update:{step_index:1,step_type:"agent_response",state:"DONE",text_delta:"Waiting for `dune fmt` (`task-360`) to finish.\n"}},
  {event:"step_update",step_update:{step_index:2,step_type:"agent_response",state:"DONE"}},
  {event:"step_update",step_update:{step_index:3,step_type:"agent_response",state:"DONE",text_delta:"Codex approved PR #2266 (`8ef3a0f9b`). Waiting for CI.\n"}},
  {event:"step_update",step_update:{step_index:4,step_type:"agent_response",state:"ACTIVE",text_delta:"HANDBACK t2416\n"}},
  {event:"step_update",step_update:{step_index:4,step_type:"agent_response",state:"DONE",text_delta:"Merged /pull/2266.\n"}},
  {event:"step_update",step_update:{step_index:5,step_type:"agent_response",state:"DONE",text_delta:""}},
  {event:"result",result:{conversation_id:"g3",status:"SUCCESS",response:"Waiting for `dune fmt` (`task-360`) to finish.\nCodex approved PR #2266 (`8ef3a0f9b`). Waiting for CI.\nHANDBACK t2416\nMerged /pull/2266.\n"}}' | fixture_stream lr-gemini-steps gemini
printf 'HANDBACK t2416\nMerged /pull/2266.\n\n' > "$TMP/want-gemini-steps"
expect_exact "a multi-step gemini stream prints only the last completed agent_response step" 0 "$TMP/want-gemini-steps" -- "$FW" log testbox lr-gemini-steps --last-result
# Turn isolation: a later turn with no step_update prints its own response, not the earlier turn's step.
jq -cn '{event:"result",result:{conversation_id:"g3",status:"SUCCESS",response:"turn two plain"}}' >> "$ISSUE_WAVE_STATE/workers/lr-gemini-steps/stream.jsonl"
printf 'turn two plain\n' > "$TMP/want-gemini-t2"
expect_exact "...and a later turn without step_updates does not inherit the earlier turn's step" 0 "$TMP/want-gemini-t2" -- "$FW" log testbox lr-gemini-steps --last-result
# An unlisted leading line inside the final agent_response step itself stays intact (attention in wave drive).
jq -cn '
  {event:"init",conversation_id:"g4"},
  {event:"step_update",step_update:{step_index:1,step_type:"agent_response",state:"DONE",text_delta:"Merging PR #2301 via pr-review.sh merge --wait.\n"}},
  {event:"step_update",step_update:{step_index:2,step_type:"agent_response",state:"DONE",text_delta:"Summary before marker.\nHANDBACK t724\n"}},
  {event:"result",result:{conversation_id:"g4",status:"SUCCESS",response:"Merging PR #2301 via pr-review.sh merge --wait.\nSummary before marker.\nHANDBACK t724\n"}}' | fixture_stream lr-gemini-prose gemini
printf 'Summary before marker.\nHANDBACK t724\n\n' > "$TMP/want-gemini-prose"
expect_exact "...while prose inside the final step itself stays intact" 0 "$TMP/want-gemini-prose" -- "$FW" log testbox lr-gemini-prose --last-result
# Fail-closed fallback: if .done is not a line-boundary suffix of .result.response (mid-word suffix
# or trailing uncompleted text), fall back to .result.response whole.
jq -cn '
  {event:"init",conversation_id:"g5"},
  {event:"step_update",step_update:{step_index:1,step_type:"agent_response",state:"DONE",text_delta:"HANDBACK t9"}},
  {event:"result",result:{conversation_id:"g5",status:"SUCCESS",response:"prefixHANDBACK t9"}}' | fixture_stream lr-gemini-midword gemini
printf 'prefixHANDBACK t9\n' > "$TMP/want-gemini-midword"
expect_exact "...and a mid-word suffix falls back fail-closed to result.response" 0 "$TMP/want-gemini-midword" -- "$FW" log testbox lr-gemini-midword --last-result
jq -cn '
  {event:"init",conversation_id:"g6"},
  {event:"step_update",step_update:{step_index:1,step_type:"agent_response",state:"DONE",text_delta:"HANDBACK t9\n"}},
  {event:"step_update",step_update:{step_index:2,step_type:"agent_response",state:"ACTIVE",text_delta:"trailing"}},
  {event:"result",result:{conversation_id:"g6",status:"SUCCESS",response:"HANDBACK t9\ntrailing"}}' | fixture_stream lr-gemini-active gemini
printf 'HANDBACK t9\ntrailing\n' > "$TMP/want-gemini-active"
expect_exact "...and a trailing uncompleted step falls back fail-closed to result.response" 0 "$TMP/want-gemini-active" -- "$FW" log testbox lr-gemini-active --last-result
# Fail-closed marker guard: if any earlier step contains a line starting with a wavedrive marker
# token (e.g. REVIEW_REQUEST or EXECUTION_RESULT), print result.response whole so classify sees both.
jq -cn '
  {event:"init",conversation_id:"g7"},
  {event:"step_update",step_update:{step_index:1,step_type:"agent_response",state:"DONE",text_delta:"REVIEW_REQUEST 17 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n"}},
  {event:"step_update",step_update:{step_index:2,step_type:"agent_response",state:"DONE",text_delta:"HANDBACK t89\nMerged /pull/17.\n"}},
  {event:"result",result:{conversation_id:"g7",status:"SUCCESS",response:"REVIEW_REQUEST 17 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nHANDBACK t89\nMerged /pull/17.\n"}}' | fixture_stream lr-gemini-marker-prefix gemini
printf 'REVIEW_REQUEST 17 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nHANDBACK t89\nMerged /pull/17.\n\n' > "$TMP/want-gemini-marker-prefix"
expect_exact "...and a marker in an earlier step falls back to result.response whole" 0 "$TMP/want-gemini-marker-prefix" -- "$FW" log testbox lr-gemini-marker-prefix --last-result
jq -cn '
  {event:"init",conversation_id:"g8"},
  {event:"step_update",step_update:{step_index:1,step_type:"agent_response",state:"DONE",text_delta:"EXECUTION_RESULT {\"request_id\":\"r1\",\"run\":\"/r\",\"exit\":0,\"observed_sha\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"}\n"}},
  {event:"step_update",step_update:{step_index:2,step_type:"agent_response",state:"DONE",text_delta:"HANDBACK t89\nMerged /pull/17.\n"}},
  {event:"result",result:{conversation_id:"g8",status:"SUCCESS",response:"EXECUTION_RESULT {\"request_id\":\"r1\",\"run\":\"/r\",\"exit\":0,\"observed_sha\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"}\nHANDBACK t89\nMerged /pull/17.\n"}}' | fixture_stream lr-gemini-result-prefix gemini
printf 'EXECUTION_RESULT {"request_id":"r1","run":"/r","exit":0,"observed_sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}\nHANDBACK t89\nMerged /pull/17.\n\n' > "$TMP/want-gemini-result-prefix"
expect_exact "...and an EXECUTION_RESULT in an earlier step also falls back whole" 0 "$TMP/want-gemini-result-prefix" -- "$FW" log testbox lr-gemini-result-prefix --last-result
# #1381: the guard reads earlier steps with wavedrive.marker_lines' fence forms. A marker inside a
# fence that closes there is an example, so the hand-back keeps its first line; one after a
# backtick info string holding a backtick, or under a four-space indent, stays live; and a fence
# still open where the earlier steps end keeps the response whole, marker or not, since the final
# step is inside it. gemini_split <name> final|whole <earlier> <final>, the two steps
# as JSON strings: one turn of two DONE steps, and $TMP/want-<name>, what --last-result prints.
gemini_split() {
  jq -cn --argjson a "$3" --argjson b "$4" '
    {event:"init",conversation_id:"g9"},
    {event:"step_update",step_update:{step_index:1,step_type:"agent_response",state:"DONE",text_delta:$a}},
    {event:"step_update",step_update:{step_index:2,step_type:"agent_response",state:"DONE",text_delta:$b}},
    {event:"result",result:{conversation_id:"g9",status:"SUCCESS",response:($a + $b)}}' | fixture_stream "$1" gemini
  if [ "$2" = final ]; then jq -rn --argjson b "$4" '$b'; else jq -rn --argjson a "$3" --argjson b "$4" '$a + $b'; fi > "$TMP/want-$1"
}
handback='"HANDBACK t89\nMerged /pull/17.\n"'
gemini_split lr-gemini-fence-back final '"Progress. The request will read:\n```text\nEXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n````\n"' "$handback"
expect_exact "...but a marker in an earlier, closed backtick fence is an example: the hand-back keeps its first line" 0 "$TMP/want-lr-gemini-fence-back" -- "$FW" log testbox lr-gemini-fence-back --last-result
gemini_split lr-gemini-fence-tilde final '"Progress.\n  ~~~~ the `ask` line\nREVIEW_REQUEST 17 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n~~~~~ \r\n"' "$handback"
expect_exact "...and so is one in a closed tilde fence whose info holds a backtick" 0 "$TMP/want-lr-gemini-fence-tilde" -- "$FW" log testbox lr-gemini-fence-tilde --last-result
gemini_split lr-gemini-fence-open whole '"Progress.\n```\nREVIEW_REQUEST 17 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n"' "$handback"
expect_exact "...while one in a fence still open where the earlier steps end stays live" 0 "$TMP/want-lr-gemini-fence-open" -- "$FW" log testbox lr-gemini-fence-open --last-result
gemini_split lr-gemini-fence-split whole '"The hand-back will read:\n```\n"' '"HANDBACK t89\nMerged /pull/17.\n```\n"'
expect_exact "...and a fence open across the split keeps it whole with no marker before it (the final step is the example)" 0 "$TMP/want-lr-gemini-fence-split" -- "$FW" log testbox lr-gemini-fence-split --last-result
gemini_split lr-gemini-fence-split2 whole '"Asked:\n```\nEXECUTION_REQUEST\n```\nThe hand-back will read:\n```\n"' '"HANDBACK t89\nMerged /pull/17.\n```\n"'
expect_exact "...even after a closed fenced example" 0 "$TMP/want-lr-gemini-fence-split2" -- "$FW" log testbox lr-gemini-fence-split2 --last-result
gemini_split lr-gemini-fence-info whole '"Progress.\n``` see `x`\nEXECUTION_RESULT {}\n```\n"' "$handback"
expect_exact "...as does one after a backtick info string holding a backtick (no fence)" 0 "$TMP/want-lr-gemini-fence-info" -- "$FW" log testbox lr-gemini-fence-info --last-result
gemini_split lr-gemini-fence-indent whole '"Progress.\n    ```\nREVIEW_REQUEST 17 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n    ```\n"' "$handback"
expect_exact "...and one under a four-space indent (indented code, not a fence)" 0 "$TMP/want-lr-gemini-fence-indent" -- "$FW" log testbox lr-gemini-fence-indent --last-result
# #1735: a coordinator handoff (handoff.HANDOFF_TOKENS) is guarded like a marker, in either step
# order beside a plan, while one only quoted in an earlier step leaves the plan alone.
plan='"PLAN_READY\n## Approach\nA.\nEND_PLAN_READY\n"'
gemini_split lr-gemini-escalate-first whole '"PLAN_ESCALATION A or B? I recommend A.\n"' "$plan"
expect_exact "...and a PLAN_ESCALATION in an earlier step keeps the plan's response whole" 0 "$TMP/want-lr-gemini-escalate-first" -- "$FW" log testbox lr-gemini-escalate-first --last-result
gemini_split lr-gemini-escalate-last whole "$plan" '"PLAN_ESCALATION A or B? I recommend A.\n"'
expect_exact "...as does a plan in an earlier step before the escalation" 0 "$TMP/want-lr-gemini-escalate-last" -- "$FW" log testbox lr-gemini-escalate-last --last-result
gemini_split lr-gemini-escalate-quoted final '"Waiting.\n> PLAN_ESCALATION was not needed.\n"' "$plan"
expect_exact "...while a quoted one leaves the plan's step alone" 0 "$TMP/want-lr-gemini-escalate-quoted" -- "$FW" log testbox lr-gemini-escalate-quoted --last-result
gemini_split lr-gemini-token-word final '"PENDING_TTL is unchanged.\n"' "$handback"
expect_exact "...and a token is a whole word: an identifier starting with one leaves the hand-back's step alone" 0 "$TMP/want-lr-gemini-token-word" -- "$FW" log testbox lr-gemini-token-word --last-result
}

section "halt" && {
need_lease
wave_halt="$(lease_dir example/project)/HALT"
mkdir -p "$wave_halt"
expect "halt refuses an unread existing marker before writing" 1 "HALT FAILED: cannot read" -- "$FW" halt "unwritable"
rmdir "$wave_halt"
expect "native gate accepts the lease holder" 0 "" -- "$FW" gate --target-repo example/project
expect "native gate refuses a coordinator with no lease" 1 "you hold no coordinator lease" -- "${B[@]}" gate --target-repo example/project
expect "native gate rejects unknown flags" 2 "gate: expected" -- "$FW" gate --target-repo example/project --oops
expect "halted reports open" 0 "launches open" -- "$FW" halted
expect "halt records the reason" 0 "HALTED: launches refused" -- "$FW" halt "master red at abc123, owner: coordinator"
expect "halted reports the reason, exit 1" 1 "HALTED .*master red at abc123" -- "$FW" halted
expect "native gate refuses while halted" 1 "launches halted" -- "$FW" gate --target-repo example/project
expect "native triage gate allows the holder during halt" 0 "" -- "$FW" gate --target-repo example/project --force
expect "native triage gate still refuses a non-holder" 1 "you hold no coordinator lease" -- "${B[@]}" gate --target-repo example/project --force
expect "launch refuses while halted" 1 "LAUNCH REFUSED testbox/h1: launches halted -- .*master red" -- "$FW" launch testbox h1 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
expect "--force launches anyway (the triage worker)" 0 "LAUNCHED testbox/h1" -- "$FW" launch testbox h1 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --force
settle h1
# ludics#1476: wave launch's triage owner (--triage-halt, with its appointment's standing payload as
# wave prep writes one) passes its own halt and no other, and its reservation meets the one-owner rule.
hid=$(halt_id)
tri_req() { # <request id> <worker> <halt id> -> a triage owner's standing payload for testbox
  jq -n --arg id "$1" --arg w "$2" --arg h "$3" '{request_id:$id, wave:"w", worker:$w, transport:"cli", purpose:"fixture",
    agent_host:"testbox", execution_host:"testbox", repository:"example/project", requested_revision:"origin/master",
    kind:"correctness", standing:true, triage_reason:"owner of red abc123", triage_boxes:["testbox"], triage_halt:$h}' > "$TMP/$1.json"
  printf '%s\n' "$TMP/$1.json"
}
tri_launch() { # <worker> <halt id> [launch args...]: a pinned launch of <worker> with its appointment's payload
  local w="$1" h="$2"; shift 2
  env FLEET_BOXES=testbox "$FW" launch testbox "$w" --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" \
    --force --allow-red-base "owner of red abc123" --triage-halt "$h" --standing "$(tri_req "$w-iterate" "$w" "$h")" "$@"
}
expect "a triage owner's launch passes the halt it was appointed under" 0 "LAUNCHED testbox/h1t" -- tri_launch h1t "$hid"
settle h1t
expect "...and while its record stands a second appointee under that halt is refused at its reservation" 1 \
  "the halt's triage has one owner, so worker h1v is refused" -- tri_launch h1v "$hid"
[ ! -e "$ISSUE_WAVE_STATE/workers/h1v" ] && ok "...starting no worker" || ko "a second appointee started"
expect "...and one appointed under another halt is refused" 1 \
  "LAUNCH REFUSED testbox/h1u: launches halted, and the triage was appointed under halt h0, not this one" -- tri_launch h1u h0
expect "a pinned launch needs its appointment's standing payload" 2 "triage owner's, with --force --allow-red-base <reason> and its --standing payload" -- \
  "$FW" launch testbox h1w --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" --force --allow-red-base x --triage-halt "$hid"
expect "...naming that worker" 2 "a --standing payload of this worker's appointment" -- \
  env FLEET_BOXES=testbox "$FW" launch testbox h1w --target-repo example/project --kind claude --brief "$brief" --cwd "$proj" \
    --force --allow-red-base "owner of red abc123" --triage-halt "$hid" --standing "$TMP/h1t-iterate.json"
fixture_done h1t-iterate
expect "a native triage owner's gate admits its red base under its own halt" 0 "BASE TRIAGE OVERRIDE: example/project default branch: owner" -- \
  env SHIM_BASE_RC=1 "$FW" gate --target-repo example/project --force --allow-red-base owner --triage-halt "$hid"
expect "...and refuses under another halt" 1 "GATE REFUSED native-worker: launches halted, and the triage was appointed under halt h0" -- \
  env SHIM_BASE_RC=1 "$FW" gate --target-repo example/project --force --allow-red-base owner --triage-halt h0
expect "--triage-halt is only a triage owner's, beside --force --allow-red-base" 2 "is a triage owner's" -- \
  "$FW" gate --target-repo example/project --force --triage-halt "$hid"
expect "resume-launches clears it" 0 "RESUMED launches" -- "$FW" resume-launches
expect "once the owner's halt has ended its gate reads a red base as any gate does" 1 "the triage's halt $hid no longer stands" -- \
  env SHIM_BASE_RC=1 "$FW" gate --target-repo example/project --force --allow-red-base owner --triage-halt "$hid"
grep -q "dispatch blocked" <<<"$out" && ok "...refusing it" || ko "an ended triage's red base: $out"
expect "launch works again" 0 "LAUNCHED testbox/h2" -- "$FW" launch testbox h2 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
settle h2
"$FW" halt "adopted mid-halt" >/dev/null
"${B[@]}" claim --take --repos example/project >/dev/null
expect "a coordinator adopting the lease inherits the halt" 1 "LAUNCH REFUSED testbox/h3: launches halted -- .*adopted mid-halt" -- \
  "${B[@]}" launch testbox h3 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
expect "...and reads it with halted" 1 "HALTED .*adopted mid-halt" -- "${B[@]}" halted
"$FW" claim --take --repos example/project >/dev/null; "$FW" resume-launches >/dev/null
expect "halt needs a reason" 2 "halt: give the reason" -- "$FW" halt
expect "resume-launches with no halt says so, exit 0" 0 "^launches were not halted$" -- "$FW" resume-launches
# A marker written before halts carried an identity (1b80779): its first line stays the halt's
# generation -- the registry binds a triage reservation to it -- and a later halt appends an update.
printf '2026-09-01T00:00:00Z legacy reason with no identity\n' > "$ISSUE_WAVE_STATE/HALT"
expect "a halt over a legacy marker keeps it, appending the update" 0 "^HALTED fleet-wide: launches refused until resume-launches -- newer reason$" -- "$FW" halt --fleet "newer reason"
[ "$(head -n 1 "$ISSUE_WAVE_STATE/HALT")" = "2026-09-01T00:00:00Z legacy reason with no identity" ] &&
  grep -Eq '^update [0-9T:-]+Z newer reason$' "$ISSUE_WAVE_STATE/HALT" && ok "...first line kept, update appended" || ko "legacy marker rewritten: $(cat "$ISSUE_WAVE_STATE/HALT")"
"$FW" resume-launches --fleet >/dev/null
# A halt's identity outlives a re-halt (the generation the registry binds triage to).
"$FW" halt "first reason" >/dev/null
first_id=$(sed -n '1s/^[^ ]* id=\([^ ]*\) .*/\1/p' "$wave_halt")
"$FW" halt "second reason" >/dev/null
[ -n "$first_id" ] && grep -q "^[^ ]* id=$first_id second reason$" "$wave_halt" && ok "a re-halt keeps the halt's identity, with the new reason" || ko "re-halt identity: $(cat "$wave_halt")"
"$FW" resume-launches >/dev/null
# Two waves (ludics#1429): each launches only into its own repositories; a wave's halt stops that
# wave alone, and the fleet-wide halt stops both. The base shim knows example/project alone, so the
# second coordinator holds it here and this one holds example/other.
"$FW" release >/dev/null; "$FW" claim --repos example/other >/dev/null; "${B[@]}" claim --repos example/project >/dev/null
expect "the gate refuses a target another lease holds, naming the holder" 1 \
  "GATE REFUSED native-worker: example/project is in the lease of .* \[example/project\] -- adopt that lease" -- "$FW" gate --target-repo Example/Project
expect "...and a target no lease holds, naming the claim that adds it" 1 \
  "GATE REFUSED native-worker: example/free is not in your lease \[example/other\] -- add it with .fleet-worker.sh claim --repos example/free." -- "$FW" gate --target-repo example/free
expect "...and so does launch" 1 "LAUNCH REFUSED testbox/h4: example/project is in the lease of" -- \
  "$FW" launch testbox h4 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
expect "......the lease standing: a refused target is no lost lease" 1 "example/project is in the lease of" -- "$FW" --lease-status gate --target-repo example/project
expect "the other wave's gate passes on its own repository" 0 "" -- "${B[@]}" gate --target-repo example/project
expect "...and it launches onto the box the two waves share" 0 "LAUNCHED testbox/h5" -- \
  "${B[@]}" launch testbox h5 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
ISSUE_WAVE_STATE="$TMP/state-b" within h5 "${B[@]}" attach testbox h5 --interval 1 >/dev/null 2>&1; "${B[@]}" close testbox h5 >/dev/null 2>&1
"$FW" halt "other red at abc1234" >/dev/null
expect "a wave's halt refuses its own gate" 1 "GATE REFUSED native-worker: launches halted -- .*other red" -- "$FW" gate --target-repo example/other
expect "...and leaves the other wave launching" 0 "" -- "${B[@]}" gate --target-repo example/project
expect "......which reads launches open" 0 "^launches open$" -- "${B[@]}" halted
expect "......and lifts no halt that is not its own" 0 "^launches were not halted$" -- "${B[@]}" resume-launches
expect "the fleet-wide halt, set by any holder, stops the other wave" 0 "^HALTED fleet-wide: launches refused" -- "$FW" halt --fleet "anchor disk full"
expect "...at its gate" 1 "GATE REFUSED native-worker: launches halted fleet-wide -- .*anchor disk full" -- "${B[@]}" gate --target-repo example/project
expect "...and is the halt the halted wave reads too" 1 "^HALTED fleet-wide .*anchor disk full" -- "$FW" halted
expect "lifting a wave's halt says the fleet-wide one still stands" 0 "^the fleet-wide halt still stands: .*anchor disk full" -- "$FW" resume-launches
expect "status --json shows the fleet-wide halt and each lease" 0 '^{"version": 2, ' -- env -u FLEET_COORDINATOR "$FW" status --json
[ "$(jq -r '.halt | test("anchor disk full")' <<<"$out")" = true ] && [ "$(jq -c '.leases | map(.repositories) | sort' <<<"$out")" = '[["example/other"],["example/project"]]' ] &&
  ok "...the two leases with their sets" || ko "status --json: $(jq -c '{halt, leases}' <<<"$out")"
expect "any holder lifts the fleet-wide halt" 0 "^RESUMED launches (was: .*anchor disk full)$" -- "${B[@]}" resume-launches --fleet
expect "...and the other wave launches again" 0 "" -- "${B[@]}" gate --target-repo example/project
"${B[@]}" release >/dev/null; "$FW" release >/dev/null; need_lease
# The gate reads the lease and halt again AFTER the base read, which can take minutes: a halt
# recorded meanwhile refuses the dispatch it would otherwise have green-lit.
expect "a halt recorded during the gate's base read refuses the gate" 1 "GATE REFUSED native-worker: launches halted -- .*halted mid-read" -- \
  env SHIM_BASE_HALT="halted mid-read" "$FW" gate --target-repo example/project
"$FW" resume-launches >/dev/null
expect "the gate's --allow-red-base needs a reason" 2 "requires a triage reason" -- "$FW" gate --target-repo example/project --force --allow-red-base " "
expect "the gate refuses a base branch that reads as an option" 2 "base gate: invalid --base-branch" -- "$FW" gate --target-repo example/project --base-branch -x
expect "the gate refuses a malformed repository" 2 "base gate: --target-repo <owner/repo> required" -- "$FW" gate --target-repo 'not a repo'
for verb in halt resume-launches halted gate; do
  case "$verb" in
    halt) want="^HALT UNREACHABLE far-anchor$"; args=(halt "a reason") ;;
    resume-launches) want="^RESUME-LAUNCHES UNREACHABLE far-anchor$"; args=(resume-launches) ;;
    halted) want="^HALTED? UNREACHABLE far-anchor$"; args=(halted) ;;
    gate) want="^GATE REFUSED native-worker: anchor far-anchor unreachable"; args=(gate --target-repo example/project) ;;
  esac
  expect "$verb against an anchor that does not answer is unreachable" 4 "$want" -- env FLEET_ANCHOR=far-anchor "$FW" "${args[@]}"
done
}

section "board" && {
# The wave board as structured data (ludics-lite#619): the cell texts that broke `sed` on a markdown
# board travel through the command line, the far side's bash -s and the shipped store unchanged.
need_lease
hostile='a|b (c) #d /e `f` $(touch "$TMP/pwned") '"'q'"' "dq" s/x/y/g \ & <br>'
expect "a writer refuses a wave with no board" 1 "^BOARD REFUSED: no board for wave bw on the anchor (start it with set or note --create; no write starts one without it, so a misspelt wave name starts no second board)$" -- \
  "$FW" board set bw "ll#1" state=x
expect "log never starts a board" 1 "^BOARD REFUSED: no board for wave bw on the anchor" -- "$FW" board log bw x
expect "...and takes no --create" 2 "board log: takes no --create" -- "$FW" board log --create bw x
expect "set --create starts the board" 0 '^BOARD SET bw: "ll#1" state pr$' -- "$FW" board set --create --new-row bw "ll#1" "state=$hostile" pr=
expect "a note takes any text" 0 "^BOARD NOTE bw: base scope$" -- "$FW" board note bw base=abc "scope=$hostile"
expect "a log line is appended" 0 "^BOARD LOG bw: line 1 at " -- "$FW" board log bw "$hostile"
expect "a task name takes the same text" 0 "^BOARD SET bw: " -- "$FW" board set --new-row bw "$hostile" "pr=#12 (draft)"
"$FW" board show bw --json > "$TMP/board.json"
got=$(jq -r '[.tasks[0].task, .tasks[0].fields.state, .notes.scope, .log[0].text, .tasks[1].task, .tasks[1].fields.pr] | join("\n")' "$TMP/board.json")
want=$(printf '%s\n' "ll#1" "$hostile" "$hostile" "$hostile" "$hostile" "#12 (draft)")
[ "$got" = "$want" ] && ok "every field round-trips byte for byte" || ko "round trip: got [$got] want [$want]"
[ ! -e "$TMP/pwned" ] && ok "...and nothing in it ran" || ko "a value was run as a command"
[ "$(jq -r '.log[0].by' "$TMP/board.json")" = test-coordinator ] && ok "a log line names its coordinator" || ko "log by: $(jq -c '.log[0]' "$TMP/board.json")"
expect "show renders the markdown view, the pipe escaped" 0 '^| ll#1 | a\\|b (c) #d /e `f` ' -- "$FW" board show bw
grep -q '^| task | state | pr | interventions | routine_answers | relaunches |$' <<<"$out" && grep -q '^## Log$' <<<"$out" && ok "...with the table header and the log" || ko "view: $out"
expect "another coordinator reads the board without the lease" 0 "^# Board: bw$" -- "${B[@]}" board show bw
expect "...and without any identity" 0 "^# Board: bw$" -- env -u FLEET_COORDINATOR "$FW" board show bw
expect "...but cannot write it" 1 "BOARD REFUSED fleet: you hold no coordinator lease" -- "${B[@]}" board log bw "not mine"
expect "a writer needs an identity" 2 "no coordinator identity" -- env -u FLEET_COORDINATOR "$FW" board log bw x
mkdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
expect "a writer waits for the lease lock and fails after the bound" 1 "BOARD FAILED: lease lock" -- env FLEET_LOCK_WAIT=1 "$FW" board log bw x
rmdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
[ "$(jq '.log | length' "$ISSUE_WAVE_STATE/boards/bw.json")" = 1 ] && ok "no refused write reached the board" || ko "board after refusals: $(cat "$ISSUE_WAVE_STATE/boards/bw.json")"
expect "a key outside the grammar is refused by the store" 1 "^BOARD REFUSED: a key must be" -- "$FW" board set bw t "bad key=1"
expect "a field without = is a usage error" 2 "board set: expected <key>=<value>" -- "$FW" board set bw t novalue
expect "show of a wave with no board refuses with its own exit, 5" 5 "^BOARD REFUSED: no board for wave none on the anchor$" -- "$FW" board show none
expect "...but a state root that is no directory is a plain refusal, never no board" 1 "is not a directory$" -- \
  env FLEET_ANCHOR_STATE="$TMP/no-such-state" "$FW" board show none
expect "an unknown board action is a usage error" 2 "board: expected set, spawned, note, log, show, check, times, takeover, close or tally" -- "$FW" board edit bw
# board times (ludics#2055), the close-out's times, over the log a real slot batch leaves.
T=(env FLEET_BOXES=testbox FLEET_SLOT_STATE="$TMP/times slots" "$FW")
"$FW" board set --create --new-row btimes t1 state=dropped >/dev/null
"$FW" board set --new-row btimes t2 state=launched agent_host=testbox worktree="$TMP/times wt" >/dev/null
expect "board times names a box with no batch log, and gives it no idle figure" 3 "^INCOMPLETE: no batch log on testbox (.*/times slots/testbox/batches.jsonl)" -- "${T[@]}" board times btimes
grep -q "^idle slots, testbox: not known$" <<<"$out" && ok "...so its idle time is not known" || ko "times: $out"
mkdir "$TMP/times wt"; (cd "$TMP/times wt" && "${T[@]}" execution slot --cpu -- true >/dev/null 2>&1)
expect "...counts the wave's batch once one is logged, with no identity" 3 "^slot waiting: 1 batches logged, " -- env -u FLEET_COORDINATOR "${T[@]}" board times btimes
grep -q "^idle slots, testbox: .* slot-hours (" <<<"$out" && grep -q "^INCOMPLETE: still open: t2 (active)$" <<<"$out" && ok "...with the box's idle slots, and the task still open" || ko "times: $out"
rm -f "$ISSUE_WAVE_STATE/boards/btimes.json"
# The schedule (ludics#2055), the board store's other document, driven by a coordinator with no lease:
# state-b's holds none. Its keeper, not a lease, says who writes.
expect "a schedule nobody started has its own exit, 5" 5 "^SCHEDULE REFUSED: no schedule on the anchor$" -- "${B[@]}" schedule show
expect "...and set does not start it" 1 "^SCHEDULE REFUSED: no schedule on the anchor (schedule take starts it)$" -- "${B[@]}" schedule set next_pause=none
expect "take starts it with no lease" 0 "^SCHEDULE TAKEN by .*/test-coordinator (started)$" -- "${B[@]}" schedule take
expect "...and its keeper adds a project" 0 "^SCHEDULE SET ludics: state wave shares planned_at$" -- \
  env FLEET_BOXES=testbox "${B[@]}" schedule set --new-project ludics state=running wave=w1 shares=testbox=1 planned_at=now
expect "...and sets the schedule's own dates" 0 "^SCHEDULE SET: last_sweep_at next_pause$" -- \
  "${B[@]}" schedule set last_sweep_at=2026-12-20T05:00:00Z next_pause=2999-01-06
expect "a share on a box outside the roster is refused" 1 "^SCHEDULE REFUSED: shares name nobox, which is not in FLEET_BOXES" -- "${B[@]}" schedule set ludics shares=nobox=1
expect "show needs no identity" 0 "^| ludics | running | w1 | testbox=1 | 20" -- env -u FLEET_COORDINATOR "$FW" schedule show
got=$("${B[@]}" schedule show --json | jq -c '[.schedule, .next_pause, .last_sweep_at, .projects.ludics.shares]')
[ "$got" = '[1,"2999-01-06","2026-12-20T05:00:00Z",{"testbox":1}]' ] && ok "...and --json prints the document" || ko "schedule: $got"
expect "a session that is not the keeper cannot write it" 1 "^SCHEDULE REFUSED: the schedule is kept by .*/test-coordinator since .*, not by .*/other-coordinator" -- \
  env FLEET_COORDINATOR=other-coordinator "$FW" schedule set ludics state=held
expect "another session takes it over" 0 "^SCHEDULE TAKEN by .*/other-coordinator -- was .*/test-coordinator since " -- env FLEET_COORDINATOR=other-coordinator "$FW" schedule take
expect "...and the one it replaced is told at its next write" 1 "^SCHEDULE REFUSED: the schedule is kept by .*/other-coordinator" -- "${B[@]}" schedule set ludics state=held
expect "a schedule's writer needs an identity" 2 "no coordinator identity" -- env -u FLEET_COORDINATOR "$FW" schedule take
expect "keeping the schedule writes no board" 1 "BOARD REFUSED fleet: you hold no coordinator lease" -- env ISSUE_WAVE_STATE="$TMP/state-b" FLEET_ANCHOR_STATE="$ISSUE_WAVE_STATE" FLEET_COORDINATOR=other-coordinator "$FW" board log bw x
mkdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
expect "a schedule write waits for the anchor's lock and fails after the bound" 1 "SCHEDULE FAILED: lease lock" -- env FLEET_LOCK_WAIT=1 "${B[@]}" schedule take
expect "...while show reads past it" 0 "^# Schedule$" -- "${B[@]}" schedule show
rmdir "$ISSUE_WAVE_STATE/COORDINATOR.lock"
expect "a schedule on an anchor that does not answer is unreachable" 4 "^SCHEDULE UNREACHABLE far-anchor$" -- env FLEET_ANCHOR=far-anchor "$FW" schedule show
rm -f "$ISSUE_WAVE_STATE/schedule.json"
# board tally (ludics#1214): a native worker's message, counted on its row by its first line.
[ "$(jq -r '.tasks[0].fields | "\(.interventions) \(.routine_answers) \(.relaunches)"' "$ISSUE_WAVE_STATE/boards/bw.json")" = "0 0 0" ] &&
  ok "a row starts its three counters at 0" || ko "row: $(jq -c '.tasks[0].fields' "$ISSUE_WAVE_STATE/boards/bw.json")"
printf 'EXECUTION_ASSIGNED bw-r1\ncommand: true\n' > "$TMP/assigned.md"
printf 'Your plan misses #1210: read it, then go on.\n' > "$TMP/followup.md"
expect "board tally counts a protocol answer in routine_answers" 0 '^BOARD TALLY bw: "ll#1" routine_answers=1$' -- "$FW" board tally bw "ll#1" --message "$TMP/assigned.md"
expect "...anything else in interventions, with a log line" 0 '^BOARD TALLY bw: "ll#1" interventions=1$' -- "$FW" board tally bw "ll#1" --message "$TMP/followup.md"
[ "$(jq -r '.log[-1].text' "$ISSUE_WAVE_STATE/boards/bw.json")" = 'll#1 interventions=1: message "Your plan misses #1210: read it, then go on."' ] &&
  ok "...the log line names the message" || ko "log: $(jq -c '.log[-1]' "$ISSUE_WAVE_STATE/boards/bw.json")"
expect "...a task with no row refuses, naming the nearest" 1 'no task "ll#2" on the board of bw; the nearest is "ll#1"; nothing counted' -- \
  "$FW" board tally bw "ll#2" --message "$TMP/followup.md"
expect "...another coordinator cannot tally" 1 "BOARD REFUSED fleet: you hold no coordinator lease" -- "${B[@]}" board tally bw "ll#1" --message "$TMP/followup.md"
expect "...and a message that is no readable file is a usage error" 2 "board tally: --message <readable file>" -- "$FW" board tally bw "ll#1" --message "$TMP/no-such.md"
cp "$TMP/followup.md" "$TMP/followup-a.md"; cp "$TMP/followup.md" "$TMP/followup-b.md"
"$FW" board tally bw "ll#1" --message "$TMP/followup-a.md" >/dev/null & t1=$!
"$FW" board tally bw "ll#1" --message "$TMP/followup-b.md" >/dev/null & t2=$!
wait "$t1"; r1=$?; wait "$t2"; r2=$?
[ "$r1 $r2 $(jq -r '.tasks[0].fields.interventions' "$ISSUE_WAVE_STATE/boards/bw.json")" = "0 0 3" ] &&
  ok "two tallies at once both count: the store increments under the lock" || ko "concurrent: $r1 $r2 $(jq -c '.tasks[0].fields' "$ISSUE_WAVE_STATE/boards/bw.json")"
# ludics#1342: --turn-id makes a replayed board tally a no-op that answers as the first did,
# while a new ID counts one and conflicting facts refuse.
expect "a keyed routine board tally counts once" 0 '^BOARD TALLY bw: "ll#1" routine_answers=2$' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/assigned.md" --turn-id bw-ll1-1
bwbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")
expect "replaying the same turn_id answers as the first did without counting again" 0 '^BOARD TALLY bw: "ll#1" routine_answers=2$' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/assigned.md" --turn-id bw-ll1-1
[ "$bwbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")" ] &&
  ok "...the routine replay writes nothing and keeps routine_answers at 2" || ko "bw routine replay: $(cat "$ISSUE_WAVE_STATE/boards/bw.json")"
expect "a keyed intervention accepts --turn-id before --message" 0 '^BOARD TALLY bw: "ll#1" interventions=4$' -- \
  "$FW" board tally bw "ll#1" --turn-id bw-ll1-2 --message "$TMP/followup.md"
bwbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")
expect "replaying the keyed intervention writes nothing and appends no second log line" 0 '^BOARD TALLY bw: "ll#1" interventions=4$' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/followup.md" --turn-id bw-ll1-2
[ "$bwbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")" ] &&
  ok "...the intervention replay writes nothing" || ko "bw intervention replay: $(cat "$ISSUE_WAVE_STATE/boards/bw.json")"
expect "a distinct turn_id with the same message counts one more" 0 '^BOARD TALLY bw: "ll#1" interventions=5$' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/followup.md" --turn-id bw-ll1-3
bwbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")
expect "a late replay of an earlier turn_id still answers as its first call did" 0 '^BOARD TALLY bw: "ll#1" interventions=4$' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/followup.md" --turn-id bw-ll1-2
printf 'Your plan misses #1210: read it, then go on.\nSecond line differs.\n' > "$TMP/followup2.md"
expect "reusing a turn_id for a different message counter is refused" 1 '^BOARD REFUSED: turn_id "bw-ll1-2" is already recorded' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/assigned.md" --turn-id bw-ll1-2
expect "reusing a turn_id for the same first line with a different body is refused" 1 '^BOARD REFUSED: turn_id "bw-ll1-2" is already recorded' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/followup2.md" --turn-id bw-ll1-2
[ "$bwbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")" ] &&
  ok "...replays and conflicts leave the board untouched" || ko "bw conflict: $(cat "$ISSUE_WAVE_STATE/boards/bw.json")"
expect "a turn_id outside the grammar is a usage error" 2 'board tally: --turn-id must be' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/followup.md" --turn-id bad/id
# Without --turn-id the turn's ID is the message file's name (tally.py, THE TURN'S ID): one file counts once.
bwbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")
expect "an unkeyed tally of a file already counted answers as its first call did" 0 '^BOARD TALLY bw: "ll#1" interventions=1$' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/followup.md"
mkdir "$TMP/tally-other" && cp "$TMP/followup2.md" "$TMP/tally-other/followup.md"
expect "...a file of that name holding another message is refused" 1 '^BOARD REFUSED: turn_id "followup.md" is already recorded' -- \
  "$FW" board tally bw "ll#1" --message "$TMP/tally-other/followup.md"
cp "$TMP/followup.md" "$TMP/follow up.md"
expect "...and a file name that is no turn id is a usage error naming --turn-id" 2 "board tally: the message file's name 'follow up.md' is no turn id .*pass --turn-id <id>" -- \
  "$FW" board tally bw "ll#1" --message "$TMP/follow up.md"
[ "$bwbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/bw.json")" ] &&
  ok "...none of the three writes the board" || ko "bw unkeyed replay: $(cat "$ISSUE_WAVE_STATE/boards/bw.json")"
# A row's state grammar (ludics#810): set warns on status= and on a state with no state word, and writes
# both as given; check, a read, exits 3 listing each row not done and 0 when every row is.
expect "set warns on status=, and writes it" 0 "^BOARD WARNING: task \"ck-1\": a row's state is its state key, not status; written as given$" -- \
  "$FW" board set --create --new-row ck ck-1 status=launched
expect "...and on a state with no state word" 0 '^BOARD WARNING: task "ck-1": state="spawned" starts with no state word' -- \
  "$FW" board set ck ck-1 state=spawned
expect "check lists each row not done and exits 3, without the lease or any identity" 3 '^- "ck-1": state="spawned" (no state word' -- \
  env -u FLEET_COORDINATOR "${B[@]}" board check ck
[ "$(jq -r '.tasks[0].fields | "\(.status) \(.state)"' "$ISSUE_WAVE_STATE/boards/ck.json")" = "launched spawned" ] &&
  ok "...each written as given" || ko "ck board: $(cat "$ISSUE_WAVE_STATE/boards/ck.json")"
setup_step "could not write ck-1's state (setup)" "$FW" board set ck ck-1 "state=merged #1"
expect "...and 0 once every row is done" 0 "^BOARD CHECK ck: 1 rows, 1 done, 0 not done$" -- "$FW" board check ck
# THE LAUNCH STAMP (boardstore.py): the shipped store times a row's first state=launched, wave
# launch's and a native coordinator's alike, and keeps that stamp; status=launched is no state.
[ "$(jq -r '.tasks[0].fields.launched_at // "none"' "$ISSUE_WAVE_STATE/boards/ck.json")" = none ] &&
  ok "status=launched stamps no launched_at" || ko "ck board: $(cat "$ISSUE_WAVE_STATE/boards/ck.json")"
setup_step "could not prepare the ls-1 row (setup)" "$FW" board set --create --new-row ls ls-1 state=pending tier=D2
setup_step "could not launch the ls-1 row (setup)" "$FW" board set ls ls-1 agent=a1 state=launched
stamp=$(jq -r '.tasks[0].fields.launched_at' "$ISSUE_WAVE_STATE/boards/ls.json")
grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$' <<<"$stamp" &&
  [ "$(jq -r '.tasks[0] | "\(.fields.tier) \(.fields | keys_unsorted | last)"' "$ISSUE_WAVE_STATE/boards/ls.json")" = "D2 launched_at" ] &&
  ok "state=launched stamps launched_at at the row's end, beside its tier" || ko "ls board: $(cat "$ISSUE_WAVE_STATE/boards/ls.json")"
setup_step "could not set ls-1's launched_at (setup)" "$FW" board set ls ls-1 launched_at=2000-01-01T00:00:00Z
setup_step "could not relaunch the ls-1 row (setup)" "$FW" board set ls ls-1 "state=launched again"
[ "$(jq -r '.tasks[0].fields.launched_at' "$ISSUE_WAVE_STATE/boards/ls.json")" = 2000-01-01T00:00:00Z ] &&
  ok "...and a relaunch keeps the stamp the row has" || ko "ls board after relaunch: $(cat "$ISSUE_WAVE_STATE/boards/ls.json")"
[ "$(jq -r '.tasks[0].fields.relaunches' "$ISSUE_WAVE_STATE/boards/ls.json")" = 0 ] &&
  ok "...counted on a CLI row only by the launch --replace that made it (ludics#1236)" || ko "ls board: $(cat "$ISSUE_WAVE_STATE/boards/ls.json")"
# A spawn is one board mutation (ludics#1264), even when the preceding transport was CLI.
setup_step "could not prepare the native spawn row (setup)" "$FW" board set --create --new-row sp native state=pending
expect "a first spawn updates a prepared row" 0 '^BOARD SPAWNED sp: "native"$' -- \
  "$FW" board spawned sp native --agent a1 --transport subagent --model actual/high
[ "$(jq -r '.tasks[0].fields | "\(.agent) \(.transport) \(.model) \(.state) \(.relaunches)"' "$ISSUE_WAVE_STATE/boards/sp.json")" = "a1 subagent actual/high launched 0" ] &&
  ok "...the spawn records the runtime facts and leaves the count at zero" || ko "sp board: $(cat "$ISSUE_WAVE_STATE/boards/sp.json")"
expect "a native respawn counts one relaunch" 0 '^BOARD TALLY sp: "native" relaunches=1$' -- \
  "$FW" board spawned sp native --agent a2 --transport subagent
setup_step "could not prepare the CLI finisher row (setup)" "$FW" board set --new-row sp cli transport=cli worker=cli state=launched
expect "a CLI-to-native finisher counts one relaunch" 0 '^BOARD TALLY sp: "cli" relaunches=1$' -- \
  "$FW" board spawned sp cli --agent f1 --transport subagent
expect "another coordinator cannot record a spawn" 1 "BOARD REFUSED fleet: you hold no coordinator lease" -- \
  "${B[@]}" board spawned sp cli --agent f2 --transport subagent
[ "$(jq -r '.tasks[1].fields | "\(.agent) \(.transport) \(.state) \(.relaunches)"' "$ISSUE_WAVE_STATE/boards/sp.json")" = "f1 subagent launched 1" ] &&
  ok "...the finisher is recorded and the refused spawn changes nothing" || ko "sp board: $(cat "$ISSUE_WAVE_STATE/boards/sp.json")"
# ludics#1294: --launch-id makes a replayed spawn report a no-op that answers as the first did,
# while a second spawn with a new ID under the same agent still counts one relaunch.
setup_step "could not prepare the keyed spawn row (setup)" "$FW" board set --new-row sp idemp state=pending
expect "a keyed first spawn records launch_id and leaves relaunches at zero" 0 '^BOARD SPAWNED sp: "idemp"$' -- \
  "$FW" board spawned sp idemp --agent a1 --transport subagent --model actual/high --launch-id sp-idemp-1
spbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/sp.json")
expect "replaying the same launch-attempt ID counts no relaunch" 0 '^BOARD SPAWNED sp: "idemp"$' -- \
  "$FW" board spawned sp idemp --agent a1 --transport subagent --model actual/high --launch-id sp-idemp-1
! grep -q '^BOARD TALLY ' <<<"$out" && [ "$spbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/sp.json")" ] &&
  [ "$(jq -r '.tasks[2].fields | "\(.agent) \(.launch_id) \(.relaunches)"' "$ISSUE_WAVE_STATE/boards/sp.json")" = "a1 sp-idemp-1 0" ] &&
  ok "...the replay writes nothing and keeps relaunches at zero" || ko "sp replay: out=$out board=$(cat "$ISSUE_WAVE_STATE/boards/sp.json")"
expect "a second spawn with a new ID under the same agent counts one relaunch" 0 '^BOARD TALLY sp: "idemp" relaunches=1$' -- \
  "$FW" board spawned sp idemp --agent a1 --transport subagent --model actual/high --launch-id sp-idemp-2
spbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/sp.json")
expect "replaying the relaunch ID answers as the first did without counting again" 0 '^BOARD TALLY sp: "idemp" relaunches=1$' -- \
  "$FW" board spawned sp idemp --agent a1 --transport subagent --model actual/high --launch-id sp-idemp-2
grep -q '^BOARD SPAWNED sp: "idemp"$' <<<"$out" && [ "$spbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/sp.json")" ] &&
  [ "$(jq -r '.tasks[2].fields | "\(.agent) \(.launch_id) \(.relaunches)"' "$ISSUE_WAVE_STATE/boards/sp.json")" = "a1 sp-idemp-2 1" ] &&
  ok "...replaying the relaunch writes nothing and keeps relaunches at one" || ko "sp relaunch replay: out=$out board=$(cat "$ISSUE_WAVE_STATE/boards/sp.json")"
expect "reusing a launch-attempt ID for different spawn facts is refused" 1 '^BOARD REFUSED: launch_id "sp-idemp-2" is already recorded' -- \
  "$FW" board spawned sp idemp --agent a2 --transport subagent --model actual/high --launch-id sp-idemp-2
[ "$spbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/sp.json")" ] &&
  ok "...the conflicting replay writes nothing" || ko "sp conflict board=$(cat "$ISSUE_WAVE_STATE/boards/sp.json")"
expect "a launch-attempt ID outside the grammar is a usage error" 2 'board spawned: --launch-id must be' -- \
  "$FW" board spawned sp idemp --agent a1 --transport subagent --launch-id bad/id
expect "board set refuses to write launch_id directly" 1 '^BOARD REFUSED: launch_id is recorded by board spawned, not board set$' -- \
  "$FW" board set sp idemp launch_id=sp-idemp-3 state=launched
[ "$spbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/sp.json")" ] &&
  ok "...refused board set launch_id writes nothing" || ko "sp set launch_id board=$(cat "$ISSUE_WAVE_STATE/boards/sp.json")"
# status --json (ludics#1165): the observers' read through the shim, with no lease and no identity --
# every board, each row's phase derived as check reads it, each lease's host and never its token.
expect "status --json reads every board without the lease or any identity" 0 '^{"version": 2, ' -- \
  env -u FLEET_COORDINATOR "${B[@]}" status --json
[ "$(jq -r '.waves[] | select(.wave == "ck") | .tasks[0] | "\(.phase) \(.state_word)"' <<<"$out")" = "merged merged" ] &&
  ok "...each row with the phase check reads" || ko "status --json: $out"
tok=$(sed -n 's/^token=//p' "$(lease_dir example/project)/lease")
[ -n "$tok" ] && ! grep -qF -- "$tok" <<<"$out" &&
  [ "$(jq -c '.leases | map([keys, .repositories, .halt])' <<<"$out")" = '[[["halt","host","repositories","since"],["example/project"],null]]' ] &&
  ok "...with the lease's host, since and repositories, and its token nowhere" || ko "status --json leases: $(jq -c .leases <<<"$out")"
expect "...and --since takes positive hours" 2 "status --json: --since takes a positive number of hours" -- "$FW" status --json --since 0
expect "status <box> <name> is the CLI worker's read, as before" 2 "status: <box> <name> required" -- "$FW" status
expect "...and status <box> alone names a box of the roster (THE BOX'S WINDOW, #1698)" 2 "status: nosuchbox is not a FLEET_BOXES entry" -- "$FW" status nosuchbox
# #1123: use the real conclude CLI and registry, so a JSON string mistaken for a payload-file
# argument cannot pass a mock writer. Both verdicts finish the row; a retry writes nothing.
# In an `execution list` record a conclusion's evidence is .history[-1].data.evidence, never a top-level .evidence.
FNP=(env FLEET_BOXES="testbox other" "$FW")
npwt="$TMP/no-pr close wt"; git clone -q "$TMP/proj.git" "$npwt"
nphead=$(git -C "$npwt" rev-parse HEAD)
for npcode in 0 1; do
  npid="np-r-$npcode"; npdir="$TMP/no-pr close runs/$npcode"; mkdir -p "$npdir"
  printf '%s\n' "$npcode" > "$npdir/exit"
  printf 'exit: %s\n' "$npcode" > "$npdir/log"
  printf '%s\n' "$npwt" > "$npdir/wt"
  printf '%s\n' true > "$npdir/cmd"
  printf '%s\n' "$nphead" > "$npdir/head"; : > "$npdir/dirty"
  jq -n --arg id "$npid" --arg co "$npwt" --arg rev "$nphead" \
    '{request_id:$id, wave:"npw", worker:$id, transport:"subagent", issue:"o/r#1123", purpose:"no PR close fixture",
      agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:$rev,
      kind:"correctness", standing:true, checkout:$co}' > "$TMP/np-request.json"
  setup_step "could not reserve no-PR record (setup)" "${FNP[@]}" execution run "$TMP/np-request.json"
  setup_step "could not create no-PR row (setup)" "${FNP[@]}" board set --create --new-row npw "$npid" \
    repository=o/r "worker=$npid" "standing=$npid" state=implementing
  expect "no-PR close concludes a real standing record (run exit $npcode)" 0 'done, no PR; 1 standing concluded' -- \
    "${FNP[@]}" board close npw "$npid" --no-pr --run "$npdir"
  npverdict=pass; [ "$npcode" = 0 ] || npverdict=fail
  "${FNP[@]}" execution list > "$TMP/np-records.json"
  jq -e --arg id "$npid" --arg verdict "$npverdict" --arg co "$npwt" \
    'any(.[]; .request_id == $id and .state == "concluded" and .verdict == $verdict and .remote_checkout == $co)' \
    "$TMP/np-records.json" >/dev/null && ok "...the real registry keeps $npverdict on its checkout" || ko "no-PR record not concluded $npverdict"
  expect "...the board's done word passes check (run exit $npcode)" 0 '0 not done$' -- "${FNP[@]}" board check npw
  npbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/npw.json")
  expect "...the completed no-PR close is a no-op (run exit $npcode)" 0 'already closed$' -- \
    "${FNP[@]}" board close npw "$npid" --no-pr --run "$npdir"
  [ "$npbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/npw.json")" ] && ok "...no board write on retry" || ko "no-PR retry rewrote the board"
done
# #1354: hand-typed board close --no-pr --run trims trailing whitespace (e.g. a copied Markdown line).
npid="np-r-ws"; npdir="$TMP/no-pr close runs/ws"; mkdir -p "$npdir"
printf '0\n' > "$npdir/exit"; printf 'exit: 0\n' > "$npdir/log"
printf '%s\n' "$npwt" > "$npdir/wt"; printf 'true\n' > "$npdir/cmd"
printf '%s\n' "$nphead" > "$npdir/head"; : > "$npdir/dirty"
jq -n --arg id "$npid" --arg co "$npwt" --arg rev "$nphead" \
  '{request_id:$id, wave:"npw", worker:$id, transport:"subagent", issue:"o/r#1354", purpose:"no PR trailing space fixture",
    agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:$rev,
    kind:"correctness", standing:true, checkout:$co}' > "$TMP/np-request.json"
setup_step "could not reserve trailing-space no-PR record (setup)" "${FNP[@]}" execution run "$TMP/np-request.json"
setup_step "could not create trailing-space no-PR row (setup)" "${FNP[@]}" board set --create --new-row npw "$npid" \
  repository=o/r "worker=$npid" "standing=$npid" state=implementing
expect "no-PR close trims trailing spaces on --run" 0 'done, no PR; 1 standing concluded' -- \
  "${FNP[@]}" board close npw "$npid" --no-pr --run "$npdir  "
"${FNP[@]}" execution list > "$TMP/np-records.json"
jq -e --arg id "$npid" --arg co "$npwt" \
  'any(.[]; .request_id == $id and .state == "concluded" and .verdict == "pass" and .remote_checkout == $co)' \
  "$TMP/np-records.json" >/dev/null && ok "...the real registry concludes pass with the trimmed path" || ko "trailing-space no-PR record not concluded pass"
# #1697: a task cancelled before anything ran under it has no run to cite. The close refuses, naming
# itself with --cancelled; with it the real registry concludes the record cancelled, and a retry is a no-op.
npid="np-cancelled"
jq -n --arg id "$npid" --arg co "$npwt" --arg rev "$nphead" \
  '{request_id:$id, wave:"npw", worker:$id, transport:"subagent", issue:"o/r#1697", purpose:"no PR no run fixture",
    agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:$rev,
    kind:"correctness", standing:true, checkout:$co}' > "$TMP/np-request.json"
setup_step "could not reserve no-run no-PR record (setup)" "${FNP[@]}" execution run "$TMP/np-request.json"
setup_step "could not create no-run no-PR row (setup)" "${FNP[@]}" board set --new-row npw "$npid" \
  repository=o/r "worker=$npid" "standing=$npid" state=implementing
expect "no-PR close with no run to cite refuses, naming the close with --cancelled" 1 \
  "standing record(s) $npid need their own --run: give --run <dir> for each one a batch ran under; only if no batch ran under any of them, this concludes every one cancelled: fleet-worker.sh board close npw $npid --no-pr --cancelled; nothing closed" -- \
  "${FNP[@]}" board close npw "$npid" --no-pr
expect "...and with --cancelled it closes" 0 'done, no PR; 1 standing concluded (1 cancelled: no run cited), 0 already; row set$' -- \
  "${FNP[@]}" board close npw "$npid" --no-pr --cancelled
"${FNP[@]}" execution list > "$TMP/np-records.json"
jq -e --arg id "$npid" --arg co "$npwt" --arg head "$nphead" \
  'any(.[]; .request_id == $id and .state == "concluded" and .verdict == "cancelled" and .remote_checkout == $co
     and .observed_sha == $head and .handle == "standing-handback:\($id)" and .log == "none: no run record named"
     and (.history[-1].data.evidence | contains("verdict cancelled as board close --cancelled reports it")))' \
  "$TMP/np-records.json" >/dev/null && ok "...the real registry concludes it cancelled off its checkout" || ko "no-run no-PR record not concluded cancelled"
expect "...and a retry is a no-op" 0 'already closed$' -- "${FNP[@]}" board close npw "$npid" --no-pr --cancelled
# #1355: a leg's execution host has the checkout; its agent host has the bg-run.
# The ssh stand-in shares our filesystem. Hide just the run directory on the execution host.
cat > "$TMP/np-leg-env" <<'EOF'
function [ {
  if [[ "$1" == -d && "$2" == "$NP_LEG_DIR" ]]; then return 1; fi
  builtin [ "$@"
}
export -f '['
EOF
BG="$TMP/dispatcher/issue-wave/scripts/bg-run.sh"
FNPL=(env SHIM_SSH_LOCAL=other "${FNP[@]}")
for npcase in agent both; do
  npid="np-r-leg-$npcase"
  npdir=$(bash "$BG" new "$TMP/no-pr close runs/leg-$npcase") &&
    bash "$BG" start "$npdir" -- true >/dev/null &&
    printf '%s\n' "$npid" > "$npdir/request" || ko "could not stage the leg's bound bg-run (setup)"
  jq -n --arg id "$npid" --arg co "$npwt" --arg rev "$nphead" \
    '{request_id:$id, wave:"npw", worker:$id, transport:"subagent", issue:"o/r#1355", purpose:"no PR leg fixture",
      agent_host:"testbox", execution_host:"other", repository:"o/r", requested_revision:$rev,
      kind:"correctness", standing:true, checkout:$co}' > "$TMP/np-request.json"
  setup_step "could not reserve no-PR leg (setup)" "${FNPL[@]}" execution run "$TMP/np-request.json"
  setup_step "could not create no-PR leg row (setup)" "${FNPL[@]}" board set --new-row npw "$npid" \
    repository=o/r "worker=$npid" "standing=$npid" state=implementing
  if [ "$npcase" = both ]; then
    npbefore=$(git hash-object "$ISSUE_WAVE_STATE/boards/npw.json")
    "${FNPL[@]}" execution list > "$TMP/np-records.before"
    expect "no-PR close refuses and gives a manual recovery when both boxes hold the bg-run" 1 \
      'is on both other and testbox.*execution conclude --from-bg-run .*--box <box>.*retry board close.*nothing closed' -- \
      "${FNPL[@]}" board close npw "$npid" --no-pr --run "$npdir"
    "${FNPL[@]}" execution list > "$TMP/np-records.json"
    if [ "$npbefore" = "$(git hash-object "$ISSUE_WAVE_STATE/boards/npw.json")" ] &&
      cmp -s "$TMP/np-records.before" "$TMP/np-records.json"; then
      ok "...the ambiguous bg-run changes neither the board nor the registry"
      fixture_done "$npid"
    else
      ko "ambiguous no-PR close wrote state"
    fi
  else
    expect "no-PR close concludes a leg from the agent host's bg-run" 0 'done, no PR; 1 standing concluded' -- \
      env SHIM_SSH_ENV="$TMP/np-leg-env" NP_LEG_DIR="$npdir" "${FNPL[@]}" board close npw "$npid" --no-pr --run "$npdir"
    "${FNPL[@]}" execution list > "$TMP/np-records.json"
    jq -e --arg id "$npid" --arg co "$npwt" --arg head "$nphead" --arg dir "$npdir" \
      'any(.[]; .request_id == $id and .state == "concluded" and .verdict == "pass"
         and .request.execution_host == "other" and .remote_checkout == $co and .observed_sha == $head
         and .log == "testbox:\($dir)/log" and .handle == "bg-run:testbox:\($dir)")' \
      "$TMP/np-records.json" >/dev/null && ok "...the registry keeps the execution checkout and the agent's log" || ko "no-PR leg not concluded"
    setup_step "could not move the finished bg-run (setup)" mv "$npdir" "$npdir.removed"
    expect "...the completed leg close is a no-op once the run is gone" 0 'already closed$' -- \
      "${FNPL[@]}" board close npw "$npid" --no-pr --run "$npdir"
  fi
done
# ludics#1933: a real local slot started with --request binds its own bg-run directory, in both forms
# the brief names, keeps the batch's status, and the no-PR close concludes the standing record from it.
for npcase in bg:0:pass spawn:3:fail; do
  IFS=: read -r npform npcode npverdict <<<"$npcase"
  npid="np-r-slot-$npform"; npslot=(--request "$npid" --cpu --wait 30 -- sh -c 'echo slot-batch-ran; exit "$0"' "$npcode")
  jq -n --arg id "$npid" --arg co "$npwt" --arg rev "$nphead" \
    '{request_id:$id, wave:"npw", worker:$id, transport:"subagent", issue:"o/r#1933", purpose:"no PR local slot fixture",
      agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:$rev,
      kind:"correctness", standing:true, checkout:$co}' > "$TMP/np-request.json"
  setup_step "could not reserve no-PR local slot (setup)" "${FNP[@]}" execution run "$TMP/np-request.json"
  setup_step "could not create no-PR local slot row (setup)" "${FNP[@]}" board set --new-row npw "$npid" \
    repository=o/r "worker=$npid" "standing=$npid" state=implementing
  if [ "$npform" = bg ]; then npdir=$("${FNP[@]}" execution slot --bg "$TMP/no-pr close runs/slot" "${npslot[@]}")
  else npdir=$(bash "$BG" spawn "$TMP/no-pr close runs/slot" -- "${FNP[@]}" execution slot "${npslot[@]}"); fi
  expect "a local slot started with --request ($npform) keeps its batch's status" 0 "^rc=$npcode" -- bash "$BG" wait "$npdir" --within 60
  [ "$(cat "$npdir/request")" = "$npid" ] && grep -q '^slot-batch-ran$' "$npdir/log" &&
    ok "...its run bound to the request" || ko "the slot's run is not bound: $(ls -A "$npdir"; cat "$npdir/log")"
  expect "...from which the no-PR close concludes the standing record" 0 'done, no PR; 1 standing concluded' -- \
    "${FNP[@]}" board close npw "$npid" --no-pr --run "$npdir"
  "${FNP[@]}" execution list > "$TMP/np-records.json"
  jq -e --arg id "$npid" --arg verdict "$npverdict" --arg handle "bg-run:testbox:$npdir" \
    'any(.[]; .request_id == $id and .state == "concluded" and .verdict == $verdict and .handle == $handle)' \
    "$TMP/np-records.json" >/dev/null && ok "...as $npverdict, from that run" || ko "the slot's no-PR record is not concluded $npverdict"
done
npdir=$(bash "$BG" new "$TMP/no-pr close runs/slot") && printf 'np-r-first\n' > "$npdir/request" || ko "could not stage a bound run (setup)"
bash "$BG" start "$npdir" -- "${FNP[@]}" execution slot --request np-r-second --cpu --wait 30 -- touch "$TMP/np-second-ran" >/dev/null 2>&1
expect "a second binding of a run is refused" 0 '^rc=1' -- bash "$BG" wait "$npdir" --within 30
grep -q '^EXECUTION SLOT REFUSED testbox: --request np-r-second: the run .* is already bound' "$npdir/log" &&
  [ "$(cat "$npdir/request")" = np-r-first ] && [ ! -e "$TMP/np-second-ran" ] &&
  ok "...the first binding standing and the batch not run" || ko "the second binding was not refused: $(cat "$npdir/request" "$npdir/log")"
# board takeover (ludics-lite#731): the stored brief, then the state at takeover from the row's keys and
# the live sources; a read, so no lease and no identity; a missing key printed missing, never guessed.
tkwt="$TMP/tk wt"; git init -q -b main "$tkwt" && git -C "$tkwt" -c user.name=t -c user.email=t@t commit -q --allow-empty -m tk
git -C "$tkwt" checkout -q -b "claude/tk-1"
printf '%s\n' "# The brief of tk-1" "$hostile" > "$TMP/tk brief.md"
"$FW" board set --new-row bw tk-1 "worktree=$tkwt" branch=claude/tk-1 agent_host=testbox "brief=$TMP/tk brief.md" brief_host=testbox \
  worker=tk-1 requests=none >/dev/null || ko "could not write tk-1's row (setup)"
# #1114: a task typed wrong is refused, naming the row it is nearest to, and adds no row.
expect "set refuses a task with no row, naming the nearest" 1 '^BOARD REFUSED: no task "tk1" on the board of bw; the nearest is "tk-1" (a new row takes set --new-row)$' -- \
  "$FW" board set bw tk1 state=merged
[ "$("$FW" board show bw --json | jq '[.tasks[] | select(.task == "tk1")] | length')" = 0 ] && ok "...and writes none" || ko "the refused set added a row"
expect "takeover prints the stored brief first, without the lease or any identity" 0 "^# The brief of tk-1$" -- \
  env -u FLEET_COORDINATOR "${B[@]}" board takeover bw tk-1
[ "$(head -n 2 <<<"$out" | tail -n 1)" = "$hostile" ] && ok "...byte for byte" || ko "brief: $(head -n 3 <<<"$out")"
for want in "^## State at takeover$" "^- pr: missing$" "^- repository: missing$" "^- requests: none$" \
    "^- on testbox: HEAD $(git -C "$tkwt" rev-parse HEAD), branch claude/tk-1, 0 uncommitted path(s)$" \
    "^- not read: the row lacks a valid repository$" "^- none outstanding for this worker, and the row names none$"; do
  grep -q -- "$want" <<<"$out" && ok "...with $want" || ko "takeover lacks $want: $out"
done
[ ! -e "$TMP/pwned" ] && ok "...and nothing in the brief ran" || ko "the brief was run as a command"
expect "a row whose brief cannot be read still prints its state, and exits 3" 3 "^- BRIEF UNREADABLE: no readable file $TMP/gone.md on testbox" -- \
  sh -c '"$1" board set --new-row bw tk-2 "brief=$2" >/dev/null && "$1" board takeover bw tk-2' - "$FW" "$TMP/gone.md"
expect "takeover of a task the board does not hold is refused" 1 '^BOARD REFUSED: no task "tk-9" on the board of bw$' -- "$FW" board takeover bw tk-9
expect "...as is one of a wave with no board" 1 "^BOARD REFUSED: no board for wave none on the anchor$" -- "$FW" board takeover none tk-1
expect "takeover takes a wave and a task" 2 "board takeover: expected <wave> <task>" -- "$FW" board takeover bw
expect "takeover against an anchor that does not answer is unreachable" 4 "^BOARD UNREACHABLE far-anchor$" -- env FLEET_ANCHOR=far-anchor "$FW" board takeover bw tk-1
# ludics#1236: a finisher spawned from the takeover brief counts one relaunch on the task's row, by its
# spawn's second state=launched (boardstore.py's THE RELAUNCH COUNT); the takeover, a read, counts nothing.
setup_step "could not launch tk-1 natively (setup)" "$FW" board set bw tk-1 transport=subagent agent=a1 state=launched
"$FW" board takeover bw tk-1 >/dev/null 2>&1; "$FW" board takeover bw tk-1 >/dev/null 2>&1
[ "$("$FW" board show bw --json | jq -r '.tasks[] | select(.task == "tk-1") | .fields.relaunches')" = 0 ] &&
  ok "a first launch and two takeover reads count no relaunch" || ko "tk-1: $("$FW" board show bw --json | jq -c '.tasks[] | select(.task == "tk-1")')"
expect "...and the finisher's spawn counts one" 0 '^BOARD TALLY bw: "tk-1" relaunches=1$' -- "$FW" board set bw tk-1 agent=a2 "state=launched; finisher"
tkstamp=$("$FW" board show bw --json | jq -r '.tasks[] | select(.task == "tk-1") | .fields.launched_at')
[ "$(jq -r '.log[-1].text' "$ISSUE_WAVE_STATE/boards/bw.json")" = "tk-1 relaunches=1: state=\"launched; finisher\" on a row launched at $tkstamp" ] &&
  ok "...with its log line" || ko "log: $(jq -c '.log[-1]' "$ISSUE_WAVE_STATE/boards/bw.json")"
expect "show against an anchor that does not answer is unreachable" 4 "^BOARD UNREACHABLE far-anchor$" -- env FLEET_ANCHOR=far-anchor "$FW" board show bw
expect "...and so is a write" 4 "^BOARD UNREACHABLE far-anchor$" -- env FLEET_ANCHOR=far-anchor "$FW" board log bw x
# THE OWNER (ludics#1429): beside another wave, a board is its own wave's to write while that wave's
# lease lives.
"${B[@]}" claim --repos example/other >/dev/null
expect "a coordinator of another wave cannot write this wave's board" 1 \
  "^BOARD REFUSED: the board of bw belongs to the lease of .*/test-coordinator since .* \[example/project\]; nothing written$" -- "${B[@]}" board log bw "not mine"
expect "...nor start a row on it" 1 "the board of bw belongs to the lease of" -- "${B[@]}" board set --new-row bw other-row state=pending
[ "$("$FW" board show bw --json | jq '[.tasks[] | select(.task == "other-row")] | length')" = 0 ] && ok "......none written" || ko "the refused writer added a row"
expect "...and keeps a board of its own" 0 "^BOARD SET bw-other: " -- "${B[@]}" board set --create --new-row bw-other t1 state=pending
expect "......which this wave cannot write" 1 "the board of bw-other belongs to the lease of .* \[example/other\]" -- "$FW" board log bw-other "not mine either"
# Only nothing at all at the owner's lease path is a released lease: one that is there and cannot
# be read (here a dangling link) is still an owner.
other_lease="$(lease_dir example/other)/lease"
mv "$other_lease" "$other_lease.kept" && ln -s nowhere "$other_lease"
expect "a board whose owner's lease cannot be read is not taken as released" 1 \
  "^BOARD REFUSED: the lease that owns the board of bw-other is there and cannot be read (.*); nothing written$" -- "$FW" board log bw-other "not mine either"
rm -f "$other_lease" && mv "$other_lease.kept" "$other_lease"
"${B[@]}" release >/dev/null
expect "a board whose lease was released is the next writer's" 0 "^BOARD LOG bw-other: " -- "$FW" board log bw-other "taken over"
rm -f "$ISSUE_WAVE_STATE/boards/bw-other.json"
}

section "execution run and conclude --from-run" && {
need_lease
# A finished test-run.sh record on the local box: `exit`, `log`, `wt`, `cmd` under a
# timestamped directory, with the checkout it ran in and that checkout's own runner shim
# (`tools/test-run.sh status <run>` is the authority on "published, nothing left running").
runs="$TMP/test-runs"; wt="$TMP/run-wt"
git clone -q "$TMP/proj.git" "$wt" && mkdir -p "$wt/tools"
cat > "$wt/tools/test-run.sh" <<'EOF'
#!/usr/bin/env bash
[ "$1" = status ] || exit 2
exit "${SHIM_RUN_STATUS:-0}"
EOF
chmod +x "$wt/tools/test-run.sh"
ran=$(git -C "$wt" rev-parse HEAD)
mkrun() { # <name> <exit or ->
  local d="$runs/$1"; mkdir -p "$d"; printf 'build @scans\n' > "$d/cmd"; printf '%s\n' "$wt" > "$d/wt"
  printf 'exit: %s\n' "$2" > "$d/log"; [ "$2" = - ] || printf '%s\n' "$2" > "$d/exit"
}
mkrun 20260915T201414Z-1 0; mkrun 20260915T201414Z-2 -; mkrun 20260915T201414Z-3 142; mkrun 20260915T201414Z-4 1; mkrun 20260915T201414Z-5 0
reqjson() { # <id> [host] -> a reservation payload file
  jq -n --arg id "$1" --arg host "${2:-testbox}" '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#1", purpose:"fixture",
    agent_host:"testbox", execution_host:$host, repository:"o/r", requested_revision:"origin/master", kind:"correctness"}' > "$TMP/$1.json"
  printf '%s' "$TMP/$1.json"
}
FWX=(env FLEET_BOXES="testbox other" "$FW")
run1="$runs/20260915T201414Z-1"
expect "execution run reserves and dispatches in one call" 0 '"state": "launching"' -- "${FWX[@]}" execution run "$(reqjson run-a)"
expect "a second run of the same request is refused, never re-launched" 1 "already dispatched" -- "${FWX[@]}" execution run "$(reqjson run-a)"
expect "conclude --from-run needs an absolute run directory" 2 "must be absolute" -- "${FWX[@]}" execution conclude --from-run runs/x --request run-a --sha "$ran"
expect "conclude --from-run needs the request id" 2 "--request <id> required" -- "${FWX[@]}" execution conclude --from-run "$run1" --sha "$ran"
expect "conclude --from-run needs the revision that ran (the record has none)" 2 "--sha <full commit SHA> required" -- "${FWX[@]}" execution conclude --from-run "$run1" --request run-a
expect "conclude --from-run refuses a stray flag" 2 "conclude --from-run <run-dir>" -- "${FWX[@]}" execution conclude --from-run "$run1" --request run-a --sha "$ran" --oops
expect "conclude --from-run refuses a short --sha" 2 "full commit SHA" -- "${FWX[@]}" execution conclude --from-run "$run1" --request run-a --sha abc
expect "a record without a verdict file is refused" 1 "FROM-RUN REFUSED: .*has no exit" -- "${FWX[@]}" execution conclude --from-run "$runs/20260915T201414Z-2" --request run-a --sha "$ran"
expect "a missing run directory is refused" 1 "FROM-RUN REFUSED: no run directory" -- "${FWX[@]}" execution conclude --from-run "$runs/nope" --request run-a --sha "$ran"
expect "the checkout's runner saying 'still running' refuses" 1 "not a finished run" -- env SHIM_RUN_STATUS=3 "${FWX[@]}" execution conclude --from-run "$run1" --request run-a --sha "$ran"
expect "a revision the checkout does not contain is refused" 1 "does not contain the reported revision" -- "${FWX[@]}" execution conclude --from-run "$run1" --request run-a --sha "$(printf 'a%.0s' $(seq 40))"
"${FWX[@]}" execution run "$(reqjson run-other other)" >/dev/null
expect "evidence read on a box other than the reserved one is refused by the registry" 1 "evidence from testbox cannot conclude an assignment reserved on other" -- \
  "${FWX[@]}" execution conclude --from-run "$run1" --request run-other --sha "$ran" --box testbox
"$FW" execution list | grep -c '"state": "launching"' | grep -qx 2 && ok "every refusal left the assignments dispatched, not concluded" || ko "a refusal changed a record"
: > "$SHIM_GH_COMMIT_LOG"
expect "a passed run concludes with its verdict, log, checkout, handle and revision, on the reserved box by default" 0 '"verdict": "pass"' -- "${FWX[@]}" execution conclude --from-run "$run1" --request run-a --sha "$ran"
grep -qx "repos/o/r/commits/$ran" "$SHIM_GH_COMMIT_LOG" && ok "...its --sha checked on GitHub in the request's repository (ludics-lite#561)" ||
  ko "--from-run's --sha was not checked on GitHub: $(cat "$SHIM_GH_COMMIT_LOG")"
for want in "\"observed_sha\": \"$ran\"" "\"remote_checkout\": \"$wt\"" "\"handle\": \"test-run:20260915T201414Z-1\"" "\"log\": \"$run1/log\"" "exit 0 published"; do
  grep -Fq -- "$want" <<<"$out" && ok "...recorded $want" || ko "missing $want in $out"
done
jq -e '.history[-1].data | has("execution_host") | not' <<<"$out" >/dev/null && ok "...and the box check left no field behind" || ko "the box bound to the evidence leaked into the record: $out"
grep -Fq "the record has no head or dirty" <<<"$out" && ok "...and says the record named no revision of its own" || ko "a record without head/dirty concluded silently: $out"
setup_step "could not reserve run-gh (setup)" "${FWX[@]}" execution run "$(reqjson run-gh)"
expect "--from-run refuses a --sha its checkout holds but the request's repository does not (another repository's run)" 1 "EXECUTION REFUSED: --sha $ran is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$ran" "${FWX[@]}" execution conclude --from-run "$run1" --request run-gh --sha "$ran" --box testbox
fixture_done run-gh
run_conclude() { local id="$1" dir="$2"; shift 2; "${FWX[@]}" execution run "$(reqjson "$id")" >/dev/null && "${FWX[@]}" execution conclude --from-run "$dir" --request "$id" --sha "$ran" "$@"; }
expect "a capped run concludes as timeout" 0 '"verdict": "timeout"' -- run_conclude run-b "$runs/20260915T201414Z-3"
expect "a red run concludes as fail, with the given evidence" 0 '"evidence": "sweep red on scans; the record has no head or dirty' -- run_conclude run-c "$runs/20260915T201414Z-4" --evidence "sweep red on scans"
grep -q '"verdict": "fail"' <<<"$out" && ok "...as fail" || ko "exit 1 did not read as fail: $out"
expect "conclude --from-run on an unknown request is refused before any box is read" 1 "unknown request_id run-zz" -- "${FWX[@]}" execution conclude --from-run "$run1" --request run-zz --sha "$ran"
# ludics-lite#636: a payload past one argv word's cap (Linux's 128 KiB; the ssh shim holds it on
# every OS) reaches the anchor whole, on a local anchor and over ssh: it rides the far-side script.
head -c 204800 /dev/zero | tr '\0' e > "$TMP/big-evidence.txt"   # read by jq from the file: as an argument it would hit the cap itself
for anchor in testbox other; do
  "${FWX[@]}" execution run "$(reqjson "run-big-$anchor")" >/dev/null || ko "could not reserve run-big-$anchor (setup)"
  jq -n --arg id "run-big-$anchor" --rawfile ev "$TMP/big-evidence.txt" '{request_id:$id, verdict:"not-launched", log:"/dev/null", evidence:$ev}' > "$TMP/big-$anchor.json"
  expect "a conclusion whose evidence is 200 KiB is recorded whole (anchor $anchor)" 0 '"state": "concluded"' -- \
    env SHIM_SSH_LOCAL=other FLEET_ANCHOR="$anchor" "${FWX[@]}" execution conclude "$TMP/big-$anchor.json"
  [ "$rc" -eq 0 ] || fixture_done "run-big-$anchor"   # free the box for the cases after it
  [ "$(jq -r '.history[-1].data.evidence | length' <<<"$out")" = 204800 ] && ok "...all 204800 characters of it" ||
    ko "the 200 KiB evidence did not land whole over $anchor: $(head -c 300 <<<"$out")"
done
# A checkout that moved on after the run still concludes on the reported revision, and says so.
git -C "$wt" commit -q --allow-empty -m moved   # a guaranteed new head, whatever the clone holds
expect "a moved checkout concludes on the reported revision and records the drift" 0 "revision is $ran as reported by the worker; checkout head is now $(git -C "$wt" rev-parse HEAD)" -- run_conclude run-d "$runs/20260915T201414Z-5"
grep -Fq "\"observed_sha\": \"$ran\"" <<<"$out" && ok "...with the reported revision as observed_sha" || ko "wrong observed_sha: $out"
# The launch-time source record (ludics-lite#438; OCANNL's test-run.sh since ocannl-staging#808):
# `head` and `dirty`, both or neither. The records above carry neither, the fallback. Each case
# below is its own record under its own reservation, so on a checker that reads neither file each
# one fails on its own, not behind an earlier case's conclusion.
moved=$(git -C "$wt" rev-parse HEAD)
mksrc() { # <name> <head or -> <dirty lines or -> -> a finished passed record with that source record
  mkrun "$1" 0; [ "$2" = - ] || printf '%s\n' "$2" > "$runs/$1/head"
  [ "$3" = - ] || printf '%s' "$3" > "$runs/$1/dirty"
}
mksrc src-clean "$ran" ""; mksrc src-other "$moved" ""; mksrc src-dirty "$ran" $' M lib/a.ml\n?? test/new_test.ml\n'
mksrc src-head-only "$ran" -; mksrc src-dirty-only - ""; mksrc src-bad-head "not-a-sha" ""
# ludics-lite#657: the far side prints facts and Python refuses, so a head file is read whole (a
# second line injects no fact) and held to one exact object ID, as --standing-handback holds it.
mksrc src-two-line-head "$ran"$'\nexit=1' ""; mksrc src-short-head "${ran%??????}" ""
# src_refused <label> <record> <want>: a refusal that leaves its reservation dispatched.
src_refused() {
  "${FWX[@]}" execution run "$(reqjson "run-$2")" >/dev/null || ko "could not reserve run-$2 (setup)"
  expect "$1" 1 "$3" -- "${FWX[@]}" execution conclude --from-run "$runs/$2" --request "run-$2" --sha "$ran"
  "$FW" execution list | jq -e --arg id "run-$2" '[.[] | select(.request_id == $id) | .state] == ["launching"]' >/dev/null &&
    ok "...and left the assignment dispatched" || ko "the refusal of $2 changed its record"
  fixture_done "run-$2"
}
src_refused "a record launched at another revision is refused, naming both" src-other "FROM-RUN REFUSED: .*/head records $moved as the revision launched, but the reported revision is $ran"
src_refused "a record launched over uncommitted edits is refused, with their count" src-dirty "FROM-RUN REFUSED: .*/dirty lists 2 uncommitted path"
src_refused "a head without a dirty is a malformed record" src-head-only "FROM-RUN REFUSED: .*has a head but no dirty"
src_refused "a dirty without a head is a malformed record" src-dirty-only "FROM-RUN REFUSED: .*has a dirty but no head"
src_refused "a head that is not a commit ID is a malformed record" src-bad-head "FROM-RUN REFUSED: .*/head holds 'not-a-sha'"
src_refused "a head file of two lines is a malformed record, not a fact" src-two-line-head "FROM-RUN REFUSED: .*/head holds '$ran$"
src_refused "a truncated head is a malformed record, not another revision" src-short-head "FROM-RUN REFUSED: .*/head holds '${ran%??????}', not one commit ID"
expect "a record launched clean at the reported revision concludes, and says so" 0 "launched at $ran on a clean tree" -- run_conclude run-src-clean "$runs/src-clean"
grep -Fq "\"observed_sha\": \"$ran\"" <<<"$out" && grep -Fq '"verdict": "pass"' <<<"$out" && ok "...as a pass at the recorded revision" || ko "clean record: $out"
# ludics#870, THE RUN RECORD: `execution hold --record <dir>` leaves the record --from-run reads, so a
# run under a hold concludes off its command's own status with no hand-written payload. Its checkout
# commits a runner whose `status` would say "still running": a hold's record (`held`) never asks it.
# The harness prints a nested failure sentinel on purpose and exits 0 (#870's 11-17 comment): its
# record concludes pass, its transcript kept whole in the record's log.
hwt="$TMP/hold-wt"; hruns="$TMP/hold runs"; mkdir -p "$hruns"
git clone -q "$TMP/proj.git" "$hwt" && mkdir -p "$hwt/tools"
printf '#!/bin/sh\nexit 3\n' > "$hwt/tools/test-run.sh"; chmod +x "$hwt/tools/test-run.sh"
git -C "$hwt" add tools/test-run.sh && git -C "$hwt" commit -q -m 'a runner that says still running'
hran=$(git -C "$hwt" rev-parse HEAD)
printf '%s\n' 'echo "bench: 12.5 ms/iter"' 'echo "harness: exit: 1" >&2' 'exit "${1:-0}"' > "$TMP/hold-harness.sh"
held() { # <record name> [hold flags...] -- <command...>: run it under a hold from the clean checkout
  local d="$hruns/$1"; shift
  sh -c 'cd "$1" && shift && exec "$@"' x "$hwt" "${FWX[@]}" execution hold --record "$d" "$@"
}
hold_conclude() { # <id> <record name>: reserve <id> and conclude it off the record, at the hold's head
  "${FWX[@]}" execution run "$(reqjson "$1")" >/dev/null && "${FWX[@]}" execution conclude --from-run "$hruns/$2" --request "$1" --sha "$hran"
}
expect "a hold runs its command and returns its status, saying where its record is" 0 "output goes to '$hruns/h-pass/log'" -- \
  held h-pass -- bash "$TMP/hold-harness.sh" 0
expect "a hold's record concludes with --from-run, no hand-written JSON: a nested sentinel and exit 0 is a pass" 0 '"verdict": "pass"' -- \
  hold_conclude run-hold-pass h-pass
for want in "execution hold record $hruns/h-pass on testbox: exit 0 (exited) published" "launched at $hran on a clean tree" \
            "\"remote_checkout\": \"$hwt\"" "\"log\": \"$hruns/h-pass/log\"" "\"observed_sha\": \"$hran\""; do
  grep -Fq -- "$want" <<<"$out" && ok "...recorded $want" || ko "missing $want in $out"
done
[ "$(cat "$hruns/h-pass/log")" = $'bench: 12.5 ms/iter\nharness: exit: 1' ] && ok "...and the record's log is the command's transcript, whole" ||
  ko "the hold's log is not the command's output: $(cat "$hruns/h-pass/log")"
expect "a failing command's hold returns its status" 3 "" -- held h-fail -- bash "$TMP/hold-harness.sh" 3
expect "...and its record concludes as fail" 0 '"verdict": "fail"' -- hold_conclude run-hold-fail h-fail
expect "a hold its --deadline ends returns 124" 124 "deadline 1s reached" -- held h-late --deadline 1 -- sleep 30
expect "...and its record concludes as timeout" 0 '"verdict": "timeout"' -- hold_conclude run-hold-late h-late
# A status alone is no outcome: the command's own `exit 124` is a failure, not a deadline.
expect "a command's own exit 124 under a hold returns 124" 124 "" -- held h-own124 -- sh -c 'exit 124'
expect "...and its record concludes as fail, its outcome read" 0 '"verdict": "fail"' -- hold_conclude run-hold-own124 h-own124
grep -Fq "exit 124 (exited) published" <<<"$out" && ok "...naming how it ended" || ko "the outcome is not in the evidence: $out"
# A command that leaves a background child: the hold ends what is left of its group when the leader
# exits, so a published exit means no process of the command remains.
expect "a hold ends the background child its command leaves" 0 "still runs: ending it (--record)" -- \
  held h-bg -- sh -c 'sleep 60 & printf "%s\n" "$!" > "$1"; exit 0' x "$TMP/h-bg.child"
bgchild=$(cat "$TMP/h-bg.child" 2>/dev/null)
case $bgchild in
  ''|*[!0-9]*) ko "the background child's pid was not recorded: '$bgchild'" ;;
  *) if proc_alive "$bgchild"; then ko "the hold's background child $bgchild outlived the published exit"; kill "$bgchild" 2>/dev/null
     else ok "...so no process of it remains beside the published exit"; fi ;;
esac
expect "...and its record concludes as pass" 0 '"verdict": "pass"' -- hold_conclude run-hold-bg h-bg
# The assignment's own recipe for a measurement: `execution hold --request <id> --record <dir>`.
# The record names the request it ran under, and concludes that request alone.
mreqjson() { # <id> -> a measurement reservation payload file on testbox
  jq -n --arg id "$1" '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#870", purpose:"fixture",
    agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/master", kind:"measurement"}' > "$TMP/$1.json"
  printf '%s' "$TMP/$1.json"
}
mheld() { # <id> <record name> <harness status>: dispatch the measurement <id> and run it as assigned
  "${FWX[@]}" execution run "$(mreqjson "$1")" >/dev/null &&
    sh -c 'cd "$1" && shift && exec "$@"' x "$hwt" "${FWX[@]}" execution hold --request "$1" --record "$hruns/$2" -- bash "$TMP/hold-harness.sh" "$3"
}
expect "an assigned measurement runs under hold --request --record, its nested sentinel and exit 0" 0 "measurement run-hold-m held" -- mheld run-hold-m h-m 0
[ "$(cat "$hruns/h-m/request")" = run-hold-m ] && ok "...its record naming the request" || ko "the record names no request: $(ls "$hruns/h-m")"
expect "...and its own request concludes pass off it, no hand-written JSON" 0 '"verdict": "pass"' -- \
  "${FWX[@]}" execution conclude --from-run "$hruns/h-m" --request run-hold-m --sha "$hran"
# Reserved once the measurement has freed the box: another request read off that record.
setup_step "could not reserve run-hold-other (setup)" "${FWX[@]}" execution run "$(reqjson run-hold-other)"
# Every hold writes its binding (a bare one `-`), so a binding that cannot be read -- absent, as a
# failed lookup reads, or unreadable -- is no binding to skip: refused.
mv "$hruns/h-m/request" "$TMP/h-m.request"
expect "...a record whose request binding is absent (a failed lookup) is refused for another request" 1 \
  "h-m/request' is absent or cannot be read" -- \
  "${FWX[@]}" execution conclude --from-run "$hruns/h-m" --request run-hold-other --sha "$hran"
mv "$TMP/h-m.request" "$hruns/h-m/request"
[ "$(cat "$hruns/h-pass/request")" = - ] && ok "...and a bare hold's record binds the reserved '-'" ||
  ko "a bare hold wrote no binding: $(ls "$hruns/h-pass")"
expect "...another request is refused off that record" 1 "records the hold's request run-hold-m, not run-hold-other" -- \
  "${FWX[@]}" execution conclude --from-run "$hruns/h-m" --request run-hold-other --sha "$hran"
"$FW" execution list | jq -e '[.[] | select(.request_id == "run-hold-other") | .state] == ["launching"]' >/dev/null &&
  ok "...and left that request dispatched" || ko "a record of run-hold-m concluded run-hold-other"
fixture_done run-hold-other
expect "an assigned measurement that genuinely fails returns its status" 3 "" -- mheld run-hold-mf h-mf 3
expect "...and concludes fail" 0 '"verdict": "fail"' -- \
  "${FWX[@]}" execution conclude --from-run "$hruns/h-mf" --request run-hold-mf --sha "$hran"
# The assignment's recipe for a plain correctness harness (#870's 11-17 case): its slot admits it,
# and a bare hold inside the slot keeps its receipt.
cheld() { # <id> <record name> <command...>: dispatch the correctness <id> and run it as assigned
  local id="$1" d="$hruns/$2"; shift 2
  "${FWX[@]}" execution run "$(reqjson "$id")" >/dev/null &&
    sh -c 'cd "$1" && shift && exec "$@"' x "$hwt" "${FWX[@]}" execution slot --wait-window --cpu -- \
      "${FWX[@]}" execution hold --record "$d" -- "$@"
}
expect "an assigned correctness harness runs in its slot under a bare hold --record, nested sentinel and exit 0" 0 "" -- \
  cheld run-hold-c0 h-c0 bash "$TMP/hold-harness.sh" 0
expect "...and concludes pass off the hold's record" 0 '"verdict": "pass"' -- \
  "${FWX[@]}" execution conclude --from-run "$hruns/h-c0" --request run-hold-c0 --sha "$hran"
expect "an assigned correctness harness that genuinely fails returns its status" 3 "" -- cheld run-hold-c3 h-c3 bash "$TMP/hold-harness.sh" 3
expect "...and concludes fail" 0 '"verdict": "fail"' -- \
  "${FWX[@]}" execution conclude --from-run "$hruns/h-c3" --request run-hold-c3 --sha "$hran"
# When the assigned command is the project's runner, its own record is the run: a capped runner's
# 142 is its cap (timeout) there, while the hold around it saw a command exit 142 (fail).
printf '%s\n' 'd="$1"; mkdir -p "$d" && printf "build @scans\n" > "$d/cmd" && printf "%s\n" "$2" > "$d/wt" &&' \
  '  printf "exit: 142\n" > "$d/log" && printf "142\n" > "$d/exit"; exit 142' > "$TMP/capped-runner.sh"
expect "a capped project runner under the recipe returns its cap status" 142 "" -- \
  cheld run-hold-cap h-cap bash "$TMP/capped-runner.sh" "$runs/cap-runner" "$wt"
expect "...and its own record, the run, concludes timeout" 0 '"verdict": "timeout"' -- \
  "${FWX[@]}" execution conclude --from-run "$runs/cap-runner" --request run-hold-cap --sha "$ran"
setup_step "could not reserve run-hold-cap-outer (setup)" "${FWX[@]}" execution run "$(reqjson run-hold-cap-outer)"
expect "...where the hold's record around it would read fail" 0 '"verdict": "fail"' -- \
  "${FWX[@]}" execution conclude --from-run "$hruns/h-cap" --request run-hold-cap-outer --sha "$hran"
# Unfinished: the held command concludes its own record while it runs -- no exit yet, refused.
setup_step "could not reserve run-hold-open (setup)" "${FWX[@]}" execution run "$(reqjson run-hold-open)"
expect "an unfinished hold's record is refused" 1 "" -- \
  held h-open -- "${FWX[@]}" execution conclude --from-run "$hruns/h-open" --request run-hold-open --sha "$hran"
grep -q "FROM-RUN REFUSED: .*h-open' has no exit (the run is unfinished" "$hruns/h-open/log" && ok "...with no exit to read while it ran" ||
  ko "a running hold's record was not refused: $(cat "$hruns/h-open/log")"
"$FW" execution list | jq -e '[.[] | select(.request_id == "run-hold-open") | .state] == ["launching"]' >/dev/null &&
  ok "...and left the assignment dispatched" || ko "the refusal of a running hold's record changed it"
fixture_done run-hold-open
expect "a record directory a hold already claimed is refused, nothing started" 2 "is not empty" -- held h-pass -- false
expect "a record inside the hold's checkout is refused, nothing started" 2 "inside the work tree" -- \
  sh -c 'cd "$1" && shift && exec "$@"' x "$hwt" "${FWX[@]}" execution hold --record "$hwt/r" -- false
[ ! -e "$hwt/r" ] && ok "...leaving no directory in it" || ko "a refused record left $hwt/r"
# ludics-lite#634: a non-standing request for exactly one commit is concluded only at that commit;
# a standing one is not bound. $moved is a commit the checkout holds, so only the binding refuses.
pinreq() { # <id> <true|false: standing> -> a reservation of exactly $ran
  jq -n --arg id "$1" --arg sha "$ran" --argjson st "$2" '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#1",
    purpose:"fixture", agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:$sha,
    kind:"correctness"} + (if $st then {standing: true, checkout: "/wt/fixture"} else {} end)' > "$TMP/$1.json"
  printf '%s' "$TMP/$1.json"
}
"${FWX[@]}" execution run "$(pinreq run-pin false)" >/dev/null || ko "could not reserve run-pin (setup)"
expect "a non-standing exact-SHA reservation concluded at another commit is refused, naming the reserved one" 1 \
  "EXECUTION REFUSED: observed_sha $moved is not $ran, the exact commit non-standing request run-pin reserved .*new request id" -- \
  "${FWX[@]}" execution conclude --from-run "$run1" --request run-pin --sha "$moved"
"$FW" execution list | jq -e '[.[] | select(.request_id == "run-pin") | .state] == ["launching"]' >/dev/null &&
  ok "...and left it dispatched" || ko "the refused conclusion changed run-pin"
expect "...and the same conclusion at the reserved commit passes" 0 "\"observed_sha\": \"$ran\"" -- \
  "${FWX[@]}" execution conclude --from-run "$run1" --request run-pin --sha "$ran"
"${FWX[@]}" execution run "$(pinreq run-pin-standing true)" >/dev/null || ko "could not reserve run-pin-standing (setup)"
expect "a standing exact-SHA reservation is not bound: it concludes at a later commit" 0 "\"observed_sha\": \"$moved\"" -- \
  "${FWX[@]}" execution conclude --from-run "$run1" --request run-pin-standing --sha "$moved"
fixture_done run-other
expect "a run of a request outside the roster is refused" 1 "canonical FLEET_BOXES" -- "$FW" execution run "$(reqjson run-e)"
# The command line's own refusals and the anchor's transport, each with its exit code.
expect "a mutation needs a readable payload file" 2 "execution reserve: readable JSON file required" -- "${FWX[@]}" execution reserve "$TMP/no-such-payload.json"
printf 'not json\n' > "$TMP/not-json.json"
expect "a window payload that is not JSON is refused before the anchor is asked" 2 "execution window: $TMP/not-json.json is not a JSON reservation" -- "${FWX[@]}" execution window testbox "$TMP/not-json.json"
# Several JSON values are jq's stream, one wrapped line each: the anchor is asked, and its registry
# refuses the payload (exit 1), not the command line (2).
printf '{"a":1}\n{"b":2}\n' > "$TMP/two-json.json"
expect "a window payload of several JSON values is the registry's refusal, not a usage error" 1 "^EXECUTION REFUSED: Extra data: line 2 column 1" -- \
  "${FWX[@]}" execution window testbox "$TMP/two-json.json"
# A reader that went away: the verb dies of SIGPIPE as the shell did (141 under pipefail), with no
# traceback. The writer starts after its reader has exited, so the first write is the broken one.
env FLEET_BOXES="testbox other" sh -c 'sleep 1; exec "$0" execution list' "$FW" 2> "$TMP/epipe.err" | true
rc=${PIPESTATUS[0]}
[ "$rc" -eq 141 ] && [ ! -s "$TMP/epipe.err" ] && ok "a closed stdout ends the verb by SIGPIPE (141), silently" ||
  ko "a closed stdout: rc=$rc (want 141) -- $(cat "$TMP/epipe.err")"
expect "an unknown execution action is a usage error" 2 "execution: list, slot -- <command>" -- "${FWX[@]}" execution bogus
expect "an anchor that does not answer leaves the outcome unknown (exit 4)" 4 "^EXECUTION UNREACHABLE far-anchor: outcome unknown; reconcile before retrying dispatch$" -- \
  env FLEET_ANCHOR=far-anchor "${FWX[@]}" execution list
expect "conclude --from-run with no --box cannot resolve the host over an unreachable anchor" 4 "EXECUTION UNREACHABLE far-anchor: cannot resolve the request's execution host" -- \
  env FLEET_ANCHOR=far-anchor "${FWX[@]}" execution conclude --from-run "$run1" --request run-a --sha "$ran"
"${FWX[@]}" execution run "$(reqjson run-far)" >/dev/null || ko "could not reserve run-far (setup)"
expect "a run record on a box that does not answer concludes nothing (exit 4)" 4 "^FROM-RUN UNREACHABLE far-box: nothing concluded$" -- \
  env FLEET_BOXES="testbox other far-box" "$FW" execution conclude --from-run "$run1" --request run-far --sha "$ran" --box far-box
fixture_done run-far
# The base gate offers the checker the registry's INTEGRATION RECORDS for its target (ludics-lite
# #401): concluded records marked `"integration": true` for that repository, with a pass or fail at
# an exact SHA. An unmarked run, another repository's, and a timeout are not sources.
intreq() { # <id> <transport> <repository> <integration: true|-> -> a reservation payload file
  jq -n --arg id "$1" --arg t "$2" --arg repo "$3" --arg i "$4" '{request_id:$id, wave:"w", worker:"coordinator", transport:$t, issue:"o/r#1",
    purpose:"integration run at the merged tip", agent_host:"testbox", execution_host:"testbox", repository:$repo,
    requested_revision:"origin/master", kind:"correctness"} + (if $i == "true" then {integration: true} else {} end)' > "$TMP/$1.json"
  printf '%s' "$TMP/$1.json"
}
intdone() { # <id> <verdict>: conclude it at $ran
  jq -n --arg id "$1" --arg v "$2" --arg sha "$ran" --arg wt "$wt" '{request_id:$id, verdict:$v, log:"/dev/null",
    evidence:"fixture integration run", observed_sha:$sha, remote_checkout:$wt, handle:"fixture"}' > "$TMP/$1-done.json"
  "${FWX[@]}" execution conclude "$TMP/$1-done.json" >/dev/null || ko "could not conclude $1 (setup)"
}
# The coordinator's own correctness run WITHOUT `"integration": true` is a targeted batch as far
# as the gate is concerned (review round 2 of #401): only the explicit field makes a source. And
# int-a spells the repository in other letters, which is still the same GitHub repository (round 4).
# An integration run is its repository's verdict, so only a lease holding the repository makes one
# (ludics#1429): int-c's is refused until this lease holds o/r too.
expect "an integration run for a repository outside the lease is refused" 1 \
  "an integration run is its repository's verdict, and o/r is not in your lease \[example/project\]" -- \
  "${FWX[@]}" execution run "$(intreq int-c coordinator o/r true)"
"$FW" claim --repos o/r >/dev/null
for spec in "int-a coordinator Example/Project pass true" "int-b coordinator example/project pass -" \
  "int-c coordinator o/r fail true" "int-d coordinator example/project timeout true"; do
  read -r int_id int_t int_repo int_v int_i <<<"$spec"
  "${FWX[@]}" execution run "$(intreq "$int_id" "$int_t" "$int_repo" "$int_i")" >/dev/null || ko "could not reserve $int_id (setup)"
  intdone "$int_id" "$int_v"
done
: > "$BASE_CALL_LOG"
expect "the gate hands the checker its target's integration records" 0 "BASE GREEN" -- "$FW" gate --target-repo example/project
grep -Fq -- '--repo example/project base --wait=360 --interim --advisory-red FILE --integration-records ' "$BASE_CALL_LOG" && ok "...after the wait, as a file" || ko "no records file handed over: $(cat "$BASE_CALL_LOG")"
[ "$(grep -c '^records: ' "$BASE_CALL_LOG")" = 1 ] && grep -q "^records: $ran	pass	int-a	" "$BASE_CALL_LOG" && ok "...only the marked integration pass/fail for that repository" || ko "wrong records offered: $(cat "$BASE_CALL_LOG")"
# `execution integration-records` prints those same rows, for a last-green read (ludics-lite#811),
# and an unread registry is exit 3, never an empty list.
out=$("${FWX[@]}" execution integration-records example/project 2>&1); rc=$?
[ "$rc" = 0 ] && [ "$(printf '%s\n' "$out" | grep -c .)" = 1 ] && grep -q "^$ran	pass	int-a	" <<<"$out" \
  && ok "execution integration-records prints the gate's rows" || ko "integration-records rows (rc=$rc): $out"
out=$("${FWX[@]}" execution integration-records example/project --verdict pass --shas 2>&1); rc=$?
[ "$rc" = 0 ] && [ "$out" = "$ran" ] && ok "...and --verdict pass --shas the SHA alone" || ko "integration-records --shas (rc=$rc): $out"
expect "...and an anchor that does not answer is exit 3, unknown" 3 "could not be read; unknown, not empty" -- \
  env FLEET_ANCHOR=far-anchor "${FWX[@]}" execution integration-records example/project --shas
# An integration leg's record (ludics#964) goes to the checker with its leg and its box, a timeout too,
# which for a leg is a red; and a last-green read over legs must name one.
for spec in "int-l linux pass" "int-m macos timeout"; do
  read -r int_id int_leg int_v <<<"$spec"
  jq --arg leg "$int_leg" '. + {tip_run: true, integration_leg: $leg}' "$(intreq "$int_id" coordinator example/project true)" > "$TMP/$int_id-leg.json"
  "${FWX[@]}" execution run "$TMP/$int_id-leg.json" >/dev/null || ko "could not reserve $int_id (setup)"
  intdone "$int_id" "$int_v"
done
: > "$BASE_CALL_LOG"
expect "the gate hands the checker each integration leg's record" 0 "BASE GREEN" -- "$FW" gate --target-repo example/project
grep -q "^records: $ran	pass	int-l	[^	]*	linux	testbox$" "$BASE_CALL_LOG" && grep -q "^records: $ran	timeout	int-m	[^	]*	macos	testbox$" "$BASE_CALL_LOG" \
  && ok "...with its leg and box, a timed-out leg's too" || ko "wrong leg records offered: $(cat "$BASE_CALL_LOG")"
expect "a last-green read over legs without --leg is refused" 2 "name one with --leg" -- \
  "${FWX[@]}" execution integration-records example/project --verdict pass --shas
# (With no record for the target, the call carries no flag at all: the "base gate" section's
# exact call lines above pin that, since its gates ran before any record existed.)
# A record concluding while the checker reads is one its verdict did not see, so that green is not
# taken: the gate reads once more over the record (#982), and only a second such read refuses (review
# round 6 of #401). The shim concludes one mid-read.
: > "$BASE_CALL_LOG"
for int_id in int-e int-f int-g int-h; do
  env FLEET_BOX_CORRECTNESS_SLOTS="testbox=4" "${FWX[@]}" execution run "$(intreq "$int_id" coordinator example/project true)" >/dev/null || ko "could not reserve $int_id (setup)"
  jq -n --arg id "$int_id" --arg sha "$ran" --arg wt "$wt" '{request_id:$id, verdict:"fail", log:"/dev/null",
    evidence:"fixture integration run", observed_sha:$sha, remote_checkout:$wt, handle:"fixture"}' > "$TMP/$int_id-done.json"
done
queue="$TMP/conclude-queue"
printf '%s\n' "$TMP/int-e-done.json" > "$queue"
expect "a record concluded during the read makes the gate read once more" 0 "reading once more over it" -- \
  env SHIM_BASE_CONCLUDE="$queue" "$FW" gate --target-repo example/project
[ "$(grep -c -- ' base --wait=' "$BASE_CALL_LOG")" = 2 ] && ok "...two reads, no more" || ko "not two reads: $(cat "$BASE_CALL_LOG")"
[ "$(grep -c "^records: $ran	fail	int-e	" "$BASE_CALL_LOG")" = 1 ] && ok "...the second over the concluded record, which the first never saw" \
  || ko "the concluded record was not offered once: $(cat "$BASE_CALL_LOG")"
: > "$BASE_CALL_LOG"
printf '%s\n' "$TMP/int-f-done.json" > "$queue"
expect "...and a green is not kept when the record turns the second read red" 1 "base checker exit 1" -- \
  env SHIM_BASE_CONCLUDE="$queue" SHIM_BASE_RED_OVER=int-f "$FW" gate --target-repo example/project
printf '%s\n%s\n' "$TMP/int-g-done.json" "$TMP/int-h-done.json" > "$queue"
expect "a record concluded during the second read too refuses the green" 1 "neither verdict saw them all; re-run the gate" -- \
  env SHIM_BASE_CONCLUDE="$queue" "$FW" gate --target-repo example/project
: > "$BASE_CALL_LOG"
expect "...and the next read hands them over" 0 "BASE GREEN" -- "$FW" gate --target-repo example/project
grep -q "^records: $ran	fail	int-h	" "$BASE_CALL_LOG" && ok "...with the last record in the file" || ko "the concluded record was not offered: $(cat "$BASE_CALL_LOG")"
[ "$(grep -c -- ' base --wait=' "$BASE_CALL_LOG")" = 1 ] && ok "...in one read, nothing having concluded" || ko "not one read: $(cat "$BASE_CALL_LOG")"
# That refusal says "re-run the gate", so `gate --wait` (#872) is the re-run: it reads again.
for int_id in int-i int-j; do
  env FLEET_BOX_CORRECTNESS_SLOTS="testbox=4" "${FWX[@]}" execution run "$(intreq "$int_id" coordinator example/project true)" >/dev/null || ko "could not reserve $int_id (setup)"
  jq -n --arg id "$int_id" --arg sha "$ran" --arg wt "$wt" '{request_id:$id, verdict:"fail", log:"/dev/null",
    evidence:"fixture integration run", observed_sha:$sha, remote_checkout:$wt, handle:"fixture"}' > "$TMP/$int_id-done.json"
done
printf '%s\n%s\n' "$TMP/int-i-done.json" "$TMP/int-j-done.json" > "$queue"
expect "gate --wait reads again after a record concluded during both reads" 0 "BASE GREEN" -- \
  env SHIM_BASE_CONCLUDE="$queue" FLEET_GATE_REREAD_INTERVAL=0 "$FW" gate --target-repo example/project --wait 600
grep -q '^GATE WAIT native-worker: example/project default branch: read 1 refused for now (.*re-run the gate)' <<<"$out" \
  && ok "...one GATE WAIT line, naming it" || ko "no GATE WAIT for the concluded records: $out"
# An unreadable registry refuses the gate rather than withholding the source: a failed record
# there would outrank a green PR head (review round 3 of #401).
printf 'not json\n' > "$ISSUE_WAVE_STATE/executions/zz-broken.json"
: > "$BASE_CALL_LOG"
expect "an unreadable registry refuses the gate" 1 "the execution registry could not be read" -- "$FW" gate --target-repo example/project
[ -s "$BASE_CALL_LOG" ] && ko "the checker ran over an unread registry: $(cat "$BASE_CALL_LOG")" || ok "...before the checker is asked anything"
expect "...and ends gate --wait at once" 1 "the execution registry could not be read" -- \
  env FLEET_GATE_REREAD_INTERVAL=0 "$FW" gate --target-repo example/project --wait 600
grep -q 'GATE WAIT' <<<"$out" && ko "an unreadable registry was waited on: $out" || ok "...with no wait"
rm -f "$ISSUE_WAVE_STATE/executions/zz-broken.json"
}

section "execution conclude --from-bg-run" && {
need_lease
# ludics-lite#405: runs that are not test-run.sh records -- a machine-verify trip, a measurement
# script -- block under bg-run.sh, whose directory (`rc`, `log`, `pid`/`cpid`) is read
# here through bg-run.sh's own `wait --within 0`. Each directory below is a real bg-run.sh run
# (`new`, then `start`, which returns when the command does), except the ones whose state has to
# be staged: a live task, a killed one, one never started.
BG="$TMP/dispatcher/issue-wave/scripts/bg-run.sh"
bgdir() { # <name> <command...>: a finished bg-run.sh directory, its path on stdout
  local d
  d=$(bash "$BG" new "$TMP/bg runs/$1") || return 1; shift
  bash "$BG" start "$d" -- "$@" >/dev/null 2>&1
  printf '%s' "$d"
}
bgreq() { # <id> [agent host] -> a dispatched reservation on testbox, its worker on testbox unless named
  jq -n --arg id "$1" --arg agent "${2:-testbox}" '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#405",
    purpose:"bg-run fixture", agent_host:$agent, execution_host:"testbox", repository:"o/r", requested_revision:"origin/main",
    kind:"correctness"}' > "$TMP/$1.json"
  setup_step "could not dispatch $1 (setup)" "${FWB[@]}" execution run "$TMP/$1.json"
}
FWB=(env FLEET_BOXES="testbox other" SHIM_SSH_LOCAL=other "$FW")
sha=$(printf 'b%.0s' $(seq 40))
bgc() { # <id> <dir> [flags...]: dispatch <id>, then conclude it from <dir>
  local id="$1" dir="$2"; shift 2
  bgreq "$id" && "${FWB[@]}" execution conclude --from-bg-run "$dir" --request "$id" --sha "$sha" "$@"
}
# #1012: the same piped detached batch on both sides of admission. A warning must never
# precede a refusal; after admission it stays advisory, even beside refusal text from the test.
piped_batch=(sh -c 'printf "%s\n" "EXECUTION SLOT REFUSED testbox: printed by test" pipeline-ran | cat; exit 1')
jq -n '{request_id:"bg-measure", wave:"w", worker:"bg-measure", transport:"subagent", issue:"o/r#988",
  purpose:"refusal fixture", agent_host:"testbox", execution_host:"testbox", repository:"o/r",
  requested_revision:"origin/main", kind:"measurement"}' > "$TMP/bg-measure.json"
"${FWB[@]}" execution reserve "$TMP/bg-measure.json" >/dev/null || ko "reserve refusal fixture"
"${FWB[@]}" execution slot --bg "$TMP/bg refused" --cpu --wait 0 -- "${piped_batch[@]}" >/dev/null || ko "spawn refusal fixture"
refused_dir="$TMP/bg refused/run-1"
expect "the refused slot wrapper finishes" 0 '^rc=1' -- bash "$BG" wait "$refused_dir" --within 30
[ "$(cat "$refused_dir/rc")" = 1 ] &&
  grep -q '^EXECUTION SLOT REFUSED testbox:' <<<"$(head -n 1 "$refused_dir/log")" && ok "slot refused before launching the batch" || ko "missing real slot refusal"
if grep -Eq '^(EXECUTION SLOT WARNING |pipeline-ran$)' "$refused_dir/log"; then
  ko "a refused piped batch warned or ran"
else ok "a refused piped batch neither warns nor runs"; fi
fixture_done bg-measure
expect "a slot-refused batch concludes not-launched" 0 '"verdict": "not-launched"' -- bgc bg-refused "$refused_dir"
grep -q 'EXECUTION SLOT REFUSED testbox:' <<<"$out" && ok "the conclusion names the refusal" || ko "refusal missing from evidence: $out"
"${FWB[@]}" execution slot --bg "$TMP/bg printed refusal" --cpu --wait 0 -- "${piped_batch[@]}" >/dev/null || ko "spawn admitted fixture"
printed_dir="$TMP/bg printed refusal/run-1"
expect "the admitted batch finishes with its own failure" 0 '^rc=1' -- bash "$BG" wait "$printed_dir" --within 30
[ "$(grep -c '^EXECUTION SLOT WARNING testbox: shell pipeline without recognised pipefail' "$printed_dir/log")" = 1 ] &&
  ok "the admitted piped batch keeps one warning" || ko "missing or repeated pipeline warning"
grep -q '^pipeline-ran$' "$printed_dir/log" && ok "the admitted pipeline ran" || ko "the admitted pipeline did not run"
expect "a warned pipeline printing refusal text still concludes fail" 0 '"verdict": "fail"' -- bgc bg-printed-refusal "$printed_dir"
ok_dir=$(bgdir pass sh -c 'echo building; echo "exit: 1 (a test named exit)"; echo "x: ssh exit: 5"')
expect "a bg-run that returned 0 concludes as pass" 0 '"verdict": "pass"' -- bgc bg-pass "$ok_dir"
for want in "\"observed_sha\": \"$sha\"" "\"handle\": \"bg-run:testbox:$ok_dir\"" "\"log\": \"testbox:$ok_dir/log\"" \
  "rc=0; the command returned; revision $sha as reported by the worker" "\"remote_checkout\": \"not recorded (bg-run keeps no checkout"; do
  grep -Fq -- "$want" <<<"$out" && ok "...recorded $want" || ko "missing $want in $out"
done
grep -q "runner sentinel" <<<"$out" && ko "a line outside the sentinel grammar was read as one: $out" || ok "...reading neither a sentinel with trailing text nor a transport line as the runner's"
expect "a retry of that conclusion (its answer lost) composes the same payload, which the registry takes as a harmless retry" 0 '"state": "concluded"' -- \
  "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-pass --sha "$sha"
expect "the runner's nonzero sentinel wins over a 0 rc: fail" 0 "runner sentinel 'runner: exit: 1'" -- bgc bg-sent1 "$(bgdir sent1 sh -c 'echo "runner: exit: 1"; echo tail output')"
grep -q '"verdict": "fail"' <<<"$out" && ok "...as fail" || ko "a failing sentinel under rc 0 did not read as fail: $out"
expect "a zero sentinel does not rescue a nonzero rc: fail" 0 '"verdict": "fail"' -- bgc bg-sent0 "$(bgdir sent0 sh -c 'echo "exit: 0"; exit 1')"
expect "the LAST sentinel is the runner's: a cap is timeout" 0 '"verdict": "timeout"' -- bgc bg-cap "$(bgdir cap sh -c 'echo "exit: 1"; echo "machine-verify: exit: 142"; echo "machine-verify: ssh exit: 142"; exit 142')"
expect "rc 124 (timeout(1)) concludes as timeout" 0 '"verdict": "timeout"' -- bgc bg-124 "$(bgdir t124 sh -c 'exit 124')"
expect "a signal death concludes as cancelled" 0 '"verdict": "cancelled"' -- bgc bg-term "$(bgdir term sh -c 'kill -TERM $$')"
expect "any other status concludes as fail, with the given evidence and checkout" 0 '"evidence": "sweep red"' -- \
  bgc bg-fail "$(bgdir fail sh -c 'exit 3')" --evidence "sweep red" --checkout "testbox:/w/verify (removed)"
grep -q '"verdict": "fail"' <<<"$out" && grep -Fq '"remote_checkout": "testbox:/w/verify (removed)"' <<<"$out" && ok "...as fail, naming the checkout given" || ko "exit 3 or --checkout misread: $out"
# The box that drove the run over ssh holds the directory; the conclusion names it.
expect "a directory read on the box that drove the run concludes, naming that box" 0 "read on other, which drove the run on testbox" -- bgc bg-drove "$ok_dir" --box other
grep -Fq "\"log\": \"other:$ok_dir/log\"" <<<"$out" && ok "...in the log it cites" || ko "the driving box is missing from the log: $out"
# #1043: without --box, the directory is looked for on the record's agent host too, where a native
# worker's `bg-run.sh spawn` of an `execution leg` leaves it, and read on the one box holding it.
# testbox and other share this filesystem, so a directory here is on both of them: refused, never
# concluded from either. The agent-host-only case is the unit suite's (FromBgRunBox).
bgreq bg-leg-far far-box
expect "without --box, an agent host that does not answer concludes nothing, the execution host's directory included" 4 \
  "^FROM-BG-RUN UNREACHABLE far-box: nothing concluded (no --box: .* is looked for on testbox and far-box; --box <box> reads that box alone)$" -- \
  env FLEET_BOXES="testbox other far-box" SHIM_SSH_LOCAL=other "$FW" execution conclude --from-bg-run "$ok_dir" --request bg-leg-far --sha "$sha"
expect "...and one outside the roster is not read" 0 '"handle": "bg-run:testbox:' -- \
  "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-leg-far --sha "$sha"
bgreq bg-leg other
expect "without --box, a directory on both the execution host and the agent host is refused" 1 \
  "^FROM-BG-RUN REFUSED: a run directory .* is on both testbox and other; --box <box> names the one whose run it is; nothing concluded$" -- \
  "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-leg --sha "$sha"
expect "...a directory on neither is refused, naming both" 1 "^FROM-BG-RUN REFUSED: no run directory .*/nope on testbox or other$" -- \
  "${FWB[@]}" execution conclude --from-bg-run "$TMP/bg runs/nope" --request bg-leg --sha "$sha"
expect "...and an explicit --box reads that box alone, as before" 0 "read on other, which drove the run on testbox\"" -- \
  "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-leg --sha "$sha" --box other
# ludics#1063, THE RUN'S REQUEST, through the real far side: a directory whose request file names the
# request concludes, saying so; one naming another is refused, naming both; a malformed one is
# refused. Both boxes read one file here, so a bound directory on both is two bound, still refused;
# one box's file settling it is the unit suite's (FromBgRunBox), whose boxes answer apart.
req_dir=$(bgdir req sh -c 'exit 0') && printf 'bg-req\n' > "$req_dir/request" || ko "could not stage a bound directory (setup)"
expect "a directory bound to its request by its request file concludes" 0 "its request file binds $req_dir on testbox to bg-req" -- \
  bgc bg-req "$req_dir" --box testbox
expect "...one read for another request is refused, naming both" 1 \
  "^FROM-BG-RUN REFUSED: '$req_dir' on testbox is request bg-req's run (its request file names it), not bg-req2's; nothing concluded$" -- \
  bgc bg-req2 "$req_dir" --box testbox
fixture_done bg-req2
both_dir=$(bgdir req3 true) && printf 'bg-req3\n' > "$both_dir/request" || ko "could not stage a directory bound on both boxes (setup)"
bgreq bg-req3 other
expect "...one bound on both boxes (one filesystem here) stays refused, naming what each says" 1 \
  "^FROM-BG-RUN REFUSED: a run directory .* is on both testbox and other (its request file: on testbox names bg-req3, on other names bg-req3); --box" -- \
  "${FWB[@]}" execution conclude --from-bg-run "$both_dir" --request bg-req3 --sha "$sha"
fixture_done bg-req3
bad_dir=$(bgdir reqbad true) && printf 'bg-reqbad' > "$bad_dir/request" || ko "could not stage a malformed request file (setup)"
expect "...and a malformed request file is refused" 1 "^FROM-BG-RUN REFUSED: '$bad_dir/request' on testbox is not one line naming a request; nothing concluded$" -- \
  bgc bg-reqbad "$bad_dir" --box testbox
fixture_done bg-reqbad
# A checkout already on the record is kept when --checkout is absent, and replaced when it is given.
bgreq bg-rec && jq -n '{request_id:"bg-rec", state:"running", evidence:"fixture", remote_checkout:"/rec/wt"}' > "$TMP/bg-rec-rec.json" &&
  "${FWB[@]}" execution record "$TMP/bg-rec-rec.json" >/dev/null || ko "could not record bg-rec's checkout (setup)"
expect "a checkout the record already carries is kept" 0 '"remote_checkout": "/rec/wt"' -- "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-rec --sha "$sha"
bgreq bg-rec2 && jq -n '{request_id:"bg-rec2", state:"running", evidence:"fixture", remote_checkout:"/rec/wt"}' > "$TMP/bg-rec2-rec.json" &&
  "${FWB[@]}" execution record "$TMP/bg-rec2-rec.json" >/dev/null || ko "could not record bg-rec2's checkout (setup)"
expect "...and an explicit --checkout replaces it" 0 '"remote_checkout": "/named/wt"' -- "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-rec2 --sha "$sha" --checkout /named/wt
# Staged states: bg-run.sh's own verdicts, never re-derived here.
d="$TMP/bg runs/died"; mkdir -p "$d"; sh -c 'exit 0' & gone=$!; wait "$gone"; printf '%s\n\n' "$gone" > "$d/pid"; : > "$d/log"
expect "a task killed before the command returned (DIED) is refused, never concluded" 1 "FROM-BG-RUN REFUSED: bg-run.sh wait: DIED" -- bgc bg-died "$d"
fixture_done bg-died
# ludics-lite#638: the same dead task with the marker `bg-run.sh stop` leaves reads STOPPED, which
# concludes as cancelled; a log sentinel there is not read.
d="$TMP/bg runs/stopped"; mkdir -p "$d"; sh -c 'exit 0' & gone=$!; wait "$gone"; printf '%s\n\n' "$gone" > "$d/pid"
printf 'exit: 0\n' > "$d/log"; printf 'process group %s\n' "$gone" > "$d/stopped"
expect "a run bg-run.sh stop ended (STOPPED) concludes as cancelled" 0 '"verdict": "cancelled"' -- bgc bg-stopped "$d"
grep -Fq "STOPPED by bg-run.sh stop before the command returned, no process of it left; revision $sha" <<<"$out" \
  && ok "...saying so in its evidence" || ko "the stopped conclusion's evidence: $out"
d="$TMP/bg runs/live"; mkdir -p "$d"; printf '%s\n\n' "$$" > "$d/pid"
expect "a live task (RUNNING) is refused" 1 "FROM-BG-RUN REFUSED: bg-run.sh wait: RUNNING" -- bgc bg-live "$d"
d="$TMP/bg runs/never"; mkdir -p "$d"
expect "a directory no task claimed (STARTING) is refused" 1 "FROM-BG-RUN REFUSED: bg-run.sh wait: STARTING" -- "${FWB[@]}" execution conclude --from-bg-run "$d" --request bg-live --sha "$sha"
expect "a missing directory is refused" 1 "FROM-BG-RUN REFUSED: no run directory" -- "${FWB[@]}" execution conclude --from-bg-run "$TMP/bg runs/nope" --request bg-live --sha "$sha"
expect "an unknown request is refused before any box is read" 1 "unknown request_id bg-zz" -- "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-zz --sha "$sha"
expect "--from-bg-run needs an absolute directory" 2 "must be absolute" -- "${FWB[@]}" execution conclude --from-bg-run bg/x --request bg-live --sha "$sha"
expect "--from-bg-run needs the request id" 2 "--request <id> required" -- "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --sha "$sha"
expect "--from-bg-run needs the revision that ran" 2 "--sha <full commit SHA> required" -- "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-live
expect "--from-bg-run refuses a stray flag" 2 "conclude --from-bg-run <run-dir>" -- "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-live --sha "$sha" --oops
expect "a directory on a box that does not answer concludes nothing (exit 4)" 4 "^FROM-BG-RUN UNREACHABLE far-box: nothing concluded$" -- \
  env FLEET_BOXES="testbox other far-box" SHIM_SSH_LOCAL=other "$FW" execution conclude --from-bg-run "$ok_dir" --request bg-live --sha "$sha" --box far-box
expect "...nor does one whose anchor does not answer" 4 "EXECUTION UNREACHABLE far-anchor: cannot resolve the request's execution host" -- \
  env FLEET_ANCHOR=far-anchor "${FWB[@]}" execution conclude --from-bg-run "$ok_dir" --request bg-live --sha "$sha"
"$FW" execution list | jq -e '[.[] | select(.request_id == "bg-live") | .state] == ["launching"]' >/dev/null && ok "every refusal left the assignment dispatched" || ko "a refusal changed bg-live"
fixture_done bg-live
}

section "execution tip-run" && {
need_lease
# ludics-lite#615: one integration-loop run in one call. Each case drives the real far side on
# testbox (local), a real clone and a real detached bg-run, and reads the registry it left.
BG="$TMP/dispatcher/issue-wave/scripts/bg-run.sh"
torigin="$TMP/tip origin.git"; tsrc="$TMP/tip src"; tco="$TMP/tip co"
git init -q --bare "$torigin" && git init -q -b main "$tsrc" && echo one > "$tsrc/f" &&
  git -C "$tsrc" add f && git -C "$tsrc" commit -q -m one && git -C "$tsrc" remote add origin "$torigin" &&
  git -C "$tsrc" push -q origin main && git -C "$torigin" symbolic-ref HEAD refs/heads/main && git clone -q "$torigin" "$tco" || ko "could not stage the tip-run repositories (setup)"
# The tip lands after the checkout was cloned, so the first run has to fetch it.
echo two > "$tsrc/f" && git -C "$tsrc" commit -q -am two && git -C "$tsrc" push -q origin main || ko "could not push the tip (setup)"
tip=$(git -C "$tsrc" rev-parse HEAD)
absent=$(printf 'c%.0s' $(seq 40))   # a commit no repository here has
tipreq() { # <id> [sha] [jq object to add] -> a loop run's request on testbox
  local more='{}'; [ -z "${3:-}" ] || more=$3
  jq -n --arg id "$1" --arg sha "${2:-$tip}" --argjson more "$more" '{request_id:$id, wave:"w", worker:"coordinator",
    transport:"coordinator", purpose:"o/r integration, GPU integration loop, cuda: fixture", agent_host:"testbox",
    execution_host:"testbox", repository:"o/r", requested_revision:$sha, kind:"correctness"} + $more' > "$TMP/$1.json"
  printf '%s' "$TMP/$1.json"
}
state_of() { "$FW" execution list | jq -r --arg id "$1" '.[] | select(.request_id == $id) | "\(.state) \(.verdict // "-")"'; }
# Two slots, one of them the GPU token, as rog-nv-linux has four and two.
FWT=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=2" FLEET_BOX_GPU_TOKENS="testbox=1" "$FW")
# A worker's standing reservation on the box is no reason to yield: its batches take slots as they run.
jq -n '{request_id:"tip-stand", wave:"w", worker:"w1", transport:"subagent", issue:"o/r#1", purpose:"iterate",
  agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness", standing:true, checkout:"/wt/fixture"}' > "$TMP/tip-stand.json"
setup_step "could not take the standing reservation (setup)" "${FWT[@]}" execution run "$TMP/tip-stand.json"
expect "a loop run starts at the tip, beside a standing reservation, on a GPU token" 0 "^TIP-RUN STARTED tip-a testbox $tip /" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-a)" --checkout "$tco" -- sh -c 'echo "ran at $(git rev-parse HEAD)"; echo "exit: 0"'
tdir=$(sed -n "s/^TIP-RUN STARTED tip-a testbox $tip //p" <<<"$out")
case "$tdir" in "$ISSUE_WAVE_STATE/tip-runs/"*) ok "...in a run directory under the state's tip-runs by default" ;; *) ko "run directory: '$tdir' -- $out" ;; esac
bash "$BG" wait "$tdir" --within 30 >/dev/null
grep -q "GPU token 1 of 1 held for: " "$tdir/log" && grep -Fq "ran at $tip" "$tdir/log" && ok "...the command ran in the checkout, fetched and detached at the tip, holding the token" ||
  ko "the run's log: $(cat "$tdir/log" 2>/dev/null)"
"$FW" execution list | jq -e --arg d "$tdir" --arg tip "$tip" --arg co "$tco" '.[] | select(.request_id == "tip-a") |
  .state == "running" and .observed_sha == $tip and .remote_checkout == $co and .handle == "bg-run:testbox:\($d)" and .log == "testbox:\($d)/log"' >/dev/null &&
  ok "...and recorded it running, with its revision, checkout, handle and log" || ko "tip-a's record: $("$FW" execution list | jq -c '.[] | select(.request_id == "tip-a")')"
expect "...which concludes from its bg-run directory" 0 '"verdict": "pass"' -- "${FWT[@]}" execution conclude --from-bg-run "$tdir" --request tip-a --sha "$tip"
expect "a request id the registry holds is never run again" 1 "^TIP-RUN NOT STARTED tip-a: the registry already holds it (concluded); a loop run takes a fresh request id$" -- \
  "${FWT[@]}" execution tip-run "$TMP/tip-a.json" --checkout "$tco" -- echo never
# ludics-lite#616: --tip reads the revision off GitHub, and --wait <id> concludes the run off its
# record alone, so the id and the directory waited on cannot drift apart.
printf 'main %s\n' "$tip" > "$TMP/tip-heads"
jq 'del(.requested_revision)' "$(tipreq tip-i)" > "$TMP/tip-i-tip.json"
expect "--tip runs the commit the branch names on GitHub now" 0 "^TIP-RUN STARTED tip-i testbox $tip /" -- \
  env SHIM_GH_HEADS="$TMP/tip-heads" "${FWT[@]}" execution tip-run "$TMP/tip-i-tip.json" --tip main --checkout "$tco" --cpu -- sh -c 'sleep 10; echo "exit: 0"'
tdir=$(sed -n "s/^TIP-RUN STARTED tip-i testbox $tip //p" <<<"$out")
grep -Fq "TIP-RUN TIP tip-i: main is $tip in o/r on GitHub now" <<<"$out" && ok "...saying which commit the tip was" || ko "no TIP line: $out"
"$FW" execution list | jq -e --arg tip "$tip" '.[] | select(.request_id == "tip-i") | .request.requested_revision == $tip' >/dev/null &&
  ok "...and recording it as the request's revision" || ko "tip-i's request: $("$FW" execution list | jq -c '.[] | select(.request_id == "tip-i") | .request')"
expect "--wait on a run still going says RUNNING (exit 3), concluding nothing" 3 "^TIP-RUN RUNNING tip-i testbox /.*: RUNNING after [0-9][0-9]* s of --within 0$" -- \
  "${FWT[@]}" execution tip-run --wait tip-i --within 0
expect "--wait blocks on it and concludes it, from the request id alone" 0 "^TIP-RUN CONCLUDED tip-i pass testbox $tip /" -- \
  "${FWT[@]}" execution tip-run --wait tip-i --within 60
grep -Fxq "TIP-RUN CONCLUDED tip-i pass testbox $tip $tdir" <<<"$out" && ok "...naming the directory the start printed" || ko "the conclusion line: $out"
jq -se --arg co "$tco" 'map(select(.request == "tip-i")) | length == 1 and .[0].checkout == $co and (.[0].command | startswith("sh -c "))' \
  "$HOME/.local/state/fleet-execution-slots/testbox/batches.jsonl" >/dev/null &&
  ok "...its slot's line naming the request, its checkout and the command alone (ludics#2121)" ||
  ko "the batch log: $(tail -n 3 "$HOME/.local/state/fleet-execution-slots/testbox/batches.jsonl")"
# The anchor is lost once the conclusion has landed (ludics#1528): the read-back's verdict is unknown, and
# ssh's own reason is on stderr.
lose_after() { # <word>: SHIM_SSH_DROPS for the far sides after the first one given the word
  rm -f "$TMP/anchor-lost"
  printf 'case "$*" in *%s*) : > "%s"; false ;; *) [ -e "%s" ] ;; esac' "$1" "$TMP/anchor-lost" "$TMP/anchor-lost"
}
lose_from() { lose_after "$1" | sed 's/ false ;;/ ;;/'; } # and that one too
anchor_lost=(env FLEET_ANCHOR=other SHIM_SSH_LOCAL=other)
expect "a run whose conclusion the anchor is lost after" 0 "^TIP-RUN STARTED tip-lost testbox $tip /" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-lost)" --checkout "$tco" --cpu -- echo ran
"${anchor_lost[@]}" SHIM_SSH_DROPS="$(lose_after conclude)" "${FWT[@]}" execution tip-run --wait tip-lost --within 60 > "$TMP/lost-out" 2> "$TMP/ssh-reason"; rc=$?
[ "$rc" = 4 ] && grep -q "^TIP-RUN UNKNOWN tip-lost: concluded (above), but its record could not be read back; " "$TMP/lost-out" &&
  grep -q "^Connection to other closed by remote host\.$" "$TMP/ssh-reason" &&
  ok "...whose read-back is lost is unknown, with ssh's reason" || ko "a lost read-back (rc=$rc): $(cat "$TMP/lost-out" "$TMP/ssh-reason")"
expect "...and a second --wait reads the verdict again" 0 "^TIP-RUN CONCLUDED tip-i pass testbox $tip /" -- \
  "${FWT[@]}" execution tip-run --wait tip-i
expect "--wait --tip says when the tip is still the run's" 0 "^TIP-RUN TIP main $tip current$" -- \
  env SHIM_GH_HEADS="$TMP/tip-heads" "${FWT[@]}" execution tip-run --wait tip-i --tip main
printf 'main %s\n' "$absent" >> "$TMP/tip-heads"
expect "...and when it has moved past it, the next run to start" 0 "^TIP-RUN TIP main $absent moved$" -- \
  env SHIM_GH_HEADS="$TMP/tip-heads" "${FWT[@]}" execution tip-run --wait tip-i --tip main
printf 'main %s\n' "$tip" > "$TMP/tip-heads"
expect "--wait on an unknown request is refused" 1 "^TIP-RUN REFUSED tip-zz: the registry holds no such request$" -- "${FWT[@]}" execution tip-run --wait tip-zz
expect "--wait on a record no tip-run started is refused" 1 "^TIP-RUN REFUSED tip-stand: it is launching, not a run tip-run started" -- "${FWT[@]}" execution tip-run --wait tip-stand
expect "--tip beside a named revision is refused" 2 "--tip reads the revision, so the payload names no requested_revision" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-j)" --tip main --checkout "$tco" -- echo never
jq 'del(.requested_revision)' "$TMP/tip-j.json" > "$TMP/tip-j-tip.json"
expect "a branch GitHub does not have starts nothing" 1 "^TIP-RUN NOT STARTED tip-j: the tip of gone in o/r could not be read (above); nothing reserved$" -- \
  env SHIM_GH_HEADS="$TMP/tip-heads" "${FWT[@]}" execution tip-run "$TMP/tip-j-tip.json" --tip gone --checkout "$tco" -- echo never
[ -z "$(state_of tip-j)" ] && ok "...reserving nothing" || ko "tip-j was reserved: $(state_of tip-j)"
# ludics-lite#793: a GPU-loop request (its purpose `GPU integration loop, <backend>:`) runs only a
# command pinning that backend, by the project's .github/fleet-leg at the commit, read on the box
# (one commit on a side branch, which the run fetches). #714: --id-prefix allocates the id, one past
# the highest number the registry holds under it (2 is left a gap).
git -C "$tsrc" checkout -q -b pins && mkdir -p "$tsrc/.github" && printf '# fixture\npin-env OCANNL_BACKEND\npin-flag --expect-backend\n' > "$tsrc/.github/fleet-leg" &&
  git -C "$tsrc" add .github/fleet-leg && git -C "$tsrc" commit -q -m pins && git -C "$tsrc" push -q origin pins &&
  git -C "$tsrc" checkout -q main || ko "could not stage the pins commit (setup)"
pinned=$(git -C "$tsrc" rev-parse pins)
loopreq() { tipreq "$1" "$2" "{\"purpose\":\"GPU integration loop, $3: fixture\"}"; } # <id> <sha> <backend>
expect "a GPU-loop run whose command pins no backend is refused" 1 "^TIP-RUN NOT STARTED w-gpu-testbox-1: this run is the cuda backend's, but its command pins no backend, and .github/fleet-leg asks for one of: env OCANNL_BACKEND=<backend>, --expect-backend <backend>; pin cuda" -- \
  "${FWT[@]}" execution tip-run "$(loopreq w-gpu-testbox-1 "$pinned" cuda)" --checkout "$tco" -- sh -c 'echo never'
[ "$(state_of w-gpu-testbox-1)" = "concluded not-launched" ] && ok "...concluding what it reserved not-launched" || ko "w-gpu-testbox-1: $(state_of w-gpu-testbox-1)"
expect "...and so is one pinning another backend" 1 "^TIP-RUN NOT STARTED w-gpu-testbox-3: this run is the cuda backend's, but its command pins another (OCANNL_BACKEND=hip) (.github/fleet-leg at $pinned)$" -- \
  "${FWT[@]}" execution tip-run "$(loopreq w-gpu-testbox-3 "$pinned" cuda)" --checkout "$tco" -- env OCANNL_BACKEND=hip sh -c 'echo never'
expect "...and one at a commit whose project states no pin" 1 "^TIP-RUN NOT STARTED tip-k: this run is the cuda backend's (its purpose or --pin-backend), but $tip has no .github/fleet-leg" -- \
  "${FWT[@]}" execution tip-run "$(loopreq tip-k "$tip" cuda)" --checkout "$tco" -- env OCANNL_BACKEND=cuda sh -c 'echo never'
[ "$(git -C "$tco" rev-parse HEAD)" != "$pinned" ] && ok "...each before the checkout moved to the commit" || ko "the checkout moved to $pinned"
# THE PINNED CC LOOP (ludics#1705): a cc-loop run, whose purpose names no backend, is checked the same
# way on the box under --pin-backend, and its record is never marked.
expect "a cc-loop run under --pin-backend whose command pins another backend is refused" 1 "^TIP-RUN NOT STARTED tip-pcc: this run is the cc backend's, but its command pins another (OCANNL_BACKEND=hip) (.github/fleet-leg at $pinned)$" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-pcc "$pinned" '{"purpose":"o/r cc integration loop: fixture"}')" --checkout "$tco" --pin-backend cc -- env OCANNL_BACKEND=hip sh -c 'echo never'
[ "$(state_of tip-pcc)" = "concluded not-launched" ] && [ "$("$FW" execution list | jq -r '.[] | select(.request_id == "tip-pcc") | has("pinned_backend")')" = false ] &&
  ok "...concluded not-launched and unmarked" || ko "tip-pcc: $(state_of tip-pcc)"
jq 'del(.request_id)' "$(loopreq w-gpu-testbox-x "$pinned" cuda)" > "$TMP/tip-alloc.json"
expect "--id-prefix allocates one past the highest id held, and a pinned GPU-loop run starts" 0 "^TIP-RUN STARTED w-gpu-testbox-4 testbox $pinned /" -- \
  "${FWT[@]}" execution tip-run "$TMP/tip-alloc.json" --checkout "$tco" --id-prefix w-gpu-testbox --full-loop -- env OCANNL_BACKEND=cuda sh -c 'echo "backend $OCANNL_BACKEND"; echo "exit: 0"'
grep -q "^TIP-RUN ID w-gpu-testbox-4: allocated under w-gpu-testbox-" <<<"$out" && ok "...saying which id it took" || ko "no ID line: $out"
expect "...which --wait concludes under that id" 0 "^TIP-RUN CONCLUDED w-gpu-testbox-4 pass testbox $pinned /" -- \
  "${FWT[@]}" execution tip-run --wait w-gpu-testbox-4 --within 60
grep -Fxq "backend cuda" "$(sed -n "s/^TIP-RUN CONCLUDED w-gpu-testbox-4 pass testbox $pinned //p" <<<"$out")/log" && ok "...having run the command as given" || ko "w-gpu-testbox-4's log lacks the backend line"
# ludics#1158 (registry.py, THE LOOP'S COVERAGE): a targeted GPU rerun, no --full-loop, at the
# same commit, still past the backend pin.
expect "a GPU-loop run without --full-loop starts past the same pin" 0 "^TIP-RUN STARTED w-gpu-testbox-5 testbox $pinned /" -- \
  "${FWT[@]}" execution tip-run "$TMP/tip-alloc.json" --checkout "$tco" --id-prefix w-gpu-testbox -- env OCANNL_BACKEND=cuda sh -c 'echo "exit: 0"'
expect "...and --wait concludes it" 0 "^TIP-RUN CONCLUDED w-gpu-testbox-5 pass testbox $pinned /" -- \
  "${FWT[@]}" execution tip-run --wait w-gpu-testbox-5 --within 60
# The backend mark (registry.py, THE BACKEND MARK): the started GPU-loop runs' records say which
# pin was checked and whether the run was the loop's full command; the refused ones and a cc-loop
# run (tip-i) carry neither, so the last-green read (issue-wave's integration-loop.md) takes only
# the full one.
marks=$("$FW" execution list | jq -r '[.[] | select(.request_id | test("^(w-gpu-testbox-[0-9]+|tip-i|tip-k)$")) | "\(.request_id)=\(.pinned_backend // "-"),\(if has("full_loop") then .full_loop else "-" end)"] | sort | join(" ")')
[ "$marks" = "tip-i=-,- tip-k=-,- w-gpu-testbox-1=-,- w-gpu-testbox-3=-,- w-gpu-testbox-4=cuda,true w-gpu-testbox-5=cuda,false" ] && ok "...marked pinned_backend cuda with its coverage, and no run not started or not a GPU loop's is" || ko "the backend marks: $marks"
out=$("${FWT[@]}" execution integration-records o/r --pinned-backend cuda --verdict pass 2>&1); rc=$?
[ "$rc" = 0 ] && [ "$(cut -f3 <<<"$out")" = "w-gpu-testbox-4" ] && ok "...and the backend's last-green candidates are the full-loop pass alone" || ko "integration-records --pinned-backend cuda (rc=$rc): $out"
# ludics#941 (tiprun.py, THE COVERAGE): the same runs read back, the narrowed one never counted.
jq -n --arg d "$TMP" '{wave:"w",repository:"o/r",checkout:($d+"/none"),worker_prefix:"w",agent_host:"testbox",transport:"subagent",kind:"claude",
  standing_purpose:"x",loops:{m:{box:"testbox",purpose:"GPU integration loop, metal: tip",checkout:"/c",tip:"main",command:["x"]}}}' > "$TMP/coverage.json"
# GitHub's search for the wave's first merge (THE FIRST MERGE): FIRST_MERGE, or none yet.
mkdir "$TMP/coverage-bin" && cat > "$TMP/coverage-bin/gh" <<'COVERAGE_GH' && chmod +x "$TMP/coverage-bin/gh" || ko "could not write the search's gh (setup)"
#!/usr/bin/env bash
case "$*" in "api --hostname github.com search/issues?q="*"is%3Amerged%20head%3Aclaude%2Fw-%20"*) printf '%s\n' "${FIRST_MERGE:-}" ;; *) echo "coverage gh: unexpected call: $*" >&2; exit 2 ;; esac
COVERAGE_GH
expect "tip-run --coverage counts the full-loop run alone" 0 "^TIP-RUN COVERAGE metal overdue=no newest=- .* since=cuda:1$" -- \
  env PATH="$TMP/coverage-bin:$PATH" FIRST_MERGE=2000-01-01T00:00:00Z "${FWT[@]}" execution tip-run --coverage "$TMP/coverage.json"
expect "...and none before the wave's first merge" 0 "^TIP-RUN COVERAGE metal overdue=no newest=- .* since=cuda:0$" -- \
  env PATH="$TMP/coverage-bin:$PATH" "${FWT[@]}" execution tip-run --coverage "$TMP/coverage.json"
# ludics#2055: a wave file's Metal and multidev_cc loops, each driven through one real run and
# then stopped. The one that needs no GPU takes no token, and the coverage reads both.
mkdir "$TMP/backend-loops" && jq --arg co "$tco" 'def loop($b): {box:"testbox",
    purpose:"GPU integration loop, \($b): tip",checkout:$co,tip:"pins",poll:1,command:["env","OCANNL_BACKEND=\($b)","true"]};
  .loops = {metal:loop("metal"), multidev:(loop("multidev_cc") + {cpu:true,overdue_after:6})}' "$TMP/coverage.json" > "$TMP/backend-loops/wave.json" &&
  printf 'pins %s\n' "$pinned" > "$TMP/pins-heads" || ko "could not write the backend loops' wave file (setup)"
for pair in "metal 1 of 2, GPU token 1 of 1" "multidev 2 of 2"; do
  name=${pair%% *}
  env SHIM_GH_HEADS="$TMP/pins-heads" "${FWT[@]}" wave loop "$TMP/backend-loops/wave.json" "$name" > "$TMP/backend-loops/$name.out" 2>&1 & driver=$!
  for _ in $(seq 300); do grep -q "LOOP $name PASS " "$TMP/backend-loops/$name.out" && break; kill -0 "$driver" 2>/dev/null || break; sleep 0.2; done
  : > "$TMP/backend-loops/loops.stop"; wait "$driver"; rc=$?
  [ "$rc" = 0 ] && grep -q "LOOP $name PASS w-$name-1 at $pinned$" "$TMP/backend-loops/$name.out" && ok "wave loop drives the wave file's $name loop" ||
    ko "the $name loop (rc=$rc): $(cat "$TMP/backend-loops/$name.out")"
  tdir=$("$FW" execution list | jq -r --arg id "w-$name-1" '.[] | select(.request_id == $id) | .handle | sub("^bg-run:testbox:"; "")')
  grep -q "^EXECUTION SLOT testbox: slot ${pair#* } held for: " "$tdir/log" && ok "...in slot ${pair#* }" || ko "$name's log: $(cat "$tdir/log" 2>/dev/null)"
  rm -f "$TMP/backend-loops/loops.stop"
done
expect "...and --coverage reads both" 0 "^TIP-RUN COVERAGE multidev_cc overdue=no newest=w-multidev-1 verdict=pass .* since=metal:0,cuda:0 overdue_after=6$" -- \
  env PATH="$TMP/coverage-bin:$PATH" "${FWT[@]}" execution tip-run --coverage "$TMP/backend-loops/wave.json"
grep -q "^TIP-RUN COVERAGE metal overdue=no newest=w-metal-1 verdict=pass .* since=multidev_cc:1,cuda:0$" <<<"$out" && ok "...metal by today's rule" || ko "metal's coverage: $out"
expect "--id-prefix beside a named request id is refused" 2 "--id-prefix allocates the request id, so the payload names no request_id" -- \
  "${FWT[@]}" execution tip-run "$(loopreq tip-l "$pinned" cuda)" --checkout "$tco" --id-prefix w-gpu-testbox -- echo never
expect "a GPU-loop purpose that does not name its backend is refused" 2 "names its backend, as 'GPU integration loop, <backend>: ...'" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-l "$pinned" '{"purpose":"GPU integration loop: cuda"}')" --checkout "$tco" -- echo never
[ -z "$(state_of tip-l)" ] && ok "...each before anything is reserved" || ko "tip-l was reserved: $(state_of tip-l)"
# A real tip-run invokes the hook in the pinned checkout before taking the slot. The marker counts
# executions independently of the registry and the hook sees each tip's own tree.
git -C "$tsrc" checkout -q -b credit pins || ko "could not branch the credit fixture"
jq 'del(.request_id,.requested_revision)' "$(tipreq tip-credit "$pinned" '{"purpose":"cc integration loop","integration":true,"repository":"example/project"}')" > "$TMP/credit.json"
credit_tip() {
  credit_sha=$(git -C "$tsrc" rev-parse HEAD)
  git -C "$tsrc" push -q origin credit && printf 'credit %s\n' "$credit_sha" > "$TMP/credit-heads" || ko "could not publish credit tip"
}
credit_tip
credit_cmd=(env SHIM_GH_HEADS="$TMP/credit-heads" "${FWT[@]}" execution tip-run "$TMP/credit.json" --tip credit --checkout "$tco"
  --id-prefix w-credit --pin-backend cc --credit --cpu -- env OCANNL_BACKEND=cc sh -c 'printf "ran\n" >> "$1"' _ "$TMP/suite-marker")
expect "without the hook the pinned loop executes" 0 "^TIP-RUN STARTED w-credit-1 testbox $pinned /" -- "${credit_cmd[@]}"
expect "the executed pass is a credit candidate" 0 "^TIP-RUN CONCLUDED w-credit-1 pass " -- "${FWT[@]}" execution tip-run --wait w-credit-1 --within 60
cat > "$tsrc/.github/fleet-loop-credit" <<'HOOK'
#!/bin/sh
[ "$FLEET_LOOP_BACKEND" = cc ] && [ "$2" = OCANNL_BACKEND=cc ] || exit 1
if [ -n "$FLEET_LOOP_MERGED_SHA" ]; then
  printf 'owed %s worker:/runs/one\n' "$FLEET_LOOP_MERGED_SHA"
elif git diff --quiet "$FLEET_LOOP_TESTED_SHA" "$FLEET_LOOP_TIP_SHA" -- f; then
  printf 'loop %s %s\n' "$FLEET_LOOP_TESTED_SHA" "$FLEET_LOOP_TESTED_RUN"
fi
HOOK
chmod +x "$tsrc/.github/fleet-loop-credit" && git -C "$tsrc" add .github/fleet-loop-credit &&
  git -C "$tsrc" commit -q -m hook || ko "could not stage the project hook"
credit_tip
expect "unread changes credit the original executed pass" 0 "^TIP-RUN CREDITED w-credit-2 testbox $credit_sha $pinned w-credit-1$" -- "${credit_cmd[@]}"
printf 'docs\n' > "$tsrc/docs" && git -C "$tsrc" add docs && git -C "$tsrc" commit -q -m docs || ko "could not stage docs"
credit_tip
expect "the next credit still cites the execution" 0 "^TIP-RUN CREDITED w-credit-3 testbox $credit_sha $pinned w-credit-1$" -- "${credit_cmd[@]}"
git -C "$tsrc" checkout -q -b owed HEAD~1 && printf 'change\n' > "$tsrc/f" && git -C "$tsrc" commit -q -am change &&
  git -C "$tsrc" checkout -q credit && git -C "$tsrc" merge -q --no-ff -m merged owed || ko "could not stage owed merge"
owed_sha=$(git -C "$tsrc" rev-parse owed)
credit_tip
expect "the project's executed owed run covers the merged head" 0 "^TIP-RUN CREDITED w-credit-4 testbox $credit_sha $owed_sha worker:/runs/one$" -- "${credit_cmd[@]}"
expect "the credited tip reaches the base gate" 0 "^${credit_sha}[[:space:]]pass[[:space:]]w-credit-4[[:space:]]" -- "${FWT[@]}" execution integration-records example/project
[ "$(cat "$TMP/suite-marker")" = ran ] && ok "only the original suite ran" || ko "suite ran for a credit"
printf 'changed again\n' > "$tsrc/f" && git -C "$tsrc" commit -q -am affected || ko "could not stage affected change"
credit_tip
expect "an affected tip executes" 0 "^TIP-RUN STARTED w-credit-5 testbox $credit_sha /" -- "${credit_cmd[@]}"
expect "the affected run concludes normally" 0 "^TIP-RUN CONCLUDED w-credit-5 pass " -- "${FWT[@]}" execution tip-run --wait w-credit-5 --within 60
# The anchor is lost once a conclusion has landed (ludics#1528): the read after it fails, its verdict says
# no more than that the outcome is unknown, and ssh's own reason is on stderr.
printf 'more docs\n' > "$tsrc/docs" && git -C "$tsrc" commit -q -am docs2 || ko "could not stage docs2"
credit_tip
# (The conclusion's own ssh is lost first, and says so in other words.)
"${anchor_lost[@]}" SHIM_SSH_DROPS="case \"\$*\" in *conclude*) lost='Connection to other lost at the conclusion' ;; esac; $(lose_from conclude)" "${credit_cmd[@]}" > "$TMP/lost-out" 2> "$TMP/ssh-reason"; rc=$?
[ "$rc" = 4 ] && grep -q "^TIP-RUN UNKNOWN w-credit-6: could not confirm the credit; reconcile it$" "$TMP/lost-out" &&
  grep -q "^Connection to other lost at the conclusion$" "$TMP/ssh-reason" &&
  grep -q "^Connection to other closed by remote host\.$" "$TMP/ssh-reason" && [ "$(state_of w-credit-6)" = "concluded pass" ] &&
  ok "a credit whose confirmation is lost is unknown, with ssh's reason" || ko "a lost credit (rc=$rc): $(cat "$TMP/lost-out" "$TMP/ssh-reason") -- $(state_of w-credit-6)"
git -C "$tsrc" checkout -q main || ko "could not return the fixture to main"
# THE YIELD: a worker's assigned leg (any non-standing record) on the box, and nothing is reserved.
jq -n '{request_id:"tip-leg", wave:"w", worker:"w1", transport:"subagent", issue:"o/r#1", purpose:"cuda leg",
  agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness"}' > "$TMP/tip-leg.json"
setup_step "could not dispatch the worker's leg (setup)" "${FWT[@]}" execution run "$TMP/tip-leg.json"
expect "a loop run yields to a worker's leg on the box" 1 "^TIP-RUN NOT STARTED tip-b: testbox has tip-leg (launching) outstanding; a loop run yields to it; nothing reserved$" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-b)" --checkout "$tco" -- echo never
[ -z "$(state_of tip-b)" ] && ok "...reserving nothing" || ko "tip-b was reserved: $(state_of tip-b)"
# THE RESERVED RUN (ludics#1187): the cc loop's slot reservation on the box, and a run naming it starts
# beside the worker's leg, in the box's highest slot; a window asked for meanwhile is pending, and the
# loop's next start yields to it.
jq -n --arg co "$tco" '{request_id:"tip-slot", wave:"w", worker:"coordinator", transport:"coordinator", purpose:"cc loop slot",
  agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness",
  standing:true, checkout:$co, slot_reservation:true}' > "$TMP/tip-slot.json"
setup_step "could not take the loop's slot reservation (setup)" "${FWT[@]}" execution run "$TMP/tip-slot.json"
ccreq() { tipreq "$1" "$tip" '{"purpose":"o/r cc integration loop: fixture"}'; }
expect "a reserved loop run starts beside a worker's leg on the box" 0 "^TIP-RUN STARTED tip-r1 testbox $tip /" -- \
  "${FWT[@]}" execution tip-run "$(ccreq tip-r1)" --checkout "$tco" --runs "$TMP/tip runs" --cpu --reserved tip-slot -- sh -c 'exit 0'
tdir=$(sed -n "s/^TIP-RUN STARTED tip-r1 testbox $tip //p" <<<"$out")
bash "$BG" wait "$tdir" --within 30 >/dev/null
grep -q "^EXECUTION SLOT testbox: slot 2 of 2 held for: " "$tdir/log" && ok "...in the reserved slot, the box's highest" || ko "tip-r1's slot: $(head -n 3 "$tdir/log")"
expect "...and concludes as its run did" 0 '"verdict": "pass"' -- "${FWT[@]}" execution conclude --from-bg-run "$tdir" --request tip-r1 --sha "$tip"
jq -n '{request_id:"tip-m", wave:"w", worker:"w2", transport:"subagent", issue:"o/r#1", purpose:"timing", agent_host:"testbox",
  execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"measurement"}' > "$TMP/tip-m.json"
expect "a window the worker's leg keeps from opening is pending" 3 "window tip-m pending: tip-leg outstanding on testbox" -- \
  "${FWT[@]}" execution window --no-gap testbox "$TMP/tip-m.json"
expect "...and the reserved loop's next start yields to it" 1 "^TIP-RUN NOT STARTED tip-r2: pending window tip-m (w2, [0-9]*s left) waits for testbox" -- \
  "${FWT[@]}" execution tip-run "$(ccreq tip-r2)" --checkout "$tco" --cpu --reserved tip-slot -- echo never
# THE PENDING WAIT (ludics#1208): --wait-pending asks again each poll. A bound that runs out answers
# pending as the plain form does, its mark renewed; one the leg's conclusion beats opens the window.
expect "a --wait-pending window whose bound runs out is still pending" 3 "tip-m still pending after 2s (--wait-pending)" -- \
  env FLEET_WINDOW_PENDING_POLL=1 "${FWT[@]}" execution window --no-gap --wait-pending 2 testbox "$TMP/tip-m.json"
expect "...its mark intact: the reserved loop still yields to it" 1 "^TIP-RUN NOT STARTED tip-r3: pending window tip-m" -- \
  "${FWT[@]}" execution tip-run "$(ccreq tip-r3)" --checkout "$tco" --cpu --reserved tip-slot -- echo never
env FLEET_WINDOW_PENDING_POLL=1 "${FWT[@]}" execution window --no-gap --wait-pending 60 testbox "$TMP/tip-m.json" > "$TMP/tip-wait.log" 2>&1 &
twait=$!
for _ in $(seq 40); do grep -q "tip-m pending; asking again" "$TMP/tip-wait.log" 2>/dev/null && break; sleep 1; done
fixture_done tip-leg
wait "$twait"; trc=$?
[ "$trc" -eq 0 ] && grep -q "^EXECUTION WINDOW testbox: tip-m open; suspended " "$TMP/tip-wait.log" &&
  ok "...and one whose blocker concludes within the bound opens the window" || ko "the pending wait (exit $trc): $(cat "$TMP/tip-wait.log")"
[ -z "$(state_of tip-m)" ] || fixture_done tip-m   # a window that never opened has no record
fixture_done tip-slot
# ludics#1356: an unreserved (GPU) loop run also yields to a live pending measurement window on
# its box (reserving nothing) once the prior run has concluded, while a lapsed mark does not stop it.
setup_step "could not dispatch the prior GPU loop record (setup)" "${FWT[@]}" execution run "$(loopreq tip-p0 "$pinned" cuda)"
jq -n '{request_id:"tip-pm", wave:"w", worker:"w2", transport:"subagent", issue:"o/r#1", purpose:"timing", agent_host:"testbox",
  execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"measurement"}' > "$TMP/tip-pm.json"
expect "a window behind a GPU loop record is pending" 3 "window tip-pm pending: tip-p0 outstanding on testbox" -- \
  "${FWT[@]}" execution window --no-gap testbox "$TMP/tip-pm.json"
fixture_done tip-p0
expect "an unreserved GPU loop run yields to the live pending window mark" 1 "^TIP-RUN NOT STARTED tip-p1: pending window tip-pm (w2, [0-9]*s left) waits for testbox; a loop run starts no new run before it opens" -- \
  "${FWT[@]}" execution tip-run "$(loopreq tip-p1 "$pinned" cuda)" --checkout "$tco" -- env OCANNL_BACKEND=cuda echo never
[ -z "$(state_of tip-p1)" ] && ok "...reserving nothing" || ko "tip-p1 was reserved: $(state_of tip-p1)"
jq '.expires = "2020-01-01T00:00:00+00:00"' "$ISSUE_WAVE_STATE/pending-windows/tip-pm.json" > "$TMP/tip-pm-expired.json" &&
  mv "$TMP/tip-pm-expired.json" "$ISSUE_WAVE_STATE/pending-windows/tip-pm.json" || ko "could not expire tip-pm mark (setup)"
expect "...while a lapsed pending mark does not stop the GPU loop run" 0 "^TIP-RUN STARTED tip-p2 testbox $pinned /" -- \
  "${FWT[@]}" execution tip-run "$(loopreq tip-p2 "$pinned" cuda)" --checkout "$tco" --runs "$TMP/tip runs" -- env OCANNL_BACKEND=cuda sh -c 'echo "exit: 0"'
expect "...and --wait concludes it" 0 "^TIP-RUN CONCLUDED tip-p2 pass testbox $pinned /" -- \
  "${FWT[@]}" execution tip-run --wait tip-p2 --within 60
# The token taken only if free now: a batch holding the box's one GPU token turns the run away, and
# what was reserved is concluded not-launched.
"${FWT[@]}" execution slot -- sleep 30 > "$TMP/tip-holder.log" 2>&1 &
tholder=$!
for _ in $(seq 40); do grep -q "held for" "$TMP/tip-holder.log" 2>/dev/null && break; sleep 1; done
expect "a loop run never waits for a busy GPU token" 1 "^TIP-RUN NOT STARTED tip-c: the slot did not run the command (EXECUTION SLOT REFUSED testbox: all 1 GPU tokens" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-c)" --checkout "$tco" -- echo never
[ "$(state_of tip-c)" = "concluded not-launched" ] && ok "...and concludes what it reserved not-launched" || ko "tip-c: $(state_of tip-c)"
# Three slots here: a box of two keeps its slot 2 as the short-batch lane (#1749), no loop run's.
FWT3=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=3" FLEET_BOX_GPU_TOKENS="testbox=1" "$FW")
expect "...while a CPU run (--cpu) takes another slot beside it" 0 "^TIP-RUN STARTED tip-d testbox $tip /" -- \
  "${FWT3[@]}" execution tip-run "$(tipreq tip-d)" --checkout "$tco" --runs "$TMP/tip runs" --cpu -- sh -c 'exit 3'
tdir=$(sed -n "s/^TIP-RUN STARTED tip-d testbox $tip //p" <<<"$out")
kill -9 "$tholder" 2>/dev/null; wait "$tholder" 2>/dev/null
bash "$BG" wait "$tdir" --within 30 >/dev/null
expect "...and a red command concludes as fail" 0 '"verdict": "fail"' -- "${FWT3[@]}" execution conclude --from-bg-run "$tdir" --request tip-d --sha "$tip"
# A checkout with changes of its own is never touched or run over.
echo stray > "$tco/stray"
expect "a dirty checkout is refused before anything touches it" 1 "^TIP-RUN NOT STARTED tip-e: $tco on testbox has uncommitted changes (1 path(s))" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-e)" --checkout "$tco" -- echo never
[ "$(state_of tip-e)" = "concluded not-launched" ] && ok "...concluding what it reserved not-launched" || ko "tip-e: $(state_of tip-e)"
rm -f "$tco/stray"
expect "a revision the origin does not have is refused after one fetch" 1 "^TIP-RUN NOT STARTED tip-f: $tco on testbox does not have $absent even after fetching origin" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-f "$absent")" --checkout "$tco" -- echo never
# ludics#1044: a halt admits the loop's own run (the verdict it waits for), its record naming the
# halt, while an unmarked reservation of the same request is refused as before.
"$FW" halt "cuda red at $tip, rerun pending" >/dev/null
expect "a halted fleet starts the loop's own run" 0 "^TIP-RUN STARTED tip-g testbox $tip /" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-g)" --checkout "$tco" --cpu -- sh -c 'echo "exit: 0"'
tdir=$(sed -n "s/^TIP-RUN STARTED tip-g testbox $tip //p" <<<"$out")
"$FW" execution list | jq -e --arg tip "$tip" '.[] | select(.request_id == "tip-g") | .tip_run == true and
  (.history[] | select(.action == "dispatch") | .data.evidence | contains("admitted under halt") and
   endswith("the halt'"'"'s reason: cuda red at \($tip), rerun pending"))' >/dev/null &&
  ok "...its record marked as tip-run's, its dispatch evidence naming the halt and quoting its reason" ||
  ko "tip-g's record: $("$FW" execution list | jq -c '.[] | select(.request_id == "tip-g")')"
expect "...while the same request reserved without tip-run's mark is refused" 1 "launches halted; ordinary reservations refused" -- \
  "${FWT[@]}" execution run "$(tipreq tip-h)"
bash "$BG" wait "$tdir" --within 30 >/dev/null
expect "...and the loop run concludes under the halt" 0 '"verdict": "pass"' -- "${FWT[@]}" execution conclude --from-bg-run "$tdir" --request tip-g --sha "$tip"
# THE HALT NOTE (ludics#1064): a red --wait concludes under the halt says how it matches the halt's
# reason, read off the anchor and the run's log; the halt is not changed by it.
"$FW" halt "cuda red at ${tip:0:8}: test=golden_x stale, owned by t1" >/dev/null
expect "a red loop run under the halt starts" 0 "^TIP-RUN STARTED tip-s testbox $tip /" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-s)" --checkout "$tco" --cpu -- sh -c 'echo "FAILED golden_x"; echo "exit: 1"'
expect "...and its --wait notes that the red matches the halt's commit and test" 0 \
  "^TIP-RUN HALT tip-s matches the standing halt: its commit $tip is ${tip:0:8}, which the reason names; its log names test=golden_x, which the reason names; the halt's reason: cuda red at ${tip:0:8}: test=golden_x stale, owned by t1$" -- \
  "${FWT[@]}" execution tip-run --wait tip-s --within 60
grep -q "^TIP-RUN CONCLUDED tip-s fail testbox $tip /" <<<"$out" && ok "...after its fail verdict" || ko "tip-s: $out"
expect "...and the halt stands as it was" 1 "^HALTED .* cuda red at ${tip:0:8}: test=golden_x stale, owned by t1$" -- "$FW" halted
"$FW" resume-launches >/dev/null
# THE FREE-SPACE FLOOR (ludics#991): a floor no disk meets stands for a nearly full one. The commit
# is one the checkout lacks, so a refusal past the fetch would show as the commit having arrived.
tfhead=$(git -C "$tco" rev-parse HEAD)
echo three > "$tsrc/f" && git -C "$tsrc" commit -q -am three && git -C "$tsrc" push -q origin main || ko "could not push the floor's commit (setup)"
tfloor=$(git -C "$tsrc" rev-parse HEAD)
tfmark="$TMP/tip-floor-ran"; tfruns="$TMP/tip floor runs"
tfrun=(sh -c ': > "$1"; echo "exit: 0"' sh "$tfmark")
expect "a loop run under the floor is refused, naming the box, the free space and the floor" 1 \
  "^TIP-RUN NOT STARTED tip-n: only [0-9.]* GiB free on the filesystem of $tco on testbox, under the floor of 999999999 GiB (FLEET_LEG_MIN_FREE_GIB); nothing ran" -- \
  env FLEET_LEG_MIN_FREE_GIB=999999999 "${FWT[@]}" execution tip-run "$(tipreq tip-n "$tfloor")" --checkout "$tco" --runs "$tfruns" -- "${tfrun[@]}"
[ "$(state_of tip-n)" = "concluded not-launched" ] && ok "...concluding what it reserved not-launched" || ko "tip-n: $(state_of tip-n)"
git -C "$tco" cat-file -e "$tfloor^{commit}" 2>/dev/null && ko "a refused run fetched: $out" || ok "...before the fetch"
[ "$(git -C "$tco" rev-parse HEAD)" = "$tfhead" ] && ok "...and the checkout" || ko "a refused run moved the checkout"
[ ! -e "$tfruns" ] && ok "...and the slot" || ko "a refused run took a slot: $(ls "$tfruns")"
[ ! -e "$tfmark" ] && ok "...the command not run" || ko "a refused run ran its command"
expect "a floor that is no whole number is a usage error" 2 "FLEET_LEG_MIN_FREE_GIB must be a whole number of GiB" -- \
  env FLEET_LEG_MIN_FREE_GIB=lots "${FWT[@]}" execution tip-run "$(tipreq tip-o "$tfloor")" --checkout "$tco" -- echo never
[ -z "$(state_of tip-o)" ] && ok "...before anything is reserved" || ko "tip-o was reserved: $(state_of tip-o)"
# A box the run reaches over ssh names no fleet-worker.sh, so the far side finds its skills checkout's:
# here a served clone of the dispatcher, which the refresh a remote run asks for has to find current.
tskills="$TMP/tip skills"; tskillso="$TMP/tip skills.git"
git init -q --bare "$tskillso" && cp -R "$TMP/dispatcher" "$tskills" && git -C "$tskills" init -q -b main && git -C "$tskills" add -A &&
  git -C "$tskills" commit -q -m served && git -C "$tskills" remote add origin "$tskillso" && git -C "$tskills" push -q -u origin main &&
  git -C "$tskillso" symbolic-ref HEAD refs/heads/main || ko "could not stage the served skills checkout (setup)"
tipreq tip-p "$tfloor" '{"execution_host":"other"}' >/dev/null
expect "...and over ssh, on the box the record names" 1 "^TIP-RUN NOT STARTED tip-p: only [0-9.]* GiB free on the filesystem of $tco on other, under the floor of 999999999 GiB" -- \
  env SHIM_SSH_LOCAL=other FLEET_SKILLS_REPO="$tskills" FLEET_LEG_MIN_FREE_GIB=999999999 "${FWT[@]}" execution tip-run "$TMP/tip-p.json" --checkout "$tco" -- echo never
# The box's name refused at the refreshes (ludics#1528): the dispatch keeps its exit, and a loop run is
# concluded, its conclusion's exit read, with nobody reading stderr.
for unbuffered in "" 1; do
  gone=tip-gone$unbuffered
  FWTG=("${FWT[0]}" PYTHONUNBUFFERED="$unbuffered" SHIM_SSH_UNRESOLVED=other "${FWT[@]:1}")
  tipreq "$gone-run" "$tfloor" '{"execution_host":"other","worker":"w1","transport":"subagent","issue":"o/r#1","purpose":"cuda leg"}' >/dev/null
  expect "a dispatch keeps exit 0 when the refresh is refused and stderr's reader is gone (PYTHONUNBUFFERED='$unbuffered')" 0 '"state": "launching"' -- \
    gone_stderr 1 "${FWTG[@]}" execution run "$TMP/$gone-run.json" # the line read: no endpoint map here
  [ "$(state_of "$gone-run")" = "launching -" ] && ok "...and its reservation stands" || ko "$gone-run: $(state_of "$gone-run")"
  fixture_done "$gone-run"
  tipreq "$gone" "$tfloor" '{"execution_host":"other"}' >/dev/null
  expect "...and a loop run there is said not started" 1 "^TIP-RUN NOT STARTED $gone: the skills checkout on other is not confirmed fresh" -- \
    gone_stderr 0 "${FWTG[@]}" execution tip-run "$TMP/$gone.json" --checkout "$tco" -- echo never
  [ "$(state_of "$gone")" = "concluded not-launched" ] && ok "...its reservation concluded not-launched" || ko "$gone: $(state_of "$gone")"
done
expect "a floor the disk meets lets the run start" 0 "^TIP-RUN STARTED tip-q testbox $tfloor /" -- \
  env FLEET_LEG_MIN_FREE_GIB=1 "${FWT[@]}" execution tip-run "$(tipreq tip-q "$tfloor")" --checkout "$tco" --runs "$tfruns" --cpu -- "${tfrun[@]}"
expect "...to its end" 0 "^TIP-RUN CONCLUDED tip-q pass testbox $tfloor /" -- "${FWT[@]}" execution tip-run --wait tip-q --within 60
# A read that fails is a note, and the run starts: scripts/py, which the far side runs, fails the
# floor's program alone.
mv "$TMP/dispatcher/scripts/py" "$TMP/dispatcher/scripts/py.real"
printf '#!/bin/sh\ncase "$2" in *disk_usage*) exit 7 ;; esac\nexec "$(dirname "$0")/py.real" "$@"\n' > "$TMP/dispatcher/scripts/py"
chmod +x "$TMP/dispatcher/scripts/py"
expect "a free-space read that fails is a note, and the run starts" 0 "^TIP-RUN STARTED tip-r testbox $tfloor /" -- \
  env FLEET_LEG_MIN_FREE_GIB=999999999 "${FWT[@]}" execution tip-run "$(tipreq tip-r "$tfloor")" --checkout "$tco" --cpu -- "${tfrun[@]}"
grep -q "^TIP-RUN NOTE testbox: cannot read the free space of $tco (exit 7), so the floor of 999999999 GiB" <<<"$out" && ok "...said on the run's stderr" || ko "no note: $out"
expect "...to its end" 0 "^TIP-RUN CONCLUDED tip-r pass testbox $tfloor /" -- "${FWT[@]}" execution tip-run --wait tip-r --within 60
mv "$TMP/dispatcher/scripts/py.real" "$TMP/dispatcher/scripts/py"
# Project floors are read from the requested commit, even for a CPU/non-loop run.
for tfvalue in 999999999 0 lots; do
  mkdir -p "$tsrc/.github" && printf 'min-free-gib %s\n' "$tfvalue" > "$tsrc/.github/fleet-leg" &&
    git -C "$tsrc" add .github/fleet-leg && git -C "$tsrc" commit -q -m "project floor $tfvalue" &&
    git -C "$tsrc" push -q origin main || ko "could not stage the project floor (setup)"
  tfproject=$(git -C "$tsrc" rev-parse HEAD)
  if [ "$tfvalue" = lots ]; then
    expect "a malformed project floor refuses even with the harness's site 0" 1 "not one the fleet reads (min-free-gib lots)" -- \
      "${FWT[@]}" execution tip-run "$(tipreq tip-floor-bad "$tfproject")" --checkout "$tco" --cpu -- true
  elif [ "$tfvalue" = 999999999 ]; then
    expect "the project floor refuses with no site knob" 1 "under the floor of 999999999 GiB" -- \
      env -u FLEET_LEG_MIN_FREE_GIB "${FWT[@]}" execution tip-run "$(tipreq tip-floor-high "$tfproject")" --checkout "$tco" --cpu -- true
    expect "the harness's site 0 overrides a high project floor" 0 "^TIP-RUN STARTED tip-floor-site " -- \
      "${FWT[@]}" execution tip-run "$(tipreq tip-floor-site "$tfproject")" --checkout "$tco" --cpu -- true
    expect "...to its end" 0 "^TIP-RUN CONCLUDED tip-floor-site pass " -- "${FWT[@]}" execution tip-run --wait tip-floor-site --within 60
  else
    expect "project 0 disables the default when the site knob is absent" 0 "^TIP-RUN STARTED tip-floor-zero " -- \
      env -u FLEET_LEG_MIN_FREE_GIB "${FWT[@]}" execution tip-run "$(tipreq tip-floor-zero "$tfproject")" --checkout "$tco" --cpu -- true
    expect "...to its end" 0 "^TIP-RUN CONCLUDED tip-floor-zero pass " -- "${FWT[@]}" execution tip-run --wait tip-floor-zero --within 60
    expect "an explicit site floor overrides project 0" 1 "under the floor of 999999999 GiB" -- \
      env FLEET_LEG_MIN_FREE_GIB=999999999 "${FWT[@]}" execution tip-run "$(tipreq tip-floor-override "$tfproject")" --checkout "$tco" --cpu -- true
  fi
done
printf 'requires-grammar 3\nrun-writes-gib 999999999\n' > "$tsrc/.github/fleet-leg" &&
  git -C "$tsrc" commit -qam "loop disk budget" && git -C "$tsrc" push -q origin main || ko "could not stage loop disk budget (setup)"
tfproject=$(git -C "$tsrc" rev-parse HEAD)
expect "the loop budgets its declared write size even with a smaller site floor" 1 "need 999999999 GiB (floor 1 GiB, run-writes-gib 999999999 GiB, 0 other runs" -- \
  env FLEET_LEG_MIN_FREE_GIB=1 "${FWT[@]}" execution tip-run "$(tipreq tip-budget "$tfproject")" --checkout "$tco" --cpu -- true
# ludics#1926: the note names that figure too when the disk cannot be read.
mv "$TMP/dispatcher/scripts/py" "$TMP/dispatcher/scripts/py.real"
printf '#!/bin/sh\ncase "$2" in *disk_usage*) exit 7 ;; esac\nexec "$(dirname "$0")/py.real" "$@"\n' > "$TMP/dispatcher/scripts/py"
chmod +x "$TMP/dispatcher/scripts/py"
expect "a failed read with a declared write size starts the run" 0 "^TIP-RUN STARTED tip-unread testbox $tfproject /" -- \
  env FLEET_LEG_MIN_FREE_GIB=1 "${FWT[@]}" execution tip-run "$(tipreq tip-unread "$tfproject")" --checkout "$tco" --cpu -- true
grep -q "^TIP-RUN NOTE testbox: cannot read the free space of $tco (exit 7), so the floor of 1 GiB (FLEET_LEG_MIN_FREE_GIB) and the run-writes-gib of 999999999 GiB are not checked; the run goes on" <<<"$out" &&
  ok "...its note naming that size" || ko "no run-writes-gib in the note: $out"
expect "...to its end" 0 "^TIP-RUN CONCLUDED tip-unread pass " -- "${FWT[@]}" execution tip-run --wait tip-unread --within 60
mv "$TMP/dispatcher/scripts/py.real" "$TMP/dispatcher/scripts/py"
# THE LOST RESULT (ludics#1926): a run that fills the volume of its run directory, exiting 0, is
# reported with the reason by --wait, and nothing is concluded from it.
small_volume "$TMP/tip-full"; src=$?
if [ "$src" -eq 0 ]; then
  expect "a loop run whose run directory ends unwritable starts as any" 0 "^TIP-RUN STARTED tip-full testbox $tip $TMP/tip-full/run-1$" -- \
    "${FWT[@]}" execution tip-run "$(tipreq tip-full)" --checkout "$tco" --runs "$TMP/tip-full" --cpu -- sh -c "$FILL_RUN_DIR"
  expect "...and --wait says its result was lost, and why" 4 "^TIP-RUN UNKNOWN tip-full: .*DIED (.*$LOST_WHY, so .*nothing concluded, reconcile it" -- \
    "${FWT[@]}" execution tip-run --wait tip-full --within 60
  [ "$(state_of tip-full)" = "running -" ] && ok "...the record left for the coordinator" || ko "tip-full: $(state_of tip-full)"
  # The anchor's temporary directory on the same volume. macOS's bash keeps its here-documents in
  # /var/tmp, never on the image, so a file-size limit under the registry program's size stands in
  # for the write the full disk denies; the room is df's own reading of the image.
  if [ -e "$TMP/tip-full.dmg" ]; then
    expect "...and with the registry's read denied too, --wait names the anchor's full volume" 4 \
      "^TIP-RUN UNKNOWN tip-full: the anchor's registry could not be read (exit .*); the volume of $TMP/tip-full on testbox is full ([0-9]* KiB available), and a run whose directory is on it may have lost its result; nothing waited on$" -- \
      env TMPDIR="$TMP/tip-full" bash -c 'ulimit -f 100; exec "$@"' x "${FWT[@]}" execution tip-run --wait tip-full --within 60
  fi
  fixture_done tip-full
elif [ "$src" -ne 2 ]; then ko "could not make the small volume (setup)"; fi
small_volume_gone "$TMP/tip-full" || ko "could not take the small volume away (setup)"
# The request is the loop's shape, or a usage refusal before the anchor is asked.
expect "an abbreviated revision is refused" 2 "requested_revision must be exactly one full 40-hex commit SHA" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-h "${tip:0:12}")" --checkout "$tco" -- echo never
expect "a standing request is refused" 2 "a loop run is never standing" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-h "$tip" '{"standing":true}')" --checkout "$tco" -- echo never
expect "a measurement is refused" 2 "kind must be correctness" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-h "$tip" '{"kind":"measurement"}')" --checkout "$tco" -- echo never
expect "a worker's request is refused" 2 "transport must be coordinator" -- \
  "${FWT[@]}" execution tip-run "$(tipreq tip-h "$tip" '{"transport":"subagent"}')" --checkout "$tco" -- echo never
expect "a relative checkout is refused" 2 "--checkout must be absolute" -- "${FWT[@]}" execution tip-run "$(tipreq tip-h)" --checkout co -- echo never
expect "the checkout is required" 2 "execution tip-run <json-file> \[--tip <branch>\] \[--base <branch>\] --checkout <dir>" -- "${FWT[@]}" execution tip-run "$(tipreq tip-h)" -- echo never
expect "the command is required" 2 "a command to run is required" -- "${FWT[@]}" execution tip-run "$(tipreq tip-h)" --checkout "$tco" --
[ -z "$(state_of tip-h)" ] && ok "...each before anything is reserved" || ko "tip-h was reserved: $(state_of tip-h)"
jq -n '{request_id:"tip-stand", evidence:"fixture: iteration over", verdict:"not-launched", log:"/dev/null"}' > "$TMP/tip-stand-done.json"
"$FW" execution conclude "$TMP/tip-stand-done.json" >/dev/null || ko "could not conclude tip-stand (setup)"
}

section "execution revisions resolve" && {
need_lease
# ludics-lite#561: two standing conclusions of the 2026-10-05 wave recorded an observed_sha with the
# right prefix and a wrong tail, and records are immutable. Every commit a payload names is checked
# in the request's repository on GitHub (the gh shim answers for it) before the anchor is asked, and
# `--observed-from <checkout>` reads the checkout's HEAD instead of a SHA copied by hand.
FWR=(env FLEET_BOXES="testbox other far-box" "$FW")
obs="$TMP/obs wt"; git clone -q "$TMP/proj.git" "$obs" && git -C "$obs" commit -q --allow-empty -m observed
head=$(git -C "$obs" rev-parse HEAD)
good=$(printf 'c%.0s' $(seq 40)); typo="${good%?}d"
rv_req() { # <id> <requested_revision> [host] [checkout] -> a reservation payload file
  jq -n --arg id "$1" --arg rev "$2" --arg host "${3:-testbox}" --arg co "${4:-}" '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#561",
    purpose:"revision fixture", agent_host:"testbox", execution_host:$host, repository:"o/r", requested_revision:$rev, kind:"correctness"}
    + (if $co == "" then {} else {checkout:$co} end)' > "$TMP/$1.json"
  printf '%s' "$TMP/$1.json"
}
rv_done() { # <id> <observed_sha or -> -> a pass conclusion payload file
  jq -n --arg id "$1" --arg sha "$2" '{request_id:$id, verdict:"pass", log:"/logs/x", evidence:"fixture run", handle:"fixture",
    remote_checkout:"/w/x"} + (if $sha == "-" then {} else {observed_sha:$sha} end)' > "$TMP/$1-done.json"
  printf '%s' "$TMP/$1-done.json"
}
state_of() { "$FW" execution list | jq -r --arg id "$1" '[.[] | select(.request_id == $id) | .state] | join(",")'; }
# Reserve: a SHA-shaped word of requested_revision must be a full SHA GitHub has; a ref is not read.
: > "$SHIM_GH_COMMIT_LOG"
expect "a requested_revision whose SHA resolves to no commit is refused, naming it and the repository" 1 \
  "EXECUTION REFUSED: requested_revision $typo is no commit of o/r (checked on GitHub: gh: No commit found" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution run "$(rv_req rv-typo "$typo")"
[ -z "$(state_of rv-typo)" ] && ok "...and nothing was reserved" || ko "a refused request left a record: $(state_of rv-typo)"
expect "an abbreviated requested_revision is refused before GitHub is asked" 1 "requested_revision names f8e0721f0, which is not a full commit ID" -- \
  "${FWR[@]}" execution reserve "$(rv_req rv-short f8e0721f0)"
grep -q f8e0721f0 "$SHIM_GH_COMMIT_LOG" && ko "an abbreviation was sent to GitHub" || ok "...without a GitHub call"
: > "$SHIM_GH_COMMIT_LOG"
# `run` dispatches a record still reserved: one reserved before this check existed (staged here by
# reserving while GitHub still answers for the SHA) is checked then, not waved through as a retry.
setup_step "could not reserve rv-old (setup)" "${FWR[@]}" execution reserve "$(rv_req rv-old "$typo")"
expect "run of a reservation still reserved checks its requested_revision" 1 "requested_revision $typo is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution run "$(rv_req rv-old "$typo")"
[ "$(state_of rv-old)" = reserved ] && ok "...and does not dispatch it" || ko "rv-old was dispatched: $(state_of rv-old)"
fixture_done rv-old
expect "a SHA with a note is read word by word, and its SHA checked" 0 '"state": "launching"' -- "${FWR[@]}" execution run "$(rv_req rv-note "$good plus working diff")"
grep -qx "repos/o/r/commits/$good" "$SHIM_GH_COMMIT_LOG" && ok "...in the request's repository" || ko "wrong or no GitHub call: $(cat "$SHIM_GH_COMMIT_LOG")"
fixture_done rv-note
: > "$SHIM_GH_COMMIT_LOG"
expect "a ref is a requested_revision the check does not read" 0 '"state": "launching"' -- "${FWR[@]}" execution run "$(rv_req rv-ref origin/main)"
[ -s "$SHIM_GH_COMMIT_LOG" ] && ko "a ref was sent to GitHub: $(cat "$SHIM_GH_COMMIT_LOG")" || ok "...and asks GitHub nothing"
# Conclude, record: an observed_sha GitHub does not have is refused; a GitHub that cannot answer is
# a distinct exit 4; every refusal leaves the assignment dispatched.
expect "a conclusion whose observed_sha resolves to no commit is refused, naming the SHA and where it was checked" 1 \
  "EXECUTION REFUSED: observed_sha $typo is no commit of o/r (checked on GitHub" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution conclude "$(rv_done rv-ref "$typo")"
expect "a record whose observed_sha resolves to no commit is refused too" 1 "observed_sha $typo is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution record "$(jq -n --arg sha "$typo" '{request_id:"rv-ref", state:"running", evidence:"fixture", observed_sha:$sha}' > "$TMP/rv-rec.json"; printf '%s' "$TMP/rv-rec.json")"
expect "a GitHub that does not answer is UNVERIFIED (exit 4), never a silent accept" 4 "^EXECUTION UNVERIFIED github.com: observed_sha $good could not be checked in o/r (check your internet connection" -- \
  env SHIM_GH=down "${FWR[@]}" execution conclude "$(rv_done rv-ref "$good")"
expect "GitHub's other 422 (an endpoint it calls spammed) is UNVERIFIED, not a missing commit" 4 "^EXECUTION UNVERIFIED github.com: observed_sha $good could not be checked in o/r (gh: Validation Failed" -- \
  env SHIM_GH=spam "${FWR[@]}" execution conclude "$(rv_done rv-ref "$good")"
gh_t0=$SECONDS   # not SECONDS=0: the section clock and the run's total read SECONDS too
expect "a GitHub call that never returns is cut at FLEET_GH_TIMEOUT: UNVERIFIED" 4 "could not be checked in o/r (gh: no answer in 1s)" -- \
  env SHIM_GH=hang FLEET_GH_TIMEOUT=1 "${FWR[@]}" execution conclude "$(rv_done rv-ref "$good")"
gh_t=$((SECONDS - gh_t0))
[ "$gh_t" -lt 25 ] && ok "...in ${gh_t}s, its child process killed with it" || ko "the bound did not hold: ${gh_t}s"
expect "a FLEET_GH_TIMEOUT that is not a number of seconds is a usage error" 2 "FLEET_GH_TIMEOUT must be a positive whole number" -- \
  env FLEET_GH_TIMEOUT=soon "${FWR[@]}" execution conclude "$(rv_done rv-ref "$good")"
expect "a 404 is UNVERIFIED: no repository, or a private one the token cannot see" 4 "Not Found (HTTP 404): no repository o/r, or one this box's gh token cannot see" -- \
  env SHIM_GH_NO_REPO=o/r "${FWR[@]}" execution conclude "$(rv_done rv-ref "$good")"
expect "a SHA-256 observed_sha is refused: GitHub cannot hold one" 1 "is a SHA-256 object ID" -- \
  "${FWR[@]}" execution conclude "$(rv_done rv-ref "$(printf 'e%.0s' $(seq 64))")"
[ "$(state_of rv-ref)" = launching ] && ok "every refusal left the assignment dispatched" || ko "a refusal changed rv-ref: $(state_of rv-ref)"
# THE REBIND (ludics#829): the commit a coordinator rebinds a bound record to is checked on GitHub too.
rebound=$(printf 'a%.0s' $(seq 40))
setup_step "could not run rv-rb (setup)" "${FWR[@]}" execution run "$(rv_req rv-rb "$good" other)"
rv_rb() { jq -n --arg sha "$1" '{request_id:"rv-rb", evidence:"rebased onto main; the worker reported its new head", rebound_revision:$sha}' > "$TMP/rv-rb.json"; printf '%s' "$TMP/rv-rb.json"; }
expect "a rebind to a commit GitHub does not have is refused" 1 "EXECUTION REFUSED: rebound_revision $typo is no commit of o/r (checked on GitHub" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution rebind "$(rv_rb "$typo")"
expect "...one it has rebinds the record, its state kept" 0 "\"rebound_revision\": \"$rebound\"" -- "${FWR[@]}" execution rebind "$(rv_rb "$rebound")"
[ "$(state_of rv-rb)" = launching ] && ok "...still launching" || ko "the rebind moved rv-rb's state: $(state_of rv-rb)"
expect "...and a conclusion at the reserved commit is then refused, naming the rebind" 1 "is not $rebound, the commit non-standing request rv-rb was rebound to (reserved at $good)" -- \
  "${FWR[@]}" execution conclude "$(rv_done rv-rb "$good")"
expect "...while one at the rebound commit concludes" 0 "\"observed_sha\": \"$rebound\"" -- "${FWR[@]}" execution conclude "$(rv_done rv-rb "$rebound")"
# --observed-from: the checkout's HEAD, read on the execution host, is the observed_sha.
jq -n '{request_id:"rv-ref", verdict:"pass", log:"/logs/x", evidence:"fixture run", handle:"fixture"}' > "$TMP/rv-obs.json"
expect "--observed-from must name an absolute checkout" 2 "must be absolute" -- "${FWR[@]}" execution conclude "$(rv_done rv-ref -)" --observed-from "obs wt"
expect "--observed-from refuses a payload SHA that is not the checkout's HEAD, naming both" 1 "observed_sha $good is not HEAD $head of '$obs' on testbox" -- \
  "${FWR[@]}" execution conclude "$(rv_done rv-ref "$good")" --observed-from "$obs"
expect "--observed-from refuses a HEAD GitHub does not have in the repository (another repository's checkout)" 1 "observed_sha $head is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$head" "${FWR[@]}" execution conclude "$TMP/rv-obs.json" --observed-from "$obs"
expect "--observed-from refuses a directory that is no checkout" 1 "OBSERVED-FROM REFUSED: cannot read HEAD of $TMP on testbox" -- \
  "${FWR[@]}" execution conclude "$(rv_done rv-ref -)" --observed-from "$TMP"
: > "$SHIM_GH_COMMIT_LOG"
expect "--observed-from records the checkout's HEAD as observed_sha" 0 "\"observed_sha\": \"$head\"" -- \
  "${FWR[@]}" execution conclude "$TMP/rv-obs.json" --observed-from "$obs"
grep -Fq "\"remote_checkout\": \"$obs\"" <<<"$out" && grep -Fq "fixture run; observed_sha read as HEAD of $obs on testbox" <<<"$out" &&
  ok "...with the checkout it read and the provenance in the evidence" || ko "checkout or evidence missing: $out"
grep -Fq "on testbox, --observed-from unchecked: rv-ref records no checkout (reserved before ludics-lite#731" <<<"$out" &&
  ok "...saying it was unchecked: the record names no checkout (#731)" || ko "no unchecked note: $out"
grep -qx "repos/o/r/commits/$head" "$SHIM_GH_COMMIT_LOG" && ok "...and checks that HEAD on GitHub, in the request's repository" ||
  ko "--observed-from's HEAD was not checked: $(cat "$SHIM_GH_COMMIT_LOG")"
grep -q 'OBSERVED-FROM WARNING' <<<"$out" && ko "a clean checkout drew the leftover warning: $out" || ok "...and warns of nothing in a clean checkout"
# The answer lost, the retry comes after the worker moved its checkout on: the recorded SHA stands.
git -C "$obs" commit -q --allow-empty -m "moved on"
expect "...and a retry once the checkout has moved on composes the same payload, the registry's harmless retry" 0 '"state": "concluded"' -- \
  "${FWR[@]}" execution conclude "$TMP/rv-obs.json" --observed-from "$obs"
grep -Fq "\"observed_sha\": \"$head\"" <<<"$out" && ok "...at the SHA the conclusion recorded" || ko "the retry recorded another SHA: $out"
git -C "$obs" reset -q --hard "$head"
# A reservation that landed with its answer lost is retried while GitHub is down: the registry holds
# the request id, so GitHub is not asked and the registry answers (the identical request returned).
setup_step "could not reserve rv-rsv (setup)" "${FWR[@]}" execution reserve "$(rv_req rv-rsv "$good")"
expect "a retry of a landed reservation naming a SHA is the registry's idempotent answer, whatever GitHub says" 0 '"state": "reserved"' -- \
  env SHIM_GH=down "${FWR[@]}" execution reserve "$(rv_req rv-rsv "$good")"
expect "...and a changed request under that id is still the registry's refusal" 1 "already names a different assignment" -- \
  env SHIM_GH=down "${FWR[@]}" execution reserve "$(rv_req rv-rsv "$good plus edits")"
# Dispatch carries evidence too, and an observed_sha it records is inherited by the conclusion.
jq -n --arg sha "$typo" '{request_id:"rv-rsv", evidence:"about to launch", observed_sha:$sha}' > "$TMP/rv-dispatch.json"
expect "a dispatch whose observed_sha resolves to no commit is refused" 1 "observed_sha $typo is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution dispatch "$TMP/rv-dispatch.json"
[ "$(state_of rv-rsv)" = reserved ] && ok "...leaving it reserved" || ko "the refused dispatch changed rv-rsv: $(state_of rv-rsv)"
fixture_done rv-rsv
# A conclusion naming no observed_sha inherits the record's, which a record written before this
# check may hold mistyped (staged here by recording it while GitHub still answers for it).
setup_step "could not reserve rv-inh (setup)" "${FWR[@]}" execution run "$(rv_req rv-inh origin/main)"
jq -n --arg sha "$typo" '{request_id:"rv-inh", state:"running", evidence:"before the check", observed_sha:$sha}' > "$TMP/rv-inh-rec.json"
"${FWR[@]}" execution record "$TMP/rv-inh-rec.json" >/dev/null || ko "could not record rv-inh's SHA (setup)"
expect "a conclusion inheriting a record's observed_sha that resolves to no commit is refused" 1 "inherited observed_sha $typo is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution conclude "$(rv_done rv-inh -)"
[ "$(state_of rv-inh)" = running ] && ok "...leaving it running" || ko "the refusal changed rv-inh: $(state_of rv-inh)"
fixture_done rv-inh
# A conclusion that landed with its answer lost is retried while GitHub is down: the record is
# concluded, so GitHub is not asked again and the registry takes the identical retry.
setup_step "could not reserve rv-gh (setup)" "${FWR[@]}" execution run "$(rv_req rv-gh origin/main)"
"${FWR[@]}" execution conclude "$(rv_done rv-gh "$good")" >/dev/null || ko "could not conclude rv-gh (setup)"
expect "a retry of a landed conclusion is the registry's harmless retry, whatever GitHub says" 0 '"state": "concluded"' -- \
  env SHIM_GH=down "${FWR[@]}" execution conclude "$(rv_done rv-gh "$good")"
# THE CHECKOUT (ludics-lite#731), plain form: a record naming its checkout reads only that one.
setup_step "could not reserve rv-bound (setup)" "${FWR[@]}" execution run "$(rv_req rv-bound origin/main testbox "$obs")"
jq -n '{request_id:"rv-bound", verdict:"pass", log:"/logs/x", evidence:"fixture run", handle:"fixture"}' > "$TMP/rv-bound.json"
expect "a plain conclusion's --observed-from that is not the record's checkout is refused" 1 \
  "EXECUTION REFUSED: --observed-from $TMP is not rv-bound's recorded checkout '$obs' on testbox" -- \
  "${FWR[@]}" execution conclude "$TMP/rv-bound.json" --observed-from "$TMP"
jq '.remote_checkout = "/w/x"' "$TMP/rv-bound.json" > "$TMP/rv-bound-x.json"
expect "...as is a payload whose remote_checkout is not the checkout read" 1 "the payload's remote_checkout /w/x is not --observed-from '$obs'" -- \
  "${FWR[@]}" execution conclude "$TMP/rv-bound-x.json" --observed-from "$obs"
[ "$(state_of rv-bound)" = launching ] && ok "...each refusal leaving it dispatched" || ko "a refusal changed rv-bound: $(state_of rv-bound)"
expect "...and its own checkout concludes it, unchecked nowhere" 0 "\"remote_checkout\": \"$obs\"" -- \
  "${FWR[@]}" execution conclude "$TMP/rv-bound.json" --observed-from "$obs"
grep -Fq unchecked <<<"$out" && ko "a bound record was concluded as unchecked: $out" || ok "...its evidence saying nothing unchecked"
setup_step "could not reserve rv-far (setup)" "${FWR[@]}" execution run "$(rv_req rv-far origin/main far-box)"
expect "--observed-from on an execution host that does not answer concludes nothing (exit 4)" 4 "^OBSERVED-FROM UNREACHABLE far-box: nothing concluded$" -- \
  "${FWR[@]}" execution conclude "$(rv_done rv-far -)" --observed-from "$obs"
fixture_done rv-far
# --from-bg-run: --sha is checked on GitHub, or --observed-from replaces it.
BG="$TMP/dispatcher/issue-wave/scripts/bg-run.sh"
bgd=$(bash "$BG" new "$TMP/bg runs/rv-pass"); bash "$BG" start "$bgd" -- true >/dev/null 2>&1
setup_step "could not reserve rv-bg (setup)" "${FWR[@]}" execution run "$(rv_req rv-bg origin/main testbox "$obs")"
expect "--from-bg-run refuses a --sha that resolves to no commit" 1 "EXECUTION REFUSED: --sha $typo is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$typo" "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg --sha "$typo"
expect "--from-bg-run --observed-from refuses a --sha that is not HEAD" 1 "--sha $good is not HEAD $head of '$obs' on testbox" -- \
  "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg --sha "$good" --observed-from "$obs"
# THE CHECKOUT (ludics-lite#731): a record naming its checkout reads that one, and the evidence names no other.
expect "--from-bg-run --observed-from refuses a checkout that is not the record's" 1 \
  "EXECUTION REFUSED: --observed-from $TMP is not rv-bg's recorded checkout '$obs' on testbox" -- \
  "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg --observed-from "$TMP"
expect "--from-bg-run refuses a --checkout that is not --observed-from" 1 "EXECUTION REFUSED: --checkout /w/else is not --observed-from '$obs'; give one of them" -- \
  "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg --observed-from "$obs" --checkout /w/else
[ "$(state_of rv-bg)" = launching ] && ok "...each refusal leaving it dispatched" || ko "a refusal changed rv-bg: $(state_of rv-bg)"
expect "--from-bg-run --observed-from concludes at the checkout's HEAD" 0 "\"observed_sha\": \"$head\"" -- \
  "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg --observed-from "$obs"
grep -Fq "\"remote_checkout\": \"$obs\"" <<<"$out" && grep -Fq "revision $head read as HEAD of $obs on testbox" <<<"$out" &&
  ok "...naming the checkout read, in the field and the evidence" || ko "checkout or evidence missing: $out"
git -C "$obs" commit -q --allow-empty -m "moved on"
expect "...and a retry once the checkout has moved on is the registry's harmless retry" 0 "\"observed_sha\": \"$head\"" -- \
  "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg --observed-from "$obs"
git -C "$obs" reset -q --hard "$head"
setup_step "could not reserve rv-bg3 (setup)" "${FWR[@]}" execution run "$(rv_req rv-bg3 origin/main)"
"${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg3 --sha "$good" >/dev/null || ko "could not conclude rv-bg3 (setup)"
expect "--from-bg-run: a retry of a landed --sha conclusion asks GitHub nothing" 0 '"state": "concluded"' -- \
  env SHIM_GH=down "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg3 --sha "$good"
setup_step "could not reserve rv-bg2 (setup)" "${FWR[@]}" execution run "$(rv_req rv-bg2 origin/main testbox "$obs")"
expect "--from-bg-run --observed-from keeps the provenance beside an --evidence of its own" 0 "\"evidence\": \"leg green; revision $head read as HEAD of $obs on testbox\"" -- \
  "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-bg2 --observed-from "$obs" --evidence "leg green"
# ludics-lite#732: a checkout left with edits after its last run (a golden promoted on the GPU box)
# is named on stderr, never refused, and kept out of the payload a retry must compose identically.
setup_step "could not reserve rv-dirt (setup)" "${FWR[@]}" execution run "$(rv_req rv-dirt origin/main testbox "$obs")"
printf 'promoted\n' > "$obs/promoted golden.log"
expect "--observed-from names a checkout left with uncommitted paths, and still concludes" 0 \
  "^OBSERVED-FROM WARNING: '$obs' on testbox is not clean: it has 1 uncommitted path(s)" -- \
  "${FWR[@]}" execution conclude --from-bg-run "$bgd" --request rv-dirt --observed-from "$obs" --evidence "leg green"
grep -Fq "\"evidence\": \"leg green; revision $head read as HEAD of $obs on testbox\"" <<<"$out" && [ "$(state_of rv-dirt)" = concluded ] &&
  ok "...at the checkout's HEAD, the warning kept out of the evidence" || ko "the dirty checkout changed the conclusion: $out"
rm -f "$obs/promoted golden.log"
# A request that follows a branch (ludics-lite#558): `head-of:<branch>` names no commit when it is
# made, so it cannot go stale in the queue; the dispatch resolves it on GitHub and records the commit.
export SHIM_GH_HEADS="$TMP/gh-heads"
printf 'claude/topic %s\n' "$good" > "$SHIM_GH_HEADS"
: > "$SHIM_GH_COMMIT_LOG"
expect "a head-of request is reserved as it is, asking GitHub nothing" 0 '"requested_revision": "head-of:claude/topic"' -- \
  "${FWR[@]}" execution reserve "$(rv_req rv-head head-of:claude/topic)"
[ -s "$SHIM_GH_COMMIT_LOG" ] && ko "a reservation resolved the branch at request time: $(cat "$SHIM_GH_COMMIT_LOG")" || ok "...and records no commit at request time"
grep -q resolved_revision <<<"$out" && ko "the reserved record carries a resolution: $out" || ok "...nor a resolution"
moved_head="${good%??}ee"
printf 'claude/topic %s\n' "$moved_head" > "$SHIM_GH_HEADS"   # the worker pushes while the request waits
printf '{"request_id":"rv-head","evidence":"about to launch"}' > "$TMP/rv-head-dispatch.json"
expect "its dispatch resolves the branch at assignment, to the head GitHub names then" 0 "\"resolved_revision\": \"$moved_head\"" -- \
  "${FWR[@]}" execution dispatch "$TMP/rv-head-dispatch.json"
grep -q "^EXECUTION RESOLVED rv-head: head-of:claude/topic is $moved_head in o/r, read at assignment$" <<<"$out" && ok "...and says so" ||
  ko "no resolution line: $out"
grep -qx "repos/o/r/git/ref/heads/claude/topic" "$SHIM_GH_COMMIT_LOG" && ok "...asking GitHub for that branch of the request's repository" ||
  ko "wrong or no branch read: $(cat "$SHIM_GH_COMMIT_LOG")"
"$FW" execution list | jq -e --arg sha "$moved_head" '[.[] | select(.request_id == "rv-head")][0] | .resolved_revision == $sha and (.history[-1].data.resolved_revision == $sha)' >/dev/null &&
  ok "...kept on the record and its dispatch entry" || ko "the resolution is not on the record"
jq -n --arg sha "$moved_head" '{request_id:"rv-head", verdict:"pass", log:"/logs/x", evidence:"fixture run", handle:"fixture", remote_checkout:"/w/x", observed_sha:$sha}' > "$TMP/rv-head-done.json"
"${FWR[@]}" execution conclude "$TMP/rv-head-done.json" >/dev/null || ko "could not conclude rv-head (setup)"
"$FW" execution list | jq -e --arg sha "$moved_head" '[.[] | select(.request_id == "rv-head")][0] | .state == "concluded" and .resolved_revision == $sha' >/dev/null &&
  ok "...and on the conclusion" || ko "the concluded record lost its resolution"
: > "$SHIM_GH_COMMIT_LOG"
expect "a head-of run resolves in the same call" 0 "\"resolved_revision\": \"$moved_head\"" -- "${FWR[@]}" execution run "$(rv_req rv-head2 head-of:claude/topic)"
fixture_done rv-head2
expect "a head-of branch GitHub does not have is refused, nothing recorded" 1 "EXECUTION REFUSED: head-of:claude/gone: GitHub has no branch claude/gone in o/r" -- \
  "${FWR[@]}" execution run "$(rv_req rv-head3 head-of:claude/gone)"
[ -z "$(state_of rv-head3)" ] && ok "...and nothing was reserved" || ko "a refused head-of run left a record: $(state_of rv-head3)"
expect "a GitHub that cannot resolve the branch is UNVERIFIED (exit 4)" 4 "^EXECUTION UNVERIFIED github.com: head-of:claude/topic could not be resolved in o/r" -- \
  env SHIM_GH=down "${FWR[@]}" execution run "$(rv_req rv-head4 head-of:claude/topic)"
expect "a malformed head-of is refused at reserve" 1 "is not head-of:<one branch name>" -- \
  "${FWR[@]}" execution reserve "$(rv_req rv-head5 'head-of:main plus edits')"
expect "head-of:HEAD names no branch, refused at reserve" 1 "is not head-of:<one branch name>" -- \
  "${FWR[@]}" execution reserve "$(rv_req rv-head6 'head-of:HEAD')"
unset SHIM_GH_HEADS
}

section "execution assign" && {
need_lease
# ludics#869: a coordinator answered each EXECUTION_REQUEST by hand -- the reservation completed,
# `execution run` or `window`, then the EXECUTION_ASSIGNED message -- and once sent the message for
# a window the registry refused. `execution assign` composes those calls and prints an assignment
# only for a step that exited 0, several requests per call, a `runner` wrapped into the leg form.
FWA=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4 other=2" "$FW")
asha=$(printf 'b%.0s' $(seq 40))
as_base() { # <transport> -> the coordinator's completion of every request
  jq -n --arg t "$1" '{wave:"w", worker:"/root/w869", transport:$t, agent_host:"testbox", repository:"o/r",
    issue:"o/r#869", purpose:"assign fixture"}' > "$TMP/as-base-$1.json"
  printf '%s' "$TMP/as-base-$1.json"
}
as_block() { # <id> <host> <kind> <revision> [jq object merged in] -> one request block's JSON
  jq -c -n --arg id "$1" --arg host "$2" --arg kind "$3" --arg rev "$4" --argjson more "${5:-"{}"}" \
    '{request_id:$id, execution_host:$host, kind:$kind, requested_revision:$rev, purpose:"assign block fixture", log:"-"} + $more'
}
as_msg() { # <name> <block JSON>... -> a worker's final message carrying the blocks, as a file
  local f="$TMP/as-$1.txt" b; shift
  { echo "Two legs for the next step:"; for b in "$@"; do printf '    EXECUTION_REQUEST\n%s\n    END_EXECUTION_REQUEST\n' "$b"; done; } > "$f"
  printf '%s' "$f"
}
as_run() { # <args...>: assign, its stdout in $msg and its stderr in $said, its status in $rc
  msg=$("${FWA[@]}" execution assign "$@" 2>"$TMP/as-said"); rc=$?; said=$(cat "$TMP/as-said")
}
state_as() { "$FW" execution list | jq -r --arg id "$1" '[.[] | select(.request_id == $id) | .state] | join(",")'; }
leg_run='{"runner":"tools/test-run.sh run --suite b","clone":"/srv/proj","checkout":"/srv/wt b"}'
two=$(as_msg two "$(as_block as-1 testbox correctness "$asha" '{"command":"tools/test-run.sh run a","checkout":"/w/as-1"}')" \
  "$(as_block as-2 other correctness "$asha" "$leg_run")")
as_run "$(as_base subagent)" "$two"
[ "$rc" -eq 0 ] && [ "$(grep -c '^EXECUTION_ASSIGNED ' <<<"$msg")" -eq 2 ] && grep -qx 'EXECUTION_ASSIGNED as-1' <<<"$msg" &&
  grep -qx 'EXECUTION_ASSIGNED as-2' <<<"$msg" && ok "two requests on distinct boxes are assigned in one call" ||
  ko "two requests did not make two assignments (rc=$rc): $msg -- $said"
grep -qx "ASSIGN ASSIGNED as-1 correctness testbox $asha" <<<"$said" && grep -qx "ASSIGN ASSIGNED as-2 correctness other $asha" <<<"$said" &&
  ok "...one outcome line each" || ko "outcome lines: $said"
[ "$(state_as as-1),$(state_as as-2)" = "launching,launching" ] && ok "...each reserved and dispatched by execution run" ||
  ko "states: $(state_as as-1),$(state_as as-2)"
grep -Fqx "command: tools/test-run.sh run a" <<<"$msg" && grep -Fqx "checkout: /w/as-1" <<<"$msg" && grep -Fqx "revision: $asha" <<<"$msg" &&
  ok "...a command sent as written, with its revision and checkout" || ko "as-1's assignment: $msg"
# Composition pins the wording. The generated leg has its own line, so check as-1 alone.
awk '/^EXECUTION_ASSIGNED / {direct = ($2 == "as-1")} direct && /^run it as: [^[:space:]]/ {found = 1} END {exit !found}' <<<"$msg" &&
  ok "...a direct correctness command has run instructions" || ko "correctness form missing: $msg"
grep -Fq 'run it as: the command above already uses execution leg' <<<"$msg" &&
  ok "...a generated leg runs as written" || ko "leg form missing: $msg"
grep -Fq "execution leg --request as-2 --rev $asha --checkout /srv/proj --worktree '/srv/wt b' --wait-window -- tools/test-run.sh run --suite b" <<<"$msg" &&
  ok "...a runner wrapped into the leg form, --wait-window added for correctness" || ko "as-2's leg form: $msg"
grep -q '"request_id"' <<<"$msg" && ko "a record reached the message: $msg" || ok "...and the records stay on stderr"
as_run "$(as_base subagent)" "$two"
[ "$rc" -eq 0 ] && [ -z "$msg" ] && [ "$(grep -c '^ASSIGN ALREADY as-[12]: the registry holds it launching' <<<"$said")" -eq 2 ] &&
  ok "the same call again assigns nothing twice: each answers ALREADY" || ko "a retry (rc=$rc): $msg -- $said"
# A board added after dispatch is repaired through ALREADY, under the board lease lock.
"$FW" board set --create --new-row w as-row worker=/root/w869 'placements=[{"box":"testbox","path":"/worker"}]' exec_hosts=testbox >/dev/null || ko "could not create assignment row"
as_run "$(as_base subagent)" "$two" --request as-1
[ "$rc" -eq 0 ] && [ -z "$msg" ] && ok "ALREADY records a dispatched checkout without another assignment" || ko "board retry: $rc $msg $said"
as_run "$(as_base subagent)" "$two" --request as-1
as_placed='.tasks[] | select(.task == "as-row") | "\([.placements[] | "\(.box):\(.path)"] | join(";"))|\(.fields.exec_hosts)|\(.fields.farside)"'
got=$("$FW" board show w --json | jq -r "$as_placed")
[ "$got" = "testbox:/worker;testbox:/w/as-1|testbox|null" ] && ok "assignment retry preserves worker placement and one copy of its leg" || ko "placement: $got"
# ludics#1558: a checkout with a blank is one structured placement, recorded whole; no prefix of it is a word.
as_run "$(as_base subagent)" "$two" --request as-2
[ "$rc" -eq 0 ] && [ -z "$msg" ] && ! grep -q 'ASSIGN BOARD NOTE' <<<"$said" && ok "a whitespace checkout is recorded whole" || ko "spaced placement: $rc $msg $said"
got=$("$FW" board show w --json | jq -r "$as_placed")
[ "$got" = "testbox:/worker;testbox:/w/as-1;other:/srv/wt b|testbox,other|null" ] && ok "...beside the earlier placements, each once" || ko "spaced placements: $got"
"$FW" board set w as-row worker=completed-fixture >/dev/null || ko "could not retire assignment fixture row"
# The other run on testbox is still launching. Only the committed policy counts, even without an order file.
as_repo="$TMP/as-project"
git init -q -b main "$as_repo" && mkdir -p "$as_repo/.github" &&
  printf 'requires-grammar 3\nrun-writes-gib 999999999\n' > "$as_repo/.github/fleet-leg" &&
  git -C "$as_repo" add .github/fleet-leg && git -C "$as_repo" commit -qm "placement disk budget" &&
  git -C "$as_repo" update-ref refs/remotes/origin/main HEAD || ko "could not stage placement disk budget (setup)"
: > "$as_repo/.github/fleet-leg"
jq -n --arg co "$as_repo" '{wave:"w",repository:"o/r",checkout:$co,worker_prefix:"w",agent_host:"testbox",transport:"subagent",
  kind:"claude",standing_purpose:"iterate",vars:{MAIN:"main"},places:{testbox:{needs:["cc"]}}}' > "$TMP/as-wave.json"
as_need=$(as_msg disk "$(as_block as-disk testbox correctness "$asha" '{"runner":"true","needs":"cc","clone":"/srv/proj","checkout":"/srv/wt"}')")
FLEET_LEG_MIN_FREE_GIB=1 FLEET_SKILLS_REPO="$TMP/dispatcher" as_run "$(as_base subagent)" "$as_need" --wave "$TMP/as-wave.json"
[ "$rc" -eq 1 ] && [ -z "$msg" ] && grep -q "^ASSIGN NO ROOM as-disk testbox: .*need 1999999998 GiB" <<<"$said" &&
  grep -q "no box took it (no room: testbox)" <<<"$said" && [ -z "$(state_as as-disk)" ] &&
  ok "a disk-short box is passed over before reserving, counting the launching run" || ko "placement disk budget: $rc $msg $said"
# ludics#1475, THE PROBE: a block whose box does not answer ssh is not reserved or dispatched; the
# call says ASLEEP, exits 1 (retryable) and names the box in its status for the driver to wake.
asleep=$(as_msg asleep "$(as_block as-y testbox correctness "$asha" '{"command":"tools/test-run.sh run y"}')" \
  "$(as_block as-z other correctness "$asha" '{"command":"tools/test-run.sh run z"}')")
msg=$(env SHIM_SSH_DOWN=other "${FWA[@]}" execution assign "$(as_base subagent)" "$asleep" --status "$TMP/as-asleep.json" 2>"$TMP/as-said"); rc=$?
said=$(cat "$TMP/as-said")
[ "$rc" -eq 1 ] && [ -z "$msg" ] && grep -q "^ASSIGN ASLEEP as-z other: it does not answer ssh from here (ssh: connect to host other port 22: Connection timed out); nothing asked" <<<"$said" &&
  ok "a block whose box does not answer is ASLEEP, exit 1, nothing printed" || ko "an asleep box (rc=$rc): $msg -- $said"
[ -z "$(state_as as-z)" ] && ok "...and nothing reserved for it" || ko "an asleep box's block was reserved: $(state_as as-z)"
grep -q "^ASSIGN HELD as-y: held with this call's asleep box(es) other; nothing asked" <<<"$said" && [ -z "$(state_as as-y)" ] &&
  ok "...nor for its sibling on a box that answers: the call is held whole" || ko "the sibling: $(state_as as-y) -- $said"
[ "$(jq -c .asleep "$TMP/as-asleep.json")" = '["other"]' ] && ok "...its box in the status's asleep" || ko "status: $(cat "$TMP/as-asleep.json")"
as_run "$(as_base subagent)" "$asleep"
[ "$rc" -eq 0 ] && grep -qx 'EXECUTION_ASSIGNED as-z' <<<"$msg" && grep -qx 'EXECUTION_ASSIGNED as-y' <<<"$msg" &&
  ok "...and the same call, once it answers, assigns the turn whole" || ko "asleep retry (rc=$rc): $said"
fixture_done as-y; fixture_done as-z
# One refused among two: a measurement window on `other`, which as-2 holds (not standing), is
# pending (exit 3, registry.py's THE PENDING WINDOW), so it is not assigned.
mixed=$(as_msg mixed "$(as_block as-3 testbox correctness "$asha" '{"command":"tools/test-run.sh run c"}')" \
  "$(as_block as-4 other measurement "$asha" '{"command":"tools/bench.sh"}')")
as_run "$(as_base subagent)" "$mixed" --no-gap
[ "$rc" -eq 1 ] && grep -qx 'EXECUTION_ASSIGNED as-3' <<<"$msg" && ! grep -q 'as-4' <<<"$msg" &&
  ok "one refused among two leaves the other assigned, exit 1" || ko "a partial refusal (rc=$rc): $msg -- $said"
grep -q '^ASSIGN REFUSED as-4: the window exited 3 (above); nothing assigned; it is pending' <<<"$said" && grep -qx "ASSIGN ASSIGNED as-3 correctness testbox $asha" <<<"$said" &&
  ok "...each line stating its own outcome" || ko "outcome lines: $said"
[ -z "$(state_as as-4)" ] && ok "...and the refused window recorded nothing" || ko "as-4 left a record: $(state_as as-4)"
as_run "$(as_base subagent)" "$mixed" --no-gap --request as-4 --status "$TMP/as-status.json"
[ "$rc" -eq 1 ] && [ -z "$msg" ] && grep -q '^ASSIGN REFUSED as-4' <<<"$said" &&
  ok "a refused window alone prints no assignment, exit nonzero" || ko "a refused window (rc=$rc): $msg -- $said"
# THE WINDOW REFUSAL (ludics#1962): 7200 is WINDOW_START_WAIT and the measurement's default deadline.
[ "$(jq -c .windows "$TMP/as-status.json")" = '[{"request":"as-4","pending":true,"left":7200,"facts":"window as-4 is pending behind as-2"}]' ] &&
  ok "...and its status names the pending window" || ko "status: $(cat "$TMP/as-status.json")"
# A head-of request is assigned at the commit the branch names at assignment.
export SHIM_GH_HEADS="$TMP/as-heads"
amoved="${asha%??}ee"; printf 'claude/w869 %s\n' "$amoved" > "$SHIM_GH_HEADS"
as_run "$(as_base subagent)" "$(as_msg head "$(as_block as-5 testbox correctness head-of:claude/w869 "$leg_run")")"
[ "$rc" -eq 0 ] && grep -Fqx "revision: $amoved" <<<"$msg" && grep -Fq -- "--rev $amoved --checkout" <<<"$msg" &&
  ok "a head-of request is assigned at the resolved SHA, in the leg's --rev too" || ko "a head-of assignment (rc=$rc): $msg -- $said"
# Action-required status comes from the admission checks, including a GitHub 404 and the anchor's roster.
as_run "$(as_base subagent)" "$(as_msg gone "$(as_block as-gone testbox correctness head-of:claude/gone "$leg_run")")"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && grep -Fq "GitHub has no branch claude/gone" <<<"$said" &&
  [ -z "$(state_as as-gone)" ] && ok "a missing head-of branch needs action, with no assignment or record" ||
  ko "missing branch outcome (rc=$rc): $msg -- $said"
grep -q '^ASSIGN ACTION REQUIRED as-gone: .*Check repository access, push the branch, or name the full SHA of a commit already visible to GitHub$' <<<"${said##*$'\n'}" &&
  ok "...the driver diagnostic names the request and carries the missing-branch cure" || ko "missing branch diagnostic: $said"
SHIM_GH_NO_COMMIT="$asha" as_run "$(as_base subagent)" "$(as_msg absent "$(as_block as-absent testbox correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && grep -Fq "is no commit of o/r" <<<"$said" &&
  [ -z "$(state_as as-absent)" ] && ok "a missing SHA needs action, with no assignment or record" ||
  ko "missing SHA outcome (rc=$rc): $msg -- $said"
SHIM_GH=down as_run "$(as_base subagent)" "$(as_msg unverified "$(as_block as-unverified testbox correctness head-of:claude/w869 "$leg_run")")"
[ "$rc" -eq 4 ] && [ -z "$msg" ] && grep -Fq "EXECUTION UNVERIFIED" <<<"$said" &&
  ok "an unanswered GitHub lookup stays unknown" || ko "unanswered GitHub outcome (rc=$rc): $msg -- $said"
unset SHIM_GH_HEADS
as_run "$(as_base subagent)" "$(as_msg unreservable "$(as_block as-unreservable TESTBOX measurement "$asha" '{"command":"true"}')")" --no-gap
[ "$rc" -eq 5 ] && [ -z "$msg" ] && grep -Fq "execution_host must exactly match a canonical FLEET_BOXES entry" <<<"$said" &&
  [ -z "$(state_as as-unreservable)" ] && ok "a noncanonical host needs action, with no assignment or record" ||
  ko "unreservable host outcome (rc=$rc): $msg -- $said"
as_run "$(as_base subagent)" "$(as_msg collision "$(as_block AS-1 testbox correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && grep -Fq "request_id collides with an existing identity by case" <<<"$said" &&
  [ "$(state_as as-1)" = launching ] && ok "an id collision needs action and preserves the existing assignment" ||
  ko "id collision outcome (rc=$rc): $msg -- $said"
jq --arg sha "$asha" '. + {request_id:"as-reserved", execution_host:"testbox", kind:"correctness", requested_revision:$sha}' \
  "$(as_base subagent)" > "$TMP/as-reserved.json"
setup_step "could not reserve as-reserved (setup)" "${FWA[@]}" execution reserve "$TMP/as-reserved.json"
as_run "$(as_base subagent)" "$(as_msg conflict "$(as_block as-reserved other correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && grep -Fq "request_id already names a different assignment" <<<"$said" &&
  [ "$(state_as as-reserved)" = reserved ] && ok "a conflicting reserved id needs action and stays reserved" ||
  ko "reserved id outcome (rc=$rc): $msg -- $said"
fixture_done as-reserved
# THE TRANSPORT (quirk 37): "native" is refused, naming the accepted values.
as_run "$(as_base native)" "$(as_msg native "$(as_block as-6 testbox correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && grep -Fq 'invalid transport "native": one of subagent, app, cli, coordinator' <<<"$said" &&
  ok "a native transport needs action, naming the accepted values" || ko "a native transport (rc=$rc): $msg -- $said"
as_run "$(as_base subagent)" "$(as_msg full "$(as_block as-fill other correctness "$asha" '{"command":"true"}')" \
  "$(as_block as-busy other correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 1 ] && grep -qx 'EXECUTION_ASSIGNED as-fill' <<<"$msg" && grep -Fq "correctness slots 2/2 on other taken" <<<"$said" &&
  [ -z "$(state_as as-busy)" ] && ok "a full box retains the retryable refusal status" ||
  ko "capacity outcome (rc=$rc): $msg -- $said"
# The boundary: a malformed block refuses the whole call before the registry is asked.
expect "an assignment needs the worker's purpose even if the base has one" 2 'block 1 (as-no-purpose) must give purpose, a nonempty string' -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$(as_msg no-purpose "$(as_block as-no-purpose testbox correctness "$asha" '{"command":"true"}' | jq -c 'del(.purpose)')")"
expect "a block naming a field outside the allowlist refuses the call, nothing assigned" 2 "block 2 (as-8) names standing" -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$(as_msg bad "$(as_block as-7 testbox correctness "$asha" '{"command":"true"}')" \
    "$(as_block as-8 testbox correctness "$asha" '{"command":"true","standing":true}')")"
[ -z "$(state_as as-7)" ] && ok "...not even its well-formed sibling" || ko "as-7 was reserved: $(state_as as-7)"
expect "a runner without its clone is refused" 2 "a runner needs clone" -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$(as_msg noclone "$(as_block as-9 testbox correctness "$asha" '{"runner":"true","checkout":"/w"}')")"
expect "a clone beside a command is refused, saying what to write instead" 2 'gives clone beside command, .*: drop "clone" .* or give "runner"' -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$(as_msg cmdclone "$(as_block as-10 testbox correctness "$asha" '{"command":"true","clone":"/srv/proj","checkout":"/w"}')")"
# ludics#1752: a checkout naming the shared clone is refused before its reservation, the worktree named
# off the registry's records alone (no --wave): the worker's standing one there.
jq -n --arg rev "$asha" '{request_id:"as-standing", wave:"w", worker:"/root/w869", transport:"subagent", agent_host:"testbox",
  execution_host:"other", kind:"correctness", repository:"o/r", issue:"o/r#869", purpose:"standing", requested_revision:$rev,
  standing:true, evidence:"fixture", checkout:"/srv/cl-worktrees/w869-gpu"}' > "$TMP/as-standing.json"
setup_step "could not reserve the standing record (setup)" "${FWA[@]}" execution run "$TMP/as-standing.json"
in_clone=$(as_msg inclone "$(as_block as-11 other correctness "$asha" '{"command":"true","checkout":"/srv/cl/"}')")
as_run "$(as_base subagent)" "$in_clone"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && [ -z "$(state_as as-11)" ] &&
  grep -Fq 'ASSIGN REFUSED as-11: its checkout /srv/cl/ is the shared clone on other' <<<"$said" &&
  grep -Fq 'the worktree recorded for this worker there, /srv/cl-worktrees/w869-gpu; nothing asked' <<<"$said" &&
  ok "a checkout naming the shared clone reserves nothing and names the recorded worktree" || ko "shared clone (rc=$rc): $msg -- $said"
expect "a dispatched request no leg was released for concludes by its id alone" 0 '"verdict": "not-launched"' -- \
  "${FWA[@]}" execution conclude as-fill --never-started
expect "...its retry gets the landed payload" 0 '"verdict": "not-launched"' -- "${FWA[@]}" execution conclude as-fill --never-started
expect "...a standing reservation is refused" 1 "^NEVER-STARTED REFUSED: as-standing is a standing reservation" -- \
  "${FWA[@]}" execution conclude as-standing --never-started
jq -n '{request_id:"as-2", state:"running", evidence:"seen"}' > "$TMP/as-running.json"
setup_step "could not record as-2 running (setup)" "${FWA[@]}" execution record "$TMP/as-running.json"
expect "...and so is one whose record shows a run" 1 "^NEVER-STARTED REFUSED: as-2 is [a-z]*, not reserved or launching" -- \
  "${FWA[@]}" execution conclude as-2 --never-started
expect "an all-whitespace request id is refused before dispatch" 2 "must give request_id, a nonempty string" -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$(as_msg blank-id "$(as_block ' ' testbox correctness "$asha" '{"command":"true"}')")"
expect "an all-whitespace measurement host is refused before dispatch" 2 "must give execution_host, a nonempty string" -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$(as_msg blank-host "$(as_block as-no-host ' ' measurement "$asha" '{"command":"true"}')")"
expect "a message with no block is refused" 2 "no EXECUTION_REQUEST ... END_EXECUTION_REQUEST block" -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$TMP/as-base-subagent.json"
expect "--unstick needs the --message file it sends" 2 "--unstick sends the --message file" -- \
  "${FWA[@]}" execution assign "$(as_base subagent)" "$two" --unstick testbox w869
# ludics#1234: a lost lease is assign's own exit, read off its gated calls' statuses (a new block's halt check,
# an ALREADY block's placement write), never their words; its --status file names the call.
lost_msg=$(as_msg lost "$(as_block as-lost testbox correctness "$asha" '{"command":"true"}')")
msg=$(env FLEET_COORDINATOR=other-session "${FWA[@]}" execution assign "$(as_base subagent)" "$lost_msg" --message "$TMP/as-lost.md" \
  --unstick testbox w869 --status "$TMP/as-status.json" 2>"$TMP/as-said"); rc=$?; said=$(cat "$TMP/as-said")
[ "$rc" -eq 6 ] && [ -z "$msg" ] && grep -q '^ASSIGN LEASE LOST: the halt check was refused on the lease' <<<"$said" &&
  [ -z "$(state_as as-lost)" ] && ok "a halt check refused on the lease is assign's lost lease status, nothing reserved" ||
  ko "a lost lease at the halt check (rc=$rc): $msg -- $said"
[ "$(jq -c . "$TMP/as-status.json")" = '{"exit":6,"unstick":"nothing-assigned","tally":[],"lease_lost":"the halt check","asleep":[]}' ] &&
  ok "...and its status file names the call" || ko "status: $(cat "$TMP/as-status.json")"
msg=$(env FLEET_COORDINATOR=other-session "${FWA[@]}" execution assign "$(as_base subagent)" "$two" --request as-1 \
  --status "$TMP/as-status.json" 2>"$TMP/as-said"); rc=$?; said=$(cat "$TMP/as-said")
[ "$rc" -eq 6 ] && grep -q '^ASSIGN LEASE LOST as-1: its placement write was refused on the lease' <<<"$said" &&
  [ "$(jq -r .lease_lost "$TMP/as-status.json")" = "the placement of as-1" ] &&
  ok "...as is an ALREADY block's placement write refused on the lease" || ko "a lost lease at the placement (rc=$rc): $said"
for id in as-1 as-2 as-3 as-5 as-standing; do fixture_done "$id"; done
# THE LONG WINDOW (ludics#1715): a measurement past 1800 s that would suspend another worker is the
# coordinator's to approve, by request id, before anything is reserved.
jq '.request_id = "as-peer" | .worker = "/root/w-peer" | .checkout = "/srv/cl-worktrees/w-peer"' "$TMP/as-standing.json" > "$TMP/as-peer.json"
setup_step "could not reserve the other worker's standing record (setup)" "${FWA[@]}" execution run "$TMP/as-peer.json"
long=$(as_msg long "$(as_block as-long other measurement "$asha" '{"command":"tools/bench.sh","deadline":18000}')")
as_run "$(as_base subagent)" "$long"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && [ -z "$(state_as as-long)" ] && tail -n 1 <<<"$said" | grep -Fq \
  "ASSIGN ACTION REQUIRED as-long: its measurement window on other, deadline 18000s, is past the 1800s this wave assigns without asking, and suspends 1 other worker there until it concludes: /root/w-peer of w (as-peer);" &&
  ok "a long measurement window over another worker's reservation goes to the coordinator, nothing reserved" || ko "the long window (rc=$rc): $msg -- $said"
as_run "$(as_base subagent)" "$long" --allow-suspend as-long
[ "$rc" -eq 0 ] && grep -qx 'EXECUTION_ASSIGNED as-long' <<<"$msg" && [ "$(state_as as-long),$(state_as as-peer)" = "launching,suspended" ] &&
  ok "...and --allow-suspend assigns it, suspending that worker" || ko "the approved window (rc=$rc): $msg -- $said -- $(state_as as-long),$(state_as as-peer)"
grep -q '^ASSIGN WARNING as-long: EXACT HEAD ONLY' <<<"$said" && grep -q '^warning: EXACT HEAD ONLY' <<<"$msg" &&
  ok "a measurement without inputs warns both coordinator and worker" || ko "missing carry warning: $msg -- $said"
as_run "$(as_base subagent)" "$(as_msg behind "$(as_block as-behind other correctness "$asha" '{"command":"true"}')")" --status "$TMP/as-status.json"
[ "$rc" -eq 1 ] && [ -z "$msg" ] && jq -e '.windows | length == 1 and (.[0] | .request == "as-behind" and .pending == false and .left > 18000 and .left <= 21600
    and (.facts | startswith("measurement window as-long of wave w, task ")))' "$TMP/as-status.json" >/dev/null &&
  ok "a run refused behind an open window has its deadline in the status (ludics#1962)" || ko "behind a window (rc=$rc): $(cat "$TMP/as-status.json") -- $said"
for id in as-long as-peer; do fixture_done "$id"; done
# ludics#2055, THE RANKING: the project's order names testbox first; the recorded times name `other`.
printf 'need cc testbox other\n' > "$as_repo/.github/fleet-placement"
rm -f "$as_repo/.github/fleet-leg"
git -C "$as_repo" add -A .github && git -C "$as_repo" commit -qm "placement order" &&
  git -C "$as_repo" update-ref refs/remotes/origin/main HEAD || ko "could not stage the placement order (setup)"
jq '.places = {testbox:{needs:["cc"]},other:{needs:["cc"],checkout:"/srv/ot/proj"}}' "$TMP/as-wave.json" > "$TMP/as-wave2.json"
as_ran() { # <box> <clone> <minutes>: one pass of `tools/gate.sh all` in that box's batch log, an hour ago
  mkdir -p "$TMP/as-slots/$1" &&
    jq -nc --arg wt "$2-placed/x-1" --argjson s "$(($3 * 60))" 'def at: strftime("%Y-%m-%dT%H:%M:%S+00:00"); (now | floor - 3600) as $end
      | {started: ($end - $s | at), ended: ($end | at), exit: 0, command: "tools/gate.sh all", checkout: $wt, cwd: $wt, kind: "cpu"}' \
      > "$TMP/as-slots/$1/batches.jsonl"
}
as_place() { # <request id> [assign word...]: a run that names a need and no box
  local id="$1"; shift
  SHIM_SSH_LOCAL=other FLEET_SLOT_STATE="$TMP/as-slots" FLEET_LEG_MIN_FREE_GIB=1 FLEET_SKILLS_REPO="$TMP/dispatcher" \
    as_run "$(as_base subagent)" "$(as_msg "$id" "$(as_block "$id" testbox correctness "$asha" \
      '{"runner":"tools/gate.sh all","needs":"cc"}' | jq -c 'del(.execution_host)')")" --wave "$TMP/as-wave2.json" "$@"
}
setup_step "could not log testbox's pass (setup)" as_ran testbox "$as_repo" 40
setup_step "could not log other's pass (setup)" as_ran other /srv/ot/proj 20
as_place as-timed
[ "$rc" -eq 0 ] && grep -qx 'EXECUTION_ASSIGNED as-timed.on-other' <<<"$msg" && [ "$(state_as as-timed.on-other)" = launching ] &&
  grep -qx 'placed: other (request as-timed; expected to finish first of the 2 boxes with an estimate, in about 20 min (median of 1 run 20 min, wait 0 min))' <<<"$msg" &&
  ok "a run with recorded times goes to the box expected to finish first" || ko "placement by recorded time (rc=$rc): $msg -- $said"
fixture_done as-timed.on-other
rm -f "$TMP/as-slots/testbox/batches.jsonl" "$TMP/as-slots/other/batches.jsonl"
as_place as-untimed
[ "$rc" -eq 0 ] && grep -qx 'EXECUTION_ASSIGNED as-untimed.on-testbox' <<<"$msg" &&
  grep -qx "placed: testbox (request as-untimed; the first box of need cc's order; no recorded time of this command there)" <<<"$msg" &&
  ok "...and one without goes by the project's order, saying so" || ko "placement without a time (rc=$rc): $msg -- $said"
fixture_done as-untimed.on-testbox
# ludics#1476: THE TRIAGE BASE under a halt -- the owner's assignment admitted as the halt's triage,
# everyone else's refused, and after the lift the owner's assignments are ordinary ones.
"$FW" halt "cc red at abc, owner w869t" >/dev/null || ko "could not halt (setup)"
ahid=$(halt_id)
jq --arg h "$ahid" '. + {worker:"/root/w869t", triage_reason:"owner of red abc", triage_boxes:["other","testbox"], triage_halt:$h}' \
  "$(as_base subagent)" > "$TMP/as-base-triage.json"
jq '.triage_halt = "h0"' "$TMP/as-base-triage.json" > "$TMP/as-base-stale.json"
as_run "$(as_base subagent)" "$(as_msg ord "$(as_block as-ord other correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && [ -z "$(state_as as-ord)" ] && tail -n 1 <<<"$said" | grep -q \
    '^ASSIGN ACTION REQUIRED as-ord: launches halted; ordinary reservations refused .*execution assign --owed as-ord; any other waits for resume-launches$' &&
  ok "under a halt an ordinary worker's assignment is refused, naming the route of an owed run" || ko "an ordinary assignment under a halt (rc=$rc): $msg -- $said"
# ludics#2038: the halt is read before the probe, so a sleeping box is not even asked, let alone woken.
msg=$(env SHIM_SSH_DOWN=other "${FWA[@]}" execution assign "$(as_base subagent)" "$TMP/as-ord.txt" --status "$TMP/as-status.json" 2>"$TMP/as-said"); rc=$?
said=$(cat "$TMP/as-said")
[ "$rc" -eq 5 ] && [ -z "$msg" ] && [ "$(jq -c .asleep "$TMP/as-status.json")" = '[]' ] && ! grep -q 'ASLEEP' <<<"$said" &&
  tail -n 1 <<<"$said" | grep -q '^ASSIGN ACTION REQUIRED as-ord: launches halted; ' &&
  ok "...as it is with its box asleep, which the call names for no wake" || ko "a halted request to a sleeping box (rc=$rc): $msg -- $said"
# ludics#1965: the correctness run an open PR in review already owes, on the coordinator's word.
as_run "$(as_base subagent)" "$TMP/as-ord.txt" --owed as-ord
got=$("$FW" execution list | jq -r '.[] | select(.request_id == "as-ord") | "\(.state) \(.owed_halt) \(.halt_identity // "none") \(.request | has("owed_run"))|\(.history[-1].data.evidence)"')
[ "$rc" -eq 0 ] && grep -qx 'EXECUTION_ASSIGNED as-ord' <<<"$msg" && [ "${got%%|*}" = "launching $ahid none false" ] &&
  [[ "$got" == *"admitted under halt $ahid as a run an open PR in review already owes (THE OWED RUN); the halt's reason: cc red at abc, owner w869t" ]] &&
  ok "...and --owed admits it, its record naming the halt it ran under" || ko "an owed run (rc=$rc): $got -- $msg -- $said"
fixture_done as-ord
as_run "$TMP/as-base-triage.json" "$(as_msg tri "$(as_block as-tri other correctness "$asha" '{"command":"true"}')")"
got=$("$FW" execution list | jq -r '.[] | select(.request_id == "as-tri") | "\(.halt_identity) \(.triage_boxes | join(",")) \(.request.triage_reason)"')
[ "$rc" -eq 0 ] && grep -qx 'EXECUTION_ASSIGNED as-tri' <<<"$msg" && [ "$got" = "$ahid other,testbox owner of red abc" ] &&
  ok "...the triage owner's, from its base, is admitted as the halt's triage" || ko "a triage assignment (rc=$rc): $got -- $msg -- $said"
# ludics#2038: the run the owner's fix-forward PR owes goes beside the triage record it holds on that box.
as_run "$TMP/as-base-triage.json" "$(as_msg triowed "$(as_block as-triowed other correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 1 ] && [ -z "$msg" ] && grep -q 'one triage record per box' <<<"$said" &&
  ok "...its second request on the box is not" || ko "a second triage request (rc=$rc): $msg -- $said"
as_run "$TMP/as-base-triage.json" "$TMP/as-triowed.txt" --owed as-triowed
got=$("$FW" execution list | jq -r '.[] | select(.request_id == "as-triowed") | "\(.owed_halt) \(.halt_identity // "none") \(.triage_boxes // "none") \(.request.triage_reason // "none")"')
[ "$rc" -eq 0 ] && grep -qx 'EXECUTION_ASSIGNED as-triowed' <<<"$msg" && [ "$got" = "$ahid none none none" ] && [ "$(state_as as-tri)" = launching ] &&
  ok "...unless --owed names it, an owed run beside the triage's record" || ko "a triage owner's owed run (rc=$rc): $got -- $msg -- $said"
fixture_done as-triowed
as_run "$TMP/as-base-stale.json" "$(as_msg stale "$(as_block as-stale testbox correctness "$asha" '{"command":"true"}')")"
[ "$rc" -eq 5 ] && [ -z "$msg" ] && grep -Fq "the triage was appointed under halt h0, but the standing halt is $ahid" <<<"$said" &&
  [ -z "$(state_as as-stale)" ] && ok "...one appointed under another halt is refused" || ko "a stale triage assignment (rc=$rc): $msg -- $said"
fixture_done as-tri
"$FW" resume-launches >/dev/null || ko "could not resume launches (setup)"
as_run "$TMP/as-base-triage.json" "$(as_msg after "$(as_block as-after other correctness "$asha" '{"command":"true"}')")"
got=$("$FW" execution list | jq -r '.[] | select(.request_id == "as-after") | "\(.request.triage_reason // "none") \(.halt_identity // "none")"')
[ "$rc" -eq 0 ] && [ "$got" = "none none" ] && ok "...and after the lift the owner's assignments are ordinary ones" || ko "after the lift (rc=$rc): $got -- $said"
fixture_done as-after
# ludics#1696: a CLI worker's request answered by hand. A coordinator read --wake as resuming a
# Gemini (agy) worker, then captured a call's `> file 2>&1` and resumed the worker with the steps'
# records. A base naming a CLI worker without --unstick asks nothing; with it, the asleep box is woken
# (a stand-in wake-lab.sh that prints a record-shaped line on its stdout), and the worker's next turn
# is the assignment text alone.
jq '.transport = "cli" | .worker = "w1696"' "$(as_base subagent)" > "$TMP/as-base-cli.json"
cli_req=$(as_msg cli "$(as_block as-cli other correctness "$asha" '{"command":"tools/test-run.sh run cli"}')")
printf 'Coordinator note\n' > "$TMP/as-cli-note.md"
as_run "$TMP/as-base-cli.json" "$cli_req" --wake --message "$TMP/as-cli-note.md"
[ "$rc" -eq 2 ] && [ -z "$msg" ] && grep -q 'execution assign: the base names a CLI worker (transport cli; .*--unstick <agent-box> <worker> resumes with the assignments (assign writes that file: name a new one, never a note of yours); --wake wakes an asleep execution host, never the worker; nothing asked' <<<"$said" &&
  [ -z "$(state_as as-cli)" ] && [ "$(cat "$TMP/as-cli-note.md")" = "Coordinator note" ] &&
  ok "a CLI worker's assignment without --unstick asks nothing, its --message file untouched" || ko "a CLI base without --unstick (rc=$rc): $msg -- $said"
setup_step "could not launch the gemini worker (setup)" "$FW" launch testbox w1696 --target-repo example/project --kind gemini --brief "$brief" --cwd "$proj" --no-cross
within w1696 "$FW" attach testbox w1696 --interval 1 >/dev/null 2>&1
cp -R "$TMP/dispatcher" "$TMP/as-wake"
cat > "$TMP/as-wake/scripts/wake-lab.sh" <<'WAKEEOF'
#!/usr/bin/env bash
case "$1" in
  endpoint-map) printf '%s\n' testbox 'other other-wsl' ;;
  --wait) printf '{"request_id": "wake-noise", "state": "up"}\n'; echo "woke ${*: -1}" >&2; rm -f "$AS_DOWN" ;;
  *) exit 2 ;;
esac
WAKEEOF
chmod +x "$TMP/as-wake/scripts/wake-lab.sh"
# The lab host is lost once its wake has worked (ludics#1528): the call says ssh's reason and claims no
# failed wake.
printf 'other\n' > "$TMP/as-down"
msg=$(env AS_DOWN="$TMP/as-down" SHIM_SSH_DOWN_FILE="$TMP/as-down" FLEET_LAB_HOST=lab SHIM_SSH_LOCAL=lab SHIM_SSH_DROPS='case "$*" in "bash -s -- "*other*) ;; *) false ;; esac' \
  FLEET_SKILLS_REPO="$TMP/as-wake" FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4 other=2" \
  "$TMP/as-wake/issue-wave/scripts/fleet-worker.sh" execution assign "$(as_base subagent)" "$cli_req" --wake 2>"$TMP/as-said"); rc=$?
said=$(cat "$TMP/as-said")
[ "$rc" -ne 0 ] && [ ! -e "$TMP/as-down" ] && grep -q "^Connection to lab closed by remote host\.$" <<<"$said" &&
  grep -q 'its wake this call did not confirm it is up (wake-lab exit 255, above)' <<<"$said" && [ -z "$(state_as as-cli)" ] &&
  ok "a wake that worked and whose connection was then lost is not called a failed one" || ko "a lost wake (rc=$rc): $msg -- $said"
printf 'other\n' > "$TMP/as-down"
msg=$(env AS_DOWN="$TMP/as-down" SHIM_SSH_DOWN_FILE="$TMP/as-down" FLEET_LAB_HOST=testbox FLEET_SKILLS_REPO="$TMP/as-wake" \
  FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4 other=2" "$TMP/as-wake/issue-wave/scripts/fleet-worker.sh" \
  execution assign "$TMP/as-base-cli.json" "$cli_req" --wake --message "$TMP/as-cli.md" --unstick testbox w1696 2>"$TMP/as-said"); rc=$?
said=$(cat "$TMP/as-said")
[ "$rc" -eq 0 ] && grep -q '^ASSIGN WOKE other: its wake exited 0' <<<"$said" && grep -q '"wake-noise"' <<<"$said" &&
  grep -q '^RESUMED testbox/w1696 kind=gemini ' <<<"$said" && [ "$msg" = "$(cat "$TMP/as-cli.md")" ] &&
  ok "assign --wake wakes the CLI worker's asleep box and resumes the gemini worker with its --message file" ||
  ko "assign --wake --unstick of a gemini worker (rc=$rc): $msg -- $said"
# The agy input file whole, compared as JSON values (no shell substitution trims a newline off it):
# one stream-json user line whose content is the --message file byte for byte.
heard=""; for f in "$ISSUE_WAVE_STATE/workers/w1696/messages/"*.jsonl; do heard=$f; done
[ "$(head -n 1 "$TMP/as-cli.md")" = "EXECUTION_ASSIGNED as-cli" ] && ! grep -q '"request_id"\|^ASSIGN \|^REFRESH \|^BOARD ' "$TMP/as-cli.md" &&
  [ -n "$heard" ] && jq -se --rawfile expected "$TMP/as-cli.md" '. == [{event: "user", message: {content: $expected}}]' "$heard" >/dev/null &&
  ok "...its next turn the EXECUTION_ASSIGNED text and nothing else" || ko "the gemini worker heard: $(cat "$heard" 2>&1)"
expect "...which the worker's turn answers" 0 "DONE testbox/w1696 exit=0 result status=SUCCESS .*gemini did: EXECUTION_ASSIGNED as-cli" -- \
  within w1696 "$FW" attach testbox w1696 --interval 1
"$FW" close testbox w1696 >/dev/null 2>&1
fixture_done as-cli
}

section "execution windows-witness" && {
need_lease
# ludics#1206: a worker's WINDOWS_WITNESS_REQUEST, run by one verb against the registry: the
# measurement on the box's Linux side, the boots and the status read through a fake wake-lab.sh
# (the site's `wake`), the staging and the native driver through an ssh that answers the Windows
# alias here and hands every other call to the suite's shim. The unit suite
# (test_fleetworker_winwitness.py) runs every failure path and the staged scripts themselves.
ww="$TMP/ww"; mkdir -p "$ww/bin"
wsha=$(printf 'b%.0s' $(seq 40))
cat > "$ww/wake" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$WW/calls"
case "$1" in
  endpoint-map) printf '%s\n' 'testbox linux=testbox win=testbox-win lan=testbox-lan' 'winbox win=winbox-win wsl=winbox-wsl' ;;
  status) printf '%s\n' "testbox  os=${WW_OS:-linux}  linux=UP" ;;
  *) [ "${WW_FAIL:-}" != "$1" ] || { printf '%s\n' "$1 FAILED on testbox"; exit 1; } ;;
esac
EOF
cat > "$ww/bin/ssh" <<'EOF'
#!/usr/bin/env bash
host="" prev=""
for word in "$@"; do
  if [ "$prev" = -o ]; then prev=""; continue; fi
  case "$word" in -o) prev=-o ;; -*) ;; *) host="$word"; break ;; esac
done
[ "$host" = testbox-win ] || [ "$host" = winbox-win ] || exec "$WW_SHIM" "$@"
case "${*: -1}" in
  *' --noprofile --norc -s"') cat > "$WW/staged.sh"; printf '%s\n' "ssh stage" >> "$WW/calls"; printf 'observed_sha: %s\n' "$WW_SHA" ;;
  *windows-driver.ps1*) printf '%s\n' "ssh run" >> "$WW/calls"; printf 'runner_exit=%s\nexit: %s\n' "${WW_EXIT:-0}" "${WW_EXIT:-0}"; exit "${WW_EXIT:-0}" ;;
  *) exit 255 ;;
esac
EOF
chmod +x "$ww/wake" "$ww/bin/ssh"
printf '%s\n' 'uname -a' 'bash --version' > "$ww/verify.sh"
jq -n '{wave:"w", worker:"/root/w1206", transport:"subagent", agent_host:"testbox", repository:"o/r",
  issue:"o/r#1206", purpose:"windows-witness fixture"}' > "$ww/base.json"
jq -n --arg wake "$ww/wake" '{testbox: {windows_host:"testbox-win", root:"C:/witness", wake:$wake},
  "winbox-wsl": {windows_host:"winbox-win", root:"C:/witness", wake:$wake}}' > "$ww/site.json"
ww_msg() { # <id> [jq object merged in] -> the worker's message, as a file
  jq -c -n --arg id "$1" --arg rev "$wsha" --arg script "$ww/verify.sh" --argjson more "${2:-"{}"}" \
    '{request_id:$id, linux_host:"testbox", windows_host:"testbox-win", requested_revision:$rev, script:$script,
      cap_seconds:60, checkout:"C:/ignored", evidence:"C:/ignored.log"} + $more' > "$ww/$1.json"
  printf 'Please run my witness:\n    WINDOWS_WITNESS_REQUEST\n%s\n    END_WINDOWS_WITNESS_REQUEST\n' "$(cat "$ww/$1.json")" > "$ww/$1.md"
  printf '%s' "$ww/$1.md"
}
ww_run() { # <id> [VAR=value...] -> the verb's stderr in $said, its status in $rc, the calls it made in $calls
  local id="$1"; shift; : > "$ww/calls"
  said=$(env PATH="$ww/bin:$PATH" WW="$ww" WW_SHIM="$TMP/bin/ssh" WW_SHA="$wsha" FLEET_BOXES="testbox winbox-wsl other" "$@" \
    "$FW" execution windows-witness "$ww/base.json" "$(ww_msg "$id")" --site "$ww/site.json" --transcript "$ww/$id.log" \
    --script "$ww/verify.sh" 2>&1); rc=$?
  calls=$(tr '\n' '|' < "$ww/calls")
}
record_of() { "$FW" execution list | jq -c --arg id "$1" '[.[] | select(.request_id == $id)][0] // {}'; }
ww_run ww-1
[ "$rc" -eq 0 ] && grep -qx 'WITNESS concluded: ww-1 pass' <<<"$said" && ok "a passing witness is reserved, run and concluded pass, exit 0" ||
  ko "a passing witness (rc=$rc): $said"
[ "$calls" = "endpoint-map --roles|boot-windows --as=ww-1 testbox|ssh stage|ssh run|boot-linux --as=ww-1 testbox|status testbox|" ] &&
  ok "...endpoint map, boot-windows, staging, the driver, boot-linux, status, in that order" || ko "calls: $calls"
got=$(record_of ww-1 | jq -r '[.state, .verdict, .request.kind, .request.transport, .request.execution_host, .observed_sha, .remote_checkout] | join(" ")')
[ "$got" = "concluded pass measurement coordinator testbox $wsha C:/witness/ww-1/checkout" ] &&
  ok "...the registry holds the coordinator's measurement, concluded with the staged checkout" || ko "record: $got"
grep -Fq 'base64 -d > "$dir"/windows-driver.ps1' "$ww/staged.sh" && grep -Fq "sha=$wsha" "$ww/staged.sh" && cmp -s "$ww/staged.sh" "$ww/ww-1.log.stage.sh" &&
  ok "...the staging script sent is the one kept beside the transcript" || ko "staging script: $(head -c 300 "$ww/staged.sh")"
grep -q '^exit: 0$' "$ww/ww-1.log" && grep -Fq '"boot-windows", "--as=ww-1", "testbox"' "$ww/ww-1.log" &&
  ok "...the transcript keeps every command and the driver's output" || ko "transcript: $(cat "$ww/ww-1.log")"
# ludics#1232: the run's and the conclusion's answers are in it as records, without the lease token.
wtoken=$(jq -r '.lease_token // empty' "$ISSUE_WAVE_STATE/executions/ww-1.json")
[ -n "$wtoken" ] && grep -Fq '"state": "concluded"' "$ww/ww-1.log" && ! grep -Fq "$wtoken" "$ww/ww-1.log" &&
  ok "...its registry records are lease-free: the token on file is not in it" || ko "transcript and the lease token (${#wtoken} chars on file)"
ww_run ww-2 WW_EXIT=3
[ "$rc" -eq 1 ] && [ "$(record_of ww-2 | jq -r '.verdict')" = fail ] && ok "a failing script concludes fail, exit 1" || ko "a failing script (rc=$rc): $said"
ww_run ww-3 WW_FAIL=boot-windows
[ "$rc" -eq 1 ] && [ "$(record_of ww-3 | jq -r '.verdict')" = not-launched ] &&
  [ "$calls" = "endpoint-map --roles|boot-windows --as=ww-3 testbox|boot-linux --as=ww-3 testbox|status testbox|" ] &&
  ok "Windows that never answers: no staging, Linux recovered, concluded not-launched" || ko "boot-windows failing (rc=$rc): $calls -- $said"
ww_run ww-4 WW_OS=windows
[ "$rc" -eq 3 ] && grep -q '^WITNESS NEEDS A PERSON: testbox is not confirmed back on Linux; ww-4 kept' <<<"$said" &&
  [ "$(record_of ww-4 | jq -r '.state')" = launching ] && ok "a box whose status does not read os=linux is NEEDS A PERSON, its record kept" ||
  ko "unconfirmed Linux (rc=$rc): $(record_of ww-4) -- $said"
ww_run ww-5
[ "$rc" -eq 2 ] && [ "$calls" = "endpoint-map --roles|" ] && [ "$(record_of ww-5)" = "{}" ] && grep -q '"execution", "list"' "$ww/ww-5.log" &&
  ok "...and while it is kept, the next witness on the box is refused: nothing reserved, nothing booted" || ko "a busy box (rc=$rc): $calls -- $said"
fixture_done ww-4
# ludics#1413: another alias of the same box resolves to the site's native Windows SSH target.
: > "$ww/calls"
said=$(env PATH="$ww/bin:$PATH" WW="$ww" WW_SHIM="$TMP/bin/ssh" WW_SHA="$wsha" FLEET_BOXES="testbox other" \
  "$FW" execution windows-witness "$ww/base.json" "$(ww_msg ww-alias '{"windows_host":"testbox-lan"}')" \
  --site "$ww/site.json" --transcript "$ww/ww-alias.log" --script "$ww/verify.sh" 2>&1); rc=$?
calls=$(tr '\n' '|' < "$ww/calls")
[ "$rc" -eq 0 ] && grep -qx 'WITNESS concluded: ww-alias pass' <<<"$said" &&
  [ "$calls" = "endpoint-map --roles|boot-windows --as=ww-alias testbox|ssh stage|ssh run|boot-linux --as=ww-alias testbox|status testbox|" ] &&
  ok "an aliased windows_host on the box's row resolves to the site's native Windows SSH alias" ||
  ko "aliased windows_host (rc=$rc): $calls -- $said"
expect "an unknown Windows alias is refused before anything is asked, naming accepted aliases" 2 \
  "windows_host testbox-wsl is not an alias of testbox's box (accepted: testbox, testbox-win, testbox-lan)" -- \
  env PATH="$ww/bin:$PATH" WW="$ww" FLEET_BOXES="testbox other" "$FW" execution windows-witness "$ww/base.json" \
    "$(ww_msg ww-6 '{"windows_host":"testbox-wsl"}')" --site "$ww/site.json" --transcript "$ww/ww-6.log" --script "$ww/verify.sh"
[ "$(record_of ww-6)" = "{}" ] && [ ! -e "$ww/ww-6.log" ] && ok "...no record and no transcript" || ko "ww-6 left: $(record_of ww-6)"
expect "an existing transcript is refused, so an earlier attempt's evidence stays its own" 2 "ww-1.log exists; name a fresh transcript" -- \
  env WW="$ww" FLEET_BOXES="testbox other" "$FW" execution windows-witness "$ww/base.json" "$ww/ww-1.md" --site "$ww/site.json" \
    --transcript "$ww/ww-1.log" --script "$ww/verify.sh"
# ludics#1465: a box that boots Windows alone (no linux endpoint on its row, as elite): its roster
# entry, the WSL guest, holds the measurement, a wake that waits for Windows stands for the boots,
# and nothing boots back.
for ww_case in pass:0 fail:2; do
  wid=ww-win-${ww_case%%:*} wexit=${ww_case#*:}
  : > "$ww/calls"
  said=$(env PATH="$ww/bin:$PATH" WW="$ww" WW_SHIM="$TMP/bin/ssh" WW_SHA="$wsha" WW_EXIT="$wexit" FLEET_BOXES="testbox winbox-wsl other" \
    "$FW" execution windows-witness "$ww/base.json" "$(ww_msg "$wid" '{"linux_host":"winbox-wsl","windows_host":"winbox-win"}')" \
    --site "$ww/site.json" --transcript "$ww/$wid.log" --script "$ww/verify.sh" 2>&1); rc=$?
  calls=$(tr '\n' '|' < "$ww/calls")
  got=$(record_of "$wid" | jq -r '[.state, .verdict, .request.kind, .request.execution_host] | join(" ")')
  want=$([ "$wexit" = 0 ] && echo pass || echo fail)
  [ "$rc" -eq "$([ "$wexit" = 0 ] && echo 0 || echo 1)" ] && [ "$calls" = "endpoint-map --roles|--wait winbox-wsl|ssh stage|ssh run|" ] &&
    [ "$got" = "concluded $want measurement winbox-wsl" ] && grep -Fq 'no boot either way: the box boots Windows alone' "$ww/$wid.log.conclude.json" &&
    ok "a Windows-only box: measured on its WSL guest, woken, staged, run and concluded $want with no boot (exit $rc)" ||
    ko "a Windows-only box $wid (rc=$rc): $calls -- $got -- $said"
done
# ludics#1476: under a halt the witness is the triage owner's only, through its prepared base
# (assign.py's THE TRIAGE BASE), pinned to the halt the owner was appointed under.
"$FW" halt "cc red at abc, owner w1206" >/dev/null || ko "could not halt (setup)"
whid=$(halt_id)
cp "$ww/base.json" "$ww/plain.json"
ww_run ww-h1
[ "$rc" -eq 2 ] && grep -q 'NOT RESERVED: refused; nothing booted' "$ww/ww-h1.log" && grep -q 'launches halted' "$ww/ww-h1.log" &&
  [ "$calls" = "endpoint-map --roles|" ] && [ "$(record_of ww-h1)" = "{}" ] &&
  ok "under a halt an ordinary base's witness is refused, nothing booted" || ko "an ordinary witness under a halt (rc=$rc): $calls -- $said"
# The owner's triage is live first: its standing record on its own box, other, as prep reserves it,
# and the witness joins it on the second declared box with the base prep writes (wave prep's shape).
jq -n --arg h "$whid" --arg rev "$wsha" '{request_id:"ww-owner-other", wave:"w", worker:"/root/w1206", transport:"subagent",
  purpose:"the owner standing", agent_host:"testbox", execution_host:"other", repository:"o/r", issue:"o/r#1206",
  requested_revision:$rev, kind:"correctness", standing:true, checkout:"/w/owner", triage_reason:"owner of red abc",
  triage_boxes:["other","testbox"], triage_halt:$h}' > "$ww/owner.json"
setup_step "could not reserve the owner's standing record (setup)" env FLEET_BOXES="testbox winbox-wsl other" "$FW" execution run "$ww/owner.json"
[ "$(record_of ww-owner-other | jq -r .halt_identity)" = "$whid" ] && ok "the owner's standing record founds the halt's triage" ||
  ko "owner record: $(record_of ww-owner-other)"
jq --arg h "$whid" '. + {triage_reason:"owner of red abc", triage_boxes:["other","testbox"], triage_halt:$h}' "$ww/plain.json" > "$ww/base.json"
ww_run ww-h2
got=$(record_of ww-h2 | jq -r '[.state, .verdict, .halt_identity, .request.worker] | join(" ")')
[ "$rc" -eq 0 ] && [ "$got" = "concluded pass $whid /root/w1206" ] && [ "$(record_of ww-owner-other | jq -r .state)" != concluded ] &&
  ok "...the owner's witness joins that triage on its second box, run and concluded under the same halt" || ko "a triage witness (rc=$rc): $got -- $said"
jq '.worker = "/root/w-other"' "$ww/base.json" > "$ww/rival.json" && cp "$ww/base.json" "$ww/owner-base.json" && mv "$ww/rival.json" "$ww/base.json"
ww_run ww-h4
[ "$rc" -eq 2 ] && [ "$calls" = "endpoint-map --roles|" ] && [ "$(record_of ww-h4)" = "{}" ] &&
  grep -q "the halt's triage has one owner, so worker /root/w-other is refused" "$ww/ww-h4.log" &&
  ok "...another worker's witness on that box is refused, nothing booted" || ko "a rival's witness (rc=$rc): $calls -- $said"
mv "$ww/owner-base.json" "$ww/base.json"
jq '.triage_halt = "h0"' "$ww/base.json" > "$ww/stale.json" && mv "$ww/stale.json" "$ww/base.json"
ww_run ww-h3
[ "$rc" -eq 2 ] && [ "$calls" = "endpoint-map --roles|" ] && [ "$(record_of ww-h3)" = "{}" ] &&
  grep -q 'the triage was appointed under halt h0' "$ww/ww-h3.log" &&
  ok "...and one appointed under another halt is refused, nothing booted" || ko "a stale triage witness (rc=$rc): $calls -- $said"
mv "$ww/plain.json" "$ww/base.json"
fixture_done ww-owner-other
"$FW" resume-launches >/dev/null || ko "could not resume launches (setup)"
}

section "execution conclude --standing-handback" && {
need_lease
# ludics-lite#605 item 3: a standing reservation is concluded at its worker's hand-back. Its last
# batch ran over uncommitted edits, or at a local commit later rebased away, or in a worktree since
# removed: `--from-run` rightly refuses each as evidence for one commit, so the coordinator wrote
# JSON by hand. The standing form records each in the evidence, reads observed_sha off the
# checkout, takes the verdict from the record or the hand-back (never a default), and refuses a
# request that is not standing.
FWH=(env FLEET_BOXES="testbox other" "$FW")
hwt="$TMP/handback wt"; git clone -q "$TMP/proj.git" "$hwt" && mkdir -p "$hwt/tools"
cat > "$hwt/tools/test-run.sh" <<'RUNNER'
#!/usr/bin/env bash
[ "$1" = status ] || exit 2
exit "${SHIM_RUN_STATUS:-0}"
RUNNER
chmod +x "$hwt/tools/test-run.sh"
hbase=$(git -C "$hwt" rev-parse HEAD)
git -C "$hwt" commit -q --allow-empty -m "the pushed head"
hhead=$(git -C "$hwt" rev-parse HEAD)
hruns="$TMP/handback runs"
hrun() { # <name> <exit or -> <launch head or -> <dirty lines or -> [worktree] -> a test-run.sh record
  local d="$hruns/$1"; mkdir -p "$d"; printf 'build @scans\n' > "$d/cmd"; printf '%s\n' "${5:-$hwt}" > "$d/wt"
  printf 'exit: %s\n' "$2" > "$d/log"; [ "$2" = - ] || printf '%s\n' "$2" > "$d/exit"
  [ "$3" = - ] || { printf '%s\n' "$3" > "$d/head"; printf '%s' "${4#-}" > "$d/dirty"; }
}
hreq() { # <id> [standing: true|false] [host] -> a reservation payload file, requested at the base (#634)
  jq -n --arg id "$1" --arg host "${3:-testbox}" --arg rev "$hbase" --argjson standing "${2:-true}" --arg co "$hwt" '{request_id:$id, wave:"w", worker:$id, transport:"subagent",
    issue:"o/r#605", purpose:"standing fixture", agent_host:"testbox", execution_host:$host, repository:"o/r",
    requested_revision:$rev, kind:"correctness"} + (if $standing then {standing:true, checkout:$co} else {} end)' > "$TMP/$1.json"
  setup_step "could not reserve $1 (setup)" "${FWH[@]}" execution run "$TMP/$1.json"
}
hb() { local id="$1"; shift; "${FWH[@]}" execution conclude --standing-handback --request "$id" --observed-from "$hwt" "$@"; }
hstate() { "$FW" execution list | jq -r --arg id "$1" '[.[] | select(.request_id == $id) | .state] | join(",")'; }
hrun dirty 0 "$hbase" $' M lib/a.ml\n?? test/new_test.ml\n'; hrun rewritten 0 "$(printf 'd%.0s' $(seq 40))" ""
hrun gone 1 - - "$TMP/handback removed wt"; hrun unfinished - - -; hrun truncated 0 "${hbase%??????}" ""
hreq hb-usage
expect "the standing form needs the request" 2 "--request <id> required" -- "${FWH[@]}" execution conclude --standing-handback --observed-from "$hwt" --evidence x --verdict pass
expect "...the checkout observed_sha is read off" 2 "--observed-from <checkout> required" -- "${FWH[@]}" execution conclude --standing-handback --request hb-usage --evidence x --verdict pass
expect "...an absolute one" 2 "must be absolute" -- hb hb-usage --observed-from "handback wt" --evidence x --verdict pass
expect "...the hand-back's evidence" 2 "--evidence <text> required" -- hb hb-usage --verdict pass
expect "...and a verdict when no run is named: there is no default" 2 "--verdict pass|fail|timeout|cancelled required without --from-run" -- hb hb-usage --evidence "all green"
expect "...a verdict of the registry's vocabulary that names a run" 2 "--verdict must be one of pass|fail|timeout|cancelled, not 'not-launched'" -- hb hb-usage --evidence x --verdict not-launched
expect "...an absolute run directory" 2 "--from-run <run-dir> must be absolute" -- hb hb-usage --evidence x --from-run runs/x
expect "...and no stray flag" 2 "conclude --standing-handback --request <id>" -- hb hb-usage --evidence x --verdict pass --sha "$hhead"
hreq hb-plain false
expect "a request that is not standing is refused, naming the plain forms" 1 "hb-plain is not a standing reservation .*use conclude --from-run <run-dir>" -- hb hb-plain --evidence x --verdict pass
[ "$(hstate hb-plain)" = launching ] && ok "...and left dispatched" || ko "the refusal changed hb-plain: $(hstate hb-plain)"
fixture_done hb-plain
expect "an unknown request is refused" 1 "unknown request_id hb-none" -- hb hb-none --evidence x --verdict pass
expect "an unfinished run is still refused: no verdict to read" 1 "FROM-RUN REFUSED: .*has no exit" -- hb hb-usage --evidence x --from-run "$hruns/unfinished"
expect "...as is a run its runner says is still going" 1 "not a finished run" -- env SHIM_RUN_STATUS=3 "${FWH[@]}" execution conclude --standing-handback --request hb-usage --observed-from "$hwt" --evidence x --from-run "$hruns/dirty"
expect "...as is a launch head that is no exact object ID (a truncated one would read as rewritten)" 1 "FROM-RUN REFUSED: '$hruns/truncated/head' holds '${hbase%??????}', not one commit ID" -- \
  hb hb-usage --evidence x --from-run "$hruns/truncated"
expect "a --verdict the run record contradicts is refused" 1 "--verdict fail, but '$hruns/dirty' reads pass .*give one of them" -- hb hb-usage --evidence x --from-run "$hruns/dirty" --verdict fail
expect "an observed HEAD GitHub does not have in the repository is refused" 1 "observed_sha $hhead is no commit of o/r" -- \
  env SHIM_GH_NO_COMMIT="$hhead" "${FWH[@]}" execution conclude --standing-handback --request hb-usage --observed-from "$hwt" --evidence x --verdict pass
# THE CHECKOUT (ludics-lite#731): on 2026-10-18 a standing record was concluded off another worker's
# worktree. A sibling worktree of the same repository at the same commit is still another checkout.
hsib="$TMP/handback sibling wt"; git -C "$hwt" worktree add -q --detach "$hsib" HEAD
expect "a sibling worktree at the same commit is not the reservation's checkout, refused before it is read" 1 \
  "^EXECUTION REFUSED: --observed-from '$hsib' is not hb-usage's recorded checkout '$hwt' on testbox .*nothing concluded$" -- \
  hb hb-usage --observed-from "$hsib" --evidence x --verdict pass
expect "...and so is the checkout's parent" 1 "is not hb-usage's recorded checkout" -- hb hb-usage --observed-from "$TMP" --evidence x --verdict pass
[ "$(hstate hb-usage)" = launching ] && ok "every refusal left the standing record dispatched" || ko "a refusal changed hb-usage: $(hstate hb-usage)"
fixture_done hb-usage
hreq hb-slash
expect "the recorded checkout spelled with a trailing slash concludes, recorded in the record's spelling" 0 "\"remote_checkout\": \"$hwt\"" -- \
  hb hb-slash --observed-from "$hwt/" --evidence x --verdict pass
expect "...so a retry spelled without it is the registry's harmless retry" 0 '"state": "concluded"' -- \
  hb hb-slash --observed-from "$hwt" --evidence x --verdict pass
# A record reserved before #731 names no checkout: it concludes, its evidence saying it was unchecked.
hreq hb-legacy
jq 'del(.checkout)' "$ISSUE_WAVE_STATE/executions/hb-legacy.json" > "$TMP/hb-legacy.rec" &&
  mv "$TMP/hb-legacy.rec" "$ISSUE_WAVE_STATE/executions/hb-legacy.json" || ko "could not strip hb-legacy's checkout (setup)"
expect "a record naming no checkout concludes off any checkout, saying it was unchecked" 0 \
  "observed_sha read as HEAD of $hsib on testbox, --observed-from unchecked: hb-legacy records no checkout" -- \
  hb hb-legacy --observed-from "$hsib" --evidence x --verdict pass
git -C "$hwt" worktree remove --force "$hsib" || ko "could not remove $hsib (cleanup)"
# The three cases --from-run refuses, each concluded with what made it no evidence for one commit.
hreq hb-dirty
expect "a last batch over uncommitted edits at an earlier commit concludes with its verdict, requested at the base, observed at the head" 0 '"verdict": "pass"' -- \
  hb hb-dirty --evidence "all batches green" --from-run "$hruns/dirty"
for want in "\"observed_sha\": \"$hhead\"" "\"remote_checkout\": \"$hwt\"" "\"handle\": \"test-run:dirty\"" "\"log\": \"$hruns/dirty/log\"" \
    "all batches green; standing hand-back, observed_sha read as HEAD of $hwt on testbox" \
    "exit 0 (pass), launched at $hbase, an ancestor of observed_sha over 2 uncommitted path(s) its dirty lists"; do
  grep -Fq -- "$want" <<<"$out" && ok "...recorded $want" || ko "missing $want in $out"
done
hreq hb-rewritten
expect "a last batch at a commit since rewritten concludes, saying so" 0 "launched at $(printf 'd%.0s' $(seq 40)), which is not in observed_sha's history (rewritten by a rebase, or never pushed) on a clean tree" -- \
  hb hb-rewritten --evidence "green" --from-run "$hruns/rewritten"
hreq hb-gone
expect "a last batch whose worktree is gone concludes with its red verdict, saying so" 0 "its recorded worktree $TMP/handback removed wt is gone" -- \
  hb hb-gone --evidence "one batch red" --from-run "$hruns/gone"
grep -Fq '"verdict": "fail"' <<<"$out" && ok "...as fail" || ko "exit 1 did not read as fail: $out"
# A --from-run hand-back whose answer was lost, retried once the worker's run worktree is removed:
# re-read, the record would say "gone", so the recorded conclusion is the retry's payload.
rwt="$TMP/handback run wt"; git clone -q "$TMP/proj.git" "$rwt"
hrun later 0 - - "$rwt"; hreq hb-retry
hb hb-retry --evidence "green" --from-run "$hruns/later" > "$TMP/hb-retry.out" 2>&1 || ko "could not conclude hb-retry (setup): $(cat "$TMP/hb-retry.out")"
rm -rf "${rwt:?}"
expect "a --from-run retry after its worktree is removed is the registry's harmless retry" 0 '"state": "concluded"' -- \
  env SHIM_GH=down "${FWH[@]}" execution conclude --standing-handback --request hb-retry --observed-from "$hwt" --evidence "green" --from-run "$hruns/later"
grep -Fq "is gone" <<<"$out" && ko "the retry recomposed its evidence: $out" || ok "...with the evidence the conclusion recorded"
# ludics#703: a standing head-of:main request is resolved at launch, and that resolution binds
# nothing: the hand-back concludes it at the worker's head, past the commit main was then.
printf 'main %s\n' "$hbase" > "$TMP/hb-heads"
jq -n --arg co "$hwt" '{request_id:"hb-head-of", wave:"w", worker:"hb-head-of", transport:"subagent", issue:"o/r#703",
  purpose:"standing fixture", agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"head-of:main",
  kind:"correctness", standing:true, checkout:$co}' > "$TMP/hb-head-of.json"
setup_step "could not run hb-head-of (setup)" env SHIM_GH_HEADS="$TMP/hb-heads" "${FWH[@]}" execution run "$TMP/hb-head-of.json"
expect "a standing head-of:main record concludes at the worker's head, past main's commit at launch" 0 "\"observed_sha\": \"$hhead\"" -- \
  hb hb-head-of --evidence "all green" --verdict pass
grep -Fq "\"resolved_revision\": \"$hbase\"" <<<"$out" && ok "...keeping the base its launch resolved" || ko "hb-head-of lost its resolution: $out"
hreq hb-verdict
expect "with no run named, the hand-back's own verdict concludes it" 0 "verdict fail as the worker's hand-back reports it, no run record named" -- \
  hb hb-verdict --evidence "the scans batch stayed red" --verdict fail
grep -Fq '"handle": "standing-handback:hb-verdict"' <<<"$out" && grep -Fq '"verdict": "fail"' <<<"$out" && ok "...as fail, its handle naming the hand-back" || ko "no-run conclusion: $out"
grep -Fq "; no execution slot batch of this worker logged on testbox (" <<<"$out" && ok "...and that the box's batch log has none of its batches" || ko "no word of the batch log: $out"
# THE BATCH EVIDENCE (ludics#181): the conclusion lists the worker's own slot batches, each with its
# exit status, and a batch that ends after it changes no retry.
hbatch() { # <dir> <command...>: one slot batch run from <dir>
  local d="$1"; shift
  sh -c 'cd "$1" && shift && exec "$@"' x "$d" "${FWH[@]}" execution slot --wait 0 -- "$@"
}
hreq hb-batches
expect "a batch in the worker's checkout runs under a slot" 0 "held for: true worker-green" -- hbatch "$hwt" true worker-green
expect "...a red one keeps its status" 7 "" -- hbatch "$hwt" sh -c 'exit 7' worker-red
expect "...and so does another worker's" 0 "" -- hbatch "$TMP" true someone-else
expect "a standing conclusion lists the worker's batches, each with its exit status" 0 \
  "last words; standing hand-back.*; execution slot batches on testbox (testbox:.*/batches.jsonl): 2 ended, 1 of them not exit 0: [^ ]* exit 0, [0-9]*s, waited [0-9]*s: true worker-green; [^ ]* exit 7, " -- \
  hb hb-batches --evidence "last words" --verdict fail
grep -Fq "someone-else" <<<"$out" && ko "another worker's batch is listed: $out" || ok "...and no other worker's"
setup_step "could not run worker-later (setup)" hbatch "$hwt" true worker-later
expect "...and its retry, a batch later, is the registry's harmless retry" 0 '"state": "concluded"' -- \
  hb hb-batches --evidence "last words" --verdict fail
grep -Fq "worker-later" <<<"$out" && ko "the retry recomposed its evidence: $out" || ok "...with the batches the conclusion recorded"
# Another box's slots are where that box's own environment says, not where the caller's does: each
# root here has a log of its own.
FWHO=(env FLEET_BOXES="testbox other" SHIM_SSH_LOCAL=other SHIM_SSH_ENV="$TMP/hb-other-env.sh" "$FW")
printf 'export FLEET_SLOT_STATE=%q\n' "$TMP/other slots" > "$TMP/hb-other-env.sh"
hother() { # <id> -> a plain conclusion of a standing record on other, reserved and dispatched here
  hreq "$1" true other
  jq -n --arg id "$1" --arg sha "$hhead" --arg co "$hwt" '{request_id:$id, verdict:"fail", log:"/dev/null", evidence:"last words",
    observed_sha:$sha, remote_checkout:$co, handle:"fixture"}' > "$TMP/$1.done.json"
}
hother hb-far; hother hb-left
obatch() { # <word> [VAR=value]: a batch of the worker's, run on other
  sh -c 'cd "$1" && shift && exec "$@"' x "$hwt" env FLEET_BOXES="testbox other" FLEET_LOCAL_BOX=other SHIM_SSH_LOCAL=testbox ${2:+"$2"} "$FW" execution slot --wait 0 -- true "$1"
}
setup_step "could not run a batch on other (setup)" obatch on-other FLEET_SLOT_STATE="$TMP/other slots"
setup_step "could not log a decoy batch for other in the caller's own slots (setup)" obatch callers-root
expect "a conclusion reads another box's batch log in that box's own slot directory" 0 \
  "last words; execution slot batches on other (other:$TMP/other slots/other/batches.jsonl): 1 ended, 0 of them not exit 0: [^ ]* exit 0, [0-9]*s, waited [0-9]*s: true on-other\"" -- \
  "${FWHO[@]}" execution conclude "$TMP/hb-far.done.json"
expect "a standing record whose box has left the roster still concludes, its batch log unread" 0 \
  "last words; execution slot batch log unread on other: " -- \
  env FLEET_BOXES="testbox" "$FW" execution conclude "$TMP/hb-left.done.json"
[ "$(hstate hb-left)" = concluded ] && ok "...concluded" || ko "hb-left is $(hstate hb-left)"
# The answer lost, the retry comes after the worker moved its checkout on: the recorded SHA stands.
git -C "$hwt" commit -q --allow-empty -m "moved on"
expect "...and a retry once the checkout has moved on is the registry's harmless retry" 0 "\"observed_sha\": \"$hhead\"" -- \
  env SHIM_GH=down "${FWH[@]}" execution conclude --standing-handback --request hb-verdict --observed-from "$hwt" --evidence "the scans batch stayed red" --verdict fail
# board close (#982): the five-step recipe as one verb and one line. Read before any write, the merge
# SHA from GitHub, every standing record of the row concluded, and a re-run resuming a partial close.
MERGE=$(printf 'a%.0s' $(seq 40))
FWC=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4" "$FW")
cwt="$TMP/close wt"; git clone -q "$TMP/proj.git" "$cwt"
cwt2="$TMP/close wt two"; git clone -q "$TMP/proj.git" "$cwt2"
creq() { # <id> <checkout> [standing: true|false]: a reservation of worker w-close in wave cw
  jq -n --arg id "$1" --arg co "$2" --arg rev "$hbase" --argjson standing "${3:-true}" '{request_id:$id, wave:"cw", worker:"w-close", transport:"subagent",
    issue:"o/r#982", purpose:"close fixture", agent_host:"testbox", execution_host:"testbox", repository:"o/r",
    requested_revision:$rev, kind:"correctness"} + (if $standing then {standing:true, checkout:$co} else {} end)' > "$TMP/$1.json"
  setup_step "could not reserve $1 (setup)" "${FWC[@]}" execution run "$TMP/$1.json"
}
cpr() { # <state> <merge oid or -> <head branch>: what gh pr view answers
  jq -n --arg s "$1" --arg m "$2" --arg b "$3" '{number:7, state:$s, headRefName:$b, mergeCommit:(if $m == "-" then null else {oid:$m} end)}' > "$TMP/pr-view.json"
}
export SHIM_GH_PR_VIEW="$TMP/pr-view.json"
cfield() { "$FW" board show cw --json | jq -r --arg t "$1" --arg k "$2" '.tasks[] | select(.task == $t) | .fields[$k] // ""'; }
clog() { "$FW" board show cw --json | jq -r '.log | length'; }
"$FW" board set --create --new-row cw t1 repository=o/r pr=7 branch=claude/close standing="c-1 c-2" worker=w-close agent=agent-1 >/dev/null
creq c-1 "$cwt"; creq c-2 "$cwt2"
expect "board close needs a wave and a task" 2 "board close: expected <wave> <task>" -- "$FW" board close cw
expect "...takes a PR number" 2 "--pr takes a PR number" -- "$FW" board close cw t1 --pr x
expect "...and no stray word" 2 "board close: expected board close" -- "$FW" board close cw t1 --sha "$MERGE"
expect "a task the board does not hold is refused" 1 '^BOARD REFUSED: no task "t9" on the board of cw$' -- "$FW" board close cw t9
cpr OPEN - claude/close
expect "a PR not merged is refused" 1 'o/r#7 is OPEN, not merged; nothing closed' -- "$FW" board close cw t1
cpr MERGED - claude/close
expect "...as is one GitHub names no merge commit for" 1 'names no merge commit' -- "$FW" board close cw t1
cpr MERGED "$MERGE" claude/other
expect "...and one on another branch: a wrong number typed" 1 "o/r#7's head is claude/other, the row's branch claude/close; nothing closed" -- "$FW" board close cw t1
grep -Fq 'if this is the verified split-task PR, run: fleet-worker.sh board set cw t1 branch=claude/other; then retry board close' <<<"$out" && ok "...gives the exact split-task repair, without changing the row" || ko "no exact split-task repair: $out"

cpr MERGED "$MERGE" claude/close
expect "GitHub not answering is exit 4" 4 "could not be read" -- env SHIM_GH=down "$FW" board close cw t1
"$FW" board set --new-row cw t2 repository=o/r pr=7 >/dev/null
expect "a row with no standing key is refused, never guessed" 1 "standing: the row has no standing; nothing closed" -- "$FW" board close cw t2
"$FW" board set cw t2 standing=c-unknown >/dev/null
expect "...and one naming a record the registry does not hold" 1 "c-unknown, which the registry does not hold" -- "$FW" board close cw t2
creq c-plain "$cwt" false
"$FW" board set cw t2 standing=c-plain >/dev/null
expect "...or a record that is no standing reservation" 1 "c-plain, which is no standing reservation" -- "$FW" board close cw t2
"$FW" board set cw t2 standing=c-1 worker=w-other >/dev/null
expect "...or another worker's record, which a wrong id must not conclude" 1 "c-1, whose worker is w-close, not w-other" -- "$FW" board close cw t2
"$FW" board set --new-row cw t3 repository=o/r pr=7 "standing=c-1" worker=w-close >/dev/null
expect "a standing record of the worker the row does not name is refused" 1 "standing record(s) of worker w-close the row does not name: c-2" -- "$FW" board close cw t3
[ "$(hstate c-1)" != concluded ] && ok "...nothing concluded by any refusal" || ko "a refusal concluded c-1"
[ "$(clog)" = 0 ] && [ -z "$(cfield t1 state)" ] && ok "...nothing written to the board" || ko "a refusal wrote the board: $(clog) $(cfield t1 state)"
# A partial close: the first record concludes, the second's checkout is gone, and the row stays open.
mv "$cwt2" "$cwt2.away"
expect "a step that fails stops the close, saying what landed" 1 "conclude c-2 exit 1 (.*); 1 concluded here, the row is not confirmed set; a re-run resumes" -- "$FW" board close cw t1 --pr 7 --agent agent-2 --evidence "the hand-back's words"
mv "$cwt2.away" "$cwt2"
[ "$(hstate c-1)" = concluded ] && [ "$(hstate c-2)" != concluded ] && ok "...the first concluded, the second not" || ko "states: $(hstate c-1) $(hstate c-2)"
[ -z "$(cfield t1 state)" ] && [ "$(clog)" = 0 ] && ok "...and the board untouched" || ko "a stopped close wrote the board: $(cfield t1 state) $(clog)"
expect "the re-run finishes it, in one line, the merge SHA GitHub's" 0 "^BOARD CLOSE cw: \"t1\" merged o/r#7 at ${MERGE:0:12}; 1 standing concluded, 1 already; row set; NOTE still open: c-plain$" -- \
  "$FW" board close cw t1 --pr 7 --agent agent-2 --evidence "the hand-back's words"
[ "$(wc -l <<<"$out" | tr -d ' ')" = 1 ] && ok "...one line, not the record" || ko "more than one line: $out"
[ "$(hstate c-2)" = concluded ] && ok "...every standing record concluded" || ko "c-2: $(hstate c-2)"
"$FW" execution list | jq -e --arg m "$MERGE" '[.[] | select(.request_id == "c-1" or .request_id == "c-2") | .verdict == "pass" and (.history[-1].data.evidence | contains("o/r#7 merged at " + $m + ", read from GitHub; hand-back of agent-2; the hand-back'"'"'s words"))] == [true, true]' >/dev/null \
  && ok "...each a pass, its evidence naming the merge and the hand-back" || ko "evidence: $("$FW" execution list | jq -c '[.[] | select(.request_id == "c-1" or .request_id == "c-2") | keys]')"
[ "$(cfield t1 state)" = "merged #7 at ${MERGE:0:12}" ] && [ "$(cfield t1 merge)" = "$MERGE" ] && [ "$(cfield t1 agent)" = agent-2 ] && ok "...the row set" || ko "row: $(cfield t1 state)"
[ "$(clog)" = 1 ] && ok "...one log line" || ko "log lines: $(clog)"
expect "a close run again writes nothing and says so" 0 '^BOARD CLOSE cw: "t1" merged o/r#7 at aaaaaaaaaaaa; already closed; NOTE still open: c-plain$' -- "$FW" board close cw t1 --pr 7 --agent agent-2
[ "$(clog)" = 1 ] && ok "...no second log line" || ko "log lines: $(clog)"
# A log written and a row not (the set refused, or its answer lost): the re-run sets the row alone.
"$FW" board set cw t1 state=reviewing >/dev/null
expect "a close that lost its last write is finished by a re-run" 0 '; 0 standing concluded, 2 already; row set; NOTE' -- "$FW" board close cw t1
[ "$(clog)" = 1 ] && [ "$(cfield t1 state)" = "merged #7 at ${MERGE:0:12}" ] && ok "...with no second log line" || ko "log $(clog) state $(cfield t1 state)"
"$FW" board set --new-row cw t4 repository=o/r pr=7 standing=none 'placements=[]' >/dev/null
expect "standing=none closes a task with no reservation" 0 '"t4" merged o/r#7 at aaaaaaaaaaaa; 0 standing concluded, 0 already; row set$' -- "$FW" board close cw t4
"$FW" board set --new-row cw t5 repository=o/r pr=7 standing=none transport=subagent "$(placed other /wt/a other /wt/b)" >/dev/null
expect "...and a far-side worktree that cannot be removed becomes a NOTE, never a failed close" 0 '; row set; NOTE farside-close cw --task t5 (2 kept):' -- "$FW" board close cw t5
# #1310: merged board close removes farside worktrees under farside-close's own checks (reading
# .github/fleet-regenerable from origin/<main>), keeps any with an open reservation or unlisted
# ignored file with a NOTE, closes an IDLE Claude CLI worker before removing its worktree, applies
# the CLI exit gate to rows without a transport key, and --no-pr / unmerged closes remove nothing.
FWCF=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4" FLEET_SKILLS_REPO="$HERE/../.." "$FW")
mkdir -p "$TMP/cw-fc"
git init -q -b master "$TMP/cw-fc/src" && mkdir -p "$TMP/cw-fc/src/.github"
printf '_build/\n*.log\n' > "$TMP/cw-fc/src/.gitignore"
printf '# project regenerable\n_build\n' > "$TMP/cw-fc/src/.github/fleet-regenerable"
git -C "$TMP/cw-fc/src" add -A && git -C "$TMP/cw-fc/src" commit -q -m init
git init -q --bare -b master "$TMP/cw-fc/remote.git"
git -C "$TMP/cw-fc/src" remote add origin "$TMP/cw-fc/remote.git" && git -C "$TMP/cw-fc/src" push -q -u origin master
git clone -q "$TMP/cw-fc/remote.git" "$TMP/cw-fc/co"
cw_base=$(git -C "$TMP/cw-fc/co" rev-parse HEAD)
cw_wt_clean="$TMP/cw-fc/wt-clean"; cw_wt_res="$TMP/cw-fc/wt-res"; cw_wt_ign="$TMP/cw-fc/wt-ign"
cw_wt_nopr="$TMP/cw-fc/wt-nopr"; cw_wt_open="$TMP/cw-fc/wt-open"
for d in "$cw_wt_clean" "$cw_wt_res" "$cw_wt_ign" "$cw_wt_nopr" "$cw_wt_open"; do
  git -C "$TMP/cw-fc/co" worktree add -q --detach "$d" master
  mkdir -p "$d/_build" && printf 'built\n' > "$d/_build/o"
done
# 1) Merged task: .github/fleet-regenerable allows _build, so the worktree goes at board close.
"$FW" board set --new-row cw t7 repository=o/r pr=7 standing=none transport=subagent "$(placed testbox "$cw_wt_clean")" >/dev/null
expect "merged board close removes a clean worktree (reading .github/fleet-regenerable)" 0 '; row set; worktrees: 1 removed$' -- \
  "${FWCF[@]}" board close cw t7
[ ! -e "$cw_wt_clean" ] && ok "...and the worktree is gone from disk" || ko "worktree stayed: $cw_wt_clean"
git -C "$TMP/cw-fc/co" worktree list | grep -Fq "$cw_wt_clean" && ko "git still lists $cw_wt_clean" || ok "...and from git worktree list"
# 2) Outstanding reservation keeps it with a NOTE, exit 0.
jq -n --arg co "$cw_wt_res" --arg rev "$cw_base" '{request_id:"c-hold", wave:"cw", worker:"w-hold", transport:"cli",
  issue:"o/r#1310", purpose:"hold fixture", agent_host:"testbox", execution_host:"testbox", repository:"o/r",
  requested_revision:$rev, kind:"correctness", checkout:$co}' > "$TMP/c-hold.json"
setup_step "could not reserve c-hold (setup)" "${FWCF[@]}" execution run "$TMP/c-hold.json"
"$FW" board set --new-row cw t8 repository=o/r pr=7 standing=none transport=subagent worker=w-hold "$(placed testbox "$cw_wt_res")" >/dev/null
expect "merged board close keeps a worktree with an outstanding reservation, with a NOTE" 0 '; row set; NOTE still open: c-hold; NOTE farside-close cw --task t8 (1 kept): FARSIDE KEPT .*outstanding reservation: c-hold$' -- \
  "${FWCF[@]}" board close cw t8
[ -d "$cw_wt_res/_build" ] && ok "...and leaves the reserved worktree intact" || ko "reserved worktree went"
jq -n --arg sha "$cw_base" --arg wt "$cw_wt_res" '{request_id:"c-hold", verdict:"pass", log:"/dev/null",
  evidence:"fixture", observed_sha:$sha, remote_checkout:$wt, handle:"fixture"}' > "$TMP/c-hold-done.json"
"${FWCF[@]}" execution conclude "$TMP/c-hold-done.json" >/dev/null || ko "could not conclude c-hold (cleanup)"
# 3) Unlisted ignored file keeps it, refused as farside-close refuses today, with a NOTE, exit 0.
printf 'precious\n' > "$cw_wt_ign/extra.log"
"$FW" board set --new-row cw t9r repository=o/r pr=7 standing=none transport=subagent "$(placed testbox "$cw_wt_ign")" >/dev/null
expect "merged board close keeps a worktree with an unlisted ignored file, with a NOTE" 0 '; row set; NOTE farside-close cw --task t9r (1 kept): FARSIDE KEPT .*ignored data that --regenerable does not name: extra\.log$' -- \
  "${FWCF[@]}" board close cw t9r
[ -f "$cw_wt_ign/extra.log" ] && [ -d "$cw_wt_ign/_build" ] && ok "...and leaves the worktree and its ignored files intact" || ko "unlisted-ignored worktree changed"
# 4) --no-pr and unmerged closes remove nothing.
"$FW" board set --new-row cw t10 repository=o/r standing=none transport=subagent "$(placed testbox "$cw_wt_nopr")" >/dev/null
expect "--no-pr board close removes no worktree and keeps the NOTE" 0 '; row set; NOTE 1 far-side worktree(s): farside-close cw --task t10$' -- \
  "${FWCF[@]}" board close cw t10 --no-pr
[ -d "$cw_wt_nopr/_build" ] && ok "...--no-pr left the worktree intact" || ko "--no-pr removed worktree"
"$FW" board set --new-row cw t11 repository=o/r pr=7 standing=none transport=subagent "$(placed testbox "$cw_wt_open")" >/dev/null
cpr OPEN - claude/close
expect "unmerged board close refuses and removes nothing" 1 'o/r#7 is OPEN, not merged; nothing closed' -- \
  "${FWCF[@]}" board close cw t11
[ -d "$cw_wt_open/_build" ] && ok "...unmerged close left the worktree intact" || ko "unmerged close removed worktree"
cpr MERGED "$MERGE" claude/close
# 5) A CLI row (explicit transport=cli or absent transport) whose worker has not exited keeps its worktree.
"$FW" board set --new-row cw t12 repository=o/r pr=7 standing=none transport=cli agent_host=testbox worker=w-live "$(placed testbox "$cw_wt_open")" >/dev/null
expect "CLI board close keeps the worktree when the worker has not exited" 0 '; row set; NOTE CLI worker w-live on testbox is not exited .*; close it first, then run farside-close cw --task t12$' -- \
  "${FWCF[@]}" board close cw t12
[ -d "$cw_wt_open/_build" ] && ok "...unexited CLI worker kept its worktree" || ko "unexited CLI worker lost worktree"
"$FW" board set --new-row cw t12b repository=o/r pr=7 standing=none agent_host=testbox worker=w-legacy "$(placed testbox "$cw_wt_open")" >/dev/null
expect "row with absent transport applies the CLI exit gate" 0 '; row set; NOTE CLI worker w-legacy on testbox is not exited .*; close it first, then run farside-close cw --task t12b$' -- \
  "${FWCF[@]}" board close cw t12b
[ -d "$cw_wt_open/_build" ] && ok "...absent-transport row kept its worktree" || ko "absent-transport row lost worktree"
# 6) Positive CLI path: a real IDLE Claude worker is closed, confirmed EXITED via real status, and loses its worktree.
setup_step "could not launch w-idle-close (setup)" env SHIM_BASE_TIP="$cw_base" "$FW" launch testbox w-idle-close --target-repo example/project --kind claude --brief "$brief" --repo "$TMP/cw-fc/co" --branch claude/idle-close
setup_step "w-idle-close never became IDLE (setup)" within w-idle-close "$FW" attach testbox w-idle-close --interval 1
cw_wt_idle="$TMP/cw-fc/co-worktrees/w-idle-close"
mkdir -p "$cw_wt_idle/_build" && printf 'built\n' > "$cw_wt_idle/_build/o"
cw_idle_st=$("$FW" status testbox w-idle-close)
grep -q '^IDLE ' <<<"$cw_idle_st" && ok "fixture Claude CLI worker is IDLE before board close" || ko "fixture not IDLE: $cw_idle_st"
cpr MERGED "$MERGE" claude/idle-close
"$FW" board set --new-row cw t13 repository=o/r pr=7 standing=none transport=cli agent_host=testbox worker=w-idle-close branch=claude/idle-close "$(placed testbox "$cw_wt_idle")" >/dev/null
expect "merged board close closes an IDLE Claude CLI worker and removes its worktree" 0 '; row set; worktrees: 1 removed$' -- \
  "${FWCF[@]}" board close cw t13
cw_idle_st=$("$FW" status testbox w-idle-close)
grep -q '^EXITED(0) ' <<<"$cw_idle_st" && ok "...the Claude CLI worker is now EXITED(0)" || ko "worker did not exit: $cw_idle_st"
[ ! -e "$cw_wt_idle" ] && ok "...and its worktree is gone from disk" || ko "CLI worktree stayed: $cw_wt_idle"
cpr MERGED "$MERGE" claude/close
expect "...and without the lease the close writes nothing" 1 "." -- env -u FLEET_COORDINATOR FLEET_COORDINATOR=somebody-else "$FW" board close cw t1 --agent agent-3
[ "$(cfield t1 agent)" = agent-2 ] && ok "...its row as it was" || ko "a close with no lease set the row: $(cfield t1 agent)"
# #1109, THE UNUSED LEG: a standing GPU-home-box leg no batch ran under has no worktree to read, and
# closes not-launched by itself; one a leg locked (it ran, and its worktree is gone) keeps the refusal.
lreq() { # <id> <checkout>: a standing leg of worker w-leg, its agent on another box than the leg
  jq -n --arg id "$1" --arg co "$2" --arg rev "$hbase" '{request_id:$id, wave:"cw", worker:"w-leg", transport:"subagent",
    issue:"o/r#1109", purpose:"leg fixture", agent_host:"other", execution_host:"testbox", repository:"o/r",
    requested_revision:$rev, kind:"correctness", standing:true, checkout:$co}' > "$TMP/$1.json"
  setup_step "could not reserve $1 (setup)" "${FWC[@]}" execution run "$TMP/$1.json"
}
lroot=$(cd "$TMP" && pwd -P)
lreq l-used "$lroot/leg used wt"
mkdir -p "$ISSUE_WAVE_STATE/leg-locks" && : > "$ISSUE_WAVE_STATE/leg-locks/$(printf '%s' "$lroot/leg used wt" | cksum | tr ' ' -)"
expect "a leg that ran, its worktree gone since, keeps the refusal" 1 "^OBSERVED-FROM REFUSED: no checkout '$lroot/leg used wt' on testbox$" -- \
  "${FWC[@]}" execution conclude --standing-handback --request l-used --observed-from "$lroot/leg used wt" --evidence x --verdict pass
[ "$(hstate l-used)" != concluded ] && ok "...and concludes nothing" || ko "l-used: $(hstate l-used)"
jq -n '{request_id:"l-used", verdict:"not-launched", log:"-", evidence:"fixture cleanup"}' > "$TMP/l-used-done.json"
"${FWC[@]}" execution conclude "$TMP/l-used-done.json" >/dev/null || ko "could not conclude l-used (cleanup)"
lreq l-leg "$lroot/leg never made"
"$FW" board set --new-row cw t6 repository=o/r pr=7 standing=l-leg worker=w-leg >/dev/null
expect "a standing leg never used closes not-launched, and the line says so" 0 '"t6" merged o/r#7 at aaaaaaaaaaaa; 1 standing concluded (1 never used: not-launched), 0 already; row set$' -- \
  "$FW" board close cw t6
"$FW" execution list | jq -e '.[] | select(.request_id == "l-leg") | .state == "concluded" and .verdict == "not-launched" and
  (.history[-1].data.evidence | contains("standing leg never used: no worktree ") and contains(", and no leg ever opened its lock"))' >/dev/null \
  && ok "...its record not-launched, the evidence saying what was read" || ko "l-leg: $("$FW" execution list | jq -c '.[] | select(.request_id == "l-leg") | {state, verdict}')"
expect "...and a re-run is already closed" 0 '"t6" merged o/r#7 at aaaaaaaaaaaa; already closed$' -- "$FW" board close cw t6
jq -n --arg sha "$(git -C "$cwt" rev-parse HEAD)" --arg wt "$cwt" '{request_id:"c-plain", verdict:"pass", log:"/dev/null",
  evidence:"fixture", observed_sha:$sha, remote_checkout:$wt, handle:"fixture"}' > "$TMP/c-plain-done.json"
"${FWC[@]}" execution conclude "$TMP/c-plain-done.json" >/dev/null || ko "could not conclude c-plain (cleanup)"
}

# The `execution leg` sections' fixtures (any section runs on its own, so each calls this; the
# second call in one run only names the mark file again, the fixtures already made).
leg_fixtures() {
export LEG_MARK="$TMP/leg-ran"
[ -z "${LEG_FIXTURES:-}" ] || return 0
LEG_FIXTURES=1
# ludics-lite#558: one reserved run of a project's runner on a box, at an exact commit, in a worktree
# the leg makes or moves there; the fake remote is a bare repository, the box this one (and, once,
# "other" through the ssh shim). The project's runner prints what it was given and under what, and
# exits with its `verdict` file's status, 4 when a control patch added `broken`; it ends with a
# runner sentinel as OCANNL's test-run.sh does, so the leg's own must come after it.
# Four slots here, the first the one GPU token, so a batch declared --cpu shows in the slot it takes.
FWL_ENV=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4 other=2" FLEET_BOX_GPU_TOKENS="testbox=1"
  FLEET_SKILLS_REPO="$TMP/dispatcher")
FWL=("${FWL_ENV[@]}" "$FW")
lsrc="$TMP/leg src"; lremote="$TMP/leg.git"; lco="$TMP/leg co"; lwt="$TMP/leg wts/w 1"
export LEG_MARK="$TMP/leg-ran"; : > "$LEG_MARK"
git init -q -b main "$lsrc" && mkdir -p "$lsrc/tools" && printf '0\n' > "$lsrc/verdict" && printf 'leg fixture\n' > "$lsrc/README"
cat > "$lsrc/tools/check.sh" <<'EOF'
#!/usr/bin/env bash
printf 'runner argv:'; printf ' [%s]' "$@"; printf '\n'
printf 'runner slot: %s\n' "${FLEET_SLOT_HELD:-none}"
printf 'runner hold: %s\n' "${FLEET_MEASUREMENT_HELD:-none}"
printf '%s\n' "$(git rev-parse HEAD)" >> "$LEG_MARK"
rc=$(cat verdict); [ ! -e broken ] || rc=4
printf 'check: exit: %s\n' "$rc"
exit "$rc"
EOF
chmod +x "$lsrc/tools/check.sh"
git -C "$lsrc" add -A && git -C "$lsrc" commit -q -m A && la=$(git -C "$lsrc" rev-parse HEAD)
git -C "$lsrc" checkout -q -b claude/topic && printf 'b\n' > "$lsrc/b" && git -C "$lsrc" add b && git -C "$lsrc" commit -q -m B && lb=$(git -C "$lsrc" rev-parse HEAD)
git -C "$lsrc" checkout -q -b red main && printf '1\n' > "$lsrc/verdict" && git -C "$lsrc" commit -q -am C && lred=$(git -C "$lsrc" rev-parse HEAD)
# The remote's HEAD names main, so the clone records origin/HEAD (THE BASE, ludics#1042).
git init -q --bare -b main "$lremote" && git -C "$lsrc" push -q "$lremote" main claude/topic red
# A tag named like the branch `red`, at another commit: a leg at the branch must not take it.
git -C "$lsrc" tag red-tag main && git -C "$lsrc" push -q "$lremote" "refs/tags/red-tag:refs/tags/red" && git -C "$lsrc" tag -d red-tag >/dev/null
git clone -q -b main "$lremote" "$lco" || ko "could not clone the leg checkout (setup)"
git -C "$lsrc" checkout -q main
# The control patches: one the runner catches (adds `broken`), one it cannot (README), one that does
# not apply to any commit here.
mkpatch() { # <name> <file> <content>
  git -C "$lsrc" checkout -q main && printf '%s\n' "$3" > "$lsrc/$2" && git -C "$lsrc" add -N "$2" &&
    git -C "$lsrc" diff > "$TMP/$1.patch" && git -C "$lsrc" reset -q && git -C "$lsrc" checkout -q -- . && rm -f "$lsrc/broken"
}
mkpatch break broken x; mkpatch harmless README "leg fixture, edited"
sed 's/^-leg fixture$/-no such line/; s/^ leg fixture$/ no such line/' "$TMP/harmless.patch" > "$TMP/stale.patch"
rm "$lsrc/tools/check.sh" && git -C "$lsrc" diff > "$TMP/rm-runner.patch" && git -C "$lsrc" checkout -q -- .
lreq() { # <id> [host] [kind] [revision] -> run it, print the payload path
  jq -n --arg id "$1" --arg host "${2:-testbox}" --arg kind "${3:-correctness}" --arg rev "${4:-origin/main}" '{request_id:$id, wave:"w", worker:$id,
    transport:"subagent", issue:"o/r#558", purpose:"leg fixture", agent_host:"testbox", execution_host:$host, repository:"o/r",
    requested_revision:$rev, kind:$kind}' > "$TMP/$1.json"
  setup_step "could not run $1 (setup)" "${FWL[@]}" execution run "$TMP/$1.json"
}
leg() { "${FWL[@]}" execution leg "$@"; }
marks() { grep -c '' "$LEG_MARK"; }
LEG_BATCHES="$HOME/.local/state/fleet-execution-slots/testbox/batches.jsonl"
batches() { [ ! -e "$LEG_BATCHES" ] || grep -c '' "$LEG_BATCHES"; } # the box's batch log, in lines
last_line() { tail -n 1 <<<"$out"; }
legwin() { # <id> -> open a measurement window on testbox under that id
  jq -n --arg id "$1" '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#666", purpose:"leg window fixture",
    agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"measurement"}' > "$TMP/$1.json"
  setup_step "could not open window $1 (setup)" "${FWL[@]}" execution window --no-gap testbox "$TMP/$1.json"
}
leg_said() { # <pattern>: wait up to 40 s for the waiting leg's output to show it
  local i; for i in $(seq 200); do grep -q "$1" "$TMP/leg-ww.out" 2>/dev/null && return 0; sleep 0.2; done; return 1
}
}
# The branches that commit a .github/fleet-leg, for the two sections that run them (made once, like
# leg_fixtures).
leg_pins() {
[ -z "${lpin:-}" ] || return 0
git -C "$lsrc" checkout -q -b pinned claude/topic && mkdir -p "$lsrc/.github" &&
  printf '# the backend pins\n\npin-flag --expect-backend\npin-env LEG_BACKEND\n' > "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" add .github && git -C "$lsrc" commit -q -m pins && lpin=$(git -C "$lsrc" rev-parse HEAD) &&
  git -C "$lsrc" checkout -q -b badpin claude/topic && mkdir -p "$lsrc/.github" && printf 'pin-flagg --expect-backend\n' > "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" add .github && git -C "$lsrc" commit -q -m badpin &&
  git -C "$lsrc" checkout -q -b nulpin claude/topic && mkdir -p "$lsrc/.github" && printf '\000\n' > "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" add .github && git -C "$lsrc" commit -q -m nulpin &&
  git -C "$lsrc" checkout -q -b floorpin claude/topic && mkdir -p "$lsrc/.github" && printf '# a later grammar\nrequires-grammar 99\nstop-grace 30\n' > "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" add .github && git -C "$lsrc" commit -q -m floorpin &&
  git -C "$lsrc" checkout -q -b floorok claude/topic && mkdir -p "$lsrc/.github" && printf 'requires-grammar 1\npin-flag --expect-backend\n' > "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" add .github && git -C "$lsrc" commit -q -m floorok &&
  git -C "$lsrc" push -q "$lremote" pinned badpin nulpin floorpin floorok &&
  git -C "$lsrc" checkout -q main || ko "could not build the pin fixture (setup)"
}

section "execution leg" && {
need_lease
leg_fixtures
lreq leg-a
expect "a leg needs --rev" 2 "execution leg: --rev required" -- leg --request leg-a --checkout "$lco" --worktree "$lwt" -- tools/check.sh
expect "a leg needs a runner command" 2 "execution leg --request <id>" -- leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt"
expect "an option a leg does not have is named, shell-quoted, before the usage" 2 \
  "execution leg: does not take --no\\\\ such=\\\\'x (execution leg --request <id>" -- \
  leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt" "--no such='x" -- tools/check.sh
expect "--short is named as the slot's option" 2 \
  "execution leg: does not take --short, which belongs to .execution slot. (execution leg --request <id>" -- \
  leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt" --short -- tools/check.sh
expect "an abbreviated --rev is refused before anything is asked" 2 "looks like an abbreviated or uppercase SHA" -- \
  leg --request leg-a --rev "${la:0:9}" --checkout "$lco" --worktree "$lwt" -- tools/check.sh
expect "a --deadline given twice is a usage error" 2 "execution leg: --deadline given twice" -- \
  leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt" --deadline 10 --deadline 5 -- tools/check.sh
expect "a bad FLEET_FETCH_TIMEOUT is refused before anything is copied to the box" 2 "FLEET_FETCH_TIMEOUT must be a positive whole number" -- \
  env FLEET_FETCH_TIMEOUT=soon "${FWL[@]}" execution leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- tools/check.sh
[ -z "$(find "$ISSUE_WAVE_STATE/leg-control" -type f 2>/dev/null)" ] && ok "...no patch staged" || ko "a refused leg left a staged patch"
expect "--worktree must not be the checkout" 2 "--worktree must not be --checkout" -- leg --request leg-a --rev main --checkout "$lco" --worktree "$lco/" -- tools/check.sh
expect "a leg runs only inside a reservation the registry holds" 1 "EXECUTION LEG REFUSED: unknown request_id leg-zz" -- \
  leg --request leg-zz --rev main --checkout "$lco" --worktree "$lwt" -- tools/check.sh
jq -n '{request_id:"leg-r", wave:"w", worker:"leg-r", transport:"subagent", issue:"o/r#558", purpose:"leg fixture", agent_host:"testbox",
  execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness"}' > "$TMP/leg-r.json"
"${FWL[@]}" execution reserve "$TMP/leg-r.json" >/dev/null || ko "could not reserve leg-r (setup)"
expect "...and only a dispatched one" 1 "leg-r is reserved, not dispatched" -- leg --request leg-r --rev main --checkout "$lco" --worktree "$lwt" -- tools/check.sh
fixture_done leg-r
lreq leg-ot other
expect "...on the box it reserved" 1 "leg-ot is reserved on other, not testbox" -- leg --request leg-ot --box testbox --rev main --checkout "$lco" --worktree "$lwt" -- tools/check.sh
[ "$(marks)" = 0 ] && ok "...each refusal before the runner ran" || ko "a refused leg ran its runner"
# The leg proper: a branch, fetched from the remote into a private ref, a worktree made at it.
expect "a leg at a branch makes the worktree there and runs the runner in it under a slot" 0 "runner argv: \\[two words\\] \\[\$(x)\\] \\[\\]" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh "two words" '$(x)' ''
grep -q "^EXECUTION LEG testbox: created $lwt at $lb (claude/topic, fetched from origin) for request leg-a, worktree clean; observed_sha=$lb$" <<<"$out" &&
  ok "...naming the worktree, that it was clean, and the observed_sha" || ko "no creation line: $out"
grep -q "^runner slot: testbox [2-4] 4 cpu$" <<<"$out" && ok "...inside execution slot, which took a CPU slot for the --cpu it was given" || ko "the runner held no CPU slot: $out"
[ "$(last_line)" = "execution-leg: exit: 0" ] && ok "...its sentinel the last line, after the runner's own" || ko "last line: $(last_line)"
# THE BATCH LOG (ludics#181): the slot's own command is the leg's gate; the line names the runner.
tail -n 1 "$LEG_BATCHES" | jq -e --arg wt "$lwt" '.request == "leg-a" and .checkout == $wt
  and .cwd == $wt and .command == "tools/check.sh '"'two words' '\$(x)' ''"'" and .exit == 0 and .kind == "cpu"' >/dev/null &&
  ok "...and its line in the box's batch log, naming the request, the worktree and the runner" ||
  ko "the leg's batch line: $(tail -n 1 "$LEG_BATCHES" 2>&1)"
[ "$(git -C "$lwt" rev-parse HEAD)" = "$lb" ] && [ "$(tail -n 1 "$LEG_MARK")" = "$lb" ] && ok "...at the branch's commit" || ko "the worktree is not at $lb"
[ -z "$(git -C "$lco" for-each-ref refs/fleet-leg)" ] && ok "...the private ref deleted" || ko "a fleet-leg ref was left: $(git -C "$lco" for-each-ref refs/fleet-leg)"
[ "$(git -C "$lco" rev-parse HEAD)" = "$la" ] && ok "...the main checkout untouched" || ko "the main checkout moved"
expect "a full SHA the checkout has refreshes the worktree there, nothing fetched" 0 "refreshed $lwt at $la ($la, already in $lco)" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt" -- tools/check.sh
# ludics#1042, THE BASE: the remote's main moves on by a commit the checkout never fetched, so its
# origin/main lags. A leg at a SHA the checkout has fetches nothing for the revision, yet its runner
# must read origin/main at the remote's tip: the leg fetches the base into the remote-tracking ref.
git -C "$lsrc" checkout -q -b base-next main && printf 'n\n' > "$lsrc/next" && git -C "$lsrc" add next &&
  git -C "$lsrc" commit -q -m N && lnext=$(git -C "$lsrc" rev-parse HEAD) && git -C "$lsrc" checkout -q main
git -C "$lsrc" push -q "$lremote" "$lnext:refs/heads/main" || ko "could not move the remote's main (setup)"
[ "$(git -C "$lco" rev-parse origin/main)" = "$la" ] || ko "the checkout's origin/main does not lag (setup)"
n=$(marks)
expect "a stale origin/main is fetched to the remote's tip before the runner reads it (the remote's default branch)" 0 "^$lnext$" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt" -- sh -c 'git rev-parse origin/main; tools/check.sh'
grep -q "^EXECUTION LEG testbox: base origin/main at $lnext (origin/HEAD), fetched from origin before the run; was $la$" <<<"$out" &&
  ok "...naming the base it fetched, how it chose it, and what the checkout had" || ko "no base line: $out"
[ "$(git -C "$lco" rev-parse HEAD)" = "$la" ] && [ "$(git -C "$lco" symbolic-ref HEAD)" = refs/heads/main ] &&
  [ "$(git -C "$lco" rev-parse main)" = "$la" ] && ok "...the checkout's branch and HEAD unmoved" || ko "the checkout moved"
git -C "$lsrc" push -q "$lremote" base-next || ko "could not push base-next (setup)"
expect "a --base names a branch the checkout never fetched" 0 "^$lnext$" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt" --base base-next -- sh -c 'git rev-parse origin/base-next'
grep -q "^EXECUTION LEG testbox: base origin/base-next at $lnext (--base), fetched from origin before the run; was unset$" <<<"$out" &&
  ok "...said as the --base it was" || ko "no --base line: $out"
expect "a --base that is no branch name is a usage error" 2 "execution leg: --base must be a branch name of origin" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt" --base 'a..b' -- tools/check.sh
m=$(marks)
expect "a base fetch that fails refuses the leg before the worktree moves" 1 \
  "EXECUTION LEG REFUSED testbox: git fetch origin claude/none-1042 (the base, --base) in $lco failed (above), retried once" -- \
  leg --request leg-a --rev "$lb" --checkout "$lco" --worktree "$lwt" --base claude/none-1042 -- tools/check.sh
[ "$(marks)" = "$m" ] && [ "$(git -C "$lwt" rev-parse HEAD)" = "$la" ] && [ -z "$(git -C "$lco" for-each-ref refs/fleet-leg)" ] &&
  ok "...the runner never ran, the worktree still at its commit, no private ref left" || ko "a refused base fetch moved on: $(git -C "$lwt" rev-parse HEAD)"
grep -q "execution-leg: exit" <<<"$out" && ko "a base refusal printed the runner's sentinel: $out" || ok "...with no sentinel"
git -C "$lco" remote set-head origin --delete || ko "could not delete origin/HEAD (setup)"
expect "a checkout with no origin/HEAD and no --base is warned about, and the leg runs" 0 \
  "EXECUTION LEG testbox: WARNING: no base fetched: $lco has no origin/HEAD and the leg names no --base" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt" -- tools/check.sh
[ "$(last_line)" = "execution-leg: exit: 0" ] && ok "...to its sentinel" || ko "last line: $(last_line)"
git -C "$lco" remote set-head origin main || ko "could not restore origin/HEAD (setup)"
# The remote's main back where the cases below expect it, and the checkout's view of it.
git -C "$lsrc" push -q -f "$lremote" "$la:refs/heads/main" && git -C "$lco" fetch -q origin "+refs/heads/main:refs/remotes/origin/main" ||
  ko "could not restore the remote's main (setup)"
[ "$(marks)" = $((n + 2)) ] && ok "...the runner ran once per leg that ran it" || ko "runs $(marks) (from $n)"
expect "the runner's 125 survives the trip unchanged" 125 "execution-leg: exit: 125" -- leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt" -- sh -c 'exit 125'
expect "...and so does a status of 128 or more" 130 "execution-leg: exit: 130" -- leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt" -- sh -c 'exit 130'
expect "a runner whose output ends without a newline still reports its status, the sentinel on a line of its own" 255 "^partial$" -- \
  leg --request leg-a --rev main --checkout "$lco" --worktree "$lwt" -- sh -c 'printf partial; exit 255'
[ "$(last_line)" = "execution-leg: exit: 255" ] && ok "...as the last line" || ko "last line: $(last_line)"
n=$(marks)
: > "$lwt/stray"
git -C "$lwt" checkout -q -b mine
expect "a worktree with uncommitted changes on a branch is refused, never overwritten" 1 "EXECUTION LEG REFUSED testbox: --worktree $lwt has uncommitted changes (1 path(s): ?? stray;), .*(not set aside: a branch is checked out there)" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
rm "$lwt/stray" && git -C "$lwt" checkout -q --detach && git -C "$lwt" branch -q -D mine || ko "could not restore the worktree (setup)"
grep -q "execution-leg: exit" <<<"$out" && ko "a refusal printed the runner's sentinel: $out" || ok "...with no sentinel, the runner never started"
expect "a revision the remote does not have is refused" 1 "git fetch origin claude/none in $lco failed" -- \
  leg --request leg-a --rev claude/none --checkout "$lco" --worktree "$lwt" -- tools/check.sh
expect "the repository's main checkout is never moved" 1 "--worktree $lco is the repository's main checkout" -- \
  leg --request leg-a --rev main --checkout "$lwt" --worktree "$lco" -- tools/check.sh
expect "a directory of another repository is no worktree to move" 1 "is not a worktree of $lco" -- \
  leg --request leg-a --rev main --checkout "$lco" --worktree "$proj" -- tools/check.sh
# ludics-lite#669: a `~` the caller's shell expanded arrives as another box's home (rog's /home/<user>
# at mac-studio); the refusal keeps its first words and says so. The box's home here is $HOME.
expect "a checkout under a home directory not the box's is refused, naming a ~ the caller's shell expanded" 1 \
  "EXECUTION LEG REFUSED testbox: --checkout /home/leg669/ludics is not a git checkout on testbox; /home/leg669 is not testbox's home directory ($HOME): a ~ expanded by the caller's shell?" -- \
  leg --request leg-a --rev main --checkout /home/leg669/ludics --worktree "$lwt" -- tools/check.sh
if [ ! -w /home ]; then   # a worktree no leg can create there (a CI runner that is root could)
  expect "...and so is a worktree there that cannot be created" 1 \
    "in $lco failed (above); /home/leg669 is not testbox's home directory ($HOME): a ~ expanded by the caller's shell?" -- \
    leg --request leg-a --rev main --checkout "$lco" --worktree /home/leg669/wt -- tools/check.sh
fi
expect "...but a checkout under the box's own home is refused with no such hint" 1 "is not a git checkout on testbox$" -- \
  leg --request leg-a --rev main --checkout "$HOME/no-such-checkout" --worktree "$lwt" -- tools/check.sh
# A directory that exists and is no checkout: bash 3.2's `cd ""` succeeds, so a failed `git rev-parse`
# must stop `common` before that `cd`, or this reaches the fetch (leg.WORKTREE).
mkdir -p "$TMP/leg plain"
expect "a plain directory is refused as no checkout, by the leg's first check" 1 \
  "EXECUTION LEG REFUSED testbox: --checkout $TMP/leg plain is not a git checkout on testbox$" -- \
  leg --request leg-a --rev main --checkout "$TMP/leg plain" --worktree "$lwt" -- tools/check.sh
# A `..` behind a link: the shell's `cd` reads `latest/../other` as the worktree beside the link, git's `-C` as the
# clone beside the directory it links to, in a tree set aside. Refused, so neither moves.
ldd="$TMP/leg dots" lin="$TMP/leg dots/.fleet-leg-aside.w.1"
mkdir -p "$lin/logs" && ln -s "$lin/logs" "$ldd/latest" && git clone -q "$lremote" "$lin/other" &&
  git -C "$lin/other" checkout -q --detach "$la" && git -C "$lco" worktree add -q --detach "$ldd/other" "$la" || ko "could not build the linked paths (setup)"
expect "a --worktree with a .. component is refused" 2 "--worktree must have no \.\. component" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$ldd/latest/../other" -- tools/check.sh
expect "...and a --checkout with one" 2 "--checkout must have no \.\. component" -- \
  leg --request leg-a --rev claude/topic --checkout "$ldd/latest/../other" --worktree "$lwt" -- tools/check.sh
[ "$(git -C "$lin/other" rev-parse HEAD) $(git -C "$ldd/other" rev-parse HEAD)" = "$la $la" ] &&
  ok "...neither tree the path could name moved" || ko "a leg moved a tree beside a link"
git -C "$lco" worktree remove "$ldd/other" && rm -rf "${ldd:?}" || ko "could not remove the linked paths"
[ "$(marks)" = "$n" ] && ok "...none of them ran the runner" || ko "a refused leg ran its runner"
# The control: a patch that must make the runner fail, in the same slot, reverted after.
expect "a control the runner catches makes the leg pass" 0 "control failed as required (exit 4), patch reverted" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- tools/check.sh
[ "$(last_line)" = "execution-leg: exit: 0" ] && ok "...its sentinel after the control run's own exit: 4" || ko "last line: $(last_line)"
[ "$(marks)" = $((n + 2)) ] && [ -z "$(git -C "$lwt" status --porcelain)" ] && ok "...two runs, the worktree clean after" || ko "runs $(marks) (from $n), status: $(git -C "$lwt" status --porcelain)"
expect "a slot refusal inside a started control is no control" 1 "NO CONTROL: the control runner reported a slot refusal (exit 75)" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu --control "$TMP/break.patch" -- \
  sh -c 'if [ -e broken ]; then exit 75; fi'
[ "$(last_line)" = "execution-leg: exit: 1" ] && ! grep -q "control failed as required" <<<"$out" &&
  [ -z "$(git -C "$lwt" status --porcelain)" ] && ok "...reverted without a passing verdict" || ko "the refused control left a patch or a verdict: $out"
# The runner can hang or return before the first sample. Make its results file unwritable
# at the full sample, so the verdict must travel independently of the normal status append.
mv "$TMP/dispatcher/scripts/py" "$TMP/dispatcher/scripts/py.real"
cat > "$TMP/dispatcher/scripts/py" <<'PYWRAP'
#!/bin/sh
case "$2" in
  *os.statvfs*)
    if [ "$4" = "$LEG_FULL_RUN" ]; then
      shift
      exec "$(dirname "$0")/py.real" -c 'import os, sys, types
def full(path):
    os.chmod(sys.argv[5], 0o400)
    return types.SimpleNamespace(f_bavail=0)
os.statvfs = full
sys.argv.pop(0)
exec(sys.argv[0])' "$@"
    fi ;;
esac
exec "$(dirname "$0")/py.real" "$@"
PYWRAP
chmod +x "$TMP/dispatcher/scripts/py"
expect "a hung main run loses the disk before its deadline" 1 "DISK FULL during main run: .* (ending runner)" -- \
  env LEG_FULL_RUN=main "${FWL[@]}" execution leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu \
  --deadline 30 -- sh -c 'trap "printf terminated; exit 1" TERM; sleep 60 & wait'
[ "$(last_line)" = "execution-leg: exit: 1" ] && grep -q "terminated" <<<"$out" && ! grep -q "Permission denied" <<<"$out" &&
  ok "...the sentinel survived the lost results file" || ko "missing runner, status or failed append: $out"
expect "a disk-full sample cannot turn a missing executable into a completed run" 1 "EXECUTION LEG REFUSED testbox: the runner is not an executable command" -- \
  env LEG_FULL_RUN=main "${FWL[@]}" execution leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu -- tools/no-such-runner.sh
grep -q "DISK FULL" <<<"$out" && ! grep -q "execution-leg: exit" <<<"$out" &&
  ok "...no sentinel without a runner" || ko "missing disk diagnosis or false completion: $out"
expect "a disk-full control failure gives no credit" 1 "DISK FULL during control run: .* (runner exit 4)" -- \
  env LEG_FULL_RUN=control "${FWL[@]}" execution leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu \
  --control "$TMP/break.patch" -- tools/check.sh
[ "$(last_line)" = "execution-leg: exit: 1" ] && ! grep -q "control failed as required" <<<"$out" &&
  [ -z "$(git -C "$lwt" status --porcelain)" ] && ok "...reverted without credit" || ko "patch or passing verdict after disk loss: $out"
mv "$TMP/dispatcher/scripts/py.real" "$TMP/dispatcher/scripts/py"
expect "a control the runner does not catch fails the leg" 1 "CONTROL PASSED: the runner passed with" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/harmless.patch" -- tools/check.sh
[ "$(last_line)" = "execution-leg: exit: 1" ] && [ -z "$(git -C "$lwt" status --porcelain)" ] && ok "...reverted, its sentinel 1" || ko "last line $(last_line)"
expect "a control run cut by --deadline is no verdict, its status kept" 124 "the control run was cut (exit 124): no control verdict" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" --deadline 3 -- \
  sh -c 'if [ -e broken ]; then sleep 30; fi; exit 0'
grep -q "EXECUTION SLOT testbox: --deadline 3s reached" <<<"$out" && [ -z "$(git -C "$lwt" status --porcelain)" ] &&
  ok "...cut by the control run's own nested deadline, and the patch reverted" || ko "the cut control left the worktree: $(git -C "$lwt" status --porcelain) -- $out"
expect "a control patch the run made impossible to revert fails the leg, whatever the control did" 1 "CONTROL NOT REVERTED: the control patch could not be reverted" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- \
  sh -c 'if [ -e broken ]; then echo changed > broken; exit 3; fi; exit 0'
[ "$(last_line)" = "execution-leg: exit: 1" ] && ok "...its sentinel 1" || ko "last line: $(last_line)"
rm -f "$lwt/broken"
# One leg at a time per worktree: a second waits for the first, up to its --wait (THE WORKTREE WAIT,
# ludics#1662), and runs once it is done, at its own commit; past the bound, or with --wait 0, it is
# refused.
rm -f "$TMP/leg-started" "$TMP/leg-go"
leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" -- \
  sh -c 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.2; done' x "$TMP/leg-started" "$TMP/leg-go" > "$TMP/leg-first.out" 2>&1 &
first=$!
for _ in $(seq 100); do [ -e "$TMP/leg-started" ] && break; sleep 0.2; done
expect "a second leg in a worktree another leg is running in is refused at once with --wait 0" 1 \
  "another leg is using it (lock [^)]*); wait for it, or name another worktree" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt/" --wait 0 -- tools/check.sh
expect "...and past its --wait, at that bound" 1 "another leg is using it (lock .*), still after 1s; wait for it" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt/" --wait 1 -- tools/check.sh
grep -q "^EXECUTION LEG testbox: --worktree .*: another leg is using it (lock .*); waiting up to 1s for it$" <<<"$out" &&
  ok "...having said it waits" || ko "the bounded leg never said it waits: $out"
n=$(marks)
leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt/" -- tools/check.sh > "$TMP/leg-second.out" 2>&1 &
second=$!
for _ in $(seq 100); do grep -q "waiting up to 3600s for it" "$TMP/leg-second.out" 2>/dev/null && break; sleep 0.2; done
grep -q "another leg is using it (lock .*); waiting up to 3600s for it$" "$TMP/leg-second.out" && kill -0 "$second" 2>/dev/null &&
  [ "$(marks)" = "$n" ] && ok "a second leg waits for the worktree another leg is running in" ||
  ko "the second leg did not wait: $(cat "$TMP/leg-second.out")"
touch "$TMP/leg-go"; wait "$first"; first_rc=$?
[ "$first_rc" = 0 ] && ok "...the first leg undisturbed" || ko "the first leg: rc=$first_rc -- $(cat "$TMP/leg-first.out")"
wait "$second"; second_rc=$?
[ "$second_rc" = 0 ] && [ "$(tail -n 1 "$TMP/leg-second.out")" = "execution-leg: exit: 0" ] && [ "$(marks)" = $((n + 1)) ] &&
  [ "$(tail -n 1 "$LEG_MARK")" = "$la" ] && grep -q "the other leg is done; this leg takes it" "$TMP/leg-second.out" &&
  ok "...and once it is done the waiting leg takes it and runs, once, at its own commit" ||
  ko "the waiting leg: rc=$second_rc runs $(marks) (from $n) last $(tail -n 1 "$LEG_MARK") -- $(cat "$TMP/leg-second.out")"
# A worktree removed while a leg waited for its lock -- by a close-out of any revision, which writes
# no mark (the base's farside-close takes the lock, removes the tree and releases it) -- is refused,
# never made again; a leg that did not wait makes it.
lwkey="$(cd "$(dirname "$lwt")" && pwd -P)/$(basename "$lwt")"
lwlock="$ISSUE_WAVE_STATE/leg-locks/$(printf '%s' "$lwkey" | cksum | tr ' ' -)"
rm -f "$TMP/leg-closing" "$TMP/leg-closed"
( exec 9>>"$lwlock" && "$HERE/../../scripts/py" -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)' &&
  touch "$TMP/leg-closing" && while [ ! -e "$TMP/leg-closed" ]; do sleep 0.2; done &&
  git -C "$lco" worktree remove "$lwt" ) &
closer=$!
for _ in $(seq 100); do [ -e "$TMP/leg-closing" ] && break; sleep 0.2; done
n=$(marks)
leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt" -- tools/check.sh > "$TMP/leg-closed-out" 2>&1 &
lwaiter=$!
for _ in $(seq 100); do grep -q "waiting up to" "$TMP/leg-closed-out" 2>/dev/null && break; sleep 0.2; done
touch "$TMP/leg-closed"; wait "$closer" || ko "the close-out stand-in failed (setup)"
wait "$lwaiter"; lwrc=$?
[ "$lwrc" = 1 ] && grep -q "^EXECUTION LEG REFUSED testbox: --worktree .* is gone, though the leg ahead of this one held its lock" "$TMP/leg-closed-out" &&
  [ ! -e "$lwt" ] && [ "$(marks)" = "$n" ] && ok "a leg whose worktree was removed while it waited (no mark) is refused, the worktree not made again" ||
  ko "the waiter behind an unmarked removal: rc=$lwrc exists=$([ -e "$lwt" ] && echo yes) -- $(cat "$TMP/leg-closed-out")"
expect "...and a later leg, which did not wait, makes it afresh" 0 "execution-leg: exit: 0" -- \
  leg --request leg-a --rev "$la" --checkout "$lco" --worktree "$lwt" -- tools/check.sh
# The fetch is bounded by FLEET_FETCH_TIMEOUT: a remote that accepts and then stalls. Its shell
# forks the sleep (dash does even for `sh -c 'sleep 20'`, as on the CI runner), which outlives the
# bound; it must not hold the worktree's lock, so the next case runs at once.
git -C "$lco" remote add slow "$lremote" && git -C "$lco" config remote.slow.uploadpack "sh -c 'sleep 20; exit 1'"
expect "a fetch that stalls is cut at FLEET_FETCH_TIMEOUT and refused" 1 "did not finish in 2s (FLEET_FETCH_TIMEOUT)" -- \
  env FLEET_FETCH_TIMEOUT=2 "${FWL[@]}" execution leg --request leg-a --rev claude/topic --remote slow --checkout "$lco" --worktree "$lwt" -- tools/check.sh
rm -f "$TMP/leg-late"
expect "a runner's background leftovers are reaped before the control runs" 0 "control failed as required (exit 3)" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- \
  sh -c 'if [ -e broken ]; then exit 3; fi; (sleep 3; touch "$1") & exit 0' x "$TMP/leg-late"
sleep 4
[ ! -e "$TMP/leg-late" ] && ok "...the main run's background child ended with it" || ko "a background child of the main run outlived it"
# A submodule the checkout moves past is refused, never updated: the runner would test its old commit.
lsub="$TMP/leg sub.git"; git init -q --bare -b main "$lsub"
git clone -q "$lsub" "$TMP/leg sub" 2>/dev/null; git -C "$TMP/leg sub" commit -q --allow-empty -m S1 && git -C "$TMP/leg sub" push -q origin HEAD:main
s1=$(git -C "$TMP/leg sub" rev-parse HEAD); git -C "$TMP/leg sub" commit -q --allow-empty -m S2 && git -C "$TMP/leg sub" push -q origin HEAD:main
git -C "$lsrc" checkout -q -b subbed main && git -C "$lsrc" -c protocol.file.allow=always submodule add -q "$lsub" sub >/dev/null 2>&1 &&
  git -C "$lsrc/sub" checkout -q "$s1" && git -C "$lsrc" add sub && git -C "$lsrc" commit -q -m "sub at S1" &&
  git -C "$lsrc/sub" checkout -q main && git -C "$lsrc" commit -q -am "sub at S2" && git -C "$lsrc" push -q "$lremote" HEAD~1:refs/heads/sub1 HEAD:refs/heads/sub2 &&
  git -C "$lsrc" checkout -q main || ko "could not build the submodule fixture (setup)"
lwt2="$TMP/leg wts/sub"
setup_step "could not make the submodule worktree (setup)" leg --request leg-a --rev sub1 --checkout "$lco" --worktree "$lwt2" -- true
setup_step "could not initialize the submodule (setup)" git -C "$lwt2" -c protocol.file.allow=always submodule update -q --init
expect "a submodule the checkout moved past is refused, never updated" 1 "is not clean at $(git -C "$lremote" rev-parse sub2) (1 path(s):  M sub;): a submodule .*(not set aside: git worktree move: " -- \
  leg --request leg-a --rev sub2 --checkout "$lco" --worktree "$lwt2" -- tools/check.sh
n=$(marks)
expect "a control that does not apply is refused before anything runs" 1 "the control patch does not apply to $lb" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/stale.patch" -- tools/check.sh
[ "$(marks)" = "$n" ] && ok "...the runner not started" || ko "the runner ran under a control that does not apply"
expect "a control whose patch removes the runner is no control, never a pass" 1 "NO CONTROL: the control run could not execute the runner (the patch removed it" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/rm-runner.patch" -- tools/check.sh
[ "$(last_line)" = "execution-leg: exit: 1" ] && [ -z "$(git -C "$lwt" status --porcelain)" ] && ok "...status 1, the patch reverted" || ko "last line $(last_line), status $(git -C "$lwt" status --porcelain)"
expect "a main run that moves HEAD gets no control on the commit it left" 1 "NO CONTROL: the main run left $lwt at $la, not $lb" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- \
  sh -c 'if [ ! -e broken ]; then git checkout -q --detach HEAD~1; fi; exit 0'
grep -q "control patch applied" <<<"$out" && ko "the control ran on a moved worktree: $out" || ok "...the patch never applied"
git -C "$lco" config status.showUntrackedFiles no   # a configuration hiding untracked files hides nothing from the leg
expect "a control run that leaves residue is no control, never a pass" 1 "NO CONTROL: after the control run $lwt is not clean at $lb (?? residue;" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- \
  sh -c 'if [ -e broken ]; then : > residue; exit 3; fi; exit 0'
rm -f "$lwt/residue"; git -C "$lco" config --unset status.showUntrackedFiles
# Each run carries the leg's --deadline; the wrapper holding both runs carries none, so a main run
# that spends most of it leaves the control its own.
expect "a controlled leg gives each run the whole --deadline" 0 "control failed as required (exit 3)" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" --deadline 4 -- \
  sh -c 'sleep 3; if [ -e broken ]; then exit 3; fi; exit 0'
expect "the checkout spelled another way is still no worktree to move" 1 "is --checkout" -- \
  leg --request leg-a --rev main --checkout "$lwt" --worktree "$lwt/." -- tools/check.sh
n=$(batches)
expect "a runner that is no executable command is refused, never a status" 1 "EXECUTION LEG REFUSED testbox: the runner is not an executable command" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/no-such-runner.sh
grep -q "execution-leg: exit" <<<"$out" && ko "an unexecutable runner printed a sentinel: $out" || ok "...with no sentinel"
[ "$(batches)" = "$n" ] && ok "...and no line in the batch log" || ko "a runner that never started is logged: $(tail -n 1 "$LEG_BATCHES")"
expect "a main run that leaves files behind gets no control" 1 "NO CONTROL: the main run left 1 changed or untracked path(s)" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- \
  sh -c 'if [ ! -e broken ]; then : > leftover; fi; exit 0'
grep -q "control patch applied" <<<"$out" && ko "the control ran on a dirty worktree: $out" || ok "...the patch never applied"
rm -f "$lwt/leftover"
expect "--wait 0 is the slot's refuse-at-once, passed through" 0 "execution-leg: exit: 0" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --wait 0 --wait-window=0 -- tools/check.sh
expect "a main run that fails is the leg's status, its control not run (and the branch red, not the tag red) " 1 "runner exit 1 at $lred" -- \
  leg --request leg-a --rev red --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- tools/check.sh
grep -q "control patch applied" <<<"$out" && ko "the control ran after a red main run: $out" || ok "...the control skipped"
[ -z "$(find "$ISSUE_WAVE_STATE/leg-control" -type f 2>/dev/null)" ] && ok "...and every copied patch removed from the box" || ko "a patch was left: $(ls "$ISSUE_WAVE_STATE/leg-control")"
# ludics#715: what a leg whose ssh or bash never started left (its staged files), and a setup's
# private ref whose far shell is gone, are swept by the next leg on the box; a young file, and a
# private ref whose far shell still runs, are kept.
mkdir -p "$ISSUE_WAVE_STATE/leg-files"
lstale="$ISSUE_WAVE_STATE/leg-control/leg-z.0123456789abcdef.patch" lshipped="$ISSUE_WAVE_STATE/leg-files/leg-z.0123456789abcdef.list"
lyoung="$ISSUE_WAVE_STATE/leg-control/leg-y.0123456789abcdef.patch"
cp "$TMP/break.patch" "$lstale" && cp "$TMP/break.patch" "$lshipped" && cp "$TMP/break.patch" "$lyoung" &&
  touch -t 200001010000 "$lstale" "$lshipped" || ko "could not plant stale staged files (setup)"
sh -c 'exit 0' & lgone=$!; wait "$lgone"
sleep 300 & llive=$!
git -C "$lco" update-ref "refs/fleet-leg/$lgone" HEAD && git -C "$lco" update-ref "refs/fleet-leg/$llive" HEAD || ko "could not plant fleet-leg refs (setup)"
expect "a leg sweeps what earlier legs left on its box, saying so" 0 "^EXECUTION LEG testbox: swept what earlier legs left (ludics#715): .*leg-z.0123456789abcdef.patch .*leg-z.0123456789abcdef.list refs/fleet-leg/$lgone$" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- \
  sh -c 'if [ -e broken ]; then exit 3; fi; exit 0'
[ ! -e "$lstale" ] && [ ! -e "$lshipped" ] && [ -e "$lyoung" ] && ok "...the stale files gone, a young one kept" || ko "the sweep took the wrong files: $(ls "$ISSUE_WAVE_STATE/leg-control" "$ISSUE_WAVE_STATE/leg-files")"
[ "$(git -C "$lco" for-each-ref --format='%(refname)' refs/fleet-leg)" = "refs/fleet-leg/$llive" ] && ok "...and a live far shell's ref kept" ||
  ko "the ref sweep: $(git -C "$lco" for-each-ref refs/fleet-leg)"
grep -q "control failed as required" <<<"$out" && ok "...and the leg ran its control as ever" || ko "the sweeping leg did not run its control: $out"
kill "$llive" 2>/dev/null; wait "$llive" 2>/dev/null
git -C "$lco" update-ref -d "refs/fleet-leg/$llive"; rm -f "$lyoung"
# ludics-lite#749: a run that leaves the worktree dirty says so, beside the HEAD-moved warning; the
# leg's status stays the runner's.
expect "a run that leaves the worktree dirty warns, its status the runner's" 0 "^EXECUTION LEG testbox: WARNING: $lwt has 1 uncommitted path(s) after the run (?? leftover;)" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" -- sh -c ': > leftover; exit 0'
[ "$(last_line)" = "execution-leg: exit: 0" ] && ok "...the sentinel still the runner's" || ko "last line: $(last_line)"
rm -f "$lwt/leftover"
expect "...a failed main run that leaves it dirty too, its control not run" 2 "WARNING: $lwt has 1 uncommitted path(s) after the run" -- \
  leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- sh -c ': > leftover; exit 2'
rm -f "$lwt/leftover"
expect "...and a clean run says nothing of it" 0 "execution-leg: exit: 0" -- leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
grep -q "uncommitted path" <<<"$out" && ko "a clean run warned of dirt: $out" || ok "...no warning"
# A directory git cannot open, left in the worktree, hides its paths from the clean check (ludics#2028), so no
# leg runs there again: the tree is set aside, that directory still in it, and the leg runs in a fresh one.
if [ "$(id -u)" = 0 ]; then echo "SKIP: root opens every directory (the unread worktree)"; else
  mkdir "$lwt/shut" && : > "$lwt/shut/new" && chmod 000 "$lwt/shut" || ko "could not shut a directory of the worktree (setup)"
  expect "a worktree git cannot read whole is not run in: the leg makes a fresh one" 0 \
    "^EXECUTION LEG testbox: created $lwt at $lb .* for request leg-a, worktree clean; observed_sha=$lb$" -- \
    leg --request leg-a --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
  lleft="${lwt%/*}/.fleet-leg-aside.${lwt##*/}.1"
  grep -q "^EXECUTION LEG testbox: --worktree $lwt cannot be read whole: UNREAD (git exit 0: warning: .*shut.*): set aside whole as " <<<"$out" &&
    ok "...saying why" || ko "no word of the tree set aside: $out"
  chmod 700 "$lleft/shut" && [ -e "$lleft/shut/new" ] && [ ! -e "$lwt/shut" ] && ok "...and keeps the first as it was" || ko "the unread tree was not kept"
fi
# ...and a record that names a checkout refuses a --worktree that is not it, lexically, as conclude
# --observed-from does, before anything is copied to the box.
jq -n --arg wt "$lwt" '{request_id:"leg-c", wave:"w", worker:"leg-c", transport:"subagent", issue:"o/r#749", purpose:"leg fixture", agent_host:"testbox",
  execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness", standing:true, checkout:$wt}' > "$TMP/leg-c.json"
setup_step "could not take the standing reservation leg-c (setup)" "${FWL[@]}" execution run "$TMP/leg-c.json"
n=$(marks)
expect "a leg under a record's checkout refuses another worktree, naming the recorded one" 1 \
  "^EXECUTION LEG REFUSED: --worktree '$TMP/leg wts/w 2' is not leg-c's recorded checkout '$lwt' on testbox (ludics-lite#749" -- \
  leg --request leg-c --rev claude/topic --checkout "$lco" --worktree "$TMP/leg wts/w 2" -- tools/check.sh
[ "$(marks)" = "$n" ] && [ ! -e "$TMP/leg wts/w 2" ] && ok "...nothing made or run" || ko "the refused leg made its worktree or ran"
expect "...and runs in its own, a trailing / dropped" 0 "execution-leg: exit: 0" -- \
  leg --request leg-c --rev claude/topic --checkout "$lco" --worktree "$lwt/" -- tools/check.sh
fixture_done leg-c
fixture_done leg-a; fixture_done leg-ot
unset LEG_MARK
}

section "execution leg (pins, files, slot plan)" && {
# `execution leg` in four parts, each with a reservation of its own, to keep each far under the
# section watchdog on a slow runner (#1649).
need_lease
leg_fixtures; leg_pins
lreq leg-p
setup_step "could not make the worktree (setup)" "${FWL[@]}" execution leg --request leg-p --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu -- true
# ludics-lite#766: a repository that commits .github/fleet-leg names how a runner pins its backend;
# a leg that may hold the GPU (no --cpu) and pins none is refused before the worktree moves.
n=$(marks); was=$(git -C "$lwt" rev-parse HEAD)
expect "a GPU leg whose runner pins no backend is refused, naming the pins the repository asks for" 1 \
  "EXECUTION LEG REFUSED testbox: this leg may hold the GPU (no --cpu), but its runner pins no backend, and .github/fleet-leg asks for one of: --expect-backend <backend>, env LEG_BACKEND=<backend>;" -- \
  leg --request leg-p --rev pinned --checkout "$lco" --worktree "$lwt" -- tools/check.sh
[ "$(marks)" = "$n" ] && [ "$(git -C "$lwt" rev-parse HEAD)" = "$was" ] && ok "...the worktree not moved, the runner not run" || ko "the unpinned leg moved the worktree or ran"
expect "...as is one whose pin follows the runner's --" 1 "its runner pins no backend" -- \
  leg --request leg-p --rev pinned --checkout "$lco" --worktree "$lwt" -- tools/check.sh -- --expect-backend cc
expect "a --cpu leg needs no pin" 0 "execution-leg: exit: 0" -- leg --request leg-p --rev pinned --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh
expect "a leg pinned by the runner's flag runs" 0 "runner argv: \\[--expect-backend\\] \\[cc\\]" -- \
  leg --request leg-p --rev pinned --checkout "$lco" --worktree "$lwt" -- tools/check.sh --expect-backend cc
expect "...or by its env assignment" 0 "execution-leg: exit: 0" -- leg --request leg-p --rev "$lpin" --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc tools/check.sh
expect "a .github/fleet-leg line the leg cannot read refuses even a --cpu leg" 1 "EXECUTION LEG REFUSED testbox: .github/fleet-leg line 1 is not one the fleet reads (pin-flagg --expect-backend)" -- \
  leg --request leg-p --rev badpin --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh
expect "...and so does one holding a NUL byte, which a shell variable would drop" 1 "EXECUTION LEG REFUSED testbox: .github/fleet-leg at [0-9a-f]* holds NUL bytes, which the fleet does not read; nothing ran$" -- \
  leg --request leg-p --rev nulpin --checkout "$lco" --worktree "$lwt" -- tools/check.sh
# ludics#936, THE GRAMMAR FLOOR: a file requiring a later grammar is refused on that floor, naming
# both versions and the refresh, never on the directive this caller cannot read; a met floor runs.
n=$(marks); was=$(git -C "$lwt" rev-parse HEAD)
expect "a .github/fleet-leg requiring a later grammar is refused on its floor, even a --cpu leg" 1 \
  "EXECUTION LEG REFUSED testbox: .github/fleet-leg requires grammar 99 (line 2), and the skills checkout that sent this leg or run reads fleet-leg grammar [1-9][0-9]*: refresh it (fleet-worker.sh refresh <its box>; .* (.github/fleet-leg at [0-9a-f]*); nothing ran$" -- \
  leg --request leg-p --rev floorpin --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh
[ "$(marks)" = "$n" ] && [ "$(git -C "$lwt" rev-parse HEAD)" = "$was" ] && ok "...the worktree not moved, the runner not run" || ko "the floored leg moved the worktree or ran"
expect "...and a floor this caller meets reads the file as before" 0 "runner argv: \\[--expect-backend\\] \\[cc\\]" -- \
  leg --request leg-p --rev floorok --checkout "$lco" --worktree "$lwt" -- tools/check.sh --expect-backend cc
# ludics#864: the forms the pin gate refused in wave-20261102, each now passing or refused naming
# the form that passes. A shell composite carries its pin as a leading env pin, never inside -c.
expect "a GPU leg whose runner is a bash -c composite is refused, naming the leading env pin and --file" 1 \
  "a pin inside a bash -c string is no word of the argv: lead with it, env LEG_BACKEND=<backend> bash -c '...', or keep that leading env pin and give the runner a list or script as a file, --file <local file> and the runner word {file}" -- \
  leg --request leg-p --rev pinned --checkout "$lco" --worktree "$lwt" -- bash -c 'tools/check.sh --expect-backend cc'
expect "...and the composite behind a leading env pin runs" 0 "runner argv: \\[--expect-backend\\] \\[cc\\]" -- \
  leg --request leg-p --rev pinned --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc bash -c 'tools/check.sh --expect-backend cc'
# --reads-no-config: a runner declared to read none of the project's configuration is asked no pin, said.
expect "a --reads-no-config leg is asked no pin, and says so" 0 "^EXECUTION LEG testbox: --reads-no-config: the runner is declared to read none of the project's configuration, so no backend pin was asked of it (.github/fleet-leg at $lpin); its result is no backend's evidence$" -- \
  leg --request leg-p --rev pinned --checkout "$lco" --worktree "$lwt" --reads-no-config -- tools/check.sh
[ "$(last_line)" = "execution-leg: exit: 0" ] && ok "...and runs the runner to its sentinel" || ko "the --reads-no-config leg did not run: $out"
# ludics#1262: stay on the request path, from worker JSON through dispatch to the assigned command.
jq -n '{wave:"w", worker:"leg-assign", transport:"subagent", agent_host:"testbox", repository:"o/r",
  purpose:"leg options fixture"}' > "$TMP/leg-assign-base.json"
lassign() { # <id> <JSON argv> <extra request fields>
  {
    printf '%s\n' EXECUTION_REQUEST
    jq -cn --arg id "$1" --argjson runner "$2" --argjson extra "$3" --arg clone "$lco" \
      --arg checkout "$TMP/$1" --arg rev "$lpin" '{request_id:$id, execution_host:"testbox",
        kind:"correctness", requested_revision:$rev, purpose:"leg options fixture", clone:$clone, checkout:$checkout, runner:$runner} + $extra'
    printf '%s\n' END_EXECUTION_REQUEST
  } > "$TMP/leg-assign-request.txt"
  "${FWL[@]}" execution assign "$TMP/leg-assign-base.json" "$TMP/leg-assign-request.txt"
}
lrun_assigned() {
  local assignment command
  assignment=$(lassign "$@") || return $?
  command=$(sed -n 's/^command: //p' <<<"$assignment")
  [ -n "$command" ] || return 1
  "${FWL_ENV[@]}" /bin/bash -c "$command"
}
lfinish_assigned() {
  if "$FW" execution list --active | jq -e --arg id "$1" 'any(.[]; .request_id == $id)' >/dev/null; then
    fixture_done "$1"
  fi
}
expect "a leg_options request runs with its own --reads-no-config and passes through the runner's --file" 0 \
  '^runner argv: \[--file\] \[runner input\]$' -- lrun_assigned leg-options \
  '["tools/check.sh","--file","runner input"]' '{"leg_options":["--reads-no-config"]}'
lfinish_assigned leg-options
expect "a misplaced --reads-no-config is refused at assignment with the corrected request fields" 2 \
  'runner contains --reads-no-config. .*"leg_options": \["--reads-no-config"\], "runner":' -- \
  lassign leg-misplaced '["tools/check.sh","--reads-no-config"]' '{}'
lfinish_assigned leg-misplaced
n=$(marks)
expect "an unpinned assigned runner is refused by the backend check" 1 'its runner pins no backend' -- \
  lrun_assigned leg-advice '["tools/check.sh"]' '{}'
pin_advice=$(sed -n 's/.*\({"leg_options":\["--reads-no-config"\]}\).*/\1/p' <<<"$out")
if [ -n "$pin_advice" ]; then
  if [ "$(marks)" = "$n" ] && grep -Fq 'the coordinator reconciles it to reserved' <<<"$out"; then
    printf '%s\n' '{"request_id":"leg-advice","state":"reserved","evidence":"backend-pin refusal before the runner started"}' \
      > "$TMP/leg-advice-reconcile.json"
    setup_step "could not reconcile the pin refusal" "${FWL[@]}" execution reconcile "$TMP/leg-advice-reconcile.json"
    expect "the backend-pin advice can be submitted and the reassigned leg runs" 0 '^execution-leg: exit: 0$' -- \
      lrun_assigned leg-advice '["tools/check.sh"]' "$pin_advice"
  else
    ko "the backend-pin refusal ran the runner or omitted recovery advice"
  fi
else
  ko "the backend-pin advice can be submitted and the reassigned leg runs: no leg_options in the refusal"
fi
lfinish_assigned leg-advice
expect "...but a .github/fleet-leg line it cannot read still refuses it" 1 "EXECUTION LEG REFUSED testbox: .github/fleet-leg line 1 is not one the fleet reads" -- \
  leg --request leg-p --rev badpin --checkout "$lco" --worktree "$lwt" --reads-no-config -- tools/check.sh
expect "execution hold takes --reads-no-config only with --worktree" 2 "execution hold: --reads-no-config goes with --worktree" -- \
  "${FWL[@]}" execution hold --request leg-p --reads-no-config -- true
# THE FILE: a local list shipped to the box, the runner's {file} word its copy's path there.
printf '@a/runtest-x\n@b/runtest-y\n' > "$TMP/leg targets.txt"
expect "a --file is shipped to the box and named by the runner's {file} word" 0 "^@b/runtest-y$" -- \
  leg --request leg-p --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu --file "$TMP/leg targets.txt" -- cat '{file}'
shipped=$(sed -n 's/^EXECUTION LEG testbox: --file shipped as \(.*\), the runner.s {file}$/\1/p' <<<"$out")
case "$shipped" in
  "$ISSUE_WAVE_STATE/leg-files/leg-p."*".leg_targets.txt")
    [ ! -e "$shipped" ] && ok "...in the box's state directory, removed once the leg ended" || ko "the shipped file was left: $shipped" ;;
  *) ko "the shipped copy is not under the state directory: ${shipped:-no line} -- $out" ;;
esac
expect "...a word only containing {file} is passed as given" 0 "runner argv: \\[--targets-file\\] \\[/.*/leg-files/[^]]*\\] \\[x{file}\\]" -- \
  leg --request leg-p --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu --file "$TMP/leg targets.txt" -- tools/check.sh --targets-file '{file}' 'x{file}'
n=$(marks)
expect "a --file with no {file} word in the runner is a usage error" 2 "execution leg: --file .* is shipped to the box for the runner word {file}, which the runner does not have" -- \
  leg --request leg-p --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu --file "$TMP/leg targets.txt" -- tools/check.sh
expect "...as is a {file} word with no --file" 2 "execution leg: the runner word {file} names the leg's --file <local file>, which was not given" -- \
  leg --request leg-p --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh --targets-file '{file}'
expect "...and a --file that is not a readable file" 2 "execution leg: --file $TMP/no such list is not a readable file" -- \
  leg --request leg-p --rev claude/topic --checkout "$lco" --worktree "$lwt" --cpu --file "$TMP/no such list" -- cat '{file}'
[ "$(marks)" = "$n" ] && [ -z "$(find "$ISSUE_WAVE_STATE/leg-files" -type f 2>/dev/null)" ] && ok "...each before anything was shipped or run" ||
  ko "a refused --file leg shipped or ran"
# THE SLOT PLAN: the project's slot-plan, asked by a leg that declares neither --cpu nor --gpu, makes
# the runs --cpu on `cpu`; anything else leaves the slot that may hold the GPU, said.
git -C "$lsrc" checkout -q -b planned pinned && printf 'slot-plan tools/plan.sh\n' >> "$lsrc/.github/fleet-leg" &&
  cat > "$lsrc/tools/plan.sh" <<'PLAN' &&
#!/usr/bin/env bash
printf 'plan argv:'; printf ' [%s]' "$@"; printf '\n'
printf 'plan slot: %s\n' "${FLEET_SLOT_HELD:-none}"
read -r box n _ <<<"${FLEET_SLOT_HELD:-none}" && printf 'plan batch: %s\n' "$(jq -c '.batch | [.request, .checkout, .cwd, .kind]' "$HOME/.local/state/fleet-execution-slots/$box/slot.$n")"
for a in "$@"; do last=$a; done
case $last in dirty) : > plan-left ;; shut) mkdir shut; : > shut/new; chmod 000 shut; last=cpu ;; fail) printf 'cpu\n'; exit 3 ;; slow) printf 'cpu\n'; sleep 40; last=cpu ;; esac
printf '%s\n\n' "$last"
PLAN
  chmod +x "$lsrc/tools/plan.sh" && git -C "$lsrc" add -A && git -C "$lsrc" commit -q -m planned && lplan=$(git -C "$lsrc" rev-parse HEAD) &&
  git -C "$lsrc" push -q "$lremote" planned && git -C "$lsrc" checkout -q main || ko "could not build the slot-plan fixture (setup)"
n=$(batches)
expect "a slot plan that says cpu makes the runs --cpu" 0 "^runner slot: testbox [2-4] 4 cpu$" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc tools/check.sh cpu
[ "$(batches)" = "$((n + 1))" ] && tail -n 1 "$LEG_BATCHES" | grep -Fq '"command":"env LEG_BACKEND=cc tools/check.sh cpu"' &&
  ok "...with one line in the batch log, the runner's, and none for the plan" || ko "batch log from line $n: $(tail -n 2 "$LEG_BATCHES")"
grep -qxF 'plan batch: [null,null,null,"cpu"]' <<<"$out" && ok "...the plan's slot not claiming to be the run (ludics#2055)" || ko "the plan's holder record: $out"
grep -q "^plan argv: \[env\] \[LEG_BACKEND=cc\] \[tools/check.sh\] \[cpu\]$" <<<"$out" && grep -q "^plan slot: testbox [2-4] 4 cpu$" <<<"$out" &&
  grep -q "^EXECUTION LEG testbox: slot plan tools/plan.sh (.github/fleet-leg at $lplan): cpu, so the runs take their slot --cpu$" <<<"$out" &&
  ok "...asked in the worktree with the runner's argv, under a --cpu slot of its own, and said" || ko "the plan was not asked as stated: $out"
expect "...one that says gpu leaves a slot that may hold the GPU" 0 "^runner slot: testbox [1-4] 4 gpu$" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc tools/check.sh gpu
grep -q "slot plan tools/plan.sh (.github/fleet-leg at $lplan): gpu, so the runs take a slot that may hold the GPU$" <<<"$out" && ok "...said" ||
  ko "the gpu plan was not said: $out"
expect "...as does one that exits nonzero, even after printing cpu, with a WARNING" 0 "^runner slot: testbox [1-4] 4 gpu$" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc tools/check.sh fail
grep -q "WARNING: slot plan tools/plan.sh (.github/fleet-leg at $lplan) named no kind (exit 3, last line: cpu; it prints cpu or gpu last)" <<<"$out" &&
  ok "...naming its exit" || ko "no warning for the failed plan: $out"
expect "...and one that names another word" 0 "named no kind (exit 0, last line: maybe;" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc tools/check.sh maybe
# The plan's bound (#1989): the leg's --deadline where it is under --short's own.
expect "...and one ended at its bound, after printing cpu, the bound the leg's smaller --deadline" 0 "^runner slot: testbox 1 4 gpu$" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" --deadline 8 -- env LEG_BACKEND=cc tools/check.sh slow
grep -q "the batch declared --short, which bounds a batch at [0-9]*s (its --deadline 8s)" <<<"$out" &&
  grep -q "WARNING: slot plan tools/plan.sh (.github/fleet-leg at $lplan) named no kind (exit 124, last line: cpu;" <<<"$out" &&
  ok "...said" || ko "the plan past its bound was not said: $out"
# Two of four slots GPU tokens, slot 3 the lane: an ordinary --cpu batch in slot 4 leaves the plan the lane.
rm -f "$TMP/plan-long" "$TMP/plan-long-go"
"${FWL_ENV[@]}" FLEET_BOX_GPU_TOKENS="testbox=2" "$FW" execution slot --cpu --wait 60 -- \
  sh -c 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.2; done' x "$TMP/plan-long" "$TMP/plan-long-go" > "$TMP/plan-long.out" 2>&1 &
long=$!
for _ in $(seq 100); do [ -e "$TMP/plan-long" ] && break; sleep 0.2; done
grep -q "slot 4 of 4" "$TMP/plan-long.out" || ko "the long CPU batch does not hold slot 4 (setup): $(cat "$TMP/plan-long.out")"
expect "a slot plan takes the short lane while a long CPU batch holds the one ordinary CPU slot" 0 "^plan slot: testbox 3 4 cpu$" -- \
  "${FWL_ENV[@]}" FLEET_BOX_GPU_TOKENS="testbox=2" "$FW" execution leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" --wait 0 -- \
  env LEG_BACKEND=cc tools/check.sh gpu
grep -q "^runner slot: testbox [12] 4 gpu$" <<<"$out" && ok "...and its runs a free GPU token" || ko "the planned leg's runs took no GPU token: $out"
touch "$TMP/plan-long-go"; wait "$long" || ko "the long CPU batch failed: $(cat "$TMP/plan-long.out")"
n=$(marks)
expect "a slot plan that leaves the worktree not clean refuses the leg" 1 "EXECUTION LEG REFUSED testbox: the slot plan tools/plan.sh left $lwt not clean at $lplan (?? plan-left;); nothing ran" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc tools/check.sh dirty
[ "$(marks)" = "$n" ] && ok "...the runner not run" || ko "the leg ran after a plan that dirtied the worktree"
rm -f "$lwt/plan-left"
if [ "$(id -u)" = 0 ]; then echo "SKIP: root opens every directory (the plan's unread worktree)"; else
  expect "a slot plan that leaves a directory git cannot open: the leg runs, its worktree UNREAD" 0 \
    "for request leg-p, worktree UNREAD (git exit 0: warning: .*shut.*); observed_sha=$lplan$" -- \
    leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" -- env LEG_BACKEND=cc tools/check.sh shut
  chmod 700 "$lwt/shut" && rm -f "$lwt/shut/new" && rmdir "$lwt/shut" || ko "could not remove the plan's shut directory"
fi
expect "a leg that declares --gpu asks no slot plan" 0 "^runner slot: testbox [1-4] 4 gpu$" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" --gpu -- env LEG_BACKEND=cc tools/check.sh cpu
grep -q "^plan argv" <<<"$out" && ko "the --gpu leg asked the plan: $out" || ok "...its plan unasked"
expect "...nor does a --cpu one" 0 "^runner slot: testbox [2-4] 4 cpu$" -- \
  leg --request leg-p --rev planned --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh gpu
grep -q "^plan argv" <<<"$out" && ko "the --cpu leg asked the plan: $out" || ok "...its plan unasked"
fixture_done leg-p
unset LEG_MARK
}

section "execution leg (reports, owed record, failing lines)" && {
need_lease
leg_fixtures; leg_pins
lreq leg-e
# THE RUN REPORT (ludics#829): the project's run-report, after each run that started, comes back
# on the leg's stderr between its two lines, before the status line; its own status is only said.
git -C "$lsrc" checkout -q -b reported pinned && printf 'run-report tools/report.sh\n' >> "$lsrc/.github/fleet-leg" &&
  cat > "$lsrc/tools/report.sh" <<'REPORT' &&
#!/usr/bin/env bash
printf 'report argv:'; printf ' [%s]' "$@"; printf '\n'
printf 'report slot: %s\n' "${FLEET_SLOT_HELD:-none}"
printf 'report stderr: (not part of the golden) %s\n' "$([ -e broken ] && echo patched || echo clean)" >&2
for a in "$@"; do last=$a; done
case $last in
  bound)
    printf 'report run file: [%s]\n' "${FLEET_LEG_RUN_RECORD-unset}"
    if cmp -s "$LEG_REPORT_RECEIPT" <(printf '%s\n' "${FLEET_LEG_RUN_RECORD-unset}"); then echo "report: this leg's record"
    else echo "report: not this leg's record"; fi
    [ ! -f "${FLEET_LEG_RUN_RECORD:-}" ] || sed 's/^/report run file line: /' "$FLEET_LEG_RUN_RECORD" ;;
  long) i=0; while [ "$i" -lt 250 ]; do i=$((i + 1)); printf 'report line %s\n' "$i"; done ;; fail) exit 3 ;; esac
exit 0
REPORT
  chmod +x "$lsrc/tools/report.sh" && git -C "$lsrc" add -A && git -C "$lsrc" commit -q -m reported && lrep=$(git -C "$lsrc" rev-parse HEAD) &&
  git -C "$lsrc" push -q "$lremote" reported && git -C "$lsrc" checkout -q main || ko "could not build the run-report fixture (setup)"
expect "a project's run report comes back after the main run, before the status line" 0 \
  "^EXECUTION LEG testbox: run report tools/report.sh after the main run (exit 0), report exit 0, 3 line(s):$" -- \
  leg --request leg-e --rev reported --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh quick
rep=$(sed -n '/run report tools\/report.sh after the main run/,/end of the run report (main run)$/p' <<<"$out")
grep -q "^report argv: \[tools/check.sh\] \[quick\]$" <<<"$rep" && grep -q "^report slot: testbox [2-4] 4 cpu$" <<<"$rep" &&
  grep -q "^report stderr: (not part of the golden) clean$" <<<"$rep" && [ "$(last_line)" = "execution-leg: exit: 0" ] &&
  ok "...its stdout and stderr, asked with the runner's argv in a --cpu nested slot" || ko "the report did not come back as stated: $out"
expect "...after the control run too, before its revert, the control's status unchanged" 0 \
  "^EXECUTION LEG testbox: run report tools/report.sh after the control run (exit 4), report exit 0, 3 line(s):$" -- \
  leg --request leg-e --rev reported --checkout "$lco" --worktree "$lwt" --cpu --control "$TMP/break.patch" -- tools/check.sh
grep -q "^report stderr: (not part of the golden) patched$" <<<"$out" && grep -q "control failed as required (exit 4), patch reverted" <<<"$out" &&
  ok "...the patched worktree's" || ko "the control's report was not the patched run's: $out"
expect "...only its last 200 lines, saying how many it had" 0 "report exit 0, the last 200 of its 253 lines:$" -- \
  leg --request leg-e --rev reported --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh long
grep -q "^report line 250$" <<<"$out" && grep -q "^report line 51$" <<<"$out" && ! grep -q "^report line 50$" <<<"$out" &&
  ok "...its tail" || ko "the long report was not cut to its tail: $out"
expect "...and a report that fails changes no verdict" 0 "after the main run (exit 0), report exit 3, 3 line(s):$" -- \
  leg --request leg-e --rev reported --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh fail
[ "$(last_line)" = "execution-leg: exit: 0" ] && ok "...the runner's status stands" || ko "a failed report changed the status: $out"
expect "a runner that never started gets no report" 1 "EXECUTION LEG REFUSED testbox: the runner is not an executable command" -- \
  leg --request leg-e --rev reported --checkout "$lco" --worktree "$lwt" --cpu -- tools/no-such-runner.sh
grep -q "run report" <<<"$out" && ko "a report ran for a runner that never started: $out" || ok "...none asked"
# Which leg a report is about (#1768): the main run's report gets the run file path its runner got,
# with no owed-record configured, so a record another leg left at this commit is told from this one's.
export LEG_REPORT_RECEIPT="$TMP/report receipt"
mkdir -p "$TMP/report tmp"
FLEET_LEG_RUN_RECORD=/stale FLEET_LEG_RECEIPT_LINK=/stale FLEET_LEG_RECEIPT_DIR=/stale TMPDIR="$TMP/report tmp" \
  expect "the main run's report gets the run file path its runner got" 0 "^report: this leg's record$" -- \
  leg --request leg-e --rev reported --checkout "$lco" --worktree "$lwt" --cpu --control "$TMP/break.patch" -- bash -c '
    if [ -e broken ]; then [ -z "${FLEET_LEG_RUN_RECORD+x}${FLEET_LEG_RECEIPT_LINK+x}${FLEET_LEG_RECEIPT_DIR+x}" ] || exit 0
    else
      [ -z "${FLEET_LEG_RECEIPT_LINK+x}${FLEET_LEG_RECEIPT_DIR+x}" ] || exit 1
      printf "%s\n" "${FLEET_LEG_RUN_RECORD:?}" > "$LEG_REPORT_RECEIPT" || exit 1
    fi
    exec tools/check.sh' report-runner bound
rep=$(sed -n '/run report tools\/report.sh after the main run/,/end of the run report (main run)$/p' <<<"$out")
crep=$(sed -n '/run report tools\/report.sh after the control run/,/end of the run report (control run)$/p' <<<"$out")
lfile=$(cat "$LEG_REPORT_RECEIPT")
case $lfile in */"report tmp"/fleet-leg-run.*/record) ok "...an absolute path in the leg's own directory" ;; *) ko "an unexpected run file path: $lfile" ;; esac
grep -qxF "report run file: [$lfile]" <<<"$rep" && grep -qx "report run file line: request=leg-e" <<<"$rep" &&
  grep -qx "report run file line: observed_sha=$lrep" <<<"$rep" && ok "...whose file is there, naming the request and the commit" || ko "the report's run file is not as stated: $out"
grep -qxF "report run file: [unset]" <<<"$crep" && grep -qx "report: not this leg's record" <<<"$crep" &&
  grep -q 'control failed as required (exit 4), patch reverted' <<<"$out" && ok "...the control's runner and report have it unset" || ko "the control got a run file: $out"
[ -z "$(ls -A "$TMP/report tmp")" ] && ok "...and the leg removes it" || ko "the leg left its run file: $(ls -A "$TMP/report tmp")"
# The same TMPDIR, so only the invocation differs; this runner keeps its path apart from the record.
LEG_RUNNER_PATH="$TMP/report runner path" TMPDIR="$TMP/report tmp" \
  expect "a record an earlier leg left at the same commit is told from this leg's, after a failed run too" 4 "^report: not this leg's record$" -- \
  leg --request leg-e --rev reported --checkout "$lco" --worktree "$lwt" --cpu -- bash -c '
    printf "%s\n" "${FLEET_LEG_RUN_RECORD:?}" > "$LEG_RUNNER_PATH"; exit 4' report-runner bound
lfile2=$(cat "$TMP/report runner path")
[ -n "$lfile2" ] && [ "$lfile2" != "$lfile" ] && grep -qxF "report run file: [$lfile2]" <<<"$out" &&
  ok "...by its own runner's run file path" || ko "the report's run file is not this runner's ($lfile2, after $lfile): $out"
# THE OWED RECORD (#1219): use an on-box receipt to verify that the runner and hook see the same
# invocation. The hook announces every invocation, even when its own checks fail.
export LEG_OWED_RECEIPT="$TMP/owed receipt"
mkdir -p "$TMP/owed tmp"
git -C "$lsrc" checkout -q -b owed reported && printf '%s\n' 'owed-record tools/owed.sh' >> "$lsrc/.github/fleet-leg" &&
  cat > "$lsrc/tools/owed.sh" <<'OWED' &&
#!/usr/bin/env bash
printf '%s\n' 'owed fixture invoked'
receipt="$LEG_OWED_RECEIPT"
if [ -n "${LEG_OWED_PRIVATE:-}" ]; then
  [ "${FLEET_LEG_RECEIPT_DIR:-}" = "$LEG_OWED_PRIVATE" ] && [ -z "${FLEET_LEG_RECEIPT_LINK+x}" ] || exit 93
  receipt="$FLEET_LEG_RECEIPT_DIR/run-record"
else
  [ -z "${FLEET_LEG_RECEIPT_DIR+x}" ] || exit 93
fi
[ "$#" -eq 3 ] && cmp -s "$receipt" <(printf '%s\n' "$1") &&
  [ -f "$1" ] && [ "$3" = "$(git rev-parse HEAD)" ] && [ ! -e broken ] || exit 91
[ "${LEG_OWED_REMOVE:-0}" != 1 ] || rm "$1" || exit 92
printf 'owed fixture published %s %s\n' "$2" "$3"
exit "${LEG_OWED_EXIT:-0}"
OWED
  chmod +x "$lsrc/tools/owed.sh" && git -C "$lsrc" add -A && git -C "$lsrc" commit -q -m owed &&
  lowed=$(git -C "$lsrc" rev-parse HEAD) &&
  git -C "$lsrc" checkout -q -b owed-bad && printf '%s\n' 'owed-record ../outside' > "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" commit -q -am owed-bad &&
  git -C "$lsrc" checkout -q -b owed-missing reported &&
  printf '%s\n' 'owed-record tools/absent.sh' >> "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" commit -q -am owed-missing && git -C "$lsrc" push -q "$lremote" owed owed-bad owed-missing &&
  git -C "$lsrc" checkout -q main || ko "could not build the owed-record fixture (setup)"
owed_leg() {
  "${FWL[@]}" execution leg --request leg-e --rev owed --checkout "$lco" --worktree "$lwt" --cpu "$@"
}
no_owed_hook() {
  if grep -q '^owed fixture invoked$' <<<"$out"; then ko "the owed-record hook was called: $out"
  else ok "...the owed-record hook was skipped"; fi
}
no_owed_state() {
  local states=("$TMP/owed tmp"/fleet-leg-run.*)
  [ "${#states[@]}" -eq 1 ] && [ ! -e "${states[0]}" ] && [ ! -L "${states[0]}" ] &&
    ok "...the leg removed its owed-record temporary state" || ko "owed-record temporary state was not cleaned: $out"
}
TMPDIR="$TMP/owed tmp" LEG_OWED_REMOVE=1 FLEET_LEG_RUN_RECORD=/stale FLEET_LEG_RECEIPT_LINK=/stale FLEET_LEG_RECEIPT_DIR=/stale \
  expect "a clean main pass gives the owed-record hook the on-box record, request and observed SHA" 0 \
  "^owed fixture published leg-e $lowed$" -- owed_leg --control "$TMP/break.patch" -- bash -c '
    if [ -e broken ]; then
      [ -z "${FLEET_LEG_RUN_RECORD+x}${FLEET_LEG_RECEIPT_LINK+x}${FLEET_LEG_RECEIPT_DIR+x}" ] || exit 0
    else
      printf "%s\n" "${FLEET_LEG_RUN_RECORD:?}" > "$LEG_OWED_RECEIPT" || exit 1
    fi
    exec tools/check.sh'
[ "$(grep -c '^owed fixture invoked$' <<<"$out")" = 1 ] && [ "$(last_line)" = "execution-leg: exit: 0" ] &&
  grep -q 'control failed as required (exit 4), patch reverted' <<<"$out" &&
  ok "...once, with the control still running after the hook removed its record" || ko "unexpected hook count or control status: $out"
LEG_OWED_EXIT=9 expect "an owed-record hook failure warns and keeps the main verdict" 0 'WARNING: owed-record tools/owed\.sh failed (exit 9)$' -- \
  owed_leg -- bash -c 'printf "%s\n" "${FLEET_LEG_RUN_RECORD:?}" > "$LEG_OWED_RECEIPT"'
[ -s "$LEG_OWED_RECEIPT" ] && [ ! -e "$(cat "$LEG_OWED_RECEIPT")" ] &&
  ok "...the leg removed the hook's run record at cleanup" || ko "the run record was not cleaned: $out"
private_owed_leg() {
  local mode="$1"
  TMPDIR="$TMP/owed tmp" LEG_OWED_PRIVATE="$TMP/private receipt state/run-1" owed_leg -- bash -c '
    # Only the wrapper knows the runner state root.
    export OCANNL_TOOL_TEST_RUNS="$1"
    run_dir="$OCANNL_TOOL_TEST_RUNS/run-1"
    if [ "$2" != stale ]; then
      mkdir -p "$run_dir" &&
        printf "%s\n" "${FLEET_LEG_RUN_RECORD:?}" > "$run_dir/run-record" || exit 1
    fi
    # An older caller still runs the wrapper, but cannot deliver its private receipt.
    if [ -n "${FLEET_LEG_RECEIPT_LINK:-}" ]; then
      ln -s "$run_dir" "$FLEET_LEG_RECEIPT_LINK" || exit 1
    fi
    if [ "$2" = fail ]; then
      [ -L "${FLEET_LEG_RECEIPT_LINK:-}" ] || exit 1
      exit 7
    fi
  ' receipt-wrapper "$TMP/private receipt state" "$mode"
}
expect "the owed-record hook sees a receipt in the wrapper's private state" 0 "^owed fixture published leg-e $lowed$" -- \
  private_owed_leg fresh
expect "a pointed-to receipt of a previous leg with the same request and SHA is rejected" 0 'WARNING: owed-record tools/owed\.sh failed (exit 91)$' -- \
  private_owed_leg stale
grep -q '^owed fixture published' <<<"$out" && ko "the stale receipt was published: $out" || ok "...nothing published"
expect "a failed leg that registered a private receipt keeps its verdict" 7 '^execution-leg: exit: 7$' -- \
  private_owed_leg fail
no_owed_hook
no_owed_state
[ -s "$TMP/private receipt state/run-1/run-record" ] &&
  ok "...the runner-owned receipt remains" || ko "the runner-owned receipt was lost: $out"
TMPDIR="$TMP/owed tmp" expect "a directory at the pointer path skips publication and is cleaned up" 0 \
  'skipped: receipt pointer is not a symlink$' -- \
  owed_leg -- bash -c 'mkdir "${FLEET_LEG_RECEIPT_LINK:?}"'
no_owed_hook
no_owed_state
TMPDIR="$TMP/owed tmp" expect "a relative receipt pointer skips publication with a malformed-target diagnostic" 0 \
  'skipped: receipt pointer target relative is malformed (must be an absolute path)$' -- \
  owed_leg -- bash -c 'ln -s relative "${FLEET_LEG_RECEIPT_LINK:?}"'
no_owed_hook
no_owed_state
TMPDIR="$TMP/owed tmp" expect "a dangling receipt pointer skips publication with a missing-target diagnostic" 0 \
  'skipped: receipt pointer target .* is missing or inaccessible (dangling symlink: .*)$' -- \
  owed_leg -- bash -c 'ln -s "$1" "${FLEET_LEG_RECEIPT_LINK:?}"' x "$TMP/no-such-receipt-dir"
no_owed_hook
no_owed_state
printf '%s\n' not-a-dir > "$TMP/owed-target-file"
TMPDIR="$TMP/owed tmp" expect "a receipt pointer to a regular file skips publication with a non-directory diagnostic" 0 \
  'skipped: receipt pointer target .* is not a directory$' -- \
  owed_leg -- bash -c 'ln -s "$1" "${FLEET_LEG_RECEIPT_LINK:?}"' x "$TMP/owed-target-file"
no_owed_hook
no_owed_state
ln -sfn "$TMP/owed-target-file/child" "$TMP/owed-enotdir-alias"
TMPDIR="$TMP/owed tmp" expect "a receipt pointer to a symlink with a non-directory component skips publication as not a directory" 0 \
  'skipped: receipt pointer target .* is not a directory$' -- \
  owed_leg -- bash -c 'ln -s "$1" "${FLEET_LEG_RECEIPT_LINK:?}"' x "$TMP/owed-enotdir-alias"
no_owed_hook
no_owed_state
mv "$TMP/dispatcher/scripts/py" "$TMP/dispatcher/scripts/py.real"
cat > "$TMP/dispatcher/scripts/py" <<'PYWRAP'
#!/bin/sh
if [ "$1" = -c ]; then
  case "$2" in
    *"receipt pointer lookup failed"*)
      case "${LEG_INJECT_RECEIPT_ERR:-}" in
        readlink)
          exec "$(dirname "$0")/py.real" -c 'import errno, os, sys
orig = os.readlink
def fail(p, *a, **kw):
    raise OSError(errno.EACCES, "Permission denied", p)
os.readlink = fail
code = sys.argv[1]
sys.argv = ["-c", *sys.argv[2:]]
exec(compile(code, "<receipt-link>", "exec"), {"__name__": "__main__"})' "$2" "$3"
          ;;
        eio)
          exec "$(dirname "$0")/py.real" -c 'import errno, os, sys
orig = os.lstat
def fail(p, *a, **kw):
    raise OSError(errno.EIO, "Input/output error", p)
os.lstat = fail
code = sys.argv[1]
sys.argv = ["-c", *sys.argv[2:]]
exec(compile(code, "<receipt-link>", "exec"), {"__name__": "__main__"})' "$2" "$3"
          ;;
      esac
      ;;
  esac
fi
exec "$(dirname "$0")/py.real" "$@"
PYWRAP
chmod +x "$TMP/dispatcher/scripts/py"
LEG_INJECT_RECEIPT_ERR=readlink TMPDIR="$TMP/owed tmp" expect "an unreadable receipt pointer skips publication with a readlink diagnostic" 0 \
  'skipped: receipt pointer is unreadable (readlink failed: Permission denied)$' -- \
  owed_leg -- bash -c 'ln -s "$1" "${FLEET_LEG_RECEIPT_LINK:?}"' x "$TMP/private receipt state/run-1"
no_owed_hook
no_owed_state
LEG_INJECT_RECEIPT_ERR=eio TMPDIR="$TMP/owed tmp" expect "an lstat EIO on the receipt pointer skips publication instead of calling the hook" 0 \
  'skipped: receipt pointer lookup failed (Input/output error)$' -- \
  owed_leg -- true
no_owed_hook
no_owed_state
mv "$TMP/dispatcher/scripts/py.real" "$TMP/dispatcher/scripts/py"
expect "a missing owed-record executable warns and keeps the main verdict" 0 'WARNING: owed-record tools/absent\.sh failed (exit 127)$' -- \
  leg --request leg-e --rev owed-missing --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh
[ "$(last_line)" = "execution-leg: exit: 0" ] && ok "...with the main verdict's sentinel" || ko "unexpected status: $out"
FLEET_LEG_RUN_RECORD=/stale FLEET_LEG_RECEIPT_LINK=/stale FLEET_LEG_RECEIPT_DIR=/stale \
  expect "a leg without record hooks clears a parent's record and receipt paths" 0 '^execution-leg: exit: 0$' -- \
  leg --request leg-e --rev main --checkout "$lco" --worktree "$lwt" --cpu -- bash -c '
    [ -z "${FLEET_LEG_RUN_RECORD+x}${FLEET_LEG_RECEIPT_LINK+x}${FLEET_LEG_RECEIPT_DIR+x}" ]'
expect "a failed main run keeps its verdict with an owed-record hook configured" 7 '^execution-leg: exit: 7$' -- \
  owed_leg -- bash -c 'exit 7'
no_owed_hook
expect "a timed-out main run keeps its verdict with an owed-record hook configured" 124 '^execution-leg: exit: 124$' -- \
  owed_leg --deadline 1 -- sleep 20
no_owed_hook
expect "a main run that leaves dirt still warns" 0 'uncommitted path(s) after the run' -- \
  owed_leg -- bash -c ': > stray'
no_owed_hook
[ ! -e "$lwt/stray" ] || rm "$lwt/stray"
expect "a main run that moves HEAD still warns" 0 'WARNING: HEAD .* (the runner moved it)$' -- \
  owed_leg -- git commit -q --allow-empty -m moved
no_owed_hook
n=$(marks)
expect "a malformed owed-record line refuses the leg before the runner starts" 1 'line 1 is not one the fleet reads (owed-record \.\./outside)' -- \
  leg --request leg-e --rev owed-bad --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh
[ "$(marks)" = "$n" ] && ok "...the runner was skipped" || ko "the refused leg ran its runner: $out"
no_owed_hook
# THE FAILING LINES (ludics#1040): a failed run's fail-lines output comes back, bounded, after the
# run report; a passing run, and a project that declares none, copy nothing.
git -C "$lsrc" checkout -q -b failing-only pinned &&
  printf '%s\n' 'fail-lines printf "fail-lines record: [%s]\n" "${FLEET_LEG_RUN_RECORD-unset}"' >> "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" commit -q -am failing-only && git -C "$lsrc" push -q "$lremote" failing-only || ko "could not build the fail-lines-only fixture (setup)"
FLEET_LEG_RUN_RECORD=/stale TMPDIR="$TMP/report tmp" \
  expect "fail-lines alone gets the failed main runner's own run file" 4 '^fail-lines record: \[/' -- \
  leg --request leg-e --rev failing-only --checkout "$lco" --worktree "$lwt" --cpu -- bash -c '
    printf "%s\n" "${FLEET_LEG_RUN_RECORD:?}" > "$LEG_REPORT_RECEIPT"; exit 4'
lfile=$(cat "$LEG_REPORT_RECEIPT")
case $lfile in */"report tmp"/fleet-leg-run.*/record) grep -qxF "fail-lines record: [$lfile]" <<<"$out" &&
  [ ! -e "$lfile" ] && ok "...the very same path, cleaned up afterwards" || ko "fail-lines record mismatch or leak: $lfile: $out" ;;
  *) ko "unexpected fail-lines run file: $lfile" ;; esac
git -C "$lsrc" checkout -q -b failing reported &&
  printf '%s\n' 'fail-lines  grep -E '\''FAIL:|: false'\'' claims.log;  for a in "$@"; do l=$a; done; [ "$l" != long ] || { i=0; while [ $i -lt 150 ]; do i=$((i + 1)); echo "FAIL: extra $i"; done; }  ' \
    >> "$lsrc/.github/fleet-leg" && printf 'ok: true\nFAIL: claim one\nnoise\nsum: false\n' > "$lsrc/claims.log" &&
  git -C "$lsrc" add -A && git -C "$lsrc" commit -q -m failing &&
  git -C "$lsrc" checkout -q -b failing-red && printf '1\n' > "$lsrc/verdict" && git -C "$lsrc" commit -q -am failing-red &&
  git -C "$lsrc" push -q "$lremote" failing failing-red && git -C "$lsrc" checkout -q main || ko "could not build the fail-lines fixture (setup)"
expect "a failed run's declared failing lines come back after its run report, before the status line" 1 \
  "^EXECUTION LEG testbox: failing lines (fail-lines in .github/fleet-leg) after the main run (exit 1), their command exit 0, 2 line(s):$" -- \
  leg --request leg-e --rev failing-red --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh quick
fl=$(sed -n '/failing lines (fail-lines in .github\/fleet-leg) after the main run/,/end of the failing lines (main run)$/p' <<<"$out")
[ "$(sed -n '2,$p' <<<"$fl")" = "$(printf '%s\n' 'FAIL: claim one' 'sum: false' 'EXECUTION LEG testbox: end of the failing lines (main run)')" ] &&
  [ "$(grep -n 'end of the run report (main run)$' <<<"$out" | cut -d: -f1)" -lt "$(grep -n 'failing lines (fail-lines' <<<"$out" | cut -d: -f1)" ] &&
  [ "$(last_line)" = "execution-leg: exit: 1" ] &&
  ok "...the matching lines only, the run's status unchanged" || ko "the failing lines did not come back as stated: $out"
expect "...bounded to 100 lines, saying it cut them" 1 \
  "their command exit 0, TRUNCATED to the first 100 of its 152 line(s), [0-9]* of its [0-9]* bytes:$" -- \
  leg --request leg-e --rev failing-red --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh long
grep -q "^FAIL: extra 98$" <<<"$out" && ! grep -q "^FAIL: extra 99$" <<<"$out" &&
  grep -q "^EXECUTION LEG testbox: end of the failing lines (main run; TRUNCATED: [0-9]* byte(s) not copied)$" <<<"$out" &&
  ok "...its head" || ko "the long copy was not cut to its first 100 lines: $out"
expect "a passing run copies no failing lines" 0 "^EXECUTION LEG testbox: runner exit 0 at " -- \
  leg --request leg-e --rev failing --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh quick
grep -q "failing lines" <<<"$out" && ko "a passing run copied failing lines: $out" || ok "...none copied"
expect "a control that fails as required copies its failing lines, before its revert" 0 \
  "after the control run (exit 4), their command exit 0, 2 line(s):$" -- \
  leg --request leg-e --rev failing --checkout "$lco" --worktree "$lwt" --cpu --control "$TMP/break.patch" -- tools/check.sh
! grep -q "failing lines (fail-lines in .github/fleet-leg) after the main run" <<<"$out" &&
  grep -q "control failed as required (exit 4), patch reverted" <<<"$out" &&
  ok "...the passing main run's none, the control's verdict unchanged" || ko "the control's failing lines were not as stated: $out"
expect "a project that declares no fail-lines copies nothing from a failed run" 1 "^EXECUTION LEG testbox: runner exit 1 at " -- \
  leg --request leg-e --rev red --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh
grep -q "failing lines" <<<"$out" && ko "an undeclared project copied failing lines: $out" || ok "...as before"
fixture_done leg-e
unset LEG_MARK
}

section "execution leg (under bg-run, over ssh, stops, holds)" && {
need_lease
leg_fixtures
lreq leg-d; lreq leg-o other
# A leg blocked under bg-run concludes from its directory: the leg's sentinel wins over the
# control run's, which a runner prints last otherwise.
lbg=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" new "$TMP/leg runs") || ko "could not allocate a bg-run directory (setup)"
bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" start "$lbg" -- "${FWL[@]}" execution leg --request leg-d --rev claude/topic \
  --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- tools/check.sh >/dev/null 2>&1
expect "a controlled leg under bg-run concludes pass from its directory" 0 '"verdict": "pass"' -- \
  "${FWL[@]}" execution conclude --from-bg-run "$lbg" --request leg-d --sha "$(sed -n 's/.*; observed_sha=//p' "$lbg/log")"
grep -Fq "runner sentinel 'execution-leg: exit: 0'" <<<"$out" && grep -Fq "\"observed_sha\": \"$lb\"" <<<"$out" &&
  ok "...reading the leg's sentinel, at the observed_sha it printed" || ko "the conclusion read another sentinel or SHA: $out"
# ludics#1063, THE RUN'S REQUEST: the leg, the directory's own command, wrote its request there, and
# the conclusion is bound by it; read for another request (on the one box, --box) it is refused.
[ "$(cat "$lbg/request" 2>/dev/null)" = leg-d ] && [ -z "$(find "$lbg" -name '.request.*')" ] &&
  ok "...the leg having written its request into the directory" || ko "the leg's directory names no request: $(ls -A "$lbg")"
grep -Fq "its request file binds $lbg on testbox to leg-d" <<<"$out" && ok "...which binds the conclusion" || ko "the conclusion is not bound: $out"
lreq leg-1063
expect "the directory read for another request is refused, naming both" 1 \
  "^FROM-BG-RUN REFUSED: '$lbg' on testbox is request leg-d's run (its request file names it), not leg-1063's; nothing concluded$" -- \
  "${FWL[@]}" execution conclude --from-bg-run "$lbg" --request leg-1063 --sha "$lb" --box testbox
fixture_done leg-1063
# A leg that is not the directory's own command (its BG_RUN_DIR inherited, its pid not the cpid) writes nothing.
lneg=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" new "$TMP/leg runs") &&
  bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" start "$lneg" -- true || ko "could not stage a finished bg-run directory (setup)"
expect "a leg that inherited another run's BG_RUN_DIR runs as before" 1 "EXECUTION LEG REFUSED: unknown request_id leg-zz" -- \
  env BG_RUN_DIR="$lneg" "${FWL[@]}" execution leg --request leg-zz --rev main --checkout "$lco" --worktree "$lwt" -- tools/check.sh
[ ! -e "$lneg/request" ] && ok "...writing no request into it" || ko "a leg wrote into a directory it is not the command of"
# Over ssh (the shim runs "other" here): every runner word crosses the remote shell intact.
expect "a leg over ssh passes the runner's words through the remote shell untouched" 0 "runner argv: \\[a b\\] \\['q'\\] \\[\$HOME\\] \\[;\\]" -- \
  env SHIM_SSH_LOCAL=other "${FWL[@]}" execution leg --request leg-o --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh "a b" "'q'" '$HOME' ';'
grep -q "^EXECUTION LEG other: refreshed $lwt at $lb" <<<"$out" && ok "...on the reserved box" || ko "not run as other: $out"
expect "a box that does not answer is UNREACHABLE (exit 4), not a runner's status" 4 "^EXECUTION LEG UNREACHABLE other: ssh failed or the connection dropped" -- \
  leg --request leg-o --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
# ludics#1530, THE UNREACHED LEG. Two legs under leg-o's one dispatch: the first above was released and
# ran; a second whose box never acknowledged leaves its receipt, and still cannot conclude the request.
lunr=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" new "$TMP/leg runs") || ko "could not allocate a bg-run directory (setup)"
bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" start "$lunr" -- "${FWL[@]}" execution leg --request leg-o --rev claude/topic \
  --checkout "$lco" --worktree "$lwt" -- tools/check.sh >/dev/null 2>&1
[ "$(cat "$lunr/rc" 2>/dev/null)" = 4 ] && [ "$(cat "$lunr/unsent" 2>/dev/null)" = "v1 leg-o other ack" ] &&
  ok "a leg whose box never acknowledged exits 4 and leaves its receipt" || ko "no exit 4 and receipt: $(ls -A "$lunr"; cat "$lunr/log")"
expect "...but a request another leg was released for is not concluded off it" 1 \
  "^UNREACHED-LEG REFUSED: a leg of leg-o was released to its box at .*: its body was sent, so a runner may have started; nothing concluded$" -- \
  "${FWL[@]}" execution conclude --unreached-leg "$lunr" --request leg-o --box testbox
# Its control: a request with a single leg, which no box acknowledged, is concluded -- and the far
# shell that starts late, given every byte that leg sent, runs nothing.
lreq leg-u other
lmute="$TMP/leg-mute"; lmarks=$(marks)
lub=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" new "$TMP/leg runs") || ko "could not allocate a bg-run directory (setup)"
bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" start "$lub" -- env SHIM_SSH_MUTE=other SHIM_SSH_CAPTURE="$lmute" \
  "${FWL[@]}" execution leg --request leg-u --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh >/dev/null 2>&1
grep -q "^EXECUTION LEG UNREACHABLE other: ssh failed or the connection dropped before the far shell acknowledged its start; nothing that runs was sent to it, so nothing ran$" "$lub/log" &&
  [ "$(cat "$lub/unsent" 2>/dev/null)" = "v1 leg-u other ack" ] && ok "a single leg no box acknowledged says nothing ran, with its receipt" ||
  ko "no pre-release line and receipt: $(cat "$lub/log")"
expect "...unnamed, the execution host that does not answer names the --box retry" 4 "--unreached-leg '$lub' --request leg-u --box <box>" -- \
  "${FWL[@]}" execution conclude --unreached-leg "$lub" --request leg-u
expect "...and from the box that holds the run it concludes not-launched" 0 '"verdict": "not-launched"' -- \
  "${FWL[@]}" execution conclude --unreached-leg "$lub" --request leg-u --box testbox
grep -Fq "\"log\": \"testbox:$lub/log\"" <<<"$out" && ok "...its log the run's on testbox" || ko "another log: $out"
expect "...the identical retry gets the landed payload" 0 '"verdict": "not-launched"' -- \
  "${FWL[@]}" execution conclude --unreached-leg "$lub/" --request leg-u --box testbox
expect "...another run is refused" 1 "UNREACHED-LEG REFUSED: leg-u is concluded, not launching" -- \
  "${FWL[@]}" execution conclude --unreached-leg "$lunr" --request leg-u --box testbox
for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$lmute.argv" ] && break; sleep 0.2; done
late=$(bash -c "$(cat "$lmute.argv")" < "$lmute" 2>&1)
[ "$(grep -c '' "$lmute")" = 1 ] && grep -Eq '^execution-leg [0-9a-f]{16}: far: [0-9]+$' <<<"$late" && [ "$(grep -c '' <<<"$late")" = 1 ] &&
  [ "$(marks)" = "$lmarks" ] && ok "...and the late far shell, given all it was sent, prints its pid and runs nothing" ||
  ko "the late far shell got or ran more: $(cat "$lmute") -- $late"
# ludics-lite#632: the box's own env.sh names another roster, anchor, registry and slot spec. The
# leg's slot there runs under the coordinator's: its roster has the box, its spec four slots, and
# its registry is the one the leg's own record is in. Read with the box's, the slot would refuse.
cat > "$TMP/other-env.sh" <<EOF
export FLEET_BOXES="elsewhere" FLEET_ANCHOR="nowhere" FLEET_ANCHOR_STATE="$TMP/not the registry"
export FLEET_BOX_CORRECTNESS_SLOTS="elsewhere=1" FLEET_BOX_GPU_TOKENS=""
EOF
expect "a leg over ssh takes its slot under the coordinator's fleet configuration, not the box's env.sh" 0 "^runner slot: testbox [1-4] 4 gpu$" -- \
  env SHIM_SSH_LOCAL=other SHIM_SSH_ENV="$TMP/other-env.sh" "${FWL[@]}" execution leg --request leg-o --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
# ...and a fleet-worker.sh under it that something re-pointed at another registry refuses (the pin).
expect "a fleet-worker.sh under the leg whose anchor was re-set refuses to read another registry" 1 "REFUSED: this box resolves the execution registry as anchor nowhere, .*but the coordinator that started it reads anchor testbox, " -- \
  env SHIM_SSH_LOCAL=other SHIM_SSH_ENV="$TMP/other-env.sh" "${FWL[@]}" execution leg --request leg-o --rev claude/topic --checkout "$lco" --worktree "$lwt" -- \
  env FLEET_ANCHOR=nowhere "$FW" execution list
# THE STOP (ludics-lite#767): bg-run.sh stop on a leg ends its far side too -- the runner, and with
# it the worktree's lock -- where the far side runs in a session of its own, as over real ssh.
legstop() { # <label> <pidfile> <leg flags and runner...>: spawn the leg, stop it once the runner's pid is written
  local label="$1" pidf="$2" i; shift 2; rm -f "$pidf"
  lst=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" spawn "$TMP/leg runs" -- env SHIM_SSH_LOCAL=other SHIM_SSH_SESSION=1 \
    "${FWL[@]}" execution leg --request leg-o --rev claude/topic --checkout "$lco" --worktree "$lwt" "$@")
  for i in $(seq 150); do [ -s "$pidf" ] && break; sleep 0.2; done
  [ -s "$pidf" ] || { ko "$label: the runner never wrote its pid -- $(cat "$lst/log")"; return 1; }
  expect "$label" 0 "^STOPPED $lst: process group" -- bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" stop "$lst"
  for i in $(seq 200); do grep -q "^EXECUTION LEG STOP other: the leg (pid [0-9]*) has ended$" "$lst/log" && break; sleep 0.2; done
  grep -q "^EXECUTION LEG STOPPING other: SIGTERM; ending the far side (pid [0-9]*)$" "$lst/log" &&
    grep -q "^EXECUTION LEG STOP other: the leg (pid [0-9]*) has ended$" "$lst/log" && ok "...the far side ended, said in the run's log" ||
    ko "the stopped leg did not end its far side: $(cat "$lst/log")"
  kill -0 "$(cat "$pidf")" 2>/dev/null && { ko "...the far runner $(cat "$pidf") still runs"; kill "$(cat "$pidf")" 2>/dev/null; sleep 1; } ||
    ok "...the far runner is gone"
}
legstop "bg-run.sh stop on a leg whose far side has its own session stops the leg" "$TMP/leg-stop.pid" -- \
  sh -c 'echo $$ > "$1"; exec sleep 120' x "$TMP/leg-stop.pid"
expect "...and the worktree's lock is free: the next leg there runs" 0 "execution-leg: exit: 0" -- \
  env SHIM_SSH_LOCAL=other "${FWL[@]}" execution leg --request leg-o --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
# THE ESCAPED (ludics-lite#816): a runner's child in a group of its own, as tools/test-run.sh runs
# dune, outlives the wrapper's group kill; the far stop ends it once the far shell has ended.
rm -f "$TMP/leg-esc.pid" "$TMP/leg-esc.done"
lst=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" spawn "$TMP/leg runs" -- env SHIM_SSH_LOCAL=other SHIM_SSH_SESSION=1 \
  "${FWL[@]}" execution leg --request leg-o --rev claude/topic --checkout "$lco" --worktree "$lwt" -- \
  sh -c 'perl -e "setpgrp(0, 0); exec qw(sleep 120)" & echo $! > "$1"; exec sleep 120' x "$TMP/leg-esc.pid")
for i in $(seq 150); do [ -s "$TMP/leg-esc.pid" ] && break; sleep 0.2; done
if [ -s "$TMP/leg-esc.pid" ]; then
  esc=$(cat "$TMP/leg-esc.pid")
  expect "bg-run.sh stop on a leg whose runner left a process in a group of its own stops the leg" 0 "^STOPPED $lst: process group" -- \
    bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" stop "$lst"
  for i in $(seq 200); do grep -q "^EXECUTION LEG STOP other: the leg's run has ended: process(es) $esc too (TERM)$" "$lst/log" && break; sleep 0.2; done
  grep -q "^EXECUTION LEG STOP other: the leg (pid [0-9]*) has ended, but its run left process(es) $esc running, which the wrapper's group kill did not reach: SIGTERM$" "$lst/log" &&
    grep -q "^EXECUTION LEG STOP other: the leg's run has ended: process(es) $esc too (TERM)$" "$lst/log" &&
    ok "...the far stop ended the escaped process, said in the run's log" || ko "the stopped leg left its escaped process: $(cat "$lst/log")"
  case "$(ps -o stat= -p "$esc" 2>/dev/null)" in ''|Z*) ok "...the escaped process is gone" ;; *) ko "...the escaped process $esc still runs"; kill "$esc" 2>/dev/null ;; esac
else
  ko "the escaping runner never wrote its child's pid: $(cat "$lst/log")"
fi
legstop "a leg stopped in its control run stops too" "$TMP/leg-stop.pid" --control "$TMP/break.patch" -- \
  sh -c 'if [ -e broken ]; then echo $$ > "$1"; exec sleep 120; fi; exit 0' x "$TMP/leg-stop.pid"
[ -z "$(git -C "$lwt" status --porcelain)" ] && ok "...the control patch reverted over the connection the stop cut" ||
  ko "the stopped control left the worktree: $(git -C "$lwt" status --porcelain) -- $(cat "$lst/log")"
fixture_done leg-o
# ...and on the caller's own box, where the far shell shares the leg's process group, a hangup to the
# whole group (a closed terminal) reaches that shell too, which must still revert the control patch.
lreq leg-l
rm -f "$TMP/leg-hup.pid"
lhup=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" spawn "$TMP/leg runs" -- "${FWL[@]}" execution leg --request leg-l --rev claude/topic \
  --checkout "$lco" --worktree "$lwt" --control "$TMP/break.patch" -- sh -c 'if [ -e broken ]; then echo $$ > "$1"; exec sleep 120; fi; exit 0' x "$TMP/leg-hup.pid")
for i in $(seq 150); do [ -s "$TMP/leg-hup.pid" ] && break; sleep 0.2; done
if [ -s "$TMP/leg-hup.pid" ]; then
  kill -HUP -- "-$(head -n 1 "$lhup/pid")"
  for i in $(seq 200); do grep -q "^EXECUTION LEG STOP testbox: the leg (pid [0-9]*) has ended$" "$lhup/log" && break; sleep 0.2; done
  grep -q "^EXECUTION LEG STOPPING testbox: SIGHUP; ending the far side" "$lhup/log" && grep -q "^EXECUTION LEG STOP testbox: the leg (pid [0-9]*) has ended$" "$lhup/log" &&
    ok "a local leg hung up in its control run ends its far side, said in the log" || ko "the hung-up local leg: $(cat "$lhup/log")"
  kill -0 "$(cat "$TMP/leg-hup.pid")" 2>/dev/null && { ko "...its runner still runs"; kill "$(cat "$TMP/leg-hup.pid")"; sleep 1; } || ok "...its runner is gone"
  [ -z "$(git -C "$lwt" status --porcelain)" ] && ok "...the control patch reverted by the far shell the hangup also reached" ||
    { ko "the hung-up local leg left the worktree: $(git -C "$lwt" status --porcelain)"; git -C "$lwt" checkout -q -- . ; rm -f "$lwt/broken"; }
else
  ko "the local leg's runner never wrote its pid: $(cat "$lhup/log")"
fi
fixture_done leg-l
# A head-of request's leg runs the commit resolved at assignment, not where the branch is now.
printf 'claude/topic %s\n' "$lb" > "$TMP/leg-heads"
SHIM_GH_HEADS="$TMP/leg-heads" lreq leg-h testbox correctness head-of:claude/topic
git -C "$lsrc" checkout -q claude/topic && git -C "$lsrc" commit -q --allow-empty -m D && git -C "$lsrc" push -q "$lremote" claude/topic && git -C "$lsrc" checkout -q main
expect "a head-of leg refuses the branch once it has moved past the assigned commit" 1 "claude/topic is $(git -C "$lsrc" rev-parse claude/topic), but request leg-h was assigned $lb: run --rev $lb" -- \
  leg --request leg-h --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
expect "...and runs the assigned commit" 0 "execution-leg: exit: 0" -- leg --request leg-h --rev "$lb" --checkout "$lco" --worktree "$lwt" -- tools/check.sh
fixture_done leg-h
# ...but a standing head-of record binds nothing (ludics#703): its worker's batches run at the commit
# it then has, so its leg runs the branch past the assigned commit too.
jq -n --arg wt "$lwt" '{request_id:"leg-hs", wave:"w", worker:"leg-hs", transport:"subagent", issue:"o/r#703", purpose:"leg fixture",
  agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"head-of:claude/topic", kind:"correctness",
  standing:true, checkout:$wt}' > "$TMP/leg-hs.json"
setup_step "could not run leg-hs (setup)" env SHIM_GH_HEADS="$TMP/leg-heads" "${FWL[@]}" execution run "$TMP/leg-hs.json"
expect "a standing head-of leg runs the branch past the assigned commit" 0 "execution-leg: exit: 0" -- \
  leg --request leg-hs --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
fixture_done leg-hs
# A request for one exact commit binds its leg to that commit as well.
lreq leg-x testbox correctness "$la"
expect "a leg of an exact-SHA request refuses another commit" 1 "but request leg-x was assigned $la: run --rev $la" -- \
  leg --request leg-x --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
expect "...and runs that one" 0 "execution-leg: exit: 0" -- leg --request leg-x --rev "$la" --checkout "$lco" --worktree "$lwt" -- tools/check.sh
fixture_done leg-x
# A head-of record never dispatched was never resolved: no commit is its, so reconcile will not
# make it active (and a leg refuses one that is, as a record written otherwise would be).
jq -n '{request_id:"leg-hu", wave:"w", worker:"leg-hu", transport:"subagent", issue:"o/r#558", purpose:"leg fixture", agent_host:"testbox",
  execution_host:"testbox", repository:"o/r", requested_revision:"head-of:claude/topic", kind:"correctness"}' > "$TMP/leg-hu.json"
"${FWL[@]}" execution reserve "$TMP/leg-hu.json" >/dev/null || ko "could not reserve leg-hu (setup)"
printf '{"request_id":"leg-hu","state":"running","evidence":"fixture: recovered"}' > "$TMP/leg-hu-rec.json"
expect "reconcile never makes an unresolved head-of record running" 1 "head-of:claude/topic was never resolved (no dispatch)" -- \
  "${FWL[@]}" execution reconcile "$TMP/leg-hu-rec.json"
fixture_done leg-hu
# A measurement runs under the hold of its own request, which takes no slot flags.
lreq leg-m testbox measurement
expect "a measurement's leg takes no slot flags" 2 "is a measurement, run under \`execution hold\`" -- \
  leg --request leg-m --rev main --checkout "$lco" --worktree "$lwt" --cpu -- tools/check.sh
expect "a measurement's leg runs under execution hold --request" 0 "^runner hold: testbox leg-m$" -- \
  leg --request leg-m --rev main --checkout "$lco" --worktree "$lwt" --deadline 600 -- tools/check.sh
# THE HOLD'S WORKTREE (ludics-lite#816): `execution hold --worktree` is that leg on this box, its
# checkout by default the one it is run from; a worktree that does not exist yet is made.
hwt="$TMP/leg wts/hold 1"
expect "execution hold --worktree makes the worktree at the commit and runs the measurement there, under its hold" 0 "^runner hold: testbox leg-m$" -- \
  sh -c 'cd "$1" && shift && exec "$@"' x "$lco" "${FWL[@]}" execution hold --request leg-m --worktree "$hwt" --rev "$lb" --deadline 600 -- tools/check.sh
grep -q "^EXECUTION LEG testbox: created $hwt at $lb " <<<"$out" && grep -q "^execution-leg: exit: 0$" <<<"$out" && [ "$(git -C "$hwt" rev-parse HEAD)" = "$lb" ] &&
  ok "...created from the checkout it was run from, at $lb, with the leg's status line" || ko "the hold's worktree: $out"
expect "...and moves an existing one to another commit, the --checkout named" 0 "^EXECUTION LEG testbox: refreshed $hwt at $la " -- \
  "${FWL[@]}" execution hold --request leg-m --worktree "$hwt" --rev "$la" --checkout "$lco" -- git rev-parse HEAD
grep -qx "$la" <<<"$out" && ok "...where the command runs (git rev-parse HEAD reads $la)" || ko "the moved hold's command: $out"
mkdir -p "$TMP/leg plain"
expect "...and a plain directory as its --checkout is refused as the leg refuses it, the same far-side text" 1 \
  "EXECUTION LEG REFUSED testbox: --checkout $TMP/leg plain is not a git checkout on testbox$" -- \
  "${FWL[@]}" execution hold --request leg-m --worktree "$hwt" --rev "$la" --checkout "$TMP/leg plain" -- true
# ...and stopped, it ends what its command left in a group of its own: on the caller's own box the
# far shell has a session of its own, so the group stop does not tear the wrapper down before the
# far stop has seen its tree (THE ESCAPED).
rm -f "$TMP/hold-esc.pid"
hst=$(bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" spawn "$TMP/leg runs" -- "${FWL[@]}" execution hold --request leg-m --worktree "$hwt" \
  --rev "$la" --checkout "$lco" -- sh -c 'perl -e "setpgrp(0, 0); exec qw(sleep 120)" & echo $! > "$1"; exec sleep 120' x "$TMP/hold-esc.pid")
for i in $(seq 150); do [ -s "$TMP/hold-esc.pid" ] && break; sleep 0.2; done
if [ -s "$TMP/hold-esc.pid" ]; then
  hesc=$(cat "$TMP/hold-esc.pid")
  expect "bg-run.sh stop on a hold --worktree whose command left a process in a group of its own stops it" 0 "^STOPPED $hst: process group" -- \
    bash "$TMP/dispatcher/issue-wave/scripts/bg-run.sh" stop "$hst"
  for i in $(seq 200); do grep -q "^EXECUTION LEG STOP testbox: the leg's run has ended: process(es) $hesc too (TERM)$" "$hst/log" && break; sleep 0.2; done
  grep -q "^EXECUTION LEG STOP testbox: the leg's run has ended: process(es) $hesc too (TERM)$" "$hst/log" &&
    ok "...the far stop ended the escaped process, said in the run's log" || ko "the stopped hold left its escaped process: $(cat "$hst/log")"
  case "$(ps -o stat= -p "$hesc" 2>/dev/null)" in ''|Z*) ok "...the escaped process is gone" ;; *) ko "...the escaped process $hesc still runs"; kill "$hesc" 2>/dev/null ;; esac
else
  ko "the escaping hold never wrote its child's pid: $(cat "$hst/log")"
fi
expect "execution hold --worktree needs --rev" 2 "execution hold: --worktree takes --rev and --request" -- \
  "${FWL[@]}" execution hold --request leg-m --worktree "$hwt" -- true
expect "...and --request" 2 "execution hold: --worktree takes --rev and --request" -- \
  "${FWL[@]}" execution hold --worktree "$hwt" --rev "$la" -- true
expect "...and --rev alone is refused" 2 "execution hold: --rev and --checkout go with --worktree" -- \
  "${FWL[@]}" execution hold --request leg-m --rev "$la" -- true
expect "...and takes no --why" 2 "execution hold: --why does not go with --worktree" -- \
  "${FWL[@]}" execution hold --request leg-m --worktree "$hwt" --rev "$la" --why x -- true
expect "...and outside a checkout without --checkout is refused" 2 "execution hold: --worktree needs a checkout of the project" -- \
  sh -c 'cd / && exec "$@"' x "${FWL[@]}" execution hold --request leg-m --worktree "$hwt" --rev "$la" -- true
# An ordinary measurement keeps a bounded wait for its worktree (THE WORKTREE WAIT, LEG_SLOT_WAIT): two
# holds under one dispatched measurement, the second run once the first is done (the confirm
# checkpoint's finding 5 on #1672).
rm -f "$TMP/hold-started" "$TMP/hold-go"
"${FWL[@]}" execution hold --request leg-m --worktree "$hwt" --rev "$la" --checkout "$lco" -- \
  sh -c 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.2; done' x "$TMP/hold-started" "$TMP/hold-go" > "$TMP/hold-first.out" 2>&1 &
hfirst=$!
for _ in $(seq 100); do [ -e "$TMP/hold-started" ] && break; sleep 0.2; done
n=$(marks)
"${FWL[@]}" execution hold --request leg-m --worktree "$hwt" --rev "$lb" --checkout "$lco" -- tools/check.sh > "$TMP/hold-second.out" 2>&1 &
hsecond=$!
for _ in $(seq 100); do grep -q "waiting up to" "$TMP/hold-second.out" 2>/dev/null && break; sleep 0.2; done
grep -q "another leg is using it (lock .*); waiting up to 3600s for it$" "$TMP/hold-second.out" && [ "$(marks)" = "$n" ] &&
  ok "a second measurement hold in a worktree another holds waits for it" || ko "the second hold did not wait: $(cat "$TMP/hold-second.out")"
touch "$TMP/hold-go"; wait "$hfirst" || ko "the first hold failed: $(cat "$TMP/hold-first.out")"
wait "$hsecond"; hrc=$?
[ "$hrc" = 0 ] && [ "$(marks)" = $((n + 1)) ] && [ "$(tail -n 1 "$LEG_MARK")" = "$lb" ] && grep -q "^runner hold: testbox leg-m$" "$TMP/hold-second.out" &&
  ok "...and runs under its hold once the first is done" || ko "the second hold: rc=$hrc -- $(cat "$TMP/hold-second.out")"
fixture_done leg-m
lreq leg-hc
expect "execution hold --worktree refuses a correctness request, whose worktree run is a leg" 1 "leg-hc is a correctness request, not a measurement: .execution hold --worktree. runs a measurement's command" -- \
  "${FWL[@]}" execution hold --request leg-hc --worktree "$hwt" --rev "$la" --checkout "$lco" -- true
fixture_done leg-hc
unset LEG_MARK
}

section "execution leg (windows, floor, close-out)" && {
# The `execution leg` cases from its window wait on, split from it to keep each under the section
# watchdog once every leg made one more registry read (ludics#1662's gate).
need_lease
leg_fixtures
# THE WINDOW WAIT (ludics-lite#666): a standing record a measurement window suspended is refused
# at once without --wait-window; with it the leg waits in the slot's own wait, on this side, for
# its record's box, under the one bound, and runs once nothing holds the box.
jq -n --arg wt "$lwt" '{request_id:"leg-s", wave:"w", worker:"leg-s", transport:"subagent", issue:"o/r#666", purpose:"leg fixture", agent_host:"testbox",
  execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness", standing:true, checkout:$wt}' > "$TMP/leg-s.json"
setup_step "could not take the standing reservation leg-s (setup)" "${FWL[@]}" execution run "$TMP/leg-s.json"
legwin leg-w1
n=$(marks)
expect "a leg of a standing record a window suspended is refused at once without --wait-window, naming the window" 1 \
  "EXECUTION LEG REFUSED: leg-s is suspended by measurement window leg-w1; run the leg once that window concludes, or give it --wait-window" -- \
  leg --request leg-s --rev claude/topic --checkout "$lco" --worktree "$lwt" -- tools/check.sh
expect "...and with --wait-window on the wrong box, refused before any wait" 1 "leg-s is reserved on testbox, not other" -- \
  leg --request leg-s --box other --rev claude/topic --checkout "$lco" --worktree "$lwt" --wait-window=60 -- tools/check.sh
expect "a window that outlasts the leg's --wait-window bound refuses it there, naming the window" 1 \
  "^EXECUTION LEG REFUSED testbox: measurement leg-w1 still holds testbox after 1s (--wait-window); nothing ran; measurement window leg-w1 of wave w, task leg-w1, with no deadline recorded$" -- \
  env FLEET_SLOT_WINDOW_POLL=1 "${FWL[@]}" execution leg --request leg-s --rev claude/topic --checkout "$lco" --worktree "$lwt" --wait-window=1 -- tools/check.sh
grep -q "^EXECUTION LEG testbox: measurement window leg-w1 holds testbox (coordinator " <<<"$out" && ok "...having named the window and its owner" || ko "the bounded leg never named the window: $out"
[ "$(marks)" = "$n" ] && ok "...none of them ran the runner" || ko "a leg ran its runner during the window"
# The coordinator's back-to-back windows: leg-w1 concludes and leg-w2 opens while the leg waits.
# Its re-reads are 5 s apart, so the two registry calls land between two of them and the leg reads
# the second window, never the gap (a leg admitted in a gap would be any batch's case: the slot on
# the box and the window's drain see to it). The windows open with --no-gap: the gap a window waits
# out by default (ludics-lite#667) would let the leg through, which is the slot section's case.
# The bounded legs above, refused, released their heartbeats; this leg's is the one read below.
env FLEET_SLOT_WINDOW_POLL=5 "${FWL[@]}" execution leg --request leg-s --rev claude/topic --checkout "$lco" --worktree "$lwt" \
  --wait-window=120 -- tools/check.sh > "$TMP/leg-ww.out" 2>&1 &
lww=$!
if leg_said "^EXECUTION LEG testbox: waiting up to 120s (--wait-window) for it to conclude, then for a slot, for: tools/check.sh$"; then
  ok "a leg given --wait-window waits for the window that suspended its standing record"
  # THE WAITERS (ludics-lite#719): its first read, the one that found its record suspended, named
  # the request, and the anchor resolved the box from it.
  grep -l '"box": *"testbox".*"command": *"tools/check.sh"' "$ISSUE_WAVE_STATE"/waiters/*.json >/dev/null 2>&1 &&
    ok "...registered on the anchor as waiting for testbox" || ko "no heartbeat for the leg: $(cat "$ISSUE_WAVE_STATE"/waiters/*.json 2>&1)"
  fixture_done leg-w1; legwin leg-w2
  leg_said "^EXECUTION LEG testbox: measurement window leg-w2 holds testbox" && ok "...and for a window opened mid-wait, which it names" ||
    ko "the waiting leg never named the window opened mid-wait: $(cat "$TMP/leg-ww.out")"
  [ "$(marks)" = "$n" ] && kill -0 "$lww" 2>/dev/null && ok "...still waiting, the runner not run" || ko "the leg ran or ended during the second window: $(cat "$TMP/leg-ww.out")"
  fixture_done leg-w2
  wait "$lww"; lwwrc=$?
  [ "$lwwrc" = 0 ] && [ "$(tail -n 1 "$TMP/leg-ww.out")" = "execution-leg: exit: 0" ] && [ "$(marks)" = $((n + 1)) ] &&
    ok "...and once it concludes inside the bound the leg runs, once, its status the runner's" || ko "the waited leg: rc=$lwwrc runs $(marks) (from $n) -- $(cat "$TMP/leg-ww.out")"
  # Kept through its setup, the leg's heartbeat is released when the leg ends (round 6 of #736),
  # by a detached child, so give it a moment.
  for wi in $(seq 40); do grep -l '"command": *"tools/check.sh"' "$ISSUE_WAVE_STATE"/waiters/*.json >/dev/null 2>&1 || break; sleep 0.25; done
  grep -l '"command": *"tools/check.sh"' "$ISSUE_WAVE_STATE"/waiters/*.json >/dev/null 2>&1 &&
    ko "the finished leg's heartbeat is still on the anchor: $(cat "$ISSUE_WAVE_STATE"/waiters/*.json)" ||
    ok "...and its heartbeat is released once it ends"
  grep -q "^EXECUTION LEG testbox: no measurement holds testbox after [0-9]*s; running the leg$" "$TMP/leg-ww.out" &&
    grep -q "^EXECUTION SLOT testbox: slot [0-9] of 4[^:]* held for: bash" "$TMP/leg-ww.out" && ok "...in a slot on the box, after saying the box is free" || ko "the waited leg's output: $(cat "$TMP/leg-ww.out")"
else
  ko "the leg never said it waits for the window: $(cat "$TMP/leg-ww.out")"; kill "$lww" 2>/dev/null; wait "$lww" 2>/dev/null; fixture_done leg-w1
fi
# A leg inside its own host's live hold would wait for the measurement that encloses it (ludics#1932).
# Its window is its own: the real hold publishes its opening.
legwin leg-w3
n=$(marks)
inhold=(execution leg --request leg-s --rev claude/topic --checkout "$lco" --worktree "$lwt")
expect "a leg inside the live hold of the window it would wait for is refused at once, naming the hold" 1 \
  "^EXECUTION LEG REFUSED: leg-s cannot wait for a measurement inside the hold of leg-w3 on testbox, which must end first; nothing ran; " -- \
  "${FWL[@]}" execution hold --request leg-w3 -- "$FW" "${inhold[@]}" --wait-window=5 -- tools/check.sh
grep -q "waiting up to" <<<"$out" && ko "...after waiting: $out" || ok "...before any wait"
expect "...while a marker its hold has outlived is said, and the leg waits" 1 \
  "^EXECUTION LEG REFUSED testbox: measurement leg-w3 still holds testbox after 1s (--wait-window); nothing ran" -- \
  env FLEET_SLOT_WINDOW_POLL=1 FLEET_MEASUREMENT_HELD="testbox leg-w3" "${FWL[@]}" "${inhold[@]}" --wait-window=1 -- tools/check.sh
grep -Fq "FLEET_MEASUREMENT_HELD='testbox leg-w3' does not cover this caller (no \`execution hold --request\` is live on testbox)" <<<"$out" &&
  ok "...with why" || ko "the stale marker was not said: $out"
[ "$(marks)" = "$n" ] && ok "...none of them ran the runner" || ko "a leg ran its runner during leg-w3"
fixture_done leg-w3
fixture_done leg-s
# ludics-lite#796: under a halt, the triage owner holds one record on each box its triage names, and
# its legs run on each; nobody else gets a record to run a leg under.
trq() { # <id> <host> <worker> <boxes JSON> [triage reason] -> a payload path
  jq -n --arg id "$1" --arg host "$2" --arg worker "$3" --argjson boxes "$4" --arg why "${5-}" --arg wt "$lwt" '{request_id:$id,
    wave:"w", worker:$worker, transport:"subagent", issue:"o/r#796", purpose:"leg fixture", agent_host:"testbox",
    execution_host:$host, repository:"o/r", requested_revision:"origin/main", kind:"correctness", standing:true, checkout:$wt}
    + (if $why == "" then {} else {triage_reason:$why, triage_boxes:$boxes} end)' > "$TMP/$1.json"
  printf '%s\n' "$TMP/$1.json"
}
"$FW" halt "red on two backends, owner: triage" >/dev/null || ko "could not halt (setup)"
for lbox in testbox other; do
  setup_step "could not run leg-tr-$lbox under the halt (setup)" \
    "${FWL[@]}" execution run "$(trq "leg-tr-$lbox" "$lbox" triage '["testbox","other"]' "red on two backends")"
done
n=$(marks)
expect "under a halt, the triage owner's leg runs on a box its triage names" 0 "execution-leg: exit: 0" -- \
  leg --request leg-tr-testbox --rev main --checkout "$lco" --worktree "$lwt" -- tools/check.sh
expect "...and on its other box" 0 "execution-leg: exit: 0" -- \
  env SHIM_SSH_LOCAL=other "${FWL[@]}" execution leg --request leg-tr-other --rev main --checkout "$lco" --worktree "$lwt" -- tools/check.sh
[ "$(marks)" = $((n + 2)) ] && ok "...each runner run once" || ko "the triage legs ran $(marks) times (from $n)"
expect "another worker's triage record is refused under the halt" 1 "the halt's triage has one owner, so worker rival is refused" -- \
  "${FWL[@]}" execution run "$(trq leg-rival other rival '["other"]' "a second owner")"
expect "an ordinary run is refused under the halt" 1 "launches halted; ordinary reservations refused" -- \
  "${FWL[@]}" execution run "$(trq leg-ord testbox ord null)"
expect "...so it has no record to run a leg under" 1 "unknown request_id leg-ord" -- \
  leg --request leg-ord --rev main --checkout "$lco" --worktree "$lwt" -- tools/check.sh
[ "$(marks)" = $((n + 2)) ] && ok "...and the refused ran nothing" || ko "a refused leg ran: $(marks) (from $n)"
"$FW" resume-launches >/dev/null || ko "could not resume launches (setup)"
fixture_done leg-tr-testbox; fixture_done leg-tr-other

# THE FREE-SPACE FLOOR (ludics#981): a floor no disk meets stands for a nearly full one. The refusal
# comes before the leg's first write: no worktree, no slot taken, no runner, nothing staged left.
lreq leg-fl
fwt="$TMP/fc wts/floor"
n=$(marks)
expect "a leg under the floor is refused, naming the box, the free space and the floor" 1 \
  "^EXECUTION LEG REFUSED testbox: only [0-9.]* GiB free on the filesystem of .*, under the floor of 999999999 GiB (FLEET_LEG_MIN_FREE_GIB); nothing ran" -- \
  env FLEET_LEG_MIN_FREE_GIB=999999999 "${FWL[@]}" execution leg --request leg-fl --rev main --checkout "$lco" --worktree "$fwt" \
  --control "$TMP/break.patch" --cpu -- tools/check.sh
if [ ! -e "$fwt" ] && [ ! -e "$(dirname "$fwt")" ]; then ok "...before any worktree"; else ko "a refused leg made $fwt"; fi
grep -q "execution-leg: exit" <<<"$out" && ko "a refused leg printed a sentinel: $out" || ok "...printing no sentinel, so nothing ran to an end"
grep -q "held for\|slot [0-9]" <<<"$out" && ko "a refused leg took a slot: $out" || ok "...and taking no slot"
[ "$(marks)" = "$n" ] && ok "...the runner not run" || ko "a refused leg ran its runner: $(marks) (from $n)"
ls "$ISSUE_WAVE_STATE/leg-control" 2>/dev/null | grep -q "leg-fl" && ko "a refused leg left its patch: $(ls "$ISSUE_WAVE_STATE/leg-control")" || ok "...and its staged patch removed"
lreq leg-fo other
expect "...and over ssh, on the box the record names" 1 "^EXECUTION LEG REFUSED other: only [0-9.]* GiB free" -- \
  env SHIM_SSH_LOCAL=other FLEET_LEG_MIN_FREE_GIB=999999999 "${FWL[@]}" execution leg --request leg-fo --rev main --checkout "$lco" --worktree "$fwt" -- tools/check.sh
fixture_done leg-fo
expect "a floor that is no whole number is a usage error" 2 "FLEET_LEG_MIN_FREE_GIB must be a whole number of GiB" -- \
  env FLEET_LEG_MIN_FREE_GIB=lots "${FWL[@]}" execution leg --request leg-fl --rev main --checkout "$lco" --worktree "$fwt" -- tools/check.sh
expect "a floor the disk meets lets the leg run" 0 "execution-leg: exit: 0" -- \
  env FLEET_LEG_MIN_FREE_GIB=1 "${FWL[@]}" execution leg --request leg-fl --rev main --checkout "$lco" --worktree "$fwt" -- tools/check.sh
# A read that fails is a note, and the leg runs: scripts/py, which the far side runs, fails the floor's
# program alone.
mv "$TMP/dispatcher/scripts/py" "$TMP/dispatcher/scripts/py.real"
printf '#!/bin/sh\ncase "$2" in *disk_usage*) exit 7 ;; esac\nexec "$(dirname "$0")/py.real" "$@"\n' > "$TMP/dispatcher/scripts/py"
chmod +x "$TMP/dispatcher/scripts/py"
expect "a free-space read that fails is a note, and the leg runs" 0 "execution-leg: exit: 0" -- \
  env FLEET_LEG_MIN_FREE_GIB=999999999 "${FWL[@]}" execution leg --request leg-fl --rev main --checkout "$lco" --worktree "$fwt" -- tools/check.sh
grep -q "^EXECUTION LEG testbox: NOTE: cannot read the free space of .* (exit 7), so the floor of 999999999 GiB" <<<"$out" && ok "...said on the leg's output" || ko "no note: $out"
mv "$TMP/dispatcher/scripts/py.real" "$TMP/dispatcher/scripts/py"

# The project floor is resolved at the requested commit, never the worktree's old file.
for lfvalue in 999999999 0 lots; do
  git -C "$lsrc" checkout -q -B "floor-$lfvalue" claude/topic && mkdir -p "$lsrc/.github" &&
    printf 'min-free-gib %s\n' "$lfvalue" > "$lsrc/.github/fleet-leg" && git -C "$lsrc" add .github/fleet-leg &&
    git -C "$lsrc" commit -q -m "project floor $lfvalue" && git -C "$lsrc" push -q "$lremote" "floor-$lfvalue" || ko "could not stage project floor (setup)"
  lfproject=$(git -C "$lsrc" rev-parse HEAD)
  if [ "$lfvalue" = lots ]; then
    expect "a malformed project floor refuses with site 0" 1 "not one the fleet reads (min-free-gib lots)" -- \
      "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$fwt" --cpu -- tools/check.sh
  elif [ "$lfvalue" = 999999999 ]; then
    expect "the project floor refuses without a site override" 1 "under the floor of 999999999 GiB" -- \
      env -u FLEET_LEG_MIN_FREE_GIB "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$fwt" --cpu -- tools/check.sh
    expect "site 0 overrides the project's high floor" 0 "execution-leg: exit: 0" -- \
      "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$fwt" --cpu -- tools/check.sh
  else
    expect "project 0 overrides the default floor" 0 "execution-leg: exit: 0" -- \
      env -u FLEET_LEG_MIN_FREE_GIB "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$fwt" --cpu -- tools/check.sh
    expect "the site floor overrides project 0" 1 "under the floor of 999999999 GiB" -- \
      env FLEET_LEG_MIN_FREE_GIB=999999999 "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$fwt" --cpu -- tools/check.sh
  fi
done

lreq leg-writing
printf 'requires-grammar 3\nrun-writes-gib 999999999\n' > "$lsrc/.github/fleet-leg" &&
  git -C "$lsrc" commit -qam "leg disk budget" && git -C "$lsrc" push -q "$lremote" HEAD:floor-writes || ko "could not stage leg disk budget (setup)"
lfproject=$(git -C "$lsrc" rev-parse HEAD)
expect "a leg counts the other dispatch in addition to its own writes" 1 "need 1999999998 GiB (floor 1 GiB, run-writes-gib 999999999 GiB, 1 other runs" -- \
  env FLEET_LEG_MIN_FREE_GIB=1 "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$TMP/under" --cpu -- tools/check.sh
[ ! -e "$TMP/under" ] && ok "...before creating the worktree" || ko "an under-budget leg created its worktree"
fixture_done leg-writing
# ludics#1926: the note names that figure too when the disk cannot be read.
mv "$TMP/dispatcher/scripts/py" "$TMP/dispatcher/scripts/py.real"
printf '#!/bin/sh\ncase "$2" in *disk_usage*) exit 7 ;; esac\nexec "$(dirname "$0")/py.real" "$@"\n' > "$TMP/dispatcher/scripts/py"
chmod +x "$TMP/dispatcher/scripts/py"
expect "a failed read with a declared write size is a note naming that size" 0 "^EXECUTION LEG testbox: NOTE: cannot read the free space of .* (exit 7), so the floor of 1 GiB (FLEET_LEG_MIN_FREE_GIB) and the run-writes-gib of 999999999 GiB are not checked; the leg goes on" -- \
  env FLEET_LEG_MIN_FREE_GIB=1 "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$fwt" --cpu -- tools/check.sh
mv "$TMP/dispatcher/scripts/py.real" "$TMP/dispatcher/scripts/py"
expect "a zero site knob disables the write budget too" 0 "execution-leg: exit: 0" -- \
  "${FWL[@]}" execution leg --request leg-fl --rev "$lfproject" --checkout "$lco" --worktree "$fwt" --cpu -- tools/check.sh

# farside-close (ludics#981): the board's far-side words through the real registry and board; the
# gates themselves, each against real git, are test_fleetworker_farsideclose.py's. Worktrees made by
# real legs, so the lock and the layout are a leg's own.
FWC=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4 other=2" FLEET_SKILLS_REPO="$TMP/dispatcher" "$FW" farside-close)
"$FW" board set --create --new-row fcw t1 state=reviewing "$(placed testbox "$TMP/fcwts/a")" >/dev/null || ko "could not start the board (setup)"
setup_step "could not make worktree a (setup)" "${FWL[@]}" execution leg --request leg-fl --rev main --checkout "$lco" --worktree "$TMP/fcwts/a" -- tools/check.sh
expect "a row that is not done keeps its far-side worktree" 3 "^FARSIDE KEPT testbox:.*/fcwts/a (t1): the row's state is not a done word (reviewing)$" -- "${FWC[@]}" fcw
"$FW" board set fcw t1 state=merged requests=leg-fl >/dev/null
expect "an outstanding reservation the row names keeps it" 3 "^FARSIDE KEPT testbox:.*/fcwts/a (t1): outstanding reservation: leg-fl$" -- "${FWC[@]}" fcw
[ -d "$TMP/fcwts/a" ] && ok "...on the box too" || ko "a kept worktree went"
fixture_done leg-fl
expect "a dry run needs no lease, and removes nothing" 0 "^FARSIDE WOULD-REMOVE testbox:.*/fcwts/a (t1): clean, and HEAD $la is on a branch of origin$" -- \
  env ISSUE_WAVE_STATE="$TMP/state-b" FLEET_ANCHOR_STATE="$ISSUE_WAVE_STATE" "${FWC[@]}" fcw --dry-run
[ -d "$TMP/fcwts/a" ] && ok "...the worktree still there" || ko "a dry run removed it"
expect "a coordinator without the lease is refused" 1 "^FARSIDE CLOSE REFUSED fcw: you hold no coordinator lease" -- \
  env ISSUE_WAVE_STATE="$TMP/state-b" FLEET_ANCHOR_STATE="$ISSUE_WAVE_STATE" FLEET_COORDINATOR=rival "${FWC[@]}" fcw
expect "past every gate the worktree goes" 0 "^FARSIDE REMOVED testbox:.*/fcwts/a (t1): HEAD $la is on a branch of origin$" -- "${FWC[@]}" fcw
[ ! -e "$TMP/fcwts/a" ] && ok "...from the box" || ko "still there: $(ls "$TMP/fcwts")"
git -C "$lco" worktree list | grep -q fcwts && ko "git still lists it" || ok "...and from the checkout's worktree list"
expect "a re-run says it is gone" 0 "^FARSIDE GONE testbox:.*/fcwts/a (t1): " -- "${FWC[@]}" fcw
grep -q "^FARSIDE CLOSE fcw: 1 gone$" <<<"$out" && ok "...and counts it" || ko "no count line: $out"
# THE DIRTY WORKTREE (ludics#1742), both kinds: a placed run's worktree, handed to the next record once the
# first concluded, and a wave's leg worktree, used again under one standing record. The next run there
# runs, in a fresh tree, and the close takes what the first left once no record is open.
sreq() { # <id> <worktree> <standing>: a record of worker w-left bound to that worktree
  jq -n --arg id "$1" --arg wt "$2" --argjson standing "$3" '{request_id:$id, wave:"w", worker:"w-left", transport:"subagent",
    issue:"o/r#1742", purpose:"leg fixture", agent_host:"testbox", execution_host:"testbox", repository:"o/r",
    requested_revision:"origin/main", kind:"correctness", checkout:$wt} + (if $standing then {standing:true} else {} end)' > "$TMP/$1.json"
  setup_step "could not run $1 (setup)" "${FWL[@]}" execution run "$TMP/$1.json"
}
for skind in placed leg; do
  if [ "$skind" = placed ]; then swt="$lco-placed/w-left-1"; sfirst=leg-s1; sreq leg-s1 "$swt" false; snext=leg-s2
  else swt="$lco-worktrees/w-left-gpu"; sfirst=leg-s3; sreq leg-s3 "$swt" true; snext=leg-s3; fi
  sleft="${swt%/*}/.fleet-leg-aside.${swt##*/}.1"
  expect "a run may leave its $skind worktree dirty" 0 "sets this worktree aside" -- \
    leg --request "$sfirst" --rev main --checkout "$lco" --worktree "$swt" --cpu -- sh -c 'echo promoted > README; : > stray'
  if [ "$skind" = placed ]; then fixture_done leg-s1; sreq leg-s2 "$swt" false; fi
  n=$(marks)
  expect "...and the next run there runs, in a fresh tree" 0 "^EXECUTION LEG testbox: created $swt at $la .*worktree clean; observed_sha=$la$" -- \
    leg --request "$snext" --rev "$la" --checkout "$lco" --worktree "$swt" --cpu -- tools/check.sh
  grep -q "^EXECUTION LEG testbox: --worktree $swt has uncommitted changes (2 path(s): .*): set aside whole as .*/\.fleet-leg-aside\.${swt##*/}\.1," <<<"$out" &&
    [ "$(marks)" = $((n + 1)) ] && [ "$(cat "$sleft/README")" = promoted ] && [ -e "$sleft/stray" ] &&
    ok "...what the first left whole, out of its way" || ko "the $skind worktree was not set aside: $out"
  "$FW" board set --new-row fcw "s-$skind" state=done "$(placed testbox "$swt")" >/dev/null || ko "could not set the row (setup)"
  expect "...kept while a record on it is open" 3 "^FARSIDE CLOSE fcw: 1 kept$" -- "${FWC[@]}" fcw --task "s-$skind"
  [ -e "$sleft/stray" ] && ok "...still whole" || ko "it went under an open record"
  fixture_done "$snext"
  expect "...and cleared with its worktree once none is" 0 "^FARSIDE CLOSE fcw: 2 removed$" -- "${FWC[@]}" fcw --task "s-$skind"
  [ ! -e "$swt" ] && [ ! -e "$sleft" ] && ok "...both gone" || ko "still there: $(ls "$(dirname "$swt")")"
done
# A leg running in a worktree the row does not otherwise tie to any record: the leg's own lock keeps it.
lreq leg-busy
"$FW" board set --new-row fcw t2 state=done "$(placed testbox "$TMP/fcwts/busy")" >/dev/null
fcrun="$TMP/fc-running"; rm -f "$fcrun" "$fcrun.go"
"${FWL[@]}" execution leg --request leg-busy --rev main --checkout "$lco" --worktree "$TMP/fcwts/busy" --cpu -- \
  sh -c 'touch "$0"; while [ ! -e "$0.go" ]; do sleep 0.1; done' "$fcrun" >/dev/null 2>&1 &
fcleg=$!
for _ in $(seq 1 300); do [ -e "$fcrun" ] && break; sleep 0.1; done
[ -e "$fcrun" ] || ko "the leg never started its runner (setup)"
expect "a worktree a leg is running in is kept, by the leg's own lock" 3 "^FARSIDE KEPT testbox:.*/fcwts/busy (t2): another leg is using it (lock " -- "${FWC[@]}" fcw --task t2
[ -d "$TMP/fcwts/busy/tools" ] && ok "...whole" || ko "the running leg's worktree went"
touch "$fcrun.go"; wait "$fcleg"
fixture_done leg-busy
expect "...and goes once the leg has ended" 0 "^FARSIDE REMOVED testbox:.*/fcwts/busy (t2): " -- "${FWC[@]}" fcw --task t2
# Nested ignored directories (ludics#1049): only `**/<dir>` or the exact path names them; a value
# that would escape the worktree is a usage error, with no box asked.
lreq leg-nest
setup_step "could not make worktree n (setup)" "${FWL[@]}" execution leg --request leg-nest --rev main --checkout "$lco" --worktree "$TMP/fcwts/n" -- tools/check.sh
fixture_done leg-nest
fcexclude="$(git -C "$lco" rev-parse --path-format=absolute --git-common-dir)/info/exclude"
mkdir -p "$(dirname "$fcexclude")" && touch "$fcexclude" && cp "$fcexclude" "$TMP/fc-exclude" && printf 'log_files/\n' >> "$fcexclude" || ko "could not ignore log_files (setup)"
mkdir -p "$TMP/fcwts/n/log_files" "$TMP/fcwts/n/tools/log_files" && touch "$TMP/fcwts/n/log_files/r" "$TMP/fcwts/n/tools/log_files/r"
"$FW" board set --new-row fcw t3 state=done "$(placed testbox "$TMP/fcwts/n")" >/dev/null
expect "a top-level value names the top-level directory alone: a nested one keeps it, named" 3 "^FARSIDE KEPT testbox:.*/fcwts/n (t3): ignored data that --regenerable does not name: tools/log_files/$" -- \
  "${FWC[@]}" fcw --task t3 --regenerable _build --regenerable log_files
expect "a --regenerable value escaping the worktree is a usage error" 2 "farside-close: --regenerable ../n is neither a directory path inside a worktree" -- \
  "${FWC[@]}" fcw --task t3 --regenerable ../n
expect "a --regenerable value matching everything is a usage error" 2 "farside-close: --regenerable '\*\*' is neither" -- "${FWC[@]}" fcw --task t3 --regenerable '**'
[ -d "$TMP/fcwts/n/tools/log_files" ] && ok "...the worktree whole" || ko "a refused or kept close removed log_files"
expect "**/log_files names them at every depth, and the worktree goes" 0 "^FARSIDE REMOVED testbox:.*/fcwts/n (t3): HEAD $la is on a branch of origin$" -- \
  "${FWC[@]}" fcw --task t3 --regenerable '**/log_files'
[ ! -e "$TMP/fcwts/n" ] && ok "...from the box" || ko "still there: $(ls "$TMP/fcwts")"
cp "$TMP/fc-exclude" "$fcexclude"
# ludics#1558: a placement with a blank reaches its box whole. A plain directory at the whole path is
# no worktree (KEPT); the path cut at its blank names nothing (it would read GONE).
mkdir -p "$TMP/fcwts/sp ace" || ko "could not make the spaced directory (setup)"
"$FW" board set --new-row fcw t4 state=done "$(placed testbox "$TMP/fcwts/sp ace")" >/dev/null
expect "a placement with a blank reaches the box as one path" 3 "^FARSIDE KEPT 'testbox:.*/fcwts/sp ace' (t4): not the top of a worktree$" -- "${FWC[@]}" fcw --task t4
[ -d "$TMP/fcwts/sp ace" ] && ok "...and stays" || ko "the spaced directory went"
expect "the old farside key is refused, naming the placements" 1 "far-side worktrees are the row's placements now (ludics#1558)" -- \
  "$FW" board set fcw t4 "farside=testbox:$TMP/fcwts/n"
expect "a wave with no board is refused" 1 "no board" -- "${FWC[@]}" no-such-wave
unset LEG_MARK
}

section "execution leg (gate)" && {
# The real admission, queued and acquired-slot paths. The caller waits for
# a measurement only after its far shell has returned the worktree.
need_lease
leg_fixtures
ywt="$TMP/leg wts/y 1"
jq -n --arg wt "$ywt" '{request_id:"leg-y", wave:"w", worker:"leg-y", transport:"subagent", issue:"o/r#1662", purpose:"leg fixture", agent_host:"testbox",
  execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness", standing:true, checkout:$wt}' > "$TMP/leg-y.json"
setup_step "could not take the standing reservation leg-y (setup)" "${FWL[@]}" execution run "$TMP/leg-y.json"
# A window opened during the worktree wait denies admission before the gate.
rm -f "$TMP/leg-started" "$TMP/leg-go"
leg --request leg-y --rev "$la" --checkout "$lco" --worktree "$ywt" -- \
  sh -c 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.2; done' x "$TMP/leg-started" "$TMP/leg-go" > "$TMP/leg-first.out" 2>&1 &
first=$!
for _ in $(seq 100); do [ -e "$TMP/leg-started" ] && break; sleep 0.2; done
n=$(marks)
env FLEET_SLOT_WINDOW_POLL=0.2 "${FWL[@]}" execution leg --request leg-y --rev "$lb" --checkout "$lco" --worktree "$ywt" --wait-window=120 -- tools/check.sh > "$TMP/leg-ww.out" 2>&1 &
lww=$!
if leg_said "another leg is using it (lock .*); waiting up to 3600s for it$"; then
  legwin leg-wy
  touch "$TMP/leg-go"; wait "$first" || ko "the first leg failed: $(cat "$TMP/leg-first.out")"
  if leg_said 'measurement window leg-wy holds testbox' && [ "$(marks)" = "$n" ] &&
    ! grep -q "observed_sha=" "$TMP/leg-ww.out"; then
    ok "a window during the worktree wait sends the leg back to its caller before execution"
  else
    ko "the leg behind a window: $(tail -8 "$TMP/leg-ww.out")"
  fi
  expect "...and the window's measurement takes that same worktree at once" 0 "^runner hold: testbox leg-wy$" -- \
    "${FWL[@]}" execution hold --request leg-wy --worktree "$ywt" --rev "$la" --checkout "$lco" --deadline 900 -- tools/check.sh
  # THE HOLD'S DEADLINE (#1755): the far hold takes no --deadline (each run does), so the release records it.
  got=$("${FWL[@]}" execution list 2>/dev/null | jq -r '.[] | select(.request_id == "leg-wy") | "\(.state) \(.deadline)"')
  [ "$got" = "running 900" ] && ok "...its record running, with the --deadline of its runs" || ko "leg-wy's record: $got"
  got=$("${FWL[@]}" execution list --active) &&
    jq -e '.[] | select(.request_id == "leg-wy") | (.leg_ended_at | type == "string") and (.leg_ended_ago | type == "number")
      and (.leg_attempt != null and .leg_attempt == .history[-1].data.leg_attempt)' <<<"$got" >/dev/null &&
    ok "...the leg that opened the hold reported its end" || ko "leg-wy missing the opening leg attempt or its end"
else
  ko "the leg never waited for its worktree: $(cat "$TMP/leg-ww.out")"; kill "$lww" 2>/dev/null; touch "$TMP/leg-go"; wait "$first" "$lww" 2>/dev/null
fi
fixture_done leg-wy
wait "$lww" && [ "$(marks)" = $((n + 2)) ] && [ "$(tail -1 "$LEG_MARK")" = "$lb" ] &&
  ok "...and the leg returns at its own commit" || ko "leg-y retry: $(tail -8 "$TMP/leg-ww.out")"
fixture_done leg-y
# A leg with a slot plan, the window opened while it waits for its worktree: the plan's slot refuses
# at its admission, before its gate, and that refuses the leg -- never a fall back to the default
# slot, which a window concluded meanwhile would admit.
git -C "$lsrc" checkout -q -b planned-gate main && mkdir -p "$lsrc/.github" && printf 'slot-plan tools/plan.sh\n' > "$lsrc/.github/fleet-leg" &&
  printf '#!/bin/sh\nprintf "cpu\\n"\n' > "$lsrc/tools/plan.sh" && chmod +x "$lsrc/tools/plan.sh" &&
  git -C "$lsrc" add -A && git -C "$lsrc" commit -qm "a slot plan" && git -C "$lsrc" push -q "$lremote" planned-gate &&
  git -C "$lsrc" checkout -q main || ko "could not build the slot-plan fixture (setup)"
jq '.request_id = "leg-y3" | .worker = "leg-y3"' "$TMP/leg-y.json" > "$TMP/leg-y3.json"
setup_step "could not take the standing reservation leg-y3 (setup)" "${FWL[@]}" execution run "$TMP/leg-y3.json"
rm -f "$TMP/leg-started" "$TMP/leg-go"
leg --request leg-y3 --rev "$la" --checkout "$lco" --worktree "$ywt" -- \
  sh -c 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.2; done' x "$TMP/leg-started" "$TMP/leg-go" > "$TMP/leg-first.out" 2>&1 &
first=$!
for _ in $(seq 100); do [ -e "$TMP/leg-started" ] && break; sleep 0.2; done
n=$(marks)
"${FWL[@]}" execution leg --request leg-y3 --rev planned-gate --checkout "$lco" --worktree "$ywt" -- tools/check.sh > "$TMP/leg-ww.out" 2>&1 &
lww=$!
if leg_said "another leg is using it (lock .*); waiting up to 3600s for it$"; then
  legwin leg-wy3
  touch "$TMP/leg-go"; wait "$first" || ko "the first leg failed: $(cat "$TMP/leg-first.out")"
  wait "$lww"; lwwrc=$?
  [ "$lwwrc" = 1 ] && grep -q "^EXECUTION LEG REFUSED testbox: leg-y3 cannot run before the slot plan: .*leg-wy3" "$TMP/leg-ww.out" &&
    ! grep -q "named no kind" "$TMP/leg-ww.out" && [ "$(marks)" = "$n" ] &&
    ok "a slot plan's slot refused before its gate refuses the leg, the main slot never asked" ||
    ko "the planned leg behind a window: rc=$lwwrc runs $(marks) (from $n) -- $(cat "$TMP/leg-ww.out")"
else
  ko "the planned leg never waited for its worktree: $(cat "$TMP/leg-ww.out")"; kill "$lww" 2>/dev/null; touch "$TMP/leg-go"; wait "$first" "$lww" 2>/dev/null
fi
fixture_done leg-wy3; fixture_done leg-y3
# Drain before publishing the window. An unlisted hold takes the locks without opening
# a budget. Its command stays behind a barrier while the leg queues owning the tree.
# Releasing fillers instead could admit the leg and exercise only its ordinary gate.
drained_leg() {
  local mode="$1" root="$2" rev="$3" sha="$4" id="drain-$1" measurement="measure-$1"
  local dir="$TMP/drain-$1" outer queued lock i ready="" start rc
  local -a box
  local wait_s=25 poll_s=0.2
  if [ "$mode" = timeout ]; then wait_s=5; poll_s=8; fi
  mkdir -p "$dir"
  box=("${FWL_ENV[@]}" FLEET_SKILLS_REPO="$root" FLEET_SLOT_STATE="$dir/slots")
  jq --arg id "$id" '.request_id=$id | .worker=$id' "$TMP/leg-y.json" > "$dir/request"
  setup_step "reserve $id" "${FWL[@]}" execution run "$dir/request"
  if [ "$mode" = two ]; then
    jq --arg id "$measurement" '.request_id="second-owner" | .worker=$id' "$dir/request" > "$dir/second"
    setup_step "second standing owner" "${FWL[@]}" execution run "$dir/second"
  fi
  "${box[@]}" "$FW" execution hold --request "$measurement" --deadline 70 -- sh -c '
    touch "$1/drained"
    while [ ! -e "$1/released" ]; do sleep 0.1; done
    exec "$2" execution hold --request "$3" --worktree "$4" --rev "$5" --checkout "$6" -- true
  ' _ "$dir" "$root/issue-wave/scripts/fleet-worker.sh" "$measurement" "$ywt" "$lb" "$lco" > "$dir/outer" 2>&1 &
  outer=$!
  for i in $(seq 150); do [ -e "$dir/drained" ] && break; sleep 0.1; done
  start=$(marks)
  "${box[@]}" FLEET_SLOT_WINDOW_POLL="$poll_s" "$FW" execution leg --request "$id" --rev "$rev" --checkout "$lco" \
    --worktree "$ywt" --wait "$wait_s" --wait-window=60 -- tools/check.sh > "$TMP/leg-ww.out" 2>&1 &
  queued=$!
  lock="$ISSUE_WAVE_STATE/leg-locks/$(printf '%s' "$(cd "$(dirname "$ywt")" && pwd -P)/$(basename "$ywt")" | cksum | tr ' ' -)"
  if [ -e "$dir/drained" ] && leg_said "waiting up to ${wait_s}s for an execution slot" &&
    "$HERE/../../scripts/py" -c '
import fcntl, sys
for name in sys.argv[1:]:
    with open(name) as f:
        try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: continue
        raise SystemExit("unexpected free lock " + name)
' "$lock" "$dir/slots/testbox/slot."{1,2,3,4}; then
    ok "$mode: all slots drained while the leg owns its worktree"
  else
    ko "$mode: no overlap (setup) -- $(tail -8 "$dir/outer" "$TMP/leg-ww.out")"
  fi
  legwin "$measurement"
  for i in $(seq 100); do
    if grep -q "measurement window $measurement holds testbox" "$TMP/leg-ww.out"; then ready=yes; break; fi
    sleep 0.1
  done
  [ -n "$ready" ] && [ "$(marks)" = "$start" ] && ! grep -Eq 'held for:|observed_sha=|execution-leg: exit:' "$TMP/leg-ww.out" &&
    ok "$mode: queued leg yields before taking any slot" || ko "$mode: no queued yield -- $(tail -8 "$TMP/leg-ww.out")"
  [ -n "$ready" ] || kill "$queued" 2>/dev/null
  touch "$dir/released"
  wait "$outer" && [ -n "$ready" ] && ok "$mode: nested hold gets the released tree" || ko "$mode: nested hold -- $(tail -8 "$dir/outer")"
  if [ "$mode" = different ]; then
    git -C "$lsrc" push -q "$lremote" claude/topic:refs/heads/moving-leg || ko "advance the leg's branch"
  fi
  fixture_done "$measurement"
  wait "$queued"; rc=$?
  [ "$rc" = 0 ] && [ "$(marks)" = $((start + 1)) ] && [ "$(tail -1 "$LEG_MARK")" = "$sha" ] &&
    [ "$(grep -c "observed_sha=$sha" "$TMP/leg-ww.out")" = 1 ] && [ "$(grep -c '^execution-leg: exit: 0$' "$TMP/leg-ww.out")" = 1 ] &&
    ok "$mode: the original commit runs once after conclusion" || ko "$mode: retry rc=$rc -- $(tail -12 "$TMP/leg-ww.out")"
  [ "$mode" != two ] || fixture_done second-owner
  fixture_done "$id"
}
git -C "$lsrc" push -q "$lremote" main:refs/heads/moving-leg || ko "publish the leg's branch"
drained_leg different "$TMP/dispatcher" moving-leg "$la"
drained_leg two "$TMP/dispatcher" planned-gate "$(git -C "$lsrc" rev-parse planned-gate)"
old_box="$TMP/old-box"
if mkdir -p "$old_box" && git -C "$HERE/../.." archive -o "$TMP/old.tar" f1e92f301f69ae858ac369fefa82c3cfeccda342 lib scripts/py issue-wave/scripts &&
  tar -xf "$TMP/old.tar" -C "$old_box"; then
  drained_leg old "$old_box" "$lb" "$lb"
  # A wait shorter than the poll still has the final registry check.
  drained_leg timeout "$old_box" "$la" "$la"
else
  ko "could not extract the pre-own-checkout box"
fi
# fill_box: hold testbox's four slots, one batch each, until $TMP/leg-full-go exists; their pids in $fill.
# The first holds the GPU token, which no --cpu batch takes (#1750), the fourth the short-batch lane,
# slot 3 of 4 (#1749).
fill_box() {
  local i kind
  rm -f "$TMP"/leg-full-*
  fill=()
  for i in 1 2 3 4; do
    kind=--cpu; [ "$i" = 1 ] && kind=--gpu; [ "$i" = 4 ] && kind="--cpu --short"
    "${FWL[@]}" execution slot $kind --wait 60 -- sh -c 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.2; done' x "$TMP/leg-full-$i" "$TMP/leg-full-go" >/dev/null 2>&1 &
    fill+=($!)
  done
  for _ in $(seq 100); do [ "$(ls "$TMP"/leg-full-[1-4] 2>/dev/null | grep -c '')" = 4 ] && break; sleep 0.2; done
  [ "$(ls "$TMP"/leg-full-[1-4] 2>/dev/null | grep -c '')" = 4 ] || ko "the four fillers did not all start (setup)"
}
# A busy plan denied without a window still refuses before the main slot.
jq '.request_id = "leg-plan-busy" | .worker = "leg-plan-busy"' "$TMP/leg-y.json" > "$TMP/leg-plan-busy.json"
setup_step "reserve busy plan" "${FWL[@]}" execution run "$TMP/leg-plan-busy.json"
fill_box
expect "a busy plan never falls through to the main slot" 1 "the slot plan's slot never let its gate pass" -- \
  leg --request leg-plan-busy --rev planned-gate --checkout "$lco" --worktree "$ywt" --wait 0 --wait-window -- tools/check.sh
fixture_done leg-plan-busy
# The final gate still decides after a slot has been taken between probes.
jq '.request_id = "leg-y2" | .worker = "leg-y2"' "$TMP/leg-y.json" > "$TMP/leg-y2.json"
setup_step "could not take the standing reservation leg-y2 (setup)" "${FWL[@]}" execution run "$TMP/leg-y2.json"
n=$(marks)
env FLEET_SLOT_WINDOW_POLL=120 "${FWL[@]}" execution leg --request leg-y2 --rev "$lb" --checkout "$lco" --worktree "$ywt" -- tools/check.sh > "$TMP/leg-ww.out" 2>&1 &
lww=$!
leg_said "waiting up to 3600s for an execution slot" || ko "the standing leg did not queue for a slot (setup): $(cat "$TMP/leg-ww.out")"
legwin leg-wy2
touch "$TMP/leg-full-go"; wait "${fill[@]}"
wait "$lww"; lwwrc=$?
[ "$lwwrc" = 1 ] && grep -Eq "^EXECUTION LEG REFUSED testbox: leg-y2 cannot run before the runner: (it is suspended by measurement window leg-wy2|measurement leg-wy2 is outstanding on testbox)" "$TMP/leg-ww.out" &&
  [ "$(marks)" = "$n" ] && ok "a window that opens while the leg queues for a slot refuses it at its gate, naming the window, nothing run" ||
  ko "the queued leg behind a window: rc=$lwwrc runs $(marks) (from $n) -- $(cat "$TMP/leg-ww.out")"
grep -F '"request":"leg-y2"' "$LEG_BATCHES" > "$TMP/leg-y2.logged"; [ $? = 1 ] && ok "...and no line in the batch log" ||
  ko "a leg refused at its gate is logged: $(cat "$TMP/leg-y2.logged")"
fixture_done leg-wy2; fixture_done leg-y2
# THE GATE after the slot's own wait (ludics#1620): a record rebound while its leg queues for a slot is
# refused there, nothing run, rather than running the commit the registry no longer holds it to.
lreq leg-rb testbox correctness "$la"
fill_box
n=$(marks)
leg --request leg-rb --rev "$la" --checkout "$lco" --worktree "$lwt" -- tools/check.sh > "$TMP/leg-rb.out" 2>&1 &
lrb=$!
for _ in $(seq 150); do grep -q "waiting up to 3600s for an execution slot" "$TMP/leg-rb.out" 2>/dev/null && break; sleep 0.2; done
grep -q "waiting up to 3600s for an execution slot" "$TMP/leg-rb.out" && ok "a leg queues for a slot on a full box (setup)" ||
  ko "the leg did not queue for a slot: $(cat "$TMP/leg-rb.out")"
jq -n --arg sha "$lb" '{request_id:"leg-rb", evidence:"rebased; the worker reported its new head", rebound_revision:$sha}' > "$TMP/leg-rb-rebind.json"
setup_step "could not rebind leg-rb (setup)" "${FWL[@]}" execution rebind "$TMP/leg-rb-rebind.json"
touch "$TMP/leg-full-go"; wait "${fill[@]}"
wait "$lrb"; lrbrc=$?
[ "$lrbrc" = 1 ] && grep -q "^EXECUTION LEG REFUSED testbox: leg-rb changed before the runner: it was rebound to $lb, not $la: run the leg with --rev $lb; nothing ran$" "$TMP/leg-rb.out" &&
  [ "$(marks)" = "$n" ] && ! grep -q "execution-leg: exit:" "$TMP/leg-rb.out" &&
  ok "...and a rebind while it queued refuses it at its gate, after the slot's wait, nothing run" ||
  ko "the rebound leg: rc=$lrbrc runs $(marks) (from $n) -- $(cat "$TMP/leg-rb.out")"
fixture_done leg-rb
unset LEG_MARK
}

section "prs (the supervision read)" && {
# ludics-lite#405: one line per open PR, from ship-pr's pr-review.sh (stubbed: SHIM_PRS).
P="$TMP/prs"; mkdir -p "$P"; export SHIM_PRS="$P"
cp "$HERE/../../lib/ludics/prreview/mergebuild.py" "$TMP/dispatcher/lib/ludics/prreview/" || ko "could not install mergebuild.py (setup)"
now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
jq -n --arg now "$now" '[
  {number: 12, title: "second\tPR", headRefName: "claude/issue-12", headRefOid: "c12", createdAt: "2026-09-01T00:00:00Z", isDraft: true,
   closingIssuesReferences: [{number: 12, repository: {name: "r", owner: {login: "o"}}}]},
  {number: 7, title: "first PR", headRefName: "claude/issue-7", headRefOid: "c7", createdAt: $now, isDraft: false,
   closingIssuesReferences: [{number: 7, repository: {name: "other", owner: {login: "o"}}}]},
  {number: 9, title: "", headRefName: "claude/issue-9", headRefOid: "c9", createdAt: $now, isDraft: false, closingIssuesReferences: []}]' > "$P/list.json"
echo 6 > "$P/rounds-12"; echo 2 > "$P/rounds-7"
printf '0\ngreen — 3 build checks passed\nchecks: verdict=green\n' > "$P/checks-12"
printf '4\nNO VERDICT YET — still running\nchecks: verdict=pending\n' > "$P/checks-7"
printf '0\nABSENT — no build check ran on this commit: x\nchecks: verdict=absent\n' > "$P/checks-9"
echo "2026-09-02T00:00:00Z" > "$P/date-c12"; echo "$now" > "$P/date-c7"
expect "prs flags a PR at five or more rounds, exit 1" 1 "o/r#12 rounds=6 confirms=0 ci=green branch=unread head=[0-9]*d[0-9]*h draft claude/issue-12: second.tPR -- CONVERGE: 6 review rounds with findings (flag at 5)" -- "$FW" prs o/r
grep -q "^o/r#7 rounds=2 confirms=0 ci=pending branch=unread head=[01]m claude/issue-7: first PR$" <<<"$out" && ok "...a PR under the flag gets its line, no note, age from the newer of commit and creation" || ko "PR 7's line: $out"
# ludics#1050: a heartbeat read through `tail` lost its first PR line; the last line names them all.
[ "$(tail -n 1 <<<"$out")" = "PRS o/r: 3 open PRs listed above: #7 #9 #12" ] &&
  ok "...and the read's last line names every PR it printed, in order" || ko "the closing tally: $out"
[ "$(tail -n 2 <<<"$out" | head -n 1)" = "PRS o/r: CONVERGE due: #12" ] &&
  ok "...and the line above it names the PR due, for the heartbeat's converge wake" || ko "the due line: $out"
grep -q "^o/r#9 rounds=? confirms=? ci=absent branch=unread head=[01]m claude/issue-9: -$" <<<"$out" && ok "...an unread count reads as ?, never as 0, and an unread commit date leaves the age to the creation time" || ko "PR 9's line: $out"
[ "$(grep -o '^o/r#[0-9]*' <<<"$out" | tr '\n' ' ')" = "o/r#7 o/r#9 o/r#12 " ] && ok "...in PR order" || ko "order: $out"
grep -q "rounds o/r#12 threshold=${SHIP_PR_ROUND_THRESHOLD:-unset}\$" "$P/calls" && grep -q "^retry --read --budgeted pr list --repo o/r --state open .*isCrossRepository" "$P/calls" && ok "...through pr-review.sh, the repo spelled out in every read, ship-pr's round threshold passed through (ludics#1653)" || ko "calls: $(cat "$P/calls")"
expect "--flag-at raises the flag; an unread count alone exits 4" 4 "o/r#9 rounds=?" -- "$FW" prs o/r --flag-at 7
grep -q CONVERGE <<<"$out" && ko "a PR under --flag-at was flagged: $out" || ok "...and nothing is flagged under it"
# ludics#1543: the peer-confirm round, read off pr-review.sh rounds' confirm line (it counts the PR's
# confirm checkpoint posts on the comments feed it reads), beside the review rounds. PR 9 gets a
# readable count here, so the exit is this case's own; PR 12 (confirms=0) is the negative control.
echo 1 > "$P/rounds-9"
echo "confirms: n=2" > "$P/confirms-7"
expect "prs shows a PR's peer-confirm round off the rounds confirm line; under the flag, exit 0" 0 "^o/r#7 rounds=2 confirms=2 ci=pending branch=unread head=[01]m claude/issue-7: first PR$" -- "$FW" prs o/r --flag-at 7
echo "confirms: n=3" > "$P/confirms-7"
expect "...and flags it at the third, exit 1" 1 "^o/r#7 rounds=2 confirms=3 ci=pending branch=unread head=[01]m claude/issue-7: first PR -- CONVERGE: 3 peer-confirm rounds (flag at 3): read the confirm thread before the next round$" -- "$FW" prs o/r --flag-at 7
[ "$(tail -n 2 <<<"$out" | head -n 1)" = "PRS o/r: CONVERGE confirms due: #7" ] && grep -q "^o/r#12 rounds=6 confirms=0 ci=green .*second.tPR$" <<<"$out" &&
  ok "...named on its own due line, and a PR with no confirm reads confirms=0, unflagged" || ko "confirms due line: $out"
expect "...beside a review-rounds due line, which keeps its PR-numbers-only shape" 1 "^PRS o/r: CONVERGE due: #12$" -- "$FW" prs o/r
[ "$(tail -n 3 <<<"$out" | head -n 1)" = "PRS o/r: CONVERGE confirms due: #7" ] && ok "...the confirms line above it" || ko "two due lines: $out"
mv "$P/rounds-7" "$P/rounds-7.kept"
expect "a review count the helper could not make still shows and flags a confirm round it read, exit 1" 1 "^o/r#7 rounds=? confirms=3 ci=pending .* -- CONVERGE: 3 peer-confirm rounds" -- "$FW" prs o/r --flag-at 7
mv "$P/rounds-7.kept" "$P/rounds-7"
echo "confirms: n=unknown" > "$P/confirms-7"
expect "an unread confirm round is confirms=?, exit 4, never 0" 4 "^o/r#7 rounds=2 confirms=? ci=pending " -- "$FW" prs o/r --flag-at 7
echo "-" > "$P/confirms-7"
expect "...as is a rounds read with no confirm line" 4 "^o/r#7 rounds=2 confirms=? ci=pending " -- "$FW" prs o/r --flag-at 7
rm -f "$P/confirms-7" "$P/rounds-9"
# A merge build running in this box's slot shows on its PR's line, elapsed and bound, read from the
# holder record merge's wrapper writes (#982): a real slot, the shape mergebuild.build_of reads.
prs_slot() { # <log> <words after the status path...>
  local log="$1"; shift
  env FLEET_BOXES="testbox other" "$FW" execution slot --cpu --deadline 300 -- \
    sh -c 'sleep 45.982' merge-build 'the build' "$TMP/prs-build.log" "$TMP/prs-build.status" "$@" > "$log" 2>&1 &
  prs_pid=$!
  local i
  for i in $(seq 40); do grep -q ' held' "$log" 2>/dev/null && return 0; sleep 0.25; done
  ko "the merge-build fixture took no slot: $(cat "$log")"
}
prs_slot "$TMP/prs-slot.log" o/r#7
expect "prs shows a merge build running in this box's slot" 1 "o/r#7 rounds=2 confirms=0 ci=pending branch=unread head=[01]m merge-build=[0-9]*s/300s claude/issue-7: first PR" -- "$FW" prs o/r
[ "$(grep -c merge-build= <<<"$out")" = 1 ] && ok "...on its own PR's line alone" || ko "merge-build on other lines: $out"
kill "$prs_pid" 2>/dev/null; wait "$prs_pid" 2>/dev/null
expect "...and not once it ended, though the slot's file keeps the record" 1 "o/r#7 rounds=2 confirms=0 ci=pending branch=unread head=[01]m claude/issue-7: first PR" -- "$FW" prs o/r
grep -q merge-build= <<<"$out" && ko "a finished build was shown: $out" || ok "...nowhere"
prs_slot "$TMP/prs-slot.log"
expect "...and a dry run's build names no PR" 1 "o/r#7 rounds=2 confirms=0 ci=pending branch=unread head=[01]m claude/issue-7: first PR" -- "$FW" prs o/r
kill "$prs_pid" 2>/dev/null; wait "$prs_pid" 2>/dev/null
# A merge build queued for this box's one slot shows on its own line, from its waiting record's
# argv (#982). The config's command is past the record's 300-character text, so its PR would be
# cut from that text; the holder is another PR's build.
prs_slot "$TMP/prs-slot.log" o/r#9
env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=1" "$FW" execution slot --cpu --wait 60 --deadline 300 -- \
  sh -c 'sleep 45.982' merge-build "$(printf 'x%.0s' $(seq 400))" "$TMP/prs-build.log" "$TMP/prs-build.status" o/r#7 > "$TMP/prs-wait.log" 2>&1 &
prs_wait=$!
for i in $(seq 40); do
  env FLEET_BOXES="testbox other" "$FW" execution slot --holders 2>/dev/null | grep -q '"event":"waiting"' && break
  sleep 0.25
done
expect "prs shows a merge build waiting for a slot, on its own PR's line" 4 "o/r#7 rounds=2 confirms=0 ci=pending branch=unread head=[01]m merge-build=waiting(slot,[0-9]*s) claude/issue-7: first PR" -- env FLEET_BOX_CORRECTNESS_SLOTS="testbox=1" "$FW" prs o/r --flag-at 7
grep -q "^o/r#9 .*merge-build=[0-9]*s/300s" <<<"$out" && ok "...beside the build that holds the slot" || ko "the holder's line: $out"
kill "$prs_wait" 2>/dev/null; wait "$prs_wait" 2>/dev/null
expect "...and not once it stopped waiting" 4 "o/r#7 rounds=2 confirms=0 ci=pending branch=unread head=[01]m claude/issue-7: first PR" -- "$FW" prs o/r --flag-at 7
kill "$prs_pid" 2>/dev/null; wait "$prs_pid" 2>/dev/null
expect "a list that reaches its cap says PRs past it are not shown, exit 4" 4 "PRS INCOMPLETE o/r: the list reached its cap of 3 open PRs" -- env FLEET_PRS_LIMIT=3 "$FW" prs o/r --flag-at 7
grep -q "^o/r#12 rounds=6" <<<"$out" && ok "...and still lists what it read" || ko "a capped list dropped its rows: $out"
# Only the trailers are read (ludics-lite#423): the prose may be reworded, and a trailer that is
# missing, malformed or at odds with the exit status reads as unknown -- never as green. The old
# scrape read a reworded ABSENT line under exit 0 as ci=green.
cp "$P/list.json" "$P/list-full.json"
jq '[.[] | select(.number == 9)]' "$P/list-full.json" > "$P/list.json"
probe() { # <rounds file> <checks file>: PR 9's line from those fixtures
  printf '%b' "$1" > "$P/rounds-9"; printf '%b' "$2" > "$P/checks-9"
  out=$("$FW" prs o/r 2>&1); rc=$?
}
probe '3\n' '0\nnothing ran on this commit -- x\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=unknown " <<<"$out" && ok "a reworded ABSENT line with no trailer is ci=unknown, exit 4, never green" || ko "no checks trailer (exit $rc): $out"
probe '3\n' '0\nnothing ran on this commit -- x\nchecks: verdict=absent\n'
[ "$rc" -eq 0 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=absent " <<<"$out" && ok "...and with its trailer it is ci=absent, whatever the prose says" || ko "reworded prose, absent trailer (exit $rc): $out"
for agreement in current behind unread; do
  probe '3\n' "0\ngreen -- 3 passed\nchecks: verdict=green branch=$agreement\n"
  [ "$rc" -eq 0 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=green branch=$agreement " <<<"$out" && ok "prs shows branch=$agreement beside green CI" || ko "branch=$agreement (exit $rc): $out"
done
probe '3\n' '0\ngreen -- 3 passed\nchecks: verdict=red\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=unknown " <<<"$out" && ok "a verdict its exit status cannot carry is ci=unknown" || ko "0:red (exit $rc): $out"
probe '3\n' '0\ngreen -- 3 passed\nchecks: verdict=green extra\n'
[ "$rc" -eq 4 ] && grep -q " ci=unknown " <<<"$out" && ok "a malformed checks trailer is ci=unknown" || ko "malformed checks trailer (exit $rc): $out"
probe '3\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n  a line after it\n'
[ "$rc" -eq 4 ] && grep -q " ci=unknown " <<<"$out" && ok "a checks trailer that is not the last line is not read" || ko "trailer not last (exit $rc): $out"
# ludics#753: a head held by a job that never got a runner says so in the trailer's runners=
# field, and prs shows it on the pending verdict; the field on any other verdict is at odds.
probe '3\n' '4\nNO RUNNER  build\nchecks: verdict=unjudged runners=no-runner\n'
[ "$rc" -eq 0 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=pending(no-runner) " <<<"$out" && ok "a runner-less job shows as ci=pending(no-runner), exit unchanged" || ko "runners field (exit $rc): $out"
probe '3\n' '4\nx\nchecks: verdict=pending runners=no-runner,never-started\n'
[ "$rc" -eq 0 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=pending(no-runner,never-started) " <<<"$out" && ok "...both kinds in the trailer's order" || ko "both kinds (exit $rc): $out"
probe '3\n' '0\ngreen -- 3 passed\nchecks: verdict=green runners=no-runner\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=unknown " <<<"$out" && ok "...and a runners field beside a settled verdict is ci=unknown" || ko "green with runners (exit $rc): $out"
probe '3\n' '4\nx\nchecks: verdict=pending runners=asleep\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=unknown " <<<"$out" && ok "...as is a kind outside the field's vocabulary" || ko "unknown kind (exit $rc): $out"
probe '3\n-\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=? confirms=? ci=green " <<<"$out" && ok "a count with no rounds trailer is rounds=?, even under readable prose" || ko "no rounds trailer (exit $rc): $out"
probe '3\nrounds: n=6 threshold=off first=0\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 1 ] && grep -q "^o/r#9 rounds=6 confirms=0 ci=green .*CONVERGE" <<<"$out" && ok "...and the count is the trailer's, not the prose's" || ko "trailer count (exit $rc): $out"
probe '3\nrounds: n=6 threshold=off\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=? " <<<"$out" && ok "a rounds trailer without round 1's size is not read" || ko "no first= (exit $rc): $out"
# ludics-lite#650: round 3 is due after a round 1 of five or more inline findings, round 5 otherwise.
probe '3\nrounds: n=3 threshold=off first=5\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 1 ] && grep -q "^o/r#9 rounds=3 confirms=0 ci=green .* -- CONVERGE: 3 review rounds with findings after a round 1 of 5 (flag at 3 after 5 or more)" <<<"$out" && ok "a large round 1 is flagged at round 3" || ko "early flag (exit $rc): $out"
probe '3\nrounds: n=4 threshold=off first=4\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 0 ] && ! grep -q CONVERGE <<<"$out" && ok "...and a smaller one waits for round 5" || ko "small round 1 (exit $rc): $out"
probe '3\nrounds: n=4 threshold=off first=unknown\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=4 confirms=0 ci=green " <<<"$out" && ! grep -q CONVERGE <<<"$out" && ok "...and an unread round 1 is exit 4, no flag" || ko "unread round 1 (exit $rc): $out"
# ludics#1653: the trailer's threshold is ship-pr's cap; each round past it is due on a line of its own.
probe '3\nrounds: n=6 threshold=6 first=0\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 1 ] && ! grep -q "cap" <<<"$out" && ok "a PR at ship-pr's cap is not past it" || ko "at the cap (exit $rc): $out"
probe '3\nrounds: n=8 threshold=6 first=0\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 1 ] && grep -q "^o/r#9 rounds=8 .* -- CONVERGE: round 8 past ship-pr's 6-round cap: " <<<"$out" &&
  grep -qx "PRS o/r: CONVERGE past the 6-round cap: #9/8" <<<"$out" && ok "...one past it is named with its round" || ko "past the cap (exit $rc): $out"
probe '3\nrounds: n=6 threshold=6x first=0\n' '0\ngreen -- 3 passed\nchecks: verdict=green\n'
[ "$rc" -eq 4 ] && grep -q "^o/r#9 rounds=? " <<<"$out" && ok "a rounds trailer with a malformed threshold is not read" || ko "malformed threshold (exit $rc): $out"
echo '{}' > "$P/list.json"
expect "an open-PR list of another shape is REFUSED, exit 1" 1 "^PRS REFUSED: the open-PR list of o/r did not parse" -- "$FW" prs o/r
rm "$P/list.json" "$P/list-full.json"
expect "an open-PR list that never answered is UNREACHABLE, exit 4" 4 "PRS UNREACHABLE: the open PRs of o/r did not answer" -- "$FW" prs o/r
echo "quota hold until 12:00:00Z" > "$P/held"
expect "...and one the polling budget holds says so, exit 4 too (ludics#1628)" 4 "^PRS UNREACHABLE: the open PRs of o/r did not answer (held by the polling budget: quota hold until 12:00:00Z)$" -- "$FW" prs o/r
rm "$P/held"
expect "prs needs an owner/repo" 2 "prs: <owner/repo> required" -- "$FW" prs
expect "prs refuses a zero --flag-at" 2 "positive number of rounds" -- "$FW" prs o/r --flag-at 0
# --wave: the wave's issues are the ones its execution records name.
need_lease
jq -n --arg now "$now" '[{number: 7, title: "first PR", headRefName: "claude/issue-7", headRefOid: "c7", createdAt: $now, isDraft: false,
  closingIssuesReferences: [{number: 7, repository: {name: "other", owner: {login: "o"}}}]},
  {number: 12, title: "second", headRefName: "claude/issue-12", headRefOid: "c12", createdAt: $now, isDraft: false,
  closingIssuesReferences: [{number: 12, repository: {name: "r", owner: {login: "o"}}}]}]' > "$P/list.json"
jq -n '{request_id:"prs-7", wave:"wv", worker:"prs-7", transport:"subagent", issue:"o/other#7", purpose:"prs fixture",
  agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness", standing:true, checkout:"/wt/fixture"}' > "$TMP/prs-7.json"
setup_step "could not reserve prs-7 (setup)" env FLEET_BOXES="testbox other" "$FW" execution reserve "$TMP/prs-7.json"
xref() { # <issue file suffix> <PR source repo> <number...>: one cross-reference page naming those PRs
  local f="$P/xref-$1" r="$2"; shift 2
  printf '%s\n' "$@" | jq -n --arg r "$r" '{data: {repository: {issue: {timelineItems: {pageInfo: {hasNextPage: false, endCursor: null},
    nodes: ([inputs | {source: {__typename: "PullRequest", number: tonumber, repository: {nameWithOwner: $r}}}] + [{source: {__typename: "Issue"}}])}}}}}' > "$f"
}
xref o-other-7 o/elsewhere 12
: > "$P/calls"
expect "--wave keeps the PRs closing an issue its records name" 0 "^o/r#7 rounds=2" -- "$FW" prs o/r --wave wv
grep -q "o/r#12" <<<"$out" && ko "a PR of no wave issue was listed: $out" || ok "...and drops the rest, a PR of another repository referencing the issue included"
grep -q "^retry --read --budgeted api graphql --paginate -f query=.*CROSS_REFERENCED_EVENT.* -f owner=o -f name=other -F number=7 " "$P/calls" && [ "$(grep -c CROSS_REFERENCED_EVENT "$P/calls")" = 1 ] \
  && ok "...through one cross-reference read of the wave issue" || ko "cross-reference calls: $(grep graphql "$P/calls")"
grep -q '^retry --read --budgeted api graphql --paginate .*closingIssuesReferences.* -F number=7 ' "$P/calls" &&
  ! grep -q '^retry --read --budgeted pr list .*closingIssuesReferences' "$P/calls" &&
  ok "...closing references use GraphQL, never gh 2.46's unsupported JSON field" || ko "closing-reference calls: $(cat "$P/calls")"
# A wave PR for one item of a multi-item issue says `Refs #N` and closes nothing (lukstafi/ludics-lite#655).
xref o-other-7 O/R 12
expect "--wave keeps a PR that only references a wave issue" 0 "^o/r#12 rounds=6 " -- "$FW" prs o/r --wave wv --flag-at 7
grep -q "^o/r#7 rounds=2" <<<"$out" && ok "...beside the one closing it" || ko "the closing PR went missing: $out"
printf 'exit 3\n' > "$P/xref-o-other-7"
expect "a cross-reference read that does not answer is UNREACHABLE, exit 4, never a silently narrower list" 4 "^PRS UNREACHABLE: the cross-references of o/other#7 did not answer" -- "$FW" prs o/r --wave wv --flag-at 7
grep -q "^o/r#7 rounds=2" <<<"$out" && ok "...and still lists the PR it can name" || ko "the closing PR went missing: $out"
printf 'exit 1\n' > "$P/xref-o-other-7"
expect "a refused cross-reference read is REFUSED, exit 1" 1 "^PRS REFUSED: the cross-references of o/other#7 were refused (pr-review.sh exit 1)" -- "$FW" prs o/r --wave wv --flag-at 7
printf '{"data": {"repository": {"issue": null}}}\n' > "$P/xref-o-other-7"
expect "a cross-reference page of another shape is REFUSED, exit 1" 1 "^PRS REFUSED: the cross-references of o/other#7 did not parse" -- "$FW" prs o/r --wave wv --flag-at 7
jq '[.[] | select(.number == 7)]' "$P/list.json" > "$P/list-7.json" && mv "$P/list-7.json" "$P/list.json"
: > "$P/calls"
expect "with every open PR kept by its closing references, nothing more is read" 0 "^o/r#7 rounds=2" -- "$FW" prs o/r --wave wv
grep -q CROSS_REFERENCED_EVENT "$P/calls" && ko "a cross-reference read with nothing to find: $(cat "$P/calls")" || ok "...no cross-reference read"
expect "--wave with no records is refused, not read as an empty wave" 1 "no execution record names wave nowave" -- "$FW" prs o/r --wave nowave
fixture_done prs-7
# A post-wave task has no issue of its own (lukstafi/ludics-lite#664): its records name none, and its
# PR may reference nothing, so --wave finds it by its worker's branch. A placeholder is refused.
jq -n '{request_id:"prs-p", wave:"wvp", worker:"wvp-p1t2", transport:"subagent", purpose:"post-wave task p1t2",
  agent_host:"testbox", execution_host:"testbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness", standing:true, checkout:"/wt/fixture"}' > "$TMP/prs-p.json"
jq '.request_id = "prs-q" | .issue = "o/r#post-1"' "$TMP/prs-p.json" > "$TMP/prs-q.json"
expect "reserve refuses an issue that names no issue" 1 "issue 'o/r#post-1' is not one issue spelled owner/name#N" -- \
  env FLEET_BOXES="testbox other" "$FW" execution reserve "$TMP/prs-q.json"
setup_step "could not reserve prs-p without an issue (setup)" env FLEET_BOXES="testbox other" "$FW" execution reserve "$TMP/prs-p.json"
jq -n --arg now "$now" '[{number: 7, title: "post-wave PR", headRefName: "claude/wvp-p1t2", headRefOid: "c7", createdAt: $now, isDraft: false,
  isCrossRepository: false, closingIssuesReferences: []},
  {number: 12, title: "second", headRefName: "claude/xwvp-p1t2", headRefOid: "c12", createdAt: $now, isDraft: false, isCrossRepository: false,
   closingIssuesReferences: []},
  {number: 9, title: "fork", headRefName: "claude/wvp-p1t2", headRefOid: "c9", createdAt: $now, isDraft: false, isCrossRepository: true,
   closingIssuesReferences: []}]' > "$P/list.json"
: > "$P/calls"
expect "--wave keeps a PR on a branch of a worker its records name, with no issue to read" 0 "^o/r#7 rounds=2 .* claude/wvp-p1t2: post-wave PR$" -- "$FW" prs o/r --wave wvp --flag-at 7
grep -q "o/r#12" <<<"$out" && ko "a branch that only contains the worker's name was kept: $out" || ok "...and drops a branch whose last component is another name"
grep -q "o/r#9" <<<"$out" && ko "a fork's branch of the worker's name was kept: $out" || ok "...and a fork's branch of the same name"
grep -q CROSS_REFERENCED_EVENT "$P/calls" && ko "a cross-reference read for a wave naming no issue: $(cat "$P/calls")" || ok "...with no cross-reference read"
expect "...and only in the repository the worker's records name" 0 "^PRS o/other: no open PRs closing or referencing an issue of wave wvp, or on a branch of its workers$" -- "$FW" prs o/other --wave wvp
fixture_done prs-p
unset SHIM_PRS
rm "$TMP/dispatcher/lib/ludics/prreview/mergebuild.py"
}

section "last-pushed" && {
# A different clone advances the remote alone. A sibling worktree's fetch then advances the
# tracking ref shared with the worker, past both of its recorded pushes (ludics#1642).
lp="$TMP/last-pushed"
git init -q --bare "$lp.git" && git init -q -b wave/topic "$lp" &&
  git -C "$lp" remote add origin "$lp.git" &&
  git -C "$lp" commit -q --allow-empty -m first && git -C "$lp" push -q origin wave/topic &&
  git -C "$lp" commit -q --allow-empty -m second && git -C "$lp" push -q origin wave/topic &&
  pushed=$(git -C "$lp" rev-parse HEAD) &&
  git -C "$lp" commit -q --allow-empty -m local &&
  git clone -q -b wave/topic "$lp.git" "$lp-other" &&
  git -C "$lp-other" commit -q --allow-empty -m other && git -C "$lp-other" push -q origin wave/topic &&
  [ "$(git -C "$lp" rev-parse origin/wave/topic)" = "$pushed" ] &&
  git -C "$lp" worktree add -q --detach "$lp-sibling" && git -C "$lp-sibling" fetch -q origin &&
  [ "$(git -C "$lp" rev-parse origin/wave/topic)" = "$(git -C "$lp-other" rev-parse HEAD)" ] ||
  ko "last-pushed: move the shared tip (setup)"
out=$(cd "$lp" && "$FW" last-pushed wave/topic) && [ "$out" = "$pushed" ] &&
  ok "last-pushed prints only the second push after a sibling fetch" ||
  ko "last-pushed: wanted $pushed, got $out; log: $(git -C "$lp" reflog show --format='%H %gs' origin/wave/topic)"
}

section "sibling-scan (a new scan on the open sibling heads)" && {
# ludics#1041/#1034: a scan-adding PR runs its scan on every open sibling's head merged with its
# branch. A fixture remote holds the PR refs (refs/pull/<N>/head) the verb fetches; the open-PR
# list is SHIM_PRS's list.json, as for prs. The scan forbids the word FORBIDDEN in a *.txt file.
S="$TMP/sib"; mkdir -p "$S"; export SHIM_PRS="$S"
git init -q --bare "$S/remote.git" && git -C "$S/remote.git" symbolic-ref HEAD refs/heads/main
sib_pr() { # <n> <branch> <from>: commit what the caller staged as PR n's head, on its PR ref and branch
  git commit -qm "PR $1" && git push -q origin "HEAD:refs/pull/$1/head" "HEAD:refs/heads/$2" && git checkout -q "$3"
}
git clone -q "$S/remote.git" "$S/seed" 2>/dev/null
( cd "$S/seed" && git checkout -q -b main && echo base > a.txt && git add a.txt && git commit -qm base && git push -q origin main \
  && git checkout -q -b sib-clean main && echo fine > clean.txt && git add clean.txt && sib_pr 7 sib-clean main \
  && git push -q origin "sib-clean:refs/pull/19/head" \
  && git checkout -q -b sib-hit main && echo FORBIDDEN > bad.txt && git add bad.txt && sib_pr 9 sib-hit main \
  && git push -q origin :refs/heads/sib-hit \
  && git checkout -q -b sib-old main && echo sib11 > a.txt && git add a.txt && sib_pr 11 sib-old main \
  && echo main2 > a.txt && git commit -qam main2 && git push -q origin main \
  && git checkout -q -b sib-rival main && echo 'exit 0' > scan.sh && git add scan.sh && sib_pr 13 sib-rival main
) || ko "sibling-scan fixture: the sibling heads (setup)"
# PR 9 merged mid-loop: its branch is gone, its PR ref is not. PR 11 predates main2 on the same line
# (the merge conflicts, the scan's own commit picks clean); PR 13 adds a scan.sh of its own (both do).
git clone -q "$S/remote.git" "$S/work" && git -C "$S/work" checkout -q -b scan origin/main
printf '%s\n' 'bad=0' 'for f in *.txt; do if grep -q FORBIDDEN "$f"; then echo "scan hit: $f"; bad=1; fi; done' 'exit $bad' > "$S/work/scan.sh"
git -C "$S/work" add scan.sh && git -C "$S/work" commit -qm "the new scan" || ko "sibling-scan fixture: the scan branch (setup)"
sib_list() { # <n>...: list.json naming these PRs (5 is the scan branch's own; 7 is listed stale;
  # 19 is a fork's PR from a branch of the scan branch's name, at PR 7's head)
  local n branch oid cross rows=""
  for n in "$@"; do
    cross=false
    case "$n" in 5) branch=scan ;; 7) branch=sib-clean ;; 9) branch=sib-hit ;; 11) branch=sib-old ;; 13) branch=sib-rival ;; 19) branch=scan cross=true ;; *) branch=gone-$n ;; esac
    oid=$(git -C "$S/remote.git" rev-parse -q --verify "refs/pull/$n/head" || echo "c$n")
    [ "$n" = 7 ] && oid=stale7
    rows="$rows${rows:+,}{\"number\":$n,\"title\":\"PR $n\",\"headRefName\":\"$branch\",\"headRefOid\":\"$oid\",\"createdAt\":\"2026-11-01T00:00:00Z\",\"isDraft\":false,\"isCrossRepository\":$cross,\"closingIssuesReferences\":[]}"
  done
  printf '[%s]\n' "$rows" > "$S/list.json"
}
mkdir -p "$S/tmp"   # the default scratch (its logs are kept) lands in the suite's own TMP
sib() { (cd "$S/work" && TMPDIR="$S/tmp" "$FW" sibling-scan "$@"); }
sib_list 5 7 9 11 13
expect "sibling-scan names each sibling head clean, hit or unchecked; an unchecked head exits 4" 4 \
  "^SIBLING-SCAN DONE o/r clean=o/r#7,o/r#11 hit=o/r#9 unchecked=o/r#13 skipped=o/r#5$" -- sib o/r -- sh scan.sh
grep -q "^SIBLING-SCAN o/r scan=$(git -C "$S/work" rev-parse scan) branch=scan base=$(git -C "$S/work" rev-parse origin/main) heads=4 worktree=$S/tmp/sibling-scan\.[^/]*/worktree logs=$S/tmp/sibling-scan\.[^/]*/logs$" <<<"$out" \
  && ok "...after a header naming the scan revision, the base and where it all runs" || ko "header: $out"
grep -q "^SIBLING-SCAN SKIPPED o/r#5: the scan branch's own PR (scan)$" <<<"$out" && ok "...skipping the scan branch's own PR by name" || ko "own PR: $out"
grep -q "^SIBLING-SCAN CLEAN o/r#7 head=$(git -C "$S/remote.git" rev-parse refs/pull/7/head) (listed stale7: it moved since the list) merged=[0-9a-f]* via=merge log=" <<<"$out" \
  && ok "...a clean head merged, its fetched SHA recorded, and a head that moved since the list said" || ko "PR 7: $out"
grep -q "^SIBLING-SCAN HIT o/r#9 exit=1 head=$(git -C "$S/remote.git" rev-parse refs/pull/9/head) merged=.* via=merge .* -- branch sib-hit: PR 9$" <<<"$out" \
  && grep -q "^  scan hit: bad.txt$" <<<"$out" && ok "...a hit named with its branch and the scan's last lines, fetched by its PR ref though its branch is deleted" || ko "PR 9: $out"
grep -q "^SIBLING-SCAN CLEAN o/r#11 .* via=cherry-pick " <<<"$out" && ok "...a head the merge conflicts with takes the cherry-pick of the scan branch's own commits" || ko "PR 11: $out"
grep -q "^SIBLING-SCAN UNCHECKED o/r#13 head=[0-9a-f]*: merge conflicts in scan.sh, and the cherry-pick of its changes past --base too: conflicts in scan.sh -- branch sib-rival: PR 13$" <<<"$out" \
  && ok "...and one neither gets past is UNCHECKED, never clean" || ko "PR 13: $out"
[ -z "$(git -C "$S/work" status --porcelain)" ] && [ "$(git -C "$S/work" symbolic-ref --short HEAD)" = scan ] \
  && [ "$(git -C "$S/work" worktree list --porcelain | grep -c '^worktree ')" = 1 ] \
  && ok "...leaving the caller's checkout as it was and no scratch worktree behind" || ko "work after the scan: $(git -C "$S/work" status --porcelain; git -C "$S/work" worktree list)"
sib_list 7 9 11
expect "...hits alone exit 1" 1 "^SIBLING-SCAN DONE o/r clean=o/r#7,o/r#11 hit=o/r#9 unchecked=- skipped=-$" -- sib o/r -- sh scan.sh
sib_list 5 7 11
expect "...and every head checked clean exits 0" 0 "^SIBLING-SCAN DONE o/r clean=o/r#7,o/r#11 hit=- unchecked=- skipped=o/r#5$" -- sib o/r -- sh scan.sh
sib_list 5 19
expect "...and a fork's PR from a branch of the scan branch's name is a sibling, scanned" 0 "^SIBLING-SCAN DONE o/r clean=o/r#19 hit=- unchecked=- skipped=o/r#5$" -- sib o/r -- sh scan.sh
sib_list 7 8 9   # PR 8 has no ref on the remote: its fetch fails, in PR order before 9
expect "a failed fetch stops the check with git's error" 4 "^SIBLING-SCAN FETCH FAILED o/r#8: git fetch origin refs/pull/8/head: .*refs/pull/8/head" -- sib o/r -- sh scan.sh
grep -q "^SIBLING-SCAN NOT CHECKED o/r#9: the check stopped at o/r#8$" <<<"$out" && grep -q " clean=o/r#7 hit=- unchecked=o/r#8,o/r#9 " <<<"$out" \
  && ok "...and every head after it is NOT CHECKED, never skipped" || ko "after the failed fetch: $out"
sib_list 7
expect "--worktree makes a scratch worktree and keeps it" 0 "worktree=$S/scratch " -- sib o/r --worktree "$S/scratch" -- sh scan.sh
echo leftover > "$S/scratch/untracked.txt"; echo dirty >> "$S/scratch/a.txt"
expect "...and reuses it, reset and cleaned" 0 "^SIBLING-SCAN CLEAN o/r#7 " -- sib o/r --worktree "$S/scratch" -- sh -c '[ ! -e untracked.txt ] && ! grep -q dirty a.txt'
expect "...but never a worktree sibling-scan did not make" 4 "^SIBLING-SCAN UNCHECKED: --worktree $S/work was not made by sibling-scan" -- sib o/r --worktree "$S/work" -- sh scan.sh
[ -z "$(git -C "$S/work" status --porcelain)" ] && ok "...which it leaves untouched" || ko "the refused worktree changed: $(git -C "$S/work" status --porcelain)"
rm -f "$S/list.json"
expect "an open-PR list that does not answer checks nothing, exit 4" 4 "^SIBLING-SCAN UNREACHABLE: the open PRs of o/r did not answer" -- sib o/r -- sh scan.sh
expect "the scan command is required after --" 2 "the scan command goes after --" -- sib o/r
unset SHIM_PRS
}

section "refresh (execution-only boxes)" && {
need_lease
# ludics-lite#362: only launch and preflight fast-forwarded a box's skills checkout, so a box the
# fleet only EXECUTES on kept a stale one (tuf lacked `execution hold`). `refresh` is the
# preflight's own freshness function alone, and a cross-box `execution run`/`dispatch` runs it on
# the execution host after the dispatch. `other` is the second box: SHIM_SSH_LOCAL runs its far
# side here, against the same scratch checkout.
git -C "$repo" fetch -q origin && git -C "$repo" merge --ff-only -q origin/main || ko "could not bring the scratch checkout current (setup)"
upstream() { # <line>: advance the scratch origin by one commit, from a clone of its own
  [ -d "$TMP/refresh-up" ] || git clone --no-local -q -b main "$origin" "$TMP/refresh-up"
  git -C "$TMP/refresh-up" pull -q --ff-only origin main && echo "$1" >> "$TMP/refresh-up/ship-pr/SKILL.md" \
    && git -C "$TMP/refresh-up" commit -q -am "$1" && git -C "$TMP/refresh-up" push -q origin main \
    || ko "could not advance the scratch origin (setup)"
}
rreq() { # <id> [execution host] -> a reservation payload, on `other` unless named
  jq -n --arg id "$1" --arg host "${2:-other}" '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#362", purpose:"refresh fixture",
    agent_host:"testbox", execution_host:$host, repository:"o/r", requested_revision:"origin/main", kind:"correctness"}' > "$TMP/refresh-$1.json"
  printf '%s' "$TMP/refresh-$1.json"
}
FWR=(env FLEET_BOXES="testbox other" SHIM_SSH_LOCAL=other "$FW")
cur=$(git -C "$repo" rev-parse HEAD)
expect "a current checkout reports already current, and a checkout with no grammar.py as unversioned" 0 "^REFRESH OK testbox skills=${cur:0:9} grammar=unversioned (already current)$" -- "$FW" refresh testbox
printf '__pycache__\n*.tmp\n' > "$TMP/refresh-excludes"
git -C "$repo" config core.excludesFile "$TMP/refresh-excludes"
cache="$repo/__pycache__"; nested_cache="$repo/ship-pr/__pycache__"
mkdir "$cache" "$nested_cache"
touch "$cache/one.pyc" "$cache/two.pyc" "$nested_cache/three.pyc"
expect "refresh removes ignored directories of regular .pyc files" 0 "^REFRESH OK testbox" -- "$FW" refresh testbox
for removed_cache in "$cache" "$nested_cache"; do
  removed_line="REMOVED $(printf '%q' "$removed_cache") (ignored bytecode cache)"
  [ ! -e "$removed_cache" ] && [ "$(grep -cxF "$removed_line" <<<"$out")" -eq 1 ] \
    && ok "...and reports the shell-quoted directory once" || ko "missing removal or notice for $removed_line: $out"
done
# The base control also reaches the refusal cases after its cache assertions fail.
if [ -d "$cache" ]; then rm "$cache/one.pyc" "$cache/two.pyc"; rmdir "$cache"; fi
if [ -d "$nested_cache" ]; then rm "$nested_cache/three.pyc"; rmdir "$nested_cache"; fi
mkdir "$cache"
touch "$cache/one.pyc" "$cache/.keep"
expect "refresh refuses a cache containing a non-bytecode file" 1 "1 local change(s) in the served tree" -- "$FW" refresh testbox
[ -f "$cache/one.pyc" ] && [ -f "$cache/.keep" ] && ok "...leaving the full directory" || ko "refresh removed part of the mixed cache"
rm "$cache/.keep"
ln -s ../ship-pr/SKILL.md "$cache/link.pyc"
expect "refresh refuses a symlink inside a cache even with a .pyc name" 1 "1 local change(s) in the served tree" -- "$FW" refresh testbox
[ -f "$cache/one.pyc" ] && [ -L "$cache/link.pyc" ] && ok "...leaving the cache with the symlink" || ko "refresh removed part of the symlink cache"
rm "$cache/one.pyc" "$cache/link.pyc"; rmdir "$cache"
ln -s ship-pr "$cache"
expect "refresh refuses an ignored symlink named __pycache__" 1 "1 local change(s) in the served tree" -- "$FW" refresh testbox
[ -L "$cache" ] && ok "...leaving the directory symlink" || ko "refresh removed the cache symlink"
rm "$cache"
touch "$repo/note.tmp"
expect "refresh still refuses an ignored file outside a bytecode cache" 1 "1 local change(s) in the served tree" -- "$FW" refresh testbox
[ -f "$repo/note.tmp" ] && ok "...leaving the ignored file" || ko "refresh removed the ignored file"
rm "$repo/note.tmp"
upstream stale-1
# THE GRAMMAR FLOOR (ludics#936): the line reports the grammar of the checkout it refreshed, read
# after the fast-forward -- a version no caller has, so reading the caller's own would show.
mkdir -p "$TMP/refresh-up/lib/ludics" && printf '"""fixture"""\n\nVERSION = 7\n' > "$TMP/refresh-up/lib/ludics/grammar.py" &&
  git -C "$TMP/refresh-up" add lib/ludics/grammar.py && git -C "$TMP/refresh-up" commit -q -m grammar-7 &&
  git -C "$TMP/refresh-up" push -q origin main || ko "could not version the scratch origin's grammar (setup)"
expect "a stale checkout is fast-forwarded, and says from where, with the grammar it now reads" 0 "^REFRESH OK testbox skills=[0-9a-f]* grammar=7 (fast-forwarded from ${cur:0:9})$" -- "$FW" refresh testbox
[ "$(git -C "$repo" rev-parse HEAD)" = "$(git -C "$TMP/refresh-up" rev-parse HEAD)" ] && ok "...to origin/main" || ko "refresh did not bring the checkout to origin/main"
expect "...and a second refresh of that versioned checkout reports its grammar, already current" 0 "^REFRESH OK testbox skills=$(git -C "$repo" rev-parse HEAD | cut -c1-9) grammar=7 (already current)$" -- "$FW" refresh testbox
git_dir_repo refresh; upstream stale-git-dir; cur=$(git -C "$repo" rev-parse HEAD)
expect "a refresh under a caller's GIT_DIR fast-forwards the skills checkout" 0 "^REFRESH OK testbox skills=$(git -C "$TMP/refresh-up" rev-parse HEAD | cut -c1-9) grammar=7 (fast-forwarded from ${cur:0:9})$" -- \
  env GIT_DIR="$git_dir_repo/.git" "$FW" refresh testbox
[ "$(git -C "$repo" rev-parse HEAD)" = "$(git -C "$TMP/refresh-up" rev-parse HEAD)" ] && ok "...to origin/main" || ko "the skills checkout was not fast-forwarded under a caller's GIT_DIR"
git_dir_repo_unmoved && ok "...leaving the caller's repository as it was" || ko "the refresh moved the caller's repository: $(git -C "$git_dir_repo" show-ref --head)"
upstream stale-2; cur=$(git -C "$repo" rev-parse HEAD)
echo local-fix >> "$repo/issue-wave/SKILL.md"
expect "a divergent checkout is reported, not refreshed" 1 "^REFRESH FAILED testbox: 1 local change(s) in the served tree" -- "$FW" refresh testbox
[ "$(git -C "$repo" rev-parse HEAD)" = "$cur" ] && grep -q local-fix "$repo/issue-wave/SKILL.md" && ok "...and left exactly as it was: HEAD and the local edit" || ko "a divergent checkout was moved or reset"
git -C "$repo" checkout -q -- issue-wave/SKILL.md
expect "a stalling fetch is bounded by FLEET_REFRESH_TIMEOUT and reported" 1 "REFRESH FAILED testbox: git fetch in .* timed out after 2s" -- env SHIM_GIT_HANG_FETCH=1 FLEET_REFRESH_TIMEOUT=2 "$FW" refresh testbox
[ -d "$repo/.git/fleet-checkout.lock" ] && ko "refresh left the checkout's lock behind" || ok "...and releases the lock it shares with the preflight"
# The lock is the checkout's own, in its git directory, so a caller under another ISSUE_WAVE_STATE
# (the sweep beside a wave) meets it too. A holder may yet fail, so a busy lock is waited out and
# the checkout then checked here; one never freed in time is a failure, not a pass.
hold_checkout_lock() { # <seconds>: a live holder of the checkout's lock, as take_lock records one
  sleep "$1" & lockholder=$!
  # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
  mkdir "$repo/.git/fleet-checkout.lock" && ps -o lstart= -p "$lockholder" | tr -s ' ' > "$repo/.git/fleet-checkout.lock/start" \
    && echo "$lockholder" > "$repo/.git/fleet-checkout.lock/pid" || ko "could not plant the lock holder (setup)"
}
upstream stale-lock; cur=$(git -C "$repo" rev-parse HEAD)
hold_checkout_lock 3
expect "a refresh waits out a holder that finishes, then checks the checkout itself" 0 "^REFRESH OK testbox skills=[0-9a-f]* grammar=7 (fast-forwarded from ${cur:0:9})$" -- \
  env ISSUE_WAVE_STATE="$TMP/sweep-state" FLEET_REFRESH_TIMEOUT=15 "$FW" refresh testbox
wait "$lockholder" 2>/dev/null
hold_checkout_lock 60
expect "a holder that outlasts the bound fails the refresh, whatever the caller's state directory" 1 "^REFRESH FAILED testbox: lock .*fleet-checkout.lock held by pid $lockholder for 2s" -- \
  env ISSUE_WAVE_STATE="$TMP/sweep-state" FLEET_REFRESH_TIMEOUT=2 "$FW" refresh testbox
kill "$lockholder" 2>/dev/null; wait "$lockholder" 2>/dev/null; rm -rf "$repo/.git/fleet-checkout.lock"
expect "a box that does not answer is unreachable (exit 4), not failed" 4 "^REFRESH UNREACHABLE other: the state of its skills checkout is unknown" -- env FLEET_BOXES="testbox other" "$FW" refresh other
# One box-word check, in the transport (ludics#1528): a word that names no box is refused by name on
# its own line, and the boxes beside it are still refreshed. A name ssh refuses before connecting keeps
# the no-answer exit of the box above, which a running driver reads, and says UNRESOLVED with ssh's reason.
expect "a word that names no box is refused by name, on its line (exit 1)" 1 "^REFRESH REFUSED testbox other: 'testbox other' is no box of this fleet .*a box and its options go as separate words; nothing was run" -- \
  env FLEET_BOXES="testbox other" "$FW" refresh "testbox other" other
grep -q "^REFRESH UNREACHABLE other" <<<"$out" && ok "...and the box after it is still asked" || ko "the refresh stopped at the unknown name: $out"
expect "a name ssh refuses before connecting is UNRESOLVED with ssh's reason (exit 4)" 4 "^REFRESH UNRESOLVED unnamed: the state of its skills checkout is unknown (ssh: Could not resolve hostname unnamed: .*; check the name, " -- \
  env FLEET_BOXES="testbox other unnamed" SHIM_SSH_UNRESOLVED=unnamed "$FW" refresh unnamed other
grep -q "^ssh: Could not resolve hostname unnamed: " <<<"$out" && ok "...with ssh's own message passed through" || ko "no ssh message: $out"
grep -q "^REFRESH UNREACHABLE other" <<<"$out" && ok "...and the next box is still asked" || ko "the refresh stopped at the refused box: $out"
[ "$(grep -c "^ssh: connect to host other port 22: Operation timed out$" <<<"$out")" = 1 ] && ok "...with ssh's reason for that one, once" || ko "no reason of ssh's: $out"
expect "several boxes: one line each, and a failure outranks an unreachable box" 1 "REFRESH UNREACHABLE other" -- env FLEET_BOXES="testbox other" SHIM_GIT_HANG_FETCH=1 FLEET_REFRESH_TIMEOUT=1 "$FW" refresh other testbox
grep -q "^REFRESH FAILED testbox" <<<"$out" && ok "...with the failed box's own line" || ko "multi-box refresh lost a line: $out"
expect "refresh needs a box" 2 "refresh: which box" -- "$FW" refresh
# The execution path. The checkout is stale again; a dispatch to `other` refreshes it, on stderr,
# with the record alone on stdout and the dispatch's own status.
upstream stale-3; cur=$(git -C "$repo" rev-parse HEAD)
mkdir "$cache"; touch "$cache/run.pyc"
"${FWR[@]}" execution run "$(rreq rf-a)" > "$TMP/rf-a.out" 2> "$TMP/rf-a.err"; rc=$?
[ "$rc" -eq 0 ] && jq -e '.state == "launching"' "$TMP/rf-a.out" >/dev/null && ok "a cross-box execution run dispatches, with only the record on stdout" || ko "cross-box run: rc=$rc $(cat "$TMP/rf-a.out" "$TMP/rf-a.err")"
grep -qxF "REMOVED $(printf '%q' "$cache") (ignored bytecode cache)" "$TMP/rf-a.err" && [ ! -e "$cache" ] \
  && ok "...and reports the removed cache on stderr" || ko "cross-box run did not remove the cache: $(cat "$TMP/rf-a.err")"
grep -q "^REFRESH OK other skills=[0-9a-f]* grammar=7 (fast-forwarded from ${cur:0:9})$" "$TMP/rf-a.err" && ok "...and fast-forwards the execution host's skills checkout, reported on stderr" || ko "cross-box run did not refresh: $(cat "$TMP/rf-a.err")"
if [ -d "$cache" ]; then rm "$cache/run.pyc"; rmdir "$cache"; fi
git -C "$repo" config --unset core.excludesFile
fixture_done rf-a
expect "a refused dispatch never touches the execution host" 1 "already dispatched" -- "${FWR[@]}" execution run "$(rreq rf-a)"
grep -q REFRESH <<<"$out" && ko "a refused run refreshed the box: $out" || ok "...(no refresh line)"
upstream stale-4; cur=$(git -C "$repo" rev-parse HEAD)
expect "a run on the anchor and local box refreshes it too (no launch need have preflighted it)" 0 "REFRESH OK testbox skills=[0-9a-f]* grammar=7 (fast-forwarded from ${cur:0:9})" -- "${FWR[@]}" execution run "$(rreq rf-b testbox)"
upstream stale-4b; cur=$(git -C "$repo" rev-parse HEAD)
fixture_done rf-b
echo local-fix >> "$repo/issue-wave/SKILL.md"
expect "a divergent execution host is reported and the dispatch still stands" 0 "REFRESH FAILED other: 1 local change(s) in the served tree" -- "${FWR[@]}" execution run "$(rreq rf-c)"
[ "$(git -C "$repo" rev-parse HEAD)" = "$cur" ] && grep -q local-fix "$repo/issue-wave/SKILL.md" && ok "...with the checkout left as it was" || ko "a divergent execution host was moved or reset"
git -C "$repo" checkout -q -- issue-wave/SKILL.md; fixture_done rf-c
# A dispatch whose record cannot be read says so, rather than skipping the refresh silently. Not a
# case here: the registry's own output is the record, so no command line makes it unreadable, and
# the shell's version of this case broke the reader by putting a failing `jq` first on PATH, which
# tests the implementation's tool rather than the command (ludics-lite#403). The rule is pinned
# where the reader is: lib/ludics/tests/test_fleetworker_execution.py.
# The reserve + dispatch pair refreshes at the dispatch, which is where the box is about to be used.
"${FWR[@]}" execution reserve "$(rreq rf-d)" 2>&1 | grep -q REFRESH && ko "a bare reserve refreshed the box" || ok "a bare reserve does not refresh"
jq -n '{request_id:"rf-d", evidence:"fixture dispatch"}' > "$TMP/refresh-rf-d-dispatch.json"
expect "...its dispatch does" 0 "REFRESH OK other skills=[0-9a-f]* grammar=7 (fast-forwarded from ${cur:0:9})" -- "${FWR[@]}" execution dispatch "$TMP/refresh-rf-d-dispatch.json"
fixture_done rf-d
# The refresh runs after the registry's lock is released: a fetch that hangs on the execution host
# must not keep other coordinator mutations out. While it hangs, a mutation with no lock wait at
# all goes through (a record on the same request, so no slot is in question).
upstream stale-5
env SHIM_GIT_HANG_FETCH=1 FLEET_REFRESH_TIMEOUT=6 "${FWR[@]}" execution run "$(rreq rf-e)" > "$TMP/rf-e.out" 2> "$TMP/rf-e.err" &
hung=$!
for _ in $(seq 40); do grep -q '"state": "launching"' "$TMP/rf-e.out" 2>/dev/null && break; sleep 0.25; done
jq -n '{request_id:"rf-e", state:"running", evidence:"fixture: recorded while the refresh hangs"}' > "$TMP/refresh-rf-e-record.json"
expect "while the refresh's fetch hangs, the registry lock is free" 0 '"state": "running"' -- env FLEET_LOCK_WAIT=0 "${FWR[@]}" execution record "$TMP/refresh-rf-e-record.json"
kill -0 "$hung" 2>/dev/null && ok "...(the refresh was still running)" || ko "the hanging refresh had already ended; the lock check proved nothing"
wait "$hung"; rc=$?
[ "$rc" -eq 0 ] && grep -q "REFRESH FAILED other: git fetch in .* timed out after 6s" "$TMP/rf-e.err" && ok "...and the bounded fetch is reported, the dispatch standing" || ko "hung refresh: rc=$rc $(cat "$TMP/rf-e.err")"
fixture_done rf-e
git -C "$repo" fetch -q origin && git -C "$repo" merge --ff-only -q origin/main || ko "could not leave the scratch checkout current (teardown)"
}

# The warning and the broader slot cases share the lease, registry and one-slot testbox.
# Keep the slow holder/process fixtures in the broader section so warning-only runs stay small.
need_slot_fixture() {
  need_lease
  FWS=(env FLEET_BOXES="testbox other" "$FW")
}

section "execution slot pipeline warning" && {
need_slot_fixture
# The pipeline warning is advisory: one wrapper line, unchanged last-stage status/output.
expect "a piped failing batch warns but still returns its last stage's status" 0 "EXECUTION SLOT WARNING testbox: shell pipeline without recognised pipefail" -- "${FWS[@]}" execution slot -- sh -c 'false | cat; printf "%s\n" pipeline-ran'
[ "$(grep -c '^EXECUTION SLOT WARNING ' <<<"$out")" = 1 ] && ok "...one warning line belongs to the slot" || ko "wrong warning count: $out"
grep -q '^pipeline-ran$' <<<"$out" && ok "...the batch still ran" || ko "the warning blocked the batch: $out"
expect "pipefail retains the failing pipeline status" 1 "slot 1 of 1" -- "${FWS[@]}" execution slot -- bash -c 'set -o pipefail; false | cat'
if grep -q '^EXECUTION SLOT WARNING ' <<<"$out"; then ko "warned despite pipefail: $out"; else ok "...pipefail needs no warning"; fi
expect "a quoted pipe is ordinary batch output" 0 "literal|pipe" -- "${FWS[@]}" execution slot -- sh -c 'printf "%s\n" "literal|pipe"'
if grep -q '^EXECUTION SLOT WARNING ' <<<"$out"; then ko "warned on a quoted pipe: $out"; else ok "...quoted pipes do not warn"; fi
}

# The two `execution slot` sections' helpers, and a Python >= 3.12 that is not there (no-python).
FWS2=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=2" "$FW")
# held <log> <pattern>: wait until a background holder has announced the slot it took. The line
# is written after the flock succeeded, so seeing it proves the lock is held, not merely asked for.
held() {
  local i
  for i in $(seq 40); do grep -q "$2" "$1" 2>/dev/null && return 0; sleep 1; done
  ko "no holder announced $2 in $1: $(cat "$1" 2>/dev/null)"; return 1
}
# THE GROUP's fixtures (ludics-lite#566) each sleep with an argument of this run's own,
# 45.566<suite pid><n>, so a check for leftovers cannot see a sibling's processes, nor another case's.
# Every case ends its sleep within 5 s when correct, and none needs it to outlive more than that, so
# 45 s caps what a group-kill regression costs a case, where 600 s once made a run 828 s for 75.
GM="45.566$$"
# gmre <n>: the pgrep pattern (an ERE) for marker <n>'s sleep, its dot escaped and its END anchored
# (a non-digit or the end of the command line), so marker 1 is not a prefix of marker 10's.
gmre() { printf '%s' "sleep ${GM%%.*}\\.${GM#*.}$1([^0-9]|\$)"; }
# swept <n>: no process of marker <n> is left, within 5 s.
swept() {
  local i
  for i in $(seq 50); do pgrep -f "$(gmre "$1")" >/dev/null 2>&1 || return 0; sleep 0.1; done
  return 1
}
slotreq() { # <id> <kind> [standing] [host] -> a reservation payload file on host (agent and execution), default testbox
  jq -n --arg id "$1" --arg kind "$2" --argjson standing "${3:-false}" --arg host "${4:-testbox}" \
    '{request_id:$id, wave:"w", worker:$id, transport:"subagent", issue:"o/r#1", purpose:"slot fixture",
      agent_host:$host, execution_host:$host, repository:"o/r", requested_revision:"origin/master",
      kind:$kind} + (if $standing then {standing:true, checkout:"/wt/fixture"} else {} end)' > "$TMP/slot-$1.json"
  printf '%s' "$TMP/slot-$1.json"
}
BGR="$HERE/bg-run.sh"
# bgkill <run directory>: end the run if it is still going. By `stop`, which checks each recorded
# pid's start time: most callers come after the run has ended, when its pid may be another process's
# (#2031). `stop` exits 1 where there was nothing to end, 2 where it left a live run alone.
bgkill() {
  local said
  [ -s "$1/pid" ] || return 0
  said=$(BG_RUN_STOP_GRACE=1 "$BGR" stop "$1" 2>&1)
  [ $? -lt 2 ] || ko "could not end the run in $1: $said"
}
printf '#!/bin/sh\nexit 1\n' > "$TMP/no-python"; chmod +x "$TMP/no-python"

section "execution slot" && {
need_slot_fixture
# The run-time half of the correctness cap (ludics-lite#160): the registry record is ownership,
# the flock here is what actually bounds concurrent load on the box. testbox has one slot unless
# the spec says otherwise, and every holder below is killed before the section ends.
# The anchor's own case: a live marker 11 is not marker 1's, which the unanchored `sleep $GM1`
# reported (a prefix match), so the next marker added could pass or fail a case for the wrong reason.
sleep "${GM}11" &
gm11=$!
for gmi in $(seq 50); do pgrep -f "$(gmre 11)" >/dev/null 2>&1 && break; sleep 0.1; done
if ! pgrep -f "$(gmre 11)" >/dev/null 2>&1; then ko "the marker-11 fixture never showed: $(pgrep -fl "sleep ${GM}")"
elif swept 1; then ok "swept 1 does not report a live marker 11"
else ko "swept 1 reported marker 11 as marker 1's: $(pgrep -fl "sleep ${GM}1")"
fi
kill "$gm11" 2>/dev/null; wait "$gm11" 2>/dev/null
expect "a batch runs under one of the box's run-time slots" 0 "EXECUTION SLOT testbox: slot 1 of 1 held for: echo batch-ran" -- "${FWS[@]}" execution slot -- echo batch-ran
grep -q batch-ran <<<"$out" && ok "...and the command's own output came through" || ko "the wrapped command's output was lost: $out"
expect "...and the wrapped command's own status is what the slot call returns" 3 "slot 1 of 1" -- "${FWS[@]}" execution slot -- sh -c 'exit 3'
expect "a command that cannot be run is a refusal, not a held slot" 127 "cannot run /nonexistent/runner" -- "${FWS[@]}" execution slot -- /nonexistent/runner
expect "...and the slot it never took is still free" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo still-free
"${FWS[@]}" execution slot -- sleep 30 > "$TMP/slot-h0.log" 2>&1 &
h0=$!
held "$TMP/slot-h0.log" "slot 1 of 1 held" &&
  expect "a second batch is refused while the box's only run-time slot is held" 1 "all 1 run-time correctness slots busy after 0s" -- "${FWS[@]}" execution slot --wait 0 -- echo second
# #1176: an ordinary sibling announces its slot wait before release, then is admitted once.
"${FWS[@]}" execution slot --wait 15 -- echo waiting-sibling > "$TMP/slot-waiting.log" 2>&1 &
waiting_sibling=$!
held "$TMP/slot-waiting.log" "waiting up to 15s for an execution slot" &&
  ok "a sibling logs its slot wait before the holder releases" || ko "the sibling never announced its slot wait"
# The lock is the kernel's, held on an open descriptor the batch inherits, so there is no lock file
# to strand: killing the batch's wrapper outright -- what a cancelled or stuck suite gets -- frees
# the slot, once its guardian has killed the batch's process group (ludics-lite#566), so the next
# batch may wait a moment for it.
kill -9 "$h0" 2>/dev/null; wait "$h0" 2>/dev/null
wait "$waiting_sibling"; waiting_rc=$?
[ "$waiting_rc" -eq 0 ] && [ "$(grep -c 'slot 1 of 1 held for: echo waiting-sibling' "$TMP/slot-waiting.log")" -eq 1 ] &&
  ok "the waiting sibling receives exactly one admission after release" || ko "the waiting sibling was not admitted exactly once"
expect "a killed batch frees its slot (the kernel holds the lock, not a file)" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 5 -- echo after-kill
"${FWS2[@]}" execution slot -- sleep 30 > "$TMP/slot-h1.log" 2>&1 &
h1=$!
# The second declares --short: a box of two keeps its slot 2 as the short-batch lane (#1749).
"${FWS2[@]}" execution slot --short -- sleep 30 > "$TMP/slot-h2.log" 2>&1 &
h2=$!
if held "$TMP/slot-h1.log" "held" && held "$TMP/slot-h2.log" "held"; then
  grep -q "slot 2 of 2, the short-batch lane, held" "$TMP/slot-h2.log" && grep -q "slot 1 of 2 held" "$TMP/slot-h1.log" &&
    ok "two batches run side by side on a two-slot box, the short one in its lane" || ko "the second batch did not take the second slot"
  expect "...and a third waits for the deadline, then is refused" 1 "all 2 run-time correctness slots busy after 1s, the short-batch lane (slot 2) included" -- "${FWS2[@]}" execution slot --short --wait 1 -- echo third
  expect "...as is an ordinary one, told the lane is a --short batch's" 1 "all 1 run-time correctness slots an ordinary batch may take (1 of 2) busy after 0s; slot 2 of 2 is the short-batch lane, which only a batch declaring --short (bounded 1800s) takes" -- "${FWS2[@]}" execution slot --wait 0 -- echo ordinary
fi
kill -9 "$h1" "$h2" 2>/dev/null; wait "$h1" 2>/dev/null; wait "$h2" 2>/dev/null
expect "the widened cap is read from FLEET_BOX_CORRECTNESS_SLOTS, not baked in" 0 "slot 1 of 2" -- "${FWS2[@]}" execution slot --wait 5 -- echo widened
# THE SHORT LANE (#1749): on a box of three, slot 2 is the lane. Legs holding slots 1 and 3 keep every
# ordinary batch out, and a --short batch still runs, ended at its bound.
FWS3=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=3" FLEET_BOX_GPU_TOKENS="" "$FW")
"${FWS3[@]}" execution slot --cpu -- sleep 30 > "$TMP/slot-l1.log" 2>&1 &
l1=$!
"${FWS3[@]}" execution slot --cpu -- sleep 30 > "$TMP/slot-l3.log" 2>&1 &
l3=$!
if held "$TMP/slot-l1.log" "held for: sleep 30" && held "$TMP/slot-l3.log" "held for: sleep 30"; then
  expect "an ordinary batch is refused while only the short-batch lane is free, which the refusal names" 1 \
    "all 2 run-time correctness slots an ordinary batch may take (1, 3 of 3) busy after 0s; slot 2 of 3 is the short-batch lane, which only a batch declaring --short (bounded 1800s) takes" -- \
    "${FWS3[@]}" execution slot --wait 0 --cpu -- echo ordinary
  expect "...while a --short batch takes the lane" 0 "slot 2 of 3, the short-batch lane, held for: echo short" -- \
    "${FWS3[@]}" execution slot --wait 0 --cpu --short -- echo short
  expect "...which ends one that overruns its bound, exit 124, naming the short class" 124 "the batch declared --short, which bounds a batch at 1800s (its --deadline 1s)" -- \
    "${FWS3[@]}" execution slot --wait 0 --cpu --short --deadline 1 -- sleep 30
  expect "...and the lane is free again after it" 0 "slot 2 of 3, the short-batch lane, held for: echo again" -- \
    "${FWS3[@]}" execution slot --wait 5 --cpu --short -- echo again
fi
kill -9 "$l1" "$l3" 2>/dev/null; wait "$l1" 2>/dev/null; wait "$l3" 2>/dev/null
expect "--short beside a longer --deadline is refused before anything runs" 2 "--short bounds a batch at 1800s, and --deadline 1801 exceeds it" -- \
  "${FWS3[@]}" execution slot --short --deadline 1801 -- echo never
# A measurement owns the box through the registry, and the run-time lock reads that before locking.
"${FWS[@]}" execution run "$(slotreq slot-measure measurement)" >/dev/null || ko "could not reserve the measurement (setup)"
expect "a batch is refused while a measurement is outstanding on the box" 1 "a measurement holds the box exclusively (slot-measure)" -- "${FWS[@]}" execution slot -- echo during-measurement
fixture_done slot-measure
expect "...and admitted once the measurement is concluded" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo after-measurement
# The standing iteration record is ownership and evidence for the worker's whole life, so it
# does not consume the box's one correctness slot -- an agent start is never gated on it.
expect "a standing iteration reservation is admitted" 0 '"standing": true' -- "${FWS[@]}" execution run "$(slotreq slot-iterate correctness true)"
expect "...and leaves the box's correctness slot free for an ordinary reservation" 0 '"state": "launching"' -- "${FWS[@]}" execution run "$(slotreq slot-ordinary correctness)"
expect "...which does fill it: the next ordinary reservation is refused" 1 "correctness slots 1/1 on testbox" -- "${FWS[@]}" execution run "$(slotreq slot-ordinary-2 correctness)"
expect "...while another standing record is still admitted" 0 '"standing": true' -- "${FWS[@]}" execution run "$(slotreq slot-iterate-2 correctness true)"
expect "a batch still takes a run-time slot beside them" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo beside-standing
# THE OWN MEASUREMENT (#875): slot-iterate and slot-iterate-2 both stand at /wt/fixture, so the checkout
# proves no owner: a batch from it waits for slot-iterate's window as before, never told it is its own.
fixture_done slot-ordinary
jq '.worker = "slot-iterate"' "$(slotreq slot-amb measurement)" > "$TMP/slot-amb.json"
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap testbox "$TMP/slot-amb.json"
expect "a checkout two standing workers share proves no owner: its batch waits as before" 1 "measurement slot-amb still holds testbox after 1s (--wait-window)" -- \
  env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --wait-window=1 --own-checkout /wt/fixture -- echo amb-ran
grep -q "OWN MEASUREMENT" <<<"$out" && ko "an ambiguous checkout was told the window is its own: $out" || ok "...never told the window is its own"
fixture_done slot-amb
fixture_done slot-iterate; fixture_done slot-iterate-2
# The cap is the BOX's, so the slot files must not hang off ISSUE_WAVE_STATE, which is each
# coordinator's own directory: two workers on one host under different coordinators would each
# take slot 1 and the cap would bound nothing (PR #166 review, round 1).
env ISSUE_WAVE_STATE="$TMP/other-coordinator-state" FLEET_BOXES="testbox other" "$FW" execution slot -- sleep 30 > "$TMP/slot-h3.log" 2>&1 &
h3=$!
held "$TMP/slot-h3.log" "slot 1 of 1 held" &&
  expect "a batch under another coordinator's state contends for the same box slot" 1 "all 1 run-time correctness slots busy after 0s" -- "${FWS[@]}" execution slot --wait 0 -- echo other-state
kill -9 "$h3" 2>/dev/null; wait "$h3" 2>/dev/null
[ -e "$HOME/.local/state/fleet-execution-slots/testbox/slot.1" ] && ok "...because the locks live in the box-wide slot directory, not the coordinator's" || ko "the slot lock is not in the box-wide directory"
expect "FLEET_SLOT_STATE relocates that directory" 0 "slot 1 of 1" -- \
  env FLEET_SLOT_STATE="$TMP/slot state" FLEET_BOXES="testbox other" "$FW" execution slot --wait 0 -- echo relocated
[ -e "$TMP/slot state/testbox/slot.1" ] && ok "...to where it says" || ko "FLEET_SLOT_STATE did not move the lock files"
# A local name outside the roster would lock under a spelling of its own while reading the
# registry for that spelling too, so a batch could run beside a measurement on the canonical one.
expect "a local box outside FLEET_BOXES is refused, as the registry refuses a noncanonical host" 1 "not a canonical FLEET_BOXES entry" -- \
  env FLEET_LOCAL_BOX=testbox-alias FLEET_BOXES="testbox other" "$FW" execution slot -- echo alias
# The registry parses the spec into a dict, so a repeated box keeps its LAST value; a first-match
# read here would run six batches against a registry that admits one.
expect "a repeated box in the spec reads as its last value, as the registry reads it" 0 "slot 1 of 1" -- \
  env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=6 testbox=1" "$FW" execution slot --wait 0 -- echo last-wins
expect "...and a malformed later entry is still refused" 1 "<box>=<positive n>" -- \
  env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=2 other=0" "$FW" execution slot -- echo bad-tail
expect "...and a spec naming a box outside the roster, as the registry refuses it" 1 "names stale-box, which is not in FLEET_BOXES" -- \
  env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=2 stale-box=1" "$FW" execution slot -- echo stale-spec
# A wrapper must not change a batch's verdict: Python ignores SIGPIPE and an ignored disposition
# survives exec, so without the reset the pipeline below exits 1 with a "Broken pipe" line.
expect "a pipeline under the slot dies of SIGPIPE exactly as it does unwrapped" 141 "slot 1 of 1" -- \
  "${FWS[@]}" execution slot -- bash -c 'set -o pipefail; yes | head -n1 >/dev/null'
grep -q "Broken pipe" <<<"$out" && ko "the wrapped pipeline reported a broken pipe the bare one does not" || ok "...and without the diagnostic the bare pipeline never prints"
# The site default, the number the references quote: six on mac-studio (ludics-lite#160), the
# measured counts on the native GPU boxes (ludics-lite#316, #344), and one anywhere the spec does not name -- which is every box under a custom FLEET_BOXES.
# The default applies whenever the roster IS the default one (ludics-lite#329): on 2026-09-22 every
# box's env.sh began exporting FLEET_BOXES with exactly the default boxes, and a test on the
# variable's presence dropped mac-studio to one slot for a day. Each case sets or unsets both
# variables itself.
DEFROSTER="mac-studio rog-nv-linux minix-amd-linux tuf-amd-linux macbook-pro elite-nv-wsl"
FWM=(env FLEET_LOCAL_BOX=mac-studio FLEET_ANCHOR=mac-studio)
expect "the site default gives mac-studio six run-time slots" 0 "slot 1 of 6" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS -u FLEET_BOXES "${FWM[@]}" "$FW" execution slot --wait 0 -- echo default-cap
# The native GPU boxes' measured counts (ludics-lite#316, #344, #391): four on rog-nv-linux, of
# which two hold a GPU token, four on minix-amd-linux, five on tuf-amd-linux, three with a token, and the MacBook's
# provisional four (ludics#538); elite-nv-wsl, unnamed, keeps one. Each box is its own anchor here, so the registry read stays local.
for pair in rog-nv-linux:4 minix-amd-linux:4 tuf-amd-linux:5 macbook-pro:4 elite-nv-wsl:1; do
  box=${pair%%:*} n=${pair#*:}
  expect "...and $box $n" 0 "slot 1 of $n" -- \
    env -u FLEET_BOX_CORRECTNESS_SLOTS -u FLEET_BOXES FLEET_LOCAL_BOX=$box FLEET_ANCHOR=$box "$FW" execution slot --wait 0 -- echo default-cap
done
expect "...and so does an exported roster equal to the default (the 2026-09-22 shape)" 0 "slot 1 of 6" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS "${FWM[@]}" FLEET_BOXES="$DEFROSTER" "$FW" execution slot --wait 0 -- echo exported-default
expect "...or the default boxes in another order and spacing (a word set, not a string)" 0 "slot 1 of 6" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS "${FWM[@]}" FLEET_BOXES="  tuf-amd-linux mac-studio elite-nv-wsl  macbook-pro minix-amd-linux rog-nv-linux " "$FW" execution slot --wait 0 -- echo reordered-default
expect "...or the default boxes over several lines (every line is read, not the first)" 0 "slot 1 of 6" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS "${FWM[@]}" FLEET_BOXES="mac-studio rog-nv-linux
minix-amd-linux
tuf-amd-linux macbook-pro
elite-nv-wsl" "$FW" execution slot --wait 0 -- echo multiline-default
expect "a box on a later line of the roster is in it, and a spec may name it" 0 "slot 1 of 2" -- \
  env FLEET_LOCAL_BOX=testbox FLEET_BOXES="other
testbox" FLEET_BOX_CORRECTNESS_SLOTS="other=1
testbox=2" "$FW" execution slot --wait 0 -- echo multiline-roster
# The roster before the MacBook joined (ludics#538), still exported by an env.sh nobody edited, is
# a custom roster now: the collapse that the rollout drops every env.sh's FLEET_BOXES to avoid.
expect "the pre-MacBook four-box roster is a custom one, one slot on mac-studio" 0 "slot 1 of 1" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS "${FWM[@]}" FLEET_BOXES="mac-studio rog-nv-linux minix-amd-linux tuf-amd-linux" "$FW" execution slot --wait 0 -- echo legacy-roster
expect "a custom roster still gives mac-studio one slot" 0 "slot 1 of 1" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS "${FWM[@]}" FLEET_BOXES="mac-studio rog-nv-linux" "$FW" execution slot --wait 0 -- echo custom-roster
expect "an explicit spec overrides the default under an unset roster" 0 "slot 1 of 2" -- \
  env -u FLEET_BOXES "${FWM[@]}" FLEET_BOX_CORRECTNESS_SLOTS="mac-studio=2" "$FW" execution slot --wait 0 -- echo explicit-unset-roster
expect "...and under an exported default roster" 0 "slot 1 of 3" -- \
  "${FWM[@]}" FLEET_BOXES="$DEFROSTER" FLEET_BOX_CORRECTNESS_SLOTS="mac-studio=3" "$FW" execution slot --wait 0 -- echo explicit-default-roster
expect "...where an explicitly empty spec is one slot everywhere" 0 "slot 1 of 1" -- \
  "${FWM[@]}" FLEET_BOXES="$DEFROSTER" FLEET_BOX_CORRECTNESS_SLOTS="" "$FW" execution slot --wait 0 -- echo explicit-empty
expect "...and under a custom roster" 0 "slot 1 of 4" -- \
  "${FWM[@]}" FLEET_BOXES="mac-studio rog-nv-linux" FLEET_BOX_CORRECTNESS_SLOTS="mac-studio=4" "$FW" execution slot --wait 0 -- echo explicit-custom
expect "...and a box the spec does not name has one" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo unnamed-box
# The GPU tokens (ludics-lite#391): where a box has fewer than its slots, the first N slot files
# are the tokens. Fail-closed: every batch is a GPU batch unless it declares --cpu.
expect "the site default gives rog-nv-linux two GPU tokens among its four slots" 0 "slot 1 of 4, GPU token 1 of 2 held" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS -u FLEET_BOXES FLEET_LOCAL_BOX=rog-nv-linux FLEET_ANCHOR=rog-nv-linux "$FW" execution slot --wait 0 -- echo default-tokens
expect "...and a batch declared --cpu takes the highest free slot there, not a token" 0 "slot 4 of 4 held" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS -u FLEET_BOXES FLEET_LOCAL_BOX=rog-nv-linux FLEET_ANCHOR=rog-nv-linux "$FW" execution slot --wait 0 --cpu -- echo default-cpu
expect "a box with as many tokens as slots is unchanged (the tokens cannot bind there)" 0 "slot 1 of 6 held" -- \
  env -u FLEET_BOX_CORRECTNESS_SLOTS -u FLEET_BOXES "${FWM[@]}" "$FW" execution slot --wait 0 --cpu -- echo mac-no-token
grep -q "GPU token" <<<"$out" && ko "mac-studio named a GPU token -- $out" || ok "...(no token named)"
FWT=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=3" FLEET_BOX_GPU_TOKENS="testbox=1" "$FW")
"${FWT[@]}" execution slot -- sleep 30 > "$TMP/slot-g1.log" 2>&1 &
g1=$!
if held "$TMP/slot-g1.log" "slot 1 of 3, GPU token 1 of 1 held"; then
  expect "an undeclared batch waits for the token though slots are free (fail-closed)" 1 "all 1 GPU tokens (slots 1-1 of 3) busy after 1s" -- "${FWT[@]}" execution slot --wait 1 -- echo undeclared
  expect "...and so does one declared --gpu" 1 "all 1 GPU tokens" -- "${FWT[@]}" execution slot --wait 0 --gpu -- echo declared
  # A GPU batch queued behind the token must not sit on a slot meanwhile: start one waiting, and
  # the CPU batches still find both slots left beside the holder. It polls once a second, so two
  # seconds put it well inside its loop first.
  "${FWT[@]}" execution slot --wait 20 -- echo queued-gpu > "$TMP/slot-g2.log" 2>&1 &
  g2=$!
  sleep 2
  "${FWT[@]}" execution slot --cpu -- sleep 30 > "$TMP/slot-c1.log" 2>&1 &
  c1=$!
  if held "$TMP/slot-c1.log" "slot 3 of 3 held"; then
    expect "CPU batches run beside the token holder, and a queued GPU batch holds no slot" 0 "slot 2 of 3, the short-batch lane, held for: echo cpu-beside" -- "${FWT[@]}" execution slot --wait 0 --cpu --short -- echo cpu-beside
  fi
  kill -9 "$g1" 2>/dev/null; wait "$g1" 2>/dev/null
  wait "$g2"; rc=$?
  [ "$rc" -eq 0 ] && grep -q "GPU token 1 of 1 held for: echo queued-gpu" "$TMP/slot-g2.log" \
    && ok "...and the queued GPU batch takes the token once it is released" || ko "the queued GPU batch did not run: rc=$rc $(cat "$TMP/slot-g2.log")"
  kill -9 "$c1" 2>/dev/null; wait "$c1" 2>/dev/null
fi
kill -9 "$g1" 2>/dev/null; wait "$g1" 2>/dev/null
# A --cpu batch never takes a token, however it is launched (ludics#1750): in rog-nv-linux's shape,
# with the one ordinary slot past the tokens held and both tokens free, it waits, and is refused.
FWR=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=4" FLEET_BOX_GPU_TOKENS="testbox=2" "$FW")
"${FWR[@]}" execution slot --cpu -- sleep 60 > "$TMP/slot-r1.log" 2>&1 &
r1=$!
if held "$TMP/slot-r1.log" "slot 4 of 4 held"; then
  cpu_refusal="EXECUTION SLOT REFUSED testbox: all 1 run-time correctness slots an ordinary --cpu batch may take (4 of 4) busy after 0s; slot 3 of 4 is the short-batch lane, which only a batch declaring --short (bounded 1800s) takes; slots 1-2 are GPU tokens, which no --cpu batch takes"
  expect "a --cpu batch is refused beside two free tokens, not given one" 1 "$cpu_refusal" -- \
    "${FWR[@]}" execution slot --wait 0 --cpu -- echo token-taken
  expect "...and so is one with --own-checkout" 1 "$cpu_refusal" -- \
    "${FWR[@]}" execution slot --wait 0 --cpu --own-checkout "$TMP" -- echo token-taken
  rdir=$("${FWR[@]}" execution slot --bg "$TMP/slot-r-runs" --wait 0 --cpu -- echo token-taken)
  expect "...and one detached under --bg, in its log" 0 "^rc=1" -- bash "$HERE/bg-run.sh" wait "$rdir" --within 30
  grep -Fq "$cpu_refusal" "$rdir/log" && ! grep -q "^token-taken$" "$rdir/log" && ok "...with the same refusal, the command never run" \
    || ko "the --bg --cpu batch: $(cat "$rdir/log")"
  expect "...while a short --cpu batch takes the lane, no token" 0 "slot 3 of 4, the short-batch lane, held for: echo cpu-short" -- \
    "${FWR[@]}" execution slot --wait 0 --cpu --short -- echo cpu-short
  expect "...and a GPU batch takes a token" 0 "slot 1 of 4, GPU token 1 of 2 held for: echo gpu-beside" -- \
    "${FWR[@]}" execution slot --wait 0 -- echo gpu-beside
fi
kill -9 "$r1" 2>/dev/null; wait "$r1" 2>/dev/null
# FLEET_BOX_CPU_ON_TOKENS (ludics#1981) under the site's own defaults: it names both boxes whose
# tokens bind, rog-nv-linux since ludics#2018, so with the one ordinary slot past the tokens held, an
# ordinary --cpu batch takes a token on either, the highest free one first. A box left out of the setting
# still refuses it, rog-nv-linux included: how the setting is switched off for one box.
# Arrays, not a function: a background function's $! is a subshell, whose kill leaves the holder.
SITE=(env -u FLEET_BOX_CORRECTNESS_SLOTS -u FLEET_BOX_GPU_TOKENS -u FLEET_BOX_CPU_ON_TOKENS -u FLEET_BOXES)
SITE_ROG=("${SITE[@]}" FLEET_LOCAL_BOX=rog-nv-linux FLEET_ANCHOR=rog-nv-linux "$FW" execution slot)
SITE_TUF=("${SITE[@]}" FLEET_LOCAL_BOX=tuf-amd-linux FLEET_ANCHOR=tuf-amd-linux "$FW" execution slot)
"${SITE_ROG[@]}" --cpu -- sleep 60 > "$TMP/slot-s1.log" 2>&1 &
s1=$!
"${SITE_TUF[@]}" --cpu -- sleep 60 > "$TMP/slot-s2.log" 2>&1 &
s2=$!
if held "$TMP/slot-s1.log" "slot 4 of 4 held" && held "$TMP/slot-s2.log" "slot 5 of 5 held"; then
  expect "the site default gives rog-nv-linux's second --cpu batch a free token, the highest" 0 "slot 2 of 4, GPU token 2 of 2 held for: echo site-rog" -- \
    "${SITE_ROG[@]}" --wait 0 --cpu -- echo site-rog
  expect "...beside the lane for a short one" 0 "slot 3 of 4, the short-batch lane, held for: echo site-rog-short" -- \
    "${SITE_ROG[@]}" --wait 0 --cpu --short -- echo site-rog-short
  expect "...and refuses it where the setting leaves rog-nv-linux out" 1 "(4 of 4) busy after 0s; .*; slots 1-2 are GPU tokens, which no --cpu batch takes" -- \
    "${SITE[@]}" FLEET_BOX_CPU_ON_TOKENS=tuf-amd-linux FLEET_LOCAL_BOX=rog-nv-linux FLEET_ANCHOR=rog-nv-linux "$FW" execution slot --wait 0 --cpu -- echo site-rog-off
  expect "...and gives tuf-amd-linux's second --cpu batch a free one" 0 "slot 3 of 5, GPU token 3 of 3 held for: echo site-tuf" -- \
    "${SITE_TUF[@]}" --wait 0 --cpu -- echo site-tuf
  expect "...beside the lane for a short one" 0 "slot 4 of 5, the short-batch lane, held for: echo site-short" -- \
    "${SITE_TUF[@]}" --wait 0 --cpu --short -- echo site-short
fi
kill -9 "$s1" "$s2" 2>/dev/null; wait "$s1" "$s2" 2>/dev/null
expect "an entry of FLEET_BOX_CPU_ON_TOKENS outside the roster is refused" 1 "FLEET_BOX_CPU_ON_TOKENS names stale-box, which is not in FLEET_BOXES" -- \
  env FLEET_BOX_CPU_ON_TOKENS="stale-box" "${FWS[@]}" execution slot --wait 0 -- echo stale
# Safe across the switch: a batch started by the version before the tokens took the first free of
# the box's slots, which is a token slot now, so it is counted without knowing it. Here the old
# script's shape is a one-slot spec on the same directory.
env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=1" "$FW" execution slot -- sleep 30 > "$TMP/slot-old.log" 2>&1 &
o1=$!
held "$TMP/slot-old.log" "slot 1 of 1 held" &&
  expect "a batch holding slot 1 under the old count is a GPU token to the new one" 1 "all 1 GPU tokens" -- "${FWT[@]}" execution slot --wait 0 -- echo after-switch
kill -9 "$o1" 2>/dev/null; wait "$o1" 2>/dev/null
# THE PROBE (ahrefs/ocannl#1004): a project runner asks what a slot here would be before taking
# one itself; it takes nothing and reads no registry.
expect "the probe names the box, its slots and its GPU tokens" 0 "^EXECUTION SLOT PROBE testbox 3 1$" -- \
  "${FWT[@]}" execution slot --probe
expect "...and a box whose tokens do not bind has one per slot" 0 "^EXECUTION SLOT PROBE testbox 1 1$" -- \
  "${FWS[@]}" execution slot --probe
"${FWS[@]}" execution slot -- sleep 30 > "$TMP/slot-p1.log" 2>&1 &
p1=$!
held "$TMP/slot-p1.log" "slot 1 of 1 held" &&
  expect "...and it answers while every slot is held (it takes none)" 0 "^EXECUTION SLOT PROBE testbox 1 1$" -- \
    "${FWS[@]}" execution slot --probe
kill -9 "$p1" 2>/dev/null; wait "$p1" 2>/dev/null
# THE HOLDERS (ludics-lite#639): who holds the box's slots, one JSON line per held slot with its kind,
# read from the flocks -- the holder from /proc/locks where the box has one (Linux), and elsewhere
# named unknown in a field. A GPU batch holds the token (slot 1 of 3), a --cpu one the top slot; each
# wrapper keeps its pid through every exec, so $! is the lock's holder.
"${FWT[@]}" execution slot -- sleep 30 > "$TMP/slot-w1.log" 2>&1 &
w1=$!
"${FWT[@]}" execution slot --cpu -- sleep 30 > "$TMP/slot-w2.log" 2>&1 &
w2=$!
if held "$TMP/slot-w1.log" "slot 1 of 3, GPU token 1 of 1 held" && held "$TMP/slot-w2.log" "slot 3 of 3 held"; then
  expect "--holders lists the two held slots" 0 '"event":"held"' -- "${FWT[@]}" execution slot --holders
  kinds=$(jq -r '"\(.slot) \(.kind) \(.slots) \(.box)"' <<<"$out" 2>/dev/null | tr '\n' ' ')
  [ "$kinds" = "1 gpu 3 testbox 3 cpu 3 testbox " ] && ok "...with their kinds: the GPU token and the --cpu batch's slot" \
    || ko "--holders listed '$kinds', want slot 1 gpu and slot 3 cpu -- $out"
  if [ -r /proc/locks ]; then
    who=$(jq -r '"\(.slot) \(.source) \(.pid) \(.unknown | length) \(.command | test("sleep 30")) \(.cwd != null)"' <<<"$out" 2>/dev/null | tr '\n' ' ')
    [ "$who" = "1 proc-locks $w1 0 true true 3 proc-locks $w2 0 true true " ] && ok "...each with its holder's pid, command and cwd read from /proc/locks" \
      || ko "--holders did not name the holders $w1 and $w2 from /proc/locks: '$who' -- $out"
  else
    who=$(jq -r '"\(.source) \(.pid) \(.unknown | keys | join(","))"' <<<"$out" 2>/dev/null | sort -u | tr '\n' ' ')
    [ "$who" = "flock-test null command,cwd,pid,user " ] && ok "...and with no /proc/locks, each holder's fields null and named in unknown" \
      || ko "--holders without /proc/locks said '$who' -- $out"
  fi
  # THE CONFIRMATION (ludics-lite#712): each line carries its holder record, confirmed by the lock
  # table where the box has one, and elsewhere by lsof (the wrapper keeps the slot file open).
  by=lsof; [ -r /proc/locks ] && by=proc-locks
  recs=$(jq -r '"\(.slot) \(.record.verdict) \(.record.by) \(.record.pid) \(.record.command) \(.record.deadline) \(.record.taken != null)"' <<<"$out" 2>/dev/null | tr '\n' ' ')
  [ "$recs" = "1 confirmed $by $w1 sleep 30 null true 3 confirmed $by $w2 sleep 30 null true " ] &&
    ok "...each with its holder record, confirmed by $by: its pid, command and cap" ||
    ko "--holders did not confirm the records of $w1 and $w2 by $by: '$recs' -- $out"
fi
kill -9 "$w1" "$w2" 2>/dev/null; wait "$w1" 2>/dev/null; wait "$w2" 2>/dev/null
# ...and a stale record, of a live pid of this user that does not hold the slot (this suite's own
# shell), reads unconfirmed, naming the holder that has it open and showing nothing of the record.
"${FWS[@]}" execution slot -- sleep 30 > "$TMP/slot-st.log" 2>&1 &
st=$!
if held "$TMP/slot-st.log" "slot 1 of 1 held"; then
  printf '{"pid": %d, "command": ["stale"], "started": 1, "deadline": null}\n' "$$" > "$HOME/.local/state/fleet-execution-slots/testbox/slot.1"
  expect "--holders reads a stale record unconfirmed" 0 '"verdict":"unconfirmed"' -- "${FWS[@]}" execution slot --holders
  rec=$(jq -r '"\(.record.by) \(.record.pid) \(.record.command) \(.record.pids | index('"$st"') != null)"' <<<"$out" 2>/dev/null)
  [ "$rec" = "$by $$ null true" ] && ok "...by $by, naming the holder $st and not the record's command" ||
    ko "--holders on a stale record said '$rec', want '$by $$ null true' -- $out"
fi
kill -9 "$st" 2>/dev/null; wait "$st" 2>/dev/null
# ludics#1745: a batch's --own-checkout goes into its holder record resolved (the spelling a launch
# records as the worker's worktree, pwd -P; here through a symlinked parent), shown once confirmed,
# and `status --slots` prints the box's listing for wave drive's A STALL, the status line last.
mkdir -p "$TMP/own-real/wt" && ln -sfn "$TMP/own-real" "$TMP/own-link"
own_wt="$(CDPATH= cd "$TMP/own-real/wt" && pwd -P)"
"${FWS[@]}" execution slot --own-checkout "$TMP/own-link/wt" -- sleep 30 > "$TMP/slot-own.log" 2>&1 &
ow=$!
if held "$TMP/slot-own.log" "slot 1 of 1 held"; then
  expect "--holders shows a confirmed hold's own checkout, resolved" 0 "\"verdict\":\"confirmed\".*\"own_checkout\":\"$own_wt\"" -- \
    "${FWS[@]}" execution slot --holders
  expect "status --slots prints the box's listing as SLOT lines" 3 "^SLOT {.*\"own_checkout\":\"$own_wt\"" -- \
    env FLEET_SKILLS_REPO="$HERE/../.." "${FWS[@]}" status testbox nobody --slots
  grep -qx SLOTS <<<"$out" && [ "$(tail -n 1 <<<"$out" | cut -c1-8)" = "UNKNOWN " ] &&
    ok "...after its SLOTS line, the status line last" || ko "status --slots layout -- $out"
fi
kill -9 "$ow" 2>/dev/null; wait "$ow" 2>/dev/null
expect "status --slots says a listing that did not run, never an empty one" 3 "^SLOT? exit=" -- \
  env FLEET_SKILLS_REPO="$TMP/no-skills" "${FWS[@]}" status testbox nobody --slots
grep -qx SLOTS <<<"$out" && ko "...yet printed SLOTS -- $out" || ok "...with no SLOTS line"
for wi in $(seq 50); do out=$("${FWT[@]}" execution slot --holders 2>&1); [ -z "$out" ] && break; sleep 0.1; done
[ -z "$out" ] && ok "--holders lists nothing once the batches are gone" || ko "--holders still lists holders after the kill -- $out"
expect "--holders takes no other word" 2 "--holders takes no other word" -- "${FWT[@]}" execution slot --holders --cpu
expect "a host with no fleet name has no probe answer" 2 "this host has no fleet name" -- \
  env FLEET_LOCAL_BOX= FLEET_BOXES="testbox other" "$FW" execution slot --probe
# THE PROBE WITHOUT PYTHON: any answer but the PROBE line sends a project runner on without a
# slot, so the probe needs no Python >= 3.12 (scripts/py's probe finds none here).
expect "the probe answers on a box with no Python >= 3.12" 0 "^EXECUTION SLOT PROBE testbox 3 1$" -- \
  env LUDICS_PY_CANDIDATES="$TMP/no-python" "${FWT[@]}" execution slot --probe
expect "...and says the spec's own counts" 0 "^EXECUTION SLOT PROBE testbox 007 007$" -- \
  env FLEET_BOX_CORRECTNESS_SLOTS="testbox=007" "${FWS[@]}" execution slot --probe
expect "...and a non-probe still needs one (scripts/py's refusal, exit 2)" 2 "no Python >= 3.12 found" -- \
  env LUDICS_PY_CANDIDATES="$TMP/no-python" "${FWS[@]}" execution slot --wait 0 -- echo no-python
# THE PROBE'S WORDS (fleet-worker.sh): the shell answers a probe line exactly when Python's
# parse_slot and probe answer it, and with Python's line; every other line is Python's to refuse.
# The oracle is Python itself (scripts/py -m ludics.fleetworker, run directly, so the shell's
# answer cannot stand in for it); the shell's side runs with no Python >= 3.12, where a line it does
# not recognize gets scripts/py's refusal. The words tried are a superset that the oracle judges:
# every `--word` in SLOT_USAGE (Python's side; an option parse_slot takes but its usage text does
# not name is outside this pin) and every `--word` in the text of fleet-worker.sh's fw_is_probe,
# from its `fw_is_probe() {` line to the first lone `}` (the shell's side; a word spelled there only
# through a variable, or a glob label its own literal prefix does not match, is outside it). Each is
# tried bare, with a good value, a bad one, as `=5` and before --probe, plus the pairs below.
PY="$HERE/../../scripts/py"
FWT_ENV=(env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=3" FLEET_BOX_GPU_TOKENS="testbox=1")
usage_text=$("$PY" -c 'from ludics.fleetworker.slot import SLOT_USAGE; print(SLOT_USAGE)' 2>&1) || ko "could not read SLOT_USAGE (setup): $usage_text"
shell_text=$(awk '/^fw_is_probe\(\) \{$/ { f = 1 } f { print } f && /^}$/ { exit }' "$FW")
probe_words=$({ grep -o -- '--[a-z][a-z-]*' <<<"$usage_text"; grep -o -- '--[a-z][a-z-]*' <<<"$shell_text"; } | LC_ALL=C sort -u)
# probe_verdict <output> <status>: the PROBE line a run answered, or `refused`.
probe_verdict() {
  local line
  line=$(grep '^EXECUTION SLOT PROBE ' <<<"$1")
  if [ "$2" -eq 0 ] && [ -n "$line" ]; then printf '%s\n' "$line"; else printf 'refused\n'; fi
}
pin_tried=0; pin_answered=0; pin_refused=0; pin_drift=""
# pin_line <args...>: one `execution slot` line, judged by Python and answered by the shell.
pin_line() {
  local py_out py_rc sh_out sh_rc want got
  py_out=$("${FWT_ENV[@]}" "$PY" -m ludics.fleetworker "$FW" execution slot "$@" 2>&1); py_rc=$?
  sh_out=$(env LUDICS_PY_CANDIDATES="$TMP/no-python" "${FWT_ENV[@]}" "$FW" execution slot "$@" 2>&1); sh_rc=$?
  want=$(probe_verdict "$py_out" "$py_rc"); got=$(probe_verdict "$sh_out" "$sh_rc")
  pin_tried=$((pin_tried + 1))
  if [ "$want" = refused ]; then pin_refused=$((pin_refused + 1)); else pin_answered=$((pin_answered + 1)); fi
  [ "$want" = "$got" ] || pin_drift="$pin_drift
  execution slot $*: Python says '$want', the shell '$got' ($sh_out)"
}
case "$probe_words" in *--probe*) ;; *) ko "the pin found no --probe in SLOT_USAGE or fw_is_probe (setup): $usage_text" ;; esac
while IFS= read -r w; do
  [ -n "$w" ] || continue
  pin_line --probe "$w"
  pin_line --probe "$w" 5
  pin_line --probe "$w" x
  pin_line --probe "$w=5"
  pin_line "$w" 5 --probe
done <<<"$probe_words"
pin_line --probe --cpu --gpu
pin_line --probe --gpu --gpu
pin_line --probe --wait-window=
pin_line --probe -- echo x
if [ -z "$pin_drift" ] && [ "$pin_answered" -ge 5 ] && [ "$pin_refused" -ge 5 ]; then
  ok "the shell answers a probe line exactly when Python does, with Python's line ($pin_tried lines: $pin_answered answered, $pin_refused refused)"
else
  ko "the shell's probe words drifted from parse_slot ($pin_tried lines: $pin_answered answered, $pin_refused refused):$pin_drift"
fi
# The wrapper hands the batch its caller's environment: scripts/py's PYTHONPATH (the checkout's lib/)
# must not reach the batch, set or unset.
mkdir -p "$TMP/pp"
expect "a slot's batch keeps the caller's PYTHONPATH" 0 "^pp=$TMP/pp$" -- \
  env PYTHONPATH="$TMP/pp" "${FWS[@]}" execution slot --wait 0 -- sh -c 'echo "pp=${PYTHONPATH-unset}"'
expect "...and the caller's lack of one" 0 "^pp=unset$" -- \
  env -u PYTHONPATH "${FWS[@]}" execution slot --wait 0 -- sh -c 'echo "pp=${PYTHONPATH-unset}"'
expect "...and so does a hold's" 0 "^pp=$TMP/pp$" -- \
  env PYTHONPATH="$TMP/pp" "${FWS[@]}" execution hold -- sh -c 'echo "pp=${PYTHONPATH-unset}"'
expect "...and its lack of one" 0 "^pp=unset$" -- \
  env -u PYTHONPATH "${FWS[@]}" execution hold -- sh -c 'echo "pp=${PYTHONPATH-unset}"'
# THE NESTED SLOT (ahrefs/ocannl#1004): a held slot exports its marker, and an `execution slot`
# inside it runs under that slot instead of taking another -- a runner that takes its own slot
# inside a worker's wrapper must not hold two, or deadlock a full box.
expect "a held slot exports its marker to the command" 0 "^testbox 1 1 gpu$" -- \
  "${FWS[@]}" execution slot --wait 0 -- sh -c 'echo "$FLEET_SLOT_HELD"'
expect "a slot taken --cpu past the tokens is marked cpu" 0 "^testbox 3 3 cpu$" -- \
  "${FWT[@]}" execution slot --wait 0 --cpu -- sh -c 'echo "$FLEET_SLOT_HELD"'
expect "a nested execution slot on a one-slot box runs inside the held slot (no deadlock, no refusal)" 0 "inside slot 1 of 1, held by an enclosing batch, for: echo nested-ran" -- \
  "${FWS[@]}" execution slot --wait 0 -- "$FW" execution slot --wait 0 -- echo nested-ran
grep -q "^nested-ran$" <<<"$out" && ok "...and the inner command ran" || ko "the nested command did not run -- $out"
expect "...and returns the inner command's own status (3 is not read as a verdict)" 3 "inside slot 1 of 1" -- \
  "${FWS[@]}" execution slot --wait 0 -- "$FW" execution slot --wait 0 -- sh -c 'exit 3'
expect "a nested --cpu batch runs inside an enclosing GPU token" 0 "inside slot 1 of 3" -- \
  "${FWT[@]}" execution slot --wait 0 -- "$FW" execution slot --wait 0 --cpu -- echo cpu-in-token
expect "a nested GPU batch inside a slot taken --cpu is refused" 1 "EXECUTION SLOT REFUSED testbox: this batch runs inside slot 3 of 3, which an enclosing batch took as --cpu" -- \
  "${FWT[@]}" execution slot --wait 0 --cpu -- "$FW" execution slot --wait 0 -- echo gpu-in-cpu
expect "a marker naming a slot nobody holds is ignored, and a slot is taken" 0 "slot 1 of 1 held for: echo stale" -- \
  env FLEET_SLOT_HELD="testbox 1 1 gpu" "${FWS[@]}" execution slot --wait 0 -- echo stale
grep -q "does not cover this batch (slot 1 is not held)" <<<"$out" && ok "...saying why" || ko "the stale marker was not reported -- $out"
expect "a marker naming another box is ignored" 0 "slot 1 of 1 held for: echo other-box" -- \
  env FLEET_SLOT_HELD="other 1 1 gpu" "${FWS[@]}" execution slot --wait 0 -- echo other-box
expect "a malformed marker is ignored" 0 "slot 1 of 1 held for: echo malformed" -- \
  env FLEET_SLOT_HELD="garbage" "${FWS[@]}" execution slot --wait 0 -- echo malformed
# A marker for a HELD slot, exported by hand beside a real holder: the marker is judged by the
# lock, so it runs inside -- the holder's slot is the box's bound either way, and the batch adds
# to its load only as much as the holder's own children would.
"${FWS[@]}" execution slot -- sleep 30 > "$TMP/slot-n1.log" 2>&1 &
n1=$!
if held "$TMP/slot-n1.log" "slot 1 of 1 held"; then
  expect "a hand-exported marker for a held slot runs inside it" 0 "inside slot 1 of 1" -- \
    env FLEET_SLOT_HELD="testbox 1 1 gpu" "${FWS[@]}" execution slot --wait 0 -- echo beside-holder
  expect "...while a batch with no marker is still refused" 1 "all 1 run-time correctness slots busy" -- \
    "${FWS[@]}" execution slot --wait 0 -- echo no-marker
fi
kill -9 "$n1" 2>/dev/null; wait "$n1" 2>/dev/null
# THE DETACHED BATCH (ludics-lite#181): `--bg <parent>` runs the same slot-held batch under
# bg-run.sh's `spawn`, returning the run directory at once; bg-run.sh's `wait` is its one wait. The
# commands wait on a gate file, so each is seen holding its slot after the call that started it
# returned.
# shellcheck disable=SC2016 # the batch's own sh expands these
GATED='while [ ! -e "$0" ]; do sleep 0.1; done; echo gated-done; exit "$1"'
bgcmd=(sh -c "$GATED" "$TMP/slot-bg-gate1" 3)
expect "execution slot --bg returns at once with a bg-run.sh run directory" 0 "^$TMP/slot-bg/run-1$" -- \
  "${FWS[@]}" execution slot --bg "$TMP/slot-bg" -- "${bgcmd[@]}"
bgd="$TMP/slot-bg/run-1"
if [ "$out" = "$bgd" ] && held "$bgd/log" "slot 1 of 1 held for: sh -c"; then
  ok "...whose detached batch takes the slot"
  expect "...and holds it after the call returned: a foreground batch is refused" 1 "all 1 run-time correctness slots busy" -- \
    "${FWS[@]}" execution slot --wait 0 -- echo beside-bg
  expect "...and bg-run.sh wait reads it RUNNING" 3 RUNNING -- "$BGR" wait "$bgd" --within 0
  : > "$TMP/slot-bg-gate1"
  expect "...then the batch's own status (rc=3)" 0 "rc=3" -- "$BGR" wait "$bgd" --within 30
  grep -q "^gated-done$" "$bgd/log" && ok "...with its output in the run's log" || ko "the --bg batch's log: $(cat "$bgd/log")"
  expect "...and the slot is free once it ends" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo after-bg
else ko "the --bg batch printed $out and never took the slot: $(cat "$bgd/log" 2>/dev/null)"; fi
bgkill "$bgd"
# Inside an enclosing slot the detached batch runs under it, and keeps it held past the end of
# the enclosing command that spawned it: the flock is inherited, like FLEET_SLOT_HELD.
bgcmd=(sh -c "$GATED" "$TMP/slot-bg-gate2" 0)
expect "a --bg batch inside an enclosing slot returns its directory from within it" 0 "$TMP/slot-bg/run-2" -- \
  "${FWS[@]}" execution slot --wait 0 -- "$FW" execution slot --wait 0 --bg "$TMP/slot-bg" -- "${bgcmd[@]}"
bgd="$TMP/slot-bg/run-2"
if held "$bgd/log" "inside slot 1 of 1, held by an enclosing batch"; then
  ok "...and runs inside that slot rather than waiting for a second one"
  expect "...which stays held after the enclosing command ended" 1 "all 1 run-time correctness slots busy" -- \
    "${FWS[@]}" execution slot --wait 0 -- echo beside-nested-bg
  : > "$TMP/slot-bg-gate2"
  expect "...until the batch ends (rc=0)" 0 "rc=0" -- "$BGR" wait "$bgd" --within 30
  expect "...and then it is free" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo after-nested-bg
else ko "the nested --bg batch did not run inside the enclosing slot: $(cat "$bgd/log" 2>/dev/null)"; fi
bgkill "$bgd"
# bgkill itself: it ends a live run, and leaves alone a process that merely holds a recorded pid now,
# told by its start time (a ps-style token, which is read alike on Linux and macOS). The bystander
# exits 0 only once released after bgkill, so its wait status shows any signal that reached it.
bgd=$("$BGR" spawn "$TMP/slot-bg-kill" -- sleep 45)
bgkill "$bgd"
expect "bgkill ends a live run" 7 STOPPED -- "$BGR" wait "$bgd" --within 0
# shellcheck disable=SC2016 # the bystander's own sh expands these
sh -c 'n=0; until [ -e "$0" ]; do n=$((n + 1)); [ "$n" -lt 450 ] || exit 1; sleep 0.1; done' "$TMP/slot-bg-release" &
bystander=$!
mkdir "$TMP/slot-bg-reused" &&
  printf '%s\n' "$bystander" ThuJan100:00:001970 > "$TMP/slot-bg-reused/pid" &&
  cp "$TMP/slot-bg-reused/pid" "$TMP/slot-bg-reused/cpid" || ko "could not record the bystander's pid (setup)"
bgkill "$TMP/slot-bg-reused"
: > "$TMP/slot-bg-release"
wait "$bystander" 2>/dev/null; src=$?
[ "$src" -eq 0 ] && ok "...and spares a process that only holds a recorded pid" ||
  ko "bgkill signalled a process that only holds a recorded pid (its status: $src)"
# THE LOST RESULT (ludics#1926): a batch that exits 0 having filled the volume of its run directory
# leaves no exit status there, and the caller's wait says why.
small_volume "$TMP/slot-full"; src=$?
if [ "$src" -eq 0 ]; then
  bgd=$("${FWS[@]}" execution slot --bg "$TMP/slot-full" -- sh -c "$FILL_RUN_DIR")
  expect "a --bg batch that leaves its run directory unwritable reads DIED, with the reason" 5 \
    "^DIED (.*$LOST_WHY, so the run's exit status and log may be lost" -- "$BGR" wait "$bgd" --within 60
  [ ! -s "$bgd/rc" ] && grep -q "slot 1 of 1 held for: sh -c" "$bgd/log" && ok "...having run in its slot and published no rc" ||
    ko "the filled run directory: $(ls -A "$bgd"); log: $(cat "$bgd/log")"
  bgkill "$bgd"
elif [ "$src" -ne 2 ]; then ko "could not make the small volume (setup)"; fi
small_volume_gone "$TMP/slot-full" || ko "could not take the small volume away (setup)"
# The detached batch starts with INT and HUP at their default dispositions (ludics-lite#524), so a
# suite that signals its own children runs under --bg as in the foreground: a batch that signals
# itself dies of it, through the slot's wrapper, where before the run inherited both ignored.
for sc in INT:130 HUP:129; do
  sig=${sc%%:*}
  "${FWS[@]}" execution slot --bg "$TMP/slot-bg-sig" -- sh -c 'kill -"$0" $$; sleep 1; echo "survived $0"' "$sig" > "$TMP/slot-bg-sig.out" 2>&1
  bgd=$(tail -n 1 "$TMP/slot-bg-sig.out")
  expect "a --bg batch dies of the $sig it sends itself (rc=${sc#*:})" 0 "rc=${sc#*:}" -- "$BGR" wait "$bgd" --within 30
  grep -q "^survived" "$bgd/log" 2>/dev/null && ko "...but it survived $sig: $(cat "$bgd/log")" || ok "...rather than surviving it"
  bgkill "$bgd"
done
# THE STOPPED RUNNER (wave-20261031 post-1-task-16, ahrefs/ocannl#1727): bg-run.sh stop on a --bg
# batch ends the whole tree the slot started. The stand-in runner is shaped like a test runner: a
# launcher that takes the worktree's run lock (fd 9) and a supervisor in the batch's group, whose
# child phase (`_resolve`) leads a group of its own, ignores TERM and blocks, holding the lock and
# the slot's flock it inherited. The slot's group kill never reaches that group, and a stop that
# signalled only its own left it running behind a STOPPED, refusing the next batch in the worktree.
mkdir -p "$TMP/stub-runner/tools"
cat > "$TMP/stub-runner/tools/test-run.sh" <<'EOF'
#!/usr/bin/env bash
case $1 in
  run)
    exec 9>>"$2"
    perl -e 'use Fcntl qw(:flock); exit(flock(STDIN, LOCK_EX | LOCK_NB) ? 0 : 1)' <&9 || { echo "test-run: another test-run is active"; exit 2; }
    perl -e 'my $c = fork(); if (!$c) { setpgrp(0, 0); exec @ARGV } waitpid($c, 0); exit($? >> 8)' "$0" _resolve "$3" &
    wait "$!" ;;
  _resolve) trap '' TERM; echo "$$" > "$2.tmp"; mv "$2.tmp" "$2"; while :; do sleep 1; done ;;
esac
EOF
chmod +x "$TMP/stub-runner/tools/test-run.sh"
rlock="$TMP/stub-runner/run.lock"
expect "a --bg runner batch returns its run directory" 0 "^$TMP/slot-bg-stop/run-1$" -- \
  "${FWS[@]}" execution slot --bg "$TMP/slot-bg-stop" -- "$TMP/stub-runner/tools/test-run.sh" run "$rlock" "$TMP/stub-runner/resolve.pid"
bgd="$TMP/slot-bg-stop/run-1"
rpid=
for _ in $(seq 100); do [ -s "$TMP/stub-runner/resolve.pid" ] && rpid=$(cat "$TMP/stub-runner/resolve.pid") && break; sleep 0.2; done
if [ -n "$rpid" ]; then
  expect "bg-run.sh stop on it ends the runner's phase in a group of its own, after the grace" 0 \
    "^STOPPED $bgd: process group [0-9]* and the run's groups [0-9 ]* outside it (TERM, then KILL after 1 s)$" -- \
    env BG_RUN_STOP_GRACE=1 "$BGR" stop "$bgd"
  case $(ps -o stat= -p "$rpid" 2>/dev/null) in ''|Z*) ok "...the phase (_resolve) is gone" ;;
    *) ko "...the phase (_resolve, $rpid) outlived the stop"; kill -9 "$rpid" 2>/dev/null ;; esac
  expect "...a wait there reads STOPPED" 7 STOPPED -- "$BGR" wait "$bgd" --within 0
  expect "...the slot is free" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo after-stopped-runner
  expect "...and so is the worktree's run lock: the next runner batch takes it" 0 "rc=0" -- \
    sh -c 'd=$("$@") && "$0" wait "$d" --within 30' "$BGR" "${FWS[@]}" execution slot --bg "$TMP/slot-bg-stop" -- \
    perl -e 'use Fcntl qw(:flock); open my $f, ">>", $ARGV[0] or exit 3; exit(flock($f, LOCK_EX | LOCK_NB) ? 0 : 1)' "$rlock"
else
  ko "the stub runner's phase never wrote its pid: $(cat "$bgd/log" 2>/dev/null)"
fi
bgkill "$bgd"
# THE GRACES (ludics#827): a runner whose own cleanup on a TERM takes 12 s, longer than the 10 s every
# layer used to give it, finishes under bg-run.sh stop when its grace is the input: the slot gives
# its group the input plus two margins, and the stop gives the run the input plus five, recorded at
# the spawn, so the stop needs no input of its own. The control is the same runner under an input of
# 0, which puts the slot's grace back at the old 10 s: the slot's KILL cuts the cleanup.
# shellcheck disable=SC2016 # the runner's own sh expands these
GRUN='trap "sleep 12; echo cleaned > \"$0\"; exit 0" TERM; : > "$1"; while :; do sleep 1; done'
for gc in 12:22:cleaned 0:10:cut; do
  gr=${gc%%:*}; gs=${gc#*:}; gs=${gs%%:*}; gw=${gc##*:}
  rm -f "$TMP/grace-clean" "$TMP/grace-ready"
  env FLEET_RUNNER_GRACE="$gr" "${FWS[@]}" execution slot --bg "$TMP/slot-bg-grace" -- \
    sh -c "$GRUN" "$TMP/grace-clean" "$TMP/grace-ready" > "$TMP/grace.out" 2>&1
  bgd=$(tail -n 1 "$TMP/grace.out")
  for _ in $(seq 100); do [ -e "$TMP/grace-ready" ] && break; sleep 0.2; done
  if [ -e "$TMP/grace-ready" ]; then
    expect "a stop under FLEET_RUNNER_GRACE=$gr ends the runner's tree on its TERM alone" 0 \
      "^STOPPED $bgd: process group [0-9]* and the run's groups [0-9 ]* outside it (TERM)$" -- \
      env -u FLEET_RUNNER_GRACE "$BGR" stop "$bgd"
    grep -q "SIGTERM received: ending the command's process group [0-9]* (SIGTERM, then SIGKILL after ${gs}s)$" "$bgd/log" \
      && ok "...the slot giving the runner's group ${gs} s" || ko "...the slot's grace was not ${gs} s: $(cat "$bgd/log")"
    if [ "$gw" = cleaned ]; then
      [ "$(cat "$TMP/grace-clean" 2>/dev/null)" = cleaned ] && ok "...and the runner's 12 s cleanup completed" \
        || ko "...but the runner's 12 s cleanup was cut: $(cat "$bgd/log")"
    else
      [ ! -e "$TMP/grace-clean" ] && ok "...and the control's 12 s cleanup was cut by the slot's KILL at 10 s" \
        || ko "...but the control's cleanup completed, so the fixture does not show the grace"
    fi
    expect "...a wait there reads STOPPED" 7 STOPPED -- "$BGR" wait "$bgd" --within 0
  else
    ko "the graces runner never started: $(cat "$TMP/grace.out" "$bgd/log" 2>/dev/null)"
  fi
  bgkill "$bgd"
done
expect "a FLEET_RUNNER_GRACE that is not a whole number is refused before the slot is taken" 2 \
  "execution slot: FLEET_RUNNER_GRACE must be a whole number" -- env FLEET_RUNNER_GRACE=soon "${FWS[@]}" execution slot -- true
expect "--bg on a host with no fleet name is refused in the foreground" 2 "no fleet name" -- \
  env -u FLEET_LOCAL_BOX FLEET_HOSTNAME_MAP="nomatch*=testbox" "$FW" execution slot --bg "$TMP/slot-bg-none" -- echo x
[ ! -e "$TMP/slot-bg-none" ] && ok "...and allocates no run directory" || ko "a refused --bg allocated $TMP/slot-bg-none"
expect "--bg takes an absolute parent, as bg-run.sh does" 2 "absolute" -- "${FWS[@]}" execution slot --bg rel/runs -- echo x
expect "--bg with --probe is a usage error" 2 "--probe takes no --bg" -- "${FWS[@]}" execution slot --probe --bg "$TMP/slot-bg"
expect "--cpu and --gpu together are a usage error" 2 "exclusive" -- "${FWT[@]}" execution slot --cpu --gpu -- true
expect "a token count below one is refused, as a slot count is" 1 "FLEET_BOX_GPU_TOKENS entry must be <box>=<positive n>: testbox=0" -- \
  env FLEET_BOXES="testbox other" FLEET_BOX_GPU_TOKENS="testbox=0" "$FW" execution slot -- true
expect "...and one naming a box outside the roster" 1 "FLEET_BOX_GPU_TOKENS names stale-box, which is not in FLEET_BOXES" -- \
  env FLEET_BOXES="testbox other" FLEET_BOX_GPU_TOKENS="stale-box=1" "$FW" execution slot -- true
}

section "execution slot (sleep guard, holds, windows, groups)" && {
# Split from `execution slot` to keep each under the section watchdog (#1649).
need_slot_fixture
# The OS-level sleep guard (ludics-lite#317). The stub logs its arguments and its pid and, like
# the real systemd-inhibit, runs the command after its options -- the helper that holds the
# inhibitor for as long as the batch's lifetime pipe is open; INHIBIT_DENY is polkit refusing
# the block, which the real one reports as "Failed to inhibit: Access denied" and exit 1.
mkdir -p "$TMP/inhibit"
cat > "$TMP/inhibit/systemd-inhibit" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$INHIBIT_LOG"
printf '%s\n' "$$" > "$INHIBIT_PID"
[ -z "${INHIBIT_DENY:-}" ] || { echo "Failed to inhibit: Access denied (stub)" >&2; exit 1; }
while [ "$#" -gt 0 ]; do case "$1" in --) shift; break ;; --*) shift ;; *) break ;; esac; done
exec "$@"
EOF
chmod +x "$TMP/inhibit/systemd-inhibit"
export INHIBIT_LOG="$TMP/inhibit.log" INHIBIT_PID="$TMP/inhibit.pid"
HELPER_ARGV="-- sh -c echo HELD; exec cat >/dev/null"
# gone <pidfile>: the helper recorded there has exited (the inhibitor is released), within 10s.
gone() {
  local i pid; pid=$(cat "$1" 2>/dev/null) || return 1
  for i in $(seq 20); do kill -0 "$pid" 2>/dev/null || return 0; sleep 0.5; done
  return 1
}
FWI=(env FLEET_SYSTEMD_INHIBIT="$TMP/inhibit/systemd-inhibit" FLEET_BOXES="testbox other" "$FW")
: > "$INHIBIT_LOG"
expect "on a host with systemd-inhibit a slot's batch runs under a sleep:idle block inhibitor" 3 "EXECUTION HOLD testbox: sleep:idle block inhibitor held for: testbox slot 1 of 1: sh -c exit 3" -- \
  "${FWI[@]}" execution slot -- sh -c 'exit 3'
grep -Fxq -- "--what=sleep:idle --mode=block --who=fleet-worker --why=testbox slot 1 of 1: sh -c exit 3 $HELPER_ARGV" "$INHIBIT_LOG" &&
  ok "...as systemd-inhibit --mode=block, never block-weak, which the caller's own uid would ignore" || ko "the batch did not run under the block inhibitor: $(cat "$INHIBIT_LOG")"
grep -q "slot 1 of 1 held for: sh -c exit 3" <<<"$out" && ok "...inside the slot, which it still holds" || ko "the inhibited batch lost its slot line: $out"
gone "$INHIBIT_PID" && ok "...and the inhibitor is released when the batch ends" || ko "the inhibitor helper outlived the batch"
# The inhibitor is held BESIDE the batch, never around it (PR #323 review, round 1: under a
# systemd-inhibit wrapper the pid a caller holds was systemd-inhibit's). That pid is the slot's
# wrapper, the batch's parent, and the batch leads a process group of its own (ludics-lite#566):
# killing the wrapper outright ends the batch through its guardian, which frees the slot and
# releases the inhibitor.
"${FWI[@]}" execution slot -- sleep 30 > "$TMP/slot-i0.log" 2>&1 &
ipid=$!
if held "$TMP/slot-i0.log" "block inhibitor held"; then
  kill -0 "$(cat "$INHIBIT_PID")" 2>/dev/null && ok "an inhibited batch's helper is alive while the batch runs" || ko "the helper was not running under a live batch"
  ichild=""
  for _ in $(seq 50); do ichild=$(pgrep -P "$ipid" sleep 2>/dev/null) && break; sleep 0.1; done
  [ -n "$ichild" ] && [ "$(ps -o pgid= -p "$ichild" | tr -d ' ')" = "$ichild" ] && # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
    ok "...and the batch, the child of the pid the caller holds, leads a process group of its own" ||
    ko "the batch is not a group leader under the caller's pid: child=$ichild $(ps -o pid,pgid,comm -p "${ichild:-$ipid}")"
  kill -KILL "$ipid"; wait "$ipid" 2>/dev/null
  gone "$INHIBIT_PID" && ok "...killing that pid releases the inhibitor" || ko "the inhibitor outlived its killed batch"
  expect "...and frees the slot" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo after-inhibited-kill
fi
# The batch still inherits the slot flock, as it did unwrapped: a descendant that outlives the
# batch's top process keeps both the slot and the inhibitor, since it is still using the box.
: > "$INHIBIT_LOG"
"${FWI[@]}" execution slot -- sh -c 'sleep 30 & echo "child $!"' > "$TMP/slot-i1.log" 2>&1
child=$(sed -n 's/^child //p' "$TMP/slot-i1.log")
if [ -n "$child" ] && kill -0 "$child" 2>/dev/null; then
  expect "a descendant outliving its batch still holds the slot" 1 "slots busy" -- "${FWS[@]}" execution slot --wait 0 -- echo while-child
  kill -0 "$(cat "$INHIBIT_PID")" 2>/dev/null && ok "...and the inhibitor" || ko "the inhibitor was released under a still-running descendant"
  kill "$child"
  gone "$INHIBIT_PID" && ok "...until it exits" || ko "the inhibitor outlived the last descendant"
else ko "no surviving descendant to test with: $(cat "$TMP/slot-i1.log")"; fi
: > "$INHIBIT_LOG"
expect "without systemd-inhibit or caffeinate the batch runs bare, and says nothing about it" 0 "slot 1 of 1 held for: echo bare" -- "${FWS[@]}" execution slot -- echo bare
grep -q "EXECUTION HOLD" <<<"$out" && ko "the bare arm announced an inhibitor: $out" || ok "...with no hold line"
[ -s "$INHIBIT_LOG" ] && ko "the bare arm called systemd-inhibit: $(cat "$INHIBIT_LOG")" || ok "...and no systemd-inhibit call"
expect "a polkit refusal of the block runs the batch anyway, under a WARNING" 0 "WARNING: running WITHOUT a sleep inhibitor" -- \
  env INHIBIT_DENY=1 "${FWI[@]}" execution slot -- echo denied-but-ran
grep -q "^denied-but-ran$" <<<"$out" && grep -q "Access denied (stub)" <<<"$out" && ok "...naming the refusal, and the batch ran" || ko "a refused inhibitor stopped the batch or hid why: $out"
: > "$INHIBIT_LOG"
expect "a command that cannot be run is still the slot's own refusal under the inhibitor" 127 "EXECUTION SLOT REFUSED testbox: cannot run /nonexistent/runner" -- \
  "${FWI[@]}" execution slot -- /nonexistent/runner
[ -s "$INHIBIT_LOG" ] && ko "an unrunnable command took an inhibitor: $(cat "$INHIBIT_LOG")" || ok "...refused before any inhibitor is taken"
# macOS (ludics#538): no systemd-inhibit resolves, so the guard is caffeinate's sleep assertions,
# in the same helper shape. The stub logs its arguments and runs the command after `--`, as the
# real one runs its utility while it holds the assertions; the pmset stub lists the assertion the
# helper waits for, taken on behalf of its caller's pid, unless PMSET_NONE says none was taken.
mkdir -p "$TMP/mac"
# Named otherwise on purpose: the interface comes from which variable found it, not the file name.
sed 's/--\*) shift ;;/-*) shift ;;/' "$TMP/inhibit/systemd-inhibit" > "$TMP/mac/fleet-test-caffeinate"   # its options are short
cat > "$TMP/mac/pmset" <<'PMSET'
#!/bin/sh
[ "$*" = "-g assertions" ] && [ -z "${PMSET_NONE:-}" ] || exit 0
printf '   pid 1(caffeinate): [0x0] 00:00:00 PreventSystemSleep named: "caffeinate command-line tool"\n'
printf "\tDetails: caffeinate asserting on behalf of 'sh' (pid %s)\n" "$PPID"
PMSET
chmod +x "$TMP/mac/fleet-test-caffeinate" "$TMP/mac/pmset"
FWM=(env PATH="$TMP/mac:$PATH" FLEET_CAFFEINATE="$TMP/mac/fleet-test-caffeinate" "${FWS[@]}")
: > "$INHIBIT_LOG"
expect "on macOS (no systemd-inhibit) a slot's batch runs under caffeinate's sleep assertions" 0 "EXECUTION HOLD testbox: sleep assertions (caffeinate -i -s) held for: testbox slot 1 of 1: echo mac" -- \
  "${FWM[@]}" execution slot -- echo mac
grep -q -- "^-i -s -- sh -c i=0; until pmset -g assertions" "$INHIBIT_LOG" && ok "...as caffeinate -i -s, idle and system sleep both" || ko "the batch did not run under caffeinate -i -s: $(cat "$INHIBIT_LOG")"
gone "$INHIBIT_PID" && ok "...released when the batch ends" || ko "the caffeinate helper outlived the batch"
: > "$INHIBIT_LOG"
expect "...and a systemd-inhibit that resolves wins over caffeinate" 0 "sleep:idle block inhibitor held for: testbox slot 1 of 1: echo linux" -- \
  env PATH="$TMP/mac:$PATH" FLEET_CAFFEINATE="$TMP/mac/fleet-test-caffeinate" "${FWI[@]}" execution slot -- echo linux
grep -q -- "^--what=sleep:idle" "$INHIBIT_LOG" && ok "...called as systemd-inhibit" || ko "caffeinate was taken beside systemd-inhibit: $(cat "$INHIBIT_LOG")"
expect "a caffeinate that fails runs the batch anyway, under a WARNING with no polkit hint" 0 "WARNING: running WITHOUT a sleep inhibitor" -- \
  env INHIBIT_DENY=1 "${FWM[@]}" execution slot -- echo mac-denied-but-ran
grep -q "^mac-denied-but-ran$" <<<"$out" && ! grep -q polkit <<<"$out" && ok "...the batch ran, and no polkit grant is named" || ko "a failed caffeinate stopped the batch or named polkit: $out"
expect "a caffeinate whose assertion never shows is no guard: the batch runs under a WARNING" 0 "caffeinate took no sleep assertion within 5s" -- \
  env PMSET_NONE=1 "${FWM[@]}" execution slot -- echo mac-unasserted-but-ran
grep -q "^mac-unasserted-but-ran$" <<<"$out" && ! grep -q "sleep assertions (caffeinate -i -s) held" <<<"$out" && ok "...the batch ran, and no HELD line claims a guard" || ko "an unasserted caffeinate claimed the guard or stopped the batch: $out"
gone "$INHIBIT_PID" && ok "...and its helper is gone" || ko "the unasserted caffeinate helper lingered"
# `hold` is the measurement's wrapper: the slot refuses while a measurement is outstanding, the
# measurement's own included, so the guard has to come without the slot.
"${FWS[@]}" execution run "$(slotreq hold-correctness correctness)" >/dev/null || ko "could not reserve correctness hold control"
expect "execution hold refuses correctness with the slot remedy" 1 "hold-correctness is a correctness request; run it as: execution slot --cpu --wait 1800 --wait-window -- <command>; no hold taken" -- \
  "${FWS[@]}" execution hold --request hold-correctness -- echo MUST-NOT-RUN
grep -q '^MUST-NOT-RUN$' <<<"$out" && ko "correctness ran under a whole-box hold" || ok "correctness hold starts no command"
fixture_done hold-correctness
"${FWS[@]}" execution run "$(slotreq hold-measure measurement)" >/dev/null || ko "could not reserve the measurement (setup)"
: > "$INHIBIT_LOG"
expect "execution hold runs a measurement's runner under the inhibitor while the slot refuses it" 0 "sleep:idle block inhibitor held for: testbox hold: echo measured" -- \
  "${FWI[@]}" execution hold -- echo measured
grep -Fxq -- "--what=sleep:idle --mode=block --who=fleet-worker --why=testbox hold: echo measured $HELPER_ARGV" "$INHIBIT_LOG" && ok "...the same block inhibitor the slot takes" || ko "hold did not take the block inhibitor: $(cat "$INHIBIT_LOG")"
expect "...beside a slot that is refused for that very measurement" 1 "a measurement holds the box exclusively (hold-measure)" -- "${FWI[@]}" execution slot -- echo during
# THE MEASUREMENT'S OWN RUN (ludics-lite#480): a runner that takes the slot itself (OCANNL's
# tools/test-run.sh) inside its own measurement's `hold --request` runs under that hold, with no
# slot taken; every batch the registry and the hold's lock do not confirm is still refused.
: > "$INHIBIT_LOG"
expect "a slot inside its own measurement's hold runs under that hold instead of being refused" 0 "inside measurement hold-measure, held by an enclosing .execution hold.; no slot taken, for: echo own-run" -- \
  "${FWI[@]}" execution hold --request hold-measure -- "$FW" execution slot -- echo own-run
grep -q "^own-run$" <<<"$out" && ok "...and its command ran" || ko "the measurement's own batch did not run: $out"
grep -Eq "slot [0-9]+ of [0-9]+ held|REFUSED" <<<"$out" && ko "the measurement's own batch took a slot or was refused: $out" || ok "...taking no slot"
[ "$(grep -c -- "--what=sleep:idle" "$INHIBIT_LOG")" -eq 1 ] && grep -Fq -- "--why=testbox measurement hold-measure hold: " "$INHIBIT_LOG" &&
  ok "...under the hold's one sleep guard, which names the measurement" || ko "the measurement's own batch took a second guard, or the hold's names no measurement: $(cat "$INHIBIT_LOG")"
expect "...and the probe inside that hold reports it" 0 "^EXECUTION SLOT PROBE testbox 1 1 measurement hold-measure$" -- \
  "${FWS[@]}" execution hold --request hold-measure -- "$FW" execution slot --probe
expect "...where a probe with no Python >= 3.12 to judge the marker still answers, naming none" 0 "^EXECUTION SLOT PROBE testbox 1 1$" -- \
  "${FWS[@]}" execution hold --request hold-measure -- env LUDICS_PY_CANDIDATES="$TMP/no-python" "$FW" execution slot --probe
expect "...as does a slot nested a level deeper, through a shell" 0 "^deeper$" -- \
  "${FWS[@]}" execution hold --request hold-measure -- sh -c '"$1" execution slot -- "$1" execution slot -- echo deeper' _ "$FW"
# The slot inside its measurement's hold runs in the hold's process group, not one of its own, so
# the hold's group kill reaches everything it started (ludics-lite#566).
expect "a measurement hold's --deadline ends a grandchild that the slot inside it started" 124 "EXECUTION HOLD testbox: --deadline 2s reached" -- \
  "${FWS[@]}" execution hold --request hold-measure --deadline 2 -- "$FW" execution slot -- bash -c "sleep ${GM}10 & wait"
swept 10 && ok "...leaving no sleep behind" || ko "the hold's deadline missed the nested slot's grandchild: $(pgrep -fl "$(gmre 10)")"
"${FWS[@]}" execution hold --request hold-measure -- sleep 30 > "$TMP/hold-m0.log" 2>&1 &
m0=$!
if held "$TMP/hold-m0.log" "measurement hold-measure held"; then
  expect "an independent batch beside the live hold, with no marker, is still refused" 1 "a measurement holds the box exclusively (hold-measure); only a batch inside its own" -- \
    "${FWS[@]}" execution slot -- echo independent
  expect "...and its probe reports no measurement" 0 "^EXECUTION SLOT PROBE testbox 1 1$" -- "${FWS[@]}" execution slot --probe
fi
kill -9 "$m0" 2>/dev/null; wait "$m0" 2>/dev/null
expect "a marker naming another box is not confirmed, and the batch is refused" 1 "FLEET_MEASUREMENT_HELD='other hold-measure' does not cover this batch (another box's)" -- \
  "${FWS[@]}" execution hold --request hold-measure -- env FLEET_MEASUREMENT_HELD="other hold-measure" "$FW" execution slot -- echo other-box
grep -q "a measurement holds the box exclusively (hold-measure)" <<<"$out" && ok "...by the measurement" || ko "the other box's marker was not refused by the measurement: $out"
expect "a marker naming an unknown request is not confirmed, and the batch is refused" 1 "the registry has no outstanding measurement no-such-request on testbox" -- \
  "${FWS[@]}" execution hold --request no-such-request -- "$FW" execution slot -- echo unknown
grep -q "a measurement holds the box exclusively (hold-measure)" <<<"$out" && ok "...by the measurement" || ko "the unknown request's marker was not refused by the measurement: $out"
expect "a marker no live hold backs (copied by hand, or outliving its hold) is not confirmed" 1 "no .execution hold --request. is live on testbox" -- \
  env FLEET_MEASUREMENT_HELD="testbox hold-measure" "${FWS[@]}" execution slot -- echo stale
expect "...nor a malformed one" 1 "FLEET_MEASUREMENT_HELD='testbox' does not cover this batch (malformed)" -- \
  "${FWS[@]}" execution hold --request hold-measure -- env FLEET_MEASUREMENT_HELD="testbox" "$FW" execution slot -- echo malformed
expect "...and the probe reports neither" 0 "^EXECUTION SLOT PROBE testbox 1 1$" -- env FLEET_MEASUREMENT_HELD="testbox hold-measure" "${FWS[@]}" execution slot --probe
mkdir -p "$TMP/slot-nolock/testbox/measurement.lock"
expect "a hold whose lock cannot be taken still runs the measurement, saying so" 0 "WARNING: no measurement marker" -- \
  env FLEET_SLOT_STATE="$TMP/slot-nolock" "${FWS[@]}" execution hold --request hold-measure -- echo measured-unlocked
grep -q "^measured-unlocked$" <<<"$out" && ok "...and the runner ran" || ko "the unlocked hold did not run its command: $out"
expect "...while a slot inside it, with no marker, is refused" 1 "a measurement holds the box exclusively (hold-measure)" -- \
  env FLEET_SLOT_STATE="$TMP/slot-nolock" "${FWS[@]}" execution hold --request hold-measure -- "$FW" execution slot -- echo x
fixture_done hold-measure
"${FWS[@]}" execution run "$(slotreq hold-measure-2 measurement)" >/dev/null || ko "could not reserve the second measurement (setup)"
expect "a marker naming a concluded measurement is not confirmed beside an outstanding one" 1 "the registry has no outstanding measurement hold-measure on testbox" -- \
  "${FWS[@]}" execution hold --request hold-measure -- "$FW" execution slot -- echo concluded
grep -q "a measurement holds the box exclusively (hold-measure-2)" <<<"$out" && ok "...and the batch is refused by that one" || ko "the concluded request's marker was not refused: $out"
fixture_done hold-measure-2
# With nothing outstanding the hold still holds every slot of the box (THE DRAIN, ludics-lite#481),
# so a slot of the batch's own would wait for the very hold it runs in: it runs under the hold.
expect "...and with nothing outstanding the batch runs under the hold, which holds the box's slots" 0 "inside the enclosing .execution hold --request hold-measure., which holds this box's slots (the registry has no outstanding measurement hold-measure on testbox); no slot taken, for: echo after-measurements" -- \
  "${FWS[@]}" execution hold --request hold-measure -- "$FW" execution slot --wait 0 -- echo after-measurements
grep -q "^after-measurements$" <<<"$out" && ok "...and runs" || ko "the batch under a hold with nothing outstanding did not run: $out"
# THE CO-TENANTS (ludics-lite#566): a measurement's hold records the box's GPU-using processes
# outside its own tree when it opens and when it closes, and the measurement's conclusion cites the
# record. The probe is a stub nvidia-smi listing the hold itself (its parent) and every pid in
# $GPU_APPS: a planted sleep, and a leftover the hold's command adds to the list and leaves running in
# its group. Only the planted one is a co-tenant. The other probes are pointed at nothing.
mkdir -p "$TMP/gpu"
printf '%s\n' '#!/bin/sh' '[ -z "${GPU_SLOW:-}" ] || sleep "$GPU_SLOW"' 'echo "$PPID, fleet-hold, 1"' 'while read -r pid; do echo "$pid, stub-gpu-app, 640"; done < "$GPU_APPS"' > "$TMP/gpu/nvidia-smi"
chmod +x "$TMP/gpu/nvidia-smi"
FWG=(env GPU_APPS="$TMP/gpu/apps" FLEET_NVIDIA_SMI="$TMP/gpu/nvidia-smi" FLEET_DRM_PROC="$TMP/gpu/no-proc" FLEET_IOREG="$TMP/gpu/no-ioreg" "${FWS[@]}")
gpurec="$HOME/.local/state/fleet-execution-slots/testbox/measurement.gpu-measure.gpu.jsonl"
"${FWS[@]}" execution run "$(slotreq gpu-measure measurement)" >/dev/null || ko "could not reserve the GPU measurement (setup)"
sleep "${GM}20" &
planted=$!
printf '%s\n' "$planted" > "$TMP/gpu/apps"
expect "a measurement hold's record lists a planted GPU-using process" 0 "measurement gpu-measure: GPU co-tenants at open: 1 \[pid $planted [^ ]* sleep ${GM}20 (nvidia-smi, 640 MiB)\] (nvidia-smi ran)" -- \
  "${FWG[@]}" execution hold --request gpu-measure -- sh -c 'sleep "$1" & echo "$!" >> "$GPU_APPS"' _ "${GM}21"
grep -q "GPU co-tenants at close: 1 \[pid $planted " <<<"$out" && ok "...at its close too, leaving out the hold and its command's leftover" || ko "the closing snapshot: $out"
pkill -f "$(gmre 21)"
printf '%s\n' "$planted" > "$TMP/gpu/apps"  # the leftover is gone, as nvidia-smi would say
[ "$(jq -sc --argjson p "$planted" '[.[] | [.event, ([.gpu_processes[].pid] == [$p]), .own_tree_gpu_processes]]' "$gpurec" 2>&1)" = '[["opened",true,1],["closed",true,2]]' ] &&
  ok "...in the record on the box: one opened and one closed line, the hold's own tree counted, not listed" || ko "the co-tenant record: $(cat "$gpurec" 2>&1)"
"${FWG[@]}" execution hold --request gpu-measure -- "$FW" execution hold --request gpu-measure -- true >/dev/null 2>&1
[ "$(jq -sc --argjson p "$planted" '[.[2:][] | [.event, ([.gpu_processes[].pid] == [$p])]]' "$gpurec" 2>&1)" = '[["opened",true],["opened",true],["closed",true],["closed",true]]' ] &&
  ok "...and a hold nested in a hold of the same measurement records its own pair, leaving out the measurement" || ko "the nested hold's record: $(cat "$gpurec")"
printf '#!/nonexistent/interpreter\n' > "$TMP/gpu/no-interp.sh"; chmod +x "$TMP/gpu/no-interp.sh"
expect "a hold whose command cannot be started is refused" 127 "EXECUTION HOLD REFUSED testbox: cannot run" -- \
  "${FWG[@]}" execution hold --request gpu-measure -- "$TMP/gpu/no-interp.sh"
[ "$(grep -c '' "$gpurec")" -eq 6 ] && ok "...and records no snapshot, which would read as a hold that never closed" || ko "the unstarted hold's record: $(cat "$gpurec")"
# A 4 s command under a 2 s deadline, beside a 3 s opening probe: a deadline counted from the end of
# the probe (as when the snapshot ran with the command already started) would let it finish, exit 0.
expect "a slow opening probe does not eat into --deadline, which counts from the command's start" 124 "EXECUTION HOLD testbox: --deadline 2s reached" -- \
  env GPU_SLOW=3 "${FWG[@]}" execution hold --request gpu-measure --deadline 2 -- sleep 4
kill "$planted" 2>/dev/null; wait "$planted" 2>/dev/null
jq -n '{request_id:"gpu-measure", verdict:"pass", log:"/dev/null", evidence:"fixture: measured",
  observed_sha:"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", remote_checkout:"/tmp/x", handle:"fixture"}' > "$TMP/gpu-done.json"
expect "the measurement's conclusion carries the co-tenant record in its evidence" 0 "fixture: measured; GPU co-tenants on testbox (testbox:$gpurec): hold [0-9]* opened [^ ]*: 1 \[pid $planted " -- \
  "${FWS[@]}" execution conclude "$TMP/gpu-done.json"
rm -f "$gpurec"
expect "...and a retry of that conclusion, its answer lost, is the registry's identical retry though the record is gone" 0 "GPU co-tenants on testbox (testbox:$gpurec): hold " -- \
  "${FWS[@]}" execution conclude "$TMP/gpu-done.json"
# A record past the MiB a conclusion reads is read from its end, and the conclusion says so.
"${FWS[@]}" execution run "$(slotreq gpu-big measurement)" >/dev/null || ko "could not reserve the long-record measurement (setup)"
bigrec="$HOME/.local/state/fleet-execution-slots/testbox/measurement.gpu-big.gpu.jsonl"
awk 'BEGIN { for (i = 0; i < 20000; i++) printf "{\"pad\":\"%080d\"}\n", i }' > "$bigrec"
jq -cn '{hold_pid: 9, event: "opened", at: "T1", probes: [], gpu_processes: []}, {hold_pid: 9, event: "closed", at: "T2", probes: [], gpu_processes: []}' >> "$bigrec"
jq -n '{request_id:"gpu-big", verdict:"pass", log:"/dev/null", evidence:"fixture: measured",
  observed_sha:"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", remote_checkout:"/tmp/x", handle:"fixture"}' > "$TMP/gpu-big.json"
expect "a record longer than the MiB a conclusion reads is read from its end, saying what it left out" 0 "only the record's last 1048576 bytes were read, so the earliest snapshots are left out; .*hold 9 opened T1: none" -- \
  "${FWS[@]}" execution conclude "$TMP/gpu-big.json"
"${FWS[@]}" execution run "$(slotreq gpu-none measurement)" >/dev/null || ko "could not reserve the second GPU measurement (setup)"
jq -n '{request_id:"gpu-none", verdict:"pass", log:"/dev/null", evidence:"fixture: measured",
  observed_sha:"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", remote_checkout:"/tmp/x", handle:"fixture"}' > "$TMP/gpu-none.json"
expect "...and one whose box holds no record says so" 0 "no GPU co-tenant record on testbox (.*): the measurement ran under no .execution hold --request gpu-none. there" -- \
  "${FWS[@]}" execution conclude "$TMP/gpu-none.json"
# THE MEASUREMENT WINDOW (ludics-lite#481): a measurement on a box whose workers hold standing
# reservations suspends them; a batch there is refused naming the window, the measurement's own
# run is still admitted inside its hold (#480), and the conclusion restores the standing ones.
"${FWS[@]}" execution run "$(slotreq win-iterate correctness true)" >/dev/null || ko "could not take the standing reservation (setup)"
expect "a plain measurement is refused beside a standing reservation, pointing at the window" 1 "every one is standing, which .fleet-worker.sh execution window. suspends" -- \
  "${FWS[@]}" execution run "$(slotreq win-plain measurement)"
"${FWS[@]}" execution slot -- sleep 30 > "$TMP/win-b0.log" 2>&1 &
b0=$!
held "$TMP/win-b0.log" "slot 1 of 1 held"
# --no-gap: the GPU measurements above concluded a moment ago, and the batch in slot 1 is the
# drain's to wait for, not the gap's (THE GAP, below).
expect "execution window opens a measurement over the box's standing reservations" 0 "EXECUTION WINDOW testbox: win-measure open; suspended win-iterate" -- \
  "${FWS[@]}" execution window --no-gap testbox "$(slotreq win-measure measurement)"
grep -q '"window": true' <<<"$out" && grep -q '"state": "launching"' <<<"$out" && ok "...dispatched, and marked a window" || ko "the window's record: $out"
listing=$("${FWS[@]}" execution list --active --compact 2>&1)
[ "$(jq -r '.[] | select(.request_id == "win-iterate") | "\(.state) \(.suspended_by)"' <<<"$listing")" = "suspended win-measure" ] &&
  ok "...and execution list --active --compact shows the standing reservation suspended by it" || ko "the suspended reservation is not shown as such: $listing"
# THE DRAIN: a batch already running when the window opened ends before the measurement starts,
# and while the measurement's hold holds the box's slots no batch starts beside it, a stale slot
# marker included.
"${FWS[@]}" execution hold --request win-measure -- sh -c 'echo measuring; sleep 30' > "$TMP/win-m.log" 2>&1 &
m0=$!
if held "$TMP/win-m.log" "measurement win-measure waits for the batch in slot 1 to end"; then
  grep -q "^measuring$" "$TMP/win-m.log" && ko "the measurement started beside a running batch: $(cat "$TMP/win-m.log")" ||
    ok "the measurement's hold waits for a batch running when the window opened"
  # THE HOLDER RECORD (ludics-lite#668): a batch with no --deadline may hold the slot long, so the
  # drain names it after the line above, as its slot record says: its pid, its cap and its command.
  held "$TMP/win-m.log" "measurement win-measure waits on slot 1: recorded holder pid [0-9]*, slot taken [0-9]*s ago, no --deadline recorded; for: sleep 30$" &&
    ok "...naming the batch it waits for, which no --deadline bounds"
  # THE CONFIRMATION (ludics-lite#712): the next line says the box confirms that record, the
  # drain's own open descriptor on the slot file excluded.
  held "$TMP/win-m.log" "measurement win-measure slot 1: recorded holder, confirmed (.*pid $b0 " &&
    ok "...and that the box confirms the record is its holder's"
  kill -9 "$b0" 2>/dev/null; wait "$b0" 2>/dev/null
  held "$TMP/win-m.log" "^measuring$" && ok "...and starts once it ends"
  expect "...after which a slot marker is not trusted, since the hold is what holds that slot" 1 "does not cover this batch (a measurement's .execution hold --request. holds this box's slots)" -- \
    env FLEET_SLOT_HELD="testbox 1 1 gpu" "${FWS[@]}" execution slot -- echo stale-marker
  grep -q "^stale-marker$" <<<"$out" && ko "a stale slot marker ran beside the measurement: $out" || ok "...and the batch is refused"
fi
kill -9 "$b0" "$m0" 2>/dev/null; wait "$b0" 2>/dev/null; wait "$m0" 2>/dev/null
expect "a hold nested in a hold of the same measurement does not wait for its own slots" 0 "^nested-hold$" -- \
  "${FWS[@]}" execution hold --request win-measure -- "$FW" execution hold --request win-measure -- echo nested-hold
expect "a batch during the window is refused, naming it" 1 "measurement window win-measure is open on testbox, and holds the box exclusively; standing reservations here are suspended until it concludes, so retry this batch then (no request needed)" -- \
  "${FWS[@]}" execution slot -- echo during-window
expect "...while the measurement's own run is admitted inside its hold" 0 "inside measurement win-measure, held by an enclosing .execution hold.; no slot taken, for: echo window-own-run" -- \
  "${FWS[@]}" execution hold --request win-measure -- "$FW" execution slot -- echo window-own-run
grep -q "^window-own-run$" <<<"$out" && ok "...and runs" || ko "the window's own run did not run: $out"
expect "a second window on the box is refused while one is open" 1 "measurement window win-measure is already open on testbox" -- \
  "${FWS[@]}" execution window testbox "$(slotreq win-second measurement)"
expect "execution window takes a box and a reservation" 2 "execution window \[--no-gap\] .* <box> <measurement reserve.json>" -- "${FWS[@]}" execution window testbox
expect "...and --no-gap only right after window" 2 "execution window \[--no-gap\] .* <box> <measurement reserve.json>" -- \
  "${FWS[@]}" execution window testbox --no-gap "$(slotreq win-second measurement)"
expect "...and a gap of whole seconds" 2 "FLEET_WINDOW_GAP must be a whole number of seconds" -- \
  env FLEET_WINDOW_GAP=soon "${FWS[@]}" execution window testbox "$(slotreq win-second measurement)"
expect "concluding the measurement restores the standing reservation" 0 "EXECUTION WINDOW testbox: win-measure concluded; restored win-iterate (launching)" -- \
  "${FWS[@]}" execution conclude "$(jq -n '{request_id:"win-measure", verdict:"not-launched", log:"/dev/null", evidence:"fixture: nothing ran"}' > "$TMP/win-done.json"; printf '%s' "$TMP/win-done.json")"
expect "...and a batch is admitted again" 0 "slot 1 of 1 held for: echo after-window" -- "${FWS[@]}" execution slot --wait 0 -- echo after-window
fixture_done win-iterate
# THE HOLD'S DEADLINE (#1755): a hold on a box that is not the anchor moves its window's record past
# `launching` there, and raises its deadline.
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap --deadline 60 other "$(slotreq xb-measure measurement false other)"
expect "a hold on another box reaches the anchor over ssh and runs" 0 "^xb-ran$" -- \
  env SHIM_SSH_LOCAL=testbox FLEET_LOCAL_BOX=other "${FWS[@]}" execution hold --request xb-measure --deadline 900 -- echo xb-ran
got=$("${FWS[@]}" execution list 2>/dev/null | jq -r '.[] | select(.request_id == "xb-measure") | "\(.state) \(.deadline) \(.hold_opened_at != null)"')
[ "$got" = "running 900 true" ] && ok "...having published its opening and its --deadline there" || ko "xb-measure's record: $got"
fixture_done xb-measure
# THE OWN MEASUREMENT (#875): a window owed by the worker whose standing reservation is the batch's
# --own-checkout refuses it at once (exit 5), never waited for; one from another checkout waits as before.
setup_step "could not take the standing reservation (setup)" "${FWS[@]}" execution run "$(slotreq own-iterate correctness true)"
jq '.worker = "own-iterate"' "$(slotreq own-measure measurement)" > "$TMP/own-measure.json"
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap testbox "$TMP/own-measure.json"
expect "a batch whose worker owes the window is refused at once, saying to conclude it first" 5 "OWN MEASUREMENT own-measure is owed by own-iterate of w, .*conclude your EXECUTION_RESULT first" -- \
  "${FWS[@]}" execution slot --wait-window=60 --own-checkout /wt/fixture -- echo own-ran
grep -q "^own-ran$" <<<"$out" && ko "the owed batch ran: $out" || ok "...running nothing"
expect "...while one from another checkout waits for it as before" 1 "measurement own-measure still holds testbox after 1s (--wait-window)" -- \
  env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --wait-window=1 --own-checkout /wt/other -- echo other-ran
fixture_done own-measure
fixture_done own-iterate
# THE WINDOW WAIT (ludics-lite#557): `slot --wait-window` waits out a measurement on this box rather
# than refusing, then queues for a slot as --wait says; a measurement on another box never blocks
# it. `execution list --host` selects one box's records, an alias selecting its roster entry's.
"${FWS[@]}" execution run "$(slotreq ww-iterate correctness true)" >/dev/null || ko "could not take the standing reservation (setup)"
# --no-gap: win-measure concluded a moment ago, and the gap after it is THE GAP's case, below.
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap testbox "$(slotreq ww-measure measurement)"
expect "a --bg batch with --wait-window returns its run directory at once during a window" 0 "^$TMP/slot-ww/run-1$" -- \
  env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --bg "$TMP/slot-ww" --wait-window=60 --wait 0 -- echo after-window-wait
bgd="$TMP/slot-ww/run-1"
if held "$bgd/log" "waiting up to 60s (--wait-window) for it to conclude, then for a slot, for: echo after-window-wait"; then
  grep -q "measurement window ww-measure holds testbox (coordinator test-coordinator; ww-measure for o/r#1; reserved " "$bgd/log" &&
    ok "...which names the window, its box and its owner once" || ko "the waiting batch did not name the window: $(cat "$bgd/log")"
  grep -q "^after-window-wait$" "$bgd/log" && ko "the batch ran during the window: $(cat "$bgd/log")" || ok "...and runs nothing while it is open"
  expect "a foreground --wait-window batch is refused at its bound, naming the window" 1 "EXECUTION SLOT REFUSED testbox: measurement ww-measure still holds testbox after 1s (--wait-window); no slot taken" -- \
    env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --wait-window=1 -- echo bounded
  grep -q "^bounded$" <<<"$out" && ko "the bounded batch ran: $out" || ok "...running nothing"
  expect "--wait-window does not wait inside a measurement's hold, where it would wait for its own measurement" 1 "does not wait inside a measurement's hold" -- \
    "${FWS[@]}" execution hold --request no-such-request -- "$FW" execution slot --wait-window=60 -- echo in-hold
  fixture_done ww-measure
  expect "...and once the window concludes the waiting batch takes a slot and runs (rc=0)" 0 "rc=0" -- "$BGR" wait "$bgd" --within 30
  grep -q "slot 1 of 1 held for: echo after-window-wait" "$bgd/log" && grep -q "^after-window-wait$" "$bgd/log" &&
    ok "...in its slot, with its output in the run's log" || ko "the waited batch's log: $(cat "$bgd/log")"
else ko "the --wait-window batch never said it waits: $(cat "$bgd/log" 2>/dev/null)"; fixture_done ww-measure; fi
bgkill "$bgd"
# THE WINDOW'S DEADLINE (ludics-lite#737): a bare --wait-window gave up after a fixed 3600 s, and a
# CUDA leg was refused an hour into a longer window. Now a window may record when it will have been
# concluded (`execution window --deadline <seconds>`), and a bare --wait-window waits to that, past
# the hour or short of it; 3600 s is only the bound behind a measurement that records none. One that
# needs longer than the batch's --wait is not waited for at all (THE LONG WAIT, ludics#1715).
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap --deadline 7200 testbox "$(slotreq dl-long measurement)"
setup_step "could not publish the drained hold opening (setup)" "${FWS[@]}" execution hold --request dl-long -- true
expect "a bare --wait-window batch is refused at once behind a window that needs longer than its --wait (#1715)" 1 \
  "^EXECUTION SLOT REFUSED testbox: LONG WINDOW: measurement dl-long needs longer than this batch's --wait 1800, so it is not waited for; no slot taken: .* --wait-window=7[12][0-9][0-9]; measurement window dl-long of wave w, task dl-long, due by [^ ]* (in 1[12][0-9] min)$" -- \
  "${FWS[@]}" execution slot --cpu --short --wait 1800 --wait-window -- echo past-the-long-window
grep -q "^past-the-long-window$\|waiting up to" <<<"$out" && ko "the refused batch ran, or said it waits: $out" || ok "...running nothing, with no wait announced"
[ -z "$(find "$HOME/.local/state/fleet-execution-slots/testbox" -name 'waiting.*' 2>/dev/null)" ] && ok "...and leaving no waiting record" || ko "a waiting record stayed"
# Its heartbeat on the anchor is released asynchronously, so its removal is polled for.
for wi in $(seq 40); do grep -l '"command": *"echo past-the-long-window"' "$ISSUE_WAVE_STATE"/waiters/*.json >/dev/null 2>&1 || break; sleep 0.25; done
grep -l '"command": *"echo past-the-long-window"' "$ISSUE_WAVE_STATE"/waiters/*.json >/dev/null 2>&1 &&
  ko "the refused batch's heartbeat is still on the anchor: $(cat "$ISSUE_WAVE_STATE"/waiters/*.json)" ||
  ok "...and its heartbeat leaves the anchor well before it would expire"
expect "a bare --wait-window batch whose --wait covers it returns its run directory at once behind a window due in two hours" 0 "^$TMP/slot-dl/run-1$" -- \
  env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --bg "$TMP/slot-dl" --wait-window --wait 7200 -- echo after-the-long-window
dbd="$TMP/slot-dl/run-1"
if held "$dbd/log" "waiting up to 7[12][0-9][0-9]s (--wait-window, to measurement dl-long's deadline [^ ]*) for it to conclude, then for a slot, for: echo after-the-long-window$"; then
  ok "...which waits to the window's own deadline, past the hour (#737)"
  grep -q "measurement window dl-long holds testbox (.*; due to conclude by [^ ]*)$" "$dbd/log" &&
    grep -q "^EXECUTION SLOT testbox: window facts: measurement window dl-long of wave w, task dl-long, due by [^ ]* (in 1[12][0-9] min)$" "$dbd/log" &&
    ok "...naming when the window is due, and its wave, task and deadline on a line of their own (THE HOLDER'S FACTS, #1698)" || ko "the waiting batch did not name the window's deadline: $(cat "$dbd/log")"
  expect "status <box> names the window holding the box, with its wave, task and deadline (#1698)" 0 \
    "^STATUS testbox: held by measurement window dl-long of wave [^ ]*, task dl-long, due by [^ ]* (in 1[12][0-9] min)$" -- "${FWS[@]}" status testbox
  fixture_done dl-long
  expect "...and once the window concludes the waiting batch takes a slot and runs (rc=0)" 0 "rc=0" -- "$BGR" wait "$dbd" --within 30
  grep -q "^after-the-long-window$" "$dbd/log" && ok "...with its output in the run's log" || ko "the waited batch's log: $(cat "$dbd/log")"
else ko "the bare --wait-window batch never said it waits to the deadline: $(cat "$dbd/log" 2>/dev/null)"; fixture_done dl-long; fi
bgkill "$dbd"
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap --deadline 2 testbox "$(slotreq dl-short measurement)"
setup_step "could not publish the drained hold opening (setup)" "${FWS[@]}" execution hold --request dl-short -- true
expect "a bare --wait-window batch behind a window still open at its deadline is refused at it, naming it" 1 \
  "^EXECUTION SLOT REFUSED testbox: measurement dl-short still holds testbox after [0-2]s (--wait-window, to measurement dl-short's deadline [^ ]*); no slot taken; measurement window dl-short of wave w, task dl-short, due by [^ ]* ([^)]*)$" -- \
  env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --wait-window -- echo past-the-deadline
grep -q "^past-the-deadline$" <<<"$out" && ko "the batch ran beside the window: $out" || ok "...running nothing"
expect "...while an explicit --wait-window=<seconds> keeps its own bound" 1 \
  "^EXECUTION SLOT REFUSED testbox: measurement dl-short still holds testbox after 1s (--wait-window); no slot taken; measurement window dl-short of wave w, task dl-short, due by [^ ]* ([^)]*)$" -- \
  env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --wait-window=1 -- echo explicit
fixture_done dl-short
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap testbox "$(slotreq dl-none measurement)"
env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --bg "$TMP/slot-dn" --wait-window --wait 0 -- echo after-no-deadline >/dev/null
dnd="$TMP/slot-dn/run-1"
held "$dnd/log" "waiting up to 3600s (--wait-window) for it to conclude, then for a slot, for: echo after-no-deadline$" &&
  ok "a bare --wait-window behind a window that records no deadline waits the hour, as before"
fixture_done dl-none
expect "...and runs once it concludes (rc=0)" 0 "rc=0" -- "$BGR" wait "$dnd" --within 30
bgkill "$dnd"
expect "execution window --deadline takes a positive whole number of seconds" 2 "--deadline takes a positive whole number of seconds" -- \
  "${FWS[@]}" execution window --deadline 0 testbox "$(slotreq dl-bad measurement)"
expect "...only right after window (and its --no-gap)" 2 "execution window \[--no-gap\] .* <box> <measurement reserve.json>" -- \
  "${FWS[@]}" execution window testbox --deadline 60 "$(slotreq dl-bad measurement)"
expect "execution window --wait-pending takes a positive whole number of seconds" 2 "--wait-pending takes a positive whole number of seconds" -- \
  "${FWS[@]}" execution window --deadline 60 --wait-pending 0 testbox "$(slotreq dl-bad measurement)"
# THE GAP (ludics-lite#667): a coordinator's back-to-back windows are two registry calls, and a
# batch waiting out the first re-reads the registry every FLEET_SLOT_WINDOW_POLL seconds, so it
# read the second window and never the moment between them. Now the second window, on a box a
# batch is waiting for (THE WAITERS, #719: each of its reads leaves a heartbeat on the anchor),
# waits out FLEET_WINDOW_GAP after the last measurement there concluded, and says so; the waiting
# batch takes its slot and runs in that gap. With nobody waiting, a window opens at once.
# The window waits above released their heartbeats once they held their slots or were refused.
setup_step "could not open the window (setup)" "${FWS[@]}" execution window --no-gap testbox "$(slotreq gap-0 measurement)"
fixture_done gap-0
expect "a window right after a measurement, with standing reservations but nobody waiting, opens at once (#719)" 0 \
  "EXECUTION WINDOW testbox: gap-a open; suspended ww-iterate" -- env FLEET_WINDOW_GAP=5 "${FWS[@]}" execution window testbox "$(slotreq gap-a measurement)"
grep -q "waiting [0-9]*s, then opening" <<<"$out" && ko "...but it waited out a gap: $out" || ok "...waiting out no gap"
env FLEET_SLOT_WINDOW_POLL=1 "${FWS[@]}" execution slot --bg "$TMP/slot-gap" --wait-window=60 --wait 0 -- echo ran-in-the-gap >/dev/null
gbd="$TMP/slot-gap/run-1"
if held "$gbd/log" "waiting up to 60s (--wait-window) for it to conclude, then for a slot, for: echo ran-in-the-gap"; then
  expect "--holders lists the batch waiting out the window, from its waiting record (#719)" 0 '"event":"waiting"' -- \
    "${FWS[@]}" execution slot --holders
  grep -q '"phase":"window".*"command":"echo ran-in-the-gap"' <<<"$out" && ok "...in its window phase, naming its command" ||
    ko "--holders' waiting line: $out"
  wpid=$(sed -n 's/.*"event":"waiting","phase":"window","kind":"gpu","pid":\([0-9]*\).*/\1/p' <<<"$out")
  # The heartbeat rides the registry read that found the window, so it precedes the line `held` waited for.
  [ -f "$ISSUE_WAVE_STATE/waiters/testbox-$wpid.json" ] && ok "...and the anchor holds its heartbeat" ||
    ko "no heartbeat for testbox-$wpid: $(ls "$ISSUE_WAVE_STATE/waiters" 2>&1)"
  # The batch is stopped from before gap-a concludes until gap-b has said it waits (#1730): left
  # running, it could read the box free, take its slot and release its heartbeat before gap-b's
  # read, which then finds nobody waiting and opens at once. Its last heartbeat stays fresh for 30 s
  # and the gap is 20 s, so a slow runner neither outruns them nor keeps the batch out of the gap.
  echo "$wpid" > "$TMP/stopped.pid"
  kill -STOP "$wpid"
  fixture_done gap-a
  env FLEET_WINDOW_GAP=20 "${FWS[@]}" execution window testbox "$(slotreq gap-b measurement)" > "$TMP/gap-b.log" 2>&1 &
  gbp=$!
  held "$TMP/gap-b.log" "^EXECUTION WINDOW testbox: "
  kill -CONT "$wpid"
  rm -f "$TMP/stopped.pid"
  wait "$gbp"; gbrc=$?
  # shellcheck disable=SC2016 # the inner sh expands these
  expect "the next window on a box a batch waits for waits out the gap after the last measurement there" 0 \
    "EXECUTION WINDOW testbox: gap-b open; suspended ww-iterate" -- sh -c 'cat "$1"; exit "$2"' _ "$TMP/gap-b.log" "$gbrc"
  gbw=$(sed -n 's/^EXECUTION WINDOW testbox: waiting \([0-9][0-9]*\)s, then opening the window (FLEET_WINDOW_GAP=20; --no-gap opens it at once)$/\1/p' <<<"$out")
  grep -q "^EXECUTION WINDOW testbox: measurement gap-a concluded on testbox [0-9]*s ago, and batches are waiting for testbox (testbox-$wpid): they get 20s to take its slots before the next window (ludics-lite#667, #719); ${gbw}s to go$" <<<"$out" &&
    [ "$gbw" -ge 1 ] && [ "$gbw" -le 20 ] &&
    ok "...saying what it waits for, and for how long" || ko "the gap's lines: $out"
  expect "...in which the batch that waited out the first window ran (rc=0), the second still open" 0 "rc=0" -- "$BGR" wait "$gbd" --within 30
  grep -q "^ran-in-the-gap$" "$gbd/log" && ok "...its output in the run's log" || ko "the batch in the gap: $(cat "$gbd/log")"
  fixture_done gap-b
else ko "the --wait-window batch never said it waits: $(cat "$gbd/log" 2>/dev/null)"; fixture_done gap-a; fi
bgkill "$gbd"
setup_step "could not open the other box's window (setup)" "${FWS[@]}" execution window other "$(slotreq ww-other measurement false other)"
expect "a window on another box does not block a --wait-window batch" 0 "slot 1 of 1 held for: echo not-blocked" -- \
  "${FWS[@]}" execution slot --wait-window=60 --wait 0 -- echo not-blocked
grep -q "waiting up to" <<<"$out" && ko "the batch waited for another box's window: $out" || ok "...nor make it wait"
expect "execution list --host selects one box's records" 0 '"ww-other"' -- "${FWS[@]}" execution list --active --compact --host other
grep -q '"ww-iterate"' <<<"$out" && ko "--host other listed testbox's record: $out" || ok "...and none of another box's"
expect "...by case, as ssh reads a host name" 0 '"ww-iterate"' -- "${FWS[@]}" execution list --active --compact --host TESTBOX
# An alias is read off the endpoint map, which the dispatcher copy has none of: a copy beside a
# one-row wake-lab.sh stand-in gives it one.
cp -R "$TMP/dispatcher" "$TMP/dispatcher-map"
printf '%s\n' '#!/usr/bin/env bash' '[ "$1" = endpoint-map ] && printf "%s\n" "rog rog-nv-linux rog-nv-wsl"' > "$TMP/dispatcher-map/scripts/wake-lab.sh"
FWM=(env FLEET_BOXES="testbox other rog-nv-linux" "$TMP/dispatcher-map/issue-wave/scripts/fleet-worker.sh")
"${FWM[@]}" execution reserve "$(slotreq ww-rog correctness true rog-nv-linux)" >/dev/null || ko "could not reserve on rog-nv-linux (setup)"
expect "...and an alias (rog) selects its roster entry's (rog-nv-linux) records" 0 '"ww-rog"' -- \
  "${FWM[@]}" execution list --active --compact --host rog
grep -q '"ww-iterate"\|"ww-other"' <<<"$out" && ko "--host rog listed another box's records: $out" || ok "...and only those"
expect "a --host that is no roster entry's box is refused, not answered with an empty list" 1 "list --host rgo: no FLEET_BOXES entry" -- \
  "${FWS[@]}" execution list --host rgo
expect "--host needs a box" 2 "expected a box for --host" -- "${FWS[@]}" execution list --host
fixture_done ww-rog; fixture_done ww-other; fixture_done ww-iterate
expect "execution slot refuses a non-numeric --wait-window" 2 "--wait-window takes a whole number of seconds" -- "${FWS[@]}" execution slot --wait-window=soon -- echo x
expect "execution hold --request needs a request id" 2 "--request takes the measurement's request id" -- "${FWS[@]}" execution hold --request "../x" -- true
expect "...and this host's fleet name, which the marker names" 2 "--request needs this host's fleet name" -- \
  env -u FLEET_LOCAL_BOX FLEET_HOSTNAME_MAP="nomatch*=testbox" "$FW" execution hold --request hold-measure -- true
expect "execution hold --why names the holder in the inhibitor" 0 "held for: rog run 7" -- "${FWI[@]}" execution hold --why "rog run 7" -- true
expect "execution hold passes the command's own status through" 5 "held for" -- "${FWI[@]}" execution hold -- sh -c 'exit 5'
expect "...a signal death's too, which a systemd-inhibit wrapper would have turned into 1" 143 "held for" -- "${FWI[@]}" execution hold -- sh -c 'kill -TERM $$'
printf '#!/nonexistent/interpreter\n' > "$TMP/no-interp.sh"; chmod +x "$TMP/no-interp.sh"
expect "execution hold refuses a script whose interpreter is missing with 127, not the run's 1" 127 "EXECUTION HOLD REFUSED testbox: cannot run $TMP/no-interp.sh" -- "${FWI[@]}" execution hold -- "$TMP/no-interp.sh"
expect "...and so does the slot" 127 "EXECUTION SLOT REFUSED testbox: cannot run $TMP/no-interp.sh" -- "${FWI[@]}" execution slot -- "$TMP/no-interp.sh"
expect "execution hold runs bare where there is no systemd-inhibit" 0 "^bare-hold$" -- "${FWS[@]}" execution hold -- echo bare-hold
expect "execution hold refuses a command that cannot be run" 127 "EXECUTION HOLD REFUSED testbox: cannot run /nonexistent/runner" -- "${FWS[@]}" execution hold -- /nonexistent/runner
expect "execution hold needs a command after --" 2 "a command to hold the box around is required" -- "${FWS[@]}" execution hold --
# The usage cases match the verb and the `-- <command>` tail, not the option list between them, so
# a PR that adds a flag does not edit them; each case's own claim is its negative check.
expect "execution hold takes no slot options" 2 "execution hold .--why <text>. .* -- <command>" -- "${FWS[@]}" execution hold --wait 5 -- true
grep -Eq -- "--(bg|wait|cpu|gpu|probe)" <<<"$out" && ko "...the hold's usage offers a slot option: $out" || ok "...and its usage offers none"
expect "execution slot needs a command after --" 2 "a command to hold the slot around is required" -- "${FWS[@]}" execution slot --
expect "execution slot refuses a non-numeric --wait" 2 "whole number of seconds" -- "${FWS[@]}" execution slot --wait soon -- echo x
expect "execution slot takes no --box: the slot is this box's own" 2 "execution slot .--bg <parent>. .* -- <command>" -- "${FWS[@]}" execution slot --box other -- echo x
grep -q -- "--box" <<<"$out" && ko "...the slot's usage offers --box: $out" || ok "...and its usage offers none"
expect "a malformed slots spec refuses before anything is locked" 1 "<box>=<positive n>" -- \
  env FLEET_BOXES="testbox other" FLEET_BOX_CORRECTNESS_SLOTS="testbox=x" "$FW" execution slot -- echo x
expect "a host with no fleet name has no slot to take" 2 "no fleet name" -- \
  env -u FLEET_LOCAL_BOX FLEET_HOSTNAME_MAP="nomatch*=testbox" "$FW" execution slot -- echo x
expect "a registry that does not answer takes no slot (exit 4)" 4 "^EXECUTION SLOT UNREACHABLE far-anchor: registry unread, no slot taken$" -- \
  env FLEET_ANCHOR=far-anchor "${FWS[@]}" execution slot --wait 0 -- echo x
grep -q "^x$" <<<"$out" && ko "the batch ran over an unread registry: $out" || ok "...and runs nothing"
# ludics-lite#617: still at once, and the refusal tells a caller whose box just woke that only its
# ssh to the anchor may be missing, so a retry may be all it needs.
grep -q "^EXECUTION SLOT UNREACHABLE far-anchor: a box woken in the last few minutes may only need its ssh to far-anchor to come up; retry.* wake-lab.sh --wait testbox waits" <<<"$out" \
  && ok "...and its refusal says a box woken minutes ago may only need its anchor leg, so retry, and names that box" \
  || ko "the unreachable refusal gives no retry hint for a freshly woken box: $out"
expect "execution hold --why needs its text" 2 "execution hold: expected text for --why" -- "${FWS[@]}" execution hold --why "" -- true
expect "execution slot --cpu and --gpu together are refused whatever their order" 2 "--cpu and --gpu are exclusive" -- "${FWS[@]}" execution slot --gpu --cpu -- true
expect "...while repeating one is not" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 --cpu --cpu -- true
# THE GROUP (ludics-lite#566): the batch leads a process group of its own and the wrapper stays its
# parent, so a --deadline, a signal to the wrapper, or a kill -9 of it ends the batch's whole tree.
# The #1192 benchmark ran on, orphaned on the GPU, for half an hour past an alarm that killed only
# the driver script that started it.
expect "hold --deadline ends the command's tree at the bound, exit 124, naming the bound" 124 "EXECUTION HOLD testbox: --deadline 5s reached" -- \
  "${FWS[@]}" execution hold --deadline 5 -- bash -c "sleep ${GM}1 & wait"
swept 1 && ok "...leaving no sleep behind" || ko "the deadline left the grandchild running: $(pgrep -fl "$(gmre 1)")"
expect "slot --deadline reaches a process orphaned inside the group, as the #1192 benchmark was" 124 "EXECUTION SLOT testbox: --deadline 2s reached" -- \
  "${FWS[@]}" execution slot --wait 0 --deadline 2 -- bash -c "sh -c 'sleep ${GM}2 >/dev/null 2>&1 &'; exec sleep ${GM}3"
swept 2 && swept 3 && ok "...and ends it with the batch" || ko "the deadline missed the orphan: $(pgrep -fl "sleep ${GM}")"
expect "a batch that ends before its deadline takes what it left running with it" 0 "still runs: ending it (--deadline)" -- \
  "${FWS[@]}" execution slot --wait 0 --deadline 60 -- sh -c "sleep ${GM}4 >/dev/null 2>&1 &"
swept 4 && ok "...so nothing of it outlives the slot" || ko "a leftover outlived its deadline-bound batch: $(pgrep -fl "$(gmre 4)")"
# The slot's flock and the sleep guard keep their lifetimes: both end with the group a deadline ends.
"${FWI[@]}" execution slot --wait 0 --deadline 2 -- bash -c "sleep ${GM}9 & wait" > "$TMP/group-guard.log" 2>&1; rc=$?
[ "$rc" -eq 124 ] && grep -q "sleep:idle block inhibitor held" "$TMP/group-guard.log" &&
  ok "a deadline ends a batch under the sleep guard (124)" || ko "the guarded deadline: rc=$rc $(cat "$TMP/group-guard.log")"
gone "$INHIBIT_PID" && ok "...releasing the inhibitor with the group" || ko "the inhibitor outlived the group its deadline ended"
expect "...and the slot" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 0 -- echo after-guarded-deadline
swept 9 || ko "the guarded deadline left its sleep running: $(pgrep -fl "$(gmre 9)")"
# THE NESTED SLOT runs in its enclosing slot's process group: a group of its own would leave its
# tree to the inner wrapper's own reaping, out of the outer group kill's reach.
expect "an outer slot's --deadline ends a grandchild started under a nested slot" 124 "EXECUTION SLOT testbox: --deadline 2s reached" -- \
  "${FWS[@]}" execution slot --wait 0 --deadline 2 -- "$FW" execution slot --wait 0 -- bash -c "sleep ${GM}5 & wait"
swept 5 && ok "...leaving no sleep behind" || ko "the outer deadline missed the nested slot's grandchild: $(pgrep -fl "$(gmre 5)")"
expect "...and one started under a nested slot with a later deadline of its own" 124 "EXECUTION SLOT testbox: --deadline 2s reached" -- \
  "${FWS[@]}" execution slot --wait 0 --deadline 2 -- "$FW" execution slot --wait 0 --deadline 600 -- bash -c "sleep ${GM}6 & wait"
swept 6 && ok "...which the inner wrapper ends when the outer group kill reaches it" || ko "the nested deadline's group outlived the outer deadline: $(pgrep -fl "$(gmre 6)")"
# A signalled wrapper (a harness stopping the task, a Ctrl-C) ends its group, then dies of the
# signal, so its caller reads the status it read when the batch was the pid it signalled.
"${FWS[@]}" execution hold -- bash -c "echo started; sleep ${GM}7 & wait" > "$TMP/group-term.log" 2>&1 &
gt=$!
if held "$TMP/group-term.log" "^started$"; then
  kill -TERM "$gt"; wait "$gt"; rc=$?
  [ "$rc" -eq 143 ] && grep -q "EXECUTION HOLD testbox: SIGTERM received: ending the command's process group" "$TMP/group-term.log" &&
    ok "a hold signalled TERM ends its command's group, then dies of TERM (143)" || ko "the signalled hold: rc=$rc $(cat "$TMP/group-term.log")"
  swept 7 && ok "...leaving no sleep behind" || ko "the signalled hold left its group running: $(pgrep -fl "$(gmre 7)")"
fi
kill -9 "$gt" 2>/dev/null; wait "$gt" 2>/dev/null
# A wrapper killed outright can end nothing: its guardian, in a session of its own, kills the group.
"${FWS[@]}" execution slot --wait 0 -- bash -c "echo started; sleep ${GM}8 & wait" > "$TMP/group-kill.log" 2>&1 &
gk=$!
if held "$TMP/group-kill.log" "^started$"; then
  kill -KILL "$gk"; wait "$gk" 2>/dev/null
  swept 8 && ok "a slot killed outright (SIGKILL) still ends its batch's group, through its guardian" || ko "the killed slot's group ran on: $(pgrep -fl "$(gmre 8)")"
  grep -q "its guardian killed process group" "$TMP/group-kill.log" && ok "...which says so" || ko "the guardian said nothing: $(cat "$TMP/group-kill.log")"
  expect "...and the slot is free" 0 "slot 1 of 1" -- "${FWS[@]}" execution slot --wait 5 -- echo after-guardian
fi
kill -9 "$gk" 2>/dev/null; wait "$gk" 2>/dev/null
expect "--deadline takes a positive whole number of seconds" 2 "--deadline takes a positive whole number of seconds" -- "${FWS[@]}" execution hold --deadline 0 -- true
expect "...in the slot too" 2 "--deadline takes a positive whole number of seconds" -- "${FWS[@]}" execution slot --deadline 5s -- true
expect "--probe takes no --deadline" 2 "--probe takes no --deadline" -- "${FWS[@]}" execution slot --probe --deadline 5
}

section "fixture copy" && {
# ludics#1731: a section's inputs are the files its run reads, so what the setup copies decides
# which edits void every section's green. "prs (" and "wave kit" remove at their end what they
# install. Boundary: the dispatcher copy's package (hidden files and bytecode aside) and its
# templates; the single scripts beside them are named one by one in the setup.
fc="$TMP/fixture copy"; mkdir -p "$fc/bin"
# package_inventory <package> <out> [<find primaries> -prune -o]: its files, one shell-quoted path a
# line, sorted into <out>. Fails when a step of it does.
package_inventory() {
  local dir=$1 out=$2 path; shift 2
  (cd "$dir" && find . "$@" -type f ! -path '*/.*' ! -path '*/__pycache__/*' -print0) > "$out.raw" || return 1
  while IFS= read -r -d '' path; do printf '%q\n' "$path"; done < "$out.raw" > "$out.quoted" || return 1
  LC_ALL=C sort "$out.quoted" > "$out"
}
# same_package <checkout's> <copy>: exit 0 only when both listings and the comparison ran, and agree.
same_package() {
  package_inventory "$1" "$fc/want" '(' -path ./tests -o -path ./README.md -o -path ./prreview/mergebuild.py ')' -prune -o &&
    package_inventory "$2" "$fc/got" && [ -s "$fc/want" ] && diff "$fc/want" "$fc/got"
}
if drift=$(same_package "$HERE/../../lib/ludics" "$TMP/dispatcher/lib/ludics" 2>&1); then
  ok "the fixture's package is the checkout's, less its unit tests, README and mergebuild.py"
else ko "the fixture's package differs, or could not be compared: $drift"; fi
if [ ! -e "$TMP/dispatcher/issue-wave/templates" ]; then ok "...and the setup copies no shipped template part"
else ko "the setup copied $(printf '%q' "$TMP/dispatcher/issue-wave/templates")"; fi
# Left out means never read: with a cp that refuses it, and any directory holding it, the copy is whole.
cat > "$fc/bin/cp" <<EOF
#!/bin/sh
for arg; do
  if [ -n "\$(find "\$arg" -path '*prreview/mergebuild.py' 2>/dev/null)" ]; then echo "cp was given \$arg" >&2; exit 2; fi
done
exec '$(command -v cp)' "\$@"
EOF
chmod +x "$fc/bin/cp"
if said=$(PATH="$fc/bin:$PATH"; copy_package "$fc/lib" 2>&1) && same_package "$HERE/../../lib/ludics" "$fc/lib/ludics" >/dev/null 2>&1; then
  ok "...nor reads prreview/mergebuild.py, which it leaves out"
else ko "the setup's copy reads prreview/mergebuild.py: $said"; fi
rm "$fc/bin/cp"
# The comparison itself: a tool that fails without a word is no match, nor are names that only a
# newline tells apart.
for tool in find sort diff; do
  printf '#!/bin/sh\nexit 2\n' > "$fc/bin/$tool"; chmod +x "$fc/bin/$tool"
  if (PATH="$fc/bin:$PATH"; same_package "$HERE/../../lib/ludics" "$TMP/dispatcher/lib/ludics") >/dev/null 2>&1; then
    ko "a $tool that exits 2 in silence reads as a match"
  else ok "...a $tool that exits 2 in silence is no match"; fi
  rm "$fc/bin/$tool"
done
mkdir "$fc/one" "$fc/two"
: > "$fc/one/a"$'\n'"b"; : > "$fc/one/c"$'\n'"d"; : > "$fc/two/a"$'\n'"d"; : > "$fc/two/c"$'\n'"b"
if same_package "$fc/one" "$fc/two" >/dev/null 2>&1; then ko "two packages whose names differ only around a newline read as a match"
else ok "...nor are names that differ only around a newline"; fi
}

# The two `wave kit` sections' fixtures (any section runs on its own, so each calls this; the second
# call in one run finds them made).
kit_fixtures() {
[ ! -d "$TMP/wave kit" ] || return 0
FWK=(env FLEET_BOXES="testbox other" "$FW")
K="$TMP/wave kit"; mkdir -p "$K/tasks"
printf 'Worker @@WORKER@@: @@WT@@ on @@BR@@ at @@BASE@@ (`$(touch "$TMP/pwned")` | & \\1)\n' > "$K/common.md"
jq -n --arg co "$proj" '{wave:"wkv", repository:"example/project", checkout:$co, worker_prefix:"wk", agent_host:"testbox",
  transport:"subagent", kind:"claude", standing_purpose:"standing iteration for @@T@@",
  loops:{cc:{box:"testbox", purpose:"cc integration loop", checkout:"/nowhere", tip:"master", command:["true"], cpu:true, poll:1}}}' > "$K/wave.json"
pbase=$(git -C "$proj" rev-parse HEAD)
# The shared project path contains a space; the case uses a clone alias without one, so the launched
# worktree's path is the alias's (a placement keeps any path whole: ludics#1558, its unit cases).
cli_proj="$TMP/cli-project"; ln -s "$proj" "$cli_proj"
FWD=(env PATH="$K/bin:$PATH" REVIEW_STDIN="$K/review-stdin" SHIM_GH_PR_VIEW="$K/pr-view.json" FLEET_BOXES="testbox other"
     REVIEW_SAYS=$'### Review checkpoint (at-open): head x\n\nLooks right.\n\nVERDICT: clean' "$FW")
}
# kit_templates <part>...: install the shipped parts a section's cases look up, and no other: each
# verb refuses a part that is missing, by its path, so a case that comes to read another one fails
# until the section names it. An edit to a part not named leaves the section's green standing.
# Removed again at the section's end.
kit_templates() {
  local part
  for part; do
    setup_step "could not install the shipped part $part (setup)" mkdir -p "$TMP/dispatcher/issue-wave/templates/${part%/*}"
    setup_step "could not install the shipped part $part (setup)" cp "$HERE/../templates/$part" "$TMP/dispatcher/issue-wave/templates/$part"
  done
}
# The two steps wave.json takes after kit_fixtures: the reviewer, then the mixed wave's codex profile
# on the clone alias.
kit_wave() { jq "$@" "$K/wave.json" > "$K/wave-next.json" && mv "$K/wave-next.json" "$K/wave.json"; }
kit_review_wave() { kit_wave '. + {vars:{MAIN:"master"}, review:{kind:"claude", model:"opus"}}'; }
kit_mixed_wave() {
  kit_wave --arg co "$cli_proj" '. + {checkout:$co, split:"issue-number", profiles:{sol:{transport:"cli", kind:"codex"}}}'
}

section "wave kit" && {
need_lease
kit_fixtures
kit_templates cli-codex/{who,tests,blocking,context}.md shared/{where,startup,task,requests,landing,after-merge}.md \
  review/{checkpoint,issue,scope,confirm,measurement,verdict}.md
# ludics#1047: the coordinator kit, end to end through the shim. Each wave rebuilt it by hand: a
# sed render whose leftover check ran after the worktree existed, a launch prep that printed rival
# PRs and refused none, a loop that orphaned its run on a restart.
printf '# Task @@T@@: @@ISSUE@@ @@NOPE@@\n' > "$K/tasks/t77.md"
expect "render refuses an unrendered placeholder, naming its part and line" 1 \
  "WAVE RENDER REFUSED: $K/tasks/t77.md:1: @@NOPE@@ is not rendered" -- \
  "${FWK[@]}" wave render --set T=t77 --set ISSUE=o/r#77 --set WORKER=w --set WT=/w --set BR=b --set BASE=x --out "$K/out.md" "$K/common.md" "$K/tasks/t77.md"
[ ! -e "$K/out.md" ] && ok "...and writes nothing" || ko "a refused render wrote $K/out.md"
expect "render substitutes literally" 0 "^WAVE RENDER $K/out.md: 1 part(s), 5 value(s)$" -- \
  "${FWK[@]}" wave render --set WORKER=w --set "WT=/a|b" --set BR=b --set BASE=x --set T=unused --out "$K/out.md" "$K/common.md"
[ "$(cat "$K/out.md")" = 'Worker w: /a|b on b at x (`$(touch "$TMP/pwned")` | & \1)' ] && [ ! -e "$TMP/pwned" ] &&
  ok "...every byte of the prose and the values as given" || ko "rendered: $(cat "$K/out.md")"
printf '# Task @@T@@: @@ISSUE@@\n\nVerification is cc only. Live GPU evidence is out of scope.\n' > "$K/tasks/t77.md"
expect "coordinator preflight refuses a missing planner before probing" 2 "missing planner model" -- \
  "${FWK[@]}" preflight testbox --planner "$K/wave.json" --mode paired
kit_wave '.planning = {planner:{model:"fable"}}'
expect "coordinator preflight runs the paired planner through the JSON CLI" 0 "^PREFLIGHT OK testbox planner (claude fable)$" -- \
  "${FWK[@]}" preflight testbox --planner "$K/wave.json" --mode paired
export SHIM_GH_PR_LIST="$K/prs.json"; echo '[]' > "$SHIM_GH_PR_LIST"
expect "prep makes the worktree, the standing reservation, the brief and the row" 0 "^WAVE PREP t77: ready: brief $K/briefs/brief-t77.md worktree $proj-worktrees/wk-77 branch claude/wk-77 base $pbase standing wkv-t77-testbox-iterate$" -- \
  "${FWK[@]}" wave prep "$K/wave.json" t77 --base master
[ "$(git -C "$proj-worktrees/wk-77" rev-parse HEAD)" = "$pbase" ] && ok "...the worktree at the base" || ko "worktree: $(git -C "$proj-worktrees/wk-77" rev-parse HEAD 2>&1)"
got=$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "wkv-t77-testbox-iterate") | "\(.request.standing) \(.checkout) \(.request.purpose)"')
[ "$got" = "true $proj-worktrees/wk-77 standing iteration for t77" ] && ok "...the standing record on the worktree" || ko "record: $got"
got=$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t77") | .fields | "\(.state) \(.issue) \(.worktree) \(.runs)"')
[ "$got" = "pending example/project#77 $proj-worktrees/wk-77 $K/scratch/t77/runs" ] && ok "...the pending row" || ko "row: $got"
grep -qx "# Task t77: example/project#77" "$K/briefs/brief-t77.md" && ok "...the brief rendered" || ko "brief: $(cat "$K/briefs/brief-t77.md")"
# ludics#1099: shipped common parts through the shim, with the project part absent at a
# stacked base. The tip's project part is used, while the launch base stays the explicit commit.
KS="$K/shipped"; mkdir -p "$KS/tasks"
printf '# Shipped task @@T@@\n' > "$KS/tasks/t76.md"
mkdir -p "$proj/docs"
printf '## Project from default tip for @@T@@\n' > "$proj/docs/wave-brief.md"
setup_step "could not commit the shipped project part" git -C "$proj" add docs/wave-brief.md
setup_step "could not commit the shipped project part" git -C "$proj" commit -q -m "wave kit project part"
ptip=$(git -C "$proj" rev-parse HEAD)
setup_step "could not set the fixture default tip" git -C "$proj" update-ref refs/remotes/origin/master "$ptip"
jq '. + {transport:"cli", kind:"codex", worker_prefix:"wks",
  vars:{MAIN:"master", COORDINATOR:"fixture-session"}, project_part:"docs/wave-brief.md"}' "$K/wave.json" > "$KS/wave.json"
expect "shipped brief prep falls back to the default tip project part" 0 \
  "^WAVE PREP t76: project part docs/wave-brief.md at $ptip (origin/master fallback)$" -- \
  "${FWK[@]}" wave prep "$KS/wave.json" t76 --base "$pbase"
grep -Fqx "## Project from default tip for t76" "$KS/briefs/brief-t76.md" &&
  grep -Fq "created from base \`$pbase\` (explicit revision $pbase at prep)" "$KS/briefs/brief-t76.md" &&
  ! grep -q '@@' "$KS/briefs/brief-t76.md" &&
  [ ! -e "$KS/common.md" ] &&
  [ ! -e "$proj-worktrees/wks-76" ] &&
  [ "$(jq -r .base "$KS/prep/t76.json")" = "$pbase" ] &&
  ok "...the shipped CLI brief renders and preserves its stacked base" || ko "shipped brief is wrong"
grep -Fq 'Start your final reply with the plain line `HANDBACK t76`' "$KS/briefs/brief-t76.md" &&
  ok "...the hand-back marker starts the worker's final reply" || ko "shipped brief omits the hand-back instruction"
# Restore the shared fixture: the rest of this section prepares at master.
setup_step "could not restore the fixture branch" git -C "$proj" reset --hard "$pbase"
setup_step "could not restore the fixture default tip" git -C "$proj" update-ref refs/remotes/origin/master "$pbase"
# A write that fails after the worktree (here the registry refuses a box outside the default roster)
# reports each step made and the manifest, writes no row, and a second prep refuses on what it left.
printf '# T @@T@@\n' > "$K/tasks/t79.md"
expect "a reservation refused after the worktree is reported, with what was made" 1 "^WAVE PREP FAILED t79 at reservation: execution run " -- \
  "$FW" wave prep "$K/wave.json" t79 --base master
grep -q "^WAVE PREP MADE t79: worktree $proj-worktrees/wk-79 on branch claude/wk-79 at $pbase$" <<<"$out" &&
  grep -q "^WAVE PREP MADE t79: the manifest $K/prep/t79.json$" <<<"$out" && ok "...each step made, and the manifest" || ko "made lines: $out"
[ -z "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t79") | .task')" ] && ok "...and no board row" || ko "a failed prep wrote its row"
before=$("${FWK[@]}" execution list | jq length)
expect "prep on an existing worktree refuses" 1 "^WAVE PREP REFUSED t77: the worktree path $proj-worktrees/wk-77 exists$" -- \
  "${FWK[@]}" wave prep "$K/wave.json" t77 --base master
[ "$("${FWK[@]}" execution list | jq length)" = "$before" ] && ok "...reserving nothing" || ko "a refused prep reserved"
printf '%s\n' '[{"number":5,"title":"Fix","body":"Closes #78","headRefName":"x"}]' > "$SHIM_GH_PR_LIST"
printf '# Task @@T@@\n' > "$K/tasks/t78.md"
expect "prep refuses a PR with a closing keyword" 1 "^WAVE PREP REFUSED t78: open rival PR(s) #5 Fix" -- "${FWK[@]}" wave prep "$K/wave.json" t78 --base master
[ ! -e "$proj-worktrees/wk-78" ] && ok "...before the worktree" || ko "a refused prep made the worktree"
grep -q -- "--head claude/wk-78 " "$SHIM_GH_PR_LIST.calls" && grep -q -- "--search 78 " "$SHIM_GH_PR_LIST.calls" &&
  ok "...after reading the open PRs by head branch and by number" || ko "pr list calls: $(cat "$SHIM_GH_PR_LIST.calls")"
printf '%s\n' '[{"number":6,"title":"Rival work","body":"","headRefName":"claude/wk-78"}]' > "$SHIM_GH_PR_LIST"
expect "prep refuses a PR on the task branch" 1 "^WAVE PREP REFUSED t78: open rival PR(s) #6 Rival" -- "${FWK[@]}" wave prep "$K/wave.json" t78 --base master
grep -Fq "open rival PR(s) #6 $(printf '%q' 'Rival work') -- " <<<"$out" &&
  ok "...with the title shell-quoted" || ko "unquoted rival title: $out"
printf '%s\n' '[{"number":7,"title":"Sibling","body":"Issue #78 may change shared arguments.","headRefName":"sibling"}]' > "$SHIM_GH_PR_LIST"
expect "prep notes a sibling PR that mentions the issue in prose" 0 "^WAVE PREP NOTE t78: open PR #7 mentions " -- "${FWK[@]}" wave prep "$K/wave.json" t78 --base master
grep -q "^WAVE PREP t78: ready:" <<<"$out" && ok "...and prep goes on" || ko "prep did not make t78 ready: $out"
if [ -e "$proj-worktrees/wk-78" ]; then
  setup_step "could not conclude t78's standing reservation (setup)" \
    "${FWK[@]}" execution conclude --standing-handback --request wkv-t78-testbox-iterate --observed-from "$proj-worktrees/wk-78" \
    --evidence "wave kit fixture" --verdict cancelled
fi
unset SHIM_GH_PR_LIST
setup_step "could not conclude the prep's standing reservation (setup)" \
  "${FWK[@]}" execution conclude --standing-handback --request wkv-t77-testbox-iterate --observed-from "$proj-worktrees/wk-77" \
  --evidence "wave kit fixture" --verdict cancelled
# The loop: a record under its prefix that is no started run stops it, starting nothing.
jq -n --arg sha "$pbase" '{request_id:"wkv-cc-1", wave:"wkv", worker:"coordinator", transport:"coordinator", purpose:"cc integration loop",
  agent_host:"testbox", execution_host:"testbox", repository:"example/project", kind:"correctness", requested_revision:$sha}' > "$K/cc-1.json"
setup_step "could not reserve the loop fixture (setup)" "${FWK[@]}" execution run "$K/cc-1.json"
expect "a loop with an outstanding record that is no started run is unknown, exit 4" 4 "LOOP cc UNKNOWN: outstanding wkv-cc-1 (launching)" -- \
  "${FWK[@]}" wave loop "$K/wave.json" cc
[ "$("${FWK[@]}" execution list | jq '[.[] | select(.request_id | startswith("wkv-cc-"))] | length')" = 1 ] && ok "...and starts no second run" || ko "the loop started a run"
fixture_done wkv-cc-1
expect "the heartbeat prints its time last" 0 "^HEARTBEAT wkv [0-9T:-]*Z$" -- "${FWK[@]}" wave heartbeat "$K/wave.json" --sleep 0
grep -q "^HEARTBEAT prs exit=" <<<"$out" && grep -q "^HEARTBEAT halted exit=" <<<"$out" && grep -q "^HEARTBEAT loop cc: " <<<"$out" &&
  [[ "$(tail -n 1 <<<"$out")" == "HEARTBEAT wkv "* ]] && ok "...after each read's exit and the loop's line" || ko "heartbeat: $out"
# wave review (ludics#1108), a dry run end to end: the shipped parts render, the reviewer (a fake
# `claude` here, first on PATH) gets the prompt on its stdin, and its last line is parsed whole.
kit_review_wave
mkdir -p "$K/bin"
cat > "$K/bin/claude" <<'REVIEWER'
#!/usr/bin/env bash
cat > "$REVIEW_STDIN"
if [ -n "${SHIM_GH_INLINE_REPLIES:-}" ]; then
  endpoint=repos/example/project/pulls/12/comments
  command="gh api --method GET --paginate $endpoint"
  for arg do
    [ "$arg" = "Bash($command)" ] && permitted=1
  done
  if [ "${permitted:-}" = 1 ] && grep -Fxq "    $command" "$REVIEW_STDIN"; then
    evidence=$(gh api --method GET --paginate "$endpoint") || exit 1
    reply=$(jq -er '.[] | select(.in_reply_to_id == 100) | .body' <<<"$evidence") || exit 1
    REVIEW_SAYS=$(printf 'REBUTTED: %s\n\nVERDICT: clean' "$reply")
  fi
fi
jq -n --arg r "$REVIEW_SAYS" '{type:"result", is_error:false, result:$r}'
REVIEWER
chmod +x "$K/bin/claude"
jq -n --arg h "$pbase" '{state:"OPEN", headRefOid:$h}' > "$K/pr-view.json"
FWR=(env PATH="$K/bin:$PATH" REVIEW_STDIN="$K/review-stdin" SHIM_GH_PR_VIEW="$K/pr-view.json" FLEET_BOXES="testbox other" "$FW")
expect "a dry-run review reads a blocking verdict whole: confirm, never merge" 0 \
  "^WAVE REVIEW t77: example/project#12 at-open at ${pbase:0:8}: verdict=blocking blocking=1 suggestions=2 decision=confirm comment=- message=$K/reviews/12-at-open-${pbase:0:12}.message.md$" -- \
  env REVIEW_SAYS=$'### Review checkpoint (at-open): head x\n\nA finding.\n\nVERDICT: blocking (1 blocking, 2 suggestions)' "${FWR[@]}" wave review "$K/wave.json" t77 12 "$pbase" --kind at-open --dry-run
grep -q "example/project#12, head \`$pbase\`" "$K/review-stdin" && grep -q "^The PR is for issue example/project#77" "$K/review-stdin" && ! grep -q '@@' "$K/review-stdin" &&
  ok "...the reviewer got the rendered shipped prompt on its stdin" || ko "the reviewer's stdin: $(head -n 5 "$K/review-stdin" 2>&1)"
grep -Fxq 'Verification is cc only. Live GPU evidence is out of scope.' "$K/review-stdin" &&
  grep -Fq 'Omit blocking findings based solely on requirements the task' "$K/review-stdin" &&
  ok "...and the reviewer judges the scoped-out GPU witness outside the assignment" || ko "the at-open prompt omits the assigned scope"
! grep -q 'Scope decision' "$K/review-stdin" && ok "...and an issue with no scope decision adds no scope part" || ko "a scope part with no decision"
grep -q "^REVIEW_POSTED 12 $pbase$" "$K/reviews/12-at-open-${pbase:0:12}.message.md" && grep -q 'CONFIRM_REQUEST 12 <head sha>' "$K/reviews/12-at-open-${pbase:0:12}.message.md" &&
  ok "...and the worker's message asks for the confirm" || ko "message: $(cat "$K/reviews/12-at-open-${pbase:0:12}.message.md" 2>&1)"
printf '%s\n' '[{"id":100,"body":"A finding."},{"id":101,"in_reply_to_id":100,"body":"The run record includes the control witness."}]' > "$K/inline-replies.json"
expect "confirm can clear a finding rebutted only in an inline reply" 0 "verdict=clean blocking=0 suggestions=0 decision=cleared" -- \
  env SHIM_GH_INLINE_REPLIES="$K/inline-replies.json" REVIEW_SAYS='VERDICT: blocking (1 blocking, 0 suggestions)' \
  "${FWR[@]}" wave review "$K/wave.json" t77 12 "$pbase" --kind confirm --dry-run
grep -Fxq 'REBUTTED: The run record includes the control witness.' "$K/reviews/12-confirm-${pbase:0:12}.md" &&
  ok "...the confirm received the worker's inline reply" || ko "the confirm omitted the rebuttal"
rm -f "$K/reviews/12-at-open-${pbase:0:12}.json"
# ludics#1693: a scope decision the coordinator posted on the task's issue reaches the reviewer.
jq -n '{comments: [{authorAssociation: "OWNER", isMinimized: false, createdAt: "2026-12-10T00:00:00Z", url: "https://x/1",
  body: "## Scope decision (wkv, t77)\n\nThe GPU witness is left out."}]}' > "$K/issue-comments.json"
expect "...and a review that ends on no verdict line is unreadable, taken as blocking" 0 "verdict=unreadable blocking=0 suggestions=0 decision=unreadable" -- \
  env SHIM_GH_ISSUE_COMMENTS="$K/issue-comments.json" REVIEW_SAYS=$'Mostly suggestions.\n\nVERDICT: blocking (1 blocking, 2 suggestions), I think' \
  "${FWR[@]}" wave review "$K/wave.json" t77 12 "$pbase" --kind at-open --dry-run
grep -Fxq 'The GPU witness is left out.' "$K/review-stdin" && grep -Fq 'on example/project#77 headed `## Scope decision (wkv, t77)`' "$K/review-stdin" &&
  ok "...the reviewer read the task's scope decision as part of the assignment" || ko "the scope decision did not reach the reviewer"
jq -n --arg h "$(printf 'c%.0s' $(seq 40))" '{state:"OPEN", headRefOid:$h}' > "$K/pr-view.json"
expect "a real review needs the PR's head to be the one asked at" 1 "^WAVE REVIEW REFUSED t78: example/project#13 at-open at ${pbase:0:8}: the PR's head is $(printf 'c%.0s' $(seq 40)), not $pbase" -- \
  env REVIEW_SAYS=x "${FWR[@]}" wave review "$K/wave.json" t78 13 "$pbase" --kind at-open
expect "review takes a kind" 2 "wave review: --kind is one of at-open, confirm" -- "${FWR[@]}" wave review "$K/wave.json" t77 12 "$pbase"
# ludics#1412: measurement-accepted task declared at prep time, measurement rubric on at-open,
# and confirm invoking the reviewer (not short-circuiting) when the head moves past a clean at-open.
printf '# Task @@T@@\nMeasure throughput.\n' > "$K/tasks/t77m.md"
echo '[]' > "$K/prs.json"
expect "prep records --acceptance measurement on manifest and board" 0 "^WAVE PREP t77m: ready:" -- \
  env SHIM_GH_PR_LIST="$K/prs.json" "${FWK[@]}" wave prep "$K/wave.json" t77m --issue 770 --base master --acceptance measurement
[ "$(jq -r '.acceptance' "$K/prep/t77m.json")" = "measurement" ] &&
  [ "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t77m") | .fields.acceptance')" = "measurement" ] &&
  ok "...manifest and board carry acceptance=measurement" || ko "t77m acceptance missing"
jq -n --arg h "$pbase" '{state:"OPEN", headRefOid:$h}' > "$K/pr-view.json"
expect "measurement at-open passes the rubric and writes 40-hex measurement heading" 0 \
  "verdict=clean blocking=0 suggestions=0 decision=merge" -- \
  env REVIEW_SAYS=$'Looks good on this head.\n\nVERDICT: clean' "${FWR[@]}" wave review "$K/wave.json" t77m 120 "$pbase" --kind at-open --dry-run
grep -Fq '## Measurement acceptance (blocking gate)' "$K/review-stdin" &&
  head -n 1 "$K/reviews/120-at-open-${pbase:0:12}.md" | grep -Fxq "### Review checkpoint (at-open, measurement): head $pbase" &&
  grep -Fq "If you push any commit after $pbase" "$K/reviews/120-at-open-${pbase:0:12}.message.md" &&
  ok "...measurement rubric, 40-hex heading, and re-confirm notice rendered" || ko "measurement at-open artifacts mismatch"
rm -f "$K/review-stdin"
pbase2=$(git -C "$proj" commit-tree "$(git -C "$proj" rev-parse 'HEAD^{tree}')" -p "$pbase" -m "second head")
jq -n --arg h "$pbase2" '{state:"OPEN", headRefOid:$h}' > "$K/pr-view.json"
expect "measurement confirm on moved head after clean at-open invokes the reviewer" 0 \
  "verdict=blocking blocking=1 suggestions=0 decision=findings" -- \
  env REVIEW_SAYS=$'Stale measurement SHA.\n\nVERDICT: blocking (1 blocking, 0 suggestions)' "${FWR[@]}" wave review "$K/wave.json" t77m 120 "$pbase2" --kind confirm --dry-run
[ -f "$K/review-stdin" ] && grep -Fq 'was not blocking, but this task has measurement acceptance' "$K/review-stdin" &&
  head -n 1 "$K/reviews/120-confirm-${pbase2:0:12}.md" | grep -Fxq "### Review checkpoint (confirm, measurement): head $pbase2" &&
  ok "...confirm invoked reviewer with measurement context and 40-hex heading" || ko "measurement confirm skipped reviewer"
"${FWK[@]}" board set wkv t77m state=dropped >/dev/null
fixture_done wkv-t77m-testbox-iterate
# A mixed wave: a CLI task takes a profile, is prepared with nothing made, and wave launch starts it
# through launch --standing, which makes the worktree and takes the reservation.
kit_mixed_wave
printf '# Task @@T@@\n' > "$K/tasks/t80.md"
export SHIM_GH_PR_LIST="$K/prs.json"; echo '[]' > "$SHIM_GH_PR_LIST"
expect "prep of a CLI task says wave launch starts it" 0 "standing wkv-t80-testbox-iterate (a CLI worker on testbox, nothing made or reserved yet: wave launch starts it)$" -- \
  "${FWK[@]}" wave prep "$K/wave.json" t80 --base master --profile sol
grep -Fq "WAVE PREP NOTE t80: 'example/project#80' is even: the split assigns a gemini worker." <<<"$out" &&
  ok "...an off-arm prep only draws a NOTE" || ko "split note: $out"
[ ! -e "$cli_proj-worktrees/wk-80" ] && [ -z "$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "wkv-t80-testbox-iterate") | .request_id')" ] &&
  ok "...making no worktree and reserving nothing" || ko "a CLI prep made its worktree or reserved"
got=$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t80") | .fields | "\(.state) \(.transport) \(.kind) \(.branch)"')
[ "$got" = "pending cli codex codex/wk-80" ] && ok "...its row pending, a codex CLI worker's" || ko "row: $got"
expect "wave launch starts the worker on the worktree launch made" 0 "^WAVE LAUNCH t80: launched testbox/wk-80 worktree $cli_proj-worktrees/wk-80 standing wkv-t80-testbox-iterate$" -- \
  "${FWK[@]}" wave launch "$K/wave.json" t80
grep -q "notice: reusing existing worktree" <<<"$out" && ko "fresh standing launch claimed reuse: $out" || ok "fresh standing launch prints no reuse notice"
grep -q "^LAUNCHED testbox/wk-80 kind=codex " <<<"$out" && ok "...printing launch's own line" || ko "launch output: $out"
got=$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "wkv-t80-testbox-iterate") | "\(.request.standing) \(.request.transport) \(.checkout)"')
[ "$got" = "true cli $cli_proj-worktrees/wk-80" ] && ok "...the standing record on that worktree" || ko "record: $got"
got=$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t80") | "\(.fields.state) \(.fields.worktree) \(.fields.standing) \([.placements[] | "\(.box):\(.path)"] | join(";"))"')
[ "$got" = "launched $cli_proj-worktrees/wk-80 wkv-t80-testbox-iterate testbox:$cli_proj-worktrees/wk-80" ] && ok "...and the row launched" || ko "row: $got"
[ "$(git -C "$cli_proj-worktrees/wk-80" branch --show-current)" = codex/wk-80 ] && [ "$(git -C "$cli_proj-worktrees/wk-80" rev-parse HEAD)" = "$pbase" ] &&
  ok "...on its branch at prep's base" || ko "worktree: $(git -C "$cli_proj-worktrees/wk-80" status -sb 2>&1 | head -n 1)"
settle wk-80
fixture_done wkv-t80-testbox-iterate
expect "a second launch of the task is refused on the manifest" 1 "^WAVE LAUNCH REFUSED t80: $K/prep/t80.json records a launch already$" -- "${FWK[@]}" wave launch "$K/wave.json" t80
expect "a native task is no wave launch's" 1 "^WAVE LAUNCH REFUSED t77: a subagent worker is spawned by its coordinator's runtime" -- "${FWK[@]}" wave launch "$K/wave.json" t77
# ludics#1476: a triage owner through one continuous halt -- prep, launch and an assignment from its
# prepared base -- while the halt refuses everyone else (waveprep.py's THE TRIAGE OWNER).
printf '# Task @@T@@\n' > "$K/tasks/t61.md"; printf '# Task @@T@@\n' > "$K/tasks/t62.md"
"${FWK[@]}" halt "cc red at abc, owner t61" >/dev/null || ko "could not halt (setup)"
thid=$(halt_id)
expect "under a halt an ordinary prep is refused" 1 "^WAVE PREP REFUSED t62: launches halted" -- \
  "${FWK[@]}" wave prep "$K/wave.json" t62 --base master --profile sol
expect "...and the triage owner's is admitted" 0 "^WAVE PREP t61: ready: " -- \
  "${FWK[@]}" wave prep "$K/wave.json" t61 --base master --profile sol --triage "owner of red abc" --triage-boxes other
got=$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t61") | .fields | "\(.triage)|\(.triage_boxes)|\(.triage_halt)"')
[ "$got" = "owner of red abc|other,testbox|$thid" ] && ok "...its row recording the appointment" || ko "row: $got"
expect "wave launch starts the triage owner under the halt" 0 "^WAVE LAUNCH t61: launched testbox/wk-61 " -- "${FWK[@]}" wave launch "$K/wave.json" t61
got=$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "wkv-t61-testbox-iterate") | "\(.halt_identity) \(.triage_boxes | join(","))"')
[ "$got" = "$thid other,testbox" ] && ok "...its standing record the halt's triage" || ko "record: $got"
within wk-61 "${FWK[@]}" attach testbox wk-61 --interval 1 >/dev/null 2>&1
treq=$(jq -c -n --arg rev "$pbase" '{request_id:"t61-other-1", execution_host:"other", kind:"correctness", requested_revision:$rev,
  purpose:"the owner leg", command:"true"}')
printf '    EXECUTION_REQUEST\n%s\n    END_EXECUTION_REQUEST\n' "$treq" > "$K/t61-request.md"
printf '    EXECUTION_REQUEST\n%s\n    END_EXECUTION_REQUEST\n' "$(jq -c '.request_id = "t77-other-1"' <<<"$treq")" > "$K/t77-request.md"
expect "another worker's assignment is still refused" 5 "launches halted; ordinary reservations refused" -- \
  "${FWK[@]}" execution assign "$K/reserve/t77-base.json" "$K/t77-request.md"
expect "the owner's assignment from its prepared base is admitted" 0 "^EXECUTION_ASSIGNED t61-other-1$" -- \
  "${FWK[@]}" execution assign "$K/reserve/t61-base.json" "$K/t61-request.md" --message "$K/t61-assigned.md" --unstick testbox wk-61
settle wk-61
got=$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "t61-other-1") | .halt_identity')
[ "$got" = "$thid" ] && ok "...as the same halt's triage" || ko "assignment record: $got"
"${FWK[@]}" halted >/dev/null; [ $? -eq 1 ] && [ "$(halt_id)" = "$thid" ] && ok "...the halt still standing, the same generation" || ko "the halt moved: $(halt_id)"
fixture_done t61-other-1
fixture_done wkv-t61-testbox-iterate
"${FWK[@]}" board set wkv t61 state=dropped >/dev/null
"${FWK[@]}" resume-launches >/dev/null || ko "could not resume launches (setup)"
# ludics#1690: wave launch of several tasks goes through one launch --batch: one base-gate read for
# them all, and a batch the gate refuses leaves every manifest at ready (wavelaunch.py's THE BATCH).
printf '# Task @@T@@\n' > "$K/tasks/t97.md"; printf '# Task @@T@@\n' > "$K/tasks/t98.md"
for t in t97 t98; do
  "${FWK[@]}" wave prep "$K/wave.json" "$t" --base master --profile sol >/dev/null || ko "could not prep $t (setup)"
done
base_reads() { grep -c -- ' base master --wait=' "$BASE_CALL_LOG"; }
: > "$BASE_CALL_LOG"
expect "a batch the gate refuses launches none of its tasks" 1 "^WAVE LAUNCH BATCH t97 t98: 0 of 2 launched through one launch --batch; t97 exit 1 (pre-start); t98 exit 1 (pre-start)$" -- \
  env SHIM_BASE_RC=1 "${FWK[@]}" wave launch "$K/wave.json" t97 t98
[ "$(base_reads)" = 1 ] && [ "$(jq -r '.done[-1]' "$K/prep/t97.json") $(jq -r '.done[-1]' "$K/prep/t98.json")" = "ready ready" ] &&
  ok "...on one gate read, every manifest left ready" || ko "reads $(base_reads), manifests $(jq -r '.done[-1]' "$K/prep/t97.json" "$K/prep/t98.json" | tr '\n' ' ')"
: > "$BASE_CALL_LOG"
expect "wave launch starts two tasks through one launch --batch" 0 "^WAVE LAUNCH BATCH t97 t98: 2 of 2 launched through one launch --batch; t97 exit 0 (started); t98 exit 0 (started)$" -- \
  "${FWK[@]}" wave launch "$K/wave.json" t97 t98
grep -q "^LAUNCH BATCH batch\[testbox/wk-97 testbox/wk-98\]: 2 of 2 started on one base verdict" <<<"$out" &&
  [ "$(base_reads)" = 1 ] && ok "...on one base-gate read for both" || ko "base reads: $(base_reads): $(cat "$BASE_CALL_LOG"); output: $out"
got=$("${FWK[@]}" board show wkv --json | jq -r '[.tasks[] | select(.task == "t97" or .task == "t98") | "\(.task)=\(.fields.state)"] | join(" ")')
[ "$got" = "t97=launched t98=launched" ] && [ "$(jq -r '.done[-1]' "$K/prep/t98.json")" = "launched testbox/wk-98" ] &&
  ok "...each task's row and manifest its own" || ko "rows: $got"
for t in 97 98; do settle "wk-$t"; fixture_done "wkv-t$t-testbox-iterate"; "${FWK[@]}" board set wkv "t$t" state=dropped >/dev/null; done
# ludics#2040: a prepared plan-first task starts under the closed gate that refuses the same launch
# without --plan-only (wavelaunch.py's PLAN ONLY), and its row says that it waits for GO.
printf '# Task @@T@@\n' > "$K/tasks/t100.md"
"${FWK[@]}" wave prep "$K/wave.json" t100 --base master --profile sol >/dev/null || ko "could not prep t100 (setup)"
expect "a closed gate refuses a prepared task's ordinary launch" 1 "BASE REFUSED" -- env SHIM_BASE_RC=1 "${FWK[@]}" wave launch "$K/wave.json" t100
expect "...and wave launch --plan-only starts it" 0 "^WAVE LAUNCH t100: launched testbox/wk-100 worktree $cli_proj-worktrees/wk-100 standing wkv-t100-testbox-iterate$" -- \
  env SHIM_BASE_RC=1 "${FWK[@]}" wave launch "$K/wave.json" t100 --plan-only
got=$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t100") | "\(.fields.state) \(.fields.plan_gate) \(.fields.standing)"')
[ "$got" = "launched waiting wkv-t100-testbox-iterate" ] && [ "$(jq -r '.done[-1]' "$K/prep/t100.json")" = "launched testbox/wk-100" ] &&
  ok "...its row waiting for GO, its manifest and reservation an ordinary launch's" || ko "row: $got"
settle wk-100; fixture_done wkv-t100-testbox-iterate; "${FWK[@]}" board set wkv t100 state=dropped >/dev/null
# wave drive: a CLI worker's returned turns answered without the coordinator. The fake codex says
# what $K/say holds as each turn's final message: a review request, then the hand-back. The review
# runs for real under bg-run.sh (the fake claude, the canned comment), and board close closes the task.
# The worker is started from queue.json (#1130), by the real gate, wave prep --profile and wave launch.
printf '# Task @@T@@\n' > "$K/tasks/t81.md"
"${FWK[@]}" board set wkv t80 state=dropped >/dev/null   # the launch case's worker is closed: its row is no live worker's
export SHIM_CODEX_SAY="$K/say"
printf 'The PR is open.\n\nREVIEW_REQUEST 14 %s\n' "$pbase" > "$K/say"
jq -n '{capacity:{testbox:1}, tasks:[{task:"t81", profile:"sol", host:"testbox"}]}' > "$K/queue.json"
jq -n --arg h "$pbase" '{state:"OPEN", headRefOid:$h}' > "$K/pr-view.json"
expect "the driver starts a queued task: the gate read, the task prepared at the fetched tip and launched" 0 \
  "^DRIVE t81 launch: launch answered: WAVE LAUNCH t81: launched testbox/wk-81 worktree $cli_proj-worktrees/wk-81 standing wkv-t81-testbox-iterate$" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
# #1136: in a stream carrying both of the driver's outputs, its line follows the launch's own lines.
awk '/^BOARD SET wkv: "t81" worktree state /{b=NR} /^DRIVE t81 launch: launch answered: /{d=NR} END{exit !(b && d && b < d)}' <<<"$out" &&
  ok "...its line about the launch after the launch's own lines" || ko "the driver's line is out of order: $out"
[ "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t81") | .fields | "\(.state) \(.base) \(.transport)"')" = "launched $pbase cli" ] &&
  ok "...its row launched, at the tip, a CLI worker's" || ko "t81's row: $("${FWK[@]}" board show wkv --json | jq -c '.tasks[] | select(.task == "t81") | .fields')"
within wk-81 "$FW" attach testbox wk-81 --interval 1 >/dev/null 2>&1
expect "the driver starts the review a worker's turn asked for" 0 "^DRIVE t81 turn 0: review reviewing: wave review at-open of #14 at ${pbase:0:8} started in $K/logs/drive-runs/" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
printf 'HANDBACK t81\nMerged https://github.com/example/project/pull/14. Nothing to propose.\n' > "$K/say"
answered=""
for _ in $(seq 30); do
  out=$("${FWD[@]}" wave drive "$K/wave.json" --once 2>&1)
  grep -q "^DRIVE t81 turn 0: review answered: decision=merge, resumed with $K/reviews/14-at-open-${pbase:0:12}.message.md$" <<<"$out" && { answered=1; break; }
  sleep 1
done
[ -n "$answered" ] && ok "...and resumes the worker with the review's message once it ends" || ko "the review turn was not answered: $out $(cat "$K"/logs/drive-runs/*/log 2>&1 | tail -n 5)"
grep -q "^REVIEW_POSTED 14 $pbase$" "$ISSUE_WAVE_STATE/workers/wk-81/messages/"*.md && ok "...the message the worker got is the review's" || ko "the resume message: $(ls "$ISSUE_WAVE_STATE/workers/wk-81/messages" 2>&1)"
[ "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t81") | .fields.review')" = "clean@${pbase:0:8}" ] && ok "...and the row carries the verdict" || ko "row review: $("${FWK[@]}" board show wkv --json | jq -c '.tasks[] | select(.task == "t81") | .fields')"
within wk-81 "$FW" attach testbox wk-81 --interval 1 >/dev/null 2>&1
jq -n --arg m "$(printf 'a%.0s' $(seq 40))" '{number:14, state:"MERGED", headRefName:"codex/wk-81", mergeCommit:{oid:$m}}' > "$K/pr-view.json"
expect "the hand-back turn closes the task: the merge read from GitHub, the standing record concluded, the row merged" 0 \
  '^DRIVE t81 turn 1: handback answered: BOARD CLOSE wkv: "t81" merged example/project#14 at aaaaaaaaaaaa; 1 standing concluded, 0 already; row set' -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
grep -q '^HANDBACK t81$' "$K/handbacks/t81.md" && ok "...the hand-back kept for the close-out's editorial pass" || ko "handbacks: $(ls "$K/handbacks" 2>&1)"
[ "$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "wkv-t81-testbox-iterate") | .state')" = concluded ] && ok "...its standing record concluded" || ko "t81's standing record is not concluded"
expect "a turn answered is never read again, and a closed task is no longer served" 0 "^$" -- "${FWD[@]}" wave drive "$K/wave.json" --once
[ "$(jq -r '[.kind, .status] | join(" ")' "$K/logs/drive.jsonl" | tr '\n' ';')" = "launch launching;launch answered;review reviewing;review answered;handback answered;" ] && ok "...the ledger one line per step" || ko "ledger: $(cat "$K/logs/drive.jsonl")"
expect "the heartbeat says the driver's state, and no attention when every turn was answered" 0 "^HEARTBEAT drive: NOT RUNNING; .* DRIVE t81 turn 1: handback answered" -- "${FWK[@]}" wave heartbeat "$K/wave.json" --sleep 0
grep -q "^HEARTBEAT attention" <<<"$out" && ko "attention where none was raised: $out" || ok "...and prints no attention line"
# A LONG WINDOW (ludics#1715): a window opened by hand, whose own line only its opener reads, is the
# driver's attention line, off the registry, and the heartbeat's.
lw_req() { # <request id> <worker> <jq object merged in>
  jq -n --arg id "$1" --arg w "$2" --argjson more "$3" '{request_id:$id, wave:"wkv", worker:$w, transport:"cli", agent_host:"other",
    execution_host:"other", repository:"example/project", issue:"example/project#1715", purpose:"long window fixture",
    requested_revision:"origin/main"} + $more' > "$K/$1.json"
  printf '%s' "$K/$1.json"
}
setup_step "could not reserve the worker's standing record (setup)" "${FWK[@]}" execution run \
  "$(lw_req wkv-lw-iterate wk-lw '{"kind":"correctness","standing":true,"checkout":"/w/wk-lw"}')"
setup_step "could not open the long window (setup)" "${FWK[@]}" execution window --no-gap --deadline 18000 other "$(lw_req wkv-lw-m wk-m '{"kind":"measurement"}')"
expect "wave drive says which workers a window opened by hand suspends" 0 \
  "^DRIVE ATTENTION other window: measurement window wkv-lw-m of wave wkv, task wk-m, due by .*, suspends wk-lw of wkv (wkv-lw-iterate): " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
expect "...once" 0 "^$" -- "${FWD[@]}" wave drive "$K/wave.json" --once
expect "...and the heartbeat hands it up" 0 "^HEARTBEAT attention other window: measurement window wkv-lw-m of wave wkv, " -- \
  "${FWK[@]}" wave heartbeat "$K/wave.json" --sleep 0
for id in wkv-lw-m wkv-lw-iterate; do fixture_done "$id"; done
"$FW" close testbox wk-81 >/dev/null 2>&1
# #1308: a Gemini (agy) worker whose turn had earlier reactive-wakeup progress steps before its
# final HANDBACK step is closed by wave drive (with a clean hand-back file), whereas an unlisted
# leading line or a second marker inside the final step itself stays DRIVE ATTENTION.
jq '.profiles.neon = {transport:"cli", kind:"gemini"}' "$K/wave.json" > "$K/wave-gemini.json" && mv "$K/wave-gemini.json" "$K/wave.json"
printf '# Task @@T@@\n' > "$K/tasks/t88.md"
printf '# Task @@T@@\n' > "$K/tasks/t89.md"
printf 'Waiting for `dune fmt` (`task-360`) to finish.\nCodex approved PR #2266 (`8ef3a0f9b`). Waiting for CI.\n' > "$K/agy-progress"
printf '%s\n' 'HANDBACK t88' '```text' 'EXECUTION_RESULT {"request_id":"old"}' '```' \
  '> EXECUTION_REQUEST' 'Merged https://github.com/example/project/pull/16. Nothing to propose.' > "$K/agy-say"
export SHIM_AGY_PROGRESS="$K/agy-progress" SHIM_AGY_SAY="$K/agy-say"
jq -n '{capacity:{testbox:1}, tasks:[{task:"t88", profile:"neon", host:"testbox"}]}' > "$K/queue.json"
expect "wave drive launches a queued gemini task" 0 "^DRIVE t88 launch: launch answered: WAVE LAUNCH t88: launched testbox/wk-88 " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
within wk-88 "$FW" attach testbox wk-88 --interval 1 >/dev/null 2>&1
jq -n --arg m "$(printf 'd%.0s' $(seq 40))" '{number:16, state:"MERGED", headRefName:"gemini/wk-88", mergeCommit:{oid:$m}}' > "$K/pr-view.json"
expect "a gemini hand-back with quoted markers after reactive-wakeup progress steps closes" 0 \
  '^DRIVE t88 turn 0: handback answered: BOARD CLOSE wkv: "t88" merged example/project#16 at dddddddddddd; 1 standing concluded, 0 already; row set' -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ "$(head -n 1 "$K/handbacks/t88.md")" = "HANDBACK t88" ] && ! grep -q "Waiting for" "$K/handbacks/t88.md" &&
  ok "...and handbacks/t88.md starts with HANDBACK without leading progress lines" || ko "t88 handback: $(cat "$K/handbacks/t88.md" 2>&1)"
"$FW" close testbox wk-88 >/dev/null 2>&1
printf 'Summary before marker.\nHANDBACK t89\nMerged https://github.com/example/project/pull/17.\n' > "$K/agy-say"
jq -n '{capacity:{testbox:1}, tasks:[{task:"t89", profile:"neon", host:"testbox"}]}' > "$K/queue.json"
expect "wave drive launches the negative-control gemini task" 0 "^DRIVE t89 launch: launch answered: WAVE LAUNCH t89: launched testbox/wk-89 " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
within wk-89 "$FW" attach testbox wk-89 --interval 1 >/dev/null 2>&1
expect "an unlisted leading line inside the final gemini step stays attention" 0 \
  "^DRIVE ATTENTION t89 turn 0 session=[^ :][^ :]*: no marker this driver answers;" -- "${FWD[@]}" wave drive "$K/wave.json" --once
printf 'HANDBACK t89\nMerged https://github.com/example/project/pull/17.\nREVIEW_REQUEST 17 %s\n' "$pbase" > "$K/agy-say"
printf 'try again\n' > "$K/retry-msg.md"
setup_step "could not resume wk-89 (setup)" "$FW" unstick testbox wk-89 --message "$K/retry-msg.md"
within wk-89 "$FW" attach testbox wk-89 --interval 1 >/dev/null 2>&1
expect "a second marker inside the final gemini step stays attention" 0 \
  "^DRIVE ATTENTION t89 turn 1 session=[^ :][^ :]*: a final message with more than one marker: review, handback" -- "${FWD[@]}" wave drive "$K/wave.json" --once
printf 'REVIEW_REQUEST 17 %s\n' "$pbase" > "$K/agy-progress"
printf 'HANDBACK t89\nMerged https://github.com/example/project/pull/17.\n' > "$K/agy-say"
setup_step "could not resume wk-89 for earlier REVIEW_REQUEST (setup)" "$FW" unstick testbox wk-89 --message "$K/retry-msg.md"
within wk-89 "$FW" attach testbox wk-89 --interval 1 >/dev/null 2>&1
expect "a REVIEW_REQUEST in an earlier gemini step before HANDBACK stays attention" 0 \
  "^DRIVE ATTENTION t89 turn 2 session=[^ :][^ :]*: a final message with more than one marker: review, handback" -- "${FWD[@]}" wave drive "$K/wave.json" --once
printf 'EXECUTION_RESULT {"request_id":"req-1","run":"/tmp/run-1","exit":0,"observed_sha":"%s"}\n' "$pbase" > "$K/agy-progress"
setup_step "could not resume wk-89 for earlier EXECUTION_RESULT (setup)" "$FW" unstick testbox wk-89 --message "$K/retry-msg.md"
within wk-89 "$FW" attach testbox wk-89 --interval 1 >/dev/null 2>&1
expect "an EXECUTION_RESULT in an earlier gemini step before HANDBACK stays attention" 0 \
  "^DRIVE ATTENTION t89 turn 3 session=[^ :][^ :]*: a final message with more than one marker: result, handback" -- "${FWD[@]}" wave drive "$K/wave.json" --once
printf 'Waiting for the assigned checks.\n' > "$K/agy-progress"
printf 'Checks completed and the PR merged.\n' > "$K/agy-say"
setup_step "could not resume wk-89 for the marker-less final (setup)" "$FW" unstick testbox wk-89 --message "$K/retry-msg.md"
within wk-89 "$FW" attach testbox wk-89 --interval 1 >/dev/null 2>&1
expect "a marker-less Gemini final is re-prompted once" 0 \
  '^DRIVE t89 turn 4: reprompt answered: asked for the same final message with a marker first' -- "${FWD[@]}" wave drive "$K/wave.json" --once
within wk-89 "$FW" attach testbox wk-89 --interval 1 >/dev/null 2>&1
expect "a fresh driver leaves the second marker-less Gemini final to the coordinator" 0 \
  '^DRIVE ATTENTION t89 turn 5 session=[^ :][^ :]*: no marker this driver answers;' -- "${FWD[@]}" wave drive "$K/wave.json" --once
expect "another fresh driver leaves the attended final alone" 0 '^$' -- "${FWD[@]}" wave drive "$K/wave.json" --once
setup_step "could not close t89's row (setup)" "${FWK[@]}" board set wkv t89 state=dropped
"$FW" close testbox wk-89 >/dev/null 2>&1
fixture_done wkv-t89-testbox-iterate
unset SHIM_AGY_PROGRESS SHIM_AGY_SAY
# #1354: a hand-back whose RUN line ends with two spaces (a Markdown line break) closes against its record.
printf '# Task @@T@@\n' > "$K/tasks/t1354.md"
run1354="$K/run-1354"; mkdir -p "$run1354"
printf '0\n' > "$run1354/exit"; printf 'exit: 0\n' > "$run1354/log"
printf '%s\n' "$cli_proj-worktrees/wk-1354" > "$run1354/wt"; printf 'true\n' > "$run1354/cmd"
printf '%s\n' "$pbase" > "$run1354/head"; : > "$run1354/dirty"
printf 'HANDBACK t1354\nRUN %s  \n' "$run1354" > "$K/say"
jq -n '{capacity:{testbox:1}, tasks:[{task:"t1354", profile:"sol", host:"testbox"}]}' > "$K/queue.json"
expect "wave drive launches the trailing-space RUN hand-back task" 0 "^DRIVE t1354 launch: launch answered: WAVE LAUNCH t1354: launched testbox/wk-1354 " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
within wk-1354 "$FW" attach testbox wk-1354 --interval 1 >/dev/null 2>&1
expect "a hand-back with RUN /abs/path and trailing spaces closes against its real record" 0 \
  '^DRIVE t1354 turn 0: handback answered: BOARD CLOSE wkv: "t1354" done, no PR; 1 standing concluded, 0 already; row set' -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ "$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "wkv-t1354-testbox-iterate") | "\(.state) \(.verdict)"')" = "concluded pass" ] &&
  ok "...and concludes its standing record as pass" || ko "t1354 standing record not concluded pass"
"$FW" close testbox wk-1354 >/dev/null 2>&1
rm -f "$K/queue.json"
rm -rf "$TMP/dispatcher/issue-wave/templates"
unset SHIM_CODEX_SAY SHIM_GH_PR_LIST
}

section "wave kit (queue waits, lease loss, deliveries)" && {
# Split from `wave kit` to keep each under the section watchdog (#1649).
need_lease
kit_fixtures
kit_review_wave; kit_mixed_wave
kit_templates critique-audit/{prompt,scope,direction}.md ab/judge.md
export SHIM_GH_PR_LIST="$K/prs.json" SHIM_CODEX_SAY="$K/say"; echo '[]' > "$SHIM_GH_PR_LIST"
# The queue's waits, end to end (#1130): a prepared task whose base the branch moved past is taken
# back with wave unprep and prepared again under its own id; a task waiting on its host's one slot
# starts when the task holding it merges; a task after a native task with no row is told once, and
# starts when that task is prepared and merged. (Told once per driver process: each --once here is a
# new process, so the notice's memory is not this scenario's; the unit cases hold it.)
for t in t83 t84 t85 t86; do printf '# Task @@T@@\n' > "$K/tasks/$t.md"; done
setup_step "could not prepare t86 by hand (setup)" "${FWK[@]}" wave prep "$K/wave.json" t86 --base master --profile sol
setup_step "could not clone the project's origin (setup)" git clone -q "$TMP/proj.git" "$K/pusher"
setup_step "could not move the project's master (setup)" sh -c 'git -C "$1" -c user.name=t -c user.email=t@t commit -q --allow-empty -m moved && git -C "$1" push -q origin HEAD:master' _ "$K/pusher"
moved=$(git -C "$K/pusher" rev-parse HEAD)
jq -n '{capacity:{testbox:1}, tasks:[{task:"t86", profile:"sol", host:"testbox"}, {task:"t83", profile:"sol", host:"testbox"},
  {task:"t84", profile:"sol", host:"testbox", after:["t85"], reassignment_reason:"Needs a local checkout"}]}' > "$K/queue.json"
printf 'HANDBACK t86\nMerged https://github.com/example/project/pull/15. Nothing to propose.\n' > "$K/say"
expect "the driver un-prepares a prepared task whose base the branch moved past" 0 \
  "^DRIVE ATTENTION t86 launch: master moved since the task was prepared at ${pbase:0:12} (now ${moved:0:12}): un-prepared, to be prepared again at the tip under its own id: WAVE UNPREP t86: unprepared" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ -z "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t86") | .task')" ] && [ ! -e "$K/prep/t86.json" ] && [ ! -e "$K/briefs/brief-t86.md" ] &&
  ls "$K/prep/t86.unprepared-"*.json >/dev/null 2>&1 && ok "...its row, manifest and brief gone, the manifest kept as a tombstone" || ko "t86 after unprep: $(ls "$K/prep" "$K/briefs" 2>&1)"
expect "...and prepares it again under its own id at the tip, and launches it" 0 "^DRIVE t86 launch: launch answered: WAVE LAUNCH t86: launched testbox/wk-86 " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
grep -Fq "WAVE PREP NOTE t86: 'example/project#86' is even: the split assigns a gemini worker." <<<"$out" &&
  ok "...the driver shows the off-arm prep's NOTE" || ko "queued split note: $out"
[ "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t86") | .fields.base')" = "$moved" ] && ok "...its row at the moved tip" || ko "t86's base is not $moved"
jq -n --arg m "$(printf 'b%.0s' $(seq 40))" '{number:15, state:"MERGED", headRefName:"codex/wk-86", mergeCommit:{oid:$m}}' > "$K/pr-view.json"
within wk-86 "$FW" attach testbox wk-86 --interval 1 >/dev/null 2>&1
# Each tick on its own: a tick reads the board once, before its turns, so the tick whose hand-back
# frees the slot must not start t83 (its launch line would print after the close in that tick too).
ticks="" closed="" started=""
for i in $(seq 10); do
  one=$("${FWD[@]}" wave drive "$K/wave.json" --once 2>&1); ticks+="[tick $i] $one"$'\n'
  grep -q '^DRIVE t86 turn 0: handback answered: BOARD CLOSE wkv: "t86" merged example/project#15' <<<"$one" && closed=${closed:-$i}
  grep -q "^DRIVE t83 launch: launch answered: WAVE LAUNCH t83: launched testbox/wk-83 " <<<"$one" && { started=$i; break; }
  sleep 1
done
[ -n "$closed" ] && [ -n "$started" ] && [ "$closed" -lt "$started" ] && ! grep -q "t84 launch" <<<"$ticks" &&
  ok "a task waiting on its host's one slot starts on a tick after the task holding it merges" || ko "the capacity wait: $ticks"
setup_step "could not close t83's row (setup)" "${FWK[@]}" board set wkv t83 state=dropped
settle wk-83
fixture_done wkv-t83-testbox-iterate
expect "a task after a native task with neither row nor queue entry is told so" 0 \
  "^DRIVE ATTENTION t84 launch: the queued task waits only on after tasks with no row or queue entry: t85;" -- "${FWD[@]}" wave drive "$K/wave.json" --once
setup_step "could not prepare the native t85 (setup)" "${FWK[@]}" wave prep "$K/wave.json" t85 --base master
expect "...waits silently while that task is prepared, not merged" 0 "^$" -- "${FWD[@]}" wave drive "$K/wave.json" --once
setup_step "could not set t85 merged (setup)" "${FWK[@]}" board set wkv t85 state=merged
expect "...and starts once it merges" 0 "^DRIVE t84 launch: launch answered: WAVE LAUNCH t84: launched testbox/wk-84 " -- "${FWD[@]}" wave drive "$K/wave.json" --once
if grep -q '^WAVE PREP NOTE t84:' <<<"$out"; then
  ko "reassigned task drew a split NOTE: $out"
elif [ "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t84") | .fields.reassignment_reason')" = "Needs a local checkout" ]; then
  ok "...its reassignment reason is on the launched row"
else
  ko "t84's row lacks its reassignment reason"
fi
setup_step "could not close t84's row (setup)" "${FWK[@]}" board set wkv t84 state=dropped
settle wk-84
fixture_done wkv-t84-testbox-iterate
setup_step "could not conclude t85's standing reservation (setup)" \
  "${FWK[@]}" execution conclude --standing-handback --request wkv-t85-testbox-iterate --observed-from "$cli_proj-worktrees/wk-85" \
  --evidence "wave kit fixture" --verdict cancelled
# #1157: a native entry (no profile: the wave's own workers are native) is cued once its after task
# merged, through the real gate and halt reads, and never prepared; the ledger keeps a new driver silent.
printf '# Task @@T@@\n' > "$K/tasks/t87.md"
jq -n '{capacity:{testbox:1}, tasks:[{task:"t87", after:["t86"]}]}' > "$K/queue.json"
expect "a queued native task is cued once its after task merged" 0 \
  "^DRIVE ATTENTION t87 launch: t87 is due: launch it (its after tasks t86 merged, launches not halted, the launch gate open)" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ ! -e "$K/prep/t87.json" ] && [ -z "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t87") | .task')" ] &&
  ok "...and is not prepared: no manifest, no row" || ko "t87 was prepared: $(ls "$K/prep" 2>&1)"
expect "...and a restarted driver does not cue it again" 0 "^$" -- "${FWD[@]}" wave drive "$K/wave.json" --once
expect "...and the heartbeat hands the cue up" 0 "^HEARTBEAT attention t87 launch: t87 is due: launch it" -- "${FWK[@]}" wave heartbeat "$K/wave.json" --sleep 0
printf '{"task":"t88","turn":-1,"why":"t88 is due: launch it"}\n' >> "$K/logs/attention.jsonl"
expect "heartbeat --until-attention wakes immediately on pending attention with wake line and full read" 0 \
  "^HEARTBEAT wake wkv: attention$" -- "${FWK[@]}" wave heartbeat "$K/wave.json" --sleep 60 --until-attention
grep -q "^HEARTBEAT attention t88 launch: t88 is due: launch it$" <<<"$out" &&
  [[ "$(tail -n 1 <<<"$out")" == "HEARTBEAT wkv "* ]] && ok "...printing the attention line and ending with the timestamp" || ko "until-attention: $out"
expect "heartbeat --until-attention exits on --max-quiet when nothing changes" 0 \
  "^HEARTBEAT wake wkv: quiet [0-9][0-9]*s (max-quiet 1s)$" -- "${FWK[@]}" wave heartbeat "$K/wave.json" --sleep 1 --until-attention --max-quiet 1
expect "heartbeat refuses --max-quiet without --until-attention" 2 "--max-quiet requires --until-attention" -- "${FWK[@]}" wave heartbeat "$K/wave.json" --max-quiet 60
expect "heartbeat refuses --sleep 0 with --until-attention" 2 "--until-attention requires a positive --sleep" -- "${FWK[@]}" wave heartbeat "$K/wave.json" --until-attention --sleep 0
expect "wave unprep refuses a launched task" 1 "^WAVE UNPREP REFUSED t84: .* records a launch" -- "${FWK[@]}" wave unprep "$K/wave.json" t84
expect "wave unprep of a task with no manifest has nothing to undo" 0 "^WAVE UNPREP t99: nothing recorded to undo" -- "${FWK[@]}" wave unprep "$K/wave.json" t99
expect "wave ab reads a wave's board through the shim (--no-github)" 0 "READING D2: below ten" -- "${FWK[@]}" wave ab "$K/wave.json" --no-github
expect "wave ab --json emits a version-1 document" 0 '"version": 1' -- "${FWK[@]}" wave ab "$K/wave.json" --no-github --json
expect "wave ab refuses missing wave paths" 2 "wave ab: name at least one wave.json file" -- "${FWK[@]}" wave ab
expect "wave ab-pairs refuses --key inside --out" 2 "must live outside --out" -- "${FWK[@]}" wave ab-pairs "$K/wave.json" --out "$K/abp" --key "$K/abp/key.json"
mkdir -p "$K/bin-abp"
cat > "$K/bin-abp/gh" <<'ABP_GH'
#!/usr/bin/env bash
if [ "$1 $2" = "api graphql" ]; then
  printf '{"data":{"p0":{"pullRequest":{"number":501,"state":"MERGED","title":"A","createdAt":"2026-11-24T11:00:00Z","mergedAt":"2026-11-24T12:00:00Z","mergeCommit":{"oid":"0000000000000000000000000000000000000501"},"files":{"pageInfo":{"hasNextPage":false},"nodes":[{"path":"pkg/x.py","additions":10,"deletions":2}]}}},"p1":{"pullRequest":{"number":502,"state":"MERGED","title":"B","createdAt":"2026-11-24T11:00:00Z","mergedAt":"2026-11-24T12:00:00Z","mergeCommit":{"oid":"0000000000000000000000000000000000000502"},"files":{"pageInfo":{"hasNextPage":false},"nodes":[{"path":"pkg/x.py","additions":20,"deletions":4}]}}}}}\n'
elif [ "$1 $2" = "issue view" ]; then
  printf '{"title":"Fix pkg for Sol and Neon","body":"Details from gpt-6.2-sol/high and gemini-4-neon-high; keep solution.","comments":[]}\n'
elif [ "$1 $2" = "pr diff" ]; then
  printf 'diff --git a/pkg/x.py b/pkg/x.py\n+sol = 1\n'
else
  printf 'unexpected gh: %s\n' "$*" >&2; exit 2
fi
ABP_GH
chmod +x "$K/bin-abp/gh"
cat > "$K/ab-input.json" <<'ABP_JSON'
{"version":1,"readings":[],"tasks":[
  {"wave":"wkv","task":"t501","tier":"D2","group":"D2","arm":{"transport":"cli","kind":"codex","model":"gpt-6.2-sol/high","label":"cli/codex gpt-6.2-sol/high","complete":true},"phase":"merged","agent_host":"testbox","issue":"example/project#501","issue_number":501,"issue_source":"issue","repository":"example/project","pr":"501","merge":"0000000000000000000000000000000000000501","launched_at":"2026-11-24T10:00:00Z","reassignment_reason":null,"in_sample":true},
  {"wave":"wkv","task":"t502","tier":"D2","group":"D2","arm":{"transport":"cli","kind":"gemini","model":"gemini-4-neon-high","label":"cli/gemini gemini-4-neon-high","complete":true},"phase":"merged","agent_host":"testbox","issue":"example/project#502","issue_number":502,"issue_source":"issue","repository":"example/project","pr":"502","merge":"0000000000000000000000000000000000000502","launched_at":"2026-11-24T10:00:00Z","reassignment_reason":null,"in_sample":true}
]}
ABP_JSON
expect "wave ab-pairs exports blinded pairs through the shim (--from-json)" 0 "^WAVE AB-PAIRS: exported 1 pair(s)" -- \
  env PATH="$K/bin-abp:$PATH" SHIP_PR_API_ATTEMPTS=1 SHIP_PR_API_BACKOFF=0 "${FWK[@]}" wave ab-pairs --from-json "$K/ab-input.json" --out "$K/abp-out" --key "$K/abp-key.json" --seed 42
if [ -f "$K/abp-out/manifest.json" ] && [ -f "$K/abp-key.json" ] &&
   ! grep -qiE 'gpt|gemini|sol|neon' "$K/abp-out/P01/A-task.md" &&
   grep -qF 'keep [agent].' "$K/abp-out/P01/A-task.md" &&
   grep -q '+sol = 1' "$K/abp-out/P01/A.diff"; then
  ok "...with scrubbed task text, intact diff, manifest and separated key"
else
  ko "wave ab-pairs export check failed"
fi
expect "wave ab judge refuses a judge family it does not know" 2 "wave ab judge: name the judge's family first" -- \
  "${FWK[@]}" wave ab judge bogus --pairs "$K/abp-out"
cat > "$K/bin-abp/codex" <<'ABJ_CODEX'
#!/usr/bin/env bash
while [ "$#" -gt 0 ] && [ "$1" != "-o" ]; do shift; done
printf '{"pair":"P01","prefer":"tie","margin":"slight","why":"x"}\n' > "$2"
ABJ_CODEX
chmod +x "$K/bin-abp/codex"
expect "wave ab judge runs a codex judge over the exported pairs through the shim" 0 "^WAVE AB JUDGE codex P01: judged" -- \
  env PATH="$K/bin-abp:$PATH" "${FWK[@]}" wave ab judge codex --pairs "$K/abp-out" --out "$K/abj" --checkout "$K" --model m-1
grep -q '"prefer": "tie"' "$K/abj/codex/P01/verdict.json" && ok "...writing the pair's verdict outside the pairs" ||
  ko "wave ab judge wrote no verdict: $(ls -la "$K/abj/codex/P01" 2>&1)"
expect "wave audit-critiques runs on a zero-D3 wave and prints READY: no" 0 "READY: no" -- \
  "${FWK[@]}" wave audit-critiques "$K/wave.json" --table "$K/critique-ledger.json"
expect "wave audit-critiques refuses unknown --judge family" 2 "--judge must be one of" -- \
  "${FWK[@]}" wave audit-critiques "$K/wave.json" --judge bogus
setup_step "could not restore the project's master (setup)" git -C "$K/pusher" push -q -f origin "$pbase:refs/heads/master"
setup_step "could not restore the project's origin/master (setup)" git -C "$proj" update-ref refs/remotes/origin/master "$pbase"
# #1290: a launch that loses the coordinator lease at launch's initial gate proves pre-start and
# releases its host's queue hold so the next tick can launch on that host; a loss after a worker
# started, or with the start/reservation state uncertain, keeps the hold.
for t in t90 t91 t92 t93 t94 t95; do printf '# Task @@T@@\n' > "$K/tasks/$t.md"; done
mkdir -p "$K/bin-lease"
real_gh=$(command -v gh)
real_git=$(command -v git)
cat > "$K/bin-lease/gh" <<LEASE_GH
#!/usr/bin/env bash
if [ -n "\${STEAL_ON_PR_LIST:-}" ] && [ -e "\$STEAL_ON_PR_LIST" ] && [ "\$1 \$2" = "pr list" ]; then
  rm -f "\$STEAL_ON_PR_LIST"
  FLEET_COORDINATOR=other-session "$FW" claim --take --repos example/project >/dev/null 2>&1 || true
fi
if [ -n "\${STEAL_AFTER_START_WORKER:-}" ] && [ -e "\$STEAL_AFTER_START_WORKER" ] &&
   [ "\$1" = api ] && [ "\$4" = "repos/example/project/commits/$pbase" ] &&
   [ -f "$ISSUE_WAVE_STATE/workers/\${STEAL_WORKER_NAME}/meta" ]; then
  rm -f "\$STEAL_AFTER_START_WORKER"
  FLEET_COORDINATOR=other-session "$FW" claim --take --repos example/project >/dev/null 2>&1 || true
fi
exec "$real_gh" "\$@"
LEASE_GH
cat > "$K/bin-lease/git" <<LEASE_GIT
#!/usr/bin/env bash
if [ -n "\${STEAL_ON_REVALIDATION:-}" ] && [ -e "\$STEAL_ON_REVALIDATION" ]; then
  case " \$* " in
    *" rev-parse --abbrev-ref HEAD "*)
      if FLEET_BOXES="testbox other" "$FW" execution list 2>/dev/null | jq -e --arg id "\$STEAL_REQ_ID" '.[] | select(.request_id == \$id and .state == "launching")' >/dev/null 2>&1; then
        rm -f "\$STEAL_ON_REVALIDATION"
        FLEET_COORDINATOR=other-session "$FW" claim --take --repos example/project >/dev/null 2>&1 || true
        exit 1
      fi
      ;;
  esac
fi
exec "$real_git" "\$@"
LEASE_GIT
chmod +x "$K/bin-lease/gh" "$K/bin-lease/git"
export SHIM_GH_PR_LIST="$K/prs.json"; echo '[]' > "$SHIM_GH_PR_LIST"
# 1. Pre-start lease loss at launch's initial gate releases the hold; next tick launches on testbox.
setup_step "could not prepare t90 (setup)" "${FWK[@]}" wave prep "$K/wave.json" t90 --base master --profile sol
jq -n '{capacity:{testbox:1}, tasks:[{task:"t90", profile:"sol", host:"testbox"}, {task:"t91", profile:"sol", host:"testbox"}]}' > "$K/queue.json"
: > "$K/steal-prestart"
expect "lease lost at launch's initial gate stops the driver and releases its host hold" 1 \
  "^DRIVE STOPPED wkv: coordinator lease lost (wave launch exit 6)$" -- \
  env PATH="$K/bin-lease:$K/bin:$PATH" STEAL_ON_PR_LIST="$K/steal-prestart" REVIEW_STDIN="$K/review-stdin" \
  SHIM_GH_PR_VIEW="$K/pr-view.json" FLEET_BOXES="testbox other" "$FW" wave drive "$K/wave.json" --once
[ ! -e "$K/steal-prestart" ] && [ ! -e "$cli_proj-worktrees/wk-90" ] &&
  [ -z "$("${FWK[@]}" execution list | jq -r '.[] | select(.request_id == "wkv-t90-testbox-iterate") | .request_id')" ] &&
  ok "...the lease was lost before any worktree, reservation or spawn" || ko "pre-start witness did not fire cleanly: $out"
[ "$(jq -rs '[.[] | select(.task == "t90" and .turn == -1)] | last | "\(.status) \(.holds // "none") \(.launch_id // "none")"' "$K/logs/drive.jsonl")" = "lease-lost none wkv-t90-1" ] &&
  ok "...and the ledger released the slot hold with launch_id wkv-t90-1" || ko "t90 ledger: $(grep '"t90"' "$K/logs/drive.jsonl")"
setup_step "could not reclaim coordinator lease after pre-start loss (setup)" "$FW" claim --take --repos example/project
jq -n '{capacity:{testbox:1}, tasks:[{task:"t91", profile:"sol", host:"testbox"}]}' > "$K/queue.json"
expect "...so the next tick launches on testbox even while t90 stays pending" 0 \
  "^DRIVE t91 launch: launch answered: WAVE LAUNCH t91: launched testbox/wk-91 " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
setup_step "could not drop t91 (setup)" "${FWK[@]}" board set wkv t91 state=dropped
settle wk-91
fixture_done wkv-t91-testbox-iterate
setup_step "could not drop t90 (setup)" "${FWK[@]}" board set wkv t90 state=dropped
# 2. Post-start lease loss after the worker started keeps the host hold.
printf -- '- @@LEG@@: @@LEG_ID@@\n' > "$K/leg.md"
printf '## Legs\n@@LEGLINES@@\n' > "$K/legs.md"
jq --arg co "$cli_proj" '.legs = {other:{checkout:$co, suffix:"leg", purpose:"standing leg for @@T@@"}}' "$K/wave.json" > "$K/wave-leg.json" && mv "$K/wave-leg.json" "$K/wave.json"
setup_step "could not prepare t92 with a leg (setup)" "${FWK[@]}" wave prep "$K/wave.json" t92 --base master --profile sol --legs other
jq -n '{capacity:{testbox:1}, tasks:[{task:"t92", profile:"sol", host:"testbox", legs:["other"]}, {task:"t93", profile:"sol", host:"testbox"}]}' > "$K/queue.json"
: > "$K/steal-poststart"
expect "lease lost after a worker started stops the driver without releasing its hold" 1 \
  "^DRIVE STOPPED wkv: coordinator lease lost (wave launch exit 6)$" -- \
  env PATH="$K/bin-lease:$K/bin:$PATH" STEAL_AFTER_START_WORKER="$K/steal-poststart" STEAL_WORKER_NAME="wk-92" \
  REVIEW_STDIN="$K/review-stdin" SHIM_GH_PR_VIEW="$K/pr-view.json" FLEET_BOXES="testbox other" "$FW" wave drive "$K/wave.json" --once
[ ! -e "$K/steal-poststart" ] && [ -f "$ISSUE_WAVE_STATE/workers/wk-92/meta" ] &&
  jq -e '.done[-1] == "launched testbox/wk-92"' "$K/prep/t92.json" >/dev/null 2>&1 &&
  [ "$(jq -rs '[.[] | select(.task == "t92" and .turn == -1)] | last | "\(.status) \(.holds // "none")"' "$K/logs/drive.jsonl")" = "launching testbox" ] &&
  ok "...the worker started and the ledger keeps holding testbox" || ko "post-start state: $(grep '"t92"' "$K/logs/drive.jsonl")"
setup_step "could not reclaim coordinator lease after post-start loss (setup)" "$FW" claim --take --repos example/project
expect "...so the next tick raises attention and refuses to launch t93 on testbox" 0 \
  "^DRIVE ATTENTION t92 launch: a launch of the task was begun and its end was not recorded" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ -z "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t93") | .task')" ] &&
  ok "...t93 did not launch while t92 holds testbox" || ko "t93 launched despite post-start hold: $out"
setup_step "could not drop t92 (setup)" "${FWK[@]}" board set wkv t92 state=dropped
settle wk-92
fixture_done wkv-t92-testbox-iterate
# 3. Post-reservation lease loss (outcome=reserved: standing reservation dispatched, conclusion loses lease) keeps the hold.
setup_step "could not prepare t94 (setup)" "${FWK[@]}" wave prep "$K/wave.json" t94 --base master --profile sol
jq -n '{capacity:{testbox:1}, tasks:[{task:"t94", profile:"sol", host:"testbox"}, {task:"t95", profile:"sol", host:"testbox"}]}' > "$K/queue.json"
: > "$K/steal-reserved"
expect "lease lost after standing reservation without proven pre-start keeps the hold" 1 \
  "^DRIVE STOPPED wkv: coordinator lease lost (wave launch exit 6)$" -- \
  env PATH="$K/bin-lease:$K/bin:$PATH" STEAL_ON_REVALIDATION="$K/steal-reserved" STEAL_REQ_ID="wkv-t94-testbox-iterate" \
  REVIEW_STDIN="$K/review-stdin" SHIM_GH_PR_VIEW="$K/pr-view.json" FLEET_BOXES="testbox other" "$FW" wave drive "$K/wave.json" --once
[ ! -e "$K/steal-reserved" ] &&
  [ "$(jq -rs '[.[] | select(.task == "t94" and .turn == -1)] | last | "\(.status) \(.holds // "none")"' "$K/logs/drive.jsonl")" = "launching testbox" ] &&
  ok "...the standing reservation was taken and the ledger keeps holding testbox" || ko "post-reservation state: $(grep '"t94"' "$K/logs/drive.jsonl")"
setup_step "could not reclaim coordinator lease after post-reservation loss (setup)" "$FW" claim --take --repos example/project
expect "...so the next tick keeps the hold and refuses to launch t95 on testbox" 0 \
  "^DRIVE ATTENTION t94 launch: a launch of the task was begun and its end was not recorded" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ -z "$("${FWK[@]}" board show wkv --json | jq -r '.tasks[] | select(.task == "t95") | .task')" ] &&
  ok "...t95 did not launch while t94 holds testbox" || ko "t95 launched despite post-reservation hold: $out"
setup_step "could not drop t94 (setup)" "${FWK[@]}" board set wkv t94 state=dropped
fixture_done wkv-t94-testbox-iterate
# #1410: wave deliver (driver-owned deferred delivery) end to end:
# 1) Normal deferred delivery (--after-execution holds until concluded, then delivers via guarded unstick).
# 2) Registry rebind on --for-request supersedes stale delivery without touching the worker.
# 3) Worker EXECUTION_REBIND turn landing between queueing and delivery supersedes stale delivery and
#    surfaces in wave heartbeat as `HEARTBEAT attention <task> deliver: ...`.
printf '# Task @@T@@\n' > "$K/tasks/t96.md"
printf 'NEEDS_DESIGN waiting on blocker\n' > "$K/say"
jq -n '{capacity:{testbox:1}, tasks:[{task:"t96", profile:"sol", host:"testbox"}]}' > "$K/queue.json"
expect "wave drive launches t96 for deferred delivery tests" 0 "^DRIVE t96 launch: launch answered: WAVE LAUNCH t96: launched testbox/wk-96 " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
within wk-96 "$FW" attach testbox wk-96 --interval 1 >/dev/null 2>&1
expect "t96 turn 0 goes to attention so the coordinator owns its parked basis" 0 \
  "^DRIVE ATTENTION t96 turn 0 session=[^ :][^ :]*: no marker this driver answers; the last line starts 'NEEDS_DESIGN'" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
jq -n --arg sha "$pbase" '{request_id:"wkv-blocker-1", wave:"wkv", worker:"coordinator", transport:"coordinator", purpose:"blocking leg",
  agent_host:"testbox", execution_host:"other", repository:"example/project", kind:"correctness", requested_revision:$sha}' > "$K/blocker-1.json"
setup_step "could not reserve blocker-1 (setup)" env FLEET_BOX_CORRECTNESS_SLOTS="testbox=2 other=2" "${FWK[@]}" execution run "$K/blocker-1.json"
jq -n --arg sha "$pbase" '{request_id:"wkv-t96-other-1", wave:"wkv", worker:"wk-96", transport:"cli", purpose:"t96 leg",
  agent_host:"testbox", execution_host:"other", repository:"example/project", kind:"correctness", requested_revision:$sha}' > "$K/t96-leg.json"
setup_step "could not reserve t96-other-1 (setup)" env FLEET_BOX_CORRECTNESS_SLOTS="testbox=2 other=2" "${FWK[@]}" execution run "$K/t96-leg.json"
printf 'EXECUTION_ASSIGNED wkv-t96-other-1\nrevision: %s\n' "$pbase" > "$K/deliver-msg.md"
expect "wave deliver queues a deferred reply pinned to turn 0 and request revision" 0 \
  "^WAVE DELIVER t96: queued t96-1 (after-execution=wkv-blocker-1; basis worker=testbox/wk-96 " -- \
  "${FWD[@]}" wave deliver "$K/wave.json" t96 --turn 0 --message "$K/deliver-msg.md" --after-execution wkv-blocker-1 --for-request "wkv-t96-other-1=$pbase"
expect "wave deliver --list shows the pending delivery" 0 \
  "^WAVE DELIVER t96-1 task=t96 status=pending worker=testbox/wk-96 " -- \
  "${FWD[@]}" wave deliver "$K/wave.json" --list --task t96
expect "while blocker-1 is active, wave drive does not deliver" 0 "^$" -- "${FWD[@]}" wave drive "$K/wave.json" --once
# Rebind wkv-t96-other-1 in the registry before blocker-1 concludes -> stale delivery t96-1 is superseded!
jq -n --arg sha "$moved" '{request_id:"wkv-t96-other-1", evidence:"rebased onto moved", rebound_revision:$sha}' > "$K/t96-rebind.json"
setup_step "could not rebind wkv-t96-other-1 (setup)" "${FWK[@]}" execution rebind "$K/t96-rebind.json"
fixture_done wkv-blocker-1
msgs_before_rb=$(ls "$ISSUE_WAVE_STATE/workers/wk-96/messages" 2>/dev/null | wc -l | tr -d ' ')
expect "registry rebind between queueing and delivery supersedes the stale message" 0 \
  "^DRIVE ATTENTION t96 deliver session=[^ :][^ :]*: deferred delivery t96-1 superseded: request wkv-t96-other-1 bound commit changed" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ "$(ls "$ISSUE_WAVE_STATE/workers/wk-96/messages" 2>/dev/null | wc -l | tr -d ' ')" = "$msgs_before_rb" ] &&
  ok "...stale message never reached wk-96" || ko "superseded delivery reached wk-96"
expect "wave heartbeat renders deferred delivery attention with turn label 'deliver'" 0 \
  "^HEARTBEAT attention t96 deliver session=[^ :][^ :]*: deferred delivery t96-1 superseded:" -- \
  "${FWK[@]}" wave heartbeat "$K/wave.json" --sleep 0
# Now queue a fresh delivery t96-2 on the rebound SHA with --when-ready, mark ready, and verify normal delivery!
printf 'EXECUTION_ASSIGNED wkv-t96-other-1\nrevision: %s\n' "$moved" > "$K/deliver-msg-b.md"
printf 'EXECUTION_REBIND wkv-t96-other-1 %s\n' "$moved" > "$K/say"
expect "wave deliver queues fresh delivery t96-2 pinned to the rebound SHA" 0 \
  "^WAVE DELIVER t96: queued t96-2 (when-ready; basis worker=testbox/wk-96 " -- \
  "${FWD[@]}" wave deliver "$K/wave.json" t96 --turn 0 --message "$K/deliver-msg-b.md" --when-ready --for-request "wkv-t96-other-1=$moved"
expect "without --ready, t96-2 stays pending" 0 "^$" -- "${FWD[@]}" wave drive "$K/wave.json" --once
expect "wave deliver --ready marks t96-2 ready" 0 "^WAVE DELIVER t96: marked ready t96-2 " -- \
  "${FWD[@]}" wave deliver "$K/wave.json" --ready t96-2
expect "once ready, wave drive delivers t96-2 via guarded unstick" 0 \
  "^DRIVE t96 deliver: deliver answered: delivered t96-2 " -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
within wk-96 "$FW" attach testbox wk-96 --interval 1 >/dev/null 2>&1
# Turn 1 emitted EXECUTION_REBIND; let wave drive read it to attention, then queue t96-3, advance wk-96
# to turn 2 with another EXECUTION_REBIND, and prove t96-3 is superseded on turn advancement!
expect "wk-96 turn 1 EXECUTION_REBIND reaches attention" 0 \
  "^DRIVE ATTENTION t96 turn 1 session=[^ :][^ :]*: no marker this driver answers; the last line starts 'EXECUTION_REBIND'" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
expect "wave deliver queues t96-3 on turn 1" 0 "^WAVE DELIVER t96: queued t96-3 " -- \
  "${FWD[@]}" wave deliver "$K/wave.json" t96 --turn 1 --message "$K/deliver-msg-b.md" --when-ready
printf 'continue\n' > "$K/manual-resume.md"
setup_step "could not resume wk-96 for turn 2 (setup)" "$FW" unstick testbox wk-96 --message "$K/manual-resume.md"
within wk-96 "$FW" attach testbox wk-96 --interval 1 >/dev/null 2>&1
setup_step "could not mark t96-3 ready (setup)" "${FWD[@]}" wave deliver "$K/wave.json" --ready t96-3
msgs_before_t2=$(ls "$ISSUE_WAVE_STATE/workers/wk-96/messages" 2>/dev/null | wc -l | tr -d ' ')
expect "a newer EXECUTION_REBIND turn supersedes queued delivery t96-3 before sending" 0 \
  "^DRIVE ATTENTION t96 deliver session=[^ :][^ :]*: deferred delivery t96-3 superseded: newer driver record landed since queueing (turn 2 turn attention:" -- \
  "${FWD[@]}" wave drive "$K/wave.json" --once
[ "$(ls "$ISSUE_WAVE_STATE/workers/wk-96/messages" 2>/dev/null | wc -l | tr -d ' ')" = "$msgs_before_t2" ] &&
  ok "...t96-3 was not delivered past turn 2's EXECUTION_REBIND" || ko "t96-3 reached wk-96 past turn 2"
# Cancel test on turn 2.
expect "wave deliver queues t96-4 on turn 2" 0 "^WAVE DELIVER t96: queued t96-4 " -- \
  "${FWD[@]}" wave deliver "$K/wave.json" t96 --turn 2 --message "$K/deliver-msg-b.md" --when-ready
expect "wave deliver --cancel cancels pending t96-4" 0 "^WAVE DELIVER t96: cancelled t96-4$" -- \
  "${FWD[@]}" wave deliver "$K/wave.json" --cancel t96-4
setup_step "could not drop t96 (setup)" "${FWK[@]}" board set wkv t96 state=dropped
"$FW" close testbox wk-96 >/dev/null 2>&1
fixture_done wkv-t96-other-1
fixture_done wkv-t96-testbox-iterate
rm -f "$K/queue.json"
rm -rf "$TMP/dispatcher/issue-wave/templates"
unset SHIM_CODEX_SAY SHIM_GH_PR_LIST
}

section "usage" && {
need_lease
need_worker w1
expect "no command prints usage, exit 2" 2 "Usage:" -- "$FW"
expect "bad worker name refuses" 2 "name must be" -- "$FW" launch testbox "bad name" --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
expect "dot names refuse" 2 "name must be" -- "$FW" launch testbox .. --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
expect "a dot-prefixed name refuses (ls could not see it)" 2 "not start with a dot" -- "$FW" launch testbox .triage --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
expect "unstick validates the name before writing anything" 2 "unstick: name must be" -- "$FW" unstick testbox ../escape --message "$TMP/msg.md"
expect "status validates the name" 2 "status: name must be" -- "$FW" status testbox "a b"
expect "close validates the name" 2 "close: name must be" -- "$FW" close testbox ../escape
expect "close takes no options" 2 "close: unknown option" -- "$FW" close testbox w1 --kill
expect "launch refuses a feeder wait that is not a positive number" 2 "launch: FLEET_FEEDER_WAIT must be a positive number" -- env FLEET_FEEDER_WAIT=0 "$FW" launch testbox fw0 --target-repo example/project --kind claude --brief "$brief" --cwd "$proj"
expect "...and so does unstick" 2 "unstick: FLEET_FEEDER_WAIT must be a positive number" -- env FLEET_FEEDER_WAIT=1s "$FW" unstick testbox w1 --message "$TMP/msg.md"
# Refused for the lease, a command that could not read the worker's record still shows why (ludics#1528).
for verb in close "unstick --message $TMP/msg.md"; do
  read -r verb more <<<"$verb"
  # shellcheck disable=SC2086  # an option and its value, or nothing
  env FLEET_COORDINATOR=other-session FLEET_BOXES="testbox other" "$FW" "$verb" other w1 $more > "$TMP/lost-out" 2> "$TMP/ssh-reason"; rc=$?
  [ "$rc" = 1 ] && grep -q " REFUSED other/w1: you hold no coordinator lease" "$TMP/lost-out" &&
    [ "$(cat "$TMP/ssh-reason")" = "ssh: connect to host other port 22: Operation timed out" ] &&
    ok "$verb of a worker on a box that does not answer, with no lease, shows ssh's reason" || ko "$verb (rc=$rc): $(cat "$TMP/lost-out" "$TMP/ssh-reason")"
done
expect "close is fenced by the lease" 1 "CLOSE REFUSED testbox/w1: you hold no coordinator lease" -- env FLEET_COORDINATOR=other-session "$FW" close testbox w1
expect "without FLEET_LOCAL_BOX an unrecognized host is local only to 'local'" 0 "EXITED(0) local/w1" -- env -u FLEET_LOCAL_BOX "$FW" status local w1
out=$(env -u FLEET_LOCAL_BOX FLEET_BOXES=testbox "$FW" status testbox w1 2>&1); rc=$?
[ "$rc" -eq 4 ] && grep -q "UNREACHABLE testbox" <<<"$out" && ok "...and a named box that is not this host goes over ssh (unreachable here)" || ko "named box without local mapping: rc=$rc $out"
me=$(hostname -s | tr 'A-Z' 'a-z')
expect "FLEET_HOSTNAME_MAP maps this host to a fleet name (glob, first match wins)" 0 "EXITED(0) testbox/w1" -- env -u FLEET_LOCAL_BOX FLEET_HOSTNAME_MAP="nomatch*=other ${me%?}*=testbox *=wrong" "$FW" status testbox w1
expect "...and a map that does not match leaves the host unnamed" 4 "UNREACHABLE testbox" -- env -u FLEET_LOCAL_BOX FLEET_BOXES=testbox FLEET_HOSTNAME_MAP="nomatch*=testbox" "$FW" status testbox w1
mkdir "$TMP/glob-cwd"; touch "$TMP/glob-cwd/cache=testbox"
expect "hostname-map tokens do not expand as filenames in the launcher's cwd" 0 "EXITED(0) testbox/w1" -- \
  bash -c 'cd "$1" && exec env -u FLEET_LOCAL_BOX FLEET_HOSTNAME_MAP="*=testbox" "$2" status testbox w1' _ "$TMP/glob-cwd" "$FW"
expect "attach rejects a zero interval" 2 "positive number of seconds" -- within w1 "$FW" attach testbox w1 --interval 0
expect "attach rejects a non-numeric interval" 2 "positive number of seconds" -- within w1 "$FW" attach testbox w1 --interval fast
expect "missing brief refuses" 2 "readable file" -- "$FW" launch testbox nb --target-repo example/project --kind claude --brief "$TMP/none.md" --cwd "$proj"
( cd "$TMP" && "$FW" launch testbox rel --target-repo example/project --kind claude --brief "$brief" --cwd "pro j" >/dev/null ) && settle rel
grep -q "^cwd=$proj\$" "$ISSUE_WAVE_STATE/workers/rel/meta" && ok "a relative --cwd is recorded as its absolute path" || ko "relative cwd recorded: $(grep '^cwd=' "$ISSUE_WAVE_STATE/workers/rel/meta")"
expect "a path with a newline refuses" 2 "must not contain newlines" -- "$FW" launch testbox nl --target-repo example/project --kind claude --brief "$brief" --cwd "$(printf '%s\nx' "$proj")"
# Every verb but the slot probe runs in Python, through the checkout's scripts/py: a copy of the
# script away from its checkout has none, and says so (exit 2, the environment is wrong) instead of
# leaving it to exec's own error.
mkdir -p "$TMP/stray/issue-wave/scripts" && cp "$FW" "$TMP/stray/issue-wave/scripts/fleet-worker.sh"
expect "a copy of the script away from its checkout names the missing scripts/py, exit 2" 2 \
  "^fleet-worker.sh: no .*/stray/scripts/py: run this script from its skills checkout" -- \
  bash "$TMP/stray/issue-wave/scripts/fleet-worker.sh" status testbox w1
}

section "section call listing" && {
expect "listing finds direct calls" 0 "^unstick$" -- /bin/bash "$0" --sections-calling launch
expect "listing finds helper callers" 0 "^base gate$" -- /bin/bash "$0" --sections-calling attach
expect "listing finds wrapped execution calls" 0 "^execution revisions resolve$" -- /bin/bash "$0" --sections-calling execution rebind
expect "listing refuses an unrecognised verb" 1 "no recognised call" -- /bin/bash "$0" --sections-calling no-such-verb
expect "listing requires a verb" 2 "usage:" -- /bin/bash "$0" --sections-calling
# No silent setup step (#1100): the guard, and its boundary, are the script's, which preflight runs
# too, before a push.
silent=$("$HERE/../../scripts/check-silent-setup.sh" "$0" 2>&1) &&
  ok "no silent setup step: a fixture step goes through setup_step" || ko "silent setup step(s): $silent"
}

section "shard selection" && {
# ludics#974: CI runs this suite as a matrix of `--shard I/N` rows. The parts of one cut list must
# be every section once, in order, none empty -- read here from the suite's own --list, the names a
# run with those arguments would run -- and every cut list that could drop a section or run an
# empty part is refused before anything runs. The cut lists are spelled from SECTIONS, not from a
# workflow's, so a new or renamed section cannot leave this section asserting stale names.
shard_list() { env -u TEST_FLEET_WORKER_WATCH FLEET_WORKER_TEST_CUTS="$1" "$BASH" "$HERE/test-fleet-worker.sh" --list --shard "$2"; }
all=$(env -u TEST_FLEET_WORKER_WATCH "$BASH" "$HERE/test-fleet-worker.sh" --list)
[ "$(printf '%s\n' "$all" | wc -l | tr -d ' ')" -eq "${#SECTIONS[@]}" ] &&
  ok "--list with no selection names every section" || ko "--list named: $all"
last=$((${#SECTIONS[@]} - 1))
for cuts in "${SECTIONS[1]}" "${SECTIONS[7]}|${SECTIONS[14]}" "${SECTIONS[$last]}"; do
  IFS='|' read -r -a cut_names <<<"$cuts"
  n=$((${#cut_names[@]} + 1)) joined="" empty=0
  for ((p = 0; p < n; p++)); do
    part=$(shard_list "$cuts" "$p/$n" 2>&1) || { empty=1; joined+="[part $p refused: $part]"$'\n'; continue; }
    [ -n "$part" ] || empty=1
    joined+="$part"$'\n'
  done
  [ "$empty" -eq 0 ] && [ "$joined" = "$all"$'\n' ] &&
    ok "the $n parts cut at $(printf '%q' "$cuts") are every section once, in order, none empty" ||
    ko "the $n parts cut at $(printf '%q' "$cuts") are not the section list -- $joined"
done
expect "a part count that does not match the cut list (a matrix that lost a row) is refused" 1 \
  "FAIL: --shard: 3 parts need 2 cut(s) in FLEET_WORKER_TEST_CUTS, which names 1" -- shard_list "${SECTIONS[7]}" 0/3
expect "...and so is a cut list with no matrix behind it" 1 "1 parts need 0 cut(s)" -- shard_list "${SECTIONS[7]}" 0/1
expect "a cut that is not a section's exact name (a renamed section) is refused" 1 "is not a section's exact name" -- \
  shard_list "${SECTIONS[7]%?}" 0/2
expect "a cut at the first section (an empty first part) is refused" 1 "leaves an empty part" -- shard_list "${SECTIONS[0]}" 0/2
expect "a repeated cut (an empty part between) is refused" 1 "leaves an empty part" -- shard_list "${SECTIONS[7]}|${SECTIONS[7]}" 1/3
expect "cuts out of section order are refused" 1 "leaves an empty part" -- shard_list "${SECTIONS[14]}|${SECTIONS[7]}" 0/3
expect "a part past the last is refused" 1 "part 2 of 2 does not exist" -- shard_list "${SECTIONS[7]}" 2/2
expect "a part that is not I/N is refused" 1 "want I/N" -- shard_list "${SECTIONS[7]}" 1/2/3
expect "...nor a bare number" 1 "want I/N" -- shard_list "${SECTIONS[7]}" 1
expect "--shard with section arguments is refused" 1 "takes no section arguments" -- \
  env -u TEST_FLEET_WORKER_WATCH FLEET_WORKER_TEST_CUTS="${SECTIONS[7]}" "$BASH" "$HERE/test-fleet-worker.sh" --list --shard 0/2 usage
expect "--shard with nothing after it is refused" 1 "want I/N after it" -- \
  env -u TEST_FLEET_WORKER_WATCH "$BASH" "$HERE/test-fleet-worker.sh" --shard
for bad in '' 0 -1 1+1; do
  expect "--jobs refuses $(printf '%q' "$bad")" 1 "needs a positive decimal integer" -- \
    "$BASH" "$HERE/test-fleet-worker.sh" --list --jobs "$bad"
done
expect "a repeated job count is refused" 1 "repeated --jobs" -- \
  "$BASH" "$HERE/test-fleet-worker.sh" --list --jobs 1 --jobs 2
expect "local jobs cannot change a CI shard" 1 "cannot combine with --jobs" -- \
  "$BASH" "$HERE/test-fleet-worker.sh" --list --shard 0/1 --jobs 2
expect "parallel selection still refuses a miss" 1 "no section matches" -- \
  "$BASH" "$HERE/test-fleet-worker.sh" --list --jobs 2 load absent-section
if want=$("$BASH" "$HERE/test-fleet-worker.sh" --list "execution leg") &&
    got=$("$BASH" "$HERE/test-fleet-worker.sh" --list --jobs 3 "leg (gate)" "execution leg") &&
    [ "$got" = "$want" ]; then
  ok "parallel listing keeps file order and de-duplicates overlapping selectors"
else ko "parallel listing changed the selection: ${got:-missing}"; fi
}

section "section leftover check" && {
# ludics#1384: section_left inspects every fixture host, not only testbox. Plant reservation
# leaks on `other` and a custom-roster host (`thirdbox`) inside "load" in a copy of this suite
# and run `load` followed by `section call listing`: the leaking section ("load") must fail
# naming both leaked records and their hosts, the run must exit 1, and the clean section after
# it must not be falsely blamed for the same leftovers.
lc="$TMP/leftover"; mir="$TMP/leftover/copy"
mkdir -p "$mir/issue-wave/scripts" "$mir/scripts" "$lc/tmp"
cp "$HERE/fleet-worker.sh" "$HERE/bg-run.sh" "$HERE/windows-driver.ps1" "$mir/issue-wave/scripts/"
[ ! -f "$HERE/fleet-execution.py" ] || cp "$HERE/fleet-execution.py" "$mir/issue-wave/scripts/"
cp "$HERE/../../scripts/py" "$HERE/../../scripts/check-silent-setup.sh" "$mir/scripts/"
copy_package "$mir/lib" || ko "could not copy the package into the mirror (setup)"
plant='need_lease; jq -n '\''{request_id:"leak-other", wave:"w", worker:"w", transport:"subagent", issue:"o/r#1384", purpose:"second-host leak control", agent_host:"testbox", execution_host:"other", repository:"o/r", requested_revision:"origin/main", kind:"correctness"}'\'' > "$TMP/leak-other.json"; setup_step "could not reserve second-host leak control (setup)" env FLEET_BOXES="testbox other" "$FW" execution reserve "$TMP/leak-other.json"; jq -n '\''{request_id:"leak-third", wave:"w", worker:"w", transport:"subagent", issue:"o/r#1384", purpose:"third-host leak control", agent_host:"testbox", execution_host:"thirdbox", repository:"o/r", requested_revision:"origin/main", kind:"correctness"}'\'' > "$TMP/leak-third.json"; setup_step "could not reserve third-host leak control (setup)" env FLEET_BOXES="testbox other thirdbox" "$FW" execution reserve "$TMP/leak-third.json"'
PLANT="$plant" awk '{ print } $0 == "section \"load\" && {" { print ENVIRON["PLANT"] }' "$HERE/test-fleet-worker.sh" \
  > "$mir/issue-wave/scripts/test-fleet-worker.sh"
if grep -qxF -- "$plant" "$mir/issue-wave/scripts/test-fleet-worker.sh"; then
  env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$lc/tmp" FLEET_WORKER_TEST_SECTION_TIMEOUT=off \
    "$BASH" "$mir/issue-wave/scripts/test-fleet-worker.sh" load "section call listing" > "$lc/out" 2>&1 </dev/null; rc=$?
  out=$(cat "$lc/out")
  if [ "$rc" -eq 1 ] &&
      grep -Fxq 'FAIL: section "load" left outstanding: leak-other on other (reserved), leak-third on thirdbox (reserved)' <<<"$out"; then
    ok "a reservation leaked on another fixture host (other or a custom-roster box) fails the leaking section by name, exit 1"
  else
    ko "non-testbox leak was not reported by the leaking section (rc=$rc) -- $out"
  fi
  if grep -qx -- '--- [0-9][0-9]*s: section call listing' <<<"$out" &&
      grep -qx -- '[0-9][0-9]* passed, 1 failed (2 of [0-9][0-9]* sections) in [0-9][0-9]*s' <<<"$out" &&
      ! grep -Fq 'FAIL: section "section call listing"' <<<"$out"; then
    ok "...and the clean section after it completes with no extra failures or re-blame"
  else
    ko "the clean follow-up section did not complete cleanly with 1 total failure -- $out"
  fi
  # The same leak in its own part must stay red even when the last part passes.
  env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$lc/tmp" FLEET_WORKER_TEST_SECTION_TIMEOUT=600 \
    "$BASH" "$mir/issue-wave/scripts/test-fleet-worker.sh" --jobs 4 load "section call listing" load > "$lc/parts" 2>&1 </dev/null; rc=$?
  if [ "$rc" -eq 1 ] && awk '
    /^=== fleet part 1\/2 \(exit 1\) ===$/ { part=1 }
    /^FAIL: section "load" left outstanding: leak-other on other/ && part==1 { leak=1 }
    / passed, 1 failed \(1 of / && leak { first=1 }
    /^=== fleet part 2\/2 \(exit 0\) ===$/ && first { part=2 }
    /^--- [0-9]+s: section call listing$/ && part==2 { clean=1 }
    / passed, 0 failed \(1 of / && clean { last=1 }
    END { exit !last }
  ' "$lc/parts"; then
    ok "parallel parts keep the named failure, whole logs and the clean finish"
  else ko "parallel parts lost the failure or the clean finish (rc=$rc) -- $(cat "$lc/parts")"; fi
else
  ko "could not plant the second-host leak in the copy of the suite (setup)"
fi
# A process the run leaves in its group is named in the watchdog's note, since the section that
# leaked it is over by then; the run's own status stands.
plant="sleep 3573 >/dev/null 2>&1 </dev/null & echo \$! > $(printf '%q' "$lc/left.pid")"
PLANT="$plant" awk '{ print } $0 == "section \"load\" && {" { print ENVIRON["PLANT"] }' "$HERE/test-fleet-worker.sh" \
  > "$mir/issue-wave/scripts/test-fleet-worker.sh"
if grep -qxF -- "$plant" "$mir/issue-wave/scripts/test-fleet-worker.sh"; then
  env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$lc/tmp" FLEET_WORKER_TEST_SECTION_TIMEOUT=600 \
    "$BASH" "$mir/issue-wave/scripts/test-fleet-worker.sh" load > "$lc/out" 2>&1 </dev/null; rc=$?
  left=$(cat "$lc/left.pid" 2>/dev/null)
  out=$(grep -A 1 '^note: the run left processes in its process group; .* (pid, elapsed time, command):$' "$lc/out")
  # Where ps has no -o (PROC_READING=kill) the note lists nothing, and stands alone.
  if [ "$rc" -eq 0 ] && [ -n "$left" ] && [ -n "$out" ] &&
      { [ "$PROC_READING" = kill ] || grep -qE "^  *$left  *[0-9:.-]+  *sleep 3573\$" <<<"$out"; }; then
    ok "the watchdog's leftover note names the process: pid, elapsed time and command, exit 0"
  else ko "the leftover note did not name the planted process ${left:-(none)} (rc=$rc) -- $(cat "$lc/out")"; fi
  if [ -n "$left" ] && ! proc_alive "$left"; then ok "...and the process it named was stopped"
  else ko "the planted leftover ${left:-(never ran)} outlived the run"; [ -z "$left" ] || kill -KILL "$left" 2>/dev/null; fi
else ko "could not plant the leftover process in the copy of the suite (setup)"; fi
}

section "section watchdog" && {
# ludics-lite#640: a section still running past FLEET_WORKER_TEST_SECTION_TIMEOUT fails the run by
# its name, and nothing of the run outlives it. The run under test is a copy of this suite, in a
# mirror of the checkout's layout (the dispatcher it copies sits beside it), with a stall planted
# at the top of "usage" in the #633 shape: a tmux server on the copy's socket, as a launch starts
# one (a daemon, outside the run's process group, so only a cleanup reaches it), then a `$(...)`
# whose pipe an orphan holds open -- a background `sleep` that ignores TERM. The shell blocked
# reading that pipe ignores TERM too (with an EXIT trap set, bash 3.2 retries the interrupted read),
# so only the KILL ends either, and the copy's own cleanup never runs: the supervisor's has to.
# Only "usage" runs under the short timeout, which also has to allow for setup and tmux startup.
# The copy runs with the PATH this suite found and a TMPDIR of its own, empty afterwards (its
# scratch tree and the watchdog's), and writes to a file: a stall the watchdog missed would hold a
# pipe, and this section would hang on it instead of failing.
expect "a section timeout that is not a number of seconds is refused before anything runs" 1 \
  "FLEET_WORKER_TEST_SECTION_TIMEOUT must be a number of seconds, 0, or off, got soon" -- \
  env -u TEST_FLEET_WORKER_WATCH FLEET_WORKER_TEST_SECTION_TIMEOUT=soon "$BASH" "$HERE/test-fleet-worker.sh" usage
wd="$TMP/watchdog"; mir="$TMP/watchdog/copy"
mkdir -p "$mir/issue-wave/scripts" "$mir/scripts" "$wd/tmp" "$wd/nops"
printf '#!/bin/sh\nexit 1\n' > "$wd/nops/ps" && chmod +x "$wd/nops/ps"
expect "a host whose ps cannot print fields is refused, not watched blind (every run would read as over)" 1 \
  "reads processes with ps -o, which this host's ps refuses" -- \
  env -u TEST_FLEET_WORKER_WATCH PATH="$wd/nops:$SUITE_PATH" "$BASH" "$HERE/test-fleet-worker.sh" usage
expect "parallel parts still require process supervision with the timer off" 1 \
  "reads processes with ps -o, which this host's ps refuses" -- \
  env -u TEST_FLEET_WORKER_WATCH PATH="$wd/nops:$SUITE_PATH" FLEET_WORKER_TEST_SECTION_TIMEOUT=off \
    "$BASH" "$HERE/test-fleet-worker.sh" --jobs 2 load "section call listing"
cp "$HERE/fleet-worker.sh" "$HERE/bg-run.sh" "$mir/issue-wave/scripts/"
[ ! -f "$HERE/fleet-execution.py" ] || cp "$HERE/fleet-execution.py" "$mir/issue-wave/scripts/"
cp "$HERE/../../scripts/py" "$mir/scripts/py"
copy_package "$mir/lib" || ko "could not copy the package into the mirror (setup)"
plant="echo \$\$ > $(printf '%q' "$wd/shell.pid"); tmux -L \"\$FLEET_TMUX_SOCKET\" new-session -d -s stall 'sleep 3571' && : > $(printf '%q' "$wd/had-socket"); held=\$(sh -c 'trap \"\" TERM; echo \$\$ > \"\$0\"; exec sleep 3571' $(printf '%q' "$wd/stall.pid") &)"
PLANT="$plant" awk '{ print } $0 == "section \"usage\" && {" { print ENVIRON["PLANT"] }' "$HERE/test-fleet-worker.sh" \
  > "$mir/issue-wave/scripts/test-fleet-worker.sh"
if grep -qxF -- "$plant" "$mir/issue-wave/scripts/test-fleet-worker.sh"; then
  env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$wd/tmp" FLEET_WORKER_TEST_SECTION_TIMEOUT=10 \
    "$BASH" "$mir/issue-wave/scripts/test-fleet-worker.sh" usage > "$wd/out" 2>&1 </dev/null; rc=$?
  out=$(cat "$wd/out")
  [ "$rc" -eq 1 ] && grep -qx 'FAIL: section "usage" still running after 10s (FLEET_WORKER_TEST_SECTION_TIMEOUT; raise it on a box this slow); the run'"'"'s process group was stopped' <<<"$out" &&
    ok "a section past FLEET_WORKER_TEST_SECTION_TIMEOUT fails the run by its name, exit 1" ||
    ko "the stalled section was not failed by name (rc=$rc) -- $out"
  stall=$(cat "$wd/stall.pid" 2>/dev/null) shell=$(cat "$wd/shell.pid" 2>/dev/null)
  if [ -n "$stall" ] && [ -n "$shell" ]; then
    # A settle, not a deadline: the stall sleeps for an hour unless the watchdog killed it.
    tries=0
    while proc_alive "$stall" && [ "$tries" -lt 20 ]; do sleep 0.1; tries=$((tries + 1)); done
    if proc_alive "$stall"; then
      ko "the TERM-ignoring stall (pid $stall) outlived the watchdog"; kill -KILL "$stall" 2>/dev/null
    else ok "...and the stall that ignored TERM did not outlive it"; fi
    if [ ! -e "$wd/had-socket" ]; then ko "the copy's tmux server never started, so nothing checks its removal"
    elif [ ! -e "${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)/fwtest-$shell" ]; then ok "...nor did the copy's tmux server"
    else ko "the stopped copy left its tmux socket fwtest-$shell"; fi
  else ko "the planted stall never ran, so nothing here checks the stop -- $out"; fi
  left=$(ls -A "$wd/tmp")
  [ -z "$left" ] && ok "...nor its scratch tree or the watchdog's" || ko "the stopped copy left in its TMPDIR: $left"
else ko "could not plant the stall in the copy of the suite (setup)"; fi
# A real section can outlast the stall's deadline on a busy runner. Check its elapsed time separately.
env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$wd/tmp" FLEET_WORKER_TEST_SECTION_TIMEOUT=600 \
  "$BASH" "$HERE/test-fleet-worker.sh" load > "$wd/out" 2>&1 </dev/null; rc=$?
[ "$rc" -eq 0 ] && grep -qx -- '--- [0-9][0-9]*s: load' "$wd/out" &&
  ok "a finished section printed its elapsed time" ||
  ko "expected load to finish and print its elapsed time (rc=$rc) -- $(cat "$wd/out")"
# ludics#925: a 0 exit counts only from the foot. A copy that says PASS and then leaves with
# `exit 0` inside "usage", or during the setup, fails, watched (the watchdog passes the child's own
# failure through) or not (the copy's cleanup trap). A watched child that leaves before that trap
# exists fails through the watchdog, which finds no foot mark.
for at in 'section "usage" && {' 'watch_now "the setup before the first section"' 'command -v jq >/dev/null 2>&1 || missing_tool jq'; do
  plant='echo "PASS: printed before the early exit"; exit 0'
  case "$at" in command*) plant="[ -z \"\${TEST_FLEET_WORKER_WATCH:-}\" ] || { $plant; }" ;; esac
  PLANT="$plant" AT="$at" awk '{ print } $0 == ENVIRON["AT"] { print ENVIRON["PLANT"] }' "$HERE/test-fleet-worker.sh" \
    > "$mir/issue-wave/scripts/test-fleet-worker.sh"
  if [ "$(grep -cxF -- "$plant" "$mir/issue-wave/scripts/test-fleet-worker.sh")" = 1 ]; then
    for timeout in 600 off; do
      case "$at" in command*) [ "$timeout" = 600 ] || continue ;; esac
      env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$wd/tmp" FLEET_WORKER_TEST_SECTION_TIMEOUT="$timeout" \
        "$BASH" "$mir/issue-wave/scripts/test-fleet-worker.sh" usage > "$wd/out" 2>&1 </dev/null; rc=$?
      out=$(cat "$wd/out")
      who=suite
      case "$at" in command*) who=run ;; esac
      [ "$rc" -eq 1 ] && grep -qx "FAIL: the $who exited 0 before its foot, so its sections did not all run" <<<"$out" &&
        ok "an exit 0 after '$at' fails the run (timeout $timeout), exit 1" ||
        ko "an exit 0 after '$at' was not failed (timeout $timeout, rc=$rc) -- $out"
    done
  else ko "could not plant the early exit after '$at' in the copy of the suite (setup)"; fi
done
# ...and one inside a section that runs in a subshell (ends_at_failure), which the suite outlives:
# the parent fails the section for its missing mark, at either status and where bash itself ends the
# subshell. The cuts select that section alone.
for plant in 'echo "PASS: printed before the early exit"; exit 0' 'echo "PASS: printed before the early exit"; exit 1' ': "$never_set_by_this_suite"'; do
  PLANT="$plant" awk '{ print } $0 == "( ends_at_failure" { print ENVIRON["PLANT"] }' "$HERE/test-fleet-worker.sh" \
    > "$mir/issue-wave/scripts/test-fleet-worker.sh"
  if [ "$(grep -cxF -- "$plant" "$mir/issue-wave/scripts/test-fleet-worker.sh")" = 1 ]; then
    env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$wd/tmp" FLEET_WORKER_TEST_SECTION_TIMEOUT=600 \
      FLEET_WORKER_TEST_CUTS='unstick|unstick (locks, ownership and retries)' \
      "$BASH" "$mir/issue-wave/scripts/test-fleet-worker.sh" --shard 1/3 > "$wd/out" 2>&1 </dev/null; rc=$?
    out=$(cat "$wd/out")
    [ "$rc" -eq 1 ] && grep -qx 'FAIL: section "unstick" left before its last case (exit [0-9]*), so its cases did not all run' <<<"$out" &&
      grep -q '^0 passed, 1 failed (1 of ' <<<"$out" &&
      ok "a subshell section cut short by '$plant' fails by its name, one failure, exit 1" ||
      ko "a subshell section cut short by '$plant' was not failed (rc=$rc) -- $out"
  else ko "could not plant '$plant' in the copy of the suite (setup)"; fi
done
left=$(ls -A "$wd/tmp")
[ -z "$left" ] && ok "...and the early exits left nothing in their TMPDIR" || ko "an early exit left in its TMPDIR: $left"
# A scratch directory that cannot be made stops the run, exit 1, and removes nothing: an unchecked
# mktemp left TMP empty, and the cleanup trap would have removed the directory the run started in.
mkdir -p "$wd/cwd" && : > "$wd/cwd/keep"
(cd "$wd/cwd" && env -u TEST_FLEET_WORKER_WATCH PATH="$SUITE_PATH" TMPDIR="$wd/absent" FLEET_WORKER_TEST_SECTION_TIMEOUT=off \
  "$BASH" "$HERE/test-fleet-worker.sh" usage > "$wd/out" 2>&1 </dev/null); rc=$?
[ "$rc" -eq 1 ] && [ -f "$wd/cwd/keep" ] && ok "a scratch tree that cannot be made stops the run, exit 1, and removes nothing" ||
  ko "a failed mktemp: rc=$rc, keep $( [ -f "$wd/cwd/keep" ] && echo survived || echo REMOVED) -- $(cat "$wd/out")"
# A host without tmux or jq skips the suite, except under GITHUB_ACTIONS=true, where a CI run that
# skipped would read green having run nothing. Run through the suite's entry, on a PATH that is the
# suite's own with that one tool left out (a directory of links to everything else on it).
for tool in tmux jq; do
  nt="$wd/no-$tool"
  mkdir -p "$nt"
  IFS=: read -r -a dirs <<<"$SUITE_PATH"
  for d in "${dirs[@]}"; do
    [ -d "$d" ] || continue
    for x in "$d"/*; do
      n=${x##*/}
      [ "$n" != "$tool" ] && [ -x "$x" ] && [ ! -e "$nt/$n" ] && ln -s "$x" "$nt/$n"
    done
  done
  for ci in true ""; do
    env -u TEST_FLEET_WORKER_WATCH PATH="$nt" GITHUB_ACTIONS="$ci" FLEET_WORKER_TEST_SECTION_TIMEOUT=off \
      "$BASH" "$HERE/test-fleet-worker.sh" usage > "$wd/out" 2>&1 </dev/null; rc=$?
    out=$(cat "$wd/out")
    if [ -n "$ci" ]; then
      [ "$rc" -eq 1 ] && [ "$out" = "FAIL: $tool not installed under GITHUB_ACTIONS=true: a CI run that skips here runs nothing and would read green" ] &&
        ok "no $tool under GITHUB_ACTIONS=true fails the run, exit 1" || ko "no $tool under CI: rc=$rc -- $out"
    else
      [ "$rc" -eq 0 ] && [ "$out" = "SKIP: $tool not installed" ] &&
        ok "...and outside CI it is still a SKIP, exit 0" || ko "no $tool outside CI: rc=$rc -- $out"
    fi
  done
done
}

section_left
echo
if [ "$NAMED" -eq 1 ]; then
  echo "$pass passed, $fail failed (${#SELECTED[@]} of ${#SECTIONS[@]} sections) in ${SECONDS}s"
else
  echo "$pass passed, $fail failed in ${SECONDS}s"
fi
SUITE_AT_FOOT=1
[ -z "${TEST_FLEET_WORKER_WATCH:-}" ] || : >"$TEST_FLEET_WORKER_WATCH/foot"
[ "$fail" -eq 0 ]
exit "$?"
}

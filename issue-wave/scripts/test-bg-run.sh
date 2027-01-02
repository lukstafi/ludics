#!/usr/bin/env bash
# Exercises bg-run.sh with real background processes in a scratch directory -- no network, no
# harness. The command under test is always a small `sh -c` fixture, and every wait runs with a
# 1 s poll (BG_RUN_POLL=1) so the suite takes seconds rather than the production cadence.
#
# What it pins:
#   - a finished run reads rc=<its exit status> with exit 0, whatever that status is, and the
#     background `start` itself exits with it too, its directory left holding new's `.made`, cpid,
#     log, pid and rc; its command sees BG_RUN_DIR naming that directory, whose cpid is the
#     command's own pid (ludics#1063);
#     a wait whose first read finds the rc already there says `(finished earlier, at <time>)` after
#     it, and one that saw the run live does not (ludics-lite#816);
#   - `new` allocates: it creates the parent and prints <parent>/run-<N>, holding only its `.made`
#     claim and `.new` token, one past the highest run-<N> there (other names not counted); two
#     `new`s racing for the same N each get a directory of their own, also under a `mkdir` that
#     reports an existing directory made, as uutils's can (#921), and a copy whose claim is neither
#     an exclusive mkdir nor an exclusive `.made` is the control that hands both the same one; a
#     stress case races two `new`s through the real `mkdir`, gated to leave together, for
#     BG_RUN_STRESS_ROUNDS rounds (default 200), and no round may hand both one directory (it bites
#     only where `mkdir` is not exclusive: on uutils, Ubuntu's coreutils since 25.10, so CI's
#     ubuntu-26.04 job); a parent it cannot write in, or that is a file, is an error, not an
#     endless search; a wait on a `new` directory before `start` reads STARTING, and `start`
#     there runs and reads rc;
#   - race 1: a task killed before its command returned (so no rc is ever written) reads DIED,
#     promptly, rather than RUNNING until the window is spent -- with RUNNING as the control
#     while it was alive;
#   - race 2: output that quotes `rc=`, DIED or REFUSED cannot settle a wait, because the status is
#     a file the command's output does not reach: the wait reads RUNNING while that output sits
#     in the log, and then the real status;
#   - race 3: a wait that runs before the pid is published reads STARTING, never DIED -- on an
#     absent directory and on an empty one -- gives up on it after the start grace rather than
#     the whole window, and a wait already polling when `start` runs picks the run up;
#   - a wrapper killed alone while its command runs on reads RUNNING, not DIED, through cpid; and
#     a command that exited unreaped (a zombie, which still answers kill -0) reads DIED, and so
#     does a pid the system has reused for a process with another start time;
#   - THE START TOKEN (ludics#786): a start records this platform's kind, on Linux field 22 of
#     /proc/<pid>/stat and elsewhere an lstart; on Linux a pid whose comm holds `) ` and blanks is
#     read by its own tick (RUNNING) and not by another (DIED, and a stop signals nothing), and a
#     run whose pid files carry pre-#786 lstarts reads RUNNING and a stop still ends it;
#   - `start` runs only in a directory `new` allocated and no start has claimed (ludics-lite#425):
#     it refuses, runs nothing and writes nothing, on a path that does not exist, on a directory
#     `new` did not make, and on one a start has claimed -- a finished run's, whose rc and log stay
#     untouched and which a wait still reads as that run's (the caller error the retired ended-run
#     marker used to catch, pinned here as accepted), and a live run's, which a wait still reads as
#     RUNNING;
#   - two starts racing on one fresh directory: exactly one runs its command, the other is refused
#     and leaves the winner's verdict alone -- also when the winner has already finished by the
#     time the loser's claim fails;
#   - a --within shorter than the poll interval is spent in full rather than answered at once;
#   - the default --within is read off the cached subagent cap (THE SUBAGENT CAP, ludics#972): the
#     cap less 10 s, 540 for none or one past 550 s, 1 under 12 s, 170 where no number is there to
#     read; an explicit --within overrides it;
#   - a wait that reaches its bound says `RUNNING after <e> s of --within <w>` (a STARTING line
#     likewise), and while it blocks prints heartbeat lines on stderr only, none starting with a
#     verdict word, none with BG_RUN_HEARTBEAT=0;
#   - the finish-between-reads order: a dead pid beside an rc reads rc, not DIED;
#   - THE LOST RESULT (ludics#1926): a run whose exit status could not be published reads DIED with
#     that said, a killed one does not; a RUNNING, STARTING or DIED line names a run directory that
#     is not writable, or on a volume with under 1 MiB available (a stand-in df; a volume really
#     filled is test-fleet-worker.sh's, `execution slot` and `execution tip-run`), and the wait leaves
#     the directory's mtime as it was;
#   - the usage errors (relative directory, missing `--`, a --within that is not a number), and
#     that a zero-padded number is read as decimal;
#   - `spawn` returns while its command runs, with the pid already published, printing the
#     directory `new` would have and nothing else; a wait there reads RUNNING, then the command's
#     status, its arguments intact in the log, the directory in start's layout; its usage errors
#     create nothing; `spawn --in` (ludics#2415) runs in the directory `new` printed, where `stop` ends
#     it, and over one already claimed, live or ended, runs nothing and prints it; it refuses any other;
#   - the command starts with SIGINT, SIGQUIT, SIGHUP and SIGTERM at their default dispositions
#     (ludics-lite#524): a spawned command that signals itself dies of it, also when the caller had
#     all four ignored, and so does one under a `start` launched with `&` (INT and QUIT ignored);
#     a copy with the reset emptied is the control, whose command survives each;
#   - `stop` (ludics-lite#510) ends a spawned run's whole group, a grandchild behind an exited
#     subshell included, from a caller that survives it, and a wait there then reads STOPPED
#     (exit 7, ludics-lite#638), never DIED, its `stopped` marker the one file added; it sends
#     KILL after BG_RUN_STOP_GRACE to a command that ignores TERM, and with none the grace the run's
#     start recorded in its pid (THE GRACES, ludics#827: 35 s with no FLEET_RUNNER_GRACE), whatever
#     the stop's own environment holds -- and without a record, reads that environment's input and
#     refuses one that is not a number, exit 2, signalling nothing; it signals nothing, exit 1, on a
#     run that finished, one never started, one already stopped, and a pid the system has reused
#     for another process; and it refuses, exit 2, a run started by `start` in a group it does not
#     lead, which runs on;
#   - STOPPED (ludics-lite#638): a stop ended inside its grace, the wrapper gone but a member of its
#     group left, reads RUNNING, not DIED (the marker is in before the signal) and not STOPPED;
#     a second stop ends that remnant, and the run then reads STOPPED. Staged: a dead pid with the
#     marker reads STOPPED, with an rc beside it rc, and without the marker DIED (the control); a
#     live process that has since taken the wrapper's pid, leading a group of its own, is not
#     read as the run's group;
#   - the run's tree outside the wrapper's group (wave-20261031 post-1-task-16): a batch in a session
#     of its own whose child leads a group of its own, ignores TERM and holds a lock (a slot-held
#     test runner's phase) is found through its parents and KILLed after the grace, the stop naming
#     its groups and the lock free before a wait reads STOPPED; a copy without the walk through the
#     parents is the control, which leaves it holding the lock behind a STOPPED. A stop ended inside
#     its grace with only that escapee left reads RUNNING while the lock is held, and a second stop
#     ends it;
#   - when zsh is installed, a start issued through `zsh -c` the way the Bash tool issues it,
#     with its arguments passed through intact.
#
# Usage: test-bg-run.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
{
HERE=$(cd "$(dirname "$0")" && pwd)
BG="$HERE/bg-run.sh"
export BG_RUN_POLL=1
TMP=$(mktemp -d "${TMPDIR:-/tmp}/bg-run-test.XXXXXX") || exit 1
# Physical path, so the directories the cases name are the ones bg-run.sh sees; on macOS $TMPDIR
# sits under /var, a link to /private/var.
TMP=$(CDPATH= cd "$TMP" && pwd -P) || exit 1
# Every background process a case starts is recorded here, `<pid>:<SECONDS when recorded>`, and
# killed on the way out, so a failed case cannot leave a sleeper behind. Most have ended by then, and
# macOS hands pids out in order and wraps at 99999: a busy Mac gives the same pid to another process
# within a minute, less than this suite takes. Killed by bare pid, that process was some other
# suite's (ludics#2031). So only a process at least as old as its record is still the suite's.
# Boundary: this trap alone; a case that kills its own process does so seconds after recording it.
# Where ps does not list processes, nothing is killed, and a leftover sleeper runs out by itself.
BGPIDS=
bg_note() { local p; for p in "$@"; do BGPIDS="$BGPIDS $p:$SECONDS"; done; }
# bg_ours: the recorded pids that still name the process recorded. A process taking a freed pid
# starts after the record, by a whole wrap; the one second allows for the two clocks' rounding.
bg_ours() {
  local now=$SECONDS
  # shellcheck disable=SC2086 # one record per word
  { printf '%s\n' $BGPIDS; echo --; ps -A -o pid=,etime= 2>/dev/null; } | awk -v now="$now" '
    $0 == "--" { listing = 1; next }
    !listing { if (split($0, r, ":") == 2) age[r[1]] = now - r[2]; next }
    $1 in age {
      n = split($2, t, /[-:]/); s = t[n] + 60 * t[n - 1] + (n > 2 ? 3600 * t[n - 2] : 0) + (n > 3 ? 86400 * t[n - 3] : 0)
      if (s + 1 >= age[$1]) print $1
    }'
}
bg_end() { local p; for p in $(bg_ours); do kill -9 "$p" 2>/dev/null; done; }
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
trap 'suite_rc=$?; bg_end; rm -rf "$TMP"; suite_foot "$suite_rc"' EXIT
# From inside it, so the relative-directory cases below cannot touch the caller's tree.
cd "$TMP" || exit 1

pass=0; fail=0
# Both report and then RETURN 0 explicitly, for the `<test> && ok ... || ko ...` house style.
ok() { pass=$((pass + 1)); echo "PASS: $*"; return 0; }
ko() { fail=$((fail + 1)); echo "FAIL: $*"; return 0; }
contains() { case "$1" in *"$2"*) return 0 ;; *) return 1 ;; esac; }
# expect <label> <want-rc> <want-substring> -- <cmd...>; leaves the output in $out, rc in $rc.
expect() {
  local label="$1" want_rc="$2" want="$3"; shift 3; [ "$1" = -- ] && shift
  out=$("$@" 2>&1); rc=$?
  if [ "$rc" -eq "$want_rc" ] && contains "$out" "$want"; then ok "$label"
  else ko "$label (rc=$rc want $want_rc; want /$want/) -- $out"; fi
}
# until_file <path> <seconds>: poll for a nonempty file; 0 once it is there. until_exists: any file.
until_file() {
  local i=0
  while [ "$i" -lt $(($2 * 5)) ]; do [ -s "$1" ] && return 0; sleep 0.2; i=$((i + 1)); done
  return 1
}
until_exists() {
  local i=0
  while [ "$i" -lt $(($2 * 5)) ]; do [ -e "$1" ] && return 0; sleep 0.2; i=$((i + 1)); done
  return 1
}
# fresh <name>: a run directory from `new` under $TMP/<name>, in d.
fresh() { d=$("$BG" new "$TMP/$1") || ko "new under $TMP/$1 failed"; }
# bg_start <dir> <cmd...>: `start` in the background, the way the Bash tool runs it; its pid in S.
bg_start() {
  local d=$1; shift
  "$BG" start "$d" -- "$@" > /dev/null 2>&1 &
  S=$!; bg_note "$S"
}

# --- a finished run ------------------------------------------------------------------------------
fresh finished
bg_start "$d" sh -c 'echo hello; exit 7'
expect "a finished run reads rc=7, exit 0" 0 'rc=7' -- "$BG" wait "$d" --within 20
wait "$S"; src=$?
[ "$src" -eq 7 ] && ok "...and the background start exits with the command's status" \
  || ko "the background start exited $src, want 7"
[ "$(cat "$d/log")" = hello ] && ok "...and the command's output is in log" \
  || ko "log holds: $(cat "$d/log")"
[ "$(ls -A "$d" | tr '\n' ' ')" = ".made cpid log pid rc " ] && ok "...and the directory holds new's .made, cpid, log, pid, rc and nothing else" \
  || ko "the directory holds: $(ls -A "$d" | tr '\n' ' ')"
fresh finished0
fin0=$d
bg_start "$d" true
expect "a run exiting 0 reads rc=0" 0 'rc=0' -- "$BG" wait "$d" --within 20
# ludics#1063: the command runs with BG_RUN_DIR naming its directory, and its cpid is its own pid,
# whatever BG_RUN_DIR the caller had.
fresh rundir
BG_RUN_DIR=/elsewhere bg_start "$d" sh -c 'printf "%s %s\n" "$BG_RUN_DIR" "$$"'
expect "a run's command sees BG_RUN_DIR" 0 'rc=0' -- "$BG" wait "$d" --within 20
[ "$(cat "$d/log")" = "$d $(head -n 1 "$d/cpid")" ] && ok "...naming its own directory, whose cpid is the command's pid" \
  || ko "the command saw /$(cat "$d/log")/, want /$d $(head -n 1 "$d/cpid")/"
# ludics#2291: a slot's or a leg's own words are kept in `argv`, NUL-ended, and no other command's; one that
# cannot be written changes nothing.
unset FLEET_SLOT_HELD FLEET_MEASUREMENT_HELD FLEET_GRACE_SETTLED # this suite's own slot's
# Where the controls put their edited copies of bg-run.sh: it runs the scripts/py two directories above its own.
COPIES="$TMP/copies/issue-wave/scripts"
mkdir -p "$COPIES" && ln -s "$HERE/../../scripts" "$TMP/copies/scripts" || ko "could not make the copies' directory (setup)"
mkdir "$TMP/fw"
# shellcheck disable=SC2016 # the stub's own words
printf '%s\n' '#!/bin/sh' 'echo "ran $#"' 'exit 5' > "$TMP/fw/fleet-worker.sh"; chmod +x "$TMP/fw/fleet-worker.sh"
fresh argv
words=("$TMP/fw/fleet-worker.sh" execution slot -- "a b" "" $'c\nd' "it's")
printf '%s\0' "${words[@]}" > "$TMP/argv.want"
bg_start "$d" "${words[@]}"
expect "a slot runs as any command" 0 'rc=5' -- "$BG" wait "$d" --within 20
cmp -s "$d/argv" "$TMP/argv.want" && [ "$(ls -A "$d" | tr '\n' ' ')" = ".made argv cpid log pid rc " ] \
  && ok "...its words kept in argv" || ko "argv holds: $(od -c "$d/argv" 2>&1 | head -5); the directory: $(ls -A "$d" | tr '\n' ' ')"
fresh argv_other
bg_start "$d" "$TMP/fw/fleet-worker.sh" execution hold -- true
expect "another verb runs" 0 'rc=5' -- "$BG" wait "$d" --within 20
[ ! -e "$d/argv" ] && ok "...and leaves no argv" || ko "argv was written for execution hold"
# A nested slot may become its command, and that another slot: a slot with a marker of either kind has none.
for marker in FLEET_SLOT_HELD FLEET_MEASUREMENT_HELD; do
  for verb in slot leg; do
    fresh "argv_$marker.$verb"
    env "$marker=x" "$BG" start "$d" -- "$TMP/fw/fleet-worker.sh" execution "$verb" -- true > /dev/null 2>&1; src=$?
    kept=no; [ ! -e "$d/argv" ] || kept=yes
    case "$verb/$src/$kept" in
      slot/5/no | leg/5/yes) ok "with $marker, argv for a $verb: $kept" ;;
      *) ko "argv under a marker: $marker, $verb, exit $src, argv kept: $kept" ;;
    esac
  done
done
fresh argv_quoted
bg_start "$d" bash -c "echo $TMP/fw/fleet-worker.sh execution slot"
expect "a shell whose script ends in a slot's words runs" 0 'rc=0' -- "$BG" wait "$d" --within 20
[ ! -e "$d/argv" ] && ok "...and leaves no argv" || ko "argv was written for a shell: $(tr '\0' ' ' < "$d/argv")"
# A file-size limit the argv alone passes: bash's printf is this script's own process, which the limit's signal would end.
fresh argv_limit
printf -v long '%08192d' 0
( ulimit -c 0; ulimit -f 4; exec "$BG" start "$d" -- "${words[@]}" "$long" ) > /dev/null 2>&1; src=$?
[ "$src/$(cat "$d/rc" 2>&1)/$(cat "$d/log" 2>&1)" = "5/5/ran 8" ] && [ ! -e "$d/argv" ] && [ -z "$(find "$d" -name '.argv.*')" ] \
  && ok "a slot whose argv passes the file-size limit runs all the same" \
  || ko "under the limit: start $src, rc $(cat "$d/rc" 2>&1), log $(cat "$d/log" 2>&1), $(ls -A "$d" | tr '\n' ' ')"
fresh argv_refused
mkdir "$d/argv" # where the rename would then put it, which takes no file
chmod 555 "$d/argv"
bg_start "$d" "${words[@]}"
expect "a slot whose argv cannot be written runs all the same" 0 'rc=5' -- "$BG" wait "$d" --within 20
[ "$(cat "$d/log")" = "ran 7" ] && ok "...saying nothing of it" || ko "its log: $(cat "$d/log")"
chmod 755 "$d/argv"
# ludics-lite#816: a wait whose first read already finds the rc says the run finished before it,
# with the rc's publication time, and exits 0 as ever; a wait that saw the run live prints the
# bare line.
fresh earlier
bg_start "$d" sh -c 'sleep 2; exit 4'
"$BG" wait "$d" --within 20 > "$TMP/fresh.out" 2>/dev/null; frc=$?
[ "$frc" -eq 0 ] && [ "$(cat "$TMP/fresh.out")" = 'rc=4' ] && ok "a wait that saw the run live prints the bare rc=4" \
  || ko "the live-run wait printed /$(cat "$TMP/fresh.out")/ (exit $frc), want rc=4"
"$BG" wait "$d" --within 20 > "$TMP/earlier.out" 2>/dev/null; erc=$?
case "$(cat "$TMP/earlier.out")" in
  'rc=4 (finished earlier, at '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')')
    [ "$erc" -eq 0 ] && ok "...and a wait re-issued on the finished run says it finished earlier, and when, exit 0" \
      || ko "the re-issued wait exited $erc, want 0" ;;
  *) ko "the re-issued wait printed /$(cat "$TMP/earlier.out")/, want 'rc=4 (finished earlier, at <UTC time>)'" ;;
esac

# --- new: the run directory allocated for the caller ----------------------------------------------
p="$TMP/runs"
expect "new on an absent parent creates it and prints run-1" 0 "$p/run-1" -- "$BG" new "$p"
[ "$out" = "$p/run-1" ] && ok "...and prints that path and nothing else" || ko "new printed: $out"
[ -d "$p/run-1" ] && [ "$(ls -A "$p/run-1" | tr '\n' ' ')" = '.made .new ' ] \
  && ok "...a directory holding only new's claim and token" \
  || ko "run-1 is not a directory holding only .made and .new: $(ls -A "$p/run-1" 2>&1)"
expect "a second new prints run-2" 0 "$p/run-2" -- "$BG" new "$p/"
[ "$out" = "$p/run-2" ] && ok "...with the parent's trailing slash dropped" || ko "new printed: $out"
mkdir "$p/run-7"; : > "$p/run-12x"; mkdir "$p/other"; : > "$p/run-"; mkdir "$p/run-0000000000099"
expect "new counts past the highest run-<N>, not the other names beside it" 0 "$p/run-8" -- "$BG" new "$p"
: > "$p/run-9"
expect "a FILE named run-<N> is counted too, and never reused" 0 "$p/run-10" -- "$BG" new "$p"
# The race: two `new`s held past the scan until both are there, so both try the same N and only
# the claim can tell them apart. The control patches the claim away, into `mkdir -p` and a plain
# write of `.made`, which must then hand both the same directory.
# twin_news <script> <parent> [env assignment...]: sets TWIN_OUT (the two printed paths, sorted)
# and TWIN_NRCS. The assignments go to both news (a PATH, the gate's spin).
twin_news() {
  local gate="$2.gate" a b ra rb i=0 bg=$1 par=$2
  shift 2
  mkdir -p "$par"
  env BG_RUN_NEW_GATE="$gate" "$@" "$bg" new "$par" > "$par.a" 2>&1 &
  a=$!
  env BG_RUN_NEW_GATE="$gate" "$@" "$bg" new "$par" > "$par.b" 2>&1 &
  b=$!
  bg_note "$a" "$b"
  while [ ! -e "$gate.$a" ] || [ ! -e "$gate.$b" ]; do
    [ "$i" -lt 1000 ] || break
    sleep 0.01; i=$((i + 1))
  done
  : > "$gate"
  wait "$a"; ra=$?; wait "$b"; rb=$?
  TWIN_OUT=$(cat "$par.a" "$par.b" | sort | tr '\n' ' ')
  TWIN_NRCS="$ra $rb"
}
twin_news "$BG" "$TMP/twin-new"
[ "$TWIN_NRCS" = "0 0" ] && [ "$TWIN_OUT" = "$TMP/twin-new/run-1 $TMP/twin-new/run-2 " ] \
  && ok "two news racing for one N each get a directory of their own (run-1, run-2)" \
  || ko "twin news exited $TWIN_NRCS and printed: $TWIN_OUT"
# A mkdir that reports an existing directory made, as uutils's can answer the second of two
# racers (#921): the deterministic stand-in for the real race, on every platform.
mkdir -p "$TMP/bin-racy"
REAL_MKDIR=$(command -v mkdir)
cat > "$TMP/bin-racy/mkdir" <<EOF
#!/usr/bin/env bash
for last in "\$@"; do :; done
[ ! -d "\$last" ] || exit 0
exec "$REAL_MKDIR" "\$@"
EOF
chmod +x "$TMP/bin-racy/mkdir"
# The order is fixed, so no timing can let both mkdirs miss the other's directory: both news held
# past the scan, then the first let through to its exit, then the second, whose mkdir of the same
# N comes after the first's claim is complete.
par="$TMP/twin-racy"; mkdir -p "$par"; i=0
env BG_RUN_NEW_GATE="$par.g1" PATH="$TMP/bin-racy:$PATH" "$BG" new "$par" > "$par.a" 2>&1 &
a=$!
env BG_RUN_NEW_GATE="$par.g2" PATH="$TMP/bin-racy:$PATH" "$BG" new "$par" > "$par.b" 2>&1 &
b=$!
bg_note "$a" "$b"
while [ ! -e "$par.g1.$a" ] || [ ! -e "$par.g2.$b" ]; do
  [ "$i" -lt 1000 ] || break
  sleep 0.01; i=$((i + 1))
done
: > "$par.g1"; wait "$a"; ra=$?
: > "$par.g2"; wait "$b"; rb=$?
[ "$ra $rb" = "0 0" ] && [ "$(cat "$par.a" "$par.b" | tr '\n' ' ')" = "$par/run-1 $par/run-2 " ] \
  && ok "...also under a mkdir that reports an existing directory made, as uutils's can (#921)" \
  || ko "news under the racy mkdir exited $ra $rb and printed: $(cat "$par.a" "$par.b" | tr '\n' ' ')"
sed -e 's|if mkdir -- "$d"|if mkdir -p -- "$d"|' -e 's|if ( set -C; : > "$d/.made" ) 2>/dev/null|if : > "$d/.made"|' \
  "$BG" > "$COPIES/unexclusive.sh"
chmod +x "$COPIES/unexclusive.sh"
if [ "$(grep -c -e 'if mkdir -p -- "$d"' -e 'if : > "$d/.made"' "$COPIES/unexclusive.sh")" != 2 ]; then
  ko "control: the patch did not find both halves of the claim to replace in $BG"
else
  twin_news "$COPIES/unexclusive.sh" "$TMP/twin-new-control"
  [ "$TWIN_OUT" = "$TMP/twin-new-control/run-1 $TMP/twin-new-control/run-1 " ] \
    && ok "control: with mkdir -p and a plain write of .made, both news print run-1" \
    || ko "control: the copy without the claim printed $TWIN_OUT, so the cases above prove nothing"
fi
# The stress case: the real mkdir, raced round after round, the two news leaving the gate within
# microseconds of each other (BG_RUN_NEW_GATE_SPIN). Where mkdir is exclusive it cannot bite; on
# uutils two plain mkdirs of one name both succeeded in 17 rounds of 200 (#921).
rounds=${BG_RUN_STRESS_ROUNDS:-200}
case $rounds in ''|*[!0-9]*) ko "BG_RUN_STRESS_ROUNDS=$rounds is not a count"; rounds=0 ;; esac
mkdir -p "$TMP/stress"
shared=0; failed=0; t0=$SECONDS; r=0
while [ "$r" -lt "$rounds" ]; do
  r=$((r + 1))
  twin_news "$BG" "$TMP/stress/r$r" BG_RUN_NEW_GATE_SPIN=1
  [ "$TWIN_NRCS" = "0 0" ] || failed=$((failed + 1))
  case $TWIN_OUT in "$TMP/stress/r$r/run-1 $TMP/stress/r$r/run-2 ") ;; *) shared=$((shared + 1)) ;; esac
  rm -rf "${TMP:?}/stress/r$r" "$TMP/stress/r$r".*
done
[ "$shared" -eq 0 ] && [ "$failed" -eq 0 ] \
  && ok "stress: $rounds rounds of two news racing through the real mkdir ($REAL_MKDIR) never shared a directory ($((SECONDS - t0)) s)" \
  || ko "stress: of $rounds rounds of two news racing through the real mkdir ($REAL_MKDIR), $shared did not print run-1 and run-2 and $failed had a new fail ($((SECONDS - t0)) s)"
: > "$TMP/a-file"
expect "new under a parent that is a file is refused" 2 'cannot create' -- "$BG" new "$TMP/a-file"
p="$TMP/locked"; mkdir -p "$p"; chmod 555 "$p"
if [ -w "$p" ]; then
  echo "SKIP: a mode-555 directory is still writable here (root, or no POSIX modes); the unwritable parent is not exercised"
else
  t0=$SECONDS
  expect "new in a parent it cannot write in is refused" 2 'cannot create a run directory' -- "$BG" new "$p"
  [ $((SECONDS - t0)) -le 3 ] && ok "...at once, not after a search" || ko "the refusal took $((SECONDS - t0)) s"
fi
chmod 755 "$p"
d=$("$BG" new "$TMP/runs2")
expect "a wait on a new directory before start reads STARTING" 4 STARTING -- \
  env BG_RUN_START_GRACE=60 "$BG" wait "$d" --within 0
bg_start "$d" sh -c 'echo from-new; exit 5'
expect "...and start there runs and reads rc=5" 0 'rc=5' -- "$BG" wait "$d" --within 20
[ "$(cat "$d/log")" = from-new ] && ok "...with its output in log" || ko "log holds: $(cat "$d/log")"

# --- race 1: the task is killed before the command returns ---------------------------------------
fresh killed
bg_start "$d" sh -c 'echo "$$" > "$0"; exec sleep 60' "$TMP/killed.child"
if until_file "$d/pid" 10 && until_file "$TMP/killed.child" 10; then
  child=$(cat "$TMP/killed.child"); bg_note "$child"
  expect "control: while the task lives, a wait reads RUNNING (exit 3)" 3 RUNNING -- "$BG" wait "$d" --within 0
  kill -9 "$S" "$child" 2>/dev/null
  { wait "$S"; } 2>/dev/null
  t0=$SECONDS
  expect "race 1: a killed task that wrote no rc reads DIED (exit 5)" 5 DIED -- "$BG" wait "$d" --within 30
  [ $((SECONDS - t0)) -le 3 ] && ok "...at once, not at the end of the window" \
    || ko "DIED took $((SECONDS - t0)) s of a 30 s window"
  [ ! -e "$d/rc" ] && ok "...and no rc was invented for it" || ko "an rc appeared: $(cat "$d/rc")"
else
  ko "race 1: the fixture task never published its pid"
fi
fresh orphan
bg_start "$d" sleep 60
if until_file "$d/pid" 10 && until_file "$d/cpid" 10; then
  child=$(head -n 1 "$d/cpid"); bg_note "$child"
  kill -9 "$S" 2>/dev/null
  { wait "$S"; } 2>/dev/null
  expect "a wrapper killed alone, its command still running, reads RUNNING, not DIED" 3 RUNNING -- \
    "$BG" wait "$d" --within 0
  kill -9 "$child" 2>/dev/null
  expect "...and DIED once the command is gone too" 5 DIED -- "$BG" wait "$d" --within 5
else
  ko "the orphan fixture never published its pid and cpid"
fi

# A command that exited as an orphan under a parent that never reaps it is a zombie, which still
# answers kill -0. Made here by a shell that backgrounds an exiting child and then execs a sleep,
# which never waits for it.
d="$TMP/zombie"; mkdir -p "$d"
sh -c 'sleep 0 & echo "$!" > "$0"; exec sleep 30' "$d/cpid" &
zp=$!; bg_note "$zp"
printf '99999999\n' > "$d/pid"
zombie_seen=false
if until_file "$d/cpid" 10; then
  z=$(head -n 1 "$d/cpid")
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    case $(ps -o stat= -p "$z" 2>/dev/null | tr -d ' ') in Z*) zombie_seen=true; break ;; esac # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
    sleep 0.2
  done
fi
if $zombie_seen && kill -0 "$z" 2>/dev/null; then
  ok "control: the fixture command is a zombie that still answers kill -0"
  expect "a zombie command beside a dead wrapper reads DIED, not RUNNING" 5 DIED -- "$BG" wait "$d" --within 0
else
  ko "the zombie fixture did not produce a zombie that answers kill -0"
fi
kill -9 "$zp" 2>/dev/null; { wait "$zp"; } 2>/dev/null

# A pid the system has reused: the file names a live process, but one that started at another time
# than the run recorded. A live sleep stands in for the unrelated process; the controls are the
# same pid with its own start time recorded, and with none recorded (where ps could not say).
sleep 30 &
sp=$!; bg_note "$sp"
sp_start=$(TZ=UTC LC_ALL=C ps -o lstart= -p "$sp" 2>/dev/null | tr -d ' ') # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
if [ -n "$sp_start" ]; then
  d="$TMP/reused"; mkdir -p "$d"
  printf '%s\n%s\n' "$sp" 'ThuJan100:00:001970' > "$d/pid"
  expect "a reused pid (live, but started at another time) reads DIED, not RUNNING" 5 DIED -- \
    "$BG" wait "$d" --within 0
  d="$TMP/same-start"; mkdir -p "$d"
  printf '%s\n%s\n' "$sp" "$sp_start" > "$d/pid"
  expect "control: the same pid with its own start time reads RUNNING" 3 RUNNING -- "$BG" wait "$d" --within 0
else
  ko "ps -o lstart= gave nothing for a live process here, so the reuse case cannot be built"
fi
d="$TMP/no-start"; mkdir -p "$d"
printf '%s\n' "$sp" > "$d/pid"
expect "control: a pid with no start time recorded falls back to kill -0 (RUNNING)" 3 RUNNING -- \
  "$BG" wait "$d" --within 0
kill -9 "$sp" 2>/dev/null; { wait "$sp"; } 2>/dev/null

# The suite's own exit trap over a reused pid (ludics#2031): a process younger than the record of its
# pid is another's, and lives; the control is the same kind of process recorded as it started. Each is
# judged by what ended it, since kill -0 answers for a killed child this shell has yet to reap: a
# TERM sent after the trap ends (143) only what the trap's KILL (137) did not.
sleep 30 &
sp=$!; bg_note "$sp"
sleep 30 &
own=$!; bg_note "$own"
( BGPIDS="$sp:$((SECONDS - 60)) $own:$SECONDS"; bg_end )
kill -TERM "$sp" "$own" 2>/dev/null
{ wait "$own"; own_rc=$?; wait "$sp"; sp_rc=$?; } 2>/dev/null
[ "$own_rc" -eq 137 ] && ok "control: the exit trap ends a process the suite recorded" \
  || ko "the exit trap left a process the suite recorded (it ended $own_rc)"
[ "$sp_rc" -eq 143 ] && ok "the exit trap spares a process that took a recorded pid later" \
  || ko "the exit trap killed a process younger than the record of its pid (it ended $sp_rc)"

# THE START TOKEN (ludics#786): what a real start records is this platform's kind -- on Linux the
# tick, field 22 of /proc/<pid>/stat, which the oracle here reads with awk's $22 off a process whose
# comm is a plain word; elsewhere an lstart, never digits only. The cases above recorded lstarts,
# so on Linux they are the pre-#786 records, read back in their own kind.
os=$(uname -s)
fresh token-kind
bg_start "$d" sleep 30
if until_file "$d/cpid" 10; then
  w=$(head -n 1 "$d/pid"); wt=$(sed -n 2p "$d/pid"); c=$(head -n 1 "$d/cpid"); ct=$(sed -n 2p "$d/cpid")
  if [ "$os" = Linux ]; then
    [ "$wt" = "$(awk '{ print $22 }' "/proc/$w/stat")" ] && [ "$ct" = "$(awk '{ print $22 }' "/proc/$c/stat")" ] \
      && ok "Linux: start records the wrapper's and the command's /proc stat field 22" \
      || ko "Linux: the recorded tokens $wt/$ct are not field 22 of /proc/$w/stat, /proc/$c/stat"
  else
    case $wt$ct in
      *[!0-9]*) [ -n "$wt" ] && [ -n "$ct" ] && ok "$os: start records lstart tokens, not ticks ($wt)" \
        || ko "$os: start recorded an empty token: '$wt' '$ct'" ;;
      *) ko "$os: start recorded digit-only tokens, a Linux tick's shape: '$wt' '$ct'" ;;
    esac
  fi
  expect "...and the run they name reads RUNNING" 3 RUNNING -- "$BG" wait "$d" --within 0
  kill -9 "$c" "$w" 2>/dev/null
else
  ko "the token-kind fixture never published its cpid"
fi
if [ "$os" = Linux ]; then
  # The comm field may hold `) ` and blanks: a process exec'd under the name `x) 1 2 3`, whose tick
  # the oracle read while it was still a plain `sh` (an exec keeps the start tick). A read that
  # splits the line by blanks, or ends the comm at its first `)`, takes another field for field 22.
  # The name is a copy of sh, which stays in the process while its `sleep` runs: a copy of sleep
  # may be a multicall binary (uutils) that dispatches on its name and exits.
  mkdir -p "$TMP/paren"
  cp "$(command -v sh)" "$TMP/paren/x) 1 2 3"
  sh -c 'read -r l < "/proc/$$/stat"; printf "%s\n" "$l" > "$0.tmp"; mv "$0.tmp" "$0"; exec "$1" -c "sleep 30; :"' \
    "$TMP/paren/stat0" "$TMP/paren/x) 1 2 3" &
  sp=$!; bg_note "$sp"
  if until_file "$TMP/paren/stat0" 10; then
    tk=$(awk '{ print $22 }' "$TMP/paren/stat0")
    for _ in 1 2 3 4 5 6 7 8 9 10; do [ "$(cat "/proc/$sp/comm" 2>/dev/null)" = 'x) 1 2 3' ] && break; sleep 0.2; done
    if [ "$(cat "/proc/$sp/comm" 2>/dev/null)" = 'x) 1 2 3' ] && [ -n "$tk" ]; then
      ok "control: the fixture runs with comm 'x) 1 2 3', its tick $tk read under a plain comm"
      d="$TMP/paren-same"; mkdir -p "$d"
      printf '%s\n%s\n' "$sp" "$tk" > "$d/pid"
      expect "Linux: a pid whose comm holds ') ' and blanks, recorded with its own tick, reads RUNNING" \
        3 RUNNING -- "$BG" wait "$d" --within 0
      d="$TMP/paren-other"; mkdir -p "$d"
      printf '%s\n%s\n' "$sp" "$((tk + 1))" > "$d/pid"; cp "$d/pid" "$d/cpid"
      expect "Linux: the same pid recorded with another tick (a reused pid) reads DIED" 5 DIED -- \
        "$BG" wait "$d" --within 0
      expect "...and stop there signals nothing" 1 'NOT RUNNING: DIED' -- "$BG" stop "$d"
      kill -0 "$sp" 2>/dev/null && ok "...and the process that has that pid runs on" || ko "stop killed $sp"
    else
      ko "the paren fixture did not run as 'x) 1 2 3' with a tick read (comm: $(cat "/proc/$sp/comm" 2>/dev/null))"
    fi
  else
    ko "the paren fixture never wrote its stat line"
  fi
  kill -9 "$sp" 2>/dev/null; { wait "$sp"; } 2>/dev/null
  # A run recorded by a bg-run.sh from before #786: its pid file carries the wrapper's lstart. A
  # wait reads it RUNNING, and a stop -- whose tree scan compares ticks -- still finds its group
  # and ends it, rather than reading the run gone.
  d=$("$BG" spawn "$TMP/legacy" -- sleep 300)
  if until_file "$d/cpid" 10; then
    { IFS= read -r w; IFS= read -r _; IFS= read -r g; } < "$d/pid"
    printf '%s\n%s\n%s\n' "$w" "$(TZ=UTC LC_ALL=C ps -o lstart= -p "$w" | tr -d ' ')" "$g" > "$d/pid.new" # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
    mv -f "$d/pid.new" "$d/pid"
    c=$(head -n 1 "$d/cpid")
    printf '%s\n%s\n' "$c" "$(TZ=UTC LC_ALL=C ps -o lstart= -p "$c" | tr -d ' ')" > "$d/cpid.new" # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
    mv -f "$d/cpid.new" "$d/cpid"
    expect "Linux: a run whose pid files carry lstarts (pre-#786) reads RUNNING" 3 RUNNING -- "$BG" wait "$d" --within 0
    expect "...and stop ends it" 0 "STOPPED $d: process group $w" -- env BG_RUN_STOP_GRACE=1 "$BG" stop "$d"
    expect "...which then reads STOPPED" 7 STOPPED -- "$BG" wait "$d" --within 5
  else
    ko "the legacy fixture never published its cpid"
  fi
fi

# --- race 2: the command's output quotes the verdicts --------------------------------------------
fresh quoting
bg_start "$d" sh -c 'printf "rc=0\nDIED\nREFUSED: no\n"; sleep 3; exit 7'
if until_file "$d/log" 10; then
  expect "race 2: output quoting rc=0 does not settle the wait (RUNNING)" 3 RUNNING -- "$BG" wait "$d" --within 0
  expect "...and the wait then reads the command's real status" 0 'rc=7' -- "$BG" wait "$d" --within 20
  contains "$(cat "$d/log")" 'rc=0' && ok "...while the log still quotes rc=0" \
    || ko "the log lost its rc=0 line: $(cat "$d/log")"
else
  ko "race 2: the fixture command wrote no log"
fi

# --- race 3: the wait runs before the pid is published -------------------------------------------
d="$TMP/absent"
expect "race 3: no directory yet reads STARTING (exit 4), not DIED" 4 STARTING -- \
  env BG_RUN_START_GRACE=60 "$BG" wait "$d" --within 1
[ ! -e "$d" ] && ok "...and the wait created nothing" || ko "the wait created $d"
d="$TMP/empty"; mkdir -p "$d"
expect "race 3: an empty directory reads STARTING, not DIED" 4 STARTING -- \
  env BG_RUN_START_GRACE=60 "$BG" wait "$d" --within 1
t0=$SECONDS
expect "race 3: no pid within the start grace reads STARTING" 4 STARTING -- \
  env BG_RUN_START_GRACE=2 "$BG" wait "$TMP/never" --within 540
[ $((SECONDS - t0)) -le 6 ] && ok "...after the grace, not the 540 s window" \
  || ko "STARTING took $((SECONDS - t0)) s with a 2 s grace"
# --- the default --within, read off the subagent cap (THE SUBAGENT CAP, ludics#972) ------------
# A wait with no --within on a directory no start claimed, with no start grace, returns at once
# and names its bound: `STARTING after 0 s of --within <w>`.
cfg="$TMP/claude-config"; mkdir -p "$cfg"
default_is() { # default_is <label> <want-within> [config text]: with no text, no config file
  rm -f "$cfg/.claude.json"
  [ $# -lt 3 ] || printf '%s\n' "$3" > "$cfg/.claude.json"
  expect "default --within: $1" 4 "of --within $2" -- \
    env CLAUDE_CONFIG_DIR="$cfg" BG_RUN_START_GRACE=0 "$BG" wait "$TMP/never"
  case $out in *"of --within $2") ;; *) ko "...and $2 is the whole bound -- $out" ;; esac
}
default_is "no Claude Code config: 170" 170
default_is "the 180 s cap measured on 2026-11-05: 170" 170 \
  '{"cachedGrowthBookFeatures": {"tengu_other": 5, "tengu_maple_ferry": 180000}}'
default_is "compact JSON is read too: 80 under a 90 s cap" 80 '{"tengu_maple_ferry":90000}'
default_is "a cap of 0 (none): 540, under the 600 s tool cap" 540 '{"tengu_maple_ferry": 0}'
default_is "a cap past 550 s: 540" 540 '{"tengu_maple_ferry": 600000}'
default_is "a cap of ten digits or more: 540" 540 '{"tengu_maple_ferry": 99999999999999999999}'
default_is "a cap under 12 s: 1" 1 '{"tengu_maple_ferry": 5000}'
default_is "a flag of another shape: 170" 170 '{"tengu_maple_ferry": {"ms": 30000}}'
default_is "a config without the flag: 170" 170 '{"cachedGrowthBookFeatures": {}}'
printf '%s\n' '{"tengu_maple_ferry": 180000}' > "$cfg/.claude.json"
expect "an explicit --within is taken as given, whatever the cap" 4 "of --within 7" -- \
  env CLAUDE_CONFIG_DIR="$cfg" BG_RUN_START_GRACE=0 "$BG" wait "$TMP/never" --within 7

fresh late
"$BG" wait "$d" --within 30 > "$TMP/late.out" 2>&1 &
W=$!; bg_note "$W"
sleep 2
bg_start "$d" sh -c 'exit 0'
wait "$W"; wrc=$?
[ "$wrc" -eq 0 ] && contains "$(cat "$TMP/late.out")" 'rc=0' \
  && ok "race 3: a wait already polling when start runs picks the run up (rc=0)" \
  || ko "the early wait exited $wrc -- $(cat "$TMP/late.out")"

# --- start runs only in a directory new allocated and no start has claimed (ludics-lite#425) -----
expect "start on a path that does not exist is refused (exit 2)" 2 'does not exist' -- \
  "$BG" start "$TMP/named" -- sh -c 'touch "$0"' "$TMP/named.ran"
[ ! -e "$TMP/named" ] && [ ! -e "$TMP/named.ran" ] && ok "...creates nothing and runs nothing" \
  || ko "the refused start created its directory or ran its command"
d="$TMP/self-made"; mkdir -p "$d"
expect "start in a directory new did not allocate is refused" 2 'not allocated by new' -- \
  "$BG" start "$d" -- sh -c 'touch "$0"' "$TMP/self.ran"
[ -z "$(ls -A "$d")" ] && [ ! -e "$TMP/self.ran" ] && ok "...writes nothing there and runs nothing" \
  || ko "the refused start ran or wrote: $(ls -A "$d")"
expect "...and a wait there reads STARTING, as for any directory no start claimed" 4 STARTING -- \
  env BG_RUN_START_GRACE=60 "$BG" wait "$d" --within 0
# A path new printed, handed to a second start after its run ended: refused, runs nothing, and
# writes nothing, so a wait there reads the FIRST run's status. That is the caller error the
# retired ended-run marker turned into REFUSED; this pins that it is accepted, not missed.
fresh reused
bg_start "$d" sh -c 'echo first; exit 3'
expect "a run to reuse finishes (rc=3)" 0 'rc=3' -- "$BG" wait "$d" --within 20
expect "a second start on a finished run's directory is refused" 2 'already claimed' -- \
  "$BG" start "$d" -- sh -c 'touch "$0"; exit 9' "$TMP/reused.ran"
[ ! -e "$TMP/reused.ran" ] && ok "...and runs nothing" || ko "the refused start ran its command"
[ "$(cat "$d/rc")" = 3 ] && [ "$(cat "$d/log")" = first ] && [ "$(ls -A "$d" | tr '\n' ' ')" = ".made cpid log pid rc " ] \
  && ok "...and leaves the earlier run's files as they were, adding none" \
  || ko "the earlier run's directory changed: $(ls -A "$d" | tr '\n' ' ')"
expect "...so a wait there reads the earlier run's rc=3: the accepted caller error" 0 'rc=3' -- "$BG" wait "$d" --within 0
fresh stale-live
bg_start "$d" sleep 30
live=$S
if until_file "$d/pid" 10; then
  expect "a start over a live run is refused and runs nothing" 2 'already claimed' -- \
    "$BG" start "$d" -- sh -c 'touch "$0"' "$TMP/live.ran"
  [ ! -e "$TMP/live.ran" ] && ok "...its command did not run" || ko "the refused start ran its command"
  expect "...and leaves the live run's verdict alone (RUNNING)" 3 RUNNING -- \
    "$BG" wait "$d" --within 0
else
  ko "the live fixture never published its pid"
fi
kill -9 "$live" 2>/dev/null; { wait "$live"; } 2>/dev/null
[ -s "$d/cpid" ] && kill -9 "$(head -n 1 "$d/cpid")" 2>/dev/null

# Two starts racing on one fresh directory (a duplicated tool call, a retry): exactly one may run
# its command. BG_RUN_CLAIM_GATE holds both past the token check until both are there, so the
# claim is what decides and the race is lost every time rather than by luck; the control is a copy whose exclusive link
# is patched into an overwriting rename, which must then run the command twice.
# twin_starts <script> <name>: launch two starts at once on one directory new allocates under
# $TMP/<name>; sets TWIN_DIR, TWIN_RAN (times the command ran) and TWIN_RCS (the two start exits).
twin_starts() {
  local ran="$2.ran" gate="$2.gate" a b ra rb i=0
  TWIN_DIR=$("$1" new "$2")
  BG_RUN_CLAIM_GATE=$gate "$1" start "$TWIN_DIR" -- sh -c 'echo x >> "$0"; sleep 1' "$ran" > /dev/null 2>&1 &
  a=$!
  BG_RUN_CLAIM_GATE=$gate "$1" start "$TWIN_DIR" -- sh -c 'echo x >> "$0"; sleep 1' "$ran" > /dev/null 2>&1 &
  b=$!
  bg_note "$a" "$b"
  # Open the gate once both starts stand at it (or after 10 s, when the counts below say why).
  while [ -z "$(find "$TMP" -maxdepth 1 -name "${gate##*/}.$a")" ] \
    || [ -z "$(find "$TMP" -maxdepth 1 -name "${gate##*/}.$b")" ]; do
    [ "$i" -lt 100 ] || break
    sleep 0.1; i=$((i + 1))
  done
  : > "$gate"
  wait "$a"; ra=$?; wait "$b"; rb=$?
  TWIN_RAN=$(grep -c x "$ran" 2>/dev/null); TWIN_RAN=${TWIN_RAN:-0}
  TWIN_RCS=$(printf '%s\n' "$ra" "$rb" | sort | tr '\n' ' ')
}
twin_starts "$BG" "$TMP/twin"
[ "$TWIN_RAN" -eq 1 ] && [ "$TWIN_RCS" = "0 2 " ] \
  && ok "twin starts on one directory: the command ran once and the other start was refused" \
  || ko "twin starts: the command ran $TWIN_RAN time(s); the starts exited $TWIN_RCS"
expect "...and the losing start left the winner's verdict alone (rc=0)" 0 'rc=0' -- \
  "$BG" wait "$TWIN_DIR" --within 0
# A start that loses the claim to a winner that has already FINISHED: the start is held past the
# token check, a finished run is put in place under it, and then it is let go. It must write
# nothing, so the winner's rc is what a wait reads.
fresh lost-to-finished
BG_RUN_CLAIM_GATE="$d.gate" "$BG" start "$d" -- sh -c 'touch "$0"' "$TMP/lost.ran" > "$TMP/lost.out" 2>&1 &
L=$!; bg_note "$L"
if until_exists "$d.gate.$L" 10; then
  printf '%s\n' 99999999 > "$d/pid"; printf '0\n' > "$d/rc"; : > "$d/log"
  : > "$d.gate"
  wait "$L"; lrc=$?
  [ "$lrc" -eq 2 ] && contains "$(cat "$TMP/lost.out")" 'claimed' && [ ! -e "$TMP/lost.ran" ] \
    && ok "a start that loses the claim to a finished run is refused and runs nothing" \
    || ko "the losing start exited $lrc, ran=$([ -e "$TMP/lost.ran" ] && echo yes || echo no) -- $(cat "$TMP/lost.out")"
  expect "...and writes nothing: a wait reads the winner's rc=0" 0 'rc=0' -- "$BG" wait "$d" --within 0
else
  ko "the gated start never reached the gate"
fi

sed 's|ln -- "$dir/.pid.$$" "$dir/pid"|mv -f -- "$dir/.pid.$$" "$dir/pid"|' "$BG" > "$COPIES/unclaimed.sh"
chmod +x "$COPIES/unclaimed.sh"
if cmp -s "$BG" "$COPIES/unclaimed.sh"; then
  ko "control: the patch found no exclusive link to replace in $BG"
else
  twin_starts "$COPIES/unclaimed.sh" "$TMP/twin-control"
  [ "$TWIN_RAN" -eq 2 ] && ok "control: with an overwriting rename for the claim, both starts run the command" \
    || ko "control: the unclaimed copy ran the command $TWIN_RAN time(s), so the case above proves nothing"
fi

# The window is spent in full when it is shorter than the poll: a running command with --within 3
# and a 10 s poll holds the call ~3 s rather than answering at once.
fresh short-window
bg_start "$d" sleep 30
if until_file "$d/pid" 10; then
  t0=$(date +%s)
  expect "a --within shorter than the poll still reads RUNNING" 3 RUNNING -- \
    env BG_RUN_POLL=10 "$BG" wait "$d" --within 3
  took=$(( $(date +%s) - t0 ))
  [ "$took" -ge 2 ] && [ "$took" -le 6 ] && ok "...after the 3 s window (took ${took} s), not at once" \
    || ko "a 3 s window with a 10 s poll took ${took} s"
  [ -s "$d/cpid" ] && kill -9 "$(head -n 1 "$d/cpid")" 2>/dev/null
else
  ko "the short-window fixture never published its pid"
fi
kill -9 "$S" 2>/dev/null; { wait "$S"; } 2>/dev/null

# A wait that reaches its bound names the elapsed time and the bound on its RUNNING line, and says
# it is still waiting at each heartbeat (here every 1 s) on stderr only, never in a line that starts
# with a verdict word; stdout stays the one verdict line (ludics-lite#571).
fresh heartbeat
bg_start "$d" sleep 30
if until_file "$d/pid" 10; then
  env BG_RUN_HEARTBEAT=1 "$BG" wait "$d" --within 3 > "$TMP/hb.out" 2> "$TMP/hb.err"; hrc=$?
  hout=$(cat "$TMP/hb.out"); herr=$(cat "$TMP/hb.err")
  case $hout in
    'RUNNING after '[3-6]' s of --within 3') [ "$hrc" -eq 3 ] \
      && ok "a wait that reaches its bound says how long it waited, against which bound ($hout)" \
      || ko "the bound-reached wait exited $hrc, want 3 -- $hout" ;;
    *) ko "the bound-reached wait printed /$hout/ (rc=$hrc), want 'RUNNING after <3..6> s of --within 3'" ;;
  esac
  beats=$(printf '%s\n' "$herr" | grep -c '^bg-run: still waiting after [1-9][0-9]* s of --within 3 (the run is live)$')
  # Two beats fit the 3 s window (at 1 s and 2 s); a loaded box may stretch a 1 s poll past one.
  [ "$beats" -ge 1 ] && ok "...with a heartbeat line on stderr while it blocked ($beats of them)" \
    || ko "want a heartbeat line on stderr, got $beats -- $herr"
  if printf '%s\n' "$herr" | grep -E -q '^(rc=|RUNNING|STARTING|STOPPED|DIED|REFUSED)'; then
    ko "a heartbeat line starts with a verdict word -- $herr"
  else
    ok "...none of which starts with a verdict word"
  fi
  [ "$(printf '%s\n' "$hout" | wc -l | tr -d ' ')" = 1 ] && ok "...and stdout holds the one verdict line" \
    || ko "stdout holds more than the verdict -- $hout"
  expect "a poll slower than the heartbeat still wakes for it" 3 'bg-run: still waiting after' -- \
    env BG_RUN_POLL=10 BG_RUN_HEARTBEAT=1 "$BG" wait "$d" --within 3
  expect "BG_RUN_HEARTBEAT=0 prints no heartbeat" 3 'RUNNING after' -- \
    env BG_RUN_HEARTBEAT=0 "$BG" wait "$d" --within 2
  contains "$out" 'still waiting' && ko "a heartbeat was printed with BG_RUN_HEARTBEAT=0 -- $out" \
    || ok "...and says nothing while it blocks"
  # $SECONDS ticks on whole seconds, so a read that straddles a tick says 1 s (main went red on
  # it, 2026-10-17); what the case pins is that the wait returns at once, with its bound named.
  expect "a --within 0 wait reads 'RUNNING after <0|1> s of --within 0'" 3 ' s of --within 0' -- \
    "$BG" wait "$d" --within 0
  case $out in 'RUNNING after '[01]' s of --within 0') ok "...at once ($out)" ;;
    *) ko "the --within 0 wait printed /$out/" ;; esac
  [ -s "$d/cpid" ] && kill -9 "$(head -n 1 "$d/cpid")" 2>/dev/null
else
  ko "the heartbeat fixture never published its pid"
fi
kill -9 "$S" 2>/dev/null; { wait "$S"; } 2>/dev/null
expect "usage: a BG_RUN_HEARTBEAT that is not a number is refused" 2 'whole number' -- \
  env BG_RUN_HEARTBEAT=often "$BG" wait "$TMP/u6" --within 0
expect "a STARTING wait names its elapsed time and bound too" 4 ' s of --within 1' -- \
  "$BG" wait "$TMP/never-started" --within 1
case $out in 'STARTING after '[1-3]' s of --within 1') ok "...as 'STARTING after <e> s of --within 1' ($out)" ;;
  *) ko "the STARTING line reads /$out/" ;; esac

# --- the finish-between-reads order ------------------------------------------------------------------
d="$TMP/dead-with-rc"; mkdir -p "$d"
printf '99999999\n' > "$d/pid"; printf '3\n' > "$d/rc"
expect "a dead pid beside an rc reads rc=3, not DIED" 0 'rc=3' -- "$BG" wait "$d" --within 0
d="$TMP/dead-no-rc"; mkdir -p "$d"
printf '99999999\n' > "$d/pid"
expect "control: a dead pid with no rc reads DIED" 5 DIED -- "$BG" wait "$d" --within 0
[ "$out" = DIED ] && ok "...and nothing more: no result was lost there" || ko "the DIED line reads /$out/"
# THE LOST RESULT (ludics#1926). The command puts a directory where start writes the status it will
# publish, so that write fails and the wrapper ends with no rc. Elapsed time is whole seconds, so the
# --within 0 lines below may say 1 s (above, at the heartbeat's).
lost=$("$BG" spawn "$TMP/lost" -- sh -c 'mkdir "$BG_RUN_DIR/.rc.tmp"')
expect "a run whose exit status could not be published reads DIED, saying so" 5 \
  'DIED (the exit status could not be published)' -- "$BG" wait "$lost" --within 20
fresh unwritable; chmod 555 "$lost" "$d"
if [ -w "$d" ]; then
  echo "SKIP: a mode-555 directory is still writable here (root, or no POSIX modes); the unwritable run directory is not exercised"
else
  cannot='the run directory is not writable, so'
  expect "a run directory that cannot be written in is named on the DIED line" 5 \
    "DIED (the exit status could not be published; $cannot" -- "$BG" wait "$lost" --within 0
  expect "...on the STARTING line" 4 " s of --within 0 ($cannot" -- "$BG" wait "$d" --within 0
  chmod 755 "$d"; bg_start "$d" sleep 30; until_file "$d/cpid" 10; chmod 555 "$d"
  expect "...and on the RUNNING line" 3 " s of --within 0 ($cannot" -- "$BG" wait "$d" --within 0
fi
chmod 755 "$lost" "$d"
d="$TMP/dead-no-rc"
# A stand-in df: its device name holds a blank, and STAND_IN_ROOM is what is available.
mkdir "$TMP/df-bin"
printf '%s\n' '#!/bin/sh' 'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"' \
  'echo "map disk 9999 5 $STAND_IN_ROOM 100% /a b"' > "$TMP/df-bin/df"
chmod +x "$TMP/df-bin/df"
for room in 0 1023 -8; do
  expect "a volume with $room KiB available is named on the DIED line" 5 \
    "DIED (the run directory is on a full volume ($([ "$room" = -8 ] && echo 0 || echo "$room") KiB available), so" -- \
    env PATH="$TMP/df-bin:$PATH" STAND_IN_ROOM="$room" "$BG" wait "$d" --within 0
done
for room in 1024 123456 -; do
  env PATH="$TMP/df-bin:$PATH" STAND_IN_ROOM="$room" "$BG" wait "$d" --within 0 > "$TMP/room.out" 2>&1
  [ "$(cat "$TMP/room.out")" = DIED ] && ok "...and one with $room is not" || ko "with $room available the line reads /$(cat "$TMP/room.out")/"
done
touch -t 202001010000 "$d"; : > "$TMP/then"; touch -t 202001010001 "$TMP/then"
"$BG" wait "$d" --within 0 > /dev/null 2>&1
[ "$d" -nt "$TMP/then" ] && ko "a wait moved the run directory's mtime" || ok "a wait leaves the run directory's mtime as it was"
# The stop marker (ludics-lite#638): the same dead pid reads STOPPED once a stop has marked it, and
# an rc beside the marker still wins.
: > "$d/stopped"
expect "a dead pid with no rc and a stop's marker reads STOPPED (exit 7), not DIED" 7 \
  'STOPPED by bg-run.sh stop before the command returned' -- "$BG" wait "$d" --within 0
expect "...and stop there signals nothing (NOT RUNNING: STOPPED)" 1 'NOT RUNNING: STOPPED' -- "$BG" stop "$d"
printf '143\n' > "$d/rc"
expect "an rc beside a stop's marker reads rc: the command returned" 0 'rc=143' -- "$BG" wait "$d" --within 0
# A live process that has taken the wrapper's pid since, leading a group of its own, is another
# process (its start time differs), and its group is not the run's: STOPPED, not RUNNING.
set -m
sleep 30 &
sp=$!
set +m
bg_note "$sp"
d="$TMP/stopped-reused"; mkdir -p "$d"
printf '%s\n%s\n' "$sp" 'ThuJan100:00:001970' > "$d/pid"; cp "$d/pid" "$d/cpid"; : > "$d/stopped"
expect "a stopped run whose wrapper pid a new group leader has taken reads STOPPED" 7 STOPPED -- "$BG" wait "$d" --within 0
kill -9 "$sp" 2>/dev/null; { wait "$sp"; } 2>/dev/null

# --- spawn: new plus a detached start, in one call that returns ------------------------------------
p="$TMP/spawned"
# The command waits on a gate file, so the spawn is shown returning while it still runs.
expect "spawn returns while its command runs, printing the run directory new allocates" 0 "$p/run-1" -- \
  "$BG" spawn "$p" -- sh -c 'while [ ! -e "$0" ]; do sleep 0.1; done; printf "%s\n" "$@"; exit 5' "$TMP/spawn-gate" 'a b' '$HOME'
[ "$out" = "$p/run-1" ] && ok "...and prints that path and nothing else" || ko "spawn printed: $out"
d="$p/run-1"
for f in pid cpid; do [ -s "$d/$f" ] && bg_note "$(head -n 1 "$d/$f")"; done
[ -s "$d/pid" ] && ok "...having waited for the start to publish its pid" || ko "spawn returned before the claim: $(ls -A "$d")"
expect "a wait on a spawned run that is still going reads RUNNING" 3 RUNNING -- "$BG" wait "$d" --within 0
: > "$TMP/spawn-gate"
expect "...and its status once it finishes (rc=5)" 0 'rc=5' -- "$BG" wait "$d" --within 20
[ "$(cat "$d/log")" = "$(printf '%s\n' 'a b' '$HOME')" ] && ok "...with its arguments passed through intact, in its log" \
  || ko "the spawned run logged: $(cat "$d/log")"
[ "$(ls -A "$d" | tr '\n' ' ')" = ".made cpid log pid rc " ] && ok "...in the directory layout start writes, and nothing else" \
  || ko "the spawned directory holds: $(ls -A "$d" | tr '\n' ' ')"
expect "a second spawn takes the next directory" 0 "$p/run-2" -- "$BG" spawn "$p" -- true
expect "...and reads its own status" 0 'rc=0' -- "$BG" wait "$p/run-2" --within 20
expect "usage: spawn refuses a relative parent" 2 'absolute' -- "$BG" spawn rel/parent -- true
[ ! -e rel ] && ok "...and creates nothing" || ko "a relative spawn created ./rel"
expect "usage: spawn without -- is refused" 2 'usage:' -- "$BG" spawn "$TMP/u5" true
expect "usage: spawn with no command is refused" 2 'usage:' -- "$BG" spawn "$TMP/u5" --
[ ! -e "$TMP/u5" ] && ok "...and creates nothing" || ko "a refused spawn created its parent"
# --in: the run's name is on record first, and a retry over it starts nothing (ludics#2415).
d=$("$BG" new "$TMP/in")
expect "spawn --in runs in the directory new printed, and prints it" 0 "$d" -- \
  "$BG" spawn --in "$d" -- sh -c 'echo first >> "$0"; exec sleep 300' "$TMP/in.ran"
[ "$out" = "$d" ] && ok "...and nothing else" || ko "spawn --in printed: $out"
expect "...where a wait reads the run" 3 RUNNING -- "$BG" wait "$d" --within 0
expect "...a second spawn --in there prints it again" 0 "$d" -- "$BG" spawn --in "$d" -- sh -c 'echo second >> "$0"' "$TMP/in.ran"
expect "...leaving the live run as it was" 3 RUNNING -- "$BG" wait "$d" --within 0
expect "...and stop ends it, a group of its own" 0 STOPPED -- "$BG" stop "$d"
expect "a spawn --in over an ended run prints it too" 0 "$d" -- "$BG" spawn --in "$d" -- sh -c 'echo third >> "$0"' "$TMP/in.ran"
sleep 1 # a start that wrongly ran would have written its word by now
[ "$(cat "$TMP/in.ran")" = first ] && ok "...and only the first command ever ran" || ko "spawn --in ran: $(cat "$TMP/in.ran")"
mkdir "$TMP/in/other"
expect "spawn --in refuses a directory new did not allocate" 2 'was not allocated by new' -- "$BG" spawn --in "$TMP/in/other" -- true
expect "...and an absent one" 2 'was not allocated by new' -- "$BG" spawn --in "$TMP/in/absent" -- true
mkdir "$TMP/in/hold"; echo 4242 > "$TMP/in/hold/pid"
expect "...and another tool's record that holds a pid" 2 'was not allocated by new' -- "$BG" spawn --in "$TMP/in/hold" -- true
[ "$(ls -A "$TMP/in/hold"):$(cat "$TMP/in/hold/pid")" = pid:4242 ] && [ ! -e "$TMP/in/absent" ] && [ -z "$(ls -A "$TMP/in/other")" ] && ok "...writing nothing" || ko "a refused spawn --in wrote: $(ls -A "$TMP/in" "$TMP/in/other")"
expect "usage: spawn --in refuses a relative directory" 2 'absolute' -- "$BG" spawn --in rel/dir -- true
expect "usage: spawn --in without -- is refused" 2 'usage:' -- "$BG" spawn --in "$d" true
: > "$TMP/spawn-file"
expect "spawn under a parent that is a file is an error, and starts nothing" 2 'cannot create' -- "$BG" spawn "$TMP/spawn-file" -- true

# --- the command's signal dispositions (ludics-lite#524) ---------------------------------------------
# A command that signals itself dies of it only where the signal is at its default disposition: an
# ignored one is survived, and the command says so. Each spawn is made from a subshell that ignores
# all four, so every one is inherited ignored and only the reset can undo it; the control is a copy
# with the reset emptied, whose command must survive each.
printf '%s\n' '#!/bin/sh' 'kill -"$1" $$' 'sleep 1' 'echo "survived $1"' > "$TMP/selfsig.sh"
sig_spawn() { # <script> <parent> <SIG>: the run directory, spawned with all four signals ignored
  ( trap '' INT QUIT HUP TERM; "$1" spawn "$2" -- sh "$TMP/selfsig.sh" "$3" )
}
for sc in INT:130 QUIT:131 HUP:129 TERM:143; do
  sig=${sc%%:*} want=${sc#*:}
  d=$(sig_spawn "$BG" "$TMP/sig-$sig" "$sig")
  expect "a spawned command sees $sig at its default disposition, though its caller ignored it (rc=$want)" 0 "rc=$want" -- \
    "$BG" wait "$d" --within 20
  contains "$(cat "$d/log" 2>/dev/null)" survived && ko "...but it survived $sig: $(cat "$d/log")" \
    || ok "...and did not survive it"
done
fresh sig-start
bg_start "$d" sh "$TMP/selfsig.sh" INT
expect "a command under a start launched with & (INT ignored) dies of INT too (rc=130)" 0 'rc=130' -- \
  "$BG" wait "$d" --within 20
sed "s|^reset_signals='INT QUIT HUP TERM'$|reset_signals=''|" "$BG" > "$COPIES/noreset.sh"
chmod +x "$COPIES/noreset.sh"
if cmp -s "$BG" "$COPIES/noreset.sh"; then
  ko "control: the patch found no reset_signals line to empty in $BG"
else
  for sig in INT QUIT HUP TERM; do
    d=$(sig_spawn "$COPIES/noreset.sh" "$TMP/sig-control-$sig" "$sig")
    "$BG" wait "$d" --within 20 > /dev/null 2>&1
    contains "$(cat "$d/log" 2>/dev/null)" "survived $sig" && ok "control: without the reset, the command survives $sig" \
      || ko "control: without the reset the command did not survive $sig ($(cat "$d/rc" 2>/dev/null)), so the case above proves nothing"
  done
fi

# --- stop: a spawned run's whole tree (ludics-lite#510) ---------------------------------------------
# The command leaves a grandchild behind a subshell that has already exited, so the grandchild is
# reparented out of the run's process tree. The caller, which spawns and stops, gets a process
# group of its own (set -m), so a stop that wrongly signalled its caller's group would end that
# caller -- what the case checks -- and not this suite.
printf '%s\n' '#!/bin/sh' '( sh -c '"'"'echo $$ > "$0"; exec sleep 300'"'"' "$1" & )' 'exec sleep 300' > "$TMP/tree.sh"
printf '%s\n' '#!/bin/bash' 'd=$("$1" spawn "$2" -- sh "$3" "$4") || exit 9' 'echo "dir $d"' \
  'i=0; while [ ! -s "$4" ] && [ "$i" -lt 50 ]; do sleep 0.2; i=$((i + 1)); done' \
  '"$1" stop "$d"; echo "stop-rc $?"' 'echo caller-survived' > "$TMP/stopper.sh"
set -m
bash "$TMP/stopper.sh" "$BG" "$TMP/stop" "$TMP/tree.sh" "$TMP/stop.gc" > "$TMP/stopper.out" 2>&1 &
sp=$!
set +m
bg_note "$sp"
wait "$sp"; sprc=$?
sout=$(cat "$TMP/stopper.out")
d=$(sed -n 's/^dir //p' "$TMP/stopper.out")
gc=$(cat "$TMP/stop.gc" 2>/dev/null)
[ -n "$gc" ] && bg_note "$gc"
[ "$sprc" -eq 0 ] && contains "$sout" caller-survived && contains "$sout" 'stop-rc 0' \
  && contains "$sout" "STOPPED $d: process group" \
  && ok "stop ends a live spawned run (STOPPED, exit 0), and its caller survives it" \
  || ko "the stopper exited $sprc -- $sout"
gone=false
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  case $(ps -o stat= -p "${gc:-99999999}" 2>/dev/null) in ''|Z*) gone=true; break ;; esac
  sleep 0.2
done
[ -n "$gc" ] && $gone && ok "...a grandchild behind an exited subshell included" \
  || ko "the grandchild (${gc:-never recorded}) outlived the stop"
expect "...and a wait there reads STOPPED (exit 7), not DIED (ludics-lite#638)" 7 \
  'STOPPED by bg-run.sh stop before the command returned' -- "$BG" wait "$d" --within 5
[ "$(ls -A "$d" | tr '\n' ' ')" = ".made cpid log pid stopped " ] && ok "...its marker the one file the stop added" \
  || ko "the stopped directory holds: $(ls -A "$d" | tr '\n' ' ')"
expect "a second stop there signals nothing (NOT RUNNING, exit 1)" 1 'NOT RUNNING: STOPPED' -- "$BG" stop "$d"
# A stop ended inside its grace (ludics-lite#638): the command leaves a TERM-ignoring grandchild
# behind an exited subshell, the stop is killed once the wrapper is gone, and the grandchild is
# the remnant. A wait then reads RUNNING -- not DIED, since the marker went in before the signal,
# and not STOPPED, since a member of the group is left -- and a second stop ends it.
printf '%s\n' '#!/bin/sh' '( sh -c '"'"'trap "" TERM; echo $$ > "$0"; while :; do sleep 1; done'"'"' "$1" & )' 'exec sleep 300' > "$TMP/stubborn-tree.sh"
d=$("$BG" spawn "$TMP/remnant" -- sh "$TMP/stubborn-tree.sh" "$TMP/remnant.gc")
until_file "$TMP/remnant.gc" 10
rgc=$(cat "$TMP/remnant.gc" 2>/dev/null); bg_note "$rgc"
rw=$(head -n 1 "$d/pid" 2>/dev/null)
env BG_RUN_STOP_GRACE=60 "$BG" stop "$d" > "$TMP/remnant.stop" 2>&1 &
rs=$!; bg_note "$rs"
# A wrapper a non-reaping PID 1 leaves a zombie has exited, as bg-run.sh's own `running` reads it.
proc_live() {
  kill -0 "$1" 2>/dev/null || return 1
  case $(ps -o stat= -p "$1" 2>/dev/null | tr -d ' ') in Z*|X*) return 1 ;; esac # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
  return 0
}
i=0
while proc_live "${rw:-99999999}" && [ "$i" -lt 50 ]; do sleep 0.2; i=$((i + 1)); done
kill -9 "$rs" 2>/dev/null; { wait "$rs"; } 2>/dev/null
if [ -n "$rgc" ] && proc_live "$rgc" && ! proc_live "${rw:-99999999}"; then
  expect "a stop ended in its grace leaves a remnant that reads RUNNING, not DIED or STOPPED" 3 RUNNING -- \
    "$BG" wait "$d" --within 0
  expect "...and a second stop ends the remnant" 0 'TERM, then KILL after 1 s' -- env BG_RUN_STOP_GRACE=1 "$BG" stop "$d"
  case $(ps -o stat= -p "$rgc" 2>/dev/null) in ''|Z*) ok "...the grandchild included" ;;
    *) ko "the remnant grandchild ($rgc) outlived the second stop" ;; esac
  expect "...after which the run reads STOPPED" 7 STOPPED -- "$BG" wait "$d" --within 0
else
  ko "the remnant fixture did not stage (wrapper ${rw:-none}, grandchild ${rgc:-none}) -- $(cat "$TMP/remnant.stop")"
fi
# A command that ignores TERM gets KILL after the grace.
d=$("$BG" spawn "$TMP/stubborn" -- sh -c 'trap "" TERM; : > "$0"; while :; do sleep 1; done' "$TMP/stubborn.ready")
until_exists "$TMP/stubborn.ready" 10
c=$(head -n 1 "$d/cpid" 2>/dev/null); bg_note "$c"
expect "stop sends KILL to a command that ignores TERM, after BG_RUN_STOP_GRACE" 0 'TERM, then KILL after 1 s' -- \
  env BG_RUN_STOP_GRACE=1 "$BG" stop "$d"
sleep 0.5
case $(ps -o stat= -p "${c:-99999999}" 2>/dev/null) in ''|Z*) ok "...and the command is gone" ;;
  *) ko "the TERM-ignoring command ($c) outlived the KILL" ;; esac
# THE GRACES (ludics#827): a start records the run's stop grace as its pid's third line, the runner
# grace of its own environment plus 25 (35 s with none), and a stop with no BG_RUN_STOP_GRACE gives
# the run that recorded grace, not one its own environment derives -- staged at 1 s here, and the
# stop's environment holding a FLEET_RUNNER_GRACE that is not even a number. The control: with the
# record taken out, the stop reads its own environment's input, and refuses that one, exit 2,
# signalling nothing.
d=$(env -u FLEET_RUNNER_GRACE "$BG" spawn "$TMP/recorded" -- sh -c 'trap "" TERM; : > "$0"; while :; do sleep 1; done' "$TMP/recorded.ready")
until_exists "$TMP/recorded.ready" 10
c=$(head -n 1 "$d/cpid" 2>/dev/null); bg_note "$c"
[ "$(sed -n 3p "$d/pid")" = 35 ] && ok "a start with no FLEET_RUNNER_GRACE records a 35 s stop grace in its pid" \
  || ko "the pid's third line is $(sed -n 3p "$d/pid" | od -c | head -n 2)"
sed -n 1,2p "$d/pid" > "$TMP/recorded.pid2"
cp "$TMP/recorded.pid2" "$d/pid"
expect "a stop with no recorded grace reads its own environment's input, and refuses one that is not a number" 2 \
  "FLEET_RUNNER_GRACE must be a whole number" -- env -u BG_RUN_STOP_GRACE FLEET_RUNNER_GRACE=soon "$BG" stop "$d"
expect "...signalling nothing: the run still reads RUNNING" 3 RUNNING -- "$BG" wait "$d" --within 0
[ ! -e "$d/stopped" ] && ok "...and writing no marker" || ko "the refused stop left a marker: $(cat "$d/stopped")"
{ cat "$TMP/recorded.pid2"; echo 1; } > "$d/pid"
expect "with a grace recorded, the stop gives the run that grace whatever its own environment says" 0 'TERM, then KILL after 1 s' -- \
  env -u BG_RUN_STOP_GRACE FLEET_RUNNER_GRACE=soon "$BG" stop "$d"
sleep 0.5
case $(ps -o stat= -p "${c:-99999999}" 2>/dev/null) in ''|Z*) ok "...and the command is gone" ;;
  *) ko "the TERM-ignoring command ($c) outlived the recorded grace's KILL" ;; esac
# The run's tree outside the wrapper's group (wave-20261031 post-1-task-16, ahrefs/ocannl#1727):
# the shape of `execution slot --bg` around a test runner. The command starts a batch in a session
# of its own (as the slot does), and the batch a child that leads a group of its own (as the
# runner's phases do), ignores TERM and holds a lock (the worktree's run lock) -- the escapee a
# group kill of the wrapper's group never reaches, which outlived such a stop and refused the next
# batch in that worktree. The stop finds it through its parents before signalling, KILLs it after
# the grace, and only then says STOPPED; the lock is free. The control is a copy without the walk
# through the parents, which leaves the escapee holding the lock behind a STOPPED.
cat > "$TMP/escapee.pl" <<'EOF'
use Fcntl qw(:flock);
open my $f, '>>', $ARGV[0] or die "escapee: $!";
flock($f, LOCK_EX) or die "escapee: $!";
$SIG{TERM} = 'IGNORE';
setpgrp(0, 0);
open my $p, '>', "$ARGV[1].tmp" or die "escapee: $!";
print $p "$$\n";
close $p;
rename "$ARGV[1].tmp", $ARGV[1];
sleep 1 while 1;
EOF
printf '%s\n' '#!/bin/sh' 'perl "$1" "$2" "$3" &' 'exec sleep 300' > "$TMP/batch.sh"
printf '%s\n' '#!/bin/sh' 'perl -MPOSIX -e '"'"'POSIX::setsid(); exec @ARGV'"'"' sh "$1" "$2" "$3" "$4" &' 'exec sleep 300' \
  > "$TMP/slot-shaped.sh"
# escape_spawn <bg-run.sh> <name>: spawns the fixture under $TMP/<name>; d, the run, esc, the
# escapee's pid once it holds the lock (empty if it never did), lock, the lock file.
escape_spawn() {
  lock="$TMP/$2.lock"
  d=$("$1" spawn "$TMP/$2" -- sh "$TMP/slot-shaped.sh" "$TMP/batch.sh" "$TMP/escapee.pl" "$lock" "$TMP/$2.esc")
  esc=
  until_file "$TMP/$2.esc" 10 && esc=$(cat "$TMP/$2.esc") && bg_note "$esc"
}
# lock_free <file>: 0 when no process holds its flock.
lock_free() { perl -e 'use Fcntl qw(:flock); open my $f, ">>", $ARGV[0] or exit 2; exit(flock($f, LOCK_EX | LOCK_NB) ? 0 : 1)' "$1"; }
escape_spawn "$BG" escape
if [ -n "$esc" ] && ! lock_free "$lock"; then
  expect "stop ends the run's groups outside the wrapper's: a TERM-ignoring escapee is KILLed after the grace" 0 \
    "outside it (TERM, then KILL after 1 s)" -- env BG_RUN_STOP_GRACE=1 "$BG" stop "$d"
  contains "$out" "STOPPED $d: process group $(head -n 1 "$d/pid") and the run's groups " \
    && ok "...naming the wrapper's group and the others" || ko "the stop's line: $out"
  case $(ps -o stat= -p "$esc" 2>/dev/null) in ''|Z*) ok "...the escapee is gone" ;;
    *) ko "the escapee ($esc) outlived the stop" ;; esac
  lock_free "$lock" && ok "...and the lock it held is free" || ko "the stopped run's lock is still held"
  expect "...after which a wait reads STOPPED" 7 STOPPED -- "$BG" wait "$d" --within 0
  [ "$(grep -c '^process group ' "$d/stopped")" -ge 3 ] && ok "...its marker naming every group of the tree" \
    || ko "the marker: $(cat "$d/stopped")"
else
  ko "the escapee fixture did not stage (escapee ${esc:-none}) -- $(cat "$d/log" 2>/dev/null)"
fi
kill -9 "${esc:-99999999}" 2>/dev/null
# The control: no walk through the parents (only the wrapper's group is seen), the pre-fix reach.
sed 's/|| !((pg\[q\] in inside) || (pp\[q\] in tree))) continue$/|| !(pg[q] in inside)) continue/' "$BG" > "$COPIES/nowalk.sh"
chmod +x "$COPIES/nowalk.sh"
if cmp -s "$BG" "$COPIES/nowalk.sh"; then
  ko "control: the patch found no walk through the parents in $BG"
else
  escape_spawn "$COPIES/nowalk.sh" escape-control
  if [ -n "$esc" ]; then
    env BG_RUN_STOP_GRACE=1 "$COPIES/nowalk.sh" stop "$d" > /dev/null 2>&1
    sleep 0.5
    cw=$("$COPIES/nowalk.sh" wait "$d" --within 0 2>&1)
    if proc_live "$esc" && ! lock_free "$lock" && contains "$cw" STOPPED; then
      ok "control: without the walk, the escapee outlives the stop, holding the lock behind a STOPPED"
    else
      ko "control: without the walk the escapee did not outlive the stop, so the cases above prove nothing"
    fi
  else
    ko "control: the escapee fixture did not stage -- $(cat "$d/log" 2>/dev/null)"
  fi
  # The control's stop leaves the batch's session too: its `sleep 300`, the escapee's parent,
  # would hold whatever the suite's caller handed it (a leg's lock, a slot) for five minutes.
  bp=$(ps -o ppid= -p "${esc:-99999999}" 2>/dev/null | tr -d ' ') # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
  kill -9 "${esc:-99999999}" 2>/dev/null
  case $bp in ''|*[!0-9]*|0|1) ;; *) kill -9 "$bp" 2>/dev/null ;; esac
fi
# A stop ended inside its grace once the wrapper's group is gone, the escapee left: a wait reads
# RUNNING while it holds the lock (the marker names its group), not STOPPED, and a second stop ends
# it, after which the lock is free and the run reads STOPPED.
escape_spawn "$BG" escape-remnant
if [ -n "$esc" ]; then
  ew=$(head -n 1 "$d/pid" 2>/dev/null); ec=$(head -n 1 "$d/cpid" 2>/dev/null)
  env BG_RUN_STOP_GRACE=60 "$BG" stop "$d" > "$TMP/escape-remnant.stop" 2>&1 &
  rs=$!; bg_note "$rs"
  i=0
  while { proc_live "${ew:-99999999}" || proc_live "${ec:-99999999}"; } && [ "$i" -lt 50 ]; do sleep 0.2; i=$((i + 1)); done
  sleep 0.5
  kill -9 "$rs" 2>/dev/null; { wait "$rs"; } 2>/dev/null
  if proc_live "$esc" && ! proc_live "${ew:-99999999}" && ! lock_free "$lock"; then
    expect "a stop ended in its grace with only the escapee left: a wait reads RUNNING while it holds the lock" 3 RUNNING -- \
      "$BG" wait "$d" --within 0
    expect "...a second stop ends it" 0 'TERM, then KILL after 1 s' -- env BG_RUN_STOP_GRACE=1 "$BG" stop "$d"
    case $(ps -o stat= -p "$esc" 2>/dev/null) in ''|Z*) ok "...the escapee included" ;;
      *) ko "the escapee ($esc) outlived the second stop" ;; esac
    lock_free "$lock" && ok "...the lock is free" || ko "the lock is still held after the second stop"
    expect "...and the run reads STOPPED" 7 STOPPED -- "$BG" wait "$d" --within 0
  else
    ko "the escape remnant did not stage (wrapper ${ew:-none}, escapee $esc) -- $(cat "$TMP/escape-remnant.stop")"
  fi
else
  ko "the escape remnant fixture did not stage -- $(cat "$d/log" 2>/dev/null)"
fi
kill -9 "${esc:-99999999}" 2>/dev/null
# Where ps cannot list every process (`ps -A` refused, as a minimal ps may), the tree is the
# wrapper's group alone, judged as before: a live run is still stopped, and then reads STOPPED.
mkdir -p "$TMP/nops"
printf '%s\n' '#!/bin/sh' 'for a do [ "$a" = -A ] && exit 1; done' 'exec /bin/ps "$@"' > "$TMP/nops/ps"
chmod +x "$TMP/nops/ps"
d=$("$BG" spawn "$TMP/stop-nops" -- sleep 300)
if until_file "$d/cpid" 10; then
  bg_note "$(head -n 1 "$d/cpid")"
  expect "without ps -A, stop still ends a live run" 0 "STOPPED $d: process group" -- \
    env PATH="$TMP/nops:$PATH" BG_RUN_STOP_GRACE=1 "$BG" stop "$d"
  expect "...which then reads STOPPED" 7 STOPPED -- env PATH="$TMP/nops:$PATH" "$BG" wait "$d" --within 0
else
  ko "the ps-less fixture never published its cpid"
fi
# Nothing to stop: a finished run, one never started, a pid reused by another process.
d=$("$BG" spawn "$TMP/stop-done" -- true)
"$BG" wait "$d" --within 20 > /dev/null
expect "stop on a finished run signals nothing (exit 1)" 1 'NOT RUNNING: rc=0' -- "$BG" stop "$d"
fresh stop-never
expect "stop on a directory no start has claimed signals nothing" 1 'NOT RUNNING: STARTING' -- "$BG" stop "$d"
sleep 30 &
sp=$!; bg_note "$sp"
d="$TMP/stop-reused"; mkdir -p "$d"
printf '%s\n%s\n' "$sp" 'ThuJan100:00:001970' > "$d/pid"; cp "$d/pid" "$d/cpid"
expect "stop on a pid the system reused (another start time) signals nothing" 1 'NOT RUNNING: DIED' -- "$BG" stop "$d"
kill -0 "$sp" 2>/dev/null && ok "...and the process that now has that pid runs on" || ko "stop killed the unrelated process $sp"
kill -9 "$sp" 2>/dev/null; { wait "$sp"; } 2>/dev/null
# A run started by `start` in a group it does not lead (here the group of a shell started with
# set -m, standing in for a harness task) has no group of its own: refused, and it runs on.
fresh stop-start
set -m
sh -c '"$0" start "$1" -- sleep 300; :' "$BG" "$d" > /dev/null 2>&1 &
par=$!
set +m
bg_note "$par"
if until_file "$d/cpid" 10; then
  bg_note "$(head -n 1 "$d/pid")" "$(head -n 1 "$d/cpid")"
  expect "stop refuses a start-launched run that shares its caller's group (exit 2)" 2 'no process group of its own' -- \
    "$BG" stop "$d"
  expect "...which runs on (RUNNING)" 3 RUNNING -- "$BG" wait "$d" --within 0
  kill -0 "$par" 2>/dev/null && ok "...as does the shell that started it" || ko "the refused stop ended the starting shell"
else
  ko "the start-launched fixture never published its cpid"
fi
kill -9 -- "-$par" 2>/dev/null; { wait "$par"; } 2>/dev/null
expect "usage: stop refuses a relative directory" 2 'absolute' -- "$BG" stop rel/dir
expect "usage: stop with no directory is refused" 2 'usage:' -- "$BG" stop
expect "usage: a BG_RUN_STOP_GRACE that is not a number is refused" 2 'whole number' -- \
  env BG_RUN_STOP_GRACE=soon "$BG" stop "$TMP/stop-never/run-1"

# --- usage -------------------------------------------------------------------------------------------
expect "usage: start refuses a relative directory" 2 'absolute' -- "$BG" start rel/dir -- true
[ ! -e rel ] && ok "...and creates nothing" || ko "a relative start created ./rel"
expect "usage: wait refuses a relative directory" 2 'absolute' -- "$BG" wait rel/dir --within 0
expect "usage: start without -- is refused" 2 'usage:' -- "$BG" start "$TMP/u1" true
[ ! -e "$TMP/u1" ] && ok "...and creates nothing" || ko "a start without -- created its directory"
expect "usage: start with no command is refused" 2 'usage:' -- "$BG" start "$TMP/u2" --
expect "usage: a --within that is not a number is refused" 2 'whole number' -- "$BG" wait "$TMP/u3" --within soon
expect "a zero-padded --within is decimal, not octal (08 is no arithmetic error)" 0 'rc=0' -- \
  "$BG" wait "$fin0" --within 08
expect "...and so are zero-padded BG_RUN_POLL and BG_RUN_START_GRACE" 4 STARTING -- \
  env BG_RUN_POLL=01 BG_RUN_START_GRACE=09 "$BG" wait "$TMP/padded" --within 02
expect "usage: no subcommand is refused" 2 'usage:' -- "$BG"
expect "usage: --help prints the synopsis" 0 'bg-run.sh start <dir> --' -- "$BG" --help
expect "...and names new" 0 'bg-run.sh new   <parent>' -- "$BG" --help
expect "...and spawn" 0 'bg-run.sh spawn <parent> -- <cmd>' -- "$BG" --help
expect "...and stop" 0 'bg-run.sh stop  <dir>' -- "$BG" --help
expect "usage: new refuses a relative parent" 2 'absolute' -- "$BG" new rel/parent
[ ! -e rel ] && ok "...and creates nothing" || ko "a relative new created ./rel"
expect "usage: new with no parent is refused" 2 'usage:' -- "$BG" new
expect "usage: new with a second argument is refused" 2 'usage:' -- "$BG" new "$TMP/u4" extra
[ ! -e "$TMP/u4" ] && ok "...and creates nothing" || ko "a refused new created its parent"

# --- through zsh, the way the Bash tool issues it ------------------------------------------------------
if command -v zsh > /dev/null 2>&1; then
  fresh zsh
  # shellcheck disable=SC2016 # the single quotes are zsh's to expand
  zsh -fc '"$0" start "$1" -- printf "%s\n" "owner/repo#12" "a b" "\$HOME"' "$BG" "$d" > /dev/null 2>&1 &
  bg_note "$!"
  expect "zsh: a start issued through zsh -c finishes (rc=0)" 0 'rc=0' -- "$BG" wait "$d" --within 20
  [ "$(cat "$d/log")" = "$(printf '%s\n' 'owner/repo#12' 'a b' '$HOME')" ] \
    && ok "...with its arguments passed through intact" || ko "zsh start logged: $(cat "$d/log")"
else
  echo "SKIP: zsh is not installed; the zsh -c start is not exercised here"
fi

echo
echo "$pass passed, $fail failed"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

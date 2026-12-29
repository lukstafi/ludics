#!/usr/bin/env bash
# Exercises wake-lab-idle.sh against a fake wake-lab.sh and a fake ssh -- no lab box is reached.
# The fake ssh runs the script's OWN probe text under a fake loginctl, with /proc and the cgroup
# tree replaced by fixtures, so the session, process and load reading is the real one. The Windows probe is PowerShell
# over CIM, which no CI runner here can run: a fake powershell answers a fixture line in its
# place, with the CR a Windows box ends lines with, and only checks that the script's probe text
# reached its stdin. What that text reads on a real box is checked by hand on elite.
#
# What it pins:
#   - which boxes a bare run looks at: exactly those with an idle_sleep_after_of row, and a named
#     box without one is reported and left alone;
#   - the quiet clock: the first quiet run starts it, runs inside the period keep it, a run past
#     the period sleeps the box and clears it, an unparsable or old one-value state file restarts
#     it, and two runs further apart than the gap bound restart it rather than counting the gap;
#   - every busy signal clears the clock and sleeps nothing: each status field off its quiet value
#     (a `?` included), another live user session, a load over the bound, an unanswered probe, a
#     probe past its deadline, a failed session listing, a session whose class does not read, an
#     endpoint row with no linux alias -- with the probe's own session, a closing one and non-user
#     classes as the controls that are not counted;
#   - only a positively locked local desktop is skipped, and only without a claude in its user's
#     slice, including programs outside the session scope: one seen in either of two reads, by
#     its name or its command line alone; a process that did not read counts unless /proc shows that
#     it ended;
#   - an ssh session holding only the Claude app's idle plumbing is not counted, and the same one is
#     with a `claude` or any other process beside it, a near miss of each recognised form, no app
#     server, a child cgroup, a process or scope that does not read, or a process list that does
#     not settle; a closing session is counted for a claude, for any process under the app's
#     detached server, or when any read of its scope fails (a confirming one included, and a scope
#     that is there and does not read), and not when a search of its directory finds no such scope;
#     how ls quotes a name changes nothing; the busy line names each counted session;
#   - <box>.json: parseable, its fields for a quiet, busy, not-up, parked and refused run, and its
#     sessions, null when the probe was not read;
#   - a box not up on native Linux is left alone and its clock cleared;
#   - a sleep wake-lab refuses clears the clock; --dry-run never sleeps;
#   - a WSL box (kind_of says wsl): the same clock ending in `down` and never `sleep`; the probe
#     over its lan alias, or its win alias when lan is not up, has no alias or prints no probe
#     line, on an unshared connection; every
#     busy signal -- each status field off its quiet value (a guest that answers, neither Windows
#     alias up), no alias on the endpoint row for the route that is up, a logged-in user, another
#     ssh connection, a running guest, a load over the bound, each probe field reading `?` or
#     missing, an unanswered probe and one past its deadline; left alone when not up on Windows;
#     a refused `down` clears the clock; and a site file with no kind_of reads every box as
#     native Linux;
#   - a WSL box under a hold (ludics#1727): `unhold` and then `down` after a period under one hold
#     text, a changed, new, gone or unrecorded hold restarting the clock; every busy signal of that
#     list, a lane lock on any box and each process form of the guest included, the guest probe
#     being the script's own text over a fixture /proc; a signal gone at the next look is not one;
#     the reading before the release and the one before `down`, each stopping what follows; and an
#     `unhold` that fails, which ends in no `down`;
#   - the usage exits: no site file, a site file without idle_sleep_after_of, an unknown option.
set -u
{
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/wake-lab-idle.XXXXXX") || exit 1
tmp=$(CDPATH= cd "$tmp" && pwd -P) || exit 1
SUITE_AT_FOOT=""
suite_foot() {
  [ "$1" -ne 0 ] || [ -n "${SUITE_AT_FOOT:-}" ] || {
    printf '%s\n' "FAIL: the suite exited 0 before its foot, so its cases did not all run (ludics#925)" >&2
    exit 1
  }
}
trap 'suite_rc=$?; rm -rf "$tmp"; suite_foot "$suite_rc"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); printf 'PASS: %s\n' "$*"; }
ko() { fail=$((fail + 1)); printf 'FAIL: %s\n' "$*"; }
contains() { case "$1" in *"$2"*) return 0 ;; *) return 1 ;; esac; }

IDLE=$here/wake-lab-idle.sh
mkdir -p "$tmp/bin"
cat >"$tmp/hosts.sh" <<'HOSTS'
kind_of() { case "$1" in rog|minix) echo linux ;; elite) echo wsl ;; *) return 1 ;; esac; }
idle_sleep_after_of() { case "$1" in rog) echo "${FAKE_QUIET:-1800}" ;; bad) echo soon ;; *) return 1 ;; esac; }
HOSTS
# The WSL cases' site file: elite alone has a row, so their bare runs look at nothing else.
cat >"$tmp/hosts-wsl.sh" <<'HOSTS'
kind_of() { case "$1" in rog|minix) echo linux ;; elite) echo wsl ;; *) return 1 ;; esac; }
idle_sleep_after_of() { case "$1" in elite) echo 1800 ;; *) return 1 ;; esac; }
HOSTS
# The fake wake-lab: `status` prints FAKE_STATUS as the box's line, `endpoint-map` the rows below
# (FAKE_NO_ALIAS drops rog's linux alias and elite's lan alias, FAKE_NO_WSL elite's wsl alias,
# FAKE_NO_MAP every row of the plain map's second reading, or of its FAKE_MAP_NTH), `sleep` exits FAKE_SLEEP_RC and `down` FAKE_DOWN_RC. Every call is logged.
# FAKE_STATUS_LATER is elite's line from its second status on. With FAKE_HOLD, the text of a hold on elite, `status` names it under the line (FAKE_HOLD_LATER from
# the second whole-lab status on), a status of no box gives every box's line, rog's as FAKE_ROG, and
# `unhold` exits FAKE_UNHOLD_RC, after which elite's line is FAKE_STATUS_AFTER and its hold's text
# FAKE_HOLD_AFTER, and from the second status after it on the line is FAKE_STATUS_END, where given.
# Status number FAKE_STATUS_FAILS prints it all and then fails. FAKE_NO_MAP=cut prints elite's row
# before that failure.
cat >"$tmp/wake-lab.sh" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_CALLS"
case "$1" in
  status)
    [ "$(grep -cx 'status elite' "$FAKE_CALLS")" -lt 2 ] || FAKE_STATUS=${FAKE_STATUS_LATER:-$FAKE_STATUS}
    if grep -q '^unhold ' "$FAKE_CALLS"; then
      [ "$(sed '1,/^unhold /d' "$FAKE_CALLS" | grep -c '^status')" -lt 2 ] || FAKE_STATUS_AFTER=${FAKE_STATUS_END:-$FAKE_STATUS_AFTER}
      FAKE_STATUS=$FAKE_STATUS_AFTER; FAKE_HOLD=${FAKE_HOLD_AFTER:-}
    elif [ "$(grep -cx status "$FAKE_CALLS")" -ge 2 ]; then FAKE_HOLD=${FAKE_HOLD_LATER:-${FAKE_HOLD:-}}; fi
    [ -n "${2:-}" ] || { [ -z "$FAKE_ROG" ] || printf 'rog    %s\n' "$FAKE_ROG"; echo '         hold lock: held by wake-lab --hold (pid 1, since 20260101T000000Z) (line written 3d04h ago)'
      echo 'minix  os=--  linux=--  lane-lock=free  hold-lock=free  reservations=0'; }
    printf '%-6s %s\n' "${2:-elite}" "$FAKE_STATUS"; echo '         lane lock: free, stale text'
    [ -z "${FAKE_HOLD:-}" ] || echo "         hold lock: held by $FAKE_HOLD (line written 2h13m ago)"
    echo
    [ "$(grep -c '^status' "$FAKE_CALLS")" != "${FAKE_STATUS_FAILS:-0}" ] || exit 1 ;;
  unhold) echo "  wsl holder released on ${*: -1} (pid 2005 killed)"; exit "${FAKE_UNHOLD_RC:-0}" ;;
  endpoint-map)
    [ -z "${FAKE_NO_MAP:-}" ] || [ -n "${2:-}" ] || [ "$(grep -cx endpoint-map "$FAKE_CALLS")" != "${FAKE_MAP_NTH:-2}" ] || { [ "$FAKE_NO_MAP" != cut ] || echo 'elite elite-nv-win elite-nv-wsl elite-lan'; exit 3; }
    if [ "${2:-}" = --roles ]; then
      if [ -n "${FAKE_NO_ALIAS:-}" ]; then echo 'rog win=rog-nv-win'; else echo 'rog linux=rog-nv-linux win=rog-nv-win'; fi
      echo 'minix linux=minix-amd-linux'
      if [ -n "${FAKE_NO_ALIAS:-}" ]; then echo 'elite win=elite-nv-win wsl=elite-nv-wsl'
      elif [ -n "${FAKE_NO_WSL:-}" ]; then echo 'elite win=elite-nv-win lan=elite-lan'
      else echo 'elite win=elite-nv-win wsl=elite-nv-wsl lan=elite-lan'; fi
    else
      echo 'rog rog-nv-linux rog-nv-win'; echo 'minix minix-amd-linux'; echo 'elite elite-nv-win elite-nv-wsl elite-lan'
    fi ;;
  sleep) echo "  sleep REFUSED on $2 by a block inhibitor"; exit "${FAKE_SLEEP_RC:-0}" ;;
  down) echo "  down REFUSED on $2: its hold lock is held"; exit "${FAKE_DOWN_RC:-0}" ;;
  *) exit 2 ;;
esac
FAKE
# The fake ssh: FAKE_SSH_DOWN=1 answers nothing (FAKE_SSH_DOWN_ALIAS: on that alias alone),
# FAKE_SSH_HANG=1 never returns; otherwise the
# probe text runs here, its /proc/loadavg read from $FAKE_LOADAVG, the rest of /proc and the cgroup
# tree from $FAKE_ROOT, and its loginctl the fake below. On elite's guest alias /proc is $FAKE_GUEST
# ($FAKE_GUEST_LATER from the second probe on, where given), and FAKE_BETWEEN runs in place of the
# probe's pause between two looks. FAKE_GUEST_RC is how that connection ends once the probe is done,
# and FAKE_LAN_RC the one over elite-lan.
cat >"$tmp/bin/ssh" <<'SSH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_SSH_CALLS"
[ "${FAKE_SSH_DOWN:-0}" = 1 ] && exit 255
case " $* " in *" ${FAKE_SSH_DOWN_ALIAS:-no such alias} "*) exit 255 ;; esac
[ "${FAKE_SSH_HANG:-0}" = 1 ] && exec sleep 30
cmd=${*: -1}
case " $* " in *' elite-nv-wsl '*)
  [ "$(grep -c elite-nv-wsl "$FAKE_SSH_CALLS")" -lt 2 ] || FAKE_GUEST=${FAKE_GUEST_LATER:-$FAKE_GUEST}
  cmd=${cmd//sleep 2/${FAKE_BETWEEN:-:}}
  bash -c "${cmd//\/proc\//$FAKE_GUEST/}"; exit "${FAKE_GUEST_RC:-$?}" ;;
esac
cmd=${cmd//\/proc\/loadavg/$FAKE_LOADAVG}
cmd=${cmd//\/sys\/fs\/cgroup/$FAKE_ROOT/cgroup}
XDG_SESSION_ID=${FAKE_OWN_SESSION:-7} bash -c "${cmd//\/proc\//$FAKE_ROOT/proc/}"; rc=$?
case " $* " in *' elite-lan '*) rc=${FAKE_LAN_RC:-$rc} ;; esac
exit "$rc"
SSH
# The fake loginctl: FAKE_SESSIONS holds "id:class:state" words; FAKE_LOGINCTL_FAIL=list fails the
# listing, =class every Class query, =blank answers one with nothing and exit 0. A property name
# omits that field, =about fails after printing the fields. The login's time is given in local
# time unless TZ asks for UTC, its leader is the pid in $FAKE_ROOT/leader-<id>.
cat >"$tmp/bin/loginctl" <<'LOGINCTL'
#!/usr/bin/env bash
[ "${FAKE_LOGINCTL_FAIL:-}" = list ] && [ "$1" = list-sessions ] && exit 1
[ "${FAKE_LOGINCTL_FAIL:-}" = class ] && [ "${4:-}" = Class ] && exit 1
[ "${FAKE_LOGINCTL_FAIL:-}" = blank ] && [ "${4:-}" = Class ] && exit 0
case "$1" in
  list-sessions) for s in $FAKE_SESSIONS; do printf '%5s 1000 lukstafi - 1 user - no -\n' "${s%%:*}"; done ;;
  show-session)
    for s in $FAKE_SESSIONS; do
      [ "${s%%:*}" = "$2" ] || continue
      rest=${s#*:}
      case "$4" in
        Class) echo "${rest%%:*}" ;;
        State) echo "${rest#*:}" ;;
        User)
          for prop in "$@"; do
            [ "$prop" = "${FAKE_LOGINCTL_FAIL:-}" ] && continue
            case "$prop" in
              User) echo User=1000 ;;
              Remote) echo "Remote=${FAKE_REMOTE:-yes}" ;;
              Type) echo "Type=${FAKE_TYPE:-tty}" ;;
              LockedHint) echo "LockedHint=${FAKE_LOCKED:-no}" ;;
            esac
          done
          if [ "${TZ:-}" = UTC ]; then echo 'Timestamp=Sun 2026-12-13 11:49:05 UTC'; else echo 'Timestamp=Sun 2026-12-13 12:49:05 CET'; fi
          echo "Leader=$(cat "$FAKE_ROOT/leader-$2" 2>/dev/null)"
          if [ "${FAKE_LOGINCTL_FAIL:-}" = about ]; then exit 1; fi ;;
      esac
    done ;;
esac
LOGINCTL
# The fake powershell, reached through the fake ssh: it keeps the stdin it was fed and answers
# FAKE_WIN_PROBE (default: a quiet box) as a Windows box would, CR before the newline. After an
# `unhold` it answers FAKE_WIN_AFTER, and from probe FAKE_WIN_NTH (default the second) on
# FAKE_WIN_LATER, where given.
cat >"$tmp/bin/powershell" <<'POWERSHELL'
#!/usr/bin/env bash
cat >"$FAKE_PS_STDIN"
! grep -q '^unhold ' "$FAKE_CALLS" || FAKE_WIN_PROBE=${FAKE_WIN_AFTER:-IDLE_PROBE load=0.34 users=0 ssh=0 guests=0}
[ "$(grep -c powershell "$FAKE_SSH_CALLS")" -lt "${FAKE_WIN_NTH:-2}" ] || [ -z "${FAKE_WIN_LATER:-}" ] || FAKE_WIN_PROBE=$FAKE_WIN_LATER
printf '%s\r\n' 'some banner a profile printed' "${FAKE_WIN_PROBE-IDLE_PROBE load=0.34 users=0 ssh=0 guests=0}"
POWERSHELL
# The fake cat: the real one, after which each process list just read has changed: FAKE_STARTS (or
# nothing) has taken the place of the pid in FAKE_ENDS, and FAKE_CHURN=1 adds a line every time.
# FAKE_REREAD_FAILS=1 reads each process list once and fails every later read.
# FAKE_EXECS is a pid that becomes a claude once its name has been read.
cat >"$tmp/bin/cat" <<'CAT'
#!/usr/bin/env bash
for f in "$@"; do
  case "${FAKE_REREAD_FAILS:-}:$f" in
    1:*/cgroup.procs) [ ! -e "$f.read" ] || exit 1; : >"$f.read" ;;
  esac
done
/bin/cat "$@" || exit
[ "${1:-}" != "$FAKE_ROOT/proc/${FAKE_EXECS:-none}/comm" ] || echo claude >"$1"
for f in "$@"; do
  case "${FAKE_ENDS:-}${FAKE_CHURN:-}:$f" in
    :*) ;;
    *:*/cgroup.procs)
      list=$(while read -r p; do if [ "$p" = "${FAKE_ENDS:-}" ]; then echo "${FAKE_STARTS:-}"; else echo "$p"; fi; done <"$f")
      { printf '%s\n' "$list" | grep .; [ -z "${FAKE_CHURN:-}" ] || echo 101; } >"$f" ;;
  esac
done
CAT
# The fake ls quotes every name, as GNU ls does under QUOTING_STYLE=c.
printf '%s\n' '#!/usr/bin/env bash' 'set -o pipefail' '/bin/ls "$@" | sed "s/.*/\"&\"/"' >"$tmp/bin/ls"
chmod +x "$tmp/bin/ls" "$tmp/wake-lab.sh" "$tmp/bin/ssh" "$tmp/bin/loginctl" "$tmp/bin/powershell" "$tmp/bin/cat"

QUIET_STATUS='router-active=0  os=linux  linux=UP  sleep-blocks=0  lane-lock=free  hold-lock=free  reservations=0'
state=$tmp/state
mkdir -p "$tmp/root/cgroup/user.slice/user-1000.slice" # a session with no scope in it is a gone one
export FAKE_CALLS=$tmp/calls FAKE_SSH_CALLS=$tmp/ssh-calls FAKE_LOADAVG=$tmp/loadavg FAKE_PS_STDIN=$tmp/ps-stdin FAKE_ROOT=$tmp/root
printf '0.05 0.10 0.12 1/700 4242\n' >"$FAKE_LOADAVG"
BASE_SESSIONS='7:user:active 1:manager-early:active 8:manager:active 9:user:closing c1:greeter:active'
T0=1800000000

# run [env assignments...] -- [args...]: the script under the fakes, its stdout+stderr in $out, rc in $rc.
run() {
  local envs=()
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do envs+=("$1"); shift; done
  [ "${1:-}" = -- ] && shift
  : >"$FAKE_CALLS"; : >"$FAKE_SSH_CALLS"
  out=$(env PATH="$tmp/bin:$PATH" WAKE_LAB_HOSTS="$tmp/hosts.sh" WAKE_LAB_IDLE_STATE="$state" \
    WAKE_LAB_IDLE_WAKE_LAB="$tmp/wake-lab.sh" FAKE_STATUS="$QUIET_STATUS" FAKE_SESSIONS="$BASE_SESSIONS" \
    WAKE_LAB_IDLE_NOW="$T0" WAKE_LAB_IDLE_PROBE_CAP=2 ${envs[@]+"${envs[@]}"} bash "$IDLE" "$@" 2>&1)
  rc=$?
}
slept() { grep -qx 'sleep rog' "$FAKE_CALLS"; }
clock() { cat "$state/rog" 2>/dev/null; }

# --- the quiet clock ---
rm -rf "$state"
run --
[ "$rc" -eq 0 ] && contains "$out" 'rog: quiet; clock started, sleeps after 1800s' && [ "$(clock)" = "$T0 $T0" ] && ! slept \
  && ok "a first quiet run starts the clock and sleeps nothing" || ko "first quiet run: rc=$rc clock=$(clock) -- $out"
grep -q '^status rog$' "$FAKE_CALLS" && ! grep -q 'minix' "$FAKE_CALLS" \
  && ok "...looking only at the box with an idle_sleep_after_of row" || ko "a bare run asked: $(cat "$FAKE_CALLS")"
run WAKE_LAB_IDLE_NOW=$((T0 + 600)) --
run WAKE_LAB_IDLE_NOW=$((T0 + 1200)) --
contains "$out" 'rog: quiet for 1200s of 1800s' && [ "$(clock)" = "$T0 $((T0 + 1200))" ] && ! slept \
  && ok "quiet runs inside the period keep the start and record the last look" || ko "inside the period: clock=$(clock) -- $out"
run WAKE_LAB_IDLE_NOW=$((T0 + 1800)) --
contains "$out" 'rog: quiet for 1800s; put to sleep (wake-lab.sh sleep rog)' && slept && [ ! -e "$state/rog" ] \
  && ok "a quiet run at the period's end sleeps the box and clears its clock" || ko "at the period's end: $out"
printf '%s %s\n' "$T0" "$T0" >"$state/rog"
run WAKE_LAB_IDLE_NOW=$((T0 + 1501)) --
contains "$out" 'the last look was 1501s ago; clock restarted' && [ "$(clock)" = "$((T0 + 1501)) $((T0 + 1501))" ] && ! slept \
  && ok "two runs further apart than the gap bound restart the clock" || ko "gap: clock=$(clock) -- $out"
printf '%s %s\n' "$T0" "$((T0 + 1300))" >"$state/rog"
run WAKE_LAB_IDLE_NOW=$((T0 + 2800)) --
slept && ok "control: a gap at the bound still counts, and the period ends" || ko "gap at the bound: $out"
for bad in garbage "$T0"; do
  printf '%s\n' "$bad" >"$state/rog"
  run WAKE_LAB_IDLE_NOW=$((T0 + 5000)) --
  contains "$out" 'clock started' && [ "$(clock)" = "$((T0 + 5000)) $((T0 + 5000))" ] && ! slept \
    && ok "a state file reading '$bad' restarts the clock rather than sleeping" || ko "state '$bad': $out"
done

# --- busy signals: each restarts the clock and sleeps nothing ---
busy_case() { # busy_case <label> <expected text> [env assignments...]
  local label=$1 want=$2
  shift 2
  printf '%s %s\n' "$T0" "$((T0 + 9000))" >"$state/rog"
  run WAKE_LAB_IDLE_NOW=$((T0 + 9500)) "$@" --
  if contains "$out" "rog: busy ($want" && [ ! -e "$state/rog" ] && ! slept; then
    ok "busy: $label"
  else
    ko "busy: $label -- clock=$(clock) slept=$(slept && echo yes || echo no) -- $out"
  fi
}
for f in sleep-blocks=1 sleep-blocks=? lane-lock=held hold-lock=held hold-lock=? reservations=2 reservations=?; do
  key=${f%%=*}
  busy_case "status $f" "status: $f" \
    "FAKE_STATUS=$(printf '%s' "$QUIET_STATUS" | sed "s/$key=[^ ]*/$f/")"
done
busy_case "status with no reservations field" "status: no reservations field" \
  "FAKE_STATUS=router-active=0  os=linux  linux=UP  sleep-blocks=0  lane-lock=free  hold-lock=free"
busy_case "another live user session" "1 other user session(s)" "FAKE_SESSIONS=$BASE_SESSIONS 12:user:online"
busy_case "a desktop login" "1 other user session(s)" "FAKE_SESSIONS=$BASE_SESSIONS 2:user:active"
printf '0.05 2.50 0.12 1/700 4242\n' >"$tmp/loadavg-high"
busy_case "a 5-minute load over the bound" "load 2.50 over 1.0" "FAKE_LOADAVG=$tmp/loadavg-high"
busy_case "an unanswered probe" "probe over rog-nv-linux unanswered or unreadable" FAKE_SSH_DOWN=1
busy_case "no linux alias on the endpoint row" "no linux alias on its endpoint-map row" FAKE_NO_ALIAS=1
busy_case "a probe past its deadline" "probe over rog-nv-linux unanswered or unreadable" FAKE_SSH_HANG=1
busy_case "a failed session listing" "probe over rog-nv-linux unanswered or unreadable" FAKE_LOGINCTL_FAIL=list
busy_case "sessions whose class does not read" "4 other user session(s)" FAKE_LOGINCTL_FAIL=class
busy_case "sessions whose class reads empty" "4 other user session(s)" FAKE_LOGINCTL_FAIL=blank
# Controls: the probe's own session, a closing one, manager and greeter classes are not counted
# (BASE_SESSIONS holds all four, and every quiet case above ran with it), and a load at the bound
# is quiet.
printf '0.05 1.00 0.12 1/700 4242\n' >"$tmp/loadavg-edge"
printf '%s %s\n' "$T0" "$T0" >"$state/rog"
run WAKE_LAB_IDLE_NOW=$((T0 + 60)) FAKE_LOADAVG="$tmp/loadavg-edge" --
contains "$out" 'rog: quiet for 60s' && ok "control: a load exactly at the bound is quiet" || ko "load at the bound: $out"
grep -q 'rog-nv-linux' "$FAKE_SSH_CALLS" && ok "control: the probe goes to the box's linux alias" \
  || ko "the probe's ssh calls: $(cat "$FAKE_SSH_CALLS")"

# --- the Claude app's idle plumbing, and what is not it ---
proc() { # proc <pid> <comm> <arg>...
  mkdir -p "$FAKE_ROOT/proc/$1"
  printf '%s\n' "$2" >"$FAKE_ROOT/proc/$1/comm"
  printf '%s\0' "${@:3}" >"$FAKE_ROOT/proc/$1/cmdline"
}
scope() { # scope <session id> <pid>...: the session's processes, the first its leader
  local dir=$FAKE_ROOT/cgroup/user.slice/user-1000.slice/session-$1.scope
  mkdir -p "$dir"
  printf '%s\n' "${@:2}" >"$dir/cgroup.procs"
  printf 'nr_descendants 0\nnr_dying_descendants 0\n' >"$dir/cgroup.stat"
  printf '%s\n' "$2" >"$FAKE_ROOT/leader-$1"
}
server=/home/lukstafi/.claude/remote/srv/b64ef881a84f/server
proc 100 sshd-session 'sshd-session: lukstafi [priv]' '' '' ''
proc 101 sshd-session 'sshd-session: lukstafi@notty' '' '' ''
proc 102 server "$server" --bridge --socket /home/lukstafi/.claude/remote/run/3b6cafdc/rpc.sock
proc 103 sftp-server /usr/lib/openssh/sftp-server
proc 104 server "$server" --serve --socket /home/lukstafi/.claude/remote/run/3b6cafdc/rpc.sock --token-file /x/token
proc 105 claude /home/lukstafi/.claude/remote/ccd-cli/2.1.335 --output-format stream-json
proc 114 2.1.345-0cb6427 /home/lukstafi/.claude/remote/ccd-cli/2.1.345-0cb6427fc088 --output-format stream-json
proc 115 2.1.346 /home/lukstafi/.local/bin/claude -p
proc 116 server /home/lukstafi/.claude/remote/ccd-cli/server
proc 106 sshd-session 'sshd-session: lukstafi@pts/0'
proc 107 sftp-server /usr/lib/openssh/sftp-server -R
proc 108 server "$server" --exec
proc 109 server /home/lukstafi/work/srv/b64ef881a84f/server --serve
proc 110 bash "$server" --serve
proc 111 sleep 'sshd-session: lukstafi@notty'
proc 112 - -
APP="$BASE_SESSIONS 17149:user:active"
# field <expression over d, the parsed state file> [box]
field() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(eval(sys.argv[2]))' "$state/${2:-rog}.json" "$1" 2>&1; }
app_quiet() { # app_quiet <label> <sessions> [env assignments...]
  rm -rf "$state"
  run "FAKE_SESSIONS=$2" "${@:3}" --
  contains "$out" 'rog: quiet; clock started' && ok "quiet: $1" || ko "quiet: $1 -- $out"
}
# A terminal runs under the user manager, beside the login's scope. The probe's own short-lived
# process (999) is gone by the time its command line would be read.
desktop='7:user:active 2:user:active'
locked=(FAKE_REMOTE=no FAKE_TYPE=wayland FAKE_LOCKED=yes)
proc 120 gnome-session /usr/bin/gnome-session
scope 2 120
scope 7 999
mkdir -p "$FAKE_ROOT/cgroup/user.slice/user-1001.slice"
printf '%s\n' 105 >"$FAKE_ROOT/cgroup/user.slice/user-1001.slice/cgroup.procs"
terminal=$FAKE_ROOT/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/terminal.scope
mkdir -p "$terminal"
printf '%s\n' 111 >"$terminal/cgroup.procs"
app_quiet "locked local Wayland desktop with a light terminal job" "$desktop" "${locked[@]}"
[ "$(field 'd["sessions"]')" = "[{'id': '2', 'remote': False, 'since': '2026-12-13T11:49:05Z', 'leader': 'gnome-session', 'process': None, 'counted': False}]" ] \
  && ok "locked desktop stays listed as uncounted" || ko "locked desktop stays listed as uncounted: $(field d)"
app_quiet "locked local X11 desktop" "$desktop" "${locked[@]}" FAKE_TYPE=x11
desktop_busy() {
  busy_case "$1" "1 other user session(s): 2 (" "FAKE_SESSIONS=$desktop" "${locked[@]}" "${@:2}"
}
desktop_busy "unlocked desktop" FAKE_LOCKED=no
desktop_busy "text console even with LockedHint=yes" FAKE_TYPE=tty
desktop_busy "remote desktop even with LockedHint=yes" FAKE_REMOTE=yes
for prop in User Remote Type LockedHint about; do
  desktop_busy "unread desktop property $prop" "FAKE_LOGINCTL_FAIL=$prop"
done
mv "$terminal/cgroup.procs" "$terminal/list"
ln -s nowhere "$terminal/cgroup.procs"
desktop_busy "unread process list in the desktop user's slice"
mv -f "$terminal/list" "$terminal/cgroup.procs"
# Processes that do not read: 999 has no /proc entry, the others have one and lack a field.
in_slice() { printf '%s\n' 111 "$@" >"$terminal/cgroup.procs"; }
status() { printf 'Name:\tx\nState:\t%s\nThreads:\t%s\n' "$2" "$3" >"$FAKE_ROOT/proc/$1/status"; }
unread() { # unread <pid> <comm> <state> <threads>: a process with an empty command line
  proc "$1" "$2"; : >"$FAKE_ROOT/proc/$1/cmdline"
  status "$1" "$3" "$4"
}
proc 1 systemd /sbin/init
in_slice 999
app_quiet "locked desktop with a listed process that has ended" "$desktop" "${locked[@]}"
mv "$FAKE_ROOT/proc/1" "$FAKE_ROOT/proc/hidden"
desktop_busy "listed process with no entry in a /proc that hides other users' processes"
mv "$FAKE_ROOT/proc/hidden" "$FAKE_ROOT/proc/1"
unread 122 bash 'Z (zombie)' 1
in_slice 122
app_quiet "locked desktop with a listed process that is a zombie" "$desktop" "${locked[@]}"
status 122 'Z (zombie)' 2
desktop_busy "unread process whose first thread alone has ended"
status 122 'S (sleeping)' 1
desktop_busy "unread process in the desktop user's slice"
in_slice 122
desktop_busy "unread live process that no later list has" FAKE_ENDS=122
in_slice 999
desktop_busy "unread live process that took an ended one's place" FAKE_ENDS=999 FAKE_STARTS=122
rm -f "$FAKE_ROOT/proc/122/status"
in_slice 122
desktop_busy "unread process whose state does not read"
in_slice
desktop_busy "slice whose list does not read a second time" FAKE_REREAD_FAILS=1
find "$FAKE_ROOT/cgroup" -name cgroup.procs.read -exec rm -f {} +
desktop_claude() { # desktop_claude <label> [env assignments...]
  busy_case "locked desktop with a claude $1" \
    "1 other user session(s): 2 (local, since 2026-12-13T11:49:05Z, leader gnome-session, runs claude))" \
    "FAKE_SESSIONS=$desktop" "${locked[@]}" "${@:2}"
}
unread 123 claude 'Z (zombie)' 1
in_slice 123
desktop_claude "known by its name alone, a zombie gone from the next list" FAKE_ENDS=123
proc 124 '' /home/lukstafi/.local/bin/claude -p
rm -f "$FAKE_ROOT/proc/124/comm"; status 124 'Z (zombie)' 1
in_slice 124
desktop_claude "known by its command line alone, gone from the next list" FAKE_ENDS=124
proc 121 bash bash
in_slice 121
desktop_claude "that took an ended process's place after the first list" FAKE_ENDS=121 FAKE_STARTS=105
in_slice 105
desktop_claude "in the first list alone" FAKE_ENDS=105
in_slice 121
desktop_claude "that a shell became under its own pid" FAKE_EXECS=121
for pid in 105 114 115 116; do
  printf '%s\n' 111 "$pid" >"$terminal/cgroup.procs"
  desktop_claude "in the user slice (pid $pid)"
done

scope 17149 100 101 102 103 104
app_quiet "a session holding only the app's bridge, server, sftp-server and sshd-sessions" "$APP"
[ "$(field 'd["sessions"]')" = "[{'id': '17149', 'remote': True, 'since': '2026-12-13T11:49:05Z', 'leader': 'sshd-session', 'process': None, 'counted': False}]" ] \
  && ok "...which the state file lists as not counted" || ko "app-only session in the state file: $(field d)"
scope 17149 100 101 102 103 104 105
busy_case "the same session with a claude under the app's server, named in the line" \
  "1 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session, runs claude)); quiet" "FAKE_SESSIONS=$APP"
[ "$(field 'd["verdict"], d["reason"], d["quiet_since"], d["sessions"][0]["process"], d["sessions"][0]["counted"]')" \
  = "('busy', '1 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session, runs claude)', None, 'claude', True)" ] \
  && ok "...and in the state file" || ko "busy state file: $(field d)"
near_miss() { # near_miss <label> <expected process> <pid>...
  scope 17149 100 101 102 "${@:3}"
  busy_case "app plumbing beside $1" "1 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session, runs $2))" "FAKE_SESSIONS=$APP"
}
near_miss "a terminal's sshd-session" sshd-session 106
near_miss "an sftp-server with arguments" sftp-server 107
near_miss "the app's server in an unknown role" server 108
near_miss "a server outside the app's directory" server 109
near_miss "another program under the server's command line" bash 110
near_miss "another program under sshd-session's title" sleep 111
near_miss "a process named -" '?' 112
near_miss "a process that does not read" '?' 999
scope 17149 100 101 102 999
app_quiet "control: the same process, ended since the scope was listed" "$APP" FAKE_ENDS=999
proc 113 server; : >"$FAKE_ROOT/proc/113/cmdline"
near_miss "a server whose command line does not read" '?' 113
near_replaced() { # near_replaced <label> <expected process> [env assignments...]
  scope 17149 100 101 102 999
  busy_case "app plumbing $1" "1 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session, runs $2))" "FAKE_SESSIONS=$APP" "${@:3}"
}
near_replaced "and a claude that took an ended process's place" claude FAKE_ENDS=999 FAKE_STARTS=105
near_replaced "whose process list never settles" '?' FAKE_ENDS=999 FAKE_CHURN=1
scope 17149 100 101 103
busy_case "an sftp connection with no app server" \
  "1 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session))" "FAKE_SESSIONS=$APP"
scope 17149 100 101 102
app_scope=$FAKE_ROOT/cgroup/user.slice/user-1000.slice/session-17149.scope
printf 'nr_descendants 1\nnr_dying_descendants 0\n' >"$app_scope/cgroup.stat"
busy_case "app plumbing with a child cgroup" "1 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session, runs ?)" "FAKE_SESSIONS=$APP"
scope 17149 100 101 102
# A list that is not there fails the read for any user, root included.
mv "$app_scope/cgroup.procs" "$app_scope.procs"
busy_case "a scope that cannot be read" "1 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session, runs ?)" "FAKE_SESSIONS=$APP"
busy_case "a closing session whose scope is there and cannot be read" "1 other user session(s): 17149 (" "FAKE_SESSIONS=$BASE_SESSIONS 17149:user:closing"
mv "$app_scope.procs" "$app_scope/cgroup.procs"
app_quiet "control: the same scope read again" "$APP"
# The app's first connection, closed: its detached server stays, and runs what later ones ask for.
scope 4 104
app_quiet "a closing session holding only the app's detached server, beside a live bridge" "$APP 4:user:closing"
scope 4 104 105
printf '7612\n' >"$FAKE_ROOT/leader-4"
busy_case "a claude under the app's detached server in a closing session" \
  "1 other user session(s): 4 (remote, since 2026-12-13T11:49:05Z, leader ?, runs claude))" "FAKE_SESSIONS=$APP 4:user:closing"
[ "$(PATH="$tmp/bin:$PATH" ls "$FAKE_ROOT/cgroup/user.slice/user-1000.slice" | grep -c '^"session-4.scope"$')" = 1 ] \
  && ok "...on a box whose ls quotes the scope's name" || ko "the fake ls does not quote"
scope 4 104 999
busy_case "a claude that took an ended process's place under the detached server" "1 other user session(s): 4 (" \
  "FAKE_SESSIONS=$APP 4:user:closing" FAKE_ENDS=999 FAKE_STARTS=105
for pids in '104 111' '111 104'; do
  # shellcheck disable=SC2086 # two pids
  scope 4 $pids
  busy_case "a command and the app's detached server ($pids) seen together, the server gone by the next read" \
    "1 other user session(s): 4 (" "FAKE_SESSIONS=$APP 4:user:closing" FAKE_ENDS=104
done
for pid in 105 114 115; do
  scope 4 111 "$pid"
  busy_case "a claude (pid $pid) that outlived the app's server, behind another leftover, in a closing session" \
    "1 other user session(s): 4 (remote, since 2026-12-13T11:49:05Z, leader sleep, runs claude))" "FAKE_SESSIONS=$APP 4:user:closing"
done
scope 4 113 111
busy_case "a closing session with a process that does not read" "1 other user session(s): 4 (" "FAKE_SESSIONS=$APP 4:user:closing"
scope 4 111
app_quiet "control: a closing session with a leftover process and no app server" "$BASE_SESSIONS 4:user:closing"
scope 4 ''
app_quiet "control: a closing session with no process left in its scope" "$BASE_SESSIONS 4:user:closing"
busy_case "the same scope when the read that confirms it fails" "1 other user session(s): 4 (" \
  "FAKE_SESSIONS=$BASE_SESSIONS 4:user:closing" FAKE_REREAD_FAILS=1
# A name that is in its directory and leads nowhere: no read or lookup of it succeeds, root's included.
ln -s nowhere "$FAKE_ROOT/cgroup/user.slice/user-1000.slice/session-5.scope"
busy_case "a closing session whose scope is there and cannot be looked up" "1 other user session(s): 5 (" \
  "FAKE_SESSIONS=$BASE_SESSIONS 5:user:closing"
# Out of reach: with the directory above it missing too, the scope's absence says nothing. (A mode
# that denies the lookup would not deny it to root.)
mv "$FAKE_ROOT/cgroup/user.slice/user-1000.slice" "$tmp/slice"
busy_case "a closing session whose scope is out of reach" "1 other user session(s): 9 (" "FAKE_SESSIONS=$BASE_SESSIONS"
mv "$tmp/slice" "$FAKE_ROOT/cgroup/user.slice/user-1000.slice"
app_quiet "control: the same session, its scope gone from a directory that reads" "$BASE_SESSIONS"
scope 17149 100 101 111
scope 12 106
busy_case "two counted sessions, both named" \
  "2 other user session(s): 17149 (remote, since 2026-12-13T11:49:05Z, leader sshd-session, runs sleep); 12 (remote," "FAKE_SESSIONS=$APP 12:user:online"

# --- the state file's other verdicts ---
rm -rf "$state"
run --
[ "$(field 'sorted(d.items())')" = "[('at', $T0), ('box', 'rog'), ('park', 'sleep'), ('park_after', 1800), ('quiet_since', $T0), ('reason', ''), ('sessions', []), ('verdict', 'quiet'), ('version', 1)]" ] \
  && ok "state file: every field of a quiet run" || ko "quiet state file: $(field 'sorted(d.items())')"
run WAKE_LAB_IDLE_NOW=$((T0 + 600)) --
[ "$(field 'd["at"], d["quiet_since"]')" = "($((T0 + 600)), $T0)" ] \
  && ok "state file: a later quiet run keeps quiet_since and moves at" || ko "later quiet state file: $(field d)"
run WAKE_LAB_IDLE_NOW=$((T0 + 1800)) --
[ "$(field 'd["verdict"], d["quiet_since"], d["sessions"]')" = "('parked', None, [])" ] \
  && ok "state file: a parked box" || ko "parked state file: $(field d)"
run FAKE_QUIET=01800 --
[ "$(field 'd["park_after"]')" = 1800 ] \
  && ok "state file: a period written with a leading zero is still a JSON number" || ko "leading zero state file: $(field d)"
printf '%s %s\n' "$T0" "$((T0 + 3500))" >"$state/rog"
run WAKE_LAB_IDLE_NOW=$((T0 + 4000)) FAKE_SLEEP_RC=1 --
[ "$(field 'd["verdict"], d["reason"]')" = "('park-failed', 'wake-lab.sh sleep rog exited 1: sleep REFUSED on rog by a block inhibitor')" ] \
  && ok "state file: a refused sleep" || ko "refused state file: $(field d)"
run "FAKE_STATUS=$(printf '%s' "$QUIET_STATUS" | sed 's/hold-lock=free/hold-lock="a\\b"/')" --
[ "$(field 'd["verdict"], d["reason"] == chr(34).join(["status: hold-lock=", "a" + chr(92) + "b", ""]), d["sessions"]')" = "('busy', True, None)" ] \
  && ok "state file: a busy status, quoted, with sessions null" || ko "busy status state file: $(field d)"
run 'FAKE_STATUS=os=--  linux=--' --
[ "$(field 'd["verdict"], d["reason"], d["sessions"]')" = "('not-up', 'os=-- linux=--', None)" ] \
  && ok "state file: a box that is not up" || ko "not-up state file: $(field d)"

# --- not up on native Linux ---
for s in 'router-active=0  os=--  linux=--' 'router-active=1  os=windows  linux=--  win=UP' 'router-active=0  os=wsl  linux=--  wsl=UP'; do
  printf '%s %s\n' "$T0" "$T0" >"$state/rog"
  run "FAKE_STATUS=$s" --
  contains "$out" 'rog: not up on native Linux' && [ ! -e "$state/rog" ] && ! slept && [ ! -s "$FAKE_SSH_CALLS" ] \
    && ok "not up on native Linux ($s): left alone, clock cleared, no probe" || ko "not up ($s): $out"
done

# --- the sleep's own outcome, and --dry-run ---
printf '%s %s\n' "$T0" "$((T0 + 3500))" >"$state/rog"
run WAKE_LAB_IDLE_NOW=$((T0 + 4000)) FAKE_SLEEP_RC=1 --
contains "$out" 'wake-lab.sh sleep rog exited 1: sleep REFUSED on rog by a block inhibitor; quiet clock cleared' \
  && [ ! -e "$state/rog" ] && [ "$rc" -eq 0 ] \
  && ok "a refused sleep is reported and clears the clock" || ko "refused sleep: rc=$rc -- $out"
printf '%s %s\n' "$T0" "$((T0 + 3500))" >"$state/rog"
run WAKE_LAB_IDLE_NOW=$((T0 + 4000)) -- --dry-run
contains "$out" 'would run: wake-lab.sh sleep rog (dry run)' && ! slept && [ "$(clock)" = "$T0 $((T0 + 4000))" ] \
  && ok "--dry-run says what it would do and sleeps nothing" || ko "dry run: $out"

# --- a WSL box: the same clock, a Windows probe, and `down` ---
WIN_QUIET='router-active=1  lan=UP  win=UP  wsl=--  os=windows  lane-lock=free  hold-lock=free  reservations=0'
wrun() { # wrun [env assignments...] -- [args...]: run, under the WSL site file and a quiet Windows status
  local envs=()
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do envs+=("$1"); shift; done
  [ "${1:-}" = -- ] && shift
  : >"$FAKE_PS_STDIN"
  run WAKE_LAB_HOSTS="$tmp/hosts-wsl.sh" "FAKE_STATUS=$WIN_QUIET" ${envs[@]+"${envs[@]}"} -- "$@"
}
downed() { grep -qx 'down elite' "$FAKE_CALLS"; }
wclock() { cat "$state/elite" 2>/dev/null; }
rm -rf "$state"
wrun --
[ "$rc" -eq 0 ] && contains "$out" 'elite: quiet; clock started, goes down after 1800s' && [ "$(wclock)" = "$T0 $T0" ] && ! downed \
  && ok "WSL box: a first quiet run starts the clock and powers nothing down" || ko "WSL first quiet run: rc=$rc clock=$(wclock) -- $out"
[ "$(field 'd["verdict"], d["park"], d["sessions"]' elite)" = "('quiet', 'down', None)" ] \
  && ok "...and its state file names down, with sessions null" || ko "WSL state file: $(field d elite)"
grep -q -- '-o ControlPath=none .*elite-lan powershell -NoProfile -NonInteractive -Command -$' "$FAKE_SSH_CALLS" \
  && ! grep -q 'elite-nv-' "$FAKE_SSH_CALLS" \
  && grep -q 'IDLE_PROBE load=\$l users=\$u ssh=\$s guests=\$g' "$FAKE_PS_STDIN" \
  && ok "WSL box: its probe text fed to powershell over the lan alias alone, on an unshared connection" || ko "WSL probe: ssh=$(cat "$FAKE_SSH_CALLS") stdin=$(wc -c <"$FAKE_PS_STDIN")"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 600)) "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed 's/lan=UP/lan=--/')" --
contains "$out" 'elite: quiet for 600s of 1800s' && grep -q 'elite-nv-win powershell' "$FAKE_SSH_CALLS" && ! grep -q 'elite-lan' "$FAKE_SSH_CALLS" \
  && ok "WSL box: with lan not up the probe goes over the win alias" || ko "WSL win alias: $out -- $(cat "$FAKE_SSH_CALLS")"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 1200)) "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed 's/win=UP/win=--/')" --
contains "$out" 'elite: quiet for 1200s of 1800s' && grep -q 'elite-lan powershell' "$FAKE_SSH_CALLS" \
  && ok "WSL box: up on its lan alias alone is quiet too, since down reaches either route (#1703)" || ko "WSL lan alone: $out -- $(cat "$FAKE_SSH_CALLS")"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 1800)) -- --dry-run
contains "$out" 'would run: wake-lab.sh down elite (dry run)' && ! downed && [ "$(wclock)" = "$T0 $((T0 + 1800))" ] \
  && ok "WSL box: --dry-run names down and powers nothing down" || ko "WSL dry run: $out"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 1800)) --
contains "$out" 'elite: quiet for 1800s; powered down (wake-lab.sh down elite)' && downed && ! grep -q '^sleep' "$FAKE_CALLS" && [ ! -e "$state/elite" ] \
  && ok "WSL box: a quiet run at the period's end asks down, never sleep, and clears the clock" || ko "WSL period's end: $out -- $(cat "$FAKE_CALLS")"
printf '%s %s\n' "$T0" "$((T0 + 3500))" >"$state/elite"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 4000)) FAKE_DOWN_RC=1 --
contains "$out" 'wake-lab.sh down elite exited 1: down REFUSED on elite: its hold lock is held; quiet clock cleared' \
  && [ ! -e "$state/elite" ] && [ "$rc" -eq 0 ] \
  && ok "WSL box: a refused down is reported and clears the clock" || ko "WSL refused down: rc=$rc -- $out"
wbusy_case() { # wbusy_case <label> <expected text> [env assignments...]
  local label=$1 want=$2
  shift 2
  printf '%s %s\n' "$T0" "$((T0 + 9000))" >"$state/elite"
  wrun WAKE_LAB_IDLE_NOW=$((T0 + 9500)) "$@" --
  if contains "$out" "elite: busy ($want" && [ ! -e "$state/elite" ] && ! downed; then
    ok "WSL busy: $label"
  else
    ko "WSL busy: $label -- clock=$(wclock) downed=$(downed && echo yes || echo no) -- $out"
  fi
}
for f in lane-lock=held hold-lock=held hold-lock=? reservations=2 reservations=?; do
  key=${f%%=*}
  wbusy_case "status $f" "status: $f" "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed "s/$key=[^ ]*/$f/")"
done
wbusy_case "status with no hold-lock field" "status: no hold-lock field" \
  "FAKE_STATUS=router-active=1  lan=UP  win=UP  wsl=--  os=windows  lane-lock=free  reservations=0"
wbusy_case "a guest that answers" "status: os=wsl" \
  "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed 's/wsl=--  os=windows/wsl=UP  os=wsl/')"
wbusy_case "neither Windows alias up" "status: neither lan=UP nor win=UP" \
  "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed 's/lan=UP/lan=--/; s/win=UP/win=--/')"
wbusy_case "no alias on the endpoint row for the one route that is up" "no lan alias on its endpoint-map row" \
  FAKE_NO_ALIAS=1 "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed 's/win=UP/win=--/')"
wbusy_case "a logged-in user" "1 logged-in user(s)" "FAKE_WIN_PROBE=IDLE_PROBE load=0.10 users=1 ssh=0 guests=0"
wbusy_case "another ssh connection" "2 other ssh connection(s)" "FAKE_WIN_PROBE=IDLE_PROBE load=0.10 users=0 ssh=2 guests=0"
wbusy_case "a running WSL guest" "1 running WSL guest(s)" "FAKE_WIN_PROBE=IDLE_PROBE load=0.10 users=0 ssh=0 guests=1"
wbusy_case "a load over the bound" "load 1.50 over 1.0" "FAKE_WIN_PROBE=IDLE_PROBE load=1.50 users=0 ssh=0 guests=0"
for f in load users ssh guests; do
  wbusy_case "a probe whose $f reads ?" "probe over elite-lan unanswered or unreadable" \
    "FAKE_WIN_PROBE=$(printf 'IDLE_PROBE load=0.10 users=0 ssh=0 guests=0' | sed "s/$f=[^ ]*/$f=?/")"
done
wbusy_case "a probe line missing a field" "probe over elite-lan unanswered or unreadable" "FAKE_WIN_PROBE=IDLE_PROBE load=0.10 users=0 guests=0"
wbusy_case "a probe that prints no line of its own on either route" "probe over elite-lan or elite-nv-win unanswered or unreadable" "FAKE_WIN_PROBE=quser : not recognized"
wbusy_case "a probe unanswered on both routes" "probe over elite-lan or elite-nv-win unanswered or unreadable" FAKE_SSH_DOWN=1
wbusy_case "a probe past its deadline on both routes" "probe over elite-lan or elite-nv-win unanswered or unreadable" FAKE_SSH_HANG=1
wbusy_case "an unanswered probe on the one route that is up" "probe over elite-lan unanswered or unreadable" \
  FAKE_SSH_DOWN=1 "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed 's/win=UP/win=--/')"
# A route that status saw up and that prints no probe line hands over to the next one; a line
# that was read is the reading, and is not asked for again over the other route.
printf '%s %s\n' "$T0" "$T0" >"$state/elite"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 60)) FAKE_SSH_DOWN_ALIAS=elite-lan --
contains "$out" 'elite: quiet for 60s' && grep -q 'elite-lan powershell' "$FAKE_SSH_CALLS" && grep -q 'elite-nv-win powershell' "$FAKE_SSH_CALLS" \
  && ok "WSL box: a lan connection that fails hands the probe to win" || ko "WSL lan fails, win answers: $out -- $(cat "$FAKE_SSH_CALLS")"
printf '%s %s\n' "$T0" "$T0" >"$state/elite"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 60)) FAKE_NO_ALIAS=1 --
contains "$out" 'elite: quiet for 60s' && grep -q 'elite-nv-win powershell' "$FAKE_SSH_CALLS" \
  && ok "WSL box: with no lan alias on the row the probe goes over win" || ko "WSL no lan alias: $out -- $(cat "$FAKE_SSH_CALLS")"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 120)) "FAKE_WIN_PROBE=IDLE_PROBE load=0.10 users=? ssh=0 guests=0" --
contains "$out" 'elite: busy (probe over elite-lan unanswered or unreadable' && [ "$(grep -c powershell "$FAKE_SSH_CALLS")" -eq 1 ] \
  && ok "WSL box: a probe line with a ? is the reading, not retried over win" || ko "WSL unreadable line: $out -- $(cat "$FAKE_SSH_CALLS")"
printf '%s %s\n' "$T0" "$T0" >"$state/elite"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 60)) "FAKE_WIN_PROBE=IDLE_PROBE load=1.00 users=0 ssh=0 guests=0" --
contains "$out" 'elite: quiet for 60s' && ok "WSL control: a load exactly at the bound is quiet" || ko "WSL load at the bound: $out"
for s in 'router-active=0  lan=--  win=--  wsl=--  os=--  lane-lock=free  hold-lock=free  reservations=0' \
  'router-active=1  lan=--  win=--  wsl=--  linux=UP  os=linux  lane-lock=free  hold-lock=free  reservations=0'; do
  printf '%s %s\n' "$T0" "$T0" >"$state/elite"
  wrun "FAKE_STATUS=$s" --
  contains "$out" 'elite: not up on Windows' && [ ! -e "$state/elite" ] && ! downed && [ ! -s "$FAKE_SSH_CALLS" ] \
    && ok "WSL box not up on Windows ($(printf '%s' "$s" | tr ' ' '\n' | grep '^os=')): left alone, clock cleared, no probe" || ko "WSL not up ($s): $out"
done
printf '%s %s\n' "$T0" "$T0" >"$state/elite"
wrun WAKE_LAB_IDLE_NOW=$((T0 + 60)) FAKE_LAN_RC=255 --
contains "$out" 'elite: quiet for 60s' && [ "$(grep -c powershell "$FAKE_SSH_CALLS")" -eq 2 ] \
  && ok "WSL box: a lan connection that fails after its line hands the probe to win" || ko "WSL lan failed late: $out -- $(cat "$FAKE_SSH_CALLS")"
wbusy_case "a probe line whose connection then failed, on the one route that is up" "probe over elite-lan unanswered or unreadable" \
  FAKE_LAN_RC=255 "FAKE_STATUS=$(printf '%s' "$WIN_QUIET" | sed 's/win=UP/win=--/')"
# A site file with no kind_of reads every box as native Linux: a quiet Linux status still sleeps
# it, and a Windows status leaves it alone rather than powering it down.
printf 'idle_sleep_after_of() { case "$1" in elite) echo 1800 ;; *) return 1 ;; esac; }\n' >"$tmp/hosts-nokind.sh"
rm -f "$state/elite"
run WAKE_LAB_HOSTS="$tmp/hosts-nokind.sh" "FAKE_STATUS=$WIN_QUIET" --
contains "$out" 'elite: not up on native Linux' && ! downed && [ ! -s "$FAKE_SSH_CALLS" ] \
  && ok "no kind_of in the site file: a box up on Windows is left alone" || ko "no kind_of: $out"

# --- a WSL box under a hold: released when nothing uses its guest, then powered down ---
HELD_STATUS='router-active=1  lan=UP  win=UP  wsl=UP  os=wsl  lane-lock=free  hold-lock=held  reservations=0'
HOLD='wake-lab --hold (pid 2005, since 20261210T133427Z)'
HELD_WIN='IDLE_PROBE load=0.34 users=0 ssh=1 guests=1'
WIN_CLEAR='IDLE_PROBE load=0.34 users=0 ssh=0 guests=0'
export FAKE_GUEST=$tmp/guest
gproc() { # gproc <pid> <uid> <ppid> <cgroup> <comm> <arg>...: a process of the guest
  mkdir -p "$FAKE_GUEST/$1"
  printf 'Name:\tx\nPPid:\t%s\nUid:\t%s\t%s\t%s\t%s\n' "$3" "$2" "$2" "$2" "$2" >"$FAKE_GUEST/$1/status"
  printf '0::%s\n' "$4" >"$FAKE_GUEST/$1/cgroup"
  printf '%s\n' "$5" >"$FAKE_GUEST/$1/comm"
  printf '%s\0' "${@:6}" >"$FAKE_GUEST/$1/cmdline"
}
# A held guest nobody uses, as elite's reads: WSL's init tree, services, the user's manager and
# session bus, WSL's boot login, the holder under its relay, and the probe's own session.
user=/user.slice/user-1000.slice
gproc 1 0 0 /init.scope systemd /sbin/init
gproc 2 0 1 /../.. 'init-systemd(Ub' /init
gproc 7 0 2 /../.. init plan9 --control-socket 7
gproc 204 0 1 /system.slice/ssh.service sshd 'sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups'
gproc 203 100 1 /system.slice/rsyslog.service rsyslogd /usr/sbin/rsyslogd -n
gproc 465 0 2 $user/session-c1.scope login login -- lukstafi '' '' ''
gproc 545 1000 465 $user/session-c1.scope bash -bash
gproc 518 1000 1 $user/user@1000.service/init.scope systemd /usr/lib/systemd/systemd --user
gproc 522 1000 518 $user/user@1000.service/init.scope '(sd-pam)' '(sd-pam)'
gproc 1357 1000 518 $user/user@1000.service/session.slice/dbus.service dbus-daemon /usr/bin/dbus-daemon --session --address=systemd:
gproc 584 0 2 /non-systemd SessionLeader /init
gproc 587 0 584 /non-systemd 'Relay(588)' /init
gproc 588 1000 587 /non-systemd sh sh -s wlh-82367-1798554585-14348
gproc 900 0 204 $user/session-c9.scope sshd-session 'sshd-session: lukstafi [priv]'
gproc 901 1000 900 $user/session-c9.scope bash bash -c probe
mkdir -p "$FAKE_GUEST/self"; cp "$FAKE_GUEST/901/cgroup" "$FAKE_GUEST/self/cgroup"
hrun() { # hrun [env assignments...] -- [args...]: wrun, elite under a hold with nobody in its guest
  local envs=()
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do envs+=("$1"); shift; done
  [ "${1:-}" = -- ] && shift
  wrun "FAKE_STATUS=$HELD_STATUS" "FAKE_STATUS_AFTER=$WIN_QUIET" "FAKE_HOLD=$HOLD" "FAKE_WIN_PROBE=$HELD_WIN" \
    'FAKE_ROG=os=linux  linux=UP  lane-lock=free  hold-lock=held  reservations=4' ${envs[@]+"${envs[@]}"} -- "$@"
}
acts() { grep -E '^(unhold|down|sleep)' "$FAKE_CALLS" | sed "s/^unhold --if-held-by=$HOLD /unhold /" | tr '\n' ';'; }
rm -rf "$state"
hrun --
contains "$out" 'elite: quiet under an unused hold; clock started, goes down after 1800s' && [ "$(wclock)" = "$T0 $T0 $HOLD" ] && [ -z "$(acts)" ] \
  && ok "held WSL box: a first quiet run starts the clock and records the hold's text" || ko "held first run: clock=$(wclock) acts=$(acts) -- $out"
[ "$(field 'd["verdict"], d["reason"], d["quiet_since"], d["park"], d["sessions"]' elite)" = "('quiet', '', $T0, 'down', None)" ] \
  && ok "...and its state file reads as any quiet box's" || ko "held state file: $(field d elite)"
grep -q -- '-o ControlPath=none .*elite-nv-wsl ' "$FAKE_SSH_CALLS" \
  && ok "...its guest probed over the wsl alias, on an unshared connection" || ko "held guest probe: $(cut -c1-200 "$FAKE_SSH_CALLS")"
hrun WAKE_LAB_IDLE_NOW=$((T0 + 1200)) --
contains "$out" 'elite: quiet for 1200s of 1800s' && [ "$(wclock)" = "$T0 $((T0 + 1200)) $HOLD" ] && [ -z "$(acts)" ] \
  && ok "held WSL box: a run inside the period releases nothing" || ko "held inside the period: clock=$(wclock) acts=$(acts) -- $out"
hrun WAKE_LAB_IDLE_NOW=$((T0 + 1800)) -- --dry-run
contains "$out" 'would run: wake-lab.sh unhold elite; wake-lab.sh down elite (dry run)' && [ -z "$(acts)" ] && [ "$(wclock)" = "$T0 $((T0 + 1800)) $HOLD" ] \
  && ok "held WSL box: --dry-run names unhold and down and does neither" || ko "held dry run: acts=$(acts) -- $out"
hrun WAKE_LAB_IDLE_NOW=$((T0 + 1800)) --
contains "$out" 'elite: quiet for 1800s; hold (pid 2005, since 20261210T133427Z) unused; released, powered down (wake-lab.sh down elite)' \
  && [ "$(acts)" = 'unhold elite;down elite;' ] && [ ! -e "$state/elite" ] && [ "$(field 'd["verdict"]' elite)" = parked ] \
  && ok "held WSL box: the period's end is unhold and then down, the hold named in the line" || ko "held period's end: acts=$(acts) -- $out"

# The clock runs under one hold text.
hclock() { # hclock <label> <state file's line> <expected text> [env assignments...]: the clock restarts
  printf '%s\n' "$2" >"$state/elite"
  hrun WAKE_LAB_IDLE_NOW=$((T0 + 4000)) "${@:4}" --
  contains "$out" "$3" && [ -z "$(acts)" ] && case "$(wclock)" in "$((T0 + 4000)) $((T0 + 4000))"*) true ;; *) false ;; esac \
    && ok "hold clock restarts: $1" || ko "hold clock: $1 -- clock=$(wclock) acts=$(acts) -- $out"
}
hclock "another hold's text" "$T0 $((T0 + 3500)) ${HOLD/2005/2006}" "its hold is now $HOLD, not wake-lab --hold (pid 2006,"
hclock "the same holder, asked for again since" "$T0 $((T0 + 3500)) ${HOLD/T133427Z/T120000Z}" "clock restarted"
hclock "a period that began with no hold, or was recorded before ludics#1727" "$T0 $((T0 + 3500))" "not none; clock restarted"
hclock "a hold gone since" "$T0 $((T0 + 3500)) $HOLD" "its hold is now gone" "FAKE_STATUS=$WIN_QUIET" "FAKE_WIN_PROBE=$WIN_CLEAR" FAKE_HOLD=

# Every busy signal: nothing is released, nothing powered down.
hbusy_case() { # hbusy_case <label> <expected text> [env assignments...]
  printf '%s\n' "$T0 $((T0 + 9000)) $HOLD" >"$state/elite"
  hrun WAKE_LAB_IDLE_NOW=$((T0 + 9500)) "${@:3}" --
  if contains "$out" "elite: busy ($2" && [ ! -e "$state/elite" ] && [ -z "$(acts)" ]; then ok "held busy: $1"
  else ko "held busy: $1 -- clock=$(wclock) acts=$(acts) -- $out"; fi
}
for f in lane-lock=held lane-lock=? reservations=1 reservations=?; do
  hbusy_case "status $f" "status: $f" "FAKE_STATUS=$(printf '%s' "$HELD_STATUS" | sed "s/${f%%=*}=[^ ]*/$f/")"
done
hbusy_case "a hold lock that did not read" "status: hold-lock=?" "FAKE_STATUS=${HELD_STATUS/hold-lock=held/hold-lock=?}"
hbusy_case "a guest that answers without a hold" "status: os=wsl" "FAKE_STATUS=${HELD_STATUS/hold-lock=held/hold-lock=free}"
hbusy_case "a hold whose guest does not answer" "status: hold-lock=held" "FAKE_STATUS=${WIN_QUIET/hold-lock=free/hold-lock=held}"
hbusy_case "a lane lock on another box" "status: lane-lock=held on rog" 'FAKE_ROG=os=linux  linux=UP  lane-lock=held  hold-lock=free  reservations=0'
hbusy_case "a lane lock on another box that did not read" "status: lane-lock=? on rog" 'FAKE_ROG=os=--  linux=--  lane-lock=?  hold-lock=free  reservations=0'
hbusy_case "another box with no status line" "status: no lane-lock field on rog" FAKE_ROG=
for f in lane-lock=held reservations=1 hold-lock=free; do
  hbusy_case "$f since the first look" "status: $f" "FAKE_STATUS_LATER=$(printf '%s' "$HELD_STATUS" | sed "s/${f%%=*}=[^ ]*/$f/")"
done
hbusy_case "an endpoint map that does not read" "the endpoint map did not read" FAKE_NO_MAP=1
hbusy_case "an endpoint map that failed after its first rows" "the endpoint map did not read" FAKE_NO_MAP=cut
hbusy_case "a first status that failed after its lines" "wake-lab.sh status failed" FAKE_STATUS_FAILS=1
hbusy_case "a whole-lab status that failed after its lines" "the status of the whole lab did not read" FAKE_STATUS_FAILS=2
hbusy_case "a last status that failed after its lines" "its status did not read again" FAKE_STATUS_FAILS=3
hbusy_case "a guest probe whose connection failed after its line" "probe over elite-nv-wsl unanswered or unreadable" FAKE_GUEST_RC=255
hbusy_case "a hold lock that a power verb holds" "not a hold of --hold: wake-lab down (pid 7," 'FAKE_HOLD=wake-lab down (pid 7, since 20261210T133427Z)'
hbusy_case "a hold whose text did not read" "not a hold of --hold: an unnamed holder" 'FAKE_HOLD=an unnamed holder'
hbusy_case "a hold with no text" "not a hold of --hold: its text did not read" FAKE_HOLD=
hbusy_case "a logged-in Windows user" "1 logged-in user(s)" "FAKE_WIN_PROBE=${HELD_WIN/users=0/users=1}"
hbusy_case "an ssh connection beside the holder's" "1 other ssh connection(s)" "FAKE_WIN_PROBE=${HELD_WIN/ssh=1/ssh=2}"
hbusy_case "a holder whose own connection is not there" "the holder's own ssh connection is not there" "FAKE_WIN_PROBE=${HELD_WIN/ssh=1/ssh=0}"
hbusy_case "a second guest" "2 running WSL guest(s)" "FAKE_WIN_PROBE=${HELD_WIN/guests=1/guests=2}"
hbusy_case "a load over the bound" "load 1.50 over 1.0" "FAKE_WIN_PROBE=${HELD_WIN/load=0.34/load=1.50}"
hbusy_case "a load over the bound beside a connection gone at the next look" "load 1.50 over 1.0" \
  "FAKE_WIN_PROBE=IDLE_PROBE load=1.50 users=0 ssh=2 guests=1" "FAKE_WIN_LATER=$HELD_WIN"
for f in load users ssh guests; do
  hbusy_case "a Windows probe whose $f reads ?" "probe over elite-lan unanswered or unreadable" "FAKE_WIN_PROBE=$(printf '%s' "$HELD_WIN" | sed "s/$f=[^ ]*/$f=?/")"
done
hbusy_case "no wsl alias on the endpoint row" "no wsl alias on its endpoint-map row" FAKE_NO_WSL=1
hbusy_case "a guest probe that is not answered" "probe over elite-nv-wsl unanswered or unreadable" FAKE_SSH_DOWN_ALIAS=elite-nv-wsl
guest_busy() { # guest_busy <label> <counted names> <gproc argument>...: one more process in the guest
  gproc "${@:3}"
  hbusy_case "in the guest, $1" "in the guest: $2)" FAKE_BETWEEN=:
  rm -rf "${FAKE_GUEST:?}/${3:?}"
}
tmux=$user/session-c5.scope
gproc 700 1000 1 $tmux 'tmux: server' tmux new-session -d -s w
guest_busy "a claude in a detached tmux session" tmux:server,claude 701 1000 700 $tmux claude claude -p
guest_busy "a codex there" tmux:server,codex 701 1000 700 $tmux codex codex exec
guest_busy "an agy there" tmux:server,agy 701 1000 700 $tmux agy agy -p
rm -rf "$FAKE_GUEST/700"
guest_busy "a test slot's holder" python3 700 1000 1 $tmux python3 python3 -m ludics.fleetworker execution slot --cpu -- dune build
guest_busy "an ssh login" sshd-session 700 0 204 $user/session-c5.scope sshd-session 'sshd-session: lukstafi [priv]'
guest_busy "a user's unit" claude 700 1000 1 /system.slice/run-u5.service claude claude -p
guest_busy "a user's background service" python3 700 1000 518 $user/user@1000.service/app.slice/x.service python3 python3 x.py
guest_busy "another program under the user's manager" sleep 700 1000 518 $user/user@1000.service/init.scope sleep sleep 9
guest_busy "a program in the session bus's place" bash 700 1000 518 $user/user@1000.service/session.slice/dbus.service bash bash
guest_busy "a console shell" bash 700 1000 587 /non-systemd bash -bash
guest_busy "root's console shell" bash 700 0 587 /non-systemd bash -bash
guest_busy "a command in WSL's boot login" sleep 700 1000 545 $user/session-c1.scope sleep sleep 9
guest_busy "a login shell elsewhere" bash 700 1000 900 $user/session-c5.scope bash -bash
guest_busy "a login that WSL's init did not start" login 700 0 204 $user/session-c5.scope login login -- lukstafi
guest_busy "a near miss of the holder's command" sh 700 1000 587 /non-systemd sh sh -s wlh-1-2-3 x
guest_busy "the holder's command outside a relay" sh 700 1000 700 /non-systemd sh sh -s wlh-1-2-3
guest_busy "a user's program named as a relay" 'Relay(5)' 700 1000 584 /non-systemd 'Relay(5)' /init
for f in cgroup comm status; do
  gproc 700 0 1 /system.slice/x.service x x; rm -f "$FAKE_GUEST/700/$f"
  hbusy_case "a process whose $f does not read" "a process in the guest did not read: $([ "$f" = comm ] && echo '?' || echo x))"
done
gproc 700 1000 1 $tmux x x; rm -f "$FAKE_GUEST/700/cmdline"
hbusy_case "a process whose command line does not read" "a process in the guest did not read: x)"
rm -rf "$FAKE_GUEST/700"
for f in cgroup comm status; do
  mv "$FAKE_GUEST/203/$f" "$tmp/unread"
  hbusy_case "a service whose $f reads only at the next look" "a process in the guest did not read: " "FAKE_BETWEEN=mv $tmp/unread $FAKE_GUEST/203/$f"
  [ ! -e "$tmp/unread" ] || mv "$tmp/unread" "$FAKE_GUEST/203/$f"
done
printf '0::/system.slice/ssh.service\n' >"$FAKE_GUEST/self/cgroup"
hbusy_case "a guest probe with no session scope of its own" "probe over elite-nv-wsl unanswered or unreadable"
cp "$FAKE_GUEST/901/cgroup" "$FAKE_GUEST/self/cgroup"
mv "$FAKE_GUEST/1" "$tmp/hidden"
hbusy_case "a guest whose /proc hides other users' processes" "probe over elite-nv-wsl unanswered or unreadable"
mv "$tmp/hidden" "$FAKE_GUEST/1"
hbusy_case "a guest whose processes do not list" "probe over elite-nv-wsl unanswered or unreadable" SHELLOPTS=noglob

# The first map picks the boxes of a run that names none.
printf '%s\n' "$T0 $((T0 + 9000)) $HOLD" >"$state/elite"
hrun WAKE_LAB_IDLE_NOW=$((T0 + 9500)) FAKE_NO_MAP=cut FAKE_MAP_NTH=1 --
contains "$out" 'the endpoint map did not read; no box looked at' && [ "$rc" -eq 0 ] && [ -z "$(acts)" ] && ! grep -q '^status' "$FAKE_CALLS" \
  && ok "a first endpoint map that failed after elite's row: no box is looked at, nothing released" || ko "failed first map: rc=$rc acts=$(acts) -- $out"
{ cat "$tmp/hosts-wsl.sh"; echo 'kind_of() { echo wsl; return 1; }'; } >"$tmp/hosts-badkind.sh"
hrun WAKE_LAB_IDLE_NOW=$((T0 + 9500)) WAKE_LAB_HOSTS="$tmp/hosts-badkind.sh" --
contains "$out" "elite: kind_of failed after it gave 'wsl'; skipped" && [ -z "$(acts)" ] && ! grep -q '^status' "$FAKE_CALLS" \
  && ok "a kind_of that failed after its answer: the box is skipped" || ko "failed kind_of: acts=$(acts) -- $out"

# What comes and goes is not somebody using the box: one look that finds nobody is a reading.
hquiet() { # hquiet <label> [env assignments...]
  printf '%s\n' "$T0 $T0 $HOLD" >"$state/elite"
  hrun WAKE_LAB_IDLE_NOW=$((T0 + 60)) "${@:2}" --
  contains "$out" 'elite: quiet for 60s' && ok "held quiet: $1" || ko "held quiet: $1 -- $out"
}
hquiet "an ssh connection gone at the next look" "FAKE_WIN_PROBE=${HELD_WIN/ssh=1/ssh=2}" "FAKE_WIN_LATER=$HELD_WIN"
gproc 700 1000 1 $user/session-c5.scope bash bash -s
hquiet "a guest session gone at the next look" "FAKE_BETWEEN=rm -rf $FAKE_GUEST/700"
gproc 701 1000 587 /non-systemd sh sh -s wlh-1-2-3
hquiet "a leaked holder beside the hold's own"
rm -rf "$FAKE_GUEST/701"

# The end of the period: the last reading before the release, the release, the reading before down.
hend() { # hend <label> <expected text> <expected acts> [env assignments...]: nothing is powered down
  printf '%s\n' "$T0 $((T0 + 3500)) $HOLD" >"$state/elite"
  hrun WAKE_LAB_IDLE_NOW=$((T0 + 4000)) "${@:4}" --
  if contains "$out" "$2" && [ "$(acts)" = "$3" ] && [ ! -e "$state/elite" ] && [ "$rc" -eq 0 ]; then ok "held period's end: $1"
  else ko "held period's end: $1 -- clock=$(wclock) acts=$(acts) -- $out"; fi
}
cp -R "$FAKE_GUEST" "$tmp/guest-later"
FAKE_GUEST=$tmp/guest-later gproc 700 1000 1 $tmux claude claude -p
hend "a worker that came in before the release" "busy on the reading before the release (in the guest: claude)" "" "FAKE_GUEST_LATER=$tmp/guest-later"
hend "a hold that changed before the release" "before the release (its hold is now ${HOLD/2005/2006})" "" "FAKE_HOLD_LATER=${HOLD/2005/2006}"
[ "$(field 'd["verdict"]' elite)" = busy ] && ok "...which its state file calls busy" || ko "changed hold state file: $(field d elite)"
hend "a hold renewed as unhold looked at it" "but unhold ended nothing: wsl holder released on elite (pid 2005 killed); quiet clock cleared" "unhold elite;" FAKE_UNHOLD_RC=4
hend "an unhold that failed" "wake-lab.sh unhold elite exited 1: wsl holder released on elite (pid 2005 killed); left up" "unhold elite;" FAKE_UNHOLD_RC=1
hend "a holder that had already exited" "unhold elite exited 2: the holder had already exited; left up" "unhold elite;" FAKE_UNHOLD_RC=2
hend "a holder that outlived the release" "unhold elite exited 3: its holder may still be running in the guest; run unhold again; left up" "unhold elite;" FAKE_UNHOLD_RC=3
[ "$(field 'd["verdict"]' elite)" = park-failed ] && ok "...which its state file calls park-failed" || ko "failed unhold state file: $(field d elite)"
hend "a guest that did not stop" "released, but not powered down (status: os=wsl)" "unhold elite;" WAKE_LAB_IDLE_STOP_WAIT=0 "FAKE_STATUS_AFTER=${HELD_STATUS/hold-lock=held/hold-lock=free}"
hend "a guest that Windows still runs" "released, but not powered down (1 running WSL guest(s))" "unhold elite;" WAKE_LAB_IDLE_STOP_WAIT=0 "FAKE_WIN_AFTER=${HELD_WIN/ssh=1/ssh=0}"
hend "a reservation that came in after the release" "released, but not powered down (status: reservations=1)" "unhold elite;" "FAKE_STATUS_AFTER=${WIN_QUIET/reservations=0/reservations=1}"
stopping=${HELD_STATUS/hold-lock=held/hold-lock=free}
for f in reservations=? reservations=1 lane-lock=? lane-lock=held hold-lock=?; do
  hend "$f while the guest was stopping, gone by the next look" "released, but not powered down (status: $f)" "unhold elite;" \
    "FAKE_STATUS_AFTER=$(printf '%s' "$stopping" | sed "s/${f%%=*}=[^ ]*/$f/")" "FAKE_STATUS_END=$WIN_QUIET"
done
hend "a login that came in after the release" "released, but not powered down (1 logged-in user(s))" "unhold elite;" "FAKE_WIN_AFTER=${HELD_WIN/users=0 ssh=1/users=1 ssh=0}"
hend "a new hold after the release" "released, but not powered down (a new hold: ${HOLD/2005/2007})" "unhold elite;" \
  "FAKE_STATUS_AFTER=$HELD_STATUS" "FAKE_HOLD_AFTER=${HOLD/2005/2007}" "FAKE_WIN_AFTER=$HELD_WIN"
hend "a box that went down on its own after the release" "released, but not powered down (os=--" "unhold elite;" 'FAKE_STATUS_AFTER=os=--  lane-lock=free'
hend "a down that is refused" "its hold released, but wake-lab.sh down elite exited 1: down REFUSED on elite" "unhold elite;down elite;" FAKE_DOWN_RC=1
printf '%s\n' "$T0 $((T0 + 3500)) $HOLD" >"$state/elite"
hrun WAKE_LAB_IDLE_NOW=$((T0 + 4000)) "FAKE_WIN_AFTER=${HELD_WIN/ssh=1/ssh=0}" FAKE_WIN_NTH=4 "FAKE_WIN_LATER=$WIN_CLEAR" --
[ "$(acts)" = 'unhold elite;down elite;' ] && [ "$(grep -c powershell "$FAKE_SSH_CALLS")" -eq 4 ] \
  && ok "held period's end: a guest still stopping at the first look is waited for" || ko "guest that stops late: acts=$(acts) -- $out"

# --- named boxes and the site file ---
run -- minix
contains "$out" 'minix: no idle_sleep_after_of row' && ! grep -q '^status' "$FAKE_CALLS" \
  && ok "a named box with no row is reported and not even asked about" || ko "named box without row: $out"
run -- bad
contains "$out" "bad: idle_sleep_after_of gave 'soon'" && ! grep -q '^status' "$FAKE_CALLS" \
  && ok "a row that is not a number of seconds is skipped" || ko "non-numeric row: $out"
run WAKE_LAB_HOSTS="$tmp/absent.sh" --
[ "$rc" -eq 2 ] && contains "$out" 'no site file' && ok "no site file is exit 2" || ko "no site file: rc=$rc -- $out"
printf 'mac_of() { return 1; }\n' >"$tmp/hosts-old.sh"
run WAKE_LAB_HOSTS="$tmp/hosts-old.sh" --
[ "$rc" -eq 2 ] && contains "$out" 'has no idle_sleep_after_of' && ! grep -q . "$FAKE_CALLS" \
  && ok "a site file without idle_sleep_after_of is exit 2, asking nothing" || ko "no row function: rc=$rc -- $out"
run -- --bogus
[ "$rc" -eq 2 ] && contains "$out" 'unknown option --bogus' && ok "an unknown option is exit 2" || ko "unknown option: rc=$rc -- $out"
run -- --help
[ "$rc" -eq 0 ] && contains "$out" 'idle_sleep_after_of' && ! grep -q . "$FAKE_CALLS" \
  && ok "--help prints the header and asks nothing" || ko "--help: rc=$rc -- $out"

echo
echo "$pass passed, $fail failed"
SUITE_AT_FOOT=1
[ "$fail" -eq 0 ]
exit "$?"
}

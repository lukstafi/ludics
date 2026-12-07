#!/bin/bash
# Put an idle native-Linux lab box to sleep once it has been quiet for the period its site row sets.
# Meant to run unattended every few minutes on the machine that drives wake-lab.sh (a launchd
# agent; see "Install" below). Each run looks at every box once and either restarts that box's
# quiet clock, lets it run, or -- once the clock has run the box's full period -- asks
# `wake-lab.sh sleep <box>`, which keeps every refusal it has (lab locks, an outstanding
# measurement reservation, logind block inhibitors, wakes_from).
#
# Usage:
#   wake-lab-idle.sh [--dry-run] [box...]   every box with an idle_sleep_after_of row, or the named ones
#   --dry-run                               say what would happen; never sleeps a box
#
# The site file (WAKE_LAB_HOSTS, default ~/.config/wake-lab/hosts.sh, the one wake-lab.sh reads)
# opts a box in with a row giving its quiet period in seconds; no row means never:
#   idle_sleep_after_of() { case "$1" in rog) echo 1800 ;; *) return 1 ;; esac; }
#
# Boundary, a fail-closed allowlist. A box is QUIET for one run only when all of these hold, and
# anything else -- an unread field, a `?`, an unanswered probe -- counts as busy:
#   - its `wake-lab.sh status` line carries exactly os=linux, linux=UP, sleep-blocks=0,
#     lane-lock=free, hold-lock=free and reservations=0;
#   - a probe over its linux ssh alias (from `wake-lab.sh endpoint-map --roles`) answers within
#     PROBE_CAP seconds, and reports no other logind session of class `user` that is not closing (a
#     desktop login, another ssh session; the probe's own session is excluded; a session whose
#     class or state cannot be read counts) and a 5-minute load average at most
#     WAKE_LAB_IDLE_LOAD_MAX (default 1.0). A failed session listing fails the probe.
# The quiet period is counted from the first quiet run, and a busy run clears it. A box not up on
# native Linux (asleep, off, booted into Windows, a macOS box) is left alone and its clock cleared,
# so the next wake starts a full period. Runs are samples: work that starts and ends between two
# of them, leaving the load average under the bound, is not seen. Two runs further apart than
# WAKE_LAB_IDLE_MAX_GAP seconds (default 1500, for runs every 600) restart the clock, so a
# stretch nobody looked at -- the driving machine asleep or off -- never counts as quiet.
#
# State: one file per box under WAKE_LAB_IDLE_STATE (default ~/.local/state/wake-lab/idle), holding
# two epoch seconds: when the box was first seen quiet, and when it was last seen quiet. A file that
# does not parse restarts the clock.
#
# Exit status: 0 every box was handled (a refused or failed sleep included: it is reported and the
# clock cleared); 2 usage, or no site file / no idle_sleep_after_of in it.
#
# Install (the machine that runs wake-lab.sh; launchd's PATH lacks Homebrew, so give it one):
#   a LaunchAgent running `/bin/bash <checkout>/scripts/wake-lab-idle.sh` with StartInterval 600,
#   EnvironmentVariables PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin, and its stdout and
#   stderr to a log file. Each run prints one line per box.
set -u

here=$(cd "$(dirname "$0")" && pwd)
WAKE_LAB=${WAKE_LAB_IDLE_WAKE_LAB:-$here/wake-lab.sh}
HOSTS_FILE=${WAKE_LAB_HOSTS:-$HOME/.config/wake-lab/hosts.sh}
STATE_DIR=${WAKE_LAB_IDLE_STATE:-$HOME/.local/state/wake-lab/idle}
LOAD_MAX=${WAKE_LAB_IDLE_LOAD_MAX:-1.0}
MAX_GAP=${WAKE_LAB_IDLE_MAX_GAP:-1500}
PROBE_CAP=${WAKE_LAB_IDLE_PROBE_CAP:-30}
NOW=${WAKE_LAB_IDLE_NOW:-$(date +%s)}

usage() { sed -n '2,/^set -u$/{/^set -u$/d;s/^# \{0,1\}//;p;}' "$0"; }

dry_run=0
boxes=()
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry_run=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "wake-lab-idle.sh: unknown option $arg" >&2; exit 2 ;;
    *) boxes+=("$arg") ;;
  esac
done

[ -r "$HOSTS_FILE" ] || { echo "wake-lab-idle.sh: no site file at $HOSTS_FILE" >&2; exit 2; }
# shellcheck source=/dev/null
. "$HOSTS_FILE"
declare -F idle_sleep_after_of >/dev/null ||
  { echo "wake-lab-idle.sh: $HOSTS_FILE has no idle_sleep_after_of; no box is put to sleep" >&2; exit 2; }

say() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

if [ "${#boxes[@]}" -eq 0 ]; then
  while read -r b _; do
    [ -n "$b" ] && idle_sleep_after_of "$b" >/dev/null 2>&1 && boxes+=("$b")
  done < <("$WAKE_LAB" endpoint-map 2>/dev/null)
  [ "${#boxes[@]}" -gt 0 ] || { say "no box has an idle_sleep_after_of row; nothing to do"; exit 0; }
fi

mkdir -p "$STATE_DIR" || { echo "wake-lab-idle.sh: cannot create $STATE_DIR" >&2; exit 2; }

record() { # record <box> <first quiet> <last quiet>
  printf '%s %s\n' "$2" "$3" >"$STATE_DIR/$1.tmp" && mv -f "$STATE_DIR/$1.tmp" "$STATE_DIR/$1"
}

# The probe run on the box itself: other live user sessions, and the 5-minute load average.
# A failed listing prints nothing the caller accepts; a session whose class or state does not read
# is counted, as a user session would be.
PROBE='own=${XDG_SESSION_ID:-}; n=0
ids=$(loginctl list-sessions --no-legend 2>/dev/null) || exit 1
for id in $(printf "%s\n" "$ids" | awk "{print \$1}"); do
  [ "$id" = "$own" ] && continue
  class=$(loginctl show-session "$id" -p Class --value 2>/dev/null) || { n=$((n + 1)); continue; }
  [ "$class" = user ] || continue
  state=$(loginctl show-session "$id" -p State --value 2>/dev/null) || { n=$((n + 1)); continue; }
  [ "$state" = closing ] && continue
  n=$((n + 1))
done
printf "IDLE_PROBE load5=%s sessions=%s\n" "$(cut -d" " -f2 /proc/loadavg)" "$n"'

# busy_reason <box>: prints why the box is busy and returns 0, returns 1 when it is quiet, and
# returns 2 (printing its status fields) when it is not up on native Linux.
busy_reason() {
  local box=$1 line f alias probe load sessions
  line=$("$WAKE_LAB" status "$box" 2>/dev/null | awk -v b="$box" '$1 == b { $1 = ""; print; exit }')
  line=$(printf '%s' "$line" | tr -s ' ' ' ' | sed 's/^ //')
  case " $line " in *" os=linux "*) ;; *) printf '%s' "${line:-status said nothing about it}"; return 2 ;; esac
  case " $line " in *" linux=UP "*) ;; *) printf '%s' "$line"; return 2 ;; esac
  for f in sleep-blocks=0 lane-lock=free hold-lock=free reservations=0; do
    case " $line " in
      *" $f "*) ;;
      *) printf 'status: %s' "$(printf '%s\n' "$line" | tr ' ' '\n' | grep "^${f%%=*}=" || echo "no ${f%%=*} field")"
         return 0 ;;
    esac
  done
  alias=$("$WAKE_LAB" endpoint-map --roles 2>/dev/null |
    awk -v b="$box" '$1 == b { for (i = 2; i <= NF; i++) if ($i ~ /^linux=/) { sub(/^linux=/, "", $i); print $i; exit } }')
  [ -n "$alias" ] || { printf 'no linux alias on its endpoint-map row'; return 0; }
  # A hard deadline: an sshd that answers and a probe that hangs would otherwise hold this run,
  # and launchd starts no other while it lasts. The alarm survives the exec into ssh.
  probe=$(perl -e 'alarm shift; exec @ARGV or exit 127' "$PROBE_CAP" \
    ssh -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 \
    "$alias" "$PROBE" 2>/dev/null </dev/null | grep -m1 '^IDLE_PROBE ')
  load=$(printf '%s' "$probe" | sed -n 's/.* load5=\([0-9.]*\) .*/\1/p')
  sessions=$(printf '%s' "$probe" | sed -n 's/.* sessions=\([0-9]*\)$/\1/p')
  [ -n "$load" ] && [ -n "$sessions" ] || { printf 'probe over %s unanswered or unreadable' "$alias"; return 0; }
  [ "$sessions" -eq 0 ] || { printf '%s other user session(s)' "$sessions"; return 0; }
  awk -v l="$load" -v m="$LOAD_MAX" 'BEGIN { exit !(l + 0 > m + 0) }' &&
    { printf 'load %s over %s' "$load" "$LOAD_MAX"; return 0; }
  return 1
}

for box in "${boxes[@]}"; do
  quiet=$(idle_sleep_after_of "$box" 2>/dev/null) || {
    say "$box: no idle_sleep_after_of row in $HOSTS_FILE; never put to sleep here"
    continue
  }
  case "$quiet" in
    ''|*[!0-9]*|0) say "$box: idle_sleep_after_of gave '$quiet', not a positive number of seconds; skipped"; continue ;;
  esac
  reason=$(busy_reason "$box"); st=$?
  if [ "$st" -eq 2 ]; then
    rm -f "$STATE_DIR/$box"
    say "$box: not up on native Linux ($reason); nothing to do"
    continue
  fi
  if [ "$st" -eq 0 ]; then
    rm -f "$STATE_DIR/$box"
    say "$box: busy ($reason); quiet clock cleared"
    continue
  fi
  since="" last=""
  read -r since last _ 2>/dev/null <"$STATE_DIR/$box"
  case "$since:$last" in
    *[!0-9:]*|:*|*:)
      record "$box" "$NOW" "$NOW"
      say "$box: quiet; clock started, sleeps after ${quiet}s of quiet"
      continue ;;
  esac
  if [ $((NOW - last)) -gt "$MAX_GAP" ]; then
    record "$box" "$NOW" "$NOW"
    say "$box: quiet, but the last look was $((NOW - last))s ago; clock restarted"
    continue
  fi
  record "$box" "$since" "$NOW"
  age=$((NOW - since))
  if [ "$age" -lt "$quiet" ]; then
    say "$box: quiet for ${age}s of ${quiet}s"
    continue
  fi
  if [ "$dry_run" = 1 ]; then
    say "$box: quiet for ${age}s; would run: wake-lab.sh sleep $box (dry run)"
    continue
  fi
  out=$("$WAKE_LAB" sleep "$box" 2>&1); rc=$?
  if [ "$rc" -eq 0 ]; then
    rm -f "$STATE_DIR/$box"
    say "$box: quiet for ${age}s; put to sleep (wake-lab.sh sleep $box)"
  else
    rm -f "$STATE_DIR/$box"
    say "$box: quiet for ${age}s, but wake-lab.sh sleep $box exited $rc: $(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -1 | sed 's/^ *//'); quiet clock cleared"
  fi
done
exit 0

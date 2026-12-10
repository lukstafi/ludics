#!/bin/bash
# Park an idle lab box once it has been quiet for the period its site row sets: a native-Linux box
# is put to sleep, and a Windows + WSL box (the site file's kind_of says wsl) is powered down.
# Meant to run unattended every few minutes on the machine that drives wake-lab.sh (a launchd
# agent; see "Install" below). Each run looks at every box once and either restarts that box's
# quiet clock, lets it run, or -- once the clock has run the box's full period -- asks
# `wake-lab.sh sleep <box>`, or `wake-lab.sh down <box>` for a WSL box, which keeps every refusal
# it has (lab locks, an outstanding measurement reservation, logind block inhibitors, wakes_from).
# A WSL box gets `down` because a Windows `sleep` is SetSuspendState, which may hibernate, and a
# box that wakes over the LAN from power-off alone (elite) would wait there for its power button.
#
# Usage:
#   wake-lab-idle.sh [--dry-run] [box...]   every box with an idle_sleep_after_of row, or the named ones
#   --dry-run                               say what would happen; never parks a box
#
# The site file (WAKE_LAB_HOSTS, default ~/.config/wake-lab/hosts.sh, the one wake-lab.sh reads)
# opts a box in with a row giving its quiet period in seconds; no row means never:
#   idle_sleep_after_of() { case "$1" in rog) echo 1800 ;; *) return 1 ;; esac; }
#
# Boundary, a fail-closed allowlist. A box is QUIET for one run only when all of these hold, and
# anything else -- an unread field, a `?`, an unanswered probe -- counts as busy. A native-Linux
# box (any kind but wsl):
#   - its `wake-lab.sh status` line carries exactly os=linux, linux=UP, sleep-blocks=0,
#     lane-lock=free, hold-lock=free and reservations=0;
#   - a probe over its linux ssh alias (from `wake-lab.sh endpoint-map --roles`) answers within
#     PROBE_CAP seconds, and reports no other logind session of class `user` that is not closing (a
#     desktop login, another ssh session; the probe's own session is excluded; a session whose
#     class or state cannot be read counts) and a 5-minute load average at most
#     WAKE_LAB_IDLE_LOAD_MAX (default 1.0). A failed session listing fails the probe.
# A WSL box:
#   - its status line carries exactly os=windows, lan=UP or win=UP, lane-lock=free,
#     hold-lock=free and reservations=0. os=wsl is busy: a guest answered;
#   - a PowerShell probe over a Windows ssh alias that is up (lan before win, the order
#     `wake-lab.sh down` picks its own route in; win is tried when lan is up and prints no probe
#     line), on a connection of its own, answers within
#     PROBE_CAP seconds, and reports at most WAKE_LAB_IDLE_LOAD_MAX busy logical processors over
#     its 10-second sample (the host's counter includes a guest's work), and then, read after the
#     sample: no logged-in user (a console or remote-desktop session, a disconnected one
#     included), no ssh connection to the box's sshd beside the probe's own, and no running WSL
#     guest (`wsl.exe -l --running`, and any vmmem process, which is host-wide). A reading that
#     failed is a `?` in the probe's line. Windows has no inhibitor to refuse a shutdown and `down`
#     closes programs unasked, so a running guest is busy whatever it is doing: a fleet run keeps
#     the hold lock, and a guest nothing is attached to stops within a minute.
# The quiet period is counted from the first quiet run, and a busy run clears it. A box not up on
# the OS its kind is read on (asleep, off, a Linux box booted into Windows, a macOS box) is left
# alone and its clock cleared, so the next wake starts a full period. Runs are samples: work that
# starts and ends between two of them, leaving the load under the bound, is not seen. Two runs
# further apart than WAKE_LAB_IDLE_MAX_GAP seconds (default 1500, for runs every 600) restart the
# clock, so a stretch nobody looked at -- the driving machine asleep or off -- never counts as
# quiet.
#
# State: one file per box under WAKE_LAB_IDLE_STATE (default ~/.local/state/wake-lab/idle), holding
# two epoch seconds: when the box was first seen quiet, and when it was last seen quiet. A file that
# does not parse restarts the clock.
#
# Exit status: 0 every box was handled (a refused or failed sleep or power-down included: it is
# reported and the clock cleared); 2 usage, or no site file / no idle_sleep_after_of in it.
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

# The Windows probe, PowerShell read from stdin (`powershell -Command -`), so every statement is
# one line. Each field stays `?` unless its own reading succeeded:
#   load    the two processor readings must be a later one after an earlier one. It is busy time
#           as a share of the sample, times the logical processors, so it reads like a load average;
#   users   quser exits 0 under a header line when somebody is logged in. Its exit 1 with no
#           output is nobody, or a query that failed, so nobody is read from the process list
#           instead: no session holds a shell (explorer, sihost), in a listing that found the
#           probe's own process;
#   ssh     the count must find the probe's own connection;
#   guests  wsl.exe must exit 0 and the process list must have found the probe; the larger of the
#           distributions it lists, which are this account's, and the vmmem processes, anyone's.
# The sample comes first, so the other three are read as late as the probe can read them.
IFS= read -r -d '' WIN_PROBE <<'PS'
$c = "Win32_PerfRawData_Counters_ProcessorInformation"; $f = "Name='_Total'"
$a = Get-CimInstance $c -Filter $f -ErrorAction SilentlyContinue; Start-Sleep -Seconds 10; $b = Get-CimInstance $c -Filter $f -ErrorAction SilentlyContinue
$l = "?"; if ($a -and $b -and $b.Timestamp_Sys100NS -gt $a.Timestamp_Sys100NS) { $x = (1 - ($b.PercentProcessorTime - $a.PercentProcessorTime) / ($b.Timestamp_Sys100NS - $a.Timestamp_Sys100NS)) * [Environment]::ProcessorCount; if ($x -lt 0) { $x = 0 }; $l = $x.ToString("0.00", [cultureinfo]::InvariantCulture) }
$p = @(Get-Process -ErrorAction SilentlyContinue); $seen = @($p | Where-Object { $_.Id -eq $PID }).Count -eq 1
$shells = @($p | Where-Object { $_.ProcessName -eq "explorer" -or $_.ProcessName -eq "sihost" } | ForEach-Object { $_.SessionId } | Sort-Object -Unique).Count
$global:LASTEXITCODE = -1; $q = @(quser.exe 2>$null); $qrc = $LASTEXITCODE
$u = "?"; if ($seen -and $qrc -eq 0 -and $q.Count -ge 2) { $u = [Math]::Max($q.Count - 1, $shells) } elseif ($seen -and $qrc -eq 1 -and $q.Count -eq 0) { $u = $shells }
$ids = @($p | Where-Object { $_.ProcessName -like "sshd*" } | ForEach-Object { $_.Id })
$s = "?"; try { $n = @(Get-NetTCPConnection -State Established -ErrorAction Stop | Where-Object { $ids -contains $_.OwningProcess }).Count; if ($n -ge 1) { $s = $n - 1 } } catch { }
$env:WSL_UTF8 = "1"; $global:LASTEXITCODE = -1; $w = @(wsl.exe -l --running -q 2>$null); $wrc = $LASTEXITCODE
$vms = @($p | Where-Object { $_.ProcessName -like "vmmem*" }).Count
$g = "?"; if ($seen -and $wrc -eq 0) { $g = [Math]::Max(@($w | Where-Object { ($_ -replace "`0", "").Trim() }).Count, $vms) }
"IDLE_PROBE load=$l users=$u ssh=$s guests=$g"
PS

alias_of() { # alias_of <box> <role> -- the box's ssh alias for that endpoint role, empty if it has none
  "$WAKE_LAB" endpoint-map --roles 2>/dev/null |
    awk -v b="$1" -v r="$2=" '$1 == b { for (i = 2; i <= NF; i++) if (index($i, r) == 1) { print substr($i, length(r) + 1); exit } }'
}

# probe_line <alias> <remote command> -- the IDLE_PROBE line the box prints; stdin is the caller's.
# A hard deadline: an sshd that answers and a probe that hangs would otherwise hold this run,
# and launchd starts no other while it lasts. The alarm survives the exec into ssh. The probe
# never shares a multiplexed connection (ControlPath=none): the Windows probe counts the other
# connections to the box, and a shell riding the one it came in on would not be one of them.
probe_line() {
  perl -e 'alarm shift; exec @ARGV or exit 127' "$PROBE_CAP" \
    ssh -o BatchMode=yes -o ControlPath=none -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 \
    "$1" "$2" 2>/dev/null | tr -d '\r' | grep -m1 '^IDLE_PROBE '
}

# off_field <status line> <field=value>... -- prints the first field that is not at that value and
# returns 0; returns 1 when every one is.
off_field() {
  local line=$1 f
  shift
  for f in "$@"; do
    case " $line " in
      *" $f "*) ;;
      *) printf 'status: %s' "$(printf '%s\n' "$line" | tr ' ' '\n' | grep "^${f%%=*}=" || echo "no ${f%%=*} field")"
         return 0 ;;
    esac
  done
  return 1
}

over_load() { awk -v l="$1" -v m="$LOAD_MAX" 'BEGIN { exit !(l + 0 > m + 0) }'; }

# busy_reason <box> <kind>: prints why the box is busy and returns 0, returns 1 when it is quiet,
# and returns 2 (printing its status fields) when it is not up on the OS its kind is read on.
busy_reason() {
  local box=$1 kind=$2 line r up="" tried="" alias probe="" load sessions users conns guests
  line=$("$WAKE_LAB" status "$box" 2>/dev/null | awk -v b="$box" '$1 == b { $1 = ""; print; exit }')
  line=$(printf '%s' "$line" | tr -s ' ' ' ' | sed 's/^ //')
  if [ "$kind" = wsl ]; then
    case " $line " in *" os=windows "*|*" os=wsl "*) ;; *) printf '%s' "${line:-status said nothing about it}"; return 2 ;; esac
    off_field "$line" os=windows lane-lock=free hold-lock=free reservations=0 && return 0
    # The first route that is up and prints a probe line is the reading; a route that prints
    # none (a connection that fails after status saw it up) hands over to the next.
    for r in lan win; do
      case " $line " in *" $r=UP "*) ;; *) continue ;; esac
      up="$up $r"
      alias=$(alias_of "$box" "$r")
      [ -n "$alias" ] || continue
      tried="$tried $alias"
      probe=$(probe_line "$alias" 'powershell -NoProfile -NonInteractive -Command -' <<<"$WIN_PROBE")
      [ -z "$probe" ] || break
    done
    [ -n "$up" ] || { printf 'status: neither lan=UP nor win=UP'; return 0; }
    [ -n "$tried" ] || { printf 'no%s alias on its endpoint-map row' "$(printf '%s' "$up" | sed 's/ lan win/ lan or win/')"; return 0; }
    alias=$(printf '%s' "${tried# }" | sed 's/ / or /')
    load=$(printf '%s' "$probe" | sed -n 's/.* load=\([0-9][0-9.]*\) .*/\1/p')
    users=$(printf '%s' "$probe" | sed -n 's/.* users=\([0-9][0-9]*\) .*/\1/p')
    conns=$(printf '%s' "$probe" | sed -n 's/.* ssh=\([0-9][0-9]*\) .*/\1/p')
    guests=$(printf '%s' "$probe" | sed -n 's/.* guests=\([0-9][0-9]*\)$/\1/p')
    [ -n "$load" ] && [ -n "$users" ] && [ -n "$conns" ] && [ -n "$guests" ] ||
      { printf 'probe over %s unanswered or unreadable' "$alias"; return 0; }
    [ "$users" -eq 0 ] || { printf '%s logged-in user(s)' "$users"; return 0; }
    [ "$conns" -eq 0 ] || { printf '%s other ssh connection(s)' "$conns"; return 0; }
    [ "$guests" -eq 0 ] || { printf '%s running WSL guest(s)' "$guests"; return 0; }
    over_load "$load" && { printf 'load %s over %s' "$load" "$LOAD_MAX"; return 0; }
    return 1
  fi
  case " $line " in *" os=linux "*) ;; *) printf '%s' "${line:-status said nothing about it}"; return 2 ;; esac
  case " $line " in *" linux=UP "*) ;; *) printf '%s' "$line"; return 2 ;; esac
  off_field "$line" sleep-blocks=0 lane-lock=free hold-lock=free reservations=0 && return 0
  alias=$(alias_of "$box" linux)
  [ -n "$alias" ] || { printf 'no linux alias on its endpoint-map row'; return 0; }
  probe=$(probe_line "$alias" "$PROBE" </dev/null)
  load=$(printf '%s' "$probe" | sed -n 's/.* load5=\([0-9.]*\) .*/\1/p')
  sessions=$(printf '%s' "$probe" | sed -n 's/.* sessions=\([0-9]*\)$/\1/p')
  [ -n "$load" ] && [ -n "$sessions" ] || { printf 'probe over %s unanswered or unreadable' "$alias"; return 0; }
  [ "$sessions" -eq 0 ] || { printf '%s other user session(s)' "$sessions"; return 0; }
  over_load "$load" && { printf 'load %s over %s' "$load" "$LOAD_MAX"; return 0; }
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
  kind="" verb=sleep parks=sleeps parked="put to sleep" os="native Linux"
  declare -F kind_of >/dev/null && kind=$(kind_of "$box" 2>/dev/null)
  [ "$kind" = wsl ] && { verb=down parks="goes down" parked="powered down" os=Windows; }
  reason=$(busy_reason "$box" "$kind"); st=$?
  if [ "$st" -eq 2 ]; then
    rm -f "$STATE_DIR/$box"
    say "$box: not up on $os ($reason); nothing to do"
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
      say "$box: quiet; clock started, $parks after ${quiet}s of quiet"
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
    say "$box: quiet for ${age}s; would run: wake-lab.sh $verb $box (dry run)"
    continue
  fi
  out=$("$WAKE_LAB" "$verb" "$box" 2>&1); rc=$?
  if [ "$rc" -eq 0 ]; then
    rm -f "$STATE_DIR/$box"
    say "$box: quiet for ${age}s; $parked (wake-lab.sh $verb $box)"
  else
    rm -f "$STATE_DIR/$box"
    say "$box: quiet for ${age}s, but wake-lab.sh $verb $box exited $rc: $(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -1 | sed 's/^ *//'); quiet clock cleared"
  fi
done
exit 0

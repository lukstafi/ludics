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
# A WSL box kept up only by a hold that nothing uses (`kick-wsl --hold` whose owner forgot it) is
# released first, with `wake-lab.sh unhold <box>`: see "A held WSL box" below.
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
#     PROBE_CAP seconds, and reports no counted logind session and a 5-minute load average at most
#     WAKE_LAB_IDLE_LOAD_MAX (default 1.0). A failed session listing fails the probe. Every session
#     of class `user` beside the probe's own is counted. An unread Class, State, User, Remote,
#     Type or LockedHint counts too. The exceptions are:
#       - a live local desktop with Remote=no, Type=wayland or x11 and LockedHint=yes. IdleHint
#         plays no part. A `claude` (as defined in the closing-session rule below) anywhere in
#         that user's slice outside the probe's own scope keeps the login counted. The slice is
#         read twice, list and processes both times, and a claude in either read counts. A list
#         that fails or is empty keeps the login counted too, and so does a process that did not
#         read, unless /proc shows that it ended: no entry (on a box that shows other users'
#         processes), or a zombie with no thread left. Absence from a later list is no such sign,
#         since a list can miss a live process that systemd is moving to another cgroup. A process
#         that starts, or becomes a claude, after the second list is taken is not looked for.
#         Other light jobs left in a desktop terminal can be suspended if neither the load bound
#         nor a sleep inhibitor catches them.
#       - a remote session holding only idle plumbing of the Claude desktop app's ssh connection, at
#         least one of them the app's own server. The recognised forms, a closed list, read from
#         the session scope's cgroup.procs and each process's comm and command line:
#           sshd-session   titled `sshd-session: <user> [priv]` or `sshd-session: <user>@notty`
#           sftp-server    run as /usr/lib/openssh/sftp-server, with no arguments
#           server         run as <home>/.claude/remote/srv/<hex>/server, its first argument
#                          --bridge or --serve (later arguments are not read)
#         Any other process keeps the session counted, a `claude` under the server included, and so
#         does one that does not read, and a scope that cannot be read, has a child cgroup, or whose
#         process list changed during each of three looks. An ssh tunnel or an sftp transfer with
#         no app server is counted; a file the app itself is copying is not seen;
#       - a closing one, on one of two positive readings. Its scope was read in full and holds
#         neither a `claude` (its comm or its program's file name, or a program under
#         .claude/remote/ccd-cli/) nor the app's `server --serve` with any process outside the
#         list. Or nothing of that kind was seen and its scope is gone: a search of the directory
#         that would hold it succeeded and did not find it. Every other outcome of any read counts
#         it. The app's first connection leaves that server behind in its own, now closing, scope,
#         and later connections reach it through a --bridge, so that is where a Code session's
#         `claude` runs. Anything else a closed login left running is not counted, a command a dead
#         `claude` started included.
#     The probe trusts the box's own tools (find, cat, loginctl) to report what the kernel shows
#     when they exit 0; a tool that exits 0 and misreports is past this boundary.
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
#     closes programs unasked, so a running guest is busy whatever it is doing: a guest nothing is
#     attached to stops within a minute, and one that a hold keeps up is read by the next list.
# A held WSL box, os=wsl with hold-lock=held, is quiet too when nothing uses its guest. In place
# of the list above, all of these must hold:
#   - its status line carries exactly os=wsl, lane-lock=free, hold-lock=held and reservations=0, and
#     the hold's text, as status shows it, is that of `--hold`: wake-lab --hold (pid N, since T). A
#     power verb's or an unnamed holder's is busy. os=windows with a held hold lock (a guest that
#     does not answer) stays busy;
#   - the lane lock of every box on the endpoint map reads free on this machine: a sweep holds its
#     boxes for hours, and between two of its parts one of them can show no lane lock;
#   - the Windows probe's load and users are as above, guests is exactly 1, and ssh exactly 1: the
#     holder's own channel is a connection to the box's sshd;
#   - a probe over the box's wsl alias finds nobody in the guest: it reads every process there and
#     counts each one but these, a closed list:
#       the guest's services    of a user id below 1000 or 65534, in the cgroup /init.scope or one
#                               under /system.slice, or WSL's own init tree (cgroup /../..)
#       the user's manager      `systemd --user` and (sd-pam) in user@<uid>.service/init.scope, and
#                               the session bus in its session.slice/dbus.service
#       WSL's boot login        `login -- <user>` started by WSL's init, and its idle `-bash`
#       a holder                `sh -s wlh-<n>-<n>-<n>` under a WSL relay, a leaked one included
#       WSL's relays            root's /init, named SessionLeader or Relay(<n>); what one runs is
#                               read on its own
#       the probe's own         logind session scope
#     So a fleet worker in a detached tmux session counts at no load and with no ssh session, and so
#     do an ssh login, a console shell (root's too) and the holder of a test slot, which is a flock
#     that a process of the login user keeps. A process that does not read makes the box busy,
#     unless its /proc entry is gone. A service or container that runs as a system user under
#     /system.slice is not counted, whatever it does; its load is;
#   - the hold's text is the same in every run of the period. A new hold restarts the clock, and so
#     does a `--hold` that found the holder running, since that renews the text's `since`.
# A dashboard's short connections come and go, so the ssh count and the guest are looked at again a
# few times before they count as busy; one look that finds nobody is as good a reading as a first.
# A reading that failed is not looked at again. Nothing that a command printed before it failed is
# used anywhere here: a run whose first endpoint map fails looks at no box.
# Once the period is over, all of that is read again, and the box is left alone unless it is quiet
# under the same hold. Then the run asks `unhold` to end that hold and no other, waits up to
# WAKE_LAB_IDLE_STOP_WAIT seconds (default 180) for the guest to stop, takes the ordinary reading of
# a WSL box without a hold, and asks `down` only when that is quiet. What is left:
#   - work that starts in the guest in the seconds between the last guest probe and `unhold`, with
#     no reservation, lane lock or hold of its own, loses the guest, which stops within a minute. A
#     reservation or lane lock on the box is read once more after that probe. A hold taken or
#     renewed at any moment is kept: `unhold` refuses it, as it does one whose release it cannot
#     mark. What shows up later, by the reading before
#     `down`, keeps the box up;
#   - a sweep that takes its first lane lock, on another box, in the seconds after the last look at
#     the whole lab;
#   - work that starts between the last reading and `down`, as on any box parked here. `down` itself
#     still refuses a lab lock or a measurement reservation.
# An `unhold` that finds the holder already dead (its exit 2) ends nothing: the line reports the lost
# hold, nothing is powered down, and the box reads busy, a guest without a hold, until the guest
# stops, or a plain `unhold` or a new `--hold` has seen to what the holder left there.
# An `unhold` that fails, or cannot show that its holder left the guest (its exit 3, #192), ends in
# no `down`: the clock is cleared, the line says so, and the box stays up. Later runs then read a
# guest without a hold, which is busy, until the guest stops or `unhold` is run again by hand.
# The quiet period is counted from the first quiet run, and a busy run clears it. A box not up on
# the OS its kind is read on (asleep, off, a Linux box booted into Windows, a macOS box) is left
# alone and its clock cleared, so the next wake starts a full period. Runs are samples: work that
# starts and ends between two of them, leaving the load under the bound, is not seen. A box is parked
# only after consecutive quiet runs over its whole period, and one busy run clears the clock, so a
# misreading confined to one run (a session whose processes change between two reads of it) is
# outside what the probe promises: that a session live across runs is counted on a run. Two runs
# further apart than WAKE_LAB_IDLE_MAX_GAP seconds (default 1500, for runs every 600) restart the
# clock, so a stretch nobody looked at -- the driving machine asleep or off -- never counts as
# quiet.
#
# State: one file per box under WAKE_LAB_IDLE_STATE (default ~/.local/state/wake-lab/idle), holding
# two epoch seconds: when the box was first seen quiet, and when it was last seen quiet. The rest of
# the line is the text of the hold it was quiet under, absent without one; a script from before
# ludics#1727 ignores it. A file that does not parse, or names another hold than this run's (none
# included), restarts the clock.
# Beside it, <box>.json says what the last run found: one JSON object, replaced whole on every run
# for each box looked at (one with a usable idle_sleep_after_of row), --dry-run included. A reader
# judges its age by `at`. Its fields:
#   version      1
#   box          the box's name
#   at           epoch seconds of the run
#   verdict      busy | quiet | not-up (not on the OS its kind is read on) | parked (this run put it
#                to sleep or powered it down) | park-failed (wake-lab.sh refused or failed to)
#   reason       the text of the log line: the first busy signal found, the status fields of a box
#                that is not up, the last line of a failed park, how an unhold failed; empty for
#                quiet and parked
#   quiet_since  epoch seconds the quiet clock started at; null unless the verdict is quiet
#   park_after   the box's quiet period in seconds
#   park         the wake-lab.sh verb that parks it: sleep | down
#   sessions     the other user sessions of a native-Linux box, as a list of objects; null when they
#                were not read (a WSL box, a probe that did not answer, or an earlier busy signal,
#                which ends the run's look at the box). Closing sessions are listed only when
#                counted. In each, null is a field that did not read:
#     id         logind's session id, a string
#     remote     true | false
#     since      when it started, as 2026-12-13T11:49:05Z
#     leader     the name of its leader process
#     process    the name of a process outside the recognised plumbing forms, `claude` for one in a
#                closing session or a locked desktop's user slice; null also for a skipped desktop
#                or when every process is plumbing
#     counted    true when it keeps the box awake; false for idle app plumbing or a skipped desktop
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
STOP_WAIT=${WAKE_LAB_IDLE_STOP_WAIT:-180}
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

# lab <argument>...: what wake-lab.sh prints, once it has exited 0. A failure prints nothing, so
# nothing it had said by then is used. Every read of wake-lab.sh here goes through this.
lab() {
  local out
  out=$("$WAKE_LAB" "$@" 2>/dev/null) || return 1
  printf '%s\n' "$out"
}

say() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

if [ "${#boxes[@]}" -eq 0 ]; then
  rows=$(lab endpoint-map) || { say "the endpoint map did not read; no box looked at"; exit 0; }
  while read -r b _; do
    [ -n "$b" ] && idle_sleep_after_of "$b" >/dev/null 2>&1 && boxes+=("$b")
  done <<<"$rows"
  [ "${#boxes[@]}" -gt 0 ] || { say "no box has an idle_sleep_after_of row; nothing to do"; exit 0; }
fi

mkdir -p "$STATE_DIR" || { echo "wake-lab-idle.sh: cannot create $STATE_DIR" >&2; exit 2; }

record() { # record <box> <first quiet> <last quiet> [hold text]
  printf '%s %s%s\n' "$2" "$3" "${4:+ $4}" >"$STATE_DIR/$1.tmp" && mv -f "$STATE_DIR/$1.tmp" "$STATE_DIR/$1"
}

# publish <verdict> <reason> [quiet since]: the current box's <box>.json (the header's fields).
publish() {
  local text
  text=$(printf '%s' "$2" | LC_ALL=C tr -d '\000-\037' | LC_ALL=C sed 's/\\/\\\\/g; s/"/\\"/g')
  printf '{"version": 1, "box": "%s", "at": %s, "verdict": "%s", "reason": "%s", "quiet_since": %s, "park_after": %s, "park": "%s", "sessions": %s}\n' \
    "$box" "$NOW" "$1" "$text" "${3:-null}" "$quiet" "$verb" "$sessions_json" \
    >"$STATE_DIR/$box.json.tmp" && mv -f "$STATE_DIR/$box.json.tmp" "$STATE_DIR/$box.json"
}

# The probe run on the box itself: the 5-minute load average, how many other user sessions count
# (the header's rule), and one word per session read, its fields joined by commas:
#   <id>,<remote|local>,<since>,<leader>,<a process outside the plumbing forms>,<counted|app-only|locked>
# A field that did not read is `?`, and `-` is no such process. A failed listing prints nothing the
# caller accepts.
IFS= read -r -d '' PROBE <<'SH'
own=${XDG_SESSION_ID:-}; n=0; words=
nl='
'
name() { c=$(cat "/proc/$1/comm" 2>/dev/null | tr -cd 'A-Za-z0-9._:@()-'); case "$c" in ''|-) c='?' ;; esac; printf '%s' "$c"; }
# A process can be named server and still be a claude by its executable path. Either field alone
# shows a claude: one that is exiting loses its command line before its name, then both.
read_process() {
  args=$({ tr '\0' '\n' <"/proc/$1/cmdline"; } 2>/dev/null) || args=
  comm=$(cat "/proc/$1/comm" 2>/dev/null) || comm=
  exe=${args%%"$nl"*}; rest=${args#*"$nl"}
  if [ "$comm" = claude ]; then claude=1; fi
  case "$exe" in claude|*/claude|*/.claude/remote/ccd-cli/*) claude=1 ;; esac
  [ -n "$args" ] && [ -n "$comm" ] || return 2
}
# plumbing <pid>: 0 for one of the recognised forms, setting app for the app's server and serve for
# --serve; 1 for another process, setting claude for a claude; 2 for one that does not read.
plumbing() {
  read_process "$1" || return 2
  [ "$claude" = 0 ] || return 1
  case "$comm" in
    sshd-session) case "$args" in "sshd-session: "*" [priv]"|"sshd-session: "*"@notty") return 0 ;; esac ;;
    sftp-server) [ "$args" = /usr/lib/openssh/sftp-server ] && return 0 ;;
    server)
      printf '%s\n' "$exe" | grep -Eq '^/.+/\.claude/remote/srv/[0-9a-f]+/server$' || return 1
      case "${rest%%"$nl"*}" in --bridge) app=1; return 0 ;; --serve) app=1; serve=1; return 0 ;; esac ;;
  esac
  return 1
}
# scan <scope directory>: sets app (the app's server is there), unread (1: something in the scope did
# not read, by the read's exit status), other (a process that is not plumbing, or - for none) and
# blocked: 1 once a look has seen what counts, which is any process that is not plumbing in a live
# session, and a claude, or one beside the app's --serve, in a closing one. That ends the scan, and
# nothing later clears it. Any other look is conclusive only when the process list is the same after
# it as before; otherwise the scope is looked at again.
scan() {
  blocked=0
  for look in 1 2 3; do
    app=0; serve=0; claude=0; unread=1; other='?'
    pids=$(cat "$1/cgroup.procs" 2>/dev/null) || return
    grep -qx 'nr_descendants 0' "$1/cgroup.stat" 2>/dev/null || return
    unread=0; other=-
    for p in $pids; do
      plumbing "$p"
      case $? in
        1) [ "$other" != - ] || other=$(name "$p") ;;
        2) unread=1 ;;
      esac
      [ "$claude" = 0 ] || other=claude
      [ "$other" = - ] || [ "$state$claude$serve" = closing00 ] || { blocked=1; return; }
    done
    again=$(cat "$1/cgroup.procs" 2>/dev/null) || break
    [ "$again" != "$pids" ] || { [ "$unread" = 0 ] || other='?'; return; }
  done
  unread=1; other='?'
}
# ended <pid>: 0 only on positive evidence. Under hidepid a live process has no entry either, and
# then pid 1, which is root's, has none. A zombie can be the first thread of a process whose others
# still run. The entry is looked for last, since the process may be reaped before its status is read.
ended() {
  [ -e /proc/1 ] || return 1
  awk '/^State:[ \t]*[ZX]/ { z = 1 } /^Threads:[ \t]*[01]$/ { t = 1 } END { exit !(z && t) }' \
    "/proc/$1/status" 2>/dev/null || [ ! -e "/proc/$1" ]
}
# GNOME can put a terminal under user@<uid>.service, outside the session scope. Prune the
# probe's own scope: the find and cat reading the lists would be gone by the time we read /proc.
# The second look reads every process again, not only the new ones: a shell seen in the first may
# have become a claude under the same pid. The lists need not match, or a loop of short commands in
# a terminal would keep the box awake.
slice_clear() {
  other='?'; claude=0
  for look in 1 2; do
    pids=$(find "$1" -path "$1/session-$own.scope" -prune -o -name cgroup.procs -exec cat {} + 2>/dev/null) &&
      [ -n "$pids" ] || return 1
    for p in $pids; do
      read_process "$p"; read=$?
      [ "$claude" = 0 ] || { other=claude; return 1; }
      [ "$read" = 0 ] || ended "$p" || return 1
    done
  done
  other=-
}
ids=$(loginctl list-sessions --no-legend 2>/dev/null) || exit 1
for id in $(printf '%s\n' "$ids" | awk '{print $1}'); do
  [ "$id" = "$own" ] && continue
  class=$(loginctl show-session "$id" -p Class --value 2>/dev/null) && [ -n "$class" ] || { n=$((n + 1)); words="$words $id,?,?,?,?,counted"; continue; }
  [ "$class" = user ] || continue
  state=$(loginctl show-session "$id" -p State --value 2>/dev/null) && [ -n "$state" ] || { n=$((n + 1)); words="$words $id,?,?,?,?,counted"; continue; }
  about=$(TZ=UTC loginctl show-session "$id" -p User -p Remote -p Type -p LockedHint -p Timestamp -p Leader 2>/dev/null) || about=
  uid=$(printf '%s\n' "$about" | sed -n 's/^User=//p')
  where=$(printf '%s\n' "$about" | sed -n 's/^Remote=yes$/remote/p; s/^Remote=no$/local/p')
  type=$(printf '%s\n' "$about" | sed -n 's/^Type=//p')
  locked=$(printf '%s\n' "$about" | sed -n 's/^LockedHint=//p')
  case "$uid" in ''|*[!0-9]*) uid= ;; esac
  if [ -z "$uid" ] || [ -z "$where" ] || [ -z "$type" ] || [ -z "$locked" ]; then
    n=$((n + 1)); words="$words $id,?,?,?,?,counted"; continue
  fi
  scope=/sys/fs/cgroup/user.slice/user-$uid.slice/session-$id.scope
  verdict=counted
  if [ "$state" != closing ] && [ "$where" = local ] && [ "$locked" = yes ] &&
     { [ "$type" = wayland ] || [ "$type" = x11 ]; }; then
    if slice_clear "${scope%/*}"; then verdict=locked; fi
  else
    scan "$scope"
    # A closing session holding nothing that counts is skipped on a positive reading alone: the scope
    # was read in full, or a search that succeeded finds no such scope.
    if [ "$state" = closing ] && [ "$blocked" = 0 ]; then
      [ "$unread" = 1 ] || continue
      found=$(find "${scope%/*}" -mindepth 1 -maxdepth 1 -name "${scope##*/}" 2>/dev/null) && [ -z "$found" ] && continue
    fi
    if [ "$where" = remote ] && [ "$app" = 1 ] && [ "$other" = - ]; then verdict=app-only; fi
  fi
  since=$(printf '%s\n' "$about" | sed -n 's/^Timestamp=[A-Z][a-z]* \([0-9-]*\) \([0-9:]*\) UTC$/\1T\2Z/p')
  leader=$(name "$(printf '%s\n' "$about" | sed -n 's/^Leader=//p')")
  [ "$verdict" != counted ] || n=$((n + 1))
  words="$words $id,${where:-?},${since:-?},$leader,$other,$verdict"
done
printf 'IDLE_PROBE load5=%s sessions=%s:%s\n' "$(cut -d' ' -f2 /proc/loadavg)" "$n" "$words"
SH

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

# The probe of a held WSL box's guest: who is in it beside the header's closed list. It prints
# guest=clear once two passes in a row over /proc find nobody (a process can start another and end
# while one pass is under way), and otherwise the names the last pass counted. A process that is
# there and did not read ends it at once with guest=unread, whatever a later look would find: only
# somebody who was seen, and has gone, is looked at again. It prints nothing when its own session
# scope is not known, since it cannot leave itself out, or when a pass did not list pid 1: a /proc
# that hides other users' processes, or a listing that failed.
IFS= read -r -d '' GUEST_PROBE <<'SH'
# Each reader leaves its answer in a variable, and sets unread when there was none. The shell's own
# `read` forks nothing, so a pass over a guest's processes is short.
cgroup_of() { cg=; while IFS= read -r l; do case "$l" in 0::*) cg=${l#0::} ;; esac; done <"/proc/$1/cgroup"; [ -n "$cg" ] || unread=1; } 2>/dev/null
comm_of() { comm=; IFS= read -r comm <"/proc/$1/comm"; [ -n "$comm" ] || unread=1; } 2>/dev/null
ids_of() { uid= ppid=; while read -r k v _; do case "$k" in Uid:) uid=$v ;; PPid:) ppid=$v ;; esac; done <"/proc/$1/status"; [ -n "$uid" ] && [ -n "$ppid" ] || unread=1; } 2>/dev/null
args_of() { args=$(tr '\0' ' ' <"/proc/$1/cmdline") || unread=1; while case "$args" in *' ') ;; *) false ;; esac; do args=${args% }; done; } 2>/dev/null
# known <pid>: 0 when the process is on the closed list.
known() {
  unread=0
  cgroup_of "$1"; comm_of "$1"; name=$comm; ids_of "$1"
  [ "$unread" = 0 ] || return 1
  [ "$cg" != "$own" ] || return 0
  if [ "$uid" -lt 1000 ] || [ "$uid" = 65534 ]; then
    case "$cg" in /init.scope|/system.slice/*|/../..) return 0 ;; esac
  fi
  args_of "$1"
  case "$cg" in
    "/user.slice/user-$uid.slice/user@$uid.service/init.scope")
      case "$args" in "/usr/lib/systemd/systemd --user"|"(sd-pam)") return 0 ;; esac ;;
    "/user.slice/user-$uid.slice/user@$uid.service/session.slice/dbus.service")
      case "$args" in "/usr/bin/dbus-daemon --session "*) return 0 ;; esac ;;
    /user.slice/user-*.slice/session-*.scope)
      [ "$args" != -bash ] || { args_of "$ppid"; ids_of "$ppid"; }
      case "$uid:$args" in "0:login -- "*) comm_of "$ppid"; case "$comm" in "init-systemd("*) return 0 ;; esac ;; esac ;;
    /non-systemd)
      [ "$uid:$args:$comm" != 0:/init:SessionLeader ] || return 0
      if printf '%s\n' "$args" | grep -Eqx 'sh -s wlh-[0-9]+-[0-9]+-[0-9]+'; then comm_of "$ppid"; args_of "$ppid"; ids_of "$ppid"; fi
      case "$uid:$args:$comm" in "0:/init:Relay("*")") return 0 ;; esac ;;
  esac
  return 1
}
cgroup_of self; own=$cg
case "$own" in /user.slice/user-*.slice/session-*.scope) ;; *) exit 1 ;; esac
clear=0
for look in 1 2 3 4 5 6; do
  names= listed=
  for d in /proc/[0-9]*; do
    p=${d##*/}
    [ "$p" != 1 ] || listed=1
    known "$p" && continue
    [ -e "/proc/$p" ] || continue
    name=$(printf '%s' "$name" | tr -cd 'A-Za-z0-9._:@()-')
    [ "$unread" = 0 ] || { echo "IDLE_PROBE guest=unread ${name:-?}"; exit; }
    case ",$names," in *",${name:-?},"*) ;; *) names="$names${names:+,}${name:-?}" ;; esac
  done
  [ -n "$listed" ] || exit 1
  if [ -z "$names" ]; then clear=$((clear + 1)); [ "$clear" -lt 2 ] || break; else clear=0; sleep 2; fi
done
if [ "$clear" -ge 2 ]; then echo 'IDLE_PROBE guest=clear'; else echo "IDLE_PROBE guest=busy $names"; fi
SH

alias_of() { # alias_of <box> <role> -- the box's ssh alias for that endpoint role, empty if it has none
  local rows
  rows=$(lab endpoint-map --roles) || return 1
  awk -v b="$1" -v r="$2=" '$1 == b { for (i = 2; i <= NF; i++) if (index($i, r) == 1) { print substr($i, length(r) + 1); exit } }' <<<"$rows"
}

# probe_line <alias> <remote command> -- the IDLE_PROBE line the box prints; stdin is the caller's.
# A hard deadline: an sshd that answers and a probe that hangs would otherwise hold this run,
# and launchd starts no other while it lasts. The alarm survives the exec into ssh. The probe
# never shares a multiplexed connection (ControlPath=none): the Windows probe counts the other
# connections to the box, and a shell riding the one it came in on would not be one of them.
# A connection that failed at any point has given no reading, whatever line it had printed by then.
probe_line() {
  local out
  out=$(perl -e 'alarm shift; exec @ARGV or exit 127' "$PROBE_CAP" \
    ssh -o BatchMode=yes -o ControlPath=none -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 \
    "$1" "$2" 2>/dev/null) || return 1
  printf '%s\n' "$out" | tr -d '\r' | sed -n '/^IDLE_PROBE /{p;q;}'
}

# off_field <status line> <field=value>... -- puts the first field that is not at that value in
# $reason and returns 0; returns 1 when every one is.
off_field() {
  local line=$1 f
  shift
  for f in "$@"; do
    case " $line " in
      *" $f "*) ;;
      *) printf -v reason 'status: %s' "$(printf '%s\n' "$line" | tr ' ' '\n' | grep "^${f%%=*}=" || echo "no ${f%%=*} field")"
         return 0 ;;
    esac
  done
  return 1
}

over_load() { awk -v l="$1" -v m="$LOAD_MAX" 'BEGIN { exit !(l + 0 > m + 0) }'; }

# read_sessions <the probe line's words> <count>: sets $blockers, the counted sessions named for the
# log, and $sessions_json. Returns 1 when a word does not parse or the count is not the words' own.
read_sessions() {
  local words=() w id where since leader process verdict extra n=0 json="" about remote counted
  blockers=""
  read -r -a words <<<"$1"
  for w in ${words[@]+"${words[@]}"}; do
    case "$w" in *[!A-Za-z0-9._:@\(\)?,-]*) return 1 ;; esac
    IFS=, read -r id where since leader process verdict extra <<<"$w"
    [ -n "$id" ] && [ -n "$process" ] && [ -z "$extra" ] || return 1
    case "$where" in remote) remote=true ;; local) remote=false ;; *) remote=null ;; esac
    case "$verdict" in
      app-only|locked) counted=false ;;
      counted)
        counted=true; n=$((n + 1))
        about="$where, since $since, leader $leader"
        [ "$process" = - ] || about="$about, runs $process"
        blockers="$blockers${blockers:+; }$id ($about)" ;;
      *) return 1 ;;
    esac
    json="$json${json:+, }{\"id\": \"$id\", \"remote\": $remote, \"since\": $(json_word "$since"), \"leader\": $(json_word "$leader")"
    json="$json, \"process\": $(json_word "$process"), \"counted\": $counted}"
  done
  [ "$n" -eq "$2" ] || return 1
  sessions_json="[$json]"
}
json_word() { case "$1" in '?'|-) echo null ;; *) printf '"%s"' "$1" ;; esac; }

# windows_busy <box> <status line> <ssh connections expected> <guests expected>: the Windows probe
# (the header's rule), over the first route that is up and prints a probe line; a route that prints
# none (a connection that fails after status saw it up) hands over to the next. Returns as
# busy_reason does, and sets $passing for a signal that may be gone at the next look.
windows_busy() {
  local r up="" tried="" alias probe="" load users conns guests
  passing=""
  for r in lan win; do
    case " $2 " in *" $r=UP "*) ;; *) continue ;; esac
    up="$up $r"
    alias=$(alias_of "$1" "$r")
    [ -n "$alias" ] || continue
    tried="$tried $alias"
    probe=$(probe_line "$alias" 'powershell -NoProfile -NonInteractive -Command -' <<<"$WIN_PROBE")
    [ -z "$probe" ] || break
  done
  [ -n "$up" ] || { printf -v reason 'status: neither lan=UP nor win=UP'; return 0; }
  [ -n "$tried" ] || { printf -v reason 'no%s alias on its endpoint-map row' "$(printf '%s' "$up" | sed 's/ lan win/ lan or win/')"; return 0; }
  alias=$(printf '%s' "${tried# }" | sed 's/ / or /')
  load=$(printf '%s' "$probe" | sed -n 's/.* load=\([0-9][0-9.]*\) .*/\1/p')
  users=$(printf '%s' "$probe" | sed -n 's/.* users=\([0-9][0-9]*\) .*/\1/p')
  conns=$(printf '%s' "$probe" | sed -n 's/.* ssh=\([0-9][0-9]*\) .*/\1/p')
  guests=$(printf '%s' "$probe" | sed -n 's/.* guests=\([0-9][0-9]*\)$/\1/p')
  [ -n "$load" ] && [ -n "$users" ] && [ -n "$conns" ] && [ -n "$guests" ] ||
    { printf -v reason 'probe over %s unanswered or unreadable' "$alias"; return 0; }
  [ "$users" -eq 0 ] || { printf -v reason '%s logged-in user(s)' "$users"; return 0; }
  # Before what may pass, so that a second look at that cannot lose it.
  over_load "$load" && { printf -v reason 'load %s over %s' "$load" "$LOAD_MAX"; return 0; }
  [ "$conns" -ge "$3" ] || { printf -v reason "the holder's own ssh connection is not there"; return 0; }
  [ "$conns" -eq "$3" ] || { printf -v reason '%s other ssh connection(s)' $((conns - $3)); passing=1; return 0; }
  [ "$guests" -eq "$4" ] || { printf -v reason '%s running WSL guest(s)' "$guests"; passing=1; return 0; }
  return 1
}

# held_busy <box> <status line>: a held WSL box (the header's list), returning as busy_reason does,
# with $hold its hold's text when it is quiet. The guest is read near the end, and this box's locks,
# registry and hold after it: the whole lab's status can take a while over boxes that are off, and
# little time should pass between these readings and an `unhold`.
held_busy() {
  local box=$1 line=$2 look text all map b probe
  for look in 1 2 3; do
    windows_busy "$box" "$line" 1 1 || break
    [ -n "$passing" ] && [ "$look" -lt 3 ] || return 0
  done
  all=$(lab status) || { printf -v reason 'the status of the whole lab did not read'; return 0; }
  map=$(lab endpoint-map) && map=$(awk '{ print $1 }' <<<"$map") && [ -n "$map" ] || { printf -v reason 'the endpoint map did not read'; return 0; }
  for b in $map; do
    off_field "$(status_line "$b" "$all")" lane-lock=free && { reason="$reason on $b"; return 0; }
  done
  b=$(alias_of "$box" wsl)
  [ -n "$b" ] || { printf -v reason 'no wsl alias on its endpoint-map row'; return 0; }
  probe=$(probe_line "$b" "$GUEST_PROBE" </dev/null)
  case "$probe" in
    'IDLE_PROBE guest=clear') ;;
    'IDLE_PROBE guest=busy '?*) printf -v reason 'in the guest: %s' "${probe#* guest=busy }"; return 0 ;;
    'IDLE_PROBE guest=unread '?*) printf -v reason 'a process in the guest did not read: %s' "${probe#* guest=unread }"; return 0 ;;
    *) printf -v reason 'probe over %s unanswered or unreadable' "$b"; return 0 ;;
  esac
  all=$(lab status "$box") || { printf -v reason 'its status did not read again'; return 0; }
  off_field "$(status_line "$box" "$all")" os=wsl lane-lock=free hold-lock=held reservations=0 && return 0
  text=$(printf '%s\n' "$all" | awk -v b="$box" '/^[^ ]/ { on = ($1 == b) }
    on && sub(/^ +hold lock: held by /, "") && sub(/ \(line written [^()]* ago\)$/, "")')
  printf '%s\n' "$text" | grep -Eqx 'wake-lab --hold \(pid [0-9]+, since [0-9]{8}T[0-9]{6}Z\)' ||
    { printf -v reason 'not a hold of --hold: %s' "${text:-its text did not read}"; return 0; }
  hold=$text
  return 1
}

# status_line <box> <wake-lab.sh status output>: that box's fields, single-spaced.
status_line() { printf '%s\n' "$2" | awk -v b="$1" '$1 == b { $1 = ""; print; exit }' | tr -s ' ' ' ' | sed 's/^ //'; }

# busy_reason <box> <kind>: returns 0 with $reason saying why the box is busy, 1 when it is quiet,
# and 2 ($reason its status fields) when it is not up on the OS its kind is read on. Sets
# $sessions_json once the Linux probe has been read, and $hold to the text of the hold a quiet WSL
# box is under, empty for none.
busy_reason() {
  local box=$1 kind=$2 line alias probe="" load sessions blockers
  hold="" passing=""
  line=$(lab status "$box") || { reason="wake-lab.sh status failed"; return 0; }
  line=$(status_line "$box" "$line")
  if [ "$kind" = wsl ]; then
    case " $line " in *" os=windows "*|*" os=wsl "*) ;; *) printf -v reason '%s' "${line:-status said nothing about it}"; return 2 ;; esac
    case " $line " in *" os=wsl "*" hold-lock=held "*)
      off_field "$line" lane-lock=free reservations=0 && return 0
      held_busy "$box" "$line"; return ;;
    esac
    # os last: a guest that is still stopping may be looked at again, and nothing else may hide in it.
    off_field "$line" lane-lock=free hold-lock=free reservations=0 os=windows && {
      [ "$reason" != 'status: os=wsl' ] || passing=1
      return 0
    }
    windows_busy "$box" "$line" 0 0; return
  fi
  case " $line " in *" os=linux "*) ;; *) printf -v reason '%s' "${line:-status said nothing about it}"; return 2 ;; esac
  case " $line " in *" linux=UP "*) ;; *) printf -v reason '%s' "$line"; return 2 ;; esac
  off_field "$line" sleep-blocks=0 lane-lock=free hold-lock=free reservations=0 && return 0
  alias=$(alias_of "$box" linux)
  [ -n "$alias" ] || { printf -v reason 'no linux alias on its endpoint-map row'; return 0; }
  probe=$(probe_line "$alias" "$PROBE" </dev/null)
  load=$(printf '%s' "$probe" | sed -n 's/.* load5=\([0-9.]*\) .*/\1/p')
  sessions=$(printf '%s' "$probe" | sed -n 's/.* sessions=\([0-9][0-9]*\):.*/\1/p')
  { [ -n "$load" ] && [ -n "$sessions" ] && read_sessions "${probe#* sessions="$sessions":}" "$sessions"; } ||
    { printf -v reason 'probe over %s unanswered or unreadable' "$alias"; return 0; }
  [ "$sessions" -eq 0 ] || { printf -v reason '%s other user session(s): %s' "$sessions" "$blockers"; return 0; }
  over_load "$load" && { printf -v reason 'load %s over %s' "$load" "$LOAD_MAX"; return 0; }
  return 1
}

# release_hold <box> <kind>: the end of a held box's period. Reads everything once more, asks unhold,
# and waits for the box to read quiet without a hold; returns 0 when `down` may go. Otherwise it has
# published and logged why not.
release_hold() {
  local out rc st deadline
  busy_reason "$@"; st=$?
  [ "$st" -ne 1 ] || [ "$hold" = "$was" ] || { st=0; reason="its hold is now ${hold:-gone}"; }
  if [ "$st" -ne 1 ]; then
    publish busy "$reason"
    say "$1: quiet for ${age}s, but busy on the reading before the release ($reason); quiet clock cleared"
    return 1
  fi
  out=$("$WAKE_LAB" unhold --if-held-by="$was" "$1" 2>&1); rc=$?
  if [ "$rc" -eq 4 ]; then
    reason="unhold ended nothing: $(printf '%s\n' "$out" | tail -1 | sed 's/^ *//')"
    publish busy "$reason"
    say "$1: quiet for ${age}s, but $reason; quiet clock cleared"
    return 1
  fi
  if [ "$rc" -ne 0 ]; then
    case "$rc" in
      2) out="the holder had already exited" ;;
      3) out="its holder may still be running in the guest; run unhold again" ;;
      *) out=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -1 | sed 's/^ *//') ;;
    esac
    reason="wake-lab.sh unhold $1 exited $rc: $out"
    publish park-failed "$reason"
    say "$1: quiet for ${age}s, but $reason; left up, quiet clock cleared"
    return 1
  fi
  deadline=$((SECONDS + STOP_WAIT))
  while :; do
    busy_reason "$@"; st=$?
    [ "$st" -ne 1 ] || [ -n "$hold" ] || return 0
    [ "$st" -eq 0 ] && [ -n "$passing" ] && [ "$SECONDS" -lt "$deadline" ] || break
    sleep 3
  done
  [ "$st" -ne 1 ] || reason="a new hold: $hold"
  if [ "$st" -eq 2 ]; then publish not-up "$reason"; else publish busy "$reason"; fi
  say "$1: hold (${was#*\(} unused for ${age}s; released, but not powered down ($reason); quiet clock cleared"
  return 1
}

for box in "${boxes[@]}"; do
  quiet=$(idle_sleep_after_of "$box" 2>/dev/null) || {
    say "$box: no idle_sleep_after_of row in $HOSTS_FILE; never put to sleep here"
    continue
  }
  case "$quiet" in ''|*[!0-9]*) ;; *) quiet=$((10#$quiet)) ;; esac
  case "$quiet" in
    ''|*[!0-9]*|0) say "$box: idle_sleep_after_of gave '$quiet', not a positive number of seconds; skipped"; continue ;;
  esac
  kind="" verb=sleep parks=sleeps parked="put to sleep" os="native Linux"
  # No row prints nothing: a native Linux box.
  if declare -F kind_of >/dev/null && ! kind=$(kind_of "$box" 2>/dev/null) && [ -n "$kind" ]; then
    say "$box: kind_of failed after it gave '$kind'; skipped"
    continue
  fi
  [ "$kind" = wsl ] && { verb=down parks="goes down" parked="powered down" os=Windows; }
  reason="" sessions_json=null
  busy_reason "$box" "$kind"; st=$?
  if [ "$st" -eq 2 ]; then
    rm -f "$STATE_DIR/$box"
    publish not-up "$reason"
    say "$box: not up on $os ($reason); nothing to do"
    continue
  fi
  if [ "$st" -eq 0 ]; then
    rm -f "$STATE_DIR/$box"
    publish busy "$reason"
    say "$box: busy ($reason); quiet clock cleared"
    continue
  fi
  since="" last="" was=""
  read -r since last was 2>/dev/null <"$STATE_DIR/$box"
  case "$since:$last" in
    *[!0-9:]*|:*|*:)
      record "$box" "$NOW" "$NOW" "$hold"
      publish quiet "" "$NOW"
      say "$box: quiet${hold:+ under an unused hold}; clock started, $parks after ${quiet}s of quiet"
      continue ;;
  esac
  if [ "$was" != "$hold" ]; then
    record "$box" "$NOW" "$NOW" "$hold"
    publish quiet "" "$NOW"
    say "$box: quiet, but its hold is now ${hold:-gone}, not ${was:-none}; clock restarted"
    continue
  fi
  if [ $((NOW - last)) -gt "$MAX_GAP" ]; then
    record "$box" "$NOW" "$NOW" "$hold"
    publish quiet "" "$NOW"
    say "$box: quiet, but the last look was $((NOW - last))s ago; clock restarted"
    continue
  fi
  record "$box" "$since" "$NOW" "$hold"
  publish quiet "" "$since"
  age=$((NOW - since))
  if [ "$age" -lt "$quiet" ]; then
    say "$box: quiet for ${age}s of ${quiet}s"
    continue
  fi
  if [ "$dry_run" = 1 ]; then
    say "$box: quiet for ${age}s; would run: ${hold:+wake-lab.sh unhold $box; }wake-lab.sh $verb $box (dry run)"
    continue
  fi
  released=""
  if [ -n "$hold" ]; then
    release_hold "$box" "$kind" || { rm -f "${STATE_DIR:?}/${box:?}"; continue; }
    released="hold (${was#*\(} unused; released, "
  fi
  out=$("$WAKE_LAB" "$verb" "$box" 2>&1); rc=$?
  if [ "$rc" -eq 0 ]; then
    rm -f "$STATE_DIR/$box"
    publish parked ""
    say "$box: quiet for ${age}s; $released$parked (wake-lab.sh $verb $box)"
  else
    rm -f "$STATE_DIR/$box"
    reason="wake-lab.sh $verb $box exited $rc: $(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -1 | sed 's/^ *//')"
    publish park-failed "$reason"
    say "$box: quiet for ${age}s${released:+, its hold released}, but $reason; quiet clock cleared"
  fi
done
exit 0

#!/usr/bin/env bash
# Exercises wake-lab-idle.sh against a fake wake-lab.sh and a fake ssh -- no lab box is reached.
# The fake ssh runs the script's OWN probe text under a fake loginctl, with /proc/loadavg replaced
# by a fixture, so the session and load reading is the real one.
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
#   - a box not up on native Linux is left alone and its clock cleared;
#   - a sleep wake-lab refuses clears the clock; --dry-run never sleeps;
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
idle_sleep_after_of() { case "$1" in rog) echo 1800 ;; bad) echo soon ;; *) return 1 ;; esac; }
HOSTS
# The fake wake-lab: `status` prints FAKE_STATUS as the box's line, `endpoint-map` the rows below
# (FAKE_NO_ALIAS drops rog's linux alias), `sleep` exits FAKE_SLEEP_RC. Every call is logged.
cat >"$tmp/wake-lab.sh" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_CALLS"
case "$1" in
  status) printf '%-6s %s\n' "$2" "$FAKE_STATUS"; echo '         lane lock: free, stale text'; echo ;;
  endpoint-map)
    if [ "${2:-}" = --roles ]; then
      if [ -n "${FAKE_NO_ALIAS:-}" ]; then echo 'rog win=rog-nv-win'; else echo 'rog linux=rog-nv-linux win=rog-nv-win'; fi
      echo 'minix linux=minix-amd-linux'
    else
      echo 'rog rog-nv-linux rog-nv-win'; echo 'minix minix-amd-linux'
    fi ;;
  sleep) echo "  sleep REFUSED on $2 by a block inhibitor"; exit "${FAKE_SLEEP_RC:-0}" ;;
  *) exit 2 ;;
esac
FAKE
# The fake ssh: FAKE_SSH_DOWN=1 answers nothing, FAKE_SSH_HANG=1 never returns; otherwise the
# probe text runs here, its /proc/loadavg read from $FAKE_LOADAVG and its loginctl the fake below.
cat >"$tmp/bin/ssh" <<'SSH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_SSH_CALLS"
[ "${FAKE_SSH_DOWN:-0}" = 1 ] && exit 255
[ "${FAKE_SSH_HANG:-0}" = 1 ] && exec sleep 30
cmd=${*: -1}
XDG_SESSION_ID=${FAKE_OWN_SESSION:-7} bash -c "${cmd//\/proc\/loadavg/$FAKE_LOADAVG}"
SSH
# The fake loginctl: FAKE_SESSIONS holds "id:class:state" words; FAKE_LOGINCTL_FAIL=list fails the
# listing, =class every Class query.
cat >"$tmp/bin/loginctl" <<'LOGINCTL'
#!/usr/bin/env bash
[ "${FAKE_LOGINCTL_FAIL:-}" = list ] && [ "$1" = list-sessions ] && exit 1
[ "${FAKE_LOGINCTL_FAIL:-}" = class ] && [ "${4:-}" = Class ] && exit 1
case "$1" in
  list-sessions) for s in $FAKE_SESSIONS; do printf '%5s 1000 lukstafi - 1 user - no -\n' "${s%%:*}"; done ;;
  show-session)
    for s in $FAKE_SESSIONS; do
      [ "${s%%:*}" = "$2" ] || continue
      rest=${s#*:}
      case "$4" in Class) echo "${rest%%:*}" ;; State) echo "${rest#*:}" ;; esac
    done ;;
esac
LOGINCTL
chmod +x "$tmp/wake-lab.sh" "$tmp/bin/ssh" "$tmp/bin/loginctl"

QUIET_STATUS='router-active=0  os=linux  linux=UP  sleep-blocks=0  lane-lock=free  hold-lock=free  reservations=0'
state=$tmp/state
export FAKE_CALLS=$tmp/calls FAKE_SSH_CALLS=$tmp/ssh-calls FAKE_LOADAVG=$tmp/loadavg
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
# Controls: the probe's own session, a closing one, manager and greeter classes are not counted
# (BASE_SESSIONS holds all four, and every quiet case above ran with it), and a load at the bound
# is quiet.
printf '0.05 1.00 0.12 1/700 4242\n' >"$tmp/loadavg-edge"
printf '%s %s\n' "$T0" "$T0" >"$state/rog"
run WAKE_LAB_IDLE_NOW=$((T0 + 60)) FAKE_LOADAVG="$tmp/loadavg-edge" --
contains "$out" 'rog: quiet for 60s' && ok "control: a load exactly at the bound is quiet" || ko "load at the bound: $out"
grep -q 'rog-nv-linux' "$FAKE_SSH_CALLS" && ok "control: the probe goes to the box's linux alias" \
  || ko "the probe's ssh calls: $(cat "$FAKE_SSH_CALLS")"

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

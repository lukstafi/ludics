"""fleet-worker.sh's FAR SIDE: the bash scripts every worker verb runs on the box, verbatim.

ludics-lite#403 moved fleet-worker.sh's near side -- argument parsing, the order of the reads, what
a status means to the coordinator -- to Python. What runs ON a box stays the bash it was: a far-side
script is composed here, read by ``bash -s`` on the box (a local child for this box, ``ssh <box>
bash -s`` for any other: ``transport.run_on``), its arguments by name (farargs.py: each script's
``<NAME>_ARGS`` beside it, whose ``take`` is its first own line). A box needs
bash, tmux, jq, git and Perl for a CLI worker; no far side here needs Python (the
preflight only ASKS whether the box has one, below) but ``status --slots`` (STATUS_SLOTS) and a
gemini ``unstick --interrupt`` (UNSTICK's OWN_HOLDS), which start the box's fleet-worker.sh as a
leg's far side does, and say so when they cannot.

Every text is the shell's heredoc byte for byte, so a box runs exactly what it ran before the port,
and the comments inside them are the design notes they always were. Four parts are generated:
each script's line that takes its arguments (ludics#940); LOG_LAST_RESULT's gemini handoff guard spells its regexes from THE HANDOFF GRAMMAR (handoff.py, a
leaf module, ludics#1760), the grammar wavedrive.classify reads; SSH_REFUSED, at PREFLIGHT's head,
its refusals from sshlog.PERMANENT and sshlog.CREDENTIAL_REFUSALS (a leaf module too, ludics#2137); and HELPERS the variables of
GIT_REPO_VARS, which fleet-worker.sh's Python entry clears on the near side (ludics#2115). What each one is, and the
composition the near side does around it:

  HELPERS      the prelude every far side starts with (``transport.prelude`` prefixes the paths,
               BOX and its locality): tmux, the worker record's readers, the mkdir lock, ``bounded``,
               the run.sh writer for a claude worker, the stale-tmux-server check; it first clears
               the caller's git repository variables, so every far side's git reads the checkout it names
  WHOLE_STATUS a whole reading of ``git status``, for STATUS and the other modules' far sides
  WORKTREE_ADD ``git worktree add``, from worktreeadd.py, at the head of LAUNCH_WORKTREE and in leg.LEG (ludics#2187)
  FETCH_ORIGIN a bounded ``git fetch``, from worktreeadd.py, at the head of FRESHNESS and LAUNCH_FETCH (ludics#2241)
  FRESHNESS    the skills checkout's freshness, shared by the preflight and ``refresh``
  ghprobe(b)   the GitHub probe (``gh_bound`` = FLEET_GH_TIMEOUT, then GHPROBE), shared by the
               preflight and the far sides that create a worker session (launch, unstick)
  FLEET_PYTHON the first Python >= 3.12 in scripts/py's order, PY_CANDIDATES then PY_LAUNCHER_ARGS
               (the registry's interpreter, and the preflight's probe of the box)
  PREFLIGHT    after FRESHNESS, ghprobe and FLEET_PYTHON
  REFRESH      after FRESHNESS
  LAUNCH_EXISTS, LAUNCH_FETCH, LAUNCH (after ghprobe); --standing's LAUNCH_PREPARE, then
               LAUNCH_STANDING_WORKTREE + LAUNCH_STANDING_START (exit LAUNCH_NOT_STARTED)
  VERDICT      the verdict of a finished worker, for ATTACH and CLOSE
  ATTACH, STATUS, LOG, LOG_LAST_RESULT, LOG_SINCE_MESSAGE, UNSTICK (after ghprobe), CLOSE, LS
  STATUS_TREE, STATUS_SLOTS  ``status --tree`` / ``--slots``'s lines, each before STATUS (ludics#1745)
  HOLDERS_READ the box's ``execution slot --holders`` listing, for STATUS_SLOTS and OWN_HOLDS
  OWN_HOLDS    the slots held for a worker's own checkout, for UNSTICK's gemini interrupt (ludics#1756)
  TURN_LOCK    whether anything a stopped turn started still runs, for UNSTICK (ludics#1789, #1927, #2119)
  TARGET_READER the meta's `target_repo=` line, for RECORD_TARGET, UNSTICK and CLOSE
  RECORD_TARGET the worker's GitHub repository, read under its lock by unstick and close before their lease gate

FRESHNESS removes a cache only from an ignored directory record in Git's NUL-delimited status,
with the configured checkout at the worktree root. The directory must be named __pycache__,
contain only regular *.pyc files and have no tracked paths in HEAD or the index. Symlinks
and subdirectories disqualify it. All other status records use the existing divergence rule,
including the exception for stray .claude/ settings. Cleanup runs under the checkout lock and
unlinks only the entries it inspected, followed by a non-recursive rmdir.
"""

import re
import shlex
from collections.abc import MutableMapping

from ludics.fleetworker.farargs import NAMED_ARGS, NamedArgs
from ludics.fleetworker.handoff import JQ_FENCE, JQ_FENCE_TAIL, JQ_HANDOFF_LINE
from ludics.fleetworker.sshlog import CREDENTIAL_REFUSALS, LEVEL, PERMANENT
from ludics.worktreeadd import FETCH_ORIGIN, WORKTREE_ADD

# The variables by which an environment names a git repository; they outrank the directory a command
# runs in and `git -C`, and a git hook or `git rebase --exec` exports them. GIT_CONFIG_* is not among
# them: it names no repository, and a box may pass credentials in it.
GIT_REPO_VARS = (
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX",
)


def clear_git_repo_vars(env: MutableMapping[str, str]) -> None:
    """The near side's form of the ``unset`` in ``HELPERS``, over the same names."""
    for name in GIT_REPO_VARS:
        env.pop(name, None)


# A whole reading of `git status`, for each far-side script that judges a tree or reports its paths or
# their count. whole_status <git's arguments, its flags first>: git's paths on stdout and exit 0, or, after whatever paths it listed, one line `git exit <N>: <its first
# line>` on stderr and exit 1 when git failed, 2 when it exited 0 but warned (of a directory it could
# not open, say, whose paths it does not list). One git call, its two streams kept apart: a second
# call could differ from the first. One call is one moment's reading: a tree that changes after it, or
# as git walks it without a warning, is outside the claim (ludics#2104).
# Descriptor 3 is the caller's stdout for that call only. One the shell inherited there (a slot's lock
# can be) is put back after it, and git is not given it, so nothing git leaves running holds the pipe.
WHOLE_STATUS = r"""whole_status() {
  local warned rc=0 nl=$'\n'
  { warned=$(git "$@" 2>&1 1>&3 3>&-) || rc=$?; } 3>&1
  [ "$rc" != 0 ] || [ -n "$warned" ] || return 0
  printf 'git exit %s: %s\n' "$rc" "$(printf '%s' "${warned%%"$nl"*}" | LC_ALL=C tr -d '\000-\037\177')" >&2
  [ "$rc" = 0 ] || return 1
  return 2
}
"""


# Every far-side script starts with this, after the paths and BOX (``transport.prelude``): the same
# tmux invocation and portable helpers on macOS and Linux alike, and BOX = the name the coordinator
# addressed the box by, so every line it prints is greppable by that name.
HELPERS = "set -uo pipefail\n" + NAMED_ARGS + r"""expand_tilde() { case "$1" in '~/'*) printf '%s' "$HOME/${1#\~/}" ;; '~') printf '%s' "$HOME" ;; *) printf '%s' "$1" ;; esac; }
# A local far side inherits its caller's GIT_REPO_VARS: they are cleared here, before any far side's
# own git (ludics#2042). A tmux server keeps those it was started with, so tm_worker clears them again
# for the worker it starts.
""" + f'GIT_REPO_VARS="{" ".join(GIT_REPO_VARS)}"\n' + r"""unset $GIT_REPO_VARS
# So is the stop grace settled for the run this was called in (graces.py, THE SETTLEMENT), with the project's figure
# in FLEET_RUNNER_GRACE (graces.operators): what starts here is no layer of that run, unless a leg hands it on.
# tm_worker runs the same words again, in sh, in the worker's session: a server started inside a run keeps its.
drop_settled='[ "${FLEET_GRACE_SETTLED:-}" != "line:${FLEET_RUNNER_GRACE:-}" ] || unset FLEET_RUNNER_GRACE; unset FLEET_GRACE_SETTLED'
eval "$drop_settled"
tmux_exe=""
tm() {
  local verb=$1 exe=${tmux_exe:-tmux}
  if [ -n "$TMUX_SOCKET" ]; then set -- -L "$TMUX_SOCKET" "$@"; fi
  if [ "$verb" = new-session ]; then tmux_run "$exe" "$@"; else "$exe" "$@"; fi
}
# tm_new <new-session args>: tm new-session, tried again while the server it reached was exiting.
# A server exits when its last session ends, and a client that connects in that moment gets
# "server exited unexpectedly" where the next one starts a server of its own: a concurrent
# launch's probe session ending is that moment (ludics-lite#658). Any other refusal, or that one
# five times running, is final, with the last attempt's message on stderr. For the GitHub probe's
# throwaway session only: the same message can follow a session the server did create before it
# exited, so a worker's session retried this way could start a second copy of the worker; launch
# and unstick start theirs with tm_worker, which retries only once nothing can have started.
tm_new() {
  local i err=""
  for i in 1 2 3 4 5; do
    err=$(tm new-session "$@" 2>&1 >/dev/null) && return 0
    case "$err" in *"server exited unexpectedly"*) sleep 0.2 ;; *) break ;; esac
  done
  printf '%s\n' "$err" >&2; return 1
}
# tm_worker <name> <dir>: the worker's own session, running <dir>/run.sh, tried again as tm_new's
# is, but only once nothing can have started (#716). Each try's command passes a FENCE before it
# execs run.sh: a directory made for that try alone, which the command removes (`rmdir <fence> &&
# exec env <without GIT_REPO_VARS> sh -c <drop_settled, then exec bash run.sh>`). rmdir is atomic and
# a command whose rmdir fails exits, so each fence is passed once, by its try's command or by this
# function. After a try that met an exiting server, a live session tagged with this record is that
# try having worked (only launches in the same state directory share the lock). After any failed try
# this function removes the fence itself: success proves that try's command never started run.sh
# and never will (a late one finds no fence), so a retry is safe; failure proves run.sh started and
# its session is gone, and nothing is retried. Returns 0 with the session up, 2 when the run
# started and its session is gone, 1 on any other refusal (any message but "server exited
# unexpectedly", or that one five times running), with tmux's last message on stderr.
# Its boundary: it proves which try's command started, never what the run did after. The caller
# holds the probe through all tries. If the server dies anyway, it takes the probe with it.
# A retry can start a server from this shell without repeating tmux_env_check or tmux_gh_check.
# Fences left by a session that never ran its command are removed (claimed) on the next call.
tm_worker() {
  local s f i err owner; s=$(sess "$1")
  owner=$(record_id "$2") || { printf 'cannot identify worker record %q\n' "$2" >&2; return 1; }
  for f in "$2"/start.*; do [ ! -d "$f" ] || rmdir "$f" 2>/dev/null; done
  for i in 1 2 3 4 5; do
    f=$(mktemp -d "$2/start.XXXXXX" 2>/dev/null) || { printf '%s\n' "cannot make a start fence under $2" >&2; return 1; }
    # One tmux command group: a duplicate name must never retag the winner.
    err=$(tm new-session -d -s "$s" "rmdir $(printf '%q' "$f") 2>/dev/null && exec env$(printf ' -u %s' $GIT_REPO_VARS) sh -c $(printf '%q' "$drop_settled; exec bash \"\$1\"") sh $(printf '%q' "$2/run.sh")" \
      \; set-option -t "=$s:" @iw-owner "$owner" 2>&1 >/dev/null) && return 0
    case "$err" in *"server exited unexpectedly"*) [ "$(session_owner "$1")" != "$owner" ] || return 0 ;; esac
    if ! rmdir "$f" 2>/dev/null; then [ "$(session_owner "$1")" = "$owner" ] && return 0; printf '%s\n' "$err" >&2; return 2; fi
    case "$err" in *"server exited unexpectedly"*) sleep 0.2 ;; *) break ;; esac
  done
  printf '%s\n' "$err" >&2; return 1
}
mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || echo 0; }
now() { date +%s; }
meta_get() { sed -n "s/^$2=//p" "$1/meta" 2>/dev/null | head -n1; }
# The session id addresses every intervention: from meta when the launch recorded it, else from
# the stream itself (a Codex thread id lands there first; a launch connection can drop between).
session_of() {
  local s; s=$(meta_get "$1" session)
  [ -n "$s" ] || s=$(jq -Rr 'fromjson? | select(.type=="thread.started") | .thread_id' "$1/stream.jsonl" 2>/dev/null | head -n1)
  [ -n "$s" ] || s=$(jq -Rr 'fromjson? | select(.type=="system" and .subtype=="init") | .session_id' "$1/stream.jsonl" 2>/dev/null | head -n1)
  [ -n "$s" ] || s=$(jq -Rr 'fromjson? | select(.event=="init") | .conversation_id // empty' "$1/stream.jsonl" 2>/dev/null | head -n1)
  printf '%s' "$s"
}
# A literal string as an ERE, for pgrep/pkill -f.
re_lit() { printf '%s' "$1" | sed 's/[][\.*^$+?(){}|/]/\\&/g'; }
# `=` forces an exact session name: without it tmux falls back to prefix matching, and with
# iw-repo-1 gone, -t iw-repo-1 would resolve to iw-repo-12 - reading, or killing, a sibling.
# tmux turns a `.` in a session name into `_`, so a dotted worker's session was never found by its
# own name (and `a.b` would share `a_b`'s): names map `.` to `+`, which no worker name contains.
sess() { printf 'iw-%s' "${1//./+}"; }
# The directory's device and inode survive path aliases and keep arbitrary paths out of tmux
# formats. Only the session-local option counts. show-options -q alone also succeeds for a
# missing session, so ask has-session first. Option commands take a pane target (trailing colon).
record_id() { perl -e 'my @s = stat $ARGV[0]; -d _ or exit 1; print "$s[0]-$s[1]"' "$1"; }
session_owner() {
  local s; s=$(sess "$1")
  tm has-session -t "=$s" \; show-options -qv -t "=$s:" @iw-owner 2>/dev/null
}
alive() {
  local owner; owner=$(session_owner "$1") || return 1
  # Pre-cutover sessions remain visible. Stopping one requires a positive match below.
  [ -z "$owner" ] || [ "$owner" = "$(record_id "$WORKERS/$1")" ]
}
# The worker can exit during turn_stop. Never resolve the name in a second client after
# checking it: even a session id can be reused if the server restarted.
stop_owned() {
  local s="$1" changed
  changed=$(tm if-shell -F -t "=$s:" "#{==:#{@iw-owner},$2}" "kill-session -t =$s" "display-message -p changed" 2>/dev/null) &&
    [ -z "$changed" ] && return 0
  ! tm has-session -t "=$s" 2>/dev/null
}
WORKERS="$STATE/workers"
# take_lock <dir> <wait-seconds> <label>: a mkdir lock that records its holder's pid, so a lock
# left by a killed shell or a rebooted box is reclaimed instead of wedging the name forever.
# Prints nothing on success; on failure prints one line and returns 1. Release with release_lock.
# The holder is identified by pid AND process start time: after a reboot (or plain pid reuse)
# the recorded pid may belong to an unrelated live process, which a bare kill -0 would treat
# as the holder forever.
# The start time is a TOKEN (ludics#953, bg-run.sh's since ludics#786): on Linux field 22 of
# /proc/<pid>/stat, the kernel's start tick since boot, read after the LAST `) ` (the comm before
# it may hold blanks and parentheses); elsewhere `ps -o lstart=`, blanks squeezed. procps's lstart
# is that tick added to a boot time re-derived from the wall clock on every read, so a clock step
# (chrony settling a fresh VM, a resume from suspend) changes a LIVE holder's lstart by a second,
# and a contender read it as a reused pid and reclaimed a held lock: two launches of one name,
# two unsticks, two owners of one worktree (the ubuntu-26.04 runner, #953). A recorded token is
# read back in its own kind, by its shape: digits only are a tick, anything else an lstart, so a
# lock taken by a far side from before #953 is judged as it was. A token means nothing on
# another box, which no reader asks of it.
proc_tick() {
  local st; { IFS= read -r st < "/proc/$1/stat"; } 2>/dev/null || return 0
  set -- ${st##*") "}
  [ $# -lt 20 ] || printf '%s\n' "${20}"
}
proc_lstart() { ps -o lstart= -p "$1" 2>/dev/null | tr -s ' '; }
proc_start() { if [ "$(uname -s 2>/dev/null)" = Linux ]; then proc_tick "$1"; else proc_lstart "$1"; fi; }
# start_is <pid> <token>: the pid's start, read in the token's own kind, is that token.
start_is() {
  case $2 in
    ''|*[!0-9]*) [ "$(proc_lstart "$1")" = "$2" ] ;;
    *) [ "$(proc_tick "$1")" = "$2" ] ;;
  esac
}
# Serialize metadata updates on the directory inode itself. The descriptor pins the flock until
# the subshell exits, even on interruption, without a separate lock file to clean up. A reaper
# that opened an old directory before its removal must still find that inode at the public name
# after taking the flock. Registration and release use the same guard, so the stale judgment
# under the guard stays valid through removal.
# A busy "try" returns 3 so take_lock can charge it to the lock wait, including a zero wait.
update_lock_dir() (
  local dir="$1" mode="$2" rc; shift 2
  case "$dir" in /*) ;; *) dir="$PWD/$dir" ;; esac
  CDPATH= cd -P -- "$dir" 2>/dev/null || exit 1
  {
    rc=0
    perl -MFcntl=:flock -MErrno=EWOULDBLOCK -e '
      my $mode = LOCK_EX | ($ARGV[0] eq "try" ? LOCK_NB : 0);
      exit 0 if flock(STDIN, $mode);
      exit($! == EWOULDBLOCK && $ARGV[0] eq "try" ? 3 : 2);
    ' "$mode" <&9 || rc=$?
    case "$rc" in 0) ;; 3) exit 3 ;; *) exit 2 ;; esac
    [ . -ef "$dir" ] || exit 1
    "$@" "$dir"
  } 2>/dev/null 9<.
)
register_lock() {
  # The claim is the mkdir AND the start file's exclusive creation: bash's noclobber opens with
  # O_EXCL, while uutils's mkdir (Ubuntu's coreutils since 25.10) can report success to both of two
  # racers (#921), which let two launches, two unsticks or two owners of one worktree through
  # (#953). A racer whose mkdir succeeded but whose start file exists already is a contender.
  [ ! -e pid ] && ( set -C; : > start ) || return 1
  # Readers outside the guard can see a newly registered pid only after its token exists.
  proc_start $$ >> start && printf '%s\n' "$$" > pid || return 2
}
read_lock() {
  holder=$(cat "$1/pid" 2>/dev/null) || holder=
  hstart=$(cat "$1/start" 2>/dev/null) || hstart=
}
stale_lock() {
  if [ -n "$holder" ]; then
    ! kill -0 "$holder" 2>/dev/null || ! start_is "$holder" "$hstart"
  else
    # An ownerless lock older than 30 s can be recovered if the shell died before the pid write.
    [ $(( $(now) - $(mtime "$1") )) -gt 30 ]
  fi
}
remove_lock_dir() { rm -f pid start && rmdir "$1"; }
reclaim_lock() {
  read_lock .
  stale_lock . && remove_lock_dir "$1"
}
release_owned_lock() {
  [ "$(cat pid)" != "$$" ] || remove_lock_dir "$1"
}
release_lock() { update_lock_dir "$1" wait release_owned_lock; }
take_lock() {
  local lock="$1" wait="$2" label="$3" waited=0 missing_retries=3 registering=0 holder hstart rc owner
  while :; do
    rc=1
    # mkdir-not-a-claim: the claim is the noclobber start file register_lock creates (#953)
    if [ "$registering" -eq 1 ] || mkdir "$lock" 2>/dev/null; then
      update_lock_dir "$lock" try register_lock; rc=$?
      [ "$rc" -ne 0 ] || return 0
      # A busy guard can delay publishing the files after a successful mkdir.
      registering=0
      [ "$rc" -ne 3 ] || registering=1
    fi
    if [ "$rc" -eq 1 ] && [ -d "$lock" ]; then
      read_lock "$lock"
      if stale_lock "$lock"; then
        update_lock_dir "$lock" try reclaim_lock; rc=$?
        [ "$rc" -ne 0 ] || continue
      fi
    fi
    if [ "$rc" -eq 2 ]; then
      printf '%s: cannot update lock %q (directory flock or metadata write failed)\n' "$label" "$lock"
      return 1
    fi
    if [ ! -d "$lock" ]; then
      # A holder can release between the failed claim and this check. Give that race a
      # bounded retry budget even when the caller has no wait for a holder.
      if [ "$missing_retries" -eq 0 ]; then
        printf '%s: cannot create lock %q (unwritable?)\n' "$label" "$lock"
        return 1
      fi
      missing_retries=$((missing_retries - 1))
      registering=0
      continue
    fi
    if [ "$waited" -ge "$wait" ]; then
      # A successful mkdir can outlive a timed-out registration. rmdir only removes an
      # empty directory, so a racer that has created start keeps its claim.
      if [ "$registering" -eq 1 ]; then rmdir "$lock" 2>/dev/null; fi
      read_lock "$lock"
      owner=
      [ -z "$holder" ] || owner="by pid $(printf '%q' "$holder") "
      printf '%s: lock %q held %sfor %ss -- another operation in progress\n' "$label" "$lock" "$owner" "$wait"
      return 1
    fi
    sleep 1; waited=$((waited + 1))
  done
}
# nap <interval> <bound>, in ms: the sleep between two looks of a wait that polls and looks once more at its
# bound. <bound> is a multiple of <interval>. The first sleep is a twentieth of <interval> and the next ones
# double, so what happens soon is seen soon. The looks that takes are saved later, by sleeps of up to 5/4
# <interval>: a wait that runs out has slept as long, and looked as often, as one that slept <interval> each
# time, so its last look comes at the same moment whatever a look costs. A loop whose last look comes before
# its last sleep has no such guarantee and keeps a fixed sleep. A bound of 3 intervals or fewer has no look to
# spare, and sleeps <interval>. The caller sets waited=0 and looks=0 (`local` in a function), and naps while
# waited is below <bound>.
nap() {
  local left=$(($2 / $1 - looks)) rest=$(($2 - waited)) soon=$((waited + $1 / 20)) ms s
  ms=$((rest / left))
  if [ "$soon" -lt "$ms" ] && [ $((4 * (rest - soon))) -le $((5 * $1 * (left - 1))) ]; then ms=$soon; fi
  printf -v s '%d.%03d' "$((ms / 1000))" "$((ms % 1000))"
  sleep "$s"; waited=$((waited + ms)); looks=$((looks + 1))
}
# bounded [--stdin <file>] <secs> <cmd...>: run detached from the caller's stdin, kill the whole
# group at the deadline (no `timeout` on stock macOS). Output on stdout; exit 124 on expiry.
# The child's stdin is /dev/null unless --stdin names a file. A pipe into `bounded` is NOT
# forwarded: a `&` command with job control off gets /dev/null for stdin, and macOS's bash 3.2
# (what the local run_on's `bash -s` is) applies that even inside a pipeline, while bash 5 on the
# Linux boxes kept the pipe -- so the live probe's prompt reached codex on rog and minix and
# vanished on mac-studio ("No prompt provided via stdin.", reported as an empty refusal). And the
# far-side scripts run under `bash -s`, whose stdin IS the script: a child inheriting it would
# eat the rest of the preflight. Hence a file, never the inherited descriptor.
bounded() {
  local stdin=/dev/null
  if [ "$1" = --stdin ]; then stdin="$2"; shift 2; fi
  local secs="$1"; shift
  local out rcf pid waited=0 looks=0 rc c
  out=$(mktemp "${TMPDIR:-/tmp}/fw-probe.XXXXXX"); rcf=$(mktemp "${TMPDIR:-/tmp}/fw-probe-rc.XXXXXX")
  # Everything under the probe writes to files or /dev/null: nothing it spawns may inherit the
  # caller's stdout, or a lingering child would hold a command substitution open.
  ( "$@" < "$stdin" > "$out" 2>&1; echo $? > "$rcf" ) >/dev/null 2>&1 &
  pid=$!
  # A launch makes dozens of these calls, most of them answered in a few ms. The poll stays a poll,
  # since `wait` has no deadline and a `read -t` on a pipe would hold a TERM's trap until it returned.
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt $((secs * 1000)) ]; do nap 100 $((secs * 1000)); done
  if kill -0 "$pid" 2>/dev/null; then
    for c in $(pgrep -P "$pid" 2>/dev/null); do pkill -P "$c" 2>/dev/null; kill "$c" 2>/dev/null; done
    kill "$pid" 2>/dev/null; rc=124
  else
    rc=$(cat "$rcf" 2>/dev/null); rc=${rc:-1}
  fi
  wait "$pid" 2>/dev/null
  cat "$out"; rm -f "$out" "$rcf"; return "$rc"
}
# The pattern that finds a worker's CLI by its own command line: a claude, codex or agy command
# word, then the session id (claude, and codex or agy after a resume) or this worker's state dir
# (codex's -o, agy's --log-file). The command-word anchor keeps a `tail -f .../stream.jsonl` or an editor on a
# record file from reading as the worker - or from being killed as one. Same pattern everywhere.
live_pat() {
  local d="$WORKERS/$1" p sid; p=$(re_lit "$WORKERS/$1/"); sid=$(session_of "$d"); [ -n "$sid" ] && p="$(re_lit "$sid")|$p"
  printf '(^|/| )(claude|codex|agy)( |$).*(%s)' "$p"
}
# tmux gone but the CLI reparented and still running: a live writer, not a finished worker.
orphaned() { ! alive "$1" && pgrep -f -- "$(live_pat "$1")" >/dev/null 2>&1; }
running() { alive "$1" || orphaned "$1"; }
# A claude worker on the stream-json input channel (see the header); a record from before it, and
# every codex worker, runs one process per turn.
is_stream() { [ "$(meta_get "$WORKERS/$1" channel)" = stream-json ]; }
meta_num() { local v; v=$(meta_get "$1" "$2"); case "$v" in ''|*[!0-9]*) echo "${3:-0}" ;; *) echo "$v" ;; esac; }
# meta_set <dir> <key> <value> [<key> <value> ...]: replace or add meta lines in ONE rename, so
# meta holds all of the new values or none of them; verified by reading them back.
meta_set() {
  local d="$1" keys="" k; shift
  local -a kv=("$@")
  for ((k = 0; k < ${#kv[@]}; k += 2)); do keys="$keys|${kv[k]}"; done
  { grep -Ev "^(${keys#|})=" "$d/meta"; for ((k = 0; k < ${#kv[@]}; k += 2)); do printf '%s=%s\n' "${kv[k]}" "${kv[k + 1]}"; done; } > "$d/meta.new" 2>/dev/null &&
    mv -f "$d/meta.new" "$d/meta" 2>/dev/null || return 1
  for ((k = 0; k < ${#kv[@]}; k += 2)); do [ "$(meta_get "$d" "${kv[k]}")" = "${kv[k + 1]}" ] || return 1; done
}
# A CLI worker's own args (launch's `-- <args>`; ludics#539): cli-args holds them NUL-separated,
# and every resume reuses them unless the unstick names its own, which then replace them. Before
# this a resume ran on the config default model unless the coordinator repeated `-m` and `-c ...`.
# args_save <dir> <args...> writes the file (none: an empty one); args_load <dir> fills the array
# rec_args from it (no file, a record from before it: none).
args_save() { local d="$1"; shift; { [ "$#" -eq 0 ] || printf '%s\0' "$@"; } > "$d/cli-args.new" 2>/dev/null && mv -f "$d/cli-args.new" "$d/cli-args" 2>/dev/null; }
args_load() { local a; rec_args=(); [ -f "$1/cli-args" ] || return 0; while IFS= read -r -d '' a; do rec_args+=("$a"); done < "$1/cli-args"; }
# A gemini worker's turn (agy, Antigravity's CLI): one process per turn, as codex's, its prompt one
# stream-json user message on stdin, read to EOF. agy keeps about the first 191 KB of one message
# and drops the rest behind a `<truncated N bytes>` marker (probed on agy 1.5.14), so a message
# past AGY_BOUND bytes is refused rather than sent cut. --log-file names this worker's state dir
# on the command line, live_pat's anchor for a first turn (a resume carries its conversation id
# too). --dangerously-skip-permissions is agy's codex --yolo: its headless default asks for
# permissions it cannot get, and the worktree is the worker's own.
AGY_BOUND=180000
# agy_message <message.md> <message.jsonl>: the message as that one input line.
# The bound is the message's own bytes, as agy counts them, not its JSON encoding's.
agy_message() {
  local n; n=$(wc -c < "$1" 2>/dev/null | tr -d ' ')
  [ -n "$n" ] && [ "$n" -le "$AGY_BOUND" ] || { echo "the message is ${n:-an unreadable number of} bytes, past agy's one-message bound ($AGY_BOUND): agy would cut its end"; return 2; }
  jq -Rsc '{event: "user", message: {content: .}}' < "$1" > "$2" 2>/dev/null || return 1
}
# agy_run <dir> <cwd> <message.jsonl> <agy args...>: the run.sh of one turn. It takes THE TURN LOCK
# (TURN_LOCK) before agy starts and fails, exit 96, when it cannot: descriptor 7 of every process of the
# turn is that lock's.
agy_run() {
  local d="$1" cwd="$2" in="$3" a; shift 3
  printf 'cd %q || { echo 97 > %q; exit 97; }\n' "$cwd" "$d/exit"
  printf 'exec 7>>%q && perl -MFcntl=:flock -e %q || { echo 96 > %q; exit 96; }\n' "$d/turn.lock" 'open(LOCK, ">>&=", 7) && flock(LOCK, LOCK_SH) or die "the turn lock: $!\n"' "$d/exit"
  printf 'agy --input-format stream-json --output-format stream-json --dangerously-skip-permissions --log-file %q' "$d/agy.log"
  for a in "$@"; do printf ' %q' "$a"; done
  printf ' < %q >> %q 2>> %q\n' "$in" "$d/stream.jsonl" "$d/stderr.log"
  printf 'echo $? > %q\n' "$d/exit"
}
# cli_model <kind> <args...>: the model and reasoning effort the worker's CLI resolves, for meta
# (ludics#539: neither model reports its own id reliably, and the stream records none), as four
# lines: model, where it came from, effort, where it came from. A flag wins (codex: -m/--model, -c
# model=..., -c model_reasoning_effort=...; claude and gemini: --model, --effort; an agy model's
# slug carries its effort too, gemini-4-neon-high); else, for codex, the
# top-level key of ~/.codex/config.toml on this box (a -p/--profile is not read: `config`); else
# `default`, the CLI's own. Its boundary: what the args and that file say, not what the CLI did.
cli_model() {
  local kind="$1" m="" mf="" e="" ef="" prev="" a v; shift
  for a in "$@"; do
    v=""
    case "$kind:$prev:$a" in
      codex:-m:*|codex:--model:*|claude:--model:*|gemini:--model:*) m=$a; mf=args ;;
      claude:--effort:*|gemini:--effort:*) e=$a; ef=args ;;
      codex:-c:*|codex:--config:*) v=$a ;;
      codex:*:--model=*|claude:*:--model=*|gemini:*:--model=*) m=${a#--model=}; mf=args ;;
      claude:*:--effort=*|gemini:*:--effort=*) e=${a#--effort=}; ef=args ;;
      codex:*:--config=*) v=${a#--config=} ;;
    esac
    case "$v" in
      model=*) m=${v#model=}; mf=args ;;
      model_reasoning_effort=*) e=${v#model_reasoning_effort=}; ef=args ;;
    esac
    prev=$a
  done
  if [ "$kind" = codex ] && [ -f "$HOME/.codex/config.toml" ]; then
    [ -n "$mf" ] || { m=$(toml_top model "$HOME/.codex/config.toml"); [ -z "$m" ] || mf=config; }
    [ -n "$ef" ] || { e=$(toml_top model_reasoning_effort "$HOME/.codex/config.toml"); [ -z "$e" ] || ef=config; }
  fi
  m=${m#[\"\']}; m=${m%[\"\']}; e=${e#[\"\']}; e=${e%[\"\']}
  printf '%s\n%s\n%s\n%s\n' "${m:-default}" "${mf:-default}" "${e:-default}" "${ef:-default}"
}
# toml_top <key> <file>: a top-level key's value (before the first table), as a TOML basic or
# literal string (the text between its quotes) or a bare value (up to blank or `#`), so an inline
# comment is not read as part of it. Its boundary: one-line values; no escapes are decoded.
toml_top() {
  awk -v k="$1" '/^[ \t]*\[/ { exit }
    { line = $0; sub(/^[ \t]+/, "", line)
      if (index(line, k) != 1) next
      rest = substr(line, length(k) + 1); sub(/^[ \t]*/, "", rest)
      if (substr(rest, 1, 1) != "=") next
      v = substr(rest, 2); sub(/^[ \t]*/, "", v); q = substr(v, 1, 1)
      if (q == "\"" || q == "\047") { v = substr(v, 2); n = index(v, q); if (n == 0) next; v = substr(v, 1, n - 1) }
      else sub(/[ \t#].*$/, "", v)
      print v; exit }' "$2"
}
# model_meta <dir> <kind> <args...>: cli_model's answer into meta (model, model_from, effort,
# effort_from).
model_meta() {
  local d="$1" kind="$2" r; shift 2
  r=$(cli_model "$kind" "$@")
  meta_set "$d" model "$(sed -n 1p <<<"$r")" model_from "$(sed -n 2p <<<"$r")" effort "$(sed -n 3p <<<"$r")" effort_from "$(sed -n 4p <<<"$r")"
}
# turn_state <name>: "<turn> <bg> <res>", read from the stream past the current process's start
# (proc_offset). turn: `ended` when the last turn event is a `result`, `working` when it is a
# system init, a user or an assistant event, a task_notification, or a background task list
# going from nonempty to empty (a finished background task starts a turn with no user event: the
# CLI clears the list, then notifies, then inits the turn, in separate writes), `none` before the
# first. Its boundary: a task that leaves the list WITHOUT starting a turn would leave the worker
# `working` until its next event; every finished task observed (2.1.282) started one; bg: how many background
# tasks the last background_tasks_changed event listed; res: 1 when the latest message sent has
# had its reply -- a `result` after the CLI's echo of that message (meta `awaiting`, its uuid), or,
# for a record that names none, a `result` past turn_offset. An echo is the proof the CLI read
# the message: a `result` between the append and the read answers something else.
# awaiting_of <name>: meta `awaiting`, but only while input.jsonl carries that message: a writer
# killed between the meta update and its line (SIGKILL holds for no trap) leaves meta naming a
# message nobody sent, which would hold attach and close forever. Then turn_offset decides.
awaiting_of() {
  local d="$WORKERS/$1" u; u=$(meta_get "$d" awaiting)
  [ -n "$u" ] && grep -qF -- "\"uuid\":\"$u\"" "$d/input.jsonl" 2>/dev/null && printf '%s' "$u"
}
# Its status is the read's: a stream that failed part-way still prints what came before.
turn_state() {
  local d="$WORKERS/$1" poff toff out rc
  poff=$(meta_num "$d" proc_offset); toff=$(meta_num "$d" turn_offset)
  [ "$toff" -ge "$poff" ] || toff=$poff
  out=$(tail -n +"$((poff + 1))" "$d/stream.jsonl" 2>/dev/null | jq -Rrn --argjson rel "$((toff - poff))" --arg u "$(awaiting_of "$1")" '
    reduce inputs as $l ({n: 0, t: "none", bg: 0, res: 0, seen: ($u == "")};
      .n += 1 | (($l | fromjson?) // null) as $e
      | if ($e | type) != "object" then .
        elif $e.type == "result" then .t = "ended" | (if .seen and .n > $rel then .res = 1 else . end)
        elif $u != "" and $e.type == "user" and $e.uuid == $u then .t = "working" | .seen = true
        elif $e.type == "assistant" or $e.type == "user" or ($e.type == "system" and ($e.subtype == "init" or $e.subtype == "task_notification")) then .t = "working"
        elif $e.type == "system" and $e.subtype == "background_tasks_changed" then
          (($e.tasks // []) | length) as $nb | (if .bg > 0 and $nb == 0 then .t = "working" else . end) | .bg = $nb
        else . end)
    | "\(.t) \(.bg) \(.res)"' 2>/dev/null); rc=$?
  printf '%s' "${out:-none 0 0}"
  return "$rc"
}
# first_unread <name> <lines>: the first line of input.jsonl, among the current process's
# (input_from on) up to <lines>, whose message that process never echoed -- so a resume feeds a
# queued message the dead process never read instead of skipping it; <lines>+1 when none is.
first_unread() {
  local d="$WORKERS/$1" seen n u
  seen=$(tail -n +"$(( $(meta_num "$d" proc_offset) + 1 ))" "$d/stream.jsonl" 2>/dev/null | jq -Rr 'fromjson? | select(.type=="user" and .isReplay==true) | .uuid // empty' 2>/dev/null)
  n=$(meta_num "$d" input_from 1)
  while [ "$n" -le "$2" ]; do
    u=$(sed -n "${n}p" "$d/input.jsonl" 2>/dev/null | jq -r '.uuid // empty' 2>/dev/null)
    [ -n "$u" ] && ! grep -qxF -- "$u" <<< "$seen" && break
    n=$((n + 1))
  done
  printf '%s' "$n"
}
# The pid of a stream worker's live feeder, or nothing (status 1): a pid file alone could name a
# reused pid, so the process must still be a tail on this record's input.jsonl.
feeder_of() {
  local d="$WORKERS/$1" p c; p=$(cat "$d/feeder.pid" 2>/dev/null)
  case "$p" in ''|*[!0-9]*) return 1 ;; esac
  c=$(ps -ww -o command= -p "$p" 2>/dev/null)   # -ww: never width-truncated (macOS)
  case "$c" in *tail*"$d/input.jsonl"*) printf '%s' "$p" ;; *) return 1 ;; esac
}
# user_line <file> <uuid>: one stream-json user message carrying the file's bytes, built by jq,
# so no message text is ever a shell word; the uuid comes back in the CLI's replay of it.
user_line() { jq -cRs --arg u "$2" '{type: "user", uuid: $u, message: {role: "user", content: .}}' "$1" 2>/dev/null; }
# stream_run <dir> <cwd> <from-line> --session-id|--resume <sid> [extra CLI args]: the run.sh of
# a claude worker. The feeder -- a `tail -f` of input.jsonl from <from-line> on (a resume starts
# past the lines an earlier process read), its pid in feeder.pid -- writes into a PIPE the CLI
# reads, so the CLI's stdin stays open until the feeder dies; its subshell waits for it, so killing
# the tail closes the pipe's last write end and the CLI reads EOF. A pipe, not a FIFO: with a FIFO
# on stdin, Claude Code 2.1.282 on macOS never saw EOF after its writer died (probed 2026-09-26),
# where a pipe ends it at once. The CLI's side ends the feeder when the CLI ends on its own (a
# crash), so the pipeline, and with it run.sh, always finishes and records the CLI's exit code.
# No `&` pipeline: bash 3.2 gives an asynchronous command /dev/null for stdin even in a pipeline.
stream_run() {
  local d="$1" cwd="$2" from="$3" flag="$4" sid="$5" a feeder; shift 5
  printf 'cd %q || { echo 97 > %q; exit 97; }\n' "$cwd" "$d/exit"
  printf 'rm -f %q\n' "$d/feeder.pid"
  # Without its pid on record the feeder could never be closed or ended, so the CLI starts only
  # once feeder.pid names this record's live tail (else exit 95, the CLI never started, after
  # FEEDER_WAIT seconds of 0.2 s polls); a failed pid write ends the feeder it would have named, so
  # the pipeline still finishes.
  printf '{ tail -n +%d -f %q & echo $! > %q || { kill $!; exit 95; }; wait; } | {\n' "$from" "$d/input.jsonl" "$d/feeder.pid"
  feeder=$(printf 'case "$(ps -ww -o command= -p "$p" 2>/dev/null)" in *tail*%q*)' "$d/input.jsonl")
  printf '  n=0; while p=$(cat %q 2>/dev/null); ! %s true ;; *) false ;; esac; do n=$((n + 1)); [ "$n" -lt %d ] || { case "$p" in *[!0-9]*|"") ;; *) kill "$p" 2>/dev/null ;; esac; exit 95; }; sleep 0.2; done\n' "$d/feeder.pid" "$feeder" "$((FEEDER_WAIT * 5))"
  printf '  claude -p --input-format stream-json --output-format stream-json --verbose --replay-user-messages --dangerously-skip-permissions %s %q' "$flag" "$sid"
  for a in "$@"; do printf ' %q' "$a"; done
  printf ' >> %q 2>> %q; rc=$?\n' "$d/stream.jsonl" "$d/stderr.log"
  # Killed only while it is still this record's tail: `close` may have ended it already, and its
  # pid could be anyone's by now.
  printf '  %s kill "$p" 2>/dev/null ;; esac; exit "$rc"\n}\n' "$feeder"
  printf 'rc=$?; rm -f %q; echo "$rc" > %q\n' "$d/feeder.pid" "$d/exit"
}
state_of() {
  if alive "$1"; then
    if is_stream "$1"; then case "$(turn_state "$1")" in "ended 0 "*) echo IDLE; return ;; esac; fi
    echo RUNNING
  elif orphaned "$1"; then echo ORPHANED; elif [ -f "$WORKERS/$1/exit" ]; then echo "EXITED($(cat "$WORKERS/$1/exit"))"; else echo VANISHED; fi
}
# A stale tmux server environment (ludics-lite#327). A CLI worker's `bash run.sh` reads no startup
# file, and a new tmux session takes the SERVER's environment, not the asking shell's, so an
# env.sh or gpu.sh edit reaches no CLI worker on a box whose server predates it -- silently: a
# server started before gpu.sh dropped ROCM_PATH=/usr (2026-09-22) would have gone on handing
# workers the value that broke hipcc's bitcode discovery. Over ssh the non-login shell has
# just read the box's startup files. Local bash -s inherits the caller instead (#1670), so use
# the account's non-interactive shell from HOME with no caller exports. Seed PATH as sshd
# does on the Macs, or from Ubuntu's PAM environment, since fleet startup prepends to it.
# Custom sshd/PAM settings or startup conditional on SSH can still differ across transports, in
# which case the exact comparison below still refuses.
# Bash needs its ssh startup file explicitly, zsh reads .zshenv itself. Only the four exports
# cross back, one record per name in order (+value or -), like tmux's single-line values.
# The final marker distinguishes completion from an early exit 0 in a startup file. With no PATH
# to seed, the one record is !reason.
TMUX_ENV_VARS="PATH ROCM_PATH HIP_PATH OPAM_SWITCH_PREFIX"
# tmux_path_seed <uname -s> <environment file>: the PATH sshd gives a session before its shell
# starts, or the reason it is unknown and status 1. On Linux that is the file's last PATH record,
# never sourced, in one of two spellings: PATH=<value> or PATH="<value>", from the line's first
# column, the value nonempty with no blank, quote, `$`, backtick, backslash or `#`. PAM reads more
# (indentation, `export`, single quotes, a trailing comment), so any other line that assigns PATH
# is refused, wherever it stands. With no record (or no regular file) sshd's compiled-in default
# applies, which differs between builds: refused too, since a guess would put a wrong value in
# tmux_env_compare's remedy. Not modelled: a record a backslash continues from the line before.
tmux_path_seed() {
  local line record base=""
  [ "$1" = Linux ] || { printf '%s' /usr/bin:/bin:/usr/sbin:/sbin; return 0; }
  if [ -f "$2" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      record=${line#"${line%%[![:space:]]*}"}
      case "$record" in export[[:space:]]*) record=${record#export}; record=${record#"${record%%[![:space:]]*}"} ;; esac
      case "$record" in PATH=*|PATH[[:space:]]*=*) ;; *) continue ;; esac
      base=""
      case "$line" in
        PATH=\"*\") base=${line#PATH=\"}; base=${base%\"} ;;
        PATH=*) base=${line#PATH=} ;;
      esac
      case "$base" in ''|*[[:space:]\"\'\$\`\\\#]*)
        printf '%s has a PATH record in a spelling this check does not read (%q); write it as PATH="<dir>:<dir>..." with literal directories' "$2" "$line"
        return 1 ;;
      esac
    done < "$2" || { printf 'cannot read %s' "$2"; return 1; }
  fi
  [ -n "$base" ] || { printf '%s has no PATH record, so the PATH sshd gives a session is unknown; add PATH="<dir>:<dir>..." with the PATH an ssh session starts from' "$2"; return 1; }
  printf '%s' "$base"
}
tmux_local_env() {
  local shell user base
  base=$(tmux_path_seed "$1" "$2") || { printf '!%s\n' "$base"; return 1; }
  shell=$(/usr/bin/perl -e 'print((getpwuid($<))[8])') || return 1
  user=$(/usr/bin/id -un) || return 1
  case "$shell" in */bash|*/zsh) ;; *) return 1 ;; esac
  CDPATH= cd -- "$HOME" || return 1
  /usr/bin/env -i HOME="$HOME" USER="$user" LOGNAME="$user" SHELL="$shell" PATH="$base" \
    "$shell" -c '
      if [ -n "${BASH_VERSION:-}" ] && [ -e "$HOME/.bashrc" ]; then . "$HOME/.bashrc"; fi
      exec /usr/bin/perl -e "$1" "${@:2}" >&3
    ' fleet-env '
      for (@ARGV) {
        die if exists $ENV{$_} && $ENV{$_} =~ /\n/;
        print exists $ENV{$_} ? "+$ENV{$_}\n" : "-\n";
      }
      print "ready\n";
    ' $TMUX_ENV_VARS 3>&1 >/dev/null 2>&1
}
# First differing position, including repeated and empty entries (an empty entry means cwd).
tmux_path_diff() {
  local a=$1: b=$2: i=1 left right
  while [ -n "$a$b" ]; do
    left="end of PATH"; right="end of PATH"
    [ -z "$a" ] || printf -v left '%q' "${a%%:*}"
    [ -z "$b" ] || printf -v right '%q' "${b%%:*}"
    if [ "$left" != "$right" ]; then
      printf 'PATH entry %s is %s in the server but %s in a fresh shell' "$i" "$left" "$right"
      return
    fi
    a=${a#*:}; b=${b#*:}; i=$((i+1))
  done
}
# Keep the checked values on the tmux client and the CLI probes. A probe or retry can start the next
# server, and update-environment takes its values from that client. Resolve tmux itself before
# changing PATH. Leave the rest of the launcher (including its credential probe) alone.
tmux_run() (
  if [ -n "$tmux_exe" ]; then
    unset $TMUX_ENV_VARS
    [ "${#tmux_exports[@]}" = 0 ] || export "${tmux_exports[@]}"
  fi
  "$@"
)
# Sets tmux_env_msg and returns 1 on refusal. The preflight reports it early, and every
# far-side script that creates a worker session (launch, unstick) repeats it just before
# `new-session`: the launch's fetch and base gate can take minutes, and a resume creates a
# session with no preflight at all.
tmux_env_check() {
  local v fresh record
  if [ "$BOX_IS_LOCAL" = 1 ]; then
    tmux_env_msg="cannot read the local tmux environment from a fresh bash or zsh on $BOX"
    fresh=$(bounded 10 tmux_local_env "$(/usr/bin/uname -s)" /etc/environment) || {
      case "$fresh" in '!'*) tmux_env_msg="$tmux_env_msg: ${fresh#!}" ;; esac
      return 1
    }
    tmux_exports=()
    {
      for v in $TMUX_ENV_VARS; do
        IFS= read -r record || return 1
        case "$record" in
          +*) tmux_exports+=("$v=${record#+}") ;;
          -) ;;
          *) return 1 ;;
        esac
      done
      IFS= read -r record && [ "$record" = ready ] || return 1
    } <<< "$fresh"
    tmux_exe=$(type -P tmux) || { tmux_env_msg="no tmux on PATH"; return 1; }
  fi
  tmux_env_msg=$(tmux_run tmux_env_compare)
}
tmux_env_compare() {
  local genv refreshed v line skip sset sval fset fval arg diff="" fix="" tmx
  # `exit-empty off` keeps a server alive with no session at all, so the server is found by its
  # environment, never by its session list.
  genv=$(tm show-environment -g 2>/dev/null) || return 0   # no server running
  tmx=$(tmux_command) || tmx=""
  # A variable named in `update-environment` is copied from the launching client into every new
  # session (removed there when the client lacks it), so the worker gets the fresh shell's value
  # whatever the global one says: comparing it would refuse a safe launch.
  refreshed=$(tm show-options -gv update-environment 2>/dev/null)
  for v in $TMUX_ENV_VARS; do
    skip=0
    while IFS= read -r line; do [ "$line" = "$v" ] && skip=1; done <<< "$refreshed"
    [ "$skip" = 0 ] || continue
    # `VAR=value` is set, `-VAR` is removed from the global environment, no line is never set.
    sset=0; sval=""
    while IFS= read -r line; do
      case "$line" in "$v="*) sset=1; sval=${line#"$v="} ;; "-$v") sset=0; sval="" ;; esac
    done <<< "$genv"
    fset=0; fval=""; if [ -n "${!v+x}" ]; then fset=1; fval=${!v}; fi
    [ "$sset" = "$fset" ] && [ "$sval" = "$fval" ] && continue
    if [ "$fset" = 1 ]; then
      # tmux reads an argument's last `;` as its command separator unless a backslash precedes it.
      arg=$fval; case "$arg" in *\;) arg=${arg%;}'\;' ;; esac
      fix="$fix && $tmx set-environment -g $v $(printf '%q' "$arg")"
    else fix="$fix && $tmx set-environment -gu $v"; fi
    if [ "$v" = PATH ] && [ "$sset$fset" = 11 ]; then
      diff="$diff, $(tmux_path_diff "$sval" "$fval")"
      continue
    fi
    if [ "$sset" = 1 ]; then printf -v sval '%q' "$sval"; else sval="unset"; fi
    if [ "$fset" = 1 ]; then printf -v fval '%q' "$fval"; else fval="unset"; fi
    diff="$diff, $v is $sval in the server but $fval in a fresh shell"
  done
  [ -n "$diff" ] || return 0
  if [ -z "$tmx" ]; then
    printf '%s\n' "stale tmux server environment (${diff#, }): a CLI worker started now would inherit the server's values; $tmux_no_command"
    return 1
  fi
  # The remedy leaves every session alone, since a box in a running wave always has live workers
  # (#1922). It is printed, not applied: the server is shared with whoever else uses the socket.
  printf '%s\n' "stale tmux server environment (${diff#, }): a CLI worker started now would inherit the server's values; on $BOX, run \`${fix# && }\` and try again (new sessions take these values; running workers keep theirs)"
  return 1
}
# The tmux invocation a printed command starts with, so that the command acts on the server that was
# checked: by socket path, since the operator's shell may resolve a bare `tmux` ($TMUX) or a
# `-L <name>` (TMUX_TMPDIR) to another one. Only an absolute path with no control character is
# printed. Any other answer, or none (the server just exited), is status 1, and the caller prints
# tmux_no_command in place of a command. BOUNDARY: a different server started later on the same
# socket path is not told apart.
tmux_command() {
  local sock
  sock=$(tm display-message -p '#{socket_path}' 2>/dev/null && echo .) || return 1
  sock=${sock%$'\n'.}   # the output's own newline alone, not one that ends the path
  case "$sock" in *[[:cntrl:]]*) return 1 ;; /*) printf 'tmux -S %q' "$sock" ;; *) return 1 ;; esac
}
tmux_no_command="no command is printed, since the server's socket could not be read as a plain absolute path (it may have just exited): try again, and if it repeats look at FLEET_TMUX_SOCKET and TMUX_TMPDIR"
# How to replace a server whose GitHub credential is bad (tmux_gh_check: no variable to set is known
# there), given its session list: every live worker is an iw-<name> session on this socket (`ls`
# reads RUNNING from the same sessions), and kill-server ends every session the server holds.
tmux_restart_advice() {
  local line workers="" others="" tmx
  while IFS= read -r line; do
    case "$line" in iw-*) workers="$workers $line" ;; ?*) others="$others $line" ;; esac
  done <<< "$1"
  tmx=$(tmux_command) || { printf '%s\n' "$tmux_no_command"; return; }
  # Whichever branch names kill-server also names what else it would end: on the default socket
  # those are the user's own sessions.
  others=${others:+ (kill-server also ends its non-worker session(s):$others)}
  if [ -n "$workers" ]; then
    printf '%s\n' "wait for its live worker session(s) (${workers# }; \`fleet-worker.sh ls $BOX\`) to finish, then \`$tmx kill-server\` if it outlives them$others"
  else
    printf '%s\n' "no worker session is live on it, so restart it with \`$tmx kill-server\`$others and try again"
  fi
}
"""


# The skills checkout's freshness, shared by the preflight and `refresh` (ludics-lite#362) so the
# two can never disagree about what "current" means. The caller defines note() (it appends to
# $refuse) and runs this before any note of its own, since the fast-forward is attempted only when
# this function has noted nothing. Brings a clean main to origin/main and never resets anything: a
# divergent checkout is noted. Arg: the fetch's wall-clock bound. Sets repo, before
# (HEAD on entry), head, up (origin/main) and other (changes outside the served tree). Returns 2
# when there is no checkout at all, else 0.
# checkout_lock <wait> <label> goes first: the lock that serializes everything that fetches or
# fast-forwards the checkout. It lives in the checkout's own git directory, so every caller on the
# box meets the same lock whatever its ISSUE_WAVE_STATE (per coordinator; OCANNL's sweep may run
# under another), which a lock under that state directory did not give (PR #379 review). Sets repo
# and plock and arms the release; prints the refusal and returns 1 on timeout, 2 with no checkout.
FRESHNESS = WHOLE_STATUS + FETCH_ORIGIN + r"""# preflight_lock_wait <fetch> <probe> <gh> <cross-box> <siblings>: the seconds to wait for the lock where
# its holder may be a preflight. It covers everything one may legitimately spend: the fetch, the live probe, one
# cross-box timeout per sibling, since the reach probes run serially under this lock, and every
# bounded gh call: gh's stored token, the probe (3) and the tmux server's probe (3).
preflight_lock_wait() {
  local n=0 _s
  for _s in $5; do n=$((n + 1)); done
  echo $(($1 + $2 + 7 * $3 + 90 + $4 * n))
}
checkout_lock() {
  local gitdir
  repo=$(expand_tilde "$SKILLS_REPO")
  gitdir=$(git -C "$repo" rev-parse --absolute-git-dir 2>/dev/null) || return 2
  plock="$gitdir/fleet-checkout.lock"
  take_lock "$plock" "$1" "$2" || return 1
  trap 'release_lock "$plock"' EXIT
}
remove_ignored_bytecode_cache() (
  local path="${1%/}" tracked root parent file
  local -a files
  CDPATH= cd -P -- "$repo" || return 1
  root=$(git rev-parse --show-toplevel) && [ "$PWD" = "$root" ] || return 1
  # A staged deletion can leave an ignored working copy of a file still tracked in HEAD.
  tracked=$({ git --literal-pathspecs ls-files -z -- "$path" &&
    git --literal-pathspecs ls-tree -rz --name-only HEAD -- "$path"; } | wc -c) || return 1
  [ "$tracked" -eq 0 ] || return 1
  root=${root%/}
  parent=${path%__pycache__}
  # Bind deletion to the physical parent and reject symlinked directories along the path.
  CDPATH= cd -P -- "./$parent" && [ "${PWD%/}/" = "$root/$parent" ] || return 1
  [ ! -L __pycache__ ] || return 1
  (
    CDPATH= cd -P -- __pycache__ && [ "$PWD" = "$root/$path" ] || return 1
    unset GLOBIGNORE
    set +f
    shopt -u failglob nocasematch
    shopt -s dotglob nullglob
    files=(./*)
    [ "${#files[@]}" -gt 0 ] || return 0
    for file in "${files[@]}"; do
      case "$file" in
        *.pyc) [ -f "$file" ] && [ ! -L "$file" ] || return 1 ;;
        *) return 1 ;;
      esac
    done
    rm -- "${files[@]}"
  ) && rmdir -- __pycache__
)
skills_freshness() {
  local prior="$refuse" frc served statusz why verb hidden entry st path from branch
  repo=$(expand_tilde "$SKILLS_REPO")
  git -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || return 2
  before=$(git -C "$repo" rev-parse HEAD 2>/dev/null)
  fetch_origin "$repo" "$1"; frc=$?
  if [ "$frc" -eq 124 ]; then note "git fetch in $repo timed out after ${1}s"; elif [ "$frc" -ne 0 ]; then note "fetch failed (offline?)"; fi
  # The whole checkout is the served tree: every skill directory sits at its root, so any local
  # change - tracked, untracked, even ignored - is divergence to surface, since the deployed
  # symlinks would serve it. A stray .claude/ (settings.local.json appears
  # wherever claude was run inside the checkout): not skill text, so reported rather than refused.
  # The fast-forward below still fails, and refuses, if such a change collides with what upstream brings.
  # NUL-delimited, so a path git would otherwise quote (a space, a quote, a non-ASCII byte) is
  # still classified by its directory rather than falling through as "outside the served tree".
  served=0; other=""
  statusz=$(mktemp "${TMPDIR:-/tmp}/fw-status.XXXXXX")
  why=$({ whole_status -C "$repo" status --porcelain -z --untracked-files=all --ignored=matching > "$statusz"; } 2>&1) || {
    if [ "$?" = 2 ]; then verb=warned; else verb=failed; fi
    rm -f "$statusz"; note "git status $verb in $repo (cannot scan the served tree: $why)"; statusz=/dev/null
  }
  # Index-hidden entries (skip-worktree / assume-unchanged) never show in status: refuse them
  # under the served tree outright, since the symlinks serve the working-tree bytes.
  hidden=$(git -C "$repo" ls-files -v 2>/dev/null | grep -c '^[Sh]' || true)
  [ "${hidden:-0}" -eq 0 ] || note "$hidden index-hidden (skip-worktree/assume-unchanged) file(s) in the served tree"
  while IFS= read -r -d '' entry; do
    st=${entry:0:2}; path=${entry:3}; from=""
    case "$st" in R*|C*) IFS= read -r -d '' from ;; esac   # a rename's second record is the source
    case "$st:$path" in
      '!!:__pycache__/'|'!!:'*'/__pycache__/')
        if remove_ignored_bytecode_cache "$path" 2>/dev/null; then
          printf '%s\n' "REMOVED $(printf '%q' "$repo/${path%/}") (ignored bytecode cache)" >&2
          continue
        fi ;;
    esac
    # Both sides of a rename count: a file moved OUT of the served tree is a served file gone.
    case "$path" in .claude/*) case "$from" in ""|.claude/*) other="$other$path " ;; *) served=$((served + 1)) ;; esac ;; *) served=$((served + 1)) ;; esac
  done < "$statusz"
  [ "$statusz" = /dev/null ] || rm -f "$statusz"
  [ "$served" -eq 0 ] || note "$served local change(s) in the served tree"
  branch=$(git -C "$repo" rev-parse --abbrev-ref HEAD 2>/dev/null)
  [ "$branch" = main ] || note "checked out $branch, not main"
  if [ "$refuse" = "$prior" ]; then
    git -C "$repo" merge --ff-only -q origin/main >/dev/null 2>&1 || note "main does not fast-forward to origin/main"
  fi
  head=$(git -C "$repo" rev-parse HEAD 2>/dev/null); up=$(git -C "$repo" rev-parse origin/main 2>/dev/null)
  # Only after a fast-forward that went through: one that was never tried leaves a stale HEAD by
  # design, and the note that stopped it already says why.
  [ "$refuse" != "$prior" ] || [ "$head" = "$up" ] || note "HEAD $(echo "$head" | cut -c1-9) != origin/main $(echo "$up" | cut -c1-9) (ahead, or offline)"
}
"""


# The GitHub probe (ludics-lite#360, #374), shared by the preflight, which runs it in its own
# session and in a running tmux server, and by the far sides that create a worker session (launch,
# unstick), which run it in the server just before new-session, as they repeat tmux_env_check.
# ``ghprobe(bound)`` is it with gh_bound, each call's wall-clock bound (FLEET_GH_TIMEOUT), set.
PROBE_ARGS = NamedArgs("probe", "d t where launcher since")
GHPROBE = r"""# gh_probe_write <file>: the probe, one file run wherever it is made. Its arguments (farargs.py): d the
# directory it writes in, t each call's bound, where `tmux` in a server's session or empty, launcher and since the pid and start
# time of a launcher it outlives `done` for, or empty. It writes gh.rc and gh.out (`gh api user`; rc 127 is no gh on
# PATH), then git.rc and git.out, then done. Git retrieves github.com's HTTPS credential as for
# a push, prompts and askpass off. Once the API call passed, the probe tries that credential against
# GitHub: a helper can hold a stale password beside a live GH_TOKEN, and retrieving one proves
# nothing about it. The credential lives in a variable and in that one call's GH_TOKEN, never in
# a file: git.out holds git's stderr and gh's error alone. The account must be the one gh's own
# token answered as, since that is who opens the PR (the fleet pushes as one user). Its exits: 0
# accepted (or retrieved, when there was nothing to try it against), 1 no credential, 2 GitHub
# refused it, 3 no password, 4 another account's, 5 GitHub did not answer the try; 124 is then the
# helper's own silence, since the try is bounded inside.
# A worker start holds the probe open past `done` so even the server's only session survives
# until tm_worker returns. If the launcher dies without running its trap, the probe still kills
# its own session, even under remain-on-exit. Only a probe session gets the `tmux` argument
# (a shell in the user's own pane has TMUX_PANE too).
# tok_names: the GitHub token variables a process started here would get, a name a line. Asked of the
# environment, since bash also holds what a BASH_ENV file assigned without exporting.
tok_names() { local v; for v in GH_TOKEN GITHUB_TOKEN; do [ -z "$(printenv "$v")" ] || echo "$v"; done; }
gh_probe_write() {
  { printf '%s\n' 'set -u'; declare -f named_args tok_names nap bounded proc_tick proc_lstart start_is; cat <<'PROBE'
""" + PROBE_ARGS.take + r"""cd / || exit 1
# Which token variables this session carries, by name alone (ludics-lite#567).
tok_names > "$d/env.out"
if command -v gh >/dev/null 2>&1; then
  GH_PROMPT_DISABLED=1 bounded "$t" gh api --hostname github.com user -q .login > "$d/gh.out"; echo "$?" > "$d/gh.rc"
else echo 127 > "$d/gh.rc"; fi
# bounded runs it in a subshell that records its status after it: return, never exit.
# The API call has its own bound inside the helper's: its silence is GitHub's (5), not the helper's.
git_cred() {
  local cred pw out orc
  cred=$(git credential fill) || return 1
  [ "$1" = 0 ] || return 0
  pw=$(printf '%s\n' "$cred" | sed -n 's/^password=//p' | head -n 1)
  [ -n "$pw" ] || { echo "git's answer carries no password"; return 3; }
  out=$(GH_TOKEN=$pw GH_PROMPT_DISABLED=1 bounded "$3" gh api --hostname github.com user -q .login); orc=$?
  [ "$orc" -ne 124 ] || { echo "no answer from gh api user in ${3}s"; return 5; }
  out=$(printf '%s\n' "$out" | sed '/^[[:space:]]*$/d' | tail -n 1)
  [ "$orc" -eq 0 ] && [ -n "$out" ] || { printf '%s\n' "${out:-exit $orc, no output}"; return 2; }
  [ "$out" = "$2" ] || { printf '%s\n' "git's credential is $out's, gh's token is $2's"; return 4; }
}
printf 'protocol=https\nhost=github.com\n\n' > "$d/cred.in"
GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=false GCM_INTERACTIVE=never \
  bounded --stdin "$d/cred.in" "$((2 * t + 5))" git_cred "$(cat "$d/gh.rc")" "$(tail -n 1 "$d/gh.out" 2>/dev/null)" "$t" > "$d/git.out"; echo "$?" > "$d/git.rc"
: > "$d/done"
# The server's locale and timezone can differ from the launcher's for ps's lstart.
while [ -n "$launcher" ] && kill -0 "$launcher" 2>/dev/null && LC_ALL=C TZ=UTC0 start_is "$launcher" "$since"; do sleep 1; done
[ "$where" != tmux ] || [ -z "${TMUX_PANE:-}" ] || tmux kill-session -t "$TMUX_PANE" 2>/dev/null
PROBE
  } > "$1"
}
# gh_probe_here <file> <dir>: that file run in this session, its results in <dir>.
gh_probe_here() { bash "$1" d="$2" t="$gh_bound" where= launcher= since= < /dev/null > /dev/null 2>&1; }
# gh_read <dir>: ghst is ok, nogh, down, refused or none (no result at all), ghlast what gh said;
# ghenv the token variables the probe's session carried (names, " and "-joined);
# gitst ok, down, rejected, other (another account's), or none/nocred (no credential), gitwhy what
# git or GitHub said. A
# GitHub that did not answer is gh's "error connecting to" or an HTTP 5xx; any other failure refuses.
gh_read() {
  local ghrc gitrc ghout gitout v
  ghrc=$(cat "$1/gh.rc" 2>/dev/null); gitrc=$(cat "$1/git.rc" 2>/dev/null)
  ghout=$(cat "$1/gh.out" 2>/dev/null); gitout=$(cat "$1/git.out" 2>/dev/null)
  ghenv=""; [ ! -r "$1/env.out" ] || while IFS= read -r v; do
    case "$v" in GH_TOKEN|GITHUB_TOKEN) ghenv="${ghenv:+$ghenv and }$v" ;; esac
  done < "$1/env.out"
  ghlast=$(printf '%s\n' "$ghout" | sed '/^[[:space:]]*$/d' | tail -n1 | sed 's/^.*}gh: /gh: /' | cut -c1-120)
  case "$ghrc" in
    '') ghst=none; ghlast="no result" ;;
    0) if [ -n "$ghlast" ]; then ghst=ok; else ghst=refused; ghlast="exit 0, no output"; fi ;;
    127) ghst=nogh ;;
    124) ghst=down; ghlast="no answer from gh api user in ${gh_bound}s" ;;
    *) case "$ghout" in *"error connecting to "*|*"(HTTP 5"[0-9][0-9]")"*) ghst=down; ghlast="gh api user: $ghlast" ;; *) ghst=refused; ghlast=${ghlast:-exit $ghrc, no output} ;; esac ;;
  esac
  gitwhy=$(printf '%s\n' "$gitout" | sed '/^[[:space:]]*$/d' | tail -n1 | sed 's/^.*}gh: /gh: /' | cut -c1-120)
  case "$gitrc" in
    '') gitst=none; gitwhy="no result" ;;
    0) gitst=ok; gitwhy="" ;;
    124) gitst=nocred; gitwhy="no answer from git's credential helper in $((2 * gh_bound + 5))s" ;;
    5) gitst=down ;;
    2) case "$gitout" in *"error connecting to "*|*"(HTTP 5"[0-9][0-9]")"*) gitst=down ;; *) gitst=rejected ;; esac; gitwhy=${gitwhy:-no output} ;;
    4) gitst=other ;;
    *) gitst=nocred; gitwhy=${gitwhy:-exit $gitrc, no output} ;;
  esac
}
# gh_verdict: gh_read's result as one reason (srv) and a GitHub-did-not-answer note; 1 on a reason.
gh_verdict() {
  srv=""
  case "$ghst" in ok) ;; down) tmux_gh_down=$ghlast ;; nogh) srv="no gh on PATH" ;; *) srv="gh api user: $ghlast" ;; esac
  case "$ghst:$gitst" in
    *:ok|nogh:*|refused:*|none:*) ;;
    *:down) tmux_gh_down="${tmux_gh_down:+$tmux_gh_down; }checking git's credential: $gitwhy" ;;
    *:rejected|*:other) srv="${srv:+$srv; }git's credential: $gitwhy" ;;
    *) srv="${srv:+$srv; }git credential fill: $gitwhy" ;;
  esac
  [ -z "$srv" ]
}
# Lists where startup files export a token (or source its file) by file, line and name, never by value.
tok_grep="grep -Hnos -e GH_TOKEN -e GITHUB_TOKEN -e gh-token.sh"
# tmux_tok_repair <names>: the repair of every cause by which new sessions get the variables of $ghenv.
# Those in <names>, which the server's global environment holds, are unset there, which costs no live
# session (a box in a wave always has workers, so kill-server is no repair, #588). Any other comes
# from this session where it exports that one, else from the default shell's startup files.
tmux_tok_repair() {
  local v tmx fix="" own="" files="" said=""
  for v in GH_TOKEN GITHUB_TOKEN; do
    case " $ghenv " in *" $v "*) ;; *) continue ;; esac
    case $'\n'"$1"$'\n' in *$'\n'"$v"$'\n'*) fix="$fix${fix:+ \\;} set-environment -gu $v"; continue ;; esac
    if [ -n "$(printenv "$v")" ]; then own="$own${own:+ and }$v"; else files="$files${files:+ and }$v"; fi
  done
  if [ -n "$fix" ]; then
    if tmx=$(tmux_command); then said="; unset what the server's environment holds: \`$tmx$fix\`"; else said="; $tmux_no_command"; fi
  fi
  [ -z "$own" ] || said="$said; this session exports $own: drop it"
  [ -z "$files" ] || said="$said; the default shell's startup files export $files: remove the line, which \`$tok_grep ~/.zshenv ~/.bashrc ~/.config/fleet/env.sh\` lists without its value"
  printf '%s\n' "${said#; }"
}
tmux_gh_session=""
tmux_gh_release() {
  [ -n "$tmux_gh_session" ] || return 0
  tm kill-session -t "=$tmux_gh_session" 2>/dev/null
  tmux_gh_session=""
}
# tmux_gh_check [login [hold]]: the probe as the command of a throwaway session of the tmux server a CLI
# worker would start in, in the shape `launch` starts one (`bash <file>` via new-session, so
# update-environment and the default shell, and its startup files, apply as they do for the worker;
# `run-shell` is not that shape: it runs /bin/sh in the most recent session's environment). A new
# session takes a RUNNING server's environment, not this shell's, and a server started before
# gh-token.sh existed or rotated hands out a stale token or none; with no server running, the
# session starts one from this shell, as the worker's would. No comparison of variables stands in
# for this (#367 built one over three review rounds and removed it). The session must also answer
# as the account this shell's probe proved: <login>, or with none given this shell is probed first
# (a resume has no preflight in front of it, and a launch's preflight ran minutes earlier in another
# shell). Returns 1 with tmux_gh_msg set on a failure; tmux_gh_down says GitHub did not answer.
# For a token variable, tmux_gh_msg is one fixed sentence naming the preflight, and tmux_gh_repair the
# repair, which the preflight alone prints: its commands have no fixed length, and a wave's driver
# relays only the first 300 characters of a refused launch and the last 200 of a failed unstick.
# A new session that carries a GitHub token variable fails too, however well its credential works: a
# CLI worker started there hands the token to every process it starts (ludics-lite#567, #588). Only
# a variable the probe session was read to hold fails; with no result there is none. On a box with no
# gh-token.sh, a session that exports one itself passes: PREFLIGHT's THE TOKEN IN THE ENVIRONMENT.
# The session is not iw-*, so no `ls` reads it as a worker. With hold, the caller releases
# a successful probe after publishing the worker, or on EXIT if it refuses before then.
tmux_gh_check() {
  local want="${1:-}" pf pd ps perr waited looks srv="" had=1 launcher="launcher= since=" held="" tok=""
  if [ "${2:-}" = hold ]; then
    launcher="launcher=$$ since=$(printf '%q' "$(LC_ALL=C TZ=UTC0 proc_start "$$")")"
  fi
  tmux_gh_msg=""; tmux_gh_down=""; tmux_gh_repair=""
  pf=$(mktemp "${TMPDIR:-/tmp}/fw-ghprobe.XXXXXX"); pd=$(mktemp -d "${TMPDIR:-/tmp}/fw-ghprobe.XXXXXX"); ps="fw-ghprobe-$$"
  gh_probe_write "$pf"
  if [ -z "$want" ]; then
    gh_probe_here "$pf" "$pd"; gh_read "$pd"; rm -rf "$pd"; mkdir -p "$pd"
    if ! gh_verdict; then
      rm -rf "$pd" "$pf"
      tmux_gh_msg="GitHub credential refused in a non-interactive session on $BOX ($srv) -- \`fleet-worker.sh preflight $BOX\` names the repair"
      return 1
    fi
    [ "$ghst" != ok ] || want=$ghlast   # GitHub silent: no login to hold the server to
  fi
  # One read says whether a server runs and which token variables it holds, names alone.
  held=$(set -o pipefail; tm show-environment -g 2>/dev/null | sed -n -e 's/^\(GH_TOKEN\)=..*/\1/p' -e 's/^\(GITHUB_TOKEN\)=..*/\1/p') || had=0
  if perr=$(tm_new -d -s "$ps" "bash $(printf '%q' "$pf") d=$(printf '%q' "$pd") t=$(printf '%q' "$gh_bound") where=tmux $launcher" 2>&1); then
    tmux_gh_session=$ps
    # Both calls' bounds and a margin; a session gone without `done` has no more to say.
    waited=0; looks=0
    while [ ! -e "$pd/done" ] && [ "$waited" -lt $((gh_bound * 3000 + 15000)) ] && tm has-session -t "=$ps" 2>/dev/null; do
      nap 100 $((gh_bound * 3000 + 15000))
    done
    [ "${2:-}" = hold ] || tmux_gh_release
    gh_read "$pd"
    if [ -n "$ghenv" ]; then
      if [ -z "$(tok_names)" ] || [ -e "$HOME/.config/fleet/gh-token.sh" ] || [ -L "$HOME/.config/fleet/gh-token.sh" ]; then tok=1; fi
    fi
    gh_verdict && [ "$ghst" = ok ] && [ -n "$want" ] && [ "$ghlast" != "$want" ] && srv="gh api user answers as $ghlast, not as $want"
  else
    rm -rf "$pd" "$pf"
    tmux_gh_msg="tmux on $BOX refused a probe session ($(printf '%s' "$perr" | tail -n1 | cut -c1-120)), so it would refuse a CLI worker's too"
    return 1
  fi
  rm -rf "$pd" "$pf"
  [ -n "$srv$tok" ] || return 0
  tmux_gh_release
  if [ -n "$tok" ]; then
    # A credential that fails there too may be that token's: the next run says, once it is gone.
    tmux_gh_msg="new tmux sessions on $BOX get $ghenv (ludics#588): \`fleet-worker.sh preflight $BOX\` prints the repair, which ends no worker"
    tmux_gh_repair=$(tmux_tok_repair "$held")
  elif [ "$had" = 1 ]; then
    tmux_gh_msg="the running tmux server on $BOX gives a new session a GitHub credential that does not work ($srv): a CLI worker started now would inherit it; $(tmux_restart_advice "$(tm list-sessions -F '#{session_name}' 2>/dev/null)")"
  else
    tmux_gh_msg="a tmux server started from this session on $BOX gives a new session a GitHub credential that does not work ($srv), though this session's own passes: its default shell's startup files change it (grep -Hnos GH_TOKEN ~/.zshenv ~/.bashrc ~/.config/fleet/env.sh lists the lines without their values)"
  fi
  return 1
}
"""


def ghprobe(bound: str) -> str:
    """The GitHub probe's far side, its bound first (the shell's ``printf 'gh_bound=%q\\n'``)."""
    return f"gh_bound={shlex.quote(bound)}\n" + GHPROBE


# scripts/py's interpreter order, held here as data so a unit test can pin it against scripts/py's
# own text (test_fleetworker_workers): the built-in candidates, then under Git Bash / MSYS / Cygwin
# the launcher `py` with each of these arguments.
PY_CANDIDATES = (
    "/opt/homebrew/bin/python3",
    "/usr/local/bin/python3",
    "python3.13",
    "python3.12",
    "python3",
    "python",
    "${HOME:-/nonexistent}/.local/bin/python3.12",
)
PY_LAUNCHER_ARGS = ("-3.12", "-3")

# The first Python >= 3.12 in scripts/py's order, or in LUDICS_PY_CANDIDATES (one per line, which
# replaces the order, the launcher included) as the box's environment sets it. A non-interactive
# ssh session on a Mac often has no /opt/homebrew on PATH, and its bare python3 is Xcode's 3.9.
# Prints the interpreter and returns 0 -- for the launcher, the interpreter it chose (its
# sys.executable, as a POSIX path where cygpath can say one), since a caller runs "$py" as one
# word; or prints what each candidate was, in scripts/py's words, and returns 1. The probe is
# scripts/py's own, which parses on any Python down to 2.x and prints the version it ran under.
FLEET_PYTHON = (
    r"""# fleet_py_try <command> [<arg>]: scripts/py's try, noting a miss in fleet_py_tried.
fleet_py_try() {
  local cmd="$1" arg="${2:-}" label where v rc exe
  label="$cmd${arg:+ $arg}"
  case "$cmd" in
    */*) if [ ! -f "$cmd" ] || [ ! -x "$cmd" ]; then fleet_py_tried="$fleet_py_tried, $label: absent"; return 1; fi
         where="$cmd" ;;
    *) where=$(command -v "$cmd" 2>/dev/null) || { fleet_py_tried="$fleet_py_tried, $label: not on PATH"; return 1; } ;;
  esac
  local probe='import sys; sys.stdout.write("%d.%d.%d\n" % tuple(sys.version_info[:3])); sys.exit(0 if sys.version_info >= (3, 12) else 1)'
  if [ -n "$arg" ]; then v=$("$cmd" "$arg" -c "$probe" </dev/null 2>/dev/null); else v=$("$cmd" -c "$probe" </dev/null 2>/dev/null); fi
  rc=$?
  v=$(printf '%s' "$v" | tr -d '\r' | head -n 1)
  if [ "$rc" -eq 0 ] && [ -n "$v" ]; then
    if [ -z "$arg" ]; then printf '%s' "$cmd"; return 0; fi
    exe=$("$cmd" "$arg" -c 'import sys; sys.stdout.write(sys.executable)' </dev/null 2>/dev/null | tr -d '\r')
    if [ -n "$exe" ]; then
      if command -v cygpath >/dev/null 2>&1; then exe=$(cygpath -u "$exe"); fi
      printf '%s' "$exe"; return 0
    fi
    fleet_py_tried="$fleet_py_tried, $label ($where): Python $v, with no sys.executable"; return 1
  fi
  if [ -n "$v" ]; then fleet_py_tried="$fleet_py_tried, $label ($where): Python $v, older than 3.12"
  else fleet_py_tried="$fleet_py_tried, $label ($where): did not run as Python (exit $rc)"; fi
  return 1
}
fleet_python() {
  local c candidates
  fleet_py_tried=""
  if [ -n "${LUDICS_PY_CANDIDATES+set}" ]; then candidates=$LUDICS_PY_CANDIDATES
  else candidates="""
    + '"'
    + "\n".join(PY_CANDIDATES)
    + '"'
    + r"""; fi
  while IFS= read -r c; do
    [ -n "$c" ] || continue
    fleet_py_try "$c" && return 0
  done <<FLEET_PYTHON_CANDIDATES
$candidates
FLEET_PYTHON_CANDIDATES
  if [ -z "${LUDICS_PY_CANDIDATES+set}" ]; then
    case "$(uname -s 2>/dev/null)" in
      MINGW* | MSYS* | CYGWIN*) { """
    + " || ".join(f"fleet_py_try py {a}" for a in PY_LAUNCHER_ARGS)
    + r"""; } && return 0 ;;
    esac
  fi
  printf 'tried %s' "${fleet_py_tried#, }"
  return 1
}
"""
)


# sshlog's two readings of ssh's last message on the box, whose served checkout may be older than
# sshlog.py. ssh_refused (THE RECOGNISED FORM there): given ssh's exit and all it said, prints ssh's
# refusal of the name, or returns 1. ssh_denied (THE CREDENTIAL REFUSALS there): given all ssh said,
# prints its refusal of a credential, or returns 1.
SSH_REFUSED = (
    r"""ssh_last() { printf '%s\n' "$1" | tr -d '\r' | grep '[^[:space:]]' | tail -n 1; }
ssh_refused() {
  local last
  [ "$1" -eq 255 ] || return 1
  last=$(ssh_last "$2")
  case "$last" in
"""
    + "".join(f"    'ssh: Could not resolve hostname '*{shlex.quote(f': {why}')}) ;;\n" for why in PERMANENT)
    + r"""    *) return 1 ;;
  esac
  printf '%s' "${last#ssh: }"
}
ssh_denied() {
  local last
  last=$(ssh_last "$1")
  case "$last" in
"""
    + "".join(f"    {'*'.join(map(shlex.quote, form.split('*')))}) ;;\n" for form in CREDENTIAL_REFUSALS)
    + r"""    *) return 1 ;;
  esac
  printf '%s' "$last"
}
"""
)


# Whether the box's Codex login still works (preflight.py's CODEX FOR THE LOCAL REVIEW has the evidence and
# the boundary). Argument: the seconds it may take. Prints one word: ok, limited (the account may not run
# now), none (no ChatGPT login to ask about), ended, or unknown. Nothing codex said is printed.
CODEX_ASK = r"""import json, os, signal, subprocess, sys, threading, time

end = time.monotonic() + float(sys.argv[1])


def talk(args, send, close, seconds, read):
    # The first word `read` makes of a JSON line `codex <args>` prints, "" at its end or the bound.
    p = subprocess.Popen(["codex", *args], cwd="/", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, errors="replace", start_new_session=True)

    def stop(how):
        try:
            os.killpg(p.pid, how)
        except OSError:
            pass

    # TERM first: a codex killed while it stores a renewed token would lose the login this asks about.
    timers = [threading.Timer(max(0.1, seconds), stop, [signal.SIGTERM]),
              threading.Timer(max(0.1, seconds) + 3, stop, [signal.SIGKILL])]
    for timer in timers:
        timer.daemon = True
        timer.start()
    try:
        p.stdin.write(send)
        p.stdin.flush()
        if close:
            p.stdin.close()
        for line in p.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            word = read(message) if isinstance(message, dict) else ""
            if word:
                return word
        return ""
    except OSError:
        return ""
    finally:
        try:
            p.stdin.close()  # the app server's own signal to end
        except OSError:
            pass
        try:
            p.wait(3)
        except subprocess.TimeoutExpired:
            stop(signal.SIGTERM)
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                pass
        stop(signal.SIGKILL)
        for timer in timers:
            timer.cancel()


def limits(message):
    if message.get("id") != 1:
        return ""
    result, error = message.get("result"), message.get("error")
    if isinstance(result, dict):
        return "limited" if result.get("ordinaryUsageAllowed") is False else "ok"
    said = str(error.get("message")) if isinstance(error, dict) else ""
    if "401 Unauthorized" in said:
        return "refused"
    return "none" if "authentication required" in said else "unknown"


def turn(message):
    if message.get("type") == "turn.completed":
        return "ok"
    if message.get("type") != "turn.failed":
        return ""
    error = message.get("error")
    said = str(error.get("message")) if isinstance(error, dict) else ""
    return "ended" if "access token could not be refreshed" in said or "sign in again" in said else "unknown"


asks = [{"id": 0, "method": "initialize", "params": {"clientInfo": {"name": "fleet-preflight", "version": "0"}}},
        {"method": "initialized"}, {"id": 1, "method": "account/rateLimits/read", "params": None}]
try:
    word = talk(["app-server"], "".join(json.dumps(ask) + "\n" for ask in asks), False, (end - time.monotonic()) / 2, limits)
    if word == "refused":
        word = talk(["exec", "--json", "--ephemeral", "--skip-git-repo-check", "-C", "/", "-c", "model_reasoning_effort=low", "-"],
                    "Reply with the single word ok.", True, end - time.monotonic(), turn)
except OSError:
    word = ""
print(word or "unknown")
"""

# What the word means, for a box. CODEX_ENDED is also the driver's attention (wavedrive.py's THE CODEX LOGIN).
CODEX_ENDED = ("CODEX LOGIN ENDED on {box}: the local review of every worker there fails until someone renews the login on"
               " that box with `codex login`, or over ssh with `codex login --device-auth`")
# THE CODEX LINE: the last line of every preflight that passes, ``PREFLIGHT CODEX <word>: <text>``, where the word is
# CODEX_ASK's, missing (no codex on PATH) or unasked. `launch` reads the word there and nowhere else: the OK line
# before it quotes file names and other tools' answers, and nothing quoted comes after.
# 45 s bounds the 30 s of CODEX_ASK with its two stops.
CODEX_LINE = "PREFLIGHT CODEX "
CODEX_WORDS = ("ok", "ended", "limited", "none", "missing", "unknown", "unasked")
CODEX_LOGIN = (
    "codex_ask=" + shlex.quote(CODEX_ASK) + r"""
codex_line() {
  local word=unasked text="codex was not asked about its login"
  if [ "$1" = ask ]; then
    if tmux_run command -v codex >/dev/null 2>&1; then word=$(tmux_run bounded 45 "$2" -c "$codex_ask" 30 | tail -n1); else word=missing; fi
    case "$word" in
      ok) text="codex on $BOX answers for its login" ;;
      ended) text=""" + '"' + CODEX_ENDED.format(box="$BOX").replace("`", "\\`") + '"' + r""" ;;
      limited) text="no local review: codex on $BOX is over its usage limit" ;;
      none) text="no local review: codex on $BOX has no ChatGPT login to ask about" ;;
      missing) text="no local review: no codex on PATH on $BOX" ;;
      *) word=unknown; text="codex on $BOX did not say whether its login works for the local review" ;;
    esac
  fi
  printf '%s\n' """ + '"' + CODEX_LINE + r"""$word: $text"
}
"""
)

# Far-side skill-freshness preflight (ludics-lite#3), after FRESHNESS, ghprobe and FLEET_PYTHON.
# Args: PREFLIGHT_ARGS, then the CLI args. Exit 0 with a
# PREFLIGHT OK line and THE CODEX LINE after it, 1 with the refusal. `launch` runs it on the box before every worker, so the
# per-launch refusal the skill promises is enforced here rather than remembered.
PREFLIGHT_ARGS = NamedArgs("preflight", "codex probe probe_timeout fetch_timeout cross cross_timeout gh_timeout", rest=True)
PREFLIGHT = SSH_REFUSED + CODEX_LOGIN + PREFLIGHT_ARGS.take + r"""# "$@" is now the CLI args the worker will run with (launch's `-- <args>`; ludics#539).
refuse=""
note() { refuse="$refuse; $*"; }
# One preflight per box at a time: a parallel group launched together would otherwise race
# `git fetch`/`merge` in the same checkout and refuse on git's own lock files. Idempotent, so
# waiting for the other preflight is the right thing; the bound covers a hung live probe.
checkout_lock "$(preflight_lock_wait "$fetch_timeout" "$probe_timeout" "$gh_timeout" "$cross_timeout" "$cross")" "PREFLIGHT REFUSED $BOX"; lrc=$?
if [ "$lrc" -eq 2 ]; then echo "PREFLIGHT REFUSED $BOX: no skills checkout at $repo"; exit 1; fi
[ "$lrc" -eq 0 ] || exit 1
skills_freshness "$fetch_timeout"
if [ $? -eq 2 ]; then echo "PREFLIGHT REFUSED $BOX: no skills checkout at $repo"; exit 1; fi
# Every skill the checkout declares must be one of the symlinks the README installs, into ITS OWN
# directory of THIS checkout - compared as resolved paths, so neither a link through `..` nor two
# links swapped within the checkout can pass. Deriving this set from SKILL.md keeps a new skill
# from falling outside preflight while the README's top-level install glob starts serving it.
# Only a skill in `worker_skills` must have its link: a brief names issue-wave's scripts by that path,
# and a worker's CLI discovers `cli_skills`. Any other skill's link may be missing, so that landing one
# stops no launch on a box where nobody has rerun the README's loop, but a link that is there is held.
# Names are compared whole: a skill's name may hold a blank.
cli_skills=(ship-pr wait-and-proceed after-merge)
worker_skills=(issue-wave "${cli_skills[@]}")
worker_needs() { local w; for w in "${worker_skills[@]}"; do [ "$w" != "$1" ] || return 0; done; return 1; }
canon=$(cd "$repo" && pwd -P)
resolved() { [ -L "$1" ] && (cd -P "$1" 2>/dev/null && pwd -P); }
for skill_dir in "$repo"/*; do
  [ -f "$skill_dir/SKILL.md" ] || continue
  s=${skill_dir##*/}
  worker_needs "$s" || [ -e "$HOME/.claude/skills/$s" ] || [ -L "$HOME/.claude/skills/$s" ] || continue
  t=$(resolved "$HOME/.claude/skills/$s")
  [ "$t" = "$canon/$s" ] || note "~/.claude/skills/$s -> ${t:-missing/not a link} (not $repo/$s)"
done
# Establish the worker's environment before checking which CLIs it can run.
tmux_ok=""
case "$codex" in
  native|native-claude|native-gemini) ;;
  *) if ! command -v tmux >/dev/null 2>&1; then note "no tmux"
     elif ! tmux_env_check; then note "$tmux_env_msg"
     else tmux_ok=1; fi ;;
esac
if [ "$codex" = 1 ] || [ "$codex" = native ]; then
  for s in "${cli_skills[@]}"; do
    t=$(resolved "$HOME/.codex/skills/$s")
    [ "$t" = "$canon/$s" ] || note "~/.codex/skills/$s -> ${t:-missing/not a link} (README's Codex loop not run)"
  done
  if [ "$codex" = 1 ] && [ -n "$tmux_ok" ]; then
    tmux_run command -v codex >/dev/null 2>&1 || note "no codex on PATH"
    tmux_run codex login status >/dev/null 2>&1 || note "codex not logged in"
    # A status read is not a proof either way; only a live headless turn is, and that turn runs
    # below, in tmux, once the tmux checks have passed.
  fi
elif [ "$codex" = gemini ] || [ "$codex" = native-gemini ]; then
  for s in "${cli_skills[@]}"; do
    t=$(resolved "$HOME/.gemini/config/skills/$s")
    [ "$t" = "$canon/$s" ] || note "~/.gemini/config/skills/$s -> ${t:-missing/not a link} (README's Antigravity loop not run)"
  done
  if [ "$codex" = gemini ] && [ -n "$tmux_ok" ]; then
    # agy keeps an SSH session's token in a file of its own, apart from the desktop keyring's, so a
    # desktop sign-in does not reach a worker started over ssh (minix, 2026-11-21: "not logged in and
    # no controlling terminal"): only the live turn below, in a tmux session, proves it can run.
    [ "$probe" = 1 ] || tmux_run command -v agy >/dev/null 2>&1 || note "no agy on PATH"
  fi
elif [ "$codex" = 0 ] && [ -n "$tmux_ok" ]; then
  tmux_run command -v claude >/dev/null 2>&1 || note "no claude on PATH"
  # `claude auth status` reports loggedIn:true over an expired, unrefreshable OAuth session
  # (observed 2026-09-02 on minix); only a live turn proves the CLI can run headless here. The
  # turn runs in the worker's own mode, the stream-json channel (ludics-lite#259): a CLI that
  # predates those flags is refused here, not discovered as a worker that died at launch. One
  # input line and then EOF: the CLI answers it and exits.
  if [ "$probe" = 1 ] && tmux_run command -v claude >/dev/null 2>&1; then
    prompt=$(mktemp "${TMPDIR:-/tmp}/fw-prompt.XXXXXX")
    printf '%s\n' '{"type":"user","message":{"role":"user","content":"Reply with the single word ok."}}' > "$prompt"
    out=$(cd / && tmux_run bounded --stdin "$prompt" "$probe_timeout" claude -p --model haiku --input-format stream-json --output-format stream-json --verbose --replay-user-messages --no-session-persistence); prc=$?
    rm -f "$prompt"
    if [ "$prc" -eq 124 ]; then note "claude headless probe timed out after ${probe_timeout}s"
    elif ! printf '%s' "$out" | grep -q '"is_error":false'; then
      why=$(printf '%s' "$out" | grep -o '"result":"[^"]*"' | head -n1 | cut -c1-120)
      note "claude cannot run headless: ${why:-$(printf '%s\n' "$out" | head -n1 | cut -c1-120)}"
    fi
  fi
fi
# The Codex CLI worker's live probe (ludics#539): a headless turn in a throwaway session of the
# tmux server the worker would start in, with the args it will run with, because that session's
# shell is the one that resolves `codex`. On 2026-10-03 a tmux session's non-login zsh read only
# .zshenv, put /opt/homebrew/bin first and ran a stale Homebrew codex that refused the wave's
# model, while this shell's probe, with no -m, passed. codex_seen names the binary and version
# that session resolved, on the OK line; a different one on this shell's PATH is said there too.
# A gemini worker's probe is the same, through agy: its turn's `result` must say SUCCESS. It runs
# in the probe's own directory, not /, where agy would take the whole filesystem as its workspace.
codex_seen=""
case "$codex" in 1) pcli=codex ;; gemini) pcli=agy ;; *) pcli="" ;; esac
if [ -n "$pcli" ] && [ "$probe" = 1 ] && [ -n "$tmux_ok" ] && { [ "$pcli" = agy ] || tmux_run command -v "$pcli" >/dev/null 2>&1; }; then
  cpd=$(mktemp -d "${TMPDIR:-/tmp}/fw-codexprobe.XXXXXX"); cps="fw-codexprobe-$$"
  printf 'Reply with the single word ok.' > "$cpd/prompt"
  {
    printf 'cd %q || { echo 97 > %q; exit 97; }\n' "$cpd" "$cpd/rc"
    printf 'command -v %s > %q 2>/dev/null\n' "$pcli" "$cpd/path"
    printf '%s --version < /dev/null > %q 2>&1\n' "$pcli" "$cpd/version"
    if [ "$pcli" = codex ]; then
      printf 'codex exec --json --ephemeral --skip-git-repo-check -C /'
      for a in "$@"; do printf ' %q' "$a"; done
      printf ' - < %q > %q 2>&1\n' "$cpd/prompt" "$cpd/out"
    else
      jq -Rsc '{event: "user", message: {content: .}}' < "$cpd/prompt" > "$cpd/prompt.jsonl"
      printf 'agy --input-format stream-json --output-format stream-json --dangerously-skip-permissions'
      for a in "$@"; do printf ' %q' "$a"; done
      printf ' < %q > %q 2> %q\n' "$cpd/prompt.jsonl" "$cpd/out" "$cpd/err"
    fi
    printf 'echo $? > %q\n' "$cpd/rc"
  } > "$cpd/run.sh"
  if perr=$(tm_new -d -s "$cps" "bash $(printf '%q' "$cpd/run.sh")" 2>&1); then
    waited=0
    while [ ! -e "$cpd/rc" ] && [ "$waited" -lt $((probe_timeout * 10)) ] && tm has-session -t "=$cps" 2>/dev/null; do
      sleep 0.1; waited=$((waited + 1))
    done
    tm kill-session -t "=$cps" 2>/dev/null   # a probe past its bound; a finished one has gone itself
    cpath=$(head -n1 "$cpd/path" 2>/dev/null); cver=$(head -n1 "$cpd/version" 2>/dev/null | cut -c1-60)
    codex_seen="$pcli in a tmux session: ${cpath:-not on its PATH}${cver:+ ($cver)}"
    spath=$(command -v "$pcli")
    [ -z "$cpath" ] || [ "$cpath" = "$spath" ] || codex_seen="$codex_seen; this shell's is ${spath:-not on its PATH}"
    # codex: a turn.completed in the output; agy: the stream's last result SUCCESS, and exit 0.
    if [ "$pcli" = codex ]; then grep -q '"type":"turn.completed"' "$cpd/out" 2>/dev/null; passed=$?
    else
      [ "$(cat "$cpd/rc" 2>/dev/null)" = 0 ] &&
        [ "$(jq -Rrn '[inputs | fromjson? | select(type == "object" and .event == "result")] | last | .result.status // ""' "$cpd/out" 2>/dev/null)" = SUCCESS ]
      passed=$?
    fi
    if [ ! -e "$cpd/rc" ]; then
      note "$pcli headless probe in a tmux session timed out after ${probe_timeout}s ($codex_seen)"
    elif [ -z "$cpath" ]; then
      note "no $pcli on the PATH of a tmux session on $BOX, where a CLI worker would start ($codex_seen)"
    elif [ "$passed" != 0 ]; then
      why=$(cat "$cpd/out" "$cpd/err" 2>/dev/null | grep -oE '"(message|error)": ?"[^"]*"' | head -n1 | cut -c1-120)
      note "$pcli cannot run headless in a tmux session${1:+ with $*}: ${why:-$(head -n1 "$cpd/out" 2>/dev/null | cut -c1-120)} ($codex_seen)"
    fi
  else
    note "tmux on $BOX refused the $pcli probe session ($(printf '%s' "$perr" | tail -n1 | cut -c1-120)), so it would refuse a CLI worker's too"
  fi
  rm -rf "$cpd"
fi
command -v jq >/dev/null 2>&1 || note "no jq"
# Every correctness batch on this box runs under `execution slot`, whose N-holder lock is a real
# flock (ludics-lite#160), and since ludics-lite#403 fleet-worker.sh runs it -- and every verb but
# the slot probe -- under scripts/py: the first Python >= 3.12 in its order. So the probe is that
# order (fleet_python, LUDICS_PY_CANDIDATES honoured as there), never a bare python3: a
# non-interactive ssh session on a Mac often has no /opt/homebrew on PATH, and its python3 is
# Xcode's 3.9, which imports fcntl and runs none of it.
if py=$(fleet_python); then
  "$py" -c 'import fcntl' </dev/null >/dev/null 2>&1 || note "$py, the Python >= 3.12 scripts/py would run here, cannot import fcntl (execution slot's run-time lock)"
else
  note "no Python >= 3.12 in scripts/py's order on $BOX ($py): fleet-worker.sh runs under it here, execution slot's run-time lock included -- install one (Homebrew python, the distro python3.12, or uv python install 3.12), or name it in LUDICS_PY_CANDIDATES"
fi
sleep_guard=""
if command -v "${FLEET_SYSTEMD_INHIBIT:-systemd-inhibit}" >/dev/null 2>&1 \
  && ! pkcheck --action-id org.freedesktop.login1.inhibit-block-sleep --process $$ >/dev/null 2>&1; then
  sleep_guard="no polkit grant for the sleep guard (runs unguarded; see issue-wave/references/executions.md#the-os-level-sleep-guard)"
fi
# Cross-box reach (ludics-lite#57): a worker's brief may drive a fleet sibling over ssh for a
# one-off leg, and on 2026-09-04 the first such leg found no credential mid-task. A refused
# credential (ssh_denied: no key it takes, an unverifiable host key) refuses here; a sibling that does not
# answer at all is asleep or off the network, which the wake path owns, so it is noted on the OK
# line rather than refused - a worker whose task has no leg there must still launch. A sibling whose
# name ssh refuses is noted apart (ludics#2137): no wake mends a name.
cross_down=""; cross_unnamed=""
if [ -n "$cross" ] && ! command -v ssh >/dev/null 2>&1; then
  note "no ssh client on $BOX for the cross-box legs (ludics-lite#57)"; cross=""
fi
for sibling in $cross; do
  # Under `bounded`, which gives the probe /dev/null as stdin (the far-side program arrives on
  # stdin through `bash -s`, and an ssh that inherited it would read the rest of this script as
  # its own input, ending it early with status 0 - Codex P1 on #67; `-n` says the same thing to
  # ssh itself) and a whole-process deadline: ConnectTimeout bounds the handshake only, not a
  # login shell that never returns, and this loop holds the preflight lock.
  err=$(bounded "$cross_timeout" ssh -n -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new -o """ + LEVEL + r""" "$sibling" exit 0); crc=$?
  [ "$crc" -eq 0 ] && continue
  if [ "$crc" -eq 124 ]; then cross_down="$cross_down $sibling(no answer in ${cross_timeout}s)"; continue; fi
  if said=$(ssh_refused "$crc" "$err"); then cross_unnamed="$cross_unnamed $sibling(ssh: $said)"; continue; fi
  if said=$(ssh_denied "$err"); then
    # A changed host key may be another machine answering, so its advice puts the check before the repair.
    case "$said" in
      'Host key verification failed.') advice="compare the host key $sibling presents with the one read on that box itself, and only if they match correct its known_hosts entry on $BOX" ;;
      *) advice="provision the key" ;;
    esac
    note "no non-interactive ssh to $sibling from $BOX: $(printf '%s' "$said" | cut -c1-100) ($advice, ludics-lite#57)"
  else cross_down="$cross_down $sibling"; fi
done
# GitHub credential (ludics-lite#360): a worker on this box pushes and opens its PR with this
# box's `gh` (git's credential helper here too), and on 2026-09-23 a dead keyring token surfaced
# an hour into a worker's task, and another worker routed around it with a copied token. Since
# 2026-09-24 every box uses one PAT, distributed as ~/.config/fleet/gh-token.sh (per-box keyring
# logins revoked each other: GitHub keeps 10 OAuth tokens per user and app). Until ludics-lite#567
# env.sh sourced that file, so every process a session started saw the PAT as GH_TOKEN (dune
# recorded it in its build trace, ahrefs/ocannl#1280); now gh stores it (`gh auth login
# --with-token --insecure-storage`, a 0600 hosts.yml) and the session exports none. So the
# preflight makes the call a worker makes, `gh api user`, from the same kind of session: this
# script runs as a non-interactive `ssh <box> bash -s` (or a local child on the anchor), which is
# NOT the box's desktop console. On 2026-09-24 minix's `gh auth status` was reported green at the
# desktop while its token answered HTTP 401 over non-interactive ssh, and rog's gh 2.46 exited 0
# from `auth status` over "The token in keyring is invalid", so neither a console nor a status
# read is the proof. Classification is a fail-closed allowlist: a login on stdout with exit 0 passes; a
# call with no answer in time, gh's "error connecting to" (DNS, TCP, TLS) or an HTTP 5xx means
# GitHub did not answer, which is noted on the OK line like a sleeping sibling (git fetch above
# already refuses a box that cannot reach GitHub at all); everything else - a 401, gh's "gh auth
# login" hint, any output this list does not name - refuses with the user-side repair.
# The push path and the tmux server too (ludics-lite#374; ghprobe_fn above): git's credential for
# github.com is asked for as a push asks and tried against GitHub, and for a CLI worker the probe
# runs again as a session of the tmux server the worker would start in (the running one, or one
# started from this shell) - only once it passed here, so a failure there is tmux's to repair.
# Boundary: it proves what `gh api --hostname github.com user` answers, and that git gets a
# credential for https://github.com (outside any repository) that GitHub accepts, in this session,
# the session a native worker, a leg and a NEW tmux server get, and in a new session of the running
# tmux server a CLI worker would start in. It does not read what a worker's own tool shell re-sources on top of that, a
# repository's own credential config, a remote over ssh (a box pushing only over ssh is refused
# for a missing helper it does not need), or a token /user does not accept (an app installation
# token; the fleet pushes as the user).
gh_down=""
# The fleet's PAT file (2026-09-24), checked whatever `gh api user` answers, since a live token
# that is not the file's is a per-box credential again: it must be a regular file this user owns,
# mode 0600/0400 (`ls -lnd` reads that alike on GNU and BSD), and the token gh uses must be the
# one it exports (sourced in a subshell only once it passed; no value is printed). One state
# passes: the session exports no token and gh's stored one is the file's. Each repair replaces the
# file with a fresh regular one, stores its token in gh (on stdin, with both variables unset: gh
# refuses to log in while one is set), or names the startup line to fix.
# THE TOKEN IN THE ENVIRONMENT (#588). A session that exports the file's token hands it to every
# process it starts (ludics-lite#567), so it refuses, for a native worker's launch as for a CLI
# one's; tmux_gh_check refuses a tmux server that gives it to a worker. Boundary:
#   - read: GH_TOKEN and GITHUB_TOKEN, exported and nonempty, in the environment this script runs in and in the
#     tmux probe session. No other variable, process or running worker is looked at, and a probe
#     that gave no answer refuses nothing here.
#   - a caller that sets one for one call on purpose (`GH_TOKEN=... fleet-worker.sh preflight ...`)
#     is refused where that box is this one: the script cannot tell it from an export. Drop it from
#     the call, since gh's stored login is what a worker uses. It does not cross ssh to another box.
#     `unstick`, which has no preflight, refuses it only where the resumed worker's session gets it.
#   - a box with no gh-token.sh, a CI runner say, is not a fleet box: a token its session exports may
#     be its one credential, and passes as any that `gh api user` accepts, in the session and in the
#     tmux server alike. Where the session exports none, a server that gives one is still refused.
#   - each refusal opens with a sentence that names this preflight, so what a driver relays of a refused
#     launch leads to the repair. The refusals share one line, so an earlier one can push that sentence
#     out: the driver then relays the earlier one, and this one at the next try.
# Boundary: gh's stored token is read with `gh auth token -h github.com`, gh's own answer to
# which token it would use with no variable set (hosts.yml or keyring alike), and compared with
# the file's; `gh api user` below then proves it live. A token other than the file's, an absent
# one, or a `gh auth token` that fails or does not answer in the bound refuses alike.
# Mode boundary: allow only 0600/0400 with no marker or BSD's optional @ (extended attributes).
# A + marks an ACL, which may grant others read access despite those mode bits, and refuses.
# BSD displays @ ahead of + when both exist, so @ also requires an identical `ls -lnde`
# listing: -e adds ACL entries. Extra output, changed metadata or an unreadable ACL refuses;
# no ACL grant syntax or xattr payload is interpreted.
# Recovery: a replacement may inherit a directory ACL; clear only the replacement file's ACL
# after replacing it, then rerun. Nothing here changes directory ACLs or sources a refused file.
tokf="$HOME/.config/fleet/gh-token.sh"; tokbad=""; qbox=$(printf '%q' "$BOX")
storecmd="(. ~/.config/fleet/gh-token.sh; printenv GH_TOKEN) | env -u GH_TOKEN -u GITHUB_TOKEN gh auth login -h github.com --with-token --insecure-storage"
case "$BOX_IS_LOCAL" in 1) tokcopy="replace it here with a regular 0600 file holding the fleet PAT (export GH_TOKEN=ghp_...)"; storecmd="in a terminal on this box: $storecmd" ;;
  *) tokcopy="replace it from the anchor: ssh $qbox 'f=~/.config/fleet/gh-token.sh; umask 077; cat > \"\$f.new\" && chmod 600 \"\$f.new\" && mv \"\$f.new\" \"\$f\"' < ~/.config/fleet/gh-token.sh"
     storecmd="ssh $qbox '$storecmd'" ;; esac
if [ -e "$tokf" ] || [ -L "$tokf" ]; then
  tokbad=1; tokacl=""; tokwhy="the PAT in it may be readable by others"; tls=$(ls -lnd "$tokf" 2>/dev/null)
  case "$tls" in "-rw------- "*|"-r-------- "*|"-rw-------@ "*|"-r--------@ "*) [ "$(printf '%s' "$tls" | awk '{print $3}')" != "$(id -u)" ] || tokbad="" ;; esac
  case "${tls%% *}" in
    *+) tokacl=1; tokwhy="an ACL may make the PAT in it readable by others" ;;
    *@) if [ -z "$tokbad" ]; then
      if ! tacl=$(ls -lnde "$tokf" 2>/dev/null); then
        tokbad=1; tokacl=1; tokwhy="the file's ACL could not be checked"
      elif [ "$tacl" != "$tls" ]; then
        tokbad=1; tokacl=1; tokwhy="an ACL or changed metadata may make the PAT in it readable by others"
      fi
    fi ;;
  esac
  if [ -n "$tokbad" ]; then
    # mv replaces only a regular file: onto a directory, or a symlink to one, it moves the new
    # file INTO it. So any path that is not a plain regular file is moved aside first (never
    # deleted: nothing here says its contents are disposable).
    # The operator reads this on the anchor, so a remote box's move runs over ssh as its copy does.
    tokmv="mv ~/.config/fleet/gh-token.sh ~/.config/fleet/gh-token.sh.aside"; [ "$BOX_IS_LOCAL" = 1 ] || tokmv="ssh $qbox '$tokmv'"
    tokfix=$tokcopy; [ -f "$tokf" ] && [ ! -L "$tokf" ] || tokfix="move the path aside first ($tokmv; a symlink moves as the link), then $tokcopy"
    [ -z "$tokacl" ] || tokfix="$tokfix; if the replacement inherits an ACL, remove the replacement file's ACL on $BOX (macOS: chmod -N ~/.config/fleet/gh-token.sh; Linux: setfacl -b ~/.config/fleet/gh-token.sh), then rerun"
    note "~/.config/fleet/gh-token.sh on $BOX is not a regular mode-0600 file this user owns ($(printf '%s' "$tls" | awk '{print $1, "uid", $3}')): $tokwhy -- repair: $tokfix"
  else
    # An empty variable is no token to gh: it falls back to the next, GH_TOKEN then GITHUB_TOKEN
    # then its stored login. And an assignment without `export` never reaches gh, so the file's
    # token is read through the environment (printenv), not as a shell variable.
    ftok=$(unset GH_TOKEN; . "$tokf" >/dev/null 2>&1; printenv GH_TOKEN)
    tokenv=$(echo $(tok_names)); envv=${tokenv%% *}   # gh reads the first
    # The anchor's preflight is a child of the invoking shell, which rereads no startup file:
    # there an export is as likely a shell that predates the file's rotation, or this one call's.
    case "$BOX_IS_LOCAL" in
      1) tokdrop="unset $tokenv (or open a new shell) and rerun, and restart a Claude or Codex session that was started with it; if a new shell still exports one, a startup line sets it ($tok_grep ~/.zshrc ~/.zprofile ~/.zshenv ~/.bashrc ~/.profile ~/.bash_profile ~/.config/fleet/env.sh lists the lines without their values)" ;;
      *) tokdrop="remove that line (ssh $qbox '$tok_grep ~/.zshenv ~/.bashrc ~/.profile ~/.bash_profile ~/.config/fleet/env.sh' lists the lines without their values) and rerun, which names the command for a tmux server that holds it too" ;;
    esac
    # Compared inside the bounded call, whose output reaches a file: only the verdict leaves it,
    # as git_cred keeps git's credential in a variable. gh prints the token to stdout alone.
    gh_stored() { local t; t=$(env -u GH_TOKEN -u GITHUB_TOKEN GH_PROMPT_DISABLED=1 gh auth token -h github.com 2>/dev/null) || t=""
      if [ -z "$t" ]; then echo none; elif [ "$t" = "$ftok" ]; then echo same; else echo other; fi; }
    if [ -z "$ftok" ]; then
      tokbad=1; note "~/.config/fleet/gh-token.sh on $BOX exports no GH_TOKEN -- repair: $tokcopy"
    elif [ -n "$envv" ] && [ "${!envv}" = "$ftok" ]; then
      # Dropping the export leaves gh its stored login alone, so that is stored first.
      [ "$(bounded "$gh_timeout" gh_stored)" = same ] || tokdrop="store the fleet PAT in gh ($storecmd), then $tokdrop"
      [ "$BOX_IS_LOCAL" = 1 ] || tokdrop="a line of its shell startup sets it: $tokdrop"
      note "this session on $BOX exports the fleet PAT as ${tokenv/ / and } (ludics#588): \`fleet-worker.sh preflight $BOX\` prints the repair -- repair: $tokdrop"
    elif [ -n "$envv" ]; then
      tokbad=1
      case "$BOX_IS_LOCAL" in
        1) note "this shell's $envv is not the token ~/.config/fleet/gh-token.sh exports -- repair: $tokdrop" ;;
        *) note "this session's $envv is not the token ~/.config/fleet/gh-token.sh exports on $BOX: a line of its shell startup sets it -- repair: $tokdrop" ;;
      esac
    elif command -v gh >/dev/null 2>&1; then
      stok=$(bounded "$gh_timeout" gh_stored) || stok=none
      if [ "$stok" != same ] && [ "$stok" != other ]; then
        tokbad=1; note "this session exports no GitHub token and gh on $BOX answers none stored (gh auth token -h github.com, bounded ${gh_timeout}s) -- repair: store the fleet PAT in gh: $storecmd"
      elif [ "$stok" = other ]; then
        tokbad=1; note "gh's stored token on $BOX is not the PAT in ~/.config/fleet/gh-token.sh (a per-box login) -- repair: store the fleet PAT in gh: $storecmd"
      fi
    fi
  fi
fi
gh_bound=$gh_timeout
case "$BOX_IS_LOCAL" in 1) setupgit="in a terminal on this box: gh auth setup-git" ;; *) setupgit="ssh $qbox 'gh auth setup-git'" ;; esac
gpf=$(mktemp "${TMPDIR:-/tmp}/fw-ghprobe.XXXXXX"); gpd=$(mktemp -d "${TMPDIR:-/tmp}/fw-ghprobe.XXXXXX")
gh_probe_write "$gpf"
gh_probe_here "$gpf" "$gpd"
gh_read "$gpd"; rm -rf "$gpd" "$gpf"
case "$ghst" in
  nogh) note "no gh on PATH in a non-interactive session on $BOX (a worker here cannot open its PR)" ;;
  down) gh_down=$ghlast ;;
  refused|none)
    # An exported token outranks the stored login, and `gh auth login` refuses while one is
    # set, so the stored-login repair applies only to a box without the fleet's token file.
    envtok=$(echo $(tok_names)); envtok=${envtok/ / and }
    if [ -n "$tokbad" ]; then repair="fix the token file first (above), then rerun the preflight"
    elif [ -e "$tokf" ]; then repair="the PAT in ~/.config/fleet/gh-token.sh is dead: $tokcopy; then store it in gh ($storecmd) and rerun, which names the repair of a tmux server that holds the old one"
    else
      case "$BOX_IS_LOCAL" in 1) repair="in a terminal on this box: gh auth login -h github.com -p https -w && gh auth setup-git" ;;
        *) repair="ssh -t $qbox 'gh auth login -h github.com -p https -w && gh auth setup-git'" ;; esac
      [ -z "$envtok" ] || repair="remove the $envtok this session exports (it outranks gh's stored login and blocks gh auth login) from $BOX's shell startup; for the stored login: $repair; then rerun, which names the repair of a tmux server that holds it too"
    fi
    note "GitHub credential refused in a non-interactive session on $BOX (gh api user: $ghlast); a green \`gh auth status\` at the box's desktop console does not prove the token a worker's ssh session reads -- repair: $repair" ;;
esac
case "$ghst:$gitst" in
  ok:ok|down:ok|nogh:*|refused:*|none:*) ;;
  *:down) gh_down="${gh_down:+$gh_down; }checking git's credential: $gitwhy" ;;
  *:rejected) note "GitHub rejects the credential git returns for https://github.com in a non-interactive session on $BOX ($gitwhy) though gh's own token passes, so a worker's push would fail -- repair: $setupgit (it makes gh git's helper for github.com)" ;;
  *:other) note "git's credential for https://github.com is another account's than gh's in a non-interactive session on $BOX ($gitwhy), so a worker would push as one account and open its PR as the other -- repair: $setupgit (it makes gh git's helper for github.com)" ;;
  *) note "git gets no GitHub credential in a non-interactive session on $BOX (git credential fill for https://github.com: $gitwhy), so a worker's push would fail -- repair: $setupgit" ;;
esac
# The tmux server, only once this session's probe proved both halves: a failure there is then the
# server's environment, or its default shell's startup.
if [ -n "$tmux_ok" ] && [ "$ghst" = ok ] && [ "$gitst" = ok ]; then
  tmux_gh_check "$ghlast" || note "$tmux_gh_msg${tmux_gh_repair:+ -- repair on $BOX: $tmux_gh_repair}"
  [ -z "$tmux_gh_down" ] || gh_down="${gh_down:+$gh_down; }in a tmux session: $tmux_gh_down"
fi
if [ -n "$refuse" ]; then
  printf '%s\n' "PREFLIGHT REFUSED $BOX: ${refuse#; }${other:+ (changes outside the served tree, ignored: $other)}"
  exit 1
fi
# The lock guards the checkout, and everything read from it is read. A `refresh` waits only its own fetch
# bound for it, so a codex that hangs must not hold it.
release_lock "$plock"; trap - EXIT
printf '%s\n' "PREFLIGHT OK $BOX skills=$(echo "$head" | cut -c1-9)${other:+ (changes outside the served tree, ignored: $other)}${cross_down:+ (cross-box unreachable, asleep or off the network:$cross_down)}${cross_unnamed:+ (cross-box unresolved, check the name, its ssh config entry and the name resolution on $BOX:$cross_unnamed)}${gh_down:+ (GitHub unreachable from $BOX: $gh_down)}${sleep_guard:+ ($sleep_guard)}${codex_seen:+ ($codex_seen)}"
case "$probe:$codex" in 1:0|1:gemini) codex_line ask "$py" ;; *) codex_line no ;; esac
"""


# Far-side refresh of a box's skills checkout alone (ludics-lite#362), after FRESHNESS: the
# freshness half of the preflight, for a box the fleet reaches for work without launching a worker
# there. Only `launch` and `preflight` ever fast-forwarded a checkout, so a box that only EXECUTES
# kept a stale one indefinitely (tuf-amd-linux sat at 0f7de3d, without `execution hold`, until a
# hand-run preflight). Args: the fetch bound, alone (the others empty) or with the rest of preflight_lock_wait's. Alone
# it also bounds the wait for the checkout's lock; with them the wait is a preflight's: a
# holder (a preflight, another refresh) may still fail, so a busy lock is waited out and the
# checkout then checked here, never read as refreshed by someone else (PR #379 review).
# Exit 0 current or fast-forwarded, 1 not refreshed (divergent, fetch failed, lock never free): the
# checkout is never reset.
REFRESH_ARGS = NamedArgs("refresh", "fetch_timeout probe_timeout gh_timeout cross_timeout siblings")
REFRESH = REFRESH_ARGS.take + r"""refuse=""
note() { refuse="$refuse; $*"; }
lock_wait=$fetch_timeout
[ -z "$probe_timeout" ] || lock_wait=$(preflight_lock_wait "$fetch_timeout" "$probe_timeout" "$gh_timeout" "$cross_timeout" "$siblings")
checkout_lock "$lock_wait" "REFRESH FAILED $BOX"; lrc=$?
if [ "$lrc" -eq 2 ]; then echo "REFRESH FAILED $BOX: no skills checkout at $repo"; exit 1; fi
[ "$lrc" -eq 0 ] || exit 1
skills_freshness "$fetch_timeout"
if [ $? -eq 2 ]; then echo "REFRESH FAILED $BOX: no skills checkout at $repo"; exit 1; fi
if [ -n "$refuse" ]; then
  printf '%s\n' "REFRESH FAILED $BOX: ${refuse#; } -- never reset; repair it by hand, then run fleet-worker.sh preflight $BOX"
  exit 1
fi
# THE GRAMMAR FLOOR (grammar.py, ludics#936): the config grammar this checkout reads, from its own
# file -- unversioned without one (a checkout from before the floor), unavailable when it names none.
grammar=unversioned
if [ -e "$repo/lib/ludics/grammar.py" ]; then
  grammar=$(sed -n 's/^VERSION = \([1-9][0-9]*\)$/\1/p' "$repo/lib/ludics/grammar.py" 2>/dev/null)
  case "$grammar" in ''|*[!0-9]*) grammar=unavailable ;; esac
fi
if [ "$before" = "$head" ]; then echo "REFRESH OK $BOX skills=$(echo "$head" | cut -c1-9) grammar=$grammar (already current)"
else echo "REFRESH OK $BOX skills=$(echo "$head" | cut -c1-9) grammar=$grammar (fast-forwarded from $(echo "$before" | cut -c1-9))"; fi
"""


# `launch --repo`: does the path exist on the box?
LAUNCH_EXISTS_ARGS = NamedArgs("launch-exists", "repo")
LAUNCH_EXISTS = LAUNCH_EXISTS_ARGS.take + '[ -e "$(expand_tilde "$repo")" ]\n'


# `launch --repo`: fetch before the base is read, and print the immutable commit the worktree will
# start from.
LAUNCH_FETCH_ARGS = NamedArgs("launch-fetch", "repo base fetch_timeout")
LAUNCH_FETCH = FETCH_ORIGIN + LAUNCH_FETCH_ARGS.take + r"""repo=$(expand_tilde "$repo")
fetch_origin "$repo" "$fetch_timeout"; frc=$?
[ "$frc" -ne 124 ] || { echo "LAUNCH REFUSED: git fetch in $repo timed out after ${fetch_timeout}s" >&2; exit 1; }
[ "$frc" -eq 0 ] || { echo "LAUNCH REFUSED: fetch failed in $repo" >&2; exit 1; }
git -C "$repo" rev-parse --verify "$base^{commit}"
"""


# `launch`'s far side, after ghprobe. Args: LAUNCH_ARGS, then the extra CLI args (target: the --target-repo, lowercased,
# which the record keeps as `target_repo` for RECORD_TARGET; plan_only: 1 for a `launch --plan-only`, whose
# record keeps `startup_head`, workers.py's PLAN ONLY). The brief was staged beside the record
# ($STATE/incoming/<name>-<stamp>.md) and is moved into place only after the guards pass, so a
# refused launch leaves a finished worker's brief untouched.
LAUNCH_ARGS = NamedArgs("launch", "name kind cwd repo branch base sid coord replace stamp fetch_timeout bid fbox target plan_only", rest=True)
LAUNCH_WORKTREE = WORKTREE_ADD + LAUNCH_ARGS.take + r"""startup_head=""
d="$WORKERS/$name"; incoming="$STATE/incoming/$name-$stamp.md"
# Until the lock is held nothing here is ours but the staged brief; `fresh` (this launch
# creates the record, so a refusal removes it whole) is decided under the lock.
fresh=0
refuse() { rm -f "$incoming"; if [ "$fresh" = 1 ]; then rm -rf "$d"; fi; printf '%s\n' "LAUNCH REFUSED $BOX/$name: $*"; exit 1; }
# One launch of a name at a time: the guards below and the record writes after them are one
# critical section, held until the tmux session exists (or this launch has refused).
mkdir -p "$STATE/locks"; wlock="$STATE/locks/$name"
msg=$(take_lock "$wlock" 0 "lock") || refuse "another launch or unstick of this name is in progress ($msg)"
archive=""; started=0
on_exit() {
  tmux_gh_release
  # Killed anywhere after archiving the old record and before tmux started: put it back; a
  # fresh record that never reached a session is removed, so the name stays launchable. The
  # session itself is the truth: if it exists, nothing is rolled back whatever the flag says.
  if [ "$started" != 1 ] && ! alive "$name"; then
    if [ -n "$archive" ] && [ -d "$archive" ]; then rm -rf "$d"; mv "$archive" "$d" 2>/dev/null
    elif [ "$fresh" = 1 ]; then rm -rf "$d"; fi
  fi
  release_lock "$wlock"; [ -n "${blaunch:-}" ] && release_lock "$blaunch"
}
trap on_exit EXIT; trap 'exit 143' TERM HUP INT
blaunch=""
[ -f "$d/meta" ] || fresh=1
if tm has-session -t "=$(sess "$name")" 2>/dev/null; then refuse "already running"; fi
if [ -f "$d/meta" ]; then
  # tmux gone is not the CLI gone: a reparented orphan can still write and commit, and
  # --replace must not put a second CLI beside it.
  opat=$(live_pat "$name")
  if pgrep -f -- "$opat" >/dev/null 2>&1; then
    refuse "a CLI from the previous launch is still running ($(pgrep -fl -- "$opat" | head -n 2 | tr '\n' ';')); unstick --kill it, or wait"
  fi
fi
if [ -f "$d/meta" ] && [ "$replace" != 1 ]; then
  if [ -f "$d/exit" ]; then
    refuse "a finished worker's record is here (its stream is close-out evidence); pick a new name, or --replace to archive it"
  fi
  refuse "a previous launch left no exit record (killed?); unstick it, or --replace"
fi
if [ -z "$cwd" ]; then
  repo=$(expand_tilde "$repo")
  # A relative path is any directory of the checkout, and `git -C "$repo"` would read a relative
  # "$repo-worktrees" from inside it: the worktree goes beside the checkout's root (ludics#2241).
  case $repo in
    /* | [A-Za-z]:[/\\]*) ;;
    *) abs=$(git -C "$repo" rev-parse --show-toplevel 2>/dev/null && echo .) || refuse "no git checkout at $repo"
       abs=${abs%$'\n'.}   # git's own newline alone, not one that ends the path
       case "$abs" in ''|*$'\n'*) refuse "the path of the checkout at $repo is empty or holds a newline" ;; esac
       repo=$abs ;;
  esac
  cwd="$repo-worktrees/$name"
  if [ ! -d "$cwd" ]; then
    # base is the immutable SHA fetched and confirmed before admission.
    worktree_add "$repo" "$cwd" "$base" "$branch" 2>&1 || refuse "worktree add failed"
  else
    # An existing directory is reused only when it is the worktree the caller described.
    have=$(git -C "$cwd" rev-parse --abbrev-ref HEAD 2>/dev/null)
    [ "$have" = "$branch" ] || refuse "$cwd exists but is on '${have:-no branch}', not $branch; remove it, or pass it explicitly with --cwd"
    common=$(cd "$cwd" 2>/dev/null && d=$(git rev-parse --git-common-dir 2>/dev/null) && cd "$d" 2>/dev/null && pwd -P)
    want=$(cd "$repo" 2>/dev/null && d=$(git rev-parse --git-common-dir 2>/dev/null) && cd "$d" 2>/dev/null && pwd -P)
    [ -n "$common" ] && [ "$common" = "$want" ] || refuse "$cwd exists but is not a worktree of $repo (common dir ${common:-unknown}); remove it, or pass it explicitly with --cwd"
    if [ "${launch_revalidation:-0}" != 1 ]; then
      printf '%s\n' "notice: reusing existing worktree $(printf '%q' "$cwd") (on $(printf '%q' "$branch"))"
    fi
  fi
else
  cwd=$(expand_tilde "$cwd")
fi
[ -d "$cwd" ] || refuse "no such directory $cwd"
# One live worker per worktree on this box: two CLIs in one checkout are the two-writer
# condition unstick refuses, under different names. Compared by resolved path, and under a
# box-wide launch lock held from this scan until this record's meta (its ownership claim)
# is written, so two launches under different names cannot both pass the scan.
msg=$(take_lock "$STATE/launch.lock" 120 "launch lock") || refuse "another launch on this box is publishing its record ($msg)"
blaunch="$STATE/launch.lock"   # set only once acquired: on_exit must never release another holder's lock
# The record holds the resolved absolute path. An unresolved one would be empty, which cd and `git -C`
# both read as wherever the launcher runs.
canon_cwd=$(cd "$cwd" 2>/dev/null && pwd -P) && [ -n "$canon_cwd" ] || refuse "cannot enter $cwd"
cwd="$canon_cwd"
for om in "$WORKERS"/*/meta; do
  [ -f "$om" ] || continue
  oname=$(basename "$(dirname "$om")"); [ "$oname" = "$name" ] && continue
  ocwd=$(sed -n 's/^cwd=//p' "$om" | head -n1); [ -n "$ocwd" ] || continue
  [ "$(cd "$ocwd" 2>/dev/null && pwd -P)" = "$canon_cwd" ] || continue
  running "$oname" && refuse "worktree $cwd is already owned by live worker $oname on this box; wait for it, unstick --kill it, or use another worktree"
done
"""

# Preparation publishes no worker ownership. Startup repeats LAUNCH_WORKTREE under its locks:
# the reservation gap never lets two starts pass the ownership scan together.
# Remove only this launch's staged brief when admission or its last gate refuses.
LAUNCH_DROP_ARGS = NamedArgs("launch-drop", "brief")
LAUNCH_DROP_BRIEF = LAUNCH_DROP_ARGS.take + 'rm -f -- "$STATE/incoming/$brief"\n'

LAUNCH_PREPARE = LAUNCH_WORKTREE + 'printf \'%s\\n\' "$cwd"\n'

LAUNCH_START = r"""mkdir -p "$d" 2>/dev/null || refuse "cannot create the worker record at $d (a file in the way, or unwritable)"
if [ -f "$d/meta" ]; then
  # A feeder that outlived its CLI (no tmux, no CLI: both refused above) would follow the archived
  # file forever, out of feeder_of's reach once the record moves: end it first.
  if fpid=$(feeder_of "$name"); then kill "$fpid" 2>/dev/null; fi
  # --replace keeps the previous record whole under $STATE/replaced/ (evidence), and a refusal
  # below puts it back; nothing of it is truncated in place.
  mkdir -p "$STATE/replaced" 2>/dev/null; archive="$STATE/replaced/$name-$stamp"
  if ! mv "$d" "$archive" 2>/dev/null || [ ! -d "$archive" ]; then
    archive=""; refuse "cannot archive the previous record to $STATE/replaced/ (unwritable, or a file in the way); nothing was changed"
  fi
  # From here the old record lives in $archive; any refusal puts it back whole.
  refuse() { rm -f "$incoming"; rm -rf "$d"; mv "$archive" "$d" 2>/dev/null; printf '%s\n' "LAUNCH REFUSED $BOX/$name: $* (previous record restored)"; exit 1; }
  mkdir -p "$d" || refuse "cannot start a fresh record at $d"
fi
# Every record mutation is checked, and the brief is in place before any evidence is truncated.
[ ! -d "$d/brief.md" ] || refuse "cannot install the brief: $d/brief.md is a directory"
mv -f "$incoming" "$d/brief.md" 2>/dev/null && [ -f "$d/brief.md" ] || refuse "cannot install the brief at $d/brief.md"
{ : > "$d/stream.jsonl" && : > "$d/stderr.log" && rm -f "$d/exit" && [ ! -e "$d/exit" ]; } 2>/dev/null ||
  refuse "cannot initialize the worker record under $d"
# The CLI line itself, written to a file tmux runs: nothing from the brief is ever a shell word.
# A claude worker's brief is the first line of its input channel (see the header).
if [ "$kind" = claude ]; then
  line=$(user_line "$d/brief.md" "$bid") && [ -n "$line" ] && printf '%s\n' "$line" > "$d/input.jsonl" 2>/dev/null ||
    refuse "cannot write the brief to the input channel $d/input.jsonl"
  stream_run "$d" "$cwd" 1 --session-id "$sid" "$@" > "$d/run.sh" || refuse "cannot write $d/run.sh"
elif [ "$kind" = gemini ]; then
  why=$(agy_message "$d/brief.md" "$d/brief.jsonl") || refuse "${why:-cannot write the brief as the agy input line $d/brief.jsonl}"
  agy_run "$d" "$cwd" "$d/brief.jsonl" "$@" > "$d/run.sh" || refuse "cannot write $d/run.sh"
else
  {
    printf 'cd %q || { echo 97 > %q; exit 97; }\n' "$cwd" "$d/exit"
    printf 'codex exec --json --yolo -C %q -o %q' "$cwd" "$d/last-message.md"
    for a in "$@"; do printf ' %q' "$a"; done
    printf ' - < %q >> %q 2>> %q\n' "$d/brief.md" "$d/stream.jsonl" "$d/stderr.log"
    printf 'echo $? > %q\n' "$d/exit"
  } > "$d/run.sh" || refuse "cannot write $d/run.sh"
fi
{
  # box: the fleet name the coordinator launched on (`local` resolved), host: what the box calls
  # itself (ludics#539: a `local` launch on mac-studio recorded box=LukaszsacStudio).
  echo "kind=$kind"; echo "cwd=$cwd"; echo "box=$fbox"; echo "host=$(hostname -s)"; echo "coordinator=$coord"
  echo "launched_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "resumes=0"; echo "turn_offset=0"
  # target_repo: the GitHub repository launched into, which fences unstick and close (RECORD_TARGET).
  if [ -n "$target" ]; then echo "target_repo=$target"; fi
  if [ -n "$sid" ]; then echo "session=$sid"; fi
  # proc_offset: where the current process's events start; input_from: its first input line.
  # awaiting: the uuid of the latest message sent, whose reply attach waits for.
  if [ "$kind" = claude ]; then echo "channel=stream-json"; echo "proc_offset=0"; echo "input_from=1"; echo "awaiting=$bid"; fi
} > "$d/meta" || refuse "cannot write $d/meta"
args_save "$d" "$@" || refuse "cannot write $d/cli-args"
model_meta "$d" "$kind" "$@" || refuse "cannot record the model in $d/meta"
tmux_env_check || refuse "$tmux_env_msg"   # the preflight's read may be minutes old
tmux_gh_check "" hold || refuse "$tmux_gh_msg"   # and so may its GitHub probe of the server
if [ "$plan_only" = 1 ]; then
  # The last step before the worker: the probes above can take a minute, and a standing launch held
  # no lock between its preparation and this start, so an earlier read could name another commit.
  startup_head=$(git -C "$cwd" rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null) && [ -n "$startup_head" ] ||
    refuse "--plan-only records the commit the worker starts from, and $cwd has no readable HEAD"
  meta_set "$d" startup_head "$startup_head" || refuse "cannot record startup_head in $d/meta"
fi
tm_worker "$name" "$d"; trc=$?
if [ "$trc" = 2 ]; then
  started=1   # run.sh ran: its record is the evidence of what it did, never rolled back
  echo "LAUNCH REFUSED $BOX/$name: tmux failed after the worker's run.sh had started, so it was not tried again; the record is kept: \`fleet-worker.sh status $BOX $name\` reads what ran, then unstick it, or --replace"; exit 1
fi
[ "$trc" = 0 ] || refuse "tmux failed"
started=1
tmux_gh_release
# Ownership is now visible as a live session; the box-wide lock can go.
release_lock "$blaunch"; blaunch=""
if [ "$kind" = codex ] || [ "$kind" = gemini ]; then
  # The thread (agy: conversation) id is the resume address; it is the first event, but the exec
  # takes a moment. If this connection drops before it is recorded, session_of recovers it later.
  for i in $(seq 1 60); do
    sid=$(jq -Rr 'fromjson? | select(.type=="thread.started" or .event=="init") | .thread_id // .conversation_id // empty' "$d/stream.jsonl" 2>/dev/null | head -n1)
    [ -n "$sid" ] && break
    [ -f "$d/exit" ] && break
    sleep 1
  done
  [ -n "$sid" ] && echo "session=$sid" >> "$d/meta"
fi
echo "LAUNCHED $BOX/$name kind=$kind session=${sid:-unknown} model=$(meta_get "$d" model) effort=$(meta_get "$d" effort)${startup_head:+ startup_head=$startup_head} cwd=$cwd stream=$d/stream.jsonl${archive:+ replaced=$archive}"
"""


# Opt-in result channel: only JSON travels on stdout, including over ssh. Human output
# keeps its bytes on stderr. Preparation also uses JSON so no path is split on a newline.
LAUNCH_RESULT = r'''jq -cn --arg worker "$name" --arg host "$BOX" --arg session "${sid:-unknown}" --arg worktree "$cwd" \
  --arg startup_head "$startup_head" \
  '{worker:$worker,host:$host,session:$session,worktree:$worktree} + if $startup_head == "" then {} else {startup_head:$startup_head} end'
'''


def structured_launch(script: str) -> str:
    """Redirect all human output, then serialize shell variables without text delimiters."""
    return "{\n" + script + "\n} >&2\n" + LAUNCH_RESULT


# Without --standing this is the original script, byte for byte.
LAUNCH = LAUNCH_WORKTREE + LAUNCH_START


# THE STANDING START'S PROVEN PRE-START OUTCOME (ludics#1023). A standing launch reserves before
# its start phase, so a failed start leaves a dispatched reservation that only a proven "nothing
# started" may conclude not-launched. The proof is the far side's exit status, never its log: the
# standing start phase exits LAUNCH_NOT_STARTED from `refuse` and from nowhere else. The boundary is
# a closed list, fail closed:
#   - proven pre-start: every `refuse` of LAUNCH_WORKTREE and LAUNCH_START, and the near side's
#     reserved-checkout check, which uses the same `refuse`. Each runs before tm_worker, or (its
#     "tmux failed") after a tm_worker return of 1, which holds the start fence: the session's
#     `rmdir <fence> && exec run.sh` can no longer pass, so run.sh never ran;
#   - everything else is not proven and keeps exit 1 or its own status: tm_worker's 2 (run.sh had
#     started, the record is the evidence), a TERM/HUP/INT (143), an unbound variable or other
#     shell error, the prelude, a dropped connection (255).
# The near side concludes only on LAUNCH_NOT_STARTED; any other non-zero start is LAUNCH UNKNOWN.
# The script travels on stdin from the coordinator's own package (``transport.run_on``), so a far
# side always speaks the coordinator's version: no box's served checkout takes part. An older
# coordinator sends the old script (exit 1) and reads it as UNKNOWN, as it always did.
# LAUNCH_PREPARE (before the reservation) and LAUNCH (no --standing) keep exit 1.
LAUNCH_NOT_STARTED = 10

_REFUSE_EXIT = re.compile(r"^(\s*refuse\(\) \{ [^\n]*; exit )1(; \})$", re.MULTILINE)


def _proven_refusals(text: str) -> str:
    """``text`` with its one ``refuse`` definition exiting LAUNCH_NOT_STARTED; fails at import if
    the definitions moved, so a new refusal shape cannot slip past the closed list."""
    out, n = _REFUSE_EXIT.subn(rf"\g<1>{LAUNCH_NOT_STARTED}\g<2>", text)
    if n != 1 or text.count("refuse() {") != 1:
        raise RuntimeError("farside: launch refuse() definitions changed; restate LAUNCH_NOT_STARTED's boundary")
    return out


LAUNCH_STANDING_WORKTREE = _proven_refusals(LAUNCH_WORKTREE)
LAUNCH_STANDING_START = _proven_refusals(LAUNCH_START)


# The verdict of a finished worker, from its files. Prints one line; exit 0 clean, 1 failed,
# 3 no exit record (the session is gone but nothing wrote the code: killed, or never started).
# A claude worker whose process is up and idle (attach's stop condition, see fleet-worker.sh's
# header) gets an IDLE line instead of DONE, or a FAILED line saying `idle` when its turn ended in
# an error; when it is up but no longer idle (a turn started meanwhile) it prints nothing and
# returns 5.
#
# A DONE or IDLE line gains `| PROBABLE STRAND: ...` when the turn's final message announces a
# wait still pending. A one-shot turn's end kills the background tasks it started, so a worker
# that ended on "the watch will wake me" will never be woken (ludics-lite#361); an IDLE worker's
# tasks outlive its turn, but attach reports IDLE only with none listed, so the wait it announces
# is not a background task (a ScheduleWakeup, or nothing). This is a free-text reader,
# and its boundary is a fail-closed allowlist: it reads ONLY the turn's final message (a Claude
# turn's `result`, a Codex turn's last agent message), whole, case-insensitively, for the fixed
# substrings strand_mark lists, and flags on the first one present. It does not read
# earlier messages, the tool calls, or the processes the turn left, so a paraphrase outside the
# list is not flagged, and a phrase quoted or negated ("no watch will wake me") is flagged anyway.
# The mark is a prompt to read the final message, never a verdict: it changes neither the DONE
# nor the exit code.
VERDICT = r"""strand_mark() {
  local text p
  text=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')
  for p in 'will wake me' 'wakes me' 'wake me up' 'wake me when' 'watch is armed' 'watch armed' \
           'armed the watch' 'armed a watch' 'while the watch runs' 'waiting in the background' \
           'running in the background'; do
    case "$text" in *"$p"*)
      if [ "${2:-}" = idle ]; then
        printf ' | PROBABLE STRAND: the final message says "%s"; no background task of the worker is pending' "$p"
      else
        printf ' | PROBABLE STRAND: the final message says "%s"; a CLI turn'"'"'s background tasks end with it' "$p"
      fi
      return 0 ;;
    esac
  done
}
verdict() {
  local name="$1" d="$WORKERS/$1" kind rc="" summary final idle=0
  kind=$(meta_get "$d" kind)
  if [ ! -f "$d/exit" ]; then
    if alive "$name" && is_stream "$name"; then idle=1
    else
      echo "VANISHED $BOX/$name: no exit record (killed, or the CLI never started; an orphaned CLI ran on past tmux if the stream moved -- see $d/stderr.log)"; return 3
    fi
  fi
  [ "$idle" = 1 ] || rc=$(cat "$d/exit")
  # Only THIS turn's events count: the stream is append-only across resumes, so the verdict
  # reads past the turn_offset the launch/unstick recorded; a turn with no terminal event of
  # its own is not a success whatever the exit code said.
  local off; off=$(meta_get "$d" turn_offset); off=${off:-0}
  # A claude record that names the latest message (meta `awaiting`) counts only what follows the
  # CLI's echo of it, as attach does: a result between the append and the read answers something
  # else, and a message never echoed has had no turn at all.
  if [ "$kind" = claude ] && [ -n "$(awaiting_of "$name")" ]; then
    local at; at=$(tail -n +"$((off + 1))" "$d/stream.jsonl" 2>/dev/null | jq -Rrn --arg u "$(awaiting_of "$name")" \
      'first(foreach inputs as $l (0; . + 1; . as $n | ($l | fromjson? // null) | select(type == "object" and .type == "user" and .uuid == $u) | $n)) // empty' 2>/dev/null)
    if [ -n "$at" ]; then off=$((off + at)); else off=$(grep -c '' "$d/stream.jsonl" 2>/dev/null); off=${off:-0}; fi
  fi
  turn() { tail -n +"$((off + 1))" "$d/stream.jsonl" 2>/dev/null; }
  case "$kind" in
    # A terminal_reason other than `completed` goes among the fields, ahead of the free text: it
    # tells an interrupted turn (`aborted_tools`, unstick --interrupt) from a crash.
    claude) summary=$(turn | jq -Rr 'fromjson? | select(.type=="result") | "\(.subtype) is_error=\(.is_error) turns=\(.num_turns) "
              + (if (.terminal_reason // "completed") != "completed" then "terminal_reason=\(.terminal_reason) " else "" end)
              + ((.result // "")|tostring|.[0:200]|gsub("\n";" "))' 2>/dev/null | tail -n1)
            # From the last result's own field: the summary carries the result text, which can
            # say anything, `is_error=false` included.
            ok_event=$(turn | jq -Rrn '[inputs | fromjson? | select(.type=="result")] | last | if . != null and .is_error == false then 1 else 0 end' 2>/dev/null) ;;
    codex)  summary=$(turn | jq -Rr 'fromjson? | select(.type=="turn.completed" or .type=="turn.failed") | .type + " " + ((.error.message // "")|tostring|.[0:200])' 2>/dev/null | tail -n1)
            ok_event=$(printf '%s' "$summary" | grep -c '^turn.completed')
            last=$(turn | jq -Rr 'fromjson? | select(.type=="item.completed" and .item.type=="agent_message") | .item.text' 2>/dev/null | tail -n1 | cut -c1-200)
            [ -n "$last" ] && summary="$summary | $last" ;;
    # agy ends each turn with one `result` event; its status (SUCCESS, ERROR, ...) is the verdict.
    gemini) summary=$(turn | jq -Rr 'fromjson? | select(.event=="result") | "result status=\(.result.status) turns=\(.result.num_turns) "
              + ((.result.error // .result.response // "")|tostring|.[0:200]|gsub("\n";" "))' 2>/dev/null | tail -n1)
            ok_event=$(turn | jq -Rrn '[inputs | fromjson? | select(.event=="result")] | last | if . != null and .result.status == "SUCCESS" then 1 else 0 end' 2>/dev/null) ;;
  esac
  [ -n "$summary" ] || summary="no terminal event in the stream"
  # An ended stream process whose last turn never ended (a turn a ScheduleWakeup or a task began,
  # or tasks still listed) finished nothing, whatever an earlier result said.
  if [ "$idle" = 0 ] && is_stream "$name"; then
    local t bg
    read -r t bg _ <<< "$(turn_state "$name")"
    [ "$t $bg" = "ended 0" ] || { ok_event=0; summary="$summary | the process ended mid-turn (turn=$t, background_tasks=$bg)"; }
  fi
  if [ "$idle" = 1 ]; then
    # Re-read at the moment of the verdict: a turn a ScheduleWakeup (or a task) started since
    # attach saw the worker idle is no IDLE; 5 tells attach to go on waiting.
    case "$(turn_state "$name")" in "ended 0 1") ;; *) return 5 ;; esac
    local next='awaiting input: `unstick --message` continues it, `close` ends it'
    if [ "${ok_event:-0}" -gt 0 ]; then
      final=$(turn | jq -Rrn '[inputs | fromjson? | select(.type=="result") | (.result // "" | tostring)] | last // ""' 2>/dev/null)
      echo "IDLE $BOX/$name $summary | $next$(strand_mark "${final:-}" idle)"; return 0
    fi
    echo "FAILED $BOX/$name idle $summary | $next"; return 1
  fi
  if [ "$rc" = 0 ] && [ "${ok_event:-0}" -gt 0 ]; then
    case "$kind" in
      claude) final=$(turn | jq -Rrn '[inputs | fromjson? | select(.type=="result") | (.result // "" | tostring)] | last // ""' 2>/dev/null) ;;
      codex)  final=$(turn | jq -Rrn '[inputs | fromjson? | select(.type=="item.completed" and .item.type=="agent_message") | (.item.text // "" | tostring)] | last // ""' 2>/dev/null) ;;
      gemini) final=$(turn | jq -Rrn '[inputs | fromjson? | select(.event=="result") | (.result.response // "" | tostring)] | last // ""' 2>/dev/null) ;;
    esac
    echo "DONE $BOX/$name exit=0 $summary$(strand_mark "${final:-}")"; return 0
  fi
  echo "FAILED $BOX/$name exit=$rc $summary $(tail -n 2 "$d/stderr.log" 2>/dev/null | tr '\n' ' ' | cut -c1-200)"; return 1
}
"""


# `attach`, after VERDICT: the far side waits; a dropped connection is the near side's to retry.
ATTACH_ARGS = NamedArgs("attach", "name interval")
ATTACH = ATTACH_ARGS.take + r"""d="$WORKERS/$name"
[ -f "$d/meta" ] || { echo "UNKNOWN $BOX/$name: never launched here"; exit 3; }
started=$(now); last=$started
while running "$name"; do
  # A claude worker's process outlives its turns: its turn's end is IDLE with the reply to the
  # latest message in the stream (turn_state's `ended 0 1`), checked before each sleep so a
  # worker already idle answers at once.
  if is_stream "$name"; then
    case "$(turn_state "$name")" in "ended 0 1")
      if alive "$name"; then
        v=$(verdict "$name"); vrc=$?
        [ "$vrc" = 5 ] || { printf '%s\n' "$v"; exit "$vrc"; }
      else
        # Its turn is done, but its session is gone: no append reaches it (the append path needs
        # the session), and it would idle on its input forever.
        echo "ORPHANED $BOX/$name: its turn ended but the CLI outlived its tmux session and idles on its input -- read the turn with \`log\`, then \`unstick --kill\` resumes it in a new session"; exit 1
      fi ;;
    esac
  fi
  sleep "$interval"
  t=$(now)
  if [ $((t - last)) -ge 900 ]; then
    echo "still running: $BOX/$name, $(( (t - started) / 60 )) min attached, stream $(( t - $(mtime "$d/stream.jsonl") ))s quiet"
    last=$t
  fi
done
verdict "$name"
"""


# Shared Claude stream-state readers for `STATUS` and `UNSTICK`'s expected-basis guard (ludics#1410).
_CLAUDE_STREAM_READERS = r"""claude_results() {
  local d="$1" n
  n=$(jq -Rrn '[inputs | fromjson? | select(type == "object" and .type == "result")]
    | ([.[] | select(.uuid != null) | .uuid] | unique | length) + ([.[] | select(.uuid == null)] | length)' "$d/stream.jsonl" 2>/dev/null) || n=""
  case "$n" in ''|*[!0-9]*) n='?' ;; esac
  printf '%s' "$n"
}
stream_unread() {
  local name="$1" d="$WORKERS/$1" seen unread=0 u
  seen=$(tail -n +"$(( $(meta_num "$d" proc_offset) + 1 ))" "$d/stream.jsonl" 2>/dev/null | jq -Rr 'fromjson? | select(.type=="user" and .isReplay==true) | .uuid // empty' 2>/dev/null)
  while IFS= read -r u; do
    [ -n "$u" ] || continue
    grep -qxF -- "$u" <<< "$seen" || unread=$((unread + 1))
  done <<< "$(tail -n +"$(meta_num "$d" input_from 1)" "$d/input.jsonl" 2>/dev/null | jq -r '.uuid // empty' 2>/dev/null)"
  printf '%s' "$unread"
}
"""


# `status`. The event count, the quiet time, the head and the dirty count print `?` when
# their source does not read (an unreadable stream file, a tip that does not resolve, a failing
# `git status`): never 0 events, 0 seconds since the epoch, an empty hash or a clean tree
# (ludics#1668; wave drive's A STALL judges none of them). A `git status` that only warned keeps its
# count, and the line's end says it is short (ludics#2191): A STALL reads the count for a change alone,
# and a `?` would end its watch of a worker for as long as one directory there cannot be opened.
STATUS_ARGS = NamedArgs("status", "name")
STATUS = WHOLE_STATUS + _CLAUDE_STREAM_READERS + STATUS_ARGS.take + r"""d="$WORKERS/$name"
[ -f "$d/meta" ] || { echo "UNKNOWN $BOX/$name: never launched here"; exit 3; }
kind=$(meta_get "$d" kind); cwd=$(meta_get "$d" cwd)
state=$(state_of "$name")
m=$(mtime "$d/stream.jsonl"); if [ "$m" = 0 ]; then quiet='?'; else quiet=$(( $(now) - m )); fi
case "$kind" in
  claude) last=$(tail -n 1 "$d/stream.jsonl" 2>/dev/null | jq -Rr 'fromjson? | .type + (if .type=="assistant" then ":" + ([.message.content[]? | .type] | join(",")) else "" end)' 2>/dev/null) ;;
  codex)  last=$(tail -n 1 "$d/stream.jsonl" 2>/dev/null | jq -Rr 'fromjson? | .type + (if .item then ":" + .item.type else "" end)' 2>/dev/null) ;;
  gemini) last=$(tail -n 1 "$d/stream.jsonl" 2>/dev/null | jq -Rr 'fromjson? | .event + (if .step_update then ":" + (.step_update.step_type // "") + ":" + (.step_update.state // "") elif .result then ":" + (.result.status // "") else "" end)' 2>/dev/null) ;;
esac
# An unreadable stream is `?` events, never 0 (grep exits 1 for none found, 2 when it cannot read).
events=$(grep -c . "$d/stream.jsonl" 2>/dev/null); [ "$?" -le 1 ] && [ -n "$events" ] || events='?'
short=""
if git -C "$cwd" rev-parse --git-dir >/dev/null 2>&1; then
  porcelain=$(whole_status -C "$cwd" status --porcelain 2>/dev/null); src=$?
  if [ "$src" -ne 1 ]; then dirty=$(grep -c . <<< "$porcelain"); else dirty='?'; fi
  [ "$src" -ne 2 ] || short=" | git status warned: dirty= is short of what it could not read"
  # The tip by a checked one-line read (`?` when it does not read), its age apart, with no signature
  # lines a log.showSignature config would add (ludics#1668).
  tip=$(git -C "$cwd" rev-parse --verify --quiet --short HEAD 2>/dev/null) && [ -n "$tip" ] || tip='?'
  age=$(git -C "$cwd" -c log.showSignature=false log -1 --format='%cr' 2>/dev/null | head -n 1)
  wt="head=$tip $age dirty=$dirty branch=$(git -C "$cwd" rev-parse --abbrev-ref HEAD 2>/dev/null)"
else
  wt="cwd not a git repo (or gone)"
fi
# A stream worker's turn and input: the turn state and listed background tasks (see turn_state),
# and how many messages the current process has been sent but has not echoed yet.
chan=""
if is_stream "$name"; then
  read -r t bg _ <<< "$(turn_state "$name")"
  unread=$(stream_unread "$name")
  chan=" | turn=$t background_tasks=$bg unread=$unread"
fi
# A claude worker's turn counter (wave drive's turn identity, wavedrive.py's A TURN): its ended
# turns, the `result` events of the whole stream, which only the launch empties, so a resume does
# not reset it. Distinct uuids are counted (a result with none counts alone), so a result written
# into the stream again would not count twice. Read after the state, and `?` when the stream does
# not read: an unreadable count is never 0.
results=""
if [ "$kind" = claude ]; then
  n=$(claude_results "$d")
  results=" results=$n"
fi
echo "$state $BOX/$name kind=$kind session=$(session_of "$d") stream: ${events} events, ${quiet}s quiet, last=${last:-none}$chan | $wt | resumes=$(meta_get "$d" resumes)$results stderr=$(wc -c < "$d/stderr.log" 2>/dev/null | tr -d ' ')B$short"
"""


# `status --tree` (ludics#1745), before STATUS's line. Arg: name. The worker's process tree for wave
# drive's A STALL: the CLI processes live_pat finds (the identity `running`, `orphaned` and `unstick
# --kill` read) and their strict descendants by ppid, at one `ps` read -- one `TREE roots=<pids>`
# line, then one `PROC <pid> <ppid> <time> <lstart, five words> <args>` line per descendant (at most
# 500, each cut to 400 characters, its fields single-spaced -- ps pads its columns -- and a `TREE?
# ...` line saying a cut), or one `TREE? <why>` line when no
# CLI process or no process table reads. On Linux the start is `T<tick>` instead, the kernel's start
# tick from /proc/<pid>/stat (proc_tick's token, ludics#953: procps's lstart moves with a clock
# step, so a live process would read as a new one), lstart where that does not read. `time` is ps's
# cumulative CPU time as the box prints it
# (procps `[DD-]HH:MM:SS`, BSD `M:SS.cc`); the near side parses it (stalltree.py). Not read: a
# process that left the tree (setsid, nohup, a detached bg-run), open files, the environment.
STATUS_TREE = r"""status_tree() {
  local name="$1" roots table
  [ -f "$WORKERS/$name/meta" ] || return 0
  roots=$(pgrep -f -- "$(live_pat "$name")" 2>/dev/null | tr '\n' ' ')
  if [ -z "${roots// /}" ]; then echo "TREE? no CLI process of $BOX/$name"; return 0; fi
  if ! table=$(LC_ALL=C TZ=UTC ps -A -ww -o pid= -o ppid= -o time= -o lstart= -o args= 2>/dev/null) || [ -z "$table" ]; then
    echo "TREE? no process table on $BOX"; return 0
  fi
  echo "TREE roots=${roots% }"
  local linux=0; [ "$(uname -s 2>/dev/null)" = Linux ] && linux=1
  printf '%s\n' "$table" | awk -v roots="$roots" -v linux="$linux" '
    { $1 = $1; if ($1 !~ /^[0-9]+$/ || $2 !~ /^[0-9]+$/ || NF < 8) next
      head[$1] = $1 " " $2 " " $3; start[$1] = $4 " " $5 " " $6 " " $7 " " $8
      rest = ""; for (i = 9; i <= NF; i++) rest = rest " " $i
      tail[$1] = rest; kids[$2] = kids[$2] " " $1 }
    END {
      n = split(roots, q, " "); for (i = 1; i <= n; i++) seen[q[i]] = 1
      t = n; shown = 0; cut = 0
      for (h = 1; h <= t; h++) {
        m = split(kids[q[h]], k, " ")
        for (j = 1; j <= m; j++) if (!(k[j] in seen)) {
          seen[k[j]] = 1; q[++t] = k[j]
          if (shown >= 500) { cut++; continue }
          p = k[j]; tok = start[p]
          if (linux) { f = "/proc/" p "/stat"; st = ""
            if ((getline st < f) > 0) { sub(/.*\) /, "", st); if (split(st, a, " ") >= 20 && a[20] ~ /^[0-9]+$/) tok = "T" a[20] }
            close(f) }
          print "PROC " substr(head[p] " " tok tail[p], 1, 400); shown++
        }
      }
      if (cut) print "TREE? " cut " more processes not listed"
    }'
}
""" + STATUS_ARGS.take + r"""status_tree "$name"
"""


# `status --slots` (ludics#1745), before STATUS's line. Args: STATUS_ARGS (unused: the slots are
# the box's), taken before the listing is asked for.
# The box's `execution slot --holders` listing, one `SLOTS` line and each JSON line as `SLOT <json>`
# (an empty listing is the `SLOTS` line alone), read through the
# prelude's `fleet_worker` (the coordinator's fleet knobs, as a leg's far side starts fleet-worker.sh),
# bounded; anything else -- no Python, no fleet name here, a timeout -- is one `SLOT? exit=<n> <last
# line>` line. The only far side here that needs Python, and only when asked.
HOLDERS_READ = r"""holders_read() {
  bounded 60 fleet_worker "$(expand_tilde "$SKILLS_REPO")/issue-wave/scripts/fleet-worker.sh" execution slot --holders
}
"""
STATUS_SLOTS = HOLDERS_READ + r"""status_slots() {
  local out rc l
  out=$(holders_read); rc=$?
  if [ "$rc" != 0 ]; then
    printf 'SLOT? exit=%s %s\n' "$rc" "$(printf '%s\n' "$out" | tail -n 1 | cut -c1-200)"; return 0
  fi
  echo SLOTS
  while IFS= read -r l; do case "$l" in '{'*) printf 'SLOT %s\n' "$l" ;; esac; done <<< "$out"
}
""" + STATUS_ARGS.take + "status_slots\n"


# THE OWN HOLDS (ludics#1756), for UNSTICK's gemini interrupt: `own_holds <checkout>` prints one
# line per slot this box's `execution slot --holders` lists as `held` under a holder record THE
# CONFIRMATION gives `confirmed` whose `own_checkout` is <checkout> (holders.py's header: the
# realpath the batch's --own-checkout named; compared byte-equal once one trailing slash is dropped,
# as execution.py's same_checkout), and nothing when there is none; it fails, printing why, when the
# listing did not run or a line of it opening `{` is not one JSON object. A fail-closed read of the
# listing, and A STALL's boundary (stalltree.py's THE
# OWN HOLD): an unconfirmed or unknown record, a record with no `own_checkout` (a batch that named
# no --own-checkout, a fleet-worker older than #1745), a batch still waiting for a slot, a run on
# another box, and every process, are not read here.
OWN_HOLDS = HOLDERS_READ + r"""own_holds() {
  local out rc
  out=$(holders_read); rc=$?
  if [ "$rc" != 0 ]; then
    printf 'the listing exited %s: %s' "$rc" "$(printf '%s\n' "$out" | tail -n 1 | cut -c1-200)"; return 1
  fi
  # A line that opens `{` is a listing line and must parse as one JSON object (a cut line refuses);
  # any other line is the run's stderr, which `bounded` mixes in, and is not read.
  # One evaluation over the whole listing (-n, inputs), so the first bad line ends it: per-line
  # evaluation would let a later good line's status mask an earlier error.
  out=$(printf '%s\n' "$out" | jq -Rrn --arg c "${1%/}" '
    inputs | select(startswith("{")) | (fromjson? // error("a cut line")) | if type == "object" then . else error("not an object") end
    | select(.event == "held" and (.record | type) == "object"
      and .record.verdict == "confirmed" and (.record.own_checkout | type) == "string"
      and (.record.own_checkout | rtrimstr("/")) == $c)
    | "slot \(.slot) (pid \(.record.pid), taken \(.record.taken // "at an unknown time"), \(.record.command // "no command recorded"))"' 2>/dev/null) ||
    { printf 'a listing line is not one JSON object'; return 1; }
  [ -z "$out" ] || printf '%s\n' "$out"
}
"""


# THE TURN LOCK (ludics#1789, #1844), for UNSTICK's gemini --interrupt and --kill. Stopping agy alone
# left its tool commands reparented and running: a batch waiting for a slot then took one and ran beside
# the resumed turn. So a gemini turn's run.sh (agy_run) holds a shared flock on the record's `turn.lock`.
# agy 1.5.31 on macOS and Linux passes descriptor 7 to its tool commands, even detached ones. codex
# exec and claude do not (THE CODEX SIGNS, THE CLAUDE SIGNS, below). THE RULE: after either stop, a resume
# is clear only when an exclusive, non-blocking flock on that file succeeds. Held, missing, not to be
# opened or any other error refuses. `$d/interrupted` marks the record from before the first signal
# until a resume is clear, so each later one asks the same. Under the worker lock in the private record,
# create an absent marker exclusively or reuse a regular file. Refuse all other kinds (including links,
# FIFOs and devices) before signalling. Only this fixed marker can be removed, never a supplied path.
#
# turn_stop: TERM, saying each, to every process that holds THIS record's lock and is in one `ps` snapshot
# below the CLI, which is what the one pane of the session runs (its run.sh's children). Only the lock
# says whose a process is: no command line, worker name or session name does, since a worker of another
# state directory can share the last two. With no holder listed, or not exactly one pane, nothing is
# signalled. It only helps the lock come free and decides nothing, so a failure in it needs no handling. A `bg-run.sh` run still parented
# under the turn goes with it; a spawned one has left it, is not signalled, and holds the lock.
# turn_clear: THE RULE, given 10 s for what was stopped to end: nothing to ask only when the marker is
# known to be absent, and clear only once it is removed. A refusal names the holders for information only, and prints the command that removes the marker: the coordinator's way past
# it, having looked.
# lock_pids: the pids that hold the lock's file, by its identity: those whose descriptor 7 it is (/proc),
# else those that have it open (lsof); none when they cannot be listed.
#
# THE BOUNDARY, not seen: a process that closed the descriptor (a Python `subprocess` child, once its
# Python parent has exited; `execution slot` passes it on to its batch), work on another box but
# through its local ssh or leg process, and a batch that something other than the turn started for the
# same checkout. A turn started by a run.sh from before the lock has none, so its resume after either stop refuses; and
# a daemon the turn started refuses the resume until it is stopped or the marker is removed.
#
# THE CODEX SIGNS (ludics#1927), for UNSTICK's codex --kill, which stops only the CLI. codex exec 0.179.0
# closes descriptor 7 before a tool command, on macOS and Linux, and its tools outlive it there. The
# marker asks THE RULE's question of two signs instead, and either one refuses:
#   - the marker's lines, `<pid> <start token>`: the CLI's processes and all below them, listed before the stop;
#   - the worker's session as CODEX_SESSION_ID or CODEX_THREAD_ID in a process's environment: codex sets
#     both for every tool command, and a detached one keeps them. A sub-agent's tool carries the
#     worker's session in the first alone.
# Neither is enough alone: a `bg-run.sh spawn`ed run has left the tree, and macOS shows nobody the
# environment of a program it ships (/bin/bash, /bin/sleep). A read that fails refuses.
# Not seen: a tool that had left the tree by the listing, or started after it, and shows neither variable
# (cleared, of a process Linux lets nobody inspect, or on macOS of a program Apple ships); a tool that hands
# over to a new child during each of turn_left's two scans; work on another box.
#
# THE CLAUDE SIGNS (ludics#2119), for UNSTICK's claude --kill: the codex ones, the session being in
# CLAUDE_CODE_SESSION_ID, a sub-agent's tools and a resumed session's included (Claude Code 2.1.355, macOS and
# Linux). That CLI ends its own tool commands as it stops, one that ignores TERM included, but what had
# detached itself outlives it, and so does every tool of a CLI that was killed outright. One thing is no sign:
# THE WORKER'S OWN RUN, a process that is, or is below, the wrapper of a live `bg-run.sh` run, which the
# resumed worker finds again by its directory and waits on. The wrapper is known by its record: it runs
# `bg-run.sh start <dir> --` and <dir>/pid names it, start token included. A run that this scan is itself below
# is its caller's. Whatever is not so known counts: a command whose wrapper was killed alone, what a run
# detached from itself, and a run whose <dir> itself holds ` -- `.
#
# THE CRASH (ludics#2185), for a plain resume of a claude or codex worker whose CLI is gone, and only when its
# stream shows the turn open (turn_open): the last turn event of that CLI is no end of a turn. A codex CLI ends
# with every turn, so asking every ended CLI would hold an ordinary answer behind whatever a worker left running
# on purpose. turn_crash writes the marker then, with a line `crash`, and turn_clear asks the environment's sign
# (nothing listed the tree before the CLI died). Beside THE WORKER'S OWN RUN, here a codex worker's too, one more
# thing is no sign: a bg-run.sh wait, which writes nothing, and what is below it. It is known by its arguments,
# each whole: bash, a script of that name at any path, `wait`, a directory. The shell that called it counts, since
# it goes on to its next command when the wait ends.
# meta's `asked` is the `resumes` of the CLI last asked about, so the `rm` a refusal prints holds: the stream
# still shows the turn open after it. An explicit stop records it too, and a line `stop` in a crash's marker, whose
# question is then the stop's. A question that came back clear is asked again if the resume then fails.
# THE BOUNDARY, all of it resumed as before: a stream that does not show the turn open (no turn event, not
# readable, no offset), a claude turn whose `result` came with background tasks still listed, a gemini turn, and
# what the signs above do not see.
TURN_LOCK = r"""turn_mark() {
  # --interrupt sets kill too. Even if the CLI has just exited, its children can still run.
  [ "$kill" = 1 ] || return 0
  marker_made || {
    printf 'UNSTICK REFUSED %s/%s: cannot write %q; nothing was stopped\n' "$BOX" "$name" "$d/interrupted"
    exit 1
  }
  [ "$kind" != gemini ] || return 0
  { ! crash_marked || echo stop >> "$d/interrupted"; } && turn_note || {
    printf 'UNSTICK REFUSED %s/%s: cannot list its processes in %q; nothing was stopped\n' "$BOX" "$name" "$d/interrupted"
    exit 1
  }
  turn_asked
}
marker_made() {
  perl -MFcntl=:DEFAULT -e '
    exit 0 if lstat($ARGV[0]) && -f _;
    sysopen(my $f, $ARGV[0], O_WRONLY | O_CREAT | O_EXCL) or exit 1' "$d/interrupted"
}
# Unwritten, it costs one more question after the `rm`, so it refuses nothing.
turn_asked() { meta_set "$d" asked "${1-$(meta_num "$d" resumes)}" || :; }
# turn_open: THE CRASH's evidence, status 0 only when the stream shows it. A line that does not parse is no event;
# a read that failed shows nothing, since the turn's end may stand in what it did not reach.
turn_open() {
  local off last key=turn_offset; [ "$kind" != claude ] || key=proc_offset
  off=$(meta_get "$d" "$key"); case "$off" in ''|*[!0-9]*) return 1 ;; esac
  case "$kind" in
    claude) last=$(turn_state "$name") ;;
    codex) last=$(tail -n +"$((off + 1))" "$d/stream.jsonl" 2>/dev/null | jq -Rrn 'reduce (inputs | fromjson? | objects | .type
      | select(. == "turn.started" or . == "turn.completed" or . == "turn.failed")) as $t (""; $t)' 2>/dev/null) ;;
    *) return 1 ;;
  esac || return 1
  case "$last" in "working "*|turn.started) return 0 ;; *) return 1 ;; esac
}
# turn_crash: called once no CLI of the worker runs. A marker already there keeps its own question.
turn_crash() {
  [ "$kill" != 1 ] && [ ! -e "$d/interrupted" ] && [ ! -L "$d/interrupted" ] || return 0
  [ "$(meta_get "$d" asked)" != "$(meta_num "$d" resumes)" ] && turn_open || return 0
  marker_made && echo crash >> "$d/interrupted" || {
    printf 'UNSTICK REFUSED %s/%s: cannot write %q; nothing was resumed\n' "$BOX" "$name" "$d/interrupted"
    exit 1
  }
  turn_asked
}
crash_marked() { grep -qx crash "$d/interrupted" 2>/dev/null && ! grep -qx stop "$d/interrupted"; }
# turn_procs note <root pid>...: `<pid> <start token>` of those and all below them, for the marker.
# turn_procs left <session> <kind> [crash]: the pids that carry either sign of that kind, less a claude WORKER'S
# OWN RUNS, and less what THE CRASH passes over. Both fail unless every read answered: only a process that has
# departed is passed over, and one whose environment is not ours to read.
# One read of the table gives each process's parent, state and start together. One that has ended and
# waits to be reaped keeps its start, and is no longer running. macOS joins arguments and environment in
# `ps -E`, so there the kernel's own block is read, whose strings end in NUL (sysctl KERN_PROCARGS2: argc,
# the program, padding, argc arguments, the environment); only Apple's perl has the syscall.
turn_procs() {
  local perl=perl; [ -d /proc/self/fd ] || perl=/usr/bin/perl
  "$perl" -MErrno -e '
    use strict;
    my ($mode, $marker, @args) = @ARGV;
    my ($linux, %parent, %start, %owner) = (-d "/proc/self/fd");
    sub slurp {
      my ($all, $n, $part) = ("");
      open(my $f, "<", $_[0]) or return undef;
      while ($n = sysread($f, $part, 65536)) { $all .= $part }
      return defined $n ? $all : undef;
    }
    sub passed_over { $!{ENOENT} || $!{ESRCH} || $!{EACCES} || $!{EPERM} }
    if ($linux) {
      opendir(my $proc, "/proc") or exit 1;
      for my $p (grep { /^[0-9]+$/ } readdir $proc) {
        my $stat = slurp("/proc/$p/stat");
        if (!defined $stat) { passed_over() ? next : exit 1 }
        $stat =~ s/.*\) //s;
        my @f = split " ", $stat;
        @f >= 20 or exit 1;
        ($parent{$p}, $start{$p}) = @f[1, 19] if $f[0] !~ /^[ZX]/;
      }
    } else {
      @ENV{"LC_ALL", "TZ"} = ("C", "UTC");
      open(my $ps, "-|", "ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "uid=", "-o", "stat=", "-o", "lstart=") or exit 1;
      while (<$ps>) {
        my ($p, $up, $uid, $state, @at) = split;
        @at == 5 or exit 1;
        ($parent{$p}, $owner{$p}, $start{$p}) = ($up, $uid, "@at") if $state !~ /^Z/;
      }
      close($ps) or exit 1;
    }
    exists $start{$$} or exit 1;
    if ($mode eq "note") {
      my (%kids, %seen);
      push @{$kids{$parent{$_}}}, $_ for keys %parent;
      while (defined(my $p = shift @args)) {
        next if $seen{$p}++;
        push @args, @{$kids{$p} || []};
        print "$p $start{$p}\n" if exists $start{$p};
      }
      close(STDOUT) or exit 1;
      exit 0;
    }
    my ($session, $kind, $crash) = @args;
    my %sign = map { ("$_=$session", 1) } $kind eq "claude" ? qw(CLAUDE_CODE_SESSION_ID) : qw(CODEX_SESSION_ID CODEX_THREAD_ID);
    my $listed = slurp($marker);
    defined $listed or exit 1;
    my %left;
    for (split /\n/, $listed) { my ($p, $at) = split / /, $_, 2; $left{$p} = 1 if defined $start{$p} && $start{$p} eq $at }
    my ($block, %argv) = ("\0" x (1 << 20));
    PROC: for my $p (keys %start) {
      my $env;
      if ($linux) {
        $env = slurp("/proc/$p/environ");
        if (!defined $env) { passed_over() ? next : exit 1 }
      } else {
        next if $owner{$p} != $<;
        my ($size, $tries) = (pack("Q", length $block), 0);
        until (syscall(202, pack("i3", 1, 49, $p), 3, $block, $size, 0, 0) == 0) {
          # It may have ended since the table was read: gone, unreaped, or on its way there.
          next PROC if !kill(0, $p) && $!{ESRCH} || qx{ps -o stat= -p $p} =~ /^\s*Z/;
          $tries++ < 3 or exit 1;
          select(undef, undef, undef, 0.05);
          $size = pack("Q", length $block);
        }
        # The arguments begin at the 8-byte boundary after the program path, so an empty first one is not
        # padding. That is macOS 27 on arm64: a system that pads differently refuses here, or has arguments
        # read as environment, and misses no tool. A process that has overwritten its own argument area is
        # read as the kernel returns it.
        my $argc = unpack("i", $block);
        my $strings = substr($block, 4, unpack("Q", $size) - 4);
        my $end = index($strings, "\0");
        my $begin = ($end + 8) & ~7;
        $end >= 0 && $begin <= length $strings && substr($strings, $end, $begin - $end) !~ /[^\0]/ or exit 1;
        my @words = split /\0/, substr($strings, $begin), -1;
        @words > $argc or exit 1;
        $argv{$p} = [@words[0 .. ($argc < 4 ? $argc : 4) - 1]] if $crash;
        $env = join "\0", @words[$argc .. $#words];
      }
      $left{$p} = 1 if grep { $sign{$_} } split /\0/, $env;
    }
    # Anything here that does not read leaves the process counted.
    my %run;
    for (my $q = $$; exists $start{$q} && !defined $run{$q}; $q = $parent{$q}) { $run{$q} = 0 }
    sub is_wait {
      my ($p) = @_;
      my @is = $linux ? split /\0/, slurp("/proc/$p/cmdline") // "" : @{$argv{$p} || []};
      return @is >= 4 && $is[0] =~ m{^(?:.*/)?bash\z}s && $is[1] =~ m{^(?:.*/)?bg-run\.sh\z}s && $is[2] eq "wait";
    }
    sub is_run {
      my ($p) = @_;
      return $run{$p} if defined $run{$p};
      return $run{$p} = 1 if $crash && is_wait($p);
      my ($args, $pid, $at) = ("", "", "");
      if (open(my $ps, "-|", "ps", "-ww", "-o", "args=", "-p", $p)) { local $/; $args = <$ps> // ""; close($ps) }
      if ($args =~ m{bg-run\.sh start (/.*?) -- }s && -f "$1/pid" && open(my $f, "<", "$1/pid")) { ($pid, $at) = map { $_ // "" } scalar <$f>, scalar <$f> }
      chomp($pid, $at);
      (my $ours = $start{$p}) =~ tr/ //d;   # bg-run.sh records an lstart without its blanks
      return $run{$p} = $pid eq $p && $at eq $ours ? 1 : 0;
    }
    for my $p ($kind eq "claude" || $crash ? keys %left : ()) {
      my %seen;
      for (my $q = $p; exists $start{$q} && !$seen{$q}++; $q = $parent{$q}) { if (is_run($q)) { delete $left{$p}; last } }
    }
    print join(" ", sort { $a <=> $b } keys %left);
    close(STDOUT) or exit 1' "$1" "$d/interrupted" "${@:2}"
}
turn_note() {
  local roots
  roots=$(pgrep -f -- "$(live_pat "$name")" 2>/dev/null)
  case $? in 0) ;; 1) return 0 ;; *) return 1 ;; esac   # 1: no such process
  turn_procs note $roots >> "$d/interrupted"
}
# turn_left: the pids that carry either sign, none without a marker; nonzero when that cannot be told. None
# only when a second scan finds none too: a tool can hand over to a child that the first one's table lacks.
turn_left() {
  local left crash=""
  [ -e "$d/interrupted" ] || return 0
  ! crash_marked || crash=crash
  left=$(turn_procs left "$sid" "$kind" $crash) || return 1
  [ -n "$left" ] || left=$(turn_procs left "$sid" "$kind" $crash) || return 1
  printf '%s' "$left"
}
lock_pids() {
  local f
  if [ -d /proc/self/fd ]; then
    for f in /proc/[0-9]*/fd/7; do [ "$f" -ef "$d/turn.lock" ] && { f=${f#/proc/}; printf '%s ' "${f%%/*}"; }; done
  else bounded 10 "$(command -v lsof || echo /usr/sbin/lsof)" -w -t -- "$d/turn.lock" | grep -E '^[0-9]+$' | tr '\n' ' '; fi
}
turn_stop() {
  local pane pids; pane=$(tm list-panes -s -t "=$(sess "$name")" -F '#{pane_pid}' 2>/dev/null); pids=$(lock_pids)
  case "$pane" in ''|*[!0-9]*) return 0 ;; esac
  ps -A -ww -o pid= -o ppid= -o args= 2>/dev/null | awk -v pane="$pane" -v ours=" $pids " '
    { p = $1; kids[$2] = kids[$2] " " p; $1 = $2 = ""; args[p] = $0 }
    END {
      n = split(kids[pane], q, " "); for (i = 1; i <= n; i++) seen[q[i]] = 1
      for (h = 1; h <= n; h++) {
        m = split(kids[q[h]], k, " ")
        for (j = 1; j <= m; j++) if (!(k[j] in seen)) { seen[k[j]] = 1; q[++n] = k[j]; if (index(ours, " " k[j] " ")) print k[j] args[k[j]] }
      }
    }' | while read -r p args; do
      kill -TERM "$p" 2>/dev/null && echo "INTERRUPT STOPPING $BOX/$name pid $p: $(cut -c1-300 <<< "$args")"
    done
}
lock_holders() {
  local pids="$1"; [ "$kind" != gemini ] || pids=$(lock_pids); pids=${pids% }
  [ -z "$pids" ] || ps -ww -o pid= -o args= -p "${pids// /,}" 2>/dev/null | while read -r p args; do printf 'pid %s (%s); ' "$p" "$(cut -c1-300 <<< "$args")"; done
}
turn_clear() {
  local why names="" left waited=0 looks=0 lock="$d/turn.lock" pids="" marked=""
  [ ! -e "$d/interrupted" ] || marked=1
  # A codex or claude turn holds no lock: its marker stands in for one, always free, once no process shows a sign.
  [ "$kind" = gemini ] || lock="$d/interrupted"
  while :; do
    why=""
    if [ "$kind" != gemini ]; then
      if ! names=$(turn_left); then why="its processes cannot be listed"; elif [ -n "$names" ]; then why=held; fi
    fi
    [ -n "$why" ] || { why=$(perl -MFcntl=:flock -MErrno -e '
      my ($marker, $lock) = @ARGV;
      sub refuse { print @_; exit 1 }
      if (!lstat($marker)) { exit 0 if $!{ENOENT}; refuse("$marker cannot be looked up: $!") }
      open(my $f, "<", $lock) or refuse("$lock cannot be opened: $!");
      flock($f, LOCK_EX | LOCK_NB) or refuse($!{EWOULDBLOCK} ? "held" : "$lock cannot be tested: $!");
      unlink($marker) or refuse("nothing holds $lock, but $marker cannot be removed: $!")' "$d/interrupted" "$lock" 2>&1) && {
      [ -z "$marked" ] || [ "$kind" = gemini ] || turn_asked ""
      return 0
    }; }
    { [ "$why" = held ] || [ "$kind" != gemini ]; } && [ "$waited" -lt 10000 ] || break
    nap 500 10000
  done
  if [ "$why" = held ]; then
    left=$names; names=$(lock_holders "$left"); names=${names%; }
    [ "$kind" = gemini ] || names=${names:-pids $left}
    if crash_marked; then
      why="its CLI ended without finishing its turn, and something that turn started still runs: $names"
      pids=" (still running: pids $left)"   # again here, in the 200 characters at the end that `wave drive` keeps
    else why="its turn was interrupted, and something it started still runs: ${names:-its processes could not be listed, but they hold $lock}"; fi
  else why="whether an interrupted turn of its left something running cannot be told: ${why:-$lock cannot be tested}"; fi
  echo "UNSTICK REFUSED $BOX/$name: $why -- a resume beside it gives the worktree two writers; nothing was resumed. Look, and stop what should stop (\`bg-run.sh stop <dir>\` for a \`bg-run.sh start <dir>\`), then \`unstick --message\`$pids; to resume all the same, first run on $BOX: rm $(printf '%q' "$d/interrupted")"
  exit 1
}
"""


# `log`: the last n lines of what the worker said.
LOG_ARGS = NamedArgs("log", "name n")
LOG = LOG_ARGS.take + r"""d="$WORKERS/$name"
[ -f "$d/meta" ] || { echo "UNKNOWN $BOX/$name: never launched here"; exit 3; }
case "$(meta_get "$d" kind)" in
  claude) jq -Rr 'fromjson? | select(.type=="assistant") | .message.content[]? | select(.type=="text") | .text' "$d/stream.jsonl" 2>/dev/null | tail -n "$n" ;;
  codex)  jq -Rr 'fromjson? | select(.type=="item.completed" and .item.type=="agent_message") | .item.text' "$d/stream.jsonl" 2>/dev/null | tail -n "$n" ;;
  gemini) jq -Rr 'fromjson? | select(.event=="result") | .result.response // empty' "$d/stream.jsonl" 2>/dev/null | tail -n "$n" ;;
esac
if [ -s "$d/stderr.log" ]; then echo "--- stderr (tail):"; tail -n 5 "$d/stderr.log"; fi
"""


# `log --last-result`. The final message of the worker's latest ENDED turn, whole and
# alone on stdout -- what a coordinator parses for EXECUTION_REQUEST / EXECUTION_RESULT and the
# hand-back -- so no stderr tail follows it (`log` without the flag has that). A turn still in
# progress has no final message yet: the one printed is its predecessor's, and `status` says
# whether a turn is running. The rule per kind, over the whole append-only stream:
#   claude: the `.result` of the last `result` event, the event that ends every turn (an error
#           result included: its text is the turn's last word, as attach reports it);
#   codex:  a turn runs from `turn.started` to its `turn.completed` or `turn.failed` (each resume
#           is a new process appending a new turn); the message is the last `agent_message` item
#           inside the last turn that ended. A turn that failed has no final message, nor does a
#           completed one with no agent_message; an unterminated turn (a killed exec) is skipped.
#   gemini: the `.result.response` of the last `result` event (agy ends every turn with one, each
#           resume a new process appending a new turn), when its status is SUCCESS; an ERROR or
#           other status has no final message, nor does a SUCCESS with an empty response.
# Anything else is one line, `NO RESULT <box>/<name>: <why>`, exit 1 (UNKNOWN stays exit 3).
LOG_TURNS_ARGS = NamedArgs("log-turns", "name")
LOG_LAST_RESULT = LOG_TURNS_ARGS.take + r"""d="$WORKERS/$name"
[ -f "$d/meta" ] || { echo "UNKNOWN $BOX/$name: never launched here"; exit 3; }
kind=$(meta_get "$d" kind)
# Each program ends in {text} or {why}. The stream is read ONCE into that object, and the verdict
# and the text both come from it: a second read could meet a turn that ended in between.
case "$kind" in
  claude) prog='[inputs | fromjson? | select(type == "object" and .type == "result")] | last
    | if . == null then {why: "no result event in the stream: no turn has ended yet"}
      elif (.result | type) == "string" then {text: .result}
      else {why: "the latest turn ended (\(.subtype // "no subtype")) with no result text"} end' ;;
  codex) prog='reduce (inputs | fromjson? | select(type == "object")) as $e ({cur: null, last: null};
      if $e.type == "turn.started" then .cur = null
      elif $e.type == "item.completed" and ($e.item | type) == "object" and $e.item.type == "agent_message" then .cur = ($e.item.text // "" | tostring)
      elif $e.type == "turn.completed" or $e.type == "turn.failed" then .last = {type: $e.type, text: .cur, err: ($e.error.message? // "" | tostring)} | .cur = null
      else . end)
    | .last
    | if . == null then {why: "no turn.completed or turn.failed in the stream: no turn has ended yet"}
      elif .type == "turn.failed" then {why: "the latest turn ended turn.failed: \(.err[0:200] | gsub("\n"; " "))"}
      elif .text == null then {why: "the latest turn completed with no agent_message"}
      else {text: .text} end' ;;
  # agy concatenates every agent_response step of a turn (each reactive-wakeup wait message plus
  # the final reply) into .result.response (#1308). Match codex last-message semantics by taking
  # the last non-empty DONE agent_response step of the last completed turn, verified fail-closed
  # as a line-boundary suffix of .result.response AND with no LIVE handoff line in the
  # prefix, read by THE HANDOFF GRAMMAR (handoff.py, #1760), the one wavedrive.classify reads:
  # marker_line is handoff.HANDOFF_LINE after handoff.LEADING_SPACE (what str.strip removes; LF is
  # the line break), the driver's markers and the coordinator's handoffs (PLAN_ESCALATION,
  # NEEDS_DESIGN ...) alike, each a whole word, so `PENDING_TTL` in progress text is no handoff
  # (#1735). Its regexes are generated from those constants when this script is assembled, and a
  # differential corpus in test_fleetworker_wave.py pins the rest against classify. Fall back to
  # .result.response whole otherwise so wavedrive.classify sees every handoff, a plan's
  # neighbours included. The prefix's LF lines are read with the fence half of
  # wavedrive.marker_lines' closed list, and nothing else (#1381): a fence opens on a
  # handoff.MARKER_FENCE line (up to three spaces, three or more backticks or tildes and an info
  # string, no backtick in a backtick fence's), and closes on one with a run of the same character
  # at least as long and only handoff.FENCE_TAIL after it. A marker line inside a fence that closes
  # within the prefix is an example, not live. A fence still open where the prefix ends keeps the
  # response whole, marker or not: the final step's lines are inside it as wavedrive reads the
  # whole, and alone they would read as live. `>` lines never match a marker line. Indented code,
  # list-relative fences, inline spans and HTML get no handling.
  gemini) prog='def marker_line:
      test(""" + JQ_HANDOFF_LINE + r""");
    def prefix_has_marker:
      reduce split("\n")[] as $l ({fence: "", live: false};
        .fence as $f
        | [$l | match(""" + JQ_FENCE + r""") | .captures[] | (.string // "")] as $b
        | if .live then .
          elif $f != "" then
            (if ($b | length) == 2 and ($b[0] | startswith($f)) and ($b[1] | test(""" + JQ_FENCE_TAIL + r""")) then .fence = "" else . end)
          elif ($b | length) == 2 and (($b[0] | startswith("~")) or (($b[1] | contains("`")) | not)) then .fence = $b[0]
          elif ($l | marker_line) then .live = true
          else . end)
      | .live or .fence != "";
    reduce (inputs | fromjson? | select(type == "object")) as $e ({buf: {}, done: null, last: null};
      if $e.event == "init" then .buf = {} | .done = null
      elif $e.event == "step_update"
           and ($e.step_update | type) == "object"
           and $e.step_update.step_type == "agent_response"
           and ($e.step_update.step_index | type) == "number" then
        ($e.step_update.step_index | tostring) as $k
        | .buf[$k] = ((.buf[$k] // "") + (if ($e.step_update.text_delta | type) == "string" then $e.step_update.text_delta else "" end))
        | if $e.step_update.state == "DONE" and (.buf[$k] | test("\\S")) then .done = .buf[$k] else . end
      elif $e.event == "result" then
        (if ($e.result | type) == "object" then $e.result else {} end) as $r
        | .last = {
            status: ($r.status // "" | tostring),
            err: ($r.error // "" | tostring),
            resp: (if ($r.response | type) == "string" then $r.response else null end),
            done: .done
          }
        | .buf = {} | .done = null
      else . end)
    | .last
    | if . == null then {why: "no result event in the stream: no turn has ended yet"}
      elif .status != "SUCCESS" then {why: "the latest turn ended \(if .status == "" then "with no status" else .status end): \(.err[0:200] | gsub("\n"; " "))"}
      elif (.resp | type) == "string" and (.resp | length) > 0 then
        .resp as $r | .done as $d
        | {text: (if ($d | type) == "string"
                     and ($r == $d or ($r | endswith("\n" + $d)) or (($d | startswith("\n")) and ($r | endswith($d))))
                     and (($r[0:($r | length) - ($d | length)] | prefix_has_marker) | not)
                  then $d else $r end)}
      else {why: "the latest turn ended SUCCESS with no response"} end' ;;
  *) echo "NO RESULT $BOX/$name: unknown worker kind '$kind'"; exit 1 ;;
esac
[ -r "$d/stream.jsonl" ] || { echo "NO RESULT $BOX/$name: no stream yet"; exit 1; }
got=$(jq -Rcn "$prog" "$d/stream.jsonl" 2>&1) || { echo "NO RESULT $BOX/$name: cannot read the stream: $(printf '%s' "$got" | head -n 1)"; exit 1; }
why=$(printf '%s' "$got" | jq -r '.why // empty')
[ -z "$why" ] || { echo "NO RESULT $BOX/$name: $why"; exit 1; }
printf '%s' "$got" | jq -r '.text'
"""


# `log --results-since-message` (ludics#2311). Args: LOG_TURNS_ARGS. One JSON array on one line: the final
# message of each turn a claude worker ended since it read the latest message sent to it, oldest
# first, for wavedrive.py's THE BURIED MARKER. A turn attach would not report as good (`is_error`
# not false) or with no text is null, so the array is as long as the turns are many. The boundary is
# the CLI's echo of the message meta `awaiting` names (awaiting_of): the CLI writes it when it takes
# the message up, not when it is queued, so every result after it answers a turn that had read it.
# Its last echo counts, and a result already seen (by uuid, as claude_results counts) is not a new
# turn, so a stream that repeats itself only shortens the array. No such message, no echo of it, or
# another kind of worker is `NO RESULT <box>/<name>: <why>`, exit 1: never the whole stream instead.
LOG_SINCE_MESSAGE = LOG_TURNS_ARGS.take + r"""d="$WORKERS/$name"
[ -f "$d/meta" ] || { echo "UNKNOWN $BOX/$name: never launched here"; exit 3; }
kind=$(meta_get "$d" kind)
[ "$kind" = claude ] || { echo "NO RESULT $BOX/$name: only a claude worker's stream shows which message a turn had read, not kind '$kind'"; exit 1; }
sent=$(awaiting_of "$name")
[ -n "$sent" ] || { echo "NO RESULT $BOX/$name: the record names no message sent to it"; exit 1; }
[ -r "$d/stream.jsonl" ] || { echo "NO RESULT $BOX/$name: no stream yet"; exit 1; }
got=$(jq -Rcn --arg u "$sent" 'reduce (inputs | fromjson? | select(type == "object")) as $e ({read: false, seen: {}, since: []};
    if $e.type == "user" and $e.uuid == $u then .read = true | .since = []
    elif $e.type == "result" and ($e.uuid == null or .seen[$e.uuid | tostring] == null) then
      (if $e.uuid != null then .seen[$e.uuid | tostring] = true else . end)
      | .since += [if $e.is_error == false and ($e.result | type) == "string" then $e.result else null end]
    else . end)
  | if .read then .since else "unread" end' "$d/stream.jsonl" 2>&1) || { echo "NO RESULT $BOX/$name: cannot read the stream: $(printf '%s' "$got" | head -n 1)"; exit 1; }
[ "$got" != '"unread"' ] || { echo "NO RESULT $BOX/$name: the CLI has not echoed the latest message sent"; exit 1; }
printf '%s\n' "$got"
"""


# TARGET_READER (ludics#1459): `target_line <record dir>` prints the meta's `target_repo=` line whole
# (so a present but empty field is told from an absent one), nothing when it has none (grep's 1),
# and fails on any read error (grep's 2) or a meta that is no readable regular file (a FIFO would
# block grep while the caller holds the worker's lock): an unread meta never reads as naming no
# repository. The
# one reader of the field: RECORD_TARGET reads it for the lease gate, and UNSTICK and CLOSE re-read
# it under the worker's lock against the line the gate admitted.
TARGET_READER = r"""target_line() {
  local line rc
  [ -f "$1/meta" ] && [ -r "$1/meta" ] || return 1
  line=$(grep -m1 '^target_repo=' "$1/meta" 2>/dev/null); rc=$?
  [ "$rc" -le 1 ] || return 1
  printf '%s\n' "$line"
}
"""


# `unstick`'s far side, after ghprobe. Args: UNSTICK_ARGS, then the extra CLI args (exp_target:
# RECORD_TARGET's line). An empty stamp is a bare --interrupt, with no message staged.
# held (an interrupt's only; ``workers.open_executions``): the worker's open non-standing registry
# records as one line, empty for none, or `?<why>` when the registry was not read.
# When any of exp_sid/exp_res/exp_cnt is non-empty, verify inside the per-worker lock before
# placing the message into $d/messages AND again at the append/resume boundary that the worker is
# still parked at that exact basis.
UNSTICK_ARGS = NamedArgs("unstick", "name kill stamp mid dwait rid given exp_sid exp_res exp_cnt exp_target held", rest=True)
UNSTICK = _CLAUDE_STREAM_READERS + TARGET_READER + OWN_HOLDS + TURN_LOCK + UNSTICK_ARGS.take + r"""# "$@": the CLI args the unstick named; given=1 when it named any (`--`, even with none after it).
# An empty stamp: a bare --interrupt, with no message staged or to place.
d="$WORKERS/$name"; staged=""; [ -z "$stamp" ] || staged="$STATE/incoming/$name-$stamp.md"
unstage() { [ -z "$staged" ] || rm -f "$staged"; }
[ -f "$d/meta" ] || { unstage; echo "UNSTICK REFUSED $BOX/$name: never launched here"; exit 1; }
# Same critical section as launch: liveness checks through tmux creation, one at a time.
mkdir -p "$STATE/locks"; wlock="$STATE/locks/$name"
msg=$(take_lock "$wlock" 0 "lock") || { unstage; echo "UNSTICK REFUSED $BOX/$name: another launch or unstick of this name is in progress ($msg)"; exit 1; }
started=0; blaunch=""; backed=0; ilines=""
# A resume that never started takes its line back off the input channel: the file had $ilines.
input_restore() {
  [ -n "$ilines" ] || return 0
  if [ "$ilines" = 0 ]; then rm -f "$d/input.jsonl"
  else head -n "$ilines" "$d/input.jsonl" > "$d/input.jsonl.new" 2>/dev/null && mv -f "$d/input.jsonl.new" "$d/input.jsonl"; fi
}
on_exit() {
  tmux_gh_release
  # Only backups THIS invocation made are ever restored, and only when the session does not
  # exist (the session is the truth); when it does, the backups are stale and are removed
  # so no later refusal can restore them over a completed turn.
  if [ "$backed" = 1 ]; then
    if [ "$started" != 1 ] && ! alive "$name"; then
      [ -e "$d/exit.prev" ] && mv -f "$d/exit.prev" "$d/exit" 2>/dev/null
      [ -e "$d/meta.prev" ] && mv -f "$d/meta.prev" "$d/meta" 2>/dev/null
      input_restore
      unstage
    else
      rm -f "$d/exit.prev" "$d/meta.prev"
    fi
  fi
  release_lock "$wlock"; [ -n "$blaunch" ] && release_lock "$blaunch"
}
trap on_exit EXIT; trap 'exit 143' TERM HUP INT
# The repository the lease gate admitted (ludics#1459), re-read under the lock.
{ have=$(target_line "$d") && [ "$have" = "$exp_target" ]; } ||
  { unstage; echo "UNSTICK REFUSED $BOX/$name: its record's repository could not be read or changed after the lease was checked (a --replace?); nothing was sent -- unstick it again"; exit 1; }
# Optional expected-basis guard (ludics#1410): checked under the per-worker lock before placing the
# message into $d/messages AND rechecked right at the append/resume boundary (Claude can wake up
# without taking $wlock). Arg 1: state_of reading; Arg 2: 1 once $d/messages/$stamp.md was placed.
basis_refuse() {
  local placed="$1" why="$2"
  if [ "$placed" = 1 ]; then [ -z "$stamp" ] || rm -f "$d/messages/$stamp.md"; else unstage; fi
  echo "UNSTICK REFUSED $BOX/$name: worker state moved past expected basis ($why); nothing was sent"
  exit 1
}
check_basis() {
  [ -n "$exp_sid$exp_res$exp_cnt" ] || return 0
  local gstate="$1" placed="$2" gkind gsid gres gn gt gbg gunread
  [ -f "$d/meta" ] || basis_refuse "$placed" "record gone"
  gkind=$(meta_get "$d" kind); gsid=$(session_of "$d"); gres=$(meta_get "$d" resumes); gres=${gres:-0}
  if [ -n "$exp_sid" ] && [ "$gsid" != "$exp_sid" ]; then
    basis_refuse "$placed" "session=${gsid:-none}, expected $exp_sid"
  fi
  if [ -n "$exp_res" ] && [ "$gres" != "$exp_res" ]; then
    basis_refuse "$placed" "resumes=$gres, expected $exp_res"
  fi
  if [ -n "$exp_cnt" ]; then
    [ "$gkind" = claude ] || basis_refuse "$placed" "kind=${gkind:-unknown} has no results counter"
    gn=$(claude_results "$d")
    [ "$gn" = "$exp_cnt" ] || basis_refuse "$placed" "results=$gn, expected $exp_cnt"
    if alive "$name"; then
      is_stream "$name" || basis_refuse "$placed" "state=$gstate, non-stream"
      read -r gt gbg _ <<< "$(turn_state "$name")"
      gunread=$(stream_unread "$name")
      if [ "$gstate" != IDLE ] || [ "$gt" != ended ] || [ "$gbg" != 0 ] || [ "$gunread" != 0 ]; then
        basis_refuse "$placed" "state=$gstate turn=$gt background_tasks=$gbg unread=$gunread"
      fi
    else
      case "$gstate" in
        EXITED\(*\)) ;;
        *) basis_refuse "$placed" "state=$gstate" ;;
      esac
      if is_stream "$name"; then
        read -r gt gbg _ <<< "$(turn_state "$name")"
        gunread=$(stream_unread "$name")
        if [ "$gt" != ended ] || [ "$gbg" != 0 ] || [ "$gunread" != 0 ]; then
          basis_refuse "$placed" "state=$gstate turn=$gt background_tasks=$gbg unread=$gunread"
        fi
      fi
    fi
  else
    case "$gstate" in
      EXITED\(*\)) ;;
      *) basis_refuse "$placed" "state=$gstate" ;;
    esac
  fi
}
[ -z "$exp_sid$exp_res$exp_cnt" ] || check_basis "$(state_of "$name")" 0
# The message moves into the record only now, under the lock: a --replace that archived the
# record before we held it cannot have taken it along.
[ -z "$stamp" ] || { mkdir -p "$d/messages" && mv -f "$staged" "$d/messages/$stamp.md" 2>/dev/null && [ -f "$d/messages/$stamp.md" ]; } ||
  { echo "UNSTICK REFUSED $BOX/$name: cannot place the message under $d/messages"; exit 1; }
kind=$(meta_get "$d" kind); cwd=$(meta_get "$d" cwd); sid=$(session_of "$d")
[ -n "$sid" ] || { echo "UNSTICK REFUSED $BOX/$name: no session id in meta or stream"; exit 1; }
[ -d "$cwd" ] || { echo "UNSTICK REFUSED $BOX/$name: recorded working directory $cwd is gone (worktree removed or renamed); nothing was changed"; exit 1; }
# The append path (see the header): a live claude worker whose input channel is up takes the
# message as one more input line -- the same process, so no second writer, no resume and no
# transcript replay, whether it is IDLE or mid-turn. --kill skips it for kill-and-resume.
if [ "$kind" = claude ] && [ "$kill" != 1 ] && alive "$name" && is_stream "$name"; then
  # A running process takes no new flags: extra CLI args are a restart, which is --kill.
  [ "$#" -eq 0 ] || { echo "UNSTICK REFUSED $BOX/$name: extra CLI arguments ($*) cannot reach a live process -- pass --kill to resume the session with them, or drop them to append"; exit 1; }
  feeder_of "$name" >/dev/null || { echo "UNSTICK REFUSED $BOX/$name: the CLI's session is up but its input channel is not (no live feeder on $d/input.jsonl) -- pass --kill to resume the session instead"; exit 1; }
  if [ -n "$stamp" ]; then
    line=$(user_line "$d/messages/$stamp.md" "$mid") && [ -n "$line" ] || { echo "UNSTICK REFUSED $BOX/$name: cannot encode the message as an input line"; exit 1; }
  fi
  # A line appended onto a partial one (a failed earlier append) would reach the CLI as garbage.
  [ ! -s "$d/input.jsonl" ] || [ -z "$(tail -c 1 "$d/input.jsonl")" ] ||
    { echo "UNSTICK REFUSED $BOX/$name: $d/input.jsonl ends in a partial line (an append that failed) -- \`unstick --kill\` resumes the session and drops it"; exit 1; }
  was=$(state_of "$name")
  # Recheck the guarded basis at the append boundary: Claude can wake up into RUNNING without holding $wlock.
  [ -z "$exp_sid$exp_res$exp_cnt" ] || check_basis "$was" 1
  # --interrupt (see the header): the control request first, and the message only once the CLI's
  # receipt says the interrupt was honoured -- a message ahead of it could join the aborted turn.
  # No receipt, no message: the request stays on the input and acts whenever the CLI reads it.
  if [ -n "$rid" ]; then
    cline=$(jq -cn --arg r "$rid" '{type: "control_request", request_id: $r, request: {subtype: "interrupt"}}' 2>/dev/null) && [ -n "$cline" ] ||
      { echo "UNSTICK REFUSED $BOX/$name: cannot encode the interrupt as an input line"; exit 1; }
    off=$(grep -c '' "$d/stream.jsonl" 2>/dev/null); off=${off:-0}
    trap '' TERM HUP INT
    if ! printf '%s\n' "$cline" >> "$d/input.jsonl" 2>/dev/null; then
      echo "UNSTICK REFUSED $BOX/$name: cannot append the interrupt to $d/input.jsonl (disk full?); it may now end in a partial line -- free space, then \`unstick --kill\` it (the resume drops a partial line)"; exit 1
    fi
    trap 'exit 143' TERM HUP INT
    nomsg=""; [ -z "$stamp" ] || nomsg="; the message was NOT sent (it stays at $d/messages/$stamp.md)"
    waited=0; looks=0
    while :; do
      receipt=$(tail -n +"$((off + 1))" "$d/stream.jsonl" 2>/dev/null | jq -Rrn --arg r "$rid" '
        first(inputs | fromjson? | select(type == "object" and .type == "control_response" and .response.request_id == $r) | .response
          | if .subtype == "success" then "ok \(.response.still_queued // null | if type == "array" then length else "?" end)"
            else "error \(.error // "no reason given" | tostring | .[0:200] | gsub("\n"; " "))" end) // empty' 2>/dev/null)
      [ -z "$receipt" ] && [ "$waited" -lt $((10#$dwait * 1000)) ] && alive "$name" || break
      nap 1000 $((10#$dwait * 1000))
    done
    case "$receipt" in
      "ok "*) ;;
      "error "*) echo "INTERRUPT FAILED $BOX/$name request=$rid: the CLI answered it with an error: ${receipt#error }$nomsg"; exit 1 ;;
      *) if alive "$name"; then
           echo "INTERRUPT UNCONFIRMED $BOX/$name request=$rid: on the input channel, but the CLI sent no receipt within ${dwait}s (a wedged CLI acts on it only if it reads it)$nomsg -- \`unstick --kill\` stops it"
         else
           echo "INTERRUPT UNCONFIRMED $BOX/$name request=$rid: the process ended before answering it$nomsg -- \`attach\` for its verdict, then unstick again to resume"
         fi; exit 1 ;;
    esac
    # still_queued: messages the CLI had read but not yet started (e.g. one appended mid-tool):
    # they survive a plain interrupt and run next, ahead of any message sent now.
    echo "INTERRUPTED $BOX/$name kind=claude session=$sid from=$was request=$rid receipt: still_queued=${receipt#ok }"
    [ -n "$stamp" ] || exit 0
    was=$(state_of "$name")
  fi
  # attach waits for the reply to THIS message: meta names it before the line lands, so a reply
  # that beats the next command is still read as its reply.
  off=$(grep -c '' "$d/stream.jsonl" 2>/dev/null); off=${off:-0}
  # Meta and the input line change together: signals wait until both have (milliseconds), so an
  # interruption never leaves meta naming a message the input never got, nor half a line. Only
  # `awaiting` changes; a writer cut off anyway (SIGKILL) leaves an awaiting awaiting_of ignores.
  trap '' TERM HUP INT
  prev_awaiting=$(meta_get "$d" awaiting)
  meta_set "$d" awaiting "$mid" ||
    { echo "UNSTICK REFUSED $BOX/$name: cannot update $d/meta (disk full?); nothing was changed"; exit 1; }
  if ! printf '%s\n' "$line" >> "$d/input.jsonl" 2>/dev/null; then
    meta_set "$d" awaiting "$prev_awaiting" ||
      echo "UNSTICK: could not put back $d/meta's awaiting=$prev_awaiting (awaiting_of ignores the one it names, which the input lacks)" >&2
    # No truncation: the live feeder may already have forwarded a partial write, and a file
    # truncated under `tail -f` is re-read or skipped by platform. Said, not repaired.
    echo "UNSTICK REFUSED $BOX/$name: cannot append to $d/input.jsonl (disk full?); it may now end in a partial line the CLI has already read -- free space, then \`unstick --kill\` it (the resume drops a partial line) rather than appending again"; exit 1
  fi
  trap 'exit 143' TERM HUP INT
  waited=0; looks=0
  while :; do
    echoed=$(tail -n +"$((off + 1))" "$d/stream.jsonl" 2>/dev/null | jq -Rrn --arg u "$mid" 'first(inputs | fromjson? | select(.type=="user" and .uuid==$u) | .uuid) // empty' 2>/dev/null)
    [ -z "$echoed" ] && [ "$waited" -lt $((10#$dwait * 1000)) ] && alive "$name" || break
    nap 1000 $((10#$dwait * 1000))
  done
  if [ -n "$echoed" ]; then how="delivered (echoed by the CLI)"
  elif alive "$name"; then how="queued: not echoed within ${dwait}s -- the CLI reads it at its next tool or turn boundary, and \`status\` counts it unread until then"
  else
    echo "APPENDED $BOX/$name kind=claude session=$sid to=$was message=$d/messages/$stamp.md uuid=$mid NOT delivered: the process ended before echoing it -- \`attach\` for its verdict, then unstick again to resume"; exit 1
  fi
  echo "APPENDED $BOX/$name kind=claude session=$sid to=$was message=$d/messages/$stamp.md uuid=$mid $how"; exit 0
fi
# Recheck the guarded basis before entering the resume path (in case a live Claude worker changed state
# and exited between the opening check and the live-append check above).
[ -z "$exp_sid$exp_res$exp_cnt" ] || check_basis "$(state_of "$name")" 1
# THE GEMINI INTERRUPT (ludics#1756). An agy turn is one process, so --interrupt on a live gemini
# worker stops that process and its tool commands, and, THE TURN LOCK being free, resumes the same
# conversation with the message, its first line
# INTERRUPT_LINE: the kill-and-resume below, read first and refused, naming the record, while the
# worker holds an open execution of its own -- a non-standing registry record whose request.worker
# is this worker (a leg, a hold, a measurement: read on the anchor by the near side, handed in as
# $held, and an unread registry refuses too), or a slot on this box held for its own worktree
# (OWN_HOLDS, read right before the stop, below; a listing that does not read refuses too). The
# boundary: each guard is a read, not a lock -- a record assigned after the near side's read, or a
# batch the worker takes between the slot read and the stop, is not seen. Any other interrupt has no
# other path: it never falls back to a kill or a resume.
if [ -n "$rid" ]; then
  if [ "$kind" != gemini ] || ! running "$name"; then
    echo "UNSTICK REFUSED $BOX/$name: --interrupt reaches only a live claude worker on the stream-json channel or a live gemini worker, and this is kind=$kind, $(state_of "$name")$([ "$kind" = gemini ] || is_stream "$name" || echo ', one process per turn') -- nothing was sent; \`unstick --message\` resumes an ended worker, \`--kill\` stops a live one"; exit 1
  fi
  [ -n "$stamp" ] || { echo "UNSTICK REFUSED $BOX/$name: a gemini interrupt stops the turn's process and resumes the conversation with a message -- pass --message <file>; nothing was stopped"; exit 1; }
  case "$held" in
    '') ;;
    '?'*) echo "UNSTICK REFUSED $BOX/$name: its open executions were not read (${held#?}); nothing was stopped"; exit 1 ;;
    *) echo "UNSTICK REFUSED $BOX/$name: it holds an open execution of its own, $held -- an interrupt would stop that run mid-flight; nothing was stopped (interrupt it once the record is concluded)"; exit 1 ;;
  esac
  INTERRUPT_LINE="(fleet-worker: your previous turn was interrupted by the coordinator before it finished; re-read your worktree, branch and PR before acting on the message below.)"
  { printf '%s\n\n' "$INTERRUPT_LINE" && cat "$d/messages/$stamp.md"; } > "$d/messages/$stamp.md.new" 2>/dev/null &&
    mv -f "$d/messages/$stamp.md.new" "$d/messages/$stamp.md" 2>/dev/null ||
    { rm -f "$d/messages/$stamp.md.new"; echo "UNSTICK REFUSED $BOX/$name: cannot put the interrupt's line before the message at $d/messages/$stamp.md; nothing was stopped"; exit 1; }
  was=$(state_of "$name"); kill=1
fi
# The args this resume runs with (ludics#539): the unstick's own, which replace the record's once
# it has started, else the launch's, recorded in cli-args -- a resume without them fell back to
# the config default model.
if [ "$given" = 1 ]; then argsrc=given; else args_load "$d"; set -- ${rec_args[@]+"${rec_args[@]}"}; argsrc=recorded; fi   # bash 3.2 under set -u: an empty array is unbound
# The same one-live-worker-per-worktree rule as launch, under the same box-wide lock: a
# resume must not start beside another worker that took this worktree meanwhile.
msg=$(take_lock "$STATE/launch.lock" 120 "launch lock") || { echo "UNSTICK REFUSED $BOX/$name: another launch on this box is publishing its record ($msg)"; exit 1; }
blaunch="$STATE/launch.lock"
canon_cwd=$(cd "$cwd" 2>/dev/null && pwd -P)
for om in "$WORKERS"/*/meta; do
  [ -f "$om" ] || continue
  oname=$(basename "$(dirname "$om")"); [ "$oname" = "$name" ] && continue
  ocwd=$(sed -n 's/^cwd=//p' "$om" | head -n1); [ -n "$ocwd" ] || continue
  [ "$(cd "$ocwd" 2>/dev/null && pwd -P)" = "$canon_cwd" ] || continue
  running "$oname" && { echo "UNSTICK REFUSED $BOX/$name: worktree $cwd is now owned by live worker $oname on this box"; exit 1; }
done
grep -q '^session=' "$d/meta" || echo "session=$sid" >> "$d/meta"
# A gemini message is encoded and held to agy's bound before anything is stopped: a refusal
# after a --kill would leave the worker killed and nothing started in its place.
if [ "$kind" = gemini ]; then
  why2=$(agy_message "$d/messages/$stamp.md" "$d/messages/$stamp.jsonl") ||
    { echo "UNSTICK REFUSED $BOX/$name: ${why2:-cannot write the message as the agy input line}; nothing was changed"; exit 1; }
fi
# Why this unstick resumes rather than appends, for the RESUMED line.
if [ -n "$rid" ]; then why="interrupt: the gemini turn's process was stopped"
elif [ "$kind" = codex ]; then why="codex: one process per turn"
elif [ "$kind" = gemini ]; then why="gemini: one process per turn"
elif running "$name"; then why="kill-and-resume: --kill stopped the live CLI"
else why="resume: the CLI had ended"; fi
# THE GEMINI INTERRUPT's slot read and its liveness, at the stop itself: after the launch lock's
# wait and the message's encoding, so a batch taken or a turn ended meanwhile is seen. A turn that
# ended is not resumed as interrupted: nothing was stopped.
if [ -n "$rid" ]; then
  [ -n "$canon_cwd" ] || { echo "UNSTICK REFUSED $BOX/$name: cannot resolve its worktree $cwd; nothing was stopped"; exit 1; }
  holds=$(own_holds "$canon_cwd") ||
    { echo "UNSTICK REFUSED $BOX/$name: this box's slot holders were not read ($holds); nothing was stopped"; exit 1; }
  [ -z "$holds" ] ||
    { echo "UNSTICK REFUSED $BOX/$name: its worktree $canon_cwd holds $(printf '%s' "$holds" | tr '\n' ';' | sed 's/;$//; s/;/; /g') on $BOX -- an interrupt would stop that batch mid-flight; nothing was stopped (interrupt it once the batch ends)"; exit 1; }
  running "$name" ||
    { echo "UNSTICK REFUSED $BOX/$name: its turn ended while the interrupt was being checked ($(state_of "$name")); nothing was stopped -- \`unstick --message\` resumes it"; exit 1; }
fi
# Refuse before marking or signalling any part of a turn. A different state directory has
# its own launch lock, so check the owner again inside the server that executes kill-session.
s=$(sess "$name")
if owner=$(session_owner "$name"); then
  ours=$(record_id "$d") || { printf 'UNSTICK REFUSED %s/%s: cannot identify %q\n' "$BOX" "$name" "$d"; exit 1; }
  if [ -n "$owner" ] && [ "$owner" != "$ours" ]; then
    printf 'UNSTICK REFUSED %s/%s: tmux session %s belongs to another worker record -- wait for it to end\n' "$BOX" "$name" "$s"; exit 1
  fi
  if [ "$kill" != 1 ]; then
    echo "UNSTICK REFUSED $BOX/$name: still running -- a resume beside a live exec gives the branch two writers; pass --kill to stop it first"; exit 1
  fi
  if [ -z "$owner" ]; then
    tmx=tmux; [ -z "$TMUX_SOCKET" ] || tmx="tmux -L $(printf '%q' "$TMUX_SOCKET")"
    # -o leaves a new worker's tag intact if it took the name while the operator checked.
    printf "UNSTICK REFUSED %s/%s: tmux session %s has no recorded owner -- only after verifying it runs %q on %s, run there and retry: %s set-option -o -t '=%s:' @iw-owner %s\n" "$BOX" "$name" "$s" "$d/run.sh" "$BOX" "$tmx" "$s" "$ours"; exit 1
  fi
else owner=""; fi
# Mark before either tmux or the orphan stop can leave a child behind. Only --interrupt targets tools.
turn_mark
if [ -n "$rid" ]; then turn_stop; fi
if [ -n "$owner" ]; then
  stop_owned "$s" "$owner" || { printf 'UNSTICK REFUSED %s/%s: tmux session changed or could not be stopped -- check status and retry\n' "$BOX" "$name"; exit 1; }
  waited=0; looks=0
  while [ "$waited" -lt 30000 ] && alive "$name"; do nap 1000 30000; done
fi
# The tmux session is gone; make sure the CLI it ran is too (it could have been reparented).
# A claude worker carries its session id on its command line; a codex worker's first exec
# carries only this worker's state dir (-o), so match either. An orphan is still a live
# writer: it is refused without --kill exactly like a live tmux session.
pat=$(live_pat "$name")
if [ "$kill" != 1 ] && pgrep -f -- "$pat" >/dev/null 2>&1; then
  echo "UNSTICK REFUSED $BOX/$name: tmux is gone but a CLI still runs ($(pgrep -fl -- "$pat" | head -n 2 | tr '\n' ';')); pass --kill to stop it first"; exit 1
fi
# A stream worker's feeder is no CLI and no writer (live_pat never matches it), and its session is
# gone: a feeder that outlived it is ended by its pid file rather than left behind.
if fpid=$(feeder_of "$name"); then kill "$fpid" 2>/dev/null; fi
waited=0; looks=0
while [ "$waited" -lt 30000 ] && pgrep -f -- "$pat" >/dev/null 2>&1; do
  [ "$waited" -gt 0 ] || pkill -TERM -f -- "$pat" 2>/dev/null
  nap 1000 30000
done
if pgrep -f -- "$pat" >/dev/null 2>&1; then
  echo "UNSTICK REFUSED $BOX/$name: a process still carries session $sid after TERM: $(pgrep -fl -- "$pat" | head -n 3 | tr '\n' ';')"; exit 1
fi
[ -z "$rid" ] || echo "INTERRUPTED $BOX/$name kind=gemini session=$sid from=$was: the turn's process was stopped"
# No CLI of the worker runs now, whatever path led here.
turn_crash
turn_clear
# A resume creates a session too, with no preflight in front of it.
tmux_env_check || { printf '%s\n' "UNSTICK REFUSED $BOX/$name: $tmux_env_msg"; exit 1; }
tmux_gh_check "" hold || { printf '%s\n' "UNSTICK REFUSED $BOX/$name: $tmux_gh_msg"; exit 1; }
# A claude session resumes onto the stream-json channel whatever it ran before (a record from
# before it has no input.jsonl): the new process reads input.jsonl from the first line the old one
# never echoed -- a message still queued when it died -- or else from the message's own line.
if [ "$kind" = claude ]; then
  line=$(user_line "$d/messages/$stamp.md" "$mid") && [ -n "$line" ] || { echo "UNSTICK REFUSED $BOX/$name: cannot encode the message as an input line"; exit 1; }
  # A partial last line (an append that failed) is dropped: no process reads the file now, the
  # message stays under messages/, and the next line must start on a record boundary.
  if [ -s "$d/input.jsonl" ] && [ -n "$(tail -c 1 "$d/input.jsonl")" ]; then
    sed '$d' "$d/input.jsonl" > "$d/input.jsonl.new" 2>/dev/null && mv -f "$d/input.jsonl.new" "$d/input.jsonl" ||
      { rm -f "$d/input.jsonl.new"; echo "UNSTICK REFUSED $BOX/$name: cannot drop the partial last line of $d/input.jsonl (disk full?)"; exit 1; }
  fi
  il=$(grep -c '' "$d/input.jsonl" 2>/dev/null); il=${il:-0}
  if is_stream "$name"; then from=$(first_unread "$name" "$il"); else from=$((il + 1)); fi
  # An interrupt at or past $from was meant for the process that is gone (one the CLI never
  # answered, behind a queued message): the new one would abort the turn it resumes into. Dropped
  # like the partial line; the lines before $from, which no process reads again, stay as the log.
  # Matched by the line's opening, which is the exact shape the interrupt path writes (jq -c keeps
  # key order) and no user line (`{"type":"user"`) can start with.
  if awk -v f="$from" 'NR >= f && /^\{"type":"control_request"/ { x = 1 } END { exit !x }' "$d/input.jsonl" 2>/dev/null; then
    awk -v f="$from" 'NR < f || !/^\{"type":"control_request"/' "$d/input.jsonl" > "$d/input.jsonl.new" 2>/dev/null && mv -f "$d/input.jsonl.new" "$d/input.jsonl" ||
      { rm -f "$d/input.jsonl.new"; echo "UNSTICK REFUSED $BOX/$name: cannot drop the unanswered interrupt from $d/input.jsonl (disk full?)"; exit 1; }
    il=$(grep -c '' "$d/input.jsonl" 2>/dev/null); il=${il:-0}
  fi
  stream_run "$d" "$cwd" "$from" --resume "$sid" "$@" > "$d/run.sh" 2>/dev/null
elif [ "$kind" = gemini ]; then
  agy_run "$d" "$cwd" "$d/messages/$stamp.jsonl" --conversation "$sid" "$@" > "$d/run.sh" 2>/dev/null
else
  {
    printf 'cd %q || { echo 97 > %q; exit 97; }\n' "$cwd" "$d/exit"
    # -o on every resume too, or last-message.md stays the first turn's (ludics#539).
    printf 'codex exec resume %q --yolo --json -o %q' "$sid" "$d/last-message.md"
    for a in "$@"; do printf ' %q' "$a"; done
    printf ' - < %q >> %q 2>> %q\n' "$d/messages/$stamp.md" "$d/stream.jsonl" "$d/stderr.log"
    printf 'echo $? > %q\n' "$d/exit"
  } > "$d/run.sh" 2>/dev/null
fi && [ -f "$d/run.sh" ] && [ -s "$d/run.sh" ] || { echo "UNSTICK REFUSED $BOX/$name: cannot write $d/run.sh (a directory in its place, or unwritable)"; exit 1; }
n=$(meta_get "$d" resumes); n=$(( ${n:-0} + 1 ))
# meta is set aside with exit below and restored together with it if tmux refuses.
rm -f "$d/exit.prev" "$d/meta.prev"   # leftovers from an interrupted earlier run are not ours to restore
cp -p "$d/meta" "$d/meta.prev" 2>/dev/null || { echo "UNSTICK REFUSED $BOX/$name: cannot back up $d/meta"; exit 1; }
backed=1
# The verdict of THIS turn must come from events appended after this point, never from the
# previous turn's terminal event: record where the new turn's output starts.
off=$(grep -c '' "$d/stream.jsonl" 2>/dev/null); off=${off:-0}
grep -q '^turn_offset=' "$d/meta" || echo "turn_offset=0" >> "$d/meta"
sed -i.bak "s/^resumes=.*/resumes=$n/; s/^turn_offset=.*/turn_offset=$off/" "$d/meta" 2>/dev/null && rm -f "$d/meta.bak" && grep -q "^resumes=$n\$" "$d/meta" && grep -q "^turn_offset=$off\$" "$d/meta" &&
  { [ "$kind" != claude ] || { meta_set "$d" channel stream-json proc_offset "$off" input_from "$from" awaiting "$mid"; }; } ||
  { mv -f "$d/meta.prev" "$d/meta"; echo "UNSTICK REFUSED $BOX/$name: cannot update $d/meta"; exit 1; }
# The previous terminal state is evidence until the resume has really started: set it aside,
# and put it back (with the previous meta) if tmux refuses.
if [ -e "$d/exit" ]; then mv -f "$d/exit" "$d/exit.prev" 2>/dev/null && [ ! -e "$d/exit" ] || { mv -f "$d/meta.prev" "$d/meta"; echo "UNSTICK REFUSED $BOX/$name: cannot set aside $d/exit"; exit 1; }; fi
# The message is the resumed process's first input line; on_exit takes it back if tmux refuses.
if [ "$kind" = claude ]; then
  ilines=$il
  printf '%s\n' "$line" >> "$d/input.jsonl" 2>/dev/null || { echo "UNSTICK REFUSED $BOX/$name: cannot append to $d/input.jsonl"; exit 1; }
fi
tm_worker "$name" "$d"; trc=$?
if [ "$trc" = 2 ]; then
  started=1   # run.sh ran: meta and the input line describe that run; the previous exit goes, as on a start
  echo "UNSTICK REFUSED $BOX/$name: tmux failed after the resumed run.sh had started, so it was not tried again; the record describes that run: \`fleet-worker.sh status $BOX $name\` reads it"; exit 1
fi
if [ "$trc" != 0 ]; then
  [ -e "$d/exit.prev" ] && mv -f "$d/exit.prev" "$d/exit"
  mv -f "$d/meta.prev" "$d/meta"
  echo "UNSTICK REFUSED $BOX/$name: tmux failed (previous exit record and meta kept)"; exit 1
fi
started=1
tmux_gh_release
release_lock "$blaunch"; blaunch=""
rm -f "$d/exit.prev" "$d/meta.prev"
if [ "$given" = 1 ]; then
  { args_save "$d" "$@" && model_meta "$d" "$kind" "$@"; } || argsrc="given, NOT recorded for later resumes (cannot write $d/cli-args or meta)"
fi
echo "RESUMED $BOX/$name kind=$kind session=$sid resume=$n model=$(meta_get "$d" model) args=$argsrc message=$d/messages/$stamp.md ($why)"
"""


# RECORD_TARGET (ludics#1459): the record's repository for the near side's lease gate, after
# TARGET_READER. Read under the worker's lock -- the one launch (--replace included),
# unstick and close take -- so it never sees a record half replaced (the old meta moved aside, the
# new one not yet written), and refused while another holds it. Prints the `target_repo=` line, or
# nothing for no record or one from before the field (any lease admits those); exit 1 for a lock
# held or a meta that is there and cannot be read, so the fence never opens on an unread record.
RECORD_ARGS = NamedArgs("record-target", "name")
RECORD_TARGET = TARGET_READER + RECORD_ARGS.take + r"""d="$WORKERS/$name"
mkdir -p "$STATE/locks"; wlock="$STATE/locks/$name"
msg=$(take_lock "$wlock" 0 "lock") || { echo "another launch or unstick of this name is in progress ($msg)"; exit 1; }
trap 'release_lock "$wlock"' EXIT; trap 'exit 143' TERM HUP INT
[ -e "$d/meta" ] || exit 0
target_line "$d" || { echo "cannot read $d/meta"; exit 1; }
"""


# close: the end of a claude worker's life, after VERDICT. Its process outlives every turn, so
# "finished" is the hand-back turn ended (IDLE) AND the input closed: killing the feeder closes the
# CLI's stdin, the CLI exits, run.sh records `exit`, and the verdict of the last turn is printed as
# attach would (DONE/FAILED, exit 0/1). A worker mid-turn, with background tasks listed, or whose
# latest message has no reply yet (attach's own condition) is refused: close is never an interrupt
# (that is `unstick --kill`). A worker already ended prints its verdict as it stands, so a
# close-out can run close over every worker it finished. Args: CLOSE_ARGS (exp_target is RECORD_TARGET's
# line, re-read with TARGET_READER under the lock as UNSTICK does).
CLOSE_ARGS = NamedArgs("close", "name cwait exp_target")
CLOSE = TARGET_READER + CLOSE_ARGS.take + r"""d="$WORKERS/$name"
[ -f "$d/meta" ] || { echo "CLOSE REFUSED $BOX/$name: never launched here"; exit 1; }
mkdir -p "$STATE/locks"; wlock="$STATE/locks/$name"
msg=$(take_lock "$wlock" 0 "lock") || { echo "CLOSE REFUSED $BOX/$name: another launch, unstick or close of this name is in progress ($msg)"; exit 1; }
trap 'release_lock "$wlock"' EXIT; trap 'exit 143' TERM HUP INT
{ have=$(target_line "$d") && [ "$have" = "$exp_target" ]; } ||
  { echo "CLOSE REFUSED $BOX/$name: its record's repository could not be read or changed after the lease was checked (a --replace?) -- close it again"; exit 1; }
# An ended worker's verdict as it stands -- after ending a feeder that outlived its CLI.
running "$name" || { if fpid=$(feeder_of "$name"); then kill "$fpid" 2>/dev/null; fi; verdict "$name"; exit $?; }
state=$(state_of "$name")
if ! alive "$name" || ! is_stream "$name"; then
  echo "CLOSE REFUSED $BOX/$name: $state, not a stream-json worker with its session up (a one-shot or orphaned CLI ends with its turn) -- wait for it, or \`unstick --kill\`"; exit 1
fi
# The tuple read here decides, never the earlier state: a turn can start in between.
read -r t bg res <<< "$(turn_state "$name")"
[ "$t $bg" = "ended 0" ] || { echo "CLOSE REFUSED $BOX/$name: not idle (turn=$t, background_tasks=$bg) -- wait for attach's IDLE, or \`unstick --kill\` to interrupt"; exit 1; }
# attach's own condition: the latest message sent has had its reply. An appended line not yet
# read would be dropped by closing the input under it.
[ "$res" = 1 ] || { echo "CLOSE REFUSED $BOX/$name: idle, but the latest message sent has no reply yet (unread, or not yet answered) -- wait for attach's IDLE"; exit 1; }
fpid=$(feeder_of "$name") || { echo "CLOSE REFUSED $BOX/$name: no live feeder on $d/input.jsonl, so its input is closed already or was never fed -- \`attach\` waits for the CLI, \`unstick --kill\` ends it"; exit 1; }
kill "$fpid" 2>/dev/null
# The session ends only after run.sh has written `exit`, so the verdict never reads it half-written.
# `running`, not `alive`: a CLI that outlived its tmux session can still write and commit.
waited=0; looks=0
while running "$name" && [ "$waited" -lt $((10#$cwait * 1000)) ]; do nap 1000 $((10#$cwait * 1000)); done
if running "$name"; then echo "CLOSE PENDING $BOX/$name: its input closed ${cwait}s ago and the CLI still runs ($(state_of "$name")) -- \`attach\` waits for its exit"; exit 1; fi
verdict "$name"
"""


# `ls`: the box's worker inventory. No args.
LS = r"""[ -d "$WORKERS" ] || { echo "$BOX: no workers"; exit 0; }
found=0
for d in "$WORKERS"/*/; do
  [ -f "$d/meta" ] || continue
  found=1
  name=$(basename "$d")
  state=$(state_of "$name")
  echo "$BOX/$name $state kind=$(meta_get "$d" kind) launched=$(meta_get "$d" launched_at) by=$(meta_get "$d" coordinator) quiet=$(( $(now) - $(mtime "$d/stream.jsonl") ))s cwd=$(meta_get "$d" cwd)"
done
[ "$found" = 1 ] || echo "$BOX: no workers"
"""

"""The coordinator leases and the halts: ``claim``, ``release``, ``coordinator``, ``halt``,
``resume-launches``, ``halted``, and the anchor gate that launch, unstick, close and the native
``gate`` read first.

A lease is a SET OF REPOSITORIES (ludics#1429): several coordinators run at once, each holding a
set, and the live sets are disjoint, so a repository belongs to at most one wave. A coordinator
session holds at most one lease. All of it lives on the anchor box (FLEET_ANCHOR), never on the box
a coordinator runs on:

  $ANCHOR_STATE/leases/<id>/lease   a lease, in THE LEASE GRAMMAR below
  $ANCHOR_STATE/leases/<id>/HALT    that wave's halt, while it stands
  $ANCHOR_STATE/HALT                the fleet-wide halt: any lease holder sets and lifts it
  $ANCHOR_STATE/COORDINATOR.lock    the one lock every lease mutation takes (the prelude's ``take_lock``)

``<id>`` is fixed at the first claim and survives adoption, so a wave's halt and its boards stay
with its lease. The repositories keep the order they were named in: the first is the wave's CORE
project, whose name the wave's id and paths are built from (``wave-<date>-<core>``), and it stays
first through growth and adoption while held. Releasing it leaves the remaining repositories in
order without changing the wave's id. Repositories are compared lower-cased, as GitHub compares them. An anchor that does
not answer is ``<VERB> UNREACHABLE <anchor>``, exit 4, never a verdict about a lease (UNRESOLVED when
ssh refused its name: sshlog.py).

Named release only changes the caller's existing lease under the anchor lock. A regular lease
file or a link to one is replaced or unlinked at the lease entry itself. An absent entry owns
nothing. Dangling links, FIFOs, devices, directories and all other non-regular entries are
unread (lease_entry). No caller-supplied path, including a descriptor path, is a destination.

THE LEASE GRAMMAR (ludics#1549), a closed list -- what claim writes and nothing else. A lease is
lines, each of exactly one of these forms:

  host=<text>                exactly once
  token=<text>               exactly once, <text> not empty
  since=<text>               exactly once
  repo=<owner>/<name>        once or more, each part [A-Za-z0-9_.-]+ (revision.REPOSITORY)

where every byte of the file is printable ASCII or a line's newline (no tab, CR or NUL; claim refuses a
host or token outside that before writing, ludics#1462), no line is empty, and the trailing newlines
are dropped. A file off the grammar is no lease to anyone: it reads as UNREAD, its repositories'
ownership unknown, and every reader that must know it refuses -- never "held by nobody", never
"launches open". ``lease_parse`` in LEASES is the grammar's one reader; a new spelling is a change
to it, never a reader's own leniency.

THE ONE-MACHINE RULE (ludics#1562, the maintainer's decision there): ``~/ludics`` serves every box
its skills, so a wave on the skills repository (FLEET_SKILLS_REPOSITORY, lukstafi/ludics) changes
the scripts under any coordinator beside it. The launch gate -- ``gate`` and ``launch``, and so
``wave launch`` and the driver; ``anchor_gate(cotenancy=True)`` -- refuses while the caller's lease
and another live lease are held on the same machine and either set holds that repository, and
warns only (stderr, exit unchanged) when they are on distinct machines. A lease's machine is its
recorded ``host=`` up to the first ``/`` (claim writes ``<hostname -s>/<coordinator id>``), mapped
to a fleet box by the coordinator's FLEET_HOSTNAME_MAP, else that host part lower-cased; both
sides are read from the leases, never from the caller's live hostname. Fail-closed: an entry that
cannot be read, or a relevant lease naming no machine, refuses. Boundary: it reads the gate's own
lease scan and nothing else (no plan, board or registry); it applies to the launch verbs only, not
to the lifecycle of a launched wave (deliver, unstick, close ...); a hand merge holds no lease and
is not covered.

THE HALT'S SCOPE (ludics#807). A halt of either scope refuses new workers (``launch``, ``gate``, ``wave
prep``, the driver's queue). ``all`` also refuses runs, as registry.py's WHAT A HALT ADMITS says;
``launches`` refuses none, for a red no run depends on, which the reason must explain (``halt`` cannot
check that it does). A marker is ``<stamp> id=<id> <reason>``, and only the exact word
``scope=launches@<id>``, that same id, between the id and the reason makes it ``launches``: a marker with
no id, no scope word or another word there is ``all``. The id is minted when the halt is set, so no reason
an older copy writes, ``scope=launches ...`` included, is taken for a scope unless it copies this halt's own
word. An older copy takes the word for the reason's first, so it reads a full halt, and its update, which
drops the word, widens the halt. ``halt`` writes no word for ``all``, except ``scope=all@<id>`` before a
reason that itself begins with a word of this halt's.
  - Over a standing halt, ``halt`` keeps the id and the wider scope, whichever was asked first; only
    ``resume-launches`` and a new halt narrow it.
  - Where the fleet-wide halt and the wave's own both stand, the wider is the one read, the
    fleet-wide one on a tie: a fleet-wide ``launches`` neither hides the wave's ``all`` nor stops the
    runs of its triage owner. That owner's launch still waits for the fleet-wide halt's end.
"""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass

from ludics import cli
from ludics.fleetworker import identity
from ludics.fleetworker.config import Config, detect_local_box, short_hostname
from ludics.fleetworker.identity import check_identity, die, my_token
from ludics.fleetworker.revision import REPOSITORY
from ludics.fleetworker.sshlog import not_reached, refusal_note
from ludics.fleetworker.transport import Done, err, prelude, run_on

# Far-side reads every script below starts with. THE ONE LEASE READER (ludics#1549): a lease file is
# opened and parsed by ``lease_parse`` alone, called by ``lease_scan`` (every lease, through
# ``lease_entry``) and by ``publish`` (the lease it stages, before it replaces one); every other reader -- the caller's
# lease, a repository's holder, a lease's set, the listings -- takes its facts from ``lease_scan``'s
# THE LEASE FACTS.
LEASES = r"""leases="$ANCHOR_STATE/leases"
# THE ABSENCE RULE (ludics#1462: written here alone; the shipped stores take its verdicts from THE
# LEASE FACTS). ``lease_entry <entry>`` reads one entry of the leases directory: 0 when it is a
# directory whose `lease` is a regular file (links to such files work) that ``lease_parse`` reads;
# 2 when that directory is searchable and nothing at all is at its `lease` (no file, no link); and 1
# for anything else -- an entry that is no directory (a file, a link to nothing), a directory that
# cannot be searched, a directory or dangling link in the place of its `lease`, a lease off THE LEASE
# GRAMMAR -- which leaves its repositories' ownership unknown.
lease_entry() {
  [ -d "$1" ] && [ -x "$1" ] || return 1
  if [ ! -e "$1/lease" ] && [ ! -L "$1/lease" ]; then return 2; fi
  [ -f "$1/lease" ] || return 1
  lease_parse "$1/lease"
}
# ``lease_parse <file>``: THE LEASE GRAMMAR's one reader (the module docstring). 0 when the file was
# read and is a lease, its fields set: ``lease_host``, ``lease_since``, ``lease_token`` and
# ``lease_repos`` (tab-separated, in claim order); 1 for anything else, the fields then meaningless.
# The file is opened once, by one ``tr`` whose status is checked, mapping a NUL (which the shell's
# read would drop unseen) to a byte the grammar refuses; the rest is builtins.
lease_parse() {
  local LC_ALL=C rest line repo nl=$'\n' tab=$'\t' hosts=0 tokens=0 sinces=0
  lease_host= lease_since= lease_token= lease_repos=
  rest=$(LC_ALL=C tr '\000' '\001' 2>/dev/null < "$1") || return 1
  case $rest in ''|*[![:print:]"$nl"]*) return 1 ;; esac
  while [ -n "$rest" ]; do
    line=${rest%%"$nl"*}
    if [ "$line" = "$rest" ]; then rest=; else rest=${rest#*"$nl"}; fi
    case $line in
      host=*) hosts=$((hosts + 1)); lease_host=${line#host=} ;;
      token=?*) tokens=$((tokens + 1)); lease_token=${line#token=} ;;
      since=*) sinces=$((sinces + 1)); lease_since=${line#since=} ;;
      repo=*)
        repo=${line#repo=}
        case $repo in
          */*/*|/*|*/|*[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./-]*) return 1 ;;
          */*) lease_repos="${lease_repos:+$lease_repos$tab}$repo" ;;
          *) return 1 ;;
        esac ;;
      *) return 1 ;;
    esac
  done
  [ "$hosts.$tokens.$sinces" = 1.1.1 ] && [ -n "$lease_repos" ]
}
# ``lease_scan [token]`` reads every entry of the leases directory once, by ``lease_entry``, and sets:
#   lease_facts_out  THE LEASE FACTS, one tab-separated line per entry: `live <id> <host> <since>
#                    <repo>...` for a lease that reads (each repository its own field; never its
#                    token), `unread <id>` for an entry that is there and cannot be read, and
#                    `unread` with an empty id for an entry whose name is no lease id (claim names
#                    them `[A-Za-z0-9][A-Za-z0-9._-]*`), so no name can frame a field or a line; no
#                    line for a directory with nothing at its lease path. Dot entries (a claim's
#                    staging file) are no leases;
#   lease_mine       the directory of the first lease, in directory order, that reads and holds
#                    ``token``, from that same read;
#   lease_unread     1 when any entry is unread.
#   lease_unread_names  The original basenames for coordinator's diagnostic only. A name that
#                    is no lease id must stay out of the tab-separated facts.
# Returns 1, nothing set, when the leases directory is there and cannot be searched, or when nothing
# at its path cannot be trusted as nothing: no leases directory is no leases only in a state root
# that is a searchable directory, or that is itself absent from a searchable parent (no ancestor
# above that is walked). For that parent the state root must be absolute (its trailing slashes
# dropped); a relative one with no leases directory is unread.
lease_scan() {
  local d name root="$ANCHOR_STATE" parent tab=$'\t' nl=$'\n'
  lease_facts_out= lease_mine= lease_unread= lease_unread_names=()
  if [ ! -e "$leases" ] && [ ! -L "$leases" ]; then
    while [ "$root" != / ] && [ "${root%/}" != "$root" ]; do root=${root%/}; done
    case $root in /*) ;; *) return 1 ;; esac
    if [ -d "$root" ]; then [ -x "$root" ] || return 1
    elif [ -e "$root" ] || [ -L "$root" ]; then return 1
    else parent=${root%/*}; [ -d "${parent:-/}" ] && [ -x "${parent:-/}" ] || return 1; fi
    return 0
  fi
  [ -d "$leases" ] && [ -r "$leases" ] && [ -x "$leases" ] || return 1
  for d in "$leases"/*; do
    [ -e "$d" ] || [ -L "$d" ] || continue   # the unmatched glob of an empty directory
    name=${d##*/}
    case $name in
      [!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789]*|*[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-]*)
        lease_mark_unread "$name" ""; continue ;;
    esac
    lease_entry "$d"
    case $? in
      0) if [ -z "$lease_mine" ] && [ -n "${1:-}" ] && [ "$lease_token" = "$1" ]; then lease_mine=$d; fi
         lease_facts_out="${lease_facts_out}live$tab$name$tab$lease_host$tab$lease_since$tab$lease_repos$nl" ;;
      1) lease_mark_unread "$name" "$name" ;;
    esac
  done
}
lease_mark_unread() {
  lease_unread=1
  lease_unread_names+=("$1")
  lease_facts_out="${lease_facts_out}unread"$'\t'"$2"$'\n'
}
# Whether every lease can be read: the scan done (``lease_scan [token]``), and no entry unread. A
# lease that is not read leaves its repositories' ownership unknown, which the readers that must
# know it (claim, the listings, the observers' read) take as a refusal.
leases_read() { lease_scan "${1:-}" && [ -z "$lease_unread" ]; }
# ``caller_lease <token>``: the scan for a caller. 0 with ``lease_mine`` its lease's directory, or
# empty when every lease was read and none is the caller's; 1 when that is unknown -- the scan
# failed, or an entry that was not read may be the caller's own.
caller_lease() { lease_scan "${1:-}" || return 1; [ -n "$lease_mine" ] || [ -z "$lease_unread" ]; }
# The readers of THE LEASE FACTS, after a ``lease_scan``. ``lease_next`` takes the next `live` line
# from ``lease_rest`` (set it to ``$lease_facts_out`` to start), 1 past the last, and sets
# ``fact_id``, ``fact_host``, ``fact_since`` and ``fact_repos`` (tab-separated, in claim order).
# Each line ends in a newline and its id, host and since hold no tab (THE LEASE GRAMMAR).
lease_next() {
  local line tab=$'\t' nl=$'\n'
  while [ -n "$lease_rest" ]; do
    line=${lease_rest%%"$nl"*}; lease_rest=${lease_rest#*"$nl"}
    case $line in "live$tab"*) ;; *) continue ;; esac
    line=${line#live"$tab"}
    fact_id=${line%%"$tab"*}; line=${line#*"$tab"}
    fact_host=${line%%"$tab"*}; line=${line#*"$tab"}
    fact_since=${line%%"$tab"*}; fact_repos=${line#*"$tab"}
    return 0
  done
  return 1
}
# ``lease_find <dir>``: the lease that reads in <dir>, its facts set; 1 for none.
lease_find() {
  lease_rest=$lease_facts_out
  while lease_next; do [ "$leases/$fact_id" != "$1" ] || return 0; done
  return 1
}
# ``lease_holds <dir> <repository>``: whether that lease's set names the repository, exactly.
lease_holds() { local tab=$'\t'; lease_find "$1" && case "$tab$fact_repos$tab" in *"$tab$2$tab"*) ;; *) false ;; esac; }
# ``holder_of <repository>`` prints the directory of the lease that reads and holds it, or nothing.
holder_of() {
  local tab=$'\t'
  lease_rest=$lease_facts_out
  while lease_next; do
    case "$tab$fact_repos$tab" in *"$tab$1$tab"*) printf '%s\n' "$leases/$fact_id"; return 0 ;; esac
  done
}
# The set space-joined, and `<host> since <since> [<set>]`: of the facts set (``fact_*``), or of
# the lease in <dir>. Each moves ``lease_rest`` and ``fact_*``: call it in a $(...) inside a loop.
fact_set() { local tab=$'\t'; printf '%s' "${fact_repos//"$tab"/ }"; }
fact_line() { printf '%s since %s [%s]' "$fact_host" "$fact_since" "$(fact_set)"; }
lease_set() { lease_find "$1" && fact_set; }
lease_line() { lease_find "$1" && fact_line; }
"""

# ``read_halt <dir>`` reads ``<dir>/HALT``: only no entry in a searchable directory is no halt, and a
# marker that is there must be a readable regular file (links to such files work); anything else is
# unread, returned at once. ``launches_only`` is true of a ``halt_text`` whose scope is ``launches``
# (THE HALT'S SCOPE; registry.py's LAUNCHES_ONLY reads the same). ``standing_halt <lease dir, or
# empty>`` reads the halt that stops that caller: the wider of the fleet-wide one and its own wave's,
# the fleet-wide one on a tie (``halt_scope`` says which it is; ``halt_passed`` is the text of a
# fleet-wide ``launches`` that the wave's own ``all`` was read past).
HALT_STATE = r"""read_halt() {
  halt_present=0 halt_text=
  f="$1/HALT"
  [ -d "$1" ] && [ -x "$1" ] || return 1
  if [ ! -e "$f" ] && [ ! -L "$f" ]; then return 0; fi
  [ -f "$f" ] || return 1
  halt_text=$(cat "$f" 2>/dev/null) || return 1
  halt_present=1
}
launches_only() {
  [ -n "$(printf '%s\n' "$halt_text" | sed -n '1s/^[^ ][^ ]* id=\([^ ][^ ]*\) scope=launches@\1 .*$/yes/p')" ]
}
standing_halt() {
  halt_scope=" fleet-wide" halt_passed=
  read_halt "$ANCHOR_STATE" || return 1
  [ -n "$1" ] || return 0
  if [ "$halt_present" = 1 ]; then
    launches_only || return 0
    halt_passed=$halt_text
  fi
  read_halt "$1" || return 1
  if [ -z "$halt_passed" ]; then halt_scope=; return 0; fi
  if [ "$halt_present" = 1 ] && ! launches_only; then halt_scope=; return 0; fi
  halt_present=1 halt_text=$halt_passed halt_passed=
}
# ``caller_halt <token>``: ``standing_halt`` for the caller named by its token (after LEASES). The
# fleet-wide halt stops every caller, so it is read first; only past an ``all`` one must the caller's
# lease be known (``caller_lease``): 2 when it is not and no fleet-wide halt stands, 1 a halt that
# cannot be read.
caller_halt() {
  standing_halt "" || return 1
  if [ "$halt_present" = 1 ] && ! launches_only; then return 0; fi
  if ! caller_lease "${1:-}"; then [ "$halt_present" = 1 ] || return 2; return 0; fi
  standing_halt "$lease_mine"
}
"""

# Far side for the anchor: lease + halt checks. Args: verb label force token [lost [repository
# [triage halt]]]. Prints nothing when the coordinator may proceed; otherwise one refusal line, exit
# 1, or ``lost`` (default 1) when the caller holds no lease: THE LOST LEASE STATUS, taken only when
# every lease was read (an entry that was not may be the caller's own, so its loss is unproven: exit
# 1). A repository outside the caller's set is an ordinary refusal: its lease stands. A triage halt
# (registry.py's THE APPOINTED TRIAGE: the generation a triage owner was appointed under) admits past
# a standing halt of that generation only, and past no fleet-wide one beside it; no force lifts the halt for it. ``strict`` (1) also
# refuses when no halt stands: a launch admitted on that halt's red-base override starts under it or
# not at all. ``cotenancy`` (1) prints, on every path that admits, THE ONE-MACHINE RULE's block:
# ``MINE<tab><the caller's lease id>``, THE LEASE FACTS verbatim, ``END`` -- read by ``anchor_gate``.
ANCHOR_GATE = LEASES + HALT_STATE + r"""verb="$1" label="$2" force="$3" token="$4" lost="${5:-1}" repo="${6:-}" pin="${7:-}" strict="${8:-0}" cotenancy="${9:-0}"
cotenancy_facts() { [ "$cotenancy" != 1 ] || printf 'MINE\t%s\n%sEND\n' "${mine##*/}" "$lease_facts_out"; }
caller_lease "$token" || { printf '%s\n' "$verb REFUSED $label: cannot read every lease under $leases on $BOX, so whether you still hold one is unknown"; exit 1; }
mine=$lease_mine
if [ -z "$mine" ]; then
  echo "$verb REFUSED $label: you hold no coordinator lease on the anchor (\`fleet-worker.sh coordinator\` lists who does) -- \`fleet-worker.sh claim --repos <owner/repo>[,...]\` first"; exit "$lost"
fi
if [ -n "$repo" ] && ! lease_holds "$mine" "$repo"; then
  other=$(holder_of "$repo")
  if [ -n "$other" ]; then
    echo "$verb REFUSED $label: $repo is in the lease of $(lease_line "$other") -- adopt that lease with \`fleet-worker.sh claim --take --repos $repo\` only if its coordinator is gone"
  elif [ -n "$lease_unread" ]; then
    printf '%s\n' "$verb REFUSED $label: $repo is not in your lease [$(lease_set "$mine")], and a lease under $leases on $BOX cannot be read, so whether another holds it is unknown"
  else
    echo "$verb REFUSED $label: $repo is not in your lease [$(lease_set "$mine")] -- add it with \`fleet-worker.sh claim --repos $repo\`"
  fi
  exit 1
fi
if [ "$force" != 1 ]; then
  standing_halt "$mine" || { printf '%s\n' "$verb REFUSED $label: cannot read HALT on $BOX; launches refused"; exit 1; }
  if [ "$halt_present" = 1 ]; then
    if [ -n "$pin" ]; then
      generation=$(printf '%s\n' "$halt_text" | sed -n '1s/^[^ ]* id=\([^ ]*\) .*$/\1/p')
      if [ "$generation" = "$pin" ] && [ -z "$halt_passed" ]; then cotenancy_facts; exit 0; fi
      if [ "$generation" = "$pin" ]; then halt_scope=" fleet-wide" halt_text=$halt_passed; fi
      printf '%s\n' "$verb REFUSED $label: launches halted$halt_scope, and the triage was appointed under halt $pin, not this one -- $halt_text"; exit 1
    fi
    printf '%s\n' "$verb REFUSED $label: launches halted$halt_scope -- $halt_text"; exit 1
  fi
  if [ -n "$pin" ] && [ "$strict" = 1 ]; then
    printf '%s\n' "$verb REFUSED $label: the triage's halt $pin no longer stands, and this was admitted on its red-base override"; exit 1
  fi
fi
cotenancy_facts
"""

# Far side after ``ANCHOR_GATE`` (forced: the lease and repository checks only): the standing halt a
# triage owner is appointed under (registry.py's THE APPOINTED TRIAGE). Prints ``TRIAGE HALT <id>``;
# no halt, an unreadable one, and a legacy marker with no id each refuse with one line, exit 1.
TRIAGE_READ = r"""standing_halt "$mine" || { printf '%s\n' "$verb REFUSED $label: cannot read HALT on $BOX"; exit 1; }
[ "$halt_present" = 1 ] || { printf '%s\n' "$verb REFUSED $label: no halt stands; a triage owner is appointed under one (fleet-worker.sh halted)"; exit 1; }
generation=$(printf '%s\n' "$halt_text" | sed -n '1s/^[^ ]* id=\([^ ]*\) .*$/\1/p')
[ -n "$generation" ] || { printf '%s\n' "$verb REFUSED $label: the standing halt$halt_scope has no id (a legacy marker), so no triage can name it"; exit 1; }
printf 'TRIAGE HALT %s\n' "$generation"
"""

# THE LOST LEASE STATUS (ludics#1234): the exit a lease-gated call gives a caller that holds no
# lease when its caller asks for one apart from its other refusals (exit 1). ``execution
# assign`` asks it of its steps (``ASSIGN_STEP_ENV``: the run or window, the unstick) and of its board
# placement write, and exits with it itself, as do the driver's other gated verbs
# (``--lease-status``, independent of assign's input classification). The driver reads that status and
# no diagnostic's words. Free in every caller that asks it: the registry exits 0-5, a far side's
# transport failure is UNREACHABLE.
LEASE_LOST_STATUS = 6
PRINTABLE_ASCII = re.compile(r"[ -~]*")  # what a lease's every line is (THE LEASE GRAMMAR)
ASSIGN_STEP_ENV = "LUDICS_EXECUTION_ASSIGN_STEP"


def lost_status(default: int = 1) -> int:
    """Return LEASE_LOST_STATUS for an ASSIGN_STEP_ENV step, else the caller's default.

    Assign's unstick requests the distinct status even when run outside the driver.
    """
    return LEASE_LOST_STATUS if os.environ.get(ASSIGN_STEP_ENV) == "1" else default


def mutation_failure_status(rc: int) -> int:
    """Pass through an unreachable anchor or lost lease. Other mutation failures return 1."""
    return rc if rc in (4, LEASE_LOST_STATUS) else 1


# Far side: take the lease lock (shared with claim and release), verify the caller still holds a
# lease, then run the mutation with ``mine`` its directory, exported as FLEET_LEASE (the registry
# reads that wave's halt there), and THE LEASE FACTS (``lease_scan``) in ``lease_facts_out``, which
# ``transport.shipped_python`` hands the shipped stores on their file descriptor 4: they read every
# lease's ownership there and open no lease file (ludics#1462). Not exported, the facts reach no
# other process (the halt's, the lock's release), so their size limits nothing. Args: verb token
# lockwait, then the action's. The lease refusal exits @LOST@: ``lease_mutation`` names it (THE LOST
# LEASE STATUS); LEASE_MUTATION is 1. It is taken only when every lease was read: an entry that was
# not may be the caller's own, so "no lease" is unproven and refuses with exit 1.
_LEASE_MUTATION = LEASES + r"""verb="$1" token="$2" lockwait="$3"; shift 3
mkdir -p "$ANCHOR_STATE" 2>/dev/null; lock="$ANCHOR_STATE/COORDINATOR.lock"
msg=$(take_lock "$lock" "$lockwait" "$verb FAILED: lease lock on $BOX") || { echo "$msg"; exit 1; }
trap 'release_lock "$lock"' EXIT
caller_lease "$token" || { echo "$verb REFUSED fleet: cannot read every lease under $leases on $BOX, so whether you still hold one is unknown"; exit 1; }
mine=$lease_mine
[ -n "$mine" ] || { echo "$verb REFUSED fleet: you hold no coordinator lease (adopted since your gate?)"; exit @LOST@; }
export FLEET_LEASE="$mine"
"""


def lease_mutation(lost: int = 1) -> str:
    """The lease-mutation prelude, its lease refusal exiting ``lost`` and every other exit unchanged."""
    return _LEASE_MUTATION.replace("@LOST@", str(lost))


LEASE_MUTATION = lease_mutation()

# Claim and partial release stage under the same lock and rename into place, so a failed write
# never truncates a lease and a reader sees a whole one.
_PUBLISH = r"""publish() {
  local dir="$1" since="$2"; shift 2
  { printf 'host=%s\ntoken=%s\nsince=%s\n' "$host" "$token" "$since" && printf 'repo=%s\n' "$@"; } 2>/dev/null > "$tmp" \
    || { printf '%s\n' "$verb FAILED: could not write the lease at $dir/lease on $BOX (staging it failed); nothing changed"; exit 1; }
  # The staged record is read back as every reader will read it BEFORE it replaces anything.
  lease_parse "$tmp" && [ "$lease_token" = "$token" ] \
    || { printf '%s\n' "$verb FAILED: the lease staged for $dir/lease on $BOX does not read back as this coordinator's lease; nothing changed"; exit 1; }
  mkdir -p "$dir" 2>/dev/null && mv -f "$tmp" "$dir/lease" 2>/dev/null && return 0
  printf '%s\n' "$verb FAILED: could not write the lease at $dir/lease on $BOX; nothing changed"; exit 1
}
# The set ``publish`` read back from the lease it staged (``lease_parse``' ``lease_repos``).
written_set() { fact_repos=$lease_repos; fact_set; }
"""

# Args: host token take lockwait id, then the repositories. Every claim runs under the one lock, so
# two claims cannot both find a repository free.
#   plain   refuses a repository another lease holds; else founds the caller's lease on the set, in
#           the order named (the first is the core), or appends to the lease it already holds the
#           repositories that are new to it
#   --take  adopts the ONE lease that holds every named repository, with its whole set and nothing
#           else; refused for a caller that already holds another lease
CLAIM = LEASES + _PUBLISH + r"""verb=CLAIM host="$1" token="$2" take="$3" lockwait="$4" id="$5"; shift 5
mkdir -p "$leases" 2>/dev/null; lock="$ANCHOR_STATE/COORDINATOR.lock"
msg=$(take_lock "$lock" "$lockwait" "CLAIM FAILED: lease lock on $BOX") || { echo "$msg"; exit 1; }
tmp="$leases/.claim.$$"; trap 'rm -f "$tmp"; release_lock "$lock"' EXIT
claimed() { echo "$1"; exit 0; }
# A repository is shown free only by reading every lease.
leases_read "$token" || { echo "CLAIM FAILED: cannot read every lease under $leases on $BOX, so no repository can be shown free"; exit 1; }
mine=$lease_mine; now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if [ "$take" = 1 ]; then
  if [ -n "$mine" ]; then
    for r; do
      lease_holds "$mine" "$r" || { echo "CLAIM REFUSED: you already hold a lease, [$(lease_set "$mine")], and a coordinator holds one -- adopt from a session that holds none"; exit 1; }
    done
    claimed "CLAIMED already held by $(lease_line "$mine")"
  fi
  target=
  for r; do
    h=$(holder_of "$r")
    [ -n "$h" ] || { echo "CLAIM REFUSED: no lease holds $r, so there is nothing to adopt -- claim it without --take"; exit 1; }
    [ -z "$target" ] || [ "$h" = "$target" ] || { echo "CLAIM REFUSED: $1 and $r are in two leases -- --take adopts one lease"; exit 1; }
    target="$h"
  done
  lease_find "$target"; was=$(fact_line)
  publish "$target" "$now" $fact_repos
  claimed "CLAIMED (adopted) coordinator lease on $BOX for $host: [$(written_set)] -- was $was"
fi
for r; do
  h=$(holder_of "$r")
  if [ -n "$h" ] && [ "$h" != "$mine" ]; then
    echo "CLAIM REFUSED: $r is in the lease of $(lease_line "$h") -- a wave is in flight there; adopt with --take only if that coordinator is gone"; exit 1
  fi
done
if [ -z "$mine" ]; then
  publish "$leases/$id" "$now" "$@"
  claimed "CLAIMED coordinator lease on $BOX for $host: [$*]"
fi
added=
for r; do lease_holds "$mine" "$r" || added="$added $r"; done
[ -n "$added" ] || claimed "CLAIMED already held by $(lease_line "$mine")"
lease_find "$mine"
publish "$mine" "$fact_since" $fact_repos $added
claimed "CLAIMED coordinator lease on $BOX for $host: added$added -- now [$(written_set)]"
"""

# Under the claims' lock, so a release racing an adoption cannot remove the successor's lease. A
# wave's standing halt refuses the release: removed with the lease, it would let the next wave on
# those repositories launch into the red. Args: token lockwait [repository].
RELEASE = LEASES + _PUBLISH + r"""verb=RELEASE token="$1" lockwait="$2" repo="${3:-}"; lock="$ANCHOR_STATE/COORDINATOR.lock"
msg=$(take_lock "$lock" "$lockwait" "RELEASE FAILED: lease lock on $BOX") || { echo "$msg -- the lease is still held"; exit 1; }
trap 'release_lock "$lock"' EXIT
caller_lease "$token" || { echo "RELEASE FAILED: cannot read every lease under $leases on $BOX, so whether you hold one is unknown"; exit 1; }
mine=$lease_mine
if [ -n "$repo" ]; then
  # Claim writes lowercase, but the lease grammar also admits mixed case. Preserve the spelling
  # and order of every other field. The grammar excludes whitespace and glob characters.
  matched=; set --
  if lease_find "$mine"; then
    LC_ALL=C
    shopt -s nocasematch
    for r in $fact_repos; do case "$r" in "$repo") matched=1 ;; *) set -- "$@" "$r" ;; esac; done
    shopt -u nocasematch
  fi
  [ -n "$matched" ] || { printf '%s\n' "RELEASE REFUSED: $repo is not in your lease"; exit 1; }
fi
[ -n "$mine" ] || { echo "RELEASE: you hold no lease"; exit 0; }
if [ -e "$mine/HALT" ] || [ -L "$mine/HALT" ]; then
  echo "RELEASE REFUSED: this wave's halt stands -- \`fleet-worker.sh resume-launches\` once the red is fixed, then release"; exit 1
fi
if [ -n "$repo" ] && [ "$#" -gt 0 ]; then
  # Stage beside the lease even when its directory links to another filesystem.
  tmp=$(mktemp "$mine/.claim.XXXXXXXX") || { printf '%s\n' "RELEASE FAILED: cannot stage the lease on $BOX"; exit 1; }
  trap 'rm -f "$tmp"; release_lock "$lock"' EXIT
  host=$fact_host
  publish "$mine" "$fact_since" "$@"
  printf '%s\n' "RELEASED $repo on $BOX -- still held [$(written_set)]"; exit 0
fi
repos=$(lease_set "$mine")
rm -f "$mine/lease" 2>/dev/null
[ ! -e "$mine/lease" ] || { echo "RELEASE FAILED: could not remove $mine/lease on $BOX -- the lease is still held"; exit 1; }
rmdir "$mine" 2>/dev/null
echo "RELEASED coordinator lease on $BOX: [$repos]"
"""

# Every lease, the caller's marked: exit 0 the caller holds one, 1 only others do or a lease cannot
# be read, 3 nobody. Args: token.
COORDINATOR = LEASES + r"""leases_read "$1" || {
  printf '%s\n' "COORDINATOR: cannot read every lease under $leases on $BOX"
  [ -z "$lease_unread" ] || LC_ALL=C printf 'unread %q\n' "${lease_unread_names[@]}"
  exit 1
}
mine=$lease_mine any=0 lease_rest=$lease_facts_out
while lease_next; do
  any=1
  if [ "$leases/$fact_id" = "$mine" ]; then echo "COORDINATOR: you, $(fact_line)"; else echo "COORDINATOR: $(fact_line) (not you)"; fi
done
[ "$any" = 1 ] || { echo "COORDINATOR: nobody holds a lease on $BOX"; exit 3; }
[ -n "$mine" ] || exit 1
"""

# After LEASE_MUTATION. Args: fleet|wave reason halt-id launches|all (THE HALT'S SCOPE). A halt keeps the identity of the halt it
# updates (the generation the registry binds a triage reservation to); a legacy marker with no id
# keeps its first line as the generation and has the update appended.
HALT = HALT_STATE + r"""dir="$mine" said="HALTED"; [ "$1" != fleet ] || { dir="$ANCHOR_STATE"; said="HALTED fleet-wide"; }
halt="$dir/HALT"; halt_id="$3" scope="${4:-all}" note=
read_halt "$dir" || { printf '%s\n' "HALT FAILED: cannot read $halt on $BOX; marker kept"; exit 1; }
if [ "$halt_present" = 1 ]; then
  existing_id=$(sed -n '1s/^[^ ]* id=\([^ ]*\) .*/\1/p' "$halt")
  if [ -z "$existing_id" ]; then
    # Legacy markers have no ID: retain their first line as the generation, append the update.
    if printf 'update %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$2" >> "$halt"; then
      echo "$said: launches refused until resume-launches -- $2"
      [ "$scope" = all ] || echo "scope all: the standing halt has no id, so no scope, and still refuses runs"
      exit 0
    fi
    echo "HALT FAILED: cannot update $halt on $BOX"; exit 1
  fi
  halt_id="$existing_id"
  if launches_only; then
    [ "$scope" = launches ] || note="scope all: widened from launches, so runs are refused too"
  elif [ "$scope" = launches ]; then
    scope=all note="scope all: the standing halt refuses runs too, and the wider scope stands -- to narrow it, resume-launches, then halt --scope launches (a new halt)"
  fi
fi
word=
case "$scope:$2" in
  launches:*) word="scope=launches@$halt_id "; note="scope launches: this halt refuses new workers only, no reservation and no window -- its reason must say why no run depends on the red" ;;
  "all:scope="*"@$halt_id "*) word="scope=all@$halt_id " ;;
esac
if ! printf '%s id=%s %s%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$halt_id" "$word" "$2" > "$halt" 2>/dev/null || ! read_halt "$dir" || [ "$halt_present" != 1 ]; then
  echo "HALT FAILED: cannot write $halt on $BOX -- NOT halted"; exit 1
fi
echo "$said: launches refused until resume-launches -- $2"
[ -z "$note" ] || echo "$note"
"""

# After LEASE_MUTATION. Args: fleet|wave. Lifting one halt says so when the other still stands.
RESUME = HALT_STATE + r"""dir="$mine" other="$ANCHOR_STATE" still="the fleet-wide halt"
[ "$1" != fleet ] || { dir="$ANCHOR_STATE"; other="$mine"; still="this wave's halt"; }
f="$dir/HALT"
if [ -f "$f" ]; then
  was=$(cat "$f"); rm -f "$f" 2>/dev/null
  [ ! -e "$f" ] || { echo "RESUME-LAUNCHES FAILED: cannot remove $f on $BOX -- still halted"; exit 1; }
  echo "RESUMED launches (was: $was)"
else echo "launches were not halted"; fi
if ! read_halt "$other" || [ "$halt_present" = 1 ]; then printf '%s\n' "$still still stands: ${halt_text:-unread}"; fi
"""

# The halt that stops the caller (``standing_halt``); a caller with no lease reads the fleet-wide
# one alone (a fleet-wide ``launches`` read past is a second line, so the heartbeat sees it come and go,
# since it still holds the triage owner's launch), and one whose lease is unknown (``caller_lease``) past no fleet-wide halt is refused.
# Args: token.
HALTED = LEASES + HALT_STATE + r"""caller_halt "${1:-}"; read=$?
[ "$read" != 1 ] || { printf '%s\n' "HALTED: cannot read HALT on $BOX; launches refused"; exit 1; }
[ "$read" != 2 ] || { printf '%s\n' "HALTED: cannot read every lease under $leases on $BOX, so whether your wave's halt stops you is unknown; launches refused"; exit 1; }
if [ "$halt_present" = 1 ]; then
  printf '%s\n' "HALTED$halt_scope $halt_text"
  [ -z "$halt_passed" ] || printf '%s\n' "HALTED fleet-wide $halt_passed"; exit 1
fi
printf '%s\n' "launches open"
"""

# Far side for ``status --json`` (ludics#1165): what an observer may see of the leases and the halts,
# with no lock, no lease and no identity (a lease is published by rename, a halt by its own
# writes). A fixed protocol, read fail-closed by ``parse_anchor_facts``: the fleet-wide halt, then a
# ``leases=absent|present|unread`` line (unread when ``leases_read`` fails), then for each lease a ``lease`` line, its ``host=``,
# ``since=`` and ``repos=`` lines (from THE LEASE FACTS, which carry no token) and its halt. A halt is ``halt=absent``, ``halt=unread``, or ``halt=present <n>``
# followed by the marker's text, its <n> lines.
ANCHOR_FACTS = LEASES + HALT_STATE + r"""say_halt() {
  if ! read_halt "$1"; then echo "halt=unread"
  elif [ "$halt_present" = 1 ]; then printf 'halt=present %s\n%s\n' "$(printf '%s\n' "$halt_text" | wc -l | tr -d ' ')" "$halt_text"
  else echo "halt=absent"; fi
}
say_halt "$ANCHOR_STATE"
if ! leases_read; then echo "leases=unread"
elif [ ! -d "$leases" ]; then echo "leases=absent"
else
  echo "leases=present"
  lease_rest=$lease_facts_out
  while lease_next; do
    printf 'lease\nhost=%s\nsince=%s\nrepos=%s\n' "$fact_host" "$fact_since" "$(fact_set)"
    say_halt "$leases/$fact_id"
  done
fi
"""


@dataclass(frozen=True)
class Halt:
    """One halt as ``ANCHOR_FACTS`` reads it: ``state`` absent, present (with ``text``) or unread."""

    state: str = "unread"
    text: str | None = None


@dataclass(frozen=True)
class LeaseFacts:
    host: str | None
    since: str | None
    repos: list[str]
    halt: Halt


@dataclass(frozen=True)
class AnchorFacts:
    """``ANCHOR_FACTS``' answer: the fleet-wide halt, and the leases (None when unread; ``why`` says why)."""

    halt: Halt = Halt()
    leases: list[LeaseFacts] | None = None
    why: str = ""


def parse_anchor_facts(out: str) -> AnchorFacts:
    """``ANCHOR_FACTS``' protocol, fail-closed: anything off it reads every state unread."""
    lines = out.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    at = 0

    def line() -> str | None:
        nonlocal at
        at += 1
        return lines[at - 1] if at <= len(lines) else None

    def halt() -> Halt | None:
        said = line()
        if said in ("halt=absent", "halt=unread"):
            return Halt(said.removeprefix("halt="))
        count = (said or "").removeprefix("halt=present ")
        if said is None or count == said or not (count.isascii() and count.isdigit()) or at + int(count) > len(lines):
            return None
        text = [line() or "" for _ in range(int(count))]
        return Halt("present", "\n".join(text))

    off = AnchorFacts(why="the anchor's answer is not the lease/halt protocol")
    fleet = halt()
    state = line()
    if fleet is None or state not in ("leases=absent", "leases=present", "leases=unread"):
        return off
    leases: list[LeaseFacts] = []
    while state == "leases=present" and at < len(lines):
        head, host, since, repos = line(), line(), line(), line()
        found = halt()
        if head != "lease" or host is None or since is None or repos is None or found is None \
                or not (host.startswith("host=") and since.startswith("since=") and repos.startswith("repos=")):
            return off
        leases.append(LeaseFacts(host.removeprefix("host=") or None, since.removeprefix("since=") or None,
                                 repos.removeprefix("repos=").split(), found))
    if at != len(lines):
        return off
    return AnchorFacts(fleet, None if state == "leases=unread" else leases)


def anchor_facts(cfg: Config) -> AnchorFacts | Done:
    """The leases (host, since, repositories, halt) and the fleet-wide halt, read on the anchor with
    no lease; the unreachable Done when the anchor did not answer."""
    done = run_on(cfg, cfg.anchor, prelude(cfg, cfg.anchor) + ANCHOR_FACTS, [], capture=True)
    if done.unreachable:
        return done
    if done.rc != 0:
        return AnchorFacts(why=f"the anchor's read exited {done.rc}")
    return parse_anchor_facts(done.out)


def _anchor(cfg: Config, script: str, args: list[str], unreached: Callable[[Done], str], *,
            to_stderr: bool = False) -> int:
    """The far script's exit on the anchor; ``to_stderr`` puts what it says on stderr (a caller whose stdout is data);
    ``unreached`` gives the line of an anchor ssh did not reach."""
    done = run_on(cfg, cfg.anchor, prelude(cfg, cfg.anchor) + script, args, stdout_to_stderr=to_stderr)
    if done.unreachable:
        (err if to_stderr else cli.say)(unreached(done))
        return 4
    return done.rc


def _unreached(cfg: Config, verb: str) -> Callable[[Done], str]:
    return lambda done: not_reached(done, verb, cfg.anchor)


def _gate_unreached(cfg: Config, verb: str, label: str) -> Callable[[Done], str]:
    return lambda done: (f"{verb} REFUSED {label}: anchor {cfg.anchor} {'unresolved' if done.unresolved else 'unreachable'}"
                         f" (lease and halt live there){refusal_note(done)}")


def _gate_repo(verb: str, label: str, repo: str) -> str | None:
    """The anchor gate's repository word: "" for no repository (any lease admits the caller), an
    ``owner/repo`` lower-cased, or None with the refusal printed for any other non-empty value --
    never "", which would widen a typo to every lease (ludics#1547)."""
    if not repo:
        return ""
    if REPOSITORY.fullmatch(repo):
        return repo.lower()
    # repr, not shlex.quote: a line break in the value stays escaped, so the refusal is one line.
    cli.say(f"{verb} REFUSED {label}: the repository {repo!r} is not an owner/repo, so no lease can be told to hold it")
    return None


@dataclass(frozen=True)
class Held:
    """One live lease of THE LEASE FACTS: its id, holder (``host=``), since and set."""

    id: str
    host: str
    since: str
    repos: tuple[str, ...]

    def line(self) -> str:
        """``lease <id> of <host> since <since> [<set>]``: LEASES' ``lease_line``, with the id."""
        return f"lease {self.id} of {self.host} since {self.since} [{' '.join(self.repos)}]"


def parse_cotenancy(out: str) -> tuple[str, list[Held], list[str]] | None:
    """ANCHOR_GATE's cotenancy block, fail-closed: ``(the caller's lease id, every live lease, the
    unread entries' ids)``, or None for anything off it -- no ``MINE`` line first, no ``END`` last,
    a line that is neither ``live`` with its four fields nor ``unread`` with its one."""
    lines = out.split("\n")
    if len(lines) < 3 or lines[-1] != "" or lines[-2] != "END" or not lines[0].startswith("MINE\t"):
        return None
    mine = lines[0].removeprefix("MINE\t")
    live: list[Held] = []
    unread: list[str] = []
    for line in lines[1:-2]:
        fields = line.split("\t")
        if fields[0] == "live" and len(fields) >= 5 and fields[1] and all(fields[4:]):
            live.append(Held(fields[1], fields[2], fields[3], tuple(fields[4:])))
        elif fields[0] == "unread" and len(fields) == 2:
            unread.append(fields[1])
        else:
            return None
    return (mine, live, unread) if mine and "\t" not in mine else None


def machine_of(host: str, hostname_map: str) -> str:
    """A lease holder's machine (THE ONE-MACHINE RULE): its host up to the first ``/``, as the
    hostname map's box, else that host part; lower-cased either way, so a map entry naming a box in
    another case still meets the box's own hostname; "" when the host names none."""
    name = host.split("/", 1)[0]
    return (detect_local_box(hostname_map, name) or name).lower() if name else ""


def one_machine(mine_id: str, live: list[Held], unread: list[str], skills: str,
                hostname_map: str) -> tuple[list[str], list[str]]:
    """THE ONE-MACHINE RULE over one read of the leases, ``skills`` lower-cased: ``(refusals,
    warnings)``, each a reason (the words after ``<VERB> REFUSED|NOTE <label>: ``). Every peer is
    judged before any verdict, so a remote peer read first cannot mask a local one."""
    refusals: list[str] = []
    warnings: list[str] = []
    rule = f"one coordinator per machine while either lease holds the skills repository {skills} (ludics#1562)"
    for entry in unread:
        refusals.append(f"lease entry {entry!r} on the anchor cannot be read, so whether its coordinator shares this"
                        f" machine is unknown (fail-closed) -- {rule}; launches refuse until that entry is repaired"
                        " or removed")
    mine = next((held for held in live if held.id == mine_id), None)
    if mine is None:
        return [*refusals, f"your lease {mine_id!r} is not among the leases the anchor read -- {rule}"], []
    here = machine_of(mine.host, hostname_map)
    for other in live:
        if other.id == mine_id:
            continue
        # Compared lower-cased, as GitHub compares them: the grammar admits any case in a lease.
        ours = skills in (repo.lower() for repo in mine.repos)
        theirs = skills in (repo.lower() for repo in other.repos)
        if not (ours or theirs):
            continue
        who = "both sets hold" if ours and theirs else "your set holds" if ours else "its set holds"
        there = machine_of(other.host, hostname_map)
        if not here or not there:
            nameless = f"your {mine.line()}" if not here else other.line()
            refusals.append(f"{nameless} names no machine, so whether {other.line() if not here else 'it'} shares"
                            f" this coordinator's machine is unknown (fail-closed), and {who} the skills repository"
                            f" {skills} -- {rule}")
        elif here == there:
            refusals.append(f"{other.line()} is held on {there}, this coordinator's machine too, and {who} the skills"
                            f" repository {skills} -- {rule}: run one of the two from another machine, or wait for"
                            " that lease's release")
        else:
            warnings.append(f"{other.line()} is held on {there}, another machine than this coordinator's ({here}), and"
                            f" {who} the skills repository {skills} -- allowed across machines (ludics#1562)")
    return refusals, warnings


_NOTED: set[str] = set()  # the one-machine warnings this process has said: once per identical line


def anchor_gate(cfg: Config, verb: str, label: str, force: bool, lost: int | None = None, repo: str = "",
                triage_halt: str = "", strict: bool = False, cotenancy: bool = False, *, to_stderr: bool = False) -> int:
    """0 proceed, 1 refused (its line printed: a halt, ``repo`` outside the caller's lease, or a
    non-empty ``repo`` that is not an owner/repo, refused before the anchor is asked), the
    requested loss status (THE LOST LEASE STATUS) for a caller that holds no lease, 4 the anchor did
    not answer. A ``triage_halt`` (with ``force`` false) admits past a standing halt of that
    generation only (registry.py's THE APPOINTED TRIAGE), and with ``strict`` only while it stands.
    ``to_stderr``: the far side's lines go to stderr (assign's ``--wake``, whose stdout is the message).
    ``cotenancy`` (the launch verbs) also applies THE ONE-MACHINE RULE, which no ``force`` lifts."""
    check_identity(cfg)
    word = _gate_repo(verb, label, repo)
    if word is None:
        return 1
    args = [verb, label, "1" if force else "0", my_token(cfg), str(cfg.lease_loss_status if lost is None else lost),
            word, triage_halt, "1" if strict else "0"]
    unreached = _gate_unreached(cfg, verb, label)
    if not cotenancy:
        return _anchor(cfg, ANCHOR_GATE, args, unreached, to_stderr=to_stderr)
    say = err if to_stderr else cli.say
    skills = cfg.skills_repository
    if not REPOSITORY.fullmatch(skills):
        say(f"{verb} REFUSED {label}: FLEET_SKILLS_REPOSITORY {skills!r} is not an owner/repo, so no lease can be"
                " told to hold the skills repository")
        return 1
    done = run_on(cfg, cfg.anchor, prelude(cfg, cfg.anchor) + ANCHOR_GATE, [*args, "1"], capture=True)
    if done.unreachable:
        say(unreached(done))
        return 4
    if done.rc != 0:
        if done.out.rstrip("\n"):
            say(done.out.rstrip("\n"))
        return done.rc
    read = parse_cotenancy(done.out)
    if read is None:
        say(f"{verb} REFUSED {label}: the anchor's answer is not the lease facts the one-machine rule reads"
                " (ludics#1562)")
        return 1
    refusals, warnings = one_machine(*read, skills.lower(), cfg.hostname_map)
    for reason in refusals:
        say(f"{verb} REFUSED {label}: {reason}")
    if refusals:
        return 1
    for reason in warnings:
        line = f"{verb} NOTE {label}: {reason}"
        if line not in _NOTED:
            _NOTED.add(line)
            err(line)
    return 0


def triage_gate(cfg: Config, verb: str, label: str, repo: str = "") -> tuple[int, str]:
    """``anchor_gate``'s lease and repository checks, then the standing halt's generation a triage
    owner is appointed under (registry.py's THE APPOINTED TRIAGE): ``(0, <id>)``, or ``(rc, "")``
    with the refusal printed -- no halt, a legacy one with no id, ``anchor_gate``'s own refusals, 4
    the anchor did not answer."""
    check_identity(cfg)
    word = _gate_repo(verb, label, repo)
    if word is None:
        return 1, ""
    done = run_on(cfg, cfg.anchor, prelude(cfg, cfg.anchor) + ANCHOR_GATE + TRIAGE_READ,
                  [verb, label, "1", my_token(cfg), str(cfg.lease_loss_status), word], capture=True)
    if done.unreachable:
        cli.say(_gate_unreached(cfg, verb, label)(done))
        return 4, ""
    lines = done.out.splitlines()
    found = [line.removeprefix("TRIAGE HALT ") for line in lines if line.startswith("TRIAGE HALT ")]
    for line in lines:
        if not line.startswith("TRIAGE HALT "):
            cli.say(line)
    if done.rc != 0 or len(found) != 1 or not found[0].strip():
        return (done.rc or 1), ""
    return 0, found[0]


# Far side for the anchor: the halt that stops the caller (arg: its token), one line whose second
# word is its presence: ``halt present <id>`` (no id for a legacy marker), ``halt absent``, or
# ``halt unread``. Only ``present`` carries a generation, so no status word can match a caller's id.
HALT_GENERATION = LEASES + HALT_STATE + r"""caller_halt "${1:-}" || { echo "halt unread"; exit 0; }
[ "$halt_present" = 1 ] || { echo "halt absent"; exit 0; }
printf 'halt present %s\n' "$(printf '%s\n' "$halt_text" | sed -n '1s/^[^ ]* id=\([^ ]*\) .*$/\1/p')"
"""


def pinned_red_reason(cfg: Config, verb: str, label: str, triage_halt: str, reason: str) -> str:
    """A triage owner's red-base reason (waveprep.py's THE TRIAGE OWNER): ``reason`` while the halt it
    was appointed under still stops the caller, else "" with a NOTE on stderr -- once that halt has
    ended (or cannot be read) the base gate reads the verdict as any launch's does."""
    done = run_on(cfg, cfg.anchor, prelude(cfg, cfg.anchor) + HALT_GENERATION, [my_token(cfg)], capture=True)
    words = done.out.split() if done.rc == 0 else []
    present = len(words) == 3 and words[:2] == ["halt", "present"]
    if present and words[2] == triage_halt:
        return reason
    standing = (f"halt {words[2]}" if present else "a legacy halt with no id" if words == ["halt", "present"]
                else "no halt" if words == ["halt", "absent"] else "no readable halt")
    err(f"{verb} NOTE {label}: the triage's halt {triage_halt} no longer stands (the anchor reads {standing});"
        " the red-base override is not applied")
    return ""


def _persist_token(path: str) -> None:
    """Create the token file once, never over an existing one: two first claims of one identity
    race to create it, and the loser reads the winner's (the shell's noclobber)."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError:
        pass
    token = identity.gen_uuid()
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except OSError:
        return
    with os.fdopen(descriptor, "w", encoding="utf-8") as f:
        f.write(token + "\n")


def _nonempty_file(path: str) -> bool:
    """``[ -s path ]``."""
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False


CLAIM_USAGE = "claim: expected --repos <owner/repo>[,<owner/repo>...] [--take]"


def cmd_claim(cfg: Config, args: list[str]) -> int:
    ident = check_identity(cfg)
    take, repos = False, ""
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--take":
            take = True
        elif arg == "--repos" and rest:
            repos = rest.pop(0)
        else:
            die(f"claim: unknown option {arg} ({CLAIM_USAGE})")
    named = list(dict.fromkeys(repo.lower() for repo in repos.split(",")))
    if not all(REPOSITORY.fullmatch(repo) for repo in named):
        die(CLAIM_USAGE)
    host = f"{short_hostname()}/{ident}"
    if not PRINTABLE_ASCII.fullmatch(host):
        # The lease is printable ASCII lines (THE LEASE GRAMMAR): any other byte would make
        # every reader take it as unread, the claimer's own gate included.
        cli.say(f"CLAIM REFUSED: this coordinator's host {host!r} is not printable ASCII, which a lease holds and"
                " nothing else; set a plain hostname (or the coordinator id) and claim again")
        return 1
    tf = identity.token_file(cfg)
    if not _nonempty_file(tf):
        _persist_token(tf)
    if not _nonempty_file(tf):
        cli.say(f"CLAIM REFUSED: cannot persist this coordinator's token at {tf}")
        return 1
    token = my_token(cfg)
    if not token or not PRINTABLE_ASCII.fullmatch(token):
        # THE LEASE GRAMMAR's token: one non-empty printable ASCII line. Any other (a tab, a second
        # line, nothing -- a file of newlines, or one that cannot be read) would stage a lease that
        # is no one's; refused before the anchor is asked.
        cli.say(f"CLAIM REFUSED: this coordinator's token at {tf} is not one non-empty printable ASCII line, which a"
                " lease holds and nothing else; remove the file to have a fresh one made")
        return 1
    return _anchor(
        cfg,
        CLAIM,
        [host, token, "1" if take else "0", cfg.lock_wait, identity.gen_uuid(), *named],
        _unreached(cfg, "CLAIM"),
    )


RELEASE_USAGE = "usage: fleet-worker.sh release [--repos <owner/repo>]"
COORDINATOR_USAGE = "usage: fleet-worker.sh coordinator"


def cmd_release(cfg: Config, args: list[str]) -> int:
    if args == ["--help"]:
        cli.say(RELEASE_USAGE)
        return 0
    if args and (len(args) != 2 or args[0] != "--repos" or not REPOSITORY.fullmatch(args[1])):
        die(RELEASE_USAGE)
    check_identity(cfg)
    words = [my_token(cfg), cfg.lock_wait]
    if args:
        words.append(args[1].lower())
    return _anchor(cfg, RELEASE, words, _unreached(cfg, "RELEASE"))


def cmd_coordinator(cfg: Config, args: list[str]) -> int:
    if args == ["--help"]:
        cli.say(COORDINATOR_USAGE)
        return 0
    if args:
        die(COORDINATOR_USAGE)
    check_identity(cfg)
    return _anchor(cfg, COORDINATOR, [my_token(cfg)], _unreached(cfg, "COORDINATOR"))


def _fleet_or_wave(verb: str, args: list[str]) -> tuple[str, list[str]]:
    """``--fleet`` as the first word names the fleet-wide halt; without it, the caller's wave's."""
    if args[:1] == ["--fleet"]:
        return "fleet", args[1:]
    if args[:1] and args[0].startswith("--"):
        die(f"{verb}: unknown option {args[0]}")
    return "wave", args


def cmd_halt(cfg: Config, args: list[str]) -> int:
    whose, scope, words = "wave", "", list(args)
    while words and words[0].startswith("--"):
        if words[0] == "--fleet" and whose == "wave":
            whose, words = "fleet", words[1:]
        elif words[0] == "--scope":
            if scope or words[1:2] not in (["launches"], ["all"]):
                die("halt: one --scope, launches (new workers only) or all (runs too, the default)")
            scope, words = words[1], words[2:]
        elif whose == "fleet":
            break  # after --fleet any other word begins the reason, as before --scope
        else:
            die(f"halt: unknown option {words[0]}")
    reason = " ".join(words)
    if not reason:
        die("halt: give the reason (what regressed, who owns the fix)")
    if scope == "launches" and not reason.strip():
        die("halt: --scope launches needs a reason that says why no run depends on the red")
    halt_id = identity.gen_uuid()
    check_identity(cfg)
    return _anchor(
        cfg,
        LEASE_MUTATION + HALT,
        ["HALT", my_token(cfg), cfg.lock_wait, whose, reason, halt_id, scope or "all"],
        _unreached(cfg, "HALT"),
    )


def cmd_resume_launches(cfg: Config, args: list[str]) -> int:
    whose, words = _fleet_or_wave("resume-launches", args)
    if words:
        die("resume-launches: expected [--fleet]")
    check_identity(cfg)
    return _anchor(
        cfg,
        LEASE_MUTATION + RESUME,
        ["RESUME-LAUNCHES", my_token(cfg), cfg.lock_wait, whose],
        _unreached(cfg, "RESUME-LAUNCHES"),
    )


def cmd_halted(cfg: Config, args: list[str]) -> int:
    del args
    return _anchor(cfg, HALTED, [my_token(cfg)], _unreached(cfg, "HALTED?"))

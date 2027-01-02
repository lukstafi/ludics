"""``farside-close``: a closed wave's far-side worktrees, removed through the board (ludics#981).

    farside-close <wave> [--task <task>]... [--regenerable <dir>]... [--remote <name>] [--dry-run]

Thirty-two far-side worktrees of one wave kept their ``_build`` on rog, about 300 GB, until a later
wave's runs died on a disk with 17 MB free. Local worktrees had a close-out; far-side ones had a
sentence. This verb is that close-out: it reads the structured placements of each row of the wave's
board (``(box, path)`` pairs, boardstore's THE PLACEMENTS, ludics#1558) and judges each by the gates
a local worktree gets, never asked to trust that a placement is safe. A placement is called a word
below, as the board once spelled it. It is the coordinator's: it needs the lease, unless
``--dry-run``, which runs every gate and removes nothing (it leaves only what the gates' fetch
brought into the object store). A HALT does not stop it: a halt launches nothing new, and this frees.

WHAT IT READS, a fail-closed allowlist. The ``placements`` of a row of this board, each pair taken
whole (no string is split): the box a fleet box, the path absolute with no ``.``, ``..`` or empty
component (a trailing ``/`` aside) and no control, line or paragraph separator character (Unicode
Cc, Zl, Zp: the far side reads the path through ``$(...)``, which drops a trailing newline, so such a
path could reach the box as another), so one worktree has one lexical spelling for the row and
registry gates to compare, the box by its fleet name (``local`` is this box's). A blank in a path is
fine: the path travels as one argument. It takes no path from anywhere else but SET ASIDE's: not a
directory listing of the box, not ``git worktree list``, so any other worktree the board does not name is
never touched, and a past wave's debris is removed only by a coordinator who has written it on a board. A placement of
any other shape (a Windows ``C:/`` path included) is reported KEPT before its box is asked.
A row from before ludics#1558 (boardstore's ``legacy_farside``: a ``farside`` text, not blank or
``none``) is UNCONVERTED, its text never split: a selected one is one KEPT line naming its text and
the recovery (``recovery_hint``, THE ONE RECOVERY HINT every hold and unconverted row reported here
carries, whichever task owns it: a pending CLI row is left intact until its launch or cancel,
any other row is reconciled now with ``replace_placements=``), and every placement it also holds is
KEPT; and while any row that is not done is
unconverted, selected or not, every placement on the board is KEPT, since what that row holds cannot
be read for the gate below. A done unconverted row that is not selected stops nothing. A selected
row with UNCONFIRMED legs (boardstore's header: no launch confirmed their reservations) is one
KEPT line naming the reconciliation, and every placement it holds is KEPT, no box asked.

THE GATES, in order; the first that fails keeps the worktree, and says why.
  - The row is done: its ``state`` is a done word (``takeover.DONE_STATES``). An unreadable or live
    state keeps it. A worktree a not-done row also names is kept: its ``agent_host`` with
    ``worktree`` or one of its placements (``board.row_placements``), compared by prep's one key
    (``board.place_key``, whose closed list is ``board.py``'s THE KEY'S BOUNDARY), and a live path
    holding a ``..`` component (split at ``/``; at ``/`` and ``\\`` for a drive-letter path) keeps
    every worktree on its box. So is every worktree while a not-done
    row is unconverted (WHAT IT READS).
  - No outstanding reservation refers to it: no record short of ``concluded`` is named by the row's
    ``standing`` or ``requests``, or carries the row's ``worker`` in this wave, or has this box as its
    execution host and a recorded checkout at or under the path. The registry is read once, first; a
    registry that cannot be read removes nothing (exit 4, or 1).
  - On the box (CLOSE below): the path is a directory and no symlink, the top of a LINKED worktree of
    a git repository, never a main checkout.
  - No leg holds it: the leg's own worktree lock (``leg.WORKTREE``), taken without waiting and held
    through the removal, so a leg that started before this cannot be removed from under, and one that
    starts during it waits for it (leg.py's THE WORKTREE WAIT) and then refuses the worktree it finds
    gone. A runner that outlived its far shell still holds that lock.
  - The tree is clean: nothing changed, staged or untracked, submodules included. A status git did not read
    whole (``farside.WHOLE_STATUS``: it failed, or warned of a directory it could not open, whose paths it
    does not list) keeps the worktree, here and in the listing of ignored data below: ``git worktree remove``
    does not stop at that warning, and deletes what it can open (ludics#2191).
  - Nothing a clean status does not show, which is post-merge-cleanup.sh's gate for the same removal:
    no Git operation under way (its list, ``operations.ACTIVE_OPERATIONS``, or an ``index.lock``), whose
    state can hold pending commits and an autostash; no path whose index flag hides it from status
    (assume-unchanged, skip-worktree: refused outright, where that helper probes a copy of the index,
    since a leg's worktree carries neither); no private ref (``refs/worktree/``, ``refs/bisect/``,
    ``refs/rewritten/``).
  - No ignored data but what ``--regenerable`` or the repository's ``.github/fleet-regenerable``
    names. Ignored files are the class a plain status
    does not show, and a removal takes them with the tree. ``--regenerable`` is repeatable, has no
    default, and adds to any entries in ``.github/fleet-regenerable``. Either source matches only
    the entries git's own status reports as WHOLLY ignored directories (one ``!! <path>/`` entry, so
    nothing tracked or untracked is in it, and a symlink, listed without the ``/``, never matches);
    it never walks the tree. A value is one of two shapes, a fail-closed allowlist (ludics#1049):
    ``<path>``, a relative directory path matching that entry exactly (``_build``,
    ``test/config/log_files``), or ``**/<path>``, the same at any depth, the top included
    (``**/log_files``). Each component is a plain ASCII name (letters, digits, ``.``, ``_``, ``-``,
    no leading ``-``, not ``.``, ``..`` or ``.git``); no other glob, no absolute path, no empty
    component, so no value escapes the worktree and none matches everything. Any other ignored path
    keeps the worktree, and is named. post-merge-cleanup.sh's ``--regenerable`` takes the first
    shape with one component only: it resolves the name on the filesystem and removes it before its
    gates, where a pattern would need this status-based match first.
  - THE PROJECT FILE (``.github/fleet-regenerable``, ludics#1310): what it reads and what it
    deliberately does not, a fail-closed allowlist. On the box, it resolves the default branch name
    from ``refs/remotes/<remote>/HEAD`` (which must be a symbolic ref pointing under
    ``refs/remotes/<remote>/``), fetches ONLY ``+refs/heads/<branch>`` from ``<remote>`` into a
    private ref ``refs/fleet-close-policy/<token>`` (bounded by ``FLEET_FETCH_TIMEOUT``, with
    ``--refmap=`` so no ref of the served checkout moves, deleted on exit), resolves that exact
    ref with ``show-ref --verify --hash`` and verifies it is a commit, and reads ONLY its blob at
    ``.github/fleet-regenerable`` with ``GIT_NO_REPLACE_OBJECTS=1`` and ``GIT_NO_LAZY_FETCH=1``.
    It deliberately does NOT read the worktree's working tree, index or ``HEAD``, a stale local
    tracking ref when the remote cannot be asked (a merged PR that revokes a directory must never
    be undercut by a pre-merge local ref), any local branch (``refs/heads/*``), any other
    remote's ref, any ``refs/replace/*`` object replacement, or a symbolic ref pointing outside
    ``refs/remotes/<remote>/``. If ``refs/remotes/<remote>/HEAD`` is absent or points outside
    ``refs/remotes/<remote>/``, if the fetch fails (freshness unverified), or if the fetched commit
    has no ``.github/fleet-regenerable``, zero project entries are added and ``--regenerable``
    alone applies. When present, the entry must be a regular file (git mode ``100644`` or
    ``100755``, never a symlink, tree or submodule), hold no NUL byte and no CR (``\r``), and every
    line after stripping leading/trailing ASCII spaces and tabs must be blank, start with ``#``, or
    be one valid ``--regenerable`` value (no inline ``#`` comment, no extra words). Any read error
    (including a missing object in a partial clone), wrong mode, NUL/CR byte or line outside this
    grammar returns ``KEPT`` naming the file, ref and reason, removing and trimming nothing.
  - A REPOSITORY INSIDE (ludics#2100). No git repository stands below the top: its commits may be nowhere
    else, and git's status does not show a ``.git`` made over tracked files. One is any ``.git`` (a linked
    worktree's or a submodule's file too, and whatever it holds), or any directory holding ``HEAD``,
    ``objects`` and ``refs`` (a bare one), tracked or not, so a project that tracks such a fixture has its
    worktrees kept. Looked for by a walk of the whole tree, ignored directories included, but not in the
    ``--regenerable`` directories the gate above matched, from either source: the project declared those
    rebuildable, and dune writes a ``.git`` of its own into every ``_build``. A tree the walk could not read
    whole is kept, with what ``find`` said (ludics#2445), beside a repository it did find too: its first two
    lines and the count of the rest, each line one single-quoted shell word, its middle cut out past 200 bytes
    (the path comes first, the reason last), a byte that is no printable ASCII shown as ``?``. No message is
    interpreted (each system words its own), and the walk is not tried again: a path that vanished under it is
    the one sign here of a process still at work in the tree, which a second walk could pass over.
  - HEAD exactly matches a concluded record's observed_sha for this wave and row's nonempty
    worker, execution host and exact checkout (trailing slash ignored), or is on a remote branch.
    Only full lowercase object IDs qualify. Requested/resolved revisions express intent, not an
    observation, and are not evidence; neither are another worker's records or ancestor/patch
    equivalence. This registry allowlist proves no new commit was made after the recorded run.
    Missing evidence falls back to the remote proof: a fresh ``git fetch`` of ``refs/heads/*`` from ``--remote``
    (``origin``), into a private ref namespace named by a token of this run, ``refs/fleet-close/<token>/``
    (a pid can come back, and find an interrupted run's refs), removed again, so neither a box's stale
    remote-tracking ref nor a narrow fetch refspec can answer, and the served clone's own refs do not
    move. Bounded by FLEET_FETCH_TIMEOUT.

SET ASIDE (ludics#1742). A leg that finds its worktree dirty moves it to
``<parent>/.fleet-leg-aside.<name>.<k>`` (leg.py's THE DIRTY WORKTREE), a path no board names and no
leg takes. So a placement the near side's gates let through is asked, whatever its own verdict,
for what stands at exactly those paths (``<k>`` all digits), and each is a word of its own, listed after it.
A parent that cannot be listed, for any reason but that it is missing (ASIDE_PY), keeps the placement,
unjudged: what stands there is unknown, not none.
Every gate above applies to each, the two near-side ones a path can
fail (a row not done names it, an outstanding record) read again for its own path, but three:
  - its uncommitted paths do not keep it: they are why it was set aside, and the verdict names them.
    A git repository among them does (A REPOSITORY INSIDE);
  - it must carry both of leg.WORKTREE's marks, the second naming this placement as where a leg moved it
    from, and be on no branch;
  - its HEAD is also proven by being the commit the mark names, the last one a leg checked out there, so
    nothing was committed since. The placement's concluded observations count for it too.
It is removed with one ``--force``, which git asks for a dirty tree; a locked worktree is still git's to refuse.
A placement kept by a near-side gate keeps what was set aside from it, unlisted. A worktree the last run
left dirty was never set aside: it is KEPT for a person, as any dirty one.

THE VERDICTS, one line per word on stdout, ``FARSIDE <verdict> <box>:<path> (<task>): <why>``:
  REMOVED       every gate passed; ``git worktree remove``, never ``--force`` but for SET ASIDE, so a locked worktree
                or one that had submodules is git's to refuse (KEPT, in git's words)
  TRIMMED       every gate passed but the last (the remote does not hold HEAD, or could not be
                asked), and ``--regenerable`` directories were there: they alone were removed, and
                the worktree stays, with its commits
  KEPT          a gate failed, or the removal did; nothing was removed
  GONE          no such path on the box: an earlier run's work, so a re-run is safe
  UNREACHABLE   the box did not answer; nothing is known of it (wake it, and re-run)
  UNRESOLVED    ssh refused the box's name (sshlog.py); nothing is known of it (mend the name, and re-run)
  WOULD-REMOVE, WOULD-TRIM  ``--dry-run``'s REMOVED and TRIMMED
Then ``FARSIDE CLOSE <wave>: <counts>``. Exit 0 when every word is REMOVED, GONE or WOULD-REMOVE
(no word at all included); 3 when one was kept or trimmed; 4 when a box or the anchor did not
answer; 1 for no board, an unreadable registry or a task the board does not have; 2 usage.

THE RECOVERY BOUNDARY. Each word stands alone, and a run writes neither the board nor the registry,
so the way on from any failure, a stopped run included, is to run it again: what went is GONE, what
stayed is judged afresh. Nothing is archived, so a KEPT worktree is exactly as it was, its reason on
the line for the coordinator to act on. Two things are not undone by a re-run. A ``git worktree
remove`` that fails partway (a permission error deep in the tree) has already deleted part of the
tree, and git drops the worktree's metadata regardless, so the next run reports it KEPT, no longer a
worktree: that path is a person's to look at. And a far shell killed mid-fetch leaves its
``refs/fleet-close/<token>/`` behind: nothing reads them, ``git update-ref -d`` removes them.

WHAT IT DOES NOT JUDGE. A process with no leg around it working in the worktree (a shell, a CLI worker
of the box: ``fleet-worker.sh ls`` is the coordinator's check first); commits reachable only from the
worktree's reflog; a merge conflict's resolve-undo record in its index; a stash, which belongs to the
repository and survives; a record that names neither
the row's ids nor the row's worker nor a checkout; a second spelling of one worktree through a
symlinked ancestor, which those lexical gates cannot see (the leg's lock, keyed physically, still
does). It frees space on no box the board does not name,
and says nothing of how much it freed.
"""

import json
import re
import secrets
import shlex
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, cast

from ludics import cli
from ludics.fleetworker.board import path_key, place_key, row_placements
from ludics.fleetworker.boardstore import cli_row, legacy_farside, placements_of, unconfirmed_of
from ludics.fleetworker.config import Config, fetch_timeout_s, in_roster
from ludics.fleetworker.execution import field, jq_text, listing, recorded_checkout, records_of
from ludics.fleetworker.farside import WHOLE_STATUS
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import anchor_gate
from ludics.fleetworker.leg import ASIDE, REMOTE, WORKTREE
from ludics.fleetworker.registry import dotted
from ludics.fleetworker.takeover import DONE_STATES, board_document, phase_of, row_state, state_word
from ludics.fleetworker.sshlog import no_answer
from ludics.fleetworker.transport import box_refusal, err, fleet_name, is_local, prelude, run_on
from ludics.postmergecleanup.operations import ACTIVE_OPERATIONS

USAGE = "farside-close <wave> [--task <task>]... [--regenerable <dir>]... [--remote <name>] [--dry-run]"
# Single source of truth for the ASCII regenerable component character classes (shared by Python's
# REGENERABLE regex and CLOSE's bash valid_regen so the CLI and .github/fleet-regenerable stay in step).
_REGEN_HEAD = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
_REGEN_TAIL = _REGEN_HEAD + ".-"
REGENERABLE = re.compile(rf"\.?[{_REGEN_HEAD}][{_REGEN_TAIL}]*")  # one component: no separator, no `..`, no option
ANY_DEPTH = "**/"  # a --regenerable prefix: the directory path at any depth (the header)
CLEARED = ("REMOVED", "GONE", "WOULD-REMOVE")  # the verdicts that leave nothing to look at
FAR_VERDICTS = ("REMOVED", "TRIMMED", "KEPT", "GONE", "WOULD-REMOVE", "WOULD-TRIM")

# The far side, after the prelude and leg.WORKTREE. Args: the worktree, the remote, the fetch's bound
# in seconds, dry (0|1), this run's token, the space-separated allowed observed SHAs, whether the worktree is
# one SET ASIDE (0|1), then the --regenerable values (``regenerable``'s
# shapes: their components hold no glob character, so each is matched literally). Its stdout is one line,
# `<verdict><TAB><why>`, whatever it found, and for a worktree not SET ASIDE a further `<TAB><k> <k>...` when
# some were set aside from it; every other word goes to stderr.
VALID_REGEN = (
    "valid_regen() {\n"
    '  local v="$1" p rest part\n'
    '  case "$v" in\n'
    "    '**/'*) p=${v:3} ;;\n"
    '    *) p=$v ;;\n'
    "  esac\n"
    '  [ -n "$p" ] || return 1\n'
    '  case "$p" in /*|*/|*//*) return 1 ;; esac\n'
    "  rest=$p\n"
    "  while :; do\n"
    '    case "$rest" in\n'
    '      */*) part=${rest%%/*}; rest=${rest#*/} ;;\n'
    '      *) part=$rest; rest="" ;;\n'
    "    esac\n"
    '    case "$part" in\n'
    "      ''|.|..|.[Gg][Ii][Tt]) return 1 ;;\n"
    f"      *[!{_REGEN_TAIL}]*) return 1 ;;\n"
    f"      .[{_REGEN_HEAD}]*) ;;\n"
    f"      [{_REGEN_HEAD}]*) ;;\n"
    "      *) return 1 ;;\n"
    "    esac\n"
    '    [ -n "$rest" ] || break\n'
    "  done\n"
    "  return 0\n"
    "}\n"
)
# What stands beside a worktree (SET ASIDE), argv its path and ASIDE. The shell's `-e` reads any failed lookup as
# missing; here only ENOENT is, and only where no link on the way leads nowhere (a volume not mounted). Prints
# each `<k>` and exits 0, else the error and exits 1.
ASIDE_PY = r"""import os, sys
wt, prefix = sys.argv[1:]
parent, name = os.path.split(wt)
def there(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True
try:
    there(wt)
    try:
        entries = os.listdir(parent)
    except FileNotFoundError:
        entries = []
        while not there(parent):
            parent = os.path.dirname(parent) or "/"
        if os.path.islink(parent) and not os.path.isdir(parent):
            sys.exit(print("a link on its path leads nowhere") or 1)
    # The filesystem compares the name, so a spelling of the placement it takes for the leg's finds them.
    ends = {entry.rpartition(".")[2] for entry in entries if entry.startswith(prefix)}
    print(*sorted(k for k in ends if k.isascii() and k.isdigit() and there(f"{parent}/{prefix}{name}.{k}")))
except OSError as e:
    sys.exit(print(e.strerror) or 1)
"""
CLOSE = WHOLE_STATUS + WORKTREE + f"ASIDE_PY={shlex.quote(ASIDE_PY)}\noperations={shlex.quote(' '.join(ACTIVE_OPERATIONS))}\n" + VALID_REGEN + r"""wt=$(expand_tilde "$1") remote="$2" fetch_timeout="$3" dry="$4" token="$5" observed="$6" aside="$7"; shift 7
# No trailing `/`: `[ -L "$wt/" ]` follows the link and reads the directory behind it.
wt=${wt%"${wt##*[!/]}"}
ns="refs/fleet-close/$token"; pref="refs/fleet-close-policy/$token"; cdir=""
# SET ASIDE: $left, the `<k>` of each tree set aside from $wt; else 1, $unlisted saying why it cannot be known.
left="" unlisted=""
asides() {
  left=$("$SKILLS_REPO/scripts/py" -c "$ASIDE_PY" "$wt" "$aside_prefix" </dev/null) && return 0
  unlisted="cannot list the directory it is in, where a leg sets worktrees aside: ${left:-no answer from scripts/py}"
  left=""
  return 1
}
verdict() {
  if [ -n "$cdir" ]; then
    git --git-dir="$cdir" update-ref -d "$pref" >/dev/null 2>&1
    git --git-dir="$cdir" for-each-ref --format='%(refname)' "$ns/" 2>/dev/null | while IFS= read -r r; do
      git --git-dir="$cdir" update-ref -d "$r" >/dev/null 2>&1
    done
  fi
  asides || [ "$1" = KEPT ] || set -- KEPT "$2; but now $unlisted"
  printf '%s\t%s%s\n' "$1" "$(printf '%s' "$2" | tr '\t\n' '  ')" "${left:+$(printf '\t')$left}"
  exit 0
}
kept() { verdict KEPT "$1"; }
# From here a $wt the shell does not see is missing, not out of its sight.
asides || kept "$unlisted"
[ -e "$wt" ] || [ -L "$wt" ] || verdict GONE "no such path on $BOX"
[ -d "$wt" ] && [ ! -L "$wt" ] || kept "not a directory"
found=$(common "$wt"); [ -n "$found" ] || kept "not the top of a worktree"
top=$(cd "$wt" && git rev-parse --show-toplevel 2>/dev/null)
[ -n "$top" ] && [ "$(cd "$top" && pwd -P)" = "$(cd "$wt" && pwd -P)" ] || kept "not the top of a worktree"
[ "$(gitdir "$wt")" != "$found" ] || kept "the repository's main checkout; only a linked worktree is removed"
cdir=$found
# The leg's own lock (leg.WORKTREE), held to the end of this shell: a leg is refused while it holds.
wkey=$(canon "$wt") || kept "cannot resolve the path"
mkdir -p "$STATE/leg-locks" || kept "cannot create $STATE/leg-locks"
wlock=$(leg_lock_file "$wkey")
exec 9>>"$wlock" || kept "cannot open the worktree lock $wlock"
leg_flock; lrc=$?
[ "$lrc" -ne 3 ] || kept "another leg is using it (lock $wlock)"
[ "$lrc" -eq 0 ] || kept "cannot lock it (scripts/py exit $lrc)"
nl=$'\n'
dirty=$(whole_status -C "$wt" status --porcelain --untracked-files=all --ignore-submodules=none 2>&1) ||
  kept "cannot read its status (${dirty##*"$nl"})"  # whole_status's own line comes last
wdir=$(gitdir "$wt"); [ -n "$wdir" ] || kept "cannot find its git directory"
named=""
[ -z "$dirty" ] || named="$(printf '%s\n' "$dirty" | grep -c '') uncommitted path(s): $(printf '%s\n' "$dirty" | head -n 3 | tr '\n' ';')"
state=clean force=() marked=""
if [ "$aside" = 1 ]; then
  [ -f "$wdir/$leg_mark" ] && [ -f "$wdir/$aside_mark" ] || kept "no leg's mark is on it"
  from=${wkey##*/"$aside_prefix"}; from=${wkey%/*}/${from%.*}
  [ "$(cat "$wdir/$aside_mark")" = "$from" ] || kept "no leg set it aside from $from"
  marked=$(cat "$wdir/$leg_mark") || kept "cannot read the leg's mark on it"
  ! on_branch "$wt" || kept "a branch is checked out there"
  [ ! -e "$wdir/modules" ] || kept "it holds a submodule's repository"
  state="set aside by a leg, with ${named:-no uncommitted path}" force=(--force)
elif [ -n "$dirty" ]; then
  kept "$named"
fi
# What a clean status does not show (see the header).
for op in $operations index.lock; do
  [ ! -e "$wdir/$op" ] && [ ! -L "$wdir/$op" ] || kept "a Git operation is under way or left behind in it: $op"
done
flagged=$(git -C "$wt" ls-files -v 2>/dev/null) || kept "cannot read its index flags"
hidden=$(printf '%s\n' "$flagged" | grep -c '^[a-zS] ')
[ "$hidden" -eq 0 ] || kept "$hidden path(s) hidden from status by an index flag (assume-unchanged or skip-worktree)"
private=$(git -C "$wt" for-each-ref --count=1 --format='%(refname)' refs/worktree/ refs/bisect/ refs/rewritten/ 2>/dev/null) || kept "cannot read its refs"
[ -z "$private" ] || kept "it holds a private ref: $private"
# THE PROJECT FILE (.github/fleet-regenerable, ludics#1310): fetch the remote's default branch
# into a private ref so a revoked entry on the remote is never honored from a stale local ref, and
# read with replacement objects and lazy partial-clone fetches disabled (the header).
allow=("$@")
rhead=$(git -C "$wt" symbolic-ref -q "refs/remotes/$remote/HEAD" 2>/dev/null) || rhead=""
case "$rhead" in
  "refs/remotes/$remote/"?*)
    rbranch=${rhead#"refs/remotes/$remote/"}
    ( exec 9>&-; bounded "$fetch_timeout" env GIT_TERMINAL_PROMPT=0 git -C "$wt" fetch -q --no-tags --refmap= "$remote" "+refs/heads/$rbranch:$pref" >&2 ); drc=$?
    if [ "$drc" -eq 0 ]; then
      rsha=$(GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1 git -C "$wt" show-ref --verify --hash "$pref" 2>/dev/null) || rsha=""
      [ -n "$rsha" ] && [ "$(GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1 git -C "$wt" cat-file -t "$rsha" 2>/dev/null)" = commit ] ||
        kept "cannot verify $remote/$rbranch commit for .github/fleet-regenerable"
      entry=$(GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1 git -C "$wt" ls-tree "$rsha" -- .github/fleet-regenerable 2>/dev/null) ||
        kept "cannot inspect .github/fleet-regenerable at $remote/$rbranch"
      if [ -n "$entry" ]; then
        mode=${entry%% *}
        case "$mode" in
          100644|100755) ;;
          *) kept ".github/fleet-regenerable at $remote/$rbranch is not a regular file (mode $mode)" ;;
        esac
        fsize=$(GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1 git -C "$wt" cat-file -s "$rsha:.github/fleet-regenerable" 2>/dev/null) ||
          kept "cannot read .github/fleet-regenerable at $remote/$rbranch"
        fbytes=$(GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1 git -C "$wt" cat-file blob "$rsha:.github/fleet-regenerable" 2>/dev/null) ||
          kept "cannot read .github/fleet-regenerable at $remote/$rbranch"
        ncount=$(GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1 git -C "$wt" cat-file blob "$rsha:.github/fleet-regenerable" 2>/dev/null | LC_ALL=C tr -d '\000' | wc -c | tr -d ' ')
        [ "$ncount" = "$fsize" ] || kept ".github/fleet-regenerable at $remote/$rbranch holds NUL bytes"
        sp=" $(printf '\t')" cr=$(printf '\r') ln=0
        while IFS= read -r raw || [ -n "$raw" ]; do
          ln=$((ln + 1))
          case "$raw" in *"$cr"*) kept ".github/fleet-regenerable at $remote/$rbranch line $ln holds a CR byte" ;; esac
          line=${raw#"${raw%%[!$sp]*}"}
          line=${line%"${line##*[!$sp]}"}
          case "$line" in ''|'#'*) continue ;; esac
          valid_regen "$line" || kept ".github/fleet-regenerable at $remote/$rbranch line $ln is not a regenerable directory path: $(printf '%q' "$line")"
          allow+=("$line")
        done <<< "$fbytes"
      fi
    fi ;;
esac
# The ignored paths, NUL-delimited, no quoting by git. A fully ignored directory is one entry, its
# name ending in `/` (traditional mode, untracked files not listed one by one); a status that fails
# or warns must not read as none, so whole_status's line and exit close the listing, in two records no
# status entry can be.
regen=(); shown=(); other=(); listed="" said=""
while IFS= read -r -d '' e; do
  case "$e" in
    '!! '*) ;;
    status=*) listed=${e#status=}; continue ;;
    'git exit '*) said=${e%"$nl"}; continue ;;
    *) continue ;;
  esac
  p=${e#\!\! }; hit=""
  # A directory entry only (its `/`): exactly the path, or, for `**/<path>`, the path at any depth.
  for r in ${allow[@]+"${allow[@]}"}; do
    case "$r" in
      '**/'*) s=${r:3}; case "$p" in "$s/" | */"$s/") hit=1 ;; esac ;;
      *) [ "$p" != "$r/" ] || hit=1 ;;
    esac
  done
  if [ -n "$hit" ]; then regen+=("${p%/}"); shown+=("$(printf '%q' "${p%/}")"); else other+=("$(printf '%q' "$p")"); fi
done < <(whole_status -C "$wt" status --porcelain -z --ignored=traditional --untracked-files=normal --ignore-submodules=none 2>&1; printf '\0status=%s\0' "$?")
[ "$listed" = 0 ] || kept "cannot list its ignored paths (${said:-the listing did not end})"
# A REPOSITORY INSIDE (the header), said before the ignored data it may stand in, whose line asks for a
# --regenerable. `-path` takes a glob, so each regenerable directory is escaped: it prunes itself alone.
skip=()
for r in ${regen[@]+"${regen[@]}"}; do
  g=$(printf '%s/%s.' "$wt" "$r" | LC_ALL=C sed 's/[][*?\\]/\\&/g')
  skip+=(-path "${g%.}" -prune -o)
done
# Its own commits go with a repository, so the walk's own exit closes the listing, as above. What find said
# comes just before it, never among the paths, which may hold any byte but begin with `/`.
quoted() {
  local line="$1"
  [ "${#line}" -le 200 ] || line="${line:0:98}...${line:$((${#line} - 99))}"
  printf "'%s'" "$(printf '%s\n' "$line" | sed "s/'/'\\\\''/g")"
}
nested="" walked="" told=""
while IFS= read -r -d '' e; do
  case "$e" in
    "$wt/.git") ;;
    said=*) told=${e#said=} ;;
    find=*) walked=${e#find=} ;;
    */HEAD) if [ -d "${e%/HEAD}/objects" ] && [ -d "${e%/HEAD}/refs" ]; then nested=${nested:-${e%/HEAD}}; fi ;;
    *) nested=${nested:-${e%/*}} ;;
  esac
done < <({ told=$(LC_ALL=C find "$wt" ${skip[@]+"${skip[@]}"} \( -iname .git -o -name HEAD \) -print0 2>&1 1>&3 3>&-); walked=$?; } 3>&1
  printf 'said=%s\0find=%s\0' "$told" "$walked")
unread=""
if [ "$walked" != 0 ]; then
  why="" n=0
  [ -z "$told" ] || while IFS= read -r e; do
    n=$((n + 1))
    [ "$n" -gt 2 ] || why="$why${why:+, }$(quoted "$e")"
  done < <(printf '%s\n' "$told" | LC_ALL=C tr -c ' -~\n' '?')
  [ "$n" -le 2 ] || why="$why and $((n - 2)) more line(s)"
  unread="cannot look through all of it for a git repository of its own (find exit ${walked:-none}${why:+: $why})"
fi
[ -z "$nested" ] || kept "a git repository of its own is in it: $(printf '%q' "$nested")${unread:+; $unread}"
[ -z "$unread" ] || kept "$unread"
[ "${#other[@]}" -eq 0 ] || kept "ignored data that --regenerable does not name: ${other[*]:0:3}$([ "${#other[@]}" -le 3 ] || printf ' and %s more' "$((${#other[@]} - 3))")"
head=$(git -C "$wt" rev-parse --verify -q 'HEAD^{commit}') || kept "cannot read HEAD"
# Exact registry evidence is sufficient even after a rebase removed the old remote branch tip.
proof=""
for sha in $observed; do
  [ "$head" != "$sha" ] || proof="HEAD $head matches a concluded execution observation for this worker and worktree"
done
[ -z "$marked" ] || [ "$head" != "$marked" ] || proof="HEAD $head is the commit the last leg checked out there"
# Into private refs of the repository, with the worktree's lock closed: a transport child the bound
# outlives must not hold it. `--refmap=`: without it git also updates the remote-tracking refs the
# configured refspec maps, in a clone served to every session. A fetch that fails leaves the question
# open, and open reads as not held.
frc=0
if [ -z "$proof" ]; then
( exec 9>&-; bounded "$fetch_timeout" env GIT_TERMINAL_PROMPT=0 git -C "$wt" fetch -q --no-tags --refmap= "$remote" "+refs/heads/*:$ns/*" >&2 ); frc=$?
held=""
[ "$frc" -ne 0 ] || held=$(git -C "$wt" for-each-ref --count=1 --contains "$head" --format='%(refname)' "$ns/" 2>/dev/null)
[ -z "$held" ] || proof="HEAD $head is on a branch of $remote"
fi
if [ -n "$proof" ]; then
  [ "$dry" != 1 ] || verdict WOULD-REMOVE "$state, and $proof"
  why=$(git --git-dir="$cdir" worktree remove ${force[@]+"${force[@]}"} "$wt" 2>&1 </dev/null) || kept "git worktree remove failed: $(printf '%s\n' "$why" | head -n 1)"
  verdict REMOVED "$([ "$aside" = 0 ] || printf '%s, and ' "$state")$proof"
fi
if [ "$frc" -eq 0 ]; then why="HEAD $head is on no branch of $remote"; else why="cannot ask $remote about HEAD $head (git fetch exit $frc)"; fi
why="$why; no matching concluded execution observation for this worker and worktree"
[ "${#regen[@]}" -gt 0 ] || kept "$why"
[ "$dry" != 1 ] || verdict WOULD-TRIM "$why; would remove ${shown[*]}"
i=0
for r in "${regen[@]}"; do
  rm -rf -- "${wt:?}/${r:?}" || kept "$why; rm of ${shown[$i]} failed partway"
  i=$((i + 1))
done
verdict TRIMMED "$why; removed ${shown[*]}, kept the worktree"
"""


@dataclass(frozen=True)
class Word:
    """One placement of one row (or an unconverted row's old text), and what the near side read of it."""

    task: str
    text: str  # for the verdict line only (``shown``), never read back
    box: str
    path: str
    observed: tuple[str, ...]  # exact registry evidence, never revision intent
    held: str  # why the near side keeps it without asking the box; empty when it goes on
    aside: bool = False  # SET ASIDE (the header): a tree a leg moved out of its placement's way


@dataclass(frozen=True)
class Row:
    """One row of the board: its task, its fields, its placements (THE PLACEMENTS) and any old text."""

    task: str
    fields: dict[str, str]
    placements: list[tuple[str, str]]
    legacy: str  # boardstore.legacy_farside: "" for a converted row or one with nothing
    named: list[tuple[str, str]]  # board.row_placements: what the live-row gate protects for a row not done
    unconfirmed: list[tuple[str, str]]  # boardstore.unconfirmed_of: legs no launch has confirmed


# WHAT IT READS (the header): characters a path may not hold, the far side's ``$(...)`` among them.
NOT_IN_PATH = frozenset({"Cc", "Zl", "Zp"})


def judge(cfg: Config, box: str, path: str) -> tuple[str, str]:
    """(the box's fleet name, why): ``why`` is empty for a placement of WHAT IT READS (the header)."""
    # The transport's own validator (ludics#1528), then this verb's stricter rule: a cleanup reaches
    # a roster box or this box only, never the anchor or lab host the transport also admits by an
    # alias, which the live-row and reservation comparisons below would not recognise.
    why = box_refusal(cfg, box)
    if why:
        return box, why
    if not in_roster(cfg, box) and not is_local(cfg, box):
        return box, f"{shown(box)} is no box of this fleet (a cleanup reaches FLEET_BOXES or this box only)"
    if any(unicodedata.category(c) in NOT_IN_PATH for c in path):
        return box, "a path holding a control or line-separator character, which the far side cannot be handed faithfully"
    parts = path.rstrip("/").split("/")[1:]
    if not path.startswith("/") or not parts or any(part in ("", ".", "..") for part in parts):
        return box, "not an absolute path to a directory, with no ., .. or empty component"
    return fleet_name(cfg, box), ""


def shown(text: str) -> str:
    """Text for one verdict line: shell-quoted, or JSON-escaped when it holds what would break the line."""
    return shlex.quote(text) if text.isprintable() else json.dumps(text)


def rows_of(doc: dict[str, Any]) -> list[Row]:
    """Each row of the board (THE PLACEMENTS: the store validated the document it served)."""
    tasks: Any = doc.get("tasks")
    rows: list[Row] = []
    for row in cast(list[Any], tasks) if isinstance(tasks, list) else []:
        if not isinstance(row, dict):
            continue
        cell = cast(dict[str, Any], row)
        raw = cell.get("fields")
        fields = {str(k): str(v) for k, v in cast(dict[Any, Any], raw).items()} if isinstance(raw, dict) else {}
        rows.append(Row(str(cell.get("task")), fields, placements_of(cell), legacy_farside(fields), row_placements(cell),
                        unconfirmed_of(cell)))
    return rows


def row_done(fields: dict[str, str]) -> bool:
    """The row's state is a done word: ``state``, or ``status`` on a row from before ludics#810."""
    return phase_of(fields) in DONE_STATES


def refers_to(bound: str, want: str) -> bool:
    """A recorded checkout at or under ``want``. The registry keeps a checkout as it was spelled, so both
    are compared by the placements' one key (``board.path_key``); one with a ``..`` cannot be placed
    lexically, and counts as this one."""
    if ".." in bound.split("/"):
        return True
    key, at = path_key("/" + bound), path_key(want)
    return key == at or key.startswith(at + "/")


def outstanding(cfg: Config, records: list[dict[str, Any]], wave: str, fields: dict[str, str], box: str, path: str) -> list[str]:
    """The ids of the records that keep this word (THE GATES). A record refers to it by the row's
    ids, by the row's worker in this wave, or by its own recorded checkout on this box."""
    named = [w for key in ("standing", "requests") for w in fields.get(key, "").split() if w != "none"]
    worker = fields.get("worker")
    want = path.rstrip("/")
    ids: list[str] = []
    for record in records:
        if record.get("state") == "concluded":
            continue
        rid = jq_text(record.get("request_id"))
        bound = recorded_checkout(record)
        here = bound and fleet_name(cfg, jq_text(field(record, "request", "execution_host"))) == box
        if (rid in named
                or (worker is not None and field(record, "request", "wave") == wave
                    and field(record, "request", "worker") == worker)
                or (here and refers_to(bound, want))):
            ids.append(rid)
    return ids


def observations(cfg: Config, records: list[dict[str, Any]], wave: str, fields: dict[str, str],
                 box: str, path: str) -> tuple[str, ...]:
    """The header's registry allowlist; a missing identity or observation never proves ownership."""
    worker = fields.get("worker")
    if not worker:
        return ()
    return tuple(sorted({sha for record in records
                         if record.get("state") == "concluded"
                         and field(record, "request", "wave") == wave
                         and field(record, "request", "worker") == worker
                         and fleet_name(cfg, jq_text(field(record, "request", "execution_host"))) == box
                         and recorded_checkout(record).rstrip("/") == path.rstrip("/")
                         and isinstance(sha := record.get("observed_sha"), str)
                         and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)}))


# THE ONE RECOVERY HINT, for every hold or unconverted row this verb reports, whichever task owns it.
REPAIR = ("record the row's actual checkouts, from the registry (execution list), its assignments, its worktree= and"
          " its prep manifest's legs, with board set <wave> <task> 'replace_placements=[{\"box\": ..., \"path\": ...}, ...]',"
          " then run again")
PENDING_CLI = ("leave a pending CLI row intact until its launch or cancel; then reconcile actual checkouts from the"
               " registry and assignments with replace_placements=")


def recovery_hint(fields: dict[str, str]) -> str:
    """THE ONE RECOVERY HINT: a CLI row still ``pending`` (``boardstore.cli_row``) holds legs only its launch
    or cancel settles, so it is left intact; any other row, a pending native one included (its prep
    reserved its legs), is repaired now."""
    state = row_state(fields)
    pending = state is not None and state_word(state[1]) == "pending"
    return PENDING_CLI if pending and cli_row(fields) else REPAIR


LIVE = "a row that is not done names it too"


def live_places(cfg: Config, rows: list[Row]) -> set[tuple[str, str]]:
    """Every worktree a row not done names, by its place key."""
    return {place_key(cfg, box, path) for row in rows if not row_done(row.fields) for box, path in row.named}


def reserved(cfg: Config, records: list[dict[str, Any]], wave: str, fields: dict[str, str], box: str, path: str) -> str:
    """The outstanding-reservation gate's reason, or ""."""
    ids = outstanding(cfg, records, wave, fields, box, path)
    return f"outstanding reservation: {' '.join(ids)}" if ids else ""


def set_aside(cfg: Config, wave: str, rows: list[Row], records: list[dict[str, Any]], word: Word, left: list[str]) -> list[Word]:
    """SET ASIDE (the header): a word for each ``<k>`` the box listed beside ``word``, which passed the near side."""
    fields = next(row.fields for row in rows if row.task == word.task)
    out: list[Word] = []
    for k in left:
        parent, _, name = word.path.rstrip("/").rpartition("/")
        path = f"{parent}/{ASIDE}{name}.{k}"
        why = (LIVE if place_key(cfg, word.box, path) in live_places(cfg, rows)
               else reserved(cfg, records, wave, fields, word.box, path))
        out.append(Word(word.task, f"{word.box}:{path}", word.box, path, word.observed, why, aside=True))
    return out


def plan(cfg: Config, wave: str, rows: list[Row], chosen: list[str], records: list[dict[str, Any]]) -> list[Word]:
    """The chosen rows' placements, each with what the near side's gates found (THE GATES' first two,
    and WHAT IT READS' unconverted rows)."""
    # THE GATES' live-row gate: every worktree a row not done names (its own worktree and its
    # placements), under prep's one comparison key, a live path with a ``..`` naming its whole box.
    live_rows = [row for row in rows if not row_done(row.fields)]
    live = live_places(cfg, rows)
    unplaced = {fleet_name(cfg, box) for row in live_rows for box, path in row.named if dotted(path)}
    opaque = [row for row in live_rows if row.legacy]
    out: list[Word] = []
    for row in rows:
        if chosen and row.task not in chosen:
            continue
        fields = row.fields
        if row.legacy:
            out.append(Word(row.task, f"farside={row.legacy}", "", "", (),
                            f"a farside field from before ludics#1558, which no verb reads: {recovery_hint(fields)}"))
        if row.unconfirmed:
            listed = " ".join(f"{box}:{path}" for box, path in row.unconfirmed)
            out.append(Word(row.task, f"unconfirmed={listed}", "", "", (),
                            f"no launch confirmed these legs' reservations (boardstore's UNCONFIRMED): {recovery_hint(fields)}"))
        for box, path in row.placements:
            named, why = judge(cfg, box, path)
            if not why and row.legacy:
                why = f"its row also holds a farside field from before ludics#1558: {recovery_hint(fields)}"
            if not why and row.unconfirmed:
                why = f"its row has unconfirmed legs: {recovery_hint(fields)}"
            if not why and not row_done(fields):
                why = f"the row's state is not a done word ({fields.get('state', fields.get('status', 'none'))})"
            if not why and place_key(cfg, box, path) in live:
                why = LIVE
            if not why and named in unplaced:
                why = f"a row that is not done names a path with .. on {named}, which cannot be compared lexically"
            if not why and opaque:
                why = ("rows not done hold a farside field from before ludics#1558, which cannot be read for this gate: "
                       + "; ".join(f"{shown(o.task)}: {recovery_hint(o.fields)}" for o in opaque))
            why = why or reserved(cfg, records, wave, fields, named, path)
            out.append(Word(row.task, f"{box}:{path}", named, path, observations(cfg, records, wave, fields, named, path), why))
    return out


def close_on_box(cfg: Config, word: Word, remote: str, fetch_timeout: str, dry: bool, regenerable: list[str]) -> tuple[str, str, list[str]]:
    """(verdict, why, the ``<k>`` of each SET ASIDE from it) for a word the near side let through: the far
    side's line, read as an allowlist. A far side that said nothing readable removed something or nothing: KEPT says so."""
    args = [word.path, remote, fetch_timeout, "1" if dry else "0", secrets.token_hex(8), " ".join(word.observed),
            "1" if word.aside else "0", *regenerable]
    done = run_on(cfg, word.box, prelude(cfg, word.box) + CLOSE, args, capture=True)
    if done.unresolved:
        return "UNRESOLVED", no_answer(done, word.box) + "; then run this again", []
    if done.unreachable:
        return "UNREACHABLE", f"{word.box} did not answer; wake it and run this again", []
    lines = done.out.strip("\n").split("\n")
    verdict, sep, rest = lines[-1].partition("\t")
    why, _, left = rest.partition("\t")
    if done.rc != 0 or not sep or verdict not in FAR_VERDICTS:
        return "KEPT", f"the far side gave no verdict (exit {done.rc}); see the path on {word.box} before a re-run", []
    return verdict, why, sorted(filter(str.isdecimal, left.split()), key=int)


def regenerable_value(value: str) -> bool:
    """A ``--regenerable`` value of the header's two shapes: ``<path>`` or ``**/<path>``, every
    component of the path a plain name, none ``.git``."""
    path = value.removeprefix(ANY_DEPTH)
    return all(REGENERABLE.fullmatch(part) and part.lower() != ".git" for part in path.split("/"))


def parse(args: list[str]) -> tuple[str, list[str], list[str], str, bool]:
    wave = ""
    tasks: list[str] = []
    regenerable: list[str] = []
    remote = "origin"
    dry = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--dry-run":
            dry = True
            i += 1
            continue
        if arg in ("--task", "--regenerable", "--remote"):
            if i + 1 >= len(args) or not args[i + 1]:
                die(f"farside-close: {arg} needs a value ({USAGE})")
            value = args[i + 1]
            i += 2
            if arg == "--task":
                tasks.append(value)
            elif arg == "--remote":
                if not REMOTE.fullmatch(value) or value.startswith("-"):
                    die(f"farside-close: --remote {shlex.quote(value)} is no remote name")
                remote = value
            else:
                if not regenerable_value(value):
                    die(f"farside-close: --regenerable {shlex.quote(value)} is neither a directory path inside a worktree "
                        f"nor {ANY_DEPTH}<path> (the header's shapes)")
                regenerable.append(value)
            continue
        if arg.startswith("-") or wave:
            die(f"farside-close: unexpected {shlex.quote(arg)} ({USAGE})")
        wave = arg
        i += 1
    if not wave:
        die(f"farside-close: expected <wave> ({USAGE})")
    return wave, tasks, regenerable, remote, dry


def cmd_farside_close(cfg: Config, args: list[str]) -> int:
    wave, tasks, regenerable, remote, dry = parse(args)
    fetch_timeout = fetch_timeout_s(cfg)
    if not dry:
        rc = anchor_gate(cfg, "FARSIDE CLOSE", wave, True)
        if rc != 0:
            return rc
    doc = board_document(cfg, wave)
    if isinstance(doc, int):
        return doc
    done = listing(cfg)
    if done.unreachable:
        err(f"FARSIDE CLOSE REFUSED {wave}: " + no_answer(done, f"the registry on {cfg.anchor}", "; nothing removed"))
        return 4
    records = records_of(done.out) if done.rc == 0 else None
    if records is None:
        err(f"FARSIDE CLOSE REFUSED {wave}: the registry could not be read; nothing removed")
        return 1
    rows = rows_of(doc)
    unknown = [t for t in tasks if t not in [row.task for row in rows]]
    if unknown:
        err(f"FARSIDE CLOSE REFUSED {wave}: no task {' '.join(shlex.quote(t) for t in unknown)} on the board; nothing removed")
        return 1
    tally: Counter[str] = Counter()
    words = plan(cfg, wave, rows, tasks, records)
    while words:
        word = words.pop(0)
        verdict, why, left = ("KEPT", word.held, []) if word.held else close_on_box(cfg, word, remote, fetch_timeout, dry, regenerable)
        words[:0] = set_aside(cfg, wave, rows, records, word, left)
        tally[verdict] += 1
        cli.say(f"FARSIDE {verdict} {shown(word.text)} ({shlex.quote(word.task)}): {why}")
    counts = ", ".join(f"{n} {name.lower()}" for name, n in sorted(tally.items())) or "no far-side worktrees"
    cli.say(f"FARSIDE CLOSE {wave}: {counts}")
    if tally["UNREACHABLE"] or tally["UNRESOLVED"]:
        return 4
    return 0 if all(name in CLEARED for name in tally) else 3

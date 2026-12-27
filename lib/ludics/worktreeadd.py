"""``git worktree add``, ``git worktree list`` and ``git fetch``, tried again when they met another
``add``'s half-made worktree (ludics#2187, #2241).

Each reads the ``commondir`` of every worktree of the repository, and dies when one is empty, as
another ``add`` leaves its own between creating that file and writing it. That failure alone is tried
again, a few times, or once for a fetch, which may cost minutes and is safe to repeat: the other
``add`` may be anyone's, so a lock taken here would not keep it out. One that was killed there leaves
the file empty for good, which the last try reports.

Two forms with one rule: ``worktree_add`` and ``worktree_list`` for Python, and for the shell of a
far-side script the functions of ``WORKTREE_ADD`` and ``FETCH_ORIGIN``.
``scripts/run-against-base.sh`` has its own copy of the predicate (``half_written``, #2131), since it
runs from any checkout without this package.

THE BOUNDARY. A try is made again only when all of these hold; any other failure is the caller's at
once, with git's words:
- git's whole message is its one line ``fatal: failed to read <...>/worktrees/<id>/commondir: <reason>``.
  The reason is not read: an empty file sets no errno. The tries ask for untranslated messages
  (LANGUAGE=C, which leaves the locale to hooks and filters), and an ``add`` for ``--quiet``, so that
  nothing else is in it. A fetch dies of it in its check of what it received, and says so in one more
  line, ``error: <url> did not send all necessary objects``, which may follow in the shell's form.
- that file, looked up in the checkout's own repository, can be read now, or is gone again.
- of an ``add``, the new worktree is not there: a post-checkout hook can fail an ``add`` that made it.
- of an ``add`` asked for a new branch, there is none of that name, or it is at the commit asked for. git
  makes the branch, refusing a name that is taken, before it reads the other worktrees, and leaves it
  when it dies there: so it is this ``add``'s, and it is deleted (if it is still at that commit, one
  step of ``update-ref``) for the next try to make again. Checking it out instead would take whatever
  commit it was moved to meanwhile. One that has moved, or is a symbolic ref, is another's by now: it
  stays, and the reason is added to git's words. A name made symbolic just before that step loses
  itself alone (``--no-deref``), never the branch it names.
Not covered: the same read by another git command (``worktree remove``, ``branch -D``), and any call
that does not go through this module. The post-merge clean-up's fetches are among those on purpose: to
try one again is to capture its message, and past the remote topic's deletion a failure in that would
cost the clean-up git's status and the topic its restoration.
"""

import dataclasses
import os
import re
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence

from ludics import proc

TRIES = 5
PAUSE = 0.5
_HALF_WRITTEN = re.compile(r"fatal: failed to read (?:[^\n]*/)?worktrees/([^/\n]+)/commondir: [^\n]*\n?")

type Run = Callable[[Sequence[str], Mapping[str, str]], proc.Completed]


def _run(args: Sequence[str], env: Mapping[str, str]) -> proc.Completed:
    return proc.run_tool("git", args, env=env, stdin=subprocess.DEVNULL)


def _untranslated(env: Mapping[str, str] | None) -> dict[str, str]:
    return {**(os.environ if env is None else env), "LANGUAGE": "C"}


def _half_written(checkout: str, said: str, environ: Mapping[str, str], run: Run) -> bool:
    named = _HALF_WRITTEN.fullmatch(said)
    common = run(["-C", checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"], environ) if named else None
    if named is None or common is None or common.rc != 0:
        return False
    file = os.path.join(proc.substitution(common.stdout), "worktrees", named[1], "commondir")
    try:
        if os.path.isfile(file):
            with open(file, "rb") as f:
                f.read()
            return True
    except OSError:
        pass
    # Absence is asked last: a worktree's removal may take the file at any point before the read ends.
    return not os.path.exists(file)


def worktree_list(checkout: str, *options: str, run: Run = _run) -> proc.Completed:
    """``git worktree list options`` in ``checkout``: the last try's result. ``run`` is ``worktree_add``'s."""
    environ = _untranslated(None)
    for left in reversed(range(TRIES)):
        done = run(["-C", checkout, "worktree", "list", *options], environ)
        if done.rc == 0 or left == 0 or not _half_written(checkout, done.stderr, environ, run):
            return done
        time.sleep(PAUSE)
    raise AssertionError("unreachable: the last try returns")


def worktree_add(checkout: str, path: str, rev: str, *, new_branch: str = "", detach: bool = True,
                 config: Sequence[str] = (), env: Mapping[str, str] | None = None, run: Run = _run) -> proc.Completed:
    """``git worktree add`` of ``path`` at ``rev`` in ``checkout``: the last try's result.

    HEAD is on ``new_branch`` made at ``rev``, or detached there, or (``detach=False``) on the
    existing branch ``rev``. ``config`` is git's ``-c`` words, ``env`` the environment in place of this
    process's, and ``run`` starts git for a caller that has its own way to."""
    environ = _untranslated(env)

    def git(*args: str) -> proc.Completed:
        return run(["-C", checkout, *args], environ)

    def tip(name: str) -> str:
        done = git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        return done.stdout.strip() if done.rc == 0 else ""

    ref = f"refs/heads/{new_branch}"

    def kept() -> str:
        """Deletes the branch the failed try made: why it is still there, or "" when it is not."""
        if git("symbolic-ref", "--quiet", ref).rc == 0:
            return f"{ref} is a symbolic ref by now, which is not deleted"
        if not tip(ref):
            return ""
        at = tip(rev)  # never empty below: update-ref would take that for any commit
        if not at:
            return f"{ref} is not deleted: {rev} names no commit by now"
        gone = git("update-ref", "--no-deref", "-d", ref, at)
        return "" if gone.rc == 0 else gone.stderr.strip() or f"{ref} was not deleted: update-ref exited {gone.rc}"

    how = ["-b", new_branch] if new_branch else ["--detach"] if detach else []
    for left in reversed(range(TRIES)):
        done = git(*config, "worktree", "add", "--quiet", *how, "--", path, rev)
        if (done.rc == 0 or left == 0 or os.path.lexists(os.path.join(checkout, path, ".git"))
                or not _half_written(checkout, done.stderr, environ, run)):
            return done
        if new_branch and (why := kept()):
            return dataclasses.replace(done, stderr=f"{done.stderr.rstrip()}\n{why}\n")
        time.sleep(PAUSE)
    raise AssertionError("unreachable: the last try returns")


# _half_written for a far side (bash 3.2), which both functions below stand on.
HALF_WRITTEN = r"""# half_written <checkout> <git's message>: git died on another add's empty commondir alone
# (lib/ludics/worktreeadd.py, THE BOUNDARY).
half_written() {
  local file re=$'^fatal: failed to read ([^\n]*/)?worktrees/([^/\n]+)/commondir: [^\n]*(\nerror: [^\n]* did not send all necessary objects)?$'
  [[ $2 =~ $re ]] || return 1
  file=worktrees/${BASH_REMATCH[2]}/commondir
  file=$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/$file || return 1
  { [ -f "$file" ] && cat -- "$file" >/dev/null 2>&1; } || [ ! -e "$file" ]
}
"""

# After farside.HELPERS, for its ``bounded``. Both tries share the one bound, which is all that a caller's
# lock wait allows for. Git's words are dropped, as the callers' lines name the failure.
FETCH_ORIGIN = HALF_WRITTEN + r"""# fetch_origin <checkout> <seconds>: `git fetch -q origin`, tried once more on another add's empty
# commondir alone; the last try's status, 124 when a try was ended as the seconds ran out.
fetch_origin() {
  local said rc=0 end=$((SECONDS + $2)) left
  said=$(bounded "$2" env LANGUAGE=C git -C "$1" fetch -q origin) || rc=$?
  [ "$rc" != 0 ] && half_written "$1" "$said" || return "$rc"
  sleep """ + str(PAUSE) + r"""
  left=$((end - SECONDS))
  [ "$left" -gt 0 ] || return "$rc"
  bounded "$left" git -C "$1" fetch -q origin >/dev/null
}
"""

# worktree_add for a far side. Prints what git said on stderr, a hook's words included, and returns the
# last try's status.
WORKTREE_ADD = HALF_WRITTEN + r"""# worktree_add <checkout> <worktree> <commit> [<new branch>], detached without one: `git worktree add`,
# tried again where half_written.
# branch_kept <checkout> <branch> <commit>: deletes the branch a failed try made; prints why it is still there.
branch_kept() {
  local ref="refs/heads/$2" at
  if git -C "$1" symbolic-ref --quiet "$ref" >/dev/null 2>&1; then
    printf '%s\n' "$ref is a symbolic ref by now, which is not deleted"
  elif git -C "$1" show-ref --verify --quiet "$ref"; then
    if at=$(git -C "$1" rev-parse --verify --quiet "$3^{commit}"); then
      at=$(git -C "$1" update-ref --no-deref -d "$ref" "$at" 2>&1) || printf '%s\n' "${at:-$ref was not deleted}"
    else
      printf '%s\n' "$ref is not deleted: $3 names no commit by now"
    fi
  fi
}
worktree_add() {
  local co="$1" wt="$2" rev="$3" new="${4:-}" made="$2" why="" said="" rc=0 left=""" + str(TRIES) + r"""
  if [ -n "$new" ]; then
    set -- -b "$new" -- "$wt" "$rev"
  else
    set -- --detach -- "$wt" "$rev"
  fi
  case $made in /*) ;; *) made=$co/$made ;; esac # as git reads it, after -C
  while :; do
    rc=0; left=$((left - 1))
    said=$(LANGUAGE=C git -C "$co" worktree add --quiet "$@" </dev/null 2>&1) || rc=$?
    [ "$rc" != 0 ] && [ "$left" -gt 0 ] && [ ! -e "$made/.git" ] && half_written "$co" "$said" || break
    [ -z "$new" ] || why=$(branch_kept "$co" "$new" "$rev")
    [ -z "$why" ] || { said="$said"$'\n'"$why"; break; }
    sleep """ + str(PAUSE) + r"""
  done
  [ -z "$said" ] || printf '%s\n' "$said" >&2
  return "$rc"
}
"""

"""``git worktree add``, tried again when it met another ``add``'s half-made worktree (ludics#2187).

``git worktree add`` first reads the ``commondir`` of every worktree of the repository, and dies when
one is empty, as another ``add`` leaves its own between creating that file and writing it. That failure
alone is tried again, a few times: the other ``add`` may be anyone's, so a lock taken here would not
keep it out. One that was killed there leaves the file empty for good, which the last try reports.

Two forms with one rule: ``worktree_add`` for Python, and ``WORKTREE_ADD``, the shell functions a
far-side script starts with. ``scripts/run-against-base.sh`` has its own copy of the predicate
(``half_written``, #2131), since it runs from any checkout without this package.

THE BOUNDARY. A try is made again only when all of these hold; any other failure is the caller's at
once, with git's words:
- git's whole message is its one line ``fatal: failed to read <...>/worktrees/<id>/commondir: <reason>``.
  The reason is not read: an empty file sets no errno. The tries ask for ``--quiet`` and untranslated
  messages (LANGUAGE=C, which leaves the locale to hooks and filters), so that nothing else is in it.
- that file, looked up in the checkout's own repository, can be read now, or is gone again.
- the new worktree is not there: a post-checkout hook can fail an ``add`` that made it.
- where a new branch was asked for, there is none of that name, or it is at the commit asked for. git
  makes the branch, refusing a name that is taken, before it reads the other worktrees, and leaves it
  when it dies there: so it is this ``add``'s, and it is deleted (if it is still at that commit, one
  step of ``update-ref``) for the next try to make again. One that has moved is another's by now.
  Checking it out instead would take whatever commit it was moved to meanwhile.
Not covered: the same read by another git command (``worktree list``, ``branch -d``).
"""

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


def worktree_add(checkout: str, path: str, rev: str, *, new_branch: str = "", detach: bool = True,
                 config: Sequence[str] = (), env: Mapping[str, str] | None = None, run: Run = _run) -> proc.Completed:
    """``git worktree add`` of ``path`` at ``rev`` in ``checkout``: the last try's result.

    HEAD is on ``new_branch`` made at ``rev``, or detached there, or (``detach=False``) on the
    existing branch ``rev``. ``config`` is git's ``-c`` words, ``env`` the environment in place of this
    process's, and ``run`` starts git for a caller that has its own way to."""
    environ = {**(os.environ if env is None else env), "LANGUAGE": "C"}

    def git(*args: str) -> proc.Completed:
        return run(["-C", checkout, *args], environ)

    def tip(name: str) -> str:
        done = git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        return done.stdout.strip() if done.rc == 0 else ""

    def half_written(said: str) -> bool:
        named = _HALF_WRITTEN.fullmatch(said)
        common = git("rev-parse", "--path-format=absolute", "--git-common-dir") if named else None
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

    ref = f"refs/heads/{new_branch}"
    how = ["-b", new_branch] if new_branch else ["--detach"] if detach else []
    for left in reversed(range(TRIES)):
        done = git(*config, "worktree", "add", "--quiet", *how, "--", path, rev)
        if (done.rc == 0 or left == 0 or os.path.lexists(os.path.join(checkout, path, ".git"))
                or not half_written(done.stderr)):
            return done
        if new_branch and tip(ref):
            at = tip(rev)  # never empty below: update-ref would take that for any commit
            if not at or git("update-ref", "-d", ref, at).rc != 0:
                return done
        time.sleep(PAUSE)
    raise AssertionError("unreachable: the last try returns")


# worktree_add for a far side (bash 3.2). Prints what git said on stderr, a hook's words included, and
# returns the last try's status.
WORKTREE_ADD = r"""# half_written <checkout> <git's message>; worktree_add <checkout> <worktree> <commit> [<new branch>],
# detached without one: `git worktree add`, tried again on another add's empty commondir alone
# (lib/ludics/worktreeadd.py, THE BOUNDARY).
half_written() {
  local file re=$'^fatal: failed to read ([^\n]*/)?worktrees/([^/\n]+)/commondir: [^\n]*$'
  [[ $2 =~ $re ]] || return 1
  file=worktrees/${BASH_REMATCH[2]}/commondir
  file=$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/$file || return 1
  { [ -f "$file" ] && cat -- "$file" >/dev/null 2>&1; } || [ ! -e "$file" ]
}
worktree_add() {
  local co="$1" wt="$2" rev="$3" new="${4:-}" at="" said="" rc=0 left=""" + str(TRIES) + r"""
  if [ -n "$new" ]; then
    set -- -b "$new" -- "$wt" "$rev"
  else
    set -- --detach -- "$wt" "$rev"
  fi
  while :; do
    rc=0; left=$((left - 1))
    said=$(LANGUAGE=C git -C "$co" worktree add --quiet "$@" </dev/null 2>&1) || rc=$?
    [ "$rc" != 0 ] && [ "$left" -gt 0 ] && [ ! -e "$wt/.git" ] && half_written "$co" "$said" || break
    if [ -n "$new" ] && git -C "$co" show-ref --verify --quiet "refs/heads/$new"; then
      at=$(git -C "$co" rev-parse --verify --quiet "$rev^{commit}") &&
        git -C "$co" update-ref -d "refs/heads/$new" "$at" 2>/dev/null || break
    fi
    sleep """ + str(PAUSE) + r"""
  done
  [ -z "$said" ] || printf '%s\n' "$said" >&2
  return "$rc"
}
"""

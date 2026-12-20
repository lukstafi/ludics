"""Measurement inputs at assignment (ludics#1828).

Read two exact commit IDs in the wave checkout, fetching missing objects from origin without
updating refs or FETCH_HEAD. Compare only paths matched by the validated declarations: the
unique merge base to the target tip for drift (both names of a rename), Git's unmerged paths
for conflicts, and files at the measured commit for coverage. No worktree or index diff,
no inference from a command. A failed or incomplete Git listing is never an empty comparison.
Like merge-build, merge-tree needs Git >= 2.38 and may add objects to the object store.
"""

import os
import subprocess
from dataclasses import dataclass

from ludics import proc
from ludics.fleetworker.revision import SHA40
from ludics.prreview.measurement import hits, unmatched

FETCH_TIMEOUT = 300.0
DIFF = ("diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--ignore-submodules=none")
FILES = ("ls-tree", "-r", "-z", "--name-only")


@dataclass(frozen=True)
class Compared:
    measured: str
    tip: str
    base: str
    changed: list[str]
    conflicts: list[str]
    dead: list[str]


@dataclass(frozen=True)
class Uncompared:
    why: str


def git(checkout: str, *args: str) -> proc.Completed:
    return proc.run_tool("git", ["-C", checkout, *args], stdin=subprocess.DEVNULL,
                         env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"},
                         timeout=FETCH_TIMEOUT if args[0] == "fetch" else 60)


def have(checkout: str, sha: str) -> bool:
    """Only a commit itself counts: peeling a tag would compare a different object."""
    def commit() -> bool:
        obj = git(checkout, "cat-file", "-t", sha)
        return obj.rc == 0 and obj.stdout.strip() == "commit"

    if not SHA40.fullmatch(sha):
        return False
    if commit():
        return True
    fetched = git(checkout, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                  "origin", sha)
    return fetched.rc == 0 and commit()


def paths(done: proc.Completed) -> list[str] | None:
    if done.rc or (done.stdout and not done.stdout.endswith("\0")):
        return None
    names = done.stdout.split("\0")[:-1]
    return names if all(names) else None


def conflicts(checkout: str, tip: str, measured: str) -> list[str] | None:
    # With --no-messages -z the first field is the tree ID, followed only by unmerged paths.
    merged = git(checkout, "merge-tree", "--write-tree", "--name-only", "-z", "--no-messages", tip, measured)
    tree, sep, tail = merged.stdout.partition("\0")
    if not sep or not SHA40.fullmatch(tree):
        return None
    if merged.rc == 0 and not tail:
        return []
    if merged.rc == 1 and tail.endswith("\0"):
        names = tail.split("\0")[:-1]
        if all(names):
            return names
    return None


def compare(checkout: str, measured: str, tip: str, patterns: list[str]) -> Compared | Uncompared:
    for sha in dict.fromkeys((measured, tip)):
        if not have(checkout, sha):
            return Uncompared(f"commit {sha} unavailable in the wave checkout after checking origin")
    common = git(checkout, "merge-base", "--all", measured, tip)
    base = common.stdout.strip()
    if common.rc or not SHA40.fullmatch(base):
        return Uncompared("could not establish a unique merge base")
    changed = paths(git(checkout, *DIFF, base, tip, "--"))
    if changed is None:
        return Uncompared(f"could not read changes since merge base {base}")
    files = paths(git(checkout, *FILES, measured))
    if files is None:
        return Uncompared(f"could not list files at {measured}")
    unmerged = conflicts(checkout, tip, measured)
    if unmerged is None:
        return Uncompared("could not read conflicts from git merge-tree (requires Git >= 2.38)")

    def declared(names: list[str]) -> list[str]:
        return [path for path, _, _ in hits([(name,) for name in names], patterns)]

    return Compared(measured, tip, base, declared(changed), declared(unmerged), unmatched(files, patterns))

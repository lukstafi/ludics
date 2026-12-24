"""Measurement inputs at assignment (ludics#1828).

Read two exact commit IDs in the wave checkout, fetching missing objects from origin without
updating refs or FETCH_HEAD. Compare only paths matched by the validated declarations: the
unique merge base to the target tip for drift (both names of a rename), Git's unmerged paths
and structured conflict path fields for conflicts, and files at the measured commit for coverage.
The measured-to-merge diff catches main edits carried through worker renames. Ignore human
messages and synthetic conflict names outside the measured files and main-side changes. No worktree or index diff,
no inference from a command. A failed or incomplete Git listing is never an empty comparison.
Like merge-build, merge-tree needs Git >= 2.38 and may add objects to the object store.

``holding`` (ludics#1923) asks the same comparison of each open PR: what merging its head into the
base commit GitHub lists for it would change. That is the question merge's MEASUREMENT INPUTS gate
asks (prreview/measurement.py), read here from Git, a rename on either side included. The one known
difference: a PR whose edit the base already carries under a renamed path changes nothing in the
merge, so it is not counted here, while the gate holds it by its name. It is a count for a reader,
never a gate: a PR that cannot be compared is named, not guessed.
"""

import subprocess
from dataclasses import dataclass

from ludics import agy, proc
from ludics.fleetworker.revision import SHA40, Pull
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
                         env={**agy.environment(), "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"},
                         timeout=FETCH_TIMEOUT if args[0] == "fetch" else 60)


def commit(checkout: str, sha: str) -> bool:
    """Only a commit itself counts: peeling a tag would compare a different object."""
    obj = git(checkout, "cat-file", "-t", sha)
    return obj.rc == 0 and obj.stdout.strip() == "commit"


def fetch(checkout: str, *shas: str) -> bool:
    return git(checkout, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
               "origin", *shas).rc == 0


def have(checkout: str, sha: str) -> bool:
    if not SHA40.fullmatch(sha):
        return False
    return commit(checkout, sha) or (fetch(checkout, sha) and commit(checkout, sha))


def paths(done: proc.Completed) -> list[str] | None:
    if done.rc or (done.stdout and not done.stdout.endswith("\0")):
        return None
    names = done.stdout.split("\0")[:-1]
    return names if all(names) else None


def merge(checkout: str, tip: str, measured: str) -> tuple[str, set[str]] | None:
    """Git's -z stream: tree, unmerged paths, empty field, then counted path groups with a
    stable type and a human message. A file displaced by a directory can have its original
    path only in the group. Auto-merging by itself is not a conflict."""
    merged = git(checkout, "merge-tree", "--write-tree", "--name-only", "-z", "--messages", tip, measured)
    fields = merged.stdout.split("\0")
    if merged.rc not in (0, 1) or fields.pop() or not fields or not SHA40.fullmatch(fields[0]):
        return None
    tree = fields[0]
    if merged.rc == 0:
        return tree, set()
    if "" not in fields:
        return None
    end = fields.index("")
    conflicts = set(fields[1:end])
    i = end + 1
    while i < len(fields):
        count = fields[i]
        if not count.isdecimal() or len(count) > 9:
            return None
        kind = i + 1 + int(count)
        if kind + 1 >= len(fields):
            return None
        if fields[kind].startswith("CONFLICT"):
            conflicts.update(fields[i + 1:kind])
        i = kind + 2
    return (tree, conflicts) if conflicts else None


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
    merged = merge(checkout, tip, measured)
    if merged is None:
        return Uncompared("could not read conflicts from git merge-tree (requires Git >= 2.38)")
    tree, unmerged = merged
    carried = paths(git(checkout, *DIFF, measured, tree, "--"))
    if carried is None:
        return Uncompared("could not read the merge's effects on measured files")
    # A synthetic path produced only to hold a conflict is not an input in either tree.
    real = set(files).union(changed)
    affected = list(dict.fromkeys([*changed, *(name for name in carried if name in real)]))

    def declared(names: list[str]) -> list[str]:
        return [path for path, _, _ in hits([(name,) for name in names], patterns)]

    return Compared(measured, tip, base, declared(affected), declared(sorted(unmerged & real)), unmatched(files, patterns))


@dataclass(frozen=True)
class Holding:
    held: list[int]
    uncompared: dict[int, str]


def holding(checkout: str, pulls: list[Pull], patterns: list[str]) -> Holding | Uncompared:
    """The PRs whose merge would change a declared input. The missing commits are fetched in one
    call, so an unreachable origin costs one timeout and not one for each PR."""
    missing = [sha for sha in dict.fromkeys(sha for pull in pulls for sha in (pull.head, pull.base)) if not commit(checkout, sha)]
    if missing and not fetch(checkout, *missing):
        return Uncompared("their commits could not be fetched from origin")
    held: list[int] = []
    uncompared: dict[int, str] = {}
    for pull in pulls:
        found = compare(checkout, pull.base, pull.head, patterns)
        if isinstance(found, Uncompared):
            uncompared[pull.number] = found.why
        elif found.changed:
            held.append(pull.number)
    return Holding(held, uncompared)

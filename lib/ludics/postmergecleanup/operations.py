"""The state a Git operation under way keeps in a worktree's git directory: pending commits, and with
``--autostash`` uncommitted edits, a clean tree and a plain stash list do not show. Read by both
removals of a worktree: ``cleanup.py``'s, and fleetworker's farside-close.

``REBASE_HEAD`` is not on the list (#982): Git can leave the file behind a finished rebase (six of
one wave's worktrees had it), and a rebase in progress is its ``rebase-merge`` or ``rebase-apply``
directory, which every backend holds from its start to its end.
"""

ACTIVE_OPERATIONS = (
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_START",
    "BISECT_LOG",
    "BISECT_NAMES",
    "BISECT_TERMS",
    "BISECT_RUN",
    "BISECT_ANCESTORS_OK",
    "BISECT_EXPECTED_REV",
    "sequencer",
    "rebase-merge",
    "rebase-apply",
)

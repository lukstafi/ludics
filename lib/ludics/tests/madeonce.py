"""A fixture's git repositories, made once in a process and copied for each case (#2276).

Making them costs a case a git process a step, more than many a case itself costs. ``copied`` makes them at
the first call for ``make`` and gives each call a copy of its own, so no case sees another's edits.

WHAT A COPY CORRECTS (closed), so that it reads as repositories made in place would: the directory's
own path in each repository's ``config`` (a remote's URL), and each index, which names its files by inode.
Git writes a path of ``PLAIN`` characters into ``config`` as it is; where either directory's has any other,
the case has repositories made in its own directory instead.
Nothing else that holds a path is looked for, so ``make`` leaves no linked worktree. The hooks git installs
as samples are left out. Every copy has the commits of the first, with their dates.
"""

import glob
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from typing import Any

PLAIN = re.compile(r"[\w ./:@%+=,~-]+", re.ASCII)

# Each held directory goes with the interpreter, as ludics.tests' own state does.
_MADE: dict[Callable[[str], Any], tuple["tempfile.TemporaryDirectory[str]", list[str], Any]] = {}


def _first(make: Callable[[str], Any]) -> tuple["tempfile.TemporaryDirectory[str]", list[str], Any]:
    held = tempfile.TemporaryDirectory(prefix="ludics-made-once.", ignore_cleanup_errors=True)
    top = os.path.realpath(held.name)
    said = make(top)
    repositories: list[str] = []
    for here, dirs, files in os.walk(top):
        if "HEAD" in files and "objects" in dirs:
            repositories.append(os.path.relpath(here, top))
            for sample in glob.iglob(os.path.join(glob.escape(here), "hooks", "*.sample")):
                os.unlink(sample)
            dirs.clear()
    return held, repositories, said


def copied[T](make: Callable[[str], T], into: str) -> T:
    """A copy, in the directory ``into``, of what ``make`` made in the directory it was given, and what it
    returned (the same object each time, which no case may change). ``make`` is a function of a module, the
    key of what is held."""
    into = os.path.realpath(into)
    if not PLAIN.fullmatch(os.path.realpath(tempfile.gettempdir()) + into):
        return make(into)
    if make not in _MADE:
        _MADE[make] = _first(make)
    held, repositories, said = _MADE[make]
    top = os.path.realpath(held.name)
    shutil.copytree(top, into, symlinks=True, dirs_exist_ok=True)
    for repository in (os.path.join(into, path) for path in repositories):
        config = os.path.join(repository, "config")
        with open(config, encoding="utf-8") as f:
            text = f.read()
        if top in text:
            with open(config, "w", encoding="utf-8") as f:
                f.write(text.replace(top, into))
        if os.path.exists(os.path.join(repository, "index")):
            subprocess.run(["git", "-C", os.path.dirname(repository), "update-index", "-q", "--refresh"], check=True)
    return said

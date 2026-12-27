"""``pr-review.sh run-evidence <run dir>...``: the evidence line a PR owes for each run, read from the
run's own directory (ludics#2275).

Why. A review asks of each run its command, its exit status, the full commit and that the tree was
clean at the start, and of the merged-tree check its head, base, exit status and run directory. Workers
copied these by hand, and one fact left out cost a review round. This prints one line for each
directory, to paste, and writes ``MISSING <fact>: <why>`` for each fact the directory does not hold. It
never fills one in from somewhere else (the checkout, git, GitHub), and it posts nothing.

THE DIRECTORIES IT READS -- the boundary, a closed list. A bg-run.sh run directory (its files ``log`` and
``cpid``, and no ``held``, which marks an ``execution hold --record``):

- of a slot batch or a leg: it holds the ``batch`` file those write (fleetworker/runfacts.py);
- of a merged-tree check: the log's last line is ``merge-build --recheck-only``'s own (THE CLOSING LINE);
- of any other run: its exit status is printed, and the rest is missing. So reads a run from before the
  ``batch`` file or by an older checkout, a batch that never got its slot or is nested in a slot or a hold,
  a run under no slot, and a script whose batches are not the whole run.

Any other path is named as not read.

WHERE EACH FACT IS READ. A slot batch's and a leg's command, commit, tree and box: in the files their
wrapper wrote, never in the log, whose lines the command's text and output may quote. The exit status:
``rc``; for a leg the runner's, which the leg's box reported, and ``rc`` too where it is another. A ``{file}``
the leg shipped is written as that word, and what it held is missing. What it does not read: the tree at the
end, a leg's ``--control`` verdict, and what a script named as the command ran.

THE CLOSING LINE. ``merge-build --recheck-only`` ends its output with it once both revisions are resolved,
whatever the verdict (``MergedTree``, written by mergedry.py and read back here). The run directory it
names is the one whose ``log`` is the check's own stdout: ``BG_RUN_DIR`` alone may be inherited from
another run. What slots the check takes are its own; where another batch of the run asked for one, it is missing
that the check is the whole run. A line that names another directory, or none, is not taken as this run's check. The base is the
commit ``--base`` resolved to; the check fetches nothing.

Exit: 0 every fact found, whatever the runs' own verdicts; 1 a fact missing or a directory not read;
2 usage.
"""

import contextlib
import json
import os
import re
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from ludics import cli
from ludics.fleetworker import runfacts
from ludics.prreview.core import GhSession, die, shell_quote

SHA = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
TAIL = 1 << 16  # bytes of a log's end, far over THE CLOSING LINE's length
MISSING = "MISSING "
FACTS = "command, commit, tree at start and box"
NO_DIRECTORY = "no run directory (its output goes to no bg-run.sh log)"
_CLOSING = re.compile(
    rf"merge-build --recheck-only: head ({SHA}), base ({SHA}) \((.*)\), exit ([0-9]+), (?:run directory (.*)|no run directory .*)"
)


@dataclass(frozen=True)
class MergedTree:
    """A ``merge-build --recheck-only`` run's facts, and THE CLOSING LINE that states them."""

    head: str
    base: str
    named: str  # --base as given, ``shell_quote``d
    exit: int
    directory: str = ""

    def line(self) -> str:
        where = f"run directory {shell_quote(self.directory)}" if self.directory else NO_DIRECTORY
        return (f"merge-build --recheck-only: head {self.head}, base {self.base} ({self.named}),"
                f" exit {self.exit}, {where}")


def plain(text: str) -> str:
    """``text`` with every character that could break or hide part of a line written as its escape. (The
    fleet's ``one_line`` is registry.py's, which imports ``fcntl``: Git Bash's Python has none.)"""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)


def span(text: str) -> str:
    """``text`` as one Markdown code span, whatever backticks it holds."""
    text = plain(text)
    fence = "`" * (max(map(len, re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def missing(fact: str, why: str) -> str:
    return f"{MISSING}{fact}: {plain(why)}"


def own_directory(env: Mapping[str, str]) -> str:
    """The bg-run.sh directory whose ``log`` this process's stdout is, or empty."""
    directory = env.get("BG_RUN_DIR", "")
    if not os.path.isabs(directory):
        return ""
    try:
        same = os.path.samestat(os.stat(os.path.join(directory, "log")), os.fstat(sys.stdout.fileno()))
    except (OSError, ValueError):
        return ""
    return directory if same else ""


def text_of(facts: Mapping[str, Any], name: str) -> str:
    value = facts.get(name)
    return value if isinstance(value, str) else ""


def tree_facts(facts: Mapping[str, Any], why: str) -> list[str]:
    """The commit and the tree's state, or that they are missing: ``why``."""
    commit, tree = text_of(facts, "commit"), text_of(facts, "tree")
    if not re.fullmatch(SHA, commit) or not tree:
        return [missing("commit and tree at start", why)]
    if tree == "clean":
        return [f"commit {commit}", "tree clean at start"]
    if tree.startswith("not clean: "):
        return [f"commit {commit}", f"tree NOT CLEAN at start ({plain(tree.removeprefix('not clean: '))})"]
    return [f"commit {commit}", missing("tree at start", "git could not read the whole worktree")]


def batch_facts(directory: str, batch: Mapping[str, Any], status: str) -> list[str]:
    """What the run's own slot batch or leg left (runfacts.py's THE FILES)."""
    words, box = batch.get("command"), text_of(batch, "box")
    kind = text_of(batch, "kind")
    if kind == "part":
        return [missing(FACTS, "the run is a script that starts its batches itself; none of them is the whole run"), status]
    if os.path.lexists(os.path.join(directory, runfacts.MORE)):
        return [missing(FACTS, "another batch asked for a slot in this run beside its own command's"), status]
    if kind not in ("slot", "leg") or not isinstance(words, list) or not all(isinstance(word, str) for word in cast(list[Any], words)):
        return [missing(FACTS, f"the `{runfacts.NAME}` file is not one this version reads"), status]
    command = span(shlex.join(cast(list[str], words)))
    if kind == "slot":
        untold = text_of(batch, "untold") or "the batch named no --own-checkout"
        return [command, status, *tree_facts(batch, untold), f"on {plain(box)}" if box else missing("box", "not in the file")]
    end = record(directory, runfacts.END)
    code, box = end.get("exit"), text_of(end, "box")
    if not isinstance(code, int) or not box:
        return [command, missing("the runner's exit status, commit, tree at start and box", "the leg's box reported no end of the runner"),
                f"the leg's own {status}" if status.startswith("exit ") else status]
    facts = [command, f"exit {code}", *([] if status == f"exit {code}" else [f"the leg's own {status}" if status.startswith("exit ") else status]),
             *tree_facts(end, "not in the leg's report"), f"on {plain(box)}"]
    if shipped := text_of(batch, "file"):
        facts.append(missing("what {file} ran", f"only its name is recorded, --file {shell_quote(shipped)}"))
    return facts


def same_directory(written: str, directory: str) -> bool:
    if written == shell_quote(directory):
        return True
    with contextlib.suppress(OSError, ValueError):
        return os.path.samefile(shlex.split(written)[0], directory)
    return False


def merged_facts(closing: re.Match[str], status: str, directory: str) -> list[str]:
    facts = [plain(closing[0])]
    if closing[5] is None or not same_directory(closing[5], directory):
        facts.append(missing(f"that this was the check of {shell_quote(directory)}", "the line names another run directory, or none"))
    if status != f"exit {closing[4]}":
        facts.append(f"the run's own {status}" if status.startswith("exit ") else status)
    return facts


def record(directory: str, name: str) -> dict[str, Any]:
    """The JSON object in the run directory's file ``name``; empty where it holds none."""
    path = os.path.join(directory, name)
    if os.path.isfile(path):
        with contextlib.suppress(OSError, ValueError), open(path, encoding="utf-8") as handle:
            value = json.load(handle)
            if isinstance(value, dict):
                return cast(dict[str, Any], value)
    return {}


def exit_status(directory: str) -> str:
    said, path = "", os.path.join(directory, "rc")
    if os.path.isfile(path):
        with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace") as handle:
            said = handle.read().strip()
    if re.fullmatch(r"[0-9]+", said):
        return f"exit {said}"
    return missing("exit status", "no readable rc: the run has not finished, died or was stopped"
                                  " (`bg-run.sh wait <dir> --within 0` says which)")


def last_line(path: str) -> str:
    with open(path, "rb") as handle:
        handle.seek(max(0, os.fstat(handle.fileno()).st_size - TAIL))
        return handle.read().decode("utf-8", "replace").rstrip().rpartition("\n")[2]


def evidence(directory: str) -> tuple[str, bool]:
    """The directory's line, and whether it holds every fact."""
    # As given: collapsing a `..` that follows a symlink would name another run's directory.
    directory = os.path.join(os.getcwd(), directory)
    log = os.path.join(directory, "log")
    not_read = f"NOT READ {shell_quote(directory)}: "
    if os.path.lexists(os.path.join(directory, "held")) or not all(map(os.path.isfile, (log, os.path.join(directory, "cpid")))):
        return not_read + "no bg-run.sh run directory (one has the files log and cpid, and no held)", False
    status = exit_status(directory)
    batched = os.path.lexists(os.path.join(directory, runfacts.NAME))
    batch = record(directory, runfacts.NAME)
    if not batched or batch.get("kind") == "part":
        try:
            closing = _CLOSING.fullmatch(last_line(log))
        except OSError as exc:
            return not_read + f"its log could not be read ({exc.strerror})", False
        if closing:
            facts = merged_facts(closing, status, directory)
            if batched:
                facts.append(missing("that this check is the whole run", "a script in it asked for a slot too"))
            return "; ".join(facts), not any(fact.startswith(MISSING) for fact in facts)
    if batched:
        facts = batch_facts(directory, batch, status)
    else:
        facts = [missing(FACTS, f"the directory has no `{runfacts.NAME}` file, which a slot batch or a leg that is the run's own"
                                " command writes once it starts (one from before ludics#2275 does not)"), status]
    facts.append(f"run directory {span(directory)}")
    return "; ".join(facts), not any(fact.startswith(MISSING) for fact in facts)


def run(session: GhSession, args: list[str]) -> int:
    del session  # it asks GitHub nothing
    if not args or any(arg.startswith("-") or not arg for arg in args):
        die("run-evidence: usage: run-evidence <run dir>... (each a bg-run.sh run directory; it takes no option)")
    whole = True
    for directory in args:
        line, complete = evidence(directory)
        cli.say(f"- {line}")
        whole = whole and complete
    return 0 if whole else 1

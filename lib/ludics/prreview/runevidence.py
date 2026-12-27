"""``pr-review.sh run-evidence <run dir>...``: the evidence line a PR owes for each run, read from the
run's own directory (ludics#2275).

Why. A review asks of each run its command, its exit status, the full commit and that the tree was
clean at the start, and of the merged-tree check its head, base, exit status and run directory. Workers
copied these by hand, and one fact left out cost a review round. This prints one line for each
directory, to paste, and writes ``MISSING <fact>: <why>`` for each fact the directory does not hold. It
never fills one in from somewhere else (the checkout, git, GitHub), and it posts nothing.

THE DIRECTORIES IT READS -- the boundary, a closed list. A bg-run.sh run directory (its files ``log`` and
``cpid``, and no ``held``, which marks an ``execution hold --record``):

- of a merged-tree check: the log's last line is ``merge-build --recheck-only``'s own (THE CLOSING LINE);
- of any other run, a slot batch and a leg included: its exit status, ``rc``, is printed, and its command,
  commit, tree at start and box are missing, for the worker to supply.

Any other path is named as not read.

WHY A SLOT'S AND A LEG'S FACTS ARE MISSING. Their log has them, beside the command's own text and output, which
may quote any line of the wrapper's, and nothing marks which is which; nor does anything in the directory
tell whether one batch was the whole run. A fact read there could be another run's.

THE CLOSING LINE. ``merge-build --recheck-only`` ends its output with it once both revisions are resolved,
whatever the verdict (``MergedTree``, written by mergedry.py and read back here). The run directory it
names is the one whose ``log`` is the check's own stdout: ``BG_RUN_DIR`` alone may be inherited from
another run. A line that names another directory, or none, is not taken as this run's check. The line is
the check's alone: the run may have done other work before it, another check included, and the evidence says
so each time (``ALONE``). The base is the commit ``--base`` resolved to; the check fetches nothing.

Exit: 0 every fact found, whatever the runs' own verdicts; 1 a fact missing or a directory not read;
2 usage.
"""

import contextlib
import os
import re
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from ludics import cli
from ludics.prreview.core import GhSession, die, shell_quote

SHA = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
TAIL = 1 << 16  # bytes of a log's end, far over THE CLOSING LINE's length
MISSING = "MISSING "
FACTS = "command, commit, tree at start and box"
ALONE = "this states that check alone, not what else the run did"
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


def same_directory(written: str, directory: str) -> bool:
    if written == shell_quote(directory):
        return True
    with contextlib.suppress(OSError, ValueError):
        return os.path.samefile(shlex.split(written)[0], directory)
    return False


def merged_facts(closing: re.Match[str], status: str, directory: str) -> list[str]:
    facts = [plain(closing[0]), ALONE]
    if closing[5] is None or not same_directory(closing[5], directory):
        facts.append(missing(f"that this was the check of {shell_quote(directory)}", "the line names another run directory, or none"))
    if status != f"exit {closing[4]}":
        facts.append(f"the run's own {status}" if status.startswith("exit ") else status)
    return facts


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
    try:
        closing = _CLOSING.fullmatch(last_line(log))
    except OSError as exc:
        return not_read + f"its log could not be read ({exc.strerror})", False
    if closing:
        facts = merged_facts(closing, status, directory)
    else:
        facts = [missing(FACTS, "no file of the run directory states them, and the log cannot show which of its lines are"
                                " the wrapper's"), status, f"run directory {span(directory)}"]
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

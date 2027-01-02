"""``pr-review.sh run-evidence <run dir>...``: the evidence line a PR owes for each run, read from the
run's own directory (ludics#2275).

Why. A review asks of each run its command, its exit status, the full commit and that the tree was
clean at the start, and of the merged-tree check its head, base, exit status and run directory. Workers
copied these by hand, and one fact left out cost a review round. This prints one line for each
directory, or for each batch inside its run, to paste, and writes ``MISSING <fact>: <why>`` for each fact the
directory does not hold. It never fills one in from somewhere else (the checkout, git, GitHub), and it posts nothing.

SEPARATE FORM (ludics#2433). ``run-evidence --carry <tested> <current> [--base <ref>]`` reads only the local
Git history in the caller's checkout. Resolve the two heads and the base branch tip (default refs/remotes/origin/main)
once, then find each head's own merge base with that tip. Report both pairs and both endpoint diffs,
including both names of a rename and explicit empty lists. A missing commit, a revision lookup with
diagnostics (including ambiguous names), shallow history, no unique merge base or an unreadable diff
gives MISSING and exit 1 instead of a partial record. Use a clone with the history
of both heads and an up-to-date base ref. This reads no run, working tree changes or suite map and makes
no judgment about the run's inputs or whether its green counts.

THE DIRECTORIES IT READS -- the boundary, a closed list. A bg-run.sh run directory (its files ``log`` and
``cpid``, and no ``held``):

- whose whole run was one slot batch or one leg, as its files ``argv`` and ``batch`` show together
  (fleetworker/runfacts.py): every fact is read there, and the exit status in ``rc``. A leg's is the runner's,
  which its box reported, with ``rc`` beside it where they differ. The far side of a leg leaves no such
  directory: the one to give is on the box the leg was started from. A leg's ``--file`` is told by its text, and one
  over ``SCRIPT_MAX`` bytes, or no text, by its path, size and SHA-256, and by the run directory's copy of it. A file that a
  slot's command names as its script is told in that second way alone, never by its text (runfacts.py, A SLOT'S SCRIPT);
- of a merged-tree check: the log's last line is ``merge-build --recheck-only``'s or ``--plan-only``'s own (THE
  CLOSING LINE);
- of a CI wait: the log ends with ``checks``' own lines (THE CI WAIT);
- of any other run inside which slot batches ran (a script that takes a slot), as its file ``inner`` states them
  (runfacts.py, AN INNER BATCH): one line for each, every fact and the exit status its slot's own, with ``rc`` beside
  it where they differ. Each says that it is a batch inside the run (``INNER_ALONE``), for nothing shows that it was
  the whole. They follow the line of a merged-tree check or a CI wait that ends the log, and lines of ``inner`` that
  cannot be read are said there too;
- of any other run (one from an older launcher or wrapper, say): its exit status is
  printed, and its command, commit, tree at start and box are missing, for the worker to supply.

And an ``execution hold --record`` directory (fleetworker/holdrecord.py; its ``held`` says so), one hold's by its
claim. One from before ludics#2291 lacks its box.

And A PROJECT'S OWN RECORD (ludics#2402): any other directory, with neither ``held`` nor ``cpid``, that a test runner made
for one run and that holds these plain files:

- ``cmd``: the command, shown as the runner wrote it and never parsed: it may leave out the program;
- ``head``: the full commit, and ``dirty``: ``git status --porcelain``, empty for a clean tree, both as the run started;
- ``exit``: its status in decimal and a newline, which the runner writes last. That file alone says that the run is over: with
  none, or with anything else in it, the exit status is missing, whatever the other files say;
- ``box``, where the runner writes one: the box's name. The first three are what the form is known by.

No other file of it is read, and no project's code is run, so what only its runner knows (that a run died, say) is not
told. A runner that used a directory for a second run would have to remove ``exit`` first.

Any other path is named as not read. The run directory of the slot batch around a test runner has the facts.

ANOTHER TREE (ludics#2402). ``scripts/run-against-base.sh`` runs a suite in a tree of its own, so the commit of a batch, a
hold or a project's record that runs it is the worktree's alone, and the evidence says so. The commit that ran is told by the run
directory's files ``against.XXXXXX`` (``AGAINST``; ludics#2438), in one of which each run of the helper leaves its closing line as it
ends, whatever its status: one more line of evidence for each, after the others, in the order they ended. Each is a regular file with
that whole line and nothing else; a link of such a name is not read. The log has that line too, but a suite can print one like it, so it
is never read there; a suite's output reaches no file but the log, and the helper gives the suite no ``BG_RUN_DIR``, so one
that the suite runs itself adds nothing. Which of a run's several batches a line is of is not told. Where there is no such line, that commit
is missing: a helper from before the file, one on the far side of a leg, in a hold's or a project's record, refused before it made its
tree, or killed. Beside another's line, such a run is not noticed. A command that runs the helper is told by
its name, as a whole file name, in the command's words, and a slot's or a leg's record says
whether the text of its script has it (runfacts.py's ``own_tree``): a command that only reads that file is told of too. One started
from any other file is not seen, nor one in a script whose record is an older launcher's; its lines are read all the same.

THE LOG IS NO SOURCE of a slot's or a leg's facts: it has them beside the command's own text and output, which may
quote any line of the wrapper's, and nothing marks which is which.

THE CLOSING LINE. ``merge-build --recheck-only``, or ``--plan-only``, ends its output with it once both revisions are resolved,
whatever the verdict (``MergedTree``, written by mergedry.py and read back here). The run directory it
names is the one whose ``log`` is the check's own stdout: ``BG_RUN_DIR`` alone may be inherited from
another run. A line that names another directory, or none, is not taken as this run's check. The line is
the check's alone: the run may have done other work before it, another check included, and the evidence says
so each time (``ALONE``). The base is the commit ``--base`` resolved to; the check fetches nothing.

THE CI WAIT (ludics#2365). ``checks``, with ``--wait`` or without, leaves its facts in the log it writes to: one
line, ``checks: run=`` and a JSON object (``CiWait``, written by checks.py and read back here), above its trailer.
Read, a closed list, from the log's end up:

- the last line, the trailer ``checks: verdict=<v> [runners=<kinds>] branch=<agreement>``, shown as it stands: its
  kinds and agreement are the closed ones, and ``<v>`` is any lowercase word, so that a verdict checks.py gains is read;
- above it, at most one line ``checks: held: ...`` and above that at most one ``checks: --head: ...``, skipped;
- then ``checks: run={...}`` with the keys ``args`` (the words after ``pr-review.sh``), ``pr`` (``owner/name#n``),
  ``head`` (the commit judged, empty when none was), ``box``, ``exit`` and ``directory``. A key that is absent or
  no such value is a fact missing; an unknown key is ignored.

Not read: any other line, and a ``checks: run=`` anywhere else. One that names another run directory, or none, is
not taken as this run's, so nothing in it is shown; nor is one that starts before the log's last ``TAIL`` bytes (a
``--check`` of some 60 KB). The commit is the PR's head as GitHub served it, never a checkout's: a CI wait judges
no working tree, and the evidence says so (``NO_TREE``). The environment is not told
(``SHIP_PR_ADVISORY_CHECKS`` or ``REPO``, say), and what else the run did is not either (``ALONE``).

Exit: 0 every fact found, whatever the runs' own verdicts; 1 a fact missing or a directory not read;
2 usage.
"""

import contextlib
import json
import os
import re
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, NoReturn, cast

from ludics import cli, proc
from ludics.fleetworker import holdrecord, runfacts
from ludics.fleetworker.config import DEFAULT_HOSTNAME_MAP, detect_local_box, short_hostname
from ludics.fleetworker.farside import clear_git_repo_vars
from ludics.prreview.core import GhSession, die, parse_ref, shell_quote
from ludics.shellquote import shell_line

SHA = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
TAIL = 1 << 16  # bytes of a log's end, far over THE CLOSING LINE's length
MISSING = "MISSING "
FACTS = "command, commit, tree at start and box"
PROJECT_FILES = ("cmd", "head", "dirty")  # what A PROJECT'S OWN RECORD is known by
ALONE = "this states that check alone, not what else the run did"
INNER_ALONE = "not known to be the whole of it: what else the run did is not told"
NO_TREE = "a CI wait judges the head GitHub serves, not a checkout, so it has no tree at start"
NO_DIRECTORY = "no run directory (its output goes to no bg-run.sh log)"
_CLOSING = re.compile(
    rf"merge-build --(?:recheck|plan)-only: head {SHA}, base {SHA} \(.*\), exit (?P<exit>[0-9]+),"
    r" (?:run directory (?P<directory>.*)|no run directory .*)"
)
AGAINST = re.compile(r"against\.[A-Za-z0-9]{6}")
# run-against-base.sh's THE CLOSING LINE.
_AGAINST = re.compile(rf"run-against-base: ran: (?P<command>.+); on (?P<commit>commit {SHA} \(.+\)); working tree at "
                      rf"(?P<tree>HEAD (?:{SHA}|none)(?:, clean| with uncommitted changes|, its status unreadable)); (?P<exit>exit [0-9]+)\n")
CI_RUN = "checks: run="
_CI_TRAILER = re.compile(r"checks: (verdict=[a-z]+(?: runners=(?:no-runner|never-started|no-runner,never-started))?"
                         r" branch=(?:current|behind|unread))")
_CI_BETWEEN = ("checks: held: ", "checks: --head: ")  # from the trailer up, in this order


@dataclass(frozen=True)
class MergedTree:
    """A ``merge-build --recheck-only`` or ``--plan-only`` run's facts, and THE CLOSING LINE that states them."""

    head: str
    base: str
    named: str  # --base as given, ``shell_quote``d
    exit: int
    directory: str = ""
    mode: str = "--recheck-only"

    def line(self) -> str:
        where = f"run directory {shell_quote(self.directory)}" if self.directory else NO_DIRECTORY
        return (f"merge-build {self.mode}: head {self.head}, base {self.base} ({self.named}),"
                f" exit {self.exit}, {where}")


@dataclass(frozen=True)
class CiWait:
    """A ``checks`` run's facts, and the line that states them (THE CI WAIT)."""

    args: list[str]
    pr: str
    head: str
    box: str
    exit: int
    directory: str

    def line(self) -> str:
        return CI_RUN + json.dumps(asdict(self))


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


def this_box(env: Mapping[str, str]) -> str:
    """This box's fleet name, else its host's, as a slot and a hold record it."""
    box = env["FLEET_LOCAL_BOX"] if "FLEET_LOCAL_BOX" in env else detect_local_box(
        env.get("FLEET_HOSTNAME_MAP") or DEFAULT_HOSTNAME_MAP, short_hostname())
    return box or short_hostname()


def same_path(named: str, directory: str) -> bool:
    with contextlib.suppress(OSError, ValueError):
        return named == directory or os.path.samefile(named, directory)
    return False


def same_directory(written: str, directory: str) -> bool:
    if written == shell_quote(directory):
        return True
    with contextlib.suppress(ValueError):
        return same_path(shlex.split(written)[0], directory)
    return False


def merged_facts(closing: re.Match[str], status: str, directory: str) -> list[str]:
    facts = [plain(closing[0]), ALONE]
    if closing["directory"] is None or not same_directory(closing["directory"], directory):
        facts.append(missing(f"that this was the check of {shell_quote(directory)}", "the line names another run directory, or none"))
    if status != f"exit {closing['exit']}":
        facts.append(f"the run's own {status}" if status.startswith("exit ") else status)
    return facts


def ci_wait(lines: Sequence[str], directory: str) -> tuple[Mapping[str, Any], str] | None:
    """The facts of the CI wait whose lines end this log, and its trailer's words (THE CI WAIT)."""
    *above, last = lines
    trailer = _CI_TRAILER.fullmatch(last)
    for start in _CI_BETWEEN:
        if above and above[-1].startswith(start):
            above.pop()
    if trailer is None or not above or not above[-1].startswith(CI_RUN):
        return None
    try:
        read: object = json.loads(above[-1].removeprefix(CI_RUN))
    except (ValueError, RecursionError):
        return None
    if not isinstance(read, dict):
        return None
    facts = cast(dict[str, Any], read)
    named = facts.get("directory")
    return (facts, trailer[1]) if isinstance(named, str) and same_path(named, directory) else None


def ci_facts(wait: Mapping[str, Any], verdict: str, status: str) -> list[str]:
    args, pr, head, code = runfacts.strings(wait.get("args")), wait.get("pr"), wait.get("head"), wait.get("exit")
    ran = f"exit {code}" if type(code) is int and 0 <= code <= 255 else missing("the wait's exit status", "its line does not state it")
    facts = [span(shell_line(["pr-review.sh", *args])) if args else missing("command", "the wait's line does not state it"), ran, verdict,
             f"pull request {pr}" if isinstance(pr, str) and (ref := parse_ref(pr)) and ref.repo else
             missing("pull request", "the wait's line states no owner/name#number"),
             f"commit {head}, the head judged" if isinstance(head, str) and re.fullmatch(SHA, head) else
             missing("commit", "the wait judged no head"), NO_TREE, box_fact(wait.get("box")), ALONE]
    if status != ran:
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


def tree_facts(commit: object, tree: object, why: str) -> list[str]:
    """The commit and the tree's state, or that they are missing: ``why``."""
    if not isinstance(commit, str) or not re.fullmatch(SHA, commit) or not isinstance(tree, str):
        return [missing("commit and tree at start", why)]
    if tree == "clean":
        return [f"commit {commit}", "tree clean at start"]
    if tree.startswith("not clean: "):
        return [f"commit {commit}", f"tree NOT CLEAN at start ({plain(tree.removeprefix('not clean: '))})"]
    return [f"commit {commit}", missing("tree at start", "git could not read the whole worktree")]


def box_fact(box: object) -> str:
    return f"on {plain(box)}" if isinstance(box, str) and box else missing("box", "the record does not name it")


def script_facts(batch: Mapping[str, Any], directory: str) -> list[str]:
    """What a leg's ``--file`` held, or which file it or a slot's script was; ``directory`` is empty for an inner batch."""
    script, size, sha256 = batch.get("script"), batch.get("file_bytes"), batch.get("file_sha256")
    if not batch.get("file"):
        return []
    name = span(shell_line([str(batch["file"])]))
    leg = batch.get("kind") == "leg"
    it, name, which = ("{file}", f"--file {name}", f"{{file}} is --file {name}") if leg else (
        "the file it names", name, f"the command names the file {name}")
    if leg and isinstance(script, str):
        return [f"{which}, holding {span(shell_line([script]))}"]
    if type(size) is not int or not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        return [missing("what {file} ran", f"{name} is no text of at most {runfacts.SCRIPT_MAX} bytes") if leg else
                missing("the size and SHA-256 of the file it names", "the record does not state them")]
    which = f"{which}, {size} bytes, SHA-256 {sha256}"
    if not directory:
        return [f"{which}, of which the run directory keeps no copy"]
    if runfacts.kept_script(directory, sha256):
        return [f"{which}, kept as `{runfacts.SCRIPT}` in the run directory"]
    return [which, missing(f"the contents of {it}", f"the run directory's `{runfacts.SCRIPT}` is not that file, or there is none")]


def another_tree(words: Sequence[str], own_tree: object = None, told: bool = False) -> list[str]:
    """That the commit told is not the one that ran, of a command that runs a suite elsewhere (ANOTHER TREE).
    ``told``: lines of ``AGAINST`` follow."""
    if own_tree is not True and not any(map(runfacts.OWN_TREE.search, words)):
        return []
    if told:
        return ["that commit is only the worktree's: each run-against-base.sh that made its tree and was not killed has a line below"]
    return [missing("the commit run-against-base.sh ran on", "it runs a suite in a tree of its own, whose base its lines"
                                                             " in the log name; the commit of this line is only the worktree's")]


def against_lines(directory: str, where: str) -> tuple[list[tuple[str, bool]], int]:
    """A line for each run of run-against-base.sh that ``AGAINST`` states and one for what of it cannot be read, and how
    many files of that name there are."""
    try:
        paths = [os.path.join(directory, name) for name in os.listdir(directory) if AGAINST.fullmatch(name)]
        # The helper makes no link, so one there leads to another run's line, or to the log.
        files = sorted((os.stat(path).st_mtime_ns, path) for path in paths if os.path.isfile(path) and not os.path.islink(path))
    except OSError as exc:
        return [joined([missing("whether run-against-base.sh ran", f"the run directory's files cannot be listed ({exc.strerror})"), where])], 0
    read = [found for _, path in files if (found := _AGAINST.fullmatch(text_of(directory, os.path.basename(path)) or ""))]
    told = [joined([span(found["command"]), found["exit"], plain(found["commit"]),
                    missing("the working tree its suite came from", found["tree"]) if re.search("HEAD none|unreadable$", found["tree"]) else
                    f"working tree at {found['tree']}", "as run-against-base.sh recorded its own run", where]) for found in read]
    if unread := len(files) - len(read):
        told.append(joined([missing("a run of run-against-base.sh", f"{unread} of the run directory's files `against.*` cannot be read"), where]))
    return told, len(files)


def commit_facts(batch: Mapping[str, Any], why: str, told: bool) -> list[str]:
    return [*tree_facts(batch.get("commit"), batch.get("tree"), why), *another_tree(batch["command"], batch.get("own_tree"), told)]


def inner_line(batch: Mapping[str, Any], which: str, status: str, where: str, told: bool) -> tuple[str, bool]:
    """One batch inside a run (runfacts.py, AN INNER BATCH)."""
    code = batch.get("exit")
    ran = f"exit {code}" if type(code) is int and 0 <= code <= 255 else missing(
        "the batch's exit status", "its slot recorded no end, so it still ran or was killed")
    facts = [span(shell_line(batch["command"])), *script_facts(batch, ""), f"a slot batch inside this run, {which}, {INNER_ALONE}", ran,
             *commit_facts(batch, str(batch.get("untold")), told), box_fact(batch.get("box"))]
    if status != ran:
        facts.append(f"the run's own {status}" if status.startswith("exit ") else status)
    return joined([*facts, where])


def inner_lines(directory: str, status: str, where: str, told: bool) -> tuple[list[tuple[str, bool]], int]:
    """The lines of a run's inner batches and of what of them cannot be read, and how many batches they tell."""
    batches, unread = runfacts.inner_batches(directory)
    lines = [inner_line(batch, f"{n} of the {len(batches)} it recorded", status, where, told) for n, batch in enumerate(batches, 1)]
    if unread:
        lines.append(joined([missing(f"{'another' if batches else 'a'} slot batch's facts", f"{unread} line(s) of the run directory's `{runfacts.INNER}`"
                                     " cannot be read"), where]))
    return lines, len(batches)


def batch_facts(batch: Mapping[str, Any], status: str, directory: str, told: bool) -> list[str]:
    """What the slot batch or the leg that was the whole run left (runfacts.py)."""
    facts = [span(shell_line(batch["command"])), *script_facts(batch, directory)]
    if batch["kind"] == "slot":
        return [*facts, status, *commit_facts(batch, str(batch.get("untold")), told), box_fact(batch.get("box"))]
    code = batch.get("exit")
    ran = f"exit {code}" if type(code) is int and 0 <= code <= 255 else missing("the runner's exit status", "not in the leg's report")
    facts.append(ran)
    if status != ran:
        facts.append(f"the leg's own {status}" if status.startswith("exit ") else status)
    if control := batch.get("control"):
        facts.append(f"--control {span(shell_line([str(control)]))} asked for: the log says whether it ran, and its verdict")
    return [*facts, *commit_facts(batch, "not in the leg's report", told), box_fact(batch.get("box"))]


def text_of(directory: str, name: str) -> str | None:
    path = os.path.join(directory, name)
    if os.path.isfile(path):
        # newline="": a carriage return in a hold's command is the command's.
        with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace", newline="") as handle:
            return handle.read()
    return None


def record_tree(directory: str, why: str) -> list[str]:
    """The commit and the tree's state of a record with the files ``head`` and ``dirty``."""
    dirty = text_of(directory, "dirty")
    # Git ends each path with a newline; it may leave another line separator in one as it is.
    paths = [line[3:] for line in (dirty or "").split("\n")[:-1]]
    tree = None if dirty is None else "clean" if not dirty else (
        f"not clean: {len(paths)} uncommitted path(s): {', '.join(paths[:3])}{', ...' if len(paths) > 3 else ''}")
    return tree_facts((text_of(directory, "head") or "").strip(), tree, why)


def project_facts(directory: str) -> list[str]:
    """A PROJECT'S OWN RECORD's."""
    command, code = (text_of(directory, "cmd") or "").strip(), text_of(directory, "exit") or ""
    return [f"{span(command)}, as its test runner recorded it" if command else missing("command", "no readable cmd"),
            f"exit {code.strip()}" if re.fullmatch(r"[0-9]+\n", code) else
            missing("exit status", "no `exit` with a status, which the runner writes last: the run is not over, or died"),
            *record_tree(directory, "no readable head and dirty"), *another_tree([command]),
            box_fact((text_of(directory, "box") or "").strip())]


def hold_facts(directory: str) -> list[str]:
    """An ``execution hold --record`` directory's (holdrecord.py)."""
    try:
        command = shlex.split(text_of(directory, "cmd") or "")
    except ValueError:
        command = []
    code, how = (text_of(directory, "exit") or "").strip(), (text_of(directory, "outcome") or "").strip()
    if not re.fullmatch(r"[0-9]+", code):
        status = missing("exit status", "no readable exit: the hold has not finished, or could not say that it had")
    else:
        status = f"exit {code}" if how == "exited" else f"exit {code} ({plain(how) or 'how it ended is not recorded'})"
    return [span(shell_line(command)) if command else missing("command", "no readable cmd"), status,
            *record_tree(directory, "the hold recorded no launch source"), *another_tree(command),
            box_fact((text_of(directory, "box") or "").strip())]


def last_lines(path: str) -> list[str]:
    """The lines at the log's end, trailing blank ones left out; never empty."""
    with open(path, "rb") as handle:
        handle.seek(max(0, os.fstat(handle.fileno()).st_size - TAIL))
        return handle.read().decode("utf-8", "replace").rstrip().split("\n")


def evidence(directory: str) -> tuple[str, bool]:
    """The directory's line, or one for each batch inside its run, those of ``AGAINST``, and whether they hold every fact."""
    # As given: collapsing a `..` that follows a symlink would name another run's directory.
    directory = os.path.join(os.getcwd(), directory)
    log = os.path.join(directory, "log")
    not_read = f"NOT READ {shell_quote(directory)}: "
    where = f"run directory {span(directory)}"
    if text_of(directory, "held") == holdrecord.KIND + "\n":
        return joined([*hold_facts(directory), where])
    if not any(os.path.lexists(os.path.join(directory, name)) for name in ("held", "cpid")) and all(
            os.path.isfile(os.path.join(directory, name)) for name in PROJECT_FILES):
        return joined([*project_facts(directory), where])
    if os.path.lexists(os.path.join(directory, "held")) or not all(map(os.path.isfile, (log, os.path.join(directory, "cpid")))):
        return not_read + ("no bg-run.sh run directory (one has the files log and cpid, and no held), no `execution hold"
                           f" --record` one, and no test runner's own record with the files {', '.join(PROJECT_FILES)} and exit;"
                           " for another record, give the run directory of the batch that ran it"), False
    status = exit_status(directory)
    try:
        ending = last_lines(log)
    except OSError as exc:
        return not_read + f"its log could not be read ({exc.strerror})", False
    batch = runfacts.whole_run(directory)
    closing, wait = _CLOSING.fullmatch(ending[-1]), ci_wait(ending, directory)
    facts = merged_facts(closing, status, directory) if closing else ci_facts(*wait, status) if wait else []
    against, told = against_lines(directory, where)
    inner, batches = list[tuple[str, bool]](), 0
    if batch is not None:
        facts += [*batch_facts(batch, status, directory, told > 0), where]
    else:
        inner, batches = inner_lines(directory, status, where, told > 0)
        if wait:
            facts.append(where)
    if not facts and not batches:
        facts = [missing(FACTS, "no files of the run directory show that one slot batch or one leg was the whole run,"
                                " and the log cannot show which of its lines are the wrapper's; a command run as `fleet-worker.sh"
                                " execution slot --own-checkout <dir> -- <command>` leaves them"), status, where]
    lines = [*([joined(facts)] if facts else []), *inner, *against]
    return "\n".join(line for line, _ in lines), all(whole for _, whole in lines)


def joined(facts: list[str]) -> tuple[str, bool]:
    return "; ".join(facts), not any(fact.startswith(MISSING) for fact in facts)


def carry(tested: str, current: str, base: str) -> None:
    # Read this clone's history without replacement refs or the caller's graft and shallow files.
    # Deny transports too, for Git versions that ignore GIT_NO_LAZY_FETCH in a partial clone.
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
    clear_git_repo_vars(env)
    env.pop("GIT_SHALLOW_FILE", None)
    env.pop("GIT_GRAFT_FILE", None)

    def refuse(fact: str, why: str, done: proc.Completed) -> NoReturn:
        reason = done.stderr.partition("\n")[0]
        cli.exit_with(1, missing(fact, f"{why} ({reason})" if reason else why))

    def commit(label: str, ref: str) -> str:
        # Git can pick a tag over a branch and still exit 0. Require a quiet resolution even in
        # a checkout that normally suppresses ambiguity warnings.
        done = proc.run_tool("git", ["-c", "core.warnAmbiguousRefs=true", "rev-parse", "--verify", "--end-of-options",
                                     ref + "^{commit}"], env=env, timeout=30)
        sha = done.stdout.strip()
        if done.rc or not re.fullmatch(SHA, sha):
            refuse(label, f"cannot resolve {shell_line([ref])} to a commit in this clone", done)
        if done.stderr:
            refuse(label, f"git warned resolving {shell_line([ref])}, use a full ref or SHA if ambiguous", done)
        return sha

    def merge_base(head: str) -> str:
        done = proc.run_tool("git", ["merge-base", "--all", tip, head], env=env, timeout=30)
        sha = done.stdout.strip()
        if done.rc or not re.fullmatch(SHA, sha):
            refuse("merge base", f"cannot establish a unique merge base of {head} and {tip} in this clone", done)
        return sha

    def paths(old: str, new: str) -> str:
        done = proc.run_tool("git", ["diff", "--name-only", "-z", "--no-renames", "--no-relative", "--no-ext-diff",
                                    "--no-textconv", "--ignore-submodules=none", old, new, "--"], env=env, timeout=30)
        *names, tail = done.stdout.split("\0")
        if done.rc or tail or "" in names:
            refuse("path list", f"cannot read git diff --name-only --no-renames {old} {new}", done)
        return ", ".join(span(shell_line([name])) for name in names) or "(empty)"

    ran, now = commit("tested head", tested), commit("current head", current)
    tip = commit("base branch tip", base)
    # A shallow boundary can hide a closer common ancestor even when merge-base succeeds.
    depth = proc.run_tool("git", ["rev-parse", "--is-shallow-repository"], env=env, timeout=30)
    if depth.rc or depth.stdout.strip() != "false":
        refuse("merge bases", "use a non-shallow clone with both heads and the base history", depth)
    old, new = merge_base(ran), merge_base(now)
    # Both diffs must be readable before either list goes into a PR.
    heads, bases = paths(ran, now), paths(old, new)
    cli.say(f"- Tested head {ran}, current head {now}. `git diff --name-only --no-renames` path list: {heads}")
    cli.say(f"- Old base {old}, new base {new} (merge bases with {span(shell_line([base]))} at {tip}). "
            f"`git diff --name-only --no-renames` path list: {bases}")


def run(session: GhSession, args: list[str]) -> int:
    del session  # it asks GitHub nothing
    if args and args[0] == "--carry":
        if len(args) == 3 or (len(args) == 5 and args[3] == "--base"):
            base = args[4] if len(args) == 5 else "refs/remotes/origin/main"
            if all(ref and not ref.startswith("-") for ref in (args[1], args[2], base)):
                carry(args[1], args[2], base)
                return 0
        die("run-evidence: usage: run-evidence --carry <tested> <current> [--base <ref>]")
    if not args or any(arg.startswith("-") or not arg for arg in args):
        die("run-evidence: usage: run-evidence <run dir>... or run-evidence --carry <tested> <current> [--base <ref>]")
    whole = True
    for directory in args:
        lines, complete = evidence(directory)
        for line in lines.split("\n"):
            cli.say(f"- {line}")
        whole = whole and complete
    return 0 if whole else 1

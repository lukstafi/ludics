"""``pr-review.sh run-evidence <run dir>...``: the evidence line a PR owes for each run, read from the
run's own directory (ludics#2275).

Why. A review asks of each run its command, its exit status, the full commit and that the tree was
clean at the start, and of the merged-tree check its head, base, exit status and run directory. The
logs hold these, but workers copied them by hand, and one fact left out cost a review round. This
prints one line for each directory, to paste, and writes ``MISSING <fact>: <why>`` for each fact the
directory does not hold. It never fills one in from somewhere else (the checkout, git, GitHub), and
it posts nothing.

THE DIRECTORIES IT READS -- the boundary, a closed list. A bg-run.sh run directory (its header's
layout: ``log`` and ``rc``, regular files) of one of three kinds:

- a merged-tree check: the log's last line that is not blank is ``merge-build --recheck-only``'s own (THE
  CLOSING LINE), and its first is no slot's or leg's; or the log opens with a ``merge-build`` dry
  run's first line, and the closing line is then what is missing (an older log, one cut short, or a
  dry run of another kind);
- a leg's: the log opens with an ``EXECUTION LEG`` line;
- a slot batch's: the log opens with an ``EXECUTION SLOT`` line.

"Opens" passes over bg-run.sh's own ``bg-run:`` lines. Any other directory is named as not read: an
``execution hold --record`` or test-runner record, a run under no slot (a watch, a merge), a path
that is no directory. A slot batch that runs a merge build or a leg inside itself is read as the
slot batch it is.

WHERE EACH FACT IS READ. Only in the lines a wrapper writes before the command starts, or a leg after
it ended, since a suite's own output may quote any of them:

- the exit status: ``rc``; for a leg the runner's own, from the ``runner exit <n> at <sha>`` among the
  leg's closing lines, those after the runner's last output, with the leg's beside it where the two differ;
- the command: the slot's ``held for:`` line, which joins the words with blanks and does not quote
  them, so ``sh -c 'a b'`` reads ``sh -c a b``. A command of several lines ends where the sleep guard's
  line, which repeats the slot, begins. A leg's runner follows ``leg-run main`` and its three words in the
  nested slot's line, and is taken only where the leg's own ``held for:`` ends in it; a measurement leg has
  no such line (its hold repeats the command cut short), so its command is ``MISSING``. A
  ``{file}`` a leg shipped is written as that word, and its text is a fact the log does not hold;
- the commit and the tree at the start: treestate.py's ``tree at start`` line, directly after the slot's
  own lines (a batch without ``--own-checkout`` has none, and one whose first output line is exactly that
  form, naming its own box, is misread); a leg's ``observed_sha`` line.

A log over ``HEAD`` + ``TAIL`` bytes is read at its two ends only, where all of these lines are.

What it does not read: the tree at the end, a leg's ``--control`` verdict, and what a script named as the
command ran.

THE CLOSING LINE. ``merge-build --recheck-only`` ends its output with it once both revisions are resolved,
whatever the verdict (``MergedTree``, written by mergedry.py and read back here). The run directory it
names is the one whose ``log`` is the check's own stdout: ``BG_RUN_DIR`` alone may be inherited from
another run. The base is the commit ``--base`` resolved to; the check fetches nothing.

Exit: 0 every fact found, whatever the runs' own verdicts; 1 a fact missing or a directory not read;
2 usage.
"""

import contextlib
import os
import re
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ludics import cli
from ludics.fleetworker.registry import one_line
from ludics.prreview.core import GhSession, die

SHA = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
HEAD, TAIL = 4 << 20, 1 << 20
MISSING = "MISSING "
NO_DIRECTORY = "no run directory (its output goes to no bg-run.sh log)"
_CLOSING = re.compile(
    rf"merge-build --recheck-only: head ({SHA}), base ({SHA}) \((.*)\), exit ([0-9]+), (?:run directory .*|no run directory .*)"
)
_DRY_RUN = re.compile(rf"merge build \S+ into .* \(dry run\): base (.*) = ({SHA}), head .* = ({SHA}), merge base ")
_HELD = re.compile(
    r"EXECUTION SLOT (\S+): (slot \d+ of \d+(?:, GPU token \d+ of \d+)?(?:, the short-batch lane)?),? held for: (.*)"
)
_OBSERVED = re.compile(rf"EXECUTION LEG (\S+): .* for request \S+(?:, worktree (clean|UNREAD \(.*\)))?; observed_sha=({SHA})")
_LEG_RUN = re.compile(r'    shift 4; exec "\$@" leg-run main \S+ \S* \S* (.*)')
_SHIPPED = re.compile(r"EXECUTION LEG \S+: --file shipped as (.*), the runner's \{file\}")


@dataclass(frozen=True)
class MergedTree:
    """A ``merge-build --recheck-only`` run's facts, and THE CLOSING LINE that states them."""

    head: str
    base: str
    named: str  # --base as given, ``quoted``
    exit: int
    directory: str = ""

    def line(self) -> str:
        where = f"run directory {quoted(self.directory)}" if self.directory else NO_DIRECTORY
        return (f"merge-build --recheck-only: head {self.head}, base {self.base} ({self.named}),"
                f" exit {self.exit}, {where}")


@dataclass(frozen=True)
class Held:
    """What a slot said of the batch it took, and the index of the first line after its own."""

    box: str
    command: str  # empty: the log does not say where it ends
    after: int


def quoted(text: str) -> str:
    return shlex.quote(one_line(text))


def span(text: str) -> str:
    """``text`` as one Markdown code span, whatever backticks it holds."""
    text = one_line(text)
    fence = "`" * (max(map(len, re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def missing(fact: str, why: str) -> str:
    return f"{MISSING}{fact}: {one_line(why)}"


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


def held_for(lines: Sequence[str]) -> Held | None:
    """The first ``held for:`` line, which precedes everything the batch prints."""
    for at, line in enumerate(lines):
        if found := _HELD.fullmatch(line):
            break
    else:
        return None
    box, slot, first = found.groups()
    warning = f"EXECUTION SLOT WARNING {box}: "
    guard = f"EXECUTION HOLD {box}: "
    end = at + 1
    # The next line a wrapper writes: the slot's warning, its guard or its tree line, or a leg's first.
    if not "".join(lines[end : end + 1]).startswith((warning, guard, f"EXECUTION SLOT {box}: tree ", f"EXECUTION LEG {box}: ")):
        # Several lines, or nothing to say it is one. The guard's line repeats the slot and the command's start.
        repeats = f" held for: {box} {slot}: {first}"[:120]
        end = next((i for i in range(end, len(lines)) if lines[i].startswith(guard) and repeats in lines[i]), -1)
        if end < 0:
            return Held(box, "", at + 1)
    words = [first, *lines[at + 1 : end]]
    while words[1:] and words[-1].startswith(warning):
        words.pop()
    after = end
    while after < len(lines) and lines[after].startswith((warning, guard)):
        after += 1
    # The guard's line repeats a command of several lines too, up to where it cuts it.
    for word in words[1:]:
        if after < len(lines) and (lines[after] == word or
                                   (lines[after].endswith("...") and word.startswith(lines[after][:-3]))):
            after += 1
        else:
            break
    return Held(box, "\n".join(words), after)


def tree_at_start(lines: Sequence[str], held: Held) -> list[str]:
    """The commit and the tree a slot batch started on, or what its log says instead."""
    said = lines[held.after] if held.after < len(lines) else ""
    own = f"EXECUTION SLOT {held.box}: tree "
    if said.startswith(own + "not recorded: "):
        return [missing("commit and tree at start", said.removeprefix(own))]
    if not said.startswith(own + "at start: "):
        return [missing("commit and tree at start", "no `tree at start` line follows the slot's own (a batch without --own-checkout has none)")]
    found = re.search(rf" at ({SHA}), (clean|not clean: .*)$", said)
    if found is None:
        return [missing("commit and tree at start", said.removeprefix(own))]
    commit, state = found.groups()
    return [f"commit {commit}", "tree clean at start" if state == "clean" else f"tree NOT CLEAN at start ({state.removeprefix('not clean: ')})"]


def slot_facts(lines: Sequence[str], status: str) -> tuple[str, list[str]]:
    held = held_for(lines)
    if held is None:
        why = f"no `held for:` line, so the batch never started; the log ends: {lines[-1]}"
        return "", [missing("command, commit and tree at start", why), status]
    facts = [status, *tree_at_start(lines, held), f"on {held.box}"]
    if not held.command:
        facts.insert(0, missing("command", "the log does not show where it ends"))
    return held.command, facts


def runner_exit(lines: Sequence[str], box: str, commit: str) -> str:
    """The leg's verdict on its runner, among the lines it closes with; empty when it gives none."""
    leg = f"EXECUTION LEG {box}: "
    for line in reversed(lines):
        if line.startswith("execution-leg: exit: "):
            continue
        # The runner may have ended on a quoted leg's lines, so the leg's last word is the one that counts.
        if not line.startswith(leg) or line.startswith(leg + "no runner status recorded"):
            return ""
        if found := re.fullmatch(rf"runner exit ([0-9]+) at {commit}", line.removeprefix(leg)):
            return f"exit {found[1]}"
    return ""


def leg_facts(lines: Sequence[str], status: str) -> tuple[str, list[str]]:
    observed = next((found for line in lines if (found := _OBSERVED.fullmatch(line))), None)
    if observed is None:
        why = f"no `observed_sha` line, so the runner never started; the log ends: {lines[-1]}"
        return "", [missing("command, commit and tree at start", why), status]
    box, tree, commit = observed.groups()
    runner = runner_exit(lines, box, commit)
    facts = [runner or missing("the runner's exit status", "the leg's log has no `runner exit` line")]
    if status != runner:
        facts.append(f"the leg's own {status}" if status.startswith("exit ") else status)
    facts.append(f"commit {commit}")
    facts.append("tree clean at start" if tree == "clean" else
                 missing("tree at start", tree or "the leg's `observed_sha` line does not say"))
    facts.append(f"on {box}")
    held = held_for(lines)
    first = next((found[1] for line in lines if (found := _LEG_RUN.fullmatch(line))), "")
    opening, newline, rest = held.command.partition("\n") if held else ("", "", "")
    if not first or not opening.endswith(" " + first):
        return "", [missing("command", "the leg's log does not show the whole of it"), *facts]
    command = first + newline + rest
    shipped = next((found[1] for line in lines if (found := _SHIPPED.fullmatch(line))), "")
    if shipped:
        command = command.replace(shipped, "{file}")
        facts.append(missing("what {file} ran", "the log does not hold the text of the leg's --file"))
    return command, facts


def merged_facts(lines: Sequence[str], status: str, directory: str) -> list[str]:
    if closing := _CLOSING.fullmatch(lines[-1]):
        head, base, named, code = closing.groups()
        facts = [MergedTree(head, base, named, int(code), directory).line()]
        if status != f"exit {code}":
            facts.append(f"the run's own {status}" if status.startswith("exit ") else status)
        return facts
    opened = _DRY_RUN.match(lines[0])
    assert opened is not None, "evidence() read the first line as a dry run's"
    named, base, head = opened.groups()
    why = ("the log does not end with the line that check closes with (it was cut short, is older than the line, or is"
           " another dry run)")
    return [f"merge-build: head {head}, base {base} ({quoted(named)})", status, f"run directory {quoted(directory)}",
            missing("that this was the --recheck-only check", why)]


def exit_status(directory: str) -> str:
    path = os.path.join(directory, "rc")
    said = ""
    if os.path.isfile(path):
        with contextlib.suppress(OSError), open(path, encoding="ascii", errors="replace") as handle:
            said = handle.read().strip()
    if re.fullmatch(r"[0-9]+", said):
        return f"exit {said}"
    return missing("exit status", "no readable rc: the run has not finished, died or was stopped"
                                  " (`bg-run.sh wait <dir> --within 0` says which)")


def read_log(path: str) -> list[str]:
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        data = handle.read(HEAD + TAIL)
        if size > HEAD + TAIL:
            handle.seek(size - TAIL)
            # A line cut at either edge is no line of a wrapper's.
            data = data[:HEAD].rpartition(b"\n")[0] + b"\n" + handle.read(TAIL).partition(b"\n")[2]
    return data.decode("utf-8", "replace").rstrip().split("\n")


def evidence(directory: str) -> tuple[str, bool]:
    """The directory's line, and whether it holds every fact."""
    directory = os.path.abspath(directory)
    log = os.path.join(directory, "log")
    not_read = f"NOT READ {quoted(directory)}: "
    if not os.path.isfile(log):
        return not_read + "no bg-run.sh run directory (it has no log file)", False
    try:
        lines = read_log(log)
    except OSError as exc:
        return not_read + f"its log could not be read ({exc.strerror})", False
    while len(lines) > 1 and lines[0].startswith("bg-run: "):
        lines.pop(0)
    status = exit_status(directory)
    if lines[0].startswith("EXECUTION SLOT "):
        command, facts = slot_facts(lines, status)
    elif lines[0].startswith("EXECUTION LEG "):
        command, facts = leg_facts(lines, status)
    elif _CLOSING.fullmatch(lines[-1]) or _DRY_RUN.match(lines[0]):
        facts = merged_facts(lines, status, directory)
        return "; ".join(facts), not any(fact.startswith(MISSING) for fact in facts)
    else:
        return not_read + "its log is no slot batch's, leg's or merge-build --recheck-only's, the kinds this reads", False
    line = "; ".join([*([span(command)] if command else []), *facts, f"run directory {span(directory)}"])
    return line, not any(fact.startswith(MISSING) for fact in facts)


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

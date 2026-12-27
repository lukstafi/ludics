"""``pr-review.sh run-evidence <run dir>...``: the evidence line a PR owes for each run, read from the
run's own directory (ludics#2275).

Why. A review asks of each run its command, its exit status, the full commit and that the tree was
clean at the start, and of the merged-tree check its head, base, exit status and run directory. The
logs hold these, but workers copied them by hand, and one fact left out cost a review round. This
prints one line for each directory, to paste, and writes ``MISSING <fact>: <why>`` for each fact the
directory does not hold. It never fills one in from somewhere else (the checkout, git, GitHub), and
it posts nothing.

THE DIRECTORIES IT READS -- the boundary, a closed list. A bg-run.sh run directory (``log``, ``cpid`` and
``rc``, its header's layout, and no ``held``, which marks an ``execution hold --record``) of one of
three kinds:

- a slot batch's: the log opens with an ``EXECUTION SLOT`` line;
- a leg's: the log opens with an ``EXECUTION LEG`` line;
- a merged-tree check: the log's last line that is not blank is ``merge-build --recheck-only``'s own (THE
  CLOSING LINE); or the log opens with a ``merge-build`` dry run's first line, and the closing line is
  then what is missing (an older log, one cut short, or a dry run of another kind).

"Opens" passes over bg-run.sh's own ``bg-run:`` lines. Any other directory is named as not read: a hold's
or a test runner's record, a run under no slot (a watch, a merge), a path that is no directory. A slot
batch that runs a merge build or a leg inside itself is read as the slot batch it is.

WHERE EACH FACT IS READ. In the lines a wrapper writes around the command, never the command's own: its
text and its output may quote any of them, so a fact two lines could give, and disagree on, is missing.

- a slot batch's: the first line that starts the batch, then the lines the slot writes at once after it
  (the pipeline warning, the sleep guard's, treestate.py's ``tree at start``). The command is on the
  ``held for:`` line, its words joined with blanks and not quoted, so ``sh -c 'a b'`` reads ``sh -c a b``. A
  command of several lines is missing, with its tree, since nothing marks its end; so is a batch with
  another such line of its own box and slot further on, and one nested in a slot or a measurement.
  A batch without ``--own-checkout`` has no tree line;
- a leg's: its closing lines come first, those after the runner's last output, up to the ``execution-leg:
  exit:`` that ``rc`` repeats. Their ``runner exit <n> at <sha>`` gives the runner's status and the commit. The
  tree and the command are read at the ``observed_sha`` line of that box, commit and ``request`` (the
  directory's own file): the leg's ``held for:`` directly before it must end in the words the nested slot's
  text directly after it gives the runner. A measurement leg's hold repeats the command cut short, so
  its command is missing. A ``{file}`` the leg shipped is written as that word, and its text is missing;
- the exit status: ``rc``, beside the runner's own for a leg where the two differ.

A log over ``HEAD`` + ``TAIL`` bytes is read at its two ends only, where all of these lines are.

What it cannot tell: a slot batch's log names no run directory, so a run that only prints an earlier
batch's whole log reads as that batch; and in a batch without ``--own-checkout``, a first output line of
exactly the tree line's form, naming its own box, reads as the slot's. What it does not read: the tree
at the end, a leg's ``--control`` verdict, and what a script named as the command ran.

THE CLOSING LINE. ``merge-build --recheck-only`` ends its output with it once both revisions are resolved,
whatever the verdict (``MergedTree``, written by mergedry.py and read back here). The run directory it
names is the one whose ``log`` is the check's own stdout: ``BG_RUN_DIR`` alone may be inherited from
another run. A line that names another directory, or none, is not taken as this run's check. The base is the commit ``--base`` resolved to; the check fetches nothing.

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
from ludics.prreview.core import GhSession, die, shell_quote

SHA = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
HEAD, TAIL = 4 << 20, 1 << 20
MISSING = "MISSING "
NO_DIRECTORY = "no run directory (its output goes to no bg-run.sh log)"
_CLOSING = re.compile(
    rf"merge-build --recheck-only: head ({SHA}), base ({SHA}) \((.*)\), exit ([0-9]+), (?:run directory (.*)|no run directory .*)"
)
_DRY_RUN = re.compile(rf"merge build \S+ into .* \(dry run\): base (.*) = ({SHA}), head .* = ({SHA}), merge base ")
_HELD = re.compile(
    r"EXECUTION SLOT (\S+): (slot \d+ of \d+(?:, GPU token \d+ of \d+)?(?:, the short-batch lane)?),? held for: (.*)"
)
_NESTED = re.compile(r"EXECUTION SLOT \S+: inside .*")
_OBSERVED = re.compile(rf"EXECUTION LEG (\S+): .* for request (\S+?)(?:, worktree (clean|UNREAD \(.*\)))?; observed_sha=({SHA})")
_LEG_RUN = re.compile(r'    shift 4; exec "\$@" leg-run main \S+ \S* \S* (.*)')
_SHIPPED = re.compile(r"EXECUTION LEG \S+: --file shipped as (.*), the runner's \{file\}")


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


def slot_lines(lines: Sequence[str], at: int, box: str, slot: str) -> list[int]:
    """Where the slot's own lines stand after its ``held for:`` line at ``at``: the pipeline warning, the
    guard's and the tree's, each at most once and in that order, with nothing between."""
    found: list[int] = []
    for form in (f"EXECUTION SLOT WARNING {box}: ", f"EXECUTION HOLD {box}: ", f"EXECUTION SLOT {box}: tree "):
        after = at + 1 + len(found)
        if after < len(lines) and lines[after].startswith(form):
            found.append(after)
    return found


def slot_facts(lines: Sequence[str], status: str) -> tuple[str, list[str]]:
    every = "command, commit and tree at start"
    at = next((i for i, line in enumerate(lines) if _HELD.fullmatch(line) or _NESTED.fullmatch(line)), -1)
    if at < 0:
        return "", [missing(every, f"no `held for:` line, so the batch never started; the log ends: {lines[-1]}"), status]
    held = _HELD.fullmatch(lines[at])
    if held is None:
        return "", [missing(every, "the batch ran inside another's slot or a measurement, whose log has them"), status]
    box, slot, command = held.groups()
    tree = f"EXECUTION SLOT {box}: tree "
    own = slot_lines(lines, at, box, slot)
    if not own:
        return "", [missing(every, "no line of the slot's follows the command, so the log does not show where it ends"
                                   " (one of several lines: run it as a script file)"), status, f"on {box}"]
    guard, repeats = f"EXECUTION HOLD {box}: ", f" held for: {box} {slot}: "
    if any(line.startswith((tree + "at start: ", tree + "not recorded: ")) or line.startswith(guard) and repeats in line
           for line in lines[own[-1] + 1 :]):
        return "", [missing(every, "a later line has the form of the slot's own, so the log does not show which is"), status, f"on {box}"]
    said = lines[own[-1]]
    found = re.search(rf" at ({SHA}), (clean|not clean: .*)$", said) if said.startswith(tree + "at start: ") else None
    if found is not None:
        state = "clean at start" if found[2] == "clean" else f"NOT CLEAN at start ({plain(found[2].removeprefix('not clean: '))})"
        return command, [status, f"commit {found[1]}", f"tree {state}", f"on {box}"]
    why = said.removeprefix(tree) if said.startswith(tree) else "the log has no `tree at start` line (a batch without --own-checkout has none)"
    return command, [status, missing("commit and tree at start", why), f"on {box}"]


def runner_exit(lines: Sequence[str], status: str) -> tuple[str, str, str] | None:
    """The box, the status and the commit of the leg's verdict on its runner, among the lines it closes
    with; None when it gives none."""
    if status != f"exit {lines[-1].removeprefix('execution-leg: exit: ')}":
        return None
    for line in reversed(lines[:-1]):
        # The runner may have ended on a quoted leg's lines, so the leg's last word is the one that counts.
        if found := re.fullmatch(rf"EXECUTION LEG (\S+): runner exit ([0-9]+) at ({SHA})", line):
            return found[1], f"exit {found[2]}", found[3]
        if not line.startswith("EXECUTION LEG ") or re.match(r"EXECUTION LEG \S+: no runner status recorded", line):
            return None
    return None


def leg_command(lines: Sequence[str], at: int, box: str) -> str:
    """The runner's words around the ``observed_sha`` line at ``at``, or empty where the two places that give
    them do not agree."""
    start = next((i for i in range(at - 1, -1, -1) if _HELD.fullmatch(lines[i])), -1)
    held = _HELD.fullmatch(lines[start]) if start >= 0 else None
    if held is None or start + 1 + len(slot_lines(lines, start, box, held[2])) != at:
        return ""  # the runner's words run over several lines, or the leg took no slot
    if at + 1 >= len(lines) or not _NESTED.fullmatch(lines[at + 1]):
        return ""
    words = next((found[1] for line in lines[at + 1 :] if (found := _LEG_RUN.fullmatch(line))), "")
    return words if words and held[3].endswith(" " + words) else ""


def leg_facts(lines: Sequence[str], status: str, request: str) -> tuple[str, list[str]]:
    ended = runner_exit(lines, status)
    if ended is None:
        why = f"the leg does not close with a `runner exit` line, so nothing shows its runner ended; the log ends: {lines[-1]}"
        return "", [missing("command, commit, tree at start and the runner's exit status", why), status]
    box, runner, commit = ended
    facts = [runner, *([f"the leg's own {status}"] if status != runner else []), f"commit {commit}"]
    seen = [(i, found[3]) for i, line in enumerate(lines)
            if (found := _OBSERVED.fullmatch(line)) and (found[1], found[2], found[4]) == (box, request, commit)]
    if not seen:
        why = "no `observed_sha` line agrees with the leg's closing lines and the directory's `request`"
        return "", [missing("command and tree at start", why), *facts, f"on {box}"]
    trees = {tree for _, tree in seen}
    commands = {leg_command(lines, i, box) for i, _ in seen}
    tree = trees.pop() if len(trees) == 1 else "the log's `observed_sha` lines for this commit disagree"
    facts.append("tree clean at start" if tree == "clean" else
                 missing("tree at start", tree or "the leg's `observed_sha` line does not say"))
    facts.append(f"on {box}")
    command = commands.pop() if len(commands) == 1 else ""
    if not command:
        return "", [missing("command", "the leg's log does not show the whole of it, or shows more than one"), *facts]
    # Said before the leg's first slot, so before the slot plan and the runner print anything.
    first = next((i for i, line in enumerate(lines) if line.startswith("EXECUTION SLOT ")), 0)
    shipped = next((found[1] for line in lines[:first] if (found := _SHIPPED.fullmatch(line))), "")
    if shipped:
        command = command.replace(shipped, "{file}")
        facts.append(missing("what {file} ran", "the log does not hold the text of the leg's --file"))
    return command, facts


def same_directory(written: str, directory: str) -> bool:
    if written == shell_quote(directory):
        return True
    with contextlib.suppress(OSError, ValueError):
        return os.path.samefile(shlex.split(written)[0], directory)
    return False


def merged_facts(lines: Sequence[str], status: str, directory: str) -> list[str]:
    if closing := _CLOSING.fullmatch(lines[-1]):
        code, written = closing[4], closing[5]
        facts = [plain(lines[-1])]
        if written is None or not same_directory(written, directory):
            facts.append(missing(f"that this was the check of {shell_quote(directory)}", "the line names another run directory, or none"))
        if status != f"exit {code}":
            facts.append(f"the run's own {status}" if status.startswith("exit ") else status)
        return facts
    opened = _DRY_RUN.match(lines[0])
    assert opened is not None, "evidence() read the first line as a dry run's"
    named, base, head = opened.groups()
    why = ("the log does not end with the line that check closes with (it was cut short, is older than the line, or is"
           " another dry run)")
    return [f"merge-build: head {head}, base {base} ({shell_quote(named)})", status, f"run directory {shell_quote(directory)}",
            missing("that this was the --recheck-only check", why)]


def record(directory: str, name: str) -> str:
    """What the run directory's one-line file ``name`` holds, empty where it is no readable regular file."""
    path = os.path.join(directory, name)
    if os.path.isfile(path):
        with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    return ""


def exit_status(directory: str) -> str:
    said = record(directory, "rc")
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
    # As given: collapsing a `..` that follows a symlink would name another run's directory.
    directory = os.path.join(os.getcwd(), directory)
    log = os.path.join(directory, "log")
    not_read = f"NOT READ {shell_quote(directory)}: "
    if os.path.lexists(os.path.join(directory, "held")) or not all(map(os.path.isfile, (log, os.path.join(directory, "cpid")))):
        return not_read + "no bg-run.sh run directory (one has the files log and cpid, and no held)", False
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
        command, facts = leg_facts(lines, status, record(directory, "request"))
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

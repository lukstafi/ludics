"""The mutants of ``scripts/run-against-base.sh --mutants`` (ludics#1622): the TOML spec, its
application inside a run's throwaway tree, and the report of either form of batch.

THE SPEC: a ``*.toml`` file of ``[[mutant]]`` tables. Single-quoted TOML strings (``'...'``, or
``'''...'''`` over several lines, whose first newline is dropped) hold code with nothing escaped::

    [[mutant]]
    name = "the hold is ignored"            # one line, unique in the file
    red = "test_a_hold_holds_the_line_off"  # or a list: each must be named by a line turned red
    file = "lib/ludics/fleetworker/wavedrive.py"
    old = '''
                if hold is not None:
                    return'''
    new = '''
                pass'''

    [[mutant]]                              # one mutant of several edits, in one file or more
    name = "both readers drop the mark"
    red = ["test_one", "test_two"]
    edits = [
      { file = "a.py", old = "mark = read()", new = "mark = None" },
      { file = "a.py", old = "if marked:", new = "if True:" },
      { file = "b.py", old = "mark", new = "None" },
    ]

    [[mutant]]                              # old code, this head's tests
    name = "the code the first review read"
    red = "test_the_finding"
    from = "f7f9440c"                       # these files and directories, as this commit has them
    paths = ["lib/ludics/fleetworker", "lib/ludics/proc.py"]
    args = ["-k", "test_the_finding"]       # in any shape: the suite's arguments for this mutant

Files and paths are spelled from the root of the checkout. A mutant without ``args`` runs with the
arguments of the command line, which then select the union of the tests that such mutants name.

THE RULE: a spec's mutant counts as killed only when the tested code really changed and the named
test really failed. In any doubt it is refused or ``MISSED``.

RECOGNISED FORMS (closed; anything else is refused):
- The keys above, with ``name`` and ``red`` required, in the three shapes above.
- ``args`` (ludics#2238) is a list of strings, each of one line, one word of the command each: no shell
  reads them. It replaces every word after the suite path and the helper's options, or after the program
  in the ``--command`` form; ``[]`` is no arguments. A word like an option of the helper is the suite's.
- ``old`` is exact text, found exactly once in its file, as the run's tree has it before any edit. ``file`` is a regular file of the run's
  tree, reached through no symlink; every other kind (absent, a symlink, a directory, a FIFO, a
  device) is refused. It is rewritten in place there, never in the live tree.
- ``paths`` are plain paths, files or directories, read literally: no glob, and one that starts with
  ``:`` (git's pathspec magic) is refused. Each must differ from the commit. Every tracked file
  under them is taken back, or removed, a test or an ``--also`` file there included.
- Several edits of one file, by device and inode, are made together: each ``old`` is looked for in the
  file as it was, so their order says nothing, and two that share a character are refused.
- Two ``paths`` that reach one file (one twice, or a directory and a file under it) are refused.
- A mutant that leaves the files it names as they were is refused.

BOUNDARY:
- A batch first runs the tree with no mutant, once for each distinct list of arguments. Before its
  command starts, every mutant is checked against that tree, and each bad mutant is named with the
  first thing wrong in it. That run must pass. A red line that it printed too is never a mutant's with
  the same arguments.
- ``--check-mutants`` (ludics#2238) reads the spec and applies its mutants in one go, each to a
  copy of the tree, so what it names is every mutant that either step refuses.
- A mutant is ``killed`` when its run fails and each string of ``red`` stands in some red line (a
  line ``--red`` matches) as whole words: ``test_a`` is not named by ``test_a_b``. A run that fails
  otherwise is ``MISSED``: a build error, a filter that selected no test, another test, which the verdict
  tells apart where other lines went red. ``red`` is text of the line that a failing test prints, not of the one it
  prints when it passes: where the two differ, the latter names nothing. So is a run
  that ``--timeout``, the helper's own cap where none is given, or its memory limit stopped, whatever
  it printed first. Whether the red line came of the reason the author has in mind is the reader's to judge;
  what the helper noted of red tests that stopped at an import is repeated below the red lines.
- The verdict of a run that failed says ``the build failed`` when its command printed a line that
  ``--build-failed`` matches and that the run with no mutant did not print. That changes no kind of verdict. The closed rule is
  the helper's header, A FAILED BUILD (ludics#2411).
- The table names each mutant, path and required test in full; only a quoted log line is clipped.
- A line of the ``sed`` form names no test, so any failure kills its mutant, a run the helper stopped
  included.

The helper runs this file as a script, from the copy it takes when a batch starts, so it imports
the standard library alone: its ``git`` does not go through ``ludics.proc.run_tool``, but decodes as
that does.
"""

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import cast

LISTED = 10  # the red lines listed per mutant
CELL = 160  # the characters of a red line quoted in the table
OWN = b"run-against-base: "  # the helper's own lines, a nested run's included: never red
# The statuses of a run the helper stopped: what the verdict calls it, and what it is not a kill for.
STOPPED = {124: ("timed out", "a hang"), 123: ("over the memory limit", "running out of memory")}
UNCHANGED = "it leaves the run's tree as it was: that is not a mutant"
IMPORTS = re.compile(r"note: [0-9]+ of [0-9]+ red tests stopped at an import")  # one of them, by its start


class Refused(Exception):
    """What is wrong, one problem per line."""


@dataclass
class Edit:
    file: str
    old: str
    new: str


@dataclass
class Mutant:
    name: str
    red: list[str] = field(default_factory=list[str])  # empty for a sed line: any failure kills it
    edits: list[Edit] = field(default_factory=list[Edit])
    rev: str = ""
    paths: list[str] = field(default_factory=list[str])
    args: list[str] | None = None  # in a plan, None for every mutant (no spec's ``args``) or for none


def decoded(output: bytes) -> str:
    """Every byte kept, so printed back it is what it was: no text mode, which rewrites a CR."""
    return output.decode("utf-8", "surrogateescape")


def git(tree: str, *args: str) -> subprocess.CompletedProcess[str]:
    ran = subprocess.run(["git", "--literal-pathspecs", "-C", tree, *args], capture_output=True, check=False)
    return subprocess.CompletedProcess(ran.args, ran.returncode, decoded(ran.stdout), decoded(ran.stderr))


# ---- the spec -----------------------------------------------------------------------------------


def text(table: dict[str, object], key: str, *, lines: bool = False, empty: bool = False) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not (empty or value.strip()):
        raise Refused(f"{key} must be a {'' if empty else 'non-blank '}string")
    if not lines and re.search(r"[\r\n]", value):
        raise Refused(f"{key} must be one line")
    if not lines and "\0" in value:
        raise Refused(f"{key} holds a NUL")
    return value


def texts(table: dict[str, object], key: str) -> list[str]:
    value = table.get(key)
    items = cast(list[object], value) if isinstance(value, list) else [value]
    if not items:
        raise Refused(f"{key} is an empty list")
    return [text({key: item}, key) for item in items]


def words(table: dict[str, object]) -> list[str] | None:
    """The mutant's ``args``, if it has any."""
    if "args" not in table:
        return None
    value = table["args"]
    if not isinstance(value, list):
        raise Refused("args must be a list of strings")
    each = "a word of args"
    return [text({each: item}, each, empty=True) for item in cast(list[object], value)]


def only(table: dict[str, object], *keys: str) -> None:
    unknown = sorted(set(table) - set(keys))
    if unknown:
        raise Refused(f"unknown or misplaced key {', '.join(unknown)} (see lib/ludics/mutants.py)")


def edit_of(table: dict[str, object]) -> Edit:
    edit = Edit(text(table, "file"), text(table, "old", lines=True), text(table, "new", lines=True, empty=True))
    if edit.old == edit.new:
        raise Refused("old and new are the same: that is not a mutant")
    return edit


def mutant_of(table: dict[str, object], top: str) -> Mutant:
    mutant = Mutant(text(table, "name"), texts(table, "red"), args=words(table))
    if "from" in table:
        only(table, "name", "red", "args", "from", "paths")
        mutant.paths = texts(table, "paths")
        for path in mutant.paths:
            if path.startswith(":"):
                raise Refused(f"{path} starts with a colon: paths are plain, with no pathspec magic")
        rev = text(table, "from")
        found = git(top, "rev-parse", "--verify", "--quiet", "--end-of-options", rev + "^{commit}")
        if found.returncode != 0:
            raise Refused(f"no such commit: {rev}")
        mutant.rev = found.stdout.strip()
    elif "edits" in table:
        only(table, "name", "red", "args", "edits")
        edits = table["edits"]
        if not isinstance(edits, list) or not edits:
            raise Refused("edits must be a list of { file, old, new }")
        for edit in cast(list[object], edits):
            if not isinstance(edit, dict):
                raise Refused("edits must be a list of { file, old, new }")
            one = cast(dict[str, object], edit)
            only(one, "file", "old", "new")
            mutant.edits.append(edit_of(one))
    else:
        only(table, "name", "red", "args", "file", "old", "new")
        mutant.edits.append(edit_of(table))
    return mutant


def read_spec(source: bytes, top: str, tree: str = "") -> list[Mutant]:
    """The spec's mutants, each bad one refused by name; given a tree, one that does not apply there too."""
    try:
        spec = cast(dict[str, object], tomllib.loads(source.decode()))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refused(f"not TOML: {error}") from None
    mutants: list[Mutant] = []
    problems: list[str] = []
    try:
        only(spec, "mutant")
    except Refused as refusal:
        problems.append(str(refusal))
    tables = spec.get("mutant")
    if not isinstance(tables, list) or not tables:
        raise Refused("\n".join([*problems, "it lists no [[mutant]]"]))
    earlier: list[object] = []
    for k, table in enumerate(cast(list[object], tables), 1):
        named = cast(dict[str, object], table).get("name") if isinstance(table, dict) else None
        try:
            if not isinstance(table, dict):
                raise Refused("not a table")
            mutant = mutant_of(cast(dict[str, object], table), top)
            if mutant.name in earlier:
                raise Refused("its name is an earlier mutant's")
            if tree:
                attempt(mutant, tree)
            mutants.append(mutant)
        except Refused as refusal:
            problems.append(f"[{k}]{f' {named!r}' if isinstance(named, str) else ''}: {refusal}")
        earlier.append(named)
    if problems:
        raise Refused("\n".join(problems))
    return mutants


def lists(mutants: list[Mutant]) -> list[int]:
    """For each mutant, the number of the first one with the same arguments."""
    each = [mutant.args for mutant in mutants]
    return [each.index(args) + 1 for args in each]


def write_plan(mutants: list[Mutant], directory: Path) -> None:
    (directory / "plan.json").write_bytes(json.dumps([asdict(m) for m in mutants]).encode())


def read_plan(directory: Path) -> list[Mutant]:
    plan = cast(list[dict[str, object]], json.loads((directory / "plan.json").read_bytes()))
    return [
        Mutant(
            cast(str, m["name"]),
            cast(list[str], m["red"]),
            [Edit(**e) for e in cast(list[dict[str, str]], m["edits"])],
            cast(str, m["rev"]),
            cast(list[str], m["paths"]),
            cast(list[str] | None, m["args"]),
        )
        for m in plan
    ]


# ---- a mutant in a run's tree -------------------------------------------------------------------


def mutated(mutant: Mutant, tree: str) -> list[tuple[Path, bytes]]:
    """Each file the mutant's edits rewrite, once, with its new content."""
    root = Path(os.path.realpath(tree))
    files: dict[tuple[int, int], tuple[Path, bytes, list[tuple[int, int, bytes]]]] = {}
    for edit in mutant.edits:
        path = root / edit.file
        if not os.path.lexists(path):
            raise Refused(f"{edit.file} is not in the run's tree (an untracked file needs --also)")
        real = os.path.realpath(path) == str(path) and path.is_relative_to(root) and path.name != ".git"
        if not real or not path.is_file():
            raise Refused(f"{edit.file} is not the path, from the checkout's root, of a regular file")
        inode = (path.stat().st_dev, path.stat().st_ino)
        if inode not in files:
            files[inode] = (path, path.read_bytes(), [])
        _, before, spans = files[inode]
        old = edit.old.encode()
        times = sum(1 for _ in re.finditer(b"(?=" + re.escape(old) + b")", before))
        first = edit.old.strip().splitlines()[0]
        if times != 1:
            raise Refused(f"old text found {times} times in {edit.file}, not once: {first!r}")
        start = before.index(old)
        end = start + len(old)
        if any(start < other_end and other_start < end for other_start, other_end, _ in spans):
            raise Refused(f"old text overlaps another edit's in {edit.file}: {first!r}")
        spans.append((start, end, edit.new.encode()))
    return [(path, spliced(before, spans)) for path, before, spans in files.values()]


def spliced(content: bytes, spans: list[tuple[int, int, bytes]]) -> bytes:
    # From the last to the first, so that no replacement moves a span still to come.
    for start, end, new in sorted(spans, reverse=True):
        content = content[:start] + new + content[end:]
    return content


def differing(tree: str, rev: str, path: str) -> list[Path]:
    """The tracked files under the path that are not as the commit has them."""
    diff = git(tree, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", rev, "--", path)
    if diff.returncode != 0:
        raise Refused(f"git diff refused {path}: {diff.stderr.strip()}")
    if not diff.stdout:
        raise Refused(f"{path} holds nothing that differs from {rev[:12]}")
    return [Path(os.path.realpath(tree), name) for name in diff.stdout.split("\0")[:-1]]


def check(mutant: Mutant, tree: str) -> list[Path]:
    """The files the mutant changes, or why it cannot be applied."""
    edited = mutated(mutant, tree)
    if edited and all(content == path.read_bytes() for path, content in edited):
        raise Refused(UNCHANGED)
    files = [path for path, _ in edited]
    files += [file for path in mutant.paths for file in differing(tree, mutant.rev, path)]
    seen: set[object] = set()
    for file in files:
        # A file the commit has and the tree has not is known by its name alone.
        found = file.lstat() if os.path.lexists(file) else None
        identity = (found.st_dev, found.st_ino) if found else file
        if identity in seen:
            raise Refused(f"{file.relative_to(os.path.realpath(tree))} is reached twice: one path a file")
        seen.add(identity)
    return files


def state(path: Path) -> tuple[int, bytes] | None:
    """A file's mode and content; None for one that is absent, or a directory."""
    if path.is_symlink():
        return 0, os.fsencode(os.readlink(path))
    return (path.stat().st_mode, path.read_bytes()) if path.is_file() else None


def apply(mutant: Mutant, tree: str) -> None:
    before = {path: state(path) for path in check(mutant, tree)}
    for path, content in mutated(mutant, tree):
        path.write_bytes(content)
    if mutant.rev:
        restore = git(tree, "restore", f"--source={mutant.rev}", "--worktree", "--", *mutant.paths)
        if restore.returncode != 0:
            raise Refused(f"git restore refused {' '.join(mutant.paths)}: {restore.stderr.strip()}")
    if all(state(path) == was for path, was in before.items()):
        raise Refused(UNCHANGED)


def attempt(mutant: Mutant, tree: str) -> None:
    """Applies the mutant to a copy of the tree: undoing one in place would have to know all that
    ``git restore`` can displace, an untracked file or a link out of the tree included. The copy is the
    tree's sibling, since a worktree's ``.git`` may name its repository by a relative path."""
    try:
        with tempfile.TemporaryDirectory(dir=Path(tree).parent) as copy:
            shutil.copytree(tree, copy, symlinks=True, dirs_exist_ok=True)
            apply(mutant, copy)
    except OSError as error:
        raise Refused(f"it cannot be read or written: {error}") from None


def check_all(mutants: list[Mutant], tree: str) -> None:
    problems: list[str] = []
    for k, mutant in enumerate(mutants, 1):
        try:
            check(mutant, tree)
        except Refused as refusal:
            problems.append(f"[{k}] {mutant.name}: {refusal}")
    if problems:
        raise Refused("\n".join(problems))


# ---- the report ---------------------------------------------------------------------------------


def red_lines(log: bytes, pattern: str) -> list[str]:
    """The lines ``grep -E`` finds red: no NUL, none of the helper's own, no blank ones at the end."""
    lines = [line for line in io.BytesIO(log.replace(b"\0", b"")) if not line.startswith(OWN)]
    grep = subprocess.run(
        ["grep", "-a", "-E", "-e", pattern], input=b"".join(lines), capture_output=True, check=False
    )
    found = grep.stdout.rstrip(b"\n")
    return [decoded(line) for line in found.split(b"\n")] if found else []


def names(line: str, want: str) -> bool:
    """Whether ``want`` stands in the line, not as part of a longer word."""
    before = r"(?<!\w)" if re.match(r"\w", want) else ""
    after = r"(?!\w)" if re.search(r"\w\Z", want) else ""
    return re.search(before + re.escape(want) + after, line) is not None


@dataclass
class Verdict:
    kind: str  # killed, survived, missed, refused
    text: str
    red: list[str]  # the lines to list
    quoted: list[str]  # the lines the table quotes


def judge(
    mutant: Mutant, status: int, red: list[str], own: list[str], armed: set[int], *, unbuilt: bool = False
) -> Verdict:
    """``own``: the helper's own lines of that run, whose last one is a refusal's reason. ``armed``: the
    statuses of ``STOPPED`` that are the helper's in this batch, not the suite's own. ``unbuilt``: a line of
    that run says that a build failed."""
    if status == 125:
        return Verdict("refused", f"refused, exit 125: {own[-1] if own else ''}", [], [])
    if status == 0:
        return Verdict("survived", "SURVIVED, exit 0", red, [])
    stop = STOPPED[status] if status in armed else None
    causes = ", ".join([*([stop[0]] if stop else []), *(["the build failed"] if unbuilt else [])])
    how = f"exit {status}{f' ({causes})' if causes else ''}, {len(red) or 'nothing'} red"
    naming = {want: [line for line in red if names(line, want)] for want in mutant.red}
    if mutant.red and stop:
        return Verdict("missed", f"MISSED, {how}: {stop[1]} is no kill", red, red[:1])
    absent = [want for want, lines in naming.items() if not lines]
    if absent:
        others = ": what went red is another test, or its red line spells it otherwise" if red else ""
        return Verdict("missed", f"MISSED, {how}, no red line names {', '.join(absent)}{others}", red, red[:1])
    quoted = [lines[0] for lines in naming.values()] if mutant.red else red[:1]
    return Verdict("killed", f"killed, {how}", red, list(dict.fromkeys(quoted)))


def tally(verdicts: list[Verdict], kinds: list[str]) -> str:
    where = {kind: [f"[{k}]" for k, v in enumerate(verdicts, 1) if v.kind == kind] for kind in kinds}
    counts = ", ".join(f"{len(where[kind])} {kind}" for kind in kinds)
    lists = "".join(f"; {kind}: {' '.join(where[kind])}" for kind in kinds[1:] if where[kind])
    return f"{counts}, of {len(verdicts)}{lists}"


def code(value: str) -> str:
    """A table cell's code span, whatever the one line of text holds."""
    ticks = "`" * (max((len(run) for run in re.findall("`+", value)), default=0) + 1)
    pad = " " if value.startswith("`") or value.endswith("`") else ""
    return f"{ticks}{pad}{value}{pad}{ticks}".replace("|", "\\|")


def clipped(line: str) -> str:
    line = " ".join(line.split())
    return (line[:CELL] + "...") if len(line) > CELL else line


def prose(value: str) -> str:
    return re.sub(r"([\\`*_<>|\[\]])", r"\\\1", value)


def target(mutant: Mutant) -> str:
    if mutant.rev:
        return f"{', '.join(map(code, mutant.paths))} at {code(mutant.rev[:12])}"
    return ", ".join(code(edit.file) for edit in mutant.edits)


def word(arg: str) -> str:
    """One word of a command as bash reads it back, on one line: ``$'...'`` where a character, a line
    break say, would not print, so that no two words look alike."""
    if arg.isprintable():
        return shlex.quote(arg)
    named = {"\n": r"\n", "\r": r"\r", "\t": r"\t", "\\": r"\\", "'": r"\'"}
    octets = ("".join(rf"\x{byte:02x}" for byte in os.fsencode(c)) for c in arg)
    return f"$'{''.join(named.get(c, c if c.isprintable() else octet) for c, octet in zip(arg, octets, strict=True))}'"


def arguments(args: list[str]) -> str:
    return code(" ".join(map(word, args))) if args else "none"


def table(mutants: list[Mutant], verdicts: list[Verdict], heading: str, against: str = "") -> list[str]:
    column = " arguments |" if mutants[0].args is not None else ""
    column += " against |" if against else ""
    rows = [
        heading,
        "",
        f"| # | mutant | in | must fail | verdict | red line |{column}",
        f"|---|---|---|---|---|---|{'---|' * column.count('|')}",
    ]
    for k, (mutant, verdict) in enumerate(zip(mutants, verdicts, strict=True), 1):
        # A sed line's mutant is its `<file>: <expression>`, which is code; a spec's name is prose.
        name = prose(mutant.name) if mutant.red else code(mutant.name)
        red = "<br>".join(map(code, mutant.red))
        quoted = "<br>".join(code(clipped(line)) for line in verdict.quoted)
        ran = f" {arguments(mutant.args)} |" if mutant.args is not None else ""
        ran += f" {against} |" if against else ""
        rows.append(f"| {k} | {name} | {target(mutant)} | {red} | {prose(verdict.text)} | {quoted} |{ran}")
    return rows


def fitting(jobs: int, limit: int, memory: int) -> int:
    """How many of so many runs fit the memory at that limit each: 0 where not one does."""
    return min(jobs, memory // limit)


def report(
    directory: Path,
    pattern: str,
    armed: set[int],
    heading: str,
    statuses: list[int],
    against: str = "",
    build: str = "",
) -> tuple[list[str], int]:
    """The batch's lines and its exit status: 125 on a refusal, else 1 on a survivor or a miss. ``against``:
    what each row says that its run was made against, when the batch asks for that column. ``build``: the
    pattern of a line that says a build failed, if the caller named one. Both patterns are looked for in what each
    run's command printed, which the run leaves beside its log, as ``<log>.command``: in the log the helper's own
    words may continue the command's last line. Only a run that was refused or killed leaves none."""
    mutants = read_plan(directory)
    spec = bool(mutants[0].red)
    alike = lists(mutants)

    def matching(run: str, wanted: str) -> list[str]:
        output = directory / f"{run}.command"
        return red_lines(output.read_bytes(), wanted) if wanted and output.exists() else []

    bare = {n: "mutant.0" if n == 1 else f"mutant.0.{n}" for n in (set(alike) if spec else ())}
    unmutated = {n: set(matching(run, pattern)) for n, run in bare.items()}
    built = {n: set(matching(run, build)) for n, run in bare.items()}
    lines: list[str] = []
    verdicts: list[Verdict] = []
    for k, (mutant, status) in enumerate(zip(mutants, statuses, strict=True), 1):
        log = (directory / f"mutant.{k}").read_bytes()
        own = [decoded(line[len(OWN) :]) for line in log.split(b"\n") if line.startswith(OWN)]
        red = [line for line in matching(f"mutant.{k}", pattern) if line not in unmutated.get(alike[k - 1], ())]
        broken = set(matching(f"mutant.{k}", build)) - built.get(alike[k - 1], set())
        verdict = judge(mutant, status, red, own, armed, unbuilt=bool(broken))
        verdicts.append(verdict)
        tag = f"run-against-base: batch: [{k}]"
        lines.append(f"{tag} {mutant.name}: {verdict.text}")
        lines += [f"{tag}   {line}" for line in verdict.red[:LISTED]]
        if len(verdict.red) > LISTED:
            lines.append(f"{tag}   ... {len(verdict.red) - LISTED} more red lines")
        lines += [f"{tag}   {line}" for line in own if IMPORTS.match(line)]
    kinds = ["killed", "survived", *(["missed"] if spec else []), "refused"]
    count = tally(verdicts, kinds)
    lines.append(f"run-against-base: batch: {count}")
    lines += ["", *table(mutants, verdicts, f"{heading}: {count}.", against), ""]
    found = {verdict.kind for verdict in verdicts}
    return lines, 125 if "refused" in found else 1 if found & {"survived", "missed"} else 0


# ---- the helper's calls, each on the batch's directory --------------------------------------------


def main(argv: list[str]) -> int:
    """``spec <dir> <file> <checkout> <suite args>...``, ``lines <dir> <label>...``: write the plan; ``spec``
    prints the names. ``lists <dir>`` prints for each mutant the number of the first one with the same
    arguments and, when the spec has any ``args``, writes that one's to ``args.<number>``, a NUL after each.
    ``try <dir> <file> <checkout> <tree>`` writes no plan: it applies each mutant to a
    copy of the tree, and prints how many there are. ``check <dir> <tree>``, ``apply <dir> <k> <tree>``. ``report <dir> <red ERE>
    <failed build ERE, or empty> <timeout or cap> <memory limit> <against> <heading> <status>...``, a limit of 0 being none and an empty
    ``against`` no such column. ``fit <dir> <jobs> <memory limit>`` prints how many of them fit this box's
    physical memory, in MiB. A refusal is printed on stdout, exit 3."""
    cast(io.TextIOWrapper, sys.stdout).reconfigure(errors="surrogateescape")
    verb, directory, rest = argv[0], Path(argv[1]), argv[2:]
    try:
        match verb:
            case "spec":
                mutants = read_spec(Path(rest[0]).read_bytes(), rest[1])
                if any(mutant.args is not None for mutant in mutants):
                    for mutant in mutants:
                        mutant.args = rest[2:] if mutant.args is None else mutant.args
                write_plan(mutants, directory)
                print("\n".join(mutant.name for mutant in mutants))
            case "lists":
                mutants = read_plan(directory)
                alike = lists(mutants)
                for n in set(alike):
                    if (args := mutants[n - 1].args) is not None:
                        (directory / f"args.{n}").write_bytes(b"".join(os.fsencode(arg) + b"\0" for arg in args))
                print("\n".join(map(str, alike)))
            case "try":
                print(len(read_spec(Path(rest[0]).read_bytes(), rest[1], rest[2])))
            case "lines":
                write_plan([Mutant(label) for label in rest], directory)
            case "check":
                check_all(read_plan(directory), rest[0])
            case "apply":
                apply(read_plan(directory)[int(rest[0]) - 1], rest[1])
            case "fit":
                memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") >> 20
                print(fitting(int(rest[0]), int(rest[1]), memory))
            case "report":
                red, build, cap, memory_limit, against, heading, *statuses = rest
                armed = {status for status, limit in ((124, cap), (123, memory_limit)) if limit != "0"}
                lines, status = report(directory, red, armed, heading, list(map(int, statuses)), against, build)
                print("\n".join(lines))
                return status
            case _:
                raise ValueError(verb)
    except Refused as refusal:
        print(refusal)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

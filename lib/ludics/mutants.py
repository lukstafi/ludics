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

    [[mutant]]                              # one mutant of several edits, applied in order
    name = "both readers drop the mark"
    red = ["test_one", "test_two"]
    edits = [
      { file = "a.py", old = "mark", new = "None" },
      { file = "b.py", old = "mark", new = "None" },
    ]

    [[mutant]]                              # old code, this head's tests
    name = "the code the first review read"
    red = "test_the_finding"
    from = "f7f9440c"                       # these git pathspecs, as they were at this commit
    paths = ["lib/ludics", ":(exclude)lib/ludics/tests"]

Files and paths are spelled from the root of the checkout. One command runs for the whole batch, so
it selects the union of the tests the mutants name.

BOUNDARY:
- The keys above are all there are, and ``name`` and ``red`` are required; anything else is refused.
- An ``old`` is exact text, found exactly once in its file as the earlier edits of its mutant left
  it. A ``file`` is a regular file of the run's tree, reached through no symlink; every other kind
  (absent, a symlink, a directory, a FIFO, a device) is refused. It is rewritten in place there,
  never in the live tree.
- ``from`` takes back, or removes, every tracked file its pathspecs select, one carried in by the
  suite form or ``--also`` included: exclude the tests. Each pathspec must select a difference.
- A batch first runs the tree with no mutant. Every mutant is checked against that tree before its
  command starts, and that run must pass. A red line it printed too is never a mutant's.
- A mutant is ``killed`` when its run fails and each string of ``red`` stands in some red line (a
  line ``--red`` matches) as whole words: ``test_a`` is not named by ``test_a_b``. A run that fails
  otherwise is ``MISSED``: a build error, a filter that selected no test, another test, or a hang
  stopped by ``--timeout`` before it printed the line. Whether the red line came of the reason the
  author has in mind is the reader's to judge.

The helper runs this file as a script, from the copy it takes when a batch starts, so it imports
the standard library alone.
"""

import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import cast

LISTED = 10  # the red lines listed per mutant
CELL = 160  # the characters of a red line quoted in the table
OWN = b"run-against-base: "  # the helper's own lines, a nested run's included: never red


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


def git(tree: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", tree, *args], capture_output=True, text=True, check=False)


# ---- the spec -----------------------------------------------------------------------------------


def text(table: dict[str, object], key: str, *, lines: bool = False, empty: bool = False) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not (empty or value.strip()):
        raise Refused(f"{key} must be a {'' if empty else 'non-blank '}string")
    if not lines and re.search(r"[\r\n]", value):
        raise Refused(f"{key} must be one line")
    return value


def texts(table: dict[str, object], key: str) -> list[str]:
    value = table.get(key)
    items = cast(list[object], value) if isinstance(value, list) else [value]
    if not items:
        raise Refused(f"{key} is an empty list")
    return [text({key: item}, key) for item in items]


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
    mutant = Mutant(text(table, "name"), texts(table, "red"))
    if "from" in table:
        only(table, "name", "red", "from", "paths")
        mutant.paths = texts(table, "paths")
        rev = text(table, "from")
        found = git(top, "rev-parse", "--verify", "--quiet", "--end-of-options", rev + "^{commit}")
        if found.returncode != 0:
            raise Refused(f"no such commit: {rev}")
        mutant.rev = found.stdout.strip()
    elif "edits" in table:
        only(table, "name", "red", "edits")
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
        only(table, "name", "red", "file", "old", "new")
        mutant.edits.append(edit_of(table))
    return mutant


def read_spec(source: bytes, top: str) -> list[Mutant]:
    try:
        spec = cast(dict[str, object], tomllib.loads(source.decode()))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refused(f"not TOML: {error}") from None
    only(spec, "mutant")
    tables = spec.get("mutant")
    if not isinstance(tables, list) or not tables:
        raise Refused("it lists no [[mutant]]")
    mutants: list[Mutant] = []
    problems: list[str] = []
    for k, table in enumerate(cast(list[object], tables), 1):
        try:
            if not isinstance(table, dict):
                raise Refused("not a table")
            mutant = mutant_of(cast(dict[str, object], table), top)
            if any(mutant.name == other.name for other in mutants):
                raise Refused("its name is an earlier mutant's")
            mutants.append(mutant)
        except Refused as refusal:
            named = cast(dict[str, object], table).get("name") if isinstance(table, dict) else None
            problems.append(f"[{k}]{f' {named!r}' if isinstance(named, str) else ''}: {refusal}")
    if problems:
        raise Refused("\n".join(problems))
    return mutants


def write_plan(mutants: list[Mutant], directory: Path) -> None:
    (directory / "plan.json").write_text(json.dumps([asdict(m) for m in mutants]), encoding="utf-8")


def read_plan(directory: Path) -> list[Mutant]:
    plan = cast(list[dict[str, object]], json.loads((directory / "plan.json").read_text(encoding="utf-8")))
    return [
        Mutant(
            cast(str, m["name"]),
            cast(list[str], m["red"]),
            [Edit(**e) for e in cast(list[dict[str, str]], m["edits"])],
            cast(str, m["rev"]),
            cast(list[str], m["paths"]),
        )
        for m in plan
    ]


# ---- a mutant in a run's tree -------------------------------------------------------------------


def mutated(mutant: Mutant, tree: str) -> dict[Path, bytes]:
    """Each file the mutant's edits rewrite, with its new content."""
    root = Path(os.path.realpath(tree))
    content: dict[Path, bytes] = {}
    for edit in mutant.edits:
        path = root / edit.file
        if not os.path.lexists(path):
            raise Refused(f"{edit.file} is not in the run's tree (an untracked file needs --also)")
        real = os.path.realpath(path) == str(path) and path.is_relative_to(root) and path.name != ".git"
        if not real or not path.is_file():
            raise Refused(f"{edit.file} is not the path, from the checkout's root, of a regular file")
        before = content[path] if path in content else path.read_bytes()
        times = len(re.findall(b"(?=" + re.escape(edit.old.encode()) + b")", before))
        if times != 1:
            first = edit.old.strip().splitlines()[0]
            raise Refused(f"old text found {times} times in {edit.file}, not once: {first!r}")
        content[path] = before.replace(edit.old.encode(), edit.new.encode())
    if mutant.edits and all(path.read_bytes() == after for path, after in content.items()):
        raise Refused("its edits undo each other: that is not a mutant")
    return content


def check(mutant: Mutant, tree: str) -> None:
    if not mutant.rev:
        mutated(mutant, tree)
        return
    exclude = [path for path in mutant.paths if path.startswith((":(exclude)", ":!", ":^"))]
    for path in [path for path in mutant.paths if path not in exclude] or ["."]:
        diff = git(tree, "diff", "--quiet", "--no-ext-diff", mutant.rev, "--", path, *exclude)
        if diff.returncode == 0:
            raise Refused(f"{path} selects nothing that differs from {mutant.rev[:12]}")
        if diff.returncode != 1:
            raise Refused(f"git diff refused {path}: {diff.stderr.strip()}")


def apply(mutant: Mutant, tree: str) -> None:
    check(mutant, tree)
    for path, content in mutated(mutant, tree).items():
        path.write_bytes(content)
    if mutant.rev:
        restore = git(tree, "restore", f"--source={mutant.rev}", "--worktree", "--", *mutant.paths)
        if restore.returncode != 0:
            raise Refused(f"git restore refused {' '.join(mutant.paths)}: {restore.stderr.strip()}")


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
    """The lines ``grep -E`` finds red, read as bytes: no NUL, and none of the helper's own."""
    lines = [line for line in log.replace(b"\0", b"").split(b"\n") if not line.startswith(OWN)]
    grep = subprocess.run(
        ["grep", "-a", "-E", "-e", pattern], input=b"\n".join(lines) + b"\n", capture_output=True, check=False
    )
    return grep.stdout.decode(errors="replace").split("\n")[:-1]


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
    shown: list[str]  # the lines the table quotes


def judge(mutant: Mutant, status: int, red: list[str], own: list[str], timed: bool) -> Verdict:
    """``own``: the helper's own lines of that run, whose last one is a refusal's reason."""
    if status == 125:
        return Verdict("refused", f"refused, exit 125: {own[-1] if own else ''}", [], [])
    if status == 0:
        return Verdict("survived", "SURVIVED, exit 0", red, [])
    # 124 is the timeout's only while one is armed: without one it is the suite's own status.
    how = f"exit {status}{' (timed out)' if status == 124 and timed else ''}, {len(red) or 'nothing'} red"
    naming = {want: [line for line in red if names(line, want)] for want in mutant.red}
    absent = [want for want, lines in naming.items() if not lines]
    if absent:
        return Verdict("missed", f"MISSED, {how}, no red line names {', '.join(absent)}", red, red[:1])
    shown = [lines[0] for lines in naming.values()] if mutant.red else red[:1]
    return Verdict("killed", f"killed, {how}", red, list(dict.fromkeys(shown)))


def tally(verdicts: list[Verdict], kinds: list[str]) -> str:
    where = {kind: [f"[{k}]" for k, v in enumerate(verdicts, 1) if v.kind == kind] for kind in kinds}
    counts = ", ".join(f"{len(where[kind])} {kind}" for kind in kinds)
    lists = "".join(f"; {kind}: {' '.join(where[kind])}" for kind in kinds[1:] if where[kind])
    return f"{counts}, of {len(verdicts)}{lists}"


def code(value: str) -> str:
    """A table cell's code span, whatever the text holds."""
    value = " ".join(value.split())
    value = (value[:CELL] + "...") if len(value) > CELL else value
    ticks = "`" * (max((len(run) for run in re.findall("`+", value)), default=0) + 1)
    pad = " " if value.startswith("`") or value.endswith("`") else ""
    return f"{ticks}{pad}{value}{pad}{ticks}".replace("|", "\\|")


def prose(value: str) -> str:
    return re.sub(r"([\\`*_<>|\[\]])", r"\\\1", value)


def target(mutant: Mutant) -> str:
    if mutant.rev:
        return f"{', '.join(map(code, mutant.paths))} at {code(mutant.rev[:12])}"
    return ", ".join(code(file) for file in dict.fromkeys(edit.file for edit in mutant.edits))


def table(mutants: list[Mutant], verdicts: list[Verdict], heading: str) -> list[str]:
    rows = [heading, "", "| # | mutant | in | verdict | red line |", "|---|---|---|---|---|"]
    for k, (mutant, verdict) in enumerate(zip(mutants, verdicts, strict=True), 1):
        # A sed line's mutant is its `<file>: <expression>`, which is code; a spec's name is prose.
        name = prose(mutant.name) if mutant.red else code(mutant.name)
        shown = "<br>".join(map(code, verdict.shown))
        rows.append(f"| {k} | {name} | {target(mutant)} | {prose(verdict.text)} | {shown} |")
    return rows


def report(directory: Path, pattern: str, timed: bool, heading: str, statuses: list[int]) -> tuple[list[str], int]:
    """The batch's lines and its exit status: 125 on a refusal, else 1 on a survivor or a miss."""
    mutants = read_plan(directory)
    spec = bool(mutants[0].red)
    unmutated = set(red_lines((directory / "mutant.0").read_bytes(), pattern)) if spec else set[str]()
    lines: list[str] = []
    verdicts: list[Verdict] = []
    for k, (mutant, status) in enumerate(zip(mutants, statuses, strict=True), 1):
        log = (directory / f"mutant.{k}").read_bytes()
        own = [line[len(OWN) :].decode(errors="replace") for line in log.split(b"\n") if line.startswith(OWN)]
        red = [line for line in red_lines(log, pattern) if line not in unmutated]
        verdict = judge(mutant, status, red, own, timed)
        verdicts.append(verdict)
        tag = f"run-against-base: batch: [{k}]"
        lines.append(f"{tag} {mutant.name}: {verdict.text}")
        lines += [f"{tag}   {line}" for line in verdict.red[:LISTED]]
        if len(verdict.red) > LISTED:
            lines.append(f"{tag}   ... {len(verdict.red) - LISTED} more red lines")
    kinds = ["killed", "survived", *(["missed"] if spec else []), "refused"]
    count = tally(verdicts, kinds)
    lines.append(f"run-against-base: batch: {count}")
    lines += ["", *table(mutants, verdicts, f"{heading}: {count}."), ""]
    found = {verdict.kind for verdict in verdicts}
    return lines, 125 if "refused" in found else 1 if found & {"survived", "missed"} else 0


# ---- the helper's calls, each on the batch's directory --------------------------------------------


def main(argv: list[str]) -> int:
    """``spec <dir> <file> <checkout>``, ``lines <dir> <label>...``: write the plan; ``spec``
    prints the names. ``check <dir> <tree>``, ``apply <dir> <k> <tree>``. ``report <dir> <red ERE>
    <timeout> <heading> <status>...``. A refusal is printed on stdout, exit 3."""
    verb, directory, rest = argv[0], Path(argv[1]), argv[2:]
    try:
        match verb:
            case "spec":
                mutants = read_spec(Path(rest[0]).read_bytes(), rest[1])
                write_plan(mutants, directory)
                print("\n".join(mutant.name for mutant in mutants))
            case "lines":
                write_plan([Mutant(label) for label in rest], directory)
            case "check":
                check_all(read_plan(directory), rest[0])
            case "apply":
                apply(read_plan(directory)[int(rest[0]) - 1], rest[1])
            case "report":
                lines, status = report(directory, rest[0], rest[1] != "0", rest[2], [int(s) for s in rest[3:]])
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

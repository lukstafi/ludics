"""Pin each preflight guard's trigger to the import closure of the lib/ code it runs (#1540).

Usage: scripts/py scripts/guard-import-closure.py --root DIR < <(scripts/preflight.sh guards)

scripts/preflight.sh's GUARDS table names by hand which changed files make each guard due. A guard
whose suite imports a module its trigger does not match is skipped by preflight when only that
module changed, and CI finds the red instead: #1420 added `from ludics.tests import
test_checkprompts_cli` to the second prompt suite, nobody widened its trigger, and #1444 was the
fix. This reads the table (`name<TAB>command<TAB>trigger<TAB>reads` per line, as `preflight.sh
guards` prints it) and refuses a trigger that does not match every file of its guard's closure.

ROOTS. A guard's roots are
  - its command, when that is a module under lib/ (run as `scripts/py -m unittest <module>`);
  - the `__main__.py` that `-m ludics.<name>` runs, for each such word in a tracked `*.sh` its
    trigger matches: a trigger names a shim because the suite runs it
    -- the prompt suites run check-prompts.sh, which runs `-m ludics.checkprompts` -- so the entry
    point is a root whether or not the trigger also names it (a comment's `-m ludics.x` counts
    too: over-reading costs a wider trigger, under-reading a skipped guard);
  - every lib/**/*.py its trigger matches: a trigger that names a lib module says the suite runs
    it, so that module's imports are the suite's inputs too.
The last two read tracked files present on disk, as preflight's scope does: an untracked scratch
module is no root, and a deleted one not yet staged is gone. A guard with an empty trigger is not
judged.

READS are the files the table says the guard's suite opens as text and never runs: fleet-worker.sh,
searched for its SLOTS line, or the test-*.sh files the suite-foot guard classifies. None is a root
and no `-m` word in one is read, so naming a suite there costs no closure (#1625). A file they match
is covered all the same, since its change makes the guard due. That the suite does not run a file
under READS is the table's word, which this does not check.

THE CLOSURE is the roots, the `__init__.py` of every package enclosing each of them (the import
system runs those first), and, repeatedly, every file of the `ludics` package that a file already
in it imports. A static closure cannot tell which branch a suite reaches, so a lazy import counts
for every guard whose roots hold it: the routines guard owes check-prompts' brief-template imports
though its fixtures never load that check, the price of a pin that cannot skip a reachable one.

BOUNDARY: a closed list. The import forms it follows, at any depth of a file's syntax tree (a
function-local import, such as check-prompts' lazy brief-template import, counts: it runs when
its branch does), and no others --
  - `import ludics[.x...]`, which brings in the named module and each package above it;
  - `from ludics[.x...] import N, ...`, which brings in the module, the packages above it, and each
    `N` that lib/ holds as a module (otherwise `N` is a name, not a file);
  - the same `from` form written relative (`from . import N`, `from ..x import N`), resolved from
    the importing file's package;
  - the `-m ludics.<name>` words of the shims named above, read as text, with no shell parsing,
    where lib/ludics/<name>/ is a package with an __init__.py and a __main__.py file (the shape
    check-prompts.sh, fleet-worker.sh and post-merge-cleanup.sh use); its root is that __main__.py.
Two shapes inside that reach are REFUSED as unsupported (exit 2), not resolved: a star import from
the `ludics` package (`from ludics.x import *`; no module writes one, and what it brings in is an
`__all__` this does not evaluate), and any other `-m ludics...` target (a module, a deeper
package, a package without that __main__.py file, or one whose `__main__` is itself a package,
which Python selects over the file).
Every other form is out of scope, and a closure it would add is not seen: a dynamic import
(importlib.import_module, `__import__`, runpy, exec -- test_bash_fragments.py imports discovered
modules this way), a name outside the `ludics` package, a script one shim runs through another, a
`-m` anywhere but a tracked `*.sh` the trigger matches, and every non-Python input (a SKILL.md, a
live script a suite reads). Those stay the table's hand-kept part, which
scripts/test-preflight.sh's behaviour cases hold. A file that does not parse is a refusal (exit
2), not a pass.

MATCHING is git's: the trigger's pathspecs go to `git ls-files` in DIR (which must be a git work
tree), with the pathspec-mode variables unset as preflight.sh unsets them, so a `*` crosses `/`
here exactly as it does when preflight decides a guard is due.

Exit 0 when every closure is covered, printing one line per judged guard; 1 naming each uncovered
file, its guard and how it came in (its importer, or its root's reason); 2 on a usage error, a
table line that is not four fields, a file that does not parse, one of the two unsupported
shapes above, or a DIR git cannot list.
"""

import argparse
import ast
import os
import re
import subprocess
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import PurePosixPath

PATHSPEC_VARS = ("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS")


class Refusal(Exception):
    pass


@dataclass(frozen=True)
class Guard:
    name: str
    command: str
    trigger: tuple[str, ...]
    reads: tuple[str, ...]


def read_table(text: str) -> list[Guard]:
    guards: list[Guard] = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split("\t")
        if len(fields) != 4:
            raise Refusal(f"guard table line {number} is not name<TAB>command<TAB>trigger<TAB>reads: {line!r}")
        guards.append(Guard(fields[0], fields[1], tuple(fields[2].split()), tuple(fields[3].split())))
    if not guards:
        raise Refusal("the guard table is empty: there is nothing to judge")
    return guards


def git_ls(root: str, specs: tuple[str, ...], *, others: bool) -> set[str]:
    """The paths `specs` match in `root`: tracked ones, and with `others` untracked ones too."""
    env = {k: v for k, v in os.environ.items() if k not in PATHSPEC_VARS}
    which = ["--cached", "--others", "--exclude-standard"] if others else ["--cached"]
    done = subprocess.run(
        ["git", "-C", root, "ls-files", "-z", *which, "--", *specs],
        env=env, capture_output=True, check=False,
    )
    if done.returncode != 0:
        raise Refusal(f"git ls-files failed in {root}: {os.fsdecode(done.stderr).strip()}")
    # fsdecode, not decode: a tracked name that is not UTF-8 is a name like any other here.
    return {os.fsdecode(p) for p in done.stdout.split(b"\0") if p}


ENTRY = re.compile(r"(?<![\w.-])-m[ \t]+(ludics(?:\.[A-Za-z_][A-Za-z0-9_]*)*)(?![\w.])")


def entry_modules(root: str, script: str) -> list[str]:
    """The `ludics` modules shell script `script` runs as `-m <module>`."""
    try:
        with open(os.path.join(root, script), "rb") as f:
            text = os.fsdecode(f.read())
    except OSError as e:
        raise Refusal(f"{script}: cannot be read: {e}") from e
    return sorted(set(ENTRY.findall(text)))


class Closure:
    def __init__(self, root: str) -> None:
        self.root = root
        self.parsed: dict[str, set[str]] = {}

    def module_file(self, dotted: str) -> str | None:
        """The repository path of module `dotted`, or None when lib/ holds no such module."""
        base = "lib/" + dotted.replace(".", "/")
        for path in (base + "/__init__.py", base + ".py"):
            if os.path.isfile(os.path.join(self.root, path)):
                return path
        return None

    def with_packages(self, dotted: str) -> list[str]:
        """`dotted`'s file and each enclosing package's, the ones lib/ holds."""
        parts = dotted.split(".")
        files = (self.module_file(".".join(parts[:i])) for i in range(1, len(parts) + 1))
        return [f for f in files if f is not None]

    def imports(self, path: str) -> set[str]:
        if path in self.parsed:
            return self.parsed[path]
        try:
            # Bytes, so Python's own source-encoding rules apply (a BOM, a coding declaration).
            with open(os.path.join(self.root, path), "rb") as f:
                tree = ast.parse(f.read(), path)
        except (OSError, SyntaxError, ValueError) as e:
            raise Refusal(f"{path}: cannot be read as Python: {e}") from e
        # The package a relative import starts from: a module's parent, or an __init__'s own.
        package = list(PurePosixPath(path).relative_to("lib").with_suffix("").parts)[:-1]
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    keep = len(package) - (node.level - 1)
                    if keep <= 0:
                        continue
                    head = ".".join(package[:keep])
                    module = f"{head}.{node.module}" if node.module else head
                else:
                    module = node.module or ""
                if any(alias.name == "*" for alias in node.names) and (
                    module == "ludics" or module.startswith("ludics.")
                ):
                    # No module of the package writes one, and what it brings in is the source
                    # module's __all__, which this does not evaluate: refused, not guessed.
                    raise Refusal(f"{path}:{node.lineno}: `from {module} import *` is unsupported: name the imports")
                names.add(module)
                names.update(f"{module}.{alias.name}" for alias in node.names)
        files: set[str] = set()
        for name in names:
            if name == "ludics" or name.startswith("ludics."):
                files.update(self.with_packages(name))
        files.discard(path)
        self.parsed[path] = files
        return files

    def entry_file(self, dotted: str) -> str:
        """The file `python -m <dotted>` runs, for the one shape the guards' shims use:
        `-m ludics.<name>`, a regular package with a __main__.py file. Any other target is refused
        as unsupported rather than resolved."""
        parts = dotted.split(".")
        base = "lib/" + "/".join(parts)
        if (
            len(parts) != 2
            or not os.path.isfile(os.path.join(self.root, base, "__init__.py"))
            # What Python selects for <name>.__main__: a __main__/ package would shadow the file,
            # a plain __main__/ directory does not.
            or self.module_file(dotted + ".__main__") != base + "/__main__.py"
        ):
            raise Refusal(
                f"-m {dotted} is unsupported: the only -m form read is -m ludics.<name>, "
                "a package with an __init__.py and a __main__.py file"
            )
        return base + "/__main__.py"

    def of(self, roots: list[tuple[str, str]]) -> dict[str, str]:
        """Every file of the closure, mapped to how it came in: its root's reason, or its importer."""
        # Breadth first from the roots in order, so a file is reported as imported by the file
        # nearest a root that imports it, and the report does not change with the walk's order.
        found: dict[str, str] = {}
        todo: deque[tuple[str, str]] = deque(roots)
        for root, _ in roots:
            dotted = ".".join(PurePosixPath(root).relative_to("lib").with_suffix("").parts)
            todo.extend((package, f"a package enclosing {root}") for package in self.with_packages(dotted)[:-1])
        while todo:
            path, how = todo.popleft()
            if path in found:
                continue
            found[path] = how
            todo.extend((f, f"imported by {path}") for f in sorted(self.imports(path)) if f not in found)
        return found


def judge(root: str, guards: list[Guard]) -> tuple[list[str], list[str]]:
    closure = Closure(root)
    passed: list[str] = []
    uncovered: list[str] = []
    for guard in guards:
        if not guard.trigger:
            continue
        covered = git_ls(root, guard.trigger + guard.reads, others=True)
        tracked = sorted(git_ls(root, guard.trigger, others=False))
        roots: list[tuple[str, str]] = []
        if guard.command.startswith("lib/") and guard.command.endswith(".py"):
            if not os.path.isfile(os.path.join(root, guard.command)):
                raise Refusal(f"{guard.name}: its command {guard.command} is not a file in {root}")
            roots.append((guard.command, "the guard's own module"))
        # A deleted file is still tracked until the deletion is staged: only what is on disk counts.
        on_disk = [p for p in tracked if os.path.isfile(os.path.join(root, p))]
        for script in (p for p in on_disk if p.endswith(".sh")):
            for module in entry_modules(root, script):
                try:
                    entry = closure.entry_file(module)
                except Refusal as e:
                    raise Refusal(f"{guard.name}: {script}: {e}") from e
                roots.append((entry, f"run by {script} as -m {module}"))
        roots.extend((p, "named by the trigger") for p in on_disk if p.startswith("lib/") and p.endswith(".py"))
        if not roots:
            continue
        found = closure.of(roots)
        missing = sorted(p for p in found if p not in covered)
        uncovered.extend(f"{guard.name}: {p}, {found[p]}, is not matched by its trigger" for p in missing)
        if not missing:
            passed.append(f"{guard.name}: {len(found)} files of its import closure, all matched by its trigger")
    return passed, uncovered


def main() -> int:
    parser = argparse.ArgumentParser(prog="guard-import-closure.py")
    parser.add_argument("--root", required=True, help="the checkout the guard table describes")
    args = parser.parse_args()
    try:
        passed, uncovered = judge(args.root, read_table(sys.stdin.read()))
    except Refusal as e:
        print(f"guard-import-closure: {e}", file=sys.stderr)
        return 2
    for line in passed:
        print(f"PASS: {line}")
    for line in uncovered:
        print(f"FAIL: {line}")
    return 1 if uncovered else 0


if __name__ == "__main__":
    sys.exit(main())

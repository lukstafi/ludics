"""Pin each preflight guard's trigger to the import closure of the lib/ code it runs (#1540).

Usage: scripts/py scripts/guard-import-closure.py --root DIR < <(scripts/preflight.sh guards)

scripts/preflight.sh's GUARDS table names by hand which changed files make each guard due. A guard
whose suite imports a module its trigger does not match is skipped by preflight when only that
module changed, and CI finds the red instead: #1420 added `from ludics.tests import
test_checkprompts_cli` to the second prompt suite, nobody widened its trigger, and #1444 was the
fix. This reads the table (`name<TAB>command<TAB>trigger` per line, as `preflight.sh guards`
prints it) and refuses a trigger that does not match every file of its guard's closure.

ROOTS. A guard's roots are its command when that is a module under lib/ (run as `scripts/py -m
unittest <module>`), and every lib/**/*.py its own trigger matches: a trigger that names a lib
module says the suite runs it -- the prompt suites run check-prompts.sh, whose package is in their
trigger -- so that module's imports are the suite's inputs too. A guard with an empty trigger has
no file trigger by design (it runs under --guards all or by name) and is not judged.

THE CLOSURE is the roots, the `__init__.py` of every package enclosing each of them (the import
system runs those first), and, repeatedly, every file of the `ludics` package that a file already
in it imports.

BOUNDARY: what this reads, and nothing else --
  - `import ludics...` and `from ludics... import X` statements, absolute or relative, anywhere in
    a file's syntax tree (a function-local import, such as check-prompts' lazy brief-template
    import, counts: it runs when its branch does); `X` counts as a module when lib/ holds one by
    that name, and the module and each package above it resolve to the file lib/ holds for them;
  - names outside the `ludics` package (the standard library: the rewrite imports nothing else).
It does NOT read: a dynamic import (importlib, `__import__`; lib/ has none today), a subprocess a
suite starts other than through a lib module its trigger names, or a non-Python input (a
SKILL.md, a live script a suite reads) -- those stay the table's hand-kept part, which
scripts/test-preflight.sh's behaviour cases hold. A file that does not parse is a refusal (exit
2), not a pass.

MATCHING is git's: the trigger's pathspecs go to `git ls-files` in DIR (which must be a git work
tree), with the pathspec-mode variables unset as preflight.sh unsets them, so a `*` crosses `/`
here exactly as it does when preflight decides a guard is due.

Exit 0 when every closure is covered, printing one line per judged guard; 1 naming each uncovered
file, the guard and the file that imports it; 2 on a usage error, a table line that is not three
fields, a file that does not parse, or a DIR git cannot list.
"""

import argparse
import ast
import os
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


def read_table(text: str) -> list[Guard]:
    guards: list[Guard] = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split("\t")
        if len(fields) != 3:
            raise Refusal(f"guard table line {number} is not name<TAB>command<TAB>trigger: {line!r}")
        guards.append(Guard(fields[0], fields[1], tuple(fields[2].split())))
    if not guards:
        raise Refusal("the guard table is empty: there is nothing to judge")
    return guards


def git_ls(root: str, specs: tuple[str, ...]) -> set[str]:
    env = {k: v for k, v in os.environ.items() if k not in PATHSPEC_VARS}
    done = subprocess.run(
        ["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *specs],
        env=env, capture_output=True, check=False,
    )
    if done.returncode != 0:
        raise Refusal(f"git ls-files failed in {root}: {done.stderr.decode(errors='replace').strip()}")
    return {p for p in done.stdout.decode().split("\0") if p}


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
            with open(os.path.join(self.root, path), encoding="utf-8") as f:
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
                names.add(module)
                names.update(f"{module}.{alias.name}" for alias in node.names if alias.name != "*")
        files: set[str] = set()
        for name in names:
            if name == "ludics" or name.startswith("ludics."):
                files.update(self.with_packages(name))
        files.discard(path)
        self.parsed[path] = files
        return files

    def of(self, roots: list[str]) -> dict[str, str]:
        """Every file of the closure, mapped to the file that brought it in ('' for a root)."""
        # Breadth first from the roots in order, so a file is reported as imported by the file
        # nearest a root that imports it, and the report does not change with the walk's order.
        found: dict[str, str] = {}
        todo: deque[tuple[str, str]] = deque()
        for root in roots:
            todo.append((root, ""))
        for root in roots:
            dotted = ".".join(PurePosixPath(root).relative_to("lib").with_suffix("").parts)
            todo.extend((package, root) for package in self.with_packages(dotted)[:-1])
        while todo:
            path, by = todo.popleft()
            if path in found:
                continue
            found[path] = by
            todo.extend((f, path) for f in sorted(self.imports(path)) if f not in found)
        return found


def judge(root: str, guards: list[Guard]) -> tuple[list[str], list[str]]:
    closure = Closure(root)
    passed: list[str] = []
    uncovered: list[str] = []
    for guard in guards:
        if not guard.trigger:
            continue
        covered = git_ls(root, guard.trigger)
        roots = sorted(p for p in covered if p.startswith("lib/") and p.endswith(".py"))
        if guard.command.startswith("lib/") and guard.command.endswith(".py"):
            if not os.path.isfile(os.path.join(root, guard.command)):
                raise Refusal(f"{guard.name}: its command {guard.command} is not a file in {root}")
            roots.insert(0, guard.command)
        if not roots:
            continue
        found = closure.of(roots)
        missing = sorted(p for p in found if p not in covered)
        for path in missing:
            by = found[path] or "(a root)"
            uncovered.append(f"{guard.name}: {path}, imported by {by}, is not matched by its trigger")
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

"""Print the commands selected by the checkout's suite map (#1825).

Recognised forms (closed). Read only checkprompts.suitemap's validated fenced
paragraphs: module paths, module.py:NAME and the literal issue-wave/templates/
key over exact suite paths, section substrings or argument-free globs. No other
Markdown or call graph is inferred. Also select edited suites themselves and
both package guards for lib/. Report every otherwise uncovered path.

--base compares committed blobs from the merge base to --head (default HEAD),
including both sides of renames. --paths takes literal checkout-relative names.
Narrow only regular-file edits with both blobs. Python parts are unique, whole
top-level AST statement lines, including decorators. The remaining bytes and
part order must agree. For run_verb, also take the modules in changed literal
match arms' direct module.function(...) calls, even on a whole-module edit.
No alias or import resolution. The fixture register marks CI-only runs and
the wave brief supplies the lock for scripts/test-wake-lab.sh.
Fleet sections require suitecalls' exact column-zero headers in SECTIONS order
and a standalone closing } completing the group under bash -n. Everything
between groups, setup, helpers and SECTIONS itself is shared. Ambiguity selects
the whole file. This reports selection only, never coverage or green carry.
"""

import ast
import os
import shlex
from dataclasses import dataclass

from ludics import cli, proc
from ludics.checkprompts import suitemap as sm
from ludics.checkprompts.bytes_view import lat, u
from ludics.checkprompts.registers import platforms_of
from ludics.checkprompts.tree import Report, Tree
from ludics.fleetworker.suitecalls import SECTION
from ludics.prreview.core import shell_quote

FLEET = "issue-wave/scripts/test-fleet-worker.sh"
DISPATCH = "fleetworker/__main__.py:run_verb"
UNITS = sm.PACKAGE + "/tests/"
USAGE = "usage: scripts/py -m ludics.owed (--base REF [--head REF] | --paths PATH ...)"


def git(*args: str) -> str:
    result = proc.run_tool("git", args)
    if result.rc:
        cli.exit_with(2, shlex.join(["git", *args]), "failed:", result.stderr.strip())
    return result.stdout


@dataclass(frozen=True)
class Change:
    path: str
    blobs: tuple[str, str] | None = None

    def sources(self) -> tuple[str, str]:
        assert self.blobs is not None
        old, new = self.blobs
        return lat(git("cat-file", "blob", old)), lat(git("cat-file", "blob", new))


def changes(args: list[str]) -> list[Change]:
    if len(args) >= 2 and args[0] == "--paths":
        return [Change(lat(path)) for path in args[1:]]
    if len(args) not in (2, 4) or args[0] != "--base" or (len(args) == 4 and args[2] != "--head"):
        cli.exit_with(2, USAGE)
    base, head = [
        git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
        for ref in (args[1], args[3] if len(args) == 4 else "HEAD")
    ]
    start = git("merge-base", base, head).strip()
    raw = git("diff", "--raw", "-z", "--no-abbrev", "--no-renames", "--ignore-submodules=none",
              start, head, "--")
    fields = iter(raw.split("\0")[:-1])
    result: list[Change] = []
    for meta, path in zip(fields, fields, strict=True):
        mode, new_mode, old, new, status = meta[1:].split()
        narrow = status == "M" and mode == new_mode and mode.startswith("100")
        result.append(Change(lat(path), (old, new) if narrow else None))
    return result


# Comparing the text outside named spans on BOTH sides catches deletions, and
# never has to guess which side of a boundary owns a zero-length diff hunk.
type Spans = dict[str, tuple[int, int]]


def confined(old: str, new: str, before: Spans, after: Spans) -> list[str]:
    if list(before) != list(after):
        return []
    changed: list[str] = []
    i = j = 0
    for name, (a, b) in before.items():
        c, d = after[name]
        if old[i:a] != new[j:c]:
            return []
        if old[a:b] != new[c:d]:
            changed.append(name)
        i, j = b, d
    return changed if old[i:] == new[j:] else []


def parts(source: str, module: str, mapping: sm.SuiteMap) -> Spans:
    try:
        body = ast.parse(source.encode("latin1")).body
    except (SyntaxError, ValueError):
        return {}
    offsets = [0] + [i + 1 for i, c in enumerate(source) if c == "\n"] + [len(source)]
    spans: Spans = {}
    last = 0
    for node in body:
        first = node.lineno
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.decorator_list:
            first = node.decorator_list[0].lineno
        if first <= last or node.end_lineno is None or node.end_lineno >= len(offsets):
            return {}  # statements sharing a line cannot be separated by line
        last = node.end_lineno
        keys = {module + ":" + name for name in sm.bindings(node)} & mapping.keys()
        if len(keys) > 1 or keys & spans.keys():
            return {}
        for key in keys:
            spans[key] = offsets[first - 1], offsets[last]
    return spans


def arms(source: str) -> set[tuple[str, frozenset[str]]]:
    lines = source.split("\n")
    result: set[tuple[str, frozenset[str]]] = set()
    try:
        body = ast.parse(source.encode("latin1")).body
    except (SyntaxError, ValueError):
        return result
    for node in body:
        if not isinstance(node, ast.FunctionDef) or node.name != "run_verb":
            continue
        for statement in node.body:
            if not isinstance(statement, ast.Match):
                continue
            for case in statement.cases:
                pattern = case.pattern
                if not isinstance(pattern, ast.MatchValue):
                    continue
                modules = {
                    f"fleetworker/{call.func.value.id}.py"
                    for call in ast.walk(case)
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name)
                }
                text = "\n".join(lines[pattern.lineno - 1:case.body[-1].end_lineno])
                # The same literal can have guarded arms before its fallback.
                result.add((text, frozenset(modules)))
    return result


def module_keys(change: Change, module: str, mapping: sm.SuiteMap) -> list[str]:
    if not change.blobs or not any(k.startswith(module + ":") for k in mapping):
        return [module]
    old, new = change.sources()
    keys = confined(old, new, parts(old, module, mapping), parts(new, module, mapping)) or [module]
    if module == DISPATCH.split(":")[0]:
        called = {name for _, modules in arms(old) ^ arms(new) for name in modules}
        keys.extend(sorted(called & mapping.keys()))
    return keys


def sections(source: str) -> Spans:
    names = sm.section_names(source)
    headers = list(SECTION.finditer(source))
    if not isinstance(names, list) or [m[1] for m in headers] != names or len(set(names)) != len(names):
        return {}
    spans: Spans = {}
    for i, header in enumerate(headers):
        start = header.end()
        limit = headers[i + 1].start() if i + 1 < len(headers) else len(source)
        if source[start:start + 1] != "\n":
            return {}
        # A section itself can contain functions, brace groups and here-docs.
        # Parse the body as an if branch, without executing it. A previous
        # "} # comment" closing the section would be an unmatched brace here,
        # not permission to swallow a following shared helper's closing brace.
        end = source.find("\n}\n", start, limit)
        while end != -1:
            group = ("if :; then" + source[start:end] + "\nfi\n").encode("latin1")
            parsed = proc.run_tool("bash", ["--noprofile", "--norc", "-n"], stdin=group, env={"PATH": os.defpath})
            if not parsed.rc and not parsed.stderr:
                spans[header[1]] = start, end
                break
            end = source.find("\n}\n", end + 2, limit)
        else:
            return {}
    return spans


def fleet_sections(change: Change, tree: Tree) -> list[str]:
    names = sm.sections(tree, FLEET)
    if change.blobs and isinstance(names, list):
        old, new = change.sources()
        changed = confined(old, new, sections(old), sections(new))
        if all(name in names and not name.startswith("-") for name in changed):
            return changed
    return []


def commands(diff: list[Change], tree: Tree, mapping: sm.SuiteMap) -> list[str]:
    known = set(sm.suites(tree))
    runs: dict[str, set[str]] = {}
    notes: list[str] = []
    package = False

    def add(path: str, *args: str) -> None:
        # An unqualified run subsumes every section selection for that suite.
        if not args or path not in runs:
            runs[path] = set(args)
        elif runs[path]:
            runs[path].update(args)

    for change in diff:
        path = change.path
        package |= path.startswith("lib/")
        if path == FLEET and path in known:
            selected = fleet_sections(change, tree)
            names = shlex.join([u(name) for name in selected]) if selected else "all sections"
            notes.append(f"# {FLEET} changed: {names}")
            add(path, *selected)
        elif path in known:
            add(path)
        elif path.startswith(sm.TEMPLATES) and sm.TEMPLATES in mapping:
            for run in mapping[sm.TEMPLATES]:
                add(*run)
        elif path.startswith(sm.PACKAGE + "/") and (module := path[len(sm.PACKAGE) + 1:]) in mapping:
            for key in module_keys(change, module, mapping):
                for run in mapping[key]:
                    add(*run)
        else:
            notes.append("# no suite mapping: " + shell_quote(u(path)))

    result = notes
    if package:
        result += ["npx --yes pyright@1.1.414", "scripts/py scripts/run-python-tests.py --all"]
    for path, args in sorted(runs.items()):
        if path.startswith(UNITS):
            module = "ludics.tests." + u(path[len(UNITS):-3])
            if package:
                result.append("# included in --all: " + shell_quote(module))
            else:
                result.append(shlex.join(["scripts/py", "-m", "unittest", module]))
            continue
        platforms = platforms_of(path)
        if "macos" not in platforms:
            result.append(f"# CI ({', '.join(platforms)}): " + shell_quote(u(path)))
            continue
        if path == "scripts/test-wake-lab.sh":
            result.append(f"# {path} requires bg-run.sh spawn and the wave's host-local lock (see wave brief)")
            continue
        prefix = ["scripts/run-bash32.sh"]
        if path.endswith(".py"):
            prefix.append("python3")
        elif path == "ship-pr/scripts/test-post-merge-cleanup.sh":
            prefix = ["env", "SHIP_PR_TEST_JOBS=4", *prefix]
        result.append(shlex.join([*prefix, u(path), *sorted(u(arg) for arg in args)]))
    return result


def run(args: list[str]) -> int:
    tree = Tree(os.getcwd())
    diff = changes(args)
    mapping = sm.read_suite_map(Report(actions=False), tree)
    if mapping is None:
        cli.exit_with(2, "invalid suite map, no commands selected")
    for line in commands(diff, tree, mapping):
        cli.say(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli.main("owed", run))

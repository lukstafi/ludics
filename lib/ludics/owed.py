"""Print the commands selected by the checkout's suite map (#1825).

Recognised forms (closed). Read only checkprompts.suitemap's validated fenced
paragraphs: module paths, module.py:NAME, the literal issue-wave/templates/ key
and suitemap.FILES over exact suite paths, section substrings or argument-free
globs, and for a path these leave uncovered the triggers that
`scripts/preflight.sh guards` prints. No other Markdown or call graph is inferred. Also select edited suites
themselves and, for lib/, pyright with a note on the unit modules, whose full run is CI's, and ahead of those the option
classification for any prreview/ path, whether or not its options changed.
Report every otherwise uncovered path: a *.py below lib/ludics/tests/ that is no
test_*.py is a helper of the unit modules alone (test_owed.py holds every suite
outside that directory to importing none).

--base compares committed blobs from the merge base to --head (default HEAD),
including both sides of renames. With --head left out, one line says that tracked
files have uncommitted changes, staged or not, which are not read. --paths takes literal checkout-relative names.
Narrow only regular-file edits with both blobs. Python parts are unique, whole
top-level AST statement lines, including decorators. The remaining bytes and
part order must agree. For run_verb, also take the modules in changed match
arms' direct module.function(...) calls, even on a whole-module edit. An arm's
pattern is one value or an or-pattern of values only.
In fleetworker/config.py the parts Config and load_config narrow only together: one new bare `name: str`, its
Config keyword from _or_default/_unset_default(env, "KEY", default) or
env.get("KEY", default), and optionally a new DEFAULT_NAME string assignment
used there. Require one modified mapped module with a direct .name load in
its new blob. Include that module's whole line. This does not look through
getattr, infer receiver types or search unchanged files for other readers.
No alias or import resolution. The fixture register marks CI-only runs.
Fleet sections require suitecalls' exact column-zero headers in SECTIONS order
and a standalone closing } completing the group under bash -n. Everything
between groups, setup, helpers and SECTIONS itself is shared. Ambiguity selects
the whole file. A whole selection of a file that has parts says what forced it:
the first line outside them that differs (the old version's, said so, when text was only
deleted), or why the two versions have no parts to compare. One note names the suites
that sweep the checkout and read a changed path, by the scopes in sweepers().
This reports selection only, never coverage or green carry.
"""

import ast
import os
import re
import shlex
from dataclasses import dataclass
from fnmatch import fnmatchcase

from ludics import cli, proc
from ludics.checkmkdir.__main__ import kind_of
from ludics.checkprompts import suitemap as sm
from ludics.checkprompts.bytes_view import lat, u
from ludics.checkprompts.registers import platforms_of
from ludics.checkprompts.tree import Report, Tree
from ludics.fleetworker.suitecalls import SECTION
from ludics.prreview.core import shell_quote

FLEET = "issue-wave/scripts/test-fleet-worker.sh"
DISPATCH = "fleetworker/__main__.py:run_verb"
CONFIG = "fleetworker/config.py"
CONFIG_PARTS = [CONFIG + ":Config", CONFIG + ":load_config"]
UNITS = sm.PACKAGE + "/tests/"
# Unquoted, so the pasting shell expands it: the count is the running box's.
JOBS = '--jobs "$(scripts/py scripts/run-python-tests.py --print-jobs)"'
# Two lines: an interactive zsh reads a trailing comment as arguments.
# The map names shell suites first: a module's own unit module is the author's to add.
# No quote, bracket or operator: an interactive zsh may read the line as a command.
UNIT_NOTE = "# also the unit modules the change reaches, by run-python-tests.py --modules, and CI runs the full set"
CARRY_NOTE = ("# this list selects runs and does not show that an earlier green carries: that is judged"
              " by whole file, as Which green counts in the brief says")
# The suites with a case that judges the checkout's own files, each by its own scope (sweepers()
# below). None is a command here: preflight.sh runs each when due but test-wake-lab.sh, whose case
# looks for a hardware address. What a reader needs is that their greens do not carry over an edit
# to a file they sweep.
SWEEPS = tuple(f"scripts/test-{name}.sh" for name in (
    "check-bidi-controls", "check-jq-shapes", "check-mkdir-claims", "check-parse-guards", "check-ps-pipes",
    "check-scratch-dirs", "suite-foot", "wake-lab"))
SWEEP_NOTE = ("# these suites sweep a changed file, so no green of theirs carries over this"
              " (preflight.sh runs all but test-wake-lab.sh): ")
SCRIPTS = r"(?:[^/]+/)?scripts/[^/]+\.sh"
SHELL_TESTS = r"(?:(?:[^/]+/)?scripts|[^/]+/hooks)/test-[^/]+\.sh"
SCRATCH = SCRIPTS + (r"|ship-pr/hooks/[^/]+\.sh|(?:(?:[^/]+/)?scripts|ship-pr/hooks)/test-[^/]+\.py"
                     r"|lib/ludics/tests/[^/]+\.py")
OPTIONS = ["# quick first check for a new pr-review option:",
           "scripts/py -m unittest ludics.tests.test_prreview_pathargs"]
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


def outside(old: str, new: str, before: Spans, after: Spans) -> tuple[str, str, int]:
    """What differs outside the spans, the version holding that text (the old one for a deletion) and
    its line there; empty when only spans differ."""
    if list(before) != list(after):
        return "its two versions do not hold the same parts in the same order", new, 0
    i = j = 0
    for (a, b), (c, d) in zip([*before.values(), (len(old), len(old))],
                              [*after.values(), (len(new), len(new))], strict=True):
        was, now = old[i:a], new[j:c]
        if was != now:
            same = len(os.path.commonprefix([was, now]))
            if was[same:].endswith(now[same:]):  # the new version holds none of the differing text
                line = old.count("\n", 0, i + same) + 1
                return f"line {line} of the old version, deleted, is outside its parts", old, line
            line = new.count("\n", 0, j + same) + 1
            return f"line {line} is outside its parts", new, line
        i, j = b, d
    return "", new, 0


def confined(old: str, new: str, before: Spans, after: Spans) -> list[str]:
    if outside(old, new, before, after)[0]:
        return []
    return [name for name, (a, b) in before.items() if old[a:b] != new[slice(*after[name])]]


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
                alternatives = pattern.patterns if isinstance(pattern, ast.MatchOr) else [pattern]
                if not all(isinstance(p, ast.MatchValue) for p in alternatives):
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


def config_field(old: str, new: str) -> str | None:
    """Removing just the new field, keyword and optional default must recover the old module."""
    before = ast.parse(old.encode("latin1"))
    after = ast.parse(new.encode("latin1"))
    classes = [n for n in after.body if isinstance(n, ast.ClassDef) and n.name == "Config"]
    loaders = [n for n in after.body if isinstance(n, ast.FunctionDef) and n.name == "load_config"]
    if len(classes) != 1 or len(loaders) != 1:
        return None
    match loaders[0].body[-1]:
        case ast.Return(value=ast.Call(func=ast.Name(id="Config"), keywords=keywords)):
            pass
        case _:
            return None
    existing = {name for c in before.body if isinstance(c, ast.ClassDef) and c.name == "Config"
                for stmt in c.body for name in sm.bindings(stmt)}
    fields = [stmt for stmt in classes[0].body if isinstance(stmt, ast.AnnAssign)
              and isinstance(stmt.target, ast.Name) and stmt.target.id not in existing]
    match fields:
        case [ast.AnnAssign(target=ast.Name(id=name), annotation=ast.Name(id="str"), value=None)]:
            classes[0].body.remove(fields[0])
        case _:
            return None
    added = [k for k in keywords if k.arg == name]
    if len(added) != 1:
        return None
    keywords.remove(added[0])
    match added[0].value:
        case ast.Call(func=ast.Name(id="_or_default" | "_unset_default"),
                      args=[ast.Name(id="env"), ast.Constant(value=str()), default], keywords=[]):
            pass
        case ast.Call(func=ast.Attribute(value=ast.Name(id="env"), attr="get"),
                      args=[ast.Constant(value=str()), default], keywords=[]):
            pass
        case _:
            return None
    removed: list[ast.stmt | ast.keyword] = [fields[0], added[0]]
    if isinstance(default, ast.Name) and default.id == "DEFAULT_" + name.upper():
        constants = [n for n in after.body if default.id in sm.bindings(n)]
        match constants:
            case [ast.Assign(targets=[ast.Name()], value=ast.Constant(value=str()))]:
                after.body.remove(constants[0])
                removed.append(constants[0])
            case _:
                return None
    elif not isinstance(default, ast.Constant) or not isinstance(default.value, str):
        return None
    if ast.dump(before) != ast.dump(after):
        return None
    lines = new.split("\n")
    for node in sorted(removed, key=lambda n: n.lineno, reverse=True):
        del lines[node.lineno - 1:node.end_lineno]
    return name if "\n".join(lines) == old else None


def config_keys(old: str, new: str, diff: list[Change], mapping: sm.SuiteMap) -> list[str]:
    try:
        field = config_field(old, new)
        if field and all(key in mapping for key in CONFIG_PARTS):
            readers: list[str] = []
            for change in diff:
                if not change.blobs or not change.path.startswith(sm.PACKAGE + "/"):
                    continue
                module = change.path[len(sm.PACKAGE) + 1:]
                if module == CONFIG or module not in mapping:
                    continue
                source = change.sources()[1]
                if any(isinstance(n, ast.Attribute) and n.attr == field and isinstance(n.ctx, ast.Load)
                       for n in ast.walk(ast.parse(source.encode("latin1")))):
                    readers.append(module)
            if len(readers) == 1:
                return [*CONFIG_PARTS, *readers]
    except (SyntaxError, ValueError):
        pass
    return [CONFIG]


def module_keys(change: Change, module: str, mapping: sm.SuiteMap, diff: list[Change] | None = None) -> list[str]:
    if not change.blobs or not any(k.startswith(module + ":") for k in mapping):
        return [module]
    old, new = change.sources()
    keys = confined(old, new, parts(old, module, mapping), parts(new, module, mapping)) or [module]
    if module == CONFIG and {module, *CONFIG_PARTS} & {*keys}:
        return config_keys(old, new, diff or [], mapping)
    if module == DISPATCH.split(":")[0]:
        called = {name for _, modules in arms(old) ^ arms(new) for name in modules}
        keys.extend(sorted(called & mapping.keys()))
    return keys


def why_whole(change: Change, module: str, mapping: sm.SuiteMap) -> str:
    """What forced the whole line of a module that has parts."""
    if not change.blobs:
        return "it has no edit in place to narrow by, as with --paths or a new file"
    old, new = change.sources()
    why, source, line = outside(old, new, parts(old, module, mapping), parts(new, module, mapping))
    if not why:  # confined to the parts, so CONFIG_PARTS in another form than config_field's
        return "Config or load_config changed by more than one new field with one reader"
    try:
        ast.parse(new.encode("latin1"))
        body = ast.parse(source.encode("latin1")).body
    except (SyntaxError, ValueError):
        return "it does not parse"
    names = {name for node in body if line and node.lineno <= line <= (node.end_lineno or 0)
             for name in sm.bindings(node)}
    return ", ".join([why, *sorted(names)])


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


def fleet_sections(change: Change, tree: Tree) -> tuple[list[str], str]:
    """The sections the change is confined to, or none and what forced the whole suite."""
    names = sm.sections(tree, FLEET)
    if not change.blobs:
        return [], "it has no edit in place to narrow by, as with --paths or a new file"
    if isinstance(names, list):
        old, new = change.sources()
        before, after = sections(old), sections(new)
        changed = confined(old, new, before, after)
        if not changed:
            return [], outside(old, new, before, after)[0]
        if all(name in names and not name.startswith("-") for name in changed):
            return changed, ""
    return [], "its sections are not the ones SECTIONS names"


def ask(tree: Tree, script: str, word: str) -> list[str]:
    """What the script prints for a read-only word; nothing from a checkout without the script."""
    if not tree.is_file(script):
        return []
    result = proc.run_tool("bash", [script, word])
    if result.rc:
        cli.exit_with(2, script, word, "failed:", result.stderr.strip())
    return result.stdout.splitlines()


def guards(tree: Tree, path: str) -> list[str]:
    """The guards of preflight.sh whose triggers or reads, git pathspecs, match the path."""
    return [row[0] for row in (line.split("\t") for line in ask(tree, "scripts/preflight.sh", "guards"))
            if any(fnmatchcase(path, spec) for spec in " ".join(row[2:]).split())]


def sweepers(change: Change, tree: Tree, guarded: list[str]) -> set[str]:
    """The SWEEPS whose own case on the checkout reads the path; guarded: check-parse-guards.sh's own list."""
    path = change.path
    data = change.sources()[1].encode("latin1") if change.blobs else tree.read_bytes(path) or b""
    kind = kind_of(path, data)
    test = bool(re.fullmatch(SHELL_TESTS, path))
    return {suite for suite, reads in zip(SWEEPS, (
        True, bool(re.fullmatch(SCRIPTS, path)), bool(kind), test or path in guarded, kind == "shell",
        bool(re.fullmatch(SCRATCH, path)), test, True), strict=True) if reads}


def commands(diff: list[Change], tree: Tree, mapping: sm.SuiteMap) -> list[str]:
    known = set(sm.suites(tree))
    runs: dict[str, set[str]] = {}
    notes: list[str] = []
    package = options = False

    def add(path: str, *args: str) -> None:
        # An unqualified run subsumes every section selection for that suite.
        if not args or path not in runs:
            runs[path] = set(args)
        elif runs[path]:
            runs[path].update(args)

    for change in diff:
        path = change.path
        package |= path.startswith("lib/")
        options |= path.startswith(sm.PACKAGE + "/prreview/")
        key = sm.TEMPLATES if path.startswith(sm.TEMPLATES) else path
        if path == FLEET and path in known:
            selected, why = fleet_sections(change, tree)
            names = shlex.join([u(name) for name in selected]) if selected else "all sections, " + why
            notes.append(f"# {FLEET} changed: {names}")
            add(path, *selected)
        elif path in known:
            add(path)
        elif key in (sm.TEMPLATES, *sm.FILES) and key in mapping:
            for run in mapping[key]:
                add(*run)
        elif path.startswith(sm.PACKAGE + "/") and (module := path[len(sm.PACKAGE) + 1:]) in mapping:
            keys = module_keys(change, module, mapping, diff)
            if module in keys and any(k.startswith(module + ":") for k in mapping):
                notes.append(f"# whole file {path}: {why_whole(change, module, mapping)}")
            for part in keys:
                for run in mapping[part]:
                    add(*run)
        elif path.startswith(UNITS) and path.endswith(".py") and not path.startswith(UNITS + "test_"):
            notes.append(f"# only unit modules import helper {shell_quote(u(path))}, and CI runs them all")
        elif not path.startswith(sm.PACKAGE + "/") and (due := guards(tree, path)):
            notes.append(f"# only guards of preflight.sh cover {shell_quote(u(path))}: {' '.join(due)}")
        else:
            notes.append("# no suite mapping: " + shell_quote(u(path)))

    result = notes
    if options:
        result += OPTIONS
    if package:
        result += ["npx --yes pyright@1.1.414", UNIT_NOTE]
    for path, args in sorted(runs.items()):
        if path.startswith(UNITS):
            module = "ludics.tests." + u(path[len(UNITS):-3])
            result.append(shlex.join(["scripts/py", "-m", "unittest", module]))
            continue
        platforms = platforms_of(path)
        if "macos" not in platforms:
            result.append(f"# CI ({', '.join(platforms)}): " + shell_quote(u(path)))
            continue
        prefix = ["scripts/run-bash32.sh"]
        if path.endswith(".py"):
            prefix.append("python3")
        elif path == "ship-pr/scripts/test-post-merge-cleanup.sh":
            prefix = ["env", "SHIP_PR_TEST_JOBS=4", *prefix]
        words = [shlex.join([*prefix, u(path)]), *([JOBS] if path == FLEET else []),
                 *sorted(shlex.quote(u(arg)) for arg in args)]
        result.append(" ".join(words))
    guarded = ask(tree, "scripts/check-parse-guards.sh", "--also-guarded") if diff else []
    if swept := set[str]().union(*(sweepers(change, tree, guarded) for change in diff)):
        result.append(SWEEP_NOTE + " ".join(sorted(swept)))
    return [*result, CARRY_NOTE] if diff else result


def run(args: list[str]) -> int:
    tree = Tree(os.getcwd())
    diff = changes(args)
    mapping = sm.read_suite_map(Report(actions=False), tree)
    if mapping is None:
        cli.exit_with(2, "invalid suite map, no commands selected")
    if args[0] == "--base" and len(args) == 2:
        # Two reads: an edit staged and then undone in the working tree alone is no difference from HEAD there.
        unread = sorted({path for against in (["--cached", "HEAD"], []) for path in
                         git("diff", "--name-only", "-z", *against, "--").split("\0")[:-1]})
        if unread:
            cli.say(f"# uncommitted changes were not read, in {shell_quote(u(lat(unread[0])))}"
                    + (f" and {len(unread) - 1} more" if len(unread) > 1 else ""))
    for line in commands(diff, tree, mapping):
        cli.say(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli.main("owed", run))

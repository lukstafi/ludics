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
the whole file. A # note says only what was computed here: for a whole selection of a
file that has parts, the old and new line where the versions first differ outside them,
never which edit that was. One fixed note names the suites that judge the checkout.
The suites a Mac runs under Bash 3.2 are one command of run-bash32.sh, side by side when
there are several (#217). A line that ends in a backslash goes on in the next one.
This reports selection only, never coverage or green carry.
"""

import ast
import os
import shlex
from dataclasses import dataclass
from fnmatch import fnmatchcase

from ludics import cli, proc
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
BASH32 = "scripts/run-bash32.sh"
# Unquoted, so the pasting shell expands it: the count is the running box's.
JOBS = '--jobs "$(scripts/py scripts/run-python-tests.py --print-jobs)"'
# Two lines: an interactive zsh reads a trailing comment as arguments.
# The map names shell suites first: a module's own unit module is the author's to add.
# No quote, bracket or operator in any note's fixed text: an interactive zsh may read the line as a command.
UNIT_NOTE = "# also the unit modules the change reaches, by run-python-tests.py --modules, and CI runs the full set"
CARRY_NOTE = ("# this list selects runs and does not show that an earlier green carries: that is judged"
              " by whole file, as Which green counts in the brief says")
# The suites with a case that judges the checkout's own files, each by its guard's scope. The note is
# the same for every diff: a copy of those scopes here would drift from the guards'. None is a command,
# as preflight.sh runs each when due, but test-wake-lab.sh, whose case looks for a hardware address.
SWEEPS = tuple(f"scripts/test-{name}.sh" for name in (
    "check-bidi-controls", "check-jq-shapes", "check-mkdir-claims", "check-parse-guards", "check-ps-pipes",
    "check-scratch-dirs", "suite-foot", "wake-lab"))
SWEEP_NOTE = ("# these suites also judge files across the checkout, so check the scope of each guard before carrying"
              " its green: " + " ".join(SWEEPS))
PREFLIGHT = "scripts/preflight.sh"
UNCOMPARED = "no two versions were compared, as with --paths, a new file or a mode change"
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


def outside(old: str, new: str, before: Spans, after: Spans) -> str:
    """Where the versions first differ outside the spans; empty when only spans differ."""
    if list(before) != list(after):
        return "its two versions do not read as the same parts in the same order"
    i = j = 0
    for (a, b), (c, d) in zip([*before.values(), (len(old), len(old))],
                              [*after.values(), (len(new), len(new))], strict=True):
        if old[i:a] != new[j:c]:
            same = len(os.path.commonprefix([old[i:a], new[j:c]]))
            was, now = (text.count("\n", 0, start + same) + 1 for text, start in ((old, i), (new, j)))
            return f"the versions first differ outside its parts at old line {was}, new line {now}"
        i, j = b, d
    return ""


def confined(old: str, new: str, before: Spans, after: Spans) -> list[str]:
    if outside(old, new, before, after):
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
        return UNCOMPARED
    old, new = change.sources()
    return (outside(old, new, parts(old, module, mapping), parts(new, module, mapping))
            or "Config or load_config changed, not in the one form that narrows")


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
        return [], UNCOMPARED
    if isinstance(names, list):
        old, new = change.sources()
        before, after = sections(old), sections(new)
        changed = confined(old, new, before, after)
        if not changed:
            return [], outside(old, new, before, after)
        if all(name in names and not name.startswith("-") for name in changed):
            return changed, ""
    return [], "its sections are not the ones SECTIONS names"


def guards(tree: Tree, path: str) -> list[str]:
    """The guards of preflight.sh whose triggers or reads, git pathspecs, match the path."""
    if not tree.is_file(PREFLIGHT):
        return []
    result = proc.run_tool("bash", [PREFLIGHT, "guards"])
    if result.rc:
        cli.exit_with(2, PREFLIGHT, "guards failed:", result.stderr.strip())
    return [row[0] for row in (line.split("\t") for line in result.stdout.splitlines())
            if any(fnmatchcase(path, spec) for spec in " ".join(row[2:]).split())]


def quoted(word: str) -> str:
    """The word for a shell line that is itself an argument, whose own quotes are single ones."""
    plain = shlex.quote(word) == word or set("'\"$`\\!") & set(word)
    return shlex.quote(word) if plain else f'"{word}"'


def bash32(lines: list[str]) -> list[str]:
    """One command that runs these shell lines under Bash 3.2, several side by side."""
    if len(lines) < 2:
        return [f"{BASH32} {line}" for line in lines]
    return [" \\\n  ".join([f"{BASH32} {JOBS}", *(shlex.quote(line) for line in lines)])]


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
            names = shlex.join([u(name) for name in selected])
            notes.append(f"# {FLEET} changed: {names}" if selected else f"# {FLEET} changed: all sections, {why}")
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
            notes.append(f"# no suite mapping: {shell_quote(u(path))}, these preflight.sh guards list it: {' '.join(due)}")
        else:
            notes.append("# no suite mapping: " + shell_quote(u(path)))

    result = notes
    if options:
        result += OPTIONS
    if package:
        result += ["npx --yes pyright@1.1.414", UNIT_NOTE]
    mac: list[str] = []
    for path, args in sorted(runs.items()):
        if path.startswith(UNITS):
            module = "ludics.tests." + u(path[len(UNITS):-3])
            result.append(shlex.join(["scripts/py", "-m", "unittest", module]))
            continue
        platforms = platforms_of(path)
        if "macos" not in platforms:
            result.append(f"# CI on {', '.join(platforms)}: " + shell_quote(u(path)))
            continue
        words = [quoted(u(path)), *([JOBS] if path == FLEET else []), *sorted(quoted(u(arg)) for arg in args)]
        if path.endswith(".py"):
            words.insert(0, "python3")
        elif path == "ship-pr/scripts/test-post-merge-cleanup.sh":
            words.insert(0, "env SHIP_PR_TEST_JOBS=4")
        mac.append(" ".join(words))
    result += bash32(mac)
    return [*result, SWEEP_NOTE, CARRY_NOTE] if diff else result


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

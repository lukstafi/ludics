"""Find the suite-map lines that miss a CI job, by running the suites and recording what runs (#2036).

    scripts/py -m ludics.suitetrace run OUT [--row I/N | --only SUITE | --changed BASE] [--jobs K]
    scripts/py -m ludics.suitetrace judge OUT [--only SUITE | --changed BASE]

cijobs.py skips a job of skill-scripts.yml on a pull request when no line of the suite map
(lib/ludics/README.md) sends the changed module there, so a line that is too short hides a broken
change until main's push run. owed.py picks from the same lines the suites and launcher sections a
worker runs before a push (#2103). ``run`` runs each suite of the skippable jobs, and each unit module
(#2182), on a traced clone of HEAD and writes one JSON file per run into OUT; ``judge`` holds this
checkout's map against them and names each line that misses a job, and each run a line leaves out.
.github/workflows/suite-map-weekly.yml runs both, and skill-scripts.yml for the unit modules a pull
request changes (THE CHANGED MODULES).

THE TRACE. HOOK is appended to the clone's ``lib/ludics/__init__.py``, so each interpreter that
imports the package records from its start, in whatever copy of it a suite makes and under whatever
environment. It records each function of the package that is called (``sys.monitoring``, at its first
call), except while a module is being imported, each module that is imported, and each module file that package
code opens as text (registry.py and boardstore.py are sent to a box that way). A module that the commit does not hold is one that
a suite wrote into its copy, and is left out. A trace of file opens alone cannot serve:
every fleet verb imports nearly all of fleetworker/, so it would send every such module to every job
that runs a verb.

THE FILES. A run also records which tracked files of its clone were read, by their access times: each is
set back before the run, and a read moves it. That costs the suite nothing, where a system-call trace
slows it several times over. It shows reads through a link and by any program, a copy of the file among
them, and a file the run replaced or removed counts as read. So does each module that the hook records, in a copy
that git made too. Not seen: any other read of the commit rather
than the file (``git show``, ``git clone``), and of a file that git ignores or a suite makes. The modified time
is set back with it, so git's own index stays fresh and its ``status`` reads no file. Refused (exit 2): a
file system that keeps no access times, or where ``cp`` or Python's copy shares the blocks and reads nothing.

THE BOUNDARY (closed). ``judge`` counts a module as run by a job when, in a suite of that job,
- a function of the module was called, or its file was opened as text; or
- a function that was called names a constant of the module, or names one whose value is built at
  import from the module's functions and constants, through any number of such steps. A constant is a
  plain-name assignment at a module's top level. Names are resolved through the import statements of
  the function's own module, and a name counts whether or not its branch ran. Of imports from the
  package only ``from ludics... import <module or name>``, with or without ``as``, is read, and a module
  with any other (``import ludics...``, a relative or a ``*`` import) is refused, exit 2.
Not seen, and so never reported:
- a module that is only imported, or of which another uses only a class it never calls into;
- a module file run without the package (cache-misses.py loads winargs.py so, run-against-base.sh
  mutants.py), and shell or PowerShell text;
- a part's line (``module.py:NAME``) whose NAME is a constant: the map leaves out the runs that only
  carry such a value. A part that is a function or a class is judged by its calls, but for
  ``owed.CONFIG_PARTS``, which narrow only an added field and take its reader's line too;
- the lines of ``FILES`` and of the templates, which name no module;
- a line that names more than runs, and a job that has the suite's job but not its section;
- the jobs that run for every change below lib/ (PACKAGE_JOBS), and .ps1 suites, which run no Python;
- the suites of the jobs that run on every head (the guards' own), which no line sends anywhere in CI.

THE LEFT OUT. ``judge`` also prints a LEFT OUT line for each line of the map whose module or part a run
reaches, by the same two rules, and which does not select that run: a suite, or one section of it. What nearly
every section reaches is the suite's shared setup and names no section: counting it would make every edit owe
the whole suite. The share that counts as nearly every is the one line of the map's section that SHARE
reads (lib/ludics/README.md); without exactly one the map is invalid, exit 2. A suite without sections has no
shared setup. The share is of all the suite's sections, so when one was not traced to a pass, what is shared is
unknown: a NOT REPORTED line names the suite, and none of its sections is. These lines change no exit status,
as each such suite's job is judged above.

A unit module is left out only of a line whose module it tests, by one of two rules: it reaches the module and
an import statement of its own names it, or it reaches a name that at most FEW unit modules reach, the one
number of the map's section that FEW reads. The rest reach it through another module's code, as nearly all
of them reach cli.py: a break there shows in many of them, and CI runs all of them for any change below lib/.
With a unit module that was not traced to a pass, how many reach a name is unknown, and a NOT REPORTED line
stands for them all.

THE READS. ``owed --carry`` lets a green stand by ``owed.INPUTS``, ``owed.LOADS`` and ``owed.SECTION_READS``. A NOT AN
INPUT line names each file a run read that would not void its green: the tables have no entry for it, and no line
of the map sends the file to the run. It makes the exit status 1, since a green was carried wrongly or would be.
What the trace does not show, and how ``owed`` stays wide there:
- a read of the commit that loads no module: no suite of LOADS makes one of its own checkout, and LOADS narrows
  modules alone. A file that git ignores or a suite makes is in no diff;
- a branch that the traced run did not take, as under macOS, Bash 3.2 or in the checkout at ~/ludics: LOADS
  follows every import statement, run or not, but in the functions of ``owed.DEFERRED``. A verb or a program that a
  suite starts, or a module that it ships, only on such a host has to be named there by its reader;
- a module loaded by a name that is computed: a red line here, when the traced run loads it;
- a change since the last weekly run: an import is followed at once, and a new verb voids its own suite's green.

ONE SUITE. SUITE is the path of a suite and nothing else, and stands for each of its sections. A section's name is
refused like any other argument (exit 2): it can be spelled in two ways, and two sections can share one. ``judge OUT --only SUITE``
asks for that suite's traces alone and prints what they show without the rest: the missing jobs, the files that
are no input, and the LEFT OUT lines. Of a unit module these are the lines whose module it imports, and a
MAYBE LEFT OUT line has the other lines of the map that it reaches and that leave it out, since those depend on how many
unit modules reach a name. The exit status is of those traces. So for a unit module you changed, say:

    scripts/py -m ludics.suitetrace run OUT --only lib/ludics/tests/test_cijobs.py
    scripts/py -m ludics.suitetrace judge OUT --only lib/ludics/tests/test_cijobs.py

THE CHANGED MODULES (#2255). ``--changed BASE`` stands for each unit module that differs from BASE, as ``owed``
reads a diff: added, edited, or renamed to its name here. They are traced and judged as ONE SUITE says of a unit
module, in one report. With none, both commands say so and exit 0; a removed one is none. The ``python`` job of a
pull request with one runs both, so one that breaks its own module's trace is red there, and not first on a Sunday. Not seen
there, and left to the weekly run: a trace that a change to anything else breaks (a harness, the code under test),
a LEFT OUT line that depends on how many unit modules reach a name, and a fault under another Python than that job's.

THE VERDICT. ``judge`` exits 0 only when every suite was traced, each ended 0, no line misses a
job and no run read a file that is no input; 1 when a line or a run does; 2 when a trace is missing, unreadable, of a suite that failed, or of a commit
whose files outside Markdown are not this checkout's, since what a suite would have run is unknown. ``run`` exits 1 when a suite failed. Before each suite it runs PROBE in the
clone and refuses (exit 2) when that leaves no record, so a hook that stopped recording is never read
as a suite that runs nothing. A suite that runs nothing for another reason must fail too, so each gets
the caller's environment without its test knobs (KNOB: they select cases, among others) and with
GITHUB_ACTIONS=true, under which the suites refuse a missing tool and a subset.

DESTINATIONS (closed). OUT is a directory, or a link to one, and is created when absent. ``run``
writes ``<suite>.json`` and ``<suite>.log`` there. It removes both names before the first suite, and
renames a finished file over each, so whatever stood there (a regular file, a symlink, a FIFO, a socket,
a device) is replaced and never opened. A directory in either place, or an OUT of another kind, is
refused (exit 2) before any suite runs. A suite with sections is one run per section. ``--row I/N`` takes every N-th run from the
I-th (0-based), and ``--jobs`` runs K at once, each in a clone of its own.
"""

import ast
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import cast

from ludics import cijobs, cli, fs, owed, proc, trackedfiles
from ludics.checkprompts import suitemap as sm
from ludics.checkprompts.bytes_view import lat, u
from ludics.checkprompts.tree import Report, Tree
from ludics.shellquote import shell_quote

USAGE = ("usage: scripts/py -m ludics.suitetrace (run OUT [--row I/N | --only SUITE | --changed BASE] [--jobs K]"
         " | judge OUT [--only SUITE | --changed BASE])")
KNOB = re.compile(r"(?:.*_)?TEST_.*")  # as SHIP_PR_TEST_CASES, TEST_FLEET_WORKER_WATCH
CUTS = "FLEET_WORKER_TEST_CUTS"  # the launcher's own cut list, which selects a section by its exact name
SHARE = re.compile(r"Shared setup is what at least ([1-9][0-9]*)/([1-9][0-9]*) of a suite's sections reach\.")
FEW = re.compile(r"A unit module is listed for what at most ([1-9][0-9]*) unit modules reach, and for what it imports\.")
UNIT_MODULES = "the unit modules"
OLD = 1_000_000_000  # the time each file of a clone is set back to; any past time does
TEXT = "(text)"  # the name recorded for a module file opened as text
IMPORT = "(import)"  # and for a module that is loaded, which counts as a read alone
PROBE = ("-m", "ludics.cijobs", "--paths", "README.md")
PROBED = "cijobs.py"
# Like the file it is appended to, it loads under Python 3.9, and test_bytecode.py takes any `|` there for a type's.
HOOK = '''

def _suite_trace(hits: str) -> None:
    import os
    import sys

    monitoring = getattr(sys, "monitoring", None)
    if monitoring is None:
        return
    here = os.path.dirname(os.path.abspath(__file__)) + os.sep

    def note(path, name):
        try:
            os.close(os.open(os.path.join(hits, path[len(here):].replace(os.sep, "%") + "@" + name),
                             os.O_CREAT + os.O_WRONLY, 0o600))
        except OSError:
            return None  # asked again at the next call
        return monitoring.DISABLE

    def importing(frame):
        while frame is not None:
            code = frame.f_code
            if code.co_name == "<module>" and frame.f_globals.get("__name__") != "__main__":
                return True
            if "importlib" in code.co_filename or code.co_filename.endswith("linecache.py"):
                return True
            frame = frame.f_back
        return False

    def start(code, _offset):
        if not code.co_filename.startswith(here):
            return monitoring.DISABLE
        if not importing(sys._getframe(1)):
            return note(code.co_filename, code.co_qualname)
        return note(code.co_filename, "(import)") if code.co_name == "<module>" else None

    def audit(event, args):
        if event == "open" and isinstance(args[0], str) and args[0].endswith(".py"):
            path = os.path.abspath(args[0])
            if path.startswith(here) and not importing(sys._getframe(1)):
                note(path, "(text)")

    # Two: test_suitetrace.py traces copies of a package that carries this hook already.
    tool = next((free for free in (4, 3) if monitoring.get_tool(free) is None), None)
    if tool is None:
        return
    monitoring.use_tool_id(tool, "suitetrace")
    monitoring.register_callback(tool, monitoring.events.PY_START, start)
    monitoring.set_events(tool, monitoring.events.PY_START)
    sys.addaudithook(audit)


_suite_trace(@HITS@)
'''


def shown(path: str) -> str:
    """A path of the tree in a printed line: one word, on that line alone."""
    return shell_quote(u(path))


@dataclass(frozen=True)
class Item:
    """One run: a suite, or one section of it, by its place in SECTIONS."""

    suite: str
    section: str = ""
    index: int = 0
    names: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        """The run's name in its trace, the same under any locale."""
        return f"{self.suite} {self.section!r}" if self.section else self.suite

    @property
    def shown(self) -> str:
        """Its name in a printed line, as shell_quote spells a path."""
        return shown(self.suite) + (f" {self.section!r}" if self.section else "")

    @property
    def stem(self) -> str:
        return self.suite.replace("/", "%") + (f"%{self.index}" if self.section else "")

    @property
    def unit(self) -> bool:
        return self.suite.startswith(owed.UNITS)

    def command(self) -> tuple[list[str], dict[str, str]]:
        if self.unit:
            return ["scripts/py", "scripts/run-python-tests.py", "--modules", Path(u(self.suite)).stem], {}
        prefix = ["python3"] if self.suite.endswith(".py") else []
        if not self.section:
            return [*prefix, self.suite], {}
        # A section argument also selects each longer name that contains it, a one-section shard does not.
        return [*prefix, self.suite, "--shard", f"{self.index}/{len(self.names)}"], {CUTS: "|".join(self.names[1:])}


def items(tree: Tree, jobs: cijobs.Jobs) -> list[Item]:
    found: list[Item] = []
    units = {suite for suite in sm.suites(tree) if suite.startswith(owed.UNITS)}
    for suite in sorted(units | {suite for own in jobs.suites.values() for suite in own if not suite.endswith(".ps1")}):
        names = sm.sections(tree, suite)
        if isinstance(names, str):
            cli.exit_with(2, f"cannot read the sections of {shown(suite)}: {names}")
        found += [Item(suite, name, i, tuple(names)) for i, name in enumerate(names)] if names else [Item(suite)]
    return found


def of_suite(found: list[Item], path: str) -> list[Item]:
    """ONE SUITE's runs."""
    chosen = [item for item in found if item.suite == lat(path)]
    if not chosen:
        cli.exit_with(2, f"{shell_quote(path)} is not the path of a traced suite (suitetrace.py, ONE SUITE)")
    return chosen


def of_changes(found: list[Item], base: str) -> list[Item]:
    """THE CHANGED MODULES' runs."""
    changed = cijobs.unit_modules(owed.changes(["--base", base]), Tree("."))
    return [item for item in found if item.suite in changed]


SELECT: Mapping[str, Callable[[list[Item], str], list[Item]]] = {"--only": of_suite, "--changed": of_changes}


def environment() -> dict[str, str]:
    """A suite's environment (THE VERDICT). git_env, since a hook's GIT_INDEX_FILE would send the clone's
    commit, and a suite's own, to the caller's index."""
    return {**{name: value for name, value in trackedfiles.git_env().items() if not KNOB.fullmatch(name)},
            "GITHUB_ACTIONS": "true"}


def git(*args: str, cwd: str | None = None) -> str:
    done = proc.run_tool("git", args, cwd=cwd, env=trackedfiles.git_env(), stdin=subprocess.DEVNULL)
    if done.rc:
        cli.exit_with(2, f"git {args[0]} failed:", done.stderr.strip())
    return done.stdout


def instrument(clone: Path, hits: Path) -> None:
    init = clone / sm.PACKAGE / "__init__.py"
    with init.open("a", encoding="utf-8") as f:
        f.write(HOOK.replace("@HITS@", repr(str(hits))))
    # Committed, since suites judge their own checkout's state and copy it with git.
    git("-c", "user.name=suitetrace", "-c", "user.email=suitetrace@invalid", "-c", "commit.gpgsign=false",
        "commit", "-q", "-a", "-m", "suitetrace", cwd=str(clone))


def recorded(hits: Path) -> dict[str, list[str]]:
    reached: dict[str, list[str]] = defaultdict(list)
    for name in sorted(os.listdir(hits)):
        module, _, function = name.partition("@")
        reached[module.replace("%", "/")].append(function)
    return dict(reached)


def tracked(clone: Path) -> list[str]:
    return [name for name in git("ls-files", "-z", cwd=str(clone)).split("\0")[:-1]
            if (clone / name).is_file() and not (clone / name).is_symlink()]


def set_back(clone: Path, names: list[str]) -> None:
    """Make a later read of each file show in its access time (THE FILES)."""
    # Setting a time changes the inode, which alone would make git read the file again.
    git("config", "core.trustctime", "false", cwd=str(clone))
    for _ in range(2):  # the refresh after the first reads every file, as its modified time moved
        for name in names:
            os.utime(clone / name, (OLD, OLD))
        git("update-index", "-q", "--refresh", cwd=str(clone))


def was_read(clone: Path, names: list[str]) -> list[str]:
    def at(path: Path) -> float | None:
        try:
            return path.lstat().st_atime
        except OSError:
            return None
    return [name for name in names if at(clone / name) != OLD]


def times_tell(scratch: Path) -> bool:
    """Whether a read shows in this directory's volume, and a copy, which shared blocks make without one."""
    path, copy = scratch / "probe", scratch / "probe.copy"
    path.write_text("x", encoding="utf-8")

    def shows(use: Callable[[], object]) -> bool:
        copy.unlink(missing_ok=True)
        os.utime(path, (OLD, OLD))
        use()
        return was_read(scratch, [path.name]) == [path.name]

    return (shows(path.read_bytes) and shows(lambda: shutil.copyfile(path, copy))
            and shows(lambda: proc.run_tool("cp", [str(path), str(copy)])))


def outputs(item: Item, out: Path) -> tuple[Path, Path]:
    return out / (item.stem + ".log"), out / (item.stem + ".json")


def trace(commit: str, out: Path, item: Item) -> int:
    with tempfile.TemporaryDirectory(prefix="suitetrace.") as scratch, \
            tempfile.TemporaryDirectory(prefix="running.", dir=out) as fresh:
        clone, hits = Path(scratch, "clone"), Path(scratch, "hits")
        hits.mkdir()
        git("clone", "-q", ".", str(clone))
        git("reset", "-q", "--hard", commit, cwd=str(clone))  # the source may have moved on since the first run
        instrument(clone, hits)
        proc.run_tool(str(clone / "scripts/py"), PROBE, cwd=str(clone), env=environment(), stdin=subprocess.DEVNULL)
        if PROBED not in recorded(hits):
            cli.exit_with(2, "the hook records nothing in", str(clone))
        for path in hits.iterdir():
            path.unlink()
        argv, env = item.command()
        names = tracked(clone)
        set_back(clone, names)
        if was_read(clone, names) or not times_tell(Path(scratch)):
            cli.exit_with(2, "access times do not tell which files were read in", str(clone))
        log, record = outputs(item, Path(fresh))
        with log.open("wb") as printed:
            began = time.monotonic()
            rc = subprocess.run(argv, cwd=clone, env={**environment(), **env}, stdin=subprocess.DEVNULL,
                                stdout=printed, stderr=subprocess.STDOUT, check=False).returncode
        record.write_text(json.dumps({"commit": commit, "title": item.title, "rc": rc,
                                      "reached": {module: own for module, own in recorded(hits).items()
                                                  if f"{sm.PACKAGE}/{module}" in names},
                                      "files": was_read(clone, names)}, indent=1) + "\n", encoding="utf-8")
        for made, name in zip((log, record), outputs(item, out), strict=True):
            os.replace(made, name)
    cli.say(f"rc={rc} {time.monotonic() - began:.0f}s {item.shown}")
    return rc


def run_items(chosen: list[Item], out: Path, jobs: int) -> int:
    try:
        out.mkdir(parents=True, exist_ok=True)
        for item in chosen:
            for name in outputs(item, out):
                name.unlink(missing_ok=True)
    except OSError as e:
        cli.exit_with(2, "cannot write the traces:", str(e))
    commit = git("rev-parse", "HEAD").strip()
    with ThreadPoolExecutor(jobs) as pool:
        codes = list(pool.map(partial(trace, commit, out), chosen))
    failed = [item for item, rc in zip(chosen, codes, strict=True) if rc]
    for item in failed:
        cli.say(f"FAILED {item.shown}: {shell_quote(str(outputs(item, out)[0]))}")
    return 1 if failed else 0


type Name = tuple[str, str]  # a module, and a name bound at its top level


@dataclass
class Source:
    """What a module's text says of names: its functions by qualified name, the statement binding each
    top-level name, and what its import statements bind (a module, or a name of one)."""

    functions: dict[str, ast.AST] = field(default_factory=dict[str, ast.AST])
    statements: dict[str, ast.stmt] = field(default_factory=dict[str, ast.stmt])
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict[str, tuple[str, str | None]])


def read_source(module: str, text: bytes, modules: set[str]) -> Source:
    source = Source()
    tree = ast.parse(text)
    for node in tree.body:
        for name in sm.bindings(node):
            source.statements[name] = node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            source.functions[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for own in node.body:
                if isinstance(own, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    source.functions[f"{node.name}.{own.name}"] = own
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            unread = any(alias.name.split(".")[0] == "ludics" for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level:
            unread = True
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "ludics":
            package = "/".join((node.module or "").split(".")[1:])
            unread = False
            for alias in node.names:
                imported = f"{package}/{alias.name}.py".lstrip("/")
                if imported in modules:
                    source.imports[alias.asname or alias.name] = imported, None
                elif package + ".py" in modules and alias.name != "*":
                    source.imports[alias.asname or alias.name] = package + ".py", alias.name
                else:
                    unread = True
        else:
            continue
        if unread:
            cli.exit_with(2, f"{sm.PACKAGE}/{module} line {node.lineno}: an import of the package in a form that is not"
                             " read, so a constant it names would be missed (suitetrace.py, THE BOUNDARY)")
    return source


class Sources:
    def __init__(self, tree: Tree) -> None:
        modules = set(sm.modules(tree))
        self.of = {module: read_source(module, tree.read_bytes(f"{sm.PACKAGE}/{module}") or b"", modules)
                   for module in modules}

    def names(self, module: str, node: ast.AST) -> Iterator[Name]:
        """The top-level names of the package that the node names, each in the module that binds it."""
        for of, name in self.spelled(module, node):
            passed: set[Name] = set()
            while name not in self.of[of].statements and (of, name) not in passed:
                passed.add((of, name))  # a module that only imports the name hands it on
                onward, bound = self.of[of].imports.get(name, (of, None))
                if bound is not None:
                    of, name = onward, bound
            yield of, name

    def spelled(self, module: str, node: ast.AST) -> Iterator[Name]:
        source = self.of[module]
        for found in ast.walk(node):
            if isinstance(found, ast.Name):
                if found.id in source.imports:
                    of, name = source.imports[found.id]
                    if name is not None:
                        yield of, name
                elif found.id in source.statements:
                    yield module, found.id
            elif isinstance(found, ast.Attribute) and isinstance(found.value, ast.Name):
                of, name = source.imports.get(found.value.id, ("", None))
                if of and name is None:
                    yield of, found.attr

    def constants(self, called: Mapping[str, set[str]]) -> set[Name]:
        """THE BOUNDARY's second line: what the called functions name, and what builds it."""
        todo: list[tuple[str, ast.AST, bool]] = []
        for module, functions in called.items():
            source = self.of[module]
            todo += [(module, source.functions[own], False) for own in functions if own in source.functions]
        reached: set[Name] = set()
        while todo:
            module, node, building = todo.pop()
            for of, name in self.names(module, node):
                target = self.of[of].statements.get(name)
                constant = isinstance(target, (ast.Assign, ast.AnnAssign))
                # A function named by a running function counts by its own calls; one that builds a
                # constant was called at import, where the trace does not look.
                if target is None or (of, name) in reached or not (constant or building):
                    continue
                reached.add((of, name))
                todo.append((of, target, True))
        return reached


@dataclass
class Trace:
    item: Item
    commit: str
    rc: int
    called: dict[str, set[str]]
    files: list[str]


def read_trace(item: Item, out: Path, modules: set[str]) -> Trace | str:
    """The run's record, or why there is none to judge."""
    path = outputs(item, out)[1]
    try:
        fs.require_regular(path)
        record = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        return f"no trace: {e}"
    match record:
        case {"commit": str(commit), "title": item.title, "rc": int(rc), "reached": dict(), "files": list()}:
            reached = cast(dict[str, dict[str, object]], record)["reached"]
            files = cast(dict[str, list[object]], record)["files"]
        case _:
            return "its trace is not of this run"
    if not all(isinstance(name, str) for name in files):
        return "its trace of the files is no list of names"
    called: dict[str, set[str]] = {}
    read = {*(lat(cast(str, name)) for name in files), *(f"{sm.PACKAGE}/{lat(module)}" for module in reached)}
    for module, functions in reached.items():
        if module.startswith("tests/") or module.endswith("__init__.py"):
            continue
        if module not in modules:
            return f"its trace names {shell_quote(module)}, which is no module of this checkout"
        if not isinstance(functions, list) or not all(isinstance(one, str) for one in cast(list[object], functions)):
            return f"its trace of {shell_quote(module)} is no list of names"
        # A nested function, a lambda or a comprehension is its outermost function's.
        if names := {function.split(".<locals>")[0] for function in cast(list[str], functions)} - {IMPORT}:
            called[module] = names
    return Trace(item, commit, rc, called, sorted(read))


@dataclass
class Gap:
    """What a job, or a run, reaches of a line that leaves it out."""

    names: set[str] = field(default_factory=set[str])
    titles: set[str] = field(default_factory=set[str])


def some(names: set[str]) -> str:
    listed = sorted(names)
    return ", ".join(listed[:4]) + (f" and {len(listed) - 4} more" if len(listed) > 4 else "")


type Reach = dict[str, set[str]]  # each module a run reached, and by which of its names


def reach(one: Trace, sources: Sources) -> Reach:
    reached: Reach = defaultdict(set)
    for module, functions in one.called.items():
        reached[module] |= functions
    for module, name in sources.constants(one.called):
        reached[module].add(name)
    return reached


def lines_reached(reached: Reach, sources: Sources, mapping: sm.SuiteMap) -> Iterator[tuple[str, set[str]]]:
    """Each line of the map that is judged and reached, by its key, and the names of it that were."""
    for key in mapping:
        module, _, part = key.partition(":")
        names = reached.get(module, set())
        if key in owed.CONFIG_PARTS:
            continue
        if part:
            bound = sources.of[module].statements[part] if module in sources.of else None
            if isinstance(bound, (ast.Assign, ast.AnnAssign)):
                continue
            names = {name for name in names if name == part or name.startswith(part + ".")}
        if names:
            yield key, names


def gaps(runs: list[tuple[Item, Reach]], sources: Sources, mapping: sm.SuiteMap, jobs: cijobs.Jobs) -> list[str]:
    found: dict[tuple[str, str], Gap] = defaultdict(Gap)
    for item, reached in runs:
        needed = jobs.running({item.suite})
        for key, names in lines_reached(reached, sources, mapping):
            for job in needed - jobs.running({run[0] for run in mapping[key]}):
                found[key, job].names |= names
                found[key, job].titles.add(item.shown)
    return [f"{key}: its line misses {job}, which runs {some(gap.names)} (in {some(gap.titles)})"
            for (key, job), gap in sorted(found.items())]


def left_out(runs: list[tuple[Item, Reach]], sources: Sources, mapping: sm.SuiteMap, share: Fraction, few: int,
             imports: Mapping[str, Collection[str]]) -> dict[str, Gap]:
    """THE LEFT OUT: each line of the map that leaves out a run, with those runs. All of a suite's sections, or
    none, and all of the unit modules, or none."""
    reaching = Counter((item.suite if item.section else "", module, name) for item, reached in runs if item.section or item.unit
                       for module, names in reached.items() for name in names)

    def names_line(item: Item, module: str, name: str) -> bool:
        if item.section:
            return reaching[item.suite, module, name] < share * len(item.names)
        return not item.unit or reaching["", module, name] <= few or owed.dotted(module) in imports[item.suite]

    found: dict[str, Gap] = defaultdict(Gap)
    for item, reached in runs:
        own = {module: {name for name in names if names_line(item, module, name)} for module, names in reached.items()}
        for key, names in lines_reached(own, sources, mapping):
            if not any(suite == item.suite and (not args or any(arg in item.section for arg in args))
                       for suite, *args in mapping[key]):
                found[key].names |= names
                found[key].titles.add(item.shown)
    return found


def said(tree: Tree, form: re.Pattern[str], what: str) -> re.Match[str]:
    """The one line of this form in the map's section."""
    text = ("\n" + (tree.read(sm.README) or "")).partition("\n" + sm.HEADING + "\n")[2].partition("\n## ")[0]
    found = [match for line in text.split("\n") if (match := form.fullmatch(line))]
    if len(found) != 1:
        cli.exit_with(2, f"want one line in {sm.README} that says what is {what}, found {len(found)} (suitetrace.py, THE LEFT OUT)")
    return found[0]


def shared_setup(tree: Tree) -> Fraction:
    share = said(tree, SHARE, "shared setup")
    return Fraction(int(share[1]), int(share[2]))


def not_inputs(traces: list[Trace], tree: Tree, mapping: sm.SuiteMap) -> dict[str, set[str]]:
    """THE READS: each file that a run read and that would not void its green, with those runs."""
    found: dict[str, set[str]] = defaultdict(set)
    # A unit module, and a suite without an entry, is taken to read every path.
    unlisted = [(one.item, path) for one in traces if not one.item.unit for path in one.files
                if not owed.reads(one.item.suite, one.item.section, path, tree)]
    selected = {path: owed.select(owed.Change(path), [], tree, mapping)[0] for path in sorted({path for _, path in unlisted})}
    for item, path in unlisted:
        if not owed.voids(item.suite, item.section, path, selected[path], tree):
            found[path].add(item.shown)
    return found


def none_changed(base: str) -> int:
    cli.say(f"no unit module differs from {shell_quote(base)}, so there is nothing to trace")
    return 0


def judge(out: Path, tree: Tree, select: tuple[str, str] | None = None) -> int:
    mapping = sm.read_suite_map(Report(actions=False), tree)
    if mapping is None:
        cli.exit_with(2, "invalid suite map, nothing judged")
    share, few = shared_setup(tree), int(said(tree, FEW, "listed of the unit modules")[1])
    jobs = cijobs.read_jobs(tree)
    asked = items(tree, jobs)
    if select is not None and not (asked := SELECT[select[0]](asked, select[1])):
        return none_changed(select[1])
    sources = Sources(tree)
    # Of unit modules without the rest, how many of the others reach a name is unknown.
    alone = select is not None and asked[0].unit
    read = [(item, read_trace(item, out, set(sources.of))) for item in asked]
    traces = [one for _, one in read if isinstance(one, Trace)]
    runs = [(one.item, reach(one, sources)) for one in traces]
    missed = gaps(runs, sources, mapping, jobs)
    # By suite, and the unit modules together: how many reach a name is known of all of them or not at all.
    short = Counter(UNIT_MODULES if item.unit else item.suite for item, one in read
                    if (item.section or item.unit) and (isinstance(one, str) or one.rc))
    whole = [run for run in runs if (UNIT_MODULES if run[0].unit else run[0].suite) not in short]
    imports = {item.suite: owed.imported(tree.read(item.suite) or "") for item, _ in whole if item.unit}
    left = left_out(whole, sources, mapping, share, 0 if alone else few, imports)
    # What more than ``few`` of these reach is settled. By run, as a line that leaves out one of several
    # modules for sure may leave out another.
    maybe = [key for key, gap in left_out(whole, sources, mapping, share, few, imports).items()
             if key not in left or gap.titles - left[key].titles] if alone else []
    unlisted = not_inputs(traces, tree, mapping)
    unknown = [f"{item.shown}: {one}" for item, one in read if isinstance(one, str)]
    unknown += [f"{one.item.shown}: it exited {one.rc}, so its trace may be short" for one in traces if one.rc]
    for commit in sorted({one.commit for one in traces}):
        # Markdown aside, so a corrected map is judged by the trace that found it short.
        if proc.run_tool("git", ["diff", "--quiet", commit, "--", ".", ":(exclude)*.md"],
                         env=trackedfiles.git_env(), stdin=subprocess.DEVNULL).rc:
            unknown.append(f"the traces of {commit}: its files outside Markdown are not this checkout's, or it is not here")
    for line in missed + ["NOT JUDGED " + line for line in unknown]:
        cli.say(line)
    for suite, count in sorted(short.items()):
        what = "of them" if suite == UNIT_MODULES else "of its sections"
        cli.say(f"NOT REPORTED {suite if suite == UNIT_MODULES else shown(suite)}: {count} {what} not traced to a pass, so which runs the map leaves out is unknown")
    for key, gap in sorted(left.items()):
        cli.say(f"LEFT OUT {key}: {', '.join(sorted(gap.titles))} (reached by {some(gap.names)})")
    if maybe:
        cli.say(f"MAYBE LEFT OUT, by how many other runs reach the same: {', '.join(sorted(maybe))}")
    for path, titles in sorted(unlisted.items()):
        cli.say(f"NOT AN INPUT {shown(path)}: read by {', '.join(sorted(titles))}")
    cli.say(f"{len(unlisted)} files read that owed.INPUTS gives no entry")
    cli.say(f"{sum(len(gap.titles) for gap in left.values())} runs left out by {len(left)} lines of the suite map")
    cli.say(f"{len(missed)} missing jobs in the suite map, {len(traces)} of {len(read)} runs traced")
    return 1 if missed or unlisted else 2 if unknown else 0


def run(args: list[str]) -> int:
    tree = Tree(".")
    match args:
        case ["judge", out]:
            return judge(Path(out), tree)
        case ["judge", out, select, value] if select in SELECT:
            return judge(Path(out), tree, (select, value))
        case ["run", out, *options] if len(options) % 2 == 0:
            given = dict(zip(options[::2], options[1::2], strict=True))
            select = next((name for name in SELECT if name in given), None)
            value = given.pop(select) if select else ""
            row = re.fullmatch(r"([0-9]+)/([1-9][0-9]*)", "0/1" if select else given.pop("--row", "0/1"))
            count = given.pop("--jobs", "1")
            if given or row is None or int(row[1]) >= int(row[2]) or not re.fullmatch("[1-9][0-9]*", count):
                cli.exit_with(2, USAGE)
            found = items(tree, cijobs.read_jobs(tree))
            chosen = SELECT[select](found, value) if select else found[int(row[1])::int(row[2])]
            if select and not chosen:
                return none_changed(value)
            return run_items(chosen, Path(out).absolute(), int(count))
        case _:
            cli.exit_with(2, USAGE)


if __name__ == "__main__":
    raise SystemExit(cli.main("suitetrace", run))

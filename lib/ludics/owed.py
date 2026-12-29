"""Print the commands selected by the checkout's suite map (#1825).

Recognised forms (closed). Read only checkprompts.suitemap's validated fenced
paragraphs: module paths, module.py:NAME, the literal issue-wave/templates/ key
and suitemap.FILES over exact suite paths, section substrings or argument-free
globs, and for a path these leave uncovered the triggers that
`scripts/preflight.sh guards` prints. No other Markdown or call graph is inferred. Also select edited suites
themselves, with each suite that sources an edited one by a line `source "...name"` or `. "...name"`, itself or
through another, and, for a lib/ file, a note on the unit modules, whose full run is CI's, with pyright for a file its INPUTS
entry holds, and ahead of those the option
classification for any prreview/ path, whether or not its options changed.
Report every otherwise uncovered path: a *.py below lib/ludics/tests/ that is no
test_*.py is a helper of the unit modules alone (test_owed.py holds every suite
outside that directory to importing none).

--base compares committed blobs from the merge base to --head (default HEAD),
including both sides of renames. With --head left out, one line says that tracked
files have uncommitted changes, staged or not, which are not read. --paths takes literal checkout-relative names.
Narrow only regular-file edits with both blobs. Python parts are unique, whole
top-level AST statement lines, including decorators. The remaining bytes and
part order must agree, but for a part of the new version alone: it owes its own
line, and the comment lines right above it and the blank lines around both are not compared. A module's docstring
that names it is no part, and takes the whole line. For run_verb, also take the modules in changed match
arms' direct module.function(...) calls, even on a whole-module edit. An arm's
pattern is one value or an or-pattern of values only.
In fleetworker/config.py the parts Config and load_config narrow only together: one new bare `name: str`, its
Config keyword from _or_default/_unset_default(env, "KEY", default) or
env.get("KEY", default), and optionally a new DEFAULT_NAME string assignment
used there. Require one modified mapped module with a direct .name load in
its new blob. Include that module's whole line. This does not look through
getattr, infer receiver types or search unchanged files for other readers.
No alias or import resolution there. A note names the unit modules whose import statements name a
changed module and which its whole line leaves out: a gap in the map, or an import that tests nothing of it.
The fixture register marks CI-only runs.
Fleet sections require suitecalls' exact column-zero headers in SECTIONS order
and a standalone closing } completing the group under bash -n. Everything
between groups, setup, helpers and SECTIONS itself is shared. Ambiguity selects
the whole file. A # note says only what was computed here: for a whole selection of a
file that has parts, the old and new line where the versions first differ outside them,
never which edit that was. One fixed note names the suites that judge the checkout.
The suites a Mac runs under Bash 3.2 are commands of run-bash32.sh, side by side when
there are several (#217), each made to fit a slot's 20 minutes. The launcher is apart from the others:
a whole run as its shards at the cuts of macos-weekly.yml, SIDE to a command (#2102), and
selected sections by the seconds the launcher records for its own --jobs, each by its exact name in
one command (#2181). The others are packed by MAC_SECONDS, the longest first, as run-suites.sh starts
them in the order given (#2239). A section or suite with no record has a command of its own, and a note
says so. The unit modules are one command, which runs them side by side (#2279) where MODULE_TIMINGS of
scripts/run-python-tests.py says that this saves UNIT_GAIN seconds. A line that ends in a backslash goes on in the next one. A changed
ship-pr/scripts/test-pr-review-*.sh also names the shard of the hostile runner that holds it, at
the cuts of skill-scripts.yml, as a note: CI runs that shard for each pull request that changes the suite.
Each cut list is the one NAME: value line of its workflow.

A *.py edit whose two versions parse to the same tree, docstrings and other strings included, and
start with the same #! line owes less: of its line, only the runs that may read it as text. Those
are the suites whose code names the file, and the suites that also run a package module or script
whose code names it. Code is a Python string that is no docstring, the module of a NAME.__file__, or
a shell line that is no comment. A reader that finds the file by a glob is not seen: those are the lint guards, preflight's
to run at every push, and unit modules, whose full run is CI's. cijobs.py does not narrow by this.

A shell file has the same rule for an edit confined to its comment lines, which are (closed):
- a line that is blank, or whose first character past blanks is `#`, but for a `#!` line 1;
- in a run of such lines whose first one bash reads as a command: with `( ;; )` in its place, `bash -n`
  must report a syntax error at that very line. In a here-document or a quoted string it reports none;
- and not after a line that ends in a backslash, which the first one may continue.
A comment after code on its line is code, and so is whatever bash cannot tell. An added or deleted
comment line moves the line numbers bash prints, and that is not looked at. The words of a shell file that
name another do not say whether it is run or read, so what such an edit still owes is not read from them:
- of a file in RUN_ONLY, each run of its line but the suites listed there;
- of a suite, itself, each suite that sources it and names it in a line beside, and those that source such a one;
- of any other shell file, the launcher suite among them, all that another edit owes.

A changed file of the checkout that may name others, as that rule reads them (a suite, a module, a script), also
owes test_owed when its lines of code that name a file of JUDGED are not the same ones as before, or when no two
versions were compared: cases there hold live files to who names which. What other cases there judge of a live file
(a suite's sections or `expect` lines, an import) is not looked at.

--carry SHA says of each owed run whether its green at SHA still counts, by whole file, and prints
the commands of the void ones alone. A run is void when it reads a path that differs between SHA and
the head or, where the base moved, between the two merge bases. It reads its own file, what the printed
command runs before the suite, what INPUTS and SECTION_READS record, and every path whose line in the map selects it. A
suite of LOADS reads, of the package's modules, only those that its entry names and what they import, directly or
through others, by the head's files. It reads every module when one of these cannot be read or parsed, or --head is not the
checked-out commit, and always a removed one. A run INPUTS leaves out reads every path, and so does each unit module. A CI-only suite gets no verdict,
since CI runs it at each head. The hostile runner's shard is CI's too, and gets one. It cannot tell whether SHA had
a green, of a clean tree. It judges commits and reads the map and the suites from the checkout, so it refuses (exit 2)
tracked files with uncommitted changes, whatever --head says. Otherwise this reports selection only, never coverage.
"""

import ast
import functools
import os
import re
import shlex
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase

from ludics import cli, proc
from ludics.checkprompts import suitemap as sm
from ludics.checkprompts.bytes_view import lat, u
from ludics.checkprompts.registers import MACOS_WEEKLY, SKILL_SCRIPTS, platforms_of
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
              " by whole file, as Which green counts in the brief says, and --carry SHA judges it")
CARRIED_NOTE = "# a green that still counts is one of a clean tree at that commit"
# The suites with a case that judges the checkout's own files, each by its guard's scope. The note is
# the same for every diff: a copy of those scopes here would drift from the guards'. None is a command,
# as preflight.sh runs each when due.
SWEEPS = tuple(f"scripts/test-{name}.sh" for name in (
    "check-bidi-controls", "check-jq-shapes", "check-mkdir-claims", "check-parse-guards", "check-ps-pipes",
    "check-scratch-dirs", "suite-foot"))
SWEEP_NOTE = ("# these suites also judge files across the checkout, so check the scope of each guard before carrying"
              " its green: " + " ".join(SWEEPS))
PREFLIGHT = "scripts/preflight.sh"
IMPORT_NOTE = "and are not on its line, so check whether they test the change:"
UNCOMPARED = "no two versions were compared, as with --paths, a new file or a mode change"
OPTIONS = ["# quick first check for a new pr-review option:",
           "scripts/py -m unittest ludics.tests.test_prreview_pathargs"]
USAGE = "usage: scripts/py -m ludics.owed (--base REF [--head REF] [--carry SHA] | --paths PATH ...)"
SIDE = 2  # run-python-tests.py's JOBS, the shards or launcher parts one command runs at once
# What a command of launcher sections or other suites may take by the recorded times. A slot has 1200 s. Whole runs on
# mac-studio took 0.8 and 1.0 times the record of #2213; the rest is for a busier box, as a command of
# 760 s by the older record took 1053.
BATCH_SECONDS = 800
# An arm of the launcher's table. Its `*)` arm is a guess for the sections without one, and no record.
RECORDED = re.compile(r'(?m)^ +"([^"\n]+)"\) seconds=([0-9]+) ;;$')
# Seconds of each suite a Mac runs, but the launcher's, whose table is its own: the slowest recent green on
# mac-studio at two jobs, or macos-weekly.yml's step where no leg ran it. Several numbers are a suite printed
# as so many parts of SHIP_PR_TEST_SHARD, since it alone may come near BATCH_SECONDS: one number for each.
# To renew one, read the `PASS [n] (exit 0, Ns) <command>` lines that end the log of a printed command. One of a
# single suite prints none: run it as `scripts/run-bash32.sh --jobs 1 '<suite>'`, or take the weekly step.
# recorded-times-weekly.yml names those far off, missing or left over.
MAC_SECONDS: dict[str, tuple[int, ...]] = {
    "issue-wave/scripts/test-bg-run.sh": (84,),
    "issue-wave/scripts/test-cache-misses.py": (44,),
    "issue-wave/scripts/test-fleet-execution.py": (340,),
    "scripts/test-check-bidi-controls.sh": (3,),
    "scripts/test-check-jq-shapes.sh": (4,),
    "scripts/test-check-mkdir-claims.sh": (3,),
    "scripts/test-check-parse-guards.sh": (8,),
    "scripts/test-check-ps-pipes.sh": (4,),
    "scripts/test-check-scratch-dirs.sh": (23,),
    "scripts/test-fleet-peers.py": (2,),
    "scripts/test-install-linux.py": (14,),
    "scripts/test-preflight.sh": (45,),
    "scripts/test-py.sh": (3,),
    "scripts/test-python-shards.py": (2,),
    "scripts/test-run-against-base.sh": (142,),
    "scripts/test-run-bash32.sh": (2,),
    "scripts/test-run-suites.sh": (11,),
    "scripts/test-suite-foot.sh": (1,),
    "scripts/test-wake-lab-idle.sh": (114,),
    "scripts/test-wake-lab-linux.sh": (88,),
    "scripts/test-wake-lab.sh": (418,),
    "ship-pr/hooks/test-ship-pr-nudge.py": (23,),
    "ship-pr/scripts/test-post-merge-cleanup.sh": (194,),
    "ship-pr/scripts/test-pr-review-api-contract.sh": (103,),
    "ship-pr/scripts/test-pr-review-base-drift.sh": (39,),
    "ship-pr/scripts/test-pr-review-base-lib.sh": (10,),
    "ship-pr/scripts/test-pr-review-base-pushless.sh": (106,),
    "ship-pr/scripts/test-pr-review-base-red.sh": (20,),
    "ship-pr/scripts/test-pr-review-base-settle.sh": (55,),
    "ship-pr/scripts/test-pr-review-base-verdict.sh": (36,),
    "ship-pr/scripts/test-pr-review-budget.sh": (56,),
    "ship-pr/scripts/test-pr-review-checks-absent.sh": (386,),
    "ship-pr/scripts/test-pr-review-lib.sh": (288,),
    "ship-pr/scripts/test-pr-review-merge.sh": (101, 94, 185, 130),
    "ship-pr/scripts/test-pr-review-reply.sh": (46,),
    "ship-pr/scripts/test-pr-review-retry.sh": (83,),
    "ship-pr/scripts/test-pr-review-rounds.sh": (20,),
    "ship-pr/scripts/test-pr-review-status.sh": (195,),
    "ship-pr/scripts/test-pr-review-watch.sh": (497,),
    "wait-and-proceed/scripts/test-wait-for.sh": (3,),
}
PYRIGHT = "npx --yes pyright@1.1.414"
UNIT_RUNNER = "scripts/run-python-tests.py"
# Past the tests' own 600 s, which one shard fits and the longest list of the map does not.
UNIT_RUN = f"env LUDICS_TEST_WATCHDOG=1200 scripts/py {UNIT_RUNNER} --modules"
# Seconds side by side must save for JOBS to be worth it. Each module's own process costs about 0.2 of them.
UNIT_GAIN = 10
PR_REVIEW = "ship-pr/scripts/test-pr-review-*.sh"
HOSTILE_RUNNER = "ship-pr/scripts/run-pr-review-hostile.sh"
# What a printed Mac command runs before any suite: run-bash32.sh, and JOBS where it has a count.
MAC_RUNNERS = (BASH32, "scripts/run-suites.sh", "scripts/py", "scripts/run-python-tests.py")

# What a run reads, as fnmatch patterns whose `*` crosses a `/`; the last that matches a path decides,
# and `!` leaves it out. An entry that leaves out part of the package is for a suite that copies the
# rest: a module it comes to need fails there as missing. A suite that runs the checkout's own copy
# reads all of the package's code, unless LOADS says less. A suite with no entry reads everything.
CODE = ("lib/ludics/*", "!lib/ludics/tests/*", "!lib/ludics/README.md")
TOP = ("scripts/py", "lib/ludics/*.py", "!lib/ludics/*/*")
INPUTS: dict[str, tuple[str, ...]] = {
    FLEET: ("issue-wave/scripts/fleet-worker.sh", "issue-wave/scripts/bg-run.sh", "scripts/py",
            "issue-wave/scripts/windows-driver.ps1", *CODE, "!lib/ludics/prreview/mergebuild.py",
            ".gitattributes", ".gitignore",  # by the git commands it runs in the checkout
            MACOS_WEEKLY),  # the cuts of a whole run
    "issue-wave/scripts/test-fleet-execution.py": (
        "issue-wave/scripts/fleet-worker.sh", "scripts/wake-lab.sh", "scripts/py", *CODE),
    "issue-wave/scripts/test-cache-misses.py": (
        "issue-wave/scripts/cache-misses.py", "issue-wave/scripts/fleet-worker.sh", "scripts/py", *CODE,
        "lib/ludics/README.md"),
    "ship-pr/scripts/test-post-merge-cleanup.sh": (
        "ship-pr/scripts/post-merge-cleanup.sh", *TOP, "lib/ludics/postmergecleanup/*"),
    "ship-pr/scripts/test-pr-review-lib.sh": ("ship-pr/scripts/pr-review.sh", *TOP, "lib/ludics/prreview/*"),
    PR_REVIEW: ("ship-pr/scripts/pr-review*.sh", "issue-wave/scripts/fleet-worker.sh", "ship-pr/scripts/test-pr-review-lib.sh",
                "ship-pr/scripts/test-pr-review-base-lib.sh", "scripts/py", *CODE),
    "scripts/test-py.sh": (*TOP, "lib/ludics/fleetworker/*", "lib/ludics/prreview/*"),
    HOSTILE_RUNNER: ("ship-pr/scripts/*.sh", "scripts/py", "lib/*", SKILL_SCRIPTS),  # which holds the cuts
    PYRIGHT: ("lib/*.py*", "pyrightconfig.json"),  # its `include` is lib, where a stub would count too
}
# What some launcher sections read beside that, by a substring of the section's name.
SECTION_READS: dict[str, tuple[str, ...]] = {
    "the real checkout": ("*",),
    "gemini workers": ("*",),  # its slot reads the state of the checkout, as FLEET_SKILLS_REPO
    "wave kit": (sm.TEMPLATES + "*",),
    "prs (": ("lib/ludics/prreview/mergebuild.py",),
    "section call listing": ("scripts/check-silent-setup.sh",),
    "section leftover check": ("scripts/check-silent-setup.sh",),
}
# Of the package, a suite here reads only what these modules of prreview/ load, one with a `/` being a path in the
# package, and MAIN beside them. ludics.suitetrace showed them (#2332): the verbs that the suite runs and what else it starts,
# imports or ships, but for those that another one loads. Its weekly run is red on a file that a suite reads past them.
MAIN = "prreview/__main__.py"
LOADS: dict[str, tuple[str, ...]] = {"ship-pr/scripts/test-pr-review-" + name + ".sh": roots for name, roots in {
    "api-contract": ("images", "state", "threads"),
    "base-drift": ("merge",),
    "base-lib": (),
    "base-pushless": ("base",),
    "base-red": ("base",),
    "base-settle": ("base",),
    "base-verdict": ("base",),
    "budget": ("base", "merge", "retry", "watch"),
    "checks-absent": ("merge",),
    "merge": ("merge", "mergedry", "fleetworker/mergelease", "fleetworker/registry"),
    "reply": ("body", "comment", "resolve"),
    "retry": ("body", "merge", "resolve", "retry", "status", "watch"),
    "rounds": ("status",),
    "status": ("resolve", "status", "watch"),
    "watch": ("status", "watch"),
}.items()}
# Every import statement of a loaded module is followed, one inside a function too, but in these functions.
DEFERRED = {
    MAIN: "_run",  # an arm for each verb, and LOADS names those a suite runs
    "prreview/mergebuild.py": "_build_in_scratch",  # for a merge build, which the merge suite alone makes and names mergedry.py for
    "fleetworker/graces.py": "project",  # for a slot or a leg, which none of those suites starts
}
SHELL = (".sh", "/py")
# The suites whose every use of a shell file runs or copies it, their modules' uses included, by a reading
# of each: its comments cannot reach their verdict. One that is not listed, a new one say, stays owed.
RUN_ONLY: dict[str, tuple[str, ...]] = {
    "scripts/py": (FLEET, "issue-wave/scripts/test-fleet-execution.py", "issue-wave/scripts/test-cache-misses.py",
                   PR_REVIEW, "ship-pr/scripts/test-post-merge-cleanup.sh"),
}
OWN_TEST = UNITS + "test_owed.py"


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


def commit(ref: str) -> str:
    return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()


def endpoints(args: list[str]) -> tuple[str, str]:
    if len(args) not in (2, 4) or args[0] != "--base" or (len(args) == 4 and args[2] != "--head"):
        cli.exit_with(2, USAGE)
    return commit(args[1]), commit(args[3] if len(args) == 4 else "HEAD")


def changes(args: list[str]) -> list[Change]:
    if len(args) >= 2 and args[0] == "--paths":
        return [Change(lat(path)) for path in args[1:]]
    base, head = endpoints(args)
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
type Spans = dict[str, tuple[int, int]]  # None in its place says that a version cannot be read as parts


def outside(old: str, new: str, before: Spans | None, after: Spans | None) -> str:
    """Where the versions first differ outside the spans; empty when only spans differ. A span of the new version
    alone is passed over with the blank lines around it, but where the old one has none, which may be unread."""
    unread = [spans is None for spans in (before, after)]
    before, after = before or {}, after or {}
    if unread[0] != unread[1] or [*before] != [name for name in after if name in before]:
        return "its two versions do not read as the same parts in the same order"
    i = j = 0
    common = iter([*before.values(), (len(old), len(old))])
    a, b = next(common)
    passed = False
    for name, (c, d) in [*after.items(), ("", (len(new), len(new)))]:
        if passed:
            i, j = (stop - len(text[at:stop].lstrip("\n")) for text, at, stop in ((old, i, a), (new, j, c)))
        fresh = bool(name) and name not in before
        want = new[j:c]
        if fresh:
            want = want.rstrip("\n") and want.rstrip("\n") + "\n"
        stop = min(a, i + len(want)) if fresh else a
        if old[i:stop] != want:
            same = len(os.path.commonprefix([old[i:a], new[j:c]]))
            was, now = (text.count("\n", 0, start + same) + 1 for text, start in ((old, i), (new, j)))
            return f"the versions first differ outside its parts at old line {was}, new line {now}"
        i, j, passed = stop if fresh else b, d, fresh
        if not fresh:
            a, b = next(common, (len(old), len(old)))
    return ""


def confined(old: str, new: str, before: Spans | None, after: Spans | None) -> list[str]:
    if outside(old, new, before, after) or before is None or after is None:
        return []
    return [name for name, (c, d) in after.items() if name not in before or old[slice(*before[name])] != new[c:d]]


def parts(source: str, module: str, mapping: sm.SuiteMap, known: Collection[str] | None = None) -> Spans | None:
    """The module's parts. One that is not among the known ones, if given, takes in the comment lines right above it."""
    try:
        body = ast.parse(source.encode("latin1")).body
    except (SyntaxError, ValueError):
        return None
    offsets = [0] + [i + 1 for i, c in enumerate(source) if c == "\n"] + [len(source)]
    spans: Spans = {}
    last = 0
    for node in body:
        first = node.lineno
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.decorator_list:
            first = node.decorator_list[0].lineno
        if first <= last or node.end_lineno is None or node.end_lineno >= len(offsets):
            return None  # statements sharing a line cannot be separated by line
        above, last = last, node.end_lineno
        keys = {module + ":" + name for name in sm.bindings(node)} & mapping.keys()
        if len(keys) > 1 or keys & spans.keys():
            return None
        for key in keys:
            while known is not None and key not in known and first - 1 > above and source.startswith("#", offsets[first - 2]):
                first -= 1
            spans[key] = offsets[first - 1], offsets[last]
    return spans


def versions(change: Change, module: str, mapping: sm.SuiteMap) -> tuple[str, str, Spans | None, Spans | None]:
    """The module's two versions, each with its parts."""
    old, new = change.sources()
    before = parts(old, module, mapping)
    return old, new, before, parts(new, module, mapping, before)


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
    old, new, before, after = versions(change, module, mapping)
    fresh = [key for key in after or {} if before is not None and key not in before]
    keys = confined(old, new, before, after) or [module, *fresh]
    if module == CONFIG and {module, *CONFIG_PARTS} & {*keys}:
        return [*config_keys(old, new, diff or [], mapping), *fresh]
    if module == DISPATCH.split(":")[0]:
        called = {name for _, modules in arms(old) ^ arms(new) for name in modules}
        keys.extend(sorted(called & mapping.keys()))
    return keys


def why_whole(change: Change, module: str, mapping: sm.SuiteMap) -> str:
    """What forced the whole line of a module that has parts."""
    if not change.blobs:
        return UNCOMPARED
    return (outside(*versions(change, module, mapping))
            or "Config or load_config changed, not in the one form that narrows")


def sections(source: str) -> Spans | None:
    names = sm.section_names(source)
    headers = list(SECTION.finditer(source))
    if not isinstance(names, list) or [m[1] for m in headers] != names or len(set(names)) != len(names):
        return None
    spans: Spans = {}
    for i, header in enumerate(headers):
        start = header.end()
        limit = headers[i + 1].start() if i + 1 < len(headers) else len(source)
        if source[start:start + 1] != "\n":
            return None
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
            return None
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


def comment_runs(source: str) -> tuple[list[str], list[tuple[int, int]]]:
    """The lines that are neither blank nor start with `#`, and before each, and at the end, the run of
    the others, as its first line and the one past its last."""
    code: list[str] = []
    runs: list[tuple[int, int]] = []
    start = 0
    lines = source.split("\n")
    for i, line in enumerate(lines):
        if line.strip(" \t")[:1] not in ("", "#") or (i == 0 and line.startswith("#!")):
            code.append(line)
            runs.append((start, i))
            start = i + 1
    return code, [*runs, (start, len(lines))]


def is_comment(lines: list[str], at: int) -> bool:
    """Whether bash reads the line as one where a command may start (the module docstring's rule)."""
    if at and lines[at - 1].endswith("\\"):
        return False
    text = "\n".join([*lines[:at], "( ;; )", *lines[at + 1:]]).encode("latin1")
    parsed = proc.run_tool("bash", ["--noprofile", "--norc", "-n"], stdin=text, env={"PATH": os.defpath})
    return bool(re.match(rf".*: line {at + 1}: syntax error near unexpected token `(\(|;;)'", parsed.stderr))


def same_commands(old: str, new: str) -> bool:
    """Whether two versions of a shell file differ in comment lines alone."""
    (code, before), (new_code, after) = comment_runs(old), comment_runs(new)
    if code != new_code:
        return False
    was, now = old.split("\n"), new.split("\n")
    changed = [(one, two) for one, two in zip(before, after, strict=True) if was[slice(*one)] != now[slice(*two)]]
    return all(is_comment(lines, start) for one, two in changed
               for lines, (start, end) in ((was, one), (now, two)) if start != end)


def comments_only(change: Change) -> bool:
    """Whether the two versions of a Python or shell file are the same code."""
    if not change.blobs or not change.path.endswith((".py", *SHELL)):
        return False
    old, new = change.sources()
    if not change.path.endswith(".py"):
        return same_commands(old, new)
    shebangs = {text.split("\n", 1)[0] if text.startswith("#!") else "" for text in (old, new)}
    try:
        trees = {ast.dump(ast.parse(text.encode("latin1"))) for text in (old, new)}
    except (SyntaxError, ValueError, RecursionError):
        return False
    return len(shebangs) == len(trees) == 1


def spoken(path: str, text: str) -> Iterator[str]:
    """The file's code that can name another file: its strings but the docstrings, and the modules whose
    __file__ it takes, or its lines but the comments."""
    if not path.endswith(".py"):
        yield from (line for line in text.split("\n") if not line.lstrip().startswith("#"))
        return
    try:
        nodes = list(ast.walk(ast.parse(text.encode("latin1"))))
    except (SyntaxError, ValueError):  # which of its words are code is unknown
        yield text
        return
    docs = {id(node.value) for node in nodes if isinstance(node, ast.Expr)}
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.value
        elif isinstance(node, ast.Attribute) and node.attr == "__file__" and isinstance(node.value, ast.Name):
            yield node.value.id + ".py"


def spells(texts: Iterable[str], path: str) -> bool:
    """Whether one of the texts names the file, by its base name and any directory written before it. A
    shell variable there may be any directory."""
    folder, _, name = path.rpartition("/")
    spelled = re.compile(rf"(?:(\$?[\w.-]*)/)?(?<![\w.-]){re.escape(name)}(?![\w-])")
    return any(match[1] in (None, "", ".", "..", folder.rpartition("/")[2]) or match[1].startswith("$")
               for text in texts for match in spelled.finditer(text))


def names(tree: Tree, reader: str, path: str) -> bool:
    return spells(spoken(reader, tree.read(reader) or ""), path)


def readers(tree: Tree) -> dict[str, str]:
    """The files beside the suites whose code may name another one, each with its key in the map. Not
    preflight.sh, which names files as the triggers of the guards it runs."""
    known = set(sm.suites(tree))
    keys = {f"{sm.PACKAGE}/{module}": module for module in sm.modules(tree)}
    return keys | {script: script for script in tree.files("scripts/*", "*/scripts/*", "*/hooks/*")
                   if script.endswith((".py", *SHELL)) and script not in known and script != PREFLIGHT}


def judged(tree: Tree) -> set[str]:
    """JUDGED: the files that a case of test_owed looks for in the code of others."""
    return {*sm.suites(tree), *tree.files(UNITS + "*.py"), *RUN_ONLY, *(path for path in readers(tree) if path.endswith(".py"))}


def renames(change: Change, tree: Tree) -> bool:
    """Whether the changed file's lines of code that name a file of JUDGED may be other ones than before."""
    if change.path not in {*sm.suites(tree), *readers(tree)}:
        return False
    if not change.blobs:
        return True
    before, after = ({line for text in spoken(change.path, version) for line in text.split("\n")} for version in change.sources())
    return any(spells(before ^ after, path) for path in judged(tree) - {change.path})


def read_as_text(path: str, line: list[tuple[str, ...]], tree: Tree, mapping: sm.SuiteMap) -> list[tuple[str, ...]]:
    """The runs of the file's line that may read it as text (the module docstring's rule)."""
    if path in RUN_ONLY:
        return [run for run in line if not any(fnmatchcase(run[0], suite) for suite in RUN_ONLY[path])]
    suites = {run[0] for run in line if names(tree, run[0], path)}
    for reader, key in readers(tree).items():
        if reader != path and names(tree, reader, path):
            if key not in mapping:  # nothing says which suites run this reader
                return line
            suites |= {run[0] for run in mapping[key]}
    return [run for run in line if run[0] in suites]


def source_line(library: str) -> re.Pattern[str]:
    return re.compile(rf"""(?m)^[ \t]*(?:source|\.)[ \t]+["']?(?:[^\s"']*/)?{re.escape(library.rpartition("/")[2])}(?=["'\s]|$)""")


def sourcing(tree: Tree, library: str) -> list[str]:
    """The suites whose own lines source this one, or source one that does."""
    texts = {suite: tree.read(suite) or "" for suite in sm.suites(tree) if suite.endswith(".sh")}
    found = [library]
    for one in found:
        line = source_line(one)
        found += [suite for suite, text in texts.items() if suite not in found and line.search(text)]
    return found[1:]


def rereading(tree: Tree, library: str) -> list[str]:
    """Of the suites that source this one, those that also name it beside that line, and each that sources such a one."""
    found = [suite for suite in sourcing(tree, library)
             if spells(spoken(suite, source_line(library).sub("", tree.read(suite) or "")), library)]
    return [*dict.fromkeys([*found, *(suite for one in found for suite in sourcing(tree, one))])]


@functools.cache
def imported(text: str, package: tuple[str, ...] = ("ludics", "tests"), but: str = "") -> frozenset[str]:
    """Every dotted name an import statement of this module of the package names, outside the one function."""
    nodes = [node for own in ast.parse(text.encode("latin1")).body
             if not (but and isinstance(own, ast.FunctionDef) and own.name == but) for node in ast.walk(own)]
    found = {alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names}
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            above = package[:max(0, len(package) + 1 - node.level)] if node.level else ()
            origin = ".".join([*above, *([node.module] if node.module else [])])
            found |= {origin, *(f"{origin}.{alias.name}" for alias in node.names)}
    return frozenset(found)


def dotted(module: str) -> str:
    return "ludics." + module.removesuffix(".py").replace("/", ".")


def importers(tree: Tree, module: str) -> list[str]:
    """The unit modules with an import statement that names the module, or a name of it. One that does not
    parse counts by its text."""
    # Only a file that holds the name is parsed: parsing them all takes seconds. An import statement
    # spells it whole, and never right after a quote.
    name = re.compile(rf"""(?<!["'])\b{re.escape(module.removesuffix(".py").rpartition("/")[2])}\b""")
    found: list[str] = []
    for suite in sm.suites(tree):
        text = tree.read(suite) or "" if suite.startswith(UNITS) else ""
        if not name.search(text):
            continue
        try:
            if dotted(module) not in imported(text):
                continue
        except (SyntaxError, ValueError):
            pass
        found.append(suite)
    return found


@functools.cache
def loaded(checkout: str, roots: tuple[str, ...]) -> set[str] | None:
    """The files of the package that loading these modules reads (LOADS), or None where one cannot be read. An
    earlier commit's are not missed: the first file on the way to one that changed since is among these. Read once
    for each checkout, by its absolute path."""
    tree = Tree(checkout)
    found: set[str] = set()
    todo = [dotted(root) for root in roots]
    while todo:
        words = todo.pop().split(".")[1:]
        for i in range(len(words) + 1):
            stem = "/".join(words[:i])
            for module in (f"{stem}/__init__.py".lstrip("/"), stem + ".py"):
                path = f"{sm.PACKAGE}/{module}"
                if path in found or not tree.is_file(path):
                    continue
                found.add(path)
                package = "ludics", *module.split("/")[:-1]
                if (text := tree.read(path)) is None:
                    return None
                try:
                    named = imported(text, package, DEFERRED.get(module, ""))
                except (SyntaxError, ValueError):
                    return None
                todo += [name for name in named if name.split(".")[0] == "ludics"]
    return found


def cuts(tree: Tree, workflow: str, name: str) -> list[str]:
    return cut_list(tree.read(workflow) or "", workflow, name)


def cut_list(text: str, workflow: str, name: str) -> list[str]:
    found = re.findall(rf"(?m)^ +{name}: (\S.*)$", text)
    if len(found) != 1:
        cli.exit_with(2, f"want one {name} line in {workflow}, found {len(found)}")
    return found[0].split("|")


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    found = False
    for pattern in patterns:
        if fnmatchcase(path, pattern.removeprefix("!")):
            found = not pattern.startswith("!")
    return found


def reads(suite: str, section: str, path: str, code: Tree | None = None) -> bool:
    """Whether the run reads the path. LOADS counts only with the checkout of the code that is judged."""
    if path == suite or (path in MAC_RUNNERS and suite not in (PYRIGHT, HOSTILE_RUNNER)):
        return True
    # A removed file is in no import that is left, though the suite may have read it.
    if code and suite in LOADS and path.startswith(sm.PACKAGE + "/") and path.endswith(".py") and code.is_file(path):
        files = loaded(os.path.abspath(code.root), (MAIN, *(name + ".py" if "/" in name else f"prreview/{name}.py" for name in LOADS[suite])))
        if files is not None:
            return path in files
    patterns = INPUTS.get(suite) or next((INPUTS[key] for key in INPUTS if fnmatchcase(suite, key)), ("*",))
    return matches(path, patterns) or any(part in section and matches(path, extra) for part, extra in SECTION_READS.items())


def quoted(word: str) -> str:
    """The word for a shell line that is itself an argument, whose own quotes are single ones."""
    plain = shlex.quote(word) == word or set("'\"$`\\!") & set(word)
    return shlex.quote(word) if plain else f'"{word}"'


def bash32(lines: list[str]) -> list[str]:
    """One command that runs these shell lines under Bash 3.2, several side by side."""
    if len(lines) < 2:
        return [f"{BASH32} {line}" for line in lines]
    return [" \\\n  ".join([f"{BASH32} {JOBS}", *(shlex.quote(line) for line in lines)])]


def launcher(tree: Tree) -> list[str]:
    """The whole launcher suite as commands that each fit a slot."""
    at = cuts(tree, MACOS_WEEKLY, "FLEET_WORKER_TEST_CUTS")
    shards = [f"env FLEET_WORKER_TEST_CUTS={quoted(u('|'.join(at)))} {FLEET} --shard {i}/{len(at) + 1}"
              for i in range(len(at) + 1)]
    return [command for i in range(0, len(shards), SIDE) for command in bash32(shards[i:i + SIDE])]


def owed_sections(args: set[str], sections: Collection[str]) -> list[str]:
    return [section for section in sections if any(arg in section for arg in args)]


def batches(chosen: list[str], times: dict[str, int]) -> list[list[str]]:
    """The recorded sections or suites in batches of at most BATCH_SECONDS, as the launcher's --jobs splits
    each: the longest one left goes to the part with the least. So does run-suites.sh, given them longest first."""
    result: list[tuple[list[str], list[int]]] = []
    for name in sorted((name for name in chosen if name in times), key=lambda name: -times[name]):
        if not any(min(parts) + times[name] <= BATCH_SECONDS for _, parts in result):
            result.append(([], [0] * SIDE))
        batch, parts = next((one for one in result if min(one[1]) + times[name] <= BATCH_SECONDS), result[-1])
        batch.append(name)
        parts[parts.index(min(parts))] += times[name]
    return [sorted(batch, key=chosen.index) for batch, _ in result]


def unit_seconds(tree: Tree) -> dict[str, float]:
    """The seconds the unit runner records for each module, by its dotted name. None where its table is
    no literal or it does not parse, as in the middle of an edit: the other commands do not need it."""
    try:
        for node in ast.parse(tree.read(UNIT_RUNNER) or "").body:
            if isinstance(node, ast.AnnAssign) and ast.unparse(node.target) == "MODULE_TIMINGS" and node.value:
                return ast.literal_eval(node.value)
    except (SyntaxError, ValueError):
        pass
    return {}


def unit_command(tree: Tree, names: list[str]) -> str:
    """One command for these unit modules, side by side where that saves UNIT_GAIN by the recorded times."""
    times = unit_seconds(tree)
    seconds = sorted((times.get(dotted(f"tests/{name}.py"), 0) for name in names), reverse=True)
    sides = [0.0] * SIDE
    for one in seconds:  # as the runner starts them
        sides[sides.index(min(sides))] += one
    jobs = [JOBS] if sum(seconds) - max(sides) >= UNIT_GAIN else []
    return " ".join([UNIT_RUN, *map(shlex.quote, names), *jobs])


def launcher_sections(tree: Tree, args: set[str]) -> list[str]:
    """The selected sections of the launcher suite as commands that each fit a slot."""
    listed = sm.sections(tree, FLEET)
    assert isinstance(listed, list)  # the map's check read them
    times = {name: int(seconds) for name, seconds in RECORDED.findall(tree.read(FLEET) or "")}
    if not times:
        cli.exit_with(2, f"found no recorded section time in {FLEET}")
    chosen = owed_sections(args, listed)
    alone = [name for name in chosen if name not in times]
    notes = [f"# {FLEET} records no time for these, so each has a command of its own: {shlex.join(map(u, alone))}"] if alone else []
    # By exact name: "execution leg" as a plain argument would run five more sections.
    return [*notes, *(f"{BASH32} {FLEET} {JOBS} " + " ".join(quoted(u("--exact=" + name)) for name in batch)
                      for batch in [*batches(chosen, times), *([name] for name in alone)])]


def mac_suites(tree: Tree) -> list[str]:
    """The suites MAC_SECONDS is for."""
    return [suite for suite in sm.suites(tree)
            if suite != FLEET and not suite.startswith(UNITS) and "macos" in platforms_of(suite)]


def side_by_side(suites: dict[str, tuple[str, bool]]) -> list[str]:
    """These suites, each with its shell line and whether that runs it whole, as commands that each fit a slot."""
    times: dict[str, int] = {}
    for path, (line, whole) in suites.items():
        seconds = MAC_SECONDS.get(path, ())
        if whole and len(seconds) > 1:
            times |= {f"env SHIP_PR_TEST_SHARD={i}/{len(seconds)} {line}": part for i, part in enumerate(seconds)}
        elif seconds:
            times[line] = sum(seconds)
    alone = [path for path in suites if path not in MAC_SECONDS]
    notes = [f"# MAC_SECONDS records no time for these, so each has a command of its own: {shlex.join(map(u, alone))}"] if alone else []
    return [*notes, *(command for batch in [*batches(sorted(times, key=lambda line: -times[line]), times),
                                            *([suites[path][0]] for path in alone)] for command in bash32(batch))]


# A run's path and its arguments, none for the whole suite.
type Runs = dict[str, set[str]]


def add(runs: Runs, path: str, *args: str) -> None:
    # An unqualified run subsumes every section selection for that suite.
    if not args or path not in runs:
        runs[path] = set(args)
    elif runs[path]:
        runs[path].update(args)


def select(change: Change, diff: list[Change], tree: Tree, mapping: sm.SuiteMap) -> tuple[Runs, list[str]]:
    """The suites one path owes, and the notes on how they were chosen."""
    path = change.path
    known = set(sm.suites(tree))
    runs: Runs = {}
    notes: list[str] = []
    line: list[tuple[str, ...]] = []
    key = sm.TEMPLATES if path.startswith(sm.TEMPLATES) else path
    module = path.removeprefix(sm.PACKAGE + "/")
    # Of any other shell file nothing says which suites only run it.
    quiet = (path.endswith(".py") or path in RUN_ONLY or path in known - {FLEET}) and comments_only(change)
    if path == FLEET and path in known:
        selected, why = fleet_sections(change, tree)
        listed = shlex.join([u(name) for name in selected])
        notes.append(f"# {FLEET} changed: {listed}" if selected else f"# {FLEET} changed: all sections, {why}")
        line = [(path, *selected)]
    elif path in known:
        if not (quiet and path.endswith(".py")):
            line = [(path,), *((suite,) for suite in (rereading if quiet else sourcing)(tree, path))]
        if fnmatchcase(path, PR_REVIEW):
            at = cuts(tree, SKILL_SCRIPTS, "PR_REVIEW_HOSTILE_CUTS")
            line.append((HOSTILE_RUNNER, f"{sum(cut <= path.rpartition('/')[2] for cut in at)}/{len(at) + 1}"))
    elif key in (sm.TEMPLATES, *sm.FILES) and key in mapping:
        line = read_as_text(path, mapping[key], tree, mapping) if quiet else mapping[key]
    elif module != path and module in mapping:
        if quiet:
            line = read_as_text(path, mapping[module], tree, mapping)
        else:
            keys = module_keys(change, module, mapping, diff)
            if module in keys and any(k.startswith(module + ":") for k in mapping):
                notes.append(f"# whole file {path}: {why_whole(change, module, mapping)}")
            line = [run for part in keys for run in mapping[part]]
            # A part's line is narrower on purpose.
            if module in keys and (missing := {*importers(tree, module)} - {run[0] for run in line}):
                names = " ".join(shell_quote(u(suite[len(UNITS):-3])) for suite in sorted(missing))
                notes.append(f"# these import {shell_quote(u(path))} {IMPORT_NOTE} {names}")
    elif path.startswith(UNITS) and path.endswith(".py") and not path.startswith(UNITS + "test_"):
        notes.append(f"# only unit modules import helper {shell_quote(u(path))}, and CI runs them all")
    elif not path.startswith(sm.PACKAGE + "/") and (due := guards(tree, path)):
        notes.append(f"# no suite mapping: {shell_quote(u(path))}, these preflight.sh guards list it: {' '.join(due)}")
    else:
        notes.append("# no suite mapping: " + shell_quote(u(path)))
    if quiet and not notes:
        notes.append(f"# no code differs in {shell_quote(u(path))}, so only suites that may read it as text are listed")
    for run in line:
        add(runs, *run)
    return runs, notes


def voids(suite: str, section: str, path: str, selected: Runs, code: Tree | None) -> bool:
    """Whether a change to the path voids the run's green, given what the map selects for the path."""
    args = selected.get(suite)
    return args is not None and (not args or any(arg in section for arg in args)) or reads(suite, section, path, code)


def carry(runs: Runs, sha: str, changed: list[str], tree: Tree, mapping: sm.SuiteMap,
          code: Tree | None) -> tuple[Runs, list[str]]:
    """The runs whose green at sha is void, and a note on each owed run. The code is the tree where it holds the head."""
    by_map = {path: select(Change(path), [], tree, mapping)[0] for path in changed}

    def why(suite: str, section: str) -> str:
        for path in changed:
            if voids(suite, section, path, by_map[path], code):
                return path
        return ""

    void: Runs = {}
    notes = [f"# void at {sha}: every unit module, as each may read {shell_quote(u(changed[0]))}" if changed
             else f"# still counts at {sha}: every unit module"]
    for suite, args in sorted(runs.items()):
        if suite.startswith(UNITS):
            if changed:
                void[suite] = args
            continue
        if suite != PYRIGHT and suite != HOSTILE_RUNNER and "macos" not in platforms_of(suite):
            void[suite] = args  # its green is CI's, at each head
            continue
        listed = sm.sections(tree, suite) if suite == FLEET else sorted(args)
        assert not isinstance(listed, str)  # the map's check read them
        chosen = [one for one in listed or [""] if suite != FLEET or not args or any(arg in one for arg in args)]
        verdicts: dict[str, list[str]] = {}
        for one in chosen:
            verdicts.setdefault(why(suite, one), []).append(one)
        for path, some in sorted(verdicts.items()):
            what = (suite if suite == PYRIGHT else shell_quote(u(suite))) + ("" if some == [""] else " " + shlex.join([u(one) for one in some]))
            notes.append(f"# void at {sha}: {what}, which reads {shell_quote(u(path))}" if path
                         else f"# still counts at {sha}: {what}")
        gone = [one for path, some in verdicts.items() if path for one in some]
        if gone:
            void[suite] = args if len(gone) == len(chosen) else {*gone}
    return void, notes


def owe(diff: list[Change], tree: Tree, mapping: sm.SuiteMap) -> tuple[Runs, list[str], list[str]]:
    """What the whole diff owes, pyright included, the notes, and the paths that select no suite."""
    runs: Runs = {}
    result: list[str] = []
    bare: list[str] = []
    for change in diff:
        selected, notes = select(change, diff, tree, mapping)
        result += notes
        for path, args in selected.items():
            add(runs, path, *args)
        if not selected:
            bare.append(change.path)
        if renames(change, tree):
            add(runs, OWN_TEST)
            result.append(f"# test_owed judges which files {shell_quote(u(change.path))} names")
    if any(reads(PYRIGHT, "", change.path) for change in diff):
        add(runs, PYRIGHT)
    return runs, result, bare


def packaged(diff: list[Change]) -> bool:
    """Whether every unit module is owed, by CI's full run: for any file under lib/, Markdown too."""
    return any(change.path.startswith("lib/") for change in diff)


def commands(diff: list[Change], tree: Tree, mapping: sm.SuiteMap,
             since: tuple[str, list[str], Tree | None] | None = None) -> list[str]:
    """The notes and commands for the diff; ``since`` is --carry's commit, the paths changed after it, and the
    checkout where it is the head's."""
    runs, result, _ = owe(diff, tree, mapping)
    if since:
        sha, changed, code = since
        runs, notes = carry(runs, sha, changed, tree, mapping, code)
        result += notes
    if any(change.path.startswith(sm.PACKAGE + "/prreview/") for change in diff) and (since is None or since[1]):
        result = [*OPTIONS, *result]
    if PYRIGHT in runs:
        result.append(PYRIGHT)
    if packaged(diff):
        result.append(UNIT_NOTE)
    units = [path for path in sorted(runs) if path.startswith(UNITS)]
    if units:
        result.append(unit_command(tree, [u(path[len(UNITS):-3]) for path in units]))
    fleet: list[str] = []
    mac: dict[str, tuple[str, bool]] = {}
    for path, args in sorted(runs.items()):
        if path in units or path == PYRIGHT:
            continue
        if path == HOSTILE_RUNNER:
            # The register, which platforms_of reads, holds suites, and this is a runner of them.
            result += [f"# CI on ubuntu: {path} --shard {shard}" for shard in sorted(args)]
            continue
        platforms = platforms_of(path)
        if "macos" not in platforms:
            result.append(f"# CI on {', '.join(platforms)}: " + shell_quote(u(path)))
            continue
        if path == FLEET:
            fleet = launcher_sections(tree, args) if args else launcher(tree)
            continue
        words = [quoted(u(path)), *sorted(quoted(u(arg)) for arg in args)]
        if path.endswith(".py"):
            words.insert(0, "python3")
        elif path == "ship-pr/scripts/test-post-merge-cleanup.sh":
            words.insert(0, "env SHIP_PR_TEST_JOBS=4")
        mac[path] = " ".join(words), not args
    result += [*fleet, *side_by_side(mac)]
    return [*result, SWEEP_NOTE, CARRIED_NOTE if since else CARRY_NOTE] if diff else result


def changed_since(args: list[str], sha: str) -> list[str]:
    """The paths that differ between sha and the head, or between their two merge bases."""
    base, head = endpoints(args)
    pairs = [(sha, head), tuple(git("merge-base", base, tip).strip() for tip in (sha, head))]
    return sorted({lat(path) for old, new in pairs for path in git(
        "diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none", old, new, "--").split("\0")[:-1]})


def run(args: list[str]) -> int:
    since = None
    tree = Tree(os.getcwd())
    if len(args) >= 4 and args[0] == "--base" and args[-2] == "--carry":
        args, sha = args[:-2], commit(args[-1])
        since = sha[:12], changed_since(args, sha), tree if endpoints(args)[1] == commit("HEAD") else None
    diff = changes(args)
    mapping = sm.read_suite_map(Report(actions=False), tree)
    if mapping is None:
        cli.exit_with(2, "invalid suite map, no commands selected")
    if since or (args[0] == "--base" and len(args) == 2):
        # Two reads: an edit staged and then undone in the working tree alone is no difference from HEAD there.
        unread = sorted({path for against in (["--cached", "HEAD"], []) for path in
                         git("diff", "--name-only", "-z", *against, "--").split("\0")[:-1]})
        if unread:
            where = shell_quote(u(lat(unread[0]))) + (f" and {len(unread) - 1} more" if len(unread) > 1 else "")
            if since:
                cli.exit_with(2, f"--carry judges commits, and there are uncommitted changes in {where}: commit them first")
            cli.say(f"# uncommitted changes were not read, in {where}")
    for line in commands(diff, tree, mapping, since):
        cli.say(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli.main("owed", run))

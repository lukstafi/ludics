"""ludics.suitetrace (#2036): what the hook records, which names a call reaches, and the verdict on a map."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from ludics import cijobs, cli, owed, proc, suitetrace
from ludics.checkprompts import suitemap
from ludics.checkprompts.bytes_view import lat
from ludics.checkprompts.registers import SKILL_SCRIPTS
from ludics.checkprompts.tree import Tree

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("unitrunner", ROOT / "scripts/run-python-tests.py")
assert spec and spec.loader
runner: Any = importlib.util.module_from_spec(spec)
sys.modules["unitrunner"] = runner  # its dataclasses look their module up
spec.loader.exec_module(runner)
ONE, TWO = "scripts/test-one.sh", "scripts/test-two.sh"
# The jobs and suites of a small checkout; `python` and `python-unit` must be there for cijobs.
SHARED = "Shared setup is what at least 2/3 of a suite's sections reach."
FEW = "A unit module is listed for what at most 1 unit modules reach, and for what it imports."
NO_INPUTS = "0 files read that owed.INPUTS gives no entry"
NONE_LEFT = "0 runs left out by 0 lines of the suite map"
JOBS = {"one": ONE, "two": TWO, "python": "", "python-unit": ""}


def scratch(case: unittest.TestCase) -> Path:
    made = tempfile.TemporaryDirectory()
    case.addCleanup(made.cleanup)
    return Path(made.name).resolve()


def needs_times(case: unittest.TestCase) -> None:
    """A volume that shows no read, or no copy, runs no trace. CI's must, so there a case is never skipped."""
    if os.environ.get("GITHUB_ACTIONS") != "true" and not suitetrace.times_tell(scratch(case)):
        case.skipTest("reads or copies leave no access time here")


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)


def commit(root: Path) -> None:
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=root, check=True, stdin=subprocess.DEVNULL)


def workflow() -> str:
    jobs = "".join(
        f"  {job}:\n    needs: changes\n    {cijobs.CONDITION.format(job=job)}\n    steps:\n      - run: {suite or 'true'}\n"
        for job, suite in JOBS.items())
    return "jobs:\n" + jobs


def suite_map(text: str) -> str:
    return f"{suitemap.HEADING}\n\n{SHARED}\n\n{FEW}\n\n```\n{text}```\n"


def called(command: list[str], out: Path, tree: Path) -> tuple[int, str]:
    """The command run in ``tree``, its status and what it printed."""
    printed = io.StringIO()
    before = os.getcwd()
    os.chdir(tree)
    try:
        with contextlib.redirect_stdout(printed):
            rc = suitetrace.run([command[0], str(out), *command[1:]])
    finally:
        os.chdir(before)
    return rc, printed.getvalue()


class Hook(unittest.TestCase):
    def test_calls_texts_and_imports_are_recorded_each_as_what_it_is(self) -> None:
        root = scratch(self)
        hits = root / "hits"
        hits.mkdir()
        write(root, {
            "lib/ludics/__init__.py": suitetrace.HOOK.replace("@HITS@", repr(str(hits))),
            "lib/ludics/used.py": "import os\nfrom ludics import idle\n"
                                  "def build():\n    return 1\nVALUE = build()\n"
                                  "class Box:\n    def get(self):\n        return [x for x in (idle.LIMIT,)]\n"
                                  "def read(name):\n    with open(os.path.join(os.path.dirname(__file__), name)) as f:\n"
                                  "        return f.read()\n",
            "lib/ludics/idle.py": "LIMIT = 3\ndef never():\n    pass\n",
            "lib/ludics/sub/__init__.py": "",
            "lib/ludics/sub/shipped.py": "def main():\n    pass\n",
        })
        copy = root / "elsewhere"
        shutil.copytree(root / "lib", copy / "lib")
        program = "from ludics import used; used.Box().get(); used.read('sub/shipped.py')"
        # A copy of the package under an emptied environment is traced all the same.
        subprocess.run([sys.executable, "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1]); " + program,
                        str(copy / "lib")], env={}, check=True, stdin=subprocess.DEVNULL)
        want = {"idle.py": ["(import)"], "used.py": ["(import)", "Box.get", "read"], "sub/shipped.py": ["(text)"]}
        self.assertEqual(suitetrace.recorded(hits), want)
        # A copy that is traced for another run records for both, as test_suitetrace.py's own do.
        (root / "again").mkdir()
        with (copy / "lib/ludics/__init__.py").open("a", encoding="utf-8") as f:
            f.write(suitetrace.HOOK.replace("@HITS@", repr(str(root / "again"))))
        for path in hits.iterdir():
            path.unlink()
        subprocess.run([sys.executable, "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1]); " + program,
                        str(copy / "lib")], env={}, check=True, stdin=subprocess.DEVNULL)
        self.assertEqual((suitetrace.recorded(hits), suitetrace.recorded(root / "again")), (want, want))


class Constants(unittest.TestCase):
    def reached(self, files: dict[str, str], module: str, function: str) -> set[tuple[str, str]]:
        root = scratch(self)
        write(root, {f"lib/ludics/{name}": text for name, text in {"__init__.py": "", **files}.items()})
        return suitetrace.Sources(Tree(str(root))).constants({module: {function}})

    def test_a_constant_is_followed_through_what_builds_it(self) -> None:
        files = {
            "a.py": "from ludics import b\nfrom ludics.pack.c import WORD as W\nOWN = 1\n"
                    "def one():\n    return b.TABLE\ndef two():\n    return W, OWN\ndef three():\n    return b.make()\n",
            "b.py": "from ludics.pack.c import WORD\ndef make():\n    return LEAF\nLEAF = 2\nTABLE = [make(), WORD]\nLONE = 3\n",
            "pack/__init__.py": "",
            "pack/c.py": "WORD = 'w'\n",
        }
        self.assertEqual(self.reached(files, "a.py", "one"),
                         {("b.py", "TABLE"), ("b.py", "make"), ("b.py", "LEAF"), ("pack/c.py", "WORD")})
        self.assertEqual(self.reached(files, "a.py", "two"), {("a.py", "OWN"), ("pack/c.py", "WORD")})
        # A constant that a module only imports and hands on is its defining module's; a circle ends.
        files["b.py"] = "from ludics.pack.c import WORD as TABLE\nfrom ludics.a import LOOP\n"
        files["a.py"] += "from ludics.b import LOOP\ndef four():\n    return LOOP\n"
        self.assertEqual(self.reached(files, "a.py", "one"), {("pack/c.py", "WORD")})
        self.assertEqual(self.reached(files, "a.py", "four"), set())
        # A function counts by its own calls, which the trace records.
        self.assertEqual(self.reached(files, "a.py", "three"), set())


    def test_an_import_in_a_form_that_is_not_read_is_refused(self) -> None:
        for name, line in (("dotted", "import ludics.b as b"), ("bare", "import ludics.b"), ("relative", "from .b import TABLE"),
                           ("star", "from ludics.b import *"), ("a package", "from ludics import pack")):
            with self.subTest(name), self.assertRaises(cli.Exit) as end:
                self.reached({"a.py": f"def one():\n    {line}\n", "b.py": "TABLE = 1\n", "pack/__init__.py": ""}, "a.py", "one")
            self.assertEqual(end.exception.rc, 2)
            self.assertIn("lib/ludics/a.py line 2: an import of the package", end.exception.message)


class Checkout(unittest.TestCase):
    """A small checkout: job one runs suite one, and job two suite two."""

    def setUp(self) -> None:
        self.root = scratch(self)
        self.out = self.root / "out"
        self.tree = self.root / "tree"
        write(self.tree, {
            SKILL_SCRIPTS: workflow(),
            ONE: "#!/bin/sh\n", TWO: "#!/bin/sh\n",
            "lib/ludics/__init__.py": "",
            "lib/ludics/a.py": "from ludics.b import LIMIT\ndef go():\n    return LIMIT\ndef stop():\n    pass\n",
            "lib/ludics/b.py": "LIMIT = 1\ndef never():\n    pass\n",
        })
        commit(self.tree)
        self.map(f"a.py\nb.py\n    {ONE}\n    {TWO}\n")
        self.trace(ONE, {"a.py": ["go", "go.<locals>.<lambda>"]})
        self.trace(TWO, {"a.py": ["stop"], "tests/__init__.py": ["x"]})

    def map(self, text: str) -> None:
        write(self.tree, {suitemap.README: suite_map(text)})

    def trace(self, suite: str, reached: dict[str, list[str]], rc: int = 0, commit: str = "HEAD", files: tuple[str, ...] = ()) -> None:
        item = suitetrace.Item(suite)
        record = {"commit": commit, "title": item.title, "rc": rc, "reached": reached, "files": [*files]}
        write(self.out, {item.stem + ".json": json.dumps(record)})

    def judge(self) -> tuple[int, list[str]]:
        rc, printed = called(["judge"], self.out, self.tree)
        return rc, printed.splitlines()


class Verdict(Checkout):
    def test_a_map_that_misses_nothing(self) -> None:
        self.assertEqual(self.judge(), (0, [NO_INPUTS, NONE_LEFT, "0 missing jobs in the suite map, 2 of 2 runs traced"]))
        # b.py is reached by suite one alone, by its constant.
        self.map(f"a.py\n    {ONE}\n    {TWO}\n\nb.py\n    {ONE}\n")
        self.assertEqual(self.judge()[0], 0)

    def test_a_suite_removed_from_one_line(self) -> None:
        self.map(f"a.py\n    {ONE}\n\nb.py\n    {ONE}\n    {TWO}\n")
        self.assertEqual(self.judge(), (1, [f"a.py: its line misses two, which runs stop (in {TWO})",
                                            f"LEFT OUT a.py: {TWO} (reached by stop)", NO_INPUTS,
                                            "1 runs left out by 1 lines of the suite map",
                                            "1 missing jobs in the suite map, 2 of 2 runs traced"]))
        self.map(f"a.py\n    {ONE}\n    {TWO}\n\nb.py\n    {TWO}\n")
        self.assertEqual(self.judge()[1][0], f"b.py: its line misses one, which runs LIMIT (in {ONE})")

    def test_a_part_is_judged_by_its_calls_and_a_constant_part_is_not(self) -> None:
        both = f"a.py\nb.py\n    {ONE}\n    {TWO}\n\n"
        self.map(both + f"a.py:go\n    {ONE}\n\nb.py:LIMIT\n    {TWO}\n")
        self.assertEqual(self.judge()[0], 0)
        self.map(both + f"a.py:go\n    {TWO}\n")
        self.assertEqual(self.judge()[1][0], f"a.py:go: its line misses one, which runs go (in {ONE})")

    def test_what_is_not_known_is_no_success(self) -> None:
        for name, spoil, want in (
            ("absent", lambda: (self.out / (suitetrace.Item(TWO).stem + ".json")).unlink(), "no trace"),
            ("cut short", lambda: write(self.out, {suitetrace.Item(TWO).stem + ".json": '{"commit": '}), "no trace"),
            ("another run's", lambda: write(self.out, {suitetrace.Item(TWO).stem + ".json": "{}"}), "not of this run"),
            ("failed", lambda: self.trace(TWO, {}, rc=3), "it exited 3"),
            ("another tree's", lambda: self.trace(TWO, {"gone.py": ["f"]}), "gone.py, which is no module"),
            ("malformed", lambda: self.trace(TWO, cast(dict[str, list[str]], {"a.py": "go"})), "no list of names"),
            ("an unknown commit's", lambda: self.trace(TWO, {}, commit="0" * 40), "are not this checkout's"),
            ("an older tree's", lambda: write(self.tree, {TWO: "#!/bin/sh\n:\n"}), "are not this checkout's"),
        ):
            with self.subTest(name):
                self.trace(TWO, {"a.py": ["stop"]})
                spoil()
                rc, lines = self.judge()
                self.assertEqual(rc, 2, lines)
                self.assertTrue(lines[0].startswith("NOT JUDGED ") and want in lines[0], lines)

    def test_a_gap_is_named_beside_what_is_not_known(self) -> None:
        self.map(f"a.py\nb.py\n    {TWO}\n")
        self.trace(TWO, {}, rc=1)
        rc, lines = self.judge()
        self.assertEqual((rc, len(lines)), (1, 8), lines)


class LeftOut(Checkout):
    """Suite two has the sections alpha, beta and gamma."""

    def setUp(self) -> None:
        super().setUp()
        write(self.tree, {TWO: '#!/bin/sh\nSECTIONS=(\n"alpha"\n"beta"\n"gamma"\n)\n'})
        commit(self.tree)
        self.sections(["go"], ["go"], ["stop"])

    def sections(self, *reached: list[str]) -> None:
        names = ("alpha", "beta", "gamma")
        for i, functions in enumerate(reached):
            item = suitetrace.Item(TWO, names[i], i, names)
            record: dict[str, object] = {"commit": "HEAD", "title": item.title, "rc": 0, "reached": {"a.py": functions}, "files": []}
            write(self.out, {item.stem + ".json": json.dumps(record)})

    def left(self, line: str) -> list[str]:
        """What the report says of a line of a.py; the exit status is that of the jobs alone."""
        self.map(f"a.py\n    {ONE}\n    {TWO} {line}\n\nb.py\n    {ONE}\n    {TWO}\n")
        rc, lines = self.judge()
        self.assertEqual((rc, lines[-1]), (0, "0 missing jobs in the suite map, 4 of 4 runs traced"))
        self.assertEqual(lines.pop(-3), NO_INPUTS)
        return lines[:-1]

    def test_a_section_left_out_is_named_and_shared_setup_is_not(self) -> None:
        # Two of three sections reach `go`, the share, so only `stop` names a section.
        want = [f"LEFT OUT a.py: {TWO} 'gamma' (reached by stop)", "1 runs left out by 1 lines of the suite map"]
        self.assertEqual(self.left("alpha"), want)
        self.assertEqual(self.left("gam"), [NONE_LEFT])
        self.assertEqual(self.left(""), [NONE_LEFT])
        # Below the share, each section that reaches it is named.
        self.sections(["go"], ["stop"], [])
        self.assertEqual(self.left("gamma")[0], f"LEFT OUT a.py: {TWO} 'alpha', {TWO} 'beta' (reached by go, stop)")

    def test_a_suite_with_a_section_not_traced_to_a_pass_is_not_reported(self) -> None:
        # `go` is shared setup by the whole suite, and by what is left of these traces it is alpha's alone.
        self.map(f"a.py\n    {ONE}\n    {TWO} gamma\n\nb.py\n    {ONE}\n    {TWO}\n")
        beta = self.out / (suitetrace.Item(TWO, "beta", 1).stem + ".json")
        short = json.loads(beta.read_text()) | {"rc": 1, "reached": {}}
        for name, spoil in (("short", lambda: beta.write_text(json.dumps(short))), ("missing", beta.unlink)):
            with self.subTest(name):
                spoil()
                rc, lines = self.judge()
                self.assertEqual(rc, 2)
                self.assertTrue(lines[0].startswith(f"NOT JUDGED {TWO} 'beta': "), lines)
                self.assertEqual(lines[1:-1], [f"NOT REPORTED {TWO}: 1 of its sections not traced to a pass, so which runs"
                                               " the map leaves out is unknown", NO_INPUTS, NONE_LEFT])

    def test_a_part_that_leaves_out_a_section(self) -> None:
        self.map(f"a.py\nb.py\n    {ONE}\n    {TWO}\n\na.py:stop\n    {TWO} alpha\n")
        self.assertEqual(self.judge()[1][0], f"LEFT OUT a.py:stop: {TWO} 'gamma' (reached by stop)")

    def test_the_share_is_the_one_line_of_the_map(self) -> None:
        self.assertLess(suitetrace.shared_setup(Tree(str(ROOT))), 1)
        text = suite_map(f"a.py\nb.py\n    {ONE}\n    {TWO} gamma\n")
        write(self.tree, {suitemap.README: text.replace("2/3", "3/3")})
        self.assertIn(f"LEFT OUT a.py: {TWO} 'alpha', {TWO} 'beta' (reached by go)", self.judge()[1])
        for name, spoiled in (("none", text.replace(SHARED, "")), ("two", text.replace(SHARED, f"{SHARED}\n{SHARED}")),
                              ("elsewhere", text.replace(SHARED, "") + f"\n## Next\n{SHARED}\n")):
            write(self.tree, {suitemap.README: spoiled})
            with self.subTest(name), self.assertRaises(cli.Exit) as end:
                self.judge()
            self.assertEqual(end.exception.rc, 2)
            self.assertIn("one line in lib/ludics/README.md that says what is shared setup", end.exception.message)


class UnitModules(Checkout):
    """Three unit modules: the first two call `stop`, which is one more than may stand for a line, and `go`."""

    def setUp(self) -> None:
        super().setUp()
        self.units = [f"lib/ludics/tests/test_{name}.py" for name in ("few", "imports", "other")]
        write(self.tree, dict(zip(self.units, ("import os\n", "from ludics.a import go\n", "from ludics import b\n"), strict=True)))
        commit(self.tree)
        self.few, self.imports, self.other = self.units
        self.trace(self.few, {"a.py": ["stop"]})
        self.trace(self.imports, {"a.py": ["stop"]})
        self.trace(self.other, {"b.py": ["never"]})

    def test_a_unit_module_is_left_out_of_what_it_imports_and_of_what_few_reach(self) -> None:
        # b.py's line leaves out the only one that reaches it, and a.py's the one that imports it, not the other of the two.
        rc, lines = self.judge()
        self.assertEqual((rc, lines[:2]), (0, [f"LEFT OUT a.py: {self.imports} (reached by stop)",
                                               f"LEFT OUT b.py: {self.other} (reached by never)"]))
        # An import that reaches nothing of the module names no line.
        self.trace(self.imports, {})
        self.assertEqual(self.judge()[1][0], f"LEFT OUT a.py: {self.few} (reached by stop)")
        self.map(f"a.py\nb.py\n    {ONE}\n    {TWO}\n    lib/ludics/tests/test_*.py\n")
        self.assertEqual(self.judge()[1][1], NONE_LEFT)

    def test_a_unit_module_not_traced_to_a_pass_leaves_all_of_them_unreported(self) -> None:
        self.trace(self.few, {}, rc=1)
        rc, lines = self.judge()
        self.assertEqual((rc, lines[1:-1]), (2, ["NOT REPORTED the unit modules: 1 of them not traced to a pass, so which runs"
                                                 " the map leaves out is unknown", NO_INPUTS, NONE_LEFT]))


class OneSuite(UnitModules):
    """The report on a suite by itself, as a worker traces the one they changed."""

    def only(self, name: str) -> tuple[int, list[str]]:
        rc, printed = called(["judge", "--only", name], self.out, self.tree)
        return rc, printed.splitlines()

    def test_a_unit_module_shows_the_lines_of_what_it_imports(self) -> None:
        # The other traces are not there, and a line that depends on them is said to.
        for path in self.out.iterdir():
            if path.name != suitetrace.Item(self.imports).stem + ".json":
                path.unlink()
        self.trace(self.imports, {"a.py": ["stop"], "b.py": ["never"]})
        self.assertEqual(self.only(self.imports), (0, [
            f"LEFT OUT a.py: {self.imports} (reached by stop)", "MAYBE LEFT OUT, by how many other runs reach the same: b.py", NO_INPUTS,
            "1 runs left out by 1 lines of the suite map", "0 missing jobs in the suite map, 1 of 1 runs traced"]))
        self.assertEqual(self.judge()[0], 2)
        self.assertEqual(self.only(self.few)[0], 2)  # its own trace is missing

    def test_a_suite_is_judged_with_each_of_its_sections(self) -> None:
        self.map(f"a.py\n    {ONE}\n\nb.py\n    {ONE}\n    {TWO}\n")
        want = (1, [f"a.py: its line misses two, which runs stop (in {TWO})", f"LEFT OUT a.py: {TWO} (reached by stop)", NO_INPUTS,
                    "1 runs left out by 1 lines of the suite map", "1 missing jobs in the suite map, 1 of 1 runs traced"])
        self.assertEqual(self.only(TWO), want)
        write(self.tree, {TWO: '#!/bin/sh\nSECTIONS=(\n"al pha"\n"beta"\n)\n'})
        commit(self.tree)
        for i, name in enumerate(names := ("al pha", "beta")):
            item = suitetrace.Item(TWO, name, i, names)
            write(self.out, {item.stem + ".json": json.dumps({"commit": "HEAD", "title": item.title, "rc": 0, "files": [],
                                                              "reached": {"a.py": ["go", "stop"][i:i + 1]}})})
        self.map(f"a.py\n    {ONE}\n    {TWO} beta\n\nb.py\n    {ONE}\n    {TWO}\n")
        rc, lines = self.only(TWO)
        self.assertEqual((rc, lines[0], lines[-1]), (0, f"LEFT OUT a.py: {TWO} 'al pha' (reached by go)",
                                                     "0 missing jobs in the suite map, 2 of 2 runs traced"))

    def test_only_the_path_of_a_suite_selects_and_it_selects_every_section(self) -> None:
        # The first prints as the second is spelled, and the last two share a name.
        names, accented = ("caf\u00e9", "caf\u00c3\u00a9", "dup", "dup"), "scripts/test-caf\u00e9 x.sh"
        items = [suitetrace.Item(lat(suite), lat(name), i, tuple(map(lat, names)))
                 for suite in (TWO, accented) for i, name in enumerate(names)] + [suitetrace.Item(ONE)]
        for suite, own in ((TWO, items[:4]), (accented, items[4:8]), (ONE, items[8:])):
            self.assertEqual(suitetrace.of_suite(items, suite), own)
        spelled = {f"{TWO} {name}" for name in names} | {f"{TWO} '{name}'" for name in names} | {item.shown for item in items[:4]}
        for name in sorted(spelled | {*names, "scripts/test-gone.sh", f"{ONE} usage", f"'{ONE}'", "scripts", "test_few", "", "'"}):
            with self.subTest(name), self.assertRaises(cli.Exit) as end:
                suitetrace.of_suite(items, name)
            self.assertEqual(end.exception.rc, 2)
            self.assertIn("is not the path of a traced suite", end.exception.message)

    def test_both_commands_refuse_a_section(self) -> None:
        write(self.tree, {TWO: '#!/bin/sh\nSECTIONS=(\n"gamma"\n)\n'})
        commit(self.tree)
        self.assertIn("1 runs traced", self.only(TWO)[1][-1])  # it has the section
        for args in (["judge", "--only", f"{TWO} 'gamma'"], ["run", "--only", f"{TWO} 'gamma'"]):
            with self.subTest(args[0]), self.assertRaises(cli.Exit) as end:
                called(args, self.out, self.tree)
            self.assertEqual(end.exception.rc, 2)
            self.assertIn("is not the path of a traced suite", end.exception.message)


class ChangedModules(Checkout):
    """The report on a pull request's own unit modules (#2255): one edited, one added, one renamed, one removed and
    one left as it was."""

    def setUp(self) -> None:
        super().setUp()
        names = ("added", "imports", "renamed", "gone", "old", "same")
        self.added, self.imports, self.renamed, gone, old, same = (f"lib/ludics/tests/test_{name}.py" for name in names)
        write(self.tree, {self.imports: "from ludics.a import go\n", old: "from ludics import b\n", gone: "", same: ""})
        commit(self.tree)
        (self.tree / old).rename(self.tree / self.renamed)
        (self.tree / gone).unlink()
        write(self.tree, {self.imports: "from ludics.a import go, stop\n", self.added: "import os\n",
                          "lib/ludics/tests/some_harness.py": "import os\n", ONE: "#!/bin/sh\n:\n"})
        commit(self.tree)
        for path in self.out.iterdir():
            path.unlink()  # so another run's trace is asked for in vain
        self.trace(self.imports, {"a.py": ["stop"]})
        self.trace(self.added, {"a.py": ["stop"]})
        self.trace(self.renamed, {"b.py": ["never"]})

    def changed(self, base: str = "HEAD^") -> tuple[int, list[str]]:
        rc, printed = called(["judge", "--changed", base], self.out, self.tree)
        return rc, printed.splitlines()

    def test_run_traces_the_unit_modules_of_the_diff_and_nothing_else(self) -> None:
        with patch.object(suitetrace, "run_items", return_value=1) as traced:
            self.assertEqual(called(["run", "--changed", "HEAD^", "--jobs", "2"], self.out, self.tree)[0], 1)
        chosen, _, jobs = traced.call_args.args
        self.assertEqual(([item.suite for item in chosen], jobs), ([self.added, self.imports, self.renamed], 2))

    def test_a_line_that_leaves_one_out_is_printed_and_fails_nothing(self) -> None:
        # Two reach `stop`, one more than may stand for a line, so only the one that imports a.py is left out.
        want = [f"LEFT OUT a.py: {self.imports} (reached by stop)", f"LEFT OUT b.py: {self.renamed} (reached by never)", NO_INPUTS,
                "2 runs left out by 2 lines of the suite map", "0 missing jobs in the suite map, 3 of 3 runs traced"]
        self.assertEqual(self.changed(), (0, want))
        # `go`, and b.py's constant by it, are reached by one of these, and by how many of the rest is unknown.
        self.trace(self.added, {"a.py": ["go"]})
        want.insert(2, "MAYBE LEFT OUT, by how many other runs reach the same: a.py, b.py")
        self.assertEqual(self.changed(), (0, want))

    def test_a_failed_trace_a_missing_trace_and_a_missing_job_are_red(self) -> None:
        self.trace(self.added, {"a.py": ["stop"]}, rc=1)
        rc, lines = self.changed()
        self.assertEqual((rc, lines[0]), (2, f"NOT JUDGED {self.added}: it exited 1, so its trace may be short"))
        (self.out / (suitetrace.Item(self.added).stem + ".json")).unlink()
        rc, lines = self.changed()
        self.assertEqual((rc, lines[0].split(": ")[:2]), (2, [f"NOT JUDGED {self.added}", "no trace"]))
        self.trace(self.added, {"a.py": ["stop"]})
        # No job of the live workflow that can be skipped names a unit module. Here one does.
        write(self.tree, {SKILL_SCRIPTS: workflow().replace(TWO, f"{TWO} {self.added}")})
        self.map(f"a.py\nb.py\n    {ONE}\n")
        commit(self.tree)
        rc, lines = self.changed("HEAD~2")
        self.assertEqual((rc, lines[0]), (1, f"a.py: its line misses two, which runs stop (in {self.added})"))

    def test_a_diff_without_one_is_green_at_once(self) -> None:
        (self.tree / self.renamed).unlink()
        write(self.tree, {"lib/ludics/a.py": "def go():\n    pass\n"})
        commit(self.tree)
        with patch.object(suitetrace, "trace", side_effect=AssertionError):
            for command in ("run", "judge"):
                self.assertEqual(called([command, "--changed", "HEAD^"], self.out, self.tree),
                                 (0, "no unit module differs from HEAD\\^, so there is nothing to trace\n"))


class Files(Checkout):
    def test_a_file_that_would_not_void_the_green_is_named(self) -> None:
        self.map(f"a.py\nb.py\n    {ONE}\n    {TWO}\n\nREADME.md\n    {ONE}\n")
        write(self.tree, {"README.md": "x\n", "NEW": "x\n"})
        commit(self.tree)
        read = ("README.md", "NEW", "lib/ludics/a.py", ONE)
        self.trace(ONE, {}, files=read)
        with patch.dict(owed.INPUTS, {ONE: ("lib/ludics/*",)}):
            # The map sends README.md to it, and the entry holds a.py.
            self.assertIn(f"NOT AN INPUT NEW: read by {ONE}", self.judge()[1])
            runs = [f"scripts/test-{i}.sh" for i in range(6)]
            with patch.object(suitetrace, "not_inputs", return_value={"NEW": {*runs}}):
                self.assertIn(f"NOT AN INPUT NEW: read by {', '.join(runs)}", self.judge()[1])
            self.assertEqual(self.judge()[1][1], "1 files read that owed.INPUTS gives no entry")
            self.assertEqual(self.judge()[0], 1)
        rc, lines = self.judge()  # without an entry it reads every path
        self.assertEqual((rc, lines[0]), (0, NO_INPUTS))

    def test_a_module_that_a_run_only_imports_is_read_and_not_run(self) -> None:
        """One that the access times miss, since git made the copy that was imported."""
        self.map(f"a.py\n    {ONE}\n    {TWO}\n\nb.py\n    {TWO}\n")
        self.trace(ONE, {"b.py": ["(import)"]}, files=(ONE,))
        self.trace(TWO, {})
        self.assertEqual(self.judge(), (0, [NO_INPUTS, NONE_LEFT, "0 missing jobs in the suite map, 2 of 2 runs traced"]))
        with patch.dict(owed.INPUTS, {ONE: ("lib/ludics/a.py",)}):
            rc, lines = self.judge()
        self.assertEqual((rc, lines[0]), (1, f"NOT AN INPUT lib/ludics/b.py: read by {ONE}"))

    def test_a_verb_or_an_import_that_an_entry_lacks_is_red(self) -> None:
        write(self.tree, {"lib/ludics/prreview/" + name: text for name, text in {
            "__init__.py": "", "__main__.py": "def _run():\n    from ludics.prreview import one, two\n",
            "one.py": "def go():\n    from ludics.b import LIMIT\n", "two.py": ""}.items()})
        commit(self.tree)
        self.map(f"a.py\nb.py\nprreview/__main__.py\nprreview/one.py\nprreview/two.py\n    {TWO}\n")
        self.trace(ONE, {}, files=("lib/ludics/b.py", "lib/ludics/prreview/one.py"))
        self.trace(TWO, {})
        for roots, unread in ((("one",), []), (("two",), ["b.py", "prreview/one.py"])):
            with self.subTest(roots), patch.dict(owed.LOADS, {ONE: roots}):
                rc, lines = self.judge()
                self.assertEqual((rc, [line for line in lines if line.startswith("NOT AN INPUT")]),
                                 (1 if unread else 0, [f"NOT AN INPUT lib/ludics/{name}: read by {ONE}" for name in unread]))

    def test_a_printed_name_is_one_word_of_its_line(self) -> None:
        """A file's, and a suite's own: bash reads each back, by whichever form the locale gives it."""
        files, suite = ["caf\u00e9.txt", "notes\nLEFT OUT extra"], "scripts/test-caf\u00e9\nLEFT OUT x.sh"
        self.trace(ONE, {}, files=(*files,))
        for locale in ("C", "C.UTF-8"):
            with self.subTest(locale), patch.dict(os.environ, {"LC_ALL": locale}), patch.dict(owed.INPUTS, {ONE: ()}):
                printed = self.judge()[1]
                self.assertEqual([line for line in printed if line.startswith("LEFT OUT")], [])
                named = [line for line in printed if line.startswith("NOT AN INPUT ")]
                item = suitetrace.Item(lat(suite))
                for texts, want in (([line.removeprefix("NOT AN INPUT ").removesuffix(f": read by {ONE}") for line in named], files),
                                    ([item.shown], [suite])):
                    self.assertNotIn("\n", "".join(texts))
                    back = proc.run_tool("bash", ["-c", "printf '<%s>' " + " ".join(texts)]).stdout
                    self.assertEqual(back, "".join(f"<{one}>" for one in want))

    def test_a_read_shows_and_a_look_does_not(self) -> None:
        needs_times(self)
        names = suitetrace.tracked(self.tree)
        self.assertIn("lib/ludics/a.py", names)
        suitetrace.set_back(self.tree, names)
        for command, want in (
            (":", []), ("git status --porcelain; ls -l lib/ludics; test -s lib/ludics/a.py; git log -p", []),
            ("cat lib/ludics/a.py", ["lib/ludics/a.py"]), ("cp -R lib copy", [name for name in names if name.startswith("lib/")]),
            ("ln -s scripts/test-one.sh link; sh link", [ONE]), ("rm scripts/test-two.sh", [TWO]),
            ("printf x >lib/ludics/b.py", []),
        ):
            with self.subTest(command):
                subprocess.run(["bash", "-ec", command], cwd=self.tree, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                self.assertEqual(suitetrace.was_read(self.tree, names), want)
                subprocess.run(["git", "checkout", "-q", "--", "."], cwd=self.tree, check=True)
                suitetrace.set_back(self.tree, names)

    def test_setting_the_times_back_is_no_change_to_git(self) -> None:
        """git compares a file's change time by the second, so a tree that takes longer to set back shows it."""
        real = suitetrace.git

        def git(*args: str, cwd: str | None = None) -> str:
            done = real(*args, cwd=cwd)
            if args[0] == "update-index":
                time.sleep(1.1)
            return done

        names = suitetrace.tracked(self.tree)
        with patch.object(suitetrace, "git", git):
            suitetrace.set_back(self.tree, names)
        self.assertEqual(suitetrace.was_read(self.tree, names), [])


def untraced(root: Path) -> set[str]:
    """The unit modules that CI's shards run and no trace does."""
    ran = {lat(f"lib/{module.replace('.', '/')}.py") for module in cast(list[str], runner.modules(root / "lib"))}
    return ran - {*suitemap.suites(Tree(str(root)))}


class Runs(unittest.TestCase):
    def test_every_unit_module_that_the_shards_run_is_traced(self) -> None:
        """The shards find a module anywhere below lib/, and the trace and the map in UNITS alone (#2255)."""
        self.assertEqual(untraced(ROOT), set(), f"put each directly in {owed.UNITS}, where a trace finds it")
        root, elsewhere = scratch(self), {"lib/test_probe.py", "lib/ludics/tests/sub/test_probe.py"}
        write(root, dict.fromkeys(elsewhere | {"lib/ludics/__init__.py", "lib/ludics/tests/__init__.py",
                                               "lib/ludics/tests/sub/__init__.py", "lib/ludics/tests/test_probe.py", "lib/ludics/tests/test_\u03c0.py"}, ""))
        self.assertEqual(untraced(root), elsewhere)

    def test_every_run_of_the_live_jobs_is_dealt_once_and_a_section_by_its_exact_name(self) -> None:
        tree = Tree(str(ROOT))
        jobs = cijobs.read_jobs(tree)
        runs = suitetrace.items(tree, jobs)
        units = {suite for suite in suitemap.suites(tree) if suite.startswith("lib/ludics/tests/")}
        self.assertEqual({run.suite for run in runs},
                         units | {suite for own in jobs.suites.values() for suite in own if not suite.endswith(".ps1")})
        self.assertEqual(len({run.stem for run in runs}), len(runs))
        run = next(run for run in runs if run.section == "execution leg")
        argv, env = run.command()
        listed = subprocess.run([*argv, "--list"], cwd=ROOT, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, check=False)
        self.assertEqual(listed.stdout.splitlines(), ["execution leg"], listed.stderr)

    def package(self, one: str, two: str) -> tuple[Path, Path]:
        """A checkout of the live package with these two suites, committed, and a place for the traces."""
        root = scratch(self)
        tree = root / "tree"
        shutil.copytree(ROOT / "lib", tree / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        modules = "\n".join(suitemap.modules(Tree(str(tree))))
        write(tree, {
            SKILL_SCRIPTS: workflow(),
            suitemap.README: suite_map(f"{modules}\n    {ONE}\n"),
            "scripts/py": (ROOT / "scripts/py").read_text(encoding="utf-8"),
            ONE: "#!/bin/sh\n" + one,
            TWO: "#!/bin/sh\n" + two,
        })
        commit(tree)
        return tree, root / "out"

    def test_a_run_traces_the_suite_on_a_clone(self) -> None:
        needs_times(self)
        # The second also writes a module of its own into its copy, as test_bytecode does.
        tree, out = self.package("exit 3\n", "scripts/py -m ludics.owed --help 2>/dev/null || [ $? = 2 ]\n"
                                 "printf 'def go():\\n    print(1)\\n' >lib/ludics/planted.py\n"
                                 "scripts/py -c 'from ludics import planted; planted.go()'\n")
        self.assertEqual(called(["run", "--only", TWO], out, tree)[0], 0)
        self.assertEqual(sorted(path.name for path in out.iterdir()), ["scripts%test-two.sh.json", "scripts%test-two.sh.log"])
        record = json.loads((out / "scripts%test-two.sh.json").read_text())
        self.assertLessEqual({TWO, "scripts/py", "lib/ludics/owed.py"}, {*record["files"]})
        self.assertNotIn(ONE, record["files"])
        self.assertIn("owed.py", record["reached"])
        self.assertNotIn("planted.py", record["reached"])
        rc, printed = called(["run", "--row", "0/2", "--jobs", "2"], out, tree)
        self.assertEqual(rc, 1)
        self.assertIn(f"FAILED {ONE}: ", printed)
        rc, printed = called(["judge"], out, tree)
        self.assertEqual(rc, 1)
        self.assertIn("owed.py: its line misses two, which runs ", printed)
        self.assertIn(f"NOT JUDGED {ONE}: it exited 3", printed)

    def test_the_callers_index_and_test_knobs_do_not_reach_a_run(self) -> None:
        needs_times(self)
        tree, out = self.package("env; echo x >new && git add new\n", ":\n")
        index = tree.parent / "index"
        shutil.copy(tree / ".git/index", index)
        before = index.read_bytes()
        knobs = {"GIT_INDEX_FILE": str(index), "SHIP_PR_TEST_CASES": "test_one", "SHIP_PR_TEST_SHARD": "0/9",
                 "TEST_FLEET_WORKER_WATCH": "1", "GITHUB_ACTIONS": "", "LATEST_KEPT": "1"}
        with patch.dict(os.environ, knobs):
            self.assertEqual(called(["run"], out, tree)[0], 0)
        self.assertEqual(index.read_bytes(), before)
        printed = (out / "scripts%test-one.sh.log").read_text().splitlines()
        seen = {name: value for name, _, value in (line.partition("=") for line in printed)}
        self.assertEqual({name: seen.get(name) for name in knobs},
                         {**dict.fromkeys(knobs), "GITHUB_ACTIONS": "true", "LATEST_KEPT": "1"})

    def test_the_launcher_fails_a_trace_without_its_tools(self) -> None:
        tools = scratch(self)
        for folder in os.environ["PATH"].split(os.pathsep):
            for tool in os.listdir(folder) if os.path.isdir(folder) else ():
                if tool != "tmux" and not (tools / tool).is_symlink():
                    (tools / tool).symlink_to(Path(folder, tool))
        runs = suitetrace.items(Tree(str(ROOT)), cijobs.read_jobs(Tree(str(ROOT))))
        argv, env = next(run for run in runs if run.section == "load").command()
        done = subprocess.run([str(tools / "bash"), *argv], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              env={**suitetrace.environment(), **env, "PATH": str(tools)}, check=False)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("FAIL: tmux not installed", done.stderr)

    def test_each_run_is_of_the_commit_it_records(self) -> None:
        needs_times(self)
        tree, out = self.package("echo first\n", ":\n")
        first = suitetrace.git("rev-parse", "HEAD", cwd=str(tree)).strip()
        write(tree, {ONE: "#!/bin/sh\necho second\n"})
        commit(tree)
        out.mkdir()
        before = os.getcwd()
        os.chdir(tree)
        self.addCleanup(os.chdir, before)
        with contextlib.redirect_stdout(io.StringIO()):
            suitetrace.trace(first, out, suitetrace.Item(ONE))
        self.assertEqual((out / "scripts%test-one.sh.log").read_text(), "first\n")

    def test_what_stands_at_an_output_is_replaced_and_never_opened(self) -> None:
        needs_times(self)
        tree, out = self.package("echo ran\n", ":\n")
        out.mkdir()
        kept = out.parent / "kept"
        kept.write_text("kept\n")
        names = [out / f"scripts%test-one.sh{suffix}" for suffix in (".log", ".json")]
        for kind in ("symlink", "FIFO", "file"):
            with self.subTest(kind):
                for path in names:
                    path.unlink(missing_ok=True)
                    if kind == "symlink":
                        path.symlink_to(kept)
                    elif kind == "FIFO":
                        os.mkfifo(path)
                    else:
                        path.write_text("old")
                self.assertEqual(called(["run", "--row", "0/2"], out, tree)[0], 0)
                self.assertEqual(names[0].read_text(), "ran\n")
                self.assertTrue(all(path.is_file() and not path.is_symlink() for path in names))
                self.assertEqual(kept.read_text(), "kept\n")
        names[1].unlink()
        names[1].mkdir()
        for refused in (out, kept):
            with self.subTest(refused=refused), self.assertRaises(cli.Exit) as end:
                called(["run", "--row", "0/2"], refused, tree)
            self.assertEqual(end.exception.rc, 2)
            self.assertIn("cannot write the traces", end.exception.message)

    def test_a_file_system_without_access_times_is_refused(self) -> None:
        tree, out = self.package("echo ran\n", ":\n")
        out.mkdir()
        for name, said in (("none move", list[str]()), ("all move", ["x"])):
            with self.subTest(name), patch.object(suitetrace, "was_read", return_value=said), self.assertRaises(cli.Exit) as end:
                called(["run", "--row", "0/2"], out, tree)
            self.assertIn("access times do not tell", end.exception.message)

    def test_a_file_system_whose_copies_read_nothing_is_refused(self) -> None:
        """A link stands in for a copy that shares its source's blocks."""
        needs_times(self)
        root = scratch(self)
        write(root, {"bin/cp": '#!/bin/sh\nexec ln "$1" "$2"\n'})
        with patch.dict(os.environ, {"PATH": f"{root}/bin:{os.environ['PATH']}"}):
            self.assertFalse(suitetrace.times_tell(root))
        with patch.object(shutil, "copyfile", os.link):
            self.assertFalse(suitetrace.times_tell(root))

    def test_a_hook_that_records_nothing_is_refused(self) -> None:
        root = scratch(self)
        write(root, {"lib/ludics/__init__.py": "", "scripts/py": "#!/bin/sh\n", ONE: "#!/bin/sh\n"})
        commit(root)
        before = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, before)
        with self.assertRaises(cli.Exit) as end:
            suitetrace.trace("HEAD", root, suitetrace.Item(ONE))
        self.assertEqual(end.exception.rc, 2)
        self.assertIn("the hook records nothing", end.exception.message)

    def test_usage(self) -> None:
        for args in ([], ["judge"], ["run"], ["run", "x", "--row"], ["run", "x", "--row", "2/2"], ["run", "x", "--jobs", "0"],
                     ["run", "x", "--other", "1"], ["run", "x", "--only", ONE, "--row", "0/1"], ["run", "x", "--changed", "HEAD", "--row", "0/1"],
                     ["run", "x", "--changed", "HEAD", "--only", ONE], ["judge", "x", "--only"], ["judge", "x", "--changed"], ["judge", "x", "--row", "0/1"]):
            with self.subTest(args), self.assertRaises(cli.Exit) as end:
                suitetrace.run(args)
            self.assertEqual(end.exception.rc, 2)

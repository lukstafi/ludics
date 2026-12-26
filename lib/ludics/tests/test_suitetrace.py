"""ludics.suitetrace (#2036): what the hook records, which names a call reaches, and the verdict on a map."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import cast
from unittest.mock import patch

from ludics import cijobs, cli, suitetrace
from ludics.checkprompts import suitemap
from ludics.checkprompts.registers import SKILL_SCRIPTS
from ludics.checkprompts.tree import Tree

ROOT = Path(__file__).resolve().parents[3]
ONE, TWO = "scripts/test-one.sh", "scripts/test-two.sh"
# The jobs and suites of a small checkout; `python` and `python-unit` must be there for cijobs.
SHARED = "Shared setup is what at least 2/3 of a suite's sections reach."
NONE_LEFT = "0 runs left out by 0 lines of the suite map"
JOBS = {"one": ONE, "two": TWO, "python": "", "python-unit": ""}


def scratch(case: unittest.TestCase) -> Path:
    made = tempfile.TemporaryDirectory()
    case.addCleanup(made.cleanup)
    return Path(made.name).resolve()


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
    return f"{suitemap.HEADING}\n\n{SHARED}\n\n```\n{text}```\n"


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
    def test_calls_and_texts_are_recorded_and_imports_are_not(self) -> None:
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
        self.assertEqual(suitetrace.recorded(hits), {"used.py": ["Box.get", "read"], "sub/shipped.py": ["(text)"]})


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

    def trace(self, suite: str, reached: dict[str, list[str]], rc: int = 0, commit: str = "HEAD") -> None:
        item = suitetrace.Item(suite)
        record = {"commit": commit, "title": item.title, "rc": rc, "reached": reached}
        write(self.out, {item.stem + ".json": json.dumps(record)})

    def judge(self) -> tuple[int, list[str]]:
        rc, printed = called(["judge"], self.out, self.tree)
        return rc, printed.splitlines()


class Verdict(Checkout):
    def test_a_map_that_misses_nothing(self) -> None:
        self.assertEqual(self.judge(), (0, [NONE_LEFT, "0 missing jobs in the suite map, 2 of 2 runs traced"]))
        # b.py is reached by suite one alone, by its constant.
        self.map(f"a.py\n    {ONE}\n    {TWO}\n\nb.py\n    {ONE}\n")
        self.assertEqual(self.judge()[0], 0)

    def test_a_suite_removed_from_one_line(self) -> None:
        self.map(f"a.py\n    {ONE}\n\nb.py\n    {ONE}\n    {TWO}\n")
        self.assertEqual(self.judge(), (1, [f"a.py: its line misses two, which runs stop (in {TWO})",
                                            f"LEFT OUT a.py: {TWO} (reached by stop)",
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
        self.assertEqual((rc, len(lines)), (1, 7), lines)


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
            record = {"commit": "HEAD", "title": item.title, "rc": 0, "reached": {"a.py": functions}}
            write(self.out, {item.stem + ".json": json.dumps(record)})

    def left(self, line: str) -> list[str]:
        """What the report says of a line of a.py; the exit status is that of the jobs alone."""
        self.map(f"a.py\n    {ONE}\n    {TWO} {line}\n\nb.py\n    {ONE}\n    {TWO}\n")
        rc, lines = self.judge()
        self.assertEqual((rc, lines[-1]), (0, "0 missing jobs in the suite map, 4 of 4 runs traced"))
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
                                               " its lines leave out is unknown", NONE_LEFT])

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


class Runs(unittest.TestCase):
    def test_every_run_of_the_live_jobs_is_dealt_once_and_a_section_by_its_exact_name(self) -> None:
        tree = Tree(str(ROOT))
        jobs = cijobs.read_jobs(tree)
        runs = suitetrace.items(tree, jobs)
        self.assertEqual({run.suite for run in runs},
                         {suite for own in jobs.suites.values() for suite in own if not suite.endswith(".ps1")})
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
        tree, out = self.package("exit 3\n", "scripts/py -m ludics.owed --help 2>/dev/null || [ $? = 2 ]\n")
        self.assertEqual(called(["run", "--row", "1/2"], out, tree)[0], 0)
        self.assertEqual(sorted(path.name for path in out.iterdir()), ["scripts%test-two.sh.json", "scripts%test-two.sh.log"])
        rc, printed = called(["run", "--row", "0/2", "--jobs", "2"], out, tree)
        self.assertEqual(rc, 1)
        self.assertIn(f"FAILED {ONE}: ", printed)
        rc, printed = called(["judge"], out, tree)
        self.assertEqual(rc, 1)
        self.assertIn("owed.py: its line misses two, which runs ", printed)
        self.assertIn(f"NOT JUDGED {ONE}: it exited 3", printed)

    def test_the_callers_index_and_test_knobs_do_not_reach_a_run(self) -> None:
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
                     ["run", "x", "--other", "1"]):
            with self.subTest(args), self.assertRaises(cli.Exit) as end:
                suitetrace.run(args)
            self.assertEqual(end.exception.rc, 2)

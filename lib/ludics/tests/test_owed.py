"""Regression paths from the at-open checkpoints and the limits of narrowing."""

import contextlib
import shlex
import shutil
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import patch

from ludics import proc
from ludics.checkprompts import suitemap
from ludics.checkprompts.tree import Report, Tree

ROOT = Path(__file__).resolve().parents[3]
FLEET = "issue-wave/scripts/test-fleet-worker.sh"
BASH = "scripts/run-bash32.sh"
LAUNCH = f'{BASH} {FLEET} --jobs "$(scripts/py scripts/run-python-tests.py --print-jobs)"'

WHOLE = ('"""', '"""Edited. ')  # a module's docstring is no part, so the module's own line runs


def git(cwd: str, *args: str) -> None:
    done = proc.run_tool("git", args, cwd=cwd)
    if done.rc:
        raise AssertionError(done.stderr)


def commit(cwd: str) -> None:
    git(cwd, "add", "-A")
    git(cwd, "-c", "user.name=fixture", "-c", "user.email=f@example.org",
        "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")


class Selections(unittest.TestCase):
    def select(self, *paths: str) -> list[str]:
        result = proc.run_tool("scripts/py", ["-m", "ludics.owed", "--paths", *paths], cwd=str(ROOT))
        self.assertEqual(result.rc, 0, result.stderr + result.stdout)
        return result.stdout.splitlines()

    def test_1797_preflight(self) -> None:
        lines = self.select("lib/ludics/fleetworker/preflight.py")
        self.assertIn(f"{BASH} python3 issue-wave/scripts/test-fleet-execution.py", lines)
        fleet = [shlex.split(line)[2:] for line in lines if line.startswith(f"{BASH} {FLEET}")]
        self.assertEqual(len(fleet), 1)
        self.assertTrue({"preflight", "refresh", "the real checkout", "launch /", "execution", "wave kit"}
                        <= set(fleet[0]))

    def test_1803_reply_and_comment(self) -> None:
        lines = self.select("lib/ludics/prreview/reply.py", "lib/ludics/prreview/comment.py",
                            "ship-pr/scripts/test-pr-review-reply.sh")
        for name in ("reply", "retry", "lib", "status", "watch", "budget"):
            self.assertEqual(lines.count(f"{BASH} ship-pr/scripts/test-pr-review-{name}.sh"), 1)

    def test_guards_templates_and_uncovered(self) -> None:
        self.assertEqual(self.select("lib/ludics/README.md")[-2:], [
            "npx --yes pyright@1.1.414", "scripts/py scripts/run-python-tests.py --all"])
        lines = self.select("issue-wave/templates/shared/landing.md", "bad\nname")
        self.assertIn(f"{LAUNCH} 'wave kit'", lines)
        for name in ("fleetworker_wave", "fleetworker_wavecritiques", "fleetworker_waveabjudge",
                     "fleetworker_board", "checkprompts_cli_checks"):
            self.assertIn("scripts/py -m unittest ludics.tests.test_" + name, lines)
        self.assertIn("# no suite mapping: $'bad\\nname'", lines)

    def test_whole_beats_section_and_globs_expand(self) -> None:
        lines = self.select("lib/ludics/cli.py", "issue-wave/templates/foo")
        self.assertEqual([line for line in lines if line.startswith(f"{BASH} {FLEET}")], [LAUNCH])
        self.assertIn(f"{BASH} ship-pr/scripts/test-pr-review-lib.sh", lines)
        self.assertFalse(any("*" in line for line in lines))

    def test_special_hosts(self) -> None:
        lines = self.select("issue-wave/scripts/test-windows-driver.ps1", "scripts/test-workflow-reporters.py",
                            "ship-pr/scripts/test-pr-review-hostile.py")
        self.assertIn("# CI (windows): issue-wave/scripts/test-windows-driver.ps1", lines)
        self.assertIn("# CI (ubuntu): scripts/test-workflow-reporters.py", lines)
        self.assertIn("# CI (ubuntu): ship-pr/scripts/test-pr-review-hostile.py", lines)
        self.assertFalse(any(line.startswith(BASH) for line in lines))


class ReaderParts(unittest.TestCase):
    """Exercise committed-blob selection against the checked map, including the #1677 shape."""

    tree = Tree(str(ROOT))
    mapping: suitemap.SuiteMap

    @classmethod
    def setUpClass(cls) -> None:
        mapping = suitemap.read_suite_map(Report(actions=False), cls.tree)
        assert mapping is not None
        cls.mapping = mapping

    def select(self, edits: Mapping[str, tuple[str, str]]) -> list[str]:
        from ludics import owed

        diff = [owed.Change("lib/ludics/" + module, ("a", "b")) for module in edits]

        def sources(change: owed.Change) -> tuple[str, str]:
            return edits[change.path.removeprefix("lib/ludics/")]

        with patch.object(owed.Change, "sources", sources):
            return owed.commands(diff, self.tree, self.mapping)

    def test_one_config_reader(self) -> None:
        config = "fleetworker/config.py"
        old = "class Config:\n    x: str\n\ndef load_config(env):\n    return Config(\n        x='x',\n    )\n"
        new = ("DEFAULT_SKILLS_REPOSITORY = 'org/repo'\n" +
               old.replace("x: str", "x: str\n    skills_repository: str")
               .replace("x='x',", "x='x',\n        skills_repository=_or_default(env, 'KEY', DEFAULT_SKILLS_REPOSITORY),"))
        read = ("repo = ''", "repo = cfg.skills_repository")
        reader = {"fleetworker/lease.py": read}
        expected = self.select(reader)
        expected.append("# included in --all: ludics.tests.test_fleetworker_config")
        for addition in (new, new.replace("_or_default", "_unset_default"),
                         new.replace("_or_default(env, ", "env.get("),
                         new.split("\n", 1)[1].replace("DEFAULT_SKILLS_REPOSITORY", "''")):
            with self.subTest(addition=addition):
                self.assertCountEqual(self.select({config: (old, addition), **reader}), expected)
        for extra in ({}, {"fleetworker/lease.py": ("", "repo = cfg.other")},
                      {**reader, "fleetworker/slot.py": read}):
            self.assertIn(LAUNCH, self.select({config: (old, new), **extra}))
        for mixed in ("import sys\n" + new, new.replace("x='x'", "x='y'"),
                      new.replace("_or_default", "validate"), old.replace("x: str", "x: int"),
                      new.replace("'org/repo'", "42"), new.replace("DEFAULT_SKILLS_REPOSITORY", "DEFAULT_OTHER")):
            with self.subTest(mixed=mixed):
                self.assertIn(LAUNCH, self.select({config: (old, mixed), **reader}))

    def test_capacity_and_batch_wait(self) -> None:
        for module, before, after, sections in (
            ("registry", "def check_capacity(): return 1", "def check_capacity(): return 2",
             {"execution run", "execution assign", "execution slot", "execution tip-run", "wave kit"}),
            ("execution", "BATCH_SLOT_WAIT = '600'", "BATCH_SLOT_WAIT = '1800'",
             {"execution assign", "execution slot", "wave kit"}),
        ):
            with self.subTest(module=module):
                lines = self.select({f"fleetworker/{module}.py": (before, after)})
                self.assertIn(f"{LAUNCH} {shlex.join(sorted(sections))}", lines)
                self.assertEqual(f"{BASH} python3 issue-wave/scripts/test-fleet-execution.py" in lines,
                                 module == "registry")

    def test_knobs_by_verb(self) -> None:
        for name in ("merge_slot_wait", "stale_base", "never_started", "review_clocks"):
            with self.subTest(name=name):
                old = f"def {name}(env): return 1"
                lines = self.select({"prreview/knobs.py": (old, old.replace("1", "2"))})
                for suite in ("merge", "base-red", "checks-absent"):
                    self.assertEqual(f"{BASH} ship-pr/scripts/test-pr-review-{suite}.sh" in lines,
                                     name != "review_clocks")
                self.assertEqual(f"{BASH} ship-pr/scripts/test-pr-review-watch.sh" in lines,
                                 name in ("stale_base", "review_clocks"))
                self.assertNotIn(f"{BASH} ship-pr/scripts/test-pr-review-reply.sh", lines)
                self.assertIn("# included in --all: ludics.tests.test_prreview_parity", lines)


class CommittedRange(unittest.TestCase):
    """The command itself over commits on a copy of the live package, map and suites."""

    tmp: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = cls.enterClassContext(tempfile.TemporaryDirectory())
        tree = Tree(str(ROOT))
        shutil.copytree(ROOT / suitemap.PACKAGE, Path(cls.tmp) / suitemap.PACKAGE,
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in {*suitemap.suites(tree), *suitemap.FILES}:
            target = Path(cls.tmp) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copy(ROOT / name, target)
        git(cls.tmp, "init", "-q", "-b", "main")
        commit(cls.tmp)

    def select(self, path: str, old: str, new: str) -> list[str]:
        """The command's lines for one edit, at a tip that is not the checked-out HEAD."""
        git(self.tmp, "checkout", "-q", "-B", "edit", "main")
        target = Path(self.tmp) / path
        text = target.read_text(encoding="utf-8")
        self.assertIn(old, text)
        text = text.replace(old, new, 1)
        if path.endswith(".py"):
            compile(text, path, "exec")
        target.write_text(text, encoding="utf-8")
        commit(self.tmp)
        git(self.tmp, "checkout", "-q", "main")
        result = proc.run_tool(str(ROOT / "scripts/py"),
                               ["-m", "ludics.owed", "--base", "main", "--head", "edit"], cwd=self.tmp)
        self.assertEqual(result.rc, 0, result.stderr + result.stdout)
        return result.stdout.splitlines()

    def test_new_option_starts_with_its_classification(self) -> None:
        lines = self.select("lib/ludics/prreview/status.py", "\ndef run(",
                            "\ndef new(arg: str) -> bool:\n    return arg == '--new'\n\n\ndef run(")
        self.assertTrue(lines[0].startswith("# quick first check "), lines)
        self.assertEqual(lines[1], "scripts/py -m unittest ludics.tests.test_prreview_pathargs")
        self.assertIn("scripts/py scripts/run-python-tests.py --all", lines)
        self.assertNotIn("test_prreview_pathargs", "\n".join(
            self.select("lib/ludics/fleetworker/slot.py", *WHOLE)))

    def test_files_outside_the_package(self) -> None:
        self.assertEqual(self.select("scripts/wake-lab.sh", "\n", "\n# edit\n"), [
            f"{BASH} scripts/test-wake-lab-linux.sh",
            f"{BASH} scripts/test-wake-lab.sh"])
        self.assertEqual(self.select(".github/workflows/macos-weekly.yml", "\n", "\n# edit\n"), [
            f"{LAUNCH} 'shard selection'",
            "scripts/py -m unittest ludics.tests.test_localci",
            "scripts/py -m unittest ludics.tests.test_prreview_base",
            "# CI (ubuntu): scripts/test-workflow-reporters.py",
            f"{BASH} ship-pr/scripts/test-pr-review-api-contract.sh"])
        self.assertEqual(self.select("ship-pr/scripts/pr-review-api-contract.sh", "\n", "\n# edit\n"), [
            f"{BASH} ship-pr/scripts/test-pr-review-api-contract.sh"])

    def test_merge_build_without_its_neighbours(self) -> None:
        shards = f"{BASH} python3 scripts/test-python-shards.py"
        self.assertIn(shards, self.select("lib/ludics/prreview/mergebuild.py", *WHOLE))
        for name in ("commentonly", "mergedry", "buildhistory", "mergeref"):
            with self.subTest(name=name):
                self.assertNotIn(shards, self.select(f"lib/ludics/prreview/{name}.py", *WHOLE))

    def test_workflow_readers_through_the_gate(self) -> None:
        lines = self.select("lib/ludics/prreview/workflows.py", *WHOLE)
        for name in ("budget", "retry", "status", "watch"):
            self.assertIn(f"{BASH} ship-pr/scripts/test-pr-review-{name}.sh", lines)

    def test_or_pattern_arm(self) -> None:
        # The call changes with the pattern, so the arm's module is read from the blobs.
        lines = self.select("lib/ludics/fleetworker/__main__.py",
                            'case "log":\n            return workers.cmd_log(cfg, rest)',
                            'case "log" | "logs":\n            from ludics.fleetworker import stream\n\n'
                            '            return stream.cmd_stream(cfg, rest)')
        self.assertIn("# included in --all: ludics.tests.test_fleetworker_stream", lines)
        self.assertNotIn(LAUNCH, lines)

    def test_one_part(self) -> None:
        lines = self.select("lib/ludics/fleetworker/execution.py", 'BATCH_SLOT_WAIT = "1800"', 'BATCH_SLOT_WAIT = "2400"')
        self.assertIn(f"{LAUNCH} 'execution assign' 'execution slot' 'wave kit'", lines)


class Narrowing(unittest.TestCase):
    def test_git_range(self) -> None:
        from ludics import owed

        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q", "-b", "main")
            path = Path(tmp) / "old\nname"
            path.write_text("before\n")
            commit(tmp)
            git(tmp, "branch", "base")
            path.rename(Path(tmp) / "new name")
            commit(tmp)
            with contextlib.chdir(tmp):
                diff = owed.changes(["--base", "base"])
            self.assertCountEqual([item.path for item in diff], ["old\nname", "new name"])

    def test_parts_both_sides(self) -> None:
        from ludics import owed

        mapping: suitemap.SuiteMap = {key: [] for key in ("m.py", "m.py:f", "m.py:X")}
        change = owed.Change("lib/ludics/m.py", ("a", "b"))
        old = "import os\nX = 1\n@decorator\ndef f():\n    pass\n    return 1\n"

        def keys(new: str) -> list[str]:
            with patch.object(owed.Change, "sources", return_value=(old, new)):
                return owed.module_keys(change, "m.py", mapping)

        new = old.replace("    pass\n", "").replace("X = 1", "X = 2")
        self.assertEqual(keys(new), ["m.py:X", "m.py:f"])
        self.assertEqual(keys(old.replace("@decorator", "@other")), ["m.py:f"])
        for mixed in ("# extra\n" + new, new[10:], new + "g = 0\n", new + "def f(): pass\n",
                      new.replace("X = 2", "X = 2; Y = 1"), new + "!!!"):
            self.assertEqual(keys(mixed), ["m.py"])

    def test_dispatch_arm(self) -> None:
        from ludics import owed

        module = "fleetworker/__main__.py"
        mapping: suitemap.SuiteMap = {key: [] for key in (module, owed.DISPATCH, "fleetworker/workers.py",
                                                        "fleetworker/preflight.py")}
        old = ('def run_verb(v):\n    match v:\n        case "log": return workers.cmd_log()\n'
               '        case "other": return preflight.cmd_refresh()\n')
        def keys(new: str) -> list[str]:
            with patch.object(owed.Change, "sources", return_value=(old, new)):
                return owed.module_keys(owed.Change(module, ("a", "b")), module, mapping)

        edit = old.replace("cmd_log()", "cmd_log(1)")
        self.assertEqual(keys(edit), [owed.DISPATCH, "fleetworker/workers.py"])
        self.assertEqual(keys("import os\n" + edit), [module, "fleetworker/workers.py"])
        guarded = old.replace('case "log":', 'case "log" if v: return preflight.cmd_log()\n        case "log":')
        self.assertEqual(keys(guarded), [owed.DISPATCH, "fleetworker/preflight.py"])
        for pattern, called in (('"log" | "logs"', ["fleetworker/workers.py"]), ('"log" | _', [])):
            old = old.replace('case "log"', f"case {pattern}")
            self.assertEqual(keys(old.replace("cmd_log()", "cmd_log(1)")), [owed.DISPATCH, *called])
            old = old.replace(f"case {pattern}", 'case "log"')

    def test_sections_and_shared_helpers(self) -> None:
        from ludics import owed

        source = ('SECTIONS=(\n"first"\n"last"\n)\nsetup\nsection "first" && {\n'
                  'f() {\n  :\n}\ncat <<EOF\n}\nEOF\none\n}\nhelper() {\n  shared\n}\n'
                  'section "last" && {\ntwo\n}\nfooter\n')

        def selected(new: str) -> list[str]:
            return owed.confined(source, new, owed.sections(source), owed.sections(new))

        self.assertEqual(selected(source.replace("one", "extra\none")), ["first"])
        self.assertEqual(selected(source.replace("one", "1").replace("two", "2")), ["first", "last"])
        for shared in ("shared", "setup", "footer", "first", "SECTIONS"):
            self.assertEqual(selected(source.replace(shared, "other", 1)), [])
        source = source.replace("}\nhelper", "} # end\nhelper")
        self.assertEqual(selected(source.replace("shared", "other")), [])

    def test_live_sections(self) -> None:
        from ludics import owed

        source = (ROOT / FLEET).read_bytes().decode("latin1")
        spans = owed.sections(source)
        self.assertIn("fixture copy", spans)
        self.assertIn("usage", spans)
        self.assertFalse(any(a <= source.index("need_slot_fixture() {") < b for a, b in spans.values()))

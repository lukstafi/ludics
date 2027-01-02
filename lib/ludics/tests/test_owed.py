"""Regression paths from the at-open checkpoints and the limits of narrowing."""

import ast
import contextlib
import json
import os
import re
import shlex
import shutil
import tempfile
import unittest
from collections.abc import Mapping
from fnmatch import fnmatchcase
from pathlib import Path
from unittest.mock import patch

from ludics import cli, owed, proc
from ludics.checkprompts import suitemap
from ludics.checkprompts.registers import SKILL_SCRIPTS
from ludics.checkprompts.tree import Report, Tree

ROOT = Path(__file__).resolve().parents[3]
FLEET = "issue-wave/scripts/test-fleet-worker.sh"
BASH = "scripts/run-bash32.sh"
LAUNCH = f'{BASH} {FLEET} --jobs "$(scripts/py scripts/run-python-tests.py --print-jobs)"'

WHOLE = ('"""', '"""Edited. ')  # a module's docstring is no part, so the module's own line runs


def runs(printed: str) -> list[str]:
    """The printed lines, with each suite of a command of several as the line that runs it alone: a
    unit module, a suite of the side-by-side command, a section of the launcher, and the launcher
    once for all its shards. So is a suite printed in parts, which come in any order and command."""
    lines: list[str] = []
    shards: list[str] = []
    printed = printed.replace(f" {owed.JOBS}\n", "\n").removesuffix(f" {owed.JOBS}")  # of the unit modules, its only place at an end
    for line in printed.replace(" \\\n", " ").splitlines():
        words = shlex.split(line) if line.startswith((BASH + " --jobs ", owed.UNIT_RUN)) else []
        if line.startswith(owed.UNIT_RUN):
            lines += [f"scripts/py -m unittest ludics.tests.{name}" for name in words[len(owed.UNIT_RUN.split()):]]
        elif line.startswith(LAUNCH + " "):
            lines += [f"{LAUNCH} {owed.quoted(name)}" for name in shlex.split(line.removeprefix(LAUNCH))]
        elif words and " --shard " in words[3]:
            shards += [suite.rsplit(" ", 1)[1] for suite in words[3:]]
            lines += [LAUNCH] if len(shards) == int(shards[-1].split("/")[1]) else []
        else:
            lines += [f"{BASH} {suite}" for suite in words[3:]] or [line]
    if shards != [f"{i}/{len(shards)}" for i in range(len(shards))]:
        raise AssertionError(shards)
    parts: dict[str, list[str]] = {}
    whole: list[str] = []
    for line in lines:
        part = re.fullmatch(rf"({BASH}) env SHIP_PR_TEST_SHARD=(\d+/\d+)( .+)", line)
        if part:
            parts.setdefault(part[1] + part[3], []).append(part[2])
        else:
            whole.append(line)
    for suite, found in parts.items():
        if sorted(found) != [f"{i}/{len(found)}" for i in range(len(found))]:
            raise AssertionError(suite, found)
    return [*whole, *parts]


def launch(*selectors: str) -> list[str]:
    """The lines of ``runs`` for the launcher sections that the selectors match, in the launcher's order."""
    names = suitemap.sections(Tree(str(ROOT)), FLEET)
    assert isinstance(names, list)
    return [f"{LAUNCH} {owed.quoted('--exact=' + name)}" for name in names if any(one in name for one in selectors)]


def launched(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(LAUNCH)]


def git(cwd: str, *args: str) -> None:
    done = proc.run_tool("git", args, cwd=cwd)
    if done.rc:
        raise AssertionError(done.stderr)


def assignment(path: str, name: str) -> tuple[str, str]:
    """The live line binding the name, whatever its value, and the same line with another one."""
    found = re.findall(rf"(?m)^{name} = .*$", (ROOT / path).read_text(encoding="utf-8"))
    if len(found) != 1:
        raise AssertionError(f"{path}: {len(found)} lines bind {name}")
    return found[0], f"{name} = None"


def commit(cwd: str) -> None:
    git(cwd, "add", "-A")
    git(cwd, "-c", "user.name=fixture", "-c", "user.email=f@example.org",
        "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")


class Selections(unittest.TestCase):
    def select(self, *paths: str) -> list[str]:
        result = proc.run_tool("scripts/py", ["-m", "ludics.owed", "--paths", *paths], cwd=str(ROOT))
        self.assertEqual(result.rc, 0, result.stderr + result.stdout)
        return runs(result.stdout)

    def test_1797_preflight(self) -> None:
        lines = self.select("lib/ludics/fleetworker/preflight.py")
        self.assertIn(f"{BASH} python3 issue-wave/scripts/test-fleet-execution.py", lines)
        self.assertLessEqual({*launch("preflight", "refresh", "the real checkout", "launch /", "execution", "wave kit")},
                             {*lines})

    def test_1803_reply_and_comment(self) -> None:
        lines = self.select("lib/ludics/prreview/reply.py", "lib/ludics/prreview/comment.py",
                            "ship-pr/scripts/test-pr-review-reply.sh")
        for name in ("reply", "retry", "lib", "status", "watch", "budget"):
            self.assertEqual(lines.count(f"{BASH} ship-pr/scripts/test-pr-review-{name}.sh"), 1)

    def test_files_that_are_no_module(self) -> None:
        """What each of these printed was only `# no suite mapping`, or left the named suites out."""
        fleet, execution, misses = (f"{BASH} {FLEET}", f"{BASH} python3 issue-wave/scripts/test-fleet-execution.py",
                                    f"{BASH} python3 issue-wave/scripts/test-cache-misses.py")
        reviews = [f"{BASH} ship-pr/scripts/test-pr-review-{name}.sh" for name in ("lib", "merge", "status", "watch")]
        shards = f"{BASH} python3 scripts/test-python-shards.py"
        contract = f"{BASH} ship-pr/scripts/test-pr-review-api-contract.sh"

        def units(*names: str) -> list[str]:
            return [f"scripts/py -m unittest ludics.tests.test_{name}" for name in names]

        for path, want in (
            ("lib/ludics/prreview/runevidence.py", [reviews[1], reviews[3], *units("prreview_runevidence", "prreview_mergedry", "prreview_mergeline")]),
            ("lib/ludics/prreview/gate.py", [*reviews, *launch("prs ("), shards]),
            ("lib/ludics/prreview/ere.py", [*reviews, *launch("prs ("), shards]),
            ("lib/ludics/prreview/images.py", [*reviews, *launch("prs ("), shards, contract]),
            ("lib/ludics/prreview/checkruns.py", [*reviews, *launch("prs (", "usage"), shards, contract, misses]),
            ("ship-pr/scripts/pr-review.sh", [*reviews, *units(*(f"prreview_{name}" for name in (
                "base", "body", "localreview", "merge", "mergebuild", "parity", "pathargs", "scan", "watch", "writers")))]),
            ("issue-wave/scripts/fleet-worker.sh", [fleet, execution, misses, reviews[1], *units(
                "checkprompts_cli", "checkprompts_cli_checks", "fleetworker_loopstatement", "fleetworker_stream",
                "fleetworker_wave_review", "peerplan", "peerplan_runs", "prreview_mergebuild")]),
            ("scripts/py", [f"{BASH} scripts/test-py.sh", fleet, execution, misses, *reviews, shards,
                            f"{BASH} scripts/test-check-scratch-dirs.sh", f"{BASH} scripts/test-preflight.sh"]),
            ("scripts/wake-lab.sh", [execution, *units("fleetworker_wave_queue")]),
            ("scripts/wake-lab-wsl.sh", [f"{BASH} scripts/test-wake-lab{name}.sh" for name in ("", "-linux")]),
            ("scripts/wake-lab-idle.sh", [f"{BASH} scripts/test-wake-lab-idle.sh"]),
            ("scripts/run-python-tests.py", [f"{BASH} python3 scripts/test-python-shards.py"]),
            ("scripts/run-against-base.sh", [f"{BASH} scripts/test-run-against-base.sh", *units("prreview_runevidence")]),
            *((f"scripts/check-{guard}.sh", [f"{BASH} scripts/test-check-{guard}.sh"]) for guard in (
                "bidi-controls", "jq-shapes", "mkdir-claims", "parse-guards", "ps-pipes", "scratch-dirs")),
            ("scripts/check-prompts.sh", units("checkprompts_cli", "checkprompts_cli_checks")),
            ("scripts/check-mac-addresses.sh", [f"{BASH} scripts/test-preflight.sh"]),
            ("issue-planning/SKILL.md", units("agecheck", "planclaim", "checkprompts_cli")),
            ("scripts/check-silent-setup.sh", [*launch("section call listing", "section leftover check"),
                                               f"{BASH} scripts/test-preflight.sh"]),
            ("scripts/guard-import-closure.py", [f"{BASH} scripts/test-preflight.sh"]),
            ("lib/ludics/README.md", ["scripts/py -m unittest ludics.tests.test_owed"]),
            ("ship-pr/scripts/run-pr-review-hostile.sh", ["# CI on ubuntu: ship-pr/scripts/test-pr-review-hostile.py"]),
            ("ship-pr/scripts/post-merge-cleanup.sh", [
                f"{BASH} env SHIP_PR_TEST_JOBS=4 ship-pr/scripts/test-post-merge-cleanup.sh", *units("postmergecleanup")]),
            ("issue-wave/scripts/bg-run.sh", [f"{BASH} issue-wave/scripts/test-bg-run.sh",
                                              *launch("board", "conclude --from-bg-run", "execution slot", "wave kit"), *units("bgrun", "peerplan")]),
            ("issue-wave/scripts/cache-misses.py", [misses]),
            ("scripts/preflight.sh", [f"{BASH} scripts/test-preflight.sh", *launch("the real checkout"), *units("owed")]),
            ("scripts/run-bash32.sh", [f"{BASH} scripts/test-run-bash32.sh"]),
            ("scripts/run-suites.sh", [f"{BASH} scripts/test-{name}.sh" for name in ("run-suites", "run-bash32", "preflight")]),
            ("scripts/install-linux.sh", [f"{BASH} python3 scripts/test-install-linux.py", *units("checkprompts_cli")]),
            ("scripts/fleet-peers.py", [f"{BASH} python3 scripts/test-fleet-peers.py", *units("checkprompts_cli")]),
            ("scripts/age-check.sh", units("agecheck")),
            (SKILL_SCRIPTS, [shards, f"{BASH} scripts/test-preflight.sh", "# CI on ubuntu: scripts/test-workflow-reporters.py",
                             *units("bash5", "cijobs", "localci", "owed", "prreview_base", "suitetrace")]),
            *((f".github/workflows/{name}.yml", ["# CI on ubuntu: scripts/test-workflow-reporters.py", *units("bash5")])
              for name in ("api-contract", "base-watch-reusable", "macos-weekly", "recorded-times-weekly", "suite-map-weekly",
                           "windows-git-bash")),
            (".github/workflows/base-watch.yml", units("bash5")),
            ("lib/ludics/fleetworker/supervision.py", units("fleetworker_workers", "fleetworker_wave_heartbeat")),
        ):
            with self.subTest(path):
                lines = self.select(path)
                for command in want:
                    self.assertTrue(any(line == command or line.startswith(command + " ") for line in lines), command)
                self.assertNotIn("# no suite mapping", "\n".join(lines))

    def test_a_sourced_library_selects_the_suites_that_source_it(self) -> None:
        review = "ship-pr/scripts/test-pr-review-"
        every = [path for path in suitemap.suites(Tree(str(ROOT))) if fnmatchcase(path, owed.PR_REVIEW)]
        self.assertIn(review + "watch.sh", every)
        self.assertLessEqual({f"{BASH} {path}" for path in every}, {*self.select(review + "lib.sh")})
        base = [line.rsplit("-", 1)[1] for line in self.select(review + "base-lib.sh") if line.startswith(BASH)]
        self.assertEqual(sorted(base), ["lib.sh", "pushless.sh", "red.sh", "settle.sh", "verdict.sh"])
        self.assertEqual([line for line in self.select(review + "merge.sh") if line.startswith(BASH)], [f"{BASH} {review}merge.sh"])

    def test_which_lines_source_a_library(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            scripts.mkdir()
            for name, text in (
                ("lib", ""), ("quoted", 'source "$HERE/test-lib.sh"\n'), ("dot", "  . ./test-lib.sh || exit 2\n"),
                ("through", ". 'test-dot.sh'\n"), ("comment", '# source "$HERE/test-lib.sh"\n'),
                ("runs", '"$HERE/test-lib.sh"\n'), ("other", 'source "$HERE/test-lib.sh.bak"\nsource "$HERE/my-test-lib.sh"\n'),
            ):
                (scripts / f"test-{name}.sh").write_text(text, encoding="utf-8")
            self.assertEqual(sorted(owed.sourcing(Tree(tmp), "scripts/test-lib.sh")),
                             [f"scripts/test-{name}.sh" for name in ("dot", "quoted", "through")])

    def test_a_unit_module_that_imports_the_changed_module_is_noted_unless_its_line_names_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / owed.UNITS
            tests.mkdir(parents=True)
            for name, text in (
                ("named", "from ludics.pack import mod\n"), ("module", "from ludics.pack import other, mod as m\n"),
                ("name", "def f():\n    from ludics.pack.mod import go\n"), ("dotted", "import ludics.pack.mod\n"),
                ("sibling", "from ludics.pack import model\n"), ("text", "NAME = 'ludics.pack.mod'\n"), ("broken", "from ludics.pack import mod\ndef\n"),
                ("long", "from ludics.pack import (  # both\n    other,\n    mod,\n)\n"), ("split", "from ludics.pack \\\n    import mod\n"),
                ("inline", "if NAME: from ludics.pack import mod\n"), ("comment", "from ludics.pack import (\n    # set up (once)\n    mod,)\n"),
                ("above", "from ..pack import mod\n"), ("top", "from .. import pack\n"), ("beside", "from .pack import mod\n"),
                ("up", "from ..pack.mod import go\n"),
            ):
                (tests / f"test_{name}.py").write_text(text, encoding="utf-8")
            path, line = "lib/ludics/pack/mod.py", [(owed.UNITS + "test_named.py",)]
            tree = Tree(tmp)
            _, notes = owed.select(owed.Change(path), [], tree, {"pack/mod.py": line})
            self.assertEqual(notes, [f"# these import {path} {owed.IMPORT_NOTE} test_above test_broken test_comment test_dotted"
                                    " test_inline test_long test_module test_name test_split test_up"])
            line += [(owed.UNITS + f"test_{name}.py",)
                     for name in ("above", "broken", "comment", "dotted", "inline", "long", "module", "name", "split", "up")]
            self.assertEqual(owed.select(owed.Change(path), [], tree, {"pack/mod.py": line})[1], [])

    def test_the_note_on_importers_quotes_each_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / owed.UNITS
            tests.mkdir(parents=True)
            names = ["test_$(echo bad)'x", "test_caf\u00e9", "test_two\nlines"]
            for name in names:
                (tests / f"{name}.py").write_text("import ludics.pack.mod\n", encoding="utf-8")
            for locale in ("C", "C.UTF-8"):  # bash spells the \u00e9 by its locale, and reads either form back
                with self.subTest(locale), patch.dict(os.environ, {"LC_ALL": locale}):
                    _, [note] = owed.select(owed.Change("lib/ludics/pack/mod.py"), [], Tree(tmp), {"pack/mod.py": []})
                    self.assertNotIn("\n", note)
                    words = proc.run_tool("bash", ["-c", "printf '<%s>' " + note.partition(owed.IMPORT_NOTE)[2]]).stdout
                    self.assertEqual(words, "".join(f"<{name}>" for name in sorted(names)))

    def test_markdown_owes_no_type_check(self) -> None:
        self.assertNotIn(owed.PYRIGHT, self.select("lib/ludics/README.md", "ship-pr/SKILL.md"))
        self.assertIn(owed.UNIT_NOTE, self.select("lib/ludics/README.md"))
        self.assertIn(owed.PYRIGHT, self.select("lib/ludics/README.md", "lib/ludics/owed.py"))

    def test_a_module_every_fleet_verb_imports_selects_both_fleet_suites(self) -> None:
        """A break at import stops every verb, and cijobs.py skips the job of the suite a line leaves out."""
        done = proc.run_tool("scripts/py", ["-c", "import sys, ludics.fleetworker.__main__\nprint(*sys.modules)"], cwd=str(ROOT))
        mapping = suitemap.read_suite_map(Report(actions=False), Tree(str(ROOT)))
        assert mapping is not None
        loaded = [name.replace(".", "/").removeprefix("ludics/") + ".py" for name in done.stdout.split()
                  if name.startswith("ludics.")]
        self.assertIn("prreview/threads.py", loaded)
        self.assertIn("fleetworker/registry.py", loaded)
        keys = [key for key in mapping if key.split(":")[0] in loaded]
        self.assertIn("prreview/knobs.py:PICKUP", keys)
        self.assertEqual({key for key in keys if ":" not in key}, {*loaded} & {*suitemap.modules(Tree(str(ROOT)))})
        for key in keys:
            with self.subTest(key):
                self.assertLessEqual({FLEET, "issue-wave/scripts/test-cache-misses.py"}, {run[0] for run in mapping[key]})

    def test_a_changed_review_suite_names_its_hostile_shard(self) -> None:
        cut = ["test-pr-review-checks-absent.sh", "test-pr-review-merge.sh"]
        tree = Tree(str(ROOT))
        with patch.object(owed, "cuts", return_value=cut):
            for name, shard in (("api-contract", 0), ("budget", 0), ("checks-absent", 1), ("lib", 1), ("merge", 2), ("watch", 2)):
                with self.subTest(name):
                    path = f"ship-pr/scripts/test-pr-review-{name}.sh"
                    self.assertEqual([line for line in owed.commands([owed.Change(path)], tree, {}) if owed.HOSTILE_RUNNER in line],
                                     [f"# CI on ubuntu: {owed.HOSTILE_RUNNER} --shard {shard}/3"])
        # The live list, as the runner would read it.
        suites = [path.rsplit("/", 1)[1] for path in tree.files(owed.PR_REVIEW)]
        live = owed.cuts(tree, SKILL_SCRIPTS, "PR_REVIEW_HOSTILE_CUTS")
        self.assertEqual((live, set(live) - {*suites}), (sorted(live), set()))
        self.assertFalse([line for line in self.select("scripts/test-py.sh") if owed.HOSTILE_RUNNER in line])

    def test_carry_judges_the_hostile_shard(self) -> None:
        tree, change = Tree(str(ROOT)), owed.Change("ship-pr/scripts/test-pr-review-merge.sh")
        with patch.object(owed, "cuts", return_value=["test-pr-review-merge.sh"]):
            for path, want in (
                ("after-merge/SKILL.md", [f"# still counts at abc: {owed.HOSTILE_RUNNER} 1/2"]),
                ("scripts/py", [f"# void at abc: {owed.HOSTILE_RUNNER} 1/2, which reads scripts/py",
                                f"# CI on ubuntu: {owed.HOSTILE_RUNNER} --shard 1/2"]),
            ):
                with self.subTest(path):
                    lines = owed.commands([change], tree, {}, ("abc", [path], None))
                    self.assertEqual([line for line in lines if owed.HOSTILE_RUNNER in line], want)

    def test_the_unit_modules_are_one_command(self) -> None:
        done = proc.run_tool("scripts/py", ["-m", "ludics.owed", "--paths", "scripts/check-prompts.sh", "lib/ludics/owed.py"],
                             cwd=str(ROOT))
        self.assertEqual([line for line in done.stdout.splitlines() if "run-python-tests.py --modules test_" in line],
                         [f"{owed.UNIT_RUN} test_bash5 test_checkprompts_cli test_checkprompts_cli_checks test_cijobs test_fleetcutreport test_owed test_suitetrace {owed.JOBS}"])

    def test_unit_modules_run_side_by_side_where_their_times_say_it_gains(self) -> None:
        def command(times: Mapping[str, float], *names: str) -> str:
            table = {f"ludics.tests.{name}": seconds for name, seconds in times.items()}
            with patch.object(Tree, "read", return_value=f"X = 1\nMODULE_TIMINGS: dict[str, float] = {table}\n"):
                return owed.unit_command(Tree(str(ROOT)), [*names])

        gain = owed.UNIT_GAIN
        for times, side_by_side in (
            ({"test_a": 90}, False), ({"test_a": 90, "test_b": gain - 0.5}, False), ({"test_a": 90, "test_b": gain}, True),
            ({"test_a": gain, "test_b": gain / 2, "test_c": gain / 2}, True), ({"test_a": 1, "test_b": 1, "test_c": 1}, False),
        ):
            with self.subTest(times):
                self.assertEqual(command(times, *times), " ".join([owed.UNIT_RUN, *times, *([owed.JOBS] if side_by_side else [])]))
        # What has no record promises no gain, a whole missing table included.
        self.assertEqual(command({"test_a": 90}, "test_a", "test_new"), f"{owed.UNIT_RUN} test_a test_new")
        for source in (None, "MODULE_TIMINGS: dict[str, float] = {", "MODULE_TIMINGS: dict[str, float] = {'a': f()}"):
            with self.subTest(source), patch.object(Tree, "read", return_value=source):
                self.assertEqual(owed.unit_seconds(Tree(str(ROOT))), {})
        self.assertGreater(owed.unit_seconds(Tree(str(ROOT)))["ludics.tests.test_owed"], gain)

    def test_a_whole_launcher_run_is_its_shards(self) -> None:
        """The printed commands, run with a stand-in for run-bash32.sh that lists each shard's sections."""
        tree = Tree(str(ROOT))
        printed = owed.launcher(tree)
        shards = len(owed.cuts(tree, owed.MACOS_WEEKLY, "FLEET_WORKER_TEST_CUTS")) + 1
        self.assertEqual(len(printed), (shards + 1) // 2)
        listed: list[str] = []
        for command in printed:
            words = shlex.split(command.replace("\\\n", ""))
            self.assertEqual(words[:2], [BASH, "--jobs"])
            for shard in words[3:]:
                done = proc.run_tool("bash", ["-c", shard + " --list"], cwd=str(ROOT))
                self.assertEqual(done.rc, 0, done.stderr)
                listed += done.stdout.splitlines()
        self.assertEqual(listed, suitemap.sections(tree, FLEET))
        jobs = proc.run_tool("scripts/py", ["scripts/run-python-tests.py", "--print-jobs"], cwd=str(ROOT))
        self.assertEqual(int(jobs.stdout), owed.SIDE)

    def test_a_cut_list_that_is_not_one_line_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for text in ("", "  X: a|b\n  X: c\n"):
                (Path(tmp) / "w.yml").write_text(text, encoding="utf-8")
                with self.subTest(text), self.assertRaises(cli.Exit):
                    owed.cuts(Tree(tmp), "w.yml", "X")

    def test_what_no_suite_covers_says_so(self) -> None:
        for path, want in (
            ("lib/ludics/tests/fake.py", "# only unit modules import helper lib/ludics/tests/fake.py, and CI runs them all"),
            (".github/ship-pr-merge-build", "# no suite mapping: .github/ship-pr-merge-build, these preflight.sh guards"
                                            " list it: python-shards"),
            ("after-merge/SKILL.md", "# no suite mapping: after-merge/SKILL.md, these preflight.sh guards list it:"
                                 " prompt-fixtures prompt-checks-fixtures"),
            ("lib/ludics/prreview/__init__.py", "# no suite mapping: lib/ludics/prreview/__init__.py"),
        ):
            with self.subTest(path):
                self.assertIn(want, self.select(path))

    def test_only_unit_modules_import_the_helpers(self) -> None:
        tree = Tree(str(ROOT))
        for suite in suitemap.suites(tree):
            if suite.startswith(owed.UNITS):
                continue
            text = tree.read(suite) or ""
            if suite.endswith(".py"):
                names = [name for node in ast.walk(ast.parse(text)) if isinstance(node, (ast.Import, ast.ImportFrom))
                         for name in [getattr(node, "module", None) or "", *(a.name for a in node.names)]]
                self.assertFalse([name for name in names if name.startswith("ludics.tests")], suite)
            for helper in tree.files(owed.UNITS + "*.py"):
                if not helper.rsplit("/", 1)[-1].startswith(("test_", "__init__")):
                    self.assertNotIn(helper, text, suite)

    def test_the_note_on_sweeping_suites_is_the_same_for_every_path(self) -> None:
        for path in ("ship-pr/SKILL.md", "scripts/wake-lab-idle.sh", "scripts/test-py.sh", "lib/ludics/owed.py", "new"):
            with self.subTest(path):
                self.assertEqual(self.select(path)[-2:], [owed.SWEEP_NOTE, owed.CARRY_NOTE])

    def test_no_note_has_fixed_text_an_interactive_zsh_reads(self) -> None:
        """Every literal that opens with `#`, and the reasons the whole-file notes interpolate."""
        def opens(node: ast.AST) -> bool:
            while isinstance(node, (ast.BinOp, ast.JoinedStr)):
                node = node.left if isinstance(node, ast.BinOp) else node.values[0]
            return isinstance(node, ast.Constant) and str(node.value).startswith("#")

        tree = ast.parse(Path(owed.__file__).read_text(encoding="utf-8"))
        reasons = [node for function in tree.body if isinstance(function, ast.FunctionDef)
                   and function.name in ("outside", "why_whole", "fleet_sections")
                   for node in ast.walk(function) if isinstance(node, ast.Return)]
        texts = {part.value for node in [*filter(opens, ast.walk(tree)), *reasons] for part in ast.walk(node)
                 if isinstance(part, ast.Constant) and isinstance(part.value, str)} | {owed.UNCOMPARED}
        self.assertLessEqual({owed.UNIT_NOTE, owed.CARRY_NOTE, "# whole file ", "its sections are not the ones SECTIONS names"},
                             texts)
        self.assertEqual([text for text in sorted(texts) if re.search(r"""['"`()\[\]{}<>;&|]""", text)], [])

    def test_every_suite_that_judges_the_checkout_is_a_sweep(self) -> None:
        judge = re.compile(r'^expect "(this checkout|the current repository tree) passes|^(leaks|tracked)=.*\(', re.M)
        judges = [suite for suite in suitemap.suites(Tree(str(ROOT))) if re.fullmatch(r"scripts/test-[^/]+\.sh", suite)
                  and judge.search((ROOT / suite).read_text(encoding="utf-8"))]
        self.assertCountEqual(owed.SWEEPS, judges)

    def test_guards_templates_and_uncovered(self) -> None:
        lines = self.select("issue-wave/templates/shared/landing.md", "bad\nname")
        self.assertEqual(launched(lines), launch("wave kit"))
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
        self.assertIn("# CI on windows: issue-wave/scripts/test-windows-driver.ps1", lines)
        self.assertIn("# CI on ubuntu: scripts/test-workflow-reporters.py", lines)
        self.assertIn("# CI on ubuntu: ship-pr/scripts/test-pr-review-hostile.py", lines)
        self.assertFalse(any(line.startswith(BASH) for line in lines))


class SideBySide(unittest.TestCase):
    """The printed command is run by bash itself, with stand-ins that only say what they were given."""

    def test_the_printed_command_hands_each_suite_over_whole(self) -> None:
        names = ["prs (", "it's", "$HOME", 'a "b" $c `d` \\e !', "usage"]
        lines = [" ".join([FLEET, owed.JOBS, *map(owed.quoted, names)]), "python3 scripts/x.py", "scripts/y.sh"]
        with tempfile.TemporaryDirectory() as tmp:
            for path, text in ((BASH, 'printf "%s\\n" "$1" "$2"; shift 2; for c; do bash -c "$c"; done'),
                               ("scripts/py", "echo 7"), (FLEET, 'printf "[%s]\\n" "$@"'),
                               ("scripts/y.sh", 'echo "y $#"')):
                target = Path(tmp) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f"#!/bin/bash\n{text}\n", encoding="utf-8")
                target.chmod(0o755)
            (Path(tmp) / "scripts/x.py").write_text("print('x')\n", encoding="utf-8")
            [command] = owed.bash32(lines)
            done = proc.run_tool("bash", ["-c", command], cwd=tmp)
        self.assertEqual((done.rc, done.stdout.splitlines()),
                         (0, ["--jobs", "7", "[--jobs]", "[7]", *(f"[{name}]" for name in names), "x", "y 0"]))

    def test_several_suites_are_one_command_longest_first_and_one_is_as_it_was(self) -> None:
        def select(*paths: str) -> list[str]:
            done = proc.run_tool("scripts/py", ["-m", "ludics.owed", "--paths", *paths], cwd=str(ROOT))
            return [line for line in done.stdout.splitlines() if not line.startswith(("#", owed.UNIT_RUN))]

        cleanup = "ship-pr/scripts/test-post-merge-cleanup.sh"
        self.assertEqual(select("scripts/test-py.sh"), [f"{BASH} scripts/test-py.sh"])
        self.assertEqual(select(cleanup), [f"{BASH} env SHIP_PR_TEST_JOBS=4 {cleanup}"])
        misses = "issue-wave/scripts/test-cache-misses.py"
        self.assertEqual(select("scripts/test-py.sh", misses, cleanup), [
            f"{BASH} {owed.JOBS} \\", f"  'env SHIP_PR_TEST_JOBS=4 {cleanup}' \\", f"  'python3 {misses}' \\",
            "  scripts/test-py.sh"])


class SlotSized(unittest.TestCase):
    """The commands of selected launcher sections, as the launcher itself reads their arguments (#2181)."""

    SLOT = 1200

    def batches(self, module: str, cwd: str) -> list[list[str]]:
        """The sections each printed command runs, by the launcher's own --list."""
        done = proc.run_tool("scripts/py", ["-m", "ludics.owed", "--paths", f"lib/ludics/{module}"], cwd=cwd)
        self.assertEqual(done.rc, 0, done.stderr)
        result: list[list[str]] = []
        for line in done.stdout.replace(" \\\n", " ").splitlines():
            if not line.startswith(BASH):
                continue
            commands = shlex.split(line)[3:] if line.startswith(f"{BASH} --jobs ") else [line.removeprefix(BASH)]
            for command in commands:
                if FLEET in command:
                    listed = proc.run_tool("bash", ["-c", command + " --list"], cwd=cwd)
                    self.assertEqual(listed.rc, 0, listed.stderr)
                    result.append(listed.stdout.splitlines())
        return result

    def check(self, module: str, cwd: str) -> list[list[str]]:
        tree = Tree(cwd)
        source = tree.read(FLEET) or ""
        times = {name: int(seconds) for name, seconds in re.findall(r'"(.+)"\) seconds=(\d+)', source)}
        mapping, names = suitemap.read_suite_map(Report(actions=False), tree), suitemap.sections(tree, FLEET)
        assert mapping is not None and isinstance(names, list)
        selectors = [arg for run in mapping[module] if run[0] == FLEET for arg in run[1:]]
        batches = self.batches(module, cwd)
        self.assertCountEqual([name for batch in batches for name in batch],
                              [name for name in names if any(one in name for one in selectors)])
        for batch in batches:
            if any(name not in times for name in batch):
                self.assertEqual(len(batch), 1, batch)
                continue
            parts = [0, 0]
            for seconds in sorted((times[name] for name in batch), reverse=True):
                parts[parts.index(min(parts))] += seconds
            self.assertLessEqual(max(parts), self.SLOT, batch)
        return batches

    def test_the_live_records(self) -> None:
        for module in ("fleetworker/slot.py", "fleetworker/registry.py"):
            with self.subTest(module):
                self.check(module, str(ROOT))

    def test_long_records_and_a_missing_one(self) -> None:
        """Records under which neither selection fits one slot, whatever the live ones become."""
        text = (ROOT / FLEET).read_text(encoding="utf-8")
        text, dropped = re.subn(r'(?m)^ +"board"\) seconds=\d+ ;;\n', "", text)
        text, raised = re.subn(r"(\) seconds=)\d+", r"\g<1>400", text)
        self.assertEqual(dropped, 1)
        self.assertGreater(raised, 1)
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(ROOT, tmp, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
            (Path(tmp) / FLEET).write_text(text, encoding="utf-8")
            for module in ("fleetworker/slot.py", "fleetworker/registry.py"):
                with self.subTest(module):
                    self.assertIn(["board"], self.check(module, tmp))

    def test_batches(self) -> None:
        limit = owed.BATCH_SECONDS
        for times, want in (
            ({"a": limit, "b": limit, "c": 1}, [["a", "b"], ["c"]]),
            ({"a": 1, "b": limit, "c": limit - 1}, [["a", "b", "c"]]),  # in the launcher's order, not by length
            ({"a": limit + 1, "b": limit, "c": 1}, [["a", "b"], ["c"]]),  # one that never fits runs all the same
            ({}, []),
        ):
            with self.subTest(times=times):
                self.assertCountEqual(owed.batches([*times], times), want)

    def test_a_launcher_with_no_record_is_refused(self) -> None:
        with patch.object(Tree, "read", return_value='SECTIONS=(\n  "a"\n)\n'), self.assertRaises(cli.Exit):
            owed.launcher_sections(Tree(str(ROOT)), {"a"})

    def test_the_note_names_the_sections_without_a_record(self) -> None:
        source = 'SECTIONS=(\n  "a (b)"\n  "c"\n)\n      "c") seconds=5 ;;\n      *) seconds=60 ;;\n'
        with patch.object(Tree, "read", return_value=source):
            lines = owed.launcher_sections(Tree(str(ROOT)), {"a", "c"})
        self.assertEqual(lines, [f"# {FLEET} records no time for these, so each has a command of its own: 'a (b)'",
                                 f"{LAUNCH} --exact=c", f'{LAUNCH} "--exact=a (b)"'])


class SuitesSlotSized(unittest.TestCase):
    """The commands of the other suites a Mac runs, by their recorded times (#2239)."""

    def planned(self, printed: list[str], seconds: Mapping[str, int]) -> list[tuple[list[str], int]]:
        """Each command's lines, and what they take by these times as run-suites.sh runs them: SIDE at once,
        the next in the order given as one ends."""
        result: list[tuple[list[str], int]] = []
        for command in printed:
            words = shlex.split(command.replace("\\\n", ""))
            self.assertEqual(words[0], BASH)
            lines = words[3:] if words[1] == "--jobs" else [" ".join(words[1:])]
            sides = [0] * owed.SIDE
            for line in lines:
                sides[sides.index(min(sides))] += seconds[line]
            result.append((lines, max(sides)))
        return result

    def test_the_live_suites_fit_their_slots(self) -> None:
        """A new suite may have no record yet: owed says so, and so does the weekly report."""
        suites = owed.mac_suites(Tree(str(ROOT)))
        seconds = {f"env SHIP_PR_TEST_SHARD={i}/{len(parts)} {suite}" if len(parts) > 1 else suite: part
                   for suite in suites for parts in [owed.MAC_SECONDS.get(suite, (0,))] for i, part in enumerate(parts)}
        printed = owed.side_by_side({suite: (suite, True) for suite in suites})
        planned = self.planned([line for line in printed if not line.startswith("#")], seconds)
        self.assertCountEqual([line for lines, _ in planned for line in lines], seconds)
        self.assertGreater(len(planned), 1)
        for lines, took in planned:
            self.assertLessEqual(took, owed.BATCH_SECONDS, lines)

    def test_each_suite_in_parts_has_a_case_for_every_part(self) -> None:
        for suite, parts in owed.MAC_SECONDS.items():
            if len(parts) > 1:
                with self.subTest(suite):
                    # Refused before any case, and the refusal counts them.
                    done = proc.run_tool("env", ["SHIP_PR_TEST_SHARD=0/999999", suite], cwd=str(ROOT))
                    counted = re.search(r"SHIP_PR_TEST_SHARD cuts (\d+) cases into 999999 parts", done.stderr)
                    assert counted, done.stderr
                    self.assertLessEqual(len(parts), int(counted[1]))
                    # A chained case moves a cut, and could so empty a part.
                    self.assertNotRegex((ROOT / suite).read_text(encoding="utf-8"), r"(?m)^\s*chained ")

    def test_long_suites_a_missing_record_and_named_cases(self) -> None:
        limit = owed.BATCH_SECONDS
        records = {"a": (limit,), "b": (3, 2), "c": (limit - 3,), "d": (1,), "e": (4, 4)}
        suites = {"new (1)": ("python3 'new (1)'", True), "a": ("a", True), "b": ("b", True), "c": ("python3 c", True),
                  "d": ("d", True), "e": ("e case", False)}
        with patch.dict(owed.MAC_SECONDS, records, clear=True):
            note, *printed = owed.side_by_side(suites)
        self.assertEqual(note, "# MAC_SECONDS records no time for these, so each has a command of its own: 'new (1)'")
        seconds = {"a": limit, "python3 c": limit - 3, "e case": 8, "env SHIP_PR_TEST_SHARD=0/2 b": 3,
                   "env SHIP_PR_TEST_SHARD=1/2 b": 2, "d": 1, "python3 new (1)": 0}
        self.assertEqual(self.planned(printed, seconds), [
            (["a", "python3 c", "env SHIP_PR_TEST_SHARD=0/2 b"], limit),
            (["e case", "env SHIP_PR_TEST_SHARD=1/2 b", "d"], 8),
            (["python3 new (1)"], 0)])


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
        diff = [owed.Change("lib/ludics/" + module, ("a", "b")) for module in edits]

        def sources(change: owed.Change) -> tuple[str, str]:
            return edits[change.path.removeprefix("lib/ludics/")]

        with patch.object(owed.Change, "sources", sources):
            return runs("\n".join(owed.commands(diff, self.tree, self.mapping)))

    def test_one_config_reader(self) -> None:
        config = "fleetworker/config.py"
        old = "class Config:\n    x: str\n\ndef load_config(env):\n    return Config(\n        x='x',\n    )\n"
        new = ("DEFAULT_SKILLS_REPOSITORY = 'org/repo'\n" +
               old.replace("x: str", "x: str\n    skills_repository: str")
               .replace("x='x',", "x='x',\n        skills_repository=_or_default(env, 'KEY', DEFAULT_SKILLS_REPOSITORY),"))
        read = ("repo = ''", "repo = cfg.skills_repository")
        reader = {"fleetworker/lease.py": read}
        expected = self.select(reader)
        expected.append("scripts/py -m unittest ludics.tests.test_fleetworker_config")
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
                self.assertCountEqual(launched(lines), launch(*sections))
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
                self.assertIn("scripts/py -m unittest ludics.tests.test_prreview_parity", lines)


class CommentsOnly(unittest.TestCase):
    """What an edit that leaves the parsed code alone still owes."""

    tree = Tree(str(ROOT))

    def select(self, path: str, old: str, new: str) -> owed.Runs:
        mapping = suitemap.read_suite_map(Report(actions=False), self.tree)
        assert mapping is not None
        with patch.object(owed.Change, "sources", return_value=(old, new)):
            return owed.select(owed.Change(path, ("a", "b")), [], self.tree, mapping)[0]

    def test_the_runs_of_the_edited_file_are_left_out(self) -> None:
        for path in ("lib/ludics/fleetworker/farside.py", "lib/ludics/prreview/base.py", "lib/ludics/tests/test_owed.py",
                     "issue-wave/scripts/test-fleet-execution.py"):
            with self.subTest(path):
                self.assertEqual(self.select(path, "x = 1  # one\n", "# two\n\nx = 1\n"), {})
                self.assertNotEqual(self.select(path, "x = 1  # one\n", "x = 2  # one\n"), {})

    def test_a_file_that_is_read_as_text_keeps_those_runs(self) -> None:
        # The text of these two goes to a box, so each launcher section that reaches it stays.
        for name in ("registry", "boardstore"):
            self.assertIn(FLEET, self.select(f"lib/ludics/fleetworker/{name}.py", "x = 1\n", "x = 1  # one\n"))
        self.assertIn("scripts/test-python-shards.py", self.select("scripts/run-python-tests.py", "x = 1\n", "x = 1  # one\n"))

    def test_only_the_same_code_is_a_comment_edit(self) -> None:
        path = "lib/ludics/fleetworker/farside.py"
        for old, new in (
            ('"""One."""\n', '"""Two."""\n'),  # a docstring counts as code
            ("S = '''\n# shell\n'''\n", "S = '''\n# other\n'''\n"),
            ("#!/usr/bin/env python3\nx = 1\n", "x = 1\n"),
            ("x = (\n", "x = (  # one\n"),  # neither version parses
        ):
            with self.subTest(old=old):
                self.assertIn(FLEET, self.select(path, old, new))

    def test_which_lines_of_a_shell_file_are_comments(self) -> None:
        for name, text in (
            ("the header", "#!/bin/sh\n# one\nx\n"), ("a block", "if x; then\n  # one\n  y\nfi\n"), ("a function", "f() {\n# one\nx\n}\n"),
            ("a pipe", "x |\n# one\ny\n"), ("a list", "a=(\n# one\nx)\n"),  # not one in a $( ), which Bash 3.2 does not parse
            ("after a here-document", "cat <<E\nt\nE\n# one\n"), ("the end", "x\n# one"),
        ):
            with self.subTest(name):
                self.assertTrue(owed.same_commands(text, text.replace("# one", "# two\n\n\t# three")))
                self.assertTrue(owed.same_commands(text, text.replace("# one", "")))  # a deletion, and next an insertion
                self.assertTrue(owed.same_commands(text.replace("# one", ""), text))
                self.assertFalse(owed.same_commands(text, text.replace("# one", "z")))
        for name, text in (
            ("a here-document", "cat <<E\n# one\nE\n"), ("a quoted one", "cat <<'E'\nt\n# one\nE\n"), ("its last line", "cat <<'# one'\n# one\n"),
            ("one in a substitution", "x=$(cat <<E\n# one\nE\n)\n"), ("a string", "x='\n# one\n'\n"), ("another", 'x="\n# one\n"\n'),
            ("a default", "x=${y:-\n# one\n}\n"), ("backquotes", "x=`\n# one\n`\n"), ("a continued line", "x a\\\n# one\ny\n"),
            ("line 1", "#!/bin/sh # one\nx\n"), ("after code", "x  # one\n"), ("past an error", "x)\n# one\n"), ("a string never closed", "x='\n# one\n"),
        ):
            with self.subTest(name):
                self.assertFalse(owed.same_commands(text, text.replace("# one", "# two")))
        self.assertFalse(owed.same_commands("cat <<E\nt\nE\n", "cat <<E\n\nt\nE\n"))  # a blank line of a text

    def test_a_shell_comment_owes_the_runs_that_may_read_the_file(self) -> None:
        review = "ship-pr/scripts/test-pr-review-"
        for path, still, left_out in (
            ("scripts/py", {"scripts/test-py.sh", "scripts/test-check-scratch-dirs.sh", "scripts/test-preflight.sh",
                            owed.UNITS + "test_fleetworker_workers.py"},  # which reads its interpreter order
             {FLEET, review + "lib.sh", "issue-wave/scripts/test-fleet-execution.py"}),
            # The base library also writes a suite that sources this one, by its name.
            (review + "lib.sh", {review + name for name in ("lib.sh", "base-lib.sh", "base-red.sh")}, {review + "merge.sh"}),
            (review + "merge.sh", {review + "merge.sh"}, set[str]()),
            # Not in RUN_ONLY, and the launcher suite reads its own text.
            ("issue-wave/scripts/fleet-worker.sh", {FLEET, review + "merge.sh"}, set[str]()), (FLEET, {FLEET}, set[str]()),
        ):
            with self.subTest(path):
                comment, code = (self.select(path, "# one\nx\n", new) for new in ("# two\nx\n", "# one\ny\n"))
                self.assertLessEqual(still, comment.keys())
                self.assertFalse(left_out & comment.keys())
                self.assertLessEqual(still | left_out, code.keys())

    def test_no_suite_said_to_run_a_file_applies_a_text_tool_to_it(self) -> None:
        """A floor under RUN_ONLY, whose entries are a reading: a use on one line, by the file's own name."""
        mapping = suitemap.read_suite_map(Report(actions=False), self.tree)
        assert mapping is not None
        tool = r"\b(?:cat|grep|sed|awk|head|tail|diff|cmp|wc|cksum|shasum|sha256sum|sort)\b[^|;&>]*"
        for path, patterns in owed.RUN_ONLY.items():
            line = {run[0] for run in mapping[path]}
            name = re.escape("/".join(path.split("/")[-2:]))
            reads = re.compile(rf"{tool}{name}(?![\w.-])|<\s*\S*{name}(?![\w.-])|{name}\S*\.(?:read_|open)|open\([^)]*{name}")
            for planted in (f'grep -q x "$ROOT/{path}"', f'while read -r l; do :; done <"$ROOT/{path}"', f'(ROOT / "{path}").read_text()'):
                self.assertRegex(planted, reads)
            for pattern in patterns:
                suites = [suite for suite in line if fnmatchcase(suite, pattern)]
                self.assertTrue(suites, pattern)
                for suite in suites:
                    code = [text for text in (self.tree.read(suite) or "").split("\n") if not text.lstrip().startswith("#")]
                    self.assertEqual([text for text in code if reads.search(text)], [], suite)

    def test_a_change_to_which_files_a_file_names_owes_this_module(self) -> None:
        farside, merge = "lib/ludics/fleetworker/farside.py", "ship-pr/scripts/test-pr-review-merge.sh"
        for path, old, new, want in (
            (FLEET, "x\n", f"x {farside}\n", True), (FLEET, f"x {farside}\n", "x\n", True),  # #2227's own case
            (FLEET, f"x {farside}\n", f"y\nx {farside}\n", False), (FLEET, "x\n", f"x\n# {farside}\n", False),
            (FLEET, "x\n", "x lib/ludics/m.py other/farside.py\n", False), (FLEET, "x\n", "x scripts/wake-lab.sh\n", False),
            # Named already, and now read as text; named beside its source line; a helper of the unit modules.
            (merge, 'cp "$D/scripts/py" x\n', 'cp "$D/scripts/py" x\ngrep -q y "$D/scripts/py"\n', True),
            (merge, 'source "$D/test-pr-review-lib.sh"\n', 'source "$D/test-pr-review-lib.sh"\ngrep -q y "$D/test-pr-review-lib.sh"\n', True),
            (merge, "x\n", "x lib/ludics/tests/fake.py\n", True),
            ("lib/ludics/cli.py", "x = 1\n", "x = 'farside.py'\n", True), ("lib/ludics/cli.py", "x = 1\n", '"""farside.py"""\nx = 1\n', False),
            ("scripts/run-suites.sh", "x\n", f"x {farside}\n", True), ("README.md", "x\n", f"x {farside}\n", False),
        ):
            with self.subTest(path=path, new=new), patch.object(owed.Change, "sources", return_value=(old, new)):
                self.assertEqual(owed.renames(owed.Change(path, ("a", "b")), self.tree), want)
        with patch.object(Tree, "read", return_value="x\n"):  # no two versions to compare, and no name left
            self.assertTrue(owed.renames(owed.Change(FLEET), self.tree))
        with patch.object(owed.Change, "sources", return_value=("x\n", f"x {farside}\n")):
            selected, notes, _ = owed.owe([owed.Change("scripts/wake-lab.sh", ("a", "b"))], self.tree, {"scripts/wake-lab.sh": []})
        self.assertEqual((selected, notes), ({owed.OWN_TEST: set()}, ["# test_owed judges which files scripts/wake-lab.sh names"]))

    def test_who_names_a_file(self) -> None:
        for text, named in (
            ('open("registry.py")', True), ('open(f"{lib}/fleetworker/registry.py")', True), ('open("other/registry.py")', False),
            ("open(registry.__file__)", True), ("open(__file__)", False), ('open("my_registry.py")', False), ('"""Says registry.py."""\nx = 1  # registry.py', False),
        ):
            with self.subTest(text), patch.object(Tree, "read", return_value=text):
                self.assertEqual(owed.names(self.tree, "lib/ludics/m.py", "lib/ludics/fleetworker/registry.py"), named)
        for text, named in (("sed 1d lib/ludics/grammar.py", True), ("  # as grammar.py says", False), ('sed 1d "$LIB/grammar.py"', True),
                            ('sed 1d "${LIB}/grammar.py"', True), ('sed 1d "$LIB/other/grammar.py"', False)):
            with self.subTest(text), patch.object(Tree, "read", return_value=text):
                self.assertEqual(owed.names(self.tree, "scripts/m.sh", "lib/ludics/grammar.py"), named)


class CommittedRange(unittest.TestCase):
    """The command itself over commits on a copy of the live package, map and suites."""

    tmp: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = cls.enterClassContext(tempfile.TemporaryDirectory())
        tree = Tree(str(ROOT))
        shutil.copytree(ROOT / suitemap.PACKAGE, Path(cls.tmp) / suitemap.PACKAGE,
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in {*suitemap.suites(tree), *suitemap.FILES, SKILL_SCRIPTS}:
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
        return runs(result.stdout)

    def test_new_option_starts_with_its_classification(self) -> None:
        lines = self.select("lib/ludics/prreview/status.py", "\ndef run(",
                            "\ndef new(arg: str) -> bool:\n    return arg == '--new'\n\n\ndef run(")
        self.assertTrue(lines[0].startswith("# quick first check "), lines)
        self.assertEqual(lines[1], "scripts/py -m unittest ludics.tests.test_prreview_pathargs")
        self.assertIn(owed.UNIT_NOTE, lines)
        self.assertNotIn("test_prreview_pathargs", "\n".join(
            self.select("lib/ludics/fleetworker/slot.py", *WHOLE)))

    def test_files_outside_the_package(self) -> None:
        for path, want in (
            ("scripts/wake-lab-hosts.example.sh", [
                f"{BASH} scripts/test-wake-lab.sh",
                f"{BASH} scripts/test-wake-lab-linux.sh"]),
            (".github/workflows/macos-weekly.yml", [
                *(f"scripts/py -m unittest ludics.tests.test_{name}" for name in (
                    "bash5", "fleetcutreport", "localci", "owed", "prreview_base")),
                "# CI on ubuntu: scripts/test-workflow-reporters.py",
                *launch("shard selection"),
                f"{BASH} ship-pr/scripts/test-pr-review-api-contract.sh"]),
            ("ship-pr/scripts/pr-review-api-contract.sh", [
                f"{BASH} ship-pr/scripts/test-pr-review-api-contract.sh"]),
        ):
            with self.subTest(path):
                # The note on sections without a recorded time goes with the launcher's table.
                lines = [line for line in self.select(path, "\n", "\n# edit\n") if "records no time for these" not in line]
                self.assertEqual(lines, [*want, owed.SWEEP_NOTE, owed.CARRY_NOTE])

    def test_a_whole_file_names_what_forced_it(self) -> None:
        transport, config = "lib/ludics/fleetworker/transport.py", "lib/ludics/fleetworker/config.py"
        text = (ROOT / transport).read_text(encoding="utf-8")
        old, new = assignment(transport, "UNREACHABLE")
        comment, tag = re.findall(r"(?m)^(#.*\n)(BG_RUN_TAG = )", text)[0]
        above, below = re.findall(rf"(?m)^(#.*\n){re.escape(old)}\n(\n)", text)[0]
        at, gone = (text[:text.index(found)].count("\n") + 1 for found in (above + old, comment + tag))
        for path, before, after, was, now in (
            (transport, old, new, at + 1, at + 1),
            (transport, '"""Reaching', '"""Reaching:', 1, 1),
            # Each also edits the part, since a comment alone forces no whole file.
            (transport, comment + tag, tag + "None or ", gone, gone),  # a deletion
            (transport, comment + tag, comment + comment + tag + "None or ", gone + 1, gone + 1),  # an insertion
            # Two deletions around that statement, which the note must not name.
            (transport, above + old + "\n" + below, new + "\n", at, at),
        ):
            with self.subTest(before=before, after=after):
                lines = self.select(path, before, after)
                self.assertEqual(lines[0], f"# whole file {path}: the versions first differ outside its parts"
                                           f" at old line {was}, new line {now}")
                self.assertIn(LAUNCH, lines)
        lines = self.select(config, "    lab_host: str\n", "    lab_host: str | None\n")
        self.assertEqual(lines[0], f"# whole file {config}: Config or load_config changed, not in the one form that narrows")
        self.assertIn(LAUNCH, lines)
        lines = self.select(FLEET, "\nSECTIONS=(", "\n# edit\nSECTIONS=(")
        self.assertRegex(lines[0], rf"^# {FLEET} changed: all sections, the versions first differ outside its parts"
                                   r" at old line ([0-9]+), new line \1$")
        # A module with no parts has the one line, so nothing forced it.
        self.assertFalse(any(line.startswith("# whole file") for line in self.select(
            "lib/ludics/fleetworker/slot.py", *WHOLE)))

    def test_lines_shift_apart_past_an_edited_part(self) -> None:
        self.assertEqual(owed.outside("a\nPART\nb\n", "a\nPART\nMORE\nc\n", {"p": (2, 7)}, {"p": (2, 12)}),
                         "the versions first differ outside its parts at old line 3, new line 4")

    def test_a_new_part_owes_its_own_line(self) -> None:
        """#2315: one constant with its comment, on the map, owed the whole launcher and the merge suites."""
        path = "lib/ludics/fleetworker/farside.py"
        text = (ROOT / path).read_text(encoding="utf-8")
        [block] = re.findall(r'(?ms)^(?:#[^\n]*\n)+LOG_SINCE_MESSAGE = .*?^"""\n\n\n', text)
        for case, edit, whole in (("alone", ("", ""), False), ("beside another", WHOLE, True)):
            with self.subTest(case):
                git(self.tmp, "checkout", "-q", "-B", "before", "main")
                for branch, version in (("before", text.replace(block, "")), ("edit", text.replace(*edit, 1))):
                    git(self.tmp, "checkout", "-q", "-B", branch)
                    (Path(self.tmp) / path).write_text(version, encoding="utf-8")
                    commit(self.tmp)
                git(self.tmp, "checkout", "-q", "main")
                done = proc.run_tool(str(ROOT / "scripts/py"),
                                     ["-m", "ludics.owed", "--base", "before", "--head", "edit"], cwd=self.tmp)
                self.assertEqual(done.rc, 0, done.stderr)
                lines = runs(done.stdout)
                self.assertEqual(any(line.startswith("# whole file") for line in lines), whole)
                self.assertEqual(LAUNCH in lines, whole)
                if not whole:
                    self.assertCountEqual(launched(lines), launch("launch /", "codex workers", "gemini workers", "log --last-result"))

    def test_parts_of_the_configuration_and_the_transport(self) -> None:
        config, transport = "lib/ludics/fleetworker/config.py", "lib/ludics/fleetworker/transport.py"
        execution = f"{BASH} python3 issue-wave/scripts/test-fleet-execution.py"
        defaults = {"preflight", "execution slot", "the real checkout"}
        # The unit modules here each read the part, and an earlier map of it left them out.
        for path, name, sections, units in (
            (config, "DEFAULT_SLOTS", defaults, {"workers", "transport"}),
            (config, "GPU_TOKENS_DEFAULT", defaults, {"workers", "transport"}),
            # ludics#2019's own edit, which owed the whole launcher suite and two pr-review suites.
            (config, "CPU_ON_TOKENS_DEFAULT", defaults, {"workers"}),
            (config, "SHORT_BOUND", {"execution slot", "execution leg", "wave kit"},
             {"status", "wave_prep", "wave_decide", "wave_review", "wave_launch", "wave_unprep"}),
            (transport, "BG_RUN_TAG",
             {"conclude --from-bg-run", "execution tip-run", "execution revisions resolve", "execution leg",
              "board", "wave kit"}, {"wave_heartbeat"}),
        ):
            with self.subTest(name):
                lines = self.select(path, *assignment(path, name))
                self.assertCountEqual(launched(lines), launch(*sections))
                self.assertEqual(execution in lines, name == "DEFAULT_SLOTS")
                for unit in units:
                    self.assertIn(f"scripts/py -m unittest ludics.tests.test_fleetworker_{unit}", lines)
                self.assertFalse(any("ship-pr/scripts/" in line or line.startswith("# whole file") for line in lines))

    def carried(self, first: list[str], then: list[str]) -> tuple[list[str], list[str]]:
        """The --carry notes and commands at a head that edits ``then`` past the green's commit, which edits ``first``."""
        git(self.tmp, "checkout", "-q", "-B", "edit", "main")
        for number, paths in enumerate((first, then)):
            for path in paths:
                target = Path(self.tmp) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("a", encoding="utf-8") as f:
                    f.write(f"\nX{number} = 1\n")
            commit(self.tmp)
            git(self.tmp, "branch", "-f", f"at{number}")
        git(self.tmp, "checkout", "-q", "main")
        return self.carry("at0", "at1")

    def carry(self, green: str, head: str, base: str = "main") -> tuple[list[str], list[str]]:
        done = proc.run_tool(str(ROOT / "scripts/py"),
                             ["-m", "ludics.owed", "--base", base, "--head", head, "--carry", green], cwd=self.tmp)
        self.assertEqual(done.rc, 0, done.stderr + done.stdout)
        lines = runs(done.stdout)
        sha = proc.run_tool("git", ["rev-parse", green], cwd=self.tmp).stdout[:12]
        notes = [line.replace(f" at {sha}: ", " ") for line in lines if line.startswith(("# void", "# still"))]
        return notes, [line for line in lines if not line.startswith("#")]

    def test_carry_after_an_edited_module(self) -> None:
        """#2093: six Bash 3.2 greens were carried over an edit to wavetimes.py, which their suites copy."""
        module = "lib/ludics/fleetworker/wavetimes.py"
        notes, lines = self.carried(["issue-wave/scripts/fleet-worker.sh", "ship-pr/scripts/test-post-merge-cleanup.sh"],
                                    [module])
        for suite in ("test-fleet-execution.py", "test-cache-misses.py"):
            self.assertIn(f"# void issue-wave/scripts/{suite}, which reads {module}", notes)
            self.assertIn(f"{BASH} python3 issue-wave/scripts/{suite}", lines)
        [fleet] = [note for note in notes if FLEET in note]
        self.assertRegex(fleet, rf"^# void .* 'execution slot' .* usage, which reads {module}$")
        self.assertIn("# still counts ship-pr/scripts/test-post-merge-cleanup.sh", notes)
        self.assertFalse([line for line in lines if "post-merge-cleanup" in line])

    def test_carry_after_an_edited_module_that_a_review_suite_never_loads(self) -> None:
        """#2317: each review fix to leg.py voided every pr-review suite the PR owed."""
        first = ["lib/ludics/prreview/core.py"]
        # The imports that are read are the checkout's, which is not this head, so every module counts.
        notes, _ = self.carried(first, ["lib/ludics/fleetworker/leg.py", "lib/ludics/fleetworker/slot.py"])
        self.assertIn("# void ship-pr/scripts/test-pr-review-reply.sh, which reads lib/ludics/fleetworker/leg.py", notes)
        self.addCleanup(git, self.tmp, "checkout", "-q", "main")
        git(self.tmp, "checkout", "-q", "at1")
        notes, lines = self.carry("at0", "at1")
        suites = [suite for suite in owed.LOADS if any(f" {suite}" in note for note in notes)]
        self.assertGreater(len(suites), 10)
        for suite in suites:
            self.assertIn("# still counts " + suite, notes)
        self.assertFalse([line for line in lines if "test-pr-review-" in line])
        self.carried(first, ["lib/ludics/fleetworker/sshlog.py"])
        git(self.tmp, "checkout", "-q", "at1")
        notes, lines = self.carry("at0", "at1")
        for name, void in (("watch", True), ("merge", True), ("reply", False), ("rounds", False)):
            suite = f"ship-pr/scripts/test-pr-review-{name}.sh"
            self.assertIn(f"# void {suite}, which reads lib/ludics/fleetworker/sshlog.py" if void else "# still counts " + suite, notes)
            self.assertEqual(f"{BASH} {suite}" in lines, void)

    def test_carry_after_an_edited_unit_module(self) -> None:
        """#2098: wave_harness.py imports the edited module and test_owed copies it; the Mac suites leave it out."""
        edited = "lib/ludics/tests/test_fleetworker_assign.py"
        notes, lines = self.carried(["lib/ludics/fleetworker/assign.py", "issue-wave/templates/shared/requests.md"],
                                    [edited])
        self.assertIn(f"# void every unit module, as each may read {edited}", notes)
        for name in ("fleetworker_wave_drive", "fleetworker_assign"):
            self.assertIn(f"scripts/py -m unittest ludics.tests.test_{name}", lines)
        self.assertIn("# still counts issue-wave/scripts/test-fleet-execution.py", notes)
        self.assertFalse([line for line in lines if line.startswith(BASH)])

    def test_carry_after_an_edited_suite(self) -> None:
        """#2088: test_owed, test_fake, test_cijobs and test_suitetrace read these two."""
        unit, suite = "lib/ludics/tests/test_tests_package.py", "ship-pr/scripts/test-post-merge-cleanup.sh"
        notes, lines = self.carried(["ship-pr/scripts/test-pr-review-lib.sh", "scripts/test-py.sh"], [unit, suite])
        self.assertIn(f"# void every unit module, as each may read {unit}", notes)
        self.assertIn(f"# void {suite}, which reads {suite}", notes)
        for still in ("ship-pr/scripts/test-pr-review-lib.sh", "scripts/test-py.sh"):
            self.assertIn("# still counts " + still, notes)
        self.assertEqual([line for line in lines if line.startswith(BASH)], [f"{BASH} env SHIP_PR_TEST_JOBS=4 {suite}"])

    def test_carry_over_a_moved_base(self) -> None:
        """What the base brought counts, also where the branch had it already."""
        module = "lib/ludics/prreview/status.py"
        self.carried(["scripts/test-py.sh"], [module])
        git(self.tmp, "branch", "-f", "moved", "at1")
        # The same tree on two bases: `git diff` of the two heads is empty.
        self.assertIn(f"# void scripts/test-py.sh, which reads {module}", self.rebased())

    def test_carry_with_nothing_changed(self) -> None:
        """The same commit, and another with the same tree: every kind of owed run gets its verdict."""
        self.carried(["scripts/test-py.sh", "lib/ludics/prreview/status.py", "lib/ludics/owed.py"], ["new"])
        git(self.tmp, "checkout", "-q", "at0")
        git(self.tmp, "-c", "user.name=fixture", "-c", "user.email=f@example.org", "-c", "commit.gpgsign=false",
            "commit", "-q", "--allow-empty", "-m", "same tree")
        git(self.tmp, "branch", "-f", "same")
        git(self.tmp, "checkout", "-q", "main")
        for head in ("at0", "same"):
            with self.subTest(head):
                notes, lines = self.carry("at0", head)
                self.assertEqual(lines, [])
                self.assertEqual([note for note in notes if note.startswith("# void")], [])
                for still in ("every unit module", owed.PYRIGHT, "scripts/test-py.sh"):
                    self.assertIn("# still counts " + still, notes)

    def test_carry_over_what_the_printed_command_reads(self) -> None:
        """The job count comes from one file, and a whole launcher run's shards from another."""
        template, runner = "issue-wave/templates/shared/landing.md", "scripts/run-python-tests.py"
        execution = "issue-wave/scripts/test-fleet-execution.py"
        notes, lines = self.carried([template, "scripts/wake-lab.sh"], [runner])
        self.assertIn(f"# void {execution}, which reads {runner}", notes)
        [fleet] = [note for note in notes if FLEET in note]
        self.assertRegex(fleet, rf"^# void .*'wave kit'.*, which reads {runner}$")
        self.assertLessEqual({*launch("wave kit"), f"{BASH} python3 {execution}"}, {*lines})
        notes, lines = self.carried(["lib/ludics/proc.py"], [owed.MACOS_WEEKLY])
        [fleet] = [note for note in notes if FLEET in note]
        self.assertRegex(fleet, rf"^# void .* 'fixture copy' .*, which reads {owed.MACOS_WEEKLY}$")
        self.assertIn(LAUNCH, lines)

    def rebased(self) -> list[str]:
        """The notes at a tip on the moved base for the green of the same tree committed on main."""
        git(self.tmp, "checkout", "-q", "-B", "tip", "at1")
        target = Path(self.tmp) / "scripts/test-py.sh"
        target.write_text(target.read_text(encoding="utf-8") + "# tip\n", encoding="utf-8")
        commit(self.tmp)
        git(self.tmp, "checkout", "-q", "main")
        git(self.tmp, "checkout", "-q", "-B", "old", "main")
        git(self.tmp, "checkout", "-q", "tip", "--", ".")
        commit(self.tmp)
        git(self.tmp, "checkout", "-q", "main")
        self.assertEqual(proc.run_tool("git", ["diff", "--name-only", "old", "tip"], cwd=self.tmp).stdout, "")
        return self.carry("old", "tip", base="moved")[0]

    def test_a_carry_needs_a_range(self) -> None:
        for args in (["--paths", "x", "--carry", "main"], ["--carry", "main"], ["--base", "main", "--carry"]):
            with self.subTest(args):
                done = proc.run_tool(str(ROOT / "scripts/py"), ["-m", "ludics.owed", *args], cwd=self.tmp)
                self.assertEqual("void" in done.stdout or "still counts" in done.stdout, False)
                self.assertEqual(done.rc, 0 if args[0] == "--paths" else 2)

    def test_uncommitted_edits_are_named(self) -> None:
        def select(*args: str) -> proc.Completed:
            return proc.run_tool(str(ROOT / "scripts/py"), ["-m", "ludics.owed", "--base", "main", *args], cwd=self.tmp)

        clean = select()
        path = "lib/ludics/fleetworker/slot.py"
        target = Path(self.tmp) / path
        text = target.read_text(encoding="utf-8")
        try:
            target.write_text(text + "# edit\n", encoding="utf-8")
            dirty, named = select(), select("--head", "main")
            refused = [select("--carry", "main"), select("--head", "HEAD", "--carry", "main")]
            git(self.tmp, "add", path)
            staged = select()
            # The index alone holds the edit now, and `git diff HEAD` would say nothing.
            target.write_text(text, encoding="utf-8")
            undone = select()
        finally:
            target.write_text(text, encoding="utf-8")
            git(self.tmp, "add", path)
        self.assertEqual((clean.stdout, named.stdout), ("", ""))
        for done in (dirty, staged, undone):
            self.assertEqual((done.rc, done.stdout), (clean.rc, f"# uncommitted changes were not read, in {path}\n"))
        # A verdict beside the edit read as one of it, and the same call voided the run once it was committed.
        # A named head is no way past it: the map and the suites are the checkout's.
        for done in refused:
            self.assertEqual((done.rc, done.stdout), (2, ""))
            self.assertIn(f"there are uncommitted changes in {path}: commit them first", done.stderr)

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
        self.assertIn("scripts/py -m unittest ludics.tests.test_fleetworker_stream", lines)
        self.assertNotIn(LAUNCH, lines)

    def test_a_part_that_runs_at_import(self) -> None:
        lines = self.select("lib/ludics/prreview/knobs.py", *assignment("lib/ludics/prreview/knobs.py", "PICKUP"))
        self.assertEqual(launched(lines), launch("usage"))
        self.assertIn(f"{BASH} python3 issue-wave/scripts/test-cache-misses.py", lines)
        self.assertFalse([line for line in lines if line.startswith("# whole file")])

    def test_one_part(self) -> None:
        lines = self.select("lib/ludics/fleetworker/execution.py", 'BATCH_SLOT_WAIT = "1800"', 'BATCH_SLOT_WAIT = "2400"')
        self.assertCountEqual(launched(lines), launch("execution assign", "execution slot", "wave kit"))


class Inputs(unittest.TestCase):
    """The table names files, suites and sections that are there. That it is whole is a reading of each suite."""

    def test_every_entry_names_something(self) -> None:
        tree = Tree(str(ROOT))
        suites, sections = suitemap.suites(tree), suitemap.sections(tree, FLEET)
        assert isinstance(sections, list)
        files = proc.run_tool("git", ["ls-files", "-z"], cwd=str(ROOT)).stdout.split("\0")
        for key, patterns in owed.INPUTS.items():
            if key not in (owed.PYRIGHT, owed.HOSTILE_RUNNER):
                self.assertTrue([suite for suite in suites if fnmatchcase(suite, key)], key)
            for pattern in patterns:
                self.assertTrue([path for path in files if fnmatchcase(path, pattern.removeprefix("!"))], pattern)
        for part in owed.SECTION_READS:
            self.assertTrue([name for name in sections if part in name], part)

    def test_pyright_reads_lib_alone(self) -> None:
        settings = json.loads((ROOT / "pyrightconfig.json").read_text(encoding="utf-8"))
        self.assertEqual((settings["include"], settings["executionEnvironments"]), (["lib"], [{"root": "lib"}]))

    def test_a_carry_note_quotes_the_suite(self) -> None:
        tree, name = Tree(str(ROOT)), "scripts/test-choice[1]'s.sh"
        for changed, head, tail in ((["LICENSE"], ["void"], [",", "which", "reads", "LICENSE"]), ([], ["still", "counts"], [])):
            with self.subTest(changed=changed):
                note = owed.carry({name: set()}, "abc", changed, tree, {}, None)[1][-1]
                self.assertNotIn(name, note)
                self.assertEqual(shlex.split(note.replace(",", " ,")), ["#", *head, "at", "abc:", name, *tail])

    def test_what_a_run_reads(self) -> None:
        tree = Tree(str(ROOT))
        template, build = "issue-wave/templates/shared/landing.md", "lib/ludics/prreview/mergebuild.py"
        review = "ship-pr/scripts/test-pr-review-"
        for suite, section, path, want in (
            (FLEET, "board", "lib/ludics/fleetworker/board.py", True), (FLEET, "board", "lib/ludics/README.md", False),
            (FLEET, "board", template, False), (FLEET, "wave kit (queue waits)", template, True),
            (FLEET, "board", build, False), (FLEET, "prs (the supervision read)", build, True),
            (FLEET, "the real checkout under the README's install loops", "after-merge/SKILL.md", True),
            (FLEET, "gemini workers", "after-merge/SKILL.md", True), (FLEET, "board", "after-merge/SKILL.md", False),
            (FLEET, "board", BASH, True), (owed.PYRIGHT, "", BASH, False), (owed.PYRIGHT, "", "lib/ludics/cli.py", True),
            (owed.PYRIGHT, "", "scripts/run-python-tests.py", False), (owed.PYRIGHT, "", "lib/ludics/README.md", False),
            (owed.PYRIGHT, "", "pyrightconfig.json", True),
            (review + "lib.sh", "", "lib/ludics/proc.py", True), (review + "lib.sh", "", "lib/ludics/fleetworker/board.py", False),
            # What a suite's verbs import, at any depth and inside a function, and what they never load.
            (review + "merge.sh", "", "lib/ludics/fleetworker/registry.py", True),
            (review + "merge.sh", "", "lib/ludics/fleetworker/leg.py", False),
            (review + "status.sh", "", "lib/ludics/fleetworker/graces.py", True),
            (review + "status.sh", "", "lib/ludics/fleetworker/registry.py", False),
            (review + "status.sh", "", "lib/ludics/prreview/localreview.py", False), (review + "status.sh", "", build, True),
            (review + "watch.sh", "", "lib/ludics/fleetworker/runfacts.py", False), (review + "merge.sh", "", "lib/ludics/fleetworker/runfacts.py", True),
            (review + "reply.sh", "", "lib/ludics/fleetworker/transport.py", False),
            (review + "reply.sh", "", "lib/ludics/prreview/__init__.py", True),
            (review + "reply.sh", "", "lib/ludics/bytecode.py", True),  # of the checkout at ~/ludics alone
            (review + "reply.sh", "", "lib/ludics/planclaim.py", False),
            (review + "reply.sh", "", "issue-wave/scripts/fleet-worker.sh", True),
            (review + "reply.sh", "", "lib/ludics/removed.py", True),
            (review + "new.sh", "", "lib/ludics/planclaim.py", True),  # no entry in LOADS
            (review + "merge.sh", "", review + "lib.sh", True), (review + "merge.sh", "", review + "watch.sh", False),
            ("scripts/test-preflight.sh", "", "after-merge/SKILL.md", True),
            (owed.HOSTILE_RUNNER, "1/4", SKILL_SCRIPTS, True), (owed.HOSTILE_RUNNER, "1/4", "after-merge/SKILL.md", False),
        ):
            with self.subTest(suite=suite, section=section, path=path):
                self.assertEqual(owed.reads(suite, section, path, tree), want)

    def test_every_suite_that_loads_less_names_modules(self) -> None:
        tree = Tree(str(ROOT))
        reviews = {suite for suite in owed.mac_suites(tree) if fnmatchcase(suite, owed.PR_REVIEW)}
        self.assertEqual({*owed.LOADS}, reviews - {"ship-pr/scripts/test-pr-review-lib.sh"})
        for name in {name for roots in owed.LOADS.values() for name in roots}:
            self.assertTrue(tree.is_file(f"lib/ludics/{name if '/' in name else 'prreview/' + name}.py"), name)
        for module, function in owed.DEFERRED.items():
            text = tree.read("lib/ludics/" + module) or ""
            self.assertLess(owed.imported(text, but=function), owed.imported(text), module)

    def test_what_loading_a_module_reads(self) -> None:
        real = Tree.read

        def unreadable(tree: Tree, rel: str) -> str | None:
            return None if rel.endswith("pack/one.py") else real(tree, rel)

        files = {
            "__init__.py": "if True:\n    from ludics import start\n", "start.py": "", "unread.py": "",
            "a.py": "import os\nfrom ludics.pack import one as other\n", "pack/__init__.py": "",
            "pack/one.py": "def go():\n    from .two import NAME\n    import ludics.deep.three\n", "pack/two.py": "NAME = 1\n",
            "deep/__init__.py": "from ludics.deep import four\n", "deep/three.py": "from ludics.a import go\n", "deep/four.py": "",
        }
        for case, change, roots, want in (
            ("every import", {}, ("a.py",), {*files} - {"unread.py"}),
            ("a deferred one", {owed.MAIN: "def _run():\n    from ludics import unread\n", "prreview/__init__.py": ""},
             (owed.MAIN,), {owed.MAIN, "prreview/__init__.py", "__init__.py", "start.py"}),
            ("one that does not parse", {"pack/two.py": "NAME =\n"}, ("a.py",), None),
        ):
            with self.subTest(case), tempfile.TemporaryDirectory() as tmp:
                for name, text in (files | change).items():
                    path = Path(tmp, "lib/ludics", name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
                found = owed.loaded(tmp, roots)
                self.assertEqual(found, want and {"lib/ludics/" + name for name in want})
                # A module whose read fails is not an empty one, as pack/__init__.py is.
                with patch.object(Tree, "read", unreadable):
                    owed.loaded.cache_clear()
                    self.assertEqual(owed.loaded(tmp, roots) is None, case != "a deferred one")
        with patch.object(owed, "loaded", return_value=None):
            self.assertTrue(owed.reads("ship-pr/scripts/test-pr-review-reply.sh", "", "lib/ludics/planclaim.py", Tree(str(ROOT))))


class Narrowing(unittest.TestCase):
    def test_git_range(self) -> None:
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

    def test_a_part_of_the_new_version_alone(self) -> None:
        mapping: suitemap.SuiteMap = {key: [] for key in ("m.py", "m.py:f", "m.py:X", "m.py:NEW", "m.py:g")}
        old = "import os\nX = 1\n\n\ndef f():\n    return 1\n\n\nother = 2\n"

        def keys(new: str, old: str = old) -> list[str]:
            compile(new, "m.py", "exec")
            with patch.object(owed.Change, "sources", return_value=(old, new)):
                return owed.module_keys(owed.Change("lib/ludics/m.py", ("a", "b")), "m.py", mapping)

        one, two = "# Why.\n# And how.\nNEW = 1\n", "@wraps\ndef g():\n    pass\n"
        for case, new in (("in a block", old.replace("X = 1\n", "X = 1\n" + one)), ("before one", old.replace("X = 1\n", one + "X = 1\n")),
                          ("on its own", old.replace("\n\ndef f", "\n\n" + one + "\n\ndef f")),
                          ("a line apart", old.replace("X = 1\n", "X = 1\n\n" + one)),
                          ("at the end", old + "\n\n" + one), ("at the start", one + "\n" + old)):
            with self.subTest(case):
                self.assertEqual(keys(new), ["m.py:NEW"])
        both = old.replace("X = 1\n", "X = 1\n" + one + "\n\n" + two)
        self.assertEqual(keys(both), ["m.py:NEW", "m.py:g"])
        # The rest is judged as without it, and a new part's line is owed beside the whole one.
        self.assertEqual(keys(both.replace("return 1", "return 2")), ["m.py:NEW", "m.py:g", "m.py:f"])
        for case, new in (("the text before", both.replace("import os", "import sys")), ("the text after", both.replace("other = 2", "other = 3")),
                          ("a blank line elsewhere", both.replace("\n\n\nother", "\n\nother")),
                          ("an unnamed one", both + "h = 0\n"), ("a comment of its own", both.replace("# Why.", "# Of X.\n\n# Why.")),
                          ("another order", two + "\n\n" + one + "\ndef f():\n    return 1\nX = 1\nother = 2\n")):
            with self.subTest(case):
                self.assertCountEqual(keys(new), ["m.py", "m.py:NEW", "m.py:g"])
        # The last line of a string is no comment, and a comment that was there is the next statement's.
        self.assertEqual(keys('s = """\n# a"""\nNEW = 1\nt = 1  # """\nX = 1\n', 's = """\nt = 1  # """\nX = 1\n'), ["m.py", "m.py:NEW"])
        self.assertEqual(keys("# Of X.\nNEW = 1\nX = 1\n", "# Of X.\nX = 1\n"), ["m.py", "m.py:NEW"])
        # The first one of a module, alone and beside another edit.
        plain = "import os\nother = 1\n"
        self.assertEqual(keys(plain + one, plain), ["m.py:NEW"])
        self.assertEqual(keys(plain.replace("1", "2") + one, plain), ["m.py", "m.py:NEW"])
        # A removed one, and an old version that does not parse.
        self.assertEqual(keys(old, both), ["m.py"])
        self.assertEqual(keys(both, old + "!"), ["m.py"])
        self.assertEqual(keys(plain + one, plain + "!"), ["m.py"])

    def test_a_new_default_beside_its_field(self) -> None:
        """The one form that narrows Config keeps doing so when the map names the default."""
        old, new = (("class Config:\n    a: str\n" + field + "\n\n" + default + "def load_config(env):\n"
                     "    return Config(\n        a=env.get('A', ''),\n" + keyword + "    )\n") for field, default, keyword in (
                         ("", "", ""), ("    b: str\n", "DEFAULT_B = 'x'\n", "        b=_or_default(env, 'B', DEFAULT_B),\n")))
        mapping: suitemap.SuiteMap = {key: [] for key in (owed.CONFIG, *owed.CONFIG_PARTS, owed.CONFIG + ":DEFAULT_B", "r.py")}
        diff = [owed.Change(f"lib/ludics/{name}", (name, name)) for name in (owed.CONFIG, "r.py")]

        def sources(change: owed.Change) -> tuple[str, str]:
            return (old, new) if change is diff[0] else ("", "cfg.b\n")

        with patch.object(owed.Change, "sources", sources):
            self.assertEqual(owed.module_keys(diff[0], owed.CONFIG, mapping, diff),
                             [*owed.CONFIG_PARTS, "r.py", owed.CONFIG + ":DEFAULT_B"])

    def test_dispatch_arm(self) -> None:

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

        source = (ROOT / FLEET).read_bytes().decode("latin1")
        spans = owed.sections(source)
        assert spans is not None
        self.assertIn("fixture copy", spans)
        self.assertIn("usage", spans)
        self.assertFalse(any(a <= source.index("need_slot_fixture() {") < b for a, b in spans.values()))

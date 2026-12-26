"""Regression paths from the at-open checkpoints and the limits of narrowing."""

import ast
import contextlib
import re
import shlex
import shutil
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import patch

from ludics import owed, proc
from ludics.checkprompts import suitemap
from ludics.checkprompts.tree import Report, Tree

ROOT = Path(__file__).resolve().parents[3]
FLEET = "issue-wave/scripts/test-fleet-worker.sh"
BASH = "scripts/run-bash32.sh"
LAUNCH = f'{BASH} {FLEET} --jobs "$(scripts/py scripts/run-python-tests.py --print-jobs)"'

WHOLE = ('"""', '"""Edited. ')  # a module's docstring is no part, so the module's own line runs


def runs(printed: str) -> list[str]:
    """The printed lines, with each suite of the one side-by-side command as the line that runs it alone."""
    lines: list[str] = []
    for line in printed.replace(" \\\n", " ").splitlines():
        words = shlex.split(line) if line.startswith(BASH + " --jobs ") else []
        lines += [f"{BASH} {suite}" for suite in words[3:]] or [line]
    return lines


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
        fleet = [shlex.split(line)[2:] for line in lines if line.startswith(f"{BASH} {FLEET}")]
        self.assertEqual(len(fleet), 1)
        self.assertTrue({"preflight", "refresh", "the real checkout", "launch /", "execution", "wave kit"}
                        <= set(fleet[0]))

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
            ("lib/ludics/prreview/gate.py", [*reviews, f'{LAUNCH} "prs ("', shards]),
            ("lib/ludics/prreview/ere.py", [*reviews, f'{LAUNCH} "prs ("', shards]),
            ("lib/ludics/prreview/images.py", [*reviews, f'{LAUNCH} "prs ("', shards, contract]),
            ("lib/ludics/prreview/checkruns.py", [*reviews, f'{LAUNCH} "prs (" usage', shards, contract, misses]),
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
            *((f"scripts/check-{guard}.sh", [f"{BASH} scripts/test-check-{guard}.sh"]) for guard in (
                "bidi-controls", "jq-shapes", "mkdir-claims", "parse-guards", "ps-pipes", "scratch-dirs")),
            ("scripts/check-prompts.sh", units("checkprompts_cli", "checkprompts_cli_checks")),
            ("scripts/check-silent-setup.sh", [f'{LAUNCH} "section call listing" "section leftover check"',
                                               f"{BASH} scripts/test-preflight.sh"]),
            ("scripts/guard-import-closure.py", [f"{BASH} scripts/test-preflight.sh"]),
            ("lib/ludics/README.md", ["scripts/py -m unittest ludics.tests.test_owed"]),
        ):
            with self.subTest(path):
                lines = self.select(path)
                for command in want:
                    self.assertTrue(any(line == command or line.startswith(command + " ") for line in lines), command)
                self.assertNotIn("# no suite mapping", "\n".join(lines))

    def test_what_no_suite_covers_says_so(self) -> None:
        for path, want in (
            ("lib/ludics/tests/fake.py", "# only unit modules import helper lib/ludics/tests/fake.py, and CI runs them all"),
            ("scripts/run-bash32.sh", "# no suite mapping: scripts/run-bash32.sh, these preflight.sh guards list it: bash32-wrapper"),
            ("scripts/run-suites.sh", "# no suite mapping: scripts/run-suites.sh, these preflight.sh guards list it:"
                                      " bash32-wrapper suite-runner"),
            ("ship-pr/SKILL.md", "# no suite mapping: ship-pr/SKILL.md, these preflight.sh guards list it:"
                                 " prompt-fixtures prompt-checks-fixtures"),
            ("lib/ludics/prreview/__init__.py", "# no suite mapping: lib/ludics/prreview/__init__.py"),
        ):
            with self.subTest(path):
                self.assertEqual(self.select(path)[0], want)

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
        self.assertIn(f'{LAUNCH} "wave kit"', lines)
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

    def test_several_suites_are_one_command_and_one_is_as_it_was(self) -> None:
        def select(*paths: str) -> list[str]:
            done = proc.run_tool("scripts/py", ["-m", "ludics.owed", "--paths", *paths], cwd=str(ROOT))
            return [line for line in done.stdout.splitlines() if not line.startswith("#")]

        cleanup = "ship-pr/scripts/test-post-merge-cleanup.sh"
        self.assertEqual(select("scripts/test-py.sh"), [f"{BASH} scripts/test-py.sh"])
        self.assertEqual(select(cleanup), [f"{BASH} env SHIP_PR_TEST_JOBS=4 {cleanup}"])
        self.assertEqual(select("scripts/test-py.sh", cleanup, "scripts/test-python-shards.py"), [
            f"{BASH} {owed.JOBS} \\", "  scripts/test-py.sh \\", "  'python3 scripts/test-python-shards.py' \\",
            f"  'env SHIP_PR_TEST_JOBS=4 {cleanup}'"])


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
                self.assertIn(f"{LAUNCH} {' '.join(sorted(map(owed.quoted, sections)))}", lines)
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
                f"{BASH} scripts/test-wake-lab-linux.sh",
                f"{BASH} scripts/test-wake-lab.sh"]),
            (".github/workflows/macos-weekly.yml", [
                "scripts/py -m unittest ludics.tests.test_localci",
                "scripts/py -m unittest ludics.tests.test_prreview_base",
                "# CI on ubuntu: scripts/test-workflow-reporters.py",
                f'{LAUNCH} "shard selection"',
                f"{BASH} ship-pr/scripts/test-pr-review-api-contract.sh"]),
            ("ship-pr/scripts/pr-review-api-contract.sh", [
                f"{BASH} ship-pr/scripts/test-pr-review-api-contract.sh"]),
        ):
            with self.subTest(path):
                self.assertEqual(self.select(path, "\n", "\n# edit\n"), [*want, owed.SWEEP_NOTE, owed.CARRY_NOTE])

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
            (transport, comment + tag, tag, gone, gone),  # a deletion
            (transport, comment + tag, comment + comment + tag, gone + 1, gone + 1),  # an insertion
            # Two deletions around an unchanged statement, which the note must not name.
            (transport, above + old + "\n" + below, old + "\n", at, at),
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
                self.assertIn(f"{LAUNCH} {' '.join(sorted(map(owed.quoted, sections)))}", lines)
                self.assertEqual(execution in lines, name == "DEFAULT_SLOTS")
                for unit in units:
                    self.assertIn(f"scripts/py -m unittest ludics.tests.test_fleetworker_{unit}", lines)
                self.assertFalse(any("ship-pr/scripts/" in line or line.startswith("# whole file") for line in lines))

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

    def test_one_part(self) -> None:
        lines = self.select("lib/ludics/fleetworker/execution.py", 'BATCH_SLOT_WAIT = "1800"', 'BATCH_SLOT_WAIT = "2400"')
        self.assertIn(f'{LAUNCH} "execution assign" "execution slot" "wave kit"', lines)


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
        self.assertIn("fixture copy", spans)
        self.assertIn("usage", spans)
        self.assertFalse(any(a <= source.index("need_slot_fixture() {") < b for a, b in spans.values()))

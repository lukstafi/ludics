"""Which jobs of skill-scripts.yml a pull request skips (#938): the live map and workflow, read by
the command the ``changes`` job runs, and a workflow the reader must refuse."""

import ast
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ludics import cijobs, cli, owed, proc
from ludics.checkprompts import suitemap
from ludics.checkprompts.registers import SKILL_SCRIPTS
from ludics.checkprompts.tree import Report, Tree

ROOT = Path(__file__).resolve().parents[3]
PR_REVIEW = {"pr-review", "pr-review-2", "pr-review-merge", "pr-review-hostile", "pr-review-crlf"}
FLEET = {"fleet-worker", "fleet-helpers"}
UNITS = {"python", "python-unit"}
READ = {"python-unit"}  # of the package jobs, what a file runs that pyright does not read
REST = {"cleanup", "wake-lab", "windows-driver"}
EVERY = PR_REVIEW | FLEET | UNITS | REST


def checkout_joins(source: bytes) -> set[str]:
    """The paths a module spells whole from the checkout: ``os.path.join(BASE, "a", "b")`` and
    ``BASE.joinpath("a/b")``, every argument after BASE a string literal, and BASE naming ``ROOT`` or
    ``CHECKOUT``, which are the checkout in every unit module, or ``__file__``. Any other base may be
    a scratch directory, where the same relative path is a fixture's."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Call(func=ast.Attribute(attr="join"), args=[base, *rest]) if rest:
                pass
            case ast.Call(func=ast.Attribute(value=base, attr="joinpath"), args=rest):
                pass
            case _:
                continue
        names = {n.id for n in ast.walk(base) if isinstance(n, ast.Name)}
        words = [a.value for a in rest if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if names & {"ROOT", "CHECKOUT", "__file__"} and len(words) == len(rest):
            found.add("/".join(words))
    return found


def classify(*args: str, root: Path = ROOT) -> proc.Completed:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "lib")}
    return proc.run_tool(str(ROOT / "scripts/py"), ["-m", "ludics.cijobs", *args], cwd=str(root), env=env)


class Live(unittest.TestCase):
    def runs(self, *paths: str) -> set[str]:
        result = classify("--paths", *paths)
        self.assertEqual(result.rc, 0, result.stderr + result.stdout)
        line = result.stdout.splitlines()[-1]
        self.assertRegex(line, r"\Askip=( [a-z0-9-]+)* \Z")
        return EVERY - set(line.removeprefix("skip=").split())

    def test_each_path_runs_the_jobs_it_reaches_and_no_other(self) -> None:
        for path, want in (
            # The issue's own case (#879), and #1131's.
            ("lib/ludics/postmergecleanup/transaction.py", {"cleanup"} | UNITS),
            ("lib/ludics/postmergecleanup/cleanup.py", {"cleanup"} | UNITS),
            ("ship-pr/scripts/test-post-merge-cleanup.sh", {"cleanup"} | READ),
            ("lib/ludics/prreview/gate.py", PR_REVIEW | {"fleet-worker"} | UNITS),  # prs imports it, by mergebuild.py
            ("lib/ludics/prreview/images.py", PR_REVIEW | {"fleet-worker"} | UNITS),
            ("lib/ludics/prreview/checkruns.py", PR_REVIEW | FLEET | UNITS),  # every fleet verb, at start-up
            ("lib/ludics/prreview/mergedry.py", {"pr-review-2", "pr-review-merge", "pr-review-hostile"} | UNITS),
            ("lib/ludics/fleetworker/board.py", FLEET | UNITS),
            ("lib/ludics/proc.py", EVERY - {"wake-lab", "windows-driver"}),
            ("lib/ludics/fs.py", PR_REVIEW - {"pr-review-2"} | FLEET | UNITS),
            ("lib/ludics/owed.py", UNITS),
            ("lib/ludics/tests/wave_harness.py", UNITS),
            ("issue-wave/scripts/test-windows-driver.ps1", {"windows-driver"} | READ),
            ("issue-wave/templates/shared/landing.md", {"fleet-worker"} | READ),
            ("README.md", {"fleet-worker"} | READ),
            ("ship-pr/scripts/pr-review.sh", PR_REVIEW | READ),
            ("ship-pr/scripts/pr-review-api-contract.sh", {"pr-review-2", "pr-review-hostile"} | READ),
            (".github/workflows/macos-weekly.yml", {"pr-review-2", "pr-review-hostile", "fleet-worker"} | READ),
            ("ship-pr/scripts/run-pr-review-hostile.sh", {"pr-review-hostile"} | READ),
            ("ship-pr/scripts/post-merge-cleanup.sh", {"cleanup"} | READ),
            ("issue-wave/scripts/bg-run.sh", FLEET | READ),
            ("scripts/install-linux.sh", {"wake-lab"} | READ),
            ("scripts/run-bash32.sh", READ),
            (".github/workflows/suite-map-weekly.yml", READ),
            ("scripts/py", EVERY - {"python", "wake-lab", "windows-driver"}),
            ("scripts/run-python-tests.py", READ),
            ("pyrightconfig.json", UNITS),
            ("scripts/check-scratch-dirs.sh", READ),  # its suite runs in the lint job, which none skips
            ("scripts/check-silent-setup.sh", {"fleet-worker"} | READ),
            ("scripts/check-mac-addresses.sh", READ),
            ("scripts/wake-lab.sh", {"wake-lab", "fleet-helpers"} | READ),
            ("scripts/wake-lab-wsl.sh", {"wake-lab"} | READ),
            ("scripts/wake-lab-idle.sh", {"wake-lab"} | READ),
            (".github/wave-brief.md", READ),
            # Markdown that a unit module compares with code (#2110), and Markdown that none does.
            ("issue-planning/SKILL.md", READ),
            ("ship-pr/SKILL.md", READ),
            ("issue-wave/references/coordinator-kit.md", READ),
            ("after-merge/SKILL.md", set[str]()),
            # The map itself, which this module and test_owed.py judge.
            ("lib/ludics/README.md", READ),
        ):
            with self.subTest(path):
                self.assertEqual(self.runs(path), want)
        self.assertEqual(self.runs("lib/ludics/fleetworker/board.py", "after-merge/SKILL.md",
                                   "ship-pr/scripts/test-post-merge-cleanup.sh"),
                         FLEET | {"cleanup"} | UNITS)

    def test_the_jobs_a_module_reaches_across_the_package(self) -> None:
        """Modules a job runs though it is not their own command's: a trace of every suite job
        found each of these pairs, and each was once missing from the map."""
        merge = {"pr-review-merge", "pr-review-hostile"}
        gated = PR_REVIEW - {"pr-review-2"}  # merge's own gates, which no suite of part 2 reaches
        for module, jobs in (
            ("fleetworker/config.py", gated),  # merge's lease and measurement gates load it
            ("fleetworker/transport.py", gated),
            ("fleetworker/farside.py", merge),
            ("fleetworker/leg.py", {"fleet-helpers"}),
            ("fleetworker/wave.py", {"fleet-helpers"}),
            ("fleetworker/workers.py", {"fleet-helpers"}),  # cache-misses runs the stream verb
            ("fs.py", {"pr-review-crlf"}),
            ("postmergecleanup/operations.py", {"cleanup", "fleet-worker"}),  # its list, in farsideclose's script
            ("postmergecleanup/shellquote.py", {"fleet-worker"}),
            ("prreview/advisoryreds.py", {"fleet-worker"}),  # the review kit's TRUSTED
            ("prreview/buildhistory.py", {"pr-review"}),
            ("prreview/checkpoint.py", gated),
            ("prreview/drift.py", {"pr-review-crlf"}),
            ("prreview/jqsem.py", {"fleet-helpers"}),
            ("prreview/measurement.py", gated),
            ("prreview/mergebuild.py", PR_REVIEW | {"fleet-worker"}),  # prs reads a build's lock
            ("prreview/reply.py", {"pr-review-crlf"}),
            ("prreview/rerun.py", {"pr-review-crlf"}),
            ("prreview/threads.py", {"pr-review-crlf"}),
        ):
            with self.subTest(module):
                self.assertLessEqual(jobs, self.runs("lib/ludics/" + module))
        self.assertLessEqual(merge | FLEET, self.runs("issue-wave/scripts/fleet-worker.sh"))

    def test_an_edit_to_a_part_runs_the_jobs_of_its_line(self) -> None:
        tree = Tree(str(ROOT))
        mapping = suitemap.read_suite_map(Report(actions=False), tree)
        assert mapping is not None
        jobs = cijobs.read_jobs(tree)
        config = "lib/ludics/fleetworker/config.py"
        text = (ROOT / config).read_text(encoding="utf-8")
        # Not the pr-review jobs, which the module's own line reaches.
        for name in ("DEFAULT_SLOTS", "GPU_TOKENS_DEFAULT", "CPU_ON_TOKENS_DEFAULT", "SHORT_BOUND"):
            edited = re.sub(rf"(?m)^{name} = .*$", f"{name} = None", text)
            with self.subTest(name), patch.object(owed.Change, "sources", return_value=(text, edited)):
                self.assertNotEqual(edited, text)
                skipped = cijobs.skippable([owed.Change(config, ("a", "b"))], tree, mapping, jobs)
                self.assertEqual(EVERY - {*skipped}, FLEET | UNITS)

    def test_a_suite_others_source_runs_their_jobs(self) -> None:
        # Its own line in the workflow is in part 1 alone; every pr-review suite sources it.
        self.assertLessEqual(PR_REVIEW, self.runs("ship-pr/scripts/test-pr-review-lib.sh"))

    def test_an_undecided_path_runs_every_job(self) -> None:
        for path in (SKILL_SCRIPTS, "scripts/preflight.sh", "lib/ludics/__init__.py", "lib/ludics/prreview/gone.py",
                     "ship-pr/scripts/test-gone.sh", "new-dir/tool", "bad\nname"):
            with self.subTest(path):
                self.assertEqual(self.runs(path), EVERY)
                self.assertEqual(self.runs("lib/ludics/owed.py", path, "after-merge/SKILL.md"), EVERY)

    def test_an_empty_diff_runs_every_job(self) -> None:
        self.assertEqual(cijobs.skippable([], Tree(str(ROOT)), {}, cijobs.read_jobs(Tree(str(ROOT)))), [])

    def test_the_classification_is_appended_to_the_output(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch, "out")
            output.write_text("earlier=1\n")
            result = classify("--paths", "lib/ludics/owed.py", "--output", str(output))
            self.assertEqual(result.rc, 0, result.stderr)
            self.assertEqual(output.read_text(), "earlier=1\nunits=none\n" + result.stdout.splitlines()[-1] + "\n")

    def test_the_trace_is_for_a_diff_with_a_unit_module(self) -> None:
        """The first of `none` runs pyright, and so the job, all the same (#2255)."""
        unit = "lib/ludics/tests/test_cijobs.py"
        for want, *paths in (("none", "lib/ludics/owed.py"), ("none", "lib/ludics/tests/wave_harness.py", "README.md"),
                             ("none", "lib/ludics/tests/test_gone.py"), ("none", "scripts/test-py.sh"),
                             ("some", unit), ("some", "README.md", "lib/ludics/owed.py", unit)):
            with self.subTest(paths):
                self.assertEqual(classify("--paths", *paths).stdout.splitlines()[-2], f"units={want}")
        self.assertIn(cijobs.PYRIGHT_JOB, self.runs("lib/ludics/owed.py"))
        # What the workflow makes of it: neither the step nor the deeper checkout on `none`.
        python = [line.strip() for line in cijobs.job_blocks((ROOT / SKILL_SCRIPTS).read_text())[cijobs.PYRIGHT_JOB]]
        self.assertEqual([python.count(line) for line in (cijobs.TRACE_STEP, cijobs.TRACE_DEPTH)], [1, 1])
        self.assertEqual(python[python.index(cijobs.TRACE_STEP) + 5], 'scripts/py -m ludics.suitetrace run "$TRACES" --changed HEAD^1 --jobs 2 || rc=$?')

    def test_every_job_but_the_guards_is_skippable(self) -> None:
        jobs = cijobs.read_jobs(Tree(str(ROOT)))
        self.assertEqual(set(jobs.suites), EVERY)
        keys = re.findall(r"^  ([a-z0-9-]+):$", (ROOT / SKILL_SCRIPTS).read_text().split("\njobs:\n")[1], re.M)
        self.assertEqual(set(keys) - EVERY, {"prompts", "lint", "changes"})
        # The matrix pass repeats every suite, though its lines name only its runner.
        repeated = {s for s in suitemap.suites(Tree(str(ROOT))) if s.startswith("ship-pr/scripts/test-pr-review-")}
        self.assertEqual(jobs.suites["pr-review-hostile"], repeated)

    def test_a_changed_unit_module_runs_the_job_that_traces_it(self) -> None:
        tree = Tree(str(ROOT))
        blocks = cijobs.job_blocks(cijobs.code((ROOT / SKILL_SCRIPTS).read_text()))
        for verb in ("run", "judge"):
            command = f'scripts/py -m ludics.suitetrace {verb} "$TRACES" --changed HEAD^1 '
            self.assertEqual([job for job, lines in blocks.items() if command in "\n".join(lines)], [cijobs.PYRIGHT_JOB])
        jobs = cijobs.read_jobs(tree)
        for suite in suitemap.suites(tree):
            if suite.startswith(owed.UNITS):
                self.assertIn(cijobs.PYRIGHT_JOB, cijobs.reached(owed.Change(suite), [], tree, {}, jobs) or (), suite)

    def test_every_other_file_has_its_line(self) -> None:
        tree = Tree(str(ROOT))
        mapping = suitemap.read_suite_map(Report(actions=False), tree)
        assert mapping is not None
        self.assertLessEqual({*suitemap.FILES}, mapping.keys())

    def test_markdown_a_unit_module_opens_runs_the_package_jobs(self) -> None:
        listed = proc.run_tool("git", ["ls-files", "-z", "*.md"], cwd=str(ROOT))
        self.assertEqual(listed.rc, 0, listed.stderr)
        tracked = {*listed.stdout.split("\0")} - {""}
        opened: dict[str, str] = {}
        for module in sorted((ROOT / owed.UNITS).glob("*.py")):
            # The two suites of check-prompts.sh, which copy every prompt: the small-guards job runs them on every head.
            if module.name.startswith(("checkprompts_cli", "test_checkprompts_cli")):
                continue
            opened |= dict.fromkeys(checkout_joins(module.read_bytes()) & tracked, module.name)
        self.assertLessEqual({"issue-planning/SKILL.md", "ship-pr/SKILL.md", "issue-wave/references/coordinator-kit.md"},
                             opened.keys())
        tree = Tree(str(ROOT))
        mapping = suitemap.read_suite_map(Report(actions=False), tree)
        assert mapping is not None
        jobs = cijobs.read_jobs(tree)
        for path, module in opened.items():
            with self.subTest(path):
                reached = cijobs.reached(owed.Change(path), [owed.Change(path)], tree, mapping, jobs)
                assert reached is not None
                self.assertLessEqual(READ, reached, f"{module} reads {path}: list it in suitemap.FILES, with its line in the map")

    def test_a_scratch_join_opens_no_file_of_the_checkout(self) -> None:
        for source, want in (
            ('os.path.join(ROOT, "after-merge", "SKILL.md")', {"after-merge/SKILL.md"}),
            ('Path(__file__).resolve().parents[3].joinpath("after-merge/SKILL.md")', {"after-merge/SKILL.md"}),
            ('os.path.join(self.repo, "after-merge", "SKILL.md")', set[str]()),
            ('os.path.join(root, "after-merge/SKILL.md")', set[str]()),
            ('Path(tmp).joinpath("after-merge/SKILL.md")', set[str]()),
            ('os.path.join(ROOT, name, "SKILL.md")', set[str]()),
        ):
            with self.subTest(source):
                self.assertEqual(checkout_joins(source.encode()), want)

    def test_no_suite_job_reads_the_unit_modules(self) -> None:
        # Why an edit under lib/ludics/tests/ reaches the package jobs alone.
        for suite, text in cijobs.read_jobs(Tree(str(ROOT))).texts.items():
            self.assertNotRegex(text, r"ludics[./]tests|from ludics import .*\btests\b", suite)

    def test_no_line_without_a_suite_job_serves_a_module_with_one(self) -> None:
        """A line of unit modules alone skips every suite job. That is wrong of a helper a driven
        module imports: fs.py's line was so while the budget and merge suites ran it."""
        tree = Tree(str(ROOT))
        jobs = cijobs.read_jobs(tree)
        mapping = suitemap.read_suite_map(Report(actions=False), tree)
        assert mapping is not None
        driven = {m: jobs.running({run[0] for run in mapping[m]}) for m in suitemap.modules(tree)}
        for module in driven:
            if module.endswith("/__main__.py"):
                continue  # dispatch: it imports each verb's module, driven or not
            source = tree.read_bytes(f"{suitemap.PACKAGE}/{module}")
            assert source is not None
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith("ludics"):
                    continue
                base = str(node.module).split(".")[1:]
                for path in ("/".join(base) + ".py", *("/".join([*base, a.name]) + ".py" for a in node.names)):
                    if driven[module] and path in driven:
                        self.assertTrue(driven[path], f"{module} imports {path}, whose line has no suite job")


class Refusals(unittest.TestCase):
    """A classifier that cannot finish writes no output, and a missing output runs every job."""

    def refuse(self, old: str, new: str, want: str) -> None:
        text = (ROOT / SKILL_SCRIPTS).read_text()
        self.assertIn(old, text)
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch, "tree")
            # The checkout by symlinks, but for the workflow: the map names files anywhere in it.
            for part in (Path(), Path(".github"), Path(".github/workflows")):
                (root / part).mkdir()
                for entry in (ROOT / part).iterdir():
                    if entry.name not in (".git", ".github", "workflows", Path(SKILL_SCRIPTS).name):
                        (root / part / entry.name).symlink_to(entry)
            (root / SKILL_SCRIPTS).write_text(text.replace(old, new, 1))
            output = Path(scratch, "out")
            result = classify("--paths", "lib/ludics/owed.py", "--output", str(output), root=root)
            self.assertEqual(result.rc, 2, result.stdout)
            self.assertIn(want, result.stderr)
            self.assertFalse(output.exists())

    def test_a_job_that_reads_the_classification_another_way(self) -> None:
        own = cijobs.CONDITION.format(job="cleanup")
        for name, new in (
            ("another job's key", cijobs.CONDITION.format(job="wake-lab")),
            ("skipped on a missing output", "if: ${{ !cancelled() && needs.changes.outputs.run == 'true' }}"),
            ("skipped on a push", "timeout-minutes: 15"),
            ("the trace's reading in another job", f"{own}\n    {cijobs.TRACE_STEP}"),
        ):
            with self.subTest(name):
                self.refuse(own, new, "job cleanup must read the classification as exactly")
        for name, old, new in (("a step skipped on a missing output", cijobs.TRACE_STEP, cijobs.TRACE_STEP.replace("!= 'none'", "== 'some'")),
                               ("a depth that lacks the base then", cijobs.TRACE_DEPTH, cijobs.TRACE_DEPTH.replace("!= 'none'", "== 'some'"))):
            with self.subTest(name):
                self.refuse(old, new, "job python must read the classification as exactly")

    def test_a_suite_that_cannot_be_read(self) -> None:
        # Read as empty it would source nothing: the library's edit would skip the job repeating it.
        read = Tree.read
        def unread(tree: Tree, rel: str) -> str | None:
            return None if rel == "ship-pr/scripts/test-pr-review-base-red.sh" else read(tree, rel)
        with patch.object(Tree, "read", unread), self.assertRaises(cli.Exit) as end:
            cijobs.read_jobs(Tree(str(ROOT)))
        self.assertEqual((end.exception.rc, end.exception.message),
                         (2, "cannot read ship-pr/scripts/test-pr-review-base-red.sh"))

    def test_a_skippable_job_that_names_no_suite(self) -> None:
        self.refuse("run: ship-pr/scripts/test-post-merge-cleanup.sh", "run: make cleanup",
                    "job cleanup can be skipped but names no suite")

    def test_usage(self) -> None:
        for args in ((), ("--output", "x"), ("--head", "HEAD")):
            self.assertEqual(classify(*args).rc, 2)
        self.assertEqual(owed.UNITS, "lib/ludics/tests/")

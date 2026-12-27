"""The Bash 5 table (#2123): the command over commits of a copy of the live package, workflow and
suites, with a fake gh answering for the head, and its placing of runs held to the runners' own."""

import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from ludics import bash5, owed, proc
from ludics.checkprompts import suitemap
from ludics.checkprompts.registers import SKILL_SCRIPTS
from ludics.checkprompts.tree import Tree
from ludics.tests.fake import Answer, FakeTool, When, git_warning_once

ROOT = Path(__file__).resolve().parents[3]
GUARDS, HELPERS = "small guards (ubuntu)", "fleet helpers (ubuntu)"
WAKE = "wake-lab (ubuntu)"
PYRIGHT = "python package, pyright (ubuntu)"
LAUNCHER = "fleet launcher, shard ${{ strategy.job-index }} of ${{ strategy.job-total }} (ubuntu)"
PLAN = bash5.plan_of(*((ROOT / path).read_text(encoding="utf-8") for path in (SKILL_SCRIPTS, bash5.UNIT_CUTS, owed.FLEET)),
                     paths=())


def matrix(template: str, runner: str) -> list[str]:
    """The names of a matrix's jobs, at the live cut list's count."""
    total = len(PLAN.cuts[runner]) + 1
    return [template.replace(bash5.INDEX, str(i)).replace(bash5.TOTAL, str(total)) for i in range(total)]


UNITS = "python unit tests, shard ${{ strategy.job-index }} of ${{ strategy.job-total }} (ubuntu)"
UNIT_SHARDS = matrix(UNITS, bash5.UNIT_RUNNER)
HOSTILE = "pr-review fixtures, hostile runner, shard ${{ strategy.job-index }} of ${{ strategy.job-total }} (ubuntu)"


# Every job green, so that a longer line of the suite map changes no fixture here.
EVERY = sorted({job.name for words in PLAN.words.values() for word in words for job in PLAN.jobs(word)})
GREEN = tuple((name, "success") for name in EVERY)


def url(rid: int) -> str:
    return f"https://github.com/o/r/actions/runs/1/job/{rid}"


def link(name: str) -> str:
    """The job's cell, of a head where ``GREEN`` stands."""
    return f"[{name}]({url(EVERY.index(name) + 1)})"


class Command(unittest.TestCase):
    tmp: str
    # A unit module an edit of scripts/wake-lab.sh owes, in the middle of its shard.
    QUEUE = "lib/ludics/tests/test_fleetworker_wave_queue.py"

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = os.path.realpath(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.state = cls.enterClassContext(tempfile.TemporaryDirectory())
        shutil.copytree(ROOT / suitemap.PACKAGE, Path(cls.tmp) / suitemap.PACKAGE, ignore=shutil.ignore_patterns("__pycache__"))
        for name in {*suitemap.suites(Tree(str(ROOT))), *suitemap.FILES, SKILL_SCRIPTS}:
            target = Path(cls.tmp) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copy(ROOT / name, target)
        cls.git("init", "-q", "-b", "main")
        cls.commit()

    @classmethod
    def git(cls, *args: str) -> str:
        done = proc.run_tool("git", args, cwd=cls.tmp)
        if done.rc:
            raise AssertionError(done.stderr)
        return done.stdout.strip()

    @classmethod
    def commit(cls) -> str:
        cls.git("add", "-A")
        cls.git("-c", "user.name=fixture", "-c", "user.email=f@example.org", "-c", "commit.gpgsign=false",
                "commit", "-qm", "fixture")
        return cls.git("rev-parse", "HEAD")

    def setUp(self) -> None:
        self.git("checkout", "-q", "-f", "-B", "edit", "main")
        self.base = self.git("rev-parse", "main")
        self.gh = self.enterContext(FakeTool("gh"))

    def edit(self, *paths: str) -> str:
        """The head: each file with a line more, which is no comment."""
        for path in paths:
            with open(Path(self.tmp) / path, "a", encoding="utf-8") as f:
                f.write("\nEDITED = 1\n")
        return self.commit()

    def base_moves(self, path: str, old: str, new: str) -> None:
        self.git("checkout", "-q", "--detach", self.base)
        target = Path(self.tmp) / path
        text = target.read_text(encoding="utf-8")
        self.assertIn(old, text)
        target.write_text(text.replace(old, new, 1), encoding="utf-8")
        self.base = self.commit()
        self.git("checkout", "-q", "edit")

    def ask(self, head: str, *checks: tuple[str, str | None], fail: str = "", second: int | None = None) -> proc.Completed:
        """The command, with these check runs at the head: a name and a conclusion, numbered from 1.
        Those after the first ``second`` are of a second workflow run."""
        listed = [{"name": name, "conclusion": conclusion, "html_url": url(i), "id": i, "app": {"slug": "github-actions"},
                   "check_suite": {"id": 2 if second is not None and i > second else 1}}
                  for i, (name, conclusion) in enumerate(checks, 1)]
        pull = {"head": {"sha": head}, "base": {"ref": "main"}}
        self.gh.route(
            (When(text=("/check-runs?",)), Answer(1, stderr=fail) if fail else Answer(stdout=json.dumps({"check_runs": listed}), jq=True)),
            (When(has=("repos/o/r/git/ref/heads/main",)), Answer(stdout=json.dumps({"object": {"sha": self.base}}), jq=True)),
            (When(has=("repos/o/r/pulls/7",)), Answer(stdout=json.dumps(pull), jq=True)))
        env = {**os.environ, "SHIP_PR_STATE_DIR": self.state, "SHIP_PR_API_ATTEMPTS": "1"}
        return proc.run_tool(str(ROOT / "scripts/py"), ["-m", "ludics.bash5", "o/r#7"], cwd=self.tmp, env=env)

    def refused(self, done: proc.Completed, *want: str, rc: int = 1) -> None:
        self.assertEqual((done.rc, done.stdout), (rc, ""), done.stderr)
        for text in want:
            self.assertIn(text, done.stderr)

    def test_the_whole_table(self) -> None:
        head = self.edit("scripts/wake-lab.sh")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(lines[0], f"CI's record at `{head}`, as `scripts/py -m ludics.bash5` prints it. Each job concluded `success`.")
        self.assertEqual(lines[1:4], ["", "| Owed run | Job of `skill-scripts.yml` |", "|---|---|"])
        self.assertIn(f"| `scripts/test-wake-lab.sh` | {link(WAKE)} |", lines)
        self.assertIn(f"| `issue-wave/scripts/test-fleet-execution.py` | {link(HELPERS)} |", lines)
        self.assertEqual(len([line for line in lines if line.startswith("| `ludics.tests.test_")]),
                         len(re.findall("test_", self.owed_units())))

    def owed_units(self) -> str:
        done = proc.run_tool(str(ROOT / "scripts/py"), ["-m", "ludics.owed", "--base", "main"], cwd=self.tmp)
        return "".join(line for line in done.stdout.splitlines() if line.startswith(owed.UNIT_RUN))

    def test_a_package_change_owes_every_shard(self) -> None:
        head = self.edit("lib/ludics/owed.py")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        rows = done.stdout.splitlines()[4:]
        self.assertIn("| every unit module | " + "<br>".join(map(link, UNIT_SHARDS)) + " |", rows)
        self.assertIn(f"| `{owed.PYRIGHT}` | {link(PYRIGHT)} |", rows)
        # The modules owed by name keep their rows, each with its shard's link alone.
        for name in re.findall(r"\btest_\w+", self.owed_units()):
            module = f"ludics.tests.{name}"
            shard = sum(cut <= module for cut in PLAN.cuts[bash5.UNIT_RUNNER])
            self.assertIn(f"| `{module}` | {link(UNIT_SHARDS[shard])} |", rows)
        self.refused(self.ask(head, *(check for check in GREEN if check[0] != UNIT_SHARDS[-1])),
                     f"- every unit module: {UNIT_SHARDS[-1]} has no check run at this head")

    def test_markdown_below_lib_owes_every_shard_and_no_type_check(self) -> None:
        head = self.edit("lib/ludics/README.md")
        checks = [(name, "skipped" if name == PYRIGHT else conclusion) for name, conclusion in GREEN]
        done = self.ask(head, *checks)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn("| every unit module | " + "<br>".join(map(link, UNIT_SHARDS)) + " |", done.stdout.splitlines())
        self.assertNotIn(PYRIGHT, done.stdout)
        for shard in UNIT_SHARDS:
            with self.subTest(shard):
                self.refused(self.ask(head, *(check for check in checks if check[0] != shard)),
                             f"- every unit module: {shard} has no check run at this head")

    def test_a_job_that_is_no_record_is_named_and_no_table_is_printed(self) -> None:
        head = self.edit("scripts/test-wake-lab.sh")
        for conclusion, why in (("skipped", "was skipped"), ("failure", "is red"), ("timed_out", "is red"), (None, "is still running"),
                                ("cancelled", "was stopped"), ("neutral", "concluded neutral")):
            with self.subTest(conclusion):
                self.refused(self.ask(head, (GUARDS, "success"), (WAKE, conclusion)),
                             f"- `scripts/test-wake-lab.sh`: {WAKE} {why}: {url(2)}")
        self.refused(self.ask(head, (GUARDS, "success")), f"{WAKE} has no check run at this head")

    def test_a_matrix_skipped_whole(self) -> None:
        """GitHub then lists one check run, under the name as the workflow spells it."""
        head = self.edit(owed.FLEET)
        shards = matrix(LAUNCHER, owed.FLEET)
        self.refused(self.ask(head, (LAUNCHER, "skipped")), *(f"{name} was skipped: {url(1)}" for name in shards))
        # A dispatch at the same head ran them, as README's Tests section says to.
        done = self.ask(head, (LAUNCHER, "skipped"), *((name, "success") for name in shards))
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn("<br>".join(f"[{name}]({url(i)})" for i, name in enumerate(shards, 2)), done.stdout)

    def test_several_runs_of_one_job(self) -> None:
        head = self.edit("scripts/test-wake-lab.sh")
        for checks, link in (((None, "success"), 0), (("success", None), 0), (("failure", "success"), 0), (("success", "skipped"), 1),
                             (("cancelled", "success"), 2), (("success", "success"), 2)):
            with self.subTest(checks):
                done = self.ask(head, *((WAKE, conclusion) for conclusion in checks))
                self.assertEqual(done.rc, 0 if link else 1, done.stderr)
                self.assertEqual(f"[{WAKE}]({url(link)})" in done.stdout, bool(link))

    def test_a_checkout_that_is_not_the_head(self) -> None:
        self.edit("scripts/test-wake-lab.sh")
        self.refused(self.ask("0" * 40, (WAKE, "success")), f"the head of o/r#7 is {'0' * 40}", rc=2)
        head = self.git("rev-parse", "HEAD")
        with open(Path(self.tmp) / "README.md", "a", encoding="utf-8") as f:
            f.write("more\n")
        self.refused(self.ask(head, (WAKE, "success")), "uncommitted changes", rc=2)

    def test_a_checkout_git_does_not_read_whole_is_no_clean_one(self) -> None:
        head = self.edit("scripts/test-wake-lab.sh")
        checks = ((GUARDS, "success"), (WAKE, "success"))
        with git_warning_once() as reads:
            self.refused(self.ask(head, *checks), "did not read the whole of this checkout (warning: could not open directory 'shut/')", rc=2)
            self.assertEqual(reads(), 1)
            self.assertEqual(self.ask(head, *checks).rc, 0)

    def test_a_read_github_did_not_answer(self) -> None:
        self.refused(self.ask(self.edit("scripts/test-wake-lab.sh"), fail="HTTP 500: broken\n"), "nothing was judged", rc=3)

    def test_the_base_moved_a_run_to_another_job(self) -> None:
        head = self.edit("scripts/test-wake-lab.sh", "scripts/test-py.sh")
        checks = ((WAKE, "success"), (GUARDS, "success"))
        self.base_moves(SKILL_SCRIPTS, "    name: small guards (ubuntu)", "    # why\n    name: small guards (ubuntu)")
        self.assertEqual(self.ask(head, *checks).rc, 0)
        self.base_moves(SKILL_SCRIPTS, "        run: scripts/test-wake-lab.sh\n", "        run: scripts/test-gone.sh\n")
        done = self.ask(head, *checks)
        self.refused(done, "- scripts/test-wake-lab.sh: since the merge base the base branch has moved it")
        self.assertNotIn("test-py.sh", done.stderr)

    def test_the_base_moved_a_section_over_a_cut(self) -> None:
        """The cut list is the same; the section's place in the suite is not."""
        head = self.edit("scripts/check-silent-setup.sh")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn(f"| `{owed.FLEET}`: `section call listing`", done.stdout)
        moved = '  "section call listing"\n'
        self.base_moves(owed.FLEET, moved, "")
        self.base_moves(owed.FLEET, "SECTIONS=(\n", "SECTIONS=(\n" + moved)
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        what = f"`{owed.FLEET}`: `section call listing`, `section leftover check`"
        self.assertIn(self.moved_row(what, LAUNCHER, owed.FLEET), done.stdout)

    def moved_row(self, what: str, template: str, runner: str) -> str:
        return f"| {what} (covered by these shards, all green in one run) | {'<br>'.join(map(link, matrix(template, runner)))} |\n"

    def recut(self) -> tuple[str, list[str]]:
        """A head that owes launcher sections, which the base then moves over a cut, and the shards."""
        head = self.edit("scripts/check-silent-setup.sh")
        at = "|".join(PLAN.cuts[owed.FLEET])
        self.base_moves(SKILL_SCRIPTS, f"FLEET_WORKER_TEST_CUTS: {at}", f"FLEET_WORKER_TEST_CUTS: {at}|{[*PLAN.sections][-1]}")
        return head, matrix(LAUNCHER, owed.FLEET)

    def test_shards_the_base_cut_again(self) -> None:
        """Every shard green in one run is the suite, at the count of shards that run had."""
        head, shards = self.recut()
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn("<br>".join(map(link, shards)), done.stdout)
        others = [check for check in GREEN if check[0] not in shards]
        after = [name.replace(f" of {len(shards)} ", f" of {len(shards) + 1} ") for name in shards]
        after.append(after[0].replace("shard 0", f"shard {len(shards)}"))
        done = self.ask(head, *others, *((name, "success") for name in after))
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn(f"[{after[-1]}]({url(len(others) + len(after))})", done.stdout)

    def test_shards_cut_again_that_are_no_whole_run(self) -> None:
        head, shards = self.recut()
        others = [check for check in GREEN if check[0] not in shards]
        first = len(others) + 1
        for conclusion, why in (("skipped", "was skipped"), ("failure", "is red"), (None, "is still running"),
                                ("cancelled", "was stopped")):
            with self.subTest(conclusion):
                self.refused(self.ask(head, *others, (shards[0], conclusion), *((name, "success") for name in shards[1:])),
                             f"{shards[0]} {why}: {url(first)}")
        green = [(name, "success") for name in shards]
        self.refused(self.ask(head, *others, *green[1:]), f"{shards[0]} has no check run beside the other shards of its run")
        self.refused(self.ask(head, *others), f"{LAUNCHER} has no check run at this head")
        self.refused(self.ask(head, *others, (LAUNCHER, "skipped")), f"{LAUNCHER} was skipped: {url(first)}")
        with self.subTest("every shard green, in two runs"):
            self.refused(self.ask(head, *others, *green[:3], *green[3:], second=len(others) + 3), "has no check run beside")
        with self.subTest("a whole run, and a red shard of another"):
            self.refused(self.ask(head, *others, *green, (shards[2], "failure"), second=len(others) + len(green)),
                         f"{shards[2]} is red: {url(first + len(green))}")
        with self.subTest("a whole run, and one that failed before its matrix had shards"):
            self.refused(self.ask(head, *others, *green, (LAUNCHER, "failure"), second=len(others) + len(green)),
                         f"{LAUNCHER} is red: {url(first + len(green))}")
        with self.subTest("a whole run, and a later one that was stopped"):
            done = self.ask(head, *others, *green, (shards[2], "cancelled"), second=len(others) + len(green))
            self.assertEqual(done.rc, 0, done.stderr)

    def complementary(self, head: str, row: str, template: str, runner: str) -> None:
        """Two runs at the head, on cuts of one count, each without another shard: a part that the cut
        moved between those two may have run in neither."""
        shards = matrix(template, runner)
        others = [check for check in GREEN if check[0] not in shards]
        first, second = ([(name, "cancelled" if name == gone else "success") for name in shards] for gone in shards[:2])
        self.refused(self.ask(head, *others, *first, *second, second=len(others) + len(shards)),
                     f"- {row}: {shards[1]} was stopped: {url(len(others) + len(shards) + 2)}")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn(self.moved_row(row, template, runner), done.stdout)

    def test_a_whole_launcher_run_cut_again_at_one_count(self) -> None:
        head = self.edit(owed.FLEET)
        cut = PLAN.cuts[owed.FLEET][0]
        later = [*PLAN.sections][[*PLAN.sections].index(cut) + 1]
        with self.subTest("the cut moved"):
            self.base_moves(SKILL_SCRIPTS, f"FLEET_WORKER_TEST_CUTS: {cut}|", f"FLEET_WORKER_TEST_CUTS: {later}|")
            self.complementary(head, f"`{owed.FLEET}`", LAUNCHER, owed.FLEET)
        with self.subTest("a section moved over a cut that stands"):
            self.base = self.git("rev-parse", "main")
            self.base_moves(owed.FLEET, f'  "{cut}"\n  "{later}"\n', f'  "{later}"\n  "{cut}"\n')
            self.complementary(head, f"`{owed.FLEET}`", LAUNCHER, owed.FLEET)

    def test_every_unit_module_cut_again_at_one_count(self) -> None:
        """The cut goes one module on, so only that one is in another shard."""
        head = self.edit("lib/ludics/bash5.py")
        cut = PLAN.cuts[bash5.UNIT_RUNNER][0]
        modules = sorted(f"ludics.tests.{path.stem}" for path in (ROOT / owed.UNITS).glob("test_*.py"))
        self.base_moves(bash5.UNIT_CUTS, f"\n{cut}\n", f"\n{next(module for module in modules if module > cut)}\n")
        self.complementary(head, bash5.ALL_UNITS, UNITS, bash5.UNIT_RUNNER)

    def test_the_base_renamed_a_section(self) -> None:
        """Its shards are all green, and ran it under another name if at all."""
        head = self.edit("scripts/check-silent-setup.sh")
        self.base_moves(owed.FLEET, '  "section call listing"\n', '  "section call list"\n')
        self.refused(self.ask(head, *GREEN), f"- {owed.FLEET}: since the merge base", "a section of it")

    def test_the_base_moved_a_section_run_out_of_the_matrix(self) -> None:
        head = self.edit("scripts/check-silent-setup.sh")
        self.base_moves(SKILL_SCRIPTS, "    name: fleet launcher, shard", "    name: launcher, shard")
        self.refused(self.ask(head, *GREEN), f"- {owed.FLEET}: since the merge base the base branch has moved it to another job")

    def test_the_base_renamed_a_unit_module(self) -> None:
        """Its shard would be the same one, green, and ran it under another name if at all."""
        head = self.edit("scripts/wake-lab.sh")
        self.git("checkout", "-q", "--detach", self.base)
        self.git("mv", self.QUEUE, self.QUEUE.replace("_queue", "_queued"))
        self.base = self.commit()
        self.git("checkout", "-q", "edit")
        self.refused(self.ask(head, *GREEN), f"- {self.QUEUE}: since the merge base", "or renamed or removed it")
        # Nor does a cut that moved as well make every shard its record (#2175).
        module = self.QUEUE.removeprefix("lib/").removesuffix(".py").replace("/", ".")
        at = PLAN.cuts[bash5.UNIT_RUNNER]
        shard = sum(cut <= module for cut in at)
        self.base_moves(bash5.UNIT_CUTS, f"\n{at[shard - 1]}\n", "\nludics.tests.test_fleetworker_wave_review\n")
        self.refused(self.ask(head, *GREEN), f"- {self.QUEUE}: since the merge base", "or renamed or removed it")

    def test_the_base_renamed_a_module_a_package_change_owes(self) -> None:
        """Every shard is owed and green there too, which says nothing of a module none of them has."""
        head = self.edit("lib/ludics/fleetworker/inputs.py")
        self.assertEqual(self.ask(head, *GREEN).rc, 0)
        module = "lib/ludics/tests/test_fleetworker_wave_drive.py"
        self.git("checkout", "-q", "--detach", self.base)
        self.git("mv", module, module.replace("_drive", "_driven"))
        self.base = self.commit()
        self.git("checkout", "-q", "edit")
        done = self.ask(head, *GREEN)
        self.refused(done, f"- {module}: since the merge base")
        self.assertEqual(done.stderr.count("\n- "), 1, done.stderr)

    def test_a_unit_cut_that_moves(self) -> None:
        head = self.edit("scripts/wake-lab.sh")
        module = self.QUEUE.removeprefix("lib/").removesuffix(".py").replace("/", ".")
        at = PLAN.cuts[bash5.UNIT_RUNNER]
        shard = sum(cut <= module for cut in at)
        self.base_moves(bash5.UNIT_CUTS, f"\n{at[shard]}\n", "\nludics.tests.test_owed\n")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn(f"| `{module}` | [{UNIT_SHARDS[shard]}](", done.stdout)
        self.base_moves(bash5.UNIT_CUTS, f"\n{at[shard - 1]}\n", "\nludics.tests.test_fleetworker_wave_review\n")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn(self.moved_row(f"`{module}`", UNITS, bash5.UNIT_RUNNER), done.stdout)

    def test_a_launcher_cut_that_leaves_the_section_in_its_shard(self) -> None:
        head = self.edit("README.md")
        cut = PLAN.cuts[owed.FLEET][0]
        later = [*PLAN.sections][[*PLAN.sections].index(cut) + 1]
        self.base_moves(SKILL_SCRIPTS, f"FLEET_WORKER_TEST_CUTS: {cut}|", f"FLEET_WORKER_TEST_CUTS: {later}|")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn(link(matrix(LAUNCHER, owed.FLEET)[0]), done.stdout)

    def test_a_hostile_cut_that_moves(self) -> None:
        """What is owed there is the shard, so a moved bound is another run, which only the whole matrix holds."""
        head = self.edit("ship-pr/scripts/test-pr-review-watch.sh")
        self.assertEqual(self.ask(head, *GREEN).rc, 0)
        self.base_moves(SKILL_SCRIPTS, "|test-pr-review-reply.sh\n", "|test-pr-review-rounds.sh\n")
        done = self.ask(head, *GREEN)
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertIn(self.moved_row(f"`{owed.HOSTILE_RUNNER}`", HOSTILE, owed.HOSTILE_RUNNER), done.stdout)
        gone = matrix(HOSTILE, owed.HOSTILE_RUNNER)[0]
        done = self.ask(head, *(check for check in GREEN if check[0] != gone))
        self.refused(done, f"- `{owed.HOSTILE_RUNNER}`: {gone} has no check run")
        self.assertNotIn("test-pr-review-watch.sh", done.stderr)

    def test_a_suite_that_is_not_the_commits(self) -> None:
        head = self.edit("scripts/wake-lab.sh")
        stray = Path(self.tmp) / "lib/ludics/tests/test_fleetworker_wave_extra.py"
        stray.write_text("", encoding="utf-8")
        self.addCleanup(stray.unlink)
        self.refused(self.ask(head, *GREEN), f"lib/ludics/tests/{stray.name} is in this checkout and not in {head}", rc=2)

    def test_a_base_that_gives_no_diff(self) -> None:
        head = self.edit("scripts/test-wake-lab.sh")
        self.base = "1" * 40
        self.refused(self.ask(head, (WAKE, "success")), f"does not have {'1' * 40}, the tip of main: fetch it from o/r first", rc=2)
        self.base = head
        self.refused(self.ask(head, (WAKE, "success")), f"main already holds {head}", rc=2)

    def test_nothing_owed(self) -> None:
        (Path(self.tmp) / "NOTES.md").write_text("new\n", encoding="utf-8")
        done = self.ask(self.commit())
        self.assertEqual(done.rc, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], ["", "Changed paths the suite map gives no suite: `NOTES.md`"])
        self.assertTrue(done.stdout.startswith("No suite is owed at `"))


class Placing(unittest.TestCase):
    """Against the live workflow, by the runners' own listing of each shard."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tree = Tree(str(ROOT))

    def listed(self, *command: str, env: dict[str, str]) -> list[str]:
        done = proc.run_tool(command[0], command[1:], cwd=str(ROOT), env={**os.environ, **env})
        self.assertEqual(done.rc, 0, done.stderr)
        return done.stdout.splitlines()

    def test_each_section_is_in_the_shard_that_runs_it(self) -> None:
        at = PLAN.cuts[owed.FLEET]
        rows = bash5.place(owed.FLEET, {""}, PLAN, PLAN.sections)
        self.assertEqual(len(rows), len(at) + 1)
        for i, (what, jobs) in enumerate(rows):
            own = self.listed(owed.FLEET, "--list", "--shard", f"{i}/{len(at) + 1}", env={"FLEET_WORKER_TEST_CUTS": "|".join(at)})
            self.assertEqual(what, f"`{owed.FLEET}`: " + ", ".join(bash5.span(one) for one in own))
            self.assertEqual([job.name for job in jobs], [f"fleet launcher, shard {i} of {len(at) + 1} (ubuntu)"])

    def test_each_unit_module_is_in_the_shard_that_runs_it(self) -> None:
        total = len(PLAN.cuts[bash5.UNIT_RUNNER]) + 1
        for i in range(total):
            for module in self.listed("scripts/py", bash5.UNIT_RUNNER, "--shard", f"{i}/{total}", "--list", env={}):
                suite = "lib/" + module.replace(".", "/") + ".py"
                [(what, jobs)] = bash5.place(suite, set(), PLAN, PLAN.sections)
                self.assertEqual((what, [job.name for job in jobs]), (f"`{module}`", [f"python unit tests, shard {i} of {total} (ubuntu)"]))

    def test_every_suite_has_a_job(self) -> None:
        for suite in [*suitemap.suites(self.tree), owed.PYRIGHT, bash5.ALL_UNITS]:
            with self.subTest(suite):
                for _, jobs in bash5.place(suite, set(), PLAN, PLAN.sections):
                    self.assertTrue(jobs)
                    self.assertFalse([job.name for job in jobs if "${{" in job.name])
        # The hostile job's own check runs in each of its rows.
        [(_, jobs)] = bash5.place("ship-pr/scripts/test-pr-review-hostile.py", set(), PLAN, PLAN.sections)
        total = len(PLAN.cuts[owed.HOSTILE_RUNNER]) + 1
        self.assertEqual(len(jobs), total)
        [(what, jobs)] = bash5.place(owed.HOSTILE_RUNNER, {f"1/{total}"}, PLAN, PLAN.sections)
        self.assertEqual((what, [job.name for job in jobs]), (f"`{owed.HOSTILE_RUNNER} --shard 1/{total}`",
                                                             [f"pr-review fixtures, hostile runner, shard 1 of {total} (ubuntu)"]))

    def test_no_other_workflow_has_a_job_of_the_same_name(self) -> None:
        """A check run gives its job's name and no workflow."""
        for path in (ROOT / ".github/workflows").glob("*.yml"):
            if path.name != Path(SKILL_SCRIPTS).name:
                names = set(re.findall(r"(?m)^    name: (.+)$", path.read_text(encoding="utf-8")))
                self.assertFalse(names & {*PLAN.names.values()}, path.name)

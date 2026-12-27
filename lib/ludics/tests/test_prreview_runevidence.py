"""``pr-review.sh run-evidence`` (prreview/runevidence.py, ludics#2275).

A slot batch's log comes from the real slot (test_fleetworker_treestate.py's fixture) and a merged-tree
check's from the real ``merge-build`` (test_prreview_mergedry.py). A real leg's is read in
test-fleet-worker.sh's "execution leg" section; here a leg's log is ``LEG``, that shape shortened.
"""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.prreview import runevidence
from ludics.prreview.core import GhSession, load_config
from ludics.tests import test_fleetworker_treestate as treestate

SHA, BASE = "a" * 40, "b" * 40
GUARD = "EXECUTION HOLD box: sleep:idle block inhibitor held for: box slot 1 of 2: "
QUOTED = f"EXECUTION SLOT box: tree at start: /x at {BASE}, clean"  # what a suite's own output may hold
LEG = f"""EXECUTION LEG box: base origin/main at {BASE} (origin/HEAD), fetched from origin before the run; was {BASE}
EXECUTION SLOT box: slot 1 of 2 held for: bash /t/gate.sh /t/gate.say -- bash /t/leg.sh  3 --deadline 9 --cpu {{runner}}
{GUARD}bash /t/gate.sh...
EXECUTION LEG box: created /wt at {SHA} (topic, fetched from origin) for request r-1, worktree clean; observed_sha={SHA}
EXECUTION SLOT box: inside slot 1 of 2, held by an enclosing batch, for: py -c import os
 box main bash -c 
    shift 4; exec "$@" leg-run main /t/leg   {{runner}}
EXECUTION LEG box: runner exit 7 at {BASE}
EXECUTION LEG box: runner exit 0 at {SHA}
execution-leg: exit: 0
"""



def record(directory: str, log: str, rc: str = "0", request: str = "r-1") -> tuple[str, bool]:
    """The evidence of a bg-run.sh run directory with this log; no rc file for an empty ``rc``."""
    os.makedirs(directory, exist_ok=True)
    for name, text in (("log", log), ("cpid", "1\n"), ("rc", rc), ("request", request)):
        if text:
            with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
                f.write(text)
    return runevidence.evidence(directory)


class Directory(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-runevidence."))
        self.addCleanup(shutil.rmtree, self.dir)

    def of(self, log: str, rc: str = "0") -> tuple[str, bool]:
        return record(self.dir, log, rc)

    def end(self) -> str:
        return f"; run directory `{self.dir}`"


class SlotBatch(treestate.Fixture):
    def of(self, *command: str, own: str = "", cwd: str = "") -> tuple[str, bool]:
        rc, log = self.batch(*command, own=own, cwd=cwd)
        return record(os.path.join(self.dir, "run"), log, str(rc))

    def test_a_real_batchs_line_holds_every_fact(self) -> None:
        line, whole = self.of("sh", "-c", "exit 3", own=self.wt)
        self.assertEqual(line, f"`sh -c exit 3`; exit 3; commit {self.sha}; tree clean at start; on testbox;"
                               f" run directory `{self.dir}/run`")
        self.assertTrue(whole)

    def test_a_dirty_start_is_said_whatever_the_command_quotes(self) -> None:
        open(os.path.join(self.wt, "new"), "w", encoding="utf-8").close()
        line, _ = self.of("true", own=self.wt)
        self.assertIn(f"commit {self.sha}; tree NOT CLEAN at start (1 uncommitted path(s): new)", line)
        quoted = QUOTED.replace("SLOT box", "SLOT testbox")
        for what, command in (("its text", ("true", f"\n{quoted}")), ("its text, then more", ("true", f"\n{quoted}\nmore")),
                              ("its output", ("sh", "-c", f"echo '{quoted}'"))):
            with self.subTest(what=what):
                line, whole = self.of(*command, own=self.wt)
                self.assertNotIn(BASE, line)
                self.assertIn("MISSING command, commit and tree at start: ", line)
                self.assertFalse(whole)

    def test_a_batch_without_own_checkout_lacks_its_tree(self) -> None:
        line, whole = self.of("echo", f"one\n{QUOTED.replace('SLOT box', 'SLOT testbox')}")
        self.assertIn("MISSING command, commit and tree at start: ", line)
        self.assertNotIn(BASE, line)
        self.assertFalse(whole)

    def test_a_batch_outside_its_checkout_lacks_its_tree_and_says_why(self) -> None:
        line, whole = self.of("true", own=self.wt, cwd=self.dir)
        self.assertIn(f"`true`; exit 0; MISSING commit and tree at start: not recorded: the batch runs in {self.dir}, not in", line)
        self.assertFalse(whole)


class SlotLog(Directory):
    HELD = "EXECUTION SLOT box: slot 1 of 2 held for: "
    TREE = f"EXECUTION SLOT box: tree at start: /wt at {SHA}, clean\n"

    def test_a_command_of_several_lines_is_missing_with_its_tree(self) -> None:
        for what, command in (("plain", "sh -c a\nb"), ("a tree line", f"sh -c a\n{QUOTED}"), ("a guard's", f"sh -c a\n{GUARD}b")):
            with self.subTest(what=what):
                line, whole = self.of(f"{self.HELD}{command}\n{GUARD}{command}\n{self.TREE}")
                self.assertTrue(line.startswith("MISSING command, commit and tree at start: "), line)
                self.assertNotIn(BASE, line)
                self.assertFalse(whole)

    def test_a_guard_alone_shows_the_command_and_no_tree(self) -> None:
        line, whole = self.of(f"{self.HELD}x y\n{GUARD}x y\nout\n", "")
        self.assertTrue(line.startswith("`x y`; MISSING exit status: no readable rc: "), line)
        self.assertIn("; MISSING commit and tree at start: the log has no `tree at start` line", line)
        self.assertFalse(whole)

    def test_a_batch_nested_in_a_slot_is_not_another_logs(self) -> None:
        line, whole = self.of(f"EXECUTION SLOT box: inside slot 1 of 2, held by an enclosing batch, for: cat log\n{self.HELD}x\n{self.TREE}")
        self.assertTrue(line.startswith("MISSING command, commit and tree at start: the batch ran inside another's slot"), line)
        self.assertFalse(whole)

    def test_waiting_lane_and_warning_lines_are_the_slots(self) -> None:
        line, whole = self.of("bg-run: a note\nEXECUTION SLOT box: waiting up to 9s for an execution slot; slot 1: held\n"
                              "EXECUTION SLOT box: slot 2 of 2, the short-batch lane, held for: a `b` c\n"
                              "EXECUTION SLOT WARNING box: shell pipeline without recognised pipefail\n"
                              f"EXECUTION HOLD box: WARNING: running WITHOUT a sleep inhibitor\n{self.TREE}")
        self.assertEqual(line, f"``a `b` c``; exit 0; commit {SHA}; tree clean at start; on box{self.end()}")
        self.assertTrue(whole)

    def test_a_refused_slot_ran_nothing(self) -> None:
        line, whole = self.of("EXECUTION SLOT REFUSED box: all 2 run-time correctness slots busy after 9s\n", "75")
        self.assertIn("so the batch never started; the log ends: EXECUTION SLOT REFUSED box: all 2", line)
        self.assertIn("; exit 75; ", line)
        self.assertFalse(whole)


class Leg(Directory):
    def test_a_legs_line_holds_every_fact(self) -> None:
        self.assertEqual(self.of(LEG.format(runner="scripts/x.sh a b")),
                         (f"`scripts/x.sh a b`; exit 0; commit {SHA}; tree clean at start; on box{self.end()}", True))

    def test_the_legs_own_status_is_said_beside_the_runners(self) -> None:
        line, whole = self.of(LEG.format(runner="x").replace("leg: exit: 0", "leg: exit: 1"), "1")
        self.assertIn("`x`; exit 0; the leg's own exit 1; commit ", line)
        self.assertTrue(whole)

    def test_an_earlier_legs_log_supplies_nothing(self) -> None:
        """Printed by the slot plan, before the leg's own lines, or by the runner, after them."""
        shipped = "EXECUTION LEG box: --file shipped as /far/f.sh, the runner's {file}\n"
        own, other = LEG.format(runner="cat log"), LEG.format(runner="other").replace(SHA, BASE)
        first, rest = own.split("\n", 1)
        opening, runner = own.split("EXECUTION LEG box: runner exit 7")
        want = self.of(own)
        self.assertTrue(want[1])
        for what, log in (("the plan", f"{first}\n{SlotLog.HELD}plan\n{shipped}{other}{rest}"),
                          ("the runner", f"{opening}{shipped}{other}EXECUTION LEG box: runner exit 7{runner}")):
            with self.subTest(what=what):
                self.assertEqual(self.of(log), want)
        # At the same commit the two cannot be told apart, so what they disagree on is missing.
        line, whole = self.of(f"{opening}{LEG.format(runner='other')}EXECUTION LEG box: runner exit 7{runner}")
        self.assertTrue(line.startswith("MISSING command: "), line)
        self.assertFalse(whole)
        line, whole = record(self.dir, own, request="r-2")
        self.assertTrue(line.startswith("MISSING command and tree at start: no `observed_sha` line agrees"), line)
        self.assertFalse(whole)

    def test_each_fact_the_log_lacks_is_named(self) -> None:
        log = LEG.format(runner="x y")
        CLOSE = "MISSING command, commit, tree at start and the runner's exit status: the leg does not close"
        for what, changed, said in (
            ("no runner exit", log.replace(f"EXECUTION LEG box: runner exit 0 at {SHA}", "a line"), CLOSE),
            ("only a quoted runner exit", log.replace(f"runner exit 0 at {SHA}", "no runner status recorded (wrapper exit 1)")
             .replace(f"runner exit 7 at {BASE}", f"runner exit 7 at {SHA}"), CLOSE),
            ("a quoted runner exit before other output", log.replace(f"runner exit 0 at {SHA}\n", f"runner exit 0 at {SHA}\nmore\n"),
             CLOSE),
            ("an unread tree", log.replace("worktree clean", "worktree UNREAD (git exit 0: warning: x)"),
             "MISSING tree at start: UNREAD (git exit 0: warning: x)"),
            ("a leg from before the tree was said", log.replace(", worktree clean", ""), "MISSING tree at start: the leg's"),
            ("no nested slot line", log.replace("leg-run", "leg"), "MISSING command: "),
            ("a nested line that is not the leg's", log.replace("/t/leg   x y", "/t/leg   z y"), "MISSING command: "),
            ("a runner never started", log.replace("observed_sha=", "sha "), "MISSING command and tree at start: "),
            ("another leg's status", log.replace("leg: exit: 0", "leg: exit: 3"), CLOSE),
            ("a runner of several lines", LEG.format(runner="x\ny"), "MISSING command: "),
        ):
            with self.subTest(what=what):
                self.assertNotEqual(changed, log)
                line, whole = self.of(changed)
                self.assertIn(said, line)
                self.assertFalse(whole)

    def test_a_shipped_file_is_named_as_text_the_log_lacks(self) -> None:
        log = LEG.format(runner="bash /far/f.1.sh")
        line, whole = self.of(log.replace("\n", "\nEXECUTION LEG box: --file shipped as /far/f.1.sh, the runner's {file}\n", 1))
        self.assertTrue(line.startswith("`bash {file}`; exit 0; "), line)
        self.assertIn("MISSING what {file} ran: ", line)
        self.assertFalse(whole)


class LongLog(Directory):
    def test_a_long_log_is_read_at_its_two_ends(self) -> None:
        log = LEG.format(runner="x")
        at = log.index(f"EXECUTION LEG box: runner exit 7 at {BASE}")
        with mock.patch.multiple(runevidence, HEAD=at + 9, TAIL=len(log) - at + 9):
            line, whole = self.of(log[:at] + "a suite's line\n" * 999 + log[at:])
        self.assertEqual((line, whole), self.of(log))
        self.assertTrue(whole)


class MergedTree(Directory):
    LINE = f"merge-build --recheck-only: head {SHA}, base {BASE} (refs/remotes/origin/main), exit 1, "

    def test_the_closing_line_is_the_evidence_of_the_directory_it_names(self) -> None:
        link = self.dir + ".link"
        os.symlink(self.dir, link)
        self.addCleanup(os.remove, link)
        for where in (self.dir, link):
            line = f"{self.LINE}run directory {where}"
            self.assertEqual(self.of(f"fetched\npr-review.sh: refused\n{line}\n\n", "1"), (line, True))
            self.assertEqual(self.of(f"{line}\n", "0"), (f"{line}; the run's own exit 0", True))
        for where in ("run directory /elsewhere", runevidence.NO_DIRECTORY):  # an earlier log printed here, say
            with self.subTest(where=where):
                line, whole = self.of(f"{self.LINE}{where}\n", "1")
                self.assertTrue(line.startswith(f"{self.LINE}{where}; MISSING that this was the check of {self.dir}: "), line)
                self.assertFalse(whole)

    def test_a_dry_run_without_it_is_not_shown_to_be_the_check(self) -> None:
        line, whole = self.of(f"merge build {SHA[:8]} into origin/main (dry run): base origin/main = {BASE}, head HEAD = {SHA},"
                              " merge base cccccccc; the head changed 1 path(s)\nPASSED\n")
        self.assertTrue(line.startswith(f"merge-build: head {SHA}, base {BASE} (origin/main); exit 0; run directory {self.dir}; "
                                        "MISSING that this was the --recheck-only check: "), line)
        self.assertFalse(whole)


class Closed(Directory):
    def command(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = runevidence.run(GhSession(load_config({})), list(args))
        return rc, out.getvalue()

    def test_a_directory_of_no_known_kind_is_named(self) -> None:
        line, whole = self.of(f"a suite\n{SlotLog.HELD}x\n{QUOTED}\n")
        self.assertTrue(line.startswith(f"NOT READ {self.dir}: its log is no slot batch's"), line)
        self.assertFalse(whole)
        for path in (os.path.join(self.dir, "log"), os.path.join(self.dir, "absent")):
            line, whole = runevidence.evidence(path)
            self.assertTrue(line.startswith(f"NOT READ {path}: no bg-run.sh run directory"), line)
            self.assertFalse(whole)

    def test_a_holds_record_is_not_read_whatever_its_command_printed(self) -> None:
        self.assertTrue(self.of(LEG.format(runner="x"))[1])
        with open(os.path.join(self.dir, "held"), "w", encoding="utf-8") as f:
            f.write("execution hold\n")
        line, whole = runevidence.evidence(self.dir)
        self.assertTrue(line.startswith(f"NOT READ {self.dir}: "), line)
        self.assertFalse(whole)

    def test_a_parent_after_a_symlink_is_the_links_own(self) -> None:
        real, scratch = os.path.join(self.dir, "other", "task"), os.path.join(self.dir, "scratch")
        os.makedirs(real)
        for parent, runner in ((os.path.join(self.dir, "other"), "right"), (scratch, "wrong")):
            record(os.path.join(parent, "runs"), LEG.format(runner=runner))
        os.symlink(real, os.path.join(scratch, "link"))
        given = os.path.join(scratch, "link", "..", "runs")
        line, _ = runevidence.evidence(given)
        self.assertTrue(line.startswith("`right`; "), line)
        self.assertTrue(line.endswith(f"run directory `{given}`"), line)

    def test_it_loads_where_python_has_no_fcntl(self) -> None:
        """Git Bash's native Python: ``merge-build`` imports this module there (#2275's first review)."""
        code = "import sys; sys.modules['fcntl'] = None; import ludics.prreview.mergedry"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                              env={**os.environ, "PYTHONPATH": treestate.CHECKOUT + "/lib"})
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_status_says_whether_every_line_is_whole(self) -> None:
        self.of(LEG.format(runner="x").replace("leg: exit: 0", "leg: exit: 5"), "5")
        rc, said = self.command(self.dir)
        self.assertEqual((rc, said[:6]), (0, "- `x`;"))
        rc, said = self.command(os.path.join(self.dir, "absent"), self.dir)
        self.assertEqual((rc, said.count("\n- "), said[:11]), (1, 1, "- NOT READ "))

    def test_it_takes_directories_and_no_option(self) -> None:
        for args in ((), ("--all", self.dir), ("",)):
            with self.subTest(args=args), self.assertRaises(cli.Exit) as caught:
                self.command(*args)
            self.assertEqual(caught.exception.rc, 2)


if __name__ == "__main__":
    unittest.main()

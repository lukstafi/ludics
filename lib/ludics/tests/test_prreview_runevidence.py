"""``pr-review.sh run-evidence`` (prreview/runevidence.py, ludics#2275).

A slot batch's log comes from the real slot (test_fleetworker_treestate.py's fixture) and a merged-tree
check's from the real ``merge-build`` (test_prreview_mergedry.py). A real leg's is read in
test-fleet-worker.sh's "execution leg" section; here a leg's log is ``LEG``, that shape shortened.
"""

import contextlib
import io
import os
import shutil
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


class Directory(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-runevidence."))
        self.addCleanup(shutil.rmtree, self.dir)

    def of(self, log: str, rc: str = "0\n") -> tuple[str, bool]:
        with open(os.path.join(self.dir, "log"), "w", encoding="utf-8") as f:
            f.write(log)
        with open(os.path.join(self.dir, "rc"), "w", encoding="utf-8") as f:
            f.write(rc)
        return runevidence.evidence(self.dir)

    def end(self) -> str:
        return f"; run directory `{self.dir}`"


class SlotBatch(treestate.Fixture):
    def of(self, *command: str, own: str = "") -> tuple[str, bool]:
        rc, log = self.batch(*command, own=own)
        run = os.path.join(self.dir, "run")
        os.makedirs(run, exist_ok=True)
        for name, text in (("log", log), ("rc", f"{rc}\n")):
            with open(os.path.join(run, name), "w", encoding="utf-8") as f:
                f.write(text)
        return runevidence.evidence(run)

    def test_a_real_batchs_line_holds_every_fact(self) -> None:
        line, whole = self.of("sh", "-c", "exit 3", own=self.wt)
        self.assertEqual(line, f"`sh -c exit 3`; exit 3; commit {self.sha}; tree clean at start; on testbox;"
                               f" run directory `{self.dir}/run`")
        self.assertTrue(whole)

    def test_a_dirty_start_is_said(self) -> None:
        open(os.path.join(self.wt, "new"), "w", encoding="utf-8").close()
        line, _ = self.of("true", own=self.wt)
        self.assertIn(f"commit {self.sha}; tree NOT CLEAN at start (1 uncommitted path(s): new)", line)

    def test_a_batch_without_own_checkout_lacks_its_tree_whatever_it_prints(self) -> None:
        line, whole = self.of("echo", f"\n{QUOTED}")
        self.assertIn("MISSING commit and tree at start: ", line)
        self.assertNotIn(f"commit {BASE}", line)
        self.assertFalse(whole)

    def test_a_batch_outside_its_checkout_lacks_its_tree_and_says_why(self) -> None:
        rc, log = self.batch("true", own=self.wt, cwd=self.dir)
        self.assertEqual(rc, 0, log)
        run = os.path.join(self.dir, "run")
        os.makedirs(run)
        with open(os.path.join(run, "log"), "w", encoding="utf-8") as f:
            f.write(log)
        line, whole = runevidence.evidence(run)
        self.assertIn(f"MISSING commit and tree at start: not recorded: the batch runs in {self.dir}, not in", line)
        self.assertIn("MISSING exit status: no readable rc", line)
        self.assertFalse(whole)


class SlotLog(Directory):
    HELD = "EXECUTION SLOT box: slot 1 of 2 held for: "
    TREE = f"EXECUTION SLOT box: tree at start: /wt at {SHA}, clean\n"

    def test_a_command_of_several_lines_is_whole(self) -> None:
        command = "sh -c set -e\n\necho one\necho two"
        for what, guarded in (("in full", command), ("cut", command[:-6] + "...")):
            with self.subTest(what=what):
                line, whole = self.of(f"{self.HELD}{command}\n{GUARD}{guarded}\n{self.TREE}one\n")
                self.assertEqual(line, "`sh -c set -e\\u000a\\u000aecho one\\u000aecho two`; exit 0;"
                                       f" commit {SHA}; tree clean at start; on box{self.end()}")
                self.assertTrue(whole)

    def test_a_command_whose_end_the_log_does_not_show_is_missing(self) -> None:
        line, whole = self.of(f"{self.HELD}sh -c a\nb\n{QUOTED}\n")
        self.assertTrue(line.startswith("MISSING command: "), line)
        self.assertNotIn(BASE, line)
        self.assertFalse(whole)

    def test_waiting_lane_and_warning_lines_are_the_slots(self) -> None:
        line, whole = self.of("bg-run: a note\nEXECUTION SLOT box: waiting up to 9s for an execution slot; slot 1: held\n"
                              "EXECUTION SLOT box: slot 2 of 2, the short-batch lane, held for: a `b` c\n"
                              "EXECUTION SLOT WARNING box: shell pipeline without recognised pipefail\n"
                              f"EXECUTION HOLD box: WARNING: running WITHOUT a sleep inhibitor\n{self.TREE}")
        self.assertEqual(line, f"``a `b` c``; exit 0; commit {SHA}; tree clean at start; on box{self.end()}")
        self.assertTrue(whole)

    def test_a_refused_slot_ran_nothing(self) -> None:
        line, whole = self.of("EXECUTION SLOT REFUSED box: all 2 run-time correctness slots busy after 9s\n", "75\n")
        self.assertIn("so the batch never started; the log ends: EXECUTION SLOT REFUSED box: all 2", line)
        self.assertIn("; exit 75; ", line)
        self.assertFalse(whole)


class Leg(Directory):
    def test_a_legs_line_holds_every_fact(self) -> None:
        self.assertEqual(self.of(LEG.format(runner="scripts/x.sh a b")),
                         (f"`scripts/x.sh a b`; exit 0; commit {SHA}; tree clean at start; on box{self.end()}", True))

    def test_the_legs_own_status_is_said_beside_the_runners(self) -> None:
        line, whole = self.of(LEG.format(runner="x"), "1\n")
        self.assertIn("`x`; exit 0; the leg's own exit 1; commit ", line)
        self.assertTrue(whole)

    def test_each_fact_the_log_lacks_is_named(self) -> None:
        log = LEG.format(runner="x y")
        for what, changed, said in (
            ("no runner exit", log.replace(f"runner exit 0 at {SHA}", "a line"), "MISSING the runner's exit status: "),
            ("only a quoted runner exit", log.replace(f"runner exit 0 at {SHA}", "no runner status recorded (wrapper exit 1)")
             .replace(f"runner exit 7 at {BASE}", f"runner exit 7 at {SHA}"), "MISSING the runner's exit status: "),
            ("a quoted runner exit before other output", log.replace(f"runner exit 0 at {SHA}\n", f"runner exit 0 at {SHA}\nmore\n"),
             "MISSING the runner's exit status: "),
            ("an unread tree", log.replace("worktree clean", "worktree UNREAD (git exit 0: warning: x)"),
             "MISSING tree at start: UNREAD (git exit 0: warning: x)"),
            ("a leg from before the tree was said", log.replace(", worktree clean", ""), "MISSING tree at start: the leg's"),
            ("no nested slot line", log.replace("leg-run", "leg"), "MISSING command: "),
            ("a nested line that is not the leg's", log.replace("/t/leg   x y", "/t/leg   z y"), "MISSING command: "),
            ("a runner never started", log.replace("observed_sha=", "sha "), "MISSING command, commit and tree at start: "),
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

    def test_the_closing_line_is_the_evidence(self) -> None:
        here = f"run directory {self.dir}"
        for where in (here, "run directory /elsewhere", runevidence.NO_DIRECTORY):
            with self.subTest(where=where):
                self.assertEqual(self.of(f"fetched\npr-review.sh: refused\n{self.LINE}{where}\n\n", "1\n"), (self.LINE + here, True))
        self.assertEqual(self.of(f"{self.LINE}{here}\n", "0\n"), (f"{self.LINE}{here}; the run's own exit 0", True))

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
            self.assertEqual((line, whole), (f"NOT READ {path}: no bg-run.sh run directory (it has no log file)", False))

    def test_the_status_says_whether_every_line_is_whole(self) -> None:
        self.of(LEG.format(runner="x"), "5\n")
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

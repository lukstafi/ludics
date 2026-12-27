"""``pr-review.sh run-evidence`` (prreview/runevidence.py, ludics#2275).

A slot batch's run directory comes from the real slot (test_fleetworker_treestate.py's fixture), run as the
directory's own command, and a merged-tree check's from the real ``merge-build`` (test_prreview_mergedry.py).
A real leg's is read in test-fleet-worker.sh's "execution leg (under bg-run ...)" section; here its files are
written by hand.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Any

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.prreview import runevidence
from ludics.prreview.core import GhSession, load_config
from ludics.tests import test_fleetworker_treestate as treestate

SHA, BASE = "a" * 40, "b" * 40
QUOTED = (f"EXECUTION SLOT testbox: slot 1 of 1 held for: other\nEXECUTION SLOT testbox: tree at start: /x at {BASE}, clean\n"
          f"EXECUTION LEG testbox: runner exit 0 at {BASE}\nexecution-leg: exit: 0")  # what a command's text or output may hold
LEG = {"kind": "leg", "command": ["x"], "file": ""}
END = {"box": "box", "exit": 0, "commit": SHA, "tree": "clean"}
ALL = "MISSING command, commit, tree at start and box: "


def record(directory: str, log: str, rc: str = "0", **files: object) -> tuple[str, bool]:
    """The evidence of a bg-run.sh run directory with this log; no rc file for an empty ``rc``."""
    os.makedirs(directory, exist_ok=True)
    said = {name.replace("_", "."): json.dumps(value) for name, value in files.items()}
    for name, text in {"log": log, "cpid": "1\n", "rc": rc, **said}.items():
        if text or name == "log":
            with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
                f.write(text)
    return runevidence.evidence(directory)


class Directory(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-runevidence."))
        self.addCleanup(shutil.rmtree, self.dir)

    def of(self, log: str, rc: str = "0", **files: object) -> tuple[str, bool]:
        return record(self.dir, log, rc, **files)

    def end(self) -> str:
        return f"; run directory `{self.dir}`"


class SlotBatch(treestate.Fixture):
    """Each run's command is started as bg-run.sh starts it: its own pid in ``cpid``, then exec'd."""

    START = 'echo $$ > "$BG_RUN_DIR/cpid"; exec "$@"'

    def setUp(self) -> None:
        super().setUp()
        self.run_dir = os.path.join(self.dir, "run")
        os.mkdir(self.run_dir)

    def slot(self, *command: str, state: str = "state", own: bool = True) -> list[str]:
        return [os.path.join(treestate.CHECKOUT, "scripts", "py"), "-c", treestate.BATCH, os.path.join(self.dir, state),
                *(["--own-checkout", self.wt] if own else []), "--wait", "0", "--", *command]

    def ran(self, *command: str, cwd: str = "", **env: str) -> tuple[str, bool]:
        """The evidence of the run of ``command``, its log and status kept as ``self.log`` and ``self.rc``."""
        environ = {k: v for k, v in os.environ.items() if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD")}
        done = subprocess.run(["sh", "-c", self.START, "sh", *command], cwd=cwd or self.wt, stdin=subprocess.DEVNULL,
                              env={**environ, "BG_RUN_DIR": self.run_dir, **env}, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=120, check=False)
        self.log, self.rc = done.stdout, done.returncode
        for name, text in (("log", self.log), ("rc", f"{self.rc}\n")):
            with open(os.path.join(self.run_dir, name), "w", encoding="utf-8") as f:
                f.write(text)
        return runevidence.evidence(self.run_dir)

    def missing(self, got: tuple[str, bool], why: str) -> None:
        self.assertTrue(got[0].startswith(ALL + why), got[0] + self.log)
        self.assertFalse(got[1])

    def test_a_batchs_line_holds_every_fact_whatever_the_command_quotes(self) -> None:
        want = f"; exit 3; commit {self.sha}; tree clean at start; on testbox; run directory `{self.run_dir}`"
        self.assertEqual(self.ran(*self.slot("sh", "-c", "exit 3")), ("`sh -c 'exit 3'`" + want, True))
        os.remove(os.path.join(self.run_dir, "batch"))
        line, whole = self.ran(*self.slot("sh", "-c", 'echo "$0"; exit 3', QUOTED))
        self.assertIn("\\u000aEXECUTION SLOT testbox: tree at start: ", line)
        self.assertTrue(line.endswith("'`" + want) and whole, line)
        self.assertEqual(sorted(os.listdir(self.run_dir)), ["batch", "cpid", "log", "rc"], "a temporary was left")

    def test_a_dirty_start_is_said(self) -> None:
        open(os.path.join(self.wt, "new"), "w", encoding="utf-8").close()
        line, whole = self.ran(*self.slot("true", QUOTED))
        self.assertIn(f"commit {self.sha}; tree NOT CLEAN at start (1 uncommitted path(s): new); on testbox", line)
        self.assertTrue(whole)

    def test_a_batch_with_no_tree_line_lacks_its_tree_and_says_why(self) -> None:
        line, whole = self.ran(*self.slot("true", QUOTED, own=False))
        self.assertIn("; exit 0; MISSING commit and tree at start: the batch named no --own-checkout; on testbox", line)
        self.assertFalse(whole)
        os.remove(os.path.join(self.run_dir, "batch"))
        line, _ = self.ran(*self.slot("true"), cwd=self.dir)
        self.assertIn(f"`true`; exit 0; MISSING commit and tree at start: the batch runs in {self.dir}, not in", line)

    def test_two_batches_in_turn_are_never_read_as_one(self) -> None:
        # bash ends by becoming its last command, so the second batch is the process cpid names.
        script = 'n=$1; shift; "${@:1:n}"; shift "$n"; exec "$@"'
        first = self.slot("echo", "one")
        got = self.ran("bash", "-c", script, "bash", str(len(first)), *first, *self.slot("echo", "two"))
        self.assertEqual((self.rc, self.log.count("tree at start")), (0, 2), self.log)
        self.missing(got, "the run is a script")

    def test_a_batch_beside_the_runs_own_is_not_hidden_by_it(self) -> None:
        wait = 'n=0; while [ ! -e "$BG_RUN_DIR/$0" ] && [ $n -lt 300 ]; do sleep 0.1; n=$((n + 1)); done; "$@"'
        script = 'n=$1; shift; "${@:1:n}" & shift "$n"; exec "$@"'
        for state in ("other", "state"):  # one that gets a slot, and one that finds the run's own batch in the only one
            with self.subTest(state=state):
                beside = ["sh", "-c", wait, "batch", *self.slot("true", state=state)]
                got = self.ran("bash", "-c", script, "bash", str(len(beside)), *beside, *self.slot("sh", "-c", wait, "batch.more", "true"))
                self.missing(got, "another batch asked for a slot in this run")
                for name in ("batch", "batch.more"):
                    os.remove(os.path.join(self.run_dir, name))

    def test_a_slot_the_batchs_own_command_takes_is_part_of_it(self) -> None:
        inner = self.slot("true", state="other")
        line, whole = self.ran(*self.slot("env", "-u", "FLEET_SLOT_HELD", *inner))
        self.assertEqual(self.log.count("tree at start"), 2, self.log)
        self.assertTrue(line.startswith("`env -u FLEET_SLOT_HELD ") and whole, line)

    def test_a_batch_that_took_no_slot_leaves_no_file(self) -> None:
        for what, held, rc in (("refused", {"FLEET_SLOT_HELD": ""}, 1), ("nested", {}, 0)):
            with self.subTest(what=what):
                again = ["env", *(f"{name}={value}" for name, value in held.items()), f"BG_RUN_DIR={self.run_dir}", "sh", "-c",
                         self.START, "sh", *self.slot("true")]
                rc_, log = self.batch(*again, own=self.wt)
                self.assertEqual(rc_, rc, log)
                self.assertEqual(os.listdir(self.run_dir), ["cpid"], log)

    def test_a_file_that_cannot_be_written_changes_nothing_of_the_batch(self) -> None:
        command = self.slot("sh", "-c", "echo ran; exit 3")
        self.assertTrue(self.ran(*command)[1])
        log = self.log
        os.remove(os.path.join(self.run_dir, "batch"))
        os.mkdir(os.path.join(self.run_dir, "batch"))  # in its place
        self.missing(self.ran(*command), "the `batch` file is not one")
        self.assertEqual((self.log, self.rc), (log, 3))
        os.rmdir(os.path.join(self.run_dir, "batch"))
        # The directory takes no new file; cpid, log and rc are there already.
        os.chmod(self.run_dir, 0o555)
        self.addCleanup(os.chmod, self.run_dir, 0o755)
        if not os.access(self.run_dir, os.W_OK):
            self.missing(self.ran(*command), "the directory has no `batch` file")
            self.assertEqual((self.log, self.rc), (log, 3))


class Leg(Directory):
    def test_a_legs_line_holds_every_fact(self) -> None:
        self.assertEqual(self.of(QUOTED, batch={**LEG, "command": ["scripts/x.sh", "a b"]}, batch_end=END),
                         (f"`scripts/x.sh 'a b'`; exit 0; commit {SHA}; tree clean at start; on box{self.end()}", True))

    def test_the_legs_own_status_is_said_beside_the_runners(self) -> None:
        line, whole = self.of("", "1", batch=LEG, batch_end=END)
        self.assertTrue(line.startswith("`x`; exit 0; the leg's own exit 1; commit "), line)
        self.assertTrue(whole)

    def test_each_fact_the_files_lack_is_named(self) -> None:
        no_end = "`x`; MISSING the runner's exit status, commit, tree at start and box: the leg's box reported no end"
        for what, files, said in (
            ("no report", {}, no_end),
            ("a report that is none", {"batch_end": [1]}, no_end),
            ("an unread tree", {"batch_end": {**END, "tree": "UNREAD"}}, f"commit {SHA}; MISSING tree at start: git could not read"),
            ("no commit", {"batch_end": {**END, "commit": "main"}}, "MISSING commit and tree at start: "),
            ("a shipped file", {"batch": {**LEG, "command": ["sh", "{file}"], "file": "/t/a b.sh"}, "batch_end": END},
             "MISSING what {file} ran: only its name is recorded, --file /t/a\\ b.sh; run directory"),
            ("a kind of a later version", {"batch": {**LEG, "kind": "x"}, "batch_end": END}, ALL + "the `batch` file is not one"),
            ("a command that is no list", {"batch": {**LEG, "command": "x"}, "batch_end": END}, ALL + "the `batch` file is not one"),
        ):
            with self.subTest(what=what):
                shutil.rmtree(self.dir)
                every: dict[str, Any] = {"batch": LEG, **files}
                line, whole = self.of(QUOTED, **every)
                self.assertIn(said, line)
                self.assertFalse(whole)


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

    def test_a_check_without_it_is_not_told_from_the_log(self) -> None:
        line, whole = self.of(f"merge build {SHA[:8]} into origin/main (dry run): base origin/main = {BASE}, head HEAD = {SHA},"
                              " merge base cccccccc; the head changed 1 path(s)\nPASSED\n")
        self.assertTrue(line.startswith(ALL), line)
        self.assertNotIn(SHA, line)
        self.assertFalse(whole)

    def test_the_end_of_a_long_log_is_where_it_is_read(self) -> None:
        line = f"{self.LINE}run directory {self.dir}"
        self.assertEqual(self.of("x" * 3 * runevidence.TAIL + f"\n{line}\n", "1"), (line, True))

    def test_a_batch_that_ran_the_check_is_read_as_the_batch(self) -> None:
        self.assertTrue(self.of(f"{self.LINE}run directory {self.dir}\n", "1", batch=LEG, batch_end=END)[0].startswith("`x`; "))
        line = f"{self.LINE}run directory {self.dir}"
        self.assertEqual(self.of(f"{line}\n", "1", batch={"kind": "part"}),
                         (f"{line}; MISSING that this check is the whole run: a script in it asked for a slot too", False))


class Closed(Directory):
    def command(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = runevidence.run(GhSession(load_config({})), list(args))
        return rc, out.getvalue()

    def test_a_run_without_the_file_lacks_every_fact_but_its_status(self) -> None:
        line, whole = self.of(QUOTED, "4")
        self.assertTrue(line.startswith(ALL + "the directory has no `batch` file"), line)
        self.assertTrue(line.endswith(f"; exit 4{self.end()}"), line)
        self.assertFalse(whole)
        os.remove(os.path.join(self.dir, "rc"))
        self.assertIn("; MISSING exit status: no readable rc: ", runevidence.evidence(self.dir)[0])

    def test_a_path_that_is_no_run_directory_is_not_read(self) -> None:
        self.of("x\n")
        for path in (os.path.join(self.dir, "log"), os.path.join(self.dir, "absent")):
            line, whole = runevidence.evidence(path)
            self.assertTrue(line.startswith(f"NOT READ {path}: no bg-run.sh run directory"), line)
            self.assertFalse(whole)

    def test_a_holds_record_is_not_read_whatever_its_command_printed(self) -> None:
        self.assertTrue(self.of("", batch=LEG, batch_end=END)[1])
        with open(os.path.join(self.dir, "held"), "w", encoding="utf-8") as f:
            f.write("execution hold\n")
        line, whole = runevidence.evidence(self.dir)
        self.assertTrue(line.startswith(f"NOT READ {self.dir}: "), line)
        self.assertFalse(whole)

    def test_a_parent_after_a_symlink_is_the_links_own(self) -> None:
        real, scratch = os.path.join(self.dir, "other", "task"), os.path.join(self.dir, "scratch")
        os.makedirs(real)
        for parent, runner in ((os.path.join(self.dir, "other"), "right"), (scratch, "wrong")):
            record(os.path.join(parent, "runs"), "", batch={**LEG, "command": [runner]}, batch_end=END)
        os.symlink(real, os.path.join(scratch, "link"))
        given = os.path.join(scratch, "link", "..", "runs")
        line, _ = runevidence.evidence(given)
        self.assertTrue(line.startswith("`right`; "), line)
        self.assertTrue(line.endswith(f"run directory `{given}`"), line)

    def test_it_loads_where_python_has_no_fcntl(self) -> None:
        """Git Bash's native Python: ``merge-build`` imports this module there (#2275's first review)."""
        code = "import sys; sys.modules['fcntl'] = None; import ludics.prreview.mergedry, ludics.prreview.runevidence"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                              env={**os.environ, "PYTHONPATH": treestate.CHECKOUT + "/lib"})
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_status_says_whether_every_line_is_whole(self) -> None:
        self.of("", "5", batch=LEG, batch_end=END)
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
